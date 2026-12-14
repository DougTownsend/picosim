"""The C view's backend (picosim/cview.py): .c files built by the real ARM
compiler, the DWARF line and variable maps, @ Expect checks in C headers,
and the server's c_view / step_c_line / set_c_opt commands."""

import json
import os
import shutil
import tempfile
import unittest

from picosim import challenge, cview
from picosim.grade import grade_file
from picosim.loader import load_program, LoadError
from picosim.server import Server

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C_DIR = os.path.join(ROOT, 'examples', 'c')
COUNT = os.path.join(C_DIR, '03_count_loop.c')
MEMORY = os.path.join(C_DIR, '04_memory.c')
FUNCTION = os.path.join(C_DIR, '07_function.c')
HAVE_GCC = shutil.which('arm-none-eabi-gcc') is not None or os.environ.get('PICOSIM_GCC')

TWO_CORES = r'''// @ Expect: output "1\n"
#include "picosim.h"

volatile int flag;

void core1_main(void)
{
    flag = 1;
    SIO_FIFO_WR = 0xD0;
    __asm volatile ("sev");
}

int main(void)
{
    launch_core1(core1_main, 0);
    while (!(SIO_FIFO_ST & 1)) {
        __asm volatile ("wfe");
    }
    (void)SIO_FIFO_RD;
    putchar('0' + flag);
    putchar('\n');
    return 0;
}
'''


def _line_of(path, text):
    with open(path) as f:
        return next(n for n, ln in enumerate(f.read().split('\n'), 1) if text in ln)


class Srv:
    """A server driven directly (no socket), as tests/test_scheduler.py does."""

    def __init__(self, path, opt=None):
        if opt:
            cview.set_opt_level(path, opt)
        self.s = Server(0)
        self.s.sock.close()
        self.sent = []
        self.s.send = self.sent.append
        self.s.error = lambda t: self.sent.append({'type': 'error', 'text': t})
        self.s.path = path
        self.cmd('load', path=path)
        self.cmd('run_to_main')

    def cmd(self, name, **kw):
        self.sent.clear()
        self.s.dispatch(json.dumps({'cmd': name, **kw}))
        return self.sent

    def last(self, kind):
        return [m for m in self.sent if m['type'] == kind][-1]

    def machine(self):
        cpu = self.s.prog.cpu
        return [(list(c.regs), c.N, c.Z, c.C, c.V, c.steps, c.cycles, c.m0_cycles, c.halted)
                for c in cpu.cores] + [self.s.out_text]


@unittest.skipUnless(HAVE_GCC, 'arm-none-eabi-gcc is not installed')
class BuildTest(unittest.TestCase):
    def tearDown(self):
        for p in (COUNT, MEMORY, FUNCTION):
            cview._chosen.pop(os.path.abspath(p), None)

    def test_levels_and_compiler_record(self):
        sizes = {}
        for level in cview.OPT_LEVELS:
            p = load_program(COUNT, opt=level)
            self.assertEqual(p.compiler['opt'], level)
            self.assertIn('-' + level, p.compiler['flags'])
            for f in ('-mcpu=cortex-m0plus', '-mthumb', '-ffreestanding', '-nostdlib', '-g'):
                self.assertIn(f, p.compiler['flags'])
            self.assertIn('gcc', p.compiler['version'])
            self.assertTrue(p.elf.endswith(f'-{level}.elf'))
            self.assertEqual(p.clone().compiler, p.compiler)
            sizes[level] = p.sections['text'][1] - p.sections['text'][0]
            # every instruction of main has its C line in the listing's source
            main_line = _line_of(COUNT, 'int main')
            lines = {p.source[a][0] for a in p.asm_map if a >= p.main_addr and a in p.source}
            self.assertTrue(lines and min(lines) >= main_line, lines)
        self.assertGreater(sizes['O0'], sizes['Og'])

    def test_default_is_og_and_choice_is_per_file(self):
        self.assertEqual(cview.opt_level(COUNT), 'Og')
        cview.set_opt_level(COUNT, '-O2')
        self.assertEqual(cview.opt_level(COUNT), 'O2')
        self.assertEqual(load_program(COUNT).compiler['opt'], 'O2')
        self.assertEqual(cview.opt_level(MEMORY), 'Og')
        with self.assertRaises(ValueError):
            cview.set_opt_level(COUNT, 'O3')

    def test_compile_error_names_the_line(self):
        from picosim import errors
        d = tempfile.mkdtemp()
        try:
            bad = os.path.join(d, 'bad.c')
            with open(bad, 'w') as f:
                f.write('#include "picosim.h"\nint main(void)\n{\n    putchar(x);\n}\n')
            with self.assertRaises(LoadError) as cm:
                load_program(bad)
            found = errors.explain(str(cm.exception), bad)
            self.assertEqual(found[0]['line'], 4)
            self.assertIn("'x' undeclared", found[0]['message'])
        finally:
            shutil.rmtree(d)

    def test_division_uses_libgcc(self):
        d = tempfile.mkdtemp()
        try:
            src = os.path.join(d, 'div.c')
            with open(src, 'w') as f:
                f.write('// @ Expect: output "7\\n"\n#include "picosim.h"\n'
                        'volatile int a = 63, b = 9;\n'
                        'int main(void) { putchar(\'0\' + a / b); putchar(\'\\n\'); return 0; }\n')
            res = grade_file(src)
            self.assertTrue(res['passed'], res)
        finally:
            shutil.rmtree(d)


