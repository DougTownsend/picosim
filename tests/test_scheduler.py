"""
Stage 5 T3: both cores on one clock (cpu.run_cores, the path the CLI, the
grader and the GUI's Run take).  The core behind in RP2040 cycles goes next
(decision E4); a sleeping core waits at the other's time; the program ends
when core 0's main returns and core 1 stays where it is (E6); a fault on
core 1 says so.
"""

import os
import tempfile
import unittest

from picosim.loader import load_program

HDR = ".syntax unified\n.cpu cortex-m0plus\n.thumb\n"


def _load(text):
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'prog.s')
    with open(p, 'w') as f:
        f.write(HDR + text)
    prog = load_program(p)
    prog.run_to_main()
    return prog


def _friction():
    try:
        import test_friction                  # discover puts tests/ on the path
    except ImportError:
        from tests import test_friction
    return test_friction


def _word(prog, name, i=0):
    addr = next(a for a, n in prog.cpu.sym_map.items() if n == name)
    return prog.cpu.cores[0].read32(addr + 4 * i)


# core 1 adds 1 to `count` N times (no lock: a race with core 0), then sends DONE
RACE = """.bss
.align 2
count: .space 4
.text
.equ N, {n}
.global core1_entry
.thumb_func
core1_entry:
    ldr  r3, =count
    ldr  r2, =N
1:  ldr  r0, [r3]
    adds r0, #1
    str  r0, [r3]
    subs r2, #1
    bne  1b
    ldr  r3, =0xD0000000
    ldr  r0, =0xD0E
    str  r0, [r3, #0x54]
    sev
2:  b    2b
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r3, =count
    ldr  r2, =N
1:  ldr  r0, [r3]
    adds r0, #1
    str  r0, [r3]
    subs r2, #1
    bne  1b
    ldr  r3, =0xD0000000
2:  ldr  r0, [r3, #0x50]        @ wait for core 1's DONE
    lsrs r0, r0, #1
    bcs  3f
    wfe
    b    2b
3:  ldr  r0, [r3, #0x58]
    pop  {{r4-r7, pc}}
"""


class SchedulerTest(unittest.TestCase):
    def _race(self, n=200):
        prog = _load(RACE.format(n=n))
        cpu = prog.cpu
        steps = cpu.run_cores(2_000_000)
        return prog, steps

    def test_launch_race_and_end(self):
        prog, steps = self._race()
        c0, c1 = prog.cpu.cores
        self.assertTrue(c0.halted)                          # core 0's main returned: the program ended
        self.assertFalse(c1.halted)                         # core 1 stays where it is (E6)
        self.assertEqual(c0.get_reg(0), 0xD0E)              # core 1's DONE reached core 0
        count = _word(prog, 'count')
        self.assertLessEqual(count, 400)                    # a race: some increments are lost ...
        self.assertGreater(count, 200)

    def test_the_race_is_the_same_every_run(self):
        a, b = self._race()[0], self._race()[0]
        self.assertEqual(_word(a, 'count'), _word(b, 'count'))
        self.assertEqual(a.cpu.cores[0].m0_cycles, b.cpu.cores[0].m0_cycles)
        self.assertEqual(a.cpu.cores[1].m0_cycles, b.cpu.cores[1].m0_cycles)

    def test_cores_keep_in_step(self):
        prog, _ = self._race()
        c0, c1 = prog.cpu.cores
        # each instruction goes to the core behind, so they end close in time
        self.assertLess(abs(c0.m0_cycles - c1.m0_cycles), 50)

    def test_a_single_core_program_is_unchanged(self):
        # core 1 never launched: core 0 alone, as before T3
        prog = _load(".global main\n.thumb_func\nmain:\n    movs r0, #5\n    bx lr\n")
        self.assertFalse(prog.cpu.core1_running())
        prog.cpu.run_cores(1000)
        self.assertTrue(prog.cpu.cores[0].halted)
        self.assertEqual(prog.cpu.cores[0].get_reg(0), 5)

    def test_a_fault_on_core_1_names_it(self):
        prog = _load(""".global core1_entry
.thumb_func
core1_entry:
    ldr  r0, =0x20000001
    ldr  r1, [r0]               @ unaligned: a HardFault
.global main
.thumb_func
main:
    push {r4-r7, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
1:  b    1b
""")
        with self.assertRaises(Exception) as cm:
            prog.cpu.run_cores(200000)
        self.assertTrue(str(cm.exception).startswith('Core 1: '), str(cm.exception))

    def test_breakpoints_stop_core_0(self):
        prog = _load(RACE.format(n=50))
        stop = next(a for a, n in prog.cpu.sym_map.items() if n == 'launch_core1')
        prog.cpu.run_cores(2_000_000, [stop])
        self.assertEqual(prog.cpu.cores[0].pc, stop)
        self.assertFalse(prog.cpu.cores[0].halted)


