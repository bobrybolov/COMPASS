"""Committed collection metadata reader; SELECT only, never arrays/CZI/reconcile."""
from hashlib import sha256
import sqlite3

from .contracts import ContractError, canonical, closed, identifier, require
from .sources import parse_json
from .artifact_staging import read_json_payload, read_regular, MANIFEST_LIMIT, validate_ticket
from .recorded_artifact_status import read_recorded_artifact_status
from .queue_contract import JobSpec
from .native_plane_collection_profile import PLAN_FILENAME, MAX_PLAN_BYTES, collection_spec
from .native_plane_collection_contract import REPORT_FILENAME
from .native_plane_collection_plan import NativePlaneCollectionPlan
from .native_plane_collection_view import (NativeCollectionHeaderRequest, collection_header_data)

ERROR = "NATIVE_COLLECTION_HEADER_READ_MISMATCH"


def _json(path, limit):
    try:
        size = path.stat(follow_symlinks=False).st_size
    except FileNotFoundError as error:
        raise ContractError("NATIVE_COLLECTION_METADATA_MISSING",
                            "Recorded collection metadata file missing.",status=409) from error
    require(size <= limit,
        "Complete collection metadata exceeds explicit capacity; no truncation.",
        code="NATIVE_COLLECTION_HEADER_OUTPUT_LIMIT",status=413,category="RESOURCE")
    raw = read_json_payload(path,limit=limit)
    value = parse_json(raw,"committed collection metadata")
    require(canonical(value).encode() == raw,"Canonical collection metadata required.",code=ERROR,status=409)
    return value,raw



def read_recorded_collection_status(registry, artifact_id):
    """Compatibility entry: recorded state only, no payload or reconciliation."""
    return read_recorded_artifact_status(registry, artifact_id, error_code=ERROR,
        unavailable_code="NATIVE_COLLECTION_STORAGE_UNAVAILABLE")


def read_native_collection_header(*,profile,registry,artifacts,artifact_id,request,workspace_revision):
    request = NativeCollectionHeaderRequest.from_dict(request.to_dict())
    options = request.to_dict()
    require(options["namespace_id"] == profile.project_id
        and options["source_fingerprint"] == profile.source_fingerprint
        and options["environment_kind"] == registry.environment_kind
        and options["expected_workspace_revision"] == workspace_revision,
        "Collection recipient/source/workspace differs.",code=ERROR,status=409)
    status = read_recorded_collection_status(registry,artifact_id)
    require(status["state"] == "COMMITTED","Collection is not committed.",
        code="NATIVE_COLLECTION_NOT_COMMITTED",status=409)
    require(status["spec"]["metadata"]["format"] == "raw-native-plane-collection/1"
        and status["spec"]["metadata"]["role"] == "RAW_NATIVE","Exact collection format required.",
        code="NATIVE_COLLECTION_FORMAT_UNSUPPORTED",status=501)
    require(status["manifest_sha256"] == options["expected_manifest_sha256"]
        and status["descriptor"]["artifact"]["content_sha256"] == options["expected_content_sha256"]
        and status["spec"] == collection_spec(NativePlaneCollectionPlan.from_dict(options["original_plan"])),
        "Collection differs from independent artifact/spec.",code=ERROR,status=409)
    try:
        row = registry.db.execute("SELECT spec FROM application_jobs WHERE id=?",(status["job_id"],)).fetchone()
    except sqlite3.OperationalError as error:
        raise ContractError("NATIVE_COLLECTION_PRODUCER_UNAVAILABLE","Original producer unavailable.",status=409) from error
    require(row is not None,"Original collection producer missing.",
        code="NATIVE_COLLECTION_PRODUCER_UNAVAILABLE",status=409)
    require(type(row[0]) is str,"Original producer must be strict SQLite TEXT.",
        code="NATIVE_COLLECTION_PRODUCER_INVALID",status=409)
    original = JobSpec.from_dict(parse_json(row[0].encode("utf-8"),"original collection JobSpec")).to_dict()
    require(original == options["original_job_spec"],"Independent original producer differs.",code=ERROR,status=409)
    directory = artifacts.root/"objects"/status["manifest_sha256"]
    try:
        manifest_raw = read_regular(directory/"manifest.json",limit=MANIFEST_LIMIT)
    except FileNotFoundError as error:
        raise ContractError("NATIVE_COLLECTION_METADATA_MISSING",
                            "Recorded collection manifest missing.",status=409) from error
    manifest = parse_json(manifest_raw,"collection manifest")
    closed(manifest,{"schema_version","ticket","files"})
    ticket = validate_ticket(manifest["ticket"])
    require(manifest["schema_version"] == "artifact-manifest/1"
        and canonical(manifest).encode() == manifest_raw
        and sha256(manifest_raw).hexdigest() == status["manifest_sha256"]
        and ticket["spec"] == status["spec"]
        and all(ticket[k] == status[k] for k in ("job_id","attempt_id","fencing_token")),
        "Committed manifest/ticket/producer changed.",code=ERROR,status=409)
    cap = options["max_output_bytes"]
    plan_value,_ = _json(directory/PLAN_FILENAME,min(cap,MAX_PLAN_BYTES))
    require(plan_value == options["original_plan"],"Stored original plan changed.",code=ERROR,status=409)
    report,_ = _json(directory/REPORT_FILENAME,min(cap,plan_value["max_report_bytes"]))
    view = collection_header_data(status=status,original_job_spec=original,report=report,
        inventory=manifest["files"],workspace_revision=workspace_revision,max_output_bytes=cap)
    return view.require_request(request).to_dict()

