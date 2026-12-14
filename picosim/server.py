"""
JSON-lines backend for the Godot GUI.

The GUI connects over TCP (127.0.0.1) and sends one JSON object per line:
    {"cmd": "step_cycle"}
The server answers with events, also one JSON object per line:
    {"type": "state", ...}         full machine state after every change
    {"type": "program", ...}       disassembly listing after a load
    {"type": "console", "text"}    program (or Pico) output
    {"type": "walkthrough", ...}   the program walkthrough (the panel beside the CPU diagram)
    {"type": "pipe_walkthrough", ...}  the same on the 2-stage pipeline
    {"type": "perf", ...}          performance metrics, machine comparison, pipeline
    {"type": "error", "message"}

The connection is private to the GUI that picosim launched.  The launcher
makes a secret for this run (Server.token) and gives it to the GUI in the
environment variable PICOSIM_TOKEN (never on a command line, which other
users can see).  The first line on a connection must be
    {"cmd": "hello", "token": "<the secret>"}
within HELLO_TIMEOUT seconds; until then the server shows nothing and runs
nothing, and a connection that gets it wrong is closed.  Once the GUI is in,
the server stops listening.  After that it accepts only the commands in
COMMANDS, with the argument types in ARG_TYPES; a line longer than MAX_LINE
is dropped, and a GUI that stops reading for SEND_TIMEOUT seconds is
disconnected, so it cannot keep the server alive for ever.

All CPU access happens on the single server thread, so the GUI never races
the simulator.  Console input for getchar is queued; when the machine is
about to execute `svc #3` with an empty queue it stalls (waiting_input) and
resumes as soon as input arrives.
"""

import contextlib
import hmac
import io
import json
import os
import re
import secrets
import select
import shutil
import socket
import threading
import time
from collections import deque

from .loader import load_program, LoadError
from . import settings as prog_settings
from . import challenge as challenges
from . import heat
from . import explain
from . import teaching
from .cpu import SimulatorError, svc_write_data, _order_key
from .pipeline import Pipeline
from ._picosim_core import CPUCore
from . import memmap
from .memmap import OS_END, USER_BASE, SRAM_BASE, SRAM_END, in_os

REG_NAMES = ['R0', 'R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7',
             'R8', 'R9', 'R10', 'R11', 'R12', 'SP', 'LR', 'PC']
MAX_SPEED = 0            # cps value meaning "as fast as possible"
BOOT_MAX = 16            # the OS's start-up is 3 instructions; Skip to main gives up after this many
FRAME = 1 / 30           # state broadcast interval while running
IDLE_POLL = 0.02         # select() timeout while nothing is running
HEX_DEFAULT = (USER_BASE, 256)
HEX_MAX = 64 * 1024        # bytes the Memory tab may ask for at once (each state message carries them)
STACK_SHOWN = 128        # bytes of the stack sent with each state (SP up to the top of SRAM)
PICO_VID = 0x2E8A
MACHINES = ('multicycle', 'm0plus')
PIPE_SYNC = 256          # lay out the pipeline at least this often at max speed
WALK_FIRST = 40          # the walkthrough's first page: rows sent as soon as they are made
WALK_PAGE = 200          # rows per later page
WALK_SLICE = 0.008       # seconds of walkthrough building between looks at the GUI's commands
CONSOLE_BATCH = 4096          # printed characters sent at once at most (and at every state update)
CONSOLE_RESEND = 64 * 1024    # characters of earlier output a Step back puts back in the console
RUN_SLICE = 0.01              # seconds a full-speed Run runs between looks at the GUI's commands
RUN_CHUNK = 200_000           # most instructions per run_until call (the size adapts, from 2,000)
JUMP_SYNC_STEPS = 300_000     # a Step back / Go here that replays more than this runs in slices
WALK_LIMIT_MAX = 5000         # most steps one walkthrough may run (the panel asks for 500)
RUN_SHARED_MAX = 10_000_000  # both cores' instructions for one core-0 step (core 0 asleep, core 1 busy)
JUMP_CHUNK = 50_000           # instructions replayed between looks (I/O-heavy code runs ~1 M/s)
JUMP_SLICE = 0.05             # seconds of replay between looks
C_LINE_LIMIT = 100_000         # most instructions one Step C line runs (a long loop on one line)
GOTO_AHEAD = 10_000           # Go here may go this far past the furthest step run (the walkthrough lists 500)
MAX_CPS = 1_000_000_000       # the fastest set speed (cycles a second) a command may ask for
# Commands that only read: they may come in while a long Step back replays.
# Any other command stops the replay first, and the machine stays where it was.
JUMP_KEEPS = frozenset({'state', 'view_mem', 'perf', 'heat', 'walkthrough', 'pipe_walkthrough',
                        'inside', 'hw_info', 'hw_discover_status', 'hw_discover_detail'})

# ── the private connection (see the module docstring) ─────────────────────────
TOKEN_ENV = 'PICOSIM_TOKEN'
HELLO_TIMEOUT = 1.0      # seconds a new connection has to send its hello (the GUI sends it at
                         # once; a silent connection holds off the GUI only this long)
HELLO_MAX = 4096         # bytes a hello may take
MAX_LINE = 1 << 20       # bytes in one command line (the largest real ones are a few KB)
SEND_TIMEOUT = 30.0      # seconds a send may wait for the GUI to read

# Every command the GUI may send (Server.cmd_<name>), grouped by what it may
# touch.  FILES: reads or writes files the user chose.  HARDWARE: talks to a
# real board, serial port or debug probe; the GUI sends these only from a
# button the user pressed.  Everything else stays inside the simulator.
SIM_COMMANDS = frozenset({
    'use_last_build', 'reload', 'step_cycle', 'step_insn', 'run', 'step_back', 'goto',
    'set_options', 'run_to_main', 'step_over', 'set_machine', 'set_speed', 'pause', 'set_bp',
    'clear_bp', 'toggle_bp', 'set_reg', 'set_flag', 'write_mem', 'view_mem', 'gpio_set',
    'console_input', 'state', 'perf', 'heat', 'heat_baseline', 'walkthrough', 'inside',
    'pipe_walkthrough', 'set_mode', 'hw_info', 'explain_cycle', 'hw_discover_status', 'hw_discover_detail',
    'hw_discover_open_case', 'cores'})
SIM_COMMANDS |= {'c_view', 'step_c_line', 'step_back_c_line'}   # the C view (cview.py)
FILE_COMMANDS = frozenset({'load', 'set_settings', 'heat_export', 'hw_export'})
FILE_COMMANDS |= {'set_c_opt'}                        # the C view: rebuild at another -O level
HARDWARE_COMMANDS = frozenset({
    'serial_list', 'serial_open', 'serial_close', 'flash', 'hw_connect', 'hw_disconnect',
    'hw_run', 'hw_stop', 'hw_discover_run', 'hw_discover_stop', 'hw_discover_answer',
    'hw_discover_flash'})
COMMANDS = SIM_COMMANDS | FILE_COMMANDS | HARDWARE_COMMANDS

# Argument types checked before a command runs (the handlers check values).
_TEXT, _NUM, _FLAG = (str,), (int, float), (bool,)
ARG_TYPES = {
    'load': {'path': _TEXT},
    'set_settings': {'values': (dict,), 'defaults': _FLAG},
    'heat_export': {'path': _TEXT, 'format': _TEXT},
    'hw_export': {'path': _TEXT, 'kind': _TEXT},
    'serial_open': {'port': _TEXT},
    'hw_connect': {'kind': _TEXT, 'host': _TEXT, 'port': _NUM, 'openocd': _TEXT,
                   'speed': _NUM, 'input': _TEXT, 'tests': (list,), 'max_steps': _NUM,
                   'stop_on_diff': _FLAG},
    'hw_run': {'input': _TEXT, 'tests': (list,), 'max_steps': _NUM, 'stop_on_diff': _FLAG},
    'hw_discover_run': {'campaign': _TEXT, 'action': _TEXT, 'confirmed': _FLAG,
                        'fresh': _FLAG},
    'hw_discover_flash': {'campaign': _TEXT, 'action': _TEXT, 'index': _NUM},
    'hw_discover_open_case': {'campaign': _TEXT, 'index': _NUM},
    'console_input': {'text': _TEXT},
    'set_c_opt': {'level': _TEXT},
    'step_c_line': {'limit': _NUM},
    'heat': {'layer': _TEXT},
    'inside': {'block': _TEXT, 'bit': _NUM, 'cycle': _NUM, 'what_if': _NUM},
    'explain_cycle': {'index': _NUM},
}

# The RP2040 has two cores (Stage 5).  These commands read or change one
# core's registers and flags, so they take an optional 'core' (0 or 1,
# default 0).  Memory and the pins are shared by both cores, and running
# steps core 0 only until both run on one clock (Stage 5, T3), so no other
# command takes one.  The Inside view takes one too, to answer for the core
# tab the student is looking at.
CORE_COMMANDS = frozenset({'state', 'set_reg', 'set_flag', 'inside'})


def _arg_problem(cmd, msg):
    """Why msg's arguments have the wrong types for `cmd`, or None."""
    if 'core' in msg:
        n = msg['core']
        if cmd not in CORE_COMMANDS:
            return "takes no 'core' (only state, set_reg, set_flag and inside do)"
        if isinstance(n, bool) or not isinstance(n, int) or n not in (0, 1):
            return "'core' must be 0 or 1"
    for key, types in ARG_TYPES.get(cmd, {}).items():
        v = msg.get(key)
        if v is None:
            continue
        if isinstance(v, bool) and bool not in types:
            return f"'{key}' must be {'text' if types == _TEXT else 'a number'}"
        if not isinstance(v, types):
            want = {_TEXT: 'text', _NUM: 'a number', _FLAG: 'true or false'}.get(
                types, types[0].__name__)
            return f"'{key}' must be {want}"
    return None

# A call to the OS's console functions, as `symbolic` shows it ("bl putchar").
_CONSOLE_CALL = re.compile(r'^bl\s+(putchar|getchar)$')
_BRANCH = re.compile(r'^(b|bl|b(?:eq|ne|hs|cs|lo|cc|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al))(\s+)#(0x[0-9a-f]+|\d+)$')


def _saved(mtime):
    """When a file was saved, as the GUI shows it: 10:42:13."""
    return time.strftime('%H:%M:%S', time.localtime(mtime)) if mtime else ''


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def symbolic(text, sym_map):
    """`text` as the student wrote it where the disassembler cannot know: a
    branch or call to a labelled address shows the label (bl #0x10 → bl putchar)."""
    m = _BRANCH.match(text.strip())
    if m:
        name = sym_map.get(int(m.group(3), 0))
        if name:
            return f"{m.group(1):<8} {name}"
    return text


def tidy_source(src):
    """A source line with its runs of spaces squeezed, so more of it fits:
    'movs    r0, #'H'        @ R0 = …' → "movs r0, #'H'   @ R0 = …"."""
    for mark in ('@', '/*'):
        i = src.find(mark)
        if i > 0:
            return ' '.join(src[:i].split()) + '   ' + src[i:].strip()
    return ' '.join(src.split())


def heat_model_name(model):
    from .timing import MACHINE_NAMES
    return MACHINE_NAMES['m0plus' if model == 'm0plus' else 'multicycle']


def changed_bytes(before, after, base=0, block=256):
    """{base + i} for every i where the byte strings differ (same length).
    Compares whole blocks first and looks byte by byte only inside the
    blocks that differ: SRAM is 264 KB, so a plain loop took ~13 ms per
    Step back (review panel E5)."""
    if before == after:
        return set()
    out = set()
    for a in range(0, len(after), block):
        x, y = before[a:a + block], after[a:a + block]
        if x != y:
            out.update(base + a + i for i in range(len(y)) if x[i] != y[i])
    return out


def _flash_missing():
    """In the one-download package (PICOSIM_PACKAGED, set by the GUI), what
    Flash still needs, in one sentence; None when it can build.  The package
    simulates and assembles on its own; building for a real Pico needs the
    Pico SDK and an Arm toolchain with its C library, which it does not ship
    (docs/internal/research-plan.md R4b)."""
    if not os.environ.get('PICOSIM_PACKAGED'):
        return None
    from . import uf2
    sdk_ok = os.path.isdir(uf2._sdk_path()) or shutil.which('git')   # uf2 clones it with Git
    if sdk_ok and uf2._arm_gcc() and uf2._has_newlib(uf2._arm_gcc()):
        return None
    return ("Flashing a real Pico needs two more downloads that this package does not include: "
            "Git (picosim fetches the Raspberry Pi Pico SDK with it) and the Arm GNU Toolchain "
            "(installation.md, steps 4 and 5). Everything else, the simulator included, works "
            "without them.")


