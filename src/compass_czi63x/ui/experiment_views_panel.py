"""S13 source views and known immutable comparison/report reads, no aggregation."""
from urllib.parse import quote

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .experiment_comparison_method import ExperimentComparisonMethod
from .foundation_client import ClientError
from .platform_panel import label
from .runtime_panel import table


class ExperimentViewsPanel(QWidget):
    def __init__(self, client, *, source_reader, history=None, parent=None):
        super().__init__(parent)
        self.client, self.source_reader = client, source_reader
        self.history = history or ContextHistory(NavigationContext("S13"))
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.active, self.busy = 0, None, False
        self.phase, self.method, self.scope_experiment = "NOT_LOADED", None, None
        self.comparison_snapshot = self.view_payload = self.metric_rows = self.contrasts = None
        layout = QVBoxLayout(self)
        self.state_label = label("Источник и доступность comparison ещё не запрошены.")
        self.context_label = label("Actual comparison generation/coverage/values: NOT_PROVIDED.")
        self.source_label = label()
        for w in (self.state_label, self.context_label, self.source_label):
            layout.addWidget(w)
        layout.addWidget(label(
            "DOCUMENT_ONLY — E01–E20: исходные требования и proposed bindings. "
            "Ни одна строка не означает рассчитанный график, подтверждённый frozen C или сопоставимость."))
        row = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить источник comparison")
        self.refresh_button.clicked.connect(self.refresh)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск E ID / названия в source inventory")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.refresh_button)
        row.addWidget(self.search)
        layout.addLayout(row)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        view_page = QWidget()
        vl = QVBoxLayout(view_page)
        self.count_label = label()
        vl.addWidget(self.count_label)
        self.views = table(["ID", "Ожидаемый вид", "Единицы", "Renderer / actual data", "Source binding"])
        self.views.itemSelectionChanged.connect(self._selected)
        vl.addWidget(self.views, 2)
        self.binding_details = QPlainTextEdit()
        self.binding_details.setReadOnly(True)
        vl.addWidget(self.binding_details, 2)
        self.tabs.addTab(view_page, "20 source требований")
        rules_page = QWidget()
        rl = QVBoxLayout(rules_page)
        self.rules = QPlainTextEdit()
        self.rules.setReadOnly(True)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        rl.addWidget(self.rules, 3)
        rl.addWidget(self.questions, 2)
        self.tabs.addTab(rules_page, "Common C / domains / ограничения")
        api_page = QWidget()
        al = QVBoxLayout(api_page)
        self.comparison_id = QLineEdit()
        self.comparison_id.setMaxLength(256)
        self.comparison_id.setPlaceholderText("Известный immutable comparison ID; наличие/принадлежность не подтверждены")
        self.comparison_id.textChanged.connect(self._controls)
        self.report_id = QLineEdit()
        self.report_id.setMaxLength(256)
        self.report_id.setPlaceholderText("Известный report ID; actual report snapshot NOT_PROVIDED")
        self.report_id.textChanged.connect(self._controls)
        row = QHBoxLayout()
        self.read_comparison_button = QPushButton("Прочитать comparison snapshot")
        self.read_comparison_button.clicked.connect(self.read_comparison)
        row.addWidget(self.comparison_id)
        row.addWidget(self.read_comparison_button)
        al.addLayout(row)
        row = QHBoxLayout()
        self.read_view_button = QPushButton("Прочитать выбранный E-view")
        self.read_view_button.clicked.connect(self.read_view)
        row.addWidget(self.report_id)
        row.addWidget(self.read_view_button)
        al.addLayout(row)
        self.api_details = QPlainTextEdit()
        self.api_details.setReadOnly(True)
        al.addWidget(self.api_details)
        self.tabs.addTab(api_page, "Read-only actual API")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "P12 — proposal source")
        form = QFormLayout()
        self.metric_combo = QComboBox()
        self.metric_combo.addItem("Actual qualified metric catalogue NOT_PROVIDED", None)
        self.target_combo = QComboBox()
        self.target_combo.addItem("Actual comparison target scope NOT_PROVIDED", None)
        self.contrast_combo = QComboBox()
        self.contrast_combo.addItems(["difference / fold / log2fold — actual domain permission NOT_PROVIDED"])
        for title, w in (("Метрика", self.metric_combo), ("Target", self.target_combo), ("Контраст", self.contrast_combo)):
            w.setEnabled(False)
            form.addRow(title, w)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.actions = {}
        for key, title in (("compare", "Сформировать comparison"), ("report", "Сформировать immutable report"),
                           ("apply", "Применить принятый common C"), ("export", "Экспорт comparison")):
            button = QPushButton(title)
            button.setEnabled(False)
            button.setToolTip("ACTUAL_COMPARISON_ADAPTER_NOT_CONNECTED: нет проверенных inputs/generation/capability.")
            self.actions[key] = button
            row.addWidget(button)
        layout.addLayout(row)
        layout.addWidget(label(
            "Один project = biological n; нет p/SEM/CI из объектов/сцен. "
            "Unknown/501/error не означает отсутствие metric rows, нулевые значения или valid-empty. "
            "Source filters не меняют scientific cohort и не запускают перерасчёт."))
        self._controls()

    @property
    def selected_view_id(self):
        row = self.views.currentRow()
        item = self.views.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None

    def _controls(self):
        for w in (self.refresh_button, self.search, self.views, self.comparison_id, self.report_id):
            w.setEnabled(not self.busy)
        self.read_comparison_button.setEnabled(not self.busy and bool(self.comparison_id.text().strip()))
        self.read_view_button.setEnabled(not self.busy and bool(self.report_id.text().strip())
                                         and self.selected_view_id is not None)
        for b in self.actions.values():
            b.setEnabled(False)

    def _filter(self, *_):
        previous = self.selected_view_id
        rows = self.method.views if self.method else ()
        query = self.search.text().strip().casefold()
        visible = [v for v in rows if not query or query in (v.view_id + " " + v.title).casefold()]
        self.views.blockSignals(True)
        self.views.setSortingEnabled(False)
        self.views.setRowCount(len(visible))
        for row, view in enumerate(visible):
            for col, value in enumerate((view.view_id, view.title, view.unit if view.unit is not None else "UNSPECIFIED",
                                        "MISSING / NOT_PROVIDED", view.source_binding_status)):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, view.view_id)
                self.views.setItem(row, col, item)
        self.views.resizeColumnsToContents()
        self.views.clearSelection()
        self.views.setSortingEnabled(True)
        self.views.blockSignals(False)
        self.binding_details.clear()
        for row in range(self.views.rowCount()):
            if self.views.item(row, 0).data(Qt.ItemDataRole.UserRole) == previous:
                self.views.selectRow(row)
                break
        self.count_label.setText(f"Source requirements: видно {len(visible)} / {len(rows)}. Не actual experiment coverage."
                                if self.method else "Source inventory не подтверждён; expected requirements NOT_PROVIDED.")
        if rows and not visible:
            self.count_label.setText(self.count_label.text() + " Нет совпадений фильтра; source inventory сохранён.")
        self._controls()

    def _selected(self):
        identity = self.selected_view_id
        view = next((v for v in self.method.views if v.view_id == identity), None) if self.method else None
        self.binding_details.setPlainText(
            "DOCUMENT_ONLY — " + view.view_id + " · " + view.title +
            "\nSource unit: " + (view.unit if view.unit is not None else "UNSPECIFIED") +
            "\nProposed guide binding (не implemented DTO):\n" + view.proposed_binding +
            "\nActual comparison/project metric rows/contrast/coverage: NOT_PROVIDED; renderer MISSING."
            if view else "")
        self._controls()

    def refresh(self):
        experiment = self.history.current.experiment_id
        if experiment != self.scope_experiment:
            self.scope_experiment = experiment
            self.comparison_id.clear()
            self.report_id.clear()
        self.comparison_snapshot = self.view_payload = self.metric_rows = self.contrasts = None
        self.api_details.clear()
        self.serial += 1
        token = ("source", self.serial, self.history.begin_request("experiment-view-source"), experiment)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение pinned comparison source; scientific aggregation не запускается…")
        self.context_label.setText("Эксперимент: " + (experiment or "не выбран") +
                                   "; actual comparison generation/coverage/values NOT_PROVIDED.")
        self._controls()
        self.calls.submit(token, lambda: ExperimentComparisonMethod.from_profile(self.source_reader()))

    def _done(self, token, result):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "source":
            self.method = result
            self.phase = "BLOCKED_COMPARISON_ADAPTER"
            self.state_label.setText("Source E01–E20 доступен; actual comparison/report adapters не подключены.")
            self.source_label.setText(f"P12 v{self.method.source[1]}: {self.method.source[2]}; SHA256 {self.method.source[3]}. "
                                      "Guide/inventory hashes проверены; source bindings остаются proposed.")
            self.rules.setPlainText(self.method.rules)
            self.questions.setPlainText(self.method.questions)
            self.document.setPlainText(self.method.document)
            self._filter()
        else:
            text, failed = result
            self.phase = "ERROR_COMPARISON_API" if failed else "UNSUPPORTED_COMPARISON_API"
            self.state_label.setText("API не подтвердил comparison snapshot, qualified metrics или report data.")
            self.api_details.setPlainText(text)
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        self.comparison_snapshot = self.view_payload = self.metric_rows = self.contrasts = None
        if token[0] == "source":
            self.method = None
            self.source_label.clear()
            self.rules.clear()
            self.questions.clear()
            self.document.clear()
            self._filter()
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.api_details.setPlainText(view.details)
        self._controls()

    def _read(self, path):
        if self.busy:
            return
        self.serial += 1
        token = ("read", self.serial, self.history.begin_request("experiment-view-read"),
                 self.history.current.experiment_id)
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return (path + "\nUI_EXPERIMENT_ADAPTER_NOT_CONNECTED: ответ получен; typed immutable comparison/report "
                    "adapter отсутствует. Values, contrasts, coverage и common-model acceptance не отображаются.", False)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only запрос известного comparison/view ID…")
        self._controls()
        self.calls.submit(token, read)

    def read_comparison(self):
        identity = self.comparison_id.text().strip()
        if identity:
            self._read("/v1/experiment-comparisons/" + quote(identity, safe=""))

    def read_view(self):
        identity, report = self.selected_view_id, self.report_id.text().strip()
        if identity is not None and report:
            self._read("/v1/reports/" + quote(report, safe="") + "/views/" + quote(identity, safe=""))
