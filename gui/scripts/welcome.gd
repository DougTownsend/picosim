extends CenterContainer
## Start page shown in place of the panels while no program is loaded: what
## picosim is, the bundled examples, "Open your own .s or .c file…" and a link to
## the guide.  main.gd shows it and wires the signals.
##
## examples() reads examples/*.s and examples/c/*.c next to the gui folder; each file starts with
## "@ Title:", "@ About:", "@ Level:" and "@ Topics:" lines (the guide
## pages it goes with: "@ Topics: Flags and branches; Instructions"; each
## opens its page when clicked).  The toolbar's Examples menu
## uses the same list.  Each example has two buttons: its title runs the
## example as it is (nothing to set up, no editor; the original is never
## changed), and Edit my copy saves the student's own copy in copies_dir()
## and opens it in a text editor.  main.gd does both (example_requested),
## raising the level first if the example needs it.
##
## Everything here works from the keyboard: Tab and Shift+Tab move through
## the buttons (the one with focus has a ring), Enter or Space presses it.

signal open_file_requested
signal guide_requested
## A topic under an example: open the guide at that page (a guide.gd topic id).
signal topic_requested(id: String)
## An example's button: run it as it is, or (edit) edit the student's copy.
signal example_requested(example: Dictionary, edit: bool)

const SETTINGS := "user://settings.cfg"

var _card: PanelContainer
var _box: VBoxContainer
var _first: Button                 # gets the keyboard focus when the page is shown


## The guide pages an example's "@ Topics:" line may name: page title ->
## guide.gd topic id.  Clicking a topic on the welcome page opens that page.
## tests/gui/edu_flows.gd checks every title here against the guide.
const TOPICS := {
	"Writing programs": "programs",
	"Hex, binary and ASCII": "numbers",
	"Instructions": "instructions",
	"Flags and branches": "branches",
	"Memory and addresses": "memmap",
	"Loads and stores": "loadstore",
	"The stack and functions": "stack",
	"GPIO: controlling pins": "gpio",
	"Interrupts, timers and UART": "interrupts",
	"Registers": "registers",
	"Serial console": "serial",
	"Building blocks": "blocks",
	"Datapath diagram": "diagram",
	"Cycle by cycle": "cycles",
	"Other instructions": "kinds",
	"Performance formulas": "perfmath",
	"Two cores": "cores",
	"Starting core 1": "launch",
	"FIFOs": "fifos",
	"Spinlocks and races": "spinlocks",
	"When cores share memory": "sharing",
	"C and the compiler": "cview",
}


## [{path, title, about, level, topics, c}] for every examples/*.s, then
## every examples/c/*.c (c: true), each in file-name order.  topics are the
## guide pages the example goes with, from its "@ Topics: Flags and
## branches; Instructions" line (the titles of guide.gd pages, separated by
## ";"); [] when it has none.  A C example's header lines start "// @".
static func examples() -> Array:
	var dir := ProjectSettings.globalize_path("res://").path_join("../examples").simplify_path()
	var out := []
	for sub in [["", ".s"], ["c", ".c"]]:
		var d := dir.path_join(sub[0]) if sub[0] != "" else dir
		var names := Array(DirAccess.get_files_at(d)).filter(func(f): return f.ends_with(sub[1]))
		names.sort()
		for f in names:
			out.append(_read_example(d.path_join(f), sub[1] == ".c"))
	return out


static func _read_example(path: String, c: bool) -> Dictionary:
	var e := {"path": path, "title": path.get_file().get_basename(), "about": "", "level": 1, "topics": [], "c": c}
	var fh := FileAccess.open(path, FileAccess.READ)
	while fh and not fh.eof_reached():
		var line := fh.get_line().strip_edges()
		if c:
			if not line.begins_with("//"):
				break
			line = line.substr(2).strip_edges()
		if not line.begins_with("@"):
			break
		for key in ["Title", "About", "Level", "Topics"]:
			var tag := "@ %s:" % key
			if line.begins_with(tag):
				var val := line.substr(tag.length()).strip_edges()
				if key == "Topics":
					e["topics"] = parse_topics(val)
				else:
					e[key.to_lower()] = int(val) if key == "Level" else val
	return e


