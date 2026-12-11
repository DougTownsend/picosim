"""Stage 4: exceptions, the NVIC, the SCB, SysTick, MSP and PSP.

The numbers come from the RP2040 itself (Level 5 campaign D4,
hwfacts/exceptions.json; SysTick: campaign G, hwfacts/peripherals/systick.json):
entry 12 cycles, SVC + entry 13, return 13 from the start of BX LR, a
tail-chain 11, a store that pends acts 2 cycles later, SysTick is taken 15
cycles after its count reaches 0, SVC with PRIMASK set escalates.

Every program also runs clock cycle by clock cycle (step_cycle, the
teaching datapath at Levels 3-4), which must leave exactly the same state at
every step as step() does.
"""

import json
import os
import struct
import tempfile
import unittest

from picosim._picosim_core import (CPUCore, EXC_ENTRY_CYCLES, EXC_RETURN_CYCLES, TAIL_CHAIN_CYCLES,
                                   HardwareFault)
from picosim.cpu import SimulatorError
from picosim.loader import load_program
from picosim.memmap import SRAM_END, STACK_TOP, VECTOR_TABLE, PROGRAM_VECTORS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEADER = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"

SYST_CSR, ICSR, ISER, ISPR = 0xE000E010, 0xE000ED04, 0xE000E100, 0xE000E200


def build(text):
    d = tempfile.mkdtemp()
    path = os.path.join(d, 'prog.s')
    with open(path, 'w') as f:
        f.write(HEADER + text + "\n")
    return load_program(path)


def handler(name, body="bx lr"):
    return f".global {name}\n.thumb_func\n{name}:\n{body}\n"


def main(body):
    return f".global main\n.thumb_func\nmain:\n{body}\n"


def boundaries(prog, limit=5000, cycle=False):
    """(pc, m0_cycles, ipsr, regs) at every step boundary until the program halts."""
    c = prog.cpu._core
    prog.run_to_main()
    out = []
    for _ in range(limit):
        out.append((c.pc, c.m0_cycles, c.IPSR, tuple(c.regs), c.MSP, c.PSP, c.CONTROL))
        if c.halted:
            break
        if cycle:
            while not c.step_cycle()['last']:
                pass
            c.check_halt()
        else:
            c.step()
            c.check_halt()
    return out


TICK = handler("isr_systick", "ldr r0, =count\nldr r1, [r0]\nadds r1, #1\nstr r1, [r0]\nbx lr") + """
.data
count: .word 0
.text
""" + main("""
    push {lr}
    ldr r0, =0xE000E010
    ldr r1, =199
    str r1, [r0, #4]
    movs r1, #0
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
    ldr r2, =count
1:  wfi
    ldr r3, [r2]
    cmp r3, #4
    blt 1b
    movs r1, #0
    str r1, [r0]
    pop {pc}
""")


