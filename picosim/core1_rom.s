.syntax unified
.cpu cortex-m0plus
.thumb

/*
 * core1_rom.s: core 1's wait loop, in picosim's ROM (Stage 5 T2, 2026-12-03).
 *
 * After reset core 1 runs the boot ROM, which waits for core 0 to send the
 * launch words 0, 0, 1, VTOR, SP, entry through the SIO FIFO, echoing each
 * one back, and then jumps to the entry with that VTOR and SP.  This is the
 * same sequence of instructions as the RP2040 boot ROM's own loop (ROM
 * 0x0134-0x018E, read from hwfacts/rom.bin; the boot ROM is BSD-3-Clause,
 * github.com/raspberrypi/pico-bootrom), so the handshake takes as many
 * cycles as on the chip.  What it does (and what campaign I measured,
 * hwfacts/dual_core.json):
 *
 *   * it first drains its incoming FIFO and pushes a 0;
 *   * each word it reads is echoed back before the next is read;
 *   * a 0 read at any point starts again (drain, push 0), so VTOR must
 *     not be 0;  a word other than 1 after the 0s starts again too;
 *   * every push is followed by SEV (a FIFO write alone wakes nobody);
 *   * while waiting it sleeps in WFE;
 *   * if the entry function returns, core 1 sleeps for good (WFI loop).
 *
 * Deep sleep (SCR.SLEEPDEEP, which the ROM sets while it waits) is not
 * modelled: picosim's WFE sleeps the same either way.
 */

.equ SIO, 0xD0000000
.equ SCB, 0xE000ED00

.text
.global core1_boot
.thumb_func
core1_boot:
    ldr  r4, =SIO
    ldr  r7, =SCB
    movs r1, #4
    str  r1, [r7, #0x10]        /* SCR.SLEEPDEEP while waiting               */
    b    drain

/* push: wait for room (asleep), send r0, SEV, then go on at r5 */
wait_rdy:
    wfe
push:
    ldr  r1, [r4, #0x50]        /* FIFO_ST                                   */
    lsrs r1, r1, #2             /* RDY (bit 1) into C                        */
    bcc  wait_rdy
    str  r0, [r4, #0x54]        /* FIFO_WR                                   */
    sev
    adds r6, r5, #1
    bx   r6

/* (re)start: empty the incoming FIFO, send 0, wait for 1 */
discard:
    ldr  r1, [r4, #0x58]        /* FIFO_RD                                   */
drain:
    ldr  r1, [r4, #0x50]
    lsrs r1, r1, #1             /* VLD (bit 0) into C                        */
    bcs  discard
    adr  r5, pop
    movs r0, #0
    bl   push                   /* send 0; r0 = the next word                */
    cmp  r0, #1
    bne  drain
    bl   push                   /* echo 1;    r0 = VTOR                      */
    str  r0, [r7, #8]           /* VTOR                                      */
    bl   push                   /* echo VTOR; r0 = SP                        */
    msr  msp, r0
    bl   push                   /* echo SP;   r0 = entry                     */
    adr  r5, go
    bl   push                   /* echo entry, then go                       */

.align 2
go:
    movs r1, #0
    str  r1, [r7, #0x10]        /* SCR back to 0                             */
    blx  r0                     /* core 1's entry                            */
asleep:
    wfi                         /* it returned: core 1 sleeps for good       */
    b    asleep

/* pop: wait for a word (asleep); a 0 starts again; else return it in r0 */
.align 2
pop:
    wfe
    ldr  r0, [r4, #0x50]
    lsrs r0, r0, #1
    bcc  pop
    ldr  r0, [r4, #0x58]
    cmp  r0, #0
    beq  drain
    bx   lr

.ltorg
