"""Stage 4 peripherals: TIMER (timer.py), UART0 (uart.py) and the GPIO
interrupt (IO_IRQ_BANK0), with the numbers measured on a Pico where there
are some (hwfacts/peripherals/timer.json, uart.json)."""

import json
import os
import tempfile
import unittest

from picosim.cpu import SimulatorError
from picosim.loader import load_program
from picosim.timer import Timer, CLK_PER_US, TIMER_IRQ_DELAY
from picosim.uart import Uart

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HEADER = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"
TIMER, UART = 0x40054000, 0x40034000


def build(text):
    d = tempfile.mkdtemp()
    path = os.path.join(d, 'prog.s')
    with open(path, 'w') as f:
        f.write(HEADER + text + "\n")
    prog = load_program(path)
    prog.run_to_main()
    return prog


class Clock:
    def __init__(self):
        self.t = 0

    def __call__(self):
        return self.t


class TimerTest(unittest.TestCase):
    def test_counts_microseconds_of_rp2040_cycles(self):
        clk = Clock()
        t = Timer(clk)
        clk.t = 125 * 1000 + 124
        self.assertEqual(t.read32(TIMER + 0x28), 1000)          # TIMERAWL
        with open(os.path.join(ROOT, 'hwfacts', 'peripherals', 'timer.json')) as f:
            facts = {x['id']: x['value'] for x in json.load(f)['facts']}
        self.assertAlmostEqual(facts['timer.cycles_per_tick'], CLK_PER_US, delta=0.01)

    def test_timelr_latches_timehr(self):
        """Measured: TIMEHR keeps the high word the TIMELR read latched."""
        clk = Clock()
        t = Timer(clk)
        t.write32(TIMER + 0x00, 1)                  # TIMEHW
        t.write32(TIMER + 0x04, 0xFFFFFFF0)         # TIMELW: sets the time
        self.assertEqual(t.read32(TIMER + 0x0C), 0xFFFFFFF0)
        clk.t = 125 * 0x20                          # the low word carries
        self.assertEqual(t.read32(TIMER + 0x08), 1)             # still the latched high word
        self.assertEqual(t.read32(TIMER + 0x24), 2)             # TIMERAWH has moved on
        self.assertEqual(t.read32(TIMER + 0x0C), 0x10)
        self.assertEqual(t.read32(TIMER + 0x08), 2)

    def test_alarm_arms_fires_and_interrupts(self):
        clk = Clock()
        t = Timer(clk)
        t.write32(TIMER + 0x38, 0b0100)              # INTE: alarm 2
        t.write32(TIMER + 0x18, 40)                  # ALARM2 at 40 us
        self.assertEqual(t.read32(TIMER + 0x20), 0b0100)        # ARMED
        self.assertEqual(t.next_event(0), 40 * 125)
        clk.t = 40 * 125 - 1
        t.advance()
        self.assertEqual(t.irq_lines(), 0)
        clk.t = 40 * 125
        t.advance()
        self.assertEqual(t.read32(TIMER + 0x20), 0)             # disarmed when it fires
        self.assertEqual(t.read32(TIMER + 0x34), 0b0100)        # INTR sets at the tick ...
        self.assertEqual(t.irq_lines(), 0)                      # ... the line reaches the NVIC later
        self.assertEqual(t.next_event(clk.t), 40 * 125 + TIMER_IRQ_DELAY)
        clk.t = 40 * 125 + TIMER_IRQ_DELAY
        self.assertEqual(t.irq_lines(), 0b0100)                 # TIMER_IRQ_2 = IRQ 2
        t.write32(TIMER + 0x34, 0b0100)                         # write 1 to clear
        self.assertEqual(t.irq_lines(), 0)

    def test_intf_forces(self):
        t = Timer(Clock())
        t.write32(TIMER + 0x38, 1)
        t.write32(TIMER + 0x3C, 1)
        self.assertEqual(t.read32(TIMER + 0x40), 1)             # INTS

    def test_pause(self):
        clk = Clock()
        t = Timer(clk)
        clk.t = 125 * 10
        t.write32(TIMER + 0x30, 1)
        clk.t = 125 * 50
        self.assertEqual(t.read32(TIMER + 0x28), 10)
        t.write32(TIMER + 0x30, 0)
        clk.t = 125 * 55
        self.assertEqual(t.read32(TIMER + 0x28), 15)

    def test_timer_delay_program(self):
        """A delay loop on TIMERAWL waits the same microseconds as on a Pico."""
        prog = build(""".global main
.thumb_func
main:
    ldr r0, =0x40054028
    ldr r1, [r0]
    adds r1, #200
1:  ldr r2, [r0]
    cmp r2, r1
    blo 1b
    bx lr""")
        c = prog.cpu._core
        start = c.m0_cycles
        c.run(100000)
        self.assertTrue(c.halted)
        self.assertGreaterEqual(c.m0_cycles - start, 200 * 125)
        self.assertLess(c.m0_cycles - start, 201 * 125 + 20)

    def test_alarm_interrupt_program(self):
        prog = build(""".global isr_irq0
.thumb_func
isr_irq0:
    ldr r0, =0x40054034
    movs r1, #1
    str r1, [r0]
    adds r7, #1
    bx lr
.global main
.thumb_func
main:
    movs r7, #0
    ldr r0, =0x40054038
    movs r1, #1
    str r1, [r0]
    ldr r0, =0xE000E100
    str r1, [r0]
    ldr r0, =0x40054010
    ldr r1, =30
    str r1, [r0]
1:  wfi
    cmp r7, #1
    blt 1b
    bx lr""")
        c = prog.cpu._core
        c.run(100000)
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(7), 1)
        entry = [e for e in c.exceptions(8) if e['kind'] == 'entry'][0]
        self.assertEqual(entry['n'], 16)
        self.assertGreaterEqual(entry['time'], 30 * 125)

    def test_alarm_interrupts_a_busy_loop(self):
        # 2026-12-03: an ALARM0 write brought bus.next_event forward but the
        # core kept its old next_check, so a busy loop (no WFI) never took it.
        prog = build(""".global isr_irq0
.thumb_func
isr_irq0:
    ldr r0, =0x40054034
    movs r1, #1
    str r1, [r0]
    adds r7, #1
    bx lr
.global main
.thumb_func
main:
    movs r7, #0
    ldr r0, =0x40054038
    movs r1, #1
    str r1, [r0]
    ldr r0, =0xE000E100
    str r1, [r0]
    ldr r0, =0x40054010
    ldr r1, =30
    str r1, [r0]
1:  cmp r7, #1
    blt 1b
    bx lr""")
        c = prog.cpu._core
        c.run(100000)
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(7), 1)
        entry = [e for e in c.exceptions(8) if e['kind'] == 'entry'][0]
        self.assertEqual(entry['n'], 16)
        self.assertLess(entry['time'], 30 * 125 + 30)      # taken on time, not late

    def test_in_reset_stops(self):
        prog = build(""".global main
.thumb_func
main:
    ldr r0, =0x4000E000      @ RESETS_RESET SET alias
    ldr r1, =0x200000
    str r1, [r0]
    ldr r0, =0x40054028
    ldr r0, [r0]
    bx lr""")
        with self.assertRaises(SimulatorError) as cm:
            prog.cpu._core.run(100)
        self.assertIn("bit 21", str(cm.exception))


