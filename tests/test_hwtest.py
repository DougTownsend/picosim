"""Testing (picosim/hwtest): the SRAM image, the RSP client, lockstep and
benchmarks against the stand-in RP2040, the detection of differences, and
the server's hw_* commands."""

import glob
import json
import os
import re
import socket
import tempfile
import time
import unittest

from picosim.hwtest import image as img
from picosim.hwtest import suite
from picosim.hwtest.lockstep import TestError
from picosim.hwtest.lockstep import Lockstep, SimSide
from picosim.hwtest.bench import (Bench, calibrate, calibrate_calls, uses_bench, PREDICTED_OVERHEAD,
                                  PREDICTED_CALL_OVERHEAD, STRETCH_MAX)

try:
    from picosim.hwtest.standin import available, Chip
    HAVE_STANDIN = available()
except ImportError:
    HAVE_STANDIN = False

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
ENDLESS_ECHO = (".syntax unified\n.cpu cortex-m0plus\n.thumb\n"
                "main:\n  push {r7, lr}\nloop:\n  bl getchar\n  bl putchar\n  b loop\n")


class ImageTest(unittest.TestCase):
    def test_addresses_mirror_picosim(self):
        src = os.path.join(EX, '04_memory.s')
        sim = SimSide(src)
        hw = img.build(src, sim.prog)
        chunks = dict(hw.chunks)
        self.assertEqual(sorted(chunks), [0x20000000, img.BENCH_TABLE, img.HW_EXTRA, 0x20020000,
                                          0x20042000 - img.STACK_KEEP])
        self.assertEqual(hw.halt_addr, 0x10000006)   # _start's BKPT, where main returns
        self.assertEqual(set(hw.calls), set(img.OS_CALLS))
        for name, addr in hw.symbols.items():
            self.assertEqual(sim.prog.label_map.get(name, addr), addr)
        # the main pointer the hardware OS reads, in the chip's copy of the flash
        code = chunks[0x20020000]
        self.assertEqual(int.from_bytes(code[0xFC:0x100], 'little'), img.to_hw(sim.prog.main_addr) | 1)
        # the program's data at the same SRAM addresses as in picosim
        self.assertEqual(chunks[0x20000000][:0x14], sim.prog.image[0x20000000:0x20000014])
        self.assertEqual(hw.compare[1], (0x20000000, 0x20001000))

    def test_timed_os_keeps_the_program_and_the_offsets(self):
        src = os.path.join(EX, '06_echo.s')
        sim = SimSide(src)
        plain, timed = img.build(src, sim.prog), img.build(src, sim.prog, timed=True)
        self.assertIsNone(plain.timed)
        self.assertEqual(set(timed.timed), {'go', 'putchar', 'getchar', 'end'})
        self.assertEqual(plain.calls, timed.calls)
        p, t = dict(plain.chunks), dict(timed.chunks)
        self.assertEqual(p[0x20020000][0x100:], t[0x20020000][0x100:])   # the program is the same
        self.assertNotEqual(p[0x20020000][:0x100], t[0x20020000][:0x100])   # the OS is not
        self.assertNotEqual(p[img.HW_EXTRA], t[img.HW_EXTRA])

    def test_programs_with_regions_are_told_apart(self):
        self.assertTrue(uses_bench(os.path.join(ROOT, 'hwtests', 'b01_alu_timing.s')))
        self.assertFalse(uses_bench(os.path.join(EX, '06_echo.s')))
        with tempfile.NamedTemporaryFile('w', suffix='.s', delete=False) as f:
            f.write("@ bl bench_start in a comment\n/* bench_stop */\nmain: bx lr // bench_start\n")
        try:
            self.assertFalse(uses_bench(f.name))
        finally:
            os.remove(f.name)

    def test_mapping(self):
        self.assertTrue(img.same(0x10000104, 0x20020104))    # code moves
        self.assertTrue(img.same(0x20042000, 0x20042000))    # data and the stack do not
        self.assertTrue(img.same(5, 5))
        self.assertFalse(img.same(5, 6))
        self.assertFalse(img.same(0x1000C000, 0x2002C000))   # outside the copied 48 KiB
        self.assertEqual(img.to_sim(0x20020104), 0x10000104)
        self.assertEqual(img.to_sim(0x20041FF8), 0x20041FF8)
        self.assertEqual(img.to_sim(0xD0000000), 0xD0000000)
        self.assertEqual(img.to_hw(0x10000100), 0x20020100)
        self.assertEqual(img.to_hw(0x20000010), 0x20000010)

    def test_suite_headers(self):
        tests = suite.tests()
        self.assertGreaterEqual(len(tests), 15)
        kinds = {t['kind'] for t in tests}
        self.assertEqual(kinds, {'trace', 'bench'})
        for t in tests:
            self.assertTrue(t['title'] and t['about'], t['path'])

    def test_suite_says_why_it_calls_the_os(self):
        # every test that calls the built-in OS says why in its @ Calls line
        for t in suite.tests():
            with open(t['path']) as f:
                calls = re.search(r'\bbl\s+(putchar|getchar|bench_)', f.read()) is not None
            self.assertEqual(bool(t['calls']), calls, t['path'])


