"""P01 dictionary definitions only. This widget never supplies scene observations."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .source_inventory import DictionaryView


def label(text=""):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    return item


class MetadataDictionaryPanel(QWidget):
    def __init__(self, client, *, expected_fingerprint, expected_project_id, parent=None):
        super().__init__(parent)
        self.client = client
        self.expected_fingerprint, self.expected_project_id = expected_fingerprint, expected_project_id
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.view = None
        self.last_error = None
        self.busy = False
        self.phase = "NOT_LOADED"
        self._request = 0
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "DOCUMENT_ONLY — определения полей P01. Это словарь, не извлечённые значения сцены. "
            "Отсутствующий, пустой XML, unreadable и derived различаются в будущем "
            "MetadataObservation; здесь наблюдения не создаются."))
        self.state_label = label("Словарь ещё не запрошен.")
        self.source_label = label()
        self.reader_label = label()
        for item in (self.state_label, self.source_label, self.reader_label):
            layout.addWidget(item)
        self.refresh_button = QPushButton("Обновить определения P01")
        self.refresh_button.clicked.connect(self.refresh)
        layout.addWidget(self.refresh_button)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Поле", "Scope", "Role", "Unit policy", "Scoped source path", "Purpose", "Notes"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(200)
        layout.addWidget(self.details)
        layout.addWidget(label(
            "Actual metadata extraction: NOT_RUN. Значения, единицы и corrections не заполняются "
            "из примеров словаря. Reference-study counts не являются данными текущего проекта."))

    def refresh(self):
        self._request += 1
        self.busy, self.phase, self.last_error = True, "LOADING", None
        self.refresh_button.setEnabled(False)
        self.state_label.setText("Чтение определений P01…")
        def read():
            profile = self.client.snapshot("/v1/profiles/source")
            snapshot = self.client.snapshot("/v1/profiles/metadata-dictionary", force=True)
            return DictionaryView.parse(
                snapshot, profile, expected_fingerprint=self.expected_fingerprint,
                expected_project_id=self.expected_project_id)
        self.calls.submit(self._request, read)

    def _done(self, request, view):
        if request != self._request:
            return
        self.view, self.busy, self.phase = view, False, "LOADED"
        self.refresh_button.setEnabled(True)
        data = view.dictionary.to_dict()
        self.state_label.setText("Загружены 76 определений; наблюдения metadata: NOT_RUN.")
        self.source_label.setText(
            f"{data['protocol_id']} v{data['protocol_revision']} [{view.protocol_status}]; "
            f"source SHA256: {data['source_sha256']}; dictionary revision: {data['dictionary_sha256']}")
        self.reader_label.setText("Reader reference из протокола (source pin; не установленный runtime): " +
                                  canonical(data["reader_reference"]))
        keys = ("key", "scope", "role", "unit_policy", "source_path", "purpose", "notes")
        self.table.clearSelection()
        self.table.setRowCount(len(data["fields"]))
        for row, definition in enumerate(data["fields"]):
            for column, key in enumerate(keys):
                item = QTableWidgetItem(definition[key])
                item.setToolTip(definition[key])
                self.table.setItem(row, column, item)
        self.details.setPlainText(
            "Определения доступны. Выберите поле; фактических MetadataObservation этот API не предоставляет.")

    def _failed(self, request, error):
        if request != self._request:
            return
        self.busy, self.phase, self.last_error = False, "ERROR", error
        self.refresh_button.setEnabled(True)
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading + (
            " Показан последний подтверждённый словарь." if self.view else " Словарь не подтверждён."))
        self.details.setPlainText(view.details)

    def _selected(self):
        row = self.table.currentRow()
        if self.view is not None and 0 <= row < self.table.rowCount():
            definition = self.view.dictionary.to_dict()["fields"][row]
            self.details.setPlainText("\n".join(f"{key}: {value}" for key, value in definition.items()) +
                                      "\nФактическое значение сцены: NOT_RUN / не предоставлено.")
