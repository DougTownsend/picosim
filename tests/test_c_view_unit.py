"""Direct unit tests for picosim/cview.py that need no compiler: the -O
level choice, the DWARF location words (_expr_where), where_at, and CMap
built from hand-made line ranges.  tests/test_c_view.py covers the whole
path with arm-none-eabi-gcc."""

import os
import unittest

from picosim import cview
from picosim.cview import CMap, _expr_where, where_at


class OptLevelTest(unittest.TestCase):
    def setUp(self):
        self.saved = dict(cview._chosen)

    def tearDown(self):
        cview._chosen.clear()
        cview._chosen.update(self.saved)

    def test_is_c(self):
        self.assertTrue(cview.is_c('x.c'))
        self.assertTrue(cview.is_c('X.C'))
        for p in ('x.s', 'x.cpp', 'x.c.s', None, 3):
            self.assertFalse(cview.is_c(p), p)

    def test_include_dir_holds_the_header(self):
        self.assertTrue(os.path.isfile(os.path.join(cview.include_dir(), 'picosim.h')))

    def test_normalise_opt(self):
        for given, want in (('O2', 'O2'), ('-O2', 'O2'), ('o2', 'O2'), (' -og ', 'Og'), ('-O0', 'O0')):
            self.assertEqual(cview.normalise_opt(given), want, given)
        for bad in ('O3', '-Os', '', None, 'fast'):
            with self.assertRaises(ValueError):
                cview.normalise_opt(bad)

    def test_choice_is_per_file_and_defaults_to_og(self):
        self.assertEqual(cview.opt_level('/tmp/never_chosen.c'), cview.DEFAULT_OPT)
        self.assertEqual(cview.set_opt_level('/tmp/a.c', '-o2'), 'O2')
        self.assertEqual(cview.opt_level('/tmp/a.c'), 'O2')
        self.assertEqual(cview.opt_level('/tmp/b.c'), 'Og')
        self.assertEqual(cview.opt_level('/tmp/../tmp/a.c'), 'O2')        # same file, other spelling
        with self.assertRaises(ValueError):
            cview.set_opt_level('/tmp/a.c', 'O9')
        self.assertEqual(cview.opt_level('/tmp/a.c'), 'O2')

    def test_compile_flags(self):
        f = cview.compile_flags('og')
        self.assertEqual(f[-1], '-Og')
        for flag in ('-mcpu=cortex-m0plus', '-mthumb', '-ffreestanding', '-nostdlib', '-g'):
            self.assertIn(flag, f)

    def test_every_level_is_described(self):
        self.assertEqual(set(cview.OPT_ABOUT), set(cview.OPT_LEVELS))
        self.assertIn(cview.DEFAULT_OPT, cview.OPT_LEVELS)


