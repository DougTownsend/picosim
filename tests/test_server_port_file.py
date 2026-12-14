"""A server the GUI starts listens on a port the OS picks and writes it to
--port-file (backend.gd _spawn_server).  The GUI used to guess a port in
47000-48999: when another program had it, the new server could not start
and the GUI connected to that program instead (seen as a second restart in
test_gui_restart under the parallel suite)."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PortFileTest(unittest.TestCase):
    def _start(self, port_file):
        env = dict(os.environ, PYTHONPATH=ROOT, PICOSIM_TOKEN='t' * 64)
        srv = subprocess.Popen([sys.executable, '-m', 'picosim.server', '--port', '0',
                                '--port-file', port_file], cwd=ROOT, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(srv.stdout.close)
        self.addCleanup(srv.wait)
        self.addCleanup(srv.kill)
        printed = int(srv.stdout.readline().strip().rsplit(':', 1)[-1])
        deadline = time.monotonic() + 30
        while not os.path.exists(port_file):
            self.assertLess(time.monotonic(), deadline, 'no port file')
            time.sleep(0.02)
        with open(port_file) as f:
            return srv, printed, int(f.read())

    def test_writes_the_port_it_listens_on(self):
        tmp = tempfile.mkdtemp(prefix='picosim-port-')
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, 'port.txt')
        _, printed, written = self._start(path)
        self.assertEqual(written, printed)
        with socket.create_connection(('127.0.0.1', written), timeout=5):
            pass                                     # it is listening there
        self.assertEqual(os.listdir(tmp), ['port.txt'])   # no .tmp left behind

    def test_a_taken_port_does_not_matter(self):
        """Two servers at once (two GUIs, or the parallel suite) each get
        their own port."""
        tmp = tempfile.mkdtemp(prefix='picosim-port-')
        self.addCleanup(shutil.rmtree, tmp, True)
        _, _, a = self._start(os.path.join(tmp, 'a.txt'))
        _, _, b = self._start(os.path.join(tmp, 'b.txt'))
        self.assertNotEqual(a, b)


if __name__ == '__main__':
    unittest.main()
