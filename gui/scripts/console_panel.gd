extends PanelContainer
## Serial text I/O.  In Simulator mode output comes from putchar and input
## feeds getchar; in Pico mode both go over the board's USB serial port.
## Click the output area and type to send keystrokes immediately, or use
## the line box below (Enter sends the line followed by a carriage return).

const HelpButton := preload("res://scripts/help_button.gd")

## Palette key for each output source; text keeps its source so it can be
## recoloured when the colour scheme changes.
const SOURCE_KEYS := {"system": "dim", "pico": "serial", "sim": "text"}

var title: Label
var status: Label
var out: RichTextLabel
var line_edit: LineEdit
var _last_cr := false
var _segs: Array = []   # [palette key, text] runs of everything shown, for rubout
var _shown := 0          # characters in _segs (trimmed past MAX_SHOWN, see _trim)
const MAX_SHOWN := 200000
const KEEP_SHOWN := 150000
var font: Font
var _status_is_note := false   # a plain note (the Pico's port), not a warning


func _ready() -> void:
	font = Backend.mono_font()

	var v := VBoxContainer.new()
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
	clear.pressed.connect(func(): out.clear(); _segs.clear(); _shown = 0)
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


func append_system(text: String) -> void:
	_append(text, "dim")


func _on_output(text: String, source: String) -> void:
	_append(text, SOURCE_KEYS.get(source, "text"))


## Step back rewound the program: show only what it had printed by then.
func _on_reset(note: String, text: String) -> void:
	_segs.clear()
	_shown = 0
	_last_cr = false
	out.clear()
	_append(note, "dim")
	_append(text, "text")


func _append(text: String, key: String) -> void:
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
		if not _segs.is_empty() and _segs[-1][0] == key:
			_segs[-1][1] += clean
		else:
			_segs.append([key, clean])
	_shown += clean.length()
	if _shown > MAX_SHOWN:
		_trim()
	elif rubbed:
		_redraw()
	elif clean != "":
		out.push_color(Palette.c(key))
		out.add_text(clean)
		out.pop()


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
		_segs.push_front(["dim", "[earlier output removed to keep the console fast]\n"])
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
	for seg in _segs:
		out.push_color(Palette.c(seg[0]))
		out.add_text(seg[1])
		out.pop()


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
