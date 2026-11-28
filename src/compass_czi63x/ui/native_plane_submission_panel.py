"""Explicit native RUN submission; durable original survives navigation and unknown replies."""
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget
from compass_czi63x.contracts import canonical
from compass_czi63x.sources import load_profile
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .native_plane_queue_presentation import PreparedNativePlanePresentation
from .native_plane_submission import NativePlaneCommandGateway
from .pending_native_plane_command import PendingNativePlaneCommand
from .platform_panel import label


class NativePlaneSubmissionPanel(QWidget):
    jobOpenRequested = Signal(str, str)

    def __init__(self, client, *, namespace_id, expected_fingerprint, profile_root=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, expected_fingerprint
        self.profile_root = None if profile_root is None else Path(profile_root)
        self.history, self.history_revision = history, None
        self.preview = self.gateway = self.outcome = self.active = None
        self.busy = self.closed = False
        self.serial = self.navigation_revision = 0
        self.phase = "NOT_SELECTED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Отдельная отправка исходной команды RUN. При настроенной native-очереди чтение CZI "
            "может начаться сразу. Квитанция принятия не подтверждает выполнение, результат или научную квалификацию."))
        self.state_label = label("Исходный подготовленный запрос не выбран; отправка закрыта.")
        self.scope_label = label("Среда и исходная задача не предоставлены.")
        layout.addWidget(self.state_label)
        layout.addWidget(self.scope_label)
        self.source_label = label("Файл и native-параметры не предоставлены.")
        self.plan_label = label()
        layout.addWidget(self.source_label)
        layout.addWidget(self.plan_label)
        self.submit_button = QPushButton("Отправить задачу чтения плоскости")
        self.submit_button.clicked.connect(self.submit_original)
        layout.addWidget(self.submit_button)
        self.retry_button = QPushButton("Повторить ту же исходную команду RUN")
        self.retry_button.clicked.connect(self.retry_original)
        layout.addWidget(self.retry_button)
        self.finalize_button = QPushButton("Завершить запись принятой команды")
        self.finalize_button.setToolTip("Точный принятый архив сохраняется. Эта кнопка не останавливает worker.")
        self.finalize_button.clicked.connect(self.finalize)
        layout.addWidget(self.finalize_button)
        self.open_job_button = QPushButton("Открыть фактическое состояние задания")
        self.open_job_button.clicked.connect(self.open_job)
        layout.addWidget(self.open_job_button)
        self.environment = QComboBox()
        self.environment.addItem("Среда незавершённого запроса не выбрана", None)
        self.environment.addItem("REAL — реальные зарегистрированные источники", "REAL")
        self.environment.addItem("SYNTHETIC — явно тестовая среда", "SYNTHETIC")
        self.environment.currentIndexChanged.connect(self._controls)
        layout.addWidget(self.environment)
        self.restore_button = QPushButton("Восстановить сохранённый исходный запрос")
        self.restore_button.clicked.connect(self.restore)
        layout.addWidget(self.restore_button)
        self.details_toggle = QPushButton("Показать точную исходную команду и квитанцию")
        self.details_toggle.setCheckable(True)
        layout.addWidget(self.details_toggle)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(220)
        layout.addWidget(self.details)
        self.details.hide()
        self.details_toggle.toggled.connect(self.details.setVisible)
        layout.addWidget(label(
            "UNKNOWN сохраняет исходные IDs, тело, endpoint, workspace и ревизию команды. "
            "Повтор выполняется только отдельным действием после проверки исходного контекста. "
            "Отдельного job-receipt lookup API пока нет; source receipt API здесь не используется."))
        self._controls()

    def _controls(self, *_):
        idle = not self.closed and not self.busy
        current = (self.history is None or (self.history.revision == self.history_revision
            and self.history.current.screen_id == "S15" and self.preview is not None
            and self.history.current.project_id == self.preview.attempt.context.biological_project_id))
        self.submit_button.setEnabled(idle and current and self.preview is not None and self.outcome is None)
        unknown = self.outcome is not None and self.outcome.state in {
            "UNKNOWN", "RESTORED_UNKNOWN", "ACCEPTED_ARCHIVE_PENDING"}
        self.retry_button.setEnabled(idle and unknown)
        repair = self.outcome is not None and self.outcome.receipt is not None
        self.retry_button.setText("Сохранить подтверждённое принятие без отправки" if repair
                                  else "Повторить ту же исходную команду RUN")
        self.finalize_button.setEnabled(bool(idle and self.outcome is not None
            and self.outcome.archive_saved and self.outcome.state != "ARCHIVED_ACCEPTED_COMMAND_ONLY"))
        self.open_job_button.setEnabled(bool(idle and self.outcome is not None and self.outcome.receipt is not None))
        can_restore = idle and self.preview is None and self.outcome is None and self.profile_root is not None
        self.environment.setEnabled(can_restore)
        self.restore_button.setEnabled(bool(can_restore and self.environment.currentData() is not None))

    def _render(self):
        record = (self.outcome.record if self.outcome is not None else
            None if self.preview is None else PendingNativePlaneCommand.create(
                self.preview, **self.client.connection_endpoint()))
        if record is not None:
            data = record.data
            self.scope_label.setText(data["environment_kind"] + " · проект " + data["biological_project_id"]
                + " · исходная задача " + record.job_id + " · native/worker/scientific outcome не наблюдался этой карточкой.")
            source, params = data["source_plan"], data["request"]["native_parameters"]
            self.source_label.setText("Файл: " + source["source_record"]["relative_path"]
                + "\nПапка источника: " + source["root"]
                + "\nЯвные native-индексы: " + canonical(params["selector"])
                + "\nПоколение: " + params["execution_generation"])
            self.plan_label.setText(
                "Reader из исходного плана: " + params["reader_identity"]["package"] + " "
                + params["reader_identity"]["version"] + "; квалификация: "
                + params["reader_identity"]["scientific_qualification"]
                + "\nОбъявленные пределы: массив " + str(params["plane_limits"]["max_array_bytes"])
                + " байт; metadata " + str(params["max_metadata_bytes"])
                + " байт; decoder cores " + str(params["plane_limits"]["decoder_cores"])
                + ". Текущий ресурсный допуск здесь не наблюдался.")
            self.details.setPlainText(canonical(dict(original=data,
                receipt=None if self.outcome is None or self.outcome.receipt is None else self.outcome.receipt.body)))
        texts = {
            "DRAFT_SELECTED":"Исходная команда выбрана. Отправка и возможное чтение CZI — отдельная кнопка.",
            "UNKNOWN":"Исход передачи не подтверждён. Сохранена исходная команда RUN; чтение могло начаться. Автоповтора нет.",
            "RESTORED_UNKNOWN":"Сохранён исходный UNKNOWN. Чтение могло начаться; разрешён только явный повтор той же команды.",
            "ACCEPTED_COMMAND_ONLY":"Команда принята; чтение могло начаться. Фактические job/attempts читаются отдельно.",
            "RESTORED_ACCEPTED_ARCHIVE":"Найден точный локальный принятый архив. Текущее состояние job/worker не перепроверено.",
            "ACCEPTED_ARCHIVE_PENDING":"Принятие подтверждено, но архив не сохранён. Повторная отправка закрыта; сохраните исход.",
            "ARCHIVED_ACCEPTED_COMMAND_ONLY":"Точный принятый архив сохранён, pending завершён. Состояние worker смотрите отдельно.",
            "NO_PENDING":"Незавершённой команды этой среды нет. Это не состояние CZI или очереди.",
        }
        self.state_label.setText(texts.get(self.phase, self.state_label.text()))
        self.state_label.setToolTip("" if self.outcome is None else self.outcome.error or "")
        self._controls()

    def set_original(self, view):
        if self.busy or (self.outcome is not None and self.outcome.state != "ARCHIVED_ACCEPTED_COMMAND_ONLY"):
            self.state_label.setText("Сохранён прежний исход. Новый запрос не меняет его адресата.")
            return False
        try:
            if not isinstance(view, PreparedNativePlanePresentation):
                raise ValueError("typed independent original required")
            view = PreparedNativePlanePresentation.parse(view.prepared.to_dict(), attempt=view.attempt)
            profile = view.attempt.context.profile
            if profile.project_id != self.namespace_id or profile.source_fingerprint != self.fingerprint:
                raise ValueError("foreign native original")
            gateway = NativePlaneCommandGateway(self.client, profile)
            record = PendingNativePlaneCommand.create(view, **self.client.connection_endpoint())
            restored = gateway.restore(record.data["environment_kind"])
        except Exception as error:
            self.preview = None
            self.state_label.setText("Исходная команда или локальный журнал не подтверждены; отправка закрыта.")
            self.state_label.setToolTip(str(error))
            self._controls()
            return False
        self.gateway, self.outcome = gateway, restored
        self.history_revision = None if self.history is None else self.history.revision
        self.preview = None if restored is not None else view
        self.phase = "DRAFT_SELECTED" if restored is None else restored.state
        self._render()
        return True

    def navigation_changed(self):
        self.navigation_revision += 1
        # A frozen command with UNKNOWN/acceptance survives; an unsubmitted preview
        # must be explicitly selected again. Never discard a mutation callback.
        if not self.busy and self.outcome is None and self.preview is not None:
            self.preview = self.gateway = None
            self.phase = "HISTORICAL_DRAFT"
            self.state_label.setText("Прежний черновик отозван навигацией; выберите исходную команду заново.")
        self._controls()

    def _start(self, kind, function):
        if self.closed or self.busy:
            return
        self.serial += 1
        token = (self.serial, kind)
        if kind == "open":
            token += (self.navigation_revision, None if self.history is None else self.history.revision,
                      self.client.snapshot_cache_info()["generation"],
                      tuple(sorted(self.client.connection_endpoint().items())), self.outcome.record.sha256)
        self.active = token
        self.busy = True
        self.state_label.setText("Сохранение исходной команды и проверка её контекста…" if kind == "submit"
                                 else "Проверка исходного сохранённого запроса…")
        self._controls()
        # Mutations use submit, never discard_pending_reads/submit_latest.
        self.calls.submit(token, function)

    def submit_original(self):
        if not self.submit_button.isEnabled():
            return
        gateway, view = self.gateway, self.preview
        self._start("submit", lambda:(gateway, gateway.submit_draft(view)))

    def retry_original(self):
        if not self.retry_button.isEnabled():
            return
        gateway, outcome = self.gateway, self.outcome
        self._start("retry", lambda:(gateway, gateway.retry_original(outcome)))

    def finalize(self):
        if not self.finalize_button.isEnabled():
            return
        gateway, outcome = self.gateway, self.outcome
        self._start("finalize", lambda:(gateway, gateway.finalize(outcome)))

    def restore(self):
        if not self.restore_button.isEnabled():
            return
        environment = self.environment.currentData()
        def read():
            profile = load_profile(self.profile_root, expected_fingerprint=self.fingerprint)
            if profile.project_id != self.namespace_id:
                raise ValueError("foreign namespace")
            gateway = NativePlaneCommandGateway(self.client, profile)
            return gateway, gateway.restore(environment)
        self._start("restore", read)

    def _done(self, token, value):
        if token != self.active or self.closed:
            return
        self.active, self.busy = None, False
        if token[1] == "open" and (
                token[2] != self.navigation_revision
                or token[3] != (None if self.history is None else self.history.revision)
                or token[4] != self.client.snapshot_cache_info()["generation"]
                or token[5] != tuple(sorted(self.client.connection_endpoint().items()))
                or self.outcome is None or token[6] != self.outcome.record.sha256):
            # The read fence expires, never the accepted/UNKNOWN mutation original.
            self.phase = "HISTORICAL_OPEN_SUPPRESSED"
            self.state_label.setText("Переход отозван: контекст изменился. Исходная команда и квитанция сохранены.")
            self._controls()
            return
        self.gateway, self.outcome = value
        self.preview = None
        self.phase = "NO_PENDING" if self.outcome is None else self.outcome.state
        self._render()
        if token[1] == "open" and self.outcome is not None:
            self.jobOpenRequested.emit(self.outcome.record.data["biological_project_id"], self.outcome.record.job_id)

    def _failed(self, token, error):
        if token != self.active or self.closed:
            return
        self.active, self.busy = None, False
        # A journal write may have completed before failure. Force explicit restore.
        self.preview = None
        self.phase = "LOCAL_OR_CONTEXT_ERROR"
        self.state_label.setText("Исход не подтверждён. Сохранённые данные не удалены; восстановите исходный запрос.")
        self.state_label.setToolTip(str(error))
        self._controls()

    def open_job(self):
        if self.open_job_button.isEnabled():
            gateway, outcome = self.gateway, self.outcome
            self._start("open", lambda:(gateway, gateway.verify_original_recipient(outcome)))

    def closeEvent(self, event):
        self.closed = True
        self.calls.pool.waitForDone(31000)
        super().closeEvent(event)
