"""T05 S15 provenance component. Reads metadata only; no paths or binary access."""
from PySide6.QtWidgets import (
    QAbstractItemView, QPlainTextEdit, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)
from .artifact_presentation import ArtifactPresentation
from .foundation_client import ClientError
from .platform_panel import label


class ArtifactDetail(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.presentation = None
        self.phase = "NOT_LOADED"
        layout = QVBoxLayout(self)
        self.state_label = label("Дескриптор артефакта не загружен.")
        layout.addWidget(self.state_label)
        self.environment_label = label()
        layout.addWidget(self.environment_label)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.summary = self._table(["Поле", "Metadata"], "Версия и происхождение")
        self.grids = self._table([
            "Grid", "Связь", "World frame", "Named shape", "Sampling", "Center origin ZYX, µm",
            "Pitch ZYX, µm", "Acquired source-Z", "Z centers, µm", "Geometry qualified",
        ], "Grids")
        self.domains = self._table([
            "Domain", "Grid", "Kind", "Index bounds ZYX [lo, hi)", "Physical edges ZYX, µm",
            "Acquired source-Z", "Observed only", "Valid support ref", "Frozen refs", "Qualified",
        ], "Domains")
        self.transforms = self._table([
            "Transform", "Source grid", "Target grid", "Kind", "Implementation",
            "Parameter SHA256", "Vector component basis", "Coordinate convention",
        ], "Transforms")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.tabs.addTab(self.details, "Полный контракт")
        layout.addWidget(label(
            "Это metadata, полученные от контроллера. UI не проверяет bytes, payload hashes или "
            "DB commit самостоятельно. STAGING/QUARANTINED не являются готовым результатом. "
            "COMMITTED и binary permission не означают научную квалификацию."))
        layout.addWidget(label(
            "Center origin и pitch подписаны в ZYX независимо от порядка named axes. "
            "Нерегулярному acquired Z не назначается средний pitch. Related grids, domains и "
            "transforms сохраняют собственные идентичности. Чтение pixels/masks здесь отсутствует."))

    def _table(self, headers, title):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(table, title)
        return table

    def clear_context(self):
        self.presentation = None
        self.phase = "NOT_LOADED"
        self.state_label.setText("Дескриптор для нового контекста ещё не загружен.")
        self.environment_label.clear()
        for table in (self.summary, self.grids, self.domains, self.transforms):
            table.setRowCount(0)
        self.details.clear()

    def set_descriptor(self, payload, *, expected_artifact_id, expected_environment):
        try:
            presentation = ArtifactPresentation.from_payload(
                payload, expected_artifact_id=expected_artifact_id,
                expected_environment=expected_environment)
        except ClientError as error:
            self.phase = "ERROR"
            self.state_label.setText(error.code + ": " + error.message_ru)
            raise
        self.presentation = presentation
        data = presentation.descriptor.to_dict()
        self.phase = data["artifact"]["commit_state"]
        self.state_label.setText("Metadata дескриптора проверены по shared contract. Payload не открыт.")
        environment = data["artifact"]["environment_kind"]
        self.environment_label.setText(
            "SYNTHETIC — тестовый дескриптор; научный расчёт не выполнялся."
            if environment == "SYNTHETIC" else "Среда metadata: " + environment)
        for table, rows in (
            (self.summary, presentation.summary), (self.grids, presentation.grids),
            (self.domains, presentation.domains), (self.transforms, presentation.transforms),
        ):
            table.setRowCount(len(rows))
            for row, values in enumerate(rows):
                for column, value in enumerate(values):
                    table.setItem(row, column, QTableWidgetItem(value))
            table.resizeColumnsToContents()
        from compass_czi63x.contracts import canonical
        self.details.setPlainText(canonical(data))
