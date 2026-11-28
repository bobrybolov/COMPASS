"""Read-only accepted source-command/copy REPORT lineage, bound to independent originals."""
from dataclasses import dataclass
import json
from urllib.parse import quote
from compass_czi63x.contracts import canonical,identifier,closed
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.sources import SourceProfile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.source_copy_lineage import SourceCopyLineageRequest,SourceCopyLineage
from .foundation_client import Command,AdministrativeReceipt,Snapshot,ClientError
from .source_inventory import SourceInventoryView
from .input_copy_presentation import _registry


def invalid(message):
    return ClientError("UI_INVALID_SOURCE_COPY_ORIGINAL",message)


@dataclass(frozen=True)
class SourceCopyOriginal:
    profile:SourceProfile
    project_id:str
    source_id:str
    command:Command
    receipt:AdministrativeReceipt
    workspace:WorkspaceIdentityView
    registry:Snapshot
    inventory:SourceInventoryView
    request:SourceCopyLineageRequest

    @classmethod
    def capture(cls,*,profile,project_id,source_id,command,receipt,workspace,registry,inventory):
        try:
            if (not isinstance(profile,SourceProfile) or not identifier(project_id) or not identifier(source_id)
                or not isinstance(command,Command) or not isinstance(receipt,AdministrativeReceipt)
                or not isinstance(workspace,WorkspaceIdentityView) or not isinstance(inventory,SourceInventoryView)):
                raise ValueError("separately saved command/accepted receipt and current context required")
            workspace=WorkspaceIdentityView.from_dict(workspace.to_dict())
            env=command.environment_kind
            identity=dict(namespace_id=profile.project_id,source_fingerprint=profile.source_fingerprint,environment_kind=env)
            if any(workspace.to_dict()[k]!=v for k,v in identity.items()):raise ValueError("foreign workspace")
            registry=_registry(registry,revision=registry.revision,project_id=project_id,environment_kind=env)
            inventory=SourceInventoryView.parse(inventory.snapshot,project_id=project_id,environment_kind=env)
            body=json.loads(command.to_bytes())
            # Revalidate Command even when a caller constructed the frozen dataclass directly.
            command=Command.create(body["payload"],expected_revision=body["expected_revision"],
                environment_kind=env,command_id=body["command_id"])
            accepted=receipt.body
            closed(accepted,{"command_id","accepted","job_id","plan_id","new_revision","environment_kind","blockers"})
            if (receipt.http_status!=200 or type(receipt.http_status) is not int or accepted["accepted"] is not True
                or accepted!=dict(command_id=command.command_id,accepted=True,job_id=None,plan_id=None,
                    new_revision=receipt.new_revision,environment_kind=env,blockers=[])
                or receipt.command_id!=command.command_id or receipt.environment_kind!=env):
                raise ValueError("exact administrative receipt required; no int true or byte-job receipt")
            record=body["payload"]["record"]
            if record not in [s.to_dict() for s in inventory.sources] or record["id"]!=source_id:
                raise ValueError("explicit source is not active in independently read inventory")
            request=SourceCopyLineageRequest.from_dict(dict(schema_version="source-copy-lineage-request/1",
                **identity,biological_project_id=project_id,source_revision_id=source_id,
                expected_workspace_revision=workspace.revision,expected_registry_revision=registry.revision,
                expected_source_manifest_revision=inventory.snapshot.data["source_manifest_revision"],
                expected_registration_revision=receipt.new_revision,original_source_command=body,
                expected_source_command_sha256=hash_value(body)))
            return cls(profile,project_id,source_id,command,receipt,workspace,registry,inventory,request)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise invalid("Нужны независимые сохранённые command/accepted receipt, активный источник и текущие ревизии.") from error

    def validated(self):
        other=type(self).capture(profile=self.profile,project_id=self.project_id,source_id=self.source_id,
            command=self.command,receipt=self.receipt,workspace=self.workspace,registry=self.registry,inventory=self.inventory)
        if not isinstance(self.request,SourceCopyLineageRequest) or self.request.to_dict()!=other.request.to_dict():
            raise invalid("Запрос не совпал с отдельно сохранённым исходным контекстом.")
        return other

    @property
    def identity(self):
        r=self.request.to_dict()
        return {k:r[k] for k in ("namespace_id","source_fingerprint","environment_kind")}

    @property
    def path(self):
        return "/v1/projects/"+quote(self.project_id,safe="")+"/sources/"+quote(self.source_id,safe="")+"/copy-lineage"

    @property
    def key(self):
        return (self.request.sha256,hash_value(self.receipt.body),self.workspace.revision,
            self.registry.revision,self.inventory.snapshot.revision)


