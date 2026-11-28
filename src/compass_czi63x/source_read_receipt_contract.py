"""Closed published native-read receipt DTOs; no files, process or registry IO."""
from dataclasses import dataclass
import json

from .contracts import canonical, closed, identifier, integer, require, text
from .records import environment, sha
from .source_contract import RawSourceRecord
from .artifact_storage_contract import ArtifactStorageStatus
from .native_metadata_contract import validate_reader_identity
from .native_metadata_admission import RUNTIME_PROFILE
from .job_attempt_view import _caps
from .worker_identity import WorkerIdentity
from .queue_contract import hash_value
from .native_source_publication_contract import NativeSourcePublicationRequest
from .native_metadata_operation import NativeMetadataPlan

RECEIPT_FLAGS = dict(
    evidence_scope="NATIVE_METADATA_AND_FULL_SOURCE_HASHES_VERIFIED_AT_CAPTURE",
    current_source_freshness="NOT_REVALIDATED",
    current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
    selector_and_channel_publication="NOT_PERFORMED", preparation="NOT_RUN",
    scientific_qualification="NOT_RUN", biological_coverage="NOT_ESTABLISHED")
RECEIPT_KEYS = {
    "schema_version", "id", "namespace_id", "project_id", "source_fingerprint", "environment_kind",
    "previous_source_record", "candidate_source_record", "native_plan_sha256",
    "captured_registry_revision", "captured_source_manifest_revision", "native_parent",
    "payload_sha256", "metadata_capture_sha256", "reader_identity", "recorded_runtime_caps",
    "job_id", "attempt_id", "fencing_token", "terminal_receipt", "recorded_attempt_sha256",
    "verified_content_sha256", "observed_file_identity", "observed_root_identity"} | set(RECEIPT_FLAGS)


def _receipt(value):
    closed(value, RECEIPT_KEYS)
    require(value["schema_version"] == "native-source-read-receipt/1"
        and all(value[k] == v for k, v in RECEIPT_FLAGS.items())
        and all(identifier(value[k]) for k in ("id", "namespace_id", "project_id", "job_id", "attempt_id"))
        and environment(value["environment_kind"])
        and all(sha(value[k]) for k in ("source_fingerprint", "native_plan_sha256",
            "captured_registry_revision", "captured_source_manifest_revision", "payload_sha256",
            "metadata_capture_sha256", "recorded_attempt_sha256", "verified_content_sha256"))
        and type(value["fencing_token"]) is int and value["fencing_token"] > 0,
        "Closed historical native-read receipt required.")
    old = RawSourceRecord.from_dict(value["previous_source_record"]).to_dict()
    new = RawSourceRecord.from_dict(value["candidate_source_record"]).to_dict()
    reader = validate_reader_identity(value["reader_identity"])
    info = value["observed_file_identity"]
    closed(info, {"device", "inode", "size_bytes", "mtime_ns", "ctime_ns"})
    closed(value["observed_root_identity"], {"device", "inode"})
    require(all(integer(info[k]) for k in ("device", "inode", "size_bytes"))
        and all(type(info[k]) is int for k in ("mtime_ns", "ctime_ns"))
        and all(integer(v) for v in value["observed_root_identity"].values()),
        "Exact recorded file/root identity required.")
    require(old["read_status"] == "PROVISIONAL" and old["read_receipt_id"] is None
        and old["environment_kind"] == value["environment_kind"] == new["environment_kind"]
        and old["id"] != new["id"]
        and new == old | dict(id=new["id"], size_bytes=info["size_bytes"], mtime_ns=info["mtime_ns"],
            content_sha256=value["verified_content_sha256"], read_status="VERIFIED",
            read_receipt_id=value["id"], reason_code=None,
            reader=dict(name=reader["package"], version=reader["version"])),
        "Published source must preserve original identity and captured reader/hash/stat.")
    parent = ArtifactStorageStatus.from_dict(value["native_parent"]).to_dict()
    spec = parent["spec"]
    meta = spec["metadata"]
    require(parent["state"] == "COMMITTED" and parent["reason_code"] is None
        and parent["descriptor"] is not None and parent["job_id"] == value["job_id"]
        and parent["attempt_id"] == value["attempt_id"]
        and parent["fencing_token"] == value["fencing_token"]
        and spec["logical_key"] == "declared-native-metadata"
        and spec["expected_unit_key"] == "native-metadata-plan-" + value["native_plan_sha256"]
        and spec["validator_id"] == "declared-native-metadata-report-json-v1"
        and meta == dict(id="native-metadata-proof-" + value["native_plan_sha256"], role="REPORT",
            format="declared-native-metadata-report+json/1", dtype="json", axes=[],
            unit="not_applicable", grid_id=None, domain_ids=[], transform_ids=[],
            dependency_ids=[value["source_fingerprint"], value["captured_registry_revision"],
                value["captured_source_manifest_revision"], value["native_plan_sha256"]],
            environment_kind=value["environment_kind"])
        and spec["geometry"] == dict(grid=None, related_grids=[], transforms=[], domains=[]),
        "Exact historical native REPORT parent required; no geometry grant.")
    _caps(value["recorded_runtime_caps"], "NATIVE_METADATA_RESOURCE_ADMITTED", RUNTIME_PROFILE)
    require(value["recorded_runtime_caps"]["reader_identity"] == reader,
        "Recorded caps/reader binding differs.")
    terminal = value["terminal_receipt"]
    closed(terminal, {"owner", "exit_code", "actual_process_exited", "reported_outcome", "evidence_kind"})
    WorkerIdentity.from_dict(terminal["owner"])
    require(type(terminal["exit_code"]) is int and terminal["exit_code"] == 0
        and terminal["actual_process_exited"] is True and terminal["reported_outcome"] == "SUCCEEDED"
        and terminal["evidence_kind"] == "OWNED_POPEN_TERMINAL",
        "Original owned successful terminal required; no live process inference.")


