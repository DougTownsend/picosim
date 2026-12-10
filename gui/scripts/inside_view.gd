extends Control
## "Inside this block" (Stage 3): the gates of a
## datapath block for one bit, with the values of the cycle on the diagram,
## and its truth table with the current row lit.  The values come from the
## backend's `inside` command (picosim/inside.py); nothing is computed here.
##
## Blocks (as the guide's Building blocks page describes them):
##   SR2MUX           a 2-to-1 mux: NOT, two ANDs, an OR
##   ADDR1MUX, PCMUX  wider muxes: a decoder, one AND per input, an OR
##   ADDER            the address adder: one full adder, and the carry chain
##   ALU              the adder/subtractor or a logic gate for one bit, the
##                    output mux (which unit ALUK picks), and the flags
##   ADDR2MUX         the decoder mux again, with ten inputs
##   PC IR IR2 MAR MDR  a register bit: a 2-to-1 mux on the load enable
##                    feeding a D flip-flop
##   bus, Gate*       the tri-state buffers onto the bus
##   REGISTER FILE    the write decoder (DR AND LD.REG) and the read muxes
##
## What if: a click on a truth-table row asks the backend for that row
## (row_clicked); the view then says plainly that it is not what the CPU
## holds, greys this cycle's 32-bit values, and offers Back to now.

signal row_clicked(row: int)
signal back_to_now

const BLOCKS := ["sr2mux", "addr1mux", "addr2mux", "pcmux", "adder", "alu", "regfile",
	"pc", "ir", "ir2", "mar", "mdr", "bus", "gatePC", "gateAdder", "gateMDR", "gateALU", "gateVector"]

var data: Dictionary = {}
var font: Font
var mono: Font
var _row_rects: Array = []      # the truth table's rows as drawn (for clicks)
var _now_rect := Rect2()        # "Back to now"
var _topic_rect := Rect2()      # "Building block: …": opens the guide's Building blocks page


func _init() -> void:
	custom_minimum_size = Vector2(380, 300)
	mouse_filter = Control.MOUSE_FILTER_PASS
	tooltip_text = "Click a row of the truth table to see what the gates would do with those inputs (what if)"


func _gui_input(ev: InputEvent) -> void:
	if not (ev is InputEventMouseButton and ev.pressed and ev.button_index == MOUSE_BUTTON_LEFT):
		return
	if _now_rect.has_point(ev.position):
		back_to_now.emit()
		accept_event()
		return
	if _topic_rect.has_point(ev.position):
		get_tree().call_group("guide", "open", "blocks")
		accept_event()
		return
	for i in _row_rects.size():
		if (_row_rects[i] as Rect2).has_point(ev.position):
			row_clicked.emit(i)
			accept_event()
			return


func _what_if() -> bool:
	return bool(data.get("what_if", false))


func show_data(d: Dictionary) -> void:
	data = d
	queue_redraw()


func _col(key: String) -> Color:
	return Palette.c(key)


func _bit_col(v: int) -> Color:
	return _col("accent") if v == 1 else _col("muted")


func _text(p: Vector2, s: String, size: int, col: Color, f: Font = null) -> void:
	draw_string(f if f else font, p, s, HORIZONTAL_ALIGNMENT_LEFT, -1, size, col)


## Text wrapped to the view's width; returns the height it took.
func _para(p: Vector2, s: String, fsize: int, col: Color) -> float:
	var w := maxf(size.x - p.x - 8.0, 100.0)
	draw_multiline_string(font, p, s, HORIZONTAL_ALIGNMENT_LEFT, w, fsize, -1, col)
	return font.get_multiline_string_size(s, HORIZONTAL_ALIGNMENT_LEFT, w, fsize).y


## A wire: 1 is solid and thick, 0 is thin and dashed, so the difference
## does not rest on color alone.
func _wire(pts: PackedVector2Array, v: int) -> void:
	for i in pts.size() - 1:
		if v == 1:
			draw_line(pts[i], pts[i + 1], _bit_col(1), 3.0)
		else:
			draw_dashed_line(pts[i], pts[i + 1], _bit_col(0), 1.5, 5.0)


func _and_gate(at: Vector2, h: float, v: int) -> Vector2:
	var w := h * 0.6
	var col := _bit_col(v)
	var pts := PackedVector2Array([at + Vector2(w, h), at + Vector2(0, h), at, at + Vector2(w, 0)])
	draw_polyline(pts, col, 2.0)
	draw_arc(at + Vector2(w, h / 2), h / 2, -PI / 2, PI / 2, 24, col, 2.0)
	return at + Vector2(w + h / 2, h / 2)        # the output point


func _or_gate(at: Vector2, h: float, v: int) -> Vector2:
	var col := _bit_col(v)
	var w := h * 1.1
	var back := PackedVector2Array()
	var top := PackedVector2Array()
	var bot := PackedVector2Array()
	for i in 17:
		var t := float(i) / 16.0
		back.append(at + Vector2(h * 0.25 * sin(t * PI), t * h))
		top.append(at + Vector2(w * t, h * 0.5 * pow(t, 1.8)))
		bot.append(at + Vector2(w * t, h - h * 0.5 * pow(t, 1.8)))
	draw_polyline(back, col, 2.0)
	draw_polyline(top, col, 2.0)
	draw_polyline(bot, col, 2.0)
	return at + Vector2(w, h / 2)


