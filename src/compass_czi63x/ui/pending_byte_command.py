"""UI-only crash journal. A restored request has no verified server workspace identity.

No credentials, application DB, raw input or scientific result is written here.
One process owns one bounded pending command per namespace/environment.
"""
from dataclasses import dataclass
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import stat

from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from .byte_check_requests import BytePreparationAttempt, PreparedByteCheckView

SCHEMA = "compass.ui-pending-byte-command/1"
GUARDED_SCHEMA = "compass.ui-pending-byte-command/2"
LOCAL_AUTH_POLICY = "AUTHENTICATED_LOCAL_WORKSPACE_IDENTITY_V1"
MAX_BYTES = 262144


class PendingCommandError(ValueError):
    pass


@dataclass(frozen=True)
class PendingByteCommand:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def restored_state(self):
        return "UNVERIFIED_WORKSPACE_IDENTITY"

    @property
    def auth_confirmation_policy(self):
        # Absence is legacy unknown, never an implicit accepted policy.
        return self.data.get("auth_confirmation_policy")

    @property
    def workspace(self):
        value = self.data.get("workspace")
        return None if value is None else WorkspaceIdentityView.from_snapshot(value)

    @property
    def workspace_revision(self):
        identity = self.workspace
        return None if identity is None else identity.revision

    @property
    def prepared(self):
        data = self.data
        plan = DeclaredBytePlan.from_dict(data["prepared"]["command"]["payload"]["spec"]["task_spec"]["plan"])
        attempt = BytePreparationAttempt(plan, canonical(data["request"]))
        return PreparedByteCheckView.parse(data["prepared"], attempt)

    @classmethod
    def create(cls, attempt, prepared, *, host, port, workspace=None, auth_confirmation_policy=None):
        data = dict(schema_version=SCHEMA,
                    namespace_id=attempt.body["namespace_id"],
                    source_fingerprint=attempt.body["source_fingerprint"],
                    environment_kind=attempt.body["environment_kind"],
                    recipient=dict(host=host, port=port, method="POST", path="/v1/jobs"),
                    request=attempt.body, prepared=prepared.data,
                    outcome="OUTCOME_UNCONFIRMED")
        if workspace is not None:
            if not isinstance(workspace, WorkspaceIdentityView):
                raise PendingCommandError("Exact shared workspace identity required.")
            data["schema_version"] = GUARDED_SCHEMA
            data["workspace"] = workspace.to_snapshot()
        if auth_confirmation_policy is not None:
            if workspace is None or auth_confirmation_policy != LOCAL_AUTH_POLICY:
                raise PendingCommandError("Exact captured local confirmation policy and workspace required.")
            data["auth_confirmation_policy"] = auth_confirmation_policy
        data["record_sha256"] = sha256(canonical(data).encode()).hexdigest()
        return cls.parse(data)

    @classmethod
    def parse(cls, data):
        try:
            keys = {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
                    "recipient", "request", "prepared", "outcome", "record_sha256"}
            if not isinstance(data, dict):
                raise ValueError("closed journal object required")
            version = data.get("schema_version")
            if version == GUARDED_SCHEMA:
                keys = keys | {"workspace"}
                if "auth_confirmation_policy" in data:
                    keys = keys | {"auth_confirmation_policy"}
                    if data["auth_confirmation_policy"] != LOCAL_AUTH_POLICY:
                        raise ValueError("unsupported original auth confirmation policy")
            if set(data) != keys:
                raise ValueError("closed journal schema required")
            if version not in {SCHEMA, GUARDED_SCHEMA} or data["outcome"] != "OUTCOME_UNCONFIRMED":
                raise ValueError("unsupported journal version/outcome")
            if version == GUARDED_SCHEMA:
                identity = WorkspaceIdentityView.from_snapshot(data["workspace"])
                if any(identity.to_dict()[k] != data[k] for k in (
                        "namespace_id", "source_fingerprint", "environment_kind")):
                    raise ValueError("workspace differs from original request context")
            recipient = data["recipient"]
            if (not isinstance(recipient, dict) or set(recipient) != {"host", "port", "method", "path"}
                    or recipient["host"] != "127.0.0.1" or type(recipient["port"]) is not int
                    or not 1 <= recipient["port"] <= 65535
                    or recipient["method"] != "POST" or recipient["path"] != "/v1/jobs"):
                raise ValueError("exact original loopback recipient required")
            plain = {k: v for k, v in data.items() if k != "record_sha256"}
            if sha256(canonical(plain).encode()).hexdigest() != data["record_sha256"]:
                raise ValueError("journal digest mismatch")
            plan = DeclaredBytePlan.from_dict(data["prepared"]["command"]["payload"]["spec"]["task_spec"]["plan"])
            attempt = BytePreparationAttempt(plan, canonical(data["request"]))
            PreparedByteCheckView.parse(data["prepared"], attempt)
            if any(data[k] != attempt.body[k] for k in
                   ("namespace_id", "source_fingerprint", "environment_kind")):
                raise ValueError("journal identity differs from original request")
            encoded = canonical(data)
            if len(encoded.encode()) > MAX_BYTES:
                raise ValueError("journal size limit")
            return cls(encoded)
        except Exception as error:
            if isinstance(error, PendingCommandError):
                raise
            raise PendingCommandError("Invalid pending byte command; preserve original journal.") from error


