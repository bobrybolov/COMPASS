"""Immutable saved-header support consumer; no IO or worker admission."""
from dataclasses import dataclass
import json

from .contracts import canonical, require
from .native_plane_operation import NativePlaneObservationPlan
from .native_plane_recorded_support import recorded_native_plane_support
from .native_plane_recorded_support_api import RecordedNativePlaneSupportRequest


@dataclass(frozen=True)
class RecordedNativePlaneSupportView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, request, metadata_report,
                  metadata_artifact_status, metadata_job_spec):
        """Require independent original producer inputs; never trust response claims."""
        require(isinstance(request, RecordedNativePlaneSupportRequest),
                "Original recorded support request required.")
        request = RecordedNativePlaneSupportRequest.from_dict(request.to_dict())
        from .native_metadata_report_contract import NativeMetadataReportView
        report = NativeMetadataReportView.from_dict(metadata_report)
        request.require_report(report)
        options = request.to_dict()
        expected = recorded_native_plane_support(
            plane_plan=NativePlaneObservationPlan.from_dict(options["plane_plan"]),
            metadata_report=report.to_dict(), metadata_artifact_status=metadata_artifact_status,
            metadata_job_spec=metadata_job_spec, max_output_bytes=options["max_output_bytes"])
        require(isinstance(value, dict) and canonical(value) == canonical(expected),
                "Recorded support response differs from original request and independent producer.",
                code="NATIVE_PLANE_RECORDED_SUPPORT_RESPONSE_MISMATCH", status=409)
        return cls(canonical(expected))

    def to_dict(self):
        return json.loads(self.data_json)
