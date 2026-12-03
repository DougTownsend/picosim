"""Inside views (picosim/inside.py): each block's gate model gives exactly
the datapath's output, bit by bit, on every cycle of the examples, and the
server's `inside` command shows the cycle on the diagram."""

import glob
import os
import sys
import unittest

from picosim.datapath_model import is_exception_state

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from picosim import inside, explain
from picosim.loader import load_program
from picosim.server import Server

EXAMPLES = sorted(glob.glob(os.path.join(ROOT, 'examples', '*.s')))


class GateModelTest(unittest.TestCase):
    def test_mux2_truth_table(self):
        rows = inside.mux2_table()
        self.assertEqual(len(rows), 8)
        for r in rows:
            self.assertEqual(r['out'], r['i1'] if r['s'] else r['i0'])
            self.assertEqual(r['out'], ((1 - r['s']) & r['i0']) | (r['s'] & r['i1']))

    def _check(self, block, p, probes, history, k, path):
        """The gate model of `block` gives the datapath's output in cycle k
        (when the block is used then)."""
        info = inside.BLOCKS[block]
        key = inside.PROBE[block]
        m = p.get(key)
        if not m or not m['used']:
            return False
        where = (path, block, history[k]['state'])
        if info['kind'] in ('register', 'bus', 'regfile'):
            return self._check_storage(block, info, m, p, probes, history, k, where)
        if info['kind'] == 'mux2':
            s = 1 if m['select'] == 'IMM' else 0
            self.assertEqual(inside.mux2_word(s, m['inputs']['REG'], m['inputs']['IMM']),
                             m['out'], where)
        elif info['kind'] == 'muxn':
            names = info['inputs']
            width = max(1, (len(names) - 1).bit_length())
            self.assertEqual(inside.muxn_word(names.index(m['select']),
                                              [m['inputs'].get(n) for n in names], width),
                             m['out'], where)
        elif info['kind'] == 'alu':
            op = m['op']
            if op in inside.ADD_FAMILY:
                r, _, flags, _ = inside.addsub(op, m['a'], m['b'], m['c'])
            elif op in inside.LOGIC:
                r, flags = inside.logic_word(op, m['a'], m['b'])
            else:
                return False                     # one-box units: nothing gate-level to check
            self.assertEqual(r, m['out'], where + (op,))
            for k2, v2 in m['flags'].items():    # every flag the ALU makes, from the gates
                self.assertEqual(flags[k2], v2, where + (op, k2))
        else:
            self.assertEqual(inside.ripple(m['a'], m['b'])[0], m['out'], where)
        v = inside.view(block, probes, history, k)
        self.assertTrue(v['ok'], where)
        out_bit = (v['out'] or 0) >> v['bit'] & 1
        sumk = info['kind'] == 'adder' or v.get('unit') == 'adder'
        got = v['slice']['sum'] if sumk else v['slice']['out']
        self.assertEqual(got, out_bit, where)
        if info['kind'] != 'muxn':
            self.assertEqual(v['table'][v['row']], v['slice'], where)
        for bit in (0, 7, 31):                      # any bit the student picks
            w = inside.view(block, probes, history, k, bit)
            g = w['slice']['sum'] if sumk else w['slice']['out']
            self.assertEqual(g, (w['out'] or 0) >> bit & 1, where)
        return True

    def _check_storage(self, block, info, m, p, probes, history, k, where):
        """Registers, the bus and the register file: the gates give what the
        datapath did, and what was loaded is what the next cycle holds."""
        nxt = probes[k + 1] if k + 1 < len(probes) else None
        kind = info['kind']
        if kind == 'register':
            mask = (1 << m['width']) - 1
            self.assertEqual(inside.mux2_word(m['ld'], m['q'], m['d'] or 0) & mask, m['next'], where)
            if nxt and info['name'] in nxt:
                self.assertEqual(nxt[info['name']]['q'], m['next'], where)
        elif kind == 'bus':
            for bit in range(32):
                _, b, n = inside._bus_slice(m['gates'], bit)
                self.assertLessEqual(n, 1, where)          # never two drivers
                want = 'Z' if m['out'] is None else m['out'] >> bit & 1
                self.assertEqual(b, want, where + (bit,))
        else:
            regs = m['regs']
            for port, r in m['reads'].items():
                want = m['pc_read'] if r['reg'] == 'PC' else regs[inside.REG_NAMES.index(r['reg'])]
                self.assertEqual(r['value'], want, where + (port,))
            v0 = inside.view(block, probes, history, k)
            if m['ld_reg']:
                en = v0['slice']['enables']
                self.assertEqual(sum(en), 1, where)
                self.assertEqual(inside.REG_NAMES[en.index(1)], m['dr'], where)
            else:
                # the DR decoder enables nothing; SP / LR may still load
                # through their own LD.SP / LD.LR
                sl = v0['slice']
                self.assertEqual(sum(sl['ands']), 0, where)
                want = [int(n in m.get('direct', {})) for n in inside.REG_NAMES[:15]]
                self.assertEqual(sl['enables'], want, where)
            if nxt and 'REGFILE' in nxt:
                for name, val in m['writes'].items():
                    self.assertEqual(nxt['REGFILE']['regs'][inside.REG_NAMES.index(name)], val, where)
        v = inside.view(block, probes, history, k)
        self.assertTrue(v['ok'], where)
        if v['row'] >= 0:
            self.assertEqual(v['table'][v['row']], {kk: v['slice'][kk] for kk in v['table'][v['row']]}
                             if kind != 'regfile' else v['table'][v['row']], where)
        return True

    def test_every_block_matches_the_datapath_on_every_cycle(self):
        """Every cycle of every example (up to a limit each) is replayed
        through the datapath model; wherever a block is used, its 32 gate
        slices give the model's output."""
        checked = {}
        for path in EXAMPLES:
            prog = load_program(path)
            c = prog.cpu._core
            keys = list(b'hi q')                 # getchar's keys (never the terminal's)

            def svc(num, c=c, keys=keys):
                if num == 3:
                    c.set_reg(0, keys.pop(0) if keys else 0xFFFFFFFF)
                elif num == 1:
                    c.halted = True
            c.svc_handler = svc
            rd = {1: c.read8, 2: c.read16, 4: c.read32}
            history, snap = [], None
            for _ in range(3000):
                if c.halted:
                    break
                if not c.in_insn:
                    snap, history = explain.snap(c), []
                try:
                    info = c.step_cycle()
                except (RuntimeError, Exception):
                    break
                history.append(info)
                if info['last']:
                    c.check_halt()
                    probes, model = inside.replay(snap, history, lambda a, n: rd[n](a))
                    if not any(h['state'].startswith('SVC') or is_exception_state(h['state']) for h in history):
                        # (an OS call changes R0 outside the datapath; so do exception
                        # entry and return, Stage 4)
                        self.assertEqual(model.rf.r[:15], list(c.regs)[:15], path)
                    for k, p in enumerate(probes):
                        for block in inside.BLOCKS:
                            if self._check(block, p, probes, history, k, path):
                                checked[block] = checked.get(block, 0) + 1
        for block in inside.BLOCKS:
            self.assertGreater(checked.get(block, 0), 20, block)

    def test_alu_flags_on_the_edges(self):
        """Carry and overflow from the gates, on the cases a student meets."""
        from picosim.components import ALU
        cases = [(0x7FFFFFFF, 1), (0xFFFFFFFF, 1), (0, 1), (0x80000000, 0x80000000),
                 (5, 5), (3, 7), (0x80000000, 1), (0, 0)]
        for op in inside.ADD_FAMILY:
            for a, b in cases:
                for c in (0, 1):
                    r, _, flags, _ = inside.addsub(op, a, b, c)
                    want_r, want_f = ALU.compute(op, a, b, c)
                    self.assertEqual((r, {k: flags[k] for k in want_f}), (want_r, want_f), (op, a, b, c))

    def test_default_bit_shows_the_choice(self):
        self.assertEqual(inside._default_bit(0b1000, 0b0000), 3)
        self.assertEqual(inside._default_bit(5, 5), 0)
        self.assertEqual(inside._default_bit(None, 4), 2)

    def test_decoder_and_full_adder(self):
        for code in range(4):
            d = inside.decoder(code, 4, 2)
            self.assertEqual(d['lines'], [int(i == code) for i in range(4)])
        for r in inside.full_adder_table():
            self.assertEqual(r['sum'] + 2 * r['cout'], r['a'] + r['b'] + r['cin'])
        self.assertEqual(inside.ripple(0xFFFFFFFF, 1)[0], 0)
        self.assertEqual(inside.ripple(0xFFFFFFFF, 1)[1][32], 1)
        self.assertEqual(inside.ripple(0x10000104, 0xFFFFFFFC)[0], 0x10000100)


