extends RefCounted
## R1 checks (docs/internal/r1-r2-plan.md D1-D3) for the CPU diagram, the
## Cycle by cycle panel and the Walkthrough, Levels 3+.  Each is read back
## from what the panel drew or displays:
##   diagram      its draw list (diagram_view.gd describe(): every string
##                _draw drew, recorded by the call that drew it)
##   cycles       the state Label, the lit phase chip, the selected list row,
##                the instruction Label
##   walkthrough  the Tree row marked ▶ (its number and address cells)
## and compared with the backend state message.  The diagram shows each
## storage box's value DURING the shown cycle (before its clock edge) and
## what it loads at the edge as an "old → new" caption, so the reference
## for a box is the state with the shown cycle's own changes undone (the
## shown cycle is the newest one in s["history"]: the harness never picks
## an older one, so the inspector follows the latest).

const REG_NAMES := ["R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10",
	"R11", "R12", "SP", "LR", "PC"]
const BOX_OF := {"PC": "PC", "IR": "IR", "IR2": "IR2", "MAR": "MAR", "MDR": "MDR"}


func setup(_h, main) -> void:
	# snapshot mode: no pulse animation, so the bus value and the old → new
	# captions are drawn at once (while the pulse runs they wait for it)
	main.diagram.still = true


func check(h, main, s: Dictionary) -> void:
	if h.L.current < 3:
		return
	check_diagram(h, main, s)
	check_cycles(h, main, s)
	check_walk(h, main, s)


func _last(s: Dictionary):
	var hist: Array = s.get("history", [])
	return hist[hist.size() - 1] if hist.size() > 0 else null


func _has_sig(cy, sig: String) -> bool:
	if cy == null:
		return false
	for x in cy.get("signals", []):
		if str(x) == sig:
			return true
	return false


func _sig_starting(cy, pre: String) -> String:
	if cy == null:
		return ""
	for x in cy.get("signals", []):
		if str(x).begins_with(pre):
			return str(x)
	return ""


# ── CPU diagram ─────────────────────────────────────────────────────────────

