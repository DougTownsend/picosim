extends PanelContainer
## "Explain this step": a fold-out panel at the top of the right-hand column
## that says, after every Step, what the processor just did and what the
## next step will do: where the program goes next and why.
##
## The words come from the backend (picosim/explain.py) with every state, and
## are built only when the student steps: while Run is on the panel just says
## so and is not rebuilt.  Each explanation has a short, plain version and a
## list of details (exactly what changed, how the instruction works, its clock
## cycles).  "More detail" shows the details; a detail meant for a higher
## Level (clock cycles from Level 3, the pipeline from Level 4) is left out
## below it.  More detail is in this order: what changed (and how the
## instruction works), then from Level 2 the instruction's encoding
## (encoding_text.gd) in a fold of its own, then its timing, only for
## the machine selected (the teaching datapath or the RP2040's pipeline).
## Open / closed, More detail and the Encoding fold are remembered in
## settings.cfg.

const HelpButton := preload("res://scripts/help_button.gd")

signal toggled_open(open: bool)

const SETTINGS := "user://settings.cfg"
## The panel's least height when open (drag the bar for more):
## [without the CPU diagram, with it] × [plain, More detail].
const HEIGHT := [[260, 400], [190, 280]]
## It also takes this share of the right column (the stretch ratio against
## the rest of the column, which is 1): [without the diagram, with it] ×
## [plain, More detail].  With the diagram (Levels 3–4) the share is smaller,
## but the drawing keeps its aspect and leaves room below it, so the
## explanation still gets about a quarter (plain) or a third (More detail).
const SHARE := [[0.55, 0.8], [0.35, 0.5]]
const PipelineView := preload("res://scripts/pipeline_view.gd")
const EncodingText := preload("res://scripts/encoding_text.gd")

var is_open := true
var detail := false
var enc_open := false             # the Encoding fold under More detail
var head_btn: Button
var hint: Label
var detail_box: CheckBox
var body: RichTextLabel
var diagram_shown := false        # main.gd: the CPU diagram is below, so take a smaller share
var _key = null                   # what the body was last built from
var _st: Dictionary = {}


func _ready() -> void:
	var cfg := ConfigFile.new()
	if cfg.load(SETTINGS) == OK:
		is_open = bool(cfg.get_value("ui", "explain_open", true))
		detail = bool(cfg.get_value("ui", "explain_detail", false))
		enc_open = bool(cfg.get_value("ui", "explain_encoding", false))
	if OS.get_cmdline_user_args().has("--explain-detail"):   # screenshots
		detail = true
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 4)
	add_child(v)
	var top := HBoxContainer.new()
	top.add_theme_constant_override("separation", 10)
	v.add_child(top)
	head_btn = Button.new()
	head_btn.flat = true
	head_btn.focus_mode = Control.FOCUS_NONE
	head_btn.tooltip_text = "Show or hide the explanation of each step"
	head_btn.add_theme_font_size_override("font_size", 17)
	head_btn.pressed.connect(func(): set_open(not is_open))
	top.add_child(head_btn)
	hint = Label.new()
	hint.text = "what the last step did, and what happens next"
	hint.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	hint.clip_text = true
	hint.add_theme_font_size_override("font_size", 15)
	hint.mouse_filter = Control.MOUSE_FILTER_PASS
	top.add_child(hint)
	detail_box = CheckBox.new()
	detail_box.text = "More detail"
	detail_box.focus_mode = Control.FOCUS_NONE
	detail_box.button_pressed = detail
	detail_box.tooltip_text = "Also show exactly what changed, how the instruction works, from Level 2 its encoding\nand from Level 3 its clock cycles"
	detail_box.add_theme_font_size_override("font_size", 16)
	detail_box.toggled.connect(_on_detail)
	top.add_child(detail_box)
	top.add_child(HelpButton.new("explain", "Explain this step"))
	body = RichTextLabel.new()
	body.bbcode_enabled = true
	body.scroll_active = true
	body.selection_enabled = true
	body.fit_content = false
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	body.add_theme_font_override("mono_font", Backend.mono_font())
	body.add_theme_font_size_override("normal_font_size", 17)
	body.add_theme_font_size_override("bold_font_size", 17)
	body.add_theme_font_size_override("mono_font_size", 17)
	body.meta_underlined = false
	body.meta_clicked.connect(_on_meta)
	v.add_child(body)
	Level.changed.connect(func(): _key = null; update_state(Backend.state))
	Palette.changed.connect(_apply_palette)
	_apply_palette()
	set_open(is_open, false)


