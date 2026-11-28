"""Closed metadata-only view of a committed RAW_NATIVE plane snapshot.

No pixels, native reader, source access, current runtime proof or physical
qualification is provided by parsing this recorded provenance.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from types import SimpleNamespace

from .contracts import canonical, closed, identifier, require
from .records import sha
from .artifact_storage_contract import ArtifactSpec, ArtifactStorageStatus
from .native_plane_contract import validate_native_plane_success
from .native_plane_snapshot import (
    HEADER_FILENAME, PAYLOAD_FILENAME, validate_snapshot_digest)
from .native_plane_snapshot_profile import (
    NativePlaneSnapshotPlan, PROOF_FILENAME, preexport_proof, snapshot_spec, plan_from_spec)
from .queue_contract import JobSpec

MAX_VIEW_BYTES = 2 * 1024 * 1024 - 4096
ERROR = "NATIVE_SNAPSHOT_VIEW_MISMATCH"
FLAGS = dict(
    read_scope="COMMITTED_RAW_NATIVE_HEADER_AND_PREEXPORT_PROOF_ONLY",
    array_delivery="NOT_INCLUDED", raw_czi_io="NOT_RUN", native_decoder="NOT_RUN",
    mask_array_io="NOT_RUN", current_source_freshness="NOT_REVALIDATED",
    current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
    physical_geometry="NOT_QUALIFIED", channel_role_mapping="NOT_RESOLVED",
    source_processing_qualification="NOT_ESTABLISHED_BY_NATIVE_SNAPSHOT",
    scientific_execution="NOT_RUN", scientific_qualification="NOT_RUN",
    metadata_dictionary_additions="NONE_IMAGE_DESCRIPTOR_FIELDS_ONLY",
    payload_integrity="SERVER_VERIFIED_COMMITTED_FILES_AT_READ")


def _check(condition, message):
    require(condition, message, code=ERROR, status=409)


def _capacity(value):
    require(type(value) is int and 1 <= value <= MAX_VIEW_BYTES,
            "Explicit bounded complete snapshot metadata capacity required.",
            code="NATIVE_SNAPSHOT_VIEW_CAPACITY_INVALID")


@dataclass(frozen=True)
class NativePlaneSnapshotRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        hashes = {"source_fingerprint", "expected_workspace_revision", "expected_manifest_sha256", "expected_content_sha256",
                  "expected_task_spec_sha256", "expected_plan_sha256"}
        closed(value, hashes | {"schema_version", "namespace_id", "environment_kind", "max_output_bytes"})
        _check(value["schema_version"] == "native-plane-snapshot-request/1"
               and identifier(value["namespace_id"]) and len(value["namespace_id"]) <= 256
               and value["environment_kind"] in ("REAL", "SYNTHETIC")
               and all(sha(value[k]) for k in hashes),
               "Exact snapshot request namespace/source/artifact/task/plan identity required.")
        _capacity(value["max_output_bytes"])
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


def snapshot_inventory(header, observation):
    """Exact three-file digests, without treating a supplied array hash as pixel access."""
    raw_header = canonical(header).encode()
    raw_proof = preexport_proof(observation)
    rows = [
        dict(path=HEADER_FILENAME, size_bytes=len(raw_header), sha256=sha256(raw_header).hexdigest()),
        dict(path=PROOF_FILENAME, size_bytes=len(raw_proof), sha256=sha256(raw_proof).hexdigest()),
        dict(path=PAYLOAD_FILENAME, size_bytes=header["storage"]["size_bytes"],
             sha256=header["storage"]["sha256"])]
    return sorted(rows, key=lambda row: row["path"])


@dataclass(frozen=True)
class NativePlaneSnapshotView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, set(FLAGS) | {
            "schema_version", "artifact_id", "format", "environment_kind", "namespace_id",
            "source_fingerprint", "workspace_revision", "manifest_sha256", "content_sha256", "task_spec_sha256",
            "snapshot_plan_sha256", "snapshot_plan", "header", "preceding_observation",
            "file_inventory", "producer", "max_output_bytes"})
        _check(value["schema_version"] == "native-plane-snapshot-view/1"
               and value["format"] == "raw-native-plane-snapshot/1"
               and all(type(value[k]) is type(v) and value[k] == v for k, v in FLAGS.items()),
               "Snapshot metadata cannot confer pixels, physical/runtime or scientific qualification.")
        _capacity(value["max_output_bytes"])
        plan = NativePlaneSnapshotPlan.from_dict(value["snapshot_plan"])
        observation_plan = plan.observation_plan
        source = observation_plan.source_plan.to_dict()
        header = value["header"]
        result = validate_native_plane_success(observation_plan, value["preceding_observation"])
        validate_snapshot_digest(header, size_bytes=result["plane_metadata"]["array_nbytes"],
                                 payload_sha256=result["array_sha256"])
        _check(canonical(header["plan"]) == observation_plan.data_json
               and canonical(header["plane_metadata"]) == canonical(result["plane_metadata"]),
               "Snapshot header differs from the immutable plan and preceding observation.")
        expected_inventory = snapshot_inventory(header, result)
        spec = snapshot_spec(plan)
        _check(canonical(value["file_inventory"]) == canonical(expected_inventory)
               and value["content_sha256"] == sha256(canonical(expected_inventory).encode()).hexdigest()
               and value["task_spec_sha256"] == spec["task_spec_sha256"]
               and value["snapshot_plan_sha256"] == plan.plan_sha256
               and value["artifact_id"] == spec["metadata"]["id"]
               and value["environment_kind"] == spec["metadata"]["environment_kind"]
               and value["namespace_id"] == source["namespace_id"]
               and value["source_fingerprint"] == source["source_fingerprint"]
               and sha(value["manifest_sha256"]) and sha(value["workspace_revision"]),
               "Snapshot inventory/artifact/namespace/content/task/plan binding differs.")
        # Expected storage axes/dtype are independent plan choices, not inferred from header.
        _check(header["storage"]["axes"] == plan.to_dict()["expected_returned_axes"]
               and header["storage"]["dtype"] == plan.to_dict()["expected_dtype"],
               "Returned native axes/dtype differ from the original snapshot task.")
        producer = value["producer"]
        closed(producer, {"job_id", "attempt_id", "fencing_token"})
        _check(all(identifier(producer[k]) and len(producer[k]) <= 256
                   for k in ("job_id", "attempt_id"))
               and type(producer["fencing_token"]) is int and 1 <= producer["fencing_token"] <= 2**63-1,
               "Recorded owned snapshot producer required.")
        body = canonical(value)
        require(len(body.encode()) <= value["max_output_bytes"],
                "Full snapshot metadata exceeds explicit capacity; no truncation.",
                code="NATIVE_SNAPSHOT_VIEW_OUTPUT_LIMIT", status=413, category="RESOURCE")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_request(self, request):
        request = NativePlaneSnapshotRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        expected = {
            "namespace_id": request["namespace_id"], "source_fingerprint": request["source_fingerprint"],
            "environment_kind": request["environment_kind"],
            "workspace_revision": request["expected_workspace_revision"],
            "manifest_sha256": request["expected_manifest_sha256"],
            "content_sha256": request["expected_content_sha256"],
            "task_spec_sha256": request["expected_task_spec_sha256"],
            "snapshot_plan_sha256": request["expected_plan_sha256"],
            "max_output_bytes": request["max_output_bytes"]}
        _check(all(value[k] == v for k, v in expected.items()),
               "Snapshot view differs from the independently retained request; no rebinding.")
        return self

    def require_artifact(self, status):
        status = ArtifactStorageStatus.from_dict(status).to_dict()
        value = self.to_dict()
        plan = NativePlaneSnapshotPlan.from_dict(value["snapshot_plan"])
        expected = snapshot_spec(plan)
        _check(status["state"] == "COMMITTED" and status["spec"] == expected
               and status["manifest_sha256"] == value["manifest_sha256"]
               and {k: status[k] for k in value["producer"]} == value["producer"],
               "Snapshot differs from independently captured committed storage/producer.")
        descriptor = status["descriptor"]
        _check(descriptor == ArtifactSpec.from_dict(expected).descriptor(content_sha256=value["content_sha256"],
                                     manifest_sha256=value["manifest_sha256"]),
               "Snapshot descriptor differs; no physical/binary delivery grant.")
        return self

    def require_job(self, original_spec):
        spec = JobSpec.from_dict(original_spec).to_dict()
        plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                                   source_fingerprint=spec["source_fingerprint"]))
        value = self.to_dict()
        _check(canonical(plan.to_dict()) == canonical(value["snapshot_plan"])
               and spec["id"] == value["producer"]["job_id"]
               and JobSpec.from_dict(spec).task_spec_sha256 == value["task_spec_sha256"],
               "Snapshot differs from its independent original producer JobSpec.")
        return self


def snapshot_view_data(*, status, original_job_spec, header, observation, inventory, workspace_revision, max_output_bytes):
    """Build from independently read artifact/job records and exact metadata files."""
    spec = JobSpec.from_dict(original_job_spec).to_dict()
    plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                               source_fingerprint=spec["source_fingerprint"]))
    value = dict(
        schema_version="native-plane-snapshot-view/1", artifact_id=status["spec"]["metadata"]["id"],
        format=status["spec"]["metadata"]["format"], environment_kind=status["spec"]["metadata"]["environment_kind"],
        namespace_id=spec["namespace_id"], source_fingerprint=spec["source_fingerprint"],
        workspace_revision=workspace_revision,
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=spec["expected_artifacts"][0]["task_spec_sha256"],
        snapshot_plan_sha256=plan.plan_sha256, snapshot_plan=plan.to_dict(), header=header,
        preceding_observation=observation, file_inventory=inventory,
        producer={k:status[k] for k in ("job_id", "attempt_id", "fencing_token")},
        max_output_bytes=max_output_bytes, **FLAGS)
    return NativePlaneSnapshotView.from_dict(value).require_artifact(status).require_job(spec)
