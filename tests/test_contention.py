"""
Stage 5 T5: bus contention between the two cores (picosim/arbiter.py).

The chip's numbers come from campaign I (hwfacts/dual_core.json,
contention and contention_2, measured 2026-12-03).  Each case here runs the
same loops as the board did: core 1 hammers an address in an 8x unrolled
loop (or sleeps), core 0 times 8 x 8 loads with SysTick, 8 times, at
BUS_PRIORITY equal / PROC0 high / PROC1 high.  picosim must cost core 0 the
same extra cycles as the chip (the median of the last 7 repeats; the first
one starts at an arbitrary phase on the chip too).
"""

import json
import os
import statistics
import tempfile
import unittest

from picosim.loader import load_program
from picosim.arbiter import Arbiter, port_of, accesses, PORT_APB, PORT_ROM

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACTS = os.path.join(ROOT, 'hwfacts', 'dual_core.json')

A = 0x20020000                # core 0's loads (striped bank 0)
APB = 0x40014000              # IO_BANK0 GPIO0_STATUS (picosim simulates it; the chip used SYSINFO)
PRIO = {'equal': 0, 'core0_high': 0x1, 'core1_high': 0x10}

C1_BODY = {'load': "    ldr r1, [r2]\n" * 8,
           'load_gap': "    ldr r1, [r2]\n    nop\n" * 8}
C0_BODY = {'plain': "    ldr r6, [r3]\n" * 8,
           'gap': "    ldr r6, [r3]\n    nop\n" * 8}


def _program(c0kind, a, c1mode, t, prio):
    launch = "" if c1mode == 'sleep' else """
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
"""
    return HDR + f"""
.bss
.align 2
results: .space 32
.text
.global core1_entry
.thumb_func
core1_entry:
    ldr r2, =0x{t:08X}
1:
{C1_BODY.get(c1mode, '')}
    b 1b
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr  r0, =0x40030000          @ BUSCTRL BUS_PRIORITY
    ldr  r1, =0x{prio:X}
    str  r1, [r0]
    ldr  r0, =0xE000E014          @ SYST_RVR
    ldr  r1, =0xFFFFFF
    str  r1, [r0]
    ldr  r0, =0xE000E010          @ SYST_CSR: on, processor clock
    movs r1, #5
    str  r1, [r0]
{launch}
    ldr  r1, =0xE000E018          @ SYST_CVR
    ldr  r3, =0x{a:08X}
    ldr  r2, =results
    movs r4, #8
9:  ldr  r6, =2000
1:  subs r6, #1
    bne  1b
    movs r5, #8
    ldr  r7, [r1]
2:
{C0_BODY[c0kind]}
    subs r5, #1
    bne  2b
    ldr  r6, [r1]
    subs r7, r7, r6
    str  r7, [r2]
    adds r2, #4
    subs r4, #1
    bne  9b
    movs r0, #0
    pop  {{r4-r7, pc}}
"""


def measure(c0kind, a, c1mode, t, prio='equal'):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'prog.s')
    with open(p, 'w') as f:
        f.write(_program(c0kind, a, c1mode, t, PRIO[prio]))
    prog = load_program(p)
    prog.run_to_main()
    prog.cpu.echo = False
    prog.cpu.run_cores(2_000_000)
    c0 = prog.cpu.cores[0]
    assert c0.halted, "core 0's main did not return"
    base = next(addr for addr, n in prog.cpu.sym_map.items() if n == 'results')
    return [c0.read32(base + 4 * i) & 0xFFFFFF for i in range(8)]


def extra(c0kind, a, c1mode, t, prio='equal'):
    alone = statistics.median(measure(c0kind, a, 'sleep', a, prio)[1:])
    both = statistics.median(measure(c0kind, a, c1mode, t, prio)[1:])
    return both - alone


def chip(name, group='dual_core.contention_2'):
    """The chip's median cycles for 64 loads (the last 7 repeats)."""
    with open(FACTS) as f:
        facts = {x['id']: x['value'] for x in json.load(f)['facts']}
    return statistics.median(facts[group][name]['cycles_64_loads'][1:])


def chip_extra(name, alone):
    return chip(name) - chip(*alone)


PLAIN = ('sram_alone', 'dual_core.contention')      # 153
GAP = ('equal.gap0_alone',)                         # 217
APB_ALONE = ('apb_alone', 'dual_core.contention')   # 281


class ChipContentionTest(unittest.TestCase):
    """picosim's two cores cost what the chip's did (campaign I)."""

    def check(self, got, want, tol=1):
        self.assertLessEqual(abs(got - want), tol, f"picosim +{got}, chip +{want}")

    def test_same_bank_back_to_back_costs_nothing(self):
        # both cores load back to back from one bank: they fall into step
        self.check(extra('plain', A, 'load', A + 0x10), chip('sram_same_bank', 'dual_core.contention') - chip(*PLAIN))
        self.check(extra('plain', A, 'load', A), chip('sram_same_word', 'dual_core.contention') - chip(*PLAIN))

    def test_other_bank_never_clashes(self):
        for prio in PRIO:
            self.assertEqual(extra('plain', A, 'load_gap', A + 4, prio), 0, prio)
            self.assertEqual(extra('gap', A, 'load', A + 4, prio), 0, prio)

    def test_equal_priority(self):
        self.check(extra('gap', A, 'load', A + 0x10), chip_extra('equal.gap0_same_bank', GAP))
        self.check(extra('plain', A, 'load_gap', A + 0x10), chip_extra('equal.gap1_same_bank', PLAIN))

    def test_core0_high_never_waits(self):
        self.assertEqual(extra('gap', A, 'load', A + 0x10, 'core0_high'), 0)
        self.assertEqual(extra('plain', A, 'load_gap', A + 0x10, 'core0_high'), 0)

    def test_core1_high(self):
        self.check(extra('gap', A, 'load', A + 0x10, 'core1_high'), chip_extra('core1_high.gap0_same_bank', GAP))
        self.check(extra('plain', A, 'load_gap', A + 0x10, 'core1_high'), chip_extra('core1_high.gap1_same_bank', PLAIN))

    def test_apb_bridge_one_at_a_time(self):
        for prio in PRIO:
            self.check(extra('plain', APB, 'load', APB, prio), chip_extra(f'{prio}.apb_both', APB_ALONE), tol=2)


