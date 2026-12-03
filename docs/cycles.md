# Cycle counts in the multi-cycle teaching machine

picosim executes every instruction as a sequence of clocked FSM states on the
teaching datapath from Chapter 7 of the course text: a single 32-bit bus,
MAR/MDR, IR/IR2, a separate address adder, the ALU and the register file.
Each datapath count below comes from clocking a real encoding through the
simulator core, so this table always matches the simulator. Regenerate the
part of this file above "Component usage" with:

```bash
picosim --cycle-table
```

Every instruction starts with the shared fetch:
`FETCH_ADDR → FETCH_MEMORY → FETCH_IR` (3 cycles). A 32-bit encoding (`BL`,
`DMB`/`DSB`/`ISB`, `MRS`, `MSR`) adds `FETCH2_ADDR → FETCH2_MEMORY →
FETCH2_IR` (3 more): the Fetch column gives 3 or 3 + 3, and Cycles = Fetch +
the states after it.

"Textbook" compares the count with Chapter 7's table: "matches" for the rows
whose count the chapter gives, "new" for sequences this simulator defines in
the same style for instructions the chapter does not cover, and "differs"
where the chapter describes the instruction another way.

"RP2040" is what the real chip takes (the Cortex-M0+, a 2-stage pipeline):
RP2040 datasheet Table 81, except that a load or store to an APB peripheral
(IO_BANK0, PADS_BANK0, RESETS ...) takes the cycles measured on a real RP2040
(load 4, store 5). It assumes zero wait states, so code run from flash is
counted as if every fetch hit the XIP cache. These are the "Pico cycles"
picosim shows; docs/METHODS.md says where each number was checked on a chip.
The two machines are different designs, so the two columns are not
expected to agree.

| Instruction | Cycles | Fetch | States after fetch | Textbook | RP2040 |
| --- | ---: | ---: | --- | --- | --- |
| `ADDS R2, R0, R1` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | matches | 1 |
| `ADDS R2, R0, #5` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | matches | 1 |
| `MOVS R2, #5` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | matches | 1 |
| `CMP R0, #1` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | matches | 1 |
| `LSLS R1, R0, #3` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | matches | 1 |
| `ANDS / ORRS / EORS / MVNS / MULS ...` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | new | 1 |
| `MOV R8, R0 (high register)` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | new | 1 |
| `ADD SP, #8 / SUB SP, #8` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | new | 1 |
| `SXTB / UXTH / REV ...` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_COMMIT | new | 1 |
| `LDR R2, [R0, #4]` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | matches | 2 (1 to the SIO; APB load 4, store 5) |
| `LDRB / LDRH (immediate)` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | matches | 2 (1 to the SIO; APB load 4, store 5) |
| `LDR R2, [R0, R1] / LDRSB / LDRSH` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | new | 2 (1 to the SIO; APB load 4, store 5) |
| `LDR R2, [SP, #4]` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | new | 2 (1 to the SIO; APB load 4, store 5) |
| `STR R2, [R0, #4]` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | matches | 2 (1 to the SIO; APB load 4, store 5) |
| `STRB / STRH (immediate)` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | matches | 2 (1 to the SIO; APB load 4, store 5) |
| `LDR R0, =literal` | 7 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT | matches | 2 (the literal is in memory) |
| `ADR R0, label` | 6 | 3 | DECODE → EVALUATE_ADDRESS → STORE_RESULT | matches | 1 |
| `B label` | 5 | 3 | DECODE → EXECUTE_PC | matches | 2 |
| `B<cond> label` | 5 | 3 | DECODE → EXECUTE_PC | matches | 1 not taken, 2 taken |
| `BX LR` | 6 | 3 | DECODE → FETCH_OPERANDS → EXECUTE_PC | matches | 2 |
| `BLX R3` | 7 | 3 | DECODE → FETCH_OPERANDS → LINK → EXECUTE_PC | new | 2 |
| `BL label` | 9 | 3 + 3 | DECODE → LINK → EXECUTE_PC | matches | 3 |
| `PUSH {R4, LR}` | 10 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT → FETCH_OPERANDS → STORE_RESULT → WRITEBACK | new | 3 |
| `POP {R4, PC}` | 10 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT → FETCH_OPERANDS → EXECUTE_PC → WRITEBACK | new | 5 |
| `STMIA R0!, {R1, R2}` | 10 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT → FETCH_OPERANDS → STORE_RESULT → WRITEBACK | new | 3 |
| `LDMIA R0!, {R1, R2}` | 10 | 3 | DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT → FETCH_OPERANDS → STORE_RESULT → WRITEBACK | new | 3 |
| `SVC #n` | 5 | 3 | DECODE → SVC_CALL | differs: 4 + exception entry | not modelled |
| `BKPT` | 5 | 3 | DECODE → HALT | new | not modelled |
| `NOP / WFI / CPSID i ...` | 4 | 3 | DECODE | new | 1 (WFE, WFI: 2, not counting the wait) |
| `DMB / DSB / ISB` | 7 | 3 + 3 | DECODE | new | 3 |
| `MRS R0, APSR` | 8 | 3 + 3 | DECODE → EXECUTE_COMMIT | new | 3 |
| `MSR APSR, R0` | 8 | 3 + 3 | DECODE → EXECUTE_COMMIT | new | 3 |

Multi-register transfers on the datapath (PUSH, POP, LDM, STM) take
fetch (3) + DECODE + EVALUATE_ADDRESS + 2 per register + 1 WRITEBACK when the
base register is updated. On the RP2040 they take 1 + N cycles for N
registers, and POP with the PC 3 + N (the PC counted in N).

