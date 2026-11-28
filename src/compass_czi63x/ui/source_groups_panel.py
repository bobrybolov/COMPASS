"""Administrative acquisition records; O03 closure is read from the server."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)


def label(text):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    return item


class SourceGroupsPanel(QWidget):
    submitRequested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Группы исходных acquisitions — административные записи. "
            "Группа, файл и alias не добавляют biological n. "
            "Регистрация ID не подтверждает чтение CZI или идентичность bytes."))
        self.summary = label("Реестр групп не загружен.")
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "Группа", "Biological unit", "Sources", "Aliases", "Происхождение",
            "Closure policy", "Split eligibility", "Scientific qualification"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table)
        self.form = QWidget()
        form = QFormLayout(self.form)
        self.identifier = QLineEdit()
        self.unit = QComboBox()
        self.sources = QPlainTextEdit()
        self.aliases = QPlainTextEdit()
        self.provenance = QLineEdit()
        self.sources.setMaximumHeight(80)
        self.aliases.setMaximumHeight(80)
        form.addRow("ID новой группы", self.identifier)
        form.addRow("Зарегистрированная biological unit", self.unit)
        form.addRow("Source IDs, один на строку", self.sources)
        form.addRow("Alias IDs, один на строку; необязательно", self.aliases)
        form.addRow("Основание регистрации", self.provenance)
        self.submit_button = QPushButton("Зарегистрировать группу")
        self.submit_button.clicked.connect(self.submit)
        form.addRow(self.submit_button)
        layout.addWidget(self.form)
        self.validation = label("")
        layout.addWidget(self.validation)
        layout.addWidget(label(
            "O03: научное правило closure не принято. "
            "Эта форма не назначает TRAIN/CHECK, не объединяет копии автоматически "
            "и не вычисляет допустимость split. Поля policy/eligibility/qualification — ответы backend."))
        self.form.setEnabled(False)

    def set_editable(self, editable):
        self.form.setEnabled(editable)

    def set_snapshot(self, snapshot):
        data = snapshot.data
        previous = self.unit.currentData()
        self.unit.blockSignals(True)
        self.unit.clear()
        self.unit.addItem("Выберите biological unit", None)
        for identifier, unit in data["biological_units"].items():
            caption = (unit["declared_label"] + " — внешний ID неизвестен"
                       if unit.get("schema_version") == "biological-unit/2"
                       else unit["specimen_identifier"])
            self.unit.addItem(f"{caption} [{identifier}]", identifier)
        index = self.unit.findData(previous)
        self.unit.setCurrentIndex(index if index >= 0 else 0)
        self.unit.blockSignals(False)
        groups = data["source_groups"]
        self.summary.setText(
            f"Среда: {snapshot.environment_kind}; групп: {len(groups)}; "
            f"biological n зарегистрированных проектов: {data['biological_n']}.")
        self.table.setRowCount(len(groups))
        for row, group in enumerate(groups.values()):
            values = (
                group["id"], group["biological_unit_id"], "\n".join(group["source_ids"]),
                "\n".join(group["alias_ids"]), group["provenance"],
                group["closure_policy_revision"] if group["closure_policy_revision"] is not None
                else "UNKNOWN — policy не принята",
                group["split_eligibility"], group["scientific_qualification"])
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))

    def submit(self):
        if not self.form.isEnabled():
            return
        source_ids = [value.strip() for value in self.sources.toPlainText().splitlines() if value.strip()]
        alias_ids = [value.strip() for value in self.aliases.toPlainText().splitlines() if value.strip()]
        identifier, unit = self.identifier.text().strip(), self.unit.currentData()
        provenance = self.provenance.text().strip()
        if not identifier or unit is None or not source_ids or not provenance:
            self.validation.setText("Укажите ID, зарегистрированную biological unit, source IDs и основание.")
            return
        self.validation.clear()
        self.submitRequested.emit({
            "id": identifier, "biological_unit_id": unit, "source_ids": source_ids,
            "alias_ids": alias_ids, "provenance": provenance})
