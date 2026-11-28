"""Explicit native plane plan against a separately selected saved metadata report."""
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QPlainTextEdit, QPushButton,
                               QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical
from compass_czi63x.native_plane_recorded_support_api import MAX_RPC_OUTPUT_BYTES
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .job_attempts_panel import table, fill
from .native_plane_queue_presentation import NativePlanePreparationAttempt
from .native_report_presentation import NativeReportPresentation
from .platform_panel import label
from .recorded_support_presentation import (RecordedSupportPlaneChoice, RecordedSupportReader, checked_plane, endpoint)


class RecordedNativeSupportPanel(QWidget):
    planeFormRequested = Signal()

    def __init__(self, client, *, namespace_id=None, fingerprint=None, profile_root=None,
                 history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.history = history
        self.reader = None if profile_root is None else RecordedSupportReader(client, Path(profile_root))
        self.choice = self.metadata_report = self.metadata_parent = self.view = self.last_result = None
        self.choice_history = self.active = None
        self.serial = self.navigation_revision = 0
        self.current = self.busy = self.closed = False
        self.phase = "INPUTS_NOT_SELECTED"
        self.explicit_capacity = 0
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Явный план плоскости и сохранённый metadata-отчёт ещё не выбраны.")
        layout.addWidget(self.state_label)
        layout.addWidget(label(
            "Сопоставление только с записанным native header. Совпадение не подтверждает текущие CZI bytes, "
            "пиксельное покрытие, физическую геометрию или допуск worker. Чтение CZI не запускается."))
        self.plane_label = label("План не выбран. Откройте его из подготовленного черновика native-плоскости.")
        self.metadata_label = label("Выберите metadata-артефакт в хранилище и явно прочитайте сохранённый отчёт.")
        layout.addWidget(self.plane_label)
        layout.addWidget(self.metadata_label)
        self.form_button = QPushButton("Вернуться к форме native-плоскости")
        self.form_button.clicked.connect(self.planeFormRequested)
        layout.addWidget(self.form_button)
        bar = QHBoxLayout()
        self.capacity_profile = QComboBox()
        self.capacity_profile.addItem("Предел ответа не предоставлен", None)
        self.capacity_profile.addItem("Выбрать явно: recorded-support-viewer-v1, 65536 байт", 65536)
        self.capacity_profile.currentIndexChanged.connect(self._profile_changed)
        bar.addWidget(self.capacity_profile, 1)
        bar.addWidget(label("Полный ответ, байт"))
        self.capacity = QSpinBox()
        self.capacity.setRange(0, MAX_RPC_OUTPUT_BYTES)
        self.capacity.setSpecialValueText("Не предоставлено")
        self.capacity.valueChanged.connect(self._capacity_changed)
        bar.addWidget(self.capacity)
        layout.addLayout(bar)
        self.read_button = QPushButton("Сопоставить явный план с сохранённым metadata header")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        self.table = table(["Сведения", "Записанное значение"])
        self.tabs.addTab(self.table, "Поддержка по заголовку")
        self.original_json = QPlainTextEdit()
        self.original_json.setReadOnly(True)
        self.tabs.addTab(self.original_json, "Явный исходный план")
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
        self.diagnostics.setMaximumHeight(100)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _report_key(self):
        if self.metadata_report is None or self.metadata_parent is None:
            return None
        data = self.metadata_report.report.to_dict()
        return data["artifact_id"], data["manifest_sha256"], data["payload_sha256"], hash_value(self.metadata_parent.to_dict())

    def _plane_current(self):
        return bool(self.choice is not None and self.choice.endpoint == endpoint(self.client)
            and self.choice.cache_generation == self.client.snapshot_cache_info()["generation"]
            and (self.history is None or (
                self.history.revision == self.choice_history and self.history.current.screen_id == "S15"
                and self.history.current.project_id == self.choice.plane.context.biological_project_id)))

    def _eligible(self):
        return bool(not self.closed and self.reader is not None and self.namespace_id is not None
            and self.fingerprint is not None and self.current and self._report_key() is not None
            and self._plane_current() and self.metadata_parent.to_dict()["state"] == "COMMITTED")

    def _controls(self):
        self.read_button.setEnabled(self._eligible() and not self.busy and self.capacity.value() > 0)
        self.full_button.setEnabled(self.view is not None)
        self.form_button.setEnabled(not self.closed and not self.busy)

    def _cancel(self):
        self.serial += 1
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()

    def _historical(self, reason):
        self._cancel()
        self.last_result = None
        self.phase = "HISTORICAL_CONTEXT" if self.view else "INPUTS_NOT_SELECTED"
        self.state_label.setText(reason + (" Сохранён прежний исторический ответ." if self.view else ""))
        self._controls()

    def invalidate_plane_choice(self):
        self.choice = self.choice_history = None
        self.plane_label.setText("Исходный план отозван. Явно откройте актуальный подготовленный черновик из формы.")
        self._historical("План или его контекст изменён; прежнее сопоставление не перенесено на новый план.")

    def navigation_changed(self):
        self.navigation_revision += 1
        self.invalidate_plane_choice()

    def set_plane_attempt(self, attempt):
        try:
            if not isinstance(attempt, NativePlanePreparationAttempt):
                raise ValueError("Typed independently prepared plane attempt required")
            attempt = checked_plane(attempt)
            c = attempt.context
            if (self.closed or c.profile.project_id != self.namespace_id
                    or c.profile.source_fingerprint != self.fingerprint
                    or (self.history is not None and (
                        self.history.current.screen_id != "S15"
                        or self.history.current.project_id != c.biological_project_id))):
                raise ValueError("Current explicit source/navigation differs")
            choice = RecordedSupportPlaneChoice.capture(attempt, self.client)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.state_label.setText("Исходный план не принят; подстановка из metadata-отчёта запрещена.")
            self.state_label.setToolTip(str(error))
            return False
        self._cancel()
        self.choice = choice
        self.choice_history = None if self.history is None else self.history.revision
        self.view = self.last_result = None
        self.table.setRowCount(0)
        self.full_json.clear()
        self.diagnostics.clear()
        data = choice.plane.plan.to_dict()
        self.original_json.setPlainText(choice.plane.plan.data_json)
        self.plane_label.setText(c.environment_kind + " · явный план: " + choice.plane.plan.plan_sha256
            + "\nФайл: " + c.source.to_dict()["relative_path"]
            + "; индексы: " + canonical(data["selector"])
            + "; поколение: " + data["execution_generation"])
        self.phase = "ORIGINAL_PLANE_SELECTED"
        self.state_label.setText("Исходный план сохранён. Выберите metadata-отчёт и предел ответа; запрос выполняется отдельно.")
        self._controls()
        return True

    def bind_report(self, report, parent, *, current):
        old = self._report_key()
        self.metadata_report = report if isinstance(report, NativeReportPresentation) else None
        self.metadata_parent = parent if isinstance(parent, ArtifactStorageStatus) else None
        was_current = self.current
        self.current = bool(current)
        if old != self._report_key():
            self._cancel()
            self.view = self.last_result = None
            self.table.setRowCount(0)
            self.full_json.clear()
            self.diagnostics.clear()
            self.phase = "NOT_REQUESTED"
            self.state_label.setText("Новый metadata-отчёт; сопоставление не выполнялось.")
        elif was_current and not self.current:
            self._historical("Привязка metadata-отчёта не подтверждена.")
        if self.metadata_report is not None:
            data = self.metadata_report.report.to_dict()
            self.metadata_label.setText(data["environment_kind"] + " · Сохранённый metadata-артефакт: " + data["artifact_id"]
                + "\nPayload SHA256: " + data["payload_sha256"])
        else:
            self.metadata_label.setText("Выберите metadata-артефакт в хранилище и явно прочитайте сохранённый отчёт.")
        self._controls()

    def _profile_changed(self, *_):
        self.capacity.setValue(self.capacity_profile.currentData() or 0)

    def _capacity_changed(self, *_):
        self.explicit_capacity = self.capacity.value()
        self._historical("Предел полного ответа изменён; новое чтение выбирается явно.")

    def _token(self):
        return (self.serial, self._report_key(), None if self.choice is None else self.choice.key,
                self.navigation_revision, None if self.history is None else self.history.revision,
                self.client.snapshot_cache_info()["generation"], endpoint(self.client), self.explicit_capacity)

    def read(self):
        if self.choice is not None and not self._plane_current():
            self.invalidate_plane_choice()
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        token = self._token()
        choice, report, parent = self.choice, self.metadata_report, self.metadata_parent
        capacity, previous = self.explicit_capacity, self.last_result
        self.active, self.busy, self.phase = token, True, "READING_SUPPORT"
        self.state_label.setText("Читаются сохранённые metadata, родитель и исходный JobSpec; raw CZI не открывается…")
        self.diagnostics.clear()
        self._controls()
        reader, client, history = self.reader, self.client, self.history
        namespace_id, fingerprint = self.namespace_id, self.fingerprint
        def consume():
            # All called predicates read only Python state, including the original plane choice.
            if (self.closed or not self.current or not self._eligible() or self.active != token
                    or self._token() != token or self.reader is not reader or self.client is not client
                    or self.history is not history or self.namespace_id != namespace_id or self.fingerprint != fingerprint):
                raise ClientError("UI_RECORDED_SUPPORT_QUEUED_SELECTION_STALE",
                    "План/отчёт или контекст изменился до начала сопоставления; запрос не отправлен.")
            return reader.read(choice=choice, metadata_report=report, metadata_parent=parent,
                max_output_bytes=capacity, previous=previous)
        self.calls.submit_latest(token, consume)

    def _accepts(self, token):
        if token != self.active:
            return False
        if not self._eligible() or token != self._token():
            self._historical("Контекст исходного плана или отчёта изменился; поздний ответ не принят.")
            return False
        return True

    def _done(self, token, result):
        if not self._accepts(token):
            return
        self.active, self.busy = None, False
        self.last_result, self.view = result, result.presentation
        self.phase = "RECORDED_SUPPORT"
        data = self.view.view.to_dict()
        self.state_label.setText(data["environment_kind"] + " · " + self.view.status_text(data["status"])
            + ". Это не допуск worker и не доказательство пиксельного покрытия.")
        fill(self.table, self.view.rows())
        self.full_json.clear()
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active, self.busy, self.last_result = None, False, None
        too_large = getattr(error, "status", None) == 413 or getattr(error, "code", None) == "UI_RESPONSE_TOO_LARGE"
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if too_large else ("HISTORICAL_ERROR" if self.view else "ERROR")
        self.state_label.setText(
            ("Полный ответ не помещается в явный предел. Автоматического изменения предела нет. " if too_large else
             "Сопоставление не подтверждено; оригиналы не перепривязаны. ")
            + ("Показан прежний исторический ответ." if self.view else "Это не пустая плоскость или пустой CZI."))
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
