extends PanelContainer
## Bottom-left memory view.
##   Disassembly — follows the PC; click the ● column to toggle a breakpoint.
##                 The Source column is the line of the .s file each row came from.
##   Memory      — the memory explorer (memory_view.gd): a map of memory, the
##                 bytes colored by what they are, the stack, and what the
##                 last step read or wrote.
## Both tabs stay at Levels 3 and 4 too, when the walkthrough beside the CPU
## diagram (walk_panel.gd) also lists the program.

const HelpButton := preload("res://scripts/help_button.gd")

var tabs: TabContainer
var tree: Tree
var follow: CheckBox
var mem_hint: Button       # "this step wrote 0x20000010 · see it in the Memory tab"
var btn_main: Button       # Skip to main: run the OS's start-up (levels 2+)
var items := {}          # addr -> TreeItem
var cur_item: TreeItem = null
var os_item: TreeItem = null   # folds the built-in OS rows: closed at level 1, open from level 2
var _prog := {}
var _text_scale := 1.0
var font: Font

const MemoryView := preload("res://scripts/memory_view.gd")
const SioView := preload("res://scripts/sio_view.gd")
const CPanel := preload("res://scripts/c_panel.gd")
const C_TAB := 3
var mem_view
var c_panel                 # the C tab (c_panel.gd): a .c program's C beside its instructions
var _c_path := ""           # the C file the C tab was last opened for
var sio_view                # Stage 5 T6: the SIO tab (Levels 3-4, once core 1 is launched)
var cur1_item: TreeItem = null   # core 1's ▶ row (orange), Levels 3-4 with two cores
var _dual := false
var _bps_key = null       # the breakpoints the ● column shows
var _cur_key = null       # [address, color] of the ▶ row
var _dim_labels: Array[Label] = []
## Data rows in the listing, which are not instructions.
const DATA_TIPS := {
	".word": ".word: a 4-byte number stored with the code, not an instruction.\nMost are a literal pool: an ldr rX, =value line loads its number from here,\nbecause the number is too big to fit inside the instruction.",
	".hword": ".hword: a 2-byte number stored with the code, not an instruction.\nA .hword 0x0000 is usually padding: it lines the next .word up on a 4-byte boundary.",
	".byte": ".byte: bytes stored with the code, not instructions.",
	".ascii": ".ascii: the characters of a string, stored with the code, one byte each. Not instructions.",
}
## What each column is (the column titles' tooltips).
const COLUMN_TIPS := {
	0: "Click a row here to set or clear a breakpoint (●): Run stops before that row",
	1: "Where the row is in memory (flash)",
	2: "The row's bits in hex: the machine code the CPU fetches. A 32-bit instruction (bl) shows its two halfwords",
	3: "The label on that address in your file",
	4: "The instruction as the CPU reads it back from its bits.\n.word / .hword rows are not instructions: they are numbers stored with the code",
	5: "The line of your .s file this row came from",
}
const COLUMNS := [[0, "", 40, false], [1, "Address", 116, false], [2, "Raw", 96, false],
	[3, "Label", 100, false], [4, "Instruction", 190, false], [5, "Source (line in your file)", 220, true]]


func _ready() -> void:
	font = Backend.mono_font()

	tabs = TabContainer.new()
	add_child(tabs)
	tabs.add_child(_build_disasm())
	tabs.add_child(_build_hex())
	tabs.set_tab_title(0, "Disassembly")
	tabs.set_tab_title(1, "Memory")
	tabs.set_tab_tooltip(0, "Your program, one instruction per row")
	tabs.set_tab_tooltip(1, "The bytes in memory, and the stack")
	var sio_scroll := ScrollContainer.new()
	sio_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	sio_view = SioView.new()
	sio_view.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	sio_scroll.add_child(sio_view)
	tabs.add_child(sio_scroll)
	tabs.set_tab_title(2, "SIO")
	tabs.set_tab_tooltip(2, "The two cores' FIFOs and spinlocks (the SIO block)")
	tabs.set_tab_hidden(2, true)
	c_panel = CPanel.new()
	tabs.add_child(c_panel)
	tabs.set_tab_title(C_TAB, "C")
	tabs.set_tab_tooltip(C_TAB, "Your C, beside the instructions the compiler made for it")
	tabs.set_tab_hidden(C_TAB, true)
	# the Memory tab is kept up to date only while it is open
	# (the hint under the Disassembly comes back when its tab does)
	tabs.tab_changed.connect(func(_t):
		if Backend.state.get("loaded", false):
			_show_mem_hint(Backend.state)
			_update_memory(Backend.state)
		else:
			mem_hint.visible = false)
	set_level(Level.current)
	Level.changed.connect(func(): set_level(Level.current))
	if OS.get_cmdline_user_args().has("--memory-tab"):   # screenshots
		tabs.current_tab = 1
	_apply_palette()
	Palette.changed.connect(_apply_palette)