@unittest.skipUnless(HAVE_GCC, 'arm-none-eabi-gcc is not installed')
class MapTest(unittest.TestCase):
    def cmap(self, path, level):
        p = load_program(path, opt=level)
        return p, cview.CMap.build(p)

    def test_lines_to_instructions(self):
        p, cm = self.cmap(COUNT, 'Og')
        loop, body = _line_of(COUNT, 'for (int i'), _line_of(COUNT, "putchar('0' + i)")
        body_text = [p.asm_map[a] for a in cm.lines[body]]
        self.assertTrue(any(t.startswith('bl') for t in body_text), body_text)
        loop_text = [p.asm_map[a] for a in cm.lines[loop]]
        self.assertTrue(any(t.startswith('cmp') for t in loop_text), loop_text)
        self.assertTrue(any(t.startswith('bne') for t in loop_text), loop_text)
        # the for line is in two places (start, then increment + test)
        self.assertEqual(len(cm.runs[loop]), 2)
        self.assertIn(('split', loop), {(n['kind'], n['line']) for n in cm.notes})
        # both ways round
        for ln, addrs in cm.lines.items():
            for a in addrs:
                self.assertEqual(cm.line_at(a), ln)
        js = cm.to_json(p.asm_map)
        json.dumps(js)
        self.assertEqual(js['opt'], 'Og')
        self.assertEqual(js['compiler']['opt'], 'Og')
        self.assertNotIn('gcc', js['compiler'])           # no local paths sent

    def test_o2_reports_merged_lines(self):
        _, cm0 = self.cmap(MEMORY, 'O0')
        _, cm2 = self.cmap(MEMORY, 'O2')
        self.assertFalse(cm0.fuzzy)
        self.assertFalse([n for n in cm0.notes if n['kind'] == 'merged'])
        self.assertTrue(cm2.fuzzy)
        merged = {n['line'] for n in cm2.notes if n['kind'] == 'merged'}
        self.assertIn(_line_of(MEMORY, 'for (int i'), merged)      # the loop is unrolled
        self.assertIn(_line_of(MEMORY, 'int sum = 0'), merged)

    def test_o2_inlines_a_function(self):
        p0, _ = self.cmap(FUNCTION, 'O0')
        p2, cm2 = self.cmap(FUNCTION, 'O2')
        main_line = _line_of(FUNCTION, 'print_digit(twice(2))')
        calls0 = [t for a, t in p0.asm_map.items() if t.startswith('bl') and a >= p0.main_addr]
        calls2 = [p2.asm_map[a] for a in cm2.lines.get(main_line, []) if p2.asm_map[a].startswith('bl')]
        self.assertGreater(len(calls0), len(calls2))

    def test_variables_o0_stack_slot(self):
        p, cm = self.cmap(COUNT, 'O0')
        i = next(v for v in cm.variables if v['name'] == 'i')
        self.assertEqual(i['kind'], 'stack')
        self.assertEqual(i['base'], 'r7')
        # the slot is the one the compiler's own loads and stores use
        slot = f"[r7, #{i['offset']}]"
        self.assertTrue(any(slot in p.asm_map[a] for a in cm.lines[i['line']]), slot)
        n = [v for v in cm.variables if v['name'] == 'n']
        self.assertEqual(n, [])                                   # 03 has no n
        _, cmf = self.cmap(FUNCTION, 'O0')
        params = {(v['function'], v['name']): v for v in cmf.variables}
        self.assertTrue(params[('twice', 'n')]['parameter'])
        self.assertEqual(params[('twice', 'n')]['kind'], 'stack')

    def test_variables_optimised(self):
        p, cm = self.cmap(COUNT, 'Og')
        i = next(v for v in cm.variables if v['name'] == 'i')
        self.assertEqual(i['kind'], 'ranges')
        regs = {r.get('reg') for r in i['ranges'] if r['kind'] == 'register'}
        self.assertEqual(regs, {'r4'})
        inside = i['ranges'][0]['from']
        self.assertEqual(cview.where_at(i, inside)['kind'], i['ranges'][0]['kind'])
        self.assertEqual(cview.where_at(i, 0)['kind'], 'optimised away')
        _, cm2 = self.cmap(COUNT, 'O2')
        i2 = next(v for v in cm2.variables if v['name'] == 'i')
        self.assertIn(i2['kind'], ('ranges', 'constant', 'optimised away', 'computed'))
        self.assertTrue(i2['text'])

    def test_inline_asm_is_labelled(self):
        d = tempfile.mkdtemp()
        try:
            src = os.path.join(d, 'two.c')
            with open(src, 'w') as f:
                f.write(TWO_CORES)
            p, cm = self.cmap(src, 'Og')
            line = _line_of(src, '__asm volatile ("wfe")')
            self.assertIn(line, cm.inline_asm)
            self.assertIn(('inline_asm', line), {(n['kind'], n['line']) for n in cm.notes})
            self.assertTrue(any(p.asm_map[a].strip() == 'wfe' for a in cm.lines[line]))
        finally:
            shutil.rmtree(d)


