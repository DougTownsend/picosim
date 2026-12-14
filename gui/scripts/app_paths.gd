extends RefCounted
## Where picosim's files are: a developer checkout, or the one-download
## package (R4b, tools/package/build.py).
##
## In the package the GUI is an exported Godot app, and res:// is inside its
## .pck, so nothing can be found from res://.. there.  The package ships a
## "backend" folder instead, next to the executable (Windows, Linux) or in
## Contents/Resources (macOS):
##   backend/python/       a standalone CPython with picosim's packages
##   backend/app/          picosim/, hwfacts/, examples/ (the repo's layout)
##   backend/toolchain/    the Arm GNU Toolchain, trimmed (assembler, C compiler)
## Everything is found from the executable's own path, so it works from any
## folder (macOS App Translocation runs it from a random read-only one).


## The package's backend folder, or "" in a developer checkout.
static func bundle_dir() -> String:
	if not OS.has_feature("template"):
		return ""
	var exe_dir := OS.get_executable_path().get_base_dir()
	var d := exe_dir.path_join("backend")
	if OS.get_name() == "macOS":
		d = exe_dir.path_join("../Resources/backend").simplify_path()
	return d if DirAccess.dir_exists_absolute(d) else ""


## The folder holding picosim/, hwfacts/ and examples/.
static func app_dir() -> String:
	var b := bundle_dir()
	if b != "":
		return b.path_join("app")
	return ProjectSettings.globalize_path("res://").path_join("..").simplify_path()


static func examples_dir() -> String:
	return app_dir().path_join("examples")


## The Python that runs the backend: the package's own, else PICOSIM_PYTHON,
## else python3 (python on Windows) from PATH.
static func python() -> String:
	var b := bundle_dir()
	if b != "":
		if OS.get_name() == "Windows":
			return b.path_join("python/pythonw.exe")    # no console window
		return b.path_join("python/bin/python3")
	var p := OS.get_environment("PICOSIM_PYTHON")
	if p != "":
		return p
	return "python" if OS.get_name() == "Windows" else "python3"


## The package's arm-none-eabi-gcc, or "" (then the backend uses PICOSIM_GCC
## or the one on PATH).
static func gcc() -> String:
	var b := bundle_dir()
	if b == "":
		return ""
	return b.path_join("toolchain/bin/arm-none-eabi-gcc" + (".exe" if OS.get_name() == "Windows" else ""))


## macOS: a downloaded package carries the quarantine flag on every file, and
## each quarantined program inside it would need its own Gatekeeper approval.
## The student approved the app itself (Open Anyway) to get this far, so clear
## the flag from the rest of the app before starting its Python.  Returns ""
## when all is well, else what the student should do.
static func clear_quarantine() -> String:
	var b := bundle_dir()
	if b == "" or OS.get_name() != "macOS":
		return ""
	var exe := OS.get_executable_path()
	if exe.contains("/AppTranslocation/"):
		# macOS runs it from a read-only copy until it has been moved
		return "Move picosim.app into the Applications folder (drag it there in Finder), then open it again."
	var probe := b.path_join("python/bin/python3")
	if OS.execute("/usr/bin/xattr", ["-p", "com.apple.quarantine", probe], [], true) != 0:
		return ""                     # not quarantined (or already cleared)
	var app := exe.get_base_dir().path_join("../..").simplify_path()
	var out := []
	if OS.execute("/usr/bin/xattr", ["-dr", "com.apple.quarantine", app], out, true) != 0:
		return "picosim could not finish opening (" + "".join(out).strip_edges() + \
			"). Move picosim.app into the Applications folder, then open it again."
	return ""
