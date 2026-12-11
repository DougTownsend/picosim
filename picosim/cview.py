"""The C view: a student's .c file, compiled by the real ARM compiler.

picosim never interprets C.  build_c() compiles the file with
arm-none-eabi-gcc (no C library: the OS's putchar, getchar, bench_start,
bench_stop and launch_core1 are plain functions, declared in
include/picosim.h) and links it with the same link.ld and OS as an assembly
program.  What runs is exactly the compiler's Thumb code.

CMap reads the program's DWARF debug information to link the two:

  * each C line -> the instructions the compiler made for it (in address
    order, and in how many separate places they are);
  * each instruction -> its C line;
  * notes where the mapping is not one-to-one: a line whose instructions are
    in several places, a line that has instructions at -O0 but none of its
    own at this level (merged into other lines or removed);
  * where each local variable lives: a stack slot or a register at -O0, and
    at -Og / -O2 the registers it moves between, or "optimised away".

The -O level is chosen per file (opt_level / set_opt_level) and defaults to
-Og: close to the source, yet the code a real build would use.
"""

import os
import re
import threading

OPT_LEVELS = ('O0', 'Og', 'O2')
DEFAULT_OPT = 'Og'
OPT_ABOUT = {
    'O0': "no optimisation: every variable lives in memory, every line has its own instructions",
    'Og': "optimised for debugging: variables in registers, lines still in order",
    'O2': "fully optimised: lines merge and move, some variables disappear",
}
MACHINE_FLAGS = ('-mcpu=cortex-m0plus', '-mthumb')
C_FLAGS = ('-ffreestanding', '-nostdlib', '-g')
# On a Pico the SDK links the program, so only the flags that change the code
# the compiler makes go with it (uf2.py): the same instructions as in picosim.
C_FLAGS_HARDWARE = ('-ffreestanding',)

_ASM = re.compile(r'\b(?:__asm__|__asm|asm)\b\s*(?:volatile|__volatile__|goto|inline)?\s*\(')

_chosen = {}                 # absolute path -> 'O0' / 'Og' / 'O2' (this process only)
_lock = threading.Lock()
_version = {}


def is_c(path):
    return isinstance(path, str) and path.lower().endswith('.c')


def include_dir():
    """The folder that holds picosim.h (on the compiler's include path)."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'include')


def normalise_opt(level):
    """'O2', '-O2' or 'o2' -> 'O2'; ValueError for any other level."""
    s = str(level or '').strip().lstrip('-')
    s = {o.lower(): o for o in OPT_LEVELS}.get(s.lower(), s)
    if s not in OPT_LEVELS:
        raise ValueError(f"unknown optimisation level {level!r}: use one of "
                         + ', '.join('-' + o for o in OPT_LEVELS))
    return s


def opt_level(path):
    with _lock:
        return _chosen.get(os.path.abspath(path), DEFAULT_OPT)


def set_opt_level(path, level):
    level = normalise_opt(level)
    with _lock:
        _chosen[os.path.abspath(path)] = level
    return level


def compile_flags(level):
    """Every flag the compiler gets that changes the code (for the record)."""
    return [*MACHINE_FLAGS, *C_FLAGS, '-' + normalise_opt(level)]


def compiler_version(gcc):
    """The compiler's first --version line, e.g. 'arm-none-eabi-gcc (GCC) 16.2.0'."""
    if gcc in _version:
        return _version[gcc]
    from .sim import _run_bounded
    try:
        r = _run_bounded([gcc, '--version'], 20)
        v = (r.stdout.splitlines() or [''])[0].strip()
    except Exception:
        v = ''
    _version[gcc] = v
    return v


