"""Review 2026-11-29, agent "research": the CLI's reg command (A2), the
--trace-json trace (H1), the generated cycle table (E5) and the hwfacts
provenance metadata (H2)."""

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, 'examples')
HW = os.path.join(ROOT, 'hwfacts')
sys.path.insert(0, ROOT)

from picosim import timing, cycles


class _Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='picosim-research-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = dict(os.environ, PICOSIM_BUILD_DIR=os.path.join(self.tmp, 'build'))

    def cli(self, *args, inp=None):
        return subprocess.run([sys.executable, '-m', 'picosim.sim', *args], input=inp,
                              capture_output=True, text=True, timeout=120, env=self.env, cwd=self.tmp)


class RegCommandTest(_Cli):
    def test_negative_and_odd_values(self):
        r = self.cli('-q', os.path.join(EX, '01_hello.s'),
                     inp='reg r0 -1\nreg pc 0x10000101\nreg r1 0x100000000\nreg r2 -0x80000001\n'
                         'reg r3 4294967295\np\nq\n')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('Traceback', r.stdout + r.stderr)
        self.assertIn('r0 = 0xFFFFFFFF', r.stdout)
        # the PC keeps halfword addresses: the echo is what was stored
        self.assertIn('pc = 0x10000100', r.stdout)
        self.assertNotIn('pc = 0x10000101', r.stdout)
        self.assertIn('does not fit in a 32-bit register', r.stdout)
        self.assertEqual(r.stdout.count('does not fit'), 2)
        self.assertIn('r3 = 0xFFFFFFFF', r.stdout)
        self.assertIn('r0: FFFFFFFF', r.stdout)       # p shows the stored value


