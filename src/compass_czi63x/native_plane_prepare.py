"""Metadata-only native job preparation on the existing registry writer.

No raw stat/open, decoder, installation, policy, admission or queue mutation.
Every native reader pin, selector, output bound, generation and lease is explicit.
"""
from dataclasses import dataclass
import json
from types import SimpleNamespace
from .contracts import canonical, closed, identifier, require, validate_command
from .records import sha
from .queue_contract import JobSpec, hash_value
from .byte_job_prepare import PrepareByteJobRequest, prepare_registered_byte_job
from .source_byte_binding import DeclaredBytePlan
from .native_plane import NativePlaneLimits
from .native_metadata import SELECTOR_AXES
from .native_metadata_contract import validate_reader_identity
from .native_plane_operation import NativePlaneObservationPlan
from .native_plane_job import native_plane_job_spec

_NATIVE_KEYS = {"native_parameters", "lease_parameters"}


def _byte_request(value):
    # Reuse the exact declaration/revision/path/size budget contract, not its operation.
    source = {k:v for k,v in value.items() if k not in _NATIVE_KEYS}
    source["schema_version"] = "prepare-byte-job-request/1"
    return PrepareByteJobRequest.from_dict(source)


def _native_parameters(value):
    closed(value, {"reader_identity", "selector", "plane_limits",
                   "max_metadata_bytes", "execution_generation"})
    validate_reader_identity(value["reader_identity"])
    limits = NativePlaneLimits.from_dict(value["plane_limits"])
    require(limits.decoder_cores == 1,
            "Installed native plane worker requires one explicit decoder core.")
    require(isinstance(value["selector"], dict) and bool(value["selector"]) and all(
        k in SELECTOR_AXES and type(v) is int for k, v in value["selector"].items()),
        "Explicit named native plane selectors required; no singleton defaults.")
    require(type(value["max_metadata_bytes"]) is int
            and 1 <= value["max_metadata_bytes"] <= 2097152,
            "Explicit bounded native plane metadata capacity required.")
    require(identifier(value["execution_generation"]) and len(value["execution_generation"]) <= 128,
            "Explicit execution generation required; no implicit retry generation.")
    return value


def _lease_parameters(value):
    closed(value, {"heartbeat_seconds", "lease_expiry_seconds", "max_attempts"})
    require(all(type(value[k]) is int for k in value)
            and 0 < value["heartbeat_seconds"] < value["lease_expiry_seconds"] <= 3600
            and 1 <= value["max_attempts"] <= 100,
            "Explicit bounded native heartbeat/lease/attempt limits required.")
    return value


