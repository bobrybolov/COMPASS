"""Saved P01 processing XML only; independent originals, no processing inference."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical
from compass_czi63x.metadata_processing_view import NativeProcessingXmlRequest, NativeProcessingXmlView
from compass_czi63x.metadata_scalar_extraction import XmlExtractionLimits
from compass_czi63x.native_metadata_profile import plan_from_spec, report_spec
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.sources import SourceProfile, load_profile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView


def failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_PROCESSING_XML_ORIGINALS_MISMATCH",
        "Отдельные исходные отчёт, parent, producer, профиль, словарь и пределы не совпали.")


def endpoint(client):
    return tuple(sorted(client.connection_endpoint().items()))


@dataclass(frozen=True)
class ProcessingXmlAttempt:
    report: NativeReportPresentation
    parent: ArtifactStorageStatus
    job: JobSpec
    profile: SourceProfile
    workspace: WorkspaceIdentityView
    profile_snapshot: Snapshot
    dictionary_snapshot: Snapshot
    dictionary: DictionaryView
    request: NativeProcessingXmlRequest

    @classmethod
    def capture(cls, *, report, parent, job, profile, workspace, profile_snapshot,
                dictionary_snapshot, limits, max_channels, max_processing_sections):
        try:
            if (not isinstance(report, NativeReportPresentation) or not isinstance(parent, ArtifactStorageStatus)
                    or not isinstance(job, JobSpec) or not isinstance(profile, SourceProfile)
                    or not isinstance(workspace, WorkspaceIdentityView)):
                raise ValueError("Independent typed report/parent/job/profile/workspace required")
            parent = ArtifactStorageStatus.from_dict(parent.to_dict())
            job = JobSpec.from_dict(job.to_dict())
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
            original = report.report.to_dict()
            report = NativeReportPresentation.from_snapshot(Snapshot(
                "artifact-report/"+original["artifact_id"], hash_value(original), original["environment_kind"],
                "READY", canonical(original), "[]"), parent=parent,
                namespace_id=profile.project_id, fingerprint=profile.source_fingerprint)
            if (not isinstance(profile_snapshot, Snapshot) or profile_snapshot.resource_id != "source-profile"
                    or profile_snapshot.environment_kind != "DOCUMENT_ONLY" or profile_snapshot.state != "READY"
                    or profile_snapshot.blockers or profile_snapshot.revision != profile.profile_sha256
                    or profile_snapshot.data != profile.to_dict()):
                raise ValueError("Full accepted local/server source profile differs")
            dictionary = DictionaryView.parse(dictionary_snapshot, profile_snapshot,
                expected_fingerprint=profile.source_fingerprint, expected_project_id=profile.project_id)
            plan = plan_from_spec(job.to_dict(), profile)
            saved, selected, w = report.report.to_dict(), parent.to_dict(), workspace.to_dict()
            if (canonical(saved["payload"]["plan"]) != plan.data_json
                    or selected["spec"] != report_spec(plan) or selected["job_id"] != job.to_dict()["id"]
                    or w["namespace_id"] != profile.project_id or w["source_fingerprint"] != profile.source_fingerprint
                    or w["environment_kind"] != saved["environment_kind"]
                    or saved["environment_kind"] != job.to_dict()["environment_kind"]):
                raise ValueError("Independent producer/parent/workspace/report plan differs")
            request = NativeProcessingXmlRequest.from_dict(dict(
                schema_version="native-processing-xml-request/1",
                namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
                environment_kind=saved["environment_kind"], expected_manifest_sha256=saved["manifest_sha256"],
                expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=dictionary.dictionary.to_dict()["dictionary_sha256"],
                limits=limits, max_channels=max_channels, max_processing_sections=max_processing_sections
            )).require_report(report.report, dictionary=dictionary.dictionary)
            return cls(report, parent, job, profile, workspace, profile_snapshot, dictionary_snapshot, dictionary, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    def validated(self):
        options = self.request.to_dict()
        rebuilt = type(self).capture(report=self.report, parent=self.parent, job=self.job,
            profile=self.profile, workspace=self.workspace, profile_snapshot=self.profile_snapshot,
            dictionary_snapshot=self.dictionary_snapshot, limits=options["limits"],
            max_channels=options["max_channels"], max_processing_sections=options["max_processing_sections"])
        if (rebuilt.request.data_json != self.request.data_json
                or rebuilt.dictionary.dictionary.to_dict() != self.dictionary.dictionary.to_dict()):
            raise failure(ValueError("Typed request/dictionary wrapper differs; no original rebinding"))
        return rebuilt

    @property
    def key(self):
        return hash_value(dict(report=self.report.report.to_dict(), parent=self.parent.to_dict(),
            producer=self.job.to_dict(), profile=self.profile.to_dict(), workspace=self.workspace.to_dict(),
            dictionary=self.dictionary.dictionary.to_dict(), request=self.request.to_dict()))


@dataclass(frozen=True)
class ProcessingXmlPresentation:
    snapshot: Snapshot
    attempt: ProcessingXmlAttempt
    view: NativeProcessingXmlView

    @classmethod
    def parse(cls, snapshot, attempt):
        try:
            if not isinstance(attempt, ProcessingXmlAttempt):
                raise ValueError("Original typed processing attempt required")
            attempt = attempt.validated()
            original = attempt.report.report.to_dict()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "metadata-processing-xml/"+original["artifact_id"]
                    or snapshot.environment_kind != original["environment_kind"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("Processing snapshot envelope/resource/environment/digest differs")
            view = NativeProcessingXmlView.from_dict(snapshot.data, request=attempt.request,
                report=attempt.report.report, dictionary=attempt.dictionary.dictionary)
            return cls(snapshot, attempt, view)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    @staticmethod
    def status_text(status):
        return {"PARSED":"XML разобран", "PRESENT":"Записано", "PRESENT_EMPTY":"Записан пустой раздел",
            "ABSENT":"Отсутствует", "UNREADABLE":"Не удалось однозначно прочитать",
            "VALID_EMPTY_RECORDED_COLLECTION":"Записанная коллекция пуста",
            "NOT_ESTABLISHED":"Не установлено"}.get(status,"Неизвестное состояние")+" ["+str(status)+"]"

    def summary_rows(self):
        d = self.view.to_dict()
        return (
            ("Среда / область чтения", d["environment_kind"]+" / "+d["read_scope"]),
            ("Global XML / причина", self.status_text(d["global_xml_status"])+" / "+str(d["global_xml_reason_code"])),
            ("XML-коллекция Channel / причина", self.status_text(d["channel_collection_state"])+" / "+str(d["channel_collection_reason_code"])),
            ("XML Channel элементов — не native C", "Не установлено [null]" if d["xml_channel_element_count"] is None else str(d["xml_channel_element_count"])),
            ("Записанных Processing разделов", "Не установлено [null]" if d["recorded_processing_section_count"] is None else str(d["recorded_processing_section_count"])),
            ("Факт обработки / reconstruction", d["processing_performed"]+" / "+d["reconstruction_status"]),
            ("Native channel mapping / наследование к плоскостям", d["native_channel_mapping"]+" / "+str(d["inherited_to_planes"])),
            ("Покрытие словаря", "2 provenance XML поля из76; остальные74 вне этого extractor"),
            ("Представление", d["representation"]),
            ("Текущий CZI / продвижение source", d["source_freshness"]+" / "+d["source_promotion"]),
            ("Raw / pixel-mask / science", d["raw_czi_io"]+" / "+d["pixel_or_mask_arrays"]+" / "+d["scientific_execution"]),
            ("SHA256 payload / manifest", d["input_payload_sha256"]+" / "+d["input_manifest_sha256"]),
            ("SHA256 словаря", d["dictionary_sha256"]),
            ("Явные пределы", canonical(d["limits"])),
        )

    @staticmethod
    def record_cells(row):
        ordinal=row["xml_channel_element_ordinal"]
        return (row["field_key"], "Файл [null ordinal]" if ordinal is None else str(ordinal)+" [XML ordinal]",
            ProcessingXmlPresentation.status_text(row["status"]), len(row["occurrences"]),
            str(row["reason_code"]), row["processing_performed"], "Не установлен [null native C]")

    def filtered_records(self, query):
        rows=self.view.to_dict()["records"]
        if query=="":
            return tuple(rows)
        folded=query.casefold()
        return tuple(row for row in rows if folded in canonical(row).casefold())


@dataclass(frozen=True)
class ProcessingXmlReadResult:
    presentation: ProcessingXmlPresentation
    workspace_revision: str
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class ProcessingXmlReader:
    client: object
    profile_root: Path

    @staticmethod
    def _snapshot(value, resource, environment):
        if (not isinstance(value, Snapshot) or value.resource_id != resource
                or value.environment_kind != environment or value.state != "READY" or value.blockers
                or value.revision != hash_value(value.data)):
            raise failure(ValueError("Independent saved snapshot resource/envelope/digest differs"))
        return value

    def _report(self, path, workspace_revision, parent, namespace_id, fingerprint):
        status, body = self.client._request("GET", path+"/report", workspace_revision=workspace_revision,
                                           require_snapshot_etag=True)
        if status != 200 or body is None:
            raise failure(ValueError("Fresh independent full report required"))
        snapshot = Snapshot.parse(body)
        return NativeReportPresentation.from_snapshot(snapshot, parent=parent,
            namespace_id=namespace_id, fingerprint=fingerprint), snapshot

    def read(self, *, report, parent, namespace_id, fingerprint, limits, max_channels,
             max_processing_sections, project_id=None, previous=None, selection_guard=None):
        if selection_guard is not None:
            selection_guard()
        try:
            if not isinstance(report, NativeReportPresentation) or not isinstance(parent, ArtifactStorageStatus):
                raise ValueError("Independent typed original report and committed parent required")
            limits = XmlExtractionLimits.from_dict(limits).to_dict()
            if (limits["max_output_bytes"] > 2093056
                    or any(type(value) is not int or not 1 <= value <= 4096
                           for value in (max_channels,max_processing_sections))):
                raise ValueError("All explicit bounded processing capacities required")
            saved, selected = report.report.to_dict(), parent.to_dict()
            if (selected["state"] != "COMMITTED" or selected["spec"]["metadata"]["id"] != saved["artifact_id"]
                    or selected["reason_code"] is not None):
                raise ValueError("Separately selected committed parent differs")
            original_endpoint = endpoint(self.client)
            generation = self.client.snapshot_cache_info()["generation"]
            identity = dict(namespace_id=namespace_id,source_fingerprint=fingerprint,
                            environment_kind=saved["environment_kind"])
            def checked(call, *args, **kwargs):
                # Each HTTP boundary retains the queued original, including changes during a response.
                def guard():
                    if selection_guard is not None:
                        selection_guard()
                    if endpoint(self.client) != original_endpoint or self.client.snapshot_cache_info()["generation"] != generation:
                        raise ValueError("Client context changed at HTTP boundary")
                guard()
                value = call(*args, **kwargs)
                guard()
                return value
            before = checked(self.client.workspace_identity, **identity)
            profile = load_profile(Path(self.profile_root),expected_fingerprint=fingerprint)
            source = checked(self.client.snapshot,"/v1/profiles/source",force=True)
            dictionary = checked(self.client.snapshot,"/v1/profiles/metadata-dictionary",force=True)
            aid = saved["artifact_id"]
            path = "/v1/artifacts/"+quote(aid,safe="")
            parent_snapshot = self._snapshot(checked(self.client.snapshot,path,force=True),
                                            "artifact/"+aid,saved["environment_kind"])
            if parent_snapshot.data != selected:
                raise ValueError("Independently selected parent changed")
            fresh_report, report_snapshot = checked(self._report,path,before.revision,parent,namespace_id,fingerprint)
            if fresh_report.report.data_json != report.report.data_json:
                raise ValueError("Independently retained complete metadata report changed")
            job_path = "/v1/jobs/"+quote(selected["job_id"],safe="")+"/spec"
            # API4c79 or later supplies pure SELECT here, without JobStore/resources/reconcile.
            job_snapshot = self._snapshot(checked(self.client.snapshot,job_path,force=True),
                "job-spec/"+selected["job_id"],saved["environment_kind"])
            attempt = ProcessingXmlAttempt.capture(report=report,parent=parent,
                job=JobSpec.from_dict(job_snapshot.data),profile=profile,workspace=before,
                profile_snapshot=source,dictionary_snapshot=dictionary,limits=limits,
                max_channels=max_channels,max_processing_sections=max_processing_sections)
            if project_id is not None and attempt.report.source["project_id"] != project_id:
                raise ValueError("Original report belongs to another selected biological project")
            if previous is not None:
                if (not isinstance(previous,ProcessingXmlReadResult)
                        or previous.endpoint != original_endpoint or previous.cache_generation != generation
                        or previous.workspace_revision != before.revision
                        or previous.presentation.attempt.key != attempt.key):
                    raise ValueError("Previous processing response belongs to another exact attempt")
                ProcessingXmlPresentation.parse(previous.presentation.snapshot,attempt)
            if selection_guard is not None:
                selection_guard()
            if endpoint(self.client) != original_endpoint or self.client.snapshot_cache_info()["generation"] != generation:
                raise ValueError("Client context changed before processing RPC")
            status,body = checked(self.client._request,"POST",path+"/metadata-processing-xml",
                body=attempt.request.data_json.encode(),workspace_revision=before.revision,
                etag=None if previous is None else previous.presentation.snapshot.revision,require_snapshot_etag=True)
            if status == 304 and previous is not None and body is None:
                snapshot=previous.presentation.snapshot
            elif status == 200 and body is not None:
                snapshot=Snapshot.parse(body)
            else:
                raise ValueError("No exact original processing snapshot for this outcome")
            presentation=ProcessingXmlPresentation.parse(snapshot,attempt)
            after_parent=checked(self.client.snapshot,path,force=True)
            after_report,after_report_snapshot=checked(self._report,path,before.revision,parent,namespace_id,fingerprint)
            after_job=checked(self.client.snapshot,job_path,force=True)
            after_source=checked(self.client.snapshot,"/v1/profiles/source",force=True)
            after_dictionary=checked(self.client.snapshot,"/v1/profiles/metadata-dictionary",force=True)
            after=checked(self.client.workspace_identity,**identity)
            after_profile=load_profile(Path(self.profile_root),expected_fingerprint=fingerprint)
            if selection_guard is not None:
                selection_guard()
            if (after.revision != before.revision or after_parent != parent_snapshot
                    or after_report_snapshot != report_snapshot or after_report.report.data_json != report.report.data_json
                    or after_job != job_snapshot or after_source != source or after_dictionary != dictionary
                    or after_profile.to_dict() != profile.to_dict()
                    or endpoint(self.client) != original_endpoint
                    or self.client.snapshot_cache_info()["generation"] != generation):
                raise ValueError("Independent full originals/profile/workspace/context changed during processing read")
            return ProcessingXmlReadResult(presentation,before.revision,original_endpoint,generation)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as error:
            raise failure(error) from error
