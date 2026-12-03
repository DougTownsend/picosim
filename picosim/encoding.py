"""
The encoding view (textbook Chapter 6): an instruction's 16 or 32 bits split
into named fields, with each field's value and the datapath block that uses
it.

    split(0x1C50)  ->  ADDS Rd, Rn, #imm3
        IR = 0001110 | 001  | 010 | 000
             opcode  | imm3 | Rn  | Rd

The field layout comes from one table: picosim/discover/v6m.py, the ARMv6-M
encoding table written from the ARM Architecture Reference Manual (DDI 0419,
chapter A5) and checked against a real RP2040 by Level 5 discovery.  This
module only names its fields as the textbook does, splits out the ALU `op`
field of the `010000 op Rm Rdn` family (as Chapter 6 does) and keeps a few
fixed bits as named fields where the textbook shows them that way (see
_OVERRIDE).  The 32-bit layouts (BL, MSR, MRS, the barriers and UDF.W) are
in _LAYOUT32; tests/test_encoding.py checks that their field values are
exactly what v6m.decode32 extracts.

Which block uses each field (_use) is checked by the same test against the
control signals the C++ core really asserts for every instruction of every
example: a field said to go to DR has DR=<that register> in its cycles, an
immediate said to go through SR2MUX has SR2MUX=IMM and the value
ImmExtract (components.py) makes from it, and so on.

split() returns a plain dict for the GUI (no logic is done there):

    {'format': 'ADDS Rd, Rn, #imm3', 'size': 16, 'undefined': False,
     'halves': [{'reg': 'IR', 'hex': '0x1C50', 'fields': [field, ...]}, ...],
     'note': 'offset = ...', 'address = ...' or ''}
    field = {'name': 'imm3', 'hi': 8, 'lo': 6, 'bits': '001', 'value': 1,
             'kind': 'imm', 'means': '1', 'use': 'IMM / OFFSET, then ...'}

`kind` (opcode, fixed, op, dest, src, srcdest, imm, cond, list, other) picks
the field's colour in the GUI; the names and separators are shown as well,
so colour is never the only way to tell the fields apart.  Fields run from
the most significant bit down and exactly tile each halfword.
"""

from functools import lru_cache

from .discover import v6m

REGS = ['R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7', 'R8', 'R9', 'R10',
        'R11', 'R12', 'SP', 'LR', 'PC']

# the condition tests (B<cond>), as the walkthrough words them
_COND_TEST = ['Z = 1', 'Z = 0', 'C = 1', 'C = 0', 'N = 1', 'N = 0', 'V = 1', 'V = 0',
              'C = 1 and Z = 0', 'C = 0 or Z = 1', 'N = V', 'N ≠ V', 'Z = 0 and N = V',
              'Z = 1 or N ≠ V']

# v6m field key -> the name the textbook (and the ARM ARM) uses
_NAME = {'rd': 'Rd', 'rn': 'Rn', 'rm': 'Rm', 'rt': 'Rt', 'rdn': 'Rdn', 'rdm': 'Rdm',
         'list': 'register_list', 'm': 'M', 'p': 'P', 'opa': 'opA', 's': 'S',
         'j1': 'J1', 'j2': 'J2', 'sysm': 'SYSm'}
# the top bit of a split high-register number (ARM ARM: DN:Rdn, D:Rd, N:Rn, DM:Rdm)
_TOP = {'rdn': 'DN', 'rd': 'D', 'rn': 'N', 'rdm': 'DM'}

# picosim's OS services (os.s, cpu.py)
_SVC = {0: 'write', 1: 'exit', 2: 'putchar', 3: 'getchar'}

_SHI = {'rd': (0, 3), 'rm': (3, 3), 'imm5': (6, 5)}
_HI_D = ((7, 1), (0, 3))

