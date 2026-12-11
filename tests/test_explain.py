"""The "Explain this step" panel's words (picosim/explain.py) and the run
loop's power saving: the forecast of the next step must be exactly what the
step then does, every example must be explainable at every step, and a Run at
a set speed must sleep between cycles and send only real progress."""

import os
import time
import unittest

from picosim.server import IDLE_POLL
try:
    from tests.test_friction import server, drive, EX
except ImportError:                     # run from inside tests/
    from test_friction import server, drive, EX

EXAMPLES = ['01_hello.s', '02_add.s', '03_count_loop.s', '04_memory.s', '05_blink_led.s',
            '07_function.s', '08_button_led.s', '09_watch_alu.s', '10_bytes_words.s',
            '13_datapath_tour.s', '14_fast_blink.s']


def state(s):
    """The state message the GUI would get now."""
    s.out.clear()
    s._send_state_now()
    return [m for m in s.out if m.get('type') == 'state'][-1]


class ForecastTest(unittest.TestCase):
    def check(self, name, level, steps=120):
        hide = level == 1
        s = server(os.path.join(EX, name), skip_boot=hide, step_over_os=hide)
        c = s.core
        for i in range(steps):
            if c.halted:
                break
            run = s.explainer.forecast(c, s.prog.cpu.gpio, s.inp, hide)
            if run.waits:
                break
            s.cmd_step_insn({})
            drive(s)
            where = f"{name} level {level} step {i + 1} ({run.text})"
            self.assertEqual(run.post['regs'], list(c.regs), where)
            self.assertEqual(run.post['flags'], {k: getattr(c, k) for k in 'NZCV'}, where)
            self.assertEqual(run.halted, c.halted, where)

    def test_forecast_is_what_the_step_does(self):
        for name in EXAMPLES:
            for level in (1, 2):
                with self.subTest(name=name, level=level):
                    self.check(name, level)

    def test_forecast_on_two_cores(self):
        # The two-core examples at Level 2.  Skipped: a Step in which core 0
        # also ran instructions inside core 1's LDM/POP (the T3 limit: the
        # walkthrough's `also` rows); the forecast shows one instruction.
        # A Step from WFE sleep waits for core 1's SEV and then runs the
        # instruction: the forecast used to say the branch went nowhere.
        for name in ('15_two_cores_hello.s', '16_race.s', '17_race_fixed.s', '18_fifo_pingpong.s',
                     '19_producer_consumer.s', '20_bank_conflict.s'):
            with self.subTest(name=name):
                s = server(os.path.join(EX, name))
                c = s.core
                checked = asleep = 0
                for i in range(400):
                    if c.halted:
                        break
                    run = s.explainer.forecast(c, s.prog.cpu.gpio, s.inp, False, s.prog.cpu)
                    if run.waits:
                        break
                    asleep += run.asleep == 'WFE'
                    before = c.steps
                    s.cmd_step_insn({})
                    drive(s)
                    if c.steps - before != 1:
                        continue
                    where = f"{name} step {i + 1} ({run.text})"
                    self.assertEqual(run.post['regs'], list(c.regs), where)
                    self.assertEqual(run.post['flags'], {k: getattr(c, k) for k in 'NZCV'}, where)
                    self.assertEqual(run.halted, c.halted, where)
                    checked += 1
                self.assertGreater(checked, 150, name)
                if name in ('15_two_cores_hello.s', '20_bank_conflict.s'):
                    self.assertGreater(asleep, 0, name)

    def test_forecast_leaves_the_machine_alone(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        c = s.core
        for _ in range(12):
            regs, mem, pins = list(c.regs), c.get_memory(), s.gpio_pins()
            s.explainer.forecast(c, s.prog.cpu.gpio, s.inp, False)
            self.assertEqual((regs, mem, pins), (list(c.regs), c.get_memory(), s.gpio_pins()))
            s.cmd_step_insn({})


class ExplanationTest(unittest.TestCase):
    def walk(self, name, level, cmd='step_insn', steps=60):
        hide = level == 1
        s = server(os.path.join(EX, name), skip_boot=hide, step_over_os=hide)
        e = state(s)['explain']
        self.assertEqual(e['kind'], 'load')
        for _ in range(steps):
            if s.core.halted or s.waiting_input:
                break
            getattr(s, 'cmd_' + cmd)({})
            drive(s)
            e = state(s)['explain']
            self.assertNotEqual(e['kind'], 'error', e)
            self.assertTrue(e['now']['simple'], e)
            if not s.core.halted:
                self.assertTrue(e['next']['simple'], e)
        return s

    def test_step_after_the_end_names_the_last_instruction(self):
        # Seen in 11_systick: after the program ended, Step said "b .L_halt ·
        # Nothing ran" (the OS's halt loop, which never runs).
        for level in (1, 3):
            with self.subTest(level=level):
                s = self.walk('02_add.s', level, steps=500)
                self.assertTrue(s.core.halted)
                last = state(s)['explain']['now']
                for _ in range(2):
                    s.cmd_step_insn({})
                    drive(s)
                    now = state(s)['explain']['now']
                    self.assertEqual(now['head'], last['head'])
                    self.assertNotIn('Nothing ran', now['simple'])
                    self.assertNotIn('L_halt', now['head'])
                    self.assertEqual(now['simple'].count('already finished'), 1)

    def test_every_example_at_every_level(self):
        for name in EXAMPLES + ['06_echo.s']:
            for level in (1, 2):
                with self.subTest(name=name, level=level):
                    self.walk(name, level)

    def test_clock_cycles(self):
        s = self.walk('02_add.s', 3, 'step_cycle', 40)
        e = state(s)['explain']
        self.assertEqual(e['kind'], 'cycle')
        self.assertIn('Clock cycle', e['now']['simple'])

    def test_exception_entry_cycles(self):
        """A cycle of an exception entry is named as the entry (as the
        walkthrough's row is), not as a cycle of the interrupted instruction,
        which runs after the handler returns."""
        for name, exc in (('11_systick.s', 'SysTick'), ('12_timer_blink.s', 'IRQ 0')):
            with self.subTest(name):
                s = server(os.path.join(EX, name))
                for _ in range(5000):
                    s.cmd_step_cycle({})
                    if s.history and s.history[0].get('exception'):
                        break
                e = state(s)['explain']
                self.assertTrue(e['now']['head'].startswith(exc), e['now'])
                self.assertIn('exception entry   · cycle 0 (of 0–20)', e['now']['head'])
                self.assertNotIn('of this instruction', e['now']['simple'])
                self.assertIn('runs after the handler returns', e['now']['simple'])
                self.assertIn('exception entry   · cycle 1', e['next']['head'])
                self.assertIn('finish the entry', e['next']['goes'])
                while s.core.in_insn:
                    s.cmd_step_cycle({})
                self.assertIn('last cycle of the entry', state(s)['explain']['now']['simple'])

    def test_hello_level_1(self):
        s = server(os.path.join(EX, '01_hello.s'), skip_boot=True, step_over_os=True)
        nxt = state(s)['explain']['next']
        self.assertIn('push {r7, lr}', nxt['head'])
        s.cmd_step_insn({})
        s.cmd_step_insn({})                     # movs r0, #'H'
        e = state(s)['explain']
        self.assertIn("72 (0x48), the character 'H'", e['now']['simple'])
        self.assertIn('putchar', e['next']['simple'])
        self.assertIn('“H”', e['next']['simple'])
        s.cmd_step_insn({})                     # bl putchar: the whole call
        drive(s)
        e = state(s)['explain']
        self.assertEqual(e['kind'], 'call')
        self.assertIn('printed “H”', e['now']['simple'])

    def test_branch_forecast_says_where(self):
        s = server(os.path.join(EX, '03_count_loop.s'), skip_boot=True, step_over_os=True)
        for _ in range(7):                      # up to the first bne loop
            s.cmd_step_insn({})
            drive(s)
        e = state(s)['explain']
        self.assertIn('bne loop', e['next']['head'])
        self.assertIn('it will jump to loop', e['next']['simple'])
        self.assertIn('back up to line', e['next']['goes'])
        self.assertIn('round the loop again', e['next']['why'])

    def test_getchar_waits(self):
        s = server(os.path.join(EX, '06_echo.s'), skip_boot=True, step_over_os=True)
        s.cmd_step_insn({})                     # push
        nxt = state(s)['explain']['next']
        self.assertIn('waits for you to type a key', nxt['simple'])
        s.cmd_step_insn({})                     # bl getchar: stops in getchar
        drive(s)
        e = state(s)['explain']
        self.assertIn('waiting', e['now']['simple'])
        self.assertIn('getchar is waiting for a key', e['next']['simple'])

    def test_run_is_not_explained_frame_by_frame(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        s.cmd_run({'cps': 0})
        s.run_slice()
        self.assertEqual(state(s)['explain'], {'kind': 'running'})
        s.cmd_pause({})
        e = state(s)['explain']
        self.assertEqual(e['kind'], 'run')
        self.assertIn('because you pressed Pause', e['now']['simple'])

    def test_back_and_edit(self):
        s = server(os.path.join(EX, '02_add.s'), skip_boot=True, step_over_os=True)
        for _ in range(3):
            s.cmd_step_insn({})
        s.cmd_step_back({})
        self.assertEqual(state(s)['explain']['kind'], 'back')
        s.cmd_set_reg({'reg': 1, 'value': 9})
        e = state(s)['explain']
        self.assertEqual(e['kind'], 'edit')
        self.assertIn('R1 to 9', e['now']['simple'])


class RunLoopPowerTest(unittest.TestCase):
    def test_sleeps_until_the_next_cycle(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        self.assertEqual(s._wait(), IDLE_POLL)
        s.cmd_run({'cps': 8})
        s.run_slice()
        self.assertGreater(s._wait(), 0.0)      # a cycle every 1/8 s: no busy loop
        s.cmd_run({'cps': 0})
        self.assertEqual(s._wait(), 0)          # Max: as fast as possible

    def test_sends_only_progress(self):
        s = server(os.path.join(EX, '05_blink_led.s'))
        s.cmd_run({'cps': 2})
        end = time.monotonic() + 0.6
        sent = 0
        while time.monotonic() < end:
            s.out.clear()
            s.run_slice()
            if s.dirty:
                s._send_state_now()
                sent += 1
            time.sleep(0.005)
        # 2 cycles a second for 0.6 s: about 2 states, never one per frame
        self.assertLessEqual(sent, 3)
        self.assertGreaterEqual(sent, 1)


if __name__ == '__main__':
    unittest.main()


class MemoryTabDataTest(unittest.TestCase):
    """What the Memory tab is sent: regions, the last step's accesses and the stack notes."""

    def test_regions(self):
        s = server(os.path.join(EX, '04_memory.s'))
        r = [m for m in s.out if m.get('type') == 'program'][-1]['regions']
        self.assertEqual(r['sections']['text'], [0x10000100, 0x10000124])   # flash, after the OS
        self.assertEqual(r['sections']['data'], [0x20000000, 0x20000014])   # SRAM
        self.assertEqual(r['program_end'], 0x10000124)
        self.assertEqual(r['data_end'], 0x20000014)
        self.assertEqual([m['name'] for m in r['memories']], ['ROM', 'Flash', 'SRAM'])
        kinds = {k for _, _, k in r['runs']}
        self.assertEqual(kinds, {'insn', 'lit'})
        self.assertEqual(r['os_code_end'], 0x1000008A)   # _start, putchar, getchar, bench_start/stop, isr_unhandled, launch_core1

    def test_loads_and_stores(self):
        s = server(os.path.join(EX, '04_memory.s'), skip_boot=True, step_over_os=True)
        reads = []
        for _ in range(30):
            s.cmd_step_insn({})
            drive(s)
            for a in state(s)['mem_access']:
                reads.append((a['kind'], a['addr'], a['size']))
            if s.core.halted:
                break
        self.assertIn(('read', 0x20000000, 4), reads)      # ldr r0, [r1]: numbers[0]
        self.assertIn(('read', 0x2000000C, 4), reads)      # numbers[3]
        self.assertIn(('write', 0x20000010, 4), reads)     # str r2, [r1]: total
        self.assertIn(('write', 0x20041FF8, 4), reads)     # push {r7, lr}

    def test_stack_notes(self):
        s = server(os.path.join(EX, '07_function.s'), skip_boot=True, step_over_os=True)
        s.cmd_step_insn({})                                 # push {r7, lr}
        st = state(s)['stack']
        self.assertEqual(st['addr'], 0x20041FF8)
        self.assertEqual(len(st['data']), 16)               # 8 bytes, as hex
        self.assertIn('R7 saved by push {r7, lr}', st['notes'][str(0x20041FF8)]['note'])
        self.assertEqual(st['notes'][str(0x20041FF8)]['func'], 'main')
        self.assertIn('LR saved by push {r7, lr}', st['notes'][str(0x20041FFC)]['note'])
        self.assertEqual(st['notes'][str(0x20041FFC)]['reg'], 'LR')

    def test_no_accesses_while_running(self):
        s = server(os.path.join(EX, '04_memory.s'))
        s.cmd_run({'cps': 0})
        s.run_slice()
        if s.running:
            self.assertEqual(state(s)['mem_access'], [])


class Stage2Test(unittest.TestCase):
    """The RP2040 memory map as the student meets it."""

    def test_store_into_flash_is_explained_truthfully(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'store.s')
            with open(path, 'w') as f:
                f.write(".syntax unified\n.cpu cortex-m0plus\n.thumb\nmain:\n"
                        "        ldr     r1, =total\n        movs    r0, #5\n        str     r0, [r1]\n"
                        "        bx      lr\n        .align 2\ntotal:  .word   0\n")
            s = server(path, skip_boot=True)
            for _ in range(3):
                s.cmd_step_insn({})
            e = state(s)['explain']['now']
        self.assertIn('did not finish', e['simple'])
        self.assertIn('Write to read-only memory', e['fault'])
        self.assertIn('would not stop', e['fault'])          # a Pico loses the value; it does not crash
        self.assertNotIn('crash here too', e['fault'])

    def test_walkthrough_names_branch_targets(self):
        s = server(os.path.join(EX, '07_function.s'))
        s.cmd_walkthrough({'compact': True})
        wt = [m for m in s.out if m.get('type') == 'walkthrough'][-1]
        shown = {st['shown'] for st in wt['steps'] if 'shown' in st}
        self.assertIn('bl       twice', shown)
        self.assertIn('bl       putchar', shown)


class DualCoreExplainTest(unittest.TestCase):
    """Stage 5 T7: Explain this step on the two-core examples (15-20): the
    FIFO, spinlock, CPUID, WFE/SEV and bus-wait words, with the run's values.
    (Their forecasts: ForecastTest.test_forecast_on_two_cores.)"""

    def texts(self, name, steps=3000):
        from picosim import explain
        s = server(os.path.join(EX, name))
        c = s.core
        out = []
        for _ in range(steps):
            if c.halted:
                break
            s.cmd_step_insn({})
            drive(s)
            e = explain.build(s)
            now = e['now'] or {}
            out.append(now.get('simple', '') + ' ' + ' '.join(t for _, t in now.get('detail', [])))
        self.assertTrue(c.halted, name)
        return '\n'.join(out)

    def test_cpuid_fifo_and_events(self):
        t = self.texts('15_two_cores_hello.s')
        self.assertIn('CPUID tells each core which one it is: this is core 0.', t)
        self.assertIn('FIFO_WR sends the word to core 1', t)
        self.assertIn('FIFO_ST = 3 (binary 0011): a word is waiting (VLD = 1)', t)
        self.assertIn('Sent an event to the other core', t)
        self.assertIn('so WFE cleared it to 0 and went straight on', t)

    def test_spinlock_claim_and_release(self):
        t = self.texts('17_race_fixed.s', 30000)
        self.assertIn('lock 0 is already held, so the read gave 0', t)
        self.assertIn('Lock 0 was free, so the read gave its bit (0x1)', t)
        self.assertIn('Any write to a spinlock releases it: lock 0 is free again', t)

    def test_bus_wait(self):
        t = self.texts('20_bank_conflict.s', 5000)
        self.assertIn('It waited 1 Pico cycle for the bus: the other core was using SRAM0, the same SRAM bank', t)
