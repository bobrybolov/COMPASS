"""Early S04: registered source context and pinned method, without raw/result fabrication."""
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
from .window_method import WindowMethod


class WindowPlanPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self._closed = False
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S04"))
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
        layout.addWidget(label("S04. Непрерывное Z-окно и физическая геометрия"))
        self.state_label = label("Контекст ещё не загружен.")
        layout.addWidget(self.state_label)
        self.environment_label = label("Namespace scope ещё не подтверждён.")
        layout.addWidget(self.environment_label)
        self.source_label = label()
        layout.addWidget(self.source_label)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект — одно biological n", self.project_combo)
        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Установленный window profile не предоставлен", None)
        self.profile_combo.setEnabled(False)
        form.addRow("Профиль исполнения", self.profile_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст")
        self.refresh_button.clicked.connect(self.refresh)
        self.run_button = QPushButton("Рассчитать окно и геометрический план")
        self.run_button.setEnabled(False)
        self.run_button.setToolTip(
            "WINDOW_ADAPTER_NOT_CONNECTED: нужны T09/T10/T11, проверенный raw и versioned plan contract.")
        self.context_button = QPushButton("Показать контекст в S02")
        self.context_button.clicked.connect(self.open_sources)
        self.prepare_button = QPushButton("Перейти к подготовке")
        self.prepare_button.clicked.connect(lambda: self._navigate("S05"))
        self.jobs_button = QPushButton("Открыть очередь")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        for button in (self.refresh_button, self.run_button, self.context_button,
                       self.prepare_button, self.jobs_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        scope = QWidget()
        scope_layout = QVBoxLayout(scope)
        self.inventory_label = label()
        scope_layout.addWidget(self.inventory_label)
        self.selectors = QTableWidget(0, 4)
        self.selectors.setHorizontalHeaderLabels(
            ["Registered selector", "Source revision", "Acquired source-Z — декларация", "Channel mapping"])
        self.selectors.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.selectors.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.selectors.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.selectors.itemSelectionChanged.connect(self._selection_changed)
        scope_layout.addWidget(self.selectors)
        self.geometry_details = QPlainTextEdit()
        self.geometry_details.setReadOnly(True)
        scope_layout.addWidget(self.geometry_details)
        self.tabs.addTab(scope, "Исходные индексы и геометрия")
        method = QWidget()
        method_layout = QVBoxLayout(method)
        self.method_summary = QPlainTextEdit()
        self.method_summary.setReadOnly(True)
        method_layout.addWidget(self.method_summary)
        self.tabs.addTab(method, "Основания метода — DOCUMENT_ONLY")
        result = QWidget()
        result_layout = QVBoxLayout(result)
        result_layout.addWidget(label(
            "Raw focus/contrast/noise, H_raw, F488, core/halo, geometry/domain refs, confidence "
            "и sensitivity выбранной сцены ещё не предоставлены. Нет данных ≠ измеренный ноль. "
            "Низкая информативность ≠ отсутствие клеток. Valid-empty требует фактического результата и coverage."))
        revision_row = QHBoxLayout()
        self.revision_input = QLineEdit()
        self.revision_input.setMaxLength(256)
        self.revision_input.setPlaceholderText("Известный immutable WindowRevision ID")
        self.revision_input.textChanged.connect(self._controls)
        self.read_revision_button = QPushButton("Прочитать ревизию окна")
        self.read_revision_button.clicked.connect(self.read_revision)
        revision_row.addWidget(self.revision_input)
        revision_row.addWidget(self.read_revision_button)
        result_layout.addLayout(revision_row)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        result_layout.addWidget(self.result_details)
        self.tabs.addTab(result, "Ревизия и доступность API")
        definitions = QWidget()
        definitions_layout = QVBoxLayout(definitions)
        definitions_layout.addWidget(label(
            "Ниже определения состояний документа. Это не состояния выбранной сцены и не выполненный анализ."))
        self.state_definitions = QPlainTextEdit()
        self.state_definitions.setReadOnly(True)
        definitions_layout.addWidget(self.state_definitions)
        self.tabs.addTab(definitions, "Семантика состояний v0.6")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "Полный P03 — DOCUMENT_ONLY")
        layout.addWidget(label(
            "Raw route не требует рейтинга или масок. Optional object-H имеет отдельную eligibility. "
            "Автоматическое решение не требует дополнительного ручного одобрения. "
            "XY512 — будущий план, не resize на этом экране. Обрезание и biological PASS не подтверждены."))
        self._clear_selection()
        self._controls()

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.run_button.setEnabled(False)
        row = self.selectors.currentRow()
        selected = self.inventory is not None and 0 <= row < len(self.inventory.selectors)
        self.context_button.setEnabled(selected and not self.busy)
        self.prepare_button.setEnabled(self.inventory is not None and not self.busy)
        self.jobs_button.setEnabled(not self.busy)
        self.read_revision_button.setEnabled(not self.busy and bool(self.revision_input.text().strip()))

    def _clear_selection(self):
        if self._closed:
            return
        self.geometry_details.setPlainText(
            "Сцена не выбрана. Source-Z и физическая геометрия не установлены. "
            "Core/halo/XY512 plan: NOT_RUN.")

    def refresh(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.inventory = None
            self.selectors.setRowCount(0)
            self._clear_selection()
            self.result_details.clear()
            self.inventory_label.setText("Ожидаемый состав нового проекта ещё не установлен.")
            self.environment_label.setText("Namespace нового проекта ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("window-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение зарегистрированного scope и закреплённого P03…")
        self._controls()
        self.calls.submit(token, lambda: self._read_context(project))

    def _read_context(self, project):
        projects = self.client.snapshot("/v1/projects", force=True)
        if projects.resource_id != "projects":
            raise ClientError("UI_WINDOW_CONTEXT_MISMATCH", "Неверный project collection.")
        method = WindowMethod.from_profile(self.profile_reader())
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
            self.contextChanged.emit(self.history.navigate("S04", project_id=project))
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
            for row in self.projects.data["items"]:
                self.project_combo.addItem(row["title"] + " [" + row["id"] + "]", row["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.environment_label.setText(
                "SYNTHETIC — тестовые декларации, не измеренные raw. P03 — DOCUMENT_ONLY."
                if self.projects.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + self.projects.environment_kind + "; P03 — DOCUMENT_ONLY.")
            self.phase = "BLOCKED_RAW_ADAPTER"
            self.state_label.setText("Контекст доступен; raw/window/geometry adapter не подключён.")
            self.source_label.setText("P03 v0.7: " + self.method.document_status + " / "
                                      + self.method.scientific_status + "\nSHA256: " + self.method.source_sha256)
            self.method_summary.setPlainText(self.method.summary)
            self.state_definitions.setPlainText(json.dumps(
                json.loads(self.method.states_json), ensure_ascii=False, indent=2))
            self.document.setPlainText(self.method.document_json)
            self.selectors.setRowCount(0)
            self._clear_selection()
            if self.inventory is None:
                self.inventory_label.setText("Проект не выбран или отсутствует; expected scope не установлен.")
            else:
                data = self.inventory.snapshot.data
                self.inventory_label.setText(
                    f"Registration: {data['registration_status']}; expected scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. "
                    "Список — зарегистрированные selectors, не полный выполненный ZWIN inventory.")
                self.selectors.setRowCount(len(self.inventory.selectors))
                selected_row = None
                for row, selector in enumerate(self.inventory.selectors):
                    data = selector.to_dict()
                    mapping = "; ".join(k + "=" + v["status"] for k, v in data["channel_mapping"].items())
                    for column, cell in enumerate((data["id"], data["source_revision_id"],
                                                    str(data["source_z_indices"]), mapping)):
                        self.selectors.setItem(row, column, QTableWidgetItem(cell))
                    if data["id"] == self.history.current.scene_id:
                        selected_row = row
                self.selectors.resizeColumnsToContents()
                if selected_row is not None:
                    self.selectors.selectRow(selected_row)
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText("Ошибка read-only запроса; окно не подтверждено."
                                     if read_error else "WindowRevision adapter не подключён; окно не получено.")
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
            self.selectors.setRowCount(0)
            self._clear_selection()
            self.inventory_label.setText("Текущий source context не подтверждён.")
            self.environment_label.setText("Namespace scope после ошибки не подтверждён.")
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.result_details.setPlainText(view.details)
        self._controls()

    def _selection_changed(self):
        if self._closed:
            return
        row = self.selectors.currentRow()
        if self.inventory is None or not 0 <= row < len(self.inventory.selectors):
            self._clear_selection()
        else:
            selected = self.inventory.selectors[row].to_dict()
            source = next(x.to_dict() for x in self.inventory.sources
                          if x.to_dict()["id"] == selected["source_revision_id"])
            self.geometry_details.setPlainText(
                "DECLARED_NOT_READER_VERIFIED — не подтверждённая геометрия raw.\n"
                "Physical spacing/FOV/FocusPosition, core/halo/GeometryPlan: NOT_PROVIDED. "
                "Source-Z не заменяется ordinal, пробелы не заполняются. "
                "Не выводим prior из отсутствующего dz; регистрация не подтверждает пригодность T17."
                + "\nSource read status: " + source["read_status"]
                + "\nSource content SHA256: " + str(source["content_sha256"])
                + "\n\n" + json.dumps(selected, ensure_ascii=False, indent=2))
        self._controls()

    def read_revision(self):
        if self._closed:
            return
        identity = self.revision_input.text().strip()
        if self.busy or not identity:
            return
        self.serial += 1
        token = ("revision", self.serial, self.history.begin_request("window-revision"),
                 self.history.current.project_id)
        path = "/v1/window-revisions/" + quote(identity, safe="")
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return (path + "\nUI_WINDOW_ADAPTER_NOT_CONNECTED: ответ получен, "
                    "но WindowRevision adapter не подключён."), False
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка WindowRevision…")
        self._controls()
        self.calls.submit(token, read)

    def _navigate(self, screen_id):
        if self._closed:
            return
        changes = {}
        row = self.selectors.currentRow()
        if self.inventory is not None and 0 <= row < len(self.inventory.selectors):
            scene = self.inventory.selectors[row].to_dict()["id"]
            if scene != self.history.current.scene_id:
                changes.update(scene_id=scene, source_z=None, physical_anchor=None,
                               generation_id=None, scroll_position=0)
        self.navigateRequested.emit(self.history.navigate(screen_id, **changes))

    def open_sources(self):
        if self._closed:
            return
        row = self.selectors.currentRow()
        if self.inventory is None or not 0 <= row < len(self.inventory.selectors):
            return
        self.navigateRequested.emit(self.history.navigate(
            "S02", scene_id=self.inventory.selectors[row].to_dict()["id"],
            source_z=None, physical_anchor=None, generation_id=None, scroll_position=0))

    def closeEvent(self, event):
        # Fence this view only; admitted reads retain normal bounded completion.
        self._closed = True
        self.active = None
        self.setEnabled(False)
        super().closeEvent(event)
