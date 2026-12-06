"""The encoding view (picosim/encoding.py): every split tiles
the instruction's bits exactly and gives back the halfword(s), the field
values agree with the ARMv6-M table (picosim/discover/v6m.py), hand-checked
encodings match the ARM ARM and worked examples, and every "used by" link is
what the core really does: the register a field names is the one DR, SR1 or
SR2 selects in that instruction's cycles, and an immediate is the value
IMM / OFFSET (components.ImmExtract) puts on SR2MUX or ADDR2MUX."""

from picosim.datapath_model import is_exception_state
import glob
import os
import re
import shutil
import tempfile
import unittest

from picosim import encoding
from picosim.components import ImmExtract
from picosim.discover import v6m
from picosim.loader import load_program
from picosim.walkthrough import Walkthrough

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
COVERAGE = os.path.join(ROOT, 'test_asm_files', 'insn_coverage_test.s')
PROGRAMS = sorted(glob.glob(os.path.join(EX, '*.s'))) + [COVERAGE]

# the encodings the examples do not use: high registers, SP-relative,
# register-offset loads, PC writes, system instructions and hints
REST = """\t.syntax unified
\t.cpu cortex-m0plus
\t.thumb
\t.global main
main:
\tpush    {r4, lr}
\tsub     sp, #16
\tmovs    r1, #4
\tstr     r1, [sp, #4]
\tldr     r2, [sp, #4]
\tmov     r3, sp
\tldr     r4, [r3, r1]
\tldrb    r4, [r3, r1]
\tldrh    r4, [r3, r1]
\tstrh    r4, [r3, r1]
\tmovs    r5, #9
\tmov     r8, r5
\tadd     r8, r1
\tadd     r1, r8
\tcmp     r8, r1
\tmovs    r1, #4
\tadd     r2, sp, r2
\tadd     sp, r1
\tsub     sp, #4
\tadr     r0, 1f
\tadds    r0, #1
\tmov     pc, r0
\t.balign 4
1:\tadr     r0, 2f
\tadds    r0, #1
\tmovs    r6, #0
\tadd     pc, r6
\tnop
\t.balign 4
2:\tmrs     r0, apsr
\tmsr     apsr_nzcvq, r0
\tdsb
\tdmb
\tisb
\tcpsid   i
\tcpsie   i
\twfi
\tsev
\tyield
\tuxtb    r2, r3
\tuxth    r2, r3
\tmov     r3, sp
\tldm     r3, {r0, r3}
\tadd     sp, #16
\tmovs    r0, #0
\tpop     {r4}
\tpop     {r1}
\tbx      r1
"""

REG_FIELDS = {'Rd', 'Rn', 'Rm', 'Rt', 'Rdn', 'Rdm'}
# ALUK names the ALU function, not the instruction (review finding D5): CMP is SUB,
# CMN ADD and TST AND, with no register write.
ALUK = {'ANDS': 'AND', 'EORS': 'EOR', 'LSLS': 'LSL', 'LSRS': 'LSR', 'ASRS': 'ASR', 'ADCS': 'ADC',
        'SBCS': 'SBC', 'RORS': 'ROR', 'TST': 'AND', 'RSBS': 'NEG', 'CMP': 'SUB', 'CMN': 'ADD',
        'ORRS': 'ORR', 'MULS': 'MUL', 'BICS': 'BIC', 'MVNS': 'MVN'}


def words(enc):
    """The halfword(s) the fields put back together."""
    out = []
    for h in enc['halves']:
        bits = ''.join(f['bits'] for f in h['fields'])
        out.append(int(bits, 2))
    return out


