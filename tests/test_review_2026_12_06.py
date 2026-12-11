"""Review 2026-12-06 accuracy fixes (no board): what picosim does where it
used to answer silently or wrongly.

  * a byte/halfword access to GPIO, IO_BANK0, PADS, RESETS or SIO stops
    with "Not simulated" (it read 0 / dropped the store);
  * TIMER/UART/BUSCTRL narrow writes copy the value into every byte lane
    (RP2040 datasheet 2.1.4);
  * IO_IRQ_BANK0 and SIO_IRQ_PROCn are per core;
  * WFI wakes only on an exception that would preempt; SEVONPEND; SCR's
    SLEEPONEXIT is a "Not simulated" stop;
  * an exception's stack frame may be in SRAM's 0x21000000 view.
"""
import os
import tempfile
import unittest

from picosim.loader import load_program
from picosim.memory import replicate
from picosim.timer import Timer

HEADER = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"


def build(text):
    d = tempfile.mkdtemp()
    path = os.path.join(d, 'prog.s')
    with open(path, 'w') as f:
        f.write(HEADER + text + "\n")
    return load_program(path)


def main(body):
    return f".global main\n.thumb_func\nmain:\n{body}\n"


def handler(name, body="bx lr"):
    return f".global {name}\n.thumb_func\n{name}:\n{body}\n"


def run_error(prog, limit=10000):
    prog.run_to_main()
    try:
        prog.cpu._core.run(limit)
    except Exception as e:                       # noqa: BLE001 - the stop's message is what counts
        return str(e)
    return None


class NarrowIoTest(unittest.TestCase):
    def test_ldrb_from_sio_gpio_in_stops(self):
        msg = run_error(build(main("ldr r1, =0xD0000004\nldrb r0, [r1]\nbx lr")))
        self.assertIsNotNone(msg)
        self.assertTrue(msg.startswith("Not simulated"), msg)
        self.assertIn("LDRB", msg)

    def test_strh_to_pads_stops(self):
        msg = run_error(build(main("ldr r1, =0x4001C004\nmovs r0, #0\nstrh r0, [r1]\nbx lr")))
        self.assertIsNotNone(msg)
        self.assertTrue(msg.startswith("Not simulated"), msg)
        self.assertIn("STRH", msg)

    def test_word_access_still_works(self):
        prog = build(main("ldr r1, =0xD0000004\nldr r0, [r1]\nbx lr"))
        self.assertIsNone(run_error(prog))

    def test_narrow_write_fills_every_lane(self):
        self.assertEqual(replicate(0xAB, 1), 0xABABABAB)
        self.assertEqual(replicate(0x1234, 2), 0x12341234)
        t = Timer()
        written = []
        t.write32 = lambda addr, val: written.append((addr, val))
        t.write8(0x40054011, 0x5A)
        t.write16(0x40054012, 0xBEEF)
        self.assertEqual(written, [(0x40054010, 0x5A5A5A5A), (0x40054010, 0xBEEFBEEF)])


class PerCoreLinesTest(unittest.TestCase):
    def test_gpio_proc0_line_is_core_0s_only(self):
        prog = build(main("bx lr"))
        g = prog.cpu.gpio
        g.write32(0x40014100, 0x8 << 0)          # PROC0_INTE0: GP0 edge high
        g._int['proc0'][1][0] = 0x8              # PROC0_INTF0: forced, so the line is up now
        self.assertEqual(g.irq_lines(0), 1 << 13)
        self.assertEqual(g.irq_lines(1), 0)
        prog.cpu._irq_update()
        self.assertEqual(prog.cpu.bus.core_irq_lines(0) & (1 << 13), 1 << 13)
        self.assertEqual(prog.cpu.bus.core_irq_lines(1) & (1 << 13), 0)

    def test_sio_proc_lines_split(self):
        prog = build(main("bx lr"))
        s = prog.cpu.sio
        self.assertEqual(s.irq_lines(0) & (1 << 16), 0)
        self.assertEqual(s.irq_lines(1) & (1 << 15), 0)


class SleepTest(unittest.TestCase):
    def test_wfi_in_handler_not_woken_by_same_priority(self):
        """In a handler, WFI is not woken by an exception of the same
        priority (it could not preempt): the core sleeps until run() ends."""
        prog = build(handler("isr_systick", """
    ldr r1, =0xE000ED04
    ldr r2, =0x10000000
    str r2, [r1]          @ pend PendSV (same priority 0 as SysTick)
    wfi
    movs r6, #7
    bx lr""") + handler("isr_pendsv", "movs r5, #5\nbx lr") + main("""
    movs r5, #0
    movs r6, #0
    ldr r1, =0xE000E010
    ldr r2, =100
    str r2, [r1, #4]
    movs r2, #7
    str r2, [r1]
1:  cmp r6, #7
    bne 1b
    bx lr"""))
        c = prog.cpu._core
        prog.run_to_main()
        c.run(3000)
        self.assertTrue(c.sleeping)
        self.assertEqual(c.get_reg(5), 0)        # PendSV did not run before the WFI returned

    def test_sleeponexit_is_not_simulated(self):
        msg = run_error(build(main("ldr r1, =0xE000ED10\nmovs r0, #2\nstr r0, [r1]\nbx lr")))
        self.assertIsNotNone(msg)
        self.assertTrue(msg.startswith("Not simulated"), msg)
        self.assertIn("SLEEPONEXIT", msg)


class AliasStackTest(unittest.TestCase):
    def test_exception_frame_in_sram_alias(self):
        prog = build(handler("isr_svcall", "movs r5, #1\nbx lr") + main("""
    mov r7, sp
    ldr r0, =0x21010000
    mov sp, r0
    movs r5, #0
    svc #2
    mov sp, r7
    bx lr"""))
        self.assertIsNone(run_error(prog))
        self.assertEqual(prog.cpu._core.get_reg(5), 1)


if __name__ == '__main__':
    unittest.main()
