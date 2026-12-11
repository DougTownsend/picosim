.syntax unified
.cpu cortex-m0plus
.thumb

/*
 * os_hw.s — picosim's built-in OS for a real RP2040 under Testing.
 *
 * Testing loads a program into the RP2040's SRAM through the debug port and
 * runs it there.  This file takes the place of os.s: every routine a program
 * can call starts at the same offset as in os.s, and it is linked at
 * 0x20020000 with the program at 0x20020100, so every code address on the
 * chip is the simulator's address + 0x10020000; data addresses are the same
 * (image.py checks this).  The routines only the chip runs are in .text.hw,
 * just below, at 0x2001FC00.
 *
 *   _start              the same as os.s (MAIN_PTR moves with the code)
 *   putchar / getchar   BKPT #2 / #3: the chip stops, the test runner does
 *                       the I/O (reads R0, or puts the next input in R0)
 *                       and returns to the caller, as picosim's SVC does
 *   bench_start / stop  read the SysTick counter into BENCH_TABLE; registers,
 *                       flags and the program's memory are left unchanged
 *
 * Built with --defsym TIMED=1 (image.build(timed=True)) for timing a program
 * that has no bench_start / bench_stop: every stretch of it between the OS
 * is a region.  The runner starts the chip at hw_go, which reads SysTick and
 * calls main; putchar and getchar read it before their BKPT and again after
 * it, and main's return reads it a last time.  Each pair goes into
 * BENCH_TABLE as bench_stop's do.
 *
 * BENCH_TABLE (in SRAM the program does not use, image.DATA_LIMIT):
 *   +0  number of regions recorded      +4  SysTick value at the last bench_start
 *   +8  [start, stop] SysTick values, 8 bytes per region (BENCH_MAX regions)
 */

.equ MAIN_PTR,    0x200200FC     /* os.s's 0x100000FC, moved with the code */
.equ SYST_CVR,    0xE000E018
.equ BENCH_TABLE, 0x2001E000     /* image.BENCH_TABLE */
.equ BENCH_MAX,   250

.text
.global _start
.type   _start, %function
_start:
    ldr  r0, =MAIN_PTR
    ldr  r0, [r0]
    blx  r0
    bkpt #0
.L_halt:
    b    .L_halt
.pool

.global putchar
.type   putchar, %function
putchar:
.ifdef TIMED
    b    hw_putchar
.else
    bkpt #2
.endif
    bx   lr

.global getchar
.type   getchar, %function
getchar:
.ifdef TIMED
    b    hw_getchar
.else
    bkpt #3
.endif
    bx   lr

.global bench_start
.type   bench_start, %function
bench_start:
    b    hw_bench_start

.global bench_stop
.type   bench_stop, %function
bench_stop:
    b    hw_bench_stop

/* ── Default exception handler ─────────────────────────────────────────────── */

/*
 * The vector table (in ROM at 0x00000000, built by the loader: memmap.py)
 * points every exception the program has no isr_ handler for here.  picosim
 * stops before running it and names the missing handler (it comes last
 * in os.s); on the chip it stops at this breakpoint, as the SDK's default
 * handler does.  The same offset as os.s's.
 */
.global isr_unhandled
.type   isr_unhandled, %function
isr_unhandled:
    bkpt #0

/* ── Starting core 1 (Stage 5) ─────────────────────────────────────────────── */

/*
 * void launch_core1(void (*entry)(void), uint32_t *stack_top)
 *   [r0 = entry, r1 = core 1's stack top (0: 0x20041000, the top of SCRATCH_X)]
 * The Pico SDK's multicore_launch_core1_raw(): send core 1's boot ROM loop the
 * words 0, 0, 1, VTOR, SP, entry through the SIO FIFO, each echoed back; a
 * wrong echo starts the sequence again.  Every write is followed by SEV (a
 * FIFO write alone wakes nobody: measured), and core 0 sleeps in WFE while it
 * waits for each echo, as the SDK does.  Core 1 uses core 0's vector table.
 * Real code, not a host call: it can be stepped through.  After the last
 * label so every other OS label keeps os_hw.s's offsets.
 */
.global launch_core1
.type   launch_core1, %function
launch_core1:
    push {r4-r7, lr}
    cmp  r1, #0
    bne  1f
    ldr  r1, =0x20041000
