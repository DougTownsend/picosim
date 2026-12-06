"""
The RP2040's SIO registers that belong to the two cores (datasheet 2.3.1),
besides the GPIO ones (gpio.py): Stage 5 T2, 2026-12-03.

  0x000 CPUID        0 on core 0, 1 on core 1 (each core reads its own)
  0x050 FIFO_ST      VLD (bit 0: data waiting for this core), RDY (bit 1:
                     room in this core's outgoing FIFO), WOF (bit 2: a write
                     to a full FIFO), ROE (bit 3: a read of an empty one);
                     WOF and ROE stick until any write to FIFO_ST
  0x054 FIFO_WR      this core's outgoing FIFO (8 words; a 9th is dropped)
  0x058 FIFO_RD      this core's incoming FIFO (empty: reads 0)
  0x05C SPINLOCK_ST  one bit per spinlock, set while it is claimed
  0x100-0x17C SPINLOCK0-31  a read claims the lock: it returns the lock's
                     own bit (1 << n), or 0 if it was already claimed; any
                     write releases it

All measured on a Pico (campaign I, hwfacts/dual_core.json, 2026-12-03):
  * a FIFO write does NOT wake the other core from WFE: only SEV does (the
    SDK's multicore_fifo_push_blocking sends one after every write);
  * RDY clears after the 8th write; the 9th sets WOF; an empty read
    returns 0 and sets ROE; a write to FIFO_ST clears WOF and ROE;
  * a spinlock claim returns 0x80000000 for lock 31; SPINLOCK_ST shows it;
    any write releases it; the locks are not reset with core 1.
SIO_IRQ_PROC0/1 (IRQ 15/16) are high while that core's FIFO_ST has VLD,
WOF or ROE set.  Accesses are single-cycle (the IOPORT): no RP2040 cycles
beyond the instruction's own (timing.py RG_SIO).
"""

from collections import deque

from .memory import MemoryBlock

SIO_BASE = 0xD0000000
CPUID, FIFO_ST, FIFO_WR, FIFO_RD, SPINLOCK_ST = 0x000, 0x050, 0x054, 0x058, 0x05C
SPINLOCK0, NUM_LOCKS = 0x100, 32
FIFO_DEPTH = 8
ST_VLD, ST_RDY, ST_WOF, ST_ROE = 1, 2, 4, 8
IRQ_PROC = (15, 16)                          # SIO_IRQ_PROC0, SIO_IRQ_PROC1


class SIO(MemoryBlock):
    """CPUID, the inter-core FIFOs and the spinlocks.  `core_id()` says which
    core is accessing (the bus's active core)."""
    irq = True

    REGS = {CPUID: 'CPUID', FIFO_ST: 'FIFO_ST', FIFO_WR: 'FIFO_WR', FIFO_RD: 'FIFO_RD',
            SPINLOCK_ST: 'SPINLOCK_ST', **{SPINLOCK0 + 4 * n: f'SPINLOCK{n}' for n in range(NUM_LOCKS)}}

    def __init__(self, core_id=lambda: 0, on_write=None):
        super().__init__(SIO_BASE, 0x180)
        self.core_id = core_id
        self.on_write = on_write             # core 0 wrote the FIFO: wake core 1 (cpu.core1_wake)
        self.fifo = (deque(), deque())       # fifo[c]: written by core c, read by the other
        self.err = [0, 0]                    # each core's sticky WOF / ROE
        self.locks = 0
        # which core claimed each lock (picosim's own record for the views:
        # the chip keeps none)
        self.owner = [None] * NUM_LOCKS

    def copy_from(self, other):
        self.fifo = (deque(other.fifo[0]), deque(other.fifo[1]))
        self.err = list(other.err)
        self.locks = other.locks
        self.owner = list(other.owner)

    def handles(self, addr):
        off = addr - SIO_BASE
        return off == CPUID or (0x050 <= off < 0x060) or (SPINLOCK0 <= off < SPINLOCK0 + 4 * NUM_LOCKS)

    # ── registers ───────────────────────────────────────────────────────────

    def status(self, c):
        """FIFO_ST as core c sees it."""
        return ((ST_VLD if self.fifo[1 - c] else 0) | (ST_RDY if len(self.fifo[c]) < FIFO_DEPTH else 0)
                | self.err[c])

    def read32(self, addr):
        off, c = (addr - SIO_BASE) & ~3, self.core_id()
        if off == CPUID:
            return c
        if off == FIFO_ST:
            return self.status(c)
        if off == FIFO_RD:
            q = self.fifo[1 - c]
            if not q:
                self.err[c] |= ST_ROE
                return 0
            return q.popleft()
        if off == SPINLOCK_ST:
            return self.locks
        if SPINLOCK0 <= off < SPINLOCK0 + 4 * NUM_LOCKS:
            bit = 1 << ((off - SPINLOCK0) >> 2)
            if self.locks & bit:
                return 0
            self.locks |= bit
            self.owner[(off - SPINLOCK0) >> 2] = c
            return bit
        return 0                                 # FIFO_WR reads as 0

    def write32(self, addr, val):
        off, c = (addr - SIO_BASE) & ~3, self.core_id()
        if off == FIFO_ST:
            self.err[c] = 0                      # any write clears WOF and ROE
        elif off == FIFO_WR:
            q = self.fifo[c]
            if len(q) >= FIFO_DEPTH:
                self.err[c] |= ST_WOF
            else:
                q.append(val & 0xFFFFFFFF)
            if c == 0 and self.on_write is not None:
                self.on_write()
        elif SPINLOCK0 <= off < SPINLOCK0 + 4 * NUM_LOCKS:
            n = (off - SPINLOCK0) >> 2
            self.locks &= ~(1 << n)
            self.owner[n] = None

    # SIO is on the core's single-cycle IOPORT, not the bus fabric, and its
    # byte/halfword behaviour is not measured: MemoryBlock's narrow
    # accesses stop with "Not simulated" (review 2026-12-06; check on the board).

    # ── SIO_IRQ_PROC0/1 ─────────────────────────────────────────────────────

    irq_per_core = True              # SIO_IRQ_PROCn reaches core n's NVIC only

    def irq_lines(self, core=None):
        """SIO_IRQ_PROC0 (IRQ 15) to core 0, SIO_IRQ_PROC1 (IRQ 16) to core 1;
        core=None: both (for the views and tests)."""
        lines = 0
        for c in ((0, 1) if core is None else (core,)):
            if self.status(c) & (ST_VLD | ST_WOF | ST_ROE):
                lines |= 1 << IRQ_PROC[c]
        return lines

    def state(self):
        """For the views."""
        return {'fifo0to1': list(self.fifo[0]), 'fifo1to0': list(self.fifo[1]),
                'st': [self.status(0), self.status(1)], 'locks': self.locks,
                'owners': [-1 if o is None else o for o in self.owner]}
