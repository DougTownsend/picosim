"""
Stage 5 T6: what the dual-core GUI reads from the server.  A single-core
program sends no 'dual' (the GUI looks as before); once core 1 is launched
the state carries both cores and the SIO, the console says which core
printed, and the heat map has a layer per core.
"""

import os
import tempfile
import unittest

try:
    from test_server import start           # discover puts tests/ on the path
except ImportError:
    from tests.test_server import start

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"

# core 1 prints "B", core 0 prints "A" after it hears from core 1
TWO = HDR + """
.global core1_entry
.thumb_func
core1_entry:
    movs r0, #66
    bl   putchar
    movs r0, #10
    bl   putchar
    ldr  r3, =0xD0000000
    movs r0, #7
    str  r0, [r3, #0x54]
    sev
1:  wfe
    b    1b
.global main
.thumb_func
main:
    push {r4, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r3, =0xD0000000
2:  ldr  r0, [r3, #0x50]
    lsrs r0, r0, #1
    bcs  3f
    wfe
    b    2b
3:  ldr  r4, [r3, #0x58]
    movs r0, #65
    bl   putchar
    movs r0, #10
    bl   putchar
    movs r0, r4
    pop  {r4, pc}
"""

ONE = HDR + ".global main\n.thumb_func\nmain:\n    movs r0, #5\n    bx lr\n"


def _file(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'prog.s')
    with open(p, 'w') as f:
        f.write(text)
    return p


def _run(c):
    c.send(cmd='run', cps=0)
    seen = []
    while True:
        m = c.recv()
        seen.append(m)
        if m['type'] == 'state' and m.get('halted') and not m.get('running'):
            return m, seen


class DualViewTest(unittest.TestCase):
    def test_single_core_program_has_no_dual(self):
        c = start(_file(ONE))
        c.until(lambda m: m['type'] == 'program')
        st, _ = c.until(lambda m: m['type'] == 'state')
        self.assertIsNone(st['dual'])
        st, _ = _run(c)
        self.assertIsNone(st['dual'])
        c.send(cmd='cores')
        m, _ = c.until(lambda m: m['type'] == 'cores')
        self.assertIsNone(m['cores'])

    def test_two_cores_state_console_and_heat(self):
        c = start(_file(TWO))
        c.until(lambda m: m['type'] == 'program')
        st, _ = c.until(lambda m: m['type'] == 'state')
        self.assertIsNone(st['dual'])                 # core 1 not launched yet
        st, seen = _run(c)
        d = st['dual']
        self.assertIsNotNone(d)
        c0, c1 = d['cores']
        self.assertEqual((c0['core'], c1['core']), (0, 1))
        self.assertTrue(c0['halted'])
        self.assertFalse(c1['running'])               # asleep in its WFE loop
        self.assertTrue(c1['sleeping'])
        self.assertEqual(len(c1['regs']), 16)
        for k in ('datapath', 'insn_addr', 'insn_text', 'flags', 'bus_wait_cycles'):
            self.assertIn(k, c1)
        self.assertEqual(d['sio']['fifo1to0'], [])    # core 0 read the 7
        self.assertEqual(len(d['sio']['st']), 2)
        # the console says which core printed each piece
        out = [(m['text'], m.get('core')) for m in seen if m['type'] == 'console' and m['source'] == 'sim']
        by_core = {}
        for text, core in out:
            by_core[core] = by_core.get(core, '') + text
        self.assertEqual(by_core.get(1), 'B\n')
        self.assertEqual(by_core.get(0), 'A\n')
        # the cores command gives the same
        c.send(cmd='cores')
        m, _ = c.until(lambda m: m['type'] == 'cores')
        self.assertEqual(len(m['cores']), 2)
        # the heat map's layers
        cyc = {}
        for layer in ('core0', 'core1', 'both'):
            c.send(cmd='heat', view='totals', layer=layer)
            h, _ = c.until(lambda m: m['type'] == 'heat')
            self.assertEqual(h['layer'], layer)
            cyc[layer] = h['cycles']
        self.assertEqual(cyc['both'], cyc['core0'] + cyc['core1'])
        self.assertGreater(cyc['core1'], 0)
        # Step back to the start keeps the tabs (dual stays for this build)
        c.send(cmd='goto', step=0)
        st, _ = c.until(lambda m: m['type'] == 'state' and not m.get('halted'))
        self.assertIsNotNone(st['dual'])

    def test_core1_rom_loop_is_disassembled(self):
        """While core 1 waits in its boot ROM loop (the launch handshake), its
        view names the ROM instruction instead of '???'."""
        c = start(_file(TWO))
        c.until(lambda m: m['type'] == 'program')
        c.until(lambda m: m['type'] == 'state')
        c.send(cmd='run_to_main')
        c.until(lambda m: m['type'] == 'state' and not m.get('running'))
        seen = 0
        for _ in range(60):
            c.send(cmd='step_insn')
            st, _ = c.until(lambda m: m['type'] == 'state' and not m.get('running'))
            if st['dual'] and st['dual']['cores'][1]['insn_addr'] < 0x10000000:
                seen += 1
                self.assertNotEqual(st['dual']['cores'][1]['insn_text'], '???')
        self.assertGreater(seen, 0)

    def test_bad_layer_type(self):
        c = start(_file(ONE))
        c.until(lambda m: m['type'] == 'program')
        c.send(cmd='heat', view='totals', layer=3)
        m, _ = c.until(lambda m: m['type'] == 'error')
        self.assertIn('layer', m['message'])


if __name__ == '__main__':
    unittest.main()


class DualWalkthroughTest(unittest.TestCase):
    """The walkthrough of a two-core program follows the live run: core 1
    catches up after each core-0 step and a WFE that core 1's SEV ends is
    one step, so its rows line up with Step instruction (they used to stop
    at launch_core1's first WFE, calling it a WFI)."""

    def test_rows_match_live_steps(self):
        import json
        from picosim import walkthrough
        from picosim.server import Server
        ex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'examples')
        for name, out in (('15_two_cores_hello.s', 'I am core 0\nI am core 1\n'),
                          ('18_fifo_pingpong.s', '13579\n')):
            with self.subTest(name):
                s = Server(0)
                s.sock.close()
                s.send = lambda m: None
                s.dispatch(json.dumps({'cmd': 'load', 'path': os.path.join(ex, name)}))
                w, gen = walkthrough.compact_steps(s.prog, False, 3000, [])
                steps = list(gen)
                self.assertIn('halted', w.stopped)
                self.assertEqual(w.output, out)
                for i, st in enumerate(steps):
                    c = s.core
                    self.assertEqual(c.insn_addr if c.in_insn else c.pc, st['addr'], f"step {i}")
                    s.dispatch(json.dumps({'cmd': 'step_insn'}))


class AlsoRanTest(unittest.TestCase):
    """A row after which core 0 had also run instructions inside core 1's
    POP (the stated limit, plan §8 T3) says so, and its encoding is its own
    instruction's, not the last one core 0 ran."""

    def test_row_says_core0_ran_more(self):
        from picosim.walkthrough import Walkthrough
        from picosim import encoding
        ex = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'examples')
        w = Walkthrough(os.path.join(ex, '15_two_cores_hello.s'), limit=3000, keys=[])
        rows = [st for st in w.steps(compact=True) if st.get('also')]
        self.assertTrue(rows)
        for st in rows:
            self.assertIn('no row of', st['summary'])
            want = encoding.split(w.core.read16(st['addr']), w.core.read16(st['addr'] + 2), st['addr'])
            self.assertEqual(st['encoding']['format'], want['format'])
