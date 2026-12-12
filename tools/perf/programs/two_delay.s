@ R3 performance: both cores in a 1,000,000-pass delay loop (C++ two-core loop).
        .syntax unified
        .cpu cortex-m0plus
        .thumb
        .text
        .global core1_entry
        .thumb_func
core1_entry:
        ldr     r3, =1000000
1:      subs    r3, #1
        bne     1b
2:      wfe
        b       2b
        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r0, =core1_entry
        movs    r1, #0
        bl      launch_core1
        ldr     r3, =1000000
1:      subs    r3, #1
        bne     1b
        pop     {r4, pc}
