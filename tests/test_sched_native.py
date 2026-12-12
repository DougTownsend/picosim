"""
R3 (2026-12-11): the two-core loop of cpu.run_cores runs in C++
(_picosim_core.Sched).  The Python loop stays as the reference.  Every
program here runs both ways, in chunks of several sizes (with and without
breakpoints), and after each chunk both cores, the arbiter and the output
must be the same.
"""

import os
import tempfile
import unittest

from picosim.loader import load_program
from tests.test_contention import _program, A, APB

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
TWO_CORE = ['15_two_cores_hello.s', '16_race.s', '17_race_fixed.s', '18_fifo_pingpong.s',
            '19_producer_consumer.s', '20_bank_conflict.s']

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"

# Both cores push, pop, LDM and STM into the same SRAM banks and the APB,
# so the access hook (E4) interleaves them inside multi-access instructions.
MULTI = HDR + """
.bss
.align 3
buf0: .space 64
buf1: .space 64
.text
.global core1_entry
.thumb_func
core1_entry:
    ldr  r5, =buf1
    ldr  r6, =0x40014000
    movs r7, #200
1:
    push {r0-r4, lr}
    stmia r5!, {r0-r3}
    subs r5, #16
    ldmia r5!, {r0-r3}
    subs r5, #16
    ldr  r1, [r6]
    pop  {r0-r4}
    pop  {r3}
    nop                     @ one cycle more than core 0's loop: the phases drift
    subs r7, #1
    bne  1b
    sev
2:
    wfe
    b    2b
.global main
.thumb_func
main:
    push {r4-r7, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r5, =buf0
    ldr  r6, =0x40014000
    movs r7, #250
1:
    push {r0-r3}
    stmia r5!, {r0-r3}
    subs r5, #16
    ldmia r5!, {r0-r3}
    subs r5, #16
    str  r1, [r6, #4]
    ldr  r1, [r6]
    pop  {r0-r3}
    subs r7, #1
    bne  1b
    wfe
    pop  {r4-r7, pc}
"""


# Core 0 calls getchar while core 1 keeps running: with no key waiting the
# run stops before the getchar (waiting_key), in both schedulers alike.
KEYWAIT = HDR + """
.text
.global core1_entry
.thumb_func
core1_entry:
    movs r4, #0
1:
    adds r4, #1
    b    1b
.global main
.thumb_func
main:
    push {r4-r7, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    movs r7, #40
1:
    subs r7, #1
    bne  1b
    bl   getchar
    mov  r6, r0
    movs r7, #40
2:
    subs r7, #1
    bne  2b
    bl   getchar
    pop  {r4-r7, pc}
"""


def _write(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'prog.s')
    with open(p, 'w') as f:
        f.write(text)
    return p


def state(cpu):
    cores = []
    for c in cpu.cores:
        cores.append((list(c.regs), c.N, c.Z, c.C, c.V, c.steps, c.m0_cycles, c.bus_wait_cycles,
                      bool(c.sleeping), bool(c.halted), bool(c.parked), bool(c.in_insn), c.event_reg))
    a = cpu.arbiter
    return (cores, dict(a.granted), dict(a.last), a.apb_free, list(a.waits), list(a.log),
            cpu.waiting_key, ''.join(cpu.printed))


def run(path, native, chunk, stops=None, limit=60_000):
    p = load_program(path)
    cpu = p.cpu
    cpu.echo = False
    cpu.input = bytearray()                      # a getchar never reads the terminal (it gets -1)
    if not native:
        cpu._sched = None
    trail = []
    total = 0
    try:
        while not cpu.halted and total < limit:
            mark = cpu.progress_mark()
            total += cpu.run_cores(chunk, stops)
            trail.append(state(cpu))
            if cpu.progress_mark() == mark:
                break
    except SystemExit:
        trail.append(('exit', state(cpu)))
    except Exception as e:                       # noqa: BLE001 - a fault: compare its text
        trail.append(('fault', type(e).__name__, str(e), state(cpu)))
    return trail, p


class NativeSchedulerTest(unittest.TestCase):

    def same(self, path, chunks=(1, 7, 1000, 60_000), with_stops=True):
        self.assertTrue(load_program(path).cpu._sched is not None, "the C++ loop is not in use")
        for chunk in chunks:
            want, prog = run(path, False, chunk)
            got, _ = run(path, True, chunk)
            self.assertEqual(len(got), len(want), f"{os.path.basename(path)} chunk {chunk}")
            for i, (g, w) in enumerate(zip(got, want)):
                self.assertEqual(g, w, f"{os.path.basename(path)} chunk {chunk}, after run {i}")
        if with_stops:                           # breakpoints on every label of the program
            stops = sorted(a for name, a in prog.label_map.items()
                           if isinstance(a, int) and not name.startswith('.'))[:8] \
                if isinstance(prog.label_map, dict) else []
            if stops:
                want, _ = run(path, False, 5000, stops)
                got, _ = run(path, True, 5000, stops)
                self.assertEqual(got, want, f"{os.path.basename(path)} with breakpoints")

    def test_examples(self):
        for name in TWO_CORE:
            with self.subTest(name=name):
                self.same(os.path.join(EX, name))

    def test_contention_programs(self):
        for prio in (0, 0x1, 0x10):
            for c1 in ('load', 'load_gap'):
                for t in (A, A + 4, APB):
                    with self.subTest(prio=prio, c1=c1, t=hex(t)):
                        self.same(_write(_program('plain', A, c1, t, prio)), chunks=(13, 60_000),
                                  with_stops=False)

    def test_multi_access_interleave(self):
        self.same(_write(MULTI))

    def test_waits_for_key_the_same(self):
        """Core 0 at a getchar with no key: both schedulers stop there with
        waiting_key set, in the same state; a key then lets both go on."""
        path = _write(KEYWAIT)
        got = {}
        for native in (False, True):
            cpu = load_program(path).cpu
            cpu.echo = False
            cpu.input = bytearray()
            cpu.key_waiting = lambda c=cpu: bool(c.input)   # as the server's typed keys
            if not native:
                cpu._sched = None
            trail = []
            for _ in range(3):                       # stops at the getchar, and stays there
                cpu.run_cores(5_000)
                trail.append(state(cpu))
            self.assertTrue(cpu.waiting_key, f"native={native}: no wait at the getchar")
            cpu.input = bytearray(b'k')              # the key the first getchar reads
            cpu.run_cores(5_000)
            trail.append(state(cpu))
            self.assertEqual(cpu._core.regs[6], ord('k'), f"native={native}: the key was not read")
            self.assertTrue(cpu.waiting_key, f"native={native}: no wait at the second getchar")
            got[native] = trail
        self.assertEqual(got[True], got[False])


if __name__ == '__main__':
    unittest.main()
