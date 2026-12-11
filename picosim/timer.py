"""
The RP2040's TIMER (datasheet 4.6) at 0x40054000: a 64-bit count of
microseconds and four alarms, each with its own interrupt (TIMER_IRQ_0-3 =
IRQ 0-3).

Time comes from the core's live RP2040 cycle count (CPUCore.m0_cycles, the
same clock as gpio.py's), so it is deterministic and the same on every run
and every Step back: one tick every CLK_PER_US = 125 cycles (clk_sys
125 MHz; measured on a Pico: 125.001 cycles per tick).  Because picosim
counts RP2040 cycles, a delay loop that reads TIMERAWL takes as many
microseconds here as on the Pico, at any Level (the multi-cycle teaching
datapath's own cycle count is not the clock the timer sees).

What a Pico showed (Level 5, hwfacts/peripherals/timer.json):
  * reading TIMELR latches the high word for the next TIMEHR read;
  * the timer stops while the debugger halts the cores (DBGPAUSE = 7 after
    reset); picosim's time also stands still between steps;
  * an alarm interrupt reaches the handler a few cycles after its tick:
    INTR sets at the tick, but the IRQ line reaches the NVIC TIMER_IRQ_DELAY
    cycles later (below).
  * The SDK starts the timer before main(); picosim's starts at 0 when the
    program does (on a Pico it has already counted the start-up time).

Registers (offset): TIMEHW 0x00, TIMELW 0x04 (writing it sets the time from
both words), TIMEHR 0x08, TIMELR 0x0C, ALARM0-3 0x10-0x1C (writing arms the
alarm), ARMED 0x20 (write 1 to disarm), TIMERAWH 0x24, TIMERAWL 0x28 (no
latching), DBGPAUSE 0x2C, PAUSE 0x30, INTR 0x34 (write 1 to clear), INTE
0x38, INTF 0x3C, INTS 0x40.  The atomic aliases (+0x1000 XOR, +0x2000 SET,
+0x3000 CLR) work as on the other APB blocks.
"""

from .memory import MemoryBlock, replicate

TIMER_BASE = 0x40054000
CLK_PER_US = 125                # clk_sys cycles per 1 us tick
RESETS_TIMER = 1 << 21          # RESETS bit
TIMER_IRQ_DELAY = 7             # alarm tick -> IRQ line at the NVIC.  Measured 2026-12-03: the chip's
                                # alarm-to-handler routine (timer.json alarm_to_irq, WFI: 7-13) gave 0-6
                                # in picosim without it; fitted on the WFI case, where picosim takes the
                                # interrupt on its exact cycle (probably the tick's crossing from clk_ref)
NEVER = (1 << 64) - 1
M32, M64 = 0xFFFFFFFF, (1 << 64) - 1

REGS = {0x00: 'TIMEHW', 0x04: 'TIMELW', 0x08: 'TIMEHR', 0x0C: 'TIMELR', 0x10: 'ALARM0',
        0x14: 'ALARM1', 0x18: 'ALARM2', 0x1C: 'ALARM3', 0x20: 'ARMED', 0x24: 'TIMERAWH',
        0x28: 'TIMERAWL', 0x2C: 'DBGPAUSE', 0x30: 'PAUSE', 0x34: 'INTR', 0x38: 'INTE',
        0x3C: 'INTF', 0x40: 'INTS'}


class TimerInReset(Exception):
    pass


