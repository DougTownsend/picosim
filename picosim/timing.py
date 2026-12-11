"""
Cycle timing of three machines that run the same ARMv6-M program.

  multicycle  picosim's multi-cycle teaching datapath (the CPU diagram).
              Exact: the cycles the C++ FSM actually clocks.
  m0plus      the RP2040's Cortex-M0+, a 2-stage pipeline (fetch | decode +
              execute).  Cycle counts are RP2040 datasheet Table 81
              ("Cortex-M0+ instruction summary"), which assumes zero wait
              states: code and data in SRAM (or the XIP cache hitting).
  pipe3       a 3-stage teaching pipeline (fetch | decode | execute) with the
              same execute stage as the Cortex-M0+.  A taken branch has to
              refill two stages instead of one, so it costs one more cycle.

All three execute the program identically (the C++ core), so only timing
differs.  Timing is computed from the core's execution profile: for every
completed instruction, its encoding, whether it branched, whether a B<cond>
was taken, and where its data accesses went (memory, the SIO's single-cycle
IOPORT, APB peripherals, other AHB space).

Measured on a real RP2040 rather than taken from Table 81 (Testing,
hwtests/b04_io_timing.s; see docs/hardware-testing.md):
  * an access to an APB peripheral (IO_BANK0, PADS_BANK0, RESETS …) is
    slower than Table 81's 2 cycles, because the AHB-to-APB bridge adds wait
    cycles: a load takes 4 (APB_LOAD_EXTRA = 2) and a store 5
    (APB_STORE_EXTRA = 3).

Checked against the chip (Level 5 discovery, campaign D, chip1, 2026-11-10;
hwfacts/timing.json, replayed by tests/test_hwfacts.py): every one of the
92 instruction forms D times (ALU; loads from ROM; loads and stores to
striped SRAM, SRAM4/5, non-striped SRAM, the stack, APB, the SIO and the
PPB; branches; MRS/MSR/barriers/hints), run from all four SRAM code sites at both
alignments, and all 1,600 ordered pairs, took exactly the m0plus cycles
below: 0 differences, and the pairs add up (no interaction effects).  Not
covered by D: code fetched from flash through XIP (campaign F) and
exception entry/return (D4, in hwfacts/exceptions.json: entry 12 cycles
after the trigger, SVC 13; modelled since Stage 4).

Two cores (Stage 5 T5, measured by campaign I, hwfacts/dual_core.json,
2026-12-03): when both cores run, a data access may wait for the bus.  The
rule is in arbiter.py: one access per SRAM bank (or ROM) per cycle, the
higher BUS_PRIORITY wins a clash and at equal priority the core served
least recently there wins; the APB bridge takes one access at a time.  It
reproduces every measured case (tests/test_contention.py).  The waits are
added to the waiting core's m0_cycles (CPUCore.bus_wait_cycles counts them)
and are not in the per-instruction numbers below.

Not modelled, and reported instead of guessed:
  * Two-core contention on instruction fetches and on XIP (flash) data:
    not measured yet (it needs the flashed state on the board).
  * XIP cache misses: code in flash is timed as if every fetch hit the XIP
    cache (zero wait states).  A miss costs more, by an amount that depends
    on the access pattern (hwfacts/environment.json: a flash loop took 657
    cycles from a flushed cache and 157 cached; 16 loads from one line 269
    and 34), so an RP2040 total for code run from flash is a lower bound
    (summarize's 'flash_insns' says how many instructions that covers).
  * SVC and BKPT: their cost depends on exception entry/return and debug
    configuration (Table 81 note e); picosim also runs SVC calls directly.
  * Encodings that are not ARMv6-M (the simulator refuses to run them, so
    they only appear here if a scratch core was used).
"""

from functools import lru_cache

from .memmap import scratch_core, in_os, FLASH_BASE, FLASH_END

REGIONS = ('memory', 'SIO', 'APB', 'AHB')     # memory: ROM, flash or SRAM
RG_SIO, RG_APB = 1, 2
MACHINES = ('multicycle', 'm0plus', 'pipe3')
MACHINE_NAMES = {'multicycle': 'Multi-cycle (teaching datapath)',
                 'm0plus': '2-stage pipeline (RP2040 Cortex-M0+)',
                 'pipe3': '3-stage pipeline (teaching)'}