class TilingTest(unittest.TestCase):
    def tiles(self, enc, hws, where):
        self.assertEqual(len(enc['halves']), len(hws), where)
        for h in enc['halves']:
            bit = 15
            for f in h['fields']:
                self.assertEqual(f['hi'], bit, where)
                self.assertEqual(len(f['bits']), f['hi'] - f['lo'] + 1, where)
                self.assertEqual(int(f['bits'], 2), f['value'], where)
                bit = f['lo'] - 1
            self.assertEqual(bit, -1, where)
        self.assertEqual(words(enc), hws, where)

    def test_every_16_bit_value(self):
        for hw in range(0x10000):
            if v6m.is_prefix32(hw):
                continue
            enc = encoding.split(hw)
            self.tiles(enc, [hw], hex(hw))
            e = v6m.decode16(hw)
            self.assertEqual(enc['undefined'], e.cls == 'undefined', hex(hw))
            spec = encoding._OVERRIDE.get(e.name, encoding._SPEC16[e.name])
            names = {encoding._NAME.get(k, k): k for k in spec}
            for f in enc['halves'][0]['fields']:
                k = names.get(f['name'])
                if k in e.fields and not isinstance(spec[k][0], tuple):
                    self.assertEqual(f['value'], e.fields[k], (hex(hw), f['name']))

    def test_32_bit_encodings_match_decode32(self):
        cases = [(0xF000, 0xF806), (0xF7FF, 0xFF84), (0xF3FF, 0xD7FF), (0xF380, 0x8814), (0xF384, 0x8809),
                 (0xF3EF, 0x8000), (0xF3EF, 0x8508), (0xF3BF, 0x8F4F), (0xF3BF, 0x8F5F), (0xF3BF, 0x8F6F),
                 (0xF7F0, 0xA000), (0xF7FA, 0xA123), (0xE800, 0x0000), (0xF000, 0x0000), (0xFFFF, 0xFFFF)]
        for hw1, hw2 in cases:
            enc = encoding.split(hw1, hw2)
            where = f"{hw1:04X} {hw2:04X}"
            self.tiles(enc, [hw1, hw2], where)
            e = v6m.decode32(hw1, hw2)
            self.assertEqual(enc['undefined'], e.cls == 'undefined', where)
            got = {f['name']: f['value'] for h in enc['halves'] for f in h['fields'] if f['kind'] not in ('opcode', 'fixed')}
            if 'imm4' in got:
                self.assertEqual(got.pop('imm4') << 12 | got.pop('imm12'), e.fields['imm16'], where)
            want = {encoding._NAME.get(k, k): v for k, v in e.fields.items() if k not in ('imm32', 'op', 'imm16')}
            self.assertEqual(got, want, where)

    def test_every_instruction_in_the_examples(self):
        for path in PROGRAMS:
            prog = load_program(path)
            c = prog.cpu
            for addr, text in sorted(prog.asm_map.items()):
                if text.startswith('.'):
                    continue                  # data (.word), not an instruction
                hw = c.mem_read16(addr)
                wide = v6m.is_prefix32(hw)
                hws = [hw, c.mem_read16(addr + 2)] if wide else [hw]
                enc = encoding.split(*hws, addr=addr)
                where = f"{os.path.basename(path)} {addr:08X} {text}"
                self.assertFalse(enc['undefined'], where)
                self.tiles(enc, hws, where)
                for h in enc['halves']:
                    for f in h['fields']:
                        self.assertTrue(f['use'] and f['means'], (where, f))


