"""Controller-only recorded native proof input read; no raw/pixel/process IO."""
from hashlib import sha256
from types import SimpleNamespace
import sqlite3

from .contracts import ContractError, canonical, closed, require
from .sources import parse_json, SourceError
from .artifact_staging import read_regular, validate_ticket, MANIFEST_LIMIT
from .recorded_artifact_status import read_recorded_artifact_status
from .native_metadata_profile import FILENAME
from .native_metadata_report import read_native_metadata_report
from .native_metadata_report_contract import NativeMetadataReportView
from .job_attempt_view import RecordedAttemptPage, read_recorded_attempt_page
from .native_source_publication_contract import NativeSourcePublicationRequest, NativeSourcePublicationCandidate

ERROR = "SOURCE_PUBLICATION_STORAGE_INVALID"


def _read_source_publication_candidate(*, registry, artifacts, profile, request):
    request = NativeSourcePublicationRequest.from_dict(request.to_dict())
    v = request.to_dict()
    expected = v["expected_parent"]
    status = read_recorded_artifact_status(registry, expected["spec"]["metadata"]["id"],
        error_code=ERROR, unavailable_code="SOURCE_PUBLICATION_PARENT_UNAVAILABLE")
    require(status == expected, "Recorded COMMITTED native parent changed.",
        code="SOURCE_PUBLICATION_PARENT_CHANGED", status=409)
    try:
        row = registry.db.execute("SELECT spec,record FROM application_jobs WHERE id=?",
            (status["job_id"],)).fetchone()
        attempt = registry.db.execute(
            "SELECT body FROM application_attempts WHERE attempt_id=? AND job_id=? AND fencing_token=?",
            (status["attempt_id"], status["job_id"], status["fencing_token"])).fetchone()
    except sqlite3.OperationalError as error:
        raise ContractError("SOURCE_PUBLICATION_PRODUCER_UNAVAILABLE",
            "Recorded native producer/attempt unavailable.", status=409) from error
    require(row is not None and all(type(x) is str for x in row)
        and attempt is not None and type(attempt[0]) is str,
        "Exact strict TEXT producer/attempt required.",
        code="SOURCE_PUBLICATION_PRODUCER_UNAVAILABLE", status=409)
    original = parse_json(row[0].encode(), "native publication original JobSpec")
    record = parse_json(row[1].encode(), "native publication recorded JobRecord")
    require(original == v["original_job_spec"], "Recorded full original producer differs.",
        code="SOURCE_PUBLICATION_ORIGINALS_MISMATCH", status=409)
    # Existing reader only SELECTs rows and validates their complete recorded caps.
    jobs = SimpleNamespace(db=registry.db, spec=lambda jid: original, get=lambda jid: record)
    page = RecordedAttemptPage.from_dict(read_recorded_attempt_page(jobs, status["job_id"],
        after_fence=status["fencing_token"]-1, limit=1)["data"])
    directory = artifacts.root/"objects"/status["manifest_sha256"]
    try:
        raw = read_regular(directory/"manifest.json", limit=MANIFEST_LIMIT)
        manifest = parse_json(raw, "native publication manifest")
        closed(manifest, {"schema_version", "ticket", "files"})
        ticket = validate_ticket(manifest["ticket"])
        require(manifest["schema_version"] == "artifact-manifest/1"
            and canonical(manifest).encode() == raw and sha256(raw).hexdigest() == status["manifest_sha256"]
            and ticket["spec"] == status["spec"]
            and all(ticket[k] == status[k] for k in ("job_id", "attempt_id", "fencing_token")),
            "Committed native manifest/ticket differs.", code=ERROR, status=409)
        files = manifest["files"]
        require(isinstance(files, list) and len(files) == 1 and isinstance(files[0], dict),
            "Exactly one native metadata JSON required.", code=ERROR, status=409)
        item = files[0]
        closed(item, {"path", "size_bytes", "sha256"})
        require(item["path"] == FILENAME and type(item["size_bytes"]) is int
            and 0 < item["size_bytes"] <= status["spec"]["byte_limit"]
            and item["sha256"] == v["expected_payload_sha256"]
            and sha256(canonical(files).encode()).hexdigest() == status["descriptor"]["artifact"]["content_sha256"],
            "Exact native metadata JSON inventory required.", code=ERROR, status=409)
        report = NativeMetadataReportView.from_dict(read_native_metadata_report(artifacts, status))
        require(report.to_dict()["payload_size_bytes"] == item["size_bytes"],
            "Native report inventory size changed.", code=ERROR, status=409)
    except FileNotFoundError as error:
        raise ContractError("SOURCE_PUBLICATION_FILE_UNAVAILABLE",
            "Committed native metadata file unavailable.", status=409) from error
    return NativeSourcePublicationCandidate.create(request=request, report=report,
        job_record=record, attempts=page, profile=profile), report


def read_source_publication_candidate(*, registry, artifacts, profile, request):
    # Bad client originals remain input errors; malformed persisted proof is a
    # storage conflict and never a successful empty/verified source.
    request = NativeSourcePublicationRequest.from_dict(request.to_dict())
    try:
        return _read_source_publication_candidate(registry=registry, artifacts=artifacts,
            profile=profile, request=request)
    except ContractError as error:
        if error.status not in {400, 422}:
            raise
        raise ContractError(ERROR, "Stored native publication evidence is invalid.", status=409) from error
    except (SourceError, OSError, ValueError, TypeError, KeyError, RecursionError) as error:
        raise ContractError(ERROR, "Stored native publication evidence is unavailable or invalid.", status=409) from error
