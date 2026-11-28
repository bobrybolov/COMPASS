"""S02 explicit STAT-only observations and handoff to existing copy preflight."""
from uuid import uuid4

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QPlainTextEdit, QTabWidget

from compass_czi63x.contracts import canonical
from compass_czi63x.input_copy_preflight import REQUEST_BYTES
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .platform_panel import label
from .job_attempts_panel import table
from compass_czi63x.queue_contract import hash_value
from .selected_input_observation_presentation import (
    SelectedInputBinding, SelectedInputOutcome, SelectedInputStatusView,
    observe_selected_input, read_selected_input_status,
)

_STATE_TEXT = {"AVAILABLE": "Настроено получение свойств выбранных записей.",
               "NOT_CONFIGURED": "Получение свойств выбранных файлов не настроено.",
               "BLOCKED": "Получение свойств выбранных файлов заблокировано."}
_ROW_TEXT = {"OBSERVED": "Свойства получены", "EXCLUDED": "Исключено из этого действия",
             "ERROR": "Ошибка получения свойств"}


class SelectedInputObservationPanel(QWidget):
    copySelectionRequested = Signal(object)

    def __init__(self, client, *, namespace_id, expected_fingerprint, history, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id = client, namespace_id
        self.expected_fingerprint, self.history = expected_fingerprint, history
        self.binding = self.view = self.status = self.active = None
        self.last_outcome = self.previous_outcome = None
        self.handoff_error_revision = None
        self.serial = self.context_serial = 0
        self.basis_history = self.basis_generation = self.basis_endpoint = None
        self.busy = self.closed = False
        self.phase = "NOT_BOUND"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Выберите текущий сохранённый набор отдельных файлов.")
        self.original_label = label()
        self.summary_label = label("Свойства записей ещё не получены; размер не считается нулевым.")
        self.configuration_label = label("Настройка получения сведений ещё не прочитана.")
        for item in (self.state_label, self.original_label, self.summary_label, self.configuration_label):
            layout.addWidget(item)
        layout.addWidget(label(
            "Получаются только расположение и свойства системных записей. Содержимое CZI, "
            "каналы, сцены и геометрия не читаются. План копии не означает допуск или запуск; "
            "зарегистрированных источников и научных результатов это действие не создаёт."))
        row = QHBoxLayout()
        self.status_button = QPushButton("Прочитать настройку")
        self.observe_button = QPushButton("Получить сведения о выбранных файлах")
        self.copy_button = QPushButton("Перейти к оценке места для копий")
        self.status_button.clicked.connect(self.refresh_configuration)
        self.observe_button.clicked.connect(self.observe)
        self.copy_button.clicked.connect(self.handoff)
        for item in (self.status_button, self.observe_button, self.copy_button):
            row.addWidget(item)
        layout.addLayout(row)
        self.tabs = QTabWidget()
        self.rows = table(["Выбранный путь", "Относительный путь", "Состояние",
                           "Причина", "Размер записи, байт"])
        self.tabs.addTab(self.rows, "Полученные свойства")
        self.original = QPlainTextEdit()
        self.original.setReadOnly(True)
        self.original.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.tabs.addTab(self.original, "Исходный запрос")
        self.tabs.addTab(self.raw, "Полный ответ — история наблюдения")
        layout.addWidget(self.tabs, 1)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(140)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _current_binding(self):
        binding = self.binding
        return (not self.closed and binding is not None
                and self.history.current.project_id == binding.project_id
                and self.history.revision == self.basis_history
                and self.client.snapshot_cache_info()["generation"] == self.basis_generation
                and tuple(sorted(self.client.connection_endpoint().items())) == self.basis_endpoint)

    def _current_view(self):
        return (self._current_binding() and self.view is not None
                and self.view.attempt.binding.key == self.binding.key
                and self.view.attempt.cache_generation == self.basis_generation)

    def _controls(self):
        allowed = not self.closed and not self.busy and self._current_binding()
        uncertain = (self.last_outcome is not None and self.last_outcome.error is not None
                     and self.last_outcome.post_started and self.binding is not None
                     and self.last_outcome.binding.key == self.binding.key)
        self.status_button.setEnabled(bool(allowed))
        self.observe_button.setEnabled(bool(allowed and not uncertain))
        plans = self.view.plans if self._current_view() else ()
        unsupported = self.view is not None and self.view.snapshot.revision == self.handoff_error_revision
        self.copy_button.setEnabled(bool(allowed and plans and not unsupported))
        self.copy_button.setText("Передать планы к оценке места (" + str(len(plans)) + ")"
                                if plans else "Перейти к оценке места для копий")

    def navigation_changed(self):
        self.context_serial += 1
        self.binding = None
        self.calls.discard_pending_reads()
        # An in-flight POST keeps its identity/busy state until its actual reply.
        self.phase = "HISTORICAL" if self.view or self.last_outcome else "NOT_BOUND"
        if not self.closed:
            self.state_label.setText("Контекст изменился. Прежние сведения исторические; "
                                    "нового обращения к исходникам не было.")
            self._controls()

    def set_saved_selection(self, saved, selection_id):
        self.navigation_changed()
        if self.closed:
            return
        try:
            binding = SelectedInputBinding.capture(saved, selection_id,
                namespace_id=self.namespace_id, source_fingerprint=self.expected_fingerprint,
                project_id=self.history.current.project_id)
            self.binding = binding
            self.basis_history = self.history.revision
            self.basis_generation = self.client.snapshot_cache_info()["generation"]
            self.basis_endpoint = tuple(sorted(self.client.connection_endpoint().items()))
            self.original_label.setText(
                "Выбран сохранённый набор: " + str(len(binding.intent["selection"]["paths"])) +
                " путей; среда " + binding.environment_kind + ".")
            self.phase = "SELECTED_NOT_OBSERVED"
            self.state_label.setText("Набор выбран; свойства ещё не запрошены." if not self.busy else
                                    "Предыдущий запрос завершается; новый набор ещё не запрошен.")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.binding = None
            self.phase = "INVALID_SELECTION"
            self.state_label.setText("Текущий сохранённый набор не подтверждён.")
            self.diagnostics.setPlainText(str(error))
        self._controls()

    def _token_context(self, token):
        return (not self.closed and token == self.active
                and token[2] == self.context_serial and self._current_binding()
                and self.binding.key == token[3])

    def _start(self, kind, function):
        self.serial += 1
        token = (kind, self.serial, self.context_serial, self.binding.key)
        self.active, self.busy = token, True
        if kind == "observe":
            self.view = None
        self.phase = "LOADING_CONFIGURATION" if kind == "status" else "OBSERVING"
        self.state_label.setText("Чтение настройки…" if kind == "status" else
                                "Получение свойств выбранных записей; содержимое CZI не читается…")
        self._controls()
        self.calls.submit(token, lambda: function(lambda: self._token_context(token)))

    def refresh_configuration(self):
        self._controls()
        if self.status_button.isEnabled():
            binding = self.binding
            self._start("status", lambda guard: read_selected_input_status(
                self.client, binding, guard=guard))

    def observe(self):
        self._controls()
        if not self.observe_button.isEnabled():
            return
        binding, request_id = self.binding, str(uuid4())
        self._start("observe", lambda guard: observe_selected_input(
            self.client, binding, request_id, guard=guard))

    def _show_status(self, status):
        self.status = status
        data = status.snapshot.data
        message = _STATE_TEXT[status.state] + " " + data["reason_code"]
        if status.configuration is not None:
            config = status.configuration.to_dict()
            message += ("\nКорень исходников: " + config["source_root"] +
                        "\nКаталог копий: " + config["destination_root"] +
                        "\nПредел выбранных файлов: " + str(config["max_selected_files"]) +
                        "; предел байт одного файла: " + str(config["max_file_bytes"]) + ".")
        self.configuration_label.setText(message)

    def _done(self, token, value):
        if token != self.active:
            return
        current = self._token_context(token)
        self.active, self.busy = None, False
        if isinstance(value, SelectedInputOutcome):
            self.previous_outcome, self.last_outcome = self.last_outcome, value
        if self.closed:
            return
        if not current:
            self.phase = "HISTORICAL"
            self.state_label.setText("Ответ относится к прежнему контексту. "
                                    "Текущие планы не получены; автоматического повтора нет.")
            self._controls()
            return
        if token[0] == "status":
            if not isinstance(value, SelectedInputStatusView):
                self._failed_current(ClientError("UI_INVALID_SELECTED_INPUT_STATUS", "Настройка не подтверждена."))
            else:
                self._show_status(value)
                self.phase = value.state
                self.state_label.setText(_STATE_TEXT[value.state] + " Обращения к файлам не было.")
        elif not isinstance(value, SelectedInputOutcome):
            self._failed_current(ClientError("UI_INVALID_SELECTED_INPUT_RESULT", "Ответ не подтверждён."))
        else:
            if value.status is not None:
                self._show_status(value.status)
            if value.attempt is not None:
                self.original.setPlainText(canonical(dict(
                    request=value.attempt.request.to_dict(), endpoint=value.attempt.endpoint,
                    selection_sha256=hash_value(value.binding.intent),
                    post_started=value.post_started)))
            if value.error is not None:
                self.view = None
                self.phase = "UNCONFIRMED" if value.post_started else "ERROR"
                self._failed_current(value.error, preserve_phase=True)
            elif value.view is None:
                self.view = None
                self.phase = value.status.state
                self.state_label.setText(_STATE_TEXT[self.phase] + " Свойства файлов не запрошены.")
            else:
                self.view = value.view
                self._render(value.view)
        self._controls()

    def _render(self, view):
        from PySide6.QtWidgets import QTableWidgetItem
        data = view.observation.to_dict()
        self.phase = "OBSERVATION_RETURNED_" + data["source_stat"]
        self.rows.setRowCount(len(data["rows"]))
        counts = {state: sum(row["state"] == state for row in data["rows"])
                  for state in _ROW_TEXT}
        for i, item in enumerate(data["rows"]):
            values = (item["literal_path"], item["relative_path"] or "Не определён",
                      _ROW_TEXT[item["state"]], item["reason_code"],
                      "Не получен" if item["identity"] is None else str(item["identity"]["size_bytes"]))
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                self.rows.setItem(i, column, cell)
        self.rows.resizeColumnsToContents()
        for column in range(self.rows.columnCount()):
            self.rows.setColumnWidth(column, min(self.rows.columnWidth(column), 400))
        self.rows.resizeRowsToContents()
        self.summary_label.setText(
            f"Выбранных путей: {len(data['rows'])}; свойства получены: {counts['OBSERVED']}; "
            f"исключено из действия: {counts['EXCLUDED']}; ошибок: {counts['ERROR']}; "
            f"планов копии: {len(data['copy_plans'])}. Полный ожидаемый состав неизвестен.")
        errors = [x for x in (data["source_root_error"], data["destination_error"]) if x is not None]
        capacity = ("Не получено" if data["destination_available_bytes"] is None else
                    str(data["destination_available_bytes"]) + " байт — наблюдение, не резерв")
        self.state_label.setText(
            "Свойства записей получены; содержимое CZI, его каналы, сцены и геометрия не проверены. "
            "Копирование не запущено." + (" Причины ограничения: " + ", ".join(errors) if errors else ""))
        self.raw.setPlainText(canonical(dict(snapshot_revision=view.snapshot.revision,
                                            observation=data)))
        self.diagnostics.setPlainText("Свободное место: " + capacity +
            "\nРегистрация источников NOT_PERFORMED; copy/native/format/science NOT_RUN; admission NOT_GRANTED.")

    def _failed_current(self, error, *, preserve_phase=False):
        self.view = None
        if not preserve_phase:
            self.phase = "ERROR"
        presentation = ErrorPresentation.from_error(error)
        self.state_label.setText(presentation.heading +
            (" Исход запроса свойств не подтверждён; текущих планов нет. Автоматического повтора нет."
             if self.phase == "UNCONFIRMED" else " Новых подтверждённых свойств или планов нет."))
        self.diagnostics.setPlainText(presentation.details)

    def _failed(self, token, error):
        if token != self.active:
            return
        current = self._token_context(token)
        self.active, self.busy = None, False
        if self.closed:
            return
        if current:
            self._failed_current(error)
        else:
            self.phase = "HISTORICAL_ERROR"
            self.state_label.setText("Ответ прежнего контекста не принят; нового запроса нет.")
        self._controls()

    def handoff(self):
        self._controls()
        if not self.copy_button.isEnabled():
            return
        try:
            selection = self.view.copy_selection()
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            limit = any(getattr(item, "code", None) == "INPUT_COPY_PREFLIGHT_LIMIT"
                        for item in (error, error.__cause__))
            self.handoff_error_revision = self.view.snapshot.revision
            self.phase = "HANDOFF_UNSUPPORTED" if limit else "HANDOFF_ERROR"
            self.state_label.setText(
                "Полный набор превышает размер запроса оценки места; передача не поддерживается."
                if limit else "Полный набор не удалось передать в оценку места.")
            self.diagnostics.setPlainText(
                ("INPUT_COPY_PREFLIGHT_LIMIT · предел " + str(REQUEST_BYTES) + " байт.\n" if limit else "")
                + "Сведения обо всех выбранных путях сохранены полностью. Набор не усечён; "
                "запрос оценки, копирование и новое наблюдение не отправлены.\n" + str(error))
            self._controls()
            return
        self.copySelectionRequested.emit(selection)

    def closeEvent(self, event):
        self.closed = True
        self.context_serial += 1
        self.calls.discard_pending_reads()
        super().closeEvent(event)
