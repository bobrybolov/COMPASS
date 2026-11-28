"""Exact original-report/P01 hash-bound raw metadata context request and view."""
from dataclasses import dataclass
import json
from .contracts import canonical,closed,identifier,require
from .records import sha
from .native_metadata_report_contract import NativeMetadataReportView
from .native_context_xml_inventory import NativeContextInventoryLimits,inventory_saved_native_xml_context

@dataclass(frozen=True)
class NativeContextXmlRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind",
                      "expected_manifest_sha256","expected_payload_sha256","expected_dictionary_sha256","limits"})
        require(value["schema_version"]=="native-unbound-context-xml-request/1"
                and identifier(value["namespace_id"]) and isinstance(value["environment_kind"],str)
                and value["environment_kind"] in {"REAL","SYNTHETIC"}
                and all(sha(value[k]) for k in ("source_fingerprint","expected_manifest_sha256",
                                               "expected_payload_sha256","expected_dictionary_sha256")),
                "Exact raw context request namespace/source/hash bindings required.")
        NativeContextInventoryLimits.from_dict(value["limits"])
        body=canonical(value)
        require(len(body.encode())<=65536,"Raw context request exceeds HTTP capacity.",
                code="COMMAND_TOO_LARGE",status=413)
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)

    def require_report(self,report,*,dictionary):
        value=NativeContextXmlRequest.from_dict(self.to_dict()).to_dict()
        saved=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        source=saved["payload"]["plan"]["source_plan"]
        require(value["namespace_id"]==source["namespace_id"]
                and value["source_fingerprint"]==source["source_fingerprint"]==dictionary.to_dict()["source_fingerprint"]
                and value["environment_kind"]==saved["environment_kind"]
                and value["expected_manifest_sha256"]==saved["manifest_sha256"]
                and value["expected_payload_sha256"]==saved["payload_sha256"]
                and value["expected_dictionary_sha256"]==dictionary.to_dict()["dictionary_sha256"],
                "Saved report/dictionary differs from original context request; no rebinding.",
                code="NATIVE_CONTEXT_XML_CONTEXT_MISMATCH",status=409)
        return self

@dataclass(frozen=True)
class NativeContextXmlView:
    data_json: str

    @classmethod
    def from_dict(cls,value,*,request,report,dictionary):
        request=NativeContextXmlRequest.from_dict(request.to_dict()).require_report(report,dictionary=dictionary)
        expected=inventory_saved_native_xml_context(report,dictionary=dictionary,
            limits=NativeContextInventoryLimits.from_dict(request.to_dict()["limits"])).to_dict()
        require(canonical(value)==canonical(expected),
                "Raw context view differs from exact report/P01/limits or invents scene/objective/unit bindings.",
                code="NATIVE_CONTEXT_XML_VIEW_MISMATCH")
        return cls(canonical(expected))

    def to_dict(self):return json.loads(self.data_json)
