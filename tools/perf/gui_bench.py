#!/usr/bin/env python3
"""
R3 performance, the Godot GUI without a window (headless).

Starts a backend and the real GUI (godot --headless) running
tools/perf/gui_bench.gd, which measures per level and program:

  run_process_ms      the frame's process time (every panel's script work)
                      while Run goes at full speed with that level's panels
                      open; frames_over_16_7ms counts frames over a 60 Hz
                      budget
  step_to_screen_ms   S pressed -> the status text shows the new count
  idle_process_ms     the same with nothing running
  memory_static_mb    Godot's static memory

Headless Godot draws nothing, so render time, draw calls and the GPU are not
measured: that part needs a window (docs/internal/left-to-do.md §0).

Writes reports/gui-perf-<commit>.json and prints a summary.

  python3 tools/perf/gui_bench.py           # about a minute
"""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'perf'))

from core_bench import machine, provenance      # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', help='report path (default reports/gui-perf-<commit>.json)')
    a = ap.parse_args()
    godot = shutil.which('godot')
    if not godot:
        sys.exit('godot is not on PATH')
    commit = provenance()
    out = a.out or os.path.join(ROOT, 'reports', f'gui-perf-{commit}.json')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='picosim-guibench-')
    try:
        env = dict(os.environ, HOME=os.path.join(tmp, 'home'), PICOSIM_COPIES_DIR=os.path.join(tmp, 'copies'),
                   PICOSIM_EDITOR='none', PYTHONPATH=ROOT, PICOSIM_BUILD_DIR=os.path.join(tmp, 'build'),
                   PICOSIM_TOKEN=secrets.token_hex(32))
        srv = subprocess.Popen([sys.executable, '-m', 'picosim.server', '--port', '0'], cwd=ROOT, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            port = srv.stdout.readline().strip().rsplit(':', 1)[-1]
            raw = os.path.join(tmp, 'gui.json')
            g = subprocess.run([godot, '--headless', '--path', os.path.join(ROOT, 'gui'), '--script',
                                os.path.join(ROOT, 'tools', 'perf', 'gui_bench.gd'), '--', '--port', port,
                                '--out', raw], env=env, capture_output=True, text=True, timeout=600)
            if g.returncode != 0 or not os.path.exists(raw):
                sys.exit('the GUI bench failed:\n' + (g.stdout + g.stderr)[-3000:])
            with open(raw) as f:
                gui = json.load(f)
        finally:
            srv.kill()
            srv.wait()
            srv.stdout.close()
    finally:
        shutil.rmtree(tmp, True)
    report = {'commit': commit, 'machine': machine(), **gui}
    with open(out, 'w') as f:
        json.dump(report, f, indent=1)
    print(f"{'program':24} lvl  run: process ms (median/p95/max)  >16.7ms  frames/s  states/s   instr/s   "
          f"step->screen ms (median/p95)  idle frames/s  mem MB")
    for r in gui['cases']:
        p, s = r['run_process_ms'], r['step_to_screen_ms']
        if r['run_seconds'] < 0.25:
            print(f"{r['program']:24} L{r['level']}   (Run halted at once: too short to time)"
                  f"{'':66}{s.get('median', 0):8.1f} {s.get('p95', 0):7.1f}"
                  f"          {r['idle_frames_per_s']:6d}  {r['memory_static_mb']:6.1f}")
            continue
        print(f"{r['program']:24} L{r['level']}   {p.get('median', 0):6.2f} {p.get('p95', 0):6.2f} {p.get('max', 0):7.2f}"
              f"      {r['frames_over_16_7ms']:5d}  {r['run_frames_per_s']:8.0f}  {r['run_states_per_s']:7.1f}"
              f"  {r['run_instr_per_s']:9.0f}   {s.get('median', 0):8.1f} {s.get('p95', 0):7.1f}"
              f"          {r['idle_frames_per_s']:6d}  {r['memory_static_mb']:6.1f}")
    print(f"headless: {gui['not_measured']} not measured")
    print(f"report: {os.path.relpath(out, ROOT)}")


if __name__ == '__main__':
    main()
