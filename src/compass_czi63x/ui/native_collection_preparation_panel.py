"""Explicit collection metadata draft form; submission is a separate gated action."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)
from compass_czi63x.contracts import require, canonical
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .native_collection_client import (
    NativeCollectionClient, CollectionPreparationAttempt, endpoint, failure)
from .platform_panel import label


class NativeCollectionPreparationPanel(QWidget):
    headerOriginalRequested = Signal(object)
    draftInvalidated = Signal()

    def __init__(self, client, *, current_original, namespace_id, fingerprint,
                 profile_root=None, history=None, create_consumer=None, parent=None):
        super().__init__(parent)
        self.client, self.current_original = client, current_original
        self.create_consumer = create_consumer
        self.namespace_id, self.fingerprint, self.history = namespace_id, fingerprint, history
        self.reader = None if profile_root is None else NativeCollectionClient(client, profile_root)
        self.original = self.origin_context = self.view = self.active = None
        self.serial = self.field_revision = 0
        self.closed = self.busy = False
        self.phase = "NOT_PROVIDED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        layout.addWidget(label("Подготовка сохраняет точную команду в просмотре. Она не ставит задачу "
            "в очередь, не читает CZI и не предоставляет ресурсный допуск."))
        self.state_label = label("Полный исходный план не выбран [NOT_PROVIDED].")
        layout.addWidget(self.state_label)
        self.bind_button = QPushButton("Выбрать текущий проверенный план коллекции")
        self.bind_button.clicked.connect(self.bind_current)
        layout.addWidget(self.bind_button)
        self.plan_label = label("Исходные plan/source/workspace не предоставлены.")
        layout.addWidget(self.plan_label)
        form = QFormLayout()
        fields = (
            ("job_id", "ID новой задачи"),
            ("command_id", "ID исходной команды"),
            ("expected_queue_revision", "Точная исходная ревизия очереди"),
            ("heartbeat_seconds", "Heartbeat lease, секунд"),
            ("lease_expiry_seconds", "Срок lease, секунд"),
            ("max_attempts", "Предел попыток"),
        )
        self.inputs = {}
        for key, caption in fields:
            edit = QLineEdit()
            edit.setPlaceholderText("NOT_PROVIDED — требуется явное значение")
            edit.textChanged.connect(self._fields_changed)
            self.inputs[key] = edit
            form.addRow(caption, edit)
        layout.addLayout(form)
        self.profile = QComboBox()
        self.profile.addItem("Lease параметры не предоставлены", None)
        self.profile.addItem("Выбрать явно: collection-draft-lease-v1 (2 / 20 / 1)", (2,20,1))
        self.profile.currentIndexChanged.connect(self._profile_changed)
        layout.addWidget(self.profile)
        self.prepare_button = QPushButton("Подготовить metadata-черновик без отправки")
        self.prepare_button.clicked.connect(self.prepare)
        layout.addWidget(self.prepare_button)
        self.header_button = QPushButton("Использовать исходный план для чтения сохранённой коллекции")
        self.header_button.clicked.connect(self.open_header)
        layout.addWidget(self.header_button)
        self.submit_button = QPushButton("Отправка коллекции: capability не предоставлен")
        self.submit_button.setToolTip("BLOCKED_UNCONFIRMED_COLLECTION_CAPABILITY")
        self.submit_button.clicked.connect(self.open_create)
        layout.addWidget(self.submit_button)
        self.capability_label = label("BLOCKED_UNCONFIRMED_COLLECTION_CAPABILITY — отдельный "
            "collection enqueue grant ещё не подтверждён. Single-plane очередь его не заменяет.")
        if callable(self.create_consumer):
            self.submit_button.setText("Открыть отдельное создание отложенного задания (CREATE)")
            self.submit_button.setToolTip("Отдельная форма; это действие не отправляет команду.")
            self.capability_label.setText("CREATE capability не запрошен. Поддержка создания, "
                "dispatch и ресурсный допуск проверяются отдельно; открытие формы не запускает работу.")
        layout.addWidget(self.capability_label)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(250)
        self.details_toggle = QPushButton("Показать точный metadata-черновик")
        self.details_toggle.setCheckable(True)
        self.details_toggle.toggled.connect(self.details.setVisible)
        layout.addWidget(self.details_toggle)
        layout.addWidget(self.details)
        self.details.hide()
        self._controls()

    def _context(self):
        return (endpoint(self.client), self.client.snapshot_cache_info()["generation"],
            None if self.history is None else self.history.revision)

    def _eligible(self):
        return bool(not self.closed and self.original is not None
            and self.origin_context == self._context()
            and (self.history is None or self.history.current.screen_id == "S15"
                 and self.history.current.project_id == self.original.context.biological_project_id))

    def _controls(self):
        self.bind_button.setEnabled(not self.closed and not self.busy)
        self.prepare_button.setEnabled(self._eligible() and not self.busy and self.reader is not None)
        self.header_button.setEnabled(self._eligible() and not self.busy)
        self.submit_button.setEnabled(bool(callable(self.create_consumer)
            and self._eligible() and not self.busy and self.view is not None
            and self.phase == "PREPARED_NOT_SUBMITTED"))

    def invalidate(self):
        self.draftInvalidated.emit()
        self.serial += 1
        self.active = None
        self.busy = False
        self.original = self.origin_context = None
        self.calls.discard_pending_reads()
        self.phase = "HISTORICAL_DRAFT" if self.view else "NOT_PROVIDED"
        self.state_label.setText("Исходный контекст отозван. "
            + ("Прежний черновик исторический; отправка закрыта." if self.view
               else "Явно выберите текущий план заново."))
        self._controls()

    navigation_changed = invalidate

    def bind_current(self):
        if self.closed or self.busy:
            return False
        try:
            original = self.current_original().validated()
            require(original.context.profile.project_id == self.namespace_id
                and original.context.profile.source_fingerprint == self.fingerprint,
                "Foreign collection source profile.", code="UI_COLLECTION_CONTEXT_INVALID")
            self.invalidate()
            self.original, self.origin_context = original, self._context()
            self.view = None
            self.details.clear()
            self.phase = "ORIGINAL_SELECTED"
            self.plan_label.setText(original.context.environment_kind + " · "
                + original.context.biological_project_id + " · "
                + str(len(original.plan.sequence.plans())) + " явных плоскостей\n"
                + "Collection SHA256: " + original.plan.plan_sha256)
            self.state_label.setText("Исходный план выбран. Все IDs, queue CAS и lease задаются явно.")
            self._controls()
            return True
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            self.state_label.setText("Текущий полный исходный план не подтверждён; RPC не отправлен.")
            self.state_label.setToolTip(getattr(error, "code", "UI_COLLECTION_ORIGINAL_REQUIRED"))
            return False

    def _fields_changed(self, *_):
        self.draftInvalidated.emit()
        self.field_revision += 1
        self.serial += 1
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()
        self.phase = "HISTORICAL_DRAFT" if self.view else "FIELDS_EDITED"
        self.state_label.setText("Явные поля изменены; новый черновик ещё не подготовлен."
            + (" Показан прежний исторический черновик." if self.view else ""))
        self._controls()

    def _profile_changed(self, *_):
        values = self.profile.currentData()
        if values is not None:
            for key, value in zip(("heartbeat_seconds","lease_expiry_seconds","max_attempts"), values):
                self.inputs[key].setText(str(value))

    def capture(self):
        require(self._eligible(), "Current original required.", code="UI_COLLECTION_READ_REVOKED")
        original = self.current_original().validated()
        require(original.key == self.original.key, "Current collection changed; no rebinding.",
            code="UI_COLLECTION_ORIGINAL_CHANGED", status=409)
        fields = {key:edit.text() for key, edit in self.inputs.items()}
        for key in ("heartbeat_seconds", "lease_expiry_seconds", "max_attempts"):
            text = fields[key]
            require(text.isascii() and text.isdecimal() and len(text) <= 10,
                "Explicit integer lease field required.", code="UI_COLLECTION_FIELD_NOT_PROVIDED")
            fields[key] = int(text)
        return CollectionPreparationAttempt.capture(original, **fields)

    def current_prepared(self):
        """GUI-thread consumer entry, never call this getter from a worker."""
        require(self.view is not None and self.phase == "PREPARED_NOT_SUBMITTED",
            "Explicit current prepared collection required.",code="UI_COLLECTION_PREPARED_REQUIRED")
        require(self.capture().key == self.view.attempt.key,
            "Current collection fields changed.",code="UI_COLLECTION_ORIGINAL_CHANGED",status=409)
        from .native_collection_client import PreparedCollectionPresentation
        return PreparedCollectionPresentation.parse(self.view.prepared.to_dict(),self.view.attempt)

    def open_create(self):
        if not self.submit_button.isEnabled():
            return
        try:
            view = self.current_prepared()
            self.create_consumer(view)
        except (ValueError,TypeError,KeyError,AttributeError,RuntimeError) as error:
            self.state_label.setText("Исходный текущий CREATE-черновик не подтверждён; отправки нет.")
            self.state_label.setToolTip(str(error))

    def _token(self):
        return (self.serial, self.field_revision, self._context(),
            None if self.original is None else self.original.key)

    def prepare(self):
        if not self.prepare_button.isEnabled():
            return
        try:
            attempt = self.capture()
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            self._show_error(error)
            return
        self.serial += 1
        token = self._token()
        self.active, self.busy, self.phase = token, True, "PREPARING"
        self.state_label.setText("Подготовка metadata-черновика; команда не отправляется…"
            + (" Прежний черновик исторический." if self.view else ""))
        self._controls()
        reader = self.reader
        def current():
            return not self.closed and self.active == token and self._eligible() and self._token() == token
        self.calls.submit_latest(token, lambda:reader.prepare(attempt, guard=current))

    def _accepts(self, token):
        if self.closed or token != self.active:
            return False
        if not self._eligible() or self._token() != token:
            self.invalidate()
            return False
        return True

    def _done(self, token, view):
        if not self._accepts(token):
            return
        try:
            require(self.capture().key == view.attempt.key,
                "Fields/plan changed while preparing.", code="UI_COLLECTION_ORIGINAL_CHANGED", status=409)
        except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
            self._failed(token, error)
            return
        self.active, self.busy, self.view = None, False, view
        self.phase = "PREPARED_NOT_SUBMITTED"
        self.details.setPlainText(canonical(view.prepared.to_dict()))
        self.state_label.setText("Точный metadata-черновик подготовлен. NOT_SUBMITTED / "
            "admission NOT_GRANTED; queue revision NOT_REVALIDATED.")
        self._controls()

    def _show_error(self, error):
        error = failure(error)
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if error.status == 413 else "ERROR"
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading + " Прежний черновик, если показан, исторический.")
        self.state_label.setToolTip(view.details)

    def _failed(self, token, error):
        if self._accepts(token):
            self.active, self.busy = None, False
            self._show_error(error)
            self._controls()

    def open_header(self):
        if self._eligible() and not self.busy:
            try:
                original = self.current_original().validated()
                require(original.key == self.original.key, "Original plan changed.",
                    code="UI_COLLECTION_ORIGINAL_CHANGED", status=409)
                self.headerOriginalRequested.emit(original)
            except (ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
                self._show_error(error)

    def closeEvent(self, event):
        self.closed = True
        self.invalidate()
        super().closeEvent(event)