if __name__ == '__main__':
    unittest.main()


class ServerTwoCoreStepTest(unittest.TestCase):
    """Step, Step cycle and Step back with core 1 running: core 1 catches up
    after each core-0 instruction (E5), and every path gives the state that
    run_cores gives at the same core-0 position (so Step back's replay is
    exact)."""

    def setUp(self):
        import json
        from picosim.server import Server
        d = tempfile.mkdtemp()
        self.path = os.path.join(d, 'race.s')
        with open(self.path, 'w') as f:
            f.write(HDR + RACE.format(n=12))
        self.json = json
        self.srv = Server(0)
        self.sent = []
        self.srv.send = self.sent.append
        self.srv.error = lambda text: self.sent.append({'type': 'error', 'text': text})
        self.cmd(cmd='load', path=self.path)
        self.assertIsNotNone(self.srv.prog, self.sent[-3:])

    def tearDown(self):
        try:
            self.srv.sock.close()
        except Exception:
            pass

    def cmd(self, **msg):
        self.sent.clear()
        self.srv.dispatch(self.json.dumps(msg))
        if self.srv.dirty:
            self.srv._send_state_now()
        errors = [m for m in self.sent if m.get('type') == 'error']
        self.assertFalse(errors, errors)

    @staticmethod
    def _both(cpu):
        return [(list(c.regs), c.m0_cycles, c.steps, c.sleeping, c.halted) for c in cpu.cores] + \
               [cpu.cores[0].read32(next(a for a, n in cpu.sym_map.items() if n == 'count'))]

    def _reference(self, core0_steps):
        prog = load_program(self.path)
        if self.srv.skip_boot:
            prog.run_to_main()
        prog.cpu.run_cores(10_000_000, core0_steps=core0_steps)
        return self._both(prog.cpu)

    def test_step_insn_and_back_match_run_cores(self):
        cpu = self.srv.prog.cpu
        c0 = cpu.cores[0]
        launched = False
        for i in range(400):
            self.cmd(cmd='step_insn')
            launched = launched or cpu.core1_running()
            if i % 37 == 0 or c0.halted:
                self.assertEqual(self._both(cpu), self._reference(c0.steps), f"after step {i}")
            if c0.halted:
                break
        self.assertTrue(launched)
        self.assertTrue(c0.halted)
        self.assertEqual(c0.get_reg(0), 0xD0E)
        self.cmd(cmd='step_back')
        self.assertEqual(self._both(cpu), self._reference(c0.steps))

    def test_step_cycle_matches_at_instruction_ends(self):
        cpu = self.srv.prog.cpu
        c0 = cpu.cores[0]
        for _ in range(3000):
            self.cmd(cmd='step_cycle')
            if c0.halted:
                break
        self.assertTrue(c0.halted)
        self.assertEqual(self._both(cpu), self._reference(c0.steps))


LOOP0 = """    ldr  r3, =area0
    movs r2, #50
1:  ldr  r0, [r3]
    adds r0, #3
    str  r0, [r3]
    subs r2, #1
    bne  1b
"""

APART = """.bss
.align 2
area0: .space 4
area1: .space 4
.text
.global core1_entry
.thumb_func
core1_entry:
    ldr  r3, =area1
    ldr  r2, =1000
1:  ldr  r0, [r3]
    adds r0, #1
    str  r0, [r3]
    subs r2, #1
    bne  1b
2:  b    2b
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    {launch}
.global t0
t0:
{loop}
.global t1
t1:
    pop  {{r4-r7, pc}}
"""


class CyclesApartTest(unittest.TestCase):
    """T3: with no shared port (no contention model yet), core 0's own code
    takes the same RP2040 cycles with core 1 busy as it does alone."""

    def _loop_cycles(self, launch):
        prog = _load(APART.format(launch=launch, loop=LOOP0))
        cpu = prog.cpu
        t0, t1 = prog.names['t0'], prog.names['t1']
        cpu.run_cores(1_000_000, stops=[t0])
        self.assertEqual(cpu.cores[0].pc, t0)
        start = cpu.cores[0].m0_cycles
        cpu.run_cores(1_000_000, stops=[t1])
        self.assertEqual(cpu.cores[0].pc, t1)
        return cpu.cores[0].m0_cycles - start, cpu.core1_running()

    def test_same_cycles_as_alone(self):
        alone, running = self._loop_cycles("")
        self.assertFalse(running)
        both, running = self._loop_cycles("ldr r0, =core1_entry\n    movs r1, #0\n    bl launch_core1")
        self.assertTrue(running)
        self.assertEqual(both, alone)


