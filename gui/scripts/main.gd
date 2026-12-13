extends Control
## Top-level layout:
##   left  — registers (top) and memory (bottom)
##   right — toolbar, optional CPU diagram + cycle inspector, serial console
## While no program is loaded a welcome page (welcome.gd) replaces the panels.
## The Level menu (level.gd) decides which controls and panels are shown, so
## beginners start with only the basics; see _apply_level.

const AppPaths := preload("res://scripts/app_paths.gd")
const RegistersPanel := preload("res://scripts/registers_panel.gd")
const MemoryPanel := preload("res://scripts/memory_panel.gd")
const ConsolePanel := preload("res://scripts/console_panel.gd")
const DiagramView := preload("res://scripts/diagram_view.gd")
const CyclePanel := preload("res://scripts/cycle_panel.gd")
const PicoView := preload("res://scripts/pico_view.gd")
const PipelineView := preload("res://scripts/pipeline_view.gd")
const Welcome := preload("res://scripts/welcome.gd")
const SettingsDialog := preload("res://scripts/settings_dialog.gd")
const Spotlight := preload("res://scripts/spotlight.gd")
const Tour := preload("res://scripts/tour.gd")
const ChallengeBar := preload("res://scripts/challenge_bar.gd")
const HelpButton := preload("res://scripts/help_button.gd")
const ExplainPanel := preload("res://scripts/explain_panel.gd")
const WalkPanel := preload("res://scripts/walk_panel.gd")
const NoticeBar := preload("res://scripts/notice_bar.gd")
const CoreTabs := preload("res://scripts/core_tabs.gd")
const MACHINES := ["multicycle", "m0plus"]

## Clock-speed presets (cycles per second); 0 = as fast as possible.
const ZOOM_MIN := 0.5
const ZOOM_MAX := 3.0
const ZOOM_STEP := 0.1
const SETTINGS := "user://settings.cfg"
const TOUR_ID := 100              # View menu item: Show the tour again
const HEAT_ID := 101              # View menu item: Heat overlay on the CPU diagram
const KEYS_ID := 102              # View menu item: the guide's Keyboard shortcuts
const LAYOUT_ID := 103            # View menu item: the guide's Layout and zoom
const ABOUT_EXAMPLES_ID := 1000   # Examples menu item: the guide's page on the examples
const TESTING_ID := 7             # mode menu item: the Testing window
const RESTORE_EXAMPLE_ID := 1001  # Examples menu item: put the original back over the student's copy
const COPIES_FOLDER_ID := 1002    # Examples menu item: show the folder of the student's copies
const EDIT_COPY_ID := 1003        # Examples menu item: edit the student's copy of the example on screen
const HeatOverlay := preload("res://scripts/heat_overlay.gd")
const SPEEDS := [1, 2, 4, 8, 16, 50, 200, 1000, 10000, 100000, 0]
## Optional user guide: if this file is deleted the Guide button just disappears.
const GUIDE := "res://scripts/guide.gd"
## Text in a panel grows when the user drags a splitter to enlarge it.
const TEXT_SCALE_MAX := 3.0
## Theme font-size items that set a control's text size.
const FONT_ITEMS := ["font_size", "normal_font_size", "bold_font_size", "mono_font_size",
	"italics_font_size", "bold_italics_font_size", "title_button_font_size"]

var regs_panel
var mem_panel
var console_panel
var diagram
var cycle_panel
var explain_panel                # "Explain this step", above the right column
var explain_split: VSplitContainer
var pipe_view
var pipe_caption: RichTextLabel
var caption_panel: PanelContainer
var cycle_area: Control
var pico_view
var perf_window
var testing_window                # the mode menu's Testing: picosim vs. a real RP2040
var zoom := 1.0
var zoom_label: Button
var diagram_area: Control
var diagram_split: HSplitContainer   # the diagram, with the walkthrough beside it
var walk_panel                       # every step of the program, and where you are (walk_panel.gd)
var core_tabs                        # Stage 5 T6: "Core 0 ●  Core 1 ○" above the diagram (core_tabs.gd)
var core_badge: Label                # Levels 1-2: "Core 1: asleep" in the toolbar, once core 1 is used
var _c1_prev := {}                   # core 1's registers and flags at its last instruction (its "changed")
var _c1_changed: Array = []
var board_note: PanelContainer       # Pico mode: "the board is running", over the dimmed diagram
var _board_dim := false
var layout_root: VBoxContainer
var right_split: VSplitContainer
var pico_overlay: Control
var pico_home: Control
var _board_used := false         # the program has touched I/O, or the student opened the board
var _board_path := ""            # the file _board_used is about
var _console_used := false       # G3-a: the program has printed or read a key, or the student opened the console
var bottom_split: HSplitContainer   # the cycle inspector (Levels 3-4) beside the console
var bottom_col: VBoxContainer       # bottom_split, then the folded console's strip under it
var panels: Control              # everything under the toolbar except the welcome page
var welcome: Control
var level_bar: PanelContainer     # "New at Level N" strip, after raising the level
var stale_bar                     # the newest save does not build (notice_bar.gd); stays until it does
var notice_bar                    # short notes: an example just opened, the pipeline waiting (notice_bar.gd)
var _example_note := {}           # what notice_bar says once the example being opened has loaded
var _pipe_pending := false        # Level 4 wants the pipeline once the current instruction has finished
var _copy_dialog: FileDialog      # where to save copies of the examples, when Documents cannot be written
var spotlight: Control            # outlines new controls for a few seconds
var tour: Control                 # the first-run tour (tour.gd)
var btn_guide: Button
var _tour_arg := false            # --tour: show the tour even if seen (screenshots)
var _tour_step := 0               # --tour-step N: open it at coach mark N
var heat_overlay := false         # View ▸ Heat overlay: tint the diagram by usage
var _heat_wait := 0.0
var _heat_key := ""
var research := false             # --research (or --dev): the heat map at any level
var _shown_level := 1             # the level the window is laid out for
var guide: Node

var btn_open: Button
var btn_reload: Button
var btn_cycle: Button
var btn_insn: Button
var btn_over: Button
var btn_back: Button
var btn_run: Button
var speed_slider: HSlider
var speed_label: Label
var mode_select: OptionButton
var _mode_idx := 0                # Simulator (0) or Pico (1): what Testing returns the menu to
var port_select: OptionButton
var btn_ports: Button
var btn_connect: Button
var btn_flash: Button
var hw_help: Button        # Pico mode's "?": Running on a real Pico
var btn_diagram: Button
var machine_select: OptionButton
var view_menu: MenuButton          # View ▾: the color scheme
var level_select: OptionButton
var examples_menu: MenuButton
var btn_perf: Button
var sim_controls: HBoxContainer   # stepping and speed: shown in Simulator mode only
var btn_settings: Button
var settings_dialog: ConfirmationDialog
var mode_sep: VSeparator
var status_label: Label
var _status_bad := false
var bg: ColorRect
var file_dialog: FileDialog
var error_dialog: AcceptDialog
var _screenshot_path := ""
var _screenshot_frames := 0
var _screenshot_wait := 40       # frames to let the UI settle before --screenshot
var _demo_core := 0              # --demo-core=1: pick core 1's tab before the shot
var _demo_cycles := 0
var _demo_steps := 0              # --demo-steps N: press Step N times
var _demo_back := 0               # --demo-back N: then Step back N times
var _demo_c_lines := 0            # --demo-c-lines N: Skip to main, then Step C line N times
var _demo_run := -1               # --demo-run CPS: press Run at that speed (0 = Max)
var _demo_click_pin := 0
var _demo_component := ""
var _demo_click_gate := ""        # --demo-click-gate ID: click that buffer with a real mouse event
var _demo_machine := ""          # --machine=m0plus: start on that machine
var _demo_goto := ""             # --demo-goto STEP[:CYCLE]: the walkthrough's Go here, once it has loaded
var _demo_settings := false      # --settings: open the program's settings form
var _demo_level := 0             # --demo-level-up N: raise the level to N (not saved)
var _open_arg := ""              # --open PATH: the program to open at start
var _text_panels: Array = []     # [{panel, fonts, growth, size, scale}] — see _setup_text_scaling
var _drag_frame := -100          # process frame of the last splitter drag


func _ready() -> void:
	_build_ui()
	_init_zoom()
	_setup_text_scaling()
	Backend.state_changed.connect(_on_state)
	Backend.program_loaded.connect(_on_program)
	Backend.heat_received.connect(_on_heat_overlay)
	Backend.load_failed.connect(_on_load_failed)
	Backend.error_received.connect(_on_error)
	Backend.serial_ports_listed.connect(_on_ports)
	Backend.flash_finished.connect(_on_flash_done)
	Backend.machine_waiting.connect(_on_machine_wait)
	Backend.connected.connect(_on_backend_connected)
	Backend.state_changed.connect(_restart_note_shown)
	Backend.console_output.connect(func(_t, source): if source != "system": _open_console())
	Backend.disconnected.connect(func(): _set_status("Simulator backend disconnected", true))
	Backend.restarting.connect(func(_left): _set_status("Simulator backend stopped: starting a new one…", true))
	_set_status("Connecting to simulator…", false)
	Palette.changed.connect(_on_palette)
	Level.changed.connect(_on_level_changed)
	_shown_level = Level.current
	_apply_level()
	if Level.at_least(3):
		_set_heat_overlay(true, false)   # on from Level 3, without opening the diagram at launch
	_update_controls()
	var args := OS.get_cmdline_user_args()
	for i in args.size():
		if args[i] == "--screenshot" and i + 1 < args.size():
			_screenshot_path = args[i + 1]
		if args[i] == "--show-diagram":
			btn_diagram.button_pressed = true
		if args[i] == "--select-component" and i + 1 < args.size():
			_demo_component = args[i + 1]
		if args[i] == "--pico-full":
			pico_view.set_fullscreen(true)
		if args[i] == "--demo-cycles" and i + 1 < args.size():
			_demo_cycles = int(args[i + 1])
		if args[i] == "--demo-steps" and i + 1 < args.size():
			_demo_steps = int(args[i + 1])
		if args[i] == "--demo-back" and i + 1 < args.size():
			_demo_back = int(args[i + 1])
		if args[i] == "--demo-c-lines" and i + 1 < args.size():
			_demo_c_lines = int(args[i + 1])
		if args[i] == "--demo-run" and i + 1 < args.size():
			_demo_run = int(args[i + 1])
		if args[i] == "--demo-click-pin" and i + 1 < args.size():
			_demo_click_pin = int(args[i + 1])
		if args[i] == "--demo-click-gate" and i + 1 < args.size():
			_demo_click_gate = args[i + 1]
		if args[i] == "--demo-goto" and i + 1 < args.size():
			_demo_goto = args[i + 1]
		if args[i].begins_with("--machine="):
			_demo_machine = args[i].substr(10)
		if args[i] == "--settings":
			_demo_settings = true
		if args[i].begins_with("--demo-core="):     # screenshots: show this core's tab
			_demo_core = int(args[i].substr(12))
		if args[i] == "--shot-frames" and i + 1 < args.size():
			_screenshot_wait = int(args[i + 1])
		if args[i] == "--heat-overlay":
			_set_heat_overlay.call_deferred(true)
		if args[i] in ["--research", "--dev"]:
			research = true
		if args[i] == "--tour":
			_tour_arg = true
		if args[i] == "--tour-step" and i + 1 < args.size():
			_tour_arg = true
			_tour_step = int(args[i + 1])
		if args[i] == "--demo-level-up" and i + 1 < args.size():
			_demo_level = int(args[i + 1])
		if args[i] == "--open" and i + 1 < args.size():   # open this program at start
			_open_arg = args[i + 1]
	if research:
		btn_perf.visible = true
		_fill_view_menu()                  # the heat overlay at any level


