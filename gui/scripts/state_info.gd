extends RefCounted
## The control unit's (FSM's) states on the multi-cycle datapath: what each
## one does, the control signals it asserts and which instructions use it.
## The user guide's "FSM states" topic is built from this file, and the cycle
## inspector shows each state's summary when you hover it.
##
## The facts come from picosim_core.cpp (the build_* functions that lay out
## each instruction's states); `picosim --cycle-table` / docs/cycles.md list
## every sequence and count.

## The six phases of the instruction cycle, in order, with the cycle
## inspector's chip for each and the states that belong to it.
const PHASES := [
	["FETCH", "F", "Read the instruction from memory into IR (and IR2).",
		["FETCH_ADDR", "FETCH_MEMORY", "FETCH_IR", "FETCH2_ADDR", "FETCH2_MEMORY", "FETCH2_IR"]],
	["DECODE", "D", "Work out what the instruction is and which states come next.", ["DECODE"]],
	["EVALUATE ADDRESS", "EA", "Compute a memory address with the address adder.", ["EVALUATE_ADDRESS"]],
	["FETCH OPERANDS", "FO", "Get the values the instruction works on: registers into the ALU, or memory into MDR.", ["FETCH_OPERANDS"]],
	["EXECUTE", "EX", "Do the work: the ALU computes, or the PC changes, or the OS is called.",
		["EXECUTE_COMMIT", "EXECUTE_PC", "SVC_CALL", "HALT"]],
	["STORE RESULT", "SR", "Put the result where it belongs: a register, memory, LR or the base register.",
		["STORE_RESULT", "LINK", "WRITEBACK"]],
]

const ORDER := ["FETCH_ADDR", "FETCH_MEMORY", "FETCH_IR", "FETCH2_ADDR", "FETCH2_MEMORY", "FETCH2_IR",
	"DECODE", "EVALUATE_ADDRESS", "FETCH_OPERANDS", "EXECUTE_COMMIT", "EXECUTE_PC", "STORE_RESULT",
	"LINK", "WRITEBACK", "SVC_CALL", "HALT",
	"EXCEPTION_CHECK", "EXC_ENTRY_SP", "STACK", "STACK_WRITE", "VECTOR_ADDRESS", "VECTOR_READ",
	"LOAD_HANDLER_PC", "EXC_RETURN_CHECK", "UNSTACK", "UNSTACK_LOAD", "RESUME", "TAIL_CHAIN"]

