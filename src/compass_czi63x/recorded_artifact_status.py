"""Recorded artifact state over an existing DB connection; SELECT only, no file IO.

This reports recorded state, not current payload integrity or lifecycle admission.
Every format-specific consumer must independently check format, provenance and bytes.
"""
import sqlite3

from .contracts import ContractError, identifier, require
from .sources import parse_json
from .artifact_staging import validate_ticket
from .artifact_storage_contract import ArtifactStorageStatus

def read_recorded_artifact_status(registry, artifact_id, *, error_code, unavailable_code):
    require(identifier(artifact_id), "Exact artifact ID required.")
    try:
        row = registry.db.execute(
            "SELECT ticket,state,manifest_sha256,descriptor,reason FROM artifact_reservations WHERE artifact_id=?",
            (artifact_id,)).fetchone()
    except sqlite3.OperationalError as error:
        raise ContractError(unavailable_code, "Recorded artifact storage unavailable.", status=409) from error
    require(row is not None, "Recorded artifact not found.", code="ARTIFACT_NOT_FOUND", status=404)
    ticket_raw,state,manifest,descriptor_raw,reason = row
    require(type(ticket_raw) is str and (descriptor_raw is None or type(descriptor_raw) is str),
            "Recorded storage requires strict SQLite TEXT.", code=error_code,status=409)
    ticket = validate_ticket(parse_json(ticket_raw.encode("utf-8"),"recorded artifact ticket"))
    require(state != "COMMITTED" or type(descriptor_raw) is str,
            "Recorded committed descriptor missing.", code=error_code,status=409)
    descriptor = None if state != "COMMITTED" else parse_json(
        descriptor_raw.encode("utf-8"),"recorded artifact descriptor")
    return ArtifactStorageStatus.from_dict(dict(schema_version="artifact-storage/1",
        spec=ticket["spec"],attempt_id=ticket["attempt_id"],job_id=ticket["job_id"],
        fencing_token=ticket["fencing_token"],state=state,manifest_sha256=manifest,
        descriptor=descriptor,reason_code=reason)).to_dict()
