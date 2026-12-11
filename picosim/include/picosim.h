/* picosim.h: what a C program for picosim can use.
 *
 * picosim compiles C with the real ARM compiler (arm-none-eabi-gcc) and no C
 * library.  These functions are picosim's OS routines (picosim/os.s), the
 * same ones an assembly program calls with `bl putchar`.  The register names
 * are the RP2040's addresses (as in picosim/peripherals.s): writing one is a
 * `str` to that address, reading one is an `ldr`.
 */
#ifndef PICOSIM_H
#define PICOSIM_H

typedef unsigned int   uint32_t;
typedef int            int32_t;
typedef unsigned short uint16_t;
typedef short          int16_t;
typedef unsigned char  uint8_t;
typedef signed char    int8_t;

/* ── the OS's routines (os.s) ─────────────────────────────────────────────── */
int  putchar(int c);              /* print one character; returns it          */
int  getchar(void);               /* read one character (-1 when none is left) */
void bench_start(void);           /* mark the start of a region to time       */
void bench_stop(void);            /* ... and its end                          */
/* Start core 1 running entry(); stack_top 0 means 0x20041000 (SCRATCH_X).  */
void launch_core1(void (*entry)(void), uint32_t *stack_top);

/* ── registers ─────────────────────────────────────────────────────────────── */
#define PICOSIM_REG(addr)   (*(volatile uint32_t *)(addr))

/* RESETS: clear a bit in RESETS_RESET to take that block out of reset */
#define RESETS_RESET        PICOSIM_REG(0x4000C000)
#define RESETS_RESET_DONE   PICOSIM_REG(0x4000C008)
#define RESETS_IO_BANK0     (1u << 5)
#define RESETS_PADS_BANK0   (1u << 8)

/* IO_BANK0: GPIOn_CTRL picks what drives pin n (5 = SIO: the program) */
#define GPIO_CTRL(n)        PICOSIM_REG(0x40014004 + 8 * (n))
#define GPIO_FUNC_SIO       5

/* PADS_BANK0: pin n's pad (input enable, pull-up, pull-down) */
#define PADS_GPIO(n)        PICOSIM_REG(0x4001C004 + 4 * (n))
#define PADS_PDE            (1u << 2)
#define PADS_PUE            (1u << 3)
#define PADS_IE             (1u << 6)
#define PAD_PULL_UP         0x5A          /* input on + pull-up   */
#define PAD_PULL_DOWN       0x56          /* input on + pull-down */

/* SIO: one bit per pin */
#define SIO_CPUID           PICOSIM_REG(0xD0000000)   /* 0 on core 0, 1 on core 1 */
#define SIO_GPIO_IN         PICOSIM_REG(0xD0000004)
#define SIO_GPIO_OUT        PICOSIM_REG(0xD0000010)
#define SIO_GPIO_OUT_SET    PICOSIM_REG(0xD0000014)
#define SIO_GPIO_OUT_CLR    PICOSIM_REG(0xD0000018)
#define SIO_GPIO_OUT_XOR    PICOSIM_REG(0xD000001C)
#define SIO_GPIO_OE         PICOSIM_REG(0xD0000020)
#define SIO_GPIO_OE_SET     PICOSIM_REG(0xD0000024)
#define SIO_GPIO_OE_CLR     PICOSIM_REG(0xD0000028)
#define SIO_GPIO_OE_XOR     PICOSIM_REG(0xD000002C)
/* the short names the assembly examples use */
#define SIO_IN              SIO_GPIO_IN
#define SIO_OUT_SET         SIO_GPIO_OUT_SET
#define SIO_OUT_CLR         SIO_GPIO_OUT_CLR
#define SIO_OUT_XOR         SIO_GPIO_OUT_XOR
#define SIO_OE_SET          SIO_GPIO_OE_SET

/* SIO: the inter-core FIFOs */
#define SIO_FIFO_ST         PICOSIM_REG(0xD0000050)   /* bit 0 VLD: a word is waiting */
#define SIO_FIFO_WR         PICOSIM_REG(0xD0000054)   /* a word to the other core     */
#define SIO_FIFO_RD         PICOSIM_REG(0xD0000058)   /* a word from the other core   */

#endif
