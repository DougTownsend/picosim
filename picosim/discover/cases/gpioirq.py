"""
GPIO edge -> interrupt latency (Stage 4 board checklist item 5), 2026-12-03.
In the reset-halt state, IO_BANK0 and PADS_BANK0 released.  Needs
--pins 2 (GP2 is driven; nothing may be wired to it).  Core 0 drives GP2
high from SIO and stamps SysTick just before the store; the IO_IRQ_BANK0
(IRQ 13) handler's first instruction stamps it again.  With the input
synchroniser on and bypassed (SYSCFG PROC_IN_SYNC_BYPASS), the core
spinning or in WFI, 16 repeats each.  Everything changed is put back: GP2's
CTRL and pad, PROC_IN_SYNC_BYPASS, PROC0_INTE0, the NVIC (Mini).
Output: peripherals/gpio_irq.json.
"""
import time

from .dualcore import assemble

NAME, TITLE, AGENT_BASED = 'gpioirq', 'GPIO edge to interrupt latency', False

PIN = 2
IO_BANK0, PADS_BANK0 = 0x40014000, 0x4001C000
CTRL = IO_BANK0 + 8 * PIN + 4
PAD = PADS_BANK0 + 4 + 4 * PIN
INTR0, PROC0_INTE0 = IO_BANK0 + 0xF0, IO_BANK0 + 0x100
EDGE_HIGH = 1 << (4 * PIN + 3)
EDGE_BITS = 3 << (4 * PIN + 2)
SYSCFG_BYPASS = 0x4000400C
REPEATS = 16
IRQ = 13

HANDLER = """
    ldr r5, [r1]
    movs r7, #1
    str r4, [r2]               @ clear the edge
    bx lr
"""
ROUTINE = """
    ldr r0, =0xD0000000
    ldr r1, =0xE000E018
    ldr r2, =INTR0
    ldr r3, =BIT
    ldr r4, =EDGES
    movs r7, #0
    str r3, [r0, #0x18]        @ OUT_CLR
    str r3, [r0, #0x24]        @ OE_SET
    ldr r6, =300
1:  subs r6, #1
    bne 1b
    str r4, [r2]               @ clear both edges
    ldr r6, [r1]
    str r3, [r0, #0x14]        @ OUT_SET: the edge
2:  {wait}
    cmp r7, #1
    bne 2b
    str r3, [r0, #0x18]        @ OUT_CLR
    str r3, [r0, #0x28]        @ OE_CLR
    subs r0, r6, r5
"""


def dry_cases(ctx):
    return []


def run(ctx):
    from .. import facts as FX
    from .. import safety
    from ..campaign import release, IO_PADS
    from .peripherals import Mini, SYST, _dw, _dr
    t, pins = ctx.t, ctx.pins
    if PIN not in pins:
        raise SystemExit(f"gpioirq drives GP{PIN}: run it with --pins {PIN} (nothing may be wired to GP{PIN})")
    for a, v in ((CTRL, safety.FUNCSEL_SIO), (0xD0000024, 1 << PIN), (0xD0000014, 1 << PIN),
                 (0xD0000018, 1 << PIN), (0xD0000028, 1 << PIN), (PROC0_INTE0, EDGE_HIGH), (INTR0, EDGE_BITS)):
        safety.check_write(a, 4, v, pins, why='gpioirq')
    t.reset_halt()
    t.vector_catch('none')
    if not release(t, IO_PADS):
        raise SystemExit("IO_BANK0/PADS_BANK0 did not come out of reset")
    orig = {a: _dr(t, a) for a in (CTRL, PAD, SYSCFG_BYPASS, PROC0_INTE0)}
    m = Mini(t, pins, ctx.log)
    m.save()
    results = {}
    try:
        m.setup(handler=assemble(HANDLER, Mini.HANDLER), irq=16 + IRQ)
        _dw(t, SYST, 0, pins)
        _dw(t, SYST + 4, 0xFFFFFF, pins)
        _dw(t, SYST + 8, 0, pins)
        _dw(t, SYST, 5, pins)
        _dw(t, PAD, orig[PAD] & ~0x0C, pins)                 # no pulls (PUE bit 3, PDE bit 2); IE as it was
        _dw(t, CTRL, safety.FUNCSEL_SIO, pins)
        _dw(t, PROC0_INTE0, EDGE_HIGH, pins)
        _dw(t, 0xE000E180, 0xFFFFFFFF, pins)                 # NVIC: only IRQ 13
        _dw(t, 0xE000E280, 0xFFFFFFFF, pins)
        _dw(t, 0xE000E100, 1 << IRQ, pins)
        equ = f".equ INTR0, 0x{INTR0:08X}\n.equ BIT, 0x{1 << PIN:08X}\n.equ EDGES, 0x{EDGE_BITS:08X}\n"
        for bypass in (False, True):
            _dw(t, SYSCFG_BYPASS, (orig[SYSCFG_BYPASS] | 1 << PIN) if bypass else (orig[SYSCFG_BYPASS] & ~(1 << PIN)), pins)
            for mode in ('spin', 'wfi'):
                code = assemble(ROUTINE.replace('{wait}', 'wfi' if mode == 'wfi' else ''), Mini.CODE, equ)
                vals, ends = [], {}
                for _ in range(REPEATS):
                    r = m.call(code, primask=0, timeout=1.0)
                    ends[r['end']] = ends.get(r['end'], 0) + 1
                    if r['end'] == 'done':
                        vals.append(r['regs'][0] & 0xFFFFFF)
                key = f"{'bypass' if bypass else 'synchronised'}_{mode}"
                results[key] = {'cycles': sorted(vals), 'min': min(vals) if vals else None,
                                'max': max(vals) if vals else None, 'ends': ends}
                ctx.log(f"gpioirq {key}: {sorted(vals)} {ends}")
    finally:
        try:
            _dw(t, 0xE000E180, 1 << IRQ, pins)
            for a in (PROC0_INTE0, CTRL, PAD, SYSCFG_BYPASS):
                if orig[a] is not None:
                    _dw(t, a, orig[a], pins)
            _dw(t, INTR0, EDGE_BITS, pins)
        except Exception as e:                                         # noqa: BLE001
            ctx.log(f"GPIO not fully restored: {e}")
        m.restore()
    fs = [FX.fact(f"gpio_irq.{k}", v, source='measured',
                  note="SysTick cycles from just before core 0's SIO OUT_SET store (GP2 rising, driven) to the "
                       "IO_IRQ_BANK0 handler's first load; 'spin' = cmp/bne loop, 'wfi' = asleep")
          for k, v in results.items()]
    prov = ctx.provenance(None, campaign='G (gpio irq latency)')
    path = ctx.write_facts('peripherals/gpio_irq.json', 'peripherals-gpio-irq', prov, fs, results=results)
    ctx.status(NAME, 'done', facts=path, differences=0)
    return path