def build_c(c_file, elf_file, ld_file, level, extra_files=(), extra_ld_flags=(), timeout=None):
    """Compile and link a .c file.  Returns (ok, message, compiler) where
    compiler = {'gcc', 'version', 'flags', 'opt', 'command'} says exactly
    how it was built (shown to the student: another gcc may give other
    code).  Like sim.assemble, the ELF is written to a temporary file that
    then replaces elf_file, so a failed build keeps the last good one."""
    import subprocess
    from .sim import toolchain, _run_bounded, BUILD_TIMEOUT
    timeout = timeout or BUILD_TIMEOUT
    gcc = toolchain()
    if gcc is None:
        return False, ("arm-none-eabi-gcc not found on PATH.\n"
                       "Install it (installation.md, step 5), then check with: "
                       "picosim --run examples/01_hello.s"), None
    level = normalise_opt(level)
    flags = compile_flags(level)
    tmp = f"{elf_file}.{os.getpid()}-{threading.get_ident()}.tmp"
    cmd = [gcc, *flags,
           f'-I{include_dir()}', f'-I{os.path.dirname(os.path.abspath(c_file))}',
           '-T', ld_file, '-o', tmp, c_file, *extra_files, *extra_ld_flags,
           '-lgcc']           # the compiler's own helpers (division, ...): compiled code too
    compiler = {'gcc': gcc, 'version': compiler_version(gcc), 'flags': flags, 'opt': level,
                'command': ' '.join(os.path.basename(a) if a == gcc else a
                                    for a in [gcc, *flags, os.path.basename(c_file)])}
    try:
        result = _run_bounded(cmd, timeout)
    except subprocess.TimeoutExpired:
        if os.path.exists(tmp):
            os.remove(tmp)
        return False, f"The compiler took longer than {timeout} seconds and was stopped.", compiler
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    combined = (result.stderr + result.stdout).strip().replace(tmp, elf_file)
    if result.returncode == 0:
        os.replace(tmp, elf_file)
    elif os.path.exists(tmp):
        os.remove(tmp)
    return result.returncode == 0, combined, compiler


# ── DWARF: lines ─────────────────────────────────────────────────────────────

def line_ranges(elf_path, c_name):
    """[(start, end, line)] for the code compiled from the file named
    `c_name` (its base name), from the DWARF line table: each row covers the
    addresses up to the next row of its sequence.  Empty ranges (several
    rows at one address) are dropped: the last row at an address is the
    one that counts."""
    from elftools.elf.elffile import ELFFile
    want = os.path.basename(c_name).encode()
    out = []
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        if not elf.has_dwarf_info():
            return out
        dwarf = elf.get_dwarf_info()
        for cu in dwarf.iter_CUs():
            lp = dwarf.line_program_for_CU(cu)
            if lp is None:
                continue
            files, ver = lp['file_entry'], lp['version']
            prev = None                       # (address, line or None if another file)
            for entry in lp.get_entries():
                st = entry.state
                if st is None:
                    continue
                if prev is not None and st.address > prev[0] and prev[1] is not None:
                    out.append((prev[0], st.address, prev[1]))
                if st.end_sequence:
                    prev = None
                    continue
                i = st.file if ver >= 5 else st.file - 1
                mine = 0 <= i < len(files) and os.path.basename(files[i].name) == want
                prev = (st.address, st.line if mine and st.line else None)
    out.sort()
    return out


def object_lines(c_file, level='O0', timeout=None):
    """The set of C lines that have instructions when `c_file` is compiled
    (not linked) at `level`; empty if it does not compile."""
    import tempfile
    from .sim import toolchain, _run_bounded, BUILD_TIMEOUT
    from .sim import source_lines
    gcc = toolchain()
    if gcc is None:
        return set()
    with tempfile.TemporaryDirectory() as d:
        obj = os.path.join(d, 'o.o')
        cmd = [gcc, *compile_flags(level), f'-I{include_dir()}',
               f'-I{os.path.dirname(os.path.abspath(c_file))}', '-c', c_file, '-o', obj]
        try:
            r = _run_bounded(cmd, timeout or BUILD_TIMEOUT)
        except Exception:
            return set()
        if r.returncode != 0 or not os.path.exists(obj):
            return set()
        try:
            return set(source_lines(obj, c_file).values())
        except Exception:
            return set()


