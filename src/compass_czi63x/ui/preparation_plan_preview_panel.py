"""S05 read-only intent preview, supplied requests only; no execution controls."""
import json
from dataclasses import asdict
from html import escape
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QPushButton, QTabWidget, QPlainTextEdit
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .native_scalar_panel import table, fill
from .platform_panel import label
from . import preparation_plan_language as language
from .preparation_plan_preview import (
    PreparationPreviewContext, PreparationPreviewAttempt, PreparationPreviewPresentation,
    PreparationPlanPreviewReader,
)


def _tooltip(value):
    # Escape rich-text detection while retaining literal JSON and every original value.
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre>"


def _fill_original(widget, display_rows, originals):
    fill(widget, display_rows)
    for row, original in enumerate(originals):
        for column in range(widget.columnCount()):
            item = widget.item(row, column)
            item.setData(Qt.ItemDataRole.UserRole, original)
            item.setToolTip(_tooltip(dict(display_text=list(display_rows[row]), original_values=original)))


class PreparationPlanPreviewPanel(QWidget):
    def __init__(self, client, parent=None, *, history=None):
        super().__init__(parent)
        self.reader = PreparationPlanPreviewReader(client)
        self.history = history
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.context = self.attempt = self.presentation = self.active = None
        self.busy = False
        layout = QVBoxLayout(self)
        self.state_label = label()
        self.environment_label = label()
        self.binding_label = label()
        self.limits_label = label(
            "У плана пока нет вычисленных результатов. Источник, геометрия, назначение каналов "
            "и сведения об эталонах ещё не проверены. Ожидаемый состав сцен и целей не предоставлен. "
            "Нормализация для модели ещё не определена; применение модели заблокировано.")
        self.limits_label.setToolTip(_tooltip(dict(
            expected_scene_target_denominator=None, denominator_state="NOT_PROVIDED",
            empty_population="NOT_ESTABLISHED", model_normalization="BLOCKED_NORMALIZATION_PROFILE",
            model_gate="O06/T34", scientific_execution="NOT_RUN",
            scientific_qualification="NOT_RUN", biological_accuracy="UNKNOWN_NO_GT",
            execution_reason="PREPARATION_EXECUTOR_NOT_IMPLEMENTED",
            snapshot_READY="TRANSPORT_ONLY_NOT_SCIENTIFIC_READINESS")))
        for w in (self.state_label, self.environment_label, self.binding_label, self.limits_label):
            layout.addWidget(w)
        self.read_button = QPushButton("Показать описание плана")
        self.read_button.clicked.connect(self.read_preview)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.stages = table(["Этап", "Заявленная цель", "Вход по описанию", "Обработка", "Параметры"])
        self.domains = table(["Область", "Что описано", "Заявленные границы", "Ограничение"])
        self.references = table(["Заявленная цель", "Эталон", "Причина", "Заявленные величины"])
        self.representations = table(["Представление", "Для чего описано", "Единицы по описанию", "Расчёт"])
        for w, title in ((self.stages, "Этапы обработки"),
                         (self.domains, "Области и соседние слои"),
                         (self.references, "Сведения об эталонах"),
                         (self.representations, "Рабочие данные и просмотр")):
            self.tabs.addTab(w, title)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.tabs.addTab(self.details, "Подробности и исходные значения")
        self.clear()

    def _status(self, primary, technical):
        self.state_label.setText(primary)
        self.state_label.setToolTip(_tooltip(dict(phase=self.phase, original_status=technical)))

    def _empty_view(self):
        self.presentation = None
        for w in (self.stages, self.domains, self.references, self.representations):
            w.setRowCount(0)
        self.details.clear()

    def _controls(self):
        self.read_button.setEnabled(self.attempt is not None and not self.busy)
        navigation = None if self.history is None else asdict(self.history.current)
        if self.context is None:
            self.environment_label.setText("Среда ещё не подтверждена.")
            self.binding_label.setText("Проект и источник ещё не определены.")
            self.binding_label.setToolTip(_tooltip(dict(namespace_id=None, biological_project_id=None,
                environment_kind=None, request_sha256=None, plan_sha256=None,
                response_binding="NOT_CONFIRMED", navigation_context=navigation,
                navigation_role="UI_LOCATION_ONLY_NOT_SOURCE_ACCEPTANCE")))
            return
        c = self.context
        self.environment_label.setText(
            "Тестовые данные (SYNTHETIC): это пример интерфейса."
            if c.environment_kind == "SYNTHETIC" else
            "Декларации из текущего рабочего пространства; исходный файл не перепроверен.")
        value = None if self.presentation is None else self.presentation.data
        self.binding_label.setText(
            "Проект выбран. Исходный запрос ещё не предоставлен." if self.attempt is None else
            "Запрос сохранён для выбранного проекта. Ответ ещё не подтверждён." if value is None else
            "Проект в запросе совпадает с выбранным. Связь исходного файла с проектом ещё не проверена.")
        self.binding_label.setToolTip(_tooltip(dict(
            namespace_id=c.profile.project_id, biological_project_id=c.biological_project_id,
            environment_kind=c.environment_kind, source_fingerprint=c.profile.source_fingerprint,
            source_profile_sha256=c.profile.profile_sha256, workspace_revision=c.workspace.revision,
            request_sha256=None if self.attempt is None else self.attempt.key[-1],
            plan_sha256=None if value is None else value["plan_sha256"],
            response_binding="NOT_CONFIRMED" if value is None else "MATCHED_ORIGINAL_REQUEST_ONLY",
            project_association=None if value is None else value["project_association"],
            navigation_context=navigation, navigation_role="UI_LOCATION_ONLY_NOT_SOURCE_ACCEPTANCE")))

    def clear(self):
        self.serial += 1
        self.calls.discard_pending_reads()
        self.context = self.attempt = self.active = None
        self.busy = False
        self._empty_view()
        self.phase = "CONTEXT_NOT_BOUND"
        self._status("План ещё не получен. Выберите проект и предоставьте исходный запрос.",
                     "PLAN_NOT_PROVIDED; project/namespace/environment NOT_PROVIDED [null]; not valid-empty")
        self._controls()

    def bind_context(self, context):
        self.clear()
        try:
            if not isinstance(context, PreparationPreviewContext):
                raise ClientError("UI_PREPARATION_CONTEXT_REQUIRED", "Нужен captured context.")
            self.context = PreparationPreviewContext.capture(profile=context.profile,
                biological_project_id=context.biological_project_id,
                environment_kind=context.environment_kind, workspace=context.workspace)
        except ClientError as error:
            self.phase = "CONTEXT_ERROR"
            self._status(language.error_text(error, context=True), str(error))
            self._controls()
            raise
        self.phase = "REQUEST_NOT_PROVIDED"
        self._status("Сведения о проекте получены. Исходный запрос плана ещё не предоставлен.",
                     "request/2 NOT_PROVIDED; project association NOT_ESTABLISHED")
        self._controls()

    def set_original_request(self, request):
        context = self.context
        self.serial += 1
        self.calls.discard_pending_reads()
        self.active = self.attempt = None
        self.busy = False
        self._empty_view()
        try:
            self.attempt = PreparationPreviewAttempt.capture(request, context=context)
        except ClientError as error:
            self.phase = "REQUEST_ERROR"
            self._status(language.error_text(error, request=True), str(error))
            self._controls()
            raise
        self.phase = "REQUEST_BOUND"
        self._status("Запрос на просмотр подготовлен. Описание плана ещё не получено.",
                     "original request/2 captured; response NOT_PROVIDED; run unavailable")
        self.details.setPlainText(json.dumps(request.to_dict(), ensure_ascii=False, indent=2))
        self._controls()

    def read_preview(self):
        if self.attempt is None or self.busy:
            return
        self.serial += 1
        token = (self.serial, self.attempt.key,
                 self.history.begin_request("preparation-plan-preview") if self.history else None)
        self.active, self.busy, self.phase = token, True, "READING"
        attempt, previous = self.attempt, self.presentation
        self._empty_view()
        self._status("Получаем описание плана. Обработка изображений не запускается.",
                     "READ_ONLY_RPC; no command/job/numerical parameters")
        self._controls()
        self.calls.submit_latest(token, lambda: self.reader.read(attempt, previous=previous))

    def _accepts(self, token):
        return (token == self.active and self.attempt is not None
                and token[1] == self.attempt.key
                and (self.history is None or self.history.accepts(token[2])))

    def _done(self, token, presentation):
        if not self._accepts(token):
            return
        try:
            if not isinstance(presentation, PreparationPreviewPresentation):
                raise ClientError("UI_PREPARATION_VIEW_MISMATCH", "Typed view отсутствует.")
            presentation = PreparationPreviewPresentation.parse(presentation.envelope(), attempt=self.attempt)
        except ClientError as error:
            self._failed(token, error)
            return
        self.presentation, self.busy, self.phase = presentation, False, "CONTRACT_ONLY_NOT_ADMITTED"
        value = presentation.data
        self._status("План описан. Обработка не выполнялась; параметры ещё не вычислены.",
                     dict(state=value["state"], project_association=value["project_association"],
                          run_available=value["run_available"], reason=value["reason"],
                          model_normalization=value["model_normalization"],
                          scientific_execution=value["scientific_execution"],
                          scientific_qualification=value["scientific_qualification"]))
        _fill_original(self.stages, language.stage_rows(presentation), value["stage_records"])
        geometry = self.attempt.request.to_dict()["geometry"]
        domain_keys = ("source_z_indices", "core_context_indices", "minimum_halo_source_z_indices",
                       "source_z_indices", "model_normalization_domain")
        _fill_original(self.domains, language.domain_rows(presentation), [
            dict(domain=row[0], meaning=row[1], original_value=geometry[domain_keys[i]],
                 original_display=row[2], reason=row[3])
            for i, row in enumerate(presentation.domain_rows())])
        refs = {r["channel"]: r for r in self.attempt.request.to_dict()["scalar_references"]}
        _fill_original(self.references, language.reference_rows(presentation), [
            dict(evaluation=row, original_reference=refs.get(row["semantic_target"]))
            for row in value["reference_evaluations"]])
        _fill_original(self.representations, language.representation_rows(presentation),
                       value["representations"])
        self.details.setPlainText(json.dumps(presentation.envelope(), ensure_ascii=False, indent=2))
        for widget in (self.stages, self.domains, self.references, self.representations):
            widget.resizeRowsToContents()
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.busy = False
        self._empty_view()
        self.phase = "UNSUPPORTED" if isinstance(error, ClientError) and error.status == 501 else "ERROR"
        self._status(language.error_text(error), str(error))
        self._controls()