## The Memory tab, the Raw column and the OS rows appear from level 2
## (Memory & I/O); level 1 shows only the student's own program.
func set_level(n: int) -> void:
	if n < 2 and tabs.current_tab == 1:
		tabs.current_tab = 0
	tabs.set_tab_hidden(1, n < 2)
	_show_sio_tab()
	if tree != null:
		_size_columns()
		if not _prog.is_empty():
			set_program(_prog)


func _apply_palette() -> void:
	add_theme_stylebox_override("panel", Palette.panel_box("panel", 6, 6))
	for l in _dim_labels:
		l.add_theme_color_override("font_color", Palette.c("dim"))
	for it in items.values():
		_color_row(it)
	update_state(Backend.state)


## The SIO tab: Levels 3-4 once the program has launched core 1.
func _show_sio_tab() -> void:
	if tabs == null or tabs.get_tab_count() < 3:
		return
	var on := _dual and Level.at_least(3)
	if not on and tabs.current_tab == 2:
		tabs.current_tab = 0
	tabs.set_tab_hidden(2, not on)


## The C tab: shown for a .c program, and opened when that file is opened
## (not on every rebuild, so a student on another tab stays there).
func _show_c_tab(path: String) -> void:
	var c := path.to_lower().ends_with(".c")
	tabs.set_tab_hidden(C_TAB, not c)
	if not c:
		if tabs.current_tab == C_TAB:
			tabs.current_tab = 0
		c_panel.set_view({"c": false})
		_c_path = ""
		return
	Backend.send("c_view")
	if path != _c_path:
		_c_path = path
		tabs.current_tab = C_TAB


func _on_text_scale(s: float) -> void:
	mem_view.set_text_scale(s)
	sio_view.set_text_scale(s)
	c_panel.set_text_scale(s)
	_text_scale = s
	_size_columns()


func _size_columns() -> void:
	var raw := Level.at_least(2)
	for c in COLUMNS:
		tree.set_column_custom_minimum_width(c[0], roundi(c[2] * _text_scale) if raw or c[0] != 2 else 0)
	tree.set_column_title(2, "Raw" if raw else "")


func _color_row(it: TreeItem) -> void:
	it.set_custom_color(0, Palette.c("bp"))
	it.set_custom_color(1, Palette.c("dim"))
	it.set_custom_color(2, Palette.c("dim"))
	it.set_custom_color(3, Palette.c("label"))
	it.set_custom_color(5, Palette.c("muted"))


