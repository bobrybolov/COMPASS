"""S06 documentary budget and actual registered source groups; assignment remains unavailable."""
from pathlib import Path
from urllib.parse import quote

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
from .split_method import SplitMethod
from .split_scope import SplitScope


class SplitPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self._closed = False
        self.history = history or ContextHistory(NavigationContext("S06"))
        self.profile_reader = SourceProfileHTTPReader(
            client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.active = None
        self.busy = False
        self.scope_project = None
        self.scope = self.method = None
        self.phase = "NOT_LOADED"
        layout = QVBoxLayout(self)
        layout.addWidget(label("S06. Исходная выборка и TRAIN/CHECK split"))
        self.state_label = label("Scope ещё не загружен.")
        self.environment_label = label("Namespace ещё не подтверждён.")
        self.source_label = label()
        for item in (self.state_label, self.environment_label, self.source_label):
            layout.addWidget(item)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект — одно biological n", self.project_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить зарегистрированный scope")
        self.refresh_button.clicked.connect(self.refresh)
        self.run_button = QPushButton("Сформировать выборку по рейтингу")
        self.run_button.setToolTip(
            "SPLIT_ADAPTER_NOT_CONNECTED: нужны принятые O03/O04, frozen final ranking и T16/T17/T03 gates.")
        self.registry_button = QPushButton("Открыть происхождение в S01")
        self.registry_button.clicked.connect(lambda: self._navigate("S01"))
        self.ranking_button = QPushButton("Открыть рейтинг")
        self.ranking_button.clicked.connect(lambda: self._navigate("S03"))
        self.annotation_button = QPushButton("Перейти к аннотации")
        self.annotation_button.clicked.connect(lambda: self._navigate("S07"))
        for button in (self.refresh_button, self.run_button, self.registry_button,
                       self.ranking_button, self.annotation_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        scope_page = QWidget()
        scope_layout = QVBoxLayout(scope_page)
        self.scope_label = label()
        scope_layout.addWidget(self.scope_label)
        self.groups = QTableWidget(0, 6)
        self.groups.setHorizontalHeaderLabels(
            ["Зарегистрированная группа", "Source IDs", "Alias IDs", "Closure policy",
             "Split eligibility", "Scientific qualification"])
        self.groups.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.groups.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        scope_layout.addWidget(self.groups)
        scope_layout.addWidget(label(
            "Список показывает административные группы выбранной biological unit, не certified closure "
            "и не eligible candidate universe. Копии/aliases не разделяются ради бюджета; "
            "TRAIN/CHECK membership, role inheritance и usage/fit provenance здесь ещё не предоставлены."))
        self.tabs.addTab(scope_page, "Реальные группы источников")
        budget_page = QWidget()
        budget_layout = QVBoxLayout(budget_page)
        budget_layout.addWidget(label(
            "DOCUMENT_ONLY — шесть целевых слотов бюджета P06, не назначенные сцены/GT/tasks. "
            "Бюджет не размножается автоматически по восьми проектам."))
        self.budget = QTableWidget(0, 5)
        self.budget.setHorizontalHeaderLabels(
            ["Слот из документа", "Role target", "Quantile target из P06", "Фактическая сцена", "H / percentile / deviation"])
        self.budget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        budget_layout.addWidget(self.budget)
        budget_layout.addWidget(label(
            "Фактические split/window/rating/reference versions, assignments и core-plane task count: "
            "NOT_PROVIDED. 162 — типовой пример P06, не число текущих задач. "
            "Missing рейтинг не равен 0; недостаток допустимых источников не уменьшает CHECK и не добавляет GT."))
        self.tabs.addTab(budget_page, "Бюджет — DOCUMENT_ONLY")
        method_page = QWidget()
        method_layout = QVBoxLayout(method_page)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        method_layout.addWidget(self.questions)
        self.method_summary = QPlainTextEdit()
        self.method_summary.setReadOnly(True)
        method_layout.addWidget(self.method_summary)
        self.tabs.addTab(method_page, "Ограничения назначения")
        revision_page = QWidget()
        revision_layout = QVBoxLayout(revision_page)
        row = QHBoxLayout()
        self.revision_input = QLineEdit()
        self.revision_input.setMaxLength(256)
        self.revision_input.setPlaceholderText("Известный immutable SplitRevision ID")
        self.revision_input.textChanged.connect(self._controls)
        self.read_revision_button = QPushButton("Прочитать сформированную ревизию")
        self.read_revision_button.clicked.connect(self.read_revision)
        row.addWidget(self.revision_input)
        row.addWidget(self.read_revision_button)
        revision_layout.addLayout(row)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        revision_layout.addWidget(self.result_details)
        self.tabs.addTab(revision_page, "План / доступность API")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "Полный P06 — DOCUMENT_ONLY")
        layout.addWidget(label(
            "CHECK не выбирает параметры/обработку/модели/эпохи/эталоны. Ручная перестановка, "
            "замена неудачного CHECK и расширение бюджета недоступны. "
            "Навигация к аннотации не создаёт задачи и не подтверждает freeze/GT."))
        self._controls()

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.run_button.setEnabled(False)
        for button in (self.registry_button, self.ranking_button, self.annotation_button):
            button.setEnabled(self.scope is not None and self.scope.unit_id is not None and not self.busy)
        self.read_revision_button.setEnabled(not self.busy and bool(self.revision_input.text().strip()))

    def refresh(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.scope = None
            self.groups.setRowCount(0)
            self.result_details.clear()
            self.scope_label.setText("Ожидаемый scope нового проекта ещё не подтверждён.")
            self.environment_label.setText("Namespace нового проекта ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("split-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение реестра и закреплённого P06…")
        self._controls()
        def read():
            registry = self.client.snapshot("/v1/registry", force=True)
            return SplitScope.parse(registry, project), SplitMethod.from_profile(self.profile_reader())
        self.calls.submit(token, read)

    def _project_changed(self, *_):
        if self._closed:
            return
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S06", project_id=project))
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
            self.scope, self.method = result
            registry = self.scope.registry
            self.project_combo.blockSignals(True)
            self.project_combo.clear()
            self.project_combo.addItem("Выберите зарегистрированный проект", None)
            for project in registry.data["projects"].values():
                self.project_combo.addItem(project["title"] + " [" + project["id"] + "]", project["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.phase = "BLOCKED_SPLIT_ADAPTER"
            self.state_label.setText("Реестр доступен; split/ranking/closure adapter не подключён.")
            self.environment_label.setText(
                "SYNTHETIC — тестовые регистрационные записи, не назначение TRAIN/CHECK. P06 — DOCUMENT_ONLY."
                if registry.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + registry.environment_kind + "; P06 — DOCUMENT_ONLY.")
            self.source_label.setText("P06 v" + self.method.revision + ": " + self.method.status + "\nSHA256: " + self.method.source_sha256)
            self.questions.setPlainText(self.method.questions)
            self.method_summary.setPlainText(self.method.summary)
            self.document.setPlainText(self.method.document_json)
            self.budget.setRowCount(len(self.method.slots))
            for row, (role, quantile) in enumerate(self.method.slots):
                for column, cell in enumerate((str(row + 1), role, str(quantile),
                                                "NOT_ASSIGNED", "NOT_PROVIDED")):
                    self.budget.setItem(row, column, QTableWidgetItem(cell))
            self.budget.resizeColumnsToContents()
            self.groups.setRowCount(len(self.scope.groups))
            self.scope_label.setText(
                "Проект не выбран или отсутствует; source universe не установлен."
                if self.scope.unit_id is None else
                "Biological unit: " + self.scope.unit_id
                + f"; проект = 1 biological n. Административных групп: {len(self.scope.groups)}. "
                "Допустимое число групп для split: NOT_ESTABLISHED; actual TRAIN/CHECK: NOT_PROVIDED.")
            for row, group in enumerate(self.scope.groups):
                values = (group["id"], "\n".join(group["source_ids"]), "\n".join(group["alias_ids"]),
                          group["closure_policy_revision"] or "UNKNOWN — policy не принята",
                          group["split_eligibility"], group["scientific_qualification"])
                for column, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text + "\nRegistration provenance: " + group["provenance"])
                    self.groups.setItem(row, column, item)
            self.groups.resizeColumnsToContents()
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText("Ошибка read-only запроса; split не подтверждён."
                                     if read_error else "SplitRevision adapter не подключён; план не получен.")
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
            self.scope = None
            self.groups.setRowCount(0)
            self.scope_label.setText("Текущий source scope не подтверждён.")
            self.environment_label.setText("Namespace после ошибки не подтверждён.")
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.result_details.setPlainText(view.details)
        self._controls()

    def read_revision(self):
        if self._closed:
            return
        identity = self.revision_input.text().strip()
        if self.busy or not identity:
            return
        self.serial += 1
        token = ("revision", self.serial, self.history.begin_request("split-revision"),
                 self.history.current.project_id)
        path = "/v1/split-revisions/" + quote(identity, safe="")
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return (path + "\nUI_SPLIT_ADAPTER_NOT_CONNECTED: ответ получен, "
                    "но typed SplitRevision adapter не подключён."), False
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка SplitRevision…")
        self._controls()
        self.calls.submit(token, read)

    def _navigate(self, screen_id):
        if self._closed:
            return
        if self.scope is not None and self.scope.unit_id is not None and not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen_id))

    def closeEvent(self, event):
        self._closed = True
        # Retire only this panel's publication token. Shared history stays intact.
        self.active = None
        self.setEnabled(False)
        # Already admitted bounded reads drain normally; close is not cancellation.
        super().closeEvent(event)
