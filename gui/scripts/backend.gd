extends Node
## TCP client for the Python backend (picosim/server.py).
##
## Normally `picosim --gui` starts the server and passes `--port N` after
## Godot's `--` separator.  When the project is run straight from the editor
## there is no port, so we start `python3 -m picosim.server` ourselves.
##
## The connection is private: whoever starts the server makes a secret for
## this run and passes it in the environment variable PICOSIM_TOKEN (not on
## the command line, which other users can read).  The first line we send is
## {"cmd": "hello", "token": …}; the server ignores everything until then
## and closes a connection without it (picosim/server.py).

const AppPaths := preload("res://scripts/app_paths.gd")

signal connected
signal disconnected
## The backend stopped and a new one is being started (restarts left after this one).
signal restarting(left: int)
signal state_changed(state: Dictionary)
signal program_loaded(program: Dictionary)
signal console_output(text: String, source: String)
## Step back: the console's whole transcript up to the new point.
signal console_reset(note: String, text: String)
signal error_received(message: String)
signal load_failed(path: String, message: String, errors: Array)
signal serial_ports_listed(ports: Array)
signal flash_finished(ok: bool)
signal pipe_walkthrough_received(data: Dictionary)
signal walkthrough_received(data: Dictionary)
signal perf_received(data: Dictionary)
signal heat_received(data: Dictionary)          # heat map data (picosim/heat.py)
signal heat_exported(data: Dictionary)
signal heat_baseline_changed(exists: bool)
signal settings_error(message: String)
## Facts the teaching text quotes (picosim/teaching.py), e.g. cycle counts.
signal facts_received
## Testing (picosim vs. a real RP2040): every {"type": "hw"} message.
signal hw_message(msg: Dictionary)
## The 2-stage pipeline was asked for partway through an instruction: it
## starts between instructions, so the machine did not change (picosim/server.py
## cmd_set_machine).  {machine, insn, done, total}
signal machine_waiting(msg: Dictionary)
## Inside a datapath block (picosim/inside.py): gates and truth table for one bit.
signal inside_received(data: Dictionary)
signal explain_cycle_received(data: Dictionary)   # G1-a: an earlier cycle, for Explain
## The C view (c_panel.gd): a c_view message, and what Step C line / ◀ C line did.
signal c_view_received(data: Dictionary)
signal c_step_received(data: Dictionary)
signal c_back_received(data: Dictionary)

var tcp := StreamPeerTCP.new()
var port := 0
var buf := PackedByteArray()
var state: Dictionary = {}
var _last_gpio: Array = []       # the last "gpio" list a state carried
var facts: Dictionary = {}       # from picosim/teaching.py; empty until the server sends them
var program: Dictionary = {}
## Which core printed the console text being emitted (0, 1), or -1 (the
## server did not say: system notes, the Pico, UART).  Stage 5 T6 (E7).
var console_core := -1
var load_error: Dictionary = {}   # the last load_error message, kept while the build is stale
var online := false
var _server_pid := -1
var _retry := 0.0
var _connect_attempts := 0
## A server we start listens on a port the OS picks (--port 0) and writes it
## to this file: a guessed port can be taken (another picosim, another
## program), and then the new server cannot start and we would connect to
## whatever has the port.  "" when the port came from the command line.
var _port_file := ""
var _port_wait := 0.0
const PORT_WAIT := 60.0          # seconds to wait for the file (a slow first import)
var _token := ""                 # this run's secret (PICOSIM_TOKEN)
## A server that stops (a crash in the core, the GUI stalled past the
## server's send timeout) is replaced by a new one, at most this many times
## a session, so one that dies at once cannot restart for ever.
const MAX_RESTARTS := 3
var restarts := 0                # servers started to replace one that stopped
var restarted := false           # the server now connected replaced one (main.gd reloads)
var _quitting := false


func _ready() -> void:
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--port" and i + 1 < args.size():
			port = int(args[i + 1])
	_token = OS.get_environment("PICOSIM_TOKEN")
	# keep it out of the programs the GUI starts (the text editor)
	OS.unset_environment("PICOSIM_TOKEN")
	if port == 0:
		_spawn_server()              # connects once the server says its port
	else:
		_try_connect()


