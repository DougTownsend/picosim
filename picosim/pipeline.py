"""
The RP2040's 2-stage pipeline, cycle by cycle, for the GUI.

The core still runs one whole instruction at a time.  Completed
instructions are laid out on the Cortex-M0+'s 2-stage pipeline with
timing.schedule (datasheet Table 81 cycle counts with the measured APB
access times; the next sequential instruction is fetched, and discarded
when a branch is taken), and a cursor `t` is the pipeline cycle on display.
Moving the cursor past the last instruction laid out runs the next one: an
instruction's results are committed as it enters Execute, and it then holds
Execute for the rest of its cycles.

Cycle numbers: `t` counts from where this pipeline started (t = -1 is its
first fetch, shown as cycle 0; its first Execute cycle is cycle 1).  `base`
is the RP2040 cycles the run had taken before that (core.m0_cycles plus one
per untimed SVC / BKPT, which the pipeline draws as one cycle), so
base + t + 1 is the cycle counted from the program's start.

Used by the server (the main window's pipeline view) and by the walkthrough
(the pipeline walkthrough beside the diagram).
"""

from . import timing

KEEP = 64           # rows kept
TRAIL = 8           # cycles in the view's instruction strip


class Pipeline:
    def __init__(self, core, asm, origin=None):
        """`origin` (another Pipeline's origin()) makes this one continue
        that pipeline's numbering on a core that has replayed the same run
        (Step back, Go to): sync() then lays out the instructions run since."""
        self.core = core
        self.asm = asm
        self.reset()
        if origin is not None and origin[0] <= self.seq:
            self.seq0, self.base = origin
            self.seq = self.seq0
            self.sync()
            self.t = self.total - 1

    def _completed(self):
        c = self.core
        return c.steps - (1 if c.in_insn else 0)

    def _clock(self):
        """RP2040 cycles of the completed instructions, an untimed one
        counting 1 as the pipeline draws it (None if the core has no count)."""
        c = self.core
        try:
            return int(c.m0_cycles) + int(c.m0_untimed)
        except (AttributeError, TypeError):
            return None

    def origin(self):
        """Where this pipeline's cycle 0 is: (instructions completed, base)."""
        return (self.seq0, self.base)

    def reset(self):
        """Start an empty pipeline at the next instruction boundary."""
        self.rows = []             # timing.schedule rows, cycles from this pipeline's start
        self.total = 0             # cycles laid out so far
        self.t = -1                # cycle shown; -1: the first fetch
        self.seq = self._completed()
        self.seq0 = self.seq
        self.base = self._clock() or 0
        self.enter = None          # where the next instruction entered Fetch (None: empty pipeline)

    def sync(self):
        """Lay out the instructions completed since the last call."""
        c = self.core
        new = self._completed() - self.seq
        if new <= 0:
            return
        recs = [r for r in c.recent(min(new, 512)) if r['seq'] > self.seq]
        t0, enter = self.total, self.enter
        if len(recs) < new:
            # more ran than the core keeps a record of: lay out the last ones
            # at their real cycles, read from the core's RP2040 cycle count
            clock = self._clock()
            probe = timing.schedule('m0plus', recs, 1, None)
            if clock is not None and clock - self.base - probe['total'] >= self.total:
                t0 = clock - self.base - probe['total']
            else:
                t0 = self.total + max(0, new - len(recs))   # no count: at least one cycle each
            enter = None
            self.rows = []
        sch = timing.schedule('m0plus', recs, 1, self.asm, t0=t0, enter=enter)
        self.rows.extend(sch['rows'])
        del self.rows[:-KEEP]
        self.total = sch['total']
        self.enter = sch['next']
        self.seq += new

    def step(self, run_insn):
        """Advance one cycle; `run_insn()` runs the next instruction and
        returns False if it could not.  Returns False if the cursor did not move."""
        t = self.t + 1
        while t >= self.total:
            if not run_insn():
                return False
            self.sync()
        self.t = t
        return True

    def step_insn(self, run_insn):
        """Advance to the first cycle of the next instruction to execute."""
        for r in self.rows:
            if not r['flushed'] and r['start'] > self.t:
                self.t = r['start']
                return True
        before = self.total
        if not run_insn():
            return False
        self.sync()
        if self.total > before:
            self.t = before
        return True

    def follow(self):
        """Show the last cycle laid out (after running at full speed)."""
        self.sync()
        self.t = self.total - 1

    def goto(self, t):
        """Show cycle t (clamped to what has been laid out)."""
        self.sync()
        self.t = max(-1, min(int(t), self.total - 1))

    def seq_at(self, t):
        """How many instructions must have completed (as core.steps counts)
        to show cycle t: every one that has entered Execute by then, since
        an instruction's results are committed as it enters Execute.  None
        when t is older than the rows kept."""
        if t < 0:
            return self.seq0
        done = [r for r in self.rows if not r['flushed']]
        if not done or done[0]['start'] > t:
            return None
        return self.seq - sum(1 for r in done if r['start'] > t)

    def draining(self):
        """Cycles are left to show after the program has halted."""
        return self.t < self.total - 1

    def at_breakpoint(self, breakpoints):
        """A breakpointed instruction is in Fetch and executes next."""
        c = self.core
        return self.t == self.total - 1 and not c.in_insn and c.pc in breakpoints

    def view(self, t=None):
        """The pipeline at cycle t (default: the cursor): the instruction in
        each stage, and the last TRAIL cycles as a strip of instructions.
        Each stage is read from the schedule's cells (timing.schedule's
        convention), so the strip shows only cycles that really happened."""
        c = self.core
        asm = self.asm
        t = self.t if t is None else t
        rows = list(self.rows)
        if not c.halted:
            nxt = c.insn_addr if c.in_insn else c.pc
            rows.append({'seq': None, 'addr': nxt, 'text': asm.get(nxt, '?'), 'row': '',
                         'start': self.total, 'cycles': 0, 'exec': 0, 'refill': 0,
                         'timed': True, 'stages': timing.pending_stages(self.enter, self.total),
                         'flushed': False, 'pending': True, 'sio': 0, 'apb': 0})
        fc = [min((k for k, v in r['stages'].items() if v == 'F'), default=r['start'] - 1)
              for r in rows]

        def at(u, codes):
            for i, r in enumerate(rows):
                if r['stages'].get(u) in codes:
                    return i
            return None

        def tok(i):
            r = rows[i]
            try:
                hw1 = c.read16(r['addr'])
                hw2 = c.read16(r['addr'] + 2) if timing.is_wide(hw1) else 0
                group, row = timing.pico_row(hw1, hw2)[:2]
            except (RuntimeError, ValueError, IndexError):
                group, row = '', ''
            return {'id': fc[i], 'seq': r['seq'], 'addr': r['addr'], 'text': ' '.join(str(r['text']).split()),
                    'row': r['row'] or row, 'group': group, 'flushed': r['flushed'],
                    'pending': r.get('pending', False), 'start': r['start'],
                    'cycles': r['cycles'], 'exec': r['exec'], 'refill': r['refill'],
                    'timed': r['timed'], 'sio': r['sio'], 'apb': r['apb']}

        def slots(u):
            e, f = at(u, ('E',)), at(u, ('F', 'W'))
            out = {'E': None, 'F': None}
            if e is not None:
                r = rows[e]
                k = u - r['start'] + 1
                out['E'] = dict(tok(e), k=k, refilling=k > r['exec'],
                                redirect=r['refill'] > 0 and k == r['exec'])
            if f is not None:
                held = rows[f]['stages'][u] == 'W'
                out['F'] = dict(tok(f), status='held' if held else 'fetch')
            return out, e, f

        now, _, _ = slots(t)
        cells = {}
        for u in range(t - TRAIL + 1, t + 1):
            s, e, f = slots(u)
            if e is not None:
                cells.setdefault(e, []).append([u, 'R' if s['E']['refilling'] else 'E'])
            if f is not None:
                cells.setdefault(f, []).append([u, 'W' if s['F']['status'] == 'held' else 'F'])
        trail = [dict(tok(i), cells=cells[i]) for i in sorted(cells, key=lambda i: fc[i])]
        # instructions that finished before cycle t
        done = self.seq - self.seq0 - sum(
            1 for r in self.rows if not r['flushed'] and r['start'] + r['cycles'] - 1 >= t)
        return {'t': t, 'cycle': t + 1, 'insns': max(0, done), 'E': now['E'], 'F': now['F'],
                'trail': trail, 'first': t - TRAIL + 1, 'base': self.base, 'total': self.total,
                'more': not c.halted or t < self.total - 1}
