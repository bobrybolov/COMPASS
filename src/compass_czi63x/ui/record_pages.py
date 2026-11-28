"""Bound only Qt table rows; retain the complete confirmed DTO inventory."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QVBoxLayout, QWidget


class RecordPages(QWidget):
    pageChanged = Signal()

    def __init__(self, table, *, render, page_size=100, parent=None,
                 inventory_note="Только декларации; фактическое чтение не подтверждено.",
                 empty_note="Зарегистрированных строк на этой странице нет. Это не результат чтения CZI."):
        super().__init__(parent)
        if type(page_size) is not int or not 1 <= page_size <= 500:
            raise ValueError("Explicit bounded table page size required")
        self.table = table
        self.render = render
        self.page_size = page_size
        self.inventory_note, self.empty_note = inventory_note, empty_note
        self.records = ()
        self.page = 0
        self.busy = False
        self._visible = {}
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.previous_button = QPushButton("Предыдущая страница")
        self.next_button = QPushButton("Следующая страница")
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        bar.addWidget(self.previous_button)
        bar.addWidget(self.summary, 1)
        bar.addWidget(self.next_button)
        layout.addLayout(bar)
        layout.addWidget(table, 1)
        self.previous_button.clicked.connect(lambda: self.move(-1))
        self.next_button.clicked.connect(lambda: self.move(1))
        self.set_records(())

    def set_busy(self, busy):
        self.busy = bool(busy)
        self._controls()

    def _controls(self):
        self.previous_button.setEnabled(not self.busy and self.page > 0)
        self.next_button.setEnabled(not self.busy and (self.page + 1) * self.page_size < len(self.records))
        self.table.setEnabled(not self.busy)

    def set_records(self, records, *, reset=False):
        self.records = tuple(records)
        self.page = 0 if reset else min(self.page, max(0, (len(self.records) - 1) // self.page_size))
        self._fill()

    def move(self, delta):
        if self.busy or delta not in (-1, 1):
            return
        page = self.page + delta
        if not 0 <= page <= max(0, (len(self.records) - 1) // self.page_size):
            return
        self.page = page
        self._fill()

    def selected_record(self):
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return self._visible.get(item.data(Qt.ItemDataRole.UserRole)) if item is not None and item.isSelected() else None

    def _fill(self):
        start = self.page * self.page_size
        rows = self.records[start:start + self.page_size]
        self._visible = {record.to_dict()["id"]: record for record in rows}
        sorting = self.table.isSortingEnabled()
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.clearSelection()
        self.table.setRowCount(len(rows))
        for row, record in enumerate(rows):
            data = record.to_dict()
            for col, value in enumerate(self.render(data)):
                text = str(value) if value is not None else "Не предоставлено [null]"
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, data["id"])
                item.setToolTip(text)
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()
        self.table.setSortingEnabled(sorting)
        self.table.clearSelection()
        self.table.blockSignals(False)
        total = len(self.records)
        self.summary.setText(
            f"Строки {start + 1}–{start + len(rows)} из {total}; страница {self.page + 1}. "
            + self.inventory_note if rows else self.empty_note)
        self._controls()
        self.pageChanged.emit()
