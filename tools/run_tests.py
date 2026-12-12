#!/usr/bin/env python3
"""Run picosim's test suite with one process per test module, several at a
time (review panel E4).  Same tests as `python3 -m unittest discover tests`,
in a fraction of the time on a machine with several cores.

    python3 tools/run_tests.py            # all modules, one job per CPU
    python3 tools/run_tests.py -j 4       # at most 4 at once
    python3 tools/run_tests.py gui sio    # only modules whose name has 'gui' or 'sio'

Prints one line per module as it finishes, then the output of every module
that failed, and a total.  Exit status 0 only if every module passed.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, 'tests')

# The modules that take longest go first, so a long one does not start last
# and leave the other workers idle (measured 2026-12-09; others in name order).
SLOW_FIRST = ('test_hwtest', 'test_discover_agent', 'test_discover_coverage', 'test_hwfacts',
              'test_pull_latency_code', 'test_fault_agreement', 'test_gui_flows', 'test_selfcheck', 'test_gui_dual')


def modules(filters):
    names = sorted(f[:-3] for f in os.listdir(TESTS)
                   if f.startswith('test_') and f.endswith('.py'))
    if filters:
        names = [n for n in names if any(f in n for f in filters)]
    first = [n for n in SLOW_FIRST if n in names]
    return first + [n for n in names if n not in first]


def run_one(name):
    t0 = time.perf_counter()
    p = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', f'{name}.py'], cwd=ROOT,
                       capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)    # a test never waits on the terminal
    out = p.stdout + p.stderr
    m = re.search(r'^Ran (\d+) tests?', out, re.M)
    skipped = re.search(r'skipped=(\d+)', out)
    return (name, p.returncode, int(m.group(1)) if m else 0,
            int(skipped.group(1)) if skipped else 0, time.perf_counter() - t0, out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('-j', '--jobs', type=int, default=os.cpu_count() or 2)
    ap.add_argument('filters', nargs='*', help='run only modules whose name contains one of these')
    a = ap.parse_args()
    names = modules(a.filters)
    if not names:
        sys.exit('no test modules match')
    t0 = time.perf_counter()
    failed, total, skipped = [], 0, 0
    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        for fut in as_completed([pool.submit(run_one, n) for n in names]):
            name, rc, n, sk, secs, out = fut.result()
            total += n
            skipped += sk
            ok = rc == 0
            print(f"{'ok  ' if ok else 'FAIL'} {name:<32} {n:4d} tests {secs:6.1f} s", flush=True)
            if not ok:
                failed.append((name, out))
    for name, out in failed:
        print(f"\n{'=' * 70}\n{name}\n{'=' * 70}\n{out.rstrip()}")
    took = time.perf_counter() - t0
    extra = f", {skipped} skipped" if skipped else ""
    if failed:
        print(f"\nFAILED: {len(failed)} of {len(names)} modules ({total} tests{extra}) in {took:.0f} s")
        sys.exit(1)
    print(f"\nOK: {total} tests in {len(names)} modules{extra}, {took:.0f} s")


if __name__ == '__main__':
    main()
