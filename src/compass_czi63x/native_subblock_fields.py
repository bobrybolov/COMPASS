"""Bounded P01 raw subblock XML fields with exact recorded coordinate dictionaries.

No numerical/unit/Z-origin conversion, scene-selector fabrication or inherited
channel settings. Output is not a normalized MetadataObservation/geometry.
"""
from dataclasses import dataclass
import json
import xml.etree.ElementTree as ET
from .contracts import ContractError,canonical,require
from .metadata_scalar_extraction import XmlExtractionLimits,_BoundedTree,_checked_dictionary
from .native_channel_xml_inventory import _candidate
from .native_metadata_report_contract import NativeMetadataReportView

def _parse_subblock(text,limits):
    require(len(text.encode())<=limits["max_xml_bytes"],"Subblock XML input exceeds explicit capacity.",code="METADATA_XML_BYTE_LIMIT")
    require(bool(text),"Subblock XML is empty.",code="METADATA_XML_EMPTY")
    try:root=ET.fromstring(text,parser=ET.XMLParser(target=_BoundedTree(limits)))
    except ET.ParseError as error:raise ContractError("METADATA_XML_MALFORMED","Subblock XML cannot be parsed.") from error
    require(root.tag=="METADATA" and not any(isinstance(n.tag,str) and "{" in n.tag for n in root.iter()),
            "Pinned unnamespaced METADATA subblock layout required.",code="METADATA_XML_LAYOUT_UNSUPPORTED")
    return root

@dataclass(frozen=True)
class NativeSubblockFieldPage:
    data_json: str

    def to_dict(self):return json.loads(self.data_json)

def validate_subblock_page_options(start_record_index,limit,max_field_occurrences):
    require(type(start_record_index) is int and 0<=start_record_index<=2**63-1
            and type(limit) is int and 1<=limit<=100
            and type(max_field_occurrences) is int and 1<=max_field_occurrences<=1024,
            "Explicit bounded subblock start/limit/field capacity required.",code="NATIVE_SUBBLOCK_PAGE_INVALID")

def read_saved_native_subblock_fields(report,*,dictionary,xml_limits,start_record_index,limit,max_field_occurrences):
    validate_subblock_page_options(start_record_index,limit,max_field_occurrences)
    limits=XmlExtractionLimits.from_dict(xml_limits.to_dict()).to_dict()
    data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    source=data["payload"]["plan"]["source_plan"];definitions=_checked_dictionary(dictionary,source)
    fields=[row for row in definitions["fields"] if row["scope"]=="subblock / plane"]
    require(len(fields)==7 and all(row["source_path"].startswith("/METADATA/Tags/") for row in fields),
            "Complete pinned P01 plane field subset required.")
    capture=data["payload"]["result"]["metadata_capture"];all_records=capture["subblocks"]
    selected=all_records[start_record_index:start_record_index+limit];records=[]
    for record in selected:
        root=xml_error=None
        try:root=_parse_subblock(record["xml"]["text"],limits)
        except ContractError as error:xml_error=error.code
        values=[]
        for definition in fields:
            candidates=[]
            if xml_error is None:
                nodes=root.findall("./"+definition["source_path"].removeprefix("/METADATA/"))
                require(len(nodes)<=max_field_occurrences,"Subblock field occurrence capacity exceeded; no truncation.",
                        code="NATIVE_SUBBLOCK_FIELD_OCCURRENCE_LIMIT",status=413)
                candidates=[_candidate(node,None,False,limits["max_value_bytes"]) for node in nodes]
                candidates=[value|dict(reason_code="METADATA_SUBBLOCK_VALUE_LIMIT")
                    if value["reason_code"]=="METADATA_CHANNEL_VALUE_LIMIT" else value for value in candidates]
            if xml_error is not None:status,reason="UNREADABLE",xml_error
            elif not candidates:status,reason="ABSENT","METADATA_ELEMENT_ABSENT"
            elif len(candidates)>1:status,reason="AMBIGUOUS","METADATA_MULTIPLE_FIELD_CANDIDATES"
            else:status,reason=candidates[0]["status"],candidates[0]["reason_code"]
            values.append(dict(field_key=definition["key"],source_path=definition["source_path"],
                scope="CAPTURED_SUBBLOCK_XML_UNBOUND_TO_APP_SCENE_SELECTOR",unit_policy=definition["unit_policy"],
                unit_interpretation="NOT_PERFORMED",status=status,reason_code=reason,candidates=candidates))
        records.append(dict(reader_record_index=record["reader_record_index"],native_coordinates=record["coordinates"],
            xml_utf8_sha256=record["xml"]["utf8_sha256"],xml_status="UNREADABLE" if xml_error else "PARSED",
            xml_reason_code=xml_error,scene_selector_id=None,fields=values))
    has_more=start_record_index+len(selected)<len(all_records)
    output=dict(schema_version="native-raw-subblock-field-page/1",input_artifact_id=data["artifact_id"],
        input_manifest_sha256=data["manifest_sha256"],input_payload_sha256=data["payload_sha256"],
        native_capture_sha256=data["payload"]["result"]["metadata_capture_sha256"],
        dictionary_sha256=definitions["dictionary_sha256"],source_fingerprint=source["source_fingerprint"],
        source_revision_id=source["source_record"]["id"],environment_kind=data["environment_kind"],
        record_order="EXACT_CAPTURED_READER_RECORD_ORDER_NO_COORDINATE_DEDUPLICATION",
        input_capture_selector=capture["selector"],total_recorded_subblocks=len(all_records),
        start_record_index=start_record_index,limit=limit,returned_record_count=len(records),
        has_more=has_more,next_start_record_index=start_record_index+len(selected) if has_more else None,
        plane_field_definition_count=7,records=records,xml_limits=limits,max_field_occurrences=max_field_occurrences,
        coordinate_policy="EXACT_CAPTURED_DICTIONARIES_NO_ABSENT_AXIS_FILL",
        app_scene_selector_binding="NOT_ESTABLISHED",normalized_metadata_observations="NOT_EMITTED_UNBOUND_SCENE_SELECTOR",
        native_c_to_xml_channel_binding="NOT_ESTABLISHED",target_role_mapping="NOT_RESOLVED",
        unit_interpretation="NOT_PERFORMED",focus_increment_scale_comparison="NOT_RUN",
        absolute_focus_as_relative_z_origin="NOT_PERFORMED",channel_configuration_inheritance="NOT_PERFORMED",
        field_text_representation="XML_DECODED_TEXT_ATTRIBUTES_NOT_LEXICAL_SOURCE_BYTES",
        read_scope="SAVED_REPORT_ONLY",source_freshness="NOT_REVALIDATED",physical_geometry="NOT_QUALIFIED",
        biological_n="NOT_INFERRED",raw_czi_io="NOT_RUN",mask_array_io="NOT_RUN",pixel_read="NOT_RUN",scientific_execution="NOT_RUN")
    body=canonical(output)
    require(len(body.encode())<=limits["max_output_bytes"],"Subblock field page output exceeds explicit capacity; no truncation.",
            code="NATIVE_SUBBLOCK_OUTPUT_LIMIT",status=413)
    return NativeSubblockFieldPage(body)
