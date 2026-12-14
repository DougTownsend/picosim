"""
A stand-in RP2040 for Testing without hardware: a GDB server whose CPU is
Unicorn (an emulator built from QEMU, independent of picosim's C++ core).

It lets the whole Testing pipeline run with nothing plugged in, and checks
picosim's instruction behaviour against a second implementation of ARMv6-M.
It is NOT the real chip:

  * peripherals (RESETS, IO_BANK0, PADS_BANK0, SIO GPIO) are picosim's own
    model (gpio.py), with the RP2040's atomic SET/CLR/XOR register aliases;
    the SIO divider, interpolators, spinlocks and FIFO_ST are campaign G's
    datasheet model (discover/interp_model.py);
  * SysTick counts cycles from RP2040 datasheet Table 81 (the model picosim
    uses), so its benchmark numbers agree with picosim by construction;
  * until VTOR points into SRAM, a HardFault stops in a fault loop without
    stacking a frame (what Testing's traces expect).  Once it does (the
    discovery agent sets it), exceptions follow ARMv6-M: frames, EXC_RETURN,
    Handler mode, SVCall/PendSV/SysTick/NVIC priorities, PRIMASK, WFI/WFE,
    tail-chaining by re-checking what is pending, and lockup on a fault in
    the HardFault handler or a failed stacking.  Entry and exit cost
    ENTRY_CYCLES and EXIT_CYCLES, guesses until campaign D4 measures them;
  * DEMCR.VC_HARDERR starts set, so a HardFault halts the core until the
    debugger sends "cortex_m vector_catch none", as OpenOCD can leave it;
  * the non-striped SRAM alias (0x21000000) is served by callbacks, which
    Unicorn cannot execute from: code there faults (campaign D's code site
    S3 reads "not measured"; only the chip can time it).

Like the real chip, it refuses debugger access to the SIO (0xD0000000),
which only the cores can reach.

Only real hardware can confirm timing and peripheral behaviour.

    srv = StandIn(); srv.start()      # then connect an RSP client to srv.port
"""

import socket
import threading
import time

try:
    import unicorn as U
    import unicorn.arm_const as A
except ImportError:          # optional: pip install unicorn
    U = A = None

from ..arbiter import accesses
from ..cpu import CPU
from ..gpio import GPIO
from ..timing import pico_row, is_wide, APB_LOAD_EXTRA, APB_STORE_EXTRA

ROM_END = 0x4000
SRAM = (0x20000000, 0x42000)
FAULT_LOOP = 0x000000C0             # "HardFault handler": a b . in ROM
RESET_PC = 0x000000EE
PERIPH = {                           # base -> size (with the atomic aliases)
    0x4000C000: 0x4000,              # RESETS
    0x40014000: 0x4000,              # IO_BANK0
    0x4001C000: 0x4000,              # PADS_BANK0
}
SYSINFO = (0x40000000, 0x1000)
# Blocks whose clock is off after `reset halt` (clk_peri, clk_adc): on the
# chip they never finish coming out of reset, and a debugger access to one
# that has been released but is not done stalls the bus, and the debug port
# with it, until the board is power-cycled.  {RESETS bit: (base, name)}
CLOCKLESS = {0: (0x4004C000, 'ADC'), 16: (0x4003C000, 'SPI0'), 17: (0x40040000, 'SPI1'),
             22: (0x40034000, 'UART0'), 23: (0x40038000, 'UART1')}
RESETS_RESET, RESETS_DONE = 0x4000C000, 0x4000C008
CHIP_ID = 0x20002927                 # a placeholder: revision 2, part 0x0002, manufacturer 0x927
NONSTRIPED = (0x21000000, 0x40000)     # SRAM0-3 one bank after another (datasheet 2.6.2)
SIO = (0xD0000000, 0x1000)
DEBUG_ACCESS_CYCLES = 1000          # pad-clock time one debugger access takes (as test_gpio_fidelity)
SIO_MODEL = (0x050, 0x180)           # SIO offsets modelled by discover/interp_model.py, not gpio.py
PPB = (0xE000E000, 0x1000)
SYST_CSR, SYST_RVR, SYST_CVR, SYST_CALIB = 0xE000E010, 0xE000E014, 0xE000E018, 0xE000E01C
NVIC_ISER, NVIC_ICER, NVIC_ISPR, NVIC_ICPR, NVIC_IPR = 0xE000E100, 0xE000E180, 0xE000E200, 0xE000E280, 0xE000E400
CPUID, ICSR, VTOR, AIRCR, SCR, CCR = 0xE000ED00, 0xE000ED04, 0xE000ED08, 0xE000ED0C, 0xE000ED10, 0xE000ED14
SHPR2, SHPR3, SHCSR, MPU_TYPE = 0xE000ED1C, 0xE000ED20, 0xE000ED24, 0xE000ED90
DHCSR, DEMCR = 0xE000EDF0, 0xE000EDFC
CPUID_VALUE = 0x410CC601             # Cortex-M0+ r0p1, as the Pico SDK expects
VC_HARDERR = 1 << 10

# The exception model (ARMv6-M B1.5): used once VTOR points into SRAM, as the
# discovery agent sets it.  Until then a fault stops in a "fault loop" with no
# frame stacked, which is what Testing's traces expect.
NMI, HARDFAULT, SVCALL, PENDSV, SYSTICK = 2, 3, 11, 14, 15
ENTRY_CYCLES = 15       # Arm's published Cortex-M0+ interrupt latency (zero wait states); D4 measures it
EXIT_CYCLES = 13        # not published: a stand-in guess; D4 measures it
EXC_RETURNS = {0xFFFFFFF1: (False, False), 0xFFFFFFF9: (True, False), 0xFFFFFFFD: (True, True)}   # (to Thread, PSP)
QEMU_EXCEPTION_EXIT, QEMU_SVC = 8, 2

REGS = ['r0', 'r1', 'r2', 'r3', 'r4', 'r5', 'r6', 'r7', 'r8', 'r9', 'r10', 'r11', 'r12',
        'sp', 'lr', 'pc', 'xpsr', 'msp', 'psp', 'primask', 'control']

# sizes as OpenOCD describes a Cortex-M0+ (PRIMASK 1 bit, CONTROL 3 bits)
BITS = {'primask': 1, 'control': 3}
TARGET_XML = ('<?xml version="1.0"?><target version="1.0"><architecture>arm</architecture>'
              '<feature name="org.gnu.gdb.arm.m-profile">' +
              ''.join(f'<reg name="{n}" bitsize="{BITS.get(n, 32)}" regnum="{i}"/>' for i, n in enumerate(REGS)) +
              '</feature></target>')


class HangUp(Exception):
    """What OpenOCD does with some bad requests: drop the connection."""


def available():
    return U is not None


def _v6m_defined(hw1, hw2):
    """Is this an ARMv6-M instruction? (from discover/v6m.py, written from
    the ARM ARM, not from picosim's decoder)"""
    from ..discover import v6m
    if is_wide(hw1):
        return v6m.decode32(hw1, hw2).cls != 'undefined'
    return v6m.classify(hw1) != 'undefined'


def _reg(name):
    return getattr(A, 'UC_ARM_REG_' + name.upper())


