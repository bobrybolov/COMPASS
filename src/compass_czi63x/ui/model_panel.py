"""S09 actual registry/source context and explicit model API availability.

Model/loading/release adapters remain closed until shared backend DTOs are connected.
"""
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QVBoxLayout, QWidget, QTabWidget,
)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .model_method import ModelMethod
from .route_draft_panel import RouteDraftPanel
from .platform_panel import label
from .runtime_panel import table, fill


class ModelPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S09"))
        self.profile_reader = SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.active = None
        self.busy = False
        self.phase = "NOT_LOADED"
        self.scope_project = None
        self.projects = self.method = None
        self.model_count = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("S09. Модели, версии и общий набор"))
        self.state_label = label("Каталог моделей ещё не запрошен.")
        self.environment_label = label("Namespace проекта не подтверждён.")
        self.source_label = label()
        for item in (self.state_label, self.environment_label, self.source_label):
            layout.addWidget(item)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Контекст проекта (одно biological n), не фильтр model ownership", self.project_combo)
        layout.addLayout(form)
        self.availability_label = label("Количество моделей / target coverage / current release: NOT_PROVIDED.")
        layout.addWidget(self.availability_label)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст и доступность каталога")
        self.refresh_button.clicked.connect(self.refresh)
        self.training_button = QPushButton("Контекст обучения в S08")
        self.training_button.clicked.connect(lambda: self._navigate("S08"))
        self.jobs_button = QPushButton("Реальные задачи в S10")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        for b in (self.refresh_button, self.training_button, self.jobs_button):
            bar.addWidget(b)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        role_page = QWidget()
        roles = QVBoxLayout(role_page)
        roles.addWidget(label(
            "DOCUMENT_ONLY — четыре вида ролей и три ожидаемых target AF488/AF647/DAPI, "
            "не список установленных моделей. Число actual models неизвестно, не 0."))
        self.roles = table(["Роль по источнику", "Определение / границы"])
        roles.addWidget(self.roles, 2)
        self.identity_rules = QPlainTextEdit()
        self.identity_rules.setReadOnly(True)
        roles.addWidget(self.identity_rules, 3)
        self.tabs.addTab(role_page, "Роли / точная identity")
        release_page = QWidget()
        release_layout = QVBoxLayout(release_page)
        self.common_rules = QPlainTextEdit()
        self.common_rules.setReadOnly(True)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        release_layout.addWidget(self.common_rules, 2)
        release_layout.addWidget(self.questions, 1)
        self.tabs.addTab(release_page, "Common / local / research gates")
        api_page = QWidget()
        api = QVBoxLayout(api_page)
        self.model_id = QLineEdit()
        self.model_id.setMaxLength(256)
        self.model_id.setPlaceholderText("Известный model ID — не путь к checkpoint")
        self.model_id.textChanged.connect(self._controls)
        self.read_model_button = QPushButton("Прочитать model / load receipts")
        self.read_model_button.clicked.connect(self.read_model)
        row = QHBoxLayout()
        row.addWidget(self.model_id)
        row.addWidget(self.read_model_button)
        api.addLayout(row)
        self.release_id = QLineEdit()
        self.release_id.setMaxLength(256)
        self.release_id.setPlaceholderText("Известный frozen model-set release ID")
        self.release_id.textChanged.connect(self._controls)
        self.read_release_button = QPushButton("Прочитать model-set release")
        self.read_release_button.clicked.connect(self.read_release)
        row = QHBoxLayout()
        row.addWidget(self.release_id)
        row.addWidget(self.read_release_button)
        api.addLayout(row)
        self.api_details = QPlainTextEdit()
        self.api_details.setReadOnly(True)
        api.addWidget(self.api_details)
        self.tabs.addTab(api_page, "Read-only model API")
        self.route_draft = RouteDraftPanel()
        self.tabs.addTab(self.route_draft, "Метод — DOCUMENT_ONLY черновик")
        self.documents = []
        for name in ("P08", "P09", "P14", "P12", "P19"):
            widget = QPlainTextEdit()
            widget.setReadOnly(True)
            self.documents.append(widget)
            self.tabs.addTab(widget, name + " — DOCUMENT_ONLY")
        row = QHBoxLayout()
        self.actions = {}
        for key, title in (("import", "Импортировать model pack"), ("verify", "Проверить установленные веса"),
                           ("release", "Создать common release"), ("apply", "Применить frozen набор")):
            b = QPushButton(title)
            b.setEnabled(False)
            b.setToolTip("MODEL_ADAPTER_NOT_CONNECTED: нет typed model/load/release и подтверждённого plan/capability.")
            self.actions[key] = b
            row.addWidget(b)
        layout.addLayout(row)
        layout.addWidget(label(
            "Успех model import не подтверждает фактическую загрузку тензоров. "
            "Exact path/file/tensor SHA, device/dtype/keys/shapes и совместимость приходят от backend. "
            "Нет automatic fallback, выбора donor по CHECK или замены null FT базовыми весами."))
        self._controls()

    def _controls(self):
        self.route_draft.set_busy(self.busy)
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.model_id.setEnabled(not self.busy)
        self.release_id.setEnabled(not self.busy)
        self.read_model_button.setEnabled(not self.busy and bool(self.model_id.text().strip()))
        self.read_release_button.setEnabled(not self.busy and bool(self.release_id.text().strip()))
        self.training_button.setEnabled(not self.busy and self.projects is not None)
        self.jobs_button.setEnabled(not self.busy)
        for b in self.actions.values():
            b.setEnabled(False)

    def _read_paths(self, paths):
        messages, failed = [], False
        for path in paths:
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                failed = failed or error.status != 501
                messages.append(path + "\n" + view.heading + "\n" + view.details)
            else:
                messages.append(path + "\nUI_MODEL_ADAPTER_NOT_CONNECTED: ответ получен; "
                                "typed model/load/release adapter не подключён. Identity/load/model count не подтверждены.")
        return "\n\n".join(messages), failed

    def refresh(self):
        project = self.history.current.project_id
        if project != self.scope_project:
            self.route_draft.clear()
            self.projects = None
            self.api_details.clear()
            self.scope_project = project
            self.environment_label.setText("Namespace нового контекста ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("model-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.model_count = None
        self.state_label.setText("Чтение реестра, закреплённых источников и model API availability…")
        self._controls()
        def read():
            projects = self.client.snapshot("/v1/projects", force=True)
            if projects.resource_id != "projects" or projects.state != "READY" or projects.blockers:
                raise ClientError("UI_MODEL_CONTEXT_MISMATCH", "Не подтверждён project context.")
            method = ModelMethod.from_profile(self.profile_reader())
            availability = self._read_paths(("/v1/models",))
            return projects, method, availability
        self.calls.submit(token, read)

    def _project_changed(self, *_):
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S09", project_id=project))
        self.refresh()

    def _done(self, token, result):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "context":
            self.projects, self.method, (details, failed) = result
            self.project_combo.blockSignals(True)
            self.project_combo.clear()
            self.project_combo.addItem("Проект не выбран", None)
            for p in self.projects.data["items"]:
                self.project_combo.addItem(p["title"] + " [" + p["id"] + "]", p["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.environment_label.setText("Namespace проекта: " + self.projects.environment_kind +
                "; методы — DOCUMENT_ONLY. SYNTHETIC означает тестовые metadata, не model/weights.")
            self.source_label.setText("\n".join(
                f"{name} v{rev}: {status}; SHA256: {sha}" for name, rev, status, sha in self.method.sources))
            self.route_draft.bind(self.method, token[3])
            fill(self.roles, self.method.roles)
            self.identity_rules.setPlainText(self.method.identity_rules)
            self.common_rules.setPlainText(self.method.common_rules)
            self.questions.setPlainText(self.method.questions)
            for widget, document in zip(self.documents, self.method.documents):
                widget.setPlainText(document)
            self.phase = "ERROR_MODEL_API" if failed else "BLOCKED_MODEL_ADAPTER"
            self.state_label.setText("Источник и реестр доступны; ошибка чтения каталога моделей."
                                     if failed else "Источник и реестр доступны; модельный backend adapter не подключён.")
        else:
            details, failed = result
            self.phase = "ERROR_MODEL_API" if failed else "UNSUPPORTED_MODEL_API"
            self.state_label.setText("Read-only model API не подтвердил model/load/release состояние.")
        self.api_details.setPlainText(details)
        self.availability_label.setText(
            "Количество моделей / actual target coverage / loaded-state / current common assignment: "
            "NOT_PROVIDED. Это не пустой каталог и не 0 моделей.")
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        self.model_count = None
        if token[0] == "context":
            self.projects = self.method = None
            self.route_draft.clear()
            self.roles.setRowCount(0)
            self.environment_label.setText("Namespace контекста после ошибки не подтверждён.")
            self.source_label.clear()
            for widget in (self.identity_rules, self.common_rules, self.questions, *self.documents):
                widget.clear()
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.api_details.setPlainText(view.details)
        self._controls()

    def _read(self, name, paths):
        if self.busy:
            return
        self.serial += 1
        token = (name, self.serial, self.history.begin_request("model-read"), self.history.current.project_id)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка model identity / receipt / release…")
        self._controls()
        self.calls.submit(token, lambda: self._read_paths(paths))

    def read_model(self):
        identity = self.model_id.text().strip()
        if identity:
            root = "/v1/models/" + quote(identity, safe="")
            self._read("model-read", (root, root + "/load-receipts"))

    def read_release(self):
        identity = self.release_id.text().strip()
        if identity:
            self._read("release-read", ("/v1/model-set-releases/" + quote(identity, safe=""),))

    def _navigate(self, screen):
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen))
