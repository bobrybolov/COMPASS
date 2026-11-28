"""Pure native source-read publication candidate; never registry/byte/process IO.

A candidate binds a saved COMMITTED metadata report to its original owned,
resource-admitted successful attempt. Publication/current-source checks remain
the controller's separate transactional responsibility.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require, text
from .records import sha
from .artifact_storage_contract import ArtifactStorageStatus
from .source_contract import RawSourceRecord
from .native_metadata_operation import NativeMetadataPlan
from .native_metadata_profile import plan_from_spec, report_spec
from .native_metadata_report_contract import NativeMetadataReportView
from .queue_contract import JobSpec, hash_value
from .job_contract import JobRecord
from .job_attempt_view import RecordedAttemptPage


@dataclass(frozen=True)
class NativeSourcePublicationRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "expected_workspace_revision", "expected_registry_revision", "project_id",
            "expected_source_manifest_revision", "new_source_revision_id", "read_receipt_id",
            "reason", "expected_parent", "expected_payload_sha256", "original_native_plan",
            "original_job_spec", "max_receipt_bytes"})
        require(value["schema_version"] == "native-source-publication-request/1"
            and all(identifier(value[k]) for k in ("namespace_id", "project_id",
                "new_source_revision_id", "read_receipt_id"))
            and isinstance(value["environment_kind"], str)
            and value["environment_kind"] in {"REAL", "SYNTHETIC"}
            and all(sha(value[k]) for k in ("source_fingerprint", "expected_workspace_revision",
                "expected_registry_revision", "expected_source_manifest_revision", "expected_payload_sha256"))
            and text(value["reason"]), "Explicit source publication identity/CAS/provenance required.")
        capacity = value["max_receipt_bytes"]
        require(type(capacity) is int and 1 <= capacity <= 131072,
            "Explicit bounded full receipt capacity required.", code="SOURCE_PUBLICATION_CAPACITY", status=413)
        plan = NativeMetadataPlan.from_dict(value["original_native_plan"])
        source = plan.source_plan.to_dict()
        record = RawSourceRecord.from_dict(source["source_record"]).to_dict()
        parent = ArtifactStorageStatus.from_dict(value["expected_parent"]).to_dict()
        job = JobSpec.from_dict(value["original_job_spec"]).to_dict()
        require(parent["state"] == "COMMITTED" and parent["reason_code"] is None
            and parent["descriptor"] is not None and parent["spec"] == report_spec(plan)
            and parent["job_id"] == job["id"], "Exact independent COMMITTED native parent required.",
            code="SOURCE_PUBLICATION_PARENT_REQUIRED", status=409)
        require(source["namespace_id"] == value["namespace_id"] == job["namespace_id"]
            and source["source_fingerprint"] == value["source_fingerprint"] == job["source_fingerprint"]
            and source["project_id"] == value["project_id"]
            and record["environment_kind"] == value["environment_kind"] == job["environment_kind"]
            and record["read_status"] == "PROVISIONAL" and record["read_receipt_id"] is None
            and value["new_source_revision_id"] != record["id"],
            "Native source/project/environment or new immutable revision differs.",
            code="SOURCE_PUBLICATION_ORIGINALS_MISMATCH", status=409)
        # Full exact original job/profile/plan, not a hash or reader-name shortcut.
        from types import SimpleNamespace
        parsed = plan_from_spec(job, SimpleNamespace(project_id=value["namespace_id"],
            source_fingerprint=value["source_fingerprint"]))
        require(parsed.to_dict() == plan.to_dict(), "Original producer plan differs.",
            code="SOURCE_PUBLICATION_ORIGINALS_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Full source publication request exceeds HTTP capacity.",
            code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)


def _candidate(*, request, report, job_record, attempts, profile):
    request = NativeSourcePublicationRequest.from_dict(request.to_dict())
    value = request.to_dict()
    require(value["namespace_id"] == profile.project_id
        and value["source_fingerprint"] == profile.source_fingerprint,
        "Accepted current source profile differs.", code="SOURCE_PUBLICATION_CONTEXT_MISMATCH", status=409)
    report = NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    parent = value["expected_parent"]
    require(report["artifact_id"] == parent["spec"]["metadata"]["id"]
        and report["manifest_sha256"] == parent["manifest_sha256"]
        and report["content_sha256"] == parent["descriptor"]["artifact"]["content_sha256"]
        and report["task_spec_sha256"] == parent["spec"]["task_spec_sha256"]
        and report["payload_sha256"] == value["expected_payload_sha256"]
        and report["payload"]["plan"] == value["original_native_plan"]
        and report["environment_kind"] == value["environment_kind"],
        "Saved native report differs from independent original parent/plan.",
        code="SOURCE_PUBLICATION_REPORT_MISMATCH", status=409)
    job = JobSpec.from_dict(value["original_job_spec"]).to_dict()
    record = JobRecord.from_dict(job_record).to_dict()
    page = RecordedAttemptPage.from_dict(attempts.to_dict()).require_spec(job).to_dict()
    require(record["id"] == job["id"] == parent["job_id"]
        and record["task_spec_sha256"] == hash_value(job["task_spec"])
        and record["environment_kind"] == value["environment_kind"]
        and record["observed_state"] == "SUCCEEDED" and record["reason_code"] is None
        and record["attempt_id"] == page["current_attempt_id"] == parent["attempt_id"]
        and not page["has_more"] and len(page["attempts"]) == 1
        and page["after_fence"] == parent["fencing_token"] - 1 and page["limit"] == 1,
        "Exact successful current producer/one independent attempt required.",
        code="SOURCE_PUBLICATION_PRODUCER_REQUIRED", status=409)
    attempt = page["attempts"][0]
    terminal = attempt["terminal_receipt"]
    require(attempt["attempt_id"] == parent["attempt_id"]
        and attempt["fencing_token"] == parent["fencing_token"]
        and attempt["admission_mode"] == "NATIVE_METADATA_RESOURCE_ADMITTED"
        and attempt["started_confirmed"] is True and attempt["state"] == "EXITED"
        and attempt["runtime_caps"] is not None and attempt["error_code"] is None
        and terminal is not None and type(terminal["exit_code"]) is int
        and terminal["exit_code"] == 0 and terminal["actual_process_exited"] is True
        and terminal["reported_outcome"] == "SUCCEEDED",
        "Recorded owned native terminal0 and actual admitted reader caps required.",
        code="SOURCE_PUBLICATION_TERMINAL_REQUIRED", status=409)
    plan = NativeMetadataPlan.from_dict(value["original_native_plan"])
    source = plan.source_plan.to_dict()
    result = report["payload"]["result"]
    byte = result["byte_after"]
    digest = byte["verified_sha256"]
    info = byte["observed_file_identity"]
    identity = plan.to_dict()["reader_identity"]
    new_record = RawSourceRecord.from_dict(source["source_record"] | dict(
        id=value["new_source_revision_id"], size_bytes=info["size_bytes"], mtime_ns=info["mtime_ns"],
        content_sha256=digest, read_status="VERIFIED", read_receipt_id=value["read_receipt_id"],
        reason_code=None, reader=dict(name=identity["package"], version=identity["version"]))).to_dict()
    receipt = dict(schema_version="native-source-read-receipt/1", id=value["read_receipt_id"],
        namespace_id=value["namespace_id"], project_id=value["project_id"],
        source_fingerprint=value["source_fingerprint"], environment_kind=value["environment_kind"],
        previous_source_record=source["source_record"], candidate_source_record=new_record,
        native_plan_sha256=plan.plan_sha256, captured_registry_revision=source["registry_revision"],
        captured_source_manifest_revision=source["source_manifest_revision"],
        native_parent=parent, payload_sha256=report["payload_sha256"],
        metadata_capture_sha256=result["metadata_capture_sha256"], reader_identity=identity,
        recorded_runtime_caps=attempt["runtime_caps"], job_id=job["id"],
        attempt_id=attempt["attempt_id"], fencing_token=attempt["fencing_token"],
        terminal_receipt=terminal, recorded_attempt_sha256=hash_value(attempt),
        verified_content_sha256=digest, observed_file_identity=info,
        observed_root_identity=byte["observed_root_identity"],
        evidence_scope="NATIVE_METADATA_AND_FULL_SOURCE_HASHES_VERIFIED_AT_CAPTURE",
        current_source_freshness="NOT_REVALIDATED",
        current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
        selector_and_channel_publication="NOT_PERFORMED", preparation="NOT_RUN",
        scientific_qualification="NOT_RUN", biological_coverage="NOT_ESTABLISHED")
    body = dict(schema_version="native-source-publication-candidate/1",
        request_sha256=hash_value(value), candidate_source_record=new_record, read_receipt=receipt,
        publication="NOT_PERFORMED", registry_CAS="NOT_RECHECKED", workspace="NOT_RECHECKED",
        current_source="NOT_REVALIDATED", source_bytes="NOT_READ", native_reader="NOT_EXECUTED")
    require(len(canonical(body).encode()) <= value["max_receipt_bytes"],
        "Full source read receipt exceeds explicit capacity; no truncation.",
        code="SOURCE_PUBLICATION_CAPACITY", status=413)
    return body


@dataclass(frozen=True)
class NativeSourcePublicationCandidate:
    data_json: str

    @classmethod
    def create(cls, *, request, report, job_record, attempts, profile):
        return cls(canonical(_candidate(request=request, report=report, job_record=job_record,
            attempts=attempts, profile=profile)))

    @classmethod
    def from_dict(cls, value, *, request, report, job_record, attempts, profile):
        expected = _candidate(request=request, report=report, job_record=job_record,
            attempts=attempts, profile=profile)
        require(canonical(value) == canonical(expected), "Candidate differs from independent original evidence.",
            code="SOURCE_PUBLICATION_CANDIDATE_MISMATCH", status=409)
        return cls(canonical(expected))

    def to_dict(self):
        return json.loads(self.data_json)