@dataclass(frozen=True)
class SourceCopyPresentation:
    original:SourceCopyOriginal
    snapshot:Snapshot
    lineage:SourceCopyLineage

    @classmethod
    def parse(cls,snapshot,*,original):
        try:
            if not isinstance(original,SourceCopyOriginal) or not isinstance(snapshot,Snapshot):
                raise ValueError("typed independent originals required")
            original=original.validated();r=original.request.to_dict()
            if (snapshot.resource_id!="source-copy-lineage/"+original.project_id+"/"+original.source_id
                or snapshot.environment_kind!=r["environment_kind"] or snapshot.state!="READY" or snapshot.blockers
                or snapshot.revision!=hash_value(snapshot.data)):
                raise ValueError("lineage snapshot identity/revision differs")
            lineage=SourceCopyLineage.from_dict(snapshot.data).require_request(original.request)
            if lineage.to_dict()["registration_receipt"]!=original.receipt.body:
                raise ValueError("lineage receipt cannot replace independently saved receipt")
            return cls(original,snapshot,lineage)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise ClientError("UI_INVALID_SOURCE_COPY_LINEAGE",
                "Связь не соответствует исходной команде и принятому receipt; scope не открыт.") from error

    @property
    def rows(self):
        d=self.lineage.to_dict();source=d["source_record"];report=d["copy_report"]
        producer=report["producer"]
        return (("Состояние","Связь принятой административной декларации с сохранённым copy REPORT"),
            ("Источник / проект",self.original.source_id+" / "+self.original.project_id),
            ("Source read / receipt","PROVISIONAL / NOT_VERIFIED / null"),
            ("Source SHA — только заявленное ожидание",source["content_sha256"] if source["content_sha256"] is not None else "Не установлен [null]"),
            ("Принятая команда / revision",self.original.command.command_id+" / "+self.original.receipt.new_revision),
            ("Manifest при регистрации",d["registration_manifest_revision"]),
            ("Текущий source manifest",d["current_manifest_revision"]),
            ("Copy REPORT — целостность","VERIFIED_COMMITTED_REPORT_ONLY"),
            ("Artifact / manifest / content",report["artifact_id"]+" / "+report["manifest_sha256"]+" / "+report["content_sha256"]),
            ("Записанный producer",producer["job_id"]+" / "+producer["attempt_id"]+" / "+str(producer["fencing_token"])),
            ("Текущие source / cache / location","NOT_REVALIDATED / NOT_REVALIDATED / NOT_REVALIDATED"),
            ("Текущие process / resources","NOT_REVALIDATED / NOT_REVALIDATED"),
            ("Native / geometry / roles","NOT_RUN / NOT_QUALIFIED / NOT_RESOLVED"),
            ("Import / arrays / science","NOT_GRANTED / NOT_GRANTED / NOT_RUN"),
            ("Биологическая принадлежность","ORIGINAL_PLAN_NOT_VERIFIED_BY_LINEAGE"))


def read_source_copy_lineage(client,original,*,prior=None):
    if not isinstance(original,SourceCopyOriginal):raise invalid("Нет отдельно сохранённой команды и принятого receipt.")
    original=original.validated();generation=client.snapshot_cache_info()["generation"]
    def guard():
        if client.workspace_identity(**original.identity).revision!=original.workspace.revision:
            raise ClientError("UI_SOURCE_COPY_WORKSPACE_CHANGED","Workspace изменилось; исходная привязка отозвана.")
        _registry(client.snapshot("/v1/registry",force=True),revision=original.registry.revision,
            project_id=original.project_id,environment_kind=original.command.environment_kind)
        inv=SourceInventoryView.parse(client.snapshot("/v1/projects/"+quote(original.project_id,safe="")+"/sources",force=True),
            project_id=original.project_id,environment_kind=original.command.environment_kind)
        if inv.snapshot.data!=original.inventory.snapshot.data:
            raise ClientError("UI_SOURCE_COPY_INVENTORY_CHANGED","Активный источник или manifest изменился; нужен новый исходный контекст.")
        if client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","Контекст чтения связи сброшен.")
    if prior is not None:
        if not isinstance(prior,SourceCopyPresentation) or prior.original.key!=original.key:
            raise invalid("Ответ304 требует ту же отдельно сохранённую исходную привязку.")
        prior=SourceCopyPresentation.parse(prior.snapshot,original=original)
    guard()
    source=client.snapshot("/v1/profiles/source",force=True)
    if (source.resource_id!="source-profile" or source.state!="READY" or source.blockers
        or source.environment_kind!="DOCUMENT_ONLY" or source.revision!=original.profile.profile_sha256
        or source.data!=original.profile.to_dict()):raise invalid("Source profile не совпал с принятой редакцией.")
    status,value=client._request("POST",original.path,body=canonical(original.request.to_dict()).encode(),
        workspace_revision=original.workspace.revision,etag=None if prior is None else prior.snapshot.revision)
    if status==304:
        if prior is None:raise invalid("Для304 нет прежнего результата той же исходной привязки.")
        result=prior
    elif status==200:result=SourceCopyPresentation.parse(Snapshot.parse(value),original=original)
    else:raise invalid("Неподдержанный исход чтения связи.")
    guard()
    return result
