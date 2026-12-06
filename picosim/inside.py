"""
"Inside this block": the gates a datapath block is made of, with the values
of the cycle the student is looking at (Stage 3).

The values come from the datapath model (datapath_model.py), which
tests/test_datapath_model.py proves equal to the C++ core on every cycle.
The current instruction's cycles are replayed through it from the machine
as it was when the instruction began, and the block's inputs and output are
read off (Datapath.probe).  Each block's gate model here is then checked
against that output (tests/test_inside.py), so the drawing can never
disagree with the machine.

Only gates and truth tables, as the guide's Building blocks page draws them: no code is shown.

Blocks:
  SR2MUX           2-to-1 mux: output = (NOT select AND input0) OR (select AND input1)
  ADDR1MUX, PCMUX  wider muxes: a decoder turns the select code into one line
                   per input; each line ANDs its input; one OR combines them
  ADDER            the address adder: 32 full adders in a ripple-carry chain
  ALU              the adder/subtractor (XOR on b, carry-in) and the logic
                   units, chosen by ALUK through the output mux; the flags
                   N (bit 31), Z (NOR of all bits), C (carry out), V (carry
                   into bit 31 XOR carry out of it, which equals the sign-bit form
                   NOT(a31 XOR b31) AND (a31 XOR result31)).  Shifts, MUL and byte
                   moves are shown as one unit each, with no gates drawn.
  ADDR2MUX         the same decoder-and-OR mux, with ten inputs (the offsets)
  BUS, Gate*       the tri-state buffers onto the bus: enable 1 passes the
                   bit, enable 0 disconnects (Z); at most one may be enabled
  PC, IR, IR2,     a register: per bit a 2-to-1 mux (load enable chooses the
  MAR, MDR         new value or the bit it holds) feeding a D flip-flop
  REGFILE          the register file: a write decoder on DR (ANDed with
                   LD.REG) and two read muxes (SR1, SR2)

What if: view(..., what_if=row) draws the slice as the truth table's row
`row` instead of this cycle's values (a click on a row in the GUI).  The
machine is not touched; the 32-bit values stay this cycle's, and
'live_row' says which row the machine is really on.
"""

import re

from .datapath_model import Datapath

MASK = 0xFFFFFFFF

