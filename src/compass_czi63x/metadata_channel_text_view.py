"""Closed saved-report channel XML text RPC; no native IO or channel-role inference."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, require
from .metadata_scalar_view import NativeScalarRequest
from .metadata_scalar_extraction import XmlExtractionLimits
from .metadata_channel_text import extract_channel_xml_text


@dataclass(frozen=True)
class NativeChannelTextRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
            "expected_manifest_sha256","expected_payload_sha256","expected_dictionary_sha256",
            "limits","max_channels"})
        require(value["schema_version"] == "native-channel-xml-text-request/1",
                "Explicit channel XML text request revision required.")
        require(type(value["max_channels"]) is int and 1 <= value["max_channels"] <= 4096,
                "Explicit bounded complete channel collection capacity required.")
        base = {key:item for key,item in value.items() if key != "max_channels"}
        base["schema_version"] = "native-global-scalar-request/1"
        NativeScalarRequest.from_dict(base)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Channel XML request exceeds HTTP capacity.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    def require_report(self, report, *, dictionary):
        value = self.to_dict()
        base = {key:item for key,item in value.items() if key != "max_channels"}
        base["schema_version"] = "native-global-scalar-request/1"
        NativeScalarRequest.from_dict(base).require_report(report,dictionary=dictionary)
        return self


@dataclass(frozen=True)
class NativeChannelTextView:
    data_json: str

    @classmethod
    def from_dict(cls,value,*,request,report,dictionary):
        require(isinstance(request,NativeChannelTextRequest),"Original channel XML request required.")
        request = NativeChannelTextRequest.from_dict(request.to_dict())
        request.require_report(report,dictionary=dictionary)
        options = request.to_dict()
        expected = extract_channel_xml_text(report,dictionary=dictionary,
            limits=XmlExtractionLimits.from_dict(options["limits"]),
            max_channels=options["max_channels"]).to_dict()
        require(isinstance(value,dict) and canonical(value)==canonical(expected),
                "Channel XML view differs from exact original report/dictionary/limits.",
                code="METADATA_CHANNEL_TEXT_VIEW_MISMATCH",status=409)
        return cls(canonical(expected))

    def to_dict(self):
        return json.loads(self.data_json)
