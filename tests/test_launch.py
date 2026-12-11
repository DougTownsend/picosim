"""
Stage 5 T2: core 1's boot ROM loop (picosim/core1_rom.s) and launch_core1
(picosim/os.s), with both cores stepped in turn (the one behind in RP2040
cycles goes next; T3's scheduler will do this for real).  The handshake is
the chip's (campaign I, hwfacts/dual_core.json; ROM 0x134-0x18E).
"""

import os
import tempfile
import unittest

from picosim.loader import load_program
from picosim.memmap import CORE1_BOOT, CORE1_STACK

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"


def _load(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'prog.s')
    with open(p, 'w') as f:
        f.write(HDR + text)
    prog = load_program(p)
    prog.run_to_main()
    return prog


def run_both(prog, limit=200000):
    """Step the core that is behind; a core asleep with nothing to wake it
    waits.  Ends when core 0 halts.  Returns the steps taken."""
    c0, c1 = prog.cpu.cores
    c1.parked = False
    for n in range(limit):
        if c0.halted:
            return n
        order = sorted((c for c in (c0, c1) if not c.halted), key=lambda c: c.m0_cycles)
        for c in order:
            before = (c.steps, c.m0_cycles, c.sleeping)
            c.step()
            if (c.steps, c.m0_cycles, c.sleeping) != before:
                break                       # it moved: next turn
        else:
            raise AssertionError("both cores are stuck")
    raise AssertionError("core 0 did not finish")


CORE1_SAYS = """
.global core1_entry
.thumb_func
core1_entry:
    ldr  r3, =0xD0000000
    ldr  r0, [r3]               @ CPUID
    ldr  r1, =0xE000ED08
    ldr  r1, [r1]               @ VTOR
    mov  r2, sp
    str  r0, [r3, #0x54]
    str  r1, [r3, #0x54]
    str  r2, [r3, #0x54]
    sev
1:  b    1b
"""

RECV3 = """
    ldr  r3, =0xD0000000
    movs r4, #0
    ldr  r6, =got
2:  ldr  r5, [r3, #0x50]
    lsrs r5, r5, #1
    bcs  3f
    wfe
    b    2b
3:  ldr  r5, [r3, #0x58]
    lsls r7, r4, #2
    str  r5, [r6, r7]
    adds r4, #1
    cmp  r4, #3
    bne  2b
"""


class LaunchTest(unittest.TestCase):
    def test_core1_waits_in_rom_after_reset(self):
        prog = _load(".global main\n.thumb_func\nmain:\n    bx lr\n")
        # as on a Pico after boot: core 1 has emptied its FIFO, pushed a 0 to
        # core 0 and sleeps in WFE in its ROM loop (D4's ISPR on the chip shows
        # SIO_IRQ_PROC0 pending for that 0); picosim parks it there
        c1 = prog.cpu.cores[1]
        self.assertTrue(c1.parked)
        self.assertTrue(c1.sleeping)
        self.assertIn(c1.pc, range(CORE1_BOOT, CORE1_BOOT + 0x100))
        self.assertEqual(c1.get_reg(13), CORE1_STACK)
        self.assertEqual(list(prog.cpu.sio.fifo[1]), [0])

    def test_launch_core1_runs_the_entry_with_the_default_stack(self):
        prog = _load(f""".bss
.align 2
got: .space 12
.text
{CORE1_SAYS}
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr  r0, =core1_entry
    movs r1, #0                 @ the default stack
    bl   launch_core1
{RECV3}
    pop  {{r4-r7, pc}}
""")
        run_both(prog)
        cpu = prog.cpu
        got = [cpu.cores[0].read32(cpu.sym_addr('got') + 4 * i) if hasattr(cpu, 'sym_addr') else None
               for i in range(3)]
        if got[0] is None:                      # no sym_addr helper: find 'got' in the symbol map
            addr = next(a for a, n in cpu.sym_map.items() if n == 'got')
            got = [cpu.cores[0].read32(addr + 4 * i) for i in range(3)]
        vtor0 = cpu.cores[0].read32(0xE000ED08)
        self.assertEqual(got, [1, vtor0, CORE1_STACK])          # CPUID 1, core 0's VTOR, the SDK's SP
        self.assertEqual(cpu.sio.fifo[0], type(cpu.sio.fifo[0])())   # every launch word was read

    def test_a_wrong_word_starts_the_handshake_again(self):
        # 0, 0, then 7 instead of 1: the ROM loop answers 0 (it drains and starts again)
        prog = _load(""".bss
.align 2
got: .space 12
.text
.global main
.thumb_func
main:
    push {r4-r7, lr}
    ldr  r3, =0xD0000000
    ldr  r6, =got
    movs r4, #0
    movs r0, #0
    bl   send
    movs r0, #0
    bl   send
    movs r0, #7
    bl   send
    pop  {r4-r7, pc}
.thumb_func
send:                           @ write r0, SEV, wait for the echo, keep it
1:  ldr  r5, [r3, #0x50]
    lsrs r5, r5, #2
    bcc  1b
    str  r0, [r3, #0x54]
    sev
2:  ldr  r5, [r3, #0x50]
    lsrs r5, r5, #1
    bcs  3f
    wfe
    b    2b
3:  ldr  r5, [r3, #0x58]
    lsls r7, r4, #2
    str  r5, [r6, r7]
    adds r4, #1
    bx   lr
""")
        # core 1 pushed a 0 when it started; drain it first, as the SDK does
        prog.cpu.cores[1].parked = False
        run_both(prog)
        addr = next(a for a, n in prog.cpu.sym_map.items() if n == 'got')
        got = [prog.cpu.cores[0].read32(addr + 4 * i) for i in range(3)]
        # core 1's own first 0 answers the first send; then each 0 is echoed;
        # the 7 is not 1, so core 1 starts again: drain, push 0
        self.assertEqual(got, [0, 0, 0])
        self.assertEqual(prog.cpu.cores[1].pc in range(CORE1_BOOT, CORE1_BOOT + 0x100), True)


if __name__ == '__main__':
    unittest.main()
