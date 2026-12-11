"""
Interrupt timing against the chip (docs/internal/interrupt-timing-plan.md,
2026-12-03).

D4's 'interrupted' scenarios, rebuilt as student programs: SysTick fires k
cycles into an instruction; the handler records the stacked PC, which says
whether the instruction had not started / was abandoned (PC = it), had
completed (PC = the next), or the exception came later (PC further on).
The chip's answers: hwfacts/exceptions.json (LDM/STM/PUSH/POP) and
hwfacts/exceptions_short_insns.json (B, BEQ, BL, LDR, STR, APB LDR).

As on the chip when D4 ran, SysTick is already counting (a big count from
the case before) when the routine writes its small RVR: the new RVR only
takes effect at the clear.
"""

import json
import os
import re
import tempfile
import unittest

from picosim.loader import load_program

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"

# name: (instruction(s), Table 81 cycles, base register value, set-up before the clear)
FORMS = {
    'LDM r0!,{r1-r7}': ('ldm r0!, {r1-r7}', 8, 'buf', ''),
    'STM r0!,{r1-r7}': ('stm r0!, {r1-r7}', 8, 'buf', ''),
    'PUSH {r0-r7}': ('push {r0-r7}', 9, '0xB0B0B0B0', ''),
    'POP {r0-r7}': ('pop {r0-r7}', 9, '0xB0B0B0B0', 'sub sp, #32'),
    'B (taken)': ('b after\n    nop', 2, '0xB0B0B0B0', ''),
    'BEQ (taken)': ('beq after\n    nop', 2, '0xB0B0B0B0', 'cmp r0, r0'),
    'BL': ('bl after', 3, '0xB0B0B0B0', ''),
    'LDR r1,[r0] SRAM': ('ldr r1, [r0]', 2, 'buf', ''),
    'STR r1,[r0] SRAM': ('str r1, [r0]', 2, 'buf', ''),
    'LDR r1,[r0] APB': ('ldr r1, [r0]', 4, '0x40014000', ''),   # the chip read SYSINFO: same APB timing
}

# Understood, not yet modelled (plan: "Step 0 result")
KNOWN = {
    ('BL', -2): 'the chip takes it before a 32-bit BL starts',
    ('LDR r1,[r0] APB', -1): 'after a slow APB load the next instruction is not interruptible',
    ('LDR r1,[r0] APB', 0): 'after a slow APB load the next instruction is not interruptible',
}


def _prog(form, k):
    insn, _, r0, pre = FORMS[form]
    return HDR + f""".bss
.align 2
buf: .space 64
res: .space 4
.text
.global isr_systick
.thumb_func
isr_systick:
    ldr r0, =0xE000E010
    movs r1, #0
    str r1, [r0]
    ldr r1, [sp, #24]
    ldr r0, =res
    str r1, [r0]
    bx lr
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    mov r4, r8
    push {{r4}}
    mov r8, sp
    ldr r0, =res
    movs r1, #0
    str r1, [r0]
    ldr r7, =0xE000E018
    ldr r2, =0xE000E010
    ldr r3, =0xFFFFFF
    str r3, [r2, #4]
    movs r3, #5
    str r3, [r2]
    str r3, [r7]
    nop
    nop
    ldr r3, ={k + 1 + 6}
    str r3, [r2, #4]
    movs r3, #7
    str r3, [r2]
    ldr r0, ={r0}
    ldr r1, =0xB1B1B1B1
    ldr r2, =0xB2B2B2B2
    ldr r3, =0xB3B3B3B3
    ldr r4, =0xB4B4B4B4
    ldr r5, =0xB5B5B5B5
    ldr r6, =0xB6B6B6B6
    {pre}
    str r6, [r7]
    nop
    nop
    nop
    nop
    nop
    nop
insn:
    {insn}
after:
""" + "    nop\n" * 24 + """    mov sp, r8
    pop {r4}
    mov r8, r4
    ldr r0, =res
    ldr r0, [r0]
    ldr r1, =insn
    ldr r2, =after
    pop {r4-r7, pc}
"""


