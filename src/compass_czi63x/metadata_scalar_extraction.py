"""Bounded P01 global scalar subset from a saved report, never raw CZI/arrays.

Source: pinned P01 selected_fields; scoped channel/scene/plane/objective and
structured XML extraction remain NOT_IMPLEMENTED, never absent/empty by inference.
XML parsing: https://docs.python.org/3.12/library/xml.etree.elementtree.html
"""
FIELD_SPECS = {'scale_x': {'source_path': "/ImageDocument/Metadata/Scaling/Items/Distance[@Id='X']/Value",
             'scope': 'file, axis @Id',
             'unit_policy': 'SI metres; multiply by 1e6 for micrometres',
             'kind': 'NUMBER'},
 'scale_y': {'source_path': "/ImageDocument/Metadata/Scaling/Items/Distance[@Id='Y']/Value",
             'scope': 'file, axis @Id',
             'unit_policy': 'SI metres; multiply by 1e6 for micrometres',
             'kind': 'NUMBER'},
 'scale_z': {'source_path': "/ImageDocument/Metadata/Scaling/Items/Distance[@Id='Z']/Value",
             'scope': 'file, axis @Id',
             'unit_policy': 'SI metres; multiply by 1e6 for micrometres',
             'kind': 'NUMBER'},
 'image_SizeX': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeX',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeY': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeY',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeZ': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeZ',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeC': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeC',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeS': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeS',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeT': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeT',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_SizeH': {'source_path': '/ImageDocument/Metadata/Information/Image/SizeH',
                 'scope': 'file',
                 'unit_policy': 'as recorded',
                 'kind': 'INTEGER'},
 'image_PixelType': {'source_path': '/ImageDocument/Metadata/Information/Image/PixelType',
                     'scope': 'file',
                     'unit_policy': 'as recorded',
                     'kind': 'TEXT'},
 'image_ComponentBitCount': {'source_path': '/ImageDocument/Metadata/Information/Image/ComponentBitCount',
                             'scope': 'file',
                             'unit_policy': 'as recorded',
                             'kind': 'INTEGER'},
 'image_OriginalCompressionMethod': {'source_path': '/ImageDocument/Metadata/Information/Image/OriginalCompressionMethod',
                                     'scope': 'file',
                                     'unit_policy': 'as recorded',
                                     'kind': 'TEXT'},
 'image_AcquisitionDateAndTime': {'source_path': '/ImageDocument/Metadata/Information/Image/AcquisitionDateAndTime',
                                  'scope': 'file',
                                  'unit_policy': 'as recorded',
                                  'kind': 'TEXT'},
 'z_StartPosition': {'source_path': '/ImageDocument/Metadata/Information/Image/Dimensions/Z/StartPosition',
                     'scope': 'file Z specification',
                     'unit_policy': 'native plus checked relation to scale Z',
                     'kind': 'NUMBER'},
 'z_Positions_Interval_Start': {'source_path': '/ImageDocument/Metadata/Information/Image/Dimensions/Z/Positions/Interval/Start',
                                'scope': 'file Z specification',
                                'unit_policy': 'native plus checked relation to scale Z',
                                'kind': 'NUMBER'},
 'z_Positions_Interval_Increment': {'source_path': '/ImageDocument/Metadata/Information/Image/Dimensions/Z/Positions/Interval/Increment',
                                    'scope': 'file Z specification',
                                    'unit_policy': 'native plus checked relation to scale Z',
                                    'kind': 'NUMBER'},
 'z_XYZHandedness': {'source_path': '/ImageDocument/Metadata/Information/Image/Dimensions/Z/XYZHandedness',
                     'scope': 'file Z specification',
                     'unit_policy': 'native plus checked relation to scale Z',
                     'kind': 'TEXT'},
 'z_ZAxisDirection': {'source_path': '/ImageDocument/Metadata/Information/Image/Dimensions/Z/ZAxisDirection',
                      'scope': 'file Z specification',
                      'unit_policy': 'native plus checked relation to scale Z',
                      'kind': 'TEXT'},
 'hardware_ExposureTime': {'source_path': '/ImageDocument/Metadata/HardwareSetting/ParameterCollection/ExposureTime',
                           'scope': 'hardware snapshot',
                           'unit_policy': 'unresolved context',
                           'kind': 'TEXT'},
 'hardware_NoiseFilter': {'source_path': '/ImageDocument/Metadata/HardwareSetting/ParameterCollection/NoiseFilter',
                          'scope': 'hardware snapshot',
                          'unit_policy': 'as recorded',
                          'kind': 'TEXT'},
 'hardware_NoiseFilterThreshold': {'source_path': '/ImageDocument/Metadata/HardwareSetting/ParameterCollection/NoiseFilterThreshold',
                                   'scope': 'hardware snapshot',
                                   'unit_policy': 'as recorded',
                                   'kind': 'TEXT'}}

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import re
import xml.etree.ElementTree as ET
from .contracts import ContractError, canonical, closed, require
from .metadata_contract import MetadataObservation
from .native_metadata_report_contract import NativeMetadataReportView

