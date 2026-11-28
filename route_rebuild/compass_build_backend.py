"""Build complete desktop wheels from both release trees and source-only checkouts."""

from pathlib import Path
import subprocess
import sys

from setuptools import build_meta
from setuptools.command.build_py import build_py


ROOT = Path(__file__).resolve().parent
CATALOGS = ROOT / "czi_route" / "translations"


def missing_catalogs():
    return any(not (CATALOGS / f"compass_{lang}.qm").is_file() for lang in ("ru", "en"))


def catalog_requirements(requirements):
    if missing_catalogs():
        return [*requirements, "PySide6-Essentials>=6.8,<7"]
    return requirements


def get_requires_for_build_wheel(config_settings=None):
    return catalog_requirements(build_meta.get_requires_for_build_wheel(config_settings))


def get_requires_for_build_editable(config_settings=None):
    return catalog_requirements(build_meta.get_requires_for_build_editable(config_settings))


class BuildPy(build_py):
    def run(self):
        super().run()
        if missing_catalogs():
            target = CATALOGS if self.editable_mode else Path(self.build_lib).resolve() / "czi_route" / "translations"
            subprocess.run(
                [sys.executable, str(ROOT / "tools" / "build_ui_catalogs.py"), "--output-dir", str(target)],
                check=True,
            )


build_wheel = build_meta.build_wheel
build_editable = build_meta.build_editable
build_sdist = build_meta.build_sdist
get_requires_for_build_sdist = build_meta.get_requires_for_build_sdist
prepare_metadata_for_build_editable = build_meta.prepare_metadata_for_build_editable
prepare_metadata_for_build_wheel = build_meta.prepare_metadata_for_build_wheel
