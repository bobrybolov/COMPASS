"""Immutable grants for bounded bytes of installed engineering reports, never images."""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import canonical, closed, identifier, require
from .records import sha
from .artifact_descriptor import ArtifactDescriptor
from .artifact_storage_contract import ArtifactStorageStatus
from .artifact_staging import validate_filename

MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_CHUNK_BYTES = 1024 * 1024
REPORT_FILES = {
    "declared-source-byte-report+json/1": "source-byte-verification.json",
    "declared-native-metadata-report+json/1": "native-metadata.json",
    "declared-native-plane-report+json/1": "native-plane-observation.json",
    "input-cache-copy-report+json/1": "input-cache-copy.json",
}

def digest(value):
    return sha256(canonical(value).encode()).hexdigest()

@dataclass(frozen=True)
class ReportFileReadRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "artifact_id", "namespace_id", "source_fingerprint",
            "environment_kind", "expected_workspace_revision", "expected_spec_sha256",
            "expected_manifest_sha256", "expected_content_sha256", "max_artifact_bytes", "max_chunk_bytes"})
        require(value["schema_version"] == "report-file-read-request/1"
            and identifier(value["artifact_id"]) and identifier(value["namespace_id"])
            and value["environment_kind"] in {"REAL", "SYNTHETIC"},
            "Exact report read identity and environment required.")
        require(all(sha(value[k]) for k in ("source_fingerprint", "expected_workspace_revision",
            "expected_spec_sha256", "expected_manifest_sha256", "expected_content_sha256")),
            "Original workspace/spec/manifest/content identities required.")
        require(type(value["max_artifact_bytes"]) is int and 1 <= value["max_artifact_bytes"] <= MAX_ARTIFACT_BYTES
            and type(value["max_chunk_bytes"]) is int and 1 <= value["max_chunk_bytes"] <= MAX_CHUNK_BYTES,
            "Explicit bounded report verification and response budgets required.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_context(self, *, namespace_id, source_fingerprint, environment_kind, workspace_revision):
        v = self.to_dict()
        require((v["namespace_id"], v["source_fingerprint"], v["environment_kind"],
                 v["expected_workspace_revision"]) ==
                (namespace_id, source_fingerprint, environment_kind, workspace_revision),
            "Original report read recipient changed; no rebinding.",
            code="REPORT_READ_CONTEXT_MISMATCH", status=409)
        return self

@dataclass(frozen=True)
class ReportFileReadGrant:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "descriptor", "file", "producer",
            "read_scope", "artifact_state", "current_input_freshness",
            "scientific_qualification", "raw_array_access", "mask_array_access"})
        require(value["schema_version"] == "report-file-read-grant/1"
            and value["read_scope"] == "COMMITTED_ENGINEERING_REPORT_FILE_ONLY"
            and value["artifact_state"] == "COMMITTED"
            and value["current_input_freshness"] == "NOT_REVALIDATED"
            and value["scientific_qualification"] == "NOT_RUN"
            and value["raw_array_access"] == value["mask_array_access"] == "NOT_GRANTED",
            "Report file grant cannot qualify science, raw arrays, masks or source freshness.")
        request = ReportFileReadRequest.from_dict(value["request"]).to_dict()
        descriptor = ArtifactDescriptor.from_dict(value["descriptor"])
        d = descriptor.require_binary(allowed_roles={"REPORT"}, byte_count=0)
        record = d["artifact"]; entry = value["file"]
        closed(entry, {"path", "size_bytes", "sha256"}); validate_filename(entry["path"])
        require(record["format"] in REPORT_FILES and entry["path"] == REPORT_FILES[record["format"]]
            and record["id"] == request["artifact_id"]
            and record["environment_kind"] == request["environment_kind"]
            and record["manifest_sha256"] == request["expected_manifest_sha256"]
            and record["content_sha256"] == request["expected_content_sha256"]
            and d["byte_limit"] == request["max_chunk_bytes"]
            and type(entry["size_bytes"]) is int and 0 < entry["size_bytes"] <= request["max_artifact_bytes"]
            and sha(entry["sha256"]) and digest([entry]) == request["expected_content_sha256"],
            "Report descriptor/file inventory differs from original identity or byte bounds.")
        producer = value["producer"]; closed(producer, {"job_id", "attempt_id", "fencing_token"})
        require((producer["job_id"] is None or identifier(producer["job_id"]))
            and identifier(producer["attempt_id"])
            and type(producer["fencing_token"]) is int and producer["fencing_token"] > 0,
            "Original committed producer identity required.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    def require_original(self, request):
        require(self.to_dict()["request"] == ReportFileReadRequest.from_dict(request.to_dict()).to_dict(),
            "Read grant differs from original request.", code="REPORT_READ_GRANT_MISMATCH", status=409)
        return self

    def require_status(self, status):
        status = ArtifactStorageStatus.from_dict(status).to_dict(); v = self.to_dict(); r = v["request"]
        require(status["state"] == "COMMITTED" and digest(status["spec"]) == r["expected_spec_sha256"]
            and status["manifest_sha256"] == r["expected_manifest_sha256"]
            and status["descriptor"]["artifact"] == v["descriptor"]["artifact"]
            and all(status["descriptor"][k] == v["descriptor"][k]
                    for k in ("grid", "related_grids", "transforms", "domains"))
            and {k: status[k] for k in ("job_id", "attempt_id", "fencing_token")} == v["producer"],
            "Read grant differs from captured committed artifact.", code="REPORT_READ_GRANT_MISMATCH", status=409)
        return self

@dataclass(frozen=True)
class ReportFileChunkRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "grant", "offset", "byte_count"})
        require(value["schema_version"] == "report-file-chunk-request/1", "Exact report chunk request required.")
        grant = ReportFileReadGrant.from_dict(value["grant"]).to_dict()
        require(type(value["offset"]) is int and value["offset"] >= 0
            and type(value["byte_count"]) is int and 1 <= value["byte_count"] <= grant["request"]["max_chunk_bytes"],
            "Explicit nonnegative byte offset and positive bounded byte_count required.")
        require(value["offset"] + value["byte_count"] <= grant["file"]["size_bytes"],
            "Requested report bytes are outside the exact file; no clamping.",
            code="REPORT_READ_RANGE_INVALID", status=416)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

