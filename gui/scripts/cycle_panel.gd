extends PanelContainer
## Cycle inspector: lists the clock cycles of the current instruction and
## shows the selected one as data (its register transfers, the control
## signals and which state changes); Explain this step tells it in words
## (G1-a: clicking an earlier cycle asks the server to explain that one).

const HelpButton := preload("res://scripts/help_button.gd")

signal cycle_selected(info: Dictionary)

## EXCEPTION is not one of the instruction cycle's six phases: exception
## entry and return (Stage 4) run as cycles of their own, and its chip shows
## only while the cycles listed include one.
const PHASES := ["FETCH", "DECODE", "EVALUATE ADDRESS", "FETCH OPERANDS", "EXECUTE", "STORE RESULT", "EXCEPTION"]
const StateInfo := preload("res://scripts/state_info.gd")
## Palette key for each phase's color.
const PHASE_KEYS := {
	"FETCH": "accent", "DECODE": "purple", "EVALUATE ADDRESS": "yellow",
	"FETCH OPERANDS": "cyan", "EXECUTE": "stage_e_text", "STORE RESULT": "store",   # Execute as on the pipeline
	"EXCEPTION": "sel",
}

var insn_label: Label
var progress_label: Label
var phase_row: HBoxContainer
var phase_chips := {}
var list: ItemList
var state_label: Label
var desc: RichTextLabel
var signals_text: RichTextLabel
var changes_text: RichTextLabel
var btn_prev: Button
var btn_next: Button

var history: Array = []
var selected := -1
var follow_latest := true
var asm := {}
var font: Font
var _dim_labels: Array[Label] = []
var _key = null               # what the list and the details were last built from
var _st := {}                 # the latest state as the selected core tab sees it
var _core1 := false           # showing core 1, which has no cycle history


func _ready() -> void:
	font = Backend.mono_font()
	# while hidden (below level 3, or on the pipeline) nothing is rebuilt;
	# showing the panel catches up with the latest state
	visibility_changed.connect(func(): if is_visible_in_tree(): update_state(_latest()))

	var cols := HBoxContainer.new()
	cols.add_theme_constant_override("separation", 14)
	add_child(cols)
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 6)
	v.custom_minimum_size.x = 330
	cols.add_child(v)
	var v2 := VBoxContainer.new()
	v2.add_theme_constant_override("separation", 6)
	v2.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cols.add_child(v2)

	var t := Label.new()
	t.text = "Cycle by cycle"
	t.add_theme_font_size_override("font_size", 15)
	var th := HBoxContainer.new()
	v.add_child(th)
	t.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	th.add_child(t)
	th.add_child(HelpButton.new("cycles", "Cycle by cycle"))
	insn_label = Label.new()
	insn_label.add_theme_font_override("font", font)
	insn_label.add_theme_font_size_override("font_size", 14)
	insn_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	v.add_child(insn_label)
	progress_label = Label.new()
	progress_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	progress_label.add_theme_font_size_override("font_size", 14)
	_dim_labels.append(progress_label)
	v.add_child(progress_label)

	phase_row = HBoxContainer.new()
	phase_row.add_theme_constant_override("separation", 3)
	v.add_child(phase_row)
	for p in PHASES:
		var chip := Label.new()
		chip.text = {"FETCH": "F", "DECODE": "D", "EVALUATE ADDRESS": "EA",
			"FETCH OPERANDS": "FO", "EXECUTE": "EX", "STORE RESULT": "SR", "EXCEPTION": "EXC"}[p]
		chip.tooltip_text = p
		chip.mouse_filter = Control.MOUSE_FILTER_PASS
		chip.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		chip.custom_minimum_size = Vector2(40, 22)
		chip.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		var csb := StyleBoxFlat.new()
		csb.set_corner_radius_all(4)
		chip.add_theme_stylebox_override("normal", csb)
		phase_row.add_child(chip)
		phase_chips[p] = chip
	phase_chips["EXCEPTION"].visible = false

	list = ItemList.new()
	list.tooltip_text = "This instruction's clock cycles so far, numbered from 0: click one to see it on the diagram"
	list.custom_minimum_size.y = 110
	list.size_flags_vertical = Control.SIZE_EXPAND_FILL
	list.size_flags_stretch_ratio = 0.8
	list.add_theme_font_override("font", font)
	list.add_theme_font_size_override("font_size", 13)
	list.item_selected.connect(_on_item_selected)
	v.add_child(list)

	var nav := HBoxContainer.new()
	v.add_child(nav)
	btn_prev = Button.new()
	btn_prev.text = "◀ Prev"
	btn_prev.tooltip_text = "Look at the previous clock cycle of this instruction again"
	btn_prev.focus_mode = Control.FOCUS_NONE
	btn_prev.pressed.connect(_prev)
	nav.add_child(btn_prev)
	btn_next = Button.new()
	btn_next.text = "Next ▶"
	btn_next.focus_mode = Control.FOCUS_NONE
	btn_next.tooltip_text = "Show the next cycle (clocks the CPU when you are at the latest cycle)"
	btn_next.pressed.connect(_next)
	btn_next.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	nav.add_child(btn_next)

	state_label = Label.new()
	state_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	state_label.add_theme_font_override("font", font)
	state_label.add_theme_font_size_override("font_size", 17)
	v2.add_child(state_label)
	desc = _rich(v2, 44)
	_heading(v2, "Control signals asserted")
	signals_text = _rich(v2, 48)
	_heading(v2, "What changes at the clock edge that ends this cycle")
	changes_text = _rich(v2, 60)
	changes_text.size_flags_vertical = Control.SIZE_EXPAND_FILL

	Backend.program_loaded.connect(_on_program)
	_apply_palette()
	Palette.changed.connect(_apply_palette)


