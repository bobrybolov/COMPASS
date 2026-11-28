"""Private versioned collection CREATE journal; no credentials, application DB or raw IO."""
from dataclasses import dataclass
from pathlib import Path
import json

from compass_czi63x.contracts import canonical, closed, require
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.native_plane_collection_plan import NativePlaneCollectionPlan
from compass_czi63x.native_plane_collection_prepare import (
    PrepareNativeCollectionJobRequest, PreparedNativeCollectionJob)
from compass_czi63x.source_contract import RawSourceRecord
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Command, AdministrativeReceipt
from .native_collection_client import PreparedCollectionPresentation
from .native_collection_handoff import NativeCollectionIntentHandoff
from .native_plane_report_presentation import NativePlaneReportContext
from .pending_byte_command import PendingByteJournal, PendingCommandError, LOCAL_AUTH_POLICY
from .pending_native_plane_command import NativePlaneCommandJournal

MAX_BYTES = 524288
SCHEMA = "compass.ui-pending-collection-create-command/1"


@dataclass(frozen=True)
class PendingCollectionCreateCommand:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def sha256(self):
        return self.data["record_sha256"]

    @property
    def identity(self):
        return {k:self.data[k] for k in ("namespace_id","source_fingerprint","environment_kind")}

    @property
    def workspace(self):
        return WorkspaceIdentityView.from_dict(self.data["request"]["expected_workspace"])

    @property
    def job_id(self):
        return self.data["request"]["job_id"]

    @property
    def command(self):
        d = self.data["prepared"]["command"]
        return Command.create(d["payload"], expected_revision=d["expected_revision"],
            environment_kind=d["environment_kind"], command_id=d["command_id"])

    @classmethod
    def create(cls, view, *, host, port):
        require(isinstance(view, PreparedCollectionPresentation), "Independent prepared collection required.")
        view = PreparedCollectionPresentation.parse(view.prepared.to_dict(), view.attempt)
        c = view.attempt.original.context
        value = dict(schema_version=SCHEMA, namespace_id=c.profile.project_id,
            source_fingerprint=c.profile.source_fingerprint, environment_kind=c.environment_kind,
            profile_sha256=c.profile.profile_sha256,
            source_plan=view.attempt.original.source_plan.to_dict(),
            request=view.attempt.request.to_dict(), prepared=view.prepared.to_dict(),
            recipient=dict(host=host,port=port,method="POST",path="/v1/jobs"),
            auth_confirmation_policy=LOCAL_AUTH_POLICY,outcome="OUTCOME_UNCONFIRMED")
        value["record_sha256"] = hash_value(value)
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
                "profile_sha256","source_plan","request","prepared","recipient",
                "auth_confirmation_policy","outcome","record_sha256"})
            require(value["schema_version"] == SCHEMA and sha(value["profile_sha256"])
                and value["auth_confirmation_policy"] == LOCAL_AUTH_POLICY
                and value["outcome"] == "OUTCOME_UNCONFIRMED", "Exact collection journal schema required.")
            request = PrepareNativeCollectionJobRequest.from_dict(value["request"])
            plan = NativePlaneCollectionPlan.from_dict(request.to_dict()["original_plan"])
            source = DeclaredBytePlan.from_dict(value["source_plan"])
            require(plan.source_plan.data_json == source.data_json
                and all(value[k] == request.to_dict()[k] for k in
                    ("namespace_id","source_fingerprint","environment_kind")),
                "Independent persisted source/request context differs.")
            PreparedNativeCollectionJob.from_dict(value["prepared"]).require_request(request,
                project_id=source.to_dict()["project_id"], expected_plan_sha256=plan.plan_sha256)
            recipient = value["recipient"]
            closed(recipient, {"host","port","method","path"})
            require(recipient["host"] == "127.0.0.1" and type(recipient["port"]) is int
                and 1 <= recipient["port"] <= 65535 and recipient["method"] == "POST"
                and recipient["path"] == "/v1/jobs", "Exact original loopback create recipient required.")
            require(hash_value({k:v for k,v in value.items() if k != "record_sha256"})
                == value["record_sha256"], "Original collection journal digest differs.")
            encoded = canonical(value)
            require(len(encoded.encode()) <= MAX_BYTES, "Collection journal exceeds fixed capacity.")
            return cls(encoded)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise PendingCommandError("Invalid collection original; preserve it and close CREATE.") from error

    def original(self, profile):
        value = self.data
        require(profile.profile_sha256 == value["profile_sha256"]
            and profile.project_id == value["namespace_id"]
            and profile.source_fingerprint == value["source_fingerprint"],
            "Restored collection uses another full source profile.",
            code="UI_COLLECTION_PROFILE_CHANGED", status=409)
        source = DeclaredBytePlan.from_dict(value["source_plan"])
        context = NativePlaneReportContext.capture(profile=profile,
            biological_project_id=source.to_dict()["project_id"],
            source=RawSourceRecord.from_dict(source.to_dict()["source_record"]),
            environment_kind=value["environment_kind"],workspace=self.workspace)
        return NativeCollectionIntentHandoff.capture(context=context,source_plan=source,
            plan=NativePlaneCollectionPlan.from_dict(value["request"]["original_plan"]))


