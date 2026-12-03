"""Regression tests for the 2026-11-29 review items in the walkthrough,
challenges and assembler hints (docs/internal/review-findings-2026-11-29.md):
A9, B8, D3, D4, E6, E8 and the hex-first Expect result of C18."""

import os
import shutil
import tempfile
import unittest

from picosim import challenge, errors, walkthrough
from picosim.walkthrough import Walkthrough, flags_written

HEAD = "\t.syntax unified\n\t.cpu cortex-m0plus\n\t.thumb\n\t.text\n\t.global main\n\t.thumb_func\n"
PROG = HEAD + """main:
    push {r7, lr}
    movs r0, #5
    lsls r1, r0, #2
    cmp r0, #5
    beq 1f
    movs r3, #1
1:  bne 2f
    movs r3, #2
2:  ldr r4, =0x12345678
    bl f
    movs r0, #0
    pop {r7, pc}
    .thumb_func
f:  tst r0, r0
    bx lr
"""


class ChallengeValues(unittest.TestCase):
    """A9: values that do not fit a register are refused; output with \\r\\n can pass."""

    def test_too_big_for_a_register(self):
        for text in ('R0 = 0x100000000', 'R0 = 4294967296', 'R1 = -2147483649'):
            with self.assertRaises(challenge.ChallengeError) as e:
                challenge.parse(f'@ Expect: {text}\n')
            self.assertIn('a register holds 32 bits', str(e.exception))
        for text, want in (('R0 = 0xFFFFFFFF', 0xFFFFFFFF), ('R0 = -1', 0xFFFFFFFF),
                           ('R0 = -2147483648', 0x80000000), ("R0 = 'A'", 65)):
            self.assertEqual(challenge.parse(f'@ Expect: {text}\n')['checks'][0][1], ('reg', 0, want))

    def test_0x100000000_does_not_pass_on_zero(self):
        with self.assertRaises(challenge.ChallengeError):
            challenge.parse('@ Expect: R0 = 0x100000000\n')

    def test_output_with_cr_lf_can_pass(self):
        c = challenge.parse('@ Expect: output "A\\r\\n"\n')
        for printed in ('A\r\n', 'A\n', 'A\r'):
            self.assertTrue(challenge.run(c, [0] * 16, printed)[0]['ok'], printed)
        self.assertFalse(challenge.run(c, [0] * 16, 'B\n')[0]['ok'])

    def test_hex_expect_shows_hex_first(self):
        c = challenge.parse('@ Expect: R0 = 0x48\n@ Expect: R1 = 72\n@ Expect: R2 = 0xFFFFFFFE\n')
        regs = [0] * 16
        regs[0], regs[1], regs[2] = 0x49, 0x49, 0xFFFFFFFF
        r = challenge.run(c, regs, '')
        self.assertEqual(r[0]['got'], 'R0 = 0x49 (73)')
        self.assertEqual(r[1]['got'], 'R1 = 73 (0x49)')
        self.assertEqual(r[2]['got'], 'R2 = 0xFFFFFFFF (-1)')


class StretchWords(unittest.TestCase):
    """E6: no "Expect line" in the student's strip; plain notes for Level 1."""

    def test_head_and_basic_notes(self):
        c = challenge.parse('@ Expect: R0 = 1\n@ Stretch: size <= 28\n@ Stretch: instructions <= 9\n')
        st = challenge.stretch(c, None)
        self.assertNotIn('Expect line', st['head'])
        self.assertIn('once the challenge passes', st['head'])
        self.assertEqual(len(st['basic_notes']), len(st['notes']))
        basic = ' '.join(st['basic_notes'])
        for word in ('.text', 'literal pool', 'Table 81'):
            self.assertNotIn(word, basic)
        self.assertIn('bl putchar is one of your instructions', basic)


class AssemblerHints(unittest.TestCase):
    """E8: the one-register adds takes 0 to 255, the two-register one 0 to 7."""

    def test_adds_ranges(self):
        two = errors.hint_for('immediate value out of range', 'adds r0, r1, #9')
        self.assertIn('only 0 to 7', two)
        one = errors.hint_for('immediate value out of range', 'adds r0, #300')
        self.assertIn('0 to 255', one)
        self.assertNotIn('0 to 7', one)
        same = errors.hint_for('immediate value out of range', 'subs r2, r2, #300   @ big')
        self.assertNotIn('0 to 7', same)
        movs = errors.hint_for('invalid immediate: 300 is out of range', 'movs r0, #300')
        self.assertIn('movs and cmp take 0 to 255', movs)
        self.assertNotIn('two-register', movs)

    def test_bad_instruction_has_a_hint(self):
        self.assertIn('check the spelling', errors.hint_for("bad instruction `frobnicate r0'", 'frobnicate r0'))