func _spawn_server() -> void:
	port = 0
	_port_wait = 0.0
	DirAccess.make_dir_recursive_absolute(OS.get_user_data_dir())
	_port_file = OS.get_user_data_dir().path_join("server-port-%d-%d.txt" % [OS.get_process_id(), randi()])
	if FileAccess.file_exists(_port_file):
		DirAccess.remove_absolute(_port_file)
	_token = Crypto.new().generate_random_bytes(32).hex_encode()
	var why := AppPaths.clear_quarantine()
	if why != "":
		error_received.emit.call_deferred(why)
		return
	var repo := AppPaths.app_dir()
	var python := AppPaths.python()
	var bundled := AppPaths.bundle_dir() != ""
	# the server inherits the secret and PYTHONPATH from our environment, only
	# for its start (no /usr/bin/env, which Windows does not have)
	var env := {"PICOSIM_TOKEN": _token}
	var sep := ";" if OS.get_name() == "Windows" else ":"
	var old_path := OS.get_environment("PYTHONPATH")
	if bundled:
		# the package's own Python: none of the user's Python settings, and no
		# .pyc files written into the (possibly read-only) package
		env["PYTHONPATH"] = repo
		env["PYTHONHOME"] = ""
		env["PYTHONNOUSERSITE"] = "1"
		env["PYTHONDONTWRITEBYTECODE"] = "1"
		env["PICOSIM_GCC"] = AppPaths.gcc()
		env["PICOSIM_PACKAGED"] = "1"
	else:
		env["PYTHONPATH"] = repo if old_path == "" else repo + sep + old_path
	var saved := {}
	for k in env:
		saved[k] = OS.get_environment(k) if OS.has_environment(k) else null
		if env[k] == "":
			OS.unset_environment(k)
		else:
			OS.set_environment(k, env[k])
	_server_pid = OS.create_process(python, ["-m", "picosim.server", "--port", "0", "--port-file", _port_file])
	for k in saved:
		if saved[k] == null:
			OS.unset_environment(k)
		else:
			OS.set_environment(k, saved[k])


## Start a new server in place of the one that stopped and connect to it.
## The machine's state is lost; main.gd loads the program again (`restarted`).
func _restart_server() -> void:
	if _quitting or restarts >= MAX_RESTARTS:
		return
	restarts += 1
	restarting.emit(MAX_RESTARTS - restarts)
	if _server_pid > 0:
		OS.kill(_server_pid)         # ours, if it is still there but not answering
	_server_pid = -1
	buf.clear()
	_spawn_server()
	if _server_pid <= 0:
		return                       # no Python here: stay disconnected
	restarted = true
	_connect_attempts = 0
	_retry = 0.3


func _try_connect() -> void:
	tcp = StreamPeerTCP.new()
	tcp.connect_to_host("127.0.0.1", port)
	_connect_attempts += 1


func _process(delta: float) -> void:
	tcp.poll()
	var st := tcp.get_status()
	if st == StreamPeerTCP.STATUS_CONNECTED:
		if not online:
			online = true
			# the hello comes first: until it arrives the server does nothing
			tcp.put_data((JSON.stringify({"cmd": "hello", "token": _token}) + "\n").to_utf8_buffer())
			connected.emit()
		_read()
	elif st == StreamPeerTCP.STATUS_ERROR or st == StreamPeerTCP.STATUS_NONE:
		if online:
			online = false
			disconnected.emit()
			_restart_server()
		elif port == 0:
			_wait_for_port(delta)
		elif _connect_attempts < 100:
			_retry -= delta
			if _retry <= 0.0:
				_retry = 0.1
				_try_connect()


## The port the server we started listens on, from its --port-file; then
## connect.  Gives up after PORT_WAIT (the server could not start): we stay
## disconnected, as when no Python is found.
func _wait_for_port(delta: float) -> void:
	if _port_file == "" or _port_wait > PORT_WAIT:
		return
	_port_wait += delta
	if not FileAccess.file_exists(_port_file):
		return
	var p := int(FileAccess.get_file_as_string(_port_file).strip_edges())
	DirAccess.remove_absolute(_port_file)
	_port_file = ""
	if p > 0:
		port = p
		_connect_attempts = 0
		_try_connect()


func _read() -> void:
	var n := tcp.get_available_bytes()
	if n <= 0:
		return
	var res: Array = tcp.get_data(n)
	if res[0] != OK:
		return
	buf.append_array(res[1])
	while true:
		var nl := buf.find(10)
		if nl < 0:
			break
		var line := buf.slice(0, nl).get_string_from_utf8()
		buf = buf.slice(nl + 1)
		if line.strip_edges() != "":
			_handle(JSON.parse_string(line))


