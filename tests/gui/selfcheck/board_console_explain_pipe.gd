extends RefCounted
## R1 checks (docs/internal/r1-r2-plan.md) for the Raspberry Pi Pico board,
## the serial console, Explain this step, the pipeline view and the
## registers panel's exception line.  Each reads back what the panel shows
## (its widgets, or for the drawn board and pipeline the draw list its last
## _draw recorded: describe()) and compares it with the backend's state
## message, or for the console with every console message the backend sent.
## The pipeline view is checked at Level 4, where the GUI turns the 2-stage
## pipeline on by itself (main.gd _level_up).

# ── console model: everything the backend sent, as a terminal shows it ─────
var _base := ""            # what the console showed before setup()
var _buf: Array = []       # [char, core] shown after _base
var _last_cr := false


func setup(h, main) -> void:
	_base = main.console_panel.out.get_parsed_text()
	h.B.console_output.connect(func(text: String, source: String):
		_feed(text, h.B.console_core if source == "sim" else -1))
	h.B.console_reset.connect(func(note: String, text: String):
		_base = ""
		_buf.clear()
		_last_cr = false
		_feed(note, -1)
		_feed(text, -1))
	h.B.error_received.connect(func(message: String): _feed(message + "\n", -1))


## A terminal: \r\n and a lone \r are one newline; backspace / DEL erase
## the last character unless it ends a line.
func _feed(text: String, core: int) -> void:
	for ch in text:
		if ch == "\b" or ch == "\u007f":
			_last_cr = false
			if not _buf.is_empty() and _buf[-1][0] != "\n":
				_buf.pop_back()
			continue
		if ch == "\n" and _last_cr:
			_last_cr = false
			continue
		_last_cr = ch == "\r"
		_buf.append(["\n" if ch == "\r" else ch, core])


func check(h, main, s: Dictionary) -> void:
	_check_board(h, main, s)
	_check_console(h, main, s)
	_check_explain(h, main, s)
	_check_pipeline(h, main, s)
	_check_exceptions(h, main, s)


# ── Raspberry Pi Pico board ─────────────────────────────────────────────────

const HEADER_GPIOS := [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 26, 27, 28]


func _check_board(h, main, s: Dictionary) -> void:
	var pv = main.pico_view
	if not h.visible_in_tree(pv):
		return
	var d: Dictionary = pv.describe()
	var changed: Array = s.get("gpio_changed", [])
	if d["compact"]:
		# G3-a: folded until the program uses a pin; a step that changed a pin opens it
		h.expect("pico board", "folded although a pin just changed", changed.is_empty(), true)
		return
	var pins: Array = s.get("gpio", [])
	var ch := {}
	for c in changed:
		ch[int(c)] = true
	for gp in HEADER_GPIOS:
		var g: Dictionary = pins[gp] if gp < pins.size() else {}
		var lv = g.get("level")
		var out: bool = g.get("dir", "in") == "out"
		var dp: Dictionary = d["pins"].get(gp, {})
		h.expect("pico board", "GP%d level" % gp, dp.get("badge", "not drawn"), "" if lv == null else str(int(lv)))
		h.expect("pico board", "GP%d direction" % gp, dp.get("tag", "not drawn"), "out" if out else ("in" if lv != null else ""))
		h.expect("pico board", "GP%d changed ring" % gp, dp.get("ring", "not drawn"), ch.has(gp))
	var led: Dictionary = pins[25] if pins.size() > 25 else {}
	h.expect("pico board", "LED (GP25)", d["led"], led.get("level") != null and int(led["level"]) == 1)
	if not changed.is_empty():
		var parts := []
		for gp in changed:
			var g: Dictionary = pins[int(gp)] if int(gp) < pins.size() else {}
			parts.append("GP%d → %s" % [int(gp), "Z" if g.get("level") == null else str(int(g["level"]))])
		var want := ("Just changed on the board:  " if s.get("gpio_source", "sim") == "board" \
			else "Changed by the last step:  ") + ", ".join(parts)
		var shown := "(none)"
		for t in d["texts"]:
			if str(t).begins_with("Changed by the last step") or str(t).begins_with("Just changed on the board"):
				shown = t
		h.expect("pico board", "changed caption", shown, want)


# ── serial console ──────────────────────────────────────────────────────────

