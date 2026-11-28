"""S09 local method draft, never an applied route, generation or launch plan."""
from dataclasses import dataclass
import json
from PySide6.QtWidgets import QComboBox, QFormLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget
from compass_czi63x.contracts import canonical
from .platform_panel import label
from .runtime_panel import table, fill

NAMES = {
    "DENSE_ORTHOGONAL_3D_REFERENCE": "Плотный ортогональный эталон",
    "ADAPTIVE_ORTHOGONAL_3D": "Адаптивные ортогональные поля и общая 3D-динамика",
    "SLICE_2D_STITCH_ANISOTROPIC": "Послойная сшивка с учётом анизотропии",
}


@dataclass(frozen=True)
class RouteDraft:
    route_id: str
    project_id: str | None
    source_sha256: str


class RouteDraftPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.definition = None
        self.project_id = self.source_sha256 = self.draft = None
        self.busy = False
        layout = QVBoxLayout(self)
        layout.addWidget(label(
            "Черновик метода. Выбор не применяет настройки, не создаёт поколение и не запускает "
            "обработку. Нужны настоящий frozen profile/plan и квалификация; CHECK их не выбирает."))
        form = QFormLayout()
        self.method_combo = QComboBox()
        self.method_combo.currentIndexChanged.connect(self._selected)
        form.addRow("Метод сегментации — черновик", self.method_combo)
        layout.addLayout(form)
        self.state_label = label()
        layout.addWidget(self.state_label)
        self.parameters = table(["Фактическое поле", "Значение от backend"])
        layout.addWidget(self.parameters, 2)
        layout.addWidget(label("Ниже — определение источника, а не фактические параметры текущего запуска."))
        self.source_details = QPlainTextEdit()
        self.source_details.setReadOnly(True)
        layout.addWidget(self.source_details, 1)
        self.apply_button = QPushButton("Применить метод / создать поколение")
        self.apply_button.setToolTip(
            "ROUTE_ADAPTER_NOT_CONNECTED: отсутствуют подтверждённые plan/profile/model/geometry/qualification.")
        layout.addWidget(self.apply_button)
        self.clear()

    def clear(self):
        self.definition = None
        self.project_id = self.source_sha256 = self.draft = None
        self.method_combo.blockSignals(True)
        self.method_combo.clear()
        self.method_combo.addItem("Метод не выбран", None)
        self.method_combo.blockSignals(False)
        self.parameters.setRowCount(0)
        self.source_details.clear()
        self.state_label.setText("Источник метода не подтверждён [NOT_PROVIDED].")
        self._controls()

    def bind(self, method, project_id):
        keep = self.draft if (self.project_id == project_id
                              and self.source_sha256 == method.route_sha256) else None
        self.definition = json.loads(method.route_document)
        self.project_id, self.source_sha256 = project_id, method.route_sha256
        self.method_combo.blockSignals(True)
        self.method_combo.clear()
        self.method_combo.addItem("Метод не выбран", None)
        for route in self.definition["routes"]:
            self.method_combo.addItem(NAMES[route], route)
        index = self.method_combo.findData(keep.route_id) if keep is not None else 0
        self.method_combo.setCurrentIndex(index if index >= 0 else 0)
        self.method_combo.blockSignals(False)
        self._selected()

    def set_busy(self, busy):
        self.busy = bool(busy)
        self._controls()

    def _controls(self):
        self.method_combo.setEnabled(self.definition is not None and not self.busy)
        self.apply_button.setEnabled(False)

    def _selected(self, *_):
        route = self.method_combo.currentData()
        self.draft = RouteDraft(route, self.project_id, self.source_sha256) if route is not None else None
        if self.definition is None:
            self._controls()
            return
        fields = ["route_profile_sha256", "route_plan_sha256", "prediction_grid_sha256",
                  "model_sha256", "qualification_status", "sy (µm)", "sx (µm)", "dz (µm)",
                  "Ay", "Ax", "logit_basis"]
        source = {"selection_required": self.definition["selection"]["required"],
                  "qualification": self.definition["qualification"]["status"]}
        if route == "ADAPTIVE_ORTHOGONAL_3D":
            fields += ["D_y (µm)", "D_x (µm)", "k", "r_ZX", "r_ZY",
                       "sampled_indices_ZX", "sampled_indices_ZY"]
            source["adaptive_definition"] = self.definition["adaptive"]
        elif route == "SLICE_2D_STITCH_ANISOTROPIC":
            fields += list(self.definition["stitch"]["frozen_parameters"])
            source["stitch_definition"] = self.definition["stitch"]
        elif route is not None:
            source["geometry"] = self.definition["geometry"]
            source["invariants"] = self.definition["invariants"]
        fill(self.parameters, [(field, "Не предоставлено [NOT_PROVIDED]") for field in fields])
        self.source_details.setPlainText(canonical(source))
        if route is None:
            state = "Метод не выбран; запланированный preferred route не выбран автоматически."
        elif route == "SLICE_2D_STITCH_ANISOTROPIC":
            state = "Черновик сшивки; параметры и квалификация не зарегистрированы [BLOCKED_STITCH_PROFILE]."
        else:
            state = "Метод выбран только в черновике; actual profile/plan/qualification NOT_PROVIDED."
        self.state_label.setText(
            state + " Новое поколение не создано. Нормализация: BLOCKED_NORMALIZATION_PROFILE; O06/O15 не закрыты.")
        self._controls()