@dataclass(frozen=True)
class ReportFileChunkReceipt:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "grant_sha256", "file_sha256", "chunk_sha256",
            "offset", "byte_count", "file_size_bytes", "current_input_freshness", "scientific_qualification"})
        require(value["schema_version"] == "report-file-chunk-receipt/1"
            and all(sha(value[k]) for k in ("grant_sha256", "file_sha256", "chunk_sha256"))
            and type(value["offset"]) is int and value["offset"] >= 0
            and type(value["byte_count"]) is int and 1 <= value["byte_count"] <= MAX_CHUNK_BYTES
            and type(value["file_size_bytes"]) is int
            and value["offset"] + value["byte_count"] <= value["file_size_bytes"] <= MAX_ARTIFACT_BYTES
            and value["current_input_freshness"] == "NOT_REVALIDATED"
            and value["scientific_qualification"] == "NOT_RUN",
            "Exact bounded report chunk receipt required; no source/scientific promotion.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    def require_request(self, request):
        request = ReportFileChunkRequest.from_dict(request.to_dict()).to_dict()
        grant = ReportFileReadGrant.from_dict(request["grant"]); v = self.to_dict()
        require(v["grant_sha256"] == grant.sha256
            and v["file_sha256"] == request["grant"]["file"]["sha256"]
            and v["file_size_bytes"] == request["grant"]["file"]["size_bytes"]
            and all(v[k] == request[k] for k in ("offset", "byte_count")),
            "Chunk receipt belongs to another original grant/range.",
            code="REPORT_READ_CHUNK_MISMATCH", status=409)
        return self

    def require_bytes(self, data):
        v = self.to_dict()
        require(type(data) is bytes and len(data) == v["byte_count"] and sha256(data).hexdigest() == v["chunk_sha256"],
            "Report chunk bytes/hash differ from receipt.", code="REPORT_READ_CHUNK_MISMATCH", status=409)
        return self
