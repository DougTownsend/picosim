@ Title: Producer and consumer
@ About: Core 1 works out numbers and sends them through the FIFO; core 0 prints them.
@ Level: 3
@ Topics: FIFOs; Two cores
@ What to watch
@   Core 1 is the producer: it works out the Fibonacci numbers below 100
@   (each is the sum of the two before) and pushes each one into its FIFO,
@   then pushes 0 to say "no more". Core 0 is the consumer: it pops each
@   number and prints it.
@   Working out a number takes core 1 a few instructions; printing one takes
@   core 0 more. So core 1 gets ahead, and the numbers queue up in the FIFO:
@   up to 7 wait there at once in picosim. The FIFO holds 8 words; when it
@   is full, fifo_push waits until core 0 takes one out (FIFO_ST's RDY bit,
@   bit 1, is 0 until then). On a Pico, putchar sends over USB and is much
@   slower, so there the FIFO does fill and core 1 waits. A queue between
@   two workers that run at different speeds is the usual way to split a
@   job between the cores.
@   Watch core 1's R0 (the number) and the FIFO in the SIO panel.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make core 1 send the squares 1, 4, 9, ... 81 instead of the Fibonacci numbers. Core 0 does not change.
@ Expect: output "1 4 9 16 25 36 49 64 81\n"
@ Expect: mem32[made] = 9
@ Hint: keep n in a register and send n × n (MULS) for n = 1 to 9. The 0 at the end still says "no more".

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    SIO,     0xD0000000
        .equ    FIFO_ST, 0x50           @ bit 0 VLD: a word is waiting; bit 1 RDY: there is room
        .equ    FIFO_WR, 0x54
        .equ    FIFO_RD, 0x58

        .bss
        .align  2
made:   .space  4                       @ how many numbers core 1 sent

        .text
@ fifo_push: sends R0 to the other core (waits while the FIFO is full).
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
        wfe
        b       1b
2:      ldr     r0, [r3, #FIFO_RD]
        bx      lr

@ core1_main: the producer.  R4, R5 = the last two numbers; R6 = how many sent.
        .thumb_func
core1_main:
        push    {r4, r5, r6, lr}
        movs    r4, #0
        movs    r5, #1
        movs    r6, #0
next:
        mov     r0, r5
        bl      fifo_push               @ send this number
        adds    r6, #1
        adds    r0, r4, r5              @ the next one: the sum of the last two
        mov     r4, r5
        mov     r5, r0
        cmp     r5, #100
        blo     next
        ldr     r0, =made
        str     r6, [r0]
        movs    r0, #0
        bl      fifo_push               @ 0: no more numbers
        pop     {r4, r5, r6, pc}

@ print_num: prints R0 (0-99) in decimal.
        .thumb_func
print_num:
        push    {r4, lr}
        movs    r4, #0                  @ R4 = tens
1:      cmp     r0, #10
        blo     2f
        subs    r0, #10
        adds    r4, #1
        b       1b
2:      cmp     r4, #0
        beq     3f                      @ no tens digit for 0-9
        push    {r0, r1}
        mov     r0, r4
        adds    r0, #'0'
        bl      putchar
        pop     {r0, r1}
3:      adds    r0, #'0'
        bl      putchar
        pop     {r4, pc}

        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r0, =core1_main
        movs    r1, #0
        bl      launch_core1
        movs    r4, #0                  @ R4 = 1 after the first number
take:
        bl      fifo_pop                @ R0 = the next number, or 0 at the end
        cmp     r0, #0
        beq     done
        cmp     r4, #0
        beq     first
        push    {r0, r1}
        movs    r0, #' '
        bl      putchar
        pop     {r0, r1}
first:
        movs    r4, #1
        bl      print_num
        b       take
done:
        movs    r0, #'\n'
        bl      putchar
        movs    r0, #0
        pop     {r4, pc}