# Layouts that differ from v6m's rule, to show the encoding as the textbook
# does.  v6m splits some encodings more finely to classify them for the
# hardware runs; the bits are the same.
_OVERRIDE = {
    # "The encoding with 00000 in the opcode and imm5 = 0 is also the compact
    # MOVS Rd, Rm form" (Ch. 6): show imm5 = 00000
    'MOVS Rd,Rm (LSLS #0)': _SHI,
    # MOV T1 with D:Rd = PC or SP: still the D and Rd fields
    'MOV PC,Rm': {'rd': _HI_D, 'rm': (3, 4)},
    'MOV SP,Rm': {'rd': _HI_D, 'rm': (3, 4)},
    # BX / BLX: "the zeros at the right are fixed bits" (Ch. 6)
    'BX Rm': {'rm': (3, 4)},
    'BLX Rm': {'rm': (3, 4)},
    # CPS: 10110110011 im (0)(0)(1)(0); only im is a field
    'CPSIE i': {'im': (4, 1)},
    'CPSID i': {'im': (4, 1)},
    'CPS (should-be bits wrong)': {'im': (4, 1)},
}

# 32-bit layouts by v6m.decode32 name: (first halfword fields, second halfword
# fields), each {key: (lo, width)} within its halfword (ARM ARM A5.3, A6.7).
_LAYOUT32 = {
    'BL label': ({'s': (10, 1), 'imm10': (0, 10)},
                 {'j1': (13, 1), 'j2': (11, 1), 'imm11': (0, 11)}),
    'MSR spec_reg,Rn': ({'rn': (0, 4)}, {'sysm': (0, 8)}),
    'MRS Rd,spec_reg': ({}, {'rd': (8, 4), 'sysm': (0, 8)}),
    'DSB SY': ({}, {'option': (0, 4)}),
    'DMB SY': ({}, {'option': (0, 4)}),
    'ISB SY': ({}, {'option': (0, 4)}),
    'UDF.W #imm16': ({'imm4': (0, 4)}, {'imm12': (0, 12)}),
}

_SPEC16 = {}
for _m, _v, _name, _cls, _fields in v6m.ENCODINGS:
    _SPEC16[_name] = _fields


def _layout32_name(name):
    if name.startswith(('DSB', 'DMB', 'ISB')):
        return name.split()[0] + ' SY'
    return name


def _bits(v, w):
    return format(v & ((1 << w) - 1), f'0{w}b')


def _signed(v, bits):
    return v - (1 << bits) if v >> (bits - 1) & 1 else v


def _fmt(name):
    """'ADDS Rd,Rn,#imm3' -> 'ADDS Rd, Rn, #imm3' (the textbook's spacing)."""
    return name.replace(',', ', ')


def _mn(name):
    return name.split()[0]


# ── which block uses a field ────────────────────────────────────────────────

USE = {
    'DR': "DR: the register file writes this register",
    'SR1': "SR1: the register file's first read port",
    'SR2': "SR2: the register file's second read port",
    'SR1+DR': "SR1 (read) and DR (written): the register file",
    'store': "SR1: the value stored (through the ALU into MDR)",
    'base': "SR1, then ADDR1MUX: the base of the address",
    'index': "SR2, then ADDR2MUX: added to the base address",
    'sr2mux': "IMM / OFFSET, then SR2MUX's IMM input (the ALU's B)",
    'addr2mux': "IMM / OFFSET, then ADDR2MUX: the address adder's offset",
    'branch': "IMM / OFFSET (sign-extended, × 2), then ADDR2MUX: the branch offset",
    'cond': "COND EVAL: tests it against the N Z C V flags",
    'op': "FSM: picks the ALU operation (ALUK)",
    'opcode': "FSM: tells it which instruction this is",
    'fixed': "FSM: checked as part of the instruction's pattern",
    'list': "FSM: one transfer per 1 bit; ADDR2MUX adds ±4n to the address",
    'M': "FSM: also store LR",
    'P': "FSM: also load PC (a return)",
    'svc': "Not the datapath: picosim's OS reads it to choose the service",
    'unused': "Not used by the processor (a debugger can read it)",
    'sysreg': "A system register, outside the teaching datapath",
    'hint': "FSM: which hint (picosim just goes on)",
    'cps': "PRIMASK: 1 turns interrupts off (none are simulated)",
    'barrier': "FSM: 1111 is SY, the whole system (picosim has nothing to wait for)",
    'undefined': "FSM: no ARMv6-M instruction has this pattern, so the processor faults",
}

