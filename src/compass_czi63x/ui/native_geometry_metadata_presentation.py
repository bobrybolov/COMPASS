"""Independent saved pitch/file-Z evidence; no grid, raw IO or dispatch grant."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical, require
from compass_czi63x.metadata_scalar_extraction import XmlExtractionLimits
from compass_czi63x.native_geometry_metadata import MAX_OUTPUT_BYTES, FLAGS
from compass_czi63x.native_geometry_metadata_view import NativeGeometryMetadataRequest, NativeGeometryMetadataView
from compass_czi63x.native_metadata_profile import plan_from_spec, report_spec
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import SourceProfile, load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView


def failure(error):
    if isinstance(error,ClientError):
        return error
    if isinstance(error,ContractError):
        return ClientError(error.code,error.message_ru,status=error.status)
    return ClientError("UI_GEOMETRY_METADATA_ORIGINALS_MISMATCH",
        "Независимые report/parent/producer/profile/dictionary/workspace/limits не совпали.",status=409)


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


def capacities(limits,max_output_bytes):
    checked = XmlExtractionLimits.from_dict(limits).to_dict()
    require(type(max_output_bytes) is int and 1 <= max_output_bytes <= MAX_OUTPUT_BYTES,
        "Explicit whole geometry metadata snapshot capacity required.",
        code="UI_GEOMETRY_METADATA_CAPACITY_REQUIRED",status=400)
    return checked


def checked_snapshot(value,resource,environment):
    require(isinstance(value,Snapshot) and value.resource_id==resource
        and value.environment_kind==environment and value.state=="READY" and not value.blockers
        and value.revision==hash_value(value.data),
        "Independent complete geometry metadata snapshot differs.",
        code="UI_GEOMETRY_METADATA_SNAPSHOT_MISMATCH",status=409)
    return value


def wire_body(snapshot):
    return dict(schema_version="snapshot/1",resource_id=snapshot.resource_id,
        revision=snapshot.revision,environment_kind=snapshot.environment_kind,state=snapshot.state,
        data=snapshot.data,blockers=snapshot.blockers)


@dataclass(frozen=True)
class GeometryMetadataAttempt:
    report: NativeReportPresentation
    parent: ArtifactStorageStatus
    job: JobSpec
    profile: SourceProfile
    workspace: WorkspaceIdentityView
    profile_snapshot: Snapshot
    dictionary_snapshot: Snapshot
    dictionary: DictionaryView
    request: NativeGeometryMetadataRequest

    @classmethod
    def capture(cls,*,report,parent,job,profile,workspace,profile_snapshot,dictionary_snapshot,
                limits,max_output_bytes):
        try:
            capacities(limits,max_output_bytes)
            require(isinstance(report,NativeReportPresentation) and isinstance(parent,ArtifactStorageStatus)
                and isinstance(job,JobSpec) and isinstance(profile,SourceProfile)
                and isinstance(workspace,WorkspaceIdentityView),"Independent full typed originals required.")
            parent=ArtifactStorageStatus.from_dict(parent.to_dict())
            job=JobSpec.from_dict(job.to_dict())
            workspace=WorkspaceIdentityView.from_dict(workspace.to_dict())
            saved=report.report.to_dict()
            report=NativeReportPresentation.from_snapshot(Snapshot(
                "artifact-report/"+saved["artifact_id"],hash_value(saved),saved["environment_kind"],
                "READY",canonical(saved),"[]"),parent=parent,
                namespace_id=profile.project_id,fingerprint=profile.source_fingerprint)
            require(isinstance(profile_snapshot,Snapshot) and profile_snapshot.resource_id=="source-profile"
                and profile_snapshot.environment_kind=="DOCUMENT_ONLY" and profile_snapshot.state=="READY"
                and not profile_snapshot.blockers and profile_snapshot.revision==profile.profile_sha256
                and profile_snapshot.data==profile.to_dict(),"Full accepted local/server source profile differs.",
                code="UI_GEOMETRY_METADATA_PROFILE_CHANGED",status=409)
            dictionary=DictionaryView.parse(dictionary_snapshot,profile_snapshot,
                expected_fingerprint=profile.source_fingerprint,expected_project_id=profile.project_id)
            # The producer is independent. Never take the original from a geometry response.
            plan=plan_from_spec(job.to_dict(),profile)
            require(saved["payload"]["plan"]==plan.to_dict()
                and parent.to_dict()["spec"]==report_spec(plan),
                "Independent producer plan differs from retained report/parent.",
                code="UI_GEOMETRY_METADATA_PRODUCER_CHANGED",status=409)
            w=workspace.to_dict()
            require(w["namespace_id"]==profile.project_id and w["source_fingerprint"]==profile.source_fingerprint
                and w["environment_kind"]==saved["environment_kind"],
                "Full authenticated workspace differs.",code="UI_GEOMETRY_METADATA_WORKSPACE_CHANGED",status=409)
            request=NativeGeometryMetadataRequest.from_dict(dict(
                schema_version="native-geometry-metadata-request/1",namespace_id=profile.project_id,
                source_fingerprint=profile.source_fingerprint,environment_kind=saved["environment_kind"],
                expected_workspace_revision=workspace.revision,expected_parent=parent.to_dict(),
                expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=dictionary.dictionary.to_dict()["dictionary_sha256"],
                original_native_plan=plan.to_dict(),original_job_spec=job.to_dict(),
                limits=limits,max_output_bytes=max_output_bytes)).require_report(
                    report.report,dictionary=dictionary.dictionary)
            return cls(report,parent,job,profile,workspace,profile_snapshot,dictionary_snapshot,dictionary,request)
        except (ContractError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise failure(error) from error

    def validated(self):
        options=self.request.to_dict()
        rebuilt=type(self).capture(report=self.report,parent=self.parent,job=self.job,profile=self.profile,
            workspace=self.workspace,profile_snapshot=self.profile_snapshot,
            dictionary_snapshot=self.dictionary_snapshot,limits=options["limits"],
            max_output_bytes=options["max_output_bytes"])
        require(rebuilt.request.data_json==self.request.data_json
            and rebuilt.dictionary.dictionary.to_dict()==self.dictionary.dictionary.to_dict(),
            "Typed geometry attempt differs; no rebinding.",code="UI_GEOMETRY_METADATA_ATTEMPT_CHANGED",status=409)
        return rebuilt

    @property
    def key(self):
        return hash_value(dict(request=self.request.to_dict(),report=self.report.report.to_dict(),
            profile=self.profile.to_dict(),workspace=self.workspace.to_dict(),
            dictionary=self.dictionary.dictionary.to_dict()))


@dataclass(frozen=True)
class GeometryMetadataPresentation:
    snapshot: Snapshot
    attempt: GeometryMetadataAttempt
    view: NativeGeometryMetadataView

    @classmethod
    def parse(cls,snapshot,attempt):
        try:
            require(isinstance(attempt,GeometryMetadataAttempt),"Independent geometry attempt required.")
            attempt=attempt.validated()
            saved=attempt.report.report.to_dict()
            checked_snapshot(snapshot,"native-geometry-metadata/"+saved["artifact_id"],saved["environment_kind"])
            require(len(canonical(wire_body(snapshot)).encode())<=attempt.request.to_dict()["max_output_bytes"],
                "Whole geometry snapshot exceeds the chosen bound.",code="GEOMETRY_METADATA_OUTPUT_LIMIT",status=413)
            view=NativeGeometryMetadataView.from_dict(snapshot.data,request=attempt.request,
                report=attempt.report.report,dictionary=attempt.dictionary.dictionary)
            return cls(snapshot,attempt,view)
        except (ContractError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise failure(error) from error

    @staticmethod
    def literal(value):
        return canonical(value)

    @staticmethod
    def state_text(state):
        return {"UNIT_VERIFIED_VALUE":"Единица подтверждена по источнику",
            "NON_POSITIVE":"Неположительный шаг; usable pitch отсутствует",
            "UNAVAILABLE":"Значение недоступно","DERIVATION_UNAVAILABLE":"Производная недоступна"
            }.get(state,"Сохранённое/неизвестное состояние")+" ["+str(state)+"]"

    def evidence_rows(self):
        d=self.view.to_dict()["evidence"]
        rows=[]
        for row in d["axis_pitch"]:
            raw,derived=row["native_observation"],row["derived_observation"]
            rows.append((row["axis"]+" / "+row["field_key"],canonical(dict(raw_value=raw["raw_value"],value=raw["value"])),
                canonical(raw["unit"])+" / "+raw["unit_status"],
                raw["status"]+" / "+canonical(raw["reason_code"]),
                "null" if derived is None else canonical(derived["value"])+" / "+canonical(derived["unit"]),
                canonical(row["pitch_um"]),self.state_text(row["state"])+" / "+canonical(row["reason_code"]),
                raw["id"]))
        for raw in d["file_z_specification"]["observations"]:
            rows.append((raw["field_key"],canonical(dict(raw_value=raw["raw_value"],value=raw["value"])),
                canonical(raw["unit"])+" / "+raw["unit_status"],
                raw["status"]+" / "+canonical(raw["reason_code"]),"NOT_DERIVED","NOT_APPLICABLE",
                "FILE_METADATA_NATIVE_VALUES",raw["id"]))
        return tuple(rows)

    def provenance_rows(self):
        d=self.view.to_dict();e=d["evidence"]
        rows=[("Среда / область",e["environment_kind"]+" / "+e["scope"]),
            ("Девять projection / всего definitions",str(e["projection_field_count"])+" / "+str(e["field_definition_count"])),
            ("Workspace / request SHA256",d["workspace_revision"]+" / "+d["request_sha256"]),
            ("Global XML / причина",e["global_xml_status"]+" / "+canonical(e["global_xml_reason_code"])),
            ("Native header — без исправления осей/диапазонов",canonical(e["native_header"])),
            ("File-Z unit policy",e["file_z_specification"]["unit_policy"])]
        rows += [(key,canonical(e[key])) for key in (
            "source_revision_id","source_registry_revision","source_manifest_revision","source_plan_sha256",
            "input_artifact_id","input_manifest_sha256","input_payload_sha256","metadata_capture_sha256",
            "dictionary_sha256","protocol_revision","protocol_source_sha256","scalar_extractor_revision",
            "extraction_limits","max_output_bytes")]
        rows += [(key,e[key]) for key in FLAGS]
        return tuple(rows)

    def coverage_rows(self):
        return tuple((row["field_key"],canonical(row)) for row in self.view.to_dict()["evidence"]["scalar_coverage"])


@dataclass(frozen=True)
class GeometryMetadataReadResult:
    presentation: GeometryMetadataPresentation
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class GeometryMetadataReader:
    client: object
    profile_root: Path

    def read(self,*,report,parent,namespace_id,fingerprint,limits,max_output_bytes,
             project_id=None,previous=None,selection_guard=None):
        try:
            def selection():
                require(selection_guard is None or selection_guard(),
                    "Geometry metadata selection was revoked before/after HTTP.",
                    code="UI_GEOMETRY_METADATA_READ_REVOKED",status=409)
            selection()
            limits=capacities(limits,max_output_bytes)
            require(isinstance(report,NativeReportPresentation) and isinstance(parent,ArtifactStorageStatus),
                "Independent retained complete report/parent required.")
            saved=report.report.to_dict();p=ArtifactStorageStatus.from_dict(parent.to_dict()).to_dict()
            require(p["state"]=="COMMITTED" and p["reason_code"] is None and p["descriptor"] is not None
                and p["spec"]["metadata"]["id"]==saved["artifact_id"],"Current independent COMMITTED parent required.")
            report=NativeReportPresentation.from_snapshot(Snapshot("artifact-report/"+saved["artifact_id"],
                hash_value(saved),saved["environment_kind"],"READY",canonical(saved),"[]"),
                parent=parent,namespace_id=namespace_id,fingerprint=fingerprint)
            require(project_id is None or report.source["project_id"]==project_id,
                "Retained report belongs to another biological project.",code="UI_GEOMETRY_METADATA_SOURCE_CHANGED",status=409)
            original_endpoint=endpoint(self.client)
            generation=self.client.snapshot_cache_info()["generation"]
            identity=dict(namespace_id=namespace_id,source_fingerprint=fingerprint,environment_kind=saved["environment_kind"])
            profile=load_profile(Path(self.profile_root),expected_fingerprint=fingerprint)
            require(profile.project_id==namespace_id,"Foreign source namespace.")
            def guard():
                selection()
                require(endpoint(self.client)==original_endpoint
                    and self.client.snapshot_cache_info()["generation"]==generation,
                    "Geometry metadata endpoint/cache changed.",code="UI_GEOMETRY_METADATA_READ_REVOKED",status=409)
            def workspace():
                guard()
                try:value=self.client.workspace_identity(**identity)
                except Exception:
                    guard();raise
                guard()
                value=WorkspaceIdentityView.from_dict(value.to_dict())
                require(value.to_dict()["namespace_id"]==namespace_id
                    and value.to_dict()["source_fingerprint"]==fingerprint
                    and value.to_dict()["environment_kind"]==identity["environment_kind"],
                    "Foreign full workspace.",code="UI_GEOMETRY_METADATA_WORKSPACE_CHANGED",status=409)
                return value
            before=workspace()
            def http(call,*args,**kwargs):
                guard()
                try:value=call(*args,**kwargs)
                except Exception:
                    guard();raise
                guard()
                require(workspace().to_dict()==before.to_dict(),"Full workspace changed during reply.",
                    code="UI_GEOMETRY_METADATA_WORKSPACE_CHANGED",status=409)
                require(load_profile(Path(self.profile_root),expected_fingerprint=fingerprint).to_dict()==profile.to_dict(),
                    "Full accepted local profile changed.",code="UI_GEOMETRY_METADATA_PROFILE_CHANGED",status=409)
                return value
            source=http(self.client.snapshot,"/v1/profiles/source",force=True)
            dictionary=http(self.client.snapshot,"/v1/profiles/metadata-dictionary",force=True)
            job_path="/v1/jobs/"+quote(p["job_id"],safe="")+"/spec"
            producer=checked_snapshot(http(self.client.snapshot,job_path,force=True),
                "job-spec/"+p["job_id"],identity["environment_kind"])
            attempt=GeometryMetadataAttempt.capture(report=report,parent=parent,job=JobSpec.from_dict(producer.data),
                profile=profile,workspace=before,profile_snapshot=source,dictionary_snapshot=dictionary,
                limits=limits,max_output_bytes=max_output_bytes)
            if previous is not None:
                require(isinstance(previous,GeometryMetadataReadResult) and previous.endpoint==original_endpoint
                    and previous.cache_generation==generation and previous.presentation.attempt.key==attempt.key,
                    "Prior geometry snapshot belongs to another exact attempt.",
                    code="UI_GEOMETRY_METADATA_PREVIOUS_STALE",status=409)
                GeometryMetadataPresentation.parse(previous.presentation.snapshot,attempt)
            path="/v1/artifacts/"+quote(saved["artifact_id"],safe="")+"/geometry-metadata"
            status,body=http(self.client._request,"POST",path,body=attempt.request.data_json.encode(),
                workspace_revision=before.revision,require_snapshot_etag=True,
                etag=None if previous is None else previous.presentation.snapshot.revision)
            if status==304 and body is None and previous is not None:
                snapshot=previous.presentation.snapshot
            elif status==200 and body is not None:
                snapshot=Snapshot.parse(body)
            else:
                raise ValueError("Exact complete original geometry snapshot required")
            presentation=GeometryMetadataPresentation.parse(snapshot,attempt)
            after_job=http(self.client.snapshot,job_path,force=True)
            after_source=http(self.client.snapshot,"/v1/profiles/source",force=True)
            after_dictionary=http(self.client.snapshot,"/v1/profiles/metadata-dictionary",force=True)
            require(after_job==producer and after_source==source and after_dictionary==dictionary
                and workspace().to_dict()==before.to_dict(),"Independent producer/profile/dictionary/workspace changed.",
                code="UI_GEOMETRY_METADATA_ORIGINALS_CHANGED",status=409)
            guard()
            return GeometryMetadataReadResult(presentation,original_endpoint,generation)
        except (ContractError,ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise failure(error) from error
