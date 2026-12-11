extends SceneTree
## The narrated demo video's driver: runs the real GUI (gui/main.tscn)
## against a real backend and plays tools/demo_video/script.json scene by
## scene: set the app up (`do`), show a caption and a highlight, hold for
## the narration's length while `during` actions animate, next scene.
## make_video.py starts everything:
##   godot --path gui --fixed-fps 15 --script tools/demo_video/tour.gd -- --port P --run run.json
## The tour saves every kept frame itself (run.json "frames_dir"), scaled to
## run.json "out_size": Godot's Movie Maker keeps only a corner of a Retina
## window, and the app needs a large window to draw at a readable zoom.
## Frames while a scene is being set up are not saved (cut).
## run.json (from make_video.py): {"fps", "scenes": [scene + "dur" (narration
## seconds) + "terminal_out"], "timeline": path to write}.  The timeline
## records the frame each scene's narration starts on, so the voice can be
## laid over the video exactly.

var main: Control
var B: Node
var L: Node
var run: Dictionary
var fps := 15
var ex_dir := ""
var overlay: Control
var cap_panel: PanelContainer
var cap_label: RichTextLabel
var title_panel: Control
var title_label: RichTextLabel
var term_panel: PanelContainer
var term_label: RichTextLabel
var hl_rect := Rect2()          # the highlighted area, in window coordinates
var hl_target := ""
var frame := 0                  # frames recorded since the tour began
var kept := 0                   # frames kept in the video (setup frames are cut)
var cutting := true             # setting a scene up: these frames are cut
var skip := []                  # [[first, end), …] recorded frames to cut
var _cut_from := 0
var timeline := []
var frames_dir := ""
var out_size := Vector2i(2400, 1440)


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	var run_path := ""
	for i in args.size():
		if args[i] == "--run" and i + 1 < args.size():
			run_path = args[i + 1]
	run = JSON.parse_string(FileAccess.get_file_as_string(run_path))
	fps = int(run.get("fps", 15))
	frames_dir = str(run.get("frames_dir", ""))
	if run.has("out_size"):
		out_size = Vector2i(int(run["out_size"][0]), int(run["out_size"][1]))
	ex_dir = ProjectSettings.globalize_path("res://").path_join("../examples").simplify_path()
	B = root.get_node("Backend")
	L = root.get_node("Level")
	# a fresh profile: no first-run tour over the video
	var cfg := ConfigFile.new()
	cfg.load("user://settings.cfg")
	cfg.set_value("ui", "tour_seen", true)
	cfg.save("user://settings.cfg")
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	_build_overlay()
	_play.call_deferred()


## Movie Maker saves frames at the window's size when it started (the
## project's 1600 x 960); keep the window at exactly that many pixels so the
## whole app is in every frame (the app fits its zoom to the window).
func _want_size() -> Vector2i:
	var w: Array = run.get("window", [3000, 1800])
	return Vector2i(int(w[0]), int(w[1]))


func _pin_window() -> void:
	DisplayServer.window_set_mode(DisplayServer.WINDOW_MODE_WINDOWED)
	DisplayServer.window_set_size(_want_size())


func _cut(on: bool) -> void:
	if on == cutting:
		return
	cutting = on
	if on:
		_cut_from = frame
	else:
		skip.append([_cut_from, frame])


func _process(_d: float) -> bool:
	frame += 1
	if not cutting:
		kept += 1
	if frame == 5:
		DisplayServer.window_move_to_foreground()
	if frame > 5 and frame % 15 == 1 and DisplayServer.window_get_size() != _want_size():
		_pin_window()
	_update_highlight()
	# macOS skips drawing a window in the background: draw every frame, then
	# save it unless this scene is still being set up.
	RenderingServer.force_draw(false)
	if not cutting and frames_dir != "":
		var img := root.get_texture().get_image()
		img.resize(out_size.x, out_size.y, Image.INTERPOLATE_BILINEAR)
		img.save_jpg(frames_dir.path_join("%06d.jpg" % (kept - 1)), 0.88)
	return false


