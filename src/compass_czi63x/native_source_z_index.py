"""P01 literal source-Z evidence from an independently bound saved native report.

This indexes captured metadata coordinates only. It does not construct a Grid,
interpret focus units, infer missing axes, or grant preparation/native IO.
"""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .native_geometry_metadata_view import NativeGeometryMetadataRequest
from .native_metadata_report_contract import NativeMetadataReportView

MAX_OUTPUT_BYTES = 1024 * 1024
MAX_CAPTURED_RECORDS = 100000


def _capacities(max_captured_records, max_output_bytes):
    require(type(max_captured_records) is int
            and 1 <= max_captured_records <= MAX_CAPTURED_RECORDS
            and type(max_output_bytes) is int and 1 <= max_output_bytes <= MAX_OUTPUT_BYTES,
            "Explicit bounded source-Z capture/output capacities required.",
            code="SOURCE_Z_INDEX_LIMIT_INVALID")


@dataclass(frozen=True)
class NativeSourceZIndexRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "metadata_request", "selector",
                       "max_captured_records", "max_output_bytes"})
        require(value["schema_version"] == "native-source-z-index-request/1",
                "Unsupported literal source-Z request.")
        # Reuse the accepted independent report/producer binding unchanged.
        NativeGeometryMetadataRequest.from_dict(value["metadata_request"])
        selector = value["selector"]
        require(type(selector) is dict and all(type(k) is str and len(k) == 1
                and k.isascii() and k.isupper() and k not in {"X", "Y", "Z"}
                and type(v) is int and -(2**63) <= v <= 2**63 - 1
                and (k != "M" or v >= 0)
                for k, v in selector.items()),
                "Explicit non-XY/Z native selector required; absent axes are not zero.",
                code="SOURCE_Z_INDEX_SELECTOR_INVALID")
        _capacities(value["max_captured_records"], value["max_output_bytes"])
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Source-Z request exceeds capacity.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)


