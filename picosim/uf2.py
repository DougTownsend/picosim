"""
UF2 builder for the ARMv6-M simulator.

Compiles a user .s or .c file (plus a C wrapper that initialises the Pico hardware)
into a .uf2 image that can be drag-dropped onto a Raspberry Pi Pico.

Usage (called from sim.py --uf2):
    from .uf2 import build_uf2
    build_uf2(s_file)
"""

import os
import re
import shutil
import subprocess
import sys


# ── SDK location ───────────────────────────────────────────────────────────────

PICO_SDK_URL = "https://github.com/raspberrypi/pico-sdk.git"


def _sdk_path():
    """
    Return the pico-sdk directory.

    Priority:
      1. PICO_SDK_PATH environment variable (standard Pico convention)
      2. ~/pico-sdk  (os.path.expanduser works on Linux, macOS, and Windows)
    """
    env = os.environ.get("PICO_SDK_PATH")
    if env:
        return os.path.abspath(env)
    return os.path.expanduser("~/pico-sdk")


def ensure_pico_sdk():
    """Clone the pico-sdk (with submodules) if it is not already present."""
    sdk = _sdk_path()
    if os.path.isdir(sdk):
        return sdk

    if shutil.which("git") is None:
        print("Error: git is not on PATH — needed to clone the pico-sdk.",
              file=sys.stderr)
        print("See installation.md for instructions.", file=sys.stderr)
        return None

    print(f"pico-sdk not found at {sdk}")
    print(f"Cloning {PICO_SDK_URL} ...")
    result = subprocess.run(
        ["git", "clone", "--recurse-submodules", PICO_SDK_URL, sdk],
        check=False,
    )
    if result.returncode != 0:
        print("Error: failed to clone pico-sdk.", file=sys.stderr)
        return None

    print("pico-sdk cloned successfully.")
    return sdk


# ── Tool finders ───────────────────────────────────────────────────────────────

def _cmake_exe():
    """
    Return the path to the cmake binary.

    Prefers the cmake installed by the 'cmake' pip package (which may not be
    on PATH) over any system cmake.
    """
    try:
        import cmake as cmake_pkg
        exe = os.path.join(cmake_pkg.CMAKE_BIN_DIR, "cmake" + (".exe" if os.name == "nt" else ""))
        if os.path.isfile(exe):
            return exe
    except ImportError:
        pass
    return shutil.which("cmake")


def _ninja_exe():
    """
    Return the path to the ninja binary.

    Prefers the ninja installed by the 'ninja' pip package.
    """
    try:
        import ninja as ninja_pkg
        exe = os.path.join(ninja_pkg.BIN_DIR, "ninja" + (".exe" if os.name == "nt" else ""))
        if os.path.isfile(exe):
            return exe
    except ImportError:
        pass
    return shutil.which("ninja")


