"""S08 registered context and training-run availability; no TRAIN/checkpoint/model state is fabricated."""
from pathlib import Path
from urllib.parse import quote
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .platform_panel import label
from .source_inventory import SourceInventoryView
from .training_method import TrainingMethod


class TrainingPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self._closed = False
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S08"))
        self.profile_reader = SourceProfileHTTPReader(
            client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.active = None
        self.busy = False
        self.scope_project = None
        self.projects = self.inventory = self.method = None
        self.phase = "NOT_LOADED"
        layout = QVBoxLayout(self)
        layout.addWidget(label("S08. Дообучение — TRAIN-only"))
        self.state_label = label("Контекст ещё не загружен.")
        self.environment_label = label("Namespace ещё не подтверждён.")
        self.source_label = label()
        for item in (self.state_label, self.environment_label, self.source_label):
            layout.addWidget(item)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Локальный проект — одно biological n", self.project_combo)
        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Installed training rule / frozen TRAIN GT / model refs не предоставлены", None)
        self.profile_combo.setEnabled(False)
        form.addRow("Научное правило", self.profile_combo)
        self.resource_combo = QComboBox()
        self.resource_combo.addItem("Qualified compatible resource profile не предоставлен", None)
        self.resource_combo.setEnabled(False)
        form.addRow("Технический runtime/resource profile", self.resource_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст")
        self.refresh_button.clicked.connect(self.refresh)
        self.annotation_button = QPushButton("Нерешённые TRAIN задачи в S07")
        self.annotation_button.clicked.connect(lambda: self._navigate("S07"))
        self.models_button = QPushButton("Открыть модели в S09")
        self.models_button.clicked.connect(lambda: self._navigate("S09"))
        self.jobs_button = QPushButton("Управление реальными задачами в S10")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        for button in (self.refresh_button, self.annotation_button, self.models_button, self.jobs_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        data_page = QWidget()
        data_layout = QVBoxLayout(data_page)
        self.scope_label = label()
        data_layout.addWidget(self.scope_label)
        data_layout.addWidget(label(
            "Actual registered TRAIN source IDs, frozen GT/input/model refs, valid/unknown tile ledger, "
            "source/orientation coverage, M/K/cadence, dose and target availability: NOT_PROVIDED. "
            "Selectors и source groups не назначаются TRAIN автоматически; CHECK не предлагается как validation folder."))
        self.scope_details = QPlainTextEdit()
        self.scope_details.setReadOnly(True)
        data_layout.addWidget(self.scope_details)
        self.tabs.addTab(data_page, "Входной TRAIN / availability")
        method_page = QWidget()
        method_layout = QVBoxLayout(method_page)
        method_layout.addWidget(label("DOCUMENT_ONLY — определения фаз P08, не фактические inner/final стадии."))
        self.phases = QTableWidget(0, 2)
        self.phases.setHorizontalHeaderLabels(["Фаза правила", "Actual run / metrics / checkpoint"])
        self.phases.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.phases.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.phases.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.phases.itemSelectionChanged.connect(self._phase_selected)
        method_layout.addWidget(self.phases)
        self.phase_details = QPlainTextEdit()
        self.phase_details.setReadOnly(True)
        method_layout.addWidget(self.phase_details)
        self.tabs.addTab(method_page, "Inner / final — DOCUMENT_ONLY")
        rules_page = QWidget()
        rules_layout = QVBoxLayout(rules_page)
        self.rules = QPlainTextEdit()
        self.rules.setReadOnly(True)
        rules_layout.addWidget(self.rules)
        self.tabs.addTab(rules_page, "TRAIN firewall / dose")
        gate_page = QWidget()
        gate_layout = QVBoxLayout(gate_page)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        self.recovery = QPlainTextEdit()
        self.recovery.setReadOnly(True)
        gate_layout.addWidget(self.questions)
        gate_layout.addWidget(self.recovery)
        self.tabs.addTab(gate_page, "Gates / checkpoint / resume")
        run_page = QWidget()
        run_layout = QVBoxLayout(run_page)
        row = QHBoxLayout()
        self.run_id = QLineEdit()
        self.run_id.setMaxLength(256)
        self.run_id.setPlaceholderText("Известный immutable training run ID")
        self.run_id.textChanged.connect(self._controls)
        self.read_run_button = QPushButton("Прочитать run / validation / checkpoints")
        self.read_run_button.clicked.connect(self.read_run)
        row.addWidget(self.run_id)
        row.addWidget(self.read_run_button)
        run_layout.addLayout(row)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        run_layout.addWidget(self.result_details)
        self.tabs.addTab(run_page, "Training API")
        self.documents = []
        for name in ("P08", "P09", "P14"):
            document = QPlainTextEdit()
            document.setReadOnly(True)
            self.documents.append(document)
            self.tabs.addTab(document, name + " — DOCUMENT_ONLY")
        self.actions = {}
        row = QHBoxLayout()
        for key, title in (
            ("plan", "Подготовить план обучения"), ("run", "Запустить"), ("pause", "Пауза"),
            ("resume", "Продолжить"), ("cancel", "Отменить"), ("restart", "Новый запуск"),
            ("export", "Экспорт диагностики"),
        ):
            button = QPushButton(title)
            button.setToolTip(
                "TRAINING_ADAPTER_NOT_CONNECTED: нет typed training plan/run, frozen TRAIN/model/runtime refs "
                "и подтверждённой capability. Intent controls доступны в S10 только по реальной job.")
            button.setEnabled(False)
            self.actions[key] = button
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(label(
            "NO_INNER_GAIN — отсутствие финального FT checkpoint, не успех с base weights. "
            "Cycle / optimizer updates / supervised exposure не являются stock epochs. "
            "Изменения GT/input/runtime делают прежний run историческим; weights-only не подтверждает resume."))
        self._controls()

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        for button in (self.annotation_button, self.models_button):
            button.setEnabled(self.inventory is not None and not self.busy)
        self.jobs_button.setEnabled(not self.busy)
        self.read_run_button.setEnabled(not self.busy and bool(self.run_id.text().strip()))
        for button in self.actions.values():
            button.setEnabled(False)

    def refresh(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.inventory = None
            self.scope_details.clear()
            self.result_details.clear()
            self.scope_label.setText("Scope нового проекта ещё не подтверждён.")
            self.environment_label.setText("Namespace нового проекта ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("training-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение исходного контекста и закреплённых P08/P09/P14…")
        self._controls()
        self.calls.submit(token, lambda: self._read_context(project))

    def _read_context(self, project):
        projects = self.client.snapshot("/v1/projects", force=True)
        if projects.resource_id != "projects":
            raise ClientError("UI_TRAINING_CONTEXT_MISMATCH", "Неверный project collection.")
        method = TrainingMethod.from_profile(self.profile_reader())
        inventory = None
        if project in {row["id"] for row in projects.data["items"]}:
            source = self.client.snapshot("/v1/projects/" + quote(project, safe="") + "/sources", force=True)
            if source.revision != projects.revision:
                raise ClientError("UI_SNAPSHOT_CONFLICT", "Реестр изменился; обновите контекст.")
            inventory = SourceInventoryView.parse(source, project_id=project,
                                                  environment_kind=projects.environment_kind)
        return projects, inventory, method

    def _project_changed(self, *_):
        if self._closed:
            return
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S08", project_id=project))
        self.refresh()

    def _done(self, token, result):
        if self._closed:
            return
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "context":
            self.projects, self.inventory, self.method = result
            self.project_combo.blockSignals(True)
            self.project_combo.clear()
            self.project_combo.addItem("Выберите зарегистрированный проект", None)
            for project in self.projects.data["items"]:
                self.project_combo.addItem(project["title"] + " [" + project["id"] + "]", project["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.phase = "BLOCKED_TRAINING_ADAPTER"
            self.state_label.setText("Source context доступен; training plan/run adapter не подключён.")
            self.environment_label.setText(
                "SYNTHETIC — тестовые декларации, не TRAIN/GT/model/training results. Метод — DOCUMENT_ONLY."
                if self.projects.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + self.projects.environment_kind + "; метод — DOCUMENT_ONLY.")
            self.source_label.setText("\n".join(
                f"{name} v{rev}: {status}; SHA256: {sha}" for name, rev, status, sha in self.method.sources))
            self.rules.setPlainText(self.method.rules)
            self.recovery.setPlainText(self.method.recovery)
            self.questions.setPlainText(self.method.questions)
            self.phases.setRowCount(len(self.method.phases))
            for row, (identifier, _) in enumerate(self.method.phases):
                self.phases.setItem(row, 0, QTableWidgetItem(identifier))
                self.phases.setItem(row, 1, QTableWidgetItem("NOT_PROVIDED"))
            self.phases.resizeColumnsToContents()
            self.phase_details.setPlainText("Выберите определение фазы. Actual metrics/run/checkpoint: NOT_PROVIDED.")
            for widget, document in zip(self.documents, self.method.documents):
                widget.setPlainText(document)
            if self.inventory is None:
                self.scope_label.setText("Проект не выбран или отсутствует; source scope не установлен.")
                self.scope_details.clear()
            else:
                data = self.inventory.snapshot.data
                self.scope_label.setText(
                    f"Registration: {data['registration_status']}; expected scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. Registered TRAIN/GT: NOT_PROVIDED.")
                self.scope_details.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText("Ошибка read-only запроса; training state не подтверждён."
                                     if read_error else "Training adapter не подключён; run/metrics/checkpoints не получены.")
        self._controls()

    def _failed(self, token, error):
        if self._closed:
            return
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        if token[0] == "context":
            self.inventory = None
            self.scope_details.clear()
            self.scope_label.setText("Текущий source context не подтверждён.")
            self.environment_label.setText("Namespace после ошибки не подтверждён.")
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.result_details.setPlainText(view.details)
        self._controls()

    def _phase_selected(self):
        if self._closed:
            return
        row = self.phases.currentRow()
        if self.method is not None and 0 <= row < len(self.method.phases):
            self.phase_details.setPlainText(
                "DOCUMENT_ONLY — определение фазы, не текущие fold metrics или выбранная доза.\n"
                + json.dumps(json.loads(self.method.phases[row][1]), ensure_ascii=False, indent=2))

    def read_run(self):
        if self._closed:
            return
        identity = self.run_id.text().strip()
        if self.busy or not identity:
            return
        self.serial += 1
        token = ("training-read", self.serial, self.history.begin_request("training-read"),
                 self.history.current.project_id)
        root = "/v1/training-runs/" + quote(identity, safe="")
        def read():
            messages, read_error = [], False
            for path in (root, root + "/validation-events", root + "/checkpoints"):
                try:
                    self.client.snapshot(path, force=True)
                except ClientError as error:
                    view = ErrorPresentation.from_error(error)
                    read_error = read_error or error.status != 501
                    messages.append(path + "\n" + view.heading + "\n" + view.details)
                else:
                    messages.append(path + "\nUI_TRAINING_ADAPTER_NOT_CONNECTED: ответ получен, "
                                    "но typed run/metrics/checkpoint adapter не подключён.")
            return "\n\n".join(messages), read_error
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка training API…")
        self._controls()
        self.calls.submit(token, read)

    def _navigate(self, screen_id):
        if self._closed:
            return
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen_id))

    def closeEvent(self, event):
        # Fence only this retired view; admitted bounded reads still drain.
        self._closed = True
        self.active = None
        self.setEnabled(False)
        super().closeEvent(event)