@dataclass(frozen=True)
class PublishedSourceReadEntry:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"receipt", "publication"})
        _receipt(value["receipt"])
        pub = value["publication"]
        closed(pub, {"schema_version", "command_id", "request_sha256", "previous_registry_revision",
            "previous_source_manifest_revision", "source_manifest_revision", "source_stat",
            "reason", "max_receipt_bytes"})
        require(pub["schema_version"] == "native-source-read-publication/2"
            and identifier(pub["command_id"]) and text(pub["reason"])
            and all(sha(pub[k]) for k in ("request_sha256", "previous_registry_revision",
                "previous_source_manifest_revision", "source_manifest_revision"))
            and pub["source_stat"] == "MATCHED_CAPTURE_IDENTITY_NOT_REHASHED",
            "Explicit publication command/CAS/provenance required.")
        capacity = pub["max_receipt_bytes"]
        require(type(capacity) is int and 1 <= capacity <= 131072,
            "Explicit bounded complete publication receipt required.",
            code="SOURCE_PUBLICATION_CAPACITY", status=413)
        body = canonical(value)
        require(len(body.encode()) <= capacity,
            "Full stored publication receipt exceeds explicit capacity; no truncation.",
            code="SOURCE_PUBLICATION_CAPACITY", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_request(self, request, *, command_id):
        v = NativeSourcePublicationRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        r, p = value["receipt"], value["publication"]
        plan = NativeMetadataPlan.from_dict(v["original_native_plan"])
        source = plan.source_plan.to_dict()
        require(all(r[k] == v[k] for k in ("namespace_id", "project_id", "source_fingerprint", "environment_kind"))
            and r["id"] == v["read_receipt_id"]
            and r["candidate_source_record"]["id"] == v["new_source_revision_id"]
            and r["previous_source_record"] == source["source_record"]
            and r["native_plan_sha256"] == plan.plan_sha256
            and r["captured_registry_revision"] == source["registry_revision"]
            and r["captured_source_manifest_revision"] == source["source_manifest_revision"]
            and r["native_parent"] == v["expected_parent"]
            and r["payload_sha256"] == v["expected_payload_sha256"]
            and r["reader_identity"] == plan.to_dict()["reader_identity"]
            and r["job_id"] == v["original_job_spec"]["id"]
            and p["command_id"] == command_id and p["request_sha256"] == hash_value(v)
            and p["previous_registry_revision"] == v["expected_registry_revision"]
            and p["previous_source_manifest_revision"] == v["expected_source_manifest_revision"]
            and p["reason"] == v["reason"] and p["max_receipt_bytes"] == v["max_receipt_bytes"],
            "Published receipt differs from the independent full original request.",
            code="SOURCE_READ_RECEIPT_BINDING_INVALID", status=409)
        return self
