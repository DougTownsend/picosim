"""
Per-instruction cycle table for the multi-cycle teaching datapath, with the
RP2040's own cycles beside it.

Each row is produced by clocking a real encoding through the C++ core with
step_cycle(), so the datapath counts always match the simulator; the RP2040
column comes from timing.pico_row (datasheet Table 81, with the APB waits
measured on a real chip), the same rule the live Pico-cycle counter uses.
`picosim --cycle-table` prints the Markdown; docs/cycles.md is that output
followed by the hand-written heat-map section (tests/test_review_research.py
checks that the two agree).
"""

from .memmap import scratch_core

# (instruction, hw1, hw2): one encoding that stands for each row of the table
EXAMPLES = [
    ("ADDS R2, R0, R1",          0x1842, 0),
    ("ADDS R2, R0, #5",          0x1D42, 0),
    ("MOVS R2, #5",              0x2205, 0),
    ("CMP R0, #1",               0x2801, 0),
    ("LSLS R1, R0, #3",          0x00C1, 0),
    ("ANDS / ORRS / EORS / MVNS / MULS ...", 0x4008, 0),
    ("MOV R8, R0 (high register)", 0x4680, 0),
    ("ADD SP, #8 / SUB SP, #8",  0xB002, 0),
    ("SXTB / UXTH / REV ...",    0xB240, 0),
    ("LDR R2, [R0, #4]",         0x6842, 0),
    ("LDRB / LDRH (immediate)",  0x7842, 0),
    ("LDR R2, [R0, R1] / LDRSB / LDRSH", 0x5842, 0),
    ("LDR R2, [SP, #4]",         0x9A01, 0),
    ("STR R2, [R0, #4]",         0x6042, 0),
    ("STRB / STRH (immediate)",  0x7042, 0),
    ("LDR R0, =literal",         0x4801, 0),
    ("ADR R0, label",            0xA001, 0),
    ("B label",                  0xE000, 0),
    ("B<cond> label",            0xD000, 0),
    ("BX LR",                    0x4770, 0),
    ("BLX R3",                   0x4798, 0),
    ("BL label",                 0xF000, 0xF800),
    ("PUSH {R4, LR}",            0xB510, 0),
    ("POP {R4, PC}",             0xBD10, 0),
    ("STMIA R0!, {R1, R2}",      0xC006, 0),
    ("LDMIA R0!, {R1, R2}",      0xC806, 0),
    ("SVC #n",                   0xDF02, 0),
    ("BKPT",                     0xBE00, 0),
    ("NOP / WFI / CPSID i ...",  0xBF00, 0),
    ("DMB / DSB / ISB",          0xF3BF, 0x8F5F),
    ("MRS R0, APSR",             0xF3EF, 0x8000),
    ("MSR APSR, R0",             0xF380, 0x8800),
]


def trace(hw1, hw2=0):
    """Clock one instruction on a scratch core; return the list of state names."""
    c = scratch_core(hw1, hw2)     # in SRAM; only the states matter
    states = []
    while True:
        info = c.step_cycle()
        states.append(info['state'])
        if info['last']:
            return states


def _compress(states):
    out, i = [], 0
    while i < len(states):
        j = i
        while j < len(states) and states[j] == states[i]:
            j += 1
        out.append(states[i] + (f" x{j - i}" if j - i > 1 else ""))
        i = j
    return out


def rows():
    for name, hw1, hw2 in EXAMPLES:
        st = trace(hw1, hw2)
        yield name, len(st), st


def fetch_cycles(states):
    """3 for a 16-bit encoding, 6 when the FSM also fetched a second halfword."""
    return 6 if len(states) > 3 and states[3] == 'FETCH2_ADDR' else 3


# Rows that stand for several instructions, or whose form fixes where the
# data goes, where the encoding the row clocks does not tell the whole story.
RP2040_NOTES = {
    "NOP / WFI / CPSID i ...": "1 (WFE, WFI: 2, not counting the wait)",
    "LDR R0, =literal": "2 (the literal is in memory)",
    "SVC #n": ("13 to the handler's first instruction, counted as the SVCall entry (measured); "
               "an OS call (putchar, getchar) is not counted"),
}


def rp2040(hw1, hw2=0):
    """The RP2040 (Cortex-M0+) cycles of an encoding, as the table prints them."""
    from . import timing
    group, row, rule, n, pc_write = timing.pico_row(hw1, hw2)
    if rule == 'fixed':
        return str(n)
    if rule == 'mul':
        return "1"
    if rule == 'bcond':
        return "1 not taken, 2 taken"
    if rule == 'ldst':
        return (f"2 (1 to the SIO; APB load {2 + timing.APB_LOAD_EXTRA}, "
                f"store {2 + timing.APB_STORE_EXTRA})")
    return "not modelled"


INTRO = """\
# Cycle counts in the multi-cycle teaching datapath

picosim executes every instruction as a sequence of clocked FSM states on its
multi-cycle teaching datapath: a single 32-bit bus,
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

"RP2040" is what the real chip takes (the Cortex-M0+, a 2-stage pipeline):
RP2040 datasheet Table 81, except that a load or store to an APB peripheral
(IO_BANK0, PADS_BANK0, RESETS ...) takes the cycles measured on a real RP2040
(load 4, store 5). It assumes zero wait states, so code run from flash is
counted as if every fetch hit the XIP cache. These are the "Pico cycles"
picosim shows; docs/METHODS.md says where each number was checked on a chip.
The two machines are different designs, so the two columns are not
expected to agree.
"""

NOTES = """\
Multi-register transfers on the datapath (PUSH, POP, LDM, STM) take
fetch (3) + DECODE + EVALUATE_ADDRESS + 2 per register + 1 WRITEBACK when the
base register is updated. On the RP2040 they take 1 + N cycles for N
registers, and POP with the PC 3 + N (the PC counted in N).

SVC: picosim's FSM runs SVC in one SVC_CALL state after DECODE: 5
cycles. An SVC from picosim's OS (putchar, getchar) is done right there; any
other SVC makes the SVCall exception pending, and its entry follows as a step
of its own (see Exceptions below). On the RP2040, SVC is an exception: 13
cycles from the start of the SVC to the handler's first instruction, and 13
from the start of the handler's BX LR to the next instruction (measured on one
chip: hwfacts/exceptions.json). picosim's OS calls and BKPTs are left out of a
run's Pico-cycle total and counted separately.
"""


def document():
    """The generated part of docs/cycles.md (Markdown)."""
    out = [INTRO]
    out.append("| Instruction | Cycles | Fetch | States after fetch | RP2040 |")
    out.append("| --- | ---: | ---: | --- | --- |")
    for name, hw1, hw2 in EXAMPLES:
        st = trace(hw1, hw2)
        n, fetch = len(st), fetch_cycles(st)
        after = ' → '.join(_compress(st[fetch:]))
        out.append(f"| `{name}` | {n} | {'3 + 3' if fetch == 6 else '3'} | {after} | "
                   f"{RP2040_NOTES.get(name) or rp2040(hw1, hw2)} |")
    out.append("")
    out.append(NOTES)
    out.append(EXCEPTIONS.strip('\n') + '\n')
    return '\n'.join(out)


def print_table():
    print(document(), end='')


# The exception sequences and their measured RP2040 times (docs/cycles.md).
EXCEPTIONS = """

## Exceptions (Stage 4)

An exception is taken at an instruction boundary, never part-way through
one. Its entry is a step of its own (not an instruction) and runs these
states (21 cycles in the teaching datapath):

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
and does not time it."""
