"""One explicit metadata source submit, durable unknown outcome, exact readback, no retry."""
from dataclasses import dataclass
from urllib.parse import quote
from compass_czi63x.contracts import canonical
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.source_command_receipt import SourceCommandReceiptStatus
from .foundation_client import Snapshot,ClientError
from .pending_source_command import PendingSourceCommand,SourceCommandJournal,accepted_receipt
from .source_copy_lineage_presentation import SourceCopyOriginal
from .source_inventory import SourceInventoryView
from .input_copy_presentation import _registry


@dataclass(frozen=True)
class SourceReceiptObservation:
    record:PendingSourceCommand
    snapshot:Snapshot
    status:SourceCommandReceiptStatus

    @classmethod
    def parse(cls,snapshot,*,record):
        try:
            record=PendingSourceCommand.parse(record.data);d=record.data
            if (not isinstance(snapshot,Snapshot) or snapshot.resource_id!="source-command-receipt/"+
                d["biological_project_id"]+"/"+record.command.command_id or snapshot.state!="READY" or snapshot.blockers
                or snapshot.environment_kind!=d["environment_kind"] or snapshot.revision!=hash_value(snapshot.data)):
                raise ValueError("source receipt snapshot differs")
            status=SourceCommandReceiptStatus.from_dict(snapshot.data).require_request(record.query)
            return cls(record,snapshot,status)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_SOURCE_RECEIPT","Квитанция не соответствует сохранённому pre-POST original.") from error

    @property
    def receipt(self):
        d=self.status.to_dict()
        return None if d["state"]=="NOT_RECORDED_AT_QUERY" else accepted_receipt(self.record,d["receipt"])


@dataclass(frozen=True)
class SourceSubmissionOutcome:
    record:PendingSourceCommand
    state:str
    receipt:object=None
    observation:object=None
    archive_saved:bool=False
    error:str|None=None
    archive:object=None


