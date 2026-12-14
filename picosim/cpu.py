"""
ARMv6-M (Cortex-M0+) CPU core.

The execution engine is implemented in C++ (_picosim_core.CPUCore).
This module wraps it with the Python interface expected by sim.py:
  - register access via regs[], pc, sp, lr
  - flags N, Z, C, V
  - step() / check_halt() / is_32bit_thumb()
  - mem_read*/mem_write* delegating to the C++ core
  - SVC syscall dispatch
  - peripheral callbacks routed via the Memory object
"""

import os
import sys
import weakref

from ._picosim_core import CPUCore as _CPUCore, Bus as _CBus
from . import _picosim_core as _core_mod
from . import timing
from .arbiter import accesses, port_of
from .timer import TimerInReset
from .uart import UartInReset
from .memory import NarrowAccess
from .memmap import (STACK_TOP, SRAM_BASE, SRAM_END, FLASH_BASE, FLASH_END, ROM_END, fmt,
                     span)

SIMULATED_IO = ("SIO GPIO registers, CPUID, the inter-core FIFOs and spinlocks (0xD0000000), IO_BANK0 (0x40014000), "
                "PADS_BANK0 (0x4001C000), RESETS (0x4000C000), TIMER (0x40054000), UART0 (0x40034000) "
                "and the Cortex-M0+'s SysTick, NVIC and SCB (0xE000E000)")


# Why the program stopped, as it bears on the same program on a real Pico
# (RES-03).  SimulatorError.reason and stop_reason() give one of these.
HARDWARE_FAULT = 'hardware-fault'   # the Pico stops here too: a HardFault
MODEL_LIMIT = 'model-limit'         # the Pico has something here that picosim does not simulate
TEACHING_STOP = 'teaching-stop'     # the Pico would go on; picosim stops to show the mistake
STOP_LABELS = {HARDWARE_FAULT: "HardFault on the Pico too",
               MODEL_LIMIT: "picosim limitation (works on the Pico)",
               TEACHING_STOP: "teaching stop (the Pico would go on)"}


class SimulatorError(Exception):
    def __init__(self, *args, reason=None):
        super().__init__(*args)
        self.reason = reason            # HARDWARE_FAULT, MODEL_LIMIT, TEACHING_STOP or None


def stop_reason(exc):
    """What an exception that stopped the program means on a real Pico:
    HARDWARE_FAULT, MODEL_LIMIT or TEACHING_STOP; None when it is not one of
    those (an OS call picosim does not have, a file that will not load)."""
    for e in (exc, getattr(exc, '__cause__', None)):
        if getattr(e, 'reason', None):
            return e.reason
        if isinstance(e, _core_mod.HardwareFault):
            return HARDWARE_FAULT
        if isinstance(e, _core_mod.TeachingStop):
            return TEACHING_STOP
    return None


# What the RP2040 has where picosim has nothing (datasheet 2.2; measured on a
# Pico: hwfacts/memory_map.json).  An access to one of these is a picosim
# limitation: on the Pico it works.  (lo, hi, what is there)
PICO_HAS = (
    (FLASH_END, 0x11000000, "still the 16 MB XIP flash window (the Pico's flash chip is 2 MB; "
                            "picosim's flash ends at 0x101FFFFF)"),
    (0x11000000, 0x14000000, "another view of the flash through the XIP cache (no-allocate or no-cache)"),
    (0x14000000, 0x15000000, "the XIP cache's control registers (XIP_CTRL), repeated through the window "
                             "(measured on a Pico: reads work up to 0x14FFFFFB)"),
    (0x16000000, 0x18000000, "the XIP region past the cache's own memory, where reads worked on a Pico "
                             "(measured; the datasheet lists nothing there)"),
    (0x18000000, 0x20000000, "the flash interface's registers (XIP_SSI), repeated through the window "
                             "(measured on a Pico)"),
    (0x40000000, 0x40070000, "an APB peripheral's registers (clocks, UART1, SPI, I2C, ADC, PWM, "
                             "watchdog, RTC, TBMAN and others; reads work through 0x4006FFFF, "
                             "measured on a Pico)"),
    (0x50000000, 0x50100000, "the DMA controller's registers (and their repeats, measured on a Pico)"),
    (0x50100000, 0x50200000, "the USB controller's RAM and registers (and their repeats, measured on a Pico)"),
    (0x50200000, 0x50300000, "PIO0's registers (and their repeats, measured on a Pico)"),
    (0x50300000, 0x50400000, "PIO1's registers (and their repeats, measured on a Pico)"),
    (0x50400000, 0x50500000, "the XIP stream FIFO (XIP_AUX) and its repeats"),
    (0xD0000000, 0xD0001000, "an SIO register picosim does not have (the divider, the interpolators)"),
    (0xD0001000, 0xE0000000, "the SIO's registers again: they repeat through 0xDFFFFFFF (measured on a Pico)"),
    (0xE0000000, 0xE0100000, "one of the Cortex-M0+'s own registers (the PPB) that picosim does not "
                             "simulate: the debug registers (DHCSR, DEMCR, the breakpoint and watchpoint "
                             "units) and the rest; picosim has SysTick, the NVIC, the SCB and the MPU's "
                             "registers (not its protection)"),
    (0xE0100000, 0xF0000000, "the system region past the PPB, where reads worked on a Pico "
                             "(measured up to 0xEFFFFFFF)"),
)
# Where the RP2040 has nothing and a load or store HardFaults (datasheet 2.2;
# each range checked at the addresses in hwfacts/memory_map.json "probes").
PICO_NOTHING = (
    (ROM_END, 0x10000000),             # 0x00004000, 0x0FFFFFFC
    (SRAM_END, 0x21000000),            # 0x20042000, 0x20080000
    (0x21040000, 0x40000000),          # 0x21040000, 0x30000000
    (0x40070000, 0x50000000),          # 0x40070000
    (0x50500000, 0xD0000000),          # 0x50500000, 0x60000000, 0xA0000000 (the sweep)
    (0xF0000000, 0x100000000),         # 0xF0000000-0xFFFFFFFC (the sweep)
)
XIP_SRAM = (0x15000000, 0x15004000)    # the cache's own memory: faults while the cache is on