SVC: Chapter 7 gives "4 plus exception entry" (fetch, DECODE, then the
exception-entry states). picosim's FSM runs SVC in one SVC_CALL state: 5
cycles. An SVC from picosim's OS (putchar, getchar) is done right there; any
other SVC makes the SVCall exception pending, and its entry follows as a step
of its own (see Exceptions below). On the RP2040, SVC is an exception: 13
cycles from the start of the SVC to the handler's first instruction, and 13
from the start of the handler's BX LR to the next instruction (measured on one
chip: hwfacts/exceptions.json). picosim's OS calls and BKPTs are left out of a
run's Pico-cycle total and counted separately.

## Exceptions (Stage 4)

An exception is taken at an instruction boundary, never part-way through
one. Its entry is a step of its own (not an instruction) and runs these
states (21 cycles in the teaching machine):

`EXCEPTION_CHECK → EXC_ENTRY_SP → (STACK_reg → STACK_reg_WRITE) × 8 → VECTOR_ADDRESS → VECTOR_READ → LOAD_HANDLER_PC`

The 8 words are R0, R1, R2, R3, R12, LR, the return address and xPSR. A BX
LR (or POP {..., PC}) that puts an EXC_RETURN value in the PC in Handler
mode then adds the return to its own states:

`EXC_RETURN_CHECK → (UNSTACK_reg → UNSTACK_reg_LOAD) × 8 → RESUME` (+18), or, when another
exception is pending and wins, `EXC_RETURN_CHECK → TAIL_CHAIN → VECTOR_ADDRESS → VECTOR_READ → LOAD_HANDLER_PC` (+5).

The RP2040's own times (the live "Pico cycles" count) are the ones measured
on a Pico (Level 5, campaign D4: hwfacts/exceptions.json):

| Event | RP2040 cycles |
| --- | ---: |
| Exception entry: pending to the handler's first instruction | 12 |
| SVC in the program, to the handler's first instruction (SVC + entry) | 13 |
| SysTick: its count reaching 0 to the handler's first instruction | 15 |
| Return: from the start of BX LR to the next instruction, BX included | 13 |
| Tail-chain: from the start of BX LR to the next handler's first instruction | 11 |
| A store that pends an exception (ICSR, NVIC_ISPR, a peripheral): taken after | 2 more |
| CPSIE i with an exception pending: taken after | 1 more |

An SVC inside picosim's OS (putchar, getchar) is not an exception: on a
Pico those calls do not use SVC at all, so picosim does the service at once
and does not time it.

## Component usage (the heat map)

The heat map (Performance ▸ Heat map, `picosim/heat.py`) counts how often each part of the datapath is used. A part is *used* in a clock cycle when that cycle's control signals make it work. These are the rules in `heat.cycle_components`, which match the CPU diagram:

| Component | Used when the cycle has |
|---|---|
| FSM | every cycle |
| IR, IMM / OFFSET (+ IR2 for 32-bit encodings) | DECODE; also `LD.IR` / `LD.IR2` |
| PC | `GatePC`, `PCINC`, `LD.PC` |
| +2 incrementer / PCMUX / CLR THUMB | `PCINC` / `PCMUX=` / `PCMUX=BUS` or `CLR THUMB BIT` |
| ADDR1MUX, ADDR2MUX, address adder | `ADDR1MUX=` / `ADDR2MUX=` (`ADDR1MUX=PC` or `Align` also uses PC / Align(PC,4); an immediate `ADDR2MUX` uses IMM / OFFSET) |
| MAR / MAR +4 | `LD.MAR`, `MEM.EN` or `MAR+4` / `MAR+4` |
| Memory / I-O | `MEM.EN` |
| MDR / LOAD EXT / STORE ALIGN | `LD.MDR`, `R/W=`, `GateMDR` / `GateMDR` / `STORE ALIGN` (or `LD.MDR` with `GateALU`) |
| SR2MUX / ALU A, B latches / ALU | `SR2MUX=IMM` or `SR2=` in FETCH_OPERANDS / `LD.ALUA`, `LD.ALUB` / `ALUK=` outside DECODE |
| Register file / SET THUMB | a read or write port, or `SET THUMB BIT` / `SET THUMB BIT` |
| Flags, COND EVAL | `LD.CC` (writes) / `BranchTaken=` (reads) |
| Bus and its buffers | any `Gate*` signal; each buffer for its own signal |
| Register *n* read | `SR1=Rn`, `SR2=Rn` or `SR=Rn` outside DECODE (once per port); the PC by `GatePC`, `PCINC` or PC-relative addressing |
| Register *n* write | `DR=Rn` with `LD.REG`; SP by `LD.SP`; LR by `LD.LR`; PC by `LD.PC` |
| Flag reads / writes | the flags a condition code tests (`COND=`), and C for ADC/SBC / the flags the ALU operation sets (ADD, SUB, CMP, CMN, NEG, ADC, SBC: NZCV; shifts: NZC; others: NZ) |

Each encoding is clocked once on a scratch core, separately for a taken and a not-taken B<cond>, and multiplied by how often it ran. `tests/test_heat.py` checks that this gives exactly the counts from clocking every example cycle by cycle. The 2-stage pipeline's usage is an estimate built from the RP2040 column above (Table 81, with the measured APB waits): the Cortex-M0+'s control signals are not published, so `heat.py` assigns each of its cycles to datapath blocks by rule (`heat.pipeline_usage`).
