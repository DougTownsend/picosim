"""
Plain-language explanations of single steps, for the GUI's "Explain this
step" panel.

After each Step (instruction, cycle, over or back) the server asks
Explainer.explain() for two short sections:

  now   what the step just did, in one or two plain sentences, with a list
        of details underneath (exactly what changed, how the instruction
        works, its clock cycles) for students who want the full picture
  next  what the next instruction (or clock cycle) will do, where the
        program goes after it, and why: the comment on that line of the
        program, plus what the code pattern is for (saving registers,
        deciding a loop, calling a function, …)

The forecast is not guessed: the next instruction really runs, on a scratch
copy of the machine (memory, registers, flags and pins copied over), so
what "next" says is exactly what the next Step will do.  The scratch copy
is thrown away; the student's machine is never touched.

Every detail line carries the lowest Level it is meant for, so the GUI can
leave out what a Level 1 student has not met yet (clock cycles, encodings).
An instruction's section (and a clock cycle's) also carries `encoding`: its
bits split into named fields with the datapath block each one feeds
(picosim/encoding.py), shown under More detail from Level 2
(the blocks from Level 3).
"""

import re

from . import encoding, timing
from .cpu import SimulatorError, svc_write_data
from .gpio import PULL_FALL_CYCLES, PULL_RISE_CYCLES
from .memmap import FLASH_BASE as FLASH_START, OS_END, SRAM_BASE, STACK_TOP, is_memory, in_os, kind as mem_kind
from .walkthrough import (REG_NAMES, COND, cond_taken, Walkthrough, h32, _operands, _reg, _imm,
                          _join, _cap)

OS_TOP = OS_END          # the built-in OS is in flash below this address (in_os)


def on_a_pico(fault):
    """What a real Pico would do at this fault, in one sentence ('' when the
    message already says it, so it is never said twice)."""
    if 'read-only memory' in fault:
        return ("A real Pico would not stop: it would just lose the value, which is much harder "
                "to find, so picosim stops here instead.")
    if model_limit(fault) or re.search(r'Pico|HardFault', fault):
        return ''
    if fault.startswith('Unknown SVC'):
        return ("picosim's built-in OS offers SVC #0 to #3 only (#2 is putchar, #3 is getchar); "
                "a Pico running its own SDK has none of them.")
    return "A real Pico would crash here too (a HardFault)."


def model_limit(fault):
    """The stop is a limit of picosim (the Pico has something there), not a
    mistake in the program (cpu.unmapped_message says "Not simulated")."""
    return fault.startswith('Not simulated') or 'limit of picosim' in fault


# PC values that are never code: what a pop or bx leaves in PC when push and
# pop do not match, and what erased flash (all 1s) decodes to
_NOT_CODE = re.compile(r'\b0x(0{1,8}|F{7}E|F{8})\b(?![0-9A-Fa-f])')


def not_code(pc):
    """A PC a return left that is never code: 0x00000000 (a word of the stack
    that was never written) or 0xFFFFFFFE (an LR that was never set)."""
    return (pc & 0xFFFFFFFE) in (0, 0xFFFFFFFE)


def fault_help(fault):
    """A plain sentence on the usual cause of the faults beginners meet most
    (C13): main running off its end into erased flash, or a pop that loads PC
    with a value that was never a return address.  '' when the message
    already says it, or for any other fault."""
    if 'ran off' in fault or "don't match" in fault or 'do not match' in fault:
        return ''
    if fault.startswith('Undefined instruction 0xFFFF'):
        return ("0xFFFF is empty flash: the program ran past its last instruction. A function "
                "must end by returning: main ends with pop {r7, pc} (or bx lr), back to the "
                "built-in OS.")
    if ('jumped to' in fault or 'returned to' in fault) and _NOT_CODE.search(fault):
        return ("That address is not code. Usually push and pop don't match: a pop took more "
                "registers than the push saved (or a push has no pop), so a value that was "
                "never a return address landed in PC. Check that each push has a pop of the "
                "same registers.")
    return ''


def fault_words(fault, will=False):
    """After a fault's message: its usual cause, what a Pico would do, and
    what to do now, each said once."""
    parts = [fault_help(fault), on_a_pico(fault)]
    if model_limit(fault):
        parts.append("Press Reload to start again.")
    elif will:
        parts.append("Read the message, fix the program and Reload.")
    else:
        parts.append("Fix the program, save it and press Reload; Step back shows the steps before it.")
    return ' '.join(p for p in parts if p)

SIO = {0x00: "CPUID", 0x04: "GPIO_IN", 0x10: "GPIO_OUT", 0x14: "GPIO_OUT_SET", 0x18: "GPIO_OUT_CLR",
       0x1C: "GPIO_OUT_XOR", 0x20: "GPIO_OE", 0x24: "GPIO_OE_SET", 0x28: "GPIO_OE_CLR",
       0x2C: "GPIO_OE_XOR", 0x50: "FIFO_ST", 0x54: "FIFO_WR", 0x58: "FIFO_RD", 0x5C: "SPINLOCK_ST",
       **{0x100 + 4 * n: f"SPINLOCK{n}" for n in range(32)}}

# What each FSM state is for, said as the start of "the next cycle will …"
STATE_NEXT = {
    'FETCH_ADDR': ("FETCH", "start fetching the instruction at the PC: the PC's address goes into MAR, "
                            "and the PC moves on by 2"),
    'FETCH_MEMORY': ("FETCH", "read the instruction from memory into MDR"),
    'FETCH_IR': ("FETCH", "copy the instruction from MDR into IR, where the control unit can read it"),
    'FETCH2_ADDR': ("FETCH", "start fetching the second half of this 32-bit instruction"),
    'FETCH2_MEMORY': ("FETCH", "read the second halfword from memory into MDR"),
    'FETCH2_IR': ("FETCH", "copy the second halfword into IR2"),
    'DECODE': ("DECODE", "decode the instruction: work out which registers and operation it uses "
                         "and which states come next"),
    'EVALUATE_ADDRESS': ("EVALUATE ADDRESS", "work out the memory address with the address adder"),
    'FETCH_OPERANDS': ("FETCH OPERANDS", "get the values to work on: registers into the ALU, or "
                                         "memory into MDR"),
    'EXECUTE_COMMIT': ("EXECUTE", "let the ALU compute the result and write it to the register and "
                                  "the flags"),
    'EXECUTE_PC': ("EXECUTE", "load the PC with the jump's target, or, for a branch not taken, with "
                              "its own value again (+0)"),
    'STORE_RESULT': ("STORE RESULT", "put the result where it belongs: a register, or memory for a "
                                     "store"),
    'LINK': ("STORE RESULT", "save the return address in LR"),
    'WRITEBACK': ("STORE RESULT", "move SP past the words that were pushed or popped"),
    'SVC_CALL': ("EXECUTE", "call the built-in OS (putchar, getchar), or make SVCall pending"),
    'HALT': ("EXECUTE", "stop the processor"),
    'EXCEPTION_CHECK': ("EXCEPTION", "accept the pending exception: the interrupted code stops here"),
    'EXC_ENTRY_SP': ("EXCEPTION", "make room on the stack for the 8 saved registers"),
    'VECTOR_ADDRESS': ("EXCEPTION", "find the handler's entry in the vector table"),
    'VECTOR_READ': ("EXCEPTION", "read the handler's address from the vector table"),
    'LOAD_HANDLER_PC': ("EXCEPTION", "jump to the handler, with EXC_RETURN in LR"),
    'EXC_RETURN_CHECK': ("EXCEPTION", "see that the PC got an EXC_RETURN value: return from the exception"),
    'TAIL_CHAIN': ("EXCEPTION", "go straight into the next pending exception's handler"),
    'RESUME': ("EXCEPTION", "put the saved PC and flags back: the interrupted code goes on"),
}


def _state_next(st):
    """STATE_NEXT for a state, the per-register exception states included."""
    if st in STATE_NEXT:
        return STATE_NEXT[st]
    if st.startswith('UNSTACK_'):
        return ("EXCEPTION", "read the saved " + st[8:].replace('_LOAD', '') + " back"
                + (" into its register" if st.endswith('_LOAD') else " from the stack frame"))
    if st.startswith('STACK_'):
        return ("EXCEPTION", ("write " if st.endswith('_WRITE') else "get ready to save ")
                + st[6:].replace('_WRITE', '') + (" into the stack frame" if st.endswith('_WRITE') else ""))
    if st == 'SLEEP':
        return ("SLEEP", "wait (asleep) until an interrupt is pending")
    return ('', 'run the next state')

# One sentence about each instruction, for "How this instruction works".
ABOUT = {
    'movs': "MOVS (move) copies a number or a register into a register. The S means it also "
            "updates the N and Z flags.",
    'mov': "MOV copies one register into another without changing the flags; unlike MOVS it can "
           "also use R8–R12.",
    'adds': "ADDS adds two numbers and puts the sum in the first register named. The S means it "
            "updates all four flags, N Z C V.",
    'add': "ADD adds without changing the flags.",
    'adcs': "ADCS adds two numbers plus the C flag (used to add numbers bigger than 32 bits).",
    'subs': "SUBS subtracts the last number from the one before it and puts the difference in "
            "the first register named. It updates N Z C V.",
    'sub': "SUB subtracts without changing the flags.",
    'sbcs': "SBCS subtracts with a borrow from the C flag.",
    'rsbs': "RSBS (reverse subtract, written NEGS too) works out 0 − the register: it makes a "
            "number negative.",
    'cmp': "CMP compares two numbers by subtracting the second from the first. The answer is "
           "thrown away and only the flags change, ready for a conditional branch.",
    'cmn': "CMN compares by adding the two numbers; only the flags change.",
    'tst': "TST ANDs two numbers only to set the flags: Z = 1 means they have no 1 bits in "
           "common. Programs use it to test one bit, such as a button's pin.",
    'ands': "ANDS keeps only the bits that are 1 in both numbers (a mask keeps the bits you want).",
    'orrs': "ORRS sets every bit that is 1 in either number.",
    'eors': "EORS (exclusive OR) flips the bits of the first number wherever the second has a 1.",
    'bics': "BICS (bit clear) clears the bits of the first number wherever the second has a 1.",
    'mvns': "MVNS (move NOT) copies a register with every bit flipped.",
    'muls': "MULS multiplies two registers; the register that gets the result must be one of them. "
            "It updates N and Z.",
    'lsls': "LSLS shifts the bits left, filling with 0s; each place doubles the number. The last "
            "bit shifted out goes into C.",
    'lsrs': "LSRS shifts the bits right, filling with 0s; each place halves an unsigned number.",
    'asrs': "ASRS shifts right but keeps the sign bit, so it halves signed numbers too.",
    'rors': "RORS rotates the bits right: bits shifted out at the bottom come back in at the top.",
    'b': "B (branch) always jumps to the label.",
    'bl': "BL (branch with link) calls a function: it puts the return address in LR, then jumps. "
          "The function comes back with BX LR or POP {…, PC}.",
    'blx': "BLX calls the function whose address is in a register.",
    'bx': "BX jumps to the address in a register. BX LR is how a function returns.",
    'push': "PUSH saves registers on the stack, in memory: SP goes down 4 bytes for each "
            "register. POP puts them back later.",
    'pop': "POP loads registers back from the stack and moves SP up 4 bytes for each. Popping "
           "into PC is a jump: it returns from a function.",
    'ldr': "LDR (load register) copies a 32-bit word from memory into a register. The address is "
           "in the square brackets.",
    'ldrb': "LDRB loads one byte from memory and fills the other 24 bits of the register with 0.",
    'ldrh': "LDRH loads a halfword (2 bytes) and fills the top 16 bits with 0.",
    'ldrsb': "LDRSB loads one byte and copies its sign bit into the top 24 bits.",
    'ldrsh': "LDRSH loads a halfword and copies its sign bit into the top 16 bits.",
    'str': "STR (store register) copies a register into 4 bytes of memory at the address in the "
           "square brackets.",
    'strb': "STRB stores the lowest byte of a register.",
    'strh': "STRH stores the lowest halfword (2 bytes) of a register.",
    'svc': "SVC (supervisor call) asks the built-in OS for a service: #2 prints the character in "
           "R0 (putchar) and #3 reads a key into R0 (getchar).",
    'bkpt': "BKPT (breakpoint) stops the processor. picosim's built-in OS uses it when main has "
            "returned. (On a real Pico with no debugger attached, BKPT causes a HardFault "
            "instead.)",
    'nop': "NOP does nothing for one instruction.",
    'adr': "ADR puts the address of a label into a register.",
}
LITERAL_ABOUT = ("LDR Rt, =value loads any 32-bit number, such as an address too big for MOVS "
                 "(which only makes 0 to 255). The assembler stores the number just after your "
                 "code, in a literal pool, and this LDR reads it from there using the PC.")

