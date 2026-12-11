@ Title: A race between the cores
@ About: Both cores add 1 to the same counter 1000 times, and the total comes out short of 2000.
@ Level: 3
@ Topics: Spinlocks and races; Two cores
@ What to watch
@   Each core runs the same three instructions 1000 times:
@       ldr r0, [r3]    @ read the counter
@       adds r0, #1     @ add 1 in a register
@       str r0, [r3]    @ write it back
@   This is not one step but three, and the other core can run in between.
@   If both cores read the same value (say 41) before either writes, both
@   write 42: two adds, but the counter went up by only 1. That is a race.
@   Run it to the end: count is less than 2000. picosim runs the two cores
@   in a fixed order, cycle by cycle, so it gives the same total every
@   time; on a Pico the total can change from run to run.
@   Step it with both cores on screen and watch for the step where one
@   core's STR writes the same value the other core just wrote.
@   The example "Fix the race with a spinlock" makes the three steps one.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make the total 2000 without a lock: the two loops must not run at the same time. Keep both cores adding 1000 each, and keep core 0 waiting for core 1's "done" word.
@ Expect: mem32[count] = 2000
@ Expect: R0 = 0xD0
@ Hint: core 1 cannot run before it is launched. Core 0 can run its loop first and launch core 1 after it. (First, change N to 10: is the total still short?)

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    N,       1000           @ adds by each core
        .equ    SIO,     0xD0000000
        .equ    FIFO_ST, 0x50           @ bit 0 VLD: a word is waiting to be read
        .equ    FIFO_WR, 0x54
        .equ    FIFO_RD, 0x58
        .equ    DONE,    0xD0           @ core 1's "I have finished" word

        .bss
        .align  2
count:  .space  4                       @ the shared counter, starts at 0

        .text
@ add_n: adds 1 to count, N times, with no lock.  Both cores run it.
        .thumb_func
add_n:
        ldr     r3, =count
        ldr     r2, =N
loop:
        ldr     r0, [r3]                @ read the counter
        adds    r0, #1
        str     r0, [r3]                @ write it back: the other core may have changed it meanwhile
        subs    r2, #1
        bne     loop
        bx      lr

        .thumb_func
core1_main:
        push    {r4, lr}
        bl      add_n
        ldr     r4, =SIO
        movs    r0, #DONE
        str     r0, [r4, #FIFO_WR]      @ tell core 0 we are done
        sev                             @ a FIFO write alone does not wake core 0
        pop     {r4, pc}

        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r0, =core1_main
        movs    r1, #0                  @ core 1's stack: the default, 0x20041000
        bl      launch_core1
        bl      add_n                   @ core 0 adds too, at the same time
        ldr     r4, =SIO
wait:
        ldr     r0, [r4, #FIFO_ST]      @ has core 1 finished?
        lsrs    r0, r0, #1              @ VLD (bit 0) into C
        bcs     got
        wfe                             @ not yet: sleep until core 1's SEV
        b       wait
got:
        ldr     r0, [r4, #FIFO_RD]      @ R0 = DONE: core 1 is finished, count is final
        pop     {r4, pc}
