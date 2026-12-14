#!/usr/bin/env python3
"""R1 + R2 self-check (docs/internal/r1-r2-plan.md).

Runs the real GUI headless (tests/gui/selfcheck.gd) against a real backend
over every example at every level, then:

  R1  reports every panel value that differs from the backend's state
      message for that step ("the GUI shows what the simulator holds");
  R2  matches every visible string, per level, against the curated term
      list tests/selfcheck/r2_terms.json and reports terms shown below the
      level that teaches them.

    python3 tools/selfcheck.py                  # everything
    python3 tools/selfcheck.py --quick          # 3 examples, short runs
    python3 tools/selfcheck.py --examples examples/01_hello.s --levels 1 3
    python3 tools/selfcheck.py --fuzz 40 --seed 7   # D4: then 40 random actions each

Writes reports/selfcheck-<commit>.json and prints a summary.  Exit status 1
when there is any R1 mismatch or R2 failure.
"""

import argparse
import datetime
import glob
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TERMS = os.path.join(ROOT, 'tests', 'selfcheck', 'r2_terms.json')


def all_examples():
    return sorted(glob.glob(os.path.join(ROOT, 'examples', '*.s'))) + \
        sorted(glob.glob(os.path.join(ROOT, 'examples', 'c', '*.c')))


