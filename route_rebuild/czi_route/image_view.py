"""Read-only synchronized raw/W/V inspection in actual physical coordinates."""
from __future__ import annotations

from .ui_text import ui

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QHBoxLayout, QSlider, QVBoxLayout
from .qt_text import QComboBox, QLabel, QPushButton, QWidget

from .core import TARGETS


class PhysicalImage(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.graphics = QGraphicsScene(self)
        self.setScene(self.graphics)
        self.item = self.graphics.addPixmap(QPixmap())
        self.setBackgroundBrush(QColor("#131b28"))
        self.setMinimumSize(160, 160)
        self.setAlignment(Qt.AlignCenter)

    def display(self, image, spacing_yx, interval):
        low, high = interval
        grey = (np.rint(np.clip((image.astype(np.float64)-low)/(high-low), 0, 1)*255).astype(np.uint8)
                if high > low else np.zeros(image.shape, np.uint8))
        grey = np.ascontiguousarray(grey)
        qimage = QImage(grey.data, grey.shape[1], grey.shape[0], grey.strides[0], QImage.Format_Grayscale8)
        self.item.setPixmap(QPixmap.fromImage(qimage.copy()))
        self.item.setTransform(QTransform.fromScale(spacing_yx[1], spacing_yx[0]))
        self.setSceneRect(self.item.sceneBoundingRect())
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

    def clear_image(self):
        self.item.setPixmap(QPixmap())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)


