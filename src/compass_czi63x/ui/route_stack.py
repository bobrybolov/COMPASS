"""Size the route surface from the visible page; no navigation or backend logic."""
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QStackedWidget


class CurrentRouteStack(QStackedWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _: self.updateGeometry())

    def minimumSizeHint(self):
        page = self.currentWidget()
        if page is None:
            return super().minimumSizeHint()
        frame = 2 * self.frameWidth()
        return page.minimumSizeHint().expandedTo(QSize(0, 0)) + QSize(frame, frame)

    def sizeHint(self):
        page = self.currentWidget()
        if page is None:
            return super().sizeHint()
        frame = 2 * self.frameWidth()
        return page.sizeHint().expandedTo(self.minimumSizeHint()) + QSize(frame, frame)

    def hasHeightForWidth(self):
        page = self.currentWidget()
        return page.hasHeightForWidth() if page is not None else super().hasHeightForWidth()

    def heightForWidth(self, width):
        page = self.currentWidget()
        if page is None:
            return super().heightForWidth(width)
        frame = 2 * self.frameWidth()
        height = page.heightForWidth(max(0, width - frame))
        return max(self.minimumSizeHint().height(), height + frame)
