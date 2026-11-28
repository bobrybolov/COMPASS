"""Bounded literal uint16 table; no image creation, transport or background work."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QLabel, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from .native_stored_window_presentation import (
    NativeStoredWindowPresentation, NativeStoredWindowFence, failure)


def label(text):
    value = QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setWordWrap(True)
    return value


def table():
    result = QTableWidget()
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSortingEnabled(False)
    return result


class NativeStoredWindowPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.serial = 0
        self.presentation = self.fence = None
        self.phase = "UNSELECTED"
        self.reason_code = None
        self.root_layout = QVBoxLayout(self)
        self.state_label = label("Выберите исходную коллекцию и окно.")
        self.scope_label = label("Строки Y / столбцы X — локальные индексы сохранённого массива.")
        self.limits_label = label("Калибровка и физические координаты не определены. Текущий CZI не перепроверен.")
        self.info_label = label("")
        self.root_layout.addWidget(self.state_label)
        self.root_layout.addWidget(self.scope_label)
        self.root_layout.addWidget(self.limits_label)
        self.root_layout.addWidget(self.info_label)
        self.table = table()
        self.root_layout.addWidget(self.table)
        self.provenance = QPlainTextEdit()
        self.provenance.setReadOnly(True)
        self.provenance.setMaximumHeight(180)
        self.root_layout.addWidget(self.provenance)
        self.clear_button = QPushButton("Очистить значения")
        self.clear_button.clicked.connect(self.clear)
        self.root_layout.addWidget(self.clear_button)

    def _discard(self, phase, message, reason=None):
        # Any Qt operation below can synchronously dispatch a newer clear/show.
        # The older discard must not overwrite the newer request's state.
        token = self.serial
        self.presentation = self.fence = None
        self.table.clearContents()
        if token != self.serial:
            return
        self.table.setRowCount(0)
        if token != self.serial:
            return
        self.table.setColumnCount(0)
        if token != self.serial:
            return
        self.info_label.clear()
        if token != self.serial:
            return
        self.provenance.clear()
        if token != self.serial:
            return
        self.phase, self.reason_code = phase, reason
        self.state_label.setText(message)

    def clear(self):
        self.serial += 1
        self._discard("UNSELECTED", "Выберите исходную коллекцию и окно.")

    def invalidate_context(self):
        self.serial += 1
        self._discard("STALE", "Контекст изменился. Значения очищены.")

    def _begin(self):
        self.serial += 1
        token = self.serial
        self._discard("UNSELECTED", "Выберите исходную коллекцию и окно.")
        return token

    def _active(self, token):
        if token != self.serial:
            raise RuntimeError("local render retired")

    def _failed(self, exc, token):
        if token != self.serial:
            return False
        error = failure(exc)
        stale = error.code in {"UI_WINDOW_CONTEXT_CHANGED", "UI_WINDOW_TIME_LIMIT",
            "UI_WINDOW_CLOCK_INVALID"}
        message = "Контекст изменился или время истекло. Значения очищены." if stale else error.message_ru
        self._discard("STALE" if stale else "ERROR", message, error.code)
        return False

    def show_window(self, *, original, request, member_view, max_visible_cells, **context):
        token = self._begin()
        if token != self.serial:
            return False
        if original is None:
            return False
        if member_view is None:
            self._discard("NO_PROOF", "Нет отдельно проверенного полного массива.")
            return False
        try:
            fence = NativeStoredWindowFence(original=original, request=request,
                max_visible_cells=max_visible_cells, **context)
            presentation = NativeStoredWindowPresentation.capture(original=original,
                request=request, member_view=member_view, max_visible_cells=max_visible_cells)
            fence.guard(presentation)
            return self._render(presentation, fence, token)
        except Exception as exc:
            return self._failed(exc, token)

    def show_presentation(self, presentation, *, fence):
        token = self._begin()
        try:
            self._active(token)
            if type(fence) is not NativeStoredWindowFence:
                raise TypeError("independent fence required")
            fence.guard(presentation)
            checked = presentation.validated()
            fence.guard(checked)
            return self._render(checked, fence, token)
        except Exception as exc:
            return self._failed(exc, token)

    def _render(self, presentation, fence, token):
        staged = None
        installed = False
        try:
            self._active(token)
            fence.guard(presentation)
            staged = table()
            o, metadata = presentation.request.to_dict(), presentation.metadata()
            staged.setRowCount(o["height"])
            staged.setColumnCount(o["width"])
            staged.setVerticalHeaderLabels(["Y="+str(o["stored_y"]+y) for y in range(o["height"])])
            staged.setHorizontalHeaderLabels(["X="+str(o["stored_x"]+x) for x in range(o["width"])])
            for y, row in enumerate(presentation.rows):
                for x, value in enumerate(row):
                    self._active(token)
                    item = QTableWidgetItem(str(value))
                    item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
                    staged.setItem(y, x, item)
            fence.guard(presentation)
            self._active(token)
            old = self.table
            self.root_layout.replaceWidget(old, staged)
            self.table = staged
            old.setParent(None)
            old.deleteLater()
            installed = True
            self._active(token)
            self.info_label.setText(
                "Оси: "+metadata["window_axes"]+"; dtype: "+metadata["window_dtype"]+
                "; локальное начало: "+canonical(metadata["stored_origin"])+
                "; конец не включён: "+canonical(metadata["stored_end_exclusive"])+
                ". Native-селектор: "+canonical(metadata["native_selector"]))
            self._active(token)
            self.provenance.setPlainText(canonical(metadata))
            self._active(token)
            self.state_label.setText("Значения сохранённого массива ("+metadata["environment_kind"]+").")
            fence.guard(presentation)
            self._active(token)
            self.presentation, self.fence = presentation, fence
            self.phase, self.reason_code = "READY", None
            return True
        finally:
            if staged is not None and not installed:
                staged.deleteLater()

    def recheck_context(self):
        if self.presentation is None or self.fence is None:
            return False
        try:
            self.fence.guard(self.presentation)
            return True
        except Exception:
            self.invalidate_context()
            return False

    def closeEvent(self, event):
        self.invalidate_context()
        super().closeEvent(event)
