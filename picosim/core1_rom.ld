/* Core 1's wait loop (core1_rom.s) in picosim's ROM, after the vector table
   (0x00000000-0x000000BF, built by the loader).  memmap.CORE1_BOOT. */
ENTRY(core1_boot)

MEMORY
{
    CORE1ROM (rx) : ORIGIN = 0x00000100, LENGTH = 0x100
}

SECTIONS
{
    .text : { *(.text*) *(.rodata*) } > CORE1ROM
}
