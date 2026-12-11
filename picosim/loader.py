"""
Program loading shared by the CLI and the GUI server.

load_program() assembles a .s file (or takes an .elf), merges it with the
simulator OS image and returns a ready-to-run CPU plus its symbol tables.
"""

import hashlib
import os
import struct
import sys
import weakref
from dataclasses import dataclass, field

from .cpu import CPU, SimulatorError
from .memmap import (Image, MAIN_PTR, OS_BASE, OS_END, STACK_TOP, VECTOR_TABLE, VECTORS, CORE1_BOOT,
                     PROGRAM_VECTORS, span, fmt)


class LoadError(Exception):
    pass


@dataclass
class Program:
    path: str
    cpu: CPU
    asm_map: dict
    sym_map: dict
    label_map: dict = field(default_factory=dict)
    main_addr: int = 0
    # address -> (line number, source line) for the student's file and the OS
    source: dict = field(default_factory=dict)
    image: Image = None        # memory as loaded, for clone()
    os_entry: int = 0
    # the program's sections: name ('text', 'data', 'bss') -> (start, end)
    sections: dict = field(default_factory=dict)
    # every name the OS and the program define -> its address, code and data
    # (label_map has only the names of instructions; several names may share
    # an address, which sym_map cannot show)
    names: dict = field(default_factory=dict)
    elf: str = ''              # the linked program file (in build_dir() for a .s)
    # things the student should know about how the program was loaded (an
    # isr_ handler that is not .global, ...): shown once at load
    notes: list = field(default_factory=list)
    # a .c program: how the compiler built it ({'version', 'flags', 'opt',
    # 'command'}, cview.build_c), else None
    compiler: dict = None

    def clone(self):
        """A fresh copy of this program, exactly as it was just after loading
        (no assembling: Step back rebuilds the machine from this)."""
        cpu = _build_cpu(self.image, self.os_entry, self.asm_map, self.sym_map)
        return Program(self.path, cpu, self.asm_map, self.sym_map, self.label_map,
                       self.main_addr, self.source, self.image, self.os_entry, self.sections,
                       self.names, self.elf, list(self.notes), self.compiler)

    def run_to_main(self, limit=64):
        """Run the built-in OS's start-up (_start up to the call of main), so
        the program shows main as its first instruction.  The instructions
        really run: steps, cycles and the profile count them."""
        c = self.cpu._core
        for _ in range(limit):
            if c.halted or c.pc == self.main_addr:
                break
            c.step()
            c.check_halt()


def _script_dir():
    return os.path.dirname(os.path.abspath(__file__))


def build_dir(*sub):
    """picosim's private folder for files it builds (ELF files of the
    programs it runs and of its OS), in the user's cache folder: never next to
    the student's file or inside the package, so read-only lesson folders and
    installs work.  PICOSIM_BUILD_DIR moves it.  Only this user can read it."""
    base = os.environ.get('PICOSIM_BUILD_DIR')
    if not base:
        try:
            from platformdirs import user_cache_dir
            base = os.path.join(user_cache_dir("picosim"), "build")
        except ImportError:
            base = os.path.expanduser("~/.cache/picosim/build")
    d = os.path.join(base, *sub)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _digest(*paths, extra=b''):
    h = hashlib.sha256(extra)
    for p in paths:
        h.update(p.encode() + b'\0')
        if os.path.exists(p):
            with open(p, 'rb') as f:
                h.update(f.read())
    return h.hexdigest()[:16]


def program_elf_path(s_path):
    """Where the ELF built from the student's `s_path` goes: one folder per
    source file (by its full path) in build_dir(), named after the file."""
    full = os.path.abspath(s_path)
    key = hashlib.sha256(full.encode()).hexdigest()[:16]
    stem = os.path.splitext(os.path.basename(full))[0]
    return os.path.join(build_dir('programs', key), stem + '.elf')


