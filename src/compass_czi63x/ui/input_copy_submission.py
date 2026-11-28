"""One explicit copy enqueue with a durable original; no automatic replay.

Reuses private fd/flock/atomic journal primitives and the existing jobs API.
HTTP202 accepts a command only. Configured backends may begin byte copying.
An UNKNOWN original blocks another send and is retained for addressed recovery.
"""
from dataclasses import dataclass
from pathlib import Path
import json

from compass_czi63x.contracts import canonical, closed, require
from compass_czi63x.input_copy_contract import InputCacheCopyPlan
from compass_czi63x.input_copy_prepare import PrepareInputCopyJobRequest, PreparedInputCopyJob
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import AdministrativeReceipt, ClientError, Command
from .input_copy_prepare_presentation import PreparedInputCopyPresentation
from .input_copy_presentation import _registry
from .pending_byte_command import PendingByteJournal, PendingCommandError
from .pending_source_command import SourceCommandJournal

SCHEMA = "compass.ui-pending-input-copy-command/1"
MAX_BYTES = 262144


@dataclass(frozen=True)
class PendingInputCopyCommand:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def sha256(self):
        return self.data["record_sha256"]

    @property
    def identity(self):
        return {k: self.data[k] for k in ("namespace_id", "source_fingerprint", "environment_kind")}

    @property
    def workspace(self):
        return WorkspaceIdentityView.from_dict(self.data["workspace"])

    @property
    def command(self):
        c = self.data["prepared"]["command"]
        return Command.create(c["payload"], expected_revision=c["expected_revision"],
                              environment_kind=c["environment_kind"], command_id=c["command_id"])

    @property
    def job_id(self):
        return self.data["request"]["job_id"]

    @classmethod
    def create(cls, view, *, profile, host, port):
        require(isinstance(view, PreparedInputCopyPresentation), "Independent prepared copy required.")
        view = PreparedInputCopyPresentation.parse(view.prepared.to_dict(), attempt=view.attempt)
        selection = view.attempt.selection
        require(selection.namespace_id == profile.project_id
                and selection.source_fingerprint == profile.source_fingerprint, "Copy profile differs.")
        data = dict(schema_version=SCHEMA, **selection.identity,
                    profile_sha256=profile.profile_sha256, biological_project_id=selection.project_id,
                    workspace=selection.workspace.to_dict(), source_plan=view.attempt.plan.to_dict(),
                    request=view.attempt.request.to_dict(), prepared=view.prepared.to_dict(),
                    recipient=dict(host=host, port=port, method="POST", path="/v1/jobs"),
                    outcome="OUTCOME_UNCONFIRMED")
        data["record_sha256"] = hash_value(data)
        return cls.parse(data)

    @classmethod
    def parse(cls, data):
        try:
            closed(data, {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
                          "profile_sha256", "biological_project_id", "workspace", "source_plan",
                          "request", "prepared", "recipient", "outcome", "record_sha256"})
            require(data["schema_version"] == SCHEMA and data["outcome"] == "OUTCOME_UNCONFIRMED"
                    and sha(data["profile_sha256"]), "Unsupported original copy schema/outcome.")
            workspace = WorkspaceIdentityView.from_dict(data["workspace"])
            request = PrepareInputCopyJobRequest.from_dict(data["request"])
            plan = InputCacheCopyPlan.from_dict(data["source_plan"])
            r = request.to_dict()
            prepared = PreparedInputCopyJob.from_dict(data["prepared"]).require_request(request,
                project_id=data["biological_project_id"], expected_plan_sha256=plan.sha256)
            require(all(workspace.to_dict()[k] == data[k] == r[k] for k in
                        ("namespace_id", "source_fingerprint", "environment_kind"))
                    and r["expected_workspace_revision"] == workspace.revision
                    and r["biological_project_id"] == data["biological_project_id"]
                    and r["plan"] == plan.to_dict()
                    and prepared.to_dict()["command"]["payload"]["spec"]["task_spec"]["plan"] == plan.to_dict(),
                    "Original copy recipient/request/plan differs.")
            endpoint = data["recipient"]
            closed(endpoint, {"host", "port", "method", "path"})
            require(endpoint["host"] == "127.0.0.1" and type(endpoint["port"]) is int
                    and 1 <= endpoint["port"] <= 65535 and endpoint["method"] == "POST"
                    and endpoint["path"] == "/v1/jobs", "Exact original loopback recipient required.")
            require(hash_value({k: v for k, v in data.items() if k != "record_sha256"}) == data["record_sha256"],
                    "Original copy digest differs.")
            body = canonical(data)
            require(len(body.encode()) <= MAX_BYTES, "Original copy journal exceeds finite byte bound.")
            return cls(body)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise PendingCommandError("Invalid copy original; preserve it and close submission.") from error


