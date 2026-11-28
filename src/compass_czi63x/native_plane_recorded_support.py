"""Recorded metadata bounds for one explicit native-plane plan; no native/source IO.

A match is historical header compatibility, never acquired pixel coverage,
current source verification, process memory qualification or worker admission.
"""
from types import SimpleNamespace

from .contracts import canonical, identifier, require
from .artifact_storage_contract import ArtifactStorageStatus
from .queue_contract import JobSpec
from .native_metadata_report_contract import NativeMetadataReportView
from .native_metadata_profile import plan_from_spec, report_spec
from .native_plane_operation import NativePlaneObservationPlan

MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def recorded_native_plane_support(*, plane_plan, metadata_report,
        metadata_artifact_status, metadata_job_spec, max_output_bytes):
    """Bind an independent original job and committed artifact before inspecting ranges."""
    require(type(max_output_bytes) is int and 1 <= max_output_bytes <= MAX_OUTPUT_BYTES,
            "Explicit recorded-support response capacity required.")
    plane_plan = NativePlaneObservationPlan.from_dict(plane_plan.to_dict())
    view = NativeMetadataReportView.from_dict(metadata_report).to_dict()
    parent = ArtifactStorageStatus.from_dict(metadata_artifact_status).to_dict()
    job = JobSpec.from_dict(metadata_job_spec)
    spec = job.to_dict()
    original = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                                                    source_fingerprint=spec["source_fingerprint"]))
    expected = report_spec(original)
    descriptor = parent["descriptor"]
    require(parent["state"] == "COMMITTED" and parent["reason_code"] is None
            and parent["spec"] == expected
            and parent["manifest_sha256"] == view["manifest_sha256"]
            and parent["job_id"] == spec["id"]
            and identifier(parent["attempt_id"]) and len(parent["attempt_id"]) <= 256
            and type(parent["fencing_token"]) is int and 1 <= parent["fencing_token"] <= 2**63-1
            and descriptor is not None
            and descriptor["artifact"]["content_sha256"] == view["content_sha256"]
            and canonical(view["payload"]["plan"]) == original.data_json
            and view["task_spec_sha256"] == job.task_spec_sha256,
            "Recorded metadata report, independent artifact and original job differ.",
            code="NATIVE_PLANE_RECORDED_METADATA_BINDING_MISMATCH", status=409)
    request = plane_plan.to_dict()
    metadata_request = original.to_dict()
    require(plane_plan.source_plan.data_json == original.source_plan.data_json
            and request["reader_identity"] == metadata_request["reader_identity"],
            "Plane requires the same original byte plan and exact reader identity.",
            code="NATIVE_PLANE_RECORDED_METADATA_CONTEXT_MISMATCH", status=409)
    header = view["payload"]["result"]["metadata_capture"]
    selector = request["selector"]
    required = [axis for axis in header["axes"] if axis not in {"X", "Y"}]
    missing = [axis for axis in required if axis not in selector]
    unexpected = [axis for axis in selector if axis not in required]
    source = plane_plan.source_plan.to_dict()
    result = dict(schema_version="recorded-native-plane-support/1",
        plane_plan_sha256=plane_plan.plan_sha256, source_plan_sha256=plane_plan.source_plan.plan_sha256,
        namespace_id=source["namespace_id"], project_id=source["project_id"],
        source_fingerprint=source["source_fingerprint"],
        registry_revision=source["registry_revision"],
        source_manifest_revision=source["source_manifest_revision"],
        environment_kind=source["source_record"]["environment_kind"],
        metadata_provenance=dict(artifact_id=view["artifact_id"],
            manifest_sha256=view["manifest_sha256"], payload_sha256=view["payload_sha256"],
            metadata_plan_sha256=original.plan_sha256,
            producer={key:parent[key] for key in ("job_id", "attempt_id", "fencing_token")}),
        recorded_axes=header["axes"], recorded_pixel_type=header["pixel_type"],
        recorded_mosaic=header["mosaic"], recorded_metadata_selector=metadata_request["selector"],
        requested_selector=selector, required_nonspatial_axes=required,
        missing_explicit_axes=missing, unexpected_explicit_axes=unexpected,
        matched_dimension_set_indices=None, predicted_native_plane_bytes=None,
        predicted_byte_count_reason="NOT_COMPUTED_OUTSIDE_ONE_SUPPORTED_RECORDED_DIMENSION_SET",
        declared_max_array_bytes=request["plane_limits"]["max_array_bytes"],
        status="NOT_ESTABLISHED", reason_code=None,
        scope="ONLY_RECORDED_NATIVE_HEADER_NOT_SOURCE_PIXEL_OR_STACK_COVERAGE",
        current_source_freshness="NOT_REVALIDATED", current_reader_identity="NOT_REVALIDATED",
        actual_process_terminal="NOT_ESTABLISHED", admission="NOT_GRANTED",
        source_io="NOT_RUN", pixel_read="NOT_RUN", native_worker="NOT_RUN",
        source_registration="NOT_PERFORMED", array_delivery="NOT_INCLUDED",
        pixel_coverage="NOT_ESTABLISHED", physical_geometry="NOT_QUALIFIED",
        channel_role_mapping="NOT_RESOLVED", biological_n="NOT_INFERRED",
        scientific_qualification="NOT_RUN")

    def finish(status, reason):
        result.update(status=status, reason_code=reason)
        require(len(canonical(result).encode()) <= max_output_bytes,
                "Complete recorded plane support exceeds capacity; no truncation.",
                code="NATIVE_PLANE_RECORDED_SUPPORT_LIMIT", status=413)
        return result

    if any(selector.get(axis) != value for axis, value in metadata_request["selector"].items()):
        return finish("NOT_ESTABLISHED", "OUTSIDE_RECORDED_METADATA_SELECTION")
    if header["mosaic"]:
        return finish("UNSUPPORTED_BY_NATIVE_PLANE_ROUTE", "NATIVE_MOSAIC_PLANE_UNSUPPORTED")
    if header["pixel_type"] != "gray16" or "A" in header["axes"]:
        return finish("UNSUPPORTED_BY_NATIVE_PLANE_ROUTE", "NATIVE_PIXEL_TYPE_UNSUPPORTED")
    if missing or unexpected:
        return finish("EXPLICIT_SELECTOR_REQUIRED", "NATIVE_FULL_SELECTOR_REQUIRED")
    ranges = header["dimension_ranges"]
    if len(ranges) > request["plane_limits"]["max_dimension_sets"]:
        return finish("BLOCKED_BY_EXPLICIT_LIMIT", "RECORDED_DIMENSION_SET_LIMIT")
    matches = [index for index, row in enumerate(ranges)
               if all(axis in row and row[axis][0] <= value < row[axis][1]
                      for axis, value in selector.items())]
    result["matched_dimension_set_indices"] = matches
    if len(matches) != 1:
        return finish("NOT_ESTABLISHED", "NO_SINGLE_RECORDED_DIMENSION_SET_MATCH")
    dimensions = ranges[matches[0]]
    if not {"X", "Y"} <= dimensions.keys():
        return finish("NOT_ESTABLISHED", "RECORDED_XY_BOUNDS_UNAVAILABLE")
    width = dimensions["X"][1] - dimensions["X"][0]
    height = dimensions["Y"][1] - dimensions["Y"][0]
    require(width > 0 and height > 0, "Positive recorded native XY bounds required.")
    # Exact gray16 storage arithmetic only, matching the existing native route.
    result["predicted_native_plane_bytes"] = width * height * 2
    result["predicted_byte_count_reason"] = None
    if result["predicted_native_plane_bytes"] > request["plane_limits"]["max_array_bytes"]:
        return finish("BLOCKED_BY_EXPLICIT_LIMIT", "NATIVE_PLANE_BYTE_LIMIT")
    return finish("MATCHES_RECORDED_NATIVE_HEADER", None)