BLOCKS = {
    'sr2mux': {
        'kind': 'mux2', 'name': 'SR2MUX', 'title': '2-to-1 multiplexer',
        'topic': 'Building block: multiplexer',
        'formula': 'output = (NOT select AND input0) OR (select AND input1)',
        'inputs': ['REG', 'IMM'],                 # input0 (select = 0), input1 (select = 1)
        'input_names': ['SR2 (the register read port)', 'IMM (the immediate from IR)'],
        'select_name': 'SR2MUX=IMM',
        'feeds': 'the ALU B input register (LD.ALUB)',
    },
    'addr1mux': {
        'kind': 'muxn', 'name': 'ADDR1MUX', 'title': '4-to-1 multiplexer',
        'topic': 'Building block: decoder, multiplexer',
        'formula': 'line i = 1 only when the select code is i;  output = OR of (line i AND input i)',
        'inputs': ['PC', 'Align(PC,4)', 'SR1', 'SP'],
        'input_names': ['PC (the PC read value)', 'Align(PC,4) (rounded down to a word)',
                        'SR1 (the register read port)', 'SP'],
        'select_name': 'ADDR1MUX',
        'feeds': 'the address adder',
    },
    'pcmux': {
        'kind': 'muxn', 'name': 'PCMUX', 'title': '3-to-1 multiplexer',
        'topic': 'Building block: decoder, multiplexer',
        'formula': 'line i = 1 only when the select code is i;  output = OR of (line i AND input i)',
        'inputs': ['INC', 'ADDER', 'BUS'],
        'input_names': ['INC (the incrementer: PC + 2, or PC + 0)', 'ADDER (the address adder)',
                        'BUS (with bit 0 cleared by CLR THUMB BIT)'],
        'select_name': 'PCMUX',
        'feeds': 'the PC (LD.PC)',
    },
    'adder': {
        'kind': 'adder', 'name': 'ADDER', 'title': 'ripple-carry adder (32 full adders)',
        'topic': 'Building block: adder',
        'formula': 'sum = a XOR b XOR carry-in;  carry-out = (a AND b) OR (carry-in AND (a XOR b))',
        'inputs': ['ADDR1MUX', 'ADDR2MUX'],
        'input_names': ['a: from ADDR1MUX (the base)', 'b: from ADDR2MUX (the offset)'],
        'select_name': '',
        'feeds': 'GateADDR (the bus) and PCMUX',
    },
    'alu': {
        'kind': 'alu', 'name': 'ALU', 'title': 'ALU: adder/subtractor, logic units, output mux',
        'topic': 'Building block: adder/subtractor, ALU',
        'formula': ("subtract: b goes through XOR with 1 (NOT b) and carry-in is 1, so "
                    "a - b = a + NOT b + 1 (two's complement)"),
        'inputs': ['A', 'B'],
        'input_names': ['a: the ALU A input register (or the SR1 read port for PASS)',
                        'b: the ALU B input register'],
        'select_name': 'ALUK',
        'feeds': 'GateALU (the bus) and the flags',
    },
    'addr2mux': {
        'kind': 'muxn', 'name': 'ADDR2MUX', 'title': '10-to-1 multiplexer',
        'topic': 'Building block: decoder, multiplexer',
        'formula': 'line i = 1 only when the select code is i;  output = OR of (line i AND input i)',
        'inputs': ['SR2', '0', '-4n', '+4n', 'ZEXT(IR[7:0])x4', 'ZEXT(IR[10:6])x4',
                   'ZEXT(IR[10:6])x2', 'ZEXT(IR[10:6])', 'ZEXT(IR2[11:0])', 'SEXT(offset)x2'],
        'input_names': ['SR2 (the register read port)', '0 (zero)',
                        '-4n (PUSH/STM: minus 4 x the number of registers)',
                        '+4n (POP/LDM)', 'imm8 x 4 (LDR literal, ADR, SP offsets)',
                        'imm5 x 4 (LDR/STR word)', 'imm5 x 2 (LDRH/STRH)', 'imm5 (LDRB/STRB)',
                        'imm12 from IR2', 'the sign-extended branch offset x 2'],
        'select_name': 'ADDR2MUX',
        'feeds': 'the address adder',
    },
    'regfile': {
        'kind': 'regfile', 'name': 'Register file', 'probe': 'REGFILE', 'title': 'register file: write decoder, registers, read muxes',
        'topic': 'Building block: register file',
        'formula': ('write: the decoder raises line DR; ANDed with LD.REG it is that one '
                    "register's load enable.  read: SR1 and SR2 each select one register "
                    'through a read mux.'),
        'select_name': 'DR',
        'feeds': 'the ALU, the address muxes (read ports) and is loaded from the bus',
    },
}
# Registers: each is 32 (IR: 16) D flip-flops sharing one load enable.
for _id, _name, _role in (('pc', 'PC', 'the program counter'), ('ir', 'IR', 'the instruction register'),
                          ('ir2', 'IR2', "BL's second halfword"),
                          ('mar', 'MAR', 'the memory address register'),
                          ('mdr', 'MDR', 'the memory data register')):
    BLOCKS[_id] = {
        'kind': 'register', 'name': _name, 'title': f'register ({_role}): D flip-flops with a load enable',
        'topic': 'Building block: flip-flops, registers',
        'formula': ('each bit: a 2-to-1 mux picks D (the new value) when the load enable is 1, '
                    'or Q (the bit it holds) when it is 0; the D flip-flop captures the mux '
                    'output at the clock edge'),
        'select_name': '', 'feeds': 'the next clock edge',
    }
# The bus and its tri-state buffers (the gate ids are diagram_view.gd GATES).
TRI_STATE = {'gatePC': 'GatePC', 'gateAdder': 'GateADDR', 'gateMDR': 'GateMDR',
             'gateALU': 'GateALU', 'gateVector': 'GateVEC', 'bus': None}
