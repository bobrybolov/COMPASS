"""P01.1 native pitch/file-Z evidence from one saved report, without creating a grid.

Source: pinned P01 units and preparation_handoff. SI conversion is performed by
the existing scalar extractor. Positive unit-verified metadata is not physical
calibration, an acquired-Z map, valid support or a preparation dispatch grant.
"""
from dataclasses import dataclass
import json

from .contracts import canonical, require
from .metadata_scalar_extraction import (
    P01_BINDINGS, XmlExtractionLimits, extract_native_global_scalars)
from .native_metadata_report_contract import NativeMetadataReportView

PITCH_FIELDS = (("X", "scale_x"), ("Y", "scale_y"), ("Z", "scale_z"))
FILE_Z_FIELDS = ("image_SizeZ", "z_StartPosition", "z_Positions_Interval_Start",
                 "z_Positions_Interval_Increment", "z_XYZHandedness", "z_ZAxisDirection")
MAX_OUTPUT_BYTES = 1024 * 1024
FLAGS = dict(
    read_scope="SAVED_REPORT_ONLY",
    source_freshness="NOT_REVALIDATED",
    native_czi_io="NOT_RUN",
    pixel_or_mask_arrays="NOT_READ",
    geometry_creation="NOT_PERFORMED",
    physical_calibration="NOT_QUALIFIED",
    source_z_coordinates="NOT_RESOLVED_BY_FILE_METADATA",
    acquisition_support="NOT_RESOLVED_BY_DIMENSION_RANGES",
    channel_target_mapping="NOT_RESOLVED_BY_THIS_PROJECTION",
    acquisition_optical_processing_history="NOT_ASSESSED_BY_THIS_PROJECTION",
    preparation_dispatch="NOT_GRANTED_BY_METADATA_EVIDENCE",
    scientific_execution="NOT_RUN",
)

def _capacity(value):
    require(type(value) is int and 1 <= value <= MAX_OUTPUT_BYTES,
            "Explicit full geometry metadata response bound required.",
            code="GEOMETRY_METADATA_CAPACITY_REQUIRED")

@dataclass(frozen=True)
class NativeGeometryMetadataEvidence:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)

    @classmethod
    def from_dict(cls, value, *, report, dictionary, limits, max_output_bytes):
        _capacity(max_output_bytes)
        require(isinstance(value, dict), "Geometry metadata object required.")
        supplied = canonical(value)
        require(len(supplied.encode()) <= max_output_bytes,
                "Full geometry metadata response exceeds explicit capacity.",
                code="GEOMETRY_METADATA_OUTPUT_LIMIT", status=413)
        # An untrusted response cannot supply its own source report or dictionary.
        expected = project_native_geometry_metadata(report, dictionary=dictionary,
            limits=limits, max_output_bytes=max_output_bytes)
        require(supplied == expected.data_json,
                "Geometry metadata differs from independent full saved-report inputs.",
                code="GEOMETRY_METADATA_INPUT_BINDING_MISMATCH", status=409)
        return expected

