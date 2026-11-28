"""Explicit publication submit/retry and durable outcomes; no worker/source/native execution."""
from dataclasses import dataclass
from urllib.parse import quote
from compass_czi63x.contracts import require
from .foundation_client import ClientError
from .source_inventory import SourceInventoryView
from .source_publication_client import SourcePublicationClient, PublicationPrepared, endpoint
from .pending_source_publication_command import (
    PendingSourcePublicationCommand, SourcePublicationJournal, accepted_publication_receipt)
from .pending_byte_command import PendingCommandError
from .source_publication_rejection import InitialRejectedPublicationArchive, STATES as INITIAL_REJECTION_STATES


@dataclass(frozen=True)
class PublicationOutcome:
    record: PendingSourcePublicationCommand
    state: str
    receipt: object = None
    archive_saved: bool = False
    error: str | None = None
    receipt_origin: str | None = None
    error_code: str | None = None
    http_status: int | None = None
    validation_status: int | None = None
    rejection: object = None
    rejection_archive_saved: bool = False


@dataclass(frozen=True)
class PublicationRecipient:
    record_sha256: str
    endpoint: tuple
    cache_generation: int
    workspace_json: str


class SourcePublicationGateway:
    def __init__(self, client, profile, profile_root, *, journal_root=None):
        self.client, self.profile = client, profile
        self.reads = SourcePublicationClient(client,profile,profile_root)
        self.journal_root = client.pending_directory if journal_root is None else journal_root

    def journal(self, record):
        return SourcePublicationJournal(self.journal_root,namespace_id=record.identity["namespace_id"],
            environment_kind=record.identity["environment_kind"])

    def _session(self, record, guard):
        record.require_profile(self.profile)
        return self.reads.session(record.workspace,expected_endpoint=record.endpoint,guard=guard)

    def _new_current(self, session, record):
        r = record.request.to_dict()
        snapshot = session.http(self.client.snapshot,
            "/v1/projects/" + quote(r["project_id"],safe="") + "/sources",force=True)
        current = SourceInventoryView.parse(snapshot,project_id=r["project_id"],environment_kind=r["environment_kind"])
        source = r["original_native_plan"]["source_plan"]["source_record"]
        require(current.snapshot.revision == r["expected_registry_revision"]
            and current.snapshot.data["source_manifest_revision"] == r["expected_source_manifest_revision"]
            and any(row.to_dict() == source for row in current.sources),
            "Selected current original/CAS/manifest changed; new submit is closed.",
            code="UI_SOURCE_PUBLICATION_CURRENT_SOURCE_CHANGED",status=409)
        session.verify()

    def _send_saved(self, journal, record, session, *, replay):
        origin = "EXACT_COMMAND_REPLAY" if replay else "DIRECT_REPLY"
        # Checks before crossing the mutation boundary; failure here is not an unknown POST.
        journal.verify_original(record)
        session.check()
        try:
            receipt = self.client.submit("POST",record.data["recipient"]["path"],record.command,
                workspace_revision=record.workspace.revision)
        except Exception as error:
            # Only the client can report an actual transport HTTP status here.
            # A rejected replay says nothing about whether its earlier attempt committed.
            status = getattr(error,"status",None) if isinstance(error,ClientError) else None
            local_status = None if isinstance(error,ClientError) else getattr(error,"status",None)
            code = getattr(error,"code",None)
            if not replay and isinstance(error,ClientError) and status == 409 and code == "REVISION_CONFLICT":
                try:
                    observation = InitialRejectedPublicationArchive.observe(record,error)
                except (ValueError,TypeError,AttributeError,PendingCommandError):
                    observation = None
                if observation is not None:
                    try:
                        saved = journal.save_initial_rejection(record,observation)
                    except Exception as failure:
                        return PublicationOutcome(record,"INITIAL_REJECTION_ARCHIVE_PENDING",
                            error=str(failure),error_code=code,http_status=status,
                            rejection=observation,rejection_archive_saved=False)
                    return PublicationOutcome(record,"INITIAL_REJECTION_OBSERVED",
                        error=str(error),error_code=code,http_status=status,
                        rejection=saved,rejection_archive_saved=True)
            state = ("UNKNOWN" if replay or code == "SOURCE_PUBLICATION_RECEIPT_INVALID"
                else "REJECTED_RESPONSE" if status in {400,401,403,404,409,413,415} else "UNKNOWN")
            detail = str(error)
            if replay and status is not None:
                detail = ("Последняя попытка получила HTTP "+str(status)+
                    "; исход первоначальной публикации остаётся неизвестным. "+detail)
            return PublicationOutcome(record,state,error=detail,
                error_code=code,http_status=status,validation_status=local_status)
        try:
            checked = accepted_publication_receipt(record,receipt)
        except Exception as error:
            # The server already replied; a local validator's 400 is not an HTTP rejection.
            status = getattr(receipt,"http_status",None)
            local_status = getattr(error,"status",None)
            detail = ("Получен ответ HTTP "+str(status)+
                "; локальная проверка квитанции не пройдена (status="+str(local_status)+"): "+str(error))
            return PublicationOutcome(record,"UNKNOWN",error=detail,
                error_code=getattr(error,"code",None),http_status=status,validation_status=local_status)
        receipt = checked
        # Never call GUI/context guards between a valid reply and durable archival.
        try:
            journal.save_accepted(record,receipt,origin=origin)
        except Exception as error:
            return PublicationOutcome(record,"ACCEPTED_ARCHIVE_PENDING",receipt,False,
                error=str(error),receipt_origin=origin)
        try:
            session.verify()
        except Exception as error:
            return PublicationOutcome(record,"ACCEPTED_HISTORICAL",receipt,True,
                error=str(error),receipt_origin=origin)
        return PublicationOutcome(record,"ACCEPTED_PUBLICATION",receipt,True,receipt_origin=origin)

    def submit(self, prepared, *, guard=None):
        require(isinstance(prepared,PublicationPrepared),"Independent prepared source publication required.")
        prepared = prepared.validated()
        require(prepared.proof.endpoint == endpoint(self.client)
            and prepared.proof.cache_generation == self.client.snapshot_cache_info()["generation"],
            "Prepared producer proof recipient/cache changed.",
            code="UI_SOURCE_PUBLICATION_READ_REVOKED",status=409)
        record = PendingSourcePublicationCommand.create(prepared,**self.client.connection_endpoint())
        with self.journal(record) as journal:
            if journal.load() is not None or journal.read_archive(record) is not None or journal.read_initial_rejection(record) is not None:
                raise PendingCommandError("An unresolved or accepted publication original exists; restore it.")
            session = self._session(record,guard)
            session.verify()
            self._new_current(session,record)
            # Full exact command/profile/workspace/retained hashes precede the first possible POST.
            journal.save_before_submit(record)
            return self._send_saved(journal,record,session,replay=False)

    def restore(self, environment_kind, *, record_sha256=None):
        # Explicit local reads only; neither history lookup nor retirement replays a command.
        with SourcePublicationJournal(self.journal_root,namespace_id=self.profile.project_id,
                environment_kind=environment_kind) as journal:
            record = journal.load()
            retired = False
            if record is None and record_sha256 is not None:
                accepted = journal.read_archive_by_sha(record_sha256)
                rejected = journal.read_initial_rejection_by_sha(record_sha256)
                if accepted is not None:
                    record = PendingSourcePublicationCommand.parse(accepted.data["original"])
                elif rejected is not None:
                    record = rejected.original
                    retired = True
            if record is None:return None
            record.require_profile(self.profile)
            accepted = journal.read_archive(record)
            rejected = journal.read_initial_rejection(record)
            if accepted is not None:
                return PublicationOutcome(record,"RESTORED_ACCEPTED_ARCHIVE",accepted.receipt,True,
                    receipt_origin=accepted.data["receipt_origin"])
            if rejected is not None:
                return PublicationOutcome(record,"INITIAL_REJECTION_RETIRED" if retired else "RESTORED_INITIAL_REJECTION",
                    rejection=rejected,rejection_archive_saved=True)
            return PublicationOutcome(record,"RESTORED_UNKNOWN")

    def verify_recipient(self, outcome, *, guard=None):
        self._require_unrejected(outcome)
        record = PendingSourcePublicationCommand.parse(outcome.record.data)
        session = self._session(record,guard)
        session.verify()
        return PublicationRecipient(record.sha256,session.recipient,session.generation,
            record.workspace.data_json)

    def retry_original(self, outcome, recipient=None, *, guard=None):
        self._require_unrejected(outcome)
        require(isinstance(outcome,PublicationOutcome),"Exact saved publication outcome required.")
        record = PendingSourcePublicationCommand.parse(outcome.record.data)
        with self.journal(record) as journal:
            journal.verify_original(record)
            archived = journal.read_archive(record)
            if archived is not None:
                return PublicationOutcome(record,"RESTORED_ACCEPTED_ARCHIVE",archived.receipt,True,
                    receipt_origin=archived.data["receipt_origin"])
            if outcome.receipt is not None:
                # Repair uses the already received receipt; no HTTP, even if workspace changed.
                receipt = accepted_publication_receipt(record,outcome.receipt)
                require(outcome.receipt_origin in {"DIRECT_REPLY","EXACT_COMMAND_REPLAY"},
                    "Known received acceptance origin required.")
                try:
                    journal.save_accepted(record,receipt,origin=outcome.receipt_origin)
                except Exception as error:
                    return PublicationOutcome(record,"ACCEPTED_ARCHIVE_PENDING",receipt,False,
                        error=str(error),receipt_origin=outcome.receipt_origin)
                return PublicationOutcome(record,"ACCEPTED_HISTORICAL",receipt,True,
                    receipt_origin=outcome.receipt_origin)
            require(isinstance(recipient,PublicationRecipient)
                and recipient.record_sha256 == record.sha256 and recipient.endpoint == record.endpoint
                and recipient.cache_generation == self.client.snapshot_cache_info()["generation"]
                and recipient.workspace_json == record.workspace.data_json,
                "Separate explicit authenticated original recipient observation required.",
                code="UI_SOURCE_PUBLICATION_RECIPIENT_REQUIRED",status=409)
            session = self._session(record,guard)
            session.verify()
            # No new-source/PROVISIONAL/current-CAS/file preflight here. Exact server replay owns it.
            return self._send_saved(journal,record,session,replay=True)

    def finalize(self, outcome):
        record = PendingSourcePublicationCommand.parse(outcome.record.data)
        with self.journal(record) as journal:
            journal.verify_original(record)
            archive = journal.read_archive(record)
            require(archive is not None,"Exact durable accepted archive required to resolve pending.")
            if outcome.receipt is not None:
                require(archive.receipt.body == accepted_publication_receipt(record,outcome.receipt).body,
                    "Shown accepted receipt differs.")
            journal.resolve_accepted(record)
            return PublicationOutcome(record,"ARCHIVED_ACCEPTED_PUBLICATION",archive.receipt,True,
                receipt_origin=archive.data["receipt_origin"])

    def _require_unrejected(self, outcome):
        require(isinstance(outcome,PublicationOutcome),"Exact saved publication outcome required.")
        require(outcome.rejection is None and outcome.state not in INITIAL_REJECTION_STATES,
            "Known initial rejection has a separate local history/retirement path; no stale POST.",
            code="UI_SOURCE_PUBLICATION_INITIAL_REJECTION_LOCAL_ONLY",status=409)
        with self.journal(outcome.record) as journal:
            require(journal.read_initial_rejection(outcome.record) is None,
                "Restore the durable initial rejection; do not replay it.",
                code="UI_SOURCE_PUBLICATION_INITIAL_REJECTION_LOCAL_ONLY",status=409)

    def repair_initial_rejection(self, outcome):
        require(isinstance(outcome,PublicationOutcome) and outcome.rejection is not None
            and outcome.state in INITIAL_REJECTION_STATES and outcome.state != "INITIAL_REJECTION_RETIRED",
            "The exact received initial rejection observation is required; UNKNOWN cannot be repaired as rejection.")
        record = PendingSourcePublicationCommand.parse(outcome.record.data).require_profile(self.profile)
        observation = InitialRejectedPublicationArchive.parse(outcome.rejection.data)
        require(observation.original.record_json == record.record_json,"Initial rejection original differs.")
        with self.journal(record) as journal:
            journal.verify_original(record)
            saved = journal.save_initial_rejection(record,observation)
        return PublicationOutcome(record,"INITIAL_REJECTION_OBSERVED",
            rejection=saved,rejection_archive_saved=True)

    def retire_initial_rejection(self, outcome):
        require(isinstance(outcome,PublicationOutcome) and outcome.rejection is not None
            and outcome.rejection_archive_saved and outcome.state in INITIAL_REJECTION_STATES
            and outcome.state != "INITIAL_REJECTION_ARCHIVE_PENDING",
            "Durable known initial rejection required; UNKNOWN is never eligible.")
        record = PendingSourcePublicationCommand.parse(outcome.record.data).require_profile(self.profile)
        observation = InitialRejectedPublicationArchive.parse(outcome.rejection.data)
        with self.journal(record) as journal:
            archived = journal.read_initial_rejection(record)
            require(archived is not None and archived.record_json == observation.record_json,
                "Exact durable initial rejection evidence differs.")
            journal.retire_initial_rejection(record)
        return PublicationOutcome(record,"INITIAL_REJECTION_RETIRED",
            rejection=archived,rejection_archive_saved=True)
