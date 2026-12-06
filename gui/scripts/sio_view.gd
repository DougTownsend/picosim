extends Control
## Stage 5 T6: the SIO panel (the Memory panel's "SIO" tab, Levels 3-4, once
## a program launches core 1).  It draws what picosim/sio.py SIO.state()
## gives, sent as the state's dual.sio:
##   * the two inter-core FIFOs as 8-slot queues with their words, the next
##     word to be read on the left;
##   * FIFO_ST as each core reads it: VLD (a word waits for this core), RDY
##     (room in its outgoing FIFO), WOF (wrote a full FIFO), ROE (read an
##     empty one);
##   * the 32 spinlocks, lit while claimed (SPINLOCK_ST), in the colour of the
##     core that claimed it.  The chip keeps no such record: picosim does,
##     for this view only (sio.py owner).

const SLOTS := 8
const ST_BITS := [["VLD", 1, "a word is waiting for this core in its incoming FIFO"],
	["RDY", 2, "there is room in this core's outgoing FIFO"],
	["WOF", 4, "this core wrote to a full FIFO (the word was lost); a write to FIFO_ST clears it"],
	["ROE", 8, "this core read an empty FIFO (it got 0); a write to FIFO_ST clears it"]]

var sio: Dictionary = {}
var font: Font
var _scale := 1.0
var _tips: Array = []     # [Rect2, text]


func _ready() -> void:
	font = Backend.mono_font()
	clip_contents = true
	mouse_filter = Control.MOUSE_FILTER_PASS
	tooltip_text = " "      # _get_tooltip gives the text
	Palette.changed.connect(queue_redraw)
	_fit()


func set_text_scale(s: float) -> void:
	_scale = s
	_fit()
	queue_redraw()


func _fs() -> int:
	return roundi(13 * _scale)


func _fit() -> void:
	custom_minimum_size = Vector2(0, roundi(270 * _scale))


func update_state(st: Dictionary) -> void:
	var d = st.get("dual")
	var s = d.get("sio") if d is Dictionary else null
	var now: Dictionary = s if s is Dictionary else {}
	if now != sio:
		sio = now
		queue_redraw()


func _get_tooltip(at: Vector2) -> String:
	for t in _tips:
		if (t[0] as Rect2).has_point(at):
			return t[1]
	return "The SIO block: the FIFOs that carry words between the two cores, and the spinlocks"


func _draw() -> void:
	_tips.clear()
	draw_rect(Rect2(Vector2.ZERO, size), Palette.c("surface"))
	var fs := _fs()
	var lh := fs * 1.6
	var y := lh
	if sio.is_empty():
		draw_string(font, Vector2(8, y), "The SIO appears once your program starts core 1.", HORIZONTAL_ALIGNMENT_LEFT, -1, fs, Palette.c("dim"))
		return
	var slot_w := maxf(fs * 6.2, (size.x - 16 - fs * 9) / SLOTS)
	var x0 := 8.0
	var lane_x := x0 + fs * 9
	for k in 2:
		var src := k
		var words: Array = sio.get("fifo0to1" if k == 0 else "fifo1to0", [])
		var col := Palette.c("core0" if src == 0 else "core1")
		draw_string(font, Vector2(x0, y), "FIFO %d → %d" % [src, 1 - src], HORIZONTAL_ALIGNMENT_LEFT, -1, fs, col)
		_tips.append([Rect2(x0, y - fs, fs * 8.5, lh), "Core %d writes FIFO_WR to put a word here; core %d reads FIFO_RD to take the oldest (left).\n%d of %d slots used." % [src, 1 - src, words.size(), SLOTS]])
		for i in SLOTS:
			var r := Rect2(lane_x + i * slot_w, y - fs - 2, slot_w - 4, lh)
			var full := i < words.size()
			draw_rect(r, Palette.c("box_active") if full else Palette.c("box"))
			draw_rect(r, col if full else Palette.c("edge"), false, 1.0)
			if full:
				var t := "%08X" % int(words[i])
				draw_string(font, Vector2(r.position.x + 3, y), t, HORIZONTAL_ALIGNMENT_LEFT, r.size.x - 4, fs - 1, Palette.c("text"))
				_tips.append([r, "Word %d of the FIFO from core %d to core %d: 0x%08X = %d%s" % [i + 1, src, 1 - src, int(words[i]), int(words[i]),
					" (read next)" if i == 0 else ""]])
		y += lh * 1.5
	# FIFO_ST as each core sees it
	var sts: Array = sio.get("st", [0, 0])
	for c in 2:
		var col := Palette.c("core0" if c == 0 else "core1")
		draw_string(font, Vector2(x0, y), "Core %d FIFO_ST" % c, HORIZONTAL_ALIGNMENT_LEFT, -1, fs, col)
		var bx := lane_x
		for b in ST_BITS:
			var on := (int(sts[c]) & int(b[1])) != 0
			var w := fs * 3.6
			var r := Rect2(bx, y - fs - 1, w, lh - 2)
			var lit := Palette.c("error") if on and b[1] >= 4 else Palette.c("green")
			draw_rect(r, lit if on else Palette.c("box"))
			draw_rect(r, Palette.c("edge"), false, 1.0)
			draw_string(font, Vector2(r.position.x + 4, y - 1), b[0], HORIZONTAL_ALIGNMENT_LEFT, -1, fs - 1,
				Palette.c("on_stage") if on else Palette.c("dim"))
			_tips.append([r, "%s (bit %d) is %d: %s" % [b[0], int(log(float(b[1])) / log(2.0) + 0.5), 1 if on else 0, b[2]]])
			bx += w + 4
		y += lh * 1.2
	# the 32 spinlocks
	y += lh * 0.4
	var locks := int(sio.get("locks", 0))
	var owners: Array = sio.get("owners", [])
	draw_string(font, Vector2(x0, y), "Spinlocks", HORIZONTAL_ALIGNMENT_LEFT, -1, fs, Palette.c("muted"))
	_tips.append([Rect2(x0, y - fs, fs * 8, lh), "32 spinlocks: reading SPINLOCKn claims lock n (it returns non-zero if you got it, 0 if it was already claimed); writing it releases the lock.\nLit = claimed now (SPINLOCK_ST = 0x%08X)." % locks])
	var d := fs * 1.5
	var per_row := 16
	for n in 32:
		var cx := lane_x + (n % per_row) * (d + 4) + d / 2
		var cy := y - fs * 0.4 + (n / per_row) * (d + fs * 1.1)
		var on := (locks >> n) & 1 == 1
		var who := int(owners[n]) if n < owners.size() else -1
		var lit := Palette.c("core%d" % who) if on and who >= 0 else Palette.c("yellow")
		draw_circle(Vector2(cx, cy), d / 2, lit if on else Palette.c("box"))
		draw_arc(Vector2(cx, cy), d / 2, 0, TAU, 20, Palette.c("edge"), 1.0)
		var num := str(n)
		var tw := font.get_string_size(num, HORIZONTAL_ALIGNMENT_LEFT, -1, fs - 3).x
		draw_string(font, Vector2(cx - tw / 2, cy + d / 2 + fs - 2), num, HORIZONTAL_ALIGNMENT_LEFT, -1, fs - 3, Palette.c("dim"))
		_tips.append([Rect2(cx - d / 2, cy - d / 2, d, d), "Spinlock %d: %s" % [n, ("claimed by core %d (picosim keeps track of this; the chip does not)" % who if who >= 0 else "claimed") if on else "free"]])
