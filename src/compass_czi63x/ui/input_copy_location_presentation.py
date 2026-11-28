"""Independent copy JobSpec/task binding and stat-only location view; no CZI byte access."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from compass_czi63x.contracts import canonical,identifier
from compass_czi63x.records import sha
from compass_czi63x.sources import SourceProfile,load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.queue_contract import JobSpec,hash_value
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.input_copy_profile import InputCopyTask,task_from_spec,report_spec
from compass_czi63x.input_copy_report_contract import InputCopyReportView,FORMAT
from compass_czi63x.input_copy_location_contract import InputCopyLocationRequest,InputCopyLocation
from .foundation_client import ClientError,Snapshot


def invalid(message):
    return ClientError("UI_INVALID_COPY_LOCATION_ORIGINAL",message)


@dataclass(frozen=True)
class CopyLocationOriginalRequest:
    namespace_id:str
    source_fingerprint:str
    project_id:str
    job_id:str
    artifact:ArtifactStorageStatus

    @classmethod
    def capture(cls,*,namespace_id,source_fingerprint,project_id,job_id,artifact):
        try:
            if (not all(identifier(v) for v in (namespace_id,project_id,job_id)) or len(job_id)>256
                or not sha(source_fingerprint) or not isinstance(artifact,ArtifactStorageStatus)):
                raise ValueError("explicit original recipient/job/artifact required")
            artifact=ArtifactStorageStatus.from_dict(artifact.to_dict());a=artifact.to_dict()
            if (a["state"]!="COMMITTED" or a["reason_code"] is not None or a["job_id"]!=job_id
                or a["spec"]["metadata"]["role"]!="REPORT" or a["spec"]["metadata"]["format"]!=FORMAT
                or a["descriptor"] is None or a["descriptor"]["binary_readable"] is not False
                or a["descriptor"]["byte_limit"]!=0):
                raise ValueError("committed original copy producer/descriptor required")
            return cls(namespace_id,source_fingerprint,project_id,job_id,artifact)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise invalid("Нужны явные проект, producer JobID и независимо прочитанный COMMITTED copy REPORT.") from error

    def validated(self):
        return type(self).capture(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
            project_id=self.project_id,job_id=self.job_id,artifact=self.artifact)

    @property
    def environment_kind(self):
        return self.artifact.to_dict()["spec"]["metadata"]["environment_kind"]

    @property
    def identity(self):
        return dict(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
            environment_kind=self.environment_kind)

    @property
    def key(self):
        return (self.namespace_id,self.source_fingerprint,self.project_id,self.job_id,
            hash_value(self.artifact.to_dict()))


@dataclass(frozen=True)
class CopyLocationOriginal:
    request:CopyLocationOriginalRequest
    profile:SourceProfile
    workspace:WorkspaceIdentityView
    job:JobSpec
    task:InputCopyTask

    @classmethod
    def capture(cls,*,request,profile,workspace,job):
        try:
            if (not isinstance(request,CopyLocationOriginalRequest) or not isinstance(profile,SourceProfile)
                or not isinstance(workspace,WorkspaceIdentityView) or not isinstance(job,JobSpec)):
                raise ValueError("independent full originals missing")
            request=request.validated()
            workspace=WorkspaceIdentityView.from_dict(workspace.to_dict())
            job=JobSpec.from_dict(job.to_dict());s=job.to_dict()
            task=task_from_spec(s,profile);plan=task.plan.to_dict();a=request.artifact.to_dict()
            if (profile.project_id!=request.namespace_id or profile.source_fingerprint!=request.source_fingerprint
                or any(workspace.to_dict()[k]!=v for k,v in request.identity.items())
                or s["id"]!=request.job_id or s["namespace_id"]!=request.namespace_id
                or s["environment_kind"]!=request.environment_kind
                or plan["biological_project_id"]!=request.project_id
                or a["spec"]!=report_spec(task) or a["spec"] not in s["expected_artifacts"]):
                raise ValueError("job/task/project/artifact differ")
            return cls(request,profile,workspace,job,task)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise invalid("Независимые job/task/план и исходный copy REPORT не совпали.") from error

    def validated(self):
        value=type(self).capture(request=self.request,profile=self.profile,workspace=self.workspace,job=self.job)
        if not isinstance(self.task,InputCopyTask) or self.task.to_dict()!=value.task.to_dict():
            raise invalid("Task отличается от независимого immutable JobSpec.")
        return value

    @property
    def location_request(self):
        r=self.request;a=r.artifact.to_dict()
        return InputCopyLocationRequest.from_dict(dict(schema_version="input-copy-location-request/1",
            **r.identity,biological_project_id=r.project_id,artifact_id=a["spec"]["metadata"]["id"],
            expected_workspace_revision=self.workspace.revision,expected_spec_sha256=hash_value(a["spec"]),
            expected_manifest_sha256=a["manifest_sha256"],
            expected_content_sha256=a["descriptor"]["artifact"]["content_sha256"],
            expected_task_sha256=self.task.sha256,expected_plan_sha256=self.task.plan.sha256))

    @property
    def key(self):
        return self.request.key+(self.profile.profile_sha256,self.workspace.revision,
            hash_value(self.job.to_dict()),self.task.sha256,self.location_request.sha256)

    @property
    def path(self):
        artifact_id=self.request.artifact.to_dict()["spec"]["metadata"]["id"]
        return "/v1/artifacts/"+quote(artifact_id,safe="")+"/input-cache-location"

    @property
    def rows(self):
        p=self.task.plan.to_dict()
        return (("Проект",self.request.project_id),("Producer JobID",self.request.job_id),
            ("Объявленный файл",p["source_record"]["relative_path"]),
            ("Объявленный размер",str(p["source_record"]["identity"]["size_bytes"])+" байт"),
            ("Task / plan SHA256",self.task.sha256+" / "+self.task.plan.sha256),
            ("Состояние исходника / процесса", "Не перепроверено [NOT_REVALIDATED]"),
            ("Место копии", "Ещё не запрошено; никаких CZI bytes или import grant"))


@dataclass(frozen=True)
class CopyLocationPresentation:
    original:CopyLocationOriginal
    snapshot:Snapshot
    location:InputCopyLocation

    @classmethod
    def parse(cls,snapshot,*,original):
        try:
            if not isinstance(original,CopyLocationOriginal):
                raise ValueError("independent original absent")
            original=original.validated();artifact=original.request.artifact.to_dict()
            if (not isinstance(snapshot,Snapshot)
                or snapshot.resource_id!="input-copy-location/"+artifact["spec"]["metadata"]["id"]
                or snapshot.environment_kind!=original.request.environment_kind
                or snapshot.state!="READY" or snapshot.blockers or snapshot.revision!=hash_value(snapshot.data)):
                raise ValueError("location snapshot mismatch")
            location=InputCopyLocation.from_dict(snapshot.data).require_original(original.location_request,original.task)
            report=InputCopyReportView.from_dict(location.to_dict()["copy_report"])
            report.require_artifact(artifact).require_job(original.job.to_dict()).require_task(original.task)
            return cls(original,snapshot,location)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise invalid("Место копии не соответствует независимым request/task/JobSpec и принятому REPORT.") from error

    @property
    def rows(self):
        d=self.location.to_dict();loc=d["location"];f=loc["file_identity"]
        return (("Наблюдение","Только файловые атрибуты [CACHED_FILE_STAT_ONLY]"),
            ("Путь копии",loc["absolute_path"]),("Файловая система",loc["filesystem"]),
            ("Mount только для чтения","Да" if loc["mount_read_only"] else "Нет"),
            ("Размер",str(f["size_bytes"])+" байт; 0 не означает valid-empty CZI"),
            ("mode / nlink / uid",f'{loc["mode"]:04o} / {loc["nlink"]} / {loc["uid"]}'),
            ("Файловые device / inode",str(f["device"])+" / "+str(f["inode"])),
            ("mtime_ns / ctime_ns",str(f["mtime_ns"])+" / "+str(f["ctime_ns"])),
            ("Ожидаемый SHA256 — исторический REPORT",d["expected_content_sha256"]),
            ("Текущие bytes / completion receipt","Не перепроверены [NOT_REVALIDATED]"),
            ("Источник / процессы / ресурсы","Не перепроверены [NOT_REVALIDATED]"),
            ("Импорт / source registration","NOT_GRANTED / NOT_PERFORMED"),
            ("Native format / геометрия / каналы","NOT_RUN / NOT_QUALIFIED / NOT_RESOLVED"),
            ("Копирование / наука / массивы","NOT_RUN / NOT_RUN / NOT_GRANTED"))


@dataclass(frozen=True)
class CopyLocationOriginalReader:
    client:object
    profile_root:Path

    def capture(self,request):
        if not isinstance(request,CopyLocationOriginalRequest):raise invalid("Исходный запрос не предоставлен.")
        request=request.validated();generation=self.client.snapshot_cache_info()["generation"]
        workspace=self.client.workspace_identity(**request.identity)
        profile=load_profile(Path(self.profile_root),expected_fingerprint=request.source_fingerprint)
        source=self.client.snapshot("/v1/profiles/source",force=True)
        if (source.resource_id!="source-profile" or source.state!="READY" or source.blockers
            or source.environment_kind!="DOCUMENT_ONLY" or source.revision!=profile.profile_sha256
            or source.data!=profile.to_dict()):
            raise invalid("HTTP source profile не совпал с явно принятой локальной редакцией.")
        value=self.client.snapshot("/v1/jobs/"+quote(request.job_id,safe="")+"/spec",force=True)
        if (value.resource_id!="job-spec/"+request.job_id or value.state!="READY" or value.blockers
            or value.environment_kind!=request.environment_kind or value.revision!=hash_value(value.data)):
            raise invalid("Immutable JobSpec не подтверждён.")
        original=CopyLocationOriginal.capture(request=request,profile=profile,workspace=workspace,
            job=JobSpec.from_dict(value.data))
        after=self.client.workspace_identity(**request.identity)
        if after.revision!=workspace.revision:
            raise ClientError("UI_COPY_LOCATION_WORKSPACE_CHANGED","Workspace изменилось при захвате JobSpec/task.")
        if self.client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","Контекст захвата исходных сведений сброшен.")
        return original


def read_copy_location(client,original,*,prior=None):
    if not isinstance(original,CopyLocationOriginal):raise invalid("Независимый task не захвачен.")
    original=original.validated();generation=client.snapshot_cache_info()["generation"]
    def guard():
        if client.workspace_identity(**original.request.identity).revision!=original.workspace.revision:
            raise ClientError("UI_COPY_LOCATION_WORKSPACE_CHANGED","Workspace изменилось; исходная привязка отозвана.")
        if client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","Контекст чтения места копии сброшен.")
    if prior is not None:
        if not isinstance(prior,CopyLocationPresentation) or prior.original.key!=original.key:
            raise invalid("Ответ304 требует ту же независимо сохранённую исходную привязку.")
        prior=CopyLocationPresentation.parse(prior.snapshot,original=original)
    guard()
    status,value=client._request("POST",original.path,
        body=canonical(original.location_request.to_dict()).encode(),
        workspace_revision=original.workspace.revision,etag=None if prior is None else prior.snapshot.revision)
    if status==304:
        if prior is None:raise invalid("Для304 нет прежнего наблюдения той же редакции.")
        result=prior
    elif status==200:result=CopyLocationPresentation.parse(Snapshot.parse(value),original=original)
    else:raise invalid("Неподдержанный исход наблюдения места.")
    guard()
    return result