DEPTH = {'m0plus': 2, 'pipe3': 3}
PICO_CLOCK_MHZ = 125          # the Pico SDK's default system clock for RP2040
# Wait cycles the APB bridge adds to each access, measured on a real RP2040
# with Testing (hwtests/b04_io_timing.s, 2026-10-29): 32 LDRs from IO_BANK0,
# PADS_BANK0 or RESETS take 128 cycles, not 64; 32 STRs to PADS_BANK0 or
# IO_BANK0 take 160; 16 LDR + STR pairs take 144 (16 x (4 + 5)).
APB_LOAD_EXTRA = 2
APB_STORE_EXTRA = 3


def _popcount(v):
    return bin(v).count('1')


def is_wide(hw1):
    return (hw1 >> 11) in (0x1D, 0x1E, 0x1F)


# The 32-bit rows of Table 81, as data: (hw1 mask, hw1 value, hw2 mask, hw2
# value, row).  pico_row() and the core's live counter (m0_table) both read
# this list, so they cannot disagree.
WIDE_ROWS = (
    (0xF800, 0xF000, 0xD000, 0xD000, ('call/return', 'BL <label>', 'fixed', 3, True)),
    (0xFFFF, 0xF3BF, 0xFFF0, 0x8F40, ('system', 'DSB', 'fixed', 3, False)),
    (0xFFFF, 0xF3BF, 0xFFF0, 0x8F50, ('system', 'DMB', 'fixed', 3, False)),
    (0xFFFF, 0xF3BF, 0xFFF0, 0x8F60, ('system', 'ISB', 'fixed', 3, False)),
    (0xFFFF, 0xF3EF, 0xF000, 0x8000, ('system', 'MRS Rd, <specreg>', 'fixed', 3, False)),
    (0xFFF0, 0xF380, 0xFF00, 0x8800, ('system', 'MSR <specreg>, Rn', 'fixed', 3, False)),
)


