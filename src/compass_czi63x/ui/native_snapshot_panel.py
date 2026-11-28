"""Explicit COMMITTED RAW_NATIVE header view; no pixels, source IO or queue action."""
from pathlib import Path
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QPlainTextEdit, QPushButton,
                               QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table, fill
from .platform_panel import label
from .native_snapshot_presentation import NativeSnapshotHeaderReader, endpoint

MAX_VIEWER_OUTPUT_BYTES = 2093056


class NativeSnapshotHeaderPanel(QWidget):
    def __init__(self, client, *, namespace_id=None, fingerprint=None, profile_root=None,
                 history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.history = history
        self.reader = None if profile_root is None else NativeSnapshotHeaderReader(client, Path(profile_root))
        self.parent_status = self.view = self.last_result = self.active = self.parent_context = None
        self.serial = self.navigation_revision = 0
        self.current = self.busy = self.closed = False
        self.phase = "NOT_SELECTED"
        self.explicit_capacities = (0, 0)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("RAW_NATIVE артефакт ещё не выбран.")
        layout.addWidget(self.state_label)
        layout.addWidget(label(
            "Читаются сохранённые заголовок и provenance. Массив не передаётся. "
            "Native оси и byte order сохраняются буквально; физическая геометрия, "
            "channel role и обработка исходника этим чтением не квалифицируются."))
        self.parent_label = label("Выберите сохранённый RAW_NATIVE артефакт в хранилище.")
        layout.addWidget(self.parent_label)
        self.capacity_profile = QComboBox()
        self.capacity_profile.addItem("Пределы ответа не предоставлены", None)
        self.capacity_profile.addItem("Выбрать явно: native-snapshot-header-viewer-v1, по 65536 байт", 65536)
        self.capacity_profile.currentIndexChanged.connect(self._profile_changed)
        layout.addWidget(self.capacity_profile)
        bar = QHBoxLayout()
        self.producer_capacity = QSpinBox()
        self.capacity = QSpinBox()
        for caption, box in (("Исходная задача, байт", self.producer_capacity),
                             ("Полный заголовок, байт", self.capacity)):
            bar.addWidget(label(caption))
            box.setRange(0, MAX_VIEWER_OUTPUT_BYTES)
            box.setSpecialValueText("Не предоставлено")
            box.valueChanged.connect(self._capacity_changed)
            bar.addWidget(box)
        layout.addLayout(bar)
        self.read_button = QPushButton("Прочитать сохранённый RAW_NATIVE заголовок")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        self.table = table(["Сведения", "Сохранённое значение"])
        self.tabs.addTab(self.table, "Native заголовок")
        self.original_json = QPlainTextEdit()
        self.original_json.setReadOnly(True)
        self.tabs.addTab(self.original_json, "Исходная задача — сохранённая")
        raw_page = QWidget()
        raw_layout = QVBoxLayout(raw_page)
        self.full_button = QPushButton("Показать полный ответ без нового запроса")
        self.full_button.clicked.connect(self.show_full)
        raw_layout.addWidget(self.full_button)
        self.full_json = QPlainTextEdit()
        self.full_json.setReadOnly(True)
        raw_layout.addWidget(self.full_json)
        self.tabs.addTab(raw_page, "Полный ответ")
        layout.addWidget(self.tabs, 1)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(90)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _parent_key(self):
        return None if self.parent_status is None else hash_value(self.parent_status.to_dict())

    def _context(self):
        return (endpoint(self.client), self.client.snapshot_cache_info()["generation"],
                None if self.history is None else self.history.revision)

    def _eligible(self):
        p = None if self.parent_status is None else self.parent_status.to_dict()
        return bool(not self.closed and self.current and self.reader is not None
            and self.namespace_id is not None and self.fingerprint is not None and p
            and self.parent_context == self._context()
            and p["state"] == "COMMITTED" and p["descriptor"] is not None
            and p["spec"]["metadata"]["role"] == "RAW_NATIVE"
            and p["spec"]["metadata"]["format"] == "raw-native-plane-snapshot/1"
            and (self.history is None or self.history.current.screen_id == "S15"))

    def _controls(self):
        self.read_button.setEnabled(self._eligible() and not self.busy
            and self.producer_capacity.value() > 0 and self.capacity.value() > 0)
        self.full_button.setEnabled(self.view is not None)

    def _cancel(self):
        self.serial += 1
        self.active, self.busy = None, False
        self.calls.discard_pending_reads()

    def _historical(self, reason):
        self._cancel()
        self.last_result = None
        self.phase = "HISTORICAL_CONTEXT" if self.view else "NOT_REQUESTED"
        self.state_label.setText(reason + (" Показан прежний исторический ответ." if self.view else ""))
        self._controls()

    def begin_parent(self, artifact_id):
        self.parent_status, self.current, self.parent_context = None, False, None
        self._historical("Выбор или состояние артефакта проверяется заново.")
        self.parent_label.setText("Состояние выбранного артефакта не подтверждено.")

    def bind_parent(self, status, *, current):
        old = self._parent_key()
        self.parent_status = ArtifactStorageStatus.from_dict(status.to_dict()) if isinstance(status, ArtifactStorageStatus) else None
        selected = None if self.parent_status is None else self.parent_status.to_dict()
        self.current = bool(current and self.reader is not None and self.namespace_id is not None
            and self.fingerprint is not None and selected and selected["state"] == "COMMITTED"
            and selected["spec"]["metadata"]["role"] == "RAW_NATIVE"
            and selected["spec"]["metadata"]["format"] == "raw-native-plane-snapshot/1")
        self.parent_context = self._context() if self.current else None
        if old != self._parent_key():
            self._cancel()
            self.view = self.last_result = None
            self.table.setRowCount(0)
            self.full_json.clear()
            self.original_json.clear()
            self.diagnostics.clear()
            self.phase = "NOT_REQUESTED"
            self.state_label.setText("Артефакт выбран; заголовок ещё не запрошен.")
        elif not self.current:
            self._historical("Текущий выбор артефакта не подтверждён.")
        p = None if self.parent_status is None else self.parent_status.to_dict()
        if p is not None:
            self.parent_label.setText(p["spec"]["metadata"]["environment_kind"] + " · "
                + p["spec"]["metadata"]["id"] + " · " + p["state"]
                + "\nManifest SHA256: " + str(p["manifest_sha256"]))
        else:
            self.parent_label.setText("Выберите сохранённый RAW_NATIVE артефакт в хранилище.")
        self._controls()

    def navigation_changed(self):
        self.navigation_revision += 1
        self.current = False
        self.parent_context = None
        self._historical("Навигация изменилась; явно выберите актуальный артефакт.")

    def _profile_changed(self, *_):
        value = self.capacity_profile.currentData() or 0
        self.producer_capacity.setValue(value)
        self.capacity.setValue(value)

    def _capacity_changed(self, *_):
        # Mirror Qt controls on their own thread; queued workers read only Python facts.
        self.explicit_capacities = (self.producer_capacity.value(), self.capacity.value())
        self._historical("Явные пределы изменены; новое чтение выбирается отдельно.")

    def _token(self):
        return (self.serial, self._parent_key(), self.navigation_revision,
            None if self.history is None else self.history.revision,
            self.client.snapshot_cache_info()["generation"], endpoint(self.client),
            *self.explicit_capacities)

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        token = self._token()
        parent = self.parent_status
        capacity, producer_capacity, previous = self.capacity.value(), self.producer_capacity.value(), self.last_result
        project_id = None if self.history is None else self.history.current.project_id
        self.active, self.busy, self.phase = token, True, "READING_HEADER"
        self.state_label.setText("Читаются сохранённая исходная задача и заголовок; новые задачи не создаются…")
        self.diagnostics.clear()
        self._controls()
        reader, namespace_id, fingerprint = self.reader, self.namespace_id, self.fingerprint
        def consume():
            # Immutable queued token; every live fact below is pure Python, never a Qt widget read.
            if (self.closed or not self.current or self.active != token or self._token() != token
                    or self.parent_context != self._context()
                    or self.namespace_id != namespace_id or self.fingerprint != fingerprint):
                from .foundation_client import ClientError
                raise ClientError("UI_NATIVE_SNAPSHOT_QUEUED_SELECTION_STALE",
                    "Выбор или контекст изменился до начала чтения; повторно выберите артефакт.")
            return reader.read(parent=parent, namespace_id=namespace_id, fingerprint=fingerprint,
                max_producer_output_bytes=producer_capacity, max_output_bytes=capacity,
                project_id=project_id, previous=previous)
        self.calls.submit_latest(token, consume)

    def _accepts(self, token):
        if token != self.active:
            return False
        if not self._eligible() or token != self._token():
            self._historical("Выбор, пределы или подключение изменились; поздний ответ не принят.")
            return False
        return True

    def _done(self, token, result):
        if not self._accepts(token):
            return
        self.active, self.busy = None, False
        self.last_result, self.view = result, result.presentation
        self.phase = "RECORDED_HEADER"
        d = self.view.view.to_dict()
        self.state_label.setText(d["environment_kind"] + " · Сохранённый RAW_NATIVE заголовок. "
            "Файлы проверены сервером при чтении; массив клиенту не передан.")
        fill(self.table, self.view.rows())
        self.original_json.setPlainText(self.view.attempt.job.data_json)
        self.full_json.clear()
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active, self.busy, self.last_result = None, False, None
        too_large = getattr(error, "status", None) == 413 or getattr(error, "code", None) == "UI_RESPONSE_TOO_LARGE"
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if too_large else ("HISTORICAL_ERROR" if self.view else "ERROR")
        self.state_label.setText(("Полный ответ не помещается в явный предел; автоматического расширения нет. " if too_large else
            "Чтение не подтверждено; оригиналы не перепривязаны. ")
            + ("Показан прежний исторический ответ." if self.view else "Это не пустой массив или пустой CZI."))
        error_view = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(error_view.heading + "\n" + error_view.details)
        self._controls()

    def show_full(self):
        if self.view is not None:
            self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self, event):
        self.closed = True
        self._cancel()
        self._controls()
        super().closeEvent(event)
