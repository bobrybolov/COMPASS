"""Explicit bounded native report consumer. XML is always plain text; no native adapter."""
from dataclasses import dataclass
from urllib.parse import quote
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from compass_czi63x.native_metadata_report_contract import FORMAT
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .native_report_presentation import NativeReportPresentation, NativeInputObservation
from .platform_panel import label
from .record_pages import RecordPages
from .native_scalar_panel import NativeScalarPanel
from .native_census_panel import NativeCensusPanel
from .native_channel_panel import NativeChannelPanel
from .native_channel_text_panel import NativeChannelTextPanel
from .recorded_support_panel import RecordedNativeSupportPanel
from .processing_xml_panel import ProcessingXmlPanel
from .native_geometry_metadata_panel import NativeGeometryMetadataPanel
from .native_subblock_panel import NativeSubblockPanel
from .native_context_panel import NativeContextPanel


@dataclass(frozen=True)
class CaptureRow:
    """UI row identity is the recorded ordinal, never biological identity."""
    body: str

    def to_dict(self):
        return json.loads(self.body)


def _table(headers):
    value = QTableWidget(0, len(headers))
    value.setHorizontalHeaderLabels(headers)
    value.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    value.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    value.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    value.horizontalHeader().setStretchLastSection(True)
    return value


def _fill(table, rows):
    rows = tuple(rows)
    table.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, text in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            table.setItem(row, column, item)
    table.resizeColumnsToContents()
    for column in range(table.columnCount()):
        table.setColumnWidth(column, min(table.columnWidth(column), 620))
    table.resizeRowsToContents()


