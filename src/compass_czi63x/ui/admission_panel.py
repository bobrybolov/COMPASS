"""S15 admission ledger/priority with an independent explicit engineering policy form; no spawn."""
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.contracts import closed
from compass_czi63x.records import sha
from .admission_presentation import AdmissionView, DIMENSION_LABELS
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import AdministrativeReceipt, ClientError, Command
from .platform_panel import label
from .runtime_panel import table, fill
from .resource_policy_panel import ResourcePolicyPanel

ADMISSION_PATH = "/v1/platform/admission"
PRIORITY_PATH = ADMISSION_PATH + "/priority"


@dataclass(frozen=True)
class PriorityResult:
    receipt: AdministrativeReceipt
    observed: object


class AdmissionPanel(QWidget):
    def __init__(self, client, *, expected_fingerprint, parent=None):
        super().__init__(parent)
        self.client, self.expected_fingerprint = client, expected_fingerprint
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial, self.active, self.busy = 0, None, False
        self.view = self.pending_command = self.receipt = None
        self.uncertain, self.phase = False, "NOT_LOADED"
        layout = QVBoxLayout(self)
        self.state_label = label("Admission ledger ещё не прочитан.")
        self.scope_label = label("Namespace/source/revision: NOT_PROVIDED.")
        self.priority_label = label("Приоритет аннотации: NOT_PROVIDED.")
        self.command_label = label("Изменение priority не запрашивалось.")
        for w in (self.state_label, self.scope_label, self.priority_label, self.command_label):
            layout.addWidget(w)
        layout.addWidget(label(
            "ENGINEERING ONLY. Reserved — удержанные выделения, не measured RSS/CPU/VRAM. "
            "Таблицы policy read-only; изменение — в отдельной явной форме. Scientific worker dispatch NOT_QUALIFIED. "
            "Приоритет аннотации удерживает новые BATCH grants; accepted command не означает паузу/kill текущих jobs."))
        row = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить admission snapshot")
        self.refresh_button.clicked.connect(self.refresh)
        self.enable_button = QPushButton("Включить приоритет аннотации")
        self.enable_button.clicked.connect(lambda checked=False: self.set_priority(True))
        self.disable_button = QPushButton("Снять приоритет аннотации")
        self.disable_button.clicked.connect(lambda checked=False: self.set_priority(False))
        self.retry_button = QPushButton("Повторить тот же запрос")
        self.retry_button.clicked.connect(self.retry_pending)
        for b in (self.refresh_button, self.enable_button, self.disable_button, self.retry_button):
            row.addWidget(b)
        layout.addLayout(row)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        budgets = QWidget()
        bl = QVBoxLayout(budgets)
        self.policy_label = label("Policy и бюджеты не подтверждены; неизвестное не равно нулю.")
        bl.addWidget(self.policy_label)
        self.budget_table = table(["Размерность", "Явный total policy", "Явный UI reserve", "Held allocations"])
        bl.addWidget(self.budget_table)
        self.policy_table = table(["Поле policy — read-only", "Значение / граница"])
        bl.addWidget(self.policy_table, 1)
        self.tabs.addTab(budgets, "Policy / allocation budget")
        self.policy_editor = ResourcePolicyPanel(client,expected_fingerprint=expected_fingerprint)
        self.policy_editor.ledger_changed.connect(self._policy_editor_changed)
        self.tabs.addTab(self.policy_editor,"Явные инженерные лимиты")
        leases = QWidget()
        ll = QVBoxLayout(leases)
        filters = QHBoxLayout()
        self.lease_filter = QLineEdit()
        self.lease_filter.setPlaceholderText("Фильтр по job / lease ID")
        self.lease_filter.setMaxLength(512)
        self.lease_state_filter = QComboBox()
        self.lease_state_filter.addItem("Все состояния", None)
        for state in ("RESERVED", "LAUNCHING", "BOUND", "RELEASED"):
            self.lease_state_filter.addItem(state, state)
        self.clear_lease_filter_button = QPushButton("Сбросить фильтры")
        self.lease_filter.textChanged.connect(self._filter_leases)
        self.lease_state_filter.currentIndexChanged.connect(self._filter_leases)
        self.clear_lease_filter_button.clicked.connect(self.clear_lease_filters)
        for widget in (self.lease_filter, self.lease_state_filter, self.clear_lease_filter_button):
            filters.addWidget(widget)
        ll.addLayout(filters)
        self.lease_count_label = label("Lease inventory: NOT_PROVIDED.")
        ll.addWidget(self.lease_count_label)
        self.leases = table(["Lease ID", "Job ID", "State", "Priority", "Запрошенные выделения", "Accounting"])
        self.leases.itemSelectionChanged.connect(self._select_lease)
        ll.addWidget(self.leases, 2)
        self.lease_details = QPlainTextEdit()
        self.lease_details.setReadOnly(True)
        ll.addWidget(self.lease_details, 3)
        self.tabs.addTab(leases, "Lease history / unknown owner")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.tabs.addTab(self.details, "Command / ошибки")
        layout.addWidget(label(
            "RESERVED/LAUNCHING/BOUND удерживают budget, в том числе при unknown owner/истёкшем interval. "
            "UI не вычисляет expiry из wall-clock, не освобождает leases и не управляет PID. "
            "Placement/pressure verdict и live utilization этим snapshot не предоставлены; UI не выводит их из RAM sample."))
        self._unknown()
        self._controls()

    def _policy_editor_changed(self, observed):
        # Invalidate only an older read; never discard an in-flight priority command/CID.
        if self.active is not None and self.active[0] == "read":
            self.serial += 1
            self.active,self.busy = None,False
        self._unknown()
        if isinstance(observed,AdmissionView):
            self._render(observed)
        if not self.busy:
            self.phase = "COMMAND_UNCERTAIN" if self.pending_command is not None else (
                "LOADED" if observed is not None else "STALE")
        self.state_label.setText(
            "Изменение лимитов принято; ledger показан только из отдельного confirmed read. "
            "Исход прежнего priority запроса этим не объявлен известным.")
        self._controls()

    @property
    def selected_lease_id(self):
        row = self.leases.currentRow()
        item = self.leases.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() and not self.leases.isRowHidden(row) else None

    def _controls(self):
        in_command = self.busy and self.active is not None and self.active[0] == "priority"
        self.refresh_button.setEnabled(not in_command and not self.busy)
        can_change = self.view is not None and not self.busy and self.pending_command is None
        self.enable_button.setEnabled(can_change and not self.view.annotation_priority if can_change else False)
        self.disable_button.setEnabled(can_change and self.view.annotation_priority if can_change else False)
        self.retry_button.setEnabled(bool(not self.busy and self.uncertain and self.pending_command is not None))

    def _unknown(self):
        self.view = None
        self.scope_label.setText("Admission namespace/source/revision после чтения не подтверждены.")
        self.priority_label.setText("Приоритет аннотации: NOT_PROVIDED; не false.")
        self.policy_label.setText("Policy/allocations не подтверждены; неизвестное не равно 0 или свободной capacity.")
        fill(self.budget_table, [(title, "NOT_PROVIDED", "NOT_PROVIDED", "NOT_PROVIDED")
                                for title in DIMENSION_LABELS.values()])
        self.policy_table.setRowCount(0)
        self.leases.setRowCount(0)
        self.lease_details.clear()
        self.lease_count_label.setText("Lease inventory: NOT_PROVIDED; это не 0 leases/процессов.")

    def _render(self, view):
        previous = self.selected_lease_id
        self.view = view
        snap = view.snapshot
        self.scope_label.setText(
            f"Namespace {snap.environment_kind}; admission revision {snap.revision}; source {self.expected_fingerprint}. "
            "Это ledger snapshot, не live OS sample.")
        self.priority_label.setText(
            "Приоритет аннотации: " + ("ВКЛЮЧЁН" if view.annotation_priority else "ВЫКЛЮЧЕН") +
            " [observed snapshot]. Текущие jobs этим не объявлены paused/preempted.")
        self.policy_label.setText(
            "Явная ENGINEERING_ONLY policy; численные значения — allocation limits, не capacity qualification."
            if view.policy_present else
            "Policy=null [RESOURCE_POLICY_NOT_CONFIGURED]; total/UI reserve неизвестны, held allocations показаны отдельно.")
        fill(self.budget_table, view.budget_rows)
        fill(self.policy_table, view.policy_rows)
        self.leases.blockSignals(True)
        self.leases.setSortingEnabled(False)
        self.leases.setRowCount(len(view.leases))
        for row, lease in enumerate(view.leases):
            for col, text in enumerate(lease.summary):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, lease.lease_id)
                self.leases.setItem(row, col, item)
        self.leases.resizeColumnsToContents()
        self.leases.clearSelection()
        self.leases.setSortingEnabled(True)
        self.leases.blockSignals(False)
        self.lease_details.clear()
        for row in range(self.leases.rowCount()):
            if self.leases.item(row, 0).data(Qt.ItemDataRole.UserRole) == previous:
                self.leases.selectRow(row)
                break
        self._filter_leases()

    def clear_lease_filters(self):
        self.lease_filter.blockSignals(True)
        self.lease_state_filter.blockSignals(True)
        self.lease_filter.clear()
        self.lease_state_filter.setCurrentIndex(0)
        self.lease_filter.blockSignals(False)
        self.lease_state_filter.blockSignals(False)
        self._filter_leases()

    def _filter_leases(self, *_):
        if self.view is None:
            self.lease_count_label.setText("Lease inventory: NOT_PROVIDED; фильтр не означает 0 leases/процессов.")
            return
        query = self.lease_filter.text().strip().casefold()
        state = self.lease_state_filter.currentData()
        selected_row = self.leases.currentRow()
        visible = 0
        for row in range(self.leases.rowCount()):
            matches = (not query or any(query in self.leases.item(row, col).text().casefold()
                                        for col in (0, 1)))
            matches = matches and (state is None or self.leases.item(row, 2).text() == state)
            self.leases.setRowHidden(row, not matches)
            visible += int(matches)
        if selected_row >= 0 and self.leases.isRowHidden(selected_row):
            self.leases.clearSelection()
            self.lease_details.clear()
        self.lease_count_label.setText(
            f"Показано {visible} из {len(self.view.leases)} lease records в подтверждённом snapshot. "
            "Фильтр не меняет ledger; это не число live processes. "
            "RELEASED не означает job success или принятый artifact.")

    def _select_lease(self):
        identity = self.selected_lease_id
        selected = next((x for x in self.view.leases if x.lease_id == identity), None) if self.view else None
        self.lease_details.setPlainText(selected.details if selected else "")

    def _read_view(self, expected_namespace=None):
        registry = self.client.snapshot("/v1/registry", force=True)
        if registry.resource_id != "registry" or registry.state != "READY" or registry.blockers:
            raise ClientError("UI_ADMISSION_NAMESPACE_UNCONFIRMED", "Namespace registry не подтверждён.")
        if expected_namespace is not None and registry.environment_kind != expected_namespace:
            raise ClientError("UI_ADMISSION_NAMESPACE_CHANGED", "Namespace изменился после команды; snapshot не принят.")
        return AdmissionView.from_snapshot(self.client.snapshot(ADMISSION_PATH, force=True),
            expected_namespace=registry.environment_kind, expected_fingerprint=self.expected_fingerprint)

    def refresh(self):
        if self.busy and self.active is not None and self.active[0] == "priority":
            return
        self.serial += 1
        token = ("read", self.serial)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение отдельного admission ledger; grants/spawn не выполняются…")
        self._controls()
        self.calls.submit(token, self._read_view)

    def set_priority(self, desired):
        if (type(desired) is not bool or self.busy or self.view is None or self.pending_command is not None
                or desired == self.view.annotation_priority):
            return
        self.receipt = None
        self.pending_command = Command.create({"annotation_priority": desired},
            expected_revision=self.view.snapshot.revision, environment_kind=self.view.snapshot.environment_kind)
        self.uncertain = False
        self._submit_pending()

    def retry_pending(self):
        if not self.busy and self.uncertain and self.pending_command is not None:
            self._submit_pending()

    def _submit_pending(self):
        command = self.pending_command
        if command is None:
            return
        self.serial += 1
        token = ("priority", self.serial)
        self.active, self.busy, self.phase = token, True, "COMMAND_PENDING"
        self.command_label.setText(
            f"Запрос command_id={command.command_id}; expected admission revision={command.expected_revision}. "
            "Receipt ещё не получен; текущие jobs не объявлены paused.")
        self.state_label.setText("Ожидание результата того же explicit priority request…")
        self._controls()
        def send():
            receipt = self.client.submit("POST", PRIORITY_PATH, command)
            try:
                if not isinstance(receipt, AdministrativeReceipt):
                    raise ValueError("untyped priority receipt")
                body = receipt.body
                closed(body, {"command_id", "accepted", "environment_kind", "blockers", "new_revision"},
                       {"job_id", "plan_id"})
                if (receipt.command_id != command.command_id or receipt.http_status != 200
                        or receipt.environment_kind != command.environment_kind
                        or receipt.new_revision != body["new_revision"]
                        or body["command_id"] != command.command_id or body["accepted"] is not True
                        or body["environment_kind"] != command.environment_kind or not sha(body["new_revision"])
                        or body.get("job_id") is not None or body.get("plan_id") is not None or body["blockers"] != []):
                    raise ValueError("priority receipt mismatch")
            except (ValueError, TypeError, KeyError) as error:
                raise ClientError("UI_INVALID_PRIORITY_RECEIPT", "Priority receipt не подтверждён.",
                                  command_id=command.command_id) from error
            try:
                observed = self._read_view(command.environment_kind)
            except Exception as error:
                observed = error
            return PriorityResult(receipt, observed)
        self.calls.submit(token, send)

    def _done(self, token, result):
        if token != self.active:
            return
        self.busy = False
        if token[0] == "read":
            self._render(result)
            if self.pending_command is not None and self.uncertain:
                self.phase = "COMMAND_UNCERTAIN"
                self.state_label.setText("Snapshot прочитан, исход прежнего command неизвестен; совпадение bool не является receipt.")
            else:
                self.phase = "LOADED" if result.policy_present else "POLICY_NOT_CONFIGURED"
                self.state_label.setText("Admission snapshot подтверждён; scientific dispatch NOT_QUALIFIED.")
        else:
            command = self.pending_command
            self.receipt = result.receipt
            self.pending_command, self.uncertain = None, False
            self.command_label.setText(
                f"Accepted command_id={result.receipt.command_id}; new_revision={result.receipt.new_revision}. "
                "Принято изменение ledger priority; это не process pause/preemption или scientific admission.")
            if isinstance(result.observed, AdmissionView):
                self._render(result.observed)
                self.phase = "LOADED" if result.observed.policy_present else "POLICY_NOT_CONFIGURED"
                self.state_label.setText("Команда принята; ниже отдельно показан последующий observed admission snapshot.")
                self.details.setPlainText(
                    "Accepted request payload: " + command.payload_json +
                    "\nТекущий observed priority может измениться другим command после этого receipt.")
            else:
                self._unknown()
                self.phase = "COMMAND_ACCEPTED_SNAPSHOT_UNAVAILABLE"
                self.state_label.setText("Команда подтверждённо принята; последующий snapshot не прочитан. Повтор POST не требуется.")
                self.details.setPlainText(ErrorPresentation.from_error(result.observed).details)
        self.active = None
        self._controls()

    def _failed(self, token, error):
        if token != self.active:
            return
        self.busy = False
        self._unknown()
        presentation = ErrorPresentation.from_error(error)
        self.details.setPlainText(presentation.heading + "\n" + presentation.details)
        if token[0] == "priority":
            command = self.pending_command
            status, code = getattr(error, "status", None), getattr(error, "code", "")
            code = code if isinstance(code, str) else ""
            correlated = getattr(error, "command_id", None) == command.command_id
            # Access/identity failures do not establish the earlier command's
            # outcome. Keep its original boolean/CID/CAS, without error-snapshot grants.
            definite = (isinstance(error, ClientError) and correlated and bool(code)
                and not code.startswith("UI_") and code not in {
                    "COMMAND_ID_CONFLICT", "WORKSPACE_RECIPIENT_MISMATCH", "WORKSPACE_STORAGE_CHANGED"}
                and type(status) is int and (
                    400 <= status < 500 and status not in {401, 403, 408, 425, 429}
                    or status == 501 and code == "UNSUPPORTED_ENDPOINT"))
            if definite:
                self.pending_command, self.uncertain = None, False
                self.phase = "CONFLICT" if status == 409 else "REJECTED"
                self.command_label.setText(f"Command {command.command_id} отклонён; автоматического retry нет.")
                current = getattr(error, "current_snapshot", None)
                if current is not None:
                    try:
                        self._render(AdmissionView.from_snapshot(current,
                            expected_namespace=command.environment_kind, expected_fingerprint=self.expected_fingerprint))
                    except ClientError as mismatch:
                        self.details.appendPlainText("\n" + str(mismatch) + "\nCurrent snapshot не принят.")
                self.state_label.setText("Команда не принята; current admission snapshot показан только при подтверждённой области.")
            else:
                self.uncertain, self.phase = True, "COMMAND_UNCERTAIN"
                self.command_label.setText(
                    f"Исход command_id={command.command_id} неизвестен; хранится тот же payload/expected_revision/ID.")
                self.state_label.setText("Связь/receipt не подтвердили исход. Новый priority command закрыт; доступен тот же запрос.")
        else:
            unsupported = getattr(error, "code", "") in {"UNSUPPORTED_ENDPOINT", "UI_UNSUPPORTED_SCHEMA"}
            self.phase = "UNSUPPORTED" if unsupported else "ERROR"
            if self.pending_command is not None:
                self.uncertain, self.phase = True, "COMMAND_UNCERTAIN"
            self.state_label.setText(presentation.heading + " Admission values неизвестны, не равны нулю.")
        self.active = None
        self._controls()

    def closeEvent(self, event):
        self.policy_editor.close()
        super().closeEvent(event)
