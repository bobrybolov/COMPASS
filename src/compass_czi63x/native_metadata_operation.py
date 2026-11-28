"""Immutable declared source + pinned native metadata, never worker admission.

Call only inside a separately admitted process with explicit native allocation,
CPU and wall-clock bounds. The operation cannot interrupt a blocked native call.
Source registry freshness must be rechecked by the controller before acceptance.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require
from .records import sha
from .native_metadata import (NativeMetadataLimits, capture_native_metadata,
                              _reader_binding, READER_VERSION, READER_CODE_SHA256,
                              SELECTOR_AXES)
from .source_byte_binding import DeclaredBytePlan, require_current_byte_plan, verify_declared_bytes
from .source_scan import _cancelled, _progress
from .verified_native_source import verified_native_source

OPERATION = "capture-declared-source-native-metadata/1"
PLAN_SCHEMA = "declared-native-metadata-plan/1"
GENERATION_PLAN_SCHEMA = "declared-native-metadata-plan/2"
PLAN_BYTE_LIMIT = 32768
ENVELOPE_BYTE_LIMIT = 65536


from .native_metadata_contract import validate_reader_identity as _reader_identity


@dataclass(frozen=True)
class NativeMetadataPlan:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        require(isinstance(value,dict),"Native metadata plan object required.")
        schema=value.get("schema_version")
        require(schema in (PLAN_SCHEMA,GENERATION_PLAN_SCHEMA),"Unknown native metadata plan version.")
        keys={"schema_version","operation","source_plan","reader_identity","selector","output_limits"}
        if schema==GENERATION_PLAN_SCHEMA:
            keys.add("execution_generation")
        closed(value,keys)
        if schema==GENERATION_PLAN_SCHEMA:
            require(identifier(value["execution_generation"]) and len(value["execution_generation"])<=128,
                    "Explicit bounded execution generation required; no implicit retry generation.")
        require(value["operation"]==OPERATION,"Exact native metadata operation required.")
        source_plan = DeclaredBytePlan.from_dict(value["source_plan"])
        identity = _reader_identity(value["reader_identity"])
        selector = value["selector"]
        require(isinstance(selector, dict) and all(k in SELECTOR_AXES and type(v) is int
                for k, v in selector.items()), "Explicit native metadata selectors required.")
        limits = NativeMetadataLimits.from_dict(value["output_limits"])
        body = canonical(value | {"source_plan": source_plan.to_dict(),
                                  "reader_identity": identity,
                                  "output_limits": limits.to_dict()})
        require(len(body.encode()) <= PLAN_BYTE_LIMIT, "Native metadata plan exceeds IPC bound.")
        return cls(body)

    @classmethod
    def create(cls, source_plan, *, reader_identity, selector, output_limits,execution_generation=None):
        value=dict(schema_version=PLAN_SCHEMA,operation=OPERATION,source_plan=source_plan.to_dict(),
                   reader_identity=reader_identity,selector=selector,output_limits=output_limits.to_dict())
        if execution_generation is not None:
            value.update(schema_version=GENERATION_PLAN_SCHEMA,execution_generation=execution_generation)
        return cls.from_dict(value)

    @property
    def plan_sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    @property
    def source_plan(self):
        return DeclaredBytePlan.from_dict(self.to_dict()["source_plan"])

    def to_dict(self):
        return json.loads(self.data_json)


def require_current_native_metadata_plan(plan, inventory, *, namespace_id,
                                         source_fingerprint, registry_revision):
    """Metadata-only acceptance fence; grants no IO or transaction by itself."""
    plan = NativeMetadataPlan.from_dict(plan.to_dict())
    require_current_byte_plan(plan.source_plan, inventory, namespace_id=namespace_id,
        source_fingerprint=source_fingerprint, registry_revision=registry_revision)
    return plan


def capture_declared_native_metadata(plan, *, cancel=None, progress=None):
    """Verify bytes before/after exact metadata capture; no DB or image arrays."""
    plan = NativeMetadataPlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    source_plan = plan.source_plan
    source = source_plan.to_dict()
    record = source["source_record"]
    result = dict(schema_version="declared-native-metadata-result/1", operation=OPERATION,
        plan_sha256=plan.plan_sha256, source_plan_sha256=source_plan.plan_sha256,
        namespace_id=source["namespace_id"], project_id=source["project_id"],
        source_fingerprint=source["source_fingerprint"],
        registry_revision=source["registry_revision"],
        source_manifest_revision=source["source_manifest_revision"],
        source_revision_id=record["id"], environment_kind=record["environment_kind"],
        status="NOT_RUN", reason=None, byte_before=None, byte_after=None,
        native_capture_state="NOT_RUN", metadata_capture=None, metadata_capture_sha256=None,
        raw_mutation="NOT_PERFORMED", source_registration="NOT_PERFORMED",
        metadata_dictionary_extraction="NOT_RUN", pixel_read="NOT_RUN",
        scientific_execution="NOT_RUN", application_worker_admission="NOT_IMPLEMENTED",
        native_allocation_bound="EXTERNAL_ADMITTED_PROCESS_REQUIRED",
        freshness="CONTROLLER_CURRENT_PLAN_RECHECK_REQUIRED")

    def finish(status, reason):
        result.update(status=status, reason=reason)
        return result

    def hash_progress(phase):
        if progress is None:
            return None
        return lambda event: _progress(progress, event | {"operation_stage": phase})

    before = verify_declared_bytes(source_plan, cancel=cancel,
                                   progress=hash_progress("SOURCE_SHA_BEFORE_NATIVE"))
    result["byte_before"] = before
    if before["status"] != "VERIFIED_DECLARED_BYTES":
        return finish(before["status"], before["reason"])
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    _, actual_identity = _reader_binding()
    require(actual_identity == value["reader_identity"],
            "Installed native reader differs from the immutable metadata plan.",
            code="NATIVE_METADATA_READER_IDENTITY_MISMATCH", status=409,
            category="MODEL_IDENTITY", stage="NATIVE_READER_BINDING",
            expected_dependencies={"native_extension_sha256": value["reader_identity"]["native_extension_sha256"]},
            actual_dependencies={"native_extension_sha256": actual_identity.get("native_extension_sha256")})
    _progress(progress, {"stage": "NATIVE_METADATA_INDEX", "bytes_read": None,
                         "total_bytes": None, "operation_stage": "NATIVE_METADATA_INDEX"})
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    row = dict(relative_path=record["relative_path"], kind="FILE", eligibility="ELIGIBLE",
               reason="DECLARED_NATIVE_METADATA", identity=before["observed_file_identity"])
    with verified_native_source(source["root"], row,
            expected_root=before["observed_root_identity"],
            max_file_bytes=source["max_file_bytes"], buffer_bytes=source["chunk_bytes"]) as handle:
        captured = capture_native_metadata(handle,
            limits=NativeMetadataLimits.from_dict(value["output_limits"]),
            selector=value["selector"], environment_kind=record["environment_kind"])
    result["native_capture_state"] = "CAPTURED_DISCARDED"
    require(captured["reader_identity"] == value["reader_identity"],
            "Native reader changed during capture; output cannot be accepted.",
            code="NATIVE_METADATA_READER_IDENTITY_MISMATCH", status=409,
            category="MODEL_IDENTITY", stage="NATIVE_METADATA_INDEX")
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    after = verify_declared_bytes(source_plan, cancel=cancel,
                                  progress=hash_progress("SOURCE_SHA_AFTER_NATIVE"))
    result["byte_after"] = after
    if after["status"] != "VERIFIED_DECLARED_BYTES":
        return finish(after["status"], after["reason"])
    if (before["observed_root_identity"] != after["observed_root_identity"]
            or before["observed_file_identity"] != after["observed_file_identity"]):
        return finish("STALE", "SOURCE_IDENTITY_CHANGED_BETWEEN_STAGES")
    if _cancelled(cancel):
        return finish("CANCELLED", "CANCEL_REQUESTED")
    result.update(status="CAPTURED_NATIVE_METADATA", native_capture_state="CAPTURED_RETURNED",
                  metadata_capture=captured,
                  metadata_capture_sha256=sha256(canonical(captured).encode()).hexdigest())
    require(len(canonical(result).encode()) <= value["output_limits"]["max_output_bytes"] + ENVELOPE_BYTE_LIMIT,
            "Metadata result exceeds its capture and envelope output budget.",
            code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    return validate_native_metadata_success(plan, result)


def validate_native_metadata_success(plan, result):
    """Pure validator for future staged outputs; no current-source/stat grant."""
    from .native_metadata_contract import NativeMetadataCapture
    from .byte_io_profile import validate_success as validate_bytes
    plan = NativeMetadataPlan.from_dict(plan.to_dict())
    value, source = plan.to_dict(), plan.source_plan.to_dict()
    closed(result, {"schema_version", "operation", "plan_sha256", "source_plan_sha256",
                    "namespace_id", "project_id", "source_fingerprint", "registry_revision",
                    "source_manifest_revision", "source_revision_id", "environment_kind",
                    "status", "reason", "byte_before", "byte_after", "native_capture_state",
                    "metadata_capture", "metadata_capture_sha256", "raw_mutation",
                    "source_registration", "metadata_dictionary_extraction", "pixel_read",
                    "scientific_execution", "application_worker_admission", "native_allocation_bound",
                    "freshness"})
    require(result["schema_version"] == "declared-native-metadata-result/1"
            and result["operation"] == OPERATION and result["plan_sha256"] == plan.plan_sha256
            and result["source_plan_sha256"] == plan.source_plan.plan_sha256
            and all(result[k] == source[k] for k in ("namespace_id", "project_id", "source_fingerprint",
                "registry_revision", "source_manifest_revision"))
            and result["source_revision_id"] == source["source_record"]["id"]
            and result["environment_kind"] == source["source_record"]["environment_kind"]
            and result["status"] == "CAPTURED_NATIVE_METADATA" and result["reason"] is None
            and result["native_capture_state"] == "CAPTURED_RETURNED"
            and result["raw_mutation"] == result["source_registration"] == "NOT_PERFORMED"
            and all(result[k] == "NOT_RUN" for k in ("metadata_dictionary_extraction", "pixel_read",
                                                    "scientific_execution"))
            and result["application_worker_admission"] == "NOT_IMPLEMENTED"
            and result["native_allocation_bound"] == "EXTERNAL_ADMITTED_PROCESS_REQUIRED"
            and result["freshness"] == "CONTROLLER_CURRENT_PLAN_RECHECK_REQUIRED",
            "Native metadata output does not match its exact unqualified scope.",
            code="NATIVE_METADATA_RESULT_MISMATCH")
    for key in ("byte_before", "byte_after"):
        validate_bytes(plan.source_plan, result[key])
    require(all(result["byte_before"][key] == result["byte_after"][key]
                for key in ("observed_root_identity", "observed_file_identity")),
            "Physical source identity changed between native stages.",
            code="NATIVE_METADATA_RESULT_MISMATCH")
    capture = NativeMetadataCapture.from_dict(result["metadata_capture"]).require_binding(
        reader_identity=value["reader_identity"], selector=value["selector"],
        output_limits=value["output_limits"], environment_kind=result["environment_kind"])
    require(capture.capture_sha256 == result["metadata_capture_sha256"],
            "Native capture hash mismatch.", code="NATIVE_METADATA_RESULT_MISMATCH")
    require(len(canonical(result).encode()) <= value["output_limits"]["max_output_bytes"] + ENVELOPE_BYTE_LIMIT,
            "Native metadata envelope output limit exceeded.", code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    return result
