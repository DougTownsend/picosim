# Methods and claims

This page lists every number picosim states about the real RP2040. For each
one it gives the file that supports it, the chip and board, the conditions,
and how many measurements there were (N). It states only what those files
support. A claim whose source could not be found in the repository says
"source not found". Section 4 lists what the model leaves out.

Paths are relative to the repository root. A *fact id* is the `id` of an
entry in a `hwfacts/` JSON file's `facts` list.

## 1. The chip, the board and the tools

| What | Value | Source |
|---|---|---|
| Chip | RP2040, CHIP_ID `0x20002927` (revision 2: RP2040-B2), boot ROM version 3, CPUID `0x410CC601` (Cortex-M0+ r0p1) | `hwfacts/identity.json`: `identity.chip_id`, `identity.chip_revision`, `identity.rom.version`, `identity.cpuid` |
| Board | A Raspberry Pi Pico W, labelled `chip1` in every file | `docs/level5-discovery-proposal.md` ("The target is a Pico W", answered 2026-11-03); `chip_label` in each provenance |
| Probe | A second Pico running Raspberry Pi's debugprobe firmware; OpenOCD 0.12.0; SWD at 5000 kHz | provenance `openocd`, `swd_khz`; `docs/hardware-testing.md` |
| Number of chips | One. Campaign H (chip against chip) has not been run, so nothing here says how much chips vary | `hwfacts/README.md` |
| Clocks during the flashed measurements (campaign F) | clk_sys 125,001 kHz, clk_peri 125,000 kHz, xosc 12,000 kHz (N = 1) | `hwfacts/environment.json`: `environment.clock.*` |
| Recording dates | 2026-11-04 to 2026-11-17 | provenance `date` in each file |
| picosim code that recorded them | Every facts file except `registers.json` was recorded from a working tree with uncommitted changes. The commit alone does not reproduce that code. A clean re-recording is planned | provenance `picosim` (`dirty`, `note`); `hwfacts/README.md` "Provenance notes" |

The agent (the measuring program that runs on the chip) is identified by
its SHA-1 in the provenance's `agent` of every file it measured. In
`environment.json`, `identity.json`, `peripherals/gpio_flashed.json`,
`peripherals/timer.json` and `peripherals/uart.json` that field is null:
campaign 0 (identity) reads through the debugger alone, and campaign F (and
the G cases run inside it) runs flashed firmware rather than the agent, so
there is no agent to name. The raw captures are not in git.
They are kept in `~/.cache/picosim/discover/` and `~/picosim-hwfacts-raw/`,
and `hwfacts/raw_index.json` holds their SHA-256s.
`python3 -m picosim.discover verify-raw` checks them on the computer that
has them. They are not yet archived anywhere public (review item H3).

## 2. Claims

### 2.1 Instruction timing (the "Pico cycles")

