@ Title: Two cores say hello
@ About: Core 0 starts core 1, and each core prints which core it is: its CPUID.
@ Level: 3
@ Topics: Two cores; Starting core 1
@ What to watch
@   The RP2040 has two processors, core 0 and core 1. Both run the same
@   code, from the same flash, with the same memory. At reset only core 0
@   runs your program; core 1 waits, asleep, in the boot ROM.
@   bl launch_core1 (R0 = the function core 1 runs, R1 = its stack, 0 for
@   the default) sends core 1 six words through the SIO FIFO. Step over it
@   (Level 2 and up) or step into it to watch the handshake.
@   Both cores then call the same function, hello. It reads CPUID
@   (0xD0000000), a register that gives 0 on core 0 and 1 on core 1, so the
@   same instructions print a different line on each core.
@   Core 0 then waits for core 1's "done" word in its FIFO before main
@   returns: the program ends when core 0's main returns, wherever core 1 is.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make core 1 print its line first and core 0 second.
@ Expect: output "I am core 1\nI am core 0\n"
@ Hint: core 0 knows core 1 has finished once its "done" word arrives. Core 0's bl hello can move to after that.

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    SIO,     0xD0000000     @ the SIO block: one copy for each core
        .equ    CPUID,   0x00           @ 0 on core 0, 1 on core 1
        .equ    FIFO_ST, 0x50           @ bit 0 VLD: a word is waiting to be read
        .equ    FIFO_WR, 0x54           @ write: a word to the other core
        .equ    FIFO_RD, 0x58           @ read: a word from the other core
        .equ    DONE,    0xD0           @ core 1's "I have finished" word

        .section .rodata
text:   .asciz  "I am core "

        .text
@ hello: prints "I am core N" and a new line, N = this core's CPUID.
@ Both cores run it: the code is shared, only CPUID differs.
        .thumb_func
hello:
        push    {r4, lr}
        ldr     r4, =text
print:
        ldrb    r0, [r4]
        cmp     r0, #0
        beq     number
        bl      putchar
        adds    r4, #1
        b       print
number:
        ldr     r4, =SIO
        ldr     r0, [r4, #CPUID]        @ R0 = 0 on core 0, 1 on core 1
        adds    r0, #'0'
        bl      putchar
        movs    r0, #'\n'
        bl      putchar
        pop     {r4, pc}

@ core1_main: the function core 1 runs once launch_core1 has started it.
        .thumb_func
core1_main:
        push    {r4, lr}
        bl      hello
        ldr     r4, =SIO
        movs    r0, #DONE
        str     r0, [r4, #FIFO_WR]      @ tell core 0 we are done
        sev                             @ and wake it, if it is asleep in WFE
        pop     {r4, pc}                @ core 1 returns: it sleeps for good

        .global main
        .thumb_func
main:
        push    {r4, lr}
        bl      hello                   @ core 0 says hello
        ldr     r0, =core1_main         @ R0 = what core 1 runs
        movs    r1, #0                  @ R1 = 0: core 1's stack at 0x20041000
        bl      launch_core1
        ldr     r4, =SIO
wait:
        ldr     r0, [r4, #FIFO_ST]
        lsrs    r0, r0, #1              @ VLD (bit 0) into C
        bcs     got
        wfe                             @ nothing yet: sleep until core 1's SEV
        b       wait
got:
        ldr     r0, [r4, #FIFO_RD]      @ R0 = DONE
        movs    r0, #0
        pop     {r4, pc}
