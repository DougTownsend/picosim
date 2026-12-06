@ Title: Tour the datapath
@ About: Runs one of each kind of instruction, so you can follow each one cycle by cycle on the CPU diagram.
@ Level: 3
@ Topics: Cycle by cycle; Datapath diagram; Other instructions
@ What to watch
@   Show the CPU diagram and press Step cycle (C or F11) to run one clock
@   cycle at a time. The comment on each line below names the FSM states
@   that instruction runs, numbered from 0 as in the cycle inspector
@   and the guide. Every 16-bit instruction starts the same way: cycles 0-2
@   fetch it (FETCH_ADDR, FETCH_MEMORY, FETCH_IR) and cycle 3 is DECODE.
@   The 32-bit BL fetches its second half in cycles 3-5, so it decodes in
@   cycle 6. Check each one in the cycle inspector, and watch which
@   tri-state buffer drives the bus.
@   Every count here is in datapath cycles (the teaching multi-cycle
@   datapath's clock), not the real Pico's cycles.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make the loop go round three times, so that total = 140. Keep value = 10: the loop does the adding. Then try the Stretch goal: the same result in fewer datapath cycles.
@ Expect: mem32[total] = 140
@ Expect: mem32[value] = 10
@ Hint: The loop goes round again while R4 is below 40, and R4 is 60 after the second pass. For the Stretch goal: a BL takes 9 datapath cycles and a BX 6, but twice does its work in one 6-cycle ADDS.
@ Stretch: datapath cycles <= 135

        .syntax unified
        .cpu cortex-m0plus
        .thumb

main:
        push    {r4, lr}        @ PUSH, 2 registers: 0-3 fetch and DECODE,
                                @ 4 EVALUATE_ADDRESS (MAR = SP - 8), then
                                @ FETCH_OPERANDS and STORE_RESULT once per
                                @ register (5-8), 9 WRITEBACK (SP = SP - 8).
                                @ 10 cycles.
        ldr     r1, =value      @ literal LDR, 7 cycles ("Literal LDR and ADR"):
                                @ 4 EVALUATE_ADDRESS (Align(PC, 4) + offset),
                                @ 5 FETCH_OPERANDS (read the word),
                                @ 6 STORE_RESULT (R1 = 0x20000000).
        ldr     r0, [r1]        @ LDR, 7 cycles ("LDR: address, read,
                                @ writeback"): R0 = the word at R1 = 10.
        movs    r4, #0          @ operate, 6 cycles: 4 FETCH_OPERANDS (the
                                @ immediate into the ALU), 5 EXECUTE_COMMIT.
loop:
        bl      twice           @ BL, 9 cycles ("Fetching BL"): 0-2 fetch the
                                @ first half, 3-5 FETCH2_* the second, 6 DECODE,
                                @ 7 LINK (LR = return address + 1),
                                @ 8 EXECUTE_PC (PC = twice).
        adds    r4, r4, r0      @ operate, 6 cycles ("Operate instructions"):
                                @ 4 FETCH_OPERANDS, 5 EXECUTE_COMMIT writes R4
                                @ and the flags.
        cmp     r4, #40         @ CMP, 6 cycles: the same states, but at
                                @ cycle 5 only the flags load. No register
                                @ changes.
        blo     loop            @ B<cond>, 5 cycles ("Branches: taken and not
                                @ taken"): 4 EXECUTE_PC. Taken on the first pass
                                @ (R4 = 20 < 40): the PC loads loop. Not taken
                                @ on the second (R4 = 60): the PC keeps the
                                @ address of the next line, from the fetch.

        ldr     r1, =total
        str     r4, [r1]        @ STR, 7 cycles ("STR: address, data, write"):
                                @ 4 EVALUATE_ADDRESS (MAR = R1), 5 FETCH_OPERANDS
                                @ (R4 through the ALU into MDR), 6 STORE_RESULT
                                @ (memory writes MDR).
        movs    r0, #0
        pop     {r4, pc}        @ POP, 2 registers, 10 cycles: 4 EVALUATE_ADDRESS
                                @ (MAR = SP), 5-6 read R4, 7 read the saved LR,
                                @ 8 EXECUTE_PC (PC = it, bit 0 cleared),
                                @ 9 WRITEBACK (SP = SP + 8).

@ twice: R0 = R0 + R0.  A leaf function: it calls nothing, so it never saves LR.
twice:
        adds    r0, r0, r0      @ operate, 6 cycles
        bx      lr              @ BX, 6 cycles ("BX: indirect control flow"):
                                @ 4 FETCH_OPERANDS (read LR), 5 EXECUTE_PC
                                @ (PC = LR with bit 0 cleared).

        .data
value:  .word   10              @ R0 starts as this
total:  .word   0               @ main stores its result here
