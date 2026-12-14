"""Review 2026-11-29, agent "server": machines are freed (A1), the Memory tab
refuses flash (A3), the replay faults on an unknown SVC (A4), Step back on
the pipeline (A5), challenges checked after a hand edit (A15), leaving the
pipeline mid-Execute (B9), link errors without the entry-symbol warning
(A12), and the store-past-SRAM message (C18)."""

import gc
import os
import shutil
import sys
import tempfile
import unittest
import weakref

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_friction import server, EX, HEAD          # noqa: E402

from picosim import cpu as cpu_mod                  # noqa: E402
from picosim.loader import load_program, LoadError, _drop_entry_warning   # noqa: E402
from picosim.memmap import SRAM_END                 # noqa: E402


def write(test, body, name='prog.s'):
    d = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, d)
    p = os.path.join(d, name)
    with open(p, 'w') as f:
        f.write(body)
    return p


def live_cores():
    return sum(1 for o in gc.get_objects() if isinstance(o, cpu_mod.Core))


class MachinesAreFreedTest(unittest.TestCase):
    """A1: a machine nothing refers to any more is freed."""

    def setUp(self):
        self.prog = load_program(os.path.join(EX, '03_count_loop.s'))

    def test_a_dropped_machine_is_freed_at_once(self):
        gc.disable()                      # reference counting alone frees it
        try:
            q = self.prog.clone()
            q.run_to_main()
            cpu, core = weakref.ref(q.cpu), weakref.ref(q.cpu._core)
            del q
            self.assertIsNone(cpu())
            self.assertIsNone(core())
        finally:
            gc.enable()

    def test_a_handler_that_refers_to_its_core_is_collected(self):
        # explain.py's forecast and walkthrough.py set handlers like this
        q = self.prog.clone()
        c = q.cpu._core
        out = []

        def svc(n):
            out.append(c.get_reg(0))
        c.svc_handler = svc
        self.assertIs(c.svc_handler, svc)
        q.run_to_main()
        c.run(200)
        self.assertTrue(out)              # the handler is the one called
        ref = weakref.ref(c)
        del q, c, svc
        gc.collect()
        self.assertIsNone(ref())

    def test_handlers_can_be_cleared(self):
        c = self.prog.clone().cpu._core
        c.svc_handler = None
        self.assertIsNone(c.svc_handler)

    def test_step_back_keeps_one_machine(self):
        s = server(os.path.join(EX, '03_count_loop.s'), skip_boot=True)
        for _ in range(10):
            s.cmd_step_insn({})
        gc.collect()
        before = live_cores()
        for _ in range(40):
            s.cmd_step_back({})
            s.cmd_step_insn({})
        gc.collect()
        self.assertLessEqual(live_cores(), before + 2)   # one machine: its two cores


class FlashEditTest(unittest.TestCase):
    """A3: the Memory tab changes SRAM only."""

    def test_flash_and_rom_are_refused(self):
        s = server(os.path.join(EX, '03_count_loop.s'))
        c = s.core
        for addr in (0x10000100, 0x00000010):
            was = c.read8(addr)
            s.out.clear()
            s.cmd_write_mem({'addr': addr, 'data': '00'})
            err = [m for m in s.out if m['type'] == 'error']
            self.assertEqual(len(err), 1)
            self.assertEqual(c.read8(addr), was)
            self.assertEqual(s.journal, [])
        self.assertIn("ROM is read-only", err[0]['message'])
        s.out.clear()
        s.cmd_write_mem({'addr': 0x10000100, 'data': '00'})
        msg = s.out[0]['message']
        self.assertTrue(msg.startswith("0x10000100 is in flash. Flash can't be changed while the program runs"))
        self.assertIn("edit the .s file", msg)

    def test_sram_still_changes(self):
        s = server(os.path.join(EX, '03_count_loop.s'))
        s.cmd_write_mem({'addr': 0x20000010, 'data': '2a'})
        self.assertEqual(s.core.read8(0x20000010), 0x2A)
        self.assertFalse(any(m['type'] == 'error' for m in s.out))


