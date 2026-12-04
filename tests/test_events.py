"""
Stage 5 T2: WFE/SEV between the two cores, as campaign I measured on a Pico
(hwfacts/dual_core.json, 2026-12-03):
  * SEV on one core sets both cores' event registers;
  * woken from WFE by an event, the event register stays set, so the next
    WFE goes straight on (wfe_latch: one SEV gives two passes);
  * a FIFO write sends no event (fifo_wake: core 1 slept through it).
"""

import unittest

from picosim._picosim_core import System, FLASH_BASE

SEV, WFE, B_SELF = b'\x40\xbf', b'\x20\xbf', b'\xfe\xe7'
CORE1_CODE = FLASH_BASE + 0x40


def _two_cores():
    s = System()
    c0, c1 = s.cores
    c0.load_memory(SEV + B_SELF, FLASH_BASE)
    c0.load_memory(WFE + WFE + B_SELF, CORE1_CODE)
    c0.pc, c1.pc = FLASH_BASE, CORE1_CODE
    c1.parked = False
    c1.write32(0xE000E100, 1)                    # an IRQ enabled: WFE really sleeps
    return s, c0, c1


class EventTest(unittest.TestCase):
    def test_wfe_sleeps_without_an_event(self):
        s, c0, c1 = _two_cores()
        c1.step()
        self.assertTrue(c1.sleeping)
        c1.step()                                # nothing has happened: still asleep
        self.assertTrue(c1.sleeping)
        self.assertEqual(c1.pc, CORE1_CODE + 2)

    def test_sev_on_core_0_wakes_core_1_and_latches(self):
        s, c0, c1 = _two_cores()
        c1.step()                                # first WFE: asleep
        self.assertTrue(c1.sleeping)
        c0.step()                                # SEV
        self.assertEqual(s.bus.sev_count, 1)
        self.assertTrue(c0.event_reg)            # its own register too
        c1.step()                                # wakes; the second WFE goes straight on
        self.assertFalse(c1.sleeping)
        self.assertEqual(c1.pc, CORE1_CODE + 4)  # at B .
        self.assertFalse(c1.event_reg)           # the second WFE used it

    def test_sev_before_wfe_is_remembered(self):
        s, c0, c1 = _two_cores()
        c0.step()                                # SEV first
        c1.step()                                # WFE: the event is there, it goes on
        self.assertFalse(c1.sleeping)
        self.assertEqual(c1.pc, CORE1_CODE + 2)
        c1.step()                                # the second WFE: nothing left, it sleeps
        self.assertTrue(c1.sleeping)

    def test_a_fifo_write_is_not_an_event(self):
        # the SIO block is Python's; here only the core's side: a store to
        # FIFO_WR from core 0 must not touch the bus's SEV count
        s, c0, c1 = _two_cores()
        c0.peripheral_write = lambda addr, v, n: None
        c1.step()
        c0.write32(0xD0000054, 0x55)
        c1.step()
        self.assertTrue(c1.sleeping)
        self.assertEqual(s.bus.sev_count, 0)


if __name__ == '__main__':
    unittest.main()
