"""picosim against the recorded hardware facts (hwfacts/), with no board.

Replays every record in hwfacts/replay/ in picosim and fails on a
difference that hwfacts/known_differences.json does not list.  Skipped while
hwfacts/ has no real-chip data.  The checker itself is tested on the
stand-in: a capture from it, replayed, must show only the differences
picosim and Unicorn are known to have."""

import glob
import os
import tempfile
import unittest

from picosim.discover import check
from picosim.discover.replay import HWFACTS

try:
    from picosim.hwtest.standin import available
    HAVE_STANDIN = available()
except ImportError:
    HAVE_STANDIN = False


def h(*hws):
    return b''.join(x.to_bytes(2, 'little') for x in hws)


class HardwareFactsTest(unittest.TestCase):
    @unittest.skipUnless(glob.glob(os.path.join(HWFACTS, 'replay', '*.json')),
                         "no real-chip replay data in hwfacts/replay yet")
    def test_picosim_matches_the_chip(self):
        res, files = check.check_replays()
        if res.new:
            self.fail("picosim differs from the RP2040 in ways not yet known:\n" +
                      check.report(res, sources=files))


class ReplayTest(unittest.TestCase):
    """What the replay sets up and compares (2026-11-11: 12,318 of B1/B2's
    cases differed from the chip because of the replay, not picosim)."""

    def case(self, code, **kw):
        from picosim.discover import runner as R
        c = R.make_case(1, code, **kw)
        c['code_bytes'] = code
        return c

    def run_case(self, code, **kw):
        from picosim.discover import formats as F
        from picosim.discover import replay
        return replay.run(self.case(code, **kw), F.LAYOUTS['hi'], 0)

    def test_students_still_stop_at_a_rom_store(self):
        from picosim._picosim_core import CPUCore
        self.assertTrue(CPUCore().rom_store_stop)

    def test_a_rom_store_is_dropped_and_the_rest_compared(self):
        from picosim.discover import replay
        # stmia r0!, {r1}: into ROM; the writeback must still happen
        r = self.run_case(h(0xC002), regs=[0x5D4, 0x12345678])
        self.assertEqual(r['end'][0], 'fell-through')
        self.assertEqual(r['rom_stores'], 1)
        self.assertEqual(r['regs'][0], 0x5D8)
        self.assertEqual(r['core'].get_mem_slice(0x5D4, 4), replay.rom()[0x5D4:0x5D8])

    def test_unset_memory_is_marked_with_its_address(self):
        from picosim.discover import formats as F
        from picosim.discover import replay
        lay = F.LAYOUTS['hi']
        r = self.run_case(h(0x9801, 0xBC06))              # ldr r0, [sp, #4]; pop {r1, r2}
        self.assertEqual(replay.unset_addr(r['regs'][0]), lay['PSP_DEFAULT'] + 4)
        self.assertEqual(replay.unset_addr(r['regs'][1]), lay['PSP_DEFAULT'])
        self.assertIsNone(replay.unset_addr(0x20017467))
        self.assertIsNone(replay.unset_addr(0))

    def test_the_agents_frame_is_below_the_psp(self):
        # sub sp, #32; ldr r0, [sp]; ldr r1, [sp, #24]: the frame's R0 and PC
        from picosim.discover import formats as F
        r = self.run_case(h(0xB088, 0x9800, 0x9906), regs=[0x1234])
        self.assertEqual(r['regs'][0], 0x1234)
        self.assertEqual(r['regs'][1], F.LAYOUTS['hi']['SLOT'])

    def test_known_entries_can_match_the_encoding(self):
        table = [{'class': 'faults', 'name': r'^POP \{list\}$', 'code': '^00bc$', 'reason': 'x'}]
        self.assertTrue(check.is_known('faults', 'POP {list}', 'the chip branches', table, '00bc'))
        self.assertIsNone(check.is_known('faults', 'POP {list}', 'the chip branches', table, '01bc'))

    @unittest.skipUnless(os.path.exists(os.path.join(HWFACTS, 'replay', 'encodings-B1.json')),
                         "no B1 replay data")
    def test_real_b1_cases_that_used_to_differ(self):
        from picosim.discover import formats as F
        from picosim.discover.facts import read_replay
        recs, _ = read_replay(os.path.join(HWFACTS, 'replay', 'encodings-B1.json'))
        want = {0x6060: check.NOTE_ROM,       # str r0, [r4, #4]: into ROM
                0x9800: check.NOTE_UNSET,     # ldr r0, [sp]: the stack above the frame
                0xBC01: check.NOTE_UNSET}     # pop {r0}
        for c, r in recs:
            hw = int.from_bytes(c['code_bytes'][:2], 'little')
            if hw in want:
                notes = []
                st = check.compare(c, r, F.LAYOUTS['hi'], 0, notes=notes)
                self.assertEqual(st[0], 'match', (hex(hw), st))
                self.assertIn(want.pop(hw), notes)
        self.assertEqual(want, {})

    @unittest.skipUnless(all(os.path.exists(os.path.join(HWFACTS, 'replay', f'encodings-{b}.json'))
                             for b in ('B1', 'B4', 'B5')), "no B1/B4/B5 replay data")
    def test_real_hardfaults_after_a_branch_are_compared(self):
        """The chip took a HardFault where the case branched to (stacked PC
        outside the slot and sled): picosim must stop at the same address
        with the same registers, flags and Thumb bit.  A fetch from a region
        in an execute-never region (the APB, the system region) is compared
        too; a lockup records no state and stays pending."""
        import copy
        from picosim.discover import formats as F
        from picosim.discover.facts import read_replay
        want = {('B1', 18409): 'match',             # blx sp: 0x20040F00, bit 0 clear (INVSTATE)
                ('B1', 18281): 'match',             # bx sp
                ('B1', 51200): 'match',             # ldm r0!, {}: 0x3401D400, bit 0 clear
                ('B1', 52224): 'match',             # ldm r4!, {}: a fetch at 0x46C0E7A8 (faults on a Pico)
                ('B1', 17647): 'match',             # add pc, sp, pc: a fetch from the APB (execute-never)
                ('B4', 1073801584): 'match',       # blx r0: a fetch at 0xE0100000 (execute-never)
                ('B5', 1342233265): check.PENDING[0]}   # mrs: the chip locked up
        for b in ('B1', 'B4', 'B5'):
            recs, meta = read_replay(os.path.join(HWFACTS, 'replay', f'encodings-{b}.json'))
            lay = F.LAYOUTS[meta['layout']]
            sw = 0 if meta['flags'] & F.HF_NO_SCRATCH else meta['scratch_words']
            for c, r in recs:
                if (b, c['id']) not in want:
                    continue
                st = check.compare(c, r, lay, sw)
                self.assertEqual(st[0], want.pop((b, c['id'])), (b, c['id'], st))
                if st[0] == 'match':                # the comparison is not vacuous
                    flips = [('f_xpsr', 1 << 24), ('f_r0', 1), ('f_lr', 4)]
                    if c['id'] not in (52224, 17647, 1073801584):   # fetch cases: a moved PC is Stage 2
                        flips.append(('f_pc', 2))
                    for field, flip in flips:
                        r2 = copy.deepcopy(r)
                        r2[field] ^= flip
                        self.assertEqual(check.compare(c, r2, lay, sw)[0], 'differs', (b, c['id'], field))
        self.assertEqual(want, {})


