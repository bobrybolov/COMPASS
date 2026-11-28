"""Read-only T08 screen/state/action inventory, separate from scientific readiness."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QLabel, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical
from .screen_catalogue import screen_catalogue


def label(text):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    return result


def table(headers):
    result = QTableWidget(0, len(headers))
    result.setHorizontalHeaderLabels(headers)
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    result.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    return result


def fill(widget, rows):
    widget.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            widget.setItem(row, column, QTableWidgetItem(str(value)))
    widget.resizeColumnsToContents()


class ScreenCataloguePanel(QWidget):
    navigateRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.catalogue = screen_catalogue()
        self.selected_screen = None
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Реестр реализации UI. Достижимый маршрут не означает готовые формы, "
            "научную готовность или принятие T63. Данные этого реестра — состояние кода, "
            "а не результат анализа проекта."))
        self.summary = label(
            "15 маршрутов; общие и специальные состояния; 101 запланированный вид. "
            "Все формы реализованы частично; route/remote требования неполны. T63: NOT_RUN.")
        layout.addWidget(self.summary)
        self.screens = table(["Экран", "Название", "Формы", "Backend connection", "Запланировано видов"])
        fill(self.screens, [(x["screen_id"], x["title"], x["forms_implementation"],
                             x["backend_connection"], len(x["views"]))
                            for x in self.catalogue["screens"]])
        layout.addWidget(self.screens)
        self.open_button = QPushButton("Перейти к выбранному экрану")
        self.open_button.clicked.connect(self.open_selected)
        layout.addWidget(self.open_button)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.states = table(["Состояние", "Реализация", "Требуемое поведение", "Текущий scope"])
        tabs.addTab(self.states, "Состояния")
        self.actions = table(["Действие", "Реализация", "Подключённая операция", "Текущий scope"])
        tabs.addTab(self.actions, "Действия")
        self.views = table(["Вид", "Название", "Единицы", "UI renderer", "Source binding"])
        tabs.addTab(self.views, "101 представление")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        tabs.addTab(self.details, "Полная карточка")
        layout.addWidget(label(
            "Покрытие таблицы не открывает FULL_DRAFT_UI_READY: нужны полные формы/состояния/"
            "действия, backend contracts, маркированные fixtures, limitations, "
            "target-build launch и принятая полная route/headless проверка."))
        self.screens.itemSelectionChanged.connect(self._selected)
        self.screens.selectRow(0)

    def _selected(self):
        row = self.screens.currentRow()
        if not 0 <= row < len(self.catalogue["screens"]):
            self.selected_screen = None
            self.open_button.setEnabled(False)
            return
        screen = self.catalogue["screens"][row]
        self.selected_screen = screen["screen_id"]
        self.open_button.setEnabled(True)
        fill(self.states, [(x["state"], x["implementation"], x["requirement"], x["scope"])
                           for x in screen["states"]])
        fill(self.actions, [(x["label"], x["implementation"],
                             x["connected_operation"] or "NOT_CONNECTED", x["scope"])
                            for x in screen["actions"]])
        fill(self.views, [(x["view_id"], x["title"],
                           x["unit"] if x["unit"] is not None else "Не указаны в источнике [UNSPECIFIED]",
                           x["renderer_implementation"], x["source_binding_status"])
                          for x in screen["views"]])
        self.details.setPlainText(canonical(screen))

    def open_selected(self):
        if self.selected_screen is not None:
            self.navigateRequested.emit(self.selected_screen)
