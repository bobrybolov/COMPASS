"""Typed API1.35/1.36 UI views; never open raw files, submit jobs or grant resources."""
from dataclasses import dataclass
import json
from types import SimpleNamespace
from urllib.parse import quote

from compass_czi63x.contracts import canonical
from compass_czi63x.queue_contract import hash_value, JobSpec
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.native_plane import NativePlaneLimits
from compass_czi63x.native_plane_operation import NativePlaneObservationPlan
from compass_czi63x.native_plane_prepare import PrepareNativePlaneJobRequest, PreparedNativePlaneJob
from compass_czi63x.native_plane_profile import plan_from_spec
from compass_czi63x.native_plane_queue_status import NativePlaneQueueStatus
from .foundation_client import ClientError, Snapshot
from .native_plane_report_presentation import NativePlaneReportContext
from .queue_view import JobDetailView


def invalid(error, code, message):
    if isinstance(error, ClientError):
        return error
    return ClientError(code, message)


@dataclass(frozen=True)
class NativePlanePreparationAttempt:
    context: NativePlaneReportContext
    source_plan: DeclaredBytePlan
    request: PrepareNativePlaneJobRequest
    plan: NativePlaneObservationPlan

    @classmethod
    def capture(cls, *, context, source_plan, request):
        try:
            if (not isinstance(context, NativePlaneReportContext)
                    or not isinstance(source_plan, DeclaredBytePlan)
                    or not isinstance(request, PrepareNativePlaneJobRequest)):
                raise ValueError("independent original context, source plan and request required")
            c = NativePlaneReportContext.capture(profile=context.profile,
                biological_project_id=context.biological_project_id, source=context.source,
                environment_kind=context.environment_kind, workspace=context.workspace)
            source_plan = DeclaredBytePlan.from_dict(source_plan.to_dict())
            request = PrepareNativePlaneJobRequest.from_dict(request.to_dict())
            source, body = source_plan.to_dict(), request.to_dict()
            bindings = dict(namespace_id="namespace_id", source_fingerprint="source_fingerprint",
                registry_revision="expected_registry_revision",
                source_manifest_revision="expected_manifest_revision", root="source_directory",
                chunk_bytes="chunk_bytes", max_file_bytes="max_file_bytes")
            if (source["namespace_id"] != c.profile.project_id
                    or source["source_fingerprint"] != c.profile.source_fingerprint
                    or source["project_id"] != c.biological_project_id
                    or source["source_record"] != c.source.to_dict()
                    or source["source_record"]["environment_kind"] != body["environment_kind"]
                    or body["environment_kind"] != c.environment_kind
                    or body["source_revision_id"] != source["source_record"]["id"]
                    or any(source[k] != body[v] for k, v in bindings.items())):
                raise ValueError("request differs from independent original source/project/revisions")
            p = body["native_parameters"]
            plan = NativePlaneObservationPlan.create(source_plan, reader_identity=p["reader_identity"],
                selector=p["selector"], plane_limits=NativePlaneLimits.from_dict(p["plane_limits"]),
                max_metadata_bytes=p["max_metadata_bytes"], execution_generation=p["execution_generation"])
            return cls(c, source_plan, request, plan)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid(error, "UI_INVALID_NATIVE_PLANE_PREPARATION",
                          "Нужны независимый исходный план и полный явный запрос той же редакции.") from error

    def validated(self):
        return type(self).capture(context=self.context, source_plan=self.source_plan, request=self.request)

    @property
    def key(self):
        return self.context.key + (self.source_plan.plan_sha256, hash_value(self.request.to_dict()),
                                   self.plan.plan_sha256)

    @property
    def path(self):
        return "/v1/projects/" + quote(self.context.biological_project_id, safe="") + "/prepared-native-plane-jobs"


@dataclass(frozen=True)
class PreparedNativePlanePresentation:
    attempt: NativePlanePreparationAttempt
    prepared: PreparedNativePlaneJob

    @classmethod
    def parse(cls, value, *, attempt):
        try:
            if not isinstance(attempt, NativePlanePreparationAttempt):
                raise ValueError("original request absent")
            attempt = attempt.validated()
            prepared = PreparedNativePlaneJob.from_dict(value).require_request(attempt.request,
                project_id=attempt.context.biological_project_id,
                expected_plan_sha256=attempt.plan.plan_sha256)
            return cls(attempt, prepared)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid(error, "UI_INVALID_PREPARED_NATIVE_PLANE",
                          "Ответ подготовки не связан с исходным запросом и независимым планом.") from error

    @property
    def rows(self):
        d = self.prepared.to_dict()
        return (("Подготовка", "Черновик команды; в очередь не отправлен"),
                ("Проект", self.attempt.context.biological_project_id),
                ("Источник — объявленная запись", self.attempt.context.source.to_dict()["relative_path"]),
                ("Native selector — явно", canonical(self.attempt.plan.to_dict()["selector"])),
                ("Plan SHA256", d["plan_sha256"]),
                ("Чтение / decoder / наука", "NOT_RUN / NOT_RUN / NOT_RUN"),
                ("Ресурсный допуск", "Не предоставлен [NOT_GRANTED]"),
                ("Ревизия очереди", "Сохранена в запросе; перед отправкой не перепроверялась"))