for _id, _sig in TRI_STATE.items():
    BLOCKS[_id] = {
        'kind': 'bus', 'name': _sig or 'BUS', 'probe': 'BUS', 'focus': _sig,
        'title': 'tri-state buffer' if _sig else 'the bus and its tri-state buffers',
        'topic': 'Building block: shared bus, tri-state buffers',
        'formula': ('enable 1: the output is the input;  enable 0: the output is Z '
                    '(disconnected).  Only one buffer may be enabled at a time.'),
        'select_name': _sig or '', 'feeds': 'the bus',
    }
# the diagram's box ids for each block (diagram_view.gd BOXES)
PROBE = {k: v.get('probe', v['name']) for k, v in BLOCKS.items()}


# ── gate models ──────────────────────────────────────────────────────────────

def mux2_bit(s, i0, i1):
    """One bit of a 2-to-1 mux, gate by gate: {name: 0 or 1}."""
    n = 1 - s                    # NOT select
    a0 = n & i0                  # AND: input0 passes when select is 0
    a1 = s & i1                  # AND: input1 passes when select is 1
    return {'s': s, 'i0': i0, 'i1': i1, 'not_s': n, 'and0': a0, 'and1': a1, 'out': a0 | a1}


def mux2_table():
    """The truth table, rows in order select, input0, input1 (0..7)."""
    return [mux2_bit(s, i0, i1) for s in (0, 1) for i0 in (0, 1) for i1 in (0, 1)]


def decoder(code, n_lines, width):
    """A decoder: `width` select bits in, `n_lines` lines out, exactly the
    line numbered `code` is 1.  Each line is an AND of the select bits or
    their NOTs.  Returns {'bits': [s1, s0...], 'lines': [0/1...]}."""
    bits = [(code >> j) & 1 for j in reversed(range(width))]
    lines = []
    for i in range(n_lines):
        want = [(i >> j) & 1 for j in reversed(range(width))]
        lines.append(int(all(b == w for b, w in zip(bits, want))))
    return {'bits': bits, 'lines': lines}


def muxn_bit(code, ins, width):
    """One bit of an N-input mux built from a decoder, N ANDs and an OR."""
    d = decoder(code, len(ins), width)
    ands = [line & i for line, i in zip(d['lines'], ins)]
    return {'select': d['bits'], 'lines': d['lines'], 'ins': list(ins), 'ands': ands,
            'out': int(any(ands))}


def muxn_word(code, values, width):
    out = 0
    for b in range(32):
        out |= muxn_bit(code, [(v or 0) >> b & 1 for v in values], width)['out'] << b
    return out


def mux2_word(s, v0, v1):
    """The 32-bit output built bit by bit from mux2_bit (32 copies of the slice)."""
    out = 0
    for b in range(32):
        out |= mux2_bit(s, (v0 or 0) >> b & 1, (v1 or 0) >> b & 1)['out'] << b
    return out


def full_adder(a, b, cin):
    """One full adder, gate by gate."""
    x = a ^ b                    # XOR
    s = x ^ cin                  # XOR: the sum bit
    g = a & b                    # AND: both are 1, a carry whatever comes in
    p = cin & x                  # AND: a carry comes in and exactly one of a, b is 1
    return {'a': a, 'b': b, 'cin': cin, 'xor1': x, 'sum': s, 'and1': g, 'and2': p,
            'cout': g | p}


def full_adder_table():
    return [full_adder(a, b, c) for a in (0, 1) for b in (0, 1) for c in (0, 1)]


def ripple(a, b, cin=0):
    """32 full adders in a chain: (sum, [carry into bit 0 .. carry out of bit 31])."""
    carries = [cin]
    out = 0
    for i in range(32):
        fa = full_adder(a >> i & 1, b >> i & 1, carries[-1])
        out |= fa['sum'] << i
        carries.append(fa['cout'])
    return out, carries


# ── replaying the instruction ────────────────────────────────────────────────