_SHIFT_IMM = ('LSLS Rd,Rm,#imm5', 'LSRS Rd,Rm,#imm5', 'ASRS Rd,Rm,#imm5', 'MOVS Rd,Rm (LSLS #0)')
_SR2MUX_IMM8 = ('MOVS Rd,#imm8', 'CMP Rn,#imm8', 'ADDS Rdn,#imm8', 'SUBS Rdn,#imm8', 'ADD Rd,SP,#imm8*4')


def _use(name, key):
    """(USE key, the blocks the test checks) for field `key` of encoding `name`."""
    mn = _mn(name)
    load = mn.startswith(('LDR', 'LDM', 'POP'))
    mem = load or mn.startswith(('STR', 'STM', 'PUSH'))
    if key == 'rt':
        return ('DR', ['DR']) if load else ('store', ['SR1'])
    if key == 'rd':
        return 'DR', ['DR']
    if key in ('rdn', 'rdm'):
        return 'SR1+DR', ['SR1', 'DR']
    if key == 'rn':
        if mn in ('RSBS', 'MULS'):
            return 'SR2', ['SR2']
        if mem:
            return 'base', ['SR1']
        return 'SR1', ['SR1']
    if key == 'rm':
        if name in _SHIFT_IMM or mn in ('BX', 'BLX'):
            return 'SR1', ['SR1']
        if mem:
            return 'index', ['SR2']
        return 'SR2', ['SR2']
    if key in ('imm3', 'imm7') or (key == 'imm5' and name in _SHIFT_IMM) or \
            (key == 'imm8' and name in _SR2MUX_IMM8):
        return 'sr2mux', ['SR2MUX']
    if key == 'imm5' or (key == 'imm8' and (mem or mn == 'ADR')):
        return 'addr2mux', ['ADDR2MUX']
    if key in ('imm11', 's', 'j1', 'j2', 'imm10') or (key == 'imm8' and mn == 'B<cond>'):
        return 'branch', ['ADDR2MUX']
    if key == 'cond':
        return 'cond', ['COND EVAL']
    if key == 'op':
        return 'op', ['ALUK']
    if key == 'list':
        return 'list', []
    if key in ('m', 'p'):
        return key.upper(), []
    if key == 'imm8' and mn == 'SVC':
        return 'svc', []
    if key == 'sysm':
        return 'sysreg', []
    if key == 'opa':
        return 'hint', []
    if key == 'im':
        return 'cps', []
    if key == 'option':
        return 'barrier', []
    return 'unused', []


_KIND = {'DR': 'dest', 'SR1': 'src', 'SR2': 'src2', 'SR1+DR': 'srcdest', 'store': 'src2',
         'base': 'src', 'index': 'src2', 'sr2mux': 'imm', 'addr2mux': 'imm', 'branch': 'imm',
         'cond': 'cond', 'op': 'op', 'list': 'list', 'M': 'list', 'P': 'list'}


# ── what a field's value means ──────────────────────────────────────────────

def _scale(name, key):
    """The multiplier an immediate is scaled by (1 when it is not)."""
    if key == 'imm7' or (key == 'imm8' and '*4' in name):
        return 4
    if key == 'imm5' and name.startswith(('LDR ', 'STR ')):
        return 4
    if key == 'imm5' and name.startswith(('LDRH', 'STRH')):
        return 2
    return 1


