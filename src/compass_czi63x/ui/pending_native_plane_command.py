"""Versioned private native RUN command journal; source/byte journals remain unchanged."""
from dataclasses import dataclass
from pathlib import Path
import json

from compass_czi63x.contracts import canonical, closed
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.native_plane import NativePlaneLimits
from compass_czi63x.native_plane_operation import NativePlaneObservationPlan
from compass_czi63x.native_plane_prepare import PrepareNativePlaneJobRequest, PreparedNativePlaneJob
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Command, AdministrativeReceipt
from .native_plane_queue_presentation import PreparedNativePlanePresentation
from .native_plane_preparation_form_model import source_values
from .pending_byte_command import PendingByteJournal, PendingCommandError, LOCAL_AUTH_POLICY
from .pending_source_command import SourceCommandJournal

SCHEMA = "compass.ui-pending-native-plane-command/1"
MAX_BYTES = 524288


@dataclass(frozen=True)
class PendingNativePlaneCommand:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def sha256(self):
        return self.data["record_sha256"]

    @property
    def identity(self):
        return {key:self.data[key] for key in ("namespace_id", "source_fingerprint", "environment_kind")}

    @property
    def workspace(self):
        return WorkspaceIdentityView.from_dict(self.data["workspace"])

    @property
    def prepared(self):
        return PreparedNativePlaneJob.from_dict(self.data["prepared"])

    @property
    def command(self):
        data = self.data["prepared"]["command"]
        return Command.create(data["payload"], expected_revision=data["expected_revision"],
                              environment_kind=data["environment_kind"], command_id=data["command_id"])

    @property
    def job_id(self):
        return self.data["prepared"]["command"]["payload"]["spec"]["id"]

    @classmethod
    def create(cls, view, *, host, port):
        if not isinstance(view, PreparedNativePlanePresentation):
            raise PendingCommandError("Independent original native preparation required.")
        view = PreparedNativePlanePresentation.parse(view.prepared.to_dict(), attempt=view.attempt)
        attempt = view.attempt
        data = dict(schema_version=SCHEMA, namespace_id=attempt.context.profile.project_id,
            source_fingerprint=attempt.context.profile.source_fingerprint,
            profile_sha256=attempt.context.profile.profile_sha256,
            environment_kind=attempt.context.environment_kind,
            biological_project_id=attempt.context.biological_project_id,
            source_plan=attempt.source_plan.to_dict(), request=attempt.request.to_dict(),
            prepared=view.prepared.to_dict(), workspace=attempt.context.workspace.to_dict(),
            recipient=dict(host=host, port=port, method="POST", path="/v1/jobs"),
            auth_confirmation_policy=LOCAL_AUTH_POLICY, outcome="OUTCOME_UNCONFIRMED")
        data["record_sha256"] = hash_value(data)
        return cls.parse(data)

    @classmethod
    def parse(cls, data):
        try:
            closed(data, {"schema_version", "namespace_id", "source_fingerprint", "profile_sha256",
                "environment_kind", "biological_project_id", "source_plan", "request", "prepared",
                "workspace", "recipient", "auth_confirmation_policy", "outcome", "record_sha256"})
            if (data["schema_version"] != SCHEMA or data["outcome"] != "OUTCOME_UNCONFIRMED"
                    or data["auth_confirmation_policy"] != LOCAL_AUTH_POLICY or not sha(data["profile_sha256"])):
                raise ValueError("unsupported native journal schema/outcome/policy")
            source = DeclaredBytePlan.from_dict(data["source_plan"])
            request = PrepareNativePlaneJobRequest.from_dict(data["request"])
            raw = source.to_dict()
            workspace = WorkspaceIdentityView.from_dict(data["workspace"])
            if (any(workspace.to_dict()[key] != data[key] for key in
                    ("namespace_id", "source_fingerprint", "environment_kind"))
                    or any(request.to_dict()[key] != value for key, value in source_values(source).items())
                    or raw["namespace_id"] != data["namespace_id"]
                    or raw["source_fingerprint"] != data["source_fingerprint"]
                    or raw["source_record"]["environment_kind"] != data["environment_kind"]
                    or raw["project_id"] != data["biological_project_id"]):
                raise ValueError("independent source/request/workspace identity differs")
            params = request.to_dict()["native_parameters"]
            plan = NativePlaneObservationPlan.create(source, reader_identity=params["reader_identity"],
                selector=params["selector"], plane_limits=NativePlaneLimits.from_dict(params["plane_limits"]),
                max_metadata_bytes=params["max_metadata_bytes"], execution_generation=params["execution_generation"])
            prepared = PreparedNativePlaneJob.from_dict(data["prepared"]).require_request(request,
                project_id=data["biological_project_id"], expected_plan_sha256=plan.plan_sha256)
            original_source = prepared.to_dict()["command"]["payload"]["spec"]["task_spec"]["plan"]["source_plan"]
            if original_source != raw:
                raise ValueError("prepared command differs from independent original source plan")
            recipient = data["recipient"]
            closed(recipient, {"host", "port", "method", "path"})
            if (recipient["host"] != "127.0.0.1" or type(recipient["port"]) is not int
                    or not 1 <= recipient["port"] <= 65535 or recipient["method"] != "POST"
                    or recipient["path"] != "/v1/jobs"):
                raise ValueError("exact loopback job recipient required")
            if hash_value({key:value for key, value in data.items() if key != "record_sha256"}) != data["record_sha256"]:
                raise ValueError("native original digest mismatch")
            encoded = canonical(data)
            if len(encoded.encode()) > MAX_BYTES:
                raise ValueError("native journal byte capacity")
            return cls(encoded)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise PendingCommandError("Invalid native original; preserve it and close submission.") from error


