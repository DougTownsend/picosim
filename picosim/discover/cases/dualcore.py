"""
Campaign I, part 1: what the second core does on the chip (Stage 5).
In the reset-halt state.  Core 0 runs short routines (Mini) and times
everything with its own SysTick; core 1 is never driven by the debugger.
Before each case core 1 is reset into the boot ROM (flashguard.reset_core1,
the PSM write approved 2026-11-17), core 0 launches it with the boot ROM's
real handshake (0, 0, 1, VTOR, SP, entry, each echoed, SEV after each
write as the SDK does) into a small
routine in CORE1_AREA, and after the case core 1 is reset again, so it
always ends parked in the boot ROM.  The SIO FIFO is written only by these
routines (user approved 2026-12-03, campaign I only); the debugger never
writes it.  Cases:
  launch      each handshake word's echo, and the cycles from core 0's
              last write to core 1's first FIFO word (its first store)
  fifo_wake   does a FIFO write alone (no SEV) wake core 1 from WFE?
  fifo_rt     FIFO round trip: core 0 writes, core 1 echoes in a tight
              loop, core 0 sees VLD (16 repeats)
  wfe_sev     core 1 in WFE; core 0 SEV, then core 1 writes the FIFO:
              SEV to VLD (16 repeats)
  fifo_depth  core 1 never reads: FIFO_ST after each of 10 writes (RDY,
              WOF after the 9th), a read of an empty FIFO (ROE), and the
              write-to-clear
Timing is in core 0 cycles; every number includes core 0's poll loop
(said in each fact's note).  Output: dual_core.json.
"""
import os
import subprocess
import tempfile
import time

NAME, TITLE, AGENT_BASED = 'dualcore', 'I: dual core (launch, FIFO, WFE/SEV)', False

CORE1_AREA, CORE1_SIZE = 0x20031000, 0x1000
CORE1_CODE, CORE1_STACK = CORE1_AREA, CORE1_AREA + CORE1_SIZE
REPEATS = 16

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n.text\n.align 2\n"
SIO_EQU = ".equ SIO, 0xD0000000\n.equ ST, 0x50\n.equ WR, 0x54\n.equ RD, 0x58\n.equ CVR, 0xE000E018\n"

# Core 0's launch: the SDK's multicore_launch_core1_raw(), stamping each
# word.  BUF+0x100: the 6 words.  BUF: per word [stamp before write,
# echo, stamp when VLD seen]; then [stamp when core 1's first word seen,
# that word].
C0_LAUNCH = """
    ldr r0, =SIO
    ldr r1, =CVR
    ldr r2, =BUF
    ldr r3, =BUF + 0x100
    movs r4, #0
next:
    lsls r5, r4, #2
    ldr r6, [r3, r5]
    cmp r6, #0
    bne 1f
2:  ldr r7, [r0, #ST]          @ drain
    lsls r7, r7, #31
    beq 3f
    ldr r7, [r0, #RD]
    b 2b
3:  sev
1:  ldr r7, [r0, #ST]          @ wait RDY (bit 1)
    lsrs r7, r7, #2
    bcc 1b
    ldr r7, [r1]
    str r6, [r0, #WR]
    sev                        @ as the SDK's multicore_fifo_push_blocking()
    str r7, [r2]
5:  ldr r7, [r0, #ST]          @ wait VLD (bit 0)
    lsls r7, r7, #31
    beq 5b
    ldr r7, [r1]
    str r7, [r2, #8]
    ldr r7, [r0, #RD]
    str r7, [r2, #4]
    adds r2, #12
    cmp r7, r6
    beq 6f
    movs r4, #0                @ wrong echo: start again, as the SDK does
    b next
6:  adds r4, #1
    cmp r4, #6
    bne next
7:  ldr r7, [r0, #ST]          @ core 1's first word
    lsls r7, r7, #31
    beq 7b
    ldr r7, [r1]
    str r7, [r2]
    ldr r7, [r0, #RD]
    str r7, [r2, #4]
"""