func _apply_palette() -> void:
	add_theme_stylebox_override("panel", Palette.panel_box("panel", 6, 8))
	head_btn.add_theme_color_override("font_color", Palette.c("accent"))
	head_btn.add_theme_color_override("font_hover_color", Palette.c("accent"))
	hint.add_theme_color_override("font_color", Palette.c("dim"))
	_key = null
	update_state(Backend.state)


## Fold the panel open or shut (main.gd gives it room in the split).
func set_open(on: bool, save := true) -> void:
	is_open = on
	head_btn.text = ("▾  " if on else "▸  ") + "Explain this step"
	body.visible = on
	detail_box.visible = on
	_fit()
	if save:
		_save("explain_open", on)
	toggled_open.emit(on)
	if on:
		_key = null
		update_state(Backend.state)


## The Encoding fold's heading was clicked.
func _on_meta(meta: Variant) -> void:
	if str(meta) != "encoding":
		return
	enc_open = not enc_open
	_save("explain_encoding", enc_open)
	_key = null
	update_state(Backend.state)


func _on_detail(on: bool) -> void:
	detail = on
	_fit()
	_save("explain_detail", on)
	_key = null
	update_state(Backend.state)


## Size the panel for open / closed, More detail and the diagram.
func _fit() -> void:
	custom_minimum_size.y = HEIGHT[int(diagram_shown)][int(detail)] if is_open else 0
	size_flags_vertical = SIZE_EXPAND_FILL if is_open else SIZE_FILL
	size_flags_stretch_ratio = SHARE[int(diagram_shown)][int(detail)]


func set_diagram_shown(on: bool) -> void:
	diagram_shown = on
	_fit()


func _save(key: String, value: Variant) -> void:
	var cfg := ConfigFile.new()
	cfg.load(SETTINGS)
	cfg.set_value("ui", key, value)
	cfg.save(SETTINGS)


## G1-a: an earlier cycle picked in the cycle inspector ({} for none),
## shown until the live explanation changes (the student steps).
var _past: Dictionary = {}
var _past_live = null              # the live explanation's id when it was asked for


func show_past(e: Variant) -> void:
	_past = e if e is Dictionary else {}
	var live = Backend.state.get("explain")
	_past_live = live.get("id") if live is Dictionary else null
	_key = null
	update_state(_st if not _st.is_empty() else Backend.state)


func update_state(st: Dictionary) -> void:
	var h := counter(st) if Level.at_least(3) and st.get("loaded", false) else ""
	if h == "":
		h = "what the last step did, and what happens next"
	if int(st.get("view_core", 0)) == 1:
		h = "core 0: " + h
	if hint.text != h:
		hint.text = h
	_st = st
	if not is_open or not st.get("loaded", false):
		return   # rebuilt when opened
	var e = st.get("explain")
	if st.get("mode", "sim") == "pico":
		e = {"kind": "pico"}
	if not (e is Dictionary):
		return
	if not _past.is_empty():
		if e.get("id") == _past_live and e.get("kind") != "running":
			e = _past
		else:
			_past = {}                     # the student stepped: back to the live explanation
	# the machine too: the encoding's "→ block" lines and the timing depend on it
	var key := [e.get("kind"), e.get("id"), detail, enc_open, Level.current, str(st.get("machine", "multicycle"))]
	if key == _key:
		return   # the same explanation: states arrive often while a Step over runs
	_key = key
	body.text = _build(e)
	body.scroll_to_line(0)


