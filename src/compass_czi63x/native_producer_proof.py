"""SELECT-only native producer proof; never requalifies runtime or reconciles workers."""
import sqlite3
from types import SimpleNamespace
from .contracts import ContractError, canonical, require, snapshot
from .sources import SourceError, parse_json
from .queue_contract import hash_value
from .job_attempt_view import read_recorded_attempt_page
from .recorded_artifact_status import read_recorded_artifact_status
from .native_metadata_operation import NativeMetadataPlan
from .native_producer_proof_contract import NativeProducerProofRequest, NativeProducerProofView, FLAGS

ERROR = "NATIVE_PRODUCER_PROOF_STORAGE_INVALID"

def _json(raw):
    require(type(raw) is str, "Recorded native producer requires strict TEXT.", code=ERROR, status=409)
    value = parse_json(raw.encode(), "recorded native producer proof")
    require(canonical(value) == raw, "Recorded native producer must be canonical.", code=ERROR, status=409)
    return value


def read_native_producer_proof(*, registry, profile, workspace_revision, artifact_id, request):
    request = NativeProducerProofRequest.from_dict(request.to_dict())
    v = request.to_dict()
    require(v["namespace_id"] == profile.project_id and v["source_fingerprint"] == profile.source_fingerprint
        and v["environment_kind"] == registry.environment_kind
        and v["expected_workspace_revision"] == workspace_revision
        and v["expected_parent"]["spec"]["metadata"]["id"] == artifact_id,
        "Native producer proof recipient/workspace/artifact differs.",
        code="NATIVE_PRODUCER_PROOF_CONTEXT_MISMATCH", status=409)
    try:
        parent = read_recorded_artifact_status(registry, artifact_id, error_code=ERROR,
            unavailable_code="NATIVE_PRODUCER_PROOF_PARENT_UNAVAILABLE")
        require(parent == v["expected_parent"], "Recorded native parent changed.",
            code="NATIVE_PRODUCER_PROOF_PARENT_CHANGED", status=409)
        row = registry.db.execute("SELECT spec,record FROM application_jobs WHERE id=?",
            (parent["job_id"],)).fetchone()
        require(row is not None, "Recorded native producer unavailable.",
            code="NATIVE_PRODUCER_PROOF_UNAVAILABLE", status=404)
        job, record = _json(row[0]), _json(row[1])
        require(job == v["original_job_spec"], "Full recorded original producer differs.",
            code="NATIVE_PRODUCER_PROOF_BINDING_INVALID", status=409)
        # Adapter has no get/reconcile implementation beyond the captured row.
        jobs = SimpleNamespace(db=registry.db, spec=lambda jid: job, get=lambda jid: record)
        page = read_recorded_attempt_page(jobs, parent["job_id"],
            after_fence=v["after_fence"], limit=v["limit"])["data"]
        data = dict(FLAGS, schema_version="native-producer-proof-view/1",
            namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
            environment_kind=registry.environment_kind, project_id=v["project_id"],
            workspace_revision=workspace_revision, parent=parent,
            native_plan_sha256=NativeMetadataPlan.from_dict(v["original_native_plan"]).plan_sha256,
            original_job_spec_sha256=hash_value(job), job_record=record, attempts=page)
        view = NativeProducerProofView.from_dict(data, request=request).to_dict()
        result = snapshot("native-producer-proof/" + artifact_id, hash_value(view), registry.environment_kind, view)
        require(len(canonical(result).encode()) <= v["max_output_bytes"],
            "Full producer snapshot exceeds explicit wire bound; no truncation.",
            code="NATIVE_PRODUCER_PROOF_CAPACITY", status=413)
        return result
    except ContractError as error:
        if error.status in (404, 409, 413):
            raise
        raise ContractError(ERROR, "Recorded native producer proof is invalid.", status=409) from error
    except (SourceError, sqlite3.Error, KeyError, TypeError, ValueError, IndexError) as error:
        raise ContractError(ERROR, "Recorded native producer proof is invalid or unavailable.", status=409) from error