## name → {phase, summary (one line), rtl (what is loaded at the clock edge),
## signals, uses: [[instructions, what the state does for them], …], note}
const STATES := {
	"FETCH_ADDR": {
		"phase": "FETCH",
		"summary": "MAR ← PC, and the PC steps on to the next halfword.",
		"rtl": "MAR ← PC\nPC ← PC + 2",
		"signals": "GatePC  LD.MAR  PCINC=+2  PCMUX=INC  LD.PC",
		"uses": [["every instruction", "its first clock cycle"]],
		"note": "The PC drives the bus through GatePC so MAR can capture the address. In the same cycle the +2 incrementer feeds PC + 2 through PCMUX, so after this cycle the PC already points past the halfword being fetched.",
	},
	"FETCH_MEMORY": {
		"phase": "FETCH",
		"summary": "Memory is read at MAR: the instruction halfword goes into MDR.",
		"rtl": "MDR ← M[MAR]   (16 bits)",
		"signals": "MEM.EN  R/W=READ  LD.MDR",
		"uses": [["every instruction", "its second clock cycle"]],
		"note": "Nothing drives the bus: memory's data output goes straight into MDR.",
	},
	"FETCH_IR": {
		"phase": "FETCH",
		"summary": "IR ← MDR: the instruction is now where the FSM can read it.",
		"rtl": "IR ← MDR",
		"signals": "GateMDR  LD.IR",
		"uses": [["every instruction", "its third clock cycle"]],
		"note": "If IR's top five bits are 11101, 11110 or 11111 the instruction is 32 bits long, so the FSM goes on to FETCH2_ADDR for its second halfword; otherwise the next state is DECODE.",
	},
	"FETCH2_ADDR": {
		"phase": "FETCH",
		"summary": "Second fetch of a 32-bit instruction: MAR ← PC, PC ← PC + 2.",
		"rtl": "MAR ← PC\nPC ← PC + 2",
		"signals": "GatePC  LD.MAR  PCINC=+2  PCMUX=INC  LD.PC",
		"uses": [["BL, DMB, DSB, ISB, MRS, MSR", "the 32-bit instructions of the Cortex-M0+"]],
		"note": "The same as FETCH_ADDR, for the instruction's second halfword.",
	},
	"FETCH2_MEMORY": {
		"phase": "FETCH",
		"summary": "Memory is read at MAR: the second halfword goes into MDR.",
		"rtl": "MDR ← M[MAR]   (16 bits)",
		"signals": "MEM.EN  R/W=READ  LD.MDR",
		"uses": [["BL, DMB, DSB, ISB, MRS, MSR", ""]],
		"note": "",
	},
	"FETCH2_IR": {
		"phase": "FETCH",
		"summary": "IR2 ← MDR: IR and IR2 now hold the whole 32-bit instruction.",
		"rtl": "IR2 ← MDR",
		"signals": "GateMDR  LD.IR2",
		"uses": [["BL, DMB, DSB, ISB, MRS, MSR", ""]],
		"note": "The next state is DECODE.",
	},
	"DECODE": {
		"phase": "DECODE",
		"summary": "The FSM reads IR (and IR2) and sets up the states and selects that follow; nothing is stored.",
		"rtl": "(no register is loaded)",
		"signals": "the selects for the rest of the instruction, for example DR=R2  SR1=R0  SR2=R1  ALUK=ADD  SIZE=word  COND=EQ",
		"uses": [
			["every instruction", "its fourth cycle (seventh for a 32-bit one)"],
			["NOP, YIELD, WFE, WFI, SEV, DMB, DSB, ISB", "the last state: there is nothing more to do (WFI and WFE then sleep until an interrupt, if one could come)"],
			["CPSID i, CPSIE i", "the last state: PRIMASK is set or cleared here (it is not part of the datapath)"],
			["an undefined instruction", "the CPU stops here with a fault, as the Pico would"],
		],
		"note": "The signals listed in DECODE are what the FSM [i]prepares[/i]: register numbers (DR destination, SR1 / SR2 sources), mux selects, the ALU operation and the access size. It holds DR and SIZE for the rest of the instruction. No tri-state buffer is on, so the bus is idle.",
	},
	"EVALUATE_ADDRESS": {
		"phase": "EVALUATE ADDRESS",
		"summary": "The address adder computes base + offset; MAR ← the address.",
		"rtl": "MAR ← ADDR1MUX + ADDR2MUX",
		"signals": "ADDR1MUX=…  ADDR2MUX=…  GateADDR  LD.MAR  (SR1=… SR2=…)",
		"uses": [
			["LDR, STR, LDRB, STRB, LDRH, STRH, LDRSB, LDRSH", "base register (ADDR1MUX=SR1) or SP (ADDR1MUX=SP) plus an immediate (ZEXT(IR[…])×4, ×2 or ×1) or a second register (ADDR2MUX=SR2)"],
			["LDR Rd, =constant (literal)", "Align(PC,4) + ZEXT(IR[7:0])×4: the literal pool word"],
			["ADR", "Align(PC,4) + ZEXT(IR[7:0])×4; the sum is not loaded into MAR yet, it goes to the register in STORE_RESULT"],
			["PUSH", "SP − 4 × (number of registers): the lowest address written (ADDR2MUX=-4n)"],
			["POP, LDM, STM", "the base register itself (ADDR2MUX=0)"],
		],
		"note": "The address adder is separate from the ALU, so computing an address never disturbs the ALU's inputs.",
	},
	"FETCH_OPERANDS": {
		"phase": "FETCH OPERANDS",
		"summary": "The instruction's operands are fetched: registers into the ALU's A / B latches, memory into MDR, or store data into MDR.",
		"rtl": "ALU_A ← SR1;  ALU_B ← SR2 or immediate\n— or —  MDR ← M[MAR]\n— or —  MDR ← register (through the ALU)",
		"signals": "depends on the instruction (below)",
		"uses": [
			["ADDS, SUBS, MOVS, CMP, ANDS, LSLS, MULS, MOV, ADD SP … (operate)", "ALU_A ← SR1 and ALU_B ← SR2, or the immediate through SR2MUX (SR2MUX=IMM): LD.ALUA LD.ALUB. MOV, MVN, NEG, SXTB … use only B"],
			["LDR … (loads), and POP / LDM once per register", "MDR ← M[MAR] in the access size: MEM.EN R/W=READ LD.MDR (and IOSEL=IO for an I/O register: an address outside ROM, flash and SRAM)"],
			["STR … (stores), and PUSH / STM once per register", "MDR ← the register being stored, passed through the ALU: SR1=… ALUK=PASS GateALU LD.MDR (STORE ALIGN keeps only the byte or halfword for STRB / STRH)"],
			["BX, BLX", "ALU_A ← the register holding the target address: SR1=… LD.ALUA"],
		],
		"note": "",
	},
	"EXECUTE_COMMIT": {
		"phase": "EXECUTE",
		"summary": "The ALU computes, and the result is committed: DR ← result, flags ← N Z C V.",
		"rtl": "DR ← ALU(ALU_A, ALU_B)\nNZCV ← the ALU's flags   (if the instruction sets them)",
		"signals": "ALUK=…  GateALU  DR=…  LD.REG  LD.CC",
		"uses": [
			["ADDS, SUBS, ANDS, LSLS, MOVS … (operate)", "the result goes over the bus into the destination register, and LD.CC loads the flags for the S forms"],
			["CMP, CMN, TST", "only the flags change (LD.CC): no GateALU, no register is written"],
			["MOV, ADD (high registers), ADD SP, SXTB, REV …", "the register is written; the flags are not"],
			["MOV PC, Rm / ADD PC, Rm", "the result goes to the PC instead (CLR THUMB BIT, PCMUX=BUS, LD.PC): a branch"],
			["MRS Rd, <special register>", "GateSYS puts APSR, PRIMASK, CONTROL, MSP or PSP on the bus and Rd loads it. These registers are not drawn on the diagram"],
			["MSR <special register>, Rn", "Rn passes through the ALU onto the bus and the special register loads it (LD.SYS); MSR APSR sets the flags"],
		],
		"note": "This is where an operate instruction does its real work, in a single cycle: compute and write back together.",
	},
	"EXECUTE_PC": {
		"phase": "EXECUTE",
		"summary": "The PC changes: a branch, call or return goes to its target (a branch not taken loads the PC with its own value again, +0).",
		"rtl": "PC ← target",
		"signals": "PCMUX=ADDER or PCMUX=BUS, LD.PC (B<cond>: BranchTaken=1 → ADDER; 0 → PCINC=+0, PCMUX=INC)",
		"uses": [
			["B label", "PC ← PC + offset: the address adder (ADDR1MUX=PC, ADDR2MUX=SEXT(offset)×2) feeds PCMUX=ADDER. Here PC means the branch's own address + 4"],
			["B<cond> label (BEQ, BNE, BLT …)", "COND EVAL compares the flags with the condition and tells the FSM BranchTaken. 1: as B. 0: PCINC=+0 and PCMUX=INC, so LD.PC reloads the address of the next instruction"],
			["BL label", "PC ← PC + offset, after LINK has saved the return address"],
			["BX Rm, BLX Rm", "PC ← ALU_A (passed through the ALU) with bit 0 cleared by CLR THUMB (PCMUX=BUS). Bit 0 must be 1 (Thumb), or the CPU faults as the Pico would"],
			["POP {…, PC}", "PC ← MDR (the popped return address) with bit 0 cleared; MAR ← MAR + 4"],
		],
		"note": "",
	},
	"STORE_RESULT": {
		"phase": "STORE RESULT",
		"summary": "The result is stored: a loaded value into its register, or store data into memory.",
		"rtl": "DR ← LOAD EXT(MDR)\n— or —  M[MAR] ← MDR",
		"signals": "depends on the instruction (below)",
		"uses": [
			["LDR, LDRB, LDRH, LDRSB, LDRSH, LDR =constant", "DR ← MDR through LOAD EXT, which zero- or sign-extends a byte or halfword to 32 bits: LOAD EXT=… GateMDR DR=… LD.REG"],
			["STR, STRB, STRH", "M[MAR] ← MDR: MEM.EN R/W=WRITE (IOSEL=IO for an I/O register)"],
			["ADR", "DR ← the address adder's sum: GateADDR LD.REG"],
			["POP, LDM (once per register)", "the register ← MDR, and MAR ← MAR + 4 for the next word"],
			["PUSH, STM (once per register)", "M[MAR] ← MDR, and MAR ← MAR + 4 for the next word"],
		],
		"note": "",
	},
	"LINK": {
		"phase": "STORE RESULT",
		"summary": "LR ← the return address with bit 0 set, so the called function can come back.",
		"rtl": "LR ← PC | 1",
		"signals": "GatePC  SET THUMB BIT  LD.LR",
		"uses": [["BL, BLX", "before EXECUTE_PC changes the PC"]],
		"note": "The PC already points at the instruction after the call (it stepped on during fetch), which is exactly where the function must return to. Bit 0 = 1 marks it as Thumb code, so BX LR and POP {PC} can use it.",
	},
	"WRITEBACK": {
		"phase": "STORE RESULT",
		"summary": "The base register moves past the words transferred: SP ← SP ∓ 4n (PUSH / POP) or Rn ← Rn + 4n (STM / LDM).",
		"rtl": "SP ← SP − 4n   (PUSH)\nSP ← SP + 4n   (POP)\nRn ← Rn + 4n   (STM, LDM)",
		"signals": "ADDR1MUX=SP or SR1  ADDR2MUX=-4n or +4n  GateADDR  LD.SP or LD.REG",
		"uses": [["PUSH, POP, STM, LDM", "the last state. LDM skips it when the base register is in the list (it was just loaded)"]],
		"note": "n is the number of registers in the list. The address adder computes the new value, so the ALU is not needed.",
	},
	"SVC_CALL": {
		"phase": "EXECUTE",
		"summary": "Supervisor call: in the program, SVCall (exception 11) becomes pending and is taken right after; in picosim's OS (putchar, getchar) the service runs at once.",
		"rtl": "SVCall pending (program)\nor: the OS service runs (putchar, getchar)",
		"signals": "EXCEPTION",
		"uses": [["SVC #n in the program", "SVCall: exception entry follows (isr_svcall)"], ["SVC in picosim's OS", "#2 putchar, #3 getchar, #1 exit, #0 write"]],
		"note": "On a Pico, putchar and getchar do not use SVC at all, so picosim's OS calls run without an exception. An SVC in the program is a real SVCall: the next states are the exception entry. With PRIMASK set (or inside a handler of the same priority) the Pico escalates it to a HardFault, and picosim stops. A getchar with no key typed waits in this state.",
	},
	"EXCEPTION_CHECK": {
		"phase": "EXCEPTION",
		"summary": "At an instruction boundary an exception is pending, enabled and of higher priority than what runs: take it.",
		"rtl": "accept exception n (pending ← 0)",
		"signals": "EXCEPTION  INT.ACK",
		"uses": [["an interrupt or exception", "SysTick, PendSV, SVCall, IRQ n (TIMER, GPIO, UART …)"]],
		"note": "The interrupted instruction has finished. Exception entry is not an instruction: it is a step of its own. On the RP2040 it takes 12 clock cycles to the handler's first instruction (measured).",
	},
	"EXC_ENTRY_SP": {
		"phase": "EXCEPTION",
		"summary": "Make room for the 8-word frame: SP ← (SP − 32) rounded down to 8 bytes; MAR ← SP.",
		"rtl": "SP ← (SP − 32) & ~7\nMAR ← SP",
		"signals": "ADDR1MUX=SP  ADDR2MUX=−32  ALIGN8  GateADDR  LD.MAR  LD.SP",
		"uses": [["exception entry", "on the stack in use: MSP, or PSP in Thread mode with CONTROL.SPSEL = 1"]],
		"note": "If a word had to be skipped to reach 8-byte alignment, bit 9 of the stacked xPSR records it, so the return can put SP back exactly.",
	},
	"STACK": {
		"phase": "EXCEPTION",
		"summary": "STACK_R0, STACK_R1 … STACK_xPSR: MDR ← the next register of the frame.",
		"rtl": "MDR ← R0 / R1 / R2 / R3 / R12 / LR / return address / xPSR",
		"signals": "SR1=reg (GatePC, GatePSR)  LD.MDR",
		"uses": [["exception entry", "8 times, in frame order"]],
		"note": "The frame is R0, R1, R2, R3, R12, LR, the return address (the instruction that would have run next) and xPSR (flags, the interrupted exception number, the Thumb bit).",
	},
	"STACK_WRITE": {
		"phase": "EXCEPTION",
		"summary": "STACK_R0_WRITE … STACK_xPSR_WRITE: M[MAR] ← MDR; MAR ← MAR + 4.",
		"rtl": "M[MAR] ← MDR\nMAR ← MAR + 4",
		"signals": "MEM.EN  R/W=WRITE  MAR+4",
		"uses": [["exception entry", "8 memory writes, one per word of the frame"]],
		"note": "The stacking is a sequence of ordinary memory writes, not a magic instant change.",
	},
	"VECTOR_ADDRESS": {
		"phase": "EXCEPTION",
		"summary": "MAR ← VTOR + 4 × n: the address of exception n's entry in the vector table.",
		"rtl": "MAR ← VTOR + 4n",
		"signals": "GateVEC  LD.MAR",
		"uses": [["exception entry and tail-chaining", "SysTick: 15 × 4 = 0x3C; IRQ k: (16 + k) × 4"]],
		"note": "VTOR is 0x00000200 when main starts: the program's own vector table, in ROM (the Pico SDK's start-up points VTOR at the program's table the same way; the boot ROM's own table stays at 0x00000000). The loader fills it with the program's handlers, named as the Pico SDK names them: isr_systick, isr_pendsv, isr_svcall, isr_irq0 … isr_irq31.",
	},
	"VECTOR_READ": {
		"phase": "EXCEPTION",
		"summary": "MDR ← M[MAR]: read the handler's address.",
		"rtl": "MDR ← M[MAR]",
		"signals": "MEM.EN  R/W=READ  LD.MDR",
		"uses": [["exception entry and tail-chaining", "the vector table entry"]],
		"note": "Bit 0 of the entry must be 1 (Thumb): put .thumb_func before the handler's label.",
	},
	"LOAD_HANDLER_PC": {
		"phase": "EXCEPTION",
		"summary": "PC ← the handler's address; LR ← EXC_RETURN; IPSR ← n: Handler mode, on MSP.",
		"rtl": "PC ← MDR & ~1\nLR ← EXC_RETURN\nIPSR ← n",
		"signals": "GateMDR  CLR THUMB BIT  PCMUX=BUS  LD.PC  LD.LR  LD.IPSR",
		"uses": [["exception entry", "EXC_RETURN = 0xFFFFFFF9 (back to Thread on MSP), 0xFFFFFFFD (Thread on PSP) or 0xFFFFFFF1 (back to a handler)"]],
		"note": "The handler is ordinary Thumb code. It ends with bx lr: LR's EXC_RETURN value is what tells the processor to return from the exception.",
	},
	"EXC_RETURN_CHECK": {
		"phase": "EXCEPTION",
		"summary": "BX or POP put an EXC_RETURN value (0xFxxxxxxx) in the PC in Handler mode: return from the exception, or tail-chain.",
		"rtl": "check EXC_RETURN\nMAR ← the frame's address",
		"signals": "EXC_RETURN  LD.MAR",
		"uses": [["BX LR, POP {…, PC} in a handler", "the end of an exception handler"]],
		"note": "If another exception is pending and beats the priority the return would go back to, the processor tail-chains into it: the frame stays where it is (11 cycles on the RP2040, against 13 for a return).",
	},
	"UNSTACK": {
		"phase": "EXCEPTION",
		"summary": "UNSTACK_R0 … UNSTACK_xPSR: MDR ← M[MAR], the next word of the frame.",
		"rtl": "MDR ← M[MAR]",
		"signals": "MEM.EN  R/W=READ  LD.MDR",
		"uses": [["exception return", "8 memory reads"]],
		"note": "",
	},
	"UNSTACK_LOAD": {
		"phase": "EXCEPTION",
		"summary": "UNSTACK_R0_LOAD …: the register ← MDR; MAR ← MAR + 4.",
		"rtl": "reg ← MDR\nMAR ← MAR + 4",
		"signals": "GateMDR  DR=reg  MAR+4",
		"uses": [["exception return", "R0-R3, R12, LR; the return address and xPSR are kept for RESUME"]],
		"note": "",
	},
	"RESUME": {
		"phase": "EXCEPTION",
		"summary": "PC ← the return address, flags ← the stacked xPSR, SP ← past the frame: the interrupted code goes on.",
		"rtl": "PC ← stacked PC\nAPSR, IPSR ← stacked xPSR\nSP ← frame + 32 (+4)",
		"signals": "LD.PC  LD.PSR  LD.SP  PCMUX=BUS",
		"uses": [["exception return", "to Thread mode (MSP or PSP) or to the handler that was preempted"]],
		"note": "The whole return takes 13 clock cycles on the RP2040, from the start of BX LR to the next instruction (measured).",
	},
	"TAIL_CHAIN": {
		"phase": "EXCEPTION",
		"summary": "The next pending exception is taken at once, without unstacking and stacking again.",
		"rtl": "accept exception n (IPSR ← n follows)",
		"signals": "EXCEPTION  INT.ACK",
		"uses": [["the end of a handler with another exception pending", "then VECTOR_ADDRESS → VECTOR_READ → LOAD_HANDLER_PC"]],
		"note": "LR keeps the same EXC_RETURN: the frame saved for the first exception serves the second.",
	},
	"HALT": {
		"phase": "EXECUTE",
		"summary": "BKPT: the processor stops.",
		"rtl": "(the CPU halts)",
		"signals": "HALT",
		"uses": [["BKPT", "the built-in OS runs BKPT when your main returns, so this is how every program ends"]],
		"note": "After this the Registers panel shows Next state: HALTED. Press Reload to start again. On a real Pico, BKPT stops the CPU only when a debugger is attached; without one it causes a HardFault.",
	},
}

