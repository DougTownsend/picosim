extends SceneTree
## The GUI recovers when its backend stops (backend.gd _restart_server):
## a new server is started, the program that was open is loaded again, and
## the status line says so.  tests/test_gui_restart.py starts the first
## backend and runs
##   godot --headless --path gui --script tests/gui/restart_flow.gd -- --port P --tmp DIR
## Each check prints PASS or FAIL; the exit code is the number of failures.

const PROG := """.syntax unified
.cpu cortex-m0plus
.thumb
.global main
.thumb_func
main:
    push {lr}
    movs r0, #65
    bl   putchar
    movs r0, #5
    pop  {pc}
"""

var main: Control
var B: Node
var fails := 0
var tmp := ""


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--tmp" and i + 1 < args.size():
			tmp = args[i + 1]
	B = root.get_node("Backend")
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	_run.call_deferred()


func check(name: String, ok: bool, detail: Variant = "") -> void:
	print(("PASS " if ok else "FAIL ") + name + ("" if ok else "   (%s)" % str(detail)))
	if not ok:
		fails += 1


func until(cond: Callable, timeout := 15.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > timeout * 1000.0:
			return false
		await process_frame
	return true


func st() -> Dictionary:
	return B.state


func _run() -> void:
	check("backend connected", await until(func(): return B.online and st().has("loaded")))
	root.get_node("Level").set_level(3)
	var path := tmp.path_join("prog.s")
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(PROG)
	f.close()
	B.send("load", {"path": path})
	check("program loaded", await until(func(): return st().get("loaded", false) and str(st().get("path", "")) == path and str(B.program.get("path", "")) == path))
	for i in 3:
		await process_frame
	B.send("run", {"cps": 0})
	check("program ran", await until(func(): return st().get("halted", false)))

	# the server goes away (as after a crash): it ends when its GUI hangs up
	var pid_before: int = B._server_pid
	B.tcp.disconnect_from_host()
	check("a new server was started", await until(func(): return B.restarts == 1 and B._server_pid > 0 and B._server_pid != pid_before), [B.restarts, B._server_pid])
	check("connected to it", await until(func(): return B.online))
	check("the program is loaded again, from the start",
		await until(func(): return st().get("loaded", false) and str(st().get("path", "")) == path and not st().get("halted", true)),
		[st().get("path"), st().get("halted")])
	await until(func(): return "backend stopped" in main.console_panel.out.get_parsed_text(), 3.0)
	check("the console says it restarted", "a new one was started: prog.s was loaded again" in main.console_panel.out.get_parsed_text(), main.console_panel.out.get_parsed_text().right(300))
	B.send("run", {"cps": 0})
	check("it still runs", await until(func(): return st().get("halted", false)))
	print("done: %d failing" % fails)
	quit(fails)
