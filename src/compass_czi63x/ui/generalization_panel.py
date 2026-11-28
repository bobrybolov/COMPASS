"""S14 read-only research design/availability; never creates scientific runs."""
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .generalization_method import GeneralizationMethod
from .platform_panel import label
from .runtime_panel import table


class GeneralizationPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id, history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S14"))
        self.profile_reader = SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.active, self.busy = 0, None, False
        self.phase = "NOT_LOADED"
        self.experiments = self.method = None
        self.scope_experiment = None
        self.plan_snapshot = self.research_rows = self.actual_counts = self.full_design_summary = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("S14. Исследование генерализации"))
        self.state_label = label("Дизайн и доступность исследования ещё не запрошены.")
        self.environment_label = label("Namespace не подтверждён.")
        self.availability_label = label("Actual plan/eligibility/folds/lineage/results: NOT_PROVIDED.")
        self.source_label = label()
        for w in (self.state_label, self.environment_label, self.availability_label, self.source_label):
            layout.addWidget(w)
        form = QFormLayout()
        self.experiment_combo = QComboBox()
        self.experiment_combo.currentIndexChanged.connect(self._experiment_changed)
        form.addRow("Эксперимент", self.experiment_combo)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст и исходный дизайн")
        self.refresh_button.clicked.connect(self.refresh)
        self.comparison_button = QPushButton("Сравнение проектов S13")
        self.comparison_button.clicked.connect(lambda: self._navigate("S13"))
        self.queue_button = QPushButton("Открыть общую очередь S10")
        self.queue_button.setToolTip("Переход не запускает research jobs и не подтверждает research filter/namespace.")
        self.queue_button.clicked.connect(lambda: self._navigate("S10"))
        for w in (self.refresh_button, self.comparison_button, self.queue_button):
            row.addWidget(w)
        layout.addLayout(row)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        design = QWidget()
        design_layout = QVBoxLayout(design)
        design_layout.addWidget(label(
            "DOCUMENT_ONLY — определение P19; шаблон сценариев не привязан [NOT_BOUND]. "
            "42 outer + 84 inner = 126 номинальных траекторий по P19; это не выполняющиеся обучения."))
        filters = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("Все исходные сценарии", None)
        for key in ("LOPO", "LOTO", "LOEO"):
            self.kind_combo.addItem(key, key)
        self.target_combo = QComboBox()
        self.target_combo.addItem("Все три target", None)
        for key in ("488_soma", "647_soma", "DAPI_nucleus"):
            self.target_combo.addItem(key, key)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Шаблон сценариев не привязан; поиск недоступен")
        for w in (self.kind_combo, self.target_combo, self.search):
            filters.addWidget(w)
        self.kind_combo.currentIndexChanged.connect(self._filter_cells)
        self.target_combo.currentIndexChanged.connect(self._filter_cells)
        self.search.textChanged.connect(self._filter_cells)
        design_layout.addLayout(filters)
        self.count_label = label()
        design_layout.addWidget(self.count_label)
        self.cells = table(["Source scenario", "Target", "Design", "Actual eligibility / checkpoint"])
        self.cells.itemSelectionChanged.connect(self._selected_cell)
        design_layout.addWidget(self.cells, 2)
        self.cell_details = QPlainTextEdit()
        self.cell_details.setReadOnly(True)
        design_layout.addWidget(self.cell_details, 2)
        self.tabs.addTab(design, "Программа / привязка сценариев")
        views = QWidget()
        vl = QVBoxLayout(views)
        vl.addWidget(label("E21–E31 — все 11 требований сохранены. Renderers MISSING, actual values NOT_PROVIDED."))
        self.views = table(["ID", "Ожидаемый вид", "Единицы по источнику", "Binding / renderer"])
        self.views.itemSelectionChanged.connect(self._selected_view)
        vl.addWidget(self.views, 2)
        self.view_details = QPlainTextEdit()
        self.view_details.setReadOnly(True)
        vl.addWidget(self.view_details, 2)
        self.tabs.addTab(views, "11 требований исследования")
        rules = QWidget()
        rl = QVBoxLayout(rules)
        self.rules = QPlainTextEdit()
        self.rules.setReadOnly(True)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        rl.addWidget(self.rules, 3)
        rl.addWidget(self.questions, 2)
        self.tabs.addTab(rules, "Lineage / CHECK / freeze")
        api = QWidget()
        al = QVBoxLayout(api)
        self.plan_id = QLineEdit()
        self.plan_id.setMaxLength(256)
        self.plan_id.setPlaceholderText("Известный immutable generalization plan ID; наличие не подтверждено")
        self.plan_id.textChanged.connect(self._controls)
        al.addWidget(self.plan_id)
        row = QHBoxLayout()
        self.read_buttons = {}
        for suffix, title in (("", "Прочитать план"), ("eligibility", "Доступность"),
                              ("folds", "Folds и причины"), ("lineage", "Lineage / freeze")):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, key=suffix: self.read_plan(key))
            self.read_buttons[suffix] = button
            row.addWidget(button)
        al.addLayout(row)
        row = QHBoxLayout()
        self.report_id = QLineEdit()
        self.report_id.setMaxLength(256)
        self.report_id.setPlaceholderText("Известный report ID; plan ещё не подтвердил report snapshot")
        self.report_id.textChanged.connect(self._controls)
        self.read_view_button = QPushButton("Прочитать выбранный E-view")
        self.read_view_button.clicked.connect(self.read_view)
        row.addWidget(self.report_id)
        row.addWidget(self.read_view_button)
        al.addLayout(row)
        self.api_details = QPlainTextEdit()
        self.api_details.setReadOnly(True)
        al.addWidget(self.api_details)
        self.tabs.addTab(api, "Read-only actual API")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "P19 — исходное определение")
        row = QHBoxLayout()
        self.actions = {}
        for key, title in (("plan", "Сформировать immutable план"), ("run", "Запустить research run"),
                           ("control", "Пауза / продолжить / отменить"), ("export", "Экспорт исследования")):
            button = QPushButton(title)
            button.setEnabled(False)
            button.setToolTip("GENERALIZATION_ADAPTER_NOT_CONNECTED: нет подтверждённых plan/grant/capability.")
            self.actions[key] = button
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(label(
            "Actual runnable/blocked/completed counts, ETA, full-design summary и transfer values неизвестны. "
            "Unknown/501/error не означает NO_CHECK_GT, нулевые результаты или valid-empty. "
            "Новые GT, local models и research runs здесь не создаются."))
        self._controls()

    def _identity(self, widget):
        row = widget.currentRow()
        item = widget.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None

    def _controls(self):
        for w in (self.refresh_button, self.experiment_combo, self.plan_id, self.report_id,
                  self.kind_combo, self.target_combo, self.search, self.cells, self.views):
            w.setEnabled(not self.busy)
        for w in (self.kind_combo, self.target_combo, self.search, self.cells):
            w.setEnabled(not self.busy and self.method is not None and self.method.template_status == "BOUND")
        for button in self.read_buttons.values():
            button.setEnabled(not self.busy and bool(self.plan_id.text().strip()))
        self.read_view_button.setEnabled(not self.busy and bool(self.report_id.text().strip())
                                         and self._identity(self.views) is not None)
        for button in (self.comparison_button, self.queue_button):
            button.setEnabled(not self.busy and self.experiments is not None)
        for button in self.actions.values():
            button.setEnabled(False)

    def _filter_cells(self, *_):
        previous = self._identity(self.cells)
        rows = self.method.cells if self.method else ()
        kind, target, query = self.kind_combo.currentData(), self.target_combo.currentData(), self.search.text().strip().casefold()
        visible = [c for c in rows if (kind is None or c.scenario_id.startswith(kind + "_"))
                   and (target is None or c.target == target) and (not query or query in c.scenario_id.casefold())]
        self.cells.blockSignals(True)
        self.cells.setSortingEnabled(False)
        self.cells.setRowCount(len(visible))
        for row, cell in enumerate(visible):
            for col, value in enumerate((cell.scenario_id, cell.target, "DOCUMENT_ONLY",
                                        "NOT_PROVIDED / NOT_PROVIDED")):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, (cell.scenario_id, cell.target))
                self.cells.setItem(row, col, item)
        self.cells.resizeColumnsToContents()
        self.cells.clearSelection()
        self.cells.setSortingEnabled(True)
        self.cells.blockSignals(False)
        self.cell_details.clear()
        for row in range(self.cells.rowCount()):
            if self.cells.item(row, 0).data(Qt.ItemDataRole.UserRole) == previous:
                self.cells.selectRow(row)
                break
        self.count_label.setText(
            f"Source template: видно {len(visible)} / {len(rows)} требований. Не actual study coverage."
            if self.method and self.method.template_status == "BOUND"
            else ("Шаблон сценариев NOT_BOUND; фактический план NOT_REGISTERED. Не zero/valid-empty исследование."
                  if self.method else "Source definition не подтверждён; expected inventory NOT_PROVIDED."))
        if rows and not visible:
            self.count_label.setText(self.count_label.text() + " Нет совпадений фильтра; дизайн сохранён.")
        self._controls()

    def _selected_cell(self):
        identity = self._identity(self.cells)
        cell = next((c for c in self.method.cells if (c.scenario_id, c.target) == identity), None) if self.method else None
        self.cell_details.setPlainText(
            "DOCUMENT_ONLY — " + cell.scenario_id + " / " + cell.target +
            "\nDesign cell IDs не project IDs; actual assignments/checkpoints/availability: NOT_PROVIDED.\n" +
            cell.design_json if cell else "")

    def _fill_views(self):
        self.views.blockSignals(True)
        self.views.setSortingEnabled(False)
        rows = self.method.views if self.method else ()
        self.views.setRowCount(len(rows))
        for row, view in enumerate(rows):
            for col, value in enumerate((view.view_id, view.title, view.unit or "UNSPECIFIED",
                                        view.source_binding_status + " / MISSING")):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, view.view_id)
                self.views.setItem(row, col, item)
        self.views.resizeColumnsToContents()
        self.views.clearSelection()
        self.views.setSortingEnabled(True)
        self.views.blockSignals(False)
        self.view_details.clear()

    def _selected_view(self):
        identity = self._identity(self.views)
        view = next((v for v in self.method.views if v.view_id == identity), None) if self.method else None
        self.view_details.setPlainText(
            "DOCUMENT_ONLY — " + view.view_id + " · " + view.title +
            "\nProposed guide binding, не implemented DTO:\n" + view.proposed_binding +
            "\nActual plan/report/results: NOT_PROVIDED; renderer MISSING." if view else "")
        self._controls()

    def refresh(self):
        experiment = self.history.current.experiment_id
        if experiment != self.scope_experiment:
            self.scope_experiment = experiment
            self.plan_id.clear()
            self.report_id.clear()
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("research-context"), experiment)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.plan_snapshot = self.research_rows = self.actual_counts = self.full_design_summary = None
        self.api_details.clear()
        self.state_label.setText("Чтение experiment context и source design; обучения не запущены…")
        self._controls()
        def read():
            experiments = self.client.snapshot("/v1/experiments", force=True)
            if experiments.resource_id != "experiments" or experiments.state != "READY" or experiments.blockers:
                raise ClientError("UI_RESEARCH_CONTEXT_MISMATCH", "Experiment context не подтверждён.")
            return experiments, GeneralizationMethod.from_profile(self.profile_reader())
        self.calls.submit(token, read)

    def _experiment_changed(self, *_):
        experiment = self.experiment_combo.currentData()
        if experiment != self.history.current.experiment_id:
            self.contextChanged.emit(self.history.navigate(
                "S14", experiment_id=experiment, project_id=None, scene_id=None, target=None,
                generation_id=None, source_z=None, physical_anchor=None, filters=(), scroll_position=0))
        self.refresh()

    def _done(self, token, result):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "context":
            self.experiments, self.method = result
            self.experiment_combo.blockSignals(True)
            self.experiment_combo.clear()
            self.experiment_combo.addItem("Эксперимент не выбран", None)
            for item in self.experiments.data["items"]:
                self.experiment_combo.addItem(item["title"] + " [" + item["id"] + "]", item["id"])
            index = self.experiment_combo.findData(token[3])
            self.experiment_combo.setCurrentIndex(index if index >= 0 else 0)
            self.experiment_combo.blockSignals(False)
            self.phase = "BLOCKED_GENERALIZATION_ADAPTER"
            self.state_label.setText("Исходный дизайн доступен; actual research plan/evaluation adapters не подключены.")
            self.environment_label.setText("Namespace: " + self.experiments.environment_kind +
                                           "; исходный дизайн — DOCUMENT_ONLY, не research results.")
            self.source_label.setText(f"P19 v{self.method.source[1]}: {self.method.source[2]}; "
                                      f"SHA256 {self.method.source[3]}; scenario template {self.method.template_status}; "
                                      "template SHA256 NOT_PROVIDED.")
            self.rules.setPlainText(self.method.rules + "\n\nНоминальная стоимость по источнику:\n" + self.method.nominal_cost_json)
            self.questions.setPlainText(self.method.questions)
            self.document.setPlainText(self.method.document)
            self._filter_cells()
            self._fill_views()
        else:
            text, failed = result
            self.phase = "ERROR_GENERALIZATION_API" if failed else "UNSUPPORTED_GENERALIZATION_API"
            self.state_label.setText("Actual plan/folds/lineage/report данные не подтверждены ответом API.")
            self.api_details.setPlainText(text)
        self.availability_label.setText(
            "Actual plan/eligible/runnable/blocked/completed/ETA/full-design summary/transfer results: NOT_PROVIDED.")
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        self.plan_snapshot = self.research_rows = self.actual_counts = self.full_design_summary = None
        if token[0] == "context":
            self.experiments = self.method = None
            self.source_label.clear()
            self.environment_label.setText("Namespace после ошибки не подтверждён.")
            self.rules.clear()
            self.questions.clear()
            self.document.clear()
            self._filter_cells()
            self._fill_views()
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.api_details.setPlainText(view.details)
        self._controls()

    def _read(self, path):
        if self.busy:
            return
        self.serial += 1
        token = ("read", self.serial, self.history.begin_request("research-read"),
                 self.history.current.experiment_id)
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return (path + "\nUI_RESEARCH_ADAPTER_NOT_CONNECTED: ответ получен; typed immutable research/report "
                    "adapter не подключён, claims/values/counts/freeze permission не отображаются.", False)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only запрос известного plan/view ID…")
        self._controls()
        self.calls.submit(token, read)

    def read_plan(self, suffix=""):
        if suffix not in self.read_buttons:
            return
        identity = self.plan_id.text().strip()
        if identity:
            self._read("/v1/generalization-plans/" + quote(identity, safe="") + ("/" + suffix if suffix else ""))

    def read_view(self):
        identity, report = self._identity(self.views), self.report_id.text().strip()
        if identity is not None and report:
            self._read("/v1/reports/" + quote(report, safe="") + "/views/" + quote(identity, safe=""))

    def _navigate(self, screen):
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen))