class Core1OsCallTest(unittest.TestCase):
    def test_putchar_from_core_1_reaches_the_server_console(self):
        import json
        from picosim.server import Server
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'p.s')
        with open(path, 'w') as f:
            f.write(HDR + """.text
.global core1_entry
.thumb_func
core1_entry:
    movs r0, #'Z'
    bl   putchar
    sev
2:  b    2b
.global main
.thumb_func
main:
    push {r4, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r4, =200
1:  subs r4, #1
    bne  1b
    pop  {r4, pc}
""")
        srv = Server(0)
        sent = []
        srv.send = sent.append
        srv.error = lambda text: sent.append({'type': 'error', 'text': text})
        try:
            srv.dispatch(json.dumps({'cmd': 'load', 'path': path}))
            self.assertIsNotNone(srv.prog, sent[-3:])
            for _ in range(2000):
                srv.dispatch(json.dumps({'cmd': 'step_insn'}))
                if srv.prog.cpu.cores[0].halted:
                    break
            self.assertTrue(srv.prog.cpu.cores[0].halted)
            self.assertIn('Z', srv.out_text)
        finally:
            srv.sock.close()


class ServerTwoCoreRunTest(unittest.TestCase):
    """Run and Step over with core 1 launched, through the server loop."""

    def _server(self, n=12, **options):
        server = _friction().server
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'race.s')
        with open(path, 'w') as f:
            f.write(HDR + RACE.format(n=n))
        return server(path, **options)

    def test_step_over_launch_core1(self):
        drive = _friction().drive
        s = self._server(skip_boot=True)
        cpu = s.prog.cpu
        for _ in range(50):                       # to the bl launch_core1
            call = s.call_at_pc()
            if call and call[1] == s.prog.names['launch_core1']:
                break
            s.cmd_step_insn({})
        self.assertIsNotNone(call)
        s.cmd_step_over({})
        drive(s)
        self.assertEqual(cpu.cores[0].pc, call[0])  # back after the call
        self.assertTrue(cpu.core1_running())
        self.assertGreaterEqual(cpu.cores[1].m0_cycles, cpu.cores[0].m0_cycles)  # caught up

    def test_run_to_the_end(self):
        drive = _friction().drive
        s = self._server(n=500, skip_boot=True)
        s.cmd_run({})
        drive(s, 5000)
        c0 = s.prog.cpu.cores[0]
        self.assertTrue(c0.halted)
        self.assertEqual(c0.get_reg(0), 0xD0E)
        self.assertEqual(_word(s.prog, 'count'), _word(SchedulerTest()._race(500)[0], 'count'))


# core 1 bumps word 0 and word 3 of `shared` (word 3 first); core 0 reads all
# four words with one LDM, whose accesses are 1 cycle apart (E4)
INSIDE = """.bss
.align 2
shared: .space 16
.text
.global core1_entry
.thumb_func
core1_entry:
    ldr  r3, =shared
    movs r0, #0
1:  adds r0, #1
    str  r0, [r3, #12]
    str  r0, [r3]
    {extra}
    b    1b
.global main
.thumb_func
main:
    push {{r4-r7, lr}}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r3, =shared
    movs r2, #40
.global at_ldm
at_ldm:
    mov  r0, r3
    ldm  r0!, {{r4-r7}}
    subs r2, #1
    bne  at_ldm
    pop  {{r4-r7, pc}}
"""


