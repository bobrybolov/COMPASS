"""S12 report requirements and actual GET availability; no illustrative chart results."""
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .platform_panel import label
from .report_method import ReportMethod
from .runtime_panel import table


class ReportPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S12"))
        self.profile_reader = SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.active, self.busy = 0, None, False
        self.phase = "NOT_LOADED"
        self.projects = self.method = None
        self.scope_project = None
        self.report_snapshot = self.view_payload = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("S12. Отчёт одного проекта"))
        self.state_label = label("Report/source context ещё не запрошен.")
        self.environment_label = label("Namespace не подтверждён.")
        self.availability_label = label("Actual report snapshot/coverage/generation: NOT_PROVIDED.")
        self.source_label = label()
        for w in (self.state_label, self.environment_label, self.availability_label, self.source_label):
            layout.addWidget(w)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект отчёта", self.project_combo)
        self.arm_combo = QComboBox()
        self.arm_combo.addItem("Основной C по определению; actual model/arm assignment NOT_PROVIDED", None)
        self.arm_combo.setEnabled(False)
        form.addRow("Модель / arm snapshot", self.arm_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить source context")
        self.refresh_button.clicked.connect(self.refresh)
        self.measurements_button = QPushButton("Измерения в S11")
        self.measurements_button.clicked.connect(lambda: self._navigate("S11"))
        self.experiment_button = QPushButton("Сравнение проектов в S13")
        self.experiment_button.clicked.connect(lambda: self._navigate("S13"))
        for b in (self.refresh_button, self.measurements_button, self.experiment_button):
            bar.addWidget(b)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        catalogue_page = QWidget()
        catalogue_layout = QVBoxLayout(catalogue_page)
        catalogue_layout.addWidget(label(
            "DOCUMENT_ONLY — все G01–G70 ожидаются по источнику; наличие строки ниже не означает "
            "готовый график, report snapshot, данные или coverage. Все renderers MISSING."))
        row = QHBoxLayout()
        self.group_combo = QComboBox()
        self.group_combo.currentIndexChanged.connect(self._filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Поиск ID/названия в source catalogue")
        self.search.textChanged.connect(self._filter)
        row.addWidget(self.group_combo)
        row.addWidget(self.search)
        catalogue_layout.addLayout(row)
        self.count_label = label()
        catalogue_layout.addWidget(self.count_label)
        self.views = table(["ID", "Ожидаемый вид", "Единицы по источнику", "Binding status", "Renderer / actual data"])
        self.views.itemSelectionChanged.connect(self._selected)
        catalogue_layout.addWidget(self.views, 2)
        self.binding_details = QPlainTextEdit()
        self.binding_details.setReadOnly(True)
        catalogue_layout.addWidget(self.binding_details, 2)
        self.tabs.addTab(catalogue_page, "70 требований / proposed bindings")
        rule_page = QWidget()
        rules = QVBoxLayout(rule_page)
        self.rules = QPlainTextEdit()
        self.rules.setReadOnly(True)
        rules.addWidget(self.rules)
        self.tabs.addTab(rule_page, "Snapshot / offline / ограничения")
        api_page = QWidget()
        api = QVBoxLayout(api_page)
        self.report_id = QLineEdit()
        self.report_id.setMaxLength(256)
        self.report_id.setPlaceholderText("Известный immutable report ID; наличие не подтверждено")
        self.report_id.textChanged.connect(self._controls)
        self.read_report_button = QPushButton("Прочитать report snapshot")
        self.read_report_button.clicked.connect(self.read_report)
        self.read_view_button = QPushButton("Прочитать выбранный view ID")
        self.read_view_button.clicked.connect(self.read_view)
        row = QHBoxLayout()
        row.addWidget(self.report_id)
        row.addWidget(self.read_report_button)
        row.addWidget(self.read_view_button)
        api.addLayout(row)
        self.api_details = QPlainTextEdit()
        self.api_details.setReadOnly(True)
        api.addWidget(self.api_details)
        self.tabs.addTab(api_page, "Read-only report/view API")
        self.document = QPlainTextEdit()
        self.document.setReadOnly(True)
        self.tabs.addTab(self.document, "P11 — DOCUMENT_ONLY")
        self.actions = {}
        row = QHBoxLayout()
        for key, title in (("plan", "Сформировать snapshot"), ("open", "Открыть actual график/строки"),
                           ("html", "Экспорт HTML и таблиц"), ("figure", "Экспорт графика")):
            b = QPushButton(title)
            b.setEnabled(False)
            b.setToolTip("REPORT_ADAPTER_NOT_CONNECTED: actual immutable report/view DTO и export capability отсутствуют.")
            self.actions[key] = b
            row.addWidget(b)
        layout.addLayout(row)
        layout.addWidget(label(
            "Чтение report не запускает inference/измерения. Unknown/501/error не означает «report ещё не создан» "
            "или нулевые данные. Old snapshots, missing/zero/partial/stale требуют actual backend evidence."))
        self._controls()

    @property
    def selected_view_id(self):
        row = self.views.currentRow()
        item = self.views.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None

    def _controls(self):
        for w in (self.refresh_button, self.project_combo, self.report_id, self.group_combo, self.search):
            w.setEnabled(not self.busy)
        self.views.setEnabled(not self.busy)
        self.read_report_button.setEnabled(not self.busy and bool(self.report_id.text().strip()))
        self.read_view_button.setEnabled(not self.busy and bool(self.report_id.text().strip())
                                         and self.selected_view_id is not None)
        for b in (self.measurements_button, self.experiment_button):
            b.setEnabled(not self.busy and self.projects is not None)
        for b in self.actions.values():
            b.setEnabled(False)

    def _filter(self, *_):
        previous = self.selected_view_id
        self.views.blockSignals(True)
        self.views.setSortingEnabled(False)
        self.views.setRowCount(0)
        rows = () if self.method is None else self.method.views
        query, group = self.search.text().strip().casefold(), self.group_combo.currentData()
        visible = [v for v in rows if (group is None or v.group_id == group)
                   and (not query or query in (v.view_id + " " + v.title).casefold())]
        self.views.setRowCount(len(visible))
        for row, view in enumerate(visible):
            for column, value in enumerate((view.view_id, view.title,
                    view.unit if view.unit is not None else "Не указаны [UNSPECIFIED]",
                    view.source_binding_status, "MISSING / NOT_PROVIDED")):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, view.view_id)
                self.views.setItem(row, column, item)
        self.views.resizeColumnsToContents()
        self.views.clearSelection()
        self.views.setSortingEnabled(True)
        self.views.blockSignals(False)
        self.binding_details.clear()
        for row in range(self.views.rowCount()):
            if self.views.item(row, 0).data(Qt.ItemDataRole.UserRole) == previous:
                self.views.selectRow(row)
                break
        self.count_label.setText(
            (f"Source requirements: видно {len(visible)} / {len(rows)}. Это не completed/expected report coverage."
             if self.method is not None else "Source catalogue не подтверждён; expected inventory NOT_PROVIDED.")
            + (" Нет совпадений фильтра; source inventory сохранён." if not visible and rows else ""))
        self._controls()

    def _selected(self):
        identity = self.selected_view_id
        view = next((v for v in self.method.views if v.view_id == identity), None) if self.method else None
        self.binding_details.setPlainText(
            "DOCUMENT_ONLY — " + view.view_id + " · " + view.title +
            "\nГруппа: " + view.group_title + "\nЕдиницы по источнику: " +
            (view.unit if view.unit is not None else "UNSPECIFIED") +
            "\nSource binding: " + view.source_binding_status +
            "\nProposed guide binding (не implemented DTO):\n" + view.proposed_binding +
            "\n\nОграничение: " + view.limitation +
            "\nActual report generation/payload/values/coverage: NOT_PROVIDED. Renderer MISSING."
            if view else "")
        self._controls()

    def refresh(self):
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.report_id.clear()
            self.api_details.clear()
            self.environment_label.setText("Namespace нового проекта ещё не подтверждён.")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("report-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.report_snapshot = self.view_payload = None
        self.state_label.setText("Чтение project context и pinned report catalogue…")
        self._controls()
        def read():
            projects = self.client.snapshot("/v1/projects", force=True)
            if projects.resource_id != "projects" or projects.state != "READY" or projects.blockers:
                raise ClientError("UI_REPORT_CONTEXT_MISMATCH", "Project context не подтверждён.")
            return projects, ReportMethod.from_profile(self.profile_reader())
        self.calls.submit(token, read)

    def _project_changed(self, *_):
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S12", project_id=project))
        self.refresh()

    def _done(self, token, result):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if token[0] == "context":
            self.projects, self.method = result
            self.project_combo.blockSignals(True)
            self.project_combo.clear()
            self.project_combo.addItem("Проект не выбран", None)
            for p in self.projects.data["items"]:
                self.project_combo.addItem(p["title"] + " [" + p["id"] + "]", p["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.group_combo.blockSignals(True)
            self.group_combo.clear()
            self.group_combo.addItem("Все 15 групп по источнику", None)
            for identity, title in self.method.groups:
                self.group_combo.addItem(title, identity)
            self.group_combo.blockSignals(False)
            self.phase = "BLOCKED_REPORT_ADAPTER"
            self.state_label.setText("Source/project context доступен; actual report/view/export adapters не подключены.")
            self.environment_label.setText("Namespace: " + self.projects.environment_kind +
                                           "; source views — DOCUMENT_ONLY, не report results.")
            report_source = next(x for x in self.method.sources if x[0] == "P11")
            self.source_label.setText(
                f"P11 v{report_source[1]}: {report_source[2]}; SHA256: {report_source[3]}. "
                "Guide/inventory hashes проверены; typed bindings остаются предложениями.")
            self.rules.setPlainText(self.method.rules)
            self.document.setPlainText(self.method.documents[1])
            self._filter()
        else:
            details, failed = result
            self.phase = "ERROR_REPORT_API" if failed else "UNSUPPORTED_REPORT_API"
            self.state_label.setText("Report/view API не подтвердил наличие snapshot или рассчитанные данные.")
            self.api_details.setPlainText(details)
        self.availability_label.setText(
            "Actual report snapshot/generation/payload/units/coverage: NOT_PROVIDED. "
            "70 source requirements не означают готовый report.")
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        self.report_snapshot = self.view_payload = None
        if token[0] == "context":
            self.projects = self.method = None
            self.source_label.clear()
            self.environment_label.setText("Namespace после ошибки не подтверждён.")
            self.rules.clear()
            self.document.clear()
            self._filter()
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.api_details.setPlainText(view.details)
        self._controls()

    def _read(self, kind, report_id, view_id=None):
        if self.busy or not report_id:
            return
        self.serial += 1
        token = (kind, self.serial, self.history.begin_request("report-read"), self.history.current.project_id)
        path = "/v1/reports/" + quote(report_id, safe="")
        if view_id is not None:
            path += "/views/" + quote(view_id, safe="")
        def read():
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                return path + "\n" + view.heading + "\n" + view.details, error.status != 501
            return path + "\nUI_REPORT_ADAPTER_NOT_CONNECTED: ответ получен; typed immutable report/view "                           "adapter не подключён, никакие numeric/chart данные не отображаются.", False
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only запрос known report/view ID…")
        self._controls()
        self.calls.submit(token, read)

    def read_report(self):
        self._read("report-read", self.report_id.text().strip())

    def read_view(self):
        identity = self.selected_view_id
        if identity is not None:
            self._read("view-read", self.report_id.text().strip(), identity)

    def _navigate(self, screen):
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen))
