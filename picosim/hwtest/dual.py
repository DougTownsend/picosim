"""
Dual-core tests (Stage 5 T5, decision E8): a program that starts core 1
runs at full speed on both machines, and the end is compared, not each
instruction.

The chip cannot be stopped after every instruction of both cores (and
stopping one core changes what the other sees), so a dual-core test is a
final-state comparison:
  * both cores' registers and flags when core 0's main returns (core 1 is
    stopped wherever it is then, decision E6),
  * all of the program's memory (its code, its data and the top 16 KiB of
    SRAM, where both cores' stacks are),
  * what each core printed, and the GPIO registers.

picosim runs the program with run_cores (its own scheduler, one order every
time).  On the target the test runner starts core 1 in its boot ROM, loads
the program, and lets core 0 run; launch_core1 is real code in os_hw.s, so
core 1 is started by the boot ROM's own handshake.  A putchar/getchar on
either core is a BKPT: that core stops, the runner does the I/O and lets it
go on, while the other core keeps running (on the chip; the stand-in's core
1 runs only along with core 0, as picosim's does).

Where core 1 ends when its function returns is the boot ROM's sleep loop:
picosim's ROM is not the chip's, so if both cores 1 are back in ROM their
registers are shown but not compared.  A program whose result depends on
timing (a race, a SysTick count) can differ on the chip run to run: that is
a real result, not a fault of the runner.
"""

import os
import re
import struct
import time

from ..cpu import SimulatorError
from ..loader import load_program, LoadError
from ..memmap import PROGRAM_VECTORS
from . import image as img
from . import provenance
from .lockstep import TestError, effective, handler_names, _flags, Lockstep
from .rsp import RSPError

VTOR = 0xE000ED08
ROM_END = 0x4000                  # the boot ROM (both machines): core 1's sleep after it returns
SIM_LIMIT = 20_000_000            # picosim instructions (both cores) before the run is cut off
CHUNK = 200_000
_STOP = re.compile(r'[ST][0-9a-fA-F]{2}')
_LAUNCH = re.compile(r'^\s*(?:[\w.$]+:)?\s*bl\s+launch_core1\b', re.M)


def uses_core1(source):
    """True for a program that starts core 1: an `@ Cores: 2` header line,
    or a call of launch_core1."""
    try:
        with open(source, encoding='utf-8', errors='replace') as f:
            text = f.read()
    except OSError:
        return False
    if re.search(r'^@\s*Cores:\s*2\b', text, re.M):
        return True
    code = '\n'.join(line.split('@', 1)[0] for line in text.splitlines())
    return bool(_LAUNCH.search(code))


class DualSim:
    """picosim's machine for a dual-core test: both cores' putchar/getchar
    go to strings, one input queue for both (one serial line)."""

    def __init__(self, source, input_text=''):
        try:
            self.prog = load_program(source)
        except LoadError as e:
            raise TestError(str(e))
        self.cpu = self.prog.cpu
        if len(self.cpu.cores) < 2:
            raise TestError("this picosim was built with one core: a dual-core test needs two")
        self.inp = list(input_text.encode('latin-1', 'replace'))
        self.out = [bytearray(), bytearray()]
        for i, c in enumerate(self.cpu.cores):
            c.svc_handler = (lambda num, i=i: self._svc(i, num))
        self.prog.run_to_main()
        self.clocks = [c.m0_cycles for c in self.cpu.cores]

    def _svc(self, i, num):
        c = self.cpu.cores[i]
        if num == 2:
            self.out[i].append(c.get_reg(0) & 0xFF)
        elif num == 3:
            c.set_reg(0, self.inp.pop(0) if self.inp else 0xFFFFFFFF)
        else:
            raise SimulatorError(f"SVC #{num} is not one Testing can run on the chip; "
                                 "use bl putchar / bl getchar")

    def run(self, limit=SIM_LIMIT):
        """Run to the end of core 0's main.  Returns (end, message)."""
        cpu, n = self.cpu, 0
        try:
            while not cpu.halted:
                if n >= limit:
                    return 'limit', f"still running after {limit:,} instructions"
                mark = cpu.progress_mark()
                n += cpu.run_cores(min(CHUNK, limit - n))
                if not cpu.halted and cpu.progress_mark() == mark:
                    return 'stuck', cpu.STUCK
        except (RuntimeError, SimulatorError) as e:
            return 'fault', str(e)
        return 'halted', None

    @staticmethod
    def regs(c):
        return [c.get_reg(i) for i in range(16)]

    @staticmethod
    def flags(c):
        return (c.N << 3) | (c.Z << 2) | (c.C << 1) | int(c.V)


