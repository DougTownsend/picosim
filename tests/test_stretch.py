"""@ Stretch: optimization goals for auto-checked challenges
(picosim/challenge.py): parsing, own-code counts (never the OS), scored only
after every Expect line passed on a normal halt, runs that read input not
scored, the thresholds in examples/03_count_loop.s, and the terminal's
check command."""

import contextlib
import io
import os
import re
import shutil
import tempfile
import unittest

from picosim import challenge, sim
from picosim.loader import load_program
from picosim.memmap import in_os

try:
    from tests.test_friction import server, drive
except ImportError:
    from test_friction import server, drive

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
COUNT = os.path.join(EX, '03_count_loop.s')
HEAD = "\t.syntax unified\n\t.cpu cortex-m0plus\n\t.thumb\n"

# Ways to print 123456789 for 03's challenge (the body after the header).
INTENDED = None          # 03 itself with cmp r4, #10: the challenge's answer
TIGHT = HEAD + """main:
\tpush {r4, lr}
\tmovs r4, #'1'
loop:
\tmovs r0, r4
\tbl putchar
\tadds r4, #1
\tcmp r4, #':'
\tbne loop
\tmovs r0, #10
\tbl putchar
\tmovs r0, #0
\tpop {r4, pc}
"""
STRAIGHT = HEAD + "main:\n\tpush {r7, lr}\n" + ''.join(
    f"\tmovs r0, #'{d}'\n\tbl putchar\n" for d in '123456789') + \
    "\tmovs r0, #10\n\tbl putchar\n\tmovs r0, #0\n\tpop {r7, pc}\n"
UNROLL3 = HEAD + """main:
\tpush {r4, lr}
\tmovs r4, #'1'
loop:
\tmovs r0, r4
\tbl putchar
\tadds r4, #1
\tmovs r0, r4
\tbl putchar
\tadds r4, #1
\tmovs r0, r4
\tbl putchar
\tadds r4, #1
\tcmp r4, #':'
\tbne loop
\tmovs r0, #10
\tbl putchar
\tmovs r0, #0
\tpop {r4, pc}
"""


def header():
    """03's header comment (Title ... Stretch lines), without its code."""
    with open(COUNT) as f:
        src = f.read()
    return src[:src.index('\t.syntax') if '\t.syntax' in src else src.index('        .syntax')]


def intended():
    with open(COUNT) as f:
        return f.read().replace('cmp     r4, #6 ', 'cmp     r4, #10')


class _Files(unittest.TestCase):
    def write(self, body, name='c.s'):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        p = os.path.join(d, name)
        with open(p, 'w') as f:
            f.write(body)
        return p

    def finish(self, s):
        s.cmd_run({'cps': 0})
        drive(s, 5000)
        s._send_state_now()
        return s.out[-1]

    def stretch_of(self, body, **options):
        return self.finish(server(self.write(body), **options))['stretch']


class ParseTest(unittest.TestCase):
    def test_four_kinds(self):
        c = challenge.parse('@ Expect: R0 = 1\n@ Stretch: instructions <= 51\n'
                            '@ Stretch: size <= 40 bytes\n@ Stretch: datapath cycles <= 400\n'
                            '@ Stretch: Pico cycles ≤ 110\n')
        self.assertEqual([g for _, g in c['stretch']],
                         [('instructions', 51), ('size', 40), ('datapath cycles', 400),
                          ('pico cycles', 110)])
        self.assertEqual(challenge.parse('@ Expect: R0 = 1\n')['stretch'], [])

    def test_bare_cycles_names_both_kinds(self):
        with self.assertRaises(challenge.ChallengeError) as e:
            challenge.parse('@ Expect: R0 = 1\n@ Stretch: cycles <= 100\n')
        self.assertIn('datapath cycles', str(e.exception))
        self.assertIn('Pico cycles', str(e.exception))

    def test_bad_goals(self):
        for bad in ('instructions < 50', 'instructions = 50', 'speed <= 3', 'size <= -1',
                    'pico cycles <= 9 bytes', 'instructions <= 51 and size <= 40'):
            with self.assertRaises(challenge.ChallengeError, msg=bad):
                challenge.parse(f'@ Expect: R0 = 1\n@ Stretch: {bad}\n')

    def test_stretch_needs_an_expect_line(self):
        with self.assertRaisesRegex(challenge.ChallengeError, 'Expect'):
            challenge.parse('@ Stretch: size <= 40\n')

    def test_only_the_header_is_read(self):
        c = challenge.parse('@ Expect: R0 = 1\n\tmovs r0, #1\n@ Stretch: size <= 4\n')
        self.assertEqual(c['stretch'], [])


