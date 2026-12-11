"""Stage 5, T1: two cores on one shared bus (picosim/picosim_core.cpp
Bus / System, picosim/cpu.py, the server's optional 'core').

Core 1 is parked; nothing a program does changes.  The rest of the suite
checks that single-core programs behave exactly as before; these tests check
the sharing itself and that core 0 sees exactly what a core on its own sees.
"""

import io
import json
import os
import sys
import unittest

from picosim._picosim_core import Bus, CPUCore, System, SRAM_BASE, FLASH_BASE, ROM_BASE
from picosim.loader import load_program
from picosim.cpu import CPU, SimulatorError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, 'examples')
MOVS_R0_5 = b'\x05\x20'          # movs r0, #5
B_SELF = b'\xfe\xe7'             # b .


class SharedBusTest(unittest.TestCase):
    def test_two_cores_one_bus(self):
        s = System()
        c0, c1 = s.cores
        self.assertEqual((c0.core_id, c1.core_id), (0, 1))
        self.assertFalse(c0.parked)
        self.assertTrue(c1.parked)                     # asleep, as after reset
        c0.load_memory(b'\x11\x22\x33\x44', SRAM_BASE + 0x100)
        self.assertEqual(c1.get_mem_slice(SRAM_BASE + 0x100, 4), b'\x11\x22\x33\x44')
        c1.write32(SRAM_BASE + 0x200, 0xCAFEF00D)      # a store by core 1 ...
        self.assertEqual(c0.read32(SRAM_BASE + 0x200), 0xCAFEF00D)   # ... core 0 loads
        c0.load_memory(b'\xAA', FLASH_BASE + 0x40)
        c0.load_memory(b'\xBB', ROM_BASE + 0x10)
        self.assertEqual(c1.get_mem_slice(FLASH_BASE + 0x40, 1), b'\xAA')
        self.assertEqual(c1.get_mem_slice(ROM_BASE + 0x10, 1), b'\xBB')
        self.assertEqual(c0.get_memory(), c1.get_memory())
        self.assertEqual(s.bus.get_memory(), c0.get_memory())

    def test_registers_and_flags_are_per_core(self):
        c0, c1 = System().cores
        c0.set_reg(3, 7)
        c0.N = 1
        self.assertEqual(c1.get_reg(3), 0)
        self.assertEqual(c1.N, 0)

    def test_a_core_on_its_own_has_its_own_bus(self):
        a, b = CPUCore(), CPUCore()
        a.load_memory(b'\x01', SRAM_BASE)
        self.assertEqual(b.get_mem_slice(SRAM_BASE, 1), b'\x00')
        shared = Bus()
        x, y = CPUCore(shared, 0), CPUCore(shared, 1)
        x.load_memory(b'\x09', SRAM_BASE)
        self.assertEqual(y.get_mem_slice(SRAM_BASE, 1), b'\x09')
        with self.assertRaises(ValueError):
            CPUCore(shared, 2)
        with self.assertRaises(IndexError):
            System().core(2)

    def test_the_cores_outlive_the_system_object(self):
        c1 = System().core(1)                          # the System itself is gone
        c1.write8(SRAM_BASE, 0x5A)
        self.assertEqual(c1.bus.get_memory()[0], 0x5A)

    def test_a_parked_core_does_nothing(self):
        s = System()
        c0, c1 = s.cores
        c0.load_memory(MOVS_R0_5 + B_SELF, FLASH_BASE)
        c1.pc = FLASH_BASE
        c1.step()
        self.assertEqual(c1.run(10), 0)
        info = c1.step_cycle()
        self.assertEqual(info['state'], 'PARKED')
        self.assertEqual((c1.pc, c1.get_reg(0), c1.steps, c1.cycles), (FLASH_BASE, 0, 0, 0))
        c1.parked = False                              # launched: it runs the shared code
        c1.step()
        self.assertEqual((c1.get_reg(0), c1.steps), (5, 1))
        self.assertEqual(c0.steps, 0)

    def test_peripheral_callbacks_are_the_bus_and_know_the_core(self):
        s = System()
        c0, c1 = s.cores
        seen = []
        c0.peripheral_read = lambda addr, n: seen.append(('r', s.bus.active_core, addr)) or 0x1234
        c0.peripheral_write = lambda addr, v, n: seen.append(('w', s.bus.active_core, addr, v))
        self.assertIsNotNone(c1.peripheral_read)       # set through core 0, it is the bus's
        self.assertEqual(c1.read32(0xD0000004), 0x1234)
        c0.write32(0xD0000010, 3)
        c1.write8(0xD0000014, 9)
        self.assertEqual(seen, [('r', 1, 0xD0000004), ('w', 0, 0xD0000010, 3),
                                ('w', 1, 0xD0000014, 9)])

    def test_profiling_is_per_core(self):
        s = System()
        c0, c1 = s.cores
        c0.load_memory(MOVS_R0_5 + B_SELF, FLASH_BASE)
        c0.pc = FLASH_BASE
        c0.run(3)
        self.assertEqual(c0.steps, 3)
        self.assertTrue(c0.profile())
        self.assertEqual(c1.profile(), [])
        self.assertEqual(c1.recent(8), [])