def replay(snap, history, read, held=None):
    """The datapath's probes for each cycle in `history` (the current
    instruction's cycles: dicts with 'state' and 'signals'), run from `snap`
    (explain.snap of the machine when the instruction began).  Returns
    (probes, the model afterwards)."""
    loaded = [None]

    def recorded(addr, n):
        # the value the core really loaded in this cycle, from its record: a
        # second read now can differ (a timer such as SysTick's counter has
        # moved on, a FIFO read has taken its word)
        if loaded[0] is not None:
            return loaded[0] & ((1 << (8 * n)) - 1)
        return read(addr, n)

    model = Datapath(snap['regs'], {k.lower(): v for k, v in snap['flags'].items()},
                     snap['datapath'], recorded)
    probes = []
    for h in history:
        m = _LOADED.match(h.get('desc') or '') if 'LD.MDR' in h['signals'] else None
        loaded[0] = int(m.group(1), 16) if m else None
        model.probe = {}
        model.cycle(h['state'], h['signals'])
        probes.append(dict(model.probe))
    return probes, model


# a memory-read cycle's record (picosim_core.cpp): "MDR <- M[...] ... = 0x..."
_LOADED = re.compile(r'MDR <- M\[[^\]]*\][^=]*= 0x([0-9A-Fa-f]+)')


def _lowest_diff(values):
    """The lowest bit where the values are not all equal (where a choice
    shows), else 0."""
    vs = [v or 0 for v in values]
    d = 0
    for v in vs[1:]:
        d |= v ^ vs[0]
    return (d & -d).bit_length() - 1 if d else 0


def _default_bit(v0, v1):
    return _lowest_diff([v0, v1])


def view(block, probes, history, cycle=None, bit=None, what_if=None):
    """What the Inside view of `block` shows for the cycle `cycle` (default:
    the last one): the block's inputs and output, one bit gate by gate, and
    its truth table with the current row.  When the block is not used in
    that cycle, the latest cycle of the instruction that used it is shown,
    and 'used_cycle' says so.  `what_if`: draw truth-table row `what_if`
    instead (see the module doc)."""
    info = BLOCKS[block]
    out = {'block': block, **info, 'ok': False}
    if not probes:
        out['why'] = 'No cycle has run yet. Press Step cycle (C or F11).'
        return out
    key = info.get('probe', info['name'])
    k = len(probes) - 1 if cycle is None else max(0, min(int(cycle), len(probes) - 1))
    used = [i for i in range(k + 1) if probes[i].get(key, {}).get('used')]
    if not used:
        so_far = f"cycles 0 to {k}" if k else "cycle 0"
        out['why'] = (f"{info['name']} has not been used by this instruction yet: none of its "
                      f"cycles so far ({so_far}) uses it. When it is used, its output goes "
                      f"to {info['feeds']}.")
        out['state'] = history[k]['state']
        return out
    u = used[-1]
    p = probes[u][key]
    out.update({'ok': True, 'cycle': u, 'shown_cycle': k, 'state': history[u]['state'],
                'used_cycle': u != k})
    v = {**out, **_KIND[info['kind']](info, p, bit)}
    if what_if is not None and v.get('table'):
        v = _what_if(v, int(what_if))
    v.pop('_probe', None)
    return v


def _bit(bit, default):
    return max(0, min(31, int(bit))) if bit is not None else default


def _view_mux2(info, p, bit):
    s = 1 if p['select'] == info['inputs'][1] else 0
    v0, v1 = (p['inputs'][n] for n in info['inputs'])
    bit = _bit(bit, _default_bit(v0, v1))
    sl = mux2_bit(s, (v0 or 0) >> bit & 1, (v1 or 0) >> bit & 1)
    return {'select': s, 'selected': p['select'], 'values': [v0, v1], 'out': p['out'],
            'bit': bit, 'slice': sl, 'undriven': [v0 is None, v1 is None],
            'table': mux2_table(), 'row': s * 4 + sl['i0'] * 2 + sl['i1']}


def _view_muxn(info, p, bit):
    names = info['inputs']
    code = names.index(p['select'])
    width = max(1, (len(names) - 1).bit_length())
    values = [p['inputs'].get(n) for n in names]
    bit = _bit(bit, _lowest_diff(values))
    sl = muxn_bit(code, [(v or 0) >> bit & 1 for v in values], width)
    # the function table: each select code, the decoder line it raises, what passes
    table = [{'code': [(i >> j) & 1 for j in reversed(range(width))], 'line': i,
              'passes': names[i]} for i in range(len(names))]
    return {'select': code, 'selected': p['select'], 'code_width': width, 'values': values,
            'out': p['out'], 'bit': bit, 'slice': sl, 'undriven': [v is None for v in values],
            'table': table, 'row': code,
            'codes_note': (f"The select lines carry a {width}-bit code; this drawing numbers the "
                           f"inputs in the order shown. The FSM names the choice "
                           f"({info['select_name']}={p['select']}).")}


