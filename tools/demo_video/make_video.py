"""Make the narrated picosim demo video.

    python3 tools/demo_video/make_video.py [--out DIR] [--only CHAPTER ...] [--voice Samantha]

1. Reads tools/demo_video/script.json: a list of scenes, each with `say`
   (the narration), optional `caption` (shorter on-screen text), `title`
   (a chapter card), `do` / `during` actions, `highlight`, `where`.
2. Speaks every scene with macOS `say` and measures each clip.
3. Runs every `terminal` action's command for real and keeps its output.
4. Starts a picosim backend and records tour.gd with Godot's Movie Maker
   (settings, copies and builds go to a temporary HOME, never the user's).
5. Lays the clips over the video at the frames the tour recorded and
   writes picosim-demo.mp4 (avi2mp4.swift) and chapters.txt.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
FPS = 15
OUT_W, OUT_H = 2400, 1440   # the video (frames are saved from a 3000 x 1800 Retina window)


def duration(path):
    out = subprocess.run(['afinfo', path], capture_output=True, text=True).stdout
    m = re.search(r'estimated duration: ([0-9.]+)', out)
    return float(m.group(1)) if m else 2.0


# how the voice should say names it would read badly (whole words only)
SAY = [('ALU', 'A L U'), ('SR2MUX', 'S R 2 mux'), ('ADDR1MUX', 'adder 1 mux'), ('ADDR2MUX', 'adder 2 mux'),
       ('PCMUX', 'P C mux'), ('MAR', 'M A R'), ('MDR', 'M D R'), ('IR', 'I R'), ('SRAM', 'S RAM'),
       ('GPIO', 'G P I O'), ('NZCV', 'N Z C V'), ('LED', 'L E D'), ('OS', 'O S'), ('SVC', 'S V C'),
       ('SP', 'S P'), ('LR', 'L R'), ('PC', 'P C'), ('CPU', 'C P U'), ('USB', 'U S B'), ('SDK', 'S D K'),
       ('FSM', 'F S M'), ('CLI', 'C L I'), ('R0', 'R zero'), ('M0+', 'M zero plus'), ('ldr', 'load'),
       ('str', 'store'), ('getchar', 'get char'), ('putchar', 'put char'), ('F1', 'F 1'), ('F2', 'F 2')]


KOKORO_PY = os.path.expanduser('~/.cache/picosim-tts/venv/bin/python')


def is_kokoro(voice):
    """Kokoro's voices are named like af_heart, am_michael, bf_emma, bm_george."""
    return re.match(r'^[ab][fm]_[a-z]+$', voice) is not None


def spoken_text(text):
    """The narration as the voice should read it (symbols and names spelled out)."""
    spoken = (text.replace('→', ' to ').replace('≤', ' at most ').replace('…', '.')
              .replace('picosim', 'pico sim').replace('RP2040', 'R P 2040')
              .replace('MUX', 'mux').replace('e.g.', 'for example'))
    spoken = re.sub(r'\[/?[a-z_]+[^\]]*\]', '', spoken)      # BBCode in captions
    for word, said in SAY:
        spoken = re.sub(r'(?<![\w])' + re.escape(word) + r'(?![\w])', said, spoken)
    return spoken


def speak_all(jobs, voice, rate, work):
    """Speak every (text, path) job: Kokoro in one batch, or macOS say."""
    if is_kokoro(voice):
        batch = os.path.join(work, 'tts.json')
        json.dump([{'text': spoken_text(t), 'out': p} for t, p in jobs], open(batch, 'w'))
        speed = rate / 175.0          # --rate 175 = Kokoro's normal speed
        subprocess.run([KOKORO_PY, os.path.join(HERE, 'kokoro_say.py'), voice, f'{speed:.2f}', '--batch', batch],
                       check=True, stdout=subprocess.DEVNULL)
        return
    for t, p in jobs:
        speak(t, p, voice, rate)


def speak(text, path, voice, rate):
    subprocess.run(['say', '-v', voice, '-r', str(rate), '-o', path, spoken_text(text)], check=True)


