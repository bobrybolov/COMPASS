"""Original selection and read-only copy observations; no source IO or execution grants."""
from dataclasses import dataclass
from urllib.parse import quote

from compass_czi63x.contracts import canonical
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.input_copy_contract import InputCacheCopyPlan
from compass_czi63x.input_copy_preflight import InputCopyPreflightRequest, InputCopyPreflight
from compass_czi63x.input_copy_queue_status import InputCopyQueueStatus
from .foundation_client import ClientError, Snapshot


def _error(error, code, message):
    return error if isinstance(error, ClientError) else ClientError(code, message)


def _registry(value, *, revision, project_id, environment_kind):
    if (not isinstance(value, Snapshot) or value.resource_id != "registry"
            or value.state != "READY" or value.blockers or not sha(value.revision)
            or value.environment_kind != environment_kind
            or value.data.get("environment_kind") != environment_kind
            or not isinstance(value.data.get("projects"), dict)
            or project_id not in value.data["projects"] or value.revision != revision):
        raise ClientError("UI_INPUT_COPY_REGISTRY_CHANGED",
                          "Ревизия реестра или исходный проект не подтверждены; набор планов отозван.")
    return value


@dataclass(frozen=True)
class InputCopySelection:
    namespace_id: str
    source_fingerprint: str
    environment_kind: str
    project_id: str
    workspace: WorkspaceIdentityView
    registry: Snapshot
    plans: tuple
    request: InputCopyPreflightRequest

    @classmethod
    def capture(cls, *, namespace_id, source_fingerprint, environment_kind,
                project_id, workspace, registry, plans):
        try:
            if (not isinstance(workspace, WorkspaceIdentityView)
                    or not isinstance(plans, tuple) or not plans
                    or any(not isinstance(p, InputCacheCopyPlan) for p in plans)):
                raise ValueError("independent original selection required")
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
            identity = dict(namespace_id=namespace_id, source_fingerprint=source_fingerprint,
                            environment_kind=environment_kind)
            if any(workspace.to_dict()[k] != v for k, v in identity.items()):
                raise ValueError("foreign workspace")
            registry = _registry(registry, revision=registry.revision,
                                 project_id=project_id, environment_kind=environment_kind)
            plans = tuple(InputCacheCopyPlan.from_dict(p.to_dict()) for p in plans)
            if any(any(p.to_dict()[k] != v for k, v in identity.items())
                   or p.to_dict()["biological_project_id"] != project_id for p in plans):
                raise ValueError("foreign selected plan")
            request = InputCopyPreflightRequest.from_dict(dict(
                schema_version="input-copy-preflight-request/1",
                workspace_revision=workspace.revision,
                expected_registry_revision=registry.revision,
                plans=[p.to_dict() for p in plans]))
            return cls(namespace_id, source_fingerprint, environment_kind, project_id,
                       workspace, registry, plans, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _error(error, "UI_INVALID_INPUT_COPY_SELECTION",
                         "Нужны полный явный набор исходных планов, проект, workspace и ревизия реестра.") from error

    def validated(self):
        other = type(self).capture(namespace_id=self.namespace_id,
            source_fingerprint=self.source_fingerprint, environment_kind=self.environment_kind,
            project_id=self.project_id, workspace=self.workspace, registry=self.registry, plans=self.plans)
        if not isinstance(self.request, InputCopyPreflightRequest) or self.request.to_dict() != other.request.to_dict():
            raise ClientError("UI_INVALID_INPUT_COPY_SELECTION", "Запрос отличается от сохранённого исходного набора.")
        return other

    @property
    def identity(self):
        return dict(namespace_id=self.namespace_id, source_fingerprint=self.source_fingerprint,
                    environment_kind=self.environment_kind)

    @property
    def key(self):
        return (self.namespace_id, self.source_fingerprint, self.environment_kind,
                self.project_id, self.workspace.revision, self.registry.revision,
                tuple(p.sha256 for p in self.plans), self.request.sha256)

    @property
    def path(self):
        return "/v1/projects/" + quote(self.project_id, safe="") + "/input-copy-preflight"

    @property
    def rows(self):
        return tuple((str(i + 1), p.to_dict()["source_record"]["relative_path"],
            str(p.to_dict()["source_record"]["identity"]["size_bytes"]),
            "Не задан" if p.to_dict()["expected_sha256"] is None else p.to_dict()["expected_sha256"],
            p.sha256) for i, p in enumerate(self.plans))


@dataclass(frozen=True)
class InputCopyPreflightPresentation:
    selection: InputCopySelection
    snapshot: Snapshot
    preflight: InputCopyPreflight

    @classmethod
    def parse(cls, snapshot, *, selection):
        try:
            if not isinstance(selection, InputCopySelection):
                raise ValueError("original selection missing")
            selection = selection.validated()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "input-copy-preflight/" + selection.project_id
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != selection.environment_kind
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("preflight snapshot binding mismatch")
            result = InputCopyPreflight.from_dict(snapshot.data).require_request(selection.request)
            return cls(selection, snapshot, result)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _error(error, "UI_INVALID_INPUT_COPY_PREFLIGHT",
                         "Оценка места не соответствует исходному полному набору и его редакции.") from error

    @property
    def rows(self):
        c = self.preflight.to_dict()["capacity"]
        state = ("Наблюдаемого места достаточно" if c["state"] == "CAPACITY_OBSERVED_SUFFICIENT"
                 else "Недостаточно места")
        return (("Оценка", state + " [" + c["state"] + "]"),
            ("Выбранные файлы", str(c["selected_file_count"])),
            ("Объявленные байты", str(c["declared_source_bytes"])),
            ("Повторно используемые байты", "0 — наличие копий не проверялось [NOT_PERFORMED]"),
            ("Резерв, заданный в плане", str(c["requested_destination_reserve_bytes"])),
            ("Служебные данные всех копий", str(c["copy_metadata_reserve_bytes"])),
            ("Требуется свободных байт", str(c["required_free_bytes"])),
            ("Наблюдалось свободных байт", str(c["observed_available_bytes"])),
            ("Место", "Наблюдение; не зарезервировано. Квоты и будущее место неизвестны."),
            ("Исходники / cache / worker", "Исходники не читались; копирование NOT_RUN; допуск NOT_GRANTED"),
            ("Состав / свежесть", "Только объявленный набор; вне выбора NOT_EVALUATED; свежесть NOT_REVALIDATED"),
            ("Биология / decoder / наука", "Не проверена / NOT_RUN / NOT_RUN"))


def read_preflight(client, selection, *, prior=None):
    if not isinstance(selection, InputCopySelection):
        raise ClientError("UI_INVALID_INPUT_COPY_SELECTION", "Исходный набор не передан.")
    selection = selection.validated()
    generation = client.snapshot_cache_info()["generation"]
    def guard():
        if client.workspace_identity(**selection.identity).revision != selection.workspace.revision:
            raise ClientError("UI_INPUT_COPY_WORKSPACE_CHANGED", "Workspace изменилось; исходный набор отозван.")
        _registry(client.snapshot("/v1/registry", force=True), revision=selection.registry.revision,
                  project_id=selection.project_id, environment_kind=selection.environment_kind)
        if client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст оценки места сброшен.")
    if prior is not None:
        if not isinstance(prior, InputCopyPreflightPresentation) or prior.selection.key != selection.key:
            raise ClientError("UI_INVALID_INPUT_COPY_PRIOR", "Условное чтение требует тот же исходный набор.")
        prior = InputCopyPreflightPresentation.parse(prior.snapshot, selection=selection)
    guard()
    status, value = client._request("POST", selection.path,
        body=canonical(selection.request.to_dict()).encode(),
        workspace_revision=selection.workspace.revision,
        etag=None if prior is None else prior.snapshot.revision)
    if status == 304:
        if prior is None:
            raise ClientError("UI_UNEXPECTED_NOT_MODIFIED", "Нет исходной оценки для ответа 304.")
        result = prior
    elif status == 200:
        result = InputCopyPreflightPresentation.parse(Snapshot.parse(value), selection=selection)
    else:
        raise ClientError("UI_INVALID_INPUT_COPY_PREFLIGHT", "Неожиданный исход оценки места.")
    guard()
    return result


@dataclass(frozen=True)
class InputCopyQueuePresentation:
    snapshot: Snapshot
    status: InputCopyQueueStatus

    @classmethod
    def parse(cls, snapshot, **identity):
        try:
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "platform/input-copy-queue"
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != identity["environment_kind"]
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("queue snapshot binding mismatch")
            status = InputCopyQueueStatus.from_dict(snapshot.data).require_context(**identity)
            return cls(snapshot, status)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _error(error, "UI_INVALID_INPUT_COPY_QUEUE",
                         "Очередь копирования не соответствует namespace, источникам и среде.") from error

    @property
    def rows(self):
        d = self.status.to_dict()
        configs = dict(NOT_CONFIGURED="Не настроена", CONFIGURED="Настроена", BLOCKED="Заблокирована")
        states = dict(IDLE="Ожидание", RUNNING="Выполнение", ADMITTING="Проверка допуска",
            WAITING_RESOURCES="Ожидание ресурсов", ADMISSION_CLOSED="Допуск закрыт", BLOCKED="Заблокирована")
        return (("Среда", d["environment_kind"]),
            ("Настройка", configs[d["configuration_state"]] + " [" + d["configuration_state"] + "]"),
            ("Очередь", states[d["dispatch_state"]] + " [" + d["dispatch_state"] + "]"),
            ("Причина", d["reason_code"] if d["reason_code"] is not None else "Не сообщена"),
            ("Начато / завершено попыток", str(d["started_attempts"]) + " / " + str(d["terminal_attempts"])),
            ("Предел попыток", "Не предоставлен" if d["max_attempts"] is None else str(d["max_attempts"])),
            ("Последняя задача", d["last_job_id"] if d["last_job_id"] is not None else "Не предоставлена"),
            ("Область", "Объявленные байты → private local cache; регистрация источников NOT_PERFORMED"),
            ("Ресурсы / runtime", "Нужен отдельный допуск; настройка квалификацию не подтверждает"),
            ("Массив / decoder / наука", "NOT_INCLUDED / NOT_GRANTED / NOT_QUALIFIED"))


@dataclass(frozen=True)
class InputCopyQueueObservation:
    presentation: InputCopyQueuePresentation
    workspace_revision: str

    @classmethod
    def read(cls, client, **identity):
        generation = client.snapshot_cache_info()["generation"]
        before = client.workspace_identity(**identity)
        value = InputCopyQueuePresentation.parse(client.snapshot("/v1/platform/input-copy-queue"), **identity)
        after = client.workspace_identity(**identity)
        if before.revision != after.revision:
            raise ClientError("UI_INPUT_COPY_WORKSPACE_CHANGED", "Workspace изменилось во время чтения очереди.")
        if client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст чтения очереди сброшен.")
        return cls(value, before.revision)