func _process(_delta: float) -> void:
	if _open_arg != "" and Backend.online:
		Backend.send("load", {"path": _open_arg})
		_open_arg = ""
	if heat_overlay and diagram_area.visible:   # no heat requests while the diagram is hidden
		_poll_heat(_delta)
	# --screenshot PATH: grab the window once the UI has settled, then quit.
	if _demo_machine != "" and Backend.state.get("loaded", false):
		machine_select.select(maxi(0, MACHINES.find(_demo_machine)))
		_on_machine(machine_select.selected)
		_demo_machine = ""
	if _demo_level > 0 and Backend.state.get("loaded", false):
		Level.current = _demo_level   # as if picked in the menu, but not saved
		Level.changed.emit()
		_demo_level = 0
	if _demo_cycles > 0 and Backend.state.get("loaded", false):
		for i in _demo_cycles:
			Backend.send("step_cycle")
		_demo_cycles = 0
	if (_demo_steps > 0 or _demo_back > 0) and Backend.state.get("loaded", false):
		for i in _demo_steps:
			_step_insn()
		for i in _demo_back:
			Backend.send("step_back")
		_demo_steps = 0
		_demo_back = 0
	if _demo_c_lines > 0 and Backend.state.get("loaded", false) and not mem_panel.c_panel.view.is_empty():
		Backend.send("run_to_main")
		for i in _demo_c_lines:
			Backend.send("step_c_line")
		_demo_c_lines = 0
	if _demo_goto != "" and walk_panel._items.size() > 0:
		walk_panel._goto(int(_demo_goto.get_slice(":", 0)), int(_demo_goto.get_slice(":", 1)))
		_demo_goto = ""
	if _demo_run >= 0 and Backend.state.get("loaded", false):
		var cps := _demo_run
		_demo_run = -1
		# after the level's set_options, which may load the program again
		get_tree().create_timer(1.0).timeout.connect(func(): Backend.send("run", {"cps": cps}))
	if _demo_click_pin > 0 and Backend.state.get("loaded", false) and _screenshot_frames == 20:
		pico_view.demo_click(_demo_click_pin)
		_demo_click_pin = 0
	if _demo_click_gate != "" and Backend.state.get("loaded", false) and _screenshot_frames == 12:
		var c: Vector2 = diagram._gate_geom(_demo_click_gate)["c"]
		var at: Vector2 = diagram.get_screen_transform() * diagram._p(c.x, c.y)
		for pressed in [true, false]:
			var ev := InputEventMouseButton.new()
			ev.button_index = MOUSE_BUTTON_LEFT
			ev.pressed = pressed
			ev.position = at
			ev.global_position = at
			Input.parse_input_event(ev)
		_demo_click_gate = ""
	if _demo_core > 0 and Backend.state.get("loaded", false) and _screenshot_frames == _screenshot_wait - 12:
		core_tabs._btns[0].set_pressed_no_signal(false)
		core_tabs._btns[_demo_core].set_pressed_no_signal(true)
		core_tabs._pick(_demo_core)
		_demo_core = 0
	if _demo_component != "" and Backend.state.get("loaded", false) and _screenshot_frames == 10:
		diagram.select_component(_demo_component)
		_demo_component = ""
	# (with no program the welcome page is shown, once the backend has answered)
	if _screenshot_path != "" and (Backend.state.has("loaded") or error_dialog.visible):
		_screenshot_frames += 1
		if _screenshot_frames == _screenshot_wait:
			RenderingServer.force_draw()    # macOS may skip frames for a window in the background
			get_viewport().get_texture().get_image().save_png(_screenshot_path)
			get_tree().quit()


# ── layout ──────────────────────────────────────────────────────────────────

func _build_ui() -> void:
	bg = ColorRect.new()
	bg.color = Palette.c("bg")
	bg.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(bg)

	var root := VBoxContainer.new()
	layout_root = root
	root.set_anchors_preset(Control.PRESET_FULL_RECT)
	root.offset_left = 6
	root.offset_top = 6
	root.offset_right = -6
	root.offset_bottom = -6
	add_child(root)

	root.add_child(_build_toolbar())
	root.add_child(_build_level_bar())
	stale_bar = NoticeBar.new()
	stale_bar.border_key = "error"
	root.add_child(stale_bar)
	notice_bar = NoticeBar.new()
	root.add_child(notice_bar)
	var challenge_bar := ChallengeBar.new()
	challenge_bar.help_requested.connect(func(): if guide: guide.open("challenges"))
	root.add_child(challenge_bar)

	var hsplit := HSplitContainer.new()
	hsplit.size_flags_vertical = Control.SIZE_EXPAND_FILL
	hsplit.visible = false   # until a program is loaded
	root.add_child(hsplit)
	panels = hsplit
	welcome = Welcome.new()
	welcome.open_file_requested.connect(_open_dialog)
	welcome.example_requested.connect(_launch_example)
	welcome.guide_requested.connect(func(): if guide: guide.open("start"))
	welcome.topic_requested.connect(func(t): if guide: guide.open(t))
	root.add_child(welcome)

	# left column
	var left := VSplitContainer.new()
	left.custom_minimum_size.x = 500
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.size_flags_stretch_ratio = 0.62
	hsplit.add_child(left)
	regs_panel = RegistersPanel.new()
	left.add_child(regs_panel)
	var lower := VSplitContainer.new()
	lower.size_flags_vertical = Control.SIZE_EXPAND_FILL
	left.add_child(lower)
	mem_panel = MemoryPanel.new()
	mem_panel.size_flags_vertical = Control.SIZE_EXPAND_FILL
	mem_panel.custom_minimum_size.y = 160
	lower.add_child(mem_panel)
	pico_view = PicoView.new()
	pico_view.custom_minimum_size.y = 250
	pico_view.size_flags_vertical = Control.SIZE_EXPAND_FILL
	pico_view.size_flags_stretch_ratio = 0.9
	lower.add_child(pico_view)
	pico_home = lower
	pico_view.fullscreen_toggled.connect(_on_pico_fullscreen)
	pico_view.opened.connect(func(): _board_used = true)
	pico_view.corner.add_child(HelpButton.new("pico", "Raspberry Pi Pico board"))
	pico_view.corner.move_child(pico_view.corner.get_child(-1), 0)   # left of Enlarge

	# right column: "Explain this step" on top (it folds away), then the
	# diagram, then the cycle inspector + console underneath
	explain_split = VSplitContainer.new()
	explain_split.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	hsplit.add_child(explain_split)
	explain_panel = ExplainPanel.new()
	explain_split.add_child(explain_panel)
	right_split = VSplitContainer.new()
	right_split.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	right_split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	explain_split.add_child(right_split)
	explain_split.collapsed = not explain_panel.is_open
	explain_panel.toggled_open.connect(func(on): explain_split.collapsed = not on; _fit_console())

	# the multi-cycle datapath and the 2-stage pipeline share one area
	# … with the walkthrough beside it (walk_panel.gd)
	diagram_split = HSplitContainer.new()
	diagram_split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	diagram_split.size_flags_stretch_ratio = 2.2
	right_split.add_child(diagram_split)
	# the core tabs (two cores, Levels 3-4) sit above the diagram
	var diagram_col := VBoxContainer.new()
	diagram_col.size_flags_vertical = Control.SIZE_EXPAND_FILL
	diagram_col.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	diagram_col.add_theme_constant_override("separation", 2)
	diagram_split.add_child(diagram_col)
	core_tabs = CoreTabs.new()
	core_tabs.core_selected.connect(func(_n): _on_state(Backend.state))
	diagram_col.add_child(core_tabs)
	diagram_area = MarginContainer.new()   # stacks its children, full size
	diagram_area.size_flags_vertical = Control.SIZE_EXPAND_FILL
	diagram_area.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	diagram_area.custom_minimum_size = Vector2(500, 300)
	diagram_col.add_child(diagram_area)
	walk_panel = WalkPanel.new()
	diagram_split.add_child(walk_panel)
	diagram = DiagramView.new()
	diagram.set_speed(SPEEDS[int(speed_slider.value)])
	diagram_area.add_child(diagram)
	pipe_view = PipelineView.new()
	pipe_view.set_speed(SPEEDS[int(speed_slider.value)])
	pipe_view.visible = false
	diagram_area.add_child(pipe_view)
	# each drawing's "?" goes under its component card, so an open card covers it
	for v in [[diagram, "diagram", "Datapath diagram"], [pipe_view, "pipeline", "Pipeline diagram"]]:
		var h := HelpButton.new(v[1], v[2])
		v[0].add_child(h)
		v[0].move_child(h, 0)
		h.set_anchors_and_offsets_preset(Control.PRESET_TOP_RIGHT, Control.PRESET_MODE_MINSIZE, 4)
		h.grow_horizontal = Control.GROW_DIRECTION_BEGIN

	bottom_col = VBoxContainer.new()
	bottom_col.size_flags_vertical = Control.SIZE_EXPAND_FILL
	bottom_col.add_theme_constant_override("separation", 2)
	right_split.add_child(bottom_col)
	var bottom := HSplitContainer.new()
	bottom.size_flags_vertical = Control.SIZE_EXPAND_FILL
	bottom_col.add_child(bottom)
	bottom_split = bottom
	# the cycle inspector (multi-cycle only: the pipeline's one-line caption
	# sits under its drawing)
	cycle_area = MarginContainer.new()
	cycle_area.custom_minimum_size.x = 600
	cycle_area.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cycle_area.size_flags_stretch_ratio = 1.6
	bottom.add_child(cycle_area)
	cycle_panel = CyclePanel.new()
	cycle_area.add_child(cycle_panel)
	caption_panel = PanelContainer.new()
	caption_panel.visible = false
	diagram_col.add_child(caption_panel)
	pipe_caption = RichTextLabel.new()
	pipe_caption.bbcode_enabled = true
	pipe_caption.scroll_active = false
	pipe_caption.fit_content = true      # one line (G1-a): Explain tells the cycle
	pipe_caption.selection_enabled = true
	pipe_caption.add_theme_font_override("mono_font", Backend.mono_font())
	var room := StyleBoxEmpty.new()
	room.content_margin_right = 26   # the "?" sits in the top-right corner
	pipe_caption.add_theme_stylebox_override("normal", room)
	caption_panel.add_child(pipe_caption)
	var cap_help := HelpButton.new("pipecycles", "Pipeline cycle by cycle")
	cap_help.size_flags_horizontal = Control.SIZE_SHRINK_END
	cap_help.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	caption_panel.add_child(cap_help)
	cycle_panel.cycle_selected.connect(diagram.show_cycle)
	cycle_panel.cycle_selected.connect(_on_cycle_picked)
	Backend.explain_cycle_received.connect(func(m): explain_panel.show_past(m.get("explain")))
	console_panel = ConsolePanel.new()
	console_panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	console_panel.custom_minimum_size.x = 280
	bottom.add_child(console_panel)
	console_panel.opened.connect(func(): _console_used = true; _fit_console())
	diagram_area.visible = false
	diagram_split.visible = false
	cycle_area.visible = false
	board_note = PanelContainer.new()
	board_note.visible = false
	board_note.size_flags_horizontal = Control.SIZE_SHRINK_CENTER
	board_note.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	var bn := Label.new()
	bn.name = "Text"
	bn.text = "The Pico board is running your program now (Pico mode).\nThis diagram, the walkthrough and the cycles are the simulator's, paused where you left them. Switch the mode menu back to Simulator to step here again."
	bn.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	bn.custom_minimum_size.x = 380
	bn.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	board_note.add_child(bn)
	diagram_area.add_child(board_note)

	# Full-window host for the Pico board; pico_view is moved in here on demand.
	pico_overlay = Control.new()
	pico_overlay.set_anchors_preset(Control.PRESET_FULL_RECT)
	pico_overlay.visible = false
	add_child(pico_overlay)

	# on top of everything: outlines for controls that are new at this level
	spotlight = Spotlight.new()
	add_child(spotlight)
	tour = Tour.new()
	tour.spotlight = spotlight
	tour.finished.connect(_tour_seen)
	add_child(tour)

	file_dialog = FileDialog.new()
	file_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	file_dialog.access = FileDialog.ACCESS_FILESYSTEM
	file_dialog.filters = PackedStringArray(["*.s ; ARM assembly", "*.c ; C (picosim compiles it and shows the instructions)", "*.elf ; ELF binary"])
	file_dialog.use_native_dialog = true
	file_dialog.title = "Open assembly program"
	file_dialog.file_selected.connect(func(p): Backend.send("load", {"path": p}))
	var ex_dir := AppPaths.examples_dir()
	for dir in [Welcome.copies_dir(), ex_dir]:     # the student's copies first
		if DirAccess.dir_exists_absolute(dir):
			file_dialog.current_dir = dir
			break
	add_child(file_dialog)
	_copy_dialog = FileDialog.new()
	_copy_dialog.file_mode = FileDialog.FILE_MODE_OPEN_DIR
	_copy_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_copy_dialog.use_native_dialog = true
	_copy_dialog.title = "Choose a folder for your copies of the examples"
	add_child(_copy_dialog)

	error_dialog = AcceptDialog.new()
	error_dialog.title = "Could not load program"
	error_dialog.ok_button_text = "OK — I'll fix it"
	var err_text := RichTextLabel.new()
	err_text.name = "Text"
	err_text.bbcode_enabled = true
	err_text.selection_enabled = true
	err_text.custom_minimum_size = Vector2(620, 140)
	err_text.fit_content = true
	err_text.add_theme_font_override("mono_font", Backend.mono_font())
	error_dialog.add_child(err_text)
	error_dialog.add_button("Troubleshooting guide", true, "guide")
	error_dialog.custom_action.connect(func(a): if a == "guide" and guide:
		error_dialog.hide()
		guide.open("trouble"))
	add_child(error_dialog)