class HeaderTest(unittest.TestCase):
    def test_c_header(self):
        src = ('// @ Challenge: print it\n'
               '// an ordinary comment\n'
               '//\n'
               '// @ Expect: output "x"\n'
               '// @ Expect: mem32[total] = 3\n'
               '#include "picosim.h"\n'
               '// @ Expect: R0 = 1\n'
               'int main(void) { return 0; }\n')
        ch = challenge.parse(src)
        self.assertEqual(ch['task'], 'print it')
        self.assertEqual([t for t, _ in ch['checks']], ['output "x"', 'mem32[total] = 3'])
        self.assertEqual(challenge.lines_after_header(src), [(7, '@ Expect: R0 = 1')])

    def test_assembly_unchanged(self):
        src = '@ Expect: R0 = 1\nmain:\n  movs r0, #1\n'
        self.assertEqual(challenge.header_text(src), src)
        self.assertEqual(len(challenge.parse(src)['checks']), 1)


@unittest.skipUnless(HAVE_GCC, 'arm-none-eabi-gcc is not installed')
class ExamplesTest(unittest.TestCase):
    # the challenge's answer: (old, new) edits to each example
    ANSWERS = {COUNT: [('i != 6', 'i != 10')],
               MEMORY: [('int numbers[4] = {10, 20, 30, 40};', 'int numbers[5] = {10, 20, 30, 40, 50};'),
                        ('i < 4', 'i < 5')],
               FUNCTION: [('print_digit(twice(3));', 'print_digit(twice(4));')]}

    def _grade(self, path, level):
        cview.set_opt_level(path, level)
        try:
            return grade_file(path)
        finally:
            cview._chosen.pop(os.path.abspath(path), None)

    def test_examples_need_work(self):
        """Unchanged, no example passes at any level; with its answer it
        passes at every level, and only -O2 meets the Stretch goal."""
        d = tempfile.mkdtemp()
        try:
            for path, edits in self.ANSWERS.items():
                with open(path) as f:
                    src = f.read()
                for old, new in edits:
                    self.assertIn(old, src)
                    src = src.replace(old, new)
                done = os.path.join(d, os.path.basename(path))
                with open(done, 'w') as f:
                    f.write(src)
                for level in cview.OPT_LEVELS:
                    self.assertFalse(self._grade(path, level)['passed'], (path, level))
                    res = self._grade(done, level)
                    self.assertTrue(res['passed'], (path, level, res))
                    met = all(g.startswith('✓') for g in res['stretch']['goals'])
                    self.assertEqual(met, level == 'O2', (path, level, res['stretch']))
        finally:
            shutil.rmtree(d, True)

    def test_each_has_an_assembly_twin(self):
        for path in (COUNT, MEMORY, FUNCTION):
            twin = os.path.join(ROOT, 'examples', os.path.basename(path)[:-2] + '.s')
            self.assertTrue(os.path.exists(twin), twin)


