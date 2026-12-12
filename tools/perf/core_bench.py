#!/usr/bin/env python3
"""
R3 performance, the simulator core and the backend (no window needed).

  core      instructions a second for every example and for the programs in
            tools/perf/programs/ (best of --repeat runs; a program that never
            ends stops at --limit instructions)
  backend   the server's command latency, in process: Step (one
            instruction), Step back and Go here, at several points of a long
            run.  Step back and Go here replay the program from the start, so
            their cost grows with how far it has run: that is the point of
            measuring them at 100 .. 1,000,000 instructions.

Writes reports/perf-<commit>.json (with the machine, the OS, Python and the
picosim commit) and prints a summary.  The Godot half of R3: frame process
time and step-to-screen latency headless in tools/perf/gui_bench.py; render
time, draw calls and idle CPU need a window.

  python3 tools/perf/core_bench.py            # everything, about a minute
  python3 tools/perf/core_bench.py --quick    # fewer programs and points
"""

import argparse
import datetime
import glob
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from picosim.loader import load_program          # noqa: E402
from picosim.sim import _batch                    # noqa: E402

PROGRAMS = os.path.join(ROOT, 'tools', 'perf', 'programs')
LATENCY_AT = (100, 1_000, 10_000, 100_000, 1_000_000)
LATENCY_PROGRAMS = ('examples/05_blink_led.s', 'tools/perf/programs/two_delay.s')


def machine():
    cpu = platform.processor()
    if sys.platform == 'darwin':
        r = subprocess.run(['sysctl', '-n', 'machdep.cpu.brand_string'], capture_output=True, text=True)
        cpu = r.stdout.strip() or cpu
    elif sys.platform.startswith('linux'):
        try:
            with open('/proc/cpuinfo') as f:
                cpu = next((ln.split(':', 1)[1].strip() for ln in f if ln.startswith('model name')), cpu)
        except OSError:
            pass
    return {'os': platform.platform(), 'cpu': cpu, 'cpus': os.cpu_count(),
            'python': platform.python_version(), 'arch': platform.machine()}


