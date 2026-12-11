# Level 5 discovery: measuring the real RP2040

Level 5 is meant to show only what is true of a real RP2040. Discovery is
how picosim finds that out: a small **agent** runs on the chip, works
through thousands of test cases at full speed, catches every fault itself,
and leaves its results in SRAM for the computer to read back in bulk. The
results are kept in [`hwfacts/`](../hwfacts/README.md), and picosim is
checked against them on every test run, with no board attached.

The design is in [level5-discovery-proposal.md](level5-discovery-proposal.md)
(why) and [level5-discovery-plan.md](level5-discovery-plan.md) (what, in
order). This page is how to run it.

---

## What you need

The same as for [Testing](hardware-testing.md): the target Pico (a Pico W
here), a second Pico running the debugprobe firmware, three SWD wires (probe
GP2 → target SWCLK, probe GP3 → target SWDIO, GND → GND), and OpenOCD.

Campaign F also needs **picotool** (it makes the second, independent flash
backup over USB) and you, once, to hold BOOTSEL while plugging the target in.

## Running a campaign

```bash
python3 -m picosim.discover identity            # 0: which chip, ROM dump (1 min)
python3 -m picosim.discover memmap              # A: the memory map and the address sweep (~10 min)
python3 -m picosim.discover memmap --stages sweep   # A's address sweep alone (~5 min; see below)
python3 -m picosim.discover registers           # C: every register (~5 min)
python3 -m picosim.discover encodings --repeat  # B: every encoding, twice (~1 h)
python3 -m picosim.discover timing              # D: cycles and exceptions (~15 min)
python3 -m picosim.discover fuzz --hours 8      # E: random programs, overnight
python3 -m picosim.discover flashed             # F: a flashed program's world (writes flash; see below)
python3 -m picosim.discover peripherals         # G: SIO, GPIO, SysTick
```

G's TIMER and UART part needs the clocks a flashed program sets up, so
campaign F runs it while its firmware is halted.

Options every campaign takes:

