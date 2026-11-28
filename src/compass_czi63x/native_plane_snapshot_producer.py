"""Independently captured original RAW_NATIVE producer; no JobStore/reconcile or pixels."""
from dataclasses import dataclass
import json
from types import SimpleNamespace

from .contracts import canonical, closed, identifier, require
from .records import sha
from .artifact_storage_contract import ArtifactStorageStatus
from .queue_contract import JobSpec
from .native_plane_snapshot_profile import plan_from_spec, snapshot_spec
from .native_plane_snapshot_view import _capacity
from .native_plane_snapshot_read import read_recorded_snapshot_job

ERROR = "NATIVE_SNAPSHOT_PRODUCER_CONTEXT_MISMATCH"
FLAGS = dict(read_scope="RECORDED_ORIGINAL_SNAPSHOT_JOB_SPEC_ONLY",
    array_delivery="NOT_INCLUDED", job_reconciliation="NOT_RUN", native_decoder="NOT_RUN",
    raw_czi_io="NOT_RUN", current_source_freshness="NOT_REVALIDATED",
    current_process_presence="NOT_REVALIDATED", scientific_qualification="NOT_RUN")


def _check(condition, message):
    require(condition, message, code=ERROR, status=409)


@dataclass(frozen=True)
class NativePlaneSnapshotProducerRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        hashes = {"source_fingerprint", "expected_workspace_revision",
                  "expected_manifest_sha256", "expected_content_sha256", "expected_task_spec_sha256"}
        closed(value, hashes | {"schema_version", "namespace_id", "environment_kind", "max_output_bytes"})
        _check(value["schema_version"] == "native-plane-snapshot-producer-request/1"
               and identifier(value["namespace_id"]) and len(value["namespace_id"]) <= 256
               and value["environment_kind"] in ("REAL", "SYNTHETIC")
               and all(sha(value[k]) for k in hashes),
               "Exact producer request namespace/source/workspace/artifact/task identity required.")
        _capacity(value["max_output_bytes"])
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class NativePlaneSnapshotProducerView:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, set(FLAGS) | {"schema_version", "artifact_id", "namespace_id", "source_fingerprint",
            "environment_kind", "workspace_revision", "manifest_sha256", "content_sha256",
            "task_spec_sha256", "snapshot_plan_sha256", "producer", "job_spec", "max_output_bytes"})
        _check(value["schema_version"] == "native-plane-snapshot-producer-view/1"
               and all(type(value[k]) is type(v) and value[k] == v for k, v in FLAGS.items()),
               "Recorded producer view grants no execution, current freshness or science.")
        _capacity(value["max_output_bytes"])
        spec = JobSpec.from_dict(value["job_spec"]).to_dict()
        plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                                   source_fingerprint=spec["source_fingerprint"]))
        artifact = snapshot_spec(plan)
        producer = value["producer"]
        closed(producer, {"job_id", "attempt_id", "fencing_token"})
        _check(all(identifier(producer[k]) and len(producer[k]) <= 256 for k in ("job_id", "attempt_id"))
               and type(producer["fencing_token"]) is int and 1 <= producer["fencing_token"] <= 2**63-1,
               "Exact recorded committed producer required.")
        _check(all(sha(value[k]) for k in ("workspace_revision", "manifest_sha256", "content_sha256"))
               and value["artifact_id"] == artifact["metadata"]["id"]
               and value["namespace_id"] == spec["namespace_id"]
               and value["source_fingerprint"] == spec["source_fingerprint"]
               and value["environment_kind"] == spec["environment_kind"]
               and value["task_spec_sha256"] == JobSpec.from_dict(spec).task_spec_sha256
               and value["snapshot_plan_sha256"] == plan.plan_sha256
               and producer["job_id"] == spec["id"],
               "Producer response differs from immutable task/snapshot/namespace.")
        body = canonical(value)
        require(len(body.encode()) <= value["max_output_bytes"],
                "Complete producer metadata exceeds explicit capacity; no truncation.",
                code="NATIVE_SNAPSHOT_PRODUCER_OUTPUT_LIMIT", status=413, category="RESOURCE")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_request(self, request):
        request = NativePlaneSnapshotProducerRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        expected = dict(namespace_id=request["namespace_id"], source_fingerprint=request["source_fingerprint"],
            environment_kind=request["environment_kind"], workspace_revision=request["expected_workspace_revision"],
            manifest_sha256=request["expected_manifest_sha256"], content_sha256=request["expected_content_sha256"],
            task_spec_sha256=request["expected_task_spec_sha256"], max_output_bytes=request["max_output_bytes"])
        _check(all(value[k] == v for k, v in expected.items()),
               "Producer differs from independently retained artifact/workspace request.")
        return self

    def require_artifact(self, status):
        status = ArtifactStorageStatus.from_dict(status).to_dict()
        value = self.to_dict()
        spec = JobSpec.from_dict(value["job_spec"]).to_dict()
        _check(status["state"] == "COMMITTED"
               and spec["expected_artifacts"] == [status["spec"]]
               and status["spec"]["metadata"]["id"] == value["artifact_id"]
               and status["spec"]["task_spec_sha256"] == value["task_spec_sha256"]
               and status["manifest_sha256"] == value["manifest_sha256"]
               and status["descriptor"]["artifact"]["content_sha256"] == value["content_sha256"]
               and {k: status[k] for k in value["producer"]} == value["producer"]
               and status["descriptor"]["binary_readable"] is False
               and status["descriptor"]["grid"] is None,
               "Producer differs from independent committed RAW_NATIVE storage; no binary/physical grant.")
        return self


