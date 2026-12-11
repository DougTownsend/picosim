"""Direct unit tests for picosim/hwtest/oscalls.py: the Testing window's
explanation of each OS call (putchar, getchar, bench_start/bench_stop, the
stretches between calls), built from a run's own values.  The functions are
pure, so these call them with made-up rows; tests/test_hwtest*.py cover them
inside real runs."""

import unittest

from picosim.hwtest import oscalls
from picosim.hwtest import image as img

KEYS = {'name', 'what', 'how', 'why', 'when'}
PUTCHAR = 0x10000010


class CharTest(unittest.TestCase):
    def test_words_for_a_character(self):
        self.assertEqual(oscalls._char(10), "a new line ('\\n')")
        self.assertEqual(oscalls._char(ord('A')), "'A'")
        self.assertEqual(oscalls._char(32), "' '")
        self.assertEqual(oscalls._char(126), "'~'")
        self.assertEqual(oscalls._char(127), "the byte 0x7F")
        self.assertEqual(oscalls._char(0), "the byte 0x00")
        self.assertEqual(oscalls._char(0xE9), "the byte 0xE9")

    def test_site(self):
        self.assertEqual(oscalls._site(12, 'bl putchar'), "line 12: bl putchar")
        self.assertEqual(oscalls._site(None, 'bl putchar'), "the program")
        self.assertEqual(oscalls._site(0, ''), "the program")


class TraceCallTest(unittest.TestCase):
    def call(self, name, r0_in=0, r0_out=0, insns=('svc #2', 'bx lr'), line=7):
        return oscalls.trace_call(name, 3, line, 'bl ' + name, PUTCHAR, 0x10000120, list(insns), r0_in, r0_out)

    def test_every_routine_gives_every_part(self):
        for name in ('putchar', 'getchar', 'bench_start', 'bench_stop'):
            info = self.call(name)
            self.assertEqual(set(info), KEYS, name)
            self.assertEqual(info['name'], name)
            self.assertTrue(all(info[k] for k in KEYS), name)

    def test_when(self):
        self.assertEqual(self.call('putchar')['when'],
                         "Call 3 to putchar in this run, from line 7: bl putchar. It returns to 10000120.")
        self.assertIn("from the program.", self.call('putchar', line=None)['when'])

    def test_putchar_names_the_character_and_both_addresses(self):
        info = self.call('putchar', r0_in=0x141)               # only the low byte is printed
        self.assertIn("Prints 'A', the character in R0 (0x41).", info['what'])
        self.assertIn(f"{PUTCHAR:08X} and runs svc #2, bx lr", info['how'])
        self.assertIn(f"at 0x{img.to_hw(PUTCHAR):08X} is a BKPT", info['how'])
        self.assertEqual(info['why'], oscalls.CONSOLE_WHY)

    def test_putchar_new_line(self):
        self.assertIn("a new line", self.call('putchar', r0_in=10)['what'])

    def test_getchar_character_and_end_of_input(self):
        self.assertIn("R0 = 0x78, 'x'", self.call('getchar', r0_out=ord('x'))['what'])
        self.assertIn("the input has run out, so R0 = 0xFFFFFFFF (-1, end of input)",
                      self.call('getchar', r0_out=0xFFFFFFFF)['what'])
        self.assertTrue(self.call('getchar')['why'].startswith(oscalls.CONSOLE_WHY))
        self.assertIn("same path on both", self.call('getchar')['why'])

    def test_bench_calls_do_nothing_when_stepping(self):
        self.assertIn("Marks the start of a region", self.call('bench_start', insns=['bx lr'])['what'])
        self.assertIn("Marks the end of a region", self.call('bench_stop')['what'])
        self.assertIn("is just bx lr (bx lr)", self.call('bench_start', insns=['bx lr'])['how'])

    def test_no_os_instructions_ran(self):
        self.assertIn("runs nothing.", self.call('putchar', insns=[])['how'])