def _view_adder(info, p, bit):
    a, b = p['a'], p['b']
    total, carries = ripple(a, b)
    if bit is None:
        # the lowest bit where a carry comes in, else the lowest bit with a 1 in a or b
        bit = next((i for i in range(32) if carries[i]), None)
        if bit is None:
            bit = _lowest_diff([0, a | b])
    bit = _bit(bit, 0)
    fa = full_adder(a >> bit & 1, b >> bit & 1, carries[bit])
    return {'values': [a, b], 'out': p['out'], 'sum': total, 'carries': carries,
            'bit': bit, 'slice': fa, 'table': full_adder_table(),
            'row': fa['a'] * 4 + fa['b'] * 2 + fa['cin'],
            'carry_out': carries[32],
            'carry_note': ('The carry out of bit 31 is dropped: the address adder makes a '
                           '32-bit address and keeps no flags.') if carries[32] else ''}


# ── the ALU ──────────────────────────────────────────────────────────────────

# ALUK -> (a is used, b is inverted, carry-in: 0, 1 or 'C').  CMP, CMN and
# TST run as ALUK=SUB, ADD and AND (the teaching datapath's ALUK names); their old names stay for safety.
ADD_FAMILY = {'ADD': (True, 0, 0), 'CMN': (True, 0, 0), 'SUB': (True, 1, 1),
              'CMP': (True, 1, 1), 'ADC': (True, 0, 'C'), 'SBC': (True, 1, 'C'),
              'NEG': (False, 1, 1)}
# one gate per bit: name, and the bit function
LOGIC = {'AND': ('AND', lambda a, b: a & b), 'TST': ('AND', lambda a, b: a & b),
         'ORR': ('OR', lambda a, b: a | b), 'EOR': ('XOR', lambda a, b: a ^ b),
         'BIC': ('AND NOT', lambda a, b: a & (1 - b)), 'MVN': ('NOT', lambda a, b: 1 - b),
         'MOV': ('wire', lambda a, b: b)}          # no gate: b goes straight through
OTHER_UNITS = {'LSL': 'the shifter', 'LSR': 'the shifter', 'ASR': 'the shifter',
               'ROR': 'the shifter', 'MUL': 'the multiplier', 'PASS': 'a wire',
               'SXTB': 'the extend unit', 'SXTH': 'the extend unit', 'UXTB': 'the extend unit',
               'UXTH': 'the extend unit', 'REV': 'the byte-reverse unit',
               'REV16': 'the byte-reverse unit', 'REVSH': 'the byte-reverse unit'}


def addsub(op, a, b, c):
    """The adder/subtractor for an add-family ALUK, gate by gate on every
    bit: (result, carries, flags, the b bits after the XOR)."""
    use_a, inv, cin = ADD_FAMILY[op]
    a = a if use_a else 0
    b2 = (b ^ (MASK if inv else 0)) & MASK          # 32 XOR gates, each with `inv`
    cin = c if cin == 'C' else cin
    r, carries = ripple(a, b2, cin)
    flags = {'N': r >> 31 & 1, 'Z': int(not any(r >> i & 1 for i in range(32))),
             'C': carries[32], 'V': carries[31] ^ carries[32]}
    return r, carries, flags, b2


def logic_word(op, a, b):
    f = LOGIC[op][1]
    r = 0
    for i in range(32):
        r |= f(a >> i & 1, b >> i & 1) << i
    return r, {'N': r >> 31 & 1, 'Z': int(r == 0)}


def overflow_from_signs(a, b2, r):
    """V from the sign bits, on the adder's own inputs a and b'
    (b after the XOR): NOT(a31 XOR b'31) AND (a31 XOR result31).  Adding
    two numbers of the same sign gave a result of the other sign."""
    a31, b31, r31 = a >> 31 & 1, b2 >> 31 & 1, r >> 31 & 1
    return {'a31': a31, 'b31': b31, 'r31': r31, 'same_sign': 1 - (a31 ^ b31),
            'sign_flip': a31 ^ r31, 'v': (1 - (a31 ^ b31)) & (a31 ^ r31)}


