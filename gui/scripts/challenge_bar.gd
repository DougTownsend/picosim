extends PanelContainer
## The challenge strip under the toolbar.  A program whose header declares
## "@ Challenge:" and "@ Expect:" lines (see picosim/challenge.py) shows its
## task here while it runs; when it finishes, the strip turns green if every
## check passed, or says which check is not met yet and what happened
## instead (and the challenge's hint, if it has one).  Hidden for programs
## without a challenge, and by its ✕ until the next program is loaded.
## While the newest save does not build, the result is not shown as the
## student's: it belongs to the last build that worked.
## "@ Stretch:" goals (optimization tiers) are listed under the task and
## scored, one line each, once every check passed (the backend's
## state.stretch, built by picosim/challenge.py's stretch()).
## A failed check on an original example points to Edit my copy (the
## original is never changed), and a result checked after a value was
## edited by hand says so.

signal help_requested

var _text: RichTextLabel
var _dismissed := false


func _ready() -> void:
	visible = false
	var h := HBoxContainer.new()
	h.add_theme_constant_override("separation", 12)
	add_child(h)
	_text = RichTextLabel.new()
	_text.bbcode_enabled = true
	_text.fit_content = true
	_text.scroll_active = false
	_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	h.add_child(_text)
	var help := Button.new()
	help.text = "About challenges"
	help.tooltip_text = "How challenges are checked, and how to write your own"
	help.focus_mode = Control.FOCUS_NONE
	help.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	help.pressed.connect(func(): help_requested.emit())
	h.add_child(help)
	var close := Button.new()
	close.text = "✕"
	close.tooltip_text = "Hide the challenge until the next program is loaded"
	close.focus_mode = Control.FOCUS_NONE
	close.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	close.pressed.connect(func(): _dismissed = true; visible = false)
	h.add_child(close)
	Backend.program_loaded.connect(func(_p): _dismissed = false; _refresh())
	Backend.state_changed.connect(func(_s): _refresh())
	Palette.changed.connect(func(): set_meta("key", ""); _refresh())


func _refresh() -> void:
	var ch = Backend.program.get("challenge")
	var st := Backend.state
	var want: bool = ch is Dictionary and st.get("loaded", false) and not _dismissed \
		and st.get("mode", "sim") == "sim"
	visible = want
	if not want:
		return
	var checks = st.get("checks")
	var b = st.get("build")
	var stale = b.get("stale") if b is Dictionary else null
	var now := ""
	if stale is Dictionary and stale.get("same", true) and not stale.get("accepted", false):
		now = "stale"
	elif checks is Array:
		now = "pass" if checks.all(func(c): return c["ok"]) else "fail"
	var stretch = st.get("stretch")
	var key := now + str(checks) + str(ch) + str(stale) + str(stretch) + str(Level.current) + str(st.get("path", "")) + str(st.get("checks_edited", false))
	if key == get_meta("key", ""):
		return
	set_meta("key", key)
	var task := str(ch.get("task", ""))
	if task == "":
		task = "Make these come true: " + ", ".join(PackedStringArray(ch.get("checks", [])))
	var t := ""
	var dim := Palette.hex("dim")
	match now:
		"stale":
			t = "[b]Challenge:[/b]   %s   [color=%s](not checked: your newest save, from %s, does not build yet)[/color]" % [task, dim, str(stale["saved"])]
		"pass":
			t = "[b][color=%s]✓ Challenge passed![/color][/b]   %s" % [Palette.hex("green"), task]
		"fail":
			t = "[b]Challenge: not yet[/b]   %s" % task
			for c in checks:
				if c["ok"]:
					t += "\n[color=%s]✓ %s[/color]" % [Palette.hex("green"), c["text"]]
				else:
					t += "\n[color=%s]✗ wanted %s, but %s[/color]" % [Palette.hex("changed"), c["text"], c["got"]]
			if str(ch.get("hint", "")) != "":
				t += "\n[color=%s]Hint: %s[/color]" % [dim, str(ch["hint"])]
			if _is_original(str(st.get("path", ""))):
				t += "\nThis is the original example, which stays as it is. To change it, use [b]Examples → Edit my copy of %s[/b], then save your change (picosim reloads it) and run it again." % str(st.get("path", "")).get_file()
			else:
				t += "\nChange your file, save it (picosim reloads it) and run it again."
		_:
			t = "[b]Challenge:[/b]   %s   [color=%s](checked when the program finishes)[/color]" % [task, dim]
	if now in ["pass", "fail"] and _edited(st, checks):
		t += "\n[color=%s]Checked after you edited a value by hand: a run with no edits may end differently. Reload and run it again to be sure.[/color]" % Palette.hex("yellow")
	if stretch is Dictionary and now != "stale":
		t += _stretch_text(stretch, dim)
	if stale is Dictionary and stale.get("accepted", false) and now in ["pass", "fail"]:
		t += "\n[color=%s]Checked on the last build that worked (saved %s), not on your newest save.[/color]" % [dim, str(stale.get("loaded_saved", ""))]
	_text.text = t
	var sb := Palette.panel_box("box_active", 6, 8)
	sb.border_color = Palette.c("green") if now == "pass" else (Palette.c("dim") if now == "stale" else Palette.c("accent"))
	sb.set_border_width_all(2)
	add_theme_stylebox_override("panel", sb)


## The Stretch goals: one dim line until they are scored, then a line per
## goal (✓ green, ✗ in the "changed" colour) and what the counts mean.
func _stretch_text(stretch: Dictionary, dim: String) -> String:
	if stretch.get("state", "") != "scored":
		return "\n[color=%s]%s[/color]" % [dim, str(stretch.get("head", ""))]
	var t := "\n[b]%s[/b]" % str(stretch.get("head", ""))
	for g in stretch.get("goals", []):
		t += "\n[color=%s]%s[/color]" % [Palette.hex("green") if g.get("ok") else Palette.hex("changed"), str(g.get("line", ""))]
	# plainer notes at Level 1, where .text and literal pools have not come up
	var notes: Array = stretch.get("basic_notes", stretch.get("notes", [])) if Level.current < 2 else stretch.get("notes", [])
	for n in notes:
		t += "\n[color=%s]%s[/color]" % [dim, str(n)]
	return t


## True when `path` is one of the bundled examples as it is (not the
## student's copy): a change to it means Edit my copy first.
static func _is_original(path: String) -> bool:
	if path == "":
		return false
	var ex_dir := ProjectSettings.globalize_path("res://").path_join("../examples").simplify_path()
	return path.get_base_dir().simplify_path() == ex_dir


## True when the checks ran after a value was typed in by hand (a register,
## flag or memory edit; a pin press is not one): the backend's state says
## so with "checks_edited" (a check result's own "edited" counts too).
static func _edited(st: Dictionary, checks) -> bool:
	if bool(st.get("checks_edited", false)):
		return true
	if checks is Array:
		for c in checks:
			if c is Dictionary and bool(c.get("edited", false)):
				return true
	return false
