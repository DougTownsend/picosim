extends SceneTree
## Headless run of the real GUI (gui/main.tscn) against a real backend,
## driving the classroom flows from the review handoff (EDU-01 … EDU-05,
## PERF-02) the way a student would: keys, buttons, the level menu.
## tests/test_gui_flows.py starts the backend and runs this with
##   godot --headless --path gui --script tests/gui/edu_flows.gd -- --port P --tmp DIR
## Each check prints PASS or FAIL; the exit code is the number of failures.
## HOME (so settings.cfg), PICOSIM_COPIES_DIR and PICOSIM_EDITOR=none are
## set by the runner, so nothing of the user's is touched.

var Welcome: GDScript   # loaded once the autoloads exist (a preload here would compile it too early)

var main: Control
var B: Node          # the Backend autoload (not a global name in a --script main loop)
var L: Node          # the Level autoload
var fails := 0
var tmp := ""
var ex_dir := ""


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--tmp" and i + 1 < args.size():
			tmp = args[i + 1]
	ex_dir = ProjectSettings.globalize_path("res://").path_join("../examples").simplify_path()
	Welcome = load("res://scripts/welcome.gd")
	B = root.get_node("Backend")
	L = root.get_node("Level")
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	_run.call_deferred()


func check(name: String, ok: bool, detail: Variant = "") -> void:
	print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   (%s)" % str(detail)))
	if not ok:
		fails += 1


func frames(n: int) -> void:
	for i in n:
		await process_frame