# ── the overlay: caption, highlight, chapter card, terminal ─────────────────

func _build_overlay() -> void:
	var layer := CanvasLayer.new()
	layer.layer = 120
	root.add_child(layer)
	overlay = Control.new()
	overlay.set_anchors_preset(Control.PRESET_FULL_RECT)
	overlay.mouse_filter = Control.MOUSE_FILTER_IGNORE
	overlay.draw.connect(_draw_overlay)
	layer.add_child(overlay)
	cap_panel = _panel(Color(0.05, 0.06, 0.08, 0.88))
	cap_label = _rich(23)
	cap_panel.add_child(cap_label)
	layer.add_child(cap_panel)
	cap_panel.visible = false
	term_panel = _panel(Color(0.02, 0.02, 0.03, 0.96))
	term_label = _rich(17)
	term_label.add_theme_font_override("normal_font", _mono())
	term_panel.add_child(term_label)
	layer.add_child(term_panel)
	term_panel.visible = false
	title_panel = ColorRect.new()
	(title_panel as ColorRect).color = Color(0.04, 0.05, 0.07, 0.94)
	title_panel.set_anchors_preset(Control.PRESET_FULL_RECT)
	title_panel.mouse_filter = Control.MOUSE_FILTER_IGNORE
	title_label = _rich(46)
	title_label.set_anchors_preset(Control.PRESET_CENTER)
	title_panel.add_child(title_label)
	layer.add_child(title_panel)
	title_panel.visible = false


func _mono() -> Font:
	var f := SystemFont.new()
	f.font_names = PackedStringArray(["Menlo", "Monaco", "monospace"])
	return f


func _panel(bg: Color) -> PanelContainer:
	var p := PanelContainer.new()
	var sb := StyleBoxFlat.new()
	sb.bg_color = bg
	sb.set_corner_radius_all(10)
	sb.content_margin_left = 22
	sb.content_margin_right = 22
	sb.content_margin_top = 12
	sb.content_margin_bottom = 12
	sb.border_color = Color(0.95, 0.75, 0.3, 0.9)
	sb.set_border_width_all(0)
	p.add_theme_stylebox_override("panel", sb)
	p.mouse_filter = Control.MOUSE_FILTER_IGNORE
	return p


func _rich(size: int) -> RichTextLabel:
	var r := RichTextLabel.new()
	r.bbcode_enabled = true
	r.fit_content = true
	r.scroll_active = false
	r.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	r.mouse_filter = Control.MOUSE_FILTER_IGNORE
	r.add_theme_font_size_override("normal_font_size", size)
	r.add_theme_font_size_override("bold_font_size", size)
	r.add_theme_color_override("default_color", Color(0.95, 0.95, 0.95))
	return r


func _caption(text: String, where: String) -> void:
	cap_panel.visible = text != ""
	if text == "":
		return
	cap_label.text = text
	var vw := root.get_visible_rect().size
	var w := minf(vw.x - 160.0, 1500.0)
	cap_label.custom_minimum_size = Vector2(w - 44, 0)
	cap_label.size = Vector2(w - 44, 0)
	cap_panel.size = Vector2(w, 0)
	await process_frame
	await process_frame
	var h := cap_label.get_content_height() + 26.0
	cap_label.custom_minimum_size = Vector2(w - 44, h - 26.0)
	cap_panel.size = Vector2(w, h)
	var y := vw.y - h - 30.0
	if where == "top":
		y = 90.0
	elif where == "middle":
		y = (vw.y - h) / 2.0
	cap_panel.position = Vector2((vw.x - w) / 2.0, y)


func _title(text: String) -> void:
	title_panel.visible = text != ""
	if text == "":
		return
	var vw := root.get_visible_rect().size
	title_label.text = "[center]" + text + "[/center]"
	title_label.custom_minimum_size = Vector2(vw.x - 200, 0)
	title_label.size = Vector2(vw.x - 200, 0)
	await process_frame
	title_label.position = Vector2(100, (vw.y - title_label.size.y) / 2.0 - 30)