## G1-a: at Levels 3-4 this is the one place that says where the CPU is in
## the program (the toolbar keeps the run's totals): the step, as the
## walkthrough numbers it, and how far through it the cycles are.
static func counter(st: Dictionary) -> String:
	var pv = st.get("pipe")
	if pv is Dictionary and not (pv as Dictionary).is_empty():
		var e = pv.get("E")
		var ex := "Execute is empty"
		if e is Dictionary:
			ex = ("Execute: cycle %d of %d" % [int(e["k"]), int(e["cycles"])]) if bool(e["timed"]) else "Execute: not timed"
		return "pipeline cycle %d · %s" % [int(pv["cycle"]), ex]
	var n := int(st.get("steps", 0))
	if not st.get("in_insn", false):
		return "before step %d" % (n + 1) if not st.get("halted", false) else "finished after step %d" % n
	var k := int(st.get("cycle_index", 0))
	var total := int(st.get("insn_total", -1))
	if total < 0:
		return "step %d · %d datapath cycle%s done" % [n, k, "" if k == 1 else "s"]
	return "step %d · %d of %d datapath cycles done" % [n, k, total]


## The explanation as BBCode.
func _build(e: Dictionary) -> String:
	var dim := Palette.hex("dim")
	match str(e.get("kind")):
		"running":
			return "[color=%s]The program is running. Explanations pause while Run is on: press [b]Pause[/b] (or a Step button) and this panel explains where it stopped and what comes next.[/color]" % dim
		"pico":
			return "[color=%s]Explanations work in [b]Simulator[/b] mode, where you can step through the program. Switch the mode menu back to Simulator to use them.[/color]" % dim
	var t := ""
	var now = e.get("now")
	if now is Dictionary:
		t += _section("WHAT JUST HAPPENED", now)
		if now.has("pipe_stages") and _st.get("pipe") is Dictionary:
			var stx: Dictionary = PipelineView.stage_text(_st["pipe"])
			t += "• [color=%s][b]Decode + Execute[/b][/color]: %s\n• [color=%s][b]Fetch[/b][/color]: %s\n" % [
				Palette.hex("stage_e_text"), stx["E"], Palette.hex("stage_f"), stx["F"]]
		if now.has("fault"):
			t += "[color=%s]%s[/color]\n" % [Palette.hex("error"), _esc(str(now["fault"]))]
	var nxt = e.get("next")
	if nxt is Dictionary:
		t += ("\n" if t != "" else "") + _section("WHAT HAPPENS NEXT", nxt)
	return t


## One section: its heading, the instruction, the plain words, then (with
## More detail) the details up to the current level.
func _section(title: String, s: Dictionary) -> String:
	var t := "[color=%s][b]%s[/b][/color]" % [Palette.hex("accent"), title]
	var head := str(s.get("head", ""))
	if head != "":
		t += "   [color=%s][code]%s[/code][/color]" % [Palette.hex("cyan"), _esc(head)]
	t += "\n" + _esc(str(s.get("simple", ""))) + "\n"
	var goes := str(s.get("goes", ""))
	if goes != "" and s.get("goes") != null:
		t += "[b]Then:[/b] " + _esc(goes) + "\n"
	var why = s.get("why")
	if why != null and str(why) != "":
		t += "[b]Why:[/b] " + _esc(str(why)) + "\n"
	if detail:
		t += _more_detail(s)
	return t


