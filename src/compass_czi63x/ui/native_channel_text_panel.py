"""Separate bounded P01.1 text tab; preserves the old raw34 channel viewer."""
from dataclasses import dataclass
import json
from pathlib import Path

from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
    QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .native_channel_text_presentation import ChannelTextReader, ChannelTextPresentation, endpoint_key
from .native_report_presentation import NativeReportPresentation
from .job_attempts_panel import table, fill
from .platform_panel import label
from .record_pages import RecordPages

CHANNEL_TEXT_VIEWER_V1 = dict(max_xml_bytes=2097152, max_nodes=100000, max_depth=256,
    max_text_bytes=2097152, max_value_bytes=65536, max_output_bytes=4194304, max_channels=256)
CAPACITY_BOUNDS = dict(CHANNEL_TEXT_VIEWER_V1, max_channels=4096)
CAPACITY_LABELS = dict(max_xml_bytes="XML, байт", max_nodes="XML узлов", max_depth="Глубина XML",
    max_text_bytes="XML текст, байт", max_value_bytes="Одно значение, байт",
    max_output_bytes="Полный результат извлечения, байт", max_channels="XML элементов Channel")


@dataclass(frozen=True)
class TextChannelRow:
    body: str

    def to_dict(self):
        return json.loads(self.body)