## The key that goes with a letter for a shortcut: Cmd on a Mac, else Ctrl.
static func _mod() -> String:
	return "Cmd" if OS.get_name() == "macOS" else "Ctrl"


func _button(text: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.tooltip_text = tip
	b.pressed.connect(cb)
	b.focus_mode = Control.FOCUS_NONE
	return b


func _sep() -> VSeparator:
	return VSeparator.new()


func _build_toolbar() -> Control:
	var bar := HBoxContainer.new()
	bar.add_theme_constant_override("separation", 6)
	btn_open = _button("Open…", "Open an assembly (.s) file. Key: %s+O" % _mod(), _open_dialog)
	examples_menu = MenuButton.new()
	examples_menu.text = "Examples"
	examples_menu.tooltip_text = "Open one of the example programs"
	examples_menu.focus_mode = Control.FOCUS_NONE
	examples_menu.flat = false
	examples_menu.about_to_popup.connect(_fill_examples)
	examples_menu.get_popup().id_pressed.connect(_on_example)
	btn_reload = _button("Reload", "Start the program over: read the file again and reset the CPU. Key: %s+R" % _mod(), func(): Backend.send("reload"))
	settings_dialog = SettingsDialog.new()
	add_child(settings_dialog)
	btn_settings = _button("⚙ Settings", "This program's settings, such as which pins your LED and button are on", func(): settings_dialog.open())
	btn_settings.visible = false
	btn_cycle = _button("Step cycle", "Advance one clock cycle. Key: C (F11)", _step_cycle)
	btn_insn = _button("Step instruction", "Run one instruction, then stop. Key: S (F10)", _step_insn)
	btn_over = _button("Step over", "Run a whole function call (bl) and stop at the line after it. Key: O\nAny other instruction is just stepped", func(): Backend.send("step_over"))
	btn_back = _button("◀ Step back", "Undo the last step: go back one instruction. Key: B", _step_back)
	btn_run = _button("Run", "Run the program by itself, or pause it. Key: Space (F5)", _toggle_run)
	btn_run.custom_minimum_size.x = 70
	for b in [btn_open, examples_menu, btn_reload, btn_settings, _sep()]:
		bar.add_child(b)
	# in Pico mode the board runs the program, so these give way to its port controls
	sim_controls = HBoxContainer.new()
	sim_controls.add_theme_constant_override("separation", 6)
	bar.add_child(sim_controls)
	for b in [btn_back, btn_insn, btn_over, btn_cycle, btn_run]:
		sim_controls.add_child(b)

	var sl := Label.new()
	sl.text = "Speed"
	sim_controls.add_child(sl)
	speed_slider = HSlider.new()
	speed_slider.min_value = 0
	speed_slider.max_value = SPEEDS.size() - 1
	speed_slider.step = 1
	speed_slider.value = 3
	speed_slider.custom_minimum_size.x = 140
	speed_slider.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	speed_slider.focus_mode = Control.FOCUS_NONE
	speed_slider.value_changed.connect(_on_speed)
	speed_slider.tooltip_text = "How fast Run goes, in clock cycles per second (Max = as fast as possible)"
	sl.tooltip_text = speed_slider.tooltip_text
	sim_controls.add_child(speed_slider)
	speed_label = Label.new()
	speed_label.custom_minimum_size.x = 100
	sim_controls.add_child(speed_label)
	_on_speed(speed_slider.value)

	mode_sep = _sep()
	bar.add_child(mode_sep)
	mode_select = OptionButton.new()
	mode_select.add_item("Simulator", 0)
	mode_select.add_item("Pico (USB serial)", 1)
	mode_select.focus_mode = Control.FOCUS_NONE
	mode_select.item_selected.connect(_on_mode)
	_fill_mode_menu()
	bar.add_child(mode_select)
	port_select = OptionButton.new()
	port_select.custom_minimum_size.x = 180
	port_select.focus_mode = Control.FOCUS_NONE
	port_select.tooltip_text = "The USB serial port your Pico is on (marked (Pico))"
	bar.add_child(port_select)
	btn_ports = _button("⟳", "Refresh serial ports", func(): Backend.send("serial_list"))
	btn_connect = _button("Connect", "Open the selected serial port", _on_connect)
	btn_flash = _button("Flash", "Build a .uf2 and upload it to the Pico", func(): Backend.send("flash"))
	hw_help = HelpButton.new("hardware", "Running on a real Pico")
	for b in [btn_ports, btn_connect, btn_flash, hw_help]:
		bar.add_child(b)

	# the status label takes the toolbar's spare width and grows to fit its
	# text (see _set_status), so large insn/cycle counts are never cut off
	status_label = Label.new()
	status_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	status_label.custom_minimum_size.x = 170
	status_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	bar.add_child(status_label)
	core_badge = Label.new()        # Levels 1-2, once the program uses core 1
	core_badge.visible = false
	core_badge.mouse_filter = Control.MOUSE_FILTER_PASS
	core_badge.tooltip_text = "The RP2040 has two cores. Your program started core 1; it shares the memory and the pins.\nLevel 3 shows each core in the CPU diagram."
	bar.add_child(core_badge)
	var zoom_out := _button("−", "Zoom out. Key: %s+−" % _mod(), func(): _set_zoom(zoom - ZOOM_STEP))
	zoom_label = _button("100%", "Fit to window. Key: %s+0" % _mod(), func(): _set_zoom(_default_zoom()))
	zoom_label.custom_minimum_size.x = 52
	var zoom_in := _button("+", "Zoom in. Key: %s++" % _mod(), func(): _set_zoom(zoom + ZOOM_STEP))
	for b in [zoom_out, zoom_label, zoom_in]:
		bar.add_child(b)
	btn_diagram = Button.new()
	btn_diagram.text = "Show CPU Diagram"
	btn_diagram.toggle_mode = true
	btn_diagram.focus_mode = Control.FOCUS_NONE
	btn_diagram.tooltip_text = "Show the datapath and step through each cycle"
	btn_diagram.toggled.connect(_on_diagram_toggled)
	bar.add_child(btn_diagram)
	machine_select = OptionButton.new()
	machine_select.add_item("Multi-cycle")
	machine_select.add_item("2-stage pipeline")
	machine_select.focus_mode = Control.FOCUS_NONE
	machine_select.tooltip_text = "What the diagram shows and Step cycle steps:\nMulti-cycle — the teaching datapath, one FSM state per cycle\n2-stage pipeline — the real Pico's Cortex-M0+, two instructions in flight"
	machine_select.item_selected.connect(_on_machine)
	bar.add_child(machine_select)
	view_menu = MenuButton.new()
	view_menu.text = "View"
	view_menu.flat = false
	view_menu.focus_mode = Control.FOCUS_NONE
	view_menu.tooltip_text = "The colors (System follows your computer's light or dark setting), the tour again, and help pages"
	view_menu.get_popup().id_pressed.connect(_on_view_menu)
	bar.add_child(view_menu)
	testing_window = load("res://scripts/testing_window.gd").new()
	add_child(testing_window)
	var perf: Node = load("res://scripts/perf_window.gd").new()
	add_child(perf)
	btn_perf = _button("Performance", "Cycles, CPI, the RP2040 pipeline and design comparisons. Key: F2", func(): perf.open())
	bar.add_child(btn_perf)
	perf_window = perf
	perf.heat_tab.guide_requested.connect(func(t): if guide: guide.open(t))
	perf.heat_tab.component_clicked.connect(_on_heat_component)
	level_select = OptionButton.new()
	level_select.fit_to_longest_item = false   # the button says "Level N"; the list has the names
	for n in range(1, Level.MAX + 1):
		level_select.add_item("Level " + Level.title(n))
		level_select.set_item_tooltip(n - 1, Level.ABOUT[n - 1])
	level_select.focus_mode = Control.FOCUS_NONE
	level_select.tooltip_text = "How much of picosim to show. Start at 1 and move up as your class covers more:\n" + \
		"\n".join(range(1, Level.MAX + 1).map(func(n): return Level.title(n) + " — " + Level.ABOUT[n - 1]))
	level_select.item_selected.connect(func(i):
		Level.set_level(i + 1)
		level_select.text = "Level %d" % (i + 1))
	bar.add_child(level_select)
	if ResourceLoader.exists(GUIDE):
		guide = load(GUIDE).new()
		add_child(guide)
		btn_guide = _button("Guide", "How to use picosim. Key: F1", func(): guide.open())
		bar.add_child(btn_guide)
	_fill_view_menu()
	return bar


## The View menu: colors, the tour, the heat overlay (from Level 3, where
## there is a CPU diagram for it to tint) and the help pages.
func _fill_view_menu() -> void:
	var vp := view_menu.get_popup()
	vp.clear()
	vp.add_separator("Colors")
	for i in Palette.ORDER.size():
		vp.add_radio_check_item(Palette.TITLES[Palette.ORDER[i]], i)
	vp.add_separator()
	vp.add_item("Show the tour again", TOUR_ID)
	if Level.at_least(3) or research:
		vp.add_check_item("Heat overlay on the CPU diagram", HEAT_ID)
		vp.set_item_checked(vp.get_item_index(HEAT_ID), heat_overlay)
		vp.set_item_tooltip(vp.get_item_index(HEAT_ID), "Tint each part of the CPU diagram by how much your program has used it so far,\nwith its share of the clock cycles. It comes on by itself at Level 3; untick it to turn it off." +
			("\nPerformance ▸ Heat map shows the same numbers in full." if Level.at_least(4) or research else ""))
	if guide:
		vp.add_separator("Help")
		vp.add_item("Keyboard shortcuts", KEYS_ID)
		vp.add_item("Layout and zoom", LAYOUT_ID)
	_check_scheme()


## The six coach marks of the first-run tour (tour.gd).
func _start_tour() -> void:
	level_bar.visible = false
	var walk_shown: bool = diagram_split.visible   # the walkthrough beside the diagram
	if walk_shown and not walk_panel.is_open:
		walk_panel.set_open(true, false)        # "Your program" points at it
	tour.start([
		[btn_insn, "Step through your program",
			"Press [b]Step instruction[/b] (or the [b]S[/b] key) to run one line of your program, then look at what changed. [b]◀ Step back[/b] ([b]B[/b]) undoes a step, so try things freely. [b]Run[/b] ([b]Space[/b]) lets the program go by itself."],
		[explain_panel, "Explain this step",
			"After every step this panel says in plain words what the processor just did, and what the next step will do: where the program goes next and why. Tick [b]More detail[/b] to see exactly what changed. Click its title to fold it away."],
		[regs_panel, "Registers",
			"The CPU's 16 registers, the numbers it is working on. Whatever the last step changed turns [color={yellow}]yellow[/color], and the line under the flags says which line of your file changed it."],
		[walk_panel, "Your program",
			"Every instruction your program runs, in order, with what it does. The ▶ row is where you are; click any step to read it, and [b]Go here[/b] jumps there. Click a step's ● column to set a breakpoint, where Run stops. The [b]Disassembly[/b] tab under the Registers lists it too, and the [b]Memory[/b] tab shows the bytes in memory."]
		if walk_shown else [mem_panel, "Your program",
			("Each row is one instruction: its address, its bits (Raw), and the line of your file it came from." if Level.at_least(2) else
			 "Each row is one instruction: its address in memory and the line of your file it came from.") +
			" The highlighted row runs next. Click a row's first column to set a breakpoint, where Run stops."],
		[console_panel, "Serial console",
			"What your program prints appears here. When it waits for a key ([code]getchar[/code]), click here and type."],
		[btn_guide, "The guide",
			"The guide explains each panel and walks you through the first programs. Open it here or with [b]F1[/b]. To see this tour again, use [b]View ▸ Show the tour again[/b]."],
	])


	if _tour_step > 1:
		tour._show(_tour_step - 1)
		_tour_step = 0


func _tour_seen() -> void:
	var cfg := ConfigFile.new()
	cfg.load(SETTINGS)
	cfg.set_value("ui", "tour_seen", true)
	cfg.save(SETTINGS)


## "New at Level N" strip under the toolbar: after the student raises the
## level it says what appeared, with a button into the guide's lesson.
func _build_level_bar() -> Control:
	level_bar = PanelContainer.new()
	level_bar.visible = false
	var h := HBoxContainer.new()
	h.add_theme_constant_override("separation", 12)
	level_bar.add_child(h)
	var l := RichTextLabel.new()
	l.name = "Text"
	l.bbcode_enabled = true
	l.fit_content = true
	l.scroll_active = false
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	h.add_child(l)
	var learn := _button("Learn about it", "Open the guide's lesson on what is new", func():
		if guide: guide.open(str(level_bar.get_meta("topic", "start"))))
	learn.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	h.add_child(learn)
	var ok := _button("Got it ✕", "Hide this", func(): level_bar.visible = false)
	ok.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	h.add_child(ok)
	_style_level_bar()
	return level_bar


func _style_level_bar() -> void:
	var sb := Palette.panel_box("box_active", 6, 8)
	sb.border_color = Palette.c("changed")
	sb.set_border_width_all(2)
	level_bar.add_theme_stylebox_override("panel", sb)


## What each level adds, for the strip: [title, what is new, guide topic].
const LEVEL_NEWS := {
	2: ["Level 2 · Memory & I/O", "every instruction is shown now, the built-in OS's too ([b]Step over[/b] skips a whole bl call), the [b]Memory[/b] tab (the bytes in memory and the stack), the [b]Raspberry Pi Pico[/b] board under it (the chip's pins) and the [b]Simulator[/b] menu (run your program on a real Pico).", "memmap"],
	3: ["Level 3 · Inside the CPU", "the [b]CPU diagram[/b] on the right with the cycle inspector under it and the [b]Walkthrough[/b] beside it (every step of your program, ▶ on the one you are on, and the breakpoints), [b]Step cycle[/b] (key C, or F11) to run one clock cycle at a time, the datapath registers in the Registers panel, and the [b]heat overlay[/b]: each part of the diagram is tinted by how much your program has used it (View menu to turn it off).", "cpuintro"],
	4: ["Level 4 · Pipeline & performance", "the diagram now shows the Pico's own [b]2-stage pipeline[/b] (the menu next to the diagram button switches back to Multi-cycle), and the [b]Performance[/b] window (F2) measures your program.", "pipeintro"],
}


func _on_level_changed() -> void:
	var old := _shown_level
	_shown_level = Level.current
	_apply_level()
	if Level.current > old:
		_level_up(old, Level.current)
	else:
		level_bar.visible = false
		spotlight.stop_new()


## Raising the level gives a fresh view: what the new level adds is switched
## on and shown (the Memory tab, the CPU diagram, the pipeline), the strip
## says what is new, and the new controls are outlined for a few seconds.
## Levels the student has had on before are not announced again: going back
## up to them only switches their views back on.
func _level_up(old: int, now: int) -> void:
	if old < 3 and now >= 3:
		btn_diagram.button_pressed = true          # the diagram and the cycle inspector
		_set_heat_overlay(true)                     # with the heat overlay on it
	if old < 4 and now >= 4:
		machine_select.select(1)                    # the 2-stage pipeline (it may wait: _on_machine_wait)
		_on_machine(1)
	if now == 2:
		mem_panel.tabs.current_tab = 1              # Level 2's new view: the Memory tab
	var seen := maxi(old, Level.highest)           # Level.highest still holds the old value here
	if now <= seen:
		level_bar.visible = false
		return
	var fresh := []
	if seen < 2 and now >= 2:
		fresh += [btn_over, mode_select, mem_panel, pico_view]
	if seen < 3 and now >= 3:
		fresh += [btn_cycle, btn_diagram, diagram_area, walk_panel, cycle_area, regs_panel.dp_row]
	if seen < 4 and now >= 4:
		fresh += [machine_select, btn_perf]
		if seen >= 3:
			fresh.append(diagram_area)
	var t := ""
	for n in range(seen + 1, now + 1):
		var e: Array = LEVEL_NEWS[n]
		t += ("\n" if t != "" else "") + "[b]%s[/b]   [color=%s]New:[/color] %s" % [e[0], Palette.hex("changed"), e[1]]
	level_bar.get_child(0).get_node("Text").text = t
	level_bar.set_meta("topic", LEVEL_NEWS[now][2])
	level_bar.visible = true
	spotlight.show_new(fresh)


func _open_dialog() -> void:
	file_dialog.popup_centered_ratio(0.6)


func _fill_examples() -> void:
	var pop := examples_menu.get_popup()
	pop.clear()
	var list: Array = Welcome.examples()
	for i in list.size():
		var e: Dictionary = list[i]
		var tag := "" if Level.at_least(int(e["level"])) else "   (Level %d)" % int(e["level"])
		var ch := Welcome.topic_tag(e)   # the guide page it mostly teaches
		if e.get("c", false) and (i == 0 or not list[i - 1].get("c", false)):
			pop.add_separator("In C: what the compiler makes")
		pop.add_item(str(e["title"]) + ("   · " + ch if ch != "" else "") + tag, i)
		var tip := Welcome.topic_tip(e)
		var at := pop.get_item_index(i)
		pop.set_item_tooltip(at, str(e["about"]) + ("\n" + tip if tip != "" else "") + "\nRuns the example as it is; Edit my copy (below, once it is open) lets you change it.")
		pop.set_item_metadata(at, e["path"])
	if list.is_empty():
		pop.add_item("no examples folder found")
		pop.set_item_disabled(0, true)
	pop.add_separator()
	var path := str(Backend.program.get("path", "")) if Backend.state.get("loaded", false) else ""
	var ex := Welcome.example_of(path) if path != "" else {}
	if Welcome.original_of(path) != "":
		pop.add_item("Start %s over from the original…" % path.get_file(), RESTORE_EXAMPLE_ID)
		pop.set_item_tooltip(pop.get_item_index(RESTORE_EXAMPLE_ID), "Replace your copy of this example with the original, undoing your changes")
	elif not ex.is_empty():
		var mine := Welcome.copies_dir().path_join(path.get_file())
		pop.add_item(("Open my copy of %s" if FileAccess.file_exists(mine) else "Edit my copy of %s") % path.get_file(), EDIT_COPY_ID)
		pop.set_item_tooltip(pop.get_item_index(EDIT_COPY_ID), "Your own copy, saved as %s, in picosim and in a text editor" % Welcome.shown_dir(mine))
		pop.set_item_metadata(pop.get_item_index(EDIT_COPY_ID), ex)
	if DirAccess.dir_exists_absolute(Welcome.copies_dir()):
		pop.add_item("Show my copies folder", COPIES_FOLDER_ID)
		pop.set_item_tooltip(pop.get_item_index(COPIES_FOLDER_ID), "Your copies of the examples are in %s" % Welcome.copies_dir())
	if guide:
		pop.add_item("About the examples…", ABOUT_EXAMPLES_ID)
		pop.set_item_tooltip(pop.get_item_index(ABOUT_EXAMPLES_ID), "What each example shows, something to try in it, and the guide pages it goes with (opens the guide)")


func _on_example(id: int) -> void:
	if id == ABOUT_EXAMPLES_ID:
		guide.open("examples2" if Level.at_least(2) else "examples")
		return
	if id == COPIES_FOLDER_ID:
		OS.shell_open(Welcome.copies_dir())
		return
	if id == RESTORE_EXAMPLE_ID:
		_confirm_restore(str(Backend.program.get("path", "")))
		return
	var pop := examples_menu.get_popup()
	if id == EDIT_COPY_ID:
		_launch_example(pop.get_item_metadata(pop.get_item_index(id)), true)
		return
	var path = pop.get_item_metadata(pop.get_item_index(id))
	if path != null:
		_launch_example(Welcome.example_named(str(path).get_file()), false)


# ── opening an example ──────────────────────────────────────────────────────
# The welcome page and the Examples menu both come here.  An example made for
# a higher level asks first: open it at that level (set before loading, so it
# starts with that level's view), or stay (the lower layout is kept, and a
# note says what is missing).  Run example loads the original as it is; Edit
# my copy saves the student's own copy, says where, and opens it in an editor.

## What a level adds, to finish "Level 2 …" in the question and the notes.
func _level_adds(n: int) -> String:
	var t := str(Level.ABOUT[n - 1])
	return t.left(1).to_lower() + t.substr(1) if t.begins_with("Adds") else t


## Guide pages an example leads to: [topic, button, what to look at].
const EXAMPLE_GUIDE := {
	"04_memory.s": ["memory", "Memory tab guide", "Open the [b]Memory[/b] tab under the registers, type [code]numbers[/code] in its Go to box and press Enter: the four words are there, and [code]total[/code] is just after them."],
	"05_blink_led.s": ["gpio", "Pin setup guide", "The program sets up pin GP15 before it can light the LED. Watch the [b]Pico board[/b] under the Memory tab as you step."],
	"08_button_led.s": ["gpio", "Pin setup guide", "The program sets up its button and LED pins first. Watch the [b]Pico board[/b] under the Memory tab, and click a button pin to press it."],
	"10_bytes_words.s": ["memory", "Memory tab guide", "Open the [b]Memory[/b] tab under the registers, type [code]value[/code] in its Go to box and press Enter: the word [code]0x12345678[/code] is there as [code]78 56 34 12[/code], lowest byte first."],
}


func _launch_example(e: Dictionary, edit: bool) -> void:
	if e.is_empty():
		return
	var lv := int(e["level"])
	if lv <= Level.current:
		_open_example(e, edit)
		return
	var d := ConfirmationDialog.new()
	d.title = "%s · Level %d" % [str(e["title"]), lv]
	d.dialog_text = "This example is for Level %d, which %s.\n\nOpen it at Level %d, or stay at Level %d (it runs there too, but some of what it shows stays hidden)." % [
		lv, _level_adds(lv), lv, Level.current]
	d.dialog_autowrap = true
	d.min_size = Vector2i(560, 0)
	d.ok_button_text = "Open at Level %d" % lv
	d.add_button("Stay at Level %d" % Level.current, true, "stay")
	d.confirmed.connect(func():
		Level.set_level(lv)
		_open_example(e, edit))
	d.custom_action.connect(func(a):
		if a == "stay":
			d.hide()
			_open_example(e, edit))
	d.visibility_changed.connect(func(): if not d.visible: d.queue_free())
	add_child(d)
	d.popup_centered()


func _open_example(e: Dictionary, edit: bool, dir := "") -> void:
	var path := str(e["path"])
	var file := path.get_file()
	var target := path
	var where := ""
	if edit:
		var r := Welcome.make_copy(path, dir)
		if not r["ok"]:
			_copy_failed(e, r)
			return
		target = str(r["copy"])
		where = ("Your copy is saved as [b]%s[/b]. Change it in the text editor and save: picosim reloads it." if r["new"] else
			"This is your copy, [b]%s[/b]. Change it in the text editor and save: picosim reloads it.") % Welcome.shown_dir(target).replace("[", "[lb]")
	_example_note = {"file": target.get_file(), "path": target, "example": e, "where": where}
	if notice_bar.key == "example":
		notice_bar.hide_notice()                     # the note of the example before
	Backend.send("load", {"path": target})
	if edit:
		Welcome.open_in_editor(target)


## The copy could not be saved: pick a folder that can be written, or just
## run the example.  The original is never opened for editing.
func _copy_failed(e: Dictionary, r: Dictionary) -> void:
	var d := ConfirmationDialog.new()
	d.title = "Could not save your copy"
	d.dialog_text = "picosim could not save a copy of %s in %s (%s).\n\nChoose a folder you can write to, or just run the example as it is (you can look but not change it)." % [
		str(e["path"]).get_file(), Welcome.shown_dir(str(r["copy"]).get_base_dir()), str(r["error"])]
	d.dialog_autowrap = true
	d.min_size = Vector2i(560, 0)
	d.ok_button_text = "Choose a folder…"
	d.add_button("Just run it", true, "run")
	d.confirmed.connect(func():
		for c in _copy_dialog.dir_selected.get_connections():
			_copy_dialog.dir_selected.disconnect(c["callable"])
		_copy_dialog.dir_selected.connect(func(dir):
			Welcome.set_copies_dir(dir)
			welcome._build()
			_open_example(e, true, dir), CONNECT_ONE_SHOT)
		_copy_dialog.popup_centered_ratio(0.6))
	d.custom_action.connect(func(a):
		if a == "run":
			d.hide()
			_open_example(e, false))
	d.visibility_changed.connect(func(): if not d.visible: d.queue_free())
	add_child(d)
	d.popup_centered()


## The note under the toolbar once an example has loaded: where the copy
## is, where to look (with its guide page), what a lower level hides, and,
## while the built-in OS's start-up is on screen, Skip to main.
func _show_example_note(st: Dictionary) -> void:
	var e: Dictionary = _example_note["example"]
	var lv := int(e["level"])
	var parts := []
	var actions := []
	if str(_example_note["where"]) != "":
		parts.append(_example_note["where"])
		actions.append(["Show the folder", "Open the folder your copy is in", func(): OS.shell_open(str(_example_note.get("path", "")).get_base_dir())])
	if lv > Level.current:
		parts.append("This example is for [b]Level %d[/b], which %s; you stayed at Level %d, so that stays hidden." % [lv, _level_adds(lv), Level.current])
		actions.append(["Show Level %d" % lv, "Raise the level to %d" % lv, func(): Level.set_level(lv)])
	elif EXAMPLE_GUIDE.has(str(e["path"]).get_file()):
		var g: Array = EXAMPLE_GUIDE[str(e["path"]).get_file()]
		parts.append(g[2])
		if guide:
			actions.append([g[1], "Open the guide's page about it", func(): guide.open(g[0])])
	if st.get("at_boot", false) and Level.at_least(2):
		parts.append("The CPU starts in picosim's built-in OS: step through its start-up, or skip to the first line of your [code]main[/code].")
		actions.append(["Skip to main ▸", "Run the OS's start-up and stop at the first line of main", func(): Backend.send("run_to_main")])
	_example_note["boot"] = st.get("at_boot", false)
	if parts.is_empty():
		notice_bar.hide_notice()
	else:
		notice_bar.show_notice("   ".join(PackedStringArray(parts)), actions, "example")


func _confirm_restore(copy: String) -> void:
	var d := ConfirmationDialog.new()
	d.title = "Start over from the original"
	d.dialog_text = "Replace your copy of %s with the original example?\nYour changes to it will be lost." % copy.get_file()
	d.ok_button_text = "Start over"
	d.confirmed.connect(func(): Welcome.restore_example(copy))
	d.visibility_changed.connect(func(): if not d.visible: d.queue_free())
	add_child(d)
	d.popup_centered()


## Show only what the current level needs. Lowering the level also undoes what
## the hidden controls had switched on (the diagram, the pipeline, Pico mode).
func _apply_level() -> void:
	var lv: int = Level.current
	level_select.select(lv - 1)
	level_select.text = "Level %d" % lv
	btn_back.tooltip_text = "Undo the last step: go back one instruction. Key: B" + \
		("\nPartway through an instruction it goes back one clock cycle" if lv >= 3 else "")
	if lv < 4 and (machine_select.selected == 1 or _pipe_pending):
		machine_select.select(0)
		_on_machine(0)
	if lv < 3 and btn_diagram.button_pressed:
		btn_diagram.button_pressed = false
	if lv < 3 and heat_overlay and not research:
		_set_heat_overlay(false)
	if lv < 2 and mode_select.selected == 1:
		mode_select.select(0)
		_on_mode(0)
	if lv < 2 and pico_overlay.visible:
		pico_view.set_fullscreen(false)
	btn_cycle.visible = lv >= 3
	btn_over.visible = lv >= 2
	_send_options()
	btn_diagram.visible = lv >= 3
	machine_select.visible = lv >= 4
	btn_perf.visible = lv >= 4 or research
	mode_select.visible = lv >= 2
	mode_sep.visible = lv >= 2
	_fill_mode_menu()
	pico_view.visible = lv >= 2
	_fill_view_menu()
	_on_speed(speed_slider.value)            # cycles per second from Level 3, instructions below
	_update_controls()
	if Backend.state.get("loaded", false):
		_on_state(Backend.state)   # the status text's wording depends on the level


# ── text scaling ────────────────────────────────────────────────────────────
# Dragging a splitter to make a panel bigger makes its text bigger with the
# panel's linear size (the square root of its area, so doubling only the
# height gives ~1.4× text and lines do not get cramped); dragging it smaller
# shrinks it back, never below normal.
# Only splitter drags count: resizing the window, zooming or toggling the
# diagram leave text sizes alone.  A panel may cap its scale with
# max_text_scale() and react to it in _on_text_scale(s).

func _setup_text_scaling() -> void:
	for sp in find_children("*", "SplitContainer", true, false):
		sp.dragged.connect(func(_offset): _drag_frame = Engine.get_process_frames())
	for panel in [mem_panel, cycle_panel, console_panel, diagram, explain_panel]:
		var fonts := []
		for c in [panel] + panel.find_children("*", "Control", true, false):
			for item in FONT_ITEMS:
				if c.has_theme_font_size(item) or c.has_theme_font_size_override(item):
					fonts.append([c, item, c.get_theme_font_size(item)])
		var e := {"panel": panel, "fonts": fonts, "growth": 1.0, "size": panel.size, "scale": 1.0}
		_text_panels.append(e)
		panel.resized.connect(_on_text_panel_resized.bind(e))


func _on_text_panel_resized(e: Dictionary) -> void:
	var panel: Control = e["panel"]
	var old: Vector2 = e["size"]
	e["size"] = panel.size
	var manual := Engine.get_process_frames() - _drag_frame <= 2
	if manual and old.x > 0 and old.y > 0 and panel.size.x > 0 and panel.size.y > 0:
		e["growth"] *= (panel.size.x / old.x) * (panel.size.y / old.y)
	var s := clampf(sqrt(e["growth"]), 1.0, TEXT_SCALE_MAX)
	if panel.has_method("max_text_scale"):
		s = clampf(minf(s, panel.max_text_scale()), 1.0, TEXT_SCALE_MAX)
	s = maxf(1.0, floorf(s / 0.05 + 0.001) * 0.05)   # whole 5% steps, never past the cap
	if is_equal_approx(s, e["scale"]):
		return
	e["scale"] = s
	for f in e["fonts"]:
		f[0].add_theme_font_size_override(f[1], roundi(f[2] * s))
	if panel.has_method("_on_text_scale"):
		panel._on_text_scale(s)


# ── zoom ────────────────────────────────────────────────────────────────────
# The whole UI is scaled with the window's content scale factor.  Until the
# user picks a zoom, it is the largest that fits the whole layout in the
# window (so it follows the screen's resolution and Retina/HiDPI scaling).
# A zoom the user picks is remembered; the zoom % button fits it again.

## The largest zoom at which the whole layout fits a window of `win_size`.
func _default_zoom(win_size := Vector2i.ZERO) -> float:
	if win_size == Vector2i.ZERO:
		win_size = get_window().size
	# Measure with the controls of higher levels and the panels behind the
	# welcome page shown, so raising the level or loading a program never
	# overflows the window.  The Simulator's stepping controls and the Pico's
	# port controls take turns in the toolbar: measure each and keep the wider.
	var extra: Array = [btn_cycle, btn_over, btn_diagram,
		machine_select, btn_perf, mode_select, pico_view, panels].filter(func(c): return not c.visible)
	for c in extra:
		c.visible = true
	var wv := welcome.visible
	welcome.visible = false
	var pico_ctl: Array = [port_select, btn_ports, btn_connect, btn_flash, hw_help]
	var pico_was: Array = pico_ctl.map(func(c): return c.visible)
	var sim_was := sim_controls.visible
	var need := Vector2.ZERO
	for pico in [false, true]:
		sim_controls.visible = not pico
		for c in pico_ctl:
			c.visible = pico
		need = need.max(layout_root.get_combined_minimum_size())
	need += Vector2(12, 12)  # + root margins
	sim_controls.visible = sim_was
	for i in pico_ctl.size():
		pico_ctl[i].visible = pico_was[i]
	for c in extra:
		c.visible = false
	welcome.visible = wv
	var fit := minf(win_size.x / need.x, win_size.y / need.y) * 0.98
	return clampf(floorf(fit / 0.05) * 0.05, ZOOM_MIN, ZOOM_MAX)


func _on_view_menu(id: int) -> void:
	if id == HEAT_ID:
		_set_heat_overlay(not heat_overlay)
		return
	if id == KEYS_ID or id == LAYOUT_ID:
		guide.open("keys" if id == KEYS_ID else "layout")
		return
	if id == TOUR_ID:
		if Backend.state.get("loaded", false):
			_start_tour()
		else:
			Backend.send("load", {"path": Welcome.examples()[0]["path"]})
			_tour_arg = true      # starts once the example is on screen
		return
	Palette.set_scheme(Palette.ORDER[id])
	_check_scheme()


## View ▸ Heat overlay: the CPU (or pipeline) diagram's boxes are tinted
## by the heat map's totals, refreshed while the program runs.  It comes on
## by itself on reaching Level 3 and goes off below it (see _level_up,
## _apply_level); `show_diagram` also opens the diagram it tints.
func _set_heat_overlay(on: bool, show_diagram := true) -> void:
	heat_overlay = on
	var vp := view_menu.get_popup()
	if vp.get_item_index(HEAT_ID) >= 0:      # in the menu from Level 3
		vp.set_item_checked(vp.get_item_index(HEAT_ID), on)
	_heat_key = ""
	if on and show_diagram and Level.at_least(3) and not btn_diagram.button_pressed:
		btn_diagram.button_pressed = true
	if not on:
		for v in [diagram, pipe_view]:
			v.heat = {}
			v.queue_redraw()


func _poll_heat(delta: float) -> void:
	_heat_wait -= delta
	if _heat_wait > 0.0 or not Backend.state.get("loaded", false):
		return
	_heat_wait = 0.5
	var model := "m0plus" if _pipeline() else "multicycle"
	var key := "%s|%s|%s" % [model, Backend.state.get("cycles", 0), Backend.program.get("path", "")]
	if key == _heat_key:
		return
	_heat_key = key
	Backend.send("heat", {"view": "totals", "model": model, "req": -7})


## A row label clicked in the heat map: show that part on the CPU diagram.
func _on_heat_component(id: String) -> void:
	if not Level.at_least(3):
		return
	if not btn_diagram.button_pressed:
		btn_diagram.button_pressed = true
	if _pipeline():
		if pipe_view.BOXES.has(id):
			pipe_view.select_component(id)
	elif diagram.BOXES.has(id):
		diagram.select_component(id)
	elif id.ends_with(":r") or id.ends_with(":w"):
		diagram.select_component("regfile")


func _on_heat_overlay(d: Dictionary) -> void:
	if int(d.get("req", 0)) != -7 or not heat_overlay:
		return
	var h := HeatOverlay.from_totals(d)
	var target = pipe_view if d.get("model") == "m0plus" else diagram
	for v in [diagram, pipe_view]:
		v.heat = h if v == target else {}
		v.queue_redraw()


## Tick the color scheme in use in the View menu.
func _check_scheme() -> void:
	var vp := view_menu.get_popup()
	for i in Palette.ORDER.size():
		vp.set_item_checked(vp.get_item_index(i), Palette.ORDER[i] == Palette.preference)


func _init_zoom() -> void:
	var cfg := ConfigFile.new()
	var saved = null
	if cfg.load(SETTINGS) == OK and cfg.has_section_key("ui", "zoom"):
		saved = cfg.get_value("ui", "zoom")
	# The window opens filling most of the screen (Godot does not remember
	# window sizes between runs, so this happens on every launch).
	var win := get_window()
	var usable := DisplayServer.screen_get_usable_rect(win.current_screen)
	var target := Vector2i(usable.size * 0.9)
	win.size = target
	win.position = usable.position + (usable.size - target) / 2
	var z: float = float(saved) if saved != null else _default_zoom(target)
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--zoom="):
			z = float(arg.substr(7))
	_set_zoom(z, false)


## Zoom no further than the whole toolbar fits: past that its last buttons
## (Level, Guide) would be cut off.
func _set_zoom(z: float, save := true) -> void:
	zoom = clampf(snappedf(z, 0.05), ZOOM_MIN, minf(ZOOM_MAX, maxf(ZOOM_MIN, _default_zoom())))
	get_window().content_scale_factor = zoom
	zoom_label.text = "%d%%" % roundi(zoom * 100)
	if save:
		var cfg := ConfigFile.new()
		cfg.load(SETTINGS)
		cfg.set_value("ui", "zoom", zoom)
		cfg.save(SETTINGS)


func _input(event: InputEvent) -> void:
	# The step keys keep working after a click in a list (the walkthrough, the
	# Disassembly): a Tree would take S, B, O, C and Space for itself.
	var k := event as InputEventKey
	if k and k.pressed and get_viewport().gui_get_focus_owner() is Tree and _step_key(k):
		get_viewport().set_input_as_handled()
		return
	# Ctrl/Cmd + mouse wheel zooms from anywhere in the window.
	var mb := event as InputEventMouseButton
	if mb and mb.pressed and mb.is_command_or_control_pressed():
		if mb.button_index == MOUSE_BUTTON_WHEEL_UP:
			_set_zoom(zoom + ZOOM_STEP)
			get_viewport().set_input_as_handled()
		elif mb.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			_set_zoom(zoom - ZOOM_STEP)
			get_viewport().set_input_as_handled()


# ── actions ─────────────────────────────────────────────────────────────────

func _step_cycle() -> void:
	Backend.send("step_cycle")


## Level 1 hides the built-in OS: programs start at main and a call into the
## OS (bl putchar) is one step.  From level 2 every instruction is shown.
## Said in the console once the program is loaded again after a restart
## (after the load's own console reset, so it stays).
var _restart_note := ""


func _restart_note_shown(st: Dictionary) -> void:
	if _restart_note != "" and st.get("loaded", false) and str(st.get("path", "")) == str(Backend.program.get("path", "")):
		console_panel.append_system(_restart_note)
		_restart_note = ""


func _on_backend_connected() -> void:
	_send_options()
	if not Backend.restarted:
		_set_status("Connected to simulator", false)
		return
	# a new server replaced one that stopped: load the program that was open
	# again (its run starts over: the old machine's state went with the server)
	Backend.restarted = false
	var path := str(Backend.program.get("path", ""))
	_set_status("Simulator backend restarted", true)
	_restart_note = "[the simulator backend stopped, so a new one was started%s]\n" % (
		": %s was loaded again from the start; values you changed by hand and the run so far are lost" % path.get_file() if path != "" else "")
	if path != "":
		Backend.send("load", {"path": path})
	else:
		console_panel.append_system(_restart_note)
		_restart_note = ""


func _send_options() -> void:
	if Backend.online:
		var hide := Level.current == 1
		Backend.send("set_options", {"skip_boot": hide, "step_over_os": hide})


func _step_insn() -> void:
	Backend.send("step_insn")


## Step back: one instruction, or from Level 3 (where clock cycles are
## taught) one clock cycle when partway through an instruction.
func _step_back() -> void:
	Backend.send("step_back", {} if Level.at_least(3) else {"whole": true})


func _toggle_run() -> void:
	if Backend.state.get("running", false):
		Backend.send("pause")
	else:
		Backend.send("run", {"cps": SPEEDS[int(speed_slider.value)]})


## Run's speed is in clock cycles per second.  Cycles come in at Level 3, so
## below it the label gives about how many instructions that is a second
## (from the program's cycles per instruction so far, or a typical 5).
func _on_speed(v: float) -> void:
	var cps: int = SPEEDS[int(v)]
	if cps == 0:
		speed_label.text = "Max"
	elif Level.at_least(3):
		speed_label.text = "%d cyc/s" % cps
	else:
		var st := Backend.state
		var cpi := 5.0
		if int(st.get("steps", 0)) > 0 and int(st.get("cycles", 0)) > 0:
			cpi = clampf(float(st["cycles"]) / float(st["steps"]), 1.0, 20.0)
		var ips := cps / cpi
		if ips < 10.0:
			speed_label.text = "≈ %.1f instr/s" % ips
		elif ips < 1000.0:
			speed_label.text = "≈ %d instr/s" % roundi(ips)
		else:
			speed_label.text = "≈ %dk instr/s" % roundi(ips / 1000.0)
	speed_slider.tooltip_text = "How fast Run goes, in clock cycles per second (Max = as fast as possible)" if Level.at_least(3) else \
		"How fast Run goes, in about how many instructions a second (Max = as fast as possible)"
	speed_slider.get_parent().get_child(speed_slider.get_index() - 1).tooltip_text = speed_slider.tooltip_text
	if diagram:
		diagram.set_speed(cps)
	if pipe_view:
		pipe_view.set_speed(cps)
	if Backend.state.get("running", false):
		Backend.send("set_speed", {"cps": cps})


## The mode menu's Testing item is there from Level 3 on (the cycle-by-cycle
## comparison needs the cycles Level 3 shows); _apply_level keeps it in step.
func _fill_mode_menu() -> void:
	var has := mode_select.get_item_index(TESTING_ID) >= 0
	var want := Level.at_least(3)
	if want and not has:
		mode_select.add_separator()
		mode_select.add_item("Testing (vs. real RP2040)…", TESTING_ID)
	elif has and not want:
		var i := mode_select.get_item_index(TESTING_ID)
		mode_select.remove_item(i)
		mode_select.remove_item(i - 1)   # its separator
	mode_select.tooltip_text = "Simulator — run your program here on screen\nPico (USB serial) — talk to a real Raspberry Pi Pico plugged in by USB" + \
		("\nTesting — run tests on a real RP2040 through its debug port and compare it with picosim, step by step and cycle by cycle" if want else "")


func _on_mode(idx: int) -> void:
	if mode_select.get_item_id(idx) == TESTING_ID:
		# Testing has its own window; the toolbar stays in the mode it was in
		mode_select.select(_mode_idx)
		testing_window.open()
		return
	_mode_idx = idx
	Backend.send("set_mode", {"mode": "pico" if idx == 1 else "sim"})
	if idx == 1:
		Backend.send("serial_list")


func _on_connect() -> void:
	if Backend.state.get("serial") != null:
		Backend.send("serial_close")
		return
	var port := ""
	if port_select.selected >= 0:
		port = port_select.get_item_metadata(port_select.selected)
	Backend.send("serial_open", {"port": port})


func _on_machine(idx: int) -> void:
	_pipe_pending = false
	if notice_bar.key in ["pipe_wait", "pipe_on"]:      # about the machine before: no longer true
		notice_bar.hide_notice()
	Backend.send("set_machine", {"machine": MACHINES[idx]})
	_apply_machine()
	if idx == 1 and not btn_diagram.button_pressed:
		btn_diagram.button_pressed = true


## The pipeline was asked for partway through an instruction.  It starts
## between instructions, so nothing changed: the multi-cycle CPU stays on
## until the instruction finishes, and then the pipeline comes on by itself
## (see _on_state).  The student may also finish it at once.
func _on_machine_wait(msg: Dictionary) -> void:
	machine_select.select(0)
	_apply_machine()
	_pipe_pending = true
	var insn := str(msg.get("insn", "")).replace("[", "[lb]")
	notice_bar.show_notice(
		"[b]The 2-stage pipeline starts between instructions.[/b] You are partway through [code]%s[/code] (%d of its %d cycles done), so the multi-cycle CPU stays on and nothing has changed. Step on: when this instruction finishes, the pipeline comes on by itself, with its own cycle count from 0." % [
			insn, int(msg.get("done", 0)), int(msg.get("total", 0))],
		[["Finish it now", "Run this instruction's last cycles, then switch to the pipeline", func():
			_pipe_pending = false
			notice_bar.hide_notice()
			machine_select.select(1)
			_apply_machine()
			Backend.send("set_machine", {"machine": "m0plus", "finish": true})],
		 ["Stay on multi-cycle", "Keep the multi-cycle CPU (the menu next to the diagram button switches later)", func():
			_pipe_pending = false
			notice_bar.hide_notice()]], "pipe_wait")


func _pipeline() -> bool:
	return machine_select.selected == 1


func _apply_machine() -> void:
	var pipe := _pipeline()
	diagram.visible = not pipe
	pipe_view.visible = pipe
	cycle_panel.visible = not pipe
	caption_panel.visible = pipe
	_fit_console()      # also shows the cycle inspector, or not
	btn_cycle.tooltip_text = "Advance one pipeline cycle. Key: C (F11)" if pipe else "Advance one clock cycle. Key: C (F11)"
	btn_insn.tooltip_text = "Go to the next instruction's first Execute cycle. Key: S (F10)" if pipe else "Run one instruction, then stop. Key: S (F10)"
	caption_panel.add_theme_stylebox_override("panel", Palette.panel_box("panel", 6, 10))


func _on_diagram_toggled(on: bool) -> void:
	diagram_area.visible = on
	diagram_split.visible = on
	btn_diagram.text = "Hide CPU Diagram" if on else "Show CPU Diagram"
	console_panel.set_compact(on)
	explain_panel.set_diagram_shown(on)
	_fit_console()


## G1-a: a cycle picked in the cycle inspector is told by Explain; the
## newest cycle (or none) is the live explanation.
func _on_cycle_picked(h: Dictionary) -> void:
	var i: int = cycle_panel.selected
	if h.is_empty() or i < 0 or i >= cycle_panel.history.size() - 1:
		if not explain_panel._past.is_empty():
			explain_panel.show_past({})
		return
	Backend.send("explain_cycle", {"index": i})


## G3-a: the console is one line until the program prints or waits for a key
## (or the student opens it); then it stays open for that program.
func _open_console() -> void:
	if _console_used:
		return
	_console_used = true
	_fit_console()


## Lays out the bottom of the right column.  The cycle inspector is there
## with the multi-cycle diagram; a folded console is one line under it (or
## the whole bottom), giving its room away; on the pipeline (no inspector:
## its one-line caption is under the drawing) only the console is there,
## as small as it can be, so the drawing gets the height.
func _fit_console() -> void:
	console_panel.set_folded(not _console_used)
	var f: bool = console_panel.folded
	var diag: bool = diagram_split.visible
	cycle_area.visible = diag and not _pipeline()
	var under: bool = f and cycle_area.visible      # the strip goes under the inspector
	var home: Node = bottom_col if under else bottom_split
	var at: Node = console_panel.get_parent()
	if at != home and (at == bottom_col or at == bottom_split):   # (a test may have it elsewhere)
		console_panel.reparent(home, false)
	console_panel.size_flags_vertical = Control.SIZE_SHRINK_BEGIN if f else Control.SIZE_FILL
	console_panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var give_up: bool = f and not diag and explain_panel.is_open
	var no_inspector: bool = diag and not cycle_area.visible
	bottom_col.size_flags_vertical = Control.SIZE_SHRINK_END if give_up or no_inspector else Control.SIZE_EXPAND_FILL
	bottom_split.visible = cycle_area.visible or console_panel.get_parent() == bottom_split
	right_split.size_flags_vertical = Control.SIZE_FILL if give_up else Control.SIZE_EXPAND_FILL


func _on_pico_fullscreen(on: bool) -> void:
	pico_view.reparent(pico_overlay if on else pico_home, false)
	if on:
		pico_view.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	pico_overlay.visible = on


func _unhandled_key_input(event: InputEvent) -> void:
	var k := event as InputEventKey
	if k == null or not k.pressed:
		return
	# holding a step key repeats the step; other keys ignore auto-repeat.
	# Letter keys (S, O, C, B, Space) work on every keyboard: on a Mac, F11 shows
	# the desktop and the F keys need Fn.  A text field that has focus gets
	# its letters first, so typing never steps the program.
	if k.echo and not k.keycode in [KEY_F11, KEY_F10, KEY_S, KEY_C, KEY_B]:
		return
	var sim: bool = mode_select.selected == 0
	if _step_key(k):
		get_viewport().set_input_as_handled()
		return
	match k.keycode:
		KEY_ESCAPE:
			if not pico_overlay.visible:
				return
			pico_view.set_fullscreen(false)
		KEY_F11:   # like the letter keys: only what the button would do now
			if sim and Level.at_least(3) and not btn_cycle.disabled: _step_cycle()
		KEY_F10:
			if sim and not btn_insn.disabled: _step_insn()
		KEY_F5:
			if sim and (not btn_run.disabled or Backend.state.get("running", false)): _toggle_run()
		KEY_F2:
			if Level.at_least(4) or research: perf_window.open()
		KEY_O:
			if k.is_command_or_control_pressed(): _open_dialog()
		KEY_R:
			if k.is_command_or_control_pressed(): Backend.send("reload")
		KEY_EQUAL, KEY_PLUS, KEY_KP_ADD:
			if k.is_command_or_control_pressed(): _set_zoom(zoom + ZOOM_STEP)
		KEY_MINUS, KEY_KP_SUBTRACT:
			if k.is_command_or_control_pressed(): _set_zoom(zoom - ZOOM_STEP)
		KEY_0, KEY_KP_0:
			if k.is_command_or_control_pressed(): _set_zoom(_default_zoom())
		_:
			return
	get_viewport().set_input_as_handled()


## S, B, O, C, L and Space (the letter keys for stepping).  True if it was one.
func _step_key(k: InputEventKey) -> bool:
	var plain := not (k.is_command_or_control_pressed() or k.alt_pressed)
	if not plain or not Backend.state.get("loaded", false) or not k.keycode in [KEY_S, KEY_O, KEY_C, KEY_B, KEY_L, KEY_SPACE]:
		return false
	if k.keycode == KEY_L and mem_panel.c_panel.view.is_empty():
		return false                    # L is a C program's key only
	if k.echo and not k.keycode in [KEY_S, KEY_C, KEY_B, KEY_L]:
		return true                     # held: no repeats, but the key is still ours
	if mode_select.selected != 0:
		return false
	match k.keycode:
		KEY_S:
			if not btn_insn.disabled: _step_insn()
		KEY_B:
			if not btn_back.disabled: _step_back()
		KEY_O:
			if Level.at_least(2) and not btn_over.disabled: Backend.send("step_over")
		KEY_C:
			if Level.at_least(3) and not btn_cycle.disabled: _step_cycle()
		KEY_L:   # the C view: Step C line, Shift+L ◀ C line
			var cp = mem_panel.c_panel
			var b: Button = cp.btn_back if k.shift_pressed else cp.btn_step
			if not b.disabled: b.pressed.emit()
		KEY_SPACE:
			if not btn_run.disabled or Backend.state.get("running", false): _toggle_run()
	return true


# ── backend events ──────────────────────────────────────────────────────────

func _on_state(st: Dictionary) -> void:
	# Show the panels (or the welcome page) before updating them: a panel
	# that is hidden skips the update (the Memory tab, the cycle inspector),
	# so the first program loaded would otherwise wait for the next step.
	var loaded: bool = st.get("loaded", false)
	var opening := loaded == welcome.visible
	if opening:
		welcome.visible = not loaded
		panels.visible = loaded
	core_tabs.update_state(st)
	_show_core_badge(st)
	var vst := _view_state(st)
	regs_panel.update_state(vst)
	var mst := st
	if int(vst.get("view_core", 0)) == 1:
		mst = st.duplicate()
		mst["view_core"] = 1
	mem_panel.update_state(mst)
	if not _board_used and (not st.get("gpio_changed", []).is_empty() or st.get("gpio_source", "sim") == "board" \
			or st.get("mem_access", []).any(func(a): return int(a["addr"]) >= 0x40000000)):
		_board_used = true
	pico_view.set_compact(not _board_used)
	pico_view.update_state(st)
	if not _console_used and (st.get("waiting_input", false) or st.get("fault") != null \
			or st.get("mode", "sim") == "pico"):
		_open_console()
	console_panel.update_state(st)
	cycle_panel.update_state(vst)
	explain_panel.update_state(mst)
	diagram.update_state(vst)
	var m := MACHINES.find(str(st.get("machine", "multicycle")))
	if m >= 0 and m != machine_select.selected:
		machine_select.select(m)
		_apply_machine()
	pipe_view.update_state(st)
	var p = st.get("pipe")
	if p is Dictionary:
		var cap := PipelineView.caption_line(p)
		if cap != pipe_caption.text:   # parsing BBCode again is the costly part
			var scroll := pipe_caption.get_v_scroll_bar().value
			pipe_caption.text = cap
			pipe_caption.get_v_scroll_bar().value = scroll
	_update_controls()
	if opening:
		if loaded:
			var cfg := ConfigFile.new()
			cfg.load(SETTINGS)
			var first: bool = not cfg.get_value("ui", "tour_seen", false) and _screenshot_path == ""
			if first or _tour_arg:
				_tour_arg = false
				_start_tour.call_deferred()
		elif tour.visible:
			tour.stop()
	if loaded:
		_show_stale(st)
		if _pipe_pending and Level.at_least(4) and not st.get("in_insn", false) and str(st.get("machine", "")) == "multicycle":
			_pipe_pending = false                    # the instruction has finished: the pipeline comes on
			machine_select.select(1)
			_on_machine(1)
			notice_bar.show_notice("[b]The 2-stage pipeline is on[/b], from the start of the next instruction. Its cycle count starts at 0 here.", [], "pipe_on")
		if not _example_note.is_empty():
			if _example_note.get("pending", false) or (notice_bar.key == "example" and bool(_example_note.get("boot", false)) != bool(st.get("at_boot", false))):
				_example_note["pending"] = false
				_show_example_note(st)
		var s := "insn %d · cycle %d" % [int(st["steps"]), int(st["cycles"])]
		var tip := ""
		if not Level.at_least(3):
			# levels 1-2 count instructions; cycles come in at level 3.  Level 1
			# hides the built-in OS, so it counts the program's own instructions:
			# steps − os_steps, every instruction run at an address outside the
			# OS (server.py os_steps).  A bl putchar is one; the putchar it calls
			# is not.  Explain's "Run ran N" counts the same way (explain.py).
			var os_n = st.get("os_steps")
			if os_n != null:
				s = "instruction %d" % (int(st["steps"]) - int(os_n))
				tip = "Instructions of your own program run so far. The CPU also ran %d inside picosim's built-in OS (its start-up, putchar and getchar), which Level 1 hides." % int(os_n)
			else:
				s = "instruction %d" % int(st["steps"])
		if p is Dictionary:
			s = "insn %d · pipeline cycle %d" % [int(p["insns"]), int(p["cycle"])]
			var from := int(st.get("pipe_from", 0) if st.get("pipe_from") != null else 0)
			if from > 0:
				s += " (from insn %d)" % (from + 1)
				tip = "The pipeline's counts start where it was switched on (or where you last stepped back or jumped): instruction %d. The multi-cycle cycle count does not carry over." % (from + 1)
		var fault: bool = st.get("fault") != null
		var stale = st.get("build", {}).get("stale") if st.get("build") is Dictionary else null
		if fault:
			s += "   — stopped by a CPU fault (see the console)"
		elif stale is Dictionary and not stale.get("accepted", false):
			s = "Not built: %s%s · Run and Step are off" % [str(stale["file"]), (" line %d" % int(stale["line"])) if int(stale.get("line", 0)) > 0 else ""]
		elif st.get("halted", false):
			s += "   — finished"
		elif st.get("waiting_input", false):
			s += "   — waiting for input"
		elif st.get("in_call", false):
			s += "   — in the call, not back yet (Pause stops it)"
			tip = "Step over runs the whole call and stops when it returns. This one has not returned yet: it may be waiting for a pin or a button, or looping forever. Pause stops it where it is."
		_set_status(s, fault or (stale is Dictionary and not stale.get("accepted", false)))
		if tip != "":
			status_label.tooltip_text = tip


## Stage 5 T6: the state as the selected core tab sees it.  With two cores
## at Levels 3-4 the Registers, the CPU diagram and the cycle inspector show
## the selected core (decision E5): core 0's state as it is, or core 1's
## registers, flags and datapath from the state's "dual" (core 1 moves by
## whole instructions, so it has no cycle history to animate).  A
## single-core program gets `st` unchanged.
func _view_state(st: Dictionary) -> Dictionary:
	var d = st.get("dual")
	if not (d is Dictionary and d.get("cores") is Array and Level.at_least(3)):
		_c1_prev = {}
		if core_tabs.current != 0:
			core_tabs.reset()
		return st
	var c1: Dictionary = d["cores"][1]
	# what core 1's last instruction changed, for the Registers' highlight
	if _c1_prev.get("steps") != c1.get("steps"):
		if not _c1_prev.is_empty():
			_c1_changed = []
			for i in 16:
				if int(_c1_prev["regs"][i]) != int(c1["regs"][i]):
					_c1_changed.append(RegistersPanel.NAMES[i])
			for f in ["N", "Z", "C", "V"]:
				if int(_c1_prev["flags"][f]) != int(c1["flags"][f]):
					_c1_changed.append(f)
		_c1_prev = {"steps": c1.get("steps"), "regs": c1["regs"], "flags": c1["flags"]}
	var v := st.duplicate()
	v["view_core"] = core_tabs.current
	if core_tabs.current == 0:
		return v
	for k in ["regs", "flags", "datapath", "pc", "insn_addr", "insn_text", "in_insn", "next_state",
			"cycle_index", "insn_total", "steps", "cycles", "sleeping"]:
		v[k] = c1[k]
	v["history"] = []
	v["changed"] = _c1_changed
	v["changed_by"] = {}
	v["exceptions"] = null
	v["pipe"] = null
	return v


## Levels 1-2: "Core 1: asleep" / "Core 1: running" beside the status, once
## the program has used core 1 (decision E2).
func _show_core_badge(st: Dictionary) -> void:
	var t: String = CoreTabs.badge_text(st) if not Level.at_least(3) else ""
	core_badge.visible = t != ""
	if t != "":
		Backend.set_text(core_badge, t)
		Backend.set_color(core_badge, "font_color", Palette.c("core1"))


## The newest save does not build: a strip that stays until it does, with
## the file, when it was saved and its first mistake, the build still on
## screen, and a way to see the mistake again or use the last build.
func _show_stale(st: Dictionary) -> void:
	var b = st.get("build")
	var stale = b.get("stale") if b is Dictionary else null
	if not stale is Dictionary:
		if stale_bar.visible:
			stale_bar.hide_notice()
		return
	var key := str(stale)
	if stale_bar.visible and stale_bar.key == key:
		return
	var file := str(stale["file"]).replace("[", "[lb]")
	var at := (" on line %d" % int(stale["line"])) if int(stale.get("line", 0)) > 0 else ""
	var t := ""
	var actions := [["Show the mistake", "Show what the assembler said about your file", func(): _show_load_error()]]
	if stale.get("accepted", false):
		t = "[b]Running the last build that worked[/b] (saved %s). Your newest save of %s (%s) still has a mistake%s: fix it and save to run it." % [
			stale["loaded_saved"], file, stale["saved"], at]
	elif stale.get("same", true):
		t = "[b]%s, saved at %s, has a mistake%s.[/b] picosim still shows the last build that worked (saved %s), so Run and Step are off until the file builds. Fix it and save." % [
			file, stale["saved"], at, stale["loaded_saved"]]
		actions.append(["Use the last build", "Run the build from %s that worked, until a new save builds" % stale["loaded_saved"], func(): Backend.send("use_last_build")])
	else:
		t = "[b]%s has a mistake%s[/b], so it is not loaded. picosim still shows %s, with Run and Step off. Fix %s and save, or go back." % [
			file, at, str(stale["loaded"]).replace("[", "[lb]"), file]
		actions.append(["Back to %s" % str(stale["loaded"]), "Go back to the program that is loaded", func(): Backend.send("use_last_build")])
	stale_bar.show_notice(t, actions, key, false)


func _show_load_error() -> void:
	var e := Backend.load_error
	if not e.is_empty():
		_on_load_failed(str(e["path"]), str(e.get("message", "")), e.get("errors", []))


func _on_program(prog: Dictionary) -> void:
	if error_dialog.visible:
		error_dialog.hide()                         # the file builds now
	if not _example_note.is_empty():
		if str(prog["path"]).simplify_path() == str(_example_note.get("path", "")).simplify_path():
			_example_note["pending"] = true
			_example_note["seen"] = true
		elif _example_note.get("seen", false):
			_example_note = {}                       # another program now: the note is not about it
			if notice_bar.key == "example":
				notice_bar.hide_notice()
		# (else the example is still on its way: a reload of the program before it, say)
	mem_panel.set_program(prog)
	core_tabs.reset()            # a new build starts on core 0 (its tabs come with core 1)
	_c1_prev = {}
	_c1_changed = []
	if str(prog["path"]) != _board_path:
		_board_path = str(prog["path"])
		_board_used = false
		_console_used = false
	_board_used = _board_used or prog.get("uses_io", false)
	pico_view.set_compact(not _board_used)
	_console_used = _console_used or prog.get("uses_console", false)
	_fit_console()
	btn_settings.visible = not prog.get("settings", []).is_empty()
	btn_settings.text = "⚙ Settings •" if settings_dialog.changed() else "⚙ Settings"
	btn_settings.tooltip_text = "This program's settings, such as which pins your LED and button are on" + \
		("\n• You have changed some from the program's defaults." if settings_dialog.changed() else "")
	if _demo_settings and btn_settings.visible:
		settings_dialog.open.call_deferred()
		_demo_settings = false
	get_window().title = "picosim — " + str(prog["path"]).get_file()


static func _first_upper(s: String) -> String:
	return s.left(1).to_upper() + s.substr(1)


## The assembler's complaints, one block per problem: the line number, that
## line of the file, what is wrong and what usually causes it.
func _on_load_failed(path: String, message: String, errors: Array) -> void:
	var y := Palette.hex("changed")
	var dim := Palette.hex("dim")
	var saved := str(Backend.load_error.get("saved", "")) if str(Backend.load_error.get("path", "")) == path else ""
	var t := "[b]%s[/b]%s has %s. Fix %s in your editor and save: picosim loads it again by itself (or press [b]Reload[/b]).\n" % [
		path.get_file(), (", saved at %s," % saved) if saved != "" else "",
		"a mistake" if errors.size() <= 1 else "%d mistakes" % errors.size(),
		"it" if errors.size() <= 1 else "them"]
	var stale = Backend.load_error.get("stale")
	if stale is Dictionary:
		t += "[color=%s]Until it builds, picosim keeps %s on screen (the build saved at %s), with Run and Step off.[/color]\n" % [
			dim, "the last build that worked" if stale.get("same", true) else str(stale.get("loaded", "")), str(stale.get("loaded_saved", ""))]
	for e in errors:
		t += "\n"
		if int(e["line"]) > 0:
			t += "[color=%s][b]Line %d:[/b][/color]   [code]%s[/code]\n" % [y, int(e["line"]), str(e["source"]).replace("[", "[lb]")]
		# what to do first, in plain words; the assembler's own words under it
		var raw := _first_upper(str(e["message"]).replace("[", "[lb]"))
		if str(e.get("hint", "")) != "":
			t += str(e["hint"]).replace("[", "[lb]") + "\n"
			t += "[color=%s]The assembler said: [code]%s[/code][/color]\n" % [dim, raw]
		else:
			t += raw + "\n"
	if errors.is_empty():
		t += "\n[code]%s[/code]\n" % message.replace("[", "[lb]")
	error_dialog.get_node("Text").text = t
	error_dialog.popup_centered(Vector2i(700, 0))
	_set_status("Load failed: " + path.get_file(), true)


func _on_error(message: String) -> void:
	_set_status(message, true)
	_open_console()
	console_panel.append_system(message + "\n")


func _on_ports(ports: Array) -> void:
	port_select.clear()
	for p in ports:
		var label: String = p["device"].get_file()
		if p["pico"]:
			label += "  (Pico)"
		port_select.add_item(label)
		port_select.set_item_metadata(port_select.item_count - 1, p["device"])
	if ports.is_empty():
		port_select.add_item("no serial ports")
		port_select.set_item_metadata(0, "")


func _on_flash_done(ok: bool) -> void:
	_set_status("Flash succeeded" if ok else "Flash failed — see console", not ok)
	if ok:
		mode_select.select(1)
		_mode_idx = 1
		Backend.send("serial_list")


func _on_palette() -> void:
	bg.color = Palette.c("bg")
	_style_level_bar()
	_style_board_note()
	caption_panel.add_theme_stylebox_override("panel", Palette.panel_box("panel", 6, 10))
	if Backend.state.get("pipe") is Dictionary:
		pipe_caption.text = PipelineView.caption_line(Backend.state["pipe"])
	_set_status(status_label.text, _status_bad)


## Pico mode: the board runs the program, so the simulator's diagram,
## walkthrough and cycle view are dimmed under a note, and the machine
## menu (which only changes the simulator) is off.
func _dim_for_board(on: bool) -> void:
	if on == _board_dim:
		return
	_board_dim = on
	for c in [diagram, pipe_view, walk_panel, cycle_area]:
		c.modulate.a = 0.35 if on else 1.0
	board_note.visible = on
	_style_board_note()
	machine_select.disabled = on
	machine_select.tooltip_text = ("The board is running your program: the machine menu changes only the simulator. Switch the mode menu back to Simulator to use it." if on else
		"What the diagram shows and Step cycle steps:\nMulti-cycle — the teaching datapath, one FSM state per cycle\n2-stage pipeline — the real Pico's Cortex-M0+, two instructions in flight")


func _style_board_note() -> void:
	var sb := Palette.panel_box("box_active", 6, 12)
	sb.border_color = Palette.c("accent")
	sb.set_border_width_all(2)
	board_note.add_theme_stylebox_override("panel", sb)
	board_note.get_node("Text").add_theme_color_override("font_color", Palette.c("text"))


func _set_status(text: String, bad: bool) -> void:
	_status_bad = bad
	Backend.set_text(status_label, text)
	status_label.tooltip_text = text
	var font := status_label.get_theme_font("font")
	var fsize := status_label.get_theme_font_size("font_size")
	var w := font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, fsize).x
	status_label.custom_minimum_size.x = maxf(170.0, ceilf(w) + 4.0)
	Backend.set_color(status_label, "font_color", Palette.c("error") if bad else Palette.c("muted"))