@lru_cache(maxsize=None)
def pico_row(hw1, hw2=0):
    """Classify an encoding by its row in RP2040 datasheet Table 81.

    Returns (group, row, rule, n, pc_write):
      group    instruction class for the reports
      row      the Table 81 row, as printed there
      rule     'fixed' (n cycles), 'ldst' (2, or 1 if to the single-cycle I/O
               port), 'mul' (multiplier), 'bcond' (1, or 2 if taken),
               or None when Table 81 gives no number
      n        cycles for 'fixed'
      pc_write the instruction always writes the PC (so a pipeline refills)
    """
    if is_wide(hw1):
        for m1, v1, m2, v2, row in WIDE_ROWS:
            if (hw1 & m1) == v1 and (hw2 & m2) == v2:
                return row
        return ('not ARMv6-M', 'not a Cortex-M0+ instruction', None, 0, False)
    top5, top4 = hw1 >> 11, hw1 >> 12
    top6, top7, top8 = hw1 >> 10, hw1 >> 9, hw1 >> 8
    if top5 <= 2:
        return ('ALU', ('LSLS', 'LSRS', 'ASRS')[top5] + ' Rd, Rm, #<shift>', 'fixed', 1, False)
    if top5 == 3:
        return ('ALU', ('ADDS', 'SUBS')[(hw1 >> 9) & 1] + ' Rd, Rn, ' +
                ('Rm' if not (hw1 >> 10) & 1 else '#<imm>'), 'fixed', 1, False)
    if top5 <= 7:
        return ('ALU', ('MOVS Rd, #<imm>', 'CMP Rn, #<imm>', 'ADDS Rd, Rd, #<imm>',
                        'SUBS Rd, Rd, #<imm>')[top5 - 4], 'fixed', 1, False)
    if top6 == 0b010000:
        op = (hw1 >> 6) & 0xF
        names = ('ANDS', 'EORS', 'LSLS', 'LSRS', 'ASRS', 'ADCS', 'SBCS', 'RORS',
                 'TST', 'RSBS', 'CMP', 'CMN', 'ORRS', 'MULS', 'BICS', 'MVNS')
        if op == 0xD:
            return ('multiply', 'MULS Rd, Rm, Rd', 'mul', 1, False)
        return ('ALU', names[op] + ' (register)', 'fixed', 1, False)
    if top6 == 0b010001:
        op = (hw1 >> 8) & 3
        rd = (((hw1 >> 7) & 1) << 3) | (hw1 & 7)
        if op == 3:
            return ('call/return', 'BLX Rm' if (hw1 >> 7) & 1 else 'BX Rm', 'fixed', 2, True)
        if op == 1:
            return ('ALU', 'CMP Rn, Rm', 'fixed', 1, False)
        if rd == 15:
            return ('branch', 'ADD PC, PC, Rm' if op == 0 else 'MOV PC, Rm', 'fixed', 2, True)
        return ('ALU', 'ADD Rd, Rd, Rm' if op == 0 else 'MOV Rd, Rm', 'fixed', 1, False)
    if top5 == 0b01001:
        return ('load', 'LDR Rd, <label>', 'ldst', 2, False)
    if top4 == 0b0101:
        opa = (hw1 >> 9) & 7
        row = ('STR', 'STRH', 'STRB', 'LDRSB', 'LDR', 'LDRH', 'LDRB', 'LDRSH')[opa] + ' Rd, [Rn, Rm]'
        return ('store' if opa <= 2 else 'load', row, 'ldst', 2, False)
    if top4 in (0b0110, 0b0111, 0b1000):
        load = (hw1 >> 11) & 1
        w = {0b0110: '', 0b0111: 'B', 0b1000: 'H'}[top4]
        return ('load' if load else 'store', ('LDR' if load else 'STR') + w + ' Rd, [Rn, #<imm>]',
                'ldst', 2, False)
    if top4 == 0b1001:
        load = (hw1 >> 11) & 1
        return ('load' if load else 'store', ('LDR' if load else 'STR') + ' Rd, [SP, #<imm>]',
                'ldst', 2, False)
    if top5 == 0b10100:
        return ('ALU', 'ADR Rd, <label>', 'fixed', 1, False)
    if top5 == 0b10101:
        return ('ALU', 'ADD Rd, SP, #<imm>', 'fixed', 1, False)
    if top8 == 0b10110000:
        return ('ALU', ('SUB' if (hw1 >> 7) & 1 else 'ADD') + ' SP, SP, #<imm>', 'fixed', 1, False)
    if top8 == 0b10110010:
        return ('ALU', ('SXTH', 'SXTB', 'UXTH', 'UXTB')[(hw1 >> 6) & 3] + ' Rd, Rm', 'fixed', 1, False)
    if top8 == 0b10111010 and ((hw1 >> 6) & 3) != 2:
        return ('ALU', ('REV', 'REV16', '', 'REVSH')[(hw1 >> 6) & 3] + ' Rd, Rm', 'fixed', 1, False)
    if top7 == 0b1011010:
        n = _popcount(hw1 & 0x1FF)
        return ('push/pop', 'PUSH {<loreglist>, LR}' if hw1 & 0x100 else 'PUSH {<loreglist>}',
                'fixed', 1 + n, False)
    if top8 == 0b10111100:
        return ('push/pop', 'POP {<loreglist>}', 'fixed', 1 + _popcount(hw1 & 0xFF), False)
    if top8 == 0b10111101:
        return ('call/return', 'POP {<loreglist>, PC}', 'fixed', 3 + _popcount(hw1 & 0x1FF), True)
    if top8 == 0b10111110:
        return ('OS / debug', 'BKPT #<imm>', None, 0, False)
    if top8 == 0b10111111 and not hw1 & 0xF:
        op = (hw1 >> 4) & 0xF
        # WFE / WFI: 2 cycles "excluding time spent waiting" (nothing waits here)
        return ('system', ('NOP', 'YIELD', 'WFE', 'WFI', 'SEV')[op] if op < 5 else 'NOP (hint)',
                'fixed', 2 if op in (2, 3) else 1, False)
    if (hw1 & 0xFFEF) == 0xB662:
        return ('system', 'CPSID i' if hw1 & 0x10 else 'CPSIE i', 'fixed', 1, False)
    if top5 == 0b11000:
        return ('push/pop', 'STM Rn!, {<loreglist>}', 'fixed', 1 + _popcount(hw1 & 0xFF), False)
    if top5 == 0b11001:
        rn = (hw1 >> 8) & 7
        row = 'LDM Rn, {<loreglist>}' if (hw1 >> rn) & 1 else 'LDM Rn!, {<loreglist>}'
        return ('push/pop', row, 'fixed', 1 + _popcount(hw1 & 0xFF), False)
    if top4 == 0b1101:
        cond = (hw1 >> 8) & 0xF
        if cond == 0xF:
            return ('OS / debug', 'SVC #<imm>', None, 0, False)
        if cond == 0xE:
            return ('not ARMv6-M', 'UDF', None, 0, False)
        return ('branch', 'B<cc> <label>', 'bcond', 1, False)
    if top5 == 0b11100:
        return ('branch', 'B <label>', 'fixed', 2, True)
    return ('not ARMv6-M', 'not a Cortex-M0+ instruction', None, 0, False)