# ── DWARF: local variables ───────────────────────────────────────────────────

REG_NAMES = ['r0', 'r1', 'r2', 'r3', 'r4', 'r5', 'r6', 'r7',
             'r8', 'r9', 'r10', 'r11', 'r12', 'sp', 'lr', 'pc']


def _expr_where(expr, structs, cfa):
    """What one DWARF location expression says: a dict with 'kind'
    ('register', 'stack', 'global', 'computed') and 'text'."""
    from elftools.dwarf.dwarf_expr import DWARFExprParser
    try:
        ops = DWARFExprParser(structs).parse_expr(expr)
    except Exception:
        return {'kind': 'computed', 'text': 'worked out by a DWARF expression'}
    if len(ops) == 1:
        op = ops[0]
        m = re.match(r'DW_OP_reg(\d+)$', op.op_name)
        if m and int(m.group(1)) < 16:
            r = REG_NAMES[int(m.group(1))]
            return {'kind': 'register', 'reg': r, 'text': f'in register {r.upper()}'}
        if op.op_name == 'DW_OP_fbreg' and cfa is not None:
            base, off = cfa[0], cfa[1] + op.args[0]
            slot = f"[{base}, #{off}]" if off else f"[{base}]"
            return {'kind': 'stack', 'base': base, 'offset': off,
                    'text': f'on the stack at {slot}'}
        if op.op_name == 'DW_OP_fbreg':
            off = op.args[0]
            where = (f'{-off} bytes below the frame start' if off < 0 else
                     f'{off} bytes above the frame start' if off > 0 else 'at the frame start')
            return {'kind': 'stack', 'base': None, 'offset': off, 'text': f'on the stack ({where})'}
        if op.op_name == 'DW_OP_addr':
            return {'kind': 'global', 'addr': op.args[0], 'text': f'in memory at 0x{op.args[0]:08X}'}
    names = [o.op_name for o in ops]
    if names and names[-1] == 'DW_OP_stack_value':
        if len(ops) == 2 and ops[0].op_name.startswith('DW_OP_lit'):
            v = int(ops[0].op_name[len('DW_OP_lit'):])
            return {'kind': 'constant', 'value': v, 'text': f'not stored: the compiler knows it is {v}'}
        if len(ops) == 2 and ops[0].op_name in ('DW_OP_const1u', 'DW_OP_const1s', 'DW_OP_const2u',
                                                 'DW_OP_const2s', 'DW_OP_const4u', 'DW_OP_const4s',
                                                 'DW_OP_constu', 'DW_OP_consts'):
            v = ops[0].args[0]
            return {'kind': 'constant', 'value': v, 'text': f'not stored: the compiler knows it is {v}'}
        m = re.match(r'DW_OP_breg(\d+)$', ops[0].op_name)
        if len(ops) == 2 and m and int(m.group(1)) < 16:
            r, off = REG_NAMES[int(m.group(1))], ops[0].args[0]
            how = f"{r.upper()} {'+' if off >= 0 else '-'} {abs(off)}" if off else r.upper()
            return {'kind': 'computed', 'reg': r, 'offset': off,
                    'text': f'not stored: it is worked out as {how}'}
        return {'kind': 'computed', 'text': 'not stored: worked out from other registers when needed'}
    if any(n == 'DW_OP_piece' for n in names):
        return {'kind': 'computed', 'text': 'split across several places'}
    return {'kind': 'computed', 'text': 'worked out by a DWARF expression'}


def _frame_cfa(dwarf, low, high):
    """(register name, offset) of the CFA once the function's frame is set
    up: the rule using the frame pointer R7 if there is one, else the last
    rule of the prologue.  None if the ELF has no call-frame information."""
    try:
        entries = dwarf.CFI_entries() if dwarf.has_CFI() else []
    except Exception:
        return None
    for e in entries:
        if 'initial_location' not in e.header:
            continue
        start = e.header['initial_location']
        if not start <= low < start + e.header['address_range']:
            continue
        try:
            rows = [r for r in e.get_decoded().table if 'cfa' in r]
        except Exception:
            return None
        rule = None
        for r in rows:
            if r['pc'] >= high:
                break
            rule = r['cfa']
            if rule.reg == 7:
                break
        if rule is None or rule.reg is None or rule.reg >= 16:
            return None
        return (REG_NAMES[rule.reg], rule.offset)
    return None


