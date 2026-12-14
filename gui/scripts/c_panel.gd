extends VBoxContainer
## The C tab (the C view, docs/internal/c-view-spec.md), in the memory
## panel beside Disassembly, for a .c program only.
##
## picosim never runs the C: the real ARM compiler builds it, and what runs
## is the compiler's Thumb instructions (picosim/cview.py).  This tab shows
## the two side by side, linked by colour (each C line and its
## instructions share a colour band):
##   left   the C file, ▶ on the line core 0 is in, how many instructions
##          each line became;
##   right  every instruction the compiler made, in address order, each
##          under the C line it came from.
## Click a C line to light up its instructions, or an instruction to light
## up its line.  Step C line runs a whole line; ◀ C line undoes one.  The -O
## menu builds the file again at another optimisation level (the choice is
## saved per file, in settings.cfg).  Under the two lists: where the local
## variables are kept just now.
##
## The assembly can't be hidden while the C is shown (the spec's rule): both
## are in this one tab.

const HelpButton := preload("res://scripts/help_button.gd")
const SETTINGS := "user://settings.cfg"
## Line groups are an identity colour only (which instructions came from which
## C line), so they use cool hues: yellow means the current row and the
## compiler's merged lines, red a flush, green a pass, elsewhere in picosim.
const BANDS := ["accent", "purple", "cyan"]
const STOP_WHY := {
	"loop": "back at the start of the same line: one round of the loop",
	"breakpoint": "stopped at a breakpoint",
	"input": "waiting for a key: type it in the console",
	"halted": "the program finished",
	"fault": "the processor stopped with a fault",
	"limit": "stopped after %d instructions without reaching another line: press again to go on",
	"stopped": "stopped",
}

var btn_step: Button
var btn_back: Button
var opt_select: OptionButton
var info: RichTextLabel
var split: HSplitContainer
var c_tree: Tree
var asm_tree: Tree
var vars_text: RichTextLabel
var view := {}                    # the last c_view message with c: true
var c_items := {}                 # C line -> TreeItem
var a_items := {}                 # address -> TreeItem
var _band := {}                   # C line -> its colour band (an index into BANDS)
var _cur_line := -1               # ▶: the C line core 0 is in
var _cur_addr := -1
var _picked := -1                 # the line clicked, lit up in both lists
var _step_note := ""              # what the last Step C line / ◀ C line did
var _pending_opt := ""           # a level picked in Build with, saved once a build at it works
var _asked := {}                  # path -> true: the saved -O level was asked for this session
var _font: Font
var _text_scale := 1.0


func _ready() -> void:
	name = "C"
	_font = Backend.mono_font()
	# a new backend starts at the default -O level: ask for the saved one again
	Backend.restarting.connect(func(_left): _asked.clear())
	var top := HBoxContainer.new()
	top.add_theme_constant_override("separation", 6)
	add_child(top)
	btn_back = _button("◀ C line", "Step back one C line: undo the instructions of the line that ran last. Key: Shift+L", func(): Backend.send("step_back_c_line"))
	top.add_child(btn_back)
	btn_step = _button("Step C line ▶", "Run every instruction of the current C line, then stop at the next line.\nStep instruction (the toolbar) still runs one.\nKey: L", func(): Backend.send("step_c_line"))
	top.add_child(btn_step)
	var lbl := Label.new()
	lbl.text = "   Build with"
	lbl.add_theme_font_size_override("font_size", 13)
	top.add_child(lbl)
	opt_select = OptionButton.new()
	opt_select.focus_mode = Control.FOCUS_NONE
	opt_select.add_theme_font_size_override("font_size", 13)
	opt_select.tooltip_text = "How hard the compiler works on your C. The C stays the same; the instructions, and how many cycles they take, change. picosim builds the file again when you pick another."
	opt_select.item_selected.connect(_on_opt)
	top.add_child(opt_select)
	var gap := Control.new()
	gap.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	top.add_child(gap)
	top.add_child(HelpButton.new("cview", "C and the compiler"))

	info = RichTextLabel.new()
	info.bbcode_enabled = true
	info.fit_content = true
	info.scroll_active = false
	info.add_theme_font_size_override("normal_font_size", 13)
	info.add_theme_font_size_override("bold_font_size", 13)
	add_child(info)

	split = HSplitContainer.new()
	split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_child(split)
	c_tree = _tree([["", 22, false], ["Line", 44, false], ["Your C", 200, true], ["Instr.", 56, false]])
	c_tree.set_column_title_tooltip_text(1, "The line number in your .c file")
	c_tree.set_column_title_tooltip_text(3, "How many instructions the compiler made for the line")
	asm_tree = _tree([["", 22, false], ["Address", 100, false], ["What the compiler made", 170, true], ["Line", 44, false]])
	asm_tree.set_column_title_tooltip_text(2, "The Thumb instructions the processor runs: this is what Step steps through")
	asm_tree.set_column_title_tooltip_text(3, "The C line each instruction came from")
	split.add_child(c_tree)
	split.add_child(asm_tree)
	c_tree.cell_selected.connect(func():
		var it := c_tree.get_selected()
		if it != null and it.get_metadata(0) != null:
			_pick(int(it.get_metadata(0)), true, false)
		c_tree.deselect_all())
	asm_tree.cell_selected.connect(func():
		var it := asm_tree.get_selected()
		if it != null and it.get_metadata(0) != null:
			var ln = view.get("addr_line", {}).get(str(int(it.get_metadata(0))))
			if ln != null:
				_pick(int(ln), false, true)
		asm_tree.deselect_all())

	vars_text = RichTextLabel.new()
	vars_text.bbcode_enabled = true
	vars_text.fit_content = true
	vars_text.scroll_active = false
	vars_text.add_theme_font_size_override("normal_font_size", 13)
	vars_text.add_theme_font_override("mono_font", _font)
	vars_text.add_theme_font_size_override("mono_font_size", 13)
	add_child(vars_text)

	Backend.c_view_received.connect(set_view)
	Backend.c_step_received.connect(_on_step)
	Backend.c_back_received.connect(_on_back)
	Palette.changed.connect(func(): if not view.is_empty(): set_view(view))


