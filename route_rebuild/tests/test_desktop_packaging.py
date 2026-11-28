"""Check a source-only sdist without inherited .qm files or a package index."""

from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest


def test_source_archive_builds_loadable_catalogs_without_changing_checkout(tmp_path):
    QTranslator = pytest.importorskip("PySide6.QtCore").QTranslator
    checkout = Path(__file__).resolve().parents[1]
    source = tmp_path / "source"
    catalogs = source / "czi_route" / "translations"
    catalogs.mkdir(parents=True)
    (source / "tools").mkdir()
    for name in ("pyproject.toml", "MANIFEST.in", "compass_build_backend.py", "tools/build_ui_catalogs.py"):
        shutil.copyfile(checkout / name, source / name)
    (catalogs.parent / "__init__.py").write_text('def label(ui):\n    return ui("Готово")\n', encoding="utf-8")
    translations = {"ru": "Всё готово", "en": "Ready"}
    for language, label in translations.items():
        (catalogs / f"compass_{language}.ts").write_text(
            f'<TS version="2.1" language="{language}"><context><name>CompassInterface</name>'
            f'<message><source>Готово</source><translation>{label}</translation></message></context></TS>',
            encoding="utf-8",
        )
    dist = tmp_path / "dist"
    dist.mkdir()
    subprocess.run(
        [sys.executable, "-c", "from compass_build_backend import build_sdist; import sys; build_sdist(sys.argv[1])", str(dist)],
        cwd=source, check=True,
    )
    archive, = dist.glob("*.tar.gz")
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-index", "--no-build-isolation", "--no-deps",
         "--no-cache-dir", "--wheel-dir", str(dist), str(archive)],
        cwd=tmp_path, check=True,
    )
    wheel, = dist.glob("*.whl")
    with zipfile.ZipFile(wheel) as package:
        for language, label in translations.items():
            path = package.extract(f"czi_route/translations/compass_{language}.qm", tmp_path / "installed")
            translator = QTranslator()
            assert translator.load(path) and translator.language() == language
            assert translator.translate("CompassInterface", "Готово") == label
    assert not list(catalogs.glob("*.qm"))
