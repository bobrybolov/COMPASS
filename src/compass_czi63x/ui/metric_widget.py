"""Small read-only Qt consumer of the shared MetricValue presentation."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from compass_czi63x.contracts import MetricValue
from .metrics import MetricPresentation


class MetricValueWidget(QWidget):
    """Displays an authoritative value; never supplies a run/fix/delete action."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("metricValueWidget")
        self.presentation = None
        layout = QVBoxLayout(self)
        self.environment_label = self._label()
        self.environment_label.setObjectName("metricEnvironment")
        layout.addWidget(self.environment_label)
        form = QFormLayout()
        self.labels = {}
        for key, caption in [
            ("value_text", "Значение"), ("availability_text", "Доступность"),
            ("reason_text", "Причина"), ("unit_text", "Единицы"),
            ("denominator_text", "Знаменатель"), ("coverage_text", "Покрытие"),
            ("qualification_text", "Квалификация"), ("lineage_text", "Происхождение"),
            ("evidence_text", "Свидетельства"),
        ]:
            label = self._label()
            label.setObjectName("metric_" + key)
            self.labels[key] = label
            form.addRow(caption, label)
        layout.addLayout(form)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setObjectName("metricContractDetails")
        layout.addWidget(self.details)
        self.set_loading()

    @staticmethod
    def _label():
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    def set_loading(self):
        self.presentation = None
        self.environment_label.setText("Метрика не загружена")
        for label in self.labels.values():
            label.clear()
        self.labels["value_text"].setText("Загрузка метрики…")
        self.details.clear()

    def set_metric(self, metric: MetricValue):
        self._apply(MetricPresentation.from_metric(metric))

    def set_payload(self, payload):
        self._apply(MetricPresentation.from_payload(payload))

    def _apply(self, presentation):
        self.presentation = presentation
        self.environment_label.setText(presentation.environment_text)
        for key, label in self.labels.items():
            label.setText(getattr(presentation, key))
        self.details.setPlainText(presentation.details_json)
