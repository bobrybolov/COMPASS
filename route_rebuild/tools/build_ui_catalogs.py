"""Validate and compile the shipping Qt catalogs with the current PySide6 tools."""

from argparse import ArgumentParser
import ast
from collections import Counter
from pathlib import Path
import re
from stat import S_IMODE
import subprocess
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


ROUTE = Path(__file__).resolve().parents[1]
CATALOGS = ROUTE / "czi_route" / "translations"
SOURCE_ROOT = ROUTE / "czi_route"
CONTEXT = "CompassInterface"
CYRILLIC = re.compile(r"[\u0400-\u04ff]")
PLURALS = {"ru": 3, "en": 2}
FIELDS = re.compile(
    r"(?<!\{)\{(?:\w+)(?:![rsa])?(?::(?:[^{}]|\{[^{}]+\})*)?\}(?!\})"
    r"|%(?:\([^)]+\))?[0-9.*+-]*[sdfigGaAeExXopvn%]"
)

UNIT_NAMES = {
    "мкм": "µm", "мкм²": "µm²", "мкм³": "µm³", "мкм⁻³": "µm⁻³",
    "мкм^2": "µm²", "мкм^3": "µm³",
    "мм": "mm", "мм²": "mm²", "мм³": "mm³", "мм⁻³": "mm⁻³",
    "мм^2": "mm²", "мм^3": "mm³",
    "ГиБ": "GiB", "МиБ": "MiB", "пикс.": "px", "пикс": "px", "п.п.": "pp",
}
UNIT_WORDS = set(UNIT_NAMES) | set(UNIT_NAMES.values())
UNITS = re.compile(r"(?<![A-Za-zА-Яа-яЁё])(?:"
                   + "|".join(re.escape(unit) for unit in sorted(UNIT_WORDS, key=lambda value: (-len(value), value)))
                   + r")(?![A-Za-zА-Яа-яЁё])")


def localized_units(text):
    return Counter(UNIT_NAMES.get(unit, unit) for unit in UNITS.findall(text))


VISIBLE_CALLS = {
    "QLabel", "QPushButton", "QCheckBox", "QGroupBox", "QTableWidgetItem", "QListWidgetItem",
    "setText", "setWindowTitle", "setToolTip", "setPlaceholderText", "setHorizontalHeaderLabels",
    "setVerticalHeaderLabels", "setLabelText", "setFormat", "addTab", "addItem", "setTitle",
    "setSubTitle", "warning", "critical", "question", "information", "_action", "button", "getText",
    "setHtml", "setPlainText", "appendPlainText", "setInformativeText", "setDetailedText",
    "setAccessibleName", "setAccessibleDescription", "getOpenFileName", "getSaveFileName",
    "getOpenFileNames", "getExistingDirectory", "QRadioButton", "QToolButton", "QAction",
    "setHeaderLabels", "addItems", "setItemText", "setTabText", "setTabToolTip", "setPrefix",
    "setSuffix", "setSpecialValueText", "getItem", "getInt", "getDouble", "setButtonText",
    "setStatusTip", "setWhatsThis", "about", "showMessage",
}


def untranslated_literals(expression):
    if isinstance(expression, ast.Constant):
        if isinstance(expression.value, str) and CYRILLIC.search(expression.value):
            yield expression.value
    elif isinstance(expression, (ast.List, ast.Tuple)):
        for item in expression.elts:
            yield from untranslated_literals(item)
    elif isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.Add):
        yield from untranslated_literals(expression.left)
        yield from untranslated_literals(expression.right)
    elif isinstance(expression, ast.IfExp):
        yield from untranslated_literals(expression.body)
        yield from untranslated_literals(expression.orelse)
    elif isinstance(expression, ast.JoinedStr):
        for item in expression.values:
            yield from untranslated_literals(item)
    elif isinstance(expression, ast.FormattedValue):
        yield from untranslated_literals(expression.value)


def interface_sources(root=SOURCE_ROOT):
    """Collect authored UI literals and the source of structured diagnostics."""
    sources = set()
    for path in sorted(root.rglob("*.py")):
        content = path.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(path))
        check_visible = "from .qt_text import" in content and path.name != "ui_language.py"
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            name = getattr(function, "id", getattr(function, "attr", None))
            if check_visible and (name in VISIBLE_CALLS or name == "ui"):
                arguments = node.args[1:] if name == "ui" else node.args
                missing = [value for arg in arguments for value in untranslated_literals(arg)]
                if missing:
                    raise ValueError(f"{path.name}:{node.lineno}: unmarked UI text: {missing}")
            position = {"ui": 0, "RouteError": 1, "RemoteError": 1, "require": 2}.get(name)
            if position is None or len(node.args) <= position:
                continue
            argument = node.args[position]
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str) and CYRILLIC.search(argument.value):
                sources.add(argument.value)
    return sources