@lru_cache(maxsize=None)
def multicycle_profile(hw1, hw2=0):
    """The multi-cycle FSM's states for one encoding, clocked on a scratch core.

    Returns {'cycles', 'phases': {phase: n}, 'bus': cycles with a gate on the
    bus, 'mem': cycles with MEM.EN (fetch reads included), 'alu': cycles the
    ALU computes, 'mul_exec': EXECUTE_COMMIT cycles of a MULS} or None.
    Every count here is a function of the encoding alone.
    """
    c = scratch_core(hw1, hw2)     # in SRAM; only the states matter
    phases, bus, mem, alu, mul = {}, 0, 0, 0, 0
    n = 0
    try:
        while True:
            info = c.step_cycle()
            n += 1
            sig = info['signals']
            phases[info['phase']] = phases.get(info['phase'], 0) + 1
            if any(s.startswith('Gate') for s in sig):
                bus += 1
            if 'MEM.EN' in sig:
                mem += 1
            if info['state'] != 'DECODE' and any(s.startswith('ALUK=') for s in sig):
                alu += 1
            if info['state'] == 'EXECUTE_COMMIT' and 'ALUK=MUL' in sig:
                mul += 1
            if info['last'] or c.halted:
                break
    except (RuntimeError, ValueError):
        return None
    return {'cycles': n, 'phases': phases, 'bus': bus, 'mem': mem, 'alu': alu, 'mul_exec': mul}


def _agg(e):
    """Normalise one record (or an address's totals) from the core."""
    return {'execs': e.get('execs', 1),
            'taken': e.get('taken', 1 if e.get('cond_taken') else 0),
            'sio': e['reads'][RG_SIO] + e['writes'][RG_SIO],
            'apb_r': e['reads'][RG_APB], 'apb_w': e['writes'][RG_APB]}


def cycles(machine, hw1, hw2, e, mul_cycles=1, wait=0):
    """Total cycles of `e` (a record, or an address's totals) on `machine`.

    None when the machine's timing for this encoding is not defined (SVC,
    BKPT, non-ARMv6-M).  `mul_cycles` is the multiplier's latency (1 = the
    RP2040's fast multiplier, 32 = the Cortex-M0+'s small iterative option);
    `wait` is memory wait states per access, for the multi-cycle machine.
    """
    a = _agg(e)
    x = a['execs']
    if machine == 'multicycle':
        p = multicycle_profile(hw1, hw2)
        if p is None:
            return None
        return x * (p['cycles'] + wait * p['mem'] + (mul_cycles - 1) * p['mul_exec'])
    group, row, rule, n, pc_write = pico_row(hw1, hw2)
    if rule is None:
        return None
    if rule == 'fixed':
        t = n * x
    elif rule == 'ldst':
        t = 2 * x - a['sio']          # "2 if to AHB interface or SCS, 1 if to single-cycle I/O port"
        t += APB_LOAD_EXTRA * a['apb_r'] + APB_STORE_EXTRA * a['apb_w']   # measured: see the top
    elif rule == 'mul':
        t = mul_cycles * x
    else:                             # 'bcond': "2 if taken, 1 if not-taken"
        t = x + a['taken']
    if machine == 'pipe3':
        t += refills(hw1, hw2, e)     # one more stage to refill per taken branch
    return t


