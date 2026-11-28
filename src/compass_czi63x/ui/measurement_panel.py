"""S11 registered context and generation-qualified API availability, no metric fabrication."""
from pathlib import Path
from urllib.parse import quote
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, SourceProfileHTTPReader
from .measurement_method import MeasurementMethod
from .platform_panel import label
from .source_inventory import SourceInventoryView


class MeasurementPanel(QWidget):
    contextChanged = Signal(object)
    navigateRequested = Signal(object)

    def __init__(self, client, *, root, expected_fingerprint, expected_project_id,
                 history=None, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S11"))
        self.profile_reader = SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.active, self.busy = 0, None, False
        self.phase = "NOT_LOADED"
        self.scope_project = None
        self.projects = self.inventory = self.method = None
        self.metric_rows = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("S11. Измерения, QC и кандидаты ошибок"))
        self.state_label = label("Контекст измерений ещё не запрошен.")
        self.environment_label = label("Namespace не подтверждён.")
        self.source_label = label()
        self.availability_label = label(
            "Actual metric/object/QC rows, numeric/eligible/expected counts и denominator: NOT_PROVIDED.")
        for widget in (self.state_label, self.environment_label, self.source_label, self.availability_label):
            layout.addWidget(widget)
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        form.addRow("Проект — одно biological n", self.project_combo)
        self.target_combo = QComboBox()
        self.target_combo.addItem("Actual target/arm filters недоступны без typed ledger", None)
        self.target_combo.setEnabled(False)
        form.addRow("Фильтр actual metric/target/arm", self.target_combo)
        layout.addLayout(form)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить source context")
        self.refresh_button.clicked.connect(self.refresh)
        self.scene_button = QPushButton("Контекст сцены в S07")
        self.scene_button.clicked.connect(lambda: self._navigate("S07"))
        self.jobs_button = QPushButton("Задачи / контрасты в S10")
        self.jobs_button.clicked.connect(lambda: self._navigate("S10"))
        self.report_button = QPushButton("Отчёт в S12")
        self.report_button.clicked.connect(lambda: self._navigate("S12"))
        for b in (self.refresh_button, self.scene_button, self.jobs_button, self.report_button):
            bar.addWidget(b)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        source_page = QWidget()
        source_layout = QVBoxLayout(source_page)
        self.scope_label = label()
        source_layout.addWidget(self.scope_label)
        self.scope_details = QPlainTextEdit()
        self.scope_details.setReadOnly(True)
        source_layout.addWidget(self.scope_details)
        self.tabs.addTab(source_page, "Source scope / availability")
        family_page = QWidget()
        family_layout = QVBoxLayout(family_page)
        family_layout.addWidget(label(
            "DOCUMENT_ONLY — определения семейств, не таблица рассчитанных метрик. "
            "Ниже нет numeric values или измеренного покрытия."))
        self.family_combo = QComboBox()
        self.family_combo.currentIndexChanged.connect(self._family_selected)
        family_layout.addWidget(self.family_combo)
        self.family_details = QPlainTextEdit()
        self.family_details.setReadOnly(True)
        family_layout.addWidget(self.family_details)
        self.tabs.addTab(family_page, "Определения метрик / QC")
        gate_page = QWidget()
        gates = QVBoxLayout(gate_page)
        self.support_rules = QPlainTextEdit()
        self.support_rules.setReadOnly(True)
        self.questions = QPlainTextEdit()
        self.questions.setReadOnly(True)
        gates.addWidget(self.support_rules, 2)
        gates.addWidget(self.questions, 1)
        self.tabs.addTab(gate_page, "Support / null / O gates")
        api_page = QWidget()
        api = QVBoxLayout(api_page)
        self.generation_id = QLineEdit()
        self.generation_id.setMaxLength(256)
        self.generation_id.setPlaceholderText("Известный generation ID; не подтверждает наличие результатов")
        self.generation_id.textChanged.connect(self._controls)
        self.read_generation_button = QPushButton("Прочитать generation / measurements / objects / QC / candidates")
        self.read_generation_button.clicked.connect(self.read_generation)
        row = QHBoxLayout()
        row.addWidget(self.generation_id)
        row.addWidget(self.read_generation_button)
        api.addLayout(row)
        self.object_key = QLineEdit()
        self.object_key.setMaxLength(512)
        self.object_key.setPlaceholderText("Известный generation/arm-qualified object key; равные label IDs не identity")
        self.object_key.textChanged.connect(self._controls)
        self.read_object_button = QPushButton("Прочитать object evidence")
        self.read_object_button.clicked.connect(self.read_object)
        row = QHBoxLayout()
        row.addWidget(self.object_key)
        row.addWidget(self.read_object_button)
        api.addLayout(row)
        self.api_details = QPlainTextEdit()
        self.api_details.setReadOnly(True)
        api.addWidget(self.api_details)
        self.tabs.addTab(api_page, "Read-only generation API")
        self.documents = []
        for source_id in ("P10", "P11", "P13", "P14", "P15", "P16", "P17"):
            widget = QPlainTextEdit()
            widget.setReadOnly(True)
            self.documents.append(widget)
            self.tabs.addTab(widget, source_id + " — DOCUMENT_ONLY")
        row = QHBoxLayout()
        self.actions = {}
        for key, title in (("measure", "Рассчитать измерения"), ("guard", "Показать actual guard"),
                           ("candidate", "Открыть actual candidate"), ("export", "Экспортировать таблицу")):
            b = QPushButton(title)
            b.setEnabled(False)
            b.setToolTip("MEASUREMENT_ADAPTER_NOT_CONNECTED: typed ledger/domain/object/evidence и plan/capability отсутствуют.")
            self.actions[key] = b
            row.addWidget(b)
        layout.addLayout(row)
        layout.addWidget(label(
            "Отсутствие inference не является valid-empty. Отрицательный net сохраняется; null требует reason/support/denominator. "
            "QC FAIL и candidate не удаляют сцены/маски и не меняют expected cohort; без GT candidate не является подтверждённой ошибкой."))
        self._controls()

    def _controls(self):
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        self.generation_id.setEnabled(not self.busy)
        self.object_key.setEnabled(not self.busy)
        self.read_generation_button.setEnabled(not self.busy and bool(self.generation_id.text().strip()))
        self.read_object_button.setEnabled(not self.busy and bool(self.generation_id.text().strip())
                                           and bool(self.object_key.text().strip()))
        for b in (self.scene_button, self.report_button):
            b.setEnabled(not self.busy and self.inventory is not None)
        self.jobs_button.setEnabled(not self.busy)
        for b in self.actions.values():
            b.setEnabled(False)

    def refresh(self):
        project = self.history.current.project_id
        if project != self.scope_project:
            self.inventory = None
            self.scope_details.clear()
            self.api_details.clear()
            self.object_key.clear()
            self.scope_project = project
            self.environment_label.setText("Namespace нового scope не подтверждён.")
        self.generation_id.setText(self.history.current.generation_id or "")
        self.serial += 1
        token = ("context", self.serial, self.history.begin_request("measurement-context"), project)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.metric_rows = None
        self.state_label.setText("Чтение source context и закреплённых measurement/QC определений…")
        self._controls()
        def read():
            projects = self.client.snapshot("/v1/projects", force=True)
            if projects.resource_id != "projects" or projects.state != "READY" or projects.blockers:
                raise ClientError("UI_MEASUREMENT_CONTEXT_MISMATCH", "Не подтверждён project collection.")
            method = MeasurementMethod.from_profile(self.profile_reader())
            inventory = None
            if project in {row["id"] for row in projects.data["items"]}:
                source = self.client.snapshot("/v1/projects/" + quote(project, safe="") + "/sources", force=True)
                if source.revision != projects.revision:
                    raise ClientError("UI_SNAPSHOT_CONFLICT", "Реестр изменился; обновите контекст.")
                inventory = SourceInventoryView.parse(source, project_id=project,
                                                       environment_kind=projects.environment_kind)
            return projects, inventory, method
        self.calls.submit(token, read)

    def _project_changed(self, *_):
        project = self.project_combo.currentData()
        if project != self.history.current.project_id:
            self.contextChanged.emit(self.history.navigate("S11", project_id=project))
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
            self.project_combo.addItem("Проект не выбран", None)
            for p in self.projects.data["items"]:
                self.project_combo.addItem(p["title"] + " [" + p["id"] + "]", p["id"])
            index = self.project_combo.findData(token[3])
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
            self.project_combo.blockSignals(False)
            self.phase = "BLOCKED_MEASUREMENT_ADAPTER"
            self.state_label.setText("Source context доступен; measurement/domain/QC adapters не подключены.")
            self.environment_label.setText("Namespace source context: " + self.projects.environment_kind +
                                           "; определения — DOCUMENT_ONLY, не результаты измерений.")
            self.source_label.setText("\n".join(
                f"{name} v{rev}: {status}; SHA256: {sha}" for name, rev, status, sha in self.method.sources))
            self.family_combo.blockSignals(True)
            self.family_combo.clear()
            self.family_combo.addItems([name for name, _ in self.method.families])
            self.family_combo.blockSignals(False)
            self._family_selected()
            self.support_rules.setPlainText(self.method.support_rules)
            self.questions.setPlainText(self.method.questions)
            for widget, document in zip(self.documents, self.method.documents):
                widget.setPlainText(document)
            if self.inventory is None:
                self.scope_label.setText("Project/source scope не установлен; измерения и expected metric denominator неизвестны.")
                self.scope_details.clear()
            else:
                data = self.inventory.snapshot.data
                self.scope_label.setText(
                    f"Source registration={data['registration_status']}; expected source scope known={data['expected_scope_known']}; "
                    f"read verification={data['read_verification']}. Это не inference/metric coverage.")
                self.scope_details.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            details, failed = result
            self.phase = "ERROR_MEASUREMENT_API" if failed else "UNSUPPORTED_MEASUREMENT_API"
            self.state_label.setText("Measurement/object API не подтвердил результат или physical identity.")
            self.api_details.setPlainText(details)
        self.availability_label.setText(
            "Actual metric/object/QC rows, numeric/eligible/expected counts, denominator/support: NOT_PROVIDED. "
            "Нет таблицы результатов; это не 0 объектов или valid-empty.")
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        if not self.history.accepts(token[2]):
            self._controls()
            return
        self.phase = "ERROR"
        self.metric_rows = None
        if token[0] == "context":
            self.inventory = self.method = None
            self.scope_label.setText("Текущий source context не подтверждён.")
            self.environment_label.setText("Namespace после ошибки не подтверждён.")
            self.source_label.clear()
            self.scope_details.clear()
            self.family_combo.clear()
            for widget in (self.family_details, self.support_rules, self.questions, *self.documents):
                widget.clear()
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading)
        self.api_details.setPlainText(view.details)
        self._controls()

    def _family_selected(self, *_):
        row = self.family_combo.currentIndex()
        if self.method is not None and 0 <= row < len(self.method.families):
            name, text = self.method.families[row]
            self.family_details.setPlainText("DOCUMENT_ONLY — " + name + "; actual values NOT_PROVIDED.\n" +
                                            json.dumps(json.loads(text), ensure_ascii=False, indent=2))

    def _read_paths(self, generation, paths):
        messages, failed = ["Запрошен generation ID: " + generation + "; physical association не подтверждена."], False
        for path in paths:
            try:
                self.client.snapshot(path, force=True)
            except ClientError as error:
                view = ErrorPresentation.from_error(error)
                failed = failed or error.status != 501
                messages.append(path + "\n" + view.heading + "\n" + view.details)
            else:
                messages.append(path + "\nUI_MEASUREMENT_ADAPTER_NOT_CONNECTED: ответ получен, но typed "
                                "metric/object/QC/domain adapter не подключён; значения/покрытие не подтверждены.")
        return "\n\n".join(messages), failed

    def _read(self, kind, generation, paths):
        if self.busy:
            return
        self.serial += 1
        token = (kind, self.serial, self.history.begin_request("measurement-read"), self.history.current.project_id)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Read-only проверка generation/object API…")
        self._controls()
        self.calls.submit(token, lambda: self._read_paths(generation, paths))

    def read_generation(self):
        generation = self.generation_id.text().strip()
        if generation:
            root = "/v1/generations/" + quote(generation, safe="")
            self._read("generation-read", generation, (root, root + "/measurements", root + "/objects",
                                                      root + "/qc", root + "/candidates"))

    def read_object(self):
        generation, key = self.generation_id.text().strip(), self.object_key.text().strip()
        if generation and key:
            self._read("object-read", generation, ("/v1/objects/" + quote(key, safe="") + "/evidence",))

    def _navigate(self, screen):
        if not self.busy:
            self.navigateRequested.emit(self.history.navigate(screen))