def _run_quietly(fn):
    out, sys.stdout = sys.stdout, io.StringIO()
    try:
        fn()
    except SystemExit:
        pass
    finally:
        sys.stdout = out


class CoreZeroUnchangedTest(unittest.TestCase):
    """Core 0 of a System behaves exactly as a core with a bus of its own:
    the same memory after loading, and the same registers, flags, counts,
    profile and memory after running each example."""

    def _standalone_twin(self, prog):
        """A CPUCore with its own bus, loaded and wired as prog's core 0."""
        cpu = prog.cpu
        c = CPUCore()
        from picosim import timing
        timing.install(c)
        cpu.memory.image.load_into(c)
        c0 = cpu._core
        c.set_reg(13, c0.get_reg(13))
        c.set_reg(14, c0.get_reg(14))
        c.pc = c0.pc
        c.peripheral_read = cpu.bus.peripheral_read
        c.peripheral_write = cpu.bus.peripheral_write
        return c

    def _snapshot(self, c):
        return {'regs': list(c.regs), 'flags': (c.N, c.Z, c.C, c.V), 'steps': c.steps,
                'cycles': c.cycles, 'm0': (c.m0_cycles, c.m0_untimed), 'halted': c.halted,
                'sram': c.get_memory(), 'flash': c.get_flash(),
                'rom': c.get_mem_slice(ROM_BASE, 0x4000), 'profile': c.profile()}

    def test_loaded_memory_is_the_same(self):
        prog = load_program(os.path.join(EXAMPLES, '02_add.s'))
        twin = self._standalone_twin(prog)
        self.assertEqual(self._snapshot(prog.cpu._core), self._snapshot(twin))

    def test_examples_run_the_same(self):
        # programs that need no input; GPIO is per program, so each core
        # gets a fresh program of its own for its peripherals
        for name in ('01_hello.s', '02_add.s', '03_count_loop.s', '04_memory.s', '07_function.s',
                     '09_watch_alu.s', '10_bytes_words.s'):
            with self.subTest(name):
                path = os.path.join(EXAMPLES, name)
                a = load_program(path)
                b = load_program(path)
                twin = self._standalone_twin(b)
                halt = lambda core: setattr(core, 'halted', True)
                for core in (a.cpu._core, twin):
                    core.svc_handler = (lambda num, core=core:
                                        halt(core) if num == 1 else None)
                    core.run(200000)
                self.assertTrue(a.cpu._core.halted, name)
                self.assertEqual(self._snapshot(a.cpu._core), self._snapshot(twin))
                # core 1 ran only its boot ROM prelude (to its WFE), then parked
                self.assertTrue(a.cpu.cores[1].parked)
                self.assertTrue(a.cpu.cores[1].sleeping)
                self.assertEqual(a.cpu.cores[1].steps, b.cpu.cores[1].steps)

    def test_cpu_svc_goes_to_the_core_that_ran_it(self):
        prog = load_program(os.path.join(EXAMPLES, '02_add.s'))
        cpu = prog.cpu
        c1 = cpu.cores[1]
        c1.set_reg(0, 0x41)
        printed = []
        out, sys.stdout = sys.stdout, io.StringIO()
        try:
            cpu._svc_dispatch(2, c1)                    # putchar from core 1
            printed = sys.stdout.getvalue()
        finally:
            sys.stdout = out
        self.assertEqual(printed, 'A')


