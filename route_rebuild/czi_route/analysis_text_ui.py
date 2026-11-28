"""Bounded Qt text insertion; the complete immutable text stays available."""
from PySide6.QtCore import QTimer
from PySide6.QtGui import QTextCursor
from .qt_text import QPlainTextEdit


def show_text(widget, text):
    previous = getattr(widget, '_analysis_text_timer', None)
    if previous:
        previous.stop()
        previous.deleteLater()
    widget.setUndoRedoEnabled(False)
    widget.setLineWrapMode(QPlainTextEdit.NoWrap)
    widget.clear()
    if len(text) <= 8192:
        widget.setPlainText(text)
        widget._analysis_text_timer = None
        return
    timer = QTimer(widget)
    timer.setInterval(1)
    widget._analysis_text_timer = timer
    position = [0]
    cursor = QTextCursor(widget.document())
    def append():
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text[position[0]:position[0]+8192])
        position[0] += 8192
        if position[0] >= len(text):
            timer.stop()
            timer.deleteLater()
            if widget._analysis_text_timer is timer:
                widget._analysis_text_timer = None
    timer.timeout.connect(append)
    timer.start()
