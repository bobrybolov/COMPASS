"""Separate explicit delayed CREATE UI. Mutation receipts survive stale/closed views."""
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,QPlainTextEdit,QPushButton,QVBoxLayout,QWidget)
from compass_czi63x.contracts import canonical, require
from compass_czi63x.sources import load_profile
from .async_calls import AsyncCalls
from .native_collection_client import PreparedCollectionPresentation, endpoint
from .native_collection_create import CollectionCreateGateway
from .native_collection_create_capability import read_create_capability
from .pending_collection_create_command import PendingCollectionCreateCommand
from .platform_panel import label
from .native_collection_recorded_original import handoff_recorded_collection_original


class NativeCollectionCreatePanel(QWidget):
    jobOpenRequested = Signal(str,str)
    metadataOriginalRequested = Signal(object)

    def __init__(self, client, *, namespace_id, fingerprint, profile_root,
                 current_prepared=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.profile_root = None if profile_root is None else Path(profile_root)
        self.current_prepared, self.history = current_prepared, history
        self.preview = self.gateway = self.outcome = self.bound_original = None
        self.capability = self.capability_context = self.origin_context = self.active = None
        self.preview_current = self.busy = self.closed = False
        self.serial = self.navigation_revision = 0
        self.phase = "NOT_PROVIDED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        layout.addWidget(label("CREATE создаёт отложенное задание отдельной командой. "
            "При независимо настроенном dispatcher работа может начаться; CREATE-квитанция "
            "не подтверждает старт, ресурсный допуск, результат или научную квалификацию."))
        self.state_label = label("Исходный metadata-черновик не выбран [NOT_PROVIDED].")
        self.scope_label = label("Исходные plan/command/workspace не предоставлены.")
        self.capability_label = label("Collection CREATE capability: NOT_PROVIDED.")
        layout.addWidget(self.state_label)
        layout.addWidget(self.scope_label)
        layout.addWidget(self.capability_label)
        self.capability_button = QPushButton("Проверить поддержку создания коллекции — только чтение")
        self.capability_button.clicked.connect(self.read_capability)
        layout.addWidget(self.capability_button)
        self.create_button = QPushButton("Создать отложенное задание коллекции (CREATE)")
        self.create_button.clicked.connect(self.create)
        layout.addWidget(self.create_button)
        self.retry_button = QPushButton("Явно повторить ту же исходную CREATE-команду")
        self.retry_button.clicked.connect(self.retry)
        layout.addWidget(self.retry_button)
        self.finalize_button = QPushButton("Завершить pending-запись принятой CREATE-команды")
        self.finalize_button.setToolTip("Точный архив сохраняется; worker не останавливается.")
        self.finalize_button.clicked.connect(self.finalize)
        layout.addWidget(self.finalize_button)
        self.open_job_button = QPushButton("Открыть отдельное фактическое состояние исходного задания")
        self.open_job_button.clicked.connect(self.open_job)
        layout.addWidget(self.open_job_button)
        self.metadata_original_button = QPushButton("Передать сохранённый исходный план для чтения коллекции")
        self.metadata_original_button.clicked.connect(self.open_recorded_original)
        layout.addWidget(self.metadata_original_button)
        self.metadata_original_label = label("Нужны сохранённый original и отдельная проверка полного workspace. "
            "Передача плана локальна: без HTTP и CREATE. Journal job/квитанция не устанавливают "
            "producer артефакта, COMMITTED или свежесть данных.")
        layout.addWidget(self.metadata_original_label)
        self.environment = QComboBox()
        self.environment.addItem("Среда сохранённой команды не предоставлена",None)
        self.environment.addItem("SYNTHETIC — тестовый журнал","SYNTHETIC")
        self.environment.addItem("REAL — журнал реальных объявленных источников","REAL")
        self.environment.currentIndexChanged.connect(self._controls)
        layout.addWidget(self.environment)
        self.restore_button = QPushButton("Прочитать сохранённый оригинал без отправки")
        self.restore_button.clicked.connect(self.restore)
        layout.addWidget(self.restore_button)
        self.details_toggle = QPushButton("Показать точную исходную команду / квитанцию")
        self.details_toggle.setCheckable(True)
        layout.addWidget(self.details_toggle)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(260)
        self.details.hide()
        self.details_toggle.toggled.connect(self.details.setVisible)
        layout.addWidget(self.details)
        layout.addWidget(label("UNKNOWN сохраняет исходные IDs, тело, endpoint, workspace и CAS. "
            "Восстановление и reconnect не отправляют команду. Повтор только отдельной кнопкой "
            "после свежей проверки того же получателя; автогенерации нового запроса нет."))
        layout.addStretch(1)
        self._controls()

    def _context(self):
        return (endpoint(self.client),self.client.snapshot_cache_info()["generation"],
            None if self.history is None else self.history.revision,self.navigation_revision)

    def _scope(self):
        if self.closed or self.bound_original is None or self.gateway is None:
            return False
        c = self.bound_original.context
        if self.history is not None and (self.history.current.screen_id != "S15"
                or self.history.current.project_id != c.biological_project_id):
            return False
        if self.outcome is not None:
            recipient = self.outcome.record.data["recipient"]
            return self.client.connection_endpoint() == {k:recipient[k] for k in ("host","port")}
        return self.preview_current and self.origin_context == self._context()

    def _cap_current(self):
        return bool(self._scope() and self.capability is not None
            and self.capability_context == self._context()
            and self.capability.original_key == self.bound_original.key
            and self.capability.status.supports_create_command)

    def _controls(self,*_):
        idle = not self.closed and not self.busy
        self.capability_button.setEnabled(idle and self._scope())
        self.create_button.setEnabled(bool(idle and self._cap_current()
            and self.preview is not None and self.outcome is None))
        unknown = self.outcome is not None and self.outcome.state in {"UNKNOWN","RESTORED_UNKNOWN"}
        repair = self.outcome is not None and self.outcome.state == "ACCEPTED_ARCHIVE_PENDING"
        self.retry_button.setEnabled(bool(idle and (repair or unknown and self._cap_current())))
        self.retry_button.setText("Сохранить подтверждённую квитанцию без повторной отправки"
            if repair else "Явно повторить ту же исходную CREATE-команду")
        self.finalize_button.setEnabled(bool(idle and self.outcome is not None
            and self.outcome.archive_saved and self.outcome.state != "ARCHIVED_ACCEPTED_CREATE_ONLY"))
        self.open_job_button.setEnabled(bool(idle and self._scope() and self.outcome is not None
            and self.outcome.receipt is not None))
        self.metadata_original_button.setEnabled(bool(idle and self.outcome is not None
            and self._cap_current()))
        restore = idle and self.preview is None and self.outcome is None and self.profile_root is not None
        self.environment.setEnabled(restore)
        self.restore_button.setEnabled(restore and self.environment.currentData() is not None)

    def _capture_live(self):
        require(self._scope(), "Current CREATE recipient/context required.",
            code="UI_COLLECTION_READ_REVOKED",status=409)
        if self.outcome is None and self.current_prepared is not None:
            view = self.current_prepared()
            require(isinstance(view,PreparedCollectionPresentation)
                and view.attempt.key == self.preview.attempt.key
                and view.prepared.data_json == self.preview.prepared.data_json,
                "Current prepared collection changed; no command rebinding.",
                code="UI_COLLECTION_ORIGINAL_CHANGED",status=409)

    def _render(self):
        record = self.outcome.record if self.outcome is not None else (
            None if self.preview is None else PendingCollectionCreateCommand.create(
                self.preview,**self.client.connection_endpoint()))
        if record is not None:
            d = record.data
            source = d["source_plan"]
            self.scope_label.setText(d["environment_kind"]+" · проект "+source["project_id"]
                +" · исходный job "+record.job_id+"\nCommand ID: "+record.command.command_id
                +"\nCollection SHA256: "+d["prepared"]["plan_sha256"]
                +"\nЗаписанное принятие команды не является выполнением, coverage или biological n.")
            self.details.setPlainText(canonical(dict(original=d,
                receipt=None if self.outcome is None or self.outcome.receipt is None else self.outcome.receipt.body)))
        if self.capability is not None:
            d = self.capability.status.to_dict()
            self.capability_label.setText("CREATE: "+d["enqueue_capability"]
                +"; configuration: "+d["configuration_state"]+"; dispatch: "+d["dispatch_state"]
                +"\nRecorded attempts "+str(d["started_attempts"])+"/"+str(d["terminal_attempts"])
                +"; runtime "+d["runtime_qualification"]+"; science "+d["scientific_dispatch"]
                +". Это не current RAM/disk/capacity или scientific coverage.")
        texts = {
            "DRAFT_SELECTED":"Исходный черновик выбран. Capability ещё не запрошен; команды не отправлялись.",
            "CREATE_SUPPORTED":"Поддержка только CREATE подтверждена для этого контекста. Создание — отдельная кнопка.",
            "UNKNOWN":"UNKNOWN — исход CREATE не подтверждён. Сохранён точный оригинал; задания могли быть созданы. Автоповтора нет.",
            "RESTORED_UNKNOWN":"Восстановлен UNKNOWN; восстановление команду не отправляло. Исходные IDs и получатель сохранены.",
            "ACCEPTED_CREATE_COMMAND_ONLY":"Исходная CREATE-команда принята. Старт, ресурсы, outcome и science здесь не подтверждены.",
            "ACCEPTED_HISTORICAL":"Принятие исходной CREATE сохранено, но текущий контекст отозван. Это историческая квитанция.",
            "ACCEPTED_ARCHIVE_PENDING":"Принятие подтверждено, архив не сохранён. Повтор POST закрыт; сохраните квитанцию отдельно.",
            "RESTORED_ACCEPTED_ARCHIVE":"Найден точный локальный принятый архив; текущее состояние задания не проверялось.",
            "ARCHIVED_ACCEPTED_CREATE_ONLY":"Pending завершён, точный архив принятия сохранён. Worker этим действием не остановлен.",
            "NO_PENDING":"Pending этой среды не найден. Это не нулевая очередь или пустой результат.",
        }
        if self.phase in texts:
            self.state_label.setText(texts[self.phase])
        self.state_label.setToolTip("" if self.outcome is None else self.outcome.error or "")
        self._controls()

    def set_original(self, view):
        if self.busy or self.outcome is not None and self.outcome.state != "ARCHIVED_ACCEPTED_CREATE_ONLY":
            self.state_label.setText("Сохранён прежний исход; новый черновик не меняет оригинал.")
            return False
        try:
            view = PreparedCollectionPresentation.parse(view.prepared.to_dict(),view.attempt)
            require(self.profile_root is not None,"Accepted local source root required.")
            if self.current_prepared is not None:
                current = self.current_prepared()
                require(current.attempt.key == view.attempt.key
                    and current.prepared.data_json == view.prepared.data_json,
                    "Current metadata draft changed; no journal rebinding.")
            c = view.attempt.original.context
            require(c.profile.project_id == self.namespace_id and c.profile.source_fingerprint == self.fingerprint,
                "Foreign CREATE profile.")
            gateway = CollectionCreateGateway(self.client,c.profile,self.profile_root)
            candidate = PendingCollectionCreateCommand.create(view,**self.client.connection_endpoint())
            restored = gateway.restore(c.environment_kind,candidate=candidate)
            self.gateway, self.outcome = gateway, restored
            self.preview = view if restored is None else None
            self.bound_original = view.attempt.original if restored is None else restored.record.original(gateway.profile)
            self.origin_context = self._context()
            self.preview_current = True
            self.capability = self.capability_context = None
            self.phase = "DRAFT_SELECTED" if restored is None else restored.state
            self.capability_label.setText("Collection CREATE capability: NOT_PROVIDED; отдельная проверка.")
            self._render()
            return True
        except Exception as error:
            self.state_label.setText("Исходный CREATE или private journal не подтверждён; отправка закрыта.")
            self.state_label.setToolTip(str(error))
            self.preview = None
            self.preview_current = False
            self._controls()
            return False

    def invalidate_preview(self):
        self.serial += 1
        self.preview_current = False
        self.origin_context = self.capability_context = self.capability = None
        mutation = self.active is not None and self.active[1] in {"create","retry","finalize"}
        if not mutation:
            self.active = None
            self.busy = False
            self.calls.discard_pending_reads()
            if self.outcome is None:
                self.preview = self.bound_original = None
                self.phase = "HISTORICAL_DRAFT"
                self.state_label.setText("Прежний неотправленный черновик отозван; явно выберите текущий оригинал заново.")
        elif self.outcome is None:
            self.state_label.setText("Контекст изменён; ожидается точный исход прежней команды. Это не отмена CREATE.")
        if self.outcome is not None:
            self._render()
            self.state_label.setText("Исторический исход. " + self.state_label.text())
        self.capability_label.setText("Прежняя capability историческая; новая проверка — отдельное действие.")
        self._controls()

    def navigation_changed(self):
        self.navigation_revision += 1
        self.invalidate_preview()

    def _token(self, kind):
        return (self.serial,kind,self._context(),
            None if self.bound_original is None else self.bound_original.key)

    def _start(self, kind, function, *, mutation=False):
        if self.closed or self.busy:
            return
        self.serial += 1
        token = self._token(kind)
        self.active, self.busy = token, True
        self.state_label.setText("Проверка исходного контекста / сохранение точного исхода…")
        self._controls()
        def current():
            return not self.closed and self.active == token and self._token(kind) == token and self._scope()
        invoke = lambda:function(current)
        if mutation:
            self.calls.submit(token,invoke)
        else:
            self.calls.submit_latest(token,invoke)

    def read_capability(self):
        if not self.capability_button.isEnabled():
            return
        try:
            self._capture_live()
        except Exception as error:
            self.state_label.setText("Текущий исходный черновик не подтверждён; capability RPC не отправлен.")
            self.state_label.setToolTip(str(error))
            return
        original = self.bound_original
        previous = self.capability if self.capability_context == self._context() else None
        self._start("capability",lambda guard:read_create_capability(
            self.client,self.profile_root,original,guard=guard,previous=previous))

    def create(self):
        if not self.create_button.isEnabled():
            return
        try:
            self._capture_live()
        except Exception as error:
            self.invalidate_preview()
            self.state_label.setText("Текущий черновик изменился; CREATE не отправлен.")
            self.state_label.setToolTip(str(error))
            return
        gateway, view, cap = self.gateway,self.preview,self.capability
        self._start("create",lambda guard:gateway.create(view,cap,guard=guard),mutation=True)

    def retry(self):
        if self.retry_button.isEnabled():
            gateway,outcome,cap = self.gateway,self.outcome,self.capability
            self._start("retry",lambda guard:gateway.retry_original(outcome,cap,guard=guard),mutation=True)

    def finalize(self):
        if self.finalize_button.isEnabled():
            gateway,outcome = self.gateway,self.outcome
            self._start("finalize",lambda guard:gateway.finalize(outcome),mutation=True)

    def restore(self):
        if not self.restore_button.isEnabled():
            return
        environment = self.environment.currentData()
        def read(guard):
            profile = load_profile(self.profile_root,expected_fingerprint=self.fingerprint)
            require(profile.project_id == self.namespace_id,"Foreign journal namespace.")
            gateway = CollectionCreateGateway(self.client,profile,self.profile_root)
            return gateway,gateway.restore(environment)
        self._start("restore",read)

    def open_recorded_original(self):
        # A separately requested authenticated workspace observation is required.
        # This action itself has no network call and preserves the CREATE outcome.
        self._controls()
        if not self.metadata_original_button.isEnabled():
            return
        try:
            self._capture_live()
            value = handoff_recorded_collection_original(self.client,self.profile_root,
                self.gateway.profile,self.outcome.record,self.capability)
            require(self._cap_current(),"Recorded original context was revoked.",
                code="UI_COLLECTION_READ_REVOKED",status=409)
        except Exception as error:
            self.metadata_original_label.setText("Передача исходного плана закрыта: контекст не подтверждён.")
            self.metadata_original_label.setToolTip(str(error))
            self.capability = self.capability_context = None
            self._controls()
            return
        self.metadata_original_label.setText("Передан только исходный PLAN из private-журнала. "
            "Исход CREATE не изменён. Отдельно выберите текущий COMMITTED артефакт и предел ответа; "
            "его producer будет проверен reader независимо от journal job.")
        self.metadataOriginalRequested.emit(value.original)

    def open_job(self):
        if self.open_job_button.isEnabled():
            gateway,outcome = self.gateway,self.outcome
            self._start("open",lambda guard:gateway.verify_original_recipient(outcome,guard=guard))

    def _done(self, token, value):
        if self.closed or token != self.active:
            return
        current = self._token(token[1]) == token
        self.active, self.busy = None, False
        if token[1] in {"capability","restore","open"} and not current:
            self.capability = self.capability_context = None
            self._controls()
            return
        if token[1] == "capability":
            try:
                self._capture_live()
            except Exception as error:
                self.invalidate_preview()
                self.state_label.setToolTip(str(error))
                return
            self.capability,self.capability_context = value,self._context()
            self.phase = "CREATE_SUPPORTED" if self.outcome is None else self.outcome.state
        elif token[1] == "restore":
            self.gateway,self.outcome = value
            self.preview = None
            self.bound_original = None if self.outcome is None else self.outcome.record.original(self.gateway.profile)
            self.phase = "NO_PENDING" if self.outcome is None else self.outcome.state
            self.capability = self.capability_context = None
        elif token[1] == "open":
            d = value.record.data
            self.jobOpenRequested.emit(d["source_plan"]["project_id"],value.record.job_id)
        else:
            if not current and value.receipt is not None and token[1] != "finalize":
                value = replace(value,state="ACCEPTED_HISTORICAL")
            self.outcome,self.preview = value,None
            self.bound_original = value.record.original(self.gateway.profile)
            self.capability = self.capability_context = None
            self.phase = value.state
        self._render()

    def _failed(self, token, error):
        if self.closed or token != self.active:
            return
        self.active,self.busy = None,False
        self.capability = self.capability_context = None
        self.phase = "LOCAL_OR_CONTEXT_ERROR"
        if token[1] in {"create","retry"} and self.outcome is None:
            self.preview = self.bound_original = None
            self.preview_current = False
        self.state_label.setText("Контекст/журнал не подтверждён. Оригиналы не удалены; "
            "при возможной передаче восстановите точную pending-запись.")
        self.state_label.setToolTip(str(error))
        self._controls()

    def closeEvent(self, event):
        self.closed = True
        self.invalidate_preview()
        self.calls.pool.waitForDone(31000)
        super().closeEvent(event)