## "Flags and branches; Instructions" -> ["Flags and branches", "Instructions"].
static func parse_topics(text: String) -> Array:
	var out := []
	for part in text.split(";"):
		if part.strip_edges() != "":
			out.append(part.strip_edges())
	return out


## The guide page id for a topic title ("Flags and branches" -> "branches"), or "".
static func topic_id(title: String) -> String:
	return str(TOPICS.get(title, ""))


## The example's first topic: the guide page it mostly teaches, or "".
static func topic_tag(e: Dictionary) -> String:
	var t: Array = e.get("topics", [])
	return "" if t.is_empty() else str(t[0])


## "Guide pages: Flags and branches, Instructions", or "" for no topics.
static func topic_tip(e: Dictionary) -> String:
	var t: Array = e.get("topics", [])
	if t.is_empty():
		return ""
	return "Guide page%s: %s" % ["s" if t.size() > 1 else "", ", ".join(PackedStringArray(t))]


## The example with this file name, or {}.
static func example_named(file: String) -> Dictionary:
	for e in examples():
		if str(e["path"]).get_file() == file:
			return e
	return {}


## Where the students' copies of the examples go: Documents/picosim, or a
## folder the student picked when that could not be written (saved in
## settings.cfg), or PICOSIM_COPIES_DIR (a classroom's shared setup, tests).
static func copies_dir() -> String:
	var env := OS.get_environment("PICOSIM_COPIES_DIR")
	if env != "":
		return env
	var cfg := ConfigFile.new()
	if cfg.load(SETTINGS) == OK and str(cfg.get_value("ui", "copies_dir", "")) != "":
		return str(cfg.get_value("ui", "copies_dir"))
	var docs := OS.get_system_dir(OS.SYSTEM_DIR_DOCUMENTS)
	return (docs if docs != "" else OS.get_user_data_dir()).path_join("picosim")


static func set_copies_dir(dir: String) -> void:
	var cfg := ConfigFile.new()
	cfg.load(SETTINGS)
	cfg.set_value("ui", "copies_dir", dir)
	cfg.save(SETTINGS)


## copies_dir() as the student reads it: ~/Documents/picosim.
static func shown_dir(dir := "") -> String:
	if dir == "":
		dir = copies_dir()
	var home := OS.get_environment("HOME")
	if home != "" and dir.begins_with(home):
		return "~" + dir.substr(home.length())
	return dir


## The student's copy of example `path` (made from the original the first
## time and kept after that, so their changes stay):
## {ok, copy, new, error}.  Nothing is opened.
static func make_copy(path: String, dir := "") -> Dictionary:
	if dir == "":
		dir = copies_dir()
	var copy := dir.path_join(path.get_file())
	if FileAccess.file_exists(copy):
		return {"ok": true, "copy": copy, "new": false, "error": ""}
	var err := DirAccess.make_dir_recursive_absolute(dir)
	if err == OK:
		err = DirAccess.copy_absolute(path, copy)
	if err != OK:
		return {"ok": false, "copy": copy, "new": false, "error": error_string(err)}
	return {"ok": true, "copy": copy, "new": true, "error": ""}


## The original example `path` is a copy of, or "" when it is not one.
static func original_of(path: String) -> String:
	if path.get_base_dir().simplify_path() != copies_dir().simplify_path():
		return ""
	for e in examples():
		if str(e["path"]).get_file() == path.get_file():
			return e["path"]
	return ""


## The example `path` is (an original or the student's copy), or {}.
static func example_of(path: String) -> Dictionary:
	for e in examples():
		if str(e["path"]).simplify_path() == path.simplify_path():
			return e
	if original_of(path) != "":
		return example_named(path.get_file())
	return {}


## Put the original back over the student's copy and load it again.
static func restore_example(copy: String) -> void:
	var orig := original_of(copy)
	if orig != "" and DirAccess.copy_absolute(orig, copy) == OK:
		Backend.send("load", {"path": copy})


