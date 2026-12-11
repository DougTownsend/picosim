"""
UART0 (an ARM PL011, RP2040 datasheet 4.2) at 0x40034000.

On a Pico, UART0's TX and RX are pins GP0 and GP1 (FUNCSEL 2), NOT the USB
console that putchar and getchar use: to see UART output from a real Pico
you need a USB-serial adapter (or a second Pico) on GP0/GP1.  picosim shows
what leaves GP0 in the console, marked as UART, and feeds the console's
typed keys to RX, so a program can be tried without the adapter.

As on the chip:
  * the program sets the baud rate (UARTIBRD, UARTFBRD), the frame (UARTLCR_H)
    and turns the UART on (UARTCR: UARTEN, TXE, RXE); the Pico SDK leaves
    UART0 out of reset but off, as picosim does (CMakeLists.txt sends stdio
    to USB, not UART);
  * a character leaves only while UARTEN and TXE are set and GP0 is set to
    the UART function; otherwise it waits in the 32-entry TX FIFO (measured
    depth, LCR_H.FEN set; with FEN = 0, the reset value, the PL011 holds one
    character) or, with GP0 elsewhere, goes nowhere;
  * UARTFR: TXFE, TXFF, RXFE, RXFF, BUSY.  Sending a character takes 10 bit
    times (start, 8 data, stop) of 16 x (IBRD + FBRD/64) clk_peri cycles
    (125 MHz), during which BUSY is set (measured flag sequence 0x98 -> 0x80);
  * the interrupt (UART0_IRQ = IRQ 20): UARTMIS = UARTRIS & UARTIMSC, with
    RXRIS while a received character waits and TXRIS while the TX FIFO is at
    or below its trigger level.
"""

from collections import deque

from .memory import MemoryBlock, replicate

UART0_BASE = 0x40034000
RESETS_UART0 = 1 << 22
UART0_IRQ = 20
FIFO = 32                       # measured on a Pico (TX and RX)
NEVER = (1 << 64) - 1
FUNC_UART = 2

# UARTCR bits
CR_UARTEN, CR_TXE, CR_RXE = 1 << 0, 1 << 8, 1 << 9
# UARTFR bits
FR_BUSY, FR_RXFE, FR_TXFF, FR_RXFF, FR_TXFE = 1 << 3, 1 << 4, 1 << 5, 1 << 6, 1 << 7
# interrupt bits (RIS, MIS, IMSC, ICR)
INT_RX, INT_TX = 1 << 4, 1 << 5
PERIPH_ID = {0xFE0: 0x11, 0xFE4: 0x10, 0xFE8: 0x34, 0xFEC: 0x00,
             0xFF0: 0x0D, 0xFF4: 0xF0, 0xFF8: 0x05, 0xFFC: 0xB1}


class UartInReset(Exception):
    pass


