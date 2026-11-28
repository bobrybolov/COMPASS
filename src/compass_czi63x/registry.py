"""T03 registry: biological identity, eight expected slots, immutable revisions.

No raw scanning, GT invention, split fitting or acquisition-closure policy is
performed here. Controller owns this SQLite connection; workers never write it.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import re
import sqlite3
import unicodedata
from .records import EventRecord
from .registry_transition import registry_transition_revision
from .biological_identity import validate_biological_unit, external_identity_keys
from .source_registry import register_source_revision, register_scene_selector
from .contracts import (ContractError, ENVIRONMENTS, canonical, closed, identifier, integer,
                        require, snapshot, text, validate_command)

EXPOSURES = ("NaCl", "MPTP")
WEEKS = (1, 4, 6, 8)


def _key(value):
    require(text(value), "Идентификатор образца не заполнен.")
    return unicodedata.normalize("NFC", value.strip()).casefold()


def expected_slots():
    return [{"slot_id": f"{exposure}:{week}", "exposure": exposure, "week": week,
             "project_id": None} for exposure in EXPOSURES for week in WEEKS]


def assert_local_filesystem(path, mountinfo=None):
    """SQLite/WAL is forbidden on shared 9p and network mounts."""
    if mountinfo is None:
        info = Path("/proc/self/mountinfo")
        require(info.is_file(), "Профиль local filesystem не подтверждён.", code="FILESYSTEM_UNQUALIFIED")
        mountinfo = info.read_text()
    candidates = []
    for line in mountinfo.splitlines():
        left, right = line.split(" - ", 1)
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), left.split()[4])
        if path.is_relative_to(Path(mount)):
            candidates.append((len(mount), right.split()[0]))
    require(bool(candidates), "Не найден mount для workspace.", code="FILESYSTEM_UNQUALIFIED")
    filesystem = max(candidates)[1]
    require(filesystem in {"ext4", "xfs", "btrfs", "tmpfs"},
            "Активная SQLite требует подтверждённый local filesystem.", code="NONLOCAL_DATABASE")
    return filesystem


class RegistryStore:
    """One local writer, transactional idempotency and committed event log."""
    def __init__(self, directory, *, environment_kind):
        require(environment_kind in ENVIRONMENTS, "Неизвестная среда реестра.")
        self.environment_kind = environment_kind
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.filesystem = assert_local_filesystem(self.directory)
        self._lock = (self.directory / "registry.writer.lock").open("a+b")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._lock.close()
            raise ContractError("WRITER_BUSY", "Реестр уже открыт другим writer.", status=409) from exc
        self.db = None
        try:
            self.db = sqlite3.connect(self.directory / "registry.sqlite3", isolation_level=None)
            require(self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal", "SQLite WAL недоступен.")
            self.db.execute("PRAGMA synchronous=FULL")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            require(version in (0, 1), "Неподдерживаемая registry schema.")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision TEXT NOT NULL, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS revisions (revision TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, receipt TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL);
                PRAGMA user_version=1;
            """)
            if self.db.execute("SELECT 1 FROM state").fetchone() is None:
                body = canonical({"environment_kind": environment_kind, "biological_units": {},
                                  "projects": {}, "experiments": {}, "source_groups": {}})
                revision = sha256(body.encode()).hexdigest()
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    self.db.execute("INSERT INTO state VALUES(1,?,?)", (revision, body))
                    self.db.execute("INSERT INTO revisions VALUES(?,?)", (revision, body))
                    self.db.execute("COMMIT")
                except Exception:
                    self.db.execute("ROLLBACK")
                    raise
            require(self._state()[1]["environment_kind"] == environment_kind, "Нельзя смешивать REAL/SYNTHETIC реестры.")
        except Exception:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if not self._lock.closed:
            self._lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _state(self):
        revision, body = self.db.execute("SELECT revision,body FROM state WHERE singleton=1").fetchone()
        return revision, json.loads(body)

    def read(self, revision=None):
        if revision is None:
            revision, data = self._state()
        else:
            row = self.db.execute("SELECT body FROM revisions WHERE revision=?", (revision,)).fetchone()
            require(row is not None, "Revision не найдена.", code="REVISION_NOT_FOUND", status=404)
            data = json.loads(row[0])
        result = deepcopy(data)
        result["biological_n"] = len({p["biological_unit_id"] for p in result["projects"].values()})
        result["expected_design"] = {"exposures": list(EXPOSURES), "weeks": list(WEEKS), "slot_count": 8}
        return snapshot("registry", revision, self.environment_kind, result)

    def latest_event_seq(self):
        return self.db.execute("SELECT COALESCE(MAX(seq),0) FROM outbox").fetchone()[0]

    def events(self, from_seq=0, *, limit=1000):
        require(integer(from_seq) and type(limit) is int and 1 <= limit <= 1000, "Некорректный event cursor/limit.")
        return [EventRecord.from_dict(json.loads(row[0]) | {"seq": row[1]}).to_dict()
                for row in self.db.execute("SELECT event,seq FROM outbox WHERE seq>? ORDER BY seq LIMIT ?", (from_seq, limit))]

    def execute(self, action, command):
        return self._execute(action, command)

    def _execute(self, action, command, *, _trusted_handler=None):
        """Internal extension preserves one transaction/idempotency/event owner."""
        validate_command(command)
        require(command["environment_kind"] == self.environment_kind, "Command environment не совпадает.")
        fingerprint = sha256(canonical({"action": action, "command": command}).encode()).hexdigest()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?", (command["command_id"],)).fetchone()
            if prior is not None:
                require(prior[0] == fingerprint, "Command ID уже использован с другим содержимым.",
                        code="COMMAND_ID_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return json.loads(prior[1])
            previous, state = self._state()
            require(command["expected_revision"] == previous, "Обновите snapshot перед изменением.",
                    code="REVISION_CONFLICT", status=409, stage="registry",
                    expected_dependencies={"registry_revision": command["expected_revision"]},
                    actual_dependencies={"registry_revision": previous})
            previous_body = canonical(state)
            handlers = {"create_experiment": self._experiment, "register_project": self._project,
                        "assign_slot": self._assign, "register_source_group": self._source_group,
                        "revise_membership": self._membership,
                        "register_source_revision": register_source_revision,
                        "register_scene_selector": register_scene_selector}
            if _trusted_handler is not None:
                require(action == "publish_native_source_read" and callable(_trusted_handler),
                        "Unsupported trusted registry extension.", code="UNSUPPORTED_COMMAND")
                handlers[action] = _trusted_handler
            require(action in handlers, "Неподдерживаемая команда.", code="UNSUPPORTED_COMMAND")
            detail = handlers[action](state, command["payload"])
            if _trusted_handler is not None:
                closed(detail, {"project_id", "previous_source_revision_id", "source_revision_id",
                    "read_receipt_id", "source_manifest_revision", "native_artifact_id", "reason_sha256"})
            else:
                detail = {}
            body = canonical(state)
            require(body != previous_body, "Команда не создаёт новую revision.", code="NO_CHANGE", status=409)
            # Equal restored contents still form a new immutable history revision.
            revision = registry_transition_revision(previous, command["command_id"], body)
            receipt = {"command_id": command["command_id"], "accepted": True, "job_id": None,
                       "plan_id": None, "new_revision": revision, "environment_kind": self.environment_kind, "blockers": []}
            event = {"schema_version": "event/1", "event_id": command["command_id"] + ":registry",
                     "occurred_at_utc": datetime.now(timezone.utc).isoformat(),
                     "aggregate_type": "registry", "aggregate_id": "registry",
                     "previous_revision": previous, "revision": revision, "job_id": None,
                     "attempt_id": None, "event_type": "registry.changed",
                     "environment_kind": self.environment_kind,
                     "payload": {"action": action} | detail | ({"reason": command["payload"]["reason"],
                        "experiment_id": command["payload"]["experiment_id"]} if action == "revise_membership" else {}),
                     "causal_command_id": command["command_id"]}
            self.db.execute("INSERT INTO revisions VALUES(?,?)", (revision, body))
            self.db.execute("UPDATE state SET revision=?,body=? WHERE singleton=1", (revision, body))
            self.db.execute("INSERT INTO commands VALUES(?,?,?)", (command["command_id"], fingerprint, canonical(receipt)))
            self.db.execute("INSERT INTO outbox(event) VALUES(?)", (canonical(event),))
            self.db.execute("COMMIT")
            return receipt
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    @staticmethod
    def _experiment(state, p):
        closed(p, {"id", "title"})
        require(identifier(p["id"]) and text(p["title"]), "Заполните ID и название.")
        require(p["id"] not in state["experiments"], "Experiment ID уже существует.", code="ID_CONFLICT", status=409)
        state["experiments"][p["id"]] = p | {"slots": expected_slots(), "common_release_id": None}

    @staticmethod
    def _project(state, p):
        closed(p, {"id", "title", "biological_unit", "exposure", "week", "expected_scope_known"})
        unit = validate_biological_unit(p["biological_unit"])
        require(identifier(p["id"]) and text(p["title"]), "Project ID/title обязательны.")
        require(p["exposure"] in EXPOSURES and type(p["week"]) is int and p["week"] in WEEKS, "Неизвестная design cell.")
        require(type(p["expected_scope_known"]) is bool, "Expected scope должен быть явным.")
        keys = external_identity_keys(unit)
        require(p["id"] not in state["projects"] and unit["id"] not in state["biological_units"],
                "Проект или biological unit уже зарегистрированы.", code="DUPLICATE_BIOLOGICAL_UNIT", status=409)
        for old in state["biological_units"].values():
            require(not keys & external_identity_keys(old),
                    "Alias уже относится к зарегистрированному biological n.", code="DUPLICATE_BIOLOGICAL_UNIT", status=409)
        state["biological_units"][unit["id"]] = deepcopy(unit)
        state["projects"][p["id"]] = {k: deepcopy(v) for k, v in p.items() if k != "biological_unit"}
        state["projects"][p["id"]].update(biological_unit_id=unit["id"], source_manifest_revision=None,
                                         gt_revision_ids=[], gt_registration_status="NOT_REGISTERED")

    @staticmethod
    def _assign(state, p):
        closed(p, {"experiment_id", "slot_id", "project_id"})
        require(all(identifier(p[k]) for k in p), "Membership IDs должны быть строками.")
        require(p["experiment_id"] in state["experiments"] and p["project_id"] in state["projects"], "Experiment/project не зарегистрированы.")
        project = state["projects"][p["project_id"]]
        slots = state["experiments"][p["experiment_id"]]["slots"]
        matches = [s for s in slots if s["slot_id"] == p["slot_id"]]
        require(len(matches) == 1, "Неизвестный slot.")
        slot = matches[0]
        require((slot["exposure"], slot["week"]) == (project["exposure"], project["week"]), "Project не соответствует design cell.")
        require(slot["project_id"] is None, "Slot уже занят; создайте явную membership revision.",
                code="SLOT_OCCUPIED", status=409)
        slot["project_id"] = project["id"]

    @staticmethod
    def _membership(state, p):
        closed(p, {"experiment_id", "slots", "reason"})
        require(identifier(p["experiment_id"]) and p["experiment_id"] in state["experiments"] and text(p["reason"]),
                "Нужны experiment и причина новой membership revision.")
        require(isinstance(p["slots"], dict), "Нужен полный expected slot manifest.")
        current = state["experiments"][p["experiment_id"]]["slots"]
        require(set(p["slots"]) == {slot["slot_id"] for slot in current},
                "Membership revision должна сохранять все восемь expected slots.")
        units = []
        for slot in current:
            project_id = p["slots"][slot["slot_id"]]
            require(project_id is None or identifier(project_id), "Project ID должен быть string/null.")
            if project_id is not None:
                require(project_id in state["projects"], "Project не зарегистрирован.")
                project = state["projects"][project_id]
                require((project["exposure"], project["week"]) == (slot["exposure"], slot["week"]),
                        "Project не соответствует design cell.", code="SLOT_SCOPE_MISMATCH")
                units.append(project["biological_unit_id"])
            slot["project_id"] = project_id
        require(len(units) == len(set(units)), "Biological n нельзя повторять в expected design.",
                code="DUPLICATE_BIOLOGICAL_UNIT", status=409)

    @staticmethod
    def _source_group(state, p):
        closed(p, {"id", "biological_unit_id", "source_ids", "alias_ids", "provenance"})
        require(identifier(p["id"]) and text(p["provenance"]) and identifier(p["biological_unit_id"]) and p["biological_unit_id"] in state["biological_units"], "Нужна зарегистрированная biological unit/provenance.")
        require(p["id"] not in state["source_groups"], "Source group уже существует.", code="ID_CONFLICT", status=409)
        for field in ("source_ids", "alias_ids"):
            require(isinstance(p[field], list) and all(text(x) for x in p[field])
                    and len(set(p[field])) == len(p[field]), "Некорректный source/alias manifest.")
        require(bool(p["source_ids"]), "Source group не содержит источников.")
        for old in state["source_groups"].values():
            require(not (set(p["source_ids"]) & set(old["source_ids"]) or set(p["alias_ids"]) & set(old["alias_ids"])),
                    "Источник/alias уже в другой группе.", code="SOURCE_ALIAS_CONFLICT", status=409)
        state["source_groups"][p["id"]] = deepcopy(p) | {
            "closure_policy_revision": None, "scientific_qualification": "NOT_QUALIFIED",
            "split_eligibility": "BLOCKED_O03_POLICY"}