## Open `path` in a text editor: VS Code when it is installed (the guide
## suggests it), else the app the system opens .s files with, else the
## system's plain text editor.  PICOSIM_EDITOR names another editor to run,
## or "none" to open nothing (a classroom without one; tests).
static func open_in_editor(path: String) -> void:
	var editor := OS.get_environment("PICOSIM_EDITOR")
	if editor == "none":
		return
	if editor != "":
		OS.create_process(editor, [path])
		return
	match OS.get_name():
		"macOS":
			for app in ["/Applications/Visual Studio Code.app", OS.get_environment("HOME").path_join("Applications/Visual Studio Code.app")]:
				if DirAccess.dir_exists_absolute(app):
					OS.create_process("open", ["-a", app, path])
					return
			if OS.execute("open", [path]) != 0:   # no app for .s files
				OS.create_process("open", ["-t", path])
		"Windows":
			if OS.shell_open(path) != OK:
				OS.create_process("notepad.exe", [path])
		_:
			OS.shell_open(path)


func _ready() -> void:
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_card = PanelContainer.new()
	_card.custom_minimum_size.x = 760
	add_child(_card)
	_box = VBoxContainer.new()
	_box.add_theme_constant_override("separation", 10)
	_card.add_child(_box)
	_build()
	Palette.changed.connect(_build)
	Level.changed.connect(_build)
	visibility_changed.connect(_focus_first)
	_focus_first()


func _label(text: String, size: int, color: String, wrap := false) -> Label:
	var l := Label.new()
	l.text = text
	l.add_theme_font_size_override("font_size", size)
	l.add_theme_color_override("font_color", Palette.c(color))
	if wrap:
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	return l


## A button the keyboard can reach: Tab moves to it, a ring shows it has
## focus, and Enter or Space presses it.
func _button(text: String, tip: String, size := 16) -> Button:
	var b := Button.new()
	b.text = text
	b.tooltip_text = tip
	b.focus_mode = Control.FOCUS_ALL
	b.add_theme_font_size_override("font_size", size)
	var ring := StyleBoxFlat.new()
	ring.draw_center = false
	ring.set_border_width_all(2)
	ring.border_color = Palette.c("focus")
	ring.set_corner_radius_all(5)
	ring.set_expand_margin_all(2)
	b.add_theme_stylebox_override("focus", ring)
	return b


## The first example gets the focus, so Tab, Enter and Space work at once.
func _focus_first() -> void:
	if is_visible_in_tree() and _first != null:
		(func(): if is_instance_valid(_first) and is_visible_in_tree() and get_viewport().gui_get_focus_owner() == null:
			_first.grab_focus()).call_deferred()


func _build() -> void:
	var sb := Palette.panel_box("panel", 10, 28)
	_card.add_theme_stylebox_override("panel", sb)
	var had_focus := get_viewport() != null and get_viewport().gui_get_focus_owner() != null \
		and is_ancestor_of(get_viewport().gui_get_focus_owner())
	for c in _box.get_children():
		_box.remove_child(c)
		c.queue_free()
	_first = null

	_box.add_child(_label("Welcome to picosim", 30, "text"))
	_box.add_child(_label("picosim runs assembly and C programs for the Raspberry Pi Pico and shows you, one step at a time, what the processor does with them. Try anything: nothing here can break, and Reload always starts your program over.", 16, "muted", true))

	_box.add_child(HSeparator.new())
	_box.add_child(_label("Start with an example", 19, "accent"))
	_box.add_child(_label("Click an example to run it. To change it, use Edit my copy: picosim saves your own copy and opens it in a text editor. Under each one, Read: links to the guide pages that explain what it shows.", 14, "muted", true))
	var grid := _grid()
	_box.add_child(grid)
	var all := examples()
	var asm_ex := all.filter(func(e): return not e.get("c", false))
	var c_ex := all.filter(func(e): return e.get("c", false))
	_add_examples(grid, asm_ex)
	if not c_ex.is_empty():
		_box.add_child(_label("In C: what the compiler makes", 17, "accent"))
		_box.add_child(_label("The same programs written in C. picosim builds them with the real ARM compiler and shows each C line beside the instructions it became; what runs is those instructions.", 14, "muted", true))
		var cgrid := _grid()
		_box.add_child(cgrid)
		_add_examples(cgrid, c_ex)
	var dir := copies_dir()
	_box.add_child(_label("Your copies are saved in %s." % shown_dir(dir), 13, "dim", true))

	_box.add_child(HSeparator.new())
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 12)
	_box.add_child(row)
	var open := _button("Open your own .s or .c file…", "Open an assembly (.s) or C (.c) file (Ctrl/Cmd+O)")
	open.pressed.connect(func(): open_file_requested.emit())
	row.add_child(open)
	var guide := _button("Read the guide (F1)", "How to use picosim, starting with your first five minutes")
	guide.pressed.connect(func(): guide_requested.emit())
	row.add_child(guide)

	_box.add_child(_label("You are on Level %s. Raise the Level (top right) when your class gets to memory, the Pico's pins or the inside of the CPU: each level shows a little more. Keys: Tab moves between buttons, Enter or Space presses one." % Level.title(Level.current), 14, "dim", true))
	if had_focus:
		_focus_first()


