@ Title: Bytes and words
@ About: Reads a word of memory as bytes and halfwords, and shows zero and sign extension.
@ Level: 2
@ Topics: Loads and stores; Memory and addresses; Hex, binary and ASCII
@ What to watch
@   Every byte of memory has its own address. A word is 4 bytes, stored
@   lowest byte first (little-endian): 0x12345678 is 78 56 34 12. Open the
@   Memory tab and Go to "value" to see it.
@   LDRB loads 1 byte and LDRH 2 bytes, and both fill the rest of the
@   register with 0s (zero extension). LDRSB copies the byte's top bit
@   instead (sign extension): the byte 0xF2 becomes 0x000000F2 (242) or
@   0xFFFFFFF2 (-14). Hover over R2 and R3 after those lines.
@   The offset in [R1, #4] counts bytes. The instruction stores it divided by
@   the size (4 / 4 = 1 for LDR), so an LDR offset must be a multiple of 4.
@   Alignment: a word must start at an address that is a multiple of 4, a
@   halfword at a multiple of 2. Try it: put adds r1, #2 just before
@   ldr r0, [r1] and Reload: the program stops with a fault, as on a Pico.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Store the low half of R3 (0xC3D4) over the top half of value, so value becomes 0xC3D45678.
@ Expect: mem32[value] = 0xC3D45678
@ Expect: mem8[value + 2] = 0xD4
@ Hint: STRH stores bits 15-0 of a register. The top half of value starts at value + 2.

        .syntax unified
        .cpu cortex-m0plus
        .thumb

main:
        push    {r7, lr}
        ldr     r1, =value      @ R1 = the address of value (0x20000000)

        @ 1. One word, four bytes
        ldr     r0, [r1]        @ R0 = 0x12345678: all 4 bytes as one word
        ldrb    r2, [r1]        @ R2 = 0x78, the byte at value + 0 (the lowest)
        ldrb    r2, [r1, #3]    @ R2 = 0x12, the byte at value + 3 (the highest)
        ldrh    r2, [r1, #2]    @ R2 = 0x1234, the 2 bytes at value + 2 and + 3

        @ 2. The same byte, zero-extended and sign-extended
        movs    r2, #8          @ LDRSB has no #offset form: the offset goes in R2
        ldrsb   r3, [r1, r2]    @ R3 = 0xFFFFFFF2 = -14: bit 7 (a 1) is copied up
        ldrb    r2, [r1, r2]    @ R2 = 0x000000F2 = 242: the top 24 bits are 0

        @ 3. The offset counts bytes
        ldr     r3, [r1, #4]    @ R3 = 0xA1B2C3D4, the word at value + 4
                                @ (the instruction stores 4 / 4 = 1)

        movs    r0, #0
        pop     {r7, pc}

        .data
value:  .word   0x12345678      @ in memory: 78 56 34 12
next:   .word   0xA1B2C3D4      @ in memory: D4 C3 B2 A1
small:  .byte   0xF2            @ 242 unsigned, or -14 signed