| # | Claim | Source | Conditions | N |
|---|---|---|---|---|
| T1 | picosim's per-instruction RP2040 cycles come from RP2040 datasheet Table 81 ("Cortex-M0+ instruction summary"), with the measured APB waits of T3 | `picosim/timing.py` (`pico_row`, `cycles`); the live counter (`timing.install`) uses the same table | Zero wait states. See section 4 | — |
| T2 | Every instruction form campaign D timed took exactly the cycles picosim predicts: 0 differences. That is 92 forms (94 rows less the 2 calibration rows) times their data regions, 230 rows per code site | `hwfacts/timing.json`: `single` (1,856 rows: 232 × 4 sites × 2 alignments, all `value == prediction`); one fact per row at S0/word (`timing.D1.*`) | Code in SRAM at 4 sites (striped SRAM, SRAM4, SRAM5, non-striped SRAM), word and halfword alignment. Data in striped and non-striped SRAM, SRAM4/5, ROM, the stack, APB (`0x40014000`, IO_BANK0), the SIO (`0xD0000004`), the PPB (`0xE000E014`). Timed with SysTick, each form repeated in the timed body (16 times for most forms; 8 for LDM of 1–7 registers and for STM, PUSH and POP of 1–8; once for BX, BLX, MOV pc and LDM of 8 registers; `count` in each row), the calibration subtracted. 2026-11-10 | 5 runs per row; all 5 readings equal in every row |
| T3 | APB loads take 4 cycles and APB stores 5 (Table 81 says 2). picosim adds 2 to an APB load and 3 to an APB store (`APB_LOAD_EXTRA`, `APB_STORE_EXTRA`) | (a) `hwfacts/timing.json`: the `@apb` rows (LDR/LDRH/LDRB/LDRSH/LDRSB 4; STR/STRH/STRB 5) at IO_BANK0. (b) `hwfacts/memory_map.json` `timing`: IO_BANK0 GPIO0_STATUS load 4, PADS_BANK0 GPIO22 load 4, store 5. (c) First found with Testing (`hwtests/b04_io_timing.s`, 2026-10-29: IO_BANK0, PADS_BANK0, RESETS), as `docs/hardware-testing.md` describes. The raw results of that Testing run: source not found in the repository | Measured at IO_BANK0, PADS_BANK0 and (Testing only) RESETS. picosim applies the same waits to every address in `0x40000000`–`0x4FFFFFFF` | (a) 5 runs × 8 site/alignments per form; (b) N in the file's `raw`; (c) 32 accesses per test |
| T4 | SIO loads and stores take 1 cycle | `hwfacts/timing.json` `@sio` rows; `hwfacts/memory_map.json` `timing` (`sio_gpio_in`, `sio_gpio_out_xor`) | as T2 | as T2 |
| T5 | The cycles of two instructions in a row add up: no pair interacts | `hwfacts/timing.json`: `pairs` (1,600 ordered pairs of 40 forms, `additive: true` in every one); fact `timing.D2.pairs_as_predicted` = 1600 | Code in striped SRAM | 1,600 pairs |
| T6 | DMB, DSB, ISB, MRS and MSR take 3 cycles. CPSID, CPSIE, NOP, YIELD and SEV take 1. SEV then WFE takes 3 | `hwfacts/timing.json`: `timing.D3.*` (19 forms) | Code in striped SRAM, word and halfword aligned (each form repeated 16 times) | 5 runs |
| T7 | OpenOCD's polling does not change the timing | `hwfacts/timing.json`: `timing.D5.changed_by_polling` = 0 of 13 forms | | 13 forms |
| T8 | Instruction fetch from SRAM is 1 cycle per fetch in every bank, word or halfword aligned | `hwfacts/memory_map.json` `timing` (`fetch` rows) | | see `raw` |
| T9 | Exceptions: from SVC to the handler's first instruction 13 cycles; PendSV and IRQ26–31 12 cycles from the end of the trigger; return (`BX LR` with EXC_RETURN) 13 cycles. picosim models these (Stage 4); the offsets still to fix are in section 4 | `hwfacts/exceptions.json`: `exceptions.entry.latency_*`, `exceptions.exit.latency_*` | Campaign D4, 2026-11-10. The Arm TRM gives 15 cycles from the interrupt signal; this interval starts later, so the two are not the same measurement | 5 runs per case (`runs_per_case`) |
| T10 | The multiplier takes 1 cycle (MULS) | `hwfacts/timing.json`: `timing.D1.muls_r0_r1_r0.*` | as T2 | as T2 |

### 2.2 Instructions: what they do