class TraceJsonTest(_Cli):
    def trace(self, *args):
        out = os.path.join(self.tmp, 't.jsonl')
        r = self.cli('-q', '--trace-json', out, *args)
        with open(out) as f:
            lines = [json.loads(x) for x in f]
        return r, lines

    def test_header_records_and_totals(self):
        from picosim.loader import load_program
        r, lines = self.trace(os.path.join(EX, '03_count_loop.s'))
        self.assertEqual((r.returncode, r.stdout), (0, '12345\n'))
        head, insns, end = lines[0], lines[1:-1], lines[-1]
        self.assertEqual((head['type'], head['format'], head['format_version']), ('header', 'picosim-trace', 1))
        for k in ('picosim_version', 'git_commit', 'git_dirty', 'git_diff_sha256', 'input_sha256',
                  'elf_sha256', 'models', 'data_regions'):
            self.assertIn(k, head)
        self.assertNotIn(self.tmp, json.dumps(head))          # no absolute paths
        self.assertIn('lower bound', head['models']['rp2040_cycles'])
        self.assertEqual(head['data_regions'], list(timing.REGIONS))
        self.assertTrue(all(x['type'] == 'insn' for x in insns))
        self.assertEqual([x['seq'] for x in insns], list(range(1, len(insns) + 1)))
        self.assertEqual((end['type'], end['stop'], end['instructions']), ('end', 'halt', len(insns)))

        # the same program run natively gives the same totals, by both models
        prog = load_program(os.path.join(EX, '03_count_loop.s'), verbose=False)
        prog.cpu._core.run(-1)
        core = prog.cpu._core
        self.assertEqual(end['rp2040_cycles'], core.m0_cycles)
        self.assertEqual(end['rp2040_untimed'], core.m0_untimed)
        self.assertEqual(end['datapath_cycles'], core.cycles)
        self.assertEqual(sum(x['rp2040_cycles'] or 0 for x in insns), core.m0_cycles)
        summ = timing.summarize(core.profile())
        self.assertEqual(end['rp2040_cycles'], summ['machines']['m0plus']['cycles'])

        for x in insns:
            hw2 = x['hw2'] or 0
            self.assertEqual(x['datapath_cycles'], timing.multicycle_profile(x['hw1'], hw2)['cycles'], x)
            rec = {'execs': 1, 'cond_taken': x['cond_taken'], 'reads': x['reads'], 'writes': x['writes']}
            self.assertEqual(x['rp2040_cycles'], timing.cycles('m0plus', x['hw1'], hw2, rec), x)
            self.assertEqual(x['region'], 'Flash')
            self.assertEqual(x['table81_row'], timing.pico_row(x['hw1'], hw2)[1])
        self.assertTrue(any(x['os'] for x in insns) and any(not x['os'] for x in insns))
        self.assertTrue(any(x['rp2040_cycles'] is None for x in insns))     # SVC/BKPT: untimed

    def test_apb_accesses_and_a_step_limit(self):
        r, lines = self.trace('-n', '200', os.path.join(EX, '05_blink_led.s'))
        self.assertEqual(r.returncode, 0, r.stderr)
        insns, end = lines[1:-1], lines[-1]
        self.assertEqual((len(insns), end['stop']), (200, 'count'))
        apb = [x for x in insns if x['writes'][timing.RG_APB]]
        self.assertTrue(apb)
        self.assertTrue(all(x['rp2040_cycles'] == 2 + timing.APB_STORE_EXTRA for x in apb
                            if x['table81_row'].startswith('STR')))

    def test_fault_and_exit_end_the_trace(self):
        bad = os.path.join(self.tmp, 'bad.s')
        with open(bad, 'w') as f:
            f.write('.syntax unified\n.thumb\n.global main\nmain:\n ldr r0, =0x20000001\n ldr r1, [r0]\n bx lr\n')
        r, lines = self.trace(bad)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(lines[-1]['stop'], 'fault')
        self.assertIn('0x20000001', lines[-1]['error'])
        # A student's own SVC is the SVCall exception, as on the chip (only
        # picosim's OS calls are host calls; decided 2026-12-03): with no
        # isr_svcall it stops the trace and says what to define.
        ex = os.path.join(self.tmp, 'ex.s')
        with open(ex, 'w') as f:
            f.write('.syntax unified\n.thumb\n.global main\nmain:\n movs r0, #3\n svc #1\n')
        r, lines = self.trace(ex)
        self.assertEqual((r.returncode, lines[-1]['stop'], lines[-1]['exit_code']), (1, 'fault', None))
        self.assertIn('isr_svcall', lines[-1]['error'])
        # returning from main ends the trace normally
        ok = os.path.join(self.tmp, 'ok.s')
        with open(ok, 'w') as f:
            f.write('.syntax unified\n.thumb\n.global main\nmain:\n movs r0, #3\n bx lr\n')
        r, lines = self.trace(ok)
        self.assertEqual((r.returncode, lines[-1]['stop']), (0, 'halt'))


class CycleTableTest(unittest.TestCase):
    def test_docs_cycles_md_is_the_generated_table(self):
        with open(os.path.join(ROOT, 'docs', 'cycles.md'), encoding='utf-8') as f:
            doc = f.read()
        self.assertTrue(doc.startswith(cycles.document()),
                        "docs/cycles.md is out of date: regenerate it with picosim --cycle-table")
        self.assertNotIn("Table 81 cycle counts above", doc)

    def test_columns_add_up(self):
        rows = {name: (n, st) for name, n, _, st in cycles.rows()}
        for name, (n, st) in rows.items():
            fetch = cycles.fetch_cycles(st)
            self.assertEqual(n, fetch + len(st) - fetch)
        self.assertEqual(cycles.fetch_cycles(rows['DMB / DSB / ISB'][1]), 6)
        self.assertEqual(cycles.fetch_cycles(rows['MRS R0, APSR'][1]), 6)
        doc = cycles.document()
        self.assertIn('| `DMB / DSB / ISB` | 7 | 3 + 3 |', doc)
        self.assertIn('differs: 4 + exception entry', doc)
        self.assertIn('| RP2040 |', doc)
        # the datapath counts did not change
        self.assertEqual({k: v[0] for k, v in rows.items() if k in (
            'ADDS R2, R0, R1', 'LDR R2, [R0, #4]', 'B label', 'BL label', 'PUSH {R4, LR}', 'SVC #n',
            'DMB / DSB / ISB', 'MRS R0, APSR')},
            {'ADDS R2, R0, R1': 6, 'LDR R2, [R0, #4]': 7, 'B label': 5, 'BL label': 9,
             'PUSH {R4, LR}': 10, 'SVC #n': 5, 'DMB / DSB / ISB': 7, 'MRS R0, APSR': 8})