# Campaign A's sweep (discover/coverage.py) measures every address of the
# 4 GB on a Pico: hwfacts/memory_map.json "coverage", contiguous ranges, each
# with what a 32-bit load did there.  When it is there, unmapped_reason()
# answers from it; until then from the tables above and the datasheet.
_HWFACTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'hwfacts')
_COVERAGE = None                       # [(lo, hi, read32 result)], sorted; [] when not measured


def measured_coverage():
    """The measured ranges [(lo, hi, what a 32-bit load did: 'ok', 'fault',
    'hang' or 'not read: <why>')], or [] before the sweep has run."""
    global _COVERAGE
    if _COVERAGE is None:
        _COVERAGE = []
        try:
            import json
            with open(os.path.join(_HWFACTS, 'memory_map.json')) as f:
                cov = json.load(f).get('coverage') or {}
            _COVERAGE = [(int(r['lo'], 16), int(r['hi'], 16), (r.get('core') or {}).get('read32') or '')
                         for r in cov.get('ranges') or ()]
            _COVERAGE.sort()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            _COVERAGE = []
    return _COVERAGE


def set_measured_coverage(ranges):
    """Use these ranges (as measured_coverage() gives them) instead of
    hwfacts/; None reads hwfacts/ again.  For tests."""
    global _COVERAGE
    _COVERAGE = None if ranges is None else sorted(ranges)


def _measured(addr):
    import bisect
    cov = measured_coverage()
    if not cov:
        return None
    i = bisect.bisect_right([lo for lo, _, _ in cov], addr) - 1
    if i >= 0 and cov[i][0] <= addr < cov[i][1]:
        return cov[i]
    return None


def _pico_has(addr):
    for lo, hi, what in PICO_HAS:
        if lo <= addr < hi:
            return what
    return None


# Execute-never regions of the ARMv6-M default memory map (ARMv6-M ARM B3.1):
# Peripheral, Device and System.  Running code there is a HardFault on the
# chip, whatever a load does there.  Recorded on a Pico: the B1 fault cases
# that branched to 0x40054F04, 0x40028008, 0xE0100000 and 0xE55CE576
# (hwfacts/report.md).
XN_REGIONS = ((0x40000000, 0x60000000), (0xA0000000, 0x100000000))


def unmapped_reason(addr, access='data'):
    """(reason, what the Pico does there) for an address picosim has nothing
    at: MODEL_LIMIT and what the Pico has there, or HARDWARE_FAULT and a
    sentence on the Pico's HardFault.  access 'fetch': running code there."""
    if access == 'fetch' and any(lo <= addr < hi for lo, hi in XN_REGIONS):
        measured = 0x40000000 <= addr < 0x60000000 or addr >= 0xE0000000
        return HARDWARE_FAULT, ("On the Pico this is a HardFault too: code cannot run at this address, "
                                "because the Cortex-M0+ never fetches instructions from the peripheral, "
                                "device or system regions (execute-never" +
                                ("; recorded on a Pico)." if measured else ")."))
    m = _measured(addr)
    if m is not None:
        lo, hi, r32 = m
        where = f"{fmt(lo)}-{fmt(hi - 1)}"
        has = _pico_has(addr)
        if r32 == 'fault':
            if XIP_SRAM[0] <= addr < XIP_SRAM[1]:
                return HARDWARE_FAULT, ("On the Pico this is a HardFault too: the address is the XIP cache's "
                                        "own memory, which faults while the cache is on, as it is when a "
                                        f"program runs from flash (measured on a Pico: {where}).")
            return HARDWARE_FAULT, ("On the Pico this is a HardFault too: a load anywhere in "
                                    f"{where} faulted on a Pico (measured).")
        if r32 == 'ok':
            return MODEL_LIMIT, has or f"an address where a load worked on a Pico (measured: {where})"
        if r32 == 'hang' or 'hung' in r32:
            return HARDWARE_FAULT, (f"On the Pico a read at {where} hung the bus (measured): a program "
                                    "that reads there stops too, without a HardFault.")
        if r32.startswith('not read'):
            why = r32.split(':', 1)[1].strip() if ':' in r32 else r32
            if has:
                return MODEL_LIMIT, f"{has} (not read on a Pico by the address sweep: {why})"
            return HARDWARE_FAULT, ("On the Pico this is probably a HardFault too: the datasheet lists "
                                    f"nothing here, and the address sweep did not read it ({why}).")
    has = _pico_has(addr)
    if has:
        return MODEL_LIMIT, has
    if XIP_SRAM[0] <= addr < XIP_SRAM[1]:
        return HARDWARE_FAULT, ("On the Pico this is a HardFault too: the address is the XIP cache's "
                                "own memory, which faults while the cache is on, as it is when a program "
                                "runs from flash (measured on a Pico).")
    for lo, hi in PICO_NOTHING:
        if lo <= addr < hi:
            return HARDWARE_FAULT, ("On the Pico this is a HardFault too: the RP2040 has nothing at this "
                                    "address (datasheet 2.2; checked on a Pico).")
    return HARDWARE_FAULT, ("On the Pico this would most likely be a HardFault too: the RP2040 "
                            "datasheet lists nothing at this address (not measured on a Pico; "
                            "`python3 -m picosim.discover memmap --stages sweep` measures it).")


