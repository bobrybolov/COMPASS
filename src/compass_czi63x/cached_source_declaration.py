"""Pure recorded-cache -> PROVISIONAL source declaration, never an import/read grant.

The generic source-registration command is still an administrative declaration.
Structured provenance is stored unchanged in its existing immutable reason field.
Neither this adapter nor the resulting command verifies current cached bytes.
"""
from dataclasses import dataclass
import json
from urllib.parse import quote

from .contracts import canonical, closed, identifier, require, text, validate_command
from .records import sha
from .queue_contract import hash_value
from .source_contract import RawSourceRecord
from .input_copy_profile import InputCopyTask
from .input_copy_location_contract import InputCopyLocation, InputCopyLocationRequest

FLAGS = dict(submission="NOT_SUBMITTED", source_registration="NOT_PERFORMED",
    registry_revision_freshness="NOT_REVALIDATED",
    workspace_freshness="RECORDED_ORIGINAL_NOT_REVALIDATED",
    cache_location_freshness="RECORDED_OBSERVATION_NOT_REVALIDATED",
    cache_content_freshness="NOT_REVALIDATED", original_source_freshness="NOT_REVALIDATED",
    native_format_validation="NOT_RUN", reader_identity="INTENDED_NOT_EXECUTED",
    biological_assignment="ORIGINAL_PLAN_NOT_VERIFIED_BY_ADAPTER",
    import_admission="NOT_GRANTED", source_array_access="NOT_GRANTED",
    mask_array_access="NOT_GRANTED", scientific_execution="NOT_RUN")
BODY_LIMIT = 65536


@dataclass(frozen=True)
class CachedSourceDeclarationRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "copy_task", "location_request", "location",
            "biological_project_id", "expected_registry_revision", "source_revision_id",
            "source_registry_id", "intended_reader", "command_id", "reason"})
        require(value["schema_version"] == "cached-source-declaration-request/1",
                "Unknown cached-source declaration request.")
        task = InputCopyTask.from_dict(value["copy_task"])
        original = InputCopyLocationRequest.from_dict(value["location_request"])
        location = InputCopyLocation.from_dict(value["location"]).require_original(original, task)
        require(value["biological_project_id"] == original.to_dict()["biological_project_id"],
                "Cached source cannot change biological project.",
                code="CACHED_SOURCE_ORIGINAL_MISMATCH", status=409)
        require(all(identifier(value[k]) for k in ("source_revision_id", "source_registry_id",
                    "command_id")) and sha(value["expected_registry_revision"])
                and text(value["reason"]), "Explicit source IDs, registry CAS, command and reason required.")
        closed(value["intended_reader"], {"name", "version"})
        require(all(text(value["intended_reader"][k]) for k in ("name", "version")),
                "Explicit intended reader name/version required; no default or executed claim.")
        body = canonical(value)
        require(len(body.encode()) <= 262144, "Bounded complete cached-source request required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())


def _command(request):
    r = request.to_dict()
    location = r["location"]
    observed = location["location"]
    identity = observed["file_identity"]
    # Historical copy hash is provenance only. A provisional source has no verified hash/receipt.
    record = RawSourceRecord.from_dict(dict(schema_version="raw-source/1",
        id=r["source_revision_id"], registry_id=r["source_registry_id"],
        relative_path=observed["relative_path"], locator=observed["absolute_path"],
        size_bytes=identity["size_bytes"], mtime_ns=identity["mtime_ns"],
        content_sha256=None, read_status="PROVISIONAL", read_receipt_id=None,
        reason_code="CACHED_BYTES_REQUIRE_FRESH_READER_PROOF",
        reader=r["intended_reader"],
        environment_kind=r["location_request"]["environment_kind"])).to_dict()
    provenance = dict(schema_version="cached-source-declaration-provenance/1",
        user_reason=r["reason"], declaration_request_sha256=request.sha256,
        biological_project_id=r["biological_project_id"], copy_task=r["copy_task"],
        original_location_request=r["location_request"],
        recorded_location_sha256=hash_value(location), recorded_cache_metadata=observed,
        recorded_copy_content_sha256=location["expected_content_sha256"],
        hash_status="HISTORICAL_COPY_REPORT_NOT_CURRENT_SOURCE_PROOF",
        intended_reader=r["intended_reader"], registry_status="DECLARED_NOT_READER_VERIFIED",
        **{k: v for k, v in FLAGS.items() if k not in {"submission", "source_registration"}})
    command = dict(command_id=r["command_id"], expected_revision=r["expected_registry_revision"],
        environment_kind=record["environment_kind"],
        payload=dict(record=record, reason=canonical(provenance)))
    validate_command(command)
    # Existing API has this bound. Refuse oversized complete lineage rather than discard/truncate it.
    require(len(canonical(command).encode()) <= BODY_LIMIT,
            "Complete cached-source provenance exceeds source-command byte budget.",
            code="CACHED_SOURCE_COMMAND_BYTE_LIMIT")
    return command


@dataclass(frozen=True)
class CachedSourceDeclarationDraft:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "request_sha256", "method", "path",
            "command", "command_sha256", "required_workspace_revision"} | set(FLAGS))
        require(value["schema_version"] == "cached-source-declaration-draft/1"
                and all(value[k] == v for k, v in FLAGS.items()),
                "Cached-source draft cannot promote read/import/execution claims.")
        request = CachedSourceDeclarationRequest.from_dict(value["request"])
        command = _command(request)
        path = "/v1/projects/" + quote(request.to_dict()["biological_project_id"], safe="") + "/source-revisions"
        require(value["request_sha256"] == request.sha256 and value["method"] == "POST"
                and value["required_workspace_revision"] == request.to_dict()["location_request"]["expected_workspace_revision"]
                and value["path"] == path and value["command"] == command
                and value["command_sha256"] == hash_value(command),
                "Source declaration differs from exact original task/location/IDs/reader/CAS.",
                code="CACHED_SOURCE_ORIGINAL_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 393216, "Bounded complete cached-source draft required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())

    def require_request(self, request):
        request = CachedSourceDeclarationRequest.from_dict(request.to_dict())
        checked = type(self).from_dict(self.to_dict())
        require(checked.to_dict()["request"] == request.to_dict(),
                "Independent cached-source request required; no response-derived rebinding.",
                code="CACHED_SOURCE_ORIGINAL_MISMATCH", status=409)
        return self


def prepare_cached_source_declaration(request):
    """Build only; no filesystem, API, registry, copy, hash, decoder or worker calls."""
    request = CachedSourceDeclarationRequest.from_dict(request.to_dict())
    command = _command(request)
    return CachedSourceDeclarationDraft.from_dict(dict(schema_version="cached-source-declaration-draft/1",
        request=request.to_dict(), request_sha256=request.sha256, method="POST",
        path="/v1/projects/" + quote(request.to_dict()["biological_project_id"], safe="") + "/source-revisions",
        command=command, command_sha256=hash_value(command),
        required_workspace_revision=request.to_dict()["location_request"]["expected_workspace_revision"],
        **FLAGS)).require_request(request)
