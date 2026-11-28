"""S15 audit outbox. No client, cursor engine, timer, command or worker."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical
from .event_history import EventHistory
from .foundation_client import ClientError
from .platform_panel import label


class EventHistoryPanel(QWidget):
    refreshRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.history = EventHistory()
        self.phase = "NOT_LOADED"
        self.busy = False
        layout = QVBoxLayout(self)
        self.state_label = label("Журнал ещё не прочитан.")
        layout.addWidget(self.state_label)
        self.scope_label = label(
            "Outbox — аудит, не научный результат. Порядок задаёт seq. "
            "UTC timestamp не подтверждает научную точность гостевых часов.")
        layout.addWidget(self.scope_label)
        bar = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Фильтр по event ID, типу, aggregate или causal command")
        self.filter_edit.textChanged.connect(self._filter)
        bar.addWidget(self.filter_edit, 1)
        self.refresh_button = QPushButton("Прочитать новые события")
        self.refresh_button.clicked.connect(self.refreshRequested.emit)
        bar.addWidget(self.refresh_button)
        layout.addLayout(bar)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Seq", "Event type", "Aggregate", "Revision", "Causal command", "Среда"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        layout.addWidget(label(
            "Показываются последние 500 полученных событий. Фильтр меняет только отображение. "
            "Повторная доставка не увеличивает число записей. Snapshot recovery отмечает разрыв "
            "истории; пропущенные события не восстанавливаются догадкой."))

    def begin_read(self):
        self.busy, self.phase = True, "LOADING"
        self.refresh_button.setEnabled(False)
        self.state_label.setText("Чтение через общий replay cursor интерфейса…")

    def consume(self, update):
        try:
            self.history.apply(update)
        except ClientError as error:
            self.failed(error)
            return
        self.busy = False
        self.phase = "LOADED" if self.history.records else "EMPTY_VIEW"
        self.refresh_button.setEnabled(True)
        self.state_label.setText(
            f"Получено в текущей выборке: {len(self.history.records)}; cursor={self.history.cursor}; "
            f"namespace={self.history.environment or 'не установлен'}; "
            f"старых записей вне UI-буфера: {self.history.omitted}." +
            (" История имеет разрыв: snapshot recovery; полнота аудита не заявлена."
             if self.history.history_gap else ""))
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.history.records))
        for row, record in enumerate(self.history.records):
            data = record.to_dict()
            values = [str(data["seq"]), data["event_type"],
                      data["aggregate_type"] + "/" + data["aggregate_id"],
                      data["revision"], data["causal_command_id"] or "Не предоставлен",
                      data["environment_kind"]]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        for column in range(self.table.columnCount()):
            self.table.setColumnWidth(column, min(self.table.columnWidth(column), 300))
        self.table.blockSignals(False)
        self.details.clear()
        self._filter()

    def failed(self, error):
        self.busy, self.phase = False, "ERROR"
        self.refresh_button.setEnabled(True)
        self.state_label.setText(
            getattr(error, "code", "UI_EVENT_READ_ERROR") + ": " +
            getattr(error, "message_ru", "Журнал не удалось обновить.") +
            " Ранее полученные записи сохранены; полнота текущего аудита не подтверждена.")

    def blocked(self, reason):
        self.busy, self.phase = False, "BLOCKED"
        self.refresh_button.setEnabled(True)
        self.state_label.setText(reason)

    def _selected(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.history.records) and not self.table.isRowHidden(row):
            self.details.setPlainText(canonical(self.history.records[row].to_dict()))
        else:
            self.details.clear()

    def _filter(self):
        query = self.filter_edit.text().strip().casefold()
        for row, record in enumerate(self.history.records):
            data = record.to_dict()
            searchable = " ".join(str(data[key]) for key in (
                "event_id", "event_type", "aggregate_type", "aggregate_id", "causal_command_id"))
            self.table.setRowHidden(row, bool(query and query not in searchable.casefold()))
        self._selected()
