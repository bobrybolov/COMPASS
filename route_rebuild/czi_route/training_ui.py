"""Read-only orthogonal section browser and TRAIN dataset preparation page."""
from __future__ import annotations

from .ui_text import ui, diagnostic

from pathlib import Path
import numpy as np

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSplitter, QHeaderView, QGraphicsView
from .qt_text import text_value, QWidget, QLabel, QPushButton, QComboBox, QSpinBox, QCheckBox, QPlainTextEdit, QTableWidget, QTableWidgetItem, QFileDialog

from .canvas import AnnotationCanvas
from .core import RouteError, file_hash
from .datasets import load_reference, export_pair, training_coverage, train_role, inside, reference_status
from .sections import ORIENTATIONS, tile_boxes


class SectionView(AnnotationCanvas):
    """Same overlay appearance; all annotation signals/gestures are disabled."""
    def __init__(self):
        super().__init__()
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setFocusPolicy(Qt.NoFocus)
        self._flow_items = []

    def mousePressEvent(self, event):
        QGraphicsView.mousePressEvent(self, event)

    def mouseMoveEvent(self, event):
        QGraphicsView.mouseMoveEvent(self, event)

    def mouseReleaseEvent(self, event):
        QGraphicsView.mouseReleaseEvent(self, event)

    def keyPressEvent(self, event):
        QGraphicsView.keyPressEvent(self, event)

    def display(self, section, show_global):
        self.show_flows(None)
        self.setSceneRect(0, 0, section.image.shape[1], section.image.shape[0])
        self.show_plane(section.image, section.global_labels if show_global else section.labels,
                        section.support, show_masks=True, show_ids=True)
        self.fit_image()

    def show_flows(self, flow):
        for item in self._flow_items:
            self._scene.removeItem(item)
        self._flow_items = []
        if flow is None:
            return
        pen = QPen(QColor("#5cffff"), 0.8)
        for y in range(4, flow.shape[1], 12):
            for x in range(4, flow.shape[2], 12):
                dy, dx = flow[:, y, x]
                if dy*dy + dx*dx < .01:
                    continue
                end_x, end_y = x+6*float(dx), y+6*float(dy)
                for a,b,c,d in [(x,y,end_x,end_y),
                                (end_x,end_y,end_x-2*dx+dy,end_y-2*dy-dx),
                                (end_x,end_y,end_x-2*dx-dy,end_y-2*dy+dx)]:
                    item = self._scene.addLine(float(a),float(b),float(c),float(d),pen)
                    item.setZValue(6)
                    self._flow_items.append(item)

    def clear_plane(self):
        self.show_flows(None)
        super().clear_plane()