def build_os_elf(verbose=False):
    """Compile os.s → os.elf if not built yet.  Returns path to os.elf, in
    build_dir(), named by the contents of os.s and os.ld."""
    from .sim import assemble
    sd     = _script_dir()
    os_s   = os.path.join(sd, 'os.s')
    os_ld  = os.path.join(sd, 'os.ld')
    if not os.path.exists(os_s):
        raise LoadError(f"OS source '{os_s}' not found.")
    os_elf = os.path.join(build_dir('os'), f'os-{_digest(os_s, os_ld)}.elf')
    if not os.path.exists(os_elf) or not _has_lines(os_elf):
        if verbose:
            print("Compiling OS...", file=sys.stderr, flush=True)
        ok, msg = assemble(os_s, os_elf, os_ld)
        if not ok:
            raise LoadError(f"OS build failed:\n{msg}")
    return os_elf


def build_core1_rom_elf(verbose=False):
    """Compile core1_rom.s (core 1's wait loop, in ROM at CORE1_BOOT) if not
    built yet; like build_os_elf."""
    from .sim import assemble
    sd = _script_dir()
    src, ld = os.path.join(sd, 'core1_rom.s'), os.path.join(sd, 'core1_rom.ld')
    elf = os.path.join(build_dir('os'), f'core1_rom-{_digest(src, ld)}.elf')
    if not os.path.exists(elf):
        if verbose:
            print("Compiling core 1's ROM loop...", file=sys.stderr, flush=True)
        ok, msg = assemble(src, elf, ld)
        if not ok:
            raise LoadError(f"core 1 ROM build failed:\n{msg}")
    return elf


def _has_lines(elf_path):
    from .sim import source_lines
    try:
        return bool(_cached(source_lines, elf_path, 'os.s'))
    except Exception:
        return False


# The OS and core 1 ROM ELFs do not change while a process runs (their paths
# carry a digest of their sources), yet every load parsed them again: about a
# third of a load (review panel E8).  Results are kept per (function, file,
# size, mtime, args); callers get a shallow copy, so a change they make to a
# returned dict or Image does not reach the next load.
_ELF_CACHE = {}


def _cached(fn, path, *args):
    st = os.stat(path)
    key = (fn.__name__, os.path.abspath(path), st.st_size, st.st_mtime_ns, args)
    if key not in _ELF_CACHE:
        _ELF_CACHE[key] = fn(path, *args)
    return _copy(_ELF_CACHE[key])


def _copy(v):
    if isinstance(v, tuple):
        return tuple(_copy(x) for x in v)
    if isinstance(v, dict):
        return dict(v)
    if isinstance(v, Image):
        return v.copy()
    return v


def _source_map(elf_path, s_path):
    """address -> (line number, the line's text) for the code from `s_path`."""
    from .sim import source_lines
    try:
        with open(s_path, encoding='utf-8', errors='replace') as f:
            text = f.read().split('\n')
        lines = source_lines(elf_path, s_path)
    except Exception:          # no line info: the listing just has no Source column
        return {}
    return {a: (n, text[n - 1].strip()) for a, n in lines.items() if 0 < n <= len(text)}


def _c_source_map(elf_path, c_path, asm_map):
    """address -> (C line number, the line's text) for every instruction
    compiled from `c_path` (a C line's instructions are a range of
    addresses, not one row each as in assembly)."""
    from .cview import CMap, line_ranges
    try:
        with open(c_path, encoding='utf-8', errors='replace') as f:
            text = f.read().split('\n')
        cm = CMap(c_path, text, line_ranges(elf_path, c_path), asm_map)
    except Exception:
        return {}
    return {a: (n, text[n - 1].strip()) for a, n in cm.addr_line.items() if 0 < n <= len(text)}


def _sections(elf_path):
    """{'text': (start, end), 'data': …, 'bss': …} of the program's own
    sections (in flash after the OS, and SRAM), for the Memory tab's map."""
    from elftools.elf.elffile import ELFFile
    out = {}
    try:
        with open(elf_path, 'rb') as f:
            for sec in ELFFile(f).iter_sections():
                name = sec.name.lstrip('.')
                a, n = sec['sh_addr'], sec['sh_size']
                if name in ('text', 'data', 'bss') and n and a >= OS_END and span(a, n):
                    out[name] = (a, a + n)
    except (OSError, ValueError):
        pass
    return out


