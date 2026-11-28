"""Typed immutable JSON view of an accepted byte report; no file/array access."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, integer, require
from .records import sha
from .source_byte_binding import DeclaredBytePlan
from .byte_io_profile import report_spec, validate_success, REPORT_LIMIT

FORMAT = "declared-source-byte-report+json/1"
FILENAME = "source-byte-verification.json"


@dataclass(frozen=True)
class ArtifactReportView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "artifact_id", "format", "environment_kind",
                       "manifest_sha256", "content_sha256", "task_spec_sha256",
                       "payload_sha256", "payload_size_bytes", "payload", "read_scope",
                       "current_input_freshness", "scientific_qualification"})
        require(value["schema_version"] == "artifact-report-view/1" and value["format"] == FORMAT,
                "Unsupported report view.", code="ARTIFACT_REPORT_UNSUPPORTED", status=501)
        require(all(sha(value[k]) for k in
                    ("manifest_sha256", "content_sha256", "task_spec_sha256", "payload_sha256")),
                "Exact report/manifest/content/task identities required.")
        require(value["read_scope"] == "COMMITTED_REPORT_ONLY"
                and value["current_input_freshness"] == "NOT_REVALIDATED"
                and value["scientific_qualification"] == "NOT_RUN",
                "Reading historical report does not revalidate its input or qualify science.")
        payload = value["payload"]
        closed(payload, {"schema_version", "plan", "result"})
        require(payload["schema_version"] == "declared-source-byte-report/1", "Unsupported byte report.")
        plan = DeclaredBytePlan.from_dict(payload["plan"])
        validate_success(plan, payload["result"])
        spec = report_spec(plan)
        raw = canonical(payload).encode("utf-8")
        require(integer(value["payload_size_bytes"]) and len(raw) <= REPORT_LIMIT
                and value["payload_size_bytes"] == len(raw)
                and value["payload_sha256"] == sha256(raw).hexdigest(),
                "Canonical report byte identity mismatch.", code="ARTIFACT_REPORT_HASH_MISMATCH")
        file_list = [{"path": FILENAME, "size_bytes": len(raw), "sha256": value["payload_sha256"]}]
        require(value["content_sha256"] == sha256(canonical(file_list).encode()).hexdigest()
                and value["task_spec_sha256"] == spec["task_spec_sha256"]
                and value["artifact_id"] == spec["metadata"]["id"]
                and value["environment_kind"] == spec["metadata"]["environment_kind"],
                "Report does not belong to accepted artifact/task/environment.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
