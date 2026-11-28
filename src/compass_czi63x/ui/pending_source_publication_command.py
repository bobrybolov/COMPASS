"""Private immutable publication journal; no credentials, report payload, application DB or source IO."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
import json
import os
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical, closed, require, validate_command
from compass_czi63x.native_source_publication_contract import NativeSourcePublicationRequest
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.source_read_receipt_view import accepted_receipt
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Command, AdministrativeReceipt
from .pending_byte_command import PendingByteJournal, PendingCommandError, LOCAL_AUTH_POLICY
from .pending_source_command import SourceCommandJournal

MAX_BYTES = 524288
ARCHIVE_MAX_BYTES = 1048576
SCHEMA = "compass.ui-pending-source-publication-command/1"
ARCHIVE_SCHEMA = "compass.ui-accepted-source-publication-command/1"
PROFILE_KEYS = {"schema_version","project_id","source_fingerprint","profile_sha256","evidence_kind",
    "scientific_execution","protocols","input_hashes","scoped_decisions","integration_rules","decisions_and_open_questions"}


def report_reference(report):
    saved = report.report.to_dict()
    return dict(artifact_id=saved["artifact_id"], report_sha256=hash_value(saved),
        payload_sha256=saved["payload_sha256"], manifest_sha256=saved["manifest_sha256"],
        content_sha256=saved["content_sha256"], task_spec_sha256=saved["task_spec_sha256"])


@dataclass(frozen=True)
class PendingSourcePublicationCommand:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def sha256(self):
        return self.data["record_sha256"]

    @property
    def command_dict(self):
        return self.data["command"]

    @property
    def request(self):
        return NativeSourcePublicationRequest.from_dict(self.command_dict["payload"]["request"])

    @property
    def command(self):
        c = self.command_dict
        return Command.create(c["payload"], expected_revision=c["expected_revision"],
            environment_kind=c["environment_kind"], command_id=c["command_id"])

    @property
    def workspace(self):
        return WorkspaceIdentityView.from_dict(self.data["workspace"])

    @property
    def identity(self):
        return {k:self.data[k] for k in ("namespace_id","source_fingerprint","environment_kind")}

    @property
    def endpoint(self):
        return tuple(sorted({k:self.data["recipient"][k] for k in ("host","port")}.items()))

    @classmethod
    def create(cls, prepared, *, host, port):
        from .source_publication_client import PublicationPrepared
        require(isinstance(prepared, PublicationPrepared), "Complete independent prepared publication required.")
        prepared = prepared.validated()
        original = prepared.original
        value = dict(schema_version=SCHEMA,
            namespace_id=original.profile.project_id, source_fingerprint=original.profile.source_fingerprint,
            environment_kind=prepared.request.to_dict()["environment_kind"],
            profile=original.profile.to_dict(), workspace=original.workspace.to_dict(),
            command=json.loads(prepared.command.to_bytes()),
            report_reference=report_reference(original.report),
            recipient=dict(host=host,port=port,method="POST",path="/v1/projects/" +
                quote(prepared.request.to_dict()["project_id"],safe="") + "/source-read-publications"),
            auth_confirmation_policy=LOCAL_AUTH_POLICY, outcome="OUTCOME_UNCONFIRMED")
        value["record_sha256"] = hash_value(value)
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","namespace_id","source_fingerprint","environment_kind",
                "profile","workspace","command","report_reference","recipient","auth_confirmation_policy",
                "outcome","record_sha256"})
            require(value["schema_version"] == SCHEMA and value["outcome"] == "OUTCOME_UNCONFIRMED"
                and value["auth_confirmation_policy"] == LOCAL_AUTH_POLICY, "Exact sealed publication schema required.")
            c = value["command"]
            validate_command(c)
            closed(c["payload"],{"request"})
            request = NativeSourcePublicationRequest.from_dict(c["payload"]["request"]).to_dict()
            workspace = WorkspaceIdentityView.from_dict(value["workspace"])
            profile = value["profile"]
            closed(profile, PROFILE_KEYS)
            require(profile["schema_version"] == "compass.source-profile/1"
                and profile["project_id"] == value["namespace_id"]
                and profile["source_fingerprint"] == value["source_fingerprint"]
                and sha(profile["profile_sha256"]) and profile["evidence_kind"] == "SOURCE_PROFILE"
                and profile["scientific_execution"] == "NOT_RUN"
                and isinstance(profile["protocols"],list) and len(profile["protocols"]) == 19,
                "Full original source profile required; comparison with accepted local profile is separate.")
            require(all(value[k] == request[k] == workspace.to_dict()[k] for k in
                ("namespace_id","source_fingerprint","environment_kind"))
                and workspace.revision == request["expected_workspace_revision"]
                and c["expected_revision"] == request["expected_registry_revision"]
                and c["environment_kind"] == request["environment_kind"],
                "Full sealed original command/profile/workspace context differs.")
            ref = value["report_reference"]
            closed(ref, {"artifact_id","report_sha256","payload_sha256","manifest_sha256","content_sha256","task_spec_sha256"})
            parent = ArtifactStorageStatus.from_dict(request["expected_parent"]).to_dict()
            require(all(sha(ref[k]) for k in ref if k != "artifact_id")
                and ref["artifact_id"] == parent["spec"]["metadata"]["id"]
                and ref["payload_sha256"] == request["expected_payload_sha256"]
                and ref["manifest_sha256"] == parent["manifest_sha256"]
                and ref["content_sha256"] == parent["descriptor"]["artifact"]["content_sha256"]
                and ref["task_spec_sha256"] == parent["spec"]["task_spec_sha256"],
                "Independent retained report hashes/parent differ.")
            recipient = value["recipient"]
            closed(recipient, {"host","port","method","path"})
            require(recipient["host"] == "127.0.0.1" and type(recipient["port"]) is int
                and 1 <= recipient["port"] <= 65535 and recipient["method"] == "POST"
                and recipient["path"] == "/v1/projects/" + quote(request["project_id"],safe="") + "/source-read-publications",
                "Exact original loopback publication recipient required.")
            require(hash_value({k:v for k,v in value.items() if k != "record_sha256"}) == value["record_sha256"],
                "Sealed publication digest differs.")
            encoded = canonical(value)
            require(len(encoded.encode()) <= MAX_BYTES, "Full publication original exceeds fixed journal capacity.")
            # Command has its own full 64KiB budget, independent of the journal.
            Command.create(c["payload"],expected_revision=c["expected_revision"],
                environment_kind=c["environment_kind"],command_id=c["command_id"])
            return cls(encoded)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise PendingCommandError("Invalid publication original; preserve it, no send/rebase.") from error

    def require_profile(self, profile):
        require(profile.to_dict() == self.data["profile"],
            "Full accepted profile differs from sealed original.",
            code="UI_SOURCE_PUBLICATION_PROFILE_CHANGED",status=409)
        return self

    def require_report(self, report):
        # Local independent retained read only; never rebuild the report from this journal.
        require(report_reference(report) == self.data["report_reference"]
            and report.report.to_dict()["payload"]["plan"] == self.request.to_dict()["original_native_plan"],
            "Explicit retained metadata READ differs from original hashes/plan.",
            code="UI_SOURCE_PUBLICATION_REPORT_CHANGED",status=409)
        return report


def accepted_publication_receipt(record, receipt):
    record = PendingSourcePublicationCommand.parse(record.data)
    require(isinstance(receipt,AdministrativeReceipt) and type(receipt.http_status) is int
        and receipt.http_status == 200, "Exact publication200 registry receipt required.")
    body = accepted_receipt(receipt.body)
    require(body["command_id"] == record.command.command_id == receipt.command_id
        and body["environment_kind"] == record.identity["environment_kind"] == receipt.environment_kind
        and body["new_revision"] == receipt.new_revision, "Publication receipt differs from exact sealed command.")
    return receipt


@dataclass(frozen=True)
class AcceptedSourcePublicationArchive:
    record_json: str

    @property
    def data(self):
        return json.loads(self.record_json)

    @property
    def receipt(self):
        r = self.data["receipt"]
        return AdministrativeReceipt(r["command_id"],r["new_revision"],r["environment_kind"],canonical(r),200)

    @classmethod
    def create(cls, record, receipt, *, origin):
        accepted_publication_receipt(record,receipt)
        value = dict(schema_version=ARCHIVE_SCHEMA,original=record.data,
            receipt=receipt.body,receipt_origin=origin)
        value["archive_sha256"] = hash_value(value)
        return cls.parse(value)

    @classmethod
    def parse(cls, value):
        try:
            closed(value, {"schema_version","original","receipt","receipt_origin","archive_sha256"})
            require(value["schema_version"] == ARCHIVE_SCHEMA
                and value["receipt_origin"] in {"DIRECT_REPLY","EXACT_COMMAND_REPLAY"}, "Exact accepted archive required.")
            original = PendingSourcePublicationCommand.parse(value["original"])
            r = value["receipt"]
            receipt = AdministrativeReceipt(r["command_id"],r["new_revision"],r["environment_kind"],canonical(r),200)
            accepted_publication_receipt(original,receipt)
            require(hash_value({k:v for k,v in value.items() if k != "archive_sha256"}) == value["archive_sha256"],
                "Accepted publication archive digest differs.")
            encoded = canonical(value)
            require(len(encoded.encode()) <= ARCHIVE_MAX_BYTES, "Accepted publication archive exceeds fixed capacity.")
            return cls(encoded)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise PendingCommandError("Invalid accepted publication archive; preserve pending.") from error


class SourcePublicationJournal(SourceCommandJournal):
    """New versioned path/parsers; reuse reviewed fd/flock/private atomic primitives."""
    def __init__(self, root, *, namespace_id, environment_kind):
        PendingByteJournal.__init__(self,Path(root)/"source-publication-commands-v1",
            namespace_id=namespace_id,environment_kind=environment_kind)

    def load(self):
        value = self._read("pending.json",MAX_BYTES)
        if value is None:return None
        record = PendingSourcePublicationCommand.parse(value)
        require(record.identity["namespace_id"] == self.namespace_id
            and record.identity["environment_kind"] == self.environment_kind,"Publication journal context differs.")
        return record

    def read_archive_by_sha(self, record_sha256):
        require(sha(record_sha256),"Exact original SHA required; no directory scan.")
        value = self._read(record_sha256+".accepted.json",ARCHIVE_MAX_BYTES)
        if value is None:return None
        require(self._read(record_sha256+".initial-rejected.json",ARCHIVE_MAX_BYTES) is None,
            "Accepted and initial-rejected archives conflict; preserve both.",
            code="UI_SOURCE_PUBLICATION_ARCHIVE_CONFLICT",status=409)
        archive = AcceptedSourcePublicationArchive.parse(value)
        record = PendingSourcePublicationCommand.parse(archive.data["original"])
        require(record.sha256 == record_sha256 and record.identity["namespace_id"] == self.namespace_id
            and record.identity["environment_kind"] == self.environment_kind,"Archive path/context differs.")
        return archive

    def save_before_submit(self, record):
        record = PendingSourcePublicationCommand.parse(record.data)
        require(record.identity["namespace_id"] == self.namespace_id
            and record.identity["environment_kind"] == self.environment_kind,"Publication journal context differs.")
        if self.load() is not None or self.read_archive(record) is not None or self.read_initial_rejection(record) is not None:
            raise PendingCommandError("An unresolved or accepted publication original already exists.")
        self._create("pending.json",record.record_json.encode())
        self.verify_original(record)

    def save_accepted(self, record, receipt, *, origin):
        self.verify_original(record)
        archive = AcceptedSourcePublicationArchive.create(record,receipt,origin=origin)
        old = self.read_archive(record)
        if old is not None:
            require(old.data["receipt"] == archive.data["receipt"],"Existing accepted receipt differs.")
            return old
        self._create(record.sha256+".accepted.json",archive.record_json.encode())
        return self.read_archive(record)

    def read_initial_rejection_by_sha(self, record_sha256):
        from .source_publication_rejection import InitialRejectedPublicationArchive
        require(sha(record_sha256),"Exact original SHA required; no history scan.")
        value = self._read(record_sha256+".initial-rejected.json",ARCHIVE_MAX_BYTES)
        if value is None:return None
        require(self._read(record_sha256+".accepted.json",ARCHIVE_MAX_BYTES) is None,
            "Accepted and initial-rejected archives conflict; preserve both.",
            code="UI_SOURCE_PUBLICATION_ARCHIVE_CONFLICT",status=409)
        archive = InitialRejectedPublicationArchive.parse(value)
        record = archive.original
        require(record.sha256 == record_sha256 and record.identity["namespace_id"] == self.namespace_id
            and record.identity["environment_kind"] == self.environment_kind,
            "Initial rejection archive filename/context differs.")
        return archive

    def read_initial_rejection(self, record):
        archive = self.read_initial_rejection_by_sha(record.sha256)
        require(archive is None or archive.original.record_json == record.record_json,
            "Initial rejection archive original differs.")
        return archive

    def save_initial_rejection(self, record, archive):
        from .source_publication_rejection import InitialRejectedPublicationArchive
        self.verify_original(record)
        archive = InitialRejectedPublicationArchive.parse(archive.data)
        require(archive.original.record_json == record.record_json,"Initial rejection original differs.")
        old = self.read_initial_rejection(record)
        if old is not None:
            require(old.record_json == archive.record_json,"Immutable initial rejection evidence differs.")
            os.fsync(self._dir)
            return old
        self._create(record.sha256+".initial-rejected.json",archive.record_json.encode())
        # Preserve both durable facts, but never treat conflicting archives as resolved.
        return self.read_initial_rejection(record)

    def retire_initial_rejection(self, record):
        archive = self.read_initial_rejection(record)
        require(archive is not None,"Durable exact initial rejection archive required.")
        current = self.load()
        if current is not None:
            self.verify_original(record)
            os.fsync(self._dir)
            self.resolve(record)
        else:
            # An exact archived original plus no pending pointer permits local idempotence.
            os.fsync(self._dir)
        return archive
