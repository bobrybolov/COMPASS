"""S10 actual application queue metadata and intent controls; no worker dispatch."""
from urllib.parse import quote
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical
from compass_czi63x.job_contract import STATES
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError, Command
from .job_presentation import JobPresentation, STATE_RU
from .job_attempts_panel import JobAttemptsPanel
from .job_relationships import job_relationships
from .byte_job_presentation import ByteJobPresentation
from .native_job_presentation import NativeJobPresentation
from .native_plane_queue_presentation import NativePlaneJobPresentation
from .platform_panel import label
from .queue_view import ControlView, JobDetailView, QueueView
from .copy_job_plan_capture import CopyJobPlanRequest,CopyJobPlanCapture,CopyJobPlanReader
from compass_czi63x.input_copy_profile import SCOPE as COPY_SCOPE, OPERATION as COPY_OPERATION


class JobsPanel(QWidget):
    artifactsRequested = Signal(str, object)
    copyPlanReady = Signal(object)

    def __init__(self, client, *, expected_fingerprint, expected_namespace_id=None,
                 profile_root=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.expected_fingerprint = client, expected_fingerprint
        self.expected_namespace_id,self.profile_root,self.history=expected_namespace_id,profile_root,history
        self.copy_plan_calls=AsyncCalls(self)
        self.copy_plan_calls.done.connect(self._copy_plan_done);self.copy_plan_calls.failed.connect(self._copy_plan_failed)
        self.copy_plan_serial=0;self.copy_plan_active=None;self.copy_plan_busy=False
        self.copy_detail_generation=self.copy_detail_request_generation=None
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.closed = False
        self.active_list = self.active_detail = self.active_intent = None
        self.list_busy = self.detail_busy = self.intent_busy = False
        self.phase = "NOT_LOADED"
        self.view = self.detail = self.presentation = self.control = None
        self.queue_current = False
        self.relationship_rows = ()
        self.selected_id = None
        self.last_request = self.last_receipt = None
        self.uncertain = False
        layout = QVBoxLayout(self)
        layout.addWidget(label("S10. Центр задач приложения"))
        self.state_label = label("Список задач ещё не запрошен.")
        layout.addWidget(self.state_label)
        self.queue_label = label("Worker dispatch / scientific qualification не подтверждены.")
        layout.addWidget(self.queue_label)
        bar = QHBoxLayout()
        self.refresh_button = QPushButton("Обновить задачи")
        self.refresh_button.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_button)
        self.retry_pending_button = QPushButton("Повторить ту же неподтверждённую команду")
        self.retry_pending_button.clicked.connect(self.retry_pending)
        bar.addWidget(self.retry_pending_button)
        self.artifacts_button = QPushButton("Заявленные артефакты задачи")
        self.artifacts_button.clicked.connect(self.open_artifacts)
        bar.addWidget(self.artifacts_button)
        layout.addLayout(bar)
        self.control_label = label("Управление задачей: NOT_PROVIDED.")
        layout.addWidget(self.control_label)
        self.receipt_label = label()
        layout.addWidget(self.receipt_label)
        filters = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setMaxLength(256)
        self.search_input.setPlaceholderText("Поиск по задаче, запросу, состоянию и причине")
        self.state_filter = QComboBox()
        self.state_filter.addItem("Все состояния", None)
        for state in sorted(STATES):
            self.state_filter.addItem(STATE_RU[state] + " [" + state + "]", state)
        self.clear_filters_button = QPushButton("Сбросить фильтры")
        self.clear_filters_button.clicked.connect(self.clear_filters)
        filters.addWidget(self.search_input, 1)
        filters.addWidget(self.state_filter)
        filters.addWidget(self.clear_filters_button)
        layout.addLayout(filters)
        self.jobs = QTableWidget(0, 5)
        self.jobs.setHorizontalHeaderLabels(["Job", "Запрошено (effective)", "Фактически", "Причина", "Среда"])
        self.jobs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.jobs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.jobs.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.jobs.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.jobs, 1)
        self.provenance_label = label("Подтверждённых записей задач пока нет.")
        layout.addWidget(self.provenance_label)
        self.byte_context = label()
        layout.addWidget(self.byte_context)
        self.copy_plan_button=QPushButton("Передать план показанной copy-задачи в оценку места — без копирования")
        self.copy_plan_button.clicked.connect(self.capture_copy_plan)
        layout.addWidget(self.copy_plan_button)
        self.copy_plan_label=label("План не передан. Выбранная задача не означает весь исходный набор проекта.")
        layout.addWidget(self.copy_plan_label)
        self.tabs = QTabWidget()
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Поле", "Сведения задачи"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(self.table, "Состояние / progress")
        self.spec_details = QPlainTextEdit()
        self.spec_details.setReadOnly(True)
        self.tabs.addTab(self.spec_details, "Immutable spec / scope / dependencies")
        relationships = QWidget()
        relation_layout = QVBoxLayout(relationships)
        self.relation_note = label(
            "Parent/child/dependency refs — frozen declarations. Запись job и совпадение task hash "
            "не подтверждают готовность/свежесть artifact bytes или scientific coverage.")
        relation_layout.addWidget(self.relation_note)
        self.relations = QTableWidget(0, 6)
        self.relations.setHorizontalHeaderLabels(
            ["Связь", "Job reference", "Связь по queue snapshot", "Observed по snapshot",
             "Ожидаемый task SHA256", "Фактический task SHA256"])
        self.relations.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.relations.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.relations.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.relations.itemSelectionChanged.connect(self._controls)
        relation_layout.addWidget(self.relations)
        self.open_relation_button = QPushButton("Открыть связанную задачу — только чтение")
        self.open_relation_button.clicked.connect(self.open_relationship)
        relation_layout.addWidget(self.open_relation_button)
        self.tabs.addTab(relationships, "Связи и блокирующие зависимости")
        self.attempts = JobAttemptsPanel(client)
        self.tabs.addTab(self.attempts, "Попытки и записанные ограничения")
        layout.addWidget(self.tabs, 3)
        self.action_buttons = {}
        for entries in [
            [("plan", "Запланировать C"), ("run", "Запустить готовые"), ("ab", "A/B-контроли")],
            [("pause", "Пауза"), ("resume", "Продолжить"),
             ("cancel", "Отменить"), ("retry", "Запросить exact-spec retry")],
            [("generation", "Новое поколение"), ("checkpoint", "Открыть checkpoint"),
             ("dependency", "Зависимости spec"), ("result", "Перейти к результату")],
        ]:
            row = QHBoxLayout()
            for key, title in entries:
                button = QPushButton(title)
                button.setToolTip("Операция / binary reader / generation adapter ещё не подключены.")
                self.action_buttons[key] = button
                row.addWidget(button)
            layout.addLayout(row)
        for key, intent in (("pause", "PAUSE"), ("resume", "RUN"), ("cancel", "CANCEL")):
            self.action_buttons[key].clicked.connect(
                lambda _checked=False, chosen=intent: self.set_intent(chosen))
        self.action_buttons["dependency"].clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        self.action_buttons["retry"].clicked.connect(self.request_retry)
        self.error_details = QPlainTextEdit()
        self.error_details.setReadOnly(True)
        self.error_details.setMaximumHeight(180)
        self.error_details.hide()
        layout.addWidget(self.error_details)
        layout.addWidget(label(
            "Intent — запрос, observed state — фактическое состояние сервера. "
            "Запись RUN не подтверждает dispatch/admission; worker_dispatch=NOT_QUALIFIED. "
            "Own и effective intent читаются из отдельного подтверждённого control snapshot. "
            "Parent/child refs доступны в spec. Отмена сохраняет готовые результаты и историю."))
        layout.addWidget(label(
            "Progress 0/0 не означает scientific valid-empty. Checkpoint ref не проверяет bytes. "
            "Exact-spec retry не меняет параметры. Owner absence, accepted outputs и бюджет проверяет сервер. "
            "Worker admission, application plan и scientific controls здесь отсутствуют."))
        self.search_input.textChanged.connect(self._filters_changed)
        self.state_filter.currentIndexChanged.connect(self._filters_changed)
        self._controls()

    @property
    def busy(self):
        return self.list_busy or self.detail_busy or self.intent_busy

    def open_artifacts(self):
        self._controls()
        if not self.artifacts_button.isEnabled():
            return
        self.artifactsRequested.emit(self.detail.record.to_dict()["id"], tuple(
            artifact["metadata"]["id"] for artifact in self.detail.spec.to_dict()["expected_artifacts"]))

    def _controls(self):
        self.copy_plan_button.setEnabled(self._copy_plan_eligible())
        self.copy_plan_button.setToolTip(
            "Только один полный frozen plan выбранной задачи; source/cache bytes и retry/intent не выполняются."
            if self.profile_root is not None and self.expected_namespace_id is not None
            and hasattr(self.client,"snapshot_cache_info") else
            "Независимый source profile/root/namespace/cache binding не подключён; передача плана закрыта.")
        self.attempts.bind_detail(self.detail, current=bool(self.detail is not None and not self.busy
            and not self.closed and self.queue_current
            and self.detail.record.to_dict()["id"] == self.selected_id))
        self.refresh_button.setEnabled(not self.busy)
        self.jobs.setEnabled(not self.list_busy and not self.intent_busy)
        self.search_input.setEnabled(not self.list_busy and not self.intent_busy)
        self.state_filter.setEnabled(not self.list_busy and not self.intent_busy)
        self.clear_filters_button.setEnabled(not self.list_busy and not self.intent_busy)
        self.retry_pending_button.setEnabled(bool(self.uncertain and self.last_request and not self.busy))
        row = self.relations.currentRow()
        self.artifacts_button.setEnabled(bool(self.detail is not None and not self.closed
            and not self.list_busy and not self.detail_busy
            and self.detail.record.to_dict()["id"] == self.selected_id
            and self.detail.spec.to_dict()["expected_artifacts"]))
        can_open = (not self.busy and 0 <= row < len(self.relationship_rows)
                    and self.relationship_rows[row].in_snapshot)
        self.open_relation_button.setEnabled(can_open)
        self.open_relation_button.setToolTip(
            "Read-only переход по текущему queue snapshot; missing ref не удаляется и не создаёт job.")
        for button in self.action_buttons.values():
            button.setEnabled(False)
        if self.detail is None or self.busy or self.uncertain or not self.queue_current:
            return
        data = self.detail.record.to_dict()
        caps = data["capabilities"]
        terminal = data["observed_state"] in {"SUCCEEDED", "FAILED", "CANCELLED", "UNSUPPORTED"}
        self.action_buttons["retry"].setEnabled(
            data["observed_state"] == "FAILED" and caps["retryable"] and self.detail.source_matches)
        self.action_buttons["retry"].setToolTip(
            "POST retry сохраняет immutable spec; сервер проверяет owner absence / budget / accepted output.")
        self.action_buttons["dependency"].setEnabled(True)
        self.action_buttons["dependency"].setToolTip("Immutable declarations; не proof готовности зависимостей.")
        if self.control is None:
            for key in ("pause", "resume", "cancel"):
                self.action_buttons[key].setToolTip("Control snapshot не подтверждён; обновите сведения задачи.")
            return
        own_intent = self.control.view.to_dict()["own_intent"]
        self.action_buttons["pause"].setEnabled(
            not terminal and own_intent != "PAUSE" and caps["pause_mode"] == "SAFE_BOUNDARY")
        self.action_buttons["resume"].setEnabled(
            not terminal and own_intent != "RUN" and self.detail.source_matches
            and caps["resume_mode"] in {"CHECKPOINT", "RESTART_ONLY"})
        # UNSUPPORTED cannot run, but the backend explicitly permits CANCEL → CANCELLED.
        cancel_final = data["observed_state"] in {"SUCCEEDED", "FAILED", "CANCELLED"}
        self.action_buttons["cancel"].setEnabled(not cancel_final and own_intent != "CANCEL")
        for key in ("pause", "resume", "cancel"):
            self.action_buttons[key].setToolTip(
                "Отправить запрос изменения задачи. Фактическое состояние показывается отдельно."
                + "\nIntent: " + {"pause": "PAUSE", "resume": "RUN", "cancel": "CANCEL"}[key]
                + "\nControl revision: " + self.control.snapshot.revision)

    def _copy_plan_eligible(self):
        if (self.closed or self.busy or self.copy_plan_busy or self.uncertain or not self.queue_current
            or self.profile_root is None or self.expected_namespace_id is None or self.detail is None
            or not hasattr(self.client,"snapshot_cache_info")
            or not self.detail.source_matches or self.detail.record.to_dict()["id"]!=self.selected_id
            or self.copy_detail_generation!=self.client.snapshot_cache_info()["generation"]):
            return False
        d=self.detail.spec.to_dict()
        return (d["scope"]==COPY_SCOPE and d["task_spec"].get("operation")==COPY_OPERATION
            and d["namespace_id"]==self.expected_namespace_id)

    def capture_copy_plan(self):
        self._controls()
        if not self.copy_plan_button.isEnabled():return
        try:
            request=CopyJobPlanRequest.capture(self.detail,namespace_id=self.expected_namespace_id,
                source_fingerprint=self.expected_fingerprint)
        except (ClientError,ValueError,TypeError) as error:
            self.copy_plan_label.setText("План не передан: "+getattr(error,"message_ru","исходные job/spec не подтверждены."))
            self.copy_plan_label.setToolTip(str(error));return
        self.copy_plan_serial+=1
        history=None if self.history is None else self.history.begin_request("copy-job-plan")
        token=(self.copy_plan_serial,request.job_id,request.key,
            self.client.snapshot_cache_info()["generation"],history)
        self.copy_plan_active,self.copy_plan_busy=token,True
        self.copy_plan_label.setText("Чтение immutable плана и текущего workspace/реестра. Source/cache bytes не читаются…")
        self._controls()
        self.copy_plan_calls.submit_latest(token,lambda:CopyJobPlanReader(self.client,self.profile_root).capture(request))

    def _copy_plan_done(self,token,value):
        if token!=self.copy_plan_active or self.closed:return
        self.copy_plan_active=None;self.copy_plan_busy=False
        current=(self.detail is not None and not self.busy and self.queue_current and not self.uncertain
            and self.selected_id==token[1] and self.client.snapshot_cache_info()["generation"]==token[3]
            and (self.history is None or self.history.accepts(token[4])))
        if not current:
            self.copy_plan_label.setText("Исторический ответ: выбор/cache/навигация изменились; план не передан.")
            self._controls();return
        try:
            if not isinstance(value,CopyJobPlanCapture) or value.request.key!=token[2]:
                raise ValueError("foreign capture")
            value=value.validated()
            if value.request.spec.to_dict()!=self.detail.spec.to_dict():raise ValueError("shown spec changed")
        except (ClientError,ValueError,TypeError,AttributeError) as error:
            self.copy_plan_label.setText("План не подтверждён; исходный набор не передан.")
            self.copy_plan_label.setToolTip(str(error));self._controls();return
        self.copy_plan_label.setText("Передан ровно один frozen план показанной задачи. Оценка места и копирование не выполнялись; вне выбора NOT_EVALUATED.")
        self.copyPlanReady.emit(value);self._controls()

    def _copy_plan_failed(self,token,error):
        if token!=self.copy_plan_active or self.closed:return
        self.copy_plan_active=None;self.copy_plan_busy=False
        self.copy_plan_label.setText("План не передан: "+getattr(error,"message_ru","контекст или исходные сведения не подтверждены."))
        self.copy_plan_label.setToolTip(str(error));self._controls()

    def _clear_detail(self):
        self.copy_plan_serial+=1;self.copy_plan_active=None;self.copy_plan_busy=False
        self.copy_detail_generation=None;self.copy_plan_calls.discard_pending_reads()
        self.copy_plan_label.setText("План не передан. Нужны текущие явно показанные job/spec.")
        self.attempts.begin_job(self.selected_id)
        self.byte_context.clear()
        self.byte_context.setToolTip("")
        self.detail = self.presentation = self.control = None
        self.control_label.setText("Управление задачей: NOT_PROVIDED; новые intent закрыты.")
        self.table.setRowCount(0)
        self.spec_details.clear()
        self.relationship_rows = ()
        self.relations.setRowCount(0)
        self.provenance_label.setText("Текущая задача и spec ещё не подтверждены.")

    def focus_job(self, job_id):
        """Explicit navigation cannot retarget an in-flight or uncertain intent."""
        if self.closed or self.intent_busy or self.uncertain:
            return False
        self.search_input.blockSignals(True)
        self.state_filter.blockSignals(True)
        self.search_input.clear()
        self.state_filter.setCurrentIndex(0)
        self.search_input.blockSignals(False)
        self.state_filter.blockSignals(False)
        self.selected_id = job_id
        self.refresh()
        return True

    def refresh(self):
        if self.closed or self.intent_busy:
            return  # Never supersede a mutation receipt with a navigation refresh.
        self.serial += 1
        token = ("list", self.serial, self.selected_id, self.view is None or not self.view.jobs)
        self.active_list, self.active_detail = token, None
        self.list_busy, self.detail_busy = True, False
        self.phase = "LOADING"
        self.queue_current = False
        self._clear_detail()
        self.state_label.setText("Чтение фактического jobs snapshot…")
        self._controls()
        self.calls.submit_latest(token, lambda: QueueView.parse(self.client.snapshot("/v1/jobs", force=True)))

    def _selected(self):
        if self.closed or self.view is None or not self.queue_current or self.list_busy or self.intent_busy:
            return
        row = self.jobs.currentRow()
        item = self.jobs.item(row, 0) if row >= 0 else None
        if item is None:
            return
        job_id = item.data(Qt.ItemDataRole.UserRole)
        if job_id not in {job.to_dict()["id"] for job in self.view.jobs} or item.text() != job_id:
            self.active_detail, self.detail_busy, self.selected_id = None, False, None
            self._clear_detail()
            self.phase = "ERROR"
            self.state_label.setText("UI_INVALID_JOB_SELECTION: строка не связана с ID полного snapshot.")
            self._controls()
            return
        self.selected_id = job_id
        self.serial += 1
        token = ("detail", self.serial, job_id, self.view.snapshot.environment_kind)
        self.active_detail, self.detail_busy = token, True
        self._clear_detail()
        self.copy_detail_request_generation=(self.client.snapshot_cache_info()["generation"]
            if self.profile_root is not None and self.expected_namespace_id is not None
            and hasattr(self.client,"snapshot_cache_info") else None)
        self.state_label.setText("Чтение job и immutable spec: " + job_id)
        self._controls()
        def read():
            path = "/v1/jobs/" + quote(job_id, safe="")
            detail = JobDetailView.parse(
                self.client.snapshot(path, force=True), self.client.snapshot(path + "/spec", force=True),
                job_id=job_id, environment=token[3], expected_fingerprint=self.expected_fingerprint)
            try:
                control = ControlView.parse(self.client.snapshot(path + "/control", force=True), detail)
                return detail, control, None
            except ClientError as error:
                # A missing/foreign control cannot erase valid read-only job detail.
                # Never fall back to an ordinary revision for a newly constructed intent.
                return detail, None, error
        self.calls.submit_latest(token, read)

    def show_record(self, record):
        """Validated record component only. A standalone fixture cannot enable commands."""
        presentation = JobPresentation.from_payload(record)
        self._clear_detail()
        self.presentation = presentation
        self.detail = None
        data = presentation.record.to_dict()
        self.provenance_label.setText(
            "SYNTHETIC — тестовая запись, не научный результат." if data["environment_kind"] == "SYNTHETIC"
            else "Namespace задачи: " + data["environment_kind"] + "; job не квалифицирует метод.")
        self.table.setRowCount(len(presentation.rows))
        for row, values in enumerate(presentation.rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self._controls()

    def _apply_detail(self, detail):
        data = detail.record.to_dict()
        self.show_record(data)
        self.detail = detail
        self.copy_detail_generation=self.copy_detail_request_generation
        try:
            byte = ByteJobPresentation.from_detail(detail)
            if byte is None:
                byte = NativeJobPresentation.from_detail(detail)
            if byte is None:
                byte = NativePlaneJobPresentation.from_detail(detail)
        except ClientError as error:
            self.byte_context.setText(error.message_ru)
            self.byte_context.setToolTip(error.code)
        else:
            self.byte_context.setText(byte.text if byte is not None else "")
            self.byte_context.setToolTip(byte.details if byte is not None else "")
        self.spec_details.setPlainText(canonical(detail.spec.to_dict()))
        if self.view is not None:
            self.relationship_rows = job_relationships(detail, self.view)
            self.relations.setRowCount(len(self.relationship_rows))
            for row, relation in enumerate(self.relationship_rows):
                values = (relation.kind, relation.job_id, relation.binding_status,
                          relation.observed_state or "Не предоставлено",
                          relation.expected_sha256 or "Не требуется этой связью",
                          relation.actual_sha256 or "Не предоставлено")
                for column, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text + ("\nDeclared artifact IDs: " +
                                           ", ".join(relation.artifact_ids) if relation.artifact_ids else ""))
                    self.relations.setItem(row, column, item)
            self.relations.resizeColumnsToContents()
            for column in range(self.relations.columnCount()):
                self.relations.setColumnWidth(column, min(self.relations.columnWidth(column), 330))
            self.relation_note.setText(
                "Immutable refs сверены только с queue snapshot " + self.view.snapshot.revision
                + ". NOT_LISTED не доказывает отсутствие job вне snapshot. "
                "Наличие записи/совпадение task hash не проверяет artifact bytes и scientific coverage.")
        if not detail.source_matches:
            self.provenance_label.setText(
                self.provenance_label.text() + " STALE_SOURCE: expected=" + self.expected_fingerprint +
                "; actual=" + detail.spec.to_dict()["source_fingerprint"] + "; RUN заблокирован.")
        # Keep list cells bound to the immutable full queue snapshot. A fresher job
        # conflict/detail snapshot cannot fabricate a new collection revision.
        self.phase = data["observed_state"]
        self.state_label.setText("Получены job / spec: " + data["id"] + " [" + data["observed_state"] + "]")

    def _done(self, token, value):
        if token[0] == "intent":
            if token != self.active_intent:
                return
            if value.body.get("job_id") != token[2]:
                self._failed(token, ClientError("UI_INVALID_RESPONSE", "Receipt относится к другому job."))
                return
            self.intent_busy, self.uncertain, self.last_receipt = False, False, value
            self.receipt_label.setText(
                f"HTTP {value.http_status}: команда {value.command_id} для {token[2]} принята. "
                "Observed state читается отдельно; выполнение не подтверждено.")
            self.error_details.hide()
            self.refresh()
            return
        if token[0] == "list":
            if token != self.active_list:
                return
            self.view, self.list_busy, self.queue_current = value, False, True
            self._render_queue(token[2], auto_first=token[3])
            return
        if token != self.active_detail:
            return
        self.detail_busy = False
        detail, control, control_error = value
        self._apply_detail(detail)
        self.control = control
        if control is not None:
            data = control.view.to_dict()
            self.control_label.setText(
                f"Собственный запрос: {data['own_intent']}; effective: {data['desired_intent']}; "
                f"поколение управления: {data['control_generation']}. "
                "Запрос не подтверждает выполнение; прогресс не меняет эту ревизию.")
            self.control_label.setToolTip(
                "Control revision: " + control.snapshot.revision
                + "\nParent control lineage: " + canonical(data["parent_control_lineage"]))
        else:
            self.control_label.setText(
                "Управление задачей не подтверждено: " + control_error.code
                + ". Новые intent закрыты; сведения задачи доступны для чтения.")
        self._controls()

    def open_relationship(self):
        row = self.relations.currentRow()
        if self.busy or self.view is None or not 0 <= row < len(self.relationship_rows):
            return
        relation = self.relationship_rows[row]
        if not relation.in_snapshot:
            return
        if relation.job_id not in {job.to_dict()["id"] for job in self.view.jobs}:
            return
        if relation.job_id not in self.visible_ids:
            self.search_input.blockSignals(True)
            self.state_filter.blockSignals(True)
            self.search_input.clear()
            self.state_filter.setCurrentIndex(0)
            self.search_input.blockSignals(False)
            self.state_filter.blockSignals(False)
        self._render_queue(relation.job_id, auto_first=False)
        self.tabs.setCurrentIndex(2)

    @property
    def visible_ids(self):
        return tuple(self.jobs.item(row, 0).data(Qt.ItemDataRole.UserRole)
                     for row in range(self.jobs.rowCount()) if self.jobs.item(row, 0) is not None)

    def _filters_changed(self, *_):
        if self.view is None or self.list_busy or self.intent_busy:
            return
        self._render_queue(self.selected_id, auto_first=False)

    def _render_queue(self, preferred_id, *, auto_first=False):
        """Only the view is filtered; the immutable full queue snapshot is retained."""
        self.active_detail = None
        self.detail_busy = False
        self._clear_detail()
        records = [job.to_dict() for job in self.view.jobs]
        query = self.search_input.text().strip().casefold()
        state = self.state_filter.currentData()
        matching = [
            record for record in records
            if (state is None or record["observed_state"] == state)
            and (not query or any(query in (record[key] or "").casefold()
                                 for key in ("id", "desired_intent", "observed_state", "reason_code")))
        ]
        identities = [record["id"] for record in matching]
        chosen = preferred_id if preferred_id in identities else (
            identities[0] if auto_first and preferred_id is None and identities else None)
        self.selected_id = None
        self.jobs.blockSignals(True)
        self.jobs.clearSelection()
        self.jobs.setCurrentCell(-1, -1)
        self.jobs.setRowCount(len(matching))
        for row, record in enumerate(matching):
            for column, key in enumerate(("id", "desired_intent", "observed_state", "reason_code", "environment_kind")):
                value = record[key] or "Не предоставлена"
                item = QTableWidgetItem(value)
                item.setToolTip(value + "\nQueue snapshot: " + self.view.snapshot.revision)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record["id"])
                self.jobs.setItem(row, column, item)
        self.jobs.resizeColumnsToContents()
        for column in range(self.jobs.columnCount()):
            self.jobs.setColumnWidth(column, min(self.jobs.columnWidth(column), 360))
        if chosen is not None:
            self.jobs.selectRow(identities.index(chosen))
        self.jobs.blockSignals(False)
        self.queue_label.setText(
            f"Namespace: {self.view.snapshot.environment_kind}; queue revision: {self.view.snapshot.revision}. "
            f"Видно {len(matching)} / {len(records)} jobs текущего workspace. "
            "Worker dispatch: NOT_QUALIFIED; scientific qualification: NOT_RUN. "
            "Фильтр не меняет scope/expected inventory; это не project coverage/valid-empty. "
            "Список связан с этой queue revision; отдельный job detail может быть свежее.")
        if not records:
            self.phase = "EMPTY_QUEUE"
            self.state_label.setText("Фактический workspace jobs snapshot пуст; scientific coverage не установлена.")
        elif not matching:
            self.phase = "FILTER_NO_MATCH"
            self.state_label.setText(
                f"Фильтру не соответствует ни одна строка; в полном snapshot остаётся {len(records)} jobs. "
                "Очередь не объявляется пустой.")
        else:
            self.phase = "FILTERED_SELECTION_REQUIRED" if chosen is None else "LOADED"
            self.state_label.setText(
                f"Видно {len(matching)} из {len(records)} jobs. "
                + ("Выберите задачу; фильтр не переносит команды на другую строку." if chosen is None else ""))
        if not self.queue_current:
            self._historical_queue_notice()
            self.phase = "HISTORICAL_QUEUE"
            self.state_label.setText(
                "Текущий queue snapshot не подтверждён. Исторические строки доступны только для фильтрации; "
                "новые job commands закрыты до успешного refresh.")
        self._controls()
        if chosen is not None:
            self._selected()

    def _historical_queue_notice(self):
        if self.view is None:
            self.queue_label.setText("Текущий queue inventory: NOT_PROVIDED; это не пустая очередь.")
        else:
            self.queue_label.setText(
                f"HISTORICAL_QUEUE: последний подтверждённый namespace {self.view.snapshot.environment_kind}; "
                f"revision {self.view.snapshot.revision}; {len(self.view.jobs)} исторических jobs. "
                "Текущая очередь не подтверждена; фильтр/selection не восстанавливают commands. "
                "Тот же pending command можно согласовать отдельно без нового intent.")

    def clear_filters(self):
        if self.list_busy or self.intent_busy:
            return
        self.search_input.blockSignals(True)
        self.state_filter.blockSignals(True)
        self.search_input.clear()
        self.state_filter.setCurrentIndex(0)
        self.search_input.blockSignals(False)
        self.state_filter.blockSignals(False)
        if self.view is not None:
            self._render_queue(self.selected_id, auto_first=False)

    def set_intent(self, intent):
        key = {"RUN": "resume", "PAUSE": "pause", "CANCEL": "cancel"}.get(intent)
        if self.closed or key is None or not self.action_buttons[key].isEnabled() or self.detail is None or self.control is None:
            return
        job_id = self.detail.record.to_dict()["id"]
        command = Command.create({"desired_intent": intent},
                                 expected_revision=self.control.snapshot.revision,
                                 environment_kind=self.detail.snapshot.environment_kind)
        self.last_request = ("POST", "/v1/jobs/" + quote(job_id, safe="") + "/intent", command, job_id)
        self._begin_intent()

    def request_retry(self):
        if self.closed or self.detail is None or not self.action_buttons["retry"].isEnabled():
            return
        job_id = self.detail.record.to_dict()["id"]
        command = Command.create({}, expected_revision=self.detail.snapshot.revision,
                                 environment_kind=self.detail.snapshot.environment_kind)
        self.last_request = ("POST", "/v1/jobs/" + quote(job_id, safe="") + "/retry", command, job_id)
        self._begin_intent()

    def _begin_intent(self):
        method, path, command, job_id = self.last_request
        self.serial += 1
        token = ("intent", self.serial, job_id, command.command_id)
        self.active_intent, self.intent_busy = token, True
        self.receipt_label.clear()
        self.error_details.hide()
        self.state_label.setText("Передача команды приложения для " + job_id + "…")
        self._controls()
        self.calls.submit(token, lambda: self.client.submit(method, path, command))

    def retry_pending(self):
        if not self.closed and self.uncertain and self.last_request and not self.busy:
            self._begin_intent()

    def _failed(self, token, error):
        if token[0] == "intent":
            if token != self.active_intent:
                return
            self.intent_busy = False
            code, status = getattr(error, "code", None), getattr(error, "status", None)
            # Only an explicit rejection bound to this command releases its ID.
            # Transport/gateway retry statuses and arbitrary client exceptions do not
            # prove that the authoritative writer failed to commit the original.
            # Auth/recipient failures describe this access attempt, not the prior outcome.
            definite_rejection = (
                isinstance(error, ClientError) and isinstance(code, str) and bool(code)
                and not code.startswith("UI_") and code not in {
                    "COMMAND_ID_CONFLICT", "WORKSPACE_RECIPIENT_MISMATCH", "WORKSPACE_STORAGE_CHANGED"}
                and type(status) is int and getattr(error, "command_id", None) == token[3]
                and (400 <= status < 500 and status not in {401, 403, 408, 425, 429}
                     or status == 501 and code == "UNSUPPORTED_ENDPOINT"))
            self.uncertain = not definite_rejection
            current = getattr(error, "current_snapshot", None)
            if current is not None and self.detail is not None:
                if not definite_rejection:
                    # An auth/unbound error cannot replace a current read or erase another job.
                    if self.detail.record.to_dict()["id"] == token[2]:
                        self._clear_detail()
                else:
                    try:
                        adopted = JobDetailView.parse(
                            current, self.detail.spec_snapshot, job_id=token[2],
                            environment=self.detail.snapshot.environment_kind,
                            expected_fingerprint=self.expected_fingerprint)
                        self._apply_detail(adopted)
                    except ClientError:
                        if self.detail.record.to_dict()["id"] == token[2]:
                            self._clear_detail()
        elif token[0] == "list":
            if token != self.active_list:
                return
            self.list_busy, self.queue_current = False, False
            self._clear_detail()
            self._historical_queue_notice()
        else:
            if token != self.active_detail:
                return
            self.detail_busy = False
            self._clear_detail()
        presentation = ErrorPresentation.from_error(error)
        self.phase = "CONFLICT" if getattr(error, "status", None) == 409 else (
            "UNSUPPORTED" if getattr(error, "status", None) == 501 else "ERROR")
        if self.uncertain and self.last_request:
            _, _, pending, pending_job = self.last_request
            self.receipt_label.setText(
                f"Не подтверждена команда {pending.command_id} для job {pending_job}; "
                f"expected revision: {pending.expected_revision}. Повтор не меняет адресата или payload.")
        note = (" Исход команды не подтверждён; retry сохраняет тот же command_id."
                if self.uncertain else
                " Команда не принята; проверьте snapshot и выберите действие заново."
                if getattr(error, "status", None) == 409 else
                " Неизвестное состояние не является пустой очередью.")
        self.state_label.setText(presentation.heading + note)
        self.error_details.setPlainText(presentation.heading + "\n" + presentation.details)
        self.error_details.show()
        self._controls()

    def closeEvent(self, event):
        self.copy_plan_active=None;self.copy_plan_busy=False;self.copy_plan_calls.discard_pending_reads()
        self.attempts.close()
        self.closed = True
        self.active_list = self.active_detail = None
        self.calls.discard_pending_reads()
        # The original command remains owned and unmodified if already in flight.
        # Its receipt is still reconciled; refresh() cannot start a read after close.
        super().closeEvent(event)