def local_variables(elf_path, c_name):
    """[{name, function, line, kind, text, ...}] for every local variable and
    parameter of the functions in the file named `c_name`.  kind:
      'stack'     a stack slot: base ('r7' / 'sp' / None) + offset
      'register'  one register all through the function: reg
      'ranges'    a location list: ranges [{from, to, kind, text, reg?}] (the
                  register or value it is in, by address; anywhere else it is
                  not available there)
      'constant'  never stored: value
      'optimised away'  no location at all
      'computed' / 'global'  anything else
    Best effort: what the compiler wrote into DWARF, read as it is."""
    from elftools.elf.elffile import ELFFile
    want = os.path.basename(c_name)
    out = []
    with open(elf_path, 'rb') as f:
        elf = ELFFile(f)
        if not elf.has_dwarf_info():
            return out
        dwarf = elf.get_dwarf_info()
        try:
            from elftools.dwarf.locationlists import LocationParser, LocationEntry
            loc_parser = LocationParser(dwarf.location_lists())
        except Exception:
            loc_parser, LocationEntry = None, None
        for cu in dwarf.iter_CUs():
            top = cu.get_top_DIE()
            if os.path.basename(top.get_full_path() or '') != want and \
                    os.path.basename(_attr(top, 'DW_AT_name', b'').decode('utf-8', 'replace')) != want:
                continue
            base = _attr(top, 'DW_AT_low_pc', 0)
            for fn in top.iter_children():
                if fn.tag != 'DW_TAG_subprogram' or 'DW_AT_low_pc' not in fn.attributes:
                    continue
                fname = _attr(fn, 'DW_AT_name', b'?').decode('utf-8', 'replace')
                low = _attr(fn, 'DW_AT_low_pc', 0)
                hi_attr = fn.attributes.get('DW_AT_high_pc')
                high = (low + hi_attr.value if hi_attr is not None and hi_attr.form != 'DW_FORM_addr'
                        else (hi_attr.value if hi_attr is not None else low))
                cfa = _frame_cfa(dwarf, low, high)
                fb = fn.attributes.get('DW_AT_frame_base')
                if fb is not None and fb.form == 'DW_FORM_exprloc':
                    fbw = _expr_where(fb.value, cu.structs, None)
                    if fbw['kind'] == 'register':        # frame base = a register, not the CFA
                        cfa = (fbw['reg'], 0)
                for die in _walk(fn):
                    if die.tag not in ('DW_TAG_variable', 'DW_TAG_formal_parameter'):
                        continue
                    name = _attr(die, 'DW_AT_name', None)
                    if name is None:
                        continue
                    v = {'name': name.decode('utf-8', 'replace'), 'function': fname,
                         'line': _attr(die, 'DW_AT_decl_line', 0),
                         'parameter': die.tag == 'DW_TAG_formal_parameter'}
                    loc = die.attributes.get('DW_AT_location')
                    if loc is None:
                        cv = die.attributes.get('DW_AT_const_value')
                        if cv is not None and isinstance(cv.value, int):
                            v.update(kind='constant', value=cv.value,
                                     text=f'not stored: the compiler knows it is {cv.value}')
                        else:
                            v.update(kind='optimised away',
                                     text='optimised away: the compiler keeps it nowhere')
                    elif loc.form == 'DW_FORM_exprloc':
                        v.update(_expr_where(loc.value, cu.structs, cfa))
                    elif loc_parser is not None:
                        v.update(_ranges(loc_parser, LocationEntry, loc, cu, die, base))
                    else:
                        v.update(kind='computed', text='in a register (it moves as the code runs)')
                    out.append(v)
    return out


