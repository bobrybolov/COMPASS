"""Locate a saved release and open its verified HTML and PDF documents."""
from os.path import expanduser
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialogButtonBox, QHBoxLayout, QVBoxLayout
from .analysis_file_dialogs import directory
from .qt_text import QDialog, QFileDialog, QLineEdit, QPushButton
from .ui_text import ui


def choose_edition(parent, last=''):
    dialog = QDialog(parent)
    dialog.setObjectName('chooseArticleEdition')
    dialog.setWindowTitle(ui('Открыть сохранённый выпуск'))
    layout = QVBoxLayout(dialog)
    line = QHBoxLayout()
    layout.addLayout(line)
    # A path on a shared volume can arrive as hundreds of key events over VNC.
    # Resolve it once in the verification worker, after the user accepts the path.
    location = QLineEdit(str(last or ''), dialog)
    location.setObjectName('articleEditionLocation')
    location.setPlaceholderText('…/edition-…/publication.json')
    line.addWidget(location, 1)
    browse = QPushButton(ui('Выбрать папку…'), dialog)
    browse.setObjectName('browseArticleEdition')
    browse.setAutoDefault(False)
    line.addWidget(browse)
    buttons = QDialogButtonBox(dialog)
    open_button = QPushButton(ui('Открыть'), dialog)
    buttons.addButton(open_button, QDialogButtonBox.AcceptRole)
    buttons.addButton(QPushButton(ui('Отмена'), dialog), QDialogButtonBox.RejectRole)
    layout.addWidget(buttons)
    def select_directory():
        chosen = directory(dialog, ui('Открыть сохранённый выпуск'), last or None)
        if chosen:
            location.setText(chosen)
            dialog.accept()
    def focus_location():
        location.setFocus()
        location.selectAll()
    browse.clicked.connect(select_directory)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    open_button.setEnabled(bool(location.text().strip()))
    open_button.setDefault(True)
    location.textChanged.connect(lambda value: open_button.setEnabled(bool(value.strip())))
    shortcut = QShortcut(QKeySequence('Ctrl+L'), dialog)
    shortcut.activated.connect(focus_location)
    focus_location()
    dialog.resize(620, dialog.sizeHint().height())
    try:
        if dialog.exec() == QDialog.Accepted and location.text().strip():
            path = Path(expanduser(location.text().strip()))
            return path.parent if path.name == 'publication.json' else path
    finally:
        dialog.deleteLater()
    return None


def open_document(parent,url,kind,scope):
    dlg=QDialog(parent)
    dlg.setAttribute(Qt.WA_DeleteOnClose)
    dlg.setWindowTitle(str(scope)+' · '+kind.upper())
    dlg.resize(940,710)
    layout=QVBoxLayout(dlg)
    if kind=='pdf':
        try:
            from PySide6.QtPdf import QPdfDocument
            from PySide6.QtPdfWidgets import QPdfView
        except ImportError:
            dlg.deleteLater()
            return None
        viewer=QPdfView(dlg)
        # The view must finish destruction before closing the document can emit statusChanged.
        document=QPdfDocument(dlg)
        if document.load(url.toLocalFile())!=QPdfDocument.Error.None_:
            dlg.deleteLater()
            return None
        viewer.setDocument(document)
        viewer.setPageMode(QPdfView.PageMode.MultiPage)
        viewer.setZoomMode(QPdfView.ZoomMode.FitToWidth)
    else:
        from .analysis_plots import browser
        viewer=browser(dlg,lambda _:None)
        if not hasattr(viewer,'load'):
            dlg.deleteLater()
            return None
        def save_download(request):
            name=Path(request.suggestedFileName()).name
            selected,_=QFileDialog.getSaveFileName(dlg,ui('Сохранить результат…'),name)
            if selected:
                target=Path(selected)
                request.setDownloadDirectory(str(target.parent))
                request.setDownloadFileName(target.name)
                request.accept()
        viewer.offline_profile.downloadRequested.connect(save_download)
        viewer.load(url)
    layout.addWidget(viewer)
    footer=QDialogButtonBox(dlg)
    close=QPushButton(ui('Закрыть'),dlg)
    close.setObjectName('closeArticleDocument')
    close.setAutoDefault(False)
    footer.addButton(close,QDialogButtonBox.RejectRole)
    if kind!='pdf':
        back=QPushButton(ui('Назад'),dlg)
        back.setObjectName('articleDocumentBack')
        back.setAutoDefault(False)
        back.setEnabled(False)
        footer.addButton(back,QDialogButtonBox.ActionRole)
        action=viewer.page().action(viewer.page().WebAction.Back)
        back.setEnabled(action.isEnabled())
        back.clicked.connect(action.trigger)
        action.enabledChanged.connect(back.setEnabled)
    footer.rejected.connect(dlg.reject)
    layout.addWidget(footer)
    shortcut=QShortcut(QKeySequence.Close,dlg)
    shortcut.setContext(Qt.WidgetWithChildrenShortcut)
    shortcut.activated.connect(dlg.reject)
    dlg.document_view=viewer
    dlg.open()
    return dlg
