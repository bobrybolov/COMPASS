"""Controller-only committed native snapshot metadata; no pixels or job reconciliation."""
from hashlib import sha256
import sqlite3

from .contracts import ContractError, canonical, identifier, require
from .sources import parse_json
from .artifact_staging import read_regular, read_json_payload, MANIFEST_LIMIT
from .artifact_storage_contract import ArtifactStorageStatus
from .native_plane_snapshot import HEADER_FILENAME, HEADER_ALLOWANCE
from .native_plane_snapshot_profile import (
    PROOF_FILENAME, preexport_proof, plan_from_spec, snapshot_spec)
from .native_plane_operation import ENVELOPE_BYTE_LIMIT
from .native_plane_snapshot_view import NativePlaneSnapshotRequest, snapshot_view_data
from .queue_contract import JobSpec
from types import SimpleNamespace

ERROR = "NATIVE_SNAPSHOT_READ_CONTEXT_MISMATCH"


def _json(path, *, limit):
    require(path.stat(follow_symlinks=False).st_size <= limit,
            "Complete snapshot metadata exceeds explicit capacity; no truncation.",
            code="NATIVE_SNAPSHOT_VIEW_OUTPUT_LIMIT", status=413, category="RESOURCE")
    raw = read_json_payload(path, limit=limit)
    value = parse_json(raw, "committed native snapshot metadata")
    require(canonical(value).encode() == raw, "Canonical snapshot metadata required.",
            code="NATIVE_SNAPSHOT_READ_HASH_MISMATCH")
    return value, raw


def read_recorded_snapshot_job(registry, job_id):
    """Read one original immutable JobSpec with no lifecycle reconciliation."""
    require(identifier(job_id), "Recorded producer job ID required.",
            code="NATIVE_SNAPSHOT_PRODUCER_UNAVAILABLE", status=409)
    try:
        row = registry.db.execute("SELECT spec FROM application_jobs WHERE id=?",
                                  (job_id,)).fetchone()
    except sqlite3.OperationalError as error:
        raise ContractError("NATIVE_SNAPSHOT_PRODUCER_UNAVAILABLE",
                            "Original application producer is unavailable.", status=409) from error
    require(row is not None, "Original application producer is missing.",
            code="NATIVE_SNAPSHOT_PRODUCER_UNAVAILABLE", status=409)
    require(type(row[0]) is str, "Original application producer must be strict SQLite TEXT.",
            code="NATIVE_SNAPSHOT_PRODUCER_INVALID", status=409)
    return JobSpec.from_dict(parse_json(row[0].encode("utf-8"), "original snapshot JobSpec")).to_dict()


def read_native_plane_snapshot(*, profile, registry, artifacts, artifact_id,
                               request, workspace_revision):
    """SELECT only from the existing application producer table; never open JobStore/reconcile."""
    request = NativePlaneSnapshotRequest.from_dict(request.to_dict())
    options = request.to_dict()
    require(identifier(artifact_id) and len(artifact_id) <= 256
            and options["namespace_id"] == profile.project_id
            and options["source_fingerprint"] == profile.source_fingerprint
            and options["environment_kind"] == registry.environment_kind
            and options["expected_workspace_revision"] == workspace_revision,
            "Snapshot read belongs to another source/workspace recipient.",
            code=ERROR, status=409)
    status = ArtifactStorageStatus.from_dict(artifacts.get(artifact_id)).to_dict()
    require(status["state"] == "COMMITTED", "Snapshot storage is not committed; inspect its explicit state.",
            code="NATIVE_SNAPSHOT_NOT_COMMITTED", status=409)
    require(status["spec"]["metadata"]["format"] == "raw-native-plane-snapshot/1"
            and status["spec"]["metadata"]["role"] == "RAW_NATIVE",
            "Committed RAW_NATIVE snapshot format required; no report or binary fallback.",
            code="NATIVE_SNAPSHOT_FORMAT_UNSUPPORTED", status=501)
    require(identifier(status["job_id"]), "Original owned snapshot producer is unavailable.",
            code=ERROR, status=409)
    original = read_recorded_snapshot_job(registry, status["job_id"])
    plan = plan_from_spec(original, SimpleNamespace(project_id=profile.project_id,
                                                    source_fingerprint=profile.source_fingerprint))
    require(status["spec"] == snapshot_spec(plan)
            and status["manifest_sha256"] == options["expected_manifest_sha256"]
            and status["descriptor"]["artifact"]["content_sha256"] == options["expected_content_sha256"]
            and status["spec"]["task_spec_sha256"] == options["expected_task_spec_sha256"]
            and plan.plan_sha256 == options["expected_plan_sha256"],
            "Snapshot differs from the independently retained artifact/task/plan request.",
            code=ERROR, status=409)
    directory = artifacts.root / "objects" / status["manifest_sha256"]
    raw_manifest = read_regular(directory / "manifest.json", limit=MANIFEST_LIMIT)
    manifest = parse_json(raw_manifest, "snapshot artifact manifest")
    require(canonical(manifest).encode() == raw_manifest
            and sha256(raw_manifest).hexdigest() == status["manifest_sha256"],
            "Committed snapshot manifest changed.", code="NATIVE_SNAPSHOT_READ_HASH_MISMATCH")
    observation = plan.observation_plan.to_dict()
    cap = options["max_output_bytes"]
    header, _raw_header = _json(directory / HEADER_FILENAME,
        limit=min(cap, observation["max_metadata_bytes"] + HEADER_ALLOWANCE))
    proof, raw_proof = _json(directory / PROOF_FILENAME,
        limit=min(cap, observation["max_metadata_bytes"] + ENVELOPE_BYTE_LIMIT + 1024))
    from .contracts import closed
    closed(proof, {"schema_version", "result"})
    require(proof["schema_version"] == "native-plane-preexport-proof/1"
            and raw_proof == preexport_proof(proof["result"]),
            "Exact preceding observation timing required.", code="NATIVE_SNAPSHOT_READ_HASH_MISMATCH")
    view = snapshot_view_data(status=status, original_job_spec=original,
        header=header, observation=proof["result"], inventory=manifest["files"],
        workspace_revision=workspace_revision, max_output_bytes=cap)
    return view.require_request(request).to_dict()
