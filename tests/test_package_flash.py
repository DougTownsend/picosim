"""The one-download package (R4b) ships without the Pico SDK: Flash says what
it still needs in one sentence instead of starting a build that fails."""

import os
import unittest
from unittest import mock

from picosim import server, uf2


class FlashMissingTest(unittest.TestCase):
    def test_not_packaged_means_no_message(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('PICOSIM_PACKAGED', None)
            self.assertIsNone(server._flash_missing())

    def test_packaged_without_sdk_says_what_is_missing(self):
        with mock.patch.dict(os.environ, {'PICOSIM_PACKAGED': '1', 'PICO_SDK_PATH': '/nonexistent/sdk'}), \
                mock.patch.object(server.shutil, 'which', return_value=None):
            msg = server._flash_missing()
        self.assertIn('Git', msg)
        self.assertIn('Arm GNU Toolchain', msg)
        self.assertIn('simulator', msg)

    def test_packaged_with_sdk_and_newlib_flashes(self):
        with mock.patch.dict(os.environ, {'PICOSIM_PACKAGED': '1'}), \
                mock.patch.object(uf2, '_sdk_path', return_value=os.getcwd()), \
                mock.patch.object(uf2, '_arm_gcc', return_value='/x/arm-none-eabi-gcc'), \
                mock.patch.object(uf2, '_has_newlib', return_value=True):
            self.assertIsNone(server._flash_missing())

    def test_packaged_with_git_but_no_sdk_yet_flashes(self):
        # uf2 clones the SDK on the first Flash when Git is there
        with mock.patch.dict(os.environ, {'PICOSIM_PACKAGED': '1', 'PICO_SDK_PATH': '/nonexistent/sdk'}), \
                mock.patch.object(server.shutil, 'which', return_value='/usr/bin/git'), \
                mock.patch.object(uf2, '_arm_gcc', return_value='/x/arm-none-eabi-gcc'), \
                mock.patch.object(uf2, '_has_newlib', return_value=True):
            self.assertIsNone(server._flash_missing())


if __name__ == '__main__':
    unittest.main()
