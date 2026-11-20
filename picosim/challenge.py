"""Auto-checked challenges declared in a program's header comment.

    @ Challenge: Make the program print 9, and keep R3 = 1.
    @ Expect: output "9\\n"
    @ Expect: R3 = 1
    @ Expect: mem32[total] = 150
    @ Expect: flags NZCV = 0110
    @ Hint: Which value does CMP see last, without printing it?

When the program halts, every Expect line is checked:

  output "…"            everything the program printed (a Python-style
                        string, so \\n is a new line)
  Rn = value            the register's final value (also SP, LR); a value is
                        decimal, 0x hex, a negative number or a character
                        like 'H'
  mem32[label] = value  the word stored in SRAM at that label (or
                        mem32[label + 4], or an address such as
                        mem32[0x20000010]); the address must be a multiple
                        of 4
  mem16[label] = value  the same for a halfword (address a multiple of 2,
                        value -32768 to 65535)
  mem8[label] = value   the same for a byte (any address, value -128 to 255)
  flags NZCV = 0110     the flags when the program finishes, one 0 or 1 per
                        letter; name only the flags that matter, in any
                        order: flags Z = 1, flags CZ = 10

Memory is read without running anything (SRAM only), so checking never
changes the machine.  The flags are the ones left when the program
finishes.  A main that ends with `movs r0, #0` finishes with N = 0 and
Z = 1 whatever came before; C and V are kept, so `flags CV = …` still
checks an earlier ADDS, SUBS or CMP.
Hint lines are shown after a try that did not pass.

Stretch goals: optimization tiers, one per line, each reported on its own.

    @ Stretch: instructions <= 51
    @ Stretch: size <= 28
    @ Stretch: datapath cycles <= 400
    @ Stretch: Pico cycles <= 110

They are scored only once every Expect line passed and the program halted
normally (no fault); before that they are listed, not scored.  Every count
is of the student's own code only, never picosim's built-in OS (its
putchar / getchar are `svc #n; bx lr`, memmap.in_os): `bl putchar` is one
of the student's instructions, the svc and bx lr it runs are not.  The same
definition holds at every level.

  instructions      own instructions executed (the core's profile, OS
                    addresses left out)
  size              bytes of the program's code in flash: its linked .text
                    section, which holds the instructions, their literal
                    pools and any constants placed with the code (.rodata);
                    not the OS, not .data / .bss in SRAM.  Paired with
                    instructions it makes unrolling a loop lose: fewer
                    instructions run, but more bytes
  datapath cycles   the teaching multi-cycle datapath's clock cycles (what
                    Level 3's Step cycle counts, core.cycles), own code
  Pico cycles       the RP2040 model's cycles (core.m0_cycles, timing.py):
                    Cortex-M0+ timing from the RP2040 datasheet's Table 81
                    with the measured APB access times, for code in SRAM or
                    a flash-cache hit; own code only, so OS calls and any
                    untimed instruction (SVC, BKPT) add nothing.  A program
                    flashed to a Pico is not comparable as a whole (putchar
                    goes over USB, flash fetches can miss the cache)

A bare `cycles` is refused: it must say which machine.  A run that read
input (called getchar, or read a GPIO input register) is not scored: its
count changes from run to run.
"""

import ast
import re

_LINE = re.compile(r'^\s*@\s*(Challenge|Expect|Hint|Stretch)\s*:\s*(.*?)\s*$', re.I)
_STRETCH = re.compile(r'^(instructions|size|datapath\s+cycles|pico\s+cycles)\s*(?:<=|≤)\s*(\d+)\s*(bytes)?$', re.I)
_REG = re.compile(r'^(r1[0-2]|r[0-9]|sp|lr)\s*=\s*(.+)$', re.I)
_MEM = re.compile(r'^mem(8|16|32)\s*\[\s*([A-Za-z_.$][\w.$]*|0x[0-9a-f]+|\d+)\s*'
                  r'(?:\+\s*(0x[0-9a-f]+|\d+)\s*)?\]\s*=\s*(.+)$', re.I)
_FLAGS = re.compile(r'^flags\s+([a-z]+)\s*=\s*(\S+)$', re.I)
_NAMES = {'sp': 13, 'lr': 14}
_WIDTH = {'mem8': (1, 'byte', -128, 255), 'mem16': (2, 'halfword', -32768, 65535),
          'mem32': (4, 'word', -(1 << 31), (1 << 32) - 1)}
SRAM = (0x20000000, 0x20042000)       # memmap.SRAM_BASE, SRAM_END


class ChallengeError(ValueError):
    pass


