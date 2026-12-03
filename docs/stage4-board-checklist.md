# Stage 4: what the board session still has to confirm

Stage 4 (exceptions, SysTick, NVIC, SCB, MSP/PSP, TIMER, UART0, the Pico 2
guard) is built from facts Level 5 already measured on a Pico:

| Fact | Source | picosim |
| --- | --- | --- |
| Entry 12 cycles, SVC + entry 13, SysTick 15 from zero | exceptions.json (D4) | `EXC_ENTRY_CYCLES`, `SVC_CYCLES`, `SYSTICK_PEND_DELAY` |
| Return 13 from the start of BX LR, tail-chain 11 | exceptions.json (D4) | `EXC_RETURN_CYCLES`, `TAIL_CHAIN_CYCLES` |
| A pend by a store is taken 2 instructions later; after CPSIE i, 1 | exceptions.json | `STORE_PEND_DELAY`, `CPSIE_DELAY` |
| Frames, EXC_RETURN, priorities (2 bits), nesting, disabled IRQ waits, SVC with PRIMASK escalates | exceptions.json | tests/test_exceptions.py |
| SysTick: COUNTFLAG, RVR = 0, wrap period, CVR write, CALIB 0x270F, CLKSOURCE 0 = 1 µs | systick.json (G) | `syst_update`, `scs_read` |
| MRS/MSR MSP while Thread runs on PSP | encodings-B5 replay | banked SPs; B5 now 6675/6675 match, known_differences.json empty |
| TIMER: 125.001 cycles per µs, TIMELR latches TIMEHR | timer.json (G) | picosim/timer.py |
| UART: 32-deep FIFOs, flag sequence 0x98 → 0x80 | uart.json (G) | picosim/uart.py |

Run `preflight` first, as at every board session.

## Still to measure (none of these blocks using Stage 4)

1. **Flash the two new examples** and watch them:
   `examples/11_systick.s` (prints `.....` over USB serial) and
   `examples/12_timer_blink.s` (LED on GP15 flips 6 times, a quarter second
   apart). They use the SDK's handler names (`isr_systick`, `isr_irq0`), so
   this also checks that the student's `.global isr_*` replaces the SDK's.
2. **TIMER alarm to handler.** G measured 7–13 cycles from "the alarm tick"
   to the handler's first load, less than picosim's 12-cycle entry. The
   difference is probably where G's tick is counted from. A D4-style case
   (stamp SysTick at the ALARM write and in the handler) would settle it.
3. **Interrupted LDM/STM/PUSH/POP.** On the chip, an interrupt part-way
   through one of them abandons it and restarts it after the handler
   (exceptions.json "interrupted"). picosim takes interrupts only between
   instructions, so the interrupt can come up to 9 cycles later than on the
   chip, and the stacked PC names the next instruction. Decide whether to
   model this. Architecturally both are allowed.
4. **UART on GP0/GP1** needs a USB-serial adapter (or a second Pico) on GP0.
   Check that 115200 baud (IBRD 67, FBRD 52) gives clean characters, and
   that picosim's BUSY time (10 × 16 × divisor cycles per character) matches.
5. **GPIO edge interrupt latency**, from a pin edge to the handler's first
   instruction, with and without the input synchroniser.
7. **GPIO synchroniser, driven edge** (added 2026-11-30, built on branch
   stage3-inside). Nothing may be wired to GP2. Run
   `python3 -m picosim.discover flashed --pins 2`. The routine
   `_flashed_gpio_drive` drives GP2 from SIO (a sharp edge, no analog pull)
   and reads GPIO_IN d cycles later, with the synchroniser on and bypassed,
   10 repeats per d. Result: `gpio.synchroniser_cycles_drive_rise/_fall`
   in hwfacts/peripherals/gpio_flashed.json. Then set `gpio.SYNC_CYCLES`
   (one value, or rise/fall separately if they really differ). The 2026-11-17
   pull sweep gave 3/2, but both edges were unsteady.
6. **Pico 2 guard.** With a Pico 2 in BOOTSEL, Flash should refuse and say
   why. Without a Pico 2, `tests/test_peripherals_stage4.py` checks it
   with a fake picotool.

## Not modelled (said in the guide)

- `CONTROL.nPRIV` (unprivileged Thread mode) is stored but not enforced.
- The MPU's registers are kept. Turning the MPU on stops with "not simulated".
- PROC1's GPIO interrupt line goes to core 1 (Stage 5).
- WFI/WFE with nothing enabled that could wake the core goes straight on.
  The chip did the same in B1, and on a Pico running the SDK its own USB and
  timer interrupts wake it at once.
