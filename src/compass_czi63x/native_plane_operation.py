"""Declared byte-fenced native plane observation, not an application worker.

Caller must supply a separately admitted process with native allocation/CPU/wall
bounds. No array is exported, registered or prepared. Blocking native calls
cannot be interrupted by this function; process supervision remains required.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import canonical,closed,identifier,require
from .native_metadata import _reader_binding,SELECTOR_AXES
from .native_metadata_contract import validate_reader_identity
from .native_plane import NativePlaneLimits,read_native_plane
from .source_byte_binding import DeclaredBytePlan,require_current_byte_plan,verify_declared_bytes
from .source_scan import _cancelled,_progress
from .verified_native_source import verified_native_source
from .byte_io_profile import validate_success as validate_bytes

OPERATION="observe-declared-source-native-plane/1"
PLAN_SCHEMA="declared-native-plane-observation-plan/1"
ENVELOPE_BYTE_LIMIT=65536

@dataclass(frozen=True)
class NativePlaneObservationPlan:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","operation","source_plan","reader_identity","selector",
                      "plane_limits","max_metadata_bytes","execution_generation"})
        require(value["schema_version"]==PLAN_SCHEMA and value["operation"]==OPERATION,
                "Exact native plane observation schema/operation required.")
        source=DeclaredBytePlan.from_dict(value["source_plan"])
        require(source.to_dict()["source_record"]["environment_kind"] in {"REAL","SYNTHETIC"},
                "Native plane data IO is not a DOCUMENT_ONLY operation.")
        identity=validate_reader_identity(value["reader_identity"])
        require(isinstance(value["selector"],dict) and bool(value["selector"])
                and all(k in SELECTOR_AXES and type(v) is int for k,v in value["selector"].items()),
                "Explicit named native plane selector required; no singleton defaults.")
        limits=NativePlaneLimits.from_dict(value["plane_limits"])
        require(type(value["max_metadata_bytes"]) is int and 1<=value["max_metadata_bytes"]<=2097152
                and identifier(value["execution_generation"]) and len(value["execution_generation"])<=128,
                "Explicit bounded metadata capacity and execution generation required.")
        body=canonical(value|dict(source_plan=source.to_dict(),reader_identity=identity,plane_limits=limits.to_dict()))
        require(len(body.encode())<=32768,"Native plane plan exceeds IPC capacity.")
        value = cls(body)
        # Reuse only validated immutable derived DTOs, never live IO/admission.
        object.__setattr__(value, "_validated_source_plan", (body, source))
        return value

    @classmethod
    def create(cls,source_plan,*,reader_identity,selector,plane_limits,max_metadata_bytes,execution_generation):
        return cls.from_dict(dict(schema_version=PLAN_SCHEMA,operation=OPERATION,source_plan=source_plan.to_dict(),
            reader_identity=reader_identity,selector=selector,plane_limits=plane_limits.to_dict(),
            max_metadata_bytes=max_metadata_bytes,execution_generation=execution_generation))

    def to_dict(self):return json.loads(self.data_json)

    @property
    def plan_sha256(self):return sha256(self.data_json.encode()).hexdigest()

    @property
    def source_plan(self):
        cached = getattr(self, "_validated_source_plan", None)
        if cached is not None and cached[0] == self.data_json:
            return cached[1]
        return DeclaredBytePlan.from_dict(self.to_dict()["source_plan"])

def require_current_native_plane_plan(plan,inventory,*,namespace_id,source_fingerprint,registry_revision):
    plan=NativePlaneObservationPlan.from_dict(plan.to_dict())
    require_current_byte_plan(plan.source_plan,inventory,namespace_id=namespace_id,
        source_fingerprint=source_fingerprint,registry_revision=registry_revision)
    return plan

def _observe_declared_native_plane_with_array(plan,*,cancel=None,progress=None):
    """Internal pre-export observation; caller must discard or separately bind bytes."""
    plan=NativePlaneObservationPlan.from_dict(plan.to_dict());value=plan.to_dict()
    source_plan=plan.source_plan;source=source_plan.to_dict();record=source["source_record"]
    plane=None
    result=dict(schema_version="declared-native-plane-observation/1",operation=OPERATION,
        plan_sha256=plan.plan_sha256,source_plan_sha256=source_plan.plan_sha256,
        execution_generation=value["execution_generation"],
        **{k:source[k] for k in ("namespace_id","project_id","source_fingerprint","registry_revision","source_manifest_revision")},
        source_revision_id=record["id"],environment_kind=record["environment_kind"],
        status="NOT_RUN",reason=None,byte_before=None,byte_after=None,
        native_array_state="NOT_RUN",plane_metadata=None,plane_metadata_sha256=None,array_sha256=None,
        array_hash_representation="NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST",
        array_export="NOT_PERFORMED",source_registration="NOT_PERFORMED",raw_mutation="NOT_PERFORMED",
        pixel_read="NOT_RUN",preparation="NOT_RUN",mask_array_io="NOT_RUN",scientific_execution="NOT_RUN",
        physical_geometry="NOT_QUALIFIED",channel_role_mapping="NOT_RESOLVED",
        application_worker_admission="NOT_IMPLEMENTED",artifact_acceptance="NOT_PERFORMED",
        native_allocation_bound="EXTERNAL_ADMITTED_PROCESS_REQUIRED",
        freshness="CONTROLLER_CURRENT_PLAN_RECHECK_REQUIRED")

    def finish(status,reason):
        result.update(status=status,reason=reason)
        require(len(canonical(result).encode())<=value["max_metadata_bytes"]+ENVELOPE_BYTE_LIMIT,
                "Native plane observation envelope exceeds explicit capacity.",
                code="NATIVE_PLANE_OBSERVATION_OUTPUT_LIMIT",status=413)
        return result,plane
    def hash_progress(phase):
        return None if progress is None else lambda event:_progress(progress,event|dict(operation_stage=phase))
    before=verify_declared_bytes(source_plan,cancel=cancel,progress=hash_progress("SOURCE_SHA_BEFORE_NATIVE_PLANE"))
    result["byte_before"]=before
    if before["status"]!="VERIFIED_DECLARED_BYTES":return finish(before["status"],before["reason"])
    if _cancelled(cancel):return finish("CANCELLED","CANCEL_REQUESTED")
    _,actual=_reader_binding()
    require(actual==value["reader_identity"],"Installed reader differs from immutable native plane plan.",
            code="NATIVE_PLANE_READER_IDENTITY_MISMATCH",status=409,category="MODEL_IDENTITY",stage="NATIVE_READER_BINDING")
    _progress(progress,dict(stage="NATIVE_PLANE_DECODE",bytes_read=None,total_bytes=None,operation_stage="NATIVE_PLANE_DECODE"))
    if _cancelled(cancel):return finish("CANCELLED","CANCEL_REQUESTED")
    row=dict(relative_path=record["relative_path"],kind="FILE",eligibility="ELIGIBLE",
             reason="DECLARED_NATIVE_PLANE_OBSERVATION",identity=before["observed_file_identity"])
    with verified_native_source(source["root"],row,expected_root=before["observed_root_identity"],
            max_file_bytes=source["max_file_bytes"],buffer_bytes=source["chunk_bytes"]) as handle:
        plane=read_native_plane(handle,limits=NativePlaneLimits.from_dict(value["plane_limits"]),
            selector=value["selector"],environment_kind=record["environment_kind"])
    result.update(native_array_state="DECODED_DISCARDED",pixel_read="PERFORMED_NO_ARRAY_EXPORT")
    if _cancelled(cancel):return finish("CANCELLED","CANCEL_REQUESTED")
    metadata=plane.metadata()
    require(metadata["reader_identity"]==value["reader_identity"] and metadata["selector"]==value["selector"]
            and metadata["limits"]==value["plane_limits"] and metadata["environment_kind"]==record["environment_kind"]
            and metadata["array_writeable"] is False and plane.array.flags.writeable is False
            and plane.array.dtype.str==metadata["dtype"] and plane.array.nbytes==metadata["array_nbytes"]
            and list(plane.array.shape)==[n for axis,n in metadata["returned_shape"]],
            "Native plane metadata differs from decoded array or immutable request.",
            code="NATIVE_PLANE_OBSERVATION_RESULT_MISMATCH")
    require(len(canonical(metadata).encode())<=value["max_metadata_bytes"],
            "Native plane metadata exceeds explicit capacity; no truncation.",
            code="NATIVE_PLANE_OBSERVATION_OUTPUT_LIMIT",status=413)
    after=verify_declared_bytes(source_plan,cancel=cancel,progress=hash_progress("SOURCE_SHA_AFTER_NATIVE_PLANE"))
    result["byte_after"]=after
    if after["status"]!="VERIFIED_DECLARED_BYTES":return finish(after["status"],after["reason"])
    if any(before[k]!=after[k] for k in ("observed_root_identity","observed_file_identity")):
        return finish("STALE","SOURCE_IDENTITY_CHANGED_BETWEEN_STAGES")
    if _cancelled(cancel):return finish("CANCELLED","CANCEL_REQUESTED")
    validate_bytes(source_plan,before);validate_bytes(source_plan,after)
    digest=sha256(plane.array.tobytes(order="C")).hexdigest()
    result.update(native_array_state="HASH_REPORTED_NO_ARRAY_EXPORT",plane_metadata=metadata,
        plane_metadata_sha256=sha256(canonical(metadata).encode()).hexdigest(),array_sha256=digest)
    return finish("OBSERVED_NATIVE_PLANE",None)


def observe_declared_native_plane(plan,*,cancel=None,progress=None):
    """Legacy hash-only observation: no array is returned or exported."""
    result,_plane=_observe_declared_native_plane_with_array(plan,cancel=cancel,progress=progress)
    return result