func _xor_gate(at: Vector2, h: float, v: int) -> Vector2:
	var col := _bit_col(v)
	var extra := PackedVector2Array()
	for i in 17:
		var t := float(i) / 16.0
		extra.append(at + Vector2(-7 + h * 0.25 * sin(t * PI), t * h))
	draw_polyline(extra, col, 2.0)
	return _or_gate(at, h, v)


func _not_gate(at: Vector2, h: float, v: int) -> Vector2:
	var col := _bit_col(v)
	var w := h * 0.8
	draw_polyline(PackedVector2Array([at, at + Vector2(w, h / 2), at + Vector2(0, h), at]), col, 2.0)
	draw_arc(at + Vector2(w + 4, h / 2), 4, 0, TAU, 12, col, 2.0)
	return at + Vector2(w + 8, h / 2)


func _draw() -> void:
	if font == null:
		font = get_theme_default_font()
	if mono == null:
		mono = font
	var fg := _col("text")
	var dim := _col("muted")
	_topic_rect = Rect2()
	if data.is_empty():
		_text(Vector2(8, 20), "Loading…", 14, dim)
		return
	if not data.get("ok", false):
		var hh0 := _para(Vector2(8, 20), str(data.get("why", "")), 13, dim)
		custom_minimum_size.y = hh0 + 30
		return
	var bit := int(data["bit"])
	_row_rects = []
	_now_rect = Rect2()
	var y := 8.0
	if _what_if():
		y = _banner(y)
	# header: which cycle, which bit is drawn
	var width := int(data.get("width", 32))
	# "N copies" only where each bit really has its own gates (not a wire,
	# a one-block unit, or the register file's shared decoder)
	var copies := bool(data.get("copies", true)) and str(data.get("kind", "")) != "regfile"
	y += _para(Vector2(8, y + 14), "%s in %s%s · bit %d of %d%s" % [
		data["name"], data["state"], " (its last use)" if data.get("used_cycle", false) else "", bit,
		width, (" (the block is %d copies of these gates)" % width) if copies else ""], 13, fg) + 8.0
	match str(data.get("kind", "mux2")):
		"mux2":
			y = _draw_mux2(y)
		"muxn":
			y = _draw_muxn(y)
		"adder":
			y = _draw_adder(y)
		"alu":
			y = _draw_alu(y)
		"register":
			y = _draw_register(y)
		"bus":
			y = _draw_bus(y)
		"regfile":
			y = _draw_regfile(y)
	# the kind of building block, as a link to the guide page about it
	var topic := str(data.get("topic", "")) + "  (guide ▸)"
	_text(Vector2(8, y + 6), topic, 11, _col("accent"))
	_topic_rect = Rect2(8, y - 6, font.get_string_size(topic, HORIZONTAL_ALIGNMENT_LEFT, -1, 11).x, 16)
	if data.get("table", []).size() > 0:
		_text(Vector2(8, y + 22), "Click any row of the table: what would the gates do with those inputs?", 11, dim)
		y += 16
	custom_minimum_size.y = y + 16


## The what-if banner: in words, not color alone.  Returns the y below it.
func _banner(y: float) -> float:
	var w := maxf(size.x - 16.0, 200.0)
	var note := str(data.get("what_if_note", ""))
	var msg := "WHAT IF: these gates show the row you clicked, not what the CPU holds. The CPU is on the row marked ◀ now; the 32-bit values below are still this cycle's."
	if note != "":
		msg += " " + note
	var th := font.get_multiline_string_size(msg, HORIZONTAL_ALIGNMENT_LEFT, w - 12, 12).y
	var r := Rect2(6, y, w, th + 34)
	draw_rect(r, Color(_col("yellow"), 0.14))
	draw_rect(r, _col("yellow"), false, 2.0)
	draw_multiline_string(font, Vector2(12, y + 16), msg, HORIZONTAL_ALIGNMENT_LEFT, w - 12, 12, -1, _col("text"))
	var link := "↩ Back to now"
	var ly := y + th + 26
	_text(Vector2(12, ly), link, 13, _col("accent"))
	var lw := font.get_string_size(link, HORIZONTAL_ALIGNMENT_LEFT, -1, 13).x
	draw_line(Vector2(12, ly + 3), Vector2(12 + lw, ly + 3), _col("accent"), 1.0)
	_now_rect = Rect2(8, ly - 15, lw + 10, 22)
	return r.end.y + 6


## The 32-bit values in and out, one line each; returns the y below them.
func _values(y: float, lines: Array) -> float:
	var col := _col("muted")
	if _what_if():
		col = Color(col, 0.45)
		_text(Vector2(8, y + 12), "this cycle (not the what-if):", 11, col)
		y += 15
	for l in lines:
		_text(Vector2(8, y + 12), str(l), 12, col, mono)
		y += 16
	return y + 4


func _hexv(v) -> String:
	return "— (not driven)" if v == null else Backend.hex32(v)