class ExprWhereTest(unittest.TestCase):
    """Location expressions as raw DWARF bytes (DWARF 4, 32-bit)."""

    @classmethod
    def setUpClass(cls):
        from elftools.dwarf.structs import DWARFStructs
        cls.s = DWARFStructs(little_endian=True, dwarf_format=32, address_size=4)

    def at(self, expr, cfa=('sp', 16)):
        return _expr_where(expr, self.s, cfa)

    def test_register(self):
        self.assertEqual(self.at([0x50]), {'kind': 'register', 'reg': 'r0', 'text': 'in register R0'})
        self.assertEqual(self.at([0x57])['reg'], 'r7')
        self.assertEqual(self.at([0x5D])['reg'], 'sp')
        self.assertEqual(self.at([0x60])['kind'], 'computed')            # r16: not a core register

    def test_stack_slot_from_the_frame(self):
        w = self.at([0x91, 0x78])                                        # fbreg -8, CFA = sp + 16
        self.assertEqual((w['kind'], w['base'], w['offset']), ('stack', 'sp', 8))
        self.assertEqual(w['text'], 'on the stack at [sp, #8]')
        self.assertEqual(self.at([0x91, 0x70])['text'], 'on the stack at [sp]')   # fbreg -16

    def test_stack_slot_without_a_frame(self):
        self.assertEqual(self.at([0x91, 0x78], None)['text'], 'on the stack (8 bytes below the frame start)')
        self.assertEqual(self.at([0x91, 0x08], None)['text'], 'on the stack (8 bytes above the frame start)')
        self.assertEqual(self.at([0x91, 0x00], None)['text'], 'on the stack (at the frame start)')

    def test_global(self):
        w = self.at([0x03, 0x10, 0x00, 0x00, 0x20])
        self.assertEqual((w['kind'], w['addr'], w['text']), ('global', 0x20000010, 'in memory at 0x20000010'))

    def test_constants(self):
        self.assertEqual(self.at([0x35, 0x9F])['value'], 5)              # lit5, stack_value
        self.assertEqual(self.at([0x08, 200, 0x9F])['value'], 200)       # const1u 200
        self.assertEqual(self.at([0x08, 200, 0x9F])['text'], 'not stored: the compiler knows it is 200')

    def test_computed_from_a_register(self):
        self.assertEqual(self.at([0x71, 0x04, 0x9F])['text'], 'not stored: it is worked out as R1 + 4')
        self.assertEqual(self.at([0x71, 0x7C, 0x9F])['text'], 'not stored: it is worked out as R1 - 4')
        self.assertEqual(self.at([0x72, 0x00, 0x9F])['text'], 'not stored: it is worked out as R2')
        self.assertEqual(self.at([0x50, 0x51, 0x22, 0x9F])['text'],
                         'not stored: worked out from other registers when needed')

    def test_pieces_and_unknown(self):
        self.assertEqual(self.at([0x50, 0x93, 4, 0x51, 0x93, 4])['text'], 'split across several places')
        self.assertEqual(self.at([0xFF])['kind'], 'computed')


class WhereAtTest(unittest.TestCase):
    def test_fixed_place_is_returned_as_is(self):
        v = {'kind': 'stack', 'text': 'on the stack at [sp, #4]'}
        self.assertIs(where_at(v, 0x10000100), v)

    def test_ranges(self):
        r0 = {'from': 0x100, 'to': 0x108, 'kind': 'register', 'text': 'in register R4'}
        r1 = {'from': 0x10C, 'to': 0x110, 'kind': 'register', 'text': 'in register R0'}
        v = {'kind': 'ranges', 'ranges': [r0, r1]}
        self.assertIs(where_at(v, 0x100), r0)
        self.assertIs(where_at(v, 0x106), r0)
        self.assertIs(where_at(v, 0x10C), r1)
        for pc in (0x108, 0x10A, 0x110, 0xFE):                          # `to` is exclusive; gaps
            self.assertEqual(where_at(v, pc)['kind'], 'optimised away', hex(pc))


# A made-up 6-line C file and its build: line 3's instructions are in two
# places (line 4 between them); a literal pool word is not an instruction.
SRC = ['int main(void) {',
       '    int x = 1;',
       '    x = x + 2;',
       '    asm volatile ("nop");',
       '    return x;   // done',
       '}']
ASM = {0x100: 'push {r7, lr}', 0x102: 'movs r0, #1', 0x104: 'adds r0, #2',
       0x106: 'nop', 0x108: 'adds r0, #0', 0x10A: 'pop {r7, pc}', 0x10C: '.word 0x00000003'}
RANGES = [(0x100, 0x102, 1), (0x102, 0x104, 2), (0x104, 0x106, 3), (0x106, 0x108, 4),
          (0x108, 0x10A, 3), (0x10A, 0x110, 6)]