def _view_alu(info, p, bit):
    op, a, b, c = p['op'], p['a'], p['b'], p['c']
    a_from = p.get('a_from', 'ALU A input register')
    out = {'op': op, 'values': [a, b], 'out': p['out'], 'flags': p['flags'], 'carry_flag': c,
           'a_from': a_from,
           'a_select': (f"Input a came from the {a_from} this cycle. A 2-to-1 select in front of "
                        "input a takes the SR1 read port when ALUK=PASS and SR1 is read in the same "
                        "cycle (store data), and the ALU A input register otherwise. Its select is decoded "
                        "from ALUK and SR1, so it has no control signal of its own.")}
    if op in ADD_FAMILY:
        r, carries, flags, b2 = addsub(op, a, b, c)
        use_a, inv, cin = ADD_FAMILY[op]
        out['v_signs'] = overflow_from_signs(a if use_a else 0, b2, r)
        if bit is None:
            bit = next((i for i in range(32) if carries[i]), None)
            if bit is None:
                bit = _lowest_diff([0, (a if use_a else 0) | b2])
        bit = _bit(bit, 0)
        ab = (a >> bit & 1) if use_a else 0
        fa = full_adder(ab, b2 >> bit & 1, carries[bit])
        out.update({'unit': 'adder', 'invert': inv, 'a_used': use_a,
                    'cin_from': 'the C flag' if cin == 'C' else str(cin),
                    'b_in': b >> bit & 1, 'b2': b2, 'carries': carries, 'bit': bit, 'slice': fa,
                    'table': full_adder_table(), 'row': fa['a'] * 4 + fa['b'] * 2 + fa['cin'],
                    'gate_flags': flags, 'sum': r})
    elif op in LOGIC:
        r, flags = logic_word(op, a, b)
        bit = _bit(bit, _lowest_diff([0, a | b]))
        gname, f = LOGIC[op]
        x, y = a >> bit & 1, b >> bit & 1
        table = [{'a': i, 'b': j, 'out': f(i, j)} for i in (0, 1) for j in (0, 1)]
        out.update({'unit': 'logic', 'gate': gname, 'bit': bit,
                    'slice': {'a': x, 'b': y, 'out': f(x, y)}, 'table': table,
                    'row': x * 2 + y, 'gate_flags': flags, 'sum': r,
                    # MOV has no gate: each result bit is a wire from b
                    'copies': gname != 'wire'})
    else:
        unit = OTHER_UNITS.get(op, 'another unit')
        if op == 'PASS':
            text = ("PASS sends input a straight to the output: one wire per bit, no gate. "
                    f"Here a is the {a_from}. The result is 0x{(p['out'] or 0) & MASK:08X}.")
        else:
            text = (f"{op} uses {unit}. picosim draws it as one block, not as "
                    f"gates: its result is 0x{(p['out'] or 0) & MASK:08X}.")
        out.update({'unit': 'other', 'unit_name': unit, 'unit_text': text,
                    'bit': _bit(bit, 0), 'gate_flags': {}, 'copies': False})
    # the output mux: ALUK picks which unit's result leaves the ALU
    out['units'] = [{'name': 'adder/subtractor', 'ops': 'ADD SUB ADC SBC NEG (CMP is SUB, CMN is ADD)',
                     'on': op in ADD_FAMILY},
                    {'name': 'logic', 'ops': 'AND ORR EOR BIC MVN MOV (TST is AND)', 'on': op in LOGIC},
                    {'name': 'shifter', 'ops': 'LSL LSR ASR ROR', 'on': op in ('LSL', 'LSR', 'ASR', 'ROR')},
                    {'name': 'others', 'ops': 'MUL, extend, byte reverse, PASS',
                     'on': op not in ADD_FAMILY and op not in LOGIC and op not in ('LSL', 'LSR', 'ASR', 'ROR')}]
    return out


# ── registers, the bus, the register file ───────────────────────────────────