func _build_disasm() -> Control:
	var v := VBoxContainer.new()
	var top := HBoxContainer.new()
	v.add_child(top)
	follow = CheckBox.new()
	follow.text = "Follow PC"
	follow.button_pressed = true
	follow.focus_mode = Control.FOCUS_NONE
	follow.tooltip_text = "Keep the instruction being run (▶) in view"
	top.add_child(follow)
	var hint := Label.new()
	hint.text = "click ● to toggle a breakpoint"
	_dim_labels.append(hint)
	hint.add_theme_font_size_override("font_size", 13)
	hint.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	top.add_child(hint)
	mem_hint = Button.new()
	mem_hint.flat = true
	mem_hint.focus_mode = Control.FOCUS_NONE
	mem_hint.visible = false
	mem_hint.add_theme_font_size_override("font_size", 13)
	mem_hint.tooltip_text = "Open the Memory tab to see the bytes this step used"
	mem_hint.pressed.connect(func(): tabs.current_tab = 1)
	top.add_child(mem_hint)
	btn_main = Button.new()
	btn_main.text = "Skip to main ▸"
	btn_main.visible = false
	btn_main.focus_mode = Control.FOCUS_NONE
	btn_main.add_theme_font_size_override("font_size", 13)
	btn_main.tooltip_text = "Run the built-in OS's start-up instructions and stop at the first line of your main"
	btn_main.pressed.connect(func(): Backend.send("run_to_main"))
	top.add_child(btn_main)
	top.add_child(HelpButton.new("memory", "Disassembly"))

	tree = Tree.new()
	tree.allow_search = false          # letters are step keys (S, B, O, C), not a search
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.columns = COLUMNS.size()
	tree.hide_root = true
	tree.column_titles_visible = true
	tree.select_mode = Tree.SELECT_SINGLE
	tree.add_theme_font_override("font", font)
	tree.add_theme_font_size_override("font_size", 14)
	for c in COLUMNS:
		tree.set_column_title(c[0], c[1])
		tree.set_column_title_tooltip_text(c[0], COLUMN_TIPS.get(c[0], ""))
		tree.set_column_expand(c[0], c[3])
		tree.set_column_clip_content(c[0], true)
	_size_columns()
	tree.cell_selected.connect(_on_cell_selected)
	v.add_child(tree)
	return v


func _build_hex() -> Control:
	mem_view = MemoryView.new()
	return mem_view


# ── disassembly ─────────────────────────────────────────────────────────────

func set_program(prog: Dictionary) -> void:
	if prog != _prog:
		mem_view.set_program(prog)
	_show_c_tab(str(prog.get("path", "")))
	_prog = prog
	tree.clear()
	items.clear()
	cur_item = null
	cur1_item = null
	os_item = null
	_bps_key = null
	_cur_key = null
	var root := tree.create_item()
	var raw := Level.at_least(2)
	var os_names: Array[String] = []
	for row in prog["listing"]:
		if row.get("os", false) and os_item == null:
			os_item = tree.create_item(root)
			os_item.set_selectable(0, false)
			os_item.set_tooltip_text(4, "picosim's built-in OS: it starts your main and provides putchar and getchar. Click the arrow to open it.")
		var it := tree.create_item(os_item if row.get("os", false) else root)
		var a := int(row["addr"])
		# the fold lists the OS's functions a program calls (not bench_*, picosim's
		# own timing hooks)
		if row.get("os", false) and str(row["label"]) not in ["", "_start"] and not str(row["label"]).begins_with(".") \
				and not str(row["label"]).begins_with("bench_"):
			os_names.append(str(row["label"]))
		it.set_text(1, Backend.addr(a))
		if raw:
			it.set_text(2, row["raw"])
		it.set_text(3, row["label"])
		it.set_text(4, row.get("shown", row["text"]))
		var dir := str(row["text"]).get_slice(" ", 0)
		if DATA_TIPS.has(dir):
			it.set_tooltip_text(4, DATA_TIPS[dir])
			it.set_tooltip_text(2, DATA_TIPS[dir])
		var line := int(row.get("line", 0))
		if line > 0:
			it.set_text(5, "%3d   %s" % [line, row["source"]])
			it.set_tooltip_text(5, "Line %d of %s:\n%s" % [line,
				"the built-in OS (os.s)" if Backend.in_os(int(row["addr"])) else "your file", row["source"]])
		_color_row(it)
		it.set_metadata(0, a)
		it.set_tooltip_text(0, "Toggle breakpoint")
		items[a] = it
	if os_item != null:
		os_item.set_text(3, "built-in OS")
		os_item.set_text(4, ", ".join(os_names) if not os_names.is_empty() else "start-up code")
		os_item.set_text(5, "" if Level.at_least(2) else "(hidden at Level 1 · click › to look inside)")
		for col in [3, 4, 5]:
			os_item.set_custom_color(col, Palette.c("dim"))
		os_item.collapsed = not Level.at_least(2)
	var st := Backend.state
	if st.get("loaded", false):
		update_state(st)


func _on_cell_selected() -> void:
	var it := tree.get_selected()
	if it == null:
		return
	if tree.get_selected_column() == 0:
		Backend.send("toggle_bp", {"addr": it.get_metadata(0)})
	tree.deselect_all()


