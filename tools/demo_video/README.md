# The narrated demo video

A tour of every part of picosim: what each part is, what it does, and how to use it to learn. The real app is driven by a script, narrated with the macOS voice, and saved as an MP4 with chapters.

```
python3 tools/demo_video/make_video.py                    # the whole video, about 15 minutes
python3 tools/demo_video/make_video.py --only "Level 3: inside the CPU"   # one chapter, for checking
```

Output goes to `~/Movies/picosim-demo/` (change it with `--out DIR`):
- `picosim-demo.mp4`: the video, 2400 × 1440, with narration.
- `picosim-demo-chapters.txt`: chapter start times.
- `picosim-demo-script.txt`: the narration as text.
- `godot.log`: the recording log.

A full render takes about 16 minutes. It needs macOS (for `say` and AVFoundation), Godot on the PATH, and the screen awake: the app's window opens while it records.

## Changing the video

Each scene in `script.json` has these fields:
- `say`: the narration. It is also the caption.
- `title`: a chapter card.
- `highlight`: what to outline. It can be a `main.gd` panel such as `regs_panel`, `diagram:alu`, `card`, `win:perf_window`, `dialog` or `script:challenge_bar`.
- `where`: where the caption sits (`bottom`, `top` or `middle`).
- `do`: actions that set the scene up, off camera.
- `during`: `[seconds, action…]` entries that run while the narration plays.

The actions are listed in `tour.gd`'s `act()`: `level`, `load`, `step_insn`, `step_cycle`, `goto`, `select`, `inside`, `what_if`, `machine`, `terminal`, `call`, `set`, `send` and others. A load path starting with `@work/` names one of the `files` written for the video, such as the program with a mistake.

The files:
- `tour.gd`: runs the GUI and saves the frames.
- `make_video.py`: makes the voice clips, records, and puts the video together.
- `avi2mp4.swift`: turns the frames and voice clips into the MP4.
- `frames.swift` and `sheet.swift`: make stills and contact sheets, so you can check a render without watching it.

Why the tour saves its own frames instead of using Godot's Movie Maker: on a Retina Mac, Movie Maker keeps only a corner of the window, and it saves stale frames while the window is in the background.
