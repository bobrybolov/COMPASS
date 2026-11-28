"""Explicit saved-report Fields READ-RPC. No job command, source IO or implicit retry."""
import json
from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFormLayout, QHBoxLayout,
    QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .platform_panel import label
from .scalar_presentation import ScalarReadAttempt, ScalarPresentation
from .scalar_field_filter import ScalarFieldIndex

VIEWER_LIMITS_V1 = dict(max_xml_bytes=2097152, max_nodes=100000, max_depth=128,
    max_text_bytes=2097152, max_value_bytes=65536, max_output_bytes=1048576)
LIMIT_BOUNDS = dict(max_xml_bytes=2097152, max_nodes=100000, max_depth=256,
    max_text_bytes=2097152, max_value_bytes=65536, max_output_bytes=4194304)


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


def fill(widget, rows):
    widget.setSortingEnabled(False)
    widget.clearSelection()
    widget.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            widget.setItem(r, c, item)
    widget.resizeColumnsToContents()
    for c in range(widget.columnCount()):
        widget.setColumnWidth(c, min(360, widget.columnWidth(c)))


class NativeScalarPanel(QWidget):
    def __init__(self, client, *, namespace_id, fingerprint, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.report = self.report_key = self.view = self.active = None
        self.current = self.busy = self.closed = False
        self.serial = 0
        self.phase = "NOT_BOUND"
        self.field_index = None
        self.visible_field_keys = frozenset()
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Поля ещё не запрошены; это не пустой результат.")
        layout.addWidget(self.state_label)
        self.source_label = label()
        layout.addWidget(self.source_label)
        layout.addWidget(label("Только поля из сохранённого отчёта. 23 реализованных определения не означают "
            "23 присутствующих значения или полноту 76 полей. VERIFIED units — правило P01; "
            "физическая калибровка NOT_QUALIFIED, CZI freshness NOT_REVALIDATED."))
        bar = QHBoxLayout()
        self.limits_profile = QComboBox()
        self.limits_profile.addItem("Выберите инженерные лимиты просмотра", None)
        self.limits_profile.addItem("Metadata viewer capacity v1 — явные лимиты", "viewer-v1")
        self.limits_profile.currentIndexChanged.connect(self._profile_changed)
        bar.addWidget(self.limits_profile)
        self.read_button = QPushButton("Прочитать поля сохранённого отчёта")
        self.read_button.clicked.connect(self.read)
        bar.addWidget(self.read_button)
        layout.addLayout(bar)
        form = QFormLayout()
        self.limit_inputs = {}
        for key, bound in LIMIT_BOUNDS.items():
            spin = QSpinBox()
            spin.setRange(0, bound)
            spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls)
            self.limit_inputs[key] = spin
            form.addRow(key, spin)
        layout.addLayout(form)
        self.count_label = label()
        layout.addWidget(self.count_label)
        filters = QHBoxLayout()
        self.field_query = QLineEdit()
        self.field_query.setPlaceholderText("Поиск в P01, значениях и происхождении")
        self.field_query.setToolTip("Буквальный поиск в полном сохранённом ответе; без нового чтения.")
        self.coverage_filter = QComboBox()
        self.coverage_filter.addItem("Все состояния извлечения", None)
        self.observation_filter = QComboBox()
        self.observation_filter.addItem("Все статусы значений", None)
        self.reset_filters = QPushButton("Сбросить фильтры")
        for control in (self.field_query, self.coverage_filter, self.observation_filter, self.reset_filters):
            filters.addWidget(control)
        layout.addLayout(filters)
        self.filter_label = label("Определения NOT_PROVIDED: поля ещё не прочитаны.")
        layout.addWidget(self.filter_label)
        self.field_query.textChanged.connect(self._apply_filters)
        self.coverage_filter.currentIndexChanged.connect(self._apply_filters)
        self.observation_filter.currentIndexChanged.connect(self._apply_filters)
        self.reset_filters.clicked.connect(self._reset_filters)
        self.coverage = table(["Определение P01", "Состояние извлечения", "Наблюдений", "Причина"])
        self.coverage.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.coverage, 2)
        self.observations = table(["Статус значения", "Тип", "Value JSON", "Native/raw text JSON",
            "Unit", "Unit status", "Причина"])
        layout.addWidget(self.observations, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(100)
        layout.addWidget(self.diagnostics)
        self._apply_filters()
        self._controls()

    def _profile_changed(self, *_):
        if self.limits_profile.currentData() == "viewer-v1":
            for key, value in VIEWER_LIMITS_V1.items():
                self.limit_inputs[key].setValue(value)
        self._controls()

    def _controls(self, *_):
        valid = bool(self.limit_inputs) and all(spin.value() > 0 for spin in self.limit_inputs.values())
        self.read_button.setEnabled(bool(self.current and self.report and valid and not self.busy and not self.closed))
        self.limits_profile.setEnabled(not self.busy and not self.closed)
        for spin in self.limit_inputs.values():
            spin.setEnabled(not self.busy and not self.closed)

    def cancel(self):
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()

    def bind_report(self, report, *, current):
        key = None
        if report is not None:
            data = report.report.to_dict()
            key = (data["artifact_id"], data["manifest_sha256"], data["payload_sha256"])
        if key != self.report_key:
            self.cancel()
            self.view = None
            self.field_index = None
            self._apply_filters()
            self.coverage.setRowCount(0)
            self.observations.setRowCount(0)
            self.details.clear()
            self.diagnostics.clear()
            self.count_label.clear()
            self.report_key = key
            self.phase = "NOT_REQUESTED" if key else "NOT_BOUND"
            self.state_label.setText("Поля ещё не запрошены; это не пустой результат.")
        if not current:
            self.cancel()
            if self.view is not None:
                self.phase = "HISTORICAL_CONTEXT"
                self.state_label.setText("Исторические поля: текущий отчёт/контекст не подтверждён. Новое чтение закрыто.")
        self.report, self.current = report, current
        if report is None:
            self.source_label.clear()
            self.source_label.setToolTip("")
        else:
            source = report.source
            self.source_label.setText("Проект: " + source["project_id"] + "; файл: "
                + source["source_record"]["relative_path"] + "; source revision: " + source["source_record"]["id"])
            self.source_label.setToolTip("Artifact: " + key[0] + "\nManifest SHA256: " + key[1]
                + "\nPayload SHA256: " + key[2])
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        report, key = self.report, self.report_key
        limits = {k:spin.value() for k, spin in self.limit_inputs.items()}
        self.serial += 1
        token = (self.serial, key)
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Чтение определений P01 и полей сохранённого отчёта…")
        self.diagnostics.clear()
        self._controls()
        def consume():
            profile = self.client.snapshot("/v1/profiles/source", force=True)
            dictionary = self.client.snapshot("/v1/profiles/metadata-dictionary", force=True)
            attempt = ScalarReadAttempt.create(report, dictionary, profile,
                namespace_id=self.namespace_id, fingerprint=self.fingerprint, limits=limits)
            response = self.client.read_native_metadata_scalars(key[0], attempt.request)
            return ScalarPresentation.from_snapshot(response, attempt)
        self.calls.submit_latest(token, consume)

    def _done(self, token, value):
        if token != self.active or token[1] != self.report_key or not self.current or self.closed:
            return
        self.active, self.busy, self.view, self.phase = None, False, value, "RECORDED"
        data = value.view.to_dict()
        self.state_label.setText(data["environment_kind"] + " — поля сохранённого отчёта; "
            "source freshness NOT_REVALIDATED, physical calibration NOT_QUALIFIED.")
        self.count_label.setText(f"Определений: {data['field_definition_count']}; "
            f"реализовано: {data['implemented_field_count']}; наблюдений: {len(data['observations'])}. "
            f"Global XML: {data['global_xml_status']}; причина: {data['global_xml_reason_code'] or 'NOT_PROVIDED'}.")
        self.field_index = ScalarFieldIndex.build(value)
        self._filter_options(self.coverage_filter, self.field_index.coverage_states)
        self._filter_options(self.observation_filter, self.field_index.observation_statuses)
        self._apply_filters()
        self._controls()

    @staticmethod
    def _filter_options(combo, values):
        selected = combo.currentData()
        with QSignalBlocker(combo):
            while combo.count() > 1:
                combo.removeItem(1)
            for value in values:
                combo.addItem(value, value)
            if selected is not None and selected not in values:
                combo.addItem(selected + " — нет в этом ответе", selected)
            combo.setCurrentIndex(max(0, combo.findData(selected)))

    def _clear_field_details(self):
        self.observations.setRowCount(0)
        self.details.setPlainText("Выберите определение. Покрытие извлечения и статус значения показаны отдельно.")

    def _reset_filters(self):
        with QSignalBlocker(self.field_query), QSignalBlocker(self.coverage_filter), QSignalBlocker(self.observation_filter):
            self.field_query.clear()
            self.coverage_filter.setCurrentIndex(0)
            self.observation_filter.setCurrentIndex(0)
        self._apply_filters()

    def _apply_filters(self, *_):
        # Filtering changes only the visible rows, never freshness, read limits or the full response.
        entries = () if self.field_index is None else self.field_index.matching(
            query=self.field_query.text(), coverage_state=self.coverage_filter.currentData(),
            observation_status=self.observation_filter.currentData())
        self.visible_field_keys = frozenset(entry.field_key for entry in entries)
        with QSignalBlocker(self.coverage):
            self.coverage.setCurrentCell(-1, -1)
            fill(self.coverage, tuple(entry.coverage_row for entry in entries))
            for row, entry in enumerate(entries):
                self.coverage.item(row, 0).setData(Qt.ItemDataRole.UserRole, entry.field_key)
        self._clear_field_details()
        if self.field_index is None:
            self.filter_label.setText("Определения NOT_PROVIDED: поля ещё не прочитаны.")
        else:
            self.filter_label.setText(
                f"Показано определений: {len(entries)} из {len(self.field_index.entries)}; "
                f"наблюдений в полном ответе: {self.field_index.observation_count}. "
                + ("Совпадений нет; это не пустой XML/CZI и не статус отсутствия поля."
                   if not entries else "Фильтры не изменяют полный ответ или его покрытие."))
        available = self.field_index is not None and not self.closed
        for control in (self.field_query, self.coverage_filter, self.observation_filter, self.reset_filters):
            control.setEnabled(available)

    def _selected(self):
        row = self.coverage.currentRow()
        item = self.coverage.item(row, 0) if row >= 0 else None
        if (self.view is None or item is None or not item.isSelected()
                or item.data(Qt.ItemDataRole.UserRole) not in self.visible_field_keys
                or item.text() != item.data(Qt.ItemDataRole.UserRole)):
            self._clear_field_details()
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        values = self.view.observations_for(key)
        encode = lambda value:json.dumps(value, ensure_ascii=True, allow_nan=False)
        fill(self.observations, tuple((v["status"], v["value_kind"], encode(v["value"]),
            encode(v["raw_value"]), v["unit"] if v["unit"] is not None else "NOT_PROVIDED",
            v["unit_status"], v["reason_code"] or "NOT_PROVIDED") for v in values))
        data = self.view.view.to_dict()
        definition = self.view.attempt.dictionary_view.dictionary.definition(key)
        coverage = next(v for v in data["coverage"] if v["field_key"] == key)
        self.details.setPlainText(json.dumps(dict(definition=definition, coverage=coverage,
            observations=values, unit_references=data["unit_references"],
            raw_value_representation=data["raw_value_representation"],
            limits=data["limits"], source_freshness=data["source_freshness"],
            physical_calibration=data["physical_calibration"], geometry_creation=data["geometry_creation"]),
            ensure_ascii=True, indent=2, allow_nan=False))

    def _failed(self, token, error):
        if token != self.active or token[1] != self.report_key or self.closed:
            return
        self.active, self.busy = None, False
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Новое чтение полей не подтверждено. " +
            ("Показаны прежние исторические значения." if self.view else "Значения NOT_PROVIDED; не пустые и не нулевые."))
        error = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(error.heading + "\n" + error.details)
        self._controls()

    def closeEvent(self, event):
        self.closed = True
        self.cancel()
        self._controls()
        super().closeEvent(event)
