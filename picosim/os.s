.syntax unified
.cpu cortex-m0plus
.thumb

/*
 * os.s — Minimal simulator operating system.
 *
 * Memory layout (the RP2040's, see memmap.py):
 *   0x10000000-0x100000FB  OS code (this file), at the start of flash
 *   0x100000FC-0x100000FF  "main pointer" — the simulator writes the Thumb
 *                          address of the user's main() here before starting.
 *   0x10000100-            User code and constants, in flash
 *   0x20000000-0x20041FFF  User variables (.data, .bss) and the stack, in SRAM;
 *                          SP starts at 0x20042000
 *
 * Execution flow:
 *   _start  →  reads main pointer from 0x100000FC  →  BLX to user main()
 *           →  when main() returns, executes BKPT #0 to halt the simulator.
 *
 * I/O stubs (Pico SDK compatible):
 *   putchar(r0)  — SVC #2: simulator prints r0 as an ASCII character
 *   getchar()    — SVC #3: simulator reads one ASCII character into r0
 *
 * These match the calling convention of the Pico SDK's putchar()/getchar()
 * so the same .s file runs unmodified on both the simulator and the Pico.
 *
 * In interactive mode the simulator keeps the prompt alive after a halt so
 * the user can still inspect registers and memory.
 */

.equ MAIN_PTR, 0x100000FC   /* where the simulator stores main's Thumb addr (memmap.MAIN_PTR) */

/* ── Boot entry point ──────────────────────────────────────────────────────── */

.text
.global _start
.type   _start, %function
_start:
    ldr  r0, =MAIN_PTR   /* r0 = &main_ptr                    */
    ldr  r0, [r0]         /* r0 = Thumb address of user main() */
    blx  r0               /* call main(); LR = return address  */

    /* main() returned — halt the simulator */
    bkpt #0

    /* Safety net: infinite loop (never reached in normal operation) */
.L_halt:
    b    .L_halt

/* Literal pool for the ldr r0, =MAIN_PTR above */
.pool

/* ── I/O stubs ─────────────────────────────────────────────────────────────── */

/*
 * int putchar(int c)   [r0 = character, returns r0 unchanged]
 * SVC #2: simulator writes chr(r0) to stdout.
 */
.global putchar
.type   putchar, %function
putchar:
    svc  #2
    bx   lr

/*
 * int getchar(void)   [returns character in r0, or -1 on EOF]
 * SVC #3: simulator reads one character from stdin into r0.
 */
.global getchar
.type   getchar, %function
getchar:
    svc  #3
    bx   lr

/* ── Benchmark markers ─────────────────────────────────────────────────────── */

/*
 * bench_start / bench_stop: mark a region of the program to time.  They do
 * nothing here (picosim counts the region's cycles itself); when the program
 * runs on a real RP2040 under Testing (picosim/hwtest/os_hw.s) they read the
 * chip's SysTick cycle counter.  Every register and flag is left unchanged.
 */
.global bench_start
.type   bench_start, %function
bench_start:
    bx   lr

.global bench_stop
.type   bench_stop, %function
bench_stop:
    bx   lr

/* ── Default exception handler ─────────────────────────────────────────────── */

/*
 * The vector table (in ROM at 0x00000000, built by the loader: memmap.py)
 * points every exception the program has no isr_ handler for here.  picosim
 * stops before running it and names the missing handler (it comes last
 * in this file so every other OS label keeps os_hw.s's offsets); on a Pico the
 * SDK's default handler stops at a breakpoint like this one.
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
