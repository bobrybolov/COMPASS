"""Native Qt acquired-YX canvas, created for the independent application."""
from __future__ import annotations

import numpy as np
from scipy import ndimage

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QBrush, QColor, QCursor, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsScene, QGraphicsView


class AnnotationCanvas(QGraphicsView):
    clicked = Signal(int, int)
    strokeFinished = Signal(object)
    rectangleFinished = Signal(object)
    contourFinished = Signal(object)
    zoomChanged = Signal(float)
    layerRequested = Signal(int)
    drawingChanged = Signal(bool)

    def __init__(self):
        super().__init__()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.image_item = QGraphicsPixmapItem()
        self._scene.addItem(self.image_item)
        self.overlay_item = QGraphicsPixmapItem()
        self.overlay_item.setZValue(1)
        self._scene.addItem(self.overlay_item)
        self.setBackgroundBrush(QColor("#131b28"))
        self.setRenderHint(QPainter.SmoothPixmapTransform, False)
        self.setMinimumSize(400, 400)
        self.setMouseTracking(True)
        self._fit_timer=QTimer(self);self._fit_timer.setSingleShot(True);self._fit_timer.timeout.connect(self.fit_image)
        self.tool = "select"
        self.auto_fit = True
        self._stroke, self._contour, self._marks = [], [], []
        self._prompt_items = []
        self._preview = None
        self._drag_start = None
        self._latched = False
        self._pan_point = None
        self._zoom_anchor = None
        self._z_scroll = 0.0
        self.setFocusPolicy(Qt.StrongFocus)
        self.labels = np.zeros((512, 512), np.uint32)
        self._scene.setSceneRect(0, 0, 512, 512)
        self.setAlignment(Qt.AlignCenter)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)

    @staticmethod
    def _pixmap(rgba):
        data = np.ascontiguousarray(rgba, dtype=np.uint8)
        image = QImage(data.data, data.shape[1], data.shape[0], data.shape[1] * 4, QImage.Format_RGBA8888)
        return QPixmap.fromImage(image.copy())

    def show_plane(self, image, labels, support, *, show_masks=True, show_ids=True, selected=0, suggestion=None, interval=None,
                   delete_region=None, delete_ids=(), mask_alpha=105, overlap_draft=None, overlap_pixels=None):
        self.labels = labels
        if interval is None:
            low, high = float(image.min()), float(image.max())
        else:
            low, high = interval
        grey = np.zeros_like(image, dtype=np.uint8) if high == low else np.rint(np.clip((image.astype(float) - low) / (high - low), 0, 1) * 255).astype(np.uint8)
        rgba = np.stack((grey, grey, grey, np.full_like(grey, 255)), axis=-1)
        self.image_item.setPixmap(self._pixmap(rgba))
        overlay = np.zeros((*labels.shape, 4), dtype=np.uint8)
        if show_masks:
            for object_id in np.unique(labels):
                if object_id == 0:
                    continue
                value = int(object_id)
                color = ((value * 67 + 61) % 190 + 50, (value * 107 + 31) % 190 + 50, (value * 149 + 17) % 190 + 50)
                overlay[labels == object_id] = (*color, max(0,min(255,int(mask_alpha))))
        if selected > 0 and show_masks:
            mask = labels == selected
            border = mask & ~ndimage.binary_erosion(mask)
            overlay[border] = (255, 231, 76, 255)
        if suggestion is not None:
            border = suggestion & ~ndimage.binary_erosion(suggestion)
            overlay[border] = (70, 240, 255, 255)
            overlay[suggestion & (labels == 0) & ~border] = (70, 240, 255, 65)
        if delete_region is not None:
            candidates = np.isin(labels,delete_ids) & (labels>0)
            overlay[candidates] = (255,75,85,135)
            border = delete_region & ~ndimage.binary_erosion(delete_region)
            overlay[border] = (255,220,90,255)
        unknown = support == 0
        yy, xx = np.indices(labels.shape)
        overlay[unknown & ((yy + xx) % 10 < 2)] = (255, 120, 70, 150)
        if overlap_draft is not None:
            border = overlap_draft & ~ndimage.binary_erosion(overlap_draft)
            overlay[overlap_draft] = (255, 191, 66, 95)
            overlay[border] = (255, 200, 66, 255)
            overlay[overlap_pixels & ((yy + xx) % 6 < 3)] = (255, 65, 96, 255)
        self.overlay_item.setPixmap(self._pixmap(overlay))
        for mark in self._marks:
            self._scene.removeItem(mark)
        self._marks = []
        if show_ids:
            for object_id in np.unique(labels):
                if object_id == 0:
                    continue
                mask = labels == object_id
                # Maximum interior distance stays inside concave masks.
                distance = ndimage.distance_transform_edt(mask)
                y, x = np.unravel_index(np.argmax(distance), distance.shape)
                text = self._scene.addSimpleText(str(int(object_id)))
                text.setBrush(QColor("white"))
                text.setPen(QPen(QColor("#101010"), 0.4))
                text.setPos(float(x) - text.boundingRect().width() / 2, float(y) - text.boundingRect().height() / 2)
                text.setZValue(4)
                self._marks.append(text)

    def defer_fit(self):self._fit_timer.start(0)

    def fit_image(self):
        self._fit_timer.stop()
        self.auto_fit = True
        self.setSceneRect(self._scene.sceneRect())
        self.fitInView(self._scene.sceneRect(), Qt.KeepAspectRatio)
        self.zoomChanged.emit(self.transform().m11()*100)

    def zoom_by(self, factor, anchor=None):
        self._fit_timer.stop()
        viewport = self.viewport()
        if anchor is None:
            pointer = viewport.mapFromGlobal(QCursor.pos())
            anchor = pointer if viewport.rect().contains(pointer) else self._zoom_anchor
            if anchor is None or not viewport.rect().contains(anchor):
                anchor = viewport.rect().center()
        else:
            self._zoom_anchor = anchor
        before = self.mapToScene(anchor)
        old_scale = self.transform().m11()
        scale = min(32.0, max(0.1, old_scale * float(factor)))
        if scale == old_scale:
            return
        self.auto_fit = False
        # Qt centers a scene that fits entirely in an axis and clamps scroll
        # positions at its bounds. Include enough space beyond the image to
        # keep the anchored point under the pointer even while zooming out.
        # https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QGraphicsView.html#PySide6.QtWidgets.QGraphicsView.sceneRect
        w = (self.width() + 2) / scale
        h = (self.height() + 2) / scale
        bounds = self._scene.sceneRect()
        bounds.setCoords(min(bounds.left(), before.x() - w), min(bounds.top(), before.y() - h),
                         max(bounds.right(), before.x() + w), max(bounds.bottom(), before.y() + h))
        self.setSceneRect(bounds)
        self.setTransform(QTransform.fromScale(scale, scale))
        after = self.mapToScene(anchor)
        for bar, offset in ((self.horizontalScrollBar(), before.x() - after.x()),
                            (self.verticalScrollBar(), before.y() - after.y())):
            bar.setValue(bar.value() + round(offset * scale))
        self.zoomChanged.emit(scale*100)

    def actual_size(self):
        self.zoom_by(1.0/self.transform().m11())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit:
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
            self.zoomChanged.emit(self.transform().m11()*100)

    def showEvent(self, event):
        super().showEvent(event)
        if self.auto_fit:
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
            self.zoomChanged.emit(self.transform().m11()*100)

    def clear_plane(self):
        self._fit_timer.stop()
        self._zoom_anchor = None
        self.clear_gesture()
        self.show_prompts([], [], None)
        for mark in self._marks:
            self._scene.removeItem(mark)
        self._marks = []
        self.image_item.setPixmap(QPixmap())
        self.overlay_item.setPixmap(QPixmap())
        self.labels = np.zeros((512, 512), np.uint32)

    def show_prompts(self, points, labels, box):
        for item in self._prompt_items:
            self._scene.removeItem(item)
        self._prompt_items = []
        for (y,x), positive in zip(points,labels):
            color = QColor("#50f0a5" if positive else "#ff6880")
            item = self._scene.addEllipse(x-3,y-3,6,6,QPen(QColor("white"),1),color)
            item.setZValue(7)
            self._prompt_items.append(item)
        if box is not None:
            y0,x0,y1,x1 = box
            item = self._scene.addRect(x0,y0,x1-x0,y1-y0,QPen(QColor("#50e8ef"),1.3))
            item.setZValue(7)
            self._prompt_items.append(item)

    def set_tool(self, tool):
        self.tool = tool
        self.clear_gesture()
        self.setDragMode(QGraphicsView.ScrollHandDrag if tool=="pan" else QGraphicsView.NoDrag)
        self.setCursor(Qt.OpenHandCursor if tool=="pan" else Qt.ArrowCursor if tool=="select" else Qt.CrossCursor)

    def gesture_active(self):
        return bool(self._stroke or self._contour or self._latched
                    or self._drag_start is not None or self._pan_point is not None)

    def clear_gesture(self):
        self._stroke, self._contour = [], []
        self._drag_start = None
        self._latched = False
        self.drawingChanged.emit(False)
        if self._preview is not None:
            self._scene.removeItem(self._preview)
            self._preview = None

    def _point(self, event):
        point = self.mapToScene(event.position().toPoint())
        y, x = int(np.floor(point.y())), int(np.floor(point.x()))
        if 0 <= y < 512 and 0 <= x < 512:
            return y, x
        return None

    def _draw_path(self, points, closed=False, filled=False):
        if self._preview is not None:
            self._scene.removeItem(self._preview)
        path = QPainterPath()
        if points:
            path.moveTo(points[0][1] + 0.5, points[0][0] + 0.5)
            for y, x in points[1:]:
                path.lineTo(x + 0.5, y + 0.5)
            if closed:
                path.closeSubpath()
        brush=QBrush(QColor(98,242,223,45)) if filled else QBrush(Qt.NoBrush)
        self._preview = self._scene.addPath(path, QPen(QColor("#62f2df"), 1.2),brush)
        self._preview.setZValue(6)

    def finish_contour(self):
        if self._stroke:
            self._finish_stroke()
            return
        if self._contour:
            points = list(self._contour)
            self.clear_gesture()
            self.contourFinished.emit(points)

    def _finish_stroke(self):
        points=list(self._stroke);tool=self.tool
        self.clear_gesture()
        if tool=="outline":
            if len(set(points))>=3:self.contourFinished.emit(points)
        elif points:self.strokeFinished.emit(points)

    def toggle_drawing(self):
        if self._stroke:
            self._finish_stroke();return
        if self.tool not in {"brush","erase","outline"}:return
        position=self.viewport().mapFromGlobal(QCursor.pos())
        if not self.viewport().rect().contains(position):return
        point=self.mapToScene(position);yx=(int(np.floor(point.y())),int(np.floor(point.x())))
        if not all(0<=v<512 for v in yx):return
        self._latched=True;self._stroke=[yx];self._draw_path(self._stroke)
        self.drawingChanged.emit(True)

    def remove_vertex(self):
        if self._contour:
            self._contour.pop();self._draw_path(self._contour,closed=len(self._contour)>=3)

    def mousePressEvent(self, event):
        self._zoom_anchor = event.position().toPoint()
        if event.button()==Qt.MiddleButton:
            self.clear_gesture();self._pan_point=event.position().toPoint();event.accept();return
        if self.tool=="pan":return super().mousePressEvent(event)
        if self._latched and event.button()==Qt.LeftButton:
            self._finish_stroke();event.accept();return
        if event.button() == Qt.RightButton and self.tool in {"contour", "split", "delete_polygon", "unknown", "known"}:
            self.finish_contour()
            return
        point = self._point(event)
        if point is None or event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.setFocus()
        if self.tool in {"brush", "erase", "outline"}:
            self._stroke = [point]
            self._draw_path(self._stroke)
            self.drawingChanged.emit(True)
        elif self.tool in {"box", "delete_rectangle", "relabel_rectangle"}:
            self._drag_start = point
        elif self.tool in {"contour", "split", "delete_polygon", "unknown", "known"}:
            self._contour.append(point)
            self._draw_path(self._contour, closed=len(self._contour) >= 3)
        else:
            self.clicked.emit(*point)
        event.accept()

    def mouseMoveEvent(self, event):
        self._zoom_anchor = event.position().toPoint()
        if self.tool=="pan" and self._pan_point is None:
            return super().mouseMoveEvent(event)
        if self._pan_point is not None:
            point=event.position().toPoint();delta=point-self._pan_point;self._pan_point=point
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value()-delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value()-delta.y())
            event.accept();return
        point = self._point(event)
        if point is not None and (event.buttons() & Qt.LeftButton or self._latched):
            if self.tool in {"brush", "erase", "outline"} and self._stroke:
                if point!=self._stroke[-1]:self._stroke.append(point)
                self._draw_path(self._stroke,closed=self.tool=="outline",filled=self.tool=="outline")
            elif self._drag_start is not None:
                y0, x0 = self._drag_start
                y1, x1 = point
                self._draw_path([(y0, x0), (y0, x1), (y1, x1), (y1, x0)], closed=True)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button()==Qt.MiddleButton:
            self._pan_point=None;event.accept();return
        if event.button() == Qt.LeftButton and self._stroke and not self._latched:
            point=self._point(event)
            if point is not None and point!=self._stroke[-1]:self._stroke.append(point)
            self._finish_stroke();event.accept()
        elif event.button() == Qt.LeftButton and self._drag_start is not None:
            y0, x0 = self._drag_start
            point = self._point(event)
            self.clear_gesture()
            if point is not None:
                y1, x1 = point
                box = [min(y0, y1), min(x0, x1), max(y0, y1) + 1, max(x0, x1) + 1]
                self.rectangleFinished.emit(box)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        delta=event.angleDelta();pixels=event.pixelDelta()
        units=(delta.y() or delta.x())/120.0 if not delta.isNull() else (pixels.y() or pixels.x())/40.0
        if event.modifiers() & Qt.ControlModifier:
            self.clear_gesture();self._z_scroll+=units;steps=int(self._z_scroll)
            if steps:self._z_scroll-=steps;self.layerRequested.emit(-steps)
        elif units:
            base=1.02 if event.modifiers() & Qt.ShiftModifier else 1.10
            self.zoom_by(base**min(2.0,max(-2.0,units)),event.position().toPoint())
        event.accept()

    def leaveEvent(self,event):
        # Stop following the pointer, but keep unfinished work for Enter/Esc
        # and the project-navigation save/stay guard.
        self.pause_pointer()
        super().leaveEvent(event)

    def focusOutEvent(self,event):
        self.pause_pointer()
        super().focusOutEvent(event)

    def pause_pointer(self):
        self._latched=False;self._pan_point=None
        if self.tool == "relabel_rectangle" and self._drag_start is not None:
            self.clear_gesture()
        else:
            self.drawingChanged.emit(False)

    def keyPressEvent(self, event):
        if event.key() in {Qt.Key_Return, Qt.Key_Enter}:
            self.finish_contour()
        elif event.key() == Qt.Key_Escape:
            self.clear_gesture()
        else:
            super().keyPressEvent(event)