def provenance():
    def git(*a):
        return subprocess.run(['git', *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    commit = git('rev-parse', '--short', 'HEAD')
    dirty = bool(git('status', '--porcelain', '--untracked-files=no'))
    return commit + ('+dirty' if dirty else '')


def _quiet():
    """The programs print: send fd 1 to /dev/null while they run."""
    sys.stdout.flush()
    saved = os.dup(1)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    return saved


def _loud(saved):
    sys.stdout.flush()
    os.dup2(saved, 1)
    os.close(saved)


def bench_core(path, limit, repeat):
    best = None
    for _ in range(repeat):
        p = load_program(path)
        cpu = p.cpu
        cpu.echo = False
        cpu.input = bytearray(b'picosim\n' * 64)
        cpu.key_waiting = None
        why = 'halt'
        t = time.perf_counter()
        saved = _quiet()
        try:
            n, why = _batch(cpu, count=limit)
        except SystemExit:
            why = 'exit'
        except Exception as e:                       # noqa: BLE001 - recorded, not fatal
            why = f'stopped: {type(e).__name__}'
        finally:
            _loud(saved)
        dt = time.perf_counter() - t
        n = sum(c.steps for c in cpu.cores)
        two = any(c.steps > 100 for c in cpu.cores[1:])      # core 1's boot ROM loop is ~25
        row = {'program': os.path.relpath(path, ROOT), 'instructions': n, 'seconds': round(dt, 4),
               'minstr_per_s': round(n / dt / 1e6, 2) if dt else None,
               'cores': 2 if two else 1, 'end': why}
        if best is None or row['seconds'] < best['seconds']:
            best = row
    return best


class _Srv:
    """The backend in process, with its messages kept instead of sent."""

    def __init__(self, path):
        from picosim.server import Server
        self.s = Server(0)
        self.s.sock.close()
        self.sent = []
        self.s.send = self.sent.append
        self.s.path = path
        self.s.cmd_load({'path': path})

    def run_to(self, steps):
        """Core 0 at `steps` instructions: the server's own replay (Go here
        forwards), which lands exactly; a program that ends first stops there."""
        s = self.s
        s._jump((steps, 0), 'goto')
        self.finish_jump()
        return s.core.steps

    def finish_jump(self):
        while self.s.jump_job is not None:
            self.s.poll_jump(1.0)

    def timed(self, fn, *a):
        t = time.perf_counter()
        fn(*a)
        self.finish_jump()
        return (time.perf_counter() - t) * 1000


def bench_latency(path, points, repeat):
    rows = []
    for at in points:
        saved = _quiet()
        try:
            srv = _Srv(os.path.join(ROOT, path))
            reached = srv.run_to(at)
            s = srv.s
            step = [srv.timed(s.cmd_step_insn, {}) for _ in range(max(3, repeat))]
            back = [srv.timed(s.cmd_step_back, {}) for _ in range(repeat)]
            here = s.core.steps
            goto = [srv.timed(s.cmd_goto, {'step': max(0, here - 10 * (i + 1)), 'cycle': 0})   # a new place each time
                    for i in range(repeat)]
        finally:
            _loud(saved)
        rows.append({'program': path, 'asked': at, 'at_steps': reached,
                     'step_ms': round(statistics.median(step), 3),
                     'step_back_ms': round(statistics.median(back), 2),
                     'goto_ms': round(statistics.median(goto), 2)})
        if reached < at:
            break                                       # it ended: no later points
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--quick', action='store_true', help='3 programs, latency at 3 points, 1 run each')
    ap.add_argument('--limit', type=int, default=5_000_000, help='instructions for a program that never ends')
    ap.add_argument('--repeat', type=int, default=3)
    ap.add_argument('--out', help='report path (default reports/perf-<commit>.json)')
    a = ap.parse_args()

    progs = sorted(glob.glob(os.path.join(ROOT, 'examples', '*.s'))) + \
        sorted(glob.glob(os.path.join(PROGRAMS, '*.s')))
    points = LATENCY_AT
    if a.quick:
        progs = [os.path.join(PROGRAMS, n) for n in ('loop.s', 'irq_every_200.s', 'two_delay.s')]
        points, a.repeat = (100, 10_000, 100_000), 1

    core = []
    for p in progs:
        row = bench_core(p, a.limit, a.repeat)
        core.append(row)
        print(f"  {row['program']:42s} {row['instructions']:>11,} instr {row['seconds']*1000:9.1f} ms "
              f"{row['minstr_per_s'] or 0:7.2f} M/s  {row['cores']} core{'s' if row['cores'] > 1 else ''}  {row['end']}",
              flush=True)
    latency = []
    for p in LATENCY_PROGRAMS:
        for row in bench_latency(p, points, a.repeat):
            latency.append(row)
            print(f"  {row['program']:42s} at {row['at_steps']:>9,}: step {row['step_ms']:7.2f} ms  "
                  f"back {row['step_back_ms']:9.1f} ms  go here {row['goto_ms']:9.1f} ms", flush=True)

    commit = provenance()
    report = {'format': 'picosim-perf', 'version': 1,
              'made': datetime.datetime.now().isoformat(timespec='seconds'),
              'commit': commit, 'machine': machine(),
              'plan': {'limit': a.limit, 'repeat': a.repeat, 'quick': a.quick, 'latency_at': list(points)},
              'core': core, 'backend': latency,
              'peak_rss_mb': round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss /
                                   (1 << 20 if sys.platform == 'darwin' else 1 << 10), 1),
              'not_measured': 'Godot front end (frame time, step-to-screen latency, idle CPU, '
                              'headroom): needs a window'}
    out = a.out or os.path.join(ROOT, 'reports', f'perf-{commit}.json')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w') as f:
        json.dump(report, f, indent=1)
    print(f"report: {os.path.relpath(out, ROOT)}")


if __name__ == '__main__':
    main()
