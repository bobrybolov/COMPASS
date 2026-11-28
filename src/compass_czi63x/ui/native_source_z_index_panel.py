"""Explicit read-only captured Source-Z indices; local selection never navigates."""
from pathlib import Path
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical, require
from compass_czi63x.native_source_z_index import MAX_CAPTURED_RECORDS, MAX_OUTPUT_BYTES
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table, fill
from .native_report_presentation import NativeReportPresentation
from .native_geometry_metadata_presentation import endpoint, wire_body
from .native_source_z_index_presentation import (
    SourceZIndexReader, SourceZIndexPresentation, SourceZIndexReadResult,
    capacities, parse_selector_text, failure)

VIEWER_ID = "source-z-index-viewer-v1"
VIEWER_XML_LIMITS = dict(max_xml_bytes=1048576, max_nodes=20000, max_depth=128,
    max_text_bytes=1048576, max_value_bytes=65536, max_output_bytes=1048576)
_RANGE_LABELS = {
    "MATCHES_ONE_RECORDED_RANGE": "Один записанный диапазон",
    "OUTSIDE_RECORDED_RANGES": "Вне записанных диапазонов",
    "AMBIGUOUS_RECORDED_RANGES": "Несколько записанных диапазонов",
}
_REASON_LABELS = {
    "CAPTURED_Z_AXIS_ABSENT": "Ось Z отсутствует в сохранённом описании",
    "CAPTURED_COORDINATE_AXES_UNRESOLVED": "Набор исходных координат не определён",
    "CAPTURED_COORDINATES_CONFLICT_WITH_ORIGINAL_SELECTION":
        "Координаты противоречат исходному выбору при сохранении",
}


def label(text):
    value = QLabel(text)
    value.setWordWrap(True)
    return value