SUBTRACTS = ('cmp', 'subs', 'sbcs', 'rsbs', 'negs')
ADDS = ('adds', 'adcs', 'cmn')
SHIFTS = ('lsls', 'lsrs', 'asrs', 'rors')


def flag_meaning(k, v, base=''):
    """What flag `k` = `v` says after the instruction `base` (C2: the
    clause fits the instruction: borrow after a subtract, the last bit out
    after a shift, equal after CMP)."""
    if k == 'N':
        return "N = 1: the result is negative (bit 31 is 1)" if v else "N = 0: the result is not negative"
    if k == 'Z':
        if base == 'cmp':
            return "Z = 1: the two were equal" if v else "Z = 0: the two were different"
        if base == 'tst':
            return "Z = 1: no bit is 1 in both" if v else "Z = 0: some bit is 1 in both"
        return "Z = 1: the result is zero" if v else "Z = 0: the result is not zero"
    if k == 'C':
        if base in SUBTRACTS:
            return ("C = 1: no borrow, so the first was ≥ the second as unsigned numbers" if v else
                    "C = 0: a borrow, so the first was < the second as unsigned numbers")
        if base in SHIFTS:
            return f"C = {v}: the last bit shifted out was {v}"
        if base in ADDS:
            return ("C = 1: the unsigned sum carried out of bit 31 (it is too big for 32 bits)" if v else
                    "C = 0: no carry out of bit 31")
        return f"C = {v}"
    if k == 'V':
        return ("V = 1: signed overflow: the true answer does not fit in a signed 32-bit number, so "
                "the sign bit came out wrong" if v else "V = 0: no signed overflow")
    return f"{k} = {v}"
COND_FLAGS = {'eq': 'Z', 'ne': 'Z', 'cs': 'C', 'hs': 'C', 'cc': 'C', 'lo': 'C', 'mi': 'N', 'pl': 'N',
              'vs': 'V', 'vc': 'V', 'hi': 'CZ', 'ls': 'CZ', 'ge': 'NV', 'lt': 'NV', 'gt': 'ZNV',
              'le': 'ZNV'}
ALU_EXPR = {'add': '+', 'adc': '+', 'sub': '−', 'sbc': '−', 'and': 'AND', 'orr': 'OR',
            'eor': 'XOR', 'bic': 'AND NOT', 'mul': '×'}
BITWISE = ('and', 'orr', 'eor', 'bic', 'mvn', 'lsl', 'lsr', 'asr', 'ror', 'tst')


def snap(core):
    return {'regs': list(core.regs),
            'flags': {'N': core.N, 'Z': core.Z, 'C': core.C, 'V': core.V},
            'datapath': dict(core.datapath),
            # the second core (Stage 5): which core, its event register (WFE/SEV),
            # asleep or not, and the cycles it has waited for the bus (arbiter.py)
            'core': getattr(core, 'core_id', 0), 'event': int(getattr(core, 'event_reg', 0) or 0),
            'sleeping': bool(getattr(core, 'sleeping', False)),
            'bus_wait': int(getattr(core, 'bus_wait_cycles', 0) or 0)}


def fifo_words(v):
    """FIFO_ST's bits in words (datasheet 2.3.1.7; measured, campaign I)."""
    parts = ["a word is waiting (VLD = 1)" if v & 1 else "nothing is waiting (VLD = 0)",
             "there is room to send (RDY = 1)" if v & 2 else "the outgoing FIFO is full (RDY = 0)"]
    if v & 4:
        parts.append("a write to a full FIFO was lost (WOF = 1)")
    if v & 8:
        parts.append("a read found the FIFO empty (ROE = 1)")
    return _join(parts)


def signed(v):
    return v - 0x100000000 if v & 0x80000000 else v


def num(v, hexy=False, char=False):
    """A value for a student: decimal (with its hex when that helps), its
    signed reading when bit 31 is set, and with `char` the character it codes."""
    v &= 0xFFFFFFFF
    if hexy:
        return f"0x{v:X}"
    if v >= 0xFFFF0000:                    # a small negative number
        return f"{signed(v)} (0x{v:08X})".replace('-', '−')
    if v >= 0x1000:                        # an address or a bit mask; its decimal too, as the
        return f"0x{v:08X} (= {v})"        # Registers panel shows Decimal at Level 1
    t = str(v) if v <= 9 else f"{v} (0x{v:X})"
    if char and 32 <= v < 127:
        t += f", the character '{chr(v)}'"
    elif char and v == 10:
        t += ", the new-line character"
    return t


def reg_list(tok):
    """'{r4, r7, lr}' → ['R4', 'R7', 'LR']."""
    return [_reg(r) for r in tok.strip('{} ').split(',') if r.strip()]


def io_block(addr):
    """The register block an I/O address is in ('' for none picosim names)."""
    if 0xD0000000 <= addr < 0xD0000060 or 0xD0000100 <= addr < 0xD0000180:
        return 'SIO'
    if 0x40014000 <= addr < 0x40014800:
        return 'IO_BANK0'
    if 0x4001C000 <= addr < 0x4001C100:
        return 'PADS_BANK0'
    if 0x4000C000 <= addr < 0x4000C100:
        return 'RESETS'
    return ''


RESETS_REGS = {0x0: 'RESET', 0x4: 'WDSEL', 0x8: 'RESET_DONE'}


def io_name(addr):
    blk = io_block(addr)
    if blk == 'SIO':
        return "SIO " + SIO.get(addr - 0xD0000000, f"+0x{addr - 0xD0000000:X}")
    if blk == 'IO_BANK0':
        off = addr - 0x40014000
        return f"IO_BANK0 GPIO{off >> 3}_{'CTRL' if off & 7 == 4 else 'STATUS'}"
    if blk == 'PADS_BANK0':
        return "PADS_BANK0 " + ("VOLTAGE_SELECT" if addr == 0x4001C000 else f"GPIO{(addr - 0x4001C004) >> 2}")
    if blk == 'RESETS':
        off = addr - 0x4000C000
        return "RESETS " + RESETS_REGS.get(off, f"+0x{off:X}")
    return h32(addr)


# IO_BANK0 GPIOn_CTRL FUNCSEL (bits 4:0): which part of the chip drives the pin (datasheet 2.19.2)
FUNCSEL = {0: 'XIP (flash)', 1: 'SPI', 2: 'UART', 3: 'I2C', 4: 'PWM', 5: 'SIO', 6: 'PIO0', 7: 'PIO1',
           8: 'a clock (GPCK)', 9: 'USB', 31: 'nothing (NULL)'}
_OVER = ((8, 'OUTOVER'), (12, 'OEOVER'), (16, 'INOVER'), (28, 'IRQOVER'))
_OVER_WORDS = {1: 'inverted', 2: 'forced low', 3: 'forced high'}


def ctrl_words(v):
    """A GPIOn_CTRL value in words: its FUNCSEL, and any override fields."""
    f = v & 0x1F
    who = FUNCSEL.get(f, 'nothing (no function has that number)')
    if f == 5:
        s = "FUNCSEL = 5 (SIO) connects the pin to the SIO registers, so the program can drive it"
    elif f == 31:
        s = "FUNCSEL = 31 (NULL) connects the pin to nothing: no part of the chip drives it"
    else:
        s = f"FUNCSEL = {f} gives the pin to {who}"
    over = [f"{name} = {(v >> sh) & 3} ({_OVER_WORDS[(v >> sh) & 3]})" for sh, name in _OVER if (v >> sh) & 3]
    if over:
        s += "; " + _join(over)
    return s + "."


def pads_words(v):
    """A PADS_BANK0 GPIOn value in words (datasheet 2.19.6.3)."""
    pue, pde = v >> 3 & 1, v >> 2 & 1
    pull = ("pull-up and pull-down both on (the pin keeps its last level)" if pue and pde else
            "pull-up on" if pue else "pull-down on" if pde else "no pull")
    parts = [("input on (IE = 1)" if v >> 6 & 1 else "input off (IE = 0)"), pull]
    if v >> 7 & 1:
        parts.append("output disabled (OD = 1)")
    parts.append(f"{(2, 4, 8, 12)[v >> 4 & 3]} mA drive")
    return _join(parts)


def pin_bits(v, limit=6):
    """'GP15' / 'GP14 and GP15' for the 1 bits of a pin mask ('' for none);
    'n pins' when there are many."""
    pins = [f"GP{i}" for i in range(30) if v >> i & 1]
    if len(pins) > limit:
        return f"{len(pins)} pins"
    return _join(pins)


def _mnemonic(text):
    m = text.split()[0].lower() if text.strip() else ''
    return re.sub(r'\.(w|n)$', '', m)


def _cond(base):
    m = re.match(r'^b(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)$', base)
    return m.group(1) if m else None


class Run:
    """One instruction (or a whole call) as it ran: the machine before and
    after, its cycles, what it printed and which pins it changed."""

    def __init__(self, text, addr, pre, post, cycles=(), out='', pins=(), whole_call=None,
                 fault=None, halted=False, mem_addr=None, waits=False):
        self.text, self.addr, self.pre, self.post = text, addr, pre, post
        self.cycles = list(cycles)
        self.out = out
        self.pins = list(pins)            # [(pin, level before, level after)]
        self.whole_call = whole_call      # name of the function a Step over ran
        self.fault = fault
        self.halted = halted
        self.mem_addr = mem_addr
        self.waits = waits                # the call stops in getchar, waiting for a key
        self.invstate = False             # it jumped to an even address: the next step faults
        if mem_addr is None:
            for cy in self.cycles:
                if cy['info']['state'] == 'EVALUATE_ADDRESS':
                    self.mem_addr = cy['post']['datapath']['MAR']
        self.changes = [ch for cy in self.cycles for ch in cy['info']['changes']]