func _draw_mux2(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var sl: Dictionary = data["slice"]
	var names: Array = data["inputs"]
	var vals: Array = data["values"]
	var top := _values(y0, ["input0  %s = %s" % [names[0], _hexv(vals[0])],
		"input1  %s = %s" % [names[1], _hexv(vals[1])],
		"select %s = %d   output = %s" % [data["select_name"], int(data["select"]), Backend.hex32(data["out"])]])
	var s_y := _mux2_gates(top, sl, ["input0", "input1", "select", "output"])
	var rows := []
	for r in data["table"]:
		rows.append("  %d      %d      %d    │   %d" % [r["s"], r["i0"], r["i1"], r["out"]])
	return _table(s_y + 30.0, str(data["formula"]), "select input0 input1 │ output", rows, int(data["row"]))


## A 2-to-1 mux for one bit: NOT, two ANDs, an OR.  `labels`: input0,
## input1, select, output.  Returns the select line's y.
func _mux2_gates(top: float, sl: Dictionary, labels: Array) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var h := 34.0
	var x_in := 70.0
	var s_y := top + 150.0
	var i0_y := top + 20.0
	var i1_y := top + 95.0
	_text(Vector2(8, i0_y + 4), "%s %d" % [labels[0], sl["i0"]], 12, fg, mono)
	_text(Vector2(8, i1_y + 4), "%s %d" % [labels[1], sl["i1"]], 12, fg, mono)
	_text(Vector2(8, s_y + 4), "%s %d" % [labels[2], sl["s"]], 12, fg, mono)
	var not_at := Vector2(x_in + 30, s_y - 34)
	var not_out := _not_gate(not_at, 24, sl["not_s"])
	var and0_at := Vector2(x_in + 120, i0_y - 6)
	var and1_at := Vector2(x_in + 120, i1_y - 6)
	_wire(PackedVector2Array([Vector2(x_in, s_y), Vector2(x_in + 15, s_y), Vector2(x_in + 15, not_at.y + 12), not_at + Vector2(0, 12)]), sl["s"])
	_wire(PackedVector2Array([Vector2(x_in + 15, s_y), Vector2(x_in + 100, s_y), Vector2(x_in + 100, and1_at.y + h - 8), and1_at + Vector2(0, h - 8)]), sl["s"])
	_wire(PackedVector2Array([not_out, Vector2(not_out.x + 10, not_out.y), Vector2(not_out.x + 10, and0_at.y + h - 8), and0_at + Vector2(0, h - 8)]), sl["not_s"])
	_wire(PackedVector2Array([Vector2(x_in, i0_y), and0_at + Vector2(0, 8)]), sl["i0"])
	_wire(PackedVector2Array([Vector2(x_in, i1_y), and1_at + Vector2(0, 8)]), sl["i1"])
	var a0 := _and_gate(and0_at, h, sl["and0"])
	var a1 := _and_gate(and1_at, h, sl["and1"])
	var or_at := Vector2(x_in + 210, (i0_y + i1_y) / 2 - h / 2 + 4)
	_wire(PackedVector2Array([a0, Vector2(a0.x + 12, a0.y), Vector2(a0.x + 12, or_at.y + 9), or_at + Vector2(6, 9)]), sl["and0"])
	_wire(PackedVector2Array([a1, Vector2(a1.x + 12, a1.y), Vector2(a1.x + 12, or_at.y + h - 9), or_at + Vector2(6, h - 9)]), sl["and1"])
	var o := _or_gate(or_at, h, sl["out"])
	_wire(PackedVector2Array([o, o + Vector2(30, 0)]), sl["out"])
	if labels[3] != "":
		_text(o + Vector2(34, 4), "%s %d" % [labels[3], sl["out"]], 12, fg, mono)
	_mux_out = o
	_text(Vector2(x_in + 115, i0_y - 12), "AND", 11, dim)
	_text(Vector2(x_in + 115, i1_y - 12), "AND", 11, dim)
	_text(Vector2(or_at.x, or_at.y - 6), "OR", 11, dim)
	_text(Vector2(not_at.x, not_at.y - 6), "NOT", 11, dim)
	return s_y


var _mux_out := Vector2.ZERO    # where _mux2_gates' output wire starts


## A register bit: the load-enable mux in front of a D flip-flop.
func _draw_register(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var sl: Dictionary = data["slice"]
	var w := int(data["width"])
	var hx := func(v): return "— (not driven)" if v == null else ("0x%04X" % int(v) if w == 16 else Backend.hex32(v))
	var top := _values(y0, ["Q (what %s holds now) = %s" % [data["name"], hx.call(data["q"])],
		"D (the value at its input) = %s" % hx.call(data["d"]),
		"%s = %d   at the clock edge Q becomes %s" % [data["ld_name"], int(data["ld"]), hx.call(data["next"])]])
	var s_y := _mux2_gates(top, sl, ["Q now", "D", str(data["ld_name"]), ""])
	# the D flip-flop the mux feeds, and Q fed back to input0
	var o := _mux_out
	var ff := Rect2(o.x + 30, o.y - 28, 70, 56)
	_wire(PackedVector2Array([o, Vector2(ff.position.x, o.y)]), sl["out"])
	draw_rect(ff, fg, false, 2.0)
	_text(ff.position + Vector2(8, 18), "D flip-", 11, fg)
	_text(ff.position + Vector2(8, 32), "flop", 11, fg)
	var ck := ff.position + Vector2(0, 44)
	draw_polyline(PackedVector2Array([ck + Vector2(0, -5), ck + Vector2(8, 0), ck + Vector2(0, 5)]), fg, 1.5)
	_text(Vector2(ff.position.x - 6, ff.end.y + 14), "at the clock edge", 10, dim)
	# under the box: beside it the text runs off a narrow card
	_text(Vector2(ff.position.x - 6, ff.end.y + 28), "Q becomes %d" % int(sl["out"]), 11, dim)
	var q_out := Vector2(ff.end.x, o.y)
	var qnow := int(sl["i0"])
	_wire(PackedVector2Array([q_out, q_out + Vector2(18, 0)]), qnow)
	_text(q_out + Vector2(4, -6), "Q %d" % qnow, 11, fg, mono)
	var rows := []
	for r in data["table"]:
		rows.append("  %d    %d    %d  │   %d" % [r["s"], r["i0"], r["i1"], r["out"]])
	return _table(s_y + 40.0, str(data["formula"]), " LD  Q now D  │ Q after", rows, int(data["row"]))


## A bit that may be Z (off) or X (two drivers disagree), as text.
func _zb(v) -> String:
	if typeof(v) == TYPE_STRING:
		return v
	return str(int(v))


## A tri-state buffer: triangle with the enable from above.
func _tri(at: Vector2, h: float, en: int, out) -> Vector2:
	var col := _bit_col(1 if (en == 1) else 0)
	var w := h * 0.9
	draw_polyline(PackedVector2Array([at, at + Vector2(w, h / 2), at + Vector2(0, h), at]), col, 2.0)
	_wire(PackedVector2Array([at + Vector2(w / 2, h / 4 - 12), at + Vector2(w / 2, h / 4)]), en)
	return at + Vector2(w, h / 2)


func _draw_bus(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var gates: Array = data["gates"]
	var bit := int(data["bit"])
	var bb = data["bus_bit"]
	var top := _values(y0, ["bus = %s" % (Backend.hex32(data["out"]) if data["out"] != null else "Z (nothing drives it)")])
	var bus_x := 330.0
	var row_h := 40.0
	var y := top + 18.0
	draw_line(Vector2(bus_x, y - 8), Vector2(bus_x, y + row_h * gates.size()), _col("text"), 3.0)
	_text(Vector2(bus_x - 14, y - 12), "BUS", 11, dim)
	for i in gates.size():
		var g: Dictionary = gates[i]
		var gy := y + row_h * i + 8
		var focus := i == int(data["focus_index"])
		if focus:
			draw_rect(Rect2(4, gy - 14, bus_x - 6, row_h - 2), Color(_col("accent"), 0.12))
		var dtxt := ("%d" % int(g["data"])) if g["driven"] else "–"
		_text(Vector2(8, gy + 8), "%s  in %s" % [g["name"], dtxt], 12, fg if focus else dim, mono)
		if not bool(g.get("drawn", true)):     # GateSYS: in the model, not on the diagram
			_text(Vector2(8, gy + 21), "(not drawn on the diagram)", 10, dim)
		var at := Vector2(200, gy - 6)
		_wire(PackedVector2Array([Vector2(150, gy + 4), at + Vector2(0, 10)]), int(g["data"]))
		var o := _tri(at, 20, int(g["en"]), g["out"])
		_text(Vector2(at.x - 46, at.y - 4), "en %d" % int(g["en"]), 10, dim)
		var outv = g["out"]
		if str(outv) == "Z":
			draw_dashed_line(o, Vector2(bus_x - 4, o.y), Color(_col("muted"), 0.5), 1.0, 3.0)
			_text(o + Vector2(10, -4), "Z (off)", 10, dim)
		else:
			_wire(PackedVector2Array([o, Vector2(bus_x, o.y)]), int(outv))
			_text(o + Vector2(10, -4), "drives %d" % int(outv), 10, fg)
	y += row_h * gates.size() + 10
	var btxt := "bus bit %d = %s" % [bit, _zb(bb)]
	if str(bb) == "Z":
		btxt += ": no buffer is enabled, so nothing drives the bus this cycle"
	elif str(bb) == "X":
		btxt += ": two buffers disagree, so it is not a valid 0 or 1"
	elif int(data["drivers"]) == 1:
		btxt += ": exactly one buffer drives it, as the control unit ensures"
	y += _para(Vector2(8, y + 4), btxt, 12, fg) + 6
	var rows := []
	for r in data["table"]:
		rows.append("  %d     %d    │   %s" % [r["en"], r["data"], _zb(r["out"])])
	var focus_name := str(gates[int(data["focus_index"])]["name"])
	return _table(y + 10, str(data["formula"]), " enable input │ output   (%s)" % focus_name, rows, int(data["row"]))


func _draw_regfile(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var sl: Dictionary = data["slice"]
	var regs: Array = data["regs"]
	var bit := int(data["bit"])
	var names := ["R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R12", "SP", "LR"]
	var lines := []
	var drc = data.get("dr_code")
	if int(sl["ld"]) == 1 and sl.get("dr_bits") != null:
		var code := ""
		for b in sl["dr_bits"]:
			code += str(int(b))
		lines.append("write: DR = %s (code %s), LD.REG = 1" % [names[int(data["row"])] if int(data["row"]) < 15 else "PC", code])
	else:
		lines.append(str(data.get("write_note", "LD.REG = 0: nothing is written")))
	for port in ["SR1", "SR2"]:
		var rd: Dictionary = sl["reads"]
		if rd.has(port):
			lines.append("read: %s = %s → %s" % [port, rd[port]["reg"], Backend.hex32(rd[port]["value"])])
	var top := _values(y0, lines)
	# decoder (left), one AND per register with LD.REG, the registers, read marks
	var rh := 17.0
	var y := top + 26.0
	var dec := Rect2(8, y, 52, rh * 15)
	draw_rect(dec, _col("muted"), false, 2.0)
	_text(dec.position + Vector2(4, 14), "DR", 10, dim)
	_text(dec.position + Vector2(4, 28), "decoder", 9, dim)
	_text(dec.position + Vector2(4, 42), "4 → 16", 9, dim)
	var ld_x := 78.0
	_wire(PackedVector2Array([Vector2(ld_x, y - 10), Vector2(ld_x, y + rh * 15)]), int(sl["ld"]))
	_text(Vector2(ld_x - 18, y - 12), "LD.REG %d" % int(sl["ld"]), 10, dim)
	var reads: Dictionary = sl["reads"]
	for i in 15:
		var ry := y + rh * i + rh / 2
		var line := int(sl["lines"][i])
		var en := int(sl["enables"][i])
		_wire(PackedVector2Array([Vector2(dec.end.x, ry - 3), Vector2(92, ry - 3)]), line)
		var ao := _and_gate(Vector2(92, ry - 7), 12, en)
		_wire(PackedVector2Array([ao, Vector2(124, ao.y)]), en)
		var marks := ""
		for port in ["SR1", "SR2"]:
			if reads.has(port) and str(reads[port]["reg"]) == names[i]:
				marks += " ◀ " + port
		var hi := en == 1 or marks != ""
		if hi:
			draw_rect(Rect2(124, ry - 9, size.x - 132, rh - 1), Color(_col("accent"), 0.15))
		_text(Vector2(128, ry + 4), "%-3s %s  bit %d = %d%s%s" % [names[i], Backend.hex32(regs[i]), bit,
			int(sl["bits"][i]), "  loads at the edge" if en == 1 else "", marks], 11, fg if hi else dim, mono)
	y += rh * 15 + 10
	for port in ["SR1", "SR2"]:
		if reads.has(port):
			var r: Dictionary = reads[port]
			y += _para(Vector2(8, y + 4), "%s read mux: select %s → bit %d = %d" % [port, r["reg"], bit, int(r["bit"])], 12, fg)
	var rows := []
	for r in data["table"]:
		var code := ""
		for b in r["code"]:
			code += str(int(b))
		rows.append("  %s   │ line %2d = 1  (%s)" % [code, int(r["line"]), r["reg"]])
	return _table(y + 14, str(data["formula"]), "  DR    │ decoder output", rows, int(data["row"]))


## A truth table with the current row lit; returns the y below it.
func _table(ty: float, formula: String, head: String, rows: Array, cur: int) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	ty += _para(Vector2(8, ty), formula, 12, fg)
	ty += 4
	_text(Vector2(8, ty), head, 12, dim, mono)
	var live := int(data.get("live_row", cur)) if _what_if() else cur
	var w := maxf(size.x - 14.0, 300.0)
	for r in rows.size():
		var line: String = rows[r]
		var rr := Rect2(6, ty + 4 + 15 * r, w, 15)
		_row_rects.append(rr)
		if r == live:
			draw_rect(rr, Color(_col("accent"), 0.2))
			line += "   ◀ now"
		if _what_if() and r == cur:
			draw_rect(rr, _col("text"), false, 1.5)
			line += "   ◀ what if"
		_text(Vector2(8, ty + 16 + 15 * r), line, 12, fg if (r == cur or r == live) else dim, mono)
	return ty + 16 + 15 * rows.size()


func _draw_muxn(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var sl: Dictionary = data["slice"]
	var names: Array = data["inputs"]
	var vals: Array = data["values"]
	var n := names.size()
	var lines := []
	for i in n:
		lines.append("input%d  %s = %s" % [i, names[i], _hexv(vals[i])])
	lines.append("select %s=%s (code %d)" % [data["select_name"], data["selected"], int(data["select"])])
	lines.append("output = %s" % Backend.hex32(data["out"]))
	var top := _values(y0, lines)
	top += _para(Vector2(8, top + 10), str(data["codes_note"]), 11, dim) + 6
	# decoder on the left, one AND per input, an OR on the right
	var sel_bits: Array = sl["select"]
	var dec_lines: Array = sl["lines"]
	var ins: Array = sl["ins"]
	var ands: Array = sl["ands"]
	# more inputs: shorter gates, rows still far enough apart for two labels;
	# the inputs' names are drawn only when few (else the list above names them)
	var row_h := 46.0 if n <= 4 else 40.0
	var gh := 30.0 if n <= 4 else 22.0
	var ax := 165.0                      # the AND column
	var named := n <= 4
	var dec := Rect2(8, top + 6, 64, row_h * n - 10)
	draw_rect(dec, _col("muted"), false, 2.0)
	_text(Vector2(dec.position.x + 6, dec.position.y + 16), "DECODER", 10, dim)
	_text(Vector2(dec.position.x + 6, dec.position.y + 30), "%d → %d" % [sel_bits.size(), n], 10, dim)
	# select bits into the decoder, from below
	for j in sel_bits.size():
		var x := dec.position.x + 14 + 36 * j
		var yb := dec.end.y + 22
		_wire(PackedVector2Array([Vector2(x, yb), Vector2(x, dec.end.y)]), int(sel_bits[j]))
		_text(Vector2(x - 8, yb + 14), "s%d=%d" % [sel_bits.size() - 1 - j, int(sel_bits[j])], 11, fg, mono)
	var or_h := clampf(row_h * n - 50, 40.0, 70.0)
	var or_at := Vector2(ax + 85, top + 6 + (row_h * n - 10) / 2 - or_h / 2)
	for i in n:
		var yy := top + 6 + row_h * i + 12
		# decoder line i to AND i
		var and_at := Vector2(ax, yy - 8)
		_text(Vector2(dec.end.x + 4, yy - 4), "line %d" % i, 10, dim)
		_wire(PackedVector2Array([Vector2(dec.end.x, yy), Vector2(and_at.x, yy)]), int(dec_lines[i]))
		# input i to AND i
		_text(Vector2(dec.end.x + 8, yy + gh - 4), "in%d %d" % [i, int(ins[i])], 11, fg, mono)
		_wire(PackedVector2Array([Vector2(dec.end.x + 62, and_at.y + gh - 8), and_at + Vector2(0, gh - 8)]), int(ins[i]))
		var ao := _and_gate(and_at, gh, ands[i])
		var oy := or_at.y + 8 + (or_h - 16) * (float(i) / maxf(n - 1, 1))
		_wire(PackedVector2Array([ao, Vector2(ao.x + 14, ao.y), Vector2(ao.x + 14, oy), Vector2(or_at.x + 6, oy)]), ands[i])
		if named:
			_text(Vector2(and_at.x + 2, and_at.y - 3), names[i], 10, dim)
	var o := _or_gate(or_at, or_h, sl["out"])
	_wire(PackedVector2Array([o, o + Vector2(18, 0)]), sl["out"])
	_text(o + Vector2(22, 4), "output %d" % sl["out"], 12, fg, mono)
	var rows := []
	for r in data["table"]:
		var code := ""
		for b in r["code"]:
			code += str(int(b))
		rows.append("  %s      line %d   │  %s" % [code, int(r["line"]), r["passes"]])
	return _table(top + row_h * n + 50, str(data["formula"]), "select   decoder  │  output = ", rows, int(data["row"]))


## One full adder: XOR, XOR (the sum); AND, AND, OR (the carry out).
## Returns the y below it.
func _fa_gates(top: float, fa: Dictionary, a_label: String, b_label: String) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var h := 30.0
	var a_y := top + 18.0
	var b_y := top + 48.0
	var c_y := top + 120.0
	_text(Vector2(8, a_y + 4), "%s %d" % [a_label, fa["a"]], 12, fg, mono)
	_text(Vector2(8, b_y + 4), "%s %d" % [b_label, fa["b"]], 12, fg, mono)
	_text(Vector2(8, c_y + 4), "carry in %d" % fa["cin"], 12, fg, mono)
	var x1 := Vector2(130, a_y - 4)
	_wire(PackedVector2Array([Vector2(60, a_y), Vector2(x1.x - 6, a_y)]), fa["a"])
	_wire(PackedVector2Array([Vector2(60, b_y), Vector2(100, b_y), Vector2(100, a_y + 22), Vector2(x1.x - 6, a_y + 22)]), fa["b"])
	var x1o := _xor_gate(x1, h, fa["xor1"])
	var x2 := Vector2(250, a_y + 6)
	_wire(PackedVector2Array([x1o, Vector2(x2.x - 6, x1o.y)]), fa["xor1"])
	_wire(PackedVector2Array([Vector2(100, c_y), Vector2(225, c_y), Vector2(225, x2.y + 22), Vector2(x2.x - 6, x2.y + 22)]), fa["cin"])
	var so := _xor_gate(x2, h, fa["sum"])
	_wire(PackedVector2Array([so, so + Vector2(20, 0)]), fa["sum"])
	_text(so + Vector2(24, 4), "sum %d" % fa["sum"], 12, fg, mono)
	_text(Vector2(x1.x, x1.y - 4), "XOR", 10, dim)
	_text(Vector2(x2.x, x2.y - 4), "XOR", 10, dim)
	# carry: (a AND b) OR (carry-in AND (a XOR b))
	var g_at := Vector2(160, b_y + 20)
	var p_at := Vector2(160, c_y - 8)
	_wire(PackedVector2Array([Vector2(80, a_y), Vector2(80, g_at.y + 8), g_at + Vector2(0, 8)]), fa["a"])
	_wire(PackedVector2Array([Vector2(100, b_y), Vector2(100, g_at.y + 22), g_at + Vector2(0, 22)]), fa["b"])
	_wire(PackedVector2Array([x1o + Vector2(8, 0), Vector2(x1o.x + 8, p_at.y + 8), Vector2(p_at.x - 4, p_at.y + 8)]), fa["xor1"])
	_wire(PackedVector2Array([Vector2(140, c_y), Vector2(140, p_at.y + 22), p_at + Vector2(0, 22)]), fa["cin"])
	var go := _and_gate(g_at, h, fa["and1"])
	var po := _and_gate(p_at, h, fa["and2"])
	var or_at := Vector2(280, (g_at.y + p_at.y) / 2)
	_wire(PackedVector2Array([go, Vector2(go.x + 12, go.y), Vector2(go.x + 12, or_at.y + 8), or_at + Vector2(6, 8)]), fa["and1"])
	_wire(PackedVector2Array([po, Vector2(po.x + 12, po.y), Vector2(po.x + 12, or_at.y + h - 8), or_at + Vector2(6, h - 8)]), fa["and2"])
	var co := _or_gate(or_at, h, fa["cout"])
	_wire(PackedVector2Array([co, co + Vector2(20, 0)]), fa["cout"])
	_text(co + Vector2(24, 4), "carry out %d" % fa["cout"], 12, fg, mono)
	_text(Vector2(g_at.x, g_at.y - 3), "AND", 10, dim)
	_text(Vector2(p_at.x, p_at.y + h + 11), "AND", 10, dim)   # below: above it touches the first AND
	_text(Vector2(or_at.x, or_at.y - 3), "OR", 10, dim)
	return c_y + 44


func _draw_adder(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var fa: Dictionary = data["slice"]
	var vals: Array = data["values"]
	var names: Array = data["input_names"]
	var bit := int(data["bit"])
	var top := _values(y0, ["a = %s   %s" % [Backend.hex32(vals[0]), names[0]],
		"b = %s   %s" % [Backend.hex32(vals[1]), names[1]],
		"sum = %s" % Backend.hex32(data["out"])])
	top = _carry_row(top, data["carries"], bit)
	if str(data.get("carry_note", "")) != "":
		top += _para(Vector2(8, top + 4), str(data["carry_note"]), 11, dim) + 4
	var c_y := _fa_gates(top, fa, "a%d" % bit, "b%d" % bit)
	var rows := []
	for r in data["table"]:
		rows.append("  %d  %d    %d    │   %d     %d" % [r["a"], r["b"], r["cin"], r["sum"], r["cout"]])
	return _table(c_y, str(data["formula"]), "  a  b  carry │  sum  carry", rows, int(data["row"]))


## The carry chain as a row of bits, the drawn bit boxed; returns the y below.
func _carry_row(top: float, carries: Array, bit: int) -> float:
	var chain := ""
	for i in range(31, -1, -1):
		chain += str(int(carries[i]))
		if i % 4 == 0 and i > 0:
			chain += " "
	var ccol := Color(_col("text"), 0.45) if _what_if() else _col("text")
	_text(Vector2(8, top + 12), "carry into bits 31…0%s:" % (" (this cycle)" if _what_if() else ""), 12, _col("muted"))
	_text(Vector2(8, top + 28), chain, 12, ccol, mono)
	var pos := 31 - bit
	var col_idx := pos + pos / 4
	var x0 := mono.get_string_size(chain.substr(0, col_idx), HORIZONTAL_ALIGNMENT_LEFT, -1, 12).x
	var cw := mono.get_string_size(chain.substr(col_idx, 1), HORIZONTAL_ALIGNMENT_LEFT, -1, 12).x
	draw_rect(Rect2(8 + x0 - 1, top + 16, cw + 2, 16), _col("accent"), false, 1.5)
	return top + 44


func _draw_alu(y0: float) -> float:
	var fg := _col("text")
	var dim := _col("muted")
	var vals: Array = data["values"]
	var bit := int(data["bit"])
	var fl: Dictionary = data.get("flags", {})
	var flag_txt := ""
	for k in ["N", "Z", "C", "V"]:
		if fl.has(k):
			flag_txt += "%s=%d " % [k, int(fl[k])]
	var top := _values(y0, ["ALUK = %s" % data["op"],
		# one value a line: the card is narrow, and a line in this font does not wrap
		"a = %s (from the %s)" % [Backend.hex32(vals[0]), str(data.get("a_from", "ALU A input register"))],
		"b = %s" % Backend.hex32(vals[1]),
		"result = %s   flags it makes: %s" % [Backend.hex32(data["out"]), flag_txt if flag_txt != "" else "none"]])
	# input a's select (decoded from ALUK=PASS and SR1, no signal of its own)
	if str(data.get("a_select", "")) != "":
		top += _para(Vector2(8, top + 12), str(data["a_select"]), 11, dim) + 4
	# the output mux: ALUK picks one unit's result
	_text(Vector2(8, top + 12), "Output mux (ALUK picks the unit):", 12, dim)
	top += 16
	for u in data["units"]:
		var on := bool(u["on"])
		if on:
			draw_rect(Rect2(6, top + 2, 340, 16), Color(_col("accent"), 0.2))
		_text(Vector2(14, top + 14), ("▶ " if on else "   ") + "%s  (%s)" % [u["name"], u["ops"]], 11, fg if on else dim)
		top += 16
	top += 8
	match str(data["unit"]):
		"adder":
			var inv := int(data["invert"])
			var sl: Dictionary = data["slice"]
			top += _para(Vector2(8, top + 12), "Adder/subtractor, bit %d: b%d = %d goes through XOR with %d (%s), giving %d; carry into bit 0 is %s%s." % [
				bit, bit, int(data["b_in"]), inv, "NOT b, to subtract" if inv == 1 else "b unchanged",
				int(sl["b"]), str(data["cin_from"]), "" if bool(data["a_used"]) else "; a is 0 (NEG = 0 - b)"], 12, fg) + 6
			top = _carry_row(top, data["carries"], bit)
			var c_y := _fa_gates(top, sl, "a%d" % bit, "b'%d" % bit)
			var gf: Dictionary = data["gate_flags"]
			var cs: Array = data["carries"]
			var fy := c_y + 4
			for line in ["N = result bit 31 = %d" % int(gf["N"]),
					"Z = NOR of all 32 result bits = %d" % int(gf["Z"]),
					"C = carry out of bit 31 = %d" % int(gf["C"]),
					"V = carry into bit 31 XOR carry out of bit 31 = %d XOR %d = %d" % [int(cs[31]), int(cs[32]), int(gf["V"])]]:
				_text(Vector2(8, fy + 12), line, 12, fg, mono)
				fy += 16
			# V from the sign bits: the same answer another way
			var vt: Dictionary = data.get("v_signs", {})
			if not vt.is_empty():
				fy += _para(Vector2(8, fy + 4), "From the sign bits: V = NOT(a31 XOR b'31) AND (a31 XOR result31) = NOT(%d XOR %d) AND (%d XOR %d) = %d. Both forms always agree: two numbers of the same sign gave a result of the other sign." % [
					int(vt["a31"]), int(vt["b31"]), int(vt["a31"]), int(vt["r31"]), int(vt["v"])], 12, fg) + 4
			var rows := []
			for r in data["table"]:
				rows.append("  %d  %d    %d    │   %d     %d" % [r["a"], r["b"], r["cin"], r["sum"], r["cout"]])
			return _table(fy + 22, str(data["formula"]), "  a  b' carry │  sum  carry", rows, int(data["row"]))
		"logic":
			var sl2: Dictionary = data["slice"]
			var g := str(data["gate"])
			var wire := g == "wire"     # MOV: no gate, each result bit is a wire from b
			top += _para(Vector2(8, top + 12), ("Logic unit, bit %d: MOV has no gate. Each result bit is a wire from b." % bit) if wire
				else ("Logic unit, bit %d: one %s gate per bit." % [bit, g]), 12, fg) + 10
			var h := 34.0
			var at := Vector2(140, top + 10)
			_text(Vector2(8, top + 22), "a%d %d" % [bit, int(sl2["a"])], 12, fg, mono)
			_text(Vector2(8, top + 42), "b%d %d" % [bit, int(sl2["b"])], 12, fg, mono)
			_wire(PackedVector2Array([Vector2(60, top + 18), at + Vector2(0, 8)]), int(sl2["a"]))
			_wire(PackedVector2Array([Vector2(60, top + 38), Vector2(110, top + 38), Vector2(110, at.y + h - 8), at + Vector2(0, h - 8)]), int(sl2["b"]))
			var o := at + Vector2(60, h / 2)
			match g:
				"AND", "AND NOT":
					o = _and_gate(at, h, int(sl2["out"]))
				"OR":
					o = _or_gate(at, h, int(sl2["out"]))
				"XOR":
					o = _xor_gate(at, h, int(sl2["out"]))
				"NOT":
					o = _not_gate(at + Vector2(0, 6), 24, int(sl2["out"]))
				_:
					draw_line(at + Vector2(0, h - 8), o, _bit_col(int(sl2["out"])), 2.0)
			_text(Vector2(at.x, at.y - 3), g + (" (b through NOT first)" if g == "AND NOT" else ""), 10, dim)
			_wire(PackedVector2Array([o, o + Vector2(24, 0)]), int(sl2["out"]))
			_text(o + Vector2(28, 4), "result bit %d" % int(sl2["out"]), 12, fg, mono)
			var gf2: Dictionary = data["gate_flags"]
			var ty := top + h + 30
			_text(Vector2(8, ty), "N = result bit 31 = %d    Z = NOR of all 32 result bits = %d" % [int(gf2["N"]), int(gf2["Z"])], 12, fg, mono)
			var rows2 := []
			for r in data["table"]:
				rows2.append("  %d  %d  │   %d" % [r["a"], r["b"], r["out"]])
			return _table(ty + 18, "MOV: result = b, a wire per bit" if wire else "%s, one gate per bit" % g,
				"  a  b  │ result", rows2, int(data["row"]))
		_:
			var ut := str(data.get("unit_text", ""))
			if ut == "":
				ut = "%s uses %s. picosim draws it as one block, not as gates: its result is %s." % [
					data["op"], data["unit_name"], Backend.hex32(data["out"])]
			return top + _para(Vector2(8, top + 12), ut, 12, fg) + 8
	return top

