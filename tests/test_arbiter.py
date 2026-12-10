"""Direct unit tests for picosim/arbiter.py (bus contention between the two
cores).  tests/test_contention.py checks the whole rule against campaign
I's measured loops; these check each piece on its own: port_of, accesses,
Arbiter.winner/grant and BusCtrl's register."""

import unittest

from picosim import arbiter as A
from picosim.arbiter import Arbiter, BusCtrl, port_of, accesses


class FakeCore:
    """Just what accesses() reads: pc, read16 and get_reg."""

    def __init__(self, hw, pc=0x10000100, regs=None):
        self.pc = pc
        self.hw = hw
        self.regs = regs or {}

    def read16(self, addr):
        if self.hw is None:
            raise RuntimeError("not memory")
        assert addr == self.pc
        return self.hw

    def get_reg(self, n):
        return self.regs.get(n, 0)


class PortOfTest(unittest.TestCase):
    def test_striped_sram_banks_by_address_bits_3_2(self):
        for i, bank in enumerate((0, 1, 2, 3, 0)):
            self.assertEqual(port_of(0x20000000 + 4 * i), bank)
        self.assertEqual(port_of(0x2003FFFC), 3)

    def test_scratch_banks(self):
        self.assertEqual(port_of(0x20040000), 4)
        self.assertEqual(port_of(0x20040FFC), 4)
        self.assertEqual(port_of(0x20041000), 5)
        self.assertEqual(port_of(0x20041FFC), 5)
        self.assertIsNone(port_of(0x20042000))

    def test_non_striped_alias_by_64k_bank(self):
        self.assertEqual(port_of(0x21000000), 0)
        self.assertEqual(port_of(0x2100FFFC), 0)
        self.assertEqual(port_of(0x21010000), 1)
        self.assertEqual(port_of(0x2103FFFC), 3)
        self.assertIsNone(port_of(0x21040000))

    def test_rom_apb_and_uncontended(self):
        self.assertEqual(port_of(0x0), A.PORT_ROM)
        self.assertEqual(port_of(0x3FFF), A.PORT_ROM)
        self.assertEqual(port_of(0x40014000), A.PORT_APB)
        self.assertEqual(port_of(0x4FFFFFFF), A.PORT_APB)
        for addr in (0x4000, 0x10000000, 0x50000000, 0xD0000000, 0xE000E010):
            self.assertIsNone(port_of(addr), hex(addr))

    def test_address_wraps_to_32_bits(self):
        self.assertEqual(port_of(0x1_20000004), 1)

    def test_every_port_has_a_name(self):
        for addr in (0x20000000, 0x20000004, 0x20000008, 0x2000000C, 0x20040000, 0x20041000, 0, 0x40000000):
            self.assertIn(port_of(addr), A.PORT_NAMES)


class AccessesTest(unittest.TestCase):
    def test_ldr_literal_is_word_aligned_from_pc_plus_4(self):
        # ldr r0, [pc, #8] at 0x10000102: (0x10000106 & ~3) + 8
        self.assertEqual(accesses(FakeCore(0x4802, pc=0x10000102)), [(1, 0x1000010C, False)])

    def test_register_offset_load_and_store(self):
        regs = {1: 0x20000000, 2: 0x10}
        # str r0, [r1, r2] = 0x5088; ldr r0, [r1, r2] = 0x5888; ldrb = 0x5C88; strh = 0x5288
        self.assertEqual(accesses(FakeCore(0x5088, regs=regs)), [(1, 0x20000010, True)])
        self.assertEqual(accesses(FakeCore(0x5288, regs=regs)), [(1, 0x20000010, True)])
        self.assertEqual(accesses(FakeCore(0x5888, regs=regs)), [(1, 0x20000010, False)])
        self.assertEqual(accesses(FakeCore(0x5C88, regs=regs)), [(1, 0x20000010, False)])

    def test_immediate_offsets_scale_by_size(self):
        regs = {1: 0x20000000}
        # str r0, [r1, #4] (word, imm5=1); strb r0, [r1, #1]; strh r0, [r1, #2]
        self.assertEqual(accesses(FakeCore(0x6048, regs=regs)), [(1, 0x20000004, True)])
        self.assertEqual(accesses(FakeCore(0x7048, regs=regs)), [(1, 0x20000001, True)])
        self.assertEqual(accesses(FakeCore(0x8048, regs=regs)), [(1, 0x20000002, True)])
        # ldr r0, [r1, #4]
        self.assertEqual(accesses(FakeCore(0x6848, regs=regs)), [(1, 0x20000004, False)])

    def test_sp_relative(self):
        regs = {13: 0x20041F00}
        self.assertEqual(accesses(FakeCore(0x9002, regs=regs)), [(1, 0x20041F08, True)])   # str r0, [sp, #8]
        self.assertEqual(accesses(FakeCore(0x9802, regs=regs)), [(1, 0x20041F08, False)])  # ldr r0, [sp, #8]

    def test_ldm_stm_one_access_per_register(self):
        regs = {0: 0x20000000}
        # stmia r0!, {r1, r2, r3} = 0xC00E; ldmia r0!, {r1, r2} = 0xC806
        self.assertEqual(accesses(FakeCore(0xC00E, regs=regs)),
                         [(1, 0x20000000, True), (2, 0x20000004, True), (3, 0x20000008, True)])
        self.assertEqual(accesses(FakeCore(0xC806, regs=regs)),
                         [(1, 0x20000000, False), (2, 0x20000004, False)])

    def test_push_writes_below_sp_lowest_first(self):
        regs = {13: 0x20042000}
        # push {r4, lr} = 0xB510: two words at SP-8, SP-4
        self.assertEqual(accesses(FakeCore(0xB510, regs=regs)),
                         [(1, 0x20041FF8, True), (2, 0x20041FFC, True)])

    def test_pop_reads_from_sp_up(self):
        regs = {13: 0x20041FF8}
        # pop {r4, pc} = 0xBD10
        self.assertEqual(accesses(FakeCore(0xBD10, regs=regs)),
                         [(1, 0x20041FF8, False), (2, 0x20041FFC, False)])

    def test_no_data_access(self):
        for hw in (0x2001, 0x1840, 0x4770, 0xBF00, 0xE7FE, 0xF000):   # movs, adds, bx lr, nop, b, BL prefix
            self.assertEqual(accesses(FakeCore(hw)), [], hex(hw))

    def test_unreadable_pc_gives_none(self):
        self.assertEqual(accesses(FakeCore(None)), [])