def run_gui(plan, timeout=3600, log=None):
    """Run tests/gui/selfcheck.gd with *plan*; return its result dict."""
    godot = shutil.which('godot')
    if not godot:
        raise SystemExit('selfcheck: Godot is not installed (godot on PATH)')
    tmp = tempfile.mkdtemp(prefix='picosim-selfcheck-')
    try:
        env = dict(os.environ, HOME=os.path.join(tmp, 'home'),
                   PICOSIM_COPIES_DIR=os.path.join(tmp, 'copies'), PICOSIM_EDITOR='none',
                   PYTHONPATH=ROOT, PICOSIM_BUILD_DIR=os.path.join(tmp, 'build'),
                   PICOSIM_TOKEN=secrets.token_hex(32))
        os.makedirs(env['HOME'])
        plan_path, out_path = os.path.join(tmp, 'plan.json'), os.path.join(tmp, 'result.json')
        with open(plan_path, 'w') as f:
            json.dump(plan, f)
        srv = subprocess.Popen([sys.executable, '-m', 'picosim.server', '--port', '0'], cwd=ROOT, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            port = srv.stdout.readline().strip().rsplit(':', 1)[-1]
            # keep reading the server's output: a full pipe would stop the server
            threading.Thread(target=lambda: [None for _ in srv.stdout], daemon=True).start()
            g = subprocess.run([godot, '--headless', '--path', os.path.join(ROOT, 'gui'), '--script',
                                os.path.join(ROOT, 'tests', 'gui', 'selfcheck.gd'), '--',
                                '--port', port, '--plan', plan_path, '--out', out_path],
                               env=env, capture_output=True, text=True, timeout=timeout)
        finally:
            srv.kill()
            srv.wait()
        text = g.stdout + g.stderr
        if log:
            with open(log, 'w') as f:
                f.write(text)
        if not os.path.exists(out_path):
            raise SystemExit('selfcheck: the GUI run wrote no result\n' + text[-3000:])
        with open(out_path) as f:
            res = json.load(f)
        res['script_errors'] = [l for l in text.splitlines() if 'SCRIPT ERROR' in l][:50]
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── R1, independent: replay outside the server ───────────────────────────────

def replay(trace):
    """D2's independent oracle: load each program afresh in this process
    (picosim.loader + the C++ core, no server, no GUI), step core 0 to each
    instruction count the GUI showed, and compare the registers the GUI's
    Registers panel showed then.  Single-core programs only (the trace leaves
    two-core states out).  Returns (compared, [mismatch])."""
    sys.path.insert(0, ROOT)
    from picosim.loader import load_program
    compared, bad = 0, []
    for path, rows in trace.items():
        want = {}
        for r in rows:
            want.setdefault(int(r['steps']), r['regs'])   # same count, same state
        if not want:
            continue
        prog = load_program(path, verbose=False)
        c = prog.cpu.cores[0]
        for n in sorted(want):
            while c.steps < n and not c.halted:
                c.step()
                c.check_halt()
            if c.steps != n:
                bad.append({'program': os.path.basename(path), 'steps': n,
                            'what': f'replay stopped at {c.steps} instructions'})
                break
            got = [v & 0xFFFFFFFF for v in c.regs]
            compared += 1
            if got != want[n]:
                diff = [f'R{i} GUI {want[n][i]:#x} replay {got[i]:#x}' for i in range(16) if got[i] != want[n][i]]
                bad.append({'program': os.path.basename(path), 'steps': n, 'what': '; '.join(diff[:4])})
    return compared, bad


# ── R2 ───────────────────────────────────────────────────────────────────────

def load_terms(path=TERMS):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    terms = []
    for t in data['terms']:
        pat = t.get('regex') or (r'\b' + re.escape(t['term']) + r'\b')
        flags = 0 if t.get('case', True) else re.I
        terms.append({**t, 're': re.compile(pat, flags)})
    return terms, data.get('allow', [])


def example_info(examples):
    """{file name: (its @ Level, its source lines)} for the programs run."""
    info = {}
    for p in examples:
        with open(p, encoding='utf-8', errors='replace') as f:
            src = f.read()
        m = re.search(r'^\s*(?:@|//)\s*Level:\s*(\d)', src, re.M)
        lines = sorted({l.strip() for l in src.splitlines() if len(l.strip()) >= 4}, key=len, reverse=True)
        info[os.path.basename(p)] = (int(m.group(1)) if m else 1, lines)
    return info


def picosim_words(text, source_lines):
    """*text* without the program's own lines: R2 checks picosim's words, not
    the program author's (a comment quoted in Explain is the author's)."""
    for l in source_lines:
        if l in text:
            text = text.replace(l, ' ')
    return text


SENTENCE = re.compile(r'(?<=[.!?:;])\s+|\n')
LEVEL_REF = re.compile(r'\bLevels? (\d)')


def r2_check(texts, terms, allow, info):
    """Terms shown below the level that teaches them.  An example is checked
    only at its own @ Level and above: below it, picosim offers to raise the
    level before opening it."""
    fails, pointers, seen = [], [], set()
    for key, strings in texts.items():
        lvl, name = key.split('|', 1)
        lvl = int(lvl)
        ex_level, src = info.get(name, (1, []))
        if lvl < ex_level:
            continue
        for s in strings:
            words = picosim_words(s, src)
            for sentence in SENTENCE.split(words):
                for t in terms:
                    if t['level'] <= lvl or not t['re'].search(sentence):
                        continue
                    if any(a['term'] == t['term'] and a['text'] in sentence for a in allow):
                        continue
                    k = (lvl, name, t['term'], sentence[:200])
                    if k in seen:
                        continue
                    seen.add(k)
                    rec = {'level': lvl, 'term': t['term'], 'taught': t['level'], 'example': name,
                           'widget': strings[s], 'text': sentence.strip()[:300]}
                    # "At Level 3, click the ALU": a pointer forward to the
                    # level that teaches the term, not the term used unexplained
                    if any(int(n) >= t['level'] for n in LEVEL_REF.findall(sentence)):
                        pointers.append(rec)
                    else:
                        fails.append(rec)
    return fails, pointers


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--examples', nargs='*')
    ap.add_argument('--levels', nargs='*', type=int, default=[1, 2, 3, 4])
    ap.add_argument('--steps', type=int, default=80)
    ap.add_argument('--cycles', type=int, default=30)
    ap.add_argument('--back', type=int, default=5)
    ap.add_argument('--quick', action='store_true', help='3 examples, 15 steps, 10 cycles, 3 back')
    ap.add_argument('--fuzz', type=int, default=0, metavar='N',
                    help='then N random actions per example and level (D4), checked after each')
    ap.add_argument('--seed', type=int, default=1, help='the random actions\' seed (the same seed repeats them)')
    ap.add_argument('--script', nargs='*', help='these actions instead of random ones (e.g. level:3 step_insn)')
    ap.add_argument('--out', help='report path (default reports/selfcheck-<commit>.json)')
    ap.add_argument('--log', help='save the Godot output here')
    a = ap.parse_args()
    ex = [os.path.abspath(e) for e in a.examples] if a.examples else all_examples()
    if a.quick:
        ex = [os.path.join(ROOT, 'examples', n) for n in ('01_hello.s', '05_blink_led.s')] + \
             [os.path.join(ROOT, 'examples', 'c', '03_count_loop.c')]
        a.steps, a.cycles, a.back = 15, 10, 3
    plan = {'examples': ex, 'levels': a.levels, 'steps': a.steps, 'cycles': a.cycles, 'back': a.back}
    if a.fuzz or a.script:
        plan['fuzz'] = {'actions': a.fuzz, 'seed': a.seed}
        if a.script:
            plan['fuzz']['script'] = a.script
    res = run_gui(plan, log=a.log)
    terms, allow = load_terms()
    r2, pointers = r2_check(res['texts'], terms, allow, example_info(ex))
    sys.stdout.flush()
    saved = os.dup(1)                      # the programs' own output goes to the terminal: drop it
    with open(os.devnull, 'w') as null:
        os.dup2(null.fileno(), 1)
        try:
            replayed, rbad = replay(res.get('trace', {}))
        finally:
            sys.stdout.flush()
            os.dup2(saved, 1)
            os.close(saved)
    commit = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=ROOT,
                                capture_output=True, text=True).stdout.strip())
    godot_v = subprocess.run(['godot', '--version'], capture_output=True, text=True).stdout.strip()
    report = {
        'made': datetime.datetime.now().isoformat(timespec='seconds'),
        'commit': commit + ('+dirty' if dirty else ''), 'godot': godot_v, 'plan': plan,
        'r1': {'actions': res['actions'], 'checks': res['checks'], 'panels': res['panels'],
               'mismatches': res['mismatches']},
        'replay': {'compared': replayed, 'mismatches': rbad},
        'r2': {'strings': sum(len(v) for v in res['texts'].values()), 'terms': len(terms),
               'failures': r2, 'forward_pointers': pointers},
        'script_errors': res['script_errors'],
        'fuzz': res.get('fuzz', {}),
    }
    out = a.out or os.path.join(ROOT, 'reports', f'selfcheck-{commit}.json')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w') as f:
        json.dump(report, f, indent=1)
    print(f"R1: {len(ex)} programs x {len(a.levels)} levels, {res['actions']} actions, "
          f"{res['checks']} checks over {len(res['panels'])} panels: {len(res['mismatches'])} mismatches")
    print(f"R1 replay outside the server: {replayed} instruction ends compared, {len(rbad)} mismatches")
    for m in rbad[:10]:
        print(f"  replay {m['program']} at {m['steps']} instructions: {m['what']}")
    print(f"R2: {sum(len(v) for v in res['texts'].values())} strings x {len(terms)} terms: "
          f"{len(r2)} shown before taught ({len(pointers)} more name the level that teaches them: allowed)")
    if a.fuzz or a.script:
        fz = res.get('fuzz', {})
        print(f"D4 random actions (seed {a.seed}): " +
              ', '.join(f"{k} {v}" for k, v in sorted(fz.get('actions', {}).items())) +
              f"; {fz.get('ran_on', 0)} Steps ran on waiting for a key or a pin (then paused); "
              f"{fz.get('no_state', 0)} got no state in 10 s")
    if res['script_errors']:
        print(f"GDScript errors: {len(res['script_errors'])} (see report)")
    for m in res['mismatches'][:15]:
        print(f"  R1 {m['at']}: {m['panel']} {m['what']} shows {m['shown']}, backend {m['want']}")
    for r in r2[:15]:
        print(f"  R2 L{r['level']} {r['example']} [{r['widget']}]: '{r['term']}' (taught at L{r['taught']}) in: {r['text'][:100]!r}")
    print(f"report: {os.path.relpath(out, ROOT)}")
    sys.exit(1 if res['mismatches'] or rbad or r2 or res['script_errors'] else 0)


if __name__ == '__main__':
    main()
