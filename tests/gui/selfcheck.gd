extends SceneTree
## R1 + R2 self-check (docs/internal/r1-r2-plan.md): runs the real GUI
## (gui/main.tscn) headless against a real backend, steps every example at
## every level, and after each action
##   R1: reads back what each panel shows (its own widgets, or for a panel
##       drawn in _draw the draw list it drew from) and compares it with the
##       backend's state message for that step, and the panels with each
##       other;
##   R2: collects every visible string, per level, for the taught-before-
##       shown check (tools/selfcheck.py does the matching).
## tools/selfcheck.py starts the backend and runs
##   godot --headless --path gui --script tests/gui/selfcheck.gd -- --port P --plan plan.json --out result.json
## plan.json: {"examples": [paths], "levels": [1..4], "steps": N, "cycles": N, "back": N}
## result.json: {"actions", "checks", "mismatches": [...], "panels": {name: checks},
##               "texts": {level: [strings]}}

var main: Control
var B: Node
var L: Node
var plan: Dictionary
var out_path := ""
var actions := 0
var checks := 0
var per_panel := {}
var mismatches: Array = []
var texts := {}            # "level|example file" -> {string: true}
var example := ""          # the file being checked
var _path := ""
var checkers: Array = []
var trace := {}            # example path -> [{steps, pc, regs}] at instruction ends, for the
                           # independent replay in tools/selfcheck.py (D2)   # tests/gui/selfcheck/*.gd: one per panel, each with check(h, main, s)
var where := ""            # example · level · action, for mismatch records
var _states := 0           # state messages received
var _taint := false        # a key or a pin click changed what the program does: no replay trace
var fuzz_actions := {}     # random action -> times done
var fuzz_no_state := 0     # random actions no state answered (in 10 s)
var fuzz_silent: Array = []  # each of them: where, the state before, the actions before
var fuzz_ran_on := 0       # Steps that went on running: a Step over waiting for a key or a pin,
                           # or over a call that never returns (the harness then pauses it)
var history: Array = []    # the latest actions (where), kept with a mismatch to repeat it
var _lvl_max := 0          # the highest level this program has been shown at (D4 moves levels)
var _last_error := ""      # the backend's latest error (main.gd shows it in the status label)


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	var plan_path := ""
	for i in args.size():
		if args[i] == "--plan" and i + 1 < args.size():
			plan_path = args[i + 1]
		if args[i] == "--out" and i + 1 < args.size():
			out_path = args[i + 1]
	plan = JSON.parse_string(FileAccess.get_file_as_string(plan_path))
	B = root.get_node("Backend")
	L = root.get_node("Level")
	var cfg := ConfigFile.new()          # no first-run tour over the panels
	cfg.load("user://settings.cfg")
	cfg.set_value("ui", "tour_seen", true)
	cfg.save("user://settings.cfg")
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	B.state_changed.connect(func(_s): _states += 1)
	B.error_received.connect(func(m: String): _last_error = m)
	var dir := ProjectSettings.globalize_path("res://").path_join("../tests/gui/selfcheck").simplify_path()
	for f in DirAccess.get_files_at(dir):
		if f.ends_with(".gd"):
			var sc = load(dir.path_join(f))
			if sc == null or not sc.can_instantiate():   # a broken checker must not stop the rest
				mismatches.append({"at": "start", "panel": "harness", "what": "checker " + f,
					"shown": "does not compile", "want": "a working checker"})
				continue
			checkers.append(sc.new())
	_run.call_deferred()


# ── helpers ──────────────────────────────────────────────────────────────────

func frames(n: int) -> void:
	for i in n:
		await process_frame