class ArbiterUnitTest(unittest.TestCase):
    def test_ports(self):
        self.assertEqual(port_of(0x20000000), 0)
        self.assertEqual(port_of(0x20000004), 1)
        self.assertEqual(port_of(0x20000010), 0)
        self.assertEqual(port_of(0x20040000), 4)
        self.assertEqual(port_of(0x20041FFC), 5)
        self.assertEqual(port_of(0x21010000), 1)
        self.assertEqual(port_of(0x00000100), PORT_ROM)
        self.assertEqual(port_of(0x40014000), PORT_APB)
        self.assertIsNone(port_of(0xD0000000))           # SIO: each core's own IOPORT
        self.assertIsNone(port_of(0xE000E018))           # PPB: the core's own
        self.assertIsNone(port_of(0x10000000))           # XIP: not measured yet

    def test_least_recently_granted_wins(self):
        a = Arbiter()
        a.grant(0, 10, 0x20000000, False)
        a.grant(1, 12, 0x20000000, False)
        self.assertEqual(a.winner(0, 0, 1), 0)           # core 0 was served longer ago
        a.grant(0, 14, 0x20000000, False)
        self.assertEqual(a.winner(0, 0, 1), 1)

    def test_priority_wins(self):
        a = Arbiter(priority=lambda: 0x10)
        a.grant(1, 10, 0x20000000, False)
        self.assertEqual(a.winner(0, 0, 1), 1)

    def test_loser_waits_one_cycle(self):
        a = Arbiter()
        self.assertEqual(a.grant(0, 10, 0x20000000, False), 10)
        self.assertEqual(a.grant(1, 10, 0x20000010, False), 11)
        self.assertEqual(a.grant(1, 10, 0x20000004, False), 10)   # another bank: no wait
        self.assertEqual(a.waits, [0, 1])

    def test_apb_busy(self):
        a = Arbiter()
        self.assertEqual(a.grant(0, 10, 0x40014000, False), 10)
        self.assertEqual(a.grant(1, 11, 0x40014000, False), 13)  # a load holds it 3 cycles
        self.assertEqual(a.grant(0, 13, 0x40014000, True), 16)
        self.assertEqual(a.grant(1, 17, 0x40014000, False), 20)  # a store holds it 4

    def test_accesses_decode(self):
        class C:
            pc = 0x10000100
            regs = [0x20000000, 0x10, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x20041000, 0, 0]
            mem = {}

            def read16(self, a):
                return self.mem[a]

            def get_reg(self, n):
                return self.regs[n]
        c = C()
        c.mem[c.pc] = 0x5840            # ldr r0, [r0, r1]
        self.assertEqual(accesses(c), [(1, 0x20000010, False)])
        c.mem[c.pc] = 0x6048            # str r0, [r1, #4]
        self.assertEqual(accesses(c), [(1, 0x14, True)])
        c.mem[c.pc] = 0xB430            # push {r4, r5}
        self.assertEqual(accesses(c), [(1, 0x20040FF8, True), (2, 0x20040FFC, True)])
        c.mem[c.pc] = 0xC806            # ldm r0!, {r1, r2}
        self.assertEqual(accesses(c), [(1, 0x20000000, False), (2, 0x20000004, False)])
        c.mem[c.pc] = 0x4801            # ldr r0, [pc, #4]
        self.assertEqual(accesses(c), [(1, 0x10000108, False)])
        c.mem[c.pc] = 0x1840            # adds r0, r0, r1
        self.assertEqual(accesses(c), [])


class BusCtrlTest(unittest.TestCase):
    def test_bus_priority_register(self):
        from picosim.arbiter import BusCtrl
        b = BusCtrl()
        b.write32(0x40030000, 0xFFFFFFFF)
        self.assertEqual(b.read32(0x40030000), 0x1111)
        b.write32(0x40033000, 0x1)                       # CLR alias
        self.assertEqual(b.read32(0x40030000), 0x1110)
        b.write32(0x40031000, 0x10)                      # XOR alias
        self.assertEqual(b.read32(0x40030000), 0x1100)
        self.assertEqual(b.read32(0x40030004), 1)        # BUS_PRIORITY_ACK


class SingleCoreUnchangedTest(unittest.TestCase):
    def test_core1_asleep_no_waits(self):
        r = measure('plain', A, 'sleep', A)
        self.assertEqual(len(set(r[1:])), 1)


if __name__ == '__main__':
    unittest.main()