def accepted_native_receipt(record, receipt):
    if not isinstance(record, PendingNativePlaneCommand) or not isinstance(receipt, AdministrativeReceipt):
        raise PendingCommandError("Exact native original and HTTP receipt required.")
    record = PendingNativePlaneCommand.parse(record.data)
    body = receipt.body
    closed(body, {"command_id", "accepted", "job_id", "plan_id", "new_revision", "environment_kind", "blockers"})
    if (type(receipt.http_status) is not int or receipt.http_status != 202
            or body["accepted"] is not True
            or not sha(body["new_revision"]) or body != dict(
                command_id=record.command.command_id, accepted=True, job_id=record.job_id, plan_id=None,
                new_revision=body["new_revision"], environment_kind=record.data["environment_kind"], blockers=[])
            or receipt.command_id != body["command_id"] or receipt.new_revision != body["new_revision"]
            or receipt.environment_kind != body["environment_kind"]):
        raise PendingCommandError("Native receipt is not exact accepted HTTP202 for this original.")
    return receipt


@dataclass(frozen=True)
class AcceptedNativePlaneArchive:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def receipt(self):
        body = self.data["receipt"]
        return AdministrativeReceipt(body["command_id"], body["new_revision"], body["environment_kind"],
                                     canonical(body), 202)

    @classmethod
    def create(cls, record, receipt, *, origin):
        accepted_native_receipt(record, receipt)
        data = dict(schema_version="compass.ui-accepted-native-plane-command/1",
                    original=record.data, receipt=receipt.body, receipt_origin=origin)
        data["archive_sha256"] = hash_value(data)
        return cls.parse(data)

    @classmethod
    def parse(cls, data):
        try:
            closed(data, {"schema_version", "original", "receipt", "receipt_origin", "archive_sha256"})
            if (data["schema_version"] != "compass.ui-accepted-native-plane-command/1"
                    or data["receipt_origin"] not in {"DIRECT_REPLY", "EXACT_COMMAND_REPLAY"}):
                raise ValueError("native archive schema/evidence")
            record = PendingNativePlaneCommand.parse(data["original"])
            body = data["receipt"]
            receipt = AdministrativeReceipt(body["command_id"], body["new_revision"], body["environment_kind"],
                                            canonical(body), 202)
            accepted_native_receipt(record, receipt)
            if hash_value({key:value for key, value in data.items() if key != "archive_sha256"}) != data["archive_sha256"]:
                raise ValueError("native archive digest")
            encoded = canonical(data)
            if len(encoded.encode()) > 2*MAX_BYTES:
                raise ValueError("native archive byte capacity")
            return cls(encoded)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise PendingCommandError("Invalid native accepted archive; preserve pending original.") from error


class NativePlaneCommandJournal(SourceCommandJournal):
    """New native path/format; reuse the reviewed private fd/flock/atomic storage primitives."""
    def __init__(self, root, *, namespace_id, environment_kind):
        PendingByteJournal.__init__(self, Path(root)/"native-plane-commands-v1",
                                    namespace_id=namespace_id, environment_kind=environment_kind)

    def load(self):
        data = self._read("pending.json", MAX_BYTES)
        if data is None:
            return None
        record = PendingNativePlaneCommand.parse(data)
        if (record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PendingCommandError("Native original belongs to another journal context.")
        return record

    def read_archive_by_sha(self, record_sha256):
        if not sha(record_sha256):
            raise PendingCommandError("Exact native original SHA256 required.")
        data = self._read(record_sha256+".accepted.json", 2*MAX_BYTES)
        if data is None:
            return None
        archive = AcceptedNativePlaneArchive.parse(data)
        record = PendingNativePlaneCommand.parse(archive.data["original"])
        if (record.sha256 != record_sha256 or record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PendingCommandError("Native archive filename or context differs.")
        return archive

    def read_archive(self, record):
        archive = self.read_archive_by_sha(record.sha256)
        if archive is not None and archive.data["original"] != record.data:
            raise PendingCommandError("Native archive original differs.")
        return archive

    def save_before_submit(self, record):
        record = PendingNativePlaneCommand.parse(record.data)
        if (record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PendingCommandError("Native original journal context mismatch.")
        if self.load() is not None or self.read_archive(record) is not None:
            raise PendingCommandError("Native original unresolved or already archived; no new send.")
        self._create("pending.json", record.record_json.encode())
        self.verify_original(record)

    def save_accepted(self, record, receipt, *, origin):
        self.verify_original(record)
        new = AcceptedNativePlaneArchive.create(record, receipt, origin=origin)
        old = self.read_archive(record)
        if old is not None:
            if old.data["receipt"] != new.data["receipt"]:
                raise PendingCommandError("Prior native accepted receipt differs.")
            return old
        self._create(record.sha256+".accepted.json", new.record_json.encode())
        return new

    def resolve_accepted(self, record):
        if self.read_archive(record) is None:
            raise PendingCommandError("Durable exact native accepted archive required.")
        self.resolve(record)
