"""Qt presentation boundaries for source-preserving UI messages."""

from PySide6 import QtCore as core, QtGui as gui, QtWidgets as qt
from shiboken6 import isValid
from weakref import ref

from .ui_text import has_message, join_text, render


def display(value):
    return render(value, lambda source: core.QCoreApplication.translate("CompassInterface", source))


def text_value(value):
    """Convert a table value to text while keeping marked captions live."""
    return value if isinstance(value, str) else str(value)


def source_text(widget):
    """Read authored text for existing comparisons of an interface caption."""
    calls = getattr(widget, "_display_calls", {})
    if "setText" in calls:
        return calls["setText"][1]
    source = getattr(widget, "_source_text", None)
    return widget.text() if source is None else source


def _language():
    from .ui_language import application_language
    return application_language()


def _bind_call(owner, slot, setter, value, *, initial=None):
    if has_message(value):
        if not hasattr(owner, "_display_calls"):
            owner._display_calls = {}
            _language().language_changed.connect(owner._refresh_display)
        owner._display_calls[slot] = setter, value
    elif hasattr(owner, "_display_calls"):
        owner._display_calls.pop(slot, None)
    (initial or setter)(display(value))


class _WidgetText:
    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == core.QEvent.LanguageChange:
            self.update()

    def _refresh_display(self):
        with core.QSignalBlocker(self):
            for setter, value in tuple(self._display_calls.values()):
                setter(display(value))

    def _bind_text(self, slot, value):
        _bind_call(self, slot, getattr(super(), slot), value)

    def setWindowTitle(self, value):
        self._bind_text("setWindowTitle", value)

    def setToolTip(self, value):
        self._bind_text("setToolTip", value)

    def setStatusTip(self, value):
        self._bind_text("setStatusTip", value)

    def setWhatsThis(self, value):
        self._bind_text("setWhatsThis", value)

    def setAccessibleName(self, value):
        self._bind_text("setAccessibleName", value)

    def setAccessibleDescription(self, value):
        self._bind_text("setAccessibleDescription", value)


class _Caption(_WidgetText):
    def __init__(self, *args, **options):
        index = 1 if args and isinstance(args[0], gui.QIcon) else 0
        if len(args) > index and has_message(args[index]):
            text = args[index]
            super().__init__(*args[:index], "", *args[index+1:], **options)
            self.setText(text)
        else:
            super().__init__(*args, **options)

    def setText(self, value):
        self._bind_text("setText", value)


class QLabel(_Caption, qt.QLabel):
    def clear(self):
        self.setText("")

    def setPixmap(self, pixmap):
        getattr(self, "_display_calls", {}).pop("setText", None)
        super().setPixmap(pixmap)


class QPushButton(_Caption, qt.QPushButton):
    pass


class QCheckBox(_Caption, qt.QCheckBox):
    pass


class QRadioButton(_Caption, qt.QRadioButton):
    pass


class QToolButton(_Caption, qt.QToolButton):
    pass


class QWidget(_WidgetText, qt.QWidget):
    pass


class QMainWindow(_WidgetText, qt.QMainWindow):
    pass


class QDialog(_WidgetText, qt.QDialog):
    pass


class QLineEdit(_WidgetText, qt.QLineEdit):
    def setPlaceholderText(self, value):
        self._bind_text("setPlaceholderText", value)


class _Document(_WidgetText):
    def clear(self):
        getattr(self, "_display_calls", {}).pop("document", None)
        super().clear()

    def setPlainText(self, value):
        self._set_plain_text(value)

    def _set_plain_text(self, value, *, initial=None):
        self._bind_document(super().setPlainText, value, initial=initial)

    def _bind_document(self, setter, value, *, initial=None):
        def put(text):
            bar = self.verticalScrollBar()
            position = bar.value()
            setter(text)
            bar.setValue(position)
        _bind_call(self, "document", put, value, initial=initial or setter)

    def source_document(self):
        entry = getattr(self, "_display_calls", {}).get("document")
        return entry[1] if entry else self.toPlainText()

    def setPlaceholderText(self, value):
        self._bind_text("setPlaceholderText", value)


class QPlainTextEdit(_Document, qt.QPlainTextEdit):
    def appendPlainText(self, value):
        append = super().appendPlainText
        if self.isReadOnly():
            previous = self.source_document()
            if has_message((previous, value)):
                source = join_text("\n", (previous, value)) if previous else value
                self._set_plain_text(source, initial=lambda _: append(display(value)))
                return
        getattr(self, "_display_calls", {}).pop("document", None)
        append(display(value))


class _RichDocument(_Document):
    def setHtml(self, value):
        self._bind_document(super().setHtml, value)

    def setText(self, value):
        self._bind_document(super().setText, value)

    def append(self, value):
        getattr(self, "_display_calls", {}).pop("document", None)
        super().append(display(value))