def read_catalog(path):
    root = ET.parse(path).getroot()
    entries = {}
    for context in root.findall("context"):
        for message in context.findall("message"):
            key = (context.findtext("name"), message.findtext("source"), message.findtext("comment"))
            if key in entries:
                raise ValueError(f"Duplicate Qt message: {key}")
            entries[key] = message
    return root.get("language"), entries


def validate(language, entries, source):
    if entries.keys() != source.keys():
        difference = entries.keys() ^ source.keys()
        sample = sorted(difference, key=repr)[:12]
        raise ValueError(f"{language}: {len(difference)} catalog differences, first entries: {sample}")
    for key, message in entries.items():
        translation = message.find("translation")
        text = key[1]
        if translation is None or translation.get("type"):
            raise ValueError(f"{language}: unfinished message: {key}")
        plural = source[key].get("numerus") == "yes"
        if (message.get("numerus") == "yes") != plural:
            raise ValueError(f"{language}: incompatible numerus attribute: {key}")
        forms = [part.text for part in translation] if plural else [translation.text]
        if len(forms) != (PLURALS[language] if plural else 1):
            raise ValueError(f"{language}: invalid plural forms: {key}")
        expected = Counter(FIELDS.findall(text))
        if any(not part or Counter(FIELDS.findall(part)) != expected for part in forms):
            raise ValueError(f"{language}: empty translation or altered placeholders: {key}")
        if language == "en" and any(CYRILLIC.search(part) for part in forms):
            raise ValueError(f"{language}: Cyrillic text in an English translation: {key}")
        if language == "en" and any(localized_units(text) - localized_units(part) for part in forms):
            raise ValueError(f"{language}: a physical or storage unit was lost: {key}")


def publish_catalog(compiled, destination):
    """Replace a packaged catalog without truncating Qt's live memory mapping."""
    if destination.is_file():
        if destination.read_bytes() == compiled.read_bytes():
            return
        mode = S_IMODE(destination.stat().st_mode)
    else:
        mode = 0o644
    compiled.chmod(mode)
    compiled.replace(destination)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare with the packaged .qm files")
    parser.add_argument("--output-dir", type=Path, default=CATALOGS, help="Directory for compiled .qm files")
    args = parser.parse_args()
    destination_dir = args.output_dir.resolve()
    if not args.check:
        destination_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".compass-translations-", dir=None if args.check else destination_dir) as temporary:
        work = Path(temporary)
        extracted = work / "source.ts"
        subprocess.run(
            ["pyside6-lupdate", *(str(path) for path in sorted(SOURCE_ROOT.rglob("*.py"))),
             "-locations", "none", "-no-obsolete", "-source-language", "ru", "-target-language", "en",
             "-ts", str(extracted)],
            check=True, cwd=ROUTE,
        )
        _, source = read_catalog(extracted)
        for message in interface_sources():
            source[CONTEXT, message, None] = ET.Element("message")
        for language in PLURALS:
            catalog = CATALOGS / f"compass_{language}.ts"
            actual, entries = read_catalog(catalog)
            if actual != language:
                raise ValueError(f"Unexpected Qt catalog language: {actual}")
            validate(language, entries, source)
            compiled = work / catalog.with_suffix(".qm").name
            options = ["-nounfinished"]
            if language == "ru":
                options.append("-removeidentical")
            subprocess.run(["pyside6-lrelease", *options, str(catalog), "-qm", str(compiled)], check=True)
            destination = destination_dir / compiled.name
            if args.check:
                if not destination.is_file() or destination.read_bytes() != compiled.read_bytes():
                    raise ValueError(f"Packaged catalog differs from lrelease output: {destination}")
        if not args.check:
            for language in PLURALS:
                compiled = work / f"compass_{language}.qm"
                publish_catalog(compiled, destination_dir / compiled.name)
        print(f"Checked {len(source)} source messages in Russian and English.")


if __name__ == "__main__":
    main()