def _signed_value(text):
    """The number as written (a negative stays negative)."""
    text = text.strip()
    if len(text) == 3 and text[0] == text[2] == "'":
        return ord(text[1])
    try:
        return int(text, 0)
    except ValueError:
        raise ChallengeError(f"not a number: {text}") from None


def _value(text):
    return _signed_value(text) & 0xFFFFFFFF


def _check(text):
    """One Expect line as a check: (kind, target, wanted)."""
    if text.lower().startswith('output'):
        rest = text[6:].strip()
        try:
            want = ast.literal_eval(rest)
        except (ValueError, SyntaxError):
            want = None
        if not isinstance(want, str):
            raise ChallengeError(f'write the output in quotes, like output "7\\n": {text}')
        return ('output', None, want)
    m = _REG.match(text)
    if m:
        name = m.group(1).lower()
        n = _NAMES.get(name, None)
        if n is None:
            n = int(name[1:])
        return ('reg', n, _value(m.group(2)))
    if text.lower().startswith('mem'):
        m = _MEM.match(text)
        if not m:
            raise ChallengeError(f'write a memory check like mem32[total] = 150 '
                                 f'(or mem16[...], mem8[...]): {text}')
        kind = 'mem' + m.group(1)
        where = m.group(2)
        if where[0].isdigit():
            where = int(where, 0)
        size, unit, lo, hi = _WIDTH[kind]
        want = _signed_value(m.group(4))
        if not lo <= want <= hi:
            raise ChallengeError(f'a {unit} holds {lo} to {hi}, so {kind} cannot be {m.group(4).strip()}: {text}')
        return (kind, (where, int(m.group(3) or '0', 0)), want & ((1 << 8 * size) - 1))
    if text.lower().startswith('flags'):
        m = _FLAGS.match(text)
        names, bits = (m.group(1).upper(), m.group(2)) if m else ('', '')
        if not m or not names or any(f not in 'NZCV' for f in names) or len(set(names)) != len(names):
            raise ChallengeError(f'write a flags check like flags NZCV = 0110 or flags Z = 1 '
                                 f'(each of N, Z, C, V at most once): {text}')
        if len(bits) != len(names) or any(b not in '01' for b in bits):
            raise ChallengeError(f'give one 0 or 1 for each flag named ({len(names)} for {names}): {text}')
        return ('flags', names, bits)
    raise ChallengeError(f'an Expect line checks output "…", a register (R2 = 7), '
                         f'memory (mem32[total] = 150, mem16[...], mem8[...]) '
                         f'or the flags (flags NZCV = 0110): {text}')


_GOAL_FORMS = ('instructions <= 51, size <= 40 (bytes), datapath cycles <= 400 '
               'or Pico cycles <= 110')


def _goal(text):
    """One Stretch line as a goal: (kind, limit), kind one of instructions,
    size, datapath cycles, pico cycles."""
    m = _STRETCH.match(text)
    if m:
        kind = ' '.join(m.group(1).lower().split())
        if m.group(3) and kind != 'size':
            raise ChallengeError(f'only size is counted in bytes: {text}')
        return (kind, int(m.group(2)))
    if re.match(r'^cycles\b', text, re.I):
        raise ChallengeError(f'say which cycles: datapath cycles (the teaching datapath that '
                             f'Level 3 steps through) or Pico cycles (the RP2040\'s Cortex-M0+ '
                             f'timing), like datapath cycles <= 400: {text}')
    raise ChallengeError(f'a Stretch line is one goal with <=, like {_GOAL_FORMS}: {text}')


def parse(source):
    """The challenge in a program's source text, or None.  Only the comment
    lines before the first instruction are read."""
    task = []
    checks = []
    hints = []
    goals = []
    for line in source.splitlines():
        s = line.strip()
        if s and not s.startswith('@'):
            break
        m = _LINE.match(line)
        if not m:
            continue
        kind = m.group(1).lower()
        if kind == 'challenge':
            task.append(m.group(2))
        elif kind == 'hint':
            hints.append(m.group(2))
        elif kind == 'stretch':
            goals.append((m.group(2), _goal(m.group(2))))
        else:
            checks.append((m.group(2), _check(m.group(2))))
    if goals and not checks:
        raise ChallengeError('Stretch goals are scored once every Expect line passes, '
                             'so the challenge needs at least one Expect line')
    if not checks:
        return None
    return {'task': ' '.join(task), 'checks': checks, 'hint': ' '.join(hints), 'stretch': goals}


def label_checks(challenge):
    """(mem8 / mem16 / mem32, label) for each memory check that names a label."""
    return [(k[0], k[1][0]) for _, k in challenge['checks'] if k[0] in _WIDTH and isinstance(k[1][0], str)]


def labels(challenge):
    """The labels the challenge's memory checks name."""
    return [name for _, name in label_checks(challenge)]