class NativeSourceZIndexPanel(QWidget):
    def __init__(self, client, *, namespace_id=None, fingerprint=None,
                 profile_root=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.history = history
        self.reader = None if profile_root is None else SourceZIndexReader(client, Path(profile_root))
        self.metadata_report = self.metadata_parent = self.bind_context = None
        self.view = self.last_result = self.active = self.view_token = None
        self.detail_record = None
        self.selection_revision = self.navigation_revision = self.serial = 0
        self.bound_current = self.current = self.busy = self.closed = False
        self.required_axes = ()
        self.selector_fields, self.selector_values = {}, {}
        self.profile_value = None
        self.capacity_value = self.capture_value = 0
        self.phase = "NOT_PROVIDED"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done); self.calls.failed.connect(self._failed)
        outer = QVBoxLayout(self)
        self.state_label = label("Сохранённый отчёт и независимая запись хранилища не выбраны.")
        outer.addWidget(self.state_label)
        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True)
        content = QWidget(); self.scroll.setWidget(content); outer.addWidget(self.scroll, 1)
        layout = QVBoxLayout(content)
        layout.addWidget(label("Только индексы из сохранённых координат. Они не задают физические "
            "положения плоскостей, область съёмки, калибровку или биологические каналы. "
            "Исходный CZI, изображения и маски не читаются; подготовка не запускается."))
        self.binding_label = label("Исходные записи не предоставлены.")
        layout.addWidget(self.binding_label)
        self.selector_form = QFormLayout(); layout.addLayout(self.selector_form)
        self.selector_note = label("Нужно явно задать все исходные оси, кроме X/Y/Z. "
            "Пустое поле не означает ноль; для мозаики M задаётся отдельно.")
        layout.addWidget(self.selector_note)
        self.profile = QComboBox()
        self.profile.addItem("Пределы отображения не предоставлены", None)
        self.profile.addItem("Явно выбрать пределы: 4096 записей / полный ответ 65536 байт", VIEWER_ID)
        self.profile.setToolTip(canonical(dict(xml_limits=VIEWER_XML_LIMITS,
            max_captured_records=4096, full_snapshot_bytes=65536)))
        self.profile.currentIndexChanged.connect(self._profile_changed); layout.addWidget(self.profile)
        bar = QHBoxLayout()
        bar.addWidget(label("Предел всех сохранённых записей"))
        self.capture_limit = QSpinBox(); self.capture_limit.setRange(0, MAX_CAPTURED_RECORDS)
        self.capture_limit.setSpecialValueText("Не предоставлен")
        self.capture_limit.valueChanged.connect(self._capture_changed); bar.addWidget(self.capture_limit)
        bar.addWidget(label("Полный ответ, байт"))
        self.capacity = QSpinBox(); self.capacity.setRange(0, MAX_OUTPUT_BYTES)
        self.capacity.setSpecialValueText("Не предоставлен")
        self.capacity.valueChanged.connect(self._capacity_changed); bar.addWidget(self.capacity)
        layout.addLayout(bar)
        self.input_status = label("Выберите пределы и явно задайте исходные индексы.")
        layout.addWidget(self.input_status)
        self.read_button = QPushButton("Прочитать индексы Z из сохранённого отчёта")
        self.read_button.clicked.connect(self.read); layout.addWidget(self.read_button)
        self.counts = label("Ответ не предоставлен. Это не нулевой или пустой результат.")
        layout.addWidget(self.counts)
        self.tabs = QTabWidget()
        self.records = table(["Порядок чтения", "Исходный Z", "Все исходные координаты",
            "Записанный диапазон", "Номера диапазонов", "SHA256 записи XML"])
        self.unresolved = table(["Порядок чтения", "Все исходные координаты",
            "Отсутствующие оси", "Лишние оси", "Почему не разрешено", "SHA256 записи XML"])
        self.records.setWordWrap(False); self.unresolved.setWordWrap(False)
        self.tabs.addTab(self.records, "Разрешённые записи")
        self.tabs.addTab(self.unresolved, "Неразрешённые записи")
        self.groups = QPlainTextEdit(); self.groups.setReadOnly(True)
        self.tabs.addTab(self.groups, "Группы Z, повторы координат и разрывы")
        self.full = QPlainTextEdit(); self.full.setReadOnly(True)
        self.tabs.addTab(self.full, "Полный ответ и происхождение")
        layout.addWidget(self.tabs, 1)
        self.full_button = QPushButton("Показать полный сохранённый ответ без запроса")
        self.full_button.clicked.connect(self.show_full); layout.addWidget(self.full_button)
        self.details = QPlainTextEdit(); self.details.setReadOnly(True); self.details.setMaximumHeight(105)
        layout.addWidget(self.details)
        self.records.itemSelectionChanged.connect(lambda:self._selected("records"))
        self.unresolved.itemSelectionChanged.connect(lambda:self._selected("unresolved_records"))
        self.diagnostics = QPlainTextEdit(); self.diagnostics.setReadOnly(True); self.diagnostics.setMaximumHeight(80)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _context(self):
        return (endpoint(self.client), self.client.snapshot_cache_info()["generation"],
            None if self.history is None else self.history.revision, self.navigation_revision)

    def _report_key(self):
        if not isinstance(self.metadata_report, NativeReportPresentation) or not isinstance(
                self.metadata_parent, ArtifactStorageStatus):
            return None
        return hash_value(dict(report=self.metadata_report.report.to_dict(),
            parent=self.metadata_parent.to_dict(), selection_revision=self.selection_revision))

    def _eligible(self):
        if (self.closed or not self.bound_current or self.reader is None
                or self.namespace_id is None or self.fingerprint is None
                or self._report_key() is None or self.bind_context != self._context()):
            return False
        parent = self.metadata_parent.to_dict()
        return (parent["state"] == "COMMITTED" and parent["reason_code"] is None
            and parent["descriptor"] is not None and (self.history is None
                or self.history.current.screen_id == "S15"
                and self.history.current.project_id == self.metadata_report.source["project_id"]))

    def _values(self):
        return dict(profile=self.profile_value, selector=dict(self.selector_values),
            max_captured_records=self.capture_value, max_output_bytes=self.capacity_value)

    def _actual_values(self):
        return dict(profile=self.profile.currentData(),
            selector={axis:edit.text() for axis, edit in self.selector_fields.items()},
            max_captured_records=self.capture_limit.value(), max_output_bytes=self.capacity.value())

    def _options(self, values):
        require(values["profile"] == VIEWER_ID,
            "Нужно явно выбрать пределы отображения.", code="UI_SOURCE_Z_PROFILE_NOT_PROVIDED")
        require(set(values["selector"]) == set(self.required_axes),
            "Все исходные оси должны быть заданы отдельно.", code="UI_SOURCE_Z_SELECTOR_NOT_PROVIDED")
        selector = {axis:parse_selector_text(axis, values["selector"][axis]) for axis in self.required_axes}
        limits = capacities(VIEWER_XML_LIMITS, values["max_captured_records"], values["max_output_bytes"])
        return dict(selector=selector, limits=limits, max_captured_records=values["max_captured_records"],
            max_output_bytes=values["max_output_bytes"])

    def _token(self):
        return (self.serial, self._context(), self._report_key(), canonical(self._values()))

    def _cancel(self):
        self.serial += 1
        self.active = None; self.busy = False; self.last_result = None
        self.current = False; self.view_token = None
        self.calls.discard_pending_reads()
        if self.view is not None:
            self._render_details()

    def _retire(self, reason):
        self._cancel()
        self.phase = "HISTORICAL_SOURCE_Z" if self.view is not None else "NOT_PROVIDED"
        self.state_label.setText(reason + (" Показан прежний исторический ответ." if self.view else ""))
        self._controls()

    def _controls(self):
        try:
            actual = self._actual_values()
            self._options(actual)
            options_valid = actual == self._values()
            self.input_status.setText("Явные индексы и пределы заданы. Они не подтверждают физическую геометрию.")
        except Exception as error:
            options_valid = False
            self.input_status.setText(failure(error).message_ru)
        eligible = self._eligible()
        if self.current and (not eligible or self.view_token != self._token() or not options_valid):
            self._cancel()
            self.phase = "HISTORICAL_SOURCE_Z"
            self.state_label.setText("Контекст или поля изменились; показан прежний исторический ответ.")
        self.read_button.setEnabled(eligible and not self.busy and options_valid)
        self.full_button.setEnabled(self.view is not None)

    def _build_selectors(self):
        while self.selector_form.rowCount():
            self.selector_form.removeRow(0)
        self.selector_fields, self.selector_values = {}, {}
        self.required_axes = ()
        if self.metadata_report is None:
            return
        capture = self.metadata_report.report.to_dict()["payload"]["result"]["metadata_capture"]
        axes = [axis for axis in capture["axes"] if axis not in "XYZ"]
        if capture["mosaic"] and "M" not in axes:
            axes.append("M")
        self.required_axes = tuple(axes)
        for axis in axes:
            edit = QLineEdit(); edit.setMaxLength(64)
            edit.setPlaceholderText("Задать явно; пустое поле не равно 0")
            edit.textChanged.connect(lambda text, a=axis:self._selector_changed(a, text))
            self.selector_fields[axis] = edit; self.selector_values[axis] = ""
            self.selector_form.addRow("Исходная ось " + axis, edit)

    def bind_report(self, report, parent, *, current, selection_revision=0):
        old, old_context = self._report_key(), self.bind_context
        self.metadata_report = report if isinstance(report, NativeReportPresentation) else None
        self.metadata_parent = parent if isinstance(parent, ArtifactStorageStatus) else None
        self.selection_revision = selection_revision
        self.bound_current = bool(current and self._report_key() is not None)
        self.bind_context = self._context() if self.bound_current else None
        if old != self._report_key() or old_context != self.bind_context or not self.bound_current:
            self._build_selectors()
            self._retire("Исходный отчёт, хранилище или контекст изменились; автоматического чтения нет.")
        if self.metadata_report is not None:
            data = self.metadata_report.report.to_dict()
            self.binding_label.setText(data["environment_kind"] + " · сохранённый отчёт " + data["artifact_id"])
        else:
            self.binding_label.setText("Исходные записи не предоставлены. Это не пустой результат.")
        self._controls()

    def navigation_changed(self):
        self.navigation_revision += 1; self.bound_current = False; self.bind_context = None
        self._retire("Навигация изменилась; текущий ответ отозван.")

    def _profile_changed(self, *_):
        self.profile_value = self.profile.currentData()
        self.capture_limit.setValue(4096 if self.profile_value == VIEWER_ID else 0)
        self.capacity.setValue(65536 if self.profile_value == VIEWER_ID else 0)
        self._retire("Пределы отображения изменились; новый запрос не выполняется.")

    def _selector_changed(self, axis, text):
        self.selector_values[axis] = text
        self._retire("Явный выбор исходных осей изменился.")

    def _capture_changed(self, value):
        self.capture_value = value; self._retire("Предел записей изменился; автоматического расширения нет.")

    def _capacity_changed(self, value):
        self.capacity_value = value; self._retire("Предел полного ответа изменился; автоматического расширения нет.")

    def read(self):
        if self.closed or self.busy:
            return
        try:
            actual = self._actual_values()
            options = self._options(actual)
            if actual != self._values():
                self.profile_value = actual["profile"]; self.selector_values = dict(actual["selector"])
                self.capture_value = actual["max_captured_records"]; self.capacity_value = actual["max_output_bytes"]
                self._retire("Фактические поля изменились; прежняя привязка отозвана.")
            self._controls()
            if not self.read_button.isEnabled():
                return
        except Exception as error:
            self._retire("Явный выбор осей или пределы не подтверждены.")
            self.diagnostics.setPlainText(str(error)); return
        previous = self.last_result
        self.serial += 1; token = self._token()
        self.active = token; self.busy = True; self.current = False
        if self.view is not None:
            self._render_details()
        self.phase = "READING_SOURCE_Z"
        self.state_label.setText("Идёт явное чтение индексов Z; прежний ответ исторический до подтверждения.")
        self.diagnostics.clear(); self._controls()
        reader, report, parent = self.reader, self.metadata_report, self.metadata_parent
        namespace, fingerprint = self.namespace_id, self.fingerprint
        project = report.source["project_id"]

        def current():
            return not self.closed and self.active == token and self._eligible() and self._token() == token

        self.calls.submit_latest(token, lambda:reader.read(report=report, parent=parent,
            namespace_id=namespace, fingerprint=fingerprint, project_id=project,
            previous=previous, selection_guard=current, **options))

    def _accepts(self, token):
        if self.closed or self.active != token:
            return False
        if (not self._eligible() or self._token() != token or self._actual_values() != self._values()):
            self._retire("Поздний ответ не принят: исходные записи, контекст или фактические поля изменились.")
            return False
        return True

    def _done(self, token, result):
        if not self._accepts(token):
            return
        try:
            require(isinstance(result, SourceZIndexReadResult)
                and result.endpoint == token[1][0] and result.cache_generation == token[1][1],
                "Unbound Source-Z worker result.", code="UI_SOURCE_Z_RESULT_CHANGED")
            presentation = result.presentation.validated()
            anchor = presentation.attempt.anchor
            options = presentation.attempt.request.to_dict()
            expected = self._options(self._values())
            require(anchor.report.report.to_dict() == self.metadata_report.report.to_dict()
                and anchor.parent.to_dict() == self.metadata_parent.to_dict()
                and anchor.profile.project_id == self.namespace_id
                and anchor.profile.source_fingerprint == self.fingerprint
                and presentation.attempt.endpoint == result.endpoint
                and presentation.attempt.cache_generation == result.cache_generation
                and options["selector"] == expected["selector"]
                and options["max_captured_records"] == expected["max_captured_records"]
                and options["max_output_bytes"] == expected["max_output_bytes"]
                and anchor.request.to_dict()["limits"] == expected["limits"],
                "Source-Z result differs from independent selected originals/options.",
                code="UI_SOURCE_Z_RESULT_CHANGED")
        except Exception as error:
            self._failed(token, error); return
        self.active = None; self.busy = False
        self.view = presentation; self.detail_record = None
        self.last_result = SourceZIndexReadResult(presentation, result.endpoint, result.cache_generation)
        self.current = True; self.view_token = self._token()
        e = presentation.view.to_dict()["evidence"]
        self.phase = ("RECORDED_SOURCE_Z" if e["selected_record_count"] else
            "RECORDED_UNRESOLVED" if e["unresolved_record_count"] else "VALID_EMPTY_CAPTURED_SELECTION")
        self.state_label.setText(e["environment_kind"] + " · сохранённые индексы проверены. "
            "Физические координаты не установлены; подготовка не запускается.")
        self.counts.setText("Всего сохранено " + str(e["total_captured_records"])
            + ": разрешено " + str(e["selected_record_count"]) + ", не разрешено "
            + str(e["unresolved_record_count"]) + ", исключено по явному выбору "
            + str(e["excluded_context_records"]) + ". Разрывов между разрешёнными индексами: "
            + str(len(e["captured_index_gaps"])) + ". Это не оценка покрытия съёмки.")
        fill(self.records, [(str(r["reader_record_index"]), str(r["source_z"]),
            canonical(r["native_coordinates"]), _RANGE_LABELS.get(r["recorded_range_status"],
                "Неизвестный статус: " + r["recorded_range_status"]),
            canonical(r["matched_dimension_set_indices"]), r["xml_utf8_sha256"]) for r in e["records"]])
        fill(self.unresolved, [(str(r["reader_record_index"]), canonical(r["native_coordinates"]),
            canonical(r["missing_axes"]), canonical(r["unexpected_axes"]),
            _REASON_LABELS.get(r["reason_code"], "Неизвестная причина: " + r["reason_code"]),
            r["xml_utf8_sha256"]) for r in e["unresolved_records"]])
        self.groups.setPlainText(canonical({k:e[k] for k in (
            "recorded_source_z_indices", "records_by_source_z", "duplicate_coordinate_groups",
            "captured_index_gaps", "index_continuity", "record_order", "coordinate_policy")}))
        self.full.clear(); self._render_details(); self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active = None; self.busy = False; self.current = False; self.last_result = None
        error = failure(error)
        if self.view is not None:
            self._render_details()
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if error.status == 413 else (
            "HISTORICAL_ERROR" if self.view else "ERROR")
        self.state_label.setText(("Полный ответ или все записи не поместились; пределы не расширены."
            if error.status == 413 else "Индексы не подтверждены; это не нулевой или пустой результат.")
            + (" Прежний ответ исторический." if self.view else ""))
        p = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(p.heading + "\n" + p.details)
        self._controls()

    def _selected(self, kind):
        self._controls()
        if self.view is None:
            return
        widget = self.records if kind == "records" else self.unresolved
        rows = self.view.view.to_dict()["evidence"][kind]
        i = widget.currentRow()
        self.detail_record = rows[i] if 0 <= i < len(rows) else None
        self._render_details()

    def _render_details(self):
        self.details.setPlainText(canonical(dict(current=self.current,
            record=self.detail_record,
            captured_registry_revision=self.view.view.to_dict()["evidence"]["captured_registry_revision"],
            registry_revision_semantics="HISTORICAL_NOT_CURRENT_CAS")))

    def show_full(self):
        self._controls()
        if self.view is not None:
            self.full.setPlainText(canonical(wire_body(self.view.snapshot)))
            self.tabs.setCurrentWidget(self.full)

    def closeEvent(self, event):
        self.closed = True; self.bound_current = False; self._cancel()
        self.phase = "CLOSED"; self.state_label.setText("Панель закрыта; прежние сведения исторические.")
        self._controls(); self.calls.pool.waitForDone(31000)
        super().closeEvent(event)
