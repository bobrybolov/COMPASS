"""P01.1 channel-scoped XML text from saved reports; no native C/marker inference."""
from dataclasses import dataclass
import json
from collections import Counter
from .contracts import ContractError, canonical, require
from .native_metadata_report_contract import NativeMetadataReportView
from .metadata_scalar_extraction import XmlExtractionLimits, _checked_dictionary, _parse_xml

CHANNEL_PATH = "/ImageDocument/Metadata/Information/Image/Dimensions/Channels/Channel"
TEXT_FIELDS = ("channel_Id", "channel_Name", "channel_Fluor", "channel_PixelType",
               "channel_AcquisitionMode", "detector_Detector_Id", "laser_LightSource_Id")
REVISION = "p01-channel-xml-text/1"


@dataclass(frozen=True)
class ChannelXmlTextExtraction:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)


def _text_field(channel, path, limits):
    relative = path.removeprefix(CHANNEL_PATH + "/")
    require(relative != path and relative and "//" not in relative,
            "Exact channel-relative P01 path required.")
    if "/@" in relative:
        element_path, attribute = relative.rsplit("/@", 1)
        nodes = channel.findall("./" + element_path)
    elif relative.startswith("@"):
        nodes, attribute = [channel], relative[1:]
    else:
        nodes, attribute = channel.findall("./" + relative), None
    if not nodes:
        return dict(status="ABSENT", value=None, raw_value=None,
                    reason_code="METADATA_ELEMENT_ABSENT", matched_element_count=0)
    if len(nodes) != 1:
        return dict(status="UNREADABLE", value=None, raw_value=None,
                    reason_code="METADATA_ELEMENT_AMBIGUOUS", matched_element_count=len(nodes))
    node = nodes[0]
    if attribute is not None:
        if attribute not in node.attrib:
            return dict(status="ABSENT", value=None, raw_value=None,
                        reason_code="METADATA_ATTRIBUTE_ABSENT", matched_element_count=1)
        raw = node.attrib[attribute]
    else:
        if len(node):
            return dict(status="UNREADABLE", value=None, raw_value=None,
                        reason_code="METADATA_SCALAR_COMPLEX_CONTENT", matched_element_count=1)
        raw = node.text if node.text is not None else ""
    if len(raw.encode()) > limits["max_value_bytes"]:
        return dict(status="UNREADABLE", value=None, raw_value=None,
                    reason_code="METADATA_VALUE_LIMIT", matched_element_count=1)
    if not raw.strip():
        return dict(status="PRESENT_EMPTY", value=None, raw_value=raw,
                    reason_code="METADATA_ELEMENT_EMPTY", matched_element_count=1)
    return dict(status="PRESENT", value=raw, raw_value=raw, reason_code=None, matched_element_count=1)


