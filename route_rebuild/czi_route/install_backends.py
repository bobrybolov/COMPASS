"""Install original author dependencies, without previous project wrappers.

The downloaded third-party sources remain outside the Git implementation. A
new small C ABI bridge is compiled against the pinned original SPITFIR kernel.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import urllib.request
from pathlib import Path

from .backends import SPIT_COMMIT, MCLAHE_COMMIT, MCLAHE_CORE_SHA, MCLAHE_UTILS_SHA
from .core import RouteError, atomic_bytes, atomic_json, file_hash


BRIDGE = r'''
#include "spitfire2d.h"
#include "SObservable.h"
#include <exception>
extern "C" int czi_route_spitfire(float* input, float* output,
    unsigned int rows, unsigned int columns, float regularization,
    float weighting, unsigned int iterations) {
  try {
    SObservable progress;
    SImg::spitfire2d_hv(input, rows, columns, output, regularization,
                      weighting, iterations, false, &progress);
    return 0;
  } catch (const std::exception&) { return 1; }
    catch (...) { return 2; }
}
'''


def _download(url: str, path: Path, expected=None):
    request = urllib.request.Request(url, headers={"User-Agent": "czi-route-independent-build"})
    data = urllib.request.urlopen(request, timeout=40).read(8 * 1024 * 1024)
    digest = hashlib.sha256(data).hexdigest()
    if expected is not None and digest != expected:
        raise RouteError("UPSTREAM_HASH_MISMATCH", "Изменился закреплённый upstream файл.", url=url)
    atomic_bytes(path, data)


def install(directory: Path, *, build_spitfire=True) -> dict:
    directory = Path(directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    mc = f"https://raw.githubusercontent.com/VincentStimper/mclahe/{MCLAHE_COMMIT}/mclahe/"
    _download(mc + "core.py", directory / "mclahe/core.py", MCLAHE_CORE_SHA)
    _download(mc + "utils.py", directory / "mclahe/utils.py", MCLAHE_UTILS_SHA)
    library = None
    build = {"platform": platform.platform(), "spitfire_requested": build_spitfire}
    if build_spitfire:
        compiler = shutil.which("g++") or shutil.which("c++")
        if not compiler:
            raise RouteError("CPP_COMPILER_MISSING", "Для закреплённого SPITFIR нужен C++ компилятор.")
        source = directory / "simglib"
        upstream = f"https://raw.githubusercontent.com/sylvainprigent/simglib/{SPIT_COMMIT}/"
        files = ["src/sdenoise/spitfire2d.cpp", "src/sdenoise/spitfire2d.h",
                 "src/score/SObservable.cpp", "src/score/SObservable.h",
                 "src/score/SObserver.cpp", "src/score/SObserver.h",
                 "src/score/SObserverConsole.cpp", "src/score/SObserverConsole.h", "src/score/SException.h",
                 "src/score/SMath.cpp", "src/score/SMath.h"]
        for relative in files:
            expected = "e2f5238b3c52c5725305a6fe7f54350e78f005b45302be75ac6692526cf5bcd3" if relative.endswith("spitfire2d.cpp") else None
            _download(upstream + relative, source / relative, expected)
        # These two generated include headers have no numerical behavior.
        atomic_bytes(source / "include/scoreExport.h", b"#pragma once\n#define SCORE_EXPORT\n")
        atomic_bytes(source / "include/score", b'#include "SException.h"\n#include "SObserverConsole.h"\n#include "SObservable.h"\n#include "SMath.h"\n')
        bridge = directory / "bridge.cpp"
        atomic_bytes(bridge, BRIDGE.encode())
        suffix = ".dylib" if platform.system() == "Darwin" else ".so"
        library = "libczi_route_spitfire" + suffix
        command = [compiler, "-std=c++11", "-O2", "-fPIC", "-shared", "-fopenmp",
                   "-I" + str(source / "src"),
                   "-I" + str(source / "include"), "-I" + str(source / "src/score"),
                   "-I" + str(source / "src/sdenoise"), str(bridge),
                   str(source / "src/sdenoise/spitfire2d.cpp"), str(source / "src/score/SObservable.cpp"),
                   str(source / "src/score/SObserver.cpp"), str(source / "src/score/SObserverConsole.cpp"),
                   str(source / "src/score/SMath.cpp"),
                   "-o", str(directory / library)]
        result = subprocess.run(command, text=True, capture_output=True, timeout=120,
                                env=dict(os.environ, OMP_NUM_THREADS="1"))
        build.update(command=command, returncode=result.returncode,
                     stdout=result.stdout[-12000:], stderr=result.stderr[-12000:])
        if result.returncode:
            atomic_json(directory / "BUILD_FAILURE.json", build)
            raise RouteError("SPITFIR_BUILD_FAILED", "Не удалось собрать авторский SPITFIR; подробности сохранены.", stderr=result.stderr[-2000:])
    output = {"schema": "czi-route.author-backends/1",
              "upstream_commits": {"spitfire": SPIT_COMMIT, "mclahe": MCLAHE_COMMIT},
              "library": library, "build": build,
              "files": {str(p.relative_to(directory)): file_hash(p) for p in sorted(directory.rglob("*"))
                        if p.is_file() and p.name not in {"manifest.json", "BUILD_FAILURE.json"} and "__pycache__" not in p.parts}}
    atomic_json(directory / "manifest.json", output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--mclahe-only", action="store_true")
    arguments = parser.parse_args()
    install(arguments.directory, build_spitfire=not arguments.mclahe_only)
