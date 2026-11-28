"""Early S03 form: actual source/registry scope, unavailable scientific adapters.

No ranking plan payload, score or installed profile is fabricated by this UI.
"""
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
from .ranking_method import RankingMethod
from .source_inventory import SourceInventoryView


class RankingPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self._closed = False
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S03"))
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
        layout.addWidget(label("S03. Характеристики, калибровка и рейтинг"))
        self.state_label = label("Форма ещё не загружена.")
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
        self.profile_combo.addItem("Установленный qualified ranking profile не предоставлен", None)
        self.profile_combo.setEnabled(False)
        form.addRow("Установленный профиль", self.profile_combo)
        form.addRow("Scope", label("Полный ожидаемый состав проекта; AF488 / AF647 / DAPI независимо."))
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить контекст")
        self.refresh_button.clicked.connect(self.refresh)
        self.inspect_button = QPushButton("Проверить profiles / references")
        self.inspect_button.clicked.connect(self.inspect_scientific_contracts)
        self.run_button = QPushButton("Рассчитать характеристики и рейтинг")
        self.run_button.setEnabled(False)
        self.run_button.setToolTip(
            "RANKING_ADAPTER_NOT_CONNECTED: нет installed profile, model load receipt и plan capability.")
        self.jobs_button = QPushButton("Открыть очередь задач")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        self.window_button = QPushButton("Перейти к Z-окну")
        self.window_button.clicked.connect(lambda: self._navigate("S04"))
        for button in (self.refresh_button, self.inspect_button, self.run_button,
                       self.jobs_button, self.window_button):
            bar.addWidget(button)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        scope_page = QWidget()
        scope_layout = QVBoxLayout(scope_page)
        self.inventory_label = label()
        scope_layout.addWidget(self.inventory_label)
        self.selectors = QTableWidget(0, 3)
        self.selectors.setHorizontalHeaderLabels(["Registered selector", "Source revision", "Channel mapping status"])
        self.selectors.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.selectors.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.selectors.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.selectors.itemSelectionChanged.connect(self._controls)
        scope_layout.addWidget(self.selectors)
        self.open_sources_button = QPushButton("Открыть выбранную сцену / исходники в S02")
        self.open_sources_button.clicked.connect(self.open_sources)
        scope_layout.addWidget(self.open_sources_button)
        self.tabs.addTab(scope_page, "Scope и исходники")
        calibration = QWidget()
        cal_layout = QVBoxLayout(calibration)
        self.calibration_label = label()
        cal_layout.addWidget(self.calibration_label)
        self.method_summary = QPlainTextEdit()
        self.method_summary.setReadOnly(True)
        cal_layout.addWidget(self.method_summary)
        cal_layout.addWidget(label(
            "P02 — документ метода, не установленный профиль и не свидетельство загрузки модели. "
            "Candidate scales/thresholds и CORE subsets из документа здесь не выбираются. "
            "2D area и 3D volume/guard reference различны; CHECK не используется для подбора."))
        self.tabs.addTab(calibration, "Метод и калибровка")
        results = QWidget()
        result_layout = QVBoxLayout(results)
        result_layout.addWidget(label(
            "Q_all / Q_target, S/B/C/D, probe ledger, coverage и score-family hashes "
            "не предоставлены backend. Отсутствующий Q не равен 0; пустой target не получает Q=0. "
            "FULL8/CORE и разные profile hashes не объединяются в один сортируемый рейтинг."))
        row = QHBoxLayout()
        self.revision_input = QLineEdit()
        self.revision_input.textChanged.connect(self._controls)
        self.revision_input.setMaxLength(256)
        self.revision_input.setPlaceholderText("Известный immutable ranking revision ID")
        self.read_revision_button = QPushButton("Прочитать ревизию рейтинга")
        self.read_revision_button.clicked.connect(self.read_revision)
        row.addWidget(self.revision_input)
        row.addWidget(self.read_revision_button)
        result_layout.addLayout(row)
        self.result_details = QPlainTextEdit()
        self.result_details.setReadOnly(True)
        result_layout.addWidget(self.result_details)
        self.tabs.addTab(results, "Рейтинг и доступность API")
        document = QPlainTextEdit()
        document.setReadOnly(True)
        self.document = document
        self.tabs.addTab(document, "Полный P02 — DOCUMENT_ONLY")
        layout.addWidget(label(
            "T14 зависит от T10 и фактического T13 model-load proof. T15 требует разрешения O04 "
            "и допустимой lineage калибровки. Эти gates не подтверждены формой. "
            "Raw Z-окно P03 v0.7 не требует рейтинга; optional object tie имеет отдельную eligibility."))
        self._controls()

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        self.refresh_button.setEnabled(not self.busy)
        self.inspect_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.read_revision_button.setEnabled(not self.busy and bool(self.revision_input.text().strip()))
        self.run_button.setEnabled(False)
        selected = self.inventory is not None
        self.window_button.setEnabled(selected and not self.busy)
        self.open_sources_button.setEnabled(selected and not self.busy)
        self.jobs_button.setEnabled(not self.busy)

    def refresh(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if project != self.scope_project:
            self.scope_project = project
            self.inventory = None
            self.environment_label.setText("Namespace scope нового проекта ещё не подтверждён.")
            self.selectors.setRowCount(0)
            self.inventory_label.setText("Для нового проекта source inventory ещё не загружен.")
            self.result_details.clear()
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("ranking-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение зарегистрированного scope и закреплённого P02…")
        self._controls()
        self.calls.submit(token, lambda: self._read_context(project))

    def _read_context(self, project):
        projects = self.client.snapshot("/v1/projects", force=True)
        if projects.resource_id != "projects":
            raise ClientError("UI_RANKING_CONTEXT_MISMATCH", "Неверный project collection.")
        method = RankingMethod.from_profile(self.profile_reader())
        inventory = None
        if project in {row["id"] for row in projects.data["items"]}:
            source = self.client.snapshot("/v1/projects/" + quote(project, safe="") + "/sources", force=True)
            if source.revision != projects.revision:
                raise ClientError("UI_SNAPSHOT_CONFLICT", "Реестр изменился между чтениями; обновите контекст.")
            inventory = SourceInventoryView.parse(source, project_id=project,
                                                  environment_kind=projects.environment_kind)
        return projects, inventory, method

    def _project_changed(self, *_):
        if self._closed:
            return
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            context = self.history.navigate("S03", project_id=project)
            self.contextChanged.emit(context)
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
                "SYNTHETIC — тестовые декларации, не научные результаты. P02 — DOCUMENT_ONLY."
                if self.projects.environment_kind == "SYNTHETIC" else
                "Namespace scope: " + self.projects.environment_kind + "; P02 — DOCUMENT_ONLY.")
            self.phase = "BLOCKED_PROFILE"
            self.state_label.setText(
                "Scope доступен; научный ranking adapter / installed profile не подключён.")
            self.source_label.setText(
                "P02 v2.1: " + self.method.document_status + "\nSHA256: " + self.method.source_sha256 +
                "\nДокумент не является квалификацией текущего расчёта.")
            self.calibration_label.setText(self.method.calibration_question)
            self.method_summary.setPlainText(
                "DOCUMENT_ONLY stages:\n" + "\n".join(self.method.stages) +
                "\n\nFULL8 reference probes — не executed:\n" + "\n".join(self.method.probes) +
                "\n\nExternal historical evidence в P02 не является результатом текущего проекта.")
            self.document.setPlainText(self.method.document_json)
            self.selectors.setRowCount(0)
            if self.inventory is None:
                self.inventory_label.setText("Проект не выбран или отсутствует; expected scope не установлен.")
            else:
                data = self.inventory.snapshot.data
                self.inventory_label.setText(
                    f"Registration: {data['registration_status']}; expected scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. Это декларации, не выполненные probes.")
                self.selectors.setRowCount(len(self.inventory.selectors))
                for row, selector in enumerate(self.inventory.selectors):
                    data = selector.to_dict()
                    mapping = "; ".join(k + "=" + v["status"] for k, v in data["channel_mapping"].items())
                    for column, cell in enumerate((data["id"], data["source_revision_id"], mapping)):
                        self.selectors.setItem(row, column, QTableWidgetItem(cell))
                self.selectors.resizeColumnsToContents()
        else:
            details, read_error = result
            self.phase = "ERROR" if read_error else "UNSUPPORTED"
            self.result_details.setPlainText(details)
            self.state_label.setText(
                "Ошибка read-only запроса scientific API; результат не подтверждён." if read_error else
                "Научный API не подключён; результат или installed profile не получен.")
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
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.result_details.setPlainText(view.details)
        self._controls()

    def _read_unconnected(self, paths):
        messages, read_error = [], False
        for path in paths:
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                read_error = read_error or error.status != 501
                view = ErrorPresentation.from_error(error)
                messages.append(path + "\n" + view.heading + "\n" + view.details)
            else:
                messages.append(path + "\nUI_RANKING_ADAPTER_NOT_CONNECTED: "
                                "ответ получен, но scientific collection/revision adapter не подключён.")
        return "\n\n".join(messages), read_error

    def _inspect(self, paths):
        if self._closed:
            return
        if self.busy:
            return
        self.serial += 1
        token = ("scientific-read", self.serial,
                 self.history.begin_request("ranking-scientific"), self.history.current.project_id)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка доступности scientific API…")
        self._controls()
        self.calls.submit(token, lambda: self._read_unconnected(paths))

    def inspect_scientific_contracts(self):
        if self._closed:
            return
        self._inspect(("/v1/profiles", "/v1/references"))

    def read_revision(self):
        if self._closed:
            return
        identity = self.revision_input.text().strip()
        if identity:
            self._inspect(("/v1/ranking-revisions/" + quote(identity, safe=""),))

    def _navigate(self, screen_id):
        if self._closed:
            return
        self.navigateRequested.emit(self.history.navigate(screen_id))

    def open_sources(self):
        if self._closed:
            return
        project = self.history.current.project_id
        if project is None:
            return
        changes = {}
        row = self.selectors.currentRow()
        if self.inventory is not None and 0 <= row < len(self.inventory.selectors):
            changes.update(scene_id=self.inventory.selectors[row].to_dict()["id"],
                           source_z=None, physical_anchor=None, generation_id=None, scroll_position=0)
        self.navigateRequested.emit(self.history.navigate("S02", **changes))

    def closeEvent(self, event):
        # Fence this view only; already admitted reads still drain normally.
        self._closed = True
        self.active = None
        self.setEnabled(False)
        super().closeEvent(event)
