"""S10 frozen copy-job metadata -> new explicit preflight selection; no job reuse or source IO."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
import json
from compass_czi63x.contracts import canonical
from compass_czi63x.queue_contract import JobSpec,hash_value
from compass_czi63x.sources import SourceProfile,load_profile
from compass_czi63x.input_copy_profile import SCOPE,OPERATION,task_from_spec,InputCopyTask
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import Snapshot,ClientError
from .queue_view import JobDetailView
from .input_copy_presentation import InputCopySelection,_registry

def invalid(message="План выбранной задачи не подтверждён."):
    return ClientError("UI_INVALID_COPY_JOB_PLAN",message)

@dataclass(frozen=True)
class CopyJobPlanRequest:
    namespace_id:str
    source_fingerprint:str
    spec_json:str

    @property
    def spec(self):return JobSpec.from_dict(json.loads(self.spec_json))
    @property
    def job_id(self):return self.spec.to_dict()["id"]
    @property
    def environment_kind(self):return self.spec.to_dict()["environment_kind"]
    @property
    def identity(self):
        return dict(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
                    environment_kind=self.environment_kind)
    @property
    def key(self):return hash_value(dict(**self.identity,original_job_spec=json.loads(self.spec_json)))

    @classmethod
    def capture(cls,detail,*,namespace_id,source_fingerprint):
        try:
            if not isinstance(detail,JobDetailView):raise ValueError("complete selected JobDetailView required")
            d=detail.spec.to_dict()
            checked=JobDetailView.parse(detail.snapshot,detail.spec_snapshot,job_id=d["id"],
                environment=d["environment_kind"],expected_fingerprint=source_fingerprint)
            if checked.spec_snapshot.revision!=hash_value(checked.spec_snapshot.data):
                raise ValueError("whole spec snapshot digest differs")
            return cls(namespace_id,source_fingerprint,canonical(checked.spec.to_dict())).validated()
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            if isinstance(error,ClientError):raise
            raise invalid("Нужны явно выбранные полные job/spec с согласованным task hash.") from error

    def validated(self):
        try:
            spec=self.spec;d=spec.to_dict()
            if (self.spec_json!=canonical(d) or d["namespace_id"]!=self.namespace_id
                or d["source_fingerprint"]!=self.source_fingerprint):
                raise ValueError("foreign namespace/source or changed original")
            if d["scope"]!=SCOPE or d["task_spec"].get("operation")!=OPERATION:
                raise ClientError("UI_COPY_JOB_PLAN_NOT_APPLICABLE","Выбранная задача не содержит поддерживаемый copy plan.")
            InputCopyTask.from_dict(d["task_spec"])
            return self
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            if isinstance(error,ClientError):raise
            raise invalid("Исходный immutable copy JobSpec повреждён или относится к другой редакции.") from error

@dataclass(frozen=True)
class CopyJobPlanCapture:
    request:CopyJobPlanRequest
    profile:SourceProfile
    workspace:WorkspaceIdentityView
    registry:Snapshot
    spec_snapshot:Snapshot
    selection:InputCopySelection

    @classmethod
    def build(cls,*,request,profile,workspace,registry,spec_snapshot):
        try:
            if not isinstance(request,CopyJobPlanRequest) or not isinstance(profile,SourceProfile):
                raise ValueError("independent request and accepted source profile required")
            request=request.validated()
            if (profile.project_id!=request.namespace_id or profile.source_fingerprint!=request.source_fingerprint
                or not isinstance(spec_snapshot,Snapshot) or spec_snapshot.resource_id!="job-spec/"+request.job_id
                or spec_snapshot.environment_kind!=request.environment_kind or spec_snapshot.state!="READY"
                or spec_snapshot.blockers or spec_snapshot.revision!=hash_value(spec_snapshot.data)
                or canonical(spec_snapshot.data)!=request.spec_json):
                raise ValueError("fresh spec differs from explicitly selected whole original")
            task=task_from_spec(request.spec.to_dict(),profile)
            selection=InputCopySelection.capture(**request.identity,
                project_id=task.plan.to_dict()["biological_project_id"],workspace=workspace,
                registry=registry,plans=(task.plan,))
            return cls(request,profile,workspace,registry,spec_snapshot,selection)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            if isinstance(error,ClientError):raise
            raise invalid("Новый ответ не совпал с выбранным copy JobSpec/профилем/проектом.") from error

    def validated(self):
        result=type(self).build(request=self.request,profile=self.profile,workspace=self.workspace,
            registry=self.registry,spec_snapshot=self.spec_snapshot)
        if not isinstance(self.selection,InputCopySelection) or self.selection.validated().key!=result.selection.key:
            raise invalid("Набор оценки отличается от полного плана выбранной задачи.")
        return result

@dataclass(frozen=True)
class CopyJobPlanReader:
    client:object
    profile_root:Path

    def capture(self,request):
        if not isinstance(request,CopyJobPlanRequest):raise invalid("Исходная выбранная задача не передана.")
        request=request.validated();generation=self.client.snapshot_cache_info()["generation"]
        profile=load_profile(self.profile_root,expected_fingerprint=request.source_fingerprint)
        task=task_from_spec(request.spec.to_dict(),profile)
        if profile.project_id!=request.namespace_id:raise invalid("Чужой namespace выбранной задачи.")
        project=task.plan.to_dict()["biological_project_id"]
        def source():
            value=self.client.snapshot("/v1/profiles/source",force=True)
            if (value.resource_id!="source-profile" or value.environment_kind!="DOCUMENT_ONLY"
                or value.state!="READY" or value.blockers or value.revision!=profile.profile_sha256
                or value.data!=profile.to_dict()):
                raise ClientError("UI_COPY_JOB_PROFILE_CHANGED","Принятый source profile изменился; план не передан.")
        workspace=self.client.workspace_identity(**request.identity);source()
        registry=self.client.snapshot("/v1/registry",force=True)
        _registry(registry,revision=registry.revision,project_id=project,environment_kind=request.environment_kind)
        spec=self.client.snapshot("/v1/jobs/"+quote(request.job_id,safe="")+"/spec",force=True)
        result=CopyJobPlanCapture.build(request=request,profile=profile,workspace=workspace,registry=registry,spec_snapshot=spec)
        if self.client.workspace_identity(**request.identity).revision!=workspace.revision:
            raise ClientError("UI_INPUT_COPY_WORKSPACE_CHANGED","Workspace изменилось при чтении плана; набор не передан.")
        _registry(self.client.snapshot("/v1/registry",force=True),revision=registry.revision,
                  project_id=project,environment_kind=request.environment_kind)
        source()
        if self.client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","UI cache/context изменился; план не передан.")
        return result
