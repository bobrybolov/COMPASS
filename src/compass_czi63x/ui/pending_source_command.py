"""Versioned private source-command journal. Byte journals and scientific artifacts are unchanged."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
import json,os,uuid
from compass_czi63x.contracts import canonical,closed
from compass_czi63x.sources import parse_json
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.cached_source_declaration import CachedSourceDeclarationDraft
from compass_czi63x.cached_source_expectation import CachedSourceHashExpectationDraft
from compass_czi63x.source_command_receipt import SourceCommandReceiptRequest,SourceCommandReceiptStatus
from .foundation_client import Command,AdministrativeReceipt
from .pending_byte_command import PendingByteJournal,PendingCommandError
from .cached_source_presentation import CachedSourceDraftPresentation
from .cached_source_expectation_presentation import CachedSourceExpectationPresentation

SCHEMA="compass.ui-pending-source-command/1"
MAX_BYTES=524288


def accepted_receipt(record,body):
    body=parse_json(canonical(body).encode(),"source administrative receipt")
    closed(body,{"command_id","accepted","job_id","plan_id","new_revision","environment_kind","blockers"})
    if (body["accepted"] is not True or not sha(body["new_revision"]) or body!=dict(
        command_id=record.command.command_id,accepted=True,job_id=None,plan_id=None,
        new_revision=body["new_revision"],environment_kind=record.data["environment_kind"],blockers=[])):
        raise PendingCommandError("Receipt differs from exact administrative source command.")
    return AdministrativeReceipt(body["command_id"],body["new_revision"],body["environment_kind"],canonical(body),200)


@dataclass(frozen=True)
class PendingSourceCommand:
    record_json:str

    @property
    def data(self):return json.loads(self.record_json)
    @property
    def sha256(self):return self.data["record_sha256"]
    @property
    def workspace(self):return WorkspaceIdentityView.from_dict(self.data["workspace"])
    @property
    def command(self):
        c=self.data["draft"]["command"]
        return Command.create(c["payload"],expected_revision=c["expected_revision"],
            environment_kind=c["environment_kind"],command_id=c["command_id"])
    @property
    def identity(self):
        d=self.data;return {k:d[k] for k in ("namespace_id","source_fingerprint","environment_kind")}
    @property
    def query(self):
        d=self.data
        return SourceCommandReceiptRequest.from_dict(dict(schema_version="source-command-receipt-request/1",
            **self.identity,biological_project_id=d["biological_project_id"],source_revision_id=d["source_revision_id"],
            expected_workspace_revision=self.workspace.revision,original_source_command=json.loads(self.command.to_bytes()),
            expected_source_command_sha256=d["command_sha256"]))

    @classmethod
    def create(cls,view,*,host,port):
        if isinstance(view,CachedSourceDraftPresentation):
            view=CachedSourceDraftPresentation.parse(view.draft.to_dict(),attempt=view.attempt)
            original=view.attempt.original
        elif isinstance(view,CachedSourceExpectationPresentation):
            view=CachedSourceExpectationPresentation.parse(view.draft.to_dict(),attempt=view.attempt)
            original=view.attempt.base.original
        else:raise PendingCommandError("Complete independent source draft required.")
        draft=view.draft.to_dict();r=draft["command"]["payload"]["record"]
        data=dict(schema_version=SCHEMA,namespace_id=original.request.namespace_id,
            source_fingerprint=original.request.source_fingerprint,environment_kind=original.request.environment_kind,
            biological_project_id=original.request.project_id,source_revision_id=r["id"],
            workspace=original.workspace.to_dict(),draft=draft,command_sha256=draft["command_sha256"],
            recipient=dict(host=host,port=port,method="POST",
                path="/v1/projects/"+quote(original.request.project_id,safe="")+"/source-revisions"),
            outcome="OUTCOME_UNCONFIRMED")
        data["record_sha256"]=hash_value(data);return cls.parse(data)

    @classmethod
    def parse(cls,data):
        try:
            closed(data,{"schema_version","namespace_id","source_fingerprint","environment_kind","biological_project_id",
                "source_revision_id","workspace","draft","command_sha256","recipient","outcome","record_sha256"})
            if data["schema_version"]!=SCHEMA or data["outcome"]!="OUTCOME_UNCONFIRMED":
                raise ValueError("unknown source journal schema/outcome")
            draft=data["draft"];kind=draft["schema_version"]
            if kind=="cached-source-declaration-draft/1":
                checked=CachedSourceDeclarationDraft.from_dict(draft);request=draft["request"]
            elif kind=="cached-source-hash-expectation-draft/1":
                checked=CachedSourceHashExpectationDraft.from_dict(draft);request=draft["request"]["declaration_request"]
            else:raise ValueError("only exact published144/145 drafts supported")
            workspace=WorkspaceIdentityView.from_dict(data["workspace"])
            identity={k:data[k] for k in ("namespace_id","source_fingerprint","environment_kind")}
            if (any(workspace.to_dict()[k]!=v for k,v in identity.items())
                or any(request["location_request"][k]!=v for k,v in identity.items())
                or request["biological_project_id"]!=data["biological_project_id"]
                or request["source_revision_id"]!=data["source_revision_id"]
                or workspace.revision!=draft["required_workspace_revision"]
                or draft["command_sha256"]!=data["command_sha256"]):
                raise ValueError("journal identity differs from original request")
            endpoint=data["recipient"];closed(endpoint,{"host","port","method","path"})
            if (endpoint["host"]!="127.0.0.1" or type(endpoint["port"]) is not int
                or not 1<=endpoint["port"]<=65535 or endpoint["method"]!="POST"
                or endpoint["path"]!="/v1/projects/"+quote(data["biological_project_id"],safe="")+"/source-revisions"):
                raise ValueError("exact original loopback recipient required")
            if hash_value({k:v for k,v in data.items() if k!="record_sha256"})!=data["record_sha256"]:
                raise ValueError("journal digest mismatch")
            raw=canonical(data)
            if len(raw.encode())>MAX_BYTES:raise ValueError("source journal byte budget")
            result=cls(raw);result.query
            return result
        except (ValueError,KeyError,TypeError,AttributeError,RecursionError) as error:
            raise PendingCommandError("Invalid pending source record; preserve it and block submission.") from error


@dataclass(frozen=True)
class AcceptedSourceArchive:
    record_json:str
    @property
    def data(self):return json.loads(self.record_json)

    @classmethod
    def create(cls,record,receipt,*,origin,readback=None):
        data=dict(schema_version="compass.ui-accepted-source-command/1",original=record.data,
            receipt=receipt.body,receipt_origin=origin,readback=None if readback is None else readback.to_dict())
        data["archive_sha256"]=hash_value(data);return cls.parse(data)

    @classmethod
    def parse(cls,data):
        try:
            closed(data,{"schema_version","original","receipt","receipt_origin","readback","archive_sha256"})
            if data["schema_version"]!="compass.ui-accepted-source-command/1":raise ValueError("archive schema")
            record=PendingSourceCommand.parse(data["original"]);receipt=accepted_receipt(record,data["receipt"])
            if data["receipt_origin"]=="DIRECT_REPLY":
                if data["readback"] is not None:raise ValueError("direct receipt cannot claim readback")
            elif data["receipt_origin"]=="EXACT_READBACK":
                status=SourceCommandReceiptStatus.from_dict(data["readback"]).require_request(record.query)
                if status.to_dict()["state"]!="ACCEPTED_ADMINISTRATIVE_DECLARATION" or status.to_dict()["receipt"]!=receipt.body:
                    raise ValueError("readback not exact accepted receipt")
            else:raise ValueError("unknown receipt evidence")
            if hash_value({k:v for k,v in data.items() if k!="archive_sha256"})!=data["archive_sha256"]:
                raise ValueError("archive digest mismatch")
            raw=canonical(data)
            if len(raw.encode())>2*MAX_BYTES:raise ValueError("accepted archive byte budget")
            return cls(raw)
        except (ValueError,KeyError,TypeError,AttributeError,RecursionError) as error:
            raise PendingCommandError("Invalid accepted source archive; preserve pending original.") from error


class SourceCommandJournal(PendingByteJournal):
    """Separate format/path; reuse existing private descriptors/flock without changing byte journal IO."""
    def __init__(self,root,*,namespace_id,environment_kind):
        super().__init__(Path(root)/"source-commands-v1",namespace_id=namespace_id,environment_kind=environment_kind)

    def __enter__(self):return self
    def __exit__(self,*_):self.close()

    def _read(self,name,maximum):
        self._open()
        try:fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=self._dir)
        except FileNotFoundError:return None
        except OSError as error:raise PendingCommandError("Source journal cannot be opened safely.") from error
        try:
            self._private(fd)
            if os.fstat(fd).st_size>maximum:raise PendingCommandError("Source journal byte budget.")
            with os.fdopen(fd,"rb",closefd=False) as stream:raw=stream.read(maximum+1)
            if len(raw)>maximum:raise PendingCommandError("Source journal byte budget.")
            return parse_json(raw,"UI source command journal")
        finally:os.close(fd)

    def load(self):
        data=self._read("pending.json",MAX_BYTES)
        if data is None:return None
        record=PendingSourceCommand.parse(data)
        if record.data["namespace_id"]!=self.namespace_id or record.data["environment_kind"]!=self.environment_kind:
            raise PendingCommandError("Source journal recipient differs.")
        return record

    def _create(self,name,raw):
        self._open();temporary=".source-"+str(uuid.uuid4())+".tmp";fd=None;created=False
        try:
            fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self._dir);created=True
            with os.fdopen(fd,"wb",closefd=False) as stream:stream.write(raw);stream.flush();os.fsync(fd)
            os.close(fd);fd=None
            os.link(temporary,name,src_dir_fd=self._dir,dst_dir_fd=self._dir,follow_symlinks=False)
            os.fsync(self._dir)
        except Exception as error:raise PendingCommandError("Source record not durably created; do not submit.") from error
        finally:
            if fd is not None:os.close(fd)
            if created:
                try:os.unlink(temporary,dir_fd=self._dir);os.fsync(self._dir)
                except FileNotFoundError:pass

    def read_archive_by_sha(self,record_sha256):
        # Digest is an explicit identifier, never an arbitrary path or history scan.
        if not sha(record_sha256):raise PendingCommandError("Exact original record SHA256 required.")
        data=self._read(record_sha256+".accepted.json",2*MAX_BYTES)
        if data is None:return None
        archive=AcceptedSourceArchive.parse(data)
        original=PendingSourceCommand.parse(archive.data["original"])
        if (original.sha256!=record_sha256 or original.data["namespace_id"]!=self.namespace_id
            or original.data["environment_kind"]!=self.environment_kind):
            raise PendingCommandError("Accepted archive filename or journal context differs.")
        return archive

    def read_archive(self,record):
        archive=self.read_archive_by_sha(record.sha256)
        if archive is not None and archive.data["original"]!=record.data:
            raise PendingCommandError("Accepted archive original differs.")
        return archive

    def save_before_submit(self,record):
        record=PendingSourceCommand.parse(record.data)
        if record.data["namespace_id"]!=self.namespace_id or record.data["environment_kind"]!=self.environment_kind:
            raise PendingCommandError("Source journal context mismatch.")
        if self.load() is not None:raise PendingCommandError("Unresolved source original already exists; no resend.")
        if self.read_archive(record) is not None:raise PendingCommandError("Exact source command already archived; no resend.")
        self._create("pending.json",record.record_json.encode())
        self.verify_original(record)

    def save_accepted(self,record,receipt,*,origin,readback=None):
        self.verify_original(record)
        new=AcceptedSourceArchive.create(record,receipt,origin=origin,readback=readback)
        old=self.read_archive(record)
        if old is not None:
            if old.data["receipt"]!=new.data["receipt"]:raise PendingCommandError("Prior accepted receipt differs.")
            return old
        self._create(record.sha256+".accepted.json",new.record_json.encode());return new

    def resolve_accepted(self,record):
        if self.read_archive(record) is None:raise PendingCommandError("Durable exact accepted archive required.")
        self.resolve(record)
