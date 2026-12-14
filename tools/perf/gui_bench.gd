extends SceneTree
## R3, the Godot half that needs no window: the real GUI (gui/main.tscn),
## headless, against a real backend.  tools/perf/gui_bench.py starts both:
##   godot --headless --path gui --script tools/perf/gui_bench.gd -- --port P --out FILE
## Per level and program: the frame's process time (from process_frame to
## a probe node that runs last: every panel's _process and the backend's
## messages, not drawing) while Run goes at
## full speed with the panels of that level open, state messages a second,
## the Step-to-screen latency (S pressed -> the status text shows the new
## count) and static memory.  Headless Godot draws nothing, so render time
## and draw calls are not measured here (left-to-do.md §0).
## With --windowed (gui_bench.py --windowed) it runs in a real window and adds,
## per sample: the frame interval (wall time between frames), the render time
## (CPU and GPU, RenderingServer's measure) and draw calls; the time windows
## it idles in (gui_bench.py reads Godot's CPU use for them from ps); and a
## headroom sweep: extra work added to every frame while Run goes at full speed
## at Level 4, until the frame rate drops (see windowed_extra).

var main: Control
var B: Node
var L: Node
var out_path := ""
var ex_dir := ""
var results: Array = []
var probe: Node            # runs last in every frame: the time since process_frame = all _process work
var frame_t0 := 0
var last_ms := 0.0
var windowed := false
var vp_rid: RID
var last_frame_us := 0     # windowed: the previous frame's start, for the frame interval
var last_interval_ms := 0.0
var load_us := 0           # headroom sweep: busy work added to every frame

const RUN_SECONDS := 3.0
const STEP_SAMPLES := 25
const CASES := [
	["05_blink_led.s", [1, 2, 3, 4]],
	["../tools/perf/programs/two_delay.s", [3, 4]],   # two cores, long enough to time
]


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--out" and i + 1 < args.size():
			out_path = args[i + 1]
		if args[i] == "--windowed":
			windowed = true
	if windowed:
		var cfg := ConfigFile.new()          # no first-run tour over the panels
		cfg.load("user://settings.cfg")
		cfg.set_value("ui", "tour_seen", true)
		cfg.save("user://settings.cfg")
	ex_dir = ProjectSettings.globalize_path("res://").path_join("../examples").simplify_path()
	B = root.get_node("Backend")
	L = root.get_node("Level")
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	var gs := GDScript.new()
	gs.source_code = "extends Node\nvar cb: Callable\nfunc _process(_d):\n\tcb.call()\n"
	gs.reload()
	probe = Node.new()
	probe.set_script(gs)
	probe.process_priority = 1 << 30
	probe.cb = func():
		if load_us > 0:
			var s0 := Time.get_ticks_usec()
			while Time.get_ticks_usec() - s0 < load_us:
				pass
		last_ms = (Time.get_ticks_usec() - frame_t0) / 1000.0
	root.add_child(probe)
	process_frame.connect(func():
		frame_t0 = Time.get_ticks_usec()
		if last_frame_us > 0:
			last_interval_ms = (frame_t0 - last_frame_us) / 1000.0
		last_frame_us = frame_t0)
	if windowed:
		vp_rid = root.get_viewport_rid()
		RenderingServer.viewport_set_measure_render_time(vp_rid, true)
	_run.call_deferred()


func frames(n: int) -> void:
	for i in n:
		await process_frame


