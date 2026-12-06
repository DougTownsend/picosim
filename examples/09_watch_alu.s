@ Title: Watch the ALU
@ About: Adds numbers that are too big for 32 bits and shows how the flags tell carry from overflow.
@ Level: 1
@ Topics: Hex, binary and ASCII; Flags and branches; Building blocks
@ What to watch
@   The same 32 bits can be read as an unsigned number or as a signed
@   (two's complement) one. After each ADDS, look at the flags:
@   C = 1 means the unsigned sum was too big for 32 bits (it carried out),
@   V = 1 means the signed sum was wrong (it overflowed). They are
@   different questions. N is bit 31 of the result, Z = 1 when it is 0.
@   Pick Signed in the Registers panel's menu to see the signed values.
@   At Level 3, click the ALU on the CPU diagram, open "Inside: show the
@   gates" and press Step cycle through an ADDS: each flag is made from gates.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Change part 3 so that its last ADDS sets both C and V (changing only that ADDS is not enough: R3 needs a different number first).
@ Expect: flags CV = 11
@ Hint: Both are 1 when two negative numbers (bit 31 = 1) add up to more than 32 bits can hold. R3 holds 0x80000000, the most negative 32-bit number, just before the SUBS. What is it plus itself?

        .syntax unified
        .cpu cortex-m0plus
        .thumb

main:
        push    {r7, lr}

        @ 1. A carry, but no overflow
        movs    r0, #2
        negs    r0, r0          @ R0 = 0 - 2 = -2, which is 0xFFFFFFFE
        movs    r1, #5          @ R1 = 5
        adds    r2, r0, r1      @ R2 = 0xFFFFFFFE + 5 = 0x00000003
                                @ unsigned: 4294967294 + 5 is too big: C = 1
                                @ signed:   -2 + 5 = 3 is right:        V = 0

        @ 2. ANDS changes only N and Z (C and V stay as they were)
        movs    r1, #0x0F
        movs    r2, #0xF0
        ands    r2, r1          @ R2 = 0xF0 AND 0x0F = 0: Z = 1, C still 1

        @ 3. An overflow, but no carry
        movs    r3, #1
        lsls    r3, r3, #31     @ R3 = 0x80000000 (1 moved up to bit 31)
        subs    r3, #1          @ R3 = 0x7FFFFFFF, the biggest signed number
                                @ (V = 1 here too: the smallest signed
                                @ number minus 1 does not fit)
        movs    r0, #0          @ the return value; set it now, because
                                @ MOVS changes N and Z too
        adds    r2, r3, #1      @ R2 = 0x7FFFFFFF + 1 = 0x80000000
                                @ unsigned: 2147483648 fits:             C = 0
                                @ signed:   2147483647 + 1 gives a
                                @ negative number, which is wrong: V = 1, N = 1

        pop     {r7, pc}