@unittest.skipUnless(HAVE_STANDIN, "the stand-in needs Unicorn (pip install unicorn)")
class StandInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from picosim.hwtest.target import Target
        cls.t = Target('standin')

    @classmethod
    def tearDownClass(cls):
        cls.t.close()

    def tearDown(self):
        # undo any sabotage
        self.t.standin.chip.__class__ = Chip

    def test_whole_suite_is_identical(self):
        for info in suite.tests():
            if info['kind'] == 'bench':
                s = Bench(self.t, info['path']).run()
            else:
                s = Lockstep(self.t, info['path'], info['input']).run()
            self.assertEqual(s['verdict'], 'identical', (info['path'], s.get('note'), s.get('diff_rows')))

    def test_examples_are_identical(self):
        from picosim.hwtest.dual import DualRun, uses_core1
        for p in sorted(glob.glob(os.path.join(EX, '*.s'))):
            if uses_core1(p):
                # two cores: no step-by-step trace; the final state is compared (E8)
                with self.assertRaises(TestError):
                    Lockstep(self.t, p, 'hi\n', max_steps=800).run()
                s = DualRun(self.t, p, 'hi\n').run()
                self.assertEqual(s['verdict'], 'identical', (p, s['note']))
                continue
            with open(p) as f:
                if '.global isr_' in f.read():
                    # interrupt-driven: Testing refuses it, saying why (not traced yet)
                    with self.assertRaises(TestError):
                        Lockstep(self.t, p, 'hi\n', max_steps=800).run()
                    continue
            s = Lockstep(self.t, p, 'hi\n', max_steps=800).run()
            # a program that never ends (Blink) agrees as far as the cap: bounded, not identical
            want = 'bounded' if s['end'] == 'limit' else 'identical'
            self.assertEqual(s['verdict'], want, p)
            self.assertEqual(s['output']['sim'], s['output']['hw'])

    def test_calibration(self):
        cal = calibrate(self.t, force=True)
        self.assertEqual(cal['overhead'], {0: PREDICTED_OVERHEAD, 2: PREDICTED_OVERHEAD})
        self.assertTrue(cal['steady'])

    def test_call_calibration(self):
        cal = calibrate_calls(self.t, force=True)
        self.assertEqual(cal['overhead'], {0: PREDICTED_CALL_OVERHEAD, 2: PREDICTED_CALL_OVERHEAD})
        self.assertTrue(cal['steady'])

    def test_a_program_without_regions_is_timed_in_stretches(self):
        s = Bench(self.t, os.path.join(EX, '01_hello.s')).run()
        self.assertEqual(s['verdict'], 'identical')
        self.assertTrue(s['stretches'])
        self.assertEqual(s['end'], 'halted')
        names = [r['name'] for r in s['regions']]
        self.assertEqual(names[0], 'start of main → putchar')
        self.assertEqual(names[-1], 'after putchar → main returns')
        self.assertEqual(s['output']['sim'], s['output']['hw'])
        r = s['regions'][1]
        start, stop = r['systick']
        self.assertEqual(start - stop - r['over'], r['hw'])
        self.assertIn(f"{start} − {stop} = {r['raw']}", r['os']['how'])

    def test_a_program_that_never_ends_stops_after_the_limit(self):
        # an echo loop that ignores the end of input (06_echo.s now stops there)
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, 'endless_echo.s')
            with open(src, 'w') as f:
                f.write(ENDLESS_ECHO)
            s = Bench(self.t, src, 'hi\n').run()
        self.assertEqual(s['verdict'], 'identical')
        self.assertEqual((s['end'], s['sim_end']), ('limit', 'limit'))
        self.assertEqual(len(s['regions']), STRETCH_MAX)
        self.assertEqual(s['output']['sim'], s['output']['hw'])

    def test_a_slow_instruction_shows_in_a_stretch(self):
        orig = Chip._cost

        def slow_adds(chip, hw1, hw2, taken):              # ADDS Rd, Rn, Rm
            return orig(chip, hw1, hw2, taken) + (1 if (hw1 & 0xFE00) == 0x1800 else 0)
        try:
            Chip._cost = slow_adds
            calibrate_calls(self.t, force=True)          # the calibration has no ADDS
            s = Bench(self.t, os.path.join(EX, '02_add.s')).run()
        finally:
            Chip._cost = orig
        self.assertEqual(s['verdict'], 'different')
        self.assertEqual([r['diff'] for r in s['regions']], [1, 0, 0])

    def _sabotage(self, after_step):
        """Make the stand-in's chip call after_step(chip, pc) after each instruction."""
        class Bad(Chip):
            def step(self):
                pc = self.pc()
                r = Chip.step(self)
                if r == 'ok':
                    after_step(self, pc)
                return r
        self.t.standin.chip.__class__ = Bad

    def test_a_wrong_register_is_found_and_resynced(self):
        src = os.path.join(EX, '02_add.s')
        sim = SimSide(src)
        target = sim.prog.label_map.get('main') or sim.prog.main_addr
        bad_at = img.to_hw(target + 6)            # adds r2, r0, r1

        def corrupt(chip, pc):
            if pc == bad_at:
                chip.write_reg(2, chip.read_reg(2) ^ 0x100)
        self._sabotage(corrupt)
        L = Lockstep(self.t, src)
        s = L.run()
        self.assertEqual(s['verdict'], 'different')
        bad = [r for r in L.rows if r['status'] == 'diff']
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0]['diffs'], ['R2'])
        self.assertEqual(bad[0]['addr'], target + 6)
        self.assertEqual(s['end'], 'halted')       # picosim took the chip's value and went on
        self.assertEqual(s['output']['sim'], s['output']['hw'])

    def test_an_early_difference_fails_a_capped_run(self):
        src = os.path.join(EX, '03_count_loop.s')

        def corrupt(chip, pc):
            chip.write_reg(7, chip.read_reg(7) + 1)
        self._sabotage(corrupt)
        s = Lockstep(self.t, src, max_steps=2).run()
        self.assertEqual(s['end'], 'limit')
        self.assertEqual(s['verdict'], 'different')
        self.assertTrue(s['headline'].startswith('Different'))

    def test_a_full_run_is_complete_agreement(self):
        s = Lockstep(self.t, os.path.join(EX, '03_count_loop.s')).run()
        self.assertEqual((s['verdict'], s['steps'], s['counts']['call']), ('identical', 43, 6))
        self.assertEqual(s['normalization']['os_calls'], 6)
        self.assertEqual(s['provenance']['evidence'], 'standin')

    def test_stop_at_first_difference(self):
        src = os.path.join(EX, '03_count_loop.s')

        def corrupt(chip, pc):
            chip.write_reg(7, chip.read_reg(7) + 1)
        self._sabotage(corrupt)
        s = Lockstep(self.t, src, stop_on_diff=True).run()
        self.assertEqual(s['end'], 'diff')
        self.assertEqual(s['counts']['diff'], 1)

    def test_a_wrong_store_is_found(self):
        src = os.path.join(EX, '04_memory.s')

        def corrupt(chip, pc):
            hw1 = int.from_bytes(chip.uc.mem_read(pc, 2), 'little')
            if (hw1 & 0xF800) == 0x6000:          # STR Rt, [Rn, #imm]
                rn, imm = (hw1 >> 3) & 7, ((hw1 >> 6) & 0x1F) * 4
                a = chip.read_reg(rn) + imm
                if 0x20000000 <= a < 0x20042000:                   # the program's data only
                    chip.write_mem(a, bytes([chip.read_mem(a, 1)[0] ^ 1]))
        self._sabotage(corrupt)
        L = Lockstep(self.t, src)
        s = L.run()
        mem_rows = [r for r in L.rows if any(d.startswith('[') for d in r.get('diffs', []))]
        self.assertTrue(mem_rows)
        self.assertEqual(s['verdict'], 'different')

    def test_a_different_input_pin_is_io(self):
        src = os.path.join(ROOT, 'hwtests', 't10_gpio.s')

        def corrupt(chip, pc):
            # every pin but the test's reads high on this "board"
            chip.gpio._ext = [True if i not in (21, 22) else None for i in range(30)]
            chip.gpio._update()                  # what set_external does after each pin
        self._sabotage(corrupt)
        L = Lockstep(self.t, src)
        s = L.run()
        self.assertGreater(s['counts']['io'], 0)
        self.assertEqual(s['counts']['diff'], 0)
        self.assertEqual(s['verdict'], 'identical')

    def test_the_debugger_cannot_reach_the_sio(self):
        # as on the RP2040 (the SIO is on the cores' I/O port): Testing must
        # set and read it with code run on the core
        from picosim.hwtest.rsp import RSPError
        with self.assertRaises(RSPError):
            self.t.rsp.read_mem(0xD0000010, 4)
        with self.assertRaises(RSPError):
            self.t.rsp.write32(0xD0000028, 1)
        self.t.reset_halt()
        self.t.run_code(bytes.fromhex('8161' '00be'), {0: 0xD0000000 + 0x14 - 0x18, 1: 1 << 3})  # OUT_SET bit 3
        self.assertEqual(self.t.read_sio(), (1 << 3, 0))

    def test_registers_are_written_at_their_size(self):
        # OpenOCD drops the connection on "gdb sent 32 bits for a 1-bit
        # register (primask)"; the stand-in does too
        r = self.t.rsp
        r.write_reg(r.regnum('primask'), 1)
        self.assertEqual(r.read_reg(r.regnum('primask')) & 1, 1)
        r.write_reg(r.regnum('primask'), 0)
        s = Lockstep(self.t, os.path.join(ROOT, 'hwtests', 't06_high_registers.s')).run()
        self.assertEqual(s['verdict'], 'identical')

    def test_a_connection_out_of_step_is_remade(self):
        # a stray answer (as when a keep-alive was taken for one) puts every
        # later answer one behind: picosim must notice and start afresh
        from picosim.hwtest.session import Session
        sess = Session()
        sess.target = self.t
        n = {'steps': 0}

        def stray(chip, pc):
            n['steps'] += 1
            if n['steps'] == 15:
                self.t.standin._send('OK')
        self._sabotage(stray)
        tests = [{'path': os.path.join(EX, '03_count_loop.s'), 'kind': 'trace'},
                 {'path': os.path.join(EX, '02_add.s'), 'kind': 'trace'}]
        sess.run(tests)
        sess.thread.join(60)
        msgs = sess.drain(10000)
        verdicts = [m['summary']['verdict'] for m in msgs if m['event'] == 'summary']
        self.assertEqual(verdicts, ['identical', 'identical'], [m for m in msgs if m['event'] == 'error'])
        self.assertTrue(any(m.get('retry') for m in msgs if m['event'] == 'start'))

    def test_a_lost_connection_is_remade(self):
        from picosim.hwtest.session import Session
        sess = Session()
        sess.target = self.t
        src = os.path.join(EX, '03_count_loop.s')
        n = {'steps': 0}

        def drop(chip, pc):
            n['steps'] += 1
            if n['steps'] == 10:
                self.t.standin.conn.close()      # the server hangs up mid-test
        self._sabotage(drop)
        sess.run([{'path': src, 'kind': 'trace'}])
        sess.thread.join(60)
        msgs = sess.drain(10000)
        events = [m['event'] for m in msgs]
        self.assertIn('summary', events, msgs[-3:])
        self.assertTrue(any(m.get('retry') for m in msgs if m['event'] == 'start'))
        summary = next(m['summary'] for m in msgs if m['event'] == 'summary')
        self.assertEqual(summary['verdict'], 'identical')

    def test_a_slow_instruction_shows_in_the_benchmark(self):
        src = os.path.join(ROOT, 'hwtests', 'b01_alu_timing.s')
        orig = Chip._cost

        def slow_muls(chip, hw1, hw2, taken):
            return orig(chip, hw1, hw2, taken) + (1 if (hw1 & 0xFFC0) == 0x4340 else 0)
        try:
            Chip._cost = slow_muls
            s = Bench(self.t, src).run()
        finally:
            Chip._cost = orig
        by = {r['name']: r for r in s['regions']}
        self.assertEqual(by['MULS Rd, Rn, Rd x 64']['diff'], 64)
        self.assertEqual(by['MULS Rd, Rn, Rd x 64']['per'], 1.0)
        self.assertEqual(by['ADDS Rd, Rn, Rm x 64']['diff'], 0)

    def test_os_calls_are_explained(self):
        rows = []
        Lockstep(self.t, os.path.join(EX, '06_echo.s'), 'a', max_steps=200,
                 emit=lambda what, data: rows.append(data) if what == 'step' else None).run()
        calls = [r['os'] for r in rows if r['status'] == 'call']
        self.assertTrue(calls)
        for c in calls:
            self.assertEqual(set(c), {'name', 'what', 'how', 'why', 'when'})
        gets = [c for c in calls if c['name'] == 'getchar']
        self.assertIn("'a'", gets[0]['what'])
        self.assertIn('0xFFFFFFFF', gets[1]['what'])          # the input has run out
        self.assertIn('Call 2 to getchar', gets[1]['when'])
        put = next(c for c in calls if c['name'] == 'putchar')
        self.assertIn('svc #2, bx lr', put['how'])
        self.assertIn('0x20020010', put['how'])               # putchar's address on the chip

    def test_bench_regions_explain_the_systick_reads(self):
        s = Bench(self.t, os.path.join(ROOT, 'hwtests', 'b01_alu_timing.s')).run()
        r = s['regions'][1]
        start, stop = r['systick']
        self.assertEqual(start - stop - r['over'], r['hw'])
        self.assertIn(f"{start} − {stop} = {r['raw']}", r['os']['how'])
        self.assertIn(f"0x{img.BENCH_TABLE + 0x10:08X}", r['os']['how'])   # region 2's slot in BENCH_TABLE
        self.assertIn(f"bench_stop on line {r['stop_line']}", r['os']['when'])


