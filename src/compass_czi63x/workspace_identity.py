"""Local administrative workspace recipient identity, not scientific identity."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from .contracts import ContractError, canonical, closed, identifier, require, snapshot
from .records import sha, environment
from .artifact_staging import sync_directory

RESOURCE = "platform/workspace"
HEADER = "X-Compass-Workspace-Revision"


def _uuid4(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


@dataclass(frozen=True)
class WorkspaceIdentityView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "workspace_id", "namespace_id", "source_fingerprint",
                       "environment_kind", "storage_instance_revision", "binding_kind",
                       "adoption", "scientific_execution"})
        require(value["schema_version"] == "workspace-identity/1"
                and _uuid4(value["workspace_id"]) and identifier(value["namespace_id"])
                and sha(value["source_fingerprint"]) and environment(value["environment_kind"])
                and sha(value["storage_instance_revision"])
                and value["binding_kind"] == "LOCAL_PATH_DEVICE_INODE_NOT_CONTENT"
                and value["adoption"] == "FIRST_API_IDENTITY_ADOPTION"
                and value["scientific_execution"] == "NOT_RUN",
                "Неверная административная identity workspace.")
        return cls(canonical(value))

    @classmethod
    def from_snapshot(cls, value):
        closed(value, {"schema_version", "resource_id", "revision", "environment_kind",
                       "state", "data", "blockers"})
        identity = cls.from_dict(value["data"])
        require(value["schema_version"] == "snapshot/1" and value["resource_id"] == RESOURCE
                and value["revision"] == identity.revision
                and value["environment_kind"] == identity.to_dict()["environment_kind"]
                and value["state"] == "READY" and value["blockers"] == [],
                "Workspace snapshot identity/revision не подтверждена.")
        return identity

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return sha256(self.data_json.encode()).hexdigest()

    def to_snapshot(self):
        return snapshot(RESOURCE, self.revision, self.to_dict()["environment_kind"], self.to_dict())


def _physical_binding(directory):
    try:
        directory = Path(directory)
        folder = directory.lstat()
        database = (directory / "registry.sqlite3").lstat()
        require(stat.S_ISDIR(folder.st_mode) and stat.S_ISREG(database.st_mode),
                "Workspace storage должна быть local directory/regular DB.",
                code="WORKSPACE_STORAGE_UNAVAILABLE", status=503,
                category="RESOURCE", stage="workspace-identity")
        binding = dict(resolved_path=str(directory),
            directory=dict(device=folder.st_dev, inode=folder.st_ino),
            database=dict(device=database.st_dev, inode=database.st_ino))
        return sha256(canonical(binding).encode()).hexdigest()
    except OSError as error:
        raise ContractError("WORKSPACE_STORAGE_UNAVAILABLE",
            "Локальная база workspace недоступна.", status=503, category="RESOURCE",
            stage="workspace-identity") from error


class WorkspaceIdentityStore:
    """Uses only the existing registry writer; adopted once by the local API."""
    def __init__(self, registry, *, namespace_id, source_fingerprint):
        require(identifier(namespace_id) and sha(source_fingerprint), "Exact API source context required.")
        self.registry = registry
        self.namespace_id = namespace_id
        self.source_fingerprint = source_fingerprint
        self.storage_binding = _physical_binding(registry.directory)
        self._initialize()
        self.record_json = canonical(self._record())

    def _initialize(self):
        db = self.registry.db
        names = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)",
            ("workspace_identity_schema", "application_workspace_identity"))}
        require(not names or len(names) == 2, "Неполная schema workspace identity.",
                code="WORKSPACE_IDENTITY_STORAGE_INVALID", status=503,
                category="RESOURCE", stage="workspace-identity")
        if names:
            return
        require(not db.in_transaction, "Workspace identity migration requires an idle sole writer.")
        directory = self.registry.directory / "schema_backups"
        directory.mkdir(mode=0o700, exist_ok=True)
        require(not directory.is_symlink(), "Workspace schema backup must be local/private.")
        path = directory / ("before-workspace-identity-v1-" + str(uuid.uuid4()) + ".sqlite3")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        # CPython3.12 Connection.backup preserves the entire database, including
        # other component tables: https://docs.python.org/3.12/library/sqlite3.html#sqlite3.Connection.backup
        with sqlite3.connect(path) as backup:
            db.backup(backup)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        sync_directory(directory)
        record = dict(schema_version="application-workspace-identity/1",
            workspace_id=str(uuid.uuid4()), environment_kind=self.registry.environment_kind,
            adoption="FIRST_API_IDENTITY_ADOPTION")
        body = canonical(record)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("CREATE TABLE workspace_identity_schema(version INTEGER NOT NULL CHECK(version=1))")
            db.execute("INSERT INTO workspace_identity_schema VALUES(1)")
            db.execute("""CREATE TABLE application_workspace_identity(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                body TEXT NOT NULL, body_sha256 TEXT NOT NULL)""")
            db.execute("INSERT INTO application_workspace_identity VALUES(1,?,?)",
                       (body, sha256(body.encode()).hexdigest()))
            db.execute("COMMIT")
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        sync_directory(self.registry.directory)

    def _record(self):
        try:
            require(self.registry.db.execute("SELECT version FROM workspace_identity_schema").fetchall() == [(1,)],
                    "Unsupported workspace identity schema.")
            rows = self.registry.db.execute(
                "SELECT singleton,body,body_sha256 FROM application_workspace_identity").fetchall()
            require(len(rows) == 1 and rows[0][0] == 1 and isinstance(rows[0][1], str)
                    and len(rows[0][1].encode()) <= 4096
                    and sha256(rows[0][1].encode()).hexdigest() == rows[0][2],
                    "Workspace identity record checksum invalid.")
            record = json.loads(rows[0][1])
            closed(record, {"schema_version", "workspace_id", "environment_kind", "adoption"})
            require(record["schema_version"] == "application-workspace-identity/1"
                    and _uuid4(record["workspace_id"])
                    and record["environment_kind"] == self.registry.environment_kind
                    and record["adoption"] == "FIRST_API_IDENTITY_ADOPTION",
                    "Workspace identity record invalid.")
            return record
        except (sqlite3.Error, ValueError, TypeError) as error:
            raise ContractError("WORKSPACE_IDENTITY_STORAGE_INVALID",
                "Identity локальной базы не подтверждена; исходный запрос сохранён.",
                status=503, category="RESOURCE", stage="workspace-identity") from error

    def read(self):
        record = self._record()
        require(canonical(record) == self.record_json
                and _physical_binding(self.registry.directory) == self.storage_binding,
                "Workspace или файл базы изменился; исходный запрос нельзя переназначить.",
                code="WORKSPACE_STORAGE_CHANGED", status=503,
                category="RESOURCE", stage="workspace-identity")
        return WorkspaceIdentityView.from_dict(dict(
            schema_version="workspace-identity/1", workspace_id=record["workspace_id"],
            namespace_id=self.namespace_id, source_fingerprint=self.source_fingerprint,
            environment_kind=self.registry.environment_kind,
            storage_instance_revision=self.storage_binding,
            binding_kind="LOCAL_PATH_DEVICE_INODE_NOT_CONTENT",
            adoption=record["adoption"], scientific_execution="NOT_RUN")).to_snapshot()