class QTextEdit(_RichDocument, qt.QTextEdit):
    pass


class QTextBrowser(_RichDocument, qt.QTextBrowser):
    pass


class QGroupBox(_WidgetText, qt.QGroupBox):
    def __init__(self, *args, **options):
        if args and has_message(args[0]):
            super().__init__("", *args[1:], **options)
            self.setTitle(args[0])
        else:
            super().__init__(*args, **options)

    def setTitle(self, value):
        self._bind_text("setTitle", value)


class QProgressBar(_WidgetText, qt.QProgressBar):
    def setFormat(self, value):
        self._bind_text("setFormat", value)


class QProgressDialog(_WidgetText, qt.QProgressDialog):
    def __init__(self, *args, **options):
        super().__init__(*display(args), **options)

    def setLabelText(self, value):
        self._bind_text("setLabelText", value)

    def setCancelButtonText(self, value):
        self._bind_text("setCancelButtonText", value)


class _Number(_WidgetText):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._language_pending = False
        self._refresh_locale()
        _language().language_changed.connect(self._refresh_locale)
        self.editingFinished.connect(self._finish_language_change)

    def _editing(self):
        editor = self.lineEdit()
        return editor.hasFocus() and editor.isModified()

    def _refresh_locale(self):
        if self._editing():
            self._language_pending = True
            return
        self._apply_locale()

    def _refresh_display(self):
        # Qt also rewrites the editor when a translated suffix or prefix changes.
        if not self._editing():
            super()._refresh_display()

    def _finish_language_change(self):
        if self._language_pending:
            self._language_pending = False
            self._apply_locale()
            if hasattr(self, "_display_calls"):
                super()._refresh_display()

    def _apply_locale(self):
        language = _language().language
        locale = core.QLocale("ru_RU" if language == "ru" else "en_US")
        if locale != self.locale():
            with core.QSignalBlocker(self):
                self.setLocale(locale)

    def setPrefix(self, value):
        self._bind_text("setPrefix", value)

    def setSuffix(self, value):
        self._bind_text("setSuffix", value)

    def setSpecialValueText(self, value):
        self._bind_text("setSpecialValueText", value)


class QSpinBox(_Number, qt.QSpinBox):
    pass


class QDoubleSpinBox(_Number, qt.QDoubleSpinBox):
    pass


class QFormLayout(qt.QFormLayout):
    def addRow(self, *args):
        if len(args) == 2 and has_message(args[0]):
            label = QLabel(args[0])
            if isinstance(args[1], qt.QWidget):
                label.setBuddy(args[1])
            return super().addRow(label, args[1])
        return super().addRow(*args)