func until(cond: Callable, timeout := 10.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout * 1000.0:
			return false
		await process_frame
	return true


func st() -> Dictionary:
	return B.state


func key(code: Key) -> void:
	for pressed in [true, false]:
		var ev := InputEventKey.new()
		ev.keycode = code
		ev.physical_keycode = code
		ev.pressed = pressed
		root.push_input(ev)


func stats(xs: Array) -> Dictionary:
	if xs.is_empty():
		return {"n": 0}
	var s := xs.duplicate()
	s.sort()
	var tot := 0.0
	for x in s:
		tot += float(x)
	return {"n": s.size(), "median": s[s.size() / 2], "p95": s[mini(s.size() - 1, int(s.size() * 0.95))],
		"max": s[-1], "mean": tot / s.size()}


## windowed: one sample of the drawing side, into buckets of arrays
func wsample(b: Dictionary) -> void:
	if not windowed:
		return
	for k in ["interval_ms", "render_cpu_ms", "render_gpu_ms", "draw_calls", "objects_drawn", "primitives"]:
		if not b.has(k):
			b[k] = []
	b["interval_ms"].append(last_interval_ms)
	b["render_cpu_ms"].append(RenderingServer.viewport_get_measured_render_time_cpu(vp_rid)
		+ RenderingServer.get_frame_setup_time_cpu())
	b["render_gpu_ms"].append(RenderingServer.viewport_get_measured_render_time_gpu(vp_rid))
	b["draw_calls"].append(Performance.get_monitor(Performance.RENDER_TOTAL_DRAW_CALLS_IN_FRAME))
	b["objects_drawn"].append(Performance.get_monitor(Performance.RENDER_TOTAL_OBJECTS_IN_FRAME))
	b["primitives"].append(Performance.get_monitor(Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME))


func wstats(b: Dictionary) -> Dictionary:
	var o := {}
	for k in b:
		o[k] = stats(b[k])
	return o


func unix() -> float:
	return Time.get_unix_time_from_system()


func _run() -> void:
	if not await until(func(): return B.online and st().has("loaded")):
		print("ERROR backend not connected")
		quit(1)
		return
	await frames(5)
	for case in CASES:
		for lvl in case[1]:
			results.append(await one(str(case[0]), int(lvl)))
	var extra := {}
	if windowed:
		extra = await windowed_extra()
	var f := FileAccess.open(out_path, FileAccess.WRITE)
	var rep := {"cases": results, "godot": Engine.get_version_info()["string"], "headless": not windowed,
		"not_measured": "" if windowed else "render time, draw calls, GPU (headless draws nothing)"}
	rep.merge(extra)
	f.store_string(JSON.stringify(rep))
	f.close()
	print("done")
	quit(0)


func one(file: String, lvl: int) -> Dictionary:
	L.current = lvl
	L.changed.emit()
	await frames(5)
	var path := ex_dir.path_join(file).simplify_path()
	file = path.get_file()
	B.send("load", {"path": path})
	await until(func(): return st().get("loaded", false) and str(st().get("path", "")).get_file() == file)
	B.send("run_to_main")
	await until(func(): return not st().get("running", false))
	if lvl >= 3 and not main.btn_diagram.button_pressed:
		main.btn_diagram.button_pressed = true
	await frames(10)
	var r := {"program": file, "level": lvl}
	# idle: nothing running
	var idle: Array = []
	var idle_w := {}
	var u0 := unix()
	var t0 := Time.get_ticks_usec()
	while Time.get_ticks_usec() - t0 < 1_000_000:
		await process_frame
		idle.append(last_ms)
		wsample(idle_w)
	r["idle_frames_per_s"] = idle.size()
	r["idle_process_ms"] = stats(idle)
	if windowed:
		r["idle_window_unix"] = [u0, unix()]
		r["idle_draw"] = wstats(idle_w)
	# Step -> screen: S, then the status text changes
	var lat: Array = []
	for i in STEP_SAMPLES:
		if st().get("halted", false):
			break
		var before: String = main.status_label.text
		var n := int(st()["steps"])
		var s0 := Time.get_ticks_usec()
		key(KEY_S)
		var ok := await until(func(): return main.status_label.text != before and int(st()["steps"]) != n, 5.0)
		if not ok:
			break
		lat.append((Time.get_ticks_usec() - s0) / 1000.0)
		if st().get("running", false):          # a Step over that runs on: let it finish
			await until(func(): return not st().get("running", false), 5.0)
	r["step_to_screen_ms"] = stats(lat)
	# Run at full speed with this level's panels open, from the start
	B.send("reload")
	await until(func(): return not st().get("running", false) and int(st()["steps"]) <= int(st().get("boot_steps", 0)) + 1, 5.0)
	await frames(5)
	main.speed_slider.value = main.SPEEDS.size() - 1
	var states := [0]
	var count := func(_s): states[0] += 1
	B.state_changed.connect(count)
	var busy: Array = []
	var busy_w := {}
	B.send("run", {"cps": 0})
	await until(func(): return st().get("running", false), 3.0)
	t0 = Time.get_ticks_usec()
	var steps0 := int(st()["steps"])
	var ran := 0                 # instructions of the runs that halted (a short program runs again)
	var restarts := 0
	while Time.get_ticks_usec() - t0 < int(RUN_SECONDS * 1_000_000):
		await process_frame
		busy.append(last_ms)
		wsample(busy_w)
		if not st().get("running", false):
			if not st().get("halted", false) or restarts >= 50:
				break
			ran += int(st()["steps"]) - steps0
			restarts += 1
			B.send("reload")
			await until(func(): return not st().get("halted", false), 3.0)
			steps0 = int(st()["steps"])
			B.send("run", {"cps": 0})
			await until(func(): return st().get("running", false) or st().get("halted", false), 3.0)
	var secs := (Time.get_ticks_usec() - t0) / 1e6
	r["restarts"] = restarts
	B.send("pause")
	await until(func(): return not st().get("running", false), 3.0)
	B.state_changed.disconnect(count)
	r["run_seconds"] = secs
	r["halted_early"] = secs < RUN_SECONDS * 0.9
	r["run_frames_per_s"] = busy.size() / secs
	r["run_process_ms"] = stats(busy)
	r["run_states_per_s"] = states[0] / secs
	r["run_instr_per_s"] = (ran + int(st()["steps"]) - steps0) / secs
	r["frames_over_16_7ms"] = busy.filter(func(x): return x > 16.7).size()
	if windowed:
		r["run_draw"] = wstats(busy_w)
		r["frame_intervals_over_17_5ms"] = busy_w.get("interval_ms", []).filter(func(x): return x > 17.5).size()
	r["memory_static_mb"] = Performance.get_monitor(Performance.MEMORY_STATIC) / 1048576.0
	r["objects"] = Performance.get_monitor(Performance.OBJECT_COUNT)
	print("case %s L%d: run process median %.2f ms p95 %.2f, step->screen median %s ms" % [file, lvl,
		float(r["run_process_ms"].get("median", -1)), float(r["run_process_ms"].get("p95", -1)),
		str(r["step_to_screen_ms"].get("median", "-"))])
	return r


## windowed only: a long idle window (CPU use in low-processor mode, read by
## gui_bench.py from ps) and the headroom sweep at Level 4 during Run.
func windowed_extra() -> Dictionary:
	var o := {"low_processor_mode": OS.low_processor_usage_mode,
		"low_processor_sleep_usec": OS.low_processor_usage_mode_sleep_usec,
		"window_size": [root.size.x, root.size.y], "screen_scale": DisplayServer.screen_get_scale(),
		"renderer": RenderingServer.get_video_adapter_name(),
		"rendering_method": str(ProjectSettings.get_setting("rendering/renderer/rendering_method"))}
	# idle, nothing running, a program loaded at Level 3 with the diagram open
	L.current = 3
	L.changed.emit()
	await frames(30)
	var u0 := unix()
	var t0 := Time.get_ticks_usec()
	var n := 0
	while Time.get_ticks_usec() - t0 < 5_000_000:
		await process_frame
		n += 1
	o["idle_long"] = {"window_unix": [u0, unix()], "frames_per_s": n / 5.0, "level": 3}
	# headroom: Run at Level 4, busy work added to each frame, 0..20 ms
	L.current = 4
	L.changed.emit()
	await frames(10)
	var path := ex_dir.path_join("05_blink_led.s").simplify_path()
	B.send("load", {"path": path})
	await until(func(): return st().get("loaded", false) and str(st().get("path", "")).get_file() == "05_blink_led.s")
	if not main.btn_diagram.button_pressed:
		main.btn_diagram.button_pressed = true
	main.speed_slider.value = main.SPEEDS.size() - 1
	B.send("run", {"cps": 0})
	await until(func(): return st().get("running", false), 3.0)
	var sweep: Array = []
	for ms in [0, 2, 4, 6, 8, 10, 12, 14, 16, 20]:
		load_us = ms * 1000
		await frames(10)
		var b := {}
		var whole: Array = []
		t0 = Time.get_ticks_usec()
		while Time.get_ticks_usec() - t0 < 1_500_000:
			await process_frame
			whole.append(last_ms)
			wsample(b)
		if not st().get("running", false):
			B.send("run", {"cps": 0})
		var iv: Array = b.get("interval_ms", [])
		sweep.append({"added_ms": ms, "frames_per_s": whole.size() / 1.5, "process_ms": stats(whole),
			"interval_ms": stats(iv), "render_cpu_ms": stats(b.get("render_cpu_ms", [])),
			"intervals_over_17_5ms": iv.filter(func(x): return x > 17.5).size(), "frames": iv.size()})
		print("headroom +%d ms: %.0f frames/s, interval median %.1f ms" % [ms, whole.size() / 1.5,
			float(stats(iv).get("median", 0))])
	load_us = 0
	B.send("pause")
	await until(func(): return not st().get("running", false), 3.0)
	o["headroom_sweep"] = sweep
	# macOS paces a window's frames unevenly (intervals swing 12-25 ms at 60 frames/s even
	# with nothing added), so single intervals over 16.7 ms do not mean a slow frame.  The
	# headroom is the most added work that keeps the frame rate within 95 % of the rate
	# with nothing added; headroom_work_ms is the same from the work itself: 16.7 ms less
	# the median process + render CPU time per frame with nothing added.
	var ok := 0
	var base: float = sweep[0]["frames_per_s"]
	for row in sweep:
		if row["frames_per_s"] < base * 0.95:
			break
		ok = row["added_ms"]
	o["headroom_ms"] = ok
	o["headroom_work_ms"] = 16.7 - float(sweep[0]["process_ms"].get("median", 0)) - float(sweep[0]["render_cpu_ms"].get("median", 0))
	return o