C0_FIFO_RT = C0_LAUNCH + """
    ldr r2, =BUF + 0x200
    movs r4, #0
8:  ldr r7, [r1]
    str r4, [r0, #WR]
9:  ldr r6, [r0, #ST]
    lsls r6, r6, #31
    beq 9b
    ldr r6, [r1]
    subs r7, r7, r6
    str r7, [r2]
    ldr r6, [r0, #RD]
    str r6, [r2, #4]
    adds r2, #8
    adds r4, #1
    cmp r4, #REPEATS
    bne 8b
"""

C0_WFE_SEV = C0_LAUNCH + """
    ldr r2, =BUF + 0x200
    movs r4, #0
8:  ldr r6, =2000              @ let core 1 reach its WFE
10: subs r6, #1
    bne 10b
11: ldr r6, [r0, #ST]          @ drain anything an earlier wake sent
    lsls r6, r6, #31
    beq 12f
    ldr r6, [r0, #RD]
    b 11b
12: ldr r7, [r1]
    sev
9:  ldr r6, [r0, #ST]
    lsls r6, r6, #31
    beq 9b
    ldr r6, [r1]
    subs r7, r7, r6
    str r7, [r2]
    ldr r6, [r0, #RD]
    str r6, [r2, #4]
    adds r2, #8
    adds r4, #1
    cmp r4, #REPEATS
    bne 8b
"""

C0_FIFO_DEPTH = C0_LAUNCH + """
    ldr r2, =BUF + 0x200
    ldr r6, [r0, #ST]
    str r6, [r2]
    adds r2, #4
    movs r4, #0
8:  str r4, [r0, #WR]
    ldr r6, [r0, #ST]
    str r6, [r2]
    adds r2, #4
    adds r4, #1
    cmp r4, #10
    bne 8b
    ldr r6, [r0, #RD]          @ core 1 sent nothing more: an empty read
    str r6, [r2]
    ldr r6, [r0, #ST]
    str r6, [r2, #4]
    str r6, [r0, #ST]          @ any write clears WOF and ROE
    ldr r6, [r0, #ST]
    str r6, [r2, #8]
"""

# Does a FIFO write alone wake the other core from WFE?  Core 1 clears its
# event (SEV; WFE) and sleeps; core 0 writes a word with no SEV and polls
# VLD for a bounded time.  BUF+0x200: polls left (0 = core 1 never woke),
# then after an SEV, core 1's word (it must be alive).
C0_FIFO_WAKE = C0_LAUNCH + """
    ldr r6, =2000
10: subs r6, #1
    bne 10b
    ldr r2, =BUF + 0x200
    movs r4, #0x55
    str r4, [r0, #WR]
    ldr r6, =3000
1:  ldr r7, [r0, #ST]
    lsls r7, r7, #31
    bne 2f
    subs r6, #1
    bne 1b
2:  str r6, [r2]
    sev
3:  ldr r7, [r0, #ST]
    lsls r7, r7, #31
    beq 3b
    ldr r7, [r0, #RD]
    str r7, [r2, #4]
"""

# Core 1's routines.  Each starts by sending one word (0xC1C1C1C1).
C1_HELLO = """
    ldr r0, =SIO
    ldr r1, =0xC1C1C1C1
    str r1, [r0, #WR]
"""
C1 = {
    'launch': C1_HELLO + "1:  b 1b\n",
    'fifo_rt': C1_HELLO + """
1:  ldr r1, [r0, #ST]
    lsls r1, r1, #31
    beq 1b
    ldr r1, [r0, #RD]
    str r1, [r0, #WR]
    b 1b
""",
    'wfe_sev': C1_HELLO + """
    movs r2, #0
1:  wfe
    adds r2, #1
    str r2, [r0, #WR]
    b 1b
""",
    'fifo_depth': C1_HELLO + "1:  b 1b\n",
    'fifo_wake': C1_HELLO + """
    sev
    wfe
    wfe
    ldr r1, [r0, #RD]
    str r1, [r0, #WR]
1:  b 1b
""",
}
C0 = {'launch': C0_LAUNCH, 'fifo_rt': C0_FIFO_RT, 'wfe_sev': C0_WFE_SEV, 'fifo_depth': C0_FIFO_DEPTH, 'fifo_wake': C0_FIFO_WAKE}


