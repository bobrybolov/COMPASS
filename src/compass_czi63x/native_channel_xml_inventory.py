"""P01 raw XML-channel inventory, explicitly unbound to binary C and target roles.

Decoded text/attributes and parsed subtree XML are audit data, never normalized
MetadataObservation records. Channel order/ID suffix/count do not establish C.
"""
from collections import defaultdict
from dataclasses import dataclass
import json
import xml.etree.ElementTree as ET
from .contracts import ContractError,canonical,closed,require
from .metadata_scalar_extraction import XmlExtractionLimits,_parse_xml,_checked_dictionary
from .native_metadata_report_contract import NativeMetadataReportView

CHANNEL_PATH="/ImageDocument/Metadata/Information/Image/Dimensions/Channels/Channel"
STRUCTURED={"channel_DetectionWavelength_Ranges","channel_processing"}

@dataclass(frozen=True)
class NativeChannelInventoryLimits:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"xml_limits","max_channels","max_field_occurrences"})
        XmlExtractionLimits.from_dict(value["xml_limits"])
        require(type(value["max_channels"]) is int and 1<=value["max_channels"]<=4096
                and type(value["max_field_occurrences"]) is int and 1<=value["max_field_occurrences"]<=1024,
                "Explicit bounded XML channel/field occurrence capacities required.")
        return cls(canonical(value))

    def to_dict(self):return json.loads(self.data_json)

@dataclass(frozen=True)
class NativeChannelXmlInventory:
    data_json: str

    def to_dict(self):return json.loads(self.data_json)

def _candidate(node,attribute,structured,max_bytes):
    if attribute is not None:
        if attribute not in node.attrib:return None
        text=node.attrib[attribute];xml=None;kind="XML_DECODED_ATTRIBUTE_TEXT"
        attrs=None
    else:
        attrs=dict(node.attrib)
        kind="PARSED_ELEMENT_XML" if structured else "XML_DECODED_ELEMENT_TEXT"
        text=None if structured else node.text if node.text is not None else ""
        xml=ET.tostring(node,encoding="unicode") if structured or len(node) else None
    body=dict(kind=kind,text=text,element_xml=xml,xml_attributes=attrs)
    payload_bytes=len((xml if xml is not None else text or "").encode())
    if xml is None and attrs is not None:
        payload_bytes+=sum(len(k.encode())+len(v.encode()) for k,v in attrs.items())
    if payload_bytes>max_bytes:
        return dict(kind=kind,status="UNREADABLE",text=None,element_xml=None,xml_attributes=None,
                    reason_code="METADATA_CHANNEL_VALUE_LIMIT")
    if attribute is None and not structured and len(node):
        return body|dict(status="UNREADABLE",reason_code="METADATA_SCALAR_COMPLEX_CONTENT")
    empty=(not (text or "").strip()) if not structured else not len(node) and not node.attrib and not (node.text or "").strip()
    return body|dict(status="PRESENT_EMPTY" if empty else "PRESENT",
                     reason_code="METADATA_ELEMENT_EMPTY" if empty else None)

def _field(node,definition,limits):
    path=definition["source_path"]
    require(path.startswith(CHANNEL_PATH+"/"),"Pinned channel path required.")
    relative=path[len(CHANNEL_PATH)+1:]
    if "/@" in relative:
        parent,attribute=relative.rsplit("/@",1);nodes=node.findall("./"+parent)
    elif relative.startswith("@"):
        attribute=relative[1:];nodes=[node]
    else:
        attribute=None;nodes=node.findall("./"+relative)
    require(len(nodes)<=limits["max_field_occurrences"],"Channel field occurrence capacity exceeded; no truncation.",
            code="NATIVE_CHANNEL_FIELD_OCCURRENCE_LIMIT",status=413)
    candidates=[]
    for match in nodes:
        value=_candidate(match,attribute,definition["key"] in STRUCTURED,limits["xml_limits"]["max_value_bytes"])
        if value is not None:candidates.append(value)
    if not candidates:status,reason="ABSENT","METADATA_ELEMENT_ABSENT"
    elif len(candidates)>1:status,reason="AMBIGUOUS","METADATA_MULTIPLE_FIELD_CANDIDATES"
    else:status,reason=candidates[0]["status"],candidates[0]["reason_code"]
    return dict(field_key=definition["key"],source_path=path,scope="XML_CHANNEL_UNBOUND_TO_BINARY_C",
                unit_policy=definition["unit_policy"],unit_interpretation="NOT_PERFORMED",
                status=status,reason_code=reason,candidates=candidates)

