"""S02 explicit byte-check form; local parameter draft has no submission authority."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from compass_czi63x.records import sha
from .byte_check_draft import build_byte_check_draft
from .foundation_client import ClientError, AdministrativeReceipt
from .async_calls import AsyncCalls
from .byte_check_requests import BytePreparationAttempt
from .pending_byte_command import PendingByteJournal, PendingByteCommand, PendingCommandError, LOCAL_AUTH_POLICY


def label(text=""):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    return result


class ByteCheckPanel(QWidget):
    draftReady = Signal(object)
    nativePreparationRequested = Signal(object)
    jobOpenRequested = Signal(str, str)

    def __init__(self, client=None, *, expected_namespace_id, expected_fingerprint, parent=None):
        super().__init__(parent)
        self.client = client
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.closed = self.prepare_busy = self.submit_busy = self.binding_busy = False
        self.prepared = self.attempt = self.workspace = self.pending = self.journal = None
        self.pending_restored = False
        self.binding_state = "NOT_CHECKED"
        self.active_binding = None
        self.journal_error = None
        self.last_receipt = self.receipt_project = self.receipt_job = None
        self.scope_revision = self.serial = 0
        self.active_prepare = self.active_submit = None
        self.namespace_id, self.fingerprint = expected_namespace_id, expected_fingerprint
        self.view = self.source_id = self.draft = None
        self.project_id = self.environment_kind = self.registry_revision = None
        self.last_project = None
        self.phase = "SOURCE_NOT_CONFIRMED"
        layout = QVBoxLayout(self)
        layout.addWidget(label("Проверка байтов выбранного файла"))
        self.source_label = label("Выберите зарегистрированный источник на вкладке деклараций.")
        self.state_label = label("Актуальный источник ещё не подтверждён.")
        layout.addWidget(self.source_label)
        layout.addWidget(self.state_label)
        form = QFormLayout()
        self.root_edit, self.chunk_edit, self.max_file_edit = QLineEdit(), QLineEdit(), QLineEdit()
        self.root_edit.setMaxLength(4096)
        self.chunk_edit.setMaxLength(19)
        self.max_file_edit.setMaxLength(19)
        self.root_edit.setPlaceholderText("Точная папка источника в Ubuntu; без автоматического переноса пути")
        self.chunk_edit.setPlaceholderText("Явное число байт: от 1 до 8388608")
        self.max_file_edit.setPlaceholderText("Явный предел размера файла в байтах; 0 сохраняется как 0")
        form.addRow("Папка источника", self.root_edit)
        form.addRow("Размер блока чтения (байт)", self.chunk_edit)
        form.addRow("Предельный размер файла (байт)", self.max_file_edit)
        layout.addLayout(form)
        self.validate_button = QPushButton("Проверить параметры")
        self.validate_button.clicked.connect(self.validate_parameters)
        layout.addWidget(self.validate_button)
        self.native_prepare_button = QPushButton("Открыть форму native-плоскости")
        self.native_prepare_button.setToolTip(
            "Передать только явно проверенный план выбранного файла. Чтение CZI и запуск задания не выполняются.")
        self.native_prepare_button.clicked.connect(self.open_native_preparation)
        layout.addWidget(self.native_prepare_button)
        self.request_button = QPushButton("Отправить на проверку байтов")
        self.request_button.setEnabled(False)
        self.prepare_button = QPushButton("Подготовить серверный запрос")
        self.prepare_button.clicked.connect(self.prepare_request)
        layout.addWidget(self.prepare_button)
        self.request_button.setToolTip(
            "Отдельная явная отправка создаёт задание; выполнение и доступность файла читаются отдельно.")
        self.request_button.clicked.connect(self.submit_prepared)
        layout.addWidget(self.request_button)
        self.retry_button = QPushButton("Повторить исходный запрос")
        self.retry_button.clicked.connect(self.retry_original)
        layout.addWidget(self.retry_button)
        self.binding_button = QPushButton("Проверить исходное хранилище")
        self.binding_button.clicked.connect(self.check_original_binding)
        self.binding_button.setToolTip("Только чтение исходного хранилища; отправка задания выполняется отдельно.")
        layout.addWidget(self.binding_button)
        self.pending_label = label()
        layout.addWidget(self.pending_label)
        self.open_job_button = QPushButton("Открыть принятое задание")
        self.open_job_button.clicked.connect(self.open_job)
        layout.addWidget(self.open_job_button)
        self.details_toggle = QPushButton("Сведения привязки запроса")
        self.details_toggle.setCheckable(True)
        self.details_toggle.setEnabled(False)
        layout.addWidget(self.details_toggle)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(150)
        self.details.hide()
        self.details_toggle.toggled.connect(self.details.setVisible)
        layout.addWidget(self.details)
        layout.addWidget(label(
            "Здесь проверяются явные параметры и связь с зарегистрированной записью. "
            "Локальный черновик не открывает файл, не подтверждает его доступность, SHA или актуальность "
            "и не создаёт задание. Полный SHA, состояние источника и допуск повторно проверяет сервер. "
            "Проверка байтов не декодирует CZI, не извлекает метаданные или пиксели и не является научным расчётом."))
        layout.addStretch(1)
        for field in (self.root_edit, self.chunk_edit, self.max_file_edit):
            field.textChanged.connect(self._changed)
        self._controls()

    def _controls(self):
        current = self.view is not None and self.source_id is not None and not self.closed
        locked = self.submit_busy or self.pending is not None or self.journal_error is not None
        for field in (self.root_edit, self.chunk_edit, self.max_file_edit):
            field.setEnabled(current and not locked)
        self.validate_button.setEnabled(current and not locked)
        self.native_prepare_button.setEnabled(
            current and not locked and not self.prepare_busy and not self.binding_busy
            and self.draft is not None)
        self.prepare_button.setEnabled(
            current and not locked and not self.prepare_busy and self.draft is not None
            and self.client is not None and self.journal is not None)
        self.request_button.setEnabled(
            current and not locked and not self.prepare_busy and self.prepared is not None
            and self.workspace is not None)
        self.retry_button.setEnabled(
            self.pending is not None and not self.pending_restored and not self.submit_busy
            and not self.closed and not self.binding_busy and self.journal_error is None)
        self.binding_button.setEnabled(
            self.pending is not None and self.pending.workspace_revision is not None
            and not self.submit_busy and not self.binding_busy and not self.closed
            and self.journal_error is None and self.client.byte_submission_recipient() == self.pending.data["recipient"])
        self.open_job_button.setEnabled(self.last_receipt is not None and not self.closed)
        self.details_toggle.setEnabled(self.draft is not None or self.pending is not None)
        if self.draft is None and self.pending is None:
            self.details_toggle.setChecked(False)
        self._show_pending()

    def _show_pending(self):
        if self.journal_error is not None:
            self.pending_label.setText(
                "Журнал исходного запроса недоступен. Отправка закрыта; сохранённые данные не удаляются.")
            self.pending_label.setToolTip(str(self.journal_error))
        elif self.pending is not None:
            data = self.pending.data
            command = self.pending.prepared.command
            project = self.pending.prepared.plan.to_dict()["project_id"]
            if self.pending_restored:
                if self.client.byte_submission_recipient() != data["recipient"]:
                    self.binding_state = "ENDPOINT_MISMATCH"
                note = {
                    "ENDPOINT_MISMATCH": "Адрес исходного сервера изменился; повтор закрыт.",
                    "AUTH_CONTEXT_UNVERIFIED": "Не подтверждён исходный контекст авторизации; повтор закрыт.",
                    "WORKSPACE_MISMATCH": "Исходное серверное хранилище не совпадает; повтор закрыт.",
                    "IDENTITY_UNAVAILABLE": "Исходное серверное хранилище недоступно для проверки; повтор закрыт.",
                }.get(self.binding_state, "Исходное серверное хранилище ещё не подтверждено; повтор закрыт.")
            else:
                note = "Исход передачи не подтверждён. Повтор сохраняет исходные ID, параметры, ревизию и адресата."
            plan = self.pending.prepared.plan.to_dict()
            self.source_label.setText(
                "Исходный файл: " + plan["source_record"]["relative_path"]
                + ". Параметры сохранены в исходном запросе.")
            self.details.setPlainText(
                "Исходный проект: " + project
                + "\nИсходная запись: " + plan["source_record"]["id"]
                + "\nИсходная папка: " + plan["root"]
                + "\nРазмер блока (байт): " + str(plan["chunk_bytes"])
                + "\nПредел размера (байт): " + str(plan["max_file_bytes"])
                + "\nJob: " + self.pending.prepared.spec.to_dict()["id"]
                + "\nCommand: " + command.command_id
                + "\nOriginal queue revision: " + command.expected_revision
                + "\nRecipient: " + str(data["recipient"])
                + "\nOriginal workspace guard: " + (self.pending.workspace_revision or "NOT_PROVIDED")
                + "\nOriginal auth confirmation policy: "
                + (self.pending.auth_confirmation_policy or "NOT_PROVIDED; live memory only"))
            if self.pending_restored:
                self.phase = {
                    "ENDPOINT_MISMATCH": "ORIGINAL_ENDPOINT_MISMATCH",
                    "AUTH_CONTEXT_UNVERIFIED": "UNVERIFIED_AUTH_CONTEXT",
                    "WORKSPACE_MISMATCH": "WORKSPACE_RECIPIENT_MISMATCH",
                }.get(self.binding_state, "UNVERIFIED_WORKSPACE_IDENTITY")
                self.state_label.setText("Исходный запрос сохранён. " + note)
            self.pending_label.setText("Исходный проект: " + project + ". " + note)
            self.pending_label.setToolTip(
                (self.phase if self.pending_restored else "OUTCOME_UNCONFIRMED")
                + "\nCommand: " + command.command_id + "\nOriginal queue revision: "
                + command.expected_revision + "\nRecipient: " + str(data["recipient"]))
        elif self.last_receipt is not None:
            self.pending_label.setText(
                "Задание принято: " + self.receipt_job + ". Выполнение, чтение CZI и научный результат не подтверждены.")
        else:
            self.pending_label.clear()

    def _invalidate(self):
        self.scope_revision += 1
        self.prepared = self.attempt = self.workspace = None

    def _ensure_journal(self, environment_kind):
        if self.client is None or self.journal is not None or self.journal_error is not None:
            return
        try:
            self.journal = PendingByteJournal(
                self.client.pending_directory, namespace_id=self.namespace_id,
                environment_kind=environment_kind)
            self.pending = self.journal.load()
            self.pending_restored = self.pending is not None
        except (PendingCommandError, OSError) as error:
            self.journal_error = error

    def clear_scope(self):
        self._invalidate()
        self.view = self.source_id = self.draft = None
        self.project_id = self.environment_kind = self.registry_revision = None
        self.phase = "SOURCE_NOT_CONFIRMED"
        self.source_label.setText("Выберите зарегистрированный источник на вкладке деклараций.")
        self.state_label.setText("Актуальный источник не подтверждён; проверка параметров закрыта.")
        self.details.clear()
        self._controls()

    def set_scope(self, view, *, project_id, environment_kind, registry_revision):
        self._invalidate()
        self._ensure_journal(environment_kind)
        if self.journal is not None and self.journal.environment_kind != environment_kind:
            self.journal_error = PendingCommandError("Environment changed; preserve original pending journal.")
        if project_id != self.last_project:
            for field in (self.root_edit, self.chunk_edit, self.max_file_edit):
                field.clear()
        self.last_project = project_id
        self.view, self.project_id, self.environment_kind = view, project_id, environment_kind
        self.registry_revision = registry_revision
        self.source_id = self.draft = None
        self.phase = "SOURCE_NOT_SELECTED"
        self.state_label.setText("Выберите явную запись источника; первая строка не выбирается автоматически.")
        self._controls()

    def set_source(self, source_id):
        self._invalidate()
        rows = [] if self.view is None else [
            row.to_dict() for row in self.view.sources if row.to_dict()["id"] == source_id]
        self.draft = None
        self.details.clear()
        self.source_id = source_id if len(rows) == 1 else None
        if not rows:
            self.phase = "SOURCE_NOT_SELECTED" if self.view is not None else "SOURCE_NOT_CONFIRMED"
            self.source_label.setText("Текущая запись источника не выбрана.")
        else:
            row = rows[0]
            self.phase = "PARAMETERS_REQUIRED"
            self.source_label.setText(
                row["relative_path"] + "; заявленный размер: " + str(row["size_bytes"]) + " байт."
                + (" Полная контрольная сумма не зарегистрирована." if row["content_sha256"] is None
                   else " Контрольная сумма заявлена; байты ещё не сверены."))
            self.source_label.setToolTip("Source revision: " + row["id"] + "\nLocator: " + row["locator"])
            self.state_label.setText("Укажите параметры явно. Доступность и готовность источника не подтверждены.")
        self._controls()

    def _changed(self, *_):
        self._invalidate()
        self.draft = None
        self.details.clear()
        if self.source_id is not None and self.view is not None:
            self.phase = "PARAMETERS_CHANGED"
            self.state_label.setText("Параметры изменены; прежний черновик больше не используется.")
        self._controls()

    def validate_parameters(self):
        if not self.validate_button.isEnabled():
            return
        try:
            draft = build_byte_check_draft(
                self.view, project_id=self.project_id, environment_kind=self.environment_kind,
                registry_revision=self.registry_revision, expected_namespace_id=self.namespace_id,
                expected_fingerprint=self.fingerprint, source_revision_id=self.source_id,
                root_text=self.root_edit.text(), chunk_text=self.chunk_edit.text(),
                max_file_text=self.max_file_edit.text())
        except ClientError as error:
            self.draft = None
            self.phase = "INVALID_PARAMETERS"
            self.state_label.setText(error.message_ru)
            self.state_label.setToolTip(error.code)
            self.details.clear()
            self._controls()
            return
        self.draft = draft
        self.phase = "LOCAL_DRAFT"
        self.state_label.setText(
            "Параметры связаны с выбранной записью. Это локальный черновик; серверный запрос не подготовлен.")
        self.details.setPlainText(
            "Plan SHA256: " + draft.plan_sha256 + "\nProject: " + self.project_id
            + "\nRegistry revision: " + self.registry_revision
            + "\nSource manifest: " + draft.to_dict()["source_manifest_revision"])
        self._controls()
        self.draftReady.emit(draft)

    def open_native_preparation(self):
        if not self.native_prepare_button.isEnabled():
            return
        try:
            current = build_byte_check_draft(
                self.view, project_id=self.project_id, environment_kind=self.environment_kind,
                registry_revision=self.registry_revision, expected_namespace_id=self.namespace_id,
                expected_fingerprint=self.fingerprint, source_revision_id=self.source_id,
                root_text=self.root_edit.text(), chunk_text=self.chunk_edit.text(),
                max_file_text=self.max_file_edit.text())
            if current.to_dict() != self.draft.to_dict():
                raise ClientError("UI_NATIVE_HANDOFF_STALE", "Параметры или декларация изменились.")
        except (ClientError, ValueError, TypeError, AttributeError) as error:
            self.state_label.setText("План файла не подтверждён; переход к native-форме закрыт.")
            self.state_label.setToolTip(getattr(error, "code", "UI_NATIVE_HANDOFF_INVALID"))
            return
        self.nativePreparationRequested.emit(current)

    def prepare_request(self):
        if not self.prepare_button.isEnabled():
            return
        self.prepare_busy = True
        self.serial += 1
        token = ("prepare", self.serial, self.scope_revision)
        self.active_prepare = token
        plan = self.draft
        self.prepared = None
        self.phase = "PREPARING"
        self.state_label.setText("Сервер проверяет связь деклараций; файл не открывается и задание не создаётся…")
        self._controls()
        def prepare():
            workspace = self.client.workspace_identity(
                namespace_id=self.namespace_id, source_fingerprint=self.fingerprint,
                environment_kind=plan.to_dict()["source_record"]["environment_kind"])
            if self.closed:
                raise ClientError("UI_CLOSED", "Панель закрыта до чтения очереди.")
            queue = self.client.snapshot("/v1/jobs", force=True)
            if self.closed:
                raise ClientError("UI_CLOSED", "Панель закрыта до подготовки запроса.")
            attempt = BytePreparationAttempt.create(plan, queue)
            return attempt, self.client.prepare_byte_job(
                attempt, workspace_revision=workspace.revision), workspace
        self.calls.submit(token, prepare)

    def _done(self, token, value):
        if self.closed:
            return
        if token[0] == "binding":
            if token != self.active_binding or self.pending is None:
                return
            self.binding_busy = False
            try:
                self.journal.verify_original(self.pending)
            except PendingCommandError as error:
                self.journal_error = error
            else:
                self.pending_restored = not (
                    self.pending.auth_confirmation_policy == LOCAL_AUTH_POLICY
                    or self.client.confirms_byte_origin(self.pending))
                self.binding_state = (
                    "AUTH_CONTEXT_UNVERIFIED" if self.pending_restored else
                    "VERIFIED_LOCAL_AUTH_POLICY" if self.pending.auth_confirmation_policy == LOCAL_AUTH_POLICY
                    else "VERIFIED_LIVE_AUTH")
                self.phase = "UNVERIFIED_AUTH_CONTEXT" if self.pending_restored else "OUTCOME_UNCONFIRMED"
                self.state_label.setText(
                    "Исходное хранилище совпадает. "
                    + ("Исходный контекст авторизации не подтверждён; повтор закрыт."
                       if self.pending_restored else "Повтор исходного запроса выбирается отдельно."))
            self._controls()
            return
        if token[0] == "prepare":
            if token != self.active_prepare:
                return
            self.prepare_busy = False
            if token[2] != self.scope_revision:
                self._controls()
                return
            self.attempt, self.prepared, self.workspace = value
            self.phase = "PREPARED_NOT_SUBMITTED"
            self.state_label.setText(
                "Серверный запрос подготовлен. Нажмите отправку отдельно. "
                "Ревизия очереди ещё не перепроверена; допуск исполнителя и доступность файла не подтверждены.")
            self.details.setPlainText(
                "Plan SHA256: " + self.prepared.plan.plan_sha256
                + "\nCommand: " + self.prepared.command.command_id
                + "\nOriginal queue revision: " + self.prepared.command.expected_revision
                + "\nSubmission: NOT_SUBMITTED; queue revision freshness: NOT_REVALIDATED")
            self._controls()
            return
        if token != self.active_submit or self.pending is None:
            return
        prepared = self.pending.prepared
        jid = prepared.spec.to_dict()["id"]
        if (not isinstance(value, AdministrativeReceipt) or value.http_status != 202
                or value.command_id != prepared.command.command_id
                or value.environment_kind != prepared.command.environment_kind
                or value.body.get("job_id") != jid or not sha(value.new_revision)
                or value.body.get("accepted") is not True
                or value.body.get("command_id") != value.command_id
                or value.body.get("environment_kind") != value.environment_kind
                or value.body.get("new_revision") != value.new_revision):
            self._failed(token, ClientError("UI_INVALID_BYTE_RECEIPT", "Ответ не подтверждает исходное задание."))
            return
        self.submit_busy = False
        self.last_receipt = value
        self.receipt_project = prepared.plan.to_dict()["project_id"]
        self.receipt_job = jid
        try:
            self.journal.resolve(self.pending)
        except PendingCommandError as error:
            self.journal_error = error
        else:
            self.client.forget_byte_origin(self.pending)
            self.pending = None
        self.phase = "ACCEPTED_NOT_EXECUTION"
        self.state_label.setText(
            "Сервер принял создание задания. Это не подтверждает запуск, завершение или чтение исходного файла.")
        self._controls()

    def submit_prepared(self):
        if not self.request_button.isEnabled():
            return
        try:
            if self.workspace is None:
                raise PendingCommandError("No original workspace guard; do not send.")
            record = PendingByteCommand.create(
                self.attempt, self.prepared, workspace=self.workspace,
                auth_confirmation_policy=LOCAL_AUTH_POLICY, **{k: v for k, v in
                    self.client.byte_submission_recipient().items() if k in {"host", "port"}})
            self.journal.save_before_submit(record)
        except (PendingCommandError, OSError) as error:
            self.journal_error = error
            self._controls()
            return
        self.client.remember_byte_origin(record)
        self.pending, self.pending_restored = record, False
        self.binding_state = "VERIFIED_LIVE_AUTH"
        self.prepared = self.attempt = self.workspace = None
        self._send_original()

    def _send_original(self):
        try:
            self.journal.verify_original(self.pending)
            if self.client.byte_submission_recipient() != self.pending.data["recipient"]:
                raise PendingCommandError("Recipient changed; do not rebound the original command.")
        except PendingCommandError as error:
            self.journal_error = error
            self._controls()
            return
        record = self.pending
        if (record.workspace_revision is not None
                and record.auth_confirmation_policy != LOCAL_AUTH_POLICY
                and not self.client.confirms_byte_origin(record)):
            self.pending_restored, self.binding_state = True, "AUTH_CONTEXT_UNVERIFIED"
            self._controls()
            return
        command = record.prepared.command
        self.serial += 1
        token = ("submit", self.serial, command.command_id)
        self.active_submit = token
        self.submit_busy = True
        self.phase = "SUBMITTING"
        self.state_label.setText("Передача исходного запроса… Выполнение задания ещё не подтверждено.")
        self._controls()
        def send():
            if record.workspace_revision is None:
                return self.client.submit("POST", "/v1/jobs", command)
            self._verify_workspace(record)
            if self.closed:
                raise ClientError("UI_CLOSED", "Панель закрыта до передачи исходного запроса.")
            return self.client.submit("POST", "/v1/jobs", command,
                                      workspace_revision=record.workspace_revision)
        self.calls.submit(token, send)

    def _verify_workspace(self, record):
        if self.closed:
            raise ClientError("UI_CLOSED", "Панель закрыта до проверки исходной привязки.")
        if self.client.byte_submission_recipient() != record.data["recipient"]:
            raise ClientError("UI_ORIGINAL_ENDPOINT_MISMATCH", "Адрес исходного сервера изменился.")
        if record.workspace_revision is None:
            raise ClientError("UI_LEGACY_UNGUARDED_PENDING", "В исходном запросе отсутствует workspace guard.")
        data = record.data
        current = self.client.workspace_identity(
            namespace_id=data["namespace_id"], source_fingerprint=data["source_fingerprint"],
            environment_kind=data["environment_kind"])
        if current.revision != record.workspace_revision:
            raise ClientError("UI_WORKSPACE_RECIPIENT_MISMATCH", "Сервер использует другое хранилище.")
        return current

    def check_original_binding(self):
        if not self.binding_button.isEnabled():
            return
        try:
            self.journal.verify_original(self.pending)
        except PendingCommandError as error:
            self.journal_error = error
            self._controls()
            return
        record = self.pending
        self.binding_busy = True
        self.serial += 1
        token = ("binding", self.serial, record.prepared.command.command_id)
        self.active_binding = token
        self._controls()
        self.calls.submit(token, lambda: self._verify_workspace(record))

    def retry_original(self):
        if self.retry_button.isEnabled():
            self._send_original()

    def _failed(self, token, error):
        if self.closed:
            return
        if token[0] == "binding":
            if token != self.active_binding or self.pending is None:
                return
            self.binding_busy = False
            self.pending_restored = True
            self.binding_state = (
                "WORKSPACE_MISMATCH" if getattr(error, "code", None) in {
                    "UI_WORKSPACE_RECIPIENT_MISMATCH", "UI_INVALID_WORKSPACE_IDENTITY"}
                else "IDENTITY_UNAVAILABLE")
            self.state_label.setText("Исходная привязка не подтверждена; запрос сохранён без изменения.")
        elif token[0] == "prepare":
            if token != self.active_prepare:
                return
            self.prepare_busy = False
            if token[2] != self.scope_revision:
                self._controls()
                return
            self.prepared = self.attempt = self.workspace = None
            self.phase = "PREPARATION_FAILED"
            self.state_label.setText(
                getattr(error, "message_ru", "Подготовка запроса не подтверждена.")
                + " Задание не отправлено; текущие ревизии автоматически не подменяются.")
        elif token == self.active_submit and self.pending is not None:
            self.submit_busy = False
            command = self.pending.prepared.command
            code, status = getattr(error, "code", None), getattr(error, "status", None)
            definite = (isinstance(error, ClientError) and isinstance(code, str)
                        and not code.startswith("UI_") and code not in {
                            "COMMAND_ID_CONFLICT", "WORKSPACE_RECIPIENT_MISMATCH", "WORKSPACE_STORAGE_CHANGED"}
                        and error.command_id == command.command_id and type(status) is int
                        and (400 <= status < 500 and status not in {401, 403, 408, 425, 429}
                             or status == 501 and code == "UNSUPPORTED_ENDPOINT"))
            if definite:
                try:
                    self.journal.resolve(self.pending)
                except PendingCommandError as problem:
                    self.journal_error = problem
                else:
                    self.client.forget_byte_origin(self.pending)
                    self.pending = None
                self.phase = "REJECTED"
                self.state_label.setText(
                    getattr(error, "message_ru", "Сервер отклонил запрос.")
                    + " Новые ревизии не приняты автоматически; запросите актуальный контекст явно.")
            else:
                if code in {"UI_WORKSPACE_RECIPIENT_MISMATCH", "WORKSPACE_RECIPIENT_MISMATCH",
                            "UI_INVALID_WORKSPACE_IDENTITY", "UI_ORIGINAL_ENDPOINT_MISMATCH"}:
                    self.pending_restored, self.binding_state = True, "WORKSPACE_MISMATCH"
                elif status in {401, 403}:
                    self.pending_restored, self.binding_state = True, "AUTH_CONTEXT_UNVERIFIED"
                self.phase = "OUTCOME_UNCONFIRMED"
                self.state_label.setText(
                    "Ответ о приёме не подтверждён. Исходный запрос сохранён; новый запрос не создаётся.")
        self.state_label.setToolTip(str(error))
        self._controls()

    def open_job(self):
        if self.open_job_button.isEnabled():
            self.jobOpenRequested.emit(self.receipt_project, self.receipt_job)

    def closeEvent(self, event):
        self.closed = True
        # The original HTTP call may finish; closing is not a terminal receipt.
        self.calls.pool.waitForDone(31000)
        if self.journal is not None:
            self.journal.close()
        super().closeEvent(event)