class NativeChannelTextPanel(QWidget):
    def __init__(self, client, *, namespace_id=None, fingerprint=None, profile_root=None,
                 history=None, parent=None):
        super().__init__(parent)
        self.client, self.namespace_id, self.fingerprint = client, namespace_id, fingerprint
        self.history = history
        self.reader = None if profile_root is None else ChannelTextReader(client, Path(profile_root))
        self.report = self.view = self.last_result = self.active = None
        self.current = self.busy = self.closed = False
        self.serial = self.navigation_revision = 0
        self.phase = "NOT_BOUND"
        self.explicit_options = tuple((key, 0) for key in CAPACITY_BOUNDS)
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Текстовые поля XML-каналов ещё не запрошены.")
        self.scope_label = label(
            "Сохранённый XML: семь текстовых полей P01.1. Native C и биологический маркер не установлены. "
            "Пустая коллекция XML не означает пустое CZI.")
        layout.addWidget(self.state_label)
        layout.addWidget(self.scope_label)
        self.read_button = QPushButton("Прочитать текст XML-каналов из сохранённого отчёта")
        self.read_button.clicked.connect(self.read)
        layout.addWidget(self.read_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        capacity_page = QWidget()
        cap = QVBoxLayout(capacity_page)
        self.limits_profile = QComboBox()
        self.limits_profile.addItem("Пределы не предоставлены", None)
        self.limits_profile.addItem("Применить явно: channel-text-viewer-v1", "channel-text-viewer-v1")
        cap.addWidget(self.limits_profile)
        form = QFormLayout()
        self.capacities = {}
        for name, maximum in CAPACITY_BOUNDS.items():
            spin = QSpinBox()
            spin.setRange(0, maximum)
            spin.setSpecialValueText("Не предоставлено")
            spin.valueChanged.connect(self._capacity_changed)
            self.capacities[name] = spin
            form.addRow(CAPACITY_LABELS[name], spin)
        cap.addLayout(form)
        cap.addWidget(label(
            "Все семь пределов выбираются явно. Полный HTTP-ответ ограничен 2 МиБ независимо от предела "
            "результата извлечения. Превышение не обрезает данные и не меняет пределы автоматически."))
        cap.addStretch()
        self.tabs.addTab(capacity_page, "Пределы чтения")
        self.limits_profile.currentIndexChanged.connect(self._profile_changed)
        records_page = QWidget()
        part = QVBoxLayout(records_page)
        search_bar = QHBoxLayout()
        search_bar.addWidget(label("Буквальный поиск в записанных полях"))
        self.search = QLineEdit()
        self.search.setMaxLength(2**31-1)
        self.search.textChanged.connect(self._filter)
        search_bar.addWidget(self.search, 1)
        part.addLayout(search_bar)
        self.search_label = label("Коллекция ещё не прочитана; число элементов не установлено.")
        part.addWidget(self.search_label)
        self.records = table(["XML ordinal", "Записанный XML Id", "Name — JSON строка",
                              "Name status", "Повтор Id", "Native C"])
        self.pages = RecordPages(self.records, render=ChannelTextPresentation.record_cells,
            inventory_note="Все подтверждённые XML элементы сохранены; ordinal не является native C.",
            empty_note="Нет строк в выбранном локальном представлении; состояние коллекции указано в сведениях.")
        part.addWidget(self.pages, 2)
        self.records.itemSelectionChanged.connect(self._selected)
        self.pages.pageChanged.connect(self._selected)
        self.fields = table(["Поле P01.1", "Состояние", "Точное значение — JSON", "Причина"])
        self.fields.itemSelectionChanged.connect(self._field_selected)
        part.addWidget(self.fields, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(160)
        part.addWidget(self.details, 1)
        self.tabs.addTab(records_page, "Текстовые поля")
        self.summary = table(["Сведения", "Записанное значение"])
        self.tabs.addTab(self.summary, "Область и привязка")
        raw_page = QWidget()
        raw_layout = QVBoxLayout(raw_page)
        self.full_button = QPushButton("Показать полный JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full)
        raw_layout.addWidget(self.full_button)
        self.full_json = QPlainTextEdit()
        self.full_json.setReadOnly(True)
        raw_layout.addWidget(self.full_json)
        self.tabs.addTab(raw_page, "Полный JSON")
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(95)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _key(self):
        if self.report is None:
            return None
        data = self.report.report.to_dict()
        return data["artifact_id"], data["manifest_sha256"], data["payload_sha256"]

    def _options(self):
        return dict(self.explicit_options)

    def _eligible(self):
        if (self.closed or not self.current or self.report is None or self.reader is None
                or self.namespace_id is None or self.fingerprint is None):
            return False
        return self.history is None or (
            self.history.current.screen_id == "S15"
            and self.history.current.project_id == self.report.source["project_id"])

    def _controls(self):
        self.read_button.setEnabled(self._eligible() and not self.busy
                                    and all(value > 0 for value in self._options().values()))
        self.full_button.setEnabled(self.view is not None)
        self.pages.set_busy(self.busy)

    def _cancel(self):
        self.serial += 1
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()

    def _historical(self, reason):
        self._cancel()
        self.last_result = None
        self.phase = "HISTORICAL_CONTEXT" if self.view else "NOT_REQUESTED"
        self.state_label.setText(reason + (" Ниже сохранён прежний исторический ответ." if self.view else ""))
        self._controls()

    def navigation_changed(self):
        self.navigation_revision += 1
        self._historical("Навигация изменилась; поздний ответ прежнего чтения не принят.")

    def bind_report(self, report, *, current):
        old = self._key()
        self.report = report if isinstance(report, NativeReportPresentation) else None
        changed = old != self._key()
        was_current = self.current
        self.current = bool(current and self.report is not None)
        if changed:
            self._cancel()
            self.view = self.last_result = None
            self.pages.set_records((), reset=True)
            self.fields.setRowCount(0)
            self.summary.setRowCount(0)
            self.details.clear()
            self.full_json.clear()
            self.diagnostics.clear()
            self.phase = "NOT_REQUESTED" if self.report else "NOT_BOUND"
            self.state_label.setText("Новый сохранённый отчёт; текст XML-каналов ещё не прочитан."
                                    if self.report else "Исходный отчёт не выбран.")
            self.search_label.setText("Коллекция ещё не прочитана; число элементов не установлено.")
        elif was_current and not self.current:
            self._historical("Привязка исходного отчёта не подтверждена.")
        self._controls()

    def _profile_changed(self, index):
        options = CHANNEL_TEXT_VIEWER_V1 if self.limits_profile.currentData() else dict.fromkeys(self.capacities, 0)
        for name, spin in self.capacities.items():
            spin.blockSignals(True)
            spin.setValue(options[name])
            spin.blockSignals(False)
        self._capacity_changed()

    def _capacity_changed(self, *_):
        self.explicit_options = tuple((name, spin.value()) for name, spin in self.capacities.items())
        self._historical("Пределы изменились; новый запрос выбирается явно.")

    def _token(self):
        return (self.serial, self._key(), self.navigation_revision,
                None if self.history is None else self.history.revision,
                self.client.snapshot_cache_info()["generation"], endpoint_key(self.client),
                hash_value(self._options()))

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        self.serial += 1
        token = self._token()
        report = self.report
        options = self._options()
        max_channels = options.pop("max_channels")
        previous = self.last_result
        self.active, self.busy, self.phase = token, True, "LOADING"
        self.state_label.setText("Читается сохранённый XML-текст; CZI и native worker не открываются…")
        self.diagnostics.clear()
        self._controls()
        reader, client, history = self.reader, self.client, self.history
        namespace_id, fingerprint = self.namespace_id, self.fingerprint
        def consume():
            # Worker entry uses immutable token and Python facts, never Qt controls.
            if (self.closed or not self.current or not self._eligible() or self.active != token
                    or self._token() != token or self.reader is not reader or self.client is not client
                    or self.history is not history or self.namespace_id != namespace_id or self.fingerprint != fingerprint):
                raise ClientError("UI_CHANNEL_TEXT_QUEUED_SELECTION_STALE",
                    "Контекст XML-каналов изменился до начала чтения; прежний запрос не отправлен.")
            return reader.read(report, namespace_id=namespace_id, fingerprint=fingerprint,
                limits=options, max_channels=max_channels, previous=previous)
        self.calls.submit_latest(token, consume)

    def _accepts(self, token):
        if token != self.active:
            return False
        if not self._eligible() or token != self._token():
            self._historical("Контекст изменился во время чтения; поздний ответ отброшен.")
            return False
        return True

    def _done(self, token, result):
        if not self._accepts(token):
            return
        self.active, self.busy = None, False
        self.last_result, self.view = result, result.presentation
        self.phase = "RECORDED_TEXT"
        data = self.view.view.to_dict()
        self.state_label.setText(data["environment_kind"] + " · сохранённый XML-текст прочитан. "
            "Текущие байты CZI не перепроверены [NOT_REVALIDATED].")
        fill(self.summary, self.view.summary_rows())
        self.full_json.clear()
        self._filter()
        self._controls()

    def _failed(self, token, error):
        if not self._accepts(token):
            return
        self.active, self.busy, self.last_result = None, False, None
        too_large = getattr(error, "status", None) == 413 or getattr(error, "code", "") == "UI_RESPONSE_TOO_LARGE"
        self.phase = "WHOLE_RESPONSE_TOO_LARGE" if too_large else ("HISTORICAL_ERROR" if self.view else "ERROR")
        self.state_label.setText(
            ("Полный ответ не помещается в выбранные пределы. Пределы не изменены. " if too_large else
             "Новое чтение не подтверждено. ") +
            ("Показан прежний исторический ответ." if self.view else "Подтверждённого ответа нет; это не пустая коллекция."))
        presentation = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(presentation.heading + "\n" + presentation.details)
        self._controls()

    def _filter(self, *_):
        if self.view is None:
            return
        data = self.view.view.to_dict()
        query = self.search.text()
        all_records = data["records"]
        rows = [row for row in all_records if not query or any(
            isinstance(field["raw_value"], str) and query in field["raw_value"]
            for field in row["fields"])]
        self.pages.set_records(tuple(TextChannelRow(canonical(dict(row,
            id="xml-ordinal-" + str(row["xml_element_ordinal"])))) for row in rows), reset=True)
        count = data["xml_channel_element_count"]
        self.search_label.setText(
            "Совпало XML элементов: " + str(len(rows)) + " из " + (str(count) if count is not None else "неустановленного числа")
            + ". Поиск буквальный, с учётом регистра; только в подтверждённой коллекции. "
            + ChannelTextPresentation.status_text(data["collection_state"]))

    def _selected(self):
        self.details.clear()
        row = self.pages.selected_record()
        fill(self.fields, () if row is None else tuple(
            (field["field_key"], ChannelTextPresentation.status_text(field["status"]),
             json.dumps(field["raw_value"], ensure_ascii=True), str(field["reason_code"]))
            for field in row.to_dict()["fields"]))

    def _field_selected(self):
        record = self.pages.selected_record()
        index = self.fields.currentRow()
        if record is None or index < 0 or self.view is None:
            self.details.clear()
            return
        key = self.fields.item(index, 0).text()
        field = next(item for item in record.to_dict()["fields"] if item["field_key"] == key)
        definition = next(item for item in self.view.attempt.dictionary.dictionary.to_dict()["fields"] if item["key"] == key)
        self.details.setPlainText(canonical(dict(xml_element_ordinal=record.to_dict()["xml_element_ordinal"],
            definition=definition, recorded_field=field, native_channel_mapping="NOT_RESOLVED",
            biological_role_mapping="NOT_INFERRED", raw_value_representation="XML_DECODED_TEXT_NOT_SOURCE_SUBSTRING")))

    def show_full(self):
        if self.view is not None:
            self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self, event):
        self.closed = True
        self._cancel()
        self._controls()
        super().closeEvent(event)
