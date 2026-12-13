"""Every example with a challenge fails as shipped: the student has to change
something before picosim says it passed.  (A worked answer such as
17_race_fixed.s has Expect lines but no @ Challenge task, so it may pass.)"""

import glob
import os
import shutil
import unittest

from picosim import challenge
from picosim.grade import grade_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAVE_GCC = shutil.which('arm-none-eabi-gcc') is not None or os.environ.get('PICOSIM_GCC')


def _task(path):
    with open(path, encoding='utf-8') as f:
        ch = challenge.parse(f.read())
    return ch and ch.get('task')


class ExamplesNeedWorkTest(unittest.TestCase):
    def _check(self, paths):
        checked = 0
        for path in paths:
            if not _task(path):
                continue
            with self.subTest(example=os.path.relpath(path, ROOT)):
                self.assertFalse(grade_file(path)['passed'],
                                 'passes before the student changes anything')
            checked += 1
        return checked

    def test_assembly_examples(self):
        self.assertGreater(self._check(sorted(glob.glob(os.path.join(ROOT, 'examples', '*.s')))), 10)

    @unittest.skipUnless(HAVE_GCC, 'arm-none-eabi-gcc is not installed')
    def test_c_examples(self):
        self.assertEqual(self._check(sorted(glob.glob(os.path.join(ROOT, 'examples', 'c', '*.c')))), 3)


if __name__ == '__main__':
    unittest.main()