class FlagsWritten(unittest.TestCase):
    """D4: only the flags an instruction writes."""

    def test_sets(self):
        for text, want in (('movs r0, #5', 'NZ'), ('movs r0, r1', 'NZ'), ('lsls r1, r0, #2', 'NZC'),
                           ('lsls r1, r0, #0', 'NZ'), ('lsrs r1, r0, #0', 'NZC'), ('adds r0, r1, r2', 'NZCV'),
                           ('cmp r0, #5', 'NZCV'), ('tst r0, r0', 'NZ'), ('ands r0, r1', 'NZ'),
                           ('muls r0, r1, r0', 'NZ'), ('mov r5, r4', ''), ('ldr r0, [r1]', '')):
            self.assertEqual(flags_written(text), want, text)
        regs = [0] * 16
        self.assertEqual(flags_written('lsls r0, r1', regs), 'NZ')        # shift by R1 = 0
        regs[1] = 3
        self.assertEqual(flags_written('lsls r0, r1', regs), 'NZC')


@unittest.skipUnless(shutil.which('arm-none-eabi-gcc'), 'needs the ARM toolchain')
class WalkthroughText(unittest.TestCase):
    """D3, D4 and B8 on a small program."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.path = os.path.join(cls.dir, 'walk.s')
        with open(cls.path, 'w') as f:
            f.write(PROG)
        cls.steps = {}
        for s in Walkthrough(cls.path).steps():
            cls.steps.setdefault(s['text'].split()[0], s)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def cycle(self, mn, state, n=0):
        return [c for c in self.steps[mn]['cycles'] if c['info']['state'] == state][n]

    def test_fetch_is_this_instruction(self):
        what = self.cycle('movs', 'FETCH_ADDR')['what']
        self.assertIn('this instruction', what)
        self.assertNotIn('next instruction', what)

    def test_operands_only_the_latches_loaded(self):
        self.assertIn('only B', self.cycle('movs', 'FETCH_OPERANDS')['what'])
        self.assertNotIn('A and B', self.cycle('movs', 'FETCH_OPERANDS')['what'])
        bx = self.cycle('bx', 'FETCH_OPERANDS')['what']
        self.assertIn('LR is read into', bx)
        self.assertIn('only A', bx)
        self.assertNotIn('only', self.cycle('lsls', 'FETCH_OPERANDS')['what'])

    def test_branch_pc_text(self):
        self.assertIn('is taken', self.cycle('beq', 'EXECUTE_PC')['what'])
        untaken = self.cycle('bne', 'EXECUTE_PC')['what']
        self.assertIn('not taken', untaken)
        bl = self.cycle('bl', 'EXECUTE_PC')['what']
        self.assertNotIn('not taken', bl)
        self.assertIn('branch target', bl)

    def test_compare_keeps_no_result(self):
        cmp = self.cycle('cmp', 'EXECUTE_COMMIT')
        self.assertIn('no register is written', cmp['what'])
        self.assertNotIn('committed', cmp['text'])
        tst = self.cycle('tst', 'EXECUTE_COMMIT')
        self.assertIn('the N Z flags (LD.CC)', tst['text'])
        self.assertIn('already held these values', tst['text'])
        self.assertIn('written to R0', self.cycle('movs', 'EXECUTE_COMMIT')['what'])

    def test_flags_only_those_written(self):
        movs = self.steps['movs']['summary']
        self.assertIn('Flags N Z = ', movs)
        self.assertIn('C and V are kept', movs)
        self.assertNotIn('unchanged', movs)
        self.assertIn('Flags N Z C = ', self.steps['lsls']['summary'])
        self.assertIn('the N Z C flags (LD.CC)', self.cycle('lsls', 'EXECUTE_COMMIT')['text'])
        self.assertIn('N Z = ', self.steps['tst']['summary'])
        self.assertIn('N Z C V = ', self.steps['cmp']['summary'])

    def test_pipeline_first_fetch_marked(self):
        w, gen = walkthrough.compact_steps(Walkthrough(self.path).prog, pipe=True, limit=3)
        steps = list(gen)
        first = steps[0]['cycles']
        self.assertTrue(first[0].get('first_fetch'))
        self.assertFalse(any(c.get('first_fetch') for c in first[1:]))
        self.assertFalse(any(c.get('first_fetch') for s in steps[1:] for c in s['cycles']))
        full = walkthrough.compact(walkthrough.build_pipeline(self.path, limit=3))
        self.assertTrue(full['steps'][0]['cycles'][0].get('first_fetch'))


if __name__ == '__main__':
    unittest.main()