class Server:
    def __init__(self, port, token=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(('127.0.0.1', port))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self._pins_sent = None       # the GPIO list in the last state sent (_send_state_now)
        # the secret the GUI must send first (module docstring); made here
        # unless the launcher made one
        self.token = token or secrets.token_hex(32)
        self.conn = None
        self.rxbuf = b''
        self._skipping = False     # dropping the rest of a line longer than MAX_LINE

        self.prog = None
        self.path = None
        self.breakpoints = set()
        self.inp = deque()
        self.running = False
        self.cps = MAX_SPEED
        self.cycle_credit = 0.0
        self.last_tick = 0.0
        self.last_frame = 0.0
        self.waiting_input = False
        self.history = []          # cycles of the current / last instruction
        self.insn_snap = None      # explain.snap of the machine when that instruction began
        self.changed = set()       # names changed by the last user action
        self.writer = {}           # name -> address of the instruction that changed it
        self.action = 'step'       # what the last user action was (see _begin_action)
        self.pin_edit = None       # (pin, 0 / 1 / None): the input pin the last action drove
        self.mem_changed = set()   # byte addresses written by the last action
        self.hexview = HEX_DEFAULT
        self.exit_code = None
        self.fault = None          # why the CPU stopped, if it faulted
        self.gpio_before = []      # pin states at the start of the last action
        self.dirty = False         # a state update is pending
        self.unsent = False        # Run has made progress the GUI has not been sent

        self.mode = 'sim'          # 'sim' or 'pico'
        self.machine = 'multicycle'  # what Step Cycle steps: see MACHINES
        self.pipe = None             # Pipeline of the loaded program
        self.serial = None
        self.serial_buf = ''         # serial text not shown yet (may end in half a pin frame)
        self.board_pins = None       # (levels, output-enables) last reported by a real board
        self.board_changed = []      # pins that changed in the board's last report
        self.flash_thread = None
        self.flash_result = None
        self.watch_mtime = None      # the loaded file's modification time (auto-reload)
        # Level 1 hides the built-in OS: start at main and step over calls into the OS
        self.skip_boot = False
        self.step_over_os = False
        self.stop_at = None          # (return address, SP) while a Step over runs
        self.boot_steps = 0          # OS start-up instructions already run (skip_boot)
        # Step back rebuilds the machine by running a fresh copy up to the
        # wanted point; these make that replay identical to what happened.
        self.keys_used = []          # characters getchar consumed, in order
        self.journal = []            # [(position, kind, data)]: pin clicks and edits
        self.cmd_core = 0            # the core the command in progress names (CORE_COMMANDS)
        self._console_out, self._console_n = [], 0   # printed, not yet sent (flush_console)
        self.out_text = ''           # what the program printed since it was loaded
        self.challenge = None        # the program's @ Expect checks (picosim/challenge.py)
        self.check_results = None    # their results once the program has halted
        self.stretch_counts = None   # the run's own-code counts for @ Stretch goals (challenge.measure)
        self.heat_overview = heat.Overview()   # coarse heat-map samples past the trace's end
        self.watch_next = 0.0
        # "Explain this step": the machine before the last user action, what
        # that action was, and the explanation built from them (explain.py)
        self.step_kind = 'load'      # load, insn, cycle, call, run, back, edit, pipe
        self.before = None
        self.insn_before = None      # the machine when the current instruction began
        self.explainer = None
        self.explanation = None
        self.explain_due = False
        self.explain_id = 0
        # Memory tab: what put each word on the stack, {word address: (value, note)};
        # a note is shown only while the word still holds that value
        self.mem_notes = {}
        self._push_k = 0             # which register of the current PUSH is being written
        self._hw = None              # Testing: picosim vs. a real RP2040 (picosim/hwtest)
        # Which build is loaded: rev counts successful loads, saved is when the
        # file it came from was saved.  After a save that does not build, the
        # last good build stays loaded but stale (see _stale_msg), and Run and
        # Step are refused until the file builds or the student picks it.
        self.rev = 0
        self.saved = ''
        self.stale = None
        self.symbols = {}            # label name -> address, for the challenge's memory checks
        self.walk_job = None         # a walkthrough being sent a page at a time (poll_walk)
        self.jump_job = None         # a long Step back / Go here replaying in slices (poll_jump)
        self._run_chunk = 2000       # instructions per run_until call, adapted to the speed seen

    # ── transport ────────────────────────────────────────────────────────────

    # What the program printed since it was loaded.  Kept as a list of pieces
    # (each putchar appends one) and joined only when read, so a program that
    # prints for a long time costs the same per character at the end as at
    # the start (review panel S5).
    @property
    def out_text(self):
        if len(self._out) > 1:
            self._out[:] = [''.join(self._out)]
        return self._out[0] if self._out else ''

    @out_text.setter
    def out_text(self, text):
        self._out = [text] if text else []
        self._out_len = len(text)

    def _printed(self, text):
        """The program printed `text`: keep it and send it to the console."""
        self._out.append(text)
        self._out_len += len(text)
        self._console_out.append(text)
        self._console_n += len(text)
        if not self.running or self._console_n >= CONSOLE_BATCH:
            self.flush_console()           # a Run sends it in batches; a step at once

    def flush_console(self):
        """Send what the program printed since the last time, as one message."""
        if self._console_out:
            text = ''.join(self._console_out)
            self._console_out, self._console_n = [], 0
            self.send({'type': 'console', 'text': text, 'source': 'sim',
                       'core': getattr(self, '_print_core', None)})

    def send(self, obj):
        if not self.conn:
            return
        try:
            self.conn.sendall((json.dumps(obj) + '\n').encode())
        except OSError:
            self.conn = None

    def error(self, message):
        self.flush_console()               # the program's last output comes before the error
        self.send({'type': 'error', 'message': message})

    def console(self, text, source='sim'):
        self.flush_console()               # the program's own output comes first
        self.send({'type': 'console', 'text': text, 'source': source})

    def hello_ok(self, line):
        """Whether `line` (bytes) is the hello with this run's secret."""
        try:
            msg = json.loads(line)
        except ValueError:
            return False
        if not isinstance(msg, dict) or msg.get('cmd') != 'hello':
            return False
        token = msg.get('token')
        return isinstance(token, str) and hmac.compare_digest(token.encode(), self.token.encode())

    def _hello(self, conn):
        """(True, bytes after the hello) when `conn` sends the right hello in
        time, else (False, b'')."""
        conn.settimeout(HELLO_TIMEOUT)
        end = time.monotonic() + HELLO_TIMEOUT
        buf = b''
        try:
            while b'\n' not in buf:
                left = end - time.monotonic()
                if left <= 0 or len(buf) > HELLO_MAX:
                    return False, b''
                conn.settimeout(left)
                data = conn.recv(HELLO_MAX)
                if not data:
                    return False, b''
                buf += data
        except OSError:
            return False, b''
        line, rest = buf.split(b'\n', 1)
        return (True, rest) if len(line) <= HELLO_MAX and self.hello_ok(line) else (False, b'')

    def accept_gui(self):
        """Wait for the GUI: the first connection whose hello carries the
        secret.  Any other connection is closed; once the GUI is in, nothing
        else can connect."""
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return None
            ok, rest = self._hello(conn)
            if ok:
                self.sock.close()
                self.rxbuf = rest
                return conn
            try:
                conn.close()
            except OSError:
                pass

    def _take(self, data):
        """Add received bytes; dispatch each complete line.  A line longer
        than MAX_LINE is dropped (with one error) up to its newline."""
        self.rxbuf += data
        while True:
            nl = self.rxbuf.find(b'\n')
            if nl < 0:
                if len(self.rxbuf) > MAX_LINE:
                    if not self._skipping:
                        self.error(f"a command longer than {MAX_LINE} bytes was ignored")
                    self._skipping = True
                    self.rxbuf = b''
                return
            line, self.rxbuf = self.rxbuf[:nl], self.rxbuf[nl + 1:]
            if self._skipping:
                self._skipping = False
                continue
            if len(line) > MAX_LINE:
                self.error(f"a command longer than {MAX_LINE} bytes was ignored")
            elif line.strip():
                self.dispatch(line)

    def serve_forever(self):
        self.conn = self.accept_gui()
        if self.conn is None:
            return
        # Sends block (a burst of updates must never look like a hang-up), but
        # only for SEND_TIMEOUT: a GUI that stops reading is disconnected.
        # Reads only happen after select() reports data, so they never block.
        self.conn.settimeout(SEND_TIMEOUT)
        self.send(teaching.facts())
        if self.rxbuf:                # commands sent right behind the hello
            self._take(b'')
        if self.path:
            self.cmd_load({'path': self.path})
        else:
            self.send_state()
        while self.conn:
            busy = self.running and not self.waiting_input
            try:
                wait = self._wait()
            except Exception:          # never let a bad setting stop the loop
                wait = IDLE_POLL
            r, _, _ = select.select([self.conn], [], [], wait)
            try:
                if r:
                    try:
                        data = self.conn.recv(65536)
                    except OSError:
                        break
                    if data == b'':
                        break          # GUI closed the connection
                    self._take(data)
                    # what the commands just did counts: a Pause, Load or Go
                    # here must not be followed by one more slice of the old Run
                    busy = self.running and not self.waiting_input
                self.poll_jump(JUMP_SLICE)
                self.poll_serial()
                self.poll_flash()
                self.poll_hw()
                self.poll_file()
                if busy:
                    self.run_slice()
                self.poll_walk(0.003 if busy else WALK_SLICE)
                if self.dirty:
                    self._send_state_now()
                self.flush_console()
            except Exception as e:     # keep the server alive for the GUI
                self.running = False
                self.error(f"internal error: {e!r}")
                self.dirty = True
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
            self.conn = None
        self.close_serial()
        if self._hw:
            self._hw.disconnect()           # stops OpenOCD too

    def _wait(self):
        """How long the loop may sleep in select(): not at all while running
        flat out, until the next clock cycle is due at a set speed, otherwise
        a short poll (serial, flash, file changes).  A command from the GUI
        wakes it at once, so sleeping never delays a key press."""
        if self.walk_job is not None or self.jump_job is not None:
            return 0                       # the walkthrough's next page, or a replay, is being built
        if not self.running or self.waiting_input:
            return IDLE_POLL
        if self.cps == MAX_SPEED or self.stop_at is not None:
            return 0
        due = (1.0 - self.cycle_credit) / self.cps - (time.monotonic() - self.last_tick)
        if self.unsent:
            due = min(due, FRAME - (time.monotonic() - self.last_frame))
        return min(max(0.0, due), IDLE_POLL)

    def dispatch(self, line):
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return self.error(f"bad JSON: {line[:80]!r}")
        if not isinstance(msg, dict):
            return self.error(f"bad command: {line[:80]!r}")
        cmd = msg.get('cmd', '')
        if not isinstance(cmd, str) or cmd not in COMMANDS:
            return self.error(f"unknown command '{str(cmd)[:40]}'")
        problem = _arg_problem(cmd, msg)
        if problem:
            return self.error(f"{cmd}: {problem}")
        if self.jump_job is not None and cmd not in JUMP_KEEPS:
            self._cancel_jump()
        handler = getattr(self, 'cmd_' + cmd)
        self.cmd_core = msg.get('core', 0)
        try:
            handler(msg)
        except Exception as e:     # keep the server alive for the GUI
            self.error(f"{cmd}: {e}")
        finally:
            self.cmd_core = 0

    # ── state snapshot ───────────────────────────────────────────────────────

    @property
    def core(self):
        """Core 0, or the core the command in progress names (CORE_COMMANDS)."""
        return self.prog.cpu.cores[self.cmd_core] if self.prog else None

    def cores_summary(self):
        """Both cores in brief, for the state message."""
        return [{'core': c.core_id, 'parked': c.parked, 'halted': c.halted, 'pc': c.pc}
                for c in self.prog.cpu.cores]

    def dual_view(self):
        """Both cores for the dual-core views (Stage 5 T6): core tabs, two PC
        arrows, the SIO panel and the console's core marks at Levels 3-4, the
        "Core 1" badge at Levels 1-2.  None until the program launches core 1
        (then kept for this build, so Step back keeps the tabs): a program
        that never uses core 1 looks as before."""
        cpu = self.prog.cpu
        if len(cpu.cores) < 2:
            return None
        build = (self.prog.path, self.rev)
        if cpu.cores[1].parked and getattr(self, '_dual_build', None) != build:
            return None
        self._dual_build = build
        cores = []
        rom_asm = getattr(cpu, 'core1_rom_asm', None) or {}   # core 1's boot ROM wait loop
        for c in cpu.cores:
            cur = c.insn_addr if c.in_insn else c.pc
            cores.append({
                'core': c.core_id, 'parked': c.parked, 'halted': c.halted, 'sleeping': c.sleeping,
                # decision E6: core 1 stops when core 0's main returns
                'stopped': c.core_id != 0 and cpu.cores[0].halted,
                'running': not (c.parked or c.halted or c.sleeping or (c.core_id != 0 and cpu.cores[0].halted)),
                'pc': c.pc, 'insn_addr': cur,
                'insn_text': self.prog.asm_map.get(cur) or rom_asm.get(cur, '???'),
                'in_insn': c.in_insn, 'regs': list(c.regs),
                'flags': {'N': c.N, 'Z': c.Z, 'C': c.C, 'V': c.V},
                'datapath': c.datapath, 'next_state': c.next_state(),
                'cycle_index': c.cycle_index, 'insn_total': c.insn_total,
                'steps': c.steps, 'cycles': c.cycles, 'm0_cycles': c.m0_cycles,
                'bus_wait_cycles': getattr(c, 'bus_wait_cycles', None)})
        sio = getattr(cpu, 'sio', None)
        return {'cores': cores, 'sio': sio.state() if sio is not None else None}

    def cmd_cores(self, msg):
        """Both cores and the SIO now (dual_view), or cores: None."""
        if self.prog is None:
            return self.error("cores: no program is loaded")
        self.send(dict(self.dual_view() or {'cores': None, 'sio': None}, type='cores'))

    def core_state(self, n):
        """One core's registers and flags: the reply to state with 'core'."""
        c = self.prog.cpu.cores[n]
        return {'type': 'core_state', 'core': n, 'parked': c.parked, 'halted': c.halted,
                'regs': list(c.regs), 'flags': {'N': c.N, 'Z': c.Z, 'C': c.C, 'V': c.V},
                'pc': c.pc, 'steps': c.steps, 'cycles': c.cycles, 'm0_cycles': c.m0_cycles}

    def mem_hex(self, addr, length):
        c = self.core
        sp = memmap.span(addr, 1)
        if sp is None:
            return ''                    # not memory: the Memory tab shows nothing there
        length = max(0, min(length, sp[1] - addr))
        return c.get_mem_slice(addr, length).hex() if length else ''

    def send_state(self):
        """Schedule a state update; queued commands produce a single message."""
        self.dirty = True

    def _send_state_now(self):
        self.flush_console()
        self.dirty = False
        c = self.core
        if c is None:
            return self.send({'type': 'state', 'loaded': False, 'mode': self.mode, 'path': self.path or '',
                              'serial': self.serial.port if self.serial else None, 'build': None})
        pc = c.pc
        hx_addr, hx_len = self.hexview
        cur = c.insn_addr if c.in_insn else pc
        pins = self.gpio_pins()
        before = {p['pin']: p for p in self.gpio_before}
        gpio_changed = [p['pin'] for p in pins
                        if p['pin'] in before and
                        (p['level'], p['dir']) != (before[p['pin']]['level'], before[p['pin']]['dir'])]
        if self.board_live():
            gpio_changed = self.board_changed
        self.send({
            'type': 'state', 'loaded': True, 'path': self.prog.path,
            'regs': list(c.regs), 'flags': {'N': c.N, 'Z': c.Z, 'C': c.C, 'V': c.V},
            'datapath': c.datapath, 'cores': self.cores_summary(),
            'pc': pc, 'halted': c.halted, 'exit_code': self.exit_code, 'fault': self.fault,
            'steps': c.steps, 'cycles': c.cycles, 'boot_steps': self.boot_steps,
            'os_steps': self.os_steps() if self.step_over_os else None,
            'build': {'rev': self.rev, 'saved': self.saved, 'stale': self._stale_msg()},
            'at_boot': self.at_boot(),
            'can_back': self.mode == 'sim' and (c.in_insn or c.steps > (self.boot_steps if self.skip_boot else 0)),
            'in_insn': c.in_insn, 'next_state': c.next_state(),
            'cycle_index': c.cycle_index, 'insn_total': c.insn_total,
            'insn_addr': cur, 'insn_text': self.prog.asm_map.get(cur, '???'),
            'running': self.running, 'cps': self.cps,
            'waiting_input': self.waiting_input,
            # a Step over still inside its call (a loop waiting for a pin, or a
            # call that never returns): the GUI says so, so it does not look frozen
            'in_call': self.running and self.stop_at is not None and not self.waiting_input,
            'keys_typed': len(self.keys_used) + len(self.inp),
            'breakpoints': sorted(self.breakpoints),
            'history': self.history,
            'changed': sorted(self.changed),
            'checks': self._checks(),
            'checks_edited': self.edited_by_hand(),
            'stretch': self._stretch(),
            'changed_by': {n: a for n, a in self.writer.items() if n in self.changed},
            'action': self.action,
            'mem_changed': sorted(self.mem_changed),
            'hexview': {'addr': hx_addr, 'data': self.mem_hex(hx_addr, hx_len)},
            'stack': self.stack_view(),
            'mem_access': [] if self.running else self.mem_accesses(),
            'gpio_changed': gpio_changed,
            'gpio_source': 'board' if self.board_live() else 'sim',
            'mode': self.mode,
            'serial': self.serial.port if self.serial else None,
            'machine': self.machine,
            'pipe': self.pipe.view() if self.machine == 'm0plus' else None,
            'pipe_from': self.pipe.seq0 if self.machine == 'm0plus' else None,
            'explain': self._explanation(),
            'exceptions': self.exception_view(),
            'sleeping': c.sleeping,
            'dual': self.dual_view(),
            # the 30 pins only when they differ from the last state sent: up
            # to 30 states a second, and the list was a third of each (review
            # panel E6).  The GUI keeps the last list it got (backend.gd).
            **({} if pins == self._pins_sent else {'gpio': pins}),
        })
        self._pins_sent = pins

    def exception_view(self):
        """Mode, pending/active exceptions, SysTick, TIMER and the stack
        pointers, for the registers panel and the board (Stage 4)."""
        c = self.core
        try:
            st = c.exc_state()
        except Exception:                 # noqa: BLE001 - an old core build
            return None
        cpu = self.prog.cpu
        names = lambda ns: [CPUCore.exc_label(n) for n in ns]
        st['pending_names'] = names(st['pending'])
        st['active_names'] = names(st['active'])
        st['timer'] = cpu.timer.state() if cpu.timer else None
        st['uart_on'] = bool(cpu.uart and cpu.uart.cr & 1)
        st['recent'] = c.exceptions(8)
        return st

    def _explanation(self):
        """The "Explain this step" text for the last user action, built once
        when the action is over (never while Run is on: explanations are
        for stepping, and building one every frame would cost time)."""
        if self.running and not self.waiting_input:
            self.explain_due = True           # explain where Run stops
            return {'kind': 'running'}
        if self.explain_due:
            self.explain_due = False
            try:
                self.explanation = explain.build(self)
            except Exception as e:            # never let an explanation break stepping
                self.explanation = {'kind': 'error', 'now': {'head': '', 'simple':
                                    f"(picosim could not explain this step: {e!r})", 'detail': []}, 'next': None}
            self.explain_id += 1
            self.explanation['id'] = self.explain_id
        return self.explanation

    def _checks(self):
        """The challenge's results once the program has finished (not after a
        fault), else None.  Worked out once per halt; Step back clears them.
        A memory check (mem8 / mem16 / mem32) reads SRAM without running
        anything; a flags check reads the final N, Z, C and V."""
        c = self.core
        if not (self.challenge and c.halted and self.fault is None and self.mode == 'sim'):
            self.check_results = None
        elif self.check_results is None:
            peek = lambda a, n: int.from_bytes(c.get_mem_slice(a, n), 'little')
            flags = {f: getattr(c, f) for f in 'NZCV'}
            self.check_results = challenges.run(self.challenge, c.regs, self.out_text, self.symbols, peek, flags)
            self.stretch_counts = None
            if self.challenge.get('stretch') and all(r['ok'] for r in self.check_results):
                g = self.prog.cpu.gpio
                self.stretch_counts = challenges.measure(c.profile(), challenges.code_bytes(self.prog.sections),
                                                         g.input_reads if g is not None else 0)
        return self.check_results

    def edited_by_hand(self):
        """A register, flag or memory value was typed in by hand during this
        run (review A15): a challenge checked now may pass because of the
        edit, not the program.  The GUI says "checked after you edited a
        value".  Step back past the edit, or Reload, clears it.  Driving an
        input pin is not counted: that is how a button is pressed."""
        return any(kind in ('reg', 'flag', 'mem') for _, kind, _ in self.journal)

    def _stretch(self):
        """The challenge's Stretch goals (challenge.stretch): listed until
        the program halts normally with every Expect line passed, then
        scored on the program's own code (never the OS), or not scored when
        the run read input.  None without Stretch lines."""
        if not (self.challenge and self.challenge.get('stretch')):
            return None
        results = self._checks()
        return challenges.stretch(self.challenge, results, self.stretch_counts if results else None)

    def os_steps(self):
        """Instructions run inside the built-in OS so far (its start-up and
        every putchar / getchar): at Level 1 the count shown is the
        program's own instructions, so a Step over putchar adds one."""
        return sum(r['execs'] for r in self.core.profile() if in_os(r['addr']))

    # ── which build is loaded ────────────────────────────────────────────────

    def _stale_msg(self):
        """None, or what the GUI says when the newest save did not build: the
        file and when it was saved, its first mistake, and the build still
        loaded (`accepted`: the student chose to run that one)."""
        st = self.stale
        if not st:
            return None
        return dict(st, loaded=os.path.basename(self.prog.path) if self.prog else '',
                    loaded_saved=self.saved)

    def _blocked(self, what='run'):
        """Run, Step and the rest are refused while the newest save does not
        build (until it does, or the student picks the last good build)."""
        st = self.stale
        if not st or st.get('accepted'):
            return False
        self.error(f"{st['file']} (saved {st['saved']}) has a mistake, so there is nothing new to {what}. "
                   "Fix it and save, or click Use the last build.")
        self.send_state()
        return True

    def cmd_use_last_build(self, msg):
        """The stale strip's Use the last build: go on with the build that is
        still loaded.  For another file that failed, that means going back
        to the loaded program's own file."""
        if not self.stale or not self.prog:
            return self.send_state()
        if self.stale['path'] != self.prog.path:
            self.path = self.prog.path
            self.watch_mtime = _mtime(self.path)
            self.stale = None
            self.console(f"[back to {os.path.basename(self.path)}]\n", 'system')
        else:
            self.stale['accepted'] = True
            self.console(f"[running the last build of {os.path.basename(self.path)} that worked "
                         f"(saved {self.saved}); your newest save still has a mistake]\n", 'system')
        self.send_state()

    def send_program(self):
        p = self.prog
        c = self.core
        listing = []
        uses_io = False          # a literal of the program's own is a peripheral address
        uses_console = False     # the program's own code calls putchar or getchar (G3-a)
        addrs = sorted(p.asm_map)
        for i, addr in enumerate(addrs):
            text = p.asm_map[addr]
            if text.startswith('.'):               # data: .word / .hword / .byte / .ascii
                size = {'.word': 4, '.hword': 2, '.byte': 1}.get(text.split()[0])
                if size:
                    value = int.from_bytes(c.get_mem_slice(addr, size), 'little')
                    raw = f"{value:0{2 * size}X}"
                    uses_io |= size == 4 and not in_os(addr) and value >= 0x40000000
                else:
                    n = (addrs[i + 1] if i + 1 < len(addrs) else addr + 16) - addr
                    raw = c.get_mem_slice(addr, min(n, 4)).hex(' ').upper() + ('…' if n > 4 else '')
            else:
                hw = c.read16(addr)
                wide = c.is_32bit_thumb(hw)
                raw = f"{hw:04X}" + (f" {c.read16(addr + 2):04X}" if wide else '')
            line, src = p.source.get(addr, (0, ''))
            shown = symbolic(text, p.sym_map)
            uses_console |= not in_os(addr) and _CONSOLE_CALL.search(shown) is not None
            if text.startswith('.') and not src.startswith('.'):
                line, src = 0, ''          # a literal pool: not the ldr line that made it
            listing.append({'addr': addr, 'raw': raw, 'text': text,
                            'shown': shown,
                            'label': p.sym_map.get(addr, ''), 'line': line, 'source': tidy_source(src),
                            'os': in_os(addr)})
        self.send({'type': 'program', 'path': p.path, 'main': p.main_addr,
                   'listing': listing, 'settings': prog_settings.describe(p.path),
                   'regions': self.regions(), 'uses_io': uses_io, 'uses_console': uses_console,
                   'challenge': self.challenge and {'task': self.challenge['task'],
                                                    'checks': [t for t, _ in self.challenge['checks']],
                                                    'hint': self.challenge.get('hint', ''),
                                                    'stretch': [t for t, _ in self.challenge.get('stretch', [])]},
                   'rev': self.rev, 'saved': self.saved,
                   # every label, data ones too, for the Memory tab's Go to box
                   'labels': {**{name: addr for addr, name in p.sym_map.items()},
                              **p.label_map}})

    def regions(self):
        """Where things are in memory, for the Memory tab's map and colors:
        the program's sections, the OS's code, and runs of instruction vs data
        bytes ([start, end, 'insn' | 'lit']) in the code."""
        p = self.prog
        addrs = sorted(p.asm_map)
        runs = []
        for i, a in enumerate(addrs):
            text = p.asm_map[a]
            if i + 1 < len(addrs):
                end = addrs[i + 1]
            else:
                end = a + 2
            if not text.startswith('.'):
                hw = self.core.read16(a)
                end = min(end, a + (4 if self.core.is_32bit_thumb(hw) else 2))
            kind = 'lit' if text.startswith('.') else 'insn'
            if runs and runs[-1][2] == kind and runs[-1][1] == a:
                runs[-1][1] = end
            else:
                runs.append([a, end, kind])
        secs = {k: list(v) for k, v in p.sections.items()}
        code_end = max([v[1] for k, v in secs.items() if k == 'text'] + [USER_BASE])
        return {'sections': secs, 'runs': runs, 'program_end': code_end,
                'data_end': max([v[1] for k, v in secs.items() if k != 'text'] + [SRAM_BASE]),
                'os_code_end': max([a + 2 for a in addrs if in_os(a)] + [0]),
                'memories': [{'name': n, 'base': lo, 'end': hi, 'what': w} for n, lo, hi, w in memmap.REGIONS]}

    # ── SVC handling for the GUI console ─────────────────────────────────────

    def _svc(self, num, c=None):
        """An OS call from core `c` (either core: one console, decision E7)."""
        c = c if c is not None else self.prog.cpu.cores[0]
        self._note_print_core(c, num)
        if num == 0:
            text = svc_write_data(c).decode('latin-1')
            self._printed(text)
        elif num == 1:
            self.exit_code = c.get_reg(0)
            self.prog.cpu.cores[0].halted = True      # exit() on either core ends the program (E6)
            self.console(f"\n[program exited with code {self.exit_code}]\n", 'system')
        elif num == 2:
            self._printed(chr(c.get_reg(0) & 0xFF))
        elif num == 3:
            ch = self.inp.popleft() if self.inp else 0xFFFFFFFF
            if ch != 0xFFFFFFFF:
                self.keys_used.append(ch)
            c.set_reg(0, ch)
        else:
            raise SimulatorError(f"Unknown SVC #{num}")

    def _note_print_core(self, c, num):
        """Stage 5 T6 (E7): the console marks which core printed each line,
        so text from one core is sent apart from the other's."""
        if num in (0, 2):
            n = getattr(c, 'core_id', 0)
            if n != getattr(self, '_print_core', None):
                self.flush_console()
                self._print_core = n

    def _wire_svc(self):
        for core in self.prog.cpu.cores:
            core.svc_handler = (lambda num, c=core: self._svc(num, c))
        self.prog.cpu.key_waiting = lambda: bool(self.inp)

    def _wire_uart(self, prog):
        """UART0's TX into the console (and the printed text); its RX from
        the keys typed into the console, as getchar's are."""
        u = getattr(prog.cpu, 'uart', None)
        if u is None:
            return

        def out(text):
            self.out_text += text
            self.console(text)

        def rx(peek=False):
            if not self.inp:
                return None
            if peek:
                return self.inp[0]
            ch = self.inp.popleft()
            self.keys_used.append(ch)
            return ch
        u.out, u.rx = out, rx
        prog.cpu.uart_rx = rx

    def needs_input(self):
        """True if the next cycle (or instruction) would block on getchar."""
        if self.inp:
            return False
        c = self.core
        if c.in_insn:
            return c.next_state() == 'SVC_CALL' and (c.datapath['IR'] & 0xFF) == 3
        if not memmap.is_memory(c.pc):
            return False           # not memory: the fetch itself will fault
        return c.read16(c.pc) == 0xDF03

    # ── execution primitives ─────────────────────────────────────────────────

    def _record(self, info):
        if info['index'] == 0:
            self.history = []
            self._push_k = 0
        self.history.append(info)
        for ch in info['changes']:
            if ch['kind'] == 'mem':
                self.mem_changed.update(range(ch['addr'], ch['addr'] + ch['width']))
                if ch['width'] == 4:
                    self._note_write(info['insn_addr'], ch['addr'], ch['new'])
            else:
                self.changed.add(ch['name'])
                self.writer[ch['name']] = info['insn_addr']

    def _note_write(self, insn, addr, value):
        """Remember which instruction put a word in memory (the Memory tab's
        stack picture says "LR saved by push {r7, lr} (line 20)")."""
        text = ' '.join(self.prog.asm_map.get(insn, '?').split())
        line, src = self.prog.source.get(insn, (0, ''))
        code = ' '.join(src.split('@')[0].split('/*')[0].split()) or text
        where = f" (line {line})" if line and not in_os(insn) else (" (built-in OS)" if in_os(insn) else '')
        note = f"written by {code}{where}"
        reg = ''
        if text.startswith('push'):
            regs = sorted(re.findall(r'r\d+|lr', text.split(None, 1)[1].lower()),
                          key=lambda r: 14 if r == 'lr' else int(r[1:]))
            if self._push_k < len(regs):
                reg = regs[self._push_k].upper()
                note = f"{reg} saved by {code}{where}"
            self._push_k += 1
        # the function the instruction is in: the nearest label at or before it
        func = ''
        for a in sorted((a for a in self.prog.sym_map if a <= insn), reverse=True):
            name = self.prog.sym_map[a]
            if not name.startswith(('.', '_end')) and not name[0].isdigit():
                func = name
                break
        self.mem_notes[addr] = (value, {'note': note, 'reg': reg, 'func': func, 'insn': insn})

    def mem_accesses(self):
        """The data reads and writes the last instruction made, worked out
        from its clock cycles: [{addr, size, kind, insn}].  Fetching the
        instruction itself is not counted."""
        out = []
        mar = None
        size = 4
        for h in self.history:
            sig = h['signals']
            for sg in sig:
                if sg.startswith('SIZE='):
                    size = {'word': 4, 'halfword': 2, 'byte': 1}.get(sg[5:], 4)
            if 'MEM.EN' in sig and h['phase'] != 'FETCH' and mar is not None:
                ram = memmap.span(mar, size) is not None
                out.append({'addr': mar, 'size': size, 'insn': h['insn_addr'],
                            'kind': 'write' if 'R/W=WRITE' in sig else 'read',
                            # the bytes there now (for a read, what was read)
                            'data': self.core.get_mem_slice(mar, size).hex() if ram else '',
                            # an I/O register write: the value written
                            'value': next((ch['new'] for ch in h['changes'] if ch['kind'] == 'io'), None)})
            for ch in h['changes']:
                if ch['name'] == 'MAR':
                    mar = ch['new']
        return out

    def stack_view(self):
        """The words from SP up to the top of SRAM (at most STACK_SHOWN bytes),
        with what put each one there, if the program wrote it while stepping."""
        c = self.core
        lo = c.sp & ~3
        if not SRAM_BASE <= lo < SRAM_END:
            return {'addr': lo, 'data': '', 'notes': {}}
        n = min(STACK_SHOWN, SRAM_END - lo)
        data = c.get_mem_slice(lo, n)
        notes = {}
        for a in range(lo, lo + n, 4):
            note = self.mem_notes.get(a)
            if note and note[0] == int.from_bytes(data[a - lo:a - lo + 4], 'little'):
                notes[str(a)] = note[1]
        return {'addr': lo, 'data': data.hex(), 'notes': notes}

    def board_live(self):
        """True when the Pico board drawing should show a real board's pins."""
        return self.mode == 'pico' and self.serial is not None and self.board_pins is not None

    def gpio_pins(self):
        if self.board_live():
            levels, oe = self.board_pins
            return [{'pin': i, 'dir': 'out' if oe >> i & 1 else 'in', 'level': levels >> i & 1,
                     'pull': None, 'driven': False, 'func': 5 if oe >> i & 1 else 0x1F}
                    for i in range(30)]
        g = self.prog.cpu.gpio if self.prog else None
        return g.pin_states() if g else []

    def _begin_action(self, action='step', kind=None):
        """Start a user action: 'step', 'call' (Step over), 'run', 'back' (Step back) or 'edit'
        (a value typed into a register, flag, memory or pin).  Changes that
        no single instruction made are put down to it.  `kind` says more
        exactly what it is, for the explanation (see step_kind)."""
        self.action = action
        self.pin_edit = None       # (pin, 0 / 1 / None) when this action drives an input pin
        self.writer = {}
        self.changed = set()
        self.mem_changed = set()
        self.gpio_before = self.gpio_pins()
        c = self.core
        if c is not None:
            self.step_kind = kind or action
            self.before = {'pc': c.insn_addr if c.in_insn else c.pc, 'snap': explain.snap(c),
                           'out': self._out_len, 'steps': c.steps, 'cycles': c.cycles}
            if not c.in_insn:
                self.insn_before = self.before
            self.explain_due = True

    def _fault(self, e):
        self.core.halted = True
        self.running = False
        self.fault = str(e)
        self.error(f"CPU fault: {e}")

    def one_cycle(self):
        """Clock one cycle.  Returns False if it could not run."""
        c = self.core
        if c.halted:
            return False
        if c.in_insn and self.needs_input():
            self.waiting_input = True
            return False
        if not c.in_insn and self._two_cores(c) and self._core1_waits_for_key(c):
            self.waiting_input = True      # core 1's getchar comes first: wait for a key
            return False
        self.waiting_input = False
        if not c.in_insn:              # the machine as this instruction begins (Inside views)
            self.insn_snap = explain.snap(c)
            if self._two_cores(c):
                self.prog.cpu.before_insn(c)   # its first access may wait for the bus (T5)
        try:
            info = c.step_cycle()
            self.prog.cpu.raise_held()     # core 1 faulted inside this LDM/STM/PUSH/POP (E4)
        except (RuntimeError, SimulatorError) as e:
            self._fault(e)
            return False
        if info['state'] == 'SLEEP':
            if self._two_cores(c):         # asleep: core 1 may wake it (SEV); run on to
                return self._core0_insn(c) # core 0's next whole instruction, as the replay does
            return False                   # asleep: wait for a pin or a key
        self._record(info)
        if info['last']:
            c.check_halt()
            if self._two_cores(c) and not self._catch_up():
                return False
        return True

    # ── two cores (Stage 5 T3): core 1 follows core 0's steps ──────────────
    # cpu.run_cores' order: core 1 runs whenever it is behind core 0's clock
    # and a stop leaves it caught up, so Step, Run and Step back's replay all
    # give the same state at a core-0 position.

    def _two_cores(self, c):
        cpu = self.prog.cpu
        return c is cpu.cores[0] and cpu.core1_running()

    def _core1_waits_for_key(self, c):
        cpu = self.prog.cpu
        c1 = cpu.cores[1]
        return cpu._blocked(c1) and _order_key(c1) < _order_key(c)

    def _catch_up(self):
        try:
            self.prog.cpu.catch_up()
        except (RuntimeError, SimulatorError) as e:
            self._fault(e)
            return False
        return True

    def _core0_insn(self, c):
        """Core 0's next instruction on the shared clock (core 1 runs while
        it is behind, and while core 0 sleeps).  False if nothing moved."""
        steps = c.steps
        cpu = self.prog.cpu
        try:
            cpu.run_cores(RUN_SHARED_MAX, core0_steps=steps + 1)
        except (RuntimeError, SimulatorError) as e:
            self._fault(e)
            return False
        self.history = []
        if cpu.waiting_key and c.steps == steps:
            self.waiting_input = True              # core 1's getchar (or core 0's): wait for a key
        return c.steps != steps

    def one_insn(self, record=True):
        """Finish the current instruction (or run the next one)."""
        c = self.core
        if c.halted:
            return False
        if not record and not c.in_insn:
            if self.needs_input():
                self.waiting_input = True
                return False
            self.waiting_input = False
            if self._two_cores(c):
                return self._core0_insn(c)
            steps = c.steps
            try:
                c.step()
            except (RuntimeError, SimulatorError) as e:
                self._fault(e)
                return False
            c.check_halt()
            self.history = []
            if self._two_cores(c) and not self._catch_up():  # this instruction launched core 1
                return False
            return not (c.sleeping and c.steps == steps)     # asleep: wait for a pin or a key
        while True:
            if not self.one_cycle():
                return False
            if not c.in_insn:
                return True

    # ── 2-stage pipeline (machine 'm0plus', see picosim/pipeline.py) ────────

    def _run_insn(self):
        return self.one_insn(record=True)

    def pipe_step(self):
        return self.pipe.step(self._run_insn)

    def pipe_step_insn(self):
        return self.pipe.step_insn(self._run_insn)

    def _pipe_draining(self):
        return self.machine == 'm0plus' and self.pipe is not None and self.pipe.draining()

    # ── run loop ─────────────────────────────────────────────────────────────

    def run_slice(self):
        c = self.core
        now = time.monotonic()
        start = now
        pipe = self.machine == 'm0plus'
        if c is None or (c.halted and not self._pipe_draining()):
            self.running = False
            self.send_state()
            return
        hit = False
        if self.cps == MAX_SPEED or self.stop_at is not None:   # a Step over runs flat out
            before = list(c.regs)
            before_flags = (c.N, c.Z, c.C, c.V)
            hit = self._run_flat_out(start, pipe)
            if pipe:
                self.pipe.follow()
            if c.itrace_dropped:
                self.heat_overview.maybe(c)   # the trace is full: keep coarse samples
            after = c.regs
            ran = {REG_NAMES[i] for i in range(16) if before[i] != after[i]}
            ran |= {f for f, a, b in zip('NZCV', before_flags, (c.N, c.Z, c.C, c.V)) if a != b}
            self.changed |= ran
            self.unsent = True
        else:
            self.cycle_credit += (now - self.last_tick) * self.cps
            self.cycle_credit = min(self.cycle_credit, self.cps * 0.1 + 1)
            while self.cycle_credit >= 1:
                self.cycle_credit -= 1
                self.unsent = True
                if pipe:
                    if not self.pipe_step():
                        break
                    if self.pipe.at_breakpoint(self.breakpoints):
                        hit = True
                        break
                    continue
                if not self.one_cycle():
                    break
                if not c.in_insn and (c.pc in self.breakpoints or self._returned()):
                    hit = True
                    break
        self.last_tick = now
        if hit or (c.halted and not self._pipe_draining()):
            self.running = False
            self.stop_at = None
        # at a set speed most passes run no cycle at all: send only real progress
        if not self.running or self.waiting_input or (self.unsent and now - self.last_frame >= FRAME):
            self.last_frame = now
            self.unsent = False
            self.flush_console()
            self.send_state()

    def _run_flat_out(self, start, pipe):
        """Run at full speed for about RUN_SLICE seconds, in the C++ core
        (run_until), stopping at a breakpoint, at the end of a Step over, at
        a getchar with no key waiting, at a fault or at the end.  On the
        pipeline it stops every PIPE_SYNC instructions so the pipeline can
        catch up.  True when it stopped at a breakpoint or a Step over's end."""
        c = self.core
        stops = sorted(self.breakpoints | ({self.stop_at[0]} if self.stop_at else set()))

        def stopped_here():
            return c.pc in self.breakpoints or self._returned()

        while time.monotonic() - start < RUN_SLICE:
            want = PIPE_SYNC if pipe else self._run_chunk
            t0 = time.monotonic()
            done = 0
            if c.in_insn:                         # finish a partial instruction first
                if not self.one_insn(record=False):
                    return False
                done = 1
                if stopped_here():
                    return True
            while done < want:
                self.waiting_input = False
                try:
                    n = self.prog.cpu.run_cores(want - done, stops)   # both cores once core 1 runs (T3)
                except (RuntimeError, SimulatorError) as e:
                    self.history = []
                    self._fault(e)
                    return False
                done += n
                self.history = []
                if c.halted:
                    return False
                if n and stopped_here():
                    return True
                if done < want:
                    # before a getchar, or at a Step over's return address with
                    # the SP still deeper (a recursive call): one instruction
                    # the careful way, then on
                    if not self.one_insn(record=False):
                        return False              # waiting for a key, a fault, or the end
                    done += 1
                    if stopped_here():
                        return True
            if not pipe:
                # chunks sized from the speed just seen, so a slice stays near
                # RUN_SLICE whether the code runs at 40 M or 1 M instructions/s
                spent = time.monotonic() - t0
                if spent < RUN_SLICE / 4:
                    self._run_chunk = min(self._run_chunk * 2, RUN_CHUNK)
                elif spent > RUN_SLICE / 2:
                    self._run_chunk = max(self._run_chunk // 2, 1000)
            if pipe:
                self.pipe.sync()
        return False

    # ── commands ─────────────────────────────────────────────────────────────

    def poll_file(self):
        """Reload the program when its file is saved (checked twice a second),
        also after a failed load, so fixing a mistake and saving is enough."""
        now = time.monotonic()
        if not self.path or now < self.watch_next:
            return
        self.watch_next = now + 0.5
        m = _mtime(self.path)
        if m is not None and self.watch_mtime is not None and m != self.watch_mtime \
                and not (self.flash_thread and self.flash_thread.is_alive()):
            self.console(f"[{os.path.basename(self.path)} changed on disk: reloading]\n", 'system')
            self.cmd_load({'path': self.path})

    def cmd_load(self, msg):
        self._cancel_jump(quiet=True)       # also when a save on disk reloads (poll_file)
        path = msg.get('path') or self.path
        if not path:
            return self.error("no program to load")
        path = os.path.abspath(os.path.expanduser(path))
        self.path = path                  # kept after a failed load: Reload and auto-reload retry it
        self.watch_mtime = _mtime(path)
        saved = _saved(self.watch_mtime)
        src = path
        try:
            # assemble with the student's program settings filled in (if any)
            src = prog_settings.effective_source(path)
            prog = load_program(src)     # a settings copy finds its .includes (settings.original_folder)
        except LoadError as e:
            from . import errors
            raw = str(e)
            found = errors.explain(raw, src if src.endswith('.s') else path)
            self._failed(path, saved, found)
            self.send({'type': 'load_error', 'path': path, 'message': errors.clean(raw) or raw,
                       'errors': found, 'saved': saved, 'stale': self._stale_msg()})
            self.send_state()             # so the GUI's Reload can retry
            return
        except OSError as e:
            self._failed(path, saved, [])
            self.send({'type': 'load_error', 'path': path, 'message': str(e), 'saved': saved,
                       'stale': self._stale_msg()})
            self.send_state()
            return
        prog.path = path
        self.rev += 1
        self.saved = saved
        self.stale = None
        self.walk_job = None              # a walkthrough of the old build is not finished: drop it
        # every name the ELF defines when the loader keeps them (aliases too)
        self.symbols = {**{name: addr for addr, name in prog.sym_map.items()}, **prog.label_map,
                        **(getattr(prog, 'names', None) or {})}
        prog.cpu._core.itrace_enable(heat.TRACE_CAP)   # the heat map's timeline
        self.heat_overview = heat.Overview()
        self.prog, self.path = prog, path
        self._wire_svc()
        self._wire_uart(prog)
        self.running = False
        self.waiting_input = False
        self.history = []
        self.exit_code = None
        self.fault = None
        self.stop_at = None
        self.boot_steps = 0
        self.keys_used, self.journal, self.out_text = [], [], ''
        self.inp = deque()                # keys typed for the old program are not this one's
        self.mem_notes = {}
        self.challenge, self.check_results, self.stretch_counts = None, None, None
        challenge_error = None
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                self.challenge = challenges.parse(f.read())
        except challenges.ChallengeError as e:
            challenge_error = str(e)
        except OSError:
            pass
        if self.skip_boot:
            prog.run_to_main()
            self.boot_steps = self.core.steps   # level 1 counts from main
        self.pipe = Pipeline(self.core, prog.asm_map)
        self.explainer = explain.Explainer(prog)
        self._begin_action(kind='load')
        self.breakpoints &= set(prog.asm_map)
        self.hexview = (max(prog.main_addr, USER_BASE) & ~0xF, HEX_DEFAULT[1])
        self.send_program()
        note = ''
        if prog_settings.declared(path):
            note = " — this program has settings: click Settings in the toolbar"
        if not msg.get('quiet'):
            self.console(f"[loaded {os.path.basename(path)}{note}]\n", 'system')
        if challenge_error:
            self.console(f"[the challenge in this file cannot be checked: {challenge_error}]\n", 'system')
        for kind, name in (challenges.label_checks(self.challenge) if self.challenge else []):
            if name not in self.symbols:
                self.console(f"[the challenge checks {kind}[{name}], but this program has no label "
                             f"called {name}]\n", 'system')
        self.send_state()

    def _failed(self, path, saved, found):
        """A load that did not build.  With a program still loaded, that
        program is now stale: the GUI says so and Run and Step wait."""
        self.running = False
        self.stop_at = None
        if self.prog is None:
            self.stale = None
            return
        first = next((e for e in found if e.get('line')), None)
        self.stale = {'path': path, 'file': os.path.basename(path), 'saved': saved,
                      'line': first['line'] if first else 0,
                      'same': path == self.prog.path, 'accepted': False}

    def cmd_reload(self, msg):
        self.cmd_load({'path': self.path})

    def cmd_set_settings(self, msg):
        """Store the student's values for the loaded program's settings
        (never in the file itself) and load it again with them."""
        if not self.path:
            return self.error("no program loaded")
        try:
            if msg.get('defaults'):
                prog_settings.clear(self.path)
            else:
                prog_settings.set_values(self.path, msg.get('values') or {})
        except ValueError as e:
            return self.send({'type': 'settings_error', 'message': str(e)})
        except OSError as e:
            return self.send({'type': 'settings_error', 'message': f"could not save settings: {e}"})
        self.cmd_load({'path': self.path})


    def _settle(self):
        """Finish a Step over that is still running when the next step key
        arrives (holding S at level 1), so every press is one whole step.
        A call that takes longer than a moment is left running instead."""
        for _ in range(20):
            if self.stop_at is None or not self.running or self.waiting_input:
                return
            self.run_slice()

    def cmd_step_cycle(self, msg):
        if not self.core or self._blocked('step'):
            return
        self._settle()
        self.running = False
        self._begin_action(kind='pipe' if self.machine == 'm0plus' else 'cycle')
        if self.machine == 'm0plus':
            self.pipe_step()
        else:
            self.one_cycle()
        self.send_state()

    def cmd_step_insn(self, msg):
        if not self.core or self._blocked('step'):
            return
        self._settle()
        if self.step_over_os and self.machine != 'm0plus':
            call = self.call_at_pc()
            if call and in_os(call[1]):       # bl putchar / bl getchar: one step
                return self.cmd_step_over(msg)
        self.running = False
        self._begin_action(kind='insn')
        if self.machine == 'm0plus':
            self.pipe_step_insn()
        else:
            self.one_insn(record=True)
            self._finish_in_os()
        self.send_state()

    def _finish_in_os(self):
        """With the OS hidden, a main that has returned runs the OS's last
        instructions (bkpt) at once, so the program simply halts."""
        c = self.core
        if not self.step_over_os:
            return
        for _ in range(16):
            if c.halted or c.in_insn or not in_os(c.pc) or self.waiting_input:
                break
            if not self.one_insn(record=True):
                break

    def cmd_run(self, msg):
        c = self.core
        if not c or (c.halted and not self._pipe_draining()) or self._blocked():
            return self.send_state()
        self.cps = max(0, min(MAX_CPS, int(msg.get('cps', self.cps))))
        self._begin_action('run')
        self.stop_at = None
        self.running = True
        self.last_tick = time.monotonic()
        self.cycle_credit = 1.0
        # step off a breakpoint we are sitting on
        if self.machine == 'm0plus':
            if self.pipe.at_breakpoint(self.breakpoints):
                if self.cps == MAX_SPEED:
                    self.one_insn(record=False)
                    self.pipe.follow()
                else:
                    self.pipe_step()
        elif not c.in_insn and c.pc in self.breakpoints:
            if self.cps == MAX_SPEED:
                self.one_insn(record=False)
            else:
                self.one_cycle()
        self.send_state()

    # ── step back ───────────────────────────────────────────────────────────
    # The machine cannot be wound backwards, so Step back builds a fresh copy
    # of the program and runs it to the wanted point, with the same keys, pin
    # clicks and edits at the same moments.  A position is (instructions
    # completed, cycles into the next one).

    def _pos(self, c=None):
        # a position on the replay timeline, which follows core 0 (an edit to
        # core 1 is journaled at core 0's position too)
        c = c or (self.prog.cpu.cores[0] if self.prog else self.core)
        if c.in_insn:
            return (c.steps - 1, c.cycle_index)
        return (c.steps, 0)

    def _back_target(self, whole=False):
        """Where one Step back goes, or None at the very start.  `whole`
        (Levels 1-2, where clock cycles are not taught yet): partway through
        an instruction (waiting in getchar for a key), undo the last whole
        instruction instead of one clock cycle."""
        c = self.core
        done, k = self._pos()
        if whole:
            k = 0
        if k > 1:
            return (done, k - 1)                 # one cycle back, same instruction
        if k == 1:
            return (done, 0)                     # back to its start
        first = self.boot_steps if self.skip_boot else 0
        t = done - 1
        if self.step_over_os:
            # with the OS hidden, go back to the last line of the program itself:
            # the next instruction at state T is record seq T + 1
            addr = {r['seq']: r['addr'] for r in c.recent(512)}
            while t > first and in_os(addr.get(t + 1, OS_END)):
                t -= 1
        if t < first and whole and c.in_insn:
            return (done, 0)                     # partway through the first one: back to its start
        return (t, 0) if t >= first else None

    def _replay(self, target, keys=None):
        """A fresh copy of the program run to `target`; returns (program,
        printed text, keys consumed).  `keys` defaults to the keys getchar
        has consumed so far."""
        gen = self._replay_gen(target, keys)
        while True:
            try:
                next(gen)
            except StopIteration as done:
                return done.value

    def _replay_gen(self, target, keys=None):
        """_replay as a generator: it yields the instructions replayed so far
        every JUMP_CHUNK of them, and returns what _replay returns."""
        new = self.prog.clone()
        nc = new.cpu._core
        nc.itrace_enable(heat.TRACE_CAP)
        keys = iter(self.keys_used if keys is None else keys)
        used = []
        out = []
        ahead = []                           # a key UART RX has peeked at

        def next_key():
            return ahead.pop() if ahead else next(keys, 0xFFFFFFFF)

        def svc(num, c):
            if num == 0:
                out.append(svc_write_data(c).decode('latin-1'))
            elif num == 1:
                nc.halted = True                 # exit() on either core ends the program (E6)
            elif num == 2:
                out.append(chr(c.get_reg(0) & 0xFF))
            elif num == 3:
                ch = next_key()
                if ch != 0xFFFFFFFF:
                    used.append(ch)
                c.set_reg(0, ch)
            else:                                # as the live run (_svc) does (review A4)
                raise SimulatorError(f"Unknown SVC #{num}")
        for core in new.cpu.cores:
            core.svc_handler = (lambda num, c=core: svc(num, c))

        def uart_rx(peek=False):
            ch = next_key()
            if ch == 0xFFFFFFFF:
                return None
            if peek:
                ahead.append(ch)
            else:
                used.append(ch)
            return ch
        if getattr(new.cpu, 'uart', None) is not None:
            new.cpu.uart.out, new.cpu.uart.rx = out.append, uart_rx
        if self.skip_boot:
            new.run_to_main()

        ncpu = new.cpu
        partial = []                         # the cycles run of the instruction it stops in

        def advance(pos):
            # the live machine's order (run_cores; core 1 catches up after
            # each core-0 instruction), so both cores come out as they were
            done, k = pos
            if nc.in_insn:
                here = self._pos(nc)
                if here[0] == done and here[1] <= k:
                    k -= here[1]                 # a later cycle of the same instruction (an edit
                                                 # was journaled partway through it): go on in it
                else:                            # finish a partial instruction first
                    while nc.in_insn:
                        nc.step_cycle()
                    nc.check_halt()
                    if not nc.halted:
                        ncpu.catch_up()
            while done > nc.steps and not nc.halted:
                if not ncpu.run_cores(RUN_SHARED_MAX, core0_steps=min(done, nc.steps + JUMP_CHUNK)):
                    break
                yield nc.steps
            for _ in range(k):
                if not nc.in_insn and ncpu.core1_running():
                    ncpu.before_insn(nc)         # as one_cycle (T5 contention)
                info = nc.step_cycle()
                ncpu.raise_held()
                if info['index'] == 0:
                    partial.clear()
                partial.append(info)
                if info['last']:
                    nc.check_halt()
                    if not nc.halted:
                        ncpu.catch_up()

        for pos, kind, data in self.journal:
            if pos > target:
                break
            if pos != self._pos(nc):
                yield from advance(pos)
            if kind == 'gpio':
                new.cpu.gpio.set_external(data[0], None if data[1] is None else bool(data[1]))
            elif kind == 'reg':
                n, v, core = data
                new.cpu.cores[core].set_reg(n, v)
            elif kind == 'flag':
                name, v, core = data
                setattr(new.cpu.cores[core], name, v)
            elif kind == 'mem':
                for i, b in enumerate(data[1]):
                    nc.set_mem_byte(data[0] + i, b)
        if self._pos(nc) != target:
            yield from advance(target)
        # partway through an instruction: its cycles so far, as Step cycle
        # recorded them (the Cycle by cycle panel and the CPU diagram show them)
        new.replay_history = list(partial) if nc.in_insn else []
        return new, ''.join(out), used

    def _replayed_pipe(self, new):
        """The 2-stage pipeline for the replayed machine `new` (review A5):
        on the pipeline, it carries on the old one's cycle numbering and is
        laid out up to where the machine now is, with the cursor where Step
        instruction would have left it (the first cycle in which the last
        instruction run is in Execute), so Step back leaves the pipeline as
        stepping forward to here would have.  Back before where the pipeline
        started, or on the multi-cycle machine, it starts empty here."""
        nc = new.cpu._core
        old = self.pipe
        done = nc.steps - (1 if nc.in_insn else 0)
        if self.machine != 'm0plus' or old is None or done < old.seq0:
            return Pipeline(nc, new.asm_map)
        pipe = Pipeline(nc, new.asm_map, origin=old.origin())
        if pipe.seq > pipe.seq0:
            pipe.t = next((r['start'] for r in reversed(pipe.rows)
                           if r['seq'] == done and not r['flushed']), pipe.t)
        return pipe

    def cmd_step_back(self, msg):
        """Undo one instruction (or one clock cycle, partway through one)."""
        c = self.core
        if c is None or self.mode != 'sim' or self._blocked('step back through'):
            return
        self.running = False
        self.stop_at = None
        target = self._back_target(bool(msg.get('whole')))
        if target is None:
            return self.error("Already at the start of the program: there is nothing to step back to.")
        before = self._pos()
        for _ in range(8):
            done = self._jump(target, 'back')
            if done is not True or self._pos() < before or target[0] == 0:
                break
            # two cores: core 0 ran this instruction inside one of core 1's
            # LDM/STM/PUSH/POP (E4), so the replay reached the same point:
            # one more instruction back
            target = (target[0] - 1, 0)
        if done:
            self.send_state()

    def _jump(self, target, kind, then=None):
        """Put the machine at `target` (instructions done, cycles into the
        next) by replaying a fresh copy, backwards or forwards: Step back,
        and the walkthrough panel's Go here.  True when it is there, False if
        it could not, None when a long replay goes on in slices (poll_jump
        finishes it, calls `then` and sends the state)."""
        c = self.core
        keys = list(self.keys_used) + list(self.inp)      # forwards, queued keys are typed in order
        job = {'target': target, 'kind': kind, 'keys': keys, 'then': then,
               'prog': self.prog, 'rev': self.rev, 'machine': self.machine, 'mode': self.mode,
               'before': (list(c.regs), {f: getattr(c, f) for f in 'NZCV'}, c.get_memory()),
               'gen': self._replay_gen(target, keys)}
        if target[0] <= JUMP_SYNC_STEPS:
            try:
                result = self._replay_to_end(job['gen'])
            except (RuntimeError, SimulatorError) as e:
                self.error(f"{'step back' if kind == 'back' else 'going there'} failed: {e}")
                return False
            self._jump_finish(job, result)
            return True
        # a long replay: in slices (poll_jump), so the GUI stays responsive
        self.jump_job = job
        what = 'Stepping back' if kind == 'back' else 'Going there'
        self.console(f"[{what}: replaying {target[0]:,} instructions from the start, which takes a "
                     f"moment. Press Pause to stop; the program stays where it is.]\n", 'system')
        return None

    @staticmethod
    def _replay_to_end(gen):
        while True:
            try:
                next(gen)
            except StopIteration as done:
                return done.value

    def poll_jump(self, budget):
        """Carry on a long Step back / Go here for up to `budget` seconds."""
        job = self.jump_job
        if job is None:
            return
        if (job['prog'] is not self.prog or job['rev'] != self.rev or job['machine'] != self.machine
                or job['mode'] != self.mode):
            self.jump_job = None             # the program, machine or mode changed underneath it
            return
        end = time.monotonic() + budget
        try:
            while time.monotonic() < end:
                next(job['gen'])
        except StopIteration as done:
            self.jump_job = None
            self._jump_finish(job, done.value)
            if job['then']:
                job['then']()
            self.send_state()
        except Exception as e:              # never leave a broken job behind
            self.jump_job = None
            self.error(f"{'step back' if job['kind'] == 'back' else 'going there'} failed: {e}")
            self.send_state()

    def _cancel_jump(self, quiet=False):
        job, self.jump_job = self.jump_job, None
        if job is not None and not quiet:
            what = 'going back' if job['kind'] == 'back' else 'going there'
            self.console(f"[stopped {what}: the program is where it was]\n", 'system')

    def _jump_finish(self, job, result):
        """The machine replayed to job['target'] becomes the one shown."""
        target, kind, keys = job['target'], job['kind'], job['keys']
        before_regs, before_flags, before_mem = job['before']
        new, printed, used = result
        self._begin_action('back', kind=kind)
        self.inp = deque(keys[len(used):])                 # keys not read yet come again
        self.keys_used = used
        self.journal = [e for e in self.journal if e[0] <= target]
        self.out_text = printed
        # words the replay put back are checked against their value before a
        # note is shown, so notes from the undone step simply stop showing
        new.path = self.prog.path
        nc_cycles = new.cpu._core.cycles
        self.heat_overview.snaps = [x for x in self.heat_overview.snaps if x[0] <= nc_cycles]
        self.prog = new
        self._wire_svc()
        self._wire_uart(new)
        self.fault = None
        self.exit_code = None
        self.waiting_input = False
        self.history = list(getattr(new, 'replay_history', []))
        self._push_k = sum(1 for i in self.history for ch in i['changes']
                           if ch['kind'] == 'mem' and ch['width'] == 4)
        self.pipe = self._replayed_pipe(new)
        nc = self.core
        self.changed = {REG_NAMES[i] for i in range(16) if nc.regs[i] != before_regs[i]}
        self.changed |= {f for f in 'NZCV' if getattr(nc, f) != before_flags[f]}
        after = nc.get_memory()             # SRAM: what a program can change
        self.mem_changed = changed_bytes(before_mem, after, SRAM_BASE)
        self._console_out, self._console_n = [], 0         # replaced by the reset below
        shown = printed if len(printed) <= CONSOLE_RESEND else \
            f"[… {len(printed) - CONSOLE_RESEND:,} earlier characters not shown …]\n" + printed[-CONSOLE_RESEND:]
        self.send({'type': 'console_reset',
                   'note': f"[loaded {os.path.basename(self.path)}]\n", 'text': shown})
        return True

    def cmd_goto(self, msg):
        """The walkthrough panel's Go here: put the machine just before
        instruction `step` (0 = the first one after reset, in the order the
        program runs), then run `cycle` of its clock cycles, recorded as Step
        cycle would, so the CPU diagram shows the last one.  The student
        carries on stepping from there."""
        c = self.core
        if c is None or self.mode != 'sim' or self._blocked('go to'):
            return
        self._settle()
        self.running = False
        self.stop_at = None
        first = self.boot_steps if self.skip_boot else 0
        n = max(first, int(msg.get('step', 0)))
        # Go here only goes to a step the walkthrough lists, or back: never
        # far past where the program has been (an endless program never gets there)
        furthest = max(c.steps, first) + GOTO_AHEAD
        if n > furthest:
            self.error(f"Go here: step {n:,} is past where the program has run "
                       f"(it is at step {c.steps:,}); use Run to go further.")
            return self.send_state()
        k = 0 if self.machine == 'm0plus' else max(0, min(64, int(msg.get('cycle', 0))))

        def cycles():
            if self._pos() == (n, 0) and k == 0 and self.step_kind != 'goto':
                self._begin_action('back', kind='goto')
            for _ in range(k):
                if not self.one_cycle() or not self.core.in_insn:
                    break

        if self._pos() != (n, 0):
            done = self._jump((n, 0), 'goto', then=cycles)
            if done is None:
                return                       # replaying in slices: poll_jump finishes it
            if not done:
                return self.send_state()
        cycles()
        self.send_state()

    # ── step over, and hiding the OS at level 1 ─────────────────────────────

    def cmd_set_options(self, msg):
        """skip_boot: start programs at main.  step_over_os: Step instruction
        runs a call into the built-in OS (bl putchar) as one step.  The GUI
        turns both on at level 1.  A program that has not run past its
        start-up yet is loaded again so the change shows at once."""
        skip = bool(msg.get('skip_boot', self.skip_boot))
        self.step_over_os = bool(msg.get('step_over_os', self.step_over_os))
        c = self.core
        fresh = c is not None and c.steps <= 3 and not c.in_insn and not self.running
        if skip != self.skip_boot:
            self.skip_boot = skip
            if fresh and self.path:
                self.cmd_load({'path': self.path, 'quiet': True})
                return
        self.send_state()

    def at_boot(self):
        """The program has not reached main yet: only the built-in OS's
        start-up has run."""
        c = self.core
        main = self.prog.main_addr if self.prog else None
        return bool(c and main and not c.halted and c.steps < BOOT_MAX
                    and (c.in_insn or c.pc != main) and in_os(c.insn_addr if c.in_insn else c.pc))

    def cmd_run_to_main(self, msg):
        """Run the OS's start-up to the first instruction of main, for real
        (so the step and cycle counts stay honest)."""
        self._settle()
        c = self.core
        if not self.at_boot() or self._blocked():
            return self.send_state()
        self.running = False
        self._begin_action(kind='run')
        main = self.prog.main_addr
        for _ in range(BOOT_MAX):
            if c.halted or self.fault or (not c.in_insn and c.pc == main):
                break
            if self.machine == 'm0plus':
                self.pipe_step_insn()
            elif not self.one_insn(record=True):
                break
        self.send_state()

    def call_at_pc(self):
        """(return address, call target) if the next instruction is BL or
        BLX Rm, else None."""
        c = self.core
        if c is None or c.in_insn or c.halted:
            return None
        pc = c.pc
        hw = c.read16(pc)
        if (hw & 0xF800) == 0xF000:
            hw2 = c.read16(pc + 2)
            if (hw2 & 0xD000) == 0xD000:          # BL
                s = (hw >> 10) & 1
                j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
                i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
                off = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                if s:
                    off -= 1 << 25
                return pc + 4, (pc + 4 + off) & 0xFFFFFFFF
        if (hw & 0xFF87) == 0x4780:               # BLX Rm
            return pc + 2, c.get_reg((hw >> 3) & 0xF) & ~1
        return None

    def _returned(self):
        """A Step over has come back from its call (the SP check keeps a
        recursive call from stopping too early)."""
        if self.stop_at is None:
            return False
        c = self.core
        return not c.in_insn and c.pc == self.stop_at[0] and c.sp >= self.stop_at[1]

    def cmd_step_over(self, msg):
        """Run a whole call (BL / BLX) and stop at the instruction after it;
        any other instruction is just stepped.  Breakpoints inside the call,
        a getchar waiting for a key and faults all stop it as Run does."""
        self._settle()
        c = self.core
        if not c or c.halted or self._blocked('step'):
            return self.send_state()
        call = self.call_at_pc()
        if call is None:
            return self.cmd_step_insn({}) if not self.step_over_os else self._plain_step()
        self._begin_action('call')
        self.stop_at = (call[0], c.sp)
        self.running = True
        self.last_tick = time.monotonic()
        self.one_insn(record=True)        # the call itself, so its cycles show
        if self.machine == 'm0plus':
            self.pipe.follow()
        if self._returned() or c.halted:
            self.running = False
            self.stop_at = None
        self.send_state()

    def _plain_step(self):
        self.running = False
        self._begin_action(kind='insn')
        if self.machine == 'm0plus':
            self.pipe_step_insn()
        else:
            self.one_insn(record=True)
            self._finish_in_os()
        self.send_state()

    def cmd_set_machine(self, msg):
        """Choose what Step Cycle / Step Insn / Run step: the multi-cycle
        datapath's clock cycles or the RP2040's 2-stage pipeline cycles.

        The pipeline starts between instructions.  Partway through one on
        the multi-cycle machine, the switch waits: nothing runs, and the
        GUI is told why (it switches when the instruction has finished).
        With `finish`, the student chose to finish it now: its last cycles
        run, and the console says so.  Either way the pipeline's cycle
        count starts at 0 where the switch happens."""
        m = msg.get('machine', 'multicycle')
        if m not in MACHINES:
            return self.error(f"bad machine {m}")
        if m != self.machine:
            c = self.core
            if c and m == 'm0plus' and c.in_insn:
                if not msg.get('finish'):
                    text = self.prog.asm_map.get(c.insn_addr, '???')
                    self.send({'type': 'machine_wait', 'machine': m, 'insn': ' '.join(text.split()),
                               'done': c.cycle_index, 'total': c.insn_total})
                    return self.send_state()
                self.running = False
                left = c.insn_total - c.cycle_index
                text = ' '.join(self.prog.asm_map.get(c.insn_addr, '???').split())
                self._begin_action()
                self.one_insn(record=True)    # the pipeline starts between instructions
                self.console(f"[finished {text} first ({left} more clock cycle{'s' if left != 1 else ''}): "
                             "the 2-stage pipeline starts between instructions]\n", 'system')
            self.running = False
            if c and m == 'multicycle' and self.pipe is not None:
                self._note_pipe_cycles_dropped()
            self.machine = m
            if self.pipe:
                self.pipe.reset()
            if c and m == 'm0plus' and c.steps > (self.boot_steps if self.skip_boot else 0):
                self.console(f"[2-stage pipeline from instruction {c.steps + 1}: its cycle count starts at 0 here; "
                             f"the multi-cycle count was {c.cycles}]\n", 'system')
        self.send_state()

    def _note_pipe_cycles_dropped(self):
        """Leaving the pipeline partway through an instruction's Execute
        cycles (review B9): the core has already run that instruction, so
        the multi-cycle datapath starts at the next one and the pipeline
        cycles not shown yet are skipped.  Say so on the console."""
        p = self.pipe
        p.sync()
        left = p.total - 1 - p.t
        if left <= 0 or p.t < 0:
            return
        row = next((r for r in p.rows if not r['flushed'] and r['seq'] is not None
                    and r['start'] <= p.t < r['start'] + r['cycles']), None)
        text = ' '.join(row['text'].split()) if row else 'the instruction in Execute'
        s = 's' if left != 1 else ''
        self.console(f"[{text} has already finished: the pipeline showed it partway through, and its last "
                     f"{left} pipeline cycle{s} are skipped. The multi-cycle datapath starts at the next "
                     "instruction]\n", 'system')

    def cmd_set_speed(self, msg):
        self.cps = max(0, min(MAX_CPS, int(msg.get('cps', 0))))
        self.send_state()

    def cmd_pause(self, msg):
        self.running = False
        self.stop_at = None
        self.send_state()

    def cmd_set_bp(self, msg):
        self.breakpoints.add(int(msg['addr']))
        self.send_state()

    def cmd_clear_bp(self, msg):
        self.breakpoints.discard(int(msg['addr']))
        self.send_state()

    def cmd_toggle_bp(self, msg):
        a = int(msg['addr'])
        self.breakpoints ^= {a}
        self.send_state()

    def cmd_set_reg(self, msg):
        n = int(msg['reg'])
        if not 0 <= n <= 15:
            return self.error(f"set_reg: there is no register {n} (0-15: R0-R12, SP, LR, PC)")
        v = int(msg['value']) & 0xFFFFFFFF
        self.core.set_reg(n, v)
        self.journal.append((self._pos(), 'reg', (n, v, self.cmd_core)))
        self._begin_action('edit')
        if self.cmd_core == 0:                 # the highlights are core 0's
            self.changed.add(REG_NAMES[n & 15])
        self.send_state()

    def cmd_set_flag(self, msg):
        name = msg['flag']
        if name not in 'NZCV' or len(name) != 1:
            return self.error(f"bad flag {name}")
        setattr(self.core, name, 1 if msg['value'] else 0)
        self.journal.append((self._pos(), 'flag', (name, 1 if msg['value'] else 0, self.cmd_core)))
        self._begin_action('edit')
        if self.cmd_core == 0:                 # the highlights are core 0's
            self.changed.add(name)
        self.send_state()

    def cmd_write_mem(self, msg):
        addr = int(msg['addr'])
        data = bytes.fromhex(msg['data'])
        if not data or memmap.span(addr, len(data)) is None:
            return self.error(f"write_mem: {memmap.fmt(addr)} is not in ROM, flash or SRAM")
        refused = self._write_refused(addr, len(data))
        if refused:
            return self.error(refused)
        for i, b in enumerate(data):
            self.core.set_mem_byte(addr + i, b)
        self.journal.append((self._pos(), 'mem', (addr, data)))
        self._begin_action('edit')
        self.mem_changed = set(range(addr, addr + len(data)))
        self.send_state()

    @staticmethod
    def _write_refused(addr, n):
        """Why the Memory tab may not change [addr, addr + n), or None.  Only
        SRAM can be changed while a program runs (review A3): flash holds
        the program's code, and the Disassembly and Explain show the code
        as it was assembled, so an edit there would leave them showing the
        old instruction.  On a Pico a store to flash or ROM does not change
        it either."""
        k = memmap.kind(addr)
        if k == 'flash':
            return (f"{memmap.fmt(addr)} is in flash. Flash can't be changed while the program runs: "
                    "on a Pico, a store to flash doesn't change it either. To change the code or "
                    "a constant, edit the .s file and save it; picosim loads it again.")
        if k == 'rom':
            return (f"{memmap.fmt(addr)} is in the boot ROM. ROM is read-only memory: it can't be "
                    "changed, on a Pico too. Only SRAM (0x20000000 and up) can be changed here.")
        return None

    def cmd_inside(self, msg):
        """The Inside view of a datapath block for the cycle on the diagram
        (picosim/inside.py): {block, bit?, cycle?}."""
        from . import inside
        block = msg.get('block')
        if block not in inside.BLOCKS:
            return self.send({'type': 'inside', 'block': block, 'ok': False,
                              'why': 'There is no Inside view for this block yet.'})
        if self.cmd_core == 1:
            # core 1 moves by whole instructions: there are no cycles to replay
            return self.send({'type': 'inside', 'block': block, 'ok': False,
                              'why': 'Core 1 has no cycle-by-cycle view: it runs whole '
                                     'instructions. The Core 0 tab shows each cycle.'})
        c = self.core
        probes = []
        if c is not None and self.history and self.insn_snap is not None:
            rd = {1: c.read8, 2: c.read16, 4: c.read32}
            probes, model = inside.replay(self.insn_snap, self.history, lambda a, n: rd[n](a))
            # the replay must end where the machine is, or it shows nothing
            dp = c.datapath
            if (model.rf.r[:15] != list(c.regs)[:15] or
                    any(getattr(model, k).value != dp[n] for k, n in
                        (('mar', 'MAR'), ('mdr', 'MDR'), ('ir', 'IR'), ('alu_a', 'ALU_A'),
                         ('alu_b', 'ALU_B')))):
                probes = []
        v = inside.view(block, probes, self.history, msg.get('cycle'), msg.get('bit'),
                        msg.get('what_if'))
        if not probes and c is not None and self.history:
            v['why'] = 'Step a cycle (F11) or an instruction to look inside this block.'
        self.send({'type': 'inside', **v})

    def cmd_explain_cycle(self, msg):
        """G1-a: Explain's words for an earlier cycle of the instruction on
        hand ({index}, as the cycle inspector numbers them, from 0)."""
        e = explain.past_cycle(self, int(msg.get('index', -1)))
        self.send({'type': 'explain_cycle', 'index': msg.get('index'), 'explain': e})

    def cmd_view_mem(self, msg):
        n = int(msg.get('len', HEX_DEFAULT[1]))
        self.hexview = (int(msg['addr']) & 0xFFFFFFFF, max(0, min(n, HEX_MAX)))
        self.send_state()

    def cmd_gpio_set(self, msg):
        """Drive an input pin from outside: value 0, 1 or null (floating)."""
        pin = int(msg['pin'])
        v = msg.get('value')
        self._begin_action('edit')
        try:
            self.prog.cpu.gpio.set_external(pin, None if v is None else bool(v))
        except ValueError as e:
            return self.error(str(e))
        # the pin's level may change only some cycles later (its synchroniser,
        # or a pull taking over), so Explain needs to be told which pin it was
        self.pin_edit = (pin, None if v is None else int(bool(v)))
        self.journal.append((self._pos(), 'gpio', (pin, v)))
        self.send_state()

    def cmd_console_input(self, msg):
        text = msg.get('text', '')
        if self.mode == 'pico':
            if self.serial:
                self.serial.write(text.encode('latin-1', 'replace'))
            return
        self.inp.extend(ord(ch) & 0xFF for ch in text)
        if self.prog is not None:
            self.prog.cpu.outside_change()      # UART RX: its interrupt can wake the core
        if self.waiting_input:
            self.waiting_input = False
            self.last_tick = time.monotonic()
        self.send_state()

    def cmd_state(self, msg):
        if 'core' in msg:                  # one core's registers, now
            if self.prog is None:
                return self.error("state: no program is loaded")
            return self.send(self.core_state(msg['core']))
        self.send_state()

    def cmd_perf(self, msg):
        """Performance report for the run so far (see picosim/timing.py).

        msg: mul ('fast' | 'iterative'), wait (0-3, multi-cycle memory wait
        states), machine ('m0plus' | 'pipe3') and n (instructions in the
        pipeline chart)."""
        from . import timing
        c = self.core
        if c is None:
            return self.send({'type': 'perf', 'loaded': False})
        mul = 32 if msg.get('mul') == 'iterative' else 1
        wait = max(0, min(3, int(msg.get('wait', 0))))
        machine = msg.get('machine', 'm0plus')
        if machine not in timing.DEPTH:
            machine = 'm0plus'
        n = max(1, min(timing_recent_max(), int(msg.get('n', 40))))
        asm = self.prog.asm_map
        prof = c.profile()
        stock = timing.summarize(prof, 1, 0, asm)
        custom = stock if (mul, wait) == (1, 0) else timing.summarize(prof, mul, wait, asm)
        nxt = None if c.halted else (c.insn_addr if c.in_insn else c.pc)
        sched = timing.schedule(machine, c.recent(n), mul, asm, nxt)
        for row in sched['rows']:
            row['stages'] = sorted([k, v] for k, v in row['stages'].items())
        self.send({'type': 'perf', 'loaded': True, 'stock': stock, 'custom': custom,
                   'schedule': sched, 'names': timing.MACHINE_NAMES,
                   'clock_mhz': timing.PICO_CLOCK_MHZ, 'in_insn': c.in_insn,
                   'cycles_in_progress': c.cycle_index if c.in_insn else 0,
                   # beyond the instructions: exceptions (entry 12, return 13 instead of
                   # BX's 2, tail-chain 11; measured) and time asleep in WFI
                   'live': {'m0_cycles': c.m0_cycles, 'exceptions': c.exc_entries,
                            'sleep_cycles': c.sleep_cycles}})

    # ── heat map (picosim/heat.py) ──────────────────────────────────────────

    def _baseline_path(self):
        return (self.prog.path or 'program') + '.heat-baseline.json'

    def _load_baseline(self):
        try:
            with open(self._baseline_path(), encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _heat_report(self, msg):
        """The heat map's data for a request (see heat.report); the 'compare'
        view compares the run with the saved baseline."""
        c = self.core
        if msg.get('view') == 'compare':
            base = self._load_baseline()
            model = 'm0plus' if msg.get('model') == 'm0plus' else 'multicycle'
            rep = {'view': 'compare', 'model': model, 'estimate': model == 'm0plus',
                   'baseline': base is not None}
            if base:
                now = heat.baseline_data(c, self.prog.source, self.prog.path)
                per = int(msg.get('per') or 0) or None
                rep.update(heat.compare(now, base, model, bool(msg.get('code_only')), per))
                rep.update(per=per, saved=base.get('saved'), code_only=bool(msg.get('code_only')))
            return rep
        layer = msg.get('layer', 'core0')
        if layer in ('core1', 'both') and msg.get('view') != 'timeline' and len(self.prog.cpu.cores) > 1:
            c = heat.CoreLayer(self.prog.cpu.cores, layer)   # Stage 5 T6: a layer per core
        rep = heat.report(c, self.prog.source, msg, self.heat_overview)
        rep['layer'] = layer if isinstance(c, heat.CoreLayer) else 'core0'
        rep['baseline'] = os.path.exists(self._baseline_path())
        return rep

    def _heat_meta(self, rep):
        return {'program': self.prog.path, 'model': heat_model_name(rep.get('model')),
                'values': 'estimates (2-stage pipeline model)' if rep.get('estimate') else 'exact (multi-cycle FSM signals)',
                'view': rep.get('view'), 'cycles': rep.get('cycles', rep.get('after_cycles')),
                'instructions': rep.get('insns', ''),
                'your_code_only': bool(rep.get('code_only')),
                'exported': time.strftime('%Y-%m-%d %H:%M:%S')}

    def cmd_heat(self, msg):
        """Component and register usage for the heat map: see heat.report."""
        if self.core is None:
            return self.send({'type': 'heat', 'loaded': False})
        rep = self._heat_report(msg)
        rep.update(type='heat', loaded=True, req=msg.get('req', 0))
        self.send(rep)

    def cmd_heat_baseline(self, msg):
        """action 'save': keep this run's usage as the baseline (a JSON file
        next to the program) for the heat map's Compare view; 'clear' removes it."""
        if self.core is None:
            return
        path = self._baseline_path()
        try:
            if msg.get('action') == 'clear':
                if os.path.exists(path):
                    os.remove(path)
                note = "[heat map: baseline cleared]\n"
            else:
                data = heat.baseline_data(self.core, self.prog.source, self.prog.path)
                data['saved'] = time.strftime('%Y-%m-%d %H:%M:%S')
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=1)
                note = f"[heat map: baseline saved ({self.core.cycles} cycles) to {os.path.basename(path)}]\n"
        except OSError as e:
            return self.error(f"could not {msg.get('action', 'save')} the baseline: {e}")
        self.console(note, 'system')
        self.send({'type': 'heat_baseline', 'exists': os.path.exists(path)})

    def cmd_heat_export(self, msg):
        """Write the heat map's current view to `path` as CSV or JSON."""
        if self.core is None:
            return
        path = os.path.abspath(os.path.expanduser(msg['path']))
        fmt = 'json' if path.lower().endswith('.json') or msg.get('format') == 'json' else 'csv'
        try:
            rep = self._heat_report(msg)
            heat.write_export(path, fmt, rep, self._heat_meta(rep))
        except OSError as e:
            return self.send({'type': 'heat_exported', 'ok': False, 'path': path, 'error': str(e)})
        self.console(f"[heat map: saved {os.path.basename(path)}]\n", 'system')
        self.send({'type': 'heat_exported', 'ok': True, 'path': path})

    def _walk_msg(self, msg, pipe):
        """The walkthrough of the loaded program (picosim/walkthrough.py), for
        the walkthrough panel beside the CPU diagram.  It runs a copy of the
        build that is loaded (no assembling, so it always matches it, even
        after a save that does not build) with the keys the student has typed
        so far, so it follows the same run; the machine the GUI shows is not
        changed.  `compact` leaves out the machine snapshots the panel does
        not need; with `stream` as well, the rows come a page at a time
        (poll_walk), the first at once, and `req` is echoed so the GUI can
        drop pages of a walkthrough it no longer wants."""
        kind = 'pipe_walkthrough' if pipe else 'walkthrough'
        if not self.prog:
            return self.send({'type': kind, 'path': self.path or '', 'steps': [], 'stopped': 'No program is loaded.',
                              'output': '', 'limit': 0, 'req': msg.get('req'), 'start': 0, 'done': True})
        from . import walkthrough
        limit = max(1, min(WALK_LIMIT_MAX, int(msg.get('limit', walkthrough.DEFAULT_LIMIT))))
        keys = list(self.keys_used) + list(self.inp)
        head = {'type': kind, 'path': self.prog.path, 'limit': limit, 'keys': len(keys),
                'edited': bool(self.journal),        # values changed by hand: the live run may differ
                'rev': self.rev, 'saved': self.saved, 'stale': self._stale_msg(), 'req': msg.get('req')}
        if msg.get('compact'):
            w, gen = walkthrough.compact_steps(self.prog, pipe, limit, keys)
            job = {'w': w, 'gen': gen, 'head': head, 'steps': [], 'sent': 0,
                   'machine': self.machine, 'rev': self.rev}
            if msg.get('stream'):
                self.walk_job = job
                return self.poll_walk(WALK_SLICE)
            for st in gen:
                job['steps'].append(self._shown(st))
            return self.send(dict(head, steps=job['steps'], stopped=w.stopped, output=w.output,
                                  compact=True, start=0, done=True))
        wt = (walkthrough.build_pipeline if pipe else walkthrough.build)(self.prog.path, limit, keys, self.prog)
        for st in wt.get('steps', []):
            self._shown(st)
        self.send(dict(wt, **head))

    def _shown(self, step):
        """bl #0x10000120 → bl twice, as the Disassembly shows it."""
        if 'text' in step:
            step['shown'] = symbolic(step['text'], self.prog.sym_map)
        return step

    def poll_walk(self, budget):
        """Build more of the walkthrough being streamed, for up to `budget`
        seconds, and send what is ready: the first WALK_FIRST rows as soon as
        they exist, then WALK_PAGE at a time, and the rest when it ends.  A
        walkthrough of a build or machine no longer shown is dropped."""
        job = self.walk_job
        if job is None:
            return
        if job['rev'] != self.rev or job['machine'] != self.machine or not self.prog:
            self.walk_job = None
            return
        end = time.monotonic() + budget
        steps = job['steps']
        done = False
        while True:
            try:
                steps.append(self._shown(next(job['gen'])))
            except StopIteration:
                done = True
                break
            ready = len(steps) - job['sent']
            if (job['sent'] == 0 and ready >= WALK_FIRST) or ready >= WALK_PAGE:
                break
            if time.monotonic() > end:
                break
        ready = len(steps) - job['sent']
        if done or (job['sent'] == 0 and ready >= WALK_FIRST) or ready >= WALK_PAGE:
            w = job['w']
            page, encs = self._enc_table(steps[job['sent']:], job.setdefault('encs', {}))
            self.send(dict(job['head'], steps=page, encodings=encs, start=job['sent'], done=done, compact=True,
                           stopped=w.stopped if done else '', output=w.output if done else ''))
            job['sent'] = len(steps)
        if done:
            self.walk_job = None

    @staticmethod
    def _enc_table(steps, seen):
        """A streamed page with each step's encoding sent once (review panel
        E7: a loop's rows repeat the same few, and they were a third of the
        bytes).  Each step gets 'enc', an id, in place of 'encoding'; the
        returned {id: encoding} holds the ones no earlier page of this
        walkthrough sent (`seen`: canonical JSON → id, kept across pages).
        Ids are by value, not address, so code that changes still shows
        what ran.  walk_panel.gd puts 'encoding' back as each page arrives."""
        page, new = [], {}
        for st in steps:
            st = dict(st)
            enc = st.pop('encoding', None)
            if enc is not None:
                k = json.dumps(enc, sort_keys=True)
                if k not in seen:
                    seen[k] = str(len(seen))
                    new[seen[k]] = enc
                st['enc'] = seen[k]
            page.append(st)
        return page, new

    # ── the C view: a .c program's C next to the compiler's instructions ─────

    def _cmap(self):
        """The loaded C program's cview.CMap (built once per build), or None
        for an assembly program."""
        from . import cview
        p = self.prog
        if p is None or not getattr(p, 'compiler', None):
            return None
        cached = getattr(self, '_c_map', None)
        if cached is None or cached[0] != self.rev or cached[1] != p.elf:
            self._c_map = (self.rev, p.elf, cview.CMap.build(p))
        return self._c_map[2]

    def cmd_c_view(self, msg):
        """Everything the C view shows for the loaded program (cview.CMap.to_json):
        {type: 'c_view', c: true, path, source: [C lines], groups: [{line, addrs,
        runs: [[first, last]], insns}], addr_line: {addr: line}, notes: [{kind
        'split' | 'merged', line, text}], fuzzy, opt, opts: [{level, flag,
        about}], compiler: {version, flags, opt, command}, variables: [...],
        line: the C line of core 0's next instruction (None in the OS), rev}.
        For an assembly program: {type: 'c_view', c: false}."""
        cm = self._cmap()
        if cm is None:
            return self.send({'type': 'c_view', 'c': False, 'path': self.path, 'rev': self.rev})
        c = self.prog.cpu.cores[0]
        at = c.insn_addr if c.in_insn else c.pc
        self.send({'type': 'c_view', 'c': True, **cm.to_json(self.prog.asm_map),
                   'line': cm.line_at(at), 'rev': self.rev})

    def cmd_set_c_opt(self, msg):
        """Build the loaded .c file again at another -O level ('O0', 'Og'
        or 'O2'), then load it as Reload does; the C view follows."""
        from . import cview
        if not self.path or not cview.is_c(self.path):
            return self.error("set_c_opt: the loaded program is not a C file")
        old_level, old_prog = cview.opt_level(self.path), self.prog
        try:
            level = cview.set_opt_level(self.path, msg.get('level'))
        except ValueError as e:
            return self.error(f"set_c_opt: {e}")
        self.cmd_load({'path': self.path, 'quiet': True})
        if self.prog is old_prog:      # the build failed: the old program (and its level) stays
            cview.set_opt_level(self.path, old_level)
        elif self.prog is not None and getattr(self.prog, 'compiler', None):
            self.console(f"[built again at -{level}: {self.prog.compiler.get('command', '')}]\n",
                         'system')
        self.cmd_c_view({})

    def cmd_step_c_line(self, msg):
        """Step C line: run core 0's instructions one at a time, through the
        same path as Step instruction (both cores on the shared clock, so
        Step back undoes them one instruction at a time), until it reaches
        another C line, or comes back to the instruction it started at (one
        round of a loop on one line).  OS calls (putchar, getchar) run inside
        the line.  Stops early at a breakpoint, a getchar waiting for a key,
        a fault, the end of the program, or after `limit` instructions.
        Sends {type: 'c_step', line_from, line_to, insns (core 0's, OS ones
        included), own_insns, addrs (the program's own, in order run),
        cycles (datapath), m0_cycles (RP2040), steps_before (for a Go here back
        to the line's start), stopped: 'line' | 'loop' | 'breakpoint' |
        'input' | 'halted' | 'fault' | 'limit'}, then the state."""
        cm = self._cmap()
        if cm is None:
            return self.error("step_c_line: the loaded program is not a C file")
        c = self.core
        if not c or self._blocked('step'):
            return
        self._settle()
        self.running = False
        self.stop_at = None
        limit = max(1, min(C_LINE_LIMIT, int(msg.get('limit', C_LINE_LIMIT))))
        start_pc = c.insn_addr if c.in_insn else c.pc
        start_line = cm.line_at(start_pc)
        steps0, cycles0, m00 = c.steps, c.cycles, c.m0_cycles
        steps_before = c.steps - (1 if c.in_insn else 0)
        self._begin_action(kind='c_line')
        addrs, why = [], 'line'
        while True:
            if len(addrs) >= limit or c.steps - steps0 >= 4 * limit:
                why = 'limit'
                break
            at = c.insn_addr if c.in_insn else c.pc
            if not in_os(at):
                addrs.append(at)
            if not self.one_insn(record=True):
                why = 'fault' if self.fault else 'input' if self.waiting_input else \
                      'halted' if c.halted else 'stopped'
                break
            if c.halted:
                why = 'halted'
                break
            pc = c.pc
            if in_os(pc):
                continue                  # inside putchar / getchar: part of this line
            if pc in self.breakpoints:
                why = 'breakpoint'
                break
            ln = cm.line_at(pc)
            if start_line is None:        # started outside the C (the OS's start-up): one instruction
                break
            if ln is None:
                continue                  # compiled code without a line (a libgcc helper)
            if ln != start_line:
                break
            if pc == start_pc:
                why = 'loop'
                break
        if self.machine == 'm0plus':
            self.pipe.follow()
        self._finish_in_os()
        self.send({'type': 'c_step', 'line_from': start_line,
                   'line_to': cm.line_at(c.insn_addr if c.in_insn else c.pc),
                   'insns': c.steps - steps0, 'own_insns': len(addrs), 'addrs': addrs,
                   'cycles': c.cycles - cycles0, 'm0_cycles': c.m0_cycles - m00,
                   'steps_before': steps_before, 'stopped': why})
        self.send_state()

    def _trace_addrs(self, n):
        """Core 0's first n instruction addresses in the order they ran, from
        its instruction trace (the heat map's), or None if the trace does
        not reach that far.  None in the list: code outside flash."""
        from .memmap import FLASH_BASE
        c = self.core
        if c.itrace_len() < n:
            return None
        return [None if code == 0xFFFF else FLASH_BASE + (code >> 1) * 2 for code in c.itrace(0, n)]

    def cmd_step_back_c_line(self, msg):
        """Step back one C line: undo Step C line.  Goes to just before the
        first instruction of the C line that ran before the current
        position, by the same replay as Go here.  The line is found as Step C
        line finds it, backwards: OS calls and instructions with no C line
        belong to it, and it never holds the same instruction twice (one
        round of a loop on one line).  Sends {type: 'c_back', line_to,
        steps: the step it goes to, insns: how many it undoes} before the
        state; at the start of main it says so instead."""
        cm = self._cmap()
        if cm is None:
            return self.error("step_back_c_line: the loaded program is not a C file")
        c = self.core
        if not c or self.mode != 'sim' or self._blocked('step back through'):
            return
        self._settle()
        n = c.steps - (1 if c.in_insn else 0)
        first = self.boot_steps if self.skip_boot else 0
        addrs = self._trace_addrs(n)
        if addrs is None:
            return self.error("Step back C line: the program has run too long to step back by C lines; "
                              "use Step back or the walkthrough's Go here.")

        def line(i):
            a = addrs[i]
            return None if a is None or in_os(a) else cm.line_at(a)
        j = n - 1
        while j >= first and line(j) is None:        # OS calls at the end belong to the line before
            j -= 1
        if j < first:
            return self.error("Already at the first C line: there is nothing to step back to.")
        want, seen = line(j), {addrs[j]}
        while j - 1 >= first and line(j - 1) in (want, None):
            a = addrs[j - 1]
            own = line(j - 1) == want
            if own and a in seen:
                break                                # one round of a loop on one line
            j -= 1
            if own:
                seen.add(a)
        while j < n - 1 and line(j) is None:         # start at the line's own first instruction
            j += 1
        self.send({'type': 'c_back', 'line_to': want, 'steps': j, 'insns': n - j})
        self.cmd_goto({'step': j})

    def cmd_walkthrough(self, msg):
        """The walkthrough on the multi-cycle datapath (see _walk_msg)."""
        self._walk_msg(msg, False)

    def cmd_pipe_walkthrough(self, msg):
        """The walkthrough on the 2-stage pipeline (see _walk_msg)."""
        self._walk_msg(msg, True)

    # ── real Pico over USB serial ────────────────────────────────────────────

    def cmd_set_mode(self, msg):
        mode = msg.get('mode', 'sim')
        if mode not in ('sim', 'pico'):
            return self.error(f"bad mode {mode}")
        self.mode = mode
        if mode == 'pico':
            self.running = False
        else:
            self.close_serial()
        self.send_state()

    def cmd_serial_list(self, msg):
        try:
            from serial.tools import list_ports
        except ImportError:
            return self.error("pyserial is not installed (pip install pyserial)")
        ports = [{'device': p.device, 'description': p.description or '',
                  'pico': p.vid == PICO_VID}
                 for p in list_ports.comports()]
        ports.sort(key=lambda p: (not p['pico'], p['device']))
        self.send({'type': 'serial_ports', 'ports': ports})

    def cmd_serial_open(self, msg):
        try:
            import serial
        except ImportError:
            return self.error("pyserial is not installed (pip install pyserial)")
        self.close_serial()
        port = msg.get('port')
        if not port:
            port = self._find_pico_port()
            if not port:
                return self.error("no Raspberry Pi Pico serial port found")
        try:
            self.serial = serial.Serial(port, 115200, timeout=0)
        except (OSError, serial.SerialException) as e:
            return self.error(f"could not open {port}: {e}")
        self.console(f"[connected to {port}]\n", 'system')
        self.send_state()

    def cmd_serial_close(self, msg):
        self.close_serial()
        self.send_state()

    def _find_pico_port(self):
        try:
            from serial.tools import list_ports
        except ImportError:
            return None
        for p in list_ports.comports():
            if p.vid == PICO_VID:
                return p.device
        return None

    def close_serial(self):
        if self.serial:
            try:
                self.serial.close()
            except OSError:
                pass
            self.serial = None
            self.serial_buf = ''
            self.board_pins = None
            self.console("[serial disconnected]\n", 'system')
            self.send_state()

    def poll_serial(self):
        if not self.serial:
            return
        try:
            n = self.serial.in_waiting
            if n:
                self.serial_text(self.serial.read(n).decode('latin-1'))
        except OSError as e:
            self.serial = None
            self.serial_buf = ''
            self.board_pins = None
            self.console(f"[serial lost: {e}]\n", 'system')
            self.send_state()

    def serial_text(self, text):
        """Show text from the board, taking out its live-pin frames
        (\\x02P<levels>,<output-enables>\\x03, see wrapper_main.c) and
        updating the board drawing from them."""
        buf = self.serial_buf + text
        shown = []
        while True:
            start = buf.find('\x02')
            if start < 0:
                shown.append(buf)
                buf = ''
                break
            shown.append(buf[:start])
            end = buf.find('\x03', start)
            if end < 0:
                if len(buf) - start > 40:      # not a frame after all: show it
                    shown.append(buf[start:])
                    buf = ''
                else:
                    buf = buf[start:]          # the rest arrives in the next read
                break
            self.board_frame(buf[start + 1:end])
            buf = buf[end + 1:]
        self.serial_buf = buf
        out = ''.join(shown)
        if out:
            self.console(out, 'pico')

    def board_frame(self, body):
        m = re.fullmatch(r'P([0-9a-fA-F]{8}),([0-9a-fA-F]{8})', body)
        if not m:
            return
        new = (int(m.group(1), 16), int(m.group(2), 16))
        old = self.board_pins
        diff = 0 if old is None else (old[0] ^ new[0]) | (old[1] ^ new[1])
        self.board_changed = [i for i in range(30) if diff >> i & 1]
        if new != old:
            self.board_pins = new
            self.send_state()

    def cmd_flash(self, msg):
        from . import cview
        if not self.path or not (self.path.endswith('.s') or cview.is_c(self.path)):
            return self.error("flashing needs a loaded .s or .c file")
        if self.flash_thread and self.flash_thread.is_alive():
            return self.error("flash already in progress")
        missing = _flash_missing()
        if missing:                    # the one-download package ships without the Pico SDK
            self.console(missing + "\n", 'system')
            self.send({'type': 'flash_done', 'ok': False})
            return
        self.close_serial()
        self.console(f"[building and flashing {os.path.basename(self.path)}...]\n", 'system')
        path = prog_settings.effective_source(self.path)   # with the student's settings
        # a C program is built at the -O level chosen in picosim (the C tab)
        opt = cview.opt_level(self.path) if cview.is_c(self.path) else None

        def work():
            from .uf2 import flash_uf2
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    ok = flash_uf2(path, opt)
            except Exception as e:     # report, don't kill the server
                buf.write(f"{e}\n")
                ok = False
            self.flash_result = (ok, buf.getvalue())

        self.flash_thread = threading.Thread(target=work, daemon=True)
        self.flash_thread.start()
        self.send({'type': 'flash_started'})

    def poll_flash(self):
        if self.flash_result is None:
            return
        ok, log = self.flash_result
        self.flash_result = None
        self.console(log, 'system')
        self.send({'type': 'flash_done', 'ok': ok})
        if ok:
            # The Pico re-enumerates after reboot; wait briefly for its port.
            for _ in range(50):
                if self._find_pico_port():
                    break
                time.sleep(0.1)
            self.mode = 'pico'
            self.cmd_serial_open({})

    # ── Testing: picosim vs. a real RP2040 (picosim/hwtest) ─────────────────

    @property
    def hw(self):
        if self._hw is None:
            from .hwtest.session import Session
            self._hw = Session()
        return self._hw

    def poll_hw(self):
        if self._hw:
            for m in self._hw.drain():
                self.send(m)

    def cmd_hw_info(self, msg):
        self.send(self.hw.info())

    def cmd_hw_connect(self, msg):
        err = self.hw.connect(msg.get('kind', 'openocd'), msg.get('host') or '127.0.0.1',
                              msg.get('port') or 3333, msg.get('speed') or 5000, msg.get('openocd'))
        if err:
            self._hw_refused(err)

    def cmd_hw_disconnect(self, msg):
        self.hw.disconnect()

    def cmd_hw_run(self, msg):
        """msg: tests [{path, kind}] (path '' = the loaded program), input,
        max_steps, stop_on_diff."""
        tests = []
        for t in msg.get('tests', []):
            path = t.get('path') or self.path
            if not path or not path.endswith('.s'):
                return self._hw_refused("Testing runs .s programs: load one in the main window first")
            tests.append({'path': path, 'kind': t.get('kind', 'trace'), 'title': t.get('title', ''),
                          **({'input': t['input']} if 'input' in t else {})})
        err = self.hw.run(tests, str(msg.get('input', '')),
                          max(1, min(1_000_000, int(msg.get('max_steps', 20000)))),
                          bool(msg.get('stop_on_diff', False)))
        if err:
            self._hw_refused(err)

    def cmd_hw_stop(self, msg):
        self.hw.stop()

    def _hw_refused(self, why):
        """Say why in the Testing window, with the connection's real status."""
        self.send({'type': 'hw', 'event': 'error', 'message': why})
        self.send({'type': 'hw', 'event': 'status', **self.hw._status()})

    def cmd_hw_export(self, msg):
        try:
            paths = self.hw.export(str(msg.get('path', '')))
        except (OSError, ValueError) as e:
            return self.error(f"could not save the report: {e}")
        self.send({'type': 'hw', 'event': 'exported', 'paths': paths})

    # ── Testing: Level 5 discovery (picosim/discover, plan S18) ──────────────
    # The campaigns' results are read from their files (discover/overview.py);
    # runs go through the command line's own code in the Testing session's
    # worker, so their progress arrives with the other {"type": "hw"} messages.

    def _discover_kind(self, msg):
        """Whose results: the stand-in's or the real chip's.  The connection
        decides when there is one; otherwise the window says."""
        if self._hw and self._hw.target:
            return 'standin' if self._hw.target.kind == 'standin' else 'openocd'
        return 'standin' if msg.get('kind') == 'standin' else 'openocd'

    def cmd_hw_discover_status(self, msg):
        from .discover import overview
        kind = self._discover_kind(msg)
        self.send({'type': 'hw', 'event': 'discover_status', 'kind': kind,
                   'campaigns': overview.campaigns(kind), 'flash': overview.flash_status(),
                   'steps': overview.FLASH_STEPS, 'running': self._hw.discovering if self._hw else ''})

    def cmd_hw_discover_detail(self, msg):
        from .discover import overview
        kind = self._discover_kind(msg)
        name = str(msg.get('campaign', ''))
        self.send({'type': 'hw', 'event': 'discover_detail', 'kind': kind,
                   'detail': overview.detail(name, kind), 'steps': overview.FLASH_STEPS})

    def cmd_hw_discover_run(self, msg):
        """msg: campaign, fresh (start over, like --fresh; otherwise it carries
        on where it stopped), confirmed (campaign F's confirmation), extra
        (more command-line options, e.g. ["--limit", "50"])."""
        err = self.hw.discover_run(str(msg.get('campaign', '')), bool(msg.get('fresh', False)),
                                   [str(x) for x in msg.get('extra', [])], bool(msg.get('confirmed', False)))
        if err:
            self._discover_refused(err, str(msg.get('campaign', '')))

    def cmd_hw_discover_stop(self, msg):
        self.hw.stop()

    def cmd_hw_discover_answer(self, msg):
        self.hw.answer()

    def cmd_hw_discover_flash(self, msg):
        """msg: action 'backup' or 'restore' (campaign F's flash guard)."""
        missing = _flash_missing()
        if missing:                    # the one-download package ships without the Pico SDK
            return self._discover_refused(missing, 'flashed')
        err = self.hw.discover_flash(str(msg.get('action', '')))
        if err:
            self._discover_refused(err, 'flashed')

    def _discover_refused(self, why, campaign):
        from .discover import overview
        restore = False
        try:
            restore = overview.flash_status()['pending_restore']
        except Exception:                 # noqa: BLE001 - only a hint
            pass
        self.send({'type': 'hw', 'event': 'discover_refused', 'campaign': campaign, 'message': why,
                   'restore': restore and ('restor' in why.lower() or campaign == 'flashed')})
        self.send({'type': 'hw', 'event': 'status', **self.hw._status()})

    def cmd_hw_discover_open_case(self, msg):
        """Load one difference's example as a program in the main window.
        msg: campaign, index (the difference's number in its detail)."""
        from .discover import overview
        kind = self._discover_kind(msg)
        name = str(msg.get('campaign', ''))
        try:
            diff = overview.find_difference(name, kind, 'chip1', int(msg.get('index', -1)))
            path = overview.case_program(diff, name)
        except (IndexError, ValueError, OSError) as e:
            return self.send({'type': 'hw', 'event': 'discover_refused', 'campaign': name,
                              'message': f"could not make the example program: {e}", 'restore': False})
        self.send({'type': 'hw', 'event': 'discover_opened', 'campaign': name, 'path': path})
        self.cmd_load({'path': path})


def timing_recent_max():
    return 512   # CPUCore.RECENT


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="picosim GUI backend server")
    ap.add_argument('--port', type=int, default=0)
    ap.add_argument('--port-file', help="write the port listened on here (a GUI that started "
                    "us with --port 0 reads it: no guessed port that may be taken)")
    ap.add_argument('file', nargs='?')
    args = ap.parse_args(argv)
    # The GUI that started us put the secret in the environment; take it out
    # so the programs this server starts (the assembler, OpenOCD) never see it.
    token = os.environ.pop(TOKEN_ENV, None)
    srv = Server(args.port, token)
    srv.path = os.path.abspath(args.file) if args.file else None
    print(f"picosim server listening on 127.0.0.1:{srv.port}", flush=True)
    if args.port_file:            # whole or not at all: the GUI never reads half a number
        tmp = args.port_file + '.tmp'
        with open(tmp, 'w') as f:
            f.write(f"{srv.port}\n")
        os.replace(tmp, args.port_file)
    if not token:                 # started by hand: say the secret to whoever started it
        print(f"connect with the hello: {{\"cmd\": \"hello\", \"token\": \"{srv.token}\"}}",
              flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
