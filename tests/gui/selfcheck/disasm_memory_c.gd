extends RefCounted
## R1 self-check (docs/internal/r1-r2-plan.md) for the memory panel's tabs:
##   Disassembly  the ▶ row(s) and the ● column, read from the Tree's cells;
##   Memory       the bytes grid and the stack, read from what memory_view.gd
##                last drew (its drawn_* lists);
##   C            the ▶ C line, the ▶ instruction and the Variables line, read
##                from c_panel.gd's two Trees and its RichTextLabel.
## Each is compared with the state message (and for the C tab with the
## c_view message this checker heard itself), never with what the panel kept.
##
## The Memory tab is drawn only while it is open, so at Levels 2+ this checker
## opens it after every other action and puts the tab it found back after the
## next one (a click a student can make; Disassembly and C keep updating while
## hidden, so their checks run either way).

var cview := {}          # the last c_view message the GUI received
var _home := -1          # the tab to go back to after a Memory-tab action
var _bp_set := {}        # path -> true: a breakpoint put in for the ● check


func setup(h, _main) -> void:
	h.B.c_view_received.connect(func(m): cview = m)


func loaded(h, main, path) -> void:
	_home = -1
	# one breakpoint in the student's code, so the ● column has something to
	# show (set_bp is idempotent; the backend keeps it across reloads)
	if _bp_set.has(path):
		return
	_bp_set[path] = true
	var n := 0
	for row in h.B.program.get("listing", []):
		if row.get("os", false) or str(row.get("text", "")).begins_with("."):
			continue
		n += 1
		if n == 3:
			h.B.send("set_bp", {"addr": int(row["addr"])})
			break


func check(h, main, s: Dictionary) -> void:
	var mp = main.mem_panel
	if mp == null:
		return
	_check_disasm(h, mp, s)
	_check_memory(h, mp, s)
	_check_c(h, mp, s)
	_switch_tab(h, mp)


# ── Disassembly ─────────────────────────────────────────────────────────────

func _check_disasm(h, mp, s: Dictionary) -> void:
	var tree: Tree = mp.tree
	var root := tree.get_root()
	if root == null:
		return
	var bps := {"shown": []}     # the rows with ●
	var fold: TreeItem = null
	var rows := {}               # address -> TreeItem (from the Address cell)
	var marked: Array = []       # [item, text of the Address cell]
	var it := root.get_first_child()
	while it != null:
		var kids := it.get_child_count() > 0 or str(it.get_text(3)) == "built-in OS"
		if kids:
			fold = it
			if it.get_text(1).begins_with("▶"):
				marked.append([it, it.get_text(1)])
			var k := it.get_first_child()
			while k != null:
				_disasm_row(h, k, bps, rows, marked)
				k = k.get_next()
		else:
			_disasm_row(h, it, bps, rows, marked)
		it = it.get_next()
	var want_bps := []
	for b in s.get("breakpoints", []):
		if rows.has(int(b)):
			want_bps.append(h.B.addr(int(b)))
	h.expect("disassembly", "● rows", ", ".join(PackedStringArray(bps["shown"])), ", ".join(PackedStringArray(want_bps)))
	if fold != null:
		h.expect("disassembly", "OS fold closed (Level 1 only)", fold.collapsed, h.L.current < 2)

	# where core 0 is: the instruction in progress (Level 3 mid-instruction), else the PC
	var a0 := int(s["insn_addr"]) if s.get("in_insn", false) else int(s["pc"])
	h.expect("disassembly", "insn_addr vs pc/in_insn", h.num(str(s["insn_addr"])), a0 & 0xFFFFFFFF)
	var want := {}               # TreeItem -> the Address cell it should show
	var two: bool = s.get("dual") is Dictionary and h.L.current >= 3
	var a1 := int(s["dual"]["cores"][1]["insn_addr"]) if two else -1
	var r0 = _expected_row(rows, fold, a0)
	var r1 = _expected_row(rows, fold, a1) if two else null
	if r0 != null:
		want[r0] = "▶" + h.B.addr(a0)
	if r1 != null:
		want[r1] = ("▶▶" + h.B.addr(a0)) if r1 == r0 else ("▶" + h.B.addr(a1))
	var shown := {}
	for m in marked:
		shown[m[0]] = m[1]
	for item in want:
		h.expect("disassembly", "▶ row", shown.get(item, "(no ▶)"), want[item])
	for item in shown:
		if not want.has(item):
			h.expect("disassembly", "stray ▶ row", shown[item], "(no ▶ on this row)")
	# the ▶ row is that instruction: its mnemonic is the state's
	if r0 != null and r0 != fold:
		h.expect("disassembly", "▶ instruction", str(r0.get_text(4)).get_slice(" ", 0),
			str(s.get("insn_text", "")).get_slice(" ", 0))


