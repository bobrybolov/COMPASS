"""T04 supplied transfer-byte checks; no transport, staging, receipt or artifact acceptance.

The caller supplies bounded immutable parts. Metadata declarations and even a
COMPLETED session cannot substitute for hashing the actual full byte sequence.
These checks say nothing about server identity, disk durability or DB/outbox
acceptance. No filesystem, HTTP, SSH, clock or process operations occur here.
"""
from dataclasses import dataclass
from hashlib import sha256

from .contracts import require
from .records import sha
from .remote_transfer_contract import PART_MAX_BYTES, TransferManifest


@dataclass(frozen=True)
class TransferByteCheck:
    manifest_sha256: str
    file_id: str
    size_bytes: int
    sha256: str
    part_count: int
    part_index: object

    def to_dict(self):
        return dict(manifest_sha256=self.manifest_sha256, file_id=self.file_id,
                    size_bytes=self.size_bytes, sha256=self.sha256,
                    part_count=self.part_count, part_index=self.part_index,
                    verification="SUPPLIED_BYTES_MATCH_INDEPENDENT_MANIFEST",
                    permits_artifact_registration=False,
                    scientific_acceptance="NOT_IMPLIED_BY_TRANSFER",
                    server_durability="NOT_ESTABLISHED")


def _manifest(manifest, expected_manifest_sha256):
    require(type(manifest) is TransferManifest,
            "Independent typed transfer manifest required.")
    checked = TransferManifest.from_dict(manifest.to_dict())
    require(sha(expected_manifest_sha256) and checked.revision == expected_manifest_sha256,
            "Transfer manifest differs from independently pinned revision.",
            code="REMOTE_TRANSFER_MANIFEST_MISMATCH")
    file = checked.to_dict()["files"][0]
    # Manifest input order need not equal part order. Indices define byte order.
    parts = sorted(file["parts"], key=lambda p: p["part_index"])
    return checked, file, parts


def _part(payload, *, declared, content_length):
    require(type(payload) is bytes,
            "An immutable bytes payload is required; mutable views are unsupported.",
            code="REMOTE_TRANSFER_PAYLOAD_INVALID")
    require(type(content_length) is int and 1 <= content_length <= PART_MAX_BYTES
            and len(payload) == content_length == declared["size_bytes"],
            "Actual payload, declared Content-Length and manifest size differ.",
            code="REMOTE_TRANSFER_SIZE_MISMATCH")
    digest = sha256(payload).hexdigest()
    require(digest == declared["sha256"],
            "Actual part bytes differ from independent manifest.",
            code="REMOTE_TRANSFER_PART_MISMATCH")
    return digest


def verify_transfer_part(payload, *, manifest, expected_manifest_sha256,
                         part_index, content_length):
    """Check one supplied body; an upload receipt must still be checked separately."""
    checked, file, parts = _manifest(manifest, expected_manifest_sha256)
    require(type(part_index) is int and 0 <= part_index < len(parts),
            "Part index outside the independent manifest.",
            code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
    digest = _part(payload, declared=parts[part_index], content_length=content_length)
    return TransferByteCheck(checked.revision, file["file_id"], len(payload),
                             digest, 1, part_index)


def verify_transfer_file(parts, *, manifest, expected_manifest_sha256):
    """Hash a single pass of (index, immutable bytes) tuples, retaining no bodies.

    At most manifest part_count + 1 items are requested. Extra, duplicate,
    missing or reordered parts fail closed. Exceptions from a caller's iterator
    propagate; no verification projection is returned on a partial read.
    """
    checked, file, declared = _manifest(manifest, expected_manifest_sha256)
    iterator = iter(parts)
    whole = sha256()
    total = 0
    sentinel = object()
    for index, entry in enumerate(declared):
        item = next(iterator, sentinel)
        require(type(item) is tuple and len(item) == 2
                and type(item[0]) is int and item[0] == index,
                "Whole-file verification requires every part exactly once in index order.",
                code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
        payload = item[1]
        # Validate size/type/hash before adding any body to the whole digest.
        _part(payload, declared=entry, content_length=entry["size_bytes"])
        whole.update(payload)
        total += len(payload)
        del payload, item
    require(next(iterator, sentinel) is sentinel,
            "Additional part beyond the independent manifest.",
            code="REMOTE_TRANSFER_PART_COVERAGE_INVALID")
    require(total == file["size_bytes"],
            "Actual whole-file byte count differs.",
            code="REMOTE_TRANSFER_SIZE_MISMATCH")
    digest = whole.hexdigest()
    require(digest == file["sha256"],
            "Whole-file SHA256 must hash actual ordered file bytes, never part digests.",
            code="REMOTE_TRANSFER_WHOLE_HASH_MISMATCH")
    return TransferByteCheck(checked.revision, file["file_id"], total, digest,
                             len(declared), None)
