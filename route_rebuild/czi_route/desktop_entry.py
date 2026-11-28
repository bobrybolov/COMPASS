"""Register a COMPASS installation with the Ubuntu application launcher."""

from __future__ import annotations

from argparse import ArgumentParser, ArgumentTypeError
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from . import __version__


PRODUCT_NAME = "Confocal COMPASS"
DESKTOP_ID = "org.confocalcompass.COMPASS"
BRAND_DIR = Path(__file__).resolve().parent / "assets" / "brand"
DESKTOP_ICON = BRAND_DIR / "icon-256.png"


def desktop_id(value):
    if len(value) > 160 or not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]*){2,}", value
    ):
        raise ArgumentTypeError("Expected a desktop ID such as org.confocalcompass.COMPASS")
    return value


def _value(text):
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ValueError("A desktop entry path contains a control character")
    return text.replace("\\", "\\\\")


def _exec_path(path):
    # Exec quoting follows desktop-entry value unescaping, then argument parsing.
    path = str(path).replace("%", "%%")
    quoted = '"' + re.sub(r'["\\$`]', lambda match: "\\" + match[0], path) + '"'
    return _value(quoted)


def entry_text(launcher, identity):
    launcher = Path(launcher)
    identity = desktop_id(identity)
    if not launcher.is_absolute() or not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise ValueError("Specify the absolute path of an installed, executable COMPASS launcher")
    if not DESKTOP_ICON.is_file():
        raise ValueError(f"Missing COMPASS icon: {DESKTOP_ICON}")
    return "\n".join((
        "[Desktop Entry]",
        "Type=Application",
        f"Name={PRODUCT_NAME} {__version__}",
        "Comment=Confocal imaging, annotation and analysis",
        "Comment[ru]=Конфокальные изображения, разметка и анализ",
        f"Exec={_exec_path(launcher)} --desktop-id {identity}",
        f"Icon={_value(str(DESKTOP_ICON))}",
        f"StartupWMClass={identity}",
        "StartupNotify=true",
        "Terminal=false",
        "Categories=Science;",
        "",
    ))


def install_entry(launcher, identity=DESKTOP_ID, *, shortcut_dir=None):
    """Install the menu entry and, when requested, a copy for the desktop."""
    text = entry_text(launcher, identity)
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    entries = [(data / "applications" / f"{identity}.desktop", 0o644)]
    if shortcut_dir is not None:
        shortcut = Path(shortcut_dir) / f"{identity}.desktop"
        if shortcut != entries[0][0]:
            entries.append((shortcut, 0o755))
    for path, mode in entries:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as file:
            pending = Path(file.name)
            try:
                file.write(text)
                file.flush()
                os.fchmod(file.fileno(), mode)
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)
    return [path for path, _ in entries]


def main(argv=None):
    parser = ArgumentParser(description="Register an installed COMPASS build in Ubuntu")
    parser.add_argument("launcher", type=Path, help="absolute path to the installed COMPASS launcher")
    parser.add_argument("--desktop-id", type=desktop_id, default=DESKTOP_ID)
    parser.add_argument("--shortcut-dir", type=Path, help="directory for an optional desktop shortcut")
    args = parser.parse_args(argv)
    try:
        for path in install_entry(args.launcher, args.desktop_id, shortcut_dir=args.shortcut_dir):
            print(path)
    except (OSError, ValueError) as error:
        parser.error(str(error))