class HandCheckedTest(unittest.TestCase):
    """Layouts checked by hand against the ARM ARM (DDI 0419 A5/A6) and
    worked examples of decoding and encoding by hand."""

    def check(self, hw, hw2, fmt, lines, note=None, addr=None):
        enc = encoding.split(hw, hw2, addr)
        self.assertEqual(enc['format'], fmt)
        self.assertEqual(encoding.text(enc), lines)
        if note is not None:
            self.assertEqual(enc['note'], note)
        return enc

    def test_adds_imm3(self):            # A6.7.2 T1: 0001110 imm3 Rn Rd
        enc = self.check(0x1C50, 0, 'ADDS Rd, Rn, #imm3',
                         ['0001110 | 001  | 010 | 000', 'opcode  | imm3 | Rn  | Rd'])
        use = {f['name']: f['use'] for f in enc['halves'][0]['fields']}
        self.assertIn('SR2MUX', use['imm3'])
        self.assertTrue(use['Rd'].startswith('DR'))
        self.assertTrue(use['Rn'].startswith('SR1'))

    def test_hand_decoding_examples(self):
        # decoding by hand: 0x43FE, 0x8135, 0xD1FA at 0x1008
        self.check(0x43FE, 0, 'MVNS Rd, Rm', ['010000 | 1111 | 111 | 110', 'opcode | op   | Rm  | Rd'])
        enc = self.check(0x8135, 0, 'STRH Rt, [Rn, #imm5*2]',
                         ['10000  | 00100 | 110 | 101', 'opcode | imm5  | Rn  | Rt'])
        self.assertEqual(enc['halves'][0]['fields'][1]['means'], '4 × 2 = 8')
        enc = self.check(0xD1FA, 0, 'B<cond> label', ['1101   | 0001 | 11111010', 'opcode | cond | imm8'],
                         'offset = SignExtend(imm8:0) = -12 → target = (0x00001008 + 4) + offset = 0x00001000',
                         0x1008)
        self.assertTrue(enc['halves'][0]['fields'][1]['means'].startswith('NE'))
        self.assertTrue(enc['halves'][0]['fields'][1]['use'].startswith('COND EVAL'))

    def test_hand_encoding_examples(self):
        self.check(0x23A5, 0, 'MOVS Rd, #imm8', ['00100  | 011 | 10100101', 'opcode | Rd  | imm8'])
        self.check(0x68CA, 0, 'LDR Rt, [Rn, #imm5*4]', ['01101  | 00011 | 001 | 010', 'opcode | imm5  | Rn  | Rt'])

    def test_literal_ldr(self):          # A6.7.27 T1: 01001 Rt imm8; address = Align(PC+4, 4) + imm8*4
        self.check(0x4801, 0, 'LDR Rt, [PC, #imm8*4]', ['01001  | 000 | 00000001', 'opcode | Rt  | imm8'],
                   'address = Align(PC + 4, 4) + imm8 × 4 = Align(0x10000102 + 4, 4) + 4'
                   ' = 0x10000104 + 4 = 0x10000108 (Align rounds down to a multiple of 4)', 0x10000102)
        self.check(0x4801, 0, 'LDR Rt, [PC, #imm8*4]', ['01001  | 000 | 00000001', 'opcode | Rt  | imm8'],
                   'address = Align(PC + 4, 4) + imm8 × 4 = Align(PC + 4, 4) + 4'
                   ' (Align rounds down to a multiple of 4)')

    def test_bl(self):                   # A6.7.13 T1: 11110 S imm10 / 11 J1 1 J2 imm11
        self.check(0xF000, 0xF806, 'BL label',
                   ['11110  | 0 | 0000000000', 'opcode | S | imm10',
                    '11    | 1  | 1     | 1  | 00000000110', 'fixed | J1 | fixed | J2 | imm11'],
                   'I1 = NOT(J1 XOR S) = 0, I2 = NOT(J2 XOR S) = 0; offset = SignExtend(S:I1:I2:imm10:imm11:0) = 12'
                   ' → target = (0x00002000 + 4) + offset = 0x00002010', 0x2000)

    def test_bx_lr(self):                # 010001 11 0 Rm 000, BX LR = 0x4770
        enc = self.check(0x4770, 0, 'BX Rm', ['010001110 | 1110 | 000', 'opcode    | Rm   | fixed'])
        self.assertEqual(enc['halves'][0]['fields'][1]['means'], 'LR')

    def test_shift_and_movs(self):       # A6.7.35 T1: 00000 imm5 Rm Rd; imm5 = 0 is MOVS Rd, Rm
        self.check(0x00C8, 0, 'LSLS Rd, Rm, #imm5', ['00000  | 00011 | 001 | 000', 'opcode | imm5  | Rm  | Rd'])
        self.check(0x0010, 0, 'MOVS Rd, Rm (LSLS #0)', ['00000  | 00000 | 010 | 000', 'opcode | imm5  | Rm  | Rd'])
        enc = encoding.split(0x0808)      # LSRS r0, r1, #32
        self.assertIn('shift by 32', enc['halves'][0]['fields'][1]['means'])

    def test_high_registers_and_lists(self):
        # A6.7.3 T2 ADD: 01000100 DN Rm Rdn; ADD R8, R1 = 0x4488
        enc = self.check(0x4488, 0, 'ADD Rdn, Rm', ['01000100 | 1  | 0001 | 000', 'opcode   | DN | Rm   | Rdn'])
        self.assertEqual(enc['halves'][0]['fields'][3]['means'], 'DN:Rdn = 1000 = R8')
        # A6.7.50 T1 PUSH: 1011010 M register_list
        enc = self.check(0xB590, 0, 'PUSH {list}', ['1011010 | 1 | 10010000', 'opcode  | M | register_list'])
        self.assertEqual(enc['halves'][0]['fields'][2]['means'], '{R4, R7}')
        # A6.7.18 T1 CMP (register): 0100001010 Rm Rn
        self.check(0x4288, 0, 'CMP Rn, Rm', ['010000 | 1010 | 001 | 000', 'opcode | op   | Rm  | Rn'])

    def test_system(self):               # A6.7.40 MRS: 11110011111(0)(1)(1)(1)(1) / 10(0)0 Rd SYSm
        self.check(0xF3EF, 0x8508, 'MRS Rd, spec_reg',
                   ['1111001111101111', 'opcode', '1000  | 0101 | 00001000', 'fixed | Rd   | SYSm'])
        self.check(0xB672, 0, 'CPSID i', ['10110110011 | 1  | 0010', 'opcode      | im | fixed'])
        self.assertTrue(encoding.split(0xB100)['undefined'])      # CBZ is ARMv7-M only
        self.assertTrue(encoding.split(0xE800, 0)['undefined'])