def _show(s):
    return repr(s).replace("'", '"') if '"' not in s else repr(s)


def _reg_name(n):
    return {13: 'SP', 14: 'LR'}.get(n, f'R{n}')


def _number(v):
    signed = v - (1 << 32) if v & 0x80000000 else v
    return f'{signed}' + (f' (0x{v:X})' if v > 9 else '')


def _mem_check(kind, target, symbols, peek):
    """(ok-to-compare, value or the reason it cannot be read) for a
    mem8 / mem16 / mem32[...] check.  `symbols` maps label names to
    addresses; `peek(addr, size)` reads 1, 2 or 4 bytes of SRAM without
    side effects."""
    size, unit, _, _ = _WIDTH[kind]
    where, plus = target
    if isinstance(where, str):
        base = (symbols or {}).get(where)
        if base is None:
            near = [n for n in (symbols or {}) if n.lower() == where.lower()]
            return False, (f'your program has no label called {where}' +
                           (f' (there is {near[0]}: capitals matter)' if near else
                            ': check its spelling, and that its line ends with a colon'))
        name = where + (f' + {plus}' if plus else '')
    else:
        base, name = where, None
    addr = (base + plus) & 0xFFFFFFFF
    at = f'{name} (0x{addr:08X})' if name else f'0x{addr:08X}'
    if addr % size:
        return False, f'{at} is not a multiple of {size}, so it is not the start of a {unit}'
    if not SRAM[0] <= addr <= SRAM[1] - size:
        return False, f'{at} is not in SRAM, where a program stores its data (put the label after .data)'
    if peek is None:
        return False, 'memory could not be read'
    return True, (at, peek(addr, size) & ((1 << 8 * size) - 1))


def _sized(v, size):
    """A byte or halfword as a number, with its signed meaning when the top
    bit is set; a word as _number does it."""
    if size == 4:
        return _number(v)
    bits = 8 * size
    if v >> (bits - 1):
        return f'{v} (0x{v:0{size * 2}X}, which is {v - (1 << bits)} as a signed {_WIDTH["mem%d" % bits][1]})'
    return f'{v}' + (f' (0x{v:X})' if v > 9 else '')


def run(challenge, regs, output, symbols=None, peek=None, flags=None):
    """[{'text', 'ok', 'got'}] for each check, given the final registers,
    everything printed (\\r\\n counts as \\n), for memory checks the
    program's labels {name: address} and `peek(addr, size)`, which reads
    1, 2 or 4 bytes of SRAM at addr (little-endian) without changing
    anything, and for flags checks the final flags {'N': 0 or 1, ...}."""
    out = output.replace('\r\n', '\n').replace('\r', '\n')
    results = []
    for text, (kind, target, want) in challenge['checks']:
        if kind == 'output':
            ok = out == want
            got = f'it printed {_show(out)}' if out else 'it printed nothing'
        elif kind in _WIDTH:
            readable, v = _mem_check(kind, target, symbols, peek)
            if readable:
                at, v = v
                ok = v == want
                got = f'{at} holds {_sized(v, _WIDTH[kind][0])}'
            else:
                ok, got = False, v
        elif kind == 'flags':
            if flags is None:
                ok, got = False, 'the flags could not be read'
            else:
                have = ''.join(str(int(bool(flags[f]))) for f in target)
                ok = have == want
                got = f'the flags are {target} = {have}'
        else:
            v = regs[target] & 0xFFFFFFFF
            ok = v == want
            got = f'{_reg_name(target)} = {_number(v)}'
        results.append({'text': text, 'ok': ok, 'got': got})
    return results


# ── Stretch goals ────────────────────────────────────────────────────────────

SVC_GETCHAR = 0xDF03          # svc #3: getchar (os.s)

_GOAL_WORDS = {               # (goal, measured, the head's phrase)
    'instructions': ('{n} or fewer instructions', '{v} of your own instructions ran',
                     '{v} of your own instructions'),
    'size': ('{n} bytes of code or fewer', 'your code is {v} bytes', '{v} bytes of code'),
    'datapath cycles': ('{n} datapath cycles or fewer', 'your code took {v} datapath cycles',
                        '{v} datapath cycles'),
    'pico cycles': ('{n} Pico cycles or fewer', 'your code took {v} Pico cycles', '{v} Pico cycles'),
}

