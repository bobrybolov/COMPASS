"""Explicit native RUN enqueue/replay; configured backends may immediately execute CZI IO."""
from dataclasses import dataclass
from urllib.parse import quote

from .foundation_client import ClientError
from .source_inventory import SourceInventoryView, project_scope
from .pending_byte_command import PendingCommandError
from .pending_native_plane_command import (
    PendingNativePlaneCommand, NativePlaneCommandJournal, accepted_native_receipt)


@dataclass(frozen=True)
class NativePlaneSubmissionOutcome:
    record: PendingNativePlaneCommand
    state: str
    receipt: object = None
    archive_saved: bool = False
    error: str | None = None
    receipt_origin: str | None = None


class NativePlaneCommandGateway:
    def __init__(self, client, profile, *, root=None):
        self.client, self.profile = client, profile
        self.root = client.pending_directory if root is None else root

    def _journal(self, record):
        return NativePlaneCommandJournal(self.root, namespace_id=record.data["namespace_id"],
                                         environment_kind=record.data["environment_kind"])

    def _guard(self, record, *, strict_registry=False):
        record = PendingNativePlaneCommand.parse(record.data)
        data = record.data
        generation = self.client.snapshot_cache_info()["generation"]
        if (self.client.connection_endpoint() != {key:data["recipient"][key] for key in ("host", "port")}
                or self.profile.project_id != data["namespace_id"]
                or self.profile.source_fingerprint != data["source_fingerprint"]
                or self.profile.profile_sha256 != data["profile_sha256"]):
            raise ClientError("UI_NATIVE_COMMAND_RECIPIENT_CHANGED",
                              "Исходный endpoint или профиль изменился; команда сохранена.")
        before = self.client.workspace_identity(**record.identity)
        if before.revision != record.workspace.revision:
            raise ClientError("UI_NATIVE_COMMAND_WORKSPACE_CHANGED",
                              "Исходное хранилище не совпало; повтор не выполняется.")
        profile = self.client.snapshot("/v1/profiles/source", force=True)
        if (profile.resource_id != "source-profile" or profile.state != "READY" or profile.blockers
                or profile.environment_kind != "DOCUMENT_ONLY"
                or profile.revision != self.profile.profile_sha256 or profile.data != self.profile.to_dict()):
            raise ClientError("UI_NATIVE_COMMAND_PROFILE_CHANGED", "Принятая редакция источников не совпала.")
        projects = self.client.snapshot("/v1/projects", force=True)
        if (projects.environment_kind != data["environment_kind"]
                or data["biological_project_id"] not in {item["id"] for item in project_scope(projects)}):
            raise ClientError("UI_NATIVE_COMMAND_PROJECT_CHANGED", "Исходный проект не подтверждён.")
        source = data["source_plan"]
        inventory = SourceInventoryView.parse(self.client.snapshot(
            "/v1/projects/"+quote(data["biological_project_id"], safe="")+"/sources", force=True),
            project_id=data["biological_project_id"], environment_kind=data["environment_kind"])
        records = [row.to_dict() for row in inventory.sources if row.to_dict()["id"] == source["source_record"]["id"]]
        if (records != [source["source_record"]]
                or inventory.snapshot.data["source_manifest_revision"] != source["source_manifest_revision"]
                or (strict_registry and (projects.revision != source["registry_revision"]
                                         or inventory.snapshot.revision != source["registry_revision"]))):
            raise ClientError("UI_NATIVE_COMMAND_SOURCE_CHANGED", "Исходная декларация или manifest изменились.")
        after = self.client.workspace_identity(**record.identity)
        if (after.revision != record.workspace.revision
                or self.client.snapshot_cache_info()["generation"] != generation):
            raise ClientError("UI_NATIVE_COMMAND_CONTEXT_CHANGED", "Контекст чтения изменился; pending сохранён.")

    def _send(self, journal, record, *, replay):
        origin = "EXACT_COMMAND_REPLAY" if replay else "DIRECT_REPLY"
        try:
            self._guard(record, strict_registry=not replay)
            # RUN is the exact original intent: configured servers may start native IO.
            reply = self.client.submit("POST", record.data["recipient"]["path"], record.command,
                                       workspace_revision=record.workspace.revision)
            receipt = accepted_native_receipt(record, reply)
        except Exception as error:
            return NativePlaneSubmissionOutcome(record, "UNKNOWN", error=str(error))
        try:
            journal.save_accepted(record, receipt, origin=origin)
        except Exception as error:
            return NativePlaneSubmissionOutcome(record, "ACCEPTED_ARCHIVE_PENDING", receipt, error=str(error), receipt_origin=origin)
        return NativePlaneSubmissionOutcome(record, "ACCEPTED_COMMAND_ONLY", receipt, True, receipt_origin=origin)

    def submit_draft(self, view):
        record = PendingNativePlaneCommand.create(view, **self.client.connection_endpoint())
        with self._journal(record) as journal:
            # This fsync precedes every possible first POST.
            journal.save_before_submit(record)
            return self._send(journal, record, replay=False)

    def restore(self, environment_kind):
        with NativePlaneCommandJournal(self.root, namespace_id=self.profile.project_id,
                                       environment_kind=environment_kind) as journal:
            record = journal.load()
            if record is None:
                return None
            if (record.data["source_fingerprint"] != self.profile.source_fingerprint
                    or record.data["profile_sha256"] != self.profile.profile_sha256):
                raise PendingCommandError("Restored native original uses another source profile.")
            archive = journal.read_archive(record)
            if archive is not None:
                return NativePlaneSubmissionOutcome(record, "RESTORED_ACCEPTED_ARCHIVE", archive.receipt, True,
                                                    receipt_origin=archive.data["receipt_origin"])
            return NativePlaneSubmissionOutcome(record, "RESTORED_UNKNOWN")

    def retry_original(self, outcome):
        if not isinstance(outcome, NativePlaneSubmissionOutcome):
            raise PendingCommandError("Original native outcome required.")
        record = PendingNativePlaneCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record)
            archive = journal.read_archive(record)
            if archive is not None:
                return NativePlaneSubmissionOutcome(record, "RESTORED_ACCEPTED_ARCHIVE", archive.receipt, True,
                                                    receipt_origin=archive.data["receipt_origin"])
            if outcome.receipt is not None:
                # Known acceptance with failed local archive is never replayed.
                receipt = accepted_native_receipt(record, outcome.receipt)
                origin = outcome.receipt_origin
                if origin not in {"DIRECT_REPLY", "EXACT_COMMAND_REPLAY"}:
                    return NativePlaneSubmissionOutcome(record, "ACCEPTED_ARCHIVE_PENDING", receipt,
                        error="Known receipt origin is absent; preserve original without replay.")
                try:
                    journal.save_accepted(record, receipt, origin=origin)
                except Exception as error:
                    return NativePlaneSubmissionOutcome(record, "ACCEPTED_ARCHIVE_PENDING", receipt, error=str(error), receipt_origin=origin)
                return NativePlaneSubmissionOutcome(record, "ACCEPTED_COMMAND_ONLY", receipt, True, receipt_origin=origin)
            return self._send(journal, record, replay=True)

    def verify_original_recipient(self, outcome):
        if not isinstance(outcome, NativePlaneSubmissionOutcome) or outcome.receipt is None:
            raise PendingCommandError("Known accepted original required for job navigation.")
        record = PendingNativePlaneCommand.parse(outcome.record.data)
        accepted_native_receipt(record, outcome.receipt)
        self._guard(record)
        return outcome

    def finalize(self, outcome):
        if not isinstance(outcome, NativePlaneSubmissionOutcome):
            raise PendingCommandError("Original native outcome required.")
        record = PendingNativePlaneCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record)
            archive = journal.read_archive(record)
            if archive is None:
                raise PendingCommandError("Durable accepted native archive required; UNKNOWN remains pending.")
            if outcome.receipt is not None and archive.data["receipt"] != accepted_native_receipt(record, outcome.receipt).body:
                raise PendingCommandError("Shown native receipt differs from durable archive.")
            journal.resolve_accepted(record)
            return NativePlaneSubmissionOutcome(record, "ARCHIVED_ACCEPTED_COMMAND_ONLY", archive.receipt, True,
                                                receipt_origin=archive.data["receipt_origin"])