class UnknownSvcReplayTest(unittest.TestCase):
    """A4: going forward past an unknown SVC faults, as the live run does."""

    def test_goto_past_unknown_svc(self):
        p = write(self, HEAD + "\tmovs r0, #1\n\tsvc #9\n\tmovs r0, #2\n\tbx lr\n")
        s = server(p, skip_boot=True)
        n = s.core.steps
        s.out.clear()
        s.cmd_goto({'step': n + 3})
        err = [m['message'] for m in s.out if m['type'] == 'error']
        # the program's own SVC is the SVCall exception (Stage 4), with no handler here
        self.assertTrue(err and 'SVCall (exception 11) was taken' in err[0], err)
        self.assertEqual(s.core.steps, n)              # the machine is left where it was


def pipe_state(s):
    p = s.pipe
    return (p.t, p.total, p.seq, p.seq0, [dict(r) for r in p.rows], p.view(), list(s.core.regs))


class PipelineStepBackTest(unittest.TestCase):
    """A5: Step back on the pipeline leaves it as stepping forward would."""

    def check(self, path, steps):
        s = server(path, skip_boot=True)
        s.cmd_step_insn({})
        s.cmd_set_machine({'machine': 'm0plus'})
        states = []
        for _ in range(steps):
            s.cmd_step_insn({})
            states.append(pipe_state(s))
        for want in reversed(states[:-1]):
            s.cmd_step_back({})
            self.assertEqual(pipe_state(s), want)
        return s

    def test_back_matches_forward(self):
        self.check(os.path.join(EX, '03_count_loop.s'), 25)

    def test_back_to_where_the_pipeline_started(self):
        s = self.check(os.path.join(EX, '03_count_loop.s'), 3)
        s.cmd_step_back({})
        self.assertEqual((s.pipe.t, s.pipe.total, s.pipe.rows), (-1, 0, []))
        self.assertEqual(s.pipe.seq0, s.core.steps)

    def test_after_a_run_of_many_instructions(self):
        # more than the core's 512-instruction record: replayed in chunks
        p = write(self, HEAD + "\tldr r1, =700\nloop:\n\tsubs r1, #1\n\tbne loop\n\tbx lr\n")
        s = server(p, skip_boot=True)
        s.cmd_set_machine({'machine': 'm0plus'})
        for _ in range(1000):
            s.pipe_step_insn()
        s.cmd_step_insn({})
        want = pipe_state(s)
        s.cmd_step_insn({})
        s.cmd_step_back({})
        self.assertEqual(pipe_state(s), want)
        self.assertGreater(s.pipe.total, 1000)


class EditedChallengeTest(unittest.TestCase):
    """A15: a challenge checked after a value was typed in says so."""

    BODY = HEAD + "\tmovs r0, #4\n\tmovs r1, #0\n\tbx lr\n"

    def run_to_end(self, s):
        while not s.core.halted:
            s.cmd_step_insn({})

    def state(self, s):
        s._send_state_now()
        return [m for m in s.out if m['type'] == 'state'][-1]

    def test_flag(self):
        p = write(self, "@ Expect: R0 = 5\n" + self.BODY)
        s = server(p, skip_boot=True)
        self.run_to_end(s)
        st = self.state(s)
        self.assertFalse(st['checks'][0]['ok'])
        self.assertFalse(st['checks_edited'])

        s = server(p, skip_boot=True)
        s.cmd_step_insn({})
        s.cmd_set_reg({'reg': 0, 'value': 5})
        self.run_to_end(s)
        st = self.state(s)
        self.assertTrue(st['checks'][0]['ok'])
        self.assertTrue(st['checks_edited'])
        while s.journal:                  # Step back past the edit clears it
            s.cmd_step_back({})
        self.assertFalse(self.state(s)['checks_edited'])

    def test_a_pin_is_not_an_edit(self):
        s = server(write(self, self.BODY), skip_boot=True)
        s.cmd_gpio_set({'pin': 3, 'value': 1})
        self.assertEqual(s.pin_edit, (3, 1))
        self.assertFalse(self.state(s)['checks_edited'])
        s.cmd_step_insn({})
        self.assertIsNone(s.pin_edit)

    def test_a_pin_edit_names_the_pin(self):
        # C18: not just "You changed a value"
        s = server(write(self, self.BODY), skip_boot=True)
        s.cmd_gpio_set({'pin': 3, 'value': 1})
        self.assertEqual(self.state(s)['explain']['now']['head'], "You changed pin GP3")


