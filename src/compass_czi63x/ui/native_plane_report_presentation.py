"""Bound API1.34 committed plane-report consumer; no raw IO, decoder, job or array."""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.contracts import ContractError, canonical, identifier
from compass_czi63x.sources import SourceProfile
from compass_czi63x.source_contract import RawSourceRecord
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.queue_contract import JobSpec
from compass_czi63x.job_attempt_view import RecordedAttemptPage
from compass_czi63x.native_plane_operation import NativePlaneObservationPlan
from compass_czi63x.native_plane_profile import report_spec, plan_from_spec
from compass_czi63x.native_plane_report_contract import NativePlaneReportView
from .foundation_client import ClientError, Snapshot


def _failure(error):
    if isinstance(error, ClientError):
        return error
    if isinstance(error, ContractError):
        return ClientError(error.code, error.message_ru, status=error.status)
    return ClientError("UI_NATIVE_PLANE_INPUT_INVALID",
                       "Исходная привязка отчёта повреждена или не поддерживается.")


def snapshot_envelope(snapshot):
    return dict(schema_version="snapshot/1", resource_id=snapshot.resource_id,
                revision=snapshot.revision, environment_kind=snapshot.environment_kind,
                state=snapshot.state, data=snapshot.data, blockers=snapshot.blockers)


def _digest(value):
    return sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class NativePlaneReportContext:
    profile: SourceProfile
    biological_project_id: str
    source: RawSourceRecord
    environment_kind: str
    workspace: WorkspaceIdentityView

    @classmethod
    def capture(cls, *, profile, biological_project_id, source, environment_kind, workspace):
        if (not isinstance(profile, SourceProfile) or not identifier(biological_project_id)
                or not isinstance(source, RawSourceRecord)
                or environment_kind not in {"REAL", "SYNTHETIC"}
                or not isinstance(workspace, WorkspaceIdentityView)):
            raise ClientError("UI_NATIVE_PLANE_CONTEXT_REQUIRED",
                              "Нужны исходные профиль, проект, запись источника и рабочее пространство.")
        try:
            source = RawSourceRecord.from_dict(source.to_dict())
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
            value = workspace.to_dict()
            if (value["namespace_id"] != profile.project_id
                    or value["source_fingerprint"] != profile.source_fingerprint
                    or value["environment_kind"] != environment_kind
                    or source.to_dict()["environment_kind"] != environment_kind):
                raise ClientError("UI_NATIVE_PLANE_CONTEXT_MISMATCH",
                                  "Проект, источник и рабочее пространство относятся к разным контекстам.")
            return cls(profile, biological_project_id, source, environment_kind, workspace)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _failure(error) from error

    @property
    def key(self):
        return (self.profile.project_id, self.profile.source_fingerprint,
                self.profile.profile_sha256, self.biological_project_id,
                _digest(self.source.to_dict()), self.environment_kind, self.workspace.revision)


