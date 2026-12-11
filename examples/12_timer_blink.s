@ Title: Timer alarm blink
@ About: Blinks an LED from the TIMER's alarm interrupt: the same code, at the same speed, on the simulator and the Pico.
@ Level: 3
@ Topics: Interrupts, timers and UART; GPIO: controlling pins
@ What to watch
@   The TIMER counts microseconds. Writing ALARM0 arms an alarm: when the
@   count's low 32 bits reach it, the alarm fires and, with INTE bit 0 set,
@   raises TIMER_IRQ_0, which is IRQ 0 in the NVIC (enabled by NVIC_ISER).
@   The processor then runs isr_irq0, which flips the LED, clears the
@   interrupt in INTR (or it would fire again at once) and sets the next
@   alarm 250 ms later.
@   main just sleeps (WFI): picosim jumps ahead to the next alarm, so the
@   LED blinks in simulated time even though a quarter of a second is 31
@   million clock cycles. Unlike a delay loop, nothing here depends on how
@   fast the processor runs instructions, so the Pico blinks at the same
@   rate.
@   Wiring: an LED and a resistor from GP15 to GND (see the Blink an LED
@   example to use another pin).
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Blink twice as fast, and still stop after 6 flips.
@ Expect: mem32[half] = 125000
@ Expect: mem32[flips] = 6
@ Hint: The next alarm is set in the handler: 250000 microseconds after this one.

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    LED_PIN,     15
        .equ    GPIO_CTRL,   0x40014004 + 8 * LED_PIN
        .equ    SIO_OE_SET,  0xD0000024
        .equ    SIO_OUT_XOR, 0xD000001C
        .equ    TIMER_ALARM0, 0x40054010
        .equ    TIMER_INTR,   0x40054034   @ write 1 to clear an alarm's interrupt
        .equ    TIMER_INTE,   0x40054038   @ which alarms interrupt
        .equ    TIMER_RAWL,   0x40054028   @ the time in microseconds (low 32 bits)
        .equ    NVIC_ISER,    0xE000E100   @ write 1 to enable an IRQ
        .equ    HALF_PERIOD,  250000       @ microseconds between flips

        .data
flips:  .word   0
next:   .word   0                       @ when the next alarm goes off
half:   .word   HALF_PERIOD             @ the time between flips (for the check)

        .text
        .global isr_irq0                @ TIMER_IRQ_0 is IRQ 0
        .thumb_func
isr_irq0:
        ldr     r0, =TIMER_INTR
        movs    r1, #1
        str     r1, [r0]                @ clear alarm 0's interrupt
        ldr     r0, =SIO_OUT_XOR
        ldr     r1, =1 << LED_PIN
        str     r1, [r0]                @ flip the LED
        ldr     r0, =flips
        ldr     r1, [r0]
        adds    r1, #1
        str     r1, [r0]
        cmp     r1, #6
        bge     done                    @ 6 flips: no more alarms
        ldr     r0, =next
        ldr     r1, [r0]
        ldr     r2, =HALF_PERIOD
        adds    r1, r2
        str     r1, [r0]
        ldr     r0, =TIMER_ALARM0
        str     r1, [r0]                @ arm the next alarm
done:
        bx      lr

        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r0, =GPIO_CTRL
        movs    r1, #5                  @ SIO drives the LED's pin
        str     r1, [r0]
        ldr     r0, =SIO_OE_SET
        ldr     r1, =1 << LED_PIN
        str     r1, [r0]

        ldr     r0, =TIMER_INTE
        movs    r1, #1
        str     r1, [r0]                @ alarm 0 interrupts
        ldr     r0, =NVIC_ISER
        str     r1, [r0]                @ IRQ 0 enabled in the NVIC
        ldr     r0, =TIMER_RAWL
        ldr     r1, [r0]
        ldr     r2, =HALF_PERIOD
        adds    r1, r2                  @ the first alarm: a quarter second from now
        ldr     r0, =next
        str     r1, [r0]
        ldr     r0, =TIMER_ALARM0
        str     r1, [r0]

        ldr     r4, =flips
wait:
        wfi                             @ sleep until an interrupt
        ldr     r0, [r4]
        cmp     r0, #6
        blt     wait
        pop     {r4, pc}
