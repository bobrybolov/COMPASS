"""S15 collection intent editor. Local immutable DTOs only; never makes a read RPC."""
from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical, require
from .job_attempts_panel import table, fill
from .platform_panel import label
from .native_plane_queue_presentation import NativePlanePreparationAttempt
from .native_collection_handoff import NativeCollectionIntentHandoff
from .native_collection_intent import (CAPACITY_FIELDS, ENGINEERING_PROFILE,
    CollectionMember, append_member, build_collection, declared_sizes, move_member)


class NativeCollectionIntentPanel(QWidget):
    bindingInvalidated = Signal()
    def __init__(self, client, *, current_attempt, history=None, parent=None):
        super().__init__(parent)
        self.client, self.current_attempt, self.history = client, current_attempt, history
        self.members = ()
        self.origin = self.candidate = self.plan = None
        self.closed = self._updating = False
        self.phase = "NOT_PROVIDED"
        layout = QVBoxLayout(self)
        layout.addWidget(label("Явный список native-плоскостей — только план"))
        layout.addWidget(label(
            "Добавляйте каждую плоскость из текущего подготовленного черновика отдельно. "
            "Диапазоны, полный стек и соответствие XML-каналов не выводятся автоматически."))
        self.state_label = label("Исходный подготовленный план NOT_PROVIDED.")
        self.binding_label = label()
        layout.addWidget(self.state_label)
        layout.addWidget(self.binding_label)
        layout.addWidget(label(
            "PLAN_ONLY. Только предпросмотр плана. Запуск из этой формы не подключён. "
            "Этот просмотр не подтверждает выполнение, покрытие или научную квалификацию; текущие CZI bytes не перепроверены."))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        member_page = QWidget()
        part = QVBoxLayout(member_page)
        self.current_label = label("Текущий исходный план не передан.")
        part.addWidget(self.current_label)
        form = QFormLayout()
        self.axes_input = QLineEdit()
        self.axes_input.setMaxLength(2**31 - 1)
        self.axes_input.setPlaceholderText("Не предоставлены; полный точный порядок осей, включая singleton")
        self.axes_input.textChanged.connect(self._edited)
        form.addRow("Ожидаемые returned axes", self.axes_input)
        self.dtype_input = QComboBox()
        self.dtype_input.addItem("Endian dtype не предоставлен", None)
        self.dtype_input.addItem("<u2 — little endian uint16", "<u2")
        self.dtype_input.addItem(">u2 — big endian uint16", ">u2")
        self.dtype_input.currentIndexChanged.connect(self._edited)
        form.addRow("Ожидаемый dtype", self.dtype_input)
        part.addLayout(form)
        self.add_button = QPushButton("Добавить эту исходную плоскость")
        self.add_button.clicked.connect(self.add_current)
        part.addWidget(self.add_button)
        self.member_table = table(["Порядок", "Явный selector", "Plan SHA256",
                                   "Returned axes", "Endian dtype", "Объявленный предел массива (байт)"])
        self.member_table.setSortingEnabled(False)
        self.member_table.setMinimumHeight(170)
        self.member_table.itemSelectionChanged.connect(self._controls)
        part.addWidget(self.member_table)
        bar = QHBoxLayout()
        self.up_button = QPushButton("Выше")
        self.down_button = QPushButton("Ниже")
        self.remove_button = QPushButton("Удалить выбранную")
        self.up_button.clicked.connect(lambda:self.move_selected(-1))
        self.down_button.clicked.connect(lambda:self.move_selected(1))
        self.remove_button.clicked.connect(self.remove_selected)
        for button in (self.up_button, self.down_button, self.remove_button):
            bar.addWidget(button)
        part.addLayout(bar)
        self.size_label = label()
        part.addWidget(self.size_label)
        self.tabs.addTab(member_page, "Плоскости и порядок")
        limits_page = QWidget()
        part = QVBoxLayout(limits_page)
        part.addWidget(label(
            "Все лимиты объявлены пользователем, а не измерены. "
            "Сумма пределов массивов и наибольший одиночный предел не являются памятью процесса или observed capacity."))
        form = QFormLayout()
        self.inputs = {}
        for key, title in (("sequence_id", "ID списка"),) + CAPACITY_FIELDS:
            edit = QLineEdit()
            edit.setMaxLength(2**31 - 1)
            edit.setPlaceholderText("NOT_PROVIDED — задайте явно")
            edit.setAccessibleName(title)
            edit.textChanged.connect(self._edited)
            self.inputs[key] = edit
            form.addRow(title, edit)
        self.profile = QComboBox()
        self.profile.addItem("Профиль лимитов не выбран", None)
        self.profile.addItem("Engineering intent v1 — объявленные лимиты, без допуска", "engineering-intent-v1")
        self.profile.currentIndexChanged.connect(self._profile_changed)
        form.addRow("Явный профиль лимитов", self.profile)
        part.addLayout(form)
        part.addStretch(1)
        self.tabs.addTab(limits_page, "ID и явные лимиты")
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.preview.setMaximumBlockCount(0)
        self.tabs.addTab(self.preview, "Полный неизменяемый JSON")
        self.hash_label = label("SHA256 плана NOT_PROVIDED.")
        layout.addWidget(self.hash_label)
        self.build_button = QPushButton("Проверить и показать полный план")
        self.build_button.clicked.connect(self.build)
        layout.addWidget(self.build_button)
        self.clear_button = QPushButton("Очистить список и привязку")
        self.clear_button.clicked.connect(lambda:self.invalidate("source"))
        layout.addWidget(self.clear_button)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.check_context)
        self.timer.start()
        self._render()

    def _stamp(self):
        return (tuple(sorted(self.client.connection_endpoint().items())),
                self.client.snapshot_cache_info()["generation"],
                None if self.history is None else (self.history.revision,
                    self.history.current.screen_id, self.history.current.project_id))

    def _current(self):
        require(not self.closed and self.origin is not None and self.candidate is not None,
                "Передайте текущий подготовленный черновик явно.",
                code="UI_COLLECTION_CURRENT_REQUIRED")
        require(self._stamp() == self.origin[0], "Контекст списка изменился.",
                code="UI_COLLECTION_CONTEXT_CHANGED", status=409)
        actual = self.current_attempt()
        require(isinstance(actual, NativePlanePreparationAttempt),
                "Нужна полная typed-передача исходного плана.",
                code="UI_COLLECTION_CURRENT_REQUIRED")
        actual = actual.validated()
        require(actual.key == self.candidate.key and
                (actual.context.key, actual.source_plan.data_json) == self.origin[1:],
                "Текущий подготовленный черновик изменился.",
                code="UI_COLLECTION_CURRENT_CHANGED", status=409)
        return actual

    def bind_current(self, attempt):
        try:
            require(not self.closed and isinstance(attempt, NativePlanePreparationAttempt),
                    "Нужен текущий typed-черновик.", code="UI_COLLECTION_CURRENT_REQUIRED")
            original = attempt.validated()
            actual = self.current_attempt()
            require(isinstance(actual, NativePlanePreparationAttempt)
                    and actual.validated().key == original.key,
                    "Переданный черновик уже не текущий.", code="UI_COLLECTION_CURRENT_CHANGED", status=409)
            if self.history is not None:
                require(self.history.current.screen_id == "S15"
                        and self.history.current.project_id == original.context.biological_project_id,
                        "Выбран другой экран или biological project.",
                        code="UI_COLLECTION_CONTEXT_CHANGED", status=409)
            binding = (self._stamp(), original.context.key, original.source_plan.data_json)
            require(self.origin is None or self.origin == binding,
                    "Прежний список относится к другому контексту; очистите привязку явно.",
                    code="UI_COLLECTION_CONTEXT_CHANGED", status=409)
            self.origin, self.candidate = binding, original
            self._clear_preview()
            # Each expectation must be supplied anew for each explicit handoff.
            with QSignalBlocker(self.axes_input):
                self.axes_input.clear()
            with QSignalBlocker(self.dtype_input):
                self.dtype_input.setCurrentIndex(0)
            self.phase = "CURRENT_ORIGINAL_PROVIDED"
            self.state_label.setText("Текущая исходная плоскость передана. Задайте returned axes и endian dtype явно.")
            self.state_label.setToolTip("")
            self.current_label.setText("Исходный selector: " + canonical(original.plan.to_dict()["selector"])
                + "\nPlan SHA256: " + original.plan.plan_sha256)
            self.binding_label.setText(original.context.environment_kind + "; biological project: "
                + original.context.biological_project_id + "; source plan SHA256: " + original.source_plan.plan_sha256)
            self._controls()
            return True
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.candidate = None
            self._error(error)
            return False

    def _clear_preview(self):
        self.bindingInvalidated.emit()
        self.plan = None
        self.preview.clear()
        self.hash_label.setText("SHA256 плана NOT_PROVIDED.")

    def invalidate(self, reason="request"):
        self.candidate = None
        self._clear_preview()
        self.current_label.setText("Текущая плоскость отозвана; нужна новая явная передача.")
        hard = reason in {"source", "navigation", "close", "context"}
        if hard:
            self.origin, self.members = None, ()
            self._updating = True
            try:
                for edit in self.inputs.values():
                    edit.clear()
                self.profile.setCurrentIndex(0)
                self.axes_input.clear()
                self.dtype_input.setCurrentIndex(0)
            finally:
                self._updating = False
            self.binding_label.setText("Привязка сброшена; прежний список не перебазирован.")
        self.phase = "INVALIDATED"
        self.state_label.setText("Привязка просмотра отозвана. " + (
            "Список очищен после смены контекста." if hard else
            "Явно добавленные исходники сохранены; нужна новая текущая плоскость."))
        self._render()

    def check_context(self):
        if self.closed or self.origin is None:
            return
        try:
            if self._stamp() != self.origin[0]:
                self.invalidate("context")
                return
            if self.candidate is not None:
                self._current()
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            self.invalidate("request")

    def _edited(self, *_):
        if self._updating:
            return
        self._clear_preview()
        self.phase = "DRAFT_EDITED"
        self.state_label.setText("План изменён; повторно проверьте полный список. PLAN_ONLY.")
        self.state_label.setToolTip("")
        self._controls()

    def _profile_changed(self, *_):
        if self._updating:
            return
        self._updating = True
        try:
            for key, _ in CAPACITY_FIELDS:
                self.inputs[key].setText(ENGINEERING_PROFILE[key]
                    if self.profile.currentData() == "engineering-intent-v1" else "")
        finally:
            self._updating = False
        self._edited()

    def _error(self, error):
        self._clear_preview()
        self.phase = "INVALID"
        messages = {
            "UI_COLLECTION_CAPACITY_NOT_PROVIDED": "Задайте все лимиты явно целыми числами; пустое поле не равно нулю.",
            "UI_COLLECTION_ID_NOT_PROVIDED": "Задайте ID списка.",
            "NATIVE_SEQUENCE_INVALID_LIMIT": "Лимиты должны быть положительными и не превышать границы контракта.",
            "NATIVE_SEQUENCE_PLAN_LIMIT": "Нужен непустой список в пределах явно заданного числа плоскостей.",
            "NATIVE_SEQUENCE_DUPLICATE_PLAN": "Эта исходная плоскость уже добавлена; дубликат не заменён.",
            "NATIVE_SEQUENCE_SOURCE_MISMATCH": "Выберите плоскости одного точного исходного плана.",
            "NATIVE_COLLECTION_READER_MISMATCH": "Для всего списка нужен один точный reader.",
            "NATIVE_SEQUENCE_DECLARED_ARRAY_LIMIT": "Сумма объявленных пределов массивов превышает заданный бюджет.",
            "NATIVE_SEQUENCE_SERIALIZED_LIMIT": "Полный JSON списка превышает заданную ёмкость; усечения нет.",
            "NATIVE_COLLECTION_PLAN_BYTE_LIMIT": "Полный JSON коллекции превышает заданную ёмкость; усечения нет.",
            "NATIVE_COLLECTION_STAGED_BYTE_LIMIT": "Бюджет staged-файлов должен покрывать массивы и полный лимит отчёта.",
            "UI_COLLECTION_CONTEXT_CHANGED": "Контекст изменился; нужна новая явная привязка исходного плана.",
            "UI_COLLECTION_CURRENT_CHANGED": "Подготовленный черновик изменился; передайте текущий явно.",
            "UI_COLLECTION_CURRENT_REQUIRED": "Передайте текущий подготовленный черновик явно.",
            "NATIVE_PLANE_SNAPSHOT_PROFILE_INVALID": "Задайте полный точный порядок native осей и endian dtype.",
        }
        self.state_label.setText("План не подтверждён. " + messages.get(getattr(error, "code", None),
            "Проверьте явные поля, исходный план и текущий контекст."))
        self.state_label.setToolTip(getattr(error, "code", "UI_COLLECTION_INVALID"))
        self._controls()

    def add_current(self):
        try:
            actual = self._current()
            member = CollectionMember.capture(actual.plan,
                returned_axes=self.axes_input.text(), dtype=self.dtype_input.currentData())
            self.members = append_member(self.members, member)
            self._clear_preview()
            self.phase = "MEMBERS_EDITED"
            self.state_label.setText("Добавлена ровно одна исходная плоскость. Порядок сохранён; выполнения нет.")
            self.state_label.setToolTip("")
            self._render()
            self.member_table.selectRow(len(self.members) - 1)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self._error(error)

    def move_selected(self, offset):
        try:
            self._current()
            row = self.member_table.currentRow()
            self.members = move_member(self.members, row, offset)
            self._clear_preview()
            self._render()
            self.member_table.selectRow(row + offset)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self._error(error)

    def remove_selected(self):
        try:
            self._current()
            row = self.member_table.currentRow()
            require(0 <= row < len(self.members), "Выберите существующую позицию.",
                    code="UI_COLLECTION_ORDER_INVALID")
            self.members = self.members[:row] + self.members[row + 1:]
            self._clear_preview()
            self._render()
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self._error(error)

    def build(self):
        try:
            self._current()
            plan = build_collection(self.members, {key:edit.text() for key, edit in self.inputs.items()})
            self._current()
            self.plan = plan
            self.preview.setPlainText(plan.data_json)
            self.hash_label.setText("Collection SHA256: " + plan.plan_sha256
                + "\nSequence SHA256: " + plan.sequence.plan_sha256)
            self.phase = "PLAN_ONLY"
            self.state_label.setText("PLAN_ONLY — полный явный план проверен. Запуск из этой формы не подключён; "
                "этот просмотр не подтверждает выполнение, покрытие или научную квалификацию.")
            self.state_label.setToolTip("")
            self.tabs.setCurrentWidget(self.preview)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self._error(error)

    def current_plan(self):
        """GUI-thread handoff: revalidate current explicit fields before any consumer acts."""
        try:
            original = self._current()
            require(self.phase == "PLAN_ONLY" and self.plan is not None,
                    "Сначала явно проверьте полный текущий план.",
                    code="UI_COLLECTION_PLAN_REQUIRED")
            rebuilt = build_collection(self.members,
                {key:edit.text() for key, edit in self.inputs.items()})
            require(rebuilt.data_json == self.plan.data_json,
                    "Просмотр отличается от текущих полей или порядка плоскостей.",
                    code="UI_COLLECTION_PLAN_CHANGED", status=409)
            self._current()
            return NativeCollectionIntentHandoff.capture(context=original.context,
                source_plan=original.source_plan, plan=rebuilt)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self._error(error)
            raise

    def _render(self):
        rows = [(str(i), canonical(m.plan.to_dict()["selector"]), m.plan.plan_sha256,
                 m.expected["returned_axes"], m.expected["dtype"],
                 str(m.plan.to_dict()["plane_limits"]["max_array_bytes"]))
                for i, m in enumerate(self.members)]
        fill(self.member_table, rows)
        total, largest = declared_sizes(self.members)
        self.size_label.setText("Явных плоскостей: " + str(len(self.members))
            + "; сумма объявленных пределов массивов: " + str(total)
            + " байт; наибольший одиночный предел: "
            + ("NOT_PROVIDED" if largest is None else str(largest)) + ".\n"
            "Observed memory/capacity: NOT_OBSERVED. Pixel/stack coverage: NOT_ESTABLISHED.")
        self._controls()

    def _controls(self, *_):
        enabled = not self.closed and self.candidate is not None
        self.add_button.setEnabled(enabled)
        self.build_button.setEnabled(enabled and bool(self.members))
        row = self.member_table.currentRow()
        self.remove_button.setEnabled(enabled and 0 <= row < len(self.members))
        self.up_button.setEnabled(enabled and 0 < row < len(self.members))
        self.down_button.setEnabled(enabled and 0 <= row < len(self.members) - 1)

    def closeEvent(self, event):
        self.closed = True
        self.timer.stop()
        self.invalidate("close")
        super().closeEvent(event)
