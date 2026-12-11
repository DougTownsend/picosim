"""The R1/R2 self-check in the suite (docs/internal/r1-r2-plan.md D8).

SelfcheckQuickTest runs `tools/selfcheck.py --quick` (3 examples x 4 levels,
about 30 s): the GUI headless against a real backend, every panel compared
with the backend's state (R1), every visible string checked against the term
list (R2).  It fails on any R1 mismatch, replay mismatch, R2 hit or GDScript
error.  Skipped without Godot.  The full run stays on demand:
`python3 tools/selfcheck.py`.

R2MatcherTest checks the R2 rules themselves, without Godot.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SELFCHECK = os.path.join(ROOT, 'tools', 'selfcheck.py')


def _load():
    spec = importlib.util.spec_from_file_location('selfcheck', SELFCHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(shutil.which('godot'), 'Godot is not installed')
class SelfcheckQuickTest(unittest.TestCase):
    def test_quick_run_is_clean(self):
        tmp = tempfile.mkdtemp(prefix='picosim-selfcheck-test-')
        self.addCleanup(shutil.rmtree, tmp, True)
        p = subprocess.run([sys.executable, SELFCHECK, '--quick', '--out', os.path.join(tmp, 'report.json')],
                           cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(p.returncode, 0, msg=(p.stdout + p.stderr)[-4000:])
        self.assertIn('0 mismatches', p.stdout)
        self.assertIn('0 shown before taught', p.stdout)


class R2MatcherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sc = _load()
        cls.terms, _ = cls.sc.load_terms()

    def check(self, text, level=1, allow=()):
        fails, pointers = self.sc.r2_check({f'{level}|guide:test': {text: 'test'}}, self.terms, list(allow), {})
        return [f['term'] for f in fails], [p['term'] for p in pointers]

    def test_term_below_its_level_is_a_hit(self):
        self.assertEqual(self.check('The datapath moves data.')[0], ['Datapath'])

    def test_term_at_its_level_is_fine(self):
        self.assertEqual(self.check('The datapath moves data.', level=3), ([], []))

    def test_naming_the_level_is_a_pointer(self):
        self.assertEqual(self.check('At Level 3, watch the datapath.'), ([], ['Datapath']))

    def test_level_1_terms_are_never_hits(self):
        self.assertEqual(self.check('The ALU adds; the literal pool holds a number; one clock cycle.'), ([], []))

    def test_state_names_are_level_3(self):
        self.assertEqual(self.check('The next cycle is FETCH_MEMORY.', level=2)[0], ['FSM state names'])

    def test_allow_covers_its_own_sentence_only(self):
        allow = [{'term': 'Datapath', 'text': 'Tour the datapath', 'why': 'test'}]
        self.assertEqual(self.check('Tour the datapath. The datapath moves data.', allow=allow)[0], ['Datapath'])
        self.assertEqual(self.check('Tour the datapath.', allow=allow), ([], []))


if __name__ == '__main__':
    unittest.main()