func _update_controls() -> void:
	var st := Backend.state
	var loaded: bool = st.get("loaded", false)
	var sim: bool = mode_select.selected == 0
	var halted: bool = st.get("halted", false)
	var p = st.get("pipe")
	if p is Dictionary:
		halted = not bool(p.get("more", true))   # the pipeline can still drain
	btn_reload.disabled = not loaded and str(st.get("path", "")) == ""   # also retries a failed load
	# a save that does not build: nothing runs until it does (or the last build is chosen)
	var stale = st.get("build", {}).get("stale") if st.get("build") is Dictionary else null
	var blocked: bool = stale is Dictionary and not stale.get("accepted", false)
	btn_cycle.disabled = not (loaded and sim) or halted or blocked
	btn_insn.disabled = not (loaded and sim) or halted or blocked
	btn_over.disabled = btn_insn.disabled
	btn_back.disabled = not (loaded and sim) or not st.get("can_back", false) or blocked
	btn_run.disabled = not (loaded and sim) or halted or blocked
	btn_run.text = "Pause" if st.get("running", false) else "Run"
	mem_panel.c_panel.set_buttons(not btn_insn.disabled and not st.get("running", false), not btn_back.disabled)
	var pico_ctl := not sim and Level.at_least(2)
	_dim_for_board(pico_ctl)
	sim_controls.visible = not pico_ctl
	port_select.visible = pico_ctl
	btn_ports.visible = pico_ctl
	btn_connect.visible = pico_ctl
	btn_flash.visible = pico_ctl
	hw_help.visible = pico_ctl and guide != null
	btn_connect.text = "Disconnect" if st.get("serial") != null else "Connect"
	var flash_path := str(st.get("path", "")).to_lower()
	btn_flash.disabled = not loaded or not (flash_path.ends_with(".s") or flash_path.ends_with(".c"))
