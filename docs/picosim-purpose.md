# What picosim is for: review criteria

Use this page to judge picosim. A finding counts if it helps picosim do the job described here. A finding that would turn picosim into a different product is out of scope, however reasonable it is in general.

## What picosim is

picosim is a teaching simulator for the Raspberry Pi Pico's RP2040 chip (Cortex-M0+, ARMv6-M). Its whole point is to show how software actually interacts with the processor, and to make visible the changes it causes inside it. Students write ARM assembly (or C, shown as the assembly it compiles to), step through it and see what the processor does: registers, flags, memory, pins and, at higher levels, the datapath and the pipeline inside the CPU. The same `.s` file then runs on a real Pico.

It is also a research project, and it will be published as a paper and a poster. The research question is whether a game engine, here Godot, can be the front end of a **strong and reliable visualization simulator that teaches clearly**:

- **Strong:** it handles the whole workload (a fast CPU core, live diagrams, animation, many linked views) with room to spare, so the same approach could carry other projects.
- **Reliable:** what it simulates matches the real chip, and what it draws matches what it simulates. Both are checked by tests and recorded evidence, not assumed.
- **Teaches clearly:** it follows stated teaching principles (below), and the tool is checked against them.

The wider claim is that with AI-assisted development, building across very different tools (a game engine, Python, C++, ARM assembly) is now practical for one developer, and that it makes sense. Godot is the first example of this, not the only possible choice. The paper should show what a game engine makes possible or much easier, not argue that nothing else could work.

It has three jobs, all of which must hold:

1. **Teach accurately.** Students will use it, on its own, without any other course material. A wrong number or a wrong picture teaches something false.
2. **Behave like the real RP2040.** It should match the chip as closely as possible. Where it differs, it says so. "Level 5" is the ongoing work of measuring a real Pico and making picosim match it.
3. **Stand up as research.** The repository is public and the paper will point to it, so researchers will read the code, the measurements and the claims. Everything published must survive expert scrutiny.

**No students yet.** picosim will not be used with any student until it is complete. There is no approval for a classroom study (IRB), so the paper must not claim that picosim is "easier to understand" or that students learn more with it. It can claim what it was designed to do and what was checked: the teaching principles below, and the tests that show the tool follows them.

## Who uses it

| Who | Levels | What they need |
|---|---|---|
| High school students who are new to programming | 1–2 | A first program working in minutes, plain language, and nothing shown that has not been taught yet |
| University-level students | 3–4 | The multi-cycle datapath, cycle-by-cycle control signals, the 2-stage pipeline, performance, told concisely |
| Teachers | all | Examples with checked challenges, a guide written as a course reference, settings for classroom machines |
| The developer, verifying fidelity | Level 5 | Recorded chip measurements, replay against the simulator, the Testing window against a real board |
| Researchers and educators reading the paper or poster | — | Claims they can trust and check: methods, evidence, limits and a way to reproduce the results |

Students come first in what the tool shows. Researchers come with the paper: anything published, measured or claimed has to meet this standard:

- **Certain.** Every claim about the chip is backed by recorded evidence. The claim says what was measured, on which board, under which conditions, and how many samples. A claim with no evidence behind it is labelled as unmeasured. The same holds for claims about the tool itself (performance, platforms, what was checked): each says on what machine, which version, and how it was measured.
- **Reproducible.** Someone with the repository and no board can replay the recorded measurements and the tool's own checks and get the same numbers. Someone with a Pico can run the same campaigns. Datasets carry checksums, run IDs and the picosim version.
- **Honest about limits.** It names one board (until a second is measured), the stand-in versus the chip, model assumptions, coverage (what was compared, skipped or left pending), known differences, and that no learning study has been run.
- **Professional.** Documentation, reports and exports are clear, consistent and correct enough to cite. Terminology matches the ARM Architecture Reference Manual and the RP2040 datasheet.
- **Open about AI.** The paper says how AI was used to build picosim, because that is part of what it argues.

picosim is still not built as a service for researchers. It has no hosted results, no accounts and no multi-user features. The repository and its documents are how the work is shared.

## How it teaches

These principles are the "teaches clearly" part of the research. A change must keep them, and they should be checkable.

- **Hold the learner's hand.** Nothing appears before it has been taught. A term, an abbreviation, a panel or a number that the student has not met yet is either explained where it appears or not shown at that level.
- **Cumulative and incremental.** Each level builds on the ones before it and adds a small, clear step. Nothing a level teaches contradicts what an earlier level said.
- **Concise once learned.** Later levels may assume what earlier levels taught. Abbreviations and facts already taught can be used without re-explaining them, so experienced students spend their time on new material instead of rereading old explanations.
- **One voice per fact.** The same step is not told in several places in different words. (Planned: Explain owns the description of a step, decision G1-a.)
- **Show what is used.** Panels the program does not use stay out of the way until it uses them. (Planned: decision G3-a.)

