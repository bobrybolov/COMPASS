"""Private local transfer-part staging; no API, application DB or artifact acceptance.

Caller authentication, authoritative clock qualification, quota allocation and
server admission remain external requirements. This helper creates no worker,
connects to no server and never turns staged bytes into a registered input.
"""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import fcntl
import json
import os
import stat

from .contracts import ContractError, canonical, identifier, require
from .records import environment, sha
from .registry import assert_local_filesystem
from .remote_transfer_bytes import _manifest, _part, verify_transfer_file
from .remote_transfer_contract import PART_MAX_BYTES, TransferCreateCommand, TransferManifest, TransferPartReceipt

SCHEMA = "transfer-staging/1"


def _utc(value):
    require(type(value) is str, "Explicit authoritative UTC string required.")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as error:
        raise ContractError("REMOTE_TRANSFER_CLOCK_INVALID", "Invalid explicit UTC.") from error
    require(result.tzinfo is not None and result.utcoffset() == timedelta(0),
            "Explicit UTC without a local clock fallback is required.",
            code="REMOTE_TRANSFER_CLOCK_INVALID")
    return result


def _private(fd, *, directory=False):
    value = os.fstat(fd)
    require((stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode))
            and value.st_uid == os.getuid() and value.st_mode & 0o077 == 0
            and (directory or value.st_nlink == 1),
            "Private owned directory/independent regular file required.",
            code="REMOTE_TRANSFER_STORAGE_INVALID")
    return value


