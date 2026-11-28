"""Early T08 native composition: actual S01/S02/S13/S15 components, explicit remaining UI gaps.

This window is not FULL_DRAFT_UI_READY. No service or scientific worker is
started by opening it; the accepted local client is supplied by the caller.
"""
from pathlib import Path
from dataclasses import fields, replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QMainWindow, QPushButton,
    QVBoxLayout, QWidget, QTabWidget, QLineEdit, QScrollArea,
)

from compass_czi63x_ui.source_panel import SourceProfilePanel
from .context import ContextHistory, NavigationContext
from .async_calls import AsyncCalls
from .native_preparation_source import (
    NativePreparationSourceRequest, NativePreparationSourceCapture, NativePreparationSourceReader)
from .route_stack import CurrentRouteStack
from .foundation_client import SourceProfileHTTPReader, ClientError
from .registry_panel import RegistryPanel
from .platform_panel import PlatformPanel
from .byte_queue_panel import ByteQueuePanel
from .native_plane_queue_panel import NativePlaneQueuePanel
from .native_plane_queue_presentation import NativePlanePreparationAttempt
from .input_copy_panel import InputCopyPanel
from .input_copy_presentation import InputCopySelection
from .copy_job_plan_capture import CopyJobPlanCapture
from .workspace_panel import WorkspacePanel
from .runtime_panel import RuntimePanel
from .admission_panel import AdmissionPanel
from .navigation_links import NavigationLinkError, location_link, parse_location_link
from .screen_catalogue import screen_catalogue
from .screen_catalogue_panel import ScreenCataloguePanel
from .experiment_panel import ExperimentPanel
from .experiment_views_panel import ExperimentViewsPanel
from .jobs_panel import JobsPanel
from .ranking_panel import RankingPanel
from .window_plan_panel import WindowPlanPanel
from .split_panel import SplitPanel
from .preparation_plan_screen import PreparationPlanScreen
from .annotation_panel import AnnotationPanel
from .training_panel import TrainingPanel
from .model_panel import ModelPanel
from .measurement_panel import MeasurementPanel
from .report_panel import ReportPanel
from .generalization_panel import GeneralizationPanel
from .event_history_panel import EventHistoryPanel
from .artifact_storage_panel import ArtifactStoragePanel
from .source_inventory_panel import SourceInventoryPanel

ROUTES = tuple((x["screen_id"], x["title"]) for x in screen_catalogue()["screens"])


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


from PySide6.QtCore import Qt
from compass_czi63x.sources import load_profile
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.native_metadata_profile import plan_from_spec
from .source_publication_panel import SourcePublicationPanel


class MissingStage(QWidget):
    """An explicit implementation limitation, never a substitute for a completed screen."""
    def __init__(self, identifier, title, parent=None):
        super().__init__(parent)
        self.screen_id = identifier
        layout = QVBoxLayout(self)
        layout.addWidget(_label(f"{identifier}. {title}"))
        self.reason_label = _label(
            "UI_FORM_NOT_IMPLEMENTED: формы и действия этого экрана ещё не подключены. "
            "Научное выполнение и готовность не подтверждены.")
        layout.addWidget(self.reason_label)
        self.context_label = _label()
        layout.addWidget(self.context_label)
        layout.addWidget(_label(
            "Ответственные: UI — формы и действия; DEV — соответствующий backend contract/adapter. "
            "Следующий шаг: реализация полной S-карточки по действующим T/P/API."))
        layout.addStretch(1)

    def set_context(self, context):
        self.context_label.setText(
            f"Проект: {context.project_id or 'не выбран'}\n"
            f"Сцена: {context.scene_id or 'не выбрана'}\n"
            f"Канал: {context.target or 'не выбран'}\n"
            f"Поколение: {context.generation_id or 'не выбрано'}\n"
            f"Source-Z: {context.source_z if context.source_z is not None else 'не задан'}")


