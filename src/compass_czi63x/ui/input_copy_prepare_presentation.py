"""Metadata draft bound to a separately selected original plan; never submits or copies."""
from dataclasses import dataclass
from urllib.parse import quote
from compass_czi63x.input_copy_contract import InputCacheCopyPlan
from compass_czi63x.input_copy_prepare import PrepareInputCopyJobRequest, PreparedInputCopyJob
from compass_czi63x.contracts import canonical
from .foundation_client import ClientError
from .input_copy_presentation import InputCopySelection, _registry, _error


@dataclass(frozen=True)
class InputCopyPreparationAttempt:
    selection: InputCopySelection
    plan: InputCacheCopyPlan
    request: PrepareInputCopyJobRequest

    @classmethod
    def capture(cls, *, selection, plan, request):
        try:
            if (not isinstance(selection, InputCopySelection) or not isinstance(plan, InputCacheCopyPlan)
                    or not isinstance(request, PrepareInputCopyJobRequest)):
                raise ValueError("independent selection, explicit plan and original request required")
            selection = selection.validated()
            plan = InputCacheCopyPlan.from_dict(plan.to_dict())
            request = PrepareInputCopyJobRequest.from_dict(request.to_dict())
            if sum(p.to_dict() == plan.to_dict() for p in selection.plans) != 1:
                raise ValueError("plan is not the exact explicitly selected original member")
            r = request.to_dict()
            expected = selection.identity | dict(biological_project_id=selection.project_id,
                expected_workspace_revision=selection.workspace.revision,
                expected_registry_revision=selection.registry.revision, plan=plan.to_dict())
            if any(r[k] != v for k, v in expected.items()):
                raise ValueError("request recipient or plan differs from independent original")
            return cls(selection, plan, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _error(error, "UI_INVALID_COPY_PREPARATION",
                         "Нужны независимый исходный выбор, явный план и полный запрос той же редакции.") from error

    def validated(self):
        return type(self).capture(selection=self.selection, plan=self.plan, request=self.request)

    @property
    def key(self):
        return self.selection.key + (self.plan.sha256, self.request.sha256)

    @property
    def path(self):
        return "/v1/projects/" + quote(self.selection.project_id, safe="") + "/prepared-input-copy-jobs"


@dataclass(frozen=True)
class PreparedInputCopyPresentation:
    attempt: InputCopyPreparationAttempt
    prepared: PreparedInputCopyJob

    @classmethod
    def parse(cls, value, *, attempt):
        try:
            if not isinstance(attempt, InputCopyPreparationAttempt):
                raise ValueError("original copy attempt missing")
            attempt = attempt.validated()
            result = PreparedInputCopyJob.from_dict(value).require_request(attempt.request,
                project_id=attempt.selection.project_id, expected_plan_sha256=attempt.plan.sha256)
            return cls(attempt, result)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise _error(error, "UI_INVALID_PREPARED_COPY",
                         "Черновик не соответствует исходному запросу и независимому плану.") from error

    @property
    def rows(self):
        d = self.prepared.to_dict(); r = self.attempt.request.to_dict()
        return (("Состояние", "Черновик; не отправлен [NOT_SUBMITTED]"),
            ("Проект", self.attempt.selection.project_id),
            ("Объявленный файл", self.attempt.plan.to_dict()["source_record"]["relative_path"]),
            ("Действие", "Продолжить копию — только запрос" if r["resume"] else "Новая копия — только запрос"),
            ("ID задачи", r["job_id"]), ("ID команды", r["command_id"]),
            ("Поколение запроса", r["request_generation"]),
            ("Ревизия очереди", r["expected_queue_revision"] + " — не перепроверена"),
            ("Plan SHA256", d["plan_sha256"]), ("Command SHA256", d["command_sha256"]),
            ("Место / исходник / cache", "Полный набор и свежесть не перепроверялись [NOT_REVALIDATED]"),
            ("Manifest / регистрация", "Только объявление [DECLARATION_ONLY] / NOT_PERFORMED"),
            ("Допуск / копирование / decoder / наука", "NOT_GRANTED / NOT_RUN / NOT_RUN / NOT_RUN"))


def prepare_input_copy(client, attempt):
    if not isinstance(attempt, InputCopyPreparationAttempt):
        raise ClientError("UI_INVALID_COPY_PREPARATION", "Исходный запрос черновика не передан.")
    attempt = attempt.validated()
    s = attempt.selection
    generation = client.snapshot_cache_info()["generation"]
    def guard():
        if client.workspace_identity(**s.identity).revision != s.workspace.revision:
            raise ClientError("UI_INPUT_COPY_WORKSPACE_CHANGED", "Workspace изменилось; исходный план отозван.")
        _registry(client.snapshot("/v1/registry", force=True), revision=s.registry.revision,
            project_id=s.project_id, environment_kind=s.environment_kind)
        if client.snapshot_cache_info()["generation"] != generation:
            raise ClientError("UI_CACHE_INVALIDATED", "Контекст черновика сброшен.")
    guard()
    status, value = client._request("POST", attempt.path,
        body=canonical(attempt.request.to_dict()).encode(), workspace_revision=s.workspace.revision)
    if status != 200:
        raise ClientError("UI_INVALID_PREPARED_COPY", "Неожиданный исход подготовки черновика.")
    view = PreparedInputCopyPresentation.parse(value, attempt=attempt)
    guard()
    return view