class SysTickTest(unittest.TestCase):
    def test_interrupts_every_period(self):
        prog = build(TICK)
        c = prog.cpu._core
        prog.run_to_main()
        c.run(10000)
        self.assertTrue(c.halted)
        self.assertEqual(c.exc_entries, 4)
        entries = [e['time'] for e in c.exceptions(64) if e['kind'] == 'entry']
        self.assertEqual({b - a for a, b in zip(entries, entries[1:])}, {200})   # RVR + 1
        self.assertEqual(c.read32(prog.names['count']), 4)
        self.assertGreater(c.sleep_cycles, 0)                  # WFI slept between ticks
        self.assertEqual(c.sp, STACK_TOP)

    def test_step_and_cycle_paths_agree(self):
        a = boundaries(build(TICK))
        b = boundaries(build(TICK), cycle=True)
        self.assertEqual(len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            self.assertEqual(x, y, f"step {i}")

    def test_taken_15_cycles_after_zero(self):
        """From the count reaching 0 to the handler's first instruction: 15 (measured)."""
        prog = build(handler("isr_systick", "b .") + main("""
    ldr r0, =0xE000E010
    movs r1, #50
    str r1, [r0, #4]
    movs r1, #0
    str r1, [r0, #8]
    movs r1, #7
    str r1, [r0]
""" + "nop\n" * 200))
        c = prog.cpu._core
        prog.run_to_main()
        start = None
        while c.IPSR == 0:
            c.step()
            if start is None and (c.scs_read(SYST_CSR) & 1):
                start = c.m0_cycles            # the end of the store that enabled it
        # the store writes CSR as it starts (2 cycles before it ends); with
        # CVR = 0 the next tick loads 50, and it reaches 0 50 ticks later
        self.assertEqual(c.m0_cycles - (start - 2), 1 + 50 + 15)

    def test_registers(self):
        c = CPUCore()
        c.write32(0xE000E014, 0xFFFFFFFF)
        self.assertEqual(c.read32(0xE000E014), 0x00FFFFFF)     # RVR mask (measured)
        self.assertEqual(c.read32(0xE000E01C), 0x0000270F)     # CALIB (measured; the SVD says 0)
        c.write32(0xE000E010, 0xFFFFFFF6)
        self.assertEqual(c.read32(0xE000E010), 6)               # TICKINT, CLKSOURCE read back
        c.write32(0xE000E018, 1234)
        self.assertEqual(c.read32(0xE000E018), 0)               # any CVR write reads back 0
        self.assertEqual(c.read32(0xE000ED00), 0x410CC601)     # CPUID
        self.assertEqual(c.read32(0xE000ED14), 0x208)          # CCR (measured)
        for a, ones in ((0xE000ED1C, 0xC0000000), (0xE000ED20, 0xC0C00000), (0xE000E418, 0xC0C0C0C0)):
            c.write32(a, 0xFFFFFFFF)
            self.assertEqual(c.read32(a), ones)                 # 2 priority bits (measured)
        self.assertEqual(c.read32(0xE000ED0C), 0xFA050000)


class EntryReturnTest(unittest.TestCase):
    PENDSV = handler("isr_pendsv", """
    mrs r7, ipsr
    mov r5, lr
    mov r6, sp
    bx lr""")

    def run_pendsv(self, setup="", misalign=False, teardown=""):
        prog = build(self.PENDSV + main(f"""
    {'push {lr}' if misalign else 'push {r4, lr}'}
    {setup}
    movs r0, #0xA0
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    nop
    {teardown}
    {'pop {pc}' if misalign else 'pop {r4, pc}'}"""))
        return prog, boundaries(prog)

    def test_frame_and_exc_return(self):
        prog, rows = self.run_pendsv()
        c = prog.cpu._core
        self.assertTrue(c.halted)
        entry = next(i for i, r in enumerate(rows) if r[2] == 14)
        # the store is followed by 2 NOPs before PendSV is taken (measured)
        self.assertEqual(c.read16(rows[entry - 4][0]), 0x600A)          # str r2, [r1]
        self.assertEqual(c.read16(rows[entry - 3][0]), c.read16(rows[entry - 2][0]))   # nop, nop
        self.assertEqual(c.get_reg(7), 14)                               # IPSR in the handler
        self.assertEqual(c.get_reg(5), 0xFFFFFFF9)                       # EXC_RETURN: Thread, MSP
        frame = c.get_reg(6)
        sp_before = rows[entry - 1][3][13]
        self.assertEqual(frame, sp_before - 32)
        words = struct.unpack('<8I', c.get_mem_slice(frame, 32))
        self.assertEqual(words[0], 0xA0)                                 # R0
        self.assertEqual(words[6], rows[entry - 1][0])                   # the return address
        self.assertEqual(words[7] & 0x1FF, 0)                            # xPSR: Thread, aligned
        self.assertEqual(words[7] >> 24 & 1, 1)                          # T bit

    def test_misaligned_stack_is_realigned(self):
        prog, rows = self.run_pendsv(misalign=True)
        c = prog.cpu._core
        frame = c.get_reg(6)
        self.assertEqual(frame % 8, 0)
        words = struct.unpack('<8I', c.get_mem_slice(frame, 32))
        self.assertEqual(words[7] & 0x200, 0x200)                        # xPSR bit 9: a word skipped
        self.assertTrue(c.halted)
        self.assertEqual(c.sp, STACK_TOP)

    def test_entry_and_exit_cycles(self):
        prog, rows = self.run_pendsv()
        entry = next(i for i, r in enumerate(rows) if r[2] == 14)
        # the entry step takes EXC_ENTRY_CYCLES (12, measured)
        self.assertEqual(rows[entry][1] - rows[entry - 1][1], EXC_ENTRY_CYCLES)
        # BX LR (EXC_RETURN) to the next Thread instruction: 13, the BX included (measured)
        back = next(i for i in range(entry + 1, len(rows)) if rows[i][2] == 0)
        self.assertEqual(rows[back][1] - rows[back - 1][1], EXC_RETURN_CYCLES)

    def test_psp(self):
        """Thread mode on PSP: the frame goes on PSP, EXC_RETURN 0xFFFFFFFD,
        the handler runs on MSP, and the return puts PSP back in use."""
        prog, rows = self.run_pendsv(setup="""
    ldr r0, =0x20030000
    msr psp, r0
    movs r0, #2
    msr control, r0
    isb""", teardown="movs r0, #0\nmsr control, r0\nisb")
        c = prog.cpu._core
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(5), 0xFFFFFFFD)
        self.assertEqual(c.get_reg(6), STACK_TOP - 8)    # the handler runs on MSP (main pushed 2 words)
        entry = next(i for i, r in enumerate(rows) if r[2] == 14)
        self.assertEqual(rows[entry + 1][5], 0x20030000 - 32)            # PSP holds the frame
        back = next(i for i in range(entry + 1, len(rows)) if rows[i][2] == 0)
        self.assertEqual(rows[back][3][13], 0x20030000)                  # SP in use = PSP again
        self.assertEqual(rows[back][6] & 2, 2)

    def test_mrs_msr_banked(self):
        """MRS/MSR MSP while Thread mode runs on PSP reach MSP, not the SP in use
        (measured, campaign B5)."""
        prog = build(main("""
    ldr r0, =0x20030000
    msr psp, r0
    mov r7, sp
    movs r0, #2
    msr control, r0
    mov r1, sp
    mrs r2, msp
    mrs r3, psp
    ldr r4, =0x20020000
    msr msp, r4
    mov r5, sp
    movs r0, #0
    msr control, r0
    mov r6, sp
    mov sp, r7
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(100)
        r = c.regs
        self.assertEqual(r[1], 0x20030000)
        self.assertEqual(r[2], r[7])
        self.assertEqual(r[3], 0x20030000)
        self.assertEqual(r[5], 0x20030000)
        self.assertEqual(r[6], 0x20020000)

    def test_cycle_path_agrees(self):
        for setup in ("", "ldr r0, =0x20030000\nmsr psp, r0\nmovs r0, #2\nmsr control, r0\nisb"):
            body = self.PENDSV + main(f"""
    push {{r4, lr}}
    {setup}
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    movs r0, #0
    msr control, r0
    pop {{r4, pc}}""")
            self.assertEqual(boundaries(build(body)), boundaries(build(body), cycle=True))

    def test_exception_states_in_the_cycle_view(self):
        prog = build(self.PENDSV + main("""
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    nop
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        states = []
        for _ in range(400):
            if c.halted:
                break
            states.append(c.step_cycle()['state'])
        i = states.index('EXCEPTION_CHECK')
        self.assertEqual(states[i:i + 2], ['EXCEPTION_CHECK', 'EXC_ENTRY_SP'])
        self.assertEqual(states[i + 2:i + 4], ['STACK_R0', 'STACK_R0_WRITE'])
        self.assertEqual(states[i + 16:i + 21],
                         ['STACK_xPSR', 'STACK_xPSR_WRITE', 'VECTOR_ADDRESS', 'VECTOR_READ', 'LOAD_HANDLER_PC'])
        j = states.index('EXC_RETURN_CHECK')
        self.assertEqual(states[j + 1:j + 3], ['UNSTACK_R0', 'UNSTACK_R0_LOAD'])
        self.assertEqual(states[j + 17], 'RESUME')


class SvcTest(unittest.TestCase):
    def test_svc_in_the_program_is_an_exception(self):
        prog = build(handler("isr_svcall", "movs r4, #99\nbx lr") + main("""
    svc #5
    nop
    bx lr"""))
        rows = boundaries(prog)
        c = prog.cpu._core
        self.assertEqual(c.get_reg(4), 99)
        i = next(k for k, r in enumerate(rows) if r[2] == 11)
        # SVC + entry = 13 cycles (measured): SVC's own cycle, then the entry step
        self.assertEqual(rows[i][1] - rows[i - 2][1], 13)

    def test_os_calls_stay_host_calls(self):
        """putchar's SVC is picosim's OS: no exception, even with PRIMASK set
        or inside a handler (a Pico's putchar does not use SVC at all)."""
        prog = build(handler("isr_pendsv", "push {lr}\nmovs r0, #'B'\nbl putchar\npop {pc}") + main("""
    push {lr}
    cpsid i
    movs r0, #'A'
    bl putchar
    cpsie i
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    pop {pc}"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(1000)
        self.assertTrue(c.halted)
        self.assertEqual(''.join(prog.cpu.printed), 'AB')
        self.assertEqual(c.exc_entries, 1)

    def test_svc_with_primask_escalates(self):
        prog = build(handler("isr_svcall") + main("cpsid i\nsvc #0\nbx lr"))
        prog.run_to_main()
        with self.assertRaises(SimulatorError) as cm:
            prog.cpu.step(); prog.cpu.step()
        self.assertIn("HardFault", str(cm.exception))
        self.assertIn("PRIMASK", str(cm.exception))


class PriorityTest(unittest.TestCase):
    def two(self, shpr3):
        """PendSV and SysTick pended by one store: which is taken first."""
        prog = build(handler("isr_pendsv", "movs r0, #14\nb 1f\n1: push {r0}\nadd sp, #4\nmov r5, r0\nbx lr") +
                     handler("isr_systick", "movs r0, #15\nmov r6, r0\nbx lr") + main(f"""
    push {{lr}}
    ldr r1, =0xE000ED20
    ldr r2, ={shpr3}
    str r2, [r1]
    movs r5, #0
    movs r6, #0
    ldr r1, =0xE000ED04
    ldr r2, =0x14000000
    str r2, [r1]
    nop
    nop
    pop {{pc}}"""))
        rows = boundaries(prog)
        self.rows = rows
        return [r[2] for r in rows if r[2]], prog

    def test_equal_priority_lower_number_first(self):
        order, _ = self.two(0)
        self.assertEqual(order[0], 14)                # measured: PendSV (14) before SysTick (15)

    def test_higher_priority_first(self):
        order, _ = self.two(0x00C00000)              # PendSV at 192: SysTick wins (measured)
        self.assertEqual(order[0], 15)

    def test_tail_chain(self):
        order, prog = self.two(0)
        c = prog.cpu._core
        self.assertTrue(c.halted)
        kinds = [e['kind'] for e in c.exceptions(16)]
        self.assertEqual(kinds, ['entry', 'tail-chain', 'return'])

    def test_tail_chain_cycles(self):
        order, prog = self.two(0)
        rows = self.rows
        # the BX LR that ends PendSV: from its start to SysTick's first instruction = 11 (measured)
        i = next(k for k in range(1, len(rows)) if rows[k - 1][2] == 14 and rows[k][2] == 15)
        self.assertEqual(rows[i][1] - rows[i - 1][1], TAIL_CHAIN_CYCLES)

    def test_nested(self):
        """An IRQ of higher priority preempts PendSV: EXC_RETURN 0xFFFFFFF1 (measured)."""
        prog = build(handler("isr_pendsv", """
    push {lr}
    ldr r1, =0xE000E200
    ldr r2, =0x04000000
    str r2, [r1]
    nop
    nop
    nop
    pop {pc}""") + handler("isr_irq26", "mov r5, lr\nmrs r6, ipsr\nbx lr") + main("""
    push {lr}
    ldr r1, =0xE000ED20
    ldr r2, =0x00C00000
    str r2, [r1]
    ldr r1, =0xE000E100
    ldr r2, =0x04000000
    str r2, [r1]
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    pop {pc}"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(1000)
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(5), 0xFFFFFFF1)
        self.assertEqual(c.get_reg(6), 42)

    def test_disabled_irq_waits(self):
        prog = build(handler("isr_irq26", "movs r5, #1\nbx lr") + main("""
    movs r5, #0
    ldr r1, =0xE000E200
    ldr r2, =0x04000000
    str r2, [r1]
    nop
    nop
    nop
    mov r6, r5
    ldr r1, =0xE000E100
    str r2, [r1]
    nop
    nop
    nop
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(1000)
        self.assertEqual(c.get_reg(6), 0)          # pending but disabled: not taken
        self.assertEqual(c.get_reg(5), 1)          # enabled: taken

    def test_primask_holds_then_one_after_cpsie(self):
        prog = build(handler("isr_pendsv", "mov r5, r4\nbx lr") + main("""
    cpsid i
    movs r4, #0
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]
    nop
    nop
    nop
    movs r4, #1
    cpsie i
    movs r4, #2
    movs r4, #3
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(1000)
        self.assertEqual(c.get_reg(5), 2)          # measured: taken 1 instruction after CPSIE i


class FaultsTest(unittest.TestCase):
    def test_missing_handler_named(self):
        prog = build(main("ldr r1, =0xE000ED04\nldr r2, =0x10000000\nstr r2, [r1]\nnop\nnop\nnop\nbx lr"))
        prog.run_to_main()
        with self.assertRaises(SimulatorError) as cm:
            for _ in range(20):
                prog.cpu.step()
        self.assertIn("isr_pendsv", str(cm.exception))

    def test_handler_not_global(self):
        prog = build(".thumb_func\nisr_pendsv:\nbx lr\n" + main("bx lr"))
        self.assertTrue(any("isr_pendsv is not .global" in n for n in prog.notes))

    def test_bad_exc_return(self):
        prog = build(handler("isr_pendsv", "ldr r0, =0xFFFFFFF5\nbx r0") +
                     main("ldr r1, =0xE000ED04\nldr r2, =0x10000000\nstr r2, [r1]\nnop\nnop\nnop\nbx lr"))
        prog.run_to_main()
        with self.assertRaises(SimulatorError) as cm:
            for _ in range(40):
                prog.cpu.step()
        self.assertIn("EXC_RETURN", str(cm.exception))

    def test_vector_without_thumb_bit(self):
        prog = build(".global isr_pendsv\nisr_pendsv:\nbx lr\n" +
                     main("ldr r1, =0xE000ED04\nldr r2, =0x10000000\nstr r2, [r1]\nnop\nnop\nnop\nbx lr"))
        prog.run_to_main()
        with self.assertRaises(SimulatorError) as cm:
            for _ in range(40):
                prog.cpu.step()
        self.assertIn(".thumb_func", str(cm.exception))

    def test_vector_table_in_rom(self):
        prog = build(handler("isr_systick") + main("bx lr"))
        c = prog.cpu._core
        self.assertEqual(c.read32(VECTOR_TABLE), STACK_TOP)
        self.assertEqual(c.read32(VECTOR_TABLE + 4 * 15), prog.names['isr_systick'] | 1)
        self.assertEqual(c.read32(0xE000ED08), PROGRAM_VECTORS)         # the program's table, as the SDK sets it
        self.assertEqual(c.read32(PROGRAM_VECTORS + 4 * 15), prog.names['isr_systick'] | 1)


class SleepTest(unittest.TestCase):
    def test_wfi_with_nothing_to_wake_goes_on(self):
        """Nothing enabled: WFI falls through, as the chip did in B1 (and as a
        Pico running the SDK, whose own interrupts wake it)."""
        prog = build(main("wfi\nwfe\nmovs r0, #7\nbx lr"))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(100)
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(0), 7)

    def test_wfi_waits_for_an_enabled_irq(self):
        """An enabled IRQ that only the outside can raise: the core sleeps,
        run() returns, and raising the line wakes it."""
        prog = build(handler("isr_irq13", "movs r5, #1\nldr r1, =0xE000E280\nldr r2, =0x2000\nbx lr") + main("""
    movs r5, #0
    ldr r1, =0xE000E100
    ldr r2, =0x2000
    str r2, [r1]
    wfi
    movs r6, #9
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(1000)
        self.assertTrue(c.sleeping)
        self.assertFalse(c.halted)
        bus = prog.cpu.bus
        bus.lines_cb = None                       # the line is set by hand here, not by a peripheral
        bus.set_irq(13, True)
        self.assertTrue(c.wake())
        c.step()                                  # the entry
        bus.set_irq(13, False)
        c.run(1000)
        self.assertTrue(c.halted)
        self.assertEqual((c.get_reg(5), c.get_reg(6)), (1, 9))


class ChipFactsTest(unittest.TestCase):
    """The constants are the measured ones (hwfacts/exceptions.json)."""

    def test_constants_match_hwfacts(self):
        with open(os.path.join(ROOT, 'hwfacts', 'exceptions.json')) as f:
            facts = {x['id']: x['value'] for x in json.load(f)['facts']}
        self.assertEqual(facts['exceptions.entry.latency_pendsv'], EXC_ENTRY_CYCLES)
        self.assertEqual(facts['exceptions.entry.latency_svc'], 13)
        self.assertEqual(facts['exceptions.exit.latency_pendsv'], EXC_RETURN_CYCLES)
        self.assertEqual(facts['exceptions.tail_chain.tail_chain_pendsv_systick'], TAIL_CHAIN_CYCLES)
        self.assertEqual(facts['exceptions.entry.latency_systick'], 15)
        self.assertEqual(facts['exceptions.nops_before_taken.latency_pendsv'], 2)
        self.assertEqual(facts['exceptions.primask.taken_after_cpsie'], 1)


if __name__ == '__main__':
    unittest.main()


class WalkthroughEntryRowTest(unittest.TestCase):
    """An exception entry is one live Step (it has its own steps count), so
    the walkthrough gives it a row: the rows stay in line with Step
    instruction after an interrupt (the panel said the run had "gone a
    different way" after every SysTick)."""

    def test_rows_match_live_steps(self):
        import json
        from picosim import walkthrough
        from picosim.server import Server
        ex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'examples')
        for name in ('11_systick.s', '12_timer_blink.s'):
            with self.subTest(name):
                s = Server(0)
                s.sock.close()
                s.send = lambda m: None
                s.dispatch(json.dumps({'cmd': 'load', 'path': os.path.join(ex, name)}))
                w, gen = walkthrough.compact_steps(s.prog, False, 400, [])
                steps = list(gen)
                entries = [st for st in steps if st.get('entry')]
                self.assertTrue(entries)
                self.assertIn('exception entry', entries[0]['text'])
                for i, st in enumerate(steps):
                    c = s.core
                    self.assertEqual(c.steps, i, f"step {i}")
                    self.assertEqual(c.insn_addr if c.in_insn else c.pc, st['addr'], f"step {i}")
                    s.dispatch(json.dumps({'cmd': 'step_insn'}))