def inventory_saved_native_xml_channels(report,*,dictionary,limits):
    data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits=NativeChannelInventoryLimits.from_dict(limits.to_dict()).to_dict()
    source=data["payload"]["plan"]["source_plan"]
    dictionary_data=_checked_dictionary(dictionary,source)
    fields=[row for row in dictionary_data["fields"] if row["scope"]=="channel"]
    require(len(fields)==34 and all(row["source_path"].startswith(CHANNEL_PATH+"/") for row in fields),
            "Complete pinned P01 channel definition subset required.")
    capture=data["payload"]["result"]["metadata_capture"]
    root=xml_error=None
    try:root=_parse_xml(capture["global_xml"]["text"],limits["xml_limits"])
    except ContractError as error:xml_error=error.code
    records=[];duplicates=defaultdict(list)
    nodes=[] if root is None else root.findall("./"+CHANNEL_PATH.removeprefix("/ImageDocument/"))
    require(len(nodes)<=limits["max_channels"],"XML channel count capacity exceeded; no truncation.",
            code="NATIVE_CHANNEL_RECORD_LIMIT",status=413)
    for index,node in enumerate(nodes):
        channel_id=node.attrib.get("Id")
        id_status="ABSENT" if channel_id is None else "PRESENT_EMPTY" if not channel_id.strip() else "PRESENT"
        id_reason="METADATA_ELEMENT_ABSENT" if id_status=="ABSENT" else "METADATA_ELEMENT_EMPTY" if id_status=="PRESENT_EMPTY" else None
        if channel_id is not None and len(channel_id.encode())>limits["xml_limits"]["max_value_bytes"]:
            channel_id=None;id_status="UNREADABLE";id_reason="METADATA_CHANNEL_VALUE_LIMIT"
        if id_status=="PRESENT":duplicates[channel_id].append(index)
        records.append(dict(xml_record_index=index,xml_channel_id=channel_id,xml_channel_id_status=id_status,xml_channel_id_reason_code=id_reason,
            native_channel_index=None,native_channel_binding="NOT_ESTABLISHED",
            fields=[_field(node,row,limits) for row in fields]))
    result=dict(schema_version="native-unbound-channel-xml-inventory/1",
        scope="RAW_XML_CHANNEL_FIELDS_ONLY_UNBOUND_TO_BINARY_C",xml_scope="GLOBAL_FILE_XML_CHANNEL_DEFINITIONS",
        input_capture_selector=capture["selector"],input_artifact_id=data["artifact_id"],
        input_manifest_sha256=data["manifest_sha256"],input_payload_sha256=data["payload_sha256"],
        native_capture_sha256=data["payload"]["result"]["metadata_capture_sha256"],
        dictionary_sha256=dictionary_data["dictionary_sha256"],p01_source_sha256=dictionary_data["source_sha256"],
        source_fingerprint=source["source_fingerprint"],source_revision_id=source["source_record"]["id"],
        environment_kind=data["environment_kind"],global_xml_status="UNREADABLE" if xml_error else "PARSED",
        global_xml_reason_code=xml_error,xml_channel_record_count=None if xml_error else len(nodes),
        channel_field_definition_count=34,xml_channel_records=records,
        duplicate_xml_channel_id_groups=[dict(xml_channel_id=key,xml_record_indices=indices)
            for key,indices in sorted(duplicates.items()) if len(indices)>1],
        native_c_ranges_by_dimension_set=[dict(range_set_index=i,c_range=row.get("C"))
            for i,row in enumerate(capture["dimension_ranges"])],
        native_c_to_xml_channel_binding="NOT_ESTABLISHED",
        binding_policy="NEVER_INFER_FROM_XML_ORDER_ID_SUFFIX_OR_MATCHING_COUNT",
        target_role_mapping="NOT_RESOLVED",normalized_metadata_observations="NOT_EMITTED_UNBOUND_CHANNEL_C",
        unit_interpretation="NOT_PERFORMED",plane_configuration_inheritance="NOT_PERFORMED",
        text_representation="XML_DECODED_TEXT_ATTRIBUTES_AND_PARSED_SUBTREE_NOT_LEXICAL_SOURCE_BYTES",
        original_returned_xml="RETAINED_IN_INPUT_REPORT",read_scope="SAVED_REPORT_ONLY",
        source_freshness="NOT_REVALIDATED",physical_calibration="NOT_QUALIFIED",biological_n="NOT_INFERRED",
        raw_czi_io="NOT_RUN",mask_array_io="NOT_RUN",pixel_read="NOT_RUN",scientific_execution="NOT_RUN",
        limits=limits)
    body=canonical(result)
    require(len(body.encode())<=limits["xml_limits"]["max_output_bytes"],
            "Channel inventory output capacity exceeded; no truncation.",code="NATIVE_CHANNEL_OUTPUT_LIMIT",status=413)
    return NativeChannelXmlInventory(body)