def _has_newlib(gcc):
    """True if *gcc* can link Cortex-M0+ programs, i.e. ships the C library.

    Homebrew's ``arm-none-eabi-gcc`` formula has no newlib, so linking the
    SDK fails with "cannot find -lc"; the Arm GNU Toolchain includes it.
    """
    try:
        r = subprocess.run([gcc, "-mcpu=cortex-m0plus", "-mthumb", "-print-file-name=libc.a"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    path = r.stdout.strip()
    return os.path.isabs(path) and os.path.isfile(path)


def _arm_bin_dir():
    """Directory of the ARM toolchain to build with, or ``None``.

    Tries $PICO_TOOLCHAIN_PATH, the compiler on PATH and Arm GNU Toolchain
    installs in /Applications (macOS) or Program Files (Windows), newest
    first, and picks the first one that
    has the C library; failing that, the one on PATH (the build then
    explains what is missing).
    """
    import glob
    cands = []
    if os.environ.get("PICO_TOOLCHAIN_PATH"):
        cands.append(os.path.join(os.environ["PICO_TOOLCHAIN_PATH"], "bin"))
    on_path = shutil.which("arm-none-eabi-gcc")
    if on_path:
        cands.append(os.path.dirname(os.path.realpath(on_path)))
    cands += sorted(glob.glob("/Applications/ArmGNUToolchain/*/arm-none-eabi/bin"), reverse=True)
    for pf in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if pf:                                   # Arm's Windows installer's default folder
            cands += sorted(glob.glob(os.path.join(pf, "Arm GNU Toolchain arm-none-eabi", "*", "bin")),
                            reverse=True)
    ext = _EXE
    for d in cands:
        gcc = os.path.join(d, "arm-none-eabi-gcc" + ext)
        if os.path.isfile(gcc) and os.path.isfile(os.path.join(d, "arm-none-eabi-g++" + ext)) \
                and _has_newlib(gcc):
            return d
    return os.path.dirname(os.path.realpath(on_path)) if on_path else None


_EXE = ".exe" if os.name == "nt" else ""


def _arm_gcc():
    """Return the ARM GCC executable used by the Pico SDK build."""
    d = _arm_bin_dir()
    return os.path.join(d, "arm-none-eabi-gcc" + _EXE) if d else None


def _arm_gxx():
    """Return the ARM G++ executable used by the Pico SDK build."""
    d = _arm_bin_dir()
    gxx = os.path.join(d, "arm-none-eabi-g++" + _EXE) if d else None
    return gxx if gxx and os.path.isfile(gxx) else None


def _arm_toolchain_root(compiler):
    """Return the GCC toolchain root directory for *compiler*.

    The Pico SDK expects ``PICO_TOOLCHAIN_PATH`` to point at the toolchain
    root, with the compiler binaries in its ``bin`` directory.  Resolving
    symlinks matters on macOS, where Homebrew commonly exposes the ARM
    toolchain through a symlink in its bin directory.
    """
    compiler_dir = os.path.dirname(os.path.realpath(compiler))
    return os.path.dirname(compiler_dir)


def _cmake_cache_value(cache_file, name):
    """Read a named value from a CMake cache, or return ``None``."""
    prefix = name + ":"
    try:
        with open(cache_file, encoding="utf-8") as f:
            for line in f:
                if line.startswith(prefix) and "=" in line:
                    return line.split("=", 1)[1].rstrip("\n")
    except OSError:
        pass
    return None


# ── UF2 builder ────────────────────────────────────────────────────────────────

def _script_dir():
    return os.path.dirname(os.path.abspath(__file__))


def _cache_dir():
    """
    Persistent build cache directory.  Reused across invocations so that
    cmake/ninja only recompile what changed (primarily asm_main.s and the
    final link), avoiding repeated picotool downloads and SDK recompilation.

    Uses the platform-appropriate cache location:
      Linux   ~/.cache/picosim
      macOS   ~/Library/Caches/picosim
      Windows %LOCALAPPDATA%\\picosim
    """
    try:
        from platformdirs import user_cache_dir
        return os.path.join(user_cache_dir("picosim"), "build")
    except ImportError:
        return os.path.expanduser("~/.cache/picosim/build")


def _write_if_changed(path, content):
    """Write *content* to *path* only when the file is missing or differs.

    Preserving the mtime when the content is unchanged prevents cmake and
    ninja from treating the file as modified and triggering a full rebuild.
    """
    if isinstance(content, str):
        content = content.encode()
    if os.path.isfile(path) and open(path, "rb").read() == content:
        return  # identical — leave the mtime alone
    with open(path, "wb") as f:
        f.write(content)


def _cmake_path(p):
    """A path CMake reads the same on every OS (forward slashes, quoted)."""
    return '"' + os.path.abspath(p).replace("\\", "/") + '"'


def stage_sources(src_file, src_root, opt=None):
    """Write the program's files into the build tree's source folder.

    Every build has both an assembly file (asm_main.s) and a C file
    (c_main.c); the one the student did not write is a placeholder, so the
    CMake project never changes shape.  picosim_user.cmake (read by
    CMakeLists.txt) gives a C program its include folders (picosim.h and the
    program's own folder) and the -O level chosen in picosim, so the board
    runs the code the simulator ran.
    """
    from . import cview
    placeholder_c = "/* this build is an assembly program (asm_main.s) */\ntypedef int picosim_no_c;\n"
    placeholder_s = "@ this build is a C program (c_main.c)\n"
    if cview.is_c(src_file):
        level = cview.normalise_opt(opt or cview.opt_level(src_file))
        c_src = open(src_file, encoding="utf-8", errors="replace").read()
        # The SDK's main() starts USB, then calls asm_main: the student's
        # main is renamed to it, as for assembly.  #line keeps the
        # compiler's messages on the student's own file and line numbers.
        c_src = ("#define PICOSIM_HARDWARE 1\n#define main asm_main\n"
                 f'#line 1 "{os.path.abspath(src_file).replace(chr(92), "/")}"\n' + c_src)
        _write_if_changed(os.path.join(src_root, "c_main.c"), c_src)
        _write_if_changed(os.path.join(src_root, "asm_main.s"), placeholder_s)
        flags = ";".join(["-" + level, *cview.C_FLAGS_HARDWARE])
        user = ("# written by picosim/uf2.py for the program being built: a C program\n"
                f"target_include_directories(firmware PRIVATE {_cmake_path(cview.include_dir())} "
                f"{_cmake_path(os.path.dirname(os.path.abspath(src_file)))})\n"
                f'set_source_files_properties(c_main.c PROPERTIES COMPILE_OPTIONS "{flags}")\n')
        _write_if_changed(os.path.join(src_root, "picosim_user.cmake"), user)
        return

    # Assembly: rename `main:` -> `asm_main:` and inject `.global asm_main`
    # so C's linker can see the symbol across object files.
    asm_src = open(src_file).read()
    asm_src = re.sub(r'(?m)^(main)(:)', r'asm_main\2', asm_src)
    asm_src = re.sub(
        r'(?m)^(asm_main:)',
        r'.global asm_main\n.type asm_main, %function\n\1',
        asm_src,
    )
    # Let programs tell the real Pico from the simulator (.ifdef
    # PICOSIM_HARDWARE), e.g. to use a delay long enough to see an LED blink.
    asm_src = ".set PICOSIM_HARDWARE, 1\n" + asm_src
    _write_if_changed(os.path.join(src_root, "asm_main.s"), asm_src)
    _write_if_changed(os.path.join(src_root, "c_main.c"), placeholder_c)
    _write_if_changed(os.path.join(src_root, "picosim_user.cmake"),
                      "# written by picosim/uf2.py for the program being built: an assembly program\n")


def build_uf2(s_file, opt=None):
    """
    Build a .uf2 from *s_file* (a .s or .c program) and place it alongside
    the source file.  *opt* is a C program's -O level ('O0', 'Og', 'O2';
    default: the one chosen in picosim, as cview.opt_level gives it).

    The build tree is kept at ~/.cache/picosim/build between runs.  cmake and
    ninja track dependencies, so only the program and the final link are
    redone on subsequent calls — the SDK objects and picotool download are
    cached.
    """
    s_file = os.path.abspath(s_file)
    if not os.path.isfile(s_file):
        print(f"Error: program file not found: {s_file}", file=sys.stderr)
        return False

    sdk = ensure_pico_sdk()
    if sdk is None:
        return False

    cmake = _cmake_exe()
    ninja = _ninja_exe()
    arm_gcc = _arm_gcc()
    arm_gxx = _arm_gxx()
    for name, exe in (("cmake", cmake), ("ninja", ninja)):
        if exe is None:
            print(f"Error: '{name}' not found.", file=sys.stderr)
            print("Install it with:  pip install cmake ninja", file=sys.stderr)
            return False
    if arm_gcc is None or arm_gxx is None:
        print("Error: the ARM GNU C/C++ compiler was not found on PATH.",
              file=sys.stderr)
        print("Install the ARM GNU Toolchain and make sure its bin directory is on PATH.",
              file=sys.stderr)
        return False
    if not _has_newlib(arm_gcc):
        print(f"Error: {arm_gcc} has no C library (newlib), so the Pico SDK cannot link.",
              file=sys.stderr)
        print("Install the Arm GNU Toolchain instead:  brew install --cask gcc-arm-embedded",
              file=sys.stderr)
        return False

    src_dir  = _script_dir()
    cache    = _cache_dir()
    src_root = cache          # CMakeLists.txt / wrapper_main.c / asm_main.s live here
    build_dir = os.path.join(cache, "build")
    os.makedirs(build_dir, exist_ok=True)
    toolchain_root = _arm_toolchain_root(arm_gcc)

    wrapper_c    = os.path.join(src_dir, "wrapper_main.c")
    cmake_file   = os.path.join(src_dir, "CMakeLists.txt")
    peripherals  = os.path.join(src_dir, "peripherals.s")

    out_dir = os.path.dirname(s_file)
    base    = os.path.splitext(os.path.basename(s_file))[0]
    uf2_out = os.path.join(out_dir, base + ".uf2")

    # Sync support files into the cache source root — only write when content
    # changed so cmake/ninja don't see spurious mtime updates.
    _write_if_changed(os.path.join(src_root, "CMakeLists.txt"),
                      open(cmake_file,  "rb").read())
    _write_if_changed(os.path.join(src_root, "wrapper_main.c"),
                      open(wrapper_c,   "rb").read())
    _write_if_changed(os.path.join(src_root, "peripherals.s"),
                      open(peripherals, "rb").read())

    stage_sources(s_file, src_root, opt)

    env = os.environ.copy()
    env["PICO_SDK_PATH"] = sdk

    cache_file = os.path.join(build_dir, "CMakeCache.txt")
    cached_compiler = _cmake_cache_value(cache_file, "CMAKE_C_COMPILER")
    cached_cxx_compiler = _cmake_cache_value(cache_file, "CMAKE_CXX_COMPILER")
    cached_toolchain = _cmake_cache_value(cache_file, "PICO_TOOLCHAIN_PATH")
    expected_compiler = os.path.realpath(arm_gcc)
    expected_cxx_compiler = os.path.realpath(arm_gxx)
    cache_is_stale = (
        cached_compiler is not None
        and os.path.realpath(cached_compiler) != expected_compiler
    ) or (
        cached_cxx_compiler is not None
        and os.path.realpath(cached_cxx_compiler) != expected_cxx_compiler
    ) or (
        cached_toolchain is not None
        and cached_toolchain != toolchain_root
    )

    # A failed/old configuration can have cached the macOS host compiler.
    # CMake cannot safely switch compilers in place, so discard only this
    # generated build directory and configure it again with the ARM toolchain.
    if cache_is_stale:
        print("ARM toolchain changed; reconfiguring...")
        shutil.rmtree(build_dir)
        os.makedirs(build_dir, exist_ok=True)
        cached_compiler = None
        cached_cxx_compiler = None

    # Configure only if no cmake cache exists yet.  Explicitly selecting both
    # the compiler family and its path prevents macOS CMake from applying host
    # compiler/linker settings to the ARM build.
    if cached_compiler is None or cached_cxx_compiler is None:
        print("Configuring with cmake...")
        r = subprocess.run(
            [
                cmake,
                "-G", "Ninja",
                "-DCMAKE_BUILD_TYPE=Release",
                "-DPICO_COMPILER=pico_arm_gcc",
                f"-DPICO_TOOLCHAIN_PATH={toolchain_root}",
                src_root,
            ],
            cwd=build_dir, env=env, check=False,
        )
        if r.returncode != 0:
            print("Error: cmake configuration failed.", file=sys.stderr)
            return False

    # Build (ninja rebuilds only what changed)
    print("Building with ninja...")
    r = subprocess.run(
        [ninja],
        cwd=build_dir, env=env, check=False, capture_output=True, text=True,
    )
    if r.returncode != 0:
        # show the compiler's own messages (the GUI console only sees ours)
        lines = (r.stdout + r.stderr).splitlines()
        errors = [l for l in lines if "error" in l.lower() or "cannot find" in l]
        for l in (errors or lines)[-15:]:
            print(l, file=sys.stderr)
        print("Error: ninja build failed.", file=sys.stderr)
        return False

    # Copy the .uf2 to the output location
    built_uf2 = os.path.join(build_dir, "firmware.uf2")
    if not os.path.isfile(built_uf2):
        print("Error: firmware.uf2 was not produced.", file=sys.stderr)
        return False

    shutil.copy2(built_uf2, uf2_out)
    print(f"Created {uf2_out}")
    return True


def _mounted_pico_volume():
    """Return a mounted BOOTSEL volume, if one is available."""
    if sys.platform == "darwin":
        candidates = ["/Volumes/RPI-RP2"]
    elif os.name == "nt":
        candidates = [f"{drive}:/" for drive in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    else:
        user = os.environ.get("USER") or os.environ.get("LOGNAME")
        candidates = ["/media/RPI-RP2", "/run/media/RPI-RP2"]
        if user:
            candidates.extend([
                f"/media/{user}/RPI-RP2",
                f"/run/media/{user}/RPI-RP2",
            ])
    for candidate in candidates:
        if (os.path.isdir(candidate)
                and os.path.isfile(os.path.join(candidate, "INFO_UF2.TXT"))):
            return candidate
    return None


PICO2_MESSAGE = ("This board is an RP2350 (a Pico 2 or Pico 2 W), not an RP2040. picosim simulates the "
                 "RP2040 (Pico, Pico W) and builds the program for it, so it was not flashed. The RP2350 "
                 "has a different memory map and different cores (Cortex-M33 or Hazard3). Use a Pico or "
                 "Pico W.")


def chip_of(text):
    """'RP2040', 'RP2350' or None from picotool's output or INFO_UF2.TXT."""
    t = text.upper()
    if 'RP2350' in t:
        return 'RP2350'
    if 'RP2040' in t or 'RPI-RP2' in t:
        return 'RP2040'
    return None


def board_chip(picotool=None, volume=None):
    """Which chip the connected board has, before anything is written:
    from `picotool info -d` (which can reboot a running board into BOOTSEL
    and back, as `load -f` does), else from the BOOTSEL volume's
    INFO_UF2.TXT.  None when it cannot tell."""
    if picotool:
        try:
            r = subprocess.run([picotool, "info", "-d", "-f"], capture_output=True, text=True,
                               timeout=15, check=False)
            chip = chip_of(r.stdout + r.stderr)
            if chip:
                return chip
        except (OSError, subprocess.TimeoutExpired):
            pass
    vols = [volume] if volume else []
    vols += [v for v in ("/Volumes/RP2350", "/media/RP2350", "/run/media/RP2350") if os.path.isdir(v)]
    for v in vols:
        try:
            with open(os.path.join(v, "INFO_UF2.TXT"), errors="replace") as f:
                chip = chip_of(f.read())
            if chip:
                return chip
        except OSError:
            pass
    return None


def flash_uf2(s_file, opt=None):
    """Build *s_file* (.s or .c) and upload its UF2 image to a connected Pico."""
    s_file = os.path.abspath(s_file)
    if not build_uf2(s_file, opt):
        return False

    uf2_file = os.path.splitext(s_file)[0] + ".uf2"
    picotool = shutil.which("picotool")
    if board_chip(picotool, _mounted_pico_volume()) == 'RP2350':
        print("Error: " + PICO2_MESSAGE, file=sys.stderr)
        return False
    if picotool:
        print("Uploading with picotool...")
        try:
            result = subprocess.run(
                [picotool, "load", "-f", "-x", uf2_file],
                check=False,
                timeout=15,
            )
            if result.returncode == 0:
                print("Uploaded and started on the Pico.")
                return True
            print("picotool could not find or access the Pico.", file=sys.stderr)
        except subprocess.TimeoutExpired:
            print("picotool timed out waiting for the Pico.", file=sys.stderr)

    volume = _mounted_pico_volume()
    if volume:
        try:
            shutil.copy2(uf2_file, os.path.join(volume, os.path.basename(uf2_file)))
            print(f"Copied UF2 to {volume}; the Pico will reboot automatically.")
            return True
        except OSError as exc:
            print(f"Error copying UF2 to {volume}: {exc}", file=sys.stderr)

    if picotool is None:
        print("Error: 'picotool' was not found and no RPI-RP2 volume is mounted.",
              file=sys.stderr)
        print("Install it with:  brew install picotool", file=sys.stderr)
    else:
        print("Put the Pico in BOOTSEL mode and run the command again.",
              file=sys.stderr)
    return False