class LeavePipelineTest(unittest.TestCase):
    """B9: leaving the pipeline partway through an Execute says so."""

    def test_note(self):
        p = write(self, HEAD + "\tmovs r0, #1\n\tbl f\n\tbx lr\nf:\n\tbx lr\n")
        s = server(p, skip_boot=True)
        s.cmd_set_machine({'machine': 'm0plus'})
        s.cmd_step_insn({})              # movs
        s.cmd_step_insn({})              # bl: 3 cycles in Execute, at its first
        s.out.clear()
        s.cmd_set_machine({'machine': 'multicycle'})
        notes = [m['text'] for m in s.out if m['type'] == 'console' and m['source'] == 'system']
        self.assertEqual(len(notes), 1, notes)
        self.assertIn('bl', notes[0])
        self.assertIn('pipeline cycles are skipped', notes[0])

    def test_no_note_between_instructions(self):
        s = server(write(self, HEAD + "\tmovs r0, #1\n\tmovs r0, #2\n\tbx lr\n"), skip_boot=True)
        s.cmd_set_machine({'machine': 'm0plus'})
        s.cmd_step_insn({})
        s.out.clear()
        s.cmd_set_machine({'machine': 'multicycle'})
        self.assertFalse([m for m in s.out if m['type'] == 'console' and m['source'] == 'system'])


class LinkErrorTest(unittest.TestCase):
    """A12: no "cannot find entry symbol main" in front of the real mistake."""

    def test_filter(self):
        msg = ("ld: warning: cannot find entry symbol main; defaulting to 10000100\n"
               "x.s:5:(.text+0x0): undefined reference to `foo'")
        self.assertEqual(_drop_entry_warning(msg), "x.s:5:(.text+0x0): undefined reference to `foo'")

    def test_link_error(self):
        p = write(self, "\t.syntax unified\n\t.cpu cortex-m0plus\n\t.thumb\nstart:\n\tbl foo\n\tbx lr\n")
        with self.assertRaises(LoadError) as cm:
            load_program(p)
        self.assertNotIn('entry symbol', str(cm.exception))
        self.assertIn("undefined reference to `foo'", str(cm.exception))

    def test_no_main_says_so(self):
        p = write(self, "\t.syntax unified\n\t.cpu cortex-m0plus\n\t.thumb\nstart:\n\tbx lr\n")
        with self.assertRaises(LoadError) as cm:
            load_program(p)
        self.assertIn('no main: label', str(cm.exception))


class PastSramTest(unittest.TestCase):
    """C18: a store just past the end of SRAM explains the stack."""

    def test_message(self):
        m = cpu_mod.unmapped_message(SRAM_END, True, 0x10000102)
        self.assertIn("just past the end of SRAM", m)
        self.assertIn("0x20041FFF", m)


SETTING_SRC = ".equ SPEED, 1   @ <- %s\n"


