"""Read back one exact administrative source command; no retry, rebase or source IO."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, require, validate_command
from .records import sha
from .queue_contract import hash_value
from .source_contract import RawSourceRecord

FLAGS = dict(effect_scope="ADMINISTRATIVE_SOURCE_REGISTRY_ONLY",
    query_effect="READ_ONLY_NO_RETRY_NO_REBASE", current_source_state="NOT_REVALIDATED",
    source_read_verification="NOT_VERIFIED", source_freshness="NOT_REVALIDATED",
    source_registration_effect="NOT_PERFORMED_BY_QUERY",
    worker_dispatch="NOT_PERFORMED_BY_QUERY", resource_admission="NOT_GRANTED",
    native_format_validation="NOT_RUN", scientific_execution="NOT_RUN",
    source_array_access="NOT_GRANTED", mask_array_access="NOT_GRANTED")


@dataclass(frozen=True)
class SourceCommandReceiptRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
            "biological_project_id", "source_revision_id", "expected_workspace_revision",
            "original_source_command", "expected_source_command_sha256"})
        require(value["schema_version"] == "source-command-receipt-request/1"
                and all(identifier(value[k]) for k in ("namespace_id", "biological_project_id", "source_revision_id"))
                and isinstance(value["environment_kind"], str) and value["environment_kind"] in {"REAL", "SYNTHETIC"}
                and all(sha(value[k]) for k in ("source_fingerprint", "expected_workspace_revision",
                    "expected_source_command_sha256")), "Independent source command and recipient required.")
        command = value["original_source_command"]
        require(isinstance(command, dict) and isinstance(command.get("environment_kind"), str),
                "Typed source command environment required.")
        validate_command(command); closed(command["payload"], {"record", "reason"})
        record = RawSourceRecord.from_dict(command["payload"]["record"]).to_dict()
        require(identifier(command["command_id"]) and sha(command["expected_revision"])
                and command["environment_kind"] == record["environment_kind"] == value["environment_kind"]
                and record["id"] == value["source_revision_id"] and record["read_status"] == "PROVISIONAL"
                and record["read_receipt_id"] is None and isinstance(command["payload"]["reason"], str)
                and bool(command["payload"]["reason"].strip())
                and hash_value(command) == value["expected_source_command_sha256"],
                "Exact separately saved provisional source command required.",
                code="SOURCE_COMMAND_RECEIPT_MISMATCH", status=409)
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Complete source receipt query exceeds HTTP byte budget.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())


@dataclass(frozen=True)
class SourceCommandReceiptStatus:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "request", "request_sha256", "state",
            "queried_registry_revision", "receipt", "command_evidence"} | set(FLAGS))
        require(value["schema_version"] == "source-command-receipt-status/1"
                and all(value[k] == v for k, v in FLAGS.items()),
                "Source command readback cannot grant execution or source verification.")
        request = SourceCommandReceiptRequest.from_dict(value["request"]); r = request.to_dict()
        require(value["request_sha256"] == request.sha256 and sha(value["queried_registry_revision"]),
                "Source command query digest/revision differs.")
        if value["state"] == "NOT_RECORDED_AT_QUERY":
            require(value["receipt"] is None and value["command_evidence"] == "NO_COMMAND_RECORDED_AT_QUERY",
                    "Absent scoped ledger entry is not source absence or a retry instruction.")
        else:
            require(value["state"] == "ACCEPTED_ADMINISTRATIVE_DECLARATION"
                    and value["command_evidence"] == "EXACT_ACCEPTED_FINGERPRINT",
                    "Unsupported source command receipt state.")
            receipt = value["receipt"]
            closed(receipt, {"command_id", "accepted", "job_id", "plan_id", "new_revision", "environment_kind", "blockers"})
            require(receipt["accepted"] is True and sha(receipt["new_revision"])
                    and receipt == dict(command_id=r["original_source_command"]["command_id"], accepted=True,
                        job_id=None, plan_id=None, new_revision=receipt["new_revision"],
                        environment_kind=r["environment_kind"], blockers=[]),
                    "Receipt differs from exact accepted administrative source command.",
                    code="SOURCE_COMMAND_RECEIPT_MISMATCH", status=409)
        body = canonical(value); require(len(body.encode()) <= 131072, "Bounded complete source receipt status required.")
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        return hash_value(self.to_dict())

    def require_request(self, request):
        request = SourceCommandReceiptRequest.from_dict(request.to_dict())
        checked = type(self).from_dict(self.to_dict())
        require(checked.to_dict()["request"] == request.to_dict(),
                "Independent original source command required; response cannot replace it.",
                code="SOURCE_COMMAND_RECEIPT_MISMATCH", status=409)
        return self


def read_source_command_receipt(registry, *, profile, workspace_revision, project_id, request):
    request = SourceCommandReceiptRequest.from_dict(request.to_dict()); r = request.to_dict()
    require(r["namespace_id"] == profile.project_id and r["source_fingerprint"] == profile.source_fingerprint
            and r["environment_kind"] == registry.environment_kind and r["biological_project_id"] == project_id
            and r["expected_workspace_revision"] == workspace_revision,
            "Source command receipt recipient changed.", code="SOURCE_COMMAND_RECEIPT_MISMATCH", status=409)
    revision, state = registry._state()
    require(project_id in state["projects"], "Project not registered.", code="NOT_FOUND", status=404)
    command = json.loads(canonical(r["original_source_command"]))
    command["payload"]["project_id"] = project_id
    fingerprint = sha256(canonical(dict(action="register_source_revision", command=command)).encode()).hexdigest()
    row = registry.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?",
        (command["command_id"],)).fetchone()
    require(row is None or row[0] == fingerprint, "Source command ID was accepted with different contents.",
            code="SOURCE_COMMAND_ID_CONFLICT", status=409)
    receipt = None if row is None else json.loads(row[1])
    return SourceCommandReceiptStatus.from_dict(dict(schema_version="source-command-receipt-status/1",
        request=r, request_sha256=request.sha256, queried_registry_revision=revision,
        state="NOT_RECORDED_AT_QUERY" if row is None else "ACCEPTED_ADMINISTRATIVE_DECLARATION",
        receipt=receipt, command_evidence="NO_COMMAND_RECORDED_AT_QUERY" if row is None else "EXACT_ACCEPTED_FINGERPRINT",
        **FLAGS)).require_request(request)
