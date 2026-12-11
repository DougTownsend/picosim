"""
Build the picosim C++ extension (_picosim_core) using pybind11.
Invoked automatically by `pip install .` via setuptools.
"""
from setuptools import setup
from pybind11.setup_helpers import Pybind11Extension, build_ext

import sys
import sysconfig

# MSVC takes /O2 (and /std:c++17 from cxx_std); other compilers take -O3.
msvc = sys.platform == "win32" and "mingw" not in sysconfig.get_platform()
flags = ["/O2", "/DNDEBUG"] if msvc else ["-O3", "-DNDEBUG"]

ext = Pybind11Extension(
    "picosim._picosim_core",
    sources=["picosim/picosim_core.cpp"],
    cxx_std=17,
    extra_compile_args=flags,
)

setup(
    ext_modules=[ext],
    cmdclass={"build_ext": build_ext},
)
