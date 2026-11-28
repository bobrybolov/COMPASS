"""Structured metadata-only native preparation form; no network or worker actions."""
from PySide6.QtCore import Signal, QSignalBlocker
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLineEdit, QPushButton,
    QHeaderView, QScrollArea, QTableWidget, QTabWidget, QVBoxLayout, QWidget)
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from .native_plane_preparation_form_model import (
    FIELDS, SELECTOR_AXES, NativePreparationFormError, fields_from_request,
    request_from_fields, source_values)
from .native_scalar_panel import table, fill
from .platform_panel import label


class NativePlanePreparationForm(QWidget):
    requestChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.source_plan = self.request = None
        self.inputs, self.selector_rows = {}, []
        self._updating, self._editable = False, True
        layout = QVBoxLayout(self)
        self.status_label = label("Выберите исходный план и задайте все параметры явно.")
        layout.addWidget(self.status_label)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.source_table = table(["Сохранённое исходное поле", "Точное значение"])
        self.tabs.addTab(self.source_table, "Источник")
        for section in ("Задача", "Reader", "Лимиты"):
            page = QWidget()
            form = QFormLayout(page)
            if section == "Reader":
                form.addRow(label("Reader pins задаются целиком; installed-file identity не является научной квалификацией."))
            if section == "Лимиты":
                form.addRow(label("Лимиты только объявлены. Ресурсный допуск и observed caps здесь не предоставляются."))
            for field in (field for field in FIELDS if field.section == section):
                edit = QLineEdit()
                edit.setMaxLength(2**31-1)
                edit.setPlaceholderText("Не предоставлено — требуется явное целое" if field.integer else "Не предоставлено")
                edit.setAccessibleName(field.title)
                edit.setToolTip(field.key)
                edit.textChanged.connect(self._changed)
                self.inputs[field.key] = edit
                form.addRow(field.title, edit)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.tabs.addTab(scroll, section)
        page = QWidget()
        part = QVBoxLayout(page)
        part.addWidget(label("Укажите каждую присутствующую nonspatial native ось, включая singleton. "
            "Пустая ось/индекс не равны 0. XML Id/имя не задаёт C/S; отсутствующие оси не добавляются."))
        self.selector_table = QTableWidget(0, 3)
        self.selector_table.setHorizontalHeaderLabels(["Native ось", "Явный целый индекс", ""])
        self.selector_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.selector_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.selector_table.horizontalHeader().setStretchLastSection(True)
        self.selector_table.setSortingEnabled(False)
        self.selector_table.setMinimumHeight(180)
        part.addWidget(self.selector_table)
        self.add_axis_button = QPushButton("Добавить native ось")
        self.add_axis_button.clicked.connect(lambda:self.add_selector())
        part.addWidget(self.add_axis_button)
        self.tabs.insertTab(2, page, "Индексы")
        self._changed()

    def set_editable(self, editable):
        self._editable = editable
        for edit in self.inputs.values():
            edit.setReadOnly(not editable)
        self.selector_table.setEnabled(editable)
        self.add_axis_button.setEnabled(editable)

    def add_selector(self, axis=None, value=""):
        combo = QComboBox()
        combo.addItem("Выберите ось", None)
        for key in sorted(SELECTOR_AXES):
            combo.addItem(key, key)
        value_input = QLineEdit()
        value_input.setMaxLength(2**31-1)
        value_input.setPlaceholderText("Индекс не предоставлен")
        value_input.setAccessibleName("Явный native индекс")
        remove = QPushButton("Удалить ось")
        entry = (combo, value_input, remove)
        row = self.selector_table.rowCount()
        self.selector_rows.append(entry)
        self.selector_table.insertRow(row)
        for column, widget in enumerate(entry):
            self.selector_table.setCellWidget(row, column, widget)
        if axis is not None:
            combo.setCurrentIndex(combo.findData(axis))
        value_input.setText(value)
        combo.currentIndexChanged.connect(self._changed)
        value_input.textChanged.connect(self._changed)
        remove.clicked.connect(lambda _checked=False, entry=entry:self.remove_selector(entry))
        self._changed()

    def remove_selector(self, entry):
        if not self._editable:
            return
        row = next((i for i, candidate in enumerate(self.selector_rows) if candidate is entry), None)
        if row is not None:
            self.selector_rows.pop(row)
            self.selector_table.removeRow(row)
            self._changed()

    def bind_source(self, source_plan):
        source = None if source_plan is None else DeclaredBytePlan.from_dict(source_plan.to_dict())
        self._updating = True
        try:
            self.source_plan = source
            for edit in self.inputs.values():
                with QSignalBlocker(edit):
                    edit.clear()
            self.selector_rows.clear()
            self.selector_table.setRowCount(0)
            titles = dict(namespace_id="Проект приложения", source_fingerprint="Fingerprint протоколов",
                expected_registry_revision="Редакция реестра", expected_manifest_revision="Манифест деклараций",
                source_directory="Объявленный корневой каталог", chunk_bytes="Объявленный размер byte chunk",
                max_file_bytes="Объявленный предел файла (байт)", environment_kind="Среда",
                source_revision_id="Редакция декларации файла")
            rows = ()
            if source is not None:
                data = source.to_dict()
                rows = (("Биологический проект", data["project_id"]),
                        ("Файл декларации", data["source_record"]["relative_path"]),
                        ("SHA256 исходного плана", source.plan_sha256)) + tuple(
                    (titles[key], str(value)) for key, value in source_values(source).items())
            fill(self.source_table, rows)
        finally:
            self._updating = False
        self._changed()

    def load_request(self, request):
        values, rows = fields_from_request(self.source_plan, request)
        self._updating = True
        try:
            for key, text in values.items():
                self.inputs[key].setText(text)
            self.selector_rows.clear()
            self.selector_table.setRowCount(0)
            for axis, text in rows:
                self.add_selector(axis, text)
        finally:
            self._updating = False
        self._changed()

    def _changed(self, *_):
        if self._updating:
            return
        try:
            self.request = request_from_fields(self.source_plan,
                {key:edit.text() for key, edit in self.inputs.items()},
                tuple((combo.currentData(), edit.text()) for combo, edit, _ in self.selector_rows))
        except (NativePreparationFormError, ValueError, TypeError, KeyError) as error:
            self.request = None
            self.status_label.setText(str(error))
            self.status_label.setToolTip(getattr(error, "code", "UI_NATIVE_FORM_INVALID"))
            self.requestChanged.emit("")
            return
        self.status_label.setText("Поля заполнены. Можно подготовить только metadata-черновик; запуск и admission не выполняются.")
        self.status_label.setToolTip("")
        self.requestChanged.emit(self.request.data_json)
