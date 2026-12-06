@ Title: Blink faster
@ About: Flips an LED pin nine times; you add a second LED, then make the loop faster in real Pico cycles.
@ Level: 4
@ Topics: Performance formulas; GPIO: controlling pins; The stack and functions
@ What to watch
@   Every flip calls led_flip, which sets the pin up again before it flips
@   it. Show the CPU diagram on the 2-stage pipeline and step through one
@   call. Not every store costs the same on the RP2040:
@   - GPIO15_CTRL is in IO_BANK0, on the slow APB bus: a store there takes
@     5 Pico cycles (a load 4), measured on a real chip.
@   - The SIO registers (0xD0000000 up) have the M0+'s own single-cycle
@     port: a store there takes 1 Pico cycle.
@   - A BL takes 3 Pico cycles, a BX 2, and a taken BNE 2 (the pipeline
@     refills after each of them).
@   Open the Performance window (F2) to see where the cycles go.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make GP14 flip together with GP15 (set it up the same way), so that both end as outputs and high. Keep all nine flips: each one is a blink. Then try the Stretch goals: the same result in fewer Pico cycles.
@ Expect: R1 = 0x0000C000
@ Expect: R2 = 0x0000C000
@ Hint: GP14's mask is 1 << 14, and its CTRL register is 8 bytes before GP15's. For the Stretch goals, one at a time: a pin needs setting up only once; a BL and BX cost 5 Pico cycles a call; and a loop that always runs 9 times can be written out 9 times.
@ Stretch: Pico cycles <= 160
@ Stretch: Pico cycles <= 80
@ Stretch: Pico cycles <= 50

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    GPIO15_CTRL, 0x4001407C @ IO_BANK0 (APB): what drives GP15
        .equ    SIO_OUT,     0xD0000010 @ SIO: every pin's output level
        .equ    SIO_OUT_XOR, 0xD000001C @ SIO: write a 1 bit to flip that pin
        .equ    SIO_OE,      0xD0000020 @ SIO: which pins are outputs
        .equ    SIO_OE_SET,  0xD0000024 @ SIO: write a 1 bit to make that pin an output

main:
        push    {r4, lr}
        movs    r4, #9          @ R4 = flips still to do
loop:
        bl      led_flip
        subs    r4, #1
        bne     loop            @ taken 8 times: 2 Pico cycles each, 1 the last time

        ldr     r0, =SIO_OUT
        ldr     r1, [r0]        @ R1 = every pin's output level (GP15 is bit 15)
        ldr     r0, =SIO_OE
        ldr     r2, [r0]        @ R2 = which pins are outputs
        movs    r0, #0
        pop     {r4, pc}

@ led_flip: set GP15 up as an output, then flip it.
led_flip:
        ldr     r0, =GPIO15_CTRL
        movs    r1, #5          @ function 5: the SIO drives the pin
        str     r1, [r0]        @ an APB store: 5 Pico cycles
        ldr     r0, =SIO_OE_SET
        ldr     r1, =1 << 15    @ GP15's bit
        str     r1, [r0]        @ make GP15 an output: SIO, 1 Pico cycle
        ldr     r0, =SIO_OUT_XOR
        str     r1, [r0]        @ flip GP15: SIO, 1 Pico cycle
        bx      lr