| # | Claim | Source | Conditions | N |
|---|---|---|---|---|
| E1 | Of the recorded chip cases that `check` replays, 97,274 match picosim, none differ, and 97,274 were compared in all | `hwfacts/report.md` | 97,623 cases: all of B1 (every 16-bit encoding), a seeded 5 % of B2–B5, and all of D1–D3. These include 35 cases where the chip took a HardFault: picosim stops at the same address with the same registers, flags and Thumb bit (compared since 2026-12-13). Not compared: 1 lockup (the chip records no state, and picosim does not model lockup), 1 pending Stage 2, 1 that loaded memory the agent never set, and 256 skipped. Another 90 are timing calibration (an empty body that sets the baseline), with nothing to compare. 12,293 cases were compared in part (see the report). `tests/test_hwfacts.py` replays them on every test run | 97,274 compared |
| E2 | Older text gave this figure as "97,328 match". That figure counted the 90 calibration cases as matches. The correct figure was 97,238 then (one case differed, E3); with that difference fixed it was 97,239, and 97,274 once the 35 HardFault cases were compared (2026-12-13) | `docs/level5-discovery-plan.md` (the old figure); `hwfacts/report.md` (corrected 2026-11-30) | | |
| E3 | One known difference was recorded: `MRS Rd, MSP` and `MSR MSP, Rn` while Thread mode runs on the PSP (picosim then had one SP). Stage 4 added banked MSP and PSP, and the list is now empty | `hwfacts/known_differences.json` | B5, 2026-11-12 | 20 and 3 cases in the full B5 run |
| E4 | The full B runs had 751,202 cases (B1 59,386; B2 389,584; B3 109,568; B4 60,762; B5 131,902). When each was recorded, picosim differed on B1 40, B3 37, B4 284 and B5 528 cases. Only the 5 % sample of B2–B5 is replayed in the repository, so whether all of those differences have since been fixed has not been checked here | `hwfacts/encodings.json` `stages.*.check` | 2026-11-10 to 2026-11-12 | as listed |
| E5 | Encodings the ARM manual calls UNPREDICTABLE run in picosim as they run on this RP2040 | `hwfacts/encodings.json` and the B1 replay | Only the encodings in B1 and the B5 sample | as E1 |
| E6 | Random programs: 86,000 blocks, 0 differences from picosim | `hwfacts/fuzz.json`: `fuzz.blocks`, `fuzz.differences` | Campaign E, 2026-11-12 | 86,000 blocks |

### 2.3 Memory and I/O

| # | Claim | Source | Conditions | N |
|---|---|---|---|---|
| M1 | The memory map: which addresses work or fault, for the debugger and for the core at 8, 16 and 32 bits | `hwfacts/memory_map.json` (`probes`, `regions`, `holes`, `coverage`) | Campaign A, 2026-11-05. The repeat run disagreed on 44 of 924 core probes, all in the value read, never in whether the access worked (provenance `agreed_note`) | 299 probe addresses; 2 runs |
| M2 | SRAM0–3 are striped by word, and `0x21000000` is the same memory without striping | `hwfacts/memory_map.json` `sram` (`confirmed: true`) | | sample in the file |
| M3 | Data loads and stores take 2 cycles to SRAM (every bank), ROM and the PPB | `hwfacts/memory_map.json` `timing`; `hwfacts/timing.json` | | as T2 |
| M4 | After a pull-up is turned on, GPIO_IN first reads 1 about 54 cycles later. Exactly: 54 cycles from the start of the PADS store to the start of the GPIO_IN load that first sees the new level, with the input synchroniser bypassed. With the synchroniser on (the reset state), 57. A pull-down from high: 72 (bypassed) and 74 (synchroniser on). picosim uses `PULL_RISE_CYCLES = 54`, `PULL_FALL_CYCLES = 72` and `SYNC_CYCLES = 3` (`picosim/gpio.py`) | `hwfacts/peripherals/gpio_flashed.json`: `gpio.bypass` (rise 49, fall 67), `gpio.synchronised` (rise 52, fall 69), each "+ 5" (`store_to_load_cycles`) | GP2, nothing wired to it, on a breadboard. Flashed firmware, clk_sys 125 MHz, 2026-11-17. A pin with more wiring on it takes longer | The file does not record how many repeats were made (the current code makes 3). Delays where the repeats disagreed are listed in `unsteady_d` |
| M5 | The input synchroniser adds 3 cycles to a rise and 2 to a fall (the datasheet says 2). picosim uses 3 for both, so its synchronised fall (75) is 1 cycle later than measured (74) | `hwfacts/peripherals/gpio_flashed.json`: `gpio.synchroniser_cycles_rise` = 3, `gpio.synchroniser_cycles_fall` = 2 | as M4 | as M4 |
| M6 | A pin follows the SIO only after its IO_BANK0 CTRL register selects function 5. Without that write the pad is not driven | `hwfacts/environment.json`: `environment.old_check.funcsel_skipped_undriven` | GP21, flashed firmware | 1 |
| M7 | Reads with side effects that discovery never reads blindly | `hwfacts/read_side_effects.json` | | |
| M8 | 19 peripheral registers differ from the datasheet (SVD) in reset value or writable bits. picosim models 4 of them, IO_BANK0 INTR0–3 (`picosim/gpio.py`), and gives the reset values the chip read (0x11111111, 0x11111111, 0x11111111, 0x00111111), not the SVD's 0. It models none of the other 15 (BUSCTRL BUS_PRIORITY_ACK, I2C0/1 IC_RX_TL, IC_TX_TL, IC_ENABLE, IC_DMA_TDLR, IC_DMA_RDLR, MPU_RNR, MPU_RBAR, MPU_RASR, TIMER DBGPAUSE). So none of the 19 is a difference from picosim | `hwfacts/registers.json`: `registers.differences` (`compared_with`) | Campaign C, 1,180 registers, 2026-11-10 (the one file recorded from a clean commit) | 1 |