func _handle(msg: Variant) -> void:
	if typeof(msg) != TYPE_DICTIONARY:
		return
	match msg.get("type", ""):
		"state":
			# a loaded state leaves out "gpio" when the pins are the same as
			# in the last one the server sent (server.py, review panel E6)
			if msg.has("gpio"):
				_last_gpio = msg["gpio"]
			elif msg.get("loaded", false):
				msg["gpio"] = _last_gpio
			state = msg
			state_changed.emit(msg)
		"program":
			program = msg
			load_error = {}
			program_loaded.emit(msg)
		"console":
			var core = msg.get("core")
			console_core = int(core) if core != null else -1
			console_output.emit(msg["text"], msg["source"])
		"console_reset":
			console_reset.emit(msg.get("note", ""), msg.get("text", ""))
		"error":
			error_received.emit(msg["message"])
		"load_error":
			load_error = msg
			load_failed.emit(msg["path"], msg["message"], msg.get("errors", []))
		"machine_wait":
			machine_waiting.emit(msg)
		"inside":
			inside_received.emit(msg)
		"explain_cycle":
			explain_cycle_received.emit(msg)
		"c_view":
			c_view_received.emit(msg)
		"c_step":
			c_step_received.emit(msg)
		"c_back":
			c_back_received.emit(msg)
		"serial_ports":
			serial_ports_listed.emit(msg["ports"])
		"flash_done":
			flash_finished.emit(msg["ok"])
		"walkthrough":
			walkthrough_received.emit(msg)
		"pipe_walkthrough":
			pipe_walkthrough_received.emit(msg)
		"perf":
			perf_received.emit(msg)
		"heat":
			heat_received.emit(msg)
		"heat_exported":
			heat_exported.emit(msg)
		"heat_baseline":
			heat_baseline_changed.emit(bool(msg.get("exists", false)))
		"settings_error":
			settings_error.emit(msg["message"])
		"hw":
			hw_message.emit(msg)
		"facts":
			facts = msg
			facts_received.emit()


func send(cmd: String, args: Dictionary = {}) -> void:
	if not online:
		return
	var d := args.duplicate()
	d["cmd"] = cmd
	tcp.put_data((JSON.stringify(d) + "\n").to_utf8_buffer())


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		_quitting = true


func _exit_tree() -> void:
	_quitting = true
	if _server_pid > 0:
		OS.kill(_server_pid)


# ── helpers shared by the panels ────────────────────────────────────────────

## Set a Label's, LineEdit's or Button's text only when it differs: setting
## it reshapes the text and lays the panel out again, even to the same value,
## and states arrive up to 30 times a second while a program runs.
static func set_text(c: Control, s: String) -> void:
	if c.text != s:
		c.text = s


## Override a theme color only when it differs (an override change makes the
## control and its container lay themselves out again).
static func set_color(c: Control, item: StringName, col: Color) -> void:
	if not c.has_theme_color_override(item) or c.get_theme_color(item) != col:
		c.add_theme_color_override(item, col)


## picosim's memory map, the RP2040's (picosim/memmap.py): the boot ROM,
## flash (picosim's OS in its first 256 bytes, then the program), SRAM
## (the program's variables and the stack).  Everything else is I/O.
const ROM_BASE := 0x00000000
const ROM_END := 0x00004000
const FLASH_BASE := 0x10000000
const FLASH_END := 0x10200000
const OS_END := 0x10000100          # the OS is FLASH_BASE..OS_END; the program starts here
const MAIN_PTR := 0x100000FC        # where the OS keeps main's address
const SRAM_BASE := 0x20000000
const SRAM_END := 0x20042000        # the stack starts here (SP's first value)


## The [base, end] of the memory holding `a` (ROM, flash or SRAM), or [] for I/O.
static func memory_of(a: int) -> Array:
	for r in [[ROM_BASE, ROM_END], [FLASH_BASE, FLASH_END], [SRAM_BASE, SRAM_END]]:
		if a >= r[0] and a < r[1]:
			return r
	return []


static func is_memory(a: int) -> bool:
	return not memory_of(a).is_empty()


## The address is in picosim's built-in OS (the first 256 bytes of flash).
static func in_os(a: int) -> bool:
	return a >= FLASH_BASE and a < OS_END


## An address as picosim shows it: 0x and 8 hex digits (0x10000104), so it
## is never read as a decimal number.
static func addr(a: Variant) -> String:
	return "0x%08X" % int(a)


static func hex32(v: Variant) -> String:
	return "0x%08X" % int(v)


static func hex16(v: Variant) -> String:
	return "0x%04X" % int(v)


## A value typed for a register: 0x… hex, 0b… binary, digits (or #digits)
## decimal, else bare hex.  Go to in the Memory tab reads an address, so
## there bare digits are hex (memory_view.gd _on_goto) before this is tried.
static func parse_number(text: String) -> Variant:
	var t := text.strip_edges().to_lower().replace("_", "")
	if t.begins_with("0x"):
		var h := t.substr(2)
		return h.hex_to_int() if h.is_valid_hex_number() and h.length() <= 8 else null
	if t.begins_with("0b"):
		var bits := t.substr(2)
		if bits == "" or bits.length() > 32 or not bits.is_valid_int() or bits.lstrip("01") != "":
			return null
		return bits.bin_to_int()
	if t.begins_with("#"):
		t = t.substr(1)
	if t.is_valid_int():
		if t.length() > 11 or int(t) > 0xFFFFFFFF or int(t) < -0x80000000:
			return null    # does not fit in a 32-bit register
		return int(t) & 0xFFFFFFFF
	if t.is_valid_hex_number() and t.length() <= 8:
		return t.hex_to_int()
	return null


static func mono_font() -> Font:
	var f := SystemFont.new()
	f.font_names = PackedStringArray(["Menlo", "SF Mono", "Monaco", "Consolas",
		"DejaVu Sans Mono", "monospace"])
	return f
