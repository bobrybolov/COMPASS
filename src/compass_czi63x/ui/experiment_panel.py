"""S13 administrative membership over actual API; scientific comparison remains unavailable."""
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .screen_catalogue import screen_catalogue


def label(text=""):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    result.setWordWrap(True)
    return result


def table(headers):
    result = QTableWidget(0, len(headers))
    result.setHorizontalHeaderLabels(headers)
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    result.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    return result


class ExperimentPanel(QWidget):
    navigateRequested = Signal(object)
    contextChanged = Signal(object)

    def __init__(self, client, *, history=None, autoload=False, comparison_panel=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.comparison_panel = comparison_panel
        self.history = history or ContextHistory(NavigationContext("S13"))
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.registry_snapshot = None
        self.membership_snapshot = None
        self.readiness_snapshot = None
        self.readiness_unavailable = False
        self.busy = False
        self.last_error = None
        self.phase = "NOT_LOADED"
        self._serial = 0
        self._active = None
        self._selected_project = None
        self._cells = {}
        self._slot_projects = []
        self._scope_experiment = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("Сравнение восьми проектов — состав и границы доступности"))
        self.environment_label = label("Среда реестра не подтверждена.")
        self.state_label = label("Реестр ещё не прочитан.")
        self.summary_label = label("Назначенное biological n неизвестно.")
        self.model_label = label("Ссылка общего model set неизвестна; identity не проверена.")
        for item in (self.environment_label, self.state_label, self.summary_label, self.model_label):
            layout.addWidget(item)
        bar = QHBoxLayout()
        self.experiment_combo = QComboBox()
        self.experiment_combo.addItem("Выберите зарегистрированный эксперимент", None)
        self.experiment_combo.currentIndexChanged.connect(self._experiment_changed)
        self.refresh_button = QPushButton("Обновить состав")
        self.refresh_button.clicked.connect(self.refresh)
        self.readiness_button = QPushButton("Запросить готовность сравнения")
        self.readiness_button.clicked.connect(self.request_readiness)
        self.open_button = QPushButton("Открыть выбранный проект")
        self.open_button.clicked.connect(self.open_project)
        for item in (self.experiment_combo, self.refresh_button, self.readiness_button, self.open_button):
            bar.addWidget(item)
        layout.addLayout(bar)
        self.matrix = QTableWidget(2, 4)
        self.matrix.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.matrix.setMaximumHeight(140)
        self.matrix.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.matrix.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.matrix.setVerticalHeaderLabels(["NaCl", "MPTP"])
        self.matrix.setHorizontalHeaderLabels(["1 нед.", "4 нед.", "6 нед.", "8 нед."])
        for row in range(2):
            for column in range(4):
                self.matrix.setItem(row, column, QTableWidgetItem("Неизвестно: реестр не прочитан"))
        self.matrix.cellClicked.connect(self._matrix_selected)
        layout.addWidget(self.matrix)
        tabs = self.tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.slots = table(["Ячейка", "Воздействие", "Неделя", "Проект", "Biological unit", "GT registration"])
        self.slots.itemSelectionChanged.connect(self._slot_selected)
        tabs.addTab(self.slots, "Назначенные и отсутствующие проекты")
        if comparison_panel is None:
            self.views = table(["Вид", "Название", "Единицы", "Renderer", "Binding"])
            views = next(x["views"] for x in screen_catalogue()["screens"] if x["screen_id"] == "S13")
            self.views.setRowCount(len(views))
            for row, view in enumerate(views):
                values = (view["view_id"], view["title"],
                          view["unit"] if view["unit"] is not None else "UNSPECIFIED — нет typed binding",
                          "MISSING — данные/renderer не реализованы", view["source_binding_status"])
                for column, value in enumerate(values):
                    self.views.setItem(row, column, QTableWidgetItem(value))
            tabs.addTab(self.views, "E01–E20: запланированные виды")
        else:
            self.views = comparison_panel.views
            tabs.addTab(comparison_panel, "E01–E20 / comparison snapshot")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        tabs.addTab(self.details, "Контекст и ошибки API")
        bottom = QHBoxLayout()
        self.compare_button = QPushButton("Сформировать сравнение")
        self.export_button = QPushButton("Экспортировать experiment report")
        self.research_button = QPushButton("Перейти к генерализации")
        self.research_button.clicked.connect(self.open_research)
        for button in (self.compare_button, self.export_button):
            button.setEnabled(False)
            button.setToolTip("Scientific comparison/report contract и backend ещё не подключены.")
        for button in (self.compare_button, self.export_button, self.research_button):
            bottom.addWidget(button)
        layout.addLayout(bottom)
        layout.addWidget(label(
            "Состав реестра не означает научную готовность. Основное сравнение требует одного "
            "проверенного frozen C и metric-specific comparability. Нет биологических p/SEM/CI "
            "из файлов, сцен или объектов. Readiness, сравнение и отчёт — отдельные backend gates; "
            "O05/O06 и применимые ограничения сохраняются. Новая GT или модель здесь не создаётся."))
        self._controls()
        if autoload:
            self.refresh()

    def _controls(self):
        selected = (self.registry_snapshot is not None and self.experiment_combo.currentData()
                    in self.registry_snapshot.data["experiments"])
        self.refresh_button.setEnabled(not self.busy)
        self.experiment_combo.setEnabled(not self.busy)
        self.readiness_button.setEnabled(bool(selected and not self.busy and not self.readiness_unavailable))
        self.open_button.setEnabled(bool(self._can_open_selected_project() and not self.busy))
        self.research_button.setEnabled(bool(selected and not self.busy))

    def _begin(self, kind, function):
        self._serial += 1
        token = (kind, self._serial, self.history.begin_request("experiment-panel"))
        self._active, self.busy, self.last_error = token, True, None
        self.phase = "LOADING"
        self.state_label.setText("Чтение состава…" if kind == "registry" else "Чтение готовности…")
        self._controls()
        self.calls.submit(token, function)

    def _read_membership(self, experiment_id):
        registry = self.client.snapshot("/v1/registry", force=True)
        if registry.resource_id != "registry" or registry.state != "READY" or registry.blockers:
            raise ClientError("UI_EXPERIMENT_CONTEXT_MISMATCH", "Registry snapshot identity не подтверждена.")
        membership = None
        if experiment_id in registry.data["experiments"]:
            membership = self.client.snapshot(
                f"/v1/experiments/{quote(experiment_id, safe='')}/membership", force=True)
            if (membership.resource_id != "membership/" + experiment_id
                    or membership.data.get("experiment_id") != experiment_id
                    or membership.environment_kind != registry.environment_kind
                    or membership.state != "READY" or membership.blockers):
                raise ClientError("UI_EXPERIMENT_CONTEXT_MISMATCH",
                                  "Membership snapshot не относится к выбранному experiment/namespace.")
            if membership.revision != registry.revision:
                raise ClientError("UI_SNAPSHOT_CONFLICT",
                                  "Состав изменился между запросами. Обновите согласованный snapshot.")
        return registry, membership

    def refresh(self):
        experiment_id = self.history.current.experiment_id
        if experiment_id != self._scope_experiment:
            self._scope_experiment = experiment_id
            self.membership_snapshot = None
            self._selected_project = None
            self._cells, self._slot_projects = {}, []
            self.slots.setRowCount(0)
            self.matrix.clearSelection()
            for row in range(self.matrix.rowCount()):
                for column in range(self.matrix.columnCount()):
                    self.matrix.setItem(row, column, QTableWidgetItem(
                        "Неизвестно: состав текущего эксперимента не подтверждён"))
            self.summary_label.setText("Состав нового эксперимента не подтверждён; biological n неизвестно.")
            self.model_label.setText("Общий frozen C нового эксперимента: ссылка/identity не подтверждены.")
            self.details.clear()
        # Readiness is bound to a contributing snapshot, not to a remembered
        # experiment label. An explicit refresh can recheck a changed service.
        self.readiness_snapshot = None
        self.readiness_unavailable = False
        self.readiness_button.setToolTip("")
        if self.comparison_panel is not None:
            self.comparison_panel.history = self.history
            self.comparison_panel.refresh()
        self._begin("registry", lambda: self._read_membership(experiment_id))

    def _experiment_changed(self, *_):
        experiment_id = self.experiment_combo.currentData()
        if experiment_id != self.history.current.experiment_id:
            context = self.history.navigate(
                "S13", experiment_id=experiment_id, project_id=None, scene_id=None, target=None,
                generation_id=None, source_z=None, physical_anchor=None, filters=(), scroll_position=0)
            self.contextChanged.emit(context)
        self.refresh()

    def _done(self, token, value):
        if token != self._active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "registry":
            self.registry_snapshot, self.membership_snapshot = value
            self._render()
        else:
            # A generic successful Snapshot is not a connected scientific
            # readiness contract. Do not publish its scope, model refs or values.
            self.readiness_snapshot = None
            self.readiness_unavailable = True
            self.phase = "UNSUPPORTED_READINESS_ADAPTER"
            self.state_label.setText(
                "Ответ readiness получен; typed adapter отсутствует, фактическая готовность неизвестна.")
            self.details.setPlainText(
                "UI_READINESS_ADAPTER_NOT_CONNECTED: successful response не интерпретирован. "
                "Actual readiness/model identity/metric-specific coverage: NOT_PROVIDED. "
                "Подтверждённый административный состав сохранён; comparison/export не разрешены.")
            self.readiness_button.setToolTip(
                "Typed readiness adapter не подключён; автоматического retry или принятия полей ответа нет.")
        self._controls()

    def _failed(self, token, error):
        if token != self._active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.last_error = error
        self.phase = "UNSUPPORTED" if getattr(error, "code", None) == "UNSUPPORTED_ENDPOINT" else "ERROR"
        if token[0] == "readiness" and self.phase == "UNSUPPORTED":
            self.readiness_unavailable = True
            self.readiness_button.setToolTip("UNSUPPORTED_ENDPOINT в текущем API; автоматического retry нет.")
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading +
            (" Показан последний подтверждённый состав этого эксперимента."
             if self.membership_snapshot is not None else " Состав текущего эксперимента не подтверждён."))
        self.details.setPlainText(view.details)
        self._controls()

    def _render(self):
        data = self.registry_snapshot.data
        current = self.history.current.experiment_id
        self.experiment_combo.blockSignals(True)
        self.experiment_combo.clear()
        self.experiment_combo.addItem("Выберите зарегистрированный эксперимент", None)
        for identifier, experiment in data["experiments"].items():
            self.experiment_combo.addItem(f"{experiment['title']} [{identifier}]", identifier)
        index = self.experiment_combo.findData(current)
        self.experiment_combo.setCurrentIndex(index if index >= 0 else 0)
        self.experiment_combo.blockSignals(False)
        env = self.registry_snapshot.environment_kind
        self.environment_label.setText(
            "SYNTHETIC — административные тестовые данные; научный расчёт не выполнялся."
            if env == "SYNTHETIC" else f"Среда реестра: {env}")
        design = data["expected_design"]
        self.matrix.setRowCount(len(design["exposures"]))
        self.matrix.setColumnCount(len(design["weeks"]))
        self.matrix.setVerticalHeaderLabels(design["exposures"])
        self.matrix.setHorizontalHeaderLabels([str(x) + " нед." for x in design["weeks"]])
        self._cells, self._slot_projects, self._selected_project = {}, [], None
        self.slots.clearSelection()
        if self.membership_snapshot is None:
            self.phase = "EMPTY" if current is None else "EXPERIMENT_NOT_REGISTERED"
            self.summary_label.setText(
                f"Зарегистрировано в реестре biological n: {data['biological_n']}. "
                "Назначенный состав не выбран; его biological n неизвестно.")
            self.model_label.setText("Общий frozen C: ссылка не получена; identity/готовность неизвестны.")
            self.slots.setRowCount(0)
            self.state_label.setText("Выберите эксперимент из фактического реестра." if current is None
                                     else "EXPERIMENT_NOT_REGISTERED: ID отсутствует в текущем реестре.")
            for row in range(self.matrix.rowCount()):
                for column in range(self.matrix.columnCount()):
                    self.matrix.setItem(row, column, QTableWidgetItem("Эксперимент не выбран"))
            return
        membership = self.membership_snapshot.data
        self.phase = "MEMBERSHIP_ONLY"
        self.summary_label.setText(
            f"Biological n назначенного состава: {membership['biological_n']}; "
            f"ожидаемых ячеек: {membership['expected_project_count']}; "
            f"зарегистрировано в реестре n: {data['biological_n']}. "
            "Это регистрационные counts, не измерительное покрытие.")
        release = membership["common_release_id"]
        self.model_label.setText("Общий model set: " + (release if release is not None else "не назначен") +
                                 "; exact identity/freeze/compatibility не проверены.")
        slots = membership["slots"]
        self.slots.setRowCount(len(slots))
        for row, slot in enumerate(slots):
            project_id = slot["project_id"]
            project = data["projects"].get(project_id) if project_id is not None else None
            self._slot_projects.append(project_id)
            values = (slot["slot_id"], slot["exposure"], slot["week"],
                      project_id if project_id is not None else "Не назначен",
                      project["biological_unit_id"] if project else "Неприменимо: проект не назначен",
                      project["gt_registration_status"] if project else "Не получено")
            for column, value in enumerate(values):
                self.slots.setItem(row, column, QTableWidgetItem(str(value)))
        self.slots.resizeColumnsToContents()
        for row, exposure in enumerate(design["exposures"]):
            for column, week in enumerate(design["weeks"]):
                slot = next((x for x in slots if x["exposure"] == exposure and x["week"] == week), None)
                project = slot["project_id"] if slot is not None else None
                self._cells[row, column] = project
                self.matrix.setItem(row, column, QTableWidgetItem(project if project is not None else "Не назначен"))
        self.state_label.setText("Загружен фактический состав. Научная сопоставимость не определена.")
        self.details.setPlainText("Membership revision: " + self.membership_snapshot.revision +
                                  "\n" + canonical(membership))

    def _slot_selected(self):
        row = self.slots.currentRow()
        self._selected_project = self._slot_projects[row] if 0 <= row < len(self._slot_projects) else None
        self._controls()

    def _matrix_selected(self, row, column):
        self._selected_project = self._cells.get((row, column))
        if self._selected_project is not None:
            self.slots.selectRow(self._slot_projects.index(self._selected_project))
        else:
            self.slots.clearSelection()
        self._controls()

    def request_readiness(self):
        experiment_id = self.experiment_combo.currentData()
        if self.busy or self.readiness_unavailable or experiment_id is None:
            return
        self._begin("readiness", lambda: self.client.snapshot(
            f"/v1/experiments/{quote(experiment_id, safe='')}/readiness", force=True))

    def _can_open_selected_project(self):
        experiment_id = self.history.current.experiment_id
        return (self.membership_snapshot is not None
                and self.experiment_combo.currentData() == experiment_id
                and self.membership_snapshot.data.get("experiment_id") == experiment_id
                and self._selected_project is not None
                and self._selected_project in self._slot_projects
                and self.registry_snapshot is not None
                and self._selected_project in self.registry_snapshot.data["projects"])

    def open_project(self):
        if self._can_open_selected_project() and not self.busy:
            self.navigateRequested.emit(self.history.navigate(
                "S01", project_id=self._selected_project,
                experiment_id=self.experiment_combo.currentData()))

    def open_research(self):
        if self.experiment_combo.currentData() is not None and not self.busy:
            self.navigateRequested.emit(self.history.navigate("S14"))