### 2.4 Clock, flash and the XIP cache (campaign F, flashed firmware)

| # | Claim | Source | Conditions | N |
|---|---|---|---|---|
| F1 | picosim converts cycles to time at 125 MHz (the Pico SDK default). Measured: clk_sys 125,001 kHz. Against the TIMER, 124.152 cycles per µs, timed on the chip: TIMERAWL read before and after a SysTick-timed loop of about 99 µs (`picosim/discover/cases/flashed.py` `real_time`). The TIMER counts whole microseconds, so this figure is only good to about ±1% | `picosim/timing.py` `PICO_CLOCK_MHZ`; `hwfacts/environment.json`: `environment.clock.clk_sys`, `environment.cycles_per_us` | 2026-11-17 | 1 |
| F2 | Code run from flash is slower when the XIP cache misses. An 8-iteration loop of 16 NOPs in flash took 657 cycles from a flushed cache and 157 the second time. 16 loads from one flash line took 269 cycles from a flushed cache and 34 when cached. Through the no-cache alias (`0x12000000`) they took 833 | `hwfacts/environment.json` `environment.flash_loop`, `environment.xip_cache` | SysTick deltas, measurement overhead included | 1 each |
| F3 | A 64-iteration SRAM loop took 194 cycles in every one of 256 runs: no interference from interrupts was seen | `hwfacts/environment.json` `environment.interference` | | 256 |
| F4 | "Flash code costs about 8× more on a cache miss": source not found. The files give only the ratios in F2, which depend on the access pattern | — | | |

### 2.5 The teaching datapath (not a claim about the chip)

The multi-cycle counts (`docs/cycles.md`, the "Cycles" column, and every
"datapath cycles" value) are the cycles of picosim's teaching datapath.
They come from clocking its FSM (`picosim/cycles.py`), and
`tests/test_cycle_core.py` holds them to its summary table. They are not measurements of the RP2040 and
should never be compared with Pico cycles as if they were.

## 3. Getting the data

* `picosim --trace-json PATH program.s` (optionally with `-n N`) writes one
  JSON Lines file. The first line, `{"type": "header"}`, gives the picosim
  version, `git_commit`, `git_dirty` and `git_diff_sha256` (a SHA-256 of
  `git diff HEAD` when the tree has uncommitted changes), SHA-256s of the
  input and of the linked ELF, and the timing models. Then comes one
  `{"type": "insn"}` line per completed instruction:

  | Field | Meaning |
  |---|---|
  | `seq` | the core's instruction number (1 = first) |
  | `addr`, `region`, `os` | the instruction's address, the memory it is in (`ROM`, `Flash`, `SRAM`, `SRAM (non-striped)`), and whether it is picosim's start-up code |
  | `hw1`, `hw2`, `asm`, `table81_row` | the encoding (`hw2` is null for a 16-bit one), its disassembly, and its Table 81 row |
  | `rp2040_cycles` | Pico cycles (T1), or null for SVC and BKPT |
  | `datapath_cycles` | the teaching datapath's cycles (2.5) |
  | `branched`, `cond_taken` | the PC was redirected / a B<cond> was taken |
  | `reads`, `writes` | data accesses by region, in the header's `data_regions` order: memory (ROM, flash, SRAM), SIO, APB, other AHB |

  The last line, `{"type": "end"}`, gives why the run stopped (`halt`,
  `count`, `exit`, `fault`, `ctrl-c`), the exit code or the fault message,
  and the totals. An instruction that faults, or the SVC that exits, did not
  complete, so it has no `insn` line. The header leaves out the date, so the
  same build gives the same file.