class DualRun:
    """One dual-core test.  emit(kind, data) gets one 'summary' at the end."""

    def __init__(self, target, source, input_text='', emit=None, stop_flag=None,
                 name=None, timeout=20.0):
        self.target = target
        self.source = source
        self.input_text = input_text
        self.emit = emit or (lambda kind, data: None)
        self.stop_flag = stop_flag
        self.name = name or os.path.basename(source)
        self.timeout = timeout
        self.io_written = set()          # for Lockstep._gpio_compare: only GPIO_OUT/OE count

    def run(self):
        src = self.effective = effective(self.source)
        sim = self.sim = DualSim(src, self.input_text)
        handlers = handler_names(sim.prog)
        if handlers:
            raise TestError(f"{self.name} has interrupt handlers ({', '.join(handlers)}); Testing "
                            "does not run those yet. Run it on the board with Flash instead.")
        try:
            hwimg = self.hwimg = img.build(src, sim.prog)
        except img.ImageError as e:
            raise TestError(str(e))
        t = self.target
        t.use_cores(2)
        self._start_chip(sim, hwimg)
        sim_end, sim_msg = sim.run()
        hw = self._run_chip(hwimg)
        summary = self._finish(sim_end, sim_msg, hw)
        self.emit('summary', summary)
        return summary

    # ── the target ──────────────────────────────────────────────────────────

    def _start_chip(self, sim, hwimg):
        t = self.target
        t.prepare(hwimg, core1=True)
        c0 = sim.cpu.cores[0]
        regs = sim.regs(c0)
        hw = list(regs)
        for i in (13, 14, 15):
            hw[i] = img.to_hw(regs[i])
        t.set_regs(hw, (sim.flags(c0) << 28) | 0x01000000)
        # VTOR as picosim's start-up leaves it: non-zero, or the boot ROM takes
        # the launch's VTOR word for a 0 and starts the handshake again
        # (campaign I); the same value, so the launch words on the stack agree
        t.rsp.write32(VTOR, PROGRAM_VECTORS)
        if t.kind == 'standin':
            t.rsp.monitor(f"standin clocks {sim.clocks[0]} {sim.clocks[1]}")

    def _io(self, rsp, regs, core, calls, out, inp):
        """A stop at putchar/getchar: do the I/O and return to the caller.
        True if it was one."""
        pc = img.to_sim(regs[15])
        if pc == calls['putchar']:
            out[core].append(regs[0] & 0xFF)
        elif pc == calls['getchar']:
            rsp.write_reg(0, inp.pop(0) if inp else 0xFFFFFFFF)
        else:
            return False
        rsp.write_reg(15, regs[15] + 2)     # on to os_hw.s's bx lr, as picosim runs its own
        rsp.resume()
        return True

    def _run_chip(self, hwimg):
        t = self.target
        r0, r1 = t.rsp, t.core1
        calls = hwimg.calls
        out = [bytearray(), bytearray()]
        inp = list(self.input_text.encode('latin-1', 'replace'))
        c1_end = None                    # why core 1 stopped by itself (a BKPT or fault)
        end = None
        deadline = time.monotonic() + self.timeout
        r0.resume()
        while end is None:
            if time.monotonic() >= deadline or (self.stop_flag and self.stop_flag.is_set()):
                end = 'stopped' if self.stop_flag and self.stop_flag.is_set() else 'timeout'
                r0.interrupt()
                r0.wait_stop(5.0)
                break
            rep = self._poll(r0, 0.03)
            if rep:
                regs = t.regs()
                if regs[16] & 0x3F:
                    end = 'fault'
                elif not self._io(r0, regs, 0, calls, out, inp):
                    end = 'halted' if img.to_sim(regs[15]) == hwimg.halt_addr else 'bkpt'
                continue
            if getattr(t, 'core1_running', False):
                rep = self._poll(r1, 0.01)
                if rep:
                    regs = t.core1_regs()
                    if regs[16] & 0x3F:
                        c1_end = 'fault'
                        t.core1_running = False
                    elif not self._io(r1, regs, 1, calls, out, inp):
                        c1_end = 'bkpt'
                        t.core1_running = False
        hw0 = t.regs()
        t.halt_core1()
        hw1 = t.core1_regs()
        return {'end': end, 'core1_end': c1_end, 'regs': [hw0, hw1], 'out': out}

    @staticmethod
    def _poll(rsp, timeout):
        """A stop reply, or None if none came in `timeout` seconds."""
        try:
            reply = rsp.recv(timeout)
        except RSPError as e:
            if 'in time' in str(e):
                return None
            raise
        return reply if _STOP.match(reply) else None

    # ── the end ─────────────────────────────────────────────────────────────

    def _finish(self, sim_end, sim_msg, hw):
        sim, t = self.sim, self.target
        summary = {'name': self.name, 'source': self.source, 'kind': 'dual', 'cores': 2,
                   'image': self.hwimg.digest,
                   'end': {'sim': sim_end, 'hw': hw['end']}, 'sim_message': sim_msg,
                   'core1_end': hw['core1_end']}
        # memory: code, data, both stacks (the top of SRAM)
        diffs, mapped, compared = [], 0, 0
        for lo, hi in self.hwimg.compare:
            hi = lo + (hi - lo) // 4 * 4
            if hi <= lo:
                continue
            hwm = t.rsp.read_mem(img.to_hw(lo), hi - lo)
            mine = sim.cpu._core.get_mem_slice(lo, hi - lo)
            for off in range(0, hi - lo, 4):
                compared += 4
                a, b = mine[off:off + 4], hwm[off:off + 4]
                if a == b:
                    continue
                s, h = struct.unpack('<I', a)[0], struct.unpack('<I', b)[0]
                if img.same(s, h):
                    mapped += 1
                    continue
                diffs.append({'addr': lo + off, 'sim': s, 'hw': h})
        summary['memory'] = {'regions': [list(r) for r in self.hwimg.compare], 'compared': compared,
                             'different_words': len(diffs), 'first': diffs[:40],
                             'address_words': mapped}
        out_s = [bytes(b).decode('latin-1') for b in sim.out]
        out_h = [bytes(b).decode('latin-1') for b in hw['out']]
        summary['output'] = {'sim': ''.join(out_s), 'hw': ''.join(out_h),
                             'per_core': [{'sim': out_s[i], 'hw': out_h[i]} for i in (0, 1)]}
        # the cores' registers when core 0's main returned
        cores, reg_diffs = [], 0
        for i in (0, 1):
            c = sim.cpu.cores[i]
            s_regs, s_flags = sim.regs(c), sim.flags(c)
            h_raw = hw['regs'][i]
            h_regs, h_flags = [img.to_sim(v) for v in h_raw[:16]], _flags(h_raw[16])
            in_rom = i == 1 and s_regs[15] < ROM_END and h_raw[15] < ROM_END
            names = [f'R{k}' for k in range(13)] + ['SP', 'LR', 'PC']
            d = [] if in_rom else [names[k] for k in range(16) if not img.same(s_regs[k], h_raw[k])]
            if not in_rom and s_flags != h_flags:
                d.append('flags')
            if i == 0 and sim_end == 'halted' and hw['end'] == 'halted' and \
                    s_regs[15] == self.hwimg.halt_addr + 2 and h_regs[15] == self.hwimg.halt_addr:
                d = [x for x in d if x != 'PC']   # both at _start's BKPT: picosim's PC is past it
            reg_diffs += len(d)
            cores.append({'core': i, 'sim': {'regs': s_regs, 'flags': s_flags},
                          'hw': {'regs': h_regs, 'flags': h_flags, 'raw_pc': h_raw[15]},
                          'diffs': d, 'compared': not in_rom,
                          'note': ("Core 1's function had returned on both: it is asleep in the "
                                   "boot ROM, whose code differs between picosim and the chip, so "
                                   "its registers are shown, not compared.") if in_rom else ''})
        summary['final_cores'] = cores
        summary['gpio'] = Lockstep._gpio_compare(self)      # last: it runs code on core 0
        ends_agree = sim_end == hw['end'] or (sim_end == 'fault' and hw['end'] == 'fault')
        agree = (ends_agree and not diffs and not reg_diffs and out_s == out_h
                 and not summary['gpio']['diffs'])
        ended = sim_end in ('halted', 'fault') and hw['end'] in ('halted', 'fault')
        if not agree:
            v = 'different'
        elif ended:
            v = 'identical'
        else:
            v = 'inconclusive'
        summary['verdict'] = v
        n = len(diffs) + reg_diffs + (out_s[0] != out_h[0]) + (out_s[1] != out_h[1]) + \
            len(summary['gpio']['diffs']) + (not ends_agree)
        summary['headline'] = {
            'identical': "Complete agreement · two cores · the final state matches",
            'inconclusive': f"Inconclusive · {END_TEXT.get(hw['end'], hw['end'])}",
            'different': f"Different · {n} difference{'s' if n != 1 else ''} in the final state",
        }[v]
        notes = []
        if not ends_agree:
            notes.append(f"picosim: {END_TEXT.get(sim_end, sim_end)}"
                         + (f" ({sim_msg})" if sim_msg else '')
                         + f"; the target: {END_TEXT.get(hw['end'], hw['end'])}.")
        if hw['core1_end']:
            notes.append({'fault': "Core 1 took a HardFault on the target.",
                          'bkpt': "Core 1 stopped at a BKPT on the target."}[hw['core1_end']])
        notes.append("Two cores: compared once, at the end (both cores' registers, memory, "
                     "each core's output, GPIO), not after every instruction. A program whose "
                     "result depends on timing can differ on a real chip from run to run.")
        summary['note'] = ' '.join(notes)
        summary['normalization'] = {
            'code_address_words': mapped, 'code_offset': img.CODE_OFF,
            'text': (f"the target's code addresses are 0x{img.CODE_OFF:08X} higher and are compared "
                     "as picosim's" + (f" ({mapped} memory word(s) held a code address)" if mapped else '')),
        }
        provenance.stamp(summary, self.target, self.source, self.effective)
        return summary


END_TEXT = {'halted': "the program ended", 'fault': "a fault", 'bkpt': "stopped at a BKPT",
            'timeout': "still running at the time limit", 'stopped': "stopped by you",
            'limit': "still running at picosim's instruction limit",
            'stuck': "both cores asleep for good"}
