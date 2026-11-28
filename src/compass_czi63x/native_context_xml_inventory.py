"""P01 raw context inventory; no scene/objective/physical interpretation.

All XML records and binary range references retain original context. XML order,
Index/Id/name/count never bind a binary S or an application SceneSelector.
"""
from collections import defaultdict
from dataclasses import dataclass
import json
from .contracts import ContractError, canonical, closed, require
from .metadata_scalar_extraction import XmlExtractionLimits, _parse_xml, _checked_dictionary
from .native_channel_xml_inventory import _candidate
from .native_metadata_report_contract import NativeMetadataReportView

OBJECTIVE_PATH="/ImageDocument/Metadata/Information/Instrument/Objectives/Objective"
SCENE_PATH="/ImageDocument/Metadata/Information/Image/Dimensions/S/Scenes/Scene"
CONTEXT_KEYS=frozenset({
    "binary_dimension_ranges","objective_LensNA","objective_NominalMagnification",
    "objective_Immersion","objective_ImmersionRefractiveIndex","objective_Name",
    "scene_Index","scene_Name","scene_CenterPosition","scene_RegionId",
    "global_detector_offset","processing_history"})

@dataclass(frozen=True)
class NativeContextInventoryLimits:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"xml_limits","max_objective_records","max_scene_records","max_field_occurrences"})
        XmlExtractionLimits.from_dict(value["xml_limits"])
        for key,maximum in (("max_objective_records",4096),("max_scene_records",100000),("max_field_occurrences",1024)):
            require(type(value[key]) is int and 1<=value[key]<=maximum,
                    "Explicit bounded context record/field capacities required.")
        return cls(canonical(value))

    def to_dict(self):return json.loads(self.data_json)

@dataclass(frozen=True)
class NativeContextXmlInventory:
    data_json: str

    def to_dict(self):return json.loads(self.data_json)

def _identity(node,attribute,max_bytes):
    value=node.attrib.get(attribute)
    status="ABSENT" if value is None else "PRESENT_EMPTY" if not value.strip() else "PRESENT"
    reason="METADATA_ELEMENT_ABSENT" if status=="ABSENT" else "METADATA_ELEMENT_EMPTY" if status=="PRESENT_EMPTY" else None
    if value is not None and len(value.encode())>max_bytes:
        value,status,reason=None,"UNREADABLE","METADATA_CONTEXT_VALUE_LIMIT"
    return dict(attribute=attribute,text=value,status=status,reason_code=reason)

def _field(root,definition,*,base_path,limits,xml_error=None):
    path=definition["source_path"]
    if xml_error is not None:
        candidates=[]
    else:
        require(path.startswith(base_path+"/"),"Pinned scoped P01 context path required.")
        relative=path[len(base_path)+1:]
        if "/@" in relative:
            parent,attribute=relative.rsplit("/@",1);nodes=root.findall("./"+parent)
        elif relative.startswith("@"):
            attribute=relative[1:];nodes=[root]
        else:
            attribute=None;nodes=root.findall("./"+relative)
        require(len(nodes)<=limits["max_field_occurrences"],
                "Context field occurrence capacity exceeded; no truncation.",
                code="NATIVE_CONTEXT_FIELD_OCCURRENCE_LIMIT",status=413)
        candidates=[]
        for index,node in enumerate(nodes):
            value=_candidate(node,attribute,definition["key"]=="processing_history",limits["xml_limits"]["max_value_bytes"])
            if value is not None:
                if value["reason_code"]=="METADATA_CHANNEL_VALUE_LIMIT":
                    value=value|dict(reason_code="METADATA_CONTEXT_VALUE_LIMIT")
                candidates.append(value|dict(xml_match_index=index))
    if xml_error is not None:status,reason="UNREADABLE",xml_error
    elif not candidates:status,reason="ABSENT","METADATA_ELEMENT_ABSENT"
    elif len(candidates)>1:status,reason="AMBIGUOUS","METADATA_MULTIPLE_FIELD_CANDIDATES"
    else:status,reason=candidates[0]["status"],candidates[0]["reason_code"]
    return dict(field_key=definition["key"],source_path=path,unit_policy=definition["unit_policy"],
                unit_interpretation="NOT_PERFORMED",status=status,reason_code=reason,candidates=candidates)

def _records(root,*,path,definitions,identity_attribute,maximum,limits):
    nodes=[] if root is None else root.findall("./"+path.removeprefix("/ImageDocument/"))
    require(len(nodes)<=maximum,"Context XML record capacity exceeded; no truncation.",
            code="NATIVE_CONTEXT_RECORD_LIMIT",status=413)
    records=[];duplicates=defaultdict(list)
    for index,node in enumerate(nodes):
        identity=_identity(node,identity_attribute,limits["xml_limits"]["max_value_bytes"])
        if identity["status"]=="PRESENT":duplicates[identity["text"]].append(index)
        records.append(dict(xml_record_index=index,xml_identity=identity,
            fields=[_field(node,row,base_path=path,limits=limits) for row in definitions]))
    return records,[dict(raw_identity=text,xml_record_indices=indices)
                    for text,indices in sorted(duplicates.items()) if len(indices)>1]

