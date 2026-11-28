"""Explicit historical copy SHA expectation for a PROVISIONAL source, never current proof.

This additive branch preserves the hashless declaration API. It supplies only
a declared comparison target to the existing separately admitted byte verifier.
"""
from dataclasses import dataclass
import json

from .contracts import canonical, closed, require
from .records import sha
from .queue_contract import hash_value
from .cached_source_declaration import (
    CachedSourceDeclarationRequest, prepare_cached_source_declaration, FLAGS, BODY_LIMIT)

HASH_FLAGS = FLAGS | dict(
    source_content_hash_kind="DECLARED_EXPECTATION_FROM_HISTORICAL_COPY_REPORT",
    byte_verification="NOT_RUN")


@dataclass(frozen=True)
class CachedSourceHashExpectationRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "declaration_request", "declared_expected_sha256"})
        require(value["schema_version"] == "cached-source-hash-expectation-request/1",
                "Unknown explicit cached hash expectation request.")
        declaration = CachedSourceDeclarationRequest.from_dict(value["declaration_request"])
        require(sha(value["declared_expected_sha256"])
                and value["declared_expected_sha256"] ==
                    declaration.to_dict()["location"]["expected_content_sha256"],
                "Explicit declared comparison hash must equal the exact historical copy report hash.",
                code="CACHED_SOURCE_EXPECTATION_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 262144, "Bounded complete expected-hash request required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())


def _parts(request):
    r = request.to_dict()
    base_request = CachedSourceDeclarationRequest.from_dict(r["declaration_request"])
    base = prepare_cached_source_declaration(base_request).to_dict()
    command = base["command"]
    command["payload"]["record"]["content_sha256"] = r["declared_expected_sha256"]
    provenance = json.loads(command["payload"]["reason"])
    provenance.update(schema_version="cached-source-hash-expectation-provenance/1",
        expected_hash_selection_sha256=request.sha256,
        declared_expected_sha256=r["declared_expected_sha256"],
        source_content_hash_kind=HASH_FLAGS["source_content_hash_kind"],
        byte_verification="NOT_RUN")
    command["payload"]["reason"] = canonical(provenance)
    require(len(canonical(command).encode()) <= BODY_LIMIT,
            "Complete declared expected-hash source command exceeds byte budget.",
            code="CACHED_SOURCE_COMMAND_BYTE_LIMIT")
    return base["path"], base["required_workspace_revision"], command


@dataclass(frozen=True)
class CachedSourceHashExpectationDraft:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "request_sha256", "method", "path",
            "required_workspace_revision", "command", "command_sha256"} | set(HASH_FLAGS))
        require(value["schema_version"] == "cached-source-hash-expectation-draft/1"
                and all(value[k] == v for k, v in HASH_FLAGS.items()),
                "A declared expected hash cannot grant current byte/format/import/science proof.")
        request = CachedSourceHashExpectationRequest.from_dict(value["request"])
        path, workspace, command = _parts(request)
        require(value["request_sha256"] == request.sha256 and value["method"] == "POST"
                and value["path"] == path and value["required_workspace_revision"] == workspace
                and value["command"] == command and value["command_sha256"] == hash_value(command),
                "Expected-hash draft differs from independent selection/source command.",
                code="CACHED_SOURCE_EXPECTATION_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 393216, "Bounded expected-hash draft required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())

    def require_request(self, request):
        request = CachedSourceHashExpectationRequest.from_dict(request.to_dict())
        checked = type(self).from_dict(self.to_dict())
        require(checked.to_dict()["request"] == request.to_dict(),
                "Independent explicit hash selection required; no response-derived expectation.",
                code="CACHED_SOURCE_EXPECTATION_MISMATCH", status=409)
        return self


def prepare_cached_source_hash_expectation(request):
    """Pure draft only; actual byte verification still needs a separately admitted job."""
    request = CachedSourceHashExpectationRequest.from_dict(request.to_dict())
    path, workspace, command = _parts(request)
    return CachedSourceHashExpectationDraft.from_dict(dict(
        schema_version="cached-source-hash-expectation-draft/1", request=request.to_dict(),
        request_sha256=request.sha256, method="POST", path=path,
        required_workspace_revision=workspace, command=command,
        command_sha256=hash_value(command), **HASH_FLAGS)).require_request(request)