def _root_fd(path):
    require(path.is_absolute() and ".." not in path.parts,
            "Explicit absolute caller-owned staging root without traversal required.")
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        _private(fd, directory=True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _identity(value):
    return value.st_dev, value.st_ino


class TransferPartStaging:
    """One explicit transfer, one flock owner, no implicit create/reclaim/replay."""
    @classmethod
    def create(cls, root, command, *, transfer_id, expected_project_id,
               expected_environment_kind, expected_server_id, source_fingerprint,
               total_byte_limit, metadata_byte_limit, now_utc):
        return cls(root, command, transfer_id=transfer_id,
            expected_project_id=expected_project_id,
            expected_environment_kind=expected_environment_kind,
            expected_server_id=expected_server_id, source_fingerprint=source_fingerprint,
            total_byte_limit=total_byte_limit, metadata_byte_limit=metadata_byte_limit,
            now_utc=now_utc, create=True)

    @classmethod
    def open_existing(cls, root, command, *, transfer_id, expected_project_id,
                      expected_environment_kind, expected_server_id, source_fingerprint,
                      total_byte_limit, metadata_byte_limit, now_utc):
        return cls(root, command, transfer_id=transfer_id,
            expected_project_id=expected_project_id,
            expected_environment_kind=expected_environment_kind,
            expected_server_id=expected_server_id, source_fingerprint=source_fingerprint,
            total_byte_limit=total_byte_limit, metadata_byte_limit=metadata_byte_limit,
            now_utc=now_utc, create=False)

    def __init__(self, root, command, *, transfer_id, expected_project_id,
                 expected_environment_kind, expected_server_id, source_fingerprint,
                 total_byte_limit, metadata_byte_limit, now_utc, create):
        require(type(create) is bool, "Explicit internal create/open mode required.")
        self._root = self._dir = self._lock = None
        self._root_path = Path(root)
        require(type(command) is TransferCreateCommand,
                "Exact immutable original transfer command required.")
        self._command = TransferCreateCommand.from_dict(command.to_dict())
        data = self.command.to_dict()
        require(identifier(transfer_id) and len(transfer_id) <= 128
                and identifier(expected_project_id) and environment(expected_environment_kind)
                and data["project_id"] == expected_project_id
                and data["environment_kind"] == expected_environment_kind
                and type(expected_server_id) is str and 0 < len(expected_server_id) <= 4096
                and expected_server_id.strip() == expected_server_id
                and all(ord(c) >= 32 for c in expected_server_id)
                and sha(source_fingerprint),
                "Independent original project/namespace/server/source context required.",
                code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        require(type(total_byte_limit) is int and total_byte_limit > 0
                and data["total_bytes"] <= total_byte_limit
                and type(metadata_byte_limit) is int
                and 0 < metadata_byte_limit <= PART_MAX_BYTES,
                "Explicit staging data and bounded metadata quotas required.",
                code="REMOTE_TRANSFER_QUOTA_EXCEEDED")
        self._metadata_limit = metadata_byte_limit
        self._transfer_id = transfer_id
        self._name = sha256(transfer_id.encode()).hexdigest()
        self._manifest, self._file, self._parts = _manifest(
            TransferManifest.from_dict(data["manifest"]), data["manifest_sha256"])
        self._expires = _utc(data["expires_at_utc"])
        current = _utc(now_utc)
        require(not create or current < self._expires, "Expired transfer cannot be created.",
                code="REMOTE_TRANSFER_EXPIRED")
        try:
            self._root = _root_fd(self.root)
            self._filesystem = assert_local_filesystem(self.root)
            require(self.filesystem in {"ext4", "xfs", "btrfs"},
                    "Persistent local staging required; no network/shared/tmpfs root.",
                    code="REMOTE_TRANSFER_FILESYSTEM_UNQUALIFIED")
            self._root_identity = _identity(_private(self._root, directory=True))
            if create:
                os.mkdir(self._name, mode=0o700, dir_fd=self._root)
                os.fsync(self._root)  # New directory link durable BEFORE metadata/part acceptance.
            self._dir = os.open(self._name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=self._root)
            self._dir_identity = _identity(_private(self._dir, directory=True))
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            if create:
                flags |= os.O_CREAT | os.O_EXCL
            self._lock = os.open("owner.lock", flags, 0o600, dir_fd=self._dir)
            _private(self._lock)
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ContractError("REMOTE_TRANSFER_WRITER_BUSY",
                    "Another staging owner still holds the lock.", status=409) from error
            record = dict(schema_version=SCHEMA, transfer_id=transfer_id,
                expected_server_id=expected_server_id, source_fingerprint=source_fingerprint,
                root_device_inode=list(self._root_identity),
                staging_device_inode=list(self._dir_identity),
                lock_device_inode=list(_identity(_private(self._lock))),
                total_byte_limit=total_byte_limit, metadata_byte_limit=metadata_byte_limit,
                command=data, scientific_acceptance="NOT_IMPLIED_BY_TRANSFER")
            self._metadata = canonical(record).encode()
            require(len(self._metadata) <= metadata_byte_limit,
                    "Canonical original context exceeds explicit metadata quota.",
                    code="REMOTE_TRANSFER_QUOTA_EXCEEDED")
            if create:
                fd = os.open("context.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=self._dir)
                try:
                    self._write_all(fd, self._metadata)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.fsync(self._lock)
                os.fsync(self._dir)
            self._guard()
        except BaseException:
            self.close()
            raise

    @property
    def root(self):
        return self._root_path

    @property
    def command(self):
        return self._command

    @property
    def manifest(self):
        return self._manifest

    @property
    def metadata_limit(self):
        return self._metadata_limit

    @property
    def transfer_id(self):
        return self._transfer_id

    @property
    def filesystem(self):
        return self._filesystem

    @staticmethod
    def _write_all(fd, payload):
        view = memoryview(payload)
        offset = 0
        while offset < len(view):
            count = os.write(fd, view[offset:])
            if count <= 0:
                raise OSError("Staging write made no progress.")
            offset += count

    def _read(self, name, *, limit):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self._dir)
        try:
            before = _private(fd)
            require(before.st_size <= limit, "Staged file exceeds immutable byte bound.",
                    code="REMOTE_TRANSFER_SIZE_MISMATCH")
            pieces, size = [], 0
            while True:
                block = os.read(fd, min(65536, limit - size + 1))
                if not block:
                    break
                pieces.append(block)
                size += len(block)
                require(size <= limit, "Staged file grew beyond bound.",
                        code="REMOTE_TRANSFER_SIZE_MISMATCH")
            after = _private(fd)
            current = os.stat(name, dir_fd=self._dir, follow_symlinks=False)
            sig = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink)
            require(size == before.st_size and sig(before) == sig(after) == sig(current),
                    "Staged file changed during readback.",
                    code="REMOTE_TRANSFER_STAGED_FILE_CHANGED")
            return b"".join(pieces)
        finally:
            os.close(fd)

    def _guard(self):
        require(self._root is not None and self._dir is not None and self._lock is not None,
                "Staging owner is closed.")
        current = _root_fd(self.root)
        try:
            require(_identity(os.fstat(current)) == self._root_identity,
                    "Physical staging root changed.", code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        finally:
            os.close(current)
        _private(self._dir, directory=True)
        owned_lock = _private(self._lock)
        current_lock = os.stat("owner.lock", dir_fd=self._dir, follow_symlinks=False)
        require(stat.S_ISREG(current_lock.st_mode) and _identity(current_lock) == _identity(owned_lock),
                "Staging writer lock path changed.", code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        value = os.stat(self._name, dir_fd=self._root, follow_symlinks=False)
        require(stat.S_ISDIR(value.st_mode) and _identity(value) == self._dir_identity,
                "Physical transfer directory changed.", code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        require(self._read("context.json", limit=self.metadata_limit) == self._metadata,
                "Original transfer context is missing, malformed, changed or unsupported.",
                code="REMOTE_TRANSFER_CONTEXT_MISMATCH")

    def _active(self, now_utc):
        self._guard()
        require(_utc(now_utc) < self._expires, "Transfer expired; retain staged bytes.",
                code="REMOTE_TRANSFER_EXPIRED")

    def _part_name(self, index):
        require(type(index) is int and 0 <= index < len(self._parts),
                "Part index outside original manifest.",
                code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        return "part-" + str(index).zfill(5) + ".bin"

    def _inventory(self):
        names = set(os.listdir(self._dir))
        allowed = {"context.json", "owner.lock"} | {
            self._part_name(i) for i in range(len(self._parts))}
        return names, names - allowed

    def _clean_inventory(self):
        names, unexpected = self._inventory()
        require(not unexpected, "Pending or unknown staging entries require explicit reconciliation.",
                code="REMOTE_TRANSFER_STAGING_INCOMPLETE")
        return names

    def _read_part(self, index):
        name = self._part_name(index)
        payload = self._read(name, limit=self._parts[index]["size_bytes"])
        _part(payload, declared=self._parts[index], content_length=self._parts[index]["size_bytes"])
        return payload

    def put_part(self, index, payload, *, now_utc):
        self._active(now_utc)
        name = self._part_name(index)
        _part(payload, declared=self._parts[index], content_length=self._parts[index]["size_bytes"])
        names = self._clean_inventory()
        if name in names:
            self._read_part(index)  # Readback, never blindly overwrite an apparent duplicate.
        else:
            pending = ".pending-" + name
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=self._dir)
            try:
                self._write_all(fd, payload)
                os.fsync(fd)
                # link is no-replace; an unexpected competing destination is never overwritten.
                os.link(pending, name, src_dir_fd=self._dir, dst_dir_fd=self._dir,
                        follow_symlinks=False)
                os.unlink(pending, dir_fd=self._dir)
                os.fsync(fd)
                os.fsync(self._dir)
            finally:
                os.close(fd)  # Interrupted/ENOSPC pending files are deliberately retained.
            self._read_part(index)
        # Trusted producer of the existing DTO after actual readback; parser stays unchanged.
        return TransferPartReceipt(canonical(dict(transfer_id=self.transfer_id,
            part_index=index, size_bytes=len(payload), sha256=self._parts[index]["sha256"],
            verified=True)))

    def read_part(self, index, *, now_utc):
        self._active(now_utc)
        self._clean_inventory()
        return self._read_part(index)

    def query(self, *, now_utc):
        self._guard()
        expired = _utc(now_utc) >= self._expires
        names, unexpected = self._inventory()
        verified, reason = [], None
        if unexpected:
            reason = "UNRECONCILED_STAGING_FILES"
        else:
            for index in range(len(self._parts)):
                if self._part_name(index) not in names:
                    continue
                try:
                    self._read_part(index)
                    verified.append(index)
                except (ContractError, OSError):
                    reason = "STAGED_PART_READBACK_FAILED"
                    break
        state = ("EXPIRED_PARTS_RETAINED" if expired else "INCOMPLETE_STAGING" if reason else
                 "PARTS_PRESENT_UNFINALIZED" if len(verified) == len(self._parts) else "PARTIAL_STAGING")
        return dict(schema_version="transfer-staging-status/1", transfer_id=self.transfer_id,
                    command_id=self.command.to_dict()["command_id"],
                    manifest_sha256=self.manifest.revision, state=state, reason=reason,
                    verified_parts=verified, part_count=len(self._parts),
                    whole_file_verified=False, permits_artifact_registration=False,
                    scientific_acceptance="NOT_IMPLIED_BY_TRANSFER",
                    worker_exit_proven=False)

    def verify_complete(self, *, now_utc):
        self._active(now_utc)
        self._clean_inventory()
        return verify_transfer_file(((i, self._read_part(i)) for i in range(len(self._parts))),
            manifest=self.manifest, expected_manifest_sha256=self.manifest.revision)

    def close(self):
        for name in ("_lock", "_dir", "_root"):
            fd = getattr(self, name, None)
            if fd is not None:
                setattr(self, name, None)
                os.close(fd)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
