"""Exact T09 raw-byte IO operation and report; no CZI or scientific grant."""
import json
from hashlib import sha256

from .contracts import canonical, closed, integer, require
from .artifact_storage_contract import ArtifactSpec
from .artifact_staging import read_regular
from .source_byte_binding import DeclaredBytePlan, require_current_byte_plan
from .source_registry import inventory_view
from .source_scan import IDENTITY_KEYS, _source_parent, _identity, _root_identity, DIRECTORY_FLAGS, eligible_filename
import os
import stat
from pathlib import Path

OPERATION = "verify-declared-source-bytes/1"
SCOPE = "SOURCE_BYTE_IO"
WORKER_PROFILE = "declared-source-byte-io-v1"
RUNTIME_PROFILE = "controller-py312-document-v1"
EVIDENCE_KIND = "ENFORCED_BYTE_IO_ADDRESS_BOUND"
VALIDATOR = "declared-source-byte-report-json-v1"
REPORT_LIMIT = 65536
CAP_SCOPE = "RAW_BYTE_IO_ADDRESS_SPACE_BOUND_NO_CZI_OR_SCIENCE"


def task_spec(plan):
    return {"operation": OPERATION, "plan": plan.to_dict()}


def report_spec(plan):
    plan = DeclaredBytePlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    return ArtifactSpec.from_dict({
        "schema_version": "artifact-spec/1", "logical_key": "declared-source-bytes",
        "expected_unit_key": "byte-plan-" + plan.plan_sha256,
        "task_spec_sha256": sha256(canonical(task_spec(plan)).encode()).hexdigest(),
        "validator_id": VALIDATOR, "byte_limit": REPORT_LIMIT,
        "metadata": {
            "id": "byte-proof-" + plan.plan_sha256, "role": "REPORT",
            "format": "declared-source-byte-report+json/1", "dtype": "json",
            "axes": [], "unit": "not_applicable", "grid_id": None,
            "domain_ids": [], "transform_ids": [],
            "dependency_ids": [value["source_fingerprint"], value["registry_revision"],
                               value["source_manifest_revision"], plan.plan_sha256],
            "environment_kind": value["source_record"]["environment_kind"],
        },
        "geometry": {"grid": None, "related_grids": [], "transforms": [], "domains": []},
    }).to_dict()


def plan_from_spec(spec, profile):
    task = spec["task_spec"]
    closed(task, {"operation", "plan"})
    require(task["operation"] == OPERATION, "Exact byte operation required.", code="JOB_PROFILE_MISMATCH")
    plan = DeclaredBytePlan.from_dict(task["plan"])
    value = plan.to_dict()
    require(spec["scope"] == SCOPE and spec["namespace_id"] == profile.project_id == value["namespace_id"]
            and spec["source_fingerprint"] == profile.source_fingerprint == value["source_fingerprint"]
            and spec["environment_kind"] == value["source_record"]["environment_kind"]
            and spec["worker_profile_id"] == WORKER_PROFILE and spec["runtime_profile_id"] == RUNTIME_PROFILE
            and spec["expected_artifacts"] == [report_spec(plan)] and not spec["expected_child_ids"],
            "Exact declared-byte job/profile binding required.", code="JOB_PROFILE_MISMATCH")
    return plan


def current_plan(registry, profile, plan):
    revision, state = registry._state()
    bound = require_current_byte_plan(
        plan, inventory_view(state, plan.to_dict()["project_id"]),
        namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
        registry_revision=revision)
    value = bound.to_dict()
    source = value["source_record"]
    require(source["content_sha256"] is not None, "Declared full source SHA required before dispatch.",
            code="DECLARED_CONTENT_HASH_REQUIRED", status=409)
    require(source["read_status"] not in {"CHANGED", "UNREADABLE"}, "Declared source is unusable.",
            code="DECLARED_SOURCE_UNUSABLE", status=409)
    require(eligible_filename(Path(source["relative_path"]).name), "Source excluded by filename contract.",
            code="FILENAME_FILTER", status=409)
    require(source["size_bytes"] <= value["max_file_bytes"], "Source exceeds explicit file budget.",
            code="FILE_BYTE_LIMIT", status=409)
    return bound


