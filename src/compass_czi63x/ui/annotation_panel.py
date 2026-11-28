"""S07 task/GT availability and registered source context; viewer/editor adapters remain absent."""
from pathlib import Path
from urllib.parse import quote
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)
from .annotation_method import AnnotationMethod
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .platform_panel import label
from .source_inventory import SourceInventoryView


class AnnotationPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self._closed = False
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S07"))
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
        self.mode = "VIEW_ONLY_NO_REGISTERED_TASK"
        layout = QVBoxLayout(self)
        layout.addWidget(label("S07. Аннотация и просмотр YX/ZX/ZY/3D"))
        self.state_label = label("Контекст ещё не загружен.")
        self.environment_label = label("Namespace ещё не подтверждён.")
        self.source_label = label()
        self.mode_label = label("VIEW_ONLY_NO_REGISTERED_TASK: задача, изображения и edit capability не предоставлены.")
        for item in (self.state_label, self.environment_label, self.source_label, self.mode_label):
            layout.addWidget(item)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект — одно biological n", self.project_combo)
        self.current_context = label()
        form.addRow("Текущее место", self.current_context)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить исходный контекст")
        self.refresh_button.clicked.connect(self.refresh)
        self.tasks_button = QPushButton("Проверить annotation tasks / GT")
        self.tasks_button.clicked.connect(self.inspect_tasks)
        self.split_button = QPushButton("Открыть выборку")
        self.split_button.clicked.connect(lambda: self._navigate("S06"))
        self.sources_button = QPushButton("Исходники / metadata в S02")
        self.sources_button.clicked.connect(lambda: self._navigate("S02"))
        self.jobs_button = QPushButton("Открыть очередь")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        for button in (self.refresh_button, self.tasks_button, self.split_button,
                       self.sources_button, self.jobs_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        availability = QWidget()
        availability_layout = QVBoxLayout(availability)
        self.task_count_label = label(
            "Task/review/support/link counters: NOT_PROVIDED. Количество задач неизвестно; это не ноль "
            "и не доказательство отсутствия GT. Просмотр плоскости не является review.")
        availability_layout.addWidget(self.task_count_label)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        availability_layout.addWidget(self.result_details)
        lookup = QHBoxLayout()
        self.lookup_kind = QComboBox()
        self.lookup_kind.addItem("Известная annotation session", "session")
        self.lookup_kind.addItem("Известная GT revision", "gt")
        self.lookup_id = QLineEdit()
        self.lookup_id.setMaxLength(256)
        self.lookup_id.setPlaceholderText("Существующий immutable/revisioned ID")
        self.lookup_id.textChanged.connect(self._controls)
        self.lookup_button = QPushButton("Прочитать")
        self.lookup_button.clicked.connect(self.read_known)
        lookup.addWidget(self.lookup_kind)
        lookup.addWidget(self.lookup_id)
        lookup.addWidget(self.lookup_button)
        availability_layout.addLayout(lookup)
        self.tabs.addTab(availability, "Задачи / drafts / GT")
        scope = QWidget()
        scope_layout = QVBoxLayout(scope)
        self.scope_label = label()
        scope_layout.addWidget(self.scope_label)
        self.scope_details = QPlainTextEdit()
        self.scope_details.setReadOnly(True)
        scope_layout.addWidget(self.scope_details)
        scope_layout.addWidget(label(
            "Binary slices/chunks, physical cursor/scale bar, full-resolution acquired YX editor, "
            "ZX/ZY/3D feedback и overlay adapters не реализованы. Пустой экран не является пустой плоскостью/фоном."))
        self.tabs.addTab(scope, "Source context / viewer limits")
        review = QWidget()
        review_layout = QVBoxLayout(review)
        self.review_rules = QPlainTextEdit()
        self.review_rules.setReadOnly(True)
        review_layout.addWidget(self.review_rules)
        self.tabs.addTab(review, "Review / support / IDs — DOCUMENT_ONLY")
        model = QWidget()
        model_layout = QVBoxLayout(model)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        model_layout.addWidget(self.questions)
        self.model_binding = QPlainTextEdit()
        self.model_binding.setReadOnly(True)
        model_layout.addWidget(self.model_binding)
        self.tabs.addTab(model, "microSAM / scientific gates")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "Полный P07 — DOCUMENT_ONLY")
        self.actions = {}
        for entries in (
            (("session", "Открыть задачу для редактирования"), ("prompt", "microSAM proposal"),
             ("apply", "Применить proposal"), ("discard", "Отбросить proposal")),
            (("paint", "Рисовать / стирать"), ("link", "Связать / развязать ID"), ("review", "Подтвердить review плоскости")),
            (("undo", "Undo / redo"), ("save", "Сохранить черновик"), ("freeze", "Создать immutable GT release")),
        ):
            row = QHBoxLayout()
            for key, title in entries:
                button = QPushButton(title)
                button.setToolTip(
                    "ANNOTATION_ADAPTER_NOT_CONNECTED: нет registered task/image/map/draft revision, "
                    "binary editor или подтверждённой capability. Действие не отправляется.")
                button.setEnabled(False)
                self.actions[key] = button
                row.addWidget(button)
            layout.addLayout(row)
        layout.addWidget(label(
            "Prediction/QC/report view остаётся read-only. Prelabels/proposals не являются GT. "
            "Unknown support не превращается в фон; каждый retained slice instance требует global ID. "
            "Пустые core planes также требуют явного review в реальной зарегистрированной задаче."))
        self._controls()

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        selected = self.inventory is not None and not self.busy
        for button in (self.tasks_button, self.split_button, self.sources_button):
            button.setEnabled(selected)
        self.jobs_button.setEnabled(not self.busy)
        self.lookup_button.setEnabled(not self.busy and bool(self.lookup_id.text().strip()))
        self.lookup_kind.setEnabled(not self.busy)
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
        token = ("context", self.serial, self.history.begin_request("annotation-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение исходного контекста и закреплённого P07…")
        self._controls()
        self.calls.submit(token, lambda: self._read_context(project))

    def _read_context(self, project):
        projects = self.client.snapshot("/v1/projects", force=True)
        if projects.resource_id != "projects":
            raise ClientError("UI_ANNOTATION_CONTEXT_MISMATCH", "Неверный project collection.")
        method = AnnotationMethod.from_profile(self.profile_reader())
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
            self.contextChanged.emit(self.history.navigate("S07", project_id=project))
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
            self.phase = "BLOCKED_ANNOTATION_ADAPTER"
            self.state_label.setText("Source context доступен; annotation/GT/viewer adapters не подключены.")
            self.environment_label.setText(
                "SYNTHETIC — тестовые декларации, не изображения/GT/annotation tasks. P07 — DOCUMENT_ONLY."
                if self.projects.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + self.projects.environment_kind + "; P07 — DOCUMENT_ONLY.")
            self.source_label.setText("P07 v" + self.method.revision + ": " + self.method.status + "\nSHA256: " + self.method.source_sha256)
            context = self.history.current
            self.current_context.setText(
                f"Scene: {context.scene_id or 'не выбрана'}; target: {context.target or 'не выбран'}; "
                f"source-Z: {context.source_z if context.source_z is not None else 'не задан'}; "
                f"generation: {context.generation_id or 'не задано'}. Это navigation context, не подтверждение task/image.")
            self.review_rules.setPlainText(self.method.review_rules)
            self.model_binding.setPlainText(self.method.model_binding)
            self.questions.setPlainText(self.method.questions)
            self.document.setPlainText(self.method.document_json)
            if self.inventory is None:
                self.scope_label.setText("Проект не выбран или отсутствует; source scope не установлен.")
                self.scope_details.clear()
            else:
                data = self.inventory.snapshot.data
                self.scope_label.setText(
                    f"Registration: {data['registration_status']}; expected scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. "
                    "Selectors не являются зарегистрированными annotation tasks или reviewed planes.")
                self.scope_details.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText("Ошибка read-only запроса; task/GT не подтверждены."
                                     if read_error else "Annotation/GT adapter не подключён; tasks/draft/release не получены.")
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

    def _inspect(self, paths):
        if self._closed:
            return
        if self.busy:
            return
        self.serial += 1
        token = ("annotation-read", self.serial, self.history.begin_request("annotation-read"),
                 self.history.current.project_id)
        def read():
            messages, read_error = [], False
            for path in paths:
                try:
                    self.client.snapshot(path, force=True)
                except ClientError as error:
                    view = ErrorPresentation.from_error(error)
                    read_error = read_error or error.status != 501
                    messages.append(path + "\n" + view.heading + "\n" + view.details)
                else:
                    messages.append(path + "\nUI_ANNOTATION_ADAPTER_NOT_CONNECTED: ответ получен, "
                                    "но typed annotation/GT adapter не подключён.")
            return "\n\n".join(messages), read_error
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка annotation/GT API…")
        self._controls()
        self.calls.submit(token, read)

    def inspect_tasks(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if self.inventory is not None and project is not None:
            root = "/v1/projects/" + quote(project, safe="")
            self._inspect((root + "/annotation-tasks", root + "/gt-revisions"))

    def read_known(self):
        if self._closed:
            return
        identity = self.lookup_id.text().strip()
        if identity:
            prefix = "/v1/annotation-sessions/" if self.lookup_kind.currentData() == "session" else "/v1/gt-revisions/"
            self._inspect((prefix + quote(identity, safe=""),))

    def _navigate(self, screen_id):
        if self._closed:
            return
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen_id))

    def closeEvent(self, event):
        # Fence this view only; admitted reads retain normal bounded completion.
        self._closed = True
        self.active = None
        self.setEnabled(False)
        super().closeEvent(event)
