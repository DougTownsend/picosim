"""Dual-core Testing (Stage 5 T5, decision E8): a program that starts core 1
runs at full speed on picosim and on the stand-in's two cores, and the final
state of both cores, the memory, each core's output and GPIO are compared."""

import os
import tempfile
import unittest

from picosim.hwtest.dual import DualRun, DualSim, uses_core1
from picosim.hwtest.lockstep import TestError

try:
    from picosim.hwtest.standin import available
    HAVE_STANDIN = available()
except ImportError:
    HAVE_STANDIN = False

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
HELLO = os.path.join(EX, '15_two_cores_hello.s')


class DetectTest(unittest.TestCase):
    def _src(self, text):
        f = tempfile.NamedTemporaryFile('w', suffix='.s', delete=False)
        f.write(text)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_launch_or_header(self):
        self.assertTrue(uses_core1(HELLO))
        self.assertFalse(uses_core1(os.path.join(EX, '01_hello.s')))
        self.assertTrue(uses_core1(self._src("@ Cores: 2\nmain:\n  bx lr\n")))
        # a mention in a comment does not count
        self.assertFalse(uses_core1(self._src("main:  @ bl launch_core1 later\n  bx lr\n")))
        self.assertTrue(uses_core1(self._src("main:\n2:  bl launch_core1\n  bx lr\n")))


class SimSideTest(unittest.TestCase):
    def test_each_core_prints_its_line(self):
        sim = DualSim(HELLO)
        self.assertEqual(sim.run(), ('halted', None))
        self.assertEqual([bytes(o) for o in sim.out], [b'I am core 0\n', b'I am core 1\n'])


@unittest.skipUnless(HAVE_STANDIN, "the stand-in needs Unicorn (pip install unicorn)")
class StandInDualTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from picosim.hwtest.target import Target
        cls.t = Target('standin')

    @classmethod
    def tearDownClass(cls):
        cls.t.close()

    def test_hello_is_identical(self):
        s = DualRun(self.t, HELLO).run()
        self.assertEqual(s['verdict'], 'identical', s['note'])
        self.assertEqual(s['kind'], 'dual')
        self.assertEqual([c['hw'] for c in s['output']['per_core']], ['I am core 0\n', 'I am core 1\n'])
        self.assertEqual(s['end'], {'sim': 'halted', 'hw': 'halted'})
        self.assertTrue(s['final_cores'][0]['compared'])
        self.assertIn('Once, when core 0', s['provenance']['compared'])

    def test_a_difference_is_found(self):
        # sabotage picosim's side: core 1's putchar loses its characters
        orig = DualSim._svc
        def lossy(self, i, num):
            if not (i == 1 and num == 2):
                orig(self, i, num)
        DualSim._svc = lossy
        try:
            s = DualRun(self.t, HELLO).run()
        finally:
            DualSim._svc = orig
        self.assertEqual(s['verdict'], 'different')
        self.assertEqual(s['output']['per_core'][1], {'sim': '', 'hw': 'I am core 1\n'})

    def test_single_core_runs_after_a_dual_one(self):
        from picosim.hwtest.lockstep import Lockstep
        DualRun(self.t, HELLO).run()
        s = Lockstep(self.t, os.path.join(EX, '02_add.s')).run()
        self.assertEqual(s['verdict'], 'identical')
        self.assertEqual(self.t.cores, 1)

    def test_bench_refuses_two_cores(self):
        from picosim.hwtest.bench import Bench
        with self.assertRaises(TestError):
            Bench(self.t, HELLO).run()


if __name__ == '__main__':
    unittest.main()
