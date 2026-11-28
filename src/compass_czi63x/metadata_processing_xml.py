"""P01.1 processing XML evidence only; empty/absent never proves no processing."""
from dataclasses import dataclass
from copy import deepcopy
import json
import xml.etree.ElementTree as ET
from .contracts import ContractError, canonical, require
from .native_metadata_report_contract import NativeMetadataReportView
from .metadata_scalar_extraction import XmlExtractionLimits, _checked_dictionary, _parse_xml

PATHS = {
    "processing_history": "/ImageDocument/Metadata/Information/Processing",
    "channel_processing": "/ImageDocument/Metadata/Information/Image/Dimensions/Channels/Channel/DetectorSettings/Processing",
}


@dataclass(frozen=True)
class ProcessingXmlEvidence:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)


def extract_processing_xml(report, *, dictionary, limits, max_channels, max_processing_sections):
    report = NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits = XmlExtractionLimits.from_dict(limits.to_dict()).to_dict()
    require(all(type(value) is int and 1 <= value <= 4096 for value in
                (max_channels,max_processing_sections)), "Explicit processing collection capacities required.")
    source = report["payload"]["plan"]["source_plan"]
    definitions = _checked_dictionary(dictionary,source)
    rows = {row["key"]:row for row in definitions["fields"]}
    require(definitions["protocol_revision"]=="1.1"
            and all(rows[key]["source_path"]==path and rows[key]["role"]=="provenance"
                    for key,path in PATHS.items()), "Exact current P01.1 provenance paths required.")
    capture = report["payload"]["result"]["metadata_capture"]
    root = None
    xml_reason = None
    try:
        root = _parse_xml(capture["global_xml"]["text"],limits)
    except ContractError as error:
        xml_reason = error.code
    records = []
    section_count = 0
    channel_count = None
    channel_state = "UNREADABLE" if xml_reason else "NOT_ESTABLISHED"
    channel_reason = xml_reason

    def record(key,nodes,ordinal):
        nonlocal section_count
        section_count += len(nodes)
        require(section_count <= max_processing_sections,
                "Complete processing section collection exceeds capacity; no truncation.",
                code="METADATA_PROCESSING_SECTION_LIMIT",status=413)
        occurrences=[]
        for index,node in enumerate(nodes):
            # Exclude parent-scope tail while preserving decoded subtree text and children.
            copied=deepcopy(node);copied.tail=None
            text=ET.tostring(copied,encoding="unicode",short_empty_elements=True)
            raw_bytes=len(text.encode())
            empty=not node.attrib and not len(node) and not (node.text or "").strip()
            occurrences.append(dict(xml_occurrence_ordinal=index,
                status="UNREADABLE" if raw_bytes>limits["max_value_bytes"] else "PRESENT_EMPTY" if empty else "PRESENT",
                serialized_xml=None if raw_bytes>limits["max_value_bytes"] else text,
                serialized_utf8_bytes=raw_bytes,
                reason_code="METADATA_VALUE_LIMIT" if raw_bytes>limits["max_value_bytes"] else
                            "RECORDED_PROCESSING_SECTION_EMPTY" if empty else None))
        if not nodes:status,reason="ABSENT","RECORDED_PROCESSING_SECTION_ABSENT"
        elif len(nodes)!=1:status,reason="UNREADABLE","RECORDED_PROCESSING_SECTION_AMBIGUOUS"
        else:status,reason=occurrences[0]["status"],occurrences[0]["reason_code"]
        records.append(dict(field_key=key,source_path=PATHS[key],xml_channel_element_ordinal=ordinal,
            native_channel_index=None,status=status,reason_code=reason,occurrences=occurrences,
            processing_performed="UNKNOWN",reconstruction_status="NOT_ESTABLISHED"))

    if root is not None:
        record("processing_history",root.findall("./Metadata/Information/Processing"),None)
        containers=root.findall("./Metadata/Information/Image/Dimensions/Channels")
        if not containers:
            channel_state,channel_reason="ABSENT","METADATA_CHANNEL_CONTAINER_ABSENT"
        elif len(containers)!=1:
            channel_state,channel_reason="UNREADABLE","METADATA_CHANNEL_CONTAINER_AMBIGUOUS"
        else:
            channels=containers[0].findall("./Channel")
            require(len(channels)<=max_channels,"Complete channel collection exceeds capacity.",
                    code="METADATA_PROCESSING_CHANNEL_LIMIT",status=413)
            channel_count=len(channels)
            channel_state="PRESENT" if channels else "VALID_EMPTY_RECORDED_COLLECTION"
            for ordinal,channel in enumerate(channels):
                record("channel_processing",channel.findall("./DetectorSettings/Processing"),ordinal)
    value=dict(schema_version="processing-xml-evidence/1",extractor_revision="p01-processing-xml-evidence/1",
        input_artifact_id=report["artifact_id"],input_payload_sha256=report["payload_sha256"],
        input_manifest_sha256=report["manifest_sha256"],metadata_capture_sha256=report["payload"]["result"]["metadata_capture_sha256"],
        dictionary_sha256=definitions["dictionary_sha256"],source_fingerprint=source["source_fingerprint"],
        source_revision_id=source["source_record"]["id"],source_registry_revision=source["registry_revision"],
        environment_kind=source["source_record"]["environment_kind"],field_definition_count=76,
        supported_provenance_field_keys=list(PATHS),
        unimplemented_by_this_extractor=[row["key"] for row in definitions["fields"] if row["key"] not in PATHS],
        global_xml_status="UNREADABLE" if xml_reason else "PARSED",global_xml_reason_code=xml_reason,
        channel_collection_state=channel_state,channel_collection_reason_code=channel_reason,
        xml_channel_element_count=channel_count,recorded_processing_section_count=section_count if root is not None else None,
        records=records,limits=limits|dict(max_channels=max_channels,max_processing_sections=max_processing_sections),
        representation="ELEMENTTREE_SERIALIZED_DECODED_SUBTREE_WITHOUT_PARENT_TAIL_NOT_ORIGINAL_BYTES",
        processing_performed="UNKNOWN",reconstruction_status="NOT_ESTABLISHED",
        native_channel_mapping="NOT_RESOLVED",inherited_to_planes=False,
        read_scope="SAVED_REPORT_ONLY",source_freshness="NOT_REVALIDATED",source_promotion="NOT_PERFORMED",
        raw_czi_io="NOT_RUN",pixel_or_mask_arrays="NOT_READ",scientific_execution="NOT_RUN")
    body=canonical(value)
    require(len(body.encode())<=limits["max_output_bytes"],"Complete processing XML evidence exceeds capacity.",
            code="METADATA_PROCESSING_OUTPUT_LIMIT",status=413)
    return ProcessingXmlEvidence(body)