P01_SHA256 = "1043960f49e2dc2fe463a7c3556537b99505b8e4c304b3c9b8923c5b73082569"
P01_TEMPLATE_SHA256 = 'a144bdce84643ac44346dc162a6510c968acbf0c34f8c917bb6b8340c2b81a36'
P01_BINDINGS = {"1.0": (P01_SHA256, P01_TEMPLATE_SHA256),
                "1.1": ('9f6af69190dfeb5ffa6f3f88e5959a4331ac670a652ac69a0dcaf550d2fb08bc', '2afbb84d6312b0e3b3c001cb317de842bc1a87a7ab527380228fc15d6a453582')}
UNIT_REFERENCE = "p01-si-distance-" + P01_SHA256
REVISION = "p01-global-scalars/1"
_FLOAT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_INT = re.compile(r"[+-]?[0-9]+")


@dataclass(frozen=True)
class XmlExtractionLimits:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        bounds=dict(max_xml_bytes=2*1024*1024,max_nodes=100000,max_depth=256,
                    max_text_bytes=2*1024*1024,max_value_bytes=65536,max_output_bytes=4*1024*1024)
        closed(value,set(bounds))
        require(all(type(value[k]) is int and 1<=value[k]<=bound for k,bound in bounds.items()),
                "Explicit bounded metadata XML extraction limits required.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


class _BoundedTree(ET.TreeBuilder):
    def __init__(self,limits):
        super().__init__()
        self.limits=limits;self.depth=self.nodes=self.text_bytes=0

    def start(self,tag,attrs):
        self.depth+=1;self.nodes+=1
        require(self.depth<=self.limits["max_depth"] and self.nodes<=self.limits["max_nodes"],
                "Metadata XML tree exceeds explicit node/depth capacity.",code="METADATA_XML_STRUCTURE_LIMIT")
        return super().start(tag,attrs)

    def end(self,tag):
        element=super().end(tag);self.depth-=1;return element

    def data(self,data):
        self.text_bytes+=len(data.encode("utf-8"))
        require(self.text_bytes<=self.limits["max_text_bytes"],
                "Metadata XML text exceeds explicit capacity.",code="METADATA_XML_TEXT_LIMIT")
        return super().data(data)

    def doctype(self,*_):
        raise ContractError("METADATA_XML_DTD_UNSUPPORTED","DTD/entity declarations are not an accepted metadata format.")


def _parse_xml(text,limits):
    require(len(text.encode("utf-8"))<=limits["max_xml_bytes"],
            "Metadata XML exceeds explicit input capacity.",code="METADATA_XML_BYTE_LIMIT")
    require(bool(text),"Native global XML text is empty.",code="METADATA_XML_EMPTY")
    try:
        root=ET.fromstring(text,parser=ET.XMLParser(target=_BoundedTree(limits)))
    except ET.ParseError as error:
        raise ContractError("METADATA_XML_MALFORMED","Global metadata XML cannot be parsed.") from error
    require(root.tag=="ImageDocument" and not any(
        isinstance(node.tag,str) and "{" in node.tag for node in root.iter()),
        "Explicit unnamespaced ImageDocument layout required; no namespace stripping.",
        code="METADATA_XML_LAYOUT_UNSUPPORTED")
    return root


@dataclass(frozen=True)
class NativeGlobalScalarExtraction:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)


