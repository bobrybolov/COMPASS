"""S05 actual source context and documentary linear recipe, without preparation execution."""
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
from .preparation_method import PreparationMethod
from .source_inventory import SourceInventoryView


class PreparationPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S05"))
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
        layout.addWidget(label("S05. Автоматическая подготовка изображений"))
        self.state_label = label("Контекст ещё не загружен.")
        self.environment_label = label("Namespace ещё не подтверждён.")
        self.source_label = label()
        for item in (self.state_label, self.environment_label, self.source_label):
            layout.addWidget(item)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект — одно biological n", self.project_combo)
        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Installed preparation profile / kernel / runtime receipts не предоставлены", None)
        self.profile_combo.setEnabled(False)
        form.addRow("Профиль исполнения", self.profile_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст")
        self.refresh_button.clicked.connect(self.refresh)
        self.run_button = QPushButton("Подготовить все ожидаемые сцены")
        self.run_button.setToolTip(
            "PREPARATION_ADAPTER_NOT_CONNECTED: нужны accepted window/geometry, installed kernels и plan capability.")
        self.images_button = QPushButton("Открыть готовые изображения")
        self.images_button.setToolTip(
            "Нет committed preparation generation / ArtifactDescriptor / binary transport.")
        self.jobs_button = QPushButton("Управление задачами в S10")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        self.split_button = QPushButton("Перейти к выборке")
        self.split_button.clicked.connect(lambda: self._navigate("S06"))
        for button in (self.refresh_button, self.run_button, self.images_button,
                       self.jobs_button, self.split_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        scope = QWidget()
        scope_layout = QVBoxLayout(scope)
        self.scope_label = label()
        scope_layout.addWidget(self.scope_label)
        self.scope_details = QPlainTextEdit()
        self.scope_details.setReadOnly(True)
        scope_layout.addWidget(self.scope_details)
        nav = QHBoxLayout()
        self.sources_button = QPushButton("Исходники / metadata в S02")
        self.sources_button.clicked.connect(lambda: self._navigate("S02"))
        self.window_button = QPushButton("Окно и геометрия в S04")
        self.window_button.clicked.connect(lambda: self._navigate("S04"))
        nav.addWidget(self.sources_button)
        nav.addWidget(self.window_button)
        scope_layout.addLayout(nav)
        self.tabs.addTab(scope, "Зарегистрированный scope")
        stages_page = QWidget()
        stage_layout = QVBoxLayout(stages_page)
        stage_layout.addWidget(label(
            "DOCUMENT_ONLY: установленный порядок определения P05, не десять выполненных этапов. "
            "Frontend не рассчитывает scalar parameters и не выбирает метод по картинке."))
        self.stages = QTableWidget(0, 4)
        self.stages.setHorizontalHeaderLabels(
            ["Порядок", "Stage ID", "Определение этапа", "Actual receipt / parameters"])
        self.stages.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stages.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.stages.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.stages.itemSelectionChanged.connect(self._stage_selected)
        stage_layout.addWidget(self.stages)
        self.stage_details = QPlainTextEdit()
        self.stage_details.setReadOnly(True)
        stage_layout.addWidget(self.stage_details)
        self.tabs.addTab(stages_page, "Порядок и причины — DOCUMENT_ONLY")
        roles_page = QWidget()
        role_layout = QVBoxLayout(roles_page)
        self.roles = QPlainTextEdit()
        self.roles.setReadOnly(True)
        role_layout.addWidget(self.roles)
        self.rules = QPlainTextEdit()
        self.rules.setReadOnly(True)
        role_layout.addWidget(self.rules)
        self.tabs.addTab(roles_page, "Raw / W / V и lineage")
        result = QWidget()
        result_layout = QVBoxLayout(result)
        result_layout.addWidget(label(
            "Actual scene×target queue, stage progress, identity reasons, scalar/reference/kernel/runtime hashes, "
            "coverage/denominator и W/V outputs не предоставлены. Missing не равен нулю, identity или valid-empty."))
        row = QHBoxLayout()
        self.generation_input = QLineEdit()
        self.generation_input.setMaxLength(256)
        self.generation_input.setPlaceholderText("Известный immutable preparation generation ID")
        self.generation_input.textChanged.connect(self._controls)
        self.read_generation_button = QPushButton("Прочитать поколение")
        self.read_generation_button.clicked.connect(self.read_generation)
        row.addWidget(self.generation_input)
        row.addWidget(self.read_generation_button)
        result_layout.addLayout(row)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        result_layout.addWidget(self.result_details)
        self.tabs.addTab(result, "Поколение / доступность API")
        self.xy_document = QPlainTextEdit()
        self.xy_document.setReadOnly(True)
        self.tabs.addTab(self.xy_document, "P04 — DOCUMENT_ONLY")
        self.preparation_document = QPlainTextEdit()
        self.preparation_document.setReadOnly(True)
        self.tabs.addTab(self.preparation_document, "P05 — DOCUMENT_ONLY")
        layout.addWidget(label(
            "Подготовка автоматическая, без ручного approval, mask-array I/O, PSF или второго XY512. "
            "Pause/resume/cancel доступны по реальной job/capability в S10; здесь job не выдумывается. "
            "V — display, W — model input, native raw — измерения. Научная готовность не подтверждена."))
        self._controls()

    def _controls(self):
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.run_button.setEnabled(False)
        self.images_button.setEnabled(False)
        self.jobs_button.setEnabled(not self.busy)
        for button in (self.sources_button, self.window_button, self.split_button):
            button.setEnabled(self.inventory is not None and not self.busy)
        self.read_generation_button.setEnabled(not self.busy and bool(self.generation_input.text().strip()))

    def refresh(self):
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.inventory = None
            self.scope_details.clear()
            self.result_details.clear()
            self.scope_label.setText("Ожидаемый scope нового проекта ещё не подтверждён.")
            self.environment_label.setText("Namespace нового проекта ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("preparation-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение зарегистрированного scope и закреплённых P04/P05…")
        self._controls()
        self.calls.submit(token, lambda: self._read_context(project))

    def _read_context(self, project):
        projects = self.client.snapshot("/v1/projects", force=True)
        if projects.resource_id != "projects":
            raise ClientError("UI_PREPARATION_CONTEXT_MISMATCH", "Неверный project collection.")
        method = PreparationMethod.from_profile(self.profile_reader())
        inventory = None
        if project in {row["id"] for row in projects.data["items"]}:
            source = self.client.snapshot("/v1/projects/" + quote(project, safe="") + "/sources", force=True)
            if source.revision != projects.revision:
                raise ClientError("UI_SNAPSHOT_CONFLICT", "Реестр изменился; обновите контекст.")
            inventory = SourceInventoryView.parse(source, project_id=project,
                                                  environment_kind=projects.environment_kind)
        return projects, inventory, method

    def _project_changed(self, *_):
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S05", project_id=project))
        self.refresh()

    def _done(self, token, result):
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
            self.phase = "BLOCKED_PREPARATION_ADAPTER"
            self.state_label.setText("Контекст доступен; preparation plan/generation adapter не подключён.")
            self.environment_label.setText(
                "SYNTHETIC — тестовые декларации, не подготовленные изображения. P04/P05 — DOCUMENT_ONLY."
                if self.projects.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + self.projects.environment_kind + "; P04/P05 — DOCUMENT_ONLY.")
            self.source_label.setText("\n".join(
                f"{source} v{revision}: {status}; SHA256: {sha}" for source, revision, status, sha in self.method.sources))
            self.roles.setPlainText(self.method.roles)
            self.rules.setPlainText(self.method.rules)
            self.xy_document.setPlainText(self.method.xy_document)
            self.preparation_document.setPlainText(self.method.preparation_document)
            self.stages.setRowCount(len(self.method.stages))
            for row, (order, identifier, title, _) in enumerate(self.method.stages):
                for column, value in enumerate((str(order), identifier, title, "NOT_PROVIDED")):
                    self.stages.setItem(row, column, QTableWidgetItem(value))
            self.stages.resizeColumnsToContents()
            self.stage_details.setPlainText("Выберите определение этапа. Actual stage receipt: NOT_PROVIDED.")
            if self.inventory is None:
                self.scope_label.setText("Проект не выбран или отсутствует; expected scope не установлен.")
                self.scope_details.clear()
            else:
                data = self.inventory.snapshot.data
                self.scope_label.setText(
                    f"Registration: {data['registration_status']}; expected scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. "
                    "Декларации не подтверждают accepted window, geometry или native raw.")
                self.scope_details.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText("Ошибка read-only запроса; поколение не подтверждено."
                                     if read_error else "Preparation generation adapter не подключён; outputs не получены.")
        self._controls()

    def _failed(self, token, error):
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

    def _stage_selected(self):
        row = self.stages.currentRow()
        if self.method is None or not 0 <= row < len(self.method.stages):
            return
        self.stage_details.setPlainText(
            "DOCUMENT_ONLY — определение, не actual identity reason/parameters/receipt.\n"
            + json.dumps(json.loads(self.method.stages[row][3]), ensure_ascii=False, indent=2))

    def read_generation(self):
        identity = self.generation_input.text().strip()
        if self.busy or not identity:
            return
        self.serial += 1
        token = ("generation", self.serial, self.history.begin_request("preparation-generation"),
                 self.history.current.project_id)
        path = "/v1/preparation-generations/" + quote(identity, safe="")
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return (path + "\nUI_PREPARATION_ADAPTER_NOT_CONNECTED: ответ получен, "
                    "но typed preparation generation adapter не подключён."), False
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка preparation generation…")
        self._controls()
        self.calls.submit(token, read)

    def _navigate(self, screen_id):
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen_id))