class Explainer:
    def __init__(self, prog):
        self.prog = prog
        self.words = Walkthrough.describer(prog)
        self._scratch = None
        self._scratch_of = None
        self.decimal = False              # Level 1 (build() sets it): no hex in the lines it shows
        self._cmap = None                 # a C program's cview.CMap, built on first use

    @property
    def cmap(self):
        """The C view's line map when the program is a .c file, else None."""
        if self._cmap is None and getattr(self.prog, 'compiler', None):
            from . import cview
            try:
                self._cmap = cview.CMap.build(self.prog)
            except Exception:             # no DWARF lines: explain as assembly
                self._cmap = False
        return self._cmap or None

    # ── names for addresses and lines ────────────────────────────────────────

    def label(self, addr):
        return self.prog.sym_map.get(addr, '')

    def line_of(self, addr):
        """(line number, code, comment) of the source line at addr."""
        line, src = self.prog.source.get(addr, (0, ''))
        code, comment = src, ''
        for mark in ('@', '/*'):
            i = src.find(mark)
            if i >= 0:
                code, comment = src[:i], src[i + len(mark):]
                break
        comment = comment.replace('*/', '').strip()
        return line, ' '.join(code.split()), comment

    def where(self, addr):
        """'loop (at 0x10000104, line 21)' / 'putchar (at 0x10000010, in the built-in OS)'."""
        lab = self.label(addr)
        line, _, _ = self.line_of(addr)
        place = "in the built-in OS" if in_os(addr) else (f"line {line}" if line else '')
        if lab:
            return f"{lab} (at {h32(addr)}" + (f", {place})" if place else ")")
        return h32(addr) + (f" ({place})" if place else '')

    def inline(self, addr, text):
        """An instruction named inside a sentence: "line 22 (movs r0, #'H')"."""
        line, code, _ = self.line_of(addr)
        shown = code or ' '.join(text.split())
        if shown in ('', '???'):
            return f"address {h32(addr)}"
        if in_os(addr):
            return f"{shown} at {h32(addr)} in the built-in OS"
        return f"line {line} ({shown})" if line else f"{shown} at {h32(addr)}"

    def head(self, addr, text):
        """How an instruction is named at the top of a section."""
        line, code, _ = self.line_of(addr)
        shown = code or ' '.join(text.split())
        if shown in ('', '???'):
            return f"{h32(addr)}  (no instruction of the program is here)"
        if in_os(addr):
            return f"{h32(addr)}  {shown}   (built-in OS)"
        if line and self.cmap is not None:
            insn = ' '.join(text.split())
            return f"Line {line}:  {shown}   · {insn}" if insn and insn != shown else f"Line {line}:  {shown}"
        return f"Line {line}:  {shown}" if line else f"{h32(addr)}  {shown}"

    def c_line(self, addr):
        """For a C program: which of its C line's instructions this is, as a
        detail line (None for assembly, the OS, or code with no C line)."""
        cm = self.cmap
        ln = cm.line_at(addr) if cm is not None else None
        if ln is None:
            return None
        addrs = cm.lines.get(ln, [])
        if ln in cm.inline_asm:
            return [1, f"C line {ln} is inline assembly: this instruction was written by hand in the C file."]
        if len(addrs) == 1:
            return [1, f"The compiler made this one instruction for C line {ln}."]
        k = addrs.index(addr) + 1
        places = len(cm.runs.get(ln, []))
        where = f" (in {places} places: other lines' instructions come between them)" if places > 1 else ''
        return [1, f"The compiler made {len(addrs)} instructions for C line {ln}{where}; this is number {k}."]

    # ── the student's own names for I/O addresses ───────────────────────────

    def _equ_names(self):
        """{value: name} of the .equ (and .set / =) names the student's file
        defines; of several with one value, the first defined (SIO_OUT_SET,
        not the LED_ON defined from it)."""
        if getattr(self, '_equs', None) is not None:
            return self._equs
        self._equs = {}
        try:
            with open(self.prog.path, encoding='utf-8', errors='replace') as f:
                src = f.read()
            order = [m.group(1) or m.group(2) for m in re.finditer(
                r'^\s*(?:\.equ|\.set)\s+([A-Za-z_.$][\w.$]*)\s*,|^\s*([A-Za-z_.$][\w.$]*)\s*=', src, re.M)]
            from elftools.elf.elffile import ELFFile
            from elftools.elf.sections import SymbolTableSection
            values = {}
            with open(self.prog.elf, 'rb') as f:
                for sec in ELFFile(f).iter_sections():
                    if isinstance(sec, SymbolTableSection):
                        for sym in sec.iter_symbols():
                            if sym['st_shndx'] == 'SHN_ABS' and sym.name:
                                values.setdefault(sym.name, sym['st_value'] & 0xFFFFFFFF)
            for name in order:
                if name in values:
                    self._equs.setdefault(values[name], name)
        except Exception:                     # no source, no ELF: just the datasheet names
            pass
        return self._equs

    def io_place(self, addr, via=''):
        """'LED_CTRL (IO_BANK0 GPIO15_CTRL)': the student's name for an I/O
        register first, when the file gives it one, then the datasheet's
        (and `via`, such as 'the address in R1', in the same brackets)."""
        mine = self._equ_names().get(addr)
        notes = ([io_name(addr)] if mine else []) + ([via] if via else [])
        return (mine or io_name(addr)) + (f" ({', '.join(notes)})" if notes else '')

    def charish(self, run, reg):
        """True when a value in `reg` is a character here: the line writes a
        character constant ('H'), or R0 is about to be printed."""
        _, code, _ = self.line_of(run.addr)
        if "'" in code:
            return True
        if reg != 'R0':
            return False
        for a in (run.addr + 2, run.addr + 4):
            t = self.prog.asm_map.get(a, '')
            if _mnemonic(t) == 'bl':
                tgt = _imm(_operands(t)[0]) if _operands(t) else None
                return tgt is not None and self.label(tgt) == 'putchar'
        return False

    # ── the scratch machine for forecasts ───────────────────────────────────

    def _scratch_core(self):
        if self._scratch_of is not self.prog:
            self._scratch = self.prog.clone()
            self._scratch_of = self.prog
        return self._scratch

    def forecast(self, core, gpio, keys, whole_os_calls, others=None):
        """Run the next instruction on a copy of the machine.  With
        `whole_os_calls` (Level 1) a BL into the OS runs the whole call, and
        a main that returns runs the OS's last instructions, as Step does."""
        sp = self._scratch_core()
        c = sp.cpu._core
        cid = getattr(core, 'core_id', 0)
        if cid and len(getattr(sp.cpu, 'cores', ())) > cid:
            c = sp.cpu.cores[cid]                # core 1: CPUID and its own FIFO ends
            c.parked = False
        c.load_memory(core.get_memory(), SRAM_BASE)
        c.regs = list(core.regs)
        c.N, c.Z, c.C, c.V = core.N, core.Z, core.C, core.V
        c.copy_exc_state(core)                # MSP/PSP, IPSR, NVIC, SysTick, and m0_cycles
        # a jump to an even address leaves a HardFault waiting at its target
        c.invstate_pending, c.invstate_pc = core.invstate_pending, core.invstate_pc
        c.invstate_msg = core.invstate_msg
        c.halted = False
        g = sp.cpu.gpio
        if g is not None and gpio is not None:
            g.copy_from(gpio)
        for name in ('timer', 'uart', 'sio'):  # the same time, alarms, FIFOs and spinlocks
            mine, theirs = getattr(sp.cpu, name, None), getattr(others, name, None)
            if mine is not None and theirs is not None:
                mine.copy_from(theirs)
        if getattr(sp.cpu, 'uart', None) is not None:
            sp.cpu.uart.out = lambda text: out.append(text)
            sp.cpu.uart.rx = lambda peek=False: None
        sp.cpu._irq_update()
        out = []
        keys = list(keys)

        def svc(n):
            if n == 0:
                out.append(svc_write_data(c).decode('latin-1'))
            elif n == 1:
                c.halted = True
            elif n == 2:
                out.append(chr(c.get_reg(0) & 0xFF))
            elif n == 3:
                c.set_reg(0, keys.pop(0) if keys else 0xFFFFFFFF)
            else:                            # as the live handler (server.py _svc) does
                raise SimulatorError(f"Unknown SVC #{n}")
        c.svc_handler = svc
        before_pins = g.pin_states() if g else []
        addr = c.pc
        text = self.prog.asm_map.get(addr, '???')
        pre = snap(c)
        cycles = []
        fault = None
        whole = None
        waits = False
        # Asleep after WFE (e.g. core 0 waiting for core 1's SEV): Step waits
        # for the event and then runs this instruction, so forecast it awake.
        asleep = None
        if getattr(c, 'sleeping', False):
            asleep = 'WFI' if c.read16(addr - 2) == 0xBF30 else 'WFE'
            if asleep == 'WFE':
                c.event_reg = 1
                c.wake()
        try:
            while True:
                info = c.step_cycle()
                if info.get('state') == 'SLEEP':
                    break                        # asleep (a WFE waiting for core 1's SEV): no more to show
                cycles.append({'info': info, 'post': snap(c)})
                if info['last']:
                    c.check_halt()
                    break
            call = self.words_call_target(addr, text, pre)
            if whole_os_calls and call is not None and in_os(call[1]) and not c.halted:
                whole = self.label(call[1]) or h32(call[1])
                for _ in range(10000):
                    if c.halted or c.sleeping or (c.pc == call[0] and c.sp >= pre['regs'][13]):
                        break                    # (asleep: the call waits, e.g. launch_core1 for core 1)
                    if c.read16(c.pc) == 0xDF03 and not keys:
                        waits = True             # getchar: nothing typed yet
                        break
                    c.step()
                    c.check_halt()
            if whole_os_calls and not c.halted and in_os(c.pc) and not in_os(addr):
                for _ in range(16):          # main returned: the OS halts at once
                    if c.halted or not in_os(c.pc):
                        break
                    c.step()
                    c.check_halt()
        except (RuntimeError, SimulatorError) as e:
            fault = str(e)
        after_pins = g.pin_states() if g else []
        pins = [(a['pin'], a['level'], b['level'], a['dir'], b['dir']) for a, b in zip(before_pins, after_pins)
                if (a['level'], a['dir']) != (b['level'], b['dir'])]
        run = Run(text, addr, pre, snap(c), cycles, ''.join(out), pins, whole, fault, c.halted, waits=waits)
        run.invstate = bool(c.invstate_pending and c.pc == c.invstate_pc and not c.halted)
        run.asleep = asleep
        return run

    @staticmethod
    def words_call_target(addr, text, pre):
        """(return address, target) when `text` is a call, else None."""
        base = _mnemonic(text)
        ops = _operands(text)
        if base == 'bl':
            t = _imm(ops[0]) if ops else None
            return (addr + 4, t) if t is not None else None
        if base == 'blx' and ops:
            r = _reg(ops[0])
            if r in REG_NAMES:
                return (addr + 2, pre['regs'][REG_NAMES.index(r)] & ~1)
        return None

    # ── one instruction in plain words ───────────────────────────────────────

    def say(self, run, future=False):
        """One or two sentences: what the instruction does with these values.
        `future` words it as what the next step will do."""
        T = (lambda past, fut: fut) if future else (lambda past, fut: past)
        text = run.text
        base = _mnemonic(text)
        ops = _operands(text)
        r0, r1 = run.pre['regs'], run.post['regs']
        f1 = run.post['flags']
        pc1 = r1[15]
        cond = _cond(base)

        def rv(r, regs):
            return regs[REG_NAMES.index(r)] if r in REG_NAMES else 0

        def place(a, via=''):
            """'memory address 0x20000024 (the label numbers, the address in R1)'"""
            if a is None:
                return 'memory'
            if not is_memory(a):
                return f"the I/O register {self.io_place(a, via)}"
            lab = self.label(a) or next((n for n, x in self.prog.names.items() if x == a), '') or \
                next((n for n, x in self.prog.label_map.items() if x == a), '')
            notes = ([f"the label {lab}"] if lab else []) + ([via] if via else [])
            return f"memory address {h32(a)}" + (f" ({', '.join(notes)})" if notes else '')

        if run.whole_call and run.waits:
            return (f"will call {run.whole_call}, which waits for you to type a key in the serial console "
                    "and then returns its character code in R0.")
        if run.whole_call:
            s = T(f"Called {run.whole_call} and ran the whole function, then came back to the next line.",
                  f"will call {run.whole_call} and run the whole function, then come back to the next line.")
            if run.out:
                s += T(f" It printed {self._printed(run.out)} in the serial console.",
                       f" It will print {self._printed(run.out)} in the serial console.")
            return s
        if base == 'push' and ops:
            names = reg_list(ops[0])
            n = 4 * len(names)
            it = 'it' if len(names) == 1 else 'they'
            return T(f"Saved {_join(names)} on the stack so {it} can be put back later. "
                     f"SP went down by {n} bytes, from {h32(r0[13])} to {h32(r1[13])}.",
                     f"will save {_join(names)} on the stack so {it} can be put back later. "
                     f"SP will go down by {n} bytes, to {h32(r1[13])}.")
        if base == 'pop' and ops:
            names = reg_list(ops[0])
            s = T(f"Took {_join(names)} back off the stack (SP went up from {h32(r0[13])} to {h32(r1[13])}).",
                  f"will take {_join(names)} back off the stack (SP goes up to {h32(r1[13])}).")
            if 'PC' in names and not_code(pc1):
                s += T(f" Loading PC is a jump, but the value popped into PC, {h32(pc1)}, is not the "
                       "address of any code: push and pop don't match.",
                       f" Loading PC is a jump, but the value it pops into PC, {h32(pc1)}, is not the "
                       "address of any code: push and pop don't match.")
            elif 'PC' in names and in_os(pc1 & ~1) and not in_os(run.addr):
                s += T(" Loading PC is a jump: main returned to the built-in OS, which had called it.",
                       " Loading PC is a jump: main returns to the built-in OS, which called it.")
            elif 'PC' in names:
                s += T(f" Loading PC is a jump: the function returned to {self.where(pc1 & ~1)}.",
                       f" Loading PC is a jump: the function returns to {self.where(pc1 & ~1)}.")
            return s
        if base.startswith('ldr') and len(ops) >= 2 and ('pc' in ops[1].lower() or '=' in ops[1]):
            rt = _reg(ops[0])
            v = rv(rt, r1)
            _, code, _ = self.line_of(run.addr)
            m = re.search(r'=\s*([A-Za-z_.$][\w.$]*)\s*$', code)
            mine = m.group(1) if m else ''                  # ldr r0, =LED_CTRL: the student's name
            lab = self.label(v) or self.label(v & ~1) or \
                next((n for n, x in self.prog.label_map.items() if x == v), '')
            if lab:
                what = f" (the address of {lab})"
            elif not is_memory(v) and io_name(v) != h32(v):
                reg = io_name(v)
                if v in (0xD0000000, 0x40014000, 0x4001C000, 0x4000C000):
                    reg = f"the start of {io_block(v)}; its first register is {reg}"
                else:
                    reg = f"the address of the I/O register {reg}"
                what = f" ({mine}: {reg})" if mine else f" ({reg})"
            elif mine:
                what = f" ({mine})"
            else:
                what = ''
            return T(f"Loaded {h32(v)}{what} into {rt}. The assembler stored this number just after "
                     "the code, because MOVS cannot make numbers this big.",
                     f"will load {h32(v)}{what} into {rt}, from the literal pool just after the code.") \
                if v > 255 else \
                T(f"Loaded the number {num(v)}{what} into {rt}.", f"will load the number {num(v)}{what} into {rt}.")
        if base.startswith('ldr') and ops:
            rt = _reg(ops[0])
            size = {'ldrb': 'a byte', 'ldrh': 'a halfword', 'ldrsb': 'a signed byte',
                    'ldrsh': 'a signed halfword'}.get(base, 'a word')
            via = ''
            m = re.match(r'\[(\w+)', ops[1]) if len(ops) > 1 else None
            if m and _reg(m.group(1)) in REG_NAMES:
                via = f"the address in {_reg(m.group(1))}" + (" plus an offset" if ',' in ops[1] else '')
            v = rv(rt, r1)
            a = run.mem_addr
            io = a is not None and not is_memory(a)
            shown = num(v, io, self.charish(run, rt) or base == 'ldrb')
            s = T(f"Loaded {size} from {place(a, via)} into {rt}: {rt} = {shown}.",
                  f"will load {size} from {place(a, via)} into {rt}, so {rt} becomes {shown}.")
            if io and a == 0xD0000004:              # GPIO_IN: one bit per pin
                high = pin_bits(v)
                s += (f" Each bit is one pin's level: {high} {'is' if ' and ' not in high and 'pins' not in high else 'are'} "
                      "high (1), every other pin reads low (0)." if high else
                      " Each bit is one pin's level: every pin reads low (0).")
            elif io and io_block(a) == 'SIO' and io_name(a) != 'SIO GPIO_IN' and not io_name(a).startswith('SIO GPIO'):
                s += " " + self._sio_read(io_name(a)[4:], v, run, future)
            elif io and io_name(a).endswith('_CTRL'):
                s += " " + ctrl_words(v)
            elif io and io_block(a) == 'PADS_BANK0' and a != 0x4001C000:
                s += f" The pad is set to: {pads_words(v)}."
            elif a is not None and a < 0x100 and mem_kind(a) == "rom":
                s += (" Note: that address is in the RP2040's boot ROM. An address near 0x00000000 is "
                      "often a mistake: a register that should hold an address still holds 0.")
            return s
        if base.startswith('str') and ops:
            rt = _reg(ops[0])
            part = {'strb': 'the low byte of ', 'strh': 'the low halfword of '}.get(base, '')
            v = rv(rt, r0) & {'strb': 0xFF, 'strh': 0xFFFF}.get(base, 0xFFFFFFFF)
            io = run.mem_addr is not None and not is_memory(run.mem_addr)
            s = T(f"Stored {part}{rt}, which is {num(v, io)}, into {place(run.mem_addr)}.",
                  f"will store {part}{rt}, which is {num(v, io)}, into {place(run.mem_addr)}.")
            if io and io_block(run.mem_addr) == 'SIO' and not io_name(run.mem_addr).startswith('SIO GPIO'):
                s += ' ' + self._sio_write(io_name(run.mem_addr)[4:], v, run, future)
            elif io:
                s += ' ' + self._pin_effect(run, future, v)
            return s
        if base == 'b':
            return T(f"Jumped to {self.where(pc1)}.", f"will jump to {self.where(pc1)}.")
        if cond:
            words, rule = COND[cond]
            taken = cond_taken(cond, f1)
            fl = ', '.join(f"{k} = {f1[k]}" for k in COND_FLAGS[cond])
            s = T(f"Checked the condition “{words}” (taken when {rule}). The flags say {fl}, so ",
                  f"will check the condition “{words}” (taken when {rule}). The flags say {fl}, so ")
            if taken:
                s += T(f"it jumped to {self.where(pc1)}.", f"it will jump to {self.where(pc1)}.")
            else:
                s += T("it did not jump: the program carries on with the next line.",
                       "it will not jump: the program carries on with the next line.")
            return s
        if base in ('bl', 'blx'):
            tgt = pc1 & ~1
            return T(f"Called the function {self.where(tgt)}. LR = {h32(r1[14])}: the address of the "
                     "next line, plus 1 (+1 marks Thumb code, the only kind the Pico runs), so the "
                     "function knows where to come back to.",
                     f"will call the function {self.where(tgt)}, saving the address of the next line "
                     f"plus 1 in LR as {h32(r1[14])} (+1 marks Thumb code), so the function knows where "
                     "to come back to.")
        if base == 'bx':
            r = _reg(ops[0]) if ops else 'LR'
            if not_code(pc1):
                return T(f"Jumped to the address in {r}, {h32(pc1)}, which is not the address of any code.",
                         f"will jump to the address in {r}, {h32(pc1)}, which is not the address of any code.")
            if r == 'LR':
                return T(f"Returned from the function to {self.where(pc1 & ~1)}, the address in LR.",
                         f"will return from the function to {self.where(pc1 & ~1)}, the address in LR.")
            return T(f"Jumped to the address in {r}, {self.where(pc1 & ~1)}.",
                     f"will jump to the address in {r}, {self.where(pc1 & ~1)}.")
        if base == 'svc':
            n = _imm(ops[0]) if ops else None
            ch = r0[0] & 0xFF
            if n == 2:
                return T(f"Asked picosim to print the character in R0: {self._printed(chr(ch))} appeared in the "
                         "serial console. (This is the inside of putchar.)",
                         f"will ask picosim to print the character in R0, {self._printed(chr(ch))}, in the "
                         "serial console. (This is the inside of putchar.)")
            if n == 3:
                v = r1[0]
                return T(f"Read a key you typed: R0 = {num(v, char=True)}.", f"will read the key you typed into R0: {num(v, char=True)}.")
            return T(f"Asked the built-in OS for service #{n}.", f"will ask the built-in OS for service #{n}.")
        if base == 'wfe':
            return self._wfe(run, future)
        if base == 'sev':
            return T(f"Sent an event to the other core: its event register is now 1. If core {1 - run.pre['core']} "
                     "was asleep in WFE, it wakes up and goes on; if not, its next WFE will go straight on. "
                     "(A FIFO write alone wakes nobody: measured on an RP2040.)",
                     f"will send an event to the other core, setting its event register. If core "
                     f"{1 - run.pre['core']} is asleep in WFE it wakes up; if not, its next WFE goes straight on.")
        if base == 'bkpt':
            return T("Stopped the processor: the program is finished.",
                     "will stop the processor: the program will be finished.")
        if base in ('cmp', 'cmn', 'tst') and len(ops) >= 2:
            return self._compare(base, ops, r0, f1, future, "'" in self.line_of(run.addr)[1])
        s = self._data(base, ops, r0, r1, run, future)
        if s:
            return s
        line = self.words.summary(text, run.pre, run.post, run.cycles) if run.cycles else f"Ran {text}."
        return line if not future else "will do this: " + line[:1].lower() + line[1:]

    # ── the second core: the SIO's FIFOs and spinlocks, WFE and SEV ──────────

    def _sio_read(self, reg, v, run, future):
        """What a load from an SIO register other than GPIO means, with its value."""
        me = run.pre.get('core', 0)
        if reg == 'CPUID':
            return f"CPUID tells each core which one it is: this is core {v}."
        if reg == 'FIFO_ST':
            return f"FIFO_ST = {v} (binary {v & 0xF:04b}): {fifo_words(v)}."
        if reg == 'FIFO_RD':
            return (f"FIFO_RD takes the oldest word core {1 - me} sent through the FIFO: it "
                    f"{'will be' if future else 'was'} {num(v, True)}. If the FIFO is empty the read gives 0 and sets "
                    "ROE in FIFO_ST (measured), so a program checks VLD first.")
        if reg == 'SPINLOCK_ST':
            held = [str(n) for n in range(32) if v >> n & 1]
            return ("SPINLOCK_ST shows all 32 spinlocks, one bit each: " +
                    (f"lock{'s' if len(held) > 1 else ''} {_join(held)} {'are' if len(held) > 1 else 'is'} held." if held
                     else "none is held."))
        if reg.startswith('SPINLOCK'):
            n = reg[8:]
            if v:
                return (f"Reading a spinlock claims it. Lock {n} was free, so the read gave its bit ({num(v, True)}) and "
                        f"core {me} {'will hold' if future else 'now holds'} it, until it writes to {reg}.")
            return (f"Reading a spinlock claims it, but lock {n} is already held, so the read gave 0: the claim "
                    "failed. The program should try again until it gets a non-zero value.")
        return ''

    def _sio_write(self, reg, v, run, future):
        """What a store to an SIO register other than GPIO does."""
        me = run.pre.get('core', 0)
        if reg == 'FIFO_WR':
            return (f"FIFO_WR sends the word to core {1 - me}, which reads it at FIFO_RD. The FIFO holds 8 words; "
                    "a 9th is lost and sets WOF. The write does not wake a core asleep in WFE (measured): "
                    "a SEV after it does.")
        if reg == 'FIFO_ST':
            return "Any write to FIFO_ST clears its WOF and ROE error bits."
        if reg.startswith('SPINLOCK') and reg != 'SPINLOCK_ST':
            return (f"Any write to a spinlock releases it: lock {reg[8:]} is free again, and the next read "
                    "by either core claims it.")
        if reg == 'CPUID':
            return "CPUID is read-only: the write changes nothing."
        return ''

    def _wfe(self, run, future):
        """WFE with the event register as it was (snap 'event')."""
        T = (lambda past, fut: fut) if future else (lambda past, fut: past)
        if run.pre.get('event'):
            return T("The event register was already 1 (an event came earlier), so WFE cleared it to 0 and went "
                     "straight on, without sleeping. That is why a wait loop checks its condition again after WFE.",
                     "will find the event register already 1 (an event came earlier), so it will clear it to 0 and go "
                     "straight on without sleeping.")
        return T("The event register was 0, so the core went to sleep until an event: a SEV from the other "
                 "core (or an interrupt). A FIFO write alone does not wake it (measured on an RP2040). While "
                 "it sleeps, its clock jumps ahead to the moment the event comes.",
                 "will find the event register 0, so the core will sleep until the other core runs SEV (or an "
                 "interrupt comes). A FIFO write alone does not wake it.")

    def _printed(self, out):
        shown = out.replace('\n', '\\n')
        if len(shown) > 40:
            shown = shown[:40] + '…'
        if out == '\n':
            return "a new line"
        return f"“{shown}”"

    def _pin_effect(self, run, future, v=None):
        """What a store to an I/O register does, by register block (C3, C4,
        C16): CTRL and PADS values decoded, SIO bits named as pins."""
        a = run.mem_addr
        name, blk = io_name(a), io_block(a)
        if v is None:
            v = next((ch['new'] for ch in run.changes if ch['kind'] == 'io'), None)
        if name.endswith('_CTRL') and v is not None:
            return ctrl_words(v)
        if blk == 'PADS_BANK0' and a != 0x4001C000 and v is not None:
            pin = (a - 0x4001C004) >> 2
            s = f"GP{pin}'s pad {'will be' if future else 'is now'} set to: {pads_words(v)}."
            pue, pde = v >> 3 & 1, v >> 2 & 1
            if pue and not pde:
                s += (f" If nothing drives GP{pin}, the pull-up raises it to 1 in about {PULL_RISE_CYCLES} "
                      "Pico cycles: a pull is weak, so the pin takes time to move.")
            elif pde and not pue:
                s += (f" If nothing drives GP{pin}, the pull-down lowers it to 0 in about {PULL_FALL_CYCLES} "
                      "Pico cycles: a pull is weak, so the pin takes time to move.")
            return s
        if blk == 'RESETS':
            if name.endswith(' RESET') and v is not None:
                return ("Each 0 bit takes one block of the chip out of reset so the program can use it; "
                        "a 1 bit holds that block in reset.")
            return "This register controls which blocks of the chip are held in reset."
        lead = ''
        if blk == 'SIO' and v is not None and name != 'SIO GPIO_IN':
            pins = pin_bits(v)
            if pins:
                lead = f"The 1 bits pick {pins}. "
        if not run.pins:
            return lead + ("No pin changes level." if not future else "No pin will change level.")
        parts = []
        for pin, a0, b, da, db in run.pins:
            lv = 'high (1)' if b else 'low (0)' if b == 0 else 'floating'
            if da != db and db == 'out':
                parts.append(f"GP{pin} {'becomes' if not future else 'will become'} an output, driven {lv}")
            elif da != db:
                parts.append(f"GP{pin} {'becomes' if not future else 'will become'} an input ({lv})")
            else:
                parts.append(f"GP{pin} {'turns' if not future else 'will turn'} "
                             f"{'on: high (1)' if b else 'off: low (0)' if b == 0 else 'floating'}")
        return lead + _cap(_join(parts)) + '.'

    def _compare(self, base, ops, r0, f1, future, quoted=False):
        T = (lambda past, fut: fut) if future else (lambda past, fut: past)

        def value(tok):
            v = _imm(tok)
            if v is not None and tok.strip().startswith('#'):
                return v & 0xFFFFFFFF, None
            r = _reg(tok)
            return (r0[REG_NAMES.index(r)] if r in REG_NAMES else 0), r
        (a, ra), (b, rb) = value(ops[0]), value(ops[1])
        # one base for the whole sentence (C5): hex when either is an address or a mask
        hexy = base == 'tst' or any(0x1000 <= x < 0xFFFF0000 for x in (a, b))

        def shown(x):
            if hexy:
                return f"0x{x:X}"
            if quoted and 32 <= x < 127:
                return f"{x} ('{chr(x)}')"
            return str(signed(x)).replace('-', '−')

        def named(x, r):
            return f"{r} ({shown(x)})" if r else shown(x)
        an, bn = named(a, ra), named(b, rb)
        if base == 'tst':
            res = a & b
            s = T(f"Tested {an} against {bn}: their AND is 0x{res:X}, ", f"will test {an} against {bn}: their AND is 0x{res:X}, ")
            s += "so Z = 1 (no bit in common)." if res == 0 else "so Z = 0 (some bit is 1 in both)."
            return s + T(" Nothing else changed.", " Nothing else changes.")
        flags = f"N={f1['N']} Z={f1['Z']} C={f1['C']} V={f1['V']}"
        if base == 'cmn':
            return T(f"Compared {an} with −{bn} by adding them. Only the flags changed: {flags}.",
                     f"will compare {an} with −{bn} by adding them. Only the flags change: {flags}.")
        sa, sb = signed(a), signed(b)
        diff = (a - b) & 0xFFFFFFFF
        work = f"{shown(a)} − {shown(b)} = {shown(diff)}"
        if a == b:
            rel = "they are equal"
        elif (sa < sb) == (a < b):
            rel = f"they are not equal: {ops[0].upper() if ra else an} is {'smaller' if a < b else 'bigger'}"
        else:
            rel = ("they are not equal; as signed numbers the first is " + ('smaller' if sa < sb else 'bigger') +
                   ", as unsigned numbers it is " + ('smaller' if a < b else 'bigger'))
        s = T(f"Compared {an} with {bn} by working out {work}. Nothing is stored; only the flags "
              f"changed ({flags}): {rel}. The branch after it uses them.",
              f"will compare {an} with {bn} by working out {work}. Only the flags change "
              f"(they will be {flags}): {rel}.")
        return s

    def _data(self, base, ops, r0, r1, run, future):
        """Arithmetic, logic, shifts and moves: 'R2 = R0 + R1 = 3 + 4 = 7.'"""
        sets = base.endswith('s') and base[:-1] in ('mov', 'add', 'sub', 'adc', 'sbc', 'rsb', 'neg',
                                                    'and', 'orr', 'eor', 'bic', 'mvn', 'mul', 'lsl',
                                                    'lsr', 'asr', 'ror')
        op = base[:-1] if sets else base
        if not ops or _reg(ops[0]) not in REG_NAMES:
            return ''
        rd = _reg(ops[0])
        res = r1[REG_NAMES.index(rd)]
        ch = self.charish(run, rd)
        f0, f1 = run.pre['flags'], run.post['flags']
        T = (lambda past, fut: fut) if future else (lambda past, fut: past)

        def value(tok):
            """(name, value): '#4' -> ('4', 4), 'r1' -> ('R1', its value before)."""
            v = _imm(tok)
            if v is not None and tok.strip().startswith('#'):
                return str(v), v & 0xFFFFFFFF
            r = _reg(tok)
            if r in REG_NAMES:
                return r, r0[REG_NAMES.index(r)]
            return tok, 0
        if len(ops) == 2:
            a, b = ops[0], ops[1]
        else:
            a, b = ops[1], ops[2]
        (an, av), (bn, bv) = value(a), value(b)
        # one base for the whole sentence (C5): hex for bit operations and
        # whenever an operand or the result is an address or a mask
        hexy = op in BITWISE or any(0x1000 <= x < 0xFFFF0000 for x in (av, bv, res))

        def shown(x, second=False):
            if hexy:
                return f"0x{x:X}"
            t = str(signed(x)).replace('-', '−')
            return f"({t})" if second and signed(x) < 0 else t      # 0 − (−2), never 0 − −2

        def result():
            return f"0x{res:X}" if hexy else num(res, char=ch)

        def wrap(true):
            """' (… does not fit in 32 bits …)' when the true answer wrapped."""
            if hexy:
                if true >= 1 << 32:
                    return f" (0x{true:X} does not fit in 32 bits, so the carry out of bit 31 is dropped)"
                if true < 0:
                    return " (it goes below 0, so it wraps round from 0xFFFFFFFF)"
                return ''
            if true != signed(res):
                return (f" (the true answer, {str(true).replace('-', '−')}, does not fit in a signed "
                        "32-bit number, so it wraps round)")
            return ''
        if op == 'mov':
            if _reg(b) in REG_NAMES:
                s = T(f"Copied {bn} into {rd}: {rd} = {num(res, char=ch)}.",
                      f"will copy {bn} into {rd}, so {rd} = {num(res, char=ch)}.")
            else:
                s = T(f"Set {rd} to {num(res, char=ch)}.", f"will set {rd} to {num(res, char=ch)}.")
        elif op in ALU_EXPR:
            e = f"{an} {ALU_EXPR[op]} {bn}"
            ev = f"{shown(av)} {ALU_EXPR[op]} {shown(bv, True)}"
            x, y = (av, bv) if hexy else (signed(av), signed(bv))
            true = {'add': x + y, 'adc': x + y + f0['C'], 'sub': x - y, 'sbc': x - y - (1 - f0['C']),
                    'mul': x * y}.get(op)
            if op in ('adc', 'sbc'):
                e += " with the carry"
                ev += f" {'+' if op == 'adc' else '−'} {f0['C'] if op == 'adc' else 1 - f0['C']}"
            body = f"{rd} = {e} = {result()}" if e == ev else f"{rd} = {e} = {ev} = {result()}"
            s = T(f"Worked out {body}{wrap(true) if true is not None else ''}.",
                  f"will work out {body}{wrap(true) if true is not None else ''}.")
        elif op in ('rsb', 'neg'):
            src, sv = value(ops[1]) if len(ops) >= 2 else (bn, bv)       # rsbs Rd, Rn, #0: Rn (A14)
            true = -sv if hexy else -signed(sv)
            s = T(f"Made {src} negative: {rd} = 0 − {shown(sv, True)} = {result()}{wrap(true)}.",
                  f"will make {src} negative: {rd} = 0 − {shown(sv, True)} = {result()}{wrap(true)}.")
        elif op == 'mvn':
            s = T(f"Flipped every bit of {bn}: {rd} = NOT 0x{bv:X} = 0x{res:X}.",
                  f"will flip every bit of {bn}: {rd} = 0x{res:X}.")
        elif op in ('lsl', 'lsr', 'asr', 'ror'):
            if len(ops) == 2:
                src, sh = ops[0], ops[1]
            else:
                src, sh = ops[1], ops[2]
            (sn, sv), (hn, hv) = value(src), value(sh)
            by = str(hv & 0xFF) if hn == str(hv) else f"{hn} ({hv & 0xFF})"    # always decimal (C1)
            word = {'lsl': 'left', 'lsr': 'right', 'asr': 'right (keeping the sign)', 'ror': 'right (rotating)'}[op]
            s = T(f"Shifted {sn} (0x{sv:X}) {word} by {by}: {rd} = 0x{res:X}.",
                  f"will shift {sn} (0x{sv:X}) {word} by {by}, so {rd} = 0x{res:X}.")
            if sets and hv & 0xFF:
                s += T(f" The last bit shifted out, {f1['C']}, went into C.",
                       f" The last bit shifted out, {f1['C']}, goes into C.")
        else:
            return ''
        if sets:
            if f1['Z'] and not f0['Z']:
                s += T(" The result is zero, so the Z flag turned on.", " The result will be zero, so the Z flag turns on.")
            elif f0['Z'] and not f1['Z']:
                s += T(" The result is not zero, so the Z flag turned off.", " The result will not be zero, so Z turns off.")
            if f1['N'] and not f0['N']:
                s += T(" It is negative, so N turned on.", " It will be negative, so N turns on.")
            if op in ('add', 'adc', 'sub', 'sbc', 'rsb', 'neg'):     # the ALU lesson (C11)
                sub = op in ('sub', 'sbc', 'rsb', 'neg')
                c = ("no borrow" if f1['C'] else "a borrow") if sub else \
                    ("a carry out of bit 31" if f1['C'] else "no carry out of bit 31")
                v = "signed overflow" if f1['V'] else "no signed overflow"
                s += f" Flags: C = {f1['C']} ({c}), V = {f1['V']} ({v})."
        return s

    # ── the detail lists ─────────────────────────────────────────────────────

    def changed_lines(self, run, future=False):
        """[[level, text]]: every register, flag, byte, pin and output the run changed."""
        out = []
        r0, r1 = run.pre['regs'], run.post['regs']
        verb = "will become" if future else "→"
        base = _mnemonic(run.text)
        for i in range(15):
            if r0[i] != r1[i]:
                ch = self.charish(run, REG_NAMES[i])
                old = h32(r0[i]) if i >= 13 else num(r0[i])
                if i < 13 and r0[i] == (self.prog.main_addr | 1) and not in_os(run.addr):
                    old = (f"{r0[i]} (left over from the OS: main's address)" if self.decimal else
                           f"{h32(r0[i])} (= {r0[i]}, left over from the OS: main's address)")
                out.append([1, f"{REG_NAMES[i]}: {old} {verb} {h32(r1[i]) if i >= 13 else num(r1[i], char=ch)}"])
        f0, f1 = run.pre['flags'], run.post['flags']
        for k in 'NZCV':
            if f0[k] != f1[k]:
                out.append([1, f"Flag {k}: {f0[k]} {verb} {f1[k]}. {flag_meaning(k, f1[k], base)}."])
        for ch in run.changes:
            if ch['kind'] == 'mem':                  # Level 1 too: a store changes only memory (C7)
                w = ch['width']
                if self.decimal:                     # Level 1: decimal, as the Registers panel shows
                    at = f"Memory at address {ch['addr']} ({w} byte{'s' if w > 1 else ''})"
                    old, new = num(ch['old']), num(ch['new'])
                else:
                    at = f"Memory at {h32(ch['addr'])} ({w} byte{'s' if w > 1 else ''})"
                    old, new = f"0x{ch['old']:0{2 * w}X}", f"0x{ch['new']:0{2 * w}X}"
                if ch['old'] == ch['new']:
                    out.append([1, f"{at}: {'will be written' if future else 'written'} with "
                                   f"{new}, the value it already held"])
                else:
                    out.append([1, f"{at}: {old} {verb} {new}"])
            elif ch['kind'] == 'io':
                out.append([2, f"I/O register {self.io_place(int(ch['addr']))} ← {h32(ch['new'])}"])
        for pin, a, b, da, db in run.pins:
            show = lambda v, d: ('floating' if v is None else str(int(v))) + f" ({d}put)"
            out.append([2, f"Pin GP{pin}: {show(a, da)} {verb} {show(b, db)}"])
        if run.out:
            out.append([1, ("It will print " if future else "Printed ") + self._printed(run.out)])
        if not out:
            out.append([1, "No register, flag or memory value " + ("will change" if future else "changed") +
                        " apart from the PC."])
        return out

    def bus_wait_lines(self, run):
        """[[level, text]]: the cycles this instruction waited for the bus,
        because the other core was using the same SRAM bank or the APB
        bridge (arbiter.py; the rule measured on an RP2040)."""
        n = run.post.get('bus_wait', 0) - run.pre.get('bus_wait', 0)
        if n <= 0:
            return []
        a = run.mem_addr
        where = "the bus"
        if a is not None:
            try:
                from .arbiter import port_of, PORT_NAMES
                p = port_of(a)
                where = PORT_NAMES.get(p, where) if p is not None else where
            except ImportError:
                pass
        if where.startswith('SRAM'):
            why = (f"the other core was using {where}, the same SRAM bank, in the same cycle. A bank answers one "
                   "access per cycle; the core with the higher BUS_PRIORITY goes first, or at equal priority the "
                   "one the bank served least recently")
        elif where == 'the APB bridge':
            why = "the other core was using the APB bridge, which takes one access at a time"
        else:
            why = f"the other core was using {where} in the same cycle"
        return [[4, f"It waited {n} Pico cycle{'s' if n != 1 else ''} for the bus: {why} (picosim's rule, fitted to measurements on an RP2040)."]]

    def about(self, run):
        base = _mnemonic(run.text)
        ops = _operands(run.text)
        if base.startswith('ldr') and len(ops) >= 2 and 'pc' in ops[1].lower():
            return LITERAL_ABOUT
        if _cond(base):
            words, rule = COND[_cond(base)]
            return (f"B{_cond(base).upper()} (branch if {words}) jumps only when {rule}; "
                    "otherwise the next line runs. It never changes the flags itself.")
        if base == 'str' and run.mem_addr is not None and not is_memory(run.mem_addr):
            return ("STR (store register) copies a register into the 32-bit word at the address in the "
                    "square brackets. Here that address is an I/O register, not memory: writing it "
                    "controls part of the chip.")
        return ABOUT.get(base, '')

    def pc_line(self, run, future=False):
        a, b = run.addr, run.post['regs'][15] & ~1
        size = 4 if any(cy['info']['state'] == 'FETCH2_IR' for cy in run.cycles) else 2
        if run.fault:
            return [1, "The processor stopped here because of the fault."]
        if run.halted:
            return [1, "The processor stops here: the program is finished."]
        cond = _cond(_mnemonic(run.text))
        if b == a + size and cond and cond_taken(cond, run.post['flags']):
            return [1, f"PC: the branch {'will be' if future else 'was'} taken, to {h32(b)}: its target "
                       f"is the very next instruction, so the PC ends up where it would anyway."]
        if b == a + size:
            return [1, f"PC: {h32(a)} {'will move' if future else 'moved'} on to {h32(b)}, the next instruction "
                       f"(this one is {size} bytes long)."]
        return [1, f"PC: {h32(a)} {'will jump' if future else 'jumped'} to {self.where(b)}."]

    def cycle_line(self, run, future=False):
        if not run.cycles:
            return None
        names = [cy['info']['state'] for cy in run.cycles]
        return [3, f"On the teaching datapath this {'will take' if future else 'took'} {len(names)} clock "
                   f"cycles (0 to {len(names) - 1}): {' → '.join(names)}."]

    def pipeline_line(self, run, core, future=False):
        """[4, …]: the instruction's cycles on the RP2040's own 2-stage pipeline."""
        try:
            hw1 = core.read16(run.addr)
            hw2 = core.read16(run.addr + 2) if timing.is_wide(hw1) else 0
        except (RuntimeError, ValueError):
            return None
        _, row, rule, n, _ = timing.pico_row(hw1, hw2)
        if rule is None:
            return [4, f"On the RP2040's pipeline: the datasheet (Table 81, “{row}”) gives no fixed cycle count."]
        if rule == 'ldst':
            a = run.mem_addr
            load = row.startswith('LDR')
            if a is not None and 0xD0000000 <= a < 0xE0000000:
                n, why = 1, " (1, not 2: the SIO is on the single-cycle I/O port)"
            elif a is not None and 0x40000000 <= a < 0x50000000:
                extra = timing.APB_LOAD_EXTRA if load else timing.APB_STORE_EXTRA
                n = 2 + extra
                why = (f" ({n}, not 2: it {'reads' if load else 'writes'} an APB peripheral, and "
                       f"the bus bridge adds {extra} wait cycles, as measured on a real RP2040)")
            else:
                n, why = 2, ''
        elif rule == 'mul':
            n, why = 1, " (the RP2040 has the fast multiplier)"
        elif rule == 'bcond':
            from .components import cond_eval        # IR[11:8], decided as the CPU decides it
            taken = bool(cond_eval((hw1 >> 8) & 0xF, run.post['flags']))
            n, why = (2, " (taken: 1 more to refill the pipeline)") if taken else (1, " (not taken)")
        else:
            why = ''
        return [4, f"On the RP2040's 2-stage pipeline it {'will take' if future else 'took'} {n} "
                   f"clock cycle{'s' if n != 1 else ''}{why}: datasheet Table 81, “{row}”."]

    def timing_lines(self, run, core, pipe, future=False):
        """[[level, text]]: the instruction's clock cycles on the machine that
        is selected (G2): the 2-stage pipeline, or the teaching datapath."""
        line = self.pipeline_line(run, core, future) if pipe else self.cycle_line(run, future)
        return [line] if line else []

    # ── why: what the next instruction is for ───────────────────────────────

    def purpose(self, run, core):
        """A sentence on why the program does this, from the line's comment
        and the shape of the code (None when nothing useful can be said)."""
        base = _mnemonic(run.text)
        ops = _operands(run.text)
        addr = run.addr
        after = self.prog.asm_map.get(addr + 2, '') if base not in ('bl',) else ''
        nxt = _mnemonic(after) if after else ''
        cond = _cond(base)
        tgt = run.post['regs'][15] & ~1
        why = ''
        os_fn = self.os_function(addr)
        if os_fn == '_start' and base in ('ldr', 'blx'):  # _start: the first three instructions
            why = "picosim's built-in OS is starting your program: it finds the address of main and calls it."
        elif os_fn == 'launch_core1':
            why = ("This is inside launch_core1, in picosim's built-in OS: it sends core 1 the boot ROM's six "
                   "words (0, 0, 1, VTOR, SP, entry) through the SIO FIFO, and checks each echo.")
        elif base == 'bkpt' and in_os(addr):
            why = "main has returned to the built-in OS, which stops the processor here."
        elif base == 'wfe':
            why = ("It waits without using the processor: the core sleeps until the other core sends an event "
                   "with SEV.")
        elif base == 'sev':
            why = "It wakes the other core if it is asleep in WFE, waiting for something this core just did."
        elif base == 'svc':
            why = "This is how putchar and getchar ask picosim to print a character or read a key."
        elif base == 'push' and self.label(addr) and ops and reg_list(ops[0]) == ['R7', 'LR']:
            why = ("A function starts by saving LR, so it can return at the end. Registers are pushed in "
                   "pairs because the ARM rules for calling functions keep the stack in steps of 8 bytes; "
                   "R7 is there just to make the pair.")
        elif base == 'push' and self.label(addr):
            why = ("A function starts by saving LR and any of R4–R11 it will change, so it can put them "
                   "back and return safely at the end.")
        elif base == 'push':
            why = "It saves registers on the stack so their values can be put back later."
        elif base == 'pop' and ops and 'PC' in reg_list(ops[0]):
            why = "This ends the function: it puts back the registers saved at the start and returns to the caller."
        elif base in ('cmp', 'cmn', 'tst') and _cond(nxt):
            why = "It sets the flags so the branch on the next line can decide where to go."
        elif base in ('cmp', 'cmn', 'tst'):
            why = "It sets the flags for a later conditional branch."
        elif cond:
            target = _imm(ops[0]) if ops else None
            if target is not None and target <= addr:
                why = ("It decides whether to go round the loop again: it jumps back when the condition holds "
                       "and carries on to the next line when it does not.")
            else:
                why = "It decides whether to skip ahead (when the condition holds) or carry straight on."
        elif base == 'b':
            why = ("It goes back to the start of a loop, to repeat it." if tgt <= addr else
                   "It jumps over code that should not run here.")
        elif base in ('bl', 'blx'):
            why = "It calls a function: the function runs, then the program comes back to the line after this one."
        elif base == 'bx':
            why = "It returns from the function to the line after the call."
        elif base.startswith('ldr') and len(ops) >= 2 and 'pc' in ops[1].lower():
            v = run.post['regs'][REG_NAMES.index(_reg(ops[0]))] if _reg(ops[0]) in REG_NAMES else 0
            why = ("The program needs a number (often an address) too big for MOVS, so it loads it from a literal pool."
                   if v > 255 else "LDR Rt, = loads a named constant whatever its size, so the line works with any value.")
        elif base.startswith(('ldr', 'str')) and run.mem_addr is not None and not is_memory(run.mem_addr):
            why = self._io_purpose(run.mem_addr, base.startswith('str'))
        elif base.startswith(('ldr', 'str')):
            why = "Values live in memory; the ALU only works on registers, so they are loaded and stored."
        elif ops and _reg(ops[0]) == 'R0' and nxt == 'bl':
            t = _imm(_operands(after)[0]) if _operands(after) else None
            fn = self.label(t) if t is not None else ''
            why = (f"R0 is where {fn} looks for the character to print." if fn == 'putchar' else
                   f"R0 is where a function looks for its first argument, and {fn} is called next." if fn else
                   "R0 is where a function looks for its first argument.")
        return why or None

    def os_function(self, addr):
        """The built-in OS function that holds addr ('_start', 'putchar',
        'launch_core1', ...), or '' outside the OS."""
        if not in_os(addr):
            return ''
        best = max((a for a, n in self.prog.sym_map.items()
                    if a <= addr and in_os(a) and not n.startswith('.')), default=None)
        return self.prog.sym_map.get(best, '') if best is not None else ''

    def comment(self, addr):
        """The comment on the student's line, shown as "Your comment:" (C18),
        apart from the Why so it is never mistaken for picosim's words."""
        _, _, comment = self.line_of(addr)
        if comment and not comment.startswith('<-'):
            return comment
        return None

    @staticmethod
    def _io_purpose(a, write):
        """Why a program reads or writes this I/O register, by block (C3)."""
        name, blk = io_name(a), io_block(a)
        if blk == 'SIO' and not name.startswith('SIO GPIO'):
            reg = name[4:]
            if reg == 'CPUID':
                return "Both cores run the same code; CPUID is how a function finds out which core is running it."
            if reg.startswith('FIFO'):
                return ("The FIFOs pass words between the two cores; FIFO_ST says whether a word is waiting "
                        "(VLD) and whether there is room (RDY).")
            return ("A spinlock lets only one core at a time into the code between the claim (a read) and "
                    "the release (a write), so the two cores cannot change shared data at the same time.")
        if blk == 'SIO':
            if name == 'SIO GPIO_IN':
                return "Reading GPIO_IN is how a program finds out the level of the Pico's pins."
            if 'OE' in name:
                return ("The SIO's GPIO_OE registers choose which pins are outputs." if write else
                        "Reading GPIO_OE shows which pins are outputs.")
            return ("Writing the SIO's GPIO_OUT registers is how a program drives its output pins high or low."
                    if write else "Reading GPIO_OUT shows the levels the program is driving.")
        if blk == 'IO_BANK0':
            if name.endswith('_CTRL'):
                return ("Writing a pin's CTRL register chooses which part of the chip drives the pin (FUNCSEL)."
                        if write else
                        "A program reads a CTRL register to change some of its bits and write it back "
                        "(read, modify, write), or to check how the pin is set up.")
            return "A pin's STATUS register shows the signals on its way in and out."
        if blk == 'PADS_BANK0':
            return ("Writing a pin's pad register sets up its electrical side: input on or off, and the "
                    "pull-up or pull-down." if write else
                    "A program reads a pad register to change some of its bits and write it back, or to "
                    "check the pin's pad settings.")
        if blk == 'RESETS':
            return ("A block of the chip must be taken out of reset before the program can use it." if write else
                    "Reading RESETS shows which blocks are still held in reset (RESET_DONE: which are ready).")
        return ("Writing a hardware register is how a program controls part of the chip." if write else
                "Reading a hardware register is how a program finds out what part of the chip is doing.")

    # ── the sections ─────────────────────────────────────────────────────────

    def instruction_now(self, run, core, pipe=False):
        """The instruction just run as a section.  More detail comes in three
        parts, in this order (G2): `detail` (how it works, what changed, the
        PC), `encoding` (its bits) and `timing` (its clock cycles on the
        machine that is selected)."""
        detail = [x for x in [self.c_line(run.addr)] if x]
        detail += [[1, a] for a in [self.about(run)] if a]
        detail += [[1, "What changed:"]] + [[lv, "  • " + t] for lv, t in self.changed_lines(run)]
        detail.append(self.pc_line(run))
        detail += self.bus_wait_lines(run)
        return {'head': self.head(run.addr, run.text), 'simple': self.say(run), 'detail': detail,
                'encoding': encoding.at(core, run.addr), 'timing': self.timing_lines(run, core, pipe)}

    def instruction_next(self, run, core, pipe=False):
        """The forecast as a section: what it will do, where the program
        goes after it, and why."""
        if run.fault:
            return {'head': self.head(run.addr, run.text),
                    'simple': f"This instruction will stop the program with a CPU fault: {run.fault}",
                    'why': fault_words(run.fault, will=True) or None,
                    'detail': [], 'timing': []}
        simple = _cap(self.say(run, future=True))
        if getattr(run, 'asleep', None) == 'WFE':
            simple = ("The processor is asleep after WFE: Step waits until an event wakes it (another "
                      "core's SEV, or an interrupt), then runs this instruction. " + simple)
        b = run.post['regs'][15] & ~1
        size = 4 if any(cy['info']['state'] == 'FETCH2_IR' for cy in run.cycles) else 2
        cond = _cond(_mnemonic(run.text))
        if run.invstate:
            goes = (f"After it the PC holds {h32(b)}, but the address it jumped to had bit 0 clear (not "
                    "Thumb), so the next step stops the program with a fault, as on the Pico.")
        elif cond and b == run.addr + size and cond_taken(cond, run.post['flags']):
            goes = (f"The branch will be taken, but its target is the next line, "
                    f"{self.inline(b, self.prog.asm_map.get(b, ''))}, so the program carries on there.")
        elif run.waits:
            goes = "The program will stop there until you type a key; then it carries on with the next line."
        elif run.halted:
            goes = "After it the processor stops: the program is finished."
        elif run.whole_call or b == run.addr + size:
            nt = self.prog.asm_map.get(b, '')
            goes = f"After it the program carries on with the next instruction, {self.inline(b, nt)}." if nt else \
                "After it the program carries on with the next instruction."
        elif not_code(b):
            goes = (f"After it the PC holds {h32(b)}, where there is no code, so the program will stop "
                    "with a fault.")
        elif in_os(b) and not in_os(run.addr) and _mnemonic(run.text) in ('bl', 'blx'):
            goes = f"After it the program is inside {self.where(b)}; the function comes back to the next line when it is done."
        elif in_os(b) and not in_os(run.addr):
            goes = "After it the program is back in the built-in OS."
        elif _mnemonic(run.text) in ('bx', 'pop'):
            goes = f"After it the program is back in the code that called the function, at {self.inline(b, self.prog.asm_map.get(b, ''))}."
        elif b < run.addr and not in_os(b) and not in_os(run.addr):
            goes = f"After it the program goes back up to {self.inline(b, self.prog.asm_map.get(b, ''))}."
        else:
            goes = f"After it the program continues at {self.inline(b, self.prog.asm_map.get(b, ''))}."
        detail = [x for x in [self.c_line(run.addr)] if x]
        detail += [[1, a] for a in [self.about(run)] if a]
        if not run.waits:
            detail += [[1, "What will change:"]] + [[lv, "  • " + t] for lv, t in self.changed_lines(run, True)]
        return {'head': self.head(run.addr, run.text), 'simple': simple, 'goes': goes,
                'why': self.purpose(run, core), 'comment': self.comment(run.addr), 'detail': detail,
                'encoding': encoding.at(core, run.addr), 'timing': self.timing_lines(run, core, pipe, True)}

    @staticmethod
    def _fetch_encoding(core, addr, state):
        """encoding.at(), marked `fetching` ('IR' or 'IR2') while that
        register still holds the previous instruction (D9): its bits are
        being fetched from memory and reach IR only at FETCH_IR."""
        enc = encoding.at(core, addr)
        if enc is not None:
            enc['fetching'] = {'FETCH_ADDR': 'IR', 'FETCH_MEMORY': 'IR',
                               'FETCH2_ADDR': 'IR2', 'FETCH2_MEMORY': 'IR2'}.get(state, '')
        return enc

    def _entry(self, n, addr, core):
        """(heading, words) for a cycle of exception n's entry, taken before
        the instruction at `addr` (named as walkthrough._entry_step names it):
        the entry is not an instruction, and the interrupted one waits."""
        name = type(core).exc_label(n)
        nxt = ' '.join(self.prog.asm_map.get(addr, '???').split())
        return (f"{name} exception entry",
                f"It is not an instruction: {nxt} (at {h32(addr)}) was interrupted before it ran, "
                f"and it runs after the handler returns.")

    def cycle_now(self, info, pre, post, text, core):
        e = self.words.explain(info, pre, post, text)
        k, n = info['index'], info['total']           # numbered from 0, as the cycle inspector does
        runs = f"; it runs cycles 0–{n - 1}" if n > 0 else ''   # the count is known once IR holds it
        phase = info['phase'].capitalize()
        if info.get('exception'):
            head, words = self._entry(int(info['exception']), info['insn_addr'], core)
            detail = [[3, s] for s in e['how']] + [[3, s if s.startswith('At the clock edge') else
                                                     "At the clock edge: " + s] for s in e['edge']]
            return {'head': head + f"   · cycle {k}" + (f" (of 0–{n - 1})" if n > 0 else ''),
                    'simple': f"Clock cycle {k} of the {head} ({info['state']}{runs}). {words} {e['what']}",
                    'detail': detail, 'timing': [], 'encoding': None}
        simple = f"Clock cycle {k} of this instruction ({info['state']}, {phase} phase{runs}). {e['what']}"
        detail = [[3, s] for s in e['how']] + [[3, s if s.startswith('At the clock edge') else
                                                 "At the clock edge: " + s] for s in e['edge']]
        sig = ' '.join(info['signals'])
        if sig:
            detail.append([3, "Control signals on: " + sig])
        return {'head': self.head(info['insn_addr'], text) + f"   · cycle {k}" + (f" (of 0–{n - 1})" if n > 0 else ''),
                'simple': simple, 'detail': detail, 'timing': [],
                'encoding': self._fetch_encoding(core, info['insn_addr'], info['state'])}

    def cycle_next(self, core, history=()):
        """The next clock cycle; `history` is the cycles run so far of this
        instruction (or exception entry), as the server keeps them."""
        st = core.next_state()
        phase, does = _state_next(st)
        k = core.cycle_index                          # the next cycle's number, from 0
        n = core.insn_total
        of = f"; it runs cycles 0–{n - 1}" if n > 0 else ''
        addr = core.insn_addr
        text = self.prog.asm_map.get(addr, '???')
        exc = history[0].get('exception') if history and core.in_exception_seq else 0
        if exc:
            head, words = self._entry(int(exc), addr, core)
            left = n - 1 - k
            remain = ("That is the last cycle of the entry; after it the handler's first instruction begins."
                      if left == 0 else
                      f"After it, {left} more cycle{'s' if left != 1 else ''} finish{'es' if left == 1 else ''} the entry.")
            return {'head': head + f"   · cycle {k}" + (f" (of 0–{n - 1})" if n > 0 else ''),
                    'simple': f"The next clock cycle (cycle {k}{of}) of the {head} is {st}: it will {does}. {words}",
                    'goes': remain, 'why': None, 'detail': [], 'timing': []}
        simple = f"The next clock cycle (cycle {k}{of}) is {st}, in the {phase.capitalize()} phase: it will {does}."
        remain = ''
        left = n - 1 - k
        if n > 0 and left == 0:
            remain = "That is the last cycle of this instruction; after it the next instruction's fetch begins."
        elif n > 0:
            remain = f"After it, {left} more cycle{'s' if left != 1 else ''} finish{'es' if left == 1 else ''} this instruction."
        return {'head': self.head(addr, text) + f"   · cycle {k}" + (f" (of 0–{n - 1})" if n > 0 else ''),
                'simple': simple, 'goes': remain, 'why': None, 'detail': [], 'timing': []}


