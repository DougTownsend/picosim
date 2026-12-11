@ Title: FIFO ping-pong
@ About: The cores pass a number back and forth through the SIO FIFOs, and each adds 1 to it.
@ Level: 3
@ Topics: FIFOs; Two cores
@ What to watch
@   The SIO has two FIFOs, one each way, 8 words deep. On either core,
@   FIFO_WR (0xD0000054) writes to the other core and FIFO_RD (0xD0000058)
@   reads what the other core wrote. FIFO_ST (0xD0000050) says whether a
@   word is waiting (VLD, bit 0) and whether there is room (RDY, bit 1).
@   fifo_push waits for room, writes the word, then runs SEV. fifo_pop
@   sleeps in WFE until a word is waiting, then reads it. Writing to the
@   FIFO does not wake a core that is asleep in WFE (measured on an RP2040):
@   only SEV does. Take the SEV out and core 1 never wakes up.
@   Core 0 sends 0. Core 1 adds 1 and sends 1 back; core 0 prints it, adds
@   1 and sends 2; and so on. Core 0 sees the odd numbers, core 1 the even
@   ones. Watch R0 go up by 1 on each core in turn.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make core 0 print the even numbers 2468 instead: four rounds, still one digit each.
@ Expect: output "2468\n"
@ Expect: mem32[last] = 9
@ Hint: core 1's part does not change. Which number does core 0 send first, and how many rounds does it run?

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    SIO,     0xD0000000
        .equ    FIFO_ST, 0x50           @ bit 0 VLD: a word is waiting; bit 1 RDY: there is room
        .equ    FIFO_WR, 0x54           @ write: a word to the other core
        .equ    FIFO_RD, 0x58           @ read: a word from the other core
        .equ    ROUNDS,  5

        .bss
        .align  2
last:   .space  4                       @ the last number core 0 sent

        .text
@ fifo_push: sends R0 to the other core.
        .thumb_func
fifo_push:
        ldr     r3, =SIO
1:      ldr     r2, [r3, #FIFO_ST]
        lsrs    r2, r2, #2              @ RDY (bit 1) into C
        bcc     1b                      @ full: wait for room
        str     r0, [r3, #FIFO_WR]
        sev                             @ wake the other core if it sleeps in WFE
        bx      lr

@ fifo_pop: R0 = the next word from the other core (sleeps until one comes).
        .thumb_func
fifo_pop:
        ldr     r3, =SIO
1:      ldr     r2, [r3, #FIFO_ST]
        lsrs    r2, r2, #1              @ VLD (bit 0) into C
        bcs     2f
        wfe                             @ nothing yet: sleep until an event (SEV)
        b       1b
2:      ldr     r0, [r3, #FIFO_RD]
        bx      lr

@ core1_main: forever: take a number, add 1, send it back.
        .thumb_func
core1_main:
        bl      fifo_pop
        adds    r0, #1
        bl      fifo_push
        b       core1_main

        .global main
        .thumb_func
main:
        push    {r4, r5, r6, lr}
        ldr     r0, =core1_main
        movs    r1, #0
        bl      launch_core1
        movs    r4, #ROUNDS
        movs    r0, #0                  @ the first number
        bl      fifo_push
round:
        bl      fifo_pop                @ R0 = what core 1 sent back
        mov     r5, r0
        adds    r0, #'0'
        bl      putchar                 @ print it (one digit)
        adds    r0, r5, #1              @ add 1 and send it on
        ldr     r6, =last
        str     r0, [r6]
        bl      fifo_push
        subs    r4, #1
        bne     round
        movs    r0, #'\n'
        bl      putchar
        movs    r0, #0
        pop     {r4, r5, r6, pc}