def validate_success(plan, result):
    value = plan.to_dict()
    source = value["source_record"]
    closed(result, {"schema_version", "plan_sha256", "namespace_id", "project_id",
                    "source_fingerprint", "registry_revision", "source_manifest_revision",
                    "source_revision_id", "environment_kind", "status", "reason", "bytes_read",
                    "expected_sha256", "observed_sha256", "verified_sha256", "observed_root_identity",
                    "observed_file_identity", "raw_mutation", "source_registration", "format_validation",
                    "metadata_extraction", "pixel_read", "scientific_execution"})
    require(result["schema_version"] == "declared-source-byte-result/1"
            and result["plan_sha256"] == plan.plan_sha256
            and all(result[k] == value[k] for k in
                    ("namespace_id", "project_id", "source_fingerprint", "registry_revision",
                     "source_manifest_revision"))
            and result["source_revision_id"] == source["id"]
            and result["environment_kind"] == source["environment_kind"]
            and result["status"] == "VERIFIED_DECLARED_BYTES" and result["reason"] is None
            and integer(result["bytes_read"]) and result["bytes_read"] == source["size_bytes"]
            and source["content_sha256"] is not None
            and all(result[k] == source["content_sha256"] for k in
                    ("expected_sha256", "observed_sha256", "verified_sha256"))
            and result["raw_mutation"] == result["source_registration"] == "NOT_PERFORMED"
            and all(result[k] == "NOT_RUN" for k in
                    ("format_validation", "metadata_extraction", "pixel_read", "scientific_execution")),
            "Byte report cannot confer reader/scientific verification.", code="BYTE_REPORT_MISMATCH")
    root, identity = result["observed_root_identity"], result["observed_file_identity"]
    closed(root, {"device", "inode"})
    closed(identity, IDENTITY_KEYS)
    require(all(integer(v) for v in root.values())
            and all(integer(identity[k]) for k in ("device", "inode", "size_bytes"))
            and all(type(identity[k]) is int for k in ("mtime_ns", "ctime_ns"))
            and identity["size_bytes"] == source["size_bytes"] and identity["mtime_ns"] == source["mtime_ns"],
            "Byte report physical identity mismatch.", code="BYTE_REPORT_MISMATCH")
    return result


def require_observation_current(plan, result):
    """Read-only stat fence, not an atomic filesystem snapshot or a rehash."""
    value = plan.to_dict()
    root_fd = os.open(value["root"], DIRECTORY_FLAGS)
    try:
        require(_root_identity(os.fstat(root_fd)) == result["observed_root_identity"],
                "Observed byte source root changed.", code="BYTE_SOURCE_OBSERVATION_STALE", status=409)
    finally:
        os.close(root_fd)
    with _source_parent(value["root"], value["source_record"]["relative_path"],
                        result["observed_root_identity"]) as (parent, name):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and _identity(info) == result["observed_file_identity"],
            "Observed source changed after hash.", code="BYTE_SOURCE_OBSERVATION_STALE", status=409)


def byte_report_validators(registry, profile):
    def validate(spec, files):
        require(set(files) == {"source-byte-verification.json"},
                "Exact byte report file required.", code="BYTE_REPORT_MISMATCH")
        raw = read_regular(files["source-byte-verification.json"], limit=REPORT_LIMIT)
        payload = json.loads(raw)
        closed(payload, {"schema_version", "plan", "result"})
        require(payload["schema_version"] == "declared-source-byte-report/1"
                and canonical(payload).encode() == raw, "Canonical byte report required.")
        plan = DeclaredBytePlan.from_dict(payload["plan"])
        require(spec == report_spec(plan), "Byte report spec mismatch.", code="BYTE_REPORT_MISMATCH")
        require(plan.to_dict()["source_record"]["environment_kind"] == registry.environment_kind,
                "Byte report environment mismatch.")
        validate_success(plan, payload["result"])

    def check_acceptance(spec, directory):
        # Current-input fences must not make an immutable historical report CORRUPT.
        # ArtifactStore invokes this only at finalize/new DB acceptance, not get().
        raw = read_regular(directory / "source-byte-verification.json", limit=REPORT_LIMIT)
        payload = json.loads(raw)
        plan = DeclaredBytePlan.from_dict(payload["plan"])
        require(spec == report_spec(plan), "Byte acceptance spec mismatch.", code="BYTE_REPORT_MISMATCH")
        validate_success(plan, payload["result"])
        current_plan(registry, profile, plan)
        require_observation_current(plan, payload["result"])

    # Manual/client-authored reports cannot impersonate this worker proof.
    validate.requires_owned_job = True
    validate.check_acceptance = check_acceptance
    return {VALIDATOR: validate}