@unittest.skipUnless(HAVE_STANDIN, "the stand-in needs Unicorn (pip install unicorn)")
class VerdictTest(unittest.TestCase):
    """RES-05: a trace is complete, bounded, inconclusive or different."""

    def test_states(self):
        from picosim.hwtest.lockstep import verdict, headline
        self.assertEqual(verdict(True, 'halted', 43), 'identical')
        self.assertEqual(verdict(True, 'fault', 5), 'identical')
        self.assertEqual(verdict(True, 'limit', 2), 'bounded')
        self.assertEqual(verdict(True, 'limit', 0), 'inconclusive')
        self.assertEqual(verdict(True, 'stopped', 7), 'inconclusive')
        self.assertEqual(verdict(False, 'limit', 2), 'different')
        self.assertEqual(verdict(False, 'halted', 43), 'different')
        self.assertEqual(verdict(True, 'diff', 3), 'different')
        self.assertEqual(headline('bounded', 'limit', 2), "Agreement through 2 steps · step limit reached")
        self.assertIn("Complete agreement", headline('identical', 'halted', 43))

    def test_old_results_are_unknown(self):
        # a result saved before results carried provenance is reported as unknown
        from picosim.hwtest.session import report_data, report_markdown
        old = {'title': 'Old', 'kind': 'bench', 'source': '/home/someone/old.s', 'verdict': 'identical',
               'regions': [{'name': 'r', 'sim': 4, 'hw': 4, 'diff': 0}], 'calibration': None}
        data = report_data([old])
        r = data['results'][0]
        self.assertEqual(r['provenance']['evidence'], 'unknown')
        self.assertEqual(r['source'], 'old.s')
        md = report_markdown(data)
        self.assertIn('Unknown', md)
        self.assertNotIn('/home/someone', md + json.dumps(data))
        self.assertNotIn('RP2040 cycles', md)

    def test_source_names(self):
        from picosim.hwtest.provenance import source_name
        self.assertEqual(source_name(os.path.join(ROOT, 'hwtests', 'b03_branch_timing.s')),
                         'hwtests/b03_branch_timing.s')
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(source_name(os.path.join(d, 'a', 'b', 'mine.s')), 'mine.s')


