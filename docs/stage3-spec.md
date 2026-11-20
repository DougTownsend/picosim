# Stage 3 spec: inside the blocks

Status: built, 2026-11-19, on branch `stage3-inside`. Inside views for all 18 blocks in the table below (the muxes including ADDR2MUX, the address adder, the ALU with its flags, the bus and its five Gate buffers, PC/IR/IR2/MAR/MDR, the register file), with clickable "what if" truth-table rows; the encoding view; the new `@ Expect` forms; `@ Chapter:` lines and two new examples; `@ Stretch:` goals. The pieces are `picosim/inside.py`, `picosim/encoding.py`, the backend's `inside` command, `gui/scripts/inside_view.gd`, `gui/scripts/encoding_text.gd` and the Inside toggle on the diagram's cards. `tests/test_inside.py` checks every block against the datapath at every bit, and `tests/gui/edu_flows.gd` runs the views in the GUI. Reviewed in Dark and Light at Level 3; the layout fixes from that review (wide muxes, register and full-adder labels) still want one more look on screen.

Stage 3 makes the Level 3 CPU diagram teach what its blocks are made of. A student clicks a mux, the adder or the ALU and sees the gates inside it, with the values from the current cycle running through them and the active row of its truth table lit. It also adds an encoding view, more challenge checks, and examples tied to textbook chapters.

## Why

The textbook's Chapter 3 states its goal as "recognize every box that will appear in the datapath diagram and know what it does". It builds decoders, muxes, the adder and the ALU out of gates. In Chapter 7 the same boxes become the datapath. Today picosim's diagram shows each box as a labelled rectangle with an info card in prose. Stage 3 closes that gap: the Chapter 3 picture of a block and the Chapter 7 block it becomes are the same thing on screen, with real values from the student's own program.

## Rules (from the roadmap, 2026-10-25)

- **Gate diagrams and truth tables, never code.** The textbook has no HDL and its spec rules out C. The old `--dev` Python view was removed for this reason.
- **Textbook Ch. 3 style.** Use the same gate symbols, the same names (`SR2MUX`, `ADDR1MUX`, `ADDR2MUX`, `PCMUX`, `GatePC`...) and the same formulas. For example, a 2-to-1 mux is `output = (NOT select AND input0) OR (select AND input1)`.
- **Live and exact.** Every value shown comes from the cycle the student is on, read from `picosim/components.py` and `datapath_model.py`. Those files are already proven equal to the C++ core cycle by cycle (`tests/test_datapath_model.py`). A drawing must never disagree with the machine.
- **Level 3 and up.** The views open from the Level 3 diagram, the same place the info cards open today. Levels 1–2 are unchanged.
- **One bit, then 32.** The textbook says "a 32-bit mux is 32 copies of this selection circuit". A view draws one bit slice with live values, says that the block is 32 copies, and lets the student choose which bit to look at.

## The views, in build order

| # | Block | What the view shows | Textbook |
|---|---|---|---|
| 1 | **2:1 mux** (`SR2MUX`, `ADDR1MUX` and the other two-input muxes) | NOT, 2 AND, 1 OR for one bit; select and both inputs live; the selected path highlighted; 3-input truth table with the current row lit | Ch. 3 Multiplexer |
| 2 | **Wider muxes** (`PCMUX`, `ADDR2MUX`) | A decoder on the select lines feeding AND gates into an OR; the decoder shown as its own small truth table | Ch. 3 Decoder, Multiplexer |
| 3 | **Full adder and the adder** (the address adder) | One full adder (2 XOR, 2 AND, 1 OR) with live a, b, carry-in, sum, carry-out; the ripple chain as a row of boxes with live carries, the chosen bit expanded | Ch. 3 Adders |
| 4 | **Adder/subtractor** (inside the ALU) | The adder plus XOR on B and carry-in = 1 for subtract; links to two's complement (Ch. 2) | Ch. 3 Adder/subtractor |
| 5 | **ALU** | Adder/subtractor plus AND, OR, XOR... units feeding an output mux selected by the ALU operation; N, Z, C, V generation as gates (Z as a 32-input NOR, V from the sign bits) | Ch. 3 The ALU |
| 6 | **Tri-state gates and the bus** | A tri-state buffer per gate (`GatePC`, `GateALU`...): enable and data live; why only one gate may drive the bus | Ch. 3 Shared buses and tri-state gates |
| 7 | **Register and D flip-flop** (`PC`, `IR`, `MAR`, `MDR`...) | One D flip-flop per bit with a shared load enable; "captures at the next clock edge" tied to the cycle stepping | Ch. 3 Latches and flip-flops, Registers |
| 8 | **Register file** | A decoder on DR plus registers plus two read muxes (SR1, SR2), with the selected registers lit | Ch. 3 The register file |

Views 1 and 3 set the pattern. Once they work, the rest reuse the same drawing and data code. The control FSM already has the "FSM states" guide page, so it gets a link from the views rather than a gate view.

## How a view works

- **Opening it.** Click a block on the Level 3 diagram. Its info card (`gui/scripts/component_info.gd`) gets an **Inside: show the gates ▸** toggle under today's text. The gates open below the text in the same card (the text stays, in a short scrolling strip), and the toggle stays on as the student clicks from block to block. The card also says "Chapter 3: <section>".
- **Live values.** The view shows the cycle the diagram shows. Step cycle, Step back and Go here update it. While Run is on it is not redrawn, as with Explain.
- **What it draws.**
  - Gates use the textbook's symbols. Wires carrying 1 and 0 differ in colour and in line style, so the difference doesn't depend on colour alone.
  - The path that decides the output is highlighted.
  - The 32-bit values in and out are shown in hex beside the slice.
  - A bit selector picks the slice. It defaults to the lowest bit that differs between the inputs, where the choice is visible.