SEND_HI = """.global main
.thumb_func
main:
    push {{lr}}
    {gp0}
    ldr r0, =0x40034000
    movs r1, #67
    str r1, [r0, #0x24]         @ IBRD: 115200 baud at 125 MHz
    movs r1, #52
    str r1, [r0, #0x28]         @ FBRD
    movs r1, #0x70
    str r1, [r0, #0x2C]         @ LCR_H: 8 bits, FIFOs on
    ldr r1, =0x301
    str r1, [r0, #0x30]         @ CR: UARTEN, TXE, RXE
    movs r1, #'H'
    str r1, [r0]
    movs r1, #'i'
    str r1, [r0]
    ldr r2, [r0, #0x18]         @ UARTFR right away
1:  ldr r3, [r0, #0x18]
    movs r4, #8
    tst r3, r4                  @ wait until not BUSY
    bne 1b
    pop {{pc}}"""
GP0_UART = "ldr r0, =0x40014004\nmovs r1, #2\nstr r1, [r0]"


class UartTest(unittest.TestCase):
    def test_sends_to_the_console(self):
        prog = build(SEND_HI.format(gp0=GP0_UART))
        c = prog.cpu._core
        start = c.m0_cycles
        c.run(100000)
        self.assertTrue(c.halted)
        self.assertEqual(''.join(prog.cpu.printed), 'Hi')
        self.assertEqual(c.get_reg(2) & 0x98, 0x18)              # BUSY, RXFE; TXFE clear (one waits)
        self.assertEqual(c.get_reg(3) & 0xB8, 0x90)              # then TXFE, RXFE, not BUSY
        # two characters at 115200 baud: 2 x 10 x 1085 cycles
        self.assertGreaterEqual(c.m0_cycles - start, 2 * 10 * 1085)

    def test_gp0_not_uart_sends_nothing(self):
        prog = build(SEND_HI.format(gp0=""))
        prog.cpu._core.run(100000)
        self.assertEqual(''.join(prog.cpu.printed), '')
        self.assertEqual(prog.cpu.uart.lost, 2)

    def test_fen_off_holds_one(self):
        """LCR_H.FEN = 0 (reset): the PL011's single holding register."""
        u = Uart(Clock(), out=lambda t: None)
        for _ in range(3):
            u.write32(UART, ord('y'))
        self.assertEqual(len(u.tx), 1)
        self.assertEqual(u.fr() & 0x20, 0x20)                    # TXFF with one character

    def test_enable_after_waiting_sends_one_at_a_time(self):
        """Characters queued while the UART is off start at the enable, one
        character time apart (not all at once from a stale end time)."""
        clk = Clock()
        u = Uart(clk, out=lambda t: None)
        u.write32(UART + 0x2C, 0x70)                             # FIFOs on
        u.write32(UART + 0x30, 0)                                # off
        for ch in b'abc':
            u.write32(UART, ch)
        clk.t = 10000
        u.write32(UART + 0x30, 0x301)                            # UARTEN | TXE | RXE
        self.assertEqual(len(u.sent), 1)                         # 'a' leaves now; b, c wait their turn
        clk.t += u.char_cycles()
        u.advance()
        self.assertEqual(len(u.sent), 2)

    def test_off_waits_in_fifo(self):
        u = Uart(Clock(), out=lambda t: None)
        u.write32(UART + 0x2C, 0x70)                             # LCR_H: 8 bits, FIFOs on (FEN)
        u.write32(UART, ord('x'))
        self.assertEqual(len(u.tx), 1)
        self.assertEqual(u.fr() & 0x80, 0)                       # TXFE clear: one waits
        for _ in range(40):
            u.write32(UART, ord('y'))
        self.assertEqual(len(u.tx), 32)                          # the FIFO's depth (measured)
        self.assertEqual(u.fr() & 0x20, 0x20)                    # TXFF

    def test_rx_and_interrupt(self):
        keys = [ord('a')]

        def rx(peek=False):
            if not keys:
                return None
            return keys[0] if peek else keys.pop(0)
        u = Uart(Clock(), rx=rx)
        u.write32(UART + 0x30, 0x301)
        u.write32(UART + 0x38, 1 << 4)                           # IMSC: RX
        self.assertEqual(u.irq_lines(), 1 << 20)                 # UART0_IRQ = IRQ 20
        self.assertEqual(u.read32(UART + 0x18) & 0x10, 0)        # RXFE clear
        self.assertEqual(u.read32(UART), ord('a'))
        self.assertEqual(u.irq_lines(), 0)
        self.assertEqual(u.read32(UART + 0x18) & 0x10, 0x10)

    def test_peripheral_id(self):
        u = Uart(Clock())
        self.assertEqual([u.read32(UART + o) for o in (0xFE0, 0xFE4, 0xFE8)], [0x11, 0x10, 0x34])