func check_diagram(h, main, s: Dictionary) -> void:
	var dv = main.diagram
	if not h.visible_in_tree(dv):
		return
	var dl: Array = dv.describe()
	var val := {}      # name -> drawn text (role value)
	var edge := {}     # name -> drawn "old → new" caption
	var ctrl := {}     # control input id -> [text, on]
	var sig := {}      # gate signal -> on
	var bus_on = null
	for r in dl:
		match str(r.get("role", "")):
			"value":
				val[r["name"]] = str(r["text"])
			"edge":
				edge[r["name"]] = str(r["text"])
			"control":
				ctrl[r["name"]] = [str(r["text"]), bool(r["on"])]
			"signal":
				sig[r["name"]] = bool(r["on"])
			"bus":
				bus_on = bool(r["on"])
	var P := "diagram"
	if not val.has("state"):
		h.expect(P, "drawn at all (FSM state)", "nothing drawn", "a draw list")
		return
	var cy = _last(s)
	# values during the shown cycle: the state with that cycle's changes undone
	var after := {}
	for i in 16:
		after[REG_NAMES[i]] = int(s["regs"][i]) & 0xFFFFFFFF
	for f in ["N", "Z", "C", "V"]:
		after[f] = int(s["flags"][f])
	for k in s["datapath"]:
		after[k] = int(s["datapath"][k]) & 0xFFFFFFFF
	var during := after.duplicate()
	var first := {}    # name -> its first change this cycle
	if cy != null:
		for c in cy["changes"]:
			if str(c["kind"]) in ["reg", "flag", "datapath"] and not first.has(c["name"]):
				first[c["name"]] = c
				during[c["name"]] = int(c["old"]) & 0xFFFFFFFF
	# storage boxes
	for n in BOX_OF:
		var want: String = h.B.hex16(during.get(n, 0)) if n.begins_with("IR") else h.B.hex32(during.get(n, 0))
		h.expect(P, n + " box", val.get(n, "(not drawn)"), want)
	for i in 15:
		var nm: String = REG_NAMES[i]
		var t: String = val.get(nm, "(not drawn)")
		var parts := t.split(" ", false)
		h.expect(P, "regfile " + nm, ("%s=%08X" % [parts[0], h.num("0x" + parts[1])]) if parts.size() == 2 else t,
			"%s=%08X" % [nm, during[nm]])
	for f in ["N", "Z", "C", "V"]:
		h.expect(P, "flag " + f, val.get(f, "(not drawn)"), "%s%d" % [f, during[f]])
	# FSM
	if cy != null:
		h.expect(P, "FSM state", val["state"], cy["state"])
		h.expect(P, "FSM phase", val.get("phase", ""), cy["phase"])
	else:
		h.expect(P, "FSM state", val["state"], "next: " + str(s.get("next_state", "")))
	# the bus
	var bus_want = null if cy == null else cy.get("bus")
	h.expect(P, "bus lit", bus_on, bus_want != null)
	h.expect(P, "bus value", val.get("bus", "(none)"), "(none)" if bus_want == null else "bus = " + h.B.hex32(bus_want))
	# old → new captions: registers, flags, register file
	var cap := {}
	var reg_cap := "(none)"
	var flag_change := false
	if cy != null:
		for c in cy["changes"]:
			var nm := str(c["name"])
			var kind := str(c["kind"])
			if (kind == "datapath" and BOX_OF.has(nm)) or (kind == "reg" and nm == "PC"):
				if not cap.has(nm):
					var ir := nm.begins_with("IR")
					cap[nm] = "%s → %s" % [h.B.hex16(c["old"]) if ir else h.B.hex32(c["old"]),
						h.B.hex16(c["new"]) if ir else h.B.hex32(c["new"])]
			elif kind == "reg" and reg_cap == "(none)":
				reg_cap = "%s → %s" % [nm, h.B.hex32(c["new"])]
			elif kind == "flag":
				flag_change = true
	for n in BOX_OF:
		h.expect(P, n + " caption", edge.get(n, "(none)"), cap.get(n, "(none)"))
	h.expect(P, "regfile caption", edge.get("regfile", "(none)"), reg_cap)
	var fl := "(none)"
	if flag_change:
		var o := ""
		var nw := ""
		for f in ["N", "Z", "C", "V"]:
			o += str(during[f])
			nw += str(after[f])
		fl = "NZCV %s → %s" % [o, nw]
	h.expect(P, "flags caption", edge.get("flags", "(none)"), fl)
	# lit control signals: the buffers onto the bus and the select inputs
	for g in sig:
		h.expect(P, "signal " + g, sig[g], _has_sig(cy, g))
	var decode := cy != null and str(cy["state"]) == "DECODE"
	var aluk := _sig_starting(cy, "ALUK=")
	h.expect(P, "ALU operation", val.get("ALUK", "(none)"),
		aluk.substr(5) if aluk != "" and not decode else "(none)")
	for id in ctrl:
		h.expect(P, "control " + id, ctrl[id][0] if ctrl[id][1] else "(idle)", _ctrl_want(dv, id, cy))


## What a select input should carry for cycle `cy`, from its signals.
func _ctrl_want(dv, id: String, cy) -> String:
	if id == "sr2mux":
		if _has_sig(cy, "SR2MUX=IMM"):
			return "IMM"
		if _sig_starting(cy, "ADDR2MUX=") == "" and _sig_starting(cy, "SR2=") != "":
			return "REG"
		return "(idle)"
	var pre: String = dv.CTRLS[id][1]
	var x := _sig_starting(cy, pre)
	if x == "":
		return "(idle)"
	var v := x.substr(pre.length())
	if id == "alu":
		return "ALUK=" + v
	return "Align" if v.begins_with("Align") else v.get_slice("(", 0)


# ── Cycle by cycle ──────────────────────────────────────────────────────────

