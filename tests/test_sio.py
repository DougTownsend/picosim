"""
SIO CPUID, the inter-core FIFOs and the spinlocks (picosim/sio.py, Stage 5
T2), against what campaign I measured on a Pico (hwfacts/dual_core.json).
"""

import json
import os
import tempfile
import unittest

from picosim.loader import load_program
from picosim.sio import SIO, SIO_BASE, CPUID, FIFO_ST, FIFO_WR, FIFO_RD, SPINLOCK_ST, SPINLOCK0

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _chip():
    with open(os.path.join(ROOT, 'hwfacts', 'dual_core.json')) as f:
        return json.load(f)['results']


class Who:
    def __init__(self):
        self.c = 0

    def __call__(self):
        return self.c


class SIOTest(unittest.TestCase):
    def setUp(self):
        self.who = Who()
        self.s = SIO(core_id=self.who)

    def rd(self, off, core=0):
        self.who.c = core
        return self.s.read32(SIO_BASE + off)

    def wr(self, off, val, core=0):
        self.who.c = core
        self.s.write32(SIO_BASE + off, val)

    def test_cpuid_is_the_accessing_core(self):
        self.assertEqual((self.rd(CPUID, 0), self.rd(CPUID, 1)), (0, 1))

    def test_fifo_depth_as_measured(self):
        # campaign I fifo_depth: core 0 writes 10 words, core 1 never reads
        chip = _chip()['fifo_depth']
        got = {'fifo_st_before': self.rd(FIFO_ST)}
        after = []
        for i in range(10):
            self.wr(FIFO_WR, i)
            after.append(self.rd(FIFO_ST))
        got['fifo_st_after_write'] = after
        got['empty_read'] = self.rd(FIFO_RD)
        got['fifo_st_after_empty_read'] = self.rd(FIFO_ST)
        self.wr(FIFO_ST, got['fifo_st_after_empty_read'])
        got['fifo_st_after_clear'] = self.rd(FIFO_ST)
        self.assertEqual(f"0x{got['fifo_st_before']:X}", chip['fifo_st_before'])
        self.assertEqual([f"0x{v:X}" for v in after], chip['fifo_st_after_write'])
        self.assertEqual(f"0x{got['empty_read']:08X}", chip['empty_read'])
        self.assertEqual(f"0x{got['fifo_st_after_empty_read']:X}", chip['fifo_st_after_empty_read'])
        self.assertEqual(f"0x{got['fifo_st_after_clear']:X}", chip['fifo_st_after_clear'])

    def test_each_core_reads_the_others_fifo(self):
        self.wr(FIFO_WR, 0x1234, core=0)
        self.assertEqual(self.rd(FIFO_ST, 1) & 1, 1)          # VLD for core 1
        self.assertEqual(self.rd(FIFO_ST, 0) & 1, 0)          # not for core 0
        self.assertEqual(self.rd(FIFO_RD, 1), 0x1234)
        self.wr(FIFO_WR, 0xBEEF, core=1)
        self.assertEqual(self.rd(FIFO_RD, 0), 0xBEEF)
        self.assertEqual(self.rd(FIFO_ST, 0) & 0xC, 0)        # no errors

    def test_spinlocks_as_measured(self):
        chip = _chip()['spinlock']
        lock31 = SPINLOCK0 + 4 * 31
        self.assertEqual(f"0x{self.rd(lock31, 1):08X}", chip['core1_claim'])
        self.assertEqual(f"0x{self.rd(lock31, 0):08X}", chip['core0_claim_while_held'])
        self.assertEqual(self.rd(SPINLOCK_ST) >> 31, 1)
        self.wr(lock31, 0, core=1)                            # any write releases
        self.assertEqual(self.rd(SPINLOCK_ST) >> 31, 0)
        self.assertEqual(f"0x{self.rd(lock31, 0):08X}", chip['core0_claim_after'])
        self.assertEqual(self.rd(SPINLOCK0 + 4 * 3), 1 << 3)  # each lock answers with its own bit

    def test_irq_lines_follow_vld_and_errors(self):
        self.assertEqual(self.s.irq_lines(), 0)
        self.wr(FIFO_WR, 7, core=0)
        self.assertEqual(self.s.irq_lines(), 1 << 16)         # SIO_IRQ_PROC1: data for core 1
        self.rd(FIFO_RD, 1)
        self.assertEqual(self.s.irq_lines(), 0)
        self.rd(FIFO_RD, 0)                                   # empty: ROE for core 0
        self.assertEqual(self.s.irq_lines(), 1 << 15)


class SIOProgramTest(unittest.TestCase):
    """A program on core 0 reaches the block through the bus."""

    def test_cpuid_and_a_spinlock_from_code(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'a.s')
        with open(p, 'w') as f:
            f.write(""".syntax unified
.thumb
.global main
.thumb_func
main:
    ldr r3, =0xD0000000
    ldr r0, [r3]                @ CPUID
    ldr r3, =0xD0000104
    ldr r1, [r3]                @ claim SPINLOCK1
    ldr r2, [r3]                @ claimed already
    str r2, [r3]                @ release
    bx lr
""")
        prog = load_program(p)
        prog.run_to_main()
        c = prog.cpu._core
        c.run(100)
        self.assertEqual((c.get_reg(0), c.get_reg(1), c.get_reg(2)), (0, 2, 0))
        self.assertEqual(prog.cpu.sio.locks, 0)


if __name__ == '__main__':
    unittest.main()