class ServerCoreArgTest(unittest.TestCase):
    """The server's optional 'core' on state, set_reg and set_flag."""

    def setUp(self):
        from picosim.server import Server
        self.srv = Server(0)
        self.sent = []
        self.srv.send = self.sent.append
        self.srv.error = lambda text: self.sent.append({'type': 'error', 'text': text})
        self.srv.dispatch(json.dumps({'cmd': 'load', 'path': os.path.join(EXAMPLES, '02_add.s')}))
        self.assertIsNotNone(self.srv.prog, self.sent[-3:])
        self.sent.clear()

    def tearDown(self):
        try:
            self.srv.sock.close()
        except Exception:
            pass

    def cmd(self, **msg):
        self.sent.clear()
        self.srv.dispatch(json.dumps(msg))
        if self.srv.dirty:
            self.srv._send_state_now()
        return list(self.sent)

    def test_state_for_core_1(self):
        out = self.cmd(cmd='state', core=1)
        replies = [m for m in out if m['type'] == 'core_state']
        self.assertEqual(len(replies), 1)
        m = replies[0]
        # parked asleep in its boot ROM loop after the prelude (Stage 5 T3)
        self.assertEqual((m['type'], m['core'], m['parked']), ('core_state', 1, True))
        self.assertEqual(m['steps'], self.srv.prog.cpu.cores[1].steps)
        self.assertGreater(m['steps'], 0)
        st = self.cmd(cmd='state')[-1]
        self.assertEqual(st['type'], 'state')
        self.assertEqual([c['parked'] for c in st['cores']], [False, True])

    def test_set_reg_and_flag_on_core_1_only(self):
        r5 = self.srv.prog.cpu._core.get_reg(5)
        self.cmd(cmd='set_reg', reg=5, value=0x77, core=1)
        self.cmd(cmd='set_flag', flag='Z', value=True, core=1)
        c0, c1 = self.srv.prog.cpu.cores
        self.assertEqual((c1.get_reg(5), c1.Z), (0x77, 1))
        self.assertEqual(c0.get_reg(5), r5)
        st = self.cmd(cmd='state')[-1]
        self.assertNotIn('R5', st['changed'])            # the highlights are core 0's

    def test_step_back_keeps_core_1_edits(self):
        self.cmd(cmd='step_insn')
        self.cmd(cmd='set_reg', reg=2, value=0x99, core=1)
        self.cmd(cmd='set_reg', reg=2, value=0x55)
        self.cmd(cmd='step_insn')
        self.cmd(cmd='step_back')
        c0, c1 = self.srv.prog.cpu.cores
        self.assertEqual(c1.get_reg(2), 0x99)
        self.assertEqual(c0.get_reg(2), 0x55)

    def test_bad_core_arguments(self):
        for msg, want in (({'cmd': 'state', 'core': 2}, "must be 0 or 1"),
                          ({'cmd': 'state', 'core': True}, "must be 0 or 1"),
                          ({'cmd': 'state', 'core': '1'}, "must be 0 or 1"),
                          ({'cmd': 'step_insn', 'core': 1}, "takes no 'core'"),
                          ({'cmd': 'write_mem', 'core': 0, 'addr': SRAM_BASE, 'data': '00'},
                           "takes no 'core'")):
            with self.subTest(msg):
                out = self.cmd(**msg)
                self.assertTrue(any(m['type'] == 'error' and want in m['text'] for m in out), out)
        self.assertEqual(self.srv.cmd_core, 0)


if __name__ == '__main__':
    unittest.main()