@unittest.skipUnless(HAVE_STANDIN, "the stand-in needs Unicorn")
class CheckerTest(unittest.TestCase):
    def test_replay_of_a_stand_in_capture(self):
        from picosim.discover import facts as FX
        from picosim.discover import formats as F
        from picosim.discover import runner as R
        from picosim.hwtest.target import Target
        lay = F.LAYOUTS['hi']
        S = lay['SCRATCH']
        cases = [R.make_case(1, h(0x1888), regs=[0, 5, 7]),                       # adds: matches
                 R.make_case(2, h(0x4148), regs=[1, 0xFFFFFFFF], nzcv=0b0010),    # adcs: matches
                 R.make_case(3, h(0x6008), regs=[0xCAFEF00D, S + 8], seed=9),     # str: matches
                 R.make_case(4, h(0xE01E)),                                       # b: matches
                 R.make_case(5, h(0xDF05)),                                       # svc: matches
                 R.make_case(6, h(0xF380, 0x8808), regs=[0x20000F00]),            # msr msp: MSP and PSP banked (Stage 4)
                 R.make_case(7, h(0x4700), regs=[lay['SLED'] + 0x200]),           # bx even: matches (proposal 2)
                 R.make_case(8, h(0x683E, 0xBF00, 0x4348, 0x683D), kind='timing',
                             regs=[3, 4, 0, 0, 0, 0, 0, 0xE000E018]),
                 R.make_case(9, h(0x683E, 0x683D), kind='timing', regs=[0] * 7 + [0xE000E018])]
        t = Target('standin')
        root = tempfile.mkdtemp()
        try:
            run = R.Run.start(t, 'chk', cases, root=root)
            run.go()
            run.close()
        finally:
            t.close()
        recs, state = R.load(run.path)
        res = check.check_records(recs, lay, state['scratch_words'], table=[])
        self.assertEqual(res.counts['match'], 9, check.report(res))
        kinds = {(k[0], k[1], k[2]) for k in res.groups}
        self.assertNotIn(('differs', 'decoder', 'MSR spec_reg,Rn'), kinds)     # MSP and PSP banked (Stage 4)
        # picosim branches and stops at the target, as the chip faults there (S19 proposal 2)
        self.assertNotIn(('differs', 'faults', 'BX Rm'), kinds)
        # a known-differences entry silences it
        res2 = check.check_records(recs, lay, state['scratch_words'],
                                   table=[{'class': 'decoder', 'name': '^MSR'}, {'class': 'faults', 'name': '^BX'}])
        self.assertEqual(res2.new, [])
        # through a replay file and back
        data, meta = FX.write_replay('chk', recs, state, 'standin')
        back, meta2 = FX.read_replay(data[:-len('.bin.gz')] + '.json')
        self.assertEqual([c['id'] for c, _ in back], [c['id'] for c, _ in recs])
        self.assertEqual(back[0][1], recs[0][1])
        os.remove(data)
        os.remove(data[:-len('.bin.gz')] + '.json')


if __name__ == '__main__':
    unittest.main()