class PendingByteJournal:
    """Private atomic single-slot journal; lock is held until close(), including unknown outcome."""
    def __init__(self, root, *, namespace_id, environment_kind):
        self.root = Path(root)
        self.namespace_id, self.environment_kind = namespace_id, environment_kind
        self._dir = self._lock = None
        if environment_kind not in ("REAL", "SYNTHETIC"):
            raise PendingCommandError("Explicit environment required.")
        try:
            missing = []
            ancestor = self.root
            while not ancestor.exists():
                missing.append(ancestor)
                ancestor = ancestor.parent
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Persist newly created cache directory entries before a command can be sent.
            for created in reversed(missing):
                parent_fd = os.open(created.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(parent_fd)
                finally:
                    os.close(parent_fd)
            root_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                self._private(root_fd, directory=True)
                name = sha256(namespace_id.encode()).hexdigest() + "-" + environment_kind
                try:
                    os.mkdir(name, mode=0o700, dir_fd=root_fd)
                except FileExistsError:
                    pass
                self._dir = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                os.fsync(root_fd)
            finally:
                os.close(root_fd)
            self._private(self._dir, directory=True)
            self._lock = os.open("owner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self._dir)
            self._private(self._lock)
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception as error:
            self.close()
            raise PendingCommandError("Pending journal is unavailable or owned by another client.") from error

    @staticmethod
    def _private(fd, *, directory=False):
        info = os.fstat(fd)
        kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if (not kind or info.st_uid != os.getuid() or info.st_mode & 0o077
                or (not directory and info.st_nlink != 1)):
            raise PendingCommandError("Journal must be a private owned regular file/directory.")

    def _open(self):
        if self._dir is None or self._lock is None:
            raise PendingCommandError("Journal is closed.")

    def load(self):
        self._open()
        try:
            fd = os.open("pending.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._dir)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise PendingCommandError("Pending journal cannot be opened safely; preserve it.") from error
        try:
            self._private(fd)
            if os.fstat(fd).st_size > MAX_BYTES:
                raise PendingCommandError("Pending journal size limit.")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise PendingCommandError("Pending journal size limit.")
            record = PendingByteCommand.parse(parse_json(raw, "UI pending byte command"))
            if (record.data["namespace_id"] != self.namespace_id
                    or record.data["environment_kind"] != self.environment_kind):
                raise PendingCommandError("Pending journal belongs to a different context.")
            return record
        except Exception as error:
            raise PendingCommandError("Pending journal is unreadable; preserve it and block submission.") from error
        finally:
            os.close(fd)

    def save_before_submit(self, record):
        self._open()
        record = PendingByteCommand.parse(record.data)
        if (record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PendingCommandError("Pending journal context mismatch.")
        if self.load() is not None:
            raise PendingCommandError("An unresolved original command already exists.")
        temporary = "pending.tmp"
        fd = None
        created = False
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=self._dir)
            created = True
            raw = record.record_json.encode()
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(temporary, "pending.json", src_dir_fd=self._dir, dst_dir_fd=self._dir)
            os.fsync(self._dir)
        except Exception as error:
            raise PendingCommandError("Journal was not durably saved; do not submit.") from error
        finally:
            if fd is not None:
                os.close(fd)
            if created:
                try:
                    os.unlink(temporary, dir_fd=self._dir)
                except FileNotFoundError:
                    pass

    def verify_original(self, record):
        current = self.load()
        if current is None or current.record_json != record.record_json:
            raise PendingCommandError("Original pending bytes differ; do not retry or remove.")

    def resolve(self, record):
        self.verify_original(record)
        try:
            os.unlink("pending.json", dir_fd=self._dir)
            os.fsync(self._dir)
        except OSError as error:
            raise PendingCommandError("Resolution could not be durably recorded; do not submit again.") from error

    def close(self):
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None
        if self._dir is not None:
            os.close(self._dir)
            self._dir = None
