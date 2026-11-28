"""S02 selection form only; deliberately has no client or filesystem reader."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget, QAbstractItemView, QTableWidget, QTableWidgetItem)
from .import_selection import ImportSelectionDraft, RULE_REFERENCE
from .platform_panel import label


def selection_table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


def fill_selection(widget, rows):
    widget.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, text in enumerate(values):
            item = QTableWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(text)
            widget.setItem(row, column, item)
    widget.resizeColumnsToContents()


class ImportSelectionPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.project_id = self.environment_kind = None
        self.draft = ImportSelectionDraft.build("FILES", [])
        layout = QVBoxLayout(self)
        self.scope_label = label()
        layout.addWidget(self.scope_label)
        layout.addWidget(label(
            "Черновик выбора на Ubuntu. Выбранный путь ещё не зарегистрирован как source handle. "
            "Проверка ниже использует только имя; scan/hash/reader/metadata/import NOT_RUN. " + RULE_REFERENCE))
        bar = QHBoxLayout()
        self.kind = QComboBox()
        for title, value in (("Файлы", "FILES"), ("Папка", "FOLDER"), ("Реестр", "REGISTRY")):
            self.kind.addItem(title, value)
        self.choose_button = QPushButton("Выбрать на Ubuntu…")
        self.choose_button.clicked.connect(self.choose)
        self.clear_button = QPushButton("Очистить выбор")
        self.clear_button.clicked.connect(lambda:self.paths.clear())
        for widget in (self.kind, self.choose_button, self.clear_button):
            bar.addWidget(widget)
        layout.addLayout(bar)
        self.paths = QPlainTextEdit()
        self.paths.setPlaceholderText("Абсолютные Ubuntu paths, по одному на строку. Это черновик, не source handles.")
        self.paths.setMaximumHeight(150)
        self.paths.textChanged.connect(self._preview)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        layout.addWidget(self.paths)
        self.summary = label()
        layout.addWidget(self.summary)
        self.rows = selection_table(["Выбранный literal path", "Предварительный статус", "Причина / граница"])
        layout.addWidget(self.rows, 1)
        self.stages = label(
            "Enumeration: NOT_RUN · file checksum: NOT_RUN · CZI reader: NOT_RUN · "
            "source registration: NOT_RUN · XML/metadata: NOT_RUN. Bytes/files progress: NOT_PROVIDED.")
        layout.addWidget(self.stages)
        self.start_button = QPushButton("Начать импорт")
        self.start_button.setEnabled(False)
        self.start_button.setToolTip("IMPORT_COMMAND_ADAPTER_NOT_CONNECTED: T09 import/source-handle/job contract ещё не подключён.")
        layout.addWidget(self.start_button)
        self.set_scope(None, None)
        self._preview()

    def set_scope(self, project_id, environment_kind):
        if (project_id, environment_kind) != (self.project_id, self.environment_kind):
            self.project_id, self.environment_kind = project_id, environment_kind
            self.paths.clear()
        self.scope_label.setText(
            f"Project: {project_id if project_id is not None else 'NOT_SELECTED'}; "
            f"namespace: {environment_kind if environment_kind is not None else 'NOT_CONFIRMED'}. "
            "Смена области очищает прежний выбор. Biological n/ожидаемый состав из путей не выводятся.")

    def _kind_changed(self, *_):
        self.paths.clear()
        self._preview()

    def choose(self):
        kind = self.kind.currentData()
        if kind == "FILES":
            paths, _ = QFileDialog.getOpenFileNames(self, "Выбрать CZI — только черновик", "", "Все файлы (*)")
        elif kind == "FOLDER":
            path = QFileDialog.getExistingDirectory(self, "Папка будущего импорта — без сканирования")
            paths = [path] if path else []
        else:
            path, _ = QFileDialog.getOpenFileName(self, "Реестр будущего импорта — формат ещё не прочитан", "", "Все файлы (*)")
            paths = [path] if path else []
        if paths:
            # QFileDialog may return newline-bearing POSIX filenames; do not reinterpret them as extra paths.
            if any("\n" in path or "\r" in path for path in paths):
                self.summary.setText("UNREPRESENTABLE_PATH: выбранное имя содержит перевод строки; прежний черновик сохранён.")
                return
            self.paths.setPlainText("\n".join(paths))

    def _preview(self):
        # Preserve nonblank literal lines, including leading/trailing spaces; never normalize or resolve.
        paths = [line for line in self.paths.toPlainText().split("\n") if line.strip()]
        self.draft = ImportSelectionDraft.build(self.kind.currentData(), paths)
        fill_selection(self.rows, [(r.original_path, r.state, r.reason) for r in self.draft.rows])
        if self.draft.error:
            self.summary.setText(self.draft.error + " Scan/read/registration не выполнены.")
        elif not paths:
            self.summary.setText("Выбор пуст; это не проверенный пустой импорт или отсутствие CZI в папке.")
        elif self.draft.kind == "FILES":
            candidate = sum(r.state == "FILENAME_CANDIDATE" for r in self.draft.rows)
            self.summary.setText(
                f"По имени кандидатов {candidate} из {len(self.draft.rows)} выбранных строк. "
                "Исключённые/повторные/некорректные строки сохранены с причиной. "
                "Фактический ожидаемый состав, bytes и reader coverage NOT_PROVIDED.")
        else:
            self.summary.setText(
                "Выбран root; содержимое/фактические CZI и исключения NOT_PROVIDED. "
                "Имя папки/реестра не является результатом enumeration.")
        self.start_button.setEnabled(False)