def unmapped_message(addr, write, insn_addr, access='data'):
    """Why an access to `addr` failed, in words a student can act on, and
    whether the Pico would fail there too (unmapped_reason()).
    access: 'fetch' (running code there), 'data' (a load or store) or 'debug'."""
    reason, what = unmapped_reason(addr, access)
    if access not in ('fetch', 'data'):
        pico = (f" On the Pico this address is {what}; picosim does not simulate it."
                if reason == MODEL_LIMIT else "")
        return (f"Nothing is at address {fmt(addr)} in picosim. Its memory is ROM "
                f"(0x00000000-0x00003FFF), flash (0x10000000-{fmt(FLASH_END - 1)}) and SRAM "
                f"(0x20000000-{fmt(SRAM_END - 1)}, and again without striping at "
                f"0x21000000-0x2103FFFF); the simulated I/O registers are {SIMULATED_IO}." + pico)
    if access == 'fetch':
        where = f"The program jumped to {fmt(addr)} and tried to run code there"
    else:
        what_ = "writes to" if write else "reads from"
        where = f"The instruction at {fmt(insn_addr)} {what_} {fmt(addr)}"
    if reason == MODEL_LIMIT:
        hint = (" The program's flash is at 0x10000000 in picosim."
                if 0x11000000 <= addr < 0x14000000 else
                f" picosim simulates only these Pico peripherals: {SIMULATED_IO}."
                if 0x40000000 <= addr < 0x60000000 or 0xD0000000 <= addr < 0xE0000000 else "")
        return (f"Not simulated: {where}. On the Pico that is {what}, so the access works there, "
                f"but picosim does not simulate it. This stop is a limit of picosim, not a mistake "
                f"in the program.{hint}")
    if SRAM_BASE - 0x100 <= addr < SRAM_BASE and access == 'data' and write:
        hint = (" That is just below SRAM, where the stack would go next: the stack has run out "
                "(too many nested calls or pushes without pops?).")
    elif SRAM_END <= addr < SRAM_END + 0x100 and access == 'data':
        hint = (f" That is just past the end of SRAM: the last byte of SRAM is {fmt(SRAM_END - 1)}. "
                f"The stack starts at {fmt(STACK_TOP)}, one past the end, and grows down, so the "
                "stack pointer must move down (push, or sub sp) before anything is stored at SP. "
                "Is the address in the register what you meant?")
    elif ROM_END <= addr < FLASH_BASE:
        hint = " That is past the end of the ROM. Is the address in the register what you meant?"
    elif XIP_SRAM[0] <= addr < XIP_SRAM[1]:
        hint = ""
    else:
        hint = (" Memory is ROM at 0x00000000, flash at 0x10000000 and SRAM at 0x20000000; "
                "is the address in the register what you meant?")
    if access == 'fetch' and any(lo <= addr < hi for lo, hi in XN_REGIONS):
        return f"Bus fault: {where}, where no code can run. {what}"
    return f"Bus fault: {where}, where picosim has nothing.{hint} {what}"


def svc_write_data(core):
    """The bytes SVC #0 (write) prints: R2 bytes from address R1, in memory,
    to file descriptor R0, which must be 1 (stdout) or 2 (stderr).  Every
    path that runs a program (the terminal, the GUI, its replays, Explain,
    the walkthrough) calls this, so they all stop the same way."""
    fd = core.get_reg(0)
    if fd not in (1, 2):
        raise SimulatorError(f"SVC #0 (write): file descriptor {fd} is not 1 (stdout) or 2 (stderr)")
    buf, n = core.get_reg(1), core.get_reg(2)
    if n and span(buf, n) is None:
        raise SimulatorError(f"SVC #0 (write): {n} bytes at {fmt(buf)} are not all inside one of "
                             f"ROM, flash or SRAM")
    return core.get_mem_slice(buf, n)


# ── the core, with callbacks Python's garbage collector can see ───────────────
#
# A callback stored straight into the C++ core (a std::function) holds a
# strong reference that Python's garbage collector cannot see.  Every handler
# refers back to its machine (_Bus.periph_read through the CPU, a replay's
# svc closure through the core), so each throw-away machine (Step back,
# Explain's forecasts, the walkthrough) made a cycle the collector could not
# break, and none was ever freed (review A1: 200 Step backs, 73 MB to 640 MB).
# Core keeps each handler in its own __dict__, where the collector does see
# it, and gives the C++ side only a small function that holds the core
# weakly.  Code that sets core.svc_handler = ... needs no change: a handler
# that refers back to its core (explain.py's forecast, walkthrough.py) is now
# an ordinary cycle the collector frees.  The CPU's own handlers (on the
# shared bus and on each core, see _weak) and the GPIO's clock (loader.py)
# hold the machine weakly, so a machine nothing else refers to (Step back's
# old one) is freed at once.

class Core(_CPUCore):
    """CPUCore whose peripheral_read, peripheral_write and svc_handler do not
    keep the machine alive."""


def _weak_callback(name):
    raw = getattr(_CPUCore, name)          # pybind11's property on the C++ member
    key = '_cb_' + name

    def get(self):
        return self.__dict__.get(key)

    def set_(self, fn):
        self.__dict__[key] = fn
        if fn is None:
            raw.__set__(self, None)
            return
        ref = weakref.ref(self)

        def call(*args):
            return ref().__dict__[key](*args)
        raw.__set__(self, call)

    setattr(Core, name, property(get, set_, doc=raw.__doc__))


for _name in ('peripheral_read', 'peripheral_write', 'svc_handler'):
    _weak_callback(_name)
del _name


def _weak(obj, name):
    """A function for the C++ side that calls obj.<name>(...) while obj is
    alive, holding obj only weakly (see above)."""
    ref = weakref.ref(obj)

    def call(*args):
        return getattr(ref(), name)(*args)
    return call


# ── CPU ────────────────────────────────────────────────────────────────────────