class InsideMultiAccessTest(unittest.TestCase):
    """E4 for LDM/STM/PUSH/POP: the other core's accesses fall between an
    instruction's own accesses, at the cycles they happen."""

    def _at_ldm(self, extra=""):
        prog = _load(INSIDE.format(extra=extra))
        cpu = prog.cpu
        at = prog.names['at_ldm'] + 2                       # the LDM itself
        cpu.run_cores(1_000_000, stops=[at])
        cpu.run_cores(1_000_000, stops=[at])                # a later pass: core 1 well under way
        self.assertEqual(cpu.cores[0].pc, at)
        self.assertTrue(cpu.core1_running())
        return prog, cpu

    def test_core_1_runs_inside_core_0s_ldm(self):
        prog, cpu = self._at_ldm()
        c0, c1 = cpu.cores
        t = c0.m0_cycles
        before = c1.steps
        cpu._step_core(c0)                                  # the LDM alone, no catch-up after
        self.assertGreater(c1.steps, before)                # core 1 ran during it
        shared = prog.names['shared']
        self.assertEqual(c0.get_reg(7), c0.read32(shared + 12))   # read last, at t + 4
        # every core-1 instruction run inside it had its access before t + 4
        self.assertLessEqual(c1.m0_cycles, t + 4 + 2)

    def test_whole_instruction_would_differ(self):
        # with the hook off (the old whole-instruction order), core 1 stays put
        prog, cpu = self._at_ldm()
        c0, c1 = cpu.cores
        before = c1.steps
        cpu.bus.access_hook = None
        cpu._step_core(c0)
        self.assertEqual(c1.steps, before)

    def test_same_every_run(self):
        def end():
            prog = _load(INSIDE.format(extra=""))
            prog.cpu.run_cores(1_000_000)
            c0, c1 = prog.cpu.cores
            return [c0.get_reg(i) for i in range(4, 8)], c0.m0_cycles, c1.m0_cycles, c1.steps
        self.assertEqual(end(), end())

    def test_a_core_1_fault_inside_the_ldm_is_raised_after_it(self):
        # find a pass where core 1's next instruction is a store whose access
        # falls inside the LDM (before its last access, t + 4); make that store
        # unaligned: core 1 faults inside the LDM, and the fault comes out once
        # the LDM has finished, naming core 1
        from picosim.cpu import _order_key
        prog, cpu = self._at_ldm()
        c0, c1 = cpu.cores
        at = prog.names['at_ldm'] + 2
        for _ in range(30):
            hw = c1.read16(c1.pc)
            t = c0.m0_cycles
            if (hw >> 11) == 0b01100 and _order_key(c1) < t + 4:          # STR Rt, [Rn, #imm]
                c1.set_reg((hw >> 3) & 7, c1.get_reg((hw >> 3) & 7) + 1)
                with self.assertRaises(RuntimeError) as cm:
                    cpu._step_core(c0)
                self.assertTrue(str(cm.exception).startswith('Core 1'), str(cm.exception))
                self.assertEqual(c0.pc, at + 2)                          # the LDM itself finished
                self.assertIsNone(cpu._held_fault)
                return
            cpu.run_cores(1_000_000, stops=[at])
        self.fail("no pass had a core-1 store inside the LDM")


class Core1GetcharTest(unittest.TestCase):
    """Core 1's getchar waits for a key as core 0's does: the GUI's Run
    stops (time frozen) until one is typed, then goes on."""

    SRC = """.text
.global core1_entry
.thumb_func
core1_entry:
    bl   getchar
    ldr  r3, =got
    str  r0, [r3]
    sev
2:  b    2b
.global main
.thumb_func
main:
    push {r4, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r3, =got
1:  ldr  r0, [r3]
    cmp  r0, #0
    bne  3f
    wfe
    b    1b
3:  pop  {r4, pc}
.bss
.align 2
got: .space 4
"""

    def test_run_waits_for_the_key_then_ends(self):
        f = _friction()
        d = tempfile.mkdtemp()
        path = os.path.join(d, 'p.s')
        with open(path, 'w') as fh:
            fh.write(HDR + self.SRC)
        s = f.server(path, skip_boot=True)
        s.cmd_run({})
        f.drive(s, 2000)
        c0, c1 = s.prog.cpu.cores
        self.assertFalse(c0.halted)
        self.assertTrue(s.waiting_input)                    # core 1 waits in getchar
        self.assertEqual(c1.read16(c1.pc), 0xDF03)
        s.cmd_console_input({'text': 'k'})
        f.drive(s, 2000)
        self.assertTrue(c0.halted)
        self.assertEqual(c0.get_reg(0), ord('k'))


class BothAsleepForeverTest(unittest.TestCase):
    """Both cores in WFE with nothing to wake them: the run stops and says
    so (it used to spin for ever in picosim --check)."""
    SRC = """.text
.global core1_entry
.thumb_func
core1_entry:
1:  wfe
    b 1b
.global main
.thumb_func
main:
    push {r4, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
1:  wfe
    b 1b
"""

    def test_grade_stops(self):
        from picosim import grade
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'prog.s')
        with open(p, 'w') as f:
            f.write(HDR + self.SRC)
        out = grade.run_case(load_program(p), [])
        self.assertEqual(out['stopped'], 'limit')
        self.assertIn('asleep', out['detail'])

    def test_cli_stops(self):
        import subprocess
        import sys
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'prog.s')
        with open(p, 'w') as f:
            f.write(HDR + self.SRC)
        r = subprocess.run([sys.executable, '-m', 'picosim.sim', '-q', '--run', p], capture_output=True, text=True, timeout=60)
        self.assertIn('asleep', r.stdout + r.stderr)

    def test_run_cores_returns(self):
        prog = _load(self.SRC)
        prog.cpu.echo = False
        mark = None
        for _ in range(5):
            mark = prog.cpu.progress_mark()
            prog.cpu.run_cores(100000)
        self.assertEqual(prog.cpu.progress_mark(), mark)