- **The truth table.**
  - The full table is shown when it is at most 16 rows.
  - For the full adder it has 8 rows. For a mux it has 8 rows, or 4 with the "don't care" rows folded.
  - The current row is lit, and clicking a row sets the slice's inputs to that row as a "what if" without changing the machine.
- **Where the data comes from.** A new backend command, `inside`, takes `{block, bit}` and returns the gate-level values for the current cycle. They are computed in Python from `components.py`'s inputs and outputs, with a small gate model per block in a new `picosim/inside.py`. The GUI never computes logic itself. Each gate model has a test proving that its output, at every bit, equals the block's output from `components.py` for every cycle of the example programs, just as `test_datapath_model.py` does for the datapath.

## Also in Stage 3

1. **Encoding view (Ch. 6).**
   - In the Explain panel's More detail and in the walkthrough, the current instruction's 16 (or 32) bits are shown as coloured fields with names and values.
   - Example: `0001110 imm3 Rn Rd` for `adds r0, r2, #1`, with each field linked to where the decoder uses it (Rd → DR).
   - The data comes from the existing decode tables, so it can't drift.
2. **More `@ Expect` forms.**
   - `mem32[label]` is done (2026-11-18).
   - Add `flags NZCV = 0110` and `mem8`/`mem16`. Add `steps <= N` or `cycles <= N` for "make it faster" challenges, stating which count is used (the Level 1 visible-step count, or the teaching cycles).
   - Each form gets tests in `tests/` and a line in the guide.
3. **Examples mapped to chapters.**
   - Each example header gets an `@ Chapter:` line, for example `01_hello.s` → Ch. 5 and Ch. 9, and `03_count_loop.s` → Ch. 10.
   - The welcome page and the Examples menu show it, and the guide lists examples by chapter.
   - Add one example where the textbook has none yet. Proposal: a Ch. 3 "watch the ALU" example, a few `adds`/`subs`/`ands` lines chosen to show carry and overflow, with an `@ Expect` on the flags.

## Done when

- At Level 3 a student can open Inside on every block in the table above. Every value shown matches the machine on every cycle of every example, as the new tests prove.
- The views use the textbook's names and formulas. Each view says which Chapter 3 section it belongs to, and the guide's Level 3 path links to them.
- The encoding view shows the fields of every instruction the examples use, and every field is linked.
- The new `@ Expect` forms work in the GUI and with `check` at the terminal.
- Every example has a chapter, and the welcome page shows it.
- Screenshots at Level 3 in Dark and Light look right. GUI flows are covered in `tests/test_gui_flows.py`. The full suite passes.

## Not in Stage 3

- No HDL, no code views, no transistor-level drawings beyond the textbook's brief CMOS figure (not drawn live).
- No change to the datapath, its cycle counts or the FSM. Stage 3 only shows what is already there.
- No new peripherals (Stage 4) or second core (Stage 5).

## Schedule

These dates are estimates, from the weekly plan.

| Week | Work |
|---|---|
| Nov 18–22 | This spec; `picosim/inside.py` and the `inside` command; view 1 (2:1 mux) end to end with tests |
| Nov 23–29 (Thanksgiving, light) | Views 2–3 (wider muxes, full adder and ripple adder) |
| Nov 30 – Dec 6 | Views 4–8 (adder/subtractor, ALU, tri-state, register, register file); encoding view; `@ Expect` forms; chapter mapping |

## Decisions (2026-11-19)

The open questions were answered by the user, then each answer was graded by independent reviewers (keep / modify / replace) before it was built.

1. **Inside placement:** a toggle in the card, not a tab and not a replacement for the text (kept).
2. **What-if rows:** yes, with rules: a banner in words ("WHAT IF: … not what the CPU holds"), this cycle's 32-bit values greyed and labelled, the live row still marked ◀ now, Back to now, and a return to live values on any step, bit or block change. A hand-set carry-in that breaks the ripple chain says so; the ALU's b′ is labelled as b after the XOR; a wider mux's row changes only the select code. The backend computes every what-if (`inside` command, `what_if: row`); the GUI computes nothing.
3. **Chapters:** proposed by Claude, corrected after review (01_hello → Ch. 5, 06_echo drops Ch. 12, new "watch the ALU" example is Ch. 2 at Level 1–2, plus a new Ch. 8 "bytes and words" example).
4. **Optimization:** `@ Stretch:` lines (several allowed, as tiers), scored only after every Expect passes and the program halts normally; counts are the student's own code only (never the OS); `instructions`, `size` (pairs with instructions so unrolling loses), `datapath cycles` (Level 3) and `Pico cycles` (Level 4+), never a bare `cycles`; programs that read input are not scored.
5. **Register field names:** the ARM manual's per-instruction names (CMP Rn,Rm; MVNS Rd,Rm; ANDS Rdn,Rm …), unchanged. (The textbook's Ch. 6 table differs; the textbook repo is not edited from here.)
6. **Encoding at Level 2:** fields shown under More detail, with a one-line gloss of opcode / field / imm; the "→ block" lines from Level 3.
7. **Encoding in the walkthrough:** one line above the cycles, `IR = 0x1842 = ADDS Rd, Rn, Rm   Encoding ▸`, which opens the fields in place (the choice is remembered). At Level 4 (Cortex-M0+ pipeline) the "→ block" lines are left out, since those blocks are not on the pipeline diagram.
8. **Flags checks:** "the flags when the program finishes" stays; challenges put `movs r0, #0` before the final flag-setting instruction. An `at <label>` form waits until a real example needs it.