class NativeMetadataReportPanel(QWidget):
    scopeSourceRequested = Signal(str, str)
    publicationReportRequested = Signal(object, object)

    def __init__(self, client, *, namespace_id=None, fingerprint=None, profile_root=None, history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.parent_status = self.parent_id = self.view = None
        self.project_context = self.source_context = None
        self.observation = NativeInputObservation.unconfirmed("Чтение не запрашивалось.")
        self.serial, self.active, self.busy = 0, None, False
        self.phase = "NOT_SELECTED"
        self.global_xml_text = None
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Выберите принятый артефакт native metadata.")
        self.scope_label = label()
        self.binding_label = label()
        for widget in (self.state_label, self.scope_label, self.binding_label):
            layout.addWidget(widget)
        self.read_button = QPushButton("Прочитать сохранённые native metadata")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.publication_button = QPushButton("Выбрать полный отчёт для публикации чтения")
        self.publication_button.clicked.connect(self.open_source_publication)
        layout.addWidget(self.publication_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.summary = _table(["Поле", "Сохранённое значение"])
        self.tabs.addTab(self.summary, "Источник и версии")
        dimensions = QWidget()
        dimensions_layout = QVBoxLayout(dimensions)
        self.axes = _table(["Исходная ось", "Native size"])
        dimensions_layout.addWidget(self.axes, 1)
        self.ranges = _table(["Dimension set — индекс записи", "Предоставленные half-open диапазоны"])
        self.range_pages = RecordPages(self.ranges,
            render=lambda d: (d["ordinal"], canonical(d["ranges"])),
            inventory_note="Сохранённые диапазоны reader; отсутствующие оси не добавлены.",
            empty_note="Сохранённых dimension sets нет; это не нулевой размер изображения.")
        dimensions_layout.addWidget(self.range_pages, 2)
        self.tabs.addTab(dimensions, "Оси и диапазоны")
        xml_page = QWidget()
        xl = QVBoxLayout(xml_page)
        self.xml_label = label()
        xl.addWidget(self.xml_label)
        self.xml_escaped = QCheckBox("Точная XML-строка с JSON escapes — сохраняет CR/LF и все символы")
        self.xml_escaped.toggled.connect(self._xml_mode_changed)
        xl.addWidget(self.xml_escaped)
        xl.addWidget(label(
            "Читаемый plain text: Qt показывает переводы строк как LF. "
            "Сохранённый XML и его UTF-8 SHA256 не меняются. "
            "Для точной строки выберите JSON escapes; это тоже plain text, без HTML/XML исполнения."))
        self.global_xml = QPlainTextEdit()
        self.global_xml.setReadOnly(True)
        xl.addWidget(self.global_xml)
        self.tabs.addTab(xml_page, "Global XML — текст")
        subblocks = QWidget()
        sl = QVBoxLayout(subblocks)
        self.subblock_label = label()
        sl.addWidget(self.subblock_label)
        self.subblocks = _table(["Reader record index", "Предоставленные coordinates", "XML UTF-8 bytes", "XML SHA256"])
        self.subblock_pages = RecordPages(self.subblocks,
            render=lambda d: (d["reader_record_index"], canonical(d["coordinates"]),
                              d["xml"]["utf8_bytes"], d["xml"]["utf8_sha256"]),
            inventory_note="Сохранённые записи native metadata; порядок/дубликаты coordinates сохранены.",
            empty_note="В сохранённом capture нет subblock metadata records; это не пустое изображение/биологический результат.")
        self.subblocks.itemSelectionChanged.connect(self._subblock_selected)
        self.subblock_pages.pageChanged.connect(self._subblock_selected)
        sl.addWidget(self.subblock_pages, 2)
        self.subblock_xml_label = label("Выберите запись для просмотра XML.")
        sl.addWidget(self.subblock_xml_label)
        self.subblock_xml = QPlainTextEdit()
        self.subblock_xml.setReadOnly(True)
        sl.addWidget(self.subblock_xml, 2)
        self.tabs.addTab(subblocks, "Subblock XML — текст")
        self.bindings = _table(["Регистрационное поле", "В сохранённом плане", "При отдельном чтении metadata"])
        self.tabs.addTab(self.bindings, "Сопоставление регистрационных pins")
        full_page = QWidget()
        fl = QVBoxLayout(full_page)
        self.full_button = QPushButton("Показать полный сохранённый JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full)
        fl.addWidget(self.full_button)
        self.full_json = QPlainTextEdit()
        self.full_json.setReadOnly(True)
        fl.addWidget(self.full_json)
        self.tabs.addTab(full_page, "Полный JSON")
        self.scalars = NativeScalarPanel(client, namespace_id=namespace_id, fingerprint=fingerprint)
        self.tabs.addTab(self.scalars, "Поля P01 — частичное извлечение")
        self.census = NativeCensusPanel(client, namespace_id=namespace_id, fingerprint=fingerprint)
        self.tabs.addTab(self.census, "Metadata-index — аудит")
        self.channels = NativeChannelPanel(client, namespace_id=namespace_id, fingerprint=fingerprint)
        self.tabs.addTab(self.channels, "XML-каналы — без C binding")
        self.channel_text = NativeChannelTextPanel(client, namespace_id=namespace_id,
            fingerprint=fingerprint, profile_root=profile_root, history=history)
        self.tabs.addTab(self.channel_text, "XML-каналы — текст P01.1")
        self.recorded_support = RecordedNativeSupportPanel(client, namespace_id=namespace_id,
            fingerprint=fingerprint, profile_root=profile_root, history=history)
        self.tabs.addTab(self.recorded_support, "Явный план — saved header")
        self.processing_xml = ProcessingXmlPanel(client, namespace_id=namespace_id,
            fingerprint=fingerprint, profile_root=profile_root, history=history)
        self.tabs.addTab(self.processing_xml, "Processing XML — provenance")
        self.geometry_metadata = NativeGeometryMetadataPanel(client, namespace_id=namespace_id,
            fingerprint=fingerprint, profile_root=profile_root, history=history)
        self.tabs.addTab(self.geometry_metadata, "Шаг осей и file-Z — metadata")
        self.raw_subblocks = NativeSubblockPanel(client, namespace_id=namespace_id, fingerprint=fingerprint)
        self.tabs.addTab(self.raw_subblocks, "Raw subblock fields — без SceneSelector")
        self.raw_context = NativeContextPanel(client, namespace_id=namespace_id, fingerprint=fingerprint)
        self.tabs.addTab(self.raw_context, "Raw context — без Scene/Objective binding")
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(100)
        layout.addWidget(self.diagnostics)
        layout.addWidget(label(
            "Только сохранённый metadata report: текущее состояние CZI НЕ перепроверяется [NOT_REVALIDATED]. "
            "XML — буквальный текст, возвращённый библиотекой, а не оригинальные segment bytes. "
            "Полное извлечение76 полей, калибровка/channel mapping, пиксели и наука не выполнены. "
            "Нет вывода biological n/ролей TRAIN/CHECK, регистрации источников или запуска jobs."))
        self._controls()

    def _controls(self):
        data = self.parent_status.to_dict() if self.parent_status else None
        allowed = (data is not None and data["state"] == "COMMITTED"
                   and data["spec"]["metadata"]["format"] == FORMAT
                   and self.namespace_id is not None and self.fingerprint is not None)
        self.read_button.setEnabled(bool(allowed and not self.busy))
        self.full_button.setEnabled(self.view is not None)
        context_current = bool(self.view and self.phase == "RECORDED" and allowed and not self.busy
            and (self.project_context is None or self.project_context == self.view.source["project_id"])
            and (self.source_context is None or self.source_context == self.view.source["source_record"]["id"]))
        self.publication_button.setEnabled(context_current)
        self.scalars.bind_report(self.view, current=context_current)
        self.census.bind_report(self.view, current=context_current)
        self.channels.bind_report(self.view, current=context_current)
        self.channel_text.bind_report(self.view, current=context_current)
        self.recorded_support.bind_report(self.view, self.parent_status, current=context_current)
        self.processing_xml.bind_report(self.view, self.parent_status, current=context_current,
            selection_revision=self.serial)
        self.geometry_metadata.bind_report(self.view, self.parent_status, current=context_current,
            selection_revision=self.serial)
        self.raw_subblocks.bind_report(self.view, current=context_current)
        self.raw_context.bind_report(self.view, current=context_current)
        self.range_pages.set_busy(self.busy)
        self.subblock_pages.set_busy(self.busy)

    def _cancel_read(self):
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()

    def begin_parent(self, artifact_id):
        self._cancel_read()
        self.parent_status = None
        if artifact_id != self.parent_id:
            self.clear()
            self.parent_id = artifact_id
        if self.view is not None:
            self.phase = "HISTORICAL_PARENT_UNCONFIRMED"
            self.state_label.setText("Показан прежний сохранённый отчёт; состояние родителя перечитывается.")
        self._controls()

    def clear(self):
        self._cancel_read()
        self.parent_id = self.parent_status = self.view = None
        self.observation = NativeInputObservation.unconfirmed("Текущая привязка не предоставлена.")
        self.phase = "NOT_SELECTED"
        self.summary.setRowCount(0)
        self.axes.setRowCount(0)
        self.range_pages.set_records((), reset=True)
        self.subblock_pages.set_records((), reset=True)
        self.global_xml_text = None
        self.global_xml.clear()
        self.subblock_xml.clear()
        self.full_json.clear()
        self.bindings.setRowCount(0)
        self.diagnostics.clear()
        self.xml_label.clear()
        self.subblock_label.clear()
        self.subblock_xml_label.setText("Выберите запись для просмотра XML.")
        self.state_label.setText("Выберите принятый артефакт native metadata.")
        self.scope_label.clear()
        self.binding_label.clear()
        self._controls()

    def bind_parent(self, parent):
        identity = parent.to_dict()["spec"]["metadata"]["id"] if parent else None
        if identity != self.parent_id:
            self.begin_parent(identity)
        self.parent_status = parent
        data = parent.to_dict() if parent else None
        if self.view is None:
            self.phase = "NOT_REQUESTED"
            self.state_label.setText(
                "Сохранённые native metadata ещё не прочитаны [NOT_PROVIDED]."
                if data and data["spec"]["metadata"]["format"] == FORMAT
                else "Выбранный артефакт не является native metadata report.")
        elif data is None or data["state"] != "COMMITTED":
            self.phase = "HISTORICAL_PARENT_UNAVAILABLE"
            self.state_label.setText("Показан прежний отчёт; текущий parent не подтверждён как COMMITTED.")
        self._controls()

    def set_project_context(self, project_id):
        self.project_context = project_id
        self._binding_text()
        self._controls()

    def set_source_context(self, source_id):
        self.source_context = source_id
        self._binding_text()
        self._controls()

    def _binding_text(self):
        if self.view is None:
            return
        source = self.view.source
        if self.project_context is None:
            scope = "Активный биологический проект не выбран; отчёт остаётся историческим."
        elif self.project_context != source["project_id"]:
            scope = "Другой активный проект: " + self.project_context + ". Отчёт относится к " + source["project_id"] + "."
        else:
            scope = "Проект отчёта совпадает с выбранным проектом; это не проверка текущих bytes."
        if self.source_context is not None:
            scope += (" ID декларации совпал с сохранённым источником; это не current freshness."
                      if self.source_context == source["source_record"]["id"] else
                      " Выбранная декларация источника другая: " + self.source_context + ".")
        self.scope_label.setText(scope)
        states = {"MATCHED": "Регистрационные pins совпали при отдельном чтении.",
                  "CHANGED": "Регистрационные pins изменены; показан исторический отчёт.",
                  "NOT_PROVIDED": "Текущая регистрационная привязка не подтверждена [NOT_PROVIDED]."}
        self.binding_label.setText(states[self.observation.state] + " " + self.observation.reason)

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        parent = self.parent_status
        aid = self.parent_id
        token = ("native-report", self.serial, aid)
        self.active, self.busy = token, True
        self.phase = "LOADING"
        self.state_label.setText("Чтение полного сохранённого отчёта; raw CZI не открывается…")
        self.diagnostics.clear()
        self._controls()
        def consume():
            view = NativeReportPresentation.from_snapshot(
                self.client.snapshot("/v1/artifacts/" + quote(aid, safe="") + "/report", force=True),
                parent=parent, namespace_id=self.namespace_id, fingerprint=self.fingerprint)
            try:
                registry = self.client.snapshot("/v1/registry", force=True)
                inventory = self.client.snapshot("/v1/projects/" + quote(view.source["project_id"], safe="") + "/sources", force=True)
                observation = NativeInputObservation.compare(view, registry, inventory)
            except Exception as error:
                observation = NativeInputObservation.unconfirmed(str(error))
            return view, observation
        self.calls.submit_latest(token, consume)

    def _done(self, token, result):
        if token != self.active or token[2] != self.parent_id:
            return
        self.active, self.busy = None, False
        self.view, self.observation = result
        self.phase = "RECORDED"
        environment = self.view.report.to_dict()["environment_kind"]
        self.state_label.setText(
            ("SYNTHETIC — тестовые данные интерфейса, не доказательство работы с реальным CZI. "
             if environment == "SYNTHETIC" else "REAL — сохранённый native metadata report. ")
            + "Текущее состояние CZI не перепроверялось.")
        data = self.view.report.to_dict()
        capture = data["payload"]["result"]["metadata_capture"]
        _fill(self.summary, self.view.rows)
        _fill(self.axes, ((axis, str(size) + (" [native unknown size]" if size == -1 else ""))
                          for axis, size in zip(capture["axes"], capture["native_sizes"])))
        self.range_pages.set_records(tuple(CaptureRow(canonical(
            dict(id="range-" + str(i), ordinal=i, ranges=row)))
            for i, row in enumerate(capture["dimension_ranges"])), reset=True)
        xml = capture["global_xml"]
        self.xml_label.setText(
            ("Текст XML пуст [VALID_EMPTY_TEXT]. " if xml["text"] == "" else "Сохранённый XML — plain text. ")
            + str(xml["utf8_bytes"]) + " UTF-8 bytes; SHA256 " + xml["utf8_sha256"])
        self.global_xml_text = xml["text"]
        self._xml_mode_changed()
        self.subblock_label.setText(
            "Сохранено metadata records: " + str(capture["subblock_count"])
            + ". Это не число сцен, клеток, biological n или обработанных пикселей.")
        self.subblock_pages.set_records(tuple(CaptureRow(canonical(
            dict(row, id="reader-record-" + str(row["reader_record_index"]))))
            for row in capture["subblocks"]), reset=True)
        self.full_json.clear()
        _fill(self.bindings, self.observation.rows)
        self._binding_text()
        self._controls()

    def _failed(self, token, error):
        if token != self.active or token[2] != self.parent_id:
            return
        self.active, self.busy = None, False
        self.observation = NativeInputObservation.unconfirmed("Новое чтение отчёта/привязки не подтверждено.")
        self.bindings.setRowCount(0)
        self.phase = "HISTORICAL_ERROR" if self.view is not None else "ERROR"
        self.state_label.setText(
            "Новое чтение не подтверждено. " +
            ("Ниже показан прежний исторический отчёт." if self.view else "Подтверждённого отчёта нет; это не пустой capture."))
        presentation = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(presentation.heading + "\n" + presentation.details)
        self._binding_text()
        self._controls()

    def _subblock_selected(self):
        record = self.subblock_pages.selected_record()
        if record is None:
            self.subblock_xml.clear()
            self.subblock_xml_label.setText("Выберите запись для просмотра XML.")
            return
        row = record.to_dict()
        xml = row["xml"]
        self.subblock_xml.setPlainText(self._xml_display(xml["text"]))
        self.subblock_xml_label.setText(
            "Reader record index " + str(row["reader_record_index"]) + "; "
            + ("пустой текст XML [VALID_EMPTY_TEXT]" if xml["text"] == "" else "XML plain text")
            + "; coordinates " + canonical(row["coordinates"]))

    def _xml_display(self, text):
        # This reversible ASCII representation avoids Qt paragraph/CRLF normalization.
        return json.dumps(text, ensure_ascii=True) if self.xml_escaped.isChecked() else text

    def _xml_mode_changed(self, *_):
        self.global_xml.setPlainText(
            self._xml_display(self.global_xml_text) if self.global_xml_text is not None else "")
        self._subblock_selected()

    def show_full(self):
        if self.view is not None:
            self.full_json.setPlainText(self.view.report.data_json)

    def closeEvent(self, event):
        self.scalars.close()
        self.census.close()
        self.channels.close()
        self.channel_text.close()
        self.recorded_support.close()
        self.processing_xml.close()
        self.geometry_metadata.close()
        self.raw_subblocks.close()
        self.raw_context.close()
        self._cancel_read()
        super().closeEvent(event)


    def publication_selection_state(self):
        parent=None if self.parent_status is None else canonical(self.parent_status.to_dict())
        report=None if self.view is None else self.view.report.to_dict()["payload_sha256"]
        return (self.parent_id,parent,report,self.phase,self.project_context,self.source_context,self.serial)

    def open_source_publication(self):
        self._controls()
        if self.publication_button.isEnabled() and self.view is not None and self.parent_status is not None:
            self.publicationReportRequested.emit(self.view,self.parent_status)
