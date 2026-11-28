"""Explicit native queue observation and metadata-only preparation component."""
from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (QHBoxLayout, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.native_plane_prepare import PrepareNativePlaneJobRequest
from compass_czi63x.sources import parse_json
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table, fill
from .native_plane_report_presentation import NativePlaneReportContext
from .native_plane_queue_presentation import NativePlanePreparationAttempt, NativePlaneQueueObservation
from .platform_panel import label
from .native_plane_preparation_form import NativePlanePreparationForm
from .native_plane_submission_panel import NativePlaneSubmissionPanel
from .native_collection_intent_panel import NativeCollectionIntentPanel
from .native_collection_preparation_panel import NativeCollectionPreparationPanel
from .native_collection_create_panel import NativeCollectionCreatePanel


class NativePlanePreparationPanel(QWidget):
    submissionRequested = Signal(object)
    recordedSupportRequested = Signal(object)
    recordedSupportInvalidated = Signal()
    collectionRequested = Signal(object)
    collectionInvalidated = Signal(str)
    """No implicit source selection or request template; original context is injected explicitly."""
    def __init__(self, client, *, namespace_id, expected_fingerprint, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.expected_fingerprint = client, namespace_id, expected_fingerprint
        self.history = history
        self.context = self.source_plan = self.view = self.active = None
        self.collection_origin = self.collection_pending = None
        self.source_history_revision = None
        self.serial = 0
        self.busy = self.closed = False
        self.phase = "NOT_BOUND"
        self.form_mode, self._form_sync = True, False
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Исходный план и запрос не предоставлены; подготовка закрыта.")
        layout.addWidget(self.state_label)
        self.source_binding_label = label("Исходная среда/декларация NOT_PROVIDED.")
        layout.addWidget(self.source_binding_label)
        layout.addWidget(label(
            "Подготовка одной native плоскости создаёт только черновик. "
            "Reader, индексы, лимиты, generation и leases задаются явно. "
            "Команда выполнения здесь не отправляется."))
        self.editor_mode_label = label("Режим: поля формы; параметры не предоставлены.")
        layout.addWidget(self.editor_mode_label)
        self.request_tabs = QTabWidget()
        self.request_tabs.setMinimumHeight(230)
        self.request_tabs.setMaximumHeight(340)
        self.form = NativePlanePreparationForm()
        self.form.requestChanged.connect(self._form_changed)
        self.request_tabs.addTab(self.form, "Параметры плоскости")
        raw_page = QWidget()
        raw_layout = QVBoxLayout(raw_page)
        raw_layout.addWidget(label(
            "Дополнительный ввод полного запроса. После ручного изменения JSON поля закрыты "
            "до явного импорта или очистки. Исходные source pins не заменяются."))
        self.request_input = QPlainTextEdit()
        self.request_input.setPlaceholderText("Полный prepare-native-plane-job-request/1 — без значений по умолчанию")
        self.request_input.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.request_input.textChanged.connect(self._raw_changed)
        self.request_input.setFixedHeight(90)
        raw_layout.addWidget(self.request_input)
        self.apply_request_button = QPushButton("Применить запрос к полям")
        self.apply_request_button.clicked.connect(self.import_request)
        raw_layout.addWidget(self.apply_request_button)
        self.request_tabs.addTab(raw_page, "Полный JSON — дополнительно")
        layout.addWidget(self.request_tabs)
        self.reset_form_button = QPushButton("Очистить параметры плоскости")
        self.reset_form_button.clicked.connect(self.reset_form)
        layout.addWidget(self.reset_form_button)
        self.prepare_button = QPushButton("Подготовить черновик команды")
        self.prepare_button.clicked.connect(self.prepare)
        layout.addWidget(self.prepare_button)
        self.open_submission_button = QPushButton("Открыть отдельную отправку исходной команды RUN")
        self.open_submission_button.clicked.connect(self.open_submission)
        layout.addWidget(self.open_submission_button)
        self.recorded_support_button = QPushButton("Открыть сопоставление плана с сохранённым metadata header")
        self.recorded_support_button.clicked.connect(self.open_recorded_support)
        layout.addWidget(self.recorded_support_button)
        self.collection_button = QPushButton("Добавить текущий черновик в явный список плоскостей")
        self.collection_button.clicked.connect(self.open_collection)
        layout.addWidget(self.collection_button)
        self.result_tabs = QTabWidget()
        self.result_tabs.setMinimumHeight(180)
        self.result_tabs.setMaximumHeight(300)
        self.table = table(["Поле", "Подготовленный запрос"])
        self.result_tabs.addTab(self.table,"Черновик")
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.result_tabs.addTab(self.raw,"Полный ответ")
        layout.addWidget(self.result_tabs)
        layout.addStretch(1)
        self._controls()

    def _context_current(self):
        return (self.context is not None and (self.history is None or (
            self.history.current.screen_id == "S15"
            and self.history.current.project_id == self.context.biological_project_id
            and self.history.revision == self.source_history_revision)))

    def _controls(self):
        self.prepare_button.setEnabled(bool(not self.closed and not self.busy
            and self._context_current() and self.source_plan is not None
            and self.request_input.toPlainText().strip()))
        editable = not self.closed and not self.busy
        self.request_input.setReadOnly(not editable)
        self.form.set_editable(bool(editable and self.form_mode and self._context_current() and self.source_plan))
        if self.context is None and self.source_binding_label.text() != "Исходная среда/декларация NOT_PROVIDED.":
            text = self.source_binding_label.text()
            if not text.startswith("Историческая привязка"):
                self.source_binding_label.setText("Историческая привязка; подготовка закрыта. " + text)
        self.apply_request_button.setEnabled(bool(editable and self._context_current()
            and self.source_plan is not None and self.request_input.toPlainText().strip()))
        self.reset_form_button.setEnabled(editable)
        self.open_submission_button.setEnabled(bool(editable and self._context_current()
            and self.view is not None and self.phase == "PREPARED_NOT_SUBMITTED"))
        self.recorded_support_button.setEnabled(self.open_submission_button.isEnabled())
        self.collection_button.setEnabled(bool(self.open_submission_button.isEnabled()
            and self.collection_origin is not None
            and self.collection_origin == self._collection_stamp()))

    def _form_changed(self, text):
        if self._form_sync:
            return
        self.form_mode = True
        self.editor_mode_label.setText("Режим: поля формы. Исходные source pins показаны без изменения.")
        with QSignalBlocker(self.request_input):
            self.request_input.setPlainText(text)
        self._request_changed()

    def _raw_changed(self):
        if self._form_sync:
            return
        self.form_mode = False
        self.editor_mode_label.setText(
            "Режим: полный JSON. Для изменения полей явно импортируйте запрос или очистите параметры.")
        self._request_changed()

    def _parsed_request(self):
        raw = self.request_input.toPlainText().encode()
        if len(raw) > 65536:
            raise ClientError("UI_NATIVE_REQUEST_TOO_LARGE", "Запрос превышает явный предел 65536 байт.")
        return PrepareNativePlaneJobRequest.from_dict(parse_json(raw, "native-plane-ui-request"))

    def open_submission(self):
        if not self.open_submission_button.isEnabled():
            return
        try:
            request = self._parsed_request()
            current = NativePlanePreparationAttempt.capture(
                context=self.context, source_plan=self.source_plan, request=request)
            if current.key != self.view.attempt.key:
                raise ValueError("shown draft differs from current explicit original")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.state_label.setText("Текущий исходный черновик не подтверждён; отправка не открыта.")
            self.state_label.setToolTip(str(error))
            return
        self.submissionRequested.emit(self.view)

    def support_attempt(self):
        if (self.closed or self.busy or not self._context_current() or self.view is None
                or self.phase != "PREPARED_NOT_SUBMITTED"):
            raise ClientError("UI_RECORDED_SUPPORT_PLANE_REQUIRED", "Нужен актуальный явно подготовленный черновик плоскости.")
        current = NativePlanePreparationAttempt.capture(
            context=self.context, source_plan=self.source_plan, request=self._parsed_request())
        if current.key != self.view.attempt.key:
            raise ClientError("UI_RECORDED_SUPPORT_PLANE_CHANGED", "Исходный запрос плоскости изменён; подстановки нет.")
        return current

    def _collection_stamp(self):
        # Optional new local capability; legacy preparation clients retain their existing path.
        endpoint = getattr(self.client, "connection_endpoint", None)
        if not callable(endpoint) or self.context is None or self.source_plan is None:
            return None
        return (tuple(sorted(endpoint().items())), self.client.snapshot_cache_info()["generation"],
                self.source_history_revision, self.context.key, self.source_plan.plan_sha256)

    def collection_attempt(self):
        attempt = self.support_attempt()
        if self.collection_origin is None or self.collection_origin != self._collection_stamp():
            raise ClientError("UI_COLLECTION_PREPARED_ORIGIN_CHANGED",
                "Нужна новая явная metadata-подготовка в текущем endpoint/cache/source контексте.")
        return attempt

    def open_collection(self):
        self._controls()
        if not self.collection_button.isEnabled():
            return
        try:
            attempt = self.collection_attempt()
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.state_label.setText("Текущий исходный черновик не подтверждён; список не открыт.")
            self.state_label.setToolTip(getattr(error, "code", "UI_COLLECTION_CURRENT_REQUIRED"))
            return
        self.collectionRequested.emit(attempt)

    def open_recorded_support(self):
        self._controls()
        if not self.recorded_support_button.isEnabled():
            return
        try:
            attempt = self.support_attempt()
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.state_label.setText("Исходный план не подтверждён; сопоставление с metadata не открыто.")
            self.state_label.setToolTip(str(error))
            return
        self.recordedSupportRequested.emit(attempt)

    def import_request(self):
        if not self.apply_request_button.isEnabled():
            return
        try:
            request = self._parsed_request()
            NativePlanePreparationAttempt.capture(
                context=self.context, source_plan=self.source_plan, request=request)
            self.form.load_request(request)
        except (ClientError, ValueError, TypeError, KeyError, RecursionError) as error:
            self.phase = "HISTORICAL_REQUEST" if self.view else "INVALID_REQUEST"
            self.state_label.setText("Запрос не импортирован; прежние поля и source pins сохранены.")
            self.state_label.setToolTip(getattr(error, "code", "UI_INVALID_NATIVE_REQUEST"))
            self._controls()
            return
        self.request_tabs.setCurrentWidget(self.form)

    def reset_form(self):
        self.form_mode = True
        self.form.bind_source(self.source_plan if self._context_current() else None)
        self.request_tabs.setCurrentWidget(self.form)

    def clear(self):
        self.recordedSupportInvalidated.emit()
        self.collection_origin = self.collection_pending = None
        self.collectionInvalidated.emit("source")
        self.serial += 1
        self.active = self.context = self.source_plan = self.view = None
        self.source_history_revision = None
        self.busy = False
        self.calls.discard_pending_reads()
        self.phase = "NOT_BOUND"
        self.source_binding_label.setText("Исходная среда/декларация NOT_PROVIDED.")
        self.table.setRowCount(0);self.raw.clear()
        self._form_sync = True
        try:
            self.form_mode = True
            self.form.bind_source(None)
            with QSignalBlocker(self.request_input):
                self.request_input.clear()
            self.editor_mode_label.setText("Режим: поля формы; параметры не предоставлены.")
        finally:
            self._form_sync = False
        self.state_label.setText("Исходный план и запрос не предоставлены; подготовка закрыта.")
        self._controls()

    def set_original_source(self, *, context, source_plan):
        self.clear()
        try:
            if not isinstance(context, NativePlaneReportContext) or not isinstance(source_plan, DeclaredBytePlan):
                raise ValueError("original source context/plan absent")
            c = NativePlaneReportContext.capture(profile=context.profile,
                biological_project_id=context.biological_project_id, source=context.source,
                environment_kind=context.environment_kind, workspace=context.workspace)
            p = DeclaredBytePlan.from_dict(source_plan.to_dict());s = p.to_dict()
            if (c.profile.project_id != self.namespace_id or c.profile.source_fingerprint != self.expected_fingerprint
                    or s["namespace_id"] != self.namespace_id or s["source_fingerprint"] != self.expected_fingerprint
                    or s["project_id"] != c.biological_project_id or s["source_record"] != c.source.to_dict()):
                raise ValueError("foreign independent original")
            self.context, self.source_plan = c, p
            self.source_history_revision = None if self.history is None else self.history.revision
            self.source_binding_label.setText(
                ("SYNTHETIC — тестовые данные; научный расчёт не выполнялся. " if c.environment_kind == "SYNTHETIC"
                 else "REAL — объявленная декларация; текущие CZI bytes NOT_REVALIDATED. ")
                + "Проект: " + c.biological_project_id + "; файл: " + c.source.to_dict()["relative_path"])
            self.source_binding_label.setToolTip("Source plan SHA256: " + p.plan_sha256
                + "\nSource fingerprint: " + s["source_fingerprint"])
            self.form.bind_source(p)
            self.phase = "REQUEST_NOT_PROVIDED"
            self.state_label.setText("Исходный план сохранён. Полный явный запрос ещё не задан.")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.phase = "INVALID_ORIGINAL"
            self.state_label.setText("Исходный план не подтверждён; подготовка закрыта.")
            if isinstance(error, ClientError):
                self.state_label.setToolTip(getattr(error,"code","UI_NATIVE_PLANE_ERROR"))
        self._controls()

    def navigation_changed(self):
        self.recordedSupportInvalidated.emit()
        self.collection_origin = self.collection_pending = None
        self.collectionInvalidated.emit("navigation")
        # A navigation revision invalidates deferred work, including a later return to the same project.
        self.serial += 1;self.active = None;self.busy = False
        self.calls.discard_pending_reads()
        if self.view is not None:
            self.phase = "HISTORICAL_CONTEXT"
            self.state_label.setText("Исторический черновик; навигационный контекст изменился.")
        if not self._context_current():
            self.context = self.source_plan = None
        self._controls()

    def _request_changed(self):
        self.recordedSupportInvalidated.emit()
        self.collection_origin = self.collection_pending = None
        self.collectionInvalidated.emit("request")
        self.serial += 1;self.active = None;self.busy = False
        self.calls.discard_pending_reads()
        if self.view is not None:
            self.phase = "HISTORICAL_REQUEST"
            self.state_label.setText("Исторический черновик; текущий запрос изменён.")
        self._controls()

    def prepare(self):
        self._controls()
        if not self.prepare_button.isEnabled():
            return
        try:
            request = self._parsed_request()
            attempt = NativePlanePreparationAttempt.capture(
                context=self.context, source_plan=self.source_plan, request=request)
        except (ClientError, ValueError, TypeError, KeyError, RecursionError) as error:
            self.phase = "INVALID_REQUEST"
            self.state_label.setText("Запрос повреждён или отличается от исходного плана; RPC не отправлен.")
            self.state_label.setToolTip(getattr(error,"code","UI_INVALID_NATIVE_REQUEST"))
            return
        self.collection_origin = self.collection_pending = None
        self.collectionInvalidated.emit("preparing")
        self.serial += 1
        history = None if self.history is None else self.history.begin_request("native-plane-preparation")
        token = (self.serial, attempt.key, history, self.client.snapshot_cache_info()["generation"])
        self.active, self.busy, self.phase = token, True, "PREPARING"
        self.collection_pending = (token, self._collection_stamp())
        self.state_label.setText("Подготовка metadata-черновика; чтение CZI и запуск не выполняются…")
        self._controls()
        self.calls.submit_latest(token, lambda:self.client.prepare_native_plane_job(attempt))

    def _accepts(self, token):
        return (not self.closed and token == self.active and self._context_current()
                and (self.history is None or self.history.accepts(token[2])))

    def _done(self, token, view):
        if not self._accepts(token):
            return
        if self.client.snapshot_cache_info()["generation"] != token[3]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст подготовки сброшен до принятия ответа."))
            return
        pending = self.collection_pending
        self.collection_origin = (pending[1] if pending is not None and pending[0] == token
            and pending[1] is not None and pending[1] == self._collection_stamp() else None)
        self.collection_pending = None
        self.active,self.busy,self.view,self.phase = None,False,view,"PREPARED_NOT_SUBMITTED"
        fill(self.table,view.rows)
        self.raw.setPlainText(canonical(view.prepared.to_dict()))
        self.state_label.setText("Черновик подготовлен; не отправлен, ресурсный допуск не предоставлен.")
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        if self.client.snapshot_cache_info()["generation"] != token[3]:
            error = ClientError("UI_CACHE_INVALIDATED","Контекст подготовки сброшен до принятия ответа.")
        self.active,self.busy = None,False
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Исторический черновик. " if self.view else "") + ErrorPresentation.from_error(error).heading)
        self.state_label.setToolTip(getattr(error,"code","UI_NATIVE_PLANE_ERROR"))
        recipient_changed = (getattr(error,"code",None) in {
            "UI_NATIVE_PLANE_WORKSPACE_CHANGED","UI_CACHE_INVALIDATED","UI_INVALID_WORKSPACE_IDENTITY"}
            or isinstance(error,ClientError) and error.status == 409
                and error.current_snapshot is not None
                and error.current_snapshot.resource_id == "platform/workspace")
        if recipient_changed:
            self.context = self.source_plan = None
        self._controls()

    def closeEvent(self, event):
        self.closed = True;self.active = None
        self.recordedSupportInvalidated.emit()
        self.collection_origin = self.collection_pending = None
        self.collectionInvalidated.emit("close")
        self._controls()
        self.calls.discard_pending_reads();super().closeEvent(event)


_UNSET = object()


class NativePlaneQueuePanel(QWidget):
    jobOpenRequested = Signal(str, str)
    def __init__(self, client, *, namespace_id, expected_fingerprint, environment=None, history=None, profile_root=None, parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.expected_fingerprint = client,namespace_id,expected_fingerprint
        self.environment = environment
        self.serial = 0
        self.view = self.active = None
        self.busy = self.closed = False
        self.phase = "NOT_LOADED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        page = QWidget();part = QVBoxLayout(page)
        part.addWidget(label("Native очередь приложения — наблюдение"))
        self.state_label = label("Состояние не прочитано; это не нулевая очередь.")
        part.addWidget(self.state_label)
        self.refresh_button = QPushButton("Обновить состояние native очереди")
        self.refresh_button.clicked.connect(lambda:self.refresh())
        part.addWidget(self.refresh_button)
        self.detail_tabs = QTabWidget()
        self.detail_tabs.setMinimumHeight(280)
        self.detail_tabs.setMaximumHeight(360)
        self.table = table(["Поле", "Сведения очереди"])
        self.detail_tabs.addTab(self.table,"Состояние")
        self.raw = QPlainTextEdit();self.raw.setReadOnly(True)
        self.raw.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.detail_tabs.addTab(self.raw,"Полные сведения")
        part.addWidget(self.detail_tabs)
        part.addWidget(label(
            "Очередь общая для приложения. Счётчики не задают biological n или покрытие проектов. "
            "Настройка, demand и пределы не являются observed caps. Исходный job/spec и явная ограниченная "
            "страница попыток читаются отдельно в S10. Массив не передаётся; научная квалификация не подтверждена."))
        part.addStretch(1)
        self.tabs.addTab(page,"Состояние очереди")
        self.preparation = NativePlanePreparationPanel(client,namespace_id=namespace_id,
            expected_fingerprint=expected_fingerprint,history=history)
        self.tabs.addTab(self.preparation,"Черновик — без запуска")
        self.submission = NativePlaneSubmissionPanel(client,namespace_id=namespace_id,
            expected_fingerprint=expected_fingerprint,profile_root=profile_root,history=history)
        self.submission.jobOpenRequested.connect(self.jobOpenRequested)
        self.preparation.submissionRequested.connect(self._open_submission)
        self.tabs.addTab(self.submission,"Отдельная отправка RUN")
        self.collection = NativeCollectionIntentPanel(client,
            current_attempt=self.preparation.collection_attempt, history=history)
        self.preparation.collectionRequested.connect(self._open_collection)
        self.preparation.collectionInvalidated.connect(self.collection.invalidate)
        self.tabs.addTab(self.collection, "Явный список — только план")
        self.collection_preparation = NativeCollectionPreparationPanel(client,
            current_original=self.collection.current_plan, namespace_id=namespace_id,
            fingerprint=expected_fingerprint, profile_root=profile_root, history=history,
            create_consumer=self._open_collection_create)
        self.collection.bindingInvalidated.connect(self.collection_preparation.invalidate)
        self.tabs.addTab(self.collection_preparation, "Подготовка коллекции — metadata")
        self.collection_create = NativeCollectionCreatePanel(client,
            namespace_id=namespace_id,fingerprint=expected_fingerprint,
            profile_root=profile_root,history=history,
            current_prepared=self.collection_preparation.current_prepared)
        self.collection_preparation.draftInvalidated.connect(self.collection_create.invalidate_preview)
        self.collection_create.jobOpenRequested.connect(self.jobOpenRequested)
        self.tabs.addTab(self.collection_create,"Коллекция — отдельный CREATE")
        # The outer S15 viewport scrolls; do not squeeze explicit axes into one row.
        layout.addWidget(self.tabs)
        layout.addStretch(1)

    def _open_collection_create(self, view):
        if self.collection_create.set_original(view):
            self.tabs.setCurrentWidget(self.collection_create)
            return True
        return False

    def _open_collection(self, attempt):
        if self.collection.bind_current(attempt):
            self.tabs.setCurrentWidget(self.collection)

    def _open_submission(self, view):
        if self.submission.set_original(view):
            self.tabs.setCurrentWidget(self.submission)

    def refresh(self, *, environment=_UNSET):
        if self.closed:return
        if environment is not _UNSET and environment != self.environment:
            self.view = None;self.table.setRowCount(0);self.raw.clear();self.preparation.clear()
        if environment is not _UNSET:self.environment = environment
        self.serial += 1;token = (self.serial,self.environment,self.client.snapshot_cache_info()["generation"])
        self.active = token
        if self.environment not in {"REAL","SYNTHETIC"}:
            self._failed(token,ClientError("UI_QUEUE_ENVIRONMENT_NOT_CONFIRMED","Среда реестра ещё не подтверждена."))
            return
        self.busy,self.phase = True,"LOADING"
        self.state_label.setText("Чтение очереди… " + ("Прежние сведения исторические." if self.view else ""))
        self.calls.submit_latest(token,lambda:NativePlaneQueueObservation.read(self.client,
            namespace_id=self.namespace_id,source_fingerprint=self.expected_fingerprint,environment_kind=token[1]))

    def _done(self, token, view):
        if self.closed or token != self.active:return
        if self.client.snapshot_cache_info()["generation"] != token[2]:
            self._failed(token,ClientError("UI_CACHE_INVALIDATED","Контекст чтения очереди сброшен до принятия ответа."))
            return
        self.active,self.busy,self.view = None,False,view
        p = view.presentation
        self.phase = p.status.to_dict()["configuration_state"]
        fill(self.table,p.rows)
        self.raw.setPlainText(canonical(dict(data=p.status.to_dict(),snapshot_revision=p.snapshot.revision,
                                             workspace_revision=view.workspace_revision)))
        self.state_label.setText("Состояние очереди получено; сведения о попытках и runtime читаются отдельно.")

    def _failed(self, token, error):
        if self.closed or token != self.active:return
        self.active,self.busy = None,False
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Историческое состояние очереди. " if self.view else "") + ErrorPresentation.from_error(error).heading)
        self.state_label.setToolTip(getattr(error,"code","UI_NATIVE_PLANE_ERROR"))

    def closeEvent(self,event):
        self.closed = True;self.active = None;self.preparation.close();self.submission.close();self.collection.close();self.collection_preparation.close();self.collection_create.close()
        self.calls.discard_pending_reads();super().closeEvent(event)