class ProvenanceTest(unittest.TestCase):
    def docs(self):
        for p in sorted(glob.glob(os.path.join(HW, '**', '*.json'), recursive=True)):
            with open(p) as f:
                yield os.path.relpath(p, HW), json.load(f)

    def test_no_absolute_paths(self):
        for rel, d in self.docs():
            self.assertNotIn('/Users/', json.dumps(d), rel)

    def test_dirty_recordings_say_so(self):
        for rel, d in self.docs():
            pc = (d.get('provenance') or {}).get('picosim') if isinstance(d, dict) else None
            if pc and pc.get('dirty'):
                self.assertIn('uncommitted changes', pc.get('note', ''), rel)

    def test_memory_map_disagreement_is_explained(self):
        with open(os.path.join(HW, 'memory_map.json')) as f:
            prov = json.load(f)['provenance']
        self.assertIs(prov['agreed'], False)
        self.assertEqual(prov['repeat']['disagree'], sum(prov['repeat']['where'].values()))
        self.assertIn('agreed_note', prov)

    def test_replays_name_their_commit(self):
        for p in glob.glob(os.path.join(HW, 'replay', '*.json')):
            with open(p) as f:
                self.assertRegex(json.load(f)['picosim']['commit'], r'^[0-9a-f]{40}$', p)

    def test_report_counts_calibration_apart(self):
        with open(os.path.join(HW, 'report.md')) as f:
            text = f.read()
        self.assertIn('97239 match, 90 timing calibration', text)
        self.assertIn('Checked with picosim commit:', text)
        self.assertIn('| Recorded with picosim |', text)

    def test_differences_say_what_they_compare_with(self):
        for rel, d in self.docs():
            for f in d.get('facts', []) if isinstance(d, dict) else []:
                if f['id'].endswith('.differences'):
                    self.assertIn('compared_with', f, f"{rel}: {f['id']}")

    def test_new_recordings_write_note_and_compared_with(self):
        # the board run of 2026-12-01 rewrote two files without these; the
        # generator now writes them itself, so a re-recording keeps them
        from picosim.discover import runner
        from picosim.discover.cases import peripherals
        self.assertIn('uncommitted changes', runner.DIRTY_NOTE)
        self.assertEqual(set(peripherals.DIFFERENCES_COMPARED_WITH), {'timer', 'uart', 'gpio'})
        pc = runner.picosim_commit()
        if pc.get('dirty'):
            self.assertEqual(pc.get('note'), runner.DIRTY_NOTE)
        else:
            self.assertNotIn('note', pc)

    def test_report_generator_records_commits(self):
        from picosim.discover import check
        res = check.Result('recorded')
        res.sources.append({'name': 'x', 'cases': 0, 'run_id': 'r',
                            'picosim': {'commit': 'a' * 40, 'dirty': True}})
        text = check.report(res, checked_with={'commit': 'b' * 40, 'dirty': False})
        self.assertIn('Checked with picosim commit: bbbbbbbbbb.', text)
        self.assertIn('aaaaaaaaaa (uncommitted changes)', text)
        self.assertEqual(check.commit_text(None), 'unknown')


if __name__ == '__main__':
    unittest.main()
