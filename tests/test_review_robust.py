"""Regression tests for the 2026-12-01 review panel's freezes and crashes:
S3 (long Step back / Go here), S4 (one bad line killing the server), S5
(output that slows down), S6 (typed keys carried to the next program)."""

import json
import os
import unittest
from unittest import mock

from picosim import server as server_mod
try:
    from tests.test_friction import server, drive, EX
except ImportError:                     # run from inside tests/
    from test_friction import server, drive, EX


def run_for(s, steps):
    """Run the loaded program for about `steps` instructions."""
    s.core.run(steps)


class LongStepBackTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(server_mod, 'JUMP_SYNC_STEPS', 1000)
        p.start()
        self.addCleanup(p.stop)
        c = mock.patch.object(server_mod, 'JUMP_CHUNK', 2000)
        c.start()
        self.addCleanup(c.stop)

    def test_long_step_back_runs_in_slices_and_lands_exactly(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        run_for(s, 5000)
        s.cmd_step_insn({})
        steps, regs = s.core.steps, list(s.core.regs)
        s.cmd_step_insn({})
        s.cmd_step_back({})                       # past JUMP_SYNC_STEPS (patched): sliced
        self.assertIsNotNone(s.jump_job)
        self.assertTrue(any('replaying' in m.get('text', '') for m in s.out if m.get('type') == 'console'))
        while s.jump_job is not None:
            s.poll_jump(0.01)
        self.assertEqual((s.core.steps, list(s.core.regs)), (steps, regs))

    def test_another_command_cancels_and_leaves_the_machine(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        run_for(s, 5000)
        where = (s.core.steps, list(s.core.regs))
        s.cmd_step_back({})
        self.assertIsNotNone(s.jump_job)
        s.dispatch(json.dumps({'cmd': 'pause'}))
        self.assertIsNone(s.jump_job)
        self.assertEqual((s.core.steps, list(s.core.regs)), where)
        s.dispatch(json.dumps({'cmd': 'state'}))  # a read-only command would not have cancelled

    def test_a_load_during_a_long_step_back_drops_it(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        run_for(s, 5000)
        s.cmd_console_input({'text': 'xy'})
        s.cmd_step_back({})
        self.assertIsNotNone(s.jump_job)
        s.cmd_load({'path': os.path.join(EX, '01_hello.s')})   # as a save on disk would (poll_file)
        self.assertIsNone(s.jump_job)
        s.poll_jump(0.01)
        self.assertLess(s.core.steps, 10)                       # hello, freshly loaded
        self.assertEqual(len(s.inp), 0)

    def test_sliced_goto_runs_its_cycles_after(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        run_for(s, 5000)
        s.cmd_goto({'step': 3000, 'cycle': 2})
        self.assertIsNotNone(s.jump_job)
        while s.jump_job is not None:
            s.poll_jump(0.01)
        self.assertEqual(s.core.steps, 3001)                    # in instruction 3001, 2 cycles in
        self.assertTrue(s.core.in_insn)

    def test_goto_far_past_where_it_ran_is_refused(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        s.cmd_goto({'step': 10 ** 12})
        self.assertIsNone(s.jump_job)
        self.assertTrue(any('past where the program has run' in m.get('message', '')
                            for m in s.out if m.get('type') == 'error'))


class BadLineTest(unittest.TestCase):
    def test_deep_json_and_huge_speed(self):
        s = server(os.path.join(EX, '01_hello.s'))
        s.dispatch('[' * 100000)
        self.assertTrue(any('bad JSON' in m.get('message', '') for m in s.out if m.get('type') == 'error'))
        s.dispatch(json.dumps({'cmd': 'set_speed', 'cps': 10 ** 400}))
        self.assertLessEqual(s.cps, server_mod.MAX_CPS)
        s.running = True
        s._wait()                                 # was OverflowError
        s.running = False


class OutputTest(unittest.TestCase):
    def test_run_output_is_batched_and_complete(self):
        s = server(os.path.join(EX, '03_count_loop.s'))
        s.cmd_run({})
        drive(s)
        msgs = [m for m in s.out if m.get('type') == 'console' and m['source'] == 'sim']
        self.assertEqual(''.join(m['text'] for m in msgs), '12345\n')
        self.assertLess(len(msgs), 6)                      # not one message per character
        self.assertEqual(s.out_text, '12345\n')

    def test_steps_still_print_at_once(self):
        s = server(os.path.join(EX, '01_hello.s'), skip_boot=True, step_over_os=True)
        for _ in range(3):
            s.cmd_step_insn({})
            drive(s)
        self.assertIn('H', ''.join(m['text'] for m in s.out if m.get('type') == 'console' and m['source'] == 'sim'))

    def test_step_back_resend_is_capped(self):
        s = server(os.path.join(EX, '01_hello.s'))
        with mock.patch.object(server_mod, 'CONSOLE_RESEND', 2):
            s.cmd_run({})
            drive(s)
            s.cmd_step_back({})
        reset = [m for m in s.out if m.get('type') == 'console_reset'][-1]
        self.assertIn('earlier characters not shown', reset['text'])
        self.assertTrue(reset['text'].endswith(s.out_text[-2:]))


class IncludeWithSettingsTest(unittest.TestCase):
    """S7: a program with settings still finds the files it .includes."""

    def test_include_after_a_setting_change(self):
        import tempfile, shutil
        from picosim import settings as prog_settings
        d = tempfile.mkdtemp(prefix='picosim-inc-')
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        env = mock.patch.dict(os.environ, {'PICOSIM_SETTINGS_DIR': os.path.join(d, 'store'),
                                           'PICOSIM_BUILD_DIR': os.path.join(d, 'build')})
        env.start()
        self.addCleanup(env.stop)
        with open(os.path.join(d, 'consts.inc'), 'w') as f:
            f.write('.equ SEVEN, 7\n')
        path = os.path.join(d, 'p.s')
        with open(path, 'w') as f:
            f.write('.syntax unified\n.thumb\n.include "consts.inc"\n'
                    '.equ    START,  1       @ <- the first value\n'
                    '.global main\n.thumb_func\nmain:\n  movs r0, #START\n  adds r0, #SEVEN\n  bx lr\n')
        prog_settings.set_values(path, {'START': '2'})
        s = server(path)
        self.assertFalse([m for m in s.out if m.get('type') == 'load_error'], s.out[-3:])
        s.cmd_run({})
        drive(s)
        self.assertEqual(s.core.regs[0], 9)            # START (set to 2) + SEVEN (from consts.inc)
        from picosim.hwtest.lockstep import SimSide, effective   # the Testing window's path too
        self.assertEqual(SimSide(effective(path)).prog.main_addr, s.prog.main_addr)


class FullSpeedRunTest(unittest.TestCase):
    """E2: Run at full speed goes through the core's run_until; every stop
    it had in Python still happens."""

    def write(self, body):
        import tempfile
        d = tempfile.mkdtemp(prefix='picosim-run-')
        self.addCleanup(__import__('shutil').rmtree, d, ignore_errors=True)
        path = os.path.join(d, 'p.s')
        with open(path, 'w') as f:
            f.write('.syntax unified\n.thumb\n.global main\n.thumb_func\nmain:\n' + body)
        return path

    def test_breakpoint_inside_a_long_loop(self):
        s = server(self.write('  movs r0, #0\n  ldr r1, =100000\n1: adds r0, #1\n  cmp r0, r1\n'
                              '  bne 1b\nhere:\n  movs r2, #9\n  bx lr\n'))
        here = s.symbols['here']
        s.cmd_set_bp({'addr': here})
        s.cmd_run({'cps': 0})
        drive(s, 100000)
        self.assertEqual((s.core.pc, s.core.regs[0], s.core.halted), (here, 100000, False))

    def test_step_over_a_recursive_call(self):
        s = server(self.write('  push {lr}\n  movs r0, #5\n  bl f\n  pop {pc}\n'
                              '.thumb_func\nf: push {lr}\n  subs r0, #1\n  beq 1f\n  bl f\n1: pop {pc}\n'),
                   skip_boot=True)
        s.cmd_set_speed({'cps': 0})
        s.cmd_step_insn({})
        s.cmd_step_insn({})                       # now at bl f
        after = s.core.pc + 4
        s.cmd_step_over({})
        drive(s, 100000)
        self.assertEqual(s.core.pc, after)          # back after the outer call, not an inner return
        self.assertEqual(s.core.regs[0], 0)

    def test_getchar_waits_then_carries_on(self):
        s = server(os.path.join(EX, '06_echo.s'))
        s.cmd_run({'cps': 0})
        drive(s, 1000)
        self.assertTrue(s.waiting_input)
        s.cmd_console_input({'text': 'hiq'})
        drive(s, 100000)
        self.assertTrue(s.core.halted)
        self.assertEqual(s.out_text, 'hi\n')

    def test_fault_during_a_fast_run(self):
        s = server(self.write('  movs r0, #0\n  ldr r1, =20000\n1: adds r0, #1\n  cmp r0, r1\n  bne 1b\n'
                              '  ldr r2, =0x20000001\n  ldr r2, [r2]\n  bx lr\n'))
        s.cmd_run({'cps': 0})
        drive(s, 100000)
        self.assertIsNotNone(s.fault)
        self.assertEqual(s.core.regs[0], 20000)


class KeysTest(unittest.TestCase):
    def test_typed_keys_do_not_carry_to_the_next_program(self):
        s = server(os.path.join(EX, '03_count_loop.s'))
        s.cmd_console_input({'text': 'abc'})
        s.cmd_load({'path': os.path.join(EX, '06_echo.s')})
        self.assertEqual(len(s.inp), 0)


if __name__ == '__main__':
    unittest.main()