func _apply_palette() -> void:
	_key = null
	var sb := Palette.panel_box("panel", 6, 8)
	sb.content_margin_left = 10
	sb.content_margin_right = 10
	add_theme_stylebox_override("panel", sb)
	for l in _dim_labels:
		l.add_theme_color_override("font_color", Palette.c("dim"))
	if _latest().get("loaded", false):
		update_state(_latest())
	else:
		_show_selected()


func _phase_col(ph: String) -> Color:
	return Palette.c(PHASE_KEYS[ph]) if PHASE_KEYS.has(ph) else Palette.c("text")


func _heading(parent: Control, text: String) -> void:
	var l := Label.new()
	l.text = text
	_dim_labels.append(l)
	l.add_theme_font_size_override("font_size", 13)
	l.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	parent.add_child(l)


func _rich(parent: Control, min_h: int) -> RichTextLabel:
	var r := RichTextLabel.new()
	r.bbcode_enabled = true
	# Fixed height (scrolls if needed) so changing text never resizes the panes.
	r.fit_content = false
	r.scroll_active = true
	r.custom_minimum_size.y = min_h
	r.add_theme_font_override("mono_font", font)
	r.add_theme_font_size_override("normal_font_size", 14)
	r.add_theme_font_size_override("mono_font_size", 14)
	r.selection_enabled = true
	parent.add_child(r)
	return r


func _on_program(prog: Dictionary) -> void:
	_key = null
	asm.clear()
	for row in prog["listing"]:
		asm[int(row["addr"])] = str(row["text"]).strip_edges()
	history = []
	selected = -1


func _asm_at(a: int) -> String:
	return asm.get(a, "???")


## The latest state main.gd gave us (the selected core tab's view, see
## main.gd's _view_state), or the backend's before the first one.
func _latest() -> Dictionary:
	return _st if not _st.is_empty() else Backend.state


func update_state(st: Dictionary) -> void:
	_st = st
	if not st.get("loaded", false) or not is_visible_in_tree():
		return
	_core1 = int(st.get("view_core", 0)) == 1
	var key := [st["history"], st["insn_total"], st["in_insn"], st["pc"], st.get("fault"), _core1]
	if key == _key:
		return   # a Run frame in which this instruction's cycles did not change
	_key = key
	# G1-a: a step (a new cycle, or a new instruction) brings the inspector,
	# the diagram and Explain back to the newest cycle together
	if st["history"].size() != history.size() or (history.size() > 0 and st["history"].size() > 0 \
			and int(st["history"][0]["insn_addr"]) != int(history[0]["insn_addr"])):
		follow_latest = true
	history = st["history"]
	var total := int(st["insn_total"])
	if history.size() > 0:
		total = int(history[-1]["total"])
	list.clear()
	for i in history.size():
		var h: Dictionary = history[i]
		var row := list.add_item("%2d  %-16s %s" % [i, h["state"], h["phase"]])
		list.set_item_tooltip(row, StateInfo.tooltip(str(h["state"])))
		list.set_item_custom_fg_color(i, _phase_col(h["phase"]))
	if st["in_insn"] and total > history.size():
		for i in range(history.size(), total):
			var idx := list.add_item("%2d  %s" % [i, "(next)" if i == history.size() else "…"])
			list.set_item_custom_fg_color(idx, Palette.c("dim"))
			list.set_item_selectable(idx, false)
	elif not st["in_insn"] and not _core1:
		var idx := list.add_item(" 0  (next)           FETCH")
		list.set_item_custom_fg_color(idx, Palette.c("dim"))
		list.set_item_selectable(idx, false)

	if follow_latest or selected >= history.size():
		selected = history.size() - 1

	if history.size() > 0:
		var a := int(history[0]["insn_addr"])
		insn_label.text = "%08X:  %s" % [a, _asm_at(a)]
		_progress()
	else:
		var pc := int(st["pc"])
		# outside the program (core 1's boot ROM loop): the server's own text
		var text := _asm_at(pc) if asm.has(pc) or int(st.get("insn_addr", -1)) != pc else str(st.get("insn_text", "???"))
		insn_label.text = "%08X:  %s" % [pc, text]
		progress_label.text = "not started: press Step cycle, key C (F11)"
		if _core1:
			progress_label.text = "core 1 runs whole instructions (no cycles to show)"
		if st.get("fault") != null:
			progress_label.text = "CPU fault: see the console"
	_show_selected()


