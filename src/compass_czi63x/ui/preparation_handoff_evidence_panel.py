"""Read-only handoff gaps and local evidence links, without HTTP or dispatch."""
from dataclasses import asdict
from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from .preparation_handoff_evidence import PreparationHandoffEvidence, REQUIREMENTS


_REQUIREMENT_LABELS = {
    "physical_calibration": "Не подтверждена",
    "source_z_coordinates": "Не установлены по метаданным файла",
    "acquisition_support": "Не установлена по диапазонам осей",
    "channel_target_mapping": "Не установлено этим ответом",
    "acquisition_optical_processing_history": "Не оценены этим ответом",
    "preparation_dispatch": "Не разрешено этими метаданными",
}
_PITCH_LABELS = {
    "UNIT_VERIFIED_VALUE": "положительный шаг, единица проверена",
    "NON_POSITIVE": "шаг не положителен",
    "UNAVAILABLE": "значение недоступно",
    "DERIVATION_UNAVAILABLE": "пересчёт в микрометры недоступен",
}


def preview(value, limit=100):
    return value if len(value) <= limit else value[:limit] + "… [полностью — в записи поля]"


class PreparationHandoffEvidencePanel(QWidget):
    reference_requested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.evidence = None
        self.current = False
        self.closed = False
        self.phase = "NOT_PROVIDED"
        layout = QVBoxLayout(self)
        self.heading = QLabel("Передача в подготовку: метаданные не предоставлены.")
        self.heading.setWordWrap(True); layout.addWidget(self.heading)
        self.context_label = QLabel("Проверенный ответ и связанные исходные записи не предоставлены.")
        self.context_label.setWordWrap(True); layout.addWidget(self.context_label)
        self.pitch_label = QLabel("Шаги X/Y/Z: не предоставлены. Это не нулевые значения.")
        self.pitch_label.setWordWrap(True); layout.addWidget(self.pitch_label)
        self.requirements = QTableWidget(0, 3)
        self.requirements.setHorizontalHeaderLabels(["Что ещё требуется", "Что известно сейчас", "Какие данные нужны"])
        self.requirements.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.requirements.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.requirements.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.requirements.setWordWrap(True)
        self.requirements.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.requirements.verticalHeader().hide()
        self.requirements.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.requirements, 1)
        self.reference_button = QPushButton("Показать имеющиеся основания выбранного пункта")
        self.reference_button.clicked.connect(self._reference); layout.addWidget(self.reference_button)
        self.details = QPlainTextEdit(); self.details.setReadOnly(True); self.details.setMaximumHeight(105)
        layout.addWidget(self.details)
        self._render()

    def set_evidence(self, evidence):
        if self.closed:
            return
        if not isinstance(evidence, PreparationHandoffEvidence):
            raise TypeError("Only independently validated typed handoff evidence is accepted.")
        self.evidence = evidence
        self.current = True
        self.phase = "INCOMPLETE_METADATA_ONLY"
        self._render()

    def retire(self, reason, *, phase="HISTORICAL_METADATA", closed=False):
        self.current = False
        self.closed = self.closed or closed
        self.phase = "CLOSED" if self.closed else phase
        self._render(reason)

    def _render(self, reason=""):
        self.heading.setToolTip(reason)
        explanation = " Подробная причина — в записи ниже." if reason else ""
        if self.evidence is None:
            self.heading.setText("Передача в подготовку: метаданные не предоставлены." + explanation)
            self.requirements.setRowCount(len(REQUIREMENTS))
            for i, (_, title, _, why, action, _) in enumerate(REQUIREMENTS):
                for j, text in enumerate((title, "Не предоставлено: " + why, action)):
                    self.requirements.setItem(i, j, QTableWidgetItem(text))
            self.reference_button.setEnabled(False)
            self.details.setPlainText(reason)
        else:
            e = self.evidence
            state = ("Сохранённые метаданные" if self.current else "Исторические метаданные — для текущего выбора нужно повторное чтение")
            self.heading.setText(state + " · передача НЕПОЛНА · подготовка не запускается." + explanation)
            self.context_label.setText(e.environment_kind + " · сохранённый отчёт " + e.artifact_id
                + "\nРедакция реестра при сохранении отчёта — историческая; она не подтверждает текущее состояние. "
                + "Точная редакция — в подробностях.")
            self.context_label.setToolTip(e.captured_registry_revision + " · HISTORICAL_NOT_CURRENT_CAS")
            self.pitch_label.setText("\n".join(
                p.axis + ": " + _PITCH_LABELS.get(p.state, "Неизвестный статус: " + p.state)
                + "; исходная запись=" + preview(p.raw_literal)
                + "; шаг из метаданных, мкм=" + p.pitch_um_literal
                for p in e.pitches))
            self.pitch_label.setToolTip(canonical([asdict(p) for p in e.pitches]))
            self.requirements.setRowCount(len(e.requirements))
            for i, row in enumerate(e.requirements):
                for j, text in enumerate((row.title, _REQUIREMENT_LABELS.get(row.key, "Неизвестный статус: " + row.status) + "\n" + row.reason, row.next_step)):
                    item = QTableWidgetItem(text)
                    item.setToolTip(row.key + "=" + row.status + "\n" + row.reason + "\n" + row.next_step)
                    self.requirements.setItem(i, j, item)
            self.reference_button.setEnabled(not self.closed)
        self.requirements.resizeRowsToContents()
        if self.requirements.currentRow() < 0 and self.requirements.rowCount():
            self.requirements.selectRow(0)
        self._selected()

    def _selected(self):
        if self.evidence is None:
            return
        index = self.requirements.currentRow()
        if 0 <= index < len(self.evidence.requirements):
            row = self.evidence.requirements[index]
            self.details.setPlainText(canonical(dict(
                current=self.current, overall=self.evidence.overall, complete=False,
                evidence_key=row.key, recorded_flag=row.status, reason=row.reason,
                next_step=row.next_step, snapshot_revision=self.evidence.snapshot_revision,
                captured_registry_revision=self.evidence.captured_registry_revision,
                registry_revision_semantics="HISTORICAL_NOT_CURRENT_CAS",
                display_reason=self.heading.toolTip(),
                axis_pitch=[asdict(p) for p in self.evidence.pitches])))

    def _reference(self):
        if self.closed or self.evidence is None:
            return
        index = self.requirements.currentRow()
        if 0 <= index < len(self.evidence.requirements):
            self.reference_requested.emit(self.evidence.requirements[index].reference)