func _check_console(h, main, s: Dictionary) -> void:
	var cp = main.console_panel
	var shown: String = cp.out.get_parsed_text()
	if shown.contains("[earlier output removed"):
		return                     # trimmed past MAX_SHOWN: the model keeps all
	var marks: bool = s.get("dual") != null and h.L.current >= 3 and cp.marks_box.button_pressed
	var want := _base
	var bol := _base == "" or _base.ends_with("\n")
	var parts := PackedStringArray()
	for c in _buf:
		if marks and bol and int(c[1]) >= 0 and c[0] != "\n":
			parts.append("%d " % int(c[1]))
		parts.append(c[0])
		bol = c[0] == "\n"
	want += "".join(parts)
	if shown == want:
		h.expect("console", "text", "same", "same")
		return
	var i := 0
	while i < mini(shown.length(), want.length()) and shown[i] == want[i]:
		i += 1
	var at := maxi(0, i - 30)
	h.expect("console", "text from char %d" % i, shown.substr(at, 60).c_escape(), want.substr(at, 60).c_escape())


# ── Explain this step ───────────────────────────────────────────────────────

func _check_explain(h, main, s: Dictionary) -> void:
	var ep = main.explain_panel
	if not h.visible_in_tree(ep):
		return
	# the "where am I" line: Levels 3-4 only
	var hint: String = ep.hint.text.trim_prefix("core 0: ")
	var want_hint := "what the last step did, and what happens next"
	if h.L.current >= 3:
		var pv = s.get("pipe")
		var n := int(s.get("steps", 0))
		if pv is Dictionary and not pv.is_empty():
			var e = pv.get("E")
			var ex := "Execute is empty"
			if e is Dictionary:
				ex = ("Execute: cycle %d of %d" % [int(e["k"]), int(e["cycles"])]) if bool(e["timed"]) else "Execute: not timed"
			want_hint = "pipeline cycle %d · %s" % [int(pv["cycle"]), ex]
		elif not s.get("in_insn", false):
			want_hint = ("finished after step %d" % n) if s.get("halted", false) else ("before step %d" % (n + 1))
		elif int(s.get("insn_total", -1)) < 0:
			var k := int(s.get("cycle_index", 0))
			want_hint = "step %d · %d datapath cycle%s done" % [n, k, "" if k == 1 else "s"]
		else:
			want_hint = "step %d · %d of %d datapath cycles done" % [n, int(s.get("cycle_index", 0)), int(s["insn_total"])]
		# and the same step as the toolbar's counter ("insn N · cycle M")
		var t: String = main.status_label.text
		if hint.begins_with("before step ") and t.begins_with("insn ") and t.contains(" · cycle "):
			h.expect("explain", "before step = toolbar insn + 1", h.num(hint.get_slice(" ", 2)), int(t.get_slice(" ", 1)) + 1)
	h.expect("explain", "step line", hint, want_hint)

	if not h.visible_in_tree(ep.body) or not ep._past.is_empty():
		return                     # folded, or telling a cycle picked in the cycle inspector
	var ex = s.get("explain")
	if s.get("mode", "sim") == "pico" or not (ex is Dictionary):
		return
	var body: String = ep.body.get_parsed_text()
	match str(ex.get("kind")):
		"running":
			h.expect("explain", "running note", body.begins_with("The program is running."), true)
			return
	for sec in [["WHAT JUST HAPPENED", ex.get("now")], ["WHAT HAPPENS NEXT", ex.get("next")]]:
		var title: String = sec[0]
		var want = sec[1]
		var lines := body.split("\n")
		var at := -1
		for i in lines.size():
			if lines[i].begins_with(title):
				at = i
				break
		if not (want is Dictionary):
			h.expect("explain", title, "shown" if at >= 0 else "not shown", "not shown")
			continue
		if at < 0:
			h.expect("explain", title, "not shown", "shown")
			continue
		h.expect("explain", title + ": instruction", lines[at].trim_prefix(title).strip_edges(), str(want.get("head", "")).strip_edges())
		h.expect("explain", title + ": words", lines[at + 1] if at + 1 < lines.size() else "", str(want.get("simple", "")))
		var goes = want.get("goes")
		if goes != null and str(goes) != "":
			h.expect("explain", title + ": then", lines.has("Then: " + str(goes)), true)


# ── pipeline view (Level 4, the 2-stage pipeline machine) ───────────────────

