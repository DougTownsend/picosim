extends SceneTree
## Stage 5 T6: the dual-core GUI, headless against a real backend.
## tests/test_gui_dual.py starts the backend and runs
##   godot --headless --path gui --script tests/gui/dual_flows.gd -- --port P --tmp DIR
## Each check prints PASS or FAIL; the exit code is the number of failures.

const TWO := """.syntax unified
.cpu cortex-m0plus
.thumb
.global core1_entry
.thumb_func
core1_entry:
    movs r5, #42
    movs r0, #66
    bl   putchar
    movs r0, #10
    bl   putchar
    ldr  r3, =0xD0000000
    movs r0, #7
    str  r0, [r3, #0x54]
    sev
1:  wfe
    b    1b
.global main
.thumb_func
main:
    push {r4, lr}
    ldr  r0, =core1_entry
    movs r1, #0
    bl   launch_core1
    ldr  r3, =0xD0000000
2:  ldr  r0, [r3, #0x50]
    lsrs r0, r0, #1
    bcs  3f
    wfe
    b    2b
3:  ldr  r4, [r3, #0x58]
    movs r0, #65
    bl   putchar
    movs r0, #10
    bl   putchar
    movs r0, r4
    pop  {r4, pc}
"""

const ONE := """.syntax unified
.cpu cortex-m0plus
.thumb
.global main
.thumb_func
main:
    movs r0, #65
    bl   putchar
    movs r0, #5
    bx   lr
"""

var main: Control
var B: Node
var L: Node
var fails := 0
var tmp := ""


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--tmp" and i + 1 < args.size():
			tmp = args[i + 1]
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


func st() -> Dictionary:
	return B.state


func write(path: String, text: String) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(text)
	f.close()


func load_and_run(path: String) -> void:
	B.send("load", {"path": path})
	await until(func(): return st().get("loaded", false) and str(st().get("path", "")) == path and str(B.program.get("path", "")) == path)
	await frames(3)


func run_to_end() -> void:
	B.send("run", {"cps": 0})
	await until(func(): return st().get("halted", false) and not st().get("running", false))
	await frames(5)


func _run() -> void:
	check("backend connected", await until(func(): return B.online and st().has("loaded")))
	await frames(5)
	var one := tmp.path_join("one.s")
	var two := tmp.path_join("two.s")
	write(one, ONE)
	write(two, TWO)
	L.set_level(3)
	await frames(3)
	var tabs: TabContainer = main.mem_panel.tabs

	# a single-core program looks as before
	await load_and_run(one)
	await run_to_end()
	check("one core: no dual in the state", st().get("dual") == null, st().get("dual"))
	check("one core: no core tabs", not main.core_tabs.visible)
	check("one core: no badge", not main.core_badge.visible)
	check("one core: no SIO tab", tabs.is_tab_hidden(2))
	check("one core: no console core marks", not main.console_panel.marks_box.visible)
	check("one core: Registers title unchanged", main.regs_panel.title_label.text == "Registers", main.regs_panel.title_label.text)
	check("one core: no core 1 arrow", main.mem_panel.cur1_item == null)

	# two cores, Level 3
	await load_and_run(two)
	check("two cores before launch: no tabs yet", not main.core_tabs.visible and st().get("dual") == null)
	await run_to_end()
	var d = st().get("dual")
	check("two cores: dual in the state", d is Dictionary, d)
	if not d is Dictionary:
		print("done: %d failing" % fails)
		quit(fails)
		return
	check("core tabs shown", main.core_tabs.visible)
	check("core 0 finished, core 1 asleep: both hollow", main.core_tabs._btns[0].text == "Core 0 ○" and main.core_tabs._btns[1].text == "Core 1 ○",
		[main.core_tabs._btns[0].text, main.core_tabs._btns[1].text])
	check("no badge at Level 3", not main.core_badge.visible)
	check("SIO tab offered", not tabs.is_tab_hidden(2))
	check("core 1's arrow in the Disassembly", main.mem_panel.cur1_item != null)
	check("Registers say Core 0", main.regs_panel.title_label.text.begins_with("Core 0"), main.regs_panel.title_label.text)
	# the console marks which core printed
	check("console marks box shown", main.console_panel.marks_box.visible)
	var text: String = main.console_panel.out.get_parsed_text()
	check("console: core 1's line marked 1", text.contains("1 B"), text)
	check("console: core 0's line marked 0", text.contains("0 A"), text)
	main.console_panel.marks_box.button_pressed = false
	await frames(2)
	text = main.console_panel.out.get_parsed_text()
	check("console marks can be turned off", text.contains("B\nA") and not text.contains("1 B"), text)
	main.console_panel.marks_box.button_pressed = true

	# the Core 1 tab: Registers and the diagram follow it
	main.core_tabs._btns[1].emit_signal("pressed")
	main.core_tabs._btns[1].button_pressed = true
	await frames(3)
	var c1: Dictionary = st()["dual"]["cores"][1]
	check("Registers say Core 1", main.regs_panel.title_label.text.begins_with("Core 1"), main.regs_panel.title_label.text)
	check("R5 shows core 1's 42", main.regs_panel.reg_edits[5].text.contains("42") or main.regs_panel.reg_edits[5].text.to_lower().contains("2a"),
		main.regs_panel.reg_edits[5].text)
	check("the diagram has core 1's registers", str(main.diagram.st.get("regs", [])) == str(c1["regs"]), [main.diagram.st.get("regs"), c1["regs"]])
	# the SIO panel
	tabs.current_tab = 2
	await frames(3)
	check("SIO view has the SIO state", not main.mem_panel.sio_view.sio.is_empty(), main.mem_panel.sio_view.sio)
	tabs.current_tab = 0

	# Levels 1-2: only the badge
	L.set_level(1)
	await frames(4)
	check("Level 1: no core tabs", not main.core_tabs.visible)
	# the program has finished: core 1 stopped with core 0 (decision E6)
	check("Level 1: badge says Core 1 has stopped", main.core_badge.visible and main.core_badge.text == "Core 1: stopped", [main.core_badge.visible, main.core_badge.text])
	check("Level 1: no SIO tab", tabs.is_tab_hidden(2))
	check("Level 1: no console marks", not main.console_panel.marks_box.visible)
	check("Level 1: Registers back to core 0", main.regs_panel.view_core == 0 and main.core_tabs.current == 0)
	L.set_level(3)
	await frames(3)

	# a new program goes back to one core
	await load_and_run(one)
	await frames(3)
	check("back to one core: tabs gone", not main.core_tabs.visible and main.core_tabs.current == 0)
	check("back to one core: SIO tab gone", tabs.is_tab_hidden(2))
	print("done: %d failing" % fails)
	quit(fails)
