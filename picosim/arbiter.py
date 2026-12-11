"""
Bus contention between the RP2040's two cores (Stage 5 T5, 2026-12-04).

The rule below was fitted to campaign I's measurements (hwfacts/
dual_core.json, contention and contention_2, 2026-12-03) and reproduces all
of them in a cycle model of the exact test loops: same-bank SRAM at equal
priority +52 / +1..2 cycles, PROC1 high +43 / +56, PROC0 high 0, other bank
0, APB +113 (equal, PROC0 high) and +116 (PROC1 high), ROM 0..1.

  * Each SRAM bank (the four striped banks SRAM0-3, chosen by address bits
    3:2; SRAM4 = SCRATCH_X; SRAM5 = SCRATCH_Y; the non-striped alias at
    0x21000000 by its 64 KB bank) and the ROM is a port that takes one
    access per cycle.  When both cores' data accesses reach the same port
    in the same cycle, the core with the higher BUS_PRIORITY bit wins;
    at equal priority the core that port granted least recently wins.
    The loser waits one cycle (and asks again).
  * The APB bridge takes one access at a time and is busy for its whole
    data phase: 3 cycles for a load, 4 for a store (timing.py's measured
    APB_LOAD_EXTRA / APB_STORE_EXTRA, plus one).  A core that finds it busy
    waits until it is free.  So priority hardly matters there, as measured.
  * The SIO (each core has its own IOPORT) and the core's own PPB never
    wait.

Not modelled (not measured): instruction fetches (picosim's programs run
from flash, through the XIP cache, whose contention is still to be measured
on the board), the AHB peripherals at 0x50000000 (DMA, USB, PIO), and the
DMA as a bus master.  Inside an LDM/STM/PUSH/POP the later accesses are
arbitrated too (Bus.access_hook); a wait there moves the rest of that
instruction later.
"""

from .timing import APB_LOAD_EXTRA, APB_STORE_EXTRA
from .memory import MemoryBlock, replicate

ROM_END = 0x4000
SRAM_STRIPED, SRAM_STRIPED_END = 0x20000000, 0x20040000
SCRATCH_X, SCRATCH_Y, SCRATCH_END = 0x20040000, 0x20041000, 0x20042000
SRAM_NS, SRAM_NS_END = 0x21000000, 0x21040000
APB_LO, APB_HI = 0x40000000, 0x50000000

PORT_ROM, PORT_APB = 'ROM', 'APB'
PORT_NAMES = {0: 'SRAM0', 1: 'SRAM1', 2: 'SRAM2', 3: 'SRAM3', 4: 'SRAM4 (SCRATCH_X)',
              5: 'SRAM5 (SCRATCH_Y)', PORT_ROM: 'ROM', PORT_APB: 'the APB bridge'}

APB_BUSY_LOAD, APB_BUSY_STORE = 1 + APB_LOAD_EXTRA, 1 + APB_STORE_EXTRA

BUSCTRL_BASE = 0x40030000
BUS_PRIORITY, BUS_PRIORITY_ACK = 0x00, 0x04
PRIO_PROC0, PRIO_PROC1, PRIO_DMA_R, PRIO_DMA_W = 1 << 0, 1 << 4, 1 << 8, 1 << 12
PRIO_MASK = PRIO_PROC0 | PRIO_PROC1 | PRIO_DMA_R | PRIO_DMA_W


def port_of(addr):
    """The bus port a data access to `addr` waits for, or None (no
    contention modelled there)."""
    a = addr & 0xFFFFFFFF
    if SRAM_STRIPED <= a < SRAM_STRIPED_END:
        return (a >> 2) & 3
    if SCRATCH_X <= a < SCRATCH_Y:
        return 4
    if SCRATCH_Y <= a < SCRATCH_END:
        return 5
    if SRAM_NS <= a < SRAM_NS_END:
        return (a - SRAM_NS) >> 16
    if a < ROM_END:
        return PORT_ROM
    if APB_LO <= a < APB_HI:
        return PORT_APB
    return None


def accesses(core):
    """The data accesses of `core`'s next instruction, from its registers
    before it runs: a list of (cycle offset from its start, address, write).
    32-bit instructions (BL, MRS, MSR, barriers) and the rest: none."""
    pc = core.pc
    try:
        hw = core.read16(pc)
    except Exception:                                   # noqa: BLE001 - not memory: it faults when run
        return []
    r = core.get_reg
    top5 = hw >> 11
    if (hw & 0xF800) == 0x4800:                         # LDR Rt, [PC, #imm8*4]
        return [(1, ((pc + 4) & ~3) + (hw & 0xFF) * 4, False)]
    top4 = hw >> 12
    if top4 == 0x5:                                     # register offset forms
        return [(1, (r((hw >> 3) & 7) + r((hw >> 6) & 7)) & 0xFFFFFFFF, ((hw >> 9) & 7) < 3)]
    if top4 in (0x6, 0x7, 0x8):                         # immediate offset: word, byte, halfword
        size = {0x6: 4, 0x7: 1, 0x8: 2}[top4]
        imm = ((hw >> 6) & 0x1F) * size
        return [(1, (r((hw >> 3) & 7) + imm) & 0xFFFFFFFF, not (hw & 0x0800))]
    if top4 == 0x9:                                     # SP-relative
        return [(1, (r(13) + (hw & 0xFF) * 4) & 0xFFFFFFFF, not (hw & 0x0800))]
    if top4 == 0xC:                                     # LDM / STM
        n = bin(hw & 0xFF).count('1')
        base = r((hw >> 8) & 7)
        return [(1 + i, (base + 4 * i) & 0xFFFFFFFF, not (hw & 0x0800)) for i in range(n)]
    if (hw & 0xFE00) == 0xB400:                         # PUSH {..., LR}
        n = bin(hw & 0x1FF).count('1')
        base = (r(13) - 4 * n) & 0xFFFFFFFF
        return [(1 + i, (base + 4 * i) & 0xFFFFFFFF, True) for i in range(n)]
    if (hw & 0xFE00) == 0xBC00:                         # POP {..., PC}
        n = bin(hw & 0x1FF).count('1')
        base = r(13)
        return [(1 + i, (base + 4 * i) & 0xFFFFFFFF, False) for i in range(n)]
    del top5
    return []