func _disasm_row(h, it: TreeItem, bps: Dictionary, rows: Dictionary, marked: Array) -> void:
	var t := str(it.get_text(1))
	if t.begins_with("▶"):
		marked.append([it, t])
	var a: int = h.num(t.trim_prefix("▶").trim_prefix("▶"))
	rows[a] = it
	if str(it.get_text(0)) == "●":
		bps["shown"].append(h.B.addr(a))


## The row the ▶ for address `a` belongs on: its own row, or the OS fold
## when the row is inside the closed fold (Level 1); null when there is no
## row (core 1 in the boot ROM).
func _expected_row(rows: Dictionary, fold: TreeItem, a: int):
	var it: TreeItem = rows.get(a)
	if it != null and fold != null and it.get_parent() == fold and fold.collapsed:
		return fold
	return it


# ── Memory tab ──────────────────────────────────────────────────────────────

func _check_memory(h, mp, s: Dictionary) -> void:
	var mv = mp.mem_view
	if not h.visible_in_tree(mv) or not h.visible_in_tree(mv.grid):
		return
	var hv: Dictionary = s.get("hexview", {})
	var base := int(hv.get("addr", 0))
	var data := PackedByteArray(str(hv.get("data", "")).hex_decode())
	var sk: Dictionary = s.get("stack", {})
	var sbase := int(sk.get("addr", 0))
	var sdata := PackedByteArray(str(sk.get("data", "")).hex_decode())
	if data.is_empty():
		h.expect("memory", "grid rows (no data)", mv.drawn_rows.size(), 0)
	else:
		h.expect("memory", "grid drawn", mv.drawn_rows.is_empty(), false)
	for r in mv.drawn_rows.size():
		h.expect("memory", "row %d address" % r, mv.drawn_rows[r], h.B.addr(base + 16 * r))
	var byte := func(a: int) -> int:
		if a - base >= 0 and a - base < data.size():
			return data[a - base]
		if a - sbase >= 0 and a - sbase < sdata.size():     # the grid shows the stack's bytes past the window
			return sdata[a - sbase]
		return -1
	var bad := 0
	for a in mv.drawn_cells:
		var want := ""
		match int(mv.drawn_mode):
			0:
				var v: int = byte.call(a)
				want = "%02X" % v if v >= 0 else "··"
			1:
				var b := [byte.call(a), byte.call(a + 1), byte.call(a + 2), byte.call(a + 3)]
				want = "%08X" % (b[0] | b[1] << 8 | b[2] << 16 | b[3] << 24) if b[0] >= 0 and b[3] >= 0 else "········"
			2:
				want = _char(byte.call(a))
		if str(mv.drawn_cells[a]) != want and bad < 3:      # at most 3 per step: one wrong window is one bug
			bad += 1
			h.expect("memory", "byte at " + h.B.addr(a), mv.drawn_cells[a], want)
	if bad == 0:
		h.expect("memory", "grid cells", "%d ok" % mv.drawn_cells.size(), "%d ok" % mv.drawn_cells.size())
	# the stack: SP's word and up, lowest at the bottom; old ones may be left out
	var words := []
	for off in range(0, sdata.size() - 3, 4):
		words.append([sbase + off, sdata.decode_u32(off)])
	h.expect("memory", "stack words shown + hidden", mv.drawn_stack.size() + int(mv.drawn_stack_hidden), words.size())
	var want_shown := words.slice(0, mv.drawn_stack.size())
	want_shown.reverse()
	for i in mini(mv.drawn_stack.size(), want_shown.size()):
		var d: Array = mv.drawn_stack[i]
		var w: Array = want_shown[i]
		h.expect("memory", "stack box %d" % i, "%s %s" % [h.B.addr(d[0]), h.B.hex32(d[1])],
			"%s %s" % [h.B.addr(w[0]), h.B.hex32(w[1])])