def _means(name, key, v, width, joined=None):
    mn = _mn(name)
    if key in ('rd', 'rn', 'rm', 'rt', 'rdn', 'rdm'):
        return REGS[joined if joined is not None else v]
    if key == 'cond':
        return f"{v6m.COND[v]}: taken when {_COND_TEST[v]}" if v < 14 else "not a condition"
    if key == 'list':
        regs = [REGS[i] for i in range(8) if v >> i & 1]
        return '{' + ', '.join(regs) + '}' if regs else '{} (empty)'
    if key == 'm':
        return "1: LR too" if v else "0: not LR"
    if key == 'p':
        return "1: PC too" if v else "0: not PC"
    if key == 'op':
        return mn
    if key == 'imm8' and mn == 'B<cond>':
        return f"{_signed(v, 8)} halfwords"
    if key == 'imm11' and mn == 'B':
        return f"{_signed(v, 11)} halfwords"
    if key == 'imm5' and name in _SHIFT_IMM[1:3] and v == 0:
        return "0, which means a shift by 32"
    k = _scale(name, key)
    if k > 1:
        return f"{v} × {k} = {v * k}"
    if key == 'sysm':
        return next((n for n, s in v6m.SYSM.items() if s == v), str(v))
    if key == 'imm8' and mn == 'SVC':
        return f"{v}: " + _SVC.get(v, "not a picosim service")
    return str(v)


# ── the split ───────────────────────────────────────────────────────────────

def _pieces(spec):
    """{key: (lo, width) or pieces} -> [(key, piece name, lo, width, top?)]."""
    out = []
    for key, s in spec.items():
        if isinstance(s[0], tuple):
            (tlo, tw), (lo, w) = s
            out.append((key, _TOP[key], tlo, tw, True))
            out.append((key, _NAME.get(key, key), lo, w, False))
        else:
            out.append((key, _NAME.get(key, key), s[0], s[1], False))
    return out


def _half(word, spec, name, reg, first, extra=None):
    """One halfword's fields, most significant first: the named fields of
    `spec`, and the fixed bits between them (the top run in the first
    halfword is the opcode)."""
    named = {}
    for key, fname, lo, w, top in _pieces(spec):
        named[lo + w - 1] = (key, fname, lo, w, top)
    for key, (lo, w) in (extra or {}).items():
        named[lo + w - 1] = (key, _NAME.get(key, key), lo, w, False)
    fields = []
    bit = 15
    while bit >= 0:
        if bit in named:
            key, fname, lo, w, top = named[bit]
            v = (word >> lo) & ((1 << w) - 1)
            joined = None
            if isinstance(spec.get(key, (0,))[0], tuple):
                joined = v6m._field(word, spec[key])
            use, _ = _use(name, key)
            if top:
                means = f"top bit of {fname}:{_NAME.get(key, key)} = {REGS[joined]}"
            elif joined is not None:
                means = f"{_TOP[key]}:{fname} = {_bits(joined, 4)} = {REGS[joined]}"
            else:
                means = _means(name, key, v, w)
            fields.append({'name': fname, 'hi': lo + w - 1, 'lo': lo, 'bits': _bits(v, w), 'value': v,
                           'kind': _KIND.get(use, 'other'), 'means': means, 'use': USE[use]})
            bit = lo - 1
            continue
        hi = bit
        while bit >= 0 and bit not in named:
            bit -= 1
        lo = bit + 1
        w = hi - lo + 1
        v = (word >> lo) & ((1 << w) - 1)
        opcode = first and hi == 15
        if name == 'undefined':
            means, use = 'not an ARMv6-M instruction', 'undefined'
        else:
            means, use = (_fmt(name), 'opcode') if opcode else ('fixed bits', 'fixed')
        fields.append({'name': 'opcode' if opcode else 'fixed', 'hi': hi, 'lo': lo, 'bits': _bits(v, w),
                       'value': v, 'kind': 'opcode' if opcode else 'fixed', 'means': means, 'use': USE[use]})
    return {'reg': reg, 'hex': f"0x{word:04X}", 'fields': fields}