def _index(report, selector, max_captured_records):
    data = report.to_dict()
    plan = data["payload"]["plan"]
    capture = data["payload"]["result"]["metadata_capture"]
    records = capture["subblocks"]
    require(len(records) <= max_captured_records,
            "Complete captured coordinate index exceeds explicit limit; no truncation.",
            code="SOURCE_Z_INDEX_CAPTURE_LIMIT", status=413)
    axes = set(capture["axes"])
    # M is a mosaic tile context, not necessarily a native dimension axis.
    # The accepted capture contract never invents an M dimension range.
    mosaic_context = {"M"} if capture["mosaic"] else set()
    expected = (axes - {"X", "Y", "Z"}) | mosaic_context
    coordinate_axes = axes | mosaic_context
    require(set(selector) == expected,
            "Every recorded non-XY/Z axis must be selected explicitly.",
            code="SOURCE_Z_INDEX_FULL_SELECTOR_REQUIRED", status=409)
    require(all(axis == "Z" or selector.get(axis) == value
                for axis, value in capture["selector"].items()),
            "Requested source-Z context lies outside original metadata selection.",
            code="SOURCE_Z_INDEX_SELECTION_OUTSIDE_CAPTURE", status=409)
    selected, unresolved, excluded = [], [], 0
    for record in records:
        coords = record["coordinates"]
        # A known mismatch excludes a row. Missing axes never acquire a default.
        if any(axis in coords and coords[axis] != value
               for axis, value in selector.items()):
            excluded += 1
            continue
        missing = sorted((expected | {"Z"}) - coords.keys())
        unexpected = sorted(coords.keys() - coordinate_axes)
        ref = dict(reader_record_index=record["reader_record_index"],
                   native_coordinates=coords, xml_utf8_sha256=record["xml"]["utf8_sha256"])
        if "Z" not in axes or missing or unexpected:
            unresolved.append(ref | dict(missing_axes=missing, unexpected_axes=unexpected,
                reason_code="CAPTURED_Z_AXIS_ABSENT" if "Z" not in axes
                            else "CAPTURED_COORDINATE_AXES_UNRESOLVED"))
            continue
        if any(axis in coords and coords[axis] != value
               for axis, value in capture["selector"].items()):
            unresolved.append(ref | dict(missing_axes=[], unexpected_axes=[],
                reason_code="CAPTURED_COORDINATES_CONFLICT_WITH_ORIGINAL_SELECTION"))
            continue
        # Compare actual dictionaries with recorded half-open ranges; never fill
        # gaps or expand a dimension range into fabricated acquired coordinates.
        matches = [i for i, row in enumerate(capture["dimension_ranges"])
                   if all(axis in row and row[axis][0] <= value < row[axis][1]
                          for axis, value in coords.items()
                          if axis not in mosaic_context)]
        selected.append(ref | dict(source_z=coords["Z"],
            matched_dimension_set_indices=matches,
            recorded_range_status="MATCHES_ONE_RECORDED_RANGE" if len(matches) == 1
                else "OUTSIDE_RECORDED_RANGES" if not matches
                else "AMBIGUOUS_RECORDED_RANGES"))
    range_context = any(all(axis in row and row[axis][0] <= value < row[axis][1]
                            for axis, value in selector.items()
                            if axis not in mosaic_context)
                        for row in capture["dimension_ranges"])
    require(range_context or selected or unresolved,
            "Requested context is outside every recorded range and captured candidate.",
            code="SOURCE_Z_INDEX_SELECTION_OUTSIDE_RECORDED_RANGES", status=409)
    by_z, by_coordinate = defaultdict(list), defaultdict(list)
    for row in selected:
        by_z[row["source_z"]].append(row["reader_record_index"])
        by_coordinate[canonical(row["native_coordinates"])].append(row["reader_record_index"])
    zs = sorted(by_z)
    gaps = [dict(after_source_z=a, before_source_z=b)
            for a, b in zip(zs, zs[1:]) if b > a + 1]
    duplicates = [dict(native_coordinates=json.loads(key), reader_record_indices=indices)
                  for key, indices in sorted(by_coordinate.items()) if len(indices) > 1]
    source = plan["source_plan"]
    return dict(schema_version="native-source-z-index-evidence/1",
        namespace_id=source["namespace_id"], project_id=source["project_id"],
        source_fingerprint=source["source_fingerprint"], environment_kind=data["environment_kind"],
        source_revision_id=source["source_record"]["id"],
        captured_registry_revision=source["registry_revision"],
        source_manifest_revision=source["source_manifest_revision"],
        input_artifact_id=data["artifact_id"], input_manifest_sha256=data["manifest_sha256"],
        input_payload_sha256=data["payload_sha256"],
        native_capture_sha256=data["payload"]["result"]["metadata_capture_sha256"],
        native_axes=capture["axes"], original_capture_selector=capture["selector"],
        requested_selector=selector, reported_dimension_ranges=capture["dimension_ranges"],
        total_captured_records=len(records), excluded_context_records=excluded,
        selected_record_count=len(selected), unresolved_record_count=len(unresolved),
        records=selected, unresolved_records=unresolved,
        recorded_source_z_indices=zs,
        records_by_source_z=[dict(source_z=z, reader_record_indices=by_z[z]) for z in zs],
        duplicate_coordinate_groups=duplicates, captured_index_gaps=gaps,
        index_continuity="NO_CAPTURED_Z" if not zs else "SINGLE_CAPTURED_Z" if len(zs) == 1
            else "GAPPED_CAPTURED_Z" if gaps else "CONTIGUOUS_CAPTURED_Z",
        coordinate_policy="EXACT_CAPTURED_DICTIONARIES_NO_ABSENT_AXIS_FILL",
        record_order="EXACT_CAPTURED_READER_RECORD_ORDER_NO_DEDUPLICATION",
        source_z_physical_coordinates="NOT_RESOLVED_BY_INDEX",
        focus_position_unit_interpretation="NOT_PERFORMED",
        focus_increment_scale_comparison="NOT_RUN",
        absolute_focus_as_relative_z_origin="NOT_PERFORMED",
        acquisition_support="NOT_ESTABLISHED_BY_METADATA_COORDINATES",
        physical_calibration="NOT_QUALIFIED", geometry_creation="NOT_PERFORMED",
        channel_target_mapping="NOT_RESOLVED_BY_BINARY_C",
        preparation_dispatch="NOT_GRANTED_BY_METADATA_EVIDENCE",
        current_source_freshness="NOT_REVALIDATED",
        captured_registry_as_current_cas="NOT_PERMITTED",
        source_io="NOT_RUN", pixel_read="NOT_RUN", mask_array_io="NOT_RUN",
        scientific_execution="NOT_RUN", biological_n="NOT_INFERRED")


@dataclass(frozen=True)
class NativeSourceZIndexView:
    data_json: str

    @classmethod
    def create(cls, *, request, report, dictionary):
        request = NativeSourceZIndexRequest.from_dict(request.to_dict())
        options = request.to_dict()
        anchor = NativeGeometryMetadataRequest.from_dict(options["metadata_request"])
        report = NativeMetadataReportView.from_dict(report.to_dict())
        anchor.require_report(report, dictionary=dictionary)
        value = dict(schema_version="native-source-z-index-view/1",
            workspace_revision=anchor.to_dict()["expected_workspace_revision"],
            request_sha256=sha256(request.data_json.encode()).hexdigest(),
            evidence=_index(report, options["selector"], options["max_captured_records"]))
        body = canonical(value)
        require(len(body.encode()) <= options["max_output_bytes"],
                "Complete source-Z view exceeds explicit output capacity; no truncation.",
                code="SOURCE_Z_INDEX_OUTPUT_LIMIT", status=413)
        return cls(body)

    @classmethod
    def from_dict(cls, value, *, request, report, dictionary):
        # Expectations come from the independent original request/report, not
        # from the reply, its selector, its context hash, or its admission flags.
        request = NativeSourceZIndexRequest.from_dict(request.to_dict())
        require(type(value) is dict, "Source-Z view object required.")
        body = canonical(value)
        require(len(body.encode()) <= request.to_dict()["max_output_bytes"],
                "Complete source-Z reply exceeds explicit capacity; no truncation.",
                code="SOURCE_Z_INDEX_OUTPUT_LIMIT", status=413)
        expected = cls.create(request=request, report=report, dictionary=dictionary)
        require(body == expected.data_json,
                "Source-Z reply differs from independently recomputed evidence.",
                code="SOURCE_Z_INDEX_VIEW_MISMATCH", status=409)
        return expected

    def to_dict(self):
        return json.loads(self.data_json)
