"""SELECT-only recorded native metadata view reader; no ArtifactStore.get or raw IO."""
from hashlib import sha256
import sqlite3

from .contracts import ContractError, canonical, closed, identifier, require
from .sources import parse_json, SourceError
from .artifact_staging import read_regular, validate_ticket, MANIFEST_LIMIT
from .recorded_artifact_status import read_recorded_artifact_status
from .queue_contract import JobSpec
from .native_metadata_profile import FILENAME, plan_from_spec
from .native_metadata_report import read_native_metadata_report
from .native_metadata_report_contract import NativeMetadataReportView
from .native_geometry_metadata_view import NativeGeometryMetadataRequest, NativeGeometryMetadataView

ERROR="GEOMETRY_METADATA_STORAGE_INVALID"

def read_bound_native_metadata_report(*, profile, registry, artifacts, artifact_id,
                                  request, dictionary, workspace_revision):
    request=NativeGeometryMetadataRequest.from_dict(request.to_dict())
    options=request.to_dict()
    require(identifier(artifact_id) and artifact_id==options["expected_parent"]["spec"]["metadata"]["id"]
        and options["namespace_id"]==profile.project_id
        and options["source_fingerprint"]==profile.source_fingerprint
        and options["environment_kind"]==registry.environment_kind
        and options["expected_workspace_revision"]==workspace_revision,
        "Geometry metadata recipient/workspace/independent parent differs.",
        code="GEOMETRY_METADATA_CONTEXT_MISMATCH",status=409)
    status=read_recorded_artifact_status(registry,artifact_id,error_code=ERROR,
        unavailable_code="GEOMETRY_METADATA_STORAGE_UNAVAILABLE")
    # expected_parent was already validated as an exact native-metadata REPORT.
    # A RAW_NATIVE array artifact cannot pass this comparison before any file IO.
    require(status==options["expected_parent"],"Recorded native metadata parent changed.",
        code="GEOMETRY_METADATA_PARENT_CHANGED",status=409)
    try:
        row=registry.db.execute("SELECT spec FROM application_jobs WHERE id=?",(status["job_id"],)).fetchone()
    except sqlite3.OperationalError as error:
        raise ContractError("GEOMETRY_METADATA_PRODUCER_UNAVAILABLE",
            "Original recorded native metadata producer unavailable.",status=409) from error
    require(row is not None and type(row[0]) is str,
        "Original native metadata producer requires strict SQLite TEXT.",
        code="GEOMETRY_METADATA_PRODUCER_UNAVAILABLE",status=409)
    original=JobSpec.from_dict(parse_json(row[0].encode(),"original native metadata JobSpec")).to_dict()
    require(original==options["original_job_spec"],
        "Recorded producer differs from independent original.",
        code="GEOMETRY_METADATA_ORIGINALS_MISMATCH",status=409)
    plan=plan_from_spec(original,profile)
    require(plan.to_dict()==options["original_native_plan"],"Original native metadata plan differs.",
        code="GEOMETRY_METADATA_ORIGINALS_MISMATCH",status=409)

    directory=artifacts.root/"objects"/status["manifest_sha256"]
    try:
        manifest_raw=read_regular(directory/"manifest.json",limit=MANIFEST_LIMIT)
    except FileNotFoundError as error:
        raise ContractError("GEOMETRY_METADATA_FILE_MISSING","Recorded metadata manifest missing.",
                            status=409) from error
    manifest=parse_json(manifest_raw,"native metadata manifest")
    closed(manifest,{"schema_version","ticket","files"})
    ticket=validate_ticket(manifest["ticket"])
    require(manifest["schema_version"]=="artifact-manifest/1"
        and canonical(manifest).encode()==manifest_raw
        and sha256(manifest_raw).hexdigest()==status["manifest_sha256"]
        and ticket["spec"]==status["spec"]
        and all(ticket[k]==status[k] for k in ("job_id","attempt_id","fencing_token")),
        "Committed native metadata manifest/ticket changed.",code=ERROR,status=409)
    files=manifest["files"]
    require(isinstance(files,list) and len(files)==1 and isinstance(files[0],dict),
        "Exactly one metadata JSON payload required.",code=ERROR,status=409)
    item=files[0]
    closed(item,{"path","size_bytes","sha256"})
    require(item["path"]==FILENAME and type(item["size_bytes"]) is int
        and 0<item["size_bytes"]<=status["spec"]["byte_limit"]
        and item["sha256"]==options["expected_payload_sha256"]
        and sha256(canonical(files).encode()).hexdigest()==status["descriptor"]["artifact"]["content_sha256"],
        "Metadata JSON inventory differs from independent payload binding.",code=ERROR,status=409)
    try:
        report=NativeMetadataReportView.from_dict(read_native_metadata_report(artifacts,status))
    except FileNotFoundError as error:
        raise ContractError("GEOMETRY_METADATA_FILE_MISSING","Recorded metadata JSON missing.",
                            status=409) from error
    except (ContractError, SourceError) as error:
        if getattr(error, "status", None) == 413:
            raise
        raise ContractError(ERROR, "Recorded metadata JSON failed integrity/format validation.",
                            status=409) from error
    require(report.to_dict()["payload_size_bytes"]==item["size_bytes"],
        "Metadata payload byte length differs from committed inventory.",code=ERROR,status=409)
    request.require_report(report,dictionary=dictionary)
    return report


def read_native_geometry_metadata(*, profile, registry, artifacts, artifact_id,
                                  request, dictionary, workspace_revision):
    report = read_bound_native_metadata_report(profile=profile, registry=registry,
        artifacts=artifacts, artifact_id=artifact_id, request=request,
        dictionary=dictionary, workspace_revision=workspace_revision)
    return NativeGeometryMetadataView.create(request=request, report=report,
        dictionary=dictionary).to_dict()
