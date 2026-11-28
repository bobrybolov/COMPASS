"""S15 explicit read-only refresh; no install, resource mutation or event cursor."""
from dataclasses import dataclass

from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QPushButton, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from .async_calls import AsyncCalls
from .foundation_client import ClientError
from .platform_panel import label
from .runtime_presentation import RuntimeCatalogView, ResourceObservationView


def table(headers):
    result = QTableWidget(0, len(headers))
    result.setHorizontalHeaderLabels(headers)
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    result.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    result.setWordWrap(True)
    result.horizontalHeader().setStretchLastSection(True)
    return result


def fill(widget, rows):
    widget.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            widget.setItem(row, column, QTableWidgetItem(str(value)))
    widget.resizeColumnsToContents()
    widget.resizeRowsToContents()


@dataclass(frozen=True)
class RuntimeRead:
    catalog: object
    resources: object


class RuntimePanel(QWidget):
    def __init__(self, client, *, expected_fingerprint, autoload=False, parent=None):
        super().__init__(parent)
        self.client, self.expected_fingerprint = client, expected_fingerprint
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.request_number, self.busy = 0, False
        self.phase = self.catalog_phase = self.resources_phase = "NOT_LOADED"
        self.catalog = self.resources = None
        layout = QVBoxLayout(self)
        self.state_label = label("Каталог окружений и ресурсы ещё не запрошены.")
        layout.addWidget(self.state_label)
        self.refresh_button = QPushButton("Обновить каталог и наблюдение ресурсов")
        self.refresh_button.clicked.connect(self.refresh)
        layout.addWidget(self.refresh_button)
        layout.addWidget(label(
            "Установка и import receipts — исторические. Текущая доступность не перепроверена; "
            "научный runtime и worker dispatch не квалифицированы. Наблюдение ОС не разрешает запуск."))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        profiles_page = QWidget()
        profiles = QVBoxLayout(profiles_page)
        self.catalog_label = label()
        profiles.addWidget(self.catalog_label)
        self.source_binding_label = label("Source/evidence binding ещё не прочитан.")
        profiles.addWidget(self.source_binding_label)
        self.profile_table = table(["Profile ID", "Роль", "Python", "Установка — receipt",
                                    "Импорт — receipt", "Текущая доступность"])
        self.profile_table.itemSelectionChanged.connect(self._select_profile)
        profiles.addWidget(self.profile_table, 2)
        self.profile_details = table(["Поле", "Evidence выбранного профиля"])
        self.profile_details.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        profiles.addWidget(self.profile_details, 3)
        self.unqualified_label = label()
        profiles.addWidget(self.unqualified_label)
        profiles.addWidget(label(
            "NOT_INSTALLED означает отсутствие receipt установки в каталоге, а не проверку live файлов. "
            "PASS_AT_RECEIPT ограничен указанным job/scope; NOT_REVALIDATED не означает готовность."))
        self.tabs.addTab(profiles_page, "Окружения и receipts")
        resources_page = QWidget()
        resources = QVBoxLayout(resources_page)
        self.resources_label = label()
        resources.addWidget(self.resources_label)
        self.resource_table = table(["Поле наблюдения", "Фактическое значение или причина"])
        self.resource_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        resources.addWidget(self.resource_table)
        resources.addWidget(label(
            "0 — известное числовое наблюдение; null — недоступное значение с причиной. "
            "Пустой список device nodes не квалифицирует GPU. DRI/NVIDIA nodes не подтверждают CUDA/VRAM. "
            "Monotonic относится только к process/boot; научная ETA и capacity не измерены (O16). "
            "Legacy observation/1 не выполняет admission; отдельный ledger/priority находится в другой вкладке. "
            "Установка/выбор профиля и scientific dispatch этим диагностическим sample не разрешены."))
        self.tabs.addTab(resources_page, "CPU / RAM / disk / devices")
        if autoload:
            self.refresh()

    def refresh(self):
        self.request_number += 1
        self.busy, self.phase = True, "LOADING"
        self.refresh_button.setEnabled(False)
        self.state_label.setText("Чтение двух независимых разделов; новые данные ещё не подтверждены.")
        self.calls.submit(self.request_number, self._read)

    def _read(self):
        try:
            catalog = RuntimeCatalogView.from_snapshot(
                self.client.snapshot("/v1/platform/environments", force=True),
                self.expected_fingerprint)
        except Exception as error:
            catalog = error
        try:
            registry = self.client.snapshot("/v1/registry")
            if registry.resource_id != "registry" or registry.state != "READY" or registry.blockers:
                raise ClientError("UI_INVALID_RESPONSE", "Не подтверждён namespace реестра.")
            resources = ResourceObservationView.from_snapshot(
                self.client.snapshot("/v1/platform/resources", force=True), registry.environment_kind)
        except Exception as error:
            resources = error
        return RuntimeRead(catalog, resources)

    def _done(self, number, result):
        if number != self.request_number:
            return
        self.busy = False
        self.refresh_button.setEnabled(True)
        if isinstance(result.catalog, RuntimeCatalogView):
            previous_id = self._selected_id()
            self.catalog = result.catalog
            self.catalog_phase = "LOADED"
            self.catalog_label.setText(
                "DOCUMENT_ONLY; каталог revision " + self.catalog.revision +
                "; scientific_runtime_qualification=NOT_QUALIFIED; worker_dispatch=NOT_QUALIFIED")
            self.source_binding_label.setText(self.catalog.source_warning)
            self.profile_table.blockSignals(True)
            fill(self.profile_table, [p.summary for p in self.catalog.profiles])
            self.profile_table.clearSelection()
            self.profile_table.blockSignals(False)
            self.profile_details.setRowCount(0)
            if self.catalog.profiles:
                row = next((i for i, p in enumerate(self.catalog.profiles)
                            if p.profile_id == previous_id), 0)
                self.profile_table.selectRow(row)
            self.unqualified_label.setText("Неквалифицированные роли: " +
                ("; ".join(self.catalog.unqualified_roles) or "0 записей; это не полная квалификация"))
        else:
            self.catalog = None
            self.catalog_phase = self._error_phase(result.catalog)
            self.catalog_label.setText(self._error_text(result.catalog))
            self.source_binding_label.setText(
                "Текущая привязка источников и исторического evidence не подтверждена.")
            self.profile_table.setRowCount(0)
            self.profile_details.setRowCount(0)
            self.unqualified_label.clear()
        if isinstance(result.resources, ResourceObservationView):
            self.resources = result.resources
            self.resources_phase = "LOADED"
            self.resources_label.setText(
                "Получено наблюдение ОС; namespace=" + self.resources.environment_kind +
                "; revision=" + self.resources.revision + ". Это один sample, без auto-poll.")
            fill(self.resource_table, self.resources.rows)
        else:
            self.resources = None
            self.resources_phase = self._error_phase(result.resources)
            self.resources_label.setText(self._error_text(result.resources))
            self.resource_table.setRowCount(0)
        phases = {self.catalog_phase, self.resources_phase}
        self.phase = ("LOADED" if phases == {"LOADED"} else
                      "PARTIAL" if "LOADED" in phases else
                      "UNSUPPORTED" if phases == {"UNSUPPORTED"} else "ERROR")
        self.state_label.setText(
            f"Каталог: {self.catalog_phase}; ресурсы: {self.resources_phase}. "
            "Каждый раздел подтверждается отдельно. Научная квалификация и admission не предоставлены.")

    def _selected_id(self):
        row = self.profile_table.currentRow()
        item = self.profile_table.item(row, 0) if row >= 0 else None
        return item.text() if item else None

    def _select_profile(self):
        identifier = self._selected_id()
        selected = next((p for p in self.catalog.profiles if p.profile_id == identifier), None) if self.catalog else None
        fill(self.profile_details, selected.details if selected else ())

    @staticmethod
    def _error_phase(error):
        return "UNSUPPORTED" if getattr(error, "code", None) == "UI_UNSUPPORTED_SCHEMA" else "ERROR"

    @staticmethod
    def _error_text(error):
        return (getattr(error, "code", "UI_RUNTIME_ERROR") + ": " +
                getattr(error, "message_ru", "Раздел не прочитан.") +
                " Текущие значения раздела не подтверждены; они не равны нулю.")

    def _failed(self, number, error):
        self._done(number, RuntimeRead(error, error))
