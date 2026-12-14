#!/usr/bin/env python3
"""
R4b: one download per system, no terminal (docs/internal/research-plan.md).

Builds dist/picosim-<os>-<arch>.zip (Linux: .tar.gz): the exported Godot GUI
with a "backend" folder beside it that holds everything the GUI starts:

  backend/python/      python-build-standalone CPython 3.12 + pyelftools,
                       capstone, pyserial, platformdirs
  backend/app/         picosim/ (with the C++ core built for that Python),
                       hwfacts/memory_map.json, examples/
  backend/toolchain/   the Arm GNU Toolchain, trimmed to assembling, compiling
                       C without a C library (-nostdlib) and linking
  THIRD-PARTY.txt      licences and where to get the sources

The GUI finds it from its own executable (gui/scripts/app_paths.gd).  Flashing
a real Pico is not in the package: it needs the Pico SDK, Git and a toolchain
with the C library (the server says so, server._flash_missing).

Unsigned (decided): on macOS every binary is signed ad hoc, which Apple
silicon needs to run it at all; the student opens it once through System
Settings > Privacy & Security > Open Anyway.

    python3 tools/package/build.py                     # this machine's system
    python3 tools/package/build.py --toolchain DIR     # Arm toolchain root
    python3 tools/package/build.py --skip-smoke

Needs: godot on PATH (or --godot) with the matching export templates, network
for the first Python download (cached in ~/.cache/picosim-package), and the
Arm GNU Toolchain for this system (found in /Applications on macOS, or give
--toolchain).  It builds for the system it runs on; the other systems are
built by running it there (CI).
"""

import argparse
import glob
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE = os.path.expanduser('~/.cache/picosim-package')

PY_RELEASE = '20261211'
PY_VERSION = '3.12.16'
PY_TRIPLES = {('macos', 'arm64'): 'aarch64-apple-darwin', ('macos', 'x86_64'): 'x86_64-apple-darwin',
              ('windows', 'x86_64'): 'x86_64-pc-windows-msvc', ('linux', 'x86_64'): 'x86_64-unknown-linux-gnu'}
PY_PACKAGES = ['pyelftools', 'capstone', 'pyserial', 'platformdirs']

GODOT_PRESET = {'macos': 'macOS', 'windows': 'Windows Desktop', 'linux': 'Linux'}


def log(msg):
    print(f'[package] {msg}', flush=True)


def run(cmd, **kw):
    log('$ ' + ' '.join(str(c) for c in cmd))
    subprocess.run(cmd, check=True, **kw)


def this_system():
    s = {'darwin': 'macos', 'win32': 'windows'}.get(sys.platform, 'linux')
    m = platform.machine().lower()
    arch = 'arm64' if m in ('arm64', 'aarch64') else 'x86_64'
    return s, arch


EXE = '.exe' if sys.platform == 'win32' else ''


# ── Python ────────────────────────────────────────────────────────────────────

def fetch(url, dest):
    if not os.path.exists(dest):
        log(f'downloading {url}')
        tmp = dest + '.part'
        if shutil.which('curl'):             # the system's certificates (python.org's Python may have none)
            run(['curl', '-fsSL', '-o', tmp, url])
        else:
            urllib.request.urlretrieve(url, tmp)
        os.replace(tmp, dest)
    return dest


def python_tarball(system, arch):
    triple = PY_TRIPLES[(system, arch)]
    name = f'cpython-{PY_VERSION}+{PY_RELEASE}-{triple}-install_only_stripped.tar.gz'
    base = f'https://github.com/astral-sh/python-build-standalone/releases/download/{PY_RELEASE}/'
    os.makedirs(CACHE, exist_ok=True)
    path = fetch(base + name.replace('+', '%2B'), os.path.join(CACHE, name))
    sums = fetch(base + 'SHA256SUMS', os.path.join(CACHE, f'SHA256SUMS-{PY_RELEASE}'))
    want = None
    with open(sums) as f:
        for line in f:
            h, _, n = line.strip().partition('  ')
            if n == name:
                want = h
    got = hashlib.sha256(open(path, 'rb').read()).hexdigest()
    if want != got:
        os.remove(path)
        sys.exit(f'{name}: checksum {got} does not match the release\'s {want}')
    return path