# ── a whole explanation for the server's last action ─────────────────────────

def _changed_values(srv, before):
    """[[level, text]] for every register and flag that differs from `before`."""
    c = srv.core
    r0, r1 = before['regs'], list(c.regs)
    show = lambda i, v: h32(v) if i >= 13 else num(v)
    out = [[1, f"{REG_NAMES[i]}: {show(i, r0[i])} → {show(i, r1[i])}"]
           for i in range(16) if r0[i] != r1[i]]
    for k in 'NZCV':
        v = getattr(c, k)
        if before['flags'][k] != v:
            out.append([1, f"Flag {k}: {before['flags'][k]} → {v}"])
    return out


def _history_run(srv, ex, before):
    """The instruction the last step ran, from the server's cycle history."""
    c = srv.core
    addr = before['pc']
    text = srv.prog.asm_map.get(addr, '???')
    post = snap(c)
    hist = [h for h in srv.history if h['insn_addr'] == addr]
    cycles = [{'info': h, 'post': post} for h in hist]
    mem = None
    for h in hist:
        if h['state'] == 'EVALUATE_ADDRESS':
            mem = next((ch['new'] for ch in h['changes'] if ch['name'] == 'MAR'), None)
    pins = _pin_changes(srv)
    return Run(text, addr, before['snap'], post, cycles, srv.out_text[before['out']:], pins,
               halted=c.halted, mem_addr=mem, fault=srv.fault if c.halted else None)


