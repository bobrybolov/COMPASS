"""Private in-memory S02 selection draft. No reader, source handle or wire command."""
from dataclasses import dataclass
from pathlib import PurePosixPath

KINDS = ("FILES", "FOLDER", "REGISTRY")
MAX_SELECTIONS = 2000
RULE_REFERENCE = "CZI63X-META-001/v1.0 — filename-only rule"


@dataclass(frozen=True)
class SelectionRow:
    original_path: str
    state: str
    reason: str


@dataclass(frozen=True)
class ImportSelectionDraft:
    kind: str
    rows: tuple[SelectionRow, ...]
    error: str | None = None

    @classmethod
    def build(cls, kind, paths):
        if kind not in KINDS:
            raise ValueError("Unsupported import selection kind.")
        if not isinstance(paths, (list, tuple)) or any(not isinstance(p, str) for p in paths):
            raise ValueError("Selection must preserve literal path strings.")
        if len(paths) > MAX_SELECTIONS:
            return cls(kind, (), "DRAFT_LIMIT_EXCEEDED: не более 2000 путей; список не усечён и не принят.")
        if kind != "FILES" and len(paths) > 1:
            return cls(kind, (), "ONE_ROOT_REQUIRED: выберите одну папку или один реестр.")
        rows, seen = [], set()
        for path in paths:
            if not path.startswith("/") or any(ord(c) < 32 or ord(c) == 127 for c in path):
                rows.append(SelectionRow(path, "INVALID_DECLARED_PATH",
                    "Нужен абсолютный Ubuntu path без управляющих символов; путь не исправлен автоматически."))
                continue
            if path in seen:
                rows.append(SelectionRow(path, "DUPLICATE_EXACT_PATH",
                    "Повтор точной строки; symlink/inode/bytes identity не проверены."))
                continue
            seen.add(path)
            if kind == "FOLDER":
                rows.append(SelectionRow(path, "ENUMERATION_NOT_RUN",
                    "Содержимое папки неизвестно; подходящие/исключённые CZI ещё не перечислены."))
                continue
            if kind == "REGISTRY":
                rows.append(SelectionRow(path, "REGISTRY_PARSE_NOT_RUN",
                    "Формат и содержимое реестра не прочитаны; source handles не выданы."))
                continue
            name = PurePosixPath(path).name
            if name.startswith("._"):
                state, reason = "EXCLUDED_APPLEDOUBLE", "Имя начинается с ._; исключение по правилу."
            elif not name.casefold().endswith(".czi"):
                state, reason = "EXCLUDED_EXTENSION", "Имя не имеет расширения .czi без учёта регистра."
            elif "63x" not in name.casefold():
                state, reason = "EXCLUDED_MAGNIFICATION_NAME", "В имени файла нет 63x без учёта регистра."
            else:
                state, reason = "FILENAME_CANDIDATE", "Только правило имени выполнено; existence/readability/CZI validity не проверены."
            rows.append(SelectionRow(path, state, reason))
        return cls(kind, tuple(rows))
