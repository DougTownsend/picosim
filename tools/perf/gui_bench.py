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

With --windowed the GUI runs in a real window (it pops up on the screen) and
the report adds render time (CPU/GPU), draw calls, the real frame interval,
Godot's CPU use while idle (low-processor mode, read from ps) and the
headroom: how much extra work per frame still keeps 60 frames a second while
Run goes at full speed at Level 4.  Report: reports/gui-perf-window-<commit>.json.

Writes reports/gui-perf-<commit>.json and prints a summary.

  python3 tools/perf/gui_bench.py             # about a minute
  python3 tools/perf/gui_bench.py --windowed  # about 1.5 minutes, opens a window
"""

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'perf'))

from core_bench import machine, provenance      # noqa: E402


def cpu_seconds(text):
    """ps's TIME column, [[dd-]hh:]mm:ss.ss, in seconds."""
    total = 0.0
    for part in text.strip().replace('-', ':').split(':'):
        total = total * 60 + float(part)
    return total


class CpuSampler(threading.Thread):
    """Polls a process's CPU time every 0.1 s: (wall time, CPU seconds)."""

    def __init__(self, pid):
        super().__init__(daemon=True)
        self.pid, self.samples, self.stop = pid, [], False

    def run(self):
        while not self.stop:
            r = subprocess.run(['ps', '-o', 'time=', '-p', str(self.pid)], capture_output=True, text=True)
            if r.returncode != 0 or not r.stdout.strip():
                return
            self.samples.append((time.time(), cpu_seconds(r.stdout)))
            time.sleep(0.1)

    def percent(self, t0, t1):
        """CPU use in [t0, t1] as a percent of one core, from the samples nearest inside it."""
        inside = [s for s in self.samples if t0 <= s[0] <= t1]
        if len(inside) < 2 or inside[-1][0] - inside[0][0] < 0.3:
            return None
        return round(100.0 * (inside[-1][1] - inside[0][1]) / (inside[-1][0] - inside[0][0]), 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', help='report path (default reports/gui-perf-<commit>.json)')
    ap.add_argument('--windowed', action='store_true', help='run in a real window and measure drawing too')
    a = ap.parse_args()
    godot = shutil.which('godot')
    if not godot:
        sys.exit('godot is not on PATH')
    commit = provenance()
    name = f'gui-perf-window-{commit}.json' if a.windowed else f'gui-perf-{commit}.json'
    out = a.out or os.path.join(ROOT, 'reports', name)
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
            cmd = [godot] + ([] if a.windowed else ['--headless']) + [
                '--path', os.path.join(ROOT, 'gui'), '--script', os.path.join(ROOT, 'tools', 'perf', 'gui_bench.gd'),
                '--', '--port', port, '--out', raw] + (['--windowed'] if a.windowed else [])
            g = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            sampler = CpuSampler(g.pid)
            sampler.start()
            try:
                log, _ = g.communicate(timeout=600)
            except subprocess.TimeoutExpired:
                g.kill()
                log, _ = g.communicate()
            sampler.stop = True
            if g.returncode != 0 or not os.path.exists(raw):
                sys.exit('the GUI bench failed:\n' + log[-3000:])
            with open(raw) as f:
                gui = json.load(f)
        finally:
            srv.kill()
            srv.wait()
            srv.stdout.close()
    finally:
        shutil.rmtree(tmp, True)
    if a.windowed:
        for r in gui['cases']:
            # 1 s right after a load and a level change: includes the panels settling
            r['idle_after_load_cpu_percent'] = sampler.percent(*r['idle_window_unix'])
        gui['idle_long']['cpu_percent'] = sampler.percent(*gui['idle_long']['window_unix'])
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
    def gpu(st):     # the Compatibility renderer (OpenGL) has no GPU timer: it reads 0
        return '   n/a' if not st.get('max') else f"{st.get('median', 0):6.2f}"

    if a.windowed:
        print(f"\nwindowed ({gui['renderer']}, {gui['rendering_method']}, window {gui['window_size']}):")
        print(f"{'program':24} lvl  run: interval ms (med/p95)  render CPU ms (med/p95)  GPU ms (med)  "
              f"draw calls (med/max)")
        for r in gui['cases']:
            d = r.get('run_draw') or r['idle_draw']
            iv, rc, rg, dc = d['interval_ms'], d['render_cpu_ms'], d['render_gpu_ms'], d['draw_calls']
            print(f"{r['program']:24} L{r['level']}   {iv.get('median', 0):6.1f} {iv.get('p95', 0):6.1f}"
                  f"            {rc.get('median', 0):6.2f} {rc.get('p95', 0):6.2f}           {gpu(rg)}"
                  f"        {dc.get('median', 0):6.0f} {dc.get('max', 0):6.0f}")
        il = gui['idle_long']
        print(f"idle 5 s at Level 3 (low-processor mode {gui['low_processor_mode']}): "
              f"{il['frames_per_s']:.0f} frames/s, CPU {il['cpu_percent']} % of one core")
        print('headroom sweep (Run at full speed, Level 4): ' + ', '.join(
            f"+{h['added_ms']} ms -> {h['frames_per_s']:.0f} fps" for h in gui['headroom_sweep']))
        print(f"headroom: {gui['headroom_ms']} ms of extra work per frame keeps the frame rate within 95 % "
              f"(from the work itself: {gui['headroom_work_ms']:.1f} ms)")
    else:
        print(f"headless: {gui['not_measured']} not measured")
    print(f"report: {os.path.relpath(out, ROOT)}")


if __name__ == '__main__':
    main()
