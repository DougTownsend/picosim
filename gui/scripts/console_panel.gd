extends PanelContainer
## Serial text I/O.  In Simulator mode output comes from putchar and input
## feeds getchar; in Pico mode both go over the board's USB serial port.
## Click the output area and type to send keystrokes immediately, or use
## the line box below (Enter sends the line followed by a carriage return).

const HelpButton := preload("res://scripts/help_button.gd")

## Palette key for each output source; text keeps its source so it can be
## recolored when the color scheme changes.
const SOURCE_KEYS := {"system": "dim", "pico": "serial", "sim": "text"}

var title: Label
var status: Label
var out: RichTextLabel
var line_edit: LineEdit
var _last_cr := false
var _segs: Array = []   # [palette key, text, core] runs of everything shown, for rubout
## Stage 5 T6 (decision E7): one console for both cores, as on a Pico; at
## Levels 3-4 a dim 0 / 1 in the margin says which core printed each line
## (core -1: not printed by a core, e.g. system notes).  It can be turned off.
var marks_box: CheckBox
var _dual := false        # the program has launched core 1 (state "dual")
var _bol := true          # the next character shown starts a line
var _shown := 0          # characters in _segs (trimmed past MAX_SHOWN, see _trim)
const MAX_SHOWN := 200000
const KEEP_SHOWN := 150000
var font: Font
var _status_is_note := false   # a plain note (the Pico's port), not a warning
## G3-a: until a program prints or waits for a key, the console is one line
## (main.gd decides when it opens; a click on the strip opens it too).
signal opened                      # the student clicked the folded strip
var folded := false
var body: VBoxContainer
var strip: Button


func _ready() -> void:
	font = Backend.mono_font()

	strip = Button.new()
	strip.flat = true
	strip.alignment = HORIZONTAL_ALIGNMENT_LEFT
	strip.text = "▸ Serial console · nothing printed yet"
	strip.tooltip_text = "Show the serial console. It opens by itself when your program prints or waits for a key."
	strip.focus_mode = Control.FOCUS_NONE
	strip.mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND
	strip.visible = false
	strip.pressed.connect(func(): set_folded(false); opened.emit())
	add_child(strip)
	var v := VBoxContainer.new()
	body = v
	add_child(v)
	# The title is never clipped, so its width (with Clear and "?") is the
	# least the box can shrink to.  The status gets a line of its own that
	# wraps, so a narrow box can't squeeze it out of sight.
	var head := HBoxContainer.new()
	v.add_child(head)
	title = Label.new()
	title.text = "USB Serial — Simulator"
	title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	title.add_theme_font_size_override("font_size", 15)
	head.add_child(title)
	var clear := Button.new()
	clear.text = "Clear"
	clear.tooltip_text = "Empty the console (your program keeps running)"
	clear.focus_mode = Control.FOCUS_NONE
	clear.pressed.connect(func(): out.clear(); _segs.clear(); _shown = 0; _bol = true)
	marks_box = CheckBox.new()
	marks_box.text = "core 0/1"
	marks_box.button_pressed = true
	marks_box.focus_mode = Control.FOCUS_NONE
	marks_box.tooltip_text = "Show which core printed each line: a dim 0 or 1 in the margin.\nBoth cores share this one console, as on a real Pico."
	marks_box.visible = false
	marks_box.toggled.connect(func(_on): _redraw())
	head.add_child(marks_box)
	head.add_child(clear)
	head.add_child(HelpButton.new("serial", "Serial console"))

	status = Label.new()
	status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	status.visible = false
	v.add_child(status)

	out = RichTextLabel.new()
	out.size_flags_vertical = Control.SIZE_EXPAND_FILL
	out.custom_minimum_size.y = 90
	out.scroll_following = true
	out.selection_enabled = true
	out.focus_mode = Control.FOCUS_ALL
	out.add_theme_font_override("normal_font", font)
	out.add_theme_font_size_override("normal_font_size", 14)
	out.tooltip_text = "Click here and type: each key is sent immediately"
	out.gui_input.connect(_on_out_input)
	v.add_child(out)

	var row := HBoxContainer.new()
	v.add_child(row)
	line_edit = LineEdit.new()
	line_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	line_edit.placeholder_text = "Type a line, then press Enter"
	line_edit.tooltip_text = "Type a whole line here and press Enter to send it to your program\n(or click the output above and type: each key is sent at once)"
	line_edit.add_theme_font_override("font", font)
	line_edit.text_submitted.connect(_on_line)
	row.add_child(line_edit)

	Backend.console_output.connect(_on_output)
	Backend.console_reset.connect(_on_reset)
	Level.changed.connect(_show_marks_box)
	_apply_palette()
	Palette.changed.connect(_apply_palette)
	_fit_placeholder()


