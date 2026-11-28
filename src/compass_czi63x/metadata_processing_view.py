"""Closed saved-report processing XML request/view; no processing inference or native IO."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, require
from .metadata_scalar_view import NativeScalarRequest
from .metadata_scalar_extraction import XmlExtractionLimits
from .metadata_processing_xml import extract_processing_xml

MAX_RPC_OUTPUT_BYTES = 2 * 1024 * 1024 - 4096


@dataclass(frozen=True)
class NativeProcessingXmlRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "expected_manifest_sha256", "expected_payload_sha256", "expected_dictionary_sha256",
            "limits", "max_channels", "max_processing_sections"})
        require(value["schema_version"] == "native-processing-xml-request/1",
                "Explicit processing XML request revision required.")
        require(all(type(value[key]) is int and 1 <= value[key] <= 4096
                    for key in ("max_channels", "max_processing_sections")),
                "Explicit complete processing/channel collection capacities required.")
        base = cls._base(value)
        NativeScalarRequest.from_dict(base)
        require(len(value["namespace_id"]) <= 256
                and value["limits"]["max_output_bytes"] <= MAX_RPC_OUTPUT_BYTES,
                "Explicit processing response capacity must fit the complete HTTP envelope.")
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Processing XML request exceeds HTTP capacity.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    @staticmethod
    def _base(value):
        base = {key:item for key,item in value.items()
                if key not in {"max_channels", "max_processing_sections"}}
        base["schema_version"] = "native-global-scalar-request/1"
        return base

    def to_dict(self):
        return json.loads(self.data_json)

    def require_report(self, report, *, dictionary):
        NativeScalarRequest.from_dict(self._base(self.to_dict())).require_report(
            report, dictionary=dictionary)
        return self


@dataclass(frozen=True)
class NativeProcessingXmlView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, request, report, dictionary):
        require(isinstance(request, NativeProcessingXmlRequest),
                "Original processing XML request required.")
        request = NativeProcessingXmlRequest.from_dict(request.to_dict())
        request.require_report(report, dictionary=dictionary)
        options = request.to_dict()
        expected = extract_processing_xml(report, dictionary=dictionary,
            limits=XmlExtractionLimits.from_dict(options["limits"]),
            max_channels=options["max_channels"],
            max_processing_sections=options["max_processing_sections"]).to_dict()
        require(isinstance(value, dict) and canonical(value) == canonical(expected),
                "Processing XML view differs from exact original saved report/dictionary/limits.",
                code="METADATA_PROCESSING_VIEW_MISMATCH", status=409)
        return cls(canonical(expected))

    def to_dict(self):
        return json.loads(self.data_json)