class ServerInsideTest(unittest.TestCase):
    def setUp(self):
        self.s = Server(0)
        self.s.sock.close()
        self.sent = []
        self.s.send = self.sent.append
        p = os.path.join(ROOT, 'examples', '02_add.s')
        self.s.path = p
        self.s.cmd_load({'path': p})
        self.s.cmd_run_to_main({})

    def last(self):
        return [m for m in self.sent if m.get('type') == 'inside'][-1]

    def test_before_and_after_the_mux_is_used(self):
        self.s.cmd_inside({'block': 'sr2mux'})
        self.assertFalse(self.last()['ok'])
        seen = set()
        for _ in range(40):
            self.s.cmd_step_cycle({})
            self.s.cmd_inside({'block': 'sr2mux'})
            m = self.last()
            if m['ok']:
                seen.add(m['selected'])
                self.assertEqual(m['out'], m['values'][m['select']])
        self.assertEqual(seen, {'IMM', 'REG'})

    def test_bit_choice_and_unknown_blocks(self):
        for _ in range(16):
            self.s.cmd_step_cycle({})
        self.s.cmd_inside({'block': 'sr2mux', 'bit': 31})
        m = self.last()
        if m['ok']:
            self.assertEqual(m['bit'], 31)
        self.s.cmd_inside({'block': 'fsm'})
        self.assertIn('no Inside view', self.last()['why'])

    def test_wide_mux_bits_span_the_word(self):
        """A wider mux's select code (4 bits for ADDR2MUX) is not its data
        width: the GUI sizes the bit selector and the "bit n of 32" header
        from 'width', so a mux must not report its code width there."""
        seen = set()
        for _ in range(60):
            self.s.cmd_step_cycle({})
            for block in ('addr1mux', 'addr2mux', 'pcmux'):
                self.s.cmd_inside({'block': block, 'bit': 20})
                m = self.last()
                if m['ok']:
                    seen.add(block)
                    self.assertEqual(m['bit'], 20, block)
                    self.assertNotIn('width', m, block)     # data width: 32 by default
                    self.assertEqual(m['code_width'], max(1, (len(m['inputs']) - 1).bit_length()))
        self.assertEqual(seen, {'addr1mux', 'addr2mux', 'pcmux'})

    def test_what_if_rows(self):
        """A clicked row redraws the slice as that row, says which row is
        live, and leaves the machine alone."""
        tried = set()
        for _ in range(60):
            self.s.cmd_step_cycle({})
            before = (list(self.s.core.regs), dict(self.s.core.datapath), len(self.s.history))
            for block in inside.BLOCKS:
                self.s.cmd_inside({'block': block})
                live = self.last()
                if not live['ok'] or not live.get('table'):
                    continue
                n = len(live['table'])
                row = (max(live['row'], 0) + 1) % n
                self.s.cmd_inside({'block': block, 'what_if': row})
                m = self.last()
                self.assertTrue(m['what_if'], block)
                self.assertEqual((m['row'], m['live_row']), (row, live['row']), block)
                self.assertEqual(m['out'], live['out'], block)     # the 32-bit values stay live
                kind = m['kind']
                if kind == 'muxn':
                    self.assertEqual(m['slice']['out'], m['slice']['ins'][row], block)
                elif kind == 'regfile':
                    if row < 15:
                        self.assertEqual(m['slice']['enables'][row], 1, block)
                elif kind == 'bus':
                    self.assertEqual(m['slice'], m['table'][row], block)
                else:
                    t = m['table'][row]
                    self.assertEqual({k: m['slice'][k] for k in t}, t, block)
                tried.add(kind)
            self.assertEqual((list(self.s.core.regs), dict(self.s.core.datapath), len(self.s.history)),
                             before)
        self.assertTrue({'mux2', 'muxn', 'adder', 'alu', 'register', 'bus', 'regfile'} <= tried, tried)

    def test_adder_what_if_notes_a_hand_set_carry(self):
        v = {'kind': 'adder', 'table': inside.full_adder_table(), 'row': 0, 'bit': 3,
             'carries': [0] * 33, 'slice': inside.full_adder(0, 0, 0)}
        w = inside._what_if(v, 1)                     # row 1: carry-in 1, but bit 2 sends 0
        self.assertIn('Carry-in set by hand', w['what_if_note'])


if __name__ == '__main__':
    unittest.main()
