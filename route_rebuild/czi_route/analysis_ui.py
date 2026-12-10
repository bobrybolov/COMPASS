"""Step10 Analysis: explicit sources/cohorts, eight views and safe local workers."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
import json,time,uuid
from pathlib import Path
from PySide6.QtCore import Qt,QThread,Signal,QTimer,QStandardPaths
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QScrollArea
from .qt_text import text_value, QWidget, QLabel, QPushButton, QComboBox, QLineEdit, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QPlainTextEdit, QFileDialog, QInputDialog, QListWidget, QDialog, QCheckBox, QGroupBox
from .analysis_contracts import *
from . import analysis as A
from .analysis_sources import resolve_segmentation,readonly_project,locate_native_files
from .analysis_query import query_analysis,export_view,VIEWS
from .analysis_cohorts import read_cohort
from .analysis_scene_review import read_review_state
from .analysis_profiles_ui import CohortDialog,AnalysisProfilesDialog
from .adaptive_ui import Task
from .route_layout import compact_combo,guard_form_wheels

VIEW_NAMES=[ui('Обзор'),ui('Сцены и QC'),ui('Объекты и границы'),ui('Количество и ткань'),ui('Форма и флуоресценция'),ui('Кластеры'),ui('Влияние обработки'),ui('Оценка для 40 мкм')]
NAMES={'488_soma':'AF488 · TH','647_soma':'AF647 · NeuN','DAPI_nucleus':ui('DAPI · все ядра')}
REASONS={'NO_COMPLETE_GUARD_REFERENCE':ui('Нет зарегистрированного эталона размеров'),'NATIVE_RAW_NOT_AVAILABLE':ui('Нет исходного native raw'),'TISSUE_SUPPORT_UNKNOWN':ui('Область ткани не подтверждена'),'BACKGROUND_UNSUPPORTED':ui('Недостаточно пригодной оболочки фона'),'QC_PROFILE_UNRESOLVED':ui('QC-профиль этого маршрута не определён'),'EXPECTED_NOT_RECEIVED':ui('Маска ещё не получена'),'UNSUPPORTED_REPRESENTATIVENESS':ui('Нет обоснованной модели переноса на40 мкм'),'COMMON_SCENES_DOMAIN_OR_CHANNEL_MISSING':ui('Нет общей области, совпадающих сцен или одного канала')}
REASONS.update(RAM_BUDGET=ui('Достигнут заявленный предел RAM'),SWAP_BUDGET=ui('Достигнут заявленный предел swap'),DISK_BUDGET=ui('Достигнут заявленный предел диска'),WALL_TIME_LIMIT=ui('Истёк лимит времени'),CURRENT_PROCESS_RAM=ui('Процесс уже использует RAM сверх выбранного предела'),CURRENT_PROCESS_SWAP=ui('Процесс уже использует swap сверх выбранного предела'),ANALYSIS_CLUSTER_RAM=ui('Совместная RAM приложения и worker превысила предел'),ANALYSIS_CLUSTER_SWAP=ui('Совместный swap приложения и worker превысил предел'))
REASONS.update(NEED_50_COMPLETE_OBJECTS_AND_3_SCENES=ui('Нужны не менее 50 допущенных полных объектов из трёх сцен'),OBJECT_NOT_GUARDED=ui('Нет допуска guard'),OBJECT_CENSORED=ui('Объект затрагивает наблюдаемую границу'),COMMON_GUARD_OR_REQUIRED_CHANNEL_UNAVAILABLE=ui('Нет общей рамки guard или обязательного канала'),UPSTREAM_MASK_NOT_AVAILABLE=ui('Маска ещё не измерена'),OWNER_PAUSE=ui('Пауза пользователя'),OWNER_CANCEL=ui('Отменено пользователем'))

def explanation(reason):return REASONS.get(reason,reason or '')
def value(x):return '—' if x is None else format(x,'.7g') if type(x) is float else str(x)

class AnalysisTask(QThread):
    done=Signal(object);failed=Signal(object);progress=Signal(object)
    def __init__(self,root,parent):super().__init__(parent);self.root=Path(root)
    def run(self):
        try:self.done.emit(A.execute_analysis(self.root,progress=lambda **v:self.progress.emit(v)))
        except BaseException as error:self.failed.emit(error)

class SelectionTask(AnalysisTask):
    def __init__(self,workspace,root,parent,*,cohort=None):
        super().__init__(root,parent);self.workspace=workspace;self.cohort=cohort;self.created=cohort is None;self.requested=None
    def selection_progress(self,**value):
        if value.get('stage') in ('SELECTION_CREATED','SELECTION_COHORT'):
            self.root=Path(value['root']);self.created=True
            if self.requested:A.control(self.root,self.requested)
        self.progress.emit(value)
    def run(self):
        try:
            from .analysis_selection_worker import execute
            result=execute(self.workspace,self.root,self.cohort,self.selection_progress)
            self.done.emit(result)
        except BaseException as error:self.failed.emit(error)

class AnalysisPage(QWidget):
    failed=Signal(object);statusChanged=Signal(object);reportRequested=Signal(object);sourceProgress=Signal(object)
    def __init__(self,names=None,legacy=None,parent=None):
        super().__init__(parent);self.project=None;self.workspace=None;self.owned_workspace=False;self.native_source=None;self.native_files={};self.sources=[];self.profiles={};self.root=None;self.task=None;self.query_task=None;self.query=None;self.dialogs=[];self.closing=False;self.pending_query=False;self.legacy=legacy
        layout=QVBoxLayout(self);self.summary=QLabel(ui('Анализ полученных масок · один проект = один biological n. Серверные задания не запускаются.'));self.summary.setWordWrap(True);self.summary.setStyleSheet('background:#eaf0f9;padding:9px');layout.addWidget(self.summary);main_layout=layout;self.setup_group=QGroupBox(ui('Входы, профили и ограничения · развернуть / свернуть'));self.setup_group.setCheckable(True);self.setup_group.setChecked(True);group_layout=QVBoxLayout(self.setup_group);self.setup_content=QWidget();group_layout.addWidget(self.setup_content);main_layout.addWidget(self.setup_group);layout=QVBoxLayout(self.setup_content);self.setup_group.toggled.connect(self.setup_content.setVisible)
        row=QHBoxLayout();self.workspace_button=QPushButton(ui('Папка анализа…'));self.add=QPushButton(ui('Добавить результат…'));self.return_folder=QPushButton(ui('Полученный архив…'));self.return_folder.setToolTip(ui('Папка с RETURN_INDEX.json. Поддерживаются полный архив Analysis и прежние пакеты масок.'));self.current=QPushButton(ui('Результат шага9'));self.native=QPushButton(ui('Исходный проект · только чтение…'));self.snapshot=QPushButton(ui('Новый снимок полученных масок'));self.synthetic=QPushButton(ui('Синтетическая проверка'))
        for w in (self.workspace_button,self.add,self.return_folder,self.current):row.addWidget(w)
        layout.addLayout(row);row=QHBoxLayout();self.locate_raw=QPushButton(ui('Указать полученный CZI…'));self.remove_source=QPushButton(ui('Убрать выбранный источник'))
        for w in (self.native,self.locate_raw,self.snapshot,self.synthetic,self.remove_source):row.addWidget(w)
        layout.addLayout(row);self.native_registry=QPushButton(ui('Подключить RAW и manifests подготовки…'));layout.addWidget(self.native_registry);self.native_registry.clicked.connect(lambda:self.guard(self.choose_native_registry));self.source_label=QLabel(ui('Выберите P09/XY результат. Для серверного проекта используется отдельная локальная папка анализа.'));self.source_label.setWordWrap(True);layout.addWidget(self.source_label)
        self.source_list=QListWidget();self.source_list.setMaximumHeight(65);layout.addWidget(self.source_list)
        row=QHBoxLayout();self.profile=QPushButton(ui('Профили и 40 мкм…'));self.preflight=QPushButton(ui('Проверить готовность'));self.start=QPushButton(ui('Сохранить план и рассчитать доступное'));self.ram=QSpinBox();self.ram.setRange(512,16384);self.ram.setSingleStep(256);self.ram.setValue(2048);self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.disk=QSpinBox();self.disk.setRange(128,32768);self.disk.setValue(2048);self.export_budget=QSpinBox();self.export_budget.setRange(32,8192);self.export_budget.setValue(128);self.swap=QSpinBox();self.swap.setRange(0,16384);self.swap.setSingleStep(128);self.swap.setValue(0)
        for w in (self.profile,self.preflight,self.start):row.addWidget(w)
        layout.addLayout(row);row=QHBoxLayout()
        for w in (QLabel(ui('RAM, МиБ')),self.ram,QLabel(ui('Swap, МиБ')),self.swap,QLabel(ui('Диск, МиБ')),self.disk,QLabel(ui('Время, мин')),self.minutes,QLabel(ui('Отчёт, МиБ')),self.export_budget):row.addWidget(w)
        layout.addLayout(row);layout=main_layout;row=QHBoxLayout();self.runs=QComboBox();self.runs.setMinimumWidth(180);self.cohorts=QComboBox();self.new_cohort=QPushButton(ui('QC сцен AF488…'));self.compare=QPushButton(ui('Сравнить версии/выборки…'));self.derive=QPushButton(ui('Пересчитать для выборки'));self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'));self.report=QPushButton(ui('В отчёт проекта →'));self.rebuild_report=QPushButton(ui('Собрать отчёт из готовых чисел'))
        for w in (QLabel(ui('Версия')),self.runs,QLabel(ui('Выборка')),self.cohorts):row.addWidget(w,1 if w is self.runs or w is self.cohorts else 0)
        layout.addLayout(row);row=QHBoxLayout()
        for w in (self.compare,self.derive,self.pause,self.resume,self.cancel,self.rebuild_report,self.report):row.addWidget(w)
        layout.addLayout(row);review_row=QHBoxLayout();self.review_notice=QLabel();self.review_notice.setWordWrap(True)
        self.new_cohort.setToolTip(ui('Технический QC AF488 · прежний маршрут подтверждения состава.'))
        self.anatomical_qc=QPushButton(ui('Анатомический QC сцен…'));self.anatomical_qc.setObjectName('open-anatomical-scene-qc')
        self.anatomical_qc.clicked.connect(lambda:self.guard(self.open_anatomical_qc))
        review_row.addWidget(self.new_cohort);review_row.addWidget(self.anatomical_qc);review_row.addWidget(self.review_notice,1)
        self.dataset=QPushButton(ui('Сводка датасета…'));self.dataset.setObjectName('open-dataset-summary')
        self.dataset.clicked.connect(lambda:self.guard(self.open_dataset));review_row.addWidget(self.dataset)
        inputs=QPushButton(ui('Исходные снимки и измерения…'))
        inputs.setObjectName('open-analysis-input-passport')
        inputs.clicked.connect(lambda:self.guard(self.open_input_passports))
        review_row.addWidget(inputs)
        summary=QPushButton(ui('Сводка по пяти опорам…'))
        summary.setObjectName('open-animal-field-summary')
        summary.clicked.connect(lambda:self.guard(lambda:self.open_input_passports(summary=True)))
        review_row.addWidget(summary)
        layout.addLayout(review_row)
        self.progress=QLabel();self.progress.setWordWrap(True);layout.addWidget(self.progress);self.error=QLabel();self.error.setStyleSheet('color:#8f2b20');self.error.setWordWrap(True);layout.addWidget(self.error)
        row=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText(ui('Фильтр отображения · не меняет сохранённую выборку'));self.target=QComboBox();self.target.addItem(ui('Все каналы'),None)
        for target,title in NAMES.items():self.target.addItem(title,target)
        self.page=QSpinBox();self.page.setRange(1,1000000);self.page.setValue(1);self.refresh_button=QPushButton(ui('Обновить'));self.plot=QPushButton(ui('График показанных строк'));self.export_view=QPushButton(ui('Экспорт текущего вида'));self.inspect=QPushButton(ui('Открыть сцену / объект'));self.blind=QCheckBox(ui('Скрыть сведения о группе'))
        for w in (self.search,self.target,QLabel(ui('Страница')),self.page,self.refresh_button):row.addWidget(w,1 if w is self.search else 0)
        layout.addLayout(row);row=QHBoxLayout()
        for w in (self.plot,self.export_view,self.inspect,self.blind):row.addWidget(w)
        layout.addLayout(row);self.tabs=QTabWidget();self.tables=[]
        for name in VIEW_NAMES:
            table=QTableWidget();table.setEditTriggers(QTableWidget.NoEditTriggers);table.setSelectionBehavior(QTableWidget.SelectRows);table.setSelectionMode(QTableWidget.SingleSelection);table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);table.horizontalHeader().setStretchLastSection(True);table.cellDoubleClicked.connect(lambda *_:self.inspect_selected());self.tabs.addTab(table,name);self.tables.append(table)
        if legacy is not None:
            old_scroll=QScrollArea();old_scroll.setWidgetResizable(True);old_scroll.setWidget(legacy);self.tabs.addTab(old_scroll,ui('Прежний P10 · совместимость'))
        self.primary_variant=QComboBox();self.primary_variant.setToolTip(ui('Основной поканальный результат выбранного варианта. Полные определения — в таблице ниже.'));self.primary_table=QTableWidget();self.primary_table.setEditTriggers(QTableWidget.NoEditTriggers);self.primary_table.setMaximumHeight(145);self.primary_table.horizontalHeader().setStretchLastSection(True);self.tabs.removeTab(0);self.overview=QWidget();overview_layout=QVBoxLayout(self.overview);overview_layout.setContentsMargins(0,0,0,0);overview_layout.addWidget(self.primary_variant);overview_layout.addWidget(self.primary_table);overview_layout.addWidget(self.tables[0],1);self.tabs.insertTab(0,self.overview,ui('Обзор'));self.tables[0].show();self.tabs.setCurrentIndex(0);self.primary_variant.hide();self.primary_table.hide();self.primary_variant.currentIndexChanged.connect(self.render_primary);layout.addWidget(self.tabs,1);self.coverage=QLabel();self.coverage.setWordWrap(True);layout.addWidget(self.coverage);self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(78);self.detail.setMinimumHeight(45);layout.addWidget(self.detail)
        for table in self.tables:table.currentCellChanged.connect(self.show_detail)
        for b,fn in [(self.locate_raw,self.locate_CZI),(self.remove_source,self.remove_selected_source),(self.workspace_button,self.choose_workspace),(self.add,self.choose_source),(self.current,self.current_application),(self.native,self.choose_native),(self.snapshot,self.refresh_sources),(self.synthetic,self.create_synthetic),(self.profile,self.profile_dialog),(self.preflight,self.check_ready),(self.start,self.start_from_gui),(self.compare,self.compare_versions),(self.new_cohort,self.cohort_dialog),(self.derive,self.recalculate_cohort),(self.pause,lambda:self.request_control('PAUSE')),(self.resume,self.resume_analysis),(self.cancel,lambda:self.request_control('CANCEL')),(self.rebuild_report,self.create_report_only),(self.report,self.open_report),(self.refresh_button,self.refresh_query),(self.plot,self.show_plot),(self.export_view,self.save_view),(self.inspect,self.inspect_selected)]:b.clicked.connect(lambda checked=False,fn=fn:self.guard(fn))
        self.return_folder.clicked.connect(lambda:self.guard(self.choose_return_folder));self.sourceProgress.connect(self.show_source_progress)
        self.history=QPushButton(ui('Подключить сохранённый рейтинг…'));self.setup_content.layout().addWidget(self.history);self.history.clicked.connect(lambda:self.guard(self.choose_history))
        self.restore=QPushButton(ui('Исправить / дополнить основания этой версии'));self.setup_content.layout().addWidget(self.restore);self.restore.clicked.connect(lambda:self.guard(self.restore_inputs))
        self.xy_qc=QPushButton(ui('P16 · профили и диагностика по каналам…'));main_layout.insertWidget(3,self.xy_qc);self.xy_qc.clicked.connect(lambda:self.guard(self.open_xy_qc))
        self.local_spatial=QPushButton(ui('Локальный пространственный анализ · плотность, соседство и модели…'));main_layout.insertWidget(4,self.local_spatial);self.local_spatial.clicked.connect(lambda:self.guard(self.open_local_spatial))
        self.runs.currentIndexChanged.connect(self.choose_run);self.cohorts.currentIndexChanged.connect(self.refresh_query);self.tabs.currentChanged.connect(self.reset_page);self.target.currentIndexChanged.connect(self.reset_page);self.search.textChanged.connect(self.schedule_query);self.page.valueChanged.connect(self.refresh_query);self.blind.toggled.connect(self.refresh_query)
        for box in (self.runs,self.cohorts,self.primary_variant):compact_combo(box,16)
        self.search.setClearButtonEnabled(True);self.debounce=QTimer(self);self.debounce.setSingleShot(True);self.debounce.timeout.connect(self.reset_page);self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(1000);self.update_buttons()
        guard_form_wheels(self)
    def busy(self):return bool(self.task and self.task.isRunning() or getattr(self,'preparing_plan',False))
    def open_dataset(self):
        from .analysis_dataset_ui import DatasetDialog
        current=next((d for d in self.dialogs if isinstance(d,DatasetDialog)
                      and d.isVisible() and d.source==self.root),None)
        if current:
            current.raise_();return current
        dialog=DatasetDialog(self);self.dialogs.append(dialog);dialog.show();return dialog

    def open_input_passports(self,*,summary=False):
        from .analysis_input_ui import InputDialog
        dialog=next((d for d in self.dialogs if isinstance(d,InputDialog)),None)
        if dialog is None:
            dialog=InputDialog(self);self.dialogs.append(dialog)
        dialog.project_directory = self.native_source or (self.project.directory if self.project else None)
        dialog.experiment=getattr(self.window(),'experiment_root',None)
        if summary:
            dialog.tabs.setCurrentWidget(dialog.summary_pane)
        dialog.show();dialog.raise_();return dialog

    def open_xy_qc(self):
        require(self.root and self.workspace and not self.busy(),'QC_ANALYSIS_REQUIRED',ui('Выберите сохранённую версию Analysis.'))
        from .analysis_xy_qc_ui import XYQCDialog
        dialog=XYQCDialog(self);self.dialogs.append(dialog);dialog.show()
    def open_local_spatial(self):
        from .analysis_spatial_ui import SpatialDialog
        dialog=SpatialDialog(self);self.dialogs.append(dialog);dialog.show()
    def querying(self):return bool(self.query_task and self.query_task.isRunning())
    def guard(self,fn):
        try:return fn()
        except BaseException as error:self.fail(error)
    def fail(self,error):self.preparing_plan=False;self.error.setText(explanation(getattr(error,'code',None))+(' · ' if getattr(error,'code',None) else '')+diagnostic(error));self.error.setToolTip(getattr(error,'code',type(error).__name__));self.update_buttons()
    def set_project(self,project):
        if project is self.project:return
        self.project=project
        if not self.owned_workspace:self.workspace=project;self.root=None;self.refresh_runs()
        if self.legacy and self.legacy.project is not project:self.legacy.set_project(project)
        self.update_sources();self.update_buttons()
    def work(self,fn,done,*,settle_on_close=False,on_failure=None):
        if self.busy():return
        self.error.clear();self.task=Task(fn,self);self.task.done.connect(lambda x:self.guard(lambda:done(x)) if not self.closing or settle_on_close else None);self.task.failed.connect(on_failure or self.fail);self.task.finished.connect(self.update_buttons);self.task.start();self.update_buttons()
    def assign_workspace(self,workspace,*,owned):
        require(not self.busy() and not self.querying(),'ANALYSIS_RUNNING',ui('Дождитесь безопасной точки.'))
        if self.owned_workspace and self.workspace:self.workspace.close()
        self.workspace=workspace;self.owned_workspace=owned;self.root=None;self.refresh_runs();self.update_sources();self.update_buttons()
    def choose_workspace(self):
        from .project import Project
        choices=[ui('Создать отдельную папку анализа'),ui('Открыть существующую папку анализа')]+([ui('Использовать текущий локальный проект')] if self.project else [])
        mode,ok=QInputDialog.getItem(self,ui('Папка анализа'),ui('Данные сервера остаются только для чтения:'),choices,0,False)
        if not ok:return
        if mode==choices[-1] and mode.startswith('Использовать'):self.assign_workspace(self.project,owned=False);return
        folder=QFileDialog.getExistingDirectory(self,ui('Выберите ')+(ui('родительский каталог') if mode==choices[0] else ui('папку анализа')))
        if not folder:return
        if mode==choices[0]:
            name,ok=QInputDialog.getText(self,ui('Новая папка'),ui('Название папки:'),text='Analysis-'+str(uuid.uuid4())[:8])
            if not ok:return
            require(name.strip() and Path(name).name==name and name not in ('.','..'),'ANALYSIS_PATH',ui('Нужно имя одной новой папки.'));path=Path(folder)/name;require(not path.exists(),'ANALYSIS_EXPORT_EXISTS',ui('Папка уже существует.'));workspace=Project(path,title=ui('Анализ результатов сегментации'))
        else:workspace=Project(folder)
        self.assign_workspace(workspace,owned=True)
    def choose_source(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Полученный результат: RETURN_INDEX / plan / report / unit / auto-report'),'','JSON (*.json)')
        if path:self.add_source(path)
    def choose_native_registry(self):
        if not self.sources:return
        folder=QFileDialog.getExistingDirectory(self,ui('Исходные manifests подготовки · папка с image_preparation_manifest.json'))
        if not folder:return
        paths,_=QFileDialog.getOpenFileNames(self,ui('Оригинальные CZI текущего проекта'),'','CZI (*.czi *.CZI)')
        if not paths:return
        from .analysis_native_registry import attach
        sources=list(self.sources)
        def ready(values):
            self.sources=values;self.update_sources();self.update_buttons()
            bound=sum(bool(u.get('native')) for d in values for u in d['units'])
            self.progress.setText(ui('Привязаны RAW: ')+str(bound)+ui(' объёмов. Для пересчёта сохраните новую версию Анализа; старые результаты сохранены.'))
        self.work(lambda:attach(sources,folder,paths,progress=self.emit_source_progress),ready)
    def choose_history(self):
        require(self.sources,'ANALYSIS_SOURCE',ui('Сначала подключите результаты и RAW с manifests подготовки.'))
        path,_=QFileDialog.getOpenFileName(self,ui('Сохранённый ranking.json · точная редакция основания окна'),'','JSON (*.json)')
        if not path:return
        from .analysis_history import attach
        def ready(values):
            self.sources=values;self.update_sources();self.progress.setText(ui('Исторический рейтинг подключён с исходными flags. Окно и маски не менялись; создайте новую версию отчёта.'))
        self.work(lambda:attach(self.sources,path),ready)
    def restore_inputs(self):
        require(self.workspace,'ANALYSIS_SOURCE',ui('Сначала выберите папку новой версии анализа.'))
        root=self.root
        if root is None:
            path,_=QFileDialog.getOpenFileName(self,ui('Основания завершённого Analysis · исходная версия только для чтения'),'',ui('План Анализа (plan.json)'))
            if not path:return
            root=Path(path).parent
        from .analysis_reuse import restore_inputs
        def ready(value):
            self.sources=value['descriptors'];self.profiles=value['profiles'];self.input_supersedes=value['supersedes'];self.setup_group.setChecked(True);self.update_sources();self.progress.setText(ui('Проверены сохранённые входы. Дополните RAW/TRAIN/профили и создайте новую версию; исходная версия остаётся неизменной.'))
        self.work(lambda:restore_inputs(root),ready)
    def choose_return_folder(self):
        path=QFileDialog.getExistingDirectory(self,ui('Полученный архив · папка с RETURN_INDEX.json'))
        if path:
            marker=Path(path)/'RETURN_INDEX.json';require(marker.is_file(),'ANALYSIS_RETURN_SCHEMA',ui('Выберите корневую папку полученного пакета с RETURN_INDEX.json.'));self.add_source(marker)
    def emit_source_progress(self,**data):
        if data.get('completed',0)%10==0 or data.get('completed')==data.get('total'):self.sourceProgress.emit(data)
    def show_source_progress(self,data):
        if self.closing or not self.busy():return
        if data.get('phase')=='AF488_TRIAGE':
            self.progress.setText(ui('Диагностика очереди AF488 · {0}/{1}', (data['completed']), (data['total'])))
        else:self.progress.setText((ui('Привязка оригинальных RAW: ') if data.get('phase')=='NATIVE' else ui('Проверка полученных масок: '))+str(data.get('completed',0))+' / '+str(data.get('total','—'))+ui(' · SHA, геометрия, ID и поддержка. Сегментация не запускается.'))
    def add_source(self,path):
        original=self.native_source
        if original is None and self.project:
            v=read(Path(path));pid=v.get('project_id')
            if pid==self.project.meta('id'):original=self.project.directory
        self.work(lambda:resolve_segmentation(path,original_project=locate_native_files(readonly_project(original),self.native_files) if original and self.native_files else original,progress=self.emit_source_progress),self.received_source)
    def received_source(self,descriptor):
        require(not self.sources or descriptor['project_id']==self.sources[0]['project_id'],'ANALYSIS_PROJECT_MISMATCH',ui('Выберите результаты одного проекта.'))
        if all(s['id']!=descriptor['id'] for s in self.sources):self.sources.append(descriptor)
        if any(u.get('received_subset') for u in descriptor['units']):self.progress.setText(ui('Полученные маски проверены. Доступна геометрия; флуоресценция требует зарегистрированного native raw. Исходный пакет сохранён.'))
        self.update_sources();self.update_buttons()
        if self.workspace and len(self.sources)==1 and descriptor['units'] and all(
                u.get('role')=='PROJECT' and u['state']=='READY' for u in descriptor['units']):
            from .analysis_contracts import TARGETS
            roster={(u['scene_id'],u['target']) for u in descriptor['units']}
            if roster=={(s,t) for s,k in roster for t in TARGETS}:
                workspace=self.workspace
                def on_ready():
                    if not self.closing and self.workspace is workspace and self.sources==[descriptor]:
                        self.guard(lambda:self.start_analysis(review_required=True,open_review=False))
                task=self.task
                if task and task.isRunning():task.finished.connect(on_ready,Qt.SingleShotConnection)
                else:QTimer.singleShot(0,on_ready)
    def refresh_sources(self):
        refs=[(s['source_path'],self.native_source or s.get('original_project_directory'),self.native_files or {k:v['path'] for k,v in s.get('local_native_files',{}).items()}) for s in self.sources]
        previous=list(self.sources)
        from .analysis_refresh import retain_bindings
        self.work(lambda:[retain_bindings(old,resolve_segmentation(p,original_project=locate_native_files(readonly_project(original),locations) if original and locations else original,progress=self.emit_source_progress)) for old,(p,original,locations) in zip(previous,refs)],lambda values:self.replace_sources(values))
    def replace_sources(self,values):self.sources=values;self.update_sources()
    def remove_selected_source(self):
        i=self.source_list.currentRow()
        if 0<=i<len(self.sources):self.sources.pop(i);self.update_sources();self.update_buttons()
    def locate_CZI(self):
        directory=self.native_source or next((s.get('original_project_directory') for s in self.sources if s.get('original_project_directory')),None);require(directory,'ANALYSIS_PROJECT',ui('Сначала укажите исходный проект только для чтения.'));project=readonly_project(directory);records=[r for (k,_),r in project['records'].items() if k in ('file','czi')];require(records,'ANALYSIS_NATIVE_SOURCE',ui('Нет зарегистрированных оригиналов.'));titles=[r['id']+' · '+Path(r['path']).name for r in records];title,ok=QInputDialog.getItem(self,ui('Связать локальный оригинал'),ui('CZI из зарегистрированного проекта:'),titles,0,False)
        if not ok:return
        path,_=QFileDialog.getOpenFileName(self,ui('Оригинал CZI · проверяется полный SHA256'),'','CZI (*.czi *.CZI)')
        if not path:return
        file_id=records[titles.index(title)]['id']
        def done(value):self.native_source=directory;self.native_files[file_id]=path;self.progress.setText(ui('SHA256 оригинала совпал. Новая связь используется только новым снимком Анализа.'));self.refresh_sources_deferred()
        self.work(lambda:locate_native_files(project,{file_id:path}),done)
    def choose_native(self):
        path=QFileDialog.getExistingDirectory(self,ui('Исходный проект для native CZI · только чтение'))
        if not path:return
        def done(value):
            require(not self.sources or value['metadata']['id']==self.sources[0]['project_id'],'ANALYSIS_PROJECT_MISMATCH',ui('Исходный проект другого specimen.'));self.native_source=path;self.refresh_sources_deferred()
        self.work(lambda:readonly_project(path),done)
    def refresh_sources_deferred(self):QTimer.singleShot(80,self.refresh_sources)
    def current_application(self):
        require(self.project,'ANALYSIS_PROJECT',ui('Откройте текущий локальный проект либо добавьте полученный отчёт.'))
        options=sorted(self.project.list('project_application'),key=lambda r:r.get('created_at',''));require(options,'ANALYSIS_SOURCE',ui('Нет сохранённых применений шага9.'));labels=[r['id'][:12]+' · '+r.get('state','') for r in options];text,ok=QInputDialog.getItem(self,ui('Результат шага9'),ui('Полученный состав:'),labels,len(labels)-1,False)
        if ok:self.add_source(self.project.directory/options[labels.index(text)]['path']/'plan.json')
    def create_synthetic(self):
        require(not self.busy(),'ANALYSIS_RUNNING',ui('Дождитесь завершения текущей операции.'))
        from .project import Project
        from .analysis_synthetic import create_fixture
        folder=Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))/'analysis-synthetic'/str(uuid.uuid4());workspace=Project(folder/'workspace',title=ui('SYN · инженерная проверка Анализа'),specimen='NOT_REAL');self.assign_workspace(workspace,owned=True);self.sources=[];self.native_source=None
        self.work(lambda:create_fixture(folder/'inputs',scenes=3,objects_per_scene=20),self.synthetic_ready)
    def synthetic_ready(self,result):
        path,profiles=result;self.profiles=profiles;self.sources=[resolve_segmentation(path)];self.update_sources();self.update_buttons()
    def resources(self):return dict(RAM_MiB=self.ram.value(),disk_MiB=self.disk.value(),wall_seconds=self.minutes.value()*60,export_total_MiB=self.export_budget.value(),export_file_MiB=max(32,min(256,self.export_budget.value()/4)),swap_MiB=self.swap.value())
    def update_sources(self):
        self.source_list.clear()
        for s in self.sources:self.source_list.addItem(('SYN · ' if all(u.get('environment_kind','').startswith('SYN') for u in s['units']) else ui('Полученный результат · '))+s['project_id']+' · '+str(sum(u['state']=='READY' for u in s['units']))+'/'+str(len(s['units']))+' · '+s['source_path'])
        workspace=str(self.workspace.directory) if self.workspace else ui('папка не выбрана');self.source_label.setText(ui('Папка анализа: ')+workspace+ui('\nAF488=TH · AF647=NeuN · DAPI=все ядра. Новый снимок сохраняет ожидаемые, ещё не полученные и valid-empty результаты. Неизвестное перекрытие полей → FIELD_INSTANCE.'))
        received=[u for s in self.sources for u in s['units'] if u.get('received_subset')]
        if received:self.source_label.setText(self.source_label.text()+ui('\nКомпактный пакет: ')+str(len(received))+ui(' объёмов · полного W и графа сборки в пакете нет.'))
        for source in self.sources:
            payload=[u['received_payload'] for u in source['units'] if u.get('received_payload')]
            if payload:
                expected=len(source['units']);working=sum(v['working_image']=='VERIFIED' for v in payload);logits=sum(v['xy_logits']=='VERIFIED' for v in payload)
                self.source_label.setText(self.source_label.text()+ui('\nАрхив Analysis · W {0}/{1} · XY-логиты {2}/{3}. RAW подключается отдельно.', (working), (expected), (logits), (expected)))
    def profile_dialog(self):
        require(self.sources,'ANALYSIS_SOURCE',ui('Сначала выберите результат.'));dialog=AnalysisProfilesDialog(self.profiles,self.sources[0]['project_id'],self,sources=self.sources)
        self.dialogs.append(dialog)
        if dialog.exec():self.profiles=dialog.profiles;self.progress.setText(ui('Профили выбраны для новой версии. Прежние планы и отчёты сохранены.'))
    def check_ready(self):
        require(self.workspace and self.sources,'ANALYSIS_SOURCE',ui('Выберите папку и полученные результаты.'));units=[u for s in self.sources for u in s['units']];r=A.resources_preflight(units,self.resources(),self.workspace.directory);self.progress.setText((ui('Готово') if r['ready'] else ui('Нужны ресурсы'))+ui(' · RAM ≈{0:.0f} МиБ /{1} · диск ≈{2:.0f} МиБ; свободно {3:.2f} ГиБ · лимит {4} мин. Guard: ',
                    (r['estimated_peak_RAM_bytes'] / 1024 ** 2), (self.ram.value()), (r['estimated_disk_bytes'] / 1024 ** 2), (r['disk_free'] / 1024 ** 3), (self.minutes.value()))+(ui('есть') if self.profiles.get('guard') else ui('автоматически из TRAIN'))+ui(' · ткань: ')+(ui('подтверждена') if self.profiles.get('tissue') else ui('не задана'))+' · native raw: '+str(sum(bool(u.get('native')) for u in units))+'/'+str(len(units)))
        current=r.get('current_process',{});self.progress.setText(self.progress.text()+ui('\nТекущий процесс: RAM ')+value((current.get('RSS_bytes') or 0)/1024**2)+ui(' МиБ, swap ')+value((current.get('swap_bytes') or 0)/1024**2)+ui(' МиБ; предел swap ')+str(self.swap.value())+ui(' МиБ.')+(' '+explanation(r['reason']) if r.get('reason') else ''))
        available=sum(u['state']=='READY' for u in units);native=sum(bool(u.get('native') and u['native'].get('file')) for u in units)
        self.progress.setText(self.progress.text()+ui('\nПокрытие входов: маски ')+str(available)+'/'+str(len(units))+'; RAW '+str(native)+'/'+str(len(units))+ui('. Фон проверяется отдельно по оболочке каждого объекта. Guard: ')+(ui('TRAIN reference подключён; флаги поддержки сохраняются') if self.profiles.get('guard') else ui('будет проверена актуальная разметка TRAIN исходного проекта'))+ui('. Ткань и 40 мкм: ')+(ui('собственные профили заданы') if self.profiles.get('tissue') and self.profiles.get('extrapolation') else ui('нужны отдельные зарегистрированные основания'))+ui('. Готовность ресурсов не означает готовность всех измерений.'))
        refs=self.profiles.get('xy_qc_diagnostics',{})
        diagnostics=[u for u in units if u.get('qc_diagnostics') or u['key'] in refs]
        if diagnostics:
            voxels=sum(len(u['grid']['context_source_z'])*__import__('math').prod(u['grid']['shape_yx']) for u in diagnostics)
            fields=join_text(' · ', (f"{NAMES[t]} {sum(u['target']==t for u in diagnostics)}/{sum(u['target']==t for u in units)}" for t in TARGETS))
            self.progress.setText(self.progress.text()+ui('\nЛогиты P16 · {0}. Копия полей Analysis ≈ {1:.2f} ГиБ.', (fields), (4 * voxels / 2 ** 30)))
    def project_review_input(self):
        return any(u.get('role')=='PROJECT' for source in self.sources for u in source['units'])

    def start_from_gui(self):
        self.start_analysis(review_required=self.project_review_input())

    def start_analysis(self,*,review_required=False,open_review=True):
        require(self.workspace and self.sources and not self.busy(),'ANALYSIS_SOURCE',ui('Выберите папку и входы.'))
        from .analysis_planning import prepare
        workspace=self.workspace;sources=list(self.sources);profiles=self.profiles;resources=self.resources();supersedes=str(self.root) if self.root else getattr(self,'input_supersedes',None);uuid=workspace.meta('id')
        guard_project=self.native_source or (self.project.directory if self.project else None)
        experiment=getattr(self.window(),'experiment_root',None)
        self.progress.setText(ui('Подготовка неизменяемого плана и проверка оснований… Окно остаётся доступным.'))
        def ready(result):
            root=Path(result['root'])
            require(self.workspace is workspace and workspace.meta('id')==result['workspace_uuid'],'STALE_PROJECT',ui('Проект изменён; подготовленный план не запущен.'))
            for kind,key,value in result['registrations']:workspace.put(kind,key,value)
            self.root=root
            if self.closing:
                A.control(root,'PAUSE');self.preparing_plan=False;return
            self.refresh_runs(prefer=str(root))
            def launch():
                self.preparing_plan=False
                if review_required:
                    self.setup_group.setChecked(False);self.tabs.setCurrentIndex(1)
                    if open_review:self.guard(self.cohort_dialog)
                else:self.launch()
            QTimer.singleShot(0,launch)
        self.work(lambda:prepare(workspace.directory,uuid,sources,profiles,resources,supersedes,
            review_required=review_required,guard_project=guard_project,experiment=experiment),ready,settle_on_close=True)
        self.preparing_plan=True
    def refresh_runs(self,prefer=None):
        if self.workspace:
            from .analysis_selection_worker import recover
            recover(self.workspace)
        old=prefer or (str(self.root) if self.root else self.runs.currentData());self.runs.blockSignals(True);self.runs.clear()
        if self.workspace:
            for row in sorted(self.workspace.list('analysis_run'),key=lambda r:r['created_at']):self.runs.addItem(row['created_at'][:19]+' · '+row['id'][:8],str(self.workspace.directory/row['path']))
        i=self.runs.findData(old);self.runs.setCurrentIndex(i if i>=0 else self.runs.count()-1);self.runs.blockSignals(False);self.choose_run()
    def choose_run(self,*_):
        path=self.runs.currentData();self.root=Path(path) if path else None;self.cohorts.blockSignals(True);self.cohorts.clear()
        self.scene_review=None
        if self.root:
            if not self.sources:self.setup_group.setChecked(False)
            selected=read(self.root/'active-cohort.json')['cohort_id']
            run=read(self.root/'run.json')
            self.scene_review=read_review_state(self.root,run['plan_id'])
            if self.scene_review and self.scene_review['state']=='QC_REVIEW_CONFIRMED':
                selected=self.scene_review['confirmed_cohort_id']
            cohorts={}
            for file in sorted((self.root/'cohorts').glob('*.json'),key=lambda p:p.stat().st_mtime):
                c=read_cohort(self.root,file);cohorts[c['id']]=c
            accepted=set()
            cid=self.scene_review.get('confirmed_cohort_id') if self.scene_review else None
            while cid in cohorts and cid not in accepted:
                accepted.add(cid);cid=cohorts[cid].get('supersedes')
            for c in cohorts.values():
                if c.get('scene_review') and c['id'] not in accepted:continue
                name=ui('QC AF488 · подтверждено') if c.get('scene_review') else c['kind']
                self.cohorts.addItem(name+' · '+c['id'][:8]+' · '+str(len(c['included_scenes']))+ui(' сцен'),c['id'])
            self.cohorts.setCurrentIndex(max(0,self.cohorts.findData(selected)))
        self.cohorts.blockSignals(False);self.poll();self.refresh_query();self.update_buttons()
    def launch(self):
        self.setup_group.setChecked(False)
        root=self.root;self.error.clear()
        if (root/'selection-request.json').is_file():
            from .analysis_selection_execute import SelectionWorkspace
            self.task=SelectionTask(SelectionWorkspace(self.workspace),root,self)
        else:self.task=AnalysisTask(root,self)
        self.connect_analysis_task();self.task.start();self.update_buttons()
    def connect_analysis_task(self):
        self.task.progress.connect(self.selection_progress);self.task.done.connect(self.analysis_done);self.task.failed.connect(self.fail)
        if isinstance(self.task,SelectionTask):
            workspace=self.task.workspace;self.task.finished.connect(lambda:self.guard(lambda:workspace.commit(self.workspace)))
        self.task.finished.connect(self.task_finished)
    def selection_progress(self,value):
        if value.get('stage') in ('SELECTION_CREATED','SELECTION_COHORT'):
            if isinstance(self.task,SelectionTask):self.task.workspace.commit(self.workspace)
            self.root=Path(value['root']);self.refresh_runs(prefer=str(self.root))
            if isinstance(self.task,SelectionTask) and self.task.requested:A.control(self.root,self.task.requested)
        self.progress_update(value)
    def task_finished(self):
        self.update_buttons();self.refresh_query()
        if self.closing:QTimer.singleShot(100,self.window().close)
    def analysis_done(self,result):
        self.poll()
        if self.workspace and self.root:
            row=self.workspace.get('analysis_run',self.root.name)
            if row:self.workspace.put('analysis_run',self.root.name,{**row,'state':result['state']})
            file=self.root/'latest-report.json'
            if file.exists():
                from .analysis_gui_reads import external
                report=external('report_metadata',root=str(self.root))
                self.workspace.put('analysis_report',report['id'],dict(id=report['id'],run_id=self.root.name,path=str((self.root/report['path']).relative_to(self.workspace.directory)),source_project_uuid=report['project_id'],cohort_id=report['cohort_id']))
    def request_control(self,intent):
        if isinstance(self.task,SelectionTask) and self.busy() and not self.task.created:
            # The original run is read-only during preparation. Queue intent
            # for the new run's first durable checkpoint, never pause the old
            # source accidentally. CANCEL cannot be weakened to PAUSE.
            if self.task.requested!='CANCEL':self.task.requested=intent
            self.progress.setText(ui('Запрошена ')+(ui('пауза') if self.task.requested=='PAUSE' else ui('отмена'))+ui('; проверка входов завершится на безопасной точке новой версии.'))
            return
        if self.root:
            A.control(self.root,intent);self.progress.setText(ui('Запрошена ')+(ui('пауза') if intent=='PAUSE' else ui('отмена'))+ui('; ждём безопасной точки.'))
            if intent=='CANCEL' and not self.busy():self.analysis_done(A.read_run(self.root)[2])
            self.update_buttons()
    def resume_analysis(self):
        require(self.root and not self.busy(),'ANALYSIS_RUNNING',ui('Дождитесь безопасной точки.'));b=read(self.root/'budget.json');extra=self.minutes.value()*60 if b['deadline_utc'] and b['deadline_utc']<=time.time() else None;A.control(self.root,'RUN',extend_seconds=extra);self.launch()
    def recalculate_cohort(self):
        require(self.root and not self.busy(),'ANALYSIS_RUNNING',ui('Дождитесь безопасной точки.'));A.assert_idle(self.root)
        from .analysis_selection_execute import SelectionWorkspace
        root=self.root;cohort=self.cohorts.currentData();workspace=SelectionWorkspace(self.workspace)
        self.progress.setText(ui('Готовится новая версия ALL / выбранная выборка; численные единицы переиспользуются после проверки, классификаторы закреплены.'))
        self.root=None;self.task=SelectionTask(workspace,root,self,cohort=cohort);self.connect_analysis_task();self.task.start();self.update_buttons()
    def open_anatomical_qc(self):
        require(self.root is not None,'ANALYSIS_SOURCE',ui('Сначала откройте адресованный запуск Analysis.'))
        if self.busy():return
        from .analysis_anatomical_review_ui import AnatomicalSceneQCDialog
        self.reviewing_scenes=True;self.pending_query=False
        if self.querying() and getattr(self,'query_cancel',None):self.query_cancel.set()
        dialog=AnatomicalSceneQCDialog(self.root,self,preferred_cohort=self.cohorts.currentData(),actor=getattr(self,'review_actor',None),project_label=getattr(self,'project_analysis_title',None))
        self.dialogs.append(dialog)
        try:dialog.exec()
        finally:
            self.dialogs.remove(dialog);dialog.deleteLater();self.reviewing_scenes=False
            if not self.closing:QTimer.singleShot(0,self.refresh_query)

    def cohort_dialog(self):
        require(self.root and self.workspace,'ANALYSIS_SOURCE',ui('Сначала подготовьте QC сцен или откройте сохранённый анализ.'))
        if self.busy():return
        from .analysis_gui_reads import external
        root=self.root;ref=self.cohorts.currentData();workspace=self.workspace
        self.reviewing_scenes=True;self.pending_query=False
        if self.querying() and getattr(self,'query_cancel',None):self.query_cancel.set()
        self.progress.setText(ui('Читаются сохранённые доказательства AF488…'))
        def failed(error):
            self.reviewing_scenes=False;self.fail(error)
        self.work(lambda:external('review',root=str(root),cohort=ref,progress=self.sourceProgress.emit),
                  lambda value:self.edit_cohort(root,workspace,value),on_failure=failed)
    def edit_cohort(self,root,workspace,packet):
        try:
            if self.root!=root or self.workspace is not workspace:return
            actor=getattr(self,'review_actor',None) or packet['actor']
            dialog=CohortDialog(packet['cohort'],self,evidence=packet['evidence'],actor=actor,review=True)
            if getattr(self,'project_analysis_title',None):dialog.setWindowTitle(self.project_analysis_title+' · QC AF488')
            dialog.unitRequested.connect(lambda key:self.inspect_review_unit(root,key,dialog))
            dialog.objectRequested.connect(lambda key,label_id:self.inspect_review_unit(root,key,dialog,label_id))
            dialog.saveRequested.connect(lambda confirm:self.save_scene_review(root,workspace,packet,dialog,confirm))
            dialog.exec()
            dialog.deleteLater()
        finally:
            self.reviewing_scenes=False
            if not self.closing and self.query is None:
                QTimer.singleShot(0,self.refresh_query)

    def save_scene_review(self,root,workspace,packet,dialog,confirm):
        from .analysis_scene_review import save_review
        from .analysis_selection_execute import SelectionWorkspace
        from .analysis_gui_reads import external
        if self.busy():
            dialog.error.setText(ui('Дождитесь окончания чтения сцены.'))
            return
        owner=SelectionWorkspace(workspace);decisions=dialog.decisions()
        actor=dialog.author.text();empty=dialog.empty_confirmed
        def save():
            owner.guard()
            return save_review(root,packet,decisions,actor=actor,confirm=confirm,empty_confirmed=empty,
                               load_review=lambda path,cohort:external('review',root=str(path),cohort=cohort))
        def saved(state):
            dialog.set_saving(False);dialog.done(QDialog.Accepted)
            if self.root!=root or self.workspace is not workspace:return
            if confirm:
                cid=state['confirmed_cohort_id'];path=root/'cohorts'/(cid+'.json')
                workspace.put('analysis_cohort',cid,dict(id=cid,run_id=root.name,path=str(path.relative_to(workspace.directory))))
            self.choose_run()
            self.progress.setText(ui('Состав QC подтверждён и сохранён.') if confirm else ui('Черновик QC сохранён. Откройте QC сцен AF488, чтобы продолжить.'))
            if confirm:
                QTimer.singleShot(0,lambda:self.guard(self.open_dataset) if not self.closing and self.root==root else None)
        def failed(error):
            dialog.set_saving(False);dialog.error.setText(diagnostic(error))
        dialog.set_saving(True)
        self.work(save,saved,settle_on_close=True,on_failure=failed)
    def inspect_review_unit(self,root,key,dialog,label_id=None):
        from .analysis_viewer import AnalysisInspector
        def opened(data):
            if dialog.isVisible():
                if label_id is None:data['selected']=None
                view=AnalysisInspector(data,dialog,scene_review=True)
                view.setAttribute(Qt.WA_DeleteOnClose);view.setWindowModality(Qt.WindowModal);view.show()
                dialog.mark_viewed(data['unit']['scene_id'])
        from .analysis_gui_reads import external
        self.work(lambda:external('inspection',root=str(root),unit_key=key,label_id=label_id),opened)
    def progress_update(self,v):
        stage=v.get('phase') if v.get('stage')=='WORKER_HEARTBEAT' else v.get('stage')
        stages=dict(PREPARE_SELECTION=ui('Проверка входов новой версии'),SELECTION_CREATED=ui('Новая версия подготовлена'),SELECTION_COHORT=ui('Применение сохранённой выборки'),MEASURE=ui('Измерения'),SUMMARIES=ui('Сводки'),CLUSTERS=ui('Кластеры'),CROSS_CHANNEL=ui('Межканальные показатели · сохранённые комплекты'),REPORT=ui('Подготовка отчёта'));parts=[ui('Этап: ')+stages.get(stage,str(stage or ''))]
        if v.get('target'):parts.append(NAMES.get(v['target'],v['target']))
        if 'completed' in v and 'total' in v:parts.append(str(v['completed'])+'/'+str(v['total']))
        if v.get('scene'):parts.append(v['scene'])
        if 'elapsed_seconds' in v:parts.append(str(v['elapsed_seconds'])+ui(' с в текущем этапе'))
        self.progress.setText(join_text(' · ', (parts)))
    def poll(self):
        if not self.root or self.closing or getattr(self,'status_task',None) and self.status_task.isRunning():return
        from .analysis_gui_reads import external
        root=self.root;self.status_task=Task(lambda:external('status',root=str(root)),self)
        self.status_task.done.connect(lambda values:self.show_status(values) if self.root==root and not self.closing else None)
        self.status_task.failed.connect(lambda error:self.error.setText(diagnostic(error)) if self.root==root and not self.closing else None)
        self.status_task.start()
    def show_status(self,values):
        try:
            self.operational_status=dict(root=str(self.root),state=values[2]['state'])
            p,l,s=values;text=(ui('Проект скрыт') if self.blind.isChecked() else p['project_id'])+' · n=1 · '+s['state']+ui(' · рассчитано ')+str(sum(v['state']=='DONE' for v in l['units'].values()))+'/'+str(len(p['units']))+' · '+(join_text('; ', (NAMES[t]+': '+join_text(',', (sorted({u.get('method','—') for u in p['units'] if u['target']==t}))) for t in TARGETS if any(u['target']==t for u in p['units']))))+' · '+explanation(s.get('reason'));self.summary.setText(text)
            if getattr(self,'status_plan_id',None)!=p['id']:
                self.status_plan_id=p['id'];self.summary.setToolTip(json.dumps([dict(target=u['target'],scene=u['scene_id'],route=u.get('route'),mode=u.get('mode'),method=u.get('method'),actual_weights=u.get('model_sha256'),assembly_profile=u.get('profile_sha256')) for u in p['units']],ensure_ascii=False,indent=2))
            self.statusChanged.emit(text)
            if not self.busy():self.progress.setText(ui('Состояние: ')+s['state']+' · '+str(sum(v['state']=='DONE' for v in l['units'].values()))+'/'+str(len(p['units']))+ui(' единиц · ')+explanation(s.get('reason')))
            if not self.busy() and s['state']=='PAUSED' and s.get('resource_usage'):
                usage=s['resource_usage'];self.progress.setText(self.progress.text()+ui('\nПоследнее измерение: RAM ')+value((usage.get('RSS_bytes') or 0)/1024**2)+ui(' МиБ, swap ')+value((usage.get('swap_bytes') or 0)/1024**2)+ui(' МиБ. Пределы сохранённого плана не изменены.'))
            if self.query and self.query['run_id']==p['run_id']:
                shown=self.query['coverage']['completed_units'];current=sum(v['state']=='DONE' for v in l['units'].values())
                if shown!=current:
                    self.coverage.setText(ui('Таблица — сохранённый снимок ')+str(shown)+'/'+str(len(p['units']))+ui('; очередь сейчас ')+str(current)+'/'+str(len(p['units']))+ui('. Состояния и числа таблицы обновятся после загрузки нового снимка. Экспорт относится к показанному снимку.'))
        except Exception as error:self.error.setText(diagnostic(error))
        self.update_buttons()
    def update_buttons(self):
        self.native_registry.setEnabled(bool(self.sources) and not self.busy())
        if hasattr(self,'history'):self.history.setEnabled(bool(self.sources) and not self.busy())
        if hasattr(self,'restore'):self.restore.setEnabled(self.workspace is not None and not self.busy())
        busy=self.busy();root=self.root is not None;ready=bool(self.workspace and self.sources)
        saved_review=getattr(self,'scene_review',None)
        state=read(self.root/'run.json')['state'] if root else None
        fresh_wait=state=='WAIT_QC_REVIEW'
        waiting=bool(saved_review and saved_review['state']=='WAIT_QC_REVIEW' or fresh_wait and not saved_review)
        qc_pending=bool(fresh_wait or waiting)
        self.start.setText(ui('Подготовить QC сцен AF488') if self.project_review_input() else ui('Сохранить план и рассчитать доступное'))
        self.review_notice.setVisible(bool(root))
        if saved_review and saved_review['state']=='QC_REVIEW_CONFIRMED':
            self.review_notice.setText(ui('QC AF488 · состав подтверждён · ')+saved_review['confirmed_cohort_id'][:12])
        elif waiting:
            self.review_notice.setText(ui('Черновик сохранён') if saved_review else ui('Ожидается проверка сцен'))
        else:
            self.review_notice.setText(ui('Проверьте кандидатов и сохраните состав сцен'))
        if hasattr(self,'xy_qc'):self.xy_qc.setEnabled(root and not busy and not qc_pending)
        if hasattr(self,'local_spatial'):self.local_spatial.setEnabled(not busy)
        if getattr(self,'project_analysis_title',None):
            self.dataset.setText(ui('Рассчитать сводку проекта…'))
            self.dataset.setEnabled(root and not busy and bool(saved_review and saved_review['state']=='QC_REVIEW_CONFIRMED'))
            self.dataset.setToolTip(ui('Сначала подтвердите обязательную очередь AF488.') if not self.dataset.isEnabled() else
                                    ui('Существующие single-project kernels: observed/40, ALL/QC и object filters.'))
        for w in (self.workspace_button,self.add,self.return_folder,self.current,self.native,self.locate_raw,self.remove_source,self.snapshot,self.synthetic,self.profile,self.preflight,self.start,self.new_cohort,self.derive,self.runs,self.cohorts):w.setEnabled(not busy)
        running=busy and isinstance(self.task,AnalysisTask)
        self.start.setEnabled(ready and not busy);self.preflight.setEnabled(ready and not busy);self.profile.setEnabled(bool(self.sources) and not busy);self.snapshot.setEnabled(bool(self.sources) and not busy);self.new_cohort.setEnabled(root and not busy);self.pause.setEnabled(root and running);self.cancel.setEnabled(root and running);self.report.setEnabled(root and (self.root/'latest-report.json').is_file());self.current.setEnabled(bool(self.project) and not busy);
        if busy and isinstance(self.task,SelectionTask) and not self.task.created:
            self.pause.setEnabled(True);self.cancel.setEnabled(True)
        for w in (self.ram,self.swap,self.disk,self.minutes,self.export_budget):w.setEnabled(not busy)
        self.anatomical_qc.setEnabled(root and not busy)
        self.derive.setEnabled(root and not busy and not qc_pending)
        self.rebuild_report.setEnabled(root and not busy and not qc_pending);self.compare.setEnabled(root and not busy)
        if root and (self.root/'latest-report.json').exists():
            latest=read(self.root/'latest-report.json');report_cohort=latest.get('cohort_id') or read(self.root/'active-cohort.json')['cohort_id'];self.report.setEnabled(report_cohort==self.cohorts.currentData());self.report.setToolTip(ui('Снимок текущей выборки') if report_cohort==self.cohorts.currentData() else ui('Создайте отчёт для выбранной выборки либо выберите прежнюю.'))
        self.plot.setEnabled(self.query is not None and self.query['view_spec']['query']==self.search.text() and not busy)
        self.export_view.setEnabled(self.query is not None and not busy)
        i=self.tables[self.tabs.currentIndex()].currentRow() if self.tabs.currentIndex()<len(self.tables) else -1;r=self.query['rows'][i] if self.query and 0<=i<len(self.query['rows']) else {};self.inspect.setEnabled(bool(r.get('object_key') or r.get('source_unit_key') and r.get('state')=='DONE') and self.tabs.currentIndex() in (1,2,4) and not busy)
        if root:
            if state=='RUNNING' and getattr(self,'operational_status',{}).get('root')==str(self.root) and self.operational_status['state']=='INTERRUPTED':state='INTERRUPTED'
            self.cancel.setEnabled((not busy or running) and state not in ('COMPLETE','CANCELLED','WAIT_QC_REVIEW'))
        self.resume.setEnabled(not busy and not qc_pending and state in ('READY','PAUSED','INTERRUPTED','FAILED','PARTIAL'))
    def schedule_query(self,*_):
        self.plot.setEnabled(False)
        self.debounce.start(250)
    def reset_page(self,*_):
        self.debounce.stop()
        self.page.blockSignals(True);self.page.setValue(1);self.page.blockSignals(False)
        self.refresh_query()
    def refresh_query(self,*_):
        if self.closing or getattr(self,'reviewing_scenes',False) or self.root is None or self.tabs.currentIndex()>=len(VIEWS):return
        self.query=None;self.tables[self.tabs.currentIndex()].setRowCount(0);self.primary_table.hide();self.primary_variant.hide();self.detail.clear();self.update_buttons()
        if self.querying():self.pending_query=True;return
        from threading import Event
        cancel=Event();self.query_cancel=cancel
        def boundary():require(not cancel.is_set(),'ANALYSIS_QUERY_CANCELLED',ui('Запрос таблицы отменён при закрытии окна.'))
        from .analysis_gui_reads import external
        root=self.root;cohort=self.cohorts.currentData();index=self.tabs.currentIndex();spec=dict(view=VIEWS[index],query=self.search.text(),target=self.target.currentData(),offset=(self.page.value()-1)*100,limit=100);self.query_task=Task(lambda:external('query',root=str(root),cohort=cohort,spec=spec,boundary=boundary),self)
        self.coverage.setText(ui('Загрузка проверенных таблиц… Фильтр не меняет выборку.'));self.query_task.done.connect(lambda q:self.render_query(q) if not self.closing and root==self.root and index==self.tabs.currentIndex() and cohort==self.cohorts.currentData() and self.search.text()==spec['query'] and self.target.currentData()==spec['target'] and (self.page.value()-1)*100==spec['offset'] else None);self.query_task.failed.connect(lambda error:self.fail(error) if not self.closing and not cancel.is_set() else None);self.query_task.finished.connect(self.query_finished);self.query_task.start()
    def query_finished(self):
        if self.pending_query and not self.closing:self.pending_query=False;QTimer.singleShot(50,self.refresh_query)
    def render_query(self,q):
        self.query=q;self.render_primary();view=q['view_spec']['view'];table=self.tables[self.tabs.currentIndex()];rows=q['rows'];table.blockSignals(True)
        if view in ('OVERVIEW','COUNT_TISSUE'):headers=[ui('Канал'),ui('Вариант'),ui('Показатель'),ui('Значение'),ui('Единица'),ui('Числовых / ожид.'),ui('Область'),ui('Причина')];get=lambda r:[NAMES.get(r.get('target'),ui('Межканальное')),r.get('variant_label',r.get('analysis_group','')[:8]),r['metric_id'],value(r['value']),r['unit'],str(r['numeric'])+'/'+str(r['expected']),r['domain_id'],explanation(r['reason'])]
        elif view=='SCENES_QC':headers=[ui('Сцена'),ui('Канал'),ui('Расчёт'),'TH QC',ui('N якорей CORE'),ui('N пересекающих core'),ui('Объём ROI, мкм³'),ui('Включение'),ui('Причина')];get=lambda r:[r['scene_id'] if not self.blind.isChecked() else ui('Сцена ')+str(q['cohort']['included_scenes'].index(r['scene_id'])+1) if r['scene_id'] in q['cohort']['included_scenes'] else ui('Исключённая сцена'),NAMES[r['target']],r['state'],r['QC'].get('state','—') if r['target']=='488_soma' else '—',value(r['QC'].get('N_anchor')),value(r['N_intersect']),value(r['V_full_um3']),r['decision']['decision'],explanation(r['reason'] or r['QC'].get('reason'))]
        elif view in ('OBJECTS','SHAPE_SIGNAL'):
            headers=['ID',ui('Сцена'),ui('Канал'),ui('V контекст, мкм³'),ui('V core, мкм³'),ui('Полнота'),'Guard','Raw mean','Net q',ui('Причина')]
            def get(r):
                f=r.get('fluorescence',{});net=(f.get('net') or {}).get('context');raw=f.get('context');return [r['id'],r['scene_id'] if not self.blind.isChecked() else ui('Скрыто'),NAMES[r['target']],value(r['context']['volume_um3']),value(r['core']['volume_um3']),ui('Полный') if r['observed_complete'] else ui('Фрагмент'),r['guard']['category'],value((raw or {}).get('mean')),value((net or {}).get('q_net')),explanation(f.get('net_reason') or r['guard'].get('reason'))]
        elif view=='CLUSTERS':headers=[ui('Канал'),ui('Набор признаков'),ui('Состояние'),ui('Модель'),ui('Причина')];get=lambda r:[NAMES[r['target']],r['mode'],r['state'],(r.get('model_id') or '—')[:16],explanation(r.get('reason'))]
        elif view=='THICKNESS_40':headers=[ui('Сцена'),ui('Канал'),ui('Статус'),'Observed N',ui('Оценка40 мкм'),ui('Counting V, мкм³'),ui('Core / span, мкм'),ui('Причина')];get=lambda r:[r['scene_id'],NAMES[r['target']],r['state'],value(r['observed']['N']),value(r.get('Nhat_40')),value(r['observed']['counting_volume_um3']),value(r['observed']['nominal_core_z_support_um'])+' / '+value(r['observed']['first_last_core_center_span_um']),explanation(r.get('reason'))]
        else:headers=[ui('Раздел'),ui('Сохранённые данные')];get=lambda r:[r.get('section',''),str(r.get('value',''))[:600]]
        table.setColumnCount(len(headers));table.setHorizontalHeaderLabels(headers);table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            for j,x in enumerate(get(r)):
                item=QTableWidgetItem(text_value(x));item.setToolTip(text_value(x));table.setItem(i,j,item)
        table.blockSignals(False);self.coverage.setText(ui('Источники: ')+q['freshness']['state']+ui(' · сохранённый снимок. ')+ui('Показано {0}/{1} после фильтра; всего строк {2}. Рассчитано {3}/{4}; неизвестно число объектов в {5} единицах. Фильтр не меняет выборку. Biological n=1.',
                    (q['shown_rows']), (q['filtered_rows']), (q['total_rows']), (q['coverage']['completed_units']), (q['coverage']['expected_units']), (q['coverage']['unknown_object_count_units'])))
        self.page.blockSignals(True);self.page.setMaximum(max(1,(q['filtered_rows']+99)//100));self.page.blockSignals(False)
        if rows:table.setCurrentCell(0,0);self.show_detail()
        else:self.detail.setPlainText(ui('Нет доступных строк. Незавершённые/заблокированные единицы видны в «Сцены и QC».'))
        self.update_buttons()
    def render_primary(self,*_):
        visible=self.tabs.currentIndex()==0 and self.query is not None;self.primary_table.setVisible(visible);self.primary_variant.setVisible(visible)
        if not visible:return
        from .analysis_report_render import primary_rows
        groups=sorted({c['analysis_group'] for c in self.query['summary']['channels']});old=self.primary_variant.currentData();self.primary_variant.blockSignals(True);self.primary_variant.clear()
        for group in groups:self.primary_variant.addItem(ui('Основные результаты · ')+group[:12],group)
        self.primary_variant.setCurrentIndex(max(0,self.primary_variant.findData(old)));self.primary_variant.blockSignals(False);rows=[r for r in primary_rows(self.query['summary']) if r['analysis_group']==self.primary_variant.currentData()];headers=[ui('Канал / область'),ui('Расчёт'),ui('N в области'),ui('Counting V, мкм³'),ui('ρ, /мм³'),'Occupancy',ui('Медиана V, мкм³'),ui('Медиана q net'),'Raw J/V'];self.primary_table.setColumnCount(len(headers));self.primary_table.setHorizontalHeaderLabels(headers);self.primary_table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            values=[NAMES[r['target']]+' · '+r['domain_id'],str(r['received'])+'/'+str(r['expected'])]+[value((r[k] or {}).get('value')) for k in ('N','volume','rho','phi','median_volume','q','J_over_V')]
            for j,text in enumerate(values):
                item=QTableWidgetItem(text);m=r[('N','volume','rho','phi','median_volume','q','J_over_V')[j-2]] if j>=2 else None;item.setToolTip(json.dumps(m,ensure_ascii=False,indent=2) if m else text);self.primary_table.setItem(i,j,item)
        self.primary_table.setToolTip(ui('N в области — объекты с якорем внутри указанной физической области. N пересекающих core — все маски, затрагивающие core; он показан в «Сцены и QC». Это обнаружения в полях, biological n=1.'));self.primary_table.resizeColumnsToContents()
    def compare_versions(self):
        require(self.root and not self.busy(),'ANALYSIS_RUNNING',ui('Выберите сохранённую версию анализа.'))
        from .analysis_compare_ui import AnalysisCompareDialog
        runs=[(self.runs.itemText(i),self.runs.itemData(i)) for i in range(self.runs.count())];dialog=AnalysisCompareDialog(runs,self.root,self);self.dialogs.append(dialog);dialog.show()
    def show_detail(self,*_):
        if self.query is None or self.tabs.currentIndex()>=len(self.tables):return
        i=self.tables[self.tabs.currentIndex()].currentRow()
        if 0<=i<len(self.query['rows']):self.detail.setPlainText(json.dumps(self.query['rows'][i],ensure_ascii=False,indent=2,sort_keys=True))
        self.update_buttons()
    def inspect_selected(self):
        require(self.root and self.query,'ANALYSIS_SOURCE',ui('Нет выбранной версии.'));i=self.tables[self.tabs.currentIndex()].currentRow();require(0<=i<len(self.query['rows']),'ANALYSIS_OBJECT',ui('Выберите строку.'));row=self.query['rows'][i];key=row.get('object_key');unit=row.get('source_unit_key');require(key or unit,'ANALYSIS_OBJECT',ui('Для этой строки нет пространственного объекта.'))
        if row.get('state')=='MISSING':raise RouteError('ANALYSIS_UNIT_NOT_READY',ui('Маска ещё не получена.'))
        from .analysis_viewer import load_inspection,AnalysisInspector
        from .analysis_gui_reads import external
        root=self.root;self.work(lambda:external('inspection',root=str(root),object_key=key,unit_key=unit),lambda data:self.show_inspector(data))
    def show_inspector(self,data):
        from .analysis_viewer import AnalysisInspector
        dialog=AnalysisInspector(data,self)
        if getattr(self,'project_analysis_title',None):dialog.setWindowTitle(self.project_analysis_title+' · '+dialog.windowTitle())
        self.dialogs.append(dialog);dialog.show()
    def show_plot(self):
        from .analysis_plots import AnalysisPlotDialog
        from .learning_ui import keep_dialog

        require(self.query and self.query['view_spec']['query']==self.search.text(),
                'ANALYSIS_QUERY',ui('Нет материала для графика.'))
        query,root=self.query,self.root
        tab=self.tabs.currentIndex()
        i=self.tables[tab].currentRow() if 0<=tab<len(VIEWS) and VIEWS[tab]==query['view_spec']['view'] else -1
        selected=query['rows'][i] if 0<=i<len(query['rows']) else {}
        d=AnalysisPlotDialog(query,self,selected_key=selected.get('object_key') or selected.get('source_unit_key'))
        d.objectRequested.connect(lambda key:self.open_plot_object(root,key))
        keep_dialog(self.dialogs,d).show()
    def open_plot_object(self,root,key):
        from .analysis_viewer import load_inspection
        if root:
            def inspect():
                unit_key=key if any(u['key']==key for u in A.plan(root)['units']) else None
                return load_inspection(root,object_key=None if unit_key else key,unit_key=unit_key)
            self.work(inspect,self.show_inspector)
    def save_view(self):
        if not self.query:return
        folder=QFileDialog.getExistingDirectory(self,ui('Родительский каталог точного экспорта'))
        if folder:
            q=self.query;dest=Path(folder)/('analysis-view-'+q['id'][:12]);self.work(lambda:export_view(q,dest),lambda p:self.progress.setText(ui('Точный вид сохранён: ')+str(p)))
    def create_report_only(self):
        from .analysis_report import create_analysis_report
        require(self.root and not self.busy(),'ANALYSIS_RUNNING',ui('Дождитесь безопасной точки.'));A.assert_idle(self.root);root=self.root;cohort=self.cohorts.currentData();profile=dict(total_MiB=self.export_budget.value(),file_MiB=max(32,min(256,self.export_budget.value()/4)))
        def done(path):
            atomic_json(root/'latest-report.json',dict(path=str(path.relative_to(root)),sha256=file_hash(path),cohort_id=cohort));self.analysis_done(A.read_run(root)[2]);self.progress.setText(ui('Новый полный отчёт собран из сохранённых чисел; исходные CZI не перечитывались.'));self.update_buttons()
        self.work(lambda:create_analysis_report(root,cohort,profile),done)
    def open_report(self):
        if not self.root:return
        from .analysis_gui_reads import external
        ref=external('report_metadata',root=str(self.root));self.reportRequested.emit(self.root/ref['path'])
    def shutdown_ready(self):
        self.closing=True
        self.timer.stop();self.debounce.stop();self.pending_query=False
        if getattr(self,'query_cancel',None):self.query_cancel.set()
        if self.busy():
            if isinstance(self.task,SelectionTask):self.task.requested='PAUSE'
            if self.root and isinstance(self.task,AnalysisTask):A.control(self.root,'PAUSE')
            return False
        if self.querying():return False
        if getattr(self,'status_task',None) and self.status_task.isRunning():return False
        for d in self.dialogs:
            d.close()
            if d.isVisible():return False
        self.timer.stop();self.debounce.stop()
        if self.owned_workspace and self.workspace:self.workspace.close();self.workspace=None
        return True

def show_analysis(parent,source):
    """Shared entry for manual/automatic XY dialogs; never creates an upstream job."""
    widget=parent
    while widget is not None:
        if hasattr(widget,'analysis_page'):
            widget.analysis_page.add_source(source);widget.tabs.setCurrentIndex(9);widget.raise_();return widget.analysis_page
        widget=widget.parentWidget()
    class Dialog(QDialog):
        def closeEvent(self,event):
            if not self.page.shutdown_ready():QTimer.singleShot(200,self.close);event.ignore();return
            event.accept()
    dialog=Dialog(parent);dialog.setWindowTitle(ui('COMPASS · Анализ полученного результата'));dialog.resize(1400,900);layout=QVBoxLayout(dialog);page=AnalysisPage(parent=dialog);dialog.page=page;layout.addWidget(page);page.add_source(source);parent._analysis_dialog=dialog;dialog.show();return page