def _drop_entry_warning(msg):
    """The linker's output without its \"cannot find entry symbol main\"
    warning (review A12).  link.ld's ENTRY(main) makes the linker say it
    first whenever main: is missing or not .global, even when the real
    mistake is another one; a link that fails says only that mistake.  (A
    program that links without main: gets load_program's own plain
    message.)"""
    lines = msg.splitlines()
    keep = [ln for ln in lines if 'cannot find entry symbol' not in ln]
    return '\n'.join(keep) if keep else msg


def load_program(path, trace=False, verbose=False, include_dir=None, opt=None):
    """Assemble or compile (if needed), load and link `path` with the OS;
    return a Program.  `include_dir`: where the student's own file is, when
    `path` is a copy of it elsewhere (program settings filled in), so its
    `.include` lines still find the files next to it.  A .c file is
    compiled at -O`opt` (default: the level chosen for the file,
    cview.opt_level, -Og at first)."""
    from elftools.common.exceptions import ELFError
    from .sim import assemble, load_elf, elf_symbol, elf_names, elf_isr_symbols

    os_elf_path = build_os_elf(verbose)

    from . import cview
    input_file = path
    s_source = path if path.endswith('.s') or cview.is_c(path) else None
    compiler = None
    if cview.is_c(input_file):
        if not os.path.exists(input_file):
            raise LoadError(f"File not found: {input_file}")
        level = cview.normalise_opt(opt) if opt else cview.opt_level(input_file)
        stem = os.path.splitext(program_elf_path(input_file))[0]
        elf_out = f'{stem}-{level}.elf'
        if verbose:
            print(f"Compiling '{input_file}' (-{level})...", file=sys.stderr, flush=True)
        ok, msg, compiler = cview.build_c(
            input_file, elf_out, os.path.join(_script_dir(), 'link.ld'), level,
            extra_files=[os.path.join(_script_dir(), 'peripherals.s')],
            extra_ld_flags=[f'-Wl,--just-symbols={os_elf_path}'])
        if not ok:
            raise LoadError(f"Compiler/linker error:\n{_drop_entry_warning(msg)}")
        input_file = elf_out
    elif input_file.endswith('.s'):
        if not os.path.exists(input_file):
            raise LoadError(f"File not found: {input_file}")
        elf_out     = program_elf_path(input_file)
        ld_file     = os.path.join(_script_dir(), 'link.ld')
        peripherals = os.path.join(_script_dir(), 'peripherals.s')
        # --just-symbols lets the linker resolve putchar/getchar from the OS
        just_syms = f'-Wl,--just-symbols={os_elf_path}'
        if verbose:
            print(f"Assembling '{input_file}'...", file=sys.stderr, flush=True)
        ok, msg = assemble(input_file, elf_out, ld_file,
                           extra_s_files=[peripherals], extra_ld_flags=[just_syms],
                           include_dirs=[include_dir] if include_dir else ())
        if not ok:
            raise LoadError(f"Assembler/linker error:\n{_drop_entry_warning(msg)}")
        input_file = elf_out

    try:
        os_memory, os_entry, os_asm, os_syms = _cached(load_elf, os_elf_path)
    except (SimulatorError, FileNotFoundError) as e:
        raise LoadError(f"loading OS ELF: {e}")
    try:
        user_memory, user_entry, user_asm, user_syms = load_elf(input_file)
        # The program starts at main: (asm_main: also works, as in the Pico
        # build).  Without either the linker would quietly start at the first
        # instruction, and the Pico build would fail, so say so here.
        start = elf_symbol(input_file, ('main', 'asm_main'))
    except (SimulatorError, OSError) as e:
        raise LoadError(f"loading '{input_file}': {e}")
    except ELFError as e:
        raise LoadError(f"'{input_file}' is not an ELF program file ({e})")
    if start is None:
        raise LoadError("The program has no main: label. Put main: (or asm_main:) on the line "
                        "before its first instruction; that is where the program starts.")
    user_entry = start

    # Merge memories: the OS owns flash up to OS_END; the program owns the
    # rest of flash and SRAM
    os_size = OS_END - OS_BASE
    memory = Image()
    memory.flash[:] = (os_memory.flash[:os_size].ljust(os_size, b'\xff') +
                       user_memory.flash[os_size:])
    memory.sram[:] = user_memory.sram

    # Write user main()'s Thumb address into the OS pointer slot
    memory[MAIN_PTR:MAIN_PTR + 4] = struct.pack('<I', user_entry | 1)

    # The vector table, in ROM where VTOR points after reset
    os_names = _cached(elf_names, os_elf_path)
    notes = build_vector_table(memory, os_entry, os_names.get('isr_unhandled', os_entry) | 1,
                               elf_isr_symbols(input_file))

    # Core 1's wait loop, in ROM after the vector table (Stage 5 T2)
    try:
        c1_memory, _, c1_asm, c1_syms = _cached(load_elf, build_core1_rom_elf(verbose))
    except (SimulatorError, FileNotFoundError) as e:
        raise LoadError(f"loading core 1's ROM loop: {e}")
    c1_bytes = bytes(c1_memory.rom[CORE1_BOOT:CORE1_BOOT + 0x100])
    memory.write(CORE1_BOOT, c1_bytes)

    # core 1's ROM lines stay out of the program's listing (decision E2: core 1
    # is not shown until a program uses it); kept for the core 1 view (T6)
    asm_map = {**os_asm,  **user_asm}
    sym_map = {**os_syms, **user_syms}

    if verbose:
        print(f"Loaded '{path}'  main={fmt(user_entry)}  "
              f"{len(asm_map)} instructions disassembled", file=sys.stderr)

    image = memory
    cpu = _build_cpu(memory, os_entry, asm_map, sym_map, trace)
    cpu.core1_rom_asm, cpu.core1_rom_syms = c1_asm, c1_syms     # for the core 1 view (T6)

    names = {**os_names, **elf_names(input_file)}

    # label_map: name → addr, restricted to addresses that have disassembly.
    # Every name counts, not only the one sym_map keeps per address: main:
    # and loop: on the same line are both code labels (review panel S10).
    label_map = {name: addr for addr, name in sym_map.items() if addr in asm_map}
    label_map.update({name: addr for name, addr in names.items() if addr in asm_map})

    source = _cached(_source_map, os_elf_path, os.path.join(_script_dir(), 'os.s'))
    if s_source and compiler is not None:
        source.update(_c_source_map(input_file, s_source, user_asm))
    elif s_source:
        source.update(_source_map(input_file, s_source))

    return Program(path, cpu, asm_map, sym_map, label_map, user_entry, source, image, os_entry,
                   _sections(input_file), names, input_file, notes, compiler)