class WinnerTest(unittest.TestCase):
    def test_higher_priority_wins(self):
        a = Arbiter(lambda: A.PRIO_PROC1)
        self.assertEqual(a.winner(0, 0, 1), 1)
        self.assertEqual(a.winner(0, 1, 0), 1)
        a = Arbiter(lambda: A.PRIO_PROC0)
        self.assertEqual(a.winner(0, 0, 1), 0)

    def test_equal_priority_least_recently_granted_wins(self):
        for prio in (0, A.PRIO_PROC0 | A.PRIO_PROC1):
            a = Arbiter(lambda: prio)
            self.assertEqual(a.winner(0, 0, 1), 0)            # neither granted yet: core 0
            a.last[(0, 0)] = 5
            self.assertEqual(a.winner(0, 0, 1), 1)
            a.last[(0, 1)] = 7
            self.assertEqual(a.winner(0, 0, 1), 0)
            self.assertEqual(a.winner(1, 0, 1), 0)            # another port: its own history


class GrantTest(unittest.TestCase):
    def test_uncontended_address_never_waits(self):
        a = Arbiter()
        self.assertEqual(a.grant(0, 10, 0x10000000, False), 10)
        self.assertEqual(a.grant(1, 10, 0xD0000000, False), 10)
        self.assertEqual(a.waits, [0, 0])
        self.assertEqual(a.granted, {})

    def test_same_bank_same_cycle_waits_one(self):
        a = Arbiter()
        self.assertEqual(a.grant(0, 10, 0x20000000, False), 10)
        self.assertEqual(a.grant(1, 10, 0x20000010, True), 11)   # bank 0 again
        self.assertEqual(a.waits, [0, 1])
        self.assertEqual(a.log, [(1, 10, 1, 0)])

    def test_other_bank_or_other_cycle_does_not_wait(self):
        a = Arbiter()
        a.grant(0, 10, 0x20000000, False)
        self.assertEqual(a.grant(1, 10, 0x20000004, False), 10)  # bank 1
        self.assertEqual(a.grant(1, 11, 0x20000000, False), 11)  # bank 0, next cycle
        self.assertEqual(a.waits, [0, 0])

    def test_same_core_twice_does_not_wait(self):
        a = Arbiter()
        a.grant(0, 10, 0x20000000, False)
        self.assertEqual(a.grant(0, 10, 0x20000000, False), 10)

    def test_apb_busy_for_its_data_phase(self):
        a = Arbiter()
        self.assertEqual(a.grant(0, 0, 0x40014000, False), 0)
        self.assertEqual(a.apb_free, A.APB_BUSY_LOAD)
        self.assertEqual(a.grant(1, 1, 0x40054000, True), A.APB_BUSY_LOAD)
        self.assertEqual(a.apb_free, A.APB_BUSY_LOAD + A.APB_BUSY_STORE)
        self.assertEqual(a.waits, [0, A.APB_BUSY_LOAD - 1])
        self.assertEqual(a.log[-1][3], A.PORT_APB)

    def test_apb_busy_times_come_from_timing(self):
        from picosim.timing import APB_LOAD_EXTRA, APB_STORE_EXTRA
        self.assertEqual((A.APB_BUSY_LOAD, A.APB_BUSY_STORE), (1 + APB_LOAD_EXTRA, 1 + APB_STORE_EXTRA))

    def test_log_is_trimmed(self):
        a = Arbiter()
        for i in range(300):                # 2 cycles apart: core 1's late grant never meets core 0
            a.grant(0, 2 * i, 0x20000000, False)
            a.grant(1, 2 * i, 0x20000000, False)
        self.assertLessEqual(len(a.log), 256)
        self.assertEqual(a.waits, [0, 300])
        self.assertEqual(a.log[-1], (1, 598, 1, 0))

    def test_copy_from_is_independent(self):
        a = Arbiter()
        a.grant(0, 5, 0x20000000, False)
        a.grant(1, 5, 0x20000000, False)
        b = Arbiter()
        b.copy_from(a)
        self.assertEqual((b.granted, b.last, b.apb_free, b.waits, b.log),
                         (a.granted, a.last, a.apb_free, a.waits, a.log))
        b.grant(1, 20, 0x40000000, False)
        b.grant(0, 20, 0x40000000, False)
        self.assertNotEqual(a.waits, b.waits)
        self.assertNotEqual(a.apb_free, b.apb_free)

    def test_reset(self):
        a = Arbiter()
        a.grant(0, 5, 0x40000000, True)
        a.grant(1, 5, 0x40000000, True)
        a.reset()
        self.assertEqual((a.granted, a.last, a.apb_free, a.waits, a.log), ({}, {}, 0, [0, 0], []))