def python_exe(pydir):
    return os.path.join(pydir, 'python.exe') if sys.platform == 'win32' else os.path.join(pydir, 'bin', 'python3')


def install_python(backend, system, arch):
    tb = python_tarball(system, arch)
    with tarfile.open(tb) as t:
        t.extractall(backend, filter='tar')          # makes backend/python
    py = python_exe(os.path.join(backend, 'python'))
    env = dict(os.environ, PYTHONNOUSERSITE='1')
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    run([py, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location',
         *PY_PACKAGES], env=env)
    return py


def strip_python(backend):
    """Not needed to run picosim: pip itself, tests, IDLE, tkinter (no Tk GUI
    is used).  After the core is built, which needs venv + ensurepip."""
    lib = glob.glob(os.path.join(backend, 'python', 'lib', 'python3.*'))
    lib = lib[0] if lib else os.path.join(backend, 'python', 'Lib')
    for sub in ['test', 'idlelib', 'tkinter', 'turtledemo', 'ensurepip', 'lib2to3',
                os.path.join('site-packages', 'pip')] + \
               [os.path.relpath(p, lib) for p in glob.glob(os.path.join(lib, 'site-packages', 'pip-*'))]:
        shutil.rmtree(os.path.join(lib, sub), ignore_errors=True)
    # bin/: keep only the interpreter (pip, idle, 2to3, pydoc, the -config
    # scripts and the packages' console scripts carry this machine's paths)
    for p in glob.glob(os.path.join(backend, 'python', 'bin', '*')):
        if os.path.basename(p) not in ('python', 'python3', 'python3.12') and not os.path.isdir(p):
            os.remove(p)
    # Tcl/Tk (only tkinter uses them)
    for p in glob.glob(os.path.join(backend, 'python', 'lib', 'tcl*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'tk*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'itcl*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'thread*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'libtcl*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'libtk*')) + \
            glob.glob(os.path.join(backend, 'python', 'lib', 'python3.*', 'lib-dynload', '_tkinter*')):
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)


# ── picosim itself ────────────────────────────────────────────────────────────

def _ignore_build(d, names):
    return [n for n in names if n == '__pycache__' or n.endswith(('.so', '.pyd', '.elf', '.uf2', '.o',
                                                                  '.heat-baseline.json'))]


def install_app(backend, py):
    app = os.path.join(backend, 'app')
    shutil.copytree(os.path.join(ROOT, 'picosim'), os.path.join(app, 'picosim'), ignore=_ignore_build)
    os.makedirs(os.path.join(app, 'hwfacts'))
    shutil.copy2(os.path.join(ROOT, 'hwfacts', 'memory_map.json'), os.path.join(app, 'hwfacts'))
    shutil.copytree(os.path.join(ROOT, 'examples'), os.path.join(app, 'examples'), ignore=_ignore_build)
    # the C++ core, for exactly this Python: built in a throwaway venv of it
    with tempfile.TemporaryDirectory() as tmp:
        venv = os.path.join(tmp, 'venv')
        run([py, '-m', 'venv', venv])
        vpy = python_exe(venv) if sys.platform != 'win32' else os.path.join(venv, 'Scripts', 'python.exe')
        run([vpy, '-m', 'pip', 'install', '--disable-pip-version-check', 'pybind11>=2.10', 'setuptools>=61'])
        run([vpy, 'setup.py', 'build_ext', '--build-lib', os.path.join(tmp, 'lib'),
             '--build-temp', os.path.join(tmp, 'tmp')], cwd=ROOT)
        built = glob.glob(os.path.join(tmp, 'lib', 'picosim', '_picosim_core*'))
        if not built:
            sys.exit('the C++ core did not build')
        shutil.copy2(built[0], os.path.join(app, 'picosim'))
    return app


def precompile(backend, py):
    """Bytecode now, so the package never writes into itself (the GUI sets
    PYTHONDONTWRITEBYTECODE; the package may be read-only)."""
    run([py, '-m', 'compileall', '-q', '-j', '0', os.path.join(backend, 'app', 'picosim'),
         os.path.join(backend, 'python')], stdout=subprocess.DEVNULL)


# ── the Arm toolchain, trimmed ────────────────────────────────────────────────

def find_toolchain(given):
    if given:
        return os.path.abspath(given)
    cands = sorted(glob.glob('/Applications/ArmGNUToolchain/*/arm-none-eabi'), reverse=True)
    for pf in (os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles')):
        if pf:
            cands += sorted(glob.glob(os.path.join(pf, 'Arm GNU Toolchain arm-none-eabi', '*')), reverse=True)
    for c in cands:
        if os.path.isfile(os.path.join(c, 'bin', 'arm-none-eabi-gcc' + EXE)):
            return c
    sys.exit('no Arm GNU Toolchain found: give --toolchain (the folder holding bin/arm-none-eabi-gcc)')


def install_toolchain(backend, src):
    """Only what picosim runs: the gcc driver, its C compiler and preprocessor
    (cc1), the assembler and linker, gcc's own headers and libgcc for the
    Cortex-M0+ (v6-m).  No C library, C++, gdb or documentation."""
    dst = os.path.join(backend, 'toolchain')
    ver = os.path.basename(glob.glob(os.path.join(src, 'lib', 'gcc', 'arm-none-eabi', '*'))[0])

    def cp(rel):
        s, d = os.path.join(src, rel), os.path.join(dst, rel)
        if not os.path.exists(s):
            return
        os.makedirs(os.path.dirname(d), exist_ok=True)
        if os.path.isdir(s):
            shutil.copytree(s, d, symlinks=False)
        else:
            shutil.copy2(s, d)

    for t in ['gcc', 'as', 'ld', 'cpp']:
        cp(os.path.join('bin', f'arm-none-eabi-{t}{EXE}'))
    for t in ['as', 'ld']:
        cp(os.path.join('arm-none-eabi', 'bin', t + EXE))
    for t in ['cc1', 'collect2', 'lto-wrapper', 'liblto_plugin.so', 'liblto_plugin.dll']:
        cp(os.path.join('libexec', 'gcc', 'arm-none-eabi', ver, t + (EXE if t in ('cc1', 'collect2', 'lto-wrapper') else '')))
    g = os.path.join('lib', 'gcc', 'arm-none-eabi', ver)
    for rel in ['include', 'include-fixed', 'install-tools']:
        cp(os.path.join(g, rel))
    for f in glob.glob(os.path.join(src, g, '*.a')) + glob.glob(os.path.join(src, g, '*.o')):
        cp(os.path.relpath(f, src))
    for rel in glob.glob(os.path.join(src, g, 'thumb', 'v6-m', '**', '*'), recursive=True):
        if os.path.isfile(rel):
            cp(os.path.relpath(rel, src))
    # Windows: the DLLs next to the tools
    for f in glob.glob(os.path.join(src, 'bin', '*.dll')):
        cp(os.path.relpath(f, src))
    lic = sorted(glob.glob(os.path.join(src, '*.txt')) + glob.glob(os.path.join(src, 'share', 'doc', '**', 'licen*'),
                                                                  recursive=True))
    os.makedirs(os.path.join(dst, 'licenses'), exist_ok=True)
    for f in lic:
        shutil.copy2(f, os.path.join(dst, 'licenses', os.path.basename(f)))
    return dst, ver


# ── checks ────────────────────────────────────────────────────────────────────

def backend_env(backend):
    env = {k: v for k, v in os.environ.items() if not k.startswith('PYTHON')}
    env.update(PYTHONPATH=os.path.join(backend, 'app'), PYTHONNOUSERSITE='1', PYTHONDONTWRITEBYTECODE='1',
               PICOSIM_GCC=os.path.join(backend, 'toolchain', 'bin', 'arm-none-eabi-gcc' + EXE),
               PICOSIM_PACKAGED='1', PATH='/usr/bin:/bin' if os.name != 'nt' else os.environ.get('SystemRoot', ''))
    return env


def smoke_backend(backend, py):
    """Every example builds with the bundled toolchain and runs to its end
    with the bundled Python: an .s one, a .c one, and the grader on all."""
    env = backend_env(backend)
    ex = os.path.join(backend, 'app', 'examples')
    with tempfile.TemporaryDirectory() as tmp:
        env['PICOSIM_BUILD_DIR'] = tmp
        # from a folder of its own: run from the repo, `import picosim` would find the repo's copy
        r = subprocess.run([py, '-c', 'import picosim._picosim_core, capstone, elftools, serial, platformdirs; '
                                      'print("imports ok")'], env=env, capture_output=True, text=True, cwd=tmp)
        if r.returncode:
            sys.exit('smoke: imports failed\n' + r.stderr)
        files = sorted(glob.glob(os.path.join(ex, '*.s')) + glob.glob(os.path.join(ex, 'c', '*.c')))
        bad = []
        for f in files:
            r = subprocess.run([py, '-m', 'picosim.sim', '--check', f], env=env, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=300, cwd=tmp)
            out = r.stdout + r.stderr
            # passing or failing a challenge is fine (they fail as shipped); not building is not
            if 'does not build' in out or 'not found' in out or 'Traceback' in out:
                bad.append((os.path.basename(f), out.strip()[-400:]))
        if bad:
            sys.exit('smoke: examples did not build or run with the package:\n' +
                     '\n'.join(f'  {n}: {o}' for n, o in bad))
        log(f'smoke: {len(files)} examples built and ran with the bundled Python and toolchain')


def smoke_gui(app_exe, user_dir):
    """The exported GUI starts its own bundled backend: a server-port file
    appears in its user data folder and the server answers on it."""
    before = set(glob.glob(os.path.join(user_dir, 'server-port-*.txt')))
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PYTHON', 'PICOSIM'))}
    env['PATH'] = '/usr/bin:/bin' if os.name != 'nt' else os.environ.get('SystemRoot', '')
    p = subprocess.Popen([app_exe, '--headless'], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        port = None
        for _ in range(200):
            time.sleep(0.1)
            new = set(glob.glob(os.path.join(user_dir, 'server-port-*.txt'))) - before
            for f in new:
                try:
                    txt = open(f).read().strip()
                except OSError:
                    continue
                if txt.isdigit():
                    port = int(txt)
            if port:
                break
        if not port:
            out = p.stdout.read1(20000).decode(errors='replace') if p.poll() is not None else ''
            sys.exit('smoke: the exported GUI did not start its bundled backend\n' + out)
        import socket
        socket.create_connection(('127.0.0.1', port), timeout=5).close()
        log(f'smoke: the exported GUI started its bundled backend (port {port})')
    finally:
        p.kill()
        p.wait()


# ── the GUI and the archive ───────────────────────────────────────────────────

def export_gui(godot, system, arch, out_dir):
    target = {'macos': os.path.join(out_dir, 'picosim.app'), 'windows': os.path.join(out_dir, 'picosim.exe'),
              'linux': os.path.join(out_dir, 'picosim.x86_64')}[system]
    # from a copy: the export imports the project, which writes .godot/ and .uid files
    with tempfile.TemporaryDirectory() as tmp:
        gui = os.path.join(tmp, 'gui')
        shutil.copytree(os.path.join(ROOT, 'gui'), gui, ignore=shutil.ignore_patterns('.godot'))
        r = subprocess.run([godot, '--headless', '--path', gui, '--export-release', GODOT_PRESET[system], target],
                           capture_output=True, text=True)
        if r.returncode or not os.path.exists(target) or 'ERROR' in r.stdout + r.stderr:
            errs = [l for l in (r.stdout + r.stderr).splitlines() if 'ERROR' in l or 'error' in l.lower()]
            sys.exit('the Godot export failed (are the export templates installed?)\n' + '\n'.join(errs[-10:]))
    if system == 'macos':
        # Godot's macOS template is universal; the backend is built for one architecture
        exe = os.path.join(target, 'Contents', 'MacOS', 'picosim')
        run(['lipo', exe, '-thin', arch, '-output', exe + '.thin'])
        os.replace(exe + '.thin', exe)
    return target


def macho_files(top):
    out = []
    for d, _, files in os.walk(top):
        for n in files:
            p = os.path.join(d, n)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            with open(p, 'rb') as f:
                head = f.read(4)
            if head in (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xfe\xed\xfa\xcf'):
                out.append(p)
    return out


def sign_macos(app):
    """Ad hoc, inside out: every nested Mach-O, then the app."""
    files = macho_files(os.path.join(app, 'Contents', 'Resources'))
    log(f'signing {len(files)} nested binaries ad hoc')
    for i in range(0, len(files), 200):
        run(['codesign', '--force', '--sign', '-', '--timestamp=none', *files[i:i + 200]],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(['codesign', '--force', '--sign', '-', '--timestamp=none', app])
    run(['codesign', '--verify', '--deep', '--strict', app])


def third_party(backend, tc_ver):
    with open(os.path.join(backend, 'THIRD-PARTY.txt'), 'w') as f:
        f.write(f"""picosim is free software under the GNU General Public License v3 or later (LICENSE).
This package also contains, unchanged:

* CPython {PY_VERSION} (python-build-standalone release {PY_RELEASE}), Python Software
  Foundation License: python/ ... lib/python3.12/LICENSE.txt
  Source: https://github.com/astral-sh/python-build-standalone and https://www.python.org/
* pyelftools (public domain), capstone (BSD), pyserial (BSD), platformdirs (MIT):
  python/.../site-packages, each with its licence.
* Arm GNU Toolchain {tc_ver} (arm-none-eabi), a part of it: GCC, GNU Binutils.
  GNU General Public License v3; licences in toolchain/licenses/.
  Written offer: the complete corresponding source code of this toolchain is the
  source release of the same version at
  https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads
  and the picosim maintainers will provide a copy on request for three years
  from the date of this package.
* Godot Engine 4.7 (MIT): the picosim program itself.
""")


def archive(system, arch, out_dir, target):
    name = f'picosim-{system}-{arch}'
    if system == 'macos':
        z = os.path.join(out_dir, name + '.zip')
        run(['ditto', '-c', '-k', '--sequesterRsrc', '--keepParent', target, z])  # keeps +x and signatures
    elif system == 'windows':
        z = shutil.make_archive(os.path.join(out_dir, name), 'zip', os.path.dirname(target), name)
    else:
        z = shutil.make_archive(os.path.join(out_dir, name), 'gztar', os.path.dirname(target), name)
    return z


def du(path):
    total = 0
    for d, _, files in os.walk(path):
        for n in files:
            p = os.path.join(d, n)
            if not os.path.islink(p):
                total += os.path.getsize(p)
    return total


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--godot', default=shutil.which('godot') or shutil.which('godot4'))
    ap.add_argument('--toolchain', help='Arm GNU Toolchain root (holds bin/arm-none-eabi-gcc)')
    ap.add_argument('--out', default=os.path.join(ROOT, 'dist'))
    ap.add_argument('--skip-smoke', action='store_true')
    a = ap.parse_args()
    system, arch = this_system()
    if (system, arch) not in PY_TRIPLES:
        sys.exit(f'no package for {system}-{arch}')
    if not a.godot:
        sys.exit('godot is not on PATH: give --godot')
    tc = find_toolchain(a.toolchain)
    os.makedirs(a.out, exist_ok=True)
    stage = os.path.join(a.out, f'picosim-{system}-{arch}')
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)

    target = export_gui(a.godot, system, arch, stage)
    backend = os.path.join(target, 'Contents', 'Resources', 'backend') if system == 'macos' \
        else os.path.join(stage, 'backend')
    os.makedirs(backend)
    py = install_python(backend, system, arch)
    install_app(backend, py)
    strip_python(backend)
    precompile(backend, py)
    _, tc_ver = install_toolchain(backend, tc)
    third_party(backend, tc_ver)
    shutil.copy2(os.path.join(ROOT, 'LICENSE'), os.path.join(backend, 'LICENSE'))
    if system == 'macos':
        sign_macos(target)
    if not a.skip_smoke:
        smoke_backend(backend, py)
        if system == 'macos':
            user_dir = os.path.expanduser('~/Library/Application Support/Godot/app_userdata/picosim')
            smoke_gui(os.path.join(target, 'Contents', 'MacOS', 'picosim'), user_dir)
    z = archive(system, arch, a.out, target if system == 'macos' else stage)
    sizes = {'unpacked_mb': round(du(target if system == 'macos' else stage) / 1e6),
             'download_mb': round(os.path.getsize(z) / 1e6),
             'backend_mb': {k: round(du(os.path.join(backend, k)) / 1e6) for k in ('python', 'app', 'toolchain')}}
    log(f'{os.path.relpath(z, ROOT)}: {json.dumps(sizes)}')


if __name__ == '__main__':
    main()
