"""Independent P01.1 geometry-metadata request/view; no geometry or IO grant."""
from dataclasses import dataclass
import json

from .contracts import canonical, closed, identifier, require
from .records import sha
from .queue_contract import JobSpec
from .artifact_storage_contract import ArtifactStorageStatus
from .native_metadata_operation import NativeMetadataPlan
from .native_metadata_profile import report_spec, task_spec
from .metadata_scalar_extraction import XmlExtractionLimits
from .native_metadata_report_contract import NativeMetadataReportView
from .native_geometry_metadata import project_native_geometry_metadata, _capacity
from .native_metadata_admission import SCOPE, WORKER_PROFILE, RUNTIME_PROFILE
from .queue_contract import hash_value

@dataclass(frozen=True)
class NativeGeometryMetadataRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
            "expected_workspace_revision","expected_parent","expected_payload_sha256",
            "expected_dictionary_sha256","original_native_plan","original_job_spec",
            "limits","max_output_bytes"})
        require(value["schema_version"]=="native-geometry-metadata-request/1"
            and identifier(value["namespace_id"])
            and isinstance(value["environment_kind"],str)
            and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(sha(value[k]) for k in ("source_fingerprint","expected_workspace_revision",
                "expected_payload_sha256","expected_dictionary_sha256")),
            "Exact native geometry-metadata request bindings required.")
        parent=ArtifactStorageStatus.from_dict(value["expected_parent"]).to_dict()
        plan=NativeMetadataPlan.from_dict(value["original_native_plan"])
        job=JobSpec.from_dict(value["original_job_spec"]).to_dict()
        source=plan.source_plan.to_dict()
        require(parent["state"]=="COMMITTED" and parent["reason_code"] is None
            and parent["descriptor"] is not None and parent["spec"]==report_spec(plan),
            "Independent exact COMMITTED native metadata parent required.",
            code="GEOMETRY_METADATA_PARENT_REQUIRED",status=409)
        require(source["namespace_id"]==value["namespace_id"]==job["namespace_id"]
            and source["source_fingerprint"]==value["source_fingerprint"]==job["source_fingerprint"]
            and source["source_record"]["environment_kind"]==value["environment_kind"]==job["environment_kind"]
            and job["id"]==parent["job_id"]
            and job["task_spec"]==task_spec(plan)
            and job["expected_artifacts"]==[parent["spec"]] and not job["expected_child_ids"]
            and job["scope"]==SCOPE and job["worker_profile_id"]==WORKER_PROFILE
            and job["runtime_profile_id"]==RUNTIME_PROFILE,
            "Independent original producer/plan differs from the selected metadata parent.",
            code="GEOMETRY_METADATA_ORIGINALS_MISMATCH",status=409)
        XmlExtractionLimits.from_dict(value["limits"])
        _capacity(value["max_output_bytes"])
        body=canonical(value)
        require(len(body.encode())<=65536,"Geometry metadata request exceeds full HTTP bound.",
            code="COMMAND_TOO_LARGE",status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_report(self, report, *, dictionary):
        report=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        value=self.to_dict()
        parent=value["expected_parent"]
        require(report["artifact_id"]==parent["spec"]["metadata"]["id"]
            and report["manifest_sha256"]==parent["manifest_sha256"]
            and report["content_sha256"]==parent["descriptor"]["artifact"]["content_sha256"]
            and report["task_spec_sha256"]==parent["spec"]["task_spec_sha256"]
            and report["payload_sha256"]==value["expected_payload_sha256"]
            and report["payload"]["plan"]==value["original_native_plan"]
            and report["environment_kind"]==value["environment_kind"]
            and dictionary.to_dict()["dictionary_sha256"]==value["expected_dictionary_sha256"]
            and dictionary.to_dict()["source_fingerprint"]==value["source_fingerprint"],
            "Saved metadata report/dictionary differs from independent request.",
            code="GEOMETRY_METADATA_INPUT_BINDING_MISMATCH",status=409)
        return self

@dataclass(frozen=True)
class NativeGeometryMetadataView:
    data_json: str

    @classmethod
    def create(cls, *, request, report, dictionary):
        request=NativeGeometryMetadataRequest.from_dict(request.to_dict())
        request.require_report(report,dictionary=dictionary)
        options=request.to_dict()
        evidence=project_native_geometry_metadata(report,dictionary=dictionary,
            limits=XmlExtractionLimits.from_dict(options["limits"]),
            max_output_bytes=options["max_output_bytes"])
        value=dict(schema_version="native-geometry-metadata-view/1",
            workspace_revision=options["expected_workspace_revision"],
            request_sha256=hash_value(options),evidence=evidence.to_dict())
        body=canonical(value)
        require(len(body.encode())<=options["max_output_bytes"],
            "Full geometry metadata view exceeds explicit capacity.",
            code="GEOMETRY_METADATA_OUTPUT_LIMIT",status=413)
        return cls(body)

    @classmethod
    def from_dict(cls, value, *, request, report, dictionary):
        request=NativeGeometryMetadataRequest.from_dict(request.to_dict())
        options=request.to_dict()
        require(isinstance(value,dict),"Geometry metadata view object required.")
        body=canonical(value)
        require(len(body.encode())<=options["max_output_bytes"],
            "Full geometry metadata view exceeds explicit capacity.",
            code="GEOMETRY_METADATA_OUTPUT_LIMIT",status=413)
        expected=cls.create(request=request,report=report,dictionary=dictionary)
        require(body==expected.data_json,
            "Geometry metadata view differs from independent workspace/request/report.",
            code="GEOMETRY_METADATA_VIEW_MISMATCH",status=409)
        return expected

    def to_dict(self):
        return json.loads(self.data_json)
