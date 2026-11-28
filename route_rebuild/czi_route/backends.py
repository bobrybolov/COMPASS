"""Adapters for separately installed, pinned third-party author kernels."""
from __future__ import annotations

import ctypes
import importlib.util
import json
import sys
import types
from pathlib import Path

import numpy as np

from .core import RouteError, file_hash

SPIT_COMMIT = "622e8875923c89429f6ece8d28d223c1df69ee07"
MCLAHE_COMMIT = "de1539df31705e28deb7011b42ca242947483ac7"
MCLAHE_CORE_SHA = "5a5a9cb776946034353b885a1e199293fe6af3ab90bf5010cfb5faf154ce461b"
MCLAHE_UTILS_SHA = "74c82310c36363e2b64b9c2ba62a5cfaf1e0d91a2d9b504e09c041a4860764d3"


class AuthorBackends:
    def __init__(self, directory: Path):
        self.directory = Path(directory).expanduser()
        self._manifest = None
        self._library = None
        self._mclahe = None

    def _read_manifest(self):
        path = self.directory / "manifest.json"
        if not path.is_file():
            raise RouteError("AUTHOR_KERNELS_NOT_INSTALLED", "Установите закреплённые авторские ядра подготовки в настройках.")
        manifest = json.loads(path.read_text())
        if manifest.get("schema") != "czi-route.author-backends/1":
            raise RouteError("AUTHOR_KERNEL_MANIFEST_INVALID", "Не поддерживается манифест авторских ядер.")
        for relative, expected in manifest["files"].items():
            path = (self.directory / relative).resolve()
            if not path.is_relative_to(self.directory.resolve()) or file_hash(path) != expected:
                raise RouteError("AUTHOR_KERNEL_CHANGED", "Изменился закреплённый авторский backend.", path=relative)
        self._manifest = manifest
        return manifest

    def identity(self, name):
        manifest = self._manifest or self._read_manifest()
        return {"name": name, "upstream_commit": manifest["upstream_commits"][name],
                "files": manifest["files"], "build": manifest.get("build")}

    def mclahe(self, image, kernel, bins, clip):
        if self._mclahe is None:
            manifest = self._read_manifest()
            if manifest["upstream_commits"].get("mclahe") != MCLAHE_COMMIT:
                raise RouteError("MCLAHE_VERSION_MISMATCH", "Нужна закреплённая авторская редакция MCLAHE.")
            if file_hash(self.directory / "mclahe/core.py") != MCLAHE_CORE_SHA or file_hash(self.directory / "mclahe/utils.py") != MCLAHE_UTILS_SHA:
                raise RouteError("MCLAHE_SOURCE_MISMATCH", "Авторские исходники MCLAHE не совпадают с pin.")
            package_name = "_czi_route_pinned_mclahe"
            package = types.ModuleType(package_name)
            package.__path__ = [str(self.directory / "mclahe")]
            sys.modules[package_name] = package
            for module in ("utils", "core"):
                spec = importlib.util.spec_from_file_location(package_name + "." + module, self.directory / f"mclahe/{module}.py")
                loaded = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = loaded
                spec.loader.exec_module(loaded)
            self._mclahe = sys.modules[package_name + ".core"].mclahe
        measured = {}
        previous_profile = sys.getprofile()
        def observe(frame, event, value):
            if previous_profile is not None:
                previous_profile(frame, event, value)
            if event == "return" and frame.f_code is self._mclahe.__code__:
                for key in ("x_min", "x_max", "res_min", "res_max"):
                    if key in frame.f_locals:
                        measured[key] = float(frame.f_locals[key])
        try:
            sys.setprofile(observe)
            result = self._mclahe(image, kernel_size=kernel, n_bins=bins,
                                  clip_limit=clip, adaptive_hist_range=False)
        finally:
            sys.setprofile(previous_profile)
        if set(measured) != {"x_min", "x_max", "res_min", "res_max"}:
            raise RouteError("MCLAHE_DIAGNOSTICS_MISSING", "Авторское ядро не подтвердило фактические extrema до crop.")
        self.mclahe_diagnostics = measured
        return np.asarray(result)

    def spitfire(self, image, regularization, weighting, iterations):
        if self._library is None:
            manifest = self._read_manifest()
            if manifest["upstream_commits"].get("spitfire") != SPIT_COMMIT:
                raise RouteError("SPITFIR_VERSION_MISMATCH", "Нужна закреплённая авторская редакция SPITFIR.")
            library_path = self.directory / (manifest.get("library") or "missing")
            if not library_path.is_file():
                raise RouteError("SPITFIR_NOT_BUILT", "Авторский SPITFIR не собран для этой платформы.")
            self._library = ctypes.CDLL(str(library_path))
            pointer = ctypes.POINTER(ctypes.c_float)
            self._library.czi_route_spitfire.argtypes = [pointer, pointer, ctypes.c_uint, ctypes.c_uint,
                                                       ctypes.c_float, ctypes.c_float, ctypes.c_uint]
            self._library.czi_route_spitfire.restype = ctypes.c_int
        source = np.ascontiguousarray(image, dtype=np.float32)
        if source.ndim != 2 or not np.isfinite(source).all() or source.min() < 0 or source.max() > 1:
            raise RouteError("SPITFIR_NORMALIZATION_INVALID", "SPITFIR получает конечный нормированный YX вход [0,1].")
        result = np.empty_like(source)
        pointer = ctypes.POINTER(ctypes.c_float)
        code = self._library.czi_route_spitfire(source.ctypes.data_as(pointer), result.ctypes.data_as(pointer),
                                               source.shape[0], source.shape[1], regularization, weighting, iterations)
        if code:
            raise RouteError("SPITFIR_BACKEND_FAILURE", "Авторский SPITFIR завершился ошибкой.", backend_status=code)
        return result
