"""Regression tests for the 2026-12-01 review panel's "teaches something
false" items: A1 (a taken branch to the next instruction), A2 (the ALU's
input-A select), S8 (Explain's forecast after a jump to an even address)."""

import os
import shutil
import tempfile
import unittest

from picosim.walkthrough import Walkthrough, cond_taken
try:
    from tests.test_friction import server, drive
    from tests.test_explain import state
except ImportError:                     # run from inside tests/
    from test_friction import server, drive
    from test_explain import state

HEAD = '.syntax unified\n.thumb\n.global main\n.thumb_func\nmain:\n'


class _Prog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='picosim-panel-')
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        os.environ.setdefault('PICOSIM_BUILD_DIR', os.path.join(self.dir, 'build'))

    def write(self, body):
        path = os.path.join(self.dir, 'p.s')
        with open(path, 'w') as f:
            f.write(HEAD + body)
        return path

    def nexts(self, path, n):
        """Explain's forecast before each of the first n steps."""
        s = server(path, skip_boot=True)
        out = []
        for _ in range(n):
            out.append((state(s)['explain'].get('next') or {}).get('simple', ''))
            if s.core.halted:
                break
            s.cmd_step_insn({})
            drive(s)
        return out


BRANCH_NEXT = '  movs r0, #0\n  cmp r0, #0\n  beq 1f\n1:\n  bne 2f\n2:\n  bx lr\n'


class TakenBranchToNextLineTest(_Prog):
    """A1: taken is decided by the condition, not by whether the PC moved."""

    def test_cond_taken(self):
        f = {'N': 0, 'Z': 1, 'C': 1, 'V': 0}
        self.assertTrue(cond_taken('eq', f))
        self.assertFalse(cond_taken('ne', f))
        self.assertTrue(cond_taken('hs', f) and cond_taken('le', f) and not cond_taken('gt', f))

    def test_walkthrough(self):
        steps = {s['text'].split()[0]: s['summary'] for s in Walkthrough(self.write(BRANCH_NEXT)).steps()}
        self.assertIn('the branch is taken', steps['beq'])
        self.assertIn('the branch is not taken', steps['bne'])

    def test_explain_forecast(self):
        nx = self.nexts(self.write(BRANCH_NEXT), 4)
        self.assertIn('so it will jump to', nx[2])          # beq 1f, with 1: the next line
        self.assertIn('it will not jump', nx[3])            # bne 2f

    def test_pipeline_cycles_line(self):
        s = server(self.write(BRANCH_NEXT), skip_boot=True)
        s.cmd_set_machine({'machine': 'm0plus'})
        lines = {}
        for _ in range(4):
            e = state(s)['explain']
            text = ' '.join(l[1] for l in e['next'].get('timing', []) if isinstance(l, list))
            head = (e['next'].get('head') or {})
            lines[str(head)] = text
            s.cmd_step_insn({})
            drive(s)
        beq = next(v for k, v in lines.items() if 'beq' in k)
        bne = next(v for k, v in lines.items() if 'bne' in k)
        self.assertIn('2 clock cycles (taken', beq)
        self.assertIn('1 clock cycle (not taken)', bne)


class AluInputSelectTest(_Prog):
    """A2: the model says where ALU input A came from, and the Inside view shows it."""

    def test_store_data_comes_from_the_sr1_port(self):
        s = server(self.write('  movs r1, #5\n  ldr r2, =0x20001000\n  str r1, [r2]\n'
                              '  adds r3, r1, #1\n  bx lr\n'), skip_boot=True)
        seen = set()
        for _ in range(60):
            if s.core.halted:
                break
            s.cmd_step_cycle({})
            s.cmd_inside({'block': 'alu'})
            v = [m for m in s.out if m.get('type') == 'inside'][-1]
            if v.get('op'):
                seen.add((v['op'], v['a_from']))
                self.assertIn('decoded from ALUK and SR1', v['a_select'])
        self.assertIn(('PASS', 'SR1 read port'), seen)             # STR's store data
        self.assertIn(('ADD', 'ALU A input register'), seen)       # an ordinary operation
        self.assertIn(('PASS', 'ALU A input register'), seen)      # BX's target


class ForecastAfterEvenJumpTest(_Prog):
    """S8: after BX to an even address, the forecast says the next step faults."""

    def test_forecast_says_it_will_fault(self):
        nx = self.nexts(self.write('  ldr r1, =target\n  bx r1\ntarget:\n  movs r2, #7\n  bx lr\n'), 3)
        self.assertIn('stop the program with a CPU fault', nx[2])
        self.assertNotIn('R2', nx[2].split('fault')[0])

    def test_goes_line_warns_before_the_even_jump(self):
        s = server(self.write('  ldr r1, =target\n  bx r1\ntarget:\n  movs r2, #7\n  bx lr\n'), skip_boot=True)
        s.cmd_step_insn({})
        drive(s)
        self.assertIn('bit 0 clear', state(s)['explain']['next']['goes'])

    def test_taken_branch_to_next_line_goes_and_pc_words(self):
        s = server(self.write(BRANCH_NEXT), skip_boot=True)
        for _ in range(2):
            s.cmd_step_insn({})
            drive(s)
        e = state(s)['explain']['next']                     # before beq 1f
        self.assertIn('will be taken', e['goes'])
        s.cmd_step_insn({})
        drive(s)
        now = state(s)['explain']['now']
        pc = ' '.join(l[1] for l in now.get('detail', []) if isinstance(l, list) and str(l[1]).startswith('PC'))
        self.assertIn('the branch was taken', pc)


if __name__ == '__main__':
    unittest.main()