def _pin_changes(srv):
    before = {p['pin']: p for p in srv.gpio_before}
    return [(p['pin'], before[p['pin']]['level'], p['level'], before[p['pin']]['dir'], p['dir'])
            for p in srv.gpio_pins()
            if p['pin'] in before and (p['level'], p['dir']) != (before[p['pin']]['level'], before[p['pin']]['dir'])]


def own_steps(srv):
    """The instruction count the toolbar shows (E3): at Level 1, where the
    built-in OS is hidden (step_over_os), only the program's own
    instructions, core.steps − srv.os_steps(); otherwise core.steps."""
    c = srv.core
    return c.steps - srv.os_steps() if srv.step_over_os else c.steps


def _own_before(srv, ex, before):
    """own_steps() when the last action began: from the action's record if
    the server keeps it there ('own_steps'), else from the count this module
    noted at the end of the previous explanation, when nothing has run since."""
    if before.get('own_steps') is not None:
        return before['own_steps']
    mark = getattr(ex, '_own_mark', None)
    if mark is not None and mark[0] == before['steps'] and mark[2] == srv.step_over_os:
        return mark[1]
    return None


def _after_stop(srv):
    """What the student can do where Run stopped (never Step after a halt:
    Step is off then)."""
    c = srv.core
    if srv.fault:
        return ''                              # the fault text below says it, once
    if c.halted:
        return "Press Reload to run it again, or Step back to look at its last steps."
    if srv.waiting_input:
        return "Type a key in the serial console, then Step (or Run) to carry on."
    return "Step from here to see each instruction explained."