def _checked_dictionary(dictionary,source):
    data=dictionary.to_dict()
    closed(data, {"schema_version","protocol_id","protocol_revision","source_sha256",
                  "source_fingerprint","reader_reference","fields","evidence_kind",
                  "actual_metadata_extraction","dictionary_sha256"})
    expected=data.pop("dictionary_sha256",None)
    template={k:v for k,v in data.items() if k!="source_fingerprint"}
    binding=P01_BINDINGS.get(data.get("protocol_revision"))
    require(binding is not None and sha256(canonical(template).encode()).hexdigest()==binding[1],
            "All P01 field definitions/reader reference/document-only flags must match pinned source.",
            code="METADATA_DICTIONARY_BINDING_MISMATCH")
    require(expected==sha256(canonical(data).encode()).hexdigest()
        and data["schema_version"]=="metadata-dictionary/1"
        and data["source_sha256"]==binding[0]
        and data["protocol_id"]=="CZI63X-META-001"
        and data["source_fingerprint"]==source["source_fingerprint"],
        "Exact current P01 dictionary/source binding required.",code="METADATA_DICTIONARY_BINDING_MISMATCH")
    rows=data["fields"]
    require(isinstance(rows,list) and len(rows)==76 and len({r["key"] for r in rows})==76,
            "Complete 76-field P01 dictionary required.")
    for row in rows:
        if row["key"] in FIELD_SPECS:
            spec=FIELD_SPECS[row["key"]]
            require(all(row[k]==spec[k] for k in ("source_path","scope","unit_policy")),
                    "Supported scalar definition differs from pinned P01.",code="METADATA_DICTIONARY_BINDING_MISMATCH")
    require(set(FIELD_SPECS)<=set(r["key"] for r in rows),"Supported P01 definitions missing.")
    return dictionary.to_dict()


def _scalar(root,spec,limits,xml_error):
    kind=spec["kind"]
    if xml_error is not None:return "UNREADABLE",None,None,xml_error
    path=spec["source_path"];nodes=root.findall("./"+path.removeprefix("/ImageDocument/"))
    if not nodes:return "ABSENT",None,None,"METADATA_ELEMENT_ABSENT"
    if len(nodes)!=1:return "UNREADABLE",None,None,"METADATA_ELEMENT_AMBIGUOUS"
    node=nodes[0]
    if len(node):return "UNREADABLE",None,None,"METADATA_SCALAR_COMPLEX_CONTENT"
    raw=node.text if node.text is not None else ""
    if len(raw.encode())>limits["max_value_bytes"]:return "UNREADABLE",None,None,"METADATA_VALUE_LIMIT"
    if not raw.strip():return "PRESENT_EMPTY",None,raw,"METADATA_ELEMENT_EMPTY"
    if kind=="TEXT":return "PRESENT",raw,raw,None
    regex=_INT if kind=="INTEGER" else _FLOAT
    if not regex.fullmatch(raw.strip()):return "UNREADABLE",None,raw,"METADATA_NUMBER_UNSUPPORTED"
    try:
        exact=Decimal(raw.strip()) if kind=="NUMBER" else None
        value=int(raw.strip()) if kind=="INTEGER" else float(exact)
    except (ValueError,OverflowError,InvalidOperation):
        return "UNREADABLE",None,raw,"METADATA_NUMBER_UNSUPPORTED"
    if kind=="NUMBER" and (not exact.is_finite() or not math.isfinite(value)
                           or value==0 and not exact.is_zero()):
        return "UNREADABLE",None,raw,"METADATA_NUMBER_OUT_OF_RANGE"
    return "PRESENT",value,raw,None