class _FakeTarget:
    """A different, physical target connected later (nothing is run on it)."""
    kind = 'openocd'
    description = "RP2040 through OpenOCD (openocd, SWD)"
    calibration = {'overhead': {0: 99}, 'predicted': 21, 'steady': True}
    log_path = ''
    args = ('127.0.0.1', 3333, None, 5000)

    def close(self):
        pass


@unittest.skipUnless(HAVE_STANDIN, "the stand-in needs Unicorn (pip install unicorn)")
class ProvenanceTest(unittest.TestCase):
    """RES-01, RES-03, RES-05 and SEC-03 through the Session and the CLI."""

    def _session_run(self, tests, max_steps=20000):
        from picosim.hwtest.session import Session
        s = Session()
        s.connect('standin')
        s.thread.join()
        self.assertTrue(s.target, s.error)
        s.run(tests, max_steps=max_steps)
        s.thread.join(120)
        s.drain()
        return s

    def test_a_result_keeps_its_own_target_and_calibration(self):
        with tempfile.TemporaryDirectory() as d:
            nested = os.path.join(d, 'scratch', 'nested')
            os.makedirs(nested)
            src = os.path.join(nested, 'b03_branch_timing.s')
            with open(os.path.join(ROOT, 'hwtests', 'b03_branch_timing.s')) as f, open(src, 'w') as g:
                g.write(f.read())
            s = self._session_run([{'path': src, 'kind': 'bench'}])
            exports = [s.export(os.path.join(d, 'now.md'))]
            s.disconnect()
            exports.append(s.export(os.path.join(d, 'after_disconnect.md')))
            s.target = _FakeTarget()            # "connected" to another board
            exports.append(s.export(os.path.join(d, 'after_reconnect.md')))
            s.target = None
            provs, mds = [], []
            for md, js in exports:
                with open(js) as f:
                    data = json.load(f)
                with open(md) as f:
                    text = f.read()
                mds.append(text)
                r = data['results'][0]
                p = r['provenance']
                provs.append(p)
                self.assertEqual(p['evidence'], 'standin')
                self.assertIn('Stand-in', p['target']['description'])
                self.assertEqual(p['calibration']['overhead'], {'0': 21, '2': 21})
                self.assertIn('not a measurement', p['calibration']['status'])
                self.assertEqual(data['targets'], [p['target']['description']])
                # SEC-03: a readable name and the digests, never the local path
                self.assertEqual(r['source'], 'b03_branch_timing.s')
                self.assertEqual(p['source']['name'], 'b03_branch_timing.s')
                self.assertEqual(len(p['source']['sha256']), 64)
                self.assertTrue(r['image'])
                self.assertNotIn(d, text + json.dumps(data))
                self.assertNotIn(os.path.expanduser('~'), text + json.dumps(data))
                # the stand-in is never called the chip
                self.assertNotIn('RP2040 cycles', text)
                self.assertNotIn('measured on the chip', text)
                self.assertIn('| stand-in |', text)
                self.assertIn('stand-in cycles', text)
                self.assertIn("not a measurement", text)
                self.assertIn(p['run_id'], text)
                self.assertIn(p['source']['sha256'], text)
            self.assertEqual(provs[0], provs[1])
            self.assertEqual(provs[0], provs[2])
            # the local path only when asked for, and the file still runs from where it is
            s.target = None
            md, js = s.export(os.path.join(d, 'local.md'), local_paths=True)
            with open(js) as f:
                self.assertEqual(json.load(f)['results'][0]['source_path'], os.path.abspath(src))
            self.assertTrue(os.path.exists(s.order[0]))

    def test_bounded_and_complete_traces(self):
        src = os.path.join(EX, '03_count_loop.s')
        s = self._session_run([{'path': src, 'kind': 'trace'}], max_steps=2)
        r = s.results[src]
        self.assertEqual(r['verdict'], 'bounded')
        self.assertEqual(r['headline'], "Agreement through 2 steps · step limit reached")
        self.assertEqual((r['stop']['reason'], r['rows_compared']), ('limit', 2))
        with tempfile.TemporaryDirectory() as d:
            md, js = s.export(os.path.join(d, 'capped.md'))
            with open(md) as f:
                text = f.read()
            self.assertIn("Agreement through 2 steps · step limit reached", text)
            # RES-03: the code mapping, data and stack unchanged
            self.assertIn("0x10000100 in picosim and 0x20020100 on the stand-in", text)
            self.assertIn("are at the same addresses on both", text)
            with open(js) as f:
                p = json.load(f)['results'][0]['provenance']
            self.assertEqual(p['address_map']['code']['program_start'], {'picosim': 0x10000100, 'chip': 0x20020100})
            self.assertEqual(p['address_map']['same_on_both'], {'data': 0x20000000, 'stack_top': 0x20042000})
        s.disconnect()

    def test_cli_exit_status_and_headline(self):
        import contextlib
        import io
        from picosim.hwtest.__main__ import main
        src = os.path.join(EX, '03_count_loop.s')
        with tempfile.TemporaryDirectory() as d:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(['--target', 'standin', '--max-steps', '2', src, '--report', os.path.join(d, 'r.md')])
            self.assertEqual(code, 3, out.getvalue())
            self.assertIn("BOUNDED  Agreement through 2 steps · step limit reached", out.getvalue())
            self.assertIn("0x20020100 on the stand-in", out.getvalue())
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--target', 'standin', '--max-steps', '2', '--accept-bounded', src]), 0)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(['--target', 'standin', src]), 0)
            self.assertIn("IDENTICAL  Complete agreement · 43 steps", out.getvalue())
            self.assertIn("6 OS calls", out.getvalue())


