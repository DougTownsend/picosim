# hwfacts: what the real RP2040 does

Measured by Level 5 discovery (`python3 -m picosim.discover`, see
[docs/level5-discovery.md](../docs/level5-discovery.md)). Only real-chip
results are kept here. The stand-in's results go to
`~/.cache/picosim/discover/hwfacts-standin/` so emulator output can never be
taken for a measurement.

| File | Campaign | What |
|---|---|---|
| `identity.json` | 0 | CHIP_ID, ROM version, CPUID, debug parts, SWD speed |
| `rom.bin` | 0 | The 16 KiB boot ROM (picosim's replay loads it at 0x0) |
| `memory_map.json` | A | Every region and probe: debugger and core, 8/16/32-bit, writes, striping, access timing; `coverage` (stage `sweep`): the whole 4 GB as contiguous measured ranges, each with the debugger's and the core's answer, or "not read" and why. picosim's fault messages and `tests/test_address_coverage.py` use it |
| `registers.json` | C | Every SVD register: reset values (S1, S3), writable bits, aliases, next to the SVD's prediction |
| `read_side_effects.json` | C | Registers never read blindly (campaign G reads them on purpose) |
| `encodings.json` | B | Every 16-bit encoding and sampled 32-bit: how each ended, picosim's differences |
| `timing.json`, `exceptions.json` | D | Cycles per form, site, alignment and data region; exception entry/exit, frames |
| `fuzz.json` | E | Random programs: blocks run, differences found (minimal tests in `hwtests/e###_*.s`) |
| `environment.json` | F | A flashed program's clocks, XIP cache, interference, real time |
| `peripherals/*.json` | G | SIO divider, interpolators, spinlocks, GPIO, SysTick (TIMER and UART from F) |
| `chip_differences.json` | H | chip1 against chip2 (not recorded yet: there is no second chip) |
| `replay/*.bin.gz` + `.json` | B, D | The raw records `check` replays with no board (all of B1, 5 % of B2–B5) |
| `raw_index.json` | all | Every agent run on the chip (finished or not): its files' SHA-256, batches done (kept in `~/.cache/picosim/discover/` and `~/picosim-hwfacts-raw/`; `python3 -m picosim.discover verify-raw` checks both) |
| `known_differences.json` | — | Differences that are understood, each with a reason and a to-do |
| `report.md` | — | The last `python3 -m picosim.discover check`: the recorded cases replayed in picosim |

Every fact records its provenance: the chip (CHIP_ID, ROM version), the
date, OpenOCD's version and the SWD speed, the picosim commit (and whether
the tree had uncommitted changes), the agent's hash, the campaign and run,
how many runs there were and whether they agreed.

## Provenance notes (2026-11-30)

These files are kept as they were recorded. The review of 2026-11-29 (H2)
found gaps in what they say about themselves; they are filled in here and
in the files' metadata, without measuring again. A clean re-recording waits
for a clean commit and the board.

- **Uncommitted changes.** Every facts file except `registers.json` was
  recorded from a working tree with uncommitted changes (`"dirty": true`).
  Each such provenance now says so in `picosim.note`. The changes themselves
  were not saved, so the commit alone does not reproduce the code that ran.
  From now on the runner also records `diff_sha256`, a SHA-256 of
  `git diff HEAD`, so that two runs from the same edits can be told apart.
- **`memory_map.json` `agreed: false`.** The repeat run (the same 924 core
  probes in another batch order) read a different value at 44 probes. All
  44 differ only in the value read, never in whether the access worked or
  faulted. 39 are SRAM words the probes never set, 2 are WATCHDOG TICK (a
  running counter), and 3 are reads past the end of the SIO (not explained
  yet). The provenance's `agreed_note` and `repeat` give the details. New
  runs record the repeat's disagreements in `provenance.repeat` themselves.
- **Commits of the replays and the report.** Each `replay/*.json` now has
  `picosim`: the commit (and dirty flag) of the run it was taken from. It is
  copied from that run's `state.json`, whose SHA-256 matches
  `raw_index.json`. `write_replay` records it from now on. `report.md`
  gives each dataset's commit. The current report was regenerated
  on 2026-12-14 from the clean commit 6cf3e70, so that commit reproduces
  it. (Each dataset's own "Recorded with" commit can still say
  "uncommitted changes": that is the picosim that ran on the board when
  the data was recorded, and it cannot change.) `check` records the commit from now on.
- **Calibration cases.** The 90 timing calibration cases (an empty body that
  sets each batch's baseline) used to be counted inside "match". The report
  now counts them separately: 97,274 cases match and 97,274 were compared
  (at the time 97,238 matched and one known difference, since fixed, was the
  97,239th; the 35 HardFault cases have been compared since 2026-12-13).
- **Differences from what.** A `*.differences` fact counts disagreements
  with whatever that campaign compared against, which is not always
  picosim. Each such fact now has `compared_with`. The 19 in
  `registers.json` are against the datasheet (SVD). The SIO ones are
  against `interp_model.py`. The timer, UART and flashed-GPIO ones are
  against datasheet predictions. `python3 -m picosim.discover status`
  labels them the same way.
- **Paths.** `environment.json` named the peripheral files by an absolute
  path on the recording computer. They are now relative to `hwfacts/`, and
  the generator writes them that way.
- **`picosim.*` facts** (e.g. `picosim.gpio`: "not modelled") describe
  picosim at the recording commit. Some have changed since. picosim now
  models the GPIO input synchroniser and the pull-up rise time
  (`picosim/gpio.py`), so check the code before quoting them.

`tests/test_hwfacts.py` replays `replay/` in picosim on every test run and
fails on any difference not in `known_differences.json`.

A facts file whose provenance has `rebuilt_offline` was compared with
picosim again from the saved raw records (`--offline`, no board), after the
comparison changed; its `date` is still when it was measured.
`tests/test_hwfacts_integrity.py` checks that every file here passes the
schema, that all of them come from one real chip, and that every replay
matches its SHA-256 and names an indexed run.