func _grid() -> GridContainer:
	var g := GridContainer.new()
	g.columns = 4
	g.add_theme_constant_override("h_separation", 14)
	g.add_theme_constant_override("v_separation", 6)
	return g


## One row per example in `list`: its button, what it is about (and its
## guide pages), Edit my copy, its level.
func _add_examples(list: GridContainer, examples_list: Array) -> void:
	var dir := copies_dir()
	for e in examples_list:
		var file := str(e["path"]).get_file()
		var b := _button(str(e["title"]), "Run %s here as it is: nothing to set up, and the original stays unchanged" % file)
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.custom_minimum_size.x = 230
		b.pressed.connect(func(): example_requested.emit(e, false))
		list.add_child(b)
		if _first == null:
			_first = b
		var about := _label(str(e["about"]), 14, "muted", true)
		about.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		about.custom_minimum_size.x = 360
		var cell := VBoxContainer.new()
		cell.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		cell.add_theme_constant_override("separation", 0)
		cell.add_child(about)
		if not (e.get("topics", []) as Array).is_empty():   # the guide pages it goes with
			var trow := HFlowContainer.new()
			trow.add_theme_constant_override("h_separation", 4)
			trow.add_child(_label("Read:", 13, "dim"))
			for t in e["topics"]:
				var id := topic_id(str(t))
				if id == "":
					trow.add_child(_label(str(t), 13, "dim"))
					continue
				var lk := LinkButton.new()
				lk.text = str(t)
				lk.tooltip_text = "Open the guide's page \"%s\"" % t
				lk.focus_mode = Control.FOCUS_NONE   # Tab stays on the example buttons; the guide lists these too
				lk.add_theme_font_size_override("font_size", 13)
				lk.add_theme_color_override("font_color", Palette.c("accent"))
				lk.pressed.connect(func(): topic_requested.emit(id))
				trow.add_child(lk)
			cell.add_child(trow)
		list.add_child(cell)
		var has_copy := FileAccess.file_exists(dir.path_join(file))
		var ed := _button("Open my copy" if has_copy else "Edit my copy",
			("Open your copy, %s, in picosim and in a text editor" if has_copy else
			"Save your own copy as %s and open it in a text editor to change it") % shown_dir(dir.path_join(file)), 13)
		ed.size_flags_vertical = Control.SIZE_SHRINK_CENTER
		ed.pressed.connect(func(): example_requested.emit(e, true))
		list.add_child(ed)
		var lv := int(e["level"])
		var tag := _label("Level %d" % lv, 13, "dim" if Level.at_least(lv) else "yellow")
		tag.tooltip_text = Level.ABOUT[lv - 1]
		tag.mouse_filter = Control.MOUSE_FILTER_PASS
		var tags := HBoxContainer.new()
		tags.add_theme_constant_override("separation", 6)
		tags.size_flags_vertical = Control.SIZE_SHRINK_CENTER
		tags.add_child(tag)
		list.add_child(tags)