class SourceCommandGateway:
    def __init__(self,client,profile,*,root=None):
        self.client,self.profile=client,profile
        self.root=client.pending_directory if root is None else root

    def _journal(self,record):
        return SourceCommandJournal(self.root,namespace_id=self.profile.project_id,
            environment_kind=record.data["environment_kind"])

    def _guard(self,record,*,registry_original=False,generation=None):
        d=record.data;endpoint=self.client.connection_endpoint()
        if (d["namespace_id"]!=self.profile.project_id or d["source_fingerprint"]!=self.profile.source_fingerprint
            or endpoint!={k:d["recipient"][k] for k in ("host","port")}):
            raise ClientError("UI_SOURCE_COMMAND_RECIPIENT_CHANGED","Исходный recipient/profile изменился; pending сохранён.")
        workspace=self.client.workspace_identity(**record.identity)
        if workspace.revision!=record.workspace.revision:
            raise ClientError("UI_SOURCE_COMMAND_WORKSPACE_CHANGED","Workspace изменилось; исходная команда не переназначена.")
        source=self.client.snapshot("/v1/profiles/source",force=True)
        if (source.resource_id!="source-profile" or source.environment_kind!="DOCUMENT_ONLY" or source.state!="READY"
            or source.blockers or source.revision!=self.profile.profile_sha256 or source.data!=self.profile.to_dict()):
            raise ClientError("UI_SOURCE_COMMAND_PROFILE_CHANGED","Принятая редакция источников не совпала.")
        if registry_original:
            _registry(self.client.snapshot("/v1/registry",force=True),revision=record.command.expected_revision,
                project_id=d["biological_project_id"],environment_kind=d["environment_kind"])
        if generation is not None and self.client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","UI-контекст изменился; pending original сохранён.")
        return workspace

    def submit_draft(self,view):
        record=PendingSourceCommand.create(view,**self.client.connection_endpoint())
        with self._journal(record) as journal:
            # After this durable point, restore means UNKNOWN even if the first POST never began.
            journal.save_before_submit(record)
            generation=self.client.snapshot_cache_info()["generation"]
            try:
                self._guard(record,registry_original=True,generation=generation)
                direct=self.client.submit("POST",record.data["recipient"]["path"],record.command,
                    workspace_revision=record.workspace.revision)
                if type(direct.http_status) is not int or direct.http_status!=200:raise ValueError("source receipt must be200")
                receipt=accepted_receipt(record,direct.body)
            except Exception as error:
                return SourceSubmissionOutcome(record,"UNKNOWN",error=str(error))
            try:journal.save_accepted(record,receipt,origin="DIRECT_REPLY")
            except Exception as error:
                return SourceSubmissionOutcome(record,"ACCEPTED_ARCHIVE_PENDING",receipt,error=str(error))
            return SourceSubmissionOutcome(record,"ACCEPTED_ADMINISTRATIVE_ONLY",receipt,archive_saved=True)

    def restore(self,environment_kind):
        with SourceCommandJournal(self.root,namespace_id=self.profile.project_id,environment_kind=environment_kind) as journal:
            record=journal.load()
            if record is None:return None
            if record.data["source_fingerprint"]!=self.profile.source_fingerprint:
                raise ClientError("UI_SOURCE_COMMAND_PROFILE_CHANGED","Восстановленный original относится к другой редакции.")
            return SourceSubmissionOutcome(record,"RESTORED_UNKNOWN")

    def restore_archive(self,environment_kind,record_sha256):
        if not sha(record_sha256):
            raise ClientError("UI_INVALID_SOURCE_ARCHIVE_SHA","Укажите точный SHA256 исходной записи без сокращения.")
        with SourceCommandJournal(self.root,namespace_id=self.profile.project_id,environment_kind=environment_kind) as journal:
            if journal.load() is not None:
                raise ClientError("UI_SOURCE_ARCHIVE_PENDING_EXISTS",
                    "Незавершённый original сохранён. Сначала восстановите и разрешите его исход; архив его не заменяет.")
            archive=journal.read_archive_by_sha(record_sha256)
            if archive is None:
                raise ClientError("UI_SOURCE_ARCHIVE_NOT_FOUND",
                    "Принятый архив с этим точным SHA не найден. Это не отсутствие источника или разрешение повтора.")
            record=PendingSourceCommand.parse(archive.data["original"])
            if record.data["source_fingerprint"]!=self.profile.source_fingerprint:
                raise ClientError("UI_SOURCE_COMMAND_PROFILE_CHANGED","Архив относится к другой редакции источников.")
            receipt=accepted_receipt(record,archive.data["receipt"])
            # Local historical evidence only: never reconstruct a live snapshot from archived readback.
            return SourceSubmissionOutcome(record,"RESTORED_ARCHIVED_ADMINISTRATIVE_ONLY",
                receipt,archive_saved=True,archive=archive)

    def lookup(self,outcome,*,prior=None):
        record=PendingSourceCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            journal.verify_original(record);generation=self.client.snapshot_cache_info()["generation"]
            try:
                self._guard(record,generation=generation)
                if prior is not None:
                    if not isinstance(prior,SourceReceiptObservation) or prior.record.record_json!=record.record_json:
                        raise ValueError("304 requires same pre-POST original")
                    prior=SourceReceiptObservation.parse(prior.snapshot,record=record)
                path="/v1/projects/"+quote(record.data["biological_project_id"],safe="")+"/source-command-receipts"
                status,value=self.client._request("POST",path,body=canonical(record.query.to_dict()).encode(),
                    workspace_revision=record.workspace.revision,etag=None if prior is None else prior.snapshot.revision)
                if status==304:
                    if prior is None:raise ValueError("no same-original prior for304")
                    observed=prior
                elif status==200:observed=SourceReceiptObservation.parse(Snapshot.parse(value),record=record)
                else:raise ValueError("unsupported source receipt outcome")
                self._guard(record,generation=generation)
                receipt=observed.receipt
                if receipt is None:
                    return SourceSubmissionOutcome(record,"UNKNOWN_NOT_RECORDED_AT_QUERY",observation=observed)
                try:journal.save_accepted(record,receipt,origin="EXACT_READBACK",readback=observed.status)
                except Exception as error:
                    return SourceSubmissionOutcome(record,"ACCEPTED_ARCHIVE_PENDING",receipt,observed,error=str(error))
                return SourceSubmissionOutcome(record,"ACCEPTED_ADMINISTRATIVE_ONLY",receipt,observed,True)
            except Exception as error:
                return SourceSubmissionOutcome(record,"UNKNOWN",error=str(error))

    def finalize(self,outcome):
        record=PendingSourceCommand.parse(outcome.record.data)
        with self._journal(record) as journal:
            if outcome.receipt is None or not outcome.archive_saved:
                raise ClientError("UI_SOURCE_COMMAND_UNRESOLVED","Для завершения нужен durable accepted archive.")
            self._guard(record)
            archive=journal.read_archive(record)
            if archive is None or archive.data["receipt"]!=accepted_receipt(record,outcome.receipt.body).body:
                raise ValueError("accepted archive differs")
            journal.resolve_accepted(record)
            return SourceSubmissionOutcome(record,"ARCHIVED_ACCEPTED_ADMINISTRATIVE_ONLY",
                outcome.receipt,outcome.observation,True,archive=archive)

    def lineage_original(self,outcome):
        record=PendingSourceCommand.parse(outcome.record.data)
        if outcome.receipt is None or not outcome.archive_saved:
            raise ClientError("UI_SOURCE_COMMAND_UNRESOLVED","Нет принятого административного receipt и сохранённого original.")
        with self._journal(record) as journal:
            archive=journal.read_archive(record)
            if archive is None or archive.data["receipt"]!=outcome.receipt.body:raise ValueError("saved receipt differs")
        generation=self.client.snapshot_cache_info()["generation"];workspace=self._guard(record,generation=generation)
        project=record.data["biological_project_id"]
        registry=self.client.snapshot("/v1/registry",force=True)
        inventory=SourceInventoryView.parse(self.client.snapshot("/v1/projects/"+quote(project,safe="")+"/sources",force=True),
            project_id=project,environment_kind=record.data["environment_kind"])
        original=SourceCopyOriginal.capture(profile=self.profile,project_id=project,
            source_id=record.data["source_revision_id"],command=record.command,receipt=outcome.receipt,
            workspace=workspace,registry=registry,inventory=inventory)
        self._guard(record,generation=generation)
        _registry(self.client.snapshot("/v1/registry",force=True),revision=registry.revision,
            project_id=project,environment_kind=record.data["environment_kind"])
        return original