def project_native_geometry_metadata(report, *, dictionary, limits, max_output_bytes):
    """Return a bounded evidence projection; never synthesize source coordinates."""
    _capacity(max_output_bytes)
    report = NativeMetadataReportView.from_dict(report.to_dict())
    limits = XmlExtractionLimits.from_dict(limits.to_dict())
    definitions = dictionary.to_dict()
    require(definitions.get("protocol_revision") == "1.1"
            and definitions.get("source_sha256") == P01_BINDINGS["1.1"][0],
            "P01.1 preparation-handoff source is required explicitly.",
            code="GEOMETRY_METADATA_P01_1_REQUIRED")
    extraction = extract_native_global_scalars(report, dictionary=dictionary,
                                              limits=limits).to_dict()
    # The existing extractor verifies every dictionary definition and observation,
    # preserves null reasons and performs the sole SI-metres -> um conversion.
    observations = extraction["observations"]
    pitch = []
    for axis, field in PITCH_FIELDS:
        rows = [row for row in observations if row["field_key"] == field]
        native = [row for row in rows if row["status"] != "DERIVED"]
        derived = [row for row in rows if row["status"] == "DERIVED"]
        require(len(native) == 1 and len(derived) <= 1,
                "Exact scalar lineage required.", code="GEOMETRY_METADATA_LINEAGE_INVALID")
        raw = native[0]
        converted = derived[0] if derived else None
        if raw["status"] != "PRESENT":
            state, reason, value = "UNAVAILABLE", raw["reason_code"], None
        elif converted is None:
            state, value = "DERIVATION_UNAVAILABLE", None
            reason = next(row["reason_code"] for row in extraction["coverage"]
                          if row["field_key"] == field)
            if reason is None:
                reason = "VERIFIED_UM_DERIVATION_UNAVAILABLE"
        else:
            require(converted["unit"] == "um" and converted["unit_status"] == "VERIFIED"
                    and raw["id"] in converted["dependency_ids"],
                    "Unit provenance must point to the exact native scalar.",
                    code="GEOMETRY_METADATA_LINEAGE_INVALID")
            if converted["value"] <= 0:
                state, reason, value = "NON_POSITIVE", "POSITIVE_NATIVE_PITCH_REQUIRED", None
            else:
                state, reason, value = "UNIT_VERIFIED_VALUE", None, converted["value"]
        pitch.append(dict(axis=axis, field_key=field, state=state, reason_code=reason,
                          pitch_um=value, native_observation=raw,
                          derived_observation=converted))

    body = report.to_dict()
    payload = body["payload"]
    source = payload["plan"]["source_plan"]
    capture = payload["result"]["metadata_capture"]
    z = [row for field in FILE_Z_FIELDS for row in observations if row["field_key"] == field]
    require(len(z) == len(FILE_Z_FIELDS), "Exact file-Z evidence required.")
    result = dict(
        schema_version="native-geometry-metadata-evidence/1",
        scope="NATIVE_PITCH_AND_FILE_Z_EVIDENCE_ONLY",
        namespace_id=source["namespace_id"], project_id=source["project_id"],
        source_fingerprint=source["source_fingerprint"],
        environment_kind=body["environment_kind"],
        source_revision_id=source["source_record"]["id"],
        source_registry_revision=source["registry_revision"],
        source_manifest_revision=source["source_manifest_revision"],
        source_plan_sha256=payload["result"]["source_plan_sha256"],
        input_artifact_id=body["artifact_id"],
        input_manifest_sha256=body["manifest_sha256"],
        input_payload_sha256=body["payload_sha256"],
        metadata_capture_sha256=payload["result"]["metadata_capture_sha256"],
        dictionary_sha256=definitions["dictionary_sha256"],
        protocol_revision=definitions["protocol_revision"],
        protocol_source_sha256=definitions["source_sha256"],
        native_header={key:capture[key] for key in (
            "axes", "native_sizes", "dimension_ranges", "selector", "mosaic",
            "shape_is_consistent", "pixel_type", "range_semantics", "coordinate_policy")},
        axis_pitch=pitch,
        file_z_specification=dict(scope="FILE_METADATA_NATIVE_VALUES",
            unit_policy="RETAIN_NATIVE_NO_POSITION_TO_UM_ORIGIN_CONVERSION",
            observations=z),
        field_definition_count=extraction["field_definition_count"],
        projection_field_count=len(PITCH_FIELDS)+len(FILE_Z_FIELDS),
        scalar_extractor_revision=extraction["extractor_revision"],
        scalar_coverage=extraction["coverage"],
        global_xml_status=extraction["global_xml_status"],
        global_xml_reason_code=extraction["global_xml_reason_code"],
        extraction_limits=limits.to_dict(),
        max_output_bytes=max_output_bytes,
        **FLAGS)
    serialized = canonical(result)
    require(len(serialized.encode()) <= max_output_bytes,
            "Full geometry metadata evidence exceeds explicit capacity.",
            code="GEOMETRY_METADATA_OUTPUT_LIMIT", status=413)
    return NativeGeometryMetadataEvidence(serialized)
