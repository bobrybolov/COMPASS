"""Closed request and registered saved-report read for recorded plane support.

The RPC may inspect accepted JSON reports and original JobSpecs only. It never
submits a job, changes a command, revalidates raw bytes or grants native IO.
"""
from dataclasses import dataclass
import json

from .contracts import canonical, closed, identifier, require
from .records import sha
from .native_plane_operation import NativePlaneObservationPlan
from .native_metadata_report_contract import NativeMetadataReportView
from .artifact_report import read_artifact_report
from .native_plane_recorded_support import recorded_native_plane_support

MAX_RPC_OUTPUT_BYTES = 2 * 1024 * 1024 - 4096


@dataclass(frozen=True)
class RecordedNativePlaneSupportRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
                       "expected_manifest_sha256", "expected_payload_sha256", "plane_plan",
                       "max_output_bytes"})
        require(value["schema_version"] == "recorded-native-plane-support-request/1"
                and identifier(value["namespace_id"]) and len(value["namespace_id"]) <= 256
                and isinstance(value["environment_kind"], str)
                and value["environment_kind"] in {"REAL", "SYNTHETIC"}
                and all(sha(value[key]) for key in ("source_fingerprint", "expected_manifest_sha256",
                                                    "expected_payload_sha256")),
                "Exact recorded support namespace, source and report identities required.")
        plan = NativePlaneObservationPlan.from_dict(value["plane_plan"])
        source = plan.source_plan.to_dict()
        require(source["namespace_id"] == value["namespace_id"]
                and source["source_fingerprint"] == value["source_fingerprint"]
                and source["source_record"]["environment_kind"] == value["environment_kind"],
                "Original plane plan differs from request context.",
                code="NATIVE_PLANE_RECORDED_SUPPORT_CONTEXT_MISMATCH", status=409)
        require(type(value["max_output_bytes"]) is int
                and 1 <= value["max_output_bytes"] <= MAX_RPC_OUTPUT_BYTES,
                "Explicit bounded complete support response capacity required.")
        body = canonical(value | dict(plane_plan=plan.to_dict()))
        require(len(body.encode()) <= 65536, "Recorded support request exceeds HTTP capacity.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_report(self, report):
        value = self.to_dict()
        report = NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        source = report["payload"]["plan"]["source_plan"]
        require(source["namespace_id"] == value["namespace_id"]
                and source["source_fingerprint"] == value["source_fingerprint"]
                and report["environment_kind"] == value["environment_kind"]
                and report["manifest_sha256"] == value["expected_manifest_sha256"]
                and report["payload_sha256"] == value["expected_payload_sha256"],
                "Saved metadata differs from the original support request; no rebinding.",
                code="NATIVE_PLANE_RECORDED_SUPPORT_CONTEXT_MISMATCH", status=409)
        return self


def read_registered_native_plane_support(*, profile, registry, artifacts, jobs,
                                         artifact_id, request):
    request = RecordedNativePlaneSupportRequest.from_dict(request.to_dict())
    value = request.to_dict()
    require(value["namespace_id"] == profile.project_id
            and value["source_fingerprint"] == profile.source_fingerprint
            and value["environment_kind"] == registry.environment_kind,
            "Recorded support request belongs to another server source/workspace.",
            code="NATIVE_PLANE_RECORDED_SUPPORT_CONTEXT_MISMATCH", status=409)
    report = NativeMetadataReportView.from_dict(read_artifact_report(artifacts, artifact_id))
    request.require_report(report)
    parent = artifacts.get(artifact_id)
    require(identifier(parent["job_id"]), "Original owned metadata job is unavailable.",
            code="NATIVE_PLANE_RECORDED_METADATA_BINDING_MISMATCH", status=409)
    original_job = jobs.spec(parent["job_id"])
    return recorded_native_plane_support(
        plane_plan=NativePlaneObservationPlan.from_dict(value["plane_plan"]),
        metadata_report=report.to_dict(), metadata_artifact_status=parent,
        metadata_job_spec=original_job, max_output_bytes=value["max_output_bytes"])
