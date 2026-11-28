"""Hash-bound saved native index census request/view; no source, job or IO grant."""
from dataclasses import dataclass
import json
from .contracts import canonical,closed,identifier,require
from .records import sha
from .native_metadata_report_contract import NativeMetadataReportView
from .native_index_census import census_saved_native_index,NativeIndexCensusLimits

@dataclass(frozen=True)
class NativeIndexCensusRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind",
                      "expected_manifest_sha256","expected_payload_sha256","limits"})
        require(value["schema_version"]=="native-index-census-request/1"
                and identifier(value["namespace_id"]) and isinstance(value["environment_kind"],str)
                and value["environment_kind"] in {"REAL","SYNTHETIC"}
                and all(sha(value[k]) for k in ("source_fingerprint","expected_manifest_sha256","expected_payload_sha256")),
                "Exact saved-index request namespace/source/hash bindings required.")
        NativeIndexCensusLimits.from_dict(value["limits"])
        body=canonical(value)
        require(len(body.encode())<=65536,"Native index request exceeds HTTP capacity.",code="COMMAND_TOO_LARGE",status=413)
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)

    def require_report(self,report):
        value=self.to_dict();data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        source=data["payload"]["plan"]["source_plan"]
        require(value["namespace_id"]==source["namespace_id"]
                and value["source_fingerprint"]==source["source_fingerprint"]
                and value["environment_kind"]==data["environment_kind"]
                and value["expected_manifest_sha256"]==data["manifest_sha256"]
                and value["expected_payload_sha256"]==data["payload_sha256"],
                "Saved report differs from original census request; no rebinding.",
                code="NATIVE_INDEX_CENSUS_CONTEXT_MISMATCH",status=409)
        return self

@dataclass(frozen=True)
class NativeIndexCensusView:
    data_json: str

    @classmethod
    def from_dict(cls,value,*,request,report):
        request=NativeIndexCensusRequest.from_dict(request.to_dict()).require_report(report)
        expected=census_saved_native_index(report,limits=NativeIndexCensusLimits.from_dict(request.to_dict()["limits"])).to_dict()
        require(canonical(value)==canonical(expected),"Native index census differs from original report/selector/limits.",
                code="NATIVE_INDEX_CENSUS_VIEW_MISMATCH")
        return cls(canonical(expected))

    def to_dict(self):return json.loads(self.data_json)
