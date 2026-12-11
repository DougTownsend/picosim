extends HBoxContainer
## Stage 5 T6 (decisions E2 and E5): the core tabs above the CPU diagram,
## "Core 0 ●  Core 1 ○", filled while the core runs, hollow while it is
## asleep (WFE, or parked before launch_core1) or finished.  The diagram,
## Registers and the cycle inspector follow the selected tab (main.gd
## _view_state).  Step always moves the shared clock: the diagram animates
## only the selected core's textbook states, and the other core moves by
## whole instructions.
##
## Shown at Levels 3-4 once the program has launched core 1 (the state's
## "dual" is not null).  Levels 1-2 get only the small badge (badge_text).

signal core_selected(n: int)

var current := 0
var _btns: Array[Button] = []
var _note: Label


func _ready() -> void:
	add_theme_constant_override("separation", 4)
	var group := ButtonGroup.new()
	for n in 2:
		var b := Button.new()
		b.toggle_mode = true
		b.button_group = group
		b.focus_mode = Control.FOCUS_NONE
		b.button_pressed = n == 0
		b.text = "Core %d ○" % n
		b.pressed.connect(_pick.bind(n))
		add_child(b)
		_btns.append(b)
	_note = Label.new()
	_note.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_note.clip_text = true
	add_child(_note)
	visible = false
	_apply_palette()
	Palette.changed.connect(_apply_palette)


func _apply_palette() -> void:
	for n in _btns.size():
		var col := Palette.c("core0" if n == 0 else "core1")
		for item in ["font_color", "font_pressed_color", "font_hover_color", "font_hover_pressed_color"]:
			_btns[n].add_theme_color_override(item, col)
	_note.add_theme_color_override("font_color", Palette.c("dim"))


func _pick(n: int) -> void:
	if n != current:
		current = n
		_show_note()
		core_selected.emit(n)


## Back to core 0 without a signal (a new program, or below Level 3).
func reset() -> void:
	current = 0
	if not _btns.is_empty():
		_btns[0].set_pressed_no_signal(true)
		_btns[1].set_pressed_no_signal(false)


## "●" while the core runs, "○" while it sleeps, waits to be launched or has finished.
static func symbol(c: Dictionary) -> String:
	return "●" if bool(c.get("running", false)) else "○"


## What the core is doing, in a few words.
static func status_word(c: Dictionary) -> String:
	if bool(c.get("halted", false)):
		return "finished" if int(c.get("core", 0)) == 0 else "stopped"
	if bool(c.get("stopped", false)):
		return "stopped (core 0's main returned)"
	if bool(c.get("parked", false)):
		return "asleep (not launched)"
	if bool(c.get("sleeping", false)):
		return "asleep (WFE)"
	return "running"


## Levels 1-2: "Core 1: asleep" / "Core 1: running", or "" while the
## program has not used core 1.
static func badge_text(st: Dictionary) -> String:
	var d = st.get("dual")
	if not d is Dictionary or not (d.get("cores") is Array) or (d["cores"] as Array).size() < 2:
		return ""
	var c: Dictionary = d["cores"][1]
	return "Core 1: %s" % ("running" if bool(c.get("running", false)) else
		"stopped" if bool(c.get("halted", false)) or bool(c.get("stopped", false)) else "asleep")


func update_state(st: Dictionary) -> void:
	var d = st.get("dual")
	var on: bool = d is Dictionary and d.get("cores") is Array and Level.at_least(3)
	visible = on
	if not on:
		return
	for n in 2:
		var c: Dictionary = d["cores"][n]
		var text := "Core %d %s" % [n, symbol(c)]
		if _btns[n].text != text:   # every Run frame: change the buttons only when they differ
			_btns[n].text = text
		var tip := "Core %d: %s\nPC %s · %d instructions" % [n, status_word(c), Backend.hex32(int(c.get("pc", 0))), int(c.get("steps", 0))]
		if c.get("bus_wait_cycles") != null:
			tip += "\nWaited %d cycles for the bus (the other core was using the same memory)" % int(c["bus_wait_cycles"])
		tip += "\nClick to show this core in the diagram and Registers."
		if _btns[n].tooltip_text != tip:
			_btns[n].tooltip_text = tip
	_show_note()


func _show_note() -> void:
	# E5 (reworded 2026-12-06): core 0 is the one shown cycle by cycle;
	# core 1 always moves by whole instructions, whichever tab is picked
	var t := "  core 1 moves by whole instructions"
	if current == 1:
		t += " · Explain and Walkthrough follow core 0"
	if _note.text != t:
		_note.text = t
	_note.tooltip_text = "Both cores share one clock. Step moves that clock. Core 0 is shown cycle by cycle; core 1's instructions happen whole when the clock passes them. The Core 1 tab shows core 1's registers and datapath values; Explain and the Walkthrough stay with core 0."