func _check_pipeline(h, main, s: Dictionary) -> void:
	var pw = main.pipe_view
	var p = s.get("pipe")
	if not h.visible_in_tree(pw) or not (p is Dictionary) or p.is_empty():
		return
	var d: Dictionary = pw.describe()
	var head: String = d["head"]
	var parts := head.split("  ·  ")
	var cyc := -1
	var fin := 0
	for part in parts:
		if part.begins_with("cycle "):
			cyc = int(part.get_slice(" ", 1))
		elif part.ends_with(" instructions finished"):
			fin = int(part.get_slice(" ", 0))
	h.expect("pipeline", "cycle", cyc, int(p["cycle"]))
	h.expect("pipeline", "instructions finished", fin, int(p["insns"]))
	for slot in ["F", "E"]:
		var tok = p.get(slot)
		var drawn := []
		for t in d["tokens"]:
			if t["slot"] == slot and not t["leaving"]:
				drawn.append(t)
		if tok == null:
			h.expect("pipeline", slot + " stage", "%d tokens" % drawn.size(), "0 tokens")
			continue
		if drawn.size() != 1:
			h.expect("pipeline", slot + " stage", "%d tokens" % drawn.size(), "1 token")
			continue
		_fitted(h, slot + " instruction", str(drawn[0]["text"]), "%08X  %s" % [int(tok["addr"]), str(tok["text"])])
		if slot == "E":
			var note := "not timed (Table 81 note e)" if not bool(tok["timed"]) else "cycle %d of %d" % [int(tok["k"]), int(tok["cycles"])]
			var shown := str(drawn[0]["note"])
			h.expect("pipeline", "E cycle", shown.left(note.length()) if shown.begins_with(note) else shown, note)
	var trail: Array = p.get("trail", [])
	h.expect("pipeline", "rows in flight", d["rows"].size(), trail.size())
	for i in mini(trail.size(), d["rows"].size()):
		var tok: Dictionary = trail[i]
		var row: Dictionary = d["rows"][i]
		_fitted(h, "row %d" % i, str(row["text"]), "%08X  %s" % [int(tok["addr"]), str(tok["text"])])
		for cell in tok["cells"]:
			var code := str(cell[1])
			var want: String = "✕ flushed" if bool(tok["flushed"]) else {"F": "Fetch", "E": "Execute", "R": "refill", "W": "waiting"}[code]
			h.expect("pipeline", "row %d cycle %d" % [i, int(cell[0]) + 1], row["cells"].get(int(cell[0]), "not drawn"), want)


## Text drawn cut to fit ("…") counts when it is the start of the text.
func _fitted(h, what: String, shown: String, want: String) -> void:
	if shown.ends_with("…") and want.begins_with(shown.trim_suffix("…")):
		shown = want
	h.expect("pipeline", what, shown, want)


# ── registers panel: the exception line (Stage 4) ───────────────────────────

func _check_exceptions(h, main, s: Dictionary) -> void:
	var rp = main.regs_panel
	if not h.visible_in_tree(rp):
		return
	var ex = s.get("exceptions")
	var lbl: Label = rp.exc_label
	if not (ex is Dictionary):
		h.expect("exceptions", "line shown", lbl.visible, false)
		return
	var iser := int(ex.get("iser", 0))
	var on := []
	var off := []
	var nums: Array = ex.get("pending", [])
	var names: Array = ex.get("pending_names", [])
	for i in nums.size():
		var n := int(nums[i])
		var name := str(names[i]) if i < names.size() else str(n)
		if n < 16 or ((iser >> (n - 16)) & 1) != 0:
			on.append(name)
		else:
			off.append(name)
	var sleeping: bool = s.get("sleeping", false)
	var handler := int(ex.get("ipsr", 0)) != 0
	var used: bool = handler or not on.is_empty() or int(ex.get("entries", 0)) > 0 \
		or str(ex.get("sp_name", "MSP")) == "PSP" or sleeping or (int(ex.get("systick", {}).get("csr", 0)) & 1) != 0
	h.expect("exceptions", "line shown", lbl.visible, used or h.L.current >= 3)
	if not lbl.visible:
		return
	var want := ["Handler mode: %s" % str(ex.get("exception", "")) if handler else "Thread mode",
		"SP = %s" % str(ex.get("sp_name", "MSP"))]
	if not on.is_empty():
		want.append("pending: " + ", ".join(PackedStringArray(on)))
	if not off.is_empty() and h.L.current >= 3:
		want.append("line high, not enabled: " + ", ".join(PackedStringArray(off)))
	if int(ex.get("primask", 0)) != 0:
		want.append("PRIMASK on")
	if sleeping:
		want.append("asleep (%s)" % str(ex.get("sleep_why", "WFI")))
	var shown := lbl.text.split(" · ")
	h.expect("exceptions", "mode", shown[0], want[0])
	h.expect("exceptions", "line", lbl.text, " · ".join(PackedStringArray(want)))
