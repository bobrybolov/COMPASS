"""S02 read-only declared sources/selectors and separate P01 definitions."""
import json
from compass_czi63x.contracts import canonical
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from .async_calls import AsyncCalls
from .context import ContextHistory, NavigationContext
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .metadata_dictionary_panel import MetadataDictionaryPanel
from .import_selection_panel import ImportSelectionPanel
from .byte_check_panel import ByteCheckPanel
from .import_selection_history_panel import ImportSelectionHistoryPanel
from .selected_input_observation_panel import SelectedInputObservationPanel
from .source_inventory import SourceInventoryView, project_scope
from .status_labels import environment_text
from .record_pages import RecordPages
from .source_declaration_card import SourceDeclarationCard
from .native_preparation_source import NativePreparationSourceRequest


def label(text=""):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    return item


def table(headers):
    item = QTableWidget(0, len(headers))
    item.setHorizontalHeaderLabels(headers)
    item.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    item.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    item.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    return item


def fill(widget, rows):
    widget.clearSelection()
    widget.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            text = str(value) if value is not None else "Не предоставлено [null]"
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            widget.setItem(row, column, item)
    widget.resizeColumnsToContents()


class SourceInventoryPanel(QWidget):
    navigateRequested = Signal(object)
    contextChanged = Signal(object)
    sourceArtifactsRequested = Signal(str, str)
    nativePreparationRequested = Signal(object)
    copySelectionRequested = Signal(object)
    sourcePublicationRequested = Signal(object, str)

    def __init__(self, client, *, expected_fingerprint, expected_project_id,
                 history=None, autoload=False, parent=None):
        super().__init__(parent)
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S02"))
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.projects_snapshot = None
        self.inventory_view = None
        self.busy = False
        self.closed = False
        self.phase = "NOT_LOADED"
        self.last_error = None
        self._serial = 0
        self._active = None
        self._selected_selector = None
        self._scope_project = None
        layout = QVBoxLayout(self)
        layout.addWidget(label("Импорт и metadata — регистрация источников и чтение при capture"))
        self.state_label = label("Реестр ещё не прочитан.")
        self.environment_label = label("Среда source inventory неизвестна.")
        self.summary_label = label("Ожидаемый/зарегистрированный состав неизвестен.")
        for item in (self.state_label, self.environment_label, self.summary_label):
            layout.addWidget(item)
        bar = QHBoxLayout()
        self.project_combo = QComboBox()
        self.project_combo.addItem("Выберите зарегистрированный проект", None)
        self.project_combo.currentIndexChanged.connect(self._project_changed)
        self.refresh_button = QPushButton("Обновить реестр источников")
        self.refresh_button.clicked.connect(self.refresh)
        self.import_button = QPushButton("Импортировать CZI")
        self.preview_button = QPushButton("Открыть изображения")
        for button in (self.import_button, self.preview_button):
            button.setEnabled(False)
            button.setToolTip("T09 reader/verified import и binary viewer ещё не подключены.")
        self.source_artifacts_button = QPushButton("Проверить сохранённые отчёты")
        self.source_artifacts_button.clicked.connect(self.open_source_artifacts)
        self.ranking_button = QPushButton("Перейти к характеристикам")
        self.ranking_button.clicked.connect(self.open_ranking_context)
        self.ranking_button.setToolTip("Только контекст S03; расчёт рейтинга и чтение изображения не запускаются.")
        for item in (self.project_combo, self.refresh_button, self.import_button, self.preview_button, self.source_artifacts_button, self.ranking_button):
            bar.addWidget(item)
        layout.addLayout(bar)
        outer = QTabWidget()
        self.publication_tabs = outer
        layout.addWidget(outer, 1)
        declarations = QWidget()
        declaration_layout = QVBoxLayout(declarations)
        declaration_layout.addWidget(label(
            "Декларация ID/path/size/mtime/hash не означает прочитанные bytes. "
            "Доказательства чтения при capture не устанавливают current freshness; scientific_execution=NOT_RUN. "
            "Фильтр будущего импорта: .czi/63x без учёта регистра, исключая имена с префиксом ._. "
            "Текущий список деклараций не фильтруется и не выдаётся за сканирование."))
        inventories = QTabWidget()
        declaration_layout.addWidget(inventories, 1)
        self.sources = table(["Source revision", "Registry ID", "Relative path", "Bytes — декларация/capture",
                              "mtime_ns — декларация/capture", "Read status", "SHA256 — декларация/capture",
                              "Read receipt", "Reason"])
        self.sources.itemSelectionChanged.connect(self._source_selected)
        source_keys = ("id", "registry_id", "relative_path", "size_bytes", "mtime_ns",
                       "read_status", "content_sha256", "read_receipt_id", "reason_code")
        self.source_pages = RecordPages(self.sources, render=lambda d: tuple(d[k] for k in source_keys),
            inventory_note="Read-at-capture status — по активному списку; current freshness NOT_REVALIDATED.",
            empty_note="Активный список source revisions пуст; это не empty image, biological n или proof полноты.")
        self.source_pages.pageChanged.connect(self._source_selected)
        source_page = QWidget()
        source_layout = QVBoxLayout(source_page)
        source_layout.addWidget(self.source_pages, 1)
        self.source_card = SourceDeclarationCard()
        source_layout.addWidget(self.source_card)
        self.publication_button = QPushButton("Публикация чтения / квитанция")
        self.publication_button.clicked.connect(self.open_source_publication)
        source_layout.addWidget(self.publication_button)
        inventories.addTab(source_page, "Источники")
        selectors_page = QWidget()
        selector_layout = QVBoxLayout(selectors_page)
        self.selectors = table(["Selector ID", "Source revision", "Все non-spatial selectors",
                               "Source-Z (декларация)", "Environment"])
        self.selectors.setMaximumHeight(200)
        self.selectors.itemSelectionChanged.connect(self._selector_selected)
        self.selector_pages = RecordPages(self.selectors, render=lambda d: (
            d["id"], d["source_revision_id"], json.dumps(d["selectors"], ensure_ascii=False),
            json.dumps(d["source_z_indices"]), d["environment_kind"]))
        self.selector_pages.pageChanged.connect(self._selector_selected)
        selector_layout.addWidget(self.selector_pages)
        selector_bar = QHBoxLayout()
        self.source_z_combo, self.target_combo = QComboBox(), QComboBox()
        self.source_z_combo.addItem("Source-Z не выбран", None)
        self.target_combo.addItem("Target не выбран", None)
        self.target_combo.currentIndexChanged.connect(self._controls)
        self.open_context_button = QPushButton("Открыть контекст selector в S07")
        self.open_context_button.clicked.connect(self.open_selector_context)
        for item in (self.source_z_combo, self.target_combo, self.open_context_button):
            selector_bar.addWidget(item)
        selector_layout.addLayout(selector_bar)
        facts = QTabWidget()
        selector_layout.addWidget(facts, 1)
        self.axes = table(["Binary axis", "Start inclusive", "End exclusive", "Non-spatial index"])
        self.mapping = table(["Target", "Заявленный статус", "C index из декларации", "Metadata ref", "Reason"])
        facts.addTab(self.axes, "Именованные диапазоны")
        facts.addTab(self.mapping, "Channel mapping из декларации")
        selector_layout.addWidget(label(
            "Физические координаты/scale µm этим DTO не предоставлены. Source-Z — исходные "
            "приобретённые индексы, не ordinal positions; unit/scale из словаря не подставляются. "
            "Открытие контекста не читает изображение и не создаёт scientific generation."))
        inventories.addTab(selectors_page, "Selectors и соответствие каналов")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(180)
        declaration_layout.addWidget(self.details)
        outer.addTab(declarations, "Источники — регистрация/capture")
        self.byte_check = ByteCheckPanel(
            client, expected_namespace_id=expected_project_id, expected_fingerprint=expected_fingerprint)
        self.byte_check.jobOpenRequested.connect(self.open_byte_job)
        self.byte_check.nativePreparationRequested.connect(self.open_native_preparation)
        outer.addTab(self.byte_check, "Проверка байтов файла")
        self.import_draft = ImportSelectionPanel()
        outer.addTab(self.import_draft, "Выбор импорта — черновик")
        self.saved_selections = ImportSelectionHistoryPanel(client,draft=self.import_draft,
            expected_fingerprint=expected_fingerprint,expected_namespace_id=expected_project_id)
        outer.addTab(self.saved_selections, "Сохранённый выбор")
        self.selected_input_observation = SelectedInputObservationPanel(
            client, namespace_id=expected_project_id, expected_fingerprint=expected_fingerprint,
            history=self.history)
        self.saved_selections.observationRequested.connect(self.open_selected_input_observation)
        self.selected_input_observation.copySelectionRequested.connect(self.copySelectionRequested.emit)
        outer.addTab(self.selected_input_observation, "Сведения о выбранных файлах")
        self.dictionary = MetadataDictionaryPanel(
            client, expected_fingerprint=expected_fingerprint, expected_project_id=expected_project_id)
        outer.addTab(self.dictionary, "Словарь P01 — DOCUMENT_ONLY")
        layout.addWidget(label(
            "Фактические 76 значений/XML, correction/mapping commands, progress/bytes reader и "
            "preview не подключены. Отсутствующий XML не объявляется пустым; defaults каналов/"
            "единиц/Z не создаются. Полная реализация T09/T10 и их gates остаются отдельными."))
        self._controls()
        if autoload:
            self.refresh()

    def open_selected_input_observation(self, saved, selection_id):
        if self.closed or self.busy or self.history.current.screen_id != "S02":
            return
        current = self.saved_selections.observation_selection()
        if current is None or current[1] != selection_id or current[0].snapshot != saved.snapshot:
            return
        panel = self.selected_input_observation
        panel.set_saved_selection(saved, selection_id)
        self.publication_tabs.setCurrentWidget(panel)
        panel.observe()

    def open_native_preparation(self, plan):
        try:
            request = NativePreparationSourceRequest.capture(plan)
            source = request.source_plan.to_dict()
            selected = self.source_pages.selected_record()
            if (self.history.current.screen_id != "S02" or self.busy or self.last_error is not None
                    or self.inventory_view is None or selected is None or self.byte_check.draft is None
                    or self.history.current.project_id != source["project_id"]
                    or selected.to_dict() != source["source_record"]
                    or self.inventory_view.snapshot.revision != source["registry_revision"]
                    or self.inventory_view.snapshot.data["source_manifest_revision"] != source["source_manifest_revision"]
                    or self.byte_check.draft.to_dict() != source
                    or not self.byte_check.native_prepare_button.isEnabled()):
                raise ValueError("selected source or current local plan differs")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.state_label.setText("Текущий выбранный план файла не подтверждён; переход не выполнен.")
            self.state_label.setToolTip(getattr(error, "code", "UI_NATIVE_HANDOFF_INVALID"))
            return
        self.nativePreparationRequested.emit(request)

    def _controls(self, *_):
        self.source_pages.set_busy(self.busy)
        self.selector_pages.set_busy(self.busy)
        self.refresh_button.setEnabled(not self.busy)
        self.project_combo.setEnabled(not self.busy)
        selected = self._selected_selector
        allowed = selected is not None and self.inventory_view is not None and not self.busy and self.phase != "ERROR"
        if allowed:
            data = selected.to_dict()
            allowed = self.inventory_view.snapshot.data["project_id"] == self.history.current.project_id
            target = self.target_combo.currentData()
            if target is not None:
                allowed = allowed and data["channel_mapping"][target]["status"] == "RESOLVED"
        self.open_context_button.setEnabled(bool(allowed))
        project_current=bool(self.inventory_view is not None and not self.busy and self.phase!="ERROR"
            and self.history.current.project_id is not None
            and self.inventory_view.snapshot.data["project_id"]==self.history.current.project_id)
        self.ranking_button.setEnabled(project_current and (selected is None or bool(allowed)))
        source = self.source_pages.selected_record()
        self.source_card.bind(self.inventory_view, source,
            project_id=self.history.current.project_id,
            confirmed=not self.busy and self.last_error is None
                and self.phase in {"DECLARED_NOT_READER_VERIFIED", "DECLARED_WITH_VERIFIED_READ_RECEIPTS", "STALE_CONTEXT"})
        self.publication_button.setEnabled(bool(source is not None and self.inventory_view is not None
            and not self.busy and not self.closed and self.last_error is None
            and self.phase in {"DECLARED_NOT_READER_VERIFIED","DECLARED_WITH_VERIFIED_READ_RECEIPTS","STALE_CONTEXT"}
            and self.project_combo.currentData()==self.history.current.project_id
            and self.inventory_view.snapshot.data["project_id"]==self.history.current.project_id))
        self.source_artifacts_button.setEnabled(bool(
            source is not None and self.inventory_view is not None and not self.busy and self.phase != "ERROR"
            and self.inventory_view.snapshot.data["project_id"] == self.history.current.project_id))

    def _clear_scope(self):
        self.selected_input_observation.navigation_changed()
        self.byte_check.clear_scope()
        self.import_draft.set_scope(self.history.current.project_id, None)
        self.saved_selections.set_project(self.history.current.project_id)
        self.inventory_view = None
        self._selected_selector = None
        self.source_pages.set_records((), reset=True)
        self.selector_pages.set_records((), reset=True)
        for widget in (self.axes, self.mapping):
            fill(widget, [])
        self.source_z_combo.clear()
        self.source_z_combo.addItem("Source-Z не выбран", None)
        self.target_combo.clear()
        self.target_combo.addItem("Target не выбран", None)
        self.environment_label.setText("Среда source inventory ещё не подтверждена.")
        self.summary_label.setText("Для нового project-context подтверждённого source inventory пока нет.")
        self.details.clear()

    def refresh(self):
        if self.closed:
            return
        self.selected_input_observation.navigation_changed()
        self.byte_check.clear_scope()
        project_id = self.history.current.project_id
        if project_id != self._scope_project:
            self._scope_project = project_id
            self._clear_scope()
        self._serial += 1
        token = (self._serial, self.history.begin_request("source-inventory"))
        self._active, self.busy, self.phase, self.last_error = token, True, "LOADING", None
        self.state_label.setText("Чтение source inventory…" +
                                (" Показаны последние подтверждённые декларации."
                                 if self.inventory_view else ""))
        self._controls()
        def current():
            return (not self.closed and self._active == token and self.history.accepts(token[1])
                and self.history.current.project_id == project_id)
        self.calls.submit(token, lambda: self._read(project_id, selection_guard=current))
        if self.dictionary.view is None and not self.dictionary.busy:
            self.dictionary.refresh()

    def _read(self, project_id, *, selection_guard=None):
        def guard():
            if selection_guard is not None and not selection_guard():
                raise ClientError("UI_SOURCE_INVENTORY_READ_REVOKED",
                    "Source inventory context отозван до/после HTTP.")
        guard()
        projects = self.client.snapshot("/v1/projects", force=True)
        guard()
        records = project_scope(projects)
        if project_id not in {x["id"] for x in records}:
            return projects, None
        guard()
        snapshot = self.client.snapshot(f"/v1/projects/{quote(project_id, safe='')}/sources", force=True)
        guard()
        if snapshot.revision != projects.revision:
            raise ClientError("UI_SNAPSHOT_CONFLICT", "Реестр изменился между запросами; обновите snapshot.")
        view = SourceInventoryView.parse(
            snapshot, project_id=project_id, environment_kind=projects.environment_kind)
        return projects, view

    def _project_changed(self, *_):
        project_id = self.project_combo.currentData()
        if project_id != self.history.current.project_id:
            context = self.history.navigate("S02", project_id=project_id)
            self.contextChanged.emit(context)
        self.refresh()

    def _done(self, token, value):
        if self.closed or token != self._active:
            return
        self.busy = False
        if not self.history.accepts(token[1]):
            self._controls()
            return
        self.projects_snapshot, self.inventory_view = value
        self._render()
        self._controls()

    def _failed(self, token, error):
        if self.closed or token != self._active:
            return
        self.busy = False
        if not self.history.accepts(token[1]):
            self._controls()
            return
        self.byte_check.clear_scope()
        self.last_error, self.phase = error, "ERROR"
        view = ErrorPresentation.from_error(error)
        self.state_label.setText(view.heading + (
            " Показан последний подтверждённый inventory этого проекта." if self.inventory_view else ""))
        self.details.setPlainText(view.details)
        self._controls()

    def _render(self):
        current = self.history.current.project_id
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        self.project_combo.addItem("Выберите зарегистрированный проект", None)
        for project in self.projects_snapshot.data["items"]:
            self.project_combo.addItem(f"{project['title']} [{project['id']}]", project["id"])
        index = self.project_combo.findData(current)
        self.project_combo.setCurrentIndex(index if index >= 0 else 0)
        self.project_combo.blockSignals(False)
        self._selected_selector = None
        if self.inventory_view is None:
            self._clear_scope()
            self.phase = "NO_PROJECT" if current is None else "PROJECT_NOT_REGISTERED"
            self.summary_label.setText("Source inventory не запрошен: проект не выбран или не зарегистрирован.")
            self.state_label.setText("Выберите проект из реестра." if current is None
                                     else "PROJECT_NOT_REGISTERED: проект отсутствует в текущем реестре.")
            return
        view = self.inventory_view
        data = view.snapshot.data
        self.phase = data["registration_status"]
        self.byte_check.set_scope(
            view, project_id=current, environment_kind=view.snapshot.environment_kind,
            registry_revision=self.projects_snapshot.revision)
        self.import_draft.set_scope(current, view.snapshot.environment_kind)
        self.environment_label.setText(environment_text(view.snapshot.environment_kind))
        scope = "известен по регистрации" if data["expected_scope_known"] else "не установлен"
        self.summary_label.setText(
            f"Деклараций источников: {len(view.sources)}; selectors: {len(view.selectors)}; "
            f"ожидаемый состав: {scope}. Manifest: {data['source_manifest_revision'] or 'не зарегистрирован'}. "
            + view.read_evidence_text + " Текущая свежесть NOT_REVALIDATED; scientific execution NOT_RUN.")
        self.state_label.setText(
            "Активные источники не зарегистрированы; сведения о чтении набора NOT_VERIFIED."
            if self.phase == "NOT_REGISTERED" else
            "Сервер сообщает исторические read receipts при capture; current freshness не проверена."
            if self.phase == "DECLARED_WITH_VERIFIED_READ_RECEIPTS" else
            "Получены DECLARED_NOT_READER_VERIFIED записи; чтение при capture не подтверждено.")
        if (self.history.current.scene_id is not None and
                self.history.current.scene_id not in {x.to_dict()["id"] for x in view.selectors}):
            self.phase = "STALE_CONTEXT"
            self.state_label.setText(
                self.state_label.text() + " Прежний scene-context отсутствует в активном manifest; "
                "выберите актуальный selector. Старый контекст не присвоен новой source revision.")
        self.source_pages.set_records(view.sources)
        self.selector_pages.set_records(view.selectors)
        fill(self.axes, [])
        fill(self.mapping, [])
        self.source_z_combo.clear()
        self.source_z_combo.addItem("Source-Z не выбран", None)
        self.target_combo.clear()
        self.target_combo.addItem("Target не выбран", None)
        self.details.setPlainText(
            view.read_evidence_text+" Receipt ID отображается без повторного аудита его содержимого; "
            "публикация/receipt-navigation не подключены. Current raw freshness NOT_REVALIDATED; "
            "XML/MetadataObservation этим inventory API не предоставлены.")

    def _source_selected(self):
        record = self.source_pages.selected_record()
        self.byte_check.set_source(
            record.to_dict()["id"] if self.inventory_view is not None and record is not None
            and not self.busy and self.phase != "ERROR" else None)
        if self.inventory_view is not None and record is not None:
            raw = record.to_dict()
            scope = ("VERIFIED при capture: size/mtime/hash/reader/receipt — историческая запись."
                     if raw["read_status"] == "VERIFIED" else
                     "Заявленная/неподтверждённая source revision ["+raw["read_status"]+"].")
            self.details.setPlainText(scope+" Current raw freshness NOT_REVALIDATED; "
                "receipt integrity не перепроверена; science NOT_RUN.\n"+
                json.dumps(raw, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            self.details.clear()
        self._controls()

    def open_source_artifacts(self):
        self._controls()
        if self.source_artifacts_button.isEnabled():
            record = self.source_pages.selected_record()
            self.sourceArtifactsRequested.emit(self.history.current.project_id, record.to_dict()["id"])

    def _selector_selected(self):
        record = self.selector_pages.selected_record()
        if self.inventory_view is None or record is None:
            self._selected_selector = None
            for widget in (self.axes, self.mapping):
                fill(widget, [])
            self.source_z_combo.clear()
            self.source_z_combo.addItem("Source-Z не выбран", None)
            self.target_combo.clear()
            self.target_combo.addItem("Target не выбран", None)
            self.details.clear()
            self._controls()
            return
        self._selected_selector = record
        selected = self._selected_selector.to_dict()
        fill(self.axes, [(axis, bounds[0], bounds[1],
                          selected["selectors"][axis] if axis in selected["selectors"]
                          else "Неприменимо: spatial/channel axis")
                         for axis, bounds in selected["dimension_ranges"].items()])
        fill(self.mapping, [(target, selected["channel_mapping"][target]["status"],
                            selected["channel_mapping"][target]["channel_index"],
                            selected["channel_mapping"][target]["metadata_ref"],
                            selected["channel_mapping"][target]["reason_code"])
                           for target in ("AF488", "AF647", "DAPI")])
        self.source_z_combo.clear()
        self.source_z_combo.addItem("Source-Z не выбран", None)
        for index in selected["source_z_indices"]:
            self.source_z_combo.addItem(str(index), index)
        current = self.history.current
        if current.scene_id == selected["id"]:
            index = self.source_z_combo.findData(current.source_z)
            self.source_z_combo.setCurrentIndex(index if index >= 0 else 0)
        self.target_combo.clear()
        self.target_combo.addItem("Target не выбран", None)
        for target in ("AF488", "AF647", "DAPI"):
            mapping = selected["channel_mapping"][target]
            self.target_combo.addItem(f"{target} — {mapping['status']}", target)
        if current.scene_id == selected["id"]:
            index = self.target_combo.findData(current.target)
            self.target_combo.setCurrentIndex(index if index >= 0 else 0)
        self.details.setPlainText("Selector из декларации; physical transform не предоставлен:\n" +
                                  json.dumps(selected, ensure_ascii=False, indent=2, sort_keys=True))
        self._controls()

    def open_selector_context(self):
        self._controls()
        if not self.open_context_button.isEnabled():
            return
        selected = self._selected_selector.to_dict()
        source_z = self.source_z_combo.currentData()
        current = self.history.current
        same_location = current.scene_id == selected["id"] and current.source_z == source_z
        context = self.history.navigate(
            "S07", scene_id=selected["id"], target=self.target_combo.currentData(),
            source_z=source_z, generation_id=None,
            physical_anchor=current.physical_anchor if same_location else None,
            filters=(), scroll_position=0)
        self.navigateRequested.emit(context)

    def open_ranking_context(self):
        self._controls()
        if not self.ranking_button.isEnabled():
            return
        selected=self._selected_selector.to_dict() if self._selected_selector is not None else None
        context=self.history.navigate(
            "S03",scene_id=selected["id"] if selected else None,
            target=self.target_combo.currentData() if selected else None,
            source_z=self.source_z_combo.currentData() if selected else None,
            generation_id=None,physical_anchor=None,filters=(),scroll_position=0)
        self.navigateRequested.emit(context)

    def open_byte_job(self, project_id, job_id):
        context = self.history.navigate(
            "S10", project_id=project_id, scene_id=None, target=None, generation_id=None,
            source_z=None, physical_anchor=None, filters=(("job_id", job_id),), scroll_position=0)
        self.navigateRequested.emit(context)

    def closeEvent(self, event):
        self.closed = True
        self.selected_input_observation.close()
        self._active = None
        self.calls.discard_pending_reads()
        self.calls.pool.waitForDone(31000)
        self.byte_check.close()
        self.selected_input_observation.calls.pool.waitForDone(5000)
        self.saved_selections.calls.discard_pending_reads()
        self.saved_selections.calls.pool.waitForDone(5000)
        super().closeEvent(event)


    def publication_selection_state(self):
        selected=self.source_pages.selected_record()
        return (self.closed,self.phase,self.project_combo.currentData(),self.history.current.project_id,
            None if self.inventory_view is None else self.inventory_view.snapshot.revision,
            None if selected is None else canonical(selected.to_dict()))

    def open_source_publication(self):
        self._controls()
        selected=self.source_pages.selected_record()
        if not self.publication_button.isEnabled() or selected is None:return
        self.sourcePublicationRequested.emit(self.inventory_view,selected.to_dict()["id"])
