"""Immutable committed native-plane report view; no source, decoder or live-cap IO."""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import canonical, closed, identifier, integer, require
from .records import sha
from .native_plane_operation import NativePlaneObservationPlan
from .native_plane_contract import validate_native_plane_success
from .native_plane_profile import report_spec, FILENAME

FORMAT = "declared-native-plane-report+json/1"
VIEW_PAYLOAD_LIMIT = 2 * 1024 * 1024 - 65536
VIEW_RESPONSE_LIMIT = 2 * 1024 * 1024 - 4096
FLAGS = dict(read_scope="COMMITTED_REPORT_ONLY", artifact_state="COMMITTED",
    current_input_freshness="NOT_REVALIDATED", current_process_presence="NOT_REVALIDATED",
    current_resource_enforcement="NOT_REVALIDATED", scientific_qualification="NOT_RUN",
    producer_evidence="RECORDED_COMMITTED_ARTIFACT_PRODUCER", array_delivery="NOT_INCLUDED")


@dataclass(frozen=True)
class NativePlaneReportView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, set(FLAGS) | {"schema_version", "artifact_id", "format", "environment_kind",
            "manifest_sha256", "content_sha256", "task_spec_sha256", "payload_sha256",
            "payload_size_bytes", "payload", "producer"})
        require(value["schema_version"] == "native-plane-report-view/1"
                and value["format"] == FORMAT, "Unsupported native plane report view.",
                code="ARTIFACT_REPORT_UNSUPPORTED", status=501)
        require(all(sha(value[k]) for k in ("manifest_sha256", "content_sha256",
                "task_spec_sha256", "payload_sha256"))
                and all(value[k] == v for k, v in FLAGS.items()),
                "Recorded report identity does not revalidate source/runtime or qualify science.")
        producer = value["producer"]
        closed(producer, {"job_id", "attempt_id", "fencing_token"})
        require(all(identifier(producer[k]) and len(producer[k]) <= 256 for k in ("job_id", "attempt_id"))
                and integer(producer["fencing_token"]) and 1 <= producer["fencing_token"] <= 2**63-1,
                "Exact recorded committed producer identity required.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH")
        payload = value["payload"]
        closed(payload, {"schema_version", "plan", "result"})
        require(payload["schema_version"] == "declared-native-plane-report/1",
                "Exact native plane report payload required.")
        raw = canonical(payload).encode()
        require(len(raw) <= VIEW_PAYLOAD_LIMIT,
                "Committed plane report exceeds full-view capacity; no truncation.",
                code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
                stage="artifact-report")
        require(integer(value["payload_size_bytes"]) and value["payload_size_bytes"] == len(raw)
                and value["payload_sha256"] == sha256(raw).hexdigest(),
                "Canonical plane report byte identity mismatch.",
                code="ARTIFACT_REPORT_HASH_MISMATCH")
        plan = NativePlaneObservationPlan.from_dict(payload["plan"])
        validate_native_plane_success(plan, payload["result"])
        spec = report_spec(plan)
        inventory = [dict(path=FILENAME, size_bytes=len(raw), sha256=value["payload_sha256"])]
        require(value["content_sha256"] == sha256(canonical(inventory).encode()).hexdigest()
                and value["task_spec_sha256"] == spec["task_spec_sha256"]
                and value["artifact_id"] == spec["metadata"]["id"]
                and value["environment_kind"] == spec["metadata"]["environment_kind"],
                "Plane report does not match its artifact/task/environment.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH")
        serialized = canonical(value)
        require(len(serialized.encode()) <= VIEW_RESPONSE_LIMIT,
                "Full plane report response exceeds transport capacity; no truncation.",
                code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
                stage="artifact-report")
        return cls(serialized)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_plan(self, original_plan):
        """Caller supplies its original immutable plan; never infer it from this view."""
        original = NativePlaneObservationPlan.from_dict(original_plan.to_dict())
        require(canonical(self.to_dict()["payload"]["plan"]) == original.data_json,
                "Plane report differs from original plan; no implicit rebinding.",
                code="ARTIFACT_REPORT_CONTEXT_MISMATCH", status=409)
        return self

    def require_artifact(self, status):
        """Bind against the separately captured verified ArtifactStore status."""
        value = self.to_dict()
        closed(status, {"schema_version", "state", "reason_code", "spec", "descriptor",
                        "manifest_sha256", "job_id", "attempt_id", "fencing_token"})
        plan = NativePlaneObservationPlan.from_dict(value["payload"]["plan"])
        spec = report_spec(plan)
        producer = {k:status[k] for k in ("job_id", "attempt_id", "fencing_token")}
        require(status["schema_version"] == "artifact-storage/1" and status["state"] == "COMMITTED"
                and status["reason_code"] is None
                and canonical(status["spec"]) == canonical(spec)
                and status["manifest_sha256"] == value["manifest_sha256"]
                and canonical(producer) == canonical(value["producer"]),
                "Plane report differs from original committed artifact/producer.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH", status=409)
        descriptor = status["descriptor"]
        closed(descriptor, {"schema_version", "artifact", "grid", "related_grids", "transforms",
                            "domains", "binary_readable", "byte_limit", "reason_code"})
        expected = spec["metadata"] | dict(commit_state="COMMITTED",
            content_sha256=value["content_sha256"], manifest_sha256=value["manifest_sha256"])
        require(descriptor["schema_version"] == "artifact-descriptor/1"
                and canonical(descriptor["artifact"]) == canonical(expected)
                and descriptor["binary_readable"] is False
                and type(descriptor["byte_limit"]) is int and descriptor["byte_limit"] == 0
                and descriptor["reason_code"] == "BINARY_TRANSPORT_NOT_IMPLEMENTED"
                and descriptor["grid"] is None
                and descriptor["related_grids"] == descriptor["transforms"] == descriptor["domains"] == [],
                "Report descriptor is not the same immutable report; no array delivery.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH", status=409)
        return self

    def require_job(self, original_spec):
        from types import SimpleNamespace
        from .queue_contract import JobSpec
        from .native_plane_profile import plan_from_spec
        spec = JobSpec.from_dict(original_spec).to_dict()
        plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                                   source_fingerprint=spec["source_fingerprint"]))
        self.require_plan(plan)
        value = self.to_dict()
        require(spec["id"] == value["producer"]["job_id"]
                and JobSpec.from_dict(spec).task_spec_sha256 == value["task_spec_sha256"],
                "Plane report producer differs from original job.", code="ARTIFACT_REPORT_CONTEXT_MISMATCH",
                status=409)
        return self

    def require_recorded_attempt(self, page, original_spec):
        """Bind recorded producer; completion and live presence stay separate facts."""
        from .job_attempt_view import RecordedAttemptPage
        self.require_job(original_spec)
        data = RecordedAttemptPage.from_dict(page).require_spec(original_spec).to_dict()
        value = self.to_dict()
        producer = value["producer"]
        rows = [r for r in data["attempts"] if r["attempt_id"] == producer["attempt_id"]
                and r["fencing_token"] == producer["fencing_token"]]
        require(len(rows) == 1 and rows[0]["started_confirmed"],
                "Original producer is absent from the explicit recorded attempt page.",
                code="ARTIFACT_REPORT_CONTEXT_MISMATCH", status=409)
        return self