# ── the core's live RP2040 cycle counter ────────────────────────────────────
# CPUCore.m0_cycles counts the m0plus cycles of every instruction as it
# completes, with exactly the rules of cycles() above: install() hands the
# core this module's table (one code per 16-bit encoding, the 32-bit rows of
# WIDE_ROWS) and the measured APB extras.  A code is rule << 8 | n.
# Instructions with no time (SVC, BKPT) add nothing and are counted in
# CPUCore.m0_untimed instead.  Like Table 81, it assumes zero wait states:
# code fetched from flash through the XIP cache is counted as if it hit.

RULE_CODES = {None: 0, 'fixed': 1, 'ldst': 2, 'mul': 3, 'bcond': 4}


def _code(row):
    group, name, rule, n, pc_write = row
    return RULE_CODES[rule] << 8 | (n & 0xFF)


@lru_cache(maxsize=None)
def m0_table():
    """(narrow, wide): the codes for every 16-bit encoding (0 for the first
    halfword of a 32-bit one), and [m1, v1, m2, v2, code] per WIDE_ROWS row."""
    narrow = tuple(0 if is_wide(h) else _code(pico_row(h)) for h in range(0x10000))
    wide = tuple((m1, v1, m2, v2, _code(row)) for m1, v1, m2, v2, row in WIDE_ROWS)
    return narrow, wide


@lru_cache(maxsize=None)
def _m0_table_args():
    """m0_table() as the core takes it: the 65,536 codes as uint16 bytes in
    this computer's own byte order, which the core copies straight into its
    table (one copy per machine, not 65,536 conversions), and the wide rows
    as lists."""
    from array import array
    narrow, wide = m0_table()
    return array('H', narrow).tobytes(), [list(w) for w in wide]


def install(core, mul_cycles=1):
    """Turn on core.m0_cycles (the RP2040 model's live cycle count)."""
    narrow, wide = _m0_table_args()
    core.m0_set_table(narrow, wide, APB_LOAD_EXTRA, APB_STORE_EXTRA, mul_cycles)


def refills(hw1, hw2, e):
    """How many times these executions redirected the PC (pipeline refills)."""
    a = _agg(e)
    group, row, rule, n, pc_write = pico_row(hw1, hw2)
    if pc_write:
        return a['execs']
    if rule == 'bcond':
        return a['taken']
    return 0


GROUPS = ('ALU', 'multiply', 'load', 'store', 'push/pop', 'branch', 'call/return',
          'system', 'OS / debug', 'not ARMv6-M')