## The parts, in order of importance

1. **The graphical simulator (Godot 4 GUI, `gui/`)** is the main product. Students use it, and the levels, the guide, Explain this step, the walkthrough, the Memory tab and the Pico board drawing are all here.
2. **The Python backend (`picosim/`) and the C++ core (`picosim/picosim_core.cpp`)** do the simulating. The core must be correct and fast.
3. **The terminal simulator (`picosim file.s`)** is a supported second way in. It is useful without Godot, in scripts and for quick checks. It does not replace the GUI.
4. **Testing and Level 5 discovery (`picosim/hwtest/`, `picosim/discover/`, `hwfacts/`)** are developer tools. They measure the real chip and keep picosim honest.

## What it must do

- **Run real Pico programs unchanged.** A student's `.s` file (with `main:`, `putchar`, `getchar` and GPIO through SIO, IO_BANK0, PADS_BANK0 and RESETS) assembles for picosim and for the Pico from the same source.
- **Use the RP2040's real memory map.** Ordinary programs never use address offsets that exist only in picosim.
  - The OS is in the first 256 bytes of flash at `0x10000000`.
  - Programs start at `0x10000100`.
  - Data and the stack are in SRAM at `0x20000000`, and SP starts at `0x20042000`.
  - The non-striped SRAM view at `0x21000000` is also simulated.
- **Execute instructions exactly as the chip does.** That covers results, flags, faults, UNPREDICTABLE encodings and timing. Recorded chip data decides what is correct, not the ARM manual's general rules.
- **Stop with a teachable explanation** whenever it stops. Each stop says what happened, at which instruction and address, why, and what to try. Each stop also says what it means on a real Pico: a HardFault there too, a picosim limit (the access works on the Pico), or a teaching stop (the Pico would carry on).
- **Grow with the student through levels.** Each level shows only what that level and the levels before it have taught. Moving between levels changes what is visible. It must not change what the program does.
- **Explain, don't just show.** Explain this step, the guide, the walkthrough and fault messages use the real values from the student's program.
- **Check challenges.** `@ Challenge` / `@ Expect` lines in an example are checked when the program finishes, and the result is shown in the GUI and with `check` at the terminal.
- **Show the chip's timing at Levels 3–4, and label it.** It must be clear which numbers are the teaching datapath's cycles, which are the RP2040's (datasheet Table 81, as measured), and which are host speed.
- **Work in a classroom.** It must handle read-only lesson folders, shared machines, no editor, and no Godot at the terminal.
- **Run on macOS, Windows and Linux, for any user.** A student with no terminal experience should be able to start it. Each platform needs recorded evidence that it works.
- **Stay light.** Laptops run on battery in class, so the GUI redraws only when something changes.

## Principles a change must keep

- **Fidelity wins.** If picosim and the RP2040 disagree, picosim is wrong unless the difference is documented and justified. "This might confuse students" is not a reason to differ from the chip. Explain the behaviour in the guide instead.
- **Accuracy of claims.** Any number or statement about the chip must say what was measured, on what, and under which conditions. Stand-in (emulator) results are never presented as chip measurements.
- **One source for teaching facts.** Cycle counts, addresses and similar facts come from code (`cycles.py`, `memmap.py`), so the guide, README and examples stay consistent. Don't repeat them by hand.
- **Self-contained.** picosim doesn't depend on any outside textbook or course. Everything it teaches is explained inside picosim (the guide, Explain this step, the cards). The author's background notes (`~/ece-ncssm-26-27`) are not a course text and are never cited to students.
- **Gate diagrams, not code.** Show what the CPU's blocks are made of with live gate diagrams and truth tables, not source code.
- **C is shown as what it compiles to.** C is welcome, but never as a black box: a C program is always shown next to the assembly the compiler made from it, and that assembly is what runs on the datapath.
- **Real addresses.** Addresses are the RP2040's own (`0x2000xxxx` for SRAM, `0x1000xxxx` for flash).
- **Plain language at Levels 1–2.** Use short sentences, define terms, and keep jargon out of messages a beginner sees. At Levels 3–4, be concise and use the terms already taught.
- **What is drawn is what is simulated.** Every value, highlight and counter on screen comes from the simulator's state for that step. A panel never shows a stale or made-up value.
- **Examples are course material.** Changing an example's behaviour, line numbers or output can break the guide and its walkthroughs. Flag such changes; don't make them silently.
- **Never risk the board.** Anything that writes to a real Pico (flash, SWD) is explicit, guarded and reversible.
- **Secure in proportion.** picosim runs on students' own computers, so it should not open them up to anything. The rules, in proportion to the risk:
  - **A private GUI connection.** The GUI talks to its Python backend over a local connection. Only the GUI that picosim launched should be able to use it. Use a per-launch secret passed privately to the GUI, or a channel the operating system protects. The backend checks this before it shows any state or accepts any command.
  - **Checked commands.** The backend accepts only known commands, with typed and checked arguments, size limits on messages, and timeouts. A stalled or malformed client cannot hang it or crash it.
  - **Separate permissions.** File access (open, export) and hardware access (flash, debug probe) stay separate abilities. Hardware actions always need an explicit action by the user.
  - **Builds and files.** Builds run with time limits, in a private build folder. Exports don't leak local paths.

  This matters, but it ranks after correct teaching and fidelity. A security improvement should not make picosim harder to use in class.