def accepted_collection_create_receipt(record, receipt):
    if not isinstance(record, PendingCollectionCreateCommand) or not isinstance(receipt, AdministrativeReceipt):
        raise PendingCommandError("Exact original and collection CREATE receipt required.")
    record = PendingCollectionCreateCommand.parse(record.data)
    body = receipt.body
    closed(body, {"command_id","accepted","job_id","plan_id","new_revision","environment_kind","blockers"})
    expected = dict(command_id=record.command.command_id,accepted=True,job_id=record.job_id,
        plan_id=None,new_revision=body["new_revision"],environment_kind=record.data["environment_kind"],blockers=[])
    if (type(receipt.http_status) is not int or receipt.http_status != 202
            or body["accepted"] is not True
            or not sha(body["new_revision"]) or body != expected
            or receipt.command_id != body["command_id"] or receipt.new_revision != body["new_revision"]
            or receipt.environment_kind != body["environment_kind"]):
        raise PendingCommandError("Receipt does not attest exact original CREATE202; no RUN/result claim.")
    return receipt


@dataclass(frozen=True)
class AcceptedCollectionCreateArchive:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def receipt(self):
        d = self.data["receipt"]
        return AdministrativeReceipt(d["command_id"],d["new_revision"],d["environment_kind"],canonical(d),202)

    @classmethod
    def create(cls, record, receipt, *, origin):
        accepted_collection_create_receipt(record, receipt)
        value = dict(schema_version="compass.ui-accepted-collection-create-command/1",
            original=record.data,receipt=receipt.body,receipt_origin=origin)
        value["archive_sha256"] = hash_value(value)
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","original","receipt","receipt_origin","archive_sha256"})
            require(value["schema_version"] == "compass.ui-accepted-collection-create-command/1"
                and value["receipt_origin"] in {"DIRECT_REPLY","EXACT_COMMAND_REPLAY"},
                "Exact accepted collection archive required.")
            record = PendingCollectionCreateCommand.parse(value["original"])
            d = value["receipt"]
            accepted_collection_create_receipt(record,AdministrativeReceipt(
                d["command_id"],d["new_revision"],d["environment_kind"],canonical(d),202))
            require(hash_value({k:v for k,v in value.items() if k != "archive_sha256"})
                == value["archive_sha256"],"Accepted collection archive digest differs.")
            encoded = canonical(value)
            require(len(encoded.encode()) <= 2*MAX_BYTES,"Accepted collection archive exceeds capacity.")
            return cls(encoded)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise PendingCommandError("Invalid accepted collection archive; pending preserved.") from error


class CollectionCreateJournal(NativePlaneCommandJournal):
    """Reuse reviewed private fd/flock/atomic primitives; separate path and parsers."""
    def __init__(self, root, *, namespace_id, environment_kind):
        PendingByteJournal.__init__(self,Path(root)/"collection-create-commands-v1",
            namespace_id=namespace_id,environment_kind=environment_kind)

    def load(self):
        value = self._read("pending.json", MAX_BYTES)
        if value is None:
            return None
        record = PendingCollectionCreateCommand.parse(value)
        if record.data["namespace_id"] != self.namespace_id or record.data["environment_kind"] != self.environment_kind:
            raise PendingCommandError("Collection journal recipient differs.")
        return record

    def read_archive_by_sha(self, record_sha256):
        if not sha(record_sha256):
            raise PendingCommandError("Exact collection original SHA required.")
        value = self._read(record_sha256+".accepted.json",2*MAX_BYTES)
        if value is None:
            return None
        archive = AcceptedCollectionCreateArchive.parse(value)
        record = PendingCollectionCreateCommand.parse(archive.data["original"])
        if (record.sha256 != record_sha256 or record.data["namespace_id"] != self.namespace_id
                or record.data["environment_kind"] != self.environment_kind):
            raise PendingCommandError("Collection archive path/context differs.")
        return archive

    def save_before_submit(self, record):
        record = PendingCollectionCreateCommand.parse(record.data)
        if record.data["namespace_id"] != self.namespace_id or record.data["environment_kind"] != self.environment_kind:
            raise PendingCommandError("Collection original journal context differs.")
        if self.load() is not None or self.read_archive(record) is not None:
            raise PendingCommandError("An unresolved or accepted collection original already exists.")
        self._create("pending.json",record.record_json.encode())
        self.verify_original(record)

    def save_accepted(self, record, receipt, *, origin):
        self.verify_original(record)
        new = AcceptedCollectionCreateArchive.create(record,receipt,origin=origin)
        old = self.read_archive(record)
        if old is not None:
            if old.data["receipt"] != new.data["receipt"]:
                raise PendingCommandError("Prior accepted collection receipt differs.")
            return old
        self._create(record.sha256+".accepted.json",new.record_json.encode())
        return new