func update_state(st: Dictionary) -> void:
	if not st.get("loaded", false):
		return
	# Only what changed is touched: every TreeItem change redraws the whole
	# list, and states arrive up to 30 times a second while a program runs.
	if st["breakpoints"] != _bps_key:
		_bps_key = st["breakpoints"]
		var bps := {}
		for b in st["breakpoints"]:
			bps[int(b)] = true
		for a in items:
			var it: TreeItem = items[a]
			it.set_text(0, "●" if bps.has(a) else "")
	var addr := int(st["insn_addr"])
	var dual = st.get("dual")
	if (dual != null) != _dual:
		_dual = dual != null
		_show_sio_tab()
	# Stage 5 T6: at Levels 3-4 a second arrow, orange, for core 1 (core 0's is blue)
	var two: bool = dual is Dictionary and Level.at_least(3)
	var addr1 := int(dual["cores"][1]["insn_addr"]) if two else -1
	var key := [addr, addr1, Palette.c("pc_row")]
	if key != _cur_key:
		_cur_key = key
		for old in [cur_item, cur1_item]:
			if old != null:
				for c in COLUMNS.size():
					old.clear_custom_bg_color(c)
				old.set_text(1, "" if old == os_item else Backend.addr(old.get_metadata(0)))
				old.set_custom_color(1, Palette.c("dim"))
				old.set_tooltip_text(1, "")
		cur_item = _marked_row(addr)
		cur1_item = _marked_row(addr1) if two else null
		if cur_item != null:
			for c in COLUMNS.size():
				cur_item.set_custom_bg_color(c, Palette.c("pc_row"))
			cur_item.set_text(1, "▶" + Backend.addr(addr))
			if two:
				cur_item.set_custom_color(1, Palette.c("core0"))
				cur_item.set_tooltip_text(1, "Core 0 is here")
		if cur1_item != null:
			if cur1_item == cur_item:
				cur_item.set_text(1, "▶▶" + Backend.addr(addr))
				cur_item.set_tooltip_text(1, "Both cores are here")
			else:
				var bg := Palette.c("core1")
				bg.a = 0.2
				for c in COLUMNS.size():
					cur1_item.set_custom_bg_color(c, bg)
				cur1_item.set_text(1, "▶" + Backend.addr(addr1))
				cur1_item.set_custom_color(1, Palette.c("core1"))
				cur1_item.set_tooltip_text(1, "Core 1 is here")
	# Follow PC follows the core whose tab is picked (core 1 in its boot ROM has no row)
	var follow_item: TreeItem = cur1_item if int(st.get("view_core", 0)) == 1 and cur1_item != null else cur_item
	if follow_item != null and follow.button_pressed:
		tree.scroll_to_item(follow_item, true)
	_show_mem_hint(st)
	c_panel.update_state(st)
	btn_main.visible = Level.at_least(2) and st.get("at_boot", false) and not st.get("running", false)
	_update_memory(st)


## The listing row for `a`: inside the closed OS fold, the fold itself.
func _marked_row(a: int) -> TreeItem:
	var it: TreeItem = items.get(a)
	if it != null and it.get_parent() == os_item and os_item.collapsed:
		it = os_item
	return it


## Point to the Memory tab when the last step read or wrote memory.
func _show_mem_hint(st: Dictionary) -> void:
	var acc: Array = st.get("mem_access", []).filter(func(a): return int(a["addr"]) < 0x40000000)   # not I/O registers
	var on := Level.at_least(2) and tabs.current_tab == 0 and not acc.is_empty()
	if on:
		var a: Dictionary = acc[-1]
		Backend.set_text(mem_hint, "this step %s 0x%08X · see it in the Memory tab ▸" % [
			"wrote" if a["kind"] == "write" else "read", int(a["addr"])])
		Backend.set_color(mem_hint, "font_color", Palette.c("accent"))
	mem_hint.visible = on


func _update_memory(st: Dictionary) -> void:
	if mem_view.is_visible_in_tree():
		mem_view.update_state(st)
	if sio_view.is_visible_in_tree():
		sio_view.update_state(st)
