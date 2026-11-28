"""Shared value contracts; this package has no previous COMPASS imports."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from pathlib import Path
from threading import Event
from typing import Any

TARGETS = ("488_soma", "647_soma", "DAPI_nucleus")
MODEL_SHA256 = "0f1cc3f7ecdd8a037a57c6c48d9d8921391be4cbce3fa9f13c3e3a2e1253c667"


class RouteError(Exception):
    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code, self.details = code, details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": str(self), "details": self.details}


class Cancelled(RouteError):
    def __init__(self):
        super().__init__("CANCELLED", "Операция отменена; завершённые результаты сохранены.")


def check_cancel(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def finite(value: Any, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RouteError("INVALID_NUMBER", "Ожидалось конечное число.", value=str(value))
    if not math.isfinite(value) or (positive and value <= 0):
        raise RouteError("INVALID_NUMBER", "Недопустимое числовое значение.", value=str(value))
    return float(value)


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def identity(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path: Path, cancel: Event | None = None, progress=None) -> str:
    digest = hashlib.sha256()
    total = Path(path).stat().st_size if progress is not None else 0
    completed, reported_at = 0, -math.inf
    with Path(path).open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            check_cancel(cancel)
            digest.update(chunk)
            completed += len(chunk)
            if progress is not None and (time.monotonic() - reported_at >= 0.5 or completed == total):
                progress(completed, total)
                reported_at = time.monotonic()
    return digest.hexdigest()


def atomic_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_json(path: Path, value: Any) -> None:
    atomic_bytes(path, canonical(value) + b"\n")


def specification_root() -> Path:
    return Path(__file__).resolve().parent / "spec"


def read_specification(suffix: str) -> dict:
    manifest = json.loads((specification_root() / "SOURCE_MANIFEST.json").read_text())
    rows = [r for r in manifest["sources"] if r["source_path"].endswith(suffix)]
    if len(rows) != 1:
        raise RouteError("SPECIFICATION_AMBIGUOUS", "Не найдена однозначная редакция метода.")
    row = rows[0]
    path = specification_root().parent / row["snapshot_path"]
    if file_hash(path) != row["sha256"]:
        raise RouteError("SPECIFICATION_CHANGED", "Изменился закреплённый документ метода.")
    return json.loads(path.read_text())
