"""Qt layout only: bounded windows and scrollable pages with stable step APIs."""
from PySide6.QtCore import QObject,QEvent,Qt
from PySide6.QtWidgets import QApplication,QScrollArea,QComboBox,QAbstractSpinBox

from .qt_text import QTabWidget


class RouteTabs(QTabWidget):
    """A tall inactive page must not enlarge every other workflow page."""
    def __init__(self,parent=None):
        super().__init__(parent);self._page_scrolls={}

    def addTab(self,page,*args):
        scroll=QScrollArea();scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame);scroll.setWidget(page)
        self._page_scrolls[page]=scroll
        return super().addTab(scroll,*args)

    def widget(self,index):
        scroll=super().widget(index)
        return scroll.widget() if isinstance(scroll,QScrollArea) else scroll

    def currentWidget(self):return self.widget(self.currentIndex())
    def setCurrentWidget(self,page):super().setCurrentWidget(self._page_scrolls.get(page,page))
    def indexOf(self,page):return super().indexOf(self._page_scrolls.get(page,page))


def fit_available(window,width,height):
    """Choose an initial size; the user can still resize or maximize it."""
    screen=window.screen() or QApplication.primaryScreen()
    if screen is None:window.resize(width,height);return
    # resize() sets the client size. Reserve space for the window decorations
    # before the window manager has reported frame margins.
    frame_height = window.frameGeometry().height() - window.height()
    bounds=screen.availableGeometry().adjusted(16,28,-16,-max(36,frame_height+8))
    window.resize(min(width,bounds.width()),min(height,bounds.height()))
    window.move(bounds.x()+max(0,(bounds.width()-window.width())//2),
                bounds.y()+max(0,(bounds.height()-window.height())//2))


def compact_combo(box,characters=12):
    """Long identifiers remain selectable and available in full as a tooltip."""
    box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(characters);box.setToolTip(box.currentText())
    box.currentTextChanged.connect(box.setToolTip)


class FormWheelGuard(QObject):
    def eventFilter(self,widget,event):
        if event.type()==QEvent.Wheel and not widget.hasFocus():
            event.ignore();return True
        return False


def guard_form_wheels(root):
    """Scrolling a form must not silently edit the fields under the pointer."""
    guard=getattr(root,'_form_wheel_guard',None)
    if guard is None:guard=FormWheelGuard(root);root._form_wheel_guard=guard
    fields=root.findChildren(QAbstractSpinBox)+root.findChildren(QComboBox)
    if isinstance(root,(QAbstractSpinBox,QComboBox)):fields.append(root)
    for field in fields:field.setFocusPolicy(Qt.StrongFocus);field.installEventFilter(guard)
