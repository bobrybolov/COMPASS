"""T13 bounded readonly checkpoint bytes; no deserialization or model admission."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import stat

from .contracts import ContractError, canonical, closed, require, integer
from .records import sha
from .source_scan import _source_parent, _identity, _root_identity, IDENTITY_KEYS, FILE_FLAGS


@dataclass(frozen=True)
class CheckpointByteRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "root", "relative_path", "expected_root_identity",
            "expected_file_identity", "expected_file_sha256", "max_file_bytes", "chunk_bytes"})
        require(value["schema_version"] == "model-checkpoint-byte-request/1",
            "Explicit supported checkpoint-byte request required.")
        root, relative = value["root"], value["relative_path"]
        require(type(root) is str and type(relative) is str and root and relative
            and "\0" not in root + relative and PurePosixPath(root).is_absolute()
            and str(PurePosixPath(root)) == root and not root.startswith("//")
            and ".." not in PurePosixPath(root).parts and str(PurePosixPath(relative)) == relative
            and not PurePosixPath(relative).is_absolute()
            and all(p not in {"", ".", ".."} for p in relative.split("/"))
            and len(relative.split("/")) <= 32, "Exact rooted checkpoint location required.")
        try:
            require(len(root.encode()) <= 4096 and len(relative.encode()) <= 4096,
                "Checkpoint path exceeds its byte bound.")
        except UnicodeError as error:
            raise ContractError("MODEL_CHECKPOINT_REQUEST_INVALID", "Checkpoint paths require UTF-8.") from error
        closed(value["expected_root_identity"], {"device", "inode"})
        require(all(integer(n) for n in value["expected_root_identity"].values()),
            "Independent model-pack root identity required.")
        identity = value["expected_file_identity"]
        closed(identity, IDENTITY_KEYS)
        require(all(integer(identity[k]) for k in ("device", "inode", "size_bytes"))
            and identity["size_bytes"] > 0
            and all(type(identity[k]) is int for k in ("mtime_ns", "ctime_ns"))
            and sha(value["expected_file_sha256"]), "Nonempty checkpoint size, identity and expected SHA required.")
        require(type(value["max_file_bytes"]) is int and 1 <= value["max_file_bytes"] <= 2**63-1
            and type(value["chunk_bytes"]) is int and 1 <= value["chunk_bytes"] <= 8*1024*1024,
            "Explicit positive checkpoint and streaming limits required.",
            code="MODEL_CHECKPOINT_BYTE_LIMIT", status=413)
        require(identity["size_bytes"] <= value["max_file_bytes"], "Checkpoint exceeds explicit byte budget.",
            code="MODEL_CHECKPOINT_BYTE_LIMIT", status=413)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


class CheckpointByteLease:
    def __init__(self, handle, resolved_path, before):
        self.handle = handle
        self._resolved_path = resolved_path
        self._before = before
        self._completed = None

    @property
    def resolved_path(self):
        return self._resolved_path

    def completed_observation(self):
        require(self._completed is not None and self.handle.closed,
            "Both byte checks and handle closure must complete first.",
            code="MODEL_CHECKPOINT_OBSERVATION_INCOMPLETE", status=409)
        return json.loads(canonical(self._completed))


def _access_error(error):
    if isinstance(error, FileNotFoundError):
        raise ContractError("MODEL_NOT_INSTALLED",
            "Exact checkpoint/model pack is unavailable; no constructor or fallback allowed.", status=404) from error
    raise ContractError("MODEL_CHECKPOINT_ACCESS_FAILED",
        "Checkpoint access failed; no download, fallback or model load permitted.", status=409) from error


def _io(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except OSError as error:
        _access_error(error)


def _parent(stack, value):
    try:
        return stack.enter_context(_source_parent(value["root"], value["relative_path"],
            value["expected_root_identity"]))
    except ContractError as error:
        raise ContractError("MODEL_LOAD_MISMATCH", "Model pack root identity differs.", status=409) from error
    except OSError as error:
        _access_error(error)


def _cancel(cancel):
    try:
        stopped = cancel()
    except Exception as error:
        raise ContractError("MODEL_CHECKPOINT_CONTROL_UNAVAILABLE",
            "Checkpoint control observer failed; no model admission.", status=503) from error
    require(type(stopped) is bool, "Checkpoint control observer must return bool.",
        code="MODEL_CHECKPOINT_CONTROL_UNAVAILABLE", status=503)
    require(not stopped, "Checkpoint byte verification cancelled; no model admission.",
        code="MODEL_CHECKPOINT_CANCELLED", status=409)


def _check(handle, parent, name, value):
    require(not handle.closed, "Checkpoint handle was closed before verification completed.",
        code="MODEL_CHECKPOINT_HANDLE_CLOSED", status=409)
    current = _io(os.fstat, handle.fileno())
    path = _io(os.stat, name, dir_fd=parent, follow_symlinks=False)
    require(stat.S_ISREG(current.st_mode) and stat.S_ISREG(path.st_mode)
        and current.st_uid == os.getuid() and current.st_nlink == 1
        and current.st_mode & 0o222 == 0
        and _identity(current) == _identity(path) == value["expected_file_identity"],
        "Readonly independent checkpoint file identity differs.", code="MODEL_LOAD_MISMATCH", status=409)


def _hash(handle, value, cancel):
    _cancel(cancel)
    _io(handle.seek, 0)
    digest, completed = sha256(), 0
    size = value["expected_file_identity"]["size_bytes"]
    while True:
        _cancel(cancel)
        block = _io(handle.read, min(value["chunk_bytes"], size-completed+1))
        if not block:
            break
        completed += len(block)
        require(completed <= size, "Checkpoint grew during bounded verification.",
            code="MODEL_LOAD_MISMATCH", status=409)
        digest.update(block)
    _cancel(cancel)
    require(completed == size and digest.hexdigest() == value["expected_file_sha256"],
        "Exact checkpoint bytes differ.", code="MODEL_LOAD_MISMATCH", status=409)
    return completed


@contextmanager
def checkpoint_byte_lease(request, *, cancel):
    """Hash before/after one bounded caller scope; caller still needs model guards.

    No unpickling, torch, network, constructor, resource admission or inference.
    The caller must already own a registered bounded worker and model-pack record.
    """
    request = CheckpointByteRequest.from_dict(request.to_dict())
    value = request.to_dict()
    require(callable(cancel), "Explicit current control observer required.")
    _cancel(cancel)
    with ExitStack() as stack:
        parent, name = _parent(stack, value)
        fd = _io(os.open, name, FILE_FLAGS, dir_fd=parent)
        try:
            handle = os.fdopen(fd, "rb", buffering=0)
        except BaseException:
            os.close(fd)
            raise
        stack.callback(handle.close)
        _check(handle, parent, name, value)
        first = _hash(handle, value, cancel)
        _check(handle, parent, name, value)
        _io(handle.seek, 0)
        resolved_path = str(PurePosixPath(value["root"]) / value["relative_path"])
        lease = CheckpointByteLease(handle, resolved_path, first)
        yield lease
        # No complete observation is made when the caller raises an exception.
        current_parent, current_name = _parent(stack, value)
        require(_root_identity(_io(os.fstat, current_parent)) == _root_identity(_io(os.fstat, parent)),
            "Checkpoint directory was replaced.", code="MODEL_LOAD_MISMATCH", status=409)
        _check(handle, current_parent, current_name, value)
        second = _hash(handle, value, cancel)
        _check(handle, current_parent, current_name, value)
        completed = dict(schema_version="model-checkpoint-byte-observation/1",
            request_sha256=sha256(request.data_json.encode()).hexdigest(),
            resolved_path=resolved_path, file_identity=value["expected_file_identity"],
            expected_file_sha256=value["expected_file_sha256"], actual_file_sha256=value["expected_file_sha256"],
            bytes_hashed_before=first, bytes_hashed_after=second,
            scope="BEFORE_AND_AFTER_BOUNDED_USE_NOT_ATOMIC_FILESYSTEM_SNAPSHOT",
            model_load="NOT_ESTABLISHED_BY_BYTE_CHECK", inference_admission="NOT_GRANTED",
            scientific_qualification="NOT_RUN")
    lease._completed = completed
