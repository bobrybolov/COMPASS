"""Hash-bound P01 unbound XML-channel read request/view, not normalized observations."""
from dataclasses import dataclass
import json
from .contracts import canonical,closed,identifier,require
from .records import sha
from .native_metadata_report_contract import NativeMetadataReportView
from .native_channel_xml_inventory import NativeChannelInventoryLimits,inventory_saved_native_xml_channels

@dataclass(frozen=True)
class NativeChannelXmlRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","namespace_id","source_fingerprint","environment_kind",
            "expected_manifest_sha256","expected_payload_sha256","expected_dictionary_sha256","limits"})
        require(value["schema_version"]=="native-unbound-channel-xml-request/1"
            and identifier(value["namespace_id"]) and isinstance(value["environment_kind"],str)
            and value["environment_kind"] in {"REAL","SYNTHETIC"}
            and all(sha(value[k]) for k in ("source_fingerprint","expected_manifest_sha256",
                                           "expected_payload_sha256","expected_dictionary_sha256")),
            "Exact unbound XML channel request/source/hash bindings required.")
        NativeChannelInventoryLimits.from_dict(value["limits"])
        body=canonical(value);require(len(body.encode())<=65536,"Channel inventory request exceeds HTTP capacity.",
                                     code="COMMAND_TOO_LARGE",status=413)
        return cls(body)

    def to_dict(self):return json.loads(self.data_json)

    def require_report(self,report,*,dictionary):
        value=self.to_dict();report=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
        source=report["payload"]["plan"]["source_plan"]
        require(value["namespace_id"]==source["namespace_id"]
            and value["source_fingerprint"]==source["source_fingerprint"]==dictionary.to_dict()["source_fingerprint"]
            and value["environment_kind"]==report["environment_kind"]
            and value["expected_manifest_sha256"]==report["manifest_sha256"]
            and value["expected_payload_sha256"]==report["payload_sha256"]
            and value["expected_dictionary_sha256"]==dictionary.to_dict()["dictionary_sha256"],
            "Saved report/dictionary differs from original XML channel request; no rebinding.",
            code="NATIVE_CHANNEL_XML_CONTEXT_MISMATCH",status=409)
        return self

@dataclass(frozen=True)
class NativeChannelXmlView:
    data_json: str

    @classmethod
    def from_dict(cls,value,*,request,report,dictionary):
        request=NativeChannelXmlRequest.from_dict(request.to_dict()).require_report(report,dictionary=dictionary)
        expected=inventory_saved_native_xml_channels(report,dictionary=dictionary,
            limits=NativeChannelInventoryLimits.from_dict(request.to_dict()["limits"])).to_dict()
        require(canonical(value)==canonical(expected),
            "Raw XML channel view differs from exact report/P01/limits or invents C/target/unit binding.",
            code="NATIVE_CHANNEL_XML_VIEW_MISMATCH")
        return cls(canonical(expected))

    def to_dict(self):return json.loads(self.data_json)