def read_native_plane_snapshot_producer(*, profile, registry, artifacts, artifact_id,
                                        request, workspace_revision):
    """Read independent original JobSpec by SELECT, never infer it from snapshot header."""
    request = NativePlaneSnapshotProducerRequest.from_dict(request.to_dict())
    options = request.to_dict()
    _check(identifier(artifact_id) and len(artifact_id) <= 256
           and options["namespace_id"] == profile.project_id
           and options["source_fingerprint"] == profile.source_fingerprint
           and options["environment_kind"] == registry.environment_kind
           and options["expected_workspace_revision"] == workspace_revision,
           "Producer request belongs to another source/workspace recipient.")
    status = ArtifactStorageStatus.from_dict(artifacts.get(artifact_id)).to_dict()
    require(status["state"] == "COMMITTED", "Snapshot storage is not committed; inspect its explicit state.",
            code="NATIVE_SNAPSHOT_NOT_COMMITTED", status=409)
    require(status["spec"]["metadata"]["role"] == "RAW_NATIVE"
            and status["spec"]["metadata"]["format"] == "raw-native-plane-snapshot/1",
            "Committed RAW_NATIVE snapshot required; no unrelated producer fallback.",
            code="NATIVE_SNAPSHOT_FORMAT_UNSUPPORTED", status=501)
    _check(status["manifest_sha256"] == options["expected_manifest_sha256"]
           and status["descriptor"]["artifact"]["content_sha256"] == options["expected_content_sha256"]
           and status["spec"]["task_spec_sha256"] == options["expected_task_spec_sha256"],
           "Selected committed artifact differs from the original producer request.")
    original = read_recorded_snapshot_job(registry, status["job_id"])
    plan = plan_from_spec(original, SimpleNamespace(project_id=profile.project_id,
                                                   source_fingerprint=profile.source_fingerprint))
    value = dict(schema_version="native-plane-snapshot-producer-view/1", artifact_id=artifact_id,
        namespace_id=original["namespace_id"], source_fingerprint=original["source_fingerprint"],
        environment_kind=original["environment_kind"], workspace_revision=workspace_revision,
        manifest_sha256=status["manifest_sha256"],
        content_sha256=status["descriptor"]["artifact"]["content_sha256"],
        task_spec_sha256=status["spec"]["task_spec_sha256"], snapshot_plan_sha256=plan.plan_sha256,
        producer={k:status[k] for k in ("job_id", "attempt_id", "fencing_token")},
        job_spec=original, max_output_bytes=options["max_output_bytes"], **FLAGS)
    return NativePlaneSnapshotProducerView.from_dict(value).require_artifact(status).require_request(request).to_dict()
