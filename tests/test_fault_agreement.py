"""
S9 (review panel 2026-12-01, fixed 2026-12-03): a program that faults ends
in the same state on the fast path (step(), run(): the CLI and the GUI's
Run) and the cycle-by-cycle path (step_cycle(): the GUI's clock): the
textbook cycle count, steps, RP2040 cycles, PC, every register and the
memory the instruction touched.  Before the fix the fast path charged the
faulting instruction's whole cycle count (41 vs 39 after an unaligned LDR)
and a faulting PUSH/POP had moved SP.
"""

import os
import tempfile
import unittest

from picosim.loader import load_program

CASES = {
    'unaligned LDR': 'ldr r0, =0x20000001\n    ldr r1, [r0]',
    'unaligned STR': 'ldr r0, =0x20000002\n    str r1, [r0]',
    'LDM into a hole': 'ldr r0, =0x20041FF8\n    ldm r0!, {r1-r4}',
    'STM into a hole': 'ldr r0, =0x20041FF8\n    ldr r1, =0x11111111\n    stm r0!, {r1-r4}',
    'POP past SRAM': 'ldr r0, =0x20041FF8\n    mov sp, r0\n    pop {r1-r4}',
    'PUSH below SRAM': 'ldr r0, =0x20000008\n    mov sp, r0\n    push {r1-r4}',
    'unsimulated peripheral': 'ldr r0, =0x50000000\n    ldr r1, [r0]',
    'BX to ARM state': 'ldr r0, =0x20000100\n    bx r0',
    'UDF': 'udf #1',
}
WATCH = (0x20041FF8, 0x20041FFC, 0x20000000, 0x20000004)


def _load(body):
    d = tempfile.mkdtemp()
    path = os.path.join(d, 'prog.s')
    with open(path, 'w') as f:
        f.write(".syntax unified\n.thumb\n.global main\n.thumb_func\nmain:\n    movs r5, #7\n    "
                + body + "\n    bx lr\n")
    prog = load_program(path)
    prog.run_to_main()
    return prog


def _end(body, how):
    prog = _load(body)                  # kept alive: the core's callbacks hold the CPU weakly
    c = prog.cpu._core
    err = None
    try:
        if how == 'run':
            c.run(1000)
        else:
            for _ in range(200):
                c.step() if how == 'step' else c.step_cycle()
    except Exception as e:              # noqa: BLE001 - the fault is the point
        err = type(e).__name__
    mem = []
    for a in WATCH:
        try:
            mem.append(prog.cpu.read_word(a) if hasattr(prog.cpu, 'read_word') else c.read32(a))
        except Exception:               # noqa: BLE001
            mem.append(None)
    return {'cycles': c.cycles, 'steps': c.steps, 'm0': c.m0_cycles,
            'regs': [c.get_reg(i) for i in range(16)], 'mem': mem, 'fault': err is not None}


class FaultAgreementTest(unittest.TestCase):
    def test_every_fault_kind_ends_the_same_on_both_paths(self):
        for name, body in CASES.items():
            cyc = _end(body, 'cycle')
            self.assertTrue(cyc['fault'], name)
            for how in ('step', 'run'):
                with self.subTest(fault=name, path=how):
                    self.assertEqual(_end(body, how), cyc)

    def test_an_exit_is_not_run_twice(self):
        # the OS exit and putchar are host calls: a fault re-run must not repeat them
        prog = _load('movs r0, #72\n    bl putchar\n    movs r0, #3\n    pop {r4, pc}')
        prog.cpu.echo = False
        try:
            prog.cpu._core.run(1000)
        except BaseException:           # noqa: BLE001 - however it ends
            pass
        self.assertEqual(''.join(prog.cpu.printed), 'H')


if __name__ == '__main__':
    unittest.main()
