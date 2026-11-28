"""Pure native-plane report validation; no decoder, array or current-source IO.

Hashes here bind supplied metadata and declared byte observations. The array digest
cannot be recomputed without the discarded array; only a separately admitted owned
producer may attest it. This module never grants that admission.
"""
from hashlib import sha256
from .contracts import canonical, closed, require
from .records import sha
from .native_plane_operation import NativePlaneObservationPlan, OPERATION, ENVELOPE_BYTE_LIMIT

ERROR = "NATIVE_PLANE_REPORT_MISMATCH"
RESULT_FLAGS = {
    "schema_version": "declared-native-plane-observation/1",
    "operation": OPERATION,
    "status": "OBSERVED_NATIVE_PLANE",
    "reason": None,
    "native_array_state": "HASH_REPORTED_NO_ARRAY_EXPORT",
    "array_hash_representation": "NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST",
    "array_export": "NOT_PERFORMED",
    "source_registration": "NOT_PERFORMED",
    "raw_mutation": "NOT_PERFORMED",
    "pixel_read": "PERFORMED_NO_ARRAY_EXPORT",
    "preparation": "NOT_RUN",
    "mask_array_io": "NOT_RUN",
    "scientific_execution": "NOT_RUN",
    "physical_geometry": "NOT_QUALIFIED",
    "channel_role_mapping": "NOT_RESOLVED",
    "application_worker_admission": "NOT_IMPLEMENTED",
    "artifact_acceptance": "NOT_PERFORMED",
    "native_allocation_bound": "EXTERNAL_ADMITTED_PROCESS_REQUIRED",
    "freshness": "CONTROLLER_CURRENT_PLAN_RECHECK_REQUIRED",
}
METADATA_FLAGS = {
    "schema_version": "native-plane/1",
    "scope": "NATIVE_NONMOSAIC_GRAY16_SINGLE_PLANE",
    "array_writeable": False,
    "processing": "NOT_PERFORMED",
    "xy512": "NOT_APPLIED",
    "physical_transform": "NONE_ADDED",
    "scientific_execution": "NOT_RUN",
    "compression_codec_qualification": "NOT_ESTABLISHED_BY_HELPER",
    "application_worker_admission": "NOT_IMPLEMENTED",
    "native_allocation_bound": "EXTERNAL_ADMITTED_PROCESS_REQUIRED",
}


def _check(condition, message):
    require(condition, message, code=ERROR)


def _axis(value):
    return isinstance(value, str) and len(value) == 1 and "A" <= value <= "Z"