def assemble(body, addr, extra_equ=''):
    """Thumb machine code for `body` placed at `addr` (GNU as + ld)."""
    d = tempfile.mkdtemp(prefix='picosim-dual-')
    s, o, e, b = (os.path.join(d, n) for n in ('a.s', 'a.o', 'a.elf', 'a.bin'))
    with open(s, 'w') as f:
        f.write(HDR + SIO_EQU + extra_equ + ".global _start\n.thumb_func\n_start:\n" + body +
                "\n    bkpt #0x43\n.ltorg\n")
    for cmd in (['arm-none-eabi-as', '-mthumb', '-mcpu=cortex-m0plus', s, '-o', o],
                ['arm-none-eabi-ld', f'-Ttext=0x{addr:08X}', '-e', '_start', o, '-o', e],
                ['arm-none-eabi-objcopy', '-O', 'binary', e, b]):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"{cmd[0]}: {r.stderr.strip()[:400]}")
    with open(b, 'rb') as f:
        return f.read()


def dry_cases(ctx):
    return []


def _words(raw):
    return [int.from_bytes(raw[i:i + 4], 'little') for i in range(0, len(raw), 4)]


def _dt(a, b):
    """SysTick counts down, 24 bits."""
    return (a - b) & 0xFFFFFF


def run_case(ctx, t, m, name, monitor):
    from .. import flashguard
    from .peripherals import Mini
    r = t.rsp
    flashguard.reset_core1(monitor)
    r.write_mem(CORE1_AREA, bytes(CORE1_SIZE))
    c1 = assemble(C1[name], CORE1_CODE)
    r.write_mem(CORE1_CODE, c1)
    vtor = Mini.VEC                              # never 0: the boot ROM takes a 0 as 'start again'
    words = [0, 0, 1, vtor, CORE1_STACK, CORE1_CODE | 1]
    r.write_mem(Mini.BUF, bytes(0x400))
    r.write_mem(Mini.BUF + 0x100, b''.join(w.to_bytes(4, 'little') for w in words))
    c0 = assemble(C0[name], Mini.CODE, f".equ BUF, 0x{Mini.BUF:08X}\n.equ REPEATS, {REPEATS}\n")
    if len(c0) > Mini.BUF - Mini.CODE:
        raise RuntimeError(f"{name}: core 0 routine too long ({len(c0)} bytes)")
    res = m.call(c0, timeout=2.0)
    buf = _words(r.read_mem(Mini.BUF, 0x400))
    flashguard.reset_core1(monitor)
    out = {'end': res['end']}
    hs, i = [], 0
    while i + 3 <= 0x40 and buf[i + 2]:
        hs.append({'sent': f"0x{words[len(hs) % 6]:08X}", 'echo': f"0x{buf[i + 1]:08X}",
                   'cycles': _dt(buf[i], buf[i + 2])})
        i += 3
        if len(hs) == 6:
            break
    out['handshake'] = hs
    if len(hs) == 6:
        out['first_word'] = f"0x{buf[i + 1]:08X}"
        out['last_write_to_first_word'] = _dt(buf[i - 3], buf[i])
    tail = buf[0x80:]
    if name in ('fifo_rt', 'wfe_sev'):
        vals = [tail[2 * k] & 0xFFFFFF for k in range(REPEATS)]
        out['cycles'] = vals
        out['echo'] = [tail[2 * k + 1] for k in range(REPEATS)]
        out['min'], out['max'] = (min(vals), max(vals)) if vals else (None, None)
    if name == 'fifo_wake':
        out['polls_left'] = tail[0]
        out['fifo_write_woke_core1'] = tail[0] != 0
        out['after_sev'] = f"0x{tail[1]:08X}"
    if name == 'fifo_depth':
        st = tail[:11]
        out['fifo_st_before'] = f"0x{st[0]:X}"
        out['fifo_st_after_write'] = [f"0x{v:X}" for v in st[1:11]]
        out['empty_read'] = f"0x{tail[11]:08X}"
        out['fifo_st_after_empty_read'] = f"0x{tail[12]:X}"
        out['fifo_st_after_clear'] = f"0x{tail[13]:X}"
    return out