def accepted_copy_receipt(record, receipt):
    require(isinstance(record, PendingInputCopyCommand) and isinstance(receipt, AdministrativeReceipt),
            "Exact original copy and administrative receipt required.")
    record = PendingInputCopyCommand.parse(record.data)
    body = receipt.body
    closed(body, {"command_id", "accepted", "job_id", "plan_id", "new_revision", "environment_kind", "blockers"})
    require(type(receipt.http_status) is int and receipt.http_status == 202
            and sha(body["new_revision"])
            and body == dict(command_id=record.command.command_id, accepted=True,
                job_id=record.job_id, plan_id=None, new_revision=body["new_revision"],
                environment_kind=record.data["environment_kind"], blockers=[])
            and body["accepted"] is True
            and receipt.command_id == body["command_id"]
            and receipt.new_revision == body["new_revision"]
            and receipt.environment_kind == body["environment_kind"],
            "Copy receipt is not an exact accepted HTTP202 for this original.")
    return receipt


class InputCopyCommandJournal(SourceCommandJournal):
    """Own copy format/path; reviewed storage primitives remain unchanged."""
    def __init__(self, root, *, namespace_id, environment_kind):
        PendingByteJournal.__init__(self, Path(root) / "input-copy-commands-v1",
                                    namespace_id=namespace_id, environment_kind=environment_kind)

    def load(self):
        data = self._read("pending.json", MAX_BYTES)
        if data is None:
            return None
        record = PendingInputCopyCommand.parse(data)
        require(record.data["namespace_id"] == self.namespace_id
                and record.data["environment_kind"] == self.environment_kind, "Copy journal context differs.")
        return record

    def read_archive(self, record):
        record = PendingInputCopyCommand.parse(record.data)
        data = self._read(record.sha256 + ".accepted.json", 2 * MAX_BYTES)
        if data is None:
            return None
        closed(data, {"schema_version", "original", "receipt", "receipt_origin", "archive_sha256"})
        require(data["schema_version"] == "compass.ui-accepted-input-copy-command/1"
                and data["original"] == record.data and data["receipt_origin"] == "DIRECT_REPLY"
                and record.data["namespace_id"] == self.namespace_id
                and record.data["environment_kind"] == self.environment_kind
                and hash_value({k: v for k, v in data.items() if k != "archive_sha256"}) == data["archive_sha256"],
                "Accepted copy archive differs from its exact original.")
        body = data["receipt"]
        receipt = AdministrativeReceipt(body["command_id"], body["new_revision"], body["environment_kind"],
                                        canonical(body), 202)
        accepted_copy_receipt(record, receipt)
        return receipt

    def save_before_submit(self, record):
        record = PendingInputCopyCommand.parse(record.data)
        require(record.data["namespace_id"] == self.namespace_id
                and record.data["environment_kind"] == self.environment_kind, "Copy journal context differs.")
        require(self.load() is None and self.read_archive(record) is None,
                "Unresolved or accepted original exists; no new send.")
        self._create("pending.json", record.record_json.encode())
        self.verify_original(record)

    def save_accepted(self, record, receipt):
        self.verify_original(record)
        receipt = accepted_copy_receipt(record, receipt)
        old = self.read_archive(record)
        if old is not None:
            require(old.body == receipt.body, "Prior copy receipt differs.")
            return old
        data = dict(schema_version="compass.ui-accepted-input-copy-command/1",
                    original=record.data, receipt=receipt.body, receipt_origin="DIRECT_REPLY")
        data["archive_sha256"] = hash_value(data)
        self._create(record.sha256 + ".accepted.json", canonical(data).encode())
        return receipt

    def resolve_accepted(self, record):
        require(self.read_archive(record) is not None, "Durable exact accepted copy archive required.")
        self.resolve(record)


@dataclass(frozen=True)
class InputCopySubmissionOutcome:
    record: PendingInputCopyCommand
    state: str
    receipt: object = None
    archive_saved: bool = False
    error: str | None = None
    receipt_origin: str | None = None