def validate_plane_metadata(plan, metadata):
    """Validate the exact preserved header, explicit selector and native output."""
    value = plan.to_dict()
    limits = value["plane_limits"]
    closed(metadata, set(METADATA_FLAGS) | {
        "environment_kind", "reader_identity", "source_header", "selector", "limits",
        "returned_axes", "returned_shape", "dtype", "array_nbytes",
        "predicted_native_plane_bytes"})
    _check(all(type(metadata[k]) is type(v) and metadata[k] == v
               for k, v in METADATA_FLAGS.items()), "Native plane scope flags differ.")
    _check(metadata["reader_identity"] == value["reader_identity"]
           and canonical(metadata["selector"]) == canonical(value["selector"])
           and canonical(metadata["limits"]) == canonical(limits)
           and metadata["environment_kind"] ==
               plan.source_plan.to_dict()["source_record"]["environment_kind"],
           "Native plane metadata differs from immutable request.")
    header = metadata["source_header"]
    closed(header, {"axes", "native_sizes", "dimension_ranges", "range_semantics",
                    "mosaic", "shape_is_consistent", "pixel_type"})
    axes, sizes = header["axes"], header["native_sizes"]
    _check(isinstance(axes, str) and bool(axes) and all(_axis(k) for k in axes)
           and len(axes) == len(set(axes)) and {"X", "Y"} <= set(axes)
           and "A" not in axes and header["mosaic"] is False
           and type(header["shape_is_consistent"]) is bool
           and header["pixel_type"] == "gray16"
           and header["range_semantics"] == "HALF_OPEN_START_END"
           and isinstance(sizes, list) and len(sizes) == len(axes)
           and all(type(n) is int and (n > 0 or n == -1) for n in sizes),
           "Native non-mosaic gray16 header required; preserve unknown native size -1.")
    selector = value["selector"]
    _check(set(selector) == set(axes) - {"X", "Y"},
           "Every present nonspatial native axis must be explicit.")
    ranges = header["dimension_ranges"]
    _check(isinstance(ranges, list) and 1 <= len(ranges) <= limits["max_dimension_sets"],
           "Native dimension set capacity differs.")
    for row in ranges:
        _check(isinstance(row, dict) and bool(row) and all(_axis(k) for k in row),
               "Native dimension ranges require named axes.")
        for pair in row.values():
            _check(isinstance(pair, list) and len(pair) == 2
                   and all(type(n) is int for n in pair) and pair[0] < pair[1],
                   "Native half-open ranges must preserve integer coordinates.")
    matches = [row for row in ranges
               if all(k in row and row[k][0] <= n < row[k][1] for k, n in selector.items())]
    _check(len(matches) == 1 and {"X", "Y"} <= matches[0].keys(),
           "One unambiguous selected native dimension set required.")
    row = matches[0]
    expected = {k: 1 for k in selector} | {
        "Y": row["Y"][1] - row["Y"][0], "X": row["X"][1] - row["X"][0]}
    shape = metadata["returned_shape"]
    _check(isinstance(shape, list) and len(shape) == len(axes)
           and all(isinstance(p, list) and len(p) == 2 and _axis(p[0])
                   and type(p[1]) is int and p[1] > 0 for p in shape),
           "Returned native shape must preserve all labelled axes.")
    returned_axes = "".join(p[0] for p in shape)
    _check(len(set(returned_axes)) == len(axes) and set(returned_axes) == set(axes)
           and metadata["returned_axes"] == returned_axes
           and all(n == expected[k] for k, n in shape),
           "Returned shape differs from selected native plane; no squeeze or transpose.")
    predicted = expected["X"] * expected["Y"] * 2
    _check(type(metadata["array_nbytes"]) is int
           and type(metadata["predicted_native_plane_bytes"]) is int
           and metadata["array_nbytes"] == metadata["predicted_native_plane_bytes"] == predicted
           and predicted <= limits["max_array_bytes"]
           and metadata["dtype"] in ("<u2", ">u2"),
           "Native gray16 byte count/dtype/output capacity mismatch.")
    _check(len(canonical(metadata).encode()) <= value["max_metadata_bytes"],
           "Native metadata exceeds explicit output capacity.")
    return metadata


def validate_native_plane_success(plan, result):
    """Pure validation only; owned producer/current source remain separate gates."""
    from .byte_io_profile import validate_success as validate_bytes
    plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
    value, source = plan.to_dict(), plan.source_plan.to_dict()
    closed(result, set(RESULT_FLAGS) | {
        "plan_sha256", "source_plan_sha256", "execution_generation", "namespace_id",
        "project_id", "source_fingerprint", "registry_revision", "source_manifest_revision",
        "source_revision_id", "environment_kind", "byte_before", "byte_after",
        "plane_metadata", "plane_metadata_sha256", "array_sha256"})
    _check(all(type(result[k]) is type(v) and result[k] == v
               for k, v in RESULT_FLAGS.items()), "Native plane result cannot confer admission or science.")
    _check(result["plan_sha256"] == plan.plan_sha256
           and result["source_plan_sha256"] == plan.source_plan.plan_sha256
           and result["execution_generation"] == value["execution_generation"]
           and all(result[k] == source[k] for k in (
               "namespace_id", "project_id", "source_fingerprint", "registry_revision",
               "source_manifest_revision"))
           and result["source_revision_id"] == source["source_record"]["id"]
           and result["environment_kind"] == source["source_record"]["environment_kind"],
           "Native plane result differs from its original plan and source.")
    for key in ("byte_before", "byte_after"):
        validate_bytes(plan.source_plan, result[key])
    _check(all(result["byte_before"][k] == result["byte_after"][k]
               for k in ("observed_root_identity", "observed_file_identity")),
           "Physical source identity changed between native stages.")
    metadata = validate_plane_metadata(plan, result["plane_metadata"])
    _check(sha(result["array_sha256"])
           and sha256(canonical(metadata).encode()).hexdigest() == result["plane_metadata_sha256"],
           "Native plane metadata/hash representation mismatch.")
    _check(len(canonical(result).encode()) <= value["max_metadata_bytes"] + ENVELOPE_BYTE_LIMIT,
           "Native plane observation envelope exceeds explicit capacity.")
    return result