class CMapTest(unittest.TestCase):
    def cmap(self, opt='Og', o0=None, variables=()):
        return CMap('/x/main.c', SRC, RANGES, ASM,
                    {'opt': opt, 'version': 'gcc 1.0', 'flags': ['-mthumb', '-' + opt], 'gcc': '/usr/bin/gcc'},
                    o0, variables)

    def test_lines_and_addresses(self):
        m = self.cmap()
        self.assertEqual(m.lines, {1: [0x100], 2: [0x102], 3: [0x104, 0x108], 4: [0x106], 6: [0x10A]})
        self.assertEqual(m.line_at(0x108), 3)
        self.assertIsNone(m.line_at(0x10C))                              # the literal pool
        self.assertIsNone(m.line_at(0x200))

    def test_runs_split_where_other_lines_come_between(self):
        m = self.cmap()
        self.assertEqual(m.runs[3], [[0x104, 0x104], [0x108, 0x108]])
        self.assertEqual(m.runs[1], [[0x100, 0x100]])

    def test_consecutive_instructions_make_one_run(self):
        m = CMap('/x/a.c', ['a', 'b'], [(0x100, 0x106, 1), (0x106, 0x108, 2)],
                 {0x100: 'movs r0, #1', 0x102: 'movs r1, #2', 0x104: 'adds r0, r1', 0x106: 'bx lr'})
        self.assertEqual(m.runs[1], [[0x100, 0x104]])
        self.assertEqual(m.notes, [])
        self.assertFalse(m.fuzzy)

    def test_inline_asm_lines(self):
        m = self.cmap()
        self.assertEqual(m.inline_asm, {4})
        m = CMap('/x/a.c', ['// asm("nop") is in a comment', '__asm__ ("nop");', 'int asmx = 1;'], [], {})
        self.assertEqual(m.inline_asm, {2})

    def test_notes(self):
        m = self.cmap(o0={1, 2, 3, 4, 5, 6, 99})
        kinds = [(n['kind'], n['line']) for n in m.notes]
        self.assertEqual(kinds, [('inline_asm', 4), ('split', 3), ('merged', 5)])  # 99: past the end
        self.assertEqual(m.notes[1]['places'], 2)
        self.assertIn('-Og', m.notes[2]['text'])

    def test_fuzzy(self):
        self.assertTrue(self.cmap('O2').fuzzy)                           # line 3 is split
        self.assertFalse(self.cmap('O0').fuzzy)                          # never at -O0
        clean = CMap('/x/a.c', ['a'], [(0x100, 0x102, 1)], {0x100: 'bx lr'}, {'opt': 'O2'}, set())
        self.assertFalse(clean.fuzzy)

    def test_to_json(self):
        j = self.cmap(variables=[{'name': 'x'}]).to_json(ASM)
        self.assertEqual(j['path'], '/x/main.c')
        self.assertEqual(j['source'], SRC)
        g3 = next(g for g in j['groups'] if g['line'] == 3)
        self.assertEqual(g3['insns'], ['adds r0, #2', 'adds r0, #0'])
        self.assertEqual(g3['runs'], [[0x104, 0x104], [0x108, 0x108]])
        self.assertTrue(next(g for g in j['groups'] if g['line'] == 4)['inline_asm'])
        self.assertEqual(j['addr_line']['264'], 3)                       # 0x108, keyed as a string
        self.assertEqual([o['flag'] for o in j['opts']], ['-O0', '-Og', '-O2'])
        self.assertNotIn('gcc', j['compiler'])                           # the compiler's path stays local
        self.assertEqual(j['variables'], [{'name': 'x'}])
        self.assertIsNone(self.cmap().to_json()['groups'][0]['insns'])

    def test_listing(self):
        var = {'function': 'main', 'name': 'x', 'line': 2, 'text': 'in register R0'}
        text = self.cmap(variables=[var]).listing(ASM).split('\n')
        self.assertEqual(text[0], '; gcc 1.0: -mthumb -Og')
        self.assertIn('   3 |     x = x + 2;', text)
        i = text.index('   3 |     x = x + 2;')
        self.assertEqual(text[i + 1:i + 4], ['     |     00000104  adds r0, #2', '     |     ...',
                                             '     |     00000108  adds r0, #0'])
        self.assertIn('   4 |     asm volatile ("nop");      <- inline assembly', text)
        self.assertIn('   5 |     return x;   // done', text)
        self.assertEqual(text[-1], '; main: x (line 2) in register R0')
        self.assertTrue(any(t.startswith("; Line 3's instructions are in 2 places") for t in text))


if __name__ == '__main__':
    unittest.main()
