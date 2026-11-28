"""S15 current local administrative recipient; read-only, no pending-command reconciliation."""
from PySide6.QtWidgets import (
    QAbstractItemView, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .platform_panel import label
from .status_labels import environment_text

_UNCHANGED = object()


class WorkspacePanel(QWidget):
    def __init__(self, client, *, expected_fingerprint, namespace_id, parent=None):
        super().__init__(parent)
        self.client = client
        self.fingerprint, self.namespace_id = expected_fingerprint, namespace_id
        self.environment = None
        self.view = self.previous = None
        self.context = None
        self.serial = 0
        self.busy = self.current = self.closed = False
        self.phase = "NOT_LOADED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Подключение и серверное хранилище"))
        self.endpoint_label = label()
        layout.addWidget(self.endpoint_label)
        self.state_label = label("Текущее серверное хранилище ещё не подтверждено.")
        layout.addWidget(self.state_label)
        self.refresh_button = QPushButton("Проверить текущее хранилище")
        self.refresh_button.clicked.connect(lambda: self.refresh())
        layout.addWidget(self.refresh_button)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Поле", "Подтверждённые сведения"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        self.previous_label = label()
        layout.addWidget(self.previous_label)
        self.details_toggle = QPushButton("Сведения административной привязки")
        self.details_toggle.setCheckable(True)
        layout.addWidget(self.details_toggle)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(180)
        self.details.hide()
        self.details_toggle.toggled.connect(self.details.setVisible)
        layout.addWidget(self.details)
        layout.addWidget(label(
            "Показано хранилище текущего явно настроенного локального подключения. "
            "Проверка доступа не устанавливает свежесть данных, состояние диска, готовность CZI или научную квалификацию. "
            "Для сохранённого запроса исходное хранилище проверяется отдельно на вкладке проверки байтов в S02. "
            "Эта панель не повторяет команды, не меняет подключение и не настраивает удалённый сервер."))
        layout.addStretch(1)
        self._controls()

    def _endpoint(self):
        data = self.client.connection_endpoint()
        return data["host"], data["port"]

    def _controls(self):
        self.refresh_button.setEnabled(not self.closed)
        self.details_toggle.setEnabled(self.view is not None)
        if self.view is None:
            self.details_toggle.setChecked(False)

    def _clear_view(self):
        self.view = self.previous = None
        self.current = False
        self.table.setRowCount(0)
        self.previous_label.clear()
        self.details.clear()

    def refresh(self, *, environment=_UNCHANGED):
        if self.closed:
            return
        if environment is not _UNCHANGED:
            self.environment = environment
        endpoint = self._endpoint()
        context = (self.environment, endpoint)
        if context != self.context:
            self._clear_view()
        self.context = context
        self.serial += 1
        token = (self.serial, context)
        self.current = False
        self.endpoint_label.setText("Локальный сервер: " + endpoint[0] + ":" + str(endpoint[1]))
        if self.environment not in {"REAL", "SYNTHETIC", "DOCUMENT_ONLY"}:
            self.calls.discard_pending_reads()
            self.busy, self.phase = False, "CONTEXT_NOT_PROVIDED"
            self.state_label.setText("Среда текущего подключения не подтверждена; запрос хранилища закрыт.")
            self.state_label.setToolTip("UI_WORKSPACE_ENVIRONMENT_NOT_CONFIRMED")
            self._controls()
            return
        self.busy, self.phase = True, "LOADING"
        self.state_label.setText(
            "Проверяем доступ к текущему хранилищу… "
            + ("Предыдущий ответ показан как исторические сведения." if self.view is not None else ""))
        self.state_label.setToolTip("")
        self._controls()
        client = self.client
        self.calls.submit_latest(token, lambda: client.workspace_identity(
            namespace_id=self.namespace_id, source_fingerprint=self.fingerprint,
            environment_kind=token[1][0]))

    def _accepts(self, token):
        return (not self.closed and token == (self.serial, self.context)
                and self.context == (self.environment, self._endpoint()))

    def _done(self, token, value):
        if not self._accepts(token):
            return
        try:
            if not isinstance(value, WorkspaceIdentityView):
                raise ValueError("shared identity required")
            view = WorkspaceIdentityView.from_snapshot(value.to_snapshot())
            data = view.to_dict()
            if (data["namespace_id"] != self.namespace_id or data["source_fingerprint"] != self.fingerprint
                    or data["environment_kind"] != self.environment):
                raise ValueError("unbound workspace source context")
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            self._failed(token, ClientError("UI_INVALID_WORKSPACE_IDENTITY",
                                           "Ответ не связан с текущим подключением и источниками."))
            return
        changed = self.view is not None and self.view.revision != view.revision
        if changed:
            self.previous = self.view
        self.busy, self.current, self.view = False, True, view
        self.phase = "RECIPIENT_CHANGED" if changed else "CURRENT"
        self.state_label.setText(
            "На текущем адресе подтверждено другое хранилище. Сохранённые запросы проверяются отдельно в S02."
            if changed else "Получен аутентифицированный ответ текущего серверного хранилища.")
        self.state_label.setToolTip("")
        rows = (
            ("Среда приложения", environment_text(data["environment_kind"])),
            ("Идентификатор хранилища", data["workspace_id"]),
            ("Проверка доступа", "Сервер ответил на запрос."),
            ("Свежесть данных", "Этой проверкой не устанавливается."),
        )
        self.table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, text in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(0, min(self.table.columnWidth(0), 300))
        self.previous_label.setText(
            "Предыдущее подтверждённое хранилище на этом адресе: " + self.previous.to_dict()["workspace_id"]
            if self.previous is not None else "")
        self.details.setPlainText(canonical(view.to_snapshot()))
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.busy, self.current, self.phase = False, False, "ERROR"
        self.state_label.setText(
            "Текущее серверное хранилище не подтверждено. "
            + ("Показаны исторические сведения последнего подтверждённого ответа."
               if self.view is not None else "Подтверждённого ответа для текущего контекста нет."))
        self.state_label.setToolTip(str(error))
        self._controls()

    def closeEvent(self, event):
        self.closed = True
        self.serial += 1
        self.current = False
        self.calls.discard_pending_reads()
        self.phase = "CLOSED"
        super().closeEvent(event)