## The input box is always wide enough to show its whole hint.
func _fit_placeholder() -> void:
	var f := line_edit.get_theme_font("font")
	var fs := line_edit.get_theme_font_size("font_size")
	var sb := line_edit.get_theme_stylebox("normal")
	line_edit.custom_minimum_size.x = ceilf(f.get_string_size(line_edit.placeholder_text,
		HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x + sb.get_minimum_size().x + 4)


## Text grows only as far as the box has room for it (main.gd's text
## scaling asks for this), so dragging the box smaller shrinks the text
## back instead of covering it.
var _scale := 1.0

func max_text_scale() -> float:
	var base := get_combined_minimum_size() / _scale
	if base.x <= 0 or base.y <= 0:
		return 1.0
	return minf(size.x / base.x, size.y / base.y)


func _on_text_scale(s: float) -> void:
	_scale = s
	_fit_placeholder()


func _apply_palette() -> void:
	var sb := Palette.panel_box("panel", 6, 8)
	sb.content_margin_top = 6
	add_theme_stylebox_override("panel", sb)
	status.add_theme_color_override("font_color", Palette.c("dim" if _status_is_note else "changed"))
	var osb := StyleBoxFlat.new()
	osb.bg_color = Palette.c("surface")
	osb.set_corner_radius_all(4)
	osb.content_margin_left = 6
	osb.content_margin_top = 4
	if Palette.is_light():
		osb.border_color = Palette.c("edge")
		osb.set_border_width_all(1)
	out.add_theme_stylebox_override("normal", osb)
	var fsb := osb.duplicate()
	fsb.border_color = Palette.c("focus")
	fsb.set_border_width_all(1)
	out.add_theme_stylebox_override("focus", fsb)
	_redraw()


func set_compact(on: bool) -> void:
	out.custom_minimum_size.y = 60 if on else 90


## One line (the strip) or the whole console.  The caller lays the panel out
## again: a folded console should not take the room of an open one.
func set_folded(on: bool) -> void:
	if on == folded:
		return
	folded = on
	strip.visible = on
	body.visible = not on


func append_system(text: String) -> void:
	_append(text, "dim")


func _on_output(text: String, source: String) -> void:
	_append(text, SOURCE_KEYS.get(source, "text"), Backend.console_core if source == "sim" else -1)


## The core marks are drawn: Levels 3-4, a program using core 1, box ticked.
func marks_on() -> bool:
	return _dual and Level.at_least(3) and marks_box.button_pressed


func _show_marks_box() -> void:
	var want := _dual and Level.at_least(3)
	if marks_box.visible != want:
		marks_box.visible = want
		_redraw()


## Step back rewound the program: show only what it had printed by then.
func _on_reset(note: String, text: String) -> void:
	_segs.clear()
	_shown = 0
	_last_cr = false
	_bol = true
	out.clear()
	_append(note, "dim")
	_append(text, "text")


func _append(text: String, key: String, core := -1) -> void:
	# Normalise line endings: \r\n and lone \r both become a newline.
	# Backspace / DEL erase the previous character on the current line, as a
	# terminal does (so an echoed "\b" or "\b \b" deletes what was typed).
	var clean := ""
	var rubbed := false
	if not (text.contains("\b") or text.contains("\u007f") or text.contains("\r")) and not (_last_cr and text.begins_with("\n")):
		clean = text                    # the usual case: nothing to interpret, no per-character work
		_last_cr = false
		text = ""
	for ch in text:
		if ch == "\b" or ch == "\u007f":
			_last_cr = false
			if clean != "" and not clean.ends_with("\n"):
				clean = clean.left(-1)
			elif clean == "" and _rubout():
				rubbed = true
			continue
		if ch == "\r":
			clean += "\n"
			_last_cr = true
			continue
		if ch == "\n" and _last_cr:
			_last_cr = false
			continue
		_last_cr = false
		clean += ch
	if clean != "":
		if not _segs.is_empty() and _segs[-1][0] == key and _segs[-1][2] == core:
			_segs[-1][1] += clean
		else:
			_segs.append([key, clean, core])
	_shown += clean.length()
	if _shown > MAX_SHOWN:
		_trim()
	elif rubbed:
		_redraw()
	elif clean != "":
		_put(clean, key, core)


## Shows `text`, with a core mark at the start of each line when marks_on().
func _put(text: String, key: String, core: int) -> void:
	if text == "":
		return
	if core < 0 or not marks_on():
		out.push_color(Palette.c(key))
		out.add_text(text)
		out.pop()
		_bol = text.ends_with("\n")
		return
	var mark := Palette.c("core0" if core == 0 else "core1")
	mark.a = 0.55
	var lines := text.split("\n")
	for i in lines.size():
		if i > 0:
			out.add_text("\n")
			_bol = true
		var ln: String = lines[i]
		if ln == "":
			continue
		if _bol:
			out.push_color(mark)
			out.add_text("%d " % core)
			out.pop()
		out.push_color(Palette.c(key))
		out.add_text(ln)
		out.pop()
		_bol = false


## A program that prints for a long time would make the log (and every
## redraw) grow for ever: keep the last KEEP_SHOWN characters, redrawn once.
func _trim() -> void:
	var drop := _shown - KEEP_SHOWN
	while drop > 0 and not _segs.is_empty():
		var n: int = _segs[0][1].length()
		if n <= drop:
			_segs.pop_front()
			drop -= n
		else:
			_segs[0][1] = _segs[0][1].substr(drop)
			drop = 0
	if _segs.is_empty() or not _segs[0][1].begins_with("[earlier output removed"):
		_segs.push_front(["dim", "[earlier output removed to keep the console fast]\n", -1])
	_shown = 0
	for seg in _segs:
		_shown += seg[1].length()
	_redraw()


## Removes the last character already shown, unless it ends a line.
func _rubout() -> bool:
	while not _segs.is_empty() and _segs[-1][1] == "":
		_segs.pop_back()
	if _segs.is_empty() or _segs[-1][1].ends_with("\n"):
		return false
	_segs[-1][1] = _segs[-1][1].left(-1)
	_shown -= 1
	return true


func _redraw() -> void:
	out.clear()
	_bol = true
	for seg in _segs:
		_put(seg[1], seg[0], seg[2])


func _send(text: String) -> void:
	Backend.send("console_input", {"text": text})


func _on_line(text: String) -> void:
	_send(text + "\r")
	line_edit.clear()


func _on_out_input(event: InputEvent) -> void:
	var k := event as InputEventKey
	if k == null or not k.pressed:
		return
	if k.is_command_or_control_pressed() and k.keycode == KEY_C:
		return     # let copy through
	if k.keycode in [KEY_F5, KEY_F10, KEY_F11]:
		return
	var text := ""
	match k.keycode:
		KEY_ENTER, KEY_KP_ENTER: text = "\r"
		KEY_BACKSPACE: text = "\b"
		KEY_TAB: text = "\t"
		KEY_ESCAPE: text = "\u001b"
		_:
			if k.unicode > 0 and k.unicode < 256:
				text = char(k.unicode)
	if text != "":
		_send(text)
		out.accept_event()


func update_state(st: Dictionary) -> void:
	var dual: bool = st.get("dual") != null
	if dual != _dual:
		_dual = dual
		_show_marks_box()
	var mode: String = st.get("mode", "sim")
	var text := ""
	var note := false
	if mode == "pico":
		var port = st.get("serial")
		title.text = "USB Serial — Pico"
		text = ("Port " + str(port).get_file()) if port != null else "Not connected"
		note = true
	else:
		title.text = "USB Serial — Simulator"
		if st.get("waiting_input", false):
			text = "⌨ program is waiting for input (getchar)"
		elif st.get("fault") != null:
			text = "CPU fault — program stopped"
		elif st.get("halted", false):
			text = "program finished"
	if text != status.text or note != _status_is_note:
		status.text = text
		status.visible = text != ""
		_status_is_note = note
		status.add_theme_color_override("font_color", Palette.c("dim" if note else "changed"))
