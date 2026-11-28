"""Hash-bound raw subblock field page request; no scene/physical normalization."""
from dataclasses import dataclass
import json
from .contracts import canonical,closed,identifier,require
from .records import sha
from .metadata_scalar_extraction import XmlExtractionLimits
from .native_metadata_report_contract import NativeMetadataReportView
from .native_subblock_fields import read_saved_native_subblock_fields,validate_subblock_page_options

@dataclass(frozen=True)
class NativeSubblockFieldsRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind",
            "expected_manifest_sha256","expected_payload_sha256","expected_dictionary_sha256",
            "start_record_index","limit","max_field_occurrences","xml_limits"})
        require(value["schema_version"]=="native-raw-subblock-fields-request/1"
            and identifier(value["namespace_id"]) and isinstance(value["environment_kind"],str)
            and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(sha(value[k]) for k in ("source_fingerprint","expected_manifest_sha256",
                                           "expected_payload_sha256","expected_dictionary_sha256")),
            "Exact saved subblock request namespace/source/hash bindings required.")
        XmlExtractionLimits.from_dict(value["xml_limits"])
        validate_subblock_page_options(value["start_record_index"],value["limit"],value["max_field_occurrences"])
        body=canonical(value);require(len(body.encode())<=65536,"Raw subblock request exceeds HTTP capacity.",
                                     code="COMMAND_TOO_LARGE",status=413)
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)

    def require_report(self,report,*,dictionary):
        value=self.to_dict();data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        source=data["payload"]["plan"]["source_plan"]
        require(value["namespace_id"]==source["namespace_id"]
            and value["source_fingerprint"]==source["source_fingerprint"]==dictionary.to_dict()["source_fingerprint"]
            and value["environment_kind"]==data["environment_kind"]
            and value["expected_manifest_sha256"]==data["manifest_sha256"]
            and value["expected_payload_sha256"]==data["payload_sha256"]
            and value["expected_dictionary_sha256"]==dictionary.to_dict()["dictionary_sha256"],
            "Saved report/dictionary differs from original subblock request; no rebinding.",
            code="NATIVE_SUBBLOCK_CONTEXT_MISMATCH",status=409)
        return self

@dataclass(frozen=True)
class NativeSubblockFieldsView:
    data_json: str

    @classmethod
    def from_dict(cls,value,*,request,report,dictionary):
        request=NativeSubblockFieldsRequest.from_dict(request.to_dict()).require_report(report,dictionary=dictionary)
        options=request.to_dict()
        expected=read_saved_native_subblock_fields(report,dictionary=dictionary,
            xml_limits=XmlExtractionLimits.from_dict(options["xml_limits"]),
            start_record_index=options["start_record_index"],limit=options["limit"],
            max_field_occurrences=options["max_field_occurrences"]).to_dict()
        require(canonical(value)==canonical(expected),"Raw subblock response differs from original report/P01/page/limits.",
                code="NATIVE_SUBBLOCK_VIEW_MISMATCH")
        return cls(canonical(expected))

    def to_dict(self):return json.loads(self.data_json)
