"""Explicit copy enqueue UI. Durable originals and UNKNOWN survive navigation; no replay."""
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox, QPlainTextEdit
from compass_czi63x.contracts import canonical
from compass_czi63x.sources import load_profile
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .input_copy_prepare_presentation import PreparedInputCopyPresentation
from .input_copy_submission import (
    InputCopyCommandGateway, InputCopySubmissionOutcome, PendingInputCopyCommand,
)
from .platform_panel import label


class InputCopySubmissionPanel(QWidget):
    jobOpenRequested = Signal(str, str)

    def __init__(self, client, *, namespace_id, expected_fingerprint, profile_root=None,
                 profile=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, expected_fingerprint
        self.profile_root, self.profile = profile_root, profile
        self.history = history
        self.preview = self.gateway = self.outcome = self.original = self.active = None
        self.previous_outcome = None
        self.serial = self.navigation_revision = 0
        self.basis_history = self.basis_generation = None
        self.busy = self.closed = self.send_attempted = False
        self.phase = "NOT_SELECTED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Подготовленная команда не передана; отправка закрыта.")
        self.scope_label = label("Исходная задача и адресат не предоставлены.")
        layout.addWidget(self.state_label)
        layout.addWidget(self.scope_label)
        layout.addWidget(label("Отправка отдельной кнопкой может сразу начать копирование байтов на настроенном сервере. "
            "Принятие команды не подтверждает готовую копию, отчёт, место файла или чтение CZI."))
        row = QHBoxLayout()
        self.submit_button = QPushButton("Отправить подготовленное задание копирования")
        self.archive_button = QPushButton("Сохранить известную квитанцию — без отправки")
        self.finalize_button = QPushButton("Завершить локальную запись принятой команды")
        self.open_job_button = QPushButton("Открыть состояние исходного задания")
        for button, action in ((self.submit_button,self.submit_original),
                (self.archive_button,self.archive_known),(self.finalize_button,self.finalize),
                (self.open_job_button,self.open_job)):
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.environment = QComboBox()
        self.environment.addItem("Выберите среду сохранённого запроса",None)
        self.environment.addItem("REAL — реальные источники","REAL")
        self.environment.addItem("SYNTHETIC — тестовые данные","SYNTHETIC")
        self.environment.currentIndexChanged.connect(self._controls)
        self.restore_button = QPushButton("Прочитать сохранённый исходный запрос")
        self.restore_button.clicked.connect(self.restore)
        row.addWidget(self.environment)
        row.addWidget(self.restore_button)
        layout.addLayout(row)
        self.original_text = QPlainTextEdit()
        self.original_text.setReadOnly(True)
        self.original_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.original_text.setMaximumHeight(260)
        layout.addWidget(self.original_text)
        self.diagnostics = label()
        layout.addWidget(self.diagnostics)
        layout.addWidget(label("Неподтверждённый исход сохраняет исходные IDs и адресата и блокирует другую отправку. "
            "Автоматического и ручного повтора команды здесь нет. Восстановление, сохранение квитанции и завершение "
            "локальной записи не отправляют команду и не останавливают задание."))
        self._controls()

    def _load_profile(self):
        profile = self.profile
        if profile is None:
            if self.profile_root is None:
                raise ClientError("UI_INPUT_COPY_PROFILE_REQUIRED","Профиль исходников не передан.")
            profile = load_profile(Path(self.profile_root), expected_fingerprint=self.fingerprint)
        if profile.project_id != self.namespace_id or profile.source_fingerprint != self.fingerprint:
            raise ClientError("UI_INPUT_COPY_PROFILE_CHANGED","Профиль не соответствует исходному пространству.")
        return profile

    def _current_preview(self):
        return (self.preview is not None and self.gateway is not None
            and self.client.connection_endpoint() == self.gateway.original_endpoint
            and self.client.snapshot_cache_info()["generation"] == self.basis_generation
            and (self.history is None or (self.history.revision == self.basis_history
                and self.history.current.screen_id == "S15"
                and self.history.current.project_id == self.preview.attempt.selection.project_id)))

    def _controls(self, *_):
        idle = not self.closed and not self.busy
        self.submit_button.setEnabled(bool(idle and not self.send_attempted
            and self.outcome is None and self._current_preview()))
        known = self.outcome is not None and self.outcome.receipt is not None
        self.archive_button.setEnabled(bool(idle and known and not self.outcome.archive_saved))
        self.finalize_button.setEnabled(bool(idle and known and self.outcome.archive_saved
            and self.outcome.state != "ARCHIVED_ACCEPTED_COMMAND_ONLY"))
        self.open_job_button.setEnabled(bool(idle and known))
        restore = idle and self.outcome is None and (self.profile is not None or self.profile_root is not None)
        bound_attempt = self.send_attempted and self.original is not None
        self.environment.setEnabled(bool(restore and not bound_attempt))
        same_environment = (not bound_attempt or self.environment.currentData() == self.original.data["environment_kind"])
        self.restore_button.setEnabled(bool(restore and same_environment and self.environment.currentData() is not None))

    def _render(self):
        if self.closed:
            return
        texts = {
            "DRAFT_SELECTED":"Исходная команда выбрана. Отправка и возможное копирование — отдельная кнопка.",
            "UNKNOWN":"Исход отправки не подтверждён. Копирование могло начаться. Исходный запрос сохранён; повтора нет.",
            "RESTORED_UNKNOWN":"Восстановлен неподтверждённый исход. Копирование могло начаться; другая отправка закрыта.",
            "ACCEPTED_COMMAND_ONLY":"Команда принята. Копирование могло начаться; готовая копия и отчёт ещё не подтверждены.",
            "ACCEPTED_ARCHIVE_PENDING":"Принятие подтверждено, но локальный архив не сохранён. Сохраните известную квитанцию без отправки.",
            "RESTORED_ACCEPTED_ARCHIVE":"Прочитана сохранённая квитанция принятия. Текущее состояние задания ещё не проверено.",
            "ARCHIVED_ACCEPTED_COMMAND_ONLY":"Принятая команда сохранена в архиве; локальная pending-запись завершена. Это не завершение копии.",
            "NO_PENDING":"Незавершённого локального запроса этой среды нет. Состояние серверных заданий этим не подтверждено.",
            "UNCONFIRMED_NO_LOCAL_ORIGINAL":"После попытки отправки локальный исход не найден. Исход неизвестен; новую отправку это не разрешает.",
        }
        if self.phase in texts:
            self.state_label.setText(texts[self.phase])
        record = self.outcome.record if self.outcome is not None else self.original
        if record is not None:
            data = record.data
            self.scope_label.setText(data["environment_kind"]+" · проект "+data["biological_project_id"]
                +" · исходная задача "+record.job_id+"\nАдресат: "+canonical(data["recipient"]))
            self.original_text.setPlainText(canonical(dict(original=data,
                receipt=None if self.outcome is None or self.outcome.receipt is None else self.outcome.receipt.body,
                archive_saved=False if self.outcome is None else self.outcome.archive_saved)))
        self._controls()

    def set_original(self, view):
        if self.closed or self.busy or self.send_attempted and (
                self.outcome is None or self.outcome.state != "ARCHIVED_ACCEPTED_COMMAND_ONLY"):
            self.state_label.setText("Сохранён прежний исход; новый черновик не меняет его адресата.")
            return False
        if self.outcome is not None and self.outcome.state != "ARCHIVED_ACCEPTED_COMMAND_ONLY":
            return False
        try:
            if not isinstance(view, PreparedInputCopyPresentation):
                raise ValueError("independent prepared copy required")
            view = PreparedInputCopyPresentation.parse(view.prepared.to_dict(),attempt=view.attempt)
            selection = view.attempt.selection
            if selection.namespace_id != self.namespace_id or selection.source_fingerprint != self.fingerprint:
                raise ValueError("foreign selected copy")
            if self.history is not None and (self.history.current.screen_id != "S15"
                    or self.history.current.project_id != selection.project_id):
                raise ValueError("foreign navigation context")
            # Freeze once at explicit transfer. Never create a new gateway on Send.
            gateway = InputCopyCommandGateway(self.client,self._load_profile())
            original = PendingInputCopyCommand.create(view,profile=gateway.profile,**gateway.original_endpoint)
            restored = gateway.restore(selection.environment_kind)
        except Exception as error:
            self.preview = None
            self._show_error(error)
            return False
        self.previous_outcome = self.outcome
        self.preview, self.gateway, self.original, self.outcome = view, gateway, original, restored
        self.basis_history = None if self.history is None else self.history.revision
        self.basis_generation = self.client.snapshot_cache_info()["generation"]
        self.send_attempted = restored is not None
        environment = original.data["environment_kind"] if restored is None else restored.record.data["environment_kind"]
        self.environment.setCurrentIndex(self.environment.findData(environment))
        self.phase = "DRAFT_SELECTED" if restored is None else restored.state
        self.diagnostics.clear()
        self._render()
        return True

    def navigation_changed(self):
        self.navigation_revision += 1
        self.preview = None
        # An explicit in-flight command and known/unknown original are never cancelled or replaced.
        if not self.closed and self.outcome is None:
            self.state_label.setText("Контекст изменился; неотправленный черновик отозван. Сохранённый исход не переназначен.")
        self._controls()

    def _start(self, kind, function):
        self.serial += 1
        token = (kind,self.serial,self.navigation_revision)
        self.active, self.busy = token, True
        self.state_label.setText("Выполняется отдельное действие: "+kind+"…")
        self._controls()
        self.calls.submit(token,function)

    def submit_original(self):
        self._controls()
        if not self.submit_button.isEnabled():
            return
        view,gateway = self.preview,self.gateway
        revision = self.navigation_revision
        self.send_attempted = True
        def send():
            if self.closed or revision != self.navigation_revision or not self._current_preview():
                raise ClientError("UI_INPUT_COPY_DRAFT_REVOKED","Неотправленный черновик отозван до отправки.")
            return gateway.submit_draft(view)
        self._start("send",send)

    def restore(self):
        self._controls()
        if not self.restore_button.isEnabled():
            return
        environment = self.environment.currentData()
        try:
            gateway = self.gateway or InputCopyCommandGateway(self.client,self._load_profile())
        except Exception as error:
            self._show_error(error);return
        self.gateway = gateway
        self._start("restore",lambda:gateway.restore(environment))

    def archive_known(self):
        self._controls()
        if self.archive_button.isEnabled():
            gateway,outcome = self.gateway,self.outcome
            self._start("archive",lambda:gateway.archive_known(outcome))

    def finalize(self):
        self._controls()
        if self.finalize_button.isEnabled():
            gateway,outcome = self.gateway,self.outcome
            self._start("finalize",lambda:gateway.finalize(outcome))

    def open_job(self):
        self._controls()
        if self.open_job_button.isEnabled():
            gateway,outcome = self.gateway,self.outcome
            self._start("open",lambda:gateway.verify_original_recipient(outcome))

    def _done(self,token,value):
        if token != self.active:
            return
        self.active,self.busy = None,False
        if token[0] == "restore" and value is None:
            self.phase = "UNCONFIRMED_NO_LOCAL_ORIGINAL" if self.send_attempted else "NO_PENDING"
            self._render();return
        if not isinstance(value,InputCopySubmissionOutcome):
            self._show_error(ClientError("UI_INVALID_INPUT_COPY_OUTCOME","Исходная квитанция не подтверждена."))
            return
        self.outcome,self.original = value,value.record
        self.send_attempted = True
        self.phase = value.state
        if self.closed:
            return
        self.environment.setCurrentIndex(self.environment.findData(value.record.data["environment_kind"]))
        self.diagnostics.setText(value.error or "")
        self._render()
        if token[0] == "open" and token[2] == self.navigation_revision:
            self.jobOpenRequested.emit(value.record.data["biological_project_id"],value.record.job_id)

    def _show_error(self,error):
        self.phase = "UNCONFIRMED" if self.send_attempted and self.outcome is None else "ERROR"
        if not self.closed:
            self.state_label.setText(ErrorPresentation.from_error(error).heading+
                (" Исход отправки не подтверждён; другая отправка закрыта." if self.phase=="UNCONFIRMED" else
                 " Сохранённый исход не изменён; новой отправки не было."))
            self.diagnostics.setText(str(error))
            self._controls()

    def _failed(self,token,error):
        if token != self.active:
            return
        self.active,self.busy = None,False
        self._show_error(error)

    def closeEvent(self,event):
        self.closed = True
        self.navigation_revision += 1
        self.preview = None
        self.calls.discard_pending_reads()
        super().closeEvent(event)