class OwnCodeTest(unittest.TestCase):
    def test_the_os_is_never_counted(self):
        prog = load_program(COUNT)
        c = prog.cpu._core
        with contextlib.redirect_stdout(io.StringIO()):     # putchar prints
            while not c.halted:
                prog.cpu.step()
        prof = c.profile()
        m = challenge.measure(prof, challenge.code_bytes(prog.sections))
        os_insns = sum(e['execs'] for e in prof if in_os(e['addr']))
        # docs/lab-timing-accuracy.md: 52 run, 36 of them the program's own
        self.assertEqual((c.steps, os_insns, m['instructions']), (52, 16, 36))
        self.assertLess(m['datapath cycles'], c.cycles)
        self.assertLess(m['pico cycles'], c.m0_cycles)
        self.assertEqual(m['pico untimed'], 0)           # svc #2 is the OS's, not counted
        self.assertEqual(m['size'], 28)                  # 12 instructions, two of them bl
        self.assertIsNone(m['input'])
        # the whole run's counts are the own code's plus the OS's
        from picosim import timing
        whole = timing.summarize(prof)['machines']
        osm = timing.summarize([e for e in prof if in_os(e['addr'])])['machines']
        self.assertEqual(whole['multicycle']['cycles'], c.cycles)
        self.assertEqual(whole['m0plus']['cycles'], c.m0_cycles)
        self.assertEqual(m['datapath cycles'] + osm['multicycle']['cycles'], c.cycles)
        self.assertEqual(m['pico cycles'] + osm['m0plus']['cycles'], c.m0_cycles)

    def test_size_is_the_text_section_with_its_literal_pool(self):
        self.assertEqual(challenge.code_bytes({'text': (0x10000100, 0x1000011C)}), 28)
        self.assertEqual(challenge.code_bytes({}), 0)
        prog = load_program(os.path.join(EX, '04_memory.s'))
        lo, hi = prog.sections['text']
        pool = [a for a, t in prog.asm_map.items() if lo <= a < hi and t.startswith('.')]
        self.assertTrue(pool)                            # ldr r0, =numbers has one
        self.assertEqual(challenge.code_bytes(prog.sections), hi - lo)


class ScoringTest(_Files):
    def test_listed_before_the_run_and_unscored_until_expect_passes(self):
        s = server(COUNT)
        prog = next(m for m in s.out if m['type'] == 'program')
        self.assertEqual(prog['challenge']['stretch'], ['instructions <= 51', 'size <= 28'])
        s._send_state_now()
        st = s.out[-1]['stretch']
        self.assertEqual(st['state'], 'waiting')
        self.assertEqual([g['ok'] for g in st['goals']], [None, None])
        st = self.finish(s)['stretch']                   # the stock example prints 12345
        self.assertEqual(st['state'], 'expect')
        self.assertEqual([g['ok'] for g in st['goals']], [None, None])
        self.assertIn('not scored yet', st['goals'][0]['line'])

    def test_03_thresholds(self):
        h = header()
        cases = {'intended': (intended(), 60, 28, [False, True]),
                 'tight loop': (h + TIGHT, 51, 26, [True, True]),
                 'straight line': (h + STRAIGHT, 23, 66, [True, False]),
                 'unrolled by 3': (h + UNROLL3, 39, 42, [True, False])}
        for name, (src, insns, size, oks) in cases.items():
            with self.subTest(name):
                out = self.finish(server(self.write(src)))
                self.assertTrue(all(c['ok'] for c in out['checks']), out['checks'])
                st = out['stretch']
                self.assertEqual(st['state'], 'scored')
                self.assertEqual([g['ok'] for g in st['goals']], oks)
                self.assertEqual(st['head'], f'Done ✓ — {insns} of your own instructions, '
                                             f'{size} bytes of code.')
                self.assertIn(f'{insns} of your own instructions ran', st['goals'][0]['line'])
                self.assertIn(f'your code is {size} bytes', st['goals'][1]['line'])

    def test_same_count_at_every_level(self):
        h = header()
        want = None
        for options in ({}, {'skip_boot': True, 'step_over_os': True}):
            st = self.stretch_of(h + TIGHT, **options)
            got = [g['line'] for g in st['goals']]
            want = want or got
            self.assertEqual(got, want)
        s = server(self.write(h + TIGHT))                # Level 3: one clock cycle at a time
        while not s.core.halted:
            s.cmd_step_cycle({})
        s._send_state_now()
        self.assertEqual([g['line'] for g in s.out[-1]['stretch']['goals']], want)

    def test_cycle_goals(self):
        src = ('@ Expect: output "123456789\\n"\n@ Stretch: datapath cycles <= 335\n'
               '@ Stretch: Pico cycles <= 84\n' + TIGHT)
        st = self.stretch_of(src)
        self.assertEqual([g['ok'] for g in st['goals']], [True, False])
        self.assertIn('335 datapath cycles', st['goals'][0]['line'])
        self.assertIn('85 Pico cycles (1 over)', st['goals'][1]['line'])
        notes = ' '.join(st['notes'])
        self.assertIn('Table 81', notes)
        self.assertIn('OS calls not counted', notes)
        self.assertIn('Testing', notes)

    def test_step_back_unscores(self):
        s = server(self.write(header() + TIGHT))
        self.assertEqual(self.finish(s)['stretch']['state'], 'scored')
        s.cmd_step_back({})
        s._send_state_now()
        self.assertEqual(s.out[-1]['stretch']['state'], 'waiting')

    def test_a_fault_is_not_scored(self):
        src = ('@ Expect: output "A"\n@ Stretch: instructions <= 99\n' + HEAD +
               "main:\n\tmovs r0, #'A'\n\tbl putchar\n\tmovs r0, #1\n\tldr r1, [r0]\n\tbx lr\n")
        out = self.finish(server(self.write(src)))
        self.assertIsNone(out['checks'])
        self.assertEqual(out['stretch']['state'], 'waiting')