@dataclass(frozen=True)
class PrepareNativePlaneJobRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        require(isinstance(value,dict) and value.get("schema_version")==
                "prepare-native-plane-job-request/1","Exact native preparation schema required.")
        # PrepareByteJobRequest closes all common keys; required native fields are explicit.
        require(_NATIVE_KEYS <= set(value),"Native parameters and lease parameters required.")
        _byte_request(value)
        _native_parameters(value["native_parameters"])
        _lease_parameters(value["lease_parameters"])
        require(len(canonical(value).encode())<=65536,"Native preparation request too large.",
                code="COMMAND_TOO_LARGE",status=413)
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class PreparedNativePlaneJob:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)

    @classmethod
    def from_dict(cls,value):
        closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
            "method","path","command","command_sha256","plan_sha256","submission",
            "queue_revision_freshness","source_io","native_czi_decoder","scientific_execution",
            "admission"})
        constants=dict(schema_version="prepared-native-plane-job/1",method="POST",path="/v1/jobs",
            submission="NOT_SUBMITTED",queue_revision_freshness="NOT_REVALIDATED",source_io="NOT_RUN",
            native_czi_decoder="NOT_RUN",scientific_execution="NOT_RUN",admission="NOT_GRANTED")
        require(all(value[k]==v for k,v in constants.items()),
                "Native preparation cannot claim submission, admission or execution.")
        require(identifier(value["namespace_id"]) and sha(value["source_fingerprint"])
                and value["environment_kind"] in {"REAL","SYNTHETIC"},
                "Exact prepared native namespace required.")
        command=value["command"];validate_command(command)
        closed(command["payload"],{"spec","desired_intent"})
        spec=JobSpec.from_dict(command["payload"]["spec"]).to_dict()
        closed(spec["task_spec"],{"operation","plan"})
        plan=NativePlaneObservationPlan.from_dict(spec["task_spec"]["plan"])
        require(plan.to_dict()["schema_version"]=="declared-native-plane-observation-plan/1",
                "New prepared native jobs require an explicit execution generation.")
        identity=SimpleNamespace(project_id=value["namespace_id"],source_fingerprint=value["source_fingerprint"])
        expected=native_plane_job_spec(identity,plan,spec["id"],
            heartbeat_seconds=spec["lease_policy"]["heartbeat_seconds"],
            lease_expiry_seconds=spec["lease_policy"]["expiry_seconds"],
            max_attempts=spec["retry_policy"]["max_attempts"])
        source=plan.source_plan.to_dict()
        require(command["payload"]==dict(spec=expected,desired_intent="RUN")
                and command["environment_kind"]==value["environment_kind"]==source["source_record"]["environment_kind"]
                and source["namespace_id"]==value["namespace_id"]
                and source["source_fingerprint"]==value["source_fingerprint"]
                and value["command_sha256"]==hash_value(command)
                and value["plan_sha256"]==plan.plan_sha256,
                "Prepared native command/hash/namespace differs from exact plan.")
        require(len(canonical(command).encode())<=65536,"Native command exceeds HTTP byte capacity.",
                code="COMMAND_TOO_LARGE",status=413)
        require(len(canonical(value).encode())<=131072,"Prepared native response too large.")
        return cls(canonical(value))

    def require_request(self,request,*,project_id,expected_plan_sha256):
        request=PrepareNativePlaneJobRequest.from_dict(request.to_dict()).to_dict()
        value=self.to_dict();command=value["command"];spec=command["payload"]["spec"]
        plan=NativePlaneObservationPlan.from_dict(spec["task_spec"]["plan"]);source=plan.source_plan.to_dict()
        bindings=dict(namespace_id="namespace_id",source_fingerprint="source_fingerprint",
            registry_revision="expected_registry_revision",source_manifest_revision="expected_manifest_revision",
            root="source_directory",chunk_bytes="chunk_bytes",max_file_bytes="max_file_bytes")
        params=request["native_parameters"];lease=request["lease_parameters"]
        require(sha(expected_plan_sha256) and value["plan_sha256"]==expected_plan_sha256
                and source["project_id"]==project_id
                and all(source[k]==request[v] for k,v in bindings.items())
                and source["source_record"]["id"]==request["source_revision_id"]
                and value["environment_kind"]==request["environment_kind"]
                and command["command_id"]==request["command_id"]
                and command["expected_revision"]==request["expected_queue_revision"]
                and spec["id"]==request["job_id"]
                and all(plan.to_dict()[k]==v for k,v in params.items())
                and spec["lease_policy"]==dict(heartbeat_seconds=lease["heartbeat_seconds"],
                                               expiry_seconds=lease["lease_expiry_seconds"])
                and spec["retry_policy"]["max_attempts"]==lease["max_attempts"],
                "Prepared native response differs from the original request/local plan.",
                code="PREPARED_NATIVE_PLANE_REQUEST_MISMATCH",status=409)
        return self


def prepare_registered_native_plane_job(*,profile,registry,project_id,request):
    request=PrepareNativePlaneJobRequest.from_dict(request.to_dict()).to_dict()
    require(request["namespace_id"]==profile.project_id
            and request["source_fingerprint"]==profile.source_fingerprint
            and request["environment_kind"]==registry.environment_kind,
            "Native preparation context differs from the active writer.",
            code="PREPARE_CONTEXT_MISMATCH",status=409)
    common=_byte_request(request).to_dict()
    options={k:v for k,v in common.items()
             if k not in {"schema_version","namespace_id","source_fingerprint"}}
    # Existing pure byte preparation checks current declaration/hash/size metadata.
    # Its byte command stays local and is never submitted or persisted.
    byte=prepare_registered_byte_job(profile=profile,registry=registry,project_id=project_id,**options)
    source=DeclaredBytePlan.from_dict(byte.to_dict()["command"]["payload"]["spec"]["task_spec"]["plan"])
    params=request["native_parameters"]
    plan=NativePlaneObservationPlan.create(source,reader_identity=params["reader_identity"],
        selector=params["selector"],plane_limits=NativePlaneLimits.from_dict(params["plane_limits"]),
        max_metadata_bytes=params["max_metadata_bytes"],
        execution_generation=params["execution_generation"])
    spec=native_plane_job_spec(profile,plan,request["job_id"],**request["lease_parameters"])
    command=dict(command_id=request["command_id"],expected_revision=request["expected_queue_revision"],
        environment_kind=request["environment_kind"],payload=dict(spec=spec,desired_intent="RUN"))
    result=PreparedNativePlaneJob.from_dict(dict(schema_version="prepared-native-plane-job/1",
        namespace_id=profile.project_id,source_fingerprint=profile.source_fingerprint,
        environment_kind=request["environment_kind"],method="POST",path="/v1/jobs",command=command,
        command_sha256=hash_value(command),plan_sha256=plan.plan_sha256,submission="NOT_SUBMITTED",
        queue_revision_freshness="NOT_REVALIDATED",source_io="NOT_RUN",native_czi_decoder="NOT_RUN",
        scientific_execution="NOT_RUN",admission="NOT_GRANTED"))
    return result.require_request(PrepareNativePlaneJobRequest.from_dict(request),
                                  project_id=project_id,expected_plan_sha256=plan.plan_sha256)