static func _char(v: int) -> String:
	match v:
		-1: return "··"
		0: return "\\0"
		10: return "\\n"
		13: return "\\r"
		32: return "␣"
	return char(v) if v > 32 and v < 127 else "·"


# ── C tab ───────────────────────────────────────────────────────────────────

func _check_c(h, mp, s: Dictionary) -> void:
	if not str(s.get("path", "")).to_lower().ends_with(".c"):
		return
	if not cview.get("c", false) or str(cview.get("path", "")).get_file() != str(s["path"]).get_file():
		return                              # its c_view has not come yet
	var cp = mp.c_panel
	var al: Dictionary = cview.get("addr_line", {})
	var a0 := int(s["insn_addr"]) if s.get("in_insn", false) else int(s["pc"])
	var line = al.get(str(a0))
	# ▶ in the instruction list: on a0's row, if a0 is in the C
	var asm_marks := []
	var asm_line := ""
	var bad_lines := []           # instruction rows whose C line is not the line map's
	var it: TreeItem = cp.asm_tree.get_root().get_first_child() if cp.asm_tree.get_root() else null
	while it != null:
		var t := str(it.get_text(1))
		if t != "":                            # an instruction row (headings have no address)
			var a: int = h.num(t.trim_prefix("▶"))
			var wl := str(int(al[str(a)])) if al.has(str(a)) else "(not in addr_line)"
			if str(it.get_text(3)) != wl:
				bad_lines.append("%s shows line %s, map says %s" % [h.B.addr(a), it.get_text(3), wl])
			if t.begins_with("▶"):
				asm_marks.append(t)
				asm_line = str(it.get_text(3))
		it = it.get_next()
	h.expect("C tab", "instruction rows' C lines", "; ".join(PackedStringArray(bad_lines.slice(0, 3))), "")
	h.expect("C tab", "▶ instruction", ", ".join(PackedStringArray(asm_marks)), ("▶" + h.B.addr(a0)) if line != null else "")
	# ▶ in the C list: on that instruction's line
	var c_marks := []
	it = cp.c_tree.get_root().get_first_child() if cp.c_tree.get_root() else null
	while it != null:
		if str(it.get_text(1)).begins_with("▶"):
			c_marks.append(str(it.get_text(1)))
		it = it.get_next()
	h.expect("C tab", "▶ C line", ", ".join(PackedStringArray(c_marks)), ("▶%d" % int(line)) if line != null else "")
	if line != null:
		h.expect("C tab", "▶ C line = ▶ instruction's line", asm_line, str(int(line)))
	h.expect("C tab", "Variables", cp.vars_text.get_parsed_text(), _vars_text(h, s, a0, al))


## The Variables line for core 0 at `addr`, from the c_view message's
## variables, the state's registers and the program's labels.
func _vars_text(h, s: Dictionary, addr: int, al: Dictionary) -> String:
	var vs: Array = cview.get("variables", [])
	if vs.is_empty() or not al.has(str(addr)):
		return ""
	var fn := ""
	for row in h.B.program.get("listing", []):
		if int(row["addr"]) > addr:
			break
		var lb := str(row.get("label", ""))
		if lb != "" and not lb.begins_with("."):
			fn = lb
	if fn == "":
		return ""
	var regs: Array = s["regs"]
	var names := ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12", "sp", "lr", "pc"]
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
		if str(w.get("kind", "")) == "register":
			var i := names.find(str(w.get("reg", "")))
			if i >= 0:
				var x := int(regs[i]) & 0xFFFFFFFF
				val = " = %d" % (x - 0x100000000 if x >= 0x80000000 else x)
		parts.append("%s%s (%s)" % [v["name"], val, w.get("text", "")])
	if parts.is_empty():
		return "Variables of %s: none" % fn
	return "Variables of %s:  " % fn + "   ".join(parts)


# ── tabs ────────────────────────────────────────────────────────────────────

## Levels 2+: every other action with the Memory tab open, so its drawing is
## checked too; the tab the GUI chose comes back for the next one.
func _switch_tab(h, mp) -> void:
	var tabs: TabContainer = mp.tabs
	if h.L.current < 2 or tabs.is_tab_hidden(1):
		return
	if tabs.current_tab == 1:
		if _home >= 0 and _home != 1 and not tabs.is_tab_hidden(_home):
			tabs.current_tab = _home
		_home = -1
	else:
		_home = tabs.current_tab
		tabs.current_tab = 1
