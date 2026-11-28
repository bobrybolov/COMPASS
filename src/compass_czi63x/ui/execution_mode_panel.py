"""Read-only execution-mode preview in S15; no tunnel/server/job is started."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .execution_modes import MODE_IDS, execution_mode_view


def _label(text=""):
    result = QLabel(text)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return result


class ExecutionModePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(_label(
            "Профили вычислений — просмотр возможностей. Выбор ниже меняет описание; "
            "действующий клиент, проект и задания остаются прежними."))
        self.active_label = _label(
            "Текущее место вычислений: не сообщено. Локальный адрес подключения сам по себе "
            "не подтверждает личность или расположение сервера.")
        layout.addWidget(self.active_label)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Профиль вычислений для просмотра")
        for identifier in MODE_IDS:
            self.mode.addItem(execution_mode_view(identifier).title_ru, identifier)
        layout.addWidget(self.mode)
        self.topology_label = _label()
        self.availability_label = _label()
        self.qualification_label = _label()
        self.reason_label = _label()
        for item in (self.topology_label, self.availability_label,
                     self.qualification_label, self.reason_label):
            layout.addWidget(item)
        self.identity_table = QTableWidget(0, 2)
        self.identity_table.setHorizontalHeaderLabels(["Сведения сервера", "Подтверждённое значение"])
        self.identity_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.identity_table)
        self.connect_button = QPushButton("Проверить соединение")
        self.apply_button = QPushButton("Применить профиль")
        layout.addWidget(self.connect_button)
        layout.addWidget(self.apply_button)
        layout.addWidget(_label(
            "Соединение и observed job state — разные сведения. Потеря связи оставляет исход "
            "задания неизвестным до сверки исходной команды и попытки; повторный запуск "
            "не разрешается. Передача данных и кэш не подтверждают научную квалификацию. "
            "CPU reference, frozen route/profile/plan, CHECK firewall и O06/O15/T34 сохранены."))
        self.mode.currentIndexChanged.connect(self._show_mode)
        self._show_mode()

    def _show_mode(self, *_):
        self.view = execution_mode_view(self.mode.currentData())
        self.topology_label.setText(self.view.topology_ru)
        self.availability_label.setText(self.view.availability_ru)
        self.qualification_label.setText(self.view.qualification_ru)
        self.reason_label.setText(self.view.reason_ru)
        self.connect_button.setEnabled(self.view.connect_enabled)
        self.apply_button.setEnabled(self.view.apply_enabled)
        self.connect_button.setToolTip(self.view.reason_ru)
        self.apply_button.setToolTip(self.view.reason_ru)
        names = ("Идентификатор сервера", "Сервис / загрузка сервера", "Рабочая область / проект",
                 "Совместимость / сборка / источники", "Ключ сервера SSH", "GPU / видеопамять / драйвер",
                 "Окружение / профиль вычислений", "Доказательства квалификации")
        self.identity_table.setVisible(self.view.mode_id == "REMOTE_SERVER_GPU")
        self.identity_table.setRowCount(len(names))
        for row, name in enumerate(names):
            self.identity_table.setItem(row, 0, QTableWidgetItem(name))
            self.identity_table.setItem(row, 1, QTableWidgetItem("Не предоставлено / не проверено"))
        self.identity_table.resizeColumnsToContents()