def _stop_reason(srv):
    c = srv.core
    if srv.fault:
        return "because of a CPU fault"
    if c.halted:
        return "because the program finished"
    if srv.waiting_input:
        return "because getchar is waiting for you to type a key"
    if not c.in_insn and c.pc in srv.breakpoints:
        return "at a breakpoint, just before this line runs"
    if not c.in_insn and c.pc == srv.prog.main_addr:
        return "at the first line of main"
    return "because you pressed Pause"


def _pipe_now(srv, ex, before):
    """A pipeline cycle (B1).  On the RP2040 model an instruction's result is
    committed in its first Execute cycle, so the registers show it at once;
    a multi-cycle instruction then holds Execute for its remaining cycles."""
    c = srv.core
    v = srv.pipe.view()
    e = v.get('E')
    n = c.steps - before['steps'] if before is not None else 0
    if e is None:
        what = "Execute is empty: the first instruction is still being fetched."
    elif n:
        k = int(e.get('cycles') or 1)
        what = ("An instruction entered Execute. Its result is written at once, so the registers "
                "already show it" + (f"; it holds Execute for {k} cycles in all." if k > 1 else "."))
    else:
        k, total = int(e.get('k') or 1), int(e.get('cycles') or 1)
        what = (f"The instruction in Execute is still there: it has now held Execute for {k} of its {total} "
                "cycles. Its result was written when it entered Execute.")
    now = {'head': f"Pipeline cycle {v.get('cycle', '')}",
           'simple': "The pipeline moved on one clock cycle. " + what + " Here is what each stage holds now:",
           'detail': [], 'timing': [], 'pipe_stages': True}
    if n == 1 and before is not None:
        run = _history_run(srv, ex, before)
        now['detail'] = [[4, "The instruction that entered Execute: " + ex.say(run)]]
    return now