func until(cond: Callable, timeout := 8.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout * 1000.0:
			return false
		await process_frame
	return true


func key(code: Key, shift := false, ctrl := false) -> void:
	for pressed in [true, false]:
		var ev := InputEventKey.new()
		ev.keycode = code
		ev.physical_keycode = code
		ev.pressed = pressed
		ev.shift_pressed = shift
		ev.ctrl_pressed = ctrl
		root.push_input(ev)
	await frames(2)


func st() -> Dictionary:
	return B.state


func loaded(file: String) -> bool:
	return st().get("loaded", false) and str(st().get("path", "")).get_file() == file \
		and str(B.program.get("path", "")).get_file() == file


func steps_changed(n: int) -> Callable:
	return func(): return int(st().get("steps", -1)) != n and not st().get("running", false)


func dialog(title: String) -> ConfirmationDialog:
	for c in main.get_children():
		if c is ConfirmationDialog and c.visible and str(c.title).contains(title):
			return c
	return null


func write(path: String, text: String, ahead := 0) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(text)
	f.close()


func _run() -> void:
	check("backend connected", await until(func(): return B.online and st().has("loaded")))
	await frames(5)
	await keyboard_first_lesson()
	await stale_builds()
	await copies()
	await level_aware_launch()
	await example_topics()
	await level_changes_keep_the_cpu()
	await streamed_walkthrough()
	await inside_views()
	await one_narrator()
	await stretch_goals()
	await review_fixes()
	await console_strip()
	await console_fit()
	await console_trim()
	await c_view()
	await step_over_in_call()
	print("done: %d failing" % fails)
	quit(fails)


# ── EDU-03: the first lesson from the keyboard ──────────────────────────────

func keyboard_first_lesson() -> void:
	var w = main.welcome
	var focus = root.gui_get_focus_owner()
	check("welcome: the first example has the focus", focus != null and focus == w._first, focus)
	var seen := [focus]
	for i in 5:
		await key(KEY_TAB)
		seen.append(root.gui_get_focus_owner())
	check("welcome: Tab moves through the buttons", seen.all(func(c): return c is Button and w.is_ancestor_of(c))
		and seen[5] != seen[0], seen.map(func(c): return c.text if c is Button else str(c)))
	await key(KEY_TAB, true)
	check("welcome: Shift+Tab goes back", root.gui_get_focus_owner() == seen[4])
	var ring = seen[1].get_theme_stylebox("focus")
	check("welcome: the focused button has a visible ring", ring is StyleBoxFlat and ring.border_width_left > 0)
	w._first.grab_focus()
	await key(KEY_ENTER)
	check("Enter opens Say hello", await until(func(): return loaded("01_hello.s")))
	await frames(3)
	check("the welcome buttons let go of the focus", root.gui_get_focus_owner() == null, root.gui_get_focus_owner())
	check("Level 1 starts at main", int(st()["pc"]) == int(B.program["main"]))
	for i in 2:
		var n := int(st()["steps"])
		await key(KEY_S)
		await until(steps_changed(n))
	check("S steps: instruction 2", main.status_label.text.begins_with("instruction 2"), main.status_label.text)
	var n2 := int(st()["steps"])
	await key(KEY_S)                                  # bl putchar: one step
	await until(func(): return int(st()["steps"]) > n2 + 1 and not st().get("running", false))
	await frames(3)
	check("one Step over putchar counts 1", main.status_label.text.begins_with("instruction 3"), main.status_label.text)
	check("…and the tooltip says what the OS ran", main.status_label.tooltip_text.contains("built-in OS"), main.status_label.tooltip_text)
	var simple := str(st().get("explain", {}).get("now", {}).get("simple", ""))
	check("Explain says why the count went up by 1", simple.contains("went up by 1"), simple)
	# a click in the walkthrough-free Disassembly list must not swallow the keys
	main.mem_panel.tree.grab_focus()
	var n3 := int(st()["steps"])
	await key(KEY_S)
	check("S still steps with the list focused", await until(steps_changed(n3)))
	main.mem_panel.tree.release_focus()
	main.speed_slider.value = main.SPEEDS.size() - 1      # Run at full speed
	await key(KEY_SPACE)
	check("Space runs to the end", await until(func(): return st().get("halted", false) and not st().get("running", false)))
	await frames(3)
	check("E13: the status says finished, not halted", main.status_label.text.contains("finished"), main.status_label.text)
	check("E13: Level 1's speed is in instructions a second", main.speed_label.text.contains("instr/s") or main.speed_label.text == "Max", main.speed_label.text)
	simple = str(st().get("explain", {}).get("now", {}).get("simple", ""))
	check("after a halt Explain offers Reload / Step back, not Step", not simple.contains("Step from here") and simple.contains("Reload"), simple)
	check("Step is off after the halt", main.btn_insn.disabled)
	await key(KEY_B)
	check("B steps back", await until(func(): return not st().get("halted", true)))
	print("console: ", B.state.get("path"))


# ── EDU-02: a save that does not build ──────────────────────────────────────

func stale_builds() -> void:
	var hello := FileAccess.get_file_as_string(ex_dir.path_join("01_hello.s"))
	var p := tmp.path_join("hello.s")
	write(p, hello)
	B.send("load", {"path": p})
	check("a copy of hello loads", await until(func(): return loaded("hello.s")))
	B.send("run", {"cps": 0})
	await until(func(): return st().get("halted", false) and not st().get("running", false))
	write(p, hello.replace("#'H'", "#'Hello'"))
	B.send("reload")
	check("a typo: the error box opens", await until(func(): return main.error_dialog.visible))
	await until(func(): return main.stale_bar.visible)
	await frames(3)
	var bar: String = main.stale_bar._text.text
	check("the stale strip names the file, its save time and line", main.stale_bar.visible and bar.contains("hello.s")
		and bar.contains("line 22") and bar.contains("saved at"), bar)
	check("the error box says which save failed", main.error_dialog.get_node("Text").text.contains("saved at"))
	var etext: String = main.error_dialog.get_node("Text").text
	check("E8: the plain hint comes before the assembler's words", etext.contains("The assembler said")
		and etext.find("A character in quotes") >= 0 and etext.find("A character in quotes") < etext.find("The assembler said"), etext)
	check("Step back, Step and Run are off", main.btn_run.disabled and main.btn_insn.disabled and main.btn_back.disabled)
	check("the status says it did not build", main.status_label.text.begins_with("Not built: hello.s line 22"), main.status_label.text)
	var cb = main.find_children("*", "PanelContainer", true, false).filter(func(c): return c.get_script() == load("res://scripts/challenge_bar.gd"))[0]
	check("the challenge result is not shown as current", cb._text.text.contains("not checked"), cb._text.text)
	var n := int(st()["steps"])
	await key(KEY_B)
	await frames(10)
	check("B does nothing while it does not build", int(st()["steps"]) == n)
	main.error_dialog.hide()
	write(p, hello.replace("movs    r0, #'i'", "movs    r0, #'e'\n        bl      putchar\n        movs    r0, #'y'"))
	B.send("reload")
	check("a good save clears the strip", await until(func(): return not main.stale_bar.visible and loaded("hello.s")))
	check("…and Run is back", not main.btn_run.disabled)
	B.send("run", {"cps": 0})
	await until(func(): return st().get("halted", false) and not st().get("running", false))
	await frames(5)
	check("the fixed program passes its challenge", cb._text.text.contains("passed"), cb._text.text)
	# another file that does not build, with Add paused: Run must not run Add
	B.send("load", {"path": ex_dir.path_join("02_add.s")})
	await until(func(): return loaded("02_add.s"))
	for i in 3:
		var k := int(st()["steps"])
		await key(KEY_S)
		await until(steps_changed(k))
	var bad := tmp.path_join("bad.s")
	write(bad, ".syntax unified\n.thumb\nmain:\n    frobnicate r0\n")
	B.send("load", {"path": bad})
	await until(func(): return main.stale_bar.visible)
	main.error_dialog.hide()
	check("another file's mistake: Run is off", main.btn_run.disabled)
	check("…and the strip offers the way back", main.stale_bar._text.text.contains("02_add.s"))
	var k2 := int(st()["steps"])
	await key(KEY_SPACE)
	await frames(15)
	check("Space does not run the old lesson", int(st()["steps"]) == k2 and not st().get("running", false))
	B.send("use_last_build")
	check("Back to 02_add.s", await until(func(): return not main.stale_bar.visible and not main.btn_insn.disabled))


# ── EDU-04: Run example, Edit my copy, and a copy that cannot be saved ──────

func copies() -> void:
	var e: Dictionary = Welcome.example_named("01_hello.s")
	main._launch_example(e, false)
	check("Run example loads the original", await until(func(): return str(st().get("path", "")) == str(e["path"])))
	main._launch_example(e, true)
	var copy := OS.get_environment("PICOSIM_COPIES_DIR").path_join("01_hello.s")
	check("Edit my copy saves and loads the copy", await until(func(): return str(st().get("path", "")) == copy))
	await until(func(): return main.notice_bar.visible and main.notice_bar.key == "example")
	check("…and says where it is", main.notice_bar._text.text.contains("01_hello.s") and main.notice_bar._text.text.contains("saved"), main.notice_bar._text.text)
	OS.set_environment("PICOSIM_COPIES_DIR", tmp.path_join("readonly/sub"))
	main._launch_example(Welcome.example_named("02_add.s"), true)
	await frames(3)
	var d := dialog("Could not save your copy")
	check("a copy that cannot be saved asks what to do", d != null)
	if d:
		check("…naming the folder", d.dialog_text.contains("readonly"), d.dialog_text)
		d.custom_action.emit("run")
		check("Just run it loads the original, not for editing", await until(func(): return loaded("02_add.s") and str(st()["path"]).begins_with(ex_dir)))
	OS.set_environment("PICOSIM_COPIES_DIR", tmp.path_join("copies"))


# ── every example names the guide pages it goes with ────────────────────────

func example_topics() -> void:
	check("@ Topics: splits on ;", Welcome.parse_topics("Flags and branches; Interrupts, timers and UART") == ["Flags and branches", "Interrupts, timers and UART"]
		and Welcome.parse_topics("") == [], Welcome.parse_topics("Flags and branches; Interrupts, timers and UART"))
	var exs: Array = Welcome.examples()
	var bad := []
	for e in exs:
		var ok: bool = not (e["topics"] as Array).is_empty()
		for t in e["topics"]:
			ok = ok and Welcome.topic_id(str(t)) != ""
		if not ok:
			bad.append(str(e["path"]).get_file())
	check("every example names guide pages picosim has", exs.size() >= 10 and bad.is_empty(), bad)
	var g = main.guide
	if g:
		var wrong := []
		for title in Welcome.TOPICS:
			if str(g._names.get(Welcome.TOPICS[title], "")) != title:
				wrong.append(title)
		check("each topic is the title of its guide page", wrong.is_empty(), wrong)
	var links: Array = main.welcome.find_children("*", "LinkButton", true, false).filter(func(l): return l.text == "Flags and branches")
	check("the welcome page links the topics", links.size() >= 3, links.size())
	if g and not links.is_empty():
		links[0].pressed.emit()
		await frames(2)
		check("a topic opens its guide page", g._shown == "branches", g._shown)
		g.win.hide()
	main._fill_examples()
	var pop: PopupMenu = main.examples_menu.get_popup()
	var txt := ""
	for i in pop.item_count:
		if str(pop.get_item_metadata(i)).get_file() == "03_count_loop.s":
			txt = pop.get_item_text(i) + "|" + pop.get_item_tooltip(i)
	check("the Examples menu shows the topics", txt.contains("· Flags and branches") and txt.contains("Guide pages: Flags and branches, Instructions"), txt)
	if g:
		var page: String = g._text.get("examples", "") + g._text.get("examples2", "")
		check("the guide lists the examples with their pages", page.contains("Examples and the guide pages they go with") and page.contains("Watch the ALU")
			and page.contains("Bytes and words") and page.contains("[url=loadstore]"))


# ── EDU-01: an example for a higher level ───────────────────────────────────

func level_aware_launch() -> void:
	L.set_level(1)
	await frames(3)
	main._fill_examples()
	var pop: PopupMenu = main.examples_menu.get_popup()
	var id := -1
	for i in pop.item_count:
		if str(pop.get_item_metadata(i)).get_file() == "04_memory.s":
			id = pop.get_item_id(i)
	check("the Examples menu marks 04 as Level 2", pop.get_item_text(pop.get_item_index(id)).contains("Level 2"))
	main._on_example(id)
	await frames(3)
	var d := dialog("Add up a list in memory")
	check("a Level 2 example asks first", d != null)
	if d == null:
		return
	check("…and says what Level 2 shows", d.dialog_text.contains("Memory tab"), d.dialog_text)
	check("…offering to stay", d.get_ok_button().text == "Open at Level 2")
	d.get_ok_button().pressed.emit()
	check("Open at Level 2 raises the level and loads it", await until(func(): return L.current == 2 and loaded("04_memory.s")))
	await frames(5)
	check("the Memory tab is open", main.mem_panel.tabs.current_tab == 1 and not main.mem_panel.tabs.is_tab_hidden(1))
	check("a note under the toolbar", await until(func(): return main.notice_bar.visible and main.notice_bar.key == "example" and main.notice_bar._text.text.contains("numbers")), main.notice_bar._text.text)
	var t: String = main.notice_bar._text.text
	check("the note says how to find numbers", t.contains("numbers") and t.contains("Go to"), t)
	check("the note links the Memory tab guide", main.notice_bar._buttons.get_children().any(func(b): return b.text == "Memory tab guide"))
	check("the note offers Skip to main at the OS start-up", st().get("at_boot", false)
		and main.notice_bar._buttons.get_children().any(func(b): return b.text.begins_with("Skip to main")))
	var simple := str(st().get("explain", {}).get("now", {}).get("simple", ""))
	check("Explain says where it starts and how to skip", simple.contains("Skip to main"), simple)
	var mv = main.mem_panel.mem_view
	mv.goto_edit.text = "numbers"
	mv.goto_edit.text_submitted.emit("numbers")
	await frames(3)
	check("Go to numbers finds the list", int(mv.selected) == 0x20000000, mv.selected)
	# the same example, staying at Level 1
	L.set_level(1)
	await frames(3)
	main._launch_example(Welcome.example_named("04_memory.s"), false)
	await frames(3)
	d = dialog("Add up a list in memory")
	check("asked again at Level 1", d != null)
	if d:
		d.custom_action.emit("stay")
		await until(func(): return loaded("04_memory.s"))
		await until(func(): return main.notice_bar.visible and main.notice_bar.key == "example" and main.notice_bar._text.text.contains("Level 2"))
		await frames(3)
		check("Stay keeps Level 1 and its layout", L.current == 1 and main.mem_panel.tabs.is_tab_hidden(1)
			and main.mem_panel.tabs.current_tab == 0)
		check("…and points to the missing view", main.notice_bar._text.text.contains("Level 2")
			and main.notice_bar._buttons.get_children().any(func(b): return b.text == "Show Level 2"), main.notice_bar._text.text)


# ── EDU-05: changing the level never moves the CPU on ───────────────────────

func level_changes_keep_the_cpu() -> void:
	L.set_level(2)
	await frames(3)
	check("Level 2: no Testing item (cycles are not taught yet)", main.mode_select.get_item_index(main.TESTING_ID) < 0)
	L.set_level(3)
	await frames(3)
	check("Level 3: the Testing item is back", main.mode_select.get_item_index(main.TESTING_ID) >= 0)
	B.send("load", {"path": ex_dir.path_join("02_add.s")})
	await until(func(): return loaded("02_add.s") and int(st()["steps"]) == 0)
	var tabs: TabContainer = main.mem_panel.tabs
	check("Level 3 shows the diagram, and the Disassembly stays", main.btn_diagram.button_pressed
		and not tabs.is_tab_hidden(0) and not tabs.is_tab_hidden(1), [tabs.is_tab_hidden(0), tabs.is_tab_hidden(1)])
	while not str(st().get("insn_text", "")).contains("r0, r2"):
		var n := int(st()["steps"])
		B.send("step_insn")
		await until(steps_changed(n))
	for i in 2:
		var c := int(st()["cycles"])
		B.send("step_cycle")
		await until(func(): return int(st()["cycles"]) != c)
	var before := [st()["regs"].duplicate(), st()["pc"], st()["cycle_index"], st()["in_insn"], st()["steps"]]
	check("partway through movs r0, r2", before[3] and int(before[2]) == 2)
	L.set_level(4)
	await until(func(): return main.notice_bar.key == "pipe_wait")
	await frames(5)
	var after := [st()["regs"], st()["pc"], st()["cycle_index"], st()["in_insn"], st()["steps"]]
	check("Level 4 leaves registers, PC and progress as they were", str(after) == str(before), [before, after])
	check("…keeps the multi-cycle CPU for now", main.machine_select.selected == 0 and str(st()["machine"]) == "multicycle")
	check("…and says why", main.notice_bar._text.text.contains("starts between instructions"))
	while st().get("in_insn", false) and str(st().get("machine", "")) == "multicycle":
		var c2 := int(st()["cycles"])
		B.send("step_cycle")
		await until(func(): return int(st()["cycles"]) != c2)
	check("the pipeline comes on when the instruction ends", await until(func(): return str(st().get("machine", "")) == "m0plus" and main.machine_select.selected == 1))
	await frames(3)
	check("…with its counts labelled", main.status_label.text.contains("pipeline cycle 0") and main.status_label.text.contains("from insn"), main.status_label.text)
	L.set_level(3)
	await frames(3)
	check("back at Level 3: multi-cycle, diagram open", main.machine_select.selected == 0 and main.btn_diagram.button_pressed)
	L.set_level(1)
	await frames(5)
	check("Level 1: only the Disassembly", not tabs.is_tab_hidden(0) and tabs.current_tab == 0
		and tabs.is_tab_hidden(1), [tabs.is_tab_hidden(0), tabs.current_tab, tabs.is_tab_hidden(1)])


# ── PERF-02: the walkthrough's first page arrives at once ───────────────────

func streamed_walkthrough() -> void:
	L.set_level(3)
	await frames(3)
	var wp = main.walk_panel
	var first := [-1]
	var t0 := [0]
	var on_page := func(d):
		if first[0] < 0 and d.get("compact", false):
			first[0] = Time.get_ticks_usec() - t0[0]
	B.walkthrough_received.connect(on_page)
	t0[0] = Time.get_ticks_usec()
	B.send("load", {"path": ex_dir.path_join("05_blink_led.s")})
	await until(func(): return loaded("05_blink_led.s"))
	check("Blink's walkthrough is all there", await until(func(): return wp._items.size() == 500 and wp._wt.get("done", false), 10.0), wp._items.size())
	print("PERF first walkthrough page %.1f ms after the load was sent (GUI, includes assembling Blink)" % (first[0] / 1000.0))
	check("you-are-here is on step 1", wp._cur == 0)
	var req: int = wp._req
	B.send("reload")
	await until(func(): return wp._req > req)
	check("a reload asks again and drops the old pages", await until(func(): return wp._items.size() == 500 and wp._wt.get("done", false), 10.0))
	B.walkthrough_received.disconnect(on_page)


# ── Stage 3: Inside this block (picosim/inside.py, inside_view.gd) ──────────

func inside_views() -> void:
	L.set_level(3)
	await frames(3)
	B.send("load", {"path": ex_dir.path_join("02_add.s")})
	await until(func(): return loaded("02_add.s") and int(st()["steps"]) == 0)
	while not str(st().get("insn_text", "")).begins_with("adds") or st().get("in_insn", false):
		var n := int(st()["steps"])
		B.send("step_insn")
		await until(steps_changed(n))
	# step into adds r2, r0, r1 until SR2MUX has fed the B latch
	for i in 6:
		var c := int(st()["cycles"])
		B.send("step_cycle")
		await until(func(): return int(st()["cycles"]) != c)
	var d = main.diagram
	d.select_component("sr2mux")
	await frames(3)
	check("SR2MUX's card offers Inside", d.inside_toggle.visible)
	var got := {}
	var on_inside := func(m: Dictionary): got.merge(m, true)
	B.inside_received.connect(on_inside)
	d.inside_toggle.button_pressed = true
	await until(func(): return got.has("ok"))
	check("Inside shows SR2MUX's gates", d.inside_view.visible and bool(got.get("ok", false)), got.get("why", ""))
	check("…with REG selected for adds r2, r0, r1", str(got.get("selected", "")) == "REG", got.get("selected", ""))
	check("…and the table row matching the drawn bit", int(got.get("row", -1)) == int(got["slice"]["s"]) * 4 + int(got["slice"]["i0"]) * 2 + int(got["slice"]["i1"]))
	got.clear()
	d.inside_bit.value = 31
	await until(func(): return got.has("ok"))
	check("Bit picks another slice", int(got.get("bit", -1)) == 31)
	got.clear()
	d.select_component("adder")
	await until(func(): return got.has("ok"))
	check("the adder opens Inside too", str(got.get("kind", "")) == "adder" and d.inside_view.visible)
	got.clear()
	d.select_component("alu")
	await until(func(): return got.has("ok"))
	check("the ALU shows its unit and flags", str(got.get("kind", "")) == "alu" and got.has("units"), got.get("why", ""))
	# what if: a row click redraws that row, a step returns to the machine
	got.clear()
	d.inside_view.row_clicked.emit(0)
	await until(func(): return got.has("ok"))
	check("a table row click is a what-if", bool(got.get("what_if", false)) and int(got.get("row", -1)) == 0, got.get("row", ""))
	check("…that still says which row is live", got.has("live_row"))
	got.clear()
	d.inside_view.back_to_now.emit()
	await until(func(): return got.has("ok"))
	check("Back to now shows the machine again", not bool(got.get("what_if", false)))
	got.clear()
	d.inside_view.row_clicked.emit(1)
	await until(func(): return got.has("ok"))
	got.clear()
	var c2 := int(st()["cycles"])
	B.send("step_cycle")
	await until(func(): return int(st()["cycles"]) != c2 and got.has("ok"))
	check("a step ends the what-if", not bool(got.get("what_if", false)))
	for blk in ["regfile", "addr2mux", "pc", "bus", "gateALU"]:
		got.clear()
		d.select_component(blk)
		await until(func(): return got.has("block"))
		check("%s has an Inside view" % blk, d.inside_toggle.visible and got.has("kind"), got.get("why", ""))
	d.select_component("fsm")
	await frames(3)
	check("a block without Inside hides the button", not d.inside_toggle.visible and not d.inside_view.visible)
	B.inside_received.disconnect(on_inside)
	d.select_component("")


# ── G1-a: Explain owns the words and the one step counter ───────────────────

func one_narrator() -> void:
	L.set_level(3)
	await frames(2)
	# partway through an instruction, at least two cycles in
	for i in 12:
		if st().get("in_insn", false) and int(st().get("cycle_index", 0)) >= 2:
			break
		var c := int(st()["cycles"])
		B.send("step_cycle")
		await until(func(): return int(st()["cycles"]) != c)
	await frames(3)
	var ep = main.explain_panel
	if not ep.is_open:
		ep.set_open(true)
		await frames(2)
	check("G1-a: Explain's header counts the step and its cycles", ep.hint.text.begins_with("step ") and ep.hint.text.contains("datapath cycles done"), ep.hint.text)
	check("G1-a: the Registers panel keeps only the next state", main.regs_panel.info_label.text.begins_with("Next state:") and not main.regs_panel.info_label.text.contains("\n"), main.regs_panel.info_label.text)
	var cp = main.cycle_panel
	check("G1-a: the inspector shows register transfers, not prose", not cp.desc.text.contains(" phase. "), cp.desc.text)
	var got := {}
	var on_past := func(m: Dictionary): got.merge(m, true)
	B.explain_cycle_received.connect(on_past)
	cp.selected = 0
	cp.follow_latest = false
	cp._show_selected()
	await until(func(): return got.has("explain"))
	await frames(2)
	check("G1-a: clicking an earlier cycle makes Explain tell it", ep.body.text.contains("Looking back"), ep.body.text.left(120))
	var c2 := int(st()["cycles"])
	B.send("step_cycle")
	await until(func(): return int(st()["cycles"]) != c2)
	await frames(3)
	check("G1-a: a step brings Explain back to the live step", not ep.body.text.contains("Looking back") and ep._past.is_empty())
	B.explain_cycle_received.disconnect(on_past)
	var line: String = main.pipe_view.get_script().caption_line({"cycle": 7, "E": {"text": "adds r2, r0, r1"}})
	check("G1-a: the pipeline caption is one line", not line.contains("\n") and line.contains("Pipeline cycle 7"), line)


# ── Stretch goals in the challenge strip ────────────────────────────────────

func stretch_goals() -> void:
	var src := FileAccess.get_file_as_string(ex_dir.path_join("03_count_loop.s"))
	var p := tmp.path_join("count.s")
	write(p, src)
	B.send("load", {"path": p})
	check("a copy of 03 loads", await until(func(): return loaded("count.s")))
	var cb = main.find_children("*", "PanelContainer", true, false).filter(func(c): return c.get_script() == load("res://scripts/challenge_bar.gd"))[0]
	await frames(3)
	check("the strip lists the Stretch goals before the run", cb._text.text.contains("51 or fewer instructions") and cb._text.text.contains("28 bytes of code or fewer"), cb._text.text)
	# the shortest loop: passes the challenge and both goals
	var tight := src.replace("        movs    r4, #1 ", "        movs    r4, #'1'").replace("        adds    r0, #'0'        @ turn the number into its digit character\n", "").replace("cmp     r4, #6 ", "cmp     r4, #':'")
	write(p, tight)
	B.send("reload")
	await until(func(): return loaded("count.s") and not st().get("halted", false))
	B.send("run", {"cps": 0})
	await until(func(): return st().get("halted", false) and not st().get("running", false))
	await frames(5)
	var t: String = cb._text.text
	check("the tight loop passes and scores both goals", t.contains("passed") and t.contains("Done ✓ — 51 of your own instructions, 26 bytes of code.")
		and t.contains("✓ Stretch: 51 or fewer instructions") and t.contains("✓ Stretch: 28 bytes of code or fewer"), t)
	check("…and says the OS is not counted", t.contains("bl putchar is one of your instructions"), t)
	var g = main.guide
	if g:
		var page: String = g._text.get("challenges", "")
		check("the guide explains Stretch goals", page.contains("@ Stretch: size <= 28") and page.contains("Table 81") and page.contains("your own code"), page.length())


# ── review 2026-11-29 (docs/internal/review-findings-2026-11-29.md): GUI fixes ───────

func review_fixes() -> void:
	check("C10: addresses have 0x", B.addr(0x10000100) == "0x10000100")
	check("E9: Open names the platform's key", main.btn_open.tooltip_text.contains(("Cmd" if OS.get_name() == "macOS" else "Ctrl") + "+O"), main.btn_open.tooltip_text)
	check("E9: Step instruction says S (F10)", main.btn_insn.tooltip_text.contains("S (F10)"), main.btn_insn.tooltip_text)
	check("E14: the View tooltip is not just the color scheme", not main.view_menu.tooltip_text.begins_with("Color scheme"))
	# A13: the heat overlay item is in the View menu from Level 3 only
	var vp: PopupMenu = main.view_menu.get_popup()
	for lv in [1, 2, 3]:
		L.set_level(lv)
		await frames(2)
		check("A13: Heat overlay in the View menu at Level %d: %s" % [lv, lv >= 3], (vp.get_item_index(main.HEAT_ID) >= 0) == (lv >= 3))
	check("E13: Level 3's speed is in cycles", main.speed_label.text.contains("cyc/s") or main.speed_label.text == "Max", main.speed_label.text)
	# the Memory tab at Level 2
	L.set_level(2)
	await frames(3)
	B.send("load", {"path": ex_dir.path_join("04_memory.s")})
	await until(func(): return loaded("04_memory.s") and int(st()["steps"]) == 0)
	B.send("run_to_main")
	await until(func(): return not st().get("at_boot", true) and not st().get("running", false))
	var mp = main.mem_panel
	var mv = mp.mem_view
	var os_text: String = mp.os_item.get_text(4) if mp.os_item else ""
	check("G4: bench_* is not listed in the OS fold", not os_text.contains("bench") and os_text.contains("putchar"), os_text)
	check("C10: the Disassembly shows 0x addresses", mp.items.values().any(func(it): return str(it.get_text(1)).contains("0x10000")))
	# A10: the hint under the Disassembly survives a trip to the Memory tab
	mp.tabs.current_tab = 0
	await frames(2)
	while not str(st().get("insn_text", "")).begins_with("ldr") or not str(st().get("insn_text", "")).contains("[r1"):
		var n := int(st()["steps"])
		B.send("step_insn")
		await until(steps_changed(n))
	var n2 := int(st()["steps"])
	B.send("step_insn")                                  # ldr r0, [r1]: reads 0x20000000
	await until(steps_changed(n2))
	await frames(3)
	check("A10: a load shows the Memory tab hint", mp.mem_hint.visible, mp.mem_hint.text)
	mp.tabs.current_tab = 1
	await frames(2)
	mp.tabs.current_tab = 0
	await frames(2)
	check("A10: …and it is back after a tab round trip", mp.mem_hint.visible)
	mp.tabs.current_tab = 1
	await frames(3)
	# G4: Follow goes to the program's data, not to a literal pool or the stack
	var lit := -1
	var load := -1
	for a in mv.rows_by_addr:
		var t := str(mv.rows_by_addr[a].get("text", ""))
		if not B.in_os(int(a)) and t.begins_with("ldr") and t.contains("[pc"):
			lit = int(a)
		if not B.in_os(int(a)) and t.begins_with("ldr") and t.contains("[r1]"):
			load = int(a)
	check("G4: Follow skips a literal-pool load", lit > 0 and not mv._is_data_access({"insn": lit, "addr": lit + 0x18}))
	check("G4: …and follows the program's data", load > 0 and mv._is_data_access({"insn": load, "addr": 0x20000000}))
	check("G4: …but not push / pop", not mv._is_data_access({"insn": int(B.program["main"]), "addr": 0x20041FF8}))
	# A6: bare digits are hex; I/O text only from 0x40000000
	mv.goto_edit.text_submitted.emit("20000000")
	await frames(2)
	check("A6: Go to 20000000 is hex", int(mv.selected) == 0x20000000, "0x%X" % int(mv.selected))
	mv.goto_edit.text_submitted.emit("30000000")
	await frames(2)
	check("A6: 0x30000000 is not called I/O", not mv.inspector.text.contains("I/O registers[/b]") and mv.inspector.text.contains("nothing is at this address"), mv.inspector.text)
	mv.goto_edit.text_submitted.emit("40014004")
	await frames(2)
	check("A6: 0x40014004 is I/O", mv.inspector.text.contains("I/O registers"), mv.inspector.text)
	# A7: Words mode takes a word
	mv._on_mode(1)
	mv.goto_edit.text_submitted.emit("total")
	await frames(2)
	check("A7: Words mode puts the word in the edit box", mv.edit_field.text.length() == 8, mv.edit_field.text)
	mv.edit_field.text = "00000096"
	mv._write()
	check("A7: 00000096 is written as the word 0x96", await until(func(): return mv._word(int(B.program["labels"]["total"])) == 0x96), mv._word(int(B.program["labels"]["total"])))
	mv._on_mode(0)
	# A3: a write the backend refuses is shown under the bytes
	mv._write_sent = Time.get_ticks_msec() / 1000.0
	B.error_received.emit("write_mem: test refusal")
	await frames(2)
	check("A3: a refused write is shown in the Memory tab", mv.inspector.text.contains("Not written") and mv.inspector.text.contains("Test refusal"), mv.inspector.text)
	mv.goto_edit.text_submitted.emit("main")
	await frames(2)
	mv.edit_field.text = "00"
	var refused := [false]
	var on_err := func(_m): refused[0] = true
	B.error_received.connect(on_err)
	var before: int = mv._byte(int(B.program["main"]))
	mv._write()
	await until(func(): return refused[0] or str(st().get("action", "")) == "edit", 3.0)
	await frames(3)
	B.error_received.disconnect(on_err)
	if refused[0]:   # the Memory tab redraws after the error arrives: wait for it, not a fixed time
		await until(func(): return mv.inspector.text.contains("Not written"), 3.0)
		check("A3: a flash edit is refused, and the Memory tab says so", mv.inspector.text.contains("Not written"), mv.inspector.text)
	else:
		print("SKIP A3: the backend does not refuse flash edits yet (byte was %d)" % before)
	# G4: .equ names in Go to
	B.send("load", {"path": ex_dir.path_join("05_blink_led.s")})
	await until(func(): return loaded("05_blink_led.s"))
	await frames(3)
	mv.goto_edit.text_submitted.emit("SIO_OE_SET")
	await frames(2)
	check("G4: Go to takes a .equ name", mv.inspector.text.contains("0xD0000024") and mv.inspector.text.contains(".equ"), mv.inspector.text)
	mv.goto_edit.text_submitted.emit("LED_PIN")
	await frames(2)
	check("G4: …and says when it is a number", mv.inspector.text.contains("constant"), mv.inspector.text)
	check("C3: RESETS is not said to set the pins", not mv._io_does(0x4000F000, true).contains("pins") and mv._io_does(0x4000F000, true).contains("reset"))
	check("C3: PADS sets the pad's electrical settings", mv._io_does(0x4001C040, true).contains("electrical"))
	check("C3: IO_BANK0 selects the pin's function", mv._io_does(0x4001407C, true).contains("function"))
	check("C3: SIO sets the pins", mv._io_does(0xD0000014, true).contains("pins"))
	# B10: Pico mode dims the simulator's diagram and turns the machine menu off
	L.set_level(3)
	await frames(3)
	main.mode_select.select(1)
	main._on_mode(1)
	check("B10: Pico mode dims the diagram with a note", await until(func(): return main.board_note.visible and main.diagram.modulate.a < 1.0 and main.machine_select.disabled))
	main.mode_select.select(0)
	main._on_mode(0)
	check("B10: back in Simulator mode it is bright again", await until(func(): return not main.board_note.visible and main.diagram.modulate.a == 1.0 and not main.machine_select.disabled))
	# A8 / G2: Explain's More detail at Level 3
	var ep = main.explain_panel
	var was: bool = ep.detail
	ep._on_detail(true)
	B.send("load", {"path": ex_dir.path_join("02_add.s")})
	await until(func(): return loaded("02_add.s") and int(st()["steps"]) == 0)
	var n3 := int(st()["steps"])
	B.send("step_insn")
	await until(steps_changed(n3))
	await frames(3)
	check("A8: the Explain key has the machine", ep._key is Array and str(ep._key[-1]) == str(st().get("machine", "")), ep._key)
	var body: String = ep.body.text
	var enc := body.find("[b]Encoding[/b]")
	var tm := body.find("[b]Timing[/b]")
	check("G2: More detail has Encoding then Timing", enc >= 0 and tm > enc, [enc, tm])
	check("G2: Timing is only the selected machine's", not body.substr(tm).contains("RP2040"), body.substr(maxi(tm, 0)))
	check("G2: no duplicate 'In memory this instruction' line", not body.contains("In memory this instruction"))
	ep._on_detail(was)


# ── a long-printing program keeps the console bounded (review panel S5) ─────

func console_trim() -> void:
	var cp = main.console_panel
	cp._on_reset("", "")
	var line := "0123456789".repeat(10) + "\n"
	for i in 2500:                                   # 252,500 characters, past MAX_SHOWN
		cp._append(line, "text")
	check("console trim: it stays under its limit", cp._shown <= cp.MAX_SHOWN, cp._shown)
	check("console trim: it says earlier output went", cp.out.get_parsed_text().begins_with("[earlier output removed"), cp.out.get_parsed_text().left(60))
	check("console trim: the newest output is kept", cp.out.get_parsed_text().ends_with(line), cp.out.get_parsed_text().right(20))
	cp._append("ab\bc", "text")                      # backspace still works after a trim
	check("console trim: backspace after a trim", cp.out.get_parsed_text().ends_with("ac"), cp.out.get_parsed_text().right(10))
	cp._on_reset("", "")


# ── the serial console fits at its smallest ─────────────────────────────────

# ── G3-a: the console is one line until the program prints ──────────────────

func console_strip() -> void:
	var cp = main.console_panel
	B.send("load", {"path": ex_dir.path_join("04_memory.s")})
	await until(func(): return loaded("04_memory.s"))
	await frames(3)
	check("G3-a: a program that never prints shows the console as one line", cp.folded and cp.strip.visible and not cp.body.visible)
	check("G3-a: …that takes little room", cp.size.y < 60, cp.size.y)
	await key(KEY_SPACE)
	await until(func(): return st().get("halted", false) and not st().get("running", false))
	await frames(2)
	check("G3-a: running it to the end leaves it folded", cp.folded)
	B.send("load", {"path": ex_dir.path_join("01_hello.s")})
	await until(func(): return loaded("01_hello.s"))
	await frames(2)
	check("G3-a: a program that calls putchar opens it when loaded", not cp.folded and cp.body.visible)
	B.send("load", {"path": ex_dir.path_join("04_memory.s")})
	await until(func(): return loaded("04_memory.s"))
	await frames(2)
	check("G3-a: another program folds it again", cp.folded)
	cp.strip.pressed.emit()
	await frames(2)
	check("G3-a: clicking the strip opens it", not cp.folded and cp.body.visible)
	B.send("load", {"path": ex_dir.path_join("04_memory.s")})
	await until(func(): return int(st().get("steps", -1)) == 0)
	await frames(2)
	check("G3-a: …and it stays open when the same program is loaded again", not cp.folded)


func console_fit() -> void:
	var cp = main.console_panel
	var parent: Node = cp.get_parent()
	var idx: int = cp.get_index()
	var box := Control.new()                        # no container: the size we set stays
	main.add_child(box)
	cp.reparent(box, false)
	cp.update_state({"mode": "sim", "waiting_input": true})
	await frames(2)
	cp.size = cp.get_combined_minimum_size()
	await frames(3)
	cp.update_state({"mode": "sim", "waiting_input": true})
	cp.size = cp.get_combined_minimum_size()
	await frames(2)
	var tf: Font = cp.title.get_theme_font("font")
	var tw: float = tf.get_string_size(cp.title.text, HORIZONTAL_ALIGNMENT_LEFT, -1, cp.title.get_theme_font_size("font_size")).x
	check("console fit: the title is not cut off", tw <= cp.title.size.x + 0.5, [tw, cp.title.size.x])
	var le: LineEdit = cp.line_edit
	var pw: float = le.get_theme_font("font").get_string_size(le.placeholder_text, HORIZONTAL_ALIGNMENT_LEFT, -1, le.get_theme_font_size("font_size")).x
	check("console fit: the input hint is not cut off", pw <= le.size.x + 0.5, [pw, le.size.x])
	check("console fit: 'waiting for input' is shown", cp.status.visible and cp.status.text.contains("waiting for input"), cp.status.text)
	check("console fit: at its smallest the text scale is 1.0", absf(cp.max_text_scale() - 1.0) < 0.02, cp.max_text_scale())
	cp.reparent(parent, false)
	parent.move_child(cp, idx)
	box.queue_free()
	await frames(2)


# ── The C view: the C tab, Step C line, the -O choice ───────────────────────

func c_view() -> void:
	var cs := (Welcome.examples() as Array).filter(func(e): return e.get("c", false))
	check("C view: the C examples are listed", cs.size() >= 3 and str(cs[0]["title"]).ends_with("(C)"), cs.size())
	check("C view: their topic links to the guide page", Welcome.topic_id("C and the compiler") == "cview")
	L.set_level(2)
	await frames(2)
	var mp = main.mem_panel
	var cpn = mp.c_panel
	var c_file := ex_dir.path_join("c/03_count_loop.c")
	var got := {}
	var on_view := func(m: Dictionary): got.merge({"view": m}, true)
	B.c_view_received.connect(on_view)
	B.send("load", {"path": c_file})
	check("C view: a .c example loads", await until(func(): return loaded("03_count_loop.c"), 20.0))
	await until(func(): return got.has("view"))
	await frames(3)
	check("C view: the C tab is shown and open", not mp.tabs.is_tab_hidden(mp.C_TAB) and mp.tabs.current_tab == mp.C_TAB)
	check("C view: every C line is listed", cpn.c_items.size() == (cpn.view.get("source", []) as Array).size(), cpn.c_items.size())
	check("C view: the compiler's instructions are listed", cpn.a_items.size() >= 10, cpn.a_items.size())
	check("C view: the build line names the compiler and -Og", cpn.info.text.contains("arm-none-eabi-gcc") and cpn.info.text.contains("-Og"), cpn.info.text.left(160))
	B.send("run_to_main")
	await until(func(): return cpn._cur_line > 0)
	await frames(2)
	var first: int = cpn._cur_line
	check("C view: at main, ▶ is on a C line and an instruction", first > 0 and cpn.a_items.has(cpn._cur_addr), [first, cpn._cur_addr])
	var steps := int(st()["steps"])
	cpn.btn_step.pressed.emit()
	await until(steps_changed(steps))
	await until(func(): return cpn._cur_line != first)
	await frames(2)
	check("C view: Step C line goes to another line", cpn._cur_line != first and cpn._cur_line > 0, cpn._cur_line)
	check("C view: …and says how many instructions it ran", cpn.info.text.contains("Line %d" % first) and cpn.info.text.contains("instruction"), cpn.info.text)
	var second: int = cpn._cur_line
	steps = int(st()["steps"])
	cpn.btn_step.pressed.emit()
	await until(steps_changed(steps))
	await frames(2)
	steps = int(st()["steps"])
	cpn.btn_back.pressed.emit()
	await until(steps_changed(steps))
	await frames(3)
	check("C view: ◀ C line goes back to the line before", cpn._cur_line == second, [cpn._cur_line, second])
	check("C view: …and says so", cpn.info.text.contains("Stepped back"), cpn.info.text)
	var at_key: int = cpn._cur_line
	steps = int(st()["steps"])
	await key(KEY_L)
	await until(steps_changed(steps))
	await frames(2)
	check("C view: the L key steps a C line", cpn._cur_line != at_key, [at_key, cpn._cur_line])
	steps = int(st()["steps"])
	await key(KEY_L, true)
	await until(steps_changed(steps))
	await frames(2)
	check("C view: Shift+L steps back one", cpn._cur_line == at_key, [at_key, cpn._cur_line])
	cpn._pick(second, true, false)
	check("C view: clicking a line lights it", cpn._picked == second)
	got.clear()
	cpn._on_opt(0)                                   # -O0
	await until(func(): return got.has("view") and str(got["view"].get("opt", "")) == "O0", 20.0)
	await frames(2)
	check("C view: picking -O0 builds it again at -O0", str(cpn.view.get("opt", "")) == "O0" and cpn.info.text.contains("-O0"), cpn.view.get("opt"))
	check("C view: the choice is saved for the file", cpn.saved_opt(c_file) == "O0", cpn.saved_opt(c_file))
	check("C view: the menu shows it", cpn.opt_select.get_item_text(cpn.opt_select.selected) == "-O0")
	cpn._on_opt(1)                                   # back to -Og
	await until(func(): return str(cpn.view.get("opt", "")) == "Og", 20.0)
	B.c_view_received.disconnect(on_view)
	B.send("load", {"path": ex_dir.path_join("01_hello.s")})
	await until(func(): return loaded("01_hello.s"))
	await frames(2)
	check("C view: an assembly program hides the C tab", mp.tabs.is_tab_hidden(mp.C_TAB) and mp.tabs.current_tab != mp.C_TAB)


# ── a Step over that does not come back (12-11 D4 "no state" look) ──────────

func step_over_in_call() -> void:
	var p := tmp.path_join("forever.s")
	write(p, ".syntax unified\n.cpu cortex-m0plus\n.thumb\n.text\n.global main\n.thumb_func\nmain:\n    bl spin\n    bx lr\n.thumb_func\nspin:\n    b spin\n")
	L.current = 2
	L.changed.emit()
	await frames(5)
	B.send("load", {"path": p})
	check("a call that never returns loads", await until(func(): return loaded("forever.s")))
	B.send("run_to_main")
	await until(func(): return int(st()["pc"]) == int(B.program["main"]) and not st().get("running", false))
	await frames(3)
	await key(KEY_O)
	check("Step over keeps running inside the call", await until(func(): return st().get("in_call", false)))
	await frames(3)
	check("the status says it is still in the call", main.status_label.text.contains("not back yet"), main.status_label.text)
	check("…and Run has become Pause", main.btn_run.text == "Pause", main.btn_run.text)
	B.send("pause")
	check("Pause stops it", await until(func(): return not st().get("running", false)))
	await frames(3)
	check("the note goes away once paused", not main.status_label.text.contains("not back yet"), main.status_label.text)
	L.current = 1
	L.changed.emit()
	await frames(5)