@dataclass(frozen=True)
class NativePlaneReportAttempt:
    context: NativePlaneReportContext
    plan: NativePlaneObservationPlan
    artifact: ArtifactStorageStatus
    job: JobSpec
    attempts: RecordedAttemptPage

    @classmethod
    def capture(cls, *, context, plan, artifact, job, attempts):
        if (not isinstance(context, NativePlaneReportContext)
                or not isinstance(plan, NativePlaneObservationPlan)
                or not isinstance(artifact, ArtifactStorageStatus)
                or not isinstance(job, JobSpec) or not isinstance(attempts, RecordedAttemptPage)):
            raise ClientError("UI_NATIVE_PLANE_ORIGINALS_REQUIRED",
                              "Передайте исходный план, артефакт, задачу и выбранную страницу попыток.")
        try:
            context = NativePlaneReportContext.capture(profile=context.profile,
                biological_project_id=context.biological_project_id, source=context.source,
                environment_kind=context.environment_kind, workspace=context.workspace)
            plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
            artifact = ArtifactStorageStatus.from_dict(artifact.to_dict())
            job = JobSpec.from_dict(job.to_dict())
            attempts = RecordedAttemptPage.from_dict(attempts.to_dict()).require_spec(job.to_dict())
            source = plan.source_plan.to_dict()
            status = artifact.to_dict()
            if (source["namespace_id"] != context.profile.project_id
                    or source["source_fingerprint"] != context.profile.source_fingerprint
                    or source["project_id"] != context.biological_project_id
                    or canonical(source["source_record"]) != canonical(context.source.to_dict())
                    or plan_from_spec(job.to_dict(), context.profile).data_json != plan.data_json
                    or status["state"] != "COMMITTED" or status["reason_code"] is not None
                    or canonical(status["spec"]) != canonical(report_spec(plan))
                    or status["job_id"] != job.to_dict()["id"]):
                raise ClientError("UI_NATIVE_PLANE_ORIGINALS_MISMATCH",
                                  "Исходные проект, источник, план, задача и артефакт не совпали.")
            rows = [r for r in attempts.to_dict()["attempts"]
                    if r["attempt_id"] == status["attempt_id"]
                    and r["fencing_token"] == status["fencing_token"]]
            if len(rows) != 1 or not rows[0]["started_confirmed"]:
                raise ClientError("UI_NATIVE_PLANE_ORIGINAL_ATTEMPT_MISSING",
                                  "В выбранной странице нет подтверждённой исходной попытки. "
                                  "Другая страница автоматически не запрашивается.")
            return cls(context, plan, artifact, job, attempts)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _failure(error) from error

    @property
    def artifact_id(self):
        return self.artifact.to_dict()["spec"]["metadata"]["id"]

    @property
    def key(self):
        return (*self.context.key, self.plan.plan_sha256, _digest(self.artifact.to_dict()),
                _digest(self.job.to_dict()), _digest(self.attempts.to_dict()))


@dataclass(frozen=True)
class NativePlaneReportPresentation:
    attempt: NativePlaneReportAttempt
    snapshot: Snapshot
    view: NativePlaneReportView

    @classmethod
    def parse(cls, value, *, attempt):
        if not isinstance(attempt, NativePlaneReportAttempt):
            raise ClientError("UI_NATIVE_PLANE_ORIGINALS_REQUIRED", "Исходная привязка не предоставлена.")
        try:
            attempt = NativePlaneReportAttempt.capture(context=attempt.context, plan=attempt.plan,
                artifact=attempt.artifact, job=attempt.job, attempts=attempt.attempts)
            snapshot = Snapshot.parse(snapshot_envelope(value) if isinstance(value, Snapshot) else value)
            view = NativePlaneReportView.from_dict(snapshot.data)
            view.require_plan(attempt.plan).require_artifact(attempt.artifact.to_dict())
            view.require_job(attempt.job.to_dict()).require_recorded_attempt(
                attempt.attempts.to_dict(), attempt.job.to_dict())
            if (snapshot.resource_id != "artifact-report/" + attempt.artifact_id
                    or snapshot.environment_kind != attempt.context.environment_kind
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != _digest(view.to_dict())):
                raise ClientError("UI_NATIVE_PLANE_SNAPSHOT_MISMATCH",
                                  "Отчёт относится к другому артефакту, среде или версии.")
            return cls(attempt, snapshot, view)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _failure(error) from error

    @property
    def data(self):
        return self.view.to_dict()

    @property
    def result(self):
        return self.data["payload"]["result"]

    @property
    def plane(self):
        return self.result["plane_metadata"]

    @property
    def recorded_attempt(self):
        producer = self.data["producer"]
        return next(r for r in self.attempt.attempts.to_dict()["attempts"]
                    if (r["attempt_id"], r["fencing_token"]) ==
                       (producer["attempt_id"], producer["fencing_token"]))

    def envelope(self):
        return snapshot_envelope(self.snapshot)

    def selector_rows(self):
        return tuple(self.attempt.plan.to_dict()["selector"].items())

    def returned_rows(self):
        return tuple(tuple(pair) for pair in self.plane["returned_shape"])

    def header_rows(self):
        header = self.plane["source_header"]
        return tuple(zip(header["axes"], header["native_sizes"]))

    def range_rows(self):
        return tuple((i, canonical(row)) for i, row in
                     enumerate(self.plane["source_header"]["dimension_ranges"]))

    def summary_rows(self):
        source = self.attempt.context.source.to_dict()
        return (("Путь в исходном плане", source["relative_path"]),
                ("Размер файла в исходной записи, байт", source["size_bytes"]),
                ("Оси, возвращённые reader", self.plane["returned_axes"]),
                ("Тип элементов", self.plane["dtype"]),
                ("Размер массива по записи, байт", self.plane["array_nbytes"]),
                ("Передача массива", "Массив не включён в отчёт"),
                ("Свежесть исходного файла", "Сейчас не перепроверялась"),
                ("Текущий процесс и ограничения", "Сейчас не перепроверялись"),
                ("Физическая геометрия", "Не квалифицирована"),
                ("Назначение каналов", "Не установлено этим отчётом"),
                ("Научные вычисления и квалификация", "Не выполнялись"))

    def producer_rows(self):
        producer, row = self.data["producer"], self.recorded_attempt
        terminal = row["terminal_receipt"]
        return (("Исходная задача", producer["job_id"]),
                ("Записанная попытка", producer["attempt_id"]),
                ("Fencing token", producer["fencing_token"]),
                ("Состояние в выбранной странице", row["state"]),
                ("Подтверждение старта в записи", row["started_confirmed"]),
                ("Сохранённый terminal receipt",
                 "Не предоставлен; завершение не утверждается" if terminal is None
                 else canonical(terminal)),
                ("Наличие процесса сейчас", "Не перепроверялось"),
                ("Ресурсные ограничения сейчас", "Не перепроверялись"))