_NOTES = {
    'own': ('Only your own code counts: bl putchar is one of your instructions; the OS code '
            'it runs (svc, bx lr) is not, at every level.'),
    'size': ("Size is the bytes of your program's code in flash: its .text section, with the "
             "instructions, their literal pools and any constants stored with the code (not "
             "picosim's OS, not .data variables). Writing a loop out step by step (unrolling) "
             "runs fewer instructions but takes more bytes."),
    'datapath cycles': ("Datapath cycles are the teaching multi-cycle datapath's clock cycles, "
                        "as Level 3's Step cycle counts them, not the real chip's."),
    'pico cycles': ("Pico cycles: Cortex-M0+ timing from the RP2040 datasheet (Table 81, "
                    "matched on a real chip for code in SRAM) with measured peripheral access "
                    "times; code in SRAM or a flash-cache hit; OS calls not counted. A program "
                    "flashed to a Pico takes longer as a whole (putchar goes over USB, flash "
                    "can miss its cache): only the Testing window compares cycles on a board."),
}

NO_INPUT = ("Stretch goals don't apply: this program read input, so its count changes "
            "from run to run.")


def code_bytes(sections):
    """The size a Stretch goal counts: the bytes of the program's linked
    .text section (instructions, literal pools, .rodata), from
    loader.Program.sections; 0 without one."""
    t = (sections or {}).get('text')
    return t[1] - t[0] if t else 0


def measure(profile, size, input_reads=0):
    """The counts Stretch goals compare, from CPUCore.profile() of a
    finished run: {'instructions', 'datapath cycles', 'pico cycles',
    'pico untimed', 'size', 'input'}.  Only the program's own code counts
    (every address outside the OS).  'input' says what input the run read
    (getchar calls, GPIO input reads: `input_reads` from gpio.GPIO), or is
    None."""
    from . import timing
    from .memmap import in_os
    own = [e for e in profile if not in_os(e['addr'])]
    s = timing.summarize(own)
    m = s['machines']
    getchars = sum(e['execs'] for e in profile if e['hw1'] == SVC_GETCHAR)
    why = []
    if getchars:
        why.append(f'it called getchar {getchars} time' + ('s' if getchars != 1 else ''))
    if input_reads:
        why.append('it read a GPIO input')
    return {'instructions': s['insns'], 'datapath cycles': m['multicycle']['cycles'],
            'pico cycles': m['m0plus']['cycles'], 'pico untimed': m['m0plus']['untimed'],
            'size': size, 'input': ' and '.join(why) or None}


def stretch(challenge, results, counts=None):
    """The Stretch goals' report, or None when the challenge has none.

    `results` are run()'s results (None until the program has halted
    normally) and `counts` measure()'s (without them the goals stay unscored).
    Returns {'state', 'head', 'goals': [{'text', 'goal', 'ok', 'got',
    'line'}], 'notes'}: state 'waiting' (not finished yet), 'expect' (an
    Expect line has not passed), 'input' (the run read input: not scored)
    or 'scored' (ok True / False per goal; otherwise ok is None)."""
    goals = (challenge or {}).get('stretch') or []
    if not goals:
        return None
    kinds = [k for _, (k, _) in goals]
    out = []
    for text, (kind, limit) in goals:
        out.append({'text': text, 'goal': _GOAL_WORDS[kind][0].format(n=limit),
                    'ok': None, 'got': '', 'line': ''})
    notes = []
    if set(kinds) - {'size'}:
        notes.append(_NOTES['own'])
    notes += [_NOTES[k] for k in dict.fromkeys(kinds) if k in _NOTES]
    if results is None or counts is None or not all(r['ok'] for r in results):
        state = 'expect' if results is not None and not all(r['ok'] for r in results) else 'waiting'
        head = ('Stretch goals, scored once every Expect line passes: ' +
                '; '.join(g['goal'] for g in out) + '.')
        for g in out:
            g['line'] = f"· Stretch: {g['goal']} (not scored yet)"
        return {'state': state, 'head': head, 'goals': out, 'notes': notes}
    if counts.get('input'):
        for g in out:
            g['line'] = f"· Stretch: {g['goal']} (not scored: {counts['input']})"
        return {'state': 'input', 'head': NO_INPUT, 'goals': out, 'notes': []}
    for g, (text, (kind, limit)) in zip(out, goals):
        v = counts[kind]
        g['ok'] = v <= limit
        g['got'] = _GOAL_WORDS[kind][1].format(v=v)
        if kind == 'pico cycles' and counts.get('pico untimed'):
            g['got'] += f" ({counts['pico untimed']} SVC or BKPT with no time not counted)"
        over = '' if g['ok'] else f' ({v - limit} over)'
        g['line'] = f"{'✓' if g['ok'] else '✗'} Stretch: {g['goal']}: {g['got']}{over}."
    measures = [_GOAL_WORDS[k][2].format(v=counts[k]) for k in dict.fromkeys(kinds)]
    head = 'Done ✓ — ' + ', '.join(measures) + '.'
    return {'state': 'scored', 'head': head, 'goals': out, 'notes': notes}
