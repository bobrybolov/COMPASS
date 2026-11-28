"""Original-bound observation of a cached byte-mirror location; never import/byte/format admission."""
from dataclasses import dataclass
import json
from pathlib import Path
import stat
from .contracts import canonical,closed,identifier,integer,require
from .records import sha
from .queue_contract import hash_value
from .input_copy_profile import InputCopyTask,report_spec
from .input_copy_report_contract import InputCopyReportView

FLAGS=dict(observation_scope="CACHED_FILE_STAT_ONLY",cache_content_freshness="NOT_REVALIDATED",
    original_source_freshness="NOT_REVALIDATED",expected_content_hash_origin="ACCEPTED_COPY_REPORT",
    copy_execution="NOT_RUN",source_registration="NOT_PERFORMED",import_admission="NOT_GRANTED",
    native_format_validation="NOT_RUN",scientific_execution="NOT_RUN",physical_geometry="NOT_QUALIFIED",
    channel_role_mapping="NOT_RESOLVED",biological_assignment="ORIGINAL_PLAN_NOT_VERIFIED_BY_LOCATION",
    source_array_access="NOT_GRANTED",mask_array_access="NOT_GRANTED",
    location_binding="PATH_DEVICE_INODE_STAT_OBSERVATION_ONLY")


@dataclass(frozen=True)
class InputCopyLocationRequest:
    data_json:str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind","biological_project_id",
            "artifact_id","expected_workspace_revision","expected_spec_sha256","expected_manifest_sha256",
            "expected_content_sha256","expected_task_sha256","expected_plan_sha256"})
        require(value["schema_version"]=="input-copy-location-request/1"
            and all(identifier(value[k]) for k in ("namespace_id","biological_project_id","artifact_id"))
            and isinstance(value["environment_kind"],str) and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(sha(value[k]) for k in ("source_fingerprint","expected_workspace_revision","expected_spec_sha256",
                "expected_manifest_sha256","expected_content_sha256","expected_task_sha256","expected_plan_sha256")),
            "Independent copy report/task/plan/recipient identities required.")
        body=canonical(value);require(len(body.encode())<=8192,"Bounded copy-location request required.")
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)
    @property
    def sha256(self):return hash_value(self.to_dict())

    def require_report(self,report):
        report=InputCopyReportView.from_dict(report.to_dict());v=report.to_dict();r=self.to_dict()
        task=InputCopyTask.from_dict(v["payload"]["task"]);plan=task.plan.to_dict()
        require(r["namespace_id"]==plan["namespace_id"] and r["source_fingerprint"]==plan["source_fingerprint"]
            and r["environment_kind"]==plan["environment_kind"] and r["biological_project_id"]==plan["biological_project_id"]
            and r["artifact_id"]==v["artifact_id"] and r["expected_spec_sha256"]==hash_value(report_spec(task))
            and r["expected_manifest_sha256"]==v["manifest_sha256"] and r["expected_content_sha256"]==v["content_sha256"]
            and r["expected_task_sha256"]==task.sha256 and r["expected_plan_sha256"]==task.plan.sha256,
            "Copy location differs from independent original report/task/plan.",code="INPUT_COPY_LOCATION_MISMATCH",status=409)
        return self


@dataclass(frozen=True)
class InputCopyLocation:
    data_json:str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","state","request","request_sha256","copy_report","location",
            "expected_content_sha256"}|set(FLAGS))
        require(value["schema_version"]=="input-copy-location/1" and value["state"]=="OBSERVED_CACHED_FILE_METADATA"
            and all(value[k]==v for k,v in FLAGS.items()),
            "Location metadata cannot grant current byte/format/import/biological/scientific validation.")
        request=InputCopyLocationRequest.from_dict(value["request"])
        report=InputCopyReportView.from_dict(value["copy_report"]);request.require_report(report)
        task=InputCopyTask.from_dict(report.to_dict()["payload"]["task"]);plan=task.plan.to_dict()
        receipt=report.to_dict()["payload"]["result"]["complete_receipt"];entry=receipt["file"]
        loc=value["location"]
        closed(loc,{"filesystem","mount_read_only","root_identity","directory_relative_path","relative_path",
            "absolute_path","file_identity","uid","mode","nlink"})
        directory="complete/"+task.plan.sha256
        relative=directory+"/"+entry["path"]
        closed(loc["root_identity"],{"device","inode"})
        closed(loc["file_identity"],{"device","inode","size_bytes","mtime_ns","ctime_ns"})
        f=loc["file_identity"]
        require(loc["filesystem"] in {"ext4","xfs","btrfs"} and type(loc["mount_read_only"]) is bool
            and loc["root_identity"]==plan["destination_root_identity"]
            and loc["directory_relative_path"]==directory and loc["relative_path"]==relative
            and loc["absolute_path"]==str(Path(plan["destination_root"])/relative)
            and all(integer(f[k]) for k in ("device","inode","size_bytes"))
            and all(type(f[k]) is int for k in ("mtime_ns","ctime_ns"))
            and f["device"]==loc["root_identity"]["device"] and f["size_bytes"]==entry["size_bytes"]
            and integer(loc["uid"]) and type(loc["mode"]) is int and loc["mode"]==stat.S_IRUSR
            and type(loc["nlink"]) is int and loc["nlink"]==1
            and value["expected_content_sha256"]==entry["sha256"] and value["request_sha256"]==request.sha256,
            "Cached location metadata differs from exact copied file/root identity.",
            code="INPUT_COPY_LOCATION_MISMATCH",status=409)
        raw=canonical(value);require(len(raw.encode())<=196608,"Bounded complete copy location required.")
        return cls(raw)

    def to_dict(self):return json.loads(self.data_json)

    @property
    def sha256(self):return hash_value(self.to_dict())

    def require_original(self,request,task):
        value=self.from_dict(self.to_dict()).to_dict()
        request=InputCopyLocationRequest.from_dict(request.to_dict())
        task=InputCopyTask.from_dict(task.to_dict())
        require(value["request"]==request.to_dict() and value["copy_report"]["payload"]["task"]==task.to_dict(),
            "Location differs from caller's independent original request/task; no rebinding.",
            code="INPUT_COPY_LOCATION_MISMATCH",status=409)
        return self
