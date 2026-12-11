@ Title: When cores share a memory bank
@ About: Core 0 times 64 loads with SysTick, alone, then while core 1 loads from another bank and from the same bank.
@ Level: 4
@ Topics: When cores share memory; Two cores
@ What to watch
@   The RP2040's 264 KB of SRAM is in six banks, and each bank answers one
@   access per clock cycle. The main 256 KB is striped: consecutive words
@   go to banks 0, 1, 2, 3, 0, 1, ... (address bits 3:2 pick the bank). So
@   shared and shared + 4 are in different banks, and shared and
@   shared + 16 are in the same one.
@   time_loads runs 64 LDRs from one address and returns the clock cycles
@   they took, read from SysTick (which counts down once per cycle).
@   Core 1 loads from shared + 16 over and over, with a NOP between loads.
@   Core 0 times its 64 loads three times:
@     alone        core 1 not started yet
@     other bank   from shared + 4: core 1 never uses that bank
@     same bank    from shared: core 1's loads use the same bank
@   When both cores want the same bank in the same cycle, one waits a
@   cycle. With equal priority (BUSCTRL_BUS_PRIORITY = 0, the default) the
@   core that bank served least recently goes first, so core 0, which loads
@   back to back, keeps losing to core 1's loads. Only the same bank costs
@   anything: a different word does not help, a different bank does.
@   picosim gives 153 cycles alone, 153 with core 1 in another bank and
@   194 in the same bank: 41 cycles lost. On a Pico, the same kind of test
@   took 153 cycles alone and, over several runs, a median of 52 more in the
@   same bank (measured). How much one run loses depends on how the two
@   loops happen to line up.
@
@ Your turn (picosim checks it when the program finishes)
@ Challenge: Give core 0 bus priority, so that its loads from the same bank take no longer than alone.
@ Expect: mem32[alone] = 153
@ Expect: mem32[other] = 153
@ Expect: mem32[same] = 153
@ Hint: BUSCTRL_BUS_PRIORITY is at 0x40030000; bit 0 (PROC0) gives core 0 priority. Store it before the timing starts. Then try 0x10 (PROC1, core 1 first): which count changes, and by how much?

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    SYST_CSR, 0xE000E010    @ SysTick control
        .equ    SYST_RVR, 0xE000E014    @ reload value
        .equ    SYST_CVR, 0xE000E018    @ the count, down by 1 each clock cycle

        .bss
        .align  4
shared: .space  32                      @ 8 words: banks 0, 1, 2, 3, 0, 1, 2, 3
alone:  .space  4                       @ core 0's cycles for 64 loads, alone
other:  .space  4                       @ ... while core 1 uses another bank
same:   .space  4                       @ ... while core 1 uses the same bank

        .text
@ time_loads: R0 = an address.  Loads it 64 times (8 x 8); returns the cycles in R0.
        .thumb_func
time_loads:
        push    {r4, r5, r6, lr}
        ldr     r1, =SYST_CVR
        movs    r5, #8
        ldr     r4, [r1]                @ the count before
1:      ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        ldr     r6, [r0]
        subs    r5, #1
        bne     1b
        ldr     r6, [r1]                @ the count after
        subs    r0, r4, r6              @ it counts down: before - after
        pop     {r4, r5, r6, pc}

@ core1_main: loads shared + 16 (the same bank as shared) for ever, with gaps.
        .thumb_func
core1_main:
        ldr     r2, =shared + 16
1:      ldr     r1, [r2]
        nop
        ldr     r1, [r2]
        nop
        ldr     r1, [r2]
        nop
        ldr     r1, [r2]
        nop
        b       1b

        .global main
        .thumb_func
main:
        push    {r4, lr}
        ldr     r1, =SYST_RVR
        ldr     r0, =0xFFFFFF
        str     r0, [r1]                @ count from the top: 2^24 - 1
        ldr     r1, =SYST_CSR
        movs    r0, #5
        str     r0, [r1]                @ ENABLE, processor clock, no interrupt

        ldr     r0, =shared
        bl      time_loads
        ldr     r1, =alone
        str     r0, [r1]

        ldr     r0, =core1_main
        movs    r1, #0
        bl      launch_core1            @ core 1 starts loading

        ldr     r0, =shared + 4         @ another bank
        bl      time_loads
        ldr     r1, =other
        str     r0, [r1]

        ldr     r0, =shared             @ the same bank as core 1's loads
        bl      time_loads
        ldr     r1, =same
        str     r0, [r1]
        movs    r0, #0
        pop     {r4, pc}
