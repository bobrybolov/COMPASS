"""Worker-side staging only: no database handle, no scientific defaults."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from .contracts import canonical, closed, identifier, integer, require
from .artifact_storage_contract import ArtifactSpec

MANIFEST_LIMIT = 2 * 1024 * 1024
JSON_PAYLOAD_LIMIT = 65 * 1024 * 1024


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def hash_regular(path, *, limit):
    """Bounded memory even for large arrays; no links/devices/FIFOs."""
    require(type(limit) is int and limit >= 0, "Некорректный remaining byte budget.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= limit,
                "Artifact file не является bounded independent regular file.", code="INVALID_ARTIFACT_FILE")
        digest = sha256()
        size = 0
        while True:
            chunk = os.read(fd, min(1024 * 1024, limit - size + 1))
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            require(size <= limit, "Artifact превышает byte limit.", code="ARTIFACT_BYTE_LIMIT")
        after = os.fstat(fd)
        require(size == before.st_size and (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns),
                "Artifact изменился во время readback.", code="ARTIFACT_CHANGED")
        return size, digest.hexdigest()
    finally:
        os.close(fd)


def read_regular(path, *, limit):
    require(type(limit) is int and 0 <= limit <= MANIFEST_LIMIT, "JSON read ограничен manifest budget.")
    return _read_regular_bytes(path,limit=limit)


def read_json_payload(path,*,limit):
    """Separate bounded metadata payload budget; manifest ceiling stays unchanged."""
    require(type(limit) is int and 0<=limit<=JSON_PAYLOAD_LIMIT,
            "JSON payload read exceeds its supported byte ceiling.",code="ARTIFACT_JSON_PAYLOAD_LIMIT")
    return _read_regular_bytes(path,limit=limit)


def _read_regular_bytes(path,*,limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= limit,
                "Некорректный JSON artifact file.", code="INVALID_ARTIFACT_FILE")
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, min(65536, limit - size + 1))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            require(size <= limit, "JSON artifact превышает byte limit.", code="ARTIFACT_BYTE_LIMIT")
        after=os.fstat(fd)
        current=os.stat(path,follow_symlinks=False)
        identity=lambda v:(v.st_dev,v.st_ino,v.st_size,v.st_mtime_ns,v.st_ctime_ns,v.st_nlink)
        require(size==st.st_size and identity(st)==identity(after)==identity(current),
                "JSON artifact изменился.",code="ARTIFACT_CHANGED")
        return b"".join(chunks)
    finally:
        os.close(fd)


def validate_ticket(value):
    closed(value, {"schema_version", "ticket_id", "spec", "spec_sha256", "attempt_id", "job_id", "fencing_token"})
    spec = ArtifactSpec.from_dict(value["spec"])
    require(value["schema_version"] == "artifact-ticket/1" and identifier(value["ticket_id"]) and
            identifier(value["attempt_id"]) and (value["job_id"] is None or identifier(value["job_id"])) and
            integer(value["fencing_token"]) and value["fencing_token"] > 0 and value["spec_sha256"] == spec.sha256,
            "Некорректный immutable staging ticket.")
    return value


def validate_filename(name):
    require(identifier(name) and name not in {".", "..", "manifest.json"} and len(name) <= 180,
            "Staging поддерживает явные flat payload names.", code="INVALID_ARTIFACT_PATH")


class StageWriter:
    """An allocated private directory; final rename and DB remain controller-owned."""
    def __init__(self, directory, ticket):
        self.directory = Path(directory)
        self.ticket = json.loads(canonical(validate_ticket(ticket)))
        require(self.directory.is_dir() and not self.directory.is_symlink(), "Нет staging directory.")
        self.entries = {}
        self.total = 0

    def write(self, name, chunks):
        validate_filename(name)
        require(name not in self.entries and not (self.directory / "manifest.json").exists(),
                "Artifact staging уже sealed или filename повторён.", code="STAGING_SEALED")
        limit = self.ticket["spec"]["byte_limit"]
        digest = sha256()
        size = 0
        fd = os.open(self.directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            for chunk in chunks:
                require(isinstance(chunk, bytes), "Staging принимает explicit bytes chunks.")
                size += len(chunk)
                require(self.total + size <= limit, "Artifact превышает byte limit.", code="ARTIFACT_BYTE_LIMIT")
                file.write(chunk)
                digest.update(chunk)
            file.flush()
            os.fsync(file.fileno())
        checked_size,checked_sha=hash_regular(self.directory/name,limit=limit)
        require(checked_size==size and checked_sha==digest.hexdigest(),
                "Staging readback hash mismatch.", code="ARTIFACT_HASH_MISMATCH")
        self.entries[name] = {"path": name, "size_bytes": size, "sha256": digest.hexdigest()}
        self.total += size

    def seal(self):
        require(self.entries, "Пустой payload inventory запрещён; valid-empty требует полноценного format manifest.")
        manifest = {"schema_version": "artifact-manifest/1", "ticket": self.ticket,
                    "files": [self.entries[k] for k in sorted(self.entries)]}
        body = canonical(manifest).encode()
        require(len(body) <= MANIFEST_LIMIT, "Слишком большой artifact manifest.")
        fd = os.open(self.directory / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(body)
            file.flush()
            os.fsync(file.fileno())
        sync_directory(self.directory)
        return sha256(body).hexdigest()