def summarize(profile, mul_cycles=1, wait=0, asm=None):
    """Whole-run metrics from CPUCore.profile() for every machine."""
    asm = asm or {}
    out = {m: {'cycles': 0, 'untimed': 0} for m in MACHINES}
    insns = 0
    groups = {g: {'insns': 0, **{m: 0 for m in MACHINES}} for g in GROUPS}
    phases, bus, mem, alu = {}, 0, 0, 0
    fetch_reads = 0
    data = {'reads': [0, 0, 0, 0], 'writes': [0, 0, 0, 0]}
    branches = {'cond': 0, 'cond_taken': 0, 'pc_writes': 0}
    rows = []
    # "your code only": the definition Stretch goals use (challenge.measure):
    # every address outside picosim's built-in OS
    own = {'insns': 0, 'machines': {m: {'cycles': 0, 'untimed': 0} for m in MACHINES}}
    flash_insns = 0           # instructions fetched from flash (timed as XIP cache hits)
    for e in profile:
        hw1, hw2, x = e['hw1'], e['hw2'], e['execs']
        insns += x
        mine = not in_os(e['addr'])
        if mine:
            own['insns'] += x
        if FLASH_BASE <= e['addr'] < FLASH_END:
            flash_insns += x
        group, row, rule, n, pc_write = pico_row(hw1, hw2)
        groups[group]['insns'] += x
        for i in range(4):
            data['reads'][i] += e['reads'][i]
            data['writes'][i] += e['writes'][i]
        if rule == 'bcond':
            branches['cond'] += x
            branches['cond_taken'] += e['taken']
        branches['pc_writes'] += refills(hw1, hw2, e)
        p = multicycle_profile(hw1, hw2)
        if p:
            for k, v in p['phases'].items():
                phases[k] = phases.get(k, 0) + v * x
            bus += p['bus'] * x
            mem += p['mem'] * x
            alu += p['alu'] * x
            fetch_reads += (2 if is_wide(hw1) else 1) * x
        row_c = {}
        for m in MACHINES:
            t = cycles(m, hw1, hw2, e, mul_cycles, wait)
            row_c[m] = t
            if t is None:
                out[m]['untimed'] += x
            else:
                out[m]['cycles'] += t
                groups[group][m] += t
            if mine and t is None:
                own['machines'][m]['untimed'] += x
            elif mine:
                own['machines'][m]['cycles'] += t
        rows.append({'addr': e['addr'], 'text': asm.get(e['addr'], '?'), 'row': row,
                     'group': group, 'execs': x, 'cycles': row_c})
    for m in MACHINES:
        timed = insns - out[m]['untimed']
        out[m]['cpi'] = out[m]['cycles'] / timed if timed else 0.0
        out[m]['insns_timed'] = timed
    for m in MACHINES:
        o = own['machines'][m]
        timed = own['insns'] - o['untimed']
        o['cpi'] = o['cycles'] / timed if timed else 0.0
    mc = out['multicycle']['cycles']
    # the costliest instructions, by the multi-cycle datapath's cycles and by the RP2040's
    top_m0 = sorted(rows, key=lambda r: -(r['cycles']['m0plus'] or 0))[:8]
    rows.sort(key=lambda r: -(r['cycles']['multicycle'] or 0))
    return {'insns': insns, 'machines': out, 'groups': groups,
            'phases': phases, 'bus_cycles': bus, 'mem_cycles': mem, 'alu_cycles': alu,
            'fetch_reads': fetch_reads, 'data': data, 'branches': branches,
            'multicycle_total': mc, 'top': rows[:8], 'top_m0plus': top_m0, 'own': own,
            'flash_insns': flash_insns, 'mul_cycles': mul_cycles, 'wait': wait}


# ── pipeline occupancy ───────────────────────────────────────────────────────
# One convention for every picture of the pipeline (the main window's
# pipeline view, the Performance window's chart and the guide's tables): an
# instruction enters each earlier stage in the first cycle that stage is
# free, which is the cycle the instruction ahead of it moves on, and waits
# there ('W') until the next stage is free.  On the 2-stage pipeline an
# instruction is fetched (F) in the first Execute cycle of the one ahead of
# it, and waits in IF/EX (W) while that one needs more cycles.  After the PC
# is redirected the pipeline starts again: the target is fetched in the
# branch's refill cycle.


def _restart(s, depth):
    """Where an instruction that executes from cycle s entered each earlier
    stage when the pipeline was empty before it (the start, or a redirect)."""
    return [s - (depth - 1 - k) for k in range(depth - 1)]


def _occupy(stages, ent, leave, last=None):
    """Mark the earlier stages: stage k from ent[k] up to leave[k] - 1 (or
    `last`, for a flushed instruction): its first cycle F or D, then W."""
    for k, a in enumerate(ent):
        b = leave[k] - 1 if k < len(leave) else last
        if last is not None:
            b = min(b, last)
        for u in range(a, b + 1):
            stages[u] = ('F' if k == 0 else 'D') if u == a else 'W'


def pending_stages(enter, t, depth=2):
    """The earlier-stage cells of the instruction that executes from cycle t,
    which entered its stages at `enter` (None: an empty pipeline)."""
    ent = list(enter) if enter is not None else _restart(t, depth)
    st = {}
    _occupy(st, ent, ent[1:] + [t])
    return st