@dataclass(frozen=True)
class NativePlaneReportReader:
    client: object

    def read(self, attempt, *, previous=None):
        if not isinstance(attempt, NativePlaneReportAttempt):
            raise ClientError("UI_NATIVE_PLANE_ORIGINALS_REQUIRED", "Исходная привязка не предоставлена.")
        attempt = NativePlaneReportAttempt.capture(context=attempt.context, plan=attempt.plan,
            artifact=attempt.artifact, job=attempt.job, attempts=attempt.attempts)
        if previous is not None:
            if (not isinstance(previous, NativePlaneReportPresentation)
                    or not isinstance(previous.attempt, NativePlaneReportAttempt)):
                raise ClientError("UI_NATIVE_PLANE_PREVIOUS_MISMATCH",
                                  "Прежний отчёт связан с другой исходной привязкой.")
            prior = previous.attempt
            prior = NativePlaneReportAttempt.capture(context=prior.context, plan=prior.plan,
                artifact=prior.artifact, job=prior.job, attempts=prior.attempts)
            if prior.key != attempt.key:
                raise ClientError("UI_NATIVE_PLANE_PREVIOUS_MISMATCH",
                                  "Прежний отчёт связан с другой исходной привязкой.")
            previous = NativePlaneReportPresentation.parse(previous.snapshot, attempt=attempt)
        c = attempt.context
        generation = self.client.snapshot_cache_info()["generation"]
        workspace = self.client.workspace_identity(namespace_id=c.profile.project_id,
            source_fingerprint=c.profile.source_fingerprint, environment_kind=c.environment_kind)
        if workspace.revision != c.workspace.revision:
            raise ClientError("UI_NATIVE_PLANE_WORKSPACE_CHANGED",
                              "Рабочее пространство изменилось. Исходная привязка отозвана.")
        if self.client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст чтения сброшен.")
        snapshot = self.client.read_native_plane_report(attempt.artifact_id,
            workspace_revision=c.workspace.revision,
            previous=None if previous is None else previous.snapshot)
        if self.client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст чтения сброшен.")
        return NativePlaneReportPresentation.parse(snapshot, attempt=attempt)