class CompassWindow(QMainWindow):
    full_draft_ui_ready = False

    def __init__(self, client, *, root: Path, expected_fingerprint: str,
                 expected_project_id: str, history=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("COMPASS CZI63x")
        self.client = client
        self.history = history or ContextHistory(NavigationContext("S01"))
        self.current_screen = self.history.current.screen_id
        self.native_source_calls = AsyncCalls(self)
        self.native_source_calls.done.connect(self._native_source_done)
        self.native_source_calls.failed.connect(self._native_source_failed)
        self.native_source_reader = NativePreparationSourceReader(client, Path(root))
        self.native_source_serial = 0
        self.native_source_active = self.native_source_request = None
        self.native_source_busy = self.native_source_closed = False
        central = QWidget()
        layout = QVBoxLayout(central)
        top = QHBoxLayout()
        self.back_button = QPushButton("Назад")
        self.back_button.clicked.connect(self.go_back)
        top.addWidget(self.back_button)
        self.context_label = _label()
        top.addWidget(self.context_label, 1)
        layout.addLayout(top)
        links = QHBoxLayout()
        self.location_input = QLineEdit()
        self.location_input.setPlaceholderText("Внутренняя ссылка COMPASS на проект/сцену/поколение")
        self.location_input.setMaxLength(16384)
        self.link_button = QPushButton("Ссылка на текущее место")
        self.link_button.clicked.connect(self.show_location_link)
        self.open_link_button = QPushButton("Открыть ссылку")
        self.open_link_button.clicked.connect(self.open_location_link)
        links.addWidget(self.location_input, 1)
        links.addWidget(self.link_button)
        links.addWidget(self.open_link_button)
        layout.addLayout(links)
        self.navigation_error = _label()
        layout.addWidget(self.navigation_error)
        self.environment_label = _label("Среда реестра ещё не подтверждена")
        layout.addWidget(self.environment_label)
        body = QHBoxLayout()
        self.navigation = QListWidget()
        self.navigation.setObjectName("screenNavigation")
        for identifier, title in ROUTES:
            self.navigation.addItem(f"{identifier}. {title}")
        body.addWidget(self.navigation, 1)
        self.stack = CurrentRouteStack()
        self.route_viewport = QScrollArea()
        self.route_viewport.setObjectName("routeViewport")
        self.route_viewport.setAccessibleName("Прокручиваемый экран COMPASS")
        self.route_viewport.setWidgetResizable(True)
        self.route_viewport.setWidget(self.stack)
        self._scroll_restore = QTimer(self)
        self._scroll_restore.setSingleShot(True)
        self._scroll_restore.timeout.connect(self._restore_visual_scroll)
        self._pending_scroll_restore = None
        self.pages = {}
        self.registry = RegistryPanel(client, history=self.history, autoload=False)
        self.registry.navigateRequested.connect(self._activate)
        self.registry.calls.done.connect(lambda *_: self._sync_header())
        self.source_panel = SourceProfilePanel(
            root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, autoload=False,
            reader=SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id))
        self.inventory_panel = SourceInventoryPanel(
            client, history=self.history, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id)
        self.inventory_panel.navigateRequested.connect(self._activate)
        self.inventory_panel.nativePreparationRequested.connect(self.open_native_preparation)
        self.inventory_panel.copySelectionRequested.connect(self.open_input_copy_selection)
        self.inventory_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.ranking_panel = RankingPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.ranking_panel.navigateRequested.connect(self._activate)
        self.ranking_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.window_plan_panel = WindowPlanPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.window_plan_panel.navigateRequested.connect(self._activate)
        self.window_plan_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.split_panel = SplitPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.split_panel.navigateRequested.connect(self._activate)
        self.split_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.preparation_panel = PreparationPlanScreen(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.preparation_panel.navigateRequested.connect(self._activate)
        self.preparation_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.annotation_panel = AnnotationPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.annotation_panel.navigateRequested.connect(self._activate)
        self.annotation_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.training_panel = TrainingPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.training_panel.navigateRequested.connect(self._activate)
        self.training_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.model_panel = ModelPanel(client, root=root, expected_fingerprint=expected_fingerprint,
                                      expected_project_id=expected_project_id, history=self.history)
        self.model_panel.navigateRequested.connect(self._activate)
        self.model_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.measurement_panel = MeasurementPanel(client, root=root, expected_fingerprint=expected_fingerprint,
                                                  expected_project_id=expected_project_id, history=self.history)
        self.measurement_panel.navigateRequested.connect(self._activate)
        self.measurement_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.report_panel = ReportPanel(client, root=root, expected_fingerprint=expected_fingerprint,
                                        expected_project_id=expected_project_id, history=self.history)
        self.report_panel.navigateRequested.connect(self._activate)
        self.report_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.generalization_panel = GeneralizationPanel(
            client, root=root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id, history=self.history)
        self.generalization_panel.navigateRequested.connect(self._activate)
        self.generalization_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.experiment_views_panel = ExperimentViewsPanel(
            client, history=self.history,
            source_reader=SourceProfileHTTPReader(client, Path(root), expected_fingerprint, expected_project_id))
        self.experiment_panel = ExperimentPanel(
            client, history=self.history, comparison_panel=self.experiment_views_panel)
        self.experiment_panel.navigateRequested.connect(self._activate)
        self.experiment_panel.contextChanged.connect(lambda *_: self._sync_header())
        self.jobs_panel = JobsPanel(client, expected_fingerprint=expected_fingerprint,
            expected_namespace_id=expected_project_id,profile_root=Path(root),history=self.history)
        self.platform_panel = PlatformPanel(client)
        self.workspace_panel = WorkspacePanel(client, expected_fingerprint=expected_fingerprint,
                                               namespace_id=expected_project_id)
        self.byte_queue_panel = ByteQueuePanel(client, expected_fingerprint=expected_fingerprint,
                                               namespace_id=expected_project_id)
        self.native_plane_queue_panel = NativePlaneQueuePanel(client,
            namespace_id=expected_project_id, expected_fingerprint=expected_fingerprint, history=self.history, profile_root=Path(root))
        self.input_copy_panel = InputCopyPanel(client, namespace_id=expected_project_id,
            expected_fingerprint=expected_fingerprint, history=self.history, profile_root=Path(root))
        self.runtime_panel = RuntimePanel(client, expected_fingerprint=expected_fingerprint)
        self.admission_panel = AdmissionPanel(client, expected_fingerprint=expected_fingerprint)
        self.events_panel = EventHistoryPanel()
        self.events_panel.refreshRequested.connect(self.poll_audit_events)
        self.registry.eventsReceived.connect(self.events_panel.consume)
        self.registry.eventReadFailed.connect(self.events_panel.failed)
        self.artifact_storage = ArtifactStoragePanel(client,
            expected_namespace_id=expected_project_id, expected_fingerprint=expected_fingerprint,
            history=self.history, profile_root=Path(root))
        self.native_plane_queue_panel.preparation.recordedSupportRequested.connect(self._open_recorded_support)
        self.native_plane_queue_panel.preparation.recordedSupportInvalidated.connect(
            self.artifact_storage.native_report.recorded_support.invalidate_plane_choice)
        self.artifact_storage.native_report.recorded_support.planeFormRequested.connect(self._show_native_plane_form)
        self.native_plane_queue_panel.collection_preparation.headerOriginalRequested.connect(
            self._open_collection_header)
        self.native_plane_queue_panel.collection_create.metadataOriginalRequested.connect(
            self._open_collection_header)
        self.native_plane_queue_panel.collection.bindingInvalidated.connect(
            self.artifact_storage.collection_header.revoke_original)
        self.publication_panel = SourcePublicationPanel(client,
            profile=load_profile(Path(root),expected_fingerprint=expected_fingerprint),
            profile_root=Path(root),history=self.history)
        self.artifact_storage.set_stored_window_profile_getter(
            lambda:self.publication_panel.profile)
        self.inventory_panel.publication_tabs.addTab(self.publication_panel,"Публикация чтения")
        self.inventory_panel.sourcePublicationRequested.connect(self.open_source_publication)
        self.inventory_panel.source_card.receiptRequested.connect(self.open_source_receipt)
        self.artifact_storage.native_report.publicationReportRequested.connect(self.open_publication_report)
        self.publication_panel.inventoryRefreshRequested.connect(self.inventory_panel.refresh)
        self.publication_panel.retainedReportRequested.connect(self.open_publication_parent)
        self.publication_panel.historicalParentRequested.connect(self.open_publication_parent)
        self.publication_job_button=QPushButton("Использовать это исходное задание для публикации чтения")
        self.publication_job_button.clicked.connect(self.open_publication_job)
        self.jobs_panel.layout().addWidget(self.publication_job_button)
        self.jobs_panel.calls.done.connect(lambda *_:self._publication_job_controls())
        self.jobs_panel.jobs.itemSelectionChanged.connect(self._publication_job_controls)
        self.inventory_panel.calls.done.connect(lambda *_:self.publication_panel._controls())
        self._publication_job_controls()
        self.artifact_detail = self.artifact_storage.detail
        self.inventory_panel.sourceArtifactsRequested.connect(self.open_source_artifacts)
        self.jobs_panel.artifactsRequested.connect(self.open_job_artifacts)
        self.jobs_panel.copyPlanReady.connect(self.open_copy_job_plan)
        self.native_plane_queue_panel.jobOpenRequested.connect(lambda project,job:self.navigate(
            "S10",project_id=project,scene_id=None,target=None,generation_id=None,source_z=None,
            physical_anchor=None,filters=(("job_id",job),),scroll_position=0))
        self.input_copy_panel.jobOpenRequested.connect(lambda project,job:self.navigate(
            "S10",project_id=project,scene_id=None,target=None,generation_id=None,source_z=None,
            physical_anchor=None,filters=(("job_id",job),),scroll_position=0))
        self.catalogue_panel = ScreenCataloguePanel()
        self.catalogue_panel.navigateRequested.connect(self.navigate)
        for identifier, title in ROUTES:
            if identifier == "S01":
                page = self.registry
            elif identifier == "S02":
                page = self.inventory_panel
            elif identifier == "S03":
                page = self.ranking_panel
            elif identifier == "S04":
                page = self.window_plan_panel
            elif identifier == "S05":
                page = self.preparation_panel
            elif identifier == "S06":
                page = self.split_panel
            elif identifier == "S07":
                page = self.annotation_panel
            elif identifier == "S08":
                page = self.training_panel
            elif identifier == "S09":
                page = self.model_panel
            elif identifier == "S10":
                page = self.jobs_panel
            elif identifier == "S11":
                page = self.measurement_panel
            elif identifier == "S12":
                page = self.report_panel
            elif identifier == "S13":
                page = self.experiment_panel
            elif identifier == "S14":
                page = self.generalization_panel
            elif identifier == "S15":
                page = QWidget()
                part = QVBoxLayout(page)
                part.addWidget(_label(
                    "Доступны источники/решения, runtime/resources и engineering admission ledger/priority. "
                    "Установка, scientific dispatch и gate полного UI ещё не подключены."))
                self.settings_tabs = settings = QTabWidget()
                settings.addTab(self.source_panel, "Источники и решения")
                settings.addTab(self.platform_panel, "Платформа и статусы")
                settings.addTab(self.workspace_panel, "Подключение и хранилище")
                settings.addTab(self.runtime_panel, "Окружения и ресурсы")
                settings.addTab(self.admission_panel, "Допуск / приоритет аннотации")
                settings.addTab(self.byte_queue_panel, "Очередь проверки байтов")
                settings.addTab(self.native_plane_queue_panel, "Native очередь / черновик")
                settings.addTab(self.input_copy_panel, "Копирование / место")
                settings.addTab(self.artifact_storage, "Артефакты и сохранение")
                settings.addTab(self.events_panel, "Журнал событий")
                settings.addTab(self.catalogue_panel, "Реестр реализации UI")
                part.addWidget(settings)
                # A long settings form must not impose its minimum height on every route.
                self.settings_viewport = QScrollArea()
                self.settings_viewport.setObjectName("settingsViewport")
                self.settings_viewport.setAccessibleName("Прокручиваемые настройки")
                self.settings_viewport.setWidgetResizable(True)
                self.settings_viewport.setWidget(page)
                page = self.settings_viewport
            else:
                page = MissingStage(identifier, title)
            self.pages[identifier] = page
            self.stack.addWidget(page)
        route_bar = self.route_viewport.verticalScrollBar()
        settings_bar = self.settings_viewport.verticalScrollBar()
        # Record user scroll actions only. Layout clamps/setValue must not rewrite a deep link.
        route_bar.actionTriggered.connect(
            lambda _: self._remember_visual_scroll(route_bar.sliderPosition(), settings=False))
        route_bar.sliderMoved.connect(
            lambda value: self._remember_visual_scroll(value, settings=False))
        settings_bar.actionTriggered.connect(
            lambda _: self._remember_visual_scroll(settings_bar.sliderPosition(), settings=True))
        settings_bar.sliderMoved.connect(
            lambda value: self._remember_visual_scroll(value, settings=True))
        body.addWidget(self.route_viewport, 4)
        layout.addLayout(body, 1)
        self.limit_label = _label(
            "Ранний интерфейс: реестр, состав эксперимента, источники и сведения платформы подключены; остальные формы/действия "
            "перечислены как ограничения. Полный черновой UI и научный маршрут не приняты.")
        layout.addWidget(self.limit_label)
        self.setCentralWidget(central)
        self.navigation.currentRowChanged.connect(self._route_from_menu)
        self._activate(self.history.current)

    def _remember_visual_scroll(self, value, *, settings):
        if settings != (self.current_screen == "S15"):
            return
        self.history.current = replace(self.history.current, scroll_position=value)
        # A view-only scroll does not invalidate source/project request tokens.

    def _restore_visual_scroll(self):
        expected = self._pending_scroll_restore
        if expected is None:
            return
        revision, screen, position = expected
        if (self.history.revision != revision or self.current_screen != screen
                or self.history.current.scroll_position != position):
            return
        bar = (self.settings_viewport if screen == "S15" else self.route_viewport).verticalScrollBar()
        bar.setValue(position)

    def _show_artifact_scope(self):
        self.settings_viewport.verticalScrollBar().setValue(0)
        self.history.current = replace(self.history.current, scroll_position=0)
        self.settings_tabs.setCurrentWidget(self.artifact_storage)
        self.artifact_storage.tabs.setCurrentWidget(self.artifact_storage.native_report)

    def _show_native_plane_form(self):
        if self.current_screen == "S15":
            self.settings_tabs.setCurrentWidget(self.native_plane_queue_panel)
            self.native_plane_queue_panel.tabs.setCurrentWidget(self.native_plane_queue_panel.preparation)

    def _open_recorded_support(self, attempt):
        preparation = self.native_plane_queue_panel.preparation
        try:
            if not isinstance(attempt, NativePlanePreparationAttempt) or self.current_screen != "S15":
                raise ValueError("Explicit current native form attempt required")
            current = preparation.support_attempt()
            if current.key != attempt.key or current.key != attempt.validated().key:
                raise ValueError("Prepared source form differs from selected original")
            panel = self.artifact_storage.native_report.recorded_support
            if not panel.set_plane_attempt(current):
                return False
        except (ClientError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            preparation.state_label.setText("Исходный план изменён; сопоставление не открыто.")
            preparation.state_label.setToolTip(str(error))
            return False
        self._show_artifact_scope()
        self.artifact_storage.native_report.tabs.setCurrentWidget(panel)
        return True

    def open_source_artifacts(self, project_id, source_id):
        self.navigate("S15", project_id=project_id, scene_id=None, target=None,
                      generation_id=None, source_z=None, physical_anchor=None, filters=(), scroll_position=0)
        self._show_artifact_scope()
        self.artifact_storage.focus_scope(source_id=source_id)

    def open_job_artifacts(self, job_id, artifact_ids):
        self.navigate("S15", scene_id=None, target=None, generation_id=None, source_z=None,
                      physical_anchor=None, filters=(), scroll_position=0)
        self._show_artifact_scope()
        self.artifact_storage.focus_scope(artifact_ids=artifact_ids, job_id=job_id)

    def _invalidate_native_source(self):
        self.native_source_serial += 1
        self.native_source_active = self.native_source_request = None
        self.native_source_busy = False
        self.native_source_calls.discard_pending_reads()

    def _native_source_current(self, token):
        return (not self.native_source_closed and token == self.native_source_active
            and self.native_source_request is not None
            and self.history.accepts(token[1]) and self.current_screen == "S15"
            and self.history.current.project_id == self.native_source_request.source_plan.to_dict()["project_id"])

    def open_input_copy_selection(self, selection):
        try:
            if not isinstance(selection, InputCopySelection):
                raise ValueError("typed original selected plans required")
            selection = selection.validated()
            observation = self.inventory_panel.selected_input_observation
            if (self.current_screen != "S02" or not observation._current_view()
                    or not observation.copy_button.isEnabled()
                    or observation.view.copy_selection().key != selection.key
                    or self.history.current.project_id != selection.project_id
                    or selection.namespace_id != self.input_copy_panel.namespace_id
                    or selection.source_fingerprint != self.input_copy_panel.expected_fingerprint):
                raise ValueError("historical or foreign copy selection")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.navigation_error.setText("Текущий набор планов не подтверждён; форма копий не открыта.")
            self.navigation_error.setToolTip(str(error))
            return
        self.navigate("S15", project_id=selection.project_id, scene_id=None, target=None,
            generation_id=None, source_z=None, physical_anchor=None, filters=(), scroll_position=0)
        self.settings_tabs.setCurrentWidget(self.input_copy_panel)
        self.input_copy_panel.tabs.setCurrentWidget(self.input_copy_panel.preflight)
        self.input_copy_panel.preflight.set_original_selection(selection)

    def open_native_preparation(self, request):
        try:
            if not isinstance(request, NativePreparationSourceRequest):
                raise ValueError("typed explicit selected plan required")
            request = request.validated()
            source = request.source_plan.to_dict()
            inventory = self.inventory_panel
            if (self.current_screen != "S02" or inventory.busy or inventory.last_error is not None
                    or inventory.inventory_view is None or inventory.byte_check.draft is None
                    or not inventory.byte_check.native_prepare_button.isEnabled()
                    or inventory.source_pages.selected_record() is None
                    or inventory.source_pages.selected_record().to_dict() != source["source_record"]
                    or inventory.byte_check.draft.to_dict() != source
                    or inventory.inventory_view.snapshot.revision != source["registry_revision"]
                    or self.history.current.project_id != source["project_id"]
                    or source["namespace_id"] != self.native_plane_queue_panel.namespace_id
                    or source["source_fingerprint"] != self.native_plane_queue_panel.expected_fingerprint):
                raise ValueError("foreign or historical source selection")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self.navigation_error.setText("Выбранный план файла не подтверждён; native-форма не открыта.")
            self.navigation_error.setToolTip(str(error))
            return
        self.navigate("S15", project_id=source["project_id"], scene_id=None, target=None,
            generation_id=None, source_z=None, physical_anchor=None, filters=(), scroll_position=0)
        self.settings_tabs.setCurrentWidget(self.native_plane_queue_panel)
        preparation = self.native_plane_queue_panel.preparation
        self.native_plane_queue_panel.tabs.setCurrentWidget(preparation)
        preparation.clear()
        preparation.phase = "READING_SOURCE_CONTEXT"
        preparation.state_label.setText(
            "Чтение редакций профиля, декларации и хранилища. CZI не открывается; параметры плоскости ещё не заданы.")
        token = (self.native_source_serial, self.history.begin_request("native-preparation-source"),
                 self.client.snapshot_cache_info()["generation"], request.key,
                 tuple(sorted(self.client.connection_endpoint().items())))
        self.native_source_active, self.native_source_request = token, request
        self.native_source_busy = True
        self.native_source_calls.submit_latest(token, lambda:self.native_source_reader.read(request))

    def _native_source_done(self, token, value):
        if not self._native_source_current(token):
            return
        try:
            if (self.client.snapshot_cache_info()["generation"] != token[2]
                    or tuple(sorted(self.client.connection_endpoint().items())) != token[4]
                    or not isinstance(value, NativePreparationSourceCapture)):
                raise ValueError("read context invalidated")
            value = value.validated()
            if value.request.key != token[3] or value.request.key != self.native_source_request.key:
                raise ValueError("read result differs from selected plan")
        except (ClientError, ValueError, TypeError, KeyError, AttributeError) as error:
            self._native_source_failed(token, error)
            return
        self.native_source_active = self.native_source_request = None
        self.native_source_busy = False
        self.native_plane_queue_panel.preparation.set_original_source(
            context=value.context, source_plan=value.request.source_plan)

    def _native_source_failed(self, token, error):
        if not self._native_source_current(token):
            return
        self.native_source_active = self.native_source_request = None
        self.native_source_busy = False
        preparation = self.native_plane_queue_panel.preparation
        preparation.clear()
        preparation.phase = "SOURCE_CONTEXT_ERROR"
        preparation.state_label.setText(
            "Текущая привязка файла не подтверждена. Вернитесь к выбору файла; автоматического повтора нет.")
        preparation.state_label.setToolTip(getattr(error, "code", "UI_NATIVE_HANDOFF_INVALID") + ": " + str(error))

    def open_copy_job_plan(self,capture):
        try:
            if not isinstance(capture,CopyJobPlanCapture):raise ValueError("typed capture required")
            capture=capture.validated();selection=capture.selection
            if (self.current_screen!="S10" or self.jobs_panel.detail is None or self.jobs_panel.intent_busy or self.jobs_panel.uncertain
                or self.jobs_panel.selected_id!=capture.request.job_id
                or self.jobs_panel.detail.spec.to_dict()!=capture.request.spec.to_dict()
                or selection.namespace_id!=self.input_copy_panel.namespace_id
                or selection.source_fingerprint!=self.input_copy_panel.expected_fingerprint):
                raise ValueError("foreign shown job/context")
        except (ClientError,ValueError,TypeError,AttributeError) as error:
            self.navigation_error.setText("План выбранной задачи не подтверждён; переход не выполнен.")
            self.navigation_error.setToolTip(str(error));return
        self.navigate("S15",project_id=selection.project_id,scene_id=None,target=None,generation_id=None,
            source_z=None,physical_anchor=None,filters=(),scroll_position=0)
        self.settings_tabs.setCurrentWidget(self.input_copy_panel)
        self.input_copy_panel.refresh(environment=selection.environment_kind)
        self.input_copy_panel.preflight.set_original_selection(selection)
        self.input_copy_panel.tabs.setCurrentWidget(self.input_copy_panel.preflight)

    def _open_collection_header(self, original):
        if self.artifact_storage.collection_header.set_original(original):
            self.settings_tabs.setCurrentWidget(self.artifact_storage)
            self.artifact_storage.tabs.setCurrentWidget(self.artifact_storage.collection_header)

    def poll_audit_events(self):
        if self.registry.busy or self.registry.uncertain:
            self.events_panel.blocked("Реестр занят или исход команды не подтверждён. Завершите его сверку в S01.")
            return
        if (self.registry.platform is None or
                "EVENT_REPLAY" not in self.registry.platform.get("capabilities", [])):
            self.events_panel.blocked("EVENT_REPLAY capability не подтверждена сервером.")
            return
        self.events_panel.begin_read()
        self.registry.poll_events()

    def _route_from_menu(self, row):
        if not 0 <= row < len(ROUTES):
            return
        screen = ROUTES[row][0]
        if screen != self.current_screen:
            self._activate(self.history.navigate(screen))

    def navigate(self, screen_id, **changes):
        self.navigation_error.clear()
        self._activate(self.history.navigate(screen_id, **changes))

    def _activate(self, context):
        self.inventory_panel.selected_input_observation.navigation_changed()
        self.publication_panel.navigation_changed()
        self._invalidate_native_source()
        self.native_plane_queue_panel.preparation.navigation_changed()
        self.native_plane_queue_panel.submission.navigation_changed()
        self.input_copy_panel.navigation_changed()
        self.artifact_storage.report_file.navigation_changed()
        self.artifact_storage.native_report.channel_text.navigation_changed()
        self.artifact_storage.native_report.recorded_support.navigation_changed()
        self.artifact_storage.native_report.processing_xml.navigation_changed()
        self.artifact_storage.native_report.geometry_metadata.navigation_changed()
        self.artifact_storage.native_snapshot.navigation_changed()
        self.artifact_storage.collection_header.navigation_changed()
        self.native_plane_queue_panel.collection_preparation.navigation_changed()
        self.artifact_storage.plane_originals.navigation_changed()
        self.artifact_storage.copy_location.navigation_changed()
        self.artifact_storage.source_copy_lineage.navigation_changed()
        self.artifact_storage.source_submission.navigation_changed()
        self.current_screen = context.screen_id
        self.artifact_storage.native_report.set_project_context(context.project_id)
        self.artifact_storage.native_plane_report.set_project_context(context.project_id)
        index = next(i for i, route in enumerate(ROUTES) if route[0] == context.screen_id)
        self.navigation.blockSignals(True)
        self.navigation.setCurrentRow(index)
        self.navigation.blockSignals(False)
        self.stack.setCurrentIndex(index)
        page = self.pages[context.screen_id]
        if isinstance(page, MissingStage):
            page.set_context(context)
        elif context.screen_id == "S01" and not self.registry.busy:
            self.registry.refresh()
        elif context.screen_id == "S02":
            self.inventory_panel.refresh()
        elif context.screen_id == "S03":
            self.ranking_panel.refresh()
        elif context.screen_id == "S04":
            self.window_plan_panel.refresh()
        elif context.screen_id == "S05":
            self.preparation_panel.refresh()
        elif context.screen_id == "S06":
            self.split_panel.refresh()
        elif context.screen_id == "S07":
            self.annotation_panel.refresh()
        elif context.screen_id == "S08":
            self.training_panel.refresh()
        elif context.screen_id == "S09":
            self.model_panel.refresh()
        elif context.screen_id == "S10":
            job_id = dict(context.filters).get("job_id")
            if job_id is None:
                self.jobs_panel.refresh()
            elif not self.jobs_panel.focus_job(job_id):
                self.navigation_error.setText(
                    "В задачах сохранён неподтверждённый исходный запрос. Новый выбор не меняет его адресата.")
        elif context.screen_id == "S11":
            self.measurement_panel.refresh()
        elif context.screen_id == "S12":
            self.report_panel.refresh()
        elif context.screen_id == "S13":
            self.experiment_panel.refresh()
        elif context.screen_id == "S14":
            self.generalization_panel.refresh()
        elif context.screen_id == "S15":
            self.workspace_panel.refresh(environment=(
                self.registry.snapshot.environment_kind if self.registry.snapshot is not None else None))
            self.source_panel.refresh()
            self.platform_panel.refresh()
            self.runtime_panel.refresh()
            self.admission_panel.refresh()
            self.byte_queue_panel.refresh(environment=(
                self.registry.snapshot.environment_kind if self.registry.snapshot is not None else None))
            self.native_plane_queue_panel.refresh(environment=(
                self.registry.snapshot.environment_kind if self.registry.snapshot is not None else None))
            self.input_copy_panel.refresh(environment=(
                self.registry.snapshot.environment_kind if self.registry.snapshot is not None else None))
        self._sync_header()
        self._pending_scroll_restore = (self.history.revision, context.screen_id, context.scroll_position)
        self._scroll_restore.start(0)

    def _sync_header(self):
        context = self.history.current
        self.context_label.setText(
            f"Эксперимент: {context.experiment_id or 'не выбран'} | "
            f"Проект: {context.project_id or 'не выбран'} | "
            f"Канал: {context.target or 'не выбран'} | "
            f"Поколение: {context.generation_id or 'не выбрано'}")
        self.back_button.setEnabled(bool(self.history._back))
        if self.registry.snapshot is not None:
            environment = self.registry.snapshot.environment_kind
            self.environment_label.setText(
                "SYNTHETIC — тестовые данные интерфейса; научный расчёт не выполнялся."
                if environment == "SYNTHETIC" else f"Среда реестра: {environment}")

    def show_location_link(self):
        try:
            self.location_input.setText(location_link(self.history.current))
            self.location_input.selectAll()
            self.navigation_error.clear()
        except NavigationLinkError as error:
            self.navigation_error.setText(f"{error.code}: {error}")

    def open_location_link(self):
        try:
            context = parse_location_link(self.location_input.text())
        except NavigationLinkError as error:
            self.navigation_error.setText(f"{error.code}: {error}")
            return
        changes = {field.name: getattr(context, field.name)
                   for field in fields(context) if field.name != "screen_id"}
        self.navigate(context.screen_id, **changes)

    def go_back(self):
        self._activate(self.history.back())

    def limitations(self):
        implementations = {row["screen_id"]: row["forms_implementation"]
                           for row in screen_catalogue()["screens"]}
        return tuple({
            "screen_id": identifier,
            "ui_implementation": implementations[identifier],
            "reason": "UI_AND_BACKEND_SCOPE_LIMITED" if implementations[identifier] == "PARTIAL"
                      else "UI_FORM_NOT_IMPLEMENTED",
            "ui_owner": "UI", "contract_owner": "DEV",
            "next_step": "Реализовать полную S-карточку и адресные contract/headless checks",
        } for identifier, _ in ROUTES)

    def closeEvent(self, event):
        self.native_source_closed = True
        self._invalidate_native_source()
        self._scroll_restore.stop()
        # Drop only the new read-only panel's deferred read. Its in-flight
        # request still owns its normal bounded network completion.
        self.registry.close()
        self.split_panel.close()
        self.ranking_panel.close()
        self.annotation_panel.close()
        self.window_plan_panel.close()
        self.admission_panel.close()
        self.publication_panel.close()
        self.artifact_storage.close()
        self.workspace_panel.close()
        self.byte_queue_panel.close()
        self.native_plane_queue_panel.close()
        self.input_copy_panel.close()
        self.jobs_panel.close()
        self.inventory_panel.close()
        super().closeEvent(event)


    def _show_publication(self,project_id):
        if self.history.current.screen_id!="S02" or self.history.current.project_id!=project_id:
            self.navigate("S02",project_id=project_id,scene_id=None,target=None,generation_id=None,
                filters=(),source_z=None,physical_anchor=None,scroll_position=0)
        self.inventory_panel.publication_tabs.setCurrentWidget(self.publication_panel)

    def open_source_publication(self,inventory,source_id):
        self._show_publication(inventory.snapshot.data["project_id"])
        self.publication_panel.bind_source(inventory,source_id,
            selection_state=self.inventory_panel.publication_selection_state)

    def open_publication_report(self,report,parent):
        try:
            panel=self.publication_panel
            token=None
            if panel.mode=="RECOVERY" and panel.outcome is not None:
                observed=getattr(self,"publication_retained_read",None)
                native=self.artifact_storage.native_report
                if (observed is None or observed[0]!=panel.outcome.record.sha256
                        or observed[1]!=panel._retained_nonce or native.phase!="RECORDED"
                        or native.serial!=observed[2]):
                    raise ValueError("После восстановления отдельно перечитайте исходный сохранённый отчёт.")
                token=observed[1]
            self._show_publication(report.source["project_id"])
            panel.bind_report(report,parent,recovery_read_token=token,
                selection_state=self.artifact_storage.native_report.publication_selection_state)
        except Exception as error:
            self.navigation_error.setText(str(error))

    def _publication_job_state(self):
        p=self.jobs_panel;row=p.jobs.currentRow();item=p.jobs.item(row,0) if row>=0 else None
        selected=None if item is None else (item.text(),item.data(Qt.ItemDataRole.UserRole))
        spec=None if p.detail is None else hash_value(p.detail.spec.to_dict())
        return (p.closed,p.list_busy,p.detail_busy,p.intent_busy,p.queue_current,p.selected_id,
            selected,spec,p.copy_detail_generation,p.client.snapshot_cache_info()["generation"])

    def _publication_job_current(self):
        p=self.jobs_panel;row=p.jobs.currentRow();item=p.jobs.item(row,0) if row>=0 else None
        if (p.closed or p.busy or p.uncertain or not p.queue_current or p.detail is None
                or item is None or not p.detail.source_matches
                or item.text()!=p.selected_id or item.data(Qt.ItemDataRole.UserRole)!=p.selected_id
                or p.detail.record.to_dict()["id"]!=p.selected_id
                or p.detail.spec.to_dict()["id"]!=p.selected_id
                or p.copy_detail_generation!=p.client.snapshot_cache_info()["generation"]):
            return False
        try:plan_from_spec(p.detail.spec.to_dict(),self.publication_panel.profile)
        except Exception:return False
        return True

    def _publication_job_controls(self,*_):
        self.publication_job_button.setEnabled(self._publication_job_current())

    def open_publication_job(self):
        self._publication_job_controls()
        if not self.publication_job_button.isEnabled():return
        job=JobSpec.from_dict(self.jobs_panel.detail.spec.to_dict())
        pid=plan_from_spec(job.to_dict(),self.publication_panel.profile).source_plan.to_dict()["project_id"]
        self._show_publication(pid)
        self.publication_panel.bind_job(job,selection_state=self._publication_job_state)

    def open_source_receipt(self,source_id,receipt_id):
        try:
            view=self.inventory_panel.inventory_view
            if view is None:raise ValueError("Сначала подтвердите выбранный source inventory.")
            panel=self.publication_panel
            if panel.outcome is None:
                panel.environment_kind=view.snapshot.environment_kind;panel.restore()
                previous=panel.last_archived_record
                if panel.outcome is None and previous is not None:
                    r=previous.request.to_dict()
                    if r["new_source_revision_id"]==source_id and r["read_receipt_id"]==receipt_id:
                        panel.outcome=panel.gateway.restore(view.snapshot.environment_kind,record_sha256=previous.sha256)
            if panel.outcome is None:raise ValueError("Для квитанции нужен полный независимо сохранённый исходный запрос.")
            r=panel.outcome.record.request.to_dict()
            if r["new_source_revision_id"]!=source_id or r["read_receipt_id"]!=receipt_id or r["project_id"]!=view.snapshot.data["project_id"]:
                raise ValueError("Квитанция не относится к этой полной исходной команде; alias по пути/ID не применяется.")
            self._show_publication(r["project_id"])
            panel.mode="RECOVERY";panel._controls()
        except Exception as error:
            self.navigation_error.setText(str(error))

    def open_publication_parent(self,parent,record):
        try:
            record.require_profile(self.publication_panel.profile)
            r=record.request.to_dict()
            if parent!=r["expected_parent"]:raise ValueError("Historical parent differs from full original.")
            parent=ArtifactStorageStatus.from_dict(parent)
            self.navigate("S15",project_id=r["project_id"],scene_id=None,target=None,generation_id=None,
                filters=(),source_z=None,physical_anchor=None,scroll_position=0)
            self._show_artifact_scope()
            native=self.artifact_storage.native_report
            native.set_source_context(r["original_native_plan"]["source_plan"]["source_record"]["id"])
            native.bind_parent(parent)
            # User explicitly requested this retained READ; existing full report reader owns it.
            native.read()
            self.publication_retained_read=(record.sha256,self.publication_panel._retained_nonce,native.serial)
        except Exception as error:
            self.navigation_error.setText(str(error))