def inventory_saved_native_xml_context(report,*,dictionary,limits):
    data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits=NativeContextInventoryLimits.from_dict(limits.to_dict()).to_dict()
    source=data["payload"]["plan"]["source_plan"]
    definitions=_checked_dictionary(dictionary,source)
    fields=[row for row in definitions["fields"] if row["key"] in CONTEXT_KEYS]
    require(len(fields)==12 and {row["key"] for row in fields}==CONTEXT_KEYS,
            "All twelve pinned P01 context definitions required.")
    objective_fields=[row for row in fields if row["key"].startswith("objective_")]
    scene_fields=[row for row in fields if row["key"].startswith("scene_")]
    file_fields=[row for row in fields if row["key"] in {"global_detector_offset","processing_history"}]
    require(len(objective_fields)==5 and len(scene_fields)==4 and len(file_fields)==2,
            "Complete pinned P01 context groups required.")
    capture=data["payload"]["result"]["metadata_capture"];root=xml_error=None
    try:root=_parse_xml(capture["global_xml"]["text"],limits["xml_limits"])
    except ContractError as error:xml_error=error.code
    objectives,objective_duplicates=_records(root,path=OBJECTIVE_PATH,definitions=objective_fields,
        identity_attribute="Id",maximum=limits["max_objective_records"],limits=limits)
    scenes,scene_duplicates=_records(root,path=SCENE_PATH,definitions=scene_fields,
        identity_attribute="Index",maximum=limits["max_scene_records"],limits=limits)
    result=dict(schema_version="native-unbound-context-xml-inventory/1",
        scope="RAW_CONTEXT_FIELDS_WITHOUT_SCENE_OBJECTIVE_OR_PHYSICAL_BINDING",
        xml_scope="GLOBAL_FILE_XML_CONTEXT_DEFINITIONS",
        input_capture_selector=capture["selector"],
        input_artifact_id=data["artifact_id"],input_manifest_sha256=data["manifest_sha256"],
        input_payload_sha256=data["payload_sha256"],
        native_capture_sha256=data["payload"]["result"]["metadata_capture_sha256"],
        dictionary_sha256=definitions["dictionary_sha256"],p01_source_sha256=definitions["source_sha256"],
        source_fingerprint=source["source_fingerprint"],source_revision_id=source["source_record"]["id"],
        environment_kind=data["environment_kind"],
        global_xml_status="UNREADABLE" if xml_error else "PARSED",global_xml_reason_code=xml_error,
        context_field_definition_count=12,field_definitions=fields,
        binary_dimension_ranges_reference=dict(field_key="binary_dimension_ranges",
            source_path="CziFile.get_dims_shape()",status="PRESENT",reason_code=None,
            axes=capture["axes"],native_sizes=capture["native_sizes"],
            dimension_ranges=capture["dimension_ranges"],
            interpretation="CAPTURED_READER_RANGES_ONLY_NOT_APP_SCENE_SELECTOR_OR_XML_BINDING"),
        objective_field_definition_count=5,xml_objective_record_count=None if xml_error else len(objectives),
        xml_objective_records=objectives,duplicate_xml_objective_identity_groups=objective_duplicates,
        scene_field_definition_count=4,xml_scene_record_count=None if xml_error else len(scenes),
        xml_scene_records=scenes,duplicate_xml_scene_identity_groups=scene_duplicates,
        file_field_definition_count=2,
        file_fields=[_field(root,row,base_path="/ImageDocument",limits=limits,xml_error=xml_error) for row in file_fields],
        native_s_ranges_by_dimension_set=[dict(range_set_index=i,s_range=row.get("S"))
                                         for i,row in enumerate(capture["dimension_ranges"])],
        binary_s_to_xml_scene_binding="NOT_ESTABLISHED",app_scene_selector_binding="NOT_ESTABLISHED",
        image_objective_binding="NOT_ESTABLISHED",native_c_to_xml_channel_binding="NOT_ESTABLISHED",
        target_role_mapping="NOT_RESOLVED",unit_interpretation="NOT_PERFORMED",
        normalized_metadata_observations="NOT_EMITTED_UNBOUND_CONTEXT",
        binding_policy="NEVER_INFER_FROM_XML_ORDER_INDEX_ID_NAME_MATCHING_COUNT_OR_STAGE_COORDINATES",
        global_detector_offset_correction="NOT_PERFORMED",
        processing_history_conclusion="NOT_INFERRED_EMPTY_SECTION_DOES_NOT_PROVE_NO_PROCESSING",
        text_representation="XML_DECODED_TEXT_ATTRIBUTES_AND_PARSED_SUBTREE_NOT_LEXICAL_SOURCE_BYTES",
        original_returned_xml="RETAINED_IN_INPUT_REPORT",read_scope="SAVED_REPORT_ONLY",
        source_freshness="NOT_REVALIDATED",physical_geometry="NOT_QUALIFIED",biological_n="NOT_INFERRED",
        raw_czi_io="NOT_RUN",mask_array_io="NOT_RUN",pixel_read="NOT_RUN",scientific_execution="NOT_RUN",
        limits=limits)
    body=canonical(result)
    require(len(body.encode())<=limits["xml_limits"]["max_output_bytes"],
            "Context XML inventory output capacity exceeded; no truncation.",
            code="NATIVE_CONTEXT_OUTPUT_LIMIT",status=413)
    return NativeContextXmlInventory(body)
