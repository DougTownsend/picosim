"""picosim --check (picosim/grade.py), hidden @ Case tests, and the CLI's
challenge results (review panel 2026-12-01: S2 and the grader findings)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
sys.path.insert(0, ROOT)

from picosim import challenge, grade, sim
from picosim.loader import load_program


def _good04(text):
    """Example 04 solved: a fifth number, 50, and five turns of the loop."""
    return (text.replace('movs    r3, #4 ', 'movs    r3, #5 ')
                .replace('.word   10, 20, 30, 40', '.word   10, 20, 30, 40, 50'))


def grade_read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


KEY_CASE = ('@ Case: other numbers\n@ Set: mem32[numbers + 8] = 7\n'
            '@ Expect: mem32[total] = 127\n@ Expect: R2 = 127\n')


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='picosim-grade-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        build = os.path.join(self.tmp, 'build')
        self.env = dict(os.environ, PICOSIM_BUILD_DIR=build)
        p = mock.patch.dict(os.environ, {'PICOSIM_BUILD_DIR': build})
        p.start()
        self.addCleanup(p.stop)
        with open(os.path.join(EX, '04_memory.s'), encoding='utf-8') as f:
            self.ex04 = f.read()

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path

    def cli(self, *args, inp=None):
        return subprocess.run([sys.executable, '-m', 'picosim.sim', *args], input=inp,
                              capture_output=True, timeout=120, env=self.env, cwd=self.tmp)

    def key(self):
        head = ''.join(l + '\n' for l in self.ex04.splitlines() if re.match(r'@ (Challenge|Expect):', l))
        return self.write('key.s', head + KEY_CASE)


class ParseCasesTest(unittest.TestCase):
    def test_case_set_input(self):
        ch = challenge.parse('@ Expect: R2 = 1\n' + KEY_CASE + '@ Case: typed\n@ Input: "ab\\n"\n'
                             '@ Set: R1 = 5\n@ Expect: R0 = 0\n')
        self.assertEqual(len(ch['checks']), 1)
        self.assertEqual([c['name'] for c in ch['cases']], ['other numbers', 'typed'])
        self.assertEqual(ch['cases'][0]['sets'][0][1], ('mem32', ('numbers', 8), 7))
        self.assertEqual(ch['cases'][1]['input'], b'ab\n')
        self.assertEqual(ch['cases'][1]['sets'][0][1], ('reg', 1, 5))

    def test_examples_have_no_cases(self):
        for name in sorted(os.listdir(EX)):
            if name.endswith('.s'):
                with open(os.path.join(EX, name), encoding='utf-8') as f:
                    ch = challenge.parse(f.read())
                self.assertEqual((ch or {}).get('cases', []), [], name)

    def test_errors(self):
        bad = {
            '@ Case: a\n@ Expect: R1 = 1\n': 'before its first',
            '@ Expect: R1 = 1\n@ Set: R1 = 2\n': 'put an @ Case line',
            '@ Expect: R1 = 1\n@ Case: x\n@ Set: flags Z = 1\n@ Expect: R1 = 1\n': 'a Set line',
            '@ Expect: R1 = 1\n@ Case: x\n@ Input: abc\n@ Expect: R1 = 1\n': 'in quotes',
            '@ Expect: R1 = 1\n@ Case: x\n': 'no Expect lines',
            '@ Expect: R1 = 1\n@ Case: x\n@ Set: LR = 0\n@ Expect: R1 = 1\n': 'cannot change SP or LR',
            '@ Expect: R1 = 1\n@ Case: x\n@ Set: banana\n@ Expect: R1 = 1\n': 'a Set line',
        }
        for text, words in bad.items():
            with self.assertRaises(challenge.ChallengeError, msg=text) as cm:
                challenge.parse(text)
            self.assertIn(words, str(cm.exception), text)


class GradeTest(_Tmp):
    def test_key_ignores_the_students_own_lines_and_runs_hidden_cases(self):
        good = self.write('good.s', _good04(self.ex04))
        cheat = self.write('cheat.s', _good04(self.ex04).replace(
            '        str     r2, [r1]', '        movs    r2, #150\n        str     r2, [r1]'))
        edited = self.write('edited.s', self.ex04.replace('mem32[total] = 150', 'mem32[total] = 100')
                            .replace('R2 = 150', 'R2 = 100'))
        key = challenge.parse(grade_read(self.key()))
        r = grade.grade_file(good, key)
        self.assertTrue(r['passed'], r)
        self.assertEqual([c['name'] for c in r['cases']], ['example', 'other numbers'])
        r = grade.grade_file(cheat, key)
        self.assertFalse(r['passed'])
        self.assertTrue(r['cases'][0]['passed'])          # the hard-coded answer fits the example...
        self.assertFalse(r['cases'][1]['passed'])         # ...but not other data
        self.assertTrue(grade.grade_file(edited)['passed'])            # its own (edited) lines pass
        self.assertFalse(grade.grade_file(edited, key)['passed'])      # the key's do not

    def test_fault_and_endless_loop_fail(self):
        fault = self.write('fault.s', '@ Expect: R3 = 1\n.syntax unified\n.thumb\n.global main\n'
                           '.thumb_func\nmain:\n  movs r3, #1\n  ldr r0, =0x20000001\n  ldr r0, [r0]\n'
                           '  bx lr\n')
        r = grade.grade_file(fault)
        self.assertFalse(r['passed'])
        self.assertEqual(r['cases'][0]['stopped'], 'fault')
        self.assertEqual(r['cases'][0]['results'], [])
        loop = self.write('loop.s', '@ Expect: R3 = 1\n.syntax unified\n.thumb\n.global main\n'
                          '.thumb_func\nmain:\n  movs r3, #1\n1: b 1b\n')
        r = grade.grade_file(loop, step_limit=100_000)
        self.assertEqual(r['cases'][0]['stopped'], 'limit')
        self.assertFalse(r['passed'])

    def test_input_case_feeds_getchar_quietly(self):
        src = grade_read(os.path.join(EX, '06_echo.s'))
        key = challenge.parse('@ Input: "okq"\n@ Expect: output "ok\\n"\n@ Case: typed\n'
                              '@ Input: "héq"\n@ Expect: output "hé\\n"\n')
        r = grade.grade_file(self.write('echo.s', src), key)
        self.assertTrue(r['passed'], r)

    def test_build_error_and_missing_challenge(self):
        r = grade.grade_file(self.write('bad.s', '@ Expect: R0 = 1\nmain: nonsense r0\n'))
        self.assertIn('does not build', r['error'])
        r = grade.grade_file(self.write('none.s', '.global main\nmain: bx lr\n'))
        self.assertIn('no challenge', r['error'])


class GradeEdgesTest(_Tmp):
    def test_late_key_lines_are_an_error(self):
        key = self.write('late.s', _good04(self.ex04) + '@ Case: late\n@ Expect: R2 = 1\n')
        with self.assertRaises(challenge.ChallengeError) as cm:
            grade.read_challenge(key, strict=True)
        self.assertIn('after the first instruction', str(cm.exception))

    def test_set_outside_sram_is_a_setup_failure(self):
        key = challenge.parse('@ Expect: R2 = 150\n@ Case: c\n@ Set: mem32[0x10000000] = 1\n'
                              '@ Expect: R2 = 150\n')
        r = grade.grade_file(self.write('good.s', _good04(self.ex04)), key)
        self.assertEqual(r['cases'][1]['stopped'], 'setup')
        self.assertFalse(r['passed'])

    def test_one_crashing_file_does_not_stop_the_batch(self):
        with mock.patch.object(grade, '_grade_file', side_effect=ZeroDivisionError('x')):
            r = grade.grade_file('any.s')
        self.assertIn('please report this', r['error'])

    def test_build_error_keeps_the_assembler_message(self):
        r = grade.grade_file(self.write('bad.s', '@ Expect: R0 = 1\n.global main\nmain:\n  bogus r0\n'))
        self.assertIn("bad.s:4: Error: bad instruction", r['error'])

    def test_own_svc_is_the_svcall_exception(self):
        # Stage 4: an SVC in the student's own code is the SVCall exception,
        # as on a Pico (only picosim's OS calls are host calls), so svc #1
        # is not "exit": with no isr_svcall the run stops and says why
        src = ('@ Expect: R3 = 1\n.syntax unified\n.thumb\n.global main\n.thumb_func\nmain:\n'
               '  movs r3, #1\n  movs r0, #3\n  svc #1\n')
        r = grade.grade_file(self.write('ex.s', src))
        self.assertFalse(r['passed'], r)
        self.assertEqual(r['cases'][0]['stopped'], 'fault')
        self.assertIn('isr_svcall', r['cases'][0]['detail'])

    def test_stretch_is_scored_when_passed(self):
        key = challenge.parse('@ Expect: R2 = 150\n@ Stretch: instructions <= 1000\n')
        r = grade.grade_file(self.write('good.s', _good04(self.ex04)), key)
        self.assertTrue(r['passed'])
        self.assertTrue(r['stretch']['goals'])


class CheckCommandTest(_Tmp):
    def test_exit_status_and_json(self):
        good = self.write('good.s', _good04(self.ex04))
        r = self.cli('--check', '--key', self.key(), good, '--json', '-')
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)                         # stdout is only the JSON
        self.assertEqual((doc['format'], doc['passed'], doc['total']), ('picosim-check', 1, 1))
        r = self.cli('--check', good, os.path.join(EX, '04_memory.s'))
        self.assertEqual(r.returncode, 1)
        self.assertIn(b'1 of 2 passed', r.stdout)
        r = self.cli('--check', '--key', self.write('nokey.s', '@ Challenge: x\n'), good)
        self.assertEqual(r.returncode, 2)

    def test_option_misuse(self):
        self.assertEqual(self.cli('--key', 'k.s', 'a.s').returncode, 2)
        self.assertEqual(self.cli('-n', '-5', os.path.join(EX, '01_hello.s')).returncode, 2)
        self.assertEqual(self.cli('--run', 'a.s', 'b.s').returncode, 2)
        self.assertEqual(self.cli('--check', '--elf', 'x.elf', 'a.s').returncode, 2)

    def test_run_reports_the_challenge_on_stderr_only(self):
        r = self.cli('--run', os.path.join(EX, '03_count_loop.s'))
        self.assertEqual(r.stdout, b'12345\n')
        self.assertIn(b'Challenge not passed yet', r.stderr)
        r = self.cli('--run', self.write('good.s', _good04(self.ex04)))
        self.assertIn(b'Challenge passed.', r.stderr)
        r = self.cli('-q', '--run', os.path.join(EX, '03_count_loop.s'))
        self.assertEqual(r.stderr, b'')

    def test_bad_elf_path_is_one_line(self):
        r = self.cli('-q', '--run', '--elf', os.path.join(self.tmp, 'no', 'such', 'dir', 'x.elf'),
                     os.path.join(EX, '01_hello.s'))
        self.assertEqual(r.returncode, 1)
        self.assertNotIn(b'Traceback', r.stderr)


class PromptCheckTest(_Tmp):
    def test_check_refuses_a_run_that_faulted(self):
        path = self.write('f.s', '@ Expect: R3 = 1\n.syntax unified\n.thumb\n.global main\n.thumb_func\n'
                          'main:\n  movs r3, #1\n  ldr r0, =0x20000001\n  ldr r0, [r0]\n  bx lr\n')
        s = sim.Session(load_program(path))
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            s.command('r', ['r'])
            s.check()
        self.assertIn('Not checked: the program stopped with an error', out.getvalue())
        self.assertNotIn('Challenge passed', out.getvalue())


class GetcharBytesTest(_Tmp):
    def test_piped_utf8_is_bytes(self):
        r = self.cli('-q', '--run', os.path.join(EX, '06_echo.s'), inp='h€q'.encode())
        self.assertEqual(r.stdout, 'h€\n'.encode())


if __name__ == '__main__':
    unittest.main()
