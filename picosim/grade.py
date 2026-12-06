"""Grade programs against a challenge without the prompt (picosim --check).

    picosim --check student1.s student2.s
    picosim --check --key key.s student*.s --json results.json

Each program is built and run to the end, quietly, and every Expect line
of its challenge is checked, as the GUI does when a program halts.  With
--key the challenge (its Expect lines and any hidden @ Case tests) comes
from the teacher's file and the programs' own @ lines are ignored, so
editing an Expect line in your own file changes nothing.

A run that stops with a fault, or that does not finish within the
instruction limit, fails: its registers are not a finished answer.  The
exit status is 0 when every program passes, 1 when any fails, 2 when the
key itself cannot be read.
"""

import json
import os
import sys

from . import challenge
from .cpu import SimulatorError

STEP_LIMIT = 20_000_000        # instructions per run (about a second of host time)
_CHUNK = 1_000_000


def read_challenge(path, strict=False):
    """The challenge in a .s file, or None.  ChallengeError and OSError pass
    through.  strict (a teacher's key): @ lines after the first instruction,
    which would be ignored, are an error instead of a silent gap."""
    with open(path, encoding='utf-8', errors='replace') as f:
        src = f.read()
    if strict:
        late = challenge.lines_after_header(src)
        if late:
            n, s = late[0]
            raise challenge.ChallengeError(f'line {n} ({s}) comes after the first instruction, where '
                                           f'it would be ignored: keep every @ line in the comment '
                                           f'at the top')
    return challenge.parse(src)


def finished_results(ch_checks, prog):
    """challenge.run() for the checks against a halted program's machine."""
    cpu = prog.cpu
    peek = lambda a, n: {1: cpu.mem_read8, 2: cpu.mem_read16, 4: cpu.mem_read32}[n](a)
    return challenge.run({'checks': ch_checks}, cpu.regs, ''.join(cpu.printed), prog.names,
                         peek, {f: getattr(cpu, f) for f in 'NZCV'})


def _apply_sets(prog, sets):
    """Write a case's Set lines into the machine.  Returns an error text or None."""
    cpu = prog.cpu
    for text, (kind, target, value) in sets:
        if kind == 'reg':
            cpu._core.set_reg(target, value)
            continue
        addr, why = challenge.sram_address(kind, target, prog.names)
        if addr is None:
            return f'cannot set {text}: {why}'
        {'mem8': cpu.mem_write8, 'mem16': cpu.mem_write16, 'mem32': cpu.mem_write32}[kind](addr, value)
    return None


def run_case(prog, checks, sets=(), input_bytes=b'', step_limit=STEP_LIMIT):
    """Run a fresh program to the end and check it.  Returns
    {'passed', 'stopped', 'detail', 'results', 'steps'}: stopped is
    'finished', 'fault', 'limit' or 'setup'."""
    cpu = prog.cpu
    cpu.echo = False
    cpu.input = bytearray(input_bytes)
    out = {'passed': False, 'stopped': 'finished', 'detail': '', 'results': [], 'steps': 0}
    try:
        prog.run_to_main()
        why = _apply_sets(prog, sets)
        if why:
            out.update(stopped='setup', detail=why)
            return out
        n = 0
        while not cpu.halted and n < step_limit:
            mark = cpu.progress_mark()
            n += cpu.run_cores(min(_CHUNK, step_limit - n))
            if not cpu.halted and cpu.progress_mark() == mark:
                out.update(stopped='limit', detail=cpu.STUCK)
                out['steps'] = cpu.steps
                return out
    except (SimulatorError, RuntimeError) as e:
        out.update(stopped='fault', detail=str(e).splitlines()[0] if str(e) else type(e).__name__)
    except SystemExit as e:
        cpu.halted = True                       # the program called exit: it finished
        if e.code:
            out['detail'] = f'it exited with code {e.code}'
    out['steps'] = cpu.steps
    if out['stopped'] == 'fault':
        return out
    if not cpu.halted:
        out.update(stopped='limit', detail=f'it did not finish within {step_limit:,} instructions '
                                           f'(an endless loop?)')
        return out
    out['results'] = finished_results(checks, prog)
    out['passed'] = all(r['ok'] for r in out['results'])
    return out


def grade_file(path, key=None, step_limit=STEP_LIMIT):
    """Grade one program.  `key` is a parsed challenge (from --key) or None
    to use the program's own.  Returns a JSON-ready dict.  Nothing one
    student's file does can stop the rest of the class being graded."""
    try:
        return _grade_file(path, key, step_limit)
    except Exception as e:                      # a picosim bug, not the student's: say so, carry on
        return {'file': path, 'passed': False, 'cases': [], 'stretch': None,
                'error': f'picosim could not grade it ({type(e).__name__}: {e}); please report this'}