func _button(text: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.tooltip_text = tip
	b.focus_mode = Control.FOCUS_NONE
	b.add_theme_font_size_override("font_size", 13)
	b.pressed.connect(cb)
	return b


func _tree(cols: Array) -> Tree:
	var t := Tree.new()
	t.allow_search = false            # letters are step keys
	t.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	t.size_flags_vertical = Control.SIZE_EXPAND_FILL
	t.columns = cols.size()
	t.hide_root = true
	t.column_titles_visible = true
	t.select_mode = Tree.SELECT_SINGLE
	t.add_theme_font_override("font", _font)
	t.add_theme_font_size_override("font_size", 14)
	for i in cols.size():
		t.set_column_title(i, cols[i][0])
		t.set_column_custom_minimum_width(i, roundi(cols[i][1] * _text_scale))
		t.set_column_expand(i, cols[i][2])
		t.set_column_clip_content(i, true)
	t.set_meta("cols", cols)
	return t


func set_text_scale(s: float) -> void:
	_text_scale = s
	for t in [c_tree, asm_tree]:
		var cols: Array = t.get_meta("cols")
		for i in cols.size():
			t.set_column_custom_minimum_width(i, roundi(cols[i][1] * s))


## How strong a group's row tint is: the picked line's stronger.  On a dark
## background the same alpha is too faint to tell blue, purple and cyan apart,
## so the dark schemes use more.
func _tint(picked: bool) -> float:
	if Palette.is_light():
		return 0.30 if picked else 0.08
	return 0.42 if picked else 0.18


func _band_color(ln: int, alpha: float) -> Color:
	var c := Palette.c(BANDS[int(_band.get(ln, 0)) % BANDS.size()])
	c.a = alpha
	return c


# ── the view ────────────────────────────────────────────────────────────────

## A c_view message (server.cmd_c_view).  {c: false} empties the tab.
func set_view(msg: Dictionary) -> void:
	if not msg.get("c", false):
		view = {}
		c_tree.clear()
		asm_tree.clear()
		c_items.clear()
		a_items.clear()
		return
	var path := str(msg.get("path", ""))
	if _pending_opt != "":
		if _pending_opt == str(msg.get("opt", "")):
			save_opt(path, _pending_opt)      # built at the picked level: remember it
		_pending_opt = ""                     # (a failed build keeps the old level, saved and shown)
	var saved := saved_opt(path)
	if saved != "" and saved != str(msg.get("opt", "")) and not _asked.has(path):
		_asked[path] = true                   # build it again at the level picked last time
		Backend.send("set_c_opt", {"level": saved})
	_asked[path] = true
	if path != str(view.get("path", "")):
		_picked = -1
		_step_note = ""
	view = msg
	_cur_line = -1
	_cur_addr = -1
	_fill_opts()
	_band.clear()
	var k := 0
	for g in msg.get("groups", []):
		_band[int(g["line"])] = k
		k += 1
	_fill_c()
	_fill_asm()
	_show_info()
	if Backend.state.get("loaded", false):
		update_state(Backend.state)


func _fill_opts() -> void:
	opt_select.clear()
	var pop := opt_select.get_popup()
	var i := 0
	for o in view.get("opts", []):
		opt_select.add_item(str(o["flag"]))
		pop.set_item_tooltip(i, "%s: %s" % [o["flag"], o["about"]])
		if str(o["level"]) == str(view.get("opt", "")):
			opt_select.select(i)
		i += 1


func _fill_c() -> void:
	c_tree.clear()
	c_items.clear()
	var root := c_tree.create_item()
	var counts := {}
	var asm_lines := {}
	for g in view.get("groups", []):
		counts[int(g["line"])] = (g["addrs"] as Array).size()
		if g.get("inline_asm", false):
			asm_lines[int(g["line"])] = true
	var merged := {}
	for n in view.get("notes", []):
		merged[int(n["line"])] = str(merged.get(int(n["line"]), "")) + ("\n" if merged.has(int(n["line"])) else "") + str(n["text"])
	var src: Array = view.get("source", [])
	for i in src.size():
		var ln := i + 1
		var it := c_tree.create_item(root)
		it.set_metadata(0, ln)
		it.set_text(1, str(ln))
		it.set_text(2, str(src[i]).replace("\t", "    "))
		it.set_custom_color(1, Palette.c("dim"))
		var text := str(src[i]).strip_edges()
		if text.begins_with("//") or text.begins_with("/*") or text.begins_with("*"):
			it.set_custom_color(2, Palette.c("dim"))
		if counts.has(ln):
			var n: int = counts[ln]
			it.set_text(3, str(n))
			it.set_text_alignment(3, HORIZONTAL_ALIGNMENT_RIGHT)
			it.set_custom_color(3, Palette.c("muted"))
			it.set_text(0, "▍")
			it.set_custom_color(0, _band_color(ln, 1.0))
			it.set_tooltip_text(2, "Line %d became %d instruction%s. Click to light %s up on the right." % [
				ln, n, "" if n == 1 else "s", "it" if n == 1 else "them"])
		else:
			it.set_tooltip_text(2, "No instructions of its own" + (": " if merged.has(ln) else "."))
		if merged.has(ln):
			it.set_tooltip_text(2, it.get_tooltip_text(2) + "\n" + str(merged[ln]))
			it.set_custom_color(1, Palette.c("yellow"))
		if asm_lines.has(ln):
			it.set_text(3, it.get_text(3) + " asm")
			it.set_tooltip_text(3, "Inline assembly: you wrote these instructions yourself, inside the C")
		c_items[ln] = it


func _fill_asm() -> void:
	asm_tree.clear()
	a_items.clear()
	var root := asm_tree.create_item()
	var rows := []
	for g in view.get("groups", []):
		var addrs: Array = g["addrs"]
		var insns = g.get("insns")
		for j in addrs.size():
			rows.append([int(addrs[j]), int(g["line"]), str(insns[j]) if insns is Array else ""])
	rows.sort_custom(func(a, b): return a[0] < b[0])
	var src: Array = view.get("source", [])
	var prev := -1
	for r in rows:
		var ln: int = r[1]
		if ln != prev:                        # a heading row: the C line these come from
			var h := asm_tree.create_item(root)
			h.set_text(2, str(src[ln - 1]).strip_edges() if ln - 1 < src.size() else "")
			h.set_text(3, str(ln))
			h.set_text(0, "▍")
			h.set_custom_color(0, _band_color(ln, 1.0))
			for c in [2, 3]:
				h.set_custom_color(c, Palette.c("dim"))
			h.set_selectable(0, false)
			h.set_selectable(1, false)
			h.set_selectable(2, false)
			h.set_selectable(3, false)
			h.set_tooltip_text(2, "C line %d: the instructions under it are what the compiler made for it" % ln)
			prev = ln
		var it := asm_tree.create_item(root)
		it.set_metadata(0, r[0])
		it.set_text(0, "▍")
		it.set_custom_color(0, _band_color(ln, 1.0))
		it.set_text(1, Backend.addr(r[0]))
		it.set_custom_color(1, Palette.c("dim"))
		it.set_text(2, "  " + str(r[2]))
		it.set_text(3, str(ln))
		it.set_custom_color(3, Palette.c("dim"))
		a_items[r[0]] = it
		_light_asm(it)                 # its group tint from the start, not only once the PC passes


func _show_info() -> void:
	var dim := Palette.hex("dim")
	var comp: Dictionary = view.get("compiler", {})
	var t := "[color=%s]Built by [code]%s[/code] with [code]%s[/code][/color]" % [
		dim, _esc(str(comp.get("version", "arm-none-eabi-gcc"))), _esc(" ".join(PackedStringArray(comp.get("flags", []))))]
	if view.get("fuzzy", false):
		t += "\n[color=%s]At %s the compiler merges and moves lines: a line's instructions may be in several places, and some lines have none of their own (yellow line numbers; hover for why).[/color]" % [
			Palette.hex("yellow"), "-" + str(view.get("opt", ""))]
	if _step_note != "":
		t += "\n" + _step_note
	info.text = t


static func _esc(s: String) -> String:
	return s.replace("[", "[lb]")


# ── where the program is ────────────────────────────────────────────────────

func update_state(st: Dictionary) -> void:
	if view.is_empty() or not st.get("loaded", false):
		return
	var cores = st.get("cores")
	var c0: Dictionary = cores[0] if cores is Array and not cores.is_empty() else st
	var addr := int(c0.get("insn_addr", st.get("insn_addr", -1)))
	var ln = view.get("addr_line", {}).get(str(addr))
	var line: int = int(ln) if ln != null else -1
	if addr != _cur_addr:
		var old: TreeItem = a_items.get(_cur_addr)
		var old_addr := _cur_addr
		_cur_addr = addr               # first, so the old row is lit as not current
		if old != null:
			old.set_text(1, Backend.addr(old_addr))
			_light_asm(old)
		var it: TreeItem = a_items.get(addr)
		if it != null:
			it.set_text(1, "▶" + Backend.addr(addr))
			_light_asm(it)
			asm_tree.scroll_to_item(it, false)
	if line != _cur_line:
		var old: TreeItem = c_items.get(_cur_line)
		if old != null:
			old.set_text(1, str(_cur_line))
		_cur_line = line
		_light_c()
		var it: TreeItem = c_items.get(line)
		if it != null:
			it.set_text(1, "▶" + str(line))
			c_tree.scroll_to_item(it, false)
	_show_vars(c0, addr)


## Colour every row of the C list: the band of a line with instructions,
## stronger for the line picked; the ▶ line in the program-counter colour.
func _light_c() -> void:
	for ln in c_items:
		var it: TreeItem = c_items[ln]
		for c in 4:
			if ln == _cur_line:
				it.set_custom_bg_color(c, Palette.c("pc_row"))
			elif ln == _picked:
				it.set_custom_bg_color(c, _band_color(ln, _tint(true)))
			elif _band.has(ln):
				it.set_custom_bg_color(c, _band_color(ln, _tint(false)))
			else:
				it.clear_custom_bg_color(c)


func _light_asm(it: TreeItem) -> void:
	var a := int(it.get_metadata(0))
	var ln := int(view.get("addr_line", {}).get(str(a), -1))
	for c in 4:
		if a == _cur_addr:
			it.set_custom_bg_color(c, Palette.c("pc_row"))
		elif ln == _picked:
			it.set_custom_bg_color(c, _band_color(ln, _tint(true)))
		else:
			it.set_custom_bg_color(c, _band_color(ln, _tint(false)))


## Light up C line `ln` and its instructions; scroll the other list to it.
func _pick(ln: int, scroll_asm: bool, scroll_c: bool) -> void:
	_picked = -1 if ln == _picked else ln
	_light_c()
	for a in a_items:
		_light_asm(a_items[a])
	if _picked < 0:
		return
	if scroll_c and c_items.has(ln):
		c_tree.scroll_to_item(c_items[ln], true)
	if scroll_asm:
		for g in view.get("groups", []):
			if int(g["line"]) == ln and not (g["addrs"] as Array).is_empty():
				var first: int = (g["addrs"] as Array).min()
				if a_items.has(first):
					asm_tree.scroll_to_item(a_items[first], true)


## Where each local variable is kept at `addr` (cview.local_variables), with
## its value when that is a register.
func _show_vars(c0: Dictionary, addr: int) -> void:
	var vs: Array = view.get("variables", [])
	if vs.is_empty():
		vars_text.text = ""
		return
	var regs = c0.get("regs", Backend.state.get("regs", []))
	var dim := Palette.hex("dim")
	var fn := _function_at(addr)
	var parts := PackedStringArray()
	for v in vs:
		if str(v.get("function", "")) != fn:
			continue
		var w: Dictionary = v
		if str(v.get("kind", "")) == "ranges":
			w = {"kind": "optimised away", "text": "not kept here"}
			for r in v.get("ranges", []):
				if int(r["from"]) <= addr and addr < int(r["to"]):
					w = r
					break
		var val := ""
		if str(w.get("kind", "")) == "register" and regs is Array:
			var i := ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12", "sp", "lr", "pc"].find(str(w.get("reg", "")))
			if i >= 0 and i < (regs as Array).size():
				val = " = [b]%d[/b]" % _signed(int(regs[i]))
		parts.append("[code]%s[/code]%s [color=%s](%s)[/color]" % [
			_esc(str(v["name"])), val, dim, _esc(str(w.get("text", "")))])
	if fn == "":
		vars_text.text = ""
	elif parts.is_empty():
		vars_text.text = "[color=%s]Variables of %s: none[/color]" % [dim, _esc(fn)]
	else:
		vars_text.text = "[color=%s]Variables of %s:[/color]  " % [dim, _esc(fn)] + "   ".join(parts)


## The function the instruction at `addr` is in: the last label at or
## before it in the program's listing, if that address is in the C.
func _function_at(addr: int) -> String:
	if not view.get("addr_line", {}).has(str(addr)):
		return ""
	var best := ""
	for row in Backend.program.get("listing", []):
		var a := int(row["addr"])
		if a > addr:
			break
		var lb := str(row.get("label", ""))
		if lb != "" and not lb.begins_with("."):
			best = lb
	return best


static func _signed(v: int) -> int:
	v &= 0xFFFFFFFF
	return v - 0x100000000 if v >= 0x80000000 else v


# ── stepping by C line ──────────────────────────────────────────────────────

## main.gd: the same rules as the toolbar's Step and Step back.
func set_buttons(step_ok: bool, back_ok: bool) -> void:
	btn_step.disabled = not step_ok or view.is_empty()
	btn_back.disabled = not back_ok or view.is_empty()


func _on_step(m: Dictionary) -> void:
	var own := int(m.get("own_insns", 0))
	var all := int(m.get("insns", 0))
	var lf = m.get("line_from")
	var t := "[b]%s[/b] ran %d instruction%s" % [
		"Line %d" % int(lf) if lf != null else "The OS start-up", own, "" if own == 1 else "s"]
	if all > own:
		t += " (and %d inside putchar / getchar)" % (all - own)
	var m0 := int(m.get("m0_cycles", 0))
	t += ": %d cycle%s on the Pico" % [m0, "" if m0 == 1 else "s"]
	if Level.at_least(3):
		t += ", %d on the teaching datapath" % int(m.get("cycles", 0))
	var why := str(m.get("stopped", "line"))
	if why == "limit":
		t += ". " + str(STOP_WHY["limit"]) % own
	elif why != "line" and STOP_WHY.has(why):
		t += ". " + str(STOP_WHY[why])
	_step_note = t + "."
	_show_info()


func _on_back(m: Dictionary) -> void:
	var lt = m.get("line_to")
	_step_note = "Stepped back to the start of [b]line %s[/b]: undid %d instruction%s." % [
		str(int(lt)) if lt != null else "?", int(m.get("insns", 0)), "" if int(m.get("insns", 0)) == 1 else "s"]
	_show_info()


# ── the -O level ────────────────────────────────────────────────────────────

func _on_opt(i: int) -> void:
	var opts: Array = view.get("opts", [])
	if i < 0 or i >= opts.size():
		return
	var level := str(opts[i]["level"])
	var path := str(view.get("path", ""))
	_pending_opt = level                  # saved in set_view, if the build at it works
	_asked[path] = true
	_step_note = ""
	Backend.send("set_c_opt", {"level": level})


## The -O level picked last time for the .c file at `path`, or "".
static func saved_opt(path: String) -> String:
	var cfg := ConfigFile.new()
	if path == "" or cfg.load(SETTINGS) != OK:
		return ""
	return str(cfg.get_value("c_opt", path.simplify_path().md5_text(), ""))


static func save_opt(path: String, level: String) -> void:
	if path == "":
		return
	var cfg := ConfigFile.new()
	cfg.load(SETTINGS)
	cfg.set_value("c_opt", path.simplify_path().md5_text(), level)
	cfg.save(SETTINGS)
