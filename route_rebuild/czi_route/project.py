"""One local project, transactional metadata and content-addressed artifacts."""
from __future__ import annotations

import fcntl
import io
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .core import RouteError, atomic_bytes, canonical, file_hash, identity


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Project:
    def __init__(self, directory: Path, title: str | None = None, specimen: str | None = None, *, remote_owner=None):
        self.directory = Path(directory).expanduser().resolve()
        server_marker=self.directory/'.server-authority.json'
        if server_marker.exists() and (remote_owner is None or json.loads(server_marker.read_text())!=remote_owner):
            raise RouteError('SERVER_MANAGED_PROJECT','Серверный проект открывается только его авторитетным backend.')
        if (self.directory / '.remote-authority.json').exists():
            raise RouteError('REMOTE_PROJECT_AUTHORITY', 'Проект передан серверу или перенос ещё сверяется. Локальная копия доступна только как архив; откройте «Сервер».')
        database = self.directory / "project.sqlite3"
        if not database.exists() and (title is None or not title.strip()):
            raise RouteError("PROJECT_NOT_FOUND", "Выберите существующий проект или задайте название нового.")
        if database.exists():
            try:
                with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as check:
                    row = check.execute("SELECT value FROM metadata WHERE key='schema'").fetchone()
                    if row is None or json.loads(row[0]) != "czi-route.project/1":
                        raise ValueError("schema")
            except (sqlite3.Error, ValueError, TypeError) as error:
                raise RouteError("UNSUPPORTED_PROJECT_VERSION", "В этой папке нет поддерживаемого проекта.") from error
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = (self.directory / ".writer.lock").open("a+b")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            self._lock.close()
            raise RouteError("PROJECT_ALREADY_OPEN", "Этот проект уже открыт для записи.") from error
        self.db = sqlite3.connect(self.directory / "project.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS records(kind TEXT NOT NULL, id TEXT NOT NULL,
            value TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(kind,id));
          CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, at TEXT NOT NULL,
            kind TEXT NOT NULL, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS annotation_states(id TEXT PRIMARY KEY, state BLOB NOT NULL,
            history BLOB NOT NULL, cursor INTEGER NOT NULL, settings TEXT NOT NULL);
        """)
        if self.meta("schema") is None:
            if title is None or not title.strip():
                self.close()
                raise RouteError("PROJECT_NOT_FOUND", "Выберите существующий проект или задайте название нового.")
            with self.db:
                self._set_meta("schema", "czi-route.project/1")
                self._set_meta("id", str(uuid.uuid4()))
                self._set_meta("title", title.strip())
                self._set_meta("specimen", specimen.strip() if specimen and specimen.strip() else None)
                self._set_meta("specimen_reason", None if specimen and specimen.strip() else "NOT_PROVIDED_BY_OWNER")
                self._set_meta("biological_n", 1)
                self._set_meta("revision", 0)
                self._set_meta("created_at", now())
        if self.meta("schema") != "czi-route.project/1":
            self.close()
            raise RouteError("UNSUPPORTED_PROJECT_VERSION", "Версия проекта не поддерживается.")
        # A process interruption never turns a running calculation into success.
        for job in self.list("job"):
            if job["state"] == "RUNNING":
                job["state"] = "OUTCOME_UNKNOWN" if job.get('operation_context') else "INTERRUPTED"
                job["reason"] = "RECONCILE_ORIGINAL_OPERATION" if job.get('operation_context') else "PROCESS_ENDED_BEFORE_COMMIT"
                self.put("job", job["id"], job)

    def _set_meta(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (key, canonical(value).decode()))

    def meta(self, key: str):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    @property
    def revision(self) -> int:
        return self.meta("revision")

    def get(self, kind: str, key: str):
        row = self.db.execute("SELECT value FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind: str) -> list[dict]:
        return [json.loads(r[0]) for r in self.db.execute(
            "SELECT value FROM records WHERE kind=? ORDER BY id", (kind,))]

    def put(self, kind: str, key: str, value: dict, expected_revision: int | None = None) -> int:
        with self.db:
            return self._put_no_commit(kind, key, value, expected_revision)

    def _put_no_commit(self, kind, key, value, expected_revision=None):
        payload = canonical(value).decode()
        revision = self.revision
        if expected_revision is not None and revision != expected_revision:
            raise RouteError("STALE_PROJECT", "Проект изменился во время расчёта; результат не применён.")
        revision += 1
        self.db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?,?)", (kind, key, payload, revision))
        self.db.execute("INSERT INTO events(at,kind,value) VALUES(?,?,?)", (now(), kind, payload))
        self._set_meta("revision", revision)
        return revision

    def put_many(self, records):
        # Validate the entire batch before entering the single commit.
        records = list(records)
        for kind, key, value in records:
            canonical(value)
        with self.db:
            for kind, key, value in records:
                self._put_no_commit(kind, key, value)

    def set_setting(self, key: str, value) -> None:
        with self.db:
            self._set_meta("setting:" + key, value)

    def setting(self, key: str, default=None):
        value = self.meta("setting:" + key)
        return default if value is None else value

    def save_arrays(self, arrays: dict[str, np.ndarray], provenance: dict) -> dict:
        for value in arrays.values():
            if value.dtype.hasobject:
                raise RouteError("OBJECT_ARRAY_FORBIDDEN", "Массивы объектов не сохраняются.")
        buffer = io.BytesIO()
        np.savez_compressed(buffer, **arrays)
        data = buffer.getvalue()
        import hashlib
        digest = hashlib.sha256(data).hexdigest()
        relative = Path("artifacts") / (digest + ".npz")
        path = self.directory / relative
        if not path.exists():
            atomic_bytes(path, data)
        elif file_hash(path) != digest:
            raise RouteError("ARTIFACT_CHANGED", "Повреждён ранее сохранённый артефакт.")
        return {"schema": "czi-route.arrays/1", "path": str(relative), "sha256": digest,
                "provenance": provenance, "arrays": {k: {"shape": list(v.shape), "dtype": str(v.dtype)}
                                                       for k, v in arrays.items()}}

    def load_arrays(self, artifact: dict, *, keys=None) -> dict[str, np.ndarray]:
        path = (self.directory / artifact["path"]).resolve()
        if not path.is_relative_to(self.directory) or file_hash(path) != artifact["sha256"]:
            raise RouteError("ARTIFACT_CHANGED", "Артефакт отсутствует или изменён.")
        selected = list(artifact["arrays"]) if keys is None else list(keys)
        if not set(selected) <= set(artifact["arrays"]):
            raise RouteError("ARTIFACT_LAYOUT_CHANGED", "В манифесте нет требуемого массива.")
        with np.load(path, allow_pickle=False) as archive:
            if not set(selected) <= set(archive.files):
                raise RouteError("ARTIFACT_LAYOUT_CHANGED", "В архиве нет требуемого массива.")
            arrays = {k: archive[k] for k in selected}
        for key in selected:
            expected = artifact["arrays"][key]
            if key not in arrays or list(arrays[key].shape) != expected["shape"] or str(arrays[key].dtype) != expected["dtype"]:
                raise RouteError("ARTIFACT_LAYOUT_CHANGED", "Структура массива не соответствует манифесту.")
        return arrays

    def begin_job(self, operation: str, inputs: dict, *, operation_context=None) -> dict:
        job = {"id": operation_context['command_id'] if operation_context else str(uuid.uuid4()), "operation": operation, "inputs": inputs,
               "state": "RUNNING", "started_at": now(), "result": None}
        if operation_context:job['operation_context']=operation_context
        self.put("job", job["id"], job)
        return job

    def finish_job(self, job: dict, state: str, result=None) -> None:
        if state not in {"COMPLETE", "FAILED", "CANCELLED"}:
            raise ValueError(state)
        self.put("job", job["id"], dict(job, state=state, finished_at=now(), result=result))

    def close(self) -> None:
        if getattr(self, "db", None) is not None:
            self.db.close()
            self.db = None
        if getattr(self, "_lock", None) is not None:
            fcntl.flock(self._lock, fcntl.LOCK_UN)
            self._lock.close()
            self._lock = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
