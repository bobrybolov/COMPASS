"""Pure recorded native producer request/view; no database, file or process IO."""
from dataclasses import dataclass
import json
from types import SimpleNamespace

from .contracts import canonical, closed, identifier, require
from .records import environment, sha
from .queue_contract import JobSpec, hash_value
from .job_contract import JobRecord
from .job_attempt_view import RecordedAttemptPage
from .artifact_storage_contract import ArtifactStorageStatus
from .native_metadata_operation import NativeMetadataPlan
from .native_metadata_profile import plan_from_spec, report_spec

FLAGS = dict(read_scope="RECORDED_NATIVE_PRODUCER_DATABASE_ROWS_ONLY",
    publication_admission="NOT_GRANTED_BY_THIS_VIEW", current_source_freshness="NOT_REVALIDATED",
    current_process_presence="NOT_REVALIDATED", current_resource_enforcement="NOT_REVALIDATED",
    source_bytes="NOT_READ", native_reader="NOT_EXECUTED", scientific_qualification="NOT_RUN")


@dataclass(frozen=True)
class NativeProducerProofRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "project_id", "expected_workspace_revision", "expected_parent", "original_native_plan",
            "original_job_spec", "after_fence", "limit", "max_output_bytes"})
        require(value["schema_version"] == "native-producer-proof-request/1"
            and identifier(value["namespace_id"]) and identifier(value["project_id"])
            and environment(value["environment_kind"])
            and sha(value["source_fingerprint"]) and sha(value["expected_workspace_revision"]),
            "Explicit native producer proof recipient required.")
        parent = ArtifactStorageStatus.from_dict(value["expected_parent"]).to_dict()
        job = JobSpec.from_dict(value["original_job_spec"]).to_dict()
        profile = SimpleNamespace(project_id=value["namespace_id"], source_fingerprint=value["source_fingerprint"])
        plan = NativeMetadataPlan.from_dict(value["original_native_plan"])
        source = plan.source_plan.to_dict()
        require(parent["state"] == "COMMITTED" and parent["reason_code"] is None
            and parent["descriptor"] is not None and parent["spec"] == report_spec(plan)
            and parent["job_id"] == job["id"] and plan_from_spec(job, profile).to_dict() == plan.to_dict()
            and source["project_id"] == value["project_id"]
            and source["source_record"]["environment_kind"] == value["environment_kind"] == job["environment_kind"],
            "Exact independent COMMITTED parent/full native plan and producer required.",
            code="NATIVE_PRODUCER_PROOF_BINDING_INVALID", status=409)
        require(type(value["after_fence"]) is int and value["after_fence"] == parent["fencing_token"] - 1
            and type(value["limit"]) is int and value["limit"] == 1,
            "Explicit single parent-attempt cursor required.")
        capacity = value["max_output_bytes"]
        require(type(capacity) is int and 1 <= capacity <= 131072,
            "Explicit full producer proof capacity required.", code="NATIVE_PRODUCER_PROOF_CAPACITY", status=413)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Full producer request exceeds HTTP bound.",
            code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class NativeProducerProofView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, request):
        v = NativeProducerProofRequest.from_dict(request.to_dict()).to_dict()
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "project_id", "workspace_revision", "parent", "native_plan_sha256",
            "original_job_spec_sha256", "job_record", "attempts"} | set(FLAGS))
        require(value["schema_version"] == "native-producer-proof-view/1"
            and all(value[k] == flag for k, flag in FLAGS.items())
            and all(value[k] == v[k] for k in ("namespace_id", "source_fingerprint", "environment_kind", "project_id"))
            and value["workspace_revision"] == v["expected_workspace_revision"]
            and value["parent"] == v["expected_parent"]
            and value["native_plan_sha256"] == NativeMetadataPlan.from_dict(v["original_native_plan"]).plan_sha256
            and value["original_job_spec_sha256"] == hash_value(v["original_job_spec"]),
            "Recorded producer view differs from independent originals.",
            code="NATIVE_PRODUCER_PROOF_BINDING_INVALID", status=409)
        record = JobRecord.from_dict(value["job_record"]).to_dict()
        job = v["original_job_spec"]
        page = RecordedAttemptPage.from_dict(value["attempts"]).require_spec(job).to_dict()
        require(record["id"] == job["id"] and record["environment_kind"] == v["environment_kind"]
            and record["task_spec_sha256"] == hash_value(job["task_spec"])
            and record["attempt_id"] == page["current_attempt_id"]
            and page["after_fence"] == v["after_fence"] and page["limit"] == v["limit"],
            "Recorded producer and attempt cursor differ.", code="NATIVE_PRODUCER_PROOF_BINDING_INVALID", status=409)
        # This is observation, not successful-publication admission. The separate
        # candidate contract requires one successful current owned terminal.
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