class GpioIrqTest(unittest.TestCase):
    def test_button_interrupt_wakes_wfi(self):
        """GP15 as input with a pull-up, a falling-edge interrupt on core 0,
        IO_IRQ_BANK0 (IRQ 13) enabled; the program sleeps until the pin is
        pulled low from outside."""
        prog = build(""".global isr_irq13
.thumb_func
isr_irq13:
    ldr r0, =0x400140F4         @ INTR1 (GP8-15)
    ldr r1, =0x40000000         @ GP15 EDGE_LOW
    str r1, [r0]
    adds r7, #1
    bx lr
.global main
.thumb_func
main:
    movs r7, #0
    ldr r0, =0x4001C040         @ PADS GP15: input, pull-up
    movs r1, #0x48
    str r1, [r0]
    ldr r0, =0x4001407C         @ GP15 CTRL: SIO
    movs r1, #5
    str r1, [r0]
    ldr r0, =0x40014104         @ PROC0_INTE1
    ldr r1, =0x40000000         @ GP15 EDGE_LOW
    str r1, [r0]
    ldr r0, =0xE000E100
    ldr r1, =0x2000
    str r1, [r0]
1:  wfi
    cmp r7, #1
    blt 1b
    bx lr""")
        c = prog.cpu._core
        c.run(100000)
        self.assertTrue(c.sleeping)
        prog.cpu.gpio.set_external(15, False)          # the button
        self.assertFalse(c.sleeping)
        c.run(100000)
        self.assertTrue(c.halted)
        self.assertEqual(c.get_reg(7), 1)