## Not goals (don't recommend these)

- A terminal-first redesign, or treating the GUI as optional.
- Hosted or multi-user services, accounts, a shared submission or grading server, or sandboxing untrusted submissions.
- A classroom or learning-gains study before picosim is complete and approved for one.
- Hosted publishing infrastructure for research results (a results website or database), or features for outside researchers beyond clear, reproducible documents and data in the repository.
- An AI chatbot inside picosim. One was built, judged to give poor answers, and removed.
- Support for the RP2350 (Pico 2). picosim is RP2040-only, and a guard against Pico 2 programs is planned.

## Known and accepted for now

Don't report these as new findings. Do report it if one of them is wrong or badly explained.

- **Planned stages (not missing features):**
  - Stage 3: "Inside this block" gate views, the encoding view, more `@ Expect` forms and examples with `@ Topics` lines (replacing the old `@ Chapter` lines, planned).
  - Stage 4: TIMER, SysTick, NVIC and exceptions, UART, and the Pico 2 guard.
  - Stage 5: the second core (dual core).
- **Peripherals not simulated yet.** An access to one stops with "Not simulated", a picosim limit.
- **Recorded differences from the chip** are listed in `hwfacts/known_differences.json`, currently MSP/PSP (Stage 4).
- **Timing model assumptions.** The model assumes XIP cache hits and gives no fixed timing for SVC/BKPT (`picosim/timing.py`). See `docs/hardware-testing.md` for what Testing cannot see.
- **Start-up code.** picosim starts in its own start-up code (`_start`), as a Pico does. That is intended. Students skip it with Skip to main in the GUI, or `b main` then `r` at the terminal.

## What useful feedback looks like

Each finding should have:

- **Where:** a file and line, or the exact GUI path (level, panel, button).
- **Who it affects:** which audience or level.
- **What happens, step by step:** something someone else can reproduce, with expected and actual results. For a fidelity finding, give the chip evidence: a `hwfacts/` fact, a datasheet section, or a measurement.
- **Why it matters for teaching or fidelity:** in one sentence.
- **How serious it is,** from most to least:
  1. Wrong behaviour versus the chip, a crash or lost work, or a claim about the chip that the evidence does not support.
  2. Something a student can't get past, or a realistic security exposure on a student's computer.
  3. Confusing wording, missing provenance or methods detail in published material, or security hardening with no realistic exploit.
  4. Polish.
- **A smallest fix that fits these principles.** If the fix would change an example, the addresses or the level design, say so.

Put proposals that don't serve the purpose above in a separate "outside the current purpose" list, or leave them out.

## How to check picosim

Work in a scratch copy and never connect to a real board.

```sh
python3 -m pip install -e .
PYTHONPATH=tests python3 -B -m unittest discover tests          # about 10–20 min
python3 -B -m picosim.discover check --report /tmp/replay.md --json /tmp/replay.json
picosim -q --run examples/01_hello.s                              # prints Hi!
```

- The replay must report 0 new differences. Exit codes: 0 pass, 1 new difference, 3 nothing compared.
- Without `--report`, the replay rewrites `hwfacts/report.md`.
- The GUI flows run headless in `tests/test_gui_flows.py` (needs Godot 4).

Read these first:

- `README.md`
- `docs/level5-discovery.md`
- `docs/hardware-testing.md`
- the guide in the GUI (F1), written as the course reference
