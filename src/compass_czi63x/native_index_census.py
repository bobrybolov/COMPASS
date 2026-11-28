"""P01 saved metadata index census; never acquired-pixel coverage or scientific QC.

Cartesian bounds are an explicit audit reference, not evidence of intended dense
acquisition. No absent axes/coordinates are filled, records removed or raw opened.
"""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
import json
from math import prod
from .contracts import canonical,closed,require
from .native_metadata_report_contract import NativeMetadataReportView

@dataclass(frozen=True)
class NativeIndexCensusLimits:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        bounds=dict(max_expected_coordinates=1000000,max_range_sets=100000,max_output_bytes=8*1024*1024)
        closed(value,set(bounds))
        require(all(type(value[k]) is int and 1<=value[k]<=bound for k,bound in bounds.items()),
                "Explicit finite native index census capacities required.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)


@dataclass(frozen=True)
class NativeIndexCensus:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)


def census_saved_native_index(report,*,limits):
    data=NativeMetadataReportView.from_dict(report.to_dict()).to_dict()
    limits=NativeIndexCensusLimits.from_dict(limits.to_dict()).to_dict()
    result=data["payload"]["result"];capture=result["metadata_capture"]
    source=data["payload"]["plan"]["source_plan"]
    axes=[axis for axis in capture["axes"] if axis not in {"X","Y"}]
    blockers=[]
    if capture["mosaic"]:blockers.append("MOSAIC_EXPECTED_INDEX_LAYOUT_NOT_QUALIFIED")
    if any(axis in {"M","A"} for axis in axes):blockers.append("TILE_OR_COMPONENT_INDEX_LAYOUT_NOT_QUALIFIED")
    if not {"C","Z"}<=set(axes):blockers.append("EXPLICIT_C_Z_INDEX_AXES_REQUIRED")
    selector=capture["selector"]
    ranges=capture["dimension_ranges"]
    require(len(ranges)<=limits["max_range_sets"],"Native range-set census capacity exceeded.",
            code="NATIVE_INDEX_CENSUS_RANGE_LIMIT",status=413)
    catalog=[]
    for index,group in enumerate(ranges):
        complete=set(axes)<=set(group)
        if not complete:blockers.append("DIMENSION_SET_MISSING_NATIVE_AXIS_RANGE")
        selected={a: ([selector[a],selector[a]+1] if a in selector and group[a][0]<=selector[a]<group[a][1] else
                      [selector[a],selector[a]] if a in selector else group[a]) for a in axes} if complete else None
        catalog.append(dict(range_set_index=index,dimension_ranges=group,selected_index_ranges=selected,
            cartesian_coordinate_count=prod(selected[a][1]-selected[a][0] for a in axes) if complete else None))
    raw_groups=defaultdict(list);invalid=[]
    for record in capture["subblocks"]:
        coordinates=record["coordinates"]
        raw_groups[canonical(coordinates)].append(record["reader_record_index"])
        if set(coordinates)!=set(axes):
            invalid.append(dict(reader_record_index=record["reader_record_index"],
                coordinates=coordinates,reason_code="METADATA_COORDINATE_AXES_DIFFER_FROM_NATIVE_AXES"))
    duplicates=[dict(coordinates=json.loads(key),reader_record_indices=indices)
        for key,indices in sorted(raw_groups.items()) if len(indices)>1]
    expected=None;overlap=[];missing=unexpected=None;matched=None
    if not blockers:
        # Bound enumerated work before allocation, including overlapping ranges.
        count=sum(row["cartesian_coordinate_count"] for row in catalog)
        require(count<=limits["max_expected_coordinates"],"Native Cartesian index audit capacity exceeded.",
                code="NATIVE_INDEX_CENSUS_COORDINATE_LIMIT",status=413)
        expected=defaultdict(list)
        for index,row in enumerate(catalog):
            group=row["selected_index_ranges"]
            for values in product(*(range(*group[a]) for a in axes)):
                expected[values].append(index)
        overlap=[dict(coordinates=dict(zip(axes,key)),range_set_indices=indices)
                 for key,indices in sorted(expected.items()) if len(indices)>1]
        if not invalid:
            observed={tuple(json.loads(key)[a] for a in axes) for key in raw_groups}
            missing=[dict(zip(axes,key)) for key in sorted(expected.keys()-observed)]
            unexpected=[dict(zip(axes,key)) for key in sorted(observed-expected.keys())]
            matched=len(observed&expected.keys())
    if invalid:blockers.append("METADATA_COORDINATE_AXES_INCOMPLETE_OR_EXTRA")
    status=("UNSUPPORTED_INDEX_COMPARISON" if blockers else
            "AMBIGUOUS_RANGE_SETS" if overlap else
            "DIFFERS_FROM_CARTESIAN_METADATA_BOUNDS" if duplicates or missing or unexpected else
            "MATCHES_CARTESIAN_METADATA_BOUNDS")
    output=dict(schema_version="native-index-support-census/1",
        comparison_reference="CARTESIAN_NATIVE_RANGES_AUDIT_ONLY_NOT_ACQUIRED_PIXEL_SUPPORT",
        input_artifact_id=data["artifact_id"],input_payload_sha256=data["payload_sha256"],
        input_manifest_sha256=data["manifest_sha256"],native_capture_sha256=result["metadata_capture_sha256"],
        source_fingerprint=source["source_fingerprint"],source_revision_id=source["source_record"]["id"],
        environment_kind=data["environment_kind"],nonspatial_axes=axes,selector=selector,status=status,
        layout_blockers=sorted(set(blockers)),range_sets=catalog,
        metadata_record_count=len(capture["subblocks"]),observed_unique_coordinate_count=len(raw_groups),
        duplicate_coordinate_count=len(duplicates),duplicate_excess_record_count=sum(len(x["reader_record_indices"])-1 for x in duplicates),
        duplicate_groups=duplicates,invalid_coordinate_records=invalid,
        expected_cartesian_coordinate_count=None if expected is None else len(expected),
        matched_unique_coordinate_count=matched,
        missing_cartesian_coordinates=missing,unexpected_cartesian_coordinates=unexpected,
        range_set_overlap_groups=overlap,limits=limits,read_scope="SAVED_REPORT_ONLY",
        source_freshness="NOT_REVALIDATED",pixel_coverage="NOT_ESTABLISHED",
        physical_geometry="NOT_QUALIFIED",biological_n="NOT_INFERRED",
        raw_czi_io="NOT_RUN",mask_modification="NOT_RUN",scientific_execution="NOT_RUN")
    body=canonical(output)
    require(len(body.encode())<=limits["max_output_bytes"],"Native index census output capacity exceeded.",
            code="NATIVE_INDEX_CENSUS_OUTPUT_LIMIT",status=413)
    return NativeIndexCensus(body)