class QComboBox(_WidgetText, qt.QComboBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._item_messages = {}
        self._tracks_items = False

    def addItem(self, *args, **kwargs):
        row = self.count()
        super().addItem(*_caption_args(args), **kwargs)
        self._remember(row, args)

    def insertItem(self, row, *args, **kwargs):
        row = max(0, min(row, self.count()))
        super().insertItem(row, *_caption_args(args), **kwargs)
        self._remember(row, args)

    def addItems(self, values):
        self.insertItems(self.count(), values)

    def insertItems(self, row, values):
        values = list(values)
        row = max(0, min(row, self.count()))
        super().insertItems(row, display(values))
        for index, value in enumerate(values, row):
            if has_message(value):
                self._remember(index, (value,))

    def setItemText(self, row, value):
        super().setItemText(row, display(value))
        self._remember(row, (value,))

    def clear(self):
        super().clear()
        self._item_messages.clear()

    def _remember(self, row, args):
        index = self.model().index(row, self.modelColumn(), self.rootModelIndex())
        if not index.isValid() or not args:
            return
        item = core.QPersistentModelIndex(index)
        text = args[1] if isinstance(args[0], gui.QIcon) else args[0]
        if has_message(text):
            self._item_messages[item] = text
            if not self._tracks_items:
                _language().language_changed.connect(self._refresh_items)
                self._tracks_items = True
        else:
            self._item_messages.pop(item, None)

    def _refresh_items(self):
        edit = self.lineEdit().text() if self.isEditable() and self.lineEdit().isModified() else None
        with core.QSignalBlocker(self):
            for item, text in tuple(self._item_messages.items()):
                if item.isValid() and item.model() is self.model():
                    self.model().setData(core.QModelIndex(item), display(text), core.Qt.EditRole)
                else:
                    self._item_messages.pop(item, None)
            if edit is not None:
                self.setEditText(edit)


def _caption_args(args):
    if not args:
        return args
    index = 1 if isinstance(args[0], gui.QIcon) else 0
    return (*args[:index], display(args[index]), *args[index+1:])


class QTabWidget(_WidgetText, qt.QTabWidget):
    def setTabText(self, index, value):
        self._tab_caption(index, value, qt.QTabWidget.setTabText)

    def setTabToolTip(self, index, value):
        self._tab_caption(index, value, qt.QTabWidget.setTabToolTip)

    def addTab(self, page, *args):
        index = super().addTab(page, *_caption_args(args))
        self.setTabText(index, args[-1])
        return index

    def insertTab(self, index, page, *args):
        index = super().insertTab(index, page, *_caption_args(args))
        self.setTabText(index, args[-1])
        return index

    def removeTab(self, index):
        page = qt.QTabWidget.widget(self, index)
        if hasattr(self, "_display_calls"):
            for setter in (qt.QTabWidget.setTabText, qt.QTabWidget.setTabToolTip):
                self._display_calls.pop((page, setter), None)
        super().removeTab(index)

    def _tab_caption(self, index, value, setter):
        page = qt.QTabWidget.widget(self, index)
        if page is None:
            return
        def update(text):
            current = qt.QTabWidget.indexOf(self, page)
            if current >= 0:
                setter(self, current, text)
        _bind_call(self, (page, setter), update, value)


class QTableWidgetItem(qt.QTableWidgetItem):
    def __init__(self, *args):
        self._source_text = None
        self._source_tooltip = None
        super().__init__(*_caption_args(args))
        if args:
            self._source_text = args[1] if isinstance(args[0], gui.QIcon) else args[0]

    def setText(self, value):
        self._source_text = value
        super().setText(display(value))
        self._track_caption(value)

    def setToolTip(self, value):
        self._source_tooltip = value
        super().setToolTip(display(value))
        self._track_caption(value)

    def _track_caption(self, value):
        owner = self.tableWidget()
        if owner is not None and has_message(value) and hasattr(owner, "_track"):
            owner._track(self)

    def _has_caption(self):
        return has_message((self._source_text, self._source_tooltip))


class QTableWidget(_WidgetText, qt.QTableWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._display_items = {}
        self._tracks_items = False

    def _track(self, item):
        key = id(item)
        if key not in self._display_items:
            tracked = self._display_items
            self._display_items[key] = ref(item, lambda _: tracked.pop(key, None))
        if not self._tracks_items:
            _language().language_changed.connect(self._refresh_items)
            self._tracks_items = True

    def setItem(self, row, col, item):
        super().setItem(row, col, item)
        if isinstance(item, QTableWidgetItem) and item._has_caption():
            self._track(item)

    def setHorizontalHeaderItem(self, index, item):
        super().setHorizontalHeaderItem(index, item)
        if isinstance(item, QTableWidgetItem) and item._has_caption():
            self._track(item)

    def setHorizontalHeaderLabels(self, values):
        self._bind_text("setHorizontalHeaderLabels", values)

    def setVerticalHeaderLabels(self, values):
        self._bind_text("setVerticalHeaderLabels", values)

    def _refresh_items(self):
        enabled=self.updatesEnabled()
        self.setUpdatesEnabled(False)
        try:
            with core.QSignalBlocker(self):
                for key,reference in tuple(self._display_items.items()):
                    item=reference()
                    if item is not None and isValid(item) and item.tableWidget() is self:
                        if has_message(item._source_text):
                            value=display(item._source_text)
                            if item.text()!=value:qt.QTableWidgetItem.setText(item,value)
                        if has_message(item._source_tooltip):
                            value=display(item._source_tooltip)
                            if item.toolTip()!=value:qt.QTableWidgetItem.setToolTip(item,value)
                    else:self._display_items.pop(key,None)
        finally:self.setUpdatesEnabled(enabled)


class QListWidgetItem(qt.QListWidgetItem):
    def __init__(self, *args):
        index = 1 if args and isinstance(args[0], gui.QIcon) else 0
        self._source_text = args[index] if len(args) > index else None
        super().__init__(*_caption_args(args))

    def setText(self, value):
        self._source_text = value
        super().setText(display(value))


class QListWidget(_WidgetText, qt.QListWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _language().language_changed.connect(self._refresh_items)

    def addItem(self, value):
        super().addItem(QListWidgetItem(value) if isinstance(value, str) else value)

    def addItems(self, values):
        for value in values:
            self.addItem(value)

    def _refresh_items(self):
        with core.QSignalBlocker(self):
            for index in range(self.count()):
                item = self.item(index)
                source = getattr(item, "_source_text", None)
                if has_message(source):
                    qt.QListWidgetItem.setText(item, display(source))


class QTreeWidgetItem(qt.QTreeWidgetItem):
    def __init__(self, *args):
        self._text_columns = {}
        for part in args:
            if isinstance(part, (list, tuple)):
                self._text_columns.update(enumerate(part))
                break
        super().__init__(*display(args))

    def setText(self, column, value):
        self._text_columns[column] = value
        super().setText(column, display(value))


class QTreeWidget(_WidgetText, qt.QTreeWidget):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _language().language_changed.connect(self._refresh_items)

    def setHeaderLabels(self, values):
        self._bind_text("setHeaderLabels", values)

    def _refresh_items(self):
        with core.QSignalBlocker(self):
            cursor = qt.QTreeWidgetItemIterator(self)
            while (item := cursor.value()) is not None:
                for column, text in getattr(item, "_text_columns", {}).items():
                    if has_message(text):
                        qt.QTreeWidgetItem.setText(item, column, display(text))
                cursor += 1


class QMessageBox(_WidgetText, qt.QMessageBox):
    def __init__(self, *args, **kwargs):
        super().__init__(*display(args), **kwargs)

    def setText(self, value):
        self._bind_text("setText", value)

    def setInformativeText(self, value):
        self._bind_text("setInformativeText", value)

    def setDetailedText(self, value):
        self._bind_text("setDetailedText", value)

    def addButton(self, *args):
        return super().addButton(*display(args))


def _translated_dialog(owner, name):
    def invoke(*args, **kwargs):
        return getattr(owner, name)(*display(args), **{key: display(value) for key, value in kwargs.items()})
    return staticmethod(invoke)


for _name in ("warning", "critical", "information", "question", "about"):
    setattr(QMessageBox, _name, _translated_dialog(qt.QMessageBox, _name))


class QFileDialog(_WidgetText, qt.QFileDialog):
    getExistingDirectory = _translated_dialog(qt.QFileDialog, "getExistingDirectory")
    getOpenFileName = _translated_dialog(qt.QFileDialog, "getOpenFileName")
    getOpenFileNames = _translated_dialog(qt.QFileDialog, "getOpenFileNames")
    getSaveFileName = _translated_dialog(qt.QFileDialog, "getSaveFileName")


class QInputDialog(_WidgetText, qt.QInputDialog):
    def setLabelText(self, text):
        self._bind_text("setLabelText", text)

    def setOkButtonText(self, text):
        self._bind_text("setOkButtonText", text)

    def setCancelButtonText(self, text):
        self._bind_text("setCancelButtonText", text)

    getText = _translated_dialog(qt.QInputDialog, "getText")
    getMultiLineText = _translated_dialog(qt.QInputDialog, "getMultiLineText")
    getInt = _translated_dialog(qt.QInputDialog, "getInt")
    getDouble = _translated_dialog(qt.QInputDialog, "getDouble")

    @staticmethod
    def getItem(parent, title, label, items, current=0, editable=True,
                flags=core.Qt.WindowFlags(), inputMethodHints=core.Qt.ImhNone):
        if not has_message(items):
            return qt.QInputDialog.getItem(parent, display(title), display(label), items,
                                           current, editable, flags, inputMethodHints)
        # Qt's static dialog returns its display caption. The choices may be
        # keys used by the caller and different keys can share a translation.
        dialog = qt.QInputDialog(parent, flags)
        dialog.setWindowTitle(display(title))
        dialog.setLabelText(display(label))
        dialog.setComboBoxItems(display(items))
        dialog.setComboBoxEditable(editable)
        dialog.setInputMethodHints(inputMethodHints)
        combo = dialog.findChild(qt.QComboBox)
        combo.setCurrentIndex(current)
        if dialog.exec() != qt.QDialog.Accepted:
            return "", False
        index = combo.currentIndex()
        if index >= 0 and dialog.textValue() == combo.itemText(index):
            return items[index], True
        return dialog.textValue(), True


class QWizard(_WidgetText, qt.QWizard):
    def setButtonText(self, role, text):
        setter = lambda value: qt.QWizard.setButtonText(self, role, value)
        _bind_call(self, role, setter, text)


class QWizardPage(_WidgetText, qt.QWizardPage):
    def setTitle(self, value):
        self._bind_text("setTitle", value)

    def setSubTitle(self, value):
        self._bind_text("setSubTitle", value)


class QAction(gui.QAction):
    def __init__(self, *args, **kwargs):
        super().__init__(*_caption_args(args), **kwargs)
        index = 1 if args and isinstance(args[0], gui.QIcon) else 0
        if len(args) > index and has_message(args[index]):
            self.setText(args[index])

    def setText(self, value):
        _bind_call(self, "setText", super().setText, value)

    def _refresh_display(self):
        for setter, value in tuple(self._display_calls.values()):
            setter(display(value))