class ServerTest(unittest.TestCase):
    def test_hw_commands(self):
        import threading
        from picosim.server import Server
        srv = Server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        s = socket.create_connection(('127.0.0.1', srv.port))
        s.settimeout(30)
        s.sendall((json.dumps({'cmd': 'hello', 'token': srv.token}) + '\n').encode())
        buf = b''

        def send(**m):
            s.sendall((json.dumps(m) + '\n').encode())

        def until(pred, limit=60):
            nonlocal buf
            end = time.time() + limit
            while time.time() < end:
                while b'\n' not in buf:
                    buf += s.recv(1 << 20)
                line, buf = buf.split(b'\n', 1)
                m = json.loads(line)
                if pred(m):
                    return m
            raise AssertionError("timed out")

        send(cmd='hw_info')
        info = until(lambda m: m.get('type') == 'hw' and m.get('event') == 'info')
        self.assertTrue(info['standin'])
        self.assertTrue(info['suite'])
        send(cmd='hw_connect', kind='standin')
        st = until(lambda m: m.get('event') == 'status' and not m.get('busy'))
        self.assertIn('Stand-in', st['connected'])
        t01 = os.path.join(ROOT, 'hwtests', 't08_algorithms.s')
        send(cmd='hw_run', tests=[{'path': t01, 'kind': 'trace'}])
        steps = 0
        while True:
            m = until(lambda m: m.get('type') == 'hw' and m.get('event') in ('steps', 'summary', 'error'))
            self.assertNotEqual(m['event'], 'error', m)
            if m['event'] == 'steps':
                steps += len(m['rows'])
            else:
                break
        self.assertEqual(m['summary']['verdict'], 'identical')
        self.assertEqual(steps, m['summary']['steps'])
        until(lambda m: m.get('event') == 'done')
        with tempfile.TemporaryDirectory() as d:
            send(cmd='hw_export', path=os.path.join(d, 'report.md'))
            m = until(lambda m: m.get('event') == 'exported')
            with open(m['paths'][0]) as f:
                self.assertIn('Small programs', f.read())
            with open(m['paths'][1]) as f:
                self.assertEqual(json.load(f)['results'][0]['verdict'], 'identical')
        # run the whole suite again, twice, straight after: the same results
        tests = [{'path': t['path'], 'kind': t['kind']} for t in suite.tests()]
        for _ in range(2):
            send(cmd='hw_run', tests=tests)
            verdicts = []
            while True:
                m = until(lambda m: m.get('type') == 'hw' and m.get('event') in ('summary', 'error', 'done'))
                self.assertNotEqual(m['event'], 'error', m)
                if m['event'] == 'done':
                    break
                verdicts.append(m['summary']['verdict'])
            self.assertEqual(verdicts, ['identical'] * len(tests))
        send(cmd='hw_disconnect')
        until(lambda m: m.get('event') == 'status' and not m.get('connected'))
        s.close()

    def test_two_processes_at_once(self):
        # Testing in the GUI and a command-line run at the same time: they
        # build the same files and must neither break each other's builds
        # nor write into each other's logs
        import subprocess
        import sys
        cmd = [sys.executable, '-m', 'picosim.hwtest', '--target', 'standin']
        procs = [subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                 for _ in range(2)]
        outs = [p.communicate(timeout=300)[0] for p in procs]
        for p, out in zip(procs, outs):
            self.assertEqual(p.returncode, 0, out[-2000:])
            # a benchmark on the stand-in reads MODEL ONLY (its cycles are
            # picosim's own model on both sides), every other test IDENTICAL
            verdicts = re.findall(r'^  (IDENTICAL|MODEL ONLY)  ', out, re.M)
            self.assertEqual(len(verdicts), len(suite.tests()), out[-2000:])
            self.assertIn('MODEL ONLY', verdicts)


if __name__ == '__main__':
    unittest.main()