def _edit_now(srv):
    c = srv.core
    vals = []
    for name in sorted(srv.changed):
        if name in REG_NAMES:
            i = REG_NAMES.index(name)
            vals.append(f"{name} to {h32(c.regs[i]) if i >= 13 else num(c.regs[i])}")
        elif name in 'NZCV':
            vals.append(f"flag {name} to {getattr(c, name)}")
    pins = []
    last = srv.journal[-1] if getattr(srv, 'journal', None) else None
    if last is not None and len(last) == 3 and last[1] == 'gpio':
        pin, v = last[2]
        pins.append(f"pin GP{pin} to be driven {int(bool(v))} from outside, as a button or a wire would"
                    if v is not None else
                    f"pin GP{pin} to be driven by nothing from outside (its pull or the chip decides its level)")
    else:
        pins = [f"pin GP{p} to {'floating' if b is None else int(b)}" for p, _, b, _, _ in _pin_changes(srv)]
    items = vals + pins + (["some bytes of memory"] if srv.mem_changed else [])
    head = "You changed a value"
    if pins and not vals and not srv.mem_changed:      # C18: say it was a pin
        head = "You changed a pin" if len(pins) > 1 else f"You changed pin GP{pins[0].split()[1][2:]}"
    return {'head': head,
            'simple': (f"You set {_join(items)}. " if items else "You changed a value. ") +
                      "The program has not moved: the next instruction works with the new value.",
            'detail': [[1, "Step back undoes this too, and Reload puts everything back as the file says."]]}


