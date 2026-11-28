"""S01 administrative forms over actual compass.api/1; no scientific readiness inference."""
import json
from urllib.parse import quote

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget, QTabWidget,
)

from compass_czi63x.contracts import canonical, closed
from compass_czi63x.biological_identity import validate_biological_unit
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .foundation_client import AdministrativeReceipt, ClientError, Command, EventReplay, Snapshot
from .source_groups_panel import SourceGroupsPanel
from .project_provenance import ProjectProvenancePanel
from .error_presentation import ErrorPresentation


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


class RegistryPanel(QWidget):
    """Subset of S01: real registry commands and navigation; missing routes stay explicit."""
    navigateRequested = Signal(object)
    eventsReceived = Signal(object)
    eventReadFailed = Signal(object)

    def __init__(self, client, *, history=None, replay=None, parent=None, autoload=True):
        super().__init__(parent)
        self.client = client
        self._closed = False
        self._command_origin = None
        self._command_outcome = None
        self.history = history or ContextHistory(NavigationContext("S01"))
        self.replay = replay or EventReplay()
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.calls.done.connect(self._membership_done)
        self.calls.failed.connect(self._membership_failed)
        self.snapshot = None
        self.registry_current = False
        self.platform = None
        self.busy = False
        self.uncertain = False
        self.last_request = None
        self.last_receipt = None
        self.last_error = None
        self.membership_snapshot = None
        self._membership_token = None
        self._active = None
        self._serial = 0
        self._preferred_experiment = None
        self._preferred_project = None
        layout = QVBoxLayout(self)
        layout.addWidget(_label("Проекты и реестр эксперимента"))
        self.environment_label = _label("Реестр не загружен")
        self.state_label = _label()
        self.summary_label = _label()
        self.receipt_label = _label()
        for label in (self.environment_label, self.state_label, self.summary_label, self.receipt_label):
            layout.addWidget(label)
        self.error_details = QPlainTextEdit()
        self.error_details.setReadOnly(True)
        self.error_details.setMaximumHeight(180)
        self.error_details.setVisible(False)
        layout.addWidget(self.error_details)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить реестр")
        self.refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_button)
        self.retry_button = QPushButton("Повторить ту же команду")
        self.retry_button.clicked.connect(self.retry_pending)
        bar.addWidget(self.retry_button)
        self.open_button = QPushButton("Открыть проект")
        self.open_button.clicked.connect(self.open_project)
        bar.addWidget(self.open_button)
        layout.addLayout(bar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        projects_page = QWidget()
        self.tabs.addTab(projects_page, "Проекты и состав")
        self.source_groups = SourceGroupsPanel()
        self.source_groups.submitRequested.connect(
            lambda payload: self._send("POST", "/v1/source-groups", payload))
        self.tabs.addTab(self.source_groups, "Группы исходников")
        self.provenance = ProjectProvenancePanel()
        self.provenance.openSourcesRequested.connect(self.open_provenance_sources)
        self.tabs.addTab(self.provenance, "Происхождение проекта")
        layout = QVBoxLayout(projects_page)

        self.projects = QTableWidget(0, 6)
        self.projects.setHorizontalHeaderLabels(["Проект", "Название", "Biological unit", "Воздействие", "Неделя", "GT"])
        self.projects.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.projects.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.projects.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.projects.itemSelectionChanged.connect(self._project_selected)
        layout.addWidget(self.projects)

        membership = QHBoxLayout()
        self.experiment_combo, self.project_combo, self.slot_combo = QComboBox(), QComboBox(), QComboBox()
        self.experiment_combo.currentIndexChanged.connect(self._experiment_changed)
        for combo in (self.experiment_combo, self.project_combo, self.slot_combo):
            membership.addWidget(combo)
        self.assign_button = QPushButton("Назначить проект ячейке")
        self.assign_button.clicked.connect(self.assign_project)
        membership.addWidget(self.assign_button)
        layout.addLayout(membership)
        self.membership_label = _label("Состав эксперимента не запрошен")
        layout.addWidget(self.membership_label)
        revision_bar = QHBoxLayout()
        self.membership_reason = QLineEdit()
        self.membership_reason.setPlaceholderText("Причина явного изменения состава")
        self.clear_slot = QCheckBox("Освободить выбранную ячейку")
        self.clear_slot.stateChanged.connect(self._controls)
        self.revise_button = QPushButton("Создать ревизию состава")
        self.revise_button.clicked.connect(self.revise_selected_slot)
        self.history_button = QPushButton("Предыдущая ревизия реестра")
        self.history_button.clicked.connect(self.show_previous_revision)
        for item in (self.membership_reason, self.clear_slot, self.revise_button, self.history_button):
            revision_bar.addWidget(item)
        layout.addLayout(revision_bar)
        self.matrix = QTableWidget()
        self.matrix.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.matrix)

        forms = QHBoxLayout()
        self.experiment_group = QGroupBox("Создать эксперимент")
        form = QFormLayout(self.experiment_group)
        self.experiment_fields = {key: QLineEdit() for key in ("id", "title")}
        form.addRow("ID", self.experiment_fields["id"])
        form.addRow("Название", self.experiment_fields["title"])
        self.create_experiment_button = QPushButton("Создать эксперимент")
        self.create_experiment_button.clicked.connect(self.create_experiment)
        form.addRow(self.create_experiment_button)
        forms.addWidget(self.experiment_group)

        self.project_group = QGroupBox("Зарегистрировать проект одного biological n")
        form = QFormLayout(self.project_group)
        self.project_fields = {key: QLineEdit() for key in
                               ("id", "title", "unit_id", "specimen", "aliases", "provenance")}
        for key, title in [("id", "Project ID"), ("title", "Название"), ("unit_id", "Biological unit ID"),
                           ("specimen", "Specimen ID"), ("aliases", "Aliases через запятую"),
                           ("provenance", "Источник регистрации")]:
            form.addRow(title, self.project_fields[key])
        self.external_id_unknown = QCheckBox("Внешний ID образца не предоставлен владельцем")
        form.addRow(self.external_id_unknown)
        self.declared_unit_label = QLineEdit()
        self.declared_unit_label.setMaxLength(32768)
        form.addRow("Подпись образца со слов владельца", self.declared_unit_label)
        self.identity_note = _label()
        form.addRow(self.identity_note)
        self.external_id_unknown.toggled.connect(self._identity_mode_changed)
        self.exposure_combo, self.week_combo = QComboBox(), QComboBox()
        form.addRow("Воздействие", self.exposure_combo)
        form.addRow("Срок, недели", self.week_combo)
        self.scope_known = QCheckBox("Полный ожидаемый состав исходников установлен")
        form.addRow(self.scope_known)
        self.create_project_button = QPushButton("Создать проект")
        self.create_project_button.clicked.connect(self.create_project)
        form.addRow(self.create_project_button)
        forms.addWidget(self.project_group)
        layout.addLayout(forms)
        self.limitations = _label(
            "Readiness этапов, история поколений и импорт реестра пока недоступны: "
            "foundation API не реализует эти endpoints (UNSUPPORTED_ENDPOINT). "
            "Научные расчёты и подготовка этим экраном не запускаются.")
        layout.addWidget(self.limitations)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        self._identity_mode_changed()
        self._controls()
        if autoload:
            QTimer.singleShot(0, self.refresh)


    def _identity_mode_changed(self, *_):
        unknown = self.external_id_unknown.isChecked()
        self.project_fields["specimen"].setEnabled(not unknown)
        self.project_fields["aliases"].setEnabled(not unknown)
        self.declared_unit_label.setEnabled(unknown)
        self.identity_note.setText(
            "Внешний ID неизвестен [NOT_PROVIDED_BY_OWNER]. Подпись — со слов владельца, "
            "она не подтверждает независимость образца. Внешний ID и алиасы не отправляются; "
            "введённые значения сохраняются при переключении."
            if unknown else
            "Внешний ID и алиасы задаются явно. Внутренний ID проекта или единицы их не заменяет.")

    def _validated_registry(self, value):
        try:
            expected = self.snapshot.environment_kind if self.snapshot is not None else None
            if (not isinstance(value, Snapshot) or value.resource_id != "registry"
                    or value.state != "READY" or value.blockers
                    or expected is not None and value.environment_kind != expected
                    or value.data.get("environment_kind") != value.environment_kind):
                raise ValueError("unconfirmed registry context/header")
            data = value.data
            if (not all(isinstance(data.get(k), dict) for k in ("projects","experiments","biological_units","expected_design"))
                    or type(data.get("biological_n")) is not int):
                raise ValueError("registry projection shape")
            for uid, unit in data["biological_units"].items():
                if validate_biological_unit(unit)["id"] != uid:
                    raise ValueError("biological unit key/identity mismatch")
            return value
        except (ValueError,TypeError,KeyError) as error:
            raise ClientError("UI_INVALID_REGISTRY_SNAPSHOT",
                              "Registry resource/namespace/state не подтверждены; прежняя ревизия не заменена.") from error

    def _begin(self, kind, function):
        if self._closed:
            return
        self._serial += 1
        token = (kind, self._serial, self.history.begin_request("registry"))
        self._active, self.busy = token, True
        if kind == "command":
            self._command_origin = (token, *self.last_request)
            self._command_outcome = "UNKNOWN"
        if kind == "refresh":
            self.registry_current = False
        self.last_error = None
        self.error_details.clear()
        self.error_details.setVisible(False)
        self.state_label.setText("Чтение реестра…" if kind != "command" else "Сохранение изменений реестра…")
        if kind == "command":
            self.receipt_label.clear()
        self._controls()
        self.calls.submit(token, function)

    def refresh(self):
        if self._closed:
            return
        self._begin("refresh", lambda: (
            self.client.snapshot("/v1/registry", force=True), self.client.platform()))

    def poll_events(self):
        if self._closed:
            return
        self._begin("events", lambda: self.replay.poll(self.client))

    def _done(self, token, value):
        if self._closed:
            self._record_closed_receipt(token, value)
            return
        if token[0] == "events":
            self.eventsReceived.emit(value)
        if token != self._active:
            return
        kind = token[0]
        self.busy = False
        if kind == "command":
            self.last_receipt, self.uncertain = value, False
            self._command_outcome = "CONFIRMED_RECEIPT"
            method, path, command = self.last_request
            if path == "/v1/experiments":
                self._preferred_experiment = json.loads(command.payload_json)["id"]
            elif path == "/v1/projects":
                self._preferred_project = json.loads(command.payload_json)["id"]
            self.receipt_label.setText("Изменения реестра сохранены. Научный расчёт не выполнялся.")
            self.refresh()
            return
        if not self.history.accepts(token[2]):
            self._controls()
            return
        if kind == "history":
            try:
                value = self._validated_registry(value)
            except ClientError as error:
                self._failed(token, error)
                return
            self.details.setPlainText("Историческая ревизия реестра: " + value.revision + "\n" + canonical(value.data))
            self.state_label.setText("Показана прежняя ревизия; текущий реестр не заменён.")
            self._controls()
            return
        try:
            if kind == "refresh":
                registry, platform = value
                registry = self._validated_registry(registry)
                if not isinstance(platform, dict) or not isinstance(platform.get("capabilities"), list):
                    raise ClientError("UI_INVALID_REGISTRY_PLATFORM", "Registry capabilities не подтверждены.")
                self.snapshot, self.platform, self.registry_current = registry, platform, True
            elif value.snapshot is not None:
                self.snapshot = self._validated_registry(value.snapshot)
                self.registry_current = True
        except ClientError as error:
            self._failed(token, error)
            return
        self._render()
        self.state_label.setText(
            "Реестр загружен; научная готовность — отдельное состояние." if self.registry_current else
            "Показан последний подтверждённый реестр; current snapshot не подтверждён, новые изменения закрыты.")
        if self.uncertain:
            self.state_label.setText(self.state_label.text() +
                " Observed registry — не receipt прежнего command; исход неизвестен, доступен тот же запрос.")
        self._controls()

    def _failed(self, token, error):
        if self._closed:
            self._record_closed_failure(token, error)
            return
        if token[0] == "events":
            self.eventReadFailed.emit(error)
        if token != self._active:
            return
        self.busy = False
        code = getattr(error, "code", "UI_REGISTRY_ERROR")
        self.last_error = error
        presentation = ErrorPresentation.from_error(error)
        self.error_details.setPlainText(presentation.heading + "\n" + presentation.details)
        self.error_details.setVisible(True)
        self.state_label.setText(f"{code}: {getattr(error, 'message_ru', str(error))}")
        definite_rejection = False
        if token[0] == "command":
            command = self.last_request[2] if self.last_request is not None else None
            definite_rejection = self._definite_rejection(error, command)
            self._command_outcome = "REJECTED" if definite_rejection else "UNKNOWN"
            self.uncertain = not definite_rejection
            if self.uncertain:
                self.registry_current = False
        elif token[0] in {"refresh", "events"}:
            self.registry_current = False
        # A read/history error never settles an older pending command.
        if self.uncertain:
            self.state_label.setText(
                self.state_label.text() + "\nИсход команды не подтверждён. Повтор использует тот же command_id.")
        current = getattr(error, "current_snapshot", None)
        if current is not None and token[0] == "command" and definite_rejection:
            try:
                adopted = self._validated_registry(current)
            except ClientError as mismatch:
                self.registry_current = False
                self.error_details.appendPlainText("\n" + str(mismatch))
            else:
                self.snapshot, self.registry_current = adopted, True
                self._render()
        elif self.snapshot is not None:
            self.state_label.setText(self.state_label.text() + "\nПоказан последний подтверждённый реестр.")
        self._controls()

    @staticmethod
    def _definite_rejection(error, command):
        code = getattr(error, "code", None)
        status = getattr(error, "status", None)
        command_id = command.command_id if command is not None else None
        # Only the original CID-bound authoritative rejection settles its outcome.
        return (
            isinstance(error, ClientError) and isinstance(code, str) and bool(code)
            and not code.startswith("UI_") and code not in {
                "COMMAND_ID_CONFLICT", "WORKSPACE_RECIPIENT_MISMATCH", "WORKSPACE_STORAGE_CHANGED"}
            and type(status) is int and command_id is not None
            and getattr(error, "command_id", None) == command_id
            and (400 <= status < 500 and status not in {401, 403, 408, 425, 429}
                 or status == 501 and code == "UNSUPPORTED_ENDPOINT"))

    def _record_closed_receipt(self, token, value):
        origin = self._command_origin
        if origin is None or token != origin[0]:
            return
        self.busy = False
        if self._command_outcome != "UNKNOWN":
            return
        command = origin[3]
        try:
            if not isinstance(value, AdministrativeReceipt):
                return
            body = value.body
            if (value.command_id != command.command_id
                    or value.environment_kind != command.environment_kind
                    or not isinstance(value.new_revision, str) or not value.new_revision
                    or not isinstance(body, dict) or body.get("accepted") is not True
                    or body.get("command_id") != command.command_id
                    or body.get("environment_kind") != command.environment_kind
                    or body.get("new_revision") != value.new_revision):
                return
        except (ValueError, TypeError):
            return
        # Bookkeeping only: no widgets, navigation, snapshot adoption or follow-up.
        self.last_receipt = value
        self._command_outcome, self.uncertain = "CONFIRMED_RECEIPT", False

    def _record_closed_failure(self, token, error):
        origin = self._command_origin
        if origin is None or token != origin[0]:
            return
        self.busy = False
        if self._command_outcome != "UNKNOWN":
            return
        self.last_error = error
        if self._definite_rejection(error, origin[3]):
            self._command_outcome, self.uncertain = "REJECTED", False

    def closeEvent(self, event):
        self._closed = True
        # Retire this panel's publication tokens without changing shared history.
        self._active = self._membership_token = None
        if self._command_outcome == "UNKNOWN":
            self.uncertain = True
        self.setEnabled(False)
        # Already admitted bounded workers drain normally; close is not cancellation.
        super().closeEvent(event)

    def _controls(self):
        if self._closed:
            self.setEnabled(False)
            return
        loaded = self.snapshot is not None and self.platform is not None
        registry = loaded and "REGISTRY" in self.platform.get("capabilities", [])
        editable = bool(registry and self.registry_current and not self.busy and not self.uncertain)
        self.provenance.set_current(bool(self.registry_current and not self.busy))
        self.source_groups.set_editable(editable)
        self.project_group.setEnabled(editable)
        self.experiment_group.setEnabled(editable)
        self.assign_button.setEnabled(editable)
        self.revise_button.setEnabled(editable)
        self.membership_reason.setEnabled(editable)
        self.clear_slot.setEnabled(editable)
        self.project_combo.setEnabled(bool(editable and not self.clear_slot.isChecked()))
        self.slot_combo.setEnabled(editable)
        self.history_button.setEnabled(bool(loaded and not self.busy and self.last_request))
        self.open_button.setEnabled(bool(loaded and not self.busy and self._selected_project_id() is not None))
        self.retry_button.setEnabled(bool(self.uncertain and not self.busy and self.last_request))
        self.refresh_button.setEnabled(not self.busy)

    @staticmethod
    def _choices(combo, items, placeholder, preferred=None):
        previous = preferred if preferred is not None else combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(placeholder, None)
        for identifier, title in items:
            combo.addItem(title, identifier)
        index = combo.findData(previous)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    def _render(self):
        if self._closed:
            return
        if self.snapshot is None:
            return
        data = self.snapshot.data
        design = data["expected_design"]
        self.source_groups.set_snapshot(self.snapshot)
        self.environment_label.setText(
            "SYNTHETIC — тестовые данные интерфейса; научный расчёт не выполнялся."
            if self.snapshot.environment_kind == "SYNTHETIC"
            else f"Реестр [{self.snapshot.environment_kind}]")
        self.summary_label.setText(
            f"Зарегистрировано biological n: {data['biological_n']}; "
            f"проектов: {len(data['projects'])}; ожидаемых ячеек: {design['slot_count']}. "
            f"Runtime qualification: {self.platform.get('scientific_runtime_qualification', 'UNKNOWN') if self.platform else 'UNKNOWN'}.")
        previous_project = self._selected_project_id()
        context_project = self.history.current.project_id
        selected_project = previous_project if previous_project in data["projects"] else context_project
        sorting = self.projects.isSortingEnabled()
        blocked = self.projects.blockSignals(True)
        self.projects.setSortingEnabled(False)
        self.projects.setRowCount(len(data["projects"]))
        for row, (identifier, project) in enumerate(data["projects"].items()):
            values = [identifier, project["title"], project["biological_unit_id"],
                      project["exposure"], project["week"], project["gt_registration_status"]]
            for column, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, identifier)
                self.projects.setItem(row, column, item)
        self.projects.setSortingEnabled(sorting)
        selected_row = next((row for row in range(self.projects.rowCount())
                             if self.projects.item(row, 0).data(Qt.ItemDataRole.UserRole) == selected_project), None)
        if selected_row is None:
            self.projects.clearSelection()
            self.projects.setCurrentCell(-1, -1)
        else:
            self.projects.selectRow(selected_row)
        self.projects.blockSignals(blocked)
        self._project_selected()
        self._choices(self.experiment_combo,
                      [(k, v["title"] + " [" + k + "]") for k, v in data["experiments"].items()],
                      "Выберите эксперимент", self._preferred_experiment)
        self._choices(self.project_combo,
                      [(k, v["title"] + " [" + k + "]") for k, v in data["projects"].items()],
                      "Выберите проект", self._preferred_project)
        self._choices(self.exposure_combo, [(x, x) for x in design["exposures"]], "Не выбрано")
        self._choices(self.week_combo, [(x, str(x)) for x in design["weeks"]], "Не выбран")
        self._preferred_experiment = self._preferred_project = None
        self._experiment_changed()

    def _experiment_changed(self, *_):
        if self._closed:
            return
        if self.snapshot is None:
            return
        data = self.snapshot.data
        design = data["expected_design"]
        exposures, weeks = design["exposures"], design["weeks"]
        self.matrix.setRowCount(len(exposures))
        self.matrix.setColumnCount(len(weeks))
        self.matrix.setVerticalHeaderLabels(exposures)
        self.matrix.setHorizontalHeaderLabels([str(x) + " нед." for x in weeks])
        experiment = data["experiments"].get(self.experiment_combo.currentData())
        slots = experiment["slots"] if experiment else []
        self.membership_snapshot = None
        if experiment:
            identity = experiment["id"]
            token = ("membership", identity, self.history.begin_request("membership"))
            self._membership_token = token
            self.membership_label.setText("Чтение состава эксперимента…")
            self.calls.submit(token, lambda: self.client.snapshot(
                f"/v1/experiments/{quote(identity, safe='')}/membership", force=True))
        else:
            self._membership_token = None
            self.membership_label.setText("Эксперимент не выбран; biological n состава неизвестен.")
        self._choices(self.slot_combo, [(s["slot_id"], s["slot_id"]) for s in slots], "Выберите ячейку")
        for row, exposure in enumerate(exposures):
            for column, week in enumerate(weeks):
                match = next((s for s in slots if s["exposure"] == exposure and s["week"] == week), None)
                label = ("Не назначено" if match["project_id"] is None else match["project_id"]) if match else "Эксперимент не выбран"
                self.matrix.setItem(row, column, QTableWidgetItem(label))

    def _send(self, method, path, payload):
        if self._closed:
            return
        if (self.snapshot is None or not self.registry_current or self.busy or self.uncertain or self.platform is None
                or "REGISTRY" not in self.platform.get("capabilities", [])):
            return
        command = Command.create(payload, expected_revision=self.snapshot.revision,
                                 environment_kind=self.snapshot.environment_kind)
        self.last_request = (method, path, command)
        self._begin("command", lambda: self.client.submit(method, path, command))

    def create_experiment(self):
        if self._closed:
            return
        payload = {k: field.text().strip() for k, field in self.experiment_fields.items()}
        if not all(payload.values()):
            self.state_label.setText("Заполните ID и название эксперимента.")
            return
        self._send("POST", "/v1/experiments", payload)

    def create_project(self):
        if self._closed:
            return
        fields = {k: field.text().strip() for k, field in self.project_fields.items()}
        exposure, week = self.exposure_combo.currentData(), self.week_combo.currentData()
        required = ("id", "title", "unit_id", "provenance")
        if not self.external_id_unknown.isChecked():
            required += ("specimen",)
        if not all(fields[k] for k in required) or exposure is None or week is None:
            self.state_label.setText("Заполните actual project/biological identity, provenance, воздействие и срок.")
            return
        unit = {"id": fields["unit_id"], "specimen_identifier": fields["specimen"],
                "aliases": [x.strip() for x in fields["aliases"].split(",") if x.strip()],
                "provenance": fields["provenance"]}
        if self.external_id_unknown.isChecked():
            unit.update(schema_version="biological-unit/2",
                        identity_status="OWNER_DECLARED_EXTERNAL_ID_UNKNOWN",
                        declared_label=self.declared_unit_label.text().strip(),
                        specimen_identifier=None,
                        specimen_identifier_reason="NOT_PROVIDED_BY_OWNER",
                        aliases=[])
        try:
            unit = validate_biological_unit(unit)
        except (ValueError, TypeError, KeyError) as error:
            self.state_label.setText("Биологическая привязка не принята: " + str(error))
            return
        payload = {"id": fields["id"], "title": fields["title"], "biological_unit": unit,
                   "exposure": exposure, "week": week, "expected_scope_known": self.scope_known.isChecked()}
        self._send("POST", "/v1/projects", payload)

    def assign_project(self):
        if self._closed:
            return
        experiment, slot, project = (self.experiment_combo.currentData(),
                                     self.slot_combo.currentData(), self.project_combo.currentData())
        if not all((experiment, slot, project)):
            self.state_label.setText("Выберите зарегистрированный эксперимент, ячейку и проект.")
            return
        self._send("PATCH", f"/v1/experiments/{quote(experiment, safe='')}/slots/{quote(slot, safe='')}",
                   {"project_id": project})

    def retry_pending(self):
        if self._closed:
            return
        if self.uncertain and self.last_request and not self.busy:
            method, path, command = self.last_request
            self._begin("command", lambda: self.client.submit(method, path, command))

    def _selected_project_id(self):
        row = self.projects.currentRow()
        item = self.projects.item(row, 0) if row >= 0 else None
        if item is None or self.snapshot is None:
            return None
        identity = item.data(Qt.ItemDataRole.UserRole)
        if identity != item.text() or identity not in self.snapshot.data["projects"]:
            return None
        return identity

    def _project_selected(self):
        if self._closed:
            return
        identity = self._selected_project_id()
        self.provenance.set_snapshot(self.snapshot, identity,
                                     current=bool(self.registry_current and not self.busy))
        view = self.provenance.view
        if (view is not None and identity is not None and view.project["id"] == identity
                and view.snapshot.revision == self.snapshot.revision):
            self.details.setPlainText(view.details)
        else:
            self.details.clear()
        self._controls()

    def open_project(self):
        if self._closed:
            return
        identity = self._selected_project_id()
        if identity is not None:
            context = self.history.navigate("S02", project_id=identity,
                                           experiment_id=self.experiment_combo.currentData())
            self.navigateRequested.emit(context)

    def open_provenance_sources(self, project_id):
        if self._closed:
            return
        view = self.provenance.view
        if (not self.registry_current or self.busy or self.snapshot is None or view is None
                or not self.provenance.current or project_id != self._selected_project_id()
                or view.project["id"] != project_id
                or view.snapshot.revision != self.snapshot.revision):
            return
        context = self.history.navigate(
            "S02", project_id=project_id, experiment_id=self.experiment_combo.currentData(),
            scene_id=None, target=None, generation_id=None, source_z=None,
            physical_anchor=None, filters=(), scroll_position=0)
        self.navigateRequested.emit(context)

    def _membership_done(self, token, value):
        if self._closed:
            return
        if token[0] != "membership" or token != self._membership_token or not self.history.accepts(token[2]):
            return
        if (not isinstance(value, Snapshot) or self.snapshot is None
                or value.resource_id != "membership/" + token[1]
                or value.environment_kind != self.snapshot.environment_kind
                or value.state != "READY" or value.blockers):
            self._membership_failed(token, ClientError(
                "UI_INVALID_MEMBERSHIP_SNAPSHOT", "Resource/namespace/state состава не подтверждены."))
            return
        if value.revision != self.snapshot.revision:
            self.membership_label.setText("Состав изменился; требуется актуальный registry snapshot.")
            if not self.busy:
                self.refresh()
            return
        try:
            data, registry = value.data, self.snapshot.data
            closed(data, {"experiment_id", "slots", "biological_n", "expected_project_count", "common_release_id"})
            experiment = registry["experiments"][token[1]]
            if (data["experiment_id"] != token[1] or type(data["biological_n"]) is not int
                    or type(data["expected_project_count"]) is not int
                    or data["expected_project_count"] != registry["expected_design"]["slot_count"]
                    or not isinstance(data["slots"], list)
                    or data["common_release_id"] != experiment["common_release_id"]):
                raise ValueError("membership scope/count contract mismatch")
            indexed = {}
            for row in data["slots"]:
                closed(row, {"slot_id", "exposure", "week", "project_id"})
                if (row["slot_id"] in indexed or type(row["week"]) is not int
                        or not isinstance(row["slot_id"], str) or not isinstance(row["exposure"], str)
                        or row["project_id"] is not None and not isinstance(row["project_id"], str)):
                    raise ValueError("duplicate or invalid membership slot")
                indexed[row["slot_id"]] = row
            expected = {row["slot_id"]: row for row in experiment["slots"]}
            units = {registry["projects"][row["project_id"]]["biological_unit_id"]
                     for row in experiment["slots"] if row["project_id"] is not None}
            if indexed != expected or data["biological_n"] != len(units):
                raise ValueError("membership contradicts exact registry revision")
        except (ValueError, TypeError, KeyError) as error:
            self._membership_failed(token, ClientError(
                "UI_INVALID_MEMBERSHIP_SNAPSHOT", "Состав или biological n противоречит подтверждённой ревизии."))
            return
        self.membership_snapshot = value
        self.membership_label.setText(
            f"Biological n назначенного состава: {data['biological_n']}; "
            f"ожидаемых ячеек: {data['expected_project_count']}; "
            f"общий model set: {data['common_release_id'] or 'не назначен'}.")

    def _membership_failed(self, token, error):
        if self._closed:
            return
        if token[0] == "membership" and token == self._membership_token:
            self.membership_snapshot = None
            self.membership_label.setText(
                "Состав неизвестен [NOT_PROVIDED], не нулевой состав: " +
                getattr(error, "code", "UI_MEMBERSHIP_ERROR"))

    def revise_selected_slot(self):
        if self._closed:
            return
        if self.snapshot is None:
            return
        experiment, slot, project = (self.experiment_combo.currentData(),
                                     self.slot_combo.currentData(), self.project_combo.currentData())
        reason = self.membership_reason.text().strip()
        if not experiment or not slot or not reason or (not self.clear_slot.isChecked() and not project):
            self.state_label.setText("Укажите эксперимент, ячейку, новое назначение/освобождение и причину.")
            return
        current = self.snapshot.data["experiments"][experiment]["slots"]
        slots = {row["slot_id"]: row["project_id"] for row in current}
        slots[slot] = None if self.clear_slot.isChecked() else project
        self._send("POST", f"/v1/experiments/{quote(experiment, safe='')}/membership-revisions",
                   {"slots": slots, "reason": reason})

    def show_previous_revision(self):
        if self._closed:
            return
        if self.last_request is not None and not self.busy:
            revision = self.last_request[2].expected_revision
            self._begin("history", lambda: self.client.snapshot(
                f"/v1/registry/revisions/{quote(revision, safe='')}", force=True))