def schedule(machine, recs, mul_cycles=1, asm=None, next_addr=None, t0=0, enter=None):
    """Lay out `recs` (CPUCore.recent()) on a pipeline, cycle by cycle.

    Each instruction i starts executing at cycle s_i and executes for c_i
    cycles; the next one starts at s_i + c_i.  Before s_i it is in the
    earlier stages (Fetch; Fetch then Decode for 3 stages), entered as the
    convention above says.  When an instruction redirects the PC, the
    instructions behind it in the pipeline were fetched from the wrong
    (sequential) addresses: they are flushed after the branch's last
    execute cycle, and the branch's remaining cycles refill the pipeline.
    `next_addr` (the PC) adds the instruction that is in the earlier stages
    after the last completed one.

    The cycle in which the real Cortex-M0+ fetches an instruction is not
    published (it fetches up to 32 bits ahead); F marks the cycle in which an
    instruction enters the fetch stage of this model.  The execute-stage
    cycle counts are Table 81's (with the measured APB access times).

    `t0` is the cycle in which the first instruction starts executing, and
    `enter` where it entered the earlier stages (the 'next' of an earlier
    call; None: the pipeline was empty), so a long run can be laid out a few
    instructions at a time.  Returns {'machine', 'depth', 'rows', 'total',
    'next'}: 'next' is `enter` for the instruction after the last row.
    """
    asm = asm or {}
    depth = DEPTH[machine]
    rows, t = [], t0
    ent = list(enter) if enter is not None else None
    for r in recs:
        hw1, hw2 = r['hw1'], r['hw2']
        c = cycles(machine, hw1, hw2, r, mul_cycles)
        timed = c is not None
        if not timed:
            c = 1
        ref = refills(hw1, hw2, r) * (depth - 1) if timed else 0
        if ent is None:
            ent = _restart(t, depth)
        stages = {}
        _occupy(stages, ent, ent[1:] + [t])
        for k in range(c):
            stages[t + k] = 'E'
        group, row, rule, n, pc_write = pico_row(hw1, hw2)
        rows.append({'seq': r['seq'], 'addr': r['addr'], 'text': asm.get(r['addr'], '?'),
                     'row': row, 'start': t, 'cycles': c, 'exec': c - ref, 'refill': ref,
                     'timed': timed, 'stages': stages, 'flushed': False,
                     'sio': r['reads'][RG_SIO] + r['writes'][RG_SIO],
                     'apb': r['reads'][RG_APB] + r['writes'][RG_APB]})
        full = ent + [t]                  # where this one entered every stage
        if ref:
            # the wrong-path instructions behind the branch: each one stage
            # further back, flushed after the branch's last execute cycle
            size = 4 if is_wide(hw1) else 2
            at = t + c - ref - 1
            for k in range(1, depth):
                a = r['addr'] + size + 2 * (k - 1)
                w = full[k:]
                st = {}
                _occupy(st, w, w[1:], last=at)
                rows.append({'seq': None, 'addr': a, 'text': asm.get(a, '(next halfword)'),
                             'row': '', 'start': at + 1, 'cycles': 0, 'exec': 0, 'refill': 0,
                             'timed': True, 'stages': st, 'flushed': True, 'sio': 0, 'apb': 0})
            ent = None                    # the target starts an empty pipeline
        else:
            ent = full[1:]
        t += c
    nxt = ent if ent is not None else _restart(t, depth)
    if next_addr is not None and recs:
        # the instruction that executes next is already in the earlier stages
        rows.append({'seq': None, 'addr': next_addr, 'text': asm.get(next_addr, '?'), 'row': '',
                     'start': t, 'cycles': 0, 'exec': 0, 'refill': 0, 'timed': True,
                     'stages': pending_stages(nxt, t, depth), 'flushed': False, 'pending': True,
                     'sio': 0, 'apb': 0})
    return {'machine': machine, 'depth': depth, 'rows': rows, 'total': t, 'next': nxt}