class LinkedToTheMachineTest(unittest.TestCase):
    """Every "used by" a field claims is what the core's control signals do."""

    def run_program(self, path, keys=()):
        w = Walkthrough(path, limit=3000, keys=list(keys))
        c = w.core
        seen = set()
        for pc, pre, cycles in w._instructions(False):
            if cycles[-1].get('also') or cycles[-1].get('entry'):
                continue        # core 0 ran more inside core 1's LDM/POP: IR is a later instruction's
            dp = cycles[-1]['post']['datapath']
            ir, ir2 = dp['IR'], dp['IR2']
            sig = [s for cy in cycles if not is_exception_state(cy['info']['state'])
                   for s in cy['info']['signals']]
            enc = encoding.split(ir, ir2, pc)
            where = f"{os.path.basename(path)} {pc:08X} {w.prog.asm_map.get(pc)}"
            self.check(enc, ir, ir2, sig, where)
            if enc['format'] == 'LDR Rt, [PC, #imm8*4]':    # the note's address is the one MAR gets
                addr = int(re.search(r'= 0x([0-9A-F]{8}) \(Align', enc['note']).group(1), 16)
                self.assertEqual(addr, dp['MAR'], where)
            seen.add(enc['format'])
        self.assertFalse(w.stopped.startswith('The CPU stopped'), w.stopped)
        return seen

    def check(self, enc, ir, ir2, sig, where):
        fmt = enc['format']
        mn = fmt.split()[0]
        fields = [f for h in enc['halves'] for f in h['fields']]
        named = {}
        for f in fields:
            u = f['use']
            if f['name'] in REG_FIELDS:
                reg = f['means'].split(' = ')[-1]
                named[reg] = True
                for port in ('DR', 'SR1', 'SR2'):
                    if u.startswith(port) or (port == 'DR' and 'DR (written)' in u):
                        ok = f"{port}={reg}" in sig or (port == 'SR1' and f"SR={reg}" in sig)
                        self.assertTrue(ok, (where, f['name'], port, reg, sig))
            if "SR2MUX's IMM" in u:
                self.assertIn('SR2MUX=IMM', sig, where)
                k = encoding._scale(fmt.replace(', ', ','), 'imm7' if f['name'] == 'imm7' else f['name'])
                want = f['value'] * k
                if mn in ('LSRS', 'ASRS') and f['value'] == 0:
                    want = 32
                self.assertEqual(ImmExtract.alu_immediate(ir), want, (where, f['name']))
            if u.startswith('IMM / OFFSET, then ADDR2MUX'):
                a2 = [s[9:] for s in sig if s.startswith('ADDR2MUX=') and 'IR' in s]
                self.assertTrue(a2, (where, sig))
                k = encoding._scale(fmt.replace(', ', ','), f['name'])
                self.assertEqual(ImmExtract.offset(a2[0], ir, ir2), f['value'] * k, (where, f['name']))
            if u.startswith('IMM / OFFSET (sign-extended'):
                if 'ADDR2MUX=SEXT(offset)x2' in sig:          # not on a branch not taken
                    off = int(re.search(r'offset = SignExtend\([^)]*\) = (-?\d+)', enc['note']).group(1))
                    self.assertEqual(ImmExtract.offset('SEXT(offset)x2', ir, ir2), off & 0xFFFFFFFF, where)
            if u.startswith('COND EVAL'):
                self.assertEqual(mn, 'B<cond>', where)
            if f['name'] == 'op':
                self.assertIn('ALUK=' + ALUK[mn], sig, where)
            if f['name'] == 'register_list':
                for r in f['means'].strip('{}').split(', '):
                    named[r] = True
        # every register a port selects comes from a field (or is implied: SP, LR, PC)
        for s in sig:
            m = re.match(r'(DR|SR1|SR2|SR)=(\w+)$', s)
            if m and m.group(2) not in ('SP', 'LR', 'PC'):
                self.assertIn(m.group(2), named, (where, s))

    def test_examples_and_coverage(self):
        seen = set()
        for path in PROGRAMS:
            seen |= self.run_program(path, b'ab\r' * 4)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, 'rest.s')
        with open(p, 'w') as f:
            f.write(REST)
        seen |= self.run_program(p)
        for fmt in ('ADD Rdn, Rm', 'CMP Rn, Rm (high)', 'MOV PC, Rm', 'ADD PC, Rm', 'ADD SP, Rm',
                    'ADD Rdm, SP, Rdm', 'LDR Rt, [SP, #imm8*4]', 'STRH Rt, [Rn, Rm]', 'MRS Rd, spec_reg',
                    'MSR spec_reg, Rn', 'DSB SY', 'CPSID i', 'WFI', 'BL label', 'B<cond> label', 'LDM Rn{!}, {list}'):
            self.assertIn(fmt, seen)


if __name__ == '__main__':
    unittest.main()