class InputCopyCommandGateway:
    def __init__(self, client, profile, *, root=None):
        self.client, self.profile = client, profile
        self.original_endpoint = dict(client.connection_endpoint())
        self.root = client.pending_directory if root is None else root

    def _journal(self, record):
        return InputCopyCommandJournal(self.root, namespace_id=record.data["namespace_id"],
                                       environment_kind=record.data["environment_kind"])

    def _guard(self, record):
        data = record.data
        require(self.client.connection_endpoint() == {k: data["recipient"][k] for k in ("host", "port")}
                and self.profile.project_id == data["namespace_id"]
                and self.profile.source_fingerprint == data["source_fingerprint"]
                and self.profile.profile_sha256 == data["profile_sha256"],
                "Copy endpoint/profile changed; original is retained.",
                code="UI_INPUT_COPY_RECIPIENT_CHANGED", status=409)
        generation = self.client.snapshot_cache_info()["generation"]
        before = self.client.workspace_identity(**record.identity)
        require(before.revision == record.workspace.revision, "Copy workspace changed.",
                code="UI_INPUT_COPY_WORKSPACE_CHANGED", status=409)
        source = self.client.snapshot("/v1/profiles/source", force=True)
        require(source.resource_id == "source-profile" and source.state == "READY" and not source.blockers
                and source.environment_kind == "DOCUMENT_ONLY"
                and source.revision == self.profile.profile_sha256 and source.data == self.profile.to_dict(),
                "Copy source profile changed.", code="UI_INPUT_COPY_PROFILE_CHANGED", status=409)
        _registry(self.client.snapshot("/v1/registry", force=True),
                  revision=data["request"]["expected_registry_revision"],
                  project_id=data["biological_project_id"], environment_kind=data["environment_kind"])
        queue = self.client.snapshot("/v1/jobs", force=True)
        require(queue.resource_id == "jobs" and queue.state == "READY" and not queue.blockers
                and queue.environment_kind == data["environment_kind"]
                and queue.revision == data["request"]["expected_queue_revision"],
                "Queue changed; prepare a fresh original after resolving this one.",
                code="UI_INPUT_COPY_QUEUE_CHANGED", status=409)
        after = self.client.workspace_identity(**record.identity)
        require(after.revision == record.workspace.revision
                and self.client.snapshot_cache_info()["generation"] == generation,
                "Copy recipient changed during validation.", code="UI_INPUT_COPY_CONTEXT_CHANGED", status=409)

    def submit_draft(self, view):
        record = PendingInputCopyCommand.create(view, profile=self.profile, **self.original_endpoint)
        with self._journal(record) as journal:
            # Guard failures occur before saving/sending; first send is never retried.
            self._guard(record)
            journal.save_before_submit(record)
            try:
                receipt = self.client.submit("POST", "/v1/jobs", record.command,
                                             workspace_revision=record.workspace.revision)
                receipt = accepted_copy_receipt(record, receipt)
            except Exception as error:
                return InputCopySubmissionOutcome(record, "UNKNOWN", error=str(error))
            try:
                journal.save_accepted(record, receipt)
            except Exception as error:
                return InputCopySubmissionOutcome(record, "ACCEPTED_ARCHIVE_PENDING", receipt,
                                                  error=str(error), receipt_origin="DIRECT_REPLY")
            return InputCopySubmissionOutcome(record, "ACCEPTED_COMMAND_ONLY", receipt, True,
                                              receipt_origin="DIRECT_REPLY")

    def restore(self, environment_kind):
        with InputCopyCommandJournal(self.root, namespace_id=self.profile.project_id,
                                     environment_kind=environment_kind) as journal:
            record = journal.load()
            if record is None:
                return None
            require(record.data["source_fingerprint"] == self.profile.source_fingerprint
                    and record.data["profile_sha256"] == self.profile.profile_sha256,
                    "Restored original belongs to another profile; no replay.")
            receipt = journal.read_archive(record)
            return InputCopySubmissionOutcome(record,
                "RESTORED_ACCEPTED_ARCHIVE" if receipt is not None else "RESTORED_UNKNOWN",
                receipt, receipt is not None, receipt_origin="DIRECT_REPLY" if receipt is not None else None)

    def archive_known(self, outcome):
        require(isinstance(outcome, InputCopySubmissionOutcome) and outcome.receipt is not None
                and outcome.receipt_origin == "DIRECT_REPLY", "Known original direct reply required; never resend.")
        record = PendingInputCopyCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.save_accepted(record, outcome.receipt)
            return InputCopySubmissionOutcome(record, "ACCEPTED_COMMAND_ONLY", outcome.receipt, True,
                                              receipt_origin="DIRECT_REPLY")

    def finalize(self, outcome):
        require(isinstance(outcome, InputCopySubmissionOutcome), "Exact copy original outcome required.")
        record = PendingInputCopyCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record)
            receipt = journal.read_archive(record)
            require(receipt is not None and (outcome.receipt is None or receipt.body == outcome.receipt.body),
                    "Durable exact accepted copy receipt required; UNKNOWN remains pending.")
            journal.resolve_accepted(record)
            return InputCopySubmissionOutcome(record, "ARCHIVED_ACCEPTED_COMMAND_ONLY", receipt, True,
                                              receipt_origin="DIRECT_REPLY")

    def verify_original_recipient(self, outcome):
        require(isinstance(outcome, InputCopySubmissionOutcome) and outcome.receipt is not None,
                "Known accepted copy original required for navigation.")
        record = PendingInputCopyCommand.parse(outcome.record.data)
        accepted_copy_receipt(record, outcome.receipt)
        require(self.client.connection_endpoint() == {k: record.data["recipient"][k] for k in ("host", "port")}
                and self.client.workspace_identity(**record.identity).revision == record.workspace.revision
                and self.profile.profile_sha256 == record.data["profile_sha256"],
                "Accepted copy belongs to another current recipient.",
                code="UI_INPUT_COPY_RECIPIENT_CHANGED", status=409)
        return outcome