class BenchRegionTest(unittest.TestCase):
    ROW = {'k': 1, 'name': 'the loop', 'insns': 23, 'sim': 120, 'systick': [9000, 8870], 'raw': 130,
           'over': 10, 'hw': 120, 'stop_site': 0x10000104, 'line': 5, 'stop_line': 9}

    def test_full_row(self):
        info = oscalls.bench_region(dict(self.ROW), 2)
        self.assertEqual(set(info), KEYS)
        self.assertEqual(info['name'], 'bench_start / bench_stop')
        self.assertIn("They time region 1 (the loop): the 23 instructions between them.", info['what'])
        how = info['how']
        self.assertIn("bench_stop: 120 cycles.", how)
        self.assertIn("(9000) at 0x%08X" % (img.BENCH_TABLE + 4), how)
        self.assertIn("at 0x%08X" % (img.BENCH_TABLE + 8), how)        # region 1's slot
        self.assertIn("9000 − 8870 = 130 cycles, minus 10", how)
        self.assertIn("word-aligned bl bench_stop) = 120 cycles for the region.", how)
        self.assertEqual(info['when'], "Region 1 of 2: bench_start on line 5, bench_stop on line 9. "
                                       "The chip runs the whole program without stopping, so both "
                                       "SysTick reads happen at full speed.")

    def test_halfword_aligned_stop(self):
        info = oscalls.bench_region(dict(self.ROW, stop_site=0x10000106), 2)
        self.assertIn("halfword-aligned", info['how'])

    def test_no_calibration_ends_at_the_raw_count(self):
        info = oscalls.bench_region(dict(self.ROW, over=None), 2)
        self.assertIn("= 130 cycles.", info['how'])
        self.assertNotIn("minus", info['how'])

    def test_not_reported_by_the_chip(self):
        info = oscalls.bench_region({'k': 0, 'sim': None}, 1)
        self.assertIn("did not reach its bench_stop", info['how'])
        self.assertIn("bench_stop. The chip", info['how'])            # no sim count: no ": N cycles"
        self.assertIn("region 0 (region 0): the 0 instructions", info['what'])
        self.assertTrue(info['when'].startswith("Region 0 of 1. The chip"))

    def test_region_with_calls_says_it_is_not_timed_meaningfully(self):
        info = oscalls.bench_region(dict(self.ROW, calls=2), 2)
        self.assertIn("not timed meaningfully", info['when'])


class BenchStretchTest(unittest.TestCase):
    ROW = {'k': 2, 'name': 'main to putchar', 'insns': 40, 'sim': 77, 'systick': [500, 400], 'raw': 100,
           'over': 23, 'hw': 77, 'after': 'main', 'until': 'putchar', 'line': 3, 'stop_line': 8}

    def test_full_row(self):
        info = oscalls.bench_stretch(dict(self.ROW), 3)
        self.assertEqual(set(info), KEYS)
        self.assertEqual(info['name'], 'putchar / getchar as timers')
        self.assertIn("stretch 2 (main to putchar): 40 instructions.", info['what'])
        how = info['how']
        self.assertIn("its end included: 77 cycles.", how)
        self.assertIn("Hw_go, which then calls main reads the SysTick counter", how)
        self.assertIn("(500); putchar, before its BKPT reads it again (400)", how)
        self.assertIn("slot 2 of the table at 0x%08X" % (img.BENCH_TABLE + 16), how)
        self.assertIn("500 − 400 = 100 cycles, minus 23", how)
        self.assertIn("= 77 cycles for the stretch.", how)
        self.assertTrue(info['when'].startswith("Stretch 2 of 3: from line 3 to line 8."))

    def test_start_and_stop_words(self):
        how = oscalls.bench_stretch(dict(self.ROW, after='getchar', until='return'), 3)['how']
        self.assertIn("Getchar, after its BKPT reads", how)
        self.assertIn("the code main returns to, before its final BKPT reads", how)
        how = oscalls.bench_stretch(dict(self.ROW, after='putchar', until='getchar'), 3)['how']
        self.assertIn("Putchar, after its BKPT reads", how)
        self.assertIn("getchar, before its BKPT reads", how)
        how = oscalls.bench_stretch(dict(self.ROW, after=None, until=None), 3)['how']
        self.assertIn("The OS reads", how)

    def test_not_reported(self):
        info = oscalls.bench_stretch({'k': 0, 'sim': 5}, 1)
        self.assertIn(": 5 cycles. The chip did not report this stretch", info['how'])
        self.assertTrue(info['when'].startswith("Stretch 0 of 1. The chip stops"))

    def test_no_calibration(self):
        info = oscalls.bench_stretch(dict(self.ROW, hw=None), 3)
        self.assertIn("= 100 cycles.", info['how'])


class OnTargetTest(unittest.TestCase):
    def test_standin_says_so_without_changing_the_original(self):
        info = {'name': 'putchar', 'how': 'picosim: ...'}
        out = oscalls.on_target(info, 'standin')
        self.assertTrue(out['how'].startswith(oscalls.STANDIN_NOTE))
        self.assertTrue(out['how'].endswith('picosim: ...'))
        self.assertEqual(info['how'], 'picosim: ...')

    def test_chip_and_empty(self):
        info = {'how': 'x'}
        self.assertIs(oscalls.on_target(info, 'openocd'), info)
        self.assertIsNone(oscalls.on_target(None, 'standin'))
        self.assertEqual(oscalls.on_target({}, 'standin'), {})


if __name__ == '__main__':
    unittest.main()
