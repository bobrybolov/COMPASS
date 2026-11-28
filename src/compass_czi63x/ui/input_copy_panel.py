"""Selected-plan preflight, preparation, explicit durable submission and queue readback."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QTabWidget, QPlainTextEdit, QPushButton, QHeaderView, QTableWidgetItem
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table, fill
from .platform_panel import label
from .input_copy_presentation import InputCopySelection, InputCopyPreflightPresentation, InputCopyQueueObservation



def fill_observation(widget, rows):
    # Shared fill() caps every column after resizeColumnsToContents(), including
    # this Stretch column. Only size the label column; preserve the value policy.
    widget.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, text in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            widget.setItem(r, c, item)
    widget.resizeColumnToContents(0)
    widget.setColumnWidth(0, min(widget.columnWidth(0), 600))
    widget.resizeRowsToContents()

def recipient_changed(error):
    return (getattr(error, "code", None) in {
        "UI_INPUT_COPY_WORKSPACE_CHANGED", "UI_INPUT_COPY_REGISTRY_CHANGED",
        "UI_CACHE_INVALIDATED", "UI_INVALID_WORKSPACE_IDENTITY",
        "INPUT_COPY_PREFLIGHT_MISMATCH", "WORKSPACE_RECIPIENT_MISMATCH", "STALE_REVISION"}
        or isinstance(error, ClientError) and error.status == 409
        and error.current_snapshot is not None
        and error.current_snapshot.resource_id in {"platform/workspace", "registry"})


class InputCopyPreflightPanel(QWidget):
    selectionRevoked = Signal()
    planRequested = Signal(object, object)
    def __init__(self, client, *, namespace_id, expected_fingerprint, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.expected_fingerprint = client, namespace_id, expected_fingerprint
        self.history = history
        self.selection = self.view = self.active = None
        self.serial = 0
        self.busy = self.closed = False
        self.phase = "NOT_CONNECTED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done); self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Набор планов не передан. Для оценки выберите сохранённый набор в S02 и получите сведения о файлах.")
        layout.addWidget(self.state_label)
        layout.addWidget(label(
            "Оценка учитывает полный явно выбранный набор и служебные данные каждой копии. "
            "Исходники не читаются. Свободное место наблюдается без резервирования; "
            "наличие готовых и частичных копий не проверяется. Запуск копирования здесь не подключён."))
        self.read_button = QPushButton("Оценить место для выбранных планов")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        tabs = QTabWidget(); tabs.setMinimumHeight(280); tabs.setMaximumHeight(390)
        self.selected = table(["№", "Объявленный путь", "Байт", "Ожидаемый SHA256", "Plan SHA256"])
        self.selected.resizeColumnsToContents()
        tabs.addTab(self.selected, "Исходный выбор")
        self.table = table(["Поле", "Наблюдение"])
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        tabs.addTab(self.table, "Оценка места")
        self.raw = QPlainTextEdit(); self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        tabs.addTab(self.raw, "Полные сведения")
        self.result_tabs = tabs
        self.plan_button = QPushButton("Выбрать отмеченный план для черновика")
        self.plan_button.clicked.connect(self.choose_plan)
        layout.addWidget(self.plan_button)
        self.selected.itemSelectionChanged.connect(self._controls)
        layout.addWidget(tabs); layout.addStretch(1)
        self._controls()

    def _current(self):
        return self.selection is not None and (
            self.history is None or self.history.current.project_id == self.selection.project_id)

    def _controls(self):
        available = not self.closed and not self.busy and self._current()
        self.read_button.setEnabled(available)
        self.plan_button.setEnabled(available and self._selected_plan() is not None)

    def _selected_plan(self):
        row = self.selected.currentRow()
        item = self.selected.item(row, 0) if row >= 0 else None
        if (not self._current() or item is None or not item.isSelected()
                or row >= len(self.selection.plans)):
            return None
        return self.selection.plans[row]

    def choose_plan(self):
        self._controls()
        if self.plan_button.isEnabled():
            self.planRequested.emit(self.selection.validated(), self._selected_plan())

    def revoke(self, message="Исходный набор отозван; требуется новый явный выбор."):
        self.serial += 1
        self.active = self.selection = None
        self.busy = False
        self.calls.discard_pending_reads()
        self.selected.setRowCount(0)
        self.selectionRevoked.emit()
        self.phase = "HISTORICAL" if self.view is not None else "NOT_CONNECTED"
        self.state_label.setText(("Прежняя оценка историческая. " if self.view else "") + message)
        self._controls()

    def set_original_selection(self, selection):
        self.revoke()
        try:
            if not isinstance(selection, InputCopySelection):
                raise ValueError("typed independent original selection required")
            selection = selection.validated()
            if (selection.namespace_id != self.namespace_id
                    or selection.source_fingerprint != self.expected_fingerprint
                    or self.history is not None and self.history.current.project_id != selection.project_id):
                raise ValueError("selection differs from original UI recipient/project")
            self.selection = selection
            self.phase = "ORIGINAL_SELECTED"
            fill(self.selected, selection.rows)
            self.state_label.setText("Явный набор сохранён. Оценка места ещё не выполнена.")
            # Historical result remains visibly historical until a new explicit read.
            if self.view is not None:
                self.state_label.setText("Прежняя оценка историческая. Новый явный набор сохранён.")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.phase = "INVALID_ORIGINAL"
            self.state_label.setText("Исходный набор не подтверждён; оценка закрыта.")
            self.state_label.setToolTip(getattr(error, "code", "UI_INVALID_INPUT_COPY_SELECTION"))
        self._controls()

    def navigation_changed(self):
        self.revoke("Навигационный контекст изменился; требуется новый исходный набор.")

    def read(self):
        self._controls()
        if not self.read_button.isEnabled(): return
        selection = self.selection.validated()
        self.serial += 1
        history = None if self.history is None else self.history.begin_request("input-copy-preflight")
        token = (self.serial, selection.key, history, self.client.snapshot_cache_info()["generation"])
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Наблюдение места без чтения исходников и без копирования…")
        self._controls()
        prior = self.view if self.view is not None and self.view.selection.key == selection.key else None
        self.calls.submit_latest(token, lambda:self.client.input_copy_preflight(selection, prior=prior))

    def _accepts(self, token):
        return (not self.closed and token == self.active and self._current()
            and self.selection.key == token[1]
            and (self.history is None or self.history.accepts(token[2])))

    def _done(self, token, view):
        if not self._accepts(token): return
        if self.client.snapshot_cache_info()["generation"] != token[3]:
            self._failed(token, ClientError("UI_CACHE_INVALIDATED", "Контекст оценки сброшен до принятия ответа."))
            return
        try:
            if not isinstance(view, InputCopyPreflightPresentation) or view.selection.key != token[1]:
                raise ClientError("UI_INVALID_INPUT_COPY_PREFLIGHT", "Ответ принадлежит другому исходному выбору.")
            view = InputCopyPreflightPresentation.parse(view.snapshot, selection=self.selection)
        except (ClientError, ValueError, TypeError, KeyError) as error:
            self._failed(token, error); return
        self.active, self.busy, self.view = None, False, view
        self.phase = view.preflight.to_dict()["capacity"]["state"]
        fill_observation(self.table, view.rows)
        self.raw.setPlainText(canonical(dict(snapshot_revision=view.snapshot.revision,
            workspace_revision=view.selection.workspace.revision, data=view.preflight.to_dict())))
        self.result_tabs.setCurrentWidget(self.table)
        self.state_label.setText(("Места недостаточно. " if self.phase == "BLOCKED_LOCAL_STORAGE_CAPACITY"
            else "Наблюдаемого места достаточно. ") + "Резервирование и запуск не выполнены.")
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token): return
        if self.client.snapshot_cache_info()["generation"] != token[3]:
            error = ClientError("UI_CACHE_INVALIDATED", "Контекст оценки сброшен.")
        self.active, self.busy = None, False
        if recipient_changed(error):
            self.revoke("Workspace, реестр или контекст чтения изменились; нужен новый исходный набор.")
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Прежняя оценка историческая. " if self.view else "")
            + ErrorPresentation.from_error(error).heading)
        self.state_label.setToolTip(getattr(error, "code", "UI_INPUT_COPY_ERROR"))
        self._controls()

    def closeEvent(self, event):
        self.closed = True; self.revoke()
        super().closeEvent(event)


_UNSET = object()


class InputCopyPanel(QWidget):
    jobOpenRequested = Signal(str, str)

    def __init__(self, client, *, namespace_id, expected_fingerprint, history=None,
                 profile_root=None, profile=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.expected_fingerprint = client, namespace_id, expected_fingerprint
        self.history = history
        self.environment = None
        self.serial = 0
        self.view = self.active = None
        self.closed = self.busy = False
        self.phase = "NOT_LOADED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done); self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        page = QWidget(); part = QVBoxLayout(page)
        self.state_label = label("Очередь копирования не прочитана; число попыток неизвестно.")
        part.addWidget(self.state_label)
        self.refresh_button = QPushButton("Обновить состояние очереди копирования")
        self.refresh_button.clicked.connect(lambda:self.refresh())
        part.addWidget(self.refresh_button)
        self.detail_tabs = QTabWidget(); self.detail_tabs.setMinimumHeight(280); self.detail_tabs.setMaximumHeight(360)
        self.table = table(["Поле", "Сведения очереди"])
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.raw = QPlainTextEdit(); self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.detail_tabs.addTab(self.table, "Состояние"); self.detail_tabs.addTab(self.raw, "Полные сведения")
        part.addWidget(self.detail_tabs)
        part.addWidget(label("Очередь общая для приложения. Её счётчики не определяют biological n, "
            "состав выбранного набора или готовность CZI. Настройка не предоставляет ресурсы "
            "и не подтверждает присутствие процесса. Отдельная отправка подготовленной команды доступна в своей вкладке."))
        part.addStretch(1)
        self.tabs.addTab(page, "Очередь — наблюдение")
        self.preflight = InputCopyPreflightPanel(client, namespace_id=namespace_id,
            expected_fingerprint=expected_fingerprint, history=history)
        self.tabs.addTab(self.preflight, "Место для исходного выбора")
        from .input_copy_prepare_panel import InputCopyPreparationPanel
        self.preparation = InputCopyPreparationPanel(client, namespace_id=namespace_id,
            expected_fingerprint=expected_fingerprint, history=history)
        self.preflight.selectionRevoked.connect(self.preparation.clear)
        self.preflight.planRequested.connect(self._choose_plan)
        self.tabs.addTab(self.preparation, "Черновик копии — без запуска")
        from .input_copy_submission_panel import InputCopySubmissionPanel
        self.submission = InputCopySubmissionPanel(client, namespace_id=namespace_id,
            expected_fingerprint=expected_fingerprint, history=history, profile_root=profile_root, profile=profile)
        self.preparation.submissionRequested.connect(self._open_submission)
        self.submission.jobOpenRequested.connect(self.jobOpenRequested.emit)
        self.tabs.addTab(self.submission, "Отдельная отправка задания")
        self.tabs.setMaximumHeight(640)
        layout.addWidget(self.tabs); layout.addStretch(1)

    def _open_submission(self, view):
        current = self.preparation.current_prepared()
        if (current is not None and current.attempt.key == view.attempt.key
                and current.prepared.to_dict() == view.prepared.to_dict()
                and self.submission.set_original(view)):
            self.tabs.setCurrentWidget(self.submission)

    def _choose_plan(self, selection, plan):
        self.preparation.set_original_plan(selection, plan)
        self.tabs.setCurrentWidget(self.preparation)

    def navigation_changed(self):
        self.serial += 1; self.active = None; self.busy = False
        self.calls.discard_pending_reads()
        self.preflight.navigation_changed()
        self.submission.navigation_changed()
        if self.view is not None:
            self.phase = "HISTORICAL"
            self.state_label.setText("Историческое состояние очереди; навигационный контекст изменился.")

    def refresh(self, *, environment=_UNSET):
        if self.closed: return
        if environment is not _UNSET and environment != self.environment:
            self.navigation_changed()
            self.view = None; self.table.setRowCount(0); self.raw.clear()
            self.environment = environment
        self.serial += 1
        history = None if self.history is None else self.history.begin_request("input-copy-queue")
        token = (self.serial, self.environment, self.client.snapshot_cache_info()["generation"], history)
        self.active = token
        if self.environment not in {"REAL", "SYNTHETIC"}:
            self._failed(token, ClientError("UI_QUEUE_ENVIRONMENT_NOT_CONFIRMED", "Среда реестра не подтверждена."))
            return
        self.busy, self.phase = True, "LOADING"
        self.state_label.setText("Чтение очереди… " + ("Прежние сведения исторические." if self.view else ""))
        self.calls.submit_latest(token, lambda:InputCopyQueueObservation.read(self.client,
            namespace_id=self.namespace_id, source_fingerprint=self.expected_fingerprint,
            environment_kind=token[1]))

    def _accepts(self, token):
        return not self.closed and token == self.active and (
            self.history is None or self.history.accepts(token[3]))

    def _done(self, token, view):
        if not self._accepts(token): return
        if self.client.snapshot_cache_info()["generation"] != token[2]:
            self._failed(token, ClientError("UI_CACHE_INVALIDATED", "Контекст очереди сброшен до принятия ответа."))
            return
        self.active, self.busy, self.view = None, False, view
        p = view.presentation
        self.phase = p.status.to_dict()["configuration_state"]
        fill_observation(self.table, p.rows)
        self.raw.setPlainText(canonical(dict(data=p.status.to_dict(),
            snapshot_revision=p.snapshot.revision, workspace_revision=view.workspace_revision)))
        self.state_label.setText("Состояние очереди получено; это наблюдение без предоставления допуска.")

    def _failed(self, token, error):
        if not self._accepts(token): return
        self.active, self.busy = None, False
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Историческое состояние очереди. " if self.view else "")
            + ErrorPresentation.from_error(error).heading)
        self.state_label.setToolTip(getattr(error, "code", "UI_INPUT_COPY_ERROR"))
        if recipient_changed(error): self.preflight.revoke()

    def closeEvent(self, event):
        self.closed = True; self.active = None
        self.submission.close()
        self.calls.discard_pending_reads(); self.preflight.close(); self.preparation.close()
        self.submission.calls.pool.waitForDone(31000)
        super().closeEvent(event)