1:  ldr  r2, =0xE000ED08
    ldr  r2, [r2]               /* VTOR                                      */
    movs r3, #1
    orrs r0, r3                 /* the entry as a Thumb address              */
    sub  sp, #24                /* the six words, on the stack               */
    movs r3, #0
    str  r3, [sp, #0]
    str  r3, [sp, #4]
    movs r3, #1
    str  r3, [sp, #8]
    str  r2, [sp, #12]
    str  r1, [sp, #16]
    str  r0, [sp, #20]
    ldr  r4, =0xD0000000        /* SIO                                       */
    movs r5, #0                 /* which word                                */
2:  lsls r6, r5, #2
    mov  r7, sp
    ldr  r6, [r7, r6]
    cmp  r6, #0
    bne  4f
3:  ldr  r7, [r4, #0x50]        /* a 0: empty the incoming FIFO, then SEV    */
    lsrs r7, r7, #1
    bcc  5f
    ldr  r7, [r4, #0x58]
    b    3b
5:  sev
4:  ldr  r7, [r4, #0x50]        /* wait for room (RDY)                       */
    lsrs r7, r7, #2
    bcc  4b
    str  r6, [r4, #0x54]        /* FIFO_WR                                   */
    sev
6:  ldr  r7, [r4, #0x50]        /* wait for the echo (VLD), asleep           */
    lsrs r7, r7, #1
    bcs  7f
    wfe
    b    6b
7:  ldr  r7, [r4, #0x58]        /* FIFO_RD: the echo                         */
    adds r5, #1
    cmp  r7, r6
    beq  8f
    movs r5, #0                 /* wrong: start again                        */
8:  cmp  r5, #6
    bne  2b
    add  sp, #24
    pop  {r4-r7, pc}
.pool

.section .text.hw, "ax"

/* The SysTick read is the third instruction of both routines, so the time
 * between the two reads is the region plus a fixed overhead, which the
 * calibration test measures (an empty region). */
.macro SYSTICK_START            @ SysTick into BENCH_TABLE+4; all else unchanged
    push {r0, r1}
    ldr  r0, =SYST_CVR
    ldr  r0, [r0]               @ SysTick now (it counts down)
    ldr  r1, =BENCH_TABLE
    str  r0, [r1, #4]
    pop  {r0, r1}
.endm

.macro SYSTICK_STOP             @ the pair into the table; all else unchanged
    push {r0, r1}
    ldr  r0, =SYST_CVR
    ldr  r0, [r0]               @ SysTick now
    push {r2, r3}
    mrs  r3, apsr               @ keep the caller's flags
    ldr  r1, =BENCH_TABLE
    ldr  r2, [r1]               @ regions recorded so far
    cmp  r2, #BENCH_MAX
    bhs  1f                     @ table full: drop it
    adds r2, r2, #1
    str  r2, [r1]
    lsls r2, r2, #3             @ region n's pair is at +8n (n counted from 1)
    adds r1, r1, r2
    str  r0, [r1, #4]           @ stop
    ldr  r0, =BENCH_TABLE
    ldr  r0, [r0, #4]
    str  r0, [r1]               @ start
1:
    msr  apsr_nzcvq, r3
    pop  {r2, r3}
    pop  {r0, r1}
.endm

.type hw_bench_start, %function
hw_bench_start:
    SYSTICK_START
    bx   lr

.type hw_bench_stop, %function
hw_bench_stop:
    SYSTICK_STOP
    bx   lr

.ifdef TIMED
/* Every path from one SysTick read to the next costs the same as Table 81
 * counts it: after a read, LDR =, STR, POP {r0,r1} and a 2-cycle branch
 * (BX LR, or BLX r0 into main); before the next, the program's own call or
 * return, a B, PUSH {r0,r1}, LDR = and the reading LDR. */
.global hw_go
.type hw_go, %function
hw_go:                          @ the runner starts the chip here, r0 = main
    SYSTICK_START
    blx  r0
    b    hw_end                 @ main returns here

.type hw_putchar, %function
hw_putchar:
    SYSTICK_STOP
.global hw_putchar_bkpt
hw_putchar_bkpt:
    bkpt #2                     @ the runner prints R0 and continues
    SYSTICK_START
    bx   lr

.type hw_getchar, %function
hw_getchar:
    SYSTICK_STOP
.global hw_getchar_bkpt
hw_getchar_bkpt:
    bkpt #3                     @ the runner puts the next input in R0 and continues
    SYSTICK_START
    bx   lr

.type hw_end, %function
hw_end:
    SYSTICK_STOP
.global hw_end_bkpt
hw_end_bkpt:
    bkpt #0
.endif
.pool