* `python3 -m picosim.discover check` replays the recorded chip cases with
  no board and rewrites `hwfacts/report.md`. From 2026-11-30 the report
  names the picosim commit that replayed it, and the commit that recorded
  each dataset.
* `picosim --cycle-table` (or `python3 -m picosim.sim --cycle-table`) prints
  the generated part of `docs/cycles.md`.

## 4. Limits

* **Flash code is counted as if every fetch hit the XIP cache.** Student
  programs and picosim's OS run from flash (`0x10000000` upward). picosim
  does not model the XIP cache, and a miss costs much more (F2). Every
  Pico-cycle total for code in flash is therefore a **lower bound**. Campaign D's
  exact agreement (T2) is for code in SRAM. The GUI labels flash totals as
  lower bounds (review item H4).
* **Two cores, no DMA or PIO.** Both cores run, with SIO FIFOs, spinlocks,
  WFE/SEV and bus contention per SRAM bank as measured on the chip
  (`picosim/arbiter.py`, `hwfacts/dual_core.json`). DMA, PIO and XIP cache
  contention are not simulated (not measured). Dual-core Testing has been
  checked only against the stand-in, not the chip.
* **Exceptions and peripherals.** Exceptions, SysTick, NVIC, SCB, TIMER and
  UART0 are simulated. Only picosim's own OS calls (putchar/getchar) and
  BKPT are untimed host calls; a run's total leaves them out and counts them
  separately (`rp2040_untimed`). Student `svc #0`/`#1` are SVCall exceptions.
  Known measured offsets, not yet fixed: the TIMER alarm interrupt arrives
  about 6-7 cycles early, a GPIO edge interrupt 2 early, and WFI wakes 1
  cycle fast (`hwfacts/environment.json`).
* **Narrow and unmeasured accesses.** A byte or halfword access to GPIO,
  IO_BANK0, PADS, RESETS or SIO registers stops with "Not simulated"
  (unmeasured on the chip). Narrow writes to TIMER, UART and BUSCTRL copy
  the value into every byte lane (RP2040 datasheet 2.1.4). SCR.SLEEPONEXIT
  stops with "Not simulated". WFI and WFE wake only on an exception that
  would preempt (ARMv6-M). UART TX holds 1 character with LCR_H.FEN=0 and
  32 with FEN=1 (32 measured). IRQ 13 and SIO_IRQ_PROCn are per core.
* **APB waits are generalised.** They were measured at IO_BANK0, PADS_BANK0
  and RESETS and are applied to every APB peripheral.
* **One chip and one board.** There is no chip-to-chip spread (campaign H
  not run). Pull timing depends on what is wired to the pin (M4).
* **The clock is 125 MHz.** Times in microseconds assume the SDK's default
  clock.
* **The pipeline views are models.** The cycle in which the real
  Cortex-M0+ fetches an instruction is not published. Pipeline occupancy
  and the 2-stage heat map assign Table 81's cycles to stages and blocks by
  rule (`timing.schedule`, `heat.pipeline_usage`). The 3-stage pipeline is
  a teaching machine.
* **Provenance gaps.** The facts files come from working trees with
  uncommitted changes, so their commits alone do not reproduce the code.
  The report's own replay commit is unknown before 2026-11-30.
  `hwfacts/README.md` lists these gaps. A clean re-recording waits for a
  clean commit and the board.
* **Replay sample.** The repository replays all of B1 and D but only a 5 %
  sample of B2–B5 (E4).
* **Security of the GUI connection.** That connection is private to the GUI picosim started. The launcher makes a new secret for each run and hands it to the GUI in the environment (`PICOSIM_TOKEN`), never on a command line other users can read. The backend serves nothing until a connection sends it, then stops listening. It accepts only its own list of commands, with their argument types checked, grouped into simulator, file and hardware commands, and it drops a GUI that stops reading. Running the project from the Godot editor works the same way: the GUI starts the backend and makes the secret itself.
* **Facts about picosim inside `hwfacts/`** (the `picosim.*` facts) describe
  picosim as it was when they were recorded. Some are out of date: the
  `picosim.*` entries in `hwfacts/peripherals/gpio_flashed.json` say the
  GPIO synchroniser and pull rise time are not modelled (they are now), and
  those in `timer.json` and `uart.json` say "not modelled" (both are now).