func check_cycles(h, main, s: Dictionary) -> void:
	var cp = main.cycle_panel
	if not h.visible_in_tree(cp):
		return
	var P := "cycles"
	var hist: Array = s["history"]
	var n := hist.size()
	var cy = _last(s)
	if cy == null:
		h.expect(P, "state", cp.state_label.text, "")
		h.expect(P, "instruction address", cp.insn_label.text.substr(0, 8).hex_to_int(), int(s["pc"]))
		return
	h.expect(P, "state", cp.state_label.text, "%d · %s" % [n - 1, cy["state"]])
	h.expect(P, "instruction address", cp.insn_label.text.substr(0, 8).hex_to_int(), int(hist[0]["insn_addr"]))
	if s.get("in_insn", false):
		h.expect(P, "instruction address = state's", int(hist[0]["insn_addr"]), int(s["insn_addr"]))
	# the cycle shown is the newest: as many as the CPU has run of this
	# instruction (in_insn), or all of it (finished)
	var idx := int(cp.state_label.text.get_slice(" ", 0))
	if s.get("in_insn", false):
		h.expect(P, "cycle index", idx + 1, int(s["cycle_index"]))
	else:
		h.expect(P, "cycle index", idx + 1, int(cy["total"]))
	var lit := []
	for p in cp.phase_chips:
		var chip: Label = cp.phase_chips[p]
		if chip.has_theme_color_override("font_color") and chip.get_theme_color("font_color") == Color.WHITE:
			lit.append(p)
	h.expect(P, "phase chip", ",".join(lit), cy["phase"])
	var sel: PackedInt32Array = cp.list.get_selected_items()
	if sel.size() != 1:
		h.expect(P, "selected row", sel.size(), 1)
	else:
		var parts: PackedStringArray = cp.list.get_item_text(sel[0]).split(" ", false)
		h.expect(P, "selected row", " ".join(parts.slice(0, 2)), "%d %s" % [n - 1, cy["state"]])
	var rows := n
	if s.get("in_insn", false) and int(cy["total"]) > n:
		rows = int(cy["total"])
	elif not s.get("in_insn", false):
		rows = n + 1                     # " 0  (next)  FETCH"
	h.expect(P, "rows", cp.list.item_count, rows)


# ── Walkthrough ─────────────────────────────────────────────────────────────

func check_walk(h, main, s: Dictionary) -> void:
	var wp = main.walk_panel
	if not h.visible_in_tree(wp) or not wp.is_open or wp._waiting or wp._wt.is_empty():
		return                          # its walkthrough is still on its way
	var P := "walkthrough"
	var steps: Array = wp._wt.get("steps", [])
	var marked := []                     # [step number shown, address shown]
	var it: TreeItem = wp.tree.get_root()
	it = it.get_first_child() if it != null else null
	while it != null:
		var t := it.get_text(1)
		if t.begins_with("▶"):
			marked.append([int(t.substr(1).strip_edges()), it.get_text(2).substr(0, 8).hex_to_int()])
		it = it.get_next()
	# the step the machine is on: the one being run, or between
	# instructions the next one; on the pipeline the one in Execute
	var pipe := str(s.get("machine", "multicycle")) == "m0plus"
	var n := int(s["steps"])
	var addr := int(s.get("insn_addr", -1))
	if not pipe and s.get("in_insn", false):
		n -= 1
	if pipe:
		var pv = s.get("pipe")
		var e = pv.get("E") if pv is Dictionary else null
		if e is Dictionary:
			n = int(e["seq"]) - 1 if e.get("seq") != null else n - 1
			addr = int(e.get("addr", -1))
	var row := n
	if steps.size() > 0 and steps[0] is Dictionary and steps[0].has("at"):
		row = 0                          # the last row starting at or before step n
		for i in steps.size():
			if int(steps[i]["at"]) <= n:
				row = i
		if n > int(steps[steps.size() - 1]["at"]):
			row = steps.size() - 1 + (n - int(steps[steps.size() - 1]["at"]))
	if row < 0 or row >= steps.size():
		h.expect(P, "▶ rows", marked.size(), 0)
		return
	if marked.size() != 1:
		h.expect(P, "▶ rows", marked.size(), 1)
		return
	h.expect(P, "▶ step", marked[0][0], row + 1)
	if not s.get("halted", false):
		h.expect(P, "▶ address", "%08X" % marked[0][1], "%08X" % addr)