class Review1206Test(unittest.TestCase):
    """Review 2026-12-06, items 8 and 13."""

    def test_inside_on_core_1_says_so(self):
        import json
        s = server(os.path.join(EX, '02_add.s'))
        for _ in range(3):
            s.cmd_step_cycle({})
        s.out.clear()
        s.dispatch(json.dumps({'cmd': 'inside', 'block': 'alu', 'core': 1}))
        m = [m for m in s.out if m.get('type') == 'inside'][-1]
        self.assertFalse(m['ok'])
        self.assertIn('Core 1 has no cycle-by-cycle view', m['why'])
        s.out.clear()
        s.dispatch(json.dumps({'cmd': 'inside', 'block': 'alu', 'core': 0}))
        self.assertNotIn('Core 1', str([m for m in s.out if m.get('type') == 'inside'][-1].get('why')))

    def test_walkthrough_limit_is_clamped(self):
        from picosim.server import WALK_LIMIT_MAX
        s = server(os.path.join(EX, '02_add.s'))
        for asked, got in ((10 ** 9, WALK_LIMIT_MAX), (-5, 1), (0, 1)):
            s.out.clear()
            s.cmd_walkthrough({'compact': True, 'limit': asked})
            self.assertEqual([m for m in s.out if m.get('type') == 'walkthrough'][-1]['limit'], got)

    def test_stored_setting_not_among_choices_is_dropped(self):
        from picosim import settings
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        path = os.path.join(d, 'p.s')
        store = {}
        old = settings._load_store, settings._save_store
        settings._load_store = lambda: store
        settings._save_store = lambda st: None
        self.addCleanup(lambda: setattr(settings, '_load_store', old[0]) or
                        setattr(settings, '_save_store', old[1]))
        with open(path, 'w') as f:
            f.write(SETTING_SRC % '1: slow; 2: fast')
        store[os.path.abspath(path)] = {'SPEED': '2'}
        self.assertEqual(settings.chosen(path), {'SPEED': '2'})
        with open(path, 'w') as f:
            f.write(SETTING_SRC % '1: slow; 3: faster')
        self.assertEqual(settings.chosen(path), {})


if __name__ == '__main__':
    unittest.main()


class StepBackIntoAnInstructionTest(unittest.TestCase):
    """D4 random-action fuzz, 2026-12-11: a Step back that lands partway
    through an instruction keeps that instruction's cycles so far (the Cycle
    by cycle panel and the CPU diagram show them, and a Step instruction
    after it shows all of its cycles); and an edit made partway through an
    instruction is replayed there, not after the instruction ends."""

    def setUp(self):
        self.s = server(os.path.join(EX, '08_button_led.s'))
        self.s.cmd_set_machine({'machine': 'multicycle'})

    def back(self):
        self.s.cmd_step_back({})
        while self.s.jump_job is not None:
            self.s.poll_jump(1.0)

    def test_the_cycles_so_far_are_kept(self):
        s = self.s
        for _ in range(5):
            s.cmd_step_insn({})
        for _ in range(3):
            s.cmd_step_cycle({})
        want = [h['state'] for h in s.history[:2]]
        self.back()
        self.assertEqual(s._pos()[1], 2)
        self.assertEqual([h['state'] for h in s.history], want)
        s.cmd_step_insn({})
        self.assertEqual(len(s.history), s.history[-1]['total'])
        self.assertEqual([h['index'] for h in s.history], list(range(len(s.history))))

    def test_an_edit_partway_through_stays_there(self):
        s = self.s
        for _ in range(4):
            s.cmd_step_insn({})
        s.cmd_step_cycle({})
        s.cmd_step_cycle({})
        s.cmd_set_reg({'reg': 5, 'value': 1234})
        s.cmd_step_cycle({})
        s.cmd_step_cycle({})
        here = s._pos()
        self.back()
        self.assertEqual(s._pos(), (here[0], here[1] - 1))
        self.assertEqual(s.core.get_reg(5), 1234)
        self.assertEqual(len(s.history), here[1] - 1)


class WholeStepBackAtTheFirstInstructionTest(unittest.TestCase):
    """D4 fuzz, 2026-12-11: partway through main's first instruction (left
    there at Level 3, then Level 1), a whole-instruction Step back goes to
    that instruction's start instead of refusing: can_back offered it."""

    def test_back_to_its_start(self):
        s = server(os.path.join(EX, '02_add.s'), skip_boot=True, step_over_os=True)
        s.cmd_set_machine({'machine': 'multicycle'})
        first = s.boot_steps
        self.assertEqual(s._pos(), (first, 0))
        s.cmd_step_cycle({})
        s.cmd_step_cycle({})
        s._send_state_now()
        self.assertTrue([m for m in s.out if m.get('type') == 'state'][-1]['can_back'])
        self.assertEqual(s._back_target(whole=True), (first, 0))
        s.cmd_step_back({'whole': True})
        self.assertEqual(s._pos(), (first, 0))