def extract_channel_xml_text(report, *, dictionary, limits, max_channels):
    """Complete bounded XML collection; never source/native/array IO or association."""
    report = NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits = XmlExtractionLimits.from_dict(limits.to_dict()).to_dict()
    require(type(max_channels) is int and 1 <= max_channels <= 4096,
            "Explicit bounded XML channel collection capacity required.")
    source = report["payload"]["plan"]["source_plan"]
    definitions = _checked_dictionary(dictionary, source)
    require(definitions["protocol_revision"] == "1.1",
            "Explicit current P01.1 dictionary required.", code="METADATA_DICTIONARY_BINDING_MISMATCH")
    rows = {row["key"]: row for row in definitions["fields"]}
    require(all(key in rows and rows[key]["scope"] == "channel"
                and rows[key]["source_path"].startswith(CHANNEL_PATH + "/") for key in TEXT_FIELDS),
            "Exact pinned channel-scoped P01 fields required.")
    capture = report["payload"]["result"]["metadata_capture"]
    root = None
    collection_state, reason = "NOT_ESTABLISHED", None
    try:
        root = _parse_xml(capture["global_xml"]["text"], limits)
    except ContractError as error:
        collection_state, reason = "UNREADABLE", error.code
    channels = []
    if root is not None:
        containers = root.findall("./Metadata/Information/Image/Dimensions/Channels")
        if not containers:
            collection_state, reason = "ABSENT", "METADATA_CHANNEL_CONTAINER_ABSENT"
        elif len(containers) != 1:
            collection_state, reason = "UNREADABLE", "METADATA_CHANNEL_CONTAINER_AMBIGUOUS"
        else:
            channels = containers[0].findall("./Channel")
            require(len(channels) <= max_channels,
                    "Complete XML channel collection exceeds capacity; no truncation.",
                    code="METADATA_XML_CHANNEL_LIMIT", status=413)
            collection_state = "PRESENT" if channels else "VALID_EMPTY_RECORDED_COLLECTION"
    records = []
    for ordinal, channel in enumerate(channels):
        fields = [dict(field_key=key, source_path=rows[key]["source_path"],
                       value_kind="TEXT", **_text_field(channel, rows[key]["source_path"], limits))
                  for key in TEXT_FIELDS]
        identifier_field = next(field for field in fields if field["field_key"] == "channel_Id")
        records.append(dict(xml_element_ordinal=ordinal, recorded_xml_id=identifier_field["value"],
            native_channel_index=None, native_channel_reason="XML_ID_OR_ORDER_IS_NOT_NATIVE_C_ASSOCIATION",
            biological_marker=None, biological_marker_reason="NOT_INFERRED_FROM_XML_NAME_OR_FLUOR",
            duplicate_recorded_xml_id=False, fields=fields, inherited_to_planes=False))
    counts = Counter(record["recorded_xml_id"] for record in records if record["recorded_xml_id"] is not None)
    for record in records:
        record["duplicate_recorded_xml_id"] = (record["recorded_xml_id"] is not None
                                                and counts[record["recorded_xml_id"]] > 1)
    result = dict(schema_version="channel-xml-text-extraction/1", extractor_revision=REVISION,
        input_artifact_id=report["artifact_id"], input_payload_sha256=report["payload_sha256"],
        input_manifest_sha256=report["manifest_sha256"],
        metadata_capture_sha256=report["payload"]["result"]["metadata_capture_sha256"],
        dictionary_sha256=definitions["dictionary_sha256"], protocol_revision=definitions["protocol_revision"],
        source_fingerprint=source["source_fingerprint"], source_revision_id=source["source_record"]["id"],
        source_registry_revision=source["registry_revision"], environment_kind=source["source_record"]["environment_kind"],
        field_definition_count=76, supported_text_field_keys=list(TEXT_FIELDS),
        unimplemented_by_this_extractor=[row["key"] for row in definitions["fields"] if row["key"] not in TEXT_FIELDS],
        collection_state=collection_state, collection_reason_code=reason,
        xml_channel_element_count=len(records) if collection_state in {"PRESENT","VALID_EMPTY_RECORDED_COLLECTION"} else None,
        records=records, limits=limits | dict(max_channels=max_channels),
        raw_value_representation="XML_DECODED_ATTRIBUTE_OR_ELEMENT_TEXT_NOT_SOURCE_SUBSTRING",
        read_scope="SAVED_REPORT_ONLY", current_source_freshness="NOT_REVALIDATED",
        native_channel_mapping="NOT_RESOLVED", biological_role_mapping="NOT_INFERRED",
        geometry_creation="NOT_PERFORMED", source_promotion="NOT_PERFORMED",
        processing_history="NOT_QUALIFIED_BY_DETECTOR_NAME", raw_czi_io="NOT_RUN",
        pixel_or_mask_arrays="NOT_READ", scientific_execution="NOT_RUN")
    body = canonical(result)
    require(len(body.encode()) <= limits["max_output_bytes"],
            "Complete XML channel text exceeds response capacity; no truncation.",
            code="METADATA_CHANNEL_TEXT_OUTPUT_LIMIT", status=413)
    return ChannelXmlTextExtraction(body)
