"""Pure collection report validation; no source IO or acceptance authority."""
from hashlib import sha256

from .contracts import canonical, closed, require
from .records import sha
from .byte_io_profile import validate_success as validate_bytes
from .native_plane_contract import validate_plane_metadata
from .native_plane_collection_plan import NativePlaneCollectionPlan, OPERATION

SCHEMA = "native-plane-collection-observation/1"
REPORT_FILENAME = "native-plane-collection.json"
FLAGS = dict(raw_mutation="NOT_PERFORMED", preparation="NOT_RUN",
    xy512="NOT_APPLIED", mask_array_io="NOT_RUN", scientific_execution="NOT_RUN",
    physical_geometry="NOT_QUALIFIED", channel_role_mapping="NOT_RESOLVED",
    source_registration="NOT_PERFORMED", artifact_acceptance="NOT_PERFORMED",
    application_worker_admission="NOT_GRANTED",
    native_allocation_bound="EXTERNAL_ADMITTED_PROCESS_REQUIRED",
    freshness="CONTROLLER_CURRENT_PLAN_RECHECK_REQUIRED",
    coverage_scope="ONLY_EXPLICIT_ORDERED_PLANES_NOT_FULL_STACK_COVERAGE",
    staging="PRIVATE_TEMPORARY_UNCOMMITTED")


def member_filename(index):
    require(type(index) is int and 0 <= index < 256, "Bounded collection position required.")
    return "plane-%04d.u16" % index


def member_record(index, plan, metadata, *, payload_size, payload_sha256):
    metadata = validate_plane_metadata(plan, metadata)
    require(type(payload_size) is int and payload_size == metadata["array_nbytes"]
            and sha(payload_sha256), "Exact native member size and digest required.")
    return dict(index=index, plan_sha256=plan.plan_sha256,
        plane_metadata=metadata, plane_metadata_sha256=sha256(canonical(metadata).encode()).hexdigest(),
        storage=dict(filename=member_filename(index), dtype=metadata["dtype"],
            axes=metadata["returned_axes"], shape=[n for _, n in metadata["returned_shape"]],
            order="C", representation="NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST",
            size_bytes=payload_size, sha256=payload_sha256))


def validate_collection_success(plan, report):
    """Historical supplied evidence only; owned producer/current inputs are separate."""
    plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
    value = plan.to_dict()
    closed(report, set(FLAGS) | {"schema_version", "operation", "plan_sha256",
        "source_plan_sha256", "status", "reason", "byte_before", "byte_after",
        "members", "source_hash_io"})
    require(report["schema_version"] == SCHEMA and report["operation"] == OPERATION
            and report["status"] == "OBSERVED_NATIVE_PLANE_COLLECTION"
            and report["reason"] is None and report["plan_sha256"] == plan.plan_sha256
            and report["source_plan_sha256"] == plan.source_plan.plan_sha256
            and all(type(report[k]) is type(v) and report[k] == v for k, v in FLAGS.items()),
            "Exact collection binding/scope required; no qualification or admission.")
    for key in ("byte_before", "byte_after"):
        validate_bytes(plan.source_plan, report[key])
    require(all(report["byte_before"][k] == report["byte_after"][k]
                for k in ("observed_root_identity", "observed_file_identity")),
            "Source identity changed across the collection interval.",
            code="NATIVE_COLLECTION_SOURCE_CHANGED", status=409)
    plans = plan.sequence.plans()
    members = report["members"]
    require(isinstance(members, list) and len(members) == len(plans),
            "Complete ordered member evidence required; no partial publication.")
    for index, (original, member, expected) in enumerate(zip(plans, members, value["expected_planes"])):
        closed(member, {"index", "plan_sha256", "plane_metadata", "plane_metadata_sha256", "storage"})
        storage = member["storage"]
        require(isinstance(storage, dict), "Complete member storage record required.")
        closed(storage, {"filename", "dtype", "axes", "shape", "order", "representation", "size_bytes", "sha256"})
        recomputed = member_record(index, original, member["plane_metadata"],
            payload_size=storage["size_bytes"], payload_sha256=storage["sha256"])
        require(canonical(recomputed) == canonical(member)
                and storage["axes"] == expected["returned_axes"]
                and storage["dtype"] == expected["dtype"],
                "Member order, native axes, dtype or digest representation differs.",
                code="NATIVE_COLLECTION_MEMBER_MISMATCH", status=409)
    source_bytes = plan.source_plan.to_dict()["source_record"]["size_bytes"]
    require(canonical(report["source_hash_io"]) == canonical(dict(
                completed_full_passes=2, logical_bytes_read=2 * source_bytes,
                scope="DECLARED_SOURCE_HASH_READS_EXCLUDES_NATIVE_DECODER_IO")),
            "Source-hash accounting must name exactly two full logical passes.")
    report_size = len(canonical(report).encode())
    require(report_size <= value["max_report_bytes"]
            and report_size + sum(m["storage"]["size_bytes"] for m in members) <= value["max_staged_bytes"],
            "Complete collection exceeds explicit report/staged-byte capacity.",
            code="NATIVE_COLLECTION_OUTPUT_LIMIT", status=413)
    return report