## Each kind of instruction's states after the shared fetch, and its total.
const SEQUENCES := [
	["Operate: ADDS, SUBS, MOVS, CMP, ANDS, LSLS, MULS, MOV, ADD SP, SXTB, REV …", "DECODE → FETCH_OPERANDS → EXECUTE_COMMIT", 6],
	["Load: LDR, LDRB, LDRH, LDRSB, LDRSH, LDR =constant", "DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT", 7],
	["Store: STR, STRB, STRH", "DECODE → EVALUATE_ADDRESS → FETCH_OPERANDS → STORE_RESULT", 7],
	["ADR", "DECODE → EVALUATE_ADDRESS → STORE_RESULT", 6],
	["B, B<cond>", "DECODE → EXECUTE_PC", 5],
	["BX", "DECODE → FETCH_OPERANDS → EXECUTE_PC", 6],
	["BLX", "DECODE → FETCH_OPERANDS → LINK → EXECUTE_PC", 7],
	["BL (32-bit)", "FETCH2_ADDR → FETCH2_MEMORY → FETCH2_IR → DECODE → LINK → EXECUTE_PC", 9],
	["PUSH, STM (n registers)", "DECODE → EVALUATE_ADDRESS → (FETCH_OPERANDS → STORE_RESULT) × n → WRITEBACK", "6 + 2n"],
	["POP, LDM (n registers)", "DECODE → EVALUATE_ADDRESS → (FETCH_OPERANDS → STORE_RESULT) × n → WRITEBACK; for PC the last pair is FETCH_OPERANDS → EXECUTE_PC; an LDM whose base register is in the list has no WRITEBACK (5 + 2n)", "6 + 2n"],
	["SVC", "DECODE → SVC_CALL", 5],
	["BKPT", "DECODE → HALT", 5],
	["NOP, YIELD, WFE, WFI, SEV, CPSID, CPSIE", "DECODE", 4],
	["DMB, DSB, ISB (32-bit)", "FETCH2_ADDR → FETCH2_MEMORY → FETCH2_IR → DECODE", 7],
	["MRS, MSR (32-bit)", "FETCH2_ADDR → FETCH2_MEMORY → FETCH2_IR → DECODE → EXECUTE_COMMIT", 8],
	["Exception entry (not an instruction)", "EXCEPTION_CHECK → EXC_ENTRY_SP → (STACK_reg → STACK_reg_WRITE) × 8 → VECTOR_ADDRESS → VECTOR_READ → LOAD_HANDLER_PC", 21],
	["Exception return (after BX LR or POP {PC} in a handler)", "EXC_RETURN_CHECK → (UNSTACK_reg → UNSTACK_reg_LOAD) × 8 → RESUME", "+ 18"],
	["Tail-chain (after BX LR, another exception pending)", "EXC_RETURN_CHECK → TAIL_CHAIN → VECTOR_ADDRESS → VECTOR_READ → LOAD_HANDLER_PC", "+ 5"],
]


