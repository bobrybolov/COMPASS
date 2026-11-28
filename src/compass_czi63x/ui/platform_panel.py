"""S15 read-only facts from actual platform/1; no install or qualification action."""
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)

from compass_czi63x.contracts import QUALIFICATION, canonical
from .execution_mode_panel import ExecutionModePanel
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .status_labels import AVAILABILITY_RU, QUALIFICATION_RU, status_text


def label(text=""):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return result


class StatusLegend(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Исполнение, доступность значения, покрытие, свежесть и научная квалификация — "
            "раздельные сведения. Завершённый job не квалифицирует метод."))
        rows = [("Доступность", code, text) for code, text in AVAILABILITY_RU.items()]
        rows += [("Квалификация", code, text) for code, text in QUALIFICATION_RU.items()]
        self.table = QTableWidget(len(rows), 3)
        self.table.setHorizontalHeaderLabels(["Ось", "Код", "Значение"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table)
        layout.addWidget(label(
            "Числовой 0 сохраняется только как фактическое наблюдение с известной областью. "
            "Valid-empty не заменяет missing/error/not-run; среднее пустой популяции — null. "
            "Устаревшее историческое число сохраняет причину и исходную generation. "
            "Покрытие показывается с expected/eligible/numeric и знаменателем."))
        layout.addWidget(label(
            "SYNTHETIC — тестовые данные интерфейса; DOCUMENT_ONLY — документы. "
            "REAL указывает namespace данных, а не успешный расчёт или квалификацию. "
            "Неизвестный код остаётся неподдерживаемым; разрешение действий приходит от backend."))


@dataclass(frozen=True)
class PlatformPresentation:
    facts: tuple[tuple[str, str], ...]
    qualification_text: str
    capabilities_text: str
    supported: bool
    details: str

    @classmethod
    def from_payload(cls, data):
        if not isinstance(data, dict) or data.get("schema_version") != "platform/1":
            raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемый platform contract.")
        keys = ("python", "os", "architecture", "sqlite", "registry_filesystem",
                "scientific_runtime_qualification")
        if (not all(isinstance(data.get(key), str) and data[key] for key in keys)
                or not isinstance(data.get("capabilities"), list)
                or not all(isinstance(value, str) and value for value in data["capabilities"])):
            raise ClientError("UI_INVALID_RESPONSE", "Некорректные сведения платформы.")
        names = (("Python сервера", "python"), ("ОС сервера", "os"),
                 ("Архитектура сервера", "architecture"), ("SQLite сервера", "sqlite"),
                 ("Filesystem реестра", "registry_filesystem"))
        facts = tuple((name, data[key]) for name, key in names)
        facts += tuple((name, "Не предоставлено сервером [NOT_REPORTED]")
                       for name in ("Qt/napari runtime", "GPU/CUDA", "Scientific lock",
                                    "Квалифицированный resource profile"))
        known = {"SOURCE_PROFILE", "REGISTRY", "EVENT_REPLAY"}
        capabilities = data["capabilities"]
        text = "; ".join(value if value in known else
                         f"Неподдерживаемая возможность [{value}]" for value in capabilities)
        qualification = data["scientific_runtime_qualification"]
        return cls(facts, status_text("qualification", qualification),
                   text or "Возможности не объявлены сервером.",
                   qualification in QUALIFICATION and all(value in known for value in capabilities),
                   canonical(data))


class PlatformPanel(QWidget):
    def __init__(self, client, *, autoload=False, parent=None):
        super().__init__(parent)
        self.client = client
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.request_number = 0
        self.busy = False
        self.phase = "NOT_LOADED"
        self.presentation = None
        layout = QVBoxLayout(self)
        self.state_label = label("Сведения платформы ещё не запрошены.")
        layout.addWidget(self.state_label)
        self.refresh_button = QPushButton("Обновить сведения платформы")
        self.refresh_button.clicked.connect(self.refresh)
        layout.addWidget(self.refresh_button)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        facts_page = QWidget()
        facts = QVBoxLayout(facts_page)
        self.qualification_label = label("Научная квалификация неизвестна.")
        facts.addWidget(self.qualification_label)
        self.capabilities_label = label()
        facts.addWidget(self.capabilities_label)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Поле", "Фактическое значение"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        facts.addWidget(self.table)
        facts.addWidget(label(
            "Пределы CPU/RAM/I/O доступны в разделе «Допуск / приоритет аннотации» → "
            "«Явные инженерные лимиты». Установка моделей, обновления, экспорт диагностики "
            "и полная проверка готовности интерфейса пока недоступны. "
            "Научные версии и сохранённые окружения автоматически не меняются."))
        tabs.addTab(facts_page, "Платформа")
        self.execution_modes = ExecutionModePanel()
        tabs.addTab(self.execution_modes, "Профили вычислений")
        self.legend = StatusLegend()
        tabs.addTab(self.legend, "Легенда статусов")
        if autoload:
            self.refresh()

    def refresh(self):
        self.request_number += 1
        self.phase, self.busy = "LOADING", True
        self.refresh_button.setEnabled(False)
        self.state_label.setText(
            "Чтение сведений платформы. " + ("Показаны последние подтверждённые сведения."
                                    if self.presentation else ""))
        self.calls.submit(self.request_number,
                          lambda: PlatformPresentation.from_payload(self.client.platform()))

    def _done(self, number, presentation):
        if number != self.request_number:
            return
        self.presentation = presentation
        self.busy = False
        self.phase = "LOADED" if presentation.supported else "UNSUPPORTED"
        self.refresh_button.setEnabled(True)
        self.state_label.setText(
            "Получены фактические сведения локального API."
            if presentation.supported else "Получены сведения с неподдерживаемыми кодами.")
        self.qualification_label.setText("Научный runtime: " + presentation.qualification_text)
        self.capabilities_label.setText("Возможности API: " + presentation.capabilities_text)
        self.table.setRowCount(len(presentation.facts))
        for row, values in enumerate(presentation.facts):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()

    def _failed(self, number, error):
        if number != self.request_number:
            return
        self.phase, self.busy = "ERROR", False
        self.refresh_button.setEnabled(True)
        self.state_label.setText(
            getattr(error, "code", "UI_PLATFORM_ERROR") + ": " +
            getattr(error, "message_ru", "Не удалось прочитать сведения платформы.") +
            (" Показаны последние подтверждённые сведения." if self.presentation else
             " Подтверждённых сведений пока нет."))
