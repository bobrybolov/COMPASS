"""Independent immutable job/source/page capture; never derive originals from report payload."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from compass_czi63x.contracts import identifier,canonical
from compass_czi63x.records import sha
from compass_czi63x.sources import load_profile,SourceProfile
from compass_czi63x.queue_contract import JobSpec,hash_value
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_operation import NativePlaneObservationPlan
from compass_czi63x.native_plane_profile import plan_from_spec,report_spec
from compass_czi63x.native_plane_report_contract import FORMAT
from compass_czi63x.job_attempt_view import RecordedAttemptPage,validate_cursor
from .foundation_client import ClientError,Snapshot
from .native_plane_report_presentation import NativePlaneReportContext,NativePlaneReportAttempt
from .source_inventory import SourceInventoryView


def invalid(message):
    return ClientError("UI_NATIVE_PLANE_ORIGINAL_CAPTURE_INVALID",message)


@dataclass(frozen=True)
class NativePlaneOriginalRequest:
    namespace_id: str
    source_fingerprint: str
    project_id: str
    source_revision_id: str
    job_id: str
    artifact: ArtifactStorageStatus

    @classmethod
    def capture(cls,*,namespace_id,source_fingerprint,project_id,source_revision_id,job_id,artifact):
        try:
            if (not all(identifier(v) for v in (namespace_id,project_id,source_revision_id,job_id))
                    or not sha(source_fingerprint) or not isinstance(artifact,ArtifactStorageStatus)):
                raise ValueError("explicit namespace/project/source/job required")
            artifact=ArtifactStorageStatus.from_dict(artifact.to_dict());a=artifact.to_dict()
            if (a["state"]!="COMMITTED" or a["reason_code"] is not None
                    or a["spec"]["metadata"]["role"]!="REPORT" or a["spec"]["metadata"]["format"]!=FORMAT or a["job_id"]!=job_id):
                raise ValueError("original committed producer differs")
            return cls(namespace_id,source_fingerprint,project_id,source_revision_id,job_id,artifact)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise invalid("Нужны явные текущий проект, source revision, исходный job и принятый plane REPORT.") from exc

    def validated(self):
        return type(self).capture(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
            project_id=self.project_id,source_revision_id=self.source_revision_id,job_id=self.job_id,artifact=self.artifact)

    @property
    def key(self):
        return (self.namespace_id,self.source_fingerprint,self.project_id,self.source_revision_id,
                self.job_id,hash_value(self.artifact.to_dict()))


@dataclass(frozen=True)
class NativePlaneCapturedJob:
    request: NativePlaneOriginalRequest
    context: NativePlaneReportContext
    job: JobSpec
    plan: NativePlaneObservationPlan
    observed_inventory_revision: str

    @classmethod
    def capture(cls,*,request,context,job,observed_inventory_revision):
        try:
            if (not isinstance(request,NativePlaneOriginalRequest) or not isinstance(context,NativePlaneReportContext)
                    or not isinstance(job,JobSpec) or not sha(observed_inventory_revision)):
                raise ValueError("independent originals not provided")
            request=request.validated()
            context=NativePlaneReportContext.capture(profile=context.profile,biological_project_id=context.biological_project_id,
                source=context.source,environment_kind=context.environment_kind,workspace=context.workspace)
            job=JobSpec.from_dict(job.to_dict());spec=job.to_dict()
            plan=plan_from_spec(spec,context.profile);s=plan.source_plan.to_dict();a=request.artifact.to_dict()
            if (context.profile.project_id!=request.namespace_id
                    or context.profile.source_fingerprint!=request.source_fingerprint
                    or context.biological_project_id!=request.project_id or s["project_id"]!=request.project_id
                    or context.source.to_dict()["id"]!=request.source_revision_id
                    or s["source_record"]!=context.source.to_dict() or spec["id"]!=request.job_id
                    or spec["environment_kind"]!=context.environment_kind
                    or a["spec"]["metadata"]["environment_kind"]!=context.environment_kind
                    or report_spec(plan)!=a["spec"]
                    or a["spec"] not in spec["expected_artifacts"]):
                raise ValueError("independent source/project/job/artifact differs")
            return cls(request,context,job,plan,observed_inventory_revision)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise invalid("Исходная задача, отдельно прочитанная декларация источника и артефакт не совпали.") from exc

    def validated(self):
        expected=type(self).capture(request=self.request,context=self.context,job=self.job,
                                    observed_inventory_revision=self.observed_inventory_revision)
        if not isinstance(self.plan,NativePlaneObservationPlan) or expected.plan.to_dict()!=self.plan.to_dict():
            raise invalid("Typed plan отличается от отдельно прочитанного immutable job/spec.")
        return expected

    @property
    def key(self):
        return self.request.key+self.context.key+(hash_value(self.job.to_dict()),self.observed_inventory_revision)

    @property
    def rows(self):
        s=self.plan.source_plan.to_dict();d=self.plan.to_dict()
        return (("Проект / source revision",s["project_id"]+" / "+s["source_record"]["id"]),
            ("Файл — объявленная запись",s["source_record"]["relative_path"]),
            ("Заявленный размер, байт",str(s["source_record"]["size_bytes"])),
            ("Исходная задача",self.job.to_dict()["id"]),("Plan SHA256",self.plan.plan_sha256),
            ("Native selector — исходный",canonical(d["selector"])),
            ("Поколение исполнения — из плана",d.get("execution_generation","NOT_PROVIDED — legacy plan")),
            ("Текущее состояние CZI / процесса","Не перепроверялось"),
            ("Наблюдённая ревизия source registry",self.observed_inventory_revision),
            ("Ревизии в историческом плане",s["registry_revision"]+" / "+s["source_manifest_revision"]))


@dataclass(frozen=True)
class NativePlaneCapturedPage:
    original: NativePlaneCapturedJob
    snapshot: Snapshot
    page: RecordedAttemptPage
    after_fence: int
    limit: int

    @classmethod
    def capture(cls,*,original,snapshot,after_fence,limit):
        try:
            if not isinstance(original,NativePlaneCapturedJob) or not isinstance(snapshot,Snapshot):
                raise ValueError("original job/page missing")
            original=original.validated();validate_cursor(after_fence,limit)
            r=original.request
            if (snapshot.resource_id!="job-attempts/"+r.job_id or snapshot.state!="READY"
                    or snapshot.blockers or snapshot.environment_kind!=original.context.environment_kind
                    or snapshot.revision!=hash_value(snapshot.data)):
                raise ValueError("foreign attempt page envelope")
            page=RecordedAttemptPage.from_dict(snapshot.data).require_spec(original.job.to_dict())
            d=page.to_dict()
            if d["after_fence"]!=after_fence or d["limit"]!=limit:
                raise ValueError("foreign requested page")
            return cls(original,snapshot,page,after_fence,limit)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise invalid("Страница не связана с отдельно прочитанным job/spec и явными cursor/limit.") from exc

    def validated(self):
        expected=type(self).capture(original=self.original,snapshot=self.snapshot,
                                    after_fence=self.after_fence,limit=self.limit)
        if not isinstance(self.page,RecordedAttemptPage) or expected.page.to_dict()!=self.page.to_dict():
            raise invalid("Typed attempt page отличается от исходного snapshot.")
        return expected

    @property
    def key(self):
        return self.original.key+(self.after_fence,self.limit,self.snapshot.revision)

    def bind_selected(self,*,attempt_id,fencing_token):
        value=self.validated();a=value.original.request.artifact.to_dict()
        if (not identifier(attempt_id) or type(fencing_token) is not int or fencing_token<=0
                or (attempt_id,fencing_token)!=(a["attempt_id"],a["fencing_token"])
                or len([r for r in value.page.to_dict()["attempts"] if
                        (r["attempt_id"],r["fencing_token"])==(attempt_id,fencing_token)])!=1):
            raise invalid("Нужна явно выбранная producer attempt/fence именно этого артефакта.")
        return NativePlaneReportAttempt.capture(context=value.original.context,plan=value.original.plan,
            artifact=value.original.request.artifact,job=value.original.job,attempts=value.page)


@dataclass(frozen=True)
class NativePlaneOriginalReader:
    client: object
    profile_root: Path

    def _workspace(self,request,environment,generation,expected=None):
        value=self.client.workspace_identity(namespace_id=request.namespace_id,
            source_fingerprint=request.source_fingerprint,environment_kind=environment)
        if expected is not None and value.revision!=expected:
            raise ClientError("UI_NATIVE_PLANE_WORKSPACE_CHANGED","Workspace исходных сведений изменился.")
        if self.client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","Контекст захвата исходных сведений сброшен.")
        return value

    def job(self,request):
        if not isinstance(request,NativePlaneOriginalRequest):raise invalid("Исходный запрос не предоставлен.")
        request=request.validated();generation=self.client.snapshot_cache_info()["generation"]
        env=request.artifact.to_dict()["spec"]["metadata"]["environment_kind"]
        workspace=self._workspace(request,env,generation)
        profile=load_profile(Path(self.profile_root),expected_fingerprint=request.source_fingerprint)
        source=self.client.snapshot("/v1/profiles/source",force=True)
        if (profile.project_id!=request.namespace_id or source.resource_id!="source-profile"
                or source.environment_kind!="DOCUMENT_ONLY" or source.state!="READY" or source.blockers
                or source.revision!=profile.profile_sha256 or source.data!=profile.to_dict()):
            raise invalid("HTTP source profile не совпал с явно принятой локальной редакцией источников.")
        snap=self.client.snapshot("/v1/jobs/"+quote(request.job_id,safe="")+"/spec",force=True)
        if (snap.resource_id!="job-spec/"+request.job_id or snap.environment_kind!=env
                or snap.state!="READY" or snap.blockers or snap.revision!=hash_value(snap.data)):
            raise invalid("Immutable job/spec snapshot не подтверждён.")
        job=JobSpec.from_dict(snap.data)
        inventory=SourceInventoryView.parse(self.client.snapshot("/v1/projects/"+quote(request.project_id,safe="")
            +"/sources",force=True),project_id=request.project_id,environment_kind=env)
        sources=[s for s in inventory.sources if s.to_dict()["id"]==request.source_revision_id]
        if len(sources)!=1:raise invalid("Явная source revision отсутствует в прочитанном проектном реестре.")
        context=NativePlaneReportContext.capture(profile=profile,biological_project_id=request.project_id,
            source=sources[0],environment_kind=env,workspace=workspace)
        result=NativePlaneCapturedJob.capture(request=request,context=context,job=job,
                                             observed_inventory_revision=inventory.snapshot.revision)
        self._workspace(request,env,generation,workspace.revision)
        return result

    def page(self,original,*,after_fence,limit):
        if not isinstance(original,NativePlaneCapturedJob):raise invalid("Исходная задача не прочитана.")
        original=original.validated();validate_cursor(after_fence,limit)
        generation=self.client.snapshot_cache_info()["generation"];r=original.request;c=original.context
        self._workspace(r,c.environment_kind,generation,c.workspace.revision)
        path="/v1/jobs/"+quote(r.job_id,safe="")+f"/attempts?after_fence={after_fence}&limit={limit}"
        value=NativePlaneCapturedPage.capture(original=original,snapshot=self.client.snapshot(path,force=True),
                                             after_fence=after_fence,limit=limit)
        self._workspace(r,c.environment_kind,generation,c.workspace.revision)
        return value
