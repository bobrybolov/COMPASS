"""SELECT-only literal source-Z reader over independently bound metadata JSON."""
from .native_geometry_metadata_read import read_bound_native_metadata_report
from .native_geometry_metadata_view import NativeGeometryMetadataRequest
from .native_source_z_index import NativeSourceZIndexRequest, NativeSourceZIndexView


def read_native_source_z_index(*, profile, registry, artifacts, artifact_id,
                              request, dictionary, workspace_revision):
    request = NativeSourceZIndexRequest.from_dict(request.to_dict())
    anchor = NativeGeometryMetadataRequest.from_dict(request.to_dict()["metadata_request"])
    report = read_bound_native_metadata_report(profile=profile, registry=registry,
        artifacts=artifacts, artifact_id=artifact_id, request=anchor,
        dictionary=dictionary, workspace_revision=workspace_revision)
    return NativeSourceZIndexView.create(request=request, report=report,
                                        dictionary=dictionary).to_dict()