NOTES = {
    'launch': "core 0 cycles: each word from just before its FIFO write to seeing core 1's echo (VLD); "
              "last_write_to_first_word: from the last launch word's write to seeing core 1's first word. "
              "Includes core 0's poll loop (ldr, lsls, beq: about 4 cycles per turn on SIO).",
    'fifo_rt': "core 0 cycles from its FIFO write to seeing the echo (VLD), core 1 in a tight read-echo loop",
    'wfe_sev': "core 0 cycles from SEV to seeing core 1's FIFO word; core 1 sleeps in WFE, wakes, "
               "increments and writes",
    'fifo_wake': "core 1 asleep in WFE with its event cleared; core 0 writes the FIFO with no SEV and polls VLD "
                 "3000 times (about 12000 cycles); polls_left 0 = the write alone did not wake core 1. "
                 "after_sev: core 1's word after core 0's SEV (it echoes 0x55: proof it was alive)",
    'fifo_depth': "FIFO_ST bits: 0 VLD, 1 RDY, 2 WOF, 3 ROE; core 1 never reads",
}


NOTES_1B = {
    'wfe': "core 1 counts its passes through WFE (in SRAM; 'fifo' also writes each count to the FIFO); "
           "core 0 sends one SEV, waits ~10000 cycles, reads the count, then a second SEV",
    'spinlock': "SPINLOCK31: a read claims (non-zero) or returns 0 when held; any write releases; "
                "SPINLOCK_ST bit 31",
    'contention_2': "as contention, with a NOP between one side's loads (gap0: core 0, gap1: core 1) so clashes "
                    "recur, at BUS_PRIORITY equal / PROC0 high / PROC1 high (put back after)",
    'contention': "core 0 cycles for 64 loads from core0_address (8 repeats), its code in SCRATCH_Y; "
                  "core 1 in SCRATCH_X sleeping or loading/storing core1_address in an 8x unrolled loop; "
                  "BUS_PRIORITY at its reset value (equal)",
}


def run(ctx):
    from .. import facts as FX
    from .. import safety
    from .peripherals import Mini, SYST, _dw
    t = ctx.t
    safety.check_write(CORE1_AREA, 4, 0, ctx.pins, why='campaign I: core 1 routine area')
    t.reset_halt()
    t.vector_catch('none')
    monitor = lambda c: t.rsp.monitor(c, timeout=15.0)              # noqa: E731
    m = Mini(t, ctx.pins, ctx.log)
    m.save()
    results, fs = {}, []
    try:
        m.setup()
        _dw(t, SYST, 0, ctx.pins)
        _dw(t, SYST + 4, 0xFFFFFF, ctx.pins)
        _dw(t, SYST + 8, 0, ctx.pins)
        _dw(t, SYST, 5, ctx.pins)
        for name in ('launch', 'fifo_wake', 'fifo_rt', 'wfe_sev', 'fifo_depth'):
            t0 = time.monotonic()
            try:
                results[name] = run_case(ctx, t, m, name, monitor)
            except Exception as e:                                  # noqa: BLE001 - recorded, the rest goes on
                results[name] = {'error': str(e)[:300]}
            ctx.log(f"I {name}: {results[name].get('end', results[name].get('error'))} "
                    f"({time.monotonic() - t0:.1f} s)")
            fs.append(FX.fact(f"dual_core.{name}", results[name], note=NOTES[name], source='measured'))
        for a, n in ((SCRATCH_X, 0x1000), (SCRATCH_Y, 0x1000), (DATA, 0x20)):
            safety.check_write(a, 4, 0, ctx.pins, why='campaign I: contention')
        try:
            more = run_part1b(ctx, t, m, monitor)
        except Exception as e:                                      # noqa: BLE001
            more = {'error': str(e)[:300]}
        try:
            more.update(run_part1c(ctx, t, m, monitor))
        except Exception as e:                                      # noqa: BLE001
            more['contention_2'] = {'error': str(e)[:300]}
        results.update(more)
        for k, v in more.items():
            fs.append(FX.fact(f"dual_core.{k}", v, source='measured', note=NOTES_1B.get(k if k in NOTES_1B else k.split('_')[0], '')))
    finally:
        try:
            from .. import flashguard
            flashguard.reset_core1(monitor)
        finally:
            m.restore()
    prov = ctx.provenance(None, campaign='I (part 1)')
    path = ctx.write_facts('dual_core.json', 'dual-core', prov, fs, results=results)
    errs = sum(1 for v in results.values() if 'error' in v or v.get('end') != 'done')
    ctx.status(NAME, 'partial' if errs else 'done', facts=path, differences=0)
    return path


