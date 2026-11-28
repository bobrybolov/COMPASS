"""Pure remote transfer metadata. Parsing never transfers bytes or accepts artifacts."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .records import sha

PART_MAX_BYTES = 16777216
MAX_PARTS = 65536
ENVIRONMENTS = ("REAL", "SYNTHETIC", "DOCUMENT_ONLY")
DIRECTIONS = ("UPLOAD", "DOWNLOAD")
PURPOSES = ("RAW_IMPORT", "GT_IMPORT", "MODEL_IMPORT", "ARTIFACT_EXPORT")
STATES = ("CREATED", "TRANSFERRING", "VERIFIED", "COMPLETED", "FAILED", "CANCELLED", "EXPIRED")


def _text(value):
    return (isinstance(value, str) and bool(value) and value.strip() == value
            and all(ord(c) >= 32 for c in value))


def _positive(value, maximum=None):
    return type(value) is int and value >= 1 and (maximum is None or value <= maximum)


def _utc(value):
    if not _text(value):
        return False
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp.tzinfo is not None and timestamp.utcoffset() == timedelta(0)
    except ValueError:
        return False


def _command(value):
    require(_text(value["command_id"])
            and (value["expected_revision"] is None or _text(value["expected_revision"]))
            and value["environment_kind"] in ENVIRONMENTS,
            "Explicit command identity, nullable CAS and namespace required.")


@dataclass(frozen=True)
class _Metadata:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def revision(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def permits_artifact_registration(self):
        return False

    @property
    def scientific_acceptance(self):
        return "NOT_IMPLIED_BY_TRANSFER"


class TransferPartEntry(_Metadata):
    @classmethod
    def from_dict(cls, value):
        closed(value, {"part_index", "size_bytes", "sha256"})
        require(type(value["part_index"]) is int and value["part_index"] >= 0
                and _positive(value["size_bytes"], PART_MAX_BYTES) and sha(value["sha256"]),
                "Explicit part index, bounded size and exact byte hash required.")
        return cls(canonical(value))


class TransferFileEntry(_Metadata):
    @classmethod
    def from_dict(cls, value):
        closed(value, {"file_id", "relative_name", "size_bytes", "sha256", "parts"})
        leaf = value["relative_name"]
        require(_text(value["file_id"]) and _text(leaf)
                and leaf not in (".", "..") and "/" not in leaf and chr(92) not in leaf
                and _positive(value["size_bytes"]) and sha(value["sha256"]),
                "One safe leaf name, file identity, size and whole-file byte hash required.")
        require(isinstance(value["parts"], list) and 1 <= len(value["parts"]) <= MAX_PARTS,
                "Explicit bounded part entries required.")
        parts = [TransferPartEntry.from_dict(p).to_dict() for p in value["parts"]]
        require(sorted(p["part_index"] for p in parts) == list(range(len(parts))),
                "Parts must be unique and cover contiguous zero-based indices.",
                code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        require(sum(p["size_bytes"] for p in parts) == value["size_bytes"],
                "Declared part byte sizes differ from the declared file size.",
                code="REMOTE_TRANSFER_SIZE_MISMATCH")
        return cls(canonical(value))


class TransferManifest(_Metadata):
    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "whole_sha256_kind", "files"})
        require(value["schema_version"] == "transfer-manifest/1"
                and value["whole_sha256_kind"] == "FILE_BYTES_SHA256",
                "Explicit transfer schema and whole-file byte hash semantics required.")
        require(isinstance(value["files"], list) and len(value["files"]) == 1,
                "One file per transfer is required.", code="REMOTE_TRANSFER_SINGLE_FILE_REQUIRED")
        TransferFileEntry.from_dict(value["files"][0])
        return cls(canonical(value))


def _manifest(value):
    require(type(value) is TransferManifest, "Exact independent transfer manifest required.")
    checked = TransferManifest.from_dict(value.to_dict())
    return checked, checked.to_dict()["files"][0]


class TransferCreateCommand(_Metadata):
    @classmethod
    def from_dict(cls, value):
        closed(value, {"command_id", "expected_revision", "environment_kind", "project_id",
                       "direction", "purpose", "manifest_sha256", "artifact_or_source_id",
                       "total_bytes", "part_size_bytes", "expires_at_utc", "manifest"})
        _command(value)
        require(_text(value["project_id"]) and value["direction"] in DIRECTIONS
                and value["purpose"] in PURPOSES
                and (value["artifact_or_source_id"] is None or _text(value["artifact_or_source_id"]))
                and _positive(value["total_bytes"])
                and _positive(value["part_size_bytes"], PART_MAX_BYTES)
                and _utc(value["expires_at_utc"]),
                "Explicit transfer context, size bounds and syntactic UTC expiry required.")
        manifest, file = _manifest(TransferManifest.from_dict(value["manifest"]))
        require(sha(value["manifest_sha256"]) and value["manifest_sha256"] == manifest.revision,
                "Canonical manifest digest differs.", code="REMOTE_TRANSFER_MANIFEST_MISMATCH")
        require(value["total_bytes"] == file["size_bytes"]
                and all(p["size_bytes"] <= value["part_size_bytes"] for p in file["parts"]),
                "Declared transfer total or part bound differs.", code="REMOTE_TRANSFER_SIZE_MISMATCH")
        return cls(canonical(value))


class TransferSession(_Metadata):
    @classmethod
    def from_dict(cls, value, *, manifest, expected_project_id, expected_direction):
        closed(value, {"schema_version", "id", "project_id", "direction", "manifest_sha256",
                       "total_bytes", "part_count", "verified_parts", "state", "whole_sha256",
                       "expires_at_utc", "reason", "scientific_acceptance"})
        manifest, file = _manifest(manifest)
        require(_text(expected_project_id) and expected_direction in DIRECTIONS,
                "Independent project and direction context required.")
        require(value["schema_version"] == "transfer-session/1" and _text(value["id"])
                and value["project_id"] == expected_project_id
                and value["direction"] == expected_direction,
                "Transfer session belongs to another project or direction.",
                code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        require(sha(value["manifest_sha256"]) and value["manifest_sha256"] == manifest.revision
                and sha(value["whole_sha256"]) and value["whole_sha256"] == file["sha256"],
                "Session manifest or whole-file hash differs.", code="REMOTE_TRANSFER_MANIFEST_MISMATCH")
        require(_positive(value["total_bytes"]) and value["total_bytes"] == file["size_bytes"]
                and _positive(value["part_count"]) and value["part_count"] == len(file["parts"]),
                "Session size or part count differs.", code="REMOTE_TRANSFER_SIZE_MISMATCH")
        verified = value["verified_parts"]
        require(isinstance(verified, list) and all(type(p) is int
                and 0 <= p < value["part_count"] for p in verified)
                and len(set(verified)) == len(verified),
                "Verified indices must be unique and inside this manifest.",
                code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        require(value["state"] in STATES and _utc(value["expires_at_utc"])
                and (value["reason"] is None or _text(value["reason"]))
                and value["scientific_acceptance"] == "NOT_IMPLIED_BY_TRANSFER",
                "Explicit state, expiry, nullable reason and non-scientific transfer status required.")
        if value["state"] in ("VERIFIED", "COMPLETED"):
            require(len(verified) == value["part_count"],
                    "Partial transfer cannot declare verified or completed coverage.",
                    code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        return cls(canonical(value))


class TransferPartReceipt(_Metadata):
    @classmethod
    def from_dict(cls, value, *, manifest, expected_transfer_id):
        closed(value, {"transfer_id", "part_index", "size_bytes", "sha256", "verified"})
        manifest, file = _manifest(manifest)
        require(_text(expected_transfer_id) and value["transfer_id"] == expected_transfer_id,
                "Receipt belongs to another transfer.", code="REMOTE_TRANSFER_CONTEXT_MISMATCH")
        part = TransferPartEntry.from_dict({k: value[k] for k in ("part_index", "size_bytes", "sha256")})
        actual = part.to_dict()
        require(actual["part_index"] < len(file["parts"]), "Part index outside manifest.",
                code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        declared = next(p for p in file["parts"] if p["part_index"] == actual["part_index"])
        require(actual == declared, "Receipt part differs from independent manifest.",
                code="REMOTE_TRANSFER_PART_MISMATCH")
        require(value["verified"] is True, "A receipt declaration requires exact verified=true.")
        return cls(canonical(value))


class TransferFinalizeCommand(_Metadata):
    @classmethod
    def from_dict(cls, value, *, manifest):
        closed(value, {"command_id", "expected_revision", "environment_kind",
                       "manifest_sha256", "whole_sha256"})
        _command(value)
        manifest, file = _manifest(manifest)
        require(sha(value["manifest_sha256"]) and value["manifest_sha256"] == manifest.revision
                and sha(value["whole_sha256"]) and value["whole_sha256"] == file["sha256"],
                "Finalize declaration differs from exact manifest/file-byte hash.",
                code="REMOTE_TRANSFER_MANIFEST_MISMATCH")
        return cls(canonical(value))