def _build(text):
    d = tempfile.mkdtemp()
    path = os.path.join(d, 'prog.s')
    with open(path, 'w') as f:
        f.write(text)
    prog = load_program(path)
    prog.run_to_main()
    return prog


def outcome(form, k):
    prog = _build(_prog(form, k))          # kept: the core's callbacks hold the CPU weakly
    c = prog.cpu._core
    c.run(100000)
    pc, insn, after = c.get_reg(0), c.get_reg(1) & ~1, c.get_reg(2) & ~1
    if pc == 0:
        return 'never'
    if pc < insn:
        return 'before'
    if pc == insn:
        return 'at the instruction'
    if pc == after:
        return 'completed'
    return f'later (+{(pc - after) // 2} NOPs)'


def _chip():
    out = {}
    for name in ('exceptions.json', 'exceptions_short_insns.json'):
        with open(os.path.join(ROOT, 'hwfacts', name)) as f:
            out.update({x['id']: x['value'] for x in json.load(f)['facts']})
    return out


def _slug(s):
    return re.sub(r'[^a-z0-9]+', '_', s.lower()).strip('_')


class InterruptedInstructionTest(unittest.TestCase):
    """Which instruction the exception interrupts, k cycles in: the chip's table."""

    def test_every_chip_row(self):
        chip = _chip()
        for form, (_, cost, _, _) in FORMS.items():
            table = chip[f'exceptions.interrupted.{_slug(form)}']
            for k in range(-2, cost + 3):
                theirs = table[str(k)]
                want = 'at the instruction' if theirs in ('not started', 'abandoned (part done)') else theirs
                got = outcome(form, k)
                with self.subTest(form=form, k=k):
                    if (form, k) in KNOWN:
                        self.assertNotEqual(got, want, f"now matches: remove it from KNOWN ({KNOWN[(form, k)]})")
                    else:
                        self.assertEqual(got, want)


class OnTimeEntryTest(unittest.TestCase):
    """A GPIO edge landing during a PUSH/POP loop is taken on time: the
    chip's 20 cycles (peripherals/gpio_irq.json) at every phase (step 2b)."""

    def _gpio(self, k):
        lead = "\n".join(["    nop"] * k)
        prog = _build(HDR + f""".global isr_irq13
.thumb_func
isr_irq13:
    ldr r5, [r1]
    movs r7, #1
    str r4, [r2]
    bx lr
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr r2, =0xE000E010
    ldr r3, =0xFFFFFF
    str r3, [r2, #4]
    movs r3, #0
    str r3, [r2, #8]
    movs r3, #5
    str r3, [r2]
    ldr r2, =0x40014014
    movs r3, #5
    str r3, [r2]
    ldr r2, =0x40014100
    ldr r3, =0x800
    str r3, [r2]
    ldr r2, =0xE000E100
    ldr r3, =0x2000
    str r3, [r2]
    ldr r0, =0xD0000000
    ldr r1, =0xE000E018
    ldr r2, =0x400140F0
    ldr r3, =4
    ldr r4, =0xC00
    movs r7, #0
    str r3, [r0, #0x18]
    str r3, [r0, #0x24]
    ldr r6, =300
1:  subs r6, #1
    bne 1b
    str r4, [r2]
    ldr r6, [r1]
    str r3, [r0, #0x14]
{lead}
2:  push {{r1-r4}}
    pop {{r1-r4}}
    cmp r7, #1
    bne 2b
    str r3, [r0, #0x18]
    str r3, [r0, #0x28]
    subs r0, r6, r5
    pop {{r4-r7, pc}}""")
        c = prog.cpu._core
        c.run(100000)
        self.assertEqual(c.abandon_miss, 0)
        return c.get_reg(0) & 0xFFFFFF

    def test_gpio_edge_during_push_pop(self):
        self.assertEqual({self._gpio(k) for k in range(12)}, {20})


if __name__ == '__main__':
    unittest.main()
