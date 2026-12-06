@ Title: Fix the race with a spinlock
@ About: The same two counting loops as the race, with a spinlock around each add: the total is 2000.
@ Level: 3
@ Topics: Spinlocks and races; Two cores
@ What to watch
@   The RP2040 has 32 spinlocks in the SIO, at 0xD0000100 (lock 0) to
@   0xD000017C (lock 31). Reading a lock claims it: the read gives a
@   non-zero value if the lock was free (now it is yours) and 0 if the other
@   core holds it. Writing anything to it lets it go.
@   Each add is now: claim lock 0 (try again while the read gives 0), then
@   read, add and write the counter, then release the lock. The other core
@   cannot claim the lock in between, so it cannot read the counter while
@   it is half-updated, and no add is lost: count = 2000.
@   Watch R1 after "ldr r1, [r5]": 1 (lock 0's bit) when the claim worked,
@   0 when the other core had it. Locking costs time: compare the cycle
@   count with the race example's.
@
@ What picosim checks when the program finishes (it passes as given)
@ Expect: mem32[count] = 2000
@ Expect: R0 = 0xD0
@
@ Try it: comment out the release ("str r1, [r5]"). What happens, and why?
@ (Pause the run and look at which core is waiting, and where.)

        .syntax unified
        .cpu cortex-m0plus
        .thumb

        .equ    N,         1000         @ adds by each core
        .equ    SIO,       0xD0000000
        .equ    FIFO_ST,   0x50         @ bit 0 VLD: a word is waiting to be read
        .equ    FIFO_WR,   0x54
        .equ    FIFO_RD,   0x58
        .equ    SPINLOCK0, 0xD0000100   @ read: claim lock 0; write: release it
        .equ    DONE,      0xD0         @ core 1's "I have finished" word

        .bss
        .align  2
count:  .space  4                       @ the shared counter, starts at 0

        .text
@ add_n: adds 1 to count, N times, holding lock 0 for each add.  Both cores run it.
        .thumb_func
add_n:
        ldr     r3, =count
        ldr     r2, =N
        ldr     r5, =SPINLOCK0
loop:
claim:
        ldr     r1, [r5]                @ try to claim lock 0
        cmp     r1, #0
        beq     claim                   @ 0: the other core holds it, try again
        ldr     r0, [r3]                @ only one core at a time gets here
        adds    r0, #1
        str     r0, [r3]
        str     r1, [r5]                @ any write releases the lock
        subs    r2, #1
        bne     loop
        bx      lr

        .thumb_func
core1_main:
        push    {r4, r5, r6, lr}
        bl      add_n
        ldr     r4, =SIO
        movs    r0, #DONE
        str     r0, [r4, #FIFO_WR]      @ tell core 0 we are done
        sev
        pop     {r4, r5, r6, pc}

        .global main
        .thumb_func
main:
        push    {r4, r5, r6, lr}
        ldr     r0, =core1_main
        movs    r1, #0
        bl      launch_core1
        bl      add_n
        ldr     r4, =SIO
wait:
        ldr     r0, [r4, #FIFO_ST]      @ has core 1 finished?
        lsrs    r0, r0, #1
        bcs     got
        wfe
        b       wait
got:
        ldr     r0, [r4, #FIFO_RD]      @ R0 = DONE
        pop     {r4, r5, r6, pc}
