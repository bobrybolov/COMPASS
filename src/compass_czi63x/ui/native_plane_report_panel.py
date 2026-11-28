"""Read-only Qt saved plane-report view; explicit originals only, no execution controls."""
from html import escape
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QTabWidget, QPushButton, QPlainTextEdit
from compass_czi63x.contracts import canonical
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_report_contract import FORMAT
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .platform_panel import label
from .native_scalar_panel import table, fill
from .native_plane_report_presentation import (
    NativePlaneReportAttempt, NativePlaneReportPresentation, NativePlaneReportReader,
)


def _tooltip(value):
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre>"


def _fill(widget, rows, *, unknown_native=False):
    rows = tuple(rows)
    display = tuple((a, "-1 — исходный размер неизвестен" if unknown_native and b == -1 else b)
                    for a, b in rows)
    fill(widget, display)
    for r, original in enumerate(rows):
        for c in range(widget.columnCount()):
            item = widget.item(r, c)
            item.setData(Qt.ItemDataRole.UserRole, original)
            item.setToolTip(_tooltip(dict(display=list(display[r]), original=list(original))))
    widget.resizeRowsToContents()


class NativePlaneReportPanel(QWidget):
    def __init__(self, client, *, namespace_id=None, fingerprint=None, history=None, parent=None):
        super().__init__(parent)
        self.reader = NativePlaneReportReader(client)
        self.namespace_id, self.fingerprint, self.history = namespace_id, fingerprint, history
        self.parent_id = self.parent_status = self.original = self.presentation = None
        self.project_context = self.source_context = None
        self.serial, self.active, self.busy = 0, None, False
        self.phase = "NOT_SELECTED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Выберите принятый сохранённый отчёт чтения плоскости.")
        self.environment_label, self.binding_label = label(), label()
        for item in (self.state_label, self.environment_label, self.binding_label):
            layout.addWidget(item)
        layout.addWidget(label(
            "Просмотр не открывает CZI и не запускает задачу. Массив изображения не включён в отчёт. "
            "Текущая свежесть источника, процесс и ограничения не перепроверяются; наука не квалифицирована."))
        self.read_button = QPushButton("Прочитать сохранённый отчёт плоскости")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.summary = table(["Что сохранено", "Значение / ограничение"])
        self.tabs.addTab(self.summary, "Сводка")
        self.geometry = QTabWidget()
        self.selectors = table(["Исходная ось", "Явно заданный индекс"])
        self.returned = table(["Возвращённая ось — исходный порядок", "Размер"])
        self.header = table(["Ось заголовка источника", "Исходный размер"])
        self.ranges = table(["Индекс записи диапазонов", "Исходные half-open границы"])
        for item, title in ((self.selectors, "Индексы плоскости"), (self.returned, "Возвращённые размеры"),
                            (self.header, "Размеры в заголовке"), (self.ranges, "Диапазоны")):
            self.geometry.addTab(item, title)
        self.tabs.addTab(self.geometry, "Индексы и размеры")
        self.producer = table(["Запись о попытке", "Сохранённое значение"])
        self.tabs.addTab(self.producer, "Записанная попытка")
        original_page = QWidget()
        original_layout = QVBoxLayout(original_page)
        self.full_button = QPushButton("Показать весь сохранённый JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full)
        original_layout.addWidget(self.full_button)
        self.full_json = QPlainTextEdit()
        self.full_json.setReadOnly(True)
        self.full_json.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        original_layout.addWidget(self.full_json)
        self.tabs.addTab(original_page, "Исходный JSON")
        self.diagnostics = label()
        layout.addWidget(self.diagnostics)
        layout.addWidget(label(
            "Охват файлов/плоскостей, ожидаемый состав и biological n этим просмотром не оцениваются. "
            "Индексы не преобразуются в физическую позицию или назначение каналов."))
        self._controls()

    def _cancel(self):
        self.serial += 1
        self.active, self.busy = None, False
        self.calls.discard_pending_reads()

    def _empty_payload(self):
        self.presentation = None
        for item in (self.summary, self.selectors, self.returned, self.header, self.ranges, self.producer):
            item.setRowCount(0)
        self.full_json.clear()

    def _revoke(self, reason, phase="ORIGINAL_NOT_PROVIDED"):
        self._cancel()
        self.original = None
        self._empty_payload()
        self.phase = phase
        self.state_label.setText(reason)
        self.diagnostics.clear()
        self._controls()

    def clear_original(self):
        """Revoke supplied originals while retaining independently read parent status."""
        self._revoke("Исходные сведения изменены; повторно свяжите job/source/attempt.", "ORIGINAL_NOT_PROVIDED")

    def clear(self):
        self.parent_id = self.parent_status = None
        self._revoke("Выберите принятый сохранённый отчёт чтения плоскости.", "NOT_SELECTED")

    def begin_parent(self, artifact_id):
        if artifact_id != self.parent_id:
            self.clear()
            self.parent_id = artifact_id
        else:
            self._cancel()
            self.parent_status = None
        self.phase = "HISTORICAL_PARENT_UNCONFIRMED" if self.presentation else "PARENT_UNCONFIRMED"
        self.state_label.setText(
            "Состояние выбранного артефакта перечитывается. Новое чтение пока недоступно."
            + (" Ниже показан прежний сохранённый отчёт." if self.presentation else ""))
        self._controls()

    def bind_parent(self, parent):
        if parent is None:
            self.clear()
            return
        try:
            if not isinstance(parent, ArtifactStorageStatus):
                raise ValueError("Typed status required")
            parent = ArtifactStorageStatus.from_dict(parent.to_dict())
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.parent_status = None
            self._revoke("Состояние артефакта не подтверждено.", "PARENT_ERROR")
            raise ClientError("UI_NATIVE_PLANE_PARENT_INVALID", "Состояние артефакта повреждено.") from error
        value = parent.to_dict()
        artifact_id = value["spec"]["metadata"]["id"]
        if artifact_id != self.parent_id:
            self.clear()
        self.parent_id, self.parent_status = artifact_id, parent
        if value["spec"]["metadata"]["format"] != FORMAT:
            self._revoke("Выбранный артефакт не является отчётом чтения одной плоскости.",
                         "UNSUPPORTED_PARENT")
        elif value["state"] != "COMMITTED":
            self._revoke("Принятый сохранённый отчёт пока недоступен. Это не пустая плоскость.",
                         "PARENT_UNAVAILABLE")
        elif self.original is not None and canonical(value) != canonical(self.original.artifact.to_dict()):
            self._revoke("Привязка артефакта изменилась. Передайте исходные сведения заново.",
                         "ORIGINAL_REBIND_REQUIRED")
        elif self.presentation is not None:
            self.phase = "RECORDED" if self.original is not None else "HISTORICAL_CONTEXT_UNCONFIRMED"
            self.state_label.setText(
                "Показан сохранённый отчёт; CZI и процесс сейчас не перепроверялись."
                if self.original is not None else
                "Состояние артефакта перечитано. Исходная привязка не подтверждена; "
                "ниже только прежний исторический отчёт.")
        elif self.original is None:
            self.phase = "ORIGINAL_NOT_PROVIDED"
            self.state_label.setText(
                "Исходный план, задача и выбранная страница попыток ещё не переданы. Чтение закрыто.")
        self._controls()

    def _selection_accepts(self, original):
        return (original is not None
            and self.project_context in {None, original.context.biological_project_id}
            and self.source_context in {None, original.context.source.to_dict()["id"]}
            and (self.history is None or self.history.current.project_id in
                 {None, original.context.biological_project_id}))

    def set_project_context(self, project_id):
        if project_id != self.project_context and self.original is not None:
            self._revoke("Проект изменён. Исходная привязка отчёта отозвана.", "CONTEXT_CHANGED")
        self.project_context = project_id
        self._controls()

    def set_source_context(self, source_id):
        if source_id != self.source_context and self.original is not None:
            self._revoke("Источник изменён. Исходная привязка отчёта отозвана.", "CONTEXT_CHANGED")
        self.source_context = source_id
        self._controls()

    def set_original_attempt(self, attempt):
        self._revoke("Проверяем переданные исходные сведения.")
        try:
            if not isinstance(attempt, NativePlaneReportAttempt):
                raise ClientError("UI_NATIVE_PLANE_ORIGINALS_REQUIRED", "Исходные сведения не переданы.")
            original = NativePlaneReportAttempt.capture(context=attempt.context, plan=attempt.plan,
                artifact=attempt.artifact, job=attempt.job, attempts=attempt.attempts)
            if (self.namespace_id is None or self.fingerprint is None
                    or original.context.profile.project_id != self.namespace_id
                    or original.context.profile.source_fingerprint != self.fingerprint
                    or self.parent_status is None or self.parent_id != original.artifact_id
                    or canonical(self.parent_status.to_dict()) != canonical(original.artifact.to_dict())
                    or not self._selection_accepts(original)):
                raise ClientError("UI_NATIVE_PLANE_PANEL_CONTEXT_MISMATCH",
                                  "Исходные сведения не совпали с выбранным артефактом и контекстом.")
        except ClientError as error:
            self.phase = "ORIGINAL_ERROR"
            self.state_label.setText("Исходная привязка отчёта не подтверждена. Чтение закрыто.")
            self.diagnostics.setText(error.message_ru)
            self.diagnostics.setToolTip(str(error))
            self._controls()
            raise
        self.original = original
        self.phase = "ORIGINAL_BOUND"
        self.state_label.setText("Исходная привязка предоставлена. Сохранённый отчёт ещё не прочитан.")
        self._controls()

    def _controls(self):
        original, parent = self.original, self.parent_status
        if original is not None and not self._selection_accepts(original):
            self._revoke("Контекст проекта или источника изменён; прежняя привязка отозвана.",
                         "CONTEXT_CHANGED")
            return
        allowed = bool(original and parent and self._selection_accepts(original)
            and self.namespace_id == original.context.profile.project_id
            and self.fingerprint == original.context.profile.source_fingerprint
            and parent.to_dict()["state"] == "COMMITTED"
            and canonical(parent.to_dict()) == canonical(original.artifact.to_dict()))
        self.read_button.setEnabled(allowed and not self.busy)
        self.full_button.setEnabled(self.presentation is not None)
        if original is None:
            if self.presentation is not None:
                previous = self.presentation.attempt.context
                self.environment_label.setText(
                    "Прежние сохранённые данные (" + previous.environment_kind +
                    "). Текущая среда и привязка не подтверждены.")
                self.binding_label.setText(
                    "Исходная привязка отозвана. Доступен только прежний исторический отчёт.")
                self.binding_label.setToolTip(_tooltip(dict(
                    historical_key=self.presentation.attempt.key, historical_snapshot_only=True)))
            else:
                self.environment_label.setText("Среда и исходная привязка ещё не подтверждены.")
                self.binding_label.setText("План не извлекается автоматически из ответа отчёта.")
                self.binding_label.setToolTip("")
            return
        c = original.context
        self.environment_label.setText(
            "SYNTHETIC — вымышленные данные интерфейса; не доказательство работы с реальным CZI."
            if c.environment_kind == "SYNTHETIC" else
            "REAL — исторический сохранённый отчёт; новое чтение CZI не запускается.")
        self.binding_label.setText(
            "Отчёт связан с отдельно предоставленными планом, задачей и страницей попыток. "
            "Совпадение привязок не означает текущую свежесть CZI.")
        self.binding_label.setToolTip(_tooltip(dict(original_key=original.key,
            namespace_id=c.profile.project_id, biological_project_id=c.biological_project_id,
            source_record=c.source.to_dict(), workspace_revision=c.workspace.revision,
            plan_sha256=original.plan.plan_sha256, artifact_id=original.artifact_id,
            job_id=original.job.to_dict()["id"],
            after_fence=original.attempts.to_dict()["after_fence"],
            limit=original.attempts.to_dict()["limit"], raw_freshness="NOT_REVALIDATED")))

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        original, previous = self.original, self.presentation
        token = (self.serial, original.key,
                 self.history.begin_request("native-plane-report") if self.history else None)
        self.active, self.busy, self.phase = token, True, "READING"
        self.state_label.setText("Читаем сохранённый отчёт. CZI и worker не запускаются."
            + (" Ниже пока показан прежний исторический отчёт." if previous else ""))
        self.diagnostics.clear()
        self._controls()
        self.calls.submit_latest(token, lambda: self.reader.read(original, previous=previous))

    def _accepts(self, token):
        if token != self.active:
            return False
        if (self.original is None or token[1] != self.original.key
                or not self._selection_accepts(self.original)
                or (self.history is not None and not self.history.accepts(token[2]))):
            self._revoke("Контекст изменён; запоздавший ответ отчёта не применён.", "CONTEXT_CHANGED")
            return False
        return True

    def _done(self, token, presentation):
        if not self._accepts(token):
            return
        try:
            if not isinstance(presentation, NativePlaneReportPresentation):
                raise ClientError("UI_NATIVE_PLANE_VIEW_INVALID", "Typed отчёт не предоставлен.")
            presentation = NativePlaneReportPresentation.parse(presentation.snapshot, attempt=self.original)
        except ClientError as error:
            self._failed(token, error)
            return
        self.active, self.busy, self.phase = None, False, "RECORDED"
        self.presentation = presentation
        _fill(self.summary, presentation.summary_rows())
        _fill(self.selectors, presentation.selector_rows())
        _fill(self.returned, presentation.returned_rows())
        _fill(self.header, presentation.header_rows(), unknown_native=True)
        _fill(self.ranges, presentation.range_rows())
        _fill(self.producer, presentation.producer_rows())
        self.full_json.clear()
        self.state_label.setText(
            "Показан сохранённый отчёт. Текущее состояние CZI и процесса не перепроверялось. "
            "Принятие отчёта не подтверждает завершение попытки.")
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active, self.busy = None, False
        self.phase = ("HISTORICAL_ERROR" if self.presentation is not None else
                      "UNSUPPORTED" if isinstance(error, ClientError) and error.status == 501 else "ERROR")
        self.state_label.setText("Новое чтение отчёта не подтверждено. " +
            ("Ниже показан прежний исторический отчёт." if self.presentation else
             "Подтверждённого отчёта нет; это не пустая плоскость."))
        recipient_changed = (isinstance(error, ClientError) and
            (error.code in {"UI_NATIVE_PLANE_WORKSPACE_CHANGED", "UI_INVALID_WORKSPACE_IDENTITY",
                            "UI_CACHE_INVALIDATED"}
             or (error.status == 409 and error.current_snapshot is not None
                 and error.current_snapshot.resource_id == "platform/workspace")))
        if recipient_changed:
            self.original = None
            self.phase = "HISTORICAL_CONTEXT_UNCONFIRMED" if self.presentation else "CONTEXT_UNCONFIRMED"
            self.state_label.setText("Исходная привязка рабочего пространства отозвана. " +
                ("Ниже только прежний исторический отчёт." if self.presentation else
                 "Передайте исходные сведения заново."))
        elif (isinstance(error, ClientError) and error.status == 409
                and error.code == "ARTIFACT_REPORT_NOT_AVAILABLE"):
            # Only an exact artifact conflict can attest storage, never workspace/auth errors.
            original = self.original
            current = None
            if error.current_snapshot is not None:
                from .artifact_storage import detail_status
                try:
                    current = detail_status(error.current_snapshot,
                        artifact_id=original.artifact_id, environment=original.context.environment_kind)
                except (ClientError, ValueError, TypeError, KeyError):
                    pass
            if current is not None:
                self.bind_parent(current)
                if self.original is not None:
                    self.phase = "HISTORICAL_ERROR" if self.presentation else "ERROR"
                    self.state_label.setText("Новое чтение отчёта не подтверждено. " +
                        ("Ниже только прежний исторический отчёт." if self.presentation else
                         "Подтверждённого отчёта нет; это не пустая плоскость."))
            else:
                self.original = self.parent_status = None
                self.phase = "HISTORICAL_PARENT_UNCONFIRMED" if self.presentation else "PARENT_UNCONFIRMED"
        self.diagnostics.setText(getattr(error, "message_ru", "Ответ не удалось подтвердить."))
        self.diagnostics.setToolTip(str(error))
        self._controls()

    def show_full(self):
        if self.presentation is not None:
            # Full bounded Snapshot; no pretty-print expansion, truncation or new GET.
            self.full_json.setPlainText(canonical(self.presentation.envelope()))

    def closeEvent(self, event):
        self._cancel()
        self.calls.pool.waitForDone(5000)
        super().closeEvent(event)