## The rectangle a target names: a main.gd panel ("regs_panel"), a diagram
## block ("diagram:alu"), or a node path under main ("path:…").
func _target_rect(t: String) -> Rect2:
	if t == "":
		return Rect2()
	if t.begins_with("diagram:"):
		var d = main.diagram
		var id := t.substr(8)
		var r: Rect2
		if d.BOXES.has(id):
			r = d._rect(id)
		elif d.GATES.has(id):
			var c: Vector2 = d._gate_geom(id)["c"]
			r = Rect2(d._p(c.x, c.y) - Vector2(18, 18), Vector2(36, 36))
		else:
			return Rect2()
		var xf: Transform2D = d.get_global_transform_with_canvas()
		return Rect2(xf * r.position, r.size * xf.get_scale())
	if t.begins_with("win:"):             # a window of main's (guide, perf_window, testing_window)
		var o = main.get(t.substr(4))
		if o and o.get("win") and o.win.visible:
			return Rect2(Vector2(o.win.position), Vector2(o.win.size))
		return Rect2()
	if t == "dialog":                      # the dialog on screen
		for c in main.get_children():
			if c is Window and c.visible:
				return Rect2(Vector2(c.position), Vector2(c.size))
		return Rect2()
	var n: Node = null
	if t.begins_with("script:"):          # the first node running scripts/NAME.gd
		n = _find_script(main, t.substr(7) + ".gd")
	elif t.begins_with("path:"):
		n = main.get_node_or_null(t.substr(5))
	elif t == "card":
		n = main.diagram.card
	elif t == "inside":
		n = main.diagram.inside_scroll
	else:
		n = main.get(t)
	if n is Control and (n as Control).is_visible_in_tree():
		return (n as Control).get_global_rect()
	return Rect2()


func _find_script(n: Node, file: String) -> Node:
	var sc = n.get_script()
	if sc and str(sc.resource_path).ends_with(file):
		return n
	for c in n.get_children():
		var f := _find_script(c, file)
		if f:
			return f
	return null


func _update_highlight() -> void:
	var r := _target_rect(hl_target)
	if r != hl_rect:
		hl_rect = r
		overlay.queue_redraw()


func _draw_overlay() -> void:
	if hl_rect.size == Vector2.ZERO:
		return
	var vw := root.get_visible_rect().size
	var r := hl_rect.grow(6)
	var dim := Color(0, 0, 0, 0.5)
	overlay.draw_rect(Rect2(0, 0, vw.x, r.position.y), dim)
	overlay.draw_rect(Rect2(0, r.end.y, vw.x, vw.y - r.end.y), dim)
	overlay.draw_rect(Rect2(0, r.position.y, r.position.x, r.size.y), dim)
	overlay.draw_rect(Rect2(r.end.x, r.position.y, vw.x - r.end.x, r.size.y), dim)
	overlay.draw_rect(r, Color(1.0, 0.78, 0.25), false, 4.0)


# ── playing the script ──────────────────────────────────────────────────────

func frames(n: int) -> void:
	for i in n:
		await process_frame


