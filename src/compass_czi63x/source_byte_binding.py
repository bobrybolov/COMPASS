"""T09 exact declared-byte binding; no decoder, registration or worker admission.

A matching digest verifies only the declared raw bytes at the observed instant.
The controller must recheck this immutable plan against its current registry
before accepting a later worker artifact. No mask or image arrays are accessed.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat

from .contracts import ContractError, canonical, closed, identifier, require
from .records import sha
from .source_contract import RawSourceRecord
from .source_scan import (
    DIRECTORY_FLAGS, _identity, _root_identity, _source_parent, _io_reason,
    _cancelled, eligible_filename, hash_source,
)

PLAN_SCHEMA = "declared-source-byte-plan/1"
PLAN_LIMIT = 16384


def _absolute_root(value):
    require(isinstance(value, str) and len(value.encode("utf-8")) <= 4096
            and value.startswith("/") and str(PurePosixPath(value)) == value
            and ".." not in PurePosixPath(value).parts
            and not any(ord(c) < 32 or ord(c) == 127 for c in value),
            "Нужен явный однозначный абсолютный source root.")
    return value


@dataclass(frozen=True)
class DeclaredBytePlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "project_id", "source_fingerprint",
                       "registry_revision", "source_manifest_revision", "source_record",
                       "root", "chunk_bytes", "max_file_bytes"})
        require(value["schema_version"] == PLAN_SCHEMA, "Неизвестная byte plan schema.")
        require(identifier(value["namespace_id"]) and identifier(value["project_id"]),
                "Нужны namespace и biological project.")
        require(all(sha(value[k]) for k in ("source_fingerprint", "registry_revision",
                                           "source_manifest_revision")),
                "Нужны полные source/registry/manifest revisions.")
        source = RawSourceRecord.from_dict(value["source_record"]).to_dict()
        require(source["environment_kind"] in {"REAL", "SYNTHETIC"},
                "Byte plan не допускает DOCUMENT_ONLY.")
        root = _absolute_root(value["root"])
        require(source["locator"] == str(PurePosixPath(root) / source["relative_path"]),
                "Locator должен явно соответствовать root/relative_path; автоматического remap нет.",
                code="SOURCE_LOCATOR_MAPPING_REQUIRED")
        require(type(value["chunk_bytes"]) is int and 1 <= value["chunk_bytes"] <= 8 * 1024 * 1024,
                "Нужен явный chunk_bytes 1..8MiB.")
        require(type(value["max_file_bytes"]) is int and 0 <= value["max_file_bytes"] < 2**63,
                "Нужен явный max_file_bytes.")
        body = canonical(value)
        require(len(body.encode("utf-8")) <= PLAN_LIMIT, "Byte plan превышает предел IPC.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def plan_sha256(self):
        return sha256(self.data_json.encode("utf-8")).hexdigest()


def _active_record(inventory, source_revision_id):
    closed(inventory, {"project_id", "source_manifest_revision", "registration_status",
                       "expected_scope_known", "source_revisions", "scene_selectors",
                       "read_verification", "scientific_execution"})
    require(identifier(inventory["project_id"]) and sha(inventory["source_manifest_revision"]),
            "Требуется зарегистрированный source manifest.", code="SOURCE_MANIFEST_REQUIRED")
    require(isinstance(inventory["source_revisions"], list),
            "Некорректные active source revisions.")
    selected = [v for v in inventory["source_revisions"]
                if isinstance(v, dict) and v.get("id") == source_revision_id]
    require(len(selected) == 1, "Source revision не является единственной актуальной записью.",
            code="STALE_SOURCE_REVISION", status=409)
    return RawSourceRecord.from_dict(selected[0]).to_dict()


def make_byte_plan(inventory, *, source_revision_id, namespace_id, source_fingerprint,
                   registry_revision, root, chunk_bytes, max_file_bytes):
    """Controller-owned inventory view is the input; does not touch filesystem."""
    source = _active_record(inventory, source_revision_id)
    return DeclaredBytePlan.from_dict({
        "schema_version": PLAN_SCHEMA, "namespace_id": namespace_id,
        "project_id": inventory["project_id"], "source_fingerprint": source_fingerprint,
        "registry_revision": registry_revision,
        "source_manifest_revision": inventory["source_manifest_revision"],
        "source_record": source, "root": root, "chunk_bytes": chunk_bytes,
        "max_file_bytes": max_file_bytes,
    })


def require_current_byte_plan(plan, inventory, *, namespace_id, source_fingerprint, registry_revision):
    """Controller acceptance fence, not an atomic database transaction by itself."""
    plan = DeclaredBytePlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    source = _active_record(inventory, value["source_record"]["id"])
    require(value["namespace_id"] == namespace_id
            and value["source_fingerprint"] == source_fingerprint
            and value["registry_revision"] == registry_revision
            and value["project_id"] == inventory["project_id"]
            and value["source_manifest_revision"] == inventory["source_manifest_revision"]
            and value["source_record"] == source,
            "Byte plan устарел; новый запуск требует нового immutable plan.",
            code="STALE_BYTE_PLAN", status=409)
    return plan


def verify_declared_bytes(plan, *, cancel=None, progress=None):
    """Read only an explicitly bound file; no registry or source modifications.

    Limits are engineering IO limits, never scientific parameters. The source
    record is preserved; even success cannot supply a CZI read receipt.
    """
    plan = DeclaredBytePlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    source = value["source_record"]
    result = {
        "schema_version": "declared-source-byte-result/1",
        "plan_sha256": plan.plan_sha256, "namespace_id": value["namespace_id"],
        "project_id": value["project_id"], "source_fingerprint": value["source_fingerprint"],
        "registry_revision": value["registry_revision"],
        "source_manifest_revision": value["source_manifest_revision"],
        "source_revision_id": source["id"], "environment_kind": source["environment_kind"],
        "status": "NOT_RUN", "reason": None, "bytes_read": 0,
        "expected_sha256": source["content_sha256"], "observed_sha256": None,
        "verified_sha256": None, "observed_root_identity": None,
        "observed_file_identity": None, "raw_mutation": "NOT_PERFORMED",
        "source_registration": "NOT_PERFORMED", "format_validation": "NOT_RUN",
        "metadata_extraction": "NOT_RUN", "pixel_read": "NOT_RUN",
        "scientific_execution": "NOT_RUN",
    }

    def finish(status, reason):
        result.update(status=status, reason=reason)
        return result

    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    if source["content_sha256"] is None:
        return finish("BLOCKED", "DECLARED_CONTENT_HASH_REQUIRED")
    if source["read_status"] in {"CHANGED", "UNREADABLE"}:
        return finish("BLOCKED", "DECLARED_SOURCE_UNUSABLE")
    if not eligible_filename(Path(source["relative_path"]).name):
        return finish("BLOCKED", "FILENAME_FILTER")
    if source["size_bytes"] > value["max_file_bytes"]:
        return finish("BLOCKED", "FILE_BYTE_LIMIT")
    try:
        root_fd = os.open(value["root"], DIRECTORY_FLAGS)
        try:
            root_identity = _root_identity(os.fstat(root_fd))
        finally:
            os.close(root_fd)
        result["observed_root_identity"] = root_identity
        with _source_parent(value["root"], source["relative_path"], root_identity) as (parent, name):
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            return finish("BLOCKED", "NON_REGULAR_SOURCE")
        identity = _identity(info)
        result["observed_file_identity"] = identity
        if identity["size_bytes"] != source["size_bytes"] or identity["mtime_ns"] != source["mtime_ns"]:
            return finish("STALE", "DECLARED_FILE_METADATA_CHANGED")
        row = dict(relative_path=source["relative_path"], kind="FILE",
                   eligibility="ELIGIBLE", reason="DECLARED_SOURCE", identity=identity)
        hashed = hash_source(value["root"], row, expected_root=root_identity,
                             chunk_bytes=value["chunk_bytes"], max_file_bytes=value["max_file_bytes"],
                             cancel=cancel, progress=progress)
        result["bytes_read"] = hashed["bytes_read"]
        result["observed_sha256"] = hashed["sha256"]
        if hashed["status"] != "HASHED":
            return finish(hashed["status"], hashed["reason"])
        if hashed["sha256"] != source["content_sha256"]:
            return finish("STALE", "DECLARED_CONTENT_HASH_MISMATCH")
        result["verified_sha256"] = hashed["sha256"]
        return finish("VERIFIED_DECLARED_BYTES", None)
    except ContractError as exc:
        if exc.code != "SOURCE_ROOT_CHANGED":
            raise
        return finish("STALE", exc.code)
    except OSError as exc:
        return finish("ERROR", _io_reason(exc))
