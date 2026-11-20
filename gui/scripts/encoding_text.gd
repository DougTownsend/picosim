extends RefCounted
## The encoding view (textbook Ch. 6) as BBCode, for Explain this step's
## More detail and the walkthrough's step: the instruction's bits split into
## named fields, each with its value and (from Level 3) the datapath block
## that uses it.  The split itself comes from the backend
## (picosim/encoding.py); nothing is decoded here.
##
## Each field has its own colour, and the bits sit over the field names with
## a | between fields, so the fields can be told apart without the colours.

## Field kind (encoding.py) -> Palette key.
const COLOURS := {"opcode": "dim", "fixed": "dim", "op": "red", "dest": "green", "src": "cyan",
	"src2": "accent", "srcdest": "sel", "imm": "yellow", "cond": "purple", "list": "cyan", "other": "muted"}


## One line: "IR = 0x1C50 = ADDS Rd, Rn, #imm3" (both halves for BL).
static func summary(enc: Variant) -> String:
	if not (enc is Dictionary):
		return ""
	var regs := []
	var hexes := []
	for h in enc.get("halves", []):
		regs.append(str(h.get("reg", "IR")))
		hexes.append(str(h.get("hex", "")))
	var fmt := "not an ARMv6-M instruction" if enc.get("undefined", false) else str(enc.get("format", ""))
	return "%s = %s = %s" % [" ".join(regs), " ".join(hexes), fmt]


## The view for `enc` at `level` (fields from Level 2, their blocks from 3).
## `pipe`: the Cortex-M0+ pipeline view is on screen, which has none of the
## multicycle datapath's blocks, so the "→ block" lines are left out.
static func bbcode(enc: Variant, level: int, pipe := false, heading := true) -> String:
	if not (enc is Dictionary) or level < 2:
		return ""
	var dim := Palette.hex("dim")
	var t := ""
	if heading:
		t = "[b]Encoding[/b] [color=%s](Ch. 6)[/color]: %s\n" % [dim,
			"not an ARMv6-M instruction" if enc.get("undefined", false) else "[code]%s[/code]" % _esc(str(enc.get("format", "")))]
	if level == 2:
		t += "[color=%s]  opcode: the bits that say which instruction this is · field: a group of bits with one job · imm: a number stored inside the instruction itself[/color]\n" % dim
	var lines := ""
	for h in enc.get("halves", []):
		var reg := str(h.get("reg", "IR"))
		t += "[color=%s]%s = %s =[/color]\n" % [dim, reg, str(h.get("hex", ""))]
		var bits := ""
		var names := ""
		var fields: Array = h.get("fields", [])
		for i in fields.size():
			var f: Dictionary = fields[i]
			var w := maxi(str(f["bits"]).length(), str(f["name"]).length())
			var col := Palette.hex(COLOURS.get(str(f.get("kind", "other")), "muted"))
			var sep := "" if i == 0 else " | "
			bits += sep + "[color=%s]%s[/color]" % [col, str(f["bits"]).rpad(w)]
			names += sep + "[color=%s]%s[/color]" % [col, str(f["name"]).rpad(w)]
			if str(f.get("kind")) == "fixed":
				continue
			var where := "%s[%d]" % [reg, int(f["hi"])] if int(f["hi"]) == int(f["lo"]) else "%s[%d:%d]" % [reg, int(f["hi"]), int(f["lo"])]
			var line := "  • [color=%s][b]%s[/b][/color] = %s = %s: %s" % [col, _esc(str(f["name"])), _esc(where),
				str(f["bits"]), _esc(str(f.get("means", "")))]
			if level >= 3 and not pipe:
				line += "\n      → " + _esc(str(f.get("use", "")))
			lines += line + "\n"
		t += "[code]  %s\n  %s[/code]\n" % [bits, names]
	t += lines
	var note := str(enc.get("note", ""))
	if note != "":
		t += "  [color=%s]%s[/color]\n" % [dim, _esc(note)]
	return t


static func _esc(s: String) -> String:
	return s.replace("[", "[lb]")