def extract_native_global_scalars(report,*,dictionary,limits):
    """Consume only a closed saved report; never open raw/source/DB or create geometry."""
    report=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits=XmlExtractionLimits.from_dict(limits.to_dict()).to_dict()
    source=report["payload"]["plan"]["source_plan"]
    data=_checked_dictionary(dictionary,source)
    capture=report["payload"]["result"]["metadata_capture"]
    xml=capture["global_xml"]["text"]
    root=xml_error=None
    try:root=_parse_xml(xml,limits)
    except ContractError as error:xml_error=error.code
    observations=[];coverage=[]
    dependency=[report["artifact_id"],data["dictionary_sha256"],
                report["payload"]["result"]["metadata_capture_sha256"]]
    def observation(row,kind,status,value,raw,reason,*,derived_from=None):
        si=row["key"] in {"scale_x","scale_y","scale_z"} and status in {"PRESENT","DERIVED"}
        body=dict(schema_version="metadata-observation/1",dictionary_sha256=data["dictionary_sha256"],
            field_key=row["key"],source_path=row["source_path"],
            context=dict(source_revision_id=source["source_record"]["id"],selector_id=None,
                channel_index=None,subblock_coordinates=None,instrument_object_id=None),
            status=status,value_kind=kind,value=value,raw_value=raw,reason_code=reason,
            unit=("um" if derived_from else "m") if si else None,
            unit_status="VERIFIED" if si else "UNRESOLVED" if kind=="NUMBER" or row["scope"]=="hardware snapshot" else "NOT_APPLICABLE",
            unit_reference_id=UNIT_REFERENCE if si else None,
            derivation_revision="si-metres-to-micrometres-v1" if derived_from else None,
            dependency_ids=([derived_from] if derived_from else [])+dependency,
            inherited=False,inherited_from_id=None,environment_kind=source["source_record"]["environment_kind"])
        body["id"]="metadata-"+sha256(canonical(body).encode()).hexdigest()
        value=MetadataObservation.from_dict(body,dictionary=dictionary).to_dict()
        observations.append(value);return value["id"]
    for row in data["fields"]:
        key=row["key"];refs=[];derivation_error=None
        if key=="binary_pixel_type":
            refs.append(observation(row,"TEXT","PRESENT",capture["pixel_type"],capture["pixel_type"],None))
        elif key in FIELD_SPECS:
            spec=FIELD_SPECS[key]
            status,value,raw,reason=_scalar(root,spec,limits,xml_error)
            refs.append(observation(row,spec["kind"],status,value,raw,reason))
            if key in {"scale_x","scale_y","scale_z"} and status=="PRESENT":
                try:
                    # Exact decimal exponent shift; no dependency on decimal context precision.
                    # https://docs.python.org/3.12/library/decimal.html#decimal.Decimal
                    parts=Decimal(raw.strip()).as_tuple()
                    converted=float(Decimal((parts.sign,parts.digits,parts.exponent+6)))
                except (InvalidOperation,OverflowError,ValueError):
                    derivation_error="METADATA_UNIT_CONVERSION_RANGE"
                else:
                    if not math.isfinite(converted) or converted==0 and Decimal(raw.strip())!=0:
                        derivation_error="METADATA_UNIT_CONVERSION_RANGE"
                    else:
                        # A contract/programming error here is not numerical overflow.
                        refs.append(observation(row,"NUMBER","DERIVED",converted,raw,None,derived_from=refs[0]))
        else:
            coverage.append(dict(field_key=key,state="NOT_IMPLEMENTED",observation_ids=[],
                                 reason_code="SCOPED_OR_STRUCTURED_EXTRACTION_NOT_IMPLEMENTED"))
            continue
        coverage.append(dict(field_key=key,state="PARTIAL_DERIVATION" if derivation_error else "EXTRACTED",
                             observation_ids=refs,reason_code=derivation_error))
    result=dict(schema_version="native-global-scalar-extraction/1",extractor_revision=REVISION,
        input_artifact_id=report["artifact_id"],input_payload_sha256=report["payload_sha256"],
        input_manifest_sha256=report["manifest_sha256"],dictionary_sha256=data["dictionary_sha256"],
        source_fingerprint=source["source_fingerprint"],environment_kind=source["source_record"]["environment_kind"],
        source_revision_id=source["source_record"]["id"],source_registry_revision=source["registry_revision"],
        observations=observations,coverage=coverage,field_definition_count=76,
        implemented_field_count=len(FIELD_SPECS)+1,global_xml_status="UNREADABLE" if xml_error else "PARSED",
        global_xml_reason_code=xml_error,
        unit_references=[dict(id=UNIT_REFERENCE,source_sha256=P01_SHA256,fields=["scale_x","scale_y","scale_z"],
            rule="Distance[@Id].Value is SI metres; exact decimal exponent shift +6 gives micrometres; DefaultUnitFormat is display only.")],
        raw_value_representation="XML_DECODED_ELEMENT_TEXT_BEFORE_NUMERIC_CONVERSION_NOT_SOURCE_SUBSTRING",
        limits=limits,read_scope="SAVED_REPORT_ONLY",source_freshness="NOT_REVALIDATED",
        physical_calibration="NOT_QUALIFIED",geometry_creation="NOT_PERFORMED",source_promotion="NOT_PERFORMED",
        raw_czi_io="NOT_RUN",pixel_or_mask_arrays="NOT_READ",scientific_execution="NOT_RUN")
    serialized=canonical(result)
    require(len(serialized.encode())<=limits["max_output_bytes"],"Metadata extraction exceeds explicit output capacity.",
            code="METADATA_EXTRACTION_OUTPUT_LIMIT",status=413)
    return NativeGlobalScalarExtraction(serialized)
