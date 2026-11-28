"""Immutable full committed native report view; no source IO or decoder import."""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import canonical, closed, integer, require
from .records import sha
from .native_metadata_operation import NativeMetadataPlan, validate_native_metadata_success
from .native_metadata_profile import report_spec, FILENAME

FORMAT = "declared-native-metadata-report+json/1"
# Explicit transport capacity below the existing 2MiB client response bound.
# Larger committed artifacts stay valid; viewing fails without truncation.
VIEW_PAYLOAD_LIMIT = 2 * 1024 * 1024 - 65536
VIEW_RESPONSE_LIMIT = 2 * 1024 * 1024 - 4096


@dataclass(frozen=True)
class NativeMetadataReportView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "artifact_id", "format", "environment_kind",
                       "manifest_sha256", "content_sha256", "task_spec_sha256",
                       "payload_sha256", "payload_size_bytes", "payload", "read_scope",
                       "current_input_freshness", "scientific_qualification"})
        require(value["schema_version"] == "native-metadata-report-view/1"
                and value["format"] == FORMAT,
                "Unsupported native metadata report view.",
                code="ARTIFACT_REPORT_UNSUPPORTED", status=501)
        require(all(sha(value[k]) for k in
                    ("manifest_sha256", "content_sha256", "task_spec_sha256", "payload_sha256")),
                "Exact native report/manifest/content/task identities required.")
        require(value["read_scope"] == "COMMITTED_REPORT_ONLY"
                and value["current_input_freshness"] == "NOT_REVALIDATED"
                and value["scientific_qualification"] == "NOT_RUN",
                "Historical metadata report does not revalidate source freshness or qualify science.")
        payload = value["payload"]
        closed(payload, {"schema_version", "plan", "result"})
        require(payload["schema_version"] == "declared-native-metadata-report/1",
                "Unsupported native metadata payload.")
        raw = canonical(payload).encode("utf-8")
        require(len(raw) <= VIEW_PAYLOAD_LIMIT,
                "Committed metadata report exceeds this full-view transport capacity; no truncation.",
                code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
                stage="artifact-report")
        require(integer(value["payload_size_bytes"]) and value["payload_size_bytes"] == len(raw)
                and value["payload_sha256"] == sha256(raw).hexdigest(),
                "Canonical native report byte identity mismatch.",
                code="ARTIFACT_REPORT_HASH_MISMATCH")
        plan = NativeMetadataPlan.from_dict(payload["plan"])
        validate_native_metadata_success(plan, payload["result"])
        spec = report_spec(plan)
        inventory = [{"path": FILENAME, "size_bytes": len(raw), "sha256": value["payload_sha256"]}]
        require(value["content_sha256"] == sha256(canonical(inventory).encode()).hexdigest()
                and value["task_spec_sha256"] == spec["task_spec_sha256"]
                and value["artifact_id"] == spec["metadata"]["id"]
                and value["environment_kind"] == spec["metadata"]["environment_kind"],
                "Native report is not bound to its accepted artifact/task/environment.",
                code="ARTIFACT_REPORT_BINDING_MISMATCH")
        serialized = canonical(value)
        require(len(serialized.encode()) <= VIEW_RESPONSE_LIMIT,
                "Full native report view exceeds response transport capacity; no truncation.",
                code="ARTIFACT_REPORT_TRANSPORT_LIMIT", status=413, category="RESOURCE",
                stage="artifact-report")
        return cls(serialized)

    def to_dict(self):
        return json.loads(self.data_json)