| Option | What it does |
|---|---|
| `--target standin` | No hardware: the Unicorn stand-in (checks the code, not the chip) |
| `--dry-run` | Make every case and run every safety check; nothing is sent to the board |
| `--limit N` | At most N cases per stage (a quick trial); the campaign stays "partial" |
| `--stages B1,D4` | Only these stages (B1–B5, D1–D5, and A's `sweep`); each campaign takes its own, and stays "partial" |
| `--repeat` | Run each stage a second time with its batches reordered, and compare |
| `--fresh` | Start the campaign's runs again instead of carrying on |
| `--pins 21,22` | GPIOs this run may drive. Default: none. GP23/24/25/29 are always refused |
| `--chip-label chip2` | Which board this is (campaign H) |
| `--sweep physical\|smoke` | Campaign F's GPIO pull-latency sweep and campaign A's address sweep. A chip always runs `physical` (the full sweep; asking for `smoke` on a chip stops with exit 2). The stand-in defaults to `smoke`: for F a few representative delays within a 60 s budget, with the calls it left out listed in the results; for A a sparse grid (about 25 s) |

A campaign that stops part-way (a pulled cable, Ctrl-C, a power cut) loses
at most one batch: run the same command again and it carries on. It refuses
to carry on with a different chip or a changed agent. The stages it finished
keep their facts (campaign B writes `encodings.json` after each stage).

```bash
python3 -m picosim.discover status              # every campaign: local runs, and the published facts in hwfacts/
python3 -m picosim.discover check               # picosim against hwfacts/ (writes hwfacts/report.md)
python3 -m picosim.discover check --report /tmp/r.md --json /tmp/r.json   # same, without touching hwfacts/
python3 -m picosim.discover preflight           # before a board session: what is in the way, what Resume will do
python3 -m picosim.discover verify-raw          # every raw capture, in both copies, against its SHA-256
python3 -m picosim.discover encodings --offline # facts again from the finished runs on disk (no board)
```

`status` shows two things per campaign: `local:` is what this computer has
run (`not run here` on a fresh checkout), and `published:` is what this
checkout already holds in `hwfacts/` (facts files, measurement dates, replay
files and cases). The published replays need no board: `check` replays them.

`check` says where its evidence came from (`recorded` replays, a `standin`
cache or a `run`), lists each dataset it used (name, run id, SHA-256,
cases) and ends with a verdict. Its exit status:

| Exit | Verdict |
|---|---|
| 0 | PASS: every compared case matches, or differs only in a known way (`known_differences.json`) |
| 1 | FAIL: at least one new difference (each new kind is printed with a case id) |
| 3 | NOTHING COMPARED: no replay files, an empty run, or only pending, skipped or calibration cases |

The counts do not depend on the order of the cases: known and new
differences are counted case by case.

`--offline` is for after picosim's comparison changes: campaigns B
(`encodings`), D (`timing`) and the SIO part of G (`peripherals`) compare
their finished runs on disk with today's picosim and rewrite their facts,
without touching the board or the raw files. The facts' provenance keeps
the date they were measured and adds `rebuilt_offline`. A stage with no
finished run on disk stops it ("needs the board"); the stages before it
keep their facts.

The Testing window shows the same: a **Hardware facts (Level 5 discovery)**
group with each campaign's status, its provenance and its differences from
picosim, with Run, Resume and Stop. **Run starts the campaign again from
the beginning** (the command line's `--fresh`); on a campaign that is
partial or done, the window asks first and offers Resume instead. Tick
**Run twice** for `--repeat`.

### The address sweep (campaign A, stage `sweep`)

So that picosim never has to guess what the Pico does at an address, the
sweep covers the whole 4 GB address space (sampled, then searched to the
word at every boundary, as below; flash and XIP_AUX are left out on
purpose) and writes a `coverage` table into
`memory_map.json`: contiguous ranges from 0x00000000 to 0xFFFFFFFF, each
with what the debugger read there and what an 8-, 16- and 32-bit core load
did (it works, it faults, it hangs), and how it was measured.

1. A grid of samples (`picosim/discover/coverage.py`): every 4 KB in and
   next to the regions and peripherals the datasheet lists, every 64 KB in
   the 256 MB blocks that hold devices, every 1 MB in the big empty spans,
   about 29,500 in all. Each is read by the debugger first (a hang is
   recorded, the debugger reconnected, and the core never tries it; after
   16 hangs the sweep stops so you can look), then by a core load.
2. Wherever two neighbouring samples answer differently, the sweep reads
   between them, round after round, until the boundary is found to the
   word (about 18 rounds).
3. On both sides of each boundary, and at the first, middle and last sample
   of each range, it loads 8, 16 and 32 bits.

Never read, and recorded as `not read: <why>` ranges, so they are known and
justified rather than unknown: flash (0x10000000–0x13FFFFFF, read only in
campaign F's flashed state), XIP_AUX (0x50400000–0x504FFFFF, the stream
FIFO), every register whose read has a side effect and its atomic aliases,
DHCSR and SSI DR0, and the words that would be such a register if its
peripheral repeated itself inside its bus slot. The debugger never reads
the SIO (core-local). Every read also passes `safety.check_read`; the sweep
writes nothing.

It takes about 4–5 minutes on the chip (the estimate is printed at the
start; even at half the measured debugger and agent rates it is under 10
minutes) and resumes where it stopped: the debugger's answers are kept in
`~/.cache/picosim/discover/chip1/memmap-sweep/debugger.json` and each
round is a stage of its own. `--stages sweep` runs it alone and adds its
table to the `memory_map.json` already there, keeping everything else.

With the table in `hwfacts/`, picosim answers from it: a stop at an address
picosim does not simulate says whether a load there faulted or worked on a
Pico, without "most likely". `tests/test_address_coverage.py` checks, for
every range (its first and last words, the words next to them and its
middle, at every width), that picosim does what the chip did (works, or
"not simulated" where the chip works; a HardFault where the chip faults),
and that the ranges cover the whole 4 GB with no gap and no unknown answer.
Until the sweep has run it skips with the command to run.

Campaign E also runs **address edges** each round: 64 read-only loads (a
stage of its own, `round-<k>-edges`, so the random blocks' R4 scratch
design is untouched) at the coverage table's range edges (or, before the
sweep, the regions', the SVD peripherals' and the known holes'), the word
on each side and the one past it, and 1–3 bytes off for misalignment, at
every width, seeded like the blocks. The chip's answer is compared with
picosim's (fault or not, and the value in the boot ROM); a new kind of
difference goes into `fuzz.json` with the others.

### Before a board session

`preflight` reads only this computer. It stops you if an OpenOCD is
already running (one left from an earlier picosim holds the probe) or a
flash restore is pending, checks that openocd and picotool are installed
and that the raw captures are intact, and says for every stage what a Resume
will do: reuse a finished run (no board time), resume one at its next batch,
or start a new run because the cases or the agent changed since.

Checklist:

1. `python3 -m picosim.discover preflight`
2. `python3 -m picosim.discover memmap --dry-run --stages sweep` (the
   sweep's first round through every safety check, and its time estimate)
3. If `hwfacts/memory_map.json` has no `coverage` table yet
   (`tests/test_address_coverage.py` skips), run the sweep first:
   `python3 -m picosim.discover memmap --stages sweep`, then
   `python3 -m unittest tests.test_address_coverage tests.test_faults`, and
   commit `hwfacts/memory_map.json`.

### Where the results go

Every batch's input and results are saved as soon as the batch ends, in
`~/.cache/picosim/discover/chip1/<campaign>-<stage>/<run>/`, before picosim
compares anything. Before a batch is saved, each result must name its own
case (the agent writes the case's id into it); a read-back that went wrong
is refused, and the batch runs again on resume. When a run finishes or
stops, its files and their SHA-256 go in `hwfacts/raw_index.json` and are
copied to `~/picosim-hwfacts-raw/`; `verify-raw` checks both copies.

## What you'll see

Each campaign prints what it is doing, batch by batch:

```
RP2040 through OpenOCD (openocd, SWD)
new run encodings-B1/20261110-191502: 59392 cases in 91 batches
batch 12 case 0xe7fe: …
facts: hwfacts/encodings.json
```

When it finishes, `status` shows it as done with its number of differences
from picosim, and `check` lists them by class (faults, decoder, flags,
memory, timing), each with its first example.

## Safety

These rules are in [`picosim/discover/safety.py`](../picosim/discover/safety.py),
and every planned write passes through them before a batch is uploaded. A
failed check stops the run; it is never just a warning.

- **Never written:** the core voltage regulator, the clocks and PLLs (except
  the frequency counter, which only measures), the power and watchdog
  blocks, SYSCFG (except the input-synchroniser bypass), the flash
  controller and QSPI pads, USB, DMA, PIO, the SWD and SWCLK pads, the pads'
  voltage select, and AIRCR (which can reset the chip).
- **Pins:** nothing is ever made an output, or handed to a peripheral,
  unless it is in `--pins`. GP23, GP24, GP25 and GP29 belong to the Pico W's
  wireless chip and are never written at all.
- **Reads** of registers whose read changes something (FIFOs, the
  divider's quotient, spinlocks, I2C's clear registers…) are skipped, except
  in campaign G, which tests them on purpose.
- **Code:** the cases never jump to an address chosen by chance. Branch
  targets are in a sled of UDF instructions, and the few encodings that
  would jump to the stack are never run.

If something hangs, the runner halts the core, records a lockup if DHCSR
shows one, resets and reloads, restarts OpenOCD, and as a last step asks you
to unplug the target and plug it back in.

If OpenOCD says the target's debug port has stopped answering ("Failed to
connect multidrop") or that the probe itself has gone ("No such device"),
the run stops at once with what to do: after either, OpenOCD answers reads
with zeros rather than errors, so nothing it returns is kept.

## Campaign F and the flash

Campaign F is the only one that writes the target's flash. It runs only
under the guarantee in proposal §7.1:

1. The whole flash is read twice, by two independent paths: OpenOCD over
   SWD, and picotool over USB with the board in BOOTSEL (you hold BOOTSEL
   and plug the target's USB in when asked). The two SHA-256s must match.
2. The backup is stored twice (`~/picosim-flash-backups/` and the cache),
   with a `.uf2` that is decoded back and checked. Each copy is named by
   the flash's unique ID, so it can never be restored onto the other Pico.
3. The probe firmware is written, the measurements run.
4. **Always, even after an error:** the backup is written back, the whole
   flash is read back and its SHA-256 must equal the backup's (both are
   printed side by side), and the board is booted to check its USB port
   appears.

If a session ends before step 4, every other campaign refuses to start until
you run:

```bash
python3 -m picosim.discover restore-flash
```

The `.uf2` backup can also be dragged onto the RPI-RP2 drive in BOOTSEL mode.

## Board sessions

| Session | You do | Campaigns | Board time |
|---|---|---|---|
| α | Wire the probe as for Testing | 0, A, C | ~30 min |
| β | Leave it connected | B (with `--repeat`), D | ~50 min |
| γ | Leave it connected overnight | E (`--hours 8`) | overnight |
| δ | Hold BOOTSEL and plug the target in once; watch for its USB port at the end | F (and G's clock-dependent part) | ~40 min |
| ε | Swap the boards (debugprobe firmware on the other Pico) | 0, A, C, B1 + 10 % of B2–B5, D with `--chip-label chip2`, then `compare-chips` | ~1 h |
| ζ | Wire the probe as for Testing | A's address sweep alone (`memmap --stages sweep`), then E with its address edges (`fuzz --rounds 10`) | ~10 min |

## How picosim is checked

Capture is kept apart from comparison. The chip's raw results are saved
first (`~/.cache/picosim/discover/`, every batch's input and output), and a
replay subset goes into `hwfacts/replay/`. `check` runs each recorded case
in picosim's own core and compares:

- how the case ended (a fault at the instruction, falling through, a branch
  and where it landed, SVC, an endless loop);
- R0–R12, SP, LR and the next PC, and the N, Z, C, V flags;
- every word it changed in the scratch window;
- for timing cases, the cycles against picosim's RP2040 model (`timing.py`).

picosim has the chip's memory map, so a case is replayed at its chip
addresses (the sled, scratch window and stack area are all in SRAM); only a
window picosim does not have, such as the non-striped SRAM alias at
`0x21000000`, is moved to a free part of SRAM. Things picosim cannot model yet
(exception frames, lockups, addresses outside its memory) are reported as
*pending*, never as failures.

Two things are compared only in part, and `report.md` counts them under
"Compared in part":

- **Memory the agent never set.** Before each case the agent sets the slot,
  the sled, the scratch window (when the campaign uses it) and the 32-byte
  frame just below the case's stack pointer. Anything else, such as the
  stack area above that frame, holds whatever an earlier case left there,
  which no replay can know. The replay fills that memory with markers, and
  a register that loads one is not compared. The rest of the case is.
- **Stores into ROM.** The chip ignores them. When a student's program does
  this, picosim stops with a message on purpose, because a store that
  silently does nothing is hard to find. The replay drops the store as the
  chip does, so the rest of what the instruction does (writeback, flags,
  where it ends) is still compared.

`tests/test_hwfacts.py` fails only on a difference that
`hwfacts/known_differences.json` does not explain. Each entry there gives
the measured behaviour, the reason and what is still to decide.

## The stand-in

`--target standin` runs everything against Unicorn (an emulator built from
QEMU), with picosim's own peripheral model and an ARMv6-M exception model
written for it. It shows that the code works end to end; it is not the
chip. Its results go to `~/.cache/picosim/discover/hwfacts-standin/`, never
to `hwfacts/`.

What only the chip can settle, so the stand-in's numbers for these mean
nothing:

- **Timing** is Table 81 (picosim's own model), so D1 and D2 agree with
  picosim by construction. Exception entry and exit cost 15 and 13 cycles,
  guesses until D4 measures them.
- **Code in non-striped SRAM** (0x21000000) cannot run in Unicorn: D1's
  code site S3 reads "not measured".
- **LDM, STM, PUSH and POP** cannot be interrupted part-way in Unicorn: D4's
  "interrupted" scenarios read "completed".
- **Peripherals** are picosim's GPIO model and G's datasheet model of the
  divider, interpolators and spinlocks. G's GPIO differences on the
  stand-in are the things picosim does not model yet.
