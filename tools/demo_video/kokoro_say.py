"""Speak text with Kokoro (a free, open-source neural voice, Apache 2.0), as
`say -o` does, for the demo video's narration.

    ~/.cache/picosim-tts/venv/bin/python kokoro_say.py VOICE SPEED OUT.wav "text"
    ~/.cache/picosim-tts/venv/bin/python kokoro_say.py VOICE SPEED --batch jobs.json

jobs.json: [{"text": ..., "out": ...}, ...] (one model load for every clip).
The model files live in ~/.cache/picosim-tts (see tools/demo_video/README.md).
"""
import json
import os
import sys

import soundfile as sf
from kokoro_onnx import Kokoro

HOME = os.path.expanduser('~/.cache/picosim-tts')
voice, speed = sys.argv[1], float(sys.argv[2])
k = Kokoro(os.path.join(HOME, 'kokoro-v1.0.onnx'), os.path.join(HOME, 'voices-v1.0.bin'))
jobs = json.load(open(sys.argv[4])) if sys.argv[3] == '--batch' else [{'out': sys.argv[3], 'text': sys.argv[4]}]
for j in jobs:
    samples, rate = k.create(j['text'], voice=voice, speed=speed, lang=j.get('lang', 'en-us'))
    sf.write(j['out'], samples, rate)
    print(j['out'], f'{len(samples) / rate:.1f}s', flush=True)