func until(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout * 1000.0:
			push_warning("tour: timed out waiting")
			return false
		await process_frame
	return true


func st() -> Dictionary:
	return B.state


func _play() -> void:
	await until(func(): return B.online and st().has("loaded"), 20.0)
	await frames(10)
	_cut_from = 0
	print("tour: window ", DisplayServer.window_get_size(), " root ", root.size, " visible ", root.get_visible_rect().size,
		" scale ", DisplayServer.screen_get_scale(), " movie ", ProjectSettings.get_setting("editor/movie_writer/movie_file", ""))
	for sc in run["scenes"]:
		var s: Dictionary = sc
		print("tour: scene ", s.get("id", ""), " frame ", frame, " loaded=", st().get("loaded"), " path=", st().get("path"))
		_cut(not bool(s.get("show_setup", false)))
		for a in s.get("do", []):
			await act(a, s)
		await frames(int(s.get("settle", 4)))
		hl_target = str(s.get("highlight", ""))
		_update_highlight()
		await _title(str(s.get("title", "")))
		await _caption(str(s.get("caption", s.get("say", ""))) if not s.has("title") else "", str(s.get("where", "bottom")))
		await frames(2)
		_cut(false)
		var hold := int(ceil((float(s.get("dur", 2.0)) + float(s.get("pad", 0.6))) * fps))
		timeline.append({"id": s.get("id", ""), "frame": kept, "chapter": s.get("chapter", "")})
		if OS.get_environment("TOUR_SHOTS") != "":
			await process_frame
			root.get_texture().get_image().save_png(OS.get_environment("TOUR_SHOTS").path_join(str(s.get("id", "")) + ".png"))
		# `during`: [[seconds after the narration starts, action…], …]
		var during: Array = s.get("during", []).duplicate()
		var f0 := frame
		while frame - f0 < hold:
			while not during.is_empty() and frame - f0 >= int(float(during[0][0]) * fps):
				var d: Array = during.pop_front()
				act(d.slice(1), s)        # not awaited: the clock keeps running
			await process_frame
		_title("")
		hl_target = ""
	var f := FileAccess.open(str(run["timeline"]), FileAccess.WRITE)
	_cut(true)
	skip.append([_cut_from, frame + 100000])
	f.store_string(JSON.stringify({"fps": fps, "scenes": timeline, "frames": kept, "skip": skip}))
	f.close()
	await frames(5)
	quit(0)


func _load(file: String) -> void:
	var path := ex_dir.path_join(file) if not file.begins_with("/") else file
	B.send("load", {"path": path})
	await until(func(): return st().get("loaded", false) and str(st().get("path", "")).get_file() == path.get_file() \
		and str(B.program.get("path", "")).get_file() == path.get_file() and not st().get("running", false))
	await frames(8)


func _steps(kind: String, n: int) -> void:
	for i in n:
		var c := int(st().get("cycles", 0))
		var s0 := int(st().get("steps", 0))
		B.send(kind)
		await until(func(): return (int(st().get("cycles", 0)) != c or int(st().get("steps", 0)) != s0) \
			and not st().get("running", false), 5.0)
		await frames(2)


## JSON numbers arrive as floats; whole ones become ints for typed methods.
func _num(v: Variant) -> Variant:
	if typeof(v) == TYPE_FLOAT and v == floorf(v):
		return int(v)
	return v


## One action: [name, args…].
func act(a: Array, s: Dictionary) -> void:
	var name := str(a[0])
	match name:
		"level":
			L.set_level(int(a[1]))
			await frames(12)
		"load":
			await _load(str(a[1]))
		"reload":
			main.btn_reload.emit_signal("pressed")
			await frames(10)
		"step_insn":
			await _steps("step_insn", int(a[1]) if a.size() > 1 else 1)
		"step_cycle":
			await _steps("step_cycle", int(a[1]) if a.size() > 1 else 1)
		"step_over":
			await _steps("step_over", int(a[1]) if a.size() > 1 else 1)
		"step_back":
			await _steps("step_back", int(a[1]) if a.size() > 1 else 1)
		"run_to_main":
			B.send("run_to_main")
			await frames(10)
		"run":
			B.send("run", {"cps": int(a[1]) if a.size() > 1 else 0})
		"pause":
			B.send("pause")
			await frames(4)
		"diagram":
			main.btn_diagram.button_pressed = bool(a[1])
			await frames(10)
		"select":
			main.diagram.select_component(str(a[1]))
			await frames(8)
		"inside":
			main.diagram.inside_toggle.button_pressed = bool(a[1])
			await frames(10)
		"inside_bit":
			main.diagram.inside_bit.value = int(a[1])
			await frames(6)
		"what_if":
			main.diagram.inside_view.row_clicked.emit(int(a[1]))
			await frames(6)
		"back_to_now":
			main.diagram.inside_view.back_to_now.emit()
			await frames(6)
		"goto":
			main.walk_panel._goto(int(a[1]), int(a[2]) if a.size() > 2 else 0)
			await frames(15)
		"walk_select":
			main.walk_panel._on_meta("sel:%d" % int(a[1]))
			await frames(4)
		"walk_meta":
			main.walk_panel._on_meta(str(a[1]))
			await frames(4)
		"machine":
			var i: int = main.MACHINES.find(str(a[1]))
			main.machine_select.select(maxi(0, i))
			main._on_machine(main.machine_select.selected)
			await frames(20)
		"heat":
			main._set_heat_overlay(bool(a[1]))
			await frames(10)
		"guide":
			main.guide.open(str(a[1]) if a.size() > 1 else "")
			await frames(10)
		"guide_close":
			if main.guide and main.guide.has_method("close"):
				main.guide.close()
			else:
				for w in main.get_children():
					if w is Window and w.visible and w != main.testing_window:
						w.hide()
			await frames(6)
		"console":
			for ch in str(a[1]):
				B.send("console_input", {"text": ch})
				await frames(2)
		"pin":
			main.pico_view.demo_click(int(a[1]))
			await frames(8)
		"board":
			if main.pico_view.has_method("set_fullscreen"):
				main.pico_view.set_fullscreen(bool(a[1]))
			await frames(8)
		"theme":
			root.get_node("Palette").set_scheme(str(a[1]))
			await frames(8)
		"zoom":
			main.zoom = float(a[1])
			if main.has_method("_apply_zoom"):
				main._apply_zoom()
			await frames(8)
		"explain_detail":
			if main.explain_panel.get("detail_check"):
				main.explain_panel.detail_check.button_pressed = bool(a[1])
			await frames(4)
		"tour":
			if main.has_method("_show_tour"):
				main._show_tour(int(a[1]) if a.size() > 1 else 0)
			await frames(10)
		"tour_close":
			if main.tour:
				main.tour.visible = false
			await frames(4)
		"settings":
			if bool(a[1]):
				main._on_settings() if main.has_method("_on_settings") else main.settings_dialog.popup_centered()
			else:
				main.settings_dialog.hide()
			await frames(8)
		"testing":
			if bool(a[1]):
				main.testing_window.popup_centered() if main.testing_window is Window else main.testing_window.show()
			else:
				main.testing_window.hide()
			await frames(10)
		"send":
			var args: Dictionary = {}
			if a.size() > 2:
				for k in a[2]:
					args[k] = _num(a[2][k])
			B.send(str(a[1]), args)
			await frames(6)
		"set":
			# ["set", "path.to.node", "property", value]
			var o: Object = main
			for part in str(a[1]).split(".", false):
				o = o.get(part)
			o.set(str(a[2]), _num(a[3]))
			await frames(4)
		"close_level_bar":
			main.level_bar.visible = false
			await frames(3)
		"close_windows":
			for n in [main.guide, main.perf_window, main.testing_window]:
				if n and n.get("win") and n.win.visible:
					n.win.hide()
			await frames(4)
		"call":
			# ["call", "path.to.node", "method", args…] for anything else
			var obj: Object = main
			for part in str(a[1]).split(".", false):
				obj = obj.get(part)
			obj.callv(str(a[2]), a.slice(3).map(_num))
			await frames(6)
		"terminal":
			term_panel.visible = true
			var vw := root.get_visible_rect().size
			term_panel.position = Vector2(80, 80)
			term_label.custom_minimum_size = Vector2(vw.x - 204, 0)
			term_panel.size = Vector2(vw.x - 160, 0)
			var cmd := "[color=#7fd17f]$[/color] " + str(a[1]).replace("[", "[lb]")
			for i in range(0, cmd.length() + 1, 3):
				term_label.text = cmd.substr(0, i)
				await process_frame
			term_label.text = cmd + "\n" + str(s.get("terminal_out", "")).replace("[", "[lb]")
			await frames(3)
		"terminal_close":
			term_panel.visible = false
			await frames(2)
		"wait":
			await frames(int(float(a[1]) * fps))
		_:
			push_warning("tour: unknown action " + name)