class Arbiter:
    """The crossbar's ports, as both cores use them.  grant() places one
    access and returns the cycle it really happens (later when it waits)."""

    def __init__(self, priority=lambda: 0):
        self.priority = priority          # BUS_PRIORITY's value (BusCtrl)
        self.reset()

    def reset(self):
        self.granted = {}                 # port -> (cycle, core) of its latest grant
        self.last = {}                    # (port, core) -> cycle of that core's latest grant there
        self.apb_free = 0                 # the first cycle the APB bridge is free
        self.waits = [0, 0]               # cycles each core has waited, in all
        self.log = []                     # the latest waits: (core, cycle, cycles, port)

    def copy_from(self, other):
        self.granted = dict(other.granted)
        self.last = dict(other.last)
        self.apb_free = other.apb_free
        self.waits = list(other.waits)
        self.log = list(other.log)

    def winner(self, port, a, b):
        """Of cores a and b asking `port` in the same cycle, the one served
        first."""
        p = self.priority()
        pa = bool(p & (PRIO_PROC0 if a == 0 else PRIO_PROC1))
        pb = bool(p & (PRIO_PROC0 if b == 0 else PRIO_PROC1))
        if pa != pb:
            return a if pa else b
        la = self.last.get((port, a), -1)
        lb = self.last.get((port, b), -1)
        if la != lb:
            return a if la < lb else b
        return min(a, b)

    def grant(self, core, t, addr, write):
        """Core `core`'s access to `addr` asked for at cycle `t`: the cycle
        it is served (the other core's accesses up to then are already
        placed, decision E4)."""
        port = port_of(addr)
        if port is None:
            return t
        g = t
        if port == PORT_APB:
            g = max(t, self.apb_free)
            self.apb_free = g + (APB_BUSY_STORE if write else APB_BUSY_LOAD)
        else:
            prev = self.granted.get(port)
            if prev is not None and prev[0] == g and prev[1] != core:
                g += 1                     # the other core has this cycle: wait one
        self.granted[port] = (g, core)
        self.last[(port, core)] = g
        if g > t:
            self.waits[core] += g - t
            self.log.append((core, t, g - t, port))
            if len(self.log) > 256:
                del self.log[:128]
        return g


class BusCtrl(MemoryBlock):
    """BUSCTRL's BUS_PRIORITY (datasheet 2.1.5): bit 0 PROC0, bit 4 PROC1,
    bit 8 DMA_R, bit 12 DMA_W; a set bit gives that master priority on a
    clash.  BUS_PRIORITY_ACK reads 1 (picosim's crossbar has no transfers
    in flight to finish).  The performance counters are not simulated."""

    REGS = {BUS_PRIORITY: 'BUS_PRIORITY', BUS_PRIORITY_ACK: 'BUS_PRIORITY_ACK'}

    def __init__(self):
        super().__init__(BUSCTRL_BASE, 0x8)
        self.value = 0

    def copy_from(self, other):
        self.value = other.value

    def handles(self, addr):
        # the register and its atomic aliases (+0x1000 XOR, +0x2000 SET, +0x3000 CLR)
        off = (addr & 0xFFFFFFFF) - BUSCTRL_BASE
        return 0 <= off < 0x4000 and (off & 0xFFF) < 0x8

    def read32(self, addr):
        off = ((addr & 0xFFFFFFFF) - BUSCTRL_BASE) & 0xFFC
        return self.value if off == BUS_PRIORITY else 1

    def write32(self, addr, val):
        o = (addr & 0xFFFFFFFF) - BUSCTRL_BASE
        if (o & 0xFFC) != BUS_PRIORITY:
            return
        alias, val = o >> 12, val & PRIO_MASK
        self.value = (val, self.value ^ val, self.value | val, self.value & ~val)[alias] & PRIO_MASK

    def read16(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 2))) & 0xFFFF

    def read8(self, addr):
        return (self.read32(addr & ~3) >> (8 * (addr & 3))) & 0xFF

    def write16(self, addr, val):
        self.write32(addr & ~3, replicate(val, 2))   # datasheet 2.1.4: every byte lane

    def write8(self, addr, val):
        self.write32(addr & ~3, replicate(val, 1))