@lru_cache(maxsize=4096)
def _split(hw, hw2):
    if v6m.is_prefix32(hw):
        e = v6m.decode32(hw, hw2)
        lay = _LAYOUT32.get(_layout32_name(e.name))
        if lay is None:
            return {'format': 'undefined', 'size': 32, 'undefined': True,
                    'halves': [_half(hw, {}, 'undefined', 'IR', True), _half(hw2, {}, 'undefined', 'IR2', False)]}
        halves = [_half(hw, lay[0], e.name, 'IR', True), _half(hw2, lay[1], e.name, 'IR2', False)]
        return {'format': _fmt(e.name), 'size': 32, 'undefined': False, 'halves': halves}
    e = v6m.decode16(hw)
    spec = _OVERRIDE.get(e.name, _SPEC16[e.name])
    undefined = e.cls == 'undefined'
    extra = {'op': (6, 4)} if (hw & 0xFC00) == 0x4000 else None    # 010000 op Rm Rdn (Ch. 6)
    if undefined:
        return {'format': 'undefined', 'size': 16, 'undefined': True,
                'halves': [_half(hw, {}, 'undefined', 'IR', True)]}
    return {'format': _fmt(e.name), 'size': 16, 'undefined': False,
            'halves': [_half(hw, spec, e.name, 'IR', True, extra)]}


def _note(enc, hw, hw2, addr):
    """The offset (and target) a branch's fields make, and the address a
    literal LDR reads, as the textbook works them."""
    f = enc['format']
    if f == 'LDR Rt, [PC, #imm8*4]':
        off = (hw & 0xFF) * 4
        if addr is None:
            return f"address = Align(PC + 4, 4) + imm8 × 4 = Align(PC + 4, 4) + {off} (Align rounds down to a multiple of 4)"
        base = (addr + 4) & 0xFFFFFFFC
        return (f"address = Align(PC + 4, 4) + imm8 × 4 = Align(0x{addr:08X} + 4, 4) + {off}"
                f" = 0x{base:08X} + {off} = 0x{(base + off) & 0xFFFFFFFF:08X} (Align rounds down to a multiple of 4)")
    if f == 'B<cond> label':
        off = _signed(hw & 0xFF, 8) * 2
        return f"offset = SignExtend(imm8:0) = {off}" + _target(addr, off)
    if f == 'B label':
        off = _signed(hw & 0x7FF, 11) * 2
        return f"offset = SignExtend(imm11:0) = {off}" + _target(addr, off)
    if f == 'BL label':
        e = v6m.decode32(hw, hw2)
        s, j1, j2 = e.fields['s'], e.fields['j1'], e.fields['j2']
        i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
        return (f"I1 = NOT(J1 XOR S) = {i1}, I2 = NOT(J2 XOR S) = {i2}; "
                f"offset = SignExtend(S:I1:I2:imm10:imm11:0) = {e.fields['imm32']}" + _target(addr, e.fields['imm32']))
    return ''


def _target(addr, off):
    if addr is None:
        return ''
    return f" → target = (0x{addr:08X} + 4) + offset = 0x{(addr + 4 + off) & 0xFFFFFFFF:08X}"


def split(hw, hw2=0, addr=None):
    """The fields of the instruction whose first halfword is `hw` (and second
    `hw2`, used only for a 32-bit instruction), as described above.  With
    `addr` (the instruction's address) a branch's note also gives its target."""
    hw &= 0xFFFF
    hw2 = (hw2 or 0) & 0xFFFF if v6m.is_prefix32(hw) else 0
    enc = dict(_split(hw, hw2))
    enc['note'] = _note(enc, hw, hw2, addr)
    return enc


def at(core, addr):
    """split() of the instruction in memory at `addr` (None if unreadable)."""
    try:
        hw = core.read16(addr)
        hw2 = core.read16(addr + 2) if v6m.is_prefix32(hw) else 0
    except (RuntimeError, ValueError):
        return None
    return split(hw, hw2, addr)


def text(enc):
    """The split as two plain lines per halfword (bits over names), for tests
    and the terminal: 0001110 | 001  | 010 | 000 / opcode  | imm3 | Rn  | Rd"""
    out = []
    for h in enc['halves']:
        cols = [max(len(f['bits']), len(f['name'])) for f in h['fields']]
        out.append(' | '.join(f['bits'].ljust(w) for f, w in zip(h['fields'], cols)).rstrip())
        out.append(' | '.join(f['name'].ljust(w) for f, w in zip(h['fields'], cols)).rstrip())
    return out