@unittest.skipUnless(HAVE_GCC, 'arm-none-eabi-gcc is not installed')
class ServerTest(unittest.TestCase):
    def tearDown(self):
        cview._chosen.clear()

    def test_c_view_message(self):
        s = Srv(COUNT)
        cv = s.cmd('c_view')[-1]
        self.assertEqual(cv['type'], 'c_view')
        self.assertTrue(cv['c'])
        self.assertEqual(cv['opt'], 'Og')
        self.assertEqual(cv['line'], _line_of(COUNT, 'int main') + 1)   # the { line: push
        self.assertEqual([o['level'] for o in cv['opts']], ['O0', 'Og', 'O2'])
        self.assertTrue(cv['source'][0].startswith('// @ Title'))
        for g in cv['groups']:
            self.assertEqual(len(g['addrs']), len(g['insns']))

    def test_assembly_program_has_no_c_view(self):
        s = Srv(os.path.join(ROOT, 'examples', '03_count_loop.s'))
        self.assertFalse(s.cmd('c_view')[-1]['c'])
        self.assertEqual(s.cmd('step_c_line')[-1]['type'], 'error')
        self.assertEqual(s.cmd('set_c_opt', level='O2')[-1]['type'], 'error')

    def test_step_c_line_walks_the_lines(self):
        s = Srv(COUNT)
        loop, body = _line_of(COUNT, 'for (int i'), _line_of(COUNT, "putchar('0' + i)")
        seen = []
        for _ in range(40):
            s.cmd('step_c_line')
            st = s.last('c_step')
            seen.append((st['line_from'], st['line_to'], st['stopped']))
            self.assertGreaterEqual(st['insns'], 1)
            self.assertGreaterEqual(st['cycles'], st['insns'])
            if st['stopped'] == 'halted':
                break
        self.assertEqual(seen[-1][2], 'halted')
        self.assertEqual(sum(1 for f, t, _ in seen if f == body), 5)          # 5 rounds
        self.assertIn((loop, body, 'line'), seen)
        self.assertEqual(s.s.out_text, '12345\n')

    def _exact(self, path, presses, opt='Og'):
        """step_c_line `presses` times == the same instructions by step_insn,
        and Step back after it == one instruction fewer."""
        a = Srv(path, opt)
        n = 0
        for _ in range(presses):
            a.cmd('step_c_line')
            n += a.last('c_step')['insns']
        b = Srv(path, opt)
        for _ in range(n):
            b.cmd('step_insn')
        self.assertEqual(a.machine(), b.machine())
        a.cmd('step_back')
        c = Srv(path, opt)
        for _ in range(n - 1):
            c.cmd('step_insn')
        self.assertEqual(a.machine(), c.machine())
        return a

    def test_step_c_line_is_exact(self):
        self._exact(COUNT, 6)
        self._exact(FUNCTION, 5, 'O0')

    def test_step_c_line_two_cores(self):
        d = tempfile.mkdtemp()
        try:
            src = os.path.join(d, 'two.c')
            with open(src, 'w') as f:
                f.write(TWO_CORES)
            a = self._exact(src, 4)
            self.assertFalse(a.s.prog.cpu.cores[1].parked)        # core 1 was launched
            for _ in range(30):
                a.cmd('step_c_line')
                if a.last('c_step')['stopped'] == 'halted':
                    break
            self.assertEqual(a.s.out_text, '1\n')
            self.assertTrue(grade_file(src)['passed'])
        finally:
            shutil.rmtree(d)

    def _back_undoes(self, path, presses, opt='Og'):
        """step_back_c_line after `presses` step_c_lines comes back through
        the same machine states, in reverse."""
        s = Srv(path, opt)
        states = [s.machine()]
        for _ in range(presses):
            s.cmd('step_c_line')
            states.append(s.machine())
            if s.last('c_step')['stopped'] == 'halted':
                break
        c = s.s.core
        self.assertEqual(c.itrace_len(), c.steps)            # the trace is one entry per step
        for want in reversed(states[:-1]):
            s.cmd('step_back_c_line')
            self.assertEqual(s.last('c_back')['type'], 'c_back')
            self.assertEqual(s.machine(), want)
        self.assertEqual(s.cmd('step_back_c_line')[-1]['type'], 'error')   # at the first line

    def test_step_back_c_line(self):
        self._back_undoes(COUNT, 12)
        self._back_undoes(FUNCTION, 8, 'O0')
        self._back_undoes(MEMORY, 10, 'O2')

    def test_step_back_c_line_assembly_refused(self):
        s = Srv(os.path.join(ROOT, 'examples', '03_count_loop.s'))
        self.assertEqual(s.cmd('step_back_c_line')[-1]['type'], 'error')

    def test_explain_names_the_c_line(self):
        s = Srv(COUNT)
        for _ in range(5):
            s.cmd('step_insn')
        now = s.s._explanation()['now']
        self.assertIn('·', now['head'])                      # "Line 20:  for (…)   · bne …"
        self.assertTrue(any('instruction' in t and 'C line' in t for _, t in now['detail']), now['detail'])

    def test_set_c_opt_rebuilds(self):
        s = Srv(COUNT)
        og = len(s.s.prog.asm_map)
        cv = [m for m in s.cmd('set_c_opt', level='O0') if m['type'] == 'c_view'][-1]
        self.assertEqual(cv['opt'], 'O0')
        self.assertEqual(s.s.prog.compiler['opt'], 'O0')
        self.assertNotEqual(len(s.s.prog.asm_map), og)
        self.assertEqual(s.cmd('set_c_opt', level='O9')[-1]['type'], 'error')
        self.assertEqual(s.s.prog.compiler['opt'], 'O0')

    def test_set_c_opt_failed_build_keeps_the_old_level(self):
        """A build that fails at the new level leaves the old program
        loaded, so the stored level must stay the old one too."""
        d = tempfile.mkdtemp()
        try:
            prog = os.path.join(d, 'count.c')
            shutil.copy(COUNT, prog)
            s = Srv(prog)
            before = cview.opt_level(prog)
            with open(prog, 'a') as f:
                f.write('\nthis is not C;\n')
            new = 'O2' if before != 'O2' else 'O0'
            msgs = s.cmd('set_c_opt', level=new)
            self.assertTrue(any(m['type'] == 'load_error' for m in msgs), msgs)
            self.assertFalse(any('built again' in str(m) for m in msgs), msgs)   # nothing was built
            self.assertEqual(cview.opt_level(prog), before)
            self.assertEqual(s.s.prog.compiler['opt'], before)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
