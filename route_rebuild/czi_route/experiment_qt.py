"""Small Qt helpers shared by experiment views."""

from .ui_text import ui
from threading import Event

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QAbstractItemView
from .qt_text import QPushButton, QTableWidget

from .analysis_contracts import require


def button(label, action, layout, name=None, *, write=False):
    widget = QPushButton(label)
    widget.setAutoDefault(False)
    widget.setProperty('requiresWritableExperiment', write)
    if name:
        widget.setObjectName(name)
    widget.clicked.connect(action)
    layout.addWidget(widget)
    return widget


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QAbstractItemView.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectRows)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


class Work(QThread):
    result = Signal(object)
    failed = Signal(object)
    progress = Signal(int, int, str)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn
        self.cancel = Event()

    def boundary(self):
        require(not self.cancel.is_set(), 'D08_CANCELLED',
                ui('Операция остановлена; прежние снимки и готовые файлы сохранены.'))

    def run(self):
        try:
            self.result.emit(self.fn(self.boundary, self.progress.emit))
        except Exception as error:
            self.failed.emit(error)
