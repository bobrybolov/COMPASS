"""Metadata-only exact collection job draft on the existing registry writer.

No raw stat/open, decoder, policy/admission, queue mutation or second writer.
"""
from dataclasses import dataclass
import json
from types import SimpleNamespace

from .contracts import canonical, closed, identifier, require, validate_command
from .records import sha
from .queue_contract import JobSpec, hash_value
from .workspace_identity import WorkspaceIdentityView
from .native_plane_collection_plan import NativePlaneCollectionPlan
from .native_plane_collection_job import native_plane_collection_job_spec
from .native_plane_collection_profile import current_collection_plan
from .native_plane_collection_admission import MAX_WORKER_PLAN_BYTES

FLAGS = dict(submission="NOT_SUBMITTED", queue_revision_freshness="NOT_REVALIDATED",
    source_io="NOT_RUN", native_czi_decoder="NOT_RUN", scientific_execution="NOT_RUN",
    admission="NOT_GRANTED")


def _lease(value):
    closed(value, {"heartbeat_seconds", "lease_expiry_seconds", "max_attempts"})
    require(all(type(v) is int for v in value.values())
        and 0 < value["heartbeat_seconds"] < value["lease_expiry_seconds"] <= 3600
        and 1 <= value["max_attempts"] <= 100, "Explicit bounded collection lease required.")
    return value


@dataclass(frozen=True)
class PrepareNativeCollectionJobRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint",
            "environment_kind", "expected_workspace", "original_plan", "job_id",
            "command_id", "expected_queue_revision", "lease_parameters"})
        require(value["schema_version"] == "prepare-native-collection-job-request/1",
                "Exact collection preparation schema required.")
        require(all(identifier(value[k]) for k in ("namespace_id", "job_id", "command_id"))
            and sha(value["source_fingerprint"]) and sha(value["expected_queue_revision"])
            and value["environment_kind"] in {"REAL", "SYNTHETIC"},
            "Explicit collection identifiers, revisions and namespace required.")
        workspace = WorkspaceIdentityView.from_dict(value["expected_workspace"]).to_dict()
        plan = NativePlaneCollectionPlan.from_dict(value["original_plan"])
        source = plan.source_plan.to_dict()
        require(workspace["namespace_id"] == source["namespace_id"] == value["namespace_id"]
            and workspace["source_fingerprint"] == source["source_fingerprint"] == value["source_fingerprint"]
            and workspace["environment_kind"] == source["source_record"]["environment_kind"] == value["environment_kind"],
            "Original collection/source/workspace context differs.",
            code="PREPARE_CONTEXT_MISMATCH", status=409)
        _lease(value["lease_parameters"])
        require(len(plan.data_json.encode()) <= MAX_WORKER_PLAN_BYTES,
            "Collection exceeds the worker's explicit IPC capacity; no truncation.",
            code="NATIVE_COLLECTION_WORKER_PLAN_LIMIT", status=413)
        require(len(canonical(value).encode()) <= 65536, "Collection request too large.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class PreparedNativeCollectionJob:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, set(FLAGS) | {"schema_version", "namespace_id", "source_fingerprint",
            "environment_kind", "workspace", "method", "path", "command",
            "command_sha256", "request_sha256", "plan_sha256", "sequence_sha256"})
        require(value["schema_version"] == "prepared-native-collection-job/1"
            and value["method"] == "POST" and value["path"] == "/v1/jobs"
            and all(value[k] == v for k, v in FLAGS.items()),
            "Collection draft cannot claim submission, admission or execution.")
        require(identifier(value["namespace_id"]) and sha(value["source_fingerprint"])
            and sha(value["request_sha256"]) and value["environment_kind"] in {"REAL", "SYNTHETIC"},
            "Exact prepared collection context required.")
        workspace = WorkspaceIdentityView.from_dict(value["workspace"]).to_dict()
        command = value["command"]
        validate_command(command)
        closed(command["payload"], {"spec", "desired_intent"})
        spec = JobSpec.from_dict(command["payload"]["spec"]).to_dict()
        closed(spec["task_spec"], {"operation", "plan"})
        plan = NativePlaneCollectionPlan.from_dict(spec["task_spec"]["plan"])
        source = plan.source_plan.to_dict()
        identity = SimpleNamespace(project_id=value["namespace_id"],
                                   source_fingerprint=value["source_fingerprint"])
        expected = native_plane_collection_job_spec(identity, plan, spec["id"],
            heartbeat_seconds=spec["lease_policy"]["heartbeat_seconds"],
            lease_expiry_seconds=spec["lease_policy"]["expiry_seconds"],
            max_attempts=spec["retry_policy"]["max_attempts"])
        require(command["payload"] == dict(spec=expected, desired_intent="RUN")
            and workspace["namespace_id"] == source["namespace_id"] == value["namespace_id"]
            and workspace["source_fingerprint"] == source["source_fingerprint"] == value["source_fingerprint"]
            and workspace["environment_kind"] == source["source_record"]["environment_kind"]
                == command["environment_kind"] == value["environment_kind"]
            and value["command_sha256"] == hash_value(command)
            and value["plan_sha256"] == plan.plan_sha256
            and value["sequence_sha256"] == plan.sequence.plan_sha256,
            "Prepared collection command/spec/source/workspace/hash differs.")
        require(len(canonical(command).encode()) <= 65536
            and len(canonical(value).encode()) <= 131072, "Prepared collection exceeds transport capacity.",
            code="COMMAND_TOO_LARGE", status=413)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_request(self, request, *, project_id, expected_plan_sha256):
        request = PrepareNativeCollectionJobRequest.from_dict(request.to_dict()).to_dict()
        value = self.to_dict()
        command = value["command"]
        spec = command["payload"]["spec"]
        plan = NativePlaneCollectionPlan.from_dict(spec["task_spec"]["plan"])
        lease = request["lease_parameters"]
        require(sha(expected_plan_sha256) and value["plan_sha256"] == expected_plan_sha256
            and value["request_sha256"] == hash_value(request)
            and value["namespace_id"] == request["namespace_id"]
            and value["source_fingerprint"] == request["source_fingerprint"]
            and value["environment_kind"] == request["environment_kind"]
            and value["workspace"] == request["expected_workspace"]
            and plan.to_dict() == request["original_plan"]
            and plan.source_plan.to_dict()["project_id"] == project_id
            and command["command_id"] == request["command_id"]
            and command["expected_revision"] == request["expected_queue_revision"]
            and spec["id"] == request["job_id"]
            and spec["lease_policy"] == dict(heartbeat_seconds=lease["heartbeat_seconds"],
                                            expiry_seconds=lease["lease_expiry_seconds"])
            and spec["retry_policy"]["max_attempts"] == lease["max_attempts"],
            "Collection reply differs from the independent original request/plan.",
            code="PREPARED_NATIVE_COLLECTION_REQUEST_MISMATCH", status=409)
        return self


