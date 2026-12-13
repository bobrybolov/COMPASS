"""The independent native Qt workflow, from CZI import to reviewed reference."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from threading import Event

import numpy as np
from PySide6.QtCore import QEvent, Qt, QThread, Signal, Slot, QTimer, QSignalBlocker
from PySide6.QtGui import QKeySequence, QColor, QPalette
from .qt_text import text_value, display, source_text, QAction
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QHBoxLayout, QHeaderView, QScrollArea, QSlider, QSplitter, QVBoxLayout, QSizePolicy
from .qt_text import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QInputDialog, QLabel, QLineEdit, QDoubleSpinBox, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTabWidget, QTableWidget, QGroupBox, QTableWidgetItem, QWidget

from .annotation import Annotation, polygon_mask
from . import __version__
from .backends import AuthorBackends
from .branding import BrandHeader, style_action
from .canvas import AnnotationCanvas
from .core import RouteError, TARGETS, MODEL_SHA256, atomic_json, canonical, file_hash, identity
from .desktop_entry import PRODUCT_NAME
from .project import Project
from .rating import calculate_component_package
from .sampling import assign_six, candidates_from_ratings
from .training_ui import TrainingPage
from .finetune_ui import FinetunePage
from .application_ui import ApplicationPage
from .measurement_ui import MeasurementPage
from .report_ui import ReportPage
from .experiment_ui import ExperimentPage
from .generalization_ui import GeneralizationPage
from .route_layout import RouteTabs,fit_available,guard_form_wheels
from .ui_language import LocalizedTexts
# Prepare common experiment view definitions before the first interactive
# frame. Cold Python/PySide imports must not run inside a user's click handler.
# These imports construct no widgets, read no projects and start no jobs.
from .experiment_comparison_ui import ComparisonDialog as _ComparisonDialog
from .experiment_question_ui import QuestionPane as _QuestionPane
from .project_analysis_ui import ProjectAnalysisDialog as _ProjectAnalysisDialog

TARGET_NAMES = {"488_soma": ui("AF488 · сомы"), "647_soma": ui("AF647 · сомы"), "DAPI_nucleus": ui("DAPI · все ядра")}


class ObjectIdBox(QDoubleSpinBox):
    def __init__(self):
        super().__init__()
        self.setDecimals(0)
        self.setRange(0, 2**32-1)
        self.setSingleStep(1)

    def value(self):
        return int(super().value())


class Work(QThread):
    ready = Signal(object)
    failed = Signal(object)
    progress = Signal(int, int, object)

    def __init__(self, function, *, context=None, journal=None):
        super().__init__()
        self.function = function
        self.cancel = Event()
        self.context,self.journal=context,journal

    def run(self):
        try:
            last=0.;latest=None
            def progress(completed,total,message):
                nonlocal last,latest
                latest=dict(done=completed,total=total,message=message);current=time.monotonic()
                if current-last>=.2 or completed==total:
                    if self.journal:self.journal.update(self.context,progress=latest)
                    self.progress.emit(completed,total,message);last=current
            value=self.function(self.cancel, progress)
            if self.journal and latest:self.journal.update(self.context,progress=latest)
            if self.journal:self.journal.save_result(self.context,value)
            self.ready.emit(value)
        except Exception as error:
            self.failed.emit(error)


def button(text, callback, layout):
    result = QPushButton(text)
    result.setMinimumHeight(27)
    result.clicked.connect(callback)
    layout.addWidget(result)
    return result


def text_panel():
    panel = QPlainTextEdit()
    panel.setReadOnly(True)
    return panel


def table(headers):
    view = QTableWidget(0, len(headers))
    view.setHorizontalHeaderLabels(headers)
    view.setEditTriggers(QTableWidget.NoEditTriggers)
    view.setSelectionBehavior(QTableWidget.SelectRows)
    view.setSelectionMode(QTableWidget.SingleSelection)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    view.horizontalHeader().setStretchLastSection(True)
    return view


class RouteWindow(QMainWindow):
    def __init__(self, initial_project: Path | None = None, remote_profile=None, *, workspace_router=None, staged=False):
        super().__init__()
        self._setup=self._construct(initial_project,remote_profile,workspace_router)
        if not staged:
            for _ in self._setup:pass
            self._setup=None

    def advance_setup(self):
        """Construct a hidden destination in bounded GUI-thread chunks.

        The destination is not registered, opened as writer or interactive
        until the final handoff. Existing synchronous startup is preserved.
        """
        if self._setup is None:return 'READY'
        try:return next(self._setup)
        except StopIteration:
            self._setup=None;return 'READY'

    def abandon_setup(self):
        if self._setup is not None:self._setup.close();self._setup=None
        if getattr(self,'project',None) is not None:
            self.project.close();self.project=None
        self.deleteLater()

    def _construct(self,initial_project,remote_profile,workspace_router):
        # Use the native style and palette. A window-wide stylesheet repolishes
        # every hidden workflow page when the central tree is attached (>170ms
        # on Ubuntu), in addition to constructing that tree.
        palette=self.palette();palette.setColor(QPalette.Window,QColor('#f2f5fa'))
        palette.setColor(QPalette.Base,QColor('white'));self.setPalette(palette)
        from .project_workspaces import Workspaces
        self.workspace_router=workspace_router or Workspaces.application()
        self.navigation=None;self.experiment_root=None;self.experiment_registry=None
        self._texts = LocalizedTexts(self)
        self.resize(1480, 920)
        self.project = None
        self.scene_id = None
        self.worker = None
        self._preparation_control = None
        self._application_directory = None
        self._measurement_directory = None
        self._dependency_dialog=None
        self._dependency_busy=False
        self.remote_profile = remote_profile or os.environ.get('COMPASS_REMOTE_PROFILE')
        self.remote_archive_path = None
        self._texts.bind(self.setWindowTitle, self.workspace_title)
        self.editor = None
        self.task = None
        self.image_arrays = None
        self.suggestion = None
        self.prompt_points, self.prompt_labels = [], []
        self.prompt_box = None
        self.delete_preview = None
        self.link_id = None
        self._closing = False
        self.action_buttons = []
        self.scene_contexts = []
        central = QWidget()
        outer = QVBoxLayout(central)
        self.header = BrandHeader(self._texts.language)
        outer.addWidget(self.header)
        top = self.header.actions
        self.experiment_manager_dialog=None
        self.manager_button = self._ui_button(lambda: self.tr("Эксперименты / проекты"), self.open_experiment_manager, top)
        self.new_button = self._ui_button(lambda: self.tr("Новый проект"), self.new_project, top)
        self.open_button = self._ui_button(lambda: self.tr("Открыть проект"), self.open_project, top)
        self.remote_button = self._ui_button(lambda: self.tr("Сервер · задания"), self.open_remote_jobs, top)
        self.project_label = self._texts.label(lambda: self.tr("Создайте или откройте проект одного образца"))
        self.project_label.setWordWrap(True);self.project_label.setMinimumWidth(0)
        self.project_label.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.project_label.installEventFilter(self)
        self.dependency_button = self._ui_button(lambda: self.tr("Актуальность"), self.show_dependencies, top, guarded=True)
        self.route_map_button = self._ui_button(lambda: self.tr("Карта маршрута"), self.show_route_map, top)
        self.settings_button = self._ui_button(lambda: self.tr("Настройки"), self.settings_dialog, self.header.controls)
        contexts=QHBoxLayout()
        self.project_selector=QComboBox()
        self.project_selector.setMinimumWidth(185)
        self.project_selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.project_selector.setMinimumContentsLength(16)
        contexts.addWidget(self.project_selector)
        self.context_label = self._texts.label()
        self.context_label.setWordWrap(True)
        self.context_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        context_text = QVBoxLayout()
        context_text.setSpacing(1)
        context_text.addWidget(self.project_label)
        context_text.addWidget(self.context_label)
        contexts.addLayout(context_text, 1)
        self._texts.bind(self.project_selector.setToolTip, lambda: self.tr("Переключение не перенаправляет задания: у каждого проекта собственная рабочая область."))
        self.queue_button = self._ui_button(lambda: self.tr("Очередь проектов…"), self.open_operation_queue, contexts)
        style_action(self.queue_button)
        outer.addLayout(contexts)
        self.header.complete(self.open_button, secondary=(self.dependency_button, self.route_map_button),
                             collapse_order=(self.manager_button, self.new_button, self.remote_button),
                             next_focus=self.project_selector)
        self.project_selector.currentIndexChanged.connect(self.select_project_context)
        self.tabs = RouteTabs()
        outer.addWidget(self.tabs, 1)
        yield 'CONTINUE'
        self._sources_page()
        self._rating_page()
        self._window_page()
        self._preparation_page()
        self._sampling_page()
        yield 'CONTINUE'
        self._annotation_page()
        yield 'CONTINUE'
        self.training_page = TrainingPage(TARGET_NAMES)
        self.training_page.failed.connect(self.show_error)
        self.training_page.message.connect(lambda text: self.status.setText(text))
        self.training_page.exportRequested.connect(lambda ref: self.guard(lambda: self.export_training_dataset(ref)))
        self.training_page.flowRequested.connect(lambda selection: self.guard(lambda: self.export_training_flows(selection)))
        self._ui_tab(self.tabs, self.training_page, lambda: self.tr("7 · Сечения для обучения"))
        self.tabs.currentChanged.connect(lambda index: self.training_page.set_project(self.project) if index == 6 else None)
        yield 'CONTINUE'
        self.finetune_page = FinetunePage(TARGET_NAMES)
        self.finetune_page.content.currentChanged.connect(lambda i:self.navigation.set('training_tab',i) if self.navigation and self.project else None)
        self.finetune_page.experimentRequested.connect(self.open_experiment_manager)
        self.finetune_page.catalogRequested.connect(self.open_training_catalog)
        self.finetune_page.routeRequested.connect(self.open_training_route)
        self.finetune_page.xy.request_server.connect(lambda:self.open_remote_jobs(xy=True))
        self.finetune_page.real.startRequested.connect(lambda options:self.guard(lambda:self.start_real_training(options)))
        self.finetune_page.real.resumeRequested.connect(lambda relative:self.guard(lambda:self.resume_real_training(relative)))
        self.finetune_page.owner_data.importRequested.connect(lambda path:self.guard(lambda:self.import_corrected_owner_data(path)))
        self.finetune_page.owner_data.annotationRequested.connect(lambda task:self.guard(lambda:self.open_owner_task(task)))
        self._training_control_directory = None
        self.finetune_page.failed.connect(self.show_error)
        for signal, function in [
            (self.finetune_page.savePlanRequested, self.save_training_plan),
            (self.finetune_page.productRequested, self.start_product_training),
            (self.finetune_page.engineeringRequested, self.start_phantom_training),
            (self.finetune_page.resumeRequested, self.resume_phantom_training),
            (self.finetune_page.controlRequested, self.training_control),
            (self.finetune_page.reportRequested, self.save_training_report),
        ]:
            signal.connect(lambda value, fn=function: self.guard(lambda: fn(value)))
        self.finetune_page.pilotRequested.connect(lambda: self.guard(self.run_normalization_pilot))
        self.finetune_page.contextRequested.connect(lambda: self.guard(self.prepare_training_context))
        self.finetune_page.probeRequested.connect(lambda: self.guard(self.probe_training_resources))
        self.finetune_page.synthetic.startRequested.connect(lambda value:self.guard(lambda:self.start_synthetic_route(value)))
        self.finetune_page.synthetic.resumeRequested.connect(lambda value:self.guard(lambda:self.resume_synthetic_route(value)))
        self.finetune_page.synthetic.controlRequested.connect(lambda value:self.guard(lambda:self.training_control(value)))
        self._ui_tab(self.tabs, self.finetune_page, lambda: self.tr("8 · Дообучение"))
        self.tabs.currentChanged.connect(lambda index: self.finetune_page.set_project(self.project) if index == 7 else None)
        yield 'CONTINUE'
        self.application_page = ApplicationPage(TARGET_NAMES)
        self.application_page.failed.connect(self.show_error)
        self.application_page.freezeRequested.connect(lambda value: self.guard(lambda: self.freeze_application(value)))
        self.application_page.executeRequested.connect(lambda value: self.guard(lambda: self.launch_application(value)))
        self.application_page.controlRequested.connect(lambda value: self.guard(lambda: self.application_control(value)))
        self._ui_tab(self.tabs, self.application_page, lambda: self.tr('9 · Применение модели'))
        self.tabs.currentChanged.connect(lambda index: self.application_page.set_project(self.project) if index == 8 else None)
        yield 'CONTINUE'
        self.measurement_page = MeasurementPage(TARGET_NAMES)
        self.measurement_page.freezeRequested.connect(lambda value: self.guard(lambda: self.freeze_measurements(value)))
        self.measurement_page.executeRequested.connect(lambda value: self.guard(lambda: self.launch_measurements(value)))
        self.measurement_page.failed.connect(self.show_error)
        from .analysis_ui import AnalysisPage
        self.analysis_page=AnalysisPage(TARGET_NAMES,legacy=self.measurement_page)
        self.analysis_page.reportRequested.connect(self.open_analysis_report)
        self.analysis_page.statusChanged.connect(lambda text:self.stage_hint.setText(text) if self.tabs.currentIndex()==9 and hasattr(self,'stage_hint') else None)
        self._ui_tab(self.tabs, self.analysis_page, lambda: self.tr('10 · Анализ'))
        self.tabs.currentChanged.connect(lambda index: self.analysis_page.set_project(self.project) if index == 9 else None)
        yield 'CONTINUE'
        self.report_page = ReportPage()
        from .analysis_report_ui import AnalysisReportPanel
        self.analysis_report_panel=AnalysisReportPanel(self.report_page)
        self.report_page.tabs.addTab(self.analysis_report_panel,ui('Анализ · XY/P09'))
        self._legacy_report_caption=None
        self.report_page.tabs.currentChanged.connect(self.analysis_report_context)
        self.analysis_report_panel.statusChanged.connect(lambda _:self.analysis_report_context())
        self.report_page.failed.connect(self.show_error)
        self.report_page.createRequested.connect(lambda value:self.guard(lambda:self.create_project_report(value)))
        self.report_page.exportRequested.connect(lambda value:self.guard(lambda:self.export_project_report(value)))
        self._ui_tab(self.tabs, self.report_page, lambda: self.tr('11 · Отчёт проекта'))
        self.tabs.currentChanged.connect(lambda index:self.report_page.set_project(self.project) if index==10 else None)
        yield 'CONTINUE'
        self.experiment_page = ExperimentPage(lambda: self.report_page.root)
        self.experiment_page.failed.connect(self.show_error)
        self._ui_tab(self.tabs, self.experiment_page, lambda: self.tr('12 · Эксперимент 2×4'))
        self.tabs.currentChanged.connect(lambda index: self.experiment_page.update_buttons() if index == 11 else None)
        self.generalization_page = GeneralizationPage(lambda: self.experiment_page.release,
                                                     lambda: self._python('cellpose'))
        self.generalization_page.failed.connect(self.show_error)
        self.generalization_page.busyChanged.connect(self._research_busy_changed)
        self._ui_tab(self.tabs, self.generalization_page, lambda: self.tr('13 · Исследование переноса'))
        yield 'CONTINUE'
        navigation = QHBoxLayout()
        self.previous_page = self._ui_button(lambda: self.tr("← Назад"), lambda: self.navigate_to_step(self.tabs.currentIndex()-1), navigation)
        self.step_selector = QComboBox()
        self._texts.bind(self.step_selector.setToolTip, lambda: self.tr("Прямой переход к любому шагу; состояние входов проверяется на самом шаге."))
        for i in range(self.tabs.count()):
            self._texts.combo_item(self.step_selector, lambda index=i: self.tabs.tabText(index), i)
        self.step_selector.setMaximumWidth(245)
        self.step_selector.currentIndexChanged.connect(self.navigate_to_step)
        navigation.addWidget(self.step_selector)
        self.stage_hint = self._texts.label()
        self.stage_hint.setWordWrap(True)
        self.stage_hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.stage_hint.installEventFilter(self)
        self.application_page.statusChanged.connect(
            lambda text: self.stage_hint.setText(text) if self.tabs.currentIndex() == 8 else None)
        self.measurement_page.statusChanged.connect(
            lambda text: self.stage_hint.setText(text) if self.tabs.currentIndex() == 9 else None)
        self.report_page.statusChanged.connect(
            lambda text: self.stage_hint.setText(text) if self.tabs.currentIndex() == 10 else None)
        navigation.addWidget(self.stage_hint, 1)
        self.next_page = self._ui_button(self.next_step_caption, lambda: self.navigate_to_step(self.tabs.currentIndex()+1), navigation)
        style_action(self.next_page, primary=True)
        outer.addLayout(navigation)
        bottom = QHBoxLayout()
        self.status = self._texts.label(lambda: self.tr("Готово"))
        bottom.addWidget(self.status, 1)
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumWidth(280)
        bottom.addWidget(self.progress_bar)
        self.cancel_button = self._ui_button(lambda: self.tr("Остановить расчёт"), self.cancel_work, bottom)
        self.cancel_button.setEnabled(False)
        outer.addLayout(bottom)
        yield 'CONTINUE'
        self.setCentralWidget(central)
        self.tabs.currentChanged.connect(self.page_changed)
        self.experiment_page.statusChanged.connect(lambda _: self.page_changed() if self.tabs.currentIndex() == 11 else None)
        self.generalization_page.statusChanged.connect(lambda _: self.page_changed() if self.tabs.currentIndex() == 12 else None)
        self._preview_key = None
        self._set_shortcuts()
        self._locale_view = None
        self._locale_view_timer = QTimer(self, singleShot=True)
        self._locale_view_timer.timeout.connect(self.restore_locale_view)
        self._texts.language.language_changing.connect(self.capture_locale_view)
        self._texts.refresh_started.connect(self.capture_locale_view)
        self._texts.refresh_finished.connect(lambda: self._locale_view_timer.start(0) if self._locale_view else None)
        yield 'HANDOFF'
        if initial_project:
            if (Path(initial_project)/'.remote-authority.json').exists():
                self.remote_archive_path=Path(initial_project)
                self.project_label.set_message(lambda: self.tr("Архив проекта · запись передана серверу"))
                self.status.set_message(lambda: self.tr("Откройте «Сервер · задания» для сверки переноса и продолжения удалённого маршрута."))
            else:self.set_project(initial_project)
        self.refresh()
        self.page_changed()
        fit_available(self,1480,920)
        self.fit_workspace_details()
        guard_form_wheels(self.step_selector)
        # The bounded cold-start loop is only safe before the first workspace
        # becomes interactive. Later windows load their offline page normally;
        # a nested event loop here could re-enter navigation in mid-construction.
        if not self.workspace_router._seen_window:
            self.analysis_report_panel.finish_browser_startup()
        self.workspace_router.register(self);self.workspace_router.update_contexts()

    def workspace_title(self):
        if self.project:
            return f"{PRODUCT_NAME} · {self.project.meta('title')} · {__version__}"
        return f"{PRODUCT_NAME} · {__version__}"

    def eventFilter(self, watched, event):
        if event.type() == QEvent.ToolTip:
            if watched is self.project_label:
                watched.setToolTip(self.context_label.text())
            elif watched is self.stage_hint:
                watched.setToolTip(watched.text())
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "stage_hint"):
            self.fit_workspace_details()

    def fit_workspace_details(self):
        compact = self.height() < 560
        self.context_label.setVisible(not compact)
        self.project_label.setWordWrap(not compact)
        self.stage_hint.setWordWrap(not compact)
        # The same editing tools remain available at the top of the sidebar.
        self.annotation_quickbar.setVisible(not compact)

    def language_change_blocked(self):
        return getattr(self, "canvas", None) is not None and self.canvas.gesture_active()

    def capture_locale_view(self):
        if (self._locale_view is None and self.editor is not None
                and self.tabs.currentIndex() == 5 and not self.canvas.auto_fit):
            center = self.canvas.mapToScene(self.canvas.viewport().rect().center())
            self._locale_view = (self.editor, self.canvas.transform(), center)

    def restore_locale_view(self):
        view, self._locale_view = self._locale_view, None
        if view is None:
            return
        editor, transform, center = view
        if self.editor is editor and self.tabs.currentIndex() == 5 and self.canvas.transform() == transform:
            self.canvas.centerOn(center)

    def workspace_caption(self):
        from .project_workspaces import context_label
        if self.project:
            return context_label(self.project, self.experiment_root, self.experiment_registry)
        if self.remote_archive_path:
            return self.tr("Архив · запись передана серверу · {path}").format(path=self.remote_archive_path)
        return self.tr("Проект ещё не выбран")

    def update_project_context(self,rows=None):
        self.setWindowTitle(self.workspace_title())
        self.context_label.set_message(self.workspace_caption)
        self.project_selector.blockSignals(True);self.project_selector.clear()
        choices=list(rows or self.workspace_router.project_rows())
        if self.project and str(self.project.directory) not in {str(Path(p).resolve()) for _,p in choices}:choices.append((self.project.meta('title'),str(self.project.directory)))
        for title,path in choices:self.project_selector.addItem(title,str(Path(path).resolve()))
        active_path=self.project.directory if self.project else self.remote_archive_path
        if active_path:self.project_selector.setCurrentIndex(self.project_selector.findData(str(active_path)))
        self.project_selector.blockSignals(False)

    def select_project_context(self,*_):
        path=self.project_selector.currentData()
        if path and (not self.project or Path(path)!=self.project.directory):
            self.guard(lambda:self.workspace_router.activate(self,path))

    def open_operation_queue(self):
        from .operation_queue_ui import OperationQueue
        router=self.workspace_router
        if getattr(router,'queue',None) is None:
            router.queue=OperationQueue(router)
            router.queue.destroyed.connect(lambda *_:setattr(router,'queue',None))
        if router.queue.isMinimized():
            router.queue.showNormal()
        else:
            router.queue.show()
        router.queue.raise_()
        router.queue.activateWindow()

    def analysis_report_context(self,*_):
        if self.report_page.tabs.currentWidget() is self.analysis_report_panel:
            if self._legacy_report_caption is None:self._legacy_report_caption=self.report_page.summary.text()
            self.report_page.summary.setText(self.analysis_report_panel.summary.text())
            if hasattr(self,'stage_hint'):self.stage_hint.setText(source_text(self.analysis_report_panel.summary))
            if hasattr(self,'status'):self.status.setText(source_text(self.analysis_report_panel.summary))
        elif self._legacy_report_caption is not None:
            self.report_page.summary.setText(self._legacy_report_caption);self._legacy_report_caption=None

    def open_analysis_report(self,path):
        self.analysis_report_panel.open_report(path)
        self.report_page.tabs.setCurrentWidget(self.analysis_report_panel)
        self.tabs.setCurrentIndex(10)

    def _ui_button(self, formatter, callback, layout, *, guarded=False):
        factory = self._action if guarded else button
        control = factory("", callback, layout)
        self._texts.bind(control.setText, formatter)
        return control

    def _ui_tab(self, tabs, page, caption):
        tabs.addTab(page, "")
        self._texts.bind(lambda text: tabs.setTabText(tabs.indexOf(page), text), caption)

    def _page(self, title):
        page = QWidget()
        layout = QVBoxLayout(page)
        self._ui_tab(self.tabs, page, title)
        return layout

    def _action(self, text, callback, layout):
        result = button(text, lambda: self.guard(callback), layout)
        self.action_buttons.append(result)
        return result

    def _scene_context(self, layout):
        label = QLabel(ui("Выберите сцену в разделе CZI и метаданные"))
        label.setWordWrap(True)
        label.setTextFormat(Qt.PlainText)
        self.scene_contexts.append(label)
        layout.addWidget(label)

    def _sources_page(self):
        layout = self._page(lambda: self.tr("1 · CZI и метаданные"))
        line = QHBoxLayout()
        self._action(ui("Добавить CZI63x"), self.import_files, line)
        self._action(ui("Соответствие каналов"), self.channel_dialog, line)
        self._action(ui("Полные метаданные"), self.show_metadata, line)
        line.addStretch()
        layout.addLayout(line)
        self.source_search = QLineEdit()
        self.source_search.setClearButtonEnabled(True)
        self.source_search.setPlaceholderText(ui("Найти CZI или сцену…"))
        self.source_search.textChanged.connect(self.filter_sources)
        layout.addWidget(self.source_search)
        self.sources = table([ui("Сцена"), "CZI", "Z", ui("Каналы"), ui("XY, мкм"), ui("Z, мкм"), ui("Состояние")])
        self.sources.itemSelectionChanged.connect(self.select_scene)
        layout.addWidget(self.sources, 2)
        self.source_details = text_panel()
        layout.addWidget(self.source_details, 1)
        layout.addWidget(QLabel(ui("Источник остаётся нативным и неизменным. Сцены и каналы не увеличивают биологическое n.")))

    def _rating_page(self):
        layout = self._page(lambda: self.tr("2 · Пригодность"))
        self._scene_context(layout)
        line = QHBoxLayout()
        self._action(ui("Пересчитать RANK3 из измерений…"), self.import_components, line)
        self._action(ui("Новые измерения Cellpose…"), self.measure_suitability, line)
        self._action(ui("Импортировать внешнюю партию…"), self.import_external_batch, line)
        layout.addLayout(line)
        filters = QHBoxLayout()
        self.rating_scene_only = QCheckBox(ui("Только выбранная сцена"))
        self.rating_scene_only.setChecked(True)
        self.rating_target = QComboBox()
        self.rating_target.addItem(ui("Все каналы"), None)
        for key, name in TARGET_NAMES.items():
            self.rating_target.addItem(name, key)
        self.rating_profile = QComboBox()
        self.rating_profile.addItem(ui("Все профили"), None)
        self.rating_count = QLabel()
        for w in [self.rating_scene_only, self.rating_target, self.rating_profile, self.rating_count]:
            filters.addWidget(w)
        filters.addStretch()
        layout.addLayout(filters)
        self.rating_scene_only.toggled.connect(self.refresh_rating)
        self.rating_target.currentIndexChanged.connect(self.refresh_rating)
        self.rating_profile.currentIndexChanged.connect(self.refresh_rating)
        self.rating_table = table([ui("Сцена"), ui("Канал"), ui("Q3 · условный / весь Z"), ui("H3 · условный / core"), ui("Строгая H3"), ui("Профиль"), ui("Покрытие Q / core H"), ui("Статус")])
        self.rating_table.itemSelectionChanged.connect(self.show_rating_details)
        layout.addWidget(self.rating_table)
        self.rating_details = text_panel()
        self.rating_details.setMaximumHeight(200)
        layout.addWidget(self.rating_details)
        self.rating_info = QLabel(ui("Пропуск, точный ноль и отсутствие кандидатов имеют разные состояния. Условный рейтинг не означает научную квалификацию."))
        self.rating_info.setWordWrap(True)
        layout.addWidget(self.rating_info)

    def _window_page(self):
        layout = self._page(lambda: self.tr("3 · Общее Z-окно"))
        self._scene_context(layout)
        line = QHBoxLayout()
        self._action(ui("Рассчитать raw Z-окно выбранной сцены"), self.calculate_window, line)
        layout.addLayout(line)
        self.window_warning = QLabel()
        self.window_warning.setWordWrap(True)
        self.window_warning.setStyleSheet("QLabel {background:#fff1ce; color:#503c10; padding:8px;}")
        layout.addWidget(self.window_warning)
        self.window_table = table(["Z · с 1", "AF488 raw", "AF647 raw", "DAPI raw"])
        layout.addWidget(self.window_table, 2)
        self.window_info = text_panel()
        layout.addWidget(self.window_info, 1)

    def _preparation_page(self):
        layout = self._page(lambda: self.tr("4 · Изображения 512×512"))
        self._scene_context(layout)
        line = QHBoxLayout()
        self._action(ui("Загрузить RAW выбранной сцены"), self.load_selected_raw, line)
        self._action(ui("Новая версия подготовки"), self.prepare_scene, line)
        self._action(ui("Импортировать W/V с манифестом…"), self.import_prepared, line)
        self._action(ui("Сохранить W/V в OME-TIFF"), self.export_prepared_images, line)
        layout.addLayout(line)
        from .preparation_ui import PreparationRunsPanel
        self.preparation_runs = PreparationRunsPanel()
        self.preparation_runs.resumeRequested.connect(lambda value:self.guard(lambda:self.resume_preparation(value)))
        self.preparation_runs.controlRequested.connect(lambda value:self.guard(lambda:self.control_preparation(value)))
        self.preparation_runs.failed.connect(self.show_error)
        layout.addWidget(self.preparation_runs)
        self.preparation_info = text_panel()
        self.preparation_info.setMaximumHeight(130)
        layout.addWidget(self.preparation_info)
        from .image_view import PreparedViewer
        self.prepared_viewer = PreparedViewer(TARGET_NAMES)
        layout.addWidget(self.prepared_viewer, 1)
        note = QLabel(ui("W — рабочие цифровые интенсивности; V — просмотр. Полный FOV, одно XY512, приобретённые Z. Подготовка не использует маски."))
        note.setWordWrap(True)
        layout.addWidget(note)

    def _sampling_page(self):
        layout = self._page(lambda: self.tr("5 · Выборка"))
        line = QHBoxLayout()
        self.policy_combo = QComboBox()
        self.policy_combo.addItem(ui("Принятая предварительная партия · профиль DAPI"), "OWNER_ACCEPTED_PRELIMINARY_PROFILE")
        from .sampling_preliminary import MODE
        self.policy_combo.addItem(ui("Текущий предварительный рейтинг этого проекта"), MODE)
        self.policy_combo.addItem(ui("Финальная квалифицированная выборка"), "FINAL")
        line.addWidget(self.policy_combo, 1)
        self._action(ui("Рассчитать 2 TRAIN + 4 CHECK"), self.calculate_sample, line)
        self._action(ui("Зафиксировать состав"), self.freeze_sample, line).setObjectName("samplingFreeze")
        self._action(ui("Создать задания разметки"), self.create_tasks, line).setObjectName("samplingTasks")
        layout.addLayout(line)
        review = QHBoxLayout()
        self._action(ui("Подобрать новый CHECK"), self.preview_independent_check, review).setObjectName("samplingReplaceCheck")
        self.close_check_preview = self._action(ui("Закрыть черновик CHECK"), self.discard_check_preview, review)
        self.close_check_preview.setObjectName("samplingDiscardCheck")
        self.close_check_preview.hide()
        review.addStretch(1)
        layout.addLayout(review)
        self.sample_table = table([ui("Слот"), ui("Роль"), ui("Сцена"), "Z · с 1", ui("Квантиль"), "H488", "H647", "HDAPI"])
        self.sample_table.setObjectName("samplingTable")
        layout.addWidget(self.sample_table, 2)
        self.sample_info = text_panel()
        self.sample_info.setObjectName("samplingInfo")
        layout.addWidget(self.sample_info, 1)
        note = QLabel(ui("Для нового проекта выберите «Текущий предварительный рейтинг этого проекта». "
                      "Состав фиксируется до разметки; CHECK сохраняет контрольную роль."))
        note.setWordWrap(True)
        layout.addWidget(note)

    def _annotation_page(self):
        layout = self._page(lambda: self.tr("6 · Интерактивная аннотация"))
        filters = QHBoxLayout()
        self.task_search = QLineEdit()
        self._texts.bind(self.task_search.setPlaceholderText, lambda: self.tr('Найти сцену или задание…'))
        self.task_search.setClearButtonEnabled(True)
        filters.addWidget(self.task_search,1)
        self.task_role = QComboBox()
        self._texts.combo_item(self.task_role, lambda: self.tr("Все роли"), None)
        for role in ("TRAIN","CHECK"):
            self.task_role.addItem(role, role)
        filters.addWidget(self.task_role)
        self.task_target = QComboBox();self._texts.combo_item(self.task_target, lambda: self.tr('Все каналы'), None)
        for target in TARGETS:
            self._texts.combo_item(self.task_target, lambda t=target: self.annotation_channel(t), target)
        filters.addWidget(self.task_target)
        self.task_history = QCheckBox()
        self._texts.bind(self.task_history.setText, lambda: self.tr("Показывать прежние версии"))
        filters.addWidget(self.task_history)
        layout.addLayout(filters)
        line = QHBoxLayout()
        self.task_combo = QComboBox()
        self.task_combo.setMinimumContentsLength(22)
        self.task_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.task_combo.setMaxVisibleItems(18)
        self.task_combo.currentIndexChanged.connect(self.open_task)
        line.addWidget(self.task_combo, 1)
        self.task_previous = self._ui_button(lambda: self.tr('← Задание'),lambda:self.task_combo.setCurrentIndex(self.task_combo.currentIndex()-1),line)
        self.task_next = self._ui_button(lambda: self.tr('Задание →'),lambda:self.task_combo.setCurrentIndex(self.task_combo.currentIndex()+1),line)
        self.task_count = QLabel();line.addWidget(self.task_count)
        self._ui_button(lambda: self.tr("Импортировать пакет разметки…"), self.import_annotation_package, line, guarded=True)
        layout.addLayout(line)
        self._task_filter_values = ('',None,None,False)
        self.task_search.textChanged.connect(self.refresh_tasks)
        self.task_role.currentIndexChanged.connect(self.refresh_tasks)
        self.task_target.currentIndexChanged.connect(self.refresh_tasks)
        self.task_history.toggled.connect(self.refresh_tasks)
        self.annotation_quickbar=QWidget()
        quick=QHBoxLayout(self.annotation_quickbar);quick.setContentsMargins(0,0,0,0)
        self.annotation_tool_buttons={}
        for value, label in (
            ("select", lambda: self.tr("Выбрать · A")),
            ("brush", lambda: self.tr("Кисть · B")),
            ("erase", lambda: self.tr("Ластик · E")),
            ("outline", lambda: self.tr("Обводка · C")),
            ("fill", lambda: self.tr("Заливка · G")),
            ("split_component", lambda: self.tr("Отделить · D")),
            ("relabel_rectangle", lambda: self.tr("Новые ID рамкой · T")),
            ("pan", lambda: self.tr("Рука · H")),
        ):
            control = self._ui_button(label, lambda checked=False, v=value: self.tool_combo.setCurrentIndex(self.tool_combo.findData(v)), quick)
            control.setCheckable(True);control.setAutoDefault(False)
            self.annotation_tool_buttons[value]=control
        layout.addWidget(self.annotation_quickbar)
        split = QSplitter()
        controls = QWidget()
        self.annotation_controls = controls
        tools = QVBoxLayout(controls)
        display = QGroupBox()
        self._texts.bind(display.setTitle, lambda: self.tr("Изображение и слои"))
        display_layout = QVBoxLayout(display)
        visible=QHBoxLayout()
        self.mask_visible, self.id_visible = QCheckBox(), QCheckBox()
        self._texts.bind(self.mask_visible.setText, lambda: self.tr("Маски · M"))
        self._texts.bind(self.id_visible.setText, lambda: self.tr("Подписи ID · I"))
        for box in (self.mask_visible,self.id_visible):
            box.setChecked(True);box.toggled.connect(self.visibility_changed);visible.addWidget(box)
        display_layout.addLayout(visible)
        self.view_combo = QComboBox()
        self._texts.combo_item(self.view_combo, lambda: self.tr("V · просмотр  /  V"), "V")
        self._texts.combo_item(self.view_combo, lambda: self.tr("W · рабочие интенсивности  /  V"), "W")
        self.view_combo.currentIndexChanged.connect(self.view_changed);display_layout.addWidget(self.view_combo)
        opacity=QHBoxLayout();opacity.addWidget(self._texts.label(lambda: self.tr('Заливка масок')))
        self.mask_opacity=QSlider(Qt.Horizontal);self.mask_opacity.setRange(0,80);self.mask_opacity.setValue(41)
        self.opacity_label=QLabel('41%');opacity.addWidget(self.mask_opacity,1);opacity.addWidget(self.opacity_label)
        self.mask_opacity.valueChanged.connect(self.opacity_changed);display_layout.addLayout(opacity)
        tools.addWidget(display)
        self.tool_combo = QComboBox()
        for value, label in (
            ("select", lambda: self.tr("Выбрать объект")),
            ("brush", lambda: self.tr("Кисть")),
            ("erase", lambda: self.tr("Ластик выбранного ID")),
            ("fill", lambda: self.tr("Заливка замкнутой области")),
            ("contour", lambda: self.tr("Обводка → заполнить")),
            ("outline", lambda: self.tr("Свободная обводка с заполнением · C")),
            ("pan", lambda: self.tr("Перемещение изображения · H")),
            ("split_component", lambda: self.tr("Отделить фрагмент в новый ID · D")),
            ("relabel_rectangle", lambda: self.tr("Назначить новые ID рамкой · T")),
            ("split", lambda: self.tr("Разделить выбранный объект")),
            ("delete_rectangle", lambda: self.tr("Удалить через прямоугольник")),
            ("delete_polygon", lambda: self.tr("Удалить через полигон")),
            ("unknown", lambda: self.tr("Отметить unknown support")),
            ("known", lambda: self.tr("Отметить известную поддержку")),
            ("positive", lambda: self.tr("microSAM · positive точка")),
            ("negative", lambda: self.tr("microSAM · negative точка")),
            ("box", lambda: self.tr("microSAM · рамка")),
        ):
            self._texts.combo_item(self.tool_combo, label, value)
        self.tool_combo.currentIndexChanged.connect(self.annotation_tool_changed)
        self._texts.bind(self.tool_combo.setToolTip, lambda: self.tr("Выберите действие, затем работайте на приобретённом YX. Enter завершает контур; Escape отменяет незавершённый жест."))
        tools.insertWidget(0, self.tool_combo)
        self.tool_hint = self._texts.label();self.tool_hint.setWordWrap(True);tools.addWidget(self.tool_hint)
        form = QFormLayout()
        self.object_id = ObjectIdBox()
        form.addRow(self._texts.label(lambda: self.tr("Выбранный ID")), self.object_id)
        self.object_id.valueChanged.connect(lambda _: self.render_annotation())
        self.brush_radius = QSpinBox()
        self.brush_radius.setRange(1, 100)
        self.brush_radius.setValue(5)
        form.addRow(self._texts.label(lambda: self.tr("Радиус кисти, px")), self.brush_radius)
        tools.addLayout(form)
        new_line = QHBoxLayout()
        self._ui_button(lambda: self.tr("Новый ID · N"), self.select_new_id, new_line)
        self._ui_button(lambda: self.tr("Вписать · F"), lambda: self.canvas.fit_image(), new_line)
        tools.addLayout(new_line)
        tool_tabs = QTabWidget()
        tool_tabs.setMaximumHeight(225)
        groups = []
        for title in (lambda: self.tr("Правка"), lambda: self.tr("Область"),
                      lambda: self.tr("ID через Z"), lambda: "microSAM"):
            page = QWidget()
            group = QVBoxLayout(page)
            self._ui_tab(tool_tabs, page, title)
            groups.append(group)
        edit_tools, region_tools, link_tools, sam_tools = groups
        tools.addWidget(tool_tabs)
        self._ui_button(lambda: self.tr("Завершить контур · Enter"), lambda: self.canvas.finish_contour(), edit_tools)
        self.delete_mode = QComboBox()
        self._texts.combo_item(self.delete_mode, lambda: self.tr("Пересекающие область"), 'INTERSECTING')
        self._texts.combo_item(self.delete_mode, lambda: self.tr("Целиком внутри области"), 'FULLY_INSIDE')
        self.delete_mode.currentIndexChanged.connect(self.update_delete_preview)
        region_tools.addWidget(self.delete_mode)
        self.delete_label = self._texts.label(lambda: self.tr("Область удаления не выбрана"))
        self.delete_label.setWordWrap(True)
        region_tools.addWidget(self.delete_label)
        self._ui_button(lambda: self.tr("Подтвердить удаление ID"), lambda: self.guard(self.confirm_delete), region_tools)
        self._ui_button(lambda: self.tr("Отменить выделение удаления"), self.cancel_delete_preview, region_tools)
        pair = QHBoxLayout()
        self._ui_button(lambda: self.tr("Отменить · Ctrl+Z"), self.undo_annotation, pair)
        self._ui_button(lambda: self.tr("Вернуть · Ctrl+Shift+Z"), self.redo_annotation, pair)
        tools.addLayout(pair)
        self._ui_button(lambda: self.tr("Запомнить ID для связи через Z"), self.remember_id, link_tools)
        self._ui_button(lambda: self.tr("Связать выбранную маску с ID"), lambda: self.guard(self.link_selected), link_tools)
        self._ui_button(lambda: self.tr("Разорвать связь на этом Z"), lambda: self.edit(lambda e, z: e.unlink_on_plane(z, self.object_id.value())), link_tools)
        self._ui_button(lambda: self.tr("Объединить глобальные ID…"), lambda: self.guard(self.merge_ids), link_tools)
        self.z_link_button = self._ui_button(lambda: self.tr("Автосвязь по Z · предпросмотр · L"), lambda: self.guard(self.open_z_links), link_tools)
        self._texts.bind(self.z_link_button.setToolTip, lambda: self.tr('Предложить цепочки в текущем канале; применяются только выбранные связи. Контуры не меняются.'))
        self._ui_button(lambda: self.tr("Сохранить черновик · Ctrl+S"), lambda: self.guard(self.save_annotation_draft), tools)
        self.annotation_save_notice = self._texts.label(lambda: self.tr('Правки сохраняются автоматически; GT фиксируется отдельно.'))
        self.annotation_save_notice.setWordWrap(True)
        tools.addWidget(self.annotation_save_notice)
        self.sam_weights_label = self._texts.label()
        self.sam_weights_label.setWordWrap(True)
        sam_tools.addWidget(self.sam_weights_label)
        self._ui_button(lambda: self.tr("Получить предложение"), lambda: self.guard(self.ask_assistance), sam_tools)
        self._ui_button(lambda: self.tr("Применить предложение к ID"), lambda: self.guard(self.apply_suggestion), sam_tools)
        self._ui_button(lambda: self.tr("Очистить точки и предложение"), self.clear_prompts, sam_tools)
        for group in groups:
            group.addStretch()
        self.freeze_button = self._ui_button(lambda: self.tr("Зафиксировать версию GT"), lambda: self.guard(self.freeze_reference), tools)
        self.annotation_info = self._texts.label(lambda: self.tr("Выберите задание разметки"))
        self.annotation_info.setWordWrap(True)
        tools.addWidget(self.annotation_info)
        tools.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(controls)
        scroll.setMinimumWidth(260)
        scroll.setMaximumWidth(440)
        split.addWidget(scroll)
        self.canvas = AnnotationCanvas()
        self.canvas.setMinimumSize(280, 105)
        self.canvas.clicked.connect(self.annotation_click)
        self.canvas.strokeFinished.connect(self.annotation_stroke)
        self.canvas.contourFinished.connect(self.annotation_contour)
        self.canvas.rectangleFinished.connect(self.annotation_rectangle)
        self.canvas.layerRequested.connect(lambda amount:self.z_slider.setValue(self.z_slider.value()+amount))
        image_panel=QWidget();image_layout=QVBoxLayout(image_panel);image_layout.setContentsMargins(0,0,0,0)
        self.overlap_bar = QWidget()
        overlap_layout = QHBoxLayout(self.overlap_bar)
        overlap_layout.setContentsMargins(0, 0, 0, 0)
        self.overlap_label = self._texts.label()
        self.overlap_label.setWordWrap(True)
        overlap_layout.addWidget(self.overlap_label, 1)
        self.overlap_return = self._ui_button(lambda: self.tr("К слою маски"), self.return_to_overlap, overlap_layout)
        self.overlap_accept = self._ui_button(lambda: self.tr("Принять маску"), lambda: self.guard(self.accept_overlap), overlap_layout)
        self._ui_button(lambda: self.tr("Отбросить черновик маски"), lambda: self.guard(self.discard_overlap), overlap_layout)
        image_layout.addWidget(self.overlap_bar)
        self.overlap_bar.hide()
        image_layout.addWidget(self.canvas,1)
        self.annotation_zoom_controls=QWidget();zoom=QHBoxLayout(self.annotation_zoom_controls);zoom.setContentsMargins(0,0,0,0)
        self.drawing_label = self._texts.label()
        self.drawing_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.drawing_label.set_message(self.drawing_caption, False)
        zoom.addWidget(self.drawing_label, 1)
        self.canvas.drawingChanged.connect(lambda active: self.drawing_label.set_message(self.drawing_caption, active))
        button('−',lambda:self.canvas.zoom_by(1/(1.02 if QApplication.keyboardModifiers() & Qt.ShiftModifier else 1.10)),zoom)
        self.zoom_label=QLabel('100%');self.zoom_label.setMinimumWidth(55);zoom.addWidget(self.zoom_label)
        self.canvas.zoomChanged.connect(lambda value:self.zoom_label.setText(f'{value:.0f}%'))
        button('+',lambda:self.canvas.zoom_by(1.02 if QApplication.keyboardModifiers() & Qt.ShiftModifier else 1.10),zoom)
        self._ui_button(lambda: self.tr('Вписать · F'),self.canvas.fit_image,zoom);button('100% · 0',self.canvas.actual_size,zoom)
        from .annotation_commands import show_keyboard_help
        self._ui_button(lambda: self.tr('Функции и клавиши · F1'),lambda:show_keyboard_help(self),zoom)
        image_layout.addWidget(self.annotation_zoom_controls)
        split.addWidget(image_panel)
        split.setStretchFactor(1, 1)
        split.setSizes([350, 1100])
        layout.addWidget(split, 1)
        navigation = QHBoxLayout()
        self.previous_z = button("← Z", lambda: self.z_slider.setValue(self.z_slider.value() - 1), navigation)
        self.z_slider = QSlider(Qt.Horizontal)
        self.z_slider.setRange(0, 0)
        self.z_slider.valueChanged.connect(self.z_changed)
        navigation.addWidget(self.z_slider, 1)
        self.next_z = button("Z →", lambda: self.z_slider.setValue(self.z_slider.value() + 1), navigation)
        self.z_label = QLabel("Z —")
        navigation.addWidget(self.z_label)
        self.review_button = self._ui_button(lambda: self.tr("Проверить слой · R"), lambda: self.guard(self.mark_reviewed), navigation)
        self._texts.bind(self.review_button.setToolTip, lambda: self.tr("Подтвердить или снять проверку текущего слоя, включая фон и ID."))
        layout.addLayout(navigation)
        self.annotation_tool_changed()
        self._texts.bind(self.review_button.setText, self.review_caption)
        self._texts.observe(self.translate_task_rows)
        self._enable_annotation(False)

    def _enable_annotation(self, active):
        self.annotation_controls.setEnabled(active)
        self.annotation_quickbar.setEnabled(active)
        self.annotation_zoom_controls.setEnabled(active)
        self.canvas.setEnabled(active)
        for widget in (self.z_slider,self.previous_z,self.next_z,self.review_button,self.overlap_bar):
            widget.setEnabled(active)
        if active:self.freeze_button.setEnabled(not self.task.get('stale',False))

    def clear_annotation_context(self, message=None):
        self.editor = self.task = self.image_arrays = None
        self.suggestion = None
        self.prompt_points,self.prompt_labels,self.prompt_box = [],[],None
        self.delete_preview,self.link_id = None,None
        self.canvas.clear_plane()
        self.overlap_bar.hide()
        for widget in (self.object_id,self.z_slider):widget.blockSignals(True)
        self.object_id.setValue(0);self.z_slider.setRange(0,0)
        for widget in (self.object_id,self.z_slider):widget.blockSignals(False)
        self.z_label.setText("Z —")
        self.delete_label.set_message(lambda: self.tr("Область удаления не выбрана"))
        self.annotation_info.set_message(message or (lambda: self.tr("Выберите задание разметки")))
        self._enable_annotation(False)

    def refresh_tasks(self, *_):
        if self.project is None:return
        all_tasks = self.project.list('annotation_task')
        values = (self.task_search.text(),self.task_role.currentData(),self.task_target.currentData(),self.task_history.isChecked())
        query,role,target,history = values;query=query.casefold().strip()
        sample = self.project.get('sample','current') or {}
        slots = {s['scene_key']:s.get('slot',99) for s in sample.get('selected',[])}
        use_current = sample.get('check_replacement')
        def previous_task(t):
            return t.get('stale') or bool(use_current and t['scene_key'] not in slots)
        tasks = [t for t in all_tasks if (history or not previous_task(t))
                 and (role is None or t['role'].removeprefix('DEMO_').startswith(role))
                 and (target is None or t['target']==target)
                 and (not query or query in (t['name']+' '+t['role']+' '+t['target']).casefold())]
        tasks.sort(key=lambda t:(slots.get(t['scene_key'],99),t['scene_key'],TARGETS.index(t['target']),t['id']))
        saved_task = (self.navigation.get('last_task', self.project.setting('last_task'))
                      if self.navigation else self.project.setting('last_task'))
        previous = self.task_combo.currentData() or saved_task
        ids = [t['id'] for t in tasks]
        chosen = previous if previous in ids else ids[0] if ids else None
        if self.suggestion is not None and self.task and chosen != self.task['id']:
            if QMessageBox.question(self,ui('Предложение помощника'),ui('Отбросить неприменённое предложение и изменить список заданий?')) != QMessageBox.Yes:
                widgets=(self.task_search,self.task_role,self.task_target,self.task_history)
                for w in widgets:w.blockSignals(True)
                old=self._task_filter_values
                self.task_search.setText(old[0]);self.task_role.setCurrentIndex(self.task_role.findData(old[1]))
                self.task_target.setCurrentIndex(self.task_target.findData(old[2]));self.task_history.setChecked(old[3])
                for w in widgets:w.blockSignals(False)
                return
            self.suggestion=None
        self._task_filter_values=values
        self.task_combo.blockSignals(True);self.task_combo.clear()
        for task in tasks:
            caption = (task["name"], task["target"], task["role"], bool(previous_task(task)))
            self.task_combo.addItem(self.task_caption(*caption), task["id"])
            self.task_combo.setItemData(self.task_combo.count()-1, caption, Qt.UserRole+1)
        self.task_combo.setCurrentIndex(self.task_combo.findData(chosen));self.task_combo.blockSignals(False)
        self.task_count.setText(f'{len(tasks)} / {len(all_tasks)}')
        self.update_task_navigation()
        if chosen is None:
            if self.editor:self.editor.save()
            self.clear_annotation_context(lambda: self.tr("Нет заданий по выбранным фильтрам. Измените поиск, роль или канал."))
        elif self.task is None or self.task['id'] != chosen:
            self.open_task()

    def task_caption(self, name, target, role, previous_version):
        channel_suffix = " · " + TARGET_NAMES[target]
        if name.endswith(channel_suffix):
            name = name.removesuffix(channel_suffix) + " · " + self.annotation_channel(target)
        caption = name + " · " + role
        return self.tr("ПРЕЖНЯЯ ВЕРСИЯ · {task}").format(task=caption) if previous_version else caption

    def translate_task_rows(self):
        with QSignalBlocker(self.task_combo):
            for index in range(self.task_combo.count()):
                caption = self.task_combo.itemData(index, Qt.UserRole+1)
                if caption is not None:
                    self.task_combo.setItemText(index, self.task_caption(*caption))

    def annotation_channel(self, target):
        return {
            "488_soma": self.tr("AF488 · сомы"),
            "647_soma": self.tr("AF647 · сомы"),
            "DAPI_nucleus": self.tr("DAPI · все ядра"),
        }[target]

    def drawing_caption(self, active):
        if active:
            return self.tr("РИСОВАНИЕ · Пробел — закончить · Esc — отменить")
        return self.tr("Пробел — рисование без удержания")

    def review_caption(self):
        if self.editor is not None and self.editor.review[self.z_slider.value()]:
            return self.tr("✓ Снять проверку · R")
        return self.tr("Проверить слой · R")

    def update_task_navigation(self):
        index,n=self.task_combo.currentIndex(),self.task_combo.count()
        self.task_previous.setEnabled(self.worker is None and index>0)
        self.task_next.setEnabled(self.worker is None and 0<=index<n-1)

    def _set_shortcuts(self):
        from .annotation_commands import AnnotationCommands
        self.annotation_commands=AnnotationCommands(self)

    def annotation_tool_changed(self,*_):
        value=self.tool_combo.currentData()
        self.canvas.set_tool(value)
        for name,control in self.annotation_tool_buttons.items():control.setChecked(name==value)
        self.tool_hint.set_message(self.annotation_tool_hint, value)

    def annotation_tool_hint(self, tool):
        hints = {
            "select": self.tr("A: щёлкните по объекту. Tab / Shift+Tab перебирают ID текущего Z."),
            "brush": self.tr("B: ведите с ЛКМ. Пробел начинает / заканчивает штрих без удержания. Один жест — одна правка."),
            "erase": self.tr("E: стирается только выбранный ID. Esc отменяет незавершённый штрих."),
            "outline": self.tr("C: обведите с ЛКМ или через Пробел. Конец штриха замыкает и заполняет контур; Ctrl+Z отменяет."),
            "contour": self.tr("Щелчки задают вершины. Enter / правая кнопка замыкают и заполняют; Backspace убирает вершину."),
            "fill": self.tr("G: выберите ID, затем щёлкните в замкнутой области."),
            "split_component": self.tr("D: щёлкните по отдельному фрагменту уже применённой маски с общим ID. Новый ID действует на текущем слое."),
            "relabel_rectangle": self.tr("T: протяните рамку на текущем слое. При отпускании каждый фрагмент целиком внутри получит свой новый ID. Esc отменяет рамку."),
            "split": self.tr("Выберите общий ID и обведите часть маски. Enter присвоит ей новый ID на текущем слое."),
            "pan": self.tr("H: перетаскивайте увеличенное изображение. F — вписать, 0 — 100%."),
        }
        return hints.get(tool, self.tr("Работайте на текущем приобретённом YX. F1 — функции и клавиши."))

    def opacity_changed(self,value):
        self.opacity_label.setText(str(value)+'%')
        if self.editor:
            self.editor.settings['mask_opacity_percent']=value;self.editor.save()
        self.render_annotation()

    def _route_rows(self):
        from .readiness import route_readiness
        rows = route_readiness(self.project, self.scene_id, application_path=self.application_page.runs.currentData(), measurement_path=self.measurement_page.runs.currentData(), report_path=self.report_page.releases.currentData(), report_state=self.report_page.selected_state)
        summary = self.experiment_page.summary.text()
        rows.append(dict(title=ui('Эксперимент 2×4'), state=summary.split(' · ')[0], detail=summary))
        summary = self.generalization_page.summary.text()
        rows.append(dict(title=ui('Исследование переноса'), state=summary.split(' · ')[0], detail=summary))
        return rows

    def _research_busy_changed(self, busy):
        self.tabs.tabBar().setEnabled(not self.navigation_busy())
        self.new_button.setEnabled(not busy and self.worker is None)
        self.open_button.setEnabled(not busy and self.worker is None)
        self.page_changed()
        if not busy and self._closing:
            self.close()

    def navigation_busy(self):
        return self.worker is not None or self.generalization_page.busy or self._dependency_busy

    def show_dependencies(self):
        project=self.require_project()
        if self.navigation_busy():raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь текущей операции.'))
        from .dependency_ui import DependencyDialog
        dialog=DependencyDialog(project.directory,self);self._dependency_dialog=dialog
        dialog.setAttribute(Qt.WA_DeleteOnClose);dialog.setModal(True)
        def busy(value):self._dependency_busy=value;self._research_busy_changed(self.navigation_busy())
        def finished(*_):
            self._dependency_dialog=None;self._dependency_busy=False;self._research_busy_changed(self.navigation_busy())
        def bind(value):
            from .dependency_inventory import register_binding
            register_binding(project,value)
        def relocate(value):
            from .source_locator import commit_relocation
            commit_relocation(project,value);self.refresh()
        dialog.commit_binding=bind;dialog.commit_relocation=relocate
        dialog.busyChanged.connect(busy);dialog.finished.connect(finished)
        dialog.navigate.connect(self.navigate_to_step);dialog.show()

    def navigate_to_step(self, index):
        if self.navigation_busy() or not 0 <= index < self.tabs.count() or not self.tabs.isTabEnabled(index):
            # A queued selector/map click must not bypass a worker's ownership.
            self.step_selector.blockSignals(True)
            self.step_selector.setCurrentIndex(self.tabs.currentIndex())
            self.step_selector.blockSignals(False)
            return False
        self.tabs.setCurrentIndex(index)
        return True

    def step_title(self, index):
        return self.tabs.tabText(index).split(" · ", 1)[-1]

    def next_step_caption(self):
        next_index = self.tabs.currentIndex() + 1
        if next_index < self.tabs.count():
            return self.tr("Далее: {step} →").format(step=self.step_title(next_index))
        return self.tr("Далее →")

    def page_changed(self, *_):
        if self.navigation and self.project:self.navigation.set('last_step',self.tabs.currentIndex())
        index = self.tabs.currentIndex()
        self.step_selector.blockSignals(True)
        self.step_selector.setCurrentIndex(index)
        self.step_selector.blockSignals(False)
        busy = self.navigation_busy()
        self.step_selector.setEnabled(not busy)
        rows = self._route_rows()
        self.stage_hint.setText(rows[index]["state"] + " · " + rows[index]["detail"])
        if self.project is None:
            self.stage_hint.set_message(lambda: self.tr("Создайте или откройте проект одного образца."))
        elif index == 5:
            self.stage_hint.set_message(self.annotation_stage_caption, *rows[index]["annotation_counts"])
        if index == 8: self.stage_hint.setText(source_text(self.application_page.summary))
        if index == 9: self.stage_hint.setText(source_text(self.analysis_page.summary))
        if index == 10: self.stage_hint.setText(source_text(self.report_page.summary))
        if index == 11: self.stage_hint.setText(source_text(self.experiment_page.summary))
        if index == 12: self.stage_hint.setText(source_text(self.generalization_page.summary))
        self.previous_page.setEnabled(index > 0 and not busy)
        self.next_page.setEnabled(index < len(rows)-1 and not busy)
        self.next_page.setVisible(index < len(rows)-1)
        if index < len(rows)-1:
            self.next_page.setText(self.next_step_caption())
        if self.worker is None:
            self.progress_bar.setVisible(False)
            self.status.set_message(lambda i: self.tr("Шаг {number} · {step}").format(number=i+1, step=self.step_title(i)), index)
        if index == 3:
            self.guard(self.refresh_prepared_view)

    def annotation_stage_caption(self, tasks, references, human, history):
        state = (self.tr("Есть человеческие версии") if human else
                 self.tr("Есть тестовые версии") if references else
                 self.tr("Нужна новая фиксация") if history else self.tr("Ожидает проверки"))
        detail = self.tr("Заданий: {tasks}; актуальных версий: {refs}, человеческих: {human}; в истории: {history}. "
                         "Актуальность проверена по метаданным; целостность файлов проверяется при использовании.")
        return state + " · " + detail.format(tasks=tasks, refs=references, human=human, history=history)

    def show_route_map(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(ui("Маршрут проекта → эксперимент · biological n из реестра"))
        layout = QVBoxLayout(dialog)
        note = QLabel(ui("Состояния относятся к текущим записям проекта. Техническое выполнение, человеческая GT и научная квалификация учитываются отдельно."))
        note.setWordWrap(True)
        layout.addWidget(note)
        view = table([ui("Шаг"), ui("Состояние"), ui("Что доступно / что требуется")])
        rows = self._route_rows()
        view.setRowCount(len(rows))
        view.setWordWrap(True)
        for i, row in enumerate(rows):
            for j, value in enumerate([str(i+1)+" · "+row["title"], row["state"], row["detail"]]):
                view.setItem(i, j, QTableWidgetItem(value))
        view.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        view.resizeRowsToContents()
        layout.addWidget(view, 1)
        def navigate():
            if view.currentRow() >= 0 and self.navigate_to_step(view.currentRow()):
                dialog.accept()
        go = button(ui("Перейти к выбранному шагу"), navigate, layout)
        def update_navigation():
            busy = self.navigation_busy()
            go.setEnabled(not busy and view.currentRow() >= 0)
            go.setToolTip(ui('Переход доступен после завершения фоновой операции.') if busy else ui('Открыть выбранный шаг.'))
        update_navigation()
        view.itemSelectionChanged.connect(update_navigation)
        timer = QTimer(dialog)
        timer.setInterval(250)
        timer.timeout.connect(update_navigation)
        timer.start()
        view.doubleClicked.connect(navigate)
        button(ui("Закрыть"), dialog.accept, layout)
        fit_available(dialog, 1150, 570)
        dialog.exec()
        timer.stop()

    def filter_sources(self, *_):
        query = self.source_search.text().casefold().strip()
        for row in range(self.sources.rowCount()):
            name = join_text(' ', (self.sources.item(row, col).text() for col in (0, 1) if self.sources.item(row, col)))
            self.sources.setRowHidden(row, bool(query and query not in name.casefold()))

    def refresh_rating(self, *_):
        if self.project is None:
            return
        rating = self.project.get("rating", "current") or {}
        all_rows = rating.get("rows", [])
        from .scoring_requirements import numeric_completeness
        status = numeric_completeness(all_rows, 3*len(self.project.list('scene')))
        self.rating_info.setText(ui('Численные оценки: Q3 {0}/{1}; H3 {2}/{3}. ', (status['numeric_Q3']), (status['expected_rows']), (status['numeric_H3']), (status['expected_rows']))
            + (ui("Для C отсутствуют независимые номинации. ") if status['objects_missing_nomination_evidence'] else "")
            + ui("Пропуски не заменяются нулями. Полнота файлов и численная полнота показаны отдельно."))
        profiles = sorted({r["profile_id"] for r in all_rows})
        selected_profile = self.rating_profile.currentData()
        if [self.rating_profile.itemData(i) for i in range(1, self.rating_profile.count())] != profiles:
            self.rating_profile.blockSignals(True)
            self.rating_profile.clear()
            self.rating_profile.addItem(ui("Все профили"), None)
            for p in profiles:
                self.rating_profile.addItem(p, p)
            self.rating_profile.setCurrentIndex(max(0, self.rating_profile.findData(selected_profile)))
            self.rating_profile.blockSignals(False)
        target, profile = self.rating_target.currentData(), self.rating_profile.currentData()
        rows = [r for r in all_rows if (not self.rating_scene_only.isChecked() or r["scene_key"] == self.scene_id)
                and (target is None or target == r["target"]) and (profile is None or profile == r["profile_id"])]
        names = {s["id"]: s["file_name"]+" · "+s["name"] for s in self.project.list("scene")}
        self.rating_table.blockSignals(True)
        self.rating_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            from .metadata_ui import rating_coverage
            values = [names.get(row["scene_key"], row["scene_key"]), TARGET_NAMES[row["target"]], row["Q3"], row["H3"], row["strict_H3"],
                      row["profile_id"], rating_coverage(row),
                      ui("Устарело · пересчитать") if row.get("stale") else ui("Принята предварительно") if row.get("admission") == "OWNER_ACCEPTED_PRELIMINARY_PROFILE" else ui("Научно не квалифицировано")]
            for j, v in enumerate(values):
                item = QTableWidgetItem(ui("нет данных") if v is None else f"{v:.6g}" if isinstance(v, float) else str(v))
                if j == 0:
                    item.setData(Qt.UserRole, row)
                self.rating_table.setItem(i, j, item)
        self.rating_table.blockSignals(False)
        self.rating_count.setText(ui('Показано {0} из {1}', (len(rows)), (len(all_rows))))
        if rows:
            self.rating_table.selectRow(0)
        else:
            self.rating_details.setPlainText(ui("Для этого сочетания сцены, канала и профиля измерений нет. Измените фильтр или рассчитайте пригодность."))

    def show_rating_details(self):
        item = self.rating_table.item(self.rating_table.currentRow(), 0)
        if item is None:
            return
        row = item.data(Qt.UserRole)
        core = row.get("core_source_z", [])
        from .metadata_ui import rating_coverage
        lines = [ui('Профиль {0} · исходный CZI SHA {1}…', (row['profile_id']), (row['source_sha256'][:16])),
                 ui("Q3 — условная оценка по всему Z; H3 — условная оценка по core. Пропуски не нули; строгая оценка требует полного roster."),
                 rating_coverage(row)+ui(" · числовые слои / ожидаемые слои каждого домена."),
                 "Core: "+("Z "+str(core[0]+1)+"–"+str(core[-1]+1) if core else ui("не задан")),
                 ui("Z | условная оценка | строгая | числовых объектов / ожидается | причины")]
        for plane in row.get("planes", []):
            d = plane["distribution"]
            number = lambda v: ui("нет данных") if v is None else f"{v:.5g}"
            reasons = join_text('; ', (ui('{0}: {1}', (k), (v)) for k,v in sorted(plane.get("reason_counts", {}).items())))
            lines.append(f"{plane['source_z']+1} | {number(plane['conditional'])} | {number(plane['strict'])} | {d['numeric_count']}/{d['expected_count']} | {reasons or plane['state']}")
        self.rating_details.setPlainText(join_text('\n', (lines)))

    def refresh_prepared_view(self):
        if not self.project or not self.scene_id:
            self.prepared_viewer.clear()
            self._preview_key = None
            return
        prepared = self.project.get("prepared", self.scene_id)
        scene = self.project.get("scene", self.scene_id)
        window = self.project.get("window", self.scene_id)
        if not prepared or not scene:
            self.prepared_viewer.clear()
            self._preview_key = None
            return
        cache = (window or {}).get("native_cache")
        key = identity({"project":self.project.meta('id'),"scene": self.scene_id, "prepared": prepared, "cache": cache})
        if key == self._preview_key:
            return
        if getattr(self,'_preview_task',None) is not None:return
        from .adaptive_ui import Task
        project=self.project;scene_id=self.scene_id
        self._preview_request_key=key
        def load():
            images=project.load_arrays(prepared['artifact'],keys=[role+'_'+t for t in TARGETS for role in ('W','V')])
            raw=project.load_arrays(cache) if cache else None
            return images,raw
        task=Task(load,self);self._preview_task=task
        self.prepared_viewer.summary.setText(ui('Загружаются RAW/W/V выбранной сцены · ')+project.meta('title'))
        def accepted(value):
            if self.project is not project or self.scene_id!=scene_id or self._preview_request_key!=key:return
            current=project.get('prepared',scene_id);actual_window=project.get('window',scene_id)
            if identity({'project':project.meta('id'),'scene':scene_id,'prepared':current,'cache':(actual_window or {}).get('native_cache')})!=key:return
            images,raw=value
            self.prepared_viewer.set_images(scene,prepared,images,raw,(window or {}).get('metrics',{}).get('source_z',scene.get('source_z')) if cache else None)
            self._preview_key=key
        task.done.connect(accepted);task.failed.connect(lambda e:self.prepared_viewer.summary.setText(diagnostic(e)) if self.scene_id==scene_id else None)
        def finished():
            if self._preview_task is task:self._preview_task=None
            task.deleteLater()
            if self.project and self.scene_id!=scene_id:QTimer.singleShot(0,self.refresh_prepared_view)
        task.finished.connect(finished);task.start()

    def export_prepared_images(self):
        from .prepared import export_prepared
        scene = self.current_scene()
        prepared = self.project.get("prepared", scene["id"])
        if prepared is None:
            raise RouteError("PREPARED_REQUIRED", ui("Сначала подготовьте W/V выбранной сцены."))
        directory = self.project.directory
        project = self.project
        file_record = project.get("file", scene["file_id"])
        def run(cancel, progress):
            arrays = project.load_arrays(prepared["artifact"], keys=[role+"_"+t for t in TARGETS for role in ("W","V")])
            return export_prepared(directory, prepared, scene, arrays, cancel, progress, file_record=file_record)
        def accept(result):
            project.put("prepared_export", result["id"], dict(result, scene_key=scene["id"],
                        artifact_sha256=prepared["artifact"]["sha256"]))
            self.preparation_info.appendPlainText(ui("OME сохранён: ")+str(directory/result["path"]))
        self._launch("EXPORT_PREPARED_OME", {"scene": scene["id"], "artifact": prepared["artifact"]["sha256"]}, run, accept)

    def guard(self, function):
        try:
            function()
        except Exception as error:
            self.show_error(error)

    def error_caption(self, code, message):
        if self._texts.language.language == "ru":
            return message
        captions = {
            "PROJECT_REQUIRED": self.tr("Сначала создайте или откройте проект."),
            "SAM_WEIGHTS_REQUIRED": self.tr("Укажите существующий файл весов vit_b_lm в настройках."),
            "REVIEW_INCOMPLETE": self.tr("Для фиксации GT проверьте все приобретённые core-слои и фон."),
            "OVERLAP_DRAFT_PENDING": self.tr("Сначала исправьте и примите конфликтную маску или отбросьте её."),
            "CONTOUR_NOT_CLOSED": self.tr("Для замкнутого контура нужны минимум три точки."),
            "SELECT_OBJECT": self.tr("Выберите объект."),
            "ANNOTATION_INPUTS_SUPERSEDED": self.tr("Изображения или окно задания устарели. Прежняя версия сохранена."),
        }
        if code in captions:
            return captions[code]
        return (self.tr("Подробности в исходном сообщении. Код: {code}.").format(code=code)
                if code else self.tr("Подробности в исходном сообщении."))

    def show_error(self, error):
        code = error.code if isinstance(error, RouteError) else None
        original = str(error)
        self.status.set_message(
            lambda error_code, reason: self.tr("Действие не завершено: {message}").format(
                message=display(diagnostic(reason)) if display(diagnostic(reason)) != str(reason)
                else self.error_caption(error_code, str(reason))), code, error)
        title = self.tr("Действие не завершено")
        translated = display(diagnostic(error))
        caption = translated if translated != original else self.error_caption(code, original)
        if caption == original:
            QMessageBox.warning(self, title, caption)
        else:
            dialog = QMessageBox(QMessageBox.Warning, title, caption, QMessageBox.Ok, self)
            if original:
                dialog.setDetailedText(original)
            dialog.exec()

    def require_project(self):
        if self.project is None:
            raise RouteError("PROJECT_REQUIRED", ui("Сначала создайте или откройте проект."))
        return self.project

    def current_scene(self):
        project = self.require_project()
        scene = project.get("scene", self.scene_id or "")
        if scene is None:
            raise RouteError("SCENE_REQUIRED", ui("Выберите сцену в разделе CZI."))
        return scene

    def remote_source_context(self):
        from .remote_inputs import snapshot,archive_context
        if self.project is None and self.remote_archive_path:return archive_context(self.remote_archive_path)
        p=self.require_project()
        if self.editor:self.editor.save()
        return dict(snapshot=snapshot(p),directory=str(p.directory),scene_id=self.scene_id,
                    training_manifest=p.setting('real_train_input_manifest',''),checkpoint=self._checkpoint('cellpose') or '',
                    author_backends=self._backends_directory(),
                    engineering_only=p.meta('validation_scope')=='ENGINEERING_GUI_TEST' or p.setting('data_kind')=='SYNTHETIC_DEMONSTRATION')

    def detach_remote_source(self):
        if self.analysis_page.busy() and self.analysis_page.workspace is self.project:
            raise RouteError('ANALYSIS_RUNNING',ui('Сначала сохраните локальный анализ этого проекта.'))
        project = self.require_project()
        if self.worker is not None or self.editor is not None and self.suggestion is not None:
            raise RouteError('LOCAL_OPERATION_ACTIVE',ui('Сначала завершите локальную операцию или предложение аннотатора.'))
        from .real_training_ui import active
        for run in (project.directory/'training/real_fixed_runs').glob('*/plan.json'):
            if active(run.parent):raise RouteError('LOCAL_OPERATION_ACTIVE',ui('Обучение ещё работает. Сначала остановите исходный локальный запуск.'))
        self.remote_archive_path=project.directory
        project.close();self.project=None;self.scene_id=None;self.editor=None;self.task=None
        self.training_page.set_project(None);self.finetune_page.set_project(None);self.application_page.set_project(None)
        self.measurement_page.set_project(None);self.analysis_page.set_project(None);self.report_page.set_project(None)
        self.canvas.clear_plane();self.prepared_viewer.clear();self.image_arrays=None
        self.project_label.setText(ui('Проект передаётся серверу · локальная копия сохранена для чтения'))
        self.workspace_router.update_contexts()
        self.refresh()

    def open_remote_jobs(self,checked=False,*,xy=False):
        if self.worker is not None:
            self.status.setText(ui('Завершите текущую локальную операцию перед открытием сервера.'));return
        from .remote_ui import RemoteJobsDialog
        dialog=RemoteJobsDialog(self,source_provider=self.remote_source_context,detach_source=self.detach_remote_source,
                                profile_path=self.remote_profile)
        if xy:
            source=self.finetune_page.xy
            dialog.xy.mode.setCurrentIndex(source.mode.currentIndex());dialog.xy.seed.setValue(source.seed.value());dialog.xy.hours.setValue(source.hours.value());dialog.xy.auto.setChecked(source.auto.isChecked())
            for target,box in source.targets.items():dialog.xy.targets[target].setChecked(box.isChecked())
            dialog.tabs.setCurrentIndex(dialog.tabs.indexOf(dialog.xy))
        if not hasattr(self,'remote_dialogs'):self.remote_dialogs=[]
        self.remote_dialogs.append(dialog);dialog.setAttribute(Qt.WA_DeleteOnClose,True)
        dialog.finished.connect(lambda *_:self.remote_dialogs.remove(dialog) if dialog in self.remote_dialogs else None)
        dialog.setWindowModality(Qt.NonModal);dialog.show()
        return dialog

    def new_project(self):
        title, accepted = QInputDialog.getText(self, self.tr("Новый проект"), self.tr("Название проекта одного образца"))
        if not accepted or not title.strip():
            return
        root = QFileDialog.getExistingDirectory(self, self.tr("Папка для нового проекта"))
        if root:
            name = join_text('', (c if c.isalnum() or c in "-_ " else "_" for c in title)).strip()
            self.guard(lambda: self.set_project(Path(root) / name, title))

    def open_experiment_manager(self,checked=False,*,experiment=None):
        self.experiment_manager_dialog=self.workspace_router.manager_for(self,experiment)
        return self.experiment_manager_dialog

    def open_training_route(self):
        manager=self.open_experiment_manager()
        if self.project is not None:
            return manager.open_training_route(project_id=self.project.meta('id'))
        return None

    def open_training_catalog(self):
        manager=self.open_experiment_manager()
        dialog=manager.open_channel_catalog()
        if dialog is not None and self.project is not None:
            dialog.focus_project(self.project.meta('id'))
        return dialog

    def open_project(self):
        directory = QFileDialog.getExistingDirectory(self, self.tr("Открыть проект"))
        if directory:
            self.guard(lambda: self.set_project(Path(directory)))

    def set_project(self, path, title=None):
        if self.project and Path(path).expanduser().resolve()!=self.project.directory:
            return self.workspace_router.activate(self,path,title)
        if self.analysis_page.busy() and self.analysis_page.workspace is self.project:
            raise RouteError('ANALYSIS_RUNNING',ui('Дождитесь сохранения анализа перед переключением этого проекта.'))
        if self.worker is not None:
            raise RouteError('PROJECT_BUSY',ui('Дождитесь завершения текущей операции проекта.'))
        if self.project and Path(path).expanduser().resolve() == self.project.directory:
            return
        if self.suggestion is not None and self.project:
            if QMessageBox.question(self, ui("Предложение помощника"), ui("Отбросить неприменённое предложение и открыть другой проект?")) != QMessageBox.Yes:
                return
        replacement = Project(path, title)
        if self.project:
            if self.editor:
                self.editor.save()
            self.project.close()
        self.project = None
        self.training_page.set_project(None)
        self.finetune_page.set_project(None)
        self.application_page.set_project(None)
        self.measurement_page.set_project(None)
        self.analysis_page.set_project(None)
        self.report_page.set_project(None)
        self.editor, self.task, self.image_arrays = None, None, None
        self.suggestion = None
        self.prompt_points, self.prompt_labels, self.prompt_box = [], [], None
        self.delete_preview, self.link_id = None, None
        self.canvas.clear_plane()
        self.task_combo.blockSignals(True)
        self.task_combo.clear()
        self.task_combo.blockSignals(False)
        for widget in (self.task_search,self.task_role,self.task_target,self.task_history):widget.blockSignals(True)
        self.task_search.clear();self.task_role.setCurrentIndex(0);self.task_target.setCurrentIndex(0);self.task_history.setChecked(False)
        for widget in (self.task_search,self.task_role,self.task_target,self.task_history):widget.blockSignals(False)
        self._task_filter_values=('',None,None,False)
        self.object_id.setValue(0)
        self.z_slider.setRange(0, 0)
        self.z_label.setText("Z —")
        self.annotation_info.setText(ui("Выберите задание разметки"))
        self.delete_label.set_message(lambda: self.tr("Область удаления не выбрана"))
        self.project = replacement
        from .project_workspaces import Navigation
        self.navigation=Navigation(replacement.meta('id'))
        training_tab=int(self.navigation.get('training_tab',5))
        self.remote_archive_path=None
        self._preview_key = None
        self.prepared_viewer.clear()
        self.scene_id = self.navigation.get('last_scene',self.project.setting("last_scene"))
        self.tabs.blockSignals(True);self.tabs.setCurrentIndex(int(self.navigation.get('last_step',0)));self.tabs.blockSignals(False)
        self.refresh()
        self.finetune_page.content.setCurrentIndex(training_tab)
        self.status.set_message(lambda title: self.tr("Открыт проект: {title}").format(title=title), self.project.meta("title"))
        self.progress_bar.setRange(0,1);self.progress_bar.setValue(0)
        if self.workspace_router.current is self:
            self.workspace_router.register(self)
            self.workspace_router.update_contexts()

    def _launch(self, operation, inputs, function, accept, *, training_controls=False, preparation_controls=False, application_controls=False):
        project = self.require_project()
        if self.worker is not None:
            raise RouteError("JOB_ALREADY_RUNNING", ui("Дождитесь текущей операции или остановите её."))
        from .operation_context import OperationContext,Journal
        owned=self._training_control_directory or self._application_directory or self._measurement_directory
        control=dict(path=str(owned.relative_to(project.directory))) if owned is not None else None
        context=OperationContext.local(project,operation,inputs,experiment=self.experiment_root,
            generation=inputs.get('generation_id'),target=inputs.get('target'),run_id=inputs.get('run_id'),control=control)
        journal=Journal(project.directory);journal.begin(context)
        job = project.begin_job(operation, inputs,operation_context=context.to_dict())
        expected_revision = project.revision
        worker = Work(function,context=context,journal=journal)
        self.worker = worker
        self._finished_training_state=None
        self.progress_bar.setFormat('%p%')
        labels = {"IMPORT_CZI": ui("Импорт CZI и проверка источника"),
                  "ANNOTATION_SAMPLE_PREVIEW": ui("Выбор 2 TRAIN и 4 CHECK по текущему предварительному рейтингу"),
                  "ANNOTATION_CHECK_PREVIEW": ui("Выбор четырёх новых CHECK при сохранении TRAIN"),
                  "RANK3_RECOMPUTE": ui("Расчёт пригодности по закреплённым измерениям"),
                  "IMPORT_SCALAR_MEASUREMENTS": ui("Импорт сохранённых измерений"),
                  "CELLPOSE_SUITABILITY": ui("Измерения пригодности Cellpose"),
                  "RAW_Z_WINDOW": ui("Чтение нативных слоёв и расчёт Z-окна"),
                  "PREPARE_W_V_512": ui("Подготовка рабочих и отображаемых изображений"),
                  "MICROSAM_SUGGESTION": ui("Получение предложения microSAM"),
                  "EXPORT_TRAIN_SECTIONS": ui("Сохранение всех сечений TRAIN и покрытия плитками")}
        labels["TRAIN_FLOW_TARGETS"] = ui("Расчёт новых 2D-потоков из исправленной разметки TRAIN")
        labels.update(O06_TRAIN_PILOT=ui("O06: описательный пилот только по изображениям TRAIN"),
                      TRAIN_W_CONTEXT=ui("Отдельный P05-контекст двух TRAIN из CZI; существующая GT сохраняется"),
                      TRAINING_BACKEND_PROBE=ui("Проверка метаданных весов и ресурсов без выделения модельных массивов"),
                      ENGINEERING_TRAINING=ui("Фантомы: техническая проверка исполнителя; не модель C"))
        labels['SYNTHETIC_3D_ROUTE']=ui('Сквозной синтетический 3D-цикл: до применения модели и отчёта')
        labels['FULL_CELLPOSE_ROUTE']=ui('Полный Cellpose: синтетический 3D-цикл до применения и отчёта')
        labels['PROJECT_APPLICATION']=ui('Пакетное применение сохранённой модели · полный состав и 3D-маски')
        labels['MEASUREMENT_RUN']=ui('Измерения: наблюдаемая 3D-геометрия и native raw')
        labels['PROJECT_REPORT']=ui('Создание неизменяемой версии отчёта проекта')
        labels['PROJECT_REPORT_EXPORT']=ui('Автономный экспорт отчёта')
        self.status.setText(labels.get(operation, ui("Выполняется расчёт…")))
        self.stage_hint.setText(ui('Выполняется · ')+labels.get(operation, ui('Операция текущего шага')))
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)
        self.cancel_button.setEnabled(True)
        self.new_button.setEnabled(True)
        self.open_button.setEnabled(True)
        self.tabs.setEnabled(training_controls or preparation_controls or application_controls)
        if training_controls or preparation_controls or application_controls:
            for i in range(self.tabs.count()):
                self.tabs.setTabEnabled(i, i == (8 if application_controls else 7 if training_controls else 3))
            if training_controls:self.finetune_page.set_busy(True)
            if preparation_controls:self.preparation_runs.set_busy(True)
            if application_controls:self.application_page.set_busy(True)
        for b in self.action_buttons:
            b.setEnabled(False)
        self.previous_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.step_selector.setEnabled(False)

        self._job_context = (project, job, expected_revision, accept)
        self._operation_context=context;self._operation_journal=journal
        worker.ready.connect(self._work_ready)
        worker.failed.connect(self._work_failed)
        worker.progress.connect(self._progress)
        worker.finished.connect(self._work_finished)
        worker.start()

    @Slot(object)
    def _work_ready(self, value):
        project, job, revision, accept = self._job_context
        try:
            if self.worker.cancel.is_set():
                raise RouteError("CANCELLED", ui("Операция отменена до применения результата."))
            self._operation_context.verify_writer(project)
            self._operation_context.verify_payload(value)
            accept(value)
            workflow_state=value.get('state') if isinstance(value,dict) else None
            training_job=job['operation'] in ('ENGINEERING_TRAINING','SYNTHETIC_3D_ROUTE','FULL_CELLPOSE_ROUTE')
            preparation_job=job['operation']=='PREPARE_W_V_512' and workflow_state is not None
            application_job=job['operation']=='PROJECT_APPLICATION'
            # A paused workflow has a successfully completed worker attempt.
            # Its durable generation remains PAUSED; it is not a failed job.
            job_state = 'CANCELLED' if (training_job or preparation_job or application_job) and workflow_state=='CANCELLED' else 'COMPLETE'
            project.finish_job(job, job_state, {"operation": job["operation"],"workflow_state":workflow_state})
            self._operation_journal.update(self._operation_context,state='COMMITTED',workflow_state=workflow_state,
                job_id=job['id'],verified=1,compute=1)
            if training_job:
                self._finished_training_state=value['state']
                name = ui("Полный Cellpose · синтетика") if job["operation"] == "FULL_CELLPOSE_ROUTE" else ui("Синтетический тест")
                self.status.setText(name + ": " + value["state"] + ui(". Модель и отчёт — на шаге 8; научная C не квалифицирована."))
            elif preparation_job:
                self._finished_training_state=value['state']
                self.status.setText(ui('Подготовка: ')+value['state']+ui('. Завершённые стадии сохранены; продолжение только по команде.'))
            elif application_job:
                self._finished_training_state=value['state']
                c=value['completeness']
                self.status.setText(ui('Применение: {0} · {1}/{2} ожидаемых единиц; отчёт на шаге 9.', (value['state']), (c['DONE']), (c['expected'])))
            elif job['operation']=='IMPORT_PREPARED':
                self.status.setText(ui('Изменено только отображение V. W/GT/TRAIN сохранены с прежним контекстом отображения.') if value['working_effect']=='PRESENTATION_ONLY' else ui('Новая версия W/V сохранена; затронутые задания отмечены отдельно.'))
            else:
                self.status.setText(ui("Операция завершена и сохранена"))
        except Exception as error:
            if (project.get('job',job['id']) or {}).get('state') in ('COMPLETE','CANCELLED'):self.status.setText(ui('Результат сохранён; обновите представление: ')+diagnostic(error))
            else:self._work_failed(error)

    @Slot(object)
    def _work_failed(self, error):
        project, job, _, _ = self._job_context
        state = "CANCELLED" if isinstance(error, RouteError) and error.code == "CANCELLED" else "FAILED"
        self._finished_training_state=state
        project.finish_job(job, state, error.as_dict() if isinstance(error, RouteError) else {"message": str(error)})
        if hasattr(self,'_operation_journal'):
            self._operation_journal.update(self._operation_context,state='STALE' if getattr(error,'code','') in ('OPERATION_INPUT_STALE','OPERATION_AUTHORITY_CHANGED') else state,
                error=dict(code=getattr(error,'code','OPERATION_FAILED'),message=str(error)))
        if job['operation'] == 'PROJECT_APPLICATION' and self._application_directory is not None:
            folder = self._application_directory
            record = project.get('project_application', folder.name)
            if record:
                try:
                    durable = json.loads((folder/'run.json').read_text())
                    if durable['run_id'] != folder.name: raise ValueError('run identity')
                    actual_state = durable['state']
                except (OSError, ValueError, KeyError):
                    actual_state = 'RECOVERY_BLOCKED'
                project.put('project_application', folder.name, dict(record, state=actual_state,
                            last_attempt_error=error.as_dict() if isinstance(error,RouteError) else {'message':str(error)},
                            reconciliation='DURABLE_STATE_READ_BACK_AFTER_FAILED_ATTEMPT'))
        if job['operation']=='MEASUREMENT_RUN' and self._measurement_directory is not None:
            from .measurements import measurement_snapshot
            folder=self._measurement_directory;record=project.get('measurement_run',folder.name)
            if record:
                try:actual,counts,_=measurement_snapshot(folder,json.loads((folder/'plan.json').read_text()))
                except (OSError,ValueError,KeyError,RouteError):actual,counts='RECOVERY_BLOCKED',None
                project.put('measurement_run',folder.name,dict(record,state=actual,
                    last_attempt_error=error.as_dict() if isinstance(error,RouteError) else {'message':str(error)},
                    durable_counts=counts,reconciliation='DURABLE_STATE_READ_BACK_AFTER_FAILED_ATTEMPT'))
        if not self._closing and self.workspace_router.current is self:
            self.show_error(error)

    @Slot()
    def _work_finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.cancel_button.setEnabled(False)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)
        if self._finished_training_state not in (None,'COMPLETE','ENGINEERING_LIMIT_REACHED'):
            self.progress_bar.setFormat(self._finished_training_state)
        self.new_button.setEnabled(True)
        self.open_button.setEnabled(True)
        self.tabs.setEnabled(True)
        for i in range(self.tabs.count()):
            self.tabs.setTabEnabled(i, True)
        self._training_control_directory = None
        self._preparation_control = None
        self._application_directory = None
        self._measurement_directory = None
        self.application_page.active_run = None
        self.application_page.set_busy(False)
        self.application_page.refresh_runs()
        self.measurement_page.set_project(self.project)
        self.report_page.set_project(self.project)
        self.preparation_runs.set_busy(False)
        self.finetune_page.active_run = None
        self.finetune_page.synthetic.active_run = None
        self.finetune_page.synthetic.refresh_runs()
        self.finetune_page.set_busy(False)
        self.finetune_page.refresh_runs()
        self.refresh()
        if self._closing:
            QTimer.singleShot(0, self.close)

    def _progress(self, completed, total, message):
        self.status.setText(diagnostic(message))
        self.progress_bar.setRange(0, max(0, total))
        if total:
            self.progress_bar.setValue(completed)

    def cancel_work(self):
        if self.worker:
            if self._application_directory is not None:
                self.application_control({'path':str(self._application_directory.relative_to(self.project.directory)), 'intent':'CANCEL'})
                return
            if self._preparation_control is not None:
                self.control_preparation({'record':self._preparation_control,'intent':'CANCEL'})
                return
            if self._training_control_directory is not None:
                from .training_runtime import control_run
                control_run(self._training_control_directory, "CANCEL")
                self.status.setText(ui("Отмена запрошена: сохраняю checkpoint после текущего optimizer update…"))
                return
            self.worker.cancel.set()
            self.status.setText(ui("Останавливаю собственный рабочий процесс…"))

    def _python(self, role):
        project = self.require_project()
        configured = project.setting(role + "_python")
        if configured:
            return configured
        if role == "reader" and importlib.util.find_spec("aicspylibczi"):
            return sys.executable
        directories = {"reader": "prep-reader-py312-candidate-v1", "cellpose": "cellpose-cpu-py312-candidate-v2",
                       "microsam": "microsam-cpu-py312-candidate-v2"}
        existing = Path.home() / ".local/share/compass-czi63x/environments" / directories[role] / "bin/python"
        if existing.is_file():
            return str(existing)
        return sys.executable

    def _backends_directory(self):
        configured = self.require_project().setting("author_backends")
        if configured:
            return configured
        alongside = Path(__file__).resolve().parents[2] / "author-kernels"
        if (alongside / "manifest.json").is_file():
            return str(alongside)
        return str(Path.home() / ".cache/czi-route/author-kernels")

    def _checkpoint(self, role):
        configured = self.require_project().setting(role + "_checkpoint")
        if configured:
            return configured
        filename = "vit_b_lm.pt" if role == "microsam" else "cpsam_v2"
        root = Path(__file__).resolve().parents[2]
        alongside = root / "models" / filename
        if alongside.is_file():
            return str(alongside)
        if role == "microsam" and root.parent.name == "releases" and (root / "release.json").is_file():
            shared = root.parent.parent / "models" / filename
            if shared.is_file():
                return str(shared)
        return ""

    @staticmethod
    def _read_arrays(scene, file_record, python, directory, cancel, progress):
        from .process import execute_worker
        result = execute_worker(python, {"operation": "read_scene", "file": file_record, "scene": scene},
                                directory, cancel, progress)
        path = Path(result["arrays_path"])
        if file_hash(path) != result["sha256"]:
            raise RouteError("WORKER_ARTIFACT_CHANGED", ui("Изменился результат чтения нативных данных."))
        with np.load(path, allow_pickle=False) as archive:
            return {key: archive[key] for key in TARGETS}

    def import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, ui("Добавить CZI63x"), "", "CZI (*.czi *.CZI)")
        if not paths:
            return
        from .process import execute_worker
        python = self._python("reader")
        directory = self.project.directory

        def run(cancel, progress):
            results, errors = [], []
            for path in paths:
                try:
                    results.append(execute_worker(python, {"operation": "import_czi", "path": path}, directory, cancel, progress))
                except RouteError as error:
                    if error.code == "CANCELLED":
                        raise
                    errors.append({"path": path, **error.as_dict()})
            return results, errors

        def accept(value):
            results, errors = value
            for result in results:
                file_record = result["file"]
                self.project.put("file", file_record["id"], file_record)
                for scene in result["scenes"]:
                    for previous in self.project.list("scene"):
                        axes = set(previous.get("selectors",{})) | set(scene["selectors"])
                        if (previous["source_sha256"] == scene["source_sha256"] and
                                all(previous.get("selectors",{}).get(a,0)==scene["selectors"].get(a,0) for a in axes)):
                            if previous["channel_map"]!=scene["channel_map"] or previous["spacing_xyz_um"]!=scene["spacing_xyz_um"]:
                                self.invalidate_scene(previous["id"],"NATIVE_METADATA_CHANGED",window=True,rating=True)
                            scene = dict(scene,id=previous["id"],scene_key=previous["id"])
                            break
                    self.project.put("scene", scene["id"], scene)
                    self.scene_id = self.scene_id or scene["id"]
            for error in errors:
                self.project.put("import_error", identity(error), error)
            if not results and errors:
                raise RouteError("ALL_IMPORTS_FAILED", ui("Ни один выбранный CZI не импортирован."), errors=errors)

        self._launch("IMPORT_CZI", {"paths": paths}, run, accept)

    def select_scene(self):
        row = self.sources.currentRow()
        if row >= 0 and self.sources.item(row, 0):
            self.scene_id = self.sources.item(row, 0).data(Qt.UserRole)
            if self.project:
                if self.navigation:self.navigation.set("last_scene", self.scene_id)
            self.refresh_details()
            self.page_changed()

    def channel_dialog(self):
        scene = self.current_scene()
        file_record = self.project.get("file", scene["file_id"])
        if file_record is None:
            raise RouteError("NATIVE_SOURCE_NOT_IMPORTED", ui("Для уточнения каналов добавьте исходный CZI."))
        dialog = QDialog(self)
        dialog.setWindowTitle(ui("Явное соответствие каналов"))
        layout = QFormLayout(dialog)
        combos = {}
        for target in TARGETS:
            combo = QComboBox()
            for channel in file_record["channels"]:
                if channel["index"] is not None:
                    combo.addItem(ui('C{0} · {1} · {2}', (channel['index']), (channel['name']), (channel['fluor'])), channel["index"])
            old = combo.findData(scene["channel_map"].get(target))
            if old >= 0:
                combo.setCurrentIndex(old)
            combos[target] = combo
            layout.addRow(TARGET_NAMES[target], combo)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        layout.addRow(box)
        if dialog.exec() == QDialog.Accepted:
            mapping = {t: combo.currentData() for t, combo in combos.items()}
            if None in mapping.values() or len(set(mapping.values())) != 3:
                raise RouteError("CHANNELS_NOT_ONE_TO_ONE", ui("Каждому target нужен отдельный реальный канал."))
            from .czi import bind_scene_channels
            if scene["channel_map"] != mapping:
                self.invalidate_scene(scene["id"], "CHANNEL_MAPPING_CHANGED", window=True, rating=True)
            scene = bind_scene_channels(scene, file_record, mapping)
            self.project.put("scene", scene["id"], scene)
            self.refresh()

    def invalidate_scene(self, scene_id, reason, *, window=False, rating=False, targets=None):
        records = []
        for kind in (["window"] if window else []) + ["prepared"]:
            record = self.project.get(kind,scene_id)
            if record:
                records.append((kind,scene_id,dict(record,stale=True,stale_reason=reason)))
        for task in self.project.list("annotation_task"):
            if task["scene_key"]==scene_id and (targets is None or task['target'] in targets):
                task.update(stale=True,stale_reason=reason)
                records.append(("annotation_task",task["id"],task))
                if self.task and self.task["id"]==task["id"]:
                    self.task.update(stale=True,stale_reason=reason)
        if rating:
            ratings = self.project.get("rating","current")
            if ratings:
                for row in ratings["rows"]:
                    if row["scene_key"]==scene_id:row.update(stale=True,stale_reason=reason)
                records.append(("rating","current",ratings))
            sample = self.project.get("sample","current")
            if sample and any(s["scene_key"]==scene_id for s in sample.get("selected",[])):
                records.append(("sample","current",dict(sample,stale=True,stale_reason=reason)))
        self.project.put_many(records)

    def show_metadata(self):
        from .metadata_ui import MetadataDialog
        scene = self.current_scene()
        MetadataDialog(scene, self.project.get('file',scene['file_id']), self).exec()

    def import_components(self):
        path, _ = QFileDialog.getOpenFileName(self, ui("Измерения S/B/C/D"), "", "JSON (*.json)")
        if not path:
            return
        package = json.loads(Path(path).read_text())
        self.calculate_components(package)

    def calculate_components(self, package):
        def accept(result):
            self.project.put("rating", "current", result)
        self._launch("RANK3_RECOMPUTE", {"component_package_hash": identity(package)},
                     lambda cancel, progress: calculate_component_package(package, cancel, progress), accept)

    def import_external_batch(self):
        path, _ = QFileDialog.getOpenFileName(self, ui("Закреплённая конфигурация внешних измерений"), "", "JSON (*.json)")
        if not path:
            return
        from .data_import import import_external_measurements
        scenes = self.project.list("scene")
        def accept(package):
            for scene in package.pop("imported_scenes", []):
                self.project.put("scene", scene["id"], scene)
                self.scene_id = self.scene_id or scene["id"]
            self.project.put("component_package", "current", package)
            self.project.put("rating", "current", calculate_component_package(package))
        self._launch("IMPORT_SCALAR_MEASUREMENTS", {"configuration": path},
                     lambda cancel, progress: import_external_measurements(Path(path), scenes, cancel, progress), accept)

    def measure_suitability(self):
        scene = self.current_scene()
        profile_path, _ = QFileDialog.getOpenFileName(self, ui("Замороженный профиль измерений Cellpose"), "", "JSON (*.json)")
        if not profile_path:
            return
        profile = json.loads(Path(profile_path).read_text())
        from .scoring_requirements import load_nominations,nomination_settings
        for settings in nomination_settings(profile).values():
            if settings.get('compact_nomination_masks'):
                settings['compact_nomination_masks'] = str((Path(profile_path).resolve().parent/settings['compact_nomination_masks']).resolve())
        load_nominations(profile,scene)
        from .compact_nomination import resolve_profile
        profile = resolve_profile(profile)
        checkpoint = self._checkpoint("cellpose")
        if not checkpoint:
            raise RouteError("CELLPOSE_WEIGHTS_REQUIRED", ui("Укажите фактический checkpoint Cellpose в настройках."))
        from .process import execute_worker
        request = {"operation": "measure_suitability", "file": self.project.get("file", scene["file_id"]),
                   "scene": scene, "profile": profile, "checkpoint": checkpoint,
                   "window": self.project.get("window", scene["id"])}
        def accept(result):
            package = result["component_package"]
            rating = calculate_component_package(package)
            previous = self.project.get("rating", "current")
            if previous:
                keys = {(r["scene_key"], r["target"]) for r in rating["rows"]}
                rating["rows"] += [r for r in previous["rows"] if (r["scene_key"], r["target"]) not in keys]
                from .rating import rank_rows
                rating["rows"] = rank_rows(rating["rows"])
            self.project.put("rating", "current", rating)
            self.project.put("prelabels", scene["id"], result["prelabels"])
            self.project.put("suitability_result", scene["id"], result)
        python, directory = self._python("cellpose"), self.project.directory
        self._launch("CELLPOSE_SUITABILITY", {"scene": scene["id"], "profile_hash": identity(profile)},
                     lambda cancel, progress: execute_worker(python, request, directory, cancel, progress), accept)

    def calculate_window(self):
        scene = self.current_scene()
        from .windowing import measure_stacks, select_window
        file_record = self.project.get("file", scene["file_id"])
        if file_record is None:
            raise RouteError("NATIVE_SOURCE_NOT_IMPORTED", ui("Эта сцена импортирована как измерения. Для нового raw-расчёта добавьте исходный CZI."))
        python, directory = self._python("reader"), self.project.directory
        def run(cancel, progress):
            arrays = self._read_arrays(scene, file_record, python, directory, cancel, progress)
            sx, sy, dz = scene["spacing_xyz_um"]
            metrics = measure_stacks(arrays, (sy, sx), scene["source_z"], scene["focus_positions"], dz, cancel, progress)
            artifact=self.project.save_arrays(arrays,{'scene_key':scene['id'],'source_sha256':scene['source_sha256'],'role':'IMMUTABLE_NATIVE_CACHE'})
            return artifact, metrics, select_window(metrics)
        def accept(value):
            artifact, metrics, window = value
            previous = self.project.get("window",scene["id"])
            if previous and previous["source_z"] != window["source_z"]:
                self.invalidate_scene(scene["id"],"RAW_CORE_CHANGED",rating=True)
            window.update(scene_key=scene["id"], source_sha256=scene["source_sha256"], metrics=metrics, native_cache=artifact)
            self.project.put("window", scene["id"], window)
            rating = self.project.get("rating", "current")
            if rating:
                from .rating import reaggregate_core
                updated, changed = reaggregate_core(rating, scene, window)
                if changed:
                    self.project.put_many([("rating_version", identity(rating), rating), ("rating", "current", updated)])
        self._launch("RAW_Z_WINDOW", {"scene": scene["id"]}, run, accept)

    def load_selected_raw(self):
        scene=self.current_scene();project=self.require_project();window=project.get('window',scene['id'])
        if not window or window.get('stale'):raise RouteError('WINDOW_REQUIRED',ui('Сначала рассчитайте совместимое Z-окно.'))
        source=project.get('file',scene['file_id']);from .czi import assert_source
        if source is None:raise RouteError('NATIVE_SOURCE_NOT_IMPORTED',ui('Для загрузки RAW выбранной сцены подключите исходный CZI. Сохранённые окна и результаты остаются доступны.'))
        assert_source(source)
        python=self._python('reader');directory=project.directory
        def run(cancel,progress):
            arrays=self._read_arrays(scene,source,python,directory,cancel,progress)
            return project.save_arrays(arrays,{'scene_key':scene['id'],'source_sha256':scene['source_sha256'],'role':'IMMUTABLE_NATIVE_CACHE'})
        def accept(artifact):
            project.put('window',scene['id'],dict(window,native_cache=artifact,native_cache_state='MATERIALIZED_SOURCE_SHA_VERIFIED'))
        self._launch('LOAD_SELECTED_RAW',{'scene':scene['id']},run,accept)

    def _preparation_inputs(self):
        scene = self.current_scene()
        window = self.project.get("window", scene["id"])
        if window is None:
            raise RouteError("WINDOW_REQUIRED", ui("Сначала рассчитайте общее raw Z-окно."))
        if window.get("stale"):
            raise RouteError("WINDOW_STALE", ui("После изменения входов пересчитайте Z-окно."))
        if not window.get('native_cache'):
            raise RouteError('NATIVE_CACHE_REQUIRED',
                ui('Z-окно сохранено, но RAW выбранной сцены ещё не загружен. Нажмите «Загрузить RAW выбранной сцены» для этой сцены перед подготовкой W/V. Рейтинг и сохранённые окна остальных сцен не требуют загрузки RAW.'))
        from .czi import assert_source
        assert_source(self.project.get("file", scene["file_id"]))
        cache = window["native_cache"]
        return {"native_arrays_path": str(self.project.directory / cache["path"]),
                "native_arrays_sha256": cache["sha256"], "scene": scene, "window": window,
                "file": self.project.get('file',scene['file_id']),"author_backends": self._backends_directory()}

    def prepare_scene(self):
        if self.worker is not None:
            raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь завершения текущей операции.'))
        from .preparation_run import create_run
        inputs=self._preparation_inputs()
        record=create_run(self.project.directory,inputs)
        self.project.put('preparation_run',record['id'],record)
        self.preparation_runs.set_context(self.project,inputs['scene']['id'])
        self.preparation_runs.select(record)
        self._launch_preparation(record)

    def resume_preparation(self,record):
        if not record:return
        if self.worker is not None:
            raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь завершения текущей операции.'))
        from .preparation_run import checked_plan,control_run,inspect_run
        directory=self.require_project().directory/record['path']
        plan=checked_plan(directory,record['plan_sha256'])
        if plan['binding']['inputs'] != self._preparation_inputs():
            raise RouteError('PREPARATION_BINDING_CHANGED',ui('Входы выбранной сцены изменились. Создайте новую версию; прежние стадии сохранены.'))
        state=inspect_run(directory,record['plan_sha256'])['state']
        if state!='COMPLETE':control_run(directory,record['plan_sha256'],'RUN')
        self._launch_preparation(record)

    def control_preparation(self,value):
        record=value.get('record')
        if not record:return
        from .preparation_run import control_run,inspect_run
        if self.worker is not None and (self._preparation_control is None or record['id']!=self._preparation_control['id']):
            raise RouteError('PREPARATION_NOT_OWNED',ui('Команда относится к другому расчёту.'))
        directory=self.require_project().directory/record['path']
        state=inspect_run(directory,record['plan_sha256'])['state']
        if (self.worker is not None and value['intent']=='CANCEL'
                and state in ('PENDING','PAUSED','INTERRUPTED','FAILED','BLOCKED')):
            # A launched child may not have acquired its lock yet. Send its
            # intent without turning the generation terminal before it starts.
            atomic_json(directory/'control.json',{'intent':'CANCEL','plan_sha256':record['plan_sha256']})
        else:control_run(directory,record['plan_sha256'],value['intent'])
        self.status.setText(ui('Запрошена пауза после сохранения текущей стадии.') if value['intent']=='PAUSE' else ui('Отмена запрошена; готовые стадии сохранены, незавершённая не публикуется.'))
        self.preparation_runs.refresh_status()

    def _launch_preparation(self,record):
        from .process import execute_worker
        project=self.require_project();scene=self.current_scene()
        directory,python=project.directory,sys.executable
        previous=project.get('prepared',scene['id'])
        request={'operation':'preparation_generation','run_directory':str(directory/record['path']),
                 'plan_sha256':record['plan_sha256']}
        self._preparation_control=record
        def run(cancel,progress):
            value=execute_worker(python,request,directory,cancel,progress)
            if value['state']!='COMPLETE':return value
            image_path=Path(value['arrays_path'])
            if file_hash(image_path)!=value['sha256']:raise RouteError('PREPARATION_RESULT_CHANGED',ui('Изменился результат подготовки.'))
            with np.load(image_path,allow_pickle=False) as archive:
                if set(archive.files)!={r+'_'+t for r in ('W','V') for t in TARGETS}:raise RouteError('PREPARATION_IMAGE_ROSTER',ui('Готовый результат должен содержать W/V трёх каналов.'))
                images={k:archive[k] for k in archive.files}
            manifest=value['manifest']
            from .prepared import validate_binding,validate_images
            from .working_identity import publication_record
            validate_binding(manifest,scene,strict=True);validate_images(images,manifest['source_z'])
            artifact=project.save_arrays(images,manifest)
            value=dict(value,prepared_record=publication_record(directory,previous,{'scene_key':scene['id'],'manifest':manifest,'artifact':artifact,
                'generation_id':record['id'],'publication_path':str(Path(value['publication_path']).relative_to(directory)),
                'OME_path':str(Path(value['OME_path']).relative_to(directory))}))
            return value
        def accept(value):
            if value['state']!='COMPLETE':
                project.put('preparation_run',record['id'],dict(record,state=value['state']))
                return
            from .preparation_run import checked_plan
            if checked_plan(directory/record['path'],record['plan_sha256'])['binding']['inputs']!=self._preparation_inputs():
                raise RouteError('PREPARATION_BINDING_CHANGED',ui('Входы проекта изменились до применения результата.'))
            prepared=value['prepared_record']
            self._publish_prepared_record(scene['id'],prepared)
            project.put('preparation_run',record['id'],dict(record,state=value['state']))
        self._launch("PREPARE_W_V_512", {"scene": scene["id"], "generation_id":record['id']},
                     run, accept,
                     preparation_controls=True)

    def _publish_prepared_record(self,scene_id,prepared):
        if prepared['affected_targets']:
            self.invalidate_scene(scene_id,'PREPARATION_INPUTS_SUPERSEDED',targets=prepared['affected_targets'])
        self.require_project().put('prepared',scene_id,prepared)

    def import_prepared(self):
        path, _ = QFileDialog.getOpenFileName(self, ui("Манифест W/V с точным происхождением"), "", "JSON (*.json)")
        if not path:
            return
        from .data_import import load_prepared_bundle
        scene = self.current_scene()
        project=self.require_project();previous=project.get('prepared',scene['id'])
        def run(cancel,progress):
            from .working_identity import publication_record
            arrays,manifest=load_prepared_bundle(Path(path),scene);artifact=project.save_arrays(arrays,manifest)
            return publication_record(project.directory,previous,{'scene_key':scene['id'],'manifest':manifest,'artifact':artifact})
        def accept(prepared):
            self._publish_prepared_record(scene['id'],prepared);self.refresh()
            self.status.setText(ui('Изменено только отображение V. W/GT/TRAIN сохранены с прежним view context.') if prepared['working_effect']=='PRESENTATION_ONLY' else ui('Новая версия W/V сохранена; затронутые задания отмечены отдельно.'))
        self._launch('IMPORT_PREPARED',{'source_manifest':str(path)},run,accept)

    def calculate_sample(self):
        from .sampling_preliminary import CHECK_PREVIEW, MODE, preview_directory, rating_digest, validate_plan
        if self.policy_combo.currentData() == MODE:
            project = self.require_project()
            expected_rating = rating_digest(project)
            def run(cancel, progress):
                result = preview_directory(project.directory, cancel, progress)
                if result["rating_hash"] != expected_rating:
                    raise RouteError("SAMPLE_INPUTS_CHANGED", ui("Рейтинг изменился после начала выбора сцен."))
                return result
            def accept(result):
                validate_plan(project, result)
                previous = project.get("sample", "current")
                records = [("sample_version", identity(previous), previous)] if previous else []
                project.put_many([*records, ("sample", "current", result), (CHECK_PREVIEW, "current", None)])
            self._launch("ANNOTATION_SAMPLE_PREVIEW", {"rating_hash": expected_rating}, run, accept)
            return
        rating = self.project.get("rating", "current")
        package = self.project.get("component_package", "current")
        if rating is None and package is not None:
            self.calculate_components(package)
            return
        if rating is None:
            raise RouteError("RATING_REQUIRED", ui("Сначала рассчитайте рейтинг."))
        policy = {"mode": self.policy_combo.currentData(),
                  "owner_amendment_sha256": "a9407898a427e8933ebdf33d087310e88f9215e74190c61923310a86eee28c8d",
                  "DAPI_profile": "da14fbb0ac1080d2d1b8"}
        candidates, excluded = candidates_from_ratings(rating, policy)
        result = assign_six(candidates)
        result.setdefault("candidate_count", len(candidates))
        result.update(policy=policy, excluded=excluded, rating_hash=identity(rating), development_exposed=True)
        self.project.put_many([("sample", "current", result), (CHECK_PREVIEW, "current", None)])
        self.refresh()
        self.status.setText(ui("Выборка рассчитана: 2 TRAIN_DEVELOPMENT и 4 CHECK_DEVELOPMENT")
                            if result["state"] == "SELECTION_PLAN_READY" else
                            ui("Выборка не готова: недостаточно допустимых сцен из разных CZI"))

    def preview_independent_check(self):
        from .sampling_preliminary import CHECK_PREVIEW, preview_directory, validate_plan
        project = self.require_project()
        experiment = self.experiment_root

        def run(cancel, progress):
            return preview_directory(project.directory, cancel, progress, replace_check=True, experiment=experiment)

        def accept(result):
            validate_plan(project, result)
            project.put(CHECK_PREVIEW, "current", result)

        self._launch("ANNOTATION_CHECK_PREVIEW", {"experiment": str(experiment) if experiment else None}, run, accept)

    def discard_check_preview(self):
        from .sampling_preliminary import CHECK_PREVIEW
        self.require_project().put(CHECK_PREVIEW, "current", None)
        self.refresh()

    def freeze_sample(self):
        from .sampling_preliminary import CHECK_PREVIEW, check_exposures, validate_plan
        sample = self.project.get("sample", "current")
        draft = self.project.get(CHECK_PREVIEW, "current")
        if draft is not None:
            if draft["state"] != "SELECTION_PLAN_READY":
                raise RouteError("SAMPLE_NOT_READY", ui("Нет четырёх новых допустимых полей CHECK."))
            self._check_sample_windows(draft, require_window=True)
            if QMessageBox.question(self, ui("Зафиксировать новый CHECK"),
                                    ui("Сохранить два TRAIN и заменить четыре CHECK? Прежний состав останется в истории.")) != QMessageBox.Yes:
                return
            exposures = check_exposures(self.experiment_root, self.project.meta("id"))
            validate_plan(self.project, draft, archive_scenes=exposures)
            frozen = dict(draft, frozen=True, freeze_id=identity(draft))
            saved = [] if self.project.get("sample_version", sample["freeze_id"]) else [
                ("sample_version", sample["freeze_id"], sample)]
            self.project.put_many([*saved,
                                   ("sample_version", frozen["freeze_id"], frozen),
                                   ("sample", "current", frozen), (CHECK_PREVIEW, "current", None)])
            self.refresh()
            self.status.setText(ui("Новый состав CHECK зафиксирован. Подготовьте W/V и создайте задания разметки."))
            return
        if sample and sample.get("imported_owner_selection") and sample.get("frozen"):
            self.status.setText(ui("Состав импортирован и зафиксирован; исходная версия сохранена."))
            return
        if sample is None or sample.get("state") != "SELECTION_PLAN_READY" or sample.get("stale"):
            raise RouteError("SAMPLE_NOT_READY", ui("Сначала нужен допустимый план шести сцен."))
        self._check_sample_windows(sample)
        if QMessageBox.question(self, ui("Зафиксировать выборку"), ui("Сохранить эти 2 TRAIN_DEVELOPMENT и 4 CHECK_DEVELOPMENT до разметки?\nCHECK не используется для настройки или обучения.")) != QMessageBox.Yes:
            return
        from .sampling_preliminary import validate_plan
        validate_plan(self.project, sample)
        frozen = dict(sample, frozen=True, freeze_id=identity(sample))
        from .sampling_preliminary import MODE
        if sample.get("policy", {}).get("mode") == MODE:
            self.project.put_many([("sample", "current", frozen), ("sample_version", frozen["freeze_id"], frozen)])
        else:
            self.project.put("sample", "current", frozen)
            self.project.put("sample_version", frozen["freeze_id"], frozen)
        self.refresh()
        self.status.setText(ui("Состав выборки зафиксирован"))

    def _check_sample_windows(self, sample, *, require_window=False):
        from .reference_windows import require_reference_core
        missing = []
        for member in sample['selected']:
            scene = self.project.get('scene', member['scene_key'])
            window = self.project.get('window', member['scene_key'])
            if scene is not None and window is not None:
                require_reference_core(scene, window, member['core_source_z'])
            elif require_window:
                missing.append((scene or {}).get('name', member['scene_key']))
        if missing:
            raise RouteError("WINDOW_REQUIRED", ui("Нужны зарегистрированные окна Z: ")+join_text(', ', (missing))+
                             ui(". После восстановления окон обновите черновик CHECK."))

    def create_tasks(self):
        sample = self.project.get("sample", "current")
        if sample is None or sample.get("frozen") is not True or sample.get("stale"):
            raise RouteError("FROZEN_SAMPLE_REQUIRED", ui("Сначала зафиксируйте состав выборки."))
        from .sampling_preliminary import validate_plan
        validate_plan(self.project, sample)
        self._check_sample_windows(sample)
        missing = []
        for selected in sample["selected"]:
            prepared = self.project.get("prepared", selected["scene_key"])
            scene = self.project.get("scene", selected["scene_key"])
            if prepared is None or scene is None or prepared.get("stale"):
                missing.append(selected["scene_key"])
                continue
            for target in TARGETS:
                blind = bool(sample.get("check_replacement") and selected["role"] == "CHECK_DEVELOPMENT")
                self._make_task(selected, target, prepared, scene, sample["freeze_id"], blind=blind)
        self.refresh()
        if missing:
            raise RouteError("PREPARED_IMAGES_MISSING", ui("Часть заданий ожидает W/V изображений выбранных сцен."), scenes=missing)
        self.tabs.setCurrentIndex(5)
        count = sum(not t.get("stale", False) for t in self.project.list("annotation_task"))
        self.status.setText(ui('Актуальных заданий разметки: {0}; предыдущие версии сохранены', (count)))

    def _make_task(self, selected, target, prepared, scene, sample_id, *, blind=False):
        for bound in (prepared.get("scene_key"), prepared["manifest"].get("scene_key")):
            if bound is not None and bound != selected["scene_key"]:
                raise RouteError("ANNOTATION_SCENE_MISMATCH", ui("Подготовка и выборка относятся к разным сценам одного CZI."))
        if prepared.get("stale"):
            raise RouteError("PREPARED_STALE", ui("После изменения входов нужна актуальная подготовка."))
        if scene.get("id"):
            from .prepared import validate_binding
            validate_binding(prepared["manifest"], scene, record_scene=selected["scene_key"])
        if prepared["manifest"].get("source_sha256")!=selected["source_sha256"]:
            raise RouteError("ANNOTATION_SOURCE_MISMATCH", ui("Подготовка и выборка относятся к разным исходникам."))
        prepared_core = prepared["manifest"].get("core_source_z", prepared["manifest"].get("source_z"))
        if prepared_core != selected["core_source_z"]:
            raise RouteError("ANNOTATION_CORE_MISMATCH",
                             ui("Окно W/V отличается от закреплённого окна выборки. Используйте изображения именно этого окна или пересчитайте зависимые измерения и выборку."),
                             prepared_core=prepared_core, selected_core=selected["core_source_z"])
        data_kind = prepared["manifest"].get("data_kind", self.project.setting("data_kind", "REAL_OBSERVATIONS"))
        role = selected["role"]
        if data_kind == "SYNTHETIC_DEMONSTRATION" and not role.startswith("DEMO_"):
            role = "DEMO_" + role
        for existing in self.project.list("annotation_task"):
            if (not existing.get("stale") and existing["scene_key"] == selected["scene_key"]
                    and existing["target"] == target and existing["role"] == role
                    and bool(existing.get("blank_initial_mask")) == blind
                    and existing["source_sha256"] == selected["source_sha256"]
                    and existing["source_z"] == selected["core_source_z"]
                    and existing["prepared"]["artifact"]["sha256"] == prepared["artifact"]["sha256"]
                    and identity(existing["prepared"]["manifest"]) == identity(prepared["manifest"])):
                aliases = set(existing.get("equivalent_sample_ids", []))
                aliases.add(sample_id)
                existing["equivalent_sample_ids"] = sorted(aliases)
                self.project.put("annotation_task", existing["id"], existing)
                return existing["id"]
        task_id = identity({"sample": sample_id, "scene": selected["scene_key"], "target": target,
                            "prepared_manifest":identity(prepared["manifest"]),
                            "prepared_artifact_sha256":prepared["artifact"]["sha256"]})
        task = {"id": task_id, "scene_key": selected["scene_key"],
            "name": join_text(' · ', (filter(None, [scene.get("file_name"), scene["name"], TARGET_NAMES[target]]))), "target": target,
            "role": role, "data_kind": data_kind, "source_z": selected["core_source_z"], "sample_id": sample_id,
            "prepared": prepared, "source_sha256": selected["source_sha256"]}
        if blind:
            task["blank_initial_mask"] = True
        self.project.put("annotation_task", task_id, task)
        return task_id

    def import_annotation_package(self):
        path, _ = QFileDialog.getOpenFileName(self, ui("Пакет принятой выборки и изображений для разметки"), "", "JSON (*.json)")
        if not path:
            return
        from .data_import import import_annotation_bundle
        imported = import_annotation_bundle(Path(path), self.project)
        self.refresh()
        self.status.setText(ui('Подготовлено заданий: {0}', (imported)))

    def open_task(self):
        if self.project is None:
            return
        task_id = self.task_combo.currentData()
        if not task_id:
            if self.editor:self.editor.save()
            self.clear_annotation_context()
            return
        if self.suggestion is not None and self.task and task_id != self.task["id"]:
            if QMessageBox.question(self, ui("Предложение помощника"), ui("Отбросить неприменённое предложение и открыть другое задание?")) != QMessageBox.Yes:
                self.task_combo.blockSignals(True)
                self.task_combo.setCurrentIndex(self.task_combo.findData(self.task["id"]))
                self.task_combo.blockSignals(False)
                return
        try:
            if self.editor:
                self.editor.save()
            previous_id=self.task['id'] if self.task else None
            task = self.project.get("annotation_task", task_id)
            if task is None:
                raise RouteError('ANNOTATION_TASK_MISSING',ui('Выбранное задание отсутствует в проекте.'))
            prepared = task["prepared"]
            images = self.project.load_arrays(prepared["artifact"])
            manifest = prepared["manifest"]
            observed = manifest["source_z"]
            core = [observed.index(z) for z in task["source_z"]]
            working = images["W_" + task["target"]][core]
            display = images["V_" + task["target"]][core]
            sy, sx = manifest["geometry"]["target_spacing_yx_um"]
            lineage = {"working_sha256": identity({"artifact": prepared["artifact"]["sha256"], "array": "W_" + task["target"], "core": core}),
                       "display_sha256": identity({"artifact": prepared["artifact"]["sha256"], "array": "V_" + task["target"], "core": core}),
                       "source_sha256": task["source_sha256"], "source_z": task["source_z"], "target": task["target"],
                       "spacing_zyx_um": [manifest["spacing_z_um"], sy, sx], "geometry_hash": identity(manifest["geometry"]),
                       "role": task["role"], "sample_id": task["sample_id"]}
            lineage["data_kind"] = task.get("data_kind", "REAL_OBSERVATIONS")
            lineage["scene_key"] = task["scene_key"]
            lineage["geometry"] = manifest["geometry"]
            lineage["preparation_manifest_hash"] = identity(manifest)
            lineage["source_annotation_scope"] = task.get("annotation_scope", "ENGINEERING_OR_FROZEN_SAMPLE_SCOPE")
            initial = None if task.get("blank_initial_mask") else images.get("labels_" + task["target"])
            initial = initial[core] if initial is not None else None
            if initial is not None:
                lineage["initial_prelabels"] = {"artifact_sha256": prepared["artifact"]["sha256"],
                                                "model_sha256": manifest.get("initial_prediction_model_sha256"),
                                                "state": "IMPORTED_UNREVIEWED_NOT_GT"}
            frozen_prelabels = self.project.get("prelabels", task["scene_key"])
            if initial is None and frozen_prelabels is not None and not task.get("blank_initial_mask"):
                label_path = Path(frozen_prelabels["path"])
                if file_hash(label_path) != frozen_prelabels["sha256"]:
                    raise RouteError("PRELABELS_CHANGED", ui("Замороженная предразметка изменена."))
                with np.load(label_path, allow_pickle=False) as archive:
                    source_indices = [frozen_prelabels["source_z"].index(z) for z in task["source_z"]]
                    initial = archive["labels_" + task["target"]][source_indices]
                lineage["prelabels_sha256"] = frozen_prelabels["sha256"]
                lineage["initial_prelabels"] = {"sha256": frozen_prelabels["sha256"],
                                                "model_sha256": frozen_prelabels["model_sha256"],
                                                "actual_parameter_hash": frozen_prelabels.get("actual_parameter_hash"),
                                                "profile_hash": frozen_prelabels.get("profile_hash"),
                                                "state": "FROZEN_BASELINE_UNREVIEWED_NOT_GT"}
            support = images.get("support_" + task["target"])
            support = support[core] if support is not None else None
            if task.get('owner_snapshot'):
                from .real_data_adoption import open_owner_annotation
                self.editor=open_owner_annotation(self.project,task)
            else:
                self.editor = Annotation(self.project, task_id, working.shape, lineage, initial, support)
            self.task = task
            if self.navigation:self.navigation.set("last_task", task_id)
            self.image_arrays = {"W": working, "V": display}
            self.suggestion = None
            self.prompt_points, self.prompt_labels, self.prompt_box = [], [], None
            self.delete_preview, self.link_id = None, None
            self.canvas.clear_gesture()
            if previous_id != task_id:
                self.object_id.blockSignals(True);self.object_id.setValue(0);self.object_id.blockSignals(False)
            self.z_slider.blockSignals(True)
            self.z_slider.setRange(0, working.shape[0] - 1)
            self.z_slider.setValue(min(self.editor.settings.get("z", 0), working.shape[0] - 1))
            self.z_slider.blockSignals(False)
            for box, key in [(self.mask_visible, "show_masks"), (self.id_visible, "show_ids")]:
                box.blockSignals(True)
                box.setChecked(self.editor.settings[key])
                box.blockSignals(False)
            self.view_combo.blockSignals(True)
            self.view_combo.setCurrentIndex(0 if self.editor.settings.get("view") == "V" else 1)
            self.view_combo.blockSignals(False)
            self.mask_opacity.blockSignals(True)
            self.mask_opacity.setValue(int(self.editor.settings.get('mask_opacity_percent',41)))
            self.mask_opacity.blockSignals(False)
            self.opacity_label.setText(str(self.mask_opacity.value())+'%')
            if self.editor.overlap_draft is not None:
                self.object_id.blockSignals(True)
                self.object_id.setValue(self.editor.overlap_draft["object_id"])
                self.object_id.blockSignals(False)
                self.tool_combo.setCurrentIndex(self.tool_combo.findData("erase"))
            self.render_annotation()
            self.update_task_navigation()
            self.canvas.defer_fit()
        except Exception as error:
            self.clear_annotation_context(lambda: self.tr("Не удалось открыть выбранное задание. Прежняя разметка сохранена. Выберите другое задание или восстановите его входы."))
            self.update_task_navigation()
            self.show_error(error)

    def render_annotation(self):
        if self.editor is None or self.image_arrays is None:
            self.annotation_save_notice.set_message(lambda: self.tr("Выберите доступное задание разметки."))
            self._enable_annotation(False)
            return
        self._enable_annotation(self.worker is None)
        z = self.z_slider.value()
        draft = self.editor.overlap_draft
        draft_mask = self.editor.overlap_mask() if draft is not None and draft["z"] == z else None
        overlap_pixels = self.editor.overlap_pixels(draft_mask) if draft_mask is not None else None
        self.render_overlap(draft, draft_mask, overlap_pixels)
        reviewed = bool(self.editor.review[z])
        self.review_button.setText(self.review_caption())
        self.review_button.setEnabled(self.worker is None and (draft_mask is None or reviewed))
        self.object_id.setEnabled(draft is None)
        self.z_link_button.setEnabled(draft is None)
        checkpoint = self._checkpoint("microsam")
        weights_available = bool(checkpoint and Path(checkpoint).expanduser().is_file())
        self.sam_weights_label.set_message(
            lambda available: self.tr("Файл весов vit_b_lm найден") if available
            else self.tr("Файл весов vit_b_lm не найден. Укажите его в настройках."), weights_available)
        self.sam_weights_label.setToolTip(checkpoint)
        last = self.editor.history[self.editor.cursor-1] if self.editor.cursor else {}
        linked = len(last["details"]["groups"]) if last.get("tool") == "AUTO_LINK_ACQUIRED_Z" else None
        self.annotation_save_notice.set_message(self.annotation_saved_caption, self.editor.cursor, linked)
        view = "V" if self.view_combo.currentIndex() == 0 else "W"
        images = self.image_arrays[view]
        interval = (0, 1) if view == "V" else (float(images.min()), float(images.max()))
        self.canvas.show_plane(images[z], self.editor.labels[z], self.editor.support[z],
                               show_masks=self.mask_visible.isChecked(), show_ids=self.id_visible.isChecked(),
                               selected=self.object_id.value(), suggestion=self.suggestion, interval=interval,
                               delete_region=self.delete_preview,
                               delete_ids=self.editor.region_ids(z,self.delete_preview,self.delete_mode.currentData()) if self.delete_preview is not None else (),
                               mask_alpha=round(self.mask_opacity.value()*255/100),
                               overlap_draft=draft_mask, overlap_pixels=overlap_pixels)
        self.canvas.show_prompts(self.prompt_points, self.prompt_labels, self.prompt_box)
        self.z_label.setText(ui('Z {0} · {1}/{2}', (self.task['source_z'][z] + 1), (z + 1), (len(images))))
        from .datasets import annotation_task_status
        current = annotation_task_status(self.project, self.task)
        self.freeze_button.setEnabled(self.worker is None and current["usable"] and draft is None)
        ref_changed = False
        if self.editor.last_frozen:
            from .freshness import reference_is_current
            reference = self.project.get("reference", self.editor.last_frozen)
            ref_changed = bool(reference and not reference_is_current(self.project, reference))
        object_id = self.object_id.value()
        pixels = int(np.count_nonzero(self.editor.labels[z] == object_id)) if object_id else 0
        self.annotation_info.set_message(
            self.annotation_info_caption, self.task["role"], int(self.editor.review.sum()), len(images), reviewed,
            self.link_id, int(np.count_nonzero(self.editor.support[z] == 0)), object_id, pixels,
            self.suggestion is not None, self.task.get("stale", False),
            (current["reason"], current["message"]) if not current["usable"] else None, ref_changed,
        )

    def annotation_saved_caption(self, actions, links):
        result = self.tr("Сохранённый черновик: %n действие. GT фиксируется отдельно.", "", actions)
        if links is not None:
            result += " " + self.tr("Последняя правка — автосвязь: %n цепочка. Отмена — Ctrl+Z.", "", links)
        return result

    def annotation_info_caption(self, role, reviewed, layers, current, link_id, unknown_px, object_id,
                                object_px, proposal, stale, blocked, changed):
        layer_state = self.tr("проверен") if current else self.tr("требует проверки")
        suggestion = self.tr("ожидает применения") if proposal else self.tr("нет")
        lines = [role, self.tr("Проверено слоёв: {done}/{total}").format(done=reviewed, total=layers),
                 self.tr("Текущий слой: {state}").format(state=layer_state),
                 self.tr("ID для связи: {id}").format(id=link_id or self.tr("не выбран")),
                 self.tr("Неизвестная поддержка на Z: {count} px").format(count=unknown_px),
                 self.tr("Выбранный ID: {id} · {count} px").format(id=object_id, count=object_px),
                 self.tr("Предложение SAM: {state}").format(state=suggestion)]
        if stale:
            lines.insert(0, self.tr("ПРЕДЫДУЩАЯ ВЕРСИЯ ВХОДОВ · фиксация GT закрыта"))
        if blocked is not None:
            lines.insert(0, self.tr("ФИКСАЦИЯ ЗАКРЫТА · {reason}").format(reason=self.error_caption(*blocked)))
        if changed:
            lines.insert(0, self.tr("ЧЕРНОВИК ИЗМЕНЁН · для новых сечений нужна повторная фиксация"))
        return join_text('\n', (lines))

    def render_overlap(self, draft, mask, intersection):
        self.overlap_bar.setVisible(draft is not None)
        if draft is None:
            return
        self.overlap_return.setVisible(mask is None)
        self.overlap_accept.setVisible(mask is not None)
        source_z = self.task["source_z"][draft["z"]] + 1
        current = self.editor.overlap_is_current()
        if mask is None:
            message = lambda: self.tr("Вернитесь к слою маски, чтобы продолжить правку.")
        elif not current:
            message = lambda: self.tr("Исходный слой изменился. Отбросьте черновик и повторите правку.")
        elif not mask.any():
            message = lambda: self.tr("Маска пуста. Добавьте область кистью или отбросьте черновик.")
        elif intersection.any():
            ids = np.unique(self.editor.labels[draft["z"]][intersection]).tolist()
            id_list = join_text(', ', (map(str, ids[:6]))) + ("…" if len(ids) > 6 else "")
            count = int(intersection.sum())
            message = lambda: self.tr("{count} px пересекаются с ID {ids}. Уберите красную область ластиком.").format(count=count, ids=id_list)
        else:
            message = lambda: self.tr("Пересечение устранено. Проверьте границу и нажмите «Принять маску».")
        self.overlap_label.set_message(
            lambda object_id, z, detail: self.tr("Черновик ID {id} · Z {z}. {detail}").format(id=object_id, z=z, detail=detail()),
            draft["object_id"], source_z, message)
        self.overlap_accept.setEnabled(current and mask is not None and mask.any() and not intersection.any())

    def return_to_overlap(self):
        if self.editor and self.editor.overlap_draft is not None:
            self.z_slider.setValue(self.editor.overlap_draft["z"])
            self.canvas.setFocus()

    def accept_overlap(self):
        if self.editor and self.editor.overlap_draft is not None:
            if self.canvas._stroke or self.canvas._contour:
                raise RouteError("OVERLAP_GESTURE_UNFINISHED", ui("Завершите или отмените текущий штрих перед принятием."))
            self.editor.accept_overlap()
            self.render_annotation()
            self.canvas.setFocus()

    def discard_overlap(self):
        if self.editor and self.editor.overlap_draft is not None:
            self.editor.discard_overlap()
            self.canvas.clear_gesture()
            self.render_annotation()
            self.canvas.setFocus()

    def z_changed(self):
        if self.suggestion is not None:
            if QMessageBox.question(self, ui("Предложение помощника"), ui("Отбросить неприменённое предложение и перейти к другому Z?")) != QMessageBox.Yes:
                self.z_slider.blockSignals(True)
                self.z_slider.setValue(self.editor.settings.get("z", 0))
                self.z_slider.blockSignals(False)
                return
        if self.editor:
            self.editor.settings["z"] = self.z_slider.value()
            self.editor.save()
        self.clear_prompts()

    def visibility_changed(self):
        if self.editor:
            self.editor.set_visibility(self.mask_visible.isChecked(), self.id_visible.isChecked())
        self.render_annotation()

    def view_changed(self):
        if self.editor:
            self.editor.settings["view"] = "V" if self.view_combo.currentIndex() == 0 else "W"
            self.editor.save()
        self.render_annotation()

    def select_new_id(self):
        if self.editor and self.editor.overlap_draft is None:
            self.object_id.setValue(self.editor.new_id())

    def edit(self, callback):
        if self.editor is None:
            return
        try:
            callback(self.editor, self.z_slider.value())
            self.render_annotation()
        except Exception as error:
            self.show_error(error)

    def annotation_click(self, y, x):
        if self.editor is None:
            return
        tool = self.tool_combo.currentData()
        if tool == "select":
            if self.editor.overlap_draft is None:
                self.object_id.setValue(int(self.editor.labels[self.z_slider.value(), y, x]))
        elif tool == "fill":
            self.edit(lambda editor, z: editor.fill(z, (y, x), self.object_id.value()))
        elif tool == "split_component":
            self.guard(lambda: self.split_clicked_component(y, x))
        elif tool in {"positive", "negative"}:
            self.prompt_points.append([y, x])
            self.prompt_labels.append(int(tool == "positive"))
            self.canvas.show_prompts(self.prompt_points, self.prompt_labels, self.prompt_box)
            self.status.set_message(
                lambda count: self.tr("Точек помощника: {count} · запросите и примените предложение microSAM").format(count=count),
                len(self.prompt_points))

    def split_clicked_component(self, y, x):
        if self.suggestion is not None:
            self.status.set_message(lambda: self.tr("Сначала примените предложение µSAM или очистите его."))
            return
        z = self.z_slider.value()
        source_id = int(self.editor.labels[z, y, x])
        new_id = self.editor.split_component(z, (y, x))
        if new_id is None:
            if source_id:
                self.status.set_message(lambda: self.tr("У ID один связный фрагмент на слое. Для слитых клеток выберите «Разделить выбранный объект»."))
            else:
                self.status.set_message(lambda: self.tr("Щёлкните внутри маски с общим ID."))
            return
        with QSignalBlocker(self.object_id):
            self.object_id.setValue(new_id)
        self.render_annotation()
        self.status.set_message(
            lambda before, after: self.tr("Фрагмент ID {before} получил ID {after} на текущем слое.").format(before=before, after=after),
            source_id, new_id)

    def annotation_stroke(self, points):
        if self.editor is None:
            return
        mask = np.zeros((512, 512), dtype=bool)
        radius = self.brush_radius.value()
        dense = []
        for first, last in zip(points, points[1:] or points):
            steps = max(1, int(np.hypot(last[0] - first[0], last[1] - first[1])) + 1)
            dense.extend(zip(np.linspace(first[0], last[0], steps), np.linspace(first[1], last[1], steps)))
        if not dense:
            dense = points
        for y, x in dense:
            y0, y1 = max(0, int(y) - radius), min(512, int(y) + radius + 1)
            x0, x1 = max(0, int(x) - radius), min(512, int(x) + radius + 1)
            yy, xx = np.ogrid[y0:y1, x0:x1]
            mask[y0:y1, x0:x1] |= (yy - y) ** 2 + (xx - x) ** 2 <= radius**2
        if self.tool_combo.currentData() == "erase":
            if self.editor.overlap_draft is not None:
                self.edit(lambda e, z: e.edit_overlap(z, mask, erase=True))
            else:
                self.edit(lambda e, z: e.erase(z, mask, self.object_id.value()))
        else:
            self.guard(lambda: self.draw_mask(mask, details={"radius_px": radius}))

    def annotation_contour(self, points):
        if self.editor is None:
            return
        try:
            mask = polygon_mask(points, (512, 512))
            tool = self.tool_combo.currentData()
            if tool in {"contour","outline"}:
                self.draw_mask(mask, tool="CONTOUR_AUTOFILL", details={"vertices_yx": points})
            elif tool == "split":
                self.edit(lambda e, z: e.split(z, self.object_id.value(), mask))
            elif tool == "delete_polygon":
                self.delete_preview = mask
                self.update_delete_preview()
            elif tool in {"unknown", "known"}:
                self.edit(lambda e, z: e.set_support(z, mask, tool == "known"))
        except Exception as error:
            self.show_error(error)

    def draw_mask(self, mask, *, replace=False, tool="DRAW", details=None):
        editor, z = self.editor, self.z_slider.value()
        if editor.overlap_draft is not None:
            editor.edit_overlap(z, mask)
            self.render_annotation()
            return True
        ident = self.object_id.value()
        options = dict(replace=replace, tool=tool, details=details)
        try:
            editor.apply_mask(z, mask, ident, **options)
        except RouteError as error:
            if error.code != "OBJECT_OVERLAP":
                raise
            dialog = QMessageBox(self)
            dialog.setWindowTitle(ui("Пересечение масок"))
            ids = error.details["conflicting_ids"]
            id_list = join_text(', ', (map(str, ids[:6]))) + ("…" if len(ids) > 6 else "")
            dialog.setText(ui('Маска ID {0} пересекает ID {1}.', (ident), (id_list)))
            dialog.setInformativeText(ui("Сохраните её как черновик, чтобы исправить границу ластиком, кистью или обводкой."))
            keep = dialog.addButton(ui("Оставить для правки"), QMessageBox.AcceptRole)
            cancel = dialog.addButton(ui("Отмена"), QMessageBox.RejectRole)
            dialog.setDefaultButton(cancel)
            dialog.exec()
            if dialog.clickedButton() is not keep:
                return False
            editor.apply_mask(z, mask, ident, retain_overlap=True, **options)
            self.tool_combo.setCurrentIndex(self.tool_combo.findData("erase"))
            self.clear_prompts()
            self.canvas.setFocus()
            return True
        self.render_annotation()
        return True

    def annotation_rectangle(self, box):
        tool = self.tool_combo.currentData()
        if tool == "box":
            self.prompt_box = box
            self.canvas.show_prompts(self.prompt_points, self.prompt_labels, self.prompt_box)
            self.status.set_message(lambda: self.tr("Рамка помощника выбрана; нажмите microSAM"))
        elif tool == "relabel_rectangle":
            self.guard(lambda: self.assign_ids_in_rectangle(box))
        elif tool == "delete_rectangle":
            mask = np.zeros((512, 512), bool)
            y0, x0, y1, x1 = box
            mask[y0:y1, x0:x1] = True
            self.delete_preview = mask
            self.update_delete_preview()

    def assign_ids_in_rectangle(self, box):
        if self.editor is None:
            return
        if self.suggestion is not None:
            self.status.set_message(lambda: self.tr("Сначала примените предложение µSAM или очистите его."))
            return
        y0, x0, y1, x1 = box
        if (y1 - y0, x1 - x0) == (1, 1):
            self.status.set_message(lambda: self.tr("Протяните рамку вокруг фрагментов."))
            return
        assigned, crossing = self.editor.assign_rectangle_ids(self.z_slider.value(), box)
        if assigned:
            with QSignalBlocker(self.object_id):
                self.object_id.setValue(0)
            self.render_annotation()
        self.status.set_message(self.rectangle_caption, assigned, crossing)

    def rectangle_caption(self, assigned, crossing):
        message = (self.tr("Назначено {count} новых ID.").format(count=assigned) if assigned
                   else self.tr("В рамке нет целиком выделенных фрагментов."))
        if crossing:
            message += " " + self.tr("На границе рамки пропущено {count}.").format(count=crossing)
        return message

    def update_delete_preview(self):
        if self.editor is not None and self.delete_preview is not None:
            ids = self.editor.region_ids(self.z_slider.value(), self.delete_preview, self.delete_mode.currentData())
            self.delete_label.set_message(
                lambda ids_text: self.tr("Будут удалены ID текущего YX: {ids}").format(ids=ids_text or self.tr("нет")),
                join_text(', ', (map(str, ids))))
            self.render_annotation()

    def confirm_delete(self):
        if self.editor is None or self.delete_preview is None:
            return
        ids = self.editor.region_ids(self.z_slider.value(), self.delete_preview, self.delete_mode.currentData())
        if ids and QMessageBox.question(self, ui("Удалить объекты текущего YX"), ui("Удалить целые маски ID: ") + join_text(', ', (map(str, ids))) + ui("?\nДругие Z сохранятся. Undo доступен.")) == QMessageBox.Yes:
            self.edit(lambda e, z: e.delete_region(z, self.delete_preview, self.delete_mode.currentData(), ids))
            self.delete_preview = None
            self.delete_label.set_message(lambda: self.tr("Удаление завершено"))
            self.render_annotation()

    def cancel_delete_preview(self):
        self.delete_preview = None
        self.delete_label.set_message(lambda: self.tr("Область удаления не выбрана"))
        self.canvas.clear_gesture()
        self.render_annotation()

    def remember_id(self):
        if self.object_id.value() > 0:
            self.link_id = self.object_id.value()
            self.render_annotation()

    def save_annotation_draft(self):
        if self.editor is None:
            return
        self.editor.save()
        values = (self.editor.cursor, self.editor.overlap_draft is not None)
        self.annotation_save_notice.set_message(self.draft_saved_caption, *values)
        self.status.set_message(self.draft_saved_caption, *values)

    def draft_saved_caption(self, actions, has_overlap):
        note = self.tr("Черновик сохранён · %n действие · GT не фиксировалась.", "", actions)
        if has_overlap:
            note += " " + self.tr("Маска с пересечением сохранена отдельно.")
        return note

    def open_z_links(self):
        if self.editor is None or self.navigation_busy():
            return
        self.editor.require_resolved_overlap()
        if self.canvas._stroke or self.canvas._contour or self.canvas._latched or self.canvas._drag_start is not None:
            raise RouteError('Z_LINK_UNFINISHED_EDIT', ui('Завершите или отмените незаконченный жест перед автосвязью. Принятые правки уже сохранены.'))
        from .annotation_z_links import capture, apply
        from .annotation_z_links_ui import ZLinkDialog
        editor = self.editor
        dialog = ZLinkDialog(self, capture(editor))
        try:
            if dialog.exec() != QDialog.Accepted:
                return
            if editor is not self.editor:
                raise RouteError('Z_LINK_CONTEXT_CHANGED', ui('Выбрано другое задание; связи не применены.'))
            selected = set(dialog.selected_keys())
            if not apply(editor, dialog.plan, selected):
                return
            mapping = {int(old): new for g in dialog.plan['groups'] if g['key'] in selected for old, new in g['mapping'].items()}
            self.object_id.setValue(mapping.get(self.object_id.value(), self.object_id.value()))
            self.link_id = mapping.get(self.link_id, self.link_id)
            self.render_annotation()
            self.status.setText(ui('Автосвязь сохранена · цепочек {0} · ID связано {1}. Контуры сохранены; проверьте затронутые слои. Отмена — Ctrl+Z.', (len(selected)), (len(mapping))))
        finally:
            dialog.reject()
            dialog.deleteLater()

    def link_selected(self):
        if self.editor is None or self.link_id is None:
            raise RouteError("LINK_TARGET_REQUIRED", ui("Сначала запомните ID объекта для связи через Z."))
        self.edit(lambda e, z: e.link_on_plane(z, self.object_id.value(), self.link_id))
        self.object_id.setValue(self.link_id)

    def merge_ids(self):
        if self.editor is None:
            return
        text, accepted = QInputDialog.getText(self, ui("Явное объединение глобальных объектов"), ui("Второй ID; действие затронет все приобретённые Z"))
        if not accepted:
            return
        if not text.isdecimal() or not 1 <= int(text) <= 2**32-1:
            raise RouteError("INVALID_OBJECT_ID", ui("Укажите существующий положительный uint32 ID."))
        other = int(text)
        message = ui("Объединить глобальные ID {0} и {1}? Геометрия не дополняется.", self.object_id.value(), other)
        if QMessageBox.question(self, ui("Объединить через все Z"), message) == QMessageBox.Yes:
            self.edit(lambda e, z: e.merge([self.object_id.value(), other], self.object_id.value()))

    def undo_annotation(self):
        if self.editor and self.worker is None:
            if self.editor.overlap_draft is not None:
                self.return_to_overlap()
            self.editor.undo()
            self.render_annotation()

    def redo_annotation(self):
        if self.editor and self.worker is None:
            if self.editor.overlap_draft is not None:
                self.return_to_overlap()
            self.editor.redo()
            self.render_annotation()

    def mark_reviewed(self):
        if self.editor:
            z = self.z_slider.value()
            self.editor.mark_reviewed(z, not self.editor.review[z])
            self.render_annotation()

    def clear_prompts(self):
        self.prompt_points, self.prompt_labels, self.prompt_box = [], [], None
        self.suggestion = None
        self.delete_preview = None
        self.delete_label.set_message(lambda: self.tr("Область удаления не выбрана"))
        self.canvas.clear_gesture()
        self.render_annotation()

    def ask_assistance(self):
        if self.editor is None:
            return
        self.editor.require_resolved_overlap()
        checkpoint = self._checkpoint("microsam")
        if not checkpoint or not Path(checkpoint).expanduser().is_file():
            raise RouteError("SAM_WEIGHTS_REQUIRED", ui("Укажите существующий файл весов vit_b_lm в настройках."))
        z = self.z_slider.value()
        selected = self.object_id.value()
        image = self.image_arrays["W"][z]
        selected_mask = self.editor.labels[z] == selected if selected else np.zeros_like(image, bool)
        input_artifact = self.project.save_arrays({"image": image, "mask": selected_mask},
            {"task": self.task["id"], "source_z": self.task["source_z"][z], "role": "IMMUTABLE_ASSISTANCE_INPUT"})
        temporary = self.project.directory / input_artifact["path"]
        low, high = float(self.image_arrays["W"].min()), float(self.image_arrays["W"].max())
        checkpoint_hash = self.project.setting("microsam_checkpoint_sha256", "ffe862fa5b58d78375506041faf0eb3927ced5b5391e8be383e6d7ac07aed924")
        if not checkpoint_hash:
            raise RouteError("SAM_IDENTITY_NOT_FROZEN", ui("Сохраните веса microSAM в настройках для закрепления их идентичности."))
        request = {"operation": "assistance", "checkpoint": checkpoint, "checkpoint_sha256": checkpoint_hash,
                   "image_path": str(temporary), "conversion": {"method": "FULL_WORKING_STACK_MINMAX_UINT8", "low": low, "high": high},
                   "input_arrays_sha256": input_artifact["sha256"], "working_image_sha256": self.editor.lineage["working_sha256"],
                   "target": self.task["target"], "source_z": self.task["source_z"][z],
                   "points_yx": self.prompt_points, "point_labels": self.prompt_labels, "box_yxyx": self.prompt_box}
        from .process import execute_worker
        task_id = self.task["id"]
        def accept(result):
            if self.task["id"] != task_id or self.z_slider.value() != z:
                raise RouteError("STALE_ASSISTANCE_PLANE", ui("Плоскость изменилась; предложение не применено."))
            suggestion_path = Path(result["suggestion_path"])
            if file_hash(suggestion_path) != result["suggestion_sha256"]:
                raise RouteError("ASSISTANCE_OUTPUT_CHANGED", ui("Изменилось предложение помощника."))
            self.suggestion = np.load(suggestion_path, allow_pickle=False).astype(bool)
            self.assistance_receipt = result
            self.render_annotation()
        python, directory = self._python("microsam"), self.project.directory
        self._launch("MICROSAM_SUGGESTION", {"task": task_id, "z": z, "checkpoint_sha256": request["checkpoint_sha256"]},
                     lambda cancel, progress: execute_worker(python, request, directory, cancel, progress), accept)

    def apply_suggestion(self):
        if self.editor is None or self.suggestion is None:
            return
        self.editor.require_resolved_overlap()
        selected = self.object_id.value()
        if selected == 0:
            selected = self.editor.new_id()
            self.object_id.setValue(selected)
        if self.draw_mask(self.suggestion, replace=True, tool="MICROSAM_APPLY",
                          details={"points_yx": self.prompt_points, "point_labels": self.prompt_labels,
                                   "box_yxyx": self.prompt_box, "model_receipt": self.assistance_receipt}) and self.suggestion is not None:
            self.clear_prompts()

    def freeze_reference(self):
        if self.editor:
            from .datasets import annotation_task_metadata
            annotation_task_metadata(self.project,self.project.get('annotation_task',self.task['id']))
            if self.task.get("stale"):
                raise RouteError("ANNOTATION_INPUTS_SUPERSEDED", ui("Для текущего маршрута создайте задание с новой подготовкой. Прежние правки сохранены."))
            if self.suggestion is not None:
                raise RouteError("ASSISTANCE_NOT_RESOLVED", ui("Примените или явно очистите предложение помощника перед фиксацией GT."))
            manifest = self.editor.export_reference()
            label = ui("Сохранена тестовая версия, не GT: ") if manifest.get("validation_scope") == "ENGINEERING_GUI_TEST" else ui("Сохранена неизменяемая версия разметки: ")
            self.render_annotation()
            self.page_changed()
            self.status.setText(label + manifest["id"][:12])

    def export_training_dataset(self, reference_id):
        from .datasets import load_reference, export_dataset
        project = self.require_project()
        context = load_reference(project, reference_id)
        def accept(manifest):
            project.put("section_dataset", manifest["id"], manifest)
            self.training_page.accept_export(manifest)
        self._launch("EXPORT_TRAIN_SECTIONS", {"reference_id": reference_id},
                     lambda cancel, progress: export_dataset(context, project.directory, cancel, progress), accept)

    def export_training_flows(self, selection):
        from .datasets import load_reference
        from .process import execute_worker
        project = self.require_project()
        context = load_reference(project, selection["reference_id"])
        section = context.section(selection["orientation"], selection["index"])
        if not section.support.all():
            raise RouteError("UNSUPPORTED_SUPPORT_POLICY", ui("Для unknown support сначала нужна политика O07."))
        artifact = project.save_arrays({"labels": section.labels, "support": section.support}, section.metadata)
        request = {"operation": "training_flow_targets", "role": context.task["role"],
                   "lineage": section.metadata, "engineering_only": context.engineering,
                   "input_path": str(project.directory / artifact["path"]), "input_sha256": artifact["sha256"]}
        def accept(result):
            self.training_page.accept_flows(result, selection)
            project.put("training_flow_cache", result["id"], result)
        python, directory = self._python("cellpose"), project.directory
        self._launch("TRAIN_FLOW_TARGETS", selection,
                     lambda cancel, progress: execute_worker(python, request, directory, cancel, progress), accept)

    def save_training_plan(self, plan):
        from .training_plan import save_plan
        self.finetune_page.accept_plan(save_plan(self.require_project(), plan))

    def start_product_training(self, plan):
        from .training_plan import validate_product_start
        validate_product_start(self.require_project(), plan)

    def import_corrected_owner_data(self,path):
        from .real_data import stage
        from .real_data_adoption import accept
        project=self.require_project()
        def install(value):
            record=accept(project,value)
            self.refresh();self.finetune_page.owner_data.set_project(project)
            self.finetune_page.real.set_project(project)
            self.finetune_page.content.setCurrentWidget(self.finetune_page.owner_data)
            self.status.setText(ui('Подключены исправленные TRAIN/CHECK. 3D ID и фактический review сохранены; CHECK в обучение не включён.'))
        self._launch('OWNER_CORRECTED_DATA_IMPORT',{'bundle':path},lambda cancel,progress:stage(project,path,cancel,progress),install)

    def open_training_roster_task(self,row):
        """Navigate to the exact declared scene and channel; do not edit GT."""
        project=self.require_project()
        if self.navigation_busy():raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь текущей операции.'))
        tasks=[t for t in project.list('annotation_task') if not t.get('stale')
               and t['scene_key']==row['scene_id'] and t['target']==row['target']
               and t['role'].removeprefix('DEMO_').startswith(row['role'])]
        self.tabs.setCurrentIndex(5)
        if len(tasks)!=1:
            self.status.setText(ui('Задание {0} / {1} / {2}: {3}. Подготовьте входы и откройте нужную аннотацию.',
                row['label'],row['target'],row['role'],ui('не создано') if not tasks else ui('несколько редакций')))
            return False
        # Respect the existing annotation draft/suggestion guard in refresh_tasks.
        for widget in (self.task_search,self.task_target,self.task_role,self.task_history):
            widget.blockSignals(True)
        try:
            self.task_search.clear();self.task_target.setCurrentIndex(self.task_target.findData(row['target']))
            self.task_role.setCurrentIndex(self.task_role.findData(row['role']));self.task_history.setChecked(False)
        finally:
            for widget in (self.task_search,self.task_target,self.task_role,self.task_history):widget.blockSignals(False)
        self.refresh_tasks()
        index=self.task_combo.findData(tasks[0]['id'])
        if index<0:
            self.status.setText(ui('Задание не переключено · сохранена текущая разметка.'));return False
        self.task_combo.setCurrentIndex(index)
        return bool(self.task and self.task['id']==tasks[0]['id'])

    def open_owner_task(self,task_id):
        self.refresh()
        index=self.task_combo.findData(task_id)
        if index<0:raise RouteError('ANNOTATION_TASK_MISSING',ui('Импортированная маска отсутствует в проекте.'))
        self.task_combo.setCurrentIndex(index);self.open_task();self.tabs.setCurrentIndex(5)

    def start_real_training(self, options):
        from .real_training import create_run,launch_service
        from .real_training_storage import require_storage,launch_storage_guard
        project=self.require_project();workspace=project.directory
        python=self._python('cellpose');checkpoint=self._checkpoint('cellpose')
        def launch(cancel,progress):
            progress(0,0,ui('Фиксация реальных TRAIN и запуск полного Cellpose-SAM'))
            require_storage(workspace,checkpoint)
            directory=create_run(workspace,options['input_path'],checkpoint,
                                 seed=options['seed'],threads=options['threads'])
            service=launch_service(directory,python)
            launch_storage_guard(directory)
            return dict(id=directory.name,path=str(directory.relative_to(workspace)),service=service)
        def accept(value):
            project.put('real_training_run',value['id'],value)
            panel=self.finetune_page.real;panel.refresh_runs()
            panel.runs.setCurrentIndex(panel.runs.findData(value['path']))
            self.finetune_page.content.setCurrentWidget(panel)
            self.status.setText(ui('Запущен сервис реального обучения: оба TRAIN, 50 эпох, три канала последовательно.'))
        self._launch('REAL_TRAINING_START',options,launch,accept)

    def resume_real_training(self,relative):
        from .real_training import resume_service
        from .real_training_storage import require_storage,launch_storage_guard
        from .datasets import inside
        project=self.require_project();directory=inside(project.directory,relative)
        if directory.parent!=project.directory/'training/real_fixed_runs':
            raise RouteError('REAL_TRAIN_SCOPE',ui('Нужен запуск реального обучения этого проекта.'))
        require_storage(project.directory,self._checkpoint('cellpose'),directory)
        resume_service(directory,self._python('cellpose'))
        launch_storage_guard(directory)
        self.finetune_page.real.refresh()
        self.status.setText(ui('Продолжение реального обучения от последнего полного checkpoint.'))

    def run_normalization_pilot(self):
        from .training_plan import normalization_request, normalization_pilot
        project = self.require_project(); request = normalization_request(project,self.finetune_page.use_context.isChecked()); directory = project.directory
        def accept(result):
            project.put("normalization_pilot", result["id"], result)
            self.finetune_page.accept_pilot(result)
        self._launch("O06_TRAIN_PILOT", {"sample": request["sample_freeze_id"]},
                     lambda cancel, progress: normalization_pilot(request, directory, cancel, progress), accept)

    def prepare_training_context(self):
        from .training_context import context_request
        from .process import execute_worker
        project = self.require_project(); python = self._python('reader'); directory = project.directory
        request = dict(context_request(project,self._backends_directory()),
                       operation='prepare_training_contexts',workspace=str(directory))
        def accept(result):
            records=[('training_context',row['id'],row) for row in result['contexts']]
            records.append(('training_context_selection',result['sample_freeze_id'],
                            {'sample_freeze_id':result['sample_freeze_id'],'context_ids':[r['id'] for r in result['contexts']],
                             'scope':'IMAGE_ONLY_O06_PILOT','GT_rebound':False}))
            project.put_many(records)
            self.finetune_page.accept_context(result)
        self._launch('TRAIN_W_CONTEXT',{'sample':request['sample_freeze_id']},
                     lambda cancel,progress:execute_worker(python,request,directory,cancel,progress),accept)

    def probe_training_resources(self):
        from .process import execute_worker
        project = self.require_project(); python = self._python("cellpose"); directory = project.directory
        request = {"operation": "probe_training_backend", "checkpoint": self._checkpoint("cellpose")}
        def accept(result):
            project.put("training_capability", identity(result), result)
            self.finetune_page.accept_probe(result)
        self._launch("TRAINING_BACKEND_PROBE", {"model_sha256": MODEL_SHA256},
                     lambda cancel, progress: execute_worker(python, request, directory, cancel, progress), accept)

    def start_phantom_training(self, options):
        from .training_runtime import create_engineering_run
        project = self.require_project(); directory = create_engineering_run(project.directory, **options)
        project.put("training_run", directory.name, {"id": directory.name, "path": str(directory.relative_to(project.directory)),
                    "created_at": __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat(),
                    "state": "PENDING", "engineering_only": True, "scientific_model_C": False})
        self.finetune_page.content.setCurrentIndex(2)
        self._launch_phantom(directory)

    def resume_phantom_training(self, relative):
        from .datasets import inside
        from .training_runtime import control_run, assert_run_idle
        directory = inside(self.require_project().directory, relative)
        assert_run_idle(directory)
        control_run(directory, "RUN")
        self._launch_phantom(directory)

    def _launch_phantom(self, directory):
        from .process import execute_worker
        if self.worker is not None:
            raise RouteError("JOB_ALREADY_RUNNING", ui("Дождитесь текущего расчёта."))
        project = self.require_project(); python = self._python("cellpose"); workspace = project.directory
        request = {"operation": "engineering_training", "run_directory": str(directory)}
        self._training_control_directory = directory
        self.finetune_page.active_run = str(directory.relative_to(workspace))
        self.finetune_page.refresh_runs()
        index=self.finetune_page.runs.findData(self.finetune_page.active_run)
        if index>=0:self.finetune_page.runs.setCurrentIndex(index)
        self.finetune_page.saved.setText(ui('Текущий технический запуск: ')+directory.name+ui(' · не модель C.'))
        def accept(result):
            previous = project.get("training_run", directory.name)
            project.put("training_run", directory.name, dict(previous, state=result["state"], result=result))
            self.finetune_page.accept_run(result)
        self._launch("ENGINEERING_TRAINING", {"run_id": directory.name},
                     lambda cancel, progress: execute_worker(python, request, workspace, cancel, progress), accept,
                     training_controls=True)

    def training_control(self, value):
        from .training_runtime import control_run
        from .datasets import inside
        directory = inside(self.require_project().directory, value["path"])
        if directory != self._training_control_directory:
            raise RouteError("TRAIN_RUN_OWNED", ui("Управление относится к текущему собственному запуску."))
        control_run(directory, value["intent"])
        self.status.setText(ui("Запрошено ") + value["intent"] + ui(": checkpoint после текущего optimizer update."))

    def start_synthetic_route(self, options):
        from .synthetic_route import create_route
        from .project import now
        project=self.require_project();options=dict(options);full=options.pop('model_mode','miniature')=='full_cellpose'
        if full:
            from .full_route import create_full_route
            directory=create_full_route(project.directory,self._checkpoint('cellpose'),**options)
        else:directory=create_route(project.directory,**options)
        project.put('full_cellpose_route' if full else 'synthetic_route',directory.name,{'id':directory.name,'path':str(directory.relative_to(project.directory)),
                    'created_at':now(),'scope':'FULL_CELLPOSE_SYNTHETIC_ONLY' if full else 'SYNTHETIC_ENGINEERING_ONLY',
                    'model_kind':'FULL_CPSAM_V2' if full else 'MINIATURE_CONV1X1_NOT_CELLPOSE','state':'PENDING','scientific_model_C':False})
        self._launch_synthetic_route(directory)

    def resume_synthetic_route(self, relative):
        from .datasets import inside
        from .training_runtime import assert_run_idle, control_run
        directory=inside(self.require_project().directory,relative)
        assert_run_idle(directory);control_run(directory,'RUN');self._launch_synthetic_route(directory)

    def _launch_synthetic_route(self, directory):
        from .process import execute_worker
        project=self.require_project();workspace=project.directory;python=self._python('cellpose')
        self._training_control_directory=directory
        panel=self.finetune_page.synthetic;panel.active_run=str(directory.relative_to(workspace))
        panel.refresh_runs();panel.views.setCurrentIndex(0);self.finetune_page.content.setCurrentWidget(panel)
        self.finetune_page.saved.setText(ui('Сквозной синтетический 3D-запуск: ')+directory.name)
        full=__import__('json').loads((directory/'plan.json').read_text()).get('model_kind')=='FULL_CPSAM_V2'
        kind='full_cellpose_route' if full else 'synthetic_route'
        request={'operation':'full_cellpose_route' if full else 'synthetic_3d_route','run_directory':str(directory)}
        def accept(result):
            old=project.get(kind,directory.name)
            project.put(kind,directory.name,dict(old,state=result['state'],result=result))
            panel.accept_run(result)
            self.finetune_page.saved.setText(ui('Синтетический 3D · ')+result['state']+' · '+str(directory.relative_to(workspace)))
        self._launch('FULL_CELLPOSE_ROUTE' if full else 'SYNTHETIC_3D_ROUTE',{'run_id':directory.name},
                     lambda cancel,progress:execute_worker(python,request,workspace,cancel,progress,timeout=7500 if full else 3600),accept,
                     training_controls=True)

    def save_training_report(self, target):
        from .training_plan import training_report
        self.finetune_page.accept_report(training_report(self.require_project(), target))

    def freeze_application(self, options):
        from .application import create_application
        project=self.require_project()
        if self.worker is not None:
            raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь текущей операции.'))
        directory=create_application(project,**options)
        page=self.application_page;page.refresh_runs()
        page.runs.setCurrentIndex(page.runs.findData(str(directory.relative_to(project.directory))))
        page.views.setCurrentIndex(0);self.page_changed()
        self.status.setText(ui('Состав применения зафиксирован. Запуск — кнопкой «Выполнить готовые единицы».'))

    def launch_application(self, relative):
        from .application import read,validate_plan
        from .application_run import assert_idle
        from .datasets import inside
        from .process import execute_worker
        project=self.require_project();directory=inside(project.directory,relative)
        if self.worker is not None:raise RouteError('JOB_ALREADY_RUNNING',ui('Уже выполняется операция.'))
        assert_idle(directory);plan=read(directory/'plan.json');validate_plan(plan)
        if plan['project_id']!=project.meta('id'):
            raise RouteError('APPLICATION_PROJECT_MISMATCH',ui('Этот план относится к другому проекту.'))
        old=project.get('project_application',directory.name)
        project.put('project_application',directory.name,dict(old,state='RUNNING'))
        self._application_directory=directory;page=self.application_page
        page.active_run=str(directory.relative_to(project.directory));page.refresh_runs()
        python=self._python('cellpose');workspace=project.directory
        request={'operation':'project_application','run_directory':str(directory)}
        def accept(result):
            project.put('project_application',directory.name,dict(old,state=result['state'],result=result))
            page.accept_run(result)
        self._launch('PROJECT_APPLICATION',{'run_id':directory.name,'plan_id':plan['plan_id']},
                     lambda cancel,progress:execute_worker(python,request,workspace,cancel,progress,timeout=7500),
                     accept,application_controls=True)

    def freeze_measurements(self, options):
        from .measurements import create_measurement
        project=self.require_project()
        if self.worker is not None: raise RouteError('JOB_ALREADY_RUNNING',ui('Дождитесь текущей операции.'))
        root=create_measurement(project,**options)
        self.measurement_page.set_project(project)
        self.analysis_page.set_project(project)
        self.measurement_page.runs.setCurrentIndex(self.measurement_page.runs.findData(str(root.relative_to(project.directory))))
        self.status.setText(ui('Версия измерений зафиксирована; запуск отдельной кнопкой.'))

    def launch_measurements(self, relative):
        from .measurements import validate_measurement_plan
        from .application import read
        from .datasets import inside
        from .process import execute_worker
        project=self.require_project();root=inside(project.directory,relative)
        if root.parent!=project.directory/'measurement_runs':raise RouteError('MEASUREMENT_SCOPE',ui('Нужна версия измерений этого проекта.'))
        plan=read(root/'plan.json');validate_measurement_plan(plan)
        if plan['project_id']!=project.meta('id'):raise RouteError('MEASUREMENT_PROJECT_CHANGED',ui('История другой копии доступна только для чтения.'))
        from .measurements import assert_measurement_idle
        assert_measurement_idle(root);self._measurement_directory=root
        old=project.get('measurement_run',root.name)
        def accept(result):
            project.put('measurement_run',root.name,dict(old,state=result['state'],result=result))
            self.measurement_page.set_project(project)
            self.analysis_page.set_project(project)
            self.status.setText(ui('Измерения {0}: {1}/{2}; научная квалификация отдельно.', (result['state']), (result['counts']['DONE']), (result['counts']['expected'])))
        request={'operation':'observed_measurements','run_directory':str(root)}
        self._launch('MEASUREMENT_RUN',{'run_id':root.name},
                     lambda cancel,progress:execute_worker(sys.executable,request,project.directory,cancel,progress,timeout=600),accept)

    def create_project_report(self,options):
        from .process import execute_worker
        project=self.require_project()
        request=dict(options,operation='project_report',project_directory=str(project.directory))
        def accept(result):
            project.put('project_report',result['id'],result)
            self.report_page.set_project(project)
            self.report_page.releases.setCurrentIndex(self.report_page.releases.findData(str(project.directory/result['path'])))
            self.status.setText(ui('Новая версия отчёта сохранена; первичный C и научная квалификация отдельно.'))
        self._launch('PROJECT_REPORT',options,lambda cancel,progress:execute_worker(sys.executable,request,project.directory,cancel,progress,timeout=240),accept)

    def export_project_report(self,options):
        from .process import execute_worker
        project=self.require_project();request=dict(options,operation='project_report_export')
        def accept(result):
            project.put('report_export',result['sha256'],result)
            self.status.setText(ui('ZIP сохранён: ')+result['path'])
        self._launch('PROJECT_REPORT_EXPORT',options,lambda cancel,progress:execute_worker(sys.executable,request,project.directory,cancel,progress,timeout=120),accept)

    def application_control(self,value):
        from .application import control_application
        from .application_run import assert_idle
        from .datasets import inside
        directory=inside(self.require_project().directory,value['path'])
        if self.worker is not None and directory!=self._application_directory:
            raise RouteError('APPLICATION_ALREADY_RUNNING',ui('Управление относится только к текущему собственному запуску.'))
        if self.worker is None:assert_idle(directory)
        control_application(directory,value['intent'])
        if value['intent']=='RUN' or self.worker is None:
            self.launch_application(value['path'])
        else:
            self.status.setText(ui('Запрошено ')+value['intent']+ui(': текущий целый стек будет сохранён перед остановкой.'))
            self.application_page.refresh(force=True)

    def settings_dialog(self):
        if self.worker is not None:
            self.status.setText(ui("Дождитесь завершения или остановки текущего расчёта"))
            return
        if self.project is None:
            self.status.set_message(lambda: self.tr("Настройки сохраняются внутри открытого проекта"))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.tr("Научные зависимости и отдельные рабочие процессы"))
        form = QFormLayout(dialog)
        fields = {}
        values = [("reader_python", "Python · CZI reader", self._python("reader")),
                  ("cellpose_python", "Python · Cellpose 4.2.1.1", self._python("cellpose")),
                  ("microsam_python", "Python · microSAM 1.8.14", self._python("microsam")),
                  ("cellpose_checkpoint", self.tr("Фактические веса cpsam_v2"), self._checkpoint("cellpose")),
                  ("microsam_checkpoint", self.tr("Фактические веса vit_b_lm"), self._checkpoint("microsam")),
                  ("author_backends", self.tr("Папка закреплённых авторских ядер"), self._backends_directory())]
        for key, title, default in values:
            edit = QLineEdit(self.project.setting(key, default))
            fields[key] = edit
            form.addRow(title, edit)
        note = QLabel(self.tr("Веса не скачиваются автоматически. Каждый фактический файл и backend проверяются по хэшам. Ручные инструменты разметки доступны независимо от помощника."))
        note.setWordWrap(True)
        form.addRow(note)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        form.addRow(box)
        fit_available(dialog, 800, 400)
        if dialog.exec() == QDialog.Accepted:
            checkpoint = fields["microsam_checkpoint"].text().strip()
            if checkpoint:
                self.project.set_setting("microsam_checkpoint_sha256", file_hash(Path(checkpoint).expanduser()))
            for key, edit in fields.items():
                self.project.set_setting(key, edit.text().strip())
            self.render_annotation()

    def refresh(self):
        active = self.project is not None and self.worker is None
        for b in self.action_buttons:
            b.setEnabled(active)
        if self.project is None:
            return
        if self.training_page.project is not self.project:
            self.training_page.set_project(self.project)
        if self.finetune_page.project is not self.project:
            self.finetune_page.set_project(self.project)
        if self.application_page.project is not self.project:
            self.application_page.set_project(self.project)
        self.project_label.set_message(lambda title, n: self.tr("{title} · один образец · n={n}").format(title=title, n=n),
                                       self.project.meta("title"), self.project.meta("biological_n"))
        verification = self.project.meta("validation_scope") == "ENGINEERING_GUI_TEST"
        self.freeze_button.setText(ui("Сохранить тестовую версию · не GT") if verification else ui("Зафиксировать версию GT"))
        if verification:
            self.project_label.set_message(lambda: self.tr("ПРОВЕРКА GUI · отдельная копия · не научная GT · n=1"))
        if self.project.setting("data_kind") == "SYNTHETIC_DEMONSTRATION":
            self.project_label.set_message(lambda: self.tr("ДЕМОНСТРАЦИЯ · искусственные данные · научные выводы недопустимы"))
        scenes = self.project.list("scene")
        scene_names = {s["id"]: s["file_name"] + " · " + s["name"] for s in scenes}
        self.sources.blockSignals(True)
        self.sources.setRowCount(len(scenes))
        for i, scene in enumerate(scenes):
            sx, sy, sz = scene["spacing_xyz_um"]
            states = {"METADATA_READY": ui("Метаданные проверены"), "METADATA_REQUIRES_ATTENTION": ui("Нужно уточнение"),
                      "IMPORTED_MEASUREMENTS_ONLY": ui("Сохранённые измерения"), "PRELIMINARY_ANNOTATION_INPUT": ui("Предварительная разметка"),
                      "SYNTHETIC_DEMONSTRATION": ui("Искусственные данные"), "OWNER_CORRECTED_ANNOTATION_INPUT":ui("Исправленная разметка Mac")}
            values = [scene["name"], scene["file_name"], len(scene["source_z"]), len(scene["channel_map"]),
                      join_text(' / ', ("?" if v is None else f"{v:.6g}" for v in [sx, sy])), "?" if sz is None else f"{sz:g}", states.get(scene["state"],scene["state"])]
            for j, value in enumerate(values):
                item = QTableWidgetItem(text_value(value))
                if j == 0:
                    item.setData(Qt.UserRole, scene["id"])
                self.sources.setItem(i, j, item)
            if scene["id"] == self.scene_id:
                self.sources.selectRow(i)
        self.sources.blockSignals(False)
        self.filter_sources()
        self.refresh_rating()
        from .sampling_preliminary import CHECK_PREVIEW
        preview = self.project.get(CHECK_PREVIEW, "current")
        self.close_check_preview.setVisible(preview is not None)
        sample = preview or self.project.get("sample", "current")
        if sample and sample.get("imported_owner_selection"):
            from .real_data_adoption import sample_for_display
            sample=sample_for_display(self.project,sample)
        from .datasets import sample_core, sample_source_digest
        selected = sample.get("selected", []) if sample else []
        incomplete = any(sample_source_digest(row) is None or sample_core(row) is None for row in selected)
        self.sample_table.setRowCount(len(selected))
        for i, row in enumerate(selected):
            core = sample_core(row)
            values = [row.get("slot",i+1), row["role"], scene_names.get(row["scene_key"],row["scene_key"][:16]),
                      f"{core[0]+1}–{core[-1]+1}" if core else "—", row.get("quantile_target","—"),
                      *(row.get("H",{}).get(t,"—") for t in TARGETS)]
            for j, value in enumerate(values):
                self.sample_table.setItem(i, j, QTableWidgetItem(f"{value:.5g}" if isinstance(value, float) else str(value)))
        if incomplete or (sample and sample.get("frozen") and not sample.get("freeze_id")):
            self.sample_info.setPlainText(ui("Неполные метаданные выборки. Проверьте SHA-256 исходных CZI, границы Z и редакцию выборки."))
        elif preview and sample.get("state") != "SELECTION_PLAN_READY":
            self.sample_info.setPlainText(ui('Нужно четыре новых CZI для CHECK. Доступно: {0}.\nДействующая выборка сохранена. Проверьте актуальность оценок пригодности и прежний состав.', (sample.get('source_groups', 0))))
        elif sample and sample.get("state") not in ("SELECTION_PLAN_READY","OWNER_IMPORTED_SELECTION"):
            self.sample_info.setPlainText(ui('Выборка не готова. Допустимых сцен: {0}.\nДля фиксации нужны допустимые оценки трёх каналов и шесть разных CZI.\n', (sample.get('candidate_count', 0)))
                + (ui("Финальный режим требует научно квалифицированных профилей. Предварительная партия их не заменяет.")
                   if sample.get("policy",{}).get("mode") == "FINAL" else
                   ui("Уточните доступность изображений, оценок и допуска выбранной предварительной партии.")))
        elif sample:
            self.sample_info.setPlainText(ui('Кандидатов: {0}. Выбрано: {1} из шести разных CZI.\nСостав: {2}.\nДва TRAIN_DEVELOPMENT и четыре CHECK_DEVELOPMENT; один биологический образец.\nПредварительная выборка и ручная разметка не означают независимой научной проверки.',
                    (sample.get('candidate_count', 0)), (len(selected)), (ui('зафиксирован') if sample.get('frozen') else ui('рассчитан, ожидает фиксации'))))
            from .sampling_preliminary import MODE
            if sample.get("check_replacement"):
                self.sample_info.appendPlainText(ui("Исходные два TRAIN сохранены. Четыре новых CHECK отобраны с учётом истории исходных CZI. "
                                                "Их задания начинаются с пустой маски."))
            if sample.get("policy", {}).get("archived_admission"):
                missing = sum(not self.project.get("window", r["scene_key"]) for r in selected)
                self.sample_info.appendPlainText(ui('Рейтинг из принятой партии. Требуется восстановить окна Z: {0}.', (missing)))
            if sample.get("policy", {}).get("mode") == MODE:
                self.sample_info.appendPlainText(ui("Использован текущий предварительный рейтинг этого проекта; "
                    "его научная квалификация не установлена.\nПосле фиксации загрузите RAW выбранных сцен, "
                    "подготовьте W/V и создайте задания разметки."))
            if sample.get("stale"):
                self.sample_info.setPlainText(ui("ВХОДЫ ИЗМЕНЕНЫ · нужен новый расчёт\n")+self.sample_info.source_document())
        else:
            self.sample_info.setPlainText(ui("Рассчитайте выборку после оценки пригодности трёх каналов."))
        self.refresh_tasks()
        self.refresh_details()
        self.render_annotation()
        self.page_changed()

    def refresh_details(self):
        self.preparation_runs.set_context(self.project,self.scene_id)
        if self.project is None or not self.scene_id:
            self.source_details.clear()
            self.window_table.setRowCount(0)
            self.window_info.setPlainText(ui("Выберите сцену с нативным CZI и рассчитайте общее окно трёх каналов."))
            self.preparation_info.setPlainText(ui("Выберите сцену для подготовки изображений."))
            self.window_warning.hide()
            self.prepared_viewer.clear()
            self._preview_key = None
            for label in self.scene_contexts:
                label.setText(ui("Выберите сцену в разделе CZI и метаданные"))
            return
        scene = self.project.get("scene", self.scene_id)
        if scene is None:
            return
        for label in self.scene_contexts:
            label.setText(ui('Выбранная сцена: {0} · {1} · приобретённых Z: {2}', (scene['file_name']), (scene['name']), (len(scene['source_z']))))
        mapping = join_text(', ', (ui('{0}: C{1}', (TARGET_NAMES[t]), (ci)) for t,ci in scene["channel_map"].items()))
        issues = [e["code"] for e in scene["errors"]]
        self.source_details.setPlainText(ui('{0} · {1}\nНативный кадр: {2} × {3}. Приобретённых Z: {4}.\nКаналы: {5}.\n',
                    (scene['file_name']), (scene['name']), (scene['shape_yx'][1]), (scene['shape_yx'][0]), (len(scene['source_z'])), (mapping or 'соответствие не установлено'))
            + (ui("Для повторного расчёта добавьте исходный CZI. Сохранённые измерения доступны.\n") if 'NATIVE_SOURCE_NOT_IMPORTED' in issues else "")
            + (ui("Требуют уточнения: ") + join_text(', ', (issues)) if issues and issues != ['NATIVE_SOURCE_NOT_IMPORTED'] else ""))
        window = self.project.get("window", self.scene_id)
        rows = window.get("windows", []) if window else []
        self.window_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = [join_text('–', (map(str, row["layers_1based"]))), *(row["H_raw"][t] for t in TARGETS)]
            for j, value in enumerate(values):
                item = QTableWidgetItem(f"{value:.5g}" if isinstance(value, float) else str(value))
                if row["source_z"] == window["source_z"]:
                    item.setBackground(QColor("#dcf1e5"))
                    item.setToolTip(ui("Текущая raw-рекомендация · не изменение frozen W/V"))
                self.window_table.setItem(i, j, item)
        if window:
            self.window_info.setPlainText(ui('Выбраны исходные Z {0}–{1}. Между центрами крайних слоёв: {2:g} мкм.\nРавноценные окна AF488: {3}. Сдвиг в проверках чувствительности: до {4} слоёв.\nЭто предварительное окно для обзора; окончательная пригодность crop не установлена.',
                    (window['source_z'][0] + 1), (window['source_z'][-1] + 1), (window['center_span_um']), (len(window['primary_family'])), (window['max_shift_layers'])))
        else:
            self.window_info.setPlainText(ui("Выберите сцену с нативным CZI и рассчитайте общее окно трёх каналов."))
        prepared = self.project.get("prepared", self.scene_id)
        self.window_warning.hide()
        if prepared:
            manifest = prepared["manifest"]
            grid = manifest["geometry"]
            core = manifest.get("core_source_z", manifest["source_z"])
            if window and core != window["source_z"]:
                self.window_info.appendPlainText(ui('Закреплённое окно текущих W/V: Z {0}–{1}; raw-рекомендация отличается. Для задания разметки окна W/V и выборки должны совпадать.', (core[0] + 1), (core[-1] + 1)))
                self.window_warning.setText(ui('ДВА РАЗНЫХ ОКНА · raw рекомендует Z {0}–{1}, сохранённые W/V используют Z {2}–{3}. Существующая разметка сохраняет свою версию. Новые задания требуют совпадения W/V с frozen выборкой.',
                    (window['source_z'][0] + 1), (window['source_z'][-1] + 1), (core[0] + 1), (core[-1] + 1)))
                self.window_warning.show()
            method = manifest.get("method", ui("Импорт принятой предварительной партии · полная P05 lineage не установлена"))
            self.preparation_info.setPlainText(ui('Происхождение: {0}.\nСохранено: {1} приобретённых Z, три канала, 512 × 512.\nОкно для заданий: исходные Z {2}–{3}.\nПоле обзора: {4:.4g} × {5:.4g} мкм. Шаг Y/X: {6:.5g} / {7:.5g} мкм.\nРабочие интенсивности W и изображение просмотра V сохранены раздельно.\nНаучная квалификация обработки этой операцией не устанавливается.',
                    (method), (len(manifest['source_z'])), (core[0] + 1), (core[-1] + 1), (grid['fov_yx_um'][1]), (grid['fov_yx_um'][0]), (grid['target_spacing_yx_um'][0]), (grid['target_spacing_yx_um'][1])))
            if prepared.get("stale"):
                self.preparation_info.setPlainText(ui("ВХОДЫ ИЗМЕНЕНЫ · нужна новая подготовка\n")+self.preparation_info.source_document())
            if prepared.get('working_effect')=='PRESENTATION_ONLY':
                self.preparation_info.appendPlainText(ui('Изменено только отображение V. Рабочие W, frozen GT и TRAIN-сечения сохранены с прежним контекстом отображения.'))
            elif prepared.get('working_effect')=='WORKING_CHANGED':
                names=join_text(', ', (TARGET_NAMES.get(t,t) for t in prepared.get('affected_targets',[])))
                self.preparation_info.appendPlainText(ui('Изменились рабочие W · ')+names+ui('. Затронутые задания требуют новой версии; прежняя GT сохранена в истории.'))
            if prepared.get('OME_path'):
                self.preparation_info.appendPlainText(ui('Версия подготовки · нативные стадии и проверенный OME: ')+str((self.project.directory/prepared['publication_path']).parent))
            exports = [r for r in self.project.list("prepared_export") if r.get("scene_key") == self.scene_id
                       and r.get("artifact_sha256") == prepared["artifact"]["sha256"]]
            if exports:
                self.preparation_info.appendPlainText(ui("OME-экспорт проверен и сохранён: ") + str(self.project.directory/exports[-1]["path"]))
        else:
            self.preparation_info.setPlainText(ui("Рассчитайте Z-окно и подготовьте изображения либо импортируйте закреплённые W/V."))
        self.refresh_rating()
        if self.tabs.currentIndex() == 3:
            self.guard(self.refresh_prepared_view)

    def showEvent(self,event):
        super().showEvent(event)
        if hasattr(self,'annotation_commands'):self.annotation_commands.attach()

    def closeEvent(self, event):
        preview=getattr(self,"_preview_task",None)
        if preview is not None:
            event.ignore();preview.finished.connect(self.close);return
        if not self.analysis_page.shutdown_ready() or not self.analysis_report_panel.shutdown_ready():
            QTimer.singleShot(200,self.close);event.ignore();return
        # The experiment manager belongs to the application, not this workspace.
        if not self.finetune_page.xy.shutdown_ready():
            QTimer.singleShot(200,self.close);event.ignore();return
        if self._dependency_dialog is not None:
            if self._dependency_busy:
                self._closing=True;self._dependency_dialog.close();event.ignore();return
            self._dependency_dialog.close()
        if self.generalization_page.busy:
            self._closing = True
            for dialog in self.generalization_page.dialogs:
                if getattr(dialog, 'busy', False):
                    if hasattr(dialog, 'request_close'): dialog.request_close()
                    elif hasattr(dialog, 'control'): dialog.control('PAUSE')
            self.status.setText(ui('Ожидаем безопасной точки и сохранения исследовательского состояния…'))
            event.ignore()
            return
        if self.worker is not None:
            self._closing = True
            self.cancel_work()
            event.ignore()
            return
        for dialog in getattr(self,'remote_dialogs',[]):
            dialog.close()
        if any(t.isRunning() for t in self.findChildren(QThread)):
            self._closing=True;QTimer.singleShot(200,self.close);event.ignore();return
        if self.project:
            try:
                if not self.workspace_router.confirm_leave(self):event.ignore();return
            except Exception as error:self.show_error(error);event.ignore();return
        # This workspace may remain alive while another project is open.
        # No page may poll a closed database or retain scientific arrays.
        for timer in self.findChildren(QTimer):timer.stop()
        self.preparation_runs.timer.stop()
        self.training_page.set_project(None);self.finetune_page.set_project(None)
        self.application_page.timer.stop()
        self.application_page.set_project(None)
        self.measurement_page.set_project(None)
        self.analysis_page.set_project(None)
        self.report_page.set_project(None)
        self.preparation_runs.set_context(None,None)
        if self.editor:
            self.editor.save()
        if self.project:
            self.project.close()
            self.project = None
        self.annotation_commands.detach()
        self.canvas.clear_plane();self.prepared_viewer.clear();self.editor=None;self.image_arrays=None
        self.workspace_router.unregister(self)
        event.accept()