def _view_register(info, p, bit):
    width = p['width']
    d, q, ld = p['d'], p['q'], p['ld']
    if bit is None:
        bit = _lowest_diff([q, d if d is not None else q])
    bit = max(0, min(width - 1, int(bit)))
    sl = mux2_bit(ld, q >> bit & 1, (d or 0) >> bit & 1)
    return {'ld': ld, 'ld_name': p['ld_name'], 'd': d, 'q': q, 'next': p['next'], 'out': p['next'],
            'width': width, 'bit': bit, 'slice': sl, 'undriven': d is None,
            'table': mux2_table(), 'row': sl['s'] * 4 + sl['i0'] * 2 + sl['i1']}


# Tri-state buffers the model has but the diagram does not draw
NOT_DRAWN = {'GateSYS': 'MRS: a system register; not drawn on the diagram'}

TRI_TABLE = [{'en': e, 'data': x, 'out': (x if e else 'Z')} for e in (0, 1) for x in (0, 1)]


def tri_state_bit(en, data):
    return data if en else 'Z'


def _bus_slice(gates, bit):
    rows = []
    for g in gates:
        v = g['value']
        x = (v >> bit & 1) if v is not None else 0
        rows.append({'name': g['name'], 'en': g['en'], 'data': x, 'driven': v is not None,
                     'out': tri_state_bit(g['en'], x),
                     # GateSYS (MRS reads a system register) is not on the
                     # diagram: system registers are outside the drawn datapath
                     'drawn': g['name'] not in NOT_DRAWN})
    drivers = [r for r in rows if r['en']]
    if not drivers:
        b = 'Z'
    elif len({r['data'] for r in drivers}) == 1:
        b = drivers[0]['data']
    else:
        b = 'X'                                     # two drivers disagree: not a valid bit
    return rows, b, len(drivers)


def _view_bus(info, p, bit):
    gates = p['gates']
    out = p['out']
    if bit is None:
        bit = _lowest_diff([0, out or 0]) if out else 0
    bit = _bit(bit, 0)
    rows, b, n = _bus_slice(gates, bit)
    focus = info.get('focus')
    fi = next((i for i, g in enumerate(rows) if g['name'] == focus), None)
    if fi is None:                                   # the bus card: the enabled buffer, else GatePC
        fi = next((i for i, g in enumerate(rows) if g['en']), 0)
    f = rows[fi]
    return {'gates': rows, 'focus_index': fi, 'bus_bit': b, 'drivers': n, 'out': out,
            'not_drawn': dict(NOT_DRAWN),
            'values': [g['value'] for g in gates], 'bit': bit,
            'slice': {'en': f['en'], 'data': f['data'], 'out': f['out']},
            'table': TRI_TABLE, 'row': f['en'] * 2 + f['data']}


REG_NAMES = ['R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7', 'R8', 'R9', 'R10',
             'R11', 'R12', 'SP', 'LR', 'PC']


def _regfile_slice(p, bit, dr_code, ld, direct=None):
    """`direct`: {'SP': 'LD.SP', ...}, registers loaded through their own
    load enable (SP and LR have their own load paths, LD.SP and LD.LR), not DR."""
    d = decoder(dr_code if dr_code is not None else 0, 16, 4)
    lines = d['lines'] if dr_code is not None else [0] * 16
    ands = [line & ld for line in lines[:15]]            # the decoder's AND gates
    direct = direct or {}
    # a register's load enable: its AND gate, or its own LD.SP / LD.LR
    enables = [a | int(REG_NAMES[i] in direct) for i, a in enumerate(ands)]
    reads = {}
    for port, r in p['reads'].items():
        code = REG_NAMES.index(r['reg']) if r['reg'] in REG_NAMES else None
        reads[port] = {'reg': r['reg'], 'code': code, 'value': r['value'],
                       'bit': (r['value'] or 0) >> bit & 1}
    return {'dr_bits': d['bits'] if dr_code is not None else None, 'lines': lines,
            'ands': ands, 'enables': enables, 'direct': dict(direct), 'ld': ld, 'reads': reads,
            'bits': [v >> bit & 1 for v in p['regs']]}


