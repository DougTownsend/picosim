"""Flash for C programs: what uf2.stage_sources writes into the Pico build tree.

No Pico SDK or compiler is needed: these check the files handed to CMake.
"""
import os
import tempfile
import unittest

from picosim import cview, uf2

HERE = os.path.dirname(os.path.abspath(__file__))
C_EXAMPLE = os.path.join(HERE, '..', 'examples', 'c', '03_count_loop.c')
S_EXAMPLE = os.path.join(HERE, '..', 'examples', '01_hello.s')


def _read(root, name):
    with open(os.path.join(root, name), encoding='utf-8') as f:
        return f.read()


class StageSourcesTest(unittest.TestCase):
    def test_c_program(self):
        with tempfile.TemporaryDirectory() as root:
            uf2.stage_sources(C_EXAMPLE, root, 'O2')
            c = _read(root, 'c_main.c')
            self.assertTrue(c.startswith('#define PICOSIM_HARDWARE 1\n#define main asm_main\n#line 1 "'))
            self.assertIn('int main(void)', c)            # the student's code, unchanged
            self.assertNotIn('asm_main', _read(root, 'asm_main.s'))   # placeholder only
            user = _read(root, 'picosim_user.cmake')
            self.assertIn('"-O2;-ffreestanding"', user)
            self.assertIn(cview.include_dir().replace('\\', '/'), user)

    def test_c_default_level_is_the_chosen_one(self):
        with tempfile.TemporaryDirectory() as root:
            old = cview.opt_level(C_EXAMPLE)
            try:
                cview.set_opt_level(C_EXAMPLE, 'O0')
                uf2.stage_sources(C_EXAMPLE, root)
                self.assertIn('"-O0;', _read(root, 'picosim_user.cmake'))
            finally:
                cview.set_opt_level(C_EXAMPLE, old)

    def test_bad_level_refused(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                uf2.stage_sources(C_EXAMPLE, root, 'O3')

    def test_assembly_program(self):
        with tempfile.TemporaryDirectory() as root:
            uf2.stage_sources(S_EXAMPLE, root)
            s = _read(root, 'asm_main.s')
            self.assertTrue(s.startswith('.set PICOSIM_HARDWARE, 1\n'))
            self.assertIn('.global asm_main', s)
            self.assertNotIn('main asm_main', _read(root, 'c_main.c'))   # placeholder
            self.assertNotIn('target_', _read(root, 'picosim_user.cmake'))

    def test_unchanged_files_keep_their_time(self):
        """cmake/ninja rebuild only what changed: a second staging of the
        same program must not touch the files."""
        with tempfile.TemporaryDirectory() as root:
            uf2.stage_sources(C_EXAMPLE, root, 'Og')
            names = ('c_main.c', 'asm_main.s', 'picosim_user.cmake')
            for n in names:
                os.utime(os.path.join(root, n), (1, 1))
            uf2.stage_sources(C_EXAMPLE, root, 'Og')
            for n in names:
                self.assertEqual(os.path.getmtime(os.path.join(root, n)), 1, n)

    def test_cmakelists_reads_the_user_file(self):
        with open(os.path.join(HERE, '..', 'picosim', 'CMakeLists.txt')) as f:
            cm = f.read()
        self.assertIn('c_main.c', cm)
        self.assertIn('picosim_user.cmake OPTIONAL', cm)


if __name__ == '__main__':
    unittest.main()