## More detail: what changed → Encoding (its own fold) → Timing (the machine
## selected only).  The lines come from explain.py as [level, text] (or
## {level, text, kind, machine}); timing may also come as its own "timing".
func _more_detail(s: Dictionary) -> String:
	var machine := str(_st.get("machine", "multicycle"))
	var enc = s.get("encoding")
	var has_enc: bool = enc is Dictionary and Level.current >= 2
	var lines := ""
	var timing := []                       # [text]
	for d in s.get("detail", []):
		var e := _line(d)
		if e.is_empty() or int(e["level"]) > Level.current:
			continue
		var line := str(e["text"])
		if has_enc and line.begins_with("In memory this instruction"):
			continue                       # the Encoding fold says it, with the fields
		if e["kind"] == "timing":
			if e["machine"] == "" or e["machine"] == machine:
				timing.append(line)
			continue
		if line.begins_with("  • "):
			lines += "      • " + _esc(line.substr(4)) + "\n"
		else:
			lines += "  " + _esc(line) + "\n"
	var tm = s.get("timing")
	if tm is Dictionary:                   # {machine: text or [level, text]}
		tm = [tm.get(machine)] if tm.has(machine) else []
	if tm is Array:
		for d in tm:
			var e := _line(d)
			if not e.is_empty() and int(e["level"]) <= Level.current and (e["machine"] == "" or e["machine"] == machine):
				timing.append(str(e["text"]))
	var t := ""
	if lines != "":
		t += "[color=%s]%s[/color]" % [Palette.hex("muted"), lines]
	if has_enc:
		var dim := Palette.hex("dim")
		var fmt := "not an ARMv6-M instruction" if enc.get("undefined", false) else "[code]%s[/code]" % _esc(str(enc.get("format", "")))
		t += "[url=encoding][color=%s]%s[/color] [b]Encoding[/b][/url]: %s%s\n" % [
			Palette.hex("accent"), "▾" if enc_open else "▸", fmt,
			"" if enc_open else "   [color=%s][url=encoding]click to show its bits[/url][/color]" % dim]
		if enc_open:
			t += EncodingText.bbcode(enc, Level.current, machine == "m0plus", false)
	if not timing.is_empty():
		t += "[b]Timing[/b] [color=%s](%s)[/color]\n" % [Palette.hex("dim"),
			"the RP2040's 2-stage pipeline" if machine == "m0plus" else "the teaching datapath"]
		for line in timing:
			t += "[color=%s]  %s[/color]\n" % [Palette.hex("muted"), _esc(line)]
	return t


## One detail line as {level, text, kind ("" or "timing"), machine ("" for
## either)}, from [level, text], [level, text, kind] or a Dictionary.
## Lines about clock cycles are timing, for the machine they name.
static func _line(d: Variant) -> Dictionary:
	var lv := 1
	var text := ""
	var kind := ""
	var machine := ""
	if d is Array and d.size() >= 2:
		lv = int(d[0])
		text = str(d[1])
		if d.size() >= 3 and d[2] != null:
			kind = str(d[2])
	elif d is Dictionary:
		lv = int(d.get("level", 1))
		text = str(d.get("text", ""))
		kind = str(d.get("kind", "")) if d.get("kind") != null else ""
		machine = str(d.get("machine", "")) if d.get("machine") != null else ""
	elif d is String:
		text = d
	else:
		return {}
	if kind in ["multicycle", "m0plus"]:
		machine = kind
		kind = "timing"
	elif kind in ["cycles", "pipeline"]:
		machine = "m0plus" if kind == "pipeline" else ""
		kind = "timing"
	var timing_text := text.begins_with("On the teaching datapath") or text.begins_with("On the RP2040")
	if kind == "" and timing_text:
		kind = "timing"
	if kind == "timing" and machine == "":
		if text.contains("RP2040") or text.contains("pipeline"):
			machine = "m0plus"
		elif text.contains("teaching datapath") or text.contains("multi-cycle"):
			machine = "multicycle"
	return {"level": lv, "text": text, "kind": kind if kind == "timing" else "", "machine": machine}


static func _esc(s: String) -> String:
	return s.replace("[", "[lb]")