def _grade_file(path, key, step_limit):
    from .loader import load_program, LoadError
    res = {'file': path, 'passed': False, 'error': None, 'cases': [], 'stretch': None}
    ch = key
    if ch is None:
        try:
            ch = read_challenge(path)
        except (OSError, challenge.ChallengeError) as e:
            res['error'] = f'cannot read its challenge: {e}'
            return res
        if ch is None:
            res['error'] = 'it has no challenge (@ Challenge and @ Expect lines)'
            return res
    try:
        prog = load_program(path, verbose=False)
    except LoadError as e:
        lines = [l.strip().replace(path, os.path.basename(path)) for l in str(e).splitlines()]
        detail = [l for l in lines if l and not l.endswith(('error:', 'messages:'))] or lines[:1]
        res['error'] = 'it does not build: ' + ' / '.join(detail[:3])
        return res
    except OSError as e:
        res['error'] = f'cannot read it: {e}'
        return res
    runs = [('example', ch['checks'], (), ch.get('input', b''))] + \
           [(c['name'], c['checks'], c['sets'], c['input']) for c in ch.get('cases', [])]
    base_prog = None
    for i, (name, checks, sets, inp) in enumerate(runs):
        p = prog if i == 0 else prog.clone()
        r = run_case(p, checks, sets, inp, step_limit)
        if i == 0:
            base_prog = p
        res['cases'].append({'name': name, **r})
    res['passed'] = all(c['passed'] for c in res['cases'])
    if ch.get('stretch') and res['passed']:
        cpu = base_prog.cpu
        counts = challenge.measure(cpu._core.profile(), challenge.code_bytes(base_prog.sections),
                                   cpu.gpio.input_reads if cpu.gpio is not None else 0)
        st = challenge.stretch(ch, res['cases'][0]['results'], counts)
        res['stretch'] = {'head': st['head'], 'goals': [g['line'] for g in st['goals']]}
    return res


def _describe(res):
    """Text lines for one graded file."""
    name = res['file']
    if res['error']:
        return [f"FAIL  {name}: {res['error']}"]
    lines = [f"{'PASS' if res['passed'] else 'FAIL'}  {name}"]
    for c in res['cases']:
        label = '' if c['name'] == 'example' else f" [{c['name']}]"
        if c['stopped'] == 'fault':
            lines.append(f"      FAIL{label}  stopped with an error: {c['detail']}")
        elif c['stopped'] in ('limit', 'setup'):
            lines.append(f"      FAIL{label}  {c['detail']}")
        elif c['detail'] and not c['passed']:
            lines.append(f"      note{label}  {c['detail']}")
        for r in c['results']:
            if not r['ok']:
                lines.append(f"      FAIL{label}  {r['text']}: {r['got']}")
    if res.get('stretch'):
        lines.append(f"      {res['stretch']['head']}")
        lines.extend(f"        {g}" for g in res['stretch']['goals'])
    return lines


def main(files, key_path=None, json_path=None, quiet=False, step_limit=STEP_LIMIT):
    """picosim --check.  Returns the exit status."""
    key = None
    if key_path:
        try:
            key = read_challenge(key_path, strict=True)
        except (OSError, challenge.ChallengeError) as e:
            print(f"Error: cannot read the key '{key_path}': {e}", file=sys.stderr)
            return 2
        if key is None:
            print(f"Error: the key '{key_path}' has no challenge (@ Challenge and @ Expect lines)",
                  file=sys.stderr)
            return 2
    results = [grade_file(f, key, step_limit) for f in files]
    say = (lambda s: print(s, file=sys.stderr)) if json_path == '-' else print   # stdout stays JSON
    if not quiet:
        for r in results:
            say('\n'.join(_describe(r)))
        n = sum(r['passed'] for r in results)
        hidden = len(key.get('cases', [])) if key else 0
        say(f"{n} of {len(results)} passed" +
              (f" (each also ran {hidden} hidden test{'s' if hidden != 1 else ''} from the key)"
               if hidden else ''))
    if json_path:
        doc = {'format': 'picosim-check', 'version': 1, 'key': key_path,
               'passed': sum(r['passed'] for r in results), 'total': len(results), 'results': results}
        text = json.dumps(doc, indent=1, default=str)
        if json_path == '-':
            print(text)
        else:
            try:
                with open(json_path, 'w', encoding='utf-8') as f:
                    f.write(text + '\n')
            except OSError as e:
                print(f"Error: cannot write '{json_path}': {e}", file=sys.stderr)
                return 2
    return 0 if all(r['passed'] for r in results) else 1