# ── part 1b (2026-12-03): WFE latch, spinlocks, contention ─────────────────

SCRATCH_X, SCRATCH_Y = 0x20040000, 0x20041000      # core 1's / core 0's code for contention
DATA = 0x20020000                                    # the words contended for (striped SRAM)
COUNT = CORE1_AREA + 0x800                           # core 1's pass counter (wfe_latch)

# One SEV, then how many times does core 1 pass its WFE?  'sram': core 1
# only counts in SRAM (no FIFO write that could wake anything); 'fifo':
# it also writes each count to the FIFO.
C1_LATCH = C1_HELLO + """
    ldr r3, =COUNT
    movs r2, #0
    str r2, [r3]
    sev
    wfe                        @ clears the event (set by SEV)
1:  wfe
    adds r2, #1
    str r2, [r3]
    {fifo}
    b 1b
"""
C0_LATCH = C0_LAUNCH + """
    ldr r6, =3000              @ core 1 reaches its WFE
10: subs r6, #1
    bne 10b
11: ldr r6, [r0, #ST]          @ drain
    lsls r6, r6, #31
    beq 12f
    ldr r6, [r0, #RD]
    b 11b
12: ldr r2, =BUF + 0x200
    ldr r3, =COUNT
    ldr r6, [r3]
    str r6, [r2]               @ passes before the SEV (expect 0)
    sev
    ldr r6, =5000
13: subs r6, #1
    bne 13b
    ldr r6, [r3]
    str r6, [r2, #4]           @ passes after one SEV
    sev
    ldr r6, =5000
14: subs r6, #1
    bne 14b
    ldr r6, [r3]
    str r6, [r2, #8]           @ passes after a second SEV
"""

# Spinlock 31 across the cores.
C1_SPIN = C1_HELLO + """
    ldr r3, =0xD000017C        @ SPINLOCK31
    ldr r1, [r3]               @ claim
    str r1, [r0, #WR]
    sev
1:  wfe
    ldr r1, [r0, #ST]
    lsls r1, r1, #31
    beq 1b
    ldr r1, [r0, #RD]
    str r1, [r3]               @ release
    movs r1, #0x77
    str r1, [r0, #WR]
    sev
2:  b 2b
"""
C0_SPIN = C0_LAUNCH + """
    ldr r2, =BUF + 0x200
    ldr r3, =0xD000017C
1:  ldr r6, [r0, #ST]
    lsls r6, r6, #31
    beq 1b
    ldr r6, [r0, #RD]
    str r6, [r2]               @ core 1's claim
    ldr r6, [r3]
    str r6, [r2, #4]           @ core 0's claim while core 1 holds it
    ldr r4, =0xD000005C        @ SPINLOCK_ST
    ldr r6, [r4]
    str r6, [r2, #8]
    str r6, [r0, #WR]          @ tell core 1 to release
    sev
2:  ldr r6, [r0, #ST]
    lsls r6, r6, #31
    beq 2b
    ldr r6, [r0, #RD]
    str r6, [r2, #12]
    ldr r6, [r4]
    str r6, [r2, #16]          @ SPINLOCK_ST after the release
    ldr r6, [r3]
    str r6, [r2, #20]          @ core 0's claim now
    ldr r6, [r4]
    str r6, [r2, #24]
    str r6, [r3]               @ release it
    ldr r6, [r4]
    str r6, [r2, #28]
"""

