@ Title: SysTick interrupts
@ About: The SysTick timer interrupts the program every millisecond; its handler counts the ticks while main sleeps.
@ Level: 3
@ Topics: Interrupts, timers and UART
@ What to watch
@   SysTick counts the processor's clock down from RVR to 0, over and over.
@   With TICKINT set, reaching 0 makes the SysTick exception (number 15)
@   pending, and at the end of the instruction that is running the
@   processor stops what it is doing and runs isr_systick instead.
@   Step until the handler starts: the cycle view shows the exception entry
@   (EXCEPTION_CHECK, the 8 STACK states that save R0-R3, R12, LR, the PC and
@   xPSR, then VECTOR_READ) and LR holds 0xFFFFFFF9, an EXC_RETURN value.
@   The handler's bx lr sees that value and returns from the exception: the
@   UNSTACK states put everything back and main goes on where it was.
@   main sleeps in WFI between ticks: the core stops until the next
@   interrupt (time jumps ahead in picosim).
@   The handler is found by its name, isr_systick, as in the Pico SDK: it
@   must be .global, with .thumb_func before it.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Make it tick every 2 ms instead of every 1 ms, and still wait for 5 ticks.
@ Expect: mem32[reload] = 249999
@ Expect: mem32[ticks] = 5
@ Expect: output ".....\n"
@ Hint: RVR + 1 clock cycles make one tick. The clock is 125 MHz: 125,000 cycles a millisecond.

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    SYST_CSR, 0xE000E010    @ SysTick control: ENABLE, TICKINT, CLKSOURCE
        .equ    SYST_RVR, 0xE000E014    @ the reload value
        .equ    SYST_CVR, 0xE000E018    @ the current count (any write clears it)
        .equ    PERIOD,   125000        @ cycles in 1 ms at 125 MHz

        .data
ticks:  .word   0                       @ the handler adds 1 here every tick
reload: .word   0                       @ RVR as the program set it (for the check)

        .text
@ The SysTick handler: an ordinary function, called by the hardware.
        .global isr_systick
        .thumb_func
isr_systick:
        ldr     r0, =ticks
        ldr     r1, [r0]
        adds    r1, #1
        str     r1, [r0]
        bx      lr              @ LR = EXC_RETURN: this returns from the exception

        .global main
        .thumb_func
main:
        push    {r4, r5, r6, lr}
        ldr     r4, =SYST_CSR
        ldr     r0, =PERIOD - 1
        str     r0, [r4, #4]    @ RVR = PERIOD - 1: one tick every PERIOD cycles
        ldr     r1, [r4, #4]
        ldr     r2, =reload
        str     r1, [r2]        @ keep it for the check
        movs    r0, #0
        str     r0, [r4, #8]    @ CVR = 0: start from the top
        movs    r0, #7
        str     r0, [r4]        @ CSR = ENABLE | TICKINT | CLKSOURCE (the 125 MHz clock)

        ldr     r5, =ticks
        movs    r6, #0          @ R6 = the ticks seen so far
wait:
        wfi                     @ sleep until an interrupt
        ldr     r0, [r5]
        cmp     r0, r6
        beq     wait            @ woken by something else: sleep again
        mov     r6, r0
        movs    r0, #'.'
        bl      putchar         @ one dot per tick
        cmp     r6, #5
        blt     wait

        movs    r0, #0
        str     r0, [r4]        @ SysTick off
        movs    r0, #'\n'
        bl      putchar
        pop     {r4, r5, r6, pc}
