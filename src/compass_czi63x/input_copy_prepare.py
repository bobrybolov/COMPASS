"""Pure draft of one explicit copy command; no filesystem, policy, admission or queue mutation."""
from dataclasses import dataclass
from types import SimpleNamespace
import json

from .contracts import canonical, closed, identifier, require, validate_command
from .records import sha
from .queue_contract import JobSpec, hash_value
from .input_copy_contract import InputCacheCopyPlan
from .input_copy_job import input_copy_job_spec
from .input_copy_profile import InputCopyTask, current_task

FLAGS = dict(submission="NOT_SUBMITTED", queue_revision_freshness="NOT_REVALIDATED",
    source_io="NOT_RUN", copy_execution="NOT_RUN", native_czi_decoder="NOT_RUN",
    scientific_execution="NOT_RUN", admission="NOT_GRANTED", source_registration="NOT_PERFORMED",
    current_original_source_freshness="NOT_REVALIDATED", current_cache_freshness="NOT_REVALIDATED",
    source_manifest_validation="DECLARATION_ONLY", full_copy_set_capacity="NOT_REVALIDATED")


def _spec(request):
    identity=SimpleNamespace(project_id=request["namespace_id"],source_fingerprint=request["source_fingerprint"])
    return input_copy_job_spec(identity,InputCacheCopyPlan.from_dict(request["plan"]),request["job_id"],
        expected_registry_revision=request["expected_registry_revision"],resume=request["resume"],
        request_generation=request["request_generation"],cpu_time_limit_seconds=request["cpu_time_limit_seconds"],
        **request["lease_parameters"])


@dataclass(frozen=True)
class PrepareInputCopyJobRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind",
            "biological_project_id","expected_workspace_revision","expected_registry_revision",
            "expected_queue_revision","plan","resume","request_generation","cpu_time_limit_seconds",
            "lease_parameters","job_id","command_id"})
        require(value["schema_version"]=="prepare-input-copy-job-request/1"
            and all(identifier(value[k]) for k in ("namespace_id","biological_project_id","job_id","command_id"))
            and all(sha(value[k]) for k in ("source_fingerprint","expected_workspace_revision",
                "expected_registry_revision","expected_queue_revision"))
            and isinstance(value["environment_kind"],str) and value["environment_kind"] in {"REAL","SYNTHETIC"},
            "Exact copy draft identity/revisions required.")
        plan=InputCacheCopyPlan.from_dict(value["plan"]).to_dict()
        require(plan["namespace_id"]==value["namespace_id"] and plan["source_fingerprint"]==value["source_fingerprint"]
            and plan["environment_kind"]==value["environment_kind"]
            and plan["biological_project_id"]==value["biological_project_id"],
            "Original copy plan differs from draft namespace/project/environment.")
        closed(value["lease_parameters"],{"heartbeat_seconds","lease_expiry_seconds","max_attempts"})
        lease=value["lease_parameters"]
        require(all(type(lease[k]) is int for k in lease)
            and 0<lease["heartbeat_seconds"]<lease["lease_expiry_seconds"]<=3600
            and 1<=lease["max_attempts"]<=100,
            "Explicit preparation heartbeat/lease/attempt bounds required; lease maximum3600 seconds.")
        # The same exact job builder validates every explicit task/lease/restart bound.
        _spec(value)
        raw=canonical(value)
        require(len(raw.encode())<=65536,"Copy draft request byte limit.",code="COMMAND_TOO_LARGE",status=413)
        return cls(raw)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())


@dataclass(frozen=True)
class PreparedInputCopyJob:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","request","request_sha256","plan_sha256","method","path",
            "command","command_sha256"}|set(FLAGS))
        require(value["schema_version"]=="prepared-input-copy-job/1" and value["method"]=="POST"
            and value["path"]=="/v1/jobs" and all(value[k]==v for k,v in FLAGS.items()),
            "Prepared copy cannot claim source/cache verification, submission, admission or execution.")
        request=PrepareInputCopyJobRequest.from_dict(value["request"])
        r=request.to_dict()
        expected=dict(command_id=r["command_id"],expected_revision=r["expected_queue_revision"],
            environment_kind=r["environment_kind"],payload=dict(spec=_spec(r),desired_intent="RUN"))
        validate_command(value["command"])
        require(value["command"]==expected and value["request_sha256"]==request.sha256
            and value["plan_sha256"]==InputCacheCopyPlan.from_dict(r["plan"]).sha256
            and value["command_sha256"]==hash_value(expected),
            "Prepared copy command differs from exact original plan/request/task.",
            code="PREPARED_INPUT_COPY_REQUEST_MISMATCH",status=409)
        require(len(canonical(expected).encode())<=65536,"Copy command exceeds HTTP byte capacity.",
            code="COMMAND_TOO_LARGE",status=413)
        raw=canonical(value)
        require(len(raw.encode())<=131072,"Prepared copy response byte capacity exceeded.",
            code="COMMAND_TOO_LARGE",status=413)
        return cls(raw)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_request(self,original_request,*,project_id,expected_plan_sha256):
        value=self.from_dict(self.to_dict()).to_dict()
        original=PrepareInputCopyJobRequest.from_dict(original_request.to_dict())
        require(value["request"]==original.to_dict()
            and original.to_dict()["biological_project_id"]==project_id
            and sha(expected_plan_sha256) and value["plan_sha256"]==expected_plan_sha256,
            "Copy draft differs from caller's independent original request/plan; no rebinding.",
            code="PREPARED_INPUT_COPY_REQUEST_MISMATCH",status=409)
        return self


def prepare_registered_input_copy_job(*,profile,registry,project_id,workspace_revision,request):
    request=PrepareInputCopyJobRequest.from_dict(request.to_dict())
    r=request.to_dict()
    require(r["namespace_id"]==profile.project_id and r["source_fingerprint"]==profile.source_fingerprint
        and r["environment_kind"]==registry.environment_kind
        and r["biological_project_id"]==project_id
        and r["expected_workspace_revision"]==workspace_revision,
        "Copy preparation recipient/source/project differs.",code="PREPARE_CONTEXT_MISMATCH",status=409)
    # Current domain revision/project only; no stat of original/cache, capacity probe or manifest IO.
    spec=_spec(r)
    current_task(registry,profile,InputCopyTask.from_dict(spec["task_spec"]))
    command=dict(command_id=r["command_id"],expected_revision=r["expected_queue_revision"],
        environment_kind=r["environment_kind"],payload=dict(spec=spec,desired_intent="RUN"))
    return PreparedInputCopyJob.from_dict(dict(schema_version="prepared-input-copy-job/1",
        request=r,request_sha256=request.sha256,plan_sha256=InputCacheCopyPlan.from_dict(r["plan"]).sha256,
        method="POST",path="/v1/jobs",command=command,command_sha256=hash_value(command),**FLAGS)
        ).require_request(request,project_id=project_id,expected_plan_sha256=InputCacheCopyPlan.from_dict(r["plan"]).sha256)