def prepare_registered_native_collection_job(*, profile, registry, workspace, project_id, request):
    request = PrepareNativeCollectionJobRequest.from_dict(request.to_dict()).to_dict()
    current_workspace = WorkspaceIdentityView.from_snapshot(workspace).to_dict()
    require(request["namespace_id"] == profile.project_id
        and request["source_fingerprint"] == profile.source_fingerprint
        and request["environment_kind"] == registry.environment_kind,
        "Collection preparation differs from the active writer.",
        code="PREPARE_CONTEXT_MISMATCH", status=409)
    require(request["expected_workspace"] == current_workspace,
        "Original workspace identity changed; no rebinding.",
        code="WORKSPACE_IDENTITY_MISMATCH", status=409)
    plan = NativePlaneCollectionPlan.from_dict(request["original_plan"])
    require(plan.source_plan.to_dict()["project_id"] == project_id,
        "Collection belongs to another biological project.",
        code="PREPARE_CONTEXT_MISMATCH", status=409)
    current_collection_plan(registry, profile, plan)
    spec = native_plane_collection_job_spec(profile, plan, request["job_id"],
                                           **request["lease_parameters"])
    command = dict(command_id=request["command_id"],
        expected_revision=request["expected_queue_revision"], environment_kind=request["environment_kind"],
        payload=dict(spec=spec, desired_intent="RUN"))
    value = PreparedNativeCollectionJob.from_dict(dict(
        schema_version="prepared-native-collection-job/1", namespace_id=profile.project_id,
        source_fingerprint=profile.source_fingerprint, environment_kind=registry.environment_kind,
        workspace=current_workspace, method="POST", path="/v1/jobs", command=command,
        command_sha256=hash_value(command), request_sha256=hash_value(request),
        plan_sha256=plan.plan_sha256, sequence_sha256=plan.sequence.plan_sha256, **FLAGS))
    return value.require_request(PrepareNativeCollectionJobRequest.from_dict(request),
        project_id=project_id, expected_plan_sha256=plan.plan_sha256)
