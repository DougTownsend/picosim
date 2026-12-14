@ R3 performance: a plain countdown loop (4 M instructions), SysTick off.
@ The core's top speed: no I/O, no interrupts.
        .syntax unified
        .cpu cortex-m0plus
        .thumb
        .data
ticks:  .word   0
        .text
        .global isr_systick
        .thumb_func
isr_systick:
        ldr     r0, =ticks
        ldr     r1, [r0]
        adds    r1, #1
        str     r1, [r0]
        bx      lr
        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r4, =0xE000E010
        ldr     r0, =199
        str     r0, [r4, #4]
        movs    r0, #0
        str     r0, [r4, #8]
        movs    r0, #0
        str     r0, [r4]
        ldr     r3, =2000000
loop:
        subs    r3, #1
        bne     loop
        movs    r0, #0
        str     r0, [r4]
        pop     {r4, pc}
