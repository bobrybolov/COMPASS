"""Immutable committed copy report; current raw/cache/process state is never inferred."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, integer, require
from .records import sha
from .artifact_storage_contract import ArtifactStorageStatus
from .input_copy_profile import InputCopyTask, report_spec, validate_success, REPORT_LIMIT, FILENAME

FORMAT = "input-cache-copy-report+json/1"


@dataclass(frozen=True)
class InputCopyReportView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "artifact_id", "format", "environment_kind",
            "manifest_sha256", "content_sha256", "task_spec_sha256", "payload_sha256",
            "payload_size_bytes", "payload", "producer", "artifact_state", "read_scope",
            "current_input_freshness", "current_cache_freshness", "current_process_presence",
            "current_resource_enforcement", "producer_evidence", "scientific_qualification"})
        require(value["schema_version"] == "input-copy-report-view/1" and value["format"] == FORMAT,
            "Unsupported input-copy report view.", code="ARTIFACT_REPORT_UNSUPPORTED", status=501)
        require(all(sha(value[k]) for k in
            ("manifest_sha256", "content_sha256", "task_spec_sha256", "payload_sha256")),
            "Exact copy report manifest/content/task/payload identities required.")
        require(value["artifact_state"] == "COMMITTED" and value["read_scope"] == "COMMITTED_REPORT_ONLY"
            and all(value[k] == "NOT_REVALIDATED" for k in ("current_input_freshness",
                "current_cache_freshness", "current_process_presence", "current_resource_enforcement"))
            and value["producer_evidence"] == "RECORDED_COMMITTED_ARTIFACT_PRODUCER"
            and value["scientific_qualification"] == "NOT_RUN",
            "A historical copy report cannot prove current input/cache/process/resource state or science.")
        producer = value["producer"]
        closed(producer, {"job_id", "attempt_id", "fencing_token"})
        require(identifier(producer["job_id"]) and identifier(producer["attempt_id"])
            and integer(producer["fencing_token"]) and producer["fencing_token"] > 0,
            "Exact recorded owned copy producer required.")
        payload = value["payload"]
        closed(payload, {"schema_version", "task", "result", "completed_copy_steps"})
        require(payload["schema_version"] == "input-cache-copy-report/1"
            and integer(payload["completed_copy_steps"]) and payload["completed_copy_steps"] > 0,
            "Complete immutable copy report required.")
        task = InputCopyTask.from_dict(payload["task"])
        validate_success(task, payload["result"])
        spec = report_spec(task)
        raw = canonical(payload).encode()
        require(integer(value["payload_size_bytes"]) and len(raw) <= REPORT_LIMIT
            and value["payload_size_bytes"] == len(raw)
            and value["payload_sha256"] == sha256(raw).hexdigest(),
            "Canonical copy report byte identity differs.", code="ARTIFACT_REPORT_HASH_MISMATCH")
        inventory = [{"path": FILENAME, "size_bytes": len(raw), "sha256": value["payload_sha256"]}]
        require(value["content_sha256"] == sha256(canonical(inventory).encode()).hexdigest()
            and value["task_spec_sha256"] == spec["task_spec_sha256"]
            and value["artifact_id"] == spec["metadata"]["id"]
            and value["environment_kind"] == spec["metadata"]["environment_kind"],
            "Copy report differs from immutable task/artifact/environment.",
            code="ARTIFACT_REPORT_BINDING_MISMATCH")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_task(self, original_task):
        value = self.from_dict(self.to_dict()).to_dict()
        original = InputCopyTask.from_dict(original_task.to_dict())
        require(value["payload"]["task"] == original.to_dict(),
            "Copy report differs from independent original task; no rebinding.",
            code="ARTIFACT_REPORT_CONTEXT_MISMATCH", status=409)
        return self

    def require_artifact(self, original_status):
        value = self.from_dict(self.to_dict()).to_dict()
        status = ArtifactStorageStatus.from_dict(original_status).to_dict()
        task = InputCopyTask.from_dict(value["payload"]["task"])
        spec = report_spec(task)
        descriptor = status["descriptor"]
        require(status["state"] == "COMMITTED" and status["reason_code"] is None
            and status["spec"] == spec and status["manifest_sha256"] == value["manifest_sha256"]
            and {k:status[k] for k in ("job_id","attempt_id","fencing_token")} == value["producer"]
            and descriptor is not None
            and descriptor["artifact"] == spec["metadata"] | dict(commit_state="COMMITTED",
                content_sha256=value["content_sha256"],manifest_sha256=value["manifest_sha256"])
            and descriptor["binary_readable"] is False and descriptor["byte_limit"] == 0
            and descriptor["grid"] is None
            and descriptor["related_grids"] == descriptor["transforms"] == descriptor["domains"] == [],
            "Copy report differs from separately captured committed artifact/producer/descriptor.",
            code="ARTIFACT_REPORT_BINDING_MISMATCH", status=409)
        return self

    def require_job(self, original_spec):
        from types import SimpleNamespace
        from .queue_contract import JobSpec
        from .input_copy_profile import task_from_spec
        spec = JobSpec.from_dict(original_spec)
        s = spec.to_dict()
        task = task_from_spec(s, SimpleNamespace(project_id=s["namespace_id"],
            source_fingerprint=s["source_fingerprint"]))
        self.require_task(task)
        require(s["id"] == self.to_dict()["producer"]["job_id"]
            and spec.task_spec_sha256 == self.to_dict()["task_spec_sha256"],
            "Copy producer differs from original job.", code="ARTIFACT_REPORT_CONTEXT_MISMATCH", status=409)
        return self

    def require_recorded_attempt(self, original_page, original_spec):
        from .job_attempt_view import RecordedAttemptPage
        self.require_job(original_spec)
        page = RecordedAttemptPage.from_dict(original_page).require_spec(original_spec).to_dict()
        producer = self.to_dict()["producer"]
        rows = [r for r in page["attempts"] if r["attempt_id"] == producer["attempt_id"]
            and r["fencing_token"] == producer["fencing_token"]]
        require(len(rows) == 1 and rows[0]["started_confirmed"],
            "Copy producer absent from independent recorded attempt page.",
            code="ARTIFACT_REPORT_CONTEXT_MISMATCH", status=409)
        return self