def _view_regfile(info, p, bit):
    dr = p['dr']
    code = REG_NAMES.index(dr) if dr in REG_NAMES else None
    if bit is None:
        vals = [r['value'] for r in p['reads'].values()] + list(p['writes'].values())
        bit = _lowest_diff([0] + [v or 0 for v in vals]) if vals else 0
    bit = _bit(bit, 0)
    direct = p.get('direct', {})
    sl = _regfile_slice(p, bit, code, p['ld_reg'], direct)
    table = [{'code': [(i >> j) & 1 for j in (3, 2, 1, 0)], 'line': i, 'reg': REG_NAMES[i]}
             for i in range(16)]
    return {'regs': p['regs'], 'dr': dr, 'dr_code': code, 'ld_reg': p['ld_reg'],
            'writes': p['writes'], 'reads': p['reads'], 'out': None, 'values': [],
            'bit': bit, 'slice': sl, 'table': table, 'row': code if code is not None else -1,
            '_probe': p,
            'write_note': _write_note(p['ld_reg'], direct)}


def _write_note(ld_reg, direct):
    """What the write side does when LD.REG is 0 (the DR decoder enables
    nothing), naming SP / LR when their own load enable writes them."""
    if ld_reg:
        return ''
    if not direct:
        return 'LD.REG = 0: no register in the file is written this cycle.'
    still = ' '.join(f"{r} is still written: it has its own load enable, {s}."
                     for r, s in direct.items())
    return f"LD.REG = 0, so the DR decoder enables no register. {still}"


# ── what if ──────────────────────────────────────────────────────────────────

def _what_if(v, row):
    """The view with the slice set to truth-table row `row` (the machine is
    not changed).  The note says what differs from this cycle."""
    table = v['table']
    if not 0 <= row < len(table):
        return v
    live = v['row']
    v = {**v, 'what_if': True, 'live_row': live, 'row': row}
    kind = v['kind']
    notes = []
    if kind == 'muxn':
        ins = v['slice']['ins']
        v['slice'] = muxn_bit(row, ins, v['code_width'])
        notes.append("Only the select code is changed; the inputs are this cycle's bits.")
    elif kind == 'regfile':
        p = v.pop('_probe')
        v['slice'] = _regfile_slice(p, v['bit'], row, 1, p.get('direct'))
        notes.append(f"DR = {REG_NAMES[row]} with LD.REG = 1: decoder line {row} is 1, so "
                     + (f"{REG_NAMES[row]}'s load enable would be 1 and it would load the bus at the edge."
                        if row < 15 else "but the PC is not in the register file (it has its own register and PCMUX)."))
    elif kind == 'bus':
        gates = [dict(g) for g in v['gates']]
        fi = v['focus_index']
        r = table[row]
        gates[fi].update({'en': r['en'], 'data': r['data'], 'out': r['out'], 'driven': True})
        drivers = [g for g in gates if g['en']]
        b = 'Z' if not drivers else (drivers[0]['data'] if len({g['data'] for g in drivers}) == 1 else 'X')
        v.update({'gates': gates, 'bus_bit': b, 'drivers': len(drivers), 'slice': dict(r)})
        if len(drivers) > 1:
            notes.append('Two buffers would drive the bus at once. If they disagree the bit is '
                         'not a valid 0 or 1 (and real wires could be damaged): the control '
                         'unit never enables two.')
    else:
        v['slice'] = dict(table[row])
        if kind in ('adder', 'alu') and 'carries' in v:
            real = v['carries'][v['bit']]
            if v['slice'].get('cin') != real and v['bit'] > 0:
                notes.append(f"Carry-in set by hand: bit {v['bit'] - 1} really sends {real}, "
                             f"so the bits above would change too.")
        if kind == 'alu' and v.get('unit') == 'adder':
            notes.append("b' is b after the XOR (b XOR subtract), so b' = "
                         f"{v['slice']['b']} means b = {v['slice']['b'] ^ v['invert']}.")
    v['what_if_note'] = ' '.join(notes)
    return v


_KIND = {'mux2': _view_mux2, 'muxn': _view_muxn, 'adder': _view_adder, 'alu': _view_alu,
         'register': _view_register, 'bus': _view_bus, 'regfile': _view_regfile}