def _ranges(loc_parser, LocationEntry, attr, cu, die, base):
    try:
        entries = loc_parser.parse_from_attribute(attr, cu['version'], die)
    except Exception:
        return {'kind': 'computed', 'text': 'in a register (it moves as the code runs)'}
    rs = []
    for e in entries:
        if not isinstance(e, LocationEntry):
            if hasattr(e, 'base_address'):
                base = e.base_address
            continue
        lo, hi = e.begin_offset, e.end_offset
        if not getattr(e, 'is_absolute', False):
            lo, hi = lo + base, hi + base
        w = _expr_where(e.loc_expr, cu.structs, None)
        rs.append({'from': lo, 'to': hi, **w})
    if not rs:
        return {'kind': 'optimised away', 'text': 'optimised away: the compiler keeps it nowhere'}
    regs = sorted({r['reg'].upper() for r in rs if r['kind'] == 'register'})
    others = [r for r in rs if r['kind'] != 'register']
    if regs and not others:
        text = ('in ' + (f"register {regs[0]}" if len(regs) == 1 else 'registers ' + ', '.join(regs))
                + ' while it is in use; elsewhere it is not kept')
    elif regs:
        text = ('in ' + (f"register {regs[0]}" if len(regs) == 1 else 'registers ' + ', '.join(regs))
                + ' in some places; in others it is not stored at all (the compiler works it out)')
    else:
        text = 'never stored in a place of its own: the compiler works it out where it is needed'
    return {'kind': 'ranges', 'ranges': rs, 'text': text}


def where_at(var, pc):
    """Where the variable `var` (from local_variables) is at address `pc`."""
    if var.get('kind') != 'ranges':
        return var
    for r in var['ranges']:
        if r['from'] <= pc < r['to']:
            return r
    return {'kind': 'optimised away', 'text': 'not available here (the compiler has no copy of it now)'}


def _walk(die):
    for ch in die.iter_children():
        yield ch
        if ch.tag in ('DW_TAG_lexical_block',):
            yield from _walk(ch)


def _attr(die, name, default):
    a = die.attributes.get(name)
    return a.value if a is not None else default


# ── the map between the two ──────────────────────────────────────────────────