# Contention: core 1 (code in SCRATCH_X) loads or stores T in a tight loop,
# or sleeps; core 0 (code in SCRATCH_Y) times 8 x 8 loads from A, 8 times.
C1_HAMMER = {
    'sleep': C1_HELLO + "1:  wfe\n    b 1b\n",
    'load': C1_HELLO + "    ldr r2, =T\n1:\n" + "    ldr r1, [r2]\n" * 8 + "    b 1b\n",
    'store': C1_HELLO + "    ldr r2, =T\n1:\n" + "    str r1, [r2]\n" * 8 + "    b 1b\n",
}
C0_MEASURE = """
    ldr r1, =CVR
    ldr r3, =A
    ldr r2, =BUF + 0x200
    movs r4, #8
9:  ldr r6, =2000
1:  subs r6, #1
    bne 1b
    movs r5, #8
    ldr r7, [r1]
2:
""" + "    ldr r6, [r3]\n" * 8 + """
    subs r5, #1
    bne 2b
    ldr r6, [r1]
    subs r7, r7, r6
    str r7, [r2]
    adds r2, #4
    subs r4, #1
    bne 9b
    bx lr
"""
C0_CALL_MEASURE = C0_LAUNCH + """
    ldr r7, =SCRATCH_Y + 1
    blx r7
"""
# (name, A: core 0 loads, core 1 mode, T: core 1's address)
CONTENTION = [
    ('sram_alone', DATA, 'sleep', DATA),
    ('sram_same_word', DATA, 'load', DATA),
    ('sram_same_bank', DATA, 'load', DATA + 0x10),
    ('sram_other_bank', DATA, 'load', DATA + 0x4),
    ('sram_same_bank_core1_stores', DATA, 'store', DATA + 0x10),
    ('sram_other_bank_core1_stores', DATA, 'store', DATA + 0x4),
    ('rom_alone', 0x100, 'sleep', 0x100),
    ('rom_both', 0x100, 'load', 0x104),
    ('apb_alone', 0x40000000, 'sleep', 0x40000000),
    ('apb_both', 0x40000000, 'load', 0x40000000),
    ('sio_alone', 0xD0000000, 'sleep', 0xD0000000),
    ('sio_both', 0xD0000000, 'load', 0xD0000000),
]


def _launch_and_run(ctx, t, m, monitor, c0_body, c1_body, c1_addr, equ=''):
    from .. import flashguard
    from .peripherals import Mini
    r = t.rsp
    flashguard.reset_core1(monitor)
    c1 = assemble(c1_body, c1_addr, equ)
    r.write_mem(c1_addr, c1)
    words = [0, 0, 1, Mini.VEC, CORE1_STACK, c1_addr | 1]
    r.write_mem(Mini.BUF, bytes(0x400))
    r.write_mem(Mini.BUF + 0x100, b''.join(w.to_bytes(4, 'little') for w in words))
    c0 = assemble(c0_body, Mini.CODE, f".equ BUF, 0x{Mini.BUF:08X}\n.equ REPEATS, {REPEATS}\n" + equ)
    res = m.call(c0, timeout=3.0)
    buf = _words(r.read_mem(Mini.BUF, 0x400))
    flashguard.reset_core1(monitor)
    return res['end'], buf[0x80:]


def run_part1b(ctx, t, m, monitor):
    from .peripherals import Mini
    out = {}
    equ = f".equ COUNT, 0x{COUNT:08X}\n"
    for mode, fifo in (('sram', ''), ('fifo', 'str r2, [r0, #WR]')):
        end, tail = _launch_and_run(ctx, t, m, monitor, C0_LATCH, C1_LATCH.replace('{fifo}', fifo), CORE1_CODE, equ)
        out[f'wfe_latch_{mode}'] = {'end': end, 'passes_before_sev': tail[0], 'passes_after_1_sev': tail[1],
                                    'passes_after_2_sevs': tail[2]}
    end, tail = _launch_and_run(ctx, t, m, monitor, C0_SPIN, C1_SPIN, CORE1_CODE)
    out['spinlock'] = {'end': end, 'core1_claim': f"0x{tail[0]:08X}", 'core0_claim_while_held': f"0x{tail[1]:08X}",
                       'st_while_held': f"0x{tail[2]:08X}", 'core1_said': f"0x{tail[3]:08X}",
                       'st_after_release': f"0x{tail[4]:08X}", 'core0_claim_after': f"0x{tail[5]:08X}",
                       'st_core0_holds': f"0x{tail[6]:08X}", 'st_end': f"0x{tail[7]:08X}"}
    cont = {}
    for name, a, mode, tt in CONTENTION:
        meq = f".equ A, 0x{a:08X}\n.equ T, 0x{tt:08X}\n.equ SCRATCH_Y, 0x{SCRATCH_Y:08X}\n"
        t.rsp.write_mem(SCRATCH_Y, assemble(C0_MEASURE, SCRATCH_Y, meq + f".equ BUF, 0x{Mini.BUF:08X}\n"))
        end, tail = _launch_and_run(ctx, t, m, monitor, C0_CALL_MEASURE, C1_HAMMER[mode], SCRATCH_X, meq)
        vals = [v & 0xFFFFFF for v in tail[:8]]
        cont[name] = {'end': end, 'core0_address': f"0x{a:08X}", 'core1': mode, 'core1_address': f"0x{tt:08X}",
                      'cycles_64_loads': vals}
        ctx.log(f"I contention {name}: {end} {vals}")
    out['contention'] = cont
    return out