## The entry for a state: STACK_R3 and STACK_R3_WRITE, UNSTACK_LR and
## UNSTACK_LR_LOAD share one entry per family.
static func key_of(state: String) -> String:
	if STATES.has(state):
		return state
	if state.begins_with("UNSTACK_"):
		return "UNSTACK_LOAD" if state.ends_with("_LOAD") else "UNSTACK"
	if state.begins_with("STACK_"):
		return "STACK_WRITE" if state.ends_with("_WRITE") else "STACK"
	return state


static func phase_of(state: String) -> String:
	state = key_of(state)
	return STATES[state]["phase"] if STATES.has(state) else ""


## One line for a tooltip: "DECODE (Decode phase) — …".
static func tooltip(state: String) -> String:
	state = key_of(state)
	if not STATES.has(state):
		return ""
	var e: Dictionary = STATES[state]
	return "%s (%s phase): %s" % [state, str(e["phase"]).capitalize(), e["summary"]]


## BBCode for one state, in the style of the component cards.
static func entry_bbcode(state: String, title_size := 17) -> String:
	var e: Dictionary = STATES[state]
	var dim := Palette.hex("dim")
	var head := Palette.hex("accent")
	var sig := Palette.hex("purple")
	var t := "[font_size=%d][b]%s[/b][/font_size]\n[color=%s]%s phase[/color]\n\n" % [
		title_size, state, dim, str(e["phase"]).capitalize()]
	t += "%s\n\n" % e["summary"]
	t += "[color=%s][b]At the clock edge[/b][/color]\n[code]%s[/code]\n\n" % [head, e["rtl"]]
	t += "[color=%s][b]Control signals[/b][/color]\n[color=%s][code]%s[/code][/color]\n\n" % [head, sig, e["signals"]]
	t += "[color=%s][b]Used by[/b][/color]\n" % head
	for u in e["uses"]:
		t += "• [b]%s[/b]" % u[0] + ("  [color=%s]— %s[/color]" % [Palette.hex("muted"), u[1]] if u[1] != "" else "") + "\n"
	if e["note"] != "":
		t += "\n" + str(e["note"]) + "\n"
	return t
