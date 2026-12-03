# Differences from Chapter 7

picosim's datapath follows textbook Chapter 7 (`~/ece-ncssm-26-27/chapter07`).
The rule (D5 in docs/internal/review-findings-2026-11-29.md, confirmed 2026-12-01): match
Chapter 7 when that does not change a cycle count; otherwise keep picosim's
behaviour and list the difference here. Every count in Chapter 7's cycle
table is unchanged (docs/cycles.md).

This list is the source for the guide's "Differences from Ch. 7" page (D6).

## Signals and control

| What | Chapter 7 | picosim | Why |
|---|---|---|---|
| Untaken `B<cond>` | `EXECUTE_PC` asserts `LD.PC`, with `PCMUX` on the sequential PC. | The same: `BranchTaken=0`, `PCMUX=INC`, `LD.PC`. The incrementer adds 0 (`PCINC=+0`), so the PC reloads the address it got during fetch. | Matches (changed 2026-12-01). `PCINC=+0` is the one addition: without it, loading the incrementer's output would step the PC again. |
| `PCINC` values | `+2` per fetched halfword (`+4` in total for `BL`). | `+2` in every fetch (twice for `BL`), and `+0` in an untaken `B<cond>`. | See the row above. |
| Store data path | `DECODE` selects the base (`SR1`) and the store-data register. | `DECODE` selects the base on `SR1`. In `FETCH_OPERANDS`, `SR1` selects the data register, and `ALUK=PASS` sends it to `MDR`. | One read port goes to the base, then to the data. Same 7 cycles. |
| `ALUK=PASS` | The `ALUK` list has `MOV`. The text says "MOV or pass-through". | `PASS` sends input A (the `SR1` read port) to the output: store data, the `BX` / `BLX` target, a write to the PC. `MOV` sends input B. | Store data and branch targets come from `SR1`, not the B side. |
| More `ALUK` values | `ADD SUB AND ORR EOR MVN MOV LSL LSR ASR` | Also `ADC SBC NEG BIC ROR MUL`, the extends (`SXTB` ...) and byte reverses (`REV` ...). | These instructions are not in Chapter 7. Each uses one more ALU function. |
| `CMP`, `CMN`, `TST` | `ALUK=SUB` (`CMP`), with `LD.CC` and no `LD.REG`. | The same: `ALUK=SUB`, `ADD`, `AND`, no `LD.REG`. | Matches (changed in this review). |
| Flags written | `LD.CC` captures the flags the instruction sets. | The same. The text names only the flags written (`NZCV`, `NZC` or `NZ`). | Matches. |
| `SVC` | 4 cycles, then exception-entry states. | 5 cycles: `DECODE`, then one `SVC_CALL` state that runs the OS call. | picosim has no exceptions yet (Stage 4). |
| Multi-register transfers | Not covered. | `PUSH`, `POP`, `LDMIA`, `STMIA`: 2 cycles per register, plus `WRITEBACK` when the base changes. | New sequences in the same style. |

## Blocks on the diagram

| What | Chapter 7 | picosim | Why |
|---|---|---|---|
| ALU input registers | The register file feeds the ALU directly. | `ALU A` and `ALU B` registers load in `FETCH_OPERANDS` (`LD.ALUA`, `LD.ALUB`). The ALU uses them in `EXECUTE_COMMIT`. | They hold the operands between the two cycles that Chapter 7's operate table has. Same 6 cycles. |
| `SP` and `LR` | Their own `GateSP` and `GateLR` onto the bus. | Inside the register file. They are read through `SR1` / `ADDR1MUX=SP` and written by `LD.SP` and `LD.LR`. There is no `GateSP` or `GateLR`. | No instruction here needs `SP` or `LR` on the bus. |
| Register files | Two: `R0`–`R7`, and the higher and special registers. | One file, `R0`–`LR`. The PC is its own register. | Simpler drawing; same reads and writes. |
| `IMMMUX` | Picks `imm8`, `imm3` or `imm5` from `IR`. | One `IMM / OFFSET` block extends and scales the field the instruction uses. | Same values; one block. |
| `ADDR1MUX` | 3 inputs. | 4 inputs: `PC`, `Align(PC,4)`, `SR1`, `SP`. | `SP` as a base for `LDR [SP]`, `PUSH`, `POP`. |
| `ADDR2MUX` | 4 inputs. | 10 inputs: `SR2`, 0, ±4n and the scaled offsets. | Register offsets and multi-register transfers. |
| Flag logic | A `LOGIC` block between the ALU and `N Z C V`. | The ALU makes N, Z, C and V; `LD.CC` loads them. | Same flags; one block fewer. |
| `GateSYS`, `LD.SYS` | Not in Chapter 7. | `MRS` puts a system register on the bus through `GateSYS`; `MSR` loads one with `LD.SYS`. Not drawn on the diagram. | `MRS` and `MSR` are not in Chapter 7. |
| `MAR +4` | Not in Chapter 7. | Steps `MAR` to the next word in `PUSH`, `POP`, `LDMIA`, `STMIA`. | Multi-register transfers. |