_REG_INDEX = {**{f"R{i}": i for i in range(13)}, 'SP': 13, 'LR': 14, 'PC': 15}


def cycle_snaps(start, history, i):
    """The machine just before and just after cycle `i` of the instruction
    on hand, rebuilt from `start` (snap() when the instruction began) and
    the cycles' recorded changes: (pre, post), each with regs, flags and
    datapath as snap() has them."""
    def apply(sn, info):
        for ch in info['changes']:
            if ch['kind'] == 'reg' and ch['name'] in _REG_INDEX:
                sn['regs'][_REG_INDEX[ch['name']]] = ch['new']
            elif ch['kind'] == 'flag':
                sn['flags'][ch['name']] = ch['new']
            elif ch['kind'] == 'datapath':
                sn['datapath'][ch['name']] = ch['new']
    pre = dict(start, regs=list(start['regs']), flags=dict(start['flags']),
               datapath=dict(start['datapath']))
    for info in history[:i]:
        apply(pre, info)
    post = dict(pre, regs=list(pre['regs']), flags=dict(pre['flags']), datapath=dict(pre['datapath']))
    apply(post, history[i])
    return pre, post


def past_cycle(srv, i):
    """G1-a: Explain's words for an earlier cycle of the instruction on hand,
    picked in the cycle inspector: {kind: 'past_cycle', index, now, next: None},
    or None when there is no such cycle to tell."""
    c = srv.core
    if c is None or srv.insn_snap is None or not 0 <= i < len(srv.history):
        return None
    pre, post = cycle_snaps(srv.insn_snap, srv.history, i)
    info = srv.history[i]
    now = srv.explainer.cycle_now(info, pre, post, srv.prog.asm_map.get(info['insn_addr'], '???'), c)
    later = len(srv.history) - 1 - i
    now['simple'] = (f"Looking back: {later} cycle{'s' if later != 1 else ''} of this instruction "
                     f"{'have' if later != 1 else 'has'} run since this one. " + now['simple'] +
                     " Click the newest cycle in the cycle inspector, or step, to come back.")
    return {'kind': 'past_cycle', 'index': i, 'now': now, 'next': None}


def build(srv):
    """The explanation of the server's last user action: {kind, now, next}.
    Each section is {head, simple, detail: [[level, text]], …}; an
    instruction's section also has `encoding` (encoding.split()) and
    `timing` ([[level, text]]), shown after `detail` in that order (G2).
    See the module docstring."""
    c = srv.core
    ex = srv.explainer
    ex.decimal = bool(srv.step_over_os)               # set at Level 1 only (main.gd _send_options)
    before = srv.before
    kind = srv.step_kind
    pipe = srv.machine == 'm0plus'
    now = None
    if kind == 'load':
        if srv.skip_boot:
            simple = ("Nothing of your program has run yet. picosim's built-in OS has already started it, "
                      "so the next instruction is the first line of main.")
        else:
            simple = (f"Nothing has run yet. picosim starts the CPU at address {h32(FLASH_START)}, in its "
                      "built-in OS (at the start of flash), which sets things up and then calls your main. "
                      "Step through its 3 start-up instructions to see how a program begins, or press Skip "
                      "to main to start at your own first line.")
        now = {'head': "The program is loaded", 'simple': simple,
               'detail': [[1, f"SP = {h32(STACK_TOP)}: the stack starts just past the top of SRAM (its last "
                              f"byte is {h32(STACK_TOP - 1)}) and grows down, so the first push writes just "
                              "below it."],
                          [1, "Press Step instruction, key S (F10), to run the next instruction and see what it did."],
                          [3, "Press Step cycle, key C (F11), to run just one clock cycle of it instead."],
                          [3, "A real RP2040 first runs its boot ROM at 0x00000000, which starts the program "
                              "in flash; picosim leaves that out."]]}
    elif kind == 'run' and before is not None and in_os(before['pc']) and not srv.fault and \
            not c.in_insn and c.pc == srv.prog.main_addr:
        n = c.steps - before['steps']
        now = {'head': "Skipped to main",
               'simple': f"picosim's built-in OS ran its {n} start-up instruction{'s' if n != 1 else ''}: it "
                         "found the address of main and called it. The next instruction is the first line "
                         "of main.",
               'detail': [[3, f"That took {c.cycles - before['cycles']} datapath cycles."]]}
    elif kind == 'run':
        b0 = _own_before(srv, ex, before)
        n = own_steps(srv) - b0 if b0 is not None else c.steps - before['steps']
        mine = " of your program" if srv.step_over_os and b0 is not None else ''
        at = c.insn_addr if c.in_insn else c.pc
        head = "Run stopped: CPU fault" if srv.fault else "Run finished" if c.halted else "Run stopped"
        now = {'head': head,
               'simple': (f"Run ran {n} instruction{'s' if n != 1 else ''}{mine} by itself and stopped "
                          f"{_stop_reason(srv)}. " + _after_stop(srv)).strip(),
               'detail': [[3, f"That took {c.cycles - before['cycles']} datapath cycles."]] +
                         ([[1, "Registers that changed during the run:"]] +
                          [[lv, "  • " + t] for lv, t in _changed_values(srv, before['snap'])]
                          if _changed_values(srv, before['snap']) else []) +
                         ([[1, f"Stopped at {ex.inline(at, srv.prog.asm_map.get(at, ''))}."]]
                          if not c.halted else [])}
    elif kind == 'back':
        now = {'head': "Stepped back",
               'simple': "Everything is back as it was before the last step. The instruction below runs "
                         "again when you step.",
               'detail': [[1, "Registers, flags and the console went back too."],
                          [2, "So did memory and the pins."],
                          [1, "Values that went back:"]] +
                         [[lv, "  • " + t] for lv, t in _changed_values(srv, before['snap'])]}
    elif kind == 'goto':
        n = c.steps - (1 if c.in_insn else 0) - (srv.boot_steps if srv.skip_boot else 0)
        cyc = f", {c.cycle_index} clock cycle{'s' if c.cycle_index != 1 else ''} into it" if c.in_insn else ''
        now = {'head': f"Jumped to step {n + 1}{cyc}",
               'simple': "The program has run up to here exactly as if you had stepped it: registers, flags, memory "
                         "and the console are what they would be. Step on from here (or Step back) to carry on.",
               'detail': [[1, "Values that changed:"]] + [[lv, "  • " + t] for lv, t in _changed_values(srv, before['snap'])]}
    elif kind == 'edit':
        now = _edit_now(srv)
    elif kind in ('insn', 'step', 'cycle') and before is not None and c.halted and srv.fault is None \
            and not srv.waiting_input and c.cycles == before['cycles']:
        # A step after the program ended: nothing ran, and the PC sits on the
        # OS's halt loop, which never ran either.  Keep explaining the last
        # instruction that did run (the BKPT, or main's return at Level 1).
        last = (srv.explanation or {}).get('now') or {'head': '', 'simple': '', 'detail': []}
        said = "The program has already finished, so this step did nothing. Press Reload to start it over."
        simple = last.get('simple', '')
        now = dict(last, simple=simple if simple.startswith(said) else
                   f"{said} The last step was: {simple}".strip())
    elif kind in ('insn', 'step', 'cycle') and before is not None and \
            (srv.waiting_input or c.cycles == before['cycles']):
        now = {'head': ex.head(before['pc'], srv.prog.asm_map.get(before['pc'], '')),
               'simple': ("This is getchar's SVC #3: it cannot finish until you type a key, so the step "
                          "stopped here and waits." if srv.waiting_input else "Nothing ran."), 'detail': []}
    elif kind == 'cycle' and srv.history:
        info = srv.history[-1]
        text = srv.prog.asm_map.get(info['insn_addr'], '???')
        now = ex.cycle_now(info, before['snap'], snap(c), text, c)
        if info['last'] and info.get('exception'):
            now['simple'] += " That was the last cycle of the entry: the handler's first instruction runs next."
        elif info['last'] and srv.insn_before is not None:
            run = _history_run(srv, ex, srv.insn_before)
            now['simple'] += " That was the last cycle: the instruction is finished. " + ex.say(run)
    elif kind == 'call':
        call = ex.words_call_target(before['pc'], srv.prog.asm_map.get(before['pc'], ''), before['snap'])
        name = (ex.label(call[1]) or h32(call[1])) if call else "the function"
        run = Run(srv.prog.asm_map.get(before['pc'], '???'), before['pc'], before['snap'], snap(c),
                  out=srv.out_text[before['out']:], pins=_pin_changes(srv), whole_call=name, halted=c.halted)
        now = {'head': ex.head(before['pc'], run.text), 'simple': ex.say(run),
               'detail': [[1, a] for a in [ex.about(Run('bl', 0, before['snap'], before['snap']))] if a] +
                         [[1, "What changed:"]] + [[lv, "  • " + t] for lv, t in ex.changed_lines(run)]}
        ran = c.steps - before['steps']
        if srv.step_over_os and call and in_os(call[1]) and ran > 1 and not srv.running:
            now['simple'] += (f" That was one step for you, but the CPU ran {ran} instructions: the bl and "
                              f"{ran - 1} inside {name}, in picosim's built-in OS. The instruction count at the top "
                              "counts only your program's own lines, so it went up by 1.")
        if srv.running or (call and not c.in_insn and c.pc != call[0] and not c.halted):
            now['simple'] = (f"Step over started the call to {name}, but it stopped inside it "
                             f"{_stop_reason(srv)}.")
    elif kind == 'pipe':
        now = _pipe_now(srv, ex, before)
    elif before is not None:                      # insn, step
        run = _history_run(srv, ex, before)
        now = ex.instruction_now(run, c, pipe)
        if srv.step_over_os and not in_os(before['pc']) and c.halted and srv.fault is None:
            now['simple'] += " The OS then stopped the processor: the program is finished."
    if srv.fault:
        now = now or {'head': '', 'simple': '', 'detail': []}
        if kind not in ('call', 'run', 'pipe') and before is not None:
            now['simple'] = "This instruction did not finish: it stopped the program (below)."
        now['fault'] = f"The CPU stopped with a fault: {srv.fault.rstrip('.')}. {fault_words(srv.fault)}"

    # what comes next
    if c.halted:
        nxt = {'head': "Nothing comes next",
               'simple': "The processor has stopped, so there is no next step." if srv.fault is None else
                         "The processor stopped because of the fault.",
               'goes': "Press Reload to start the program again from the beginning." if srv.fault is None else None,
               'why': None, 'detail': []}
    elif srv.waiting_input or srv.needs_input():
        at = c.insn_addr if c.in_insn else c.pc
        if srv.step_over_os and in_os(at) and srv.stop_at is not None:
            at = srv.stop_at[0] - 4                   # Level 1: the program's own bl getchar line
        nxt = {'head': ex.head(at, srv.prog.asm_map.get(at, '')),
               'simple': "getchar is waiting for a key. Click in the serial console and type one: getchar "
                         "returns its character code in R0.",
               'goes': ("As soon as you type it, the program carries on by itself." if srv.running else
                        "After you type it, Step again (or press Run) to carry on."),
               'why': None, 'detail': []}
    elif c.in_insn and not pipe:
        nxt = ex.cycle_next(c, srv.history)
    else:
        run = ex.forecast(c, srv.prog.cpu.gpio, srv.inp, srv.step_over_os and not pipe, srv.prog.cpu)
        nxt = ex.instruction_next(run, c, pipe)
    try:
        ex._own_mark = (c.steps, own_steps(srv), srv.step_over_os)
    except Exception:
        ex._own_mark = None
    return {'kind': kind, 'now': now, 'next': nxt}