func until(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout * 1000.0:
			return false
		await process_frame
	return true


func st() -> Dictionary:
	return B.state


## Send a command and wait for the state message it causes, then let the
## panels apply it.  false if no state came (e.g. nothing left to step).
func act(cmd: String, args := {}) -> bool:
	var n := _states
	B.send(cmd, args)
	var ok: bool = await until(func(): return _states > n and not st().get("running", false), 10.0)
	await frames(3)
	actions += 1
	return ok


func expect(panel: String, what: String, shown: Variant, want: Variant) -> void:
	checks += 1
	per_panel[panel] = int(per_panel.get(panel, 0)) + 1
	if str(shown) != str(want):
		mismatches.append({"at": where, "panel": panel, "what": what, "shown": str(shown), "want": str(want),
			"before": history.slice(-8)})


## "0x0000002A", "42" or "-1" -> the 32-bit value
static func num(t: String) -> int:
	t = t.strip_edges()
	var v := 0
	if t.begins_with("0x") or t.begins_with("0X"):
		v = t.substr(2).hex_to_int()
	else:
		v = int(t)
	return v & 0xFFFFFFFF


static func visible_in_tree(c: Control) -> bool:
	return c != null and c.is_visible_in_tree()


# ── R1: one function per panel ──────────────────────────────────────────────

func check_registers(s: Dictionary) -> void:
	var rp = main.regs_panel
	if not visible_in_tree(rp):
		return
	for i in 16:
		var e: LineEdit = rp.reg_edits[i]
		expect("registers", "R%d" % i, num(e.text), int(s["regs"][i]) & 0xFFFFFFFF)
	for f in rp.flag_boxes:
		var cb: CheckBox = rp.flag_boxes[f]
		expect("registers", "flag " + f, int(cb.button_pressed), int(int(s["flags"][f]) != 0))
	if visible_in_tree(rp.dp_row):
		for n in rp.dp_labels:
			var l: Label = rp.dp_labels[n]
			expect("registers", n, num(l.text.get_slice(" ", 1)), int(s["datapath"][n]) & 0xFFFFFFFF)


func check_counter(s: Dictionary) -> void:
	var t: String = main.status_label.text
	if t.begins_with("Not built") or (_last_error != "" and t == _last_error):
		return                         # not a counter: the build failed, or an error message
	var steps := int(s["steps"])
	if t.begins_with("instruction "):              # Levels 1-2
		var os_n = s.get("os_steps")
		var want := steps - (int(os_n) if os_n != null else 0)
		expect("counter", "instructions", int(t.get_slice(" ", 1)), want)
	elif t.begins_with("insn ") and t.contains(" · cycle "):
		expect("counter", "instructions", int(t.get_slice(" ", 1)), steps)
		expect("counter", "cycles", int(t.get_slice(" · cycle ", 1).get_slice(" ", 0)), int(s["cycles"]))
	elif t.begins_with("insn ") and t.contains("pipeline cycle"):
		var p: Dictionary = s.get("pipe", {})
		expect("counter", "pipeline insns", int(t.get_slice(" ", 1)), int(p.get("insns", -1)))
		expect("counter", "pipeline cycle", int(t.get_slice("pipeline cycle ", 1).get_slice(" ", 0)), int(p.get("cycle", -1)))
	else:
		expect("counter", "format", t, "a known counter text")
	expect("counter", "in-call note", t.contains("not back yet"), bool(s.get("in_call", false)))


func check_all() -> void:
	var s := st()
	if not s.get("loaded", false):
		return
	check_registers(s)
	check_counter(s)
	_record(s)
	for c in checkers:
		c.check(self, main, s)
	collect_texts()


## What the GUI showed at the end of each instruction (read back from the
## Registers panel), for the replay outside the server.
func _record(s: Dictionary) -> void:
	if s.get("in_insn", false) or s.get("dual") is Dictionary or _taint:
		return                                  # mid-instruction, two cores, or keys/pins (not replayed)
	var rp = main.regs_panel
	if not visible_in_tree(rp) or rp.reg_format != 0:
		return
	var regs := []
	for i in 16:
		regs.append(num(rp.reg_edits[i].text))
	var t: Array = trace.get(_path, [])
	t.append({"steps": int(s["steps"]), "regs": regs})
	trace[_path] = t


# ── R2: every visible string at this level ──────────────────────────────────

func collect_texts() -> void:
	if L.current < _lvl_max:
		return                  # a student who has been to a higher level was taught its words
	var lvl := "%d|%s" % [L.current, example]
	if not texts.has(lvl):
		texts[lvl] = {}
	_walk(main, texts[lvl])


func _walk(n: Node, into: Dictionary) -> void:
	if n is CanvasItem and not (n as CanvasItem).is_visible_in_tree():
		return
	var t := ""
	if n is RichTextLabel:
		t = (n as RichTextLabel).get_parsed_text()
	elif n is Label:
		t = (n as Label).text
	elif n is Button:
		t = (n as Button).text
	elif n is LineEdit:
		t = (n as LineEdit).text
	elif n is Tree:
		var tr := n as Tree
		var it := tr.get_root()
		if it != null and tr.hide_root:
			it = it.get_next_visible()
		while it != null:                       # rows inside a closed fold are not on screen
			for c in tr.columns:
				if it.get_text(c) != "" and not into.has(it.get_text(c)):
					into[it.get_text(c)] = _where(n)
			it = it.get_next_visible()
	if t.strip_edges() != "" and not into.has(t):
		into[t] = _where(n)
	if n.has_method("describe_texts"):          # panels drawn in _draw
		for x in n.describe_texts():
			if not into.has(str(x)):
				into[str(x)] = _where(n)
	for c in n.get_children():
		_walk(c, into)


## R2 over the guide: every page listed at this level, its short version
## and its full details, as parsed text ("level|guide:<id>").
func collect_guide(lvl: int) -> void:
	var g = main.guide
	var rt := RichTextLabel.new()          # only to turn BBCode into the text shown
	rt.bbcode_enabled = true
	root.add_child(rt)
	for id in g._ids:
		if str(id).begins_with("sec:"):
			continue
		var key := "%d|guide:%s" % [lvl, id]
		texts[key] = {}
		for part in [str(g._text.get(id, "")), str(g._sums.get(id, ""))]:
			if part == "":
				continue
			rt.text = part
			for para in rt.get_parsed_text().split("\n"):
				if para.strip_edges() != "":
					texts[key][para] = "guide.gd/" + str(id)
	rt.queue_free()


## The widget a string came from: its script's file and the node's name.
func _where(n: Node) -> String:
	var p := n
	while p != null and p != main:
		var sc = p.get_script()
		if sc != null:
			return "%s/%s" % [str(sc.resource_path).get_file(), n.name]
		p = p.get_parent()
	return "main.gd/" + str(n.name)


# ── the run ─────────────────────────────────────────────────────────────────

func _run() -> void:
	if not await until(func(): return B.online and st().has("loaded"), 20.0):
		push_error("selfcheck: backend not connected")
		quit(2)
		return
	for c in checkers:
		if c.has_method("setup"):
			c.setup(self, main)            # e.g. listen to console output
	for lvl in plan.get("levels", [1, 2, 3, 4]):
		L.current = int(lvl)
		L.changed.emit()
		await frames(5)
		collect_guide(int(lvl))
		for path in plan["examples"]:
			await _one(str(path), int(lvl))
	var out := {"actions": actions, "checks": checks, "mismatches": mismatches, "panels": per_panel,
		"texts": {}, "trace": trace, "fuzz": {"actions": fuzz_actions, "no_state": fuzz_no_state, "silent": fuzz_silent,
		"ran_on": fuzz_ran_on}}
	for k in texts:
		out["texts"][k] = texts[k]          # string -> the widget it came from
	var f := FileAccess.open(out_path, FileAccess.WRITE)
	f.store_string(JSON.stringify(out))
	f.close()
	print("selfcheck: %d actions, %d checks, %d mismatches" % [actions, checks, mismatches.size()])
	quit(0)


func _one(path: String, lvl: int) -> void:
	var name := path.get_file()
	example = name
	_path = path
	_taint = false
	history = []
	_lvl_max = lvl
	if plan.has("fuzz"):        # random level moves: each program starts with an empty console,
		B.console_reset.emit("", "")   # as in a new session: no text from a higher level (the
		                               # console and the console checker both start empty)
	where = "%s · L%d · load" % [name, lvl]
	var n := _states
	B.send("load", {"path": path})
	if not await until(func(): return _states > n and st().get("loaded", false) \
			and str(st().get("path", "")).get_file() == name, 30.0):
		mismatches.append({"at": where, "panel": "harness", "what": "load", "shown": "no state", "want": "loaded"})
		return
	await frames(5)
	for c in checkers:
		if c.has_method("loaded"):
			c.loaded(self, main, path)     # a new program: reset what the checker tracks
	check_all()
	var steps := int(plan.get("steps", 80))
	for i in steps:
		var s := st()
		if s.get("halted", false) or s.get("waiting_input", false):
			break
		where = "%s · L%d · step %d" % [name, lvl, i + 1]
		if not await act("step_insn"):
			break
		check_all()
	if lvl >= 3:
		for i in int(plan.get("cycles", 30)):
			if st().get("halted", false) or st().get("waiting_input", false):
				break
			where = "%s · L%d · cycle %d" % [name, lvl, i + 1]
			if not await act("step_cycle"):
				break
			check_all()
	for i in int(plan.get("back", 5)):
		if not st().get("can_back", false):
			break
		where = "%s · L%d · back %d" % [name, lvl, i + 1]
		if not await act("step_back", {} if lvl >= 3 else {"whole": true}):   # as main.gd _step_back
			break
		check_all()
	var fz: Dictionary = plan.get("fuzz", {})
	if int(fz.get("actions", 0)) > 0 or fz.has("script"):
		await _fuzz(name, lvl, int(fz.get("actions", 0)), int(fz.get("seed", 1)), fz.get("script", []))


# ── D4: random actions, the same checks after each ─────────────────────────
# What a student might do in any order: step, step back, run and pause, go
# to an earlier step, breakpoints, keys, pin clicks, another level, run to
# main, reload.  Seeded: the same seed repeats the same run.
const FUZZ := ["step_insn", "step_insn", "step_insn", "step_cycle", "step_cycle", "step_back",
	"step_over", "run_pause", "goto", "toggle_bp", "key", "pin", "level", "run_to_main", "reload"]


func _fuzz(name: String, lvl: int, n: int, seed: int, script: Array = []) -> void:
	var rng := RandomNumberGenerator.new()
	rng.seed = seed * 1000003 + hash(name) * 31 + lvl
	if not script.is_empty():
		n = script.size()                 # a given list (to repeat a finding): "level:3", "step_insn", ...
	for i in n:
		var a: String = FUZZ[rng.randi_range(0, FUZZ.size() - 1)]
		var arg := -1
		if not script.is_empty():
			a = str(script[i]).get_slice(":", 0)
			if str(script[i]).contains(":"):
				arg = int(str(script[i]).get_slice(":", 1))
		var s := st()
		var done: bool = s.get("halted", false) or s.get("waiting_input", false)
		where = "%s · L%d · fuzz %d %s (seed %d)" % [name, L.current, i + 1, a, seed]
		var ok := true
		history.append(where)
		match a:
			"step_insn", "step_over":
				if done:
					continue
				ok = await act(a)
			"step_cycle":
				if done or L.current < 3:
					continue
				ok = await act(a)
			"step_back":
				if not s.get("can_back", false):
					continue
				ok = await act("step_back", {} if L.current >= 3 else {"whole": true})
			"run_pause":
				if done:
					continue
				B.send("run", {"cps": 0})
				await frames(rng.randi_range(1, 8))
				var k := _states
				B.send("pause")
				ok = await until(func(): return _states > k and not st().get("running", false), 10.0)
				await frames(3)
				actions += 1
			"goto":
				var now := int(s.get("steps", 0))
				if now <= 0:
					continue
				ok = await act("goto", {"step": rng.randi_range(0, now), "cycle": 0})
			"toggle_bp":
				ok = await act("toggle_bp", {"addr": int(s.get("pc", 0)) + 2 * rng.randi_range(0, 8)})
			"key":
				_taint = true
				ok = await act("console_input", {"text": "ab\n".substr(rng.randi_range(0, 2), 1)})
			"pin":
				var ins := []
				var pins: Array = s.get("gpio", [])
				for p in pins.size():
					if pins[p] is Dictionary and str(pins[p].get("dir", "in")) != "out":
						ins.append(p)
				if ins.is_empty():
					continue
				_taint = true
				ok = await act("gpio_set", {"pin": ins[rng.randi_range(0, ins.size() - 1)],
					"value": [0, 1, null][rng.randi_range(0, 2)]})
			"level":
				L.current = arg if arg > 0 else rng.randi_range(1, 4)
				_lvl_max = maxi(_lvl_max, L.current)
				var k := _states
				L.changed.emit()
				await until(func(): return _states > k, 2.0)   # the level's options may reload
				await frames(5)
				actions += 1
			"run_to_main":
				ok = await act("run_to_main")
			"reload":
				ok = await act("reload")
		fuzz_actions[a] = int(fuzz_actions.get(a, 0)) + 1
		if not ok and st().get("running", false):
			# answered, but still running: the program waits for outside input
			# (getchar, a button) inside a Step over, as it should.  Pause it,
			# as a student would.
			fuzz_ran_on += 1
			var k := _states
			B.send("pause")
			ok = await until(func(): return _states > k and not st().get("running", false), 10.0)
			await frames(3)
		if not ok:
			fuzz_no_state += 1
			fuzz_silent.append({"at": where, "before": history.slice(-6),
				"halted": s.get("halted", false), "waiting_input": s.get("waiting_input", false),
				"running": st().get("running", false), "steps": s.get("steps", 0),
				"last_error": _last_error})
		check_all()
	if L.current != lvl:                      # the next example starts at this level again
		L.current = lvl
		L.changed.emit()
		await frames(5)