class PreparedViewer(QWidget):
    def __init__(self, names):
        super().__init__()
        self.arrays = None
        self.raw = None
        self.prepared = self.scene_record = None
        self.raw_z = []
        self.intervals = {}
        layout = QVBoxLayout(self)
        line = QHBoxLayout()
        self.target = QComboBox()
        for t in TARGETS:
            self.target.addItem(names[t], t)
        self.orientation = QComboBox()
        for title, key in [(ui("YX · приобретённые Z"), "YX"), (ui("ZX · вдоль X"), "ZX"), (ui("ZY · вдоль Y"), "ZY")]:
            self.orientation.addItem(title, key)
        line.addWidget(self.target)
        line.addWidget(self.orientation)
        self.position = QSlider(Qt.Horizontal)
        line.addWidget(self.position, 1)
        self.position_text = QLabel("Z —")
        line.addWidget(self.position_text)
        layout.addLayout(line)
        self.summary = QLabel(ui("Выберите сцену с W/V. Просмотр не изменяет массивы и не задаёт модельную нормализацию."))
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        images = QHBoxLayout()
        self.views, self.titles = {}, {}
        for role in ("raw", "W", "V"):
            column = QVBoxLayout()
            self.titles[role] = QLabel(role)
            self.titles[role].setWordWrap(True)
            column.addWidget(self.titles[role])
            self.views[role] = PhysicalImage()
            column.addWidget(self.views[role], 1)
            images.addLayout(column, 1)
        layout.addLayout(images, 1)
        self.legend = QLabel(ui("Серый уровень: отдельные линейные интервалы raw и W фиксированы для всех показанных Z; интервалы указаны над панелями. V — [0,1]. Геометрия — в мкм."))
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        self.target.currentIndexChanged.connect(self.render)
        self.orientation.currentIndexChanged.connect(self.reset_position)
        self.position.valueChanged.connect(self.render)
        self.clear()

    def clear(self):
        self.arrays = self.raw = self.prepared = self.scene_record = None
        self.raw_z = []
        self.intervals = {}
        for v in self.views.values():
            v.clear_image()
        for role, title in self.titles.items():
            title.setText(role + ui(" · нет сохранённых данных"))
        self.position.blockSignals(True)
        self.position.setRange(0, 0)
        self.position.blockSignals(False)
        for widget in (self.position, self.orientation, self.target):
            widget.setEnabled(False)
        self.position_text.setText("Z —")
        self.summary.setText(ui("W/V этой сцены ещё не подготовлены. Рассчитайте окно и подготовьте изображения."))

    def set_images(self, scene, prepared, arrays, raw=None, raw_z=None):
        self.scene_record, self.prepared, self.arrays = scene, prepared, arrays
        self.raw, self.raw_z = raw, raw_z or []
        for widget in (self.position, self.orientation, self.target):
            widget.setEnabled(True)
        self.intervals = {}
        for t in TARGETS:
            for role, a in [("W", arrays.get("W_"+t)), ("raw", (raw or {}).get(t))]:
                if a is not None:
                    if role == "raw" and set(prepared["manifest"]["source_z"]) <= set(self.raw_z):
                        z = prepared["manifest"]["source_z"]
                        a = a[self.raw_z.index(z[0]):self.raw_z.index(z[-1])+1]
                    self.intervals[role, t] = (float(a.min()), float(a.max()))
        self.reset_position()

    def reset_position(self):
        if self.arrays is None:
            return
        z = self.prepared["manifest"]["source_z"]
        orientation = self.orientation.currentData()
        self.position.blockSignals(True)
        self.position.setRange(0, len(z)-1 if orientation == "YX" else 511)
        core = self.prepared["manifest"].get("core_source_z", z)
        self.position.setValue(z.index(core[len(core)//2]) if orientation == "YX" else 255)
        self.position.blockSignals(False)
        self.render()

    @staticmethod
    def plane(a, orientation, position, native=False):
        if orientation == "YX":
            return a[position]
        axis = 1 if orientation == "ZX" else 2
        index = min(a.shape[axis]-1, int((position+.5)*a.shape[axis]/512)) if native else position
        return a[:, index, :] if orientation == "ZX" else a[:, :, index]

    def render(self):
        if self.arrays is None:
            return
        m = self.prepared["manifest"]
        z, target = m["source_z"], self.target.currentData()
        orientation, index = self.orientation.currentData(), self.position.value()
        sy, sx = m["geometry"]["target_spacing_yx_um"]
        dz = m["spacing_z_um"]
        self.position_text.setText(ui('Z {0} · {1}/{2}', (z[index] + 1), (index + 1), (len(z))) if orientation == "YX" else f"{'Y' if orientation == 'ZX' else 'X'} {index+1}/512")
        core = m.get("core_source_z", z)
        self.summary.setText(ui('Сохранённые W/V: исходные Z {0}–{1}; core {2}–{3}. XY {4:.5g} × {5:.5g} мкм, Z {6:g} мкм. ', (z[0] + 1), (z[-1] + 1), (core[0] + 1), (core[-1] + 1), (sx), (sy), (dz))
                             + (ui("Входы изменены: показана сохранённая предыдущая версия. ") if self.prepared.get("stale") else "")
                             + (ui("Поперечный вид показывает дискретные приобретённые слои; промежуточная анатомия неизвестна.") if orientation != "YX" else ""))
        for role in ("raw", "W", "V"):
            a = self.arrays.get(role+"_"+target) if role != "raw" else (self.raw or {}).get(target)
            raw_indices = [self.raw_z.index(v) for v in z] if role == "raw" and a is not None and set(z) <= set(self.raw_z) else None
            if a is None or (role == "raw" and raw_indices is None):
                self.views[role].clear_image()
                self.titles[role].setText(ui("raw · нативный кэш отсутствует\nРассчитайте raw-окно из CZI; W/V сохранены отдельно."))
                continue
            if role == "raw":
                a = a[raw_indices[0]:raw_indices[-1]+1]
                nsy, nsx = self.scene_record["spacing_xyz_um"][1::-1]
            else:
                nsy, nsx = sy, sx
            image = self.plane(a, orientation, index, native=role == "raw")
            spacing = (nsy, nsx) if orientation == "YX" else (dz, nsx if orientation == "ZX" else nsy)
            interval = (0., 1.) if role == "V" else self.intervals[role, target]
            self.views[role].display(image, spacing, interval)
            self.titles[role].setText(ui('{0} · {1}\n{2} × {3} · шкала {4:.5g}…{5:.5g}', (role), (ui('просмотр [0,1]') if role == 'V' else ui('цифровые ADU')), (image.shape[1]), (image.shape[0]), (interval[0]), (interval[1])))
