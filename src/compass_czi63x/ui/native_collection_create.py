"""Explicit collection CREATE/replay with durable exact originals; never worker admission."""
from dataclasses import dataclass
from compass_czi63x.contracts import require
from .native_collection_client import _Session, PreparedCollectionPresentation
from .native_collection_create_capability import CollectionCreateCapability, read_create_capability
from .pending_collection_create_command import (
    PendingCollectionCreateCommand, CollectionCreateJournal, accepted_collection_create_receipt)
from .pending_byte_command import PendingCommandError


@dataclass(frozen=True)
class CollectionCreateOutcome:
    record: PendingCollectionCreateCommand
    state: str
    receipt: object = None
    archive_saved: bool = False
    error: str | None = None
    receipt_origin: str | None = None


class CollectionCreateGateway:
    def __init__(self, client, profile, profile_root, *, journal_root=None):
        self.client, self.profile, self.profile_root = client, profile, profile_root
        self.journal_root = client.pending_directory if journal_root is None else journal_root

    def _journal(self, record):
        return CollectionCreateJournal(self.journal_root,
            namespace_id=record.data["namespace_id"],environment_kind=record.data["environment_kind"])

    def _guard(self, record, capability, *, guard):
        require(self.client.connection_endpoint()
            == {k:record.data["recipient"][k] for k in ("host","port")},
            "Original CREATE endpoint changed; no rebinding or request.",
            code="UI_COLLECTION_CREATE_RECIPIENT_CHANGED",status=409)
        original = record.original(self.profile)
        require(isinstance(capability, CollectionCreateCapability)
            and capability.original_key == original.key
            and capability.endpoint == tuple(sorted(self.client.connection_endpoint().items()))
            and capability.cache_generation == self.client.snapshot_cache_info()["generation"],
            "Explicit current CREATE observation required.",
            code="UI_COLLECTION_CAPABILITY_REQUIRED",status=409)
        fresh = read_create_capability(self.client,self.profile_root,original,guard=guard)
        require(fresh.status.supports_create_command
            and fresh.snapshot == capability.snapshot and fresh.endpoint == capability.endpoint
            and fresh.cache_generation == capability.cache_generation,
            "CREATE observation changed or unsupported; refresh explicitly.",
            code="UI_COLLECTION_CAPABILITY_STALE",status=409)
        session = _Session(self.client,self.profile_root,original,guard)
        require(session.fence.endpoint == fresh.endpoint
            and session.fence.generation == fresh.cache_generation,
            "Recipient changed after CREATE observation.",
            code="UI_COLLECTION_READ_REVOKED",status=409)
        return session

    def _send_saved(self, journal, record, session, *, replay):
        origin = "EXACT_COMMAND_REPLAY" if replay else "DIRECT_REPLY"
        try:
            journal.verify_original(record)
            session.fence.check()
            receipt = self.client.submit("POST","/v1/jobs",record.command,
                workspace_revision=record.workspace.revision)
            receipt = accepted_collection_create_receipt(record,receipt)
        except Exception as error:
            return CollectionCreateOutcome(record,"UNKNOWN",error=str(error))
        # Mutation receipts survive changed GUI context; never discard a confirmed original.
        try:
            journal.save_accepted(record,receipt,origin=origin)
        except Exception as error:
            return CollectionCreateOutcome(record,"ACCEPTED_ARCHIVE_PENDING",
                receipt,error=str(error),receipt_origin=origin)
        try:
            session.workspace()
            session.profile()
        except Exception as error:
            return CollectionCreateOutcome(record,"ACCEPTED_HISTORICAL",
                receipt,True,error=str(error),receipt_origin=origin)
        return CollectionCreateOutcome(record,"ACCEPTED_CREATE_COMMAND_ONLY",
            receipt,True,receipt_origin=origin)

    def create(self, view, capability, *, guard=None):
        require(isinstance(view,PreparedCollectionPresentation),"Independent prepared collection required.")
        view = PreparedCollectionPresentation.parse(view.prepared.to_dict(),view.attempt)
        record = PendingCollectionCreateCommand.create(view,**self.client.connection_endpoint())
        with self._journal(record) as journal:
            if journal.load() is not None or journal.read_archive(record) is not None:
                raise PendingCommandError("An unresolved or accepted exact original exists; restore it.")
            session = self._guard(record,capability,guard=guard)
            # Private durable original is sealed immediately before the first possible POST.
            journal.save_before_submit(record)
            return self._send_saved(journal,record,session,replay=False)

    def restore(self, environment_kind, *, candidate=None):
        with CollectionCreateJournal(self.journal_root,namespace_id=self.profile.project_id,
                environment_kind=environment_kind) as journal:
            record = journal.load()
            pending = record is not None
            if record is None and candidate is not None:
                record = PendingCollectionCreateCommand.parse(candidate.data)
                require(record.data["environment_kind"] == environment_kind,
                    "Candidate journal environment differs.")
            if record is None:
                return None
            record.original(self.profile)
            archive = journal.read_archive(record)
            if archive is not None:
                return CollectionCreateOutcome(record,
                    "RESTORED_ACCEPTED_ARCHIVE" if pending else "ARCHIVED_ACCEPTED_CREATE_ONLY",
                    archive.receipt,True,receipt_origin=archive.data["receipt_origin"])
            return CollectionCreateOutcome(record,"RESTORED_UNKNOWN") if pending else None

    def retry_original(self, outcome, capability, *, guard=None):
        require(isinstance(outcome,CollectionCreateOutcome),"Exact collection original outcome required.")
        record = PendingCollectionCreateCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record)
            archive = journal.read_archive(record)
            if archive is not None:
                return CollectionCreateOutcome(record,"RESTORED_ACCEPTED_ARCHIVE",
                    archive.receipt,True,receipt_origin=archive.data["receipt_origin"])
            if outcome.receipt is not None:
                receipt = accepted_collection_create_receipt(record,outcome.receipt)
                require(outcome.receipt_origin in {"DIRECT_REPLY","EXACT_COMMAND_REPLAY"},
                    "Known acceptance origin required; no replay.")
                try:
                    journal.save_accepted(record,receipt,origin=outcome.receipt_origin)
                except Exception as error:
                    return CollectionCreateOutcome(record,"ACCEPTED_ARCHIVE_PENDING",receipt,
                        error=str(error),receipt_origin=outcome.receipt_origin)
                return CollectionCreateOutcome(record,"ACCEPTED_CREATE_COMMAND_ONLY",receipt,True,
                    receipt_origin=outcome.receipt_origin)
            session = self._guard(record,capability,guard=guard)
            return self._send_saved(journal,record,session,replay=True)

    def finalize(self, outcome):
        require(isinstance(outcome,CollectionCreateOutcome),"Exact collection outcome required.")
        record = PendingCollectionCreateCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record)
            archive = journal.read_archive(record)
            if archive is None:
                raise PendingCommandError("Only an exact durable CREATE202 archive can resolve pending.")
            if outcome.receipt is not None:
                require(archive.data["receipt"] == accepted_collection_create_receipt(
                    record,outcome.receipt).body,"Shown accepted collection receipt differs.")
            journal.resolve_accepted(record)
            return CollectionCreateOutcome(record,"ARCHIVED_ACCEPTED_CREATE_ONLY",
                archive.receipt,True,receipt_origin=archive.data["receipt_origin"])

    def verify_original_recipient(self, outcome, *, guard=None):
        require(isinstance(outcome,CollectionCreateOutcome) and outcome.receipt is not None,
            "Exact accepted CREATE original required for navigation.")
        record = PendingCollectionCreateCommand.parse(outcome.record.data)
        accepted_collection_create_receipt(record,outcome.receipt)
        require(self.client.connection_endpoint()
            == {k:record.data["recipient"][k] for k in ("host","port")},
            "Original CREATE recipient changed.",code="UI_COLLECTION_CREATE_RECIPIENT_CHANGED",status=409)
        session = _Session(self.client,self.profile_root,record.original(self.profile),guard)
        session.profile()
        return outcome