def isr_names():
    """[the Pico SDK's handler name for exception n] for n = 0..47 (None
    for 0, 1 and the reserved numbers)."""
    from ._picosim_core import CPUCore
    out = [None] * VECTORS
    for n in (2, 3, 11, 14, 15, *range(16, VECTORS)):
        out[n] = CPUCore.isr_name(n)
    return out


def build_vector_table(memory, os_entry, unhandled, isrs):
    """Write the vector table into `memory` (an Image) at VECTOR_TABLE:
    the initial SP, the reset entry (the OS's _start), then for every
    exception the program's isr_ handler (the Pico SDK's names: isr_systick,
    isr_irq13, ...), or the OS's isr_unhandled.  As with the SDK, only a
    .global label replaces the default.  Returns notes for the student."""
    table = [STACK_TOP, os_entry | 1] + [unhandled] * (VECTORS - 2)
    memory.unhandled_vector = unhandled
    notes = []
    names = isr_names()
    known = {nm: n for n, nm in enumerate(names) if nm}
    for name, (value, is_global) in sorted(isrs.items()):
        n = known.get(name)
        if n is None:
            continue
        if not is_global:
            notes.append(f"{name} is not .global, so the Pico SDK would not use it as the handler "
                         f"(nor does picosim): put .global {name} before it.")
            continue
        table[n] = value
    memory.write(VECTOR_TABLE, struct.pack(f'<{VECTORS}I', *table))       # the boot ROM's (reset)
    memory.write(PROGRAM_VECTORS, struct.pack(f'<{VECTORS}I', *table))    # the program's: VTOR at main
    return notes