def run_terminal(cmd, env, max_lines=26):
    p = subprocess.run(cmd, shell=True, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    lines = (p.stdout + p.stderr).rstrip().splitlines()
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + [f'… ({len(lines) - max_lines + 1} more lines)']
    return '\n'.join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.expanduser('~/Movies/picosim-demo'))   # not in the repo: the video is ~150 MB
    ap.add_argument('--only', nargs='*', help='chapter names to render (test runs)')
    ap.add_argument('--voice', default='af_heart', help='a Kokoro voice (af_heart, am_michael, …) or a macOS say voice')
    ap.add_argument('--rate', type=int, default=180, help='words a minute (175 = Kokoro normal speed)')
    ap.add_argument('--script', default=os.path.join(HERE, 'script.json'))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    work = tempfile.mkdtemp(prefix='picosim-video-')
    clips = os.path.join(work, 'clips')
    os.makedirs(clips)

    doc = json.load(open(a.script))
    scenes = doc['scenes'] if isinstance(doc, dict) else doc
    # files written for the video (a program with a mistake, a solved
    # challenge); actions name them as "@work/NAME"
    files = os.path.join(work, 'files')
    os.makedirs(files)
    for name, text in (doc.get('files', {}) if isinstance(doc, dict) else {}).items():
        with open(os.path.join(files, name), 'w') as f:
            f.write(text)

    def fix(v):
        if isinstance(v, str):
            return v.replace('@work/', files + '/')
        if isinstance(v, list):
            return [fix(x) for x in v]
        return v
    for s in scenes:
        for k in ('do', 'during'):
            if k in s:
                s[k] = fix(s[k])
    chapter = ''
    keep = []
    for s in scenes:
        chapter = s.get('chapter', chapter)
        s['chapter'] = chapter
        if not a.only or chapter in a.only:
            keep.append(s)
    scenes = keep
    print(f'{len(scenes)} scenes')

    home = os.path.join(work, 'home')
    os.makedirs(home)
    env = dict(os.environ, HOME=home, PICOSIM_COPIES_DIR=os.path.join(work, 'copies'),
               PICOSIM_EDITOR='none', PYTHONPATH=ROOT, PICOSIM_BUILD_DIR=os.path.join(work, 'build'),
               PICOSIM_TOKEN=secrets.token_hex(32))
    ext = '.wav' if is_kokoro(a.voice) else '.aiff'
    jobs = []
    for i, s in enumerate(scenes):
        s['id'] = s.get('id', f's{i:03d}')
        if s.get('say'):
            s['clip'] = os.path.join(clips, s['id'] + ext)
            jobs.append((s['say'], s['clip']))
    print(f'speaking {len(jobs)} clips with {a.voice}…', flush=True)
    speak_all(jobs, a.voice, a.rate, work)
    for s in scenes:
        s['dur'] = duration(s['clip']) if s.get('clip') else float(s.get('hold', 2.0))
    for s in scenes:
        for act in s.get('do', []):
            if act[0] == 'terminal':      # ["terminal", shown command, command run (default: shown)]
                s['terminal_out'] = run_terminal(act[2] if len(act) > 2 else act[1], env)
    total = sum(s['dur'] + s.get('pad', 0.6) for s in scenes)
    print(f'narration {total / 60:.1f} min')

    frames_dir = os.path.join(work, 'frames')
    os.makedirs(frames_dir)
    run = {'fps': FPS, 'scenes': scenes, 'timeline': os.path.join(work, 'timeline.json'),
           'frames_dir': frames_dir, 'window': [3000, 1800], 'out_size': [OUT_W, OUT_H]}
    run_path = os.path.join(work, 'run.json')
    json.dump(run, open(run_path, 'w'))

    srv = subprocess.Popen([sys.executable, '-m', 'picosim.server', '--port', '0'], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        port = srv.stdout.readline().strip().rsplit(':', 1)[-1]
        t0 = time.time()
        g = subprocess.run(['godot', '--path', os.path.join(ROOT, 'gui'), '--fixed-fps', str(FPS),
                            '--script', os.path.join(HERE, 'tour.gd'),
                            '--', '--port', port, '--run', run_path],
                           env=env, capture_output=True, text=True)
        log = g.stdout + g.stderr
        open(os.path.join(a.out, 'godot.log'), 'w').write(log)
        errs = [l for l in log.splitlines() if 'SCRIPT ERROR' in l or 'tour:' in l]
        print(f'recorded in {time.time() - t0:.0f} s; {len(errs)} warnings/errors (godot.log)')
        for l in errs[:20]:
            print('  ', l)
    finally:
        srv.kill()
        srv.wait()

    tl = json.load(open(run['timeline']))
    by_id = {s['id']: s for s in scenes}
    clip_list, chapters, last = [], [], None
    for row in tl['scenes']:
        s = by_id[row['id']]
        t = row['frame'] / FPS
        if s.get('clip'):
            clip_list.append({'file': s['clip'], 'start': t + 0.15})
        if s['chapter'] != last:
            chapters.append(f'{int(t // 60):02d}:{int(t % 60):02d}  {s["chapter"]}')
            last = s['chapter']
    tl_path = os.path.join(work, 'clips.json')
    json.dump({'clips': clip_list, 'fps': FPS}, open(tl_path, 'w'))
    name = 'picosim-demo' + ('-' + '-'.join(re.sub(r'\W+', '_', c) for c in a.only) if a.only else '')
    mp4 = os.path.join(a.out, name + '.mp4')
    subprocess.run(['swift', '-suppress-warnings', os.path.join(HERE, 'avi2mp4.swift'), frames_dir, tl_path, mp4],
                   check=True)
    open(os.path.join(a.out, name + '-chapters.txt'), 'w').write('\n'.join(chapters) + '\n')
    # the narration as text too, for reading or subtitles
    with open(os.path.join(a.out, name + '-script.txt'), 'w') as f:
        last = None
        for s in scenes:
            if s['chapter'] != last:
                f.write(f'\n## {s["chapter"]}\n\n')
                last = s['chapter']
            if s.get('say'):
                f.write(s['say'] + '\n\n')
    shutil.rmtree(work, ignore_errors=True)
    print('\n'.join(chapters))
    print('wrote', mp4)


if __name__ == '__main__':
    main()