class CMap:
    """The links between the student's C and the compiler's instructions in
    one build (see the module docstring).  Build with CMap.build(prog)."""

    def __init__(self, path, text, ranges, asm_map, compiler=None, lines_at_o0=None,
                 variables=()):
        self.path = path
        self.text = text                          # the C source, one string per line
        self.compiler = compiler or {}
        self.opt = self.compiler.get('opt', DEFAULT_OPT)
        self.addr_line = {}                       # instruction address -> C line
        self.ranges = ranges
        starts = [r[0] for r in ranges]
        import bisect
        for a in sorted(asm_map):
            if asm_map[a].startswith('.'):        # a literal pool or other data
                continue
            i = bisect.bisect_right(starts, a) - 1
            if i >= 0 and ranges[i][0] <= a < ranges[i][1]:
                self.addr_line[a] = ranges[i][2]
        self.lines = {}                           # C line -> [instruction addresses], in order
        for a in sorted(self.addr_line):
            self.lines.setdefault(self.addr_line[a], []).append(a)
        insns = sorted(self.addr_line)
        nxt = {a: b for a, b in zip(insns, insns[1:])}
        self.runs = {}                            # C line -> [[first, last]] places in memory
        for ln, addrs in self.lines.items():
            runs = []
            for a in addrs:
                if runs and nxt.get(runs[-1][1]) == a:
                    runs[-1][1] = a
                else:
                    runs.append([a, a])
            self.runs[ln] = runs
        self.variables = list(variables)
        # lines of inline assembly (asm(...)): their instructions were written
        # by hand, not chosen by the compiler, and the view labels them so
        self.inline_asm = {n for n, t in enumerate(text, 1)
                           if _ASM.search(t.split('//')[0])}
        self.notes = self._notes(lines_at_o0)

    @classmethod
    def build(cls, prog, c_path=None):
        c_path = c_path or getattr(prog, 'c_source', None) or prog.path
        with open(c_path, encoding='utf-8', errors='replace') as f:
            text = f.read().split('\n')
        if text and text[-1] == '':
            text.pop()
        comp = getattr(prog, 'compiler', None) or {}
        ranges = line_ranges(prog.elf, c_path)
        o0 = object_lines(c_path, 'O0') if comp.get('opt', DEFAULT_OPT) != 'O0' else None
        try:
            variables = local_variables(prog.elf, c_path)
        except Exception:
            variables = []
        return cls(prog.path, text, ranges, prog.asm_map, comp, o0, variables)

    def _notes(self, lines_at_o0):
        notes = []
        for ln in sorted(self.inline_asm):
            notes.append({'kind': 'inline_asm', 'line': ln,
                          'text': f"Line {ln} is inline assembly: its instructions were written by hand "
                                  f"in the C file, not chosen by the compiler."})
        for ln in sorted(self.runs):
            n = len(self.runs[ln])
            if n > 1:
                notes.append({'kind': 'split', 'line': ln, 'places': n,
                              'text': f"Line {ln}'s instructions are in {n} places: the compiler put "
                                      f"other lines' instructions between them."})
        if lines_at_o0 is not None:
            for ln in sorted(lines_at_o0 - set(self.lines)):
                if 0 < ln <= len(self.text):
                    notes.append({'kind': 'merged', 'line': ln,
                                  'text': f"Line {ln} has instructions at -O0 but none of its own at "
                                          f"-{self.opt}: the compiler merged it into other lines or "
                                          f"removed it."})
        return notes

    @property
    def fuzzy(self):
        """True when the line mapping is not one line -> one place: picosim
        says so instead of hiding it (the -O2 lesson)."""
        return self.opt != 'O0' and any(n['kind'] in ('split', 'merged') for n in self.notes)

    def line_at(self, addr):
        return self.addr_line.get(addr)

    def to_json(self, asm_map=None):
        """The C view's data for the GUI (see server.cmd_c_view)."""
        groups = []
        for ln in sorted(self.lines):
            groups.append({'line': ln, 'addrs': self.lines[ln],
                           'runs': self.runs[ln], 'inline_asm': ln in self.inline_asm,
                           'insns': [asm_map.get(a, '') for a in self.lines[ln]] if asm_map else None})
        return {'path': self.path, 'source': self.text, 'groups': groups,
                'addr_line': {str(a): ln for a, ln in self.addr_line.items()},
                'notes': self.notes, 'fuzzy': self.fuzzy, 'opt': self.opt,
                'opts': [{'level': o, 'flag': '-' + o, 'about': OPT_ABOUT[o]} for o in OPT_LEVELS],
                'compiler': {k: v for k, v in self.compiler.items() if k != 'gcc'},
                'variables': self.variables}

    def listing(self, asm_map):
        """The C with each line's instructions under it, as text (picosim
        --c-listing)."""
        out = []
        comp = self.compiler
        if comp:
            out.append(f"; {comp.get('version', 'arm-none-eabi-gcc')}: {' '.join(comp.get('flags', []))}")
        for n, src in enumerate(self.text, 1):
            out.append(f"{n:4} | {src}" + ("      <- inline assembly" if n in self.inline_asm else ''))
            for run in self.runs.get(n, []):
                for b in self.lines[n]:
                    if run[0] <= b <= run[1]:
                        out.append(f"     |     {b:08X}  {asm_map.get(b, '')}")
                if len(self.runs[n]) > 1 and run is not self.runs[n][-1]:
                    out.append("     |     ...")
        if self.notes:
            out.append('')
            out.extend('; ' + n['text'] for n in self.notes)
        if self.variables:
            out.append('')
            for v in self.variables:
                out.append(f"; {v['function']}: {v['name']} (line {v['line']}) {v['text']}")
        return '\n'.join(out)