class Uart(MemoryBlock):
    irq = True

    def __init__(self, clock=lambda: 0, in_reset=lambda: False, tx_pin_ok=lambda: True,
                 out=None, rx=None):
        super().__init__(UART0_BASE, 0x4000)
        self.clock = clock               # RP2040 cycles now
        self.in_reset = in_reset
        self.tx_pin_ok = tx_pin_ok       # GP0 is set to the UART function
        self.out = out                   # out(text): a character left on GP0
        self.rx = rx                     # rx() -> next typed key (int) or None; peek with rx(peek=True)
        self.ibrd = 0
        self.fbrd = 0
        self.lcr_h = 0
        self.cr = CR_TXE | CR_RXE        # reset value 0x300: off
        self.ifls = 0x12
        self.imsc = 0
        self.tx = deque()                # characters waiting to be sent
        self.tx_done = 0                 # the cycle when the character being sent ends
        self.sent = []                   # every character that left GP0
        self.lost = 0                    # characters sent while GP0 was not the UART's
        self.reads = 0

    def copy_from(self, other):
        for k in ('ibrd', 'fbrd', 'lcr_h', 'cr', 'ifls', 'imsc', 'tx_done', 'lost', 'reads'):
            setattr(self, k, getattr(other, k))
        self.tx = deque(other.tx)
        self.sent = list(other.sent)

    def handles(self, addr):
        return UART0_BASE <= addr < UART0_BASE + 0x4000

    # ── time ────────────────────────────────────────────────────────────────

    def char_cycles(self):
        """clk_peri cycles to send one character: 10 bits of 16 x divisor."""
        div = self.ibrd + self.fbrd / 64
        return max(1, round(10 * 16 * div)) if div else 160

    def depth(self):
        """Characters the transmit side holds: the 32-entry FIFO with
        LCR_H.FEN set, else the PL011's single holding register (FEN = 0 at
        reset)."""
        return FIFO if self.lcr_h & 0x10 else 1

    def _on(self):
        return (self.cr & CR_UARTEN) and (self.cr & CR_TXE)

    def advance(self, now=None):
        """Send what the FIFO holds while the UART is on (one character per
        character time)."""
        now = self.clock() if now is None else now
        while self.tx and self._on() and self.tx_done <= now:
            ch = self.tx.popleft()
            self.tx_done += self.char_cycles()
            if self.tx_pin_ok():
                self.sent.append(ch)
                if self.out:
                    self.out(chr(ch))
            else:
                self.lost += 1

    def next_event(self, now):
        if self.tx and self._on():
            return max(self.tx_done, now)
        return NEVER

    def busy(self, now):
        return bool(self.tx) or self.tx_done > now

    def _rx_waiting(self):
        return bool(self.rx and (self.cr & CR_UARTEN) and (self.cr & CR_RXE) and self.rx(peek=True) is not None)

    def ris(self):
        r = 0
        if self._rx_waiting():
            r |= INT_RX
        level = (FIFO // 8) * (1 + [0, 1, 3, 5, 6][min(4, self.ifls & 7)]) if self.lcr_h & 0x10 else 0
        if len(self.tx) <= level:
            r |= INT_TX
        return r

    def irq_lines(self):
        return (1 << UART0_IRQ) if self.ris() & self.imsc else 0

    # ── registers ───────────────────────────────────────────────────────────

    def _check_reset(self, addr, write):
        if self.in_reset():
            raise UartInReset(
                f"The program {'writes' if write else 'reads'} UART0 (0x{addr:08X}) while RESETS holds it "
                f"in reset (bit 22 of RESETS_RESET is set). On a Pico the bus would hang there. Clear bit 22 "
                f"of RESETS_RESET (0x4000C000) and wait for it in RESET_DONE first.")

    def fr(self):
        now = self.clock()
        f = 0
        if self.busy(now):
            f |= FR_BUSY
        if not self.tx:
            f |= FR_TXFE
        if len(self.tx) >= self.depth():
            f |= FR_TXFF
        if not self._rx_waiting():
            f |= FR_RXFE
        return f

    def read32(self, addr):
        self._check_reset(addr, False)
        off = (addr - UART0_BASE) & 0xFFF
        self.advance()
        if off == 0x000:
            self.reads += 1
            if not self._rx_waiting():
                return 0
            return self.rx() & 0xFF
        if off == 0x018:
            self.reads += 1
            return self.fr()
        if off in PERIPH_ID:
            return PERIPH_ID[off]
        return {0x004: 0, 0x024: self.ibrd, 0x028: self.fbrd, 0x02C: self.lcr_h, 0x030: self.cr,
                0x034: self.ifls, 0x038: self.imsc, 0x03C: self.ris(), 0x040: self.ris() & self.imsc,
                0x048: 0}.get(off, 0)

    def read16(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 2))) & 0xFFFF

    def read8(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 3))) & 0xFF

    def write32(self, addr, val):
        self._check_reset(addr, True)
        off = addr - UART0_BASE
        alias, off = off >> 12, off & 0xFFF
        val &= 0xFFFFFFFF
        self.advance()
        if alias and off != 0x000:
            old = self.read32(UART0_BASE + off)
            val = (old ^ val, old | val, old & ~val & 0xFFFFFFFF)[alias - 1]
        if off == 0x000:
            if len(self.tx) < self.depth():
                now = self.clock()
                if not self.tx and self.tx_done < now:
                    self.tx_done = now
                self.tx.append(val & 0xFF)
            self.advance()
        elif off == 0x024:
            self.ibrd = val & 0xFFFF
        elif off == 0x028:
            self.fbrd = val & 0x3F
        elif off == 0x02C:
            self.lcr_h = val & 0xFF
        elif off == 0x030:
            was_on = self._on()
            self.cr = val & 0xFF87
            if not was_on and self._on():        # sending starts now, not at a stale end time
                self.tx_done = max(self.tx_done, self.clock())
            self.advance()
        elif off == 0x034:
            self.ifls = val & 0x3F
        elif off == 0x038:
            self.imsc = val & 0x7FF

    def write16(self, addr, val):
        self.write32(addr & ~3, replicate(val, 2))   # datasheet 2.1.4: every byte lane

    def write8(self, addr, val):
        self.write32(addr & ~3, replicate(val, 1))
