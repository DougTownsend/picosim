"""G1-a and G3-a (layout, 2026-12-10): the server facts behind them.

G3-a: the program message says whether the program's own code calls the
console (putchar/getchar), so the GUI can open the serial console when
it loads.  G1-a: Explain can tell an earlier cycle of the instruction on
hand, rebuilt from the instruction's start and the cycles' recorded
changes; the rebuilt machine must be the real one, cycle by cycle."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from picosim import explain
from picosim.server import Server


def _server(name):
    s = Server(0)
    s.sock.close()
    sent = []
    s.send = sent.append
    p = os.path.join(ROOT, 'examples', name)
    s.path = p
    s.cmd_load({'path': p})
    return s, sent


class UsesConsoleTest(unittest.TestCase):
    def test_programs_that_print_or_read(self):
        for name, want in [('01_hello.s', True), ('06_echo.s', True), ('04_memory.s', False),
                           ('05_blink_led.s', False), ('11_systick.s', True),
                           ('c/03_count_loop.c', True), ('c/04_memory.c', False)]:
            s, sent = _server(name)
            prog = [m for m in sent if m.get('type') == 'program'][-1]
            self.assertIs(prog['uses_console'], want, name)


class PastCycleTest(unittest.TestCase):
    def test_rebuilt_cycles_match_the_machine(self):
        """After every cycle, the rebuilt 'after' of each cycle so far
        equals what the machine was then; checked here for the newest
        cycle against the live machine, over whole programs."""
        for name in ('02_add.s', '04_memory.s', '07_function.s'):
            s, _ = _server(name)
            s.cmd_run_to_main({})
            n = 0
            while not s.core.halted and n < 400 and not s.waiting_input:
                s.cmd_step_cycle({})
                n += 1
                if not s.history or s.insn_snap is None:
                    continue
                _, post = explain.cycle_snaps(s.insn_snap, s.history, len(s.history) - 1)
                live = explain.snap(s.core)
                where = (name, n, s.history[-1]['state'])
                self.assertEqual(post['regs'][:15], live['regs'][:15], where)
                self.assertEqual(post['flags'], live['flags'], where)
                for k in ('MAR', 'MDR', 'IR', 'ALU_A', 'ALU_B'):
                    self.assertEqual(post['datapath'][k], live['datapath'][k], where + (k,))

    def test_explain_cycle_command(self):
        s, sent = _server('04_memory.s')
        s.cmd_run_to_main({})
        for _ in range(3):
            s.cmd_step_cycle({})
        live = s.explanation
        s.cmd_explain_cycle({'index': 0})
        m = [x for x in sent if x.get('type') == 'explain_cycle'][-1]
        e = m['explain']
        self.assertEqual(e['kind'], 'past_cycle')
        self.assertIn('FETCH_ADDR', e['now']['simple'])
        self.assertTrue(e['now']['simple'].startswith('Looking back: 2 cycles'))
        self.assertIs(s.explanation, live, 'looking back leaves the live explanation alone')
        s.cmd_explain_cycle({'index': 99})
        self.assertIsNone([x for x in sent if x.get('type') == 'explain_cycle'][-1]['explain'])


if __name__ == '__main__':
    unittest.main()