@dataclass(frozen=True)
class NativePlaneQueuePresentation:
    snapshot: Snapshot
    status: NativePlaneQueueStatus

    @classmethod
    def parse(cls, snapshot, *, namespace_id, source_fingerprint, environment_kind):
        try:
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "platform/native-plane-queue"
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != environment_kind
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("queue snapshot mismatch")
            status = NativePlaneQueueStatus.from_dict(snapshot.data).require_context(
                namespace_id=namespace_id, source_fingerprint=source_fingerprint,
                environment_kind=environment_kind)
            return cls(snapshot, status)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid(error, "UI_INVALID_NATIVE_PLANE_QUEUE",
                          "Состояние native очереди не связано с текущим namespace и источниками.") from error

    @property
    def rows(self):
        d = self.status.to_dict()
        config = dict(NOT_CONFIGURED="Не настроена", CONFIGURED="Настроена", BLOCKED="Заблокирована")
        state = dict(IDLE="Ожидание", ADMITTING="Проверка допуска", RUNNING="Выполнение",
            WAITING_RESOURCES="Ожидание ресурсов", ADMISSION_CLOSED="Допуск закрыт", BLOCKED="Заблокирована")
        return (("Среда", d["environment_kind"]),
                ("Настройка", config[d["configuration_state"]] + " [" + d["configuration_state"] + "]"),
                ("Очередь", state[d["dispatch_state"]] + " [" + d["dispatch_state"] + "]"),
                ("Причина", d["reason_code"] if d["reason_code"] is not None else "Не сообщена"),
                ("Начато / завершено попыток", str(d["started_attempts"]) + " / " + str(d["terminal_attempts"])),
                ("Предел попыток", "Не предоставлен" if d["max_attempts"] is None else str(d["max_attempts"])),
                ("Последняя задача", d["last_job_id"] if d["last_job_id"] is not None else "Не предоставлена"),
                ("Область", "Одна non-mosaic Gray16 плоскость; массив не передаётся"),
                ("Допуск пиксельного чтения", "Нужен отдельный resource admission"),
                ("Runtime / наука", "Настройка не подтверждает квалификацию"))


@dataclass(frozen=True)
class NativePlaneQueueObservation:
    presentation: NativePlaneQueuePresentation
    workspace_revision: str

    @classmethod
    def read(cls, client, *, namespace_id, source_fingerprint, environment_kind):
        generation = client.snapshot_cache_info()["generation"]
        identity = dict(namespace_id=namespace_id, source_fingerprint=source_fingerprint,
                        environment_kind=environment_kind)
        before = client.workspace_identity(**identity)
        value = NativePlaneQueuePresentation.parse(client.snapshot("/v1/platform/native-plane-queue"),
                                                   **identity)
        after = client.workspace_identity(**identity)
        if before.revision != after.revision:
            raise ClientError("UI_NATIVE_PLANE_WORKSPACE_CHANGED",
                              "Рабочее пространство изменилось во время чтения очереди.")
        if client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст чтения сброшен.")
        return cls(value, before.revision)


@dataclass(frozen=True)
class NativePlaneJobPresentation:
    text: str
    details: str

    @classmethod
    def from_detail(cls, detail):
        try:
            if not isinstance(detail, JobDetailView):
                raise ValueError("original job/spec absent")
            detail = JobDetailView.parse(detail.snapshot, detail.spec_snapshot,
                job_id=detail.spec.to_dict()["id"], environment=detail.snapshot.environment_kind,
                expected_fingerprint=detail.spec.to_dict()["source_fingerprint"])
            spec = JobSpec.from_dict(detail.spec.to_dict()).to_dict()
            if spec["scope"] != "NATIVE_PLANE_IO":
                return None
            plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                source_fingerprint=spec["source_fingerprint"]))
            source = plan.source_plan.to_dict()["source_record"]
            progress = detail.record.to_dict()["progress"]
            if progress is None:
                work = "Прогресс не предоставлен; это не 0% и не пустой результат."
            elif progress["stage_id"] in {"source-full-sha256-before-native-plane",
                                           "source-full-sha256-after-native-plane"}:
                if (progress["unit"] != "byte" or progress["completed"] > source["size_bytes"]
                        or progress["total"] is not None and progress["total"] != source["size_bytes"]):
                    work = "Счётчик hash-стадии не связан с размером файла; прогресс не подтверждён."
                else:
                    phase = "до" if progress["stage_id"].endswith("before-native-plane") else "после"
                    total = "объём не предоставлен" if progress["total"] is None else str(progress["total"])
                    work = f"Сверка SHA256 {phase} native decode: {progress['completed']} / {total} байт."
                    if progress["total"] == 0:
                        work += " Нулевые байты не означают valid-empty CZI."
            elif (progress["stage_id"] == "native-plane-decode" and progress["unit"] == "call"
                    and progress["completed"] == 0 and progress["total"] == 1):
                work = "Native decode: вызов 0 / 1; завершение, пиксели и число объектов этим не подтверждены."
            else:
                work = "Стадия или единицы не поддержаны; исходный progress сохранён в записи задачи."
            d = plan.to_dict()
            text = ("Native plane — сохранённый план задачи. Проект: "
                + plan.source_plan.to_dict()["project_id"] + ".\nИсточник: " + source["relative_path"]
                + ".\n" + work + "\nСостояние задачи не подтверждает COMMITTED отчёт, массив, свежесть CZI или науку.")
            details = canonical(dict(plan_sha256=plan.plan_sha256, selector=d["selector"],
                declared_reader=d["reader_identity"], declared_limits=d["plane_limits"],
                execution_generation=d.get("execution_generation", "NOT_PROVIDED"),
                recorded_caps="Только на отдельной странице попыток; это не demand/configuration",
                current_process_presence="NOT_REVALIDATED", source_freshness="NOT_REVALIDATED",
                array_delivery="NOT_INCLUDED", scientific_qualification="NOT_ESTABLISHED_BY_THIS_VIEW"))
            return cls(text, details)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid(error, "UI_INVALID_NATIVE_PLANE_JOB",
                          "Native plane job/spec и исходный план не согласованы.") from error