# ── part 1c (2026-12-03): forced SRAM clashes and BUS_PRIORITY ─────────────
# A load every 2 cycles on both cores can settle into alternate cycles and
# never clash (part 1b: no cost).  Here one side has a NOP between loads
# (3 cycles), so the phases keep moving and clashes recur.

BUS_PRIORITY = 0x40030000
LOAD8 = "    ldr r6, [r3]\n" * 8
C0_MEASURE_GAP = C0_MEASURE.replace(LOAD8, "    ldr r6, [r3]\n    nop\n" * 8)
C1_HAMMER['load_gap'] = C1_HELLO + "    ldr r2, =T\n1:\n" + "    ldr r1, [r2]\n    nop\n" * 8 + "    b 1b\n"
# (name, core 0 routine, A, core 1 mode, T)
CONTENTION_2 = [
    ('gap0_alone', 'gap', DATA, 'sleep', DATA),
    ('gap0_same_bank', 'gap', DATA, 'load', DATA + 0x10),
    ('gap0_other_bank', 'gap', DATA, 'load', DATA + 0x4),
    ('gap1_same_bank', 'plain', DATA, 'load_gap', DATA + 0x10),
    ('gap1_other_bank', 'plain', DATA, 'load_gap', DATA + 0x4),
    ('apb_both', 'plain', 0x40000000, 'load', 0x40000000),
]
PRIORITIES = [('equal', 0), ('core0_high', 0x1), ('core1_high', 0x10)]


def run_part1c(ctx, t, m, monitor):
    from .. import safety
    from .peripherals import Mini, _dr
    for _, v in PRIORITIES:
        safety.check_write(BUS_PRIORITY, 4, v, ctx.pins, why='campaign I: bus priority', allow_bus_priority=True)
    orig = _dr(t, BUS_PRIORITY)
    if orig is None:
        return {'contention_2': {'error': 'BUS_PRIORITY not readable'}}
    safety.check_write(BUS_PRIORITY, 4, orig, ctx.pins, why='campaign I: put back', allow_bus_priority=True)
    out = {'bus_priority_before': f"0x{orig:08X}"}
    try:
        for pname, pval in PRIORITIES:
            t.rsp.write32(BUS_PRIORITY, pval)
            for name, c0kind, a, mode, tt in CONTENTION_2:
                meq = f".equ A, 0x{a:08X}\n.equ T, 0x{tt:08X}\n.equ SCRATCH_Y, 0x{SCRATCH_Y:08X}\n"
                body = C0_MEASURE_GAP if c0kind == 'gap' else C0_MEASURE
                t.rsp.write_mem(SCRATCH_Y, assemble(body, SCRATCH_Y, meq + f".equ BUF, 0x{Mini.BUF:08X}\n"))
                end, tail = _launch_and_run(ctx, t, m, monitor, C0_CALL_MEASURE, C1_HAMMER[mode], SCRATCH_X, meq)
                vals = [v & 0xFFFFFF for v in tail[:8]]
                out[f'{pname}.{name}'] = {'end': end, 'core0': c0kind, 'core0_address': f"0x{a:08X}",
                                          'core1': mode, 'core1_address': f"0x{tt:08X}", 'cycles_64_loads': vals}
                ctx.log(f"I contention {pname} {name}: {end} {vals}")
    finally:
        t.rsp.write32(BUS_PRIORITY, orig)
        out['bus_priority_after'] = f"0x{(_dr(t, BUS_PRIORITY) or 0):08X}"
    return {'contention_2': out}