## G1-a: Explain's header counts the cycles; here only a look back (or the
## end of the instruction) is said.
func _progress() -> void:
	if history.is_empty():
		return
	var t := ""
	if selected < history.size() - 1:
		t = "looking back at cycle %d: Explain tells it" % selected
	elif not _st.get("in_insn", false):
		t = "finished · next instruction at %08X" % int(_st.get("pc", 0))
		if _st.get("fault") != null:
			t = "CPU fault in cycle %d: see the console" % history.size()
	progress_label.text = t


func _on_item_selected(i: int) -> void:
	if i < history.size():
		selected = i
		follow_latest = selected == history.size() - 1
		_show_selected()


func _prev() -> void:
	if selected > 0:
		selected -= 1
		follow_latest = false
		_show_selected()


func _next() -> void:
	if selected < history.size() - 1:
		selected += 1
		follow_latest = selected == history.size() - 1
		_show_selected()
	else:
		follow_latest = true
		Backend.send("step_cycle")


func _show_selected() -> void:
	btn_prev.disabled = selected <= 0
	phase_chips["EXCEPTION"].visible = history.any(func(h): return str(h.get("phase", "")) == "EXCEPTION")
	for p in phase_chips:
		var chip: Label = phase_chips[p]
		var csb: StyleBoxFlat = chip.get_theme_stylebox("normal")
		csb.bg_color = Palette.c("panel_alt")
		chip.add_theme_color_override("font_color", Palette.c("dim"))
	if selected < 0 or selected >= history.size():
		state_label.text = ""
		desc.text = "[color=%s]%s[/color]" % [Palette.hex("dim"),
				"Core 1 has no cycle-by-cycle view: it runs whole instructions. The Core 0 tab shows each cycle." if _core1
				else "No cycle executed yet for this instruction."]
		signals_text.text = ""
		changes_text.text = ""
		cycle_selected.emit({})
		return
	list.select(selected)
	_progress()
	var h: Dictionary = history[selected]
	var ph: String = h["phase"]
	if phase_chips.has(ph):
		var chip: Label = phase_chips[ph]
		var csb: StyleBoxFlat = chip.get_theme_stylebox("normal")
		csb.bg_color = _phase_col(ph) if Palette.is_light() else _phase_col(ph).darkened(0.35)
		chip.add_theme_color_override("font_color", Color.WHITE)
	state_label.text = "%d · %s" % [selected, h["state"]]
	state_label.add_theme_color_override("font_color", _phase_col(ph))
	var dim := Palette.hex("dim")
	# G1-a: the words are Explain's; here the register transfers, as data
	var d := "[code]%s[/code]" % _esc(str(h["desc"]).replace("<-", "←"))
	if h["bus"] != null:
		d += "\n[color=%s]Bus carries[/color] [code]%s[/code]" % [dim, Backend.hex32(h["bus"])]
	desc.text = d

	var sigs := ""
	for s in h["signals"]:
		sigs += "[bgcolor=%s] [code]%s[/code] [/bgcolor]  " % [Palette.hex("sig_bg"), _esc(s)]
	signals_text.text = sigs if sigs != "" else "[color=%s](none — the FSM only decodes)[/color]" % dim

	var ch := ""
	for c in h["changes"]:
		var kind: String = c["kind"]
		var nm: String = c["name"]
		var o := int(c["old"])
		var n := int(c["new"])
		var line := ""
		match kind:
			"flag":
				line = "flag [b]%s[/b]: %d → %d" % [nm, o, n]
			"mem":
				var w := int(c["width"])
				line = "memory %s (%d byte%s): %s → [b]%s[/b]" % [nm, w, "" if w == 1 else "s",
					_hexw(o, w), _hexw(n, w)]
			"io":
				line = "I/O write %s ← [b]%s[/b]" % [nm, Backend.hex32(n)]
			"datapath":
				line = "[color=%s]%s[/color]: %s → [b]%s[/b]" % [Palette.hex("muted"), nm, _hexn(nm, o), _hexn(nm, n)]
			_:
				line = "register [b]%s[/b]: %s → [b]%s[/b]" % [nm, Backend.hex32(o), Backend.hex32(n)]
				if nm == "PC" and h["phase"] != "FETCH":
					line += "  [color=%s](control transfer)[/color]" % Palette.hex("red")
		ch += "• " + line + "\n"
	if h["branch"] != null:
		ch += "• [b]%s[/b]\n" % ("branch taken" if h["branch"] else "branch not taken — PC stays sequential")
	changes_text.text = ch if ch != "" else "[color=%s](no architectural or datapath state changed)[/color]" % dim
	cycle_selected.emit(h)


func _hexw(v: int, w: int) -> String:
	return ("0x%0" + str(w * 2) + "X") % v


func _hexn(nm: String, v: int) -> String:
	return Backend.hex16(v) if nm.begins_with("IR") else Backend.hex32(v)


func _esc(s: String) -> String:
	return s.replace("[", "[lb]").replace("<-", "←")
