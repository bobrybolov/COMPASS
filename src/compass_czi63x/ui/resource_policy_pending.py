"""Private UI-only resource-policy command journal; never an application/scientific artifact."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import stat
import uuid

from compass_czi63x.contracts import canonical, closed, identifier
from compass_czi63x.records import sha, environment
from compass_czi63x.resource_contract import ResourcePolicy
from compass_czi63x.sources import parse_json
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Command

SCHEMA = "compass.ui-pending-resource-policy/1"
POLICY_PATH = "/v1/platform/admission/policy"
MAX_BYTES = 131072


class PolicyJournalError(ValueError):
    pass


@dataclass(frozen=True)
class PendingResourcePolicy:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def command(self):
        value = self.data["command"]
        return Command.create(value["payload"], expected_revision=value["expected_revision"],
                              environment_kind=value["environment_kind"], command_id=value["command_id"])

    @property
    def workspace(self):
        return WorkspaceIdentityView.from_snapshot(self.data["workspace"])

    @classmethod
    def create(cls, command, *, workspace, host, port):
        if type(command) is not Command or type(workspace) is not WorkspaceIdentityView:
            raise PolicyJournalError("Exact immutable command and workspace required.")
        identity = workspace.to_dict()
        value = dict(schema_version=SCHEMA, namespace_id=identity["namespace_id"],
            source_fingerprint=identity["source_fingerprint"], environment_kind=identity["environment_kind"],
            recipient=dict(host=host,port=port,method="POST",path=POLICY_PATH),
            workspace=workspace.to_snapshot(),command=json.loads(command.to_bytes()),
            outcome="OUTCOME_UNCONFIRMED")
        value["record_sha256"] = sha256(canonical(value).encode()).hexdigest()
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
                "recipient","workspace","command","outcome","record_sha256"})
            if (value["schema_version"] != SCHEMA or value["outcome"] != "OUTCOME_UNCONFIRMED"
                    or not identifier(value["namespace_id"]) or not sha(value["source_fingerprint"])
                    or not environment(value["environment_kind"])):
                raise ValueError("unsupported journal identity/version/outcome")
            plain = {k:v for k,v in value.items() if k != "record_sha256"}
            if sha256(canonical(plain).encode()).hexdigest() != value["record_sha256"]:
                raise ValueError("journal digest mismatch")
            target = value["recipient"]
            closed(target, {"host","port","method","path"})
            if (target["host"] != "127.0.0.1" or type(target["port"]) is not int
                    or not 1 <= target["port"] <= 65535 or target["method"] != "POST"
                    or target["path"] != POLICY_PATH):
                raise ValueError("original loopback policy recipient required")
            workspace = WorkspaceIdentityView.from_snapshot(value["workspace"])
            identity = workspace.to_dict()
            if any(identity[k] != value[k] for k in
                    ("namespace_id","source_fingerprint","environment_kind")):
                raise ValueError("workspace differs from pending context")
            raw = value["command"]
            closed(raw, {"command_id","expected_revision","environment_kind","payload"})
            command = Command.create(raw["payload"],expected_revision=raw["expected_revision"],
                environment_kind=raw["environment_kind"],command_id=raw["command_id"])
            if not sha(command.expected_revision) or command.environment_kind != value["environment_kind"]:
                raise ValueError("command scope/CAS mismatch")
            closed(raw["payload"], {"policy"})
            policy = ResourcePolicy.from_dict(raw["payload"]["policy"]).to_dict()
            if policy["source_fingerprint"] != value["source_fingerprint"]:
                raise ValueError("policy differs from original source")
            text = canonical(value)
            if len(text.encode()) > MAX_BYTES:
                raise ValueError("pending record exceeds bound")
            return cls(text)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise PolicyJournalError("Pending policy record is invalid; preserve original bytes.") from error


class ResourcePolicyJournal:
    """One private locked slot per namespace/environment, including unknown outcomes."""
    def __init__(self, root, *, namespace_id, environment_kind):
        self._dir = self._lock = None
        self.namespace_id, self.environment_kind = namespace_id, environment_kind
        self.root = Path(root)
        if not identifier(namespace_id) or not environment(environment_kind):
            raise PolicyJournalError("Explicit namespace/environment required.")
        try:
            # Walk with anchored no-follow dirfds; no symlink parent can redirect the journal.
            absolute = Path(os.path.abspath(self.root))
            fd = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for component in absolute.parts[1:]:
                    try:
                        os.mkdir(component,mode=0o700,dir_fd=fd)
                        os.fsync(fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(component,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=fd)
                    os.close(fd)
                    fd = next_fd
                self._private(fd,directory=True)
                name = sha256(namespace_id.encode()).hexdigest()+"-"+environment_kind
                try:
                    os.mkdir(name,mode=0o700,dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
                self._dir = os.open(name,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=fd)
            finally:
                os.close(fd)
            self._private(self._dir,directory=True)
            self._lock = os.open("owner.lock",os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 0o600,dir_fd=self._dir)
            self._private(self._lock)
            fcntl.flock(self._lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError,ValueError) as error:
            self.close()
            raise PolicyJournalError("Policy journal unavailable or owned by another client.") from error

    @staticmethod
    def _private(fd, *, directory=False):
        value = os.fstat(fd)
        right_kind = stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)
        if (not right_kind or value.st_uid != os.getuid() or value.st_mode & 0o077
                or not directory and value.st_nlink != 1):
            raise PolicyJournalError("Journal must be private, owned, regular and not hard-linked.")

    def _open(self):
        if self._dir is None or self._lock is None:
            raise PolicyJournalError("Journal is closed.")

    def load(self):
        self._open()
        try:
            fd = os.open("pending.json",os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=self._dir)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise PolicyJournalError("Cannot safely read pending policy; preserve it.") from error
        try:
            self._private(fd)
            if os.fstat(fd).st_size > MAX_BYTES:
                raise PolicyJournalError("Pending policy size bound.")
            with os.fdopen(fd,"rb",closefd=False) as stream:
                raw = stream.read(MAX_BYTES+1)
            if len(raw) > MAX_BYTES:
                raise PolicyJournalError("Pending policy size bound.")
            record = PendingResourcePolicy.parse(parse_json(raw,"UI pending resource policy"))
            if (record.data["namespace_id"] != self.namespace_id
                    or record.data["environment_kind"] != self.environment_kind):
                raise PolicyJournalError("Pending policy belongs to another namespace.")
            return record
        except PolicyJournalError:
            raise
        except Exception as error:
            raise PolicyJournalError("Pending policy could not be validated; preserve bytes.") from error
        finally:
            os.close(fd)

    def save_before_submit(self, record):
        self._open()
        record = PendingResourcePolicy.parse(record.data)
        prior = self.load()
        if prior is not None:
            if prior.record_json != record.record_json:
                raise PolicyJournalError("Another original pending policy must be retained.")
            return
        if (record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PolicyJournalError("Pending policy namespace differs.")
        raw = record.record_json.encode()
        name = ".next-"+str(uuid.uuid4())
        fd = os.open(name,os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,0o600,dir_fd=self._dir)
        try:
            with os.fdopen(fd,"wb",closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(fd)
            os.replace(name,"pending.json",src_dir_fd=self._dir,dst_dir_fd=self._dir)
            os.fsync(self._dir)
        finally:
            os.close(fd)
            try:
                os.unlink(name,dir_fd=self._dir)
            except FileNotFoundError:
                pass

    def verify_original(self, record):
        current = self.load()
        if current is None or current.record_json != record.record_json:
            raise PolicyJournalError("Original pending policy was changed or lost.")

    def resolve(self, record):
        self.verify_original(record)
        os.unlink("pending.json",dir_fd=self._dir)
        os.fsync(self._dir)

    def close(self):
        for name in ("_lock","_dir"):
            fd = getattr(self,name,None)
            if fd is not None:
                setattr(self,name,None)
                os.close(fd)

    def __del__(self):
        try:
            self.close()
        except OSError:
            pass
