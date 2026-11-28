"""Explicit metadata-only collection read; independent parent and retained intent required."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.native_plane_collection_profile import collection_spec
from compass_czi63x.native_plane_collection_view import MAX_VIEW_BYTES
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .native_collection_handoff import NativeCollectionIntentHandoff
from .native_collection_client import NativeCollectionClient, CollectionHeaderReadResult, endpoint, failure
from .job_attempts_panel import table
from .platform_panel import label


class NativeCollectionHeaderPanel(QWidget):
    resultReady = Signal(object, object)
    bindingInvalidated = Signal()

    def __init__(self, client, *, namespace_id=None, fingerprint=None,
                 profile_root=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.history = history
        self.reader = None if profile_root is None else NativeCollectionClient(client, profile_root)
        self.original = self.origin_context = self.parent_status = self.parent_context = None
        self.last_result = self.view = self.active = None
        self._result_token = None
        self.serial = self.navigation_revision = self.capacity_value = 0
        self.current = self.busy = self.closed = False
        self.scope_source_id = None
        self.phase = "NOT_PROVIDED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Независимый исходный план не предоставлен [NOT_PROVIDED].")
        layout.addWidget(self.state_label)
        layout.addWidget(label("Читаются сохранённые plan/report/manifest metadata. Массивы и CZI "
            "не передаются и не перепроверяются этим reader. Выбор артефакта в хранилище — "
            "отдельная прежняя проверка, которая может проверять его byte payload."))
        self.origin_label = label("Выберите проверенный исходный план в форме подготовки коллекции.")
        self.parent_label = label("Отдельно выберите COMMITTED raw-native-plane-collection/1.")
        layout.addWidget(self.origin_label)
        layout.addWidget(self.parent_label)
        self.profile = QComboBox()
        self.profile.addItem("Предел полного ответа не предоставлен", None)
        self.profile.addItem("Выбрать явно: collection-metadata-viewer-v1, 65536 байт", 65536)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        layout.addWidget(self.profile)
        bar = QHBoxLayout()
        bar.addWidget(label("Предел полного ответа, байт"))
        self.capacity = QSpinBox()
        self.capacity.setRange(0, MAX_VIEW_BYTES)
        self.capacity.setSpecialValueText("NOT_PROVIDED")
        self.capacity.valueChanged.connect(self._capacity_changed)
        bar.addWidget(self.capacity)
        layout.addLayout(bar)
        self.read_button = QPushButton("Прочитать сохранённые metadata коллекции")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        self.table = table(["Сведения", "Сохранённое значение"])
        self.members = table(["Позиция", "Native индексы", "Оси", "Размерности",
                              "dtype / endian", "Байт", "SHA256"])
        self.tabs.addTab(self.table, "Provenance и границы")
        self.tabs.addTab(self.members, "Только явные участники")
        page = QWidget()
        full_layout = QVBoxLayout(page)
        self.full_button = QPushButton("Показать полный ограниченный JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full)
        full_layout.addWidget(self.full_button)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск буквального текста в полном bounded JSON")
        self.search.returnPressed.connect(self.find_next)
        full_layout.addWidget(self.search)
        self.find_button = QPushButton("Найти следующее")
        self.find_button.clicked.connect(self.find_next)
        full_layout.addWidget(self.find_button)
        self.full_json = QPlainTextEdit()
        self.full_json.setReadOnly(True)
        full_layout.addWidget(self.full_json)
        self.tabs.addTab(page, "Полный ответ / поиск")
        layout.addWidget(self.tabs, 1)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(100)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _context(self):
        return (endpoint(self.client), self.client.snapshot_cache_info()["generation"],
            None if self.history is None else self.history.revision)

    def _eligible(self):
        if (self.closed or not self.current or self.reader is None or self.original is None
                or self.origin_context != self._context() or self.parent_context != self._context()
                or self.parent_status is None):
            return False
        p = self.parent_status.to_dict()
        return ((self.scope_source_id is None
                or self.original.context.source.to_dict()["id"] == self.scope_source_id)
            and p["state"] == "COMMITTED" and p["reason_code"] is None
            and p["spec"] == collection_spec(self.original.plan) and p["descriptor"] is not None
            and (self.history is None or self.history.current.screen_id == "S15"
                and self.history.current.project_id == self.original.context.biological_project_id))

    def _controls(self):
        self.read_button.setEnabled(self._eligible() and not self.busy and self.capacity_value > 0)
        self.full_button.setEnabled(self.view is not None)
        self.find_button.setEnabled(self.view is not None)
        self.search.setEnabled(self.view is not None)

    def current_read_result(self):
        """Current independent metadata receipt, never a full-member grant."""
        try:
            if (self.closed or self.busy or self.phase != "RECORDED_METADATA"
                    or type(self.last_result) is not CollectionHeaderReadResult
                    or self._result_token is None or self._result_token != self._token()
                    or self.capacity.value() != self.capacity_value or not self._eligible()):
                return None
            return self.last_result
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            return None

    def current_read_token(self):
        return self._result_token if self.current_read_result() is not None else None

    def _cancel(self):
        self.serial += 1
        token = self.serial
        self._result_token = None
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()
        self.bindingInvalidated.emit()
        return token

    def _historical(self, reason):
        token = self._cancel()
        if token != self.serial:
            return token
        self.last_result = None
        self.phase = "HISTORICAL_METADATA" if self.view is not None else "NOT_REQUESTED"
        self.state_label.setText(reason + (" Показан прежний исторический ответ." if self.view else ""))
        self._controls()
        return token

    def revoke_original(self):
        self.origin_context = None
        self._historical("Исходный план отозван; явно передайте независимый текущий план заново.")

    def set_original(self, original):
        try:
            if not isinstance(original, NativeCollectionIntentHandoff):
                raise ValueError("Independent typed original required")
            original = original.validated()
            if (original.context.profile.project_id != self.namespace_id
                    or original.context.profile.source_fingerprint != self.fingerprint):
                raise ValueError("Foreign independent original")
            changed = self.original is None or self.original.key != original.key
            token = self._cancel()
            if token != self.serial:
                return False
            self.original, self.origin_context = original, self._context()
            self.last_result = None
            if changed:
                self.view = None
                self.table.setRowCount(0)
                if token != self.serial:
                    return False
                self.members.setRowCount(0)
                if token != self.serial:
                    return False
                self.full_json.clear()
                if token != self.serial:
                    return False
            self.origin_label.setText(original.context.environment_kind + " · независимый plan SHA256: "
                + original.plan.plan_sha256 + "\nПолный source plan сохранён отдельно от header.")
            self.state_label.setText("Исходный план выбран; metadata ещё не запрошены."
                + (" Прежний ответ исторический." if self.view else ""))
            self.phase = "ORIGINAL_SELECTED"
            self._controls()
            return True
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            self.revoke_original()
            self.diagnostics.setPlainText(str(error))
            return False

    def set_source_scope(self, source_id):
        if source_id != self.scope_source_id:
            self.scope_source_id = source_id
            self.origin_context = None
            self._historical("Область источника изменена; origin требует явного выбора.")

    def begin_parent(self, artifact_id):
        self.parent_status = self.parent_context = None
        self.current = False
        token = self._historical("Выбор COMMITTED коллекции проверяется отдельно.")
        if token != self.serial:
            return
        self.parent_label.setText("Актуальный независимый parent не подтверждён.")

    def bind_parent(self, status, *, current):
        old = None if self.parent_status is None else self.parent_status.to_dict()
        self.parent_status = ArtifactStorageStatus.from_dict(status.to_dict()) if isinstance(status, ArtifactStorageStatus) else None
        p = None if self.parent_status is None else self.parent_status.to_dict()
        self.current = bool(current and p and p["state"] == "COMMITTED"
            and p["spec"]["metadata"]["role"] == "RAW_NATIVE"
            and p["spec"]["metadata"]["format"] == "raw-native-plane-collection/1"
            and p["reason_code"] is None and p["descriptor"] is not None)
        self.parent_context = self._context() if self.current else None
        if p != old:
            token = self._cancel()
            if token != self.serial:
                return
            self.last_result = self.view = None
            self.table.setRowCount(0)
            self.members.setRowCount(0)
            self.full_json.clear()
            self.phase = "NOT_REQUESTED"
            self.state_label.setText("Коллекция выбрана; metadata ещё не запрошены. "
                "Нужны независимый исходный план и явный предел полного ответа."
                if self.current else "Текущая COMMITTED коллекция не подтверждена.")
        elif not self.current:
            token = self._historical("Независимый текущий parent отозван.")
            if token != self.serial:
                return
        elif self._result_token is not None and self.current_read_result() is None:
            token = self._historical("Контекст metadata receipt изменился.")
            if token != self.serial:
                return
        self.parent_label.setText("COMMITTED collection: " + p["spec"]["metadata"]["id"]
            if self.current else "Выберите COMMITTED коллекцию; это не empty result.")
        self._controls()

    def navigation_changed(self):
        self.navigation_revision += 1
        self.current = False
        self.parent_context = self.origin_context = None
        self._historical("Навигация изменилась; origin и parent требуют явного выбора.")

    def _profile_changed(self, *_):
        self.capacity.setValue(self.profile.currentData() or 0)

    def _capacity_changed(self, value):
        self.capacity_value = value
        self._historical("Явный предел изменён; автоматического расширения или повторного чтения нет.")

    def _token(self):
        return (self.serial, self.navigation_revision, self._context(), self.capacity_value,
            None if self.original is None else self.original.key,
            None if self.parent_status is None else hash_value(self.parent_status.to_dict()))

    def read(self):
        if self.capacity.value() != self.capacity_value:
            self._capacity_changed(self.capacity.value())
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        self._result_token = None
        token = self._token()
        self.active, self.busy, self.phase = token, True, "READING_METADATA"
        self.state_label.setText("Читаются независимый producer и сохранённые metadata; новых jobs нет…"
            + (" Прежний ответ исторический до подтверждения нового." if self.view else ""))
        self.diagnostics.clear()
        self._controls()
        reader, original, parent = self.reader, self.original, self.parent_status
        cap, previous = self.capacity_value, self.last_result
        def current():
            return not self.closed and self.active == token and self._eligible() and self._token() == token
        self.bindingInvalidated.emit()
        if not current():
            return
        self.calls.submit_latest(token, lambda:reader.read(original=original, parent=parent,
            max_output_bytes=cap, previous=previous, guard=current))

    def _accepts(self, token):
        if self.closed or self.active != token:
            return False
        if (not self._eligible() or self._token() != token
                or self.capacity.value() != self.capacity_value):
            self._historical("Поздний ответ не принят: выбор, предел или контекст изменился.")
            return False
        return True


    def _fill_current(self, widget, rows, current):
        # Qt signals may synchronously replace the receipt during each mutation.
        if not current():
            return False
        widget.setRowCount(len(rows))
        if not current():
            return False
        for r, values in enumerate(rows):
            for c, text in enumerate(values):
                if not current():
                    return False
                item = QTableWidgetItem(str(text))
                item.setToolTip(str(text))
                widget.setItem(r,c,item)
                if not current():
                    return False
        widget.resizeColumnsToContents()
        if not current():
            return False
        for c in range(widget.columnCount()):
            widget.setColumnWidth(c,min(widget.columnWidth(c),600))
            if not current():
                return False
        widget.resizeRowsToContents()
        return current()

    def _done(self, token, result):
        if not self._accepts(token):
            return
        self.active, self.busy, self.last_result = None, False, result
        self._result_token = None
        view = result.presentation
        self.view = view
        self.phase = "RECORDED_METADATA"
        def current():
            return (self.serial == token[0] and self._token() == token and not self.closed
                and self._eligible() and self.last_result is result and self.view is view
                and self.phase == "RECORDED_METADATA")
        self.state_label.setText(view.view.to_dict()["environment_kind"]
            + " · Сохранённые metadata проверены. Array freshness NOT_REVALIDATED; "
            "покрытие стека и научная квалификация не подтверждены.")
        if (not self._fill_current(self.table,view.rows(),current)
                or not self._fill_current(self.members,view.member_rows(),current)):
            return
        self.full_json.clear()
        if not current():
            return
        self._controls()
        if not current():
            return
        self._result_token = token
        self.resultReady.emit(result, token)

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active, self.busy, self.last_result = None, False, None
        self._result_token = None
        error = failure(error)
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if error.status == 413 else "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Полный ответ не поместился; лимит не расширен."
            if self.phase == "WHOLE_RESPONSE_TOO_LARGE" else
            "Metadata не подтверждены; это не пустая коллекция или нулевое покрытие.")
        if self.view is not None:
            self.state_label.setText(self.state_label.text() + " Показан прежний исторический ответ.")
        v = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(v.heading + "\n" + v.details)
        self._controls()
        self.bindingInvalidated.emit()

    def show_full(self):
        if self.view is not None:
            self.full_json.setPlainText(self.view.view.data_json)

    def find_next(self):
        if self.view is not None and self.search.text():
            if not self.full_json.toPlainText():
                self.show_full()
            self.full_json.find(self.search.text())

    def closeEvent(self, event):
        self.closed = True
        self._cancel()
        self._controls()
        super().closeEvent(event)