class InputTest(_Files):
    ECHO = ('@ Expect: output "a"\n@ Stretch: instructions <= 99\n' + HEAD +
            "main:\n\tpush {r4, lr}\n\tbl getchar\n\tbl putchar\n\tmovs r0, #0\n\tpop {r4, pc}\n")
    GPIO = ('@ Expect: R0 = 0\n@ Stretch: instructions <= 99\n' + HEAD +
            "main:\n\tldr r1, =0xD0000004\n\tldr r0, [r1]\n\tmovs r0, #0\n\tbx lr\n")

    def test_getchar_is_not_scored(self):
        s = server(self.write(self.ECHO))
        s.cmd_console_input({'text': 'a'})
        out = self.finish(s)
        self.assertTrue(all(c['ok'] for c in out['checks']))
        st = out['stretch']
        self.assertEqual(st['state'], 'input')
        self.assertEqual(st['head'], "Stretch goals don't apply: this program read input, "
                                     "so its count changes from run to run.")
        self.assertIn('getchar', st['goals'][0]['line'])
        self.assertEqual([g['ok'] for g in st['goals']], [None])

    def test_a_gpio_input_read_is_not_scored(self):
        out = self.finish(server(self.write(self.GPIO)))
        self.assertTrue(all(c['ok'] for c in out['checks']))
        self.assertEqual(out['stretch']['state'], 'input')
        self.assertIn('GPIO input', out['stretch']['goals'][0]['line'])

    def test_gpio_outputs_alone_are_scored(self):
        src = ('@ Expect: R0 = 0\n@ Stretch: instructions <= 99\n' + HEAD +
               "main:\n\tldr r1, =0xD0000010\n\tldr r0, [r1]\n\tldr r1, =0x4000C008\n"
               "\tldr r0, [r1]\n\tmovs r0, #0\n\tbx lr\n")        # GPIO_OUT, RESET_DONE
        self.assertEqual(self.stretch_of(src)['state'], 'scored')


class CheckCommandTest(_Files):
    @staticmethod
    def said(fn, *a):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fn(*a)
        return out.getvalue()

    def test_terminal_check(self):
        s = sim.Session(load_program(self.write(header() + STRAIGHT)))
        self.said(s.execute)
        out = self.said(s.check)
        self.assertIn('Challenge passed.', out)
        self.assertIn('Done ✓ — 23 of your own instructions, 66 bytes of code.', out)
        self.assertIn('✓ Stretch: 51 or fewer instructions: 23 of your own instructions ran.', out)
        self.assertIn('✗ Stretch: 28 bytes of code or fewer: your code is 66 bytes (38 over).', out)
        self.assertIn('bl putchar is one of your instructions', out)

    def test_terminal_check_before_expect_passes(self):
        s = sim.Session(load_program(COUNT))
        self.said(s.execute)
        out = self.said(s.check)
        self.assertIn('FAIL', out)
        self.assertIn('Stretch goals, scored once the challenge passes', out)
        self.assertNotIn('✓ Stretch', out)

    def test_terminal_check_after_a_fault(self):
        src = ('@ Expect: output "A"\n@ Stretch: instructions <= 99\n' + HEAD +
               "main:\n\tmovs r0, #'A'\n\tbl putchar\n\tmovs r0, #1\n\tldr r1, [r0]\n\tbx lr\n")
        s = sim.Session(load_program(self.write(src)))
        self.said(s.execute)
        out = self.said(s.check)
        # a faulted run is not checked at all, as in the GUI (review panel S2)
        self.assertIn('Not checked: the program stopped with an error', out)
        self.assertNotIn('Challenge passed', out)
        self.assertNotIn('Done ✓', out)


if __name__ == '__main__':
    unittest.main()