class Chip:
    """The stand-in RP2040: Unicorn plus peripherals, a SysTick and (once
    VTOR points into SRAM) ARMv6-M exceptions."""

    def __init__(self, rom=None):
        uc = U.Uc(U.UC_ARCH_ARM, U.UC_MODE_THUMB | U.UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(A.UC_CPU_ARM_CORTEX_M0)
        uc.mem_map(0, ROM_END, U.UC_PROT_READ | U.UC_PROT_EXEC)
        if rom:
            uc.mem_write(0, bytes(rom[:ROM_END]))
        else:
            uc.mem_write(FAULT_LOOP, b'\xfe\xe7')       # b .
            uc.mem_write(RESET_PC, b'\xfe\xe7')
        uc.mem_map(*SRAM)
        for base, size in PERIPH.items():
            uc.mmio_map(base, size,
                        lambda u, off, sz, ud, b=base: self._periph_read(b + off, sz), None,
                        lambda u, off, sz, v, ud, b=base: self._periph_write(b + off, sz, v), None)
        uc.mmio_map(SYSINFO[0], SYSINFO[1], self._sysinfo_read, None, lambda *a: None, None)
        uc.mmio_map(SIO[0], SIO[1], self._sio_read, None, self._sio_write, None)
        uc.mmio_map(NONSTRIPED[0], NONSTRIPED[1], self._ns_read, None, self._ns_write, None)
        uc.mmio_map(PPB[0], PPB[1], self._ppb_read, None, self._ppb_write, None)
        uc.hook_add(U.UC_HOOK_MEM_READ | U.UC_HOOK_MEM_WRITE, self._check_align)
        uc.hook_add(U.UC_HOOK_INTR, self._intr)
        self.uc = uc
        self.demcr = VC_HARDERR          # the debug domain keeps it over a reset
        self.reset()

    dual = None                          # the second core and its scheduler (Dual), once core 1 is used

    def reset(self):
        self.gpio = GPIO()
        # The pads' clock: the core's cycles, plus time for each debugger
        # access (the chip's clocks run on while the core is halted, and one
        # SWD access is far longer than a pull's 54-72 cycles).  Without it a
        # pull set through the debugger never reached the pin (gpio.py's pull
        # timing, 2026-11-17).
        self.debug_cycles = 0
        self.gpio.clock = lambda: (self.dual.now() if self.dual else self.cycles) + self.debug_cycles
        self.dual = None                 # a reset puts core 1 back in its boot ROM, halted
        self._reset_core()

    def _reset_core(self):
        """The state each core has of its own (Dual swaps it), as at reset."""
        self.sio = None                  # divider, interpolators, spinlocks (_sio_model)
        self.cycles = 0
        self.syst = {'csr': 0, 'rvr': 0, 'cvr': 0}
        for r in REGS[:13]:
            self.uc.reg_write(_reg(r), 0)
        self.uc.reg_write(A.UC_ARM_REG_CONTROL, 0)
        self.uc.reg_write(A.UC_ARM_REG_PRIMASK, 0)
        self.uc.reg_write(A.UC_ARM_REG_SP, SRAM[0] + SRAM[1])
        self.uc.reg_write(A.UC_ARM_REG_LR, 0xFFFFFFFF)
        self.uc.reg_write(A.UC_ARM_REG_PC, RESET_PC)
        self.uc.reg_write(A.UC_ARM_REG_XPSR, 0x01000000)
        self.ipsr = 0
        self.active = []                 # exceptions being handled, oldest first
        self.pending = set()             # exception numbers
        self.npriv = 0                   # CONTROL.nPRIV while a handler runs
        self.vtor = 0
        self.iser = 0
        self.ipr = [0] * 8
        self.shpr2 = self.shpr3 = self.scr = 0
        self.lockup = False
        self.sleeping = False
        self.event = False
        self.tbit = 1                    # EPSR.T: Unicorn always starts in Thumb, so it is kept here
        self.fault_reason = None

    def exc_model(self):
        return SRAM[0] <= self.vtor < SRAM[0] + SRAM[1]

    # ── peripherals ─────────────────────────────────────────────────────────

    def _periph_read(self, addr, size):
        base = addr & ~0x3FFF
        reg = base | (addr & 0xFFF)
        v = self.gpio.read32(reg & ~3)
        if reg & ~3 == RESETS_DONE:
            v &= ~sum(1 << b for b in CLOCKLESS)          # their clocks are off: never done
        return (v >> (8 * (addr & 3))) & ((1 << (8 * size)) - 1)

    def _stall(self, a):
        """A debugger access to `a`: in a clockless block released from reset,
        it stalls the bus for good (until power_cycle())."""
        reset = self.gpio.read32(RESETS_RESET)
        for bit, (base, _) in CLOCKLESS.items():
            if base <= a < base + 0x4000 and not reset >> bit & 1:
                self.stalled = True

    def _periph_write(self, addr, size, value):
        """RP2040 datasheet §2.1.2: +0x1000 XOR, +0x2000 SET, +0x3000 CLR."""
        alias = (addr >> 12) & 3
        reg = (addr & ~0x3FFF) | (addr & 0xFFF)
        reg &= ~3
        if alias:
            old = self.gpio.read32(reg)
            value = (old ^ value, old | value, old & ~value)[alias - 1]
        self.gpio.write32(reg, value & 0xFFFFFFFF)

    def _sysinfo_read(self, uc, off, size, ud):
        return {0: CHIP_ID, 4: 0x2}.get(off & ~3, 0)       # CHIP_ID, PLATFORM (ASIC)

    @staticmethod
    def _striped(off):
        """Where a non-striped SRAM0-3 offset is in the striped window."""
        bank, word = off >> 16, (off & 0xFFFF) >> 2
        return SRAM[0] + 16 * word + 4 * bank + (off & 3)

    def _ns_read(self, uc, off, size, ud):
        return int.from_bytes(self.uc.mem_read(self._striped(off), size), 'little')

    def _ns_write(self, uc, off, size, value, ud):
        self.uc.mem_write(self._striped(off), (value & ((1 << (8 * size)) - 1)).to_bytes(size, 'little'))

    def _sio_read(self, uc, off, size, ud):
        if self.dual is not None and self.dual.sio.handles(SIO[0] + (off & ~3)):
            return self.dual.sio.read32(SIO[0] + (off & ~3))     # CPUID, FIFOs, spinlocks (picosim's sio.py)
        if SIO_MODEL[0] <= off < SIO_MODEL[1]:      # divider, interpolators, spinlocks, FIFO_ST
            return self._sio_model().read(off & ~3, self.cycles)
        return self.gpio.read32(SIO[0] + (off & ~3)) if off != 0 else 0   # CPUID = 0 (core 0)

    def _sio_write(self, uc, off, size, value, ud):
        if self.dual is not None and self.dual.sio.handles(SIO[0] + (off & ~3)):
            self.dual.sio.write32(SIO[0] + (off & ~3), value)
            return
        if SIO_MODEL[0] <= off < SIO_MODEL[1]:
            self._sio_model().write(off & ~3, value, self.cycles)
            return
        self.gpio.write32(SIO[0] + (off & ~3), value)

    def _sio_model(self):
        """The datasheet model of the SIO blocks gpio.py does not have
        (picosim/discover/interp_model.py), made on first use after a reset."""
        if self.sio is None:
            from ..discover.interp_model import SioModel
            self.sio = SioModel()
        return self.sio

    def _tick(self, n):
        """n processor clocks pass: SysTick counts them down."""
        self.cycles += n
        s = self.syst
        if not s['csr'] & 1:
            return
        while n > 0:
            if s['cvr'] == 0:
                if s['rvr'] == 0:
                    return                       # reload 0: the counter stays stopped
                s['cvr'] = s['rvr']
                n -= 1
                continue
            d = min(n, s['cvr'])
            s['cvr'] -= d
            n -= d
            if s['cvr'] == 0:
                s['csr'] |= 1 << 16              # COUNTFLAG
                if s['csr'] & 2:                 # TICKINT
                    self.pending.add(SYSTICK)

    def _prio(self, n):
        if n == NMI:
            return -2
        if n == HARDFAULT:
            return -1
        if n == SVCALL:
            return (self.shpr2 >> 24) & 0xC0
        if n == PENDSV:
            return (self.shpr3 >> 16) & 0xC0
        if n == SYSTICK:
            return (self.shpr3 >> 24) & 0xC0
        irq = n - 16
        return (self.ipr[irq // 4] >> (8 * (irq % 4))) & 0xC0

    def _exec_prio(self):
        p = min([256] + [self._prio(n) for n in self.active])
        if self.uc.reg_read(A.UC_ARM_REG_PRIMASK) & 1:
            p = min(p, 0)
        return p

    def _waiting(self):
        """Pending exceptions that are enabled, whatever their priority."""
        return [n for n in self.pending if n < 16 or (self.iser >> (n - 16)) & 1]

    def _to_take(self):
        cur = self._exec_prio()
        c = [n for n in self._waiting() if self._prio(n) < cur]
        return min(c, key=lambda n: (self._prio(n), n)) if c else None

    def _icsr(self):
        w = self._waiting()
        nxt = min(w, key=lambda n: (self._prio(n), n)) if w else 0
        return (self.ipsr | (nxt << 12) | ((any(n >= 16 for n in self.pending)) << 22)
                | ((SYSTICK in self.pending) << 26) | ((PENDSV in self.pending) << 28)
                | ((NMI in self.pending) << 31))

    def _ppb_read(self, uc, off, size, ud):
        a, s = PPB[0] + (off & ~3), self.syst
        if a == SYST_CSR:
            v = s['csr']
            if uc is not None:
                s['csr'] &= ~(1 << 16)           # a read by the core clears COUNTFLAG
            return v
        if a == SYST_RVR:
            return s['rvr']
        if a == SYST_CVR:
            return s['cvr']
        if a in (NVIC_ISER, NVIC_ICER):
            return self.iser
        if a in (NVIC_ISPR, NVIC_ICPR):
            return sum(1 << (n - 16) for n in self.pending if n >= 16)
        if NVIC_IPR <= a < NVIC_IPR + 32:
            return self.ipr[(a - NVIC_IPR) // 4]
        return {CPUID: CPUID_VALUE, ICSR: self._icsr(), VTOR: self.vtor, AIRCR: 0xFA050000,
                SCR: self.scr, CCR: 0x204, SHPR2: self.shpr2, SHPR3: self.shpr3,
                SHCSR: (SVCALL in self.pending) << 15, MPU_TYPE: 0x800,
                DHCSR: 0x00030003 | (self.sleeping << 18) | (self.lockup << 19),
                DEMCR: self.demcr}.get(a, 0)

    def _ppb_write(self, uc, off, size, value, ud):
        a, s = PPB[0] + (off & ~3), self.syst
        if a == SYST_CSR:
            s['csr'] = (s['csr'] & (1 << 16)) | (value & 7)
        elif a == SYST_RVR:
            s['rvr'] = value & 0xFFFFFF
        elif a == SYST_CVR:
            s['cvr'] = 0
            s['csr'] &= ~(1 << 16)
        elif a == NVIC_ISER:
            self.iser |= value
        elif a == NVIC_ICER:
            self.iser &= ~value
        elif a in (NVIC_ISPR, NVIC_ICPR):
            for i in range(32):
                if value >> i & 1:
                    (self.pending.add if a == NVIC_ISPR else self.pending.discard)(16 + i)
        elif NVIC_IPR <= a < NVIC_IPR + 32:
            self.ipr[(a - NVIC_IPR) // 4] = value & 0xC0C0C0C0
        elif a == ICSR:
            for bit, n, add in ((31, NMI, True), (28, PENDSV, True), (27, PENDSV, False),
                                (26, SYSTICK, True), (25, SYSTICK, False)):
                if value >> bit & 1:
                    (self.pending.add if add else self.pending.discard)(n)
        elif a == VTOR:
            self.vtor = value & 0xFFFFFF00
        elif a == SCR:
            self.scr = value & 0x16
        elif a == SHPR2:
            self.shpr2 = value & 0xC0000000
        elif a == SHPR3:
            self.shpr3 = value & 0xC0C00000
        elif a == DEMCR:
            self.demcr = value & 0x01000401
        elif a == AIRCR and (value >> 16) == 0x05FA and value & 4:
            self.reset()                         # SYSRESETREQ

    # ── faults ──────────────────────────────────────────────────────────────

    def _check_align(self, uc, access, addr, size, value, ud):
        if SIO[0] <= addr < SIO[0] + SIO[1]:
            self._sio_access = True
        elif 0x40000000 <= addr < 0x50000000:
            self._apb_access = 'w' if access == U.UC_MEM_WRITE else 'r'
        if size > 1 and addr % size:
            self._fault = f"unaligned {size}-byte access at 0x{addr:08X}"
            if access == U.UC_MEM_WRITE:
                self._undo = (addr, bytes(uc.mem_read(addr, size))) if self._mapped(addr) else None
            uc.emu_stop()

    def _mapped(self, addr):
        return addr < ROM_END or SRAM[0] <= addr < SRAM[0] + SRAM[1]

    def _ram(self, addr, n):
        return SRAM[0] <= addr and addr + n <= SRAM[0] + SRAM[1]

    def _intr(self, uc, intno, ud):
        self._intno = intno
        uc.emu_stop()

    # ── execution ───────────────────────────────────────────────────────────

    def pc(self):
        return self.uc.reg_read(A.UC_ARM_REG_PC)

    def step(self):
        """Run one instruction (or take one exception).  Returns 'ok',
        'bkpt' (stopped on a BKPT, not executed), 'fault' (without the
        exception model: stopped in the fault loop), 'catch' (HardFault
        entered with DEMCR.VC_HARDERR set: a debug halt), 'sleep' (WFI/WFE
        with nothing to wake it) or 'lockup'."""
        uc = self.uc
        exc = self.exc_model()
        if self.lockup:
            return 'lockup'
        if self.ipsr and not exc:
            return 'fault'
        if exc:
            n = self._to_take()
            if n is not None:
                self.sleeping = False
                return self._take(n, self.pc())
            if self.sleeping:
                if not self._waiting():
                    return 'sleep'
                self.sleeping = False            # a pending interrupt wakes it, even masked
        pc = self.pc()
        try:
            hw1 = int.from_bytes(uc.mem_read(pc, 2), 'little')
            hw2 = int.from_bytes(uc.mem_read(pc + 2, 2), 'little') if is_wide(hw1) else 0
        except U.UcError:
            return self._take_fault(f"fetch from 0x{pc:08X}", pc)
        if (hw1 & 0xFF00) == 0xBE00:
            return 'bkpt'
        if not _v6m_defined(hw1, hw2):
            # QEMU's Cortex-M0 still runs some ARMv7-M encodings (Thumb-2
            # data processing, CBZ, IT); the RP2040 does not
            return self._take_fault(f"undefined instruction 0x{hw1:04X}" + (f" 0x{hw2:04X}" if is_wide(hw1) else ''), pc)
        if (hw1 & 0xFF0F) == 0xBF00 and (hw1 >> 4) & 0xF not in (0, 2, 3, 4):
            # YIELD and the unallocated hints: NOPs on ARMv6-M (QEMU raises
            # an exception for YIELD instead)
            uc.reg_write(A.UC_ARM_REG_PC, pc + 2)
            self._tick(1)
            return 'ok'
        if self.dual is not None and hw1 in (0xBF20, 0xBF30, 0xBF40):
            return self.dual.hint(pc, hw1)           # WFE, WFI, SEV with two cores: picosim's rules
        if exc:
            if not self.tbit:
                self.fault_reason = "INVSTATE: executing with EPSR.T = 0"
                return self._take(HARDFAULT, pc)
            r = self._special(pc, hw1, hw2)
            if r:
                return r
        taken = self._cond_passes(hw1) if (hw1 & 0xF000) == 0xD000 and (hw1 >> 8) & 0xF < 0xE else None
        ctx = uc.context_save()
        self._fault, self._undo, self._intno = None, None, None
        self._sio_access = False
        self._apb_access = None
        try:
            uc.emu_start(pc | 1, 0xFFFFFFFF, count=1)
        except U.UcError as e:
            self._fault = self._fault or str(e)
        if exc and self._intno == QEMU_EXCEPTION_EXIT and not self._fault:
            # a branch to an EXC_RETURN value (bit 0 is the Thumb bit QEMU took off)
            target = self.pc() | ((uc.reg_read(A.UC_ARM_REG_XPSR) >> 24) & 1)
            self.tbit = 1
            self._tick(self._cost(hw1, hw2, taken))
            if self.ipsr:
                return self._return(target)
            return 'ok'                          # in Thread mode, just a branch: the fetch faults
        if exc and self._fault and 'INSN_INVALID' in self._fault and self.pc() != pc \
                and not (uc.reg_read(A.UC_ARM_REG_XPSR) >> 24) & 1:
            # a BX/BLX/POP to an even address: QEMU stops on the next fetch,
            # but the branch itself completed (the fault comes on that fetch)
            self.tbit = 0
            self._tick(self._cost(hw1, hw2, taken))
            return 'ok'
        if self._fault or self._intno is not None:
            uc.context_restore(ctx)
            if self._undo:
                uc.mem_write(*self._undo)
            return self._take_fault(self._fault or f"exception {self._intno}", pc)
        # Unicorn keeps the stack pointers' bottom bits; on ARMv6-M they always read 0
        for r in (A.UC_ARM_REG_PSP, A.UC_ARM_REG_MSP):
            v = uc.reg_read(r)
            if v & 3:
                uc.reg_write(r, v & ~3)
        self.tbit = (uc.reg_read(A.UC_ARM_REG_XPSR) >> 24) & 1    # a BX/BLX/POP to an even address clears it
        self._tick(self._cost(hw1, hw2, taken))
        return 'ok'

    def _take_fault(self, why, pc):
        if not self.exc_model():
            return self._enter_fault(why)
        self.fault_reason = why
        return self._take(HARDFAULT, pc)

    def _special(self, pc, hw1, hw2):
        """Instructions whose effect depends on state Unicorn does not have
        (Handler mode, the NVIC, sleep).  None: let Unicorn run it."""
        uc = self.uc
        if (hw1 & 0xFF00) == 0xDF00:                       # SVC
            if self._prio(SVCALL) >= self._exec_prio():
                self.fault_reason = "SVC at a priority that cannot take SVCall"
                return self._take(HARDFAULT, pc + 2)
            return self._take(SVCALL, pc + 2)
        if hw1 in (0xBF20, 0xBF30):                        # WFE, WFI
            uc.reg_write(A.UC_ARM_REG_PC, pc + 2)
            self._tick(2)                                  # Table 81: 2, not counting the wait
            if hw1 == 0xBF20 and self.event:
                self.event = False
            elif not self._waiting():
                s = self.syst
                if s['csr'] & 3 == 3 and s['rvr']:
                    self._tick(s['cvr'] or s['rvr'] + 1)   # asleep until SysTick fires
                else:
                    self.sleeping = True
                    return 'sleep'
            return 'ok'
        if hw1 == 0xBF40:                                  # SEV
            self.event = True
            uc.reg_write(A.UC_ARM_REG_PC, pc + 2)
            self._tick(1)
            return 'ok'
        if not self.ipsr:
            return None
        if hw1 == 0xF3EF and (hw2 & 0xF000) == 0x8000:     # MRS in Handler mode
            sysm, rd = hw2 & 0xFF, (hw2 >> 8) & 0xF
            flags = uc.reg_read(A.UC_ARM_REG_XPSR) & 0xF0000000
            v = {0: flags, 1: flags | self.ipsr, 2: flags, 3: flags | self.ipsr, 5: self.ipsr,
                 6: 0, 7: self.ipsr, 20: self.npriv}.get(sysm)
            if v is None:
                return None
            uc.reg_write(_reg(f'r{rd}'), v)
        elif (hw1 & 0xFFF0) == 0xF380 and hw2 == 0x8814:  # MSR CONTROL in Handler mode: SPSEL ignored
            self.npriv = uc.reg_read(_reg(f'r{hw1 & 0xF}')) & 1
        else:
            return None
        uc.reg_write(A.UC_ARM_REG_PC, pc + 4)
        self._tick(3)
        return 'ok'

    def _lock(self, why):
        self.fault_reason = why
        self.lockup = True
        self.uc.reg_write(A.UC_ARM_REG_PC, 0xFFFFFFFE)
        return 'lockup'

    def _take(self, n, ret):
        """Exception entry (ARMv6-M B1.5.6): stack 8 words, LR = EXC_RETURN,
        Handler mode on MSP, PC = the vector."""
        uc = self.uc
        if n == HARDFAULT and self.ipsr in (HARDFAULT, NMI):
            return self._lock(f"a fault in the HardFault handler ({self.fault_reason})")
        thread = self.ipsr == 0
        ctl = uc.reg_read(A.UC_ARM_REG_CONTROL)
        psp = thread and bool(ctl & 2)
        sp = uc.reg_read(A.UC_ARM_REG_PSP if psp else A.UC_ARM_REG_MSP) & ~3
        frame = (sp - 32) & ~7
        realign = 1 if frame != sp - 32 else 0
        x = uc.reg_read(A.UC_ARM_REG_XPSR)
        xpsr = (x & 0xF0000000) | (self.tbit << 24) | self.ipsr | (realign << 9)
        words = [uc.reg_read(_reg(r)) for r in ('r0', 'r1', 'r2', 'r3', 'r12', 'lr')] + [ret & ~1, xpsr]
        if not self._ram(frame, 32):
            return self._lock(f"stacking at 0x{frame:08X} failed")
        uc.mem_write(frame, b''.join(w.to_bytes(4, 'little') for w in words))
        uc.reg_write(A.UC_ARM_REG_PSP if psp else A.UC_ARM_REG_MSP, frame)
        if thread:
            self.npriv = ctl & 1
        uc.reg_write(A.UC_ARM_REG_CONTROL, 0)        # Handler mode: MSP, privileged
        uc.reg_write(A.UC_ARM_REG_LR, 0xFFFFFFF1 if not thread else (0xFFFFFFFD if psp else 0xFFFFFFF9))
        self.pending.discard(n)
        self.active.append(n)
        self.ipsr = n
        va = self.vtor + 4 * n
        if not self._ram(va, 4):
            return self._lock(f"vector fetch at 0x{va:08X} failed")
        vec = int.from_bytes(uc.mem_read(va, 4), 'little')
        uc.reg_write(A.UC_ARM_REG_PC, vec & ~1)
        uc.reg_write(A.UC_ARM_REG_XPSR, (x & 0xF0000000) | ((vec & 1) << 24))
        self.tbit = vec & 1
        self._tick(ENTRY_CYCLES)
        if n == HARDFAULT and self.demcr & VC_HARDERR:
            return 'catch'
        return 'ok'

    def _return(self, exc_return):
        """Exception return (ARMv6-M B1.5.8)."""
        uc = self.uc
        self._tick(EXIT_CYCLES)
        kind = EXC_RETURNS.get(exc_return)
        if kind is None or kind[0] != (len(self.active) == 1):
            self.fault_reason = f"exception return with EXC_RETURN 0x{exc_return:08X}"
            return self._take(HARDFAULT, self.pc())
        to_thread, psp = kind
        r = A.UC_ARM_REG_PSP if psp else A.UC_ARM_REG_MSP
        sp = uc.reg_read(r)
        if not self._ram(sp, 32):
            return self._lock(f"unstacking at 0x{sp:08X} failed")
        w = [int.from_bytes(uc.mem_read(sp + 4 * i, 4), 'little') for i in range(8)]
        self.active.pop()
        self.ipsr = self.active[-1] if self.active else 0
        uc.reg_write(A.UC_ARM_REG_CONTROL, (self.npriv | (2 if psp else 0)) if to_thread else 0)
        uc.reg_write(r, sp + 32 + (4 if w[7] & 0x200 else 0))
        for name, v in zip(('r0', 'r1', 'r2', 'r3', 'r12', 'lr'), w):
            uc.reg_write(_reg(name), v)
        uc.reg_write(A.UC_ARM_REG_XPSR, (w[7] & 0xF0000000) | (w[7] & (1 << 24)))
        uc.reg_write(A.UC_ARM_REG_PC, w[6] & ~1)
        self.tbit = (w[7] >> 24) & 1
        return 'ok'

    def _cond_passes(self, hw1):
        """Would B<cond> (encoding hw1) be taken with the current flags?"""
        f = self.uc.reg_read(A.UC_ARM_REG_XPSR) >> 28
        n, z, c, v = bool(f & 8), bool(f & 4), bool(f & 2), bool(f & 1)
        base = ((z, c, n, v, c and not z, n == v, n == v and not z)[((hw1 >> 8) & 0xF) >> 1])
        return base != bool((hw1 >> 8) & 1)

    def _cost(self, hw1, hw2, taken):
        group, row, rule, n, pc_write = pico_row(hw1, hw2)
        if rule == 'fixed':
            return n
        if rule == 'ldst':
            if self._sio_access:
                return 1                            # the SIO is single-cycle
            if self._apb_access:                    # picosim's (measured) APB cost
                return 2 + (APB_LOAD_EXTRA if self._apb_access == 'r' else APB_STORE_EXTRA)
            return 2
        if rule == 'bcond':
            return 2 if taken else 1
        return 1

    def _enter_fault(self, why):
        self.fault_reason = why
        self.ipsr = 3                                  # HardFault
        self.uc.reg_write(A.UC_ARM_REG_PC, FAULT_LOOP)
        return 'fault'

    def xpsr(self):
        v = self.uc.reg_read(A.UC_ARM_REG_XPSR)
        return (v & 0xF0000000) | (self.tbit << 24) | self.ipsr

    # ── debugger access ─────────────────────────────────────────────────────

    def read_reg(self, n):
        if n == 16:
            return self.xpsr()
        name = REGS[n] if n < len(REGS) else None
        if name is None:
            return 0
        if name == 'control' and self.ipsr and self.exc_model():
            return self.npriv
        return self.uc.reg_read(_reg(name)) & 0xFFFFFFFF

    def write_reg(self, n, v):
        if n >= len(REGS):
            return
        if n == 16:
            self.ipsr = v & 0x3F
            self.tbit = 1
            self.uc.reg_write(A.UC_ARM_REG_XPSR, (v & ~0x3F) | 0x01000000)
            return
        if n == 15:
            self.lockup = self.sleeping = False      # a new PC from the debugger leaves lockup
        self.uc.reg_write(_reg(REGS[n]), v & 0xFFFFFFFF)

    stalled = False                  # the debug port no longer reaches the chip (see _stall)

    def power_cycle(self):
        self.stalled = False
        self.reset()

    def read_mem(self, addr, n):
        self._stall(addr)
        if self.stalled:
            return bytes(n)                  # as OpenOCD answers once the debug port is gone
        self.debug_cycles += DEBUG_ACCESS_CYCLES
        if self._plain(addr, n):
            return bytes(self.uc.mem_read(addr, n))
        return bytes(self._debug_byte(a) for a in range(addr, addr + n))

    def _plain(self, addr, n):
        return (addr + n <= ROM_END) or (SRAM[0] <= addr and addr + n <= SRAM[0] + SRAM[1])

    def _debug_byte(self, a):
        if self._plain(a, 1):
            return self.uc.mem_read(a, 1)[0]
        w = a & ~3
        if any(b <= w < b + s for b, s in PERIPH.items()):
            v = self._periph_read(w, 4)
        elif SYSINFO[0] <= w < SYSINFO[0] + SYSINFO[1]:
            v = self._sysinfo_read(None, w - SYSINFO[0], 4, None)
        elif NONSTRIPED[0] <= w < NONSTRIPED[0] + NONSTRIPED[1]:
            v = self._ns_read(None, w - NONSTRIPED[0], 4, None)
        elif SIO[0] <= w < SIO[0] + SIO[1]:
            raise ValueError(a)      # the SIO is on the core's I/O port: not reachable by a debugger
        elif PPB[0] <= w < PPB[0] + PPB[1]:
            v = self._ppb_read(None, w - PPB[0], 4, None)
        else:
            raise ValueError(a)
        return (v >> (8 * (a & 3))) & 0xFF

    def write_mem(self, addr, data):
        self._stall(addr)
        if self.stalled:
            return
        self.debug_cycles += DEBUG_ACCESS_CYCLES
        if self._plain(addr, len(data)):
            self.uc.mem_write(addr, bytes(data))
            # Unicorn keeps translated code; new code there must not run the old
            self.uc.ctl_remove_cache(addr, addr + len(data))
            return
        if addr % 4 or len(data) % 4:
            raise ValueError(addr)
        for i in range(0, len(data), 4):
            a, v = addr + i, int.from_bytes(data[i:i + 4], 'little')
            if any(b <= a < b + s for b, s in PERIPH.items()):
                self._periph_write(a, 4, v)
            elif SIO[0] <= a < SIO[0] + SIO[1]:
                raise ValueError(a)  # as on the RP2040: the debugger cannot reach the SIO
            elif PPB[0] <= a < PPB[0] + PPB[1]:
                self._ppb_write(None, a - PPB[0], 4, v, None)
            elif NONSTRIPED[0] <= a < NONSTRIPED[0] + NONSTRIPED[1]:
                self._ns_write(None, a - NONSTRIPED[0], 4, v, None)
            else:
                raise ValueError(a)


# ── the second core (Stage 5 T5) ─────────────────────────────────────────────
#
# Core 1 lives on the same Unicorn machine as core 0: the same memory and
# peripherals, its own registers (a saved Unicorn context) and its own
# SysTick, NVIC, SCB, event register and divider (PER_CORE).  Dual swaps
# the two in and out.  Nothing here exists until a debugger uses core 1
# (its own GDB port, StandIn.port1), so single-core runs are untouched.
#
# The cores take turns by picosim's own scheduler: Dual borrows cpu.CPU's
# run_cores, catch_up, _interleave and the arbiter's helpers unchanged
# (they are written against a few CPUCore attributes, which _CoreView
# gives), with picosim's arbiter (arbiter.py) and SIO (sio.py: CPUID, the
# FIFOs, the spinlocks).  WFE, WFI and SEV follow picosim's core
# (picosim_core.cpp's do_wait, sleep_to, poll_sev).  So a dual-core result
# on the stand-in agrees with picosim by construction, like its SysTick: it
# checks the test runner and the instructions, not the chip's timing.
# One difference: Unicorn runs an LDM/STM/PUSH/POP whole, so the other
# core's instructions that picosim runs between its later accesses run
# just after it instead (the arbitration is the same).

CORE1_BOOT = 0x100                    # picosim's core 1 ROM loop (memmap.CORE1_BOOT)
CORE1_STACK = 0x20041000              # memmap.CORE1_STACK
NEVER = (1 << 64) - 1
PER_CORE = ('sio', 'cycles', 'syst', 'ipsr', 'active', 'pending', 'npriv', 'vtor', 'iser', 'ipr',
            'shpr2', 'shpr3', 'scr', 'lockup', 'sleeping', 'event', 'tbit', 'fault_reason', 'demcr')
WFE, WFI, SEV = 0xBF20, 0xBF30, 0xBF40


def _core1_rom():
    """picosim's core 1 boot ROM loop (core1_rom.s), as picosim's ROM has it."""
    from ..loader import build_core1_rom_elf
    from ..sim import load_elf
    mem = load_elf(build_core1_rom_elf())[0]
    return bytes(mem.rom[CORE1_BOOT:CORE1_BOOT + 0x100])


class _CoreView:
    """One of the stand-in's two cores, with the CPUCore attributes picosim's
    scheduler uses (m0_cycles, sleeping, parked, halted, step, sleep_to …)."""
    in_insn = False

    def __init__(self, d, i):
        self.d, self.core_id = d, i
        self.parked = False
        self.halted = False            # stopped: a BKPT, a fault, or the debugger holds it
        self.stop = None               # why it stopped ('bkpt', 'fault', 'catch', 'lockup')
        self.steps = 0
        self.insn_t0 = 0
        self.bus_wait_cycles = 0
        self.sleep_why = ''
        self.sev_seen = 0
        self.ctx = self.regs = self.attrs = None

    # its state: live on the chip while it is the active core, saved otherwise
    def _get(self, name):
        return getattr(self.d.chip, name) if self.d.active == self.core_id else self.attrs[name]

    def _set(self, name, v):
        if self.d.active == self.core_id:
            setattr(self.d.chip, name, v)
        else:
            self.attrs[name] = v

    m0_cycles = property(lambda s: s._get('cycles'))
    sleeping = property(lambda s: s._get('sleeping'), lambda s, v: s._set('sleeping', v))
    event_reg = property(lambda s: s._get('event'), lambda s, v: s._set('event', v))

    def get_reg(self, n):
        if self.d.active == self.core_id:
            return self.d.chip.uc.reg_read(_reg(REGS[n])) & 0xFFFFFFFF
        return self.regs[n]

    pc = property(lambda s: s.get_reg(15))
    lr = property(lambda s: s.get_reg(14))

    def read16(self, a):
        return int.from_bytes(self.d.chip.uc.mem_read(a, 2), 'little')

    def read8(self, a):
        return self.d.chip.uc.mem_read(a, 1)[0]

    def check_halt(self):
        pass

    # ── running ─────────────────────────────────────────────────────────────

    def step(self):
        """One instruction (CPUCore.step): the bus's access hook runs for an
        LDM/STM/PUSH/POP's later accesses, after it (see the note above)."""
        d = self.d
        d.activate(self.core_id)
        if self.halted or self.sleeping:
            return
        hook = d.bus.interleave and not d.hook_busy
        acc = accesses(self) if hook else []
        chip = d.chip
        self.insn_t0 = chip.cycles
        r = chip.step()
        self.steps += 1
        if r == 'sleep':
            self.sleep_why = 'WFI'
        elif r != 'ok':
            self.halted, self.stop = True, r
            if self.core_id == 1:
                d.c1_reply = 'S05'
        if len(acc) > 1:
            d.hook_busy = True
            try:
                for off, _, _ in acc[1:]:
                    d._interleave(self.core_id, self.insn_t0 + off)
            finally:
                d.hook_busy = False
            d.activate(self.core_id)

    def bus_wait(self, n):
        if n:
            self.d.activate(self.core_id)
            self.d.chip._tick(n)
            self.insn_t0 += n
            self.bus_wait_cycles += n

    def run(self, n, stops=None):
        """CPUCore.run / run_until: this core alone, until it stops, is
        parked (core1_wake), has run n instructions or (stops) reaches one
        of them after at least one instruction."""
        k = 0
        while k < n and not self.halted and not self.parked:
            if self.sleeping:
                if not self.sleep_until_wake():
                    break
                continue
            if stops and k and self.pc in stops:
                break
            self.step()
            k += 1
        return k

    def run_until(self, n, stops):
        return self.run(n, set(stops))

    # ── sleeping (picosim_core.cpp: could_wake, poll_sev, sleep_to) ─────────

    def poll_sev(self):
        if self.d.sev_count != self.sev_seen:
            self.sev_seen = self.d.sev_count
            self.event_reg = True

    def peer_running(self):
        o = self.d.cores[1 - self.core_id]
        return not o.parked and not o.halted

    def could_wake(self, wfe=False):
        self.d.activate(self.core_id)
        c = self.d.chip
        if ((c.syst['csr'] & 3) == 3 and c.syst['rvr']) or c.iser or c._waiting():
            return True
        return wfe and self.peer_running()

    def wake_pending(self):
        self.d.activate(self.core_id)
        return bool(self.d.chip._waiting())

    @property
    def next_check(self):
        s = self._get('syst')
        if (s['csr'] & 3) == 3 and s['rvr']:
            return self.m0_cycles + (s['cvr'] or s['rvr'] + 1)
        return NEVER

    def _advance(self, t):
        self.d.activate(self.core_id)
        if t > self.d.chip.cycles:
            self.d.chip._tick(t - self.d.chip.cycles)

    def _woken(self):
        if self.sleep_why == 'WFE':
            self.poll_sev()
        if self.wake_pending() or (self.sleep_why == 'WFE' and self.event_reg):
            self.sleeping = False
            return True
        return False

    def sleep_to(self, limit):
        if not self.sleeping:
            return True
        for _ in range(1000000):
            if self._woken():
                return True
            nxt = min(self.next_check, limit)
            if nxt <= self.m0_cycles:
                if self.m0_cycles >= limit:
                    return False
                nxt = self.m0_cycles + 1
            self._advance(nxt)
            if self.m0_cycles >= limit and self.next_check > limit:
                return self._woken()
        return False

    def sleep_until_wake(self):
        for _ in range(1000000):
            if self._woken():
                return True
            nxt = self.next_check
            if nxt == NEVER:
                return False
            self._advance(max(nxt, self.m0_cycles + 1))
        return False


class Dual:
    """The stand-in's two cores and picosim's scheduler for them."""
    # picosim's own scheduling code (cpu.py), on _CoreView cores
    run_cores = CPU.run_cores
    catch_up = CPU.catch_up
    core1_prelude = CPU.core1_prelude
    core1_wake = CPU.core1_wake
    core1_running = CPU.core1_running
    _step_core = CPU._step_core
    _interleave = CPU._interleave
    _first = CPU._first
    _first_access = CPU._first_access
    _wins_tie = CPU._wins_tie
    _arbitrate = CPU._arbitrate
    _blocked = CPU._blocked
    _at_getchar = CPU._at_getchar

    def __init__(self, chip):
        from ..arbiter import Arbiter
        from ..sio import SIO as PicoSIO
        self.chip = chip
        self.active = 0
        self.cores = [_CoreView(self, 0), _CoreView(self, 1)]
        self._core = self.cores[0]
        self.bus = type('Bus', (), {'interleave': False})()
        self.arbiter = Arbiter(priority=lambda: 0)       # BUS_PRIORITY: the stand-in has no BUSCTRL
        self.sio = PicoSIO(core_id=lambda: self.active, on_write=self.core1_wake)
        self._plan = [None, None]
        self._sched = None             # Python's loop: the C++ one (R3) needs picosim's C++ cores
        self._held_fault = None
        self._fast_run = False
        self._core1_waiting = False
        self.key_waiting = None
        self.waiting_key = False
        self.hook_busy = False
        self.sev_count = 0
        self.booted = False            # core 1 has run its boot ROM to its first sleep
        self.c1_reply = None           # core 1's stop reply, for its GDB connection
        uc = chip.uc
        rom = _core1_rom()
        uc.mem_write(CORE1_BOOT, rom)
        uc.ctl_remove_cache(CORE1_BOOT, CORE1_BOOT + len(rom))
        # core 1 as after reset: in its boot ROM loop, halted by the debugger
        c0 = self.cores[0]
        self._save(c0)
        chip._reset_core()
        uc.reg_write(A.UC_ARM_REG_SP, CORE1_STACK)
        uc.reg_write(A.UC_ARM_REG_PC, CORE1_BOOT)
        self._save(self.cores[1])
        self.cores[1].halted = True
        self._load(c0)

    def _save(self, v):
        uc = self.chip.uc
        v.ctx = uc.context_save()
        v.regs = [uc.reg_read(_reg(REGS[n])) & 0xFFFFFFFF for n in range(16)]
        v.attrs = {a: getattr(self.chip, a) for a in PER_CORE}

    def _load(self, v):
        self.chip.uc.context_restore(v.ctx)
        for a, val in v.attrs.items():
            setattr(self.chip, a, val)

    def activate(self, i):
        """Put core i's state on the chip (Unicorn's registers and the
        chip's per-core attributes)."""
        if self.active == i:
            return
        self._save(self.cores[self.active])
        self.active = i
        self._load(self.cores[i])

    def now(self):
        return max(v.m0_cycles for v in self.cores)

    def hint(self, pc, hw1):
        """WFE, WFI or SEV on the active core (picosim_core.cpp's exec of
        the hints and do_wait)."""
        chip, v = self.chip, self.cores[self.active]
        chip.uc.reg_write(A.UC_ARM_REG_PC, pc + 2)
        chip._tick(chip._cost(hw1, 0, None))
        if hw1 == SEV:
            chip.event = True                      # every core, this one included
            self.sev_count += 1
            v.sev_seen = self.sev_count
            return 'ok'
        wfe = hw1 == WFE
        if wfe:
            v.poll_sev()
            if chip.event:
                chip.event = False
                return 'ok'
        if not v.could_wake(wfe):
            return 'ok'                            # nothing could ever wake it: it goes on
        chip.sleeping = True
        v.sleep_why = 'WFE' if wfe else 'WFI'
        return 'ok'

    def set_clocks(self, c0, c1):
        """Start both cores' clocks where picosim's are (the test runner's
        `standin clocks`): the debugger's own code has moved the stand-in's
        core 0 on, and the order of the two cores' accesses depends on it."""
        for v, t in zip(self.cores, (c0, c1)):
            v._set('cycles', int(t))
        self.arbiter.reset()

    def boot_core1(self):
        """The debugger resumes core 1 the first time after a reset: it runs
        its boot ROM loop to its first sleep, then waits there (picosim's
        core1_prelude)."""
        c1 = self.cores[1]
        c1.halted = False
        if not self.booted:
            self.booted = True
            self.core1_prelude()
            self.activate(0)


class StandIn:
    """A GDB server for one client at a time, on 127.0.0.1:port."""

    def __init__(self, port=0, chip=None, lock=None, core=0):
        if U is None:
            raise RuntimeError("the stand-in needs Unicorn: pip install unicorn")
        self.chip = chip or Chip()
        self.core = core
        self.lock = lock or threading.RLock()     # both cores' servers share the chip
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(('127.0.0.1', port))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.bps = set()
        self.polling = True
        self.held_stop = None
        self.ack = True
        self._stop = False
        # core 1's own GDB server on the next free port, as OpenOCD gives each
        # RP2040 core one (without USE_CORE): see Dual
        self.core1 = StandIn(0, self.chip, self.lock, 1) if core == 0 else None
        self.port1 = self.core1.port if self.core1 else None

    def start(self):
        threading.Thread(target=self.serve, daemon=True).start()
        if self.core1:
            self.core1.start()
        return self

    def close(self):
        if self.core1:
            self.core1.close()
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.ack = True
            try:
                self._session(conn)
            except (OSError, ConnectionError):
                pass
            finally:
                conn.close()

    def _session(self, conn):
        self.buf = b''
        self.conn = conn
        while True:
            data = conn.recv(65536)
            if not data:
                return
            self.buf += data
            try:
                self._drain()
            except HangUp:
                return                     # like OpenOCD: drop the connection

    def _drain(self, running=False):
        """Answer every whole packet in self.buf.  While the core runs (as
        OpenOCD does, commands are answered then too) a ^C stops the drain:
        returns True."""
        while True:
            self.buf = self.buf.lstrip(b'+-')
            if self.buf.startswith(b'\x03'):
                self.buf = self.buf[1:]
                if running:
                    return True
                continue
            i = self.buf.find(b'$')
            j = self.buf.find(b'#', i)
            if i < 0 or j < 0 or len(self.buf) < j + 3:
                return False
            pkt = self.buf[i + 1:j].decode('latin-1')
            self.buf = self.buf[j + 3:]
            if self.ack:
                self.conn.sendall(b'+')
            try:
                reply = self.handle(pkt)
            except (HangUp, ConnectionError):
                raise
            except Exception:          # a bad request: answer it, keep serving
                reply = 'E02'
            if reply is not None:
                if pkt.startswith('qRcmd') or pkt == 'c':
                    self._send('O')      # OpenOCD's keep-alive, which a client must skip
                self._send(reply)
            if pkt == 'QStartNoAckMode':
                self.ack = False

    def _send(self, text):
        b = text.encode('latin-1')
        self.conn.sendall(b'$' + b + b'#%02x' % (sum(b) & 0xFF))

    def _interrupted(self):
        """While the core runs: answer what the client sent.  True on a ^C."""
        self.conn.setblocking(False)
        try:
            data = self.conn.recv(65536)
        except (BlockingIOError, OSError):
            data = None
        finally:
            self.conn.setblocking(True)
        if data == b'':
            raise ConnectionError              # the client hung up
        if data:
            self.buf += data
        return self._drain(running=True)

    def _halted(self, reply):
        """OpenOCD learns of a halt only by polling the core: with its
        polling off ('poll off'), the stop reply waits until polling is
        back on or the client interrupts.  A 'poll on' polls at once, so
        its stop reply goes out before the command's OK (_monitor)."""
        if self.polling:
            return reply
        self.held_stop = reply
        while self.held_stop and not self._stop:
            if self._interrupted():
                break
            time.sleep(0.005)
        reply, self.held_stop = self.held_stop, None
        return reply

    def handle(self, p):
        if p == 'c':
            return self._cont1() if self.core else self._cont()
        with self.lock:
            chip = self.chip
            if self.core == 0:
                if chip.dual is not None:
                    chip.dual.activate(0)
                return self._handle(p)
            if p == '?' or (p[:1] in 'qQ' and not p.startswith('qRcmd')):
                return self._handle(p)             # the connection's own set-up
            d = chip.dual or self._dual_on()
            d.activate(1)
            try:
                if p == 's':                       # core 1 alone, one instruction
                    c1 = d.cores[1]
                    c1.halted = False
                    c1.step()
                    c1.halted, d.c1_reply = True, None
                    return 'S05'
                return self._handle(p)
            finally:
                if chip.dual is d:
                    d.activate(0)

    def _dual_on(self):
        self.chip.dual = Dual(self.chip)
        return self.chip.dual

    def _handle(self, p):
        chip = self.chip
        if p.startswith('qSupported'):
            return 'PacketSize=4000;qXfer:features:read+;QStartNoAckMode+;hwbreak+'
        if p == 'QStartNoAckMode':
            return 'OK'
        if p.startswith('qXfer:features:read:target.xml:'):
            off, n = (int(x, 16) for x in p.rsplit(':', 1)[1].split(','))
            part = TARGET_XML[off:off + n]
            return ('l' if off + n >= len(TARGET_XML) else 'm') + part
        if p == '?':
            return 'S05'
        if p == 'g':
            return ''.join(chip.read_reg(i).to_bytes(4, 'little').hex() for i in range(17))
        if p.startswith('p'):
            return chip.read_reg(int(p[1:], 16)).to_bytes(4, 'little').hex()
        if p.startswith('P'):
            n, v = p[1:].split('=')
            n = int(n, 16)
            name = REGS[n] if n < len(REGS) else ''
            if len(v) * 4 != ((BITS.get(name, 32) + 7) // 8) * 8:
                raise HangUp(f"gdb sent {len(v) * 4} bits for a {BITS.get(name, 32)}-bit register ({name})")
            chip.write_reg(n, int.from_bytes(bytes.fromhex(v), 'little'))
            return 'OK'
        if p.startswith('m'):
            a, n = (int(x, 16) for x in p[1:].split(','))
            try:
                return chip.read_mem(a, n).hex()
            except (ValueError, U.UcError):
                return 'E01'
        if p.startswith('M'):
            head, data = p[1:].split(':')
            a, n = (int(x, 16) for x in head.split(','))
            try:
                chip.write_mem(a, bytes.fromhex(data))
            except (ValueError, U.UcError):
                return 'E01'
            return 'OK'
        if p == 's':
            chip.step()
            return 'S05'
        if p[:2] in ('Z1', 'z1', 'Z0', 'z0'):
            a = int(p.split(',')[1], 16)
            (self.bps.add if p[0] == 'Z' else self.bps.discard)(a)
            return 'OK'
        if p.startswith('qRcmd,'):
            return self._monitor(bytes.fromhex(p[6:]).decode())
        if p in ('D', 'k'):
            return 'OK'
        return ''

    def _monitor(self, cmd):
        """The OpenOCD commands the discovery runner sends.  The reply is
        console text (hex), as OpenOCD's is."""
        chip, words = self.chip, cmd.split()
        said = ''
        if words and words[0] == 'reset':
            chip.reset()
        elif words[:2] == ['cortex_m', 'vector_catch']:
            if words[2:] == ['none']:
                chip.demcr &= ~0x401
            elif words[2:] == ['all']:
                chip.demcr |= 0x401
            said = f"hard_err: {'catch' if chip.demcr & VC_HARDERR else 'ignore'}\n"
        elif words[:1] == ['poll']:
            if words[1:]:
                self.polling = words[1] == 'on'
                if self.polling and self.held_stop:
                    self._send(self.held_stop)       # as OpenOCD: polled before the OK
                    self.held_stop = None
            else:
                said = f"background polling: {'on' if self.polling else 'off'}\n"
        elif words == ['version']:
            said = "Open On-Chip Debugger 0.12.0 (picosim stand-in)\n"
        elif words[:2] == ['adapter', 'speed']:
            said = "adapter speed: 5000 kHz\n"
        elif words[:2] == ['standin', 'clocks'] and chip.dual is not None:
            # the test runner: start both cores' clocks where picosim's are (Dual.set_clocks)
            chip.dual.set_clocks(int(words[2], 0), int(words[3], 0))
        return said.encode().hex() if said else 'OK'

    def _cont(self):
        chip = self.chip
        if chip.dual is not None and chip.dual.booted:
            return self._cont_dual()
        first = True
        n = 0
        while True:
            if not first and chip.pc() in self.bps:
                return self._halted('S05')
            first = False
            r = chip.step()
            if r in ('lockup', 'sleep'):
                return self._stuck()
            if r != 'ok':
                return self._halted('S05')
            n += 1
            if n % 4096 == 0 and self._interrupted():
                return 'S02'

    # instructions per run_cores call while two cores run: each command to
    # core 1's server waits for the chunk in progress (the shared lock)
    DUAL_CHUNK = 256

    def _cont_dual(self):
        """Core 0 runs, and core 1 with it while the debugger lets it run:
        picosim's run_cores, a chunk at a time (the lock is free between
        chunks for core 1's server).  Core 0 stops on a BKPT, a fault or a
        breakpoint; core 1's BKPT or fault stops core 1 only (its server
        sends the stop reply)."""
        chip = self.chip
        with self.lock:
            d = chip.dual
            c0 = d.cores[0]
            c0.halted, c0.stop = False, None
            start = c0.steps
        while True:
            with self.lock:
                if chip.dual is not d:
                    return self._halted('S05')
                try:
                    n = d.run_cores(self.DUAL_CHUNK, stops=self.bps or None)
                finally:
                    d.activate(0)
                if c0.halted or (self.bps and c0.steps > start and c0.pc in self.bps):
                    if c0.halted and c0.stop == 'bkpt':
                        c0.halted = False      # stopped on it, not run: it can be resumed
                    return self._halted('S05')
                if n == 0:
                    stuck = True
                else:
                    stuck = False
            if stuck:
                return self._stuck()
            if self._interrupted():
                return 'S02'
            # let core 1's server take the lock (it waits to send a stop reply
            # or take a resume): Python's lock is not fair, so without a pause
            # this thread takes it back at once and core 1 starves (~0.5 s a stop)
            time.sleep(0.0005)

    def _cont1(self):
        """Core 1 resumed.  The first time after a reset it runs its boot ROM
        loop to its first sleep; after that it runs only along with core 0
        (Dual), so it stands still while core 0 is halted, as picosim's core
        1 does when core 0's main returns (decision E6).  Returns its stop
        reply: a BKPT or fault of its own, a reset, or the debugger's ^C."""
        chip = self.chip
        with self.lock:
            d = chip.dual or self._dual_on()
            d.c1_reply = None
            d.boot_core1()
            if d.cores[1].halted:
                return 'S05'
        while not self._stop:
            with self.lock:
                if chip.dual is not d:
                    return 'S05'                   # reset: core 1 halted with the chip
                if d.c1_reply:
                    reply, d.c1_reply = d.c1_reply, None
                    return reply
            if self._interrupted():
                with self.lock:
                    if chip.dual is d:
                        d.cores[1].halted = True
                return 'S02'
            time.sleep(0.002)
        raise ConnectionError

    def _stuck(self):
        """Locked up or asleep for good: the core runs on (doing nothing)
        until the debugger interrupts it, as a real one would."""
        while not self._stop:
            if self._interrupted():
                return 'S02'
            time.sleep(0.005)
        raise ConnectionError