def _data_phase(hw):
    """1 when a 16-bit Thumb instruction reads or writes memory (its first
    data access is one cycle after it starts: LDR/STR, LDM/STM, PUSH/POP),
    else 0."""
    top = hw >> 12
    if top in (0x5, 0x6, 0x7, 0x8, 0x9, 0xC) or (hw & 0xF800) == 0x4800:
        return 1
    return 1 if (hw & 0xF600) == 0xB400 else 0     # PUSH 0xB4/B5, POP 0xBC/BD


def _order_key(c):
    """When core `c`'s next instruction touches the shared bus (decision E4:
    each access at the cycle it happens): its start, plus one for a load or
    store, whose data phase is its second cycle.  The core with the smaller
    key goes next (a tie goes to core 0).  An LDM/STM/PUSH/POP with several
    accesses still runs whole: only its first access is placed."""
    t = c.m0_cycles
    if c.sleeping or c.in_insn:
        return t
    try:
        hw = c.read16(c.pc)
    except Exception:                                   # noqa: BLE001 - not memory: it faults when run
        return t
    return t + _data_phase(hw)

class CPU:
    """The RP2040's two cores on one bus.  Everything here (registers, flags,
    step) is core 0's, as before Stage 5; core 1 is cores[1], parked until
    something launches it.  Memory and the peripheral callbacks are the
    bus's, so both cores see the same ones.  The cores are built here (not
    by _picosim_core.System) so they are Core objects, whose callbacks the
    garbage collector can see (review A1)."""

    def __init__(self, memory, entry, asm_map, sym_map, trace=False):
        self.bus     = _CBus()                     # ROM, flash, SRAM, IRQ lines (shared)
        self.cores   = [Core(self.bus, 0), Core(self.bus, 1)]
        self.cores[1].parked = True
        self._core   = self.cores[0]
        for c in self.cores:
            timing.install(c)          # the live RP2040 cycle count (core.m0_cycles)
        self.memory  = memory          # Memory object (for peripheral dispatch)
        self.asm_map = asm_map
        self.sym_map = sym_map
        self.trace   = trace
        self.gpio    = None            # GPIO object for display/interactive use
        self.timer   = None            # TIMER (timer.py)
        self.uart    = None            # UART0 (uart.py)
        self.printed = []              # what the program printed (for the prompt's check)
        self.echo    = True            # False: keep the output in printed only (picosim --check)
        self.input   = None            # bytes for getchar instead of the keyboard (picosim --check)
        self._pending = bytearray()    # the rest of a typed character's UTF-8 bytes
        self._irq_blocks = []          # peripherals with interrupt lines and time events

        # Initialise registers
        self._core.set_reg(13, STACK_TOP)    # SP
        self._core.set_reg(14, 0xFFFFFFFF)   # LR sentinel
        self._core.pc = entry
        # Core 1, as after reset: in ROM, at its wait loop (core1_rom.s), with
        # the SDK's core 1 stack; parked (asleep) until it is launched (Stage 5)
        from .memmap import CORE1_BOOT, CORE1_STACK
        if len(self.cores) > 1:
            self.cores[1].pc = CORE1_BOOT
            self.cores[1].set_reg(13, CORE1_STACK)
        # VTOR at main: the program's own table, as the SDK's start-up sets it
        # (memmap.PROGRAM_VECTORS; core 1's is set when it is launched)
        from .memmap import PROGRAM_VECTORS
        self._core.write32(0xE000ED08, PROGRAM_VECTORS)

        # Copy the program's ROM, flash and SRAM into the C++ core
        memory.image.load_into(self._core)

        # Wire callbacks: peripheral I/O and time events (the bus's) and SVC
        # (each core's).  All hold this CPU weakly, so a dropped one is freed
        # at once (review A1).
        self.bus.peripheral_read  = _weak(self, '_periph_read')
        self.bus.peripheral_write = _weak(self, '_periph_write')
        self.bus.event_cb         = _weak(self, '_event')
        if hasattr(self.bus, 'irq_rise_cb'):         # cores built before step 2b lack it
            self.bus.irq_rise_cb  = _weak(self, '_irq_rise')
        self.bus.lines_cb         = _weak(self, '_core_lines')
        if hasattr(self.bus, 'access_hook'):
            self.bus.access_hook  = _weak(self, '_interleave')   # E4: LDM/STM/PUSH/POP's later accesses
        self._held_fault = None
        # Bus contention between the cores (Stage 5 T5, arbiter.py): only
        # while both run (bus.interleave); BUSCTRL's BUS_PRIORITY sets who wins
        from .arbiter import Arbiter, BusCtrl
        self.busctrl = BusCtrl()
        self.arbiter = Arbiter(priority=(lambda b=self.busctrl: b.value))
        self._plan = [None, None]       # per core: [its instruction's accesses, the next one's index]
        # The two-core loop of run_cores in C++ (R3): the same rules, about
        # 40x faster.  PICOSIM_PY_SCHED=1 runs the Python loop below instead
        # (the reference tests/test_sched_native.py compares it with).
        self._sched = None
        if hasattr(_core_mod, 'Sched') and os.environ.get('PICOSIM_PY_SCHED') != '1':
            from .arbiter import APB_BUSY_LOAD, APB_BUSY_STORE
            self._sched = _core_mod.Sched()
            self._sched.apb_busy_load, self._sched.apb_busy_store = APB_BUSY_LOAD, APB_BUSY_STORE
            self._sched.priority = (lambda b=self.busctrl: b.value)
        # The server's "is a key waiting?" (None: always, as the CLI's stdin
        # and Step back's replay).  A core about to call getchar with no key
        # does not run; the run stops with waiting_key set (as core 0's
        # getchar has always stopped the GUI's Run).
        self.key_waiting = None
        self.waiting_key = False
        ref = weakref.ref(self)
        for i, c in enumerate(self.cores):
            c.svc_handler = (lambda num, i=i: ref()._svc_dispatch(num, ref().cores[i]))

    # ── peripheral callbacks ──────────────────────────────────────────────────
    # The C++ core calls these for every address outside ROM, flash and
    # SRAM.  An address no simulated peripheral claims stops the program —
    # never a silent read of 0: a bus fault where the Pico has nothing too (a
    # HardFault there), a picosim limitation where the Pico has something
    # picosim does not simulate (unmapped_reason).

    def _block(self, addr, write):
        block = self.memory.peripheral(addr)
        if block is None:
            c = self.cores[self.bus.active_core]
            raise SimulatorError(unmapped_message(addr, write, c.insn_addr, c.access),
                                 reason=unmapped_reason(addr, c.access)[0])
        return block

    def _periph_read(self, addr, nbytes):
        c = self.cores[self.bus.active_core]
        if c.access == 'fetch' and any(lo <= addr < hi for lo, hi in XN_REGIONS):
            # running code in an I/O block: a HardFault on the chip (execute-never)
            raise SimulatorError(unmapped_message(addr, False, c.insn_addr, 'fetch'), reason=HARDWARE_FAULT)
        b = self._block(addr, False)
        try:
            if nbytes == 4: v = b.read32(addr)
            elif nbytes == 2: v = b.read16(addr)
            else: v = b.read8(addr)
        except (TimerInReset, UartInReset) as e:
            raise SimulatorError(str(e), reason=HARDWARE_FAULT) from None
        except NarrowAccess:
            raise SimulatorError(self._narrow_message(addr, nbytes, False), reason=MODEL_LIMIT) from None
        if getattr(b, 'irq', False):
            self._irq_update()
        return v

    def _narrow_message(self, addr, nbytes, write):
        c = self.cores[self.bus.active_core]
        size, ins = ("byte", "STRB" if write else "LDRB") if nbytes == 1 else \
                    ("halfword", "STRH" if write else "LDRH")
        return (f"Not simulated: the instruction at {fmt(c.insn_addr)} "
                f"{'writes' if write else 'reads'} a {size} ({ins}) at the I/O register {fmt(addr)}. "
                f"picosim simulates this register only for word (32-bit) accesses, because how the "
                f"Pico answers a narrower one here has not been measured. This stop is a limit of "
                f"picosim, not a mistake in the program. Use LDR/STR with the whole 32-bit register.")

    def _periph_write(self, addr, val, nbytes):
        b = self._block(addr, True)
        try:
            if nbytes == 4: b.write32(addr, val)
            elif nbytes == 2: b.write16(addr, val)
            else: b.write8(addr, val)
        except (TimerInReset, UartInReset) as e:
            raise SimulatorError(str(e), reason=HARDWARE_FAULT) from None
        except NarrowAccess:
            raise SimulatorError(self._narrow_message(addr, nbytes, True), reason=MODEL_LIMIT) from None
        if getattr(b, 'irq', False):
            self._irq_update()
            bus = self.bus
            bus.next_event = min(bus.next_event, self._next_event(self._now()))
            for c in self.cores:                     # each core looks again (its next_check is older)
                c.events_moved()

    # ── interrupt lines and time events (Stage 4) ─────────────────────────────
    # A peripheral with irq = True has irq_lines() (a mask of IRQ0-31) and
    # may have advance(now) and next_event(now) (RP2040 cycles).  The bus
    # holds the lines both cores' NVICs see; the core calls _event at the
    # next event's time.

    def _now(self):
        return self.cores[self.bus.active_core].m0_cycles

    def _core_lines(self, core):
        """Core `core`'s IRQ lines now: IO_IRQ_BANK0 from its own PROCn_INTS,
        SIO_IRQ_PROCn to core n only (a block with irq_per_core = True takes
        the core); every other line reaches both cores."""
        lines = 0
        for b in self._irq_blocks:
            lines |= b.irq_lines(core) if getattr(b, 'irq_per_core', False) else b.irq_lines()
        return lines

    def _irq_update(self):
        shared, per = 0, []
        for b in self._irq_blocks:
            if getattr(b, 'irq_per_core', False):
                per.append(b)
            else:
                shared |= b.irq_lines()
        for c in range(len(self.cores)):
            lines = shared
            for b in per:
                lines |= b.irq_lines(c)
            self.bus.set_core_irq_lines(c, lines)

    def _next_event(self, now):
        nxt = (1 << 64) - 1
        for b in self._irq_blocks:
            f = getattr(b, 'next_event', None)
            if f:
                nxt = min(nxt, f(now))
        return nxt

    def _irq_rise(self, now):
        """Read-only: (when the next peripheral IRQ line rises after `now`,
        the lines rising then), for the core's on-time exception entry
        (interrupt-timing-plan step 2b)."""
        best, mask = (1 << 64) - 1, 0
        core = self.bus.active_core
        for b in self._irq_blocks:
            f = getattr(b, 'irq_rise', None)
            if f:
                t, m = f(now, core) if getattr(b, 'irq_per_core', False) else f(now)
                if t < best:
                    best, mask = t, m
                elif t == best:
                    mask |= m
        return best, mask

    def _event(self, now):
        for b in self._irq_blocks:
            f = getattr(b, 'advance', None)
            if f:
                f(now)
        self._irq_update()
        return self._next_event(now)

    # ── two cores (Stage 5 T3) ────────────────────────────────────────────────
    # Core 1 runs its boot ROM loop from reset (core1_rom.s): it empties its
    # FIFO, pushes a 0 to core 0 and sleeps in WFE, as on a Pico (whose NVIC
    # shows SIO_IRQ_PROC0 pending after boot, D4's ISPR).  picosim runs that
    # at the start and then parks core 1 while it sleeps there, so a program
    # that never uses core 1 runs core 0 alone at full speed.  Core 0's first
    # FIFO write (sio.on_write) un-parks it; from then on run_cores() steps
    # the core that is behind in RP2040 cycles (decision E4).

    def core1_prelude(self):
        """Core 1 from reset to its first sleep in the boot ROM loop."""
        c1 = self.cores[1] if len(self.cores) > 1 else None
        if c1 is None:
            return
        c1.parked = False
        for _ in range(64):
            c1.step()
            if c1.sleeping or c1.halted:
                break
        c1.parked = True
        self._core1_waiting = True                  # parked asleep in the ROM loop, not halted

    def core1_wake(self):
        """Core 0 wrote the FIFO: core 1 (asleep in its ROM loop, or in its
        own WFE) goes back on the shared clock."""
        c1 = self.cores[1] if len(self.cores) > 1 else None
        if c1 is not None and c1.parked and getattr(self, '_core1_waiting', False):
            c1.parked = False
            if getattr(self, '_fast_run', False):
                # core 0 is in its own fast run(): stop it right after this
                # write (its loop ends on `parked`, no extra test per
                # instruction); run_cores() un-parks it and shares the clock
                self._core.parked = True

    def core1_running(self):
        c1 = self.cores[1] if len(self.cores) > 1 else None
        return c1 is not None and not c1.parked and not c1.halted

    def run_cores(self, max_steps, stops=None, core0_steps=None):
        """Run until core 0 halts (its main returned: the program ends, core 1
        stays where it is, decision E6), `max_steps` instructions (both cores),
        core 0 has run `core0_steps` instructions in all (its `steps`), a
        breakpoint in `stops` on core 0 (after at least one instruction), or
        core 0 about to call getchar (SVC #3), as CPUCore.run_until.
        With core 1 parked or halted: core 0's own run()/run_until().

        One order everywhere (Run, Step, Step back's replay): core 1 goes
        whenever it is behind core 0's clock (a tie goes to core 0), and a
        run that stops leaves core 1 caught up, so a core-0 position names
        one state of both cores."""
        c0 = self._core
        c1 = self.cores[1] if len(self.cores) > 1 else None
        stopset = set(stops or ())
        n = 0
        self.waiting_key = False
        while n < max_steps and not c0.halted:
            if core0_steps is not None and c0.steps >= core0_steps:
                break
            if not self.core1_running():
                # core 0 alone, at full speed, until it ends, stops, or wakes core 1
                left = max_steps - n
                if core0_steps is not None:
                    left = min(left, core0_steps - c0.steps)
                self._fast_run = True
                self.bus.interleave = False                 # core 1 not running: no one to interleave
                try:
                    n += c0.run_until(left, sorted(stopset)) if stops is not None else c0.run(left)
                finally:
                    self._fast_run = False
                woke = c0.parked                            # core1_wake() stopped it
                c0.parked = False
                if not woke or c0.halted:
                    break                                   # ended, a stop, getchar, or asleep for good
                continue
            if self._sched is not None:
                k, why = self._run_both(c0, c1, max_steps - n, n, stops, core0_steps)
                n += k
                if why == 2:
                    self.waiting_key = True                 # a getchar with no key: wait for one
                    return n
                if why == 1:
                    continue                                # core 1 stopped: core 0 alone
                break
            self.bus.interleave = True
            a, b = (c0, c1) if self._first(c0, c1) is c0 else (c1, c0)
            if a.sleeping and not a.sleep_to(b.m0_cycles):
                # a sleeps at least until b's time
                if b.sleeping:
                    if not b.sleep_to(a.m0_cycles):
                        # both asleep at the same time: on to the earlier one's next event
                        t = min(a.next_check, b.next_check)
                        if t >= (1 << 64) - 1:
                            break                           # nothing in picosim will wake either
                        t = max(t, max(a.m0_cycles, b.m0_cycles) + 1)   # always move on
                        a.sleep_to(t)
                        b.sleep_to(t)
                    continue
                a = b                                       # b is awake: it goes next (a tie
                                                            # with a sleeping core would spin)
            if a is c0 and stops is not None:
                if n and c0.pc in stopset:
                    break
                if self._at_getchar(c0):
                    break
            if self._blocked(a):
                self.waiting_key = True                     # a getchar with no key: wait for one
                return n
            self._step_core(a)
            n += 1
        if not c0.halted:
            n += self.catch_up()
        return n

    _PORT_IDX = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 'ROM': 6, 'APB': 7}
    _PORT_KEY = {v: k for k, v in _PORT_IDX.items()}

    def _run_both(self, c0, c1, max_steps, n_before, stops, core0_steps):
        """run_cores' two-core loop in C++ (Sched.run_both), with the
        arbiter's state handed over and back.  Returns (instructions, why)."""
        a, s, P, K = self.arbiter, self._sched, self._PORT_IDX, self._PORT_KEY
        s.load_arbiter([(P[p], t, c) for p, (t, c) in a.granted.items()],
                       [(P[p], c, t) for (p, c), t in a.last.items()],
                       a.apb_free, tuple(a.waits),
                       [(c, t, w, P[p]) for c, t, w, p in a.log])
        try:
            return s.run_both(c0, c1, max_steps, n_before, stops is not None, list(stops or ()),
                              -1 if core0_steps is None else core0_steps, self.key_waiting)
        except Exception as e:                              # a fault: say which core
            if s.fault_core == 1 and e.args and isinstance(e.args[0], str) \
                    and not e.args[0].startswith('Core 1'):
                e.args = (f"Core 1: {e.args[0]}",) + e.args[1:]
            raise
        finally:
            g, last, apb, waits, log = s.store_arbiter()
            a.granted = {K[p]: (t, c) for p, t, c in g}
            a.last = {(K[p], c): t for p, c, t in last}
            a.apb_free = apb
            a.waits = list(waits)
            a.log = [(c, t, w, K[p]) for c, t, w, p in log]
            self._plan = [None, None]

    def progress_mark(self):
        """Changes whenever either core moves (an instruction or time asleep)."""
        return tuple((c.steps, c.m0_cycles) for c in self.cores)

    STUCK = ("both cores are asleep (WFE/WFI) and nothing in picosim will wake them: "
             "no interrupt or timer is due, and no SEV is coming")

    def _step_core(self, c):
        try:
            self._arbitrate(c)
            c.step()
            c.check_halt()
            if self._held_fault is not None:                # the other core faulted inside c's
                c, e = self._held_fault                     # LDM/STM/PUSH/POP (_interleave)
                self._held_fault = None
                raise e
        except Exception as e:                              # a fault: say which core
            if c is not self._core and e.args and isinstance(e.args[0], str) \
                    and not e.args[0].startswith('Core 1'):
                e.args = (f"Core 1: {e.args[0]}",) + e.args[1:]
            raise

    def raise_held(self):
        """After a step_cycle() called directly (the server's Step cycle):
        raise a fault the other core hit inside this core's instruction."""
        if self._held_fault is not None:
            c, e = self._held_fault
            self._held_fault = None
            if c is not self._core and e.args and isinstance(e.args[0], str) \
                    and not e.args[0].startswith('Core 1'):
                e.args = (f"Core 1: {e.args[0]}",) + e.args[1:]
            raise e

    def _interleave(self, core_id, t):
        """Core `core_id` is inside an LDM/STM/PUSH/POP and its next data
        access is at cycle `t` (decision E4): the other core first runs every
        instruction whose own bus access comes before that (a tie goes to
        core 0), whole.  A fault there is held until the interrupted
        instruction ends (_step_core raises it)."""
        if self._held_fault is not None:
            return
        x, y = self.cores[core_id], self.cores[1 - core_id]
        acc = None                                          # this access: (offset, addr, write)
        plan = self._plan[core_id]
        if plan is not None:
            plan[1] += 1
            if plan[1] < len(plan[0]):
                acc = plan[0][plan[1]]
        if not (y.parked or y.halted or self._core.halted):
            try:
                while not y.halted and not y.parked:
                    if y.sleeping:
                        if not y.sleep_to(t):
                            break                           # asleep past t
                        continue
                    k = _order_key(y)
                    if k > t or self._blocked(y):
                        break
                    if k == t and not self._wins_tie(y, core_id, acc):
                        break
                    self._arbitrate(y)
                    y.step()
                    y.check_halt()
            except Exception as e:                          # noqa: BLE001 - raised by _step_core
                self._held_fault = (y, e)
        if acc is not None:                                 # this access, after the other core's
            g = self.arbiter.grant(core_id, t, acc[1], acc[2])
            if g > t:
                x.bus_wait(g - t)

    def catch_up(self):
        """Core 1 runs (whole instructions, or asleep) until it is no longer
        behind core 0's clock: after a Step on core 0 (decision E5: the other
        core moves when the shared clock passes it).  Returns its instructions."""
        c0 = self._core
        c1 = self.cores[1] if len(self.cores) > 1 else None
        n = 0
        self.bus.interleave = self.core1_running()
        while self.core1_running() and self._first(c0, c1) is c1:          # run_cores' own rule
            if c1.sleeping:
                if not c1.sleep_to(c0.m0_cycles):
                    break                                   # still asleep at core 0's time: core 0 goes
                continue
            if self._blocked(c1):
                break                                       # waits for a key (the next run says so)
            self._step_core(c1)
            n += 1
        return n

    # ── bus contention (Stage 5 T5, arbiter.py) ─────────────────────────────

    def _first(self, c0, c1):
        """Which core goes next (decision E4): the one whose next bus access
        comes first; at the same cycle on the same port, the arbiter's
        winner; otherwise core 0."""
        k0, k1 = _order_key(c0), _order_key(c1)
        if k0 != k1:
            return c0 if k0 < k1 else c1
        if self._wins_tie(c1, 0, self._first_access(c0)):
            return c1
        return c0

    def _first_access(self, c):
        if c.sleeping or c.in_insn or c.halted:
            return None
        acc = accesses(c)
        return acc[0] if acc else None

    def _wins_tie(self, y, other_id, other_acc):
        """Core y's next access and the other core's access `other_acc`
        come in the same cycle: does y go first?"""
        ya = self._first_access(y)
        if ya is not None and other_acc is not None:
            p = port_of(ya[1])
            if p is not None and p == port_of(other_acc[1]):
                return self.arbiter.winner(p, y.core_id, other_id) == y.core_id
        return y.core_id == 0 and other_id != 0             # no clash: core 0 first, as before

    def _arbitrate(self, c):
        """Before core c starts an instruction with both cores running: its
        first data access waits if the port is taken (arbiter.grant); its
        later ones are placed by the access hook (_interleave)."""
        if not self.bus.interleave or c.in_insn or c.sleeping or c.halted:
            self._plan[c.core_id] = None
            return
        acc = accesses(c)
        self._plan[c.core_id] = [acc, 0] if acc else None
        if acc:
            off, addr, write = acc[0]
            t = c.m0_cycles + off
            g = self.arbiter.grant(c.core_id, t, addr, write)
            if g > t:
                c.bus_wait(g - t)

    def before_insn(self, c):
        """The server's cycle-by-cycle Step: core c (core 0) is about to
        start an instruction on the shared clock."""
        self._arbitrate(c)

    def _blocked(self, c):
        """Core `c` is about to call getchar and no key is waiting."""
        if self.key_waiting is None or c.in_insn or c.sleeping or not self._at_getchar(c):
            return False
        return not self.key_waiting()

    def _at_getchar(self, c):
        pc = c.pc
        try:
            return (c.read8(pc) | c.read8(pc + 1) << 8) == 0xDF03
        except Exception:                                   # noqa: BLE001 - not memory: not getchar
            return False

    def outside_change(self):
        """Something outside the program changed (a pin clicked, a key typed):
        update the interrupt lines and wake a sleeping core that can now go on."""
        self._irq_update()
        bus = self.bus
        bus.next_event = min(bus.next_event, self._next_event(self._now()))
        for c in self.cores:
            c.events_moved()
        for c in self.cores:
            if c.sleeping:
                c.wake()

    # ── SVC syscall dispatch (called from C++ core) ───────────────────────────

    def uart_out(self, text):
        """UART0's output (what left GP0) in the terminal, like putchar's."""
        self.printed.append(text)
        if self.echo:
            sys.stdout.write(text)
            sys.stdout.flush()

    def _svc_dispatch(self, num, core=None):
        core = self._core if core is None else core    # the core that ran the SVC
        if num == 0:
            # write(fd, buf_addr, len) — to the terminal only (fd 1 or 2)
            fd  = core.get_reg(0)            # svc_write_data refuses anything but 1 and 2
            sys.stdout.flush()
            data = svc_write_data(core)
            self.printed.append(bytes(data).decode('latin-1'))
            if self.echo:
                os.write(fd, data)
        elif num == 1:
            # exit(code)
            raise SystemExit(core.get_reg(0))
        elif num == 2:
            # putchar(c)
            b = core.get_reg(0) & 0xFF
            self.printed.append(chr(b))
            if self.echo:                  # the byte itself, as the Pico's serial line sends it
                sys.stdout.flush()
                out = getattr(sys.stdout, 'buffer', None)
                if out is not None:
                    out.write(bytes((b,)))
                    out.flush()
                else:
                    sys.stdout.write(chr(b))
                    sys.stdout.flush()
        elif num == 3:
            # getchar() — read one byte without requiring Enter.  At the end
            # of the input (a pipe or file that has run out) it returns -1
            # (0xFFFFFFFF), the C library's EOF.  It is always one byte
            # (0-255), as on the Pico's serial line: a character such as €
            # arrives as its UTF-8 bytes, one getchar each.
            core.set_reg(0, self._getchar())
        else:
            raise SimulatorError(f"Unknown SVC #{num}")

    def _getchar(self):
        """The next input byte (0-255), or 0xFFFFFFFF at the end of the input.
        A character that is more than one byte in UTF-8 (such as €) is
        handed out one byte per call, as the Pico's serial line would."""
        if self.input is not None:
            if not self.input:
                return 0xFFFFFFFF
            b = self.input[0]
            del self.input[0]
            return b
        if not self._pending:
            ch = self._read_char()
            if not ch:
                return 0xFFFFFFFF
            self._pending = bytearray(ch.encode('utf-8', 'surrogateescape'))
        b = self._pending[0]
        del self._pending[0]
        return b

    @staticmethod
    def _read_char():
        """One character from the keyboard (no Enter needed) or the pipe."""
        try:
            import tty, termios
            fd = sys.stdin.fileno()
            try:
                old = termios.tcgetattr(fd)
            except (termios.error, AttributeError, ValueError, OSError):
                return sys.stdin.read(1)              # not a terminal: a pipe or a file
            try:
                tty.setraw(fd)
                return sys.stdin.read(1)
            finally:                                  # the terminal always gets its settings back
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except ImportError:
            try:
                import msvcrt
                return msvcrt.getwch()
            except ImportError:
                return sys.stdin.read(1)

    # ── register accessors ────────────────────────────────────────────────────

    @property
    def regs(self):
        """Return the 16 registers as a list (read view; use set_reg to write)."""
        return self._core.regs

    @property
    def pc(self): return self._core.pc
    @pc.setter
    def pc(self, v): self._core.pc = v

    @property
    def sp(self): return self._core.sp
    @sp.setter
    def sp(self, v): self._core.sp = v

    @property
    def lr(self): return self._core.lr
    @lr.setter
    def lr(self, v): self._core.lr = v

    def set_reg(self, n, v):
        self._core.set_reg(n & 15, v)

    # ── flags ─────────────────────────────────────────────────────────────────

    @property
    def N(self): return self._core.N
    @property
    def Z(self): return self._core.Z
    @property
    def C(self): return self._core.C
    @property
    def V(self): return self._core.V

    # ── state ─────────────────────────────────────────────────────────────────

    @property
    def halted(self): return self._core.halted
    @halted.setter
    def halted(self, v): self._core.halted = v

    @property
    def steps(self): return self._core.steps

    # ── peripheral registration ───────────────────────────────────────────────

    def add_peripheral(self, block):
        """Register a MemoryBlock peripheral with the memory system."""
        self.memory.add_block(block)
        if getattr(block, 'irq', False):
            self._irq_blocks.append(block)

    # ── memory access — the C++ core holds ROM, flash and SRAM ───────────────

    def mem_read8 (self, addr): return self._core.read8 (addr)
    def mem_read16(self, addr): return self._core.read16(addr)
    def mem_read32(self, addr): return self._core.read32(addr)
    def mem_write8 (self, addr, val): self._core.write8 (addr, val)
    def mem_write16(self, addr, val): self._core.write16(addr, val)
    def mem_write32(self, addr, val): self._core.write32(addr, val)

    # ── fetch helpers (used by sim.py disassembly display) ────────────────────

    def is_32bit_thumb(self, hw):
        return self._core.is_32bit_thumb(hw)

    # ── step ──────────────────────────────────────────────────────────────────

    def step(self):
        if self._core.halted:
            return
        if self.trace:
            insn_addr = self._core.pc
            sym = self.sym_map.get(insn_addr, "")
            sym_str = f" <{sym}>" if sym else ""
            asm = self.asm_map.get(insn_addr, "???")
            # stderr, so stdout stays only what the program prints
            print(f"  {fmt(insn_addr)}{sym_str}: {asm}", file=sys.stderr, flush=True)
        try:
            self._core.step()
        except RuntimeError as e:
            raise SimulatorError(str(e), reason=stop_reason(e)) from e

    def check_halt(self):
        self._core.check_halt()