class BusCtrlTest(unittest.TestCase):
    def setUp(self):
        self.b = BusCtrl()
        self.base = A.BUSCTRL_BASE

    def test_reset_value_and_ack(self):
        self.assertEqual(self.b.read32(self.base), 0)
        self.assertEqual(self.b.read32(self.base + A.BUS_PRIORITY_ACK), 1)

    def test_write_keeps_only_the_four_priority_bits(self):
        self.b.write32(self.base, 0xFFFFFFFF)
        self.assertEqual(self.b.read32(self.base), A.PRIO_MASK)

    def test_atomic_aliases(self):
        b, base = self.b, self.base
        b.write32(base, A.PRIO_PROC0)
        b.write32(base + 0x2000, A.PRIO_PROC1)               # SET
        self.assertEqual(b.value, A.PRIO_PROC0 | A.PRIO_PROC1)
        b.write32(base + 0x3000, A.PRIO_PROC0)               # CLR
        self.assertEqual(b.value, A.PRIO_PROC1)
        b.write32(base + 0x1000, A.PRIO_PROC0 | A.PRIO_PROC1)  # XOR
        self.assertEqual(b.value, A.PRIO_PROC0)
        b.write32(base + 0x2000, 0xFFFF0000)                 # bits outside the mask: no change
        self.assertEqual(b.value, A.PRIO_PROC0)

    def test_ack_is_not_writable(self):
        self.b.write32(self.base + A.BUS_PRIORITY_ACK, 0)
        self.assertEqual(self.b.read32(self.base + A.BUS_PRIORITY_ACK), 1)
        self.assertEqual(self.b.value, 0)

    def test_handles_register_and_aliases_only(self):
        b, base = self.b, self.base
        for off in (0, 4, 0x1000, 0x2004, 0x3000):
            self.assertTrue(b.handles(base + off), hex(off))
        for off in (8, 0x1008, 0x4000, -4):
            self.assertFalse(b.handles(base + off), hex(off))

    def test_narrow_writes_fill_every_byte_lane(self):
        self.b.write8(self.base + 1, 0x11)       # 0x11111111 & mask
        self.assertEqual(self.b.value, A.PRIO_PROC0 | A.PRIO_PROC1 | A.PRIO_DMA_R | A.PRIO_DMA_W)
        self.b.write16(self.base, 0x0010)        # 0x00100010 & mask
        self.assertEqual(self.b.value, A.PRIO_PROC1)

    def test_narrow_reads(self):
        self.b.write32(self.base, A.PRIO_PROC1 | A.PRIO_DMA_W)   # 0x1010
        self.assertEqual(self.b.read8(self.base), 0x10)
        self.assertEqual(self.b.read8(self.base + 1), 0x10)
        self.assertEqual(self.b.read16(self.base), 0x1010)
        self.assertEqual(self.b.read16(self.base + 2), 0)

    def test_copy_from(self):
        other = BusCtrl()
        other.write32(other.base if hasattr(other, 'base') else A.BUSCTRL_BASE, A.PRIO_PROC1)
        self.b.copy_from(other)
        self.assertEqual(self.b.value, A.PRIO_PROC1)


if __name__ == '__main__':
    unittest.main()
