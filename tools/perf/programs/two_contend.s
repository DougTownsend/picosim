@ R3 performance: both cores PUSH/POP, LDM/STM and touch the APB in a loop,
@ so they clash on SRAM banks and the APB bridge (the arbiter and the
@ LDM/STM access hook are busy).
.syntax unified
.cpu cortex-m0plus
.thumb

.bss
.align 3
buf0: .space 64
buf1: .space 64
.text
.global core1_entry
.thumb_func
core1_entry:
    ldr  r5, =buf1
    ldr  r6, =0x40014000
    ldr  r7, =20000
1:
    push {r0-r4, lr}
    stmia r5!, {r0-r3}
    subs r5, #16
    ldmia r5!, {r0-r3}
    subs r5, #16
    ldr  r1, [r6]
    pop  {r0-r4}
    pop  {r3}
    nop                     @ one cycle more than core 0's loop: the phases drift
    subs r7, #1
    bne  1b
    sev
2:
    wfe
    b    2b
.global main
.thumb_func
main:
    push {r4-r7, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r5, =buf0
    ldr  r6, =0x40014000
    ldr  r7, =25000
1:
    push {r0-r3}
    stmia r5!, {r0-r3}
    subs r5, #16
    ldmia r5!, {r0-r3}
    subs r5, #16
    str  r1, [r6, #4]
    ldr  r1, [r6]
    pop  {r0-r3}
    subs r7, #1
    bne  1b
    wfe
    pop  {r4-r7, pc}