class TrainingPage(QWidget):
    exportRequested = Signal(object)
    flowRequested = Signal(object)
    message = Signal(str)
    failed = Signal(object)

    def __init__(self, target_names):
        super().__init__()
        self.project = None
        self.context = self.current_section = None
        self.flow_data = self.flow_receipt = self.flow_selection = None
        self.target_names = target_names
        layout = QVBoxLayout(self)
        self.scope = QLabel(ui("Сначала сохраните проверенную разметку TRAIN. CHECK не используется для обучения."))
        self.scope.setWordWrap(True)
        layout.addWidget(self.scope)
        line = QHBoxLayout()
        self.references = QComboBox()
        self.references.setMinimumContentsLength(35)
        line.addWidget(self.references, 1)
        self.refresh_button = QPushButton(ui("Обновить список"))
        self.refresh_button.clicked.connect(lambda: self.set_project(self.project))
        line.addWidget(self.refresh_button)
        self.dataset_button = QPushButton(ui("Сохранить набор сечений"))
        self.dataset_button.clicked.connect(lambda: self._guard(self.request_export))
        line.addWidget(self.dataset_button)
        self.readiness_button = QPushButton(ui("Готовность дообучения"))
        self.readiness_button.clicked.connect(self.show_readiness)
        line.addWidget(self.readiness_button)
        layout.addLayout(line)
        self.coverage = QTableWidget(0, 3)
        self.coverage.setHorizontalHeaderLabels([ui("TRAIN сцена"), ui("Целевой канал"), ui("Сохранённая разметка")])
        self.coverage.setEditTriggers(QTableWidget.NoEditTriggers)
        self.coverage.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.coverage.horizontalHeader().setStretchLastSection(True)
        self.coverage.setMaximumHeight(160)
        layout.addWidget(self.coverage)
        controls = QHBoxLayout()
        self.orientation = QComboBox()
        self.orientation.addItems(ORIENTATIONS)
        controls.addWidget(QLabel(ui("Ориентация")))
        controls.addWidget(self.orientation)
        self.previous = QPushButton("←")
        self.previous.clicked.connect(lambda: self.index.setValue(self.index.value()-1))
        controls.addWidget(self.previous)
        self.index = QSpinBox()
        self.index.setMinimum(1)
        self.index.setMaximum(1)
        controls.addWidget(self.index)
        self.next = QPushButton("→")
        self.next.clicked.connect(lambda: self.index.setValue(self.index.value()+1))
        controls.addWidget(self.next)
        self.tile = QComboBox()
        controls.addWidget(self.tile)
        self.global_ids = QCheckBox("3D ID")
        self.global_ids.setChecked(True)
        controls.addWidget(self.global_ids)
        self.flow_button = QPushButton(ui("Рассчитать 2D-потоки"))
        self.flow_button.clicked.connect(lambda: self._guard(self.request_flows))
        controls.addWidget(self.flow_button)
        self.flow_visible = QCheckBox(ui("Потоки"))
        self.flow_visible.setChecked(True)
        controls.addWidget(self.flow_visible)
        self.pair_button = QPushButton(ui("Экспорт TIFF сечения…"))
        self.pair_button.clicked.connect(lambda: self._guard(self.save_pair))
        controls.addWidget(self.pair_button)
        controls.addStretch()
        layout.addLayout(controls)
        split = QSplitter()
        self.view = SectionView()
        split.addWidget(self.view)
        panel = QWidget()
        side = QVBoxLayout(panel)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        side.addWidget(self.detail)
        self.mapping = QTableWidget(0, 3)
        self.mapping.setHorizontalHeaderLabels(["2D ID", "3D ID", ui("Пикселей")])
        self.mapping.setEditTriggers(QTableWidget.NoEditTriggers)
        self.mapping.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        side.addWidget(self.mapping)
        split.addWidget(panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)
        self.saved = QLabel(ui("Набор ещё не сохранён"))
        self.saved.setWordWrap(True)
        layout.addWidget(self.saved)
        self.references.currentIndexChanged.connect(lambda: self._guard(self.load_selected))
        self.orientation.currentIndexChanged.connect(self.change_orientation)
        self.index.valueChanged.connect(self.change_section)
        self.tile.currentIndexChanged.connect(self.render)
        self.global_ids.toggled.connect(self.render)
        self.flow_visible.toggled.connect(self.render)
        self._enable(False)

    def _guard(self, function):
        try:
            function()
        except Exception as error:
            self.detail.setPlainText(getattr(error, "code", "ERROR") + "\n" + diagnostic(error))
            self.saved.setText(ui("Текущие входы не готовы. Ранее сохранённые результаты остаются в истории."))
            self.failed.emit(error)

    def _enable(self, active):
        for control in (self.orientation, self.previous, self.index, self.next, self.tile,
                        self.global_ids, self.dataset_button, self.pair_button, self.flow_button, self.flow_visible):
            control.setEnabled(active)

    def set_project(self, project):
        changed = project is not self.project
        self.project = project
        if changed or project is None:
            self.context = self.current_section = None
            self.flow_data = self.flow_receipt = self.flow_selection = None
            self.view.clear_plane()
            self.detail.clear()
            self.mapping.setRowCount(0)
            self.saved.setText(ui("Набор ещё не сохранён"))
        selected = self.references.currentData()
        references = [] if project is None else [r for r in project.list("reference")
                                                 if train_role(r.get("lineage", {}).get("role"))]
        references.sort(key=lambda r: (r.get("lineage", {}).get("scene_key", ""), r.get("lineage", {}).get("target", ""), r.get("at", "")))
        self.references.blockSignals(True)
        self.references.clear()
        current_ids = []
        for ref in references:
            task = project.get("annotation_task", ref.get("task_id", "")) or {}
            status = reference_status(project,ref)
            current = status['usable']
            if current:
                current_ids.append(ref["id"])
            prefix = ui("УСТАРЕЛО · ") if not current else ui("ТЕСТ · ") if ref.get("validation_scope") == "ENGINEERING_GUI_TEST" else "GT · "
            self.references.addItem(prefix + task.get("name", ref["id"][:12]) + " · " + ref["id"][:8], ref["id"])
            self.references.setItemData(self.references.count()-1,status['message'],Qt.ToolTipRole)
        if selected not in current_ids and current_ids:
            previous = next((r for r in references if r["id"] == selected), {})
            same_task = [r["id"] for r in references if r["id"] in current_ids and r.get("task_id") == previous.get("task_id")]
            selected = same_task[-1] if same_task else current_ids[0]
        index = self.references.findData(selected)
        if index >= 0:
            self.references.setCurrentIndex(index)
        self.references.blockSignals(False)
        self._enable(False)
        if project is None:
            self.coverage.setRowCount(0)
            self.scope.setText(ui("Создайте или откройте проект. Сечения строятся только из frozen TRAIN."))
            return
        coverage = training_coverage(project)
        scenes = {s["id"]: s["file_name"] + " · " + s["name"] for s in project.list("scene")}
        states = {"TRAIN_SOURCE_SHA_INVALID": ui("Неполные метаданные") + " · CZI SHA-256",
                  "MISSING_FROZEN_REFERENCE": ui("Нужна законченная GT"),
                  "ENGINEERING_REFERENCE_ONLY": ui("Инженерная проверка, не научная GT"),
                  "FROZEN_REFERENCE_AVAILABLE": ui("Есть сохранённая GT")}
        self.coverage.setRowCount(len(coverage["rows"]))
        for i, row in enumerate(coverage["rows"]):
            for j, value in enumerate((scenes.get(row["scene_key"], row["scene_key"]), self.target_names[row["target"]], states[row["state"]])):
                self.coverage.setItem(i, j, QTableWidgetItem(value))
        self.scope.setText(ui("Сохранённая 3D-разметка → все YX / ZX / ZY → плитки 256×256. Только TRAIN; CHECK закрыт. "
                           "W остаётся в исходных рабочих единицах. Полный профиль O06 ещё не зафиксирован."))
        self._guard(self.load_selected)

    def load_selected(self):
        self.context = self.current_section = None
        self.flow_data = self.flow_receipt = self.flow_selection = None
        self.view.clear_plane()
        self.mapping.setRowCount(0)
        self._enable(False)
        if self.project is None or not self.references.currentData():
            self.detail.setPlainText(ui("Пока нет законченной сохранённой разметки TRAIN.\n"
                                     "Тестовая разметка доступна только для инженерного просмотра и экспорта."))
            return
        self.context = load_reference(self.project, self.references.currentData())
        self._enable(True)
        datasets = [d for d in self.project.list("section_dataset") if d["reference_id"] == self.context.reference["id"]]
        if datasets:
            d = datasets[-1]
            self.saved.setText(ui('Сохранён набор {0} · {1} сечений · ', (d['id'][:12]), (d['section_count']))
                               + (ui("инженерный, не для обучения") if d["engineering_only"] else ui("геометрия готова; нормализация не задана")))
        else:
            self.saved.setText(ui("Набор ещё не сохранён для этой версии GT"))
        self.change_orientation()

    def change_orientation(self):
        if self.context is None:
            return
        self.index.blockSignals(True)
        self.index.setRange(1, self.context.geometry.count(self.orientation.currentText()))
        self.index.setValue(1)
        self.index.blockSignals(False)
        self.change_section()

    def change_section(self):
        if self.context is None:
            return
        self.tile.blockSignals(True)
        self.tile.clear()
        self.tile.addItem(ui("Всё сечение"), None)
        boxes = tile_boxes(self.context.geometry.section_shape(self.orientation.currentText()))
        for i, (y0, x0, y1, x1) in enumerate(boxes):
            self.tile.addItem(ui('Плитка {0} · ({1},{2})', (i + 1), (y0), (x0)), i)
        self.tile.blockSignals(False)
        self.render()

    def render(self, *_):
        if self.context is None:
            return
        try:
            section = self.context.section(self.orientation.currentText(), self.index.value()-1, self.tile.currentData())
            self.current_section = section
            self.view.display(section, self.global_ids.isChecked())
            flow = self.flow_for_current()
            if self.flow_visible.isChecked():
                self.view.show_flows(flow)
            meta = section.metadata
            g = self.context.geometry
            spacing = meta["spacing_rc_um"]
            geometry_text = (ui('Приобретённый Z: {0}', (meta['source_z'] + 1)) if meta["source_z"] is not None else
                             ui('Virtual Z: {0}; acquired Z: {1}\nЭто представление GT, не новые наблюдения', (g.virtual_depth), (g.shape[0])))
            self.detail.setPlainText(ui('{0} · сечение {1}/{2}\nРазмер: {3} × {4}\nШаг строк/столбцов: {5:.6g} / {6:.6g} мкм\n{7}\nНеизвестных пикселей: {8}\nСлужебное поле плитки: {9} пикселей\n2D-компонент: {10} · связь с 3D ID сохранена\n\n',
                                         (meta['orientation']), (meta['index'] + 1), (g.count(meta['orientation'])), (section.image.shape[0]), (section.image.shape[1]), (spacing[0]), (spacing[1]), (geometry_text), (meta['unknown_pixels']), (meta.get('artificial_padding_pixels', 0)), (len(section.mapping)))
                + (ui("ИНЖЕНЕРНЫЙ НАБОР · НЕ GT ДЛЯ ОБУЧЕНИЯ\n") if self.context.engineering else ui("Сохранённая человеческая GT\n"))
                + ui("Контраст W меняется только для просмотра.\n"
                  "Модельная нормализация O06 не задана.\n")
                + (ui("Свежие GT-потоки рассчитаны на полном сечении до вырезания плиток. Масштаб цели 1; множитель flow-loss 5.")
                   if flow is not None else ui("Потоки ещё не рассчитаны для этого сечения. Они строятся из corrected GT до вырезания плиток.")))
            self.mapping.setRowCount(len(section.mapping))
            for i, row in enumerate(section.mapping):
                for j, key in enumerate(("local_id", "global_id", "pixels")):
                    self.mapping.setItem(i, j, QTableWidgetItem(text_value(row[key])))
        except Exception as error:
            self.failed.emit(error)

    def request_export(self):
        if self.context is None:
            raise RouteError("FROZEN_REFERENCE_REQUIRED", ui("Выберите законченную разметку TRAIN."))
        self.exportRequested.emit(self.context.reference["id"])

    def request_flows(self):
        if self.context is None:
            return
        self.flowRequested.emit({"reference_id": self.context.reference["id"],
                                "orientation": self.orientation.currentText(), "index": self.index.value()-1})

    def accept_flows(self, receipt, selection):
        path = Path(receipt["artifact_path"])
        if file_hash(path) != receipt["sha256"]:
            raise RouteError("FLOW_CACHE_CHANGED", ui("Изменился файл целевых потоков."))
        with np.load(path, allow_pickle=False) as data:
            flows = data["flow_rc"]
        if (flows.shape != (2, *self.context.geometry.section_shape(selection["orientation"]))
                or not np.isfinite(flows).all()):
            raise RouteError("FLOW_TARGET_OUTPUT", ui("Потоки не соответствуют полному сечению."))
        self.flow_data, self.flow_receipt, self.flow_selection = flows, receipt, selection
        self.render()
        self.saved.setText(ui("GT-потоки полного сечения: ") + receipt["id"][:12]
                           + (ui(" · проверенный кэш") if receipt["cache_reused"] else ui(" · рассчитаны заново")))

    def flow_for_current(self):
        current = {"reference_id": self.context.reference["id"], "orientation": self.orientation.currentText(),
                   "index": self.index.value()-1} if self.context else None
        if current != self.flow_selection or self.flow_data is None:
            return None
        if self.tile.currentData() is None:
            return self.flow_data
        y0,x0,y1,x1 = tile_boxes(self.context.geometry.section_shape(current["orientation"]))[self.tile.currentData()]
        flow = np.zeros((2,256,256),np.float32)
        flow[:,:y1-y0,:x1-x0] = self.flow_data[:,y0:y1,x0:x1]
        return flow

    def accept_export(self, manifest):
        self.saved.setText(ui('Сохранён набор {0} · {1} сечений · ', (manifest['id'][:12]), (manifest['section_count']))
                           + (ui("инженерный, не для обучения") if manifest["engineering_only"] else ui("геометрия готова; нормализация не задана")))

    def save_pair(self):
        if self.context is None or self.current_section is None:
            return
        parent = QFileDialog.getExistingDirectory(self, ui("Папка для отдельного TIFF сечения"))
        if not parent:
            return
        # Refresh all source gates before exporting cached view content.
        fresh = load_reference(self.project, self.context.reference["id"])
        section = fresh.section(self.orientation.currentText(), self.index.value()-1, self.tile.currentData())
        suffix = "" if self.tile.currentData() is None else f"-tile{self.tile.currentData()+1}"
        name = f"section-{fresh.reference['id'][:12]}-{self.orientation.currentText()}-{self.index.value():04d}{suffix}"
        flow = self.flow_for_current()
        if flow is not None:
            name += "-flows-" + self.flow_receipt["id"][:8]
        destination = Path(parent) / name
        export_pair(section, destination, engineering_only=fresh.engineering,
                    flow=flow, flow_receipt=self.flow_receipt if flow is not None else None)
        self.saved.setText(ui("Сечение и карта ID сохранены: ") + str(destination))
        self.message.emit(ui("Парные TIFF, поддержка и связь 2D/3D ID сохранены"))

    def show_readiness(self):
        if self.project is None:
            return
        value = training_coverage(self.project)
        invalid = [r for r in value["rows"] if r["state"] == "TRAIN_SOURCE_SHA_INVALID"]
        if invalid:
            scenes = list(dict.fromkeys(r["scene_key"] for r in invalid))
            self.detail.setPlainText(ui("Проверьте SHA-256 исходного CZI для TRAIN и привязку выборки.") +
                                     "\n" + "\n".join(scenes))
            return
        if not value['frozen_sample'] or value['expected_train_sources'] != 2:
            self.detail.setPlainText(ui("Сначала зафиксируйте выборку: два источника TRAIN и четыре CHECK.\n"
                                     "Затем закончите разметку TRAIN по трём целевым каналам.\n"
                                     "Готовность обучения пока не может быть рассчитана."))
            return
        human = sum(r["state"] == "FROZEN_REFERENCE_AVAILABLE" for r in value["rows"])
        engineering = sum(r["state"] == "ENGINEERING_REFERENCE_ONLY" for r in value["rows"])
        self.detail.setPlainText(ui('Ожидается TRAIN: {0} источника × 3 канала\nСохранённая человеческая GT: {1}/{2}\nТолько инженерная разметка: {3}\n\nГеометрический набор можно сохранить для имеющихся TRAIN-reference.\nДообучение пока недоступно:\n• полный O06 ещё не зафиксирован; core + observed halo 2 приняты, clipping остаётся открытым;\n• нужны две законченные TRAIN GT каждого целевого канала;\n• полный реальный 3D route/profile T34/O15 ещё не квалифицирован.\n\nСинтетический цикл с полным Cellpose доступен на шаге 8 отдельно от реальных GT.\n\nСвежие 2D-потоки можно рассчитать отдельно для полного сечения с известной поддержкой.\nCHECK не читается и не определяет эти настройки.',
                                     (value['expected_train_sources']), (human), (value['expected_units']), (engineering)))