def _build_cpu(memory, os_entry, asm_map, sym_map, trace=False):
    """A CPU on `memory` (an Image, which is not changed) with the simulated
    RP2040 peripherals attached."""
    from .memory import Memory
    from .gpio import GPIO
    from .timer import Timer, RESETS_TIMER
    from .uart import Uart, RESETS_UART0, FUNC_UART
    cpu = CPU(Memory(memory), os_entry, asm_map, sym_map, trace=trace)
    for c in cpu.cores:
        c.svc_host_lo, c.svc_host_hi = OS_BASE, OS_END - 1          # putchar, getchar: host calls
        c.unhandled_vector = getattr(memory, 'unhandled_vector', 0)
    gpio = GPIO()
    core = cpu._core
    # CPUID, the inter-core FIFOs and spinlocks (Stage 5 T2): before GPIO, so
    # it answers SIO offset 0 (CPUID); each access asks which core is running
    from .sio import SIO
    bref = weakref.ref(cpu.bus)
    cpu.sio = SIO(core_id=lambda: (bref().active_core if bref() is not None else 0))
    cpu.add_peripheral(cpu.sio)
    cpu_ref = weakref.ref(cpu)
    cpu.sio.on_write = lambda: (cpu_ref() and cpu_ref().core1_wake())
    cpu.add_peripheral(cpu.busctrl)       # BUS_PRIORITY (Stage 5 T5: who wins a bus clash)
    ref = weakref.ref(core)                # weak: the core must not keep itself alive (A1)

    cores_ref = [weakref.ref(c) for c in cpu.cores]

    def clock():                           # pulls and the synchroniser run on RP2040 time:
        b = bref()                         # the time of the core accessing them (Stage 5)
        c = cores_ref[b.active_core]() if b is not None and len(cores_ref) > 1 else ref()
        return c.m0_cycles if c is not None else 0
    gpio.clock = clock
    cpu.add_peripheral(gpio)
    cpu.gpio = gpio
    cref = weakref.ref(cpu)                # weak as well: the CPU holds the GPIO and UART (A1)

    def on_change(*args):                  # a pin changed: interrupt lines, waking a core
        c = cref()
        if c is not None:
            c.outside_change(*args)

    def uart_out(text):                    # UART0's output, in the terminal
        c = cref()
        if c is not None:
            c.uart_out(text)
    gpio.on_change = on_change
    clock = gpio.clock
    # The SDK's start-up takes TIMER and UART0 out of reset before main()
    # too (UART0 stays off: stdio goes to USB).  Not in GPIO() itself: the
    # stand-in chip uses it with the chip's own reset values.
    gpio._resets &= ~(RESETS_TIMER | RESETS_UART0)
    gpio._resets_done |= RESETS_TIMER | RESETS_UART0
    cpu.timer = Timer(clock, in_reset=lambda: bool(gpio._resets & RESETS_TIMER))
    cpu.add_peripheral(cpu.timer)
    cpu.uart = Uart(clock, in_reset=lambda: bool(gpio._resets & RESETS_UART0),
                    tx_pin_ok=lambda: gpio.funcsel(0) == FUNC_UART, out=uart_out)
    cpu.add_peripheral(cpu.uart)
    cpu.core1_prelude()                    # core 1 from reset to its sleep in the boot ROM loop
    return cpu