class Pico2GuardTest(unittest.TestCase):
    def test_chip_of(self):
        from picosim.uf2 import chip_of
        self.assertEqual(chip_of("Device Information\n type:  RP2350\n"), 'RP2350')
        self.assertEqual(chip_of("UF2 Bootloader v3.0\nModel: Raspberry Pi RP2\nBoard-ID: RPI-RP2\n"), 'RP2040')
        self.assertIsNone(chip_of("No accessible RP-series devices in BOOTSEL mode were found."))

    def test_rp2350_is_refused(self):
        import picosim.uf2 as U
        d = tempfile.mkdtemp()
        tool = os.path.join(d, 'picotool')
        with open(tool, 'w') as f:
            f.write("#!/bin/sh\necho 'Device Information'\necho ' type: RP2350'\n")
        os.chmod(tool, 0o755)
        self.assertEqual(U.board_chip(tool), 'RP2350')
        s = os.path.join(d, 'p.s')
        with open(s, 'w') as f:
            f.write("main: bx lr\n")
        old = (U.build_uf2, U.shutil.which)
        U.build_uf2, U.shutil.which = (lambda path, opt=None: True), (lambda name: tool)
        try:
            self.assertFalse(U.flash_uf2(s))
        finally:
            U.build_uf2, U.shutil.which = old


if __name__ == '__main__':
    unittest.main()


class ChipLatencyTest(unittest.TestCase):
    """The chip's own measuring routines, run in picosim, give the chip's
    numbers (2026-12-03; docs/internal/interrupt-timing-plan.md), asleep in
    WFI and spinning (the spin case needs step 2c: the handler starts 12
    cycles after the takeable time even when a branch had to finish)."""

    def _alarm(self, k, wait='wfi'):
        nops = "\n".join(["    nop"] * k)
        prog = build(f""".global isr_irq0
.thumb_func
isr_irq0:
    ldr r5, [r1]
    movs r7, #1
    str r7, [r0, #0x34]
    bx lr
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr r2, =0xE000E010
    ldr r3, =0xFFFFFF
    str r3, [r2, #4]
    movs r3, #0
    str r3, [r2, #8]
    movs r3, #5
    str r3, [r2]
    ldr r0, =0x40054000
    ldr r1, =0xE000E018
    movs r3, #1
    str r3, [r0, #0x34]
    str r3, [r0, #0x38]
    ldr r2, =0xE000E100
    str r3, [r2]
{nops}
    movs r7, #0
    ldr r3, [r0, #0x28]
1:  ldr r4, [r0, #0x28]
    cmp r4, r3
    beq 1b
    ldr r6, [r1]
    adds r4, #2
    str r4, [r0, #0x10]
2:  {wait}
    cmp r7, #1
    bne 2b
    subs r0, r6, r5
    pop {{r4-r7, pc}}""")
        c = prog.cpu._core
        c.run(200000)
        return round((c.get_reg(0) & 0xFFFFFF) - 2 * 125.001)

    def test_alarm_to_handler_from_wfi(self):
        # timer.json alarm_to_irq (WFI): 7-13, every value (the poll loop's 7 phases)
        self.assertEqual({self._alarm(k) for k in range(14)}, set(range(7, 14)))

    def test_alarm_to_handler_spinning(self):
        # timer.json alarm_to_irq (spin): 7-13, every value
        self.assertEqual({self._alarm(k, '') for k in range(14)}, set(range(7, 14)))

    def _gpio(self, bypass, wait='wfi'):
        prog = build(f""".global isr_irq13
.thumb_func
isr_irq13:
    ldr r5, [r1]
    movs r7, #1
    str r4, [r2]
    bx lr
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr r2, =0xE000E010
    ldr r3, =0xFFFFFF
    str r3, [r2, #4]
    movs r3, #0
    str r3, [r2, #8]
    movs r3, #5
    str r3, [r2]
    ldr r2, =0x40014014
    movs r3, #5
    str r3, [r2]
    ldr r2, =0x4000400C
    ldr r3, ={4 if bypass else 0}
    str r3, [r2]
    ldr r2, =0x40014100
    ldr r3, =0x800
    str r3, [r2]
    ldr r2, =0xE000E100
    ldr r3, =0x2000
    str r3, [r2]
    ldr r0, =0xD0000000
    ldr r1, =0xE000E018
    ldr r2, =0x400140F0
    ldr r3, =4
    ldr r4, =0xC00
    movs r7, #0
    str r3, [r0, #0x18]
    str r3, [r0, #0x24]
    ldr r6, =300
1:  subs r6, #1
    bne 1b
    str r4, [r2]
    ldr r6, [r1]
    str r3, [r0, #0x14]
2:  {wait}
    cmp r7, #1
    bne 2b
    str r3, [r0, #0x18]
    str r3, [r0, #0x28]
    subs r0, r6, r5
    pop {{r4-r7, pc}}""")
        c = prog.cpu._core
        c.run(100000)
        return c.get_reg(0) & 0xFFFFFF

    def test_gpio_edge_to_handler_from_wfi(self):
        # peripherals/gpio_irq.json: 20 cycles, synchroniser on or bypassed
        self.assertEqual((self._gpio(False), self._gpio(True)), (20, 20))

    def test_gpio_edge_to_handler_spinning(self):
        self.assertEqual((self._gpio(False, ''), self._gpio(True, '')), (20, 20))