class Timer(MemoryBlock):
    irq = True                       # cpu.CPU: has irq_lines() and time events

    _STATE = ('_base_us', '_base_cycle', '_paused_at', '_hw_write', '_hr', '_armed', '_intr',
              '_inte', '_intf', '_pause', '_dbgpause', 'reads')

    def __init__(self, clock=lambda: 0, in_reset=lambda: False):
        super().__init__(TIMER_BASE, 0x4000)
        self.clock = clock                   # RP2040 cycles now
        self.in_reset = in_reset             # RESETS holds the TIMER (gpio.py has RESETS)
        self._base_us = 0                    # the time was _base_us at cycle _base_cycle
        self._base_cycle = 0
        self._paused_at = None               # the time while PAUSE is set
        self._hw_write = 0                   # TIMEHW, waiting for TIMELW
        self._hr = 0                         # the high word TIMELR latched
        self.alarms = [0, 0, 0, 0]
        self._line_at = [0, 0, 0, 0]         # alarm n's IRQ line is up from this cycle (tick + delay)
        self._armed = 0
        self._intr = 0
        self._inte = 0
        self._intf = 0
        self._pause = 0
        self._dbgpause = 7
        self.reads = 0                       # time reads (a program that reads time is timed)

    def copy_from(self, other):
        for k in self._STATE:
            setattr(self, k, getattr(other, k))
        self.alarms = list(other.alarms)
        self._line_at = list(getattr(other, '_line_at', [0, 0, 0, 0]))

    def handles(self, addr):
        return TIMER_BASE <= addr < TIMER_BASE + 0x4000

    # ── time ────────────────────────────────────────────────────────────────

    def now_us(self, cycle=None):
        """The 64-bit time in microseconds at `cycle` (default: now)."""
        if self._paused_at is not None:
            return self._paused_at
        c = self.clock() if cycle is None else cycle
        return (self._base_us + c // CLK_PER_US - self._base_cycle // CLK_PER_US) & M64

    def _set_time(self, us):
        c = self.clock()
        self._base_us, self._base_cycle = us & M64, c
        if self._paused_at is not None:
            self._paused_at = us & M64

    def cycle_of(self, us):
        """The first cycle at which the time is `us` (None: paused)."""
        if self._paused_at is not None:
            return None
        ticks = us - self._base_us + self._base_cycle // CLK_PER_US
        return max(0, ticks * CLK_PER_US)

    # ── alarms and the interrupt ────────────────────────────────────────────

    def _fire_time(self, n):
        """The cycle at which alarm n (armed) fires: when the low 32 bits of
        the time equal ALARMn."""
        now = self.now_us()
        delta = (self.alarms[n] - now) & M32
        return self.cycle_of(now + delta)

    def advance(self, now=None):
        """Fire every armed alarm whose time has come."""
        now = self.clock() if now is None else now
        for n in range(4):
            if self._armed >> n & 1:
                t = self._fire_time(n)
                if t is not None and t <= now:
                    self._armed &= ~(1 << n)
                    self._intr |= 1 << n
                    self._line_at[n] = t + TIMER_IRQ_DELAY

    def next_event(self, now):
        best = NEVER
        for n in range(4):
            if self._armed >> n & 1:
                t = self._fire_time(n)
                if t is not None:
                    best = min(best, max(t, now))
        for n in range(4):                           # a fired alarm whose line is still on its way
            if self._intr >> n & 1 and self._line_at[n] > now:
                best = min(best, self._line_at[n])
        return best

    def irq_rise(self, now):
        """Read-only (interrupt-timing-plan step 2b): (the first cycle after
        `now` at which an enabled alarm's IRQ line rises, a mask of those IRQ
        lines); (NEVER, 0) if none.  Changes nothing."""
        best, mask = NEVER, 0
        for n in range(4):
            if not self._inte >> n & 1:
                continue
            if self._intr >> n & 1:
                t = self._line_at[n]
            elif self._armed >> n & 1:
                f = self._fire_time(n)
                t = None if f is None else f + TIMER_IRQ_DELAY
            else:
                continue
            if t is None or t <= now:
                continue
            if t < best:
                best, mask = t, 1 << n
            elif t == best:
                mask |= 1 << n
        return best, mask

    def ints(self):
        return (self._intr | self._intf) & self._inte & 0xF

    def irq_lines(self):
        """TIMER_IRQ_0-3 are IRQ 0-3.  An alarm's line rises TIMER_IRQ_DELAY
        cycles after INTR sets; INTF forces it at once."""
        now = self.clock()
        up = self._intr
        for n in range(4):
            if up >> n & 1 and self._line_at[n] > now:
                up &= ~(1 << n)
        return (up | self._intf) & self._inte & 0xF

    # ── registers ───────────────────────────────────────────────────────────

    def _check_reset(self, addr, write):
        if self.in_reset():
            raise TimerInReset(
                f"The program {'writes' if write else 'reads'} the TIMER (0x{addr:08X}) while RESETS "
                f"holds it in reset (bit 21 of RESETS_RESET is set). On a Pico the bus would hang there. "
                f"Clear bit 21 of RESETS_RESET (0x4000C000) and wait for it in RESET_DONE first.")

    def read32(self, addr):
        self._check_reset(addr, False)
        off = (addr - TIMER_BASE) & 0xFFF
        self.advance()
        if off in (0x0C, 0x28, 0x24, 0x08):
            self.reads += 1
        t = self.now_us()
        if off == 0x08:
            return self._hr
        if off == 0x0C:
            self._hr = t >> 32
            return t & M32
        if 0x10 <= off <= 0x1C:
            return self.alarms[(off - 0x10) >> 2]
        return {0x20: self._armed, 0x24: t >> 32, 0x28: t & M32, 0x2C: self._dbgpause,
                0x30: self._pause, 0x34: self._intr, 0x38: self._inte, 0x3C: self._intf,
                0x40: self.ints()}.get(off, 0)

    def read16(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 2))) & 0xFFFF

    def read8(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 3))) & 0xFF

    def write32(self, addr, val):
        self._check_reset(addr, True)
        off = addr - TIMER_BASE
        alias, off = off >> 12, off & 0xFFF
        val &= M32
        self.advance()
        if off == 0x34:                          # INTR: write 1 to clear (XOR/SET write the 1s)
            if alias != 3:
                self._intr &= ~val & 0xF
            return
        if off == 0x20:                          # ARMED: write 1 to disarm
            if alias != 3:
                self._armed &= ~val & 0xF
            return
        if alias:
            old = {0x00: self._hw_write, 0x04: self.now_us() & M32, 0x2C: self._dbgpause,
                   0x30: self._pause, 0x38: self._inte, 0x3C: self._intf}.get(off)
            if old is None and 0x10 <= off <= 0x1C:
                old = self.alarms[(off - 0x10) >> 2]
            if old is None:
                return
            val = (old ^ val, old | val, old & ~val & M32)[alias - 1]
        if off == 0x00:
            self._hw_write = val
        elif off == 0x04:
            self._set_time(self._hw_write << 32 | val)
        elif 0x10 <= off <= 0x1C:
            n = (off - 0x10) >> 2
            self.alarms[n] = val
            self._armed |= 1 << n
            self.advance()                       # an alarm already due fires at once
        elif off == 0x2C:
            self._dbgpause = val & 6
        elif off == 0x30:
            p = val & 1
            if p and not self._pause:
                self._paused_at = self.now_us()
            elif self._pause and not p:
                us = self._paused_at
                self._paused_at = None
                self._set_time(us)
            self._pause = p
        elif off == 0x38:
            self._inte = val & 0xF
        elif off == 0x3C:
            self._intf = val & 0xF

    def write16(self, addr, val):
        self.write32(addr & ~3, replicate(val, 2))   # datasheet 2.1.4: every byte lane

    def write8(self, addr, val):
        self.write32(addr & ~3, replicate(val, 1))

    def state(self):
        """For the views: the time, the alarms and the interrupt bits."""
        t = self.now_us()
        return {'us': t, 'armed': self._armed, 'alarms': list(self.alarms), 'intr': self._intr,
                'inte': self._inte, 'ints': self.ints(), 'paused': self._pause}
