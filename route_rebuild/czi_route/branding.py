"""Product artwork, action styles and the adaptive desktop header."""

from itertools import pairwise

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMenu, QSizePolicy, QWidget

from .desktop_entry import BRAND_DIR, PRODUCT_NAME
from .qt_text import QToolButton
from .ui_language import LanguageSelector
from .ui_text import ui


NAVY = "#0A1B2E"
SURFACE = "#F1F5F9"
TEAL = "#08767B"
TEAL_HOVER = "#06656A"
TEAL_PRESSED = "#064F54"
OUTLINE = "#64748B"
DISABLED_TEXT = "#475569"
DISABLED_SURFACE = "#E2E8F0"

WORDMARK = QSize(134, 46)
SYMBOL = QSize(34, 46)


def apply_application_brand(app, identity):
    icon = QIcon()
    for size in (128, 256, 512):
        icon.addFile(str(BRAND_DIR / f"icon-{size}.png"), QSize(size, size))
    app.setDesktopFileName(identity)
    app.setWindowIcon(icon)


def style_action(button, *, primary=False):
    normal = TEAL if primary else SURFACE
    hover = TEAL_HOVER if primary else "#E4EEF2"
    pressed = TEAL_PRESSED if primary else "#D5E4EA"
    foreground = "white" if primary else NAVY
    border = TEAL if primary else OUTLINE
    button.setStyleSheet(f"""
        QPushButton, QToolButton {{
            background: {normal}; color: {foreground};
            border: 2px solid {border}; border-radius: 6px;
            padding: 4px 9px;
        }}
        QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {pressed}; }}
        QPushButton:focus, QToolButton:focus {{ border-color: {NAVY}; }}
        QPushButton:disabled, QToolButton:disabled {{
            background: {DISABLED_SURFACE}; color: {DISABLED_TEXT};
            border-color: {OUTLINE};
        }}
        QToolButton {{ padding-right: 19px; }}
        QToolButton::menu-indicator {{ subcontrol-position: right center; subcontrol-origin: padding; }}
    """)


class BrandHeader(QWidget):
    """Keep language and primary actions available as the window narrows."""

    def __init__(self, language, parent=None):
        super().__init__(parent)
        self.setObjectName("compass-header")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet(f"""
            QWidget#compass-header {{
                background: white; border: 1px solid #CBD5E1; border-radius: 8px;
            }}
            QLabel {{ color: {NAVY}; }}
        """)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(10, 4, 10, 4)
        self._row.setSpacing(6)
        self.mark = QLabel()
        self.mark.setObjectName("compass-brand-mark")
        self.mark.setAccessibleName(PRODUCT_NAME)
        self.mark.setAlignment(Qt.AlignCenter)
        self._icons = (QIcon(str(BRAND_DIR / "header.svg")), QIcon(str(BRAND_DIR / "symbol.svg")))
        self._mark_state = None
        self._row.addWidget(self.mark)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        self._row.addLayout(self.actions)
        self._row.addStretch()
        self.more = QToolButton()
        self.more.setObjectName("compass-more-actions")
        self.more.setText(ui("Ещё"))
        self.more.setAccessibleName(ui("Ещё действия"))
        self.more.setFocusPolicy(Qt.StrongFocus)
        self.more.setPopupMode(QToolButton.InstantPopup)
        self._menu = QMenu(self.more)
        self._menu.aboutToShow.connect(self._populate_menu)
        self.more.setMenu(self._menu)
        style_action(self.more)
        self._row.addWidget(self.more)
        self.more.hide()
        self.language = LanguageSelector(language)
        self.controls = QHBoxLayout()
        self.controls.setSpacing(6)
        self.controls.addWidget(self.language)
        self._row.addLayout(self.controls)
        self._buttons = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._adapt)
        language.state_changed.connect(self.schedule_update)
        self._set_mark(False)

    def complete(self, primary, *, secondary=(), collapse_order=(), next_focus=None):
        self._buttons = self._widgets(self.actions)
        self._controls = self._widgets(self.controls)
        self._primary = primary
        self._secondary = secondary
        self._collapse_order = collapse_order
        for button in (*self._buttons, *self._controls[1:]):
            style_action(button, primary=button is primary)
        focus_order = [*self._buttons, self.more, self.language.combo, *self._controls[1:]]
        if next_focus is not None:
            focus_order.append(next_focus)
        for before, after in pairwise(focus_order):
            QWidget.setTabOrder(before, after)
        self.schedule_update()

    @staticmethod
    def _widgets(layout):
        return [layout.itemAt(index).widget() for index in range(layout.count())]

    def schedule_update(self):
        self._timer.start(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt()

    def event(self, event):
        handled = super().event(event)
        if event.type() in (QEvent.DevicePixelRatioChange, QEvent.FontChange, QEvent.StyleChange):
            if hasattr(self, "_timer"):
                self.schedule_update()
        return handled

    def _set_mark(self, compact):
        ratio = self.devicePixelRatioF()
        if self._mark_state == (compact, ratio):
            return
        self._mark_state = compact, ratio
        size = SYMBOL if compact else WORDMARK
        self.mark.setFixedSize(size)
        self.mark.setPixmap(self._icons[compact].pixmap(size, ratio))

    def _required_width(self, mark, hidden):
        widgets = [button for button in self._buttons if button not in hidden]
        if hidden:
            widgets.append(self.more)
        widgets.extend(self._controls)
        margins = self._row.contentsMargins()
        return (mark.width() + margins.left() + margins.right()
                + sum(widget.sizeHint().width() for widget in widgets)
                + self._row.spacing() * (len(widgets) + 1))

    def _adapt(self):
        if self._buttons is None:
            return
        compact = self.width() < self._required_width(WORDMARK, ())
        hidden = list(self._secondary) if compact else []
        if compact:
            for button in self._collapse_order:
                if self._required_width(SYMBOL, hidden) <= self.width():
                    break
                hidden.append(button)
        self._set_mark(compact)
        focus = QApplication.focusWidget()
        for button in self._buttons:
            button.setVisible(button not in hidden)
        self.more.setVisible(bool(hidden))
        if focus in hidden:
            self.more.setFocus()
        elif not hidden and focus is self.more:
            self._primary.setFocus()

    def _populate_menu(self):
        self._menu.clear()
        for button in self._buttons:
            if button.isHidden():
                action = self._menu.addAction(button.text(), button.click)
                action.setEnabled(button.isEnabled())
