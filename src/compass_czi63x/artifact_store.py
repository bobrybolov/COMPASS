"""Controller-only immutable artifact acceptance on the registry's one DB writer.

No worker launch, resource admission, scientific format defaults, or .session I/O.
T06 owns process identity/absence before dispatch. Revoking a storage ticket
fences its acceptance; it does not prove that its physical worker exited.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import uuid
from .contracts import ContractError, canonical, closed, identifier, require, text
from .records import EventRecord
from .registry import assert_local_filesystem
from .artifact_descriptor import ArtifactDescriptor
from .artifact_storage_contract import ArtifactSpec, ArtifactStorageStatus
from .artifact_staging import (MANIFEST_LIMIT, StageWriter, hash_regular, read_regular, sync_directory,
                               validate_filename, validate_ticket)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def logical_id(spec):
    return digest({k: spec[k] for k in ("logical_key", "task_spec_sha256", "expected_unit_key")})


class ArtifactStore:
    """Uses an already-owned RegistryStore connection; never acquires a second writer."""
    def __init__(self, registry, *, validators, fault_hook=None):
        self.registry = registry
        self.db = registry.db
        self.validators = dict(validators)
        self.hook = fault_hook or (lambda point: None)
        self.acceptance_guard = None
        workspace_info = registry.directory.stat()
        require(workspace_info.st_uid == os.getuid() and workspace_info.st_mode & 0o077 == 0,
                "Artifact workspace требует same owner и private directory.")
        self.root = registry.directory / "artifacts"
        self.root.mkdir(mode=0o700, exist_ok=True)
        require(not self.root.is_symlink(), "Artifact root symlink запрещён.")
        require(assert_local_filesystem(self.root) in {"ext4", "xfs", "btrfs"},
                "Durable artifact storage требует local persistent filesystem.", code="ARTIFACT_FILESYSTEM_UNQUALIFIED")
        for name in ("staging", "objects", "quarantine"):
            path = self.root / name
            path.mkdir(mode=0o700, exist_ok=True)
            require(not path.is_symlink(), "Artifact area symlink запрещён.")
            require(path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                    "Artifact area должна быть private и принадлежать controller user.")
        require(self.root.stat().st_uid == os.getuid() and self.root.stat().st_mode & 0o077 == 0,
                "Artifact root должен быть private.")
        sync_directory(self.root)
        sync_directory(self.registry.directory)
        self._initialize()

    def _initialize(self):
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='artifact_storage_schema'").fetchone()
        if not exists:
            # Backup is complete and fsynced before the additive extension transaction.
            backups = self.registry.directory / "schema_backups"
            backups.mkdir(mode=0o700, exist_ok=True)
            require(not backups.is_symlink(), "Schema backup symlink запрещён.")
            path = backups / ("before-artifact-v1-" + str(uuid.uuid4()) + ".sqlite3")
            with sqlite3.connect(path) as backup:
                self.db.backup(backup)
            with path.open("rb") as file:
                os.fsync(file.fileno())
            sync_directory(backups)
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE artifact_storage_schema(version INTEGER NOT NULL CHECK(version=1));
                INSERT INTO artifact_storage_schema VALUES(1);
                CREATE TABLE artifact_reservations(
                    logical_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL UNIQUE,
                    ticket TEXT NOT NULL, state TEXT NOT NULL, manifest_sha256 TEXT, descriptor TEXT, reason TEXT);
                CREATE TABLE artifact_ticket_history(
                    ticket_id TEXT PRIMARY KEY, logical_id TEXT NOT NULL, ticket TEXT NOT NULL,
                    terminal_reason TEXT NOT NULL);
                CREATE TABLE artifact_commits(
                    logical_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL UNIQUE,
                    manifest_sha256 TEXT NOT NULL UNIQUE, ticket TEXT NOT NULL, descriptor TEXT NOT NULL,
                    event_id TEXT NOT NULL UNIQUE);
                COMMIT;
            """)
            sync_directory(self.registry.directory)
        require(self.db.execute("SELECT version FROM artifact_storage_schema").fetchall() == [(1,)],
                "Неподдерживаемая artifact storage extension.")

    def reserve(self, spec, *, attempt_id, job_id=None):
        s = ArtifactSpec.from_dict(spec).to_dict()
        require(s["metadata"]["environment_kind"] == self.registry.environment_kind, "Artifact environment mismatch.")
        require(s["validator_id"] in self.validators, "Format validator не установлен.",
                code="ARTIFACT_FORMAT_UNSUPPORTED", status=501)
        require(not getattr(self.validators[s["validator_id"]], "requires_owned_job", False)
                or job_id is not None, "This proof format requires an owned job producer.",
                code="ARTIFACT_JOB_PRODUCER_REQUIRED", status=409)
        require(identifier(attempt_id) and (job_id is None or identifier(job_id)), "Нужны actual attempt/job IDs.")
        key = logical_id(s)
        row = self.db.execute("SELECT ticket,state FROM artifact_reservations WHERE logical_id=?", (key,)).fetchone()
        fence = 1
        if row:
            old = json.loads(row[0])
            if old["attempt_id"] == attempt_id:
                require(old["spec"] == s and old["job_id"] == job_id, "Attempt ID reused с другим spec.", code="ATTEMPT_CONFLICT", status=409)
                require(row[1] != "SUPERSEDED", "Revoked attempt не возобновляется.", code="STALE_FENCE", status=409)
                return old
            require(row[1] == "SUPERSEDED", "Текущий ticket ещё не отозван; automatic reclaim отсутствует.",
                    code="ARTIFACT_ATTEMPT_BUSY", status=409)
            require(old["spec"] == s, "Нельзя менять immutable spec одной logical generation.", code="ARTIFACT_SPEC_CONFLICT", status=409)
            fence = old["fencing_token"] + 1
        ticket = {"schema_version": "artifact-ticket/1", "ticket_id": str(uuid.uuid4()),
                  "spec": s, "spec_sha256": digest(s), "attempt_id": attempt_id,
                  "job_id": job_id, "fencing_token": fence}
        stage = self.root / "staging" / ticket["ticket_id"]
        stage.mkdir(mode=0o700)
        sync_directory(stage.parent)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO artifact_reservations VALUES(?,?,?,'STAGING',NULL,NULL,'AWAITING_PAYLOAD') "
                            "ON CONFLICT(logical_id) DO UPDATE SET ticket=excluded.ticket,state='STAGING',"
                            "manifest_sha256=NULL,descriptor=NULL,reason='AWAITING_PAYLOAD'",
                            (key, s["metadata"]["id"], canonical(ticket)))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            # Unknown directories are explicit incomplete recovery candidates.
            raise
        return ticket

    def _admit_job_ticket(self, ticket):
        if ticket["job_id"] is None:
            return
        state = self._current(ticket, allow_committed=True)
        if state == "COMMITTED":
            return
        require(self.acceptance_guard is not None, "Job acceptance guard недоступен.",
                code="JOB_ADMISSION_GUARD_UNAVAILABLE", status=409)
        self.acceptance_guard(ticket)

    def writer(self, ticket):
        self._current(ticket)
        self._admit_job_ticket(ticket)
        return StageWriter(self.root / "staging" / ticket["ticket_id"], ticket)

    def _current(self, ticket, *, allow_committed=False):
        validate_ticket(ticket)
        row = self.db.execute("SELECT ticket,state FROM artifact_reservations WHERE logical_id=?",
                              (logical_id(ticket["spec"]),)).fetchone()
        require(row is not None and row[0] == canonical(ticket) and row[1] != "SUPERSEDED",
                "Ticket отозван или current fence/spec не совпадает.", code="STALE_FENCE", status=409)
        require(allow_committed or row[1] != "COMMITTED", "Artifact уже принят.", code="ARTIFACT_ALREADY_COMMITTED", status=409)
        return row[1]

    def revoke(self, ticket, *, reason):
        """Fence acceptance only; NOT worker cancellation or owner-absence proof."""
        require(text(reason), "Revocation требует причину.")
        self._current(ticket)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            key = logical_id(ticket["spec"])
            self.db.execute("INSERT INTO artifact_ticket_history VALUES(?,?,?,?)",
                            (ticket["ticket_id"], key, canonical(ticket), reason))
            self.db.execute("UPDATE artifact_reservations SET state='SUPERSEDED',reason=? WHERE logical_id=?", (reason, key))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def _inspect(self, directory, *, expected_ticket=None):
        require(directory.is_dir() and not directory.is_symlink(), "Artifact directory отсутствует.", code="ARTIFACT_MISSING")
        raw = read_regular(directory / "manifest.json", limit=MANIFEST_LIMIT)
        try:
            manifest = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise ContractError("INVALID_ARTIFACT_MANIFEST", "Manifest не является JSON.") from exc
        require(canonical(manifest).encode() == raw, "Manifest должен быть canonical finite JSON.", code="INVALID_ARTIFACT_MANIFEST")
        closed(manifest, {"schema_version", "ticket", "files"})
        require(manifest["schema_version"] == "artifact-manifest/1", "Неизвестная artifact manifest schema.")
        ticket = validate_ticket(manifest["ticket"])
        require(expected_ticket is None or ticket == expected_ticket, "Manifest ticket mismatch.", code="STALE_FENCE", status=409)
        files = manifest["files"]
        require(isinstance(files, list) and files, "Manifest требует payload inventory.")
        names = []
        total = 0
        for entry in files:
            closed(entry, {"path", "size_bytes", "sha256"})
            name = entry["path"]
            validate_filename(name)
            names.append(name)
            # Manifest JSON and payload readback have separate byte budgets.
            # Hash streamed payloads without allocating the declared artifact limit.
            actual_size, actual_sha256 = hash_regular(
                directory / name, limit=ticket["spec"]["byte_limit"] - total)
            total += actual_size
            require(type(entry["size_bytes"]) is int and entry["size_bytes"] == actual_size and
                    entry["sha256"] == actual_sha256,
                    "Actual payload hash/size mismatch.", code="ARTIFACT_HASH_MISMATCH")
        require(names == sorted(set(names)) and set(names) | {"manifest.json"} == {p.name for p in directory.iterdir()},
                "Inventory не совпадает с фактическим содержимым.", code="ARTIFACT_INVENTORY_MISMATCH")
        validator = self.validators.get(ticket["spec"]["validator_id"])
        require(validator is not None, "Format validator недоступен.", code="ARTIFACT_FORMAT_UNSUPPORTED", status=501)
        # This explicit format validator must check shape/axes/finite/coverage as applicable.
        validator(ticket["spec"], {n: directory / n for n in names})
        manifest_hash = sha256(raw).hexdigest()
        content_hash = digest(files)
        descriptor = ArtifactSpec.from_dict(ticket["spec"]).descriptor(
            content_sha256=content_hash, manifest_sha256=manifest_hash)
        return ticket, manifest_hash, descriptor

    def _profile_acceptance(self, ticket, directory):
        check = getattr(self.validators[ticket["spec"]["validator_id"]], "check_acceptance", None)
        if check is not None:
            check(ticket["spec"], directory)

    def finalize(self, ticket):
        """Filesystem commit only; no reader visibility until accept()."""
        self._current(ticket, allow_committed=True)
        self._admit_job_ticket(ticket)
        stage = self.root / "staging" / ticket["ticket_id"]
        if not stage.exists():
            matches = []
            for directory in (self.root / "objects").iterdir():
                try:
                    found, mh, _ = self._inspect(directory, expected_ticket=ticket)
                    if directory.name == mh:
                        matches.append(directory)
                except (ContractError, OSError, ValueError):
                    continue
            require(len(matches) == 1, "Matching final artifact не найден.", code="ARTIFACT_MISSING")
            return matches[0].name
        _, mh, _ = self._inspect(stage, expected_ticket=ticket)
        self._profile_acceptance(ticket, stage)
        final = self.root / "objects" / mh
        self.hook("BEFORE_RENAME")
        require(not final.exists(), "Final directory уже существует.", code="ARTIFACT_FINAL_CONFLICT", status=409)
        os.rename(stage, final)
        sync_directory(final.parent)
        sync_directory(stage.parent)
        self.hook("AFTER_RENAME")
        return mh

    def accept(self, ticket, manifest_sha256):
        self._current(ticket, allow_committed=True)
        self._admit_job_ticket(ticket)
        require(len(manifest_sha256) == 64 and all(c in "0123456789abcdef" for c in manifest_sha256),
                "Некорректный manifest hash.")
        directory = self.root / "objects" / manifest_sha256
        _, mh, descriptor = self._inspect(directory, expected_ticket=ticket)
        require(mh == manifest_sha256, "Final directory hash mismatch.", code="ARTIFACT_HASH_MISMATCH")
        key = logical_id(ticket["spec"])
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._current(ticket, allow_committed=True)
            self._admit_job_ticket(ticket)
            previous = self.db.execute("SELECT manifest_sha256,descriptor FROM artifact_commits WHERE logical_id=?", (key,)).fetchone()
            if previous:
                require(previous == (mh, canonical(descriptor)), "Logical result уже принят с другим payload.",
                        code="ARTIFACT_LOGICAL_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return self.get(ticket["spec"]["metadata"]["id"])
            # Mutable input/admission checks are separate from immutable format
            # validation and run only for a new commit, within the writer transaction.
            self._profile_acceptance(ticket, directory)
            event_id = "artifact:" + key
            event = {"schema_version": "event/1", "seq": 0, "event_id": event_id,
                     "occurred_at_utc": datetime.now(timezone.utc).isoformat(),
                     "aggregate_type": "artifact", "aggregate_id": ticket["spec"]["metadata"]["id"],
                     "previous_revision": None, "revision": mh, "job_id": ticket["job_id"],
                     "attempt_id": ticket["attempt_id"] if ticket["job_id"] is not None else None,
                     "event_type": "artifact.committed", "environment_kind": self.registry.environment_kind,
                     "payload": {"logical_key": ticket["spec"]["logical_key"],
                                 "expected_unit_key": ticket["spec"]["expected_unit_key"],
                                 "task_spec_sha256": ticket["spec"]["task_spec_sha256"],
                                 "manifest_sha256": mh, "scientific_qualification": "NOT_RUN"},
                     "causal_command_id": None}
            event = EventRecord.from_dict(event).to_dict()
            event.pop("seq")
            self.db.execute("INSERT INTO artifact_commits VALUES(?,?,?,?,?,?)",
                            (key, ticket["spec"]["metadata"]["id"], mh, canonical(ticket), canonical(descriptor), event_id))
            self.db.execute("UPDATE artifact_reservations SET state='COMMITTED',manifest_sha256=?,descriptor=?,reason=NULL WHERE logical_id=?",
                            (mh, canonical(descriptor), key))
            self.db.execute("INSERT INTO outbox(event) VALUES(?)", (canonical(event),))
            self.hook("BEFORE_DB_COMMIT")
            self.db.execute("COMMIT")
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        self.hook("AFTER_DB_COMMIT")
        return self.get(ticket["spec"]["metadata"]["id"])

    def get_committed_bounded(self, artifact_id, *, expected_spec_sha256,
                              expected_manifest_sha256, expected_content_sha256,
                              max_payload_bytes, allowed_roles, allowed_formats):
        """Reject scope/budget/identity before payload hashes or staging scans."""
        from .records import sha
        require(identifier(artifact_id) and all(sha(v) for v in
                (expected_spec_sha256, expected_manifest_sha256, expected_content_sha256))
                and type(max_payload_bytes) is int and max_payload_bytes > 0,
                "Exact bounded committed read identity required.")
        row = self.db.execute("SELECT ticket,state,manifest_sha256,descriptor FROM artifact_reservations WHERE artifact_id=?",
                              (artifact_id,)).fetchone()
        require(row is not None, "Artifact not found.", code="ARTIFACT_NOT_FOUND", status=404)
        ticket, state, manifest, descriptor = row
        require(state == "COMMITTED", "No staging/orphan/partial payload grant.",
                code="REPORT_READ_NOT_AVAILABLE", status=409)
        ticket = validate_ticket(json.loads(ticket))
        metadata = ticket["spec"]["metadata"]
        require(metadata["role"] in allowed_roles and metadata["format"] in allowed_formats,
                "Artifact role/format is outside this bounded reader.",
                code="REPORT_READ_SCOPE_UNSUPPORTED", status=501)
        require(ticket["spec"]["byte_limit"] <= max_payload_bytes,
                "Declared artifact verification limit exceeds the original read budget.",
                code="REPORT_READ_VERIFICATION_LIMIT", status=413)
        recorded = ArtifactDescriptor.from_dict(json.loads(descriptor)).to_dict()
        require(ticket["spec_sha256"] == expected_spec_sha256
                and manifest == expected_manifest_sha256
                and recorded["artifact"]["content_sha256"] == expected_content_sha256,
                "Original committed artifact identity changed; no rebinding.",
                code="REPORT_READ_GRANT_MISMATCH", status=409)
        return self.get(artifact_id)

    def get(self, artifact_id):
        require(identifier(artifact_id), "Некорректный artifact ID.")
        row = self.db.execute("SELECT ticket,state,manifest_sha256,descriptor,reason FROM artifact_reservations WHERE artifact_id=?",
                              (artifact_id,)).fetchone()
        require(row is not None, "Artifact не найден.", code="ARTIFACT_NOT_FOUND", status=404)
        ticket, state, mh, descriptor, reason = row
        ticket = json.loads(ticket)
        parsed = None
        if state == "COMMITTED":
            try:
                _, actual, parsed = self._inspect(self.root / "objects" / mh, expected_ticket=ticket)
                require(actual == mh and canonical(parsed) == descriptor, "Committed manifest/descriptor изменён.", code="ARTIFACT_CHANGED")
                reason = None
            except FileNotFoundError:
                state, parsed, reason = "MISSING", None, "COMMITTED_PAYLOAD_MISSING"
            except ContractError as exc:
                state = "UNSUPPORTED" if exc.code == "ARTIFACT_FORMAT_UNSUPPORTED" else "CORRUPT"
                parsed, reason = None, exc.code
            except (OSError, ValueError):
                state, parsed, reason = "CORRUPT", None, "COMMITTED_PAYLOAD_VERIFICATION_FAILED"
        elif state == "STAGING":
            # A rename does not by itself prove DB acceptance.
            for directory in (self.root / "objects").iterdir():
                try:
                    _, found, _ = self._inspect(directory, expected_ticket=ticket)
                    if directory.name == found:
                        state, mh, reason = "FINALIZED_UNACCEPTED", found, "AWAITING_CONTROLLER_DB_ACCEPTANCE"
                        break
                except (ContractError, OSError, ValueError):
                    continue
            if state == "STAGING" and not (self.root / "staging" / ticket["ticket_id"]).exists():
                state, reason = "MISSING", "STAGING_PAYLOAD_MISSING"
        return ArtifactStorageStatus.from_dict({"schema_version": "artifact-storage/1",
            "spec": ticket["spec"], "attempt_id": ticket["attempt_id"], "job_id": ticket["job_id"],
            "fencing_token": ticket["fencing_token"], "state": state, "manifest_sha256": mh,
            "descriptor": parsed, "reason_code": reason}).to_dict()

    def list(self):
        return [self.get(row[0]) for row in self.db.execute("SELECT artifact_id FROM artifact_reservations ORDER BY artifact_id")]

    def quarantine(self, directory, *, reason):
        require(directory.parent in {self.root / "staging", self.root / "objects"} and text(reason),
                "Quarantine ограничен собственными artifact areas.")
        destination = self.root / "quarantine" / (directory.name + "-" + str(uuid.uuid4()))
        os.rename(directory, destination)
        sync_directory(directory.parent)
        sync_directory(destination.parent)
        return destination.name

    def recover(self, *, absent_staging_ticket_ids=(), ticket_ids=None):
        """Caller supplies only owner absence already proven by T06 supervision.

        No pid/lease inference is performed here. Without that proof, staging
        is preserved even if incomplete; a file seal alone is not owner absence.
        """
        absent = frozenset(absent_staging_ticket_ids)
        require(all(identifier(x) for x in absent), "Некорректный owner-absence ticket ref.")
        result = []
        for directory in list((self.root / "objects").iterdir()):
            if ticket_ids is not None:
                try:
                    ref = json.loads(read_regular(directory / "manifest.json", limit=MANIFEST_LIMIT))["ticket"]["ticket_id"]
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                if ref not in ticket_ids:
                    continue
            try:
                ticket, mh, _ = self._inspect(directory)
                require(directory.name == mh, "Final address mismatch.", code="ARTIFACT_HASH_MISMATCH")
                self._current(ticket, allow_committed=True)
                status = self.accept(ticket, mh)
                result.append({"directory": directory.name, "action": "ACCEPTED", "artifact_id": status["spec"]["metadata"]["id"]})
            except (ContractError, OSError, ValueError) as exc:
                if isinstance(exc, ContractError) and (exc.code == "ARTIFACT_FORMAT_UNSUPPORTED" or exc.code.startswith("JOB_")):
                    action = "BLOCKED_VALIDATOR" if exc.code == "ARTIFACT_FORMAT_UNSUPPORTED" else "BLOCKED_ADMISSION"
                    result.append({"directory": directory.name, "action": action, "reason": exc.code})
                    continue
                # Never quarantine already committed data here: preserve corrupt evidence,
                # get() reports CORRUPT and no ready descriptor.
                committed = self.db.execute("SELECT 1 FROM artifact_commits WHERE manifest_sha256=?", (directory.name,)).fetchone()
                if committed:
                    result.append({"directory": directory.name, "action": "CORRUPT", "reason": type(exc).__name__})
                else:
                    q = self.quarantine(directory, reason=type(exc).__name__)
                    result.append({"directory": directory.name, "action": "QUARANTINED", "quarantine_id": q})
        for directory in list((self.root / "staging").iterdir()):
            if ticket_ids is not None and directory.name not in ticket_ids:
                continue
            if directory.name not in absent:
                result.append({"directory": directory.name, "action": "OWNER_ABSENCE_REQUIRED"})
                continue
            try:
                ticket, _, _ = self._inspect(directory)
                self._current(ticket)
                # Sealed matching staging can be finalized only by explicit recovery.
                mh = self.finalize(ticket)
                status = self.accept(ticket, mh)
                result.append({"directory": directory.name, "action": "RECOVERED_STAGING", "artifact_id": status["spec"]["metadata"]["id"]})
            except (ContractError, OSError, ValueError) as exc:
                if isinstance(exc, ContractError) and (exc.code == "ARTIFACT_FORMAT_UNSUPPORTED" or exc.code.startswith("JOB_")):
                    action = "BLOCKED_VALIDATOR" if exc.code == "ARTIFACT_FORMAT_UNSUPPORTED" else "BLOCKED_ADMISSION"
                    result.append({"directory": directory.name, "action": action, "reason": exc.code})
                    continue
                q = self.quarantine(directory, reason=type(exc).__name__)
                result.append({"directory": directory.name, "action": "QUARANTINED", "quarantine_id": q})
                for key, body in self.db.execute("SELECT logical_id,ticket FROM artifact_reservations WHERE state!='COMMITTED'").fetchall():
                    if json.loads(body)["ticket_id"] == directory.name:
                        self.db.execute("UPDATE artifact_reservations SET state='QUARANTINED',reason=? WHERE logical_id=?",
                                        ("INCOMPLETE_OR_INVALID_STAGING", key))
        return result
