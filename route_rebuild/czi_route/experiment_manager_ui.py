"""Live projects, cumulative references, model ancestry and experiment runs."""

from .ui_text import ui, join_text, diagnostic, escape_text
from importlib import import_module
import html
import time
import sys
from pathlib import Path

from PySide6.QtCore import Qt,QTimer,QSettings,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QDialogButtonBox
from PySide6 import QtWidgets
from .qt_text import display, text_value, source_text, QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QFileDialog, QInputDialog, QMessageBox, QWidget, QTextBrowser, QCheckBox

from .core import TARGETS
from .remote_contracts import require,read_json
from .project import Project
from .branding import BrandHeader, style_action
from .desktop_entry import PRODUCT_NAME
from .route_layout import RouteTabs, fit_available
from .ui_language import LocalizedTexts
from .adaptive_ui import Task
from . import experiment_manager as E
from .learning_ui import NAMES,STATES,button,Wizard,RunDialog,keep_dialog,readonly_table
from .learning_gui_support import PageRows,bounded_header,label,reason


class AddProject(QDialog):
    def __init__(self,parent=None,*,default_directory=None,experiment=None,snapshot=None):
        super().__init__(parent);self.setWindowTitle(ui('Добавить проект · один биологический n'));self.resize(680,380)
        self.experiment=Path(experiment) if experiment else getattr(parent,'root',None)
        self.snapshot=snapshot if snapshot is not None else E.read(self.experiment) if self.experiment else None
        layout=QVBoxLayout(self);form=QFormLayout();layout.addLayout(form)
        self.kind=QComboBox();self.kind.addItem(ui('Подключить существующий проект'),False);self.kind.addItem(ui('Создать новый проект'),True)
        self.title=QLineEdit();self.bio=QLineEdit();self.bio.setPlaceholderText(ui('Постоянный ID нового образца, например n03'));self.directory=QLineEdit(str(default_directory or ''));self.condition=QLineEdit();self.timepoint=QLineEdit()
        self.environment=QComboBox();self.environment.addItem(ui('Реальный образец'),'REAL');self.environment.addItem(ui('Виртуальный образец SYN'),'SYNTHETIC')
        self.bio.setObjectName('experiment-add-project-bio')
        self.directory.setObjectName('experiment-add-project-directory')
        self.environment.setObjectName('experiment-add-project-environment')
        line=QHBoxLayout();line.addWidget(self.directory);button(ui('Выбрать…'),self.pick,line)
        for title,w in [(ui('Действие'),self.kind),(ui('Название нового проекта'),self.title),(ui('Биологический ID'),self.bio),(ui('Каталог проекта'),line),(ui('Условие, если известно'),self.condition),(ui('Срок, если известен'),self.timepoint),(ui('Тип данных'),self.environment)]:form.addRow(title,w)
        label=QLabel(ui('Биологический ID постоянный. Копия каталога, сцена или канал не создают новое n. Условие и срок не выводятся из названия файла.'));label.setWordWrap(True);layout.addWidget(label)
        self.show_queue=QCheckBox(ui('Показать готовность AF488, AF647 и DAPI после подключения'))
        self.show_queue.setChecked(True)
        layout.addWidget(self.show_queue)
        self.feedback=QLabel();self.feedback.setWordWrap(True);layout.addWidget(self.feedback)
        self.buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel);self.buttons.accepted.connect(self.validate);self.buttons.rejected.connect(self.reject);layout.addWidget(self.buttons)
        self.buttons.button(QDialogButtonBox.Cancel).setText(ui('Отмена'))
        self.kind.currentIndexChanged.connect(self.update_options)
        for edit in (self.title,self.bio,self.directory):edit.textChanged.connect(self.update_options)
        self.update_options()

    def pick(self):
        path=QFileDialog.getExistingDirectory(self,ui('Каталог проекта'))
        if path:self.directory.setText(path)

    def checked_options(self):
        require(self.bio.text().strip() and self.directory.text().strip(),'EXPERIMENT_PROJECT_OPTIONS',ui('Укажите ID образца и каталог.'))
        path=Path(self.directory.text()).expanduser();value=self.snapshot
        if value is not None:
            require(self.bio.text().strip() not in {p['biological_unit_id'] for p in value['projects'].values()},
                    'EXPERIMENT_DUPLICATE_N',ui('Этот биологический ID уже подключён. Для нового образца укажите другой ID; для продолжения откройте существующий проект.'))
        if self.kind.currentData():
            require(self.title.text().strip(),'EXPERIMENT_PROJECT_OPTIONS',ui('Укажите название нового проекта.'))
            require(not (path/'project.sqlite3').exists(),'EXPERIMENT_PROJECT_EXISTS',ui('В этой папке уже есть проект. Выберите «Подключить существующий проект» или новый каталог.'))
        else:require((path/'project.sqlite3').is_file(),'EXPERIMENT_PROJECT_OPTIONS',ui('Выберите каталог существующего проекта COMPASS.'))
        return path,value

    def update_options(self,*_):
        create=bool(self.kind.currentData());self.title.setEnabled(create)
        button=self.buttons.button(QDialogButtonBox.Ok);button.setText(ui('Создать и подключить') if create else ui('Подключить'))
        try:self.checked_options();self.feedback.setText(ui('Готово к подключению.'));button.setEnabled(True)
        except Exception as error:self.feedback.setText(diagnostic(error));button.setEnabled(False)

    def validate(self):
        try:
            path,value=self.checked_options()
            if self.kind.currentData():
                project=Project(path,self.title.text(),self.bio.text());project.close()
            else:
                snap=E.project_metadata(path)
                require(value is None or snap['project_id'] not in value['projects'],'EXPERIMENT_DUPLICATE_PROJECT',ui('Этот проект уже подключён. Для его копии используйте «Перенести расположение».'))
            self.accept()
        except Exception as error:QMessageBox.warning(self,ui('Добавить проект'),diagnostic(error))


class Manager(QDialog):
    openProject=Signal(str)
    rootChanged=Signal(str)
    registryChanged=Signal(object)
    metadataProgress=Signal(object)
    transferProgress=Signal(object)
    openStage=Signal(str,str)
    openTrainingTask=Signal(str,object)
    def __init__(self,parent=None,*,experiment=None,context_provider=None,remote_provider=None):
        from . import __version__
        super().__init__(parent)
        self._texts = LocalizedTexts(self)
        self._texts.bind(self.setWindowTitle, lambda: self.tr("{product} {version} · эксперименты и проекты")
                         .format(product=PRODUCT_NAME, version=__version__))
        self.resize(1180, 820)
        self.root=Path(experiment) if experiment else None;self.context_provider=context_provider;self.provider=remote_provider
        self.value=None;self.task=None;self.dialogs=[];self.source_selection=set();self._revision=None;self._refreshing=False;self.refresh_task=None;self._request_generation=0
        self.window_import=None
        from .experiment_readiness import Index
        self.readiness_index=Index();self.matrices={}
        from .experiment_metadata import Client
        self.metadata_client=Client();self.run_views=[];self.model_metadata={};self._run_view_pin=None
        layout = QVBoxLayout(self)
        self.header = BrandHeader(self._texts.language)
        layout.addWidget(self.header)
        top = self.header.actions
        self._ui_button(lambda: self.tr("Новый эксперимент…"), self.create_experiment, top)
        open_experiment = self._ui_button(lambda: self.tr("Открыть эксперимент…"), self.open_experiment, top)
        refresh = self._ui_button(lambda: self.tr("Обновить"), lambda: self.refresh(force=True), top)
        self._ui_button(lambda: self.tr("Сравнить проекты…"), self.open_check_density, top).setObjectName("experimentComparisons")
        catalog = self._ui_button(lambda: self.tr("Участники и модели…"), self.open_channel_catalog, top)
        catalog.setObjectName("experimentChannelCatalog")
        fluorescence = self._ui_button(lambda: self.tr("Флуоресценция…"), lambda: self.open_when_ready(
            "experiment_raw_ui", "AcquisitionDialog", self.open_acquisitions), top)
        fluorescence.setObjectName("experimentRawAcquisition")
        operators = self._ui_button(lambda: self.tr("Общие операторы…"), lambda: self.open_when_ready(
            "learning_channel_validation_ui", "CheckDialog", self.open_density_check), top)
        operators.setObjectName("experimentDensityCheck")
        self.header.complete(open_experiment, secondary=(catalog, fluorescence, operators), collapse_order=(refresh,))

        self.name = self._texts.label(lambda: self.tr("Создайте или откройте эксперимент"))
        self.name.setWordWrap(True)
        layout.addWidget(self.name)
        self.tabs=RouteTabs();layout.addWidget(self.tabs,1)
        project_page=QWidget();pv=QVBoxLayout(project_page);actions=QHBoxLayout();pv.addLayout(actions)
        self._ui_button(lambda: self.tr("Добавить проект / n…"), self.add_project, actions, writable=True)
        self._ui_button(lambda: self.tr("Подключить открытый проект…"), self.add_current, actions, writable=True)
        style_action(self._ui_button(lambda: self.tr("Открыть выбранный проект"), self.open_project, actions), primary=True)
        self._ui_button(lambda: self.tr("Перенести расположение…"), self.relocate, actions, writable=True)
        self._ui_button(lambda: self.tr("QC и сводка выбранного проекта…"), self.open_project_analysis, actions, writable=True).setObjectName('projectAnalysis')
        identity_actions=QHBoxLayout();pv.addLayout(identity_actions)
        self._ui_button(lambda: self.tr("Архивировать / вернуть"), self.archive, identity_actions, writable=True)
        self._ui_button(lambda: self.tr("Отключить пустой проект"), self.detach, identity_actions, writable=True)
        self._ui_button(lambda: self.tr("Измерения и нормализация D07…"), self.open_measurement, identity_actions).setObjectName('projectMeasurement')
        self._ui_button(lambda: self.tr("Идентичности и расположения…"), self.identities, identity_actions, writable=True).setObjectName('experimentIdentities')
        self._ui_button(lambda: self.tr("Переименовать…"), self.rename_project, identity_actions, writable=True)
        identity_actions.addStretch(1)
        self._ui_button(lambda: self.tr("Очередь проекта…"), self.open_onboarding, identity_actions).setObjectName('experiment-onboarding')
        self.projects = QTableWidget(0, 8)
        self._texts.bind(self.projects.setHorizontalHeaderLabels,
                         lambda: [self.tr("Биологический n"), self.tr("Проект"), self.tr("Назначенные факторы"),
                                  self.tr("Наблюдений"), "TRAIN", "CHECK", self.tr("Состояние"), self.tr("Тип данных")])
        bounded_header(self.projects,1)
        self.projects.setSelectionBehavior(QTableWidget.SelectRows);self.projects.cellDoubleClicked.connect(lambda *_:self.open_project());pv.addWidget(self.projects)
        route_row = QHBoxLayout()
        pv.addLayout(route_row)
        new_route=self._ui_button(lambda: self.tr("Новый запуск обучения…"), self.open_training_route, route_row)
        style_action(new_route,primary=True);new_route.setObjectName('experimentTrainingRoute')
        self._ui_button(lambda: self.tr("Общая Z-калибровка…"),self.open_common_z,route_row).setObjectName('experimentCommonZ')
        route_row.addStretch(1)
        import_row = QHBoxLayout()
        pv.addLayout(import_row)
        self._ui_button(lambda: self.tr("Добавить готовые TRAIN/CHECK выбранного проекта"), self.ingest, import_row, writable=True)
        self._ui_button(lambda: self.tr("SYN · добавить фантомные TRAIN/CHECK"), self.phantoms, import_row, writable=True)
        self._ui_button(lambda: self.tr("Проверка переноса…"), self.open_transfer_check, import_row).setObjectName('experimentTransfer')
        self._ui_tab(project_page, lambda: self.tr("Проекты и готовность"))
        ready_page=QWidget();rv=QVBoxLayout(ready_page);rb=QHBoxLayout();rv.addLayout(rb)
        self.ready_project=QComboBox();self.ready_target=QComboBox()
        for t in TARGETS:self.ready_target.addItem(NAMES[t],t)
        rb.addWidget(self.ready_project,1);rb.addWidget(self.ready_target)
        self.ready_table=QTableWidget(0,9);self.ready_table.setHorizontalHeaderLabels([ui('Этап'),ui('Состояние'),ui('Ожидается'),ui('Расчёт'),ui('Получено'),ui('Проверено'),ui('Числа'),ui('Актуальность'),ui('Причина')])
        bounded_header(self.ready_table,8)
        readonly_table(self.ready_table);rv.addWidget(self.ready_table,2)
        self.ready_evidence=QTextBrowser();rv.addWidget(self.ready_evidence,1)
        button(ui('Открыть выбранный проект и этап'),self.open_ready_stage,rv)
        self._ui_tab(ready_page, lambda: self.tr("Готовность по этапам"))
        self.ready_project.currentIndexChanged.connect(self.draw_readiness);self.ready_target.currentIndexChanged.connect(self.draw_readiness)
        self.ready_table.itemSelectionChanged.connect(self.show_readiness_evidence)
        self.projects.itemSelectionChanged.connect(self.select_ready_project)
        source_page=QWidget();sv=QVBoxLayout(source_page);tools=QHBoxLayout();sv.addLayout(tools)
        self.filter=QLineEdit();self.filter.setPlaceholderText(ui('Поиск по n или стеку'));tools.addWidget(self.filter)
        self.role=QComboBox();self.role.addItem(ui('TRAIN и CHECK'),None);self.role.addItem('TRAIN','TRAIN');self.role.addItem('CHECK','CHECK');tools.addWidget(self.role)
        button(ui('Выбрать все отфильтрованные TRAIN'),self.select_train,tools);button(ui('Снять выбор'),self.clear_selection,tools)
        self.sources=QTableWidget(0,8);self.sources.setHorizontalHeaderLabels([ui('Выбрать'),ui('Биологический n'),ui('Стек'),ui('Роль'),'AF488','AF647','DAPI',ui('Редакция')])
        self.sources.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.sources.itemChanged.connect(self.source_changed);sv.addWidget(self.sources)
        self.source_pager=PageRows(self.sources,sv,key=lambda rows:(rows[0]['project_id'],rows[0]['scene_id'],rows[0]['role']),cells=self.source_cells)
        row=QHBoxLayout();sv.addLayout(row);self.selected_note=QLabel(ui('TRAIN не выбран'));row.addWidget(self.selected_note,1)
        self.write_button(ui('Расширить набор и обучить…'),self.train,row);self.write_button(ui('Проверить выбранные CHECK…'),self.check_selected,row)
        self.write_button(ui('Подтвердить объёмные ID GT…'),self.confirm_ids,row)
        button(ui('Основания и W / GT…'),self.source_details,row).setObjectName('catalogSourceDetails')
        self.filter.textChanged.connect(self.filter_sources);self.role.currentIndexChanged.connect(self.filter_sources)
        self._ui_tab(source_page, lambda: self.tr("Накопительный TRAIN / CHECK"))
        model_page=QWidget();mv=QVBoxLayout(model_page);tools=QHBoxLayout();mv.addLayout(tools)
        self.write_button(ui('Импортировать прежний комплект…'),self.import_models,tools);self.write_button(ui('Дообучить от выбранного комплекта…'),self.train_from_selected,tools)
        self.write_button(ui('Назначить общий комплект…'),self.publish_common,tools)
        application_tools=QHBoxLayout();mv.addLayout(application_tools)
        self.write_button(ui('Применить к проектам…'),self.apply_models,application_tools).setObjectName('multiprojectApplication')
        button(ui('Подробные основания…'),self.model_details,application_tools).setObjectName('catalogModelDetails')
        button(ui('График доз и история…'),self.open_dose_history,application_tools)
        button(ui('Происхождение на полях…'),self.open_method_history,application_tools).setObjectName('experimentMethodHistory')
        application_tools.addStretch(1)
        self.models=QTableWidget(0,10);self.models.setHorizontalHeaderLabels([ui('Канал'),ui('Маршрут'),ui('Режим'),ui('Текущие n'),ui('Replay'),ui('История экспозиции n'),ui('Эпохи / updates'),ui('Предшественник'),ui('Модель / допуск'),'SHA-256'])
        self.models.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.models.setSelectionBehavior(QTableWidget.SelectRows);self.models.itemSelectionChanged.connect(self.show_history);mv.addWidget(self.models)
        self.model_pager=PageRows(self.models,mv,key=lambda r:r['id'],cells=self.model_cells)
        self.history=QTextBrowser();self.history.setMaximumHeight(210);mv.addWidget(self.history);self.model_pager.changed=self.show_history;self._ui_tab(model_page, lambda: self.tr("Модели и происхождение"))
        jobs_page=QWidget();jv=QVBoxLayout(jobs_page);self.runs=QTableWidget(0,6);self.runs.setHorizontalHeaderLabels([ui('Запуск'),ui('Геометрия'),ui('Режим'),ui('Каналы'),ui('Состояние'),ui('Результаты')])
        self.runs.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.runs.setSelectionBehavior(QTableWidget.SelectRows);self.runs.cellDoubleClicked.connect(lambda *_:self.open_run());jv.addWidget(self.runs)
        self.run_pager=PageRows(self.runs,jv,key=lambda r:r['row']['run_id'],cells=self.run_cells)
        tools=QHBoxLayout();jv.addLayout(tools);button(ui('Открыть ход работы / результат'),self.open_run,tools);button(ui('Открыть переносимый результат…'),self.open_offline,tools)
        button(ui('Открыть результат из ZIP…'),self.import_bundle,tools)
        button(ui('Перенести эксперимент…'),self.portable,tools).setObjectName('experimentPortable')
        self._ui_tab(jobs_page, lambda: self.tr("Запуски и результаты"))
        for table in (self.projects,self.sources,self.models,self.runs):readonly_table(table)
        self.metadata_note = self._texts.label(lambda: self.tr("Состояние входов проверяется в фоне по метаданным."))
        self.metadata_note.setWordWrap(True)
        layout.addWidget(self.metadata_note)
        self.metadataProgress.connect(self.metadata_progress)
        self.transferProgress.connect(self.transfer_progress)
        self.status = self._texts.label(lambda: self.tr("Один проект = один биологический n. CHECK не используется для выбора модели."))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs.setEnabled(False)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh)
        if not self.root:
            saved=QSettings('COMPASS','route-rebuild').value('experiment_manager_root','')
            if saved and (Path(saved)/'HEAD.json').exists():
                try:self.root=Path(saved)
                except Exception:pass
        fit_available(self, 1180, 820)

    def _ui_button(self, formatter, callback, layout, *, writable=False):
        factory = self.write_button if writable else button
        control = factory("", callback, layout)
        self._texts.bind(control.setText, formatter)
        return control

    def _ui_tab(self, page, formatter):
        self.tabs.addTab(page, "")
        self._texts.bind(lambda text: self.tabs.setTabText(self.tabs.indexOf(page), text), formatter)

    def experiment_caption(self, title, real, synthetic, expected, portable):
        caption = self.tr("{title} · {real} реальных n · {synthetic} виртуальных · ожидается {expected}").format(
            title=title, real=real, synthetic=synthetic, expected=expected or self.tr("не задано"))
        if portable:
            return self.tr("Снимок · только просмотр · {caption}").format(caption=caption)
        return caption

    def showEvent(self,event):
        super().showEvent(event)
        self.timer.start(1000)
        self.refresh(force=True)

    def write_button(self,text,fn,layout):
        def invoke():
            try:
                require(self.value is not None,'EXPERIMENT_METADATA_PENDING',ui('Дождитесь проверки выбранного эксперимента.'))
                require(self.root and not (self.root/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA',ui('Снимок доступен для просмотра; изменяйте исходный эксперимент.'))
                fn()
            except Exception as error:self.error(error)
        b=button(text,invoke,layout);b.setProperty('requiresWritableExperiment',True);b.setEnabled(False);return b

    def error(self,error):self.status.setText(diagnostic(error));QMessageBox.warning(self,ui('Эксперимент'),diagnostic(error))

    def work(self,fn,accept=lambda value:None):
        if self.task:return
        self._request_generation+=1
        self.tabs.setEnabled(False)
        for b in self.findChildren(QtWidgets.QPushButton):b.setEnabled(False)
        self.task=Task(fn,self);task=self.task;self.status.setText(ui('Выполняется проверка и сохранение…'))
        def accepted(value):
            self._applying_result=True
            try:accept(value)
            except Exception as error:self.error(error)
            finally:self._applying_result=False
        task.done.connect(accepted);task.failed.connect(self.error);task.finished.connect(lambda:self.finish(task));task.start()

    def finish(self,task):
        if self.task is task:self.task=None
        self.tabs.setEnabled(self.value is not None)
        for b in self.findChildren(QtWidgets.QPushButton):b.setEnabled(not b.property('requiresWritableExperiment') or self.value is not None and not self.value.get('_portable'))
        task.deleteLater();self.refresh(force=True)

    def need(self):require(self.root,'EXPERIMENT_REQUIRED',ui('Откройте эксперимент.'));return self.root

    def open_when_ready(self, module, name, show):
        """Import the numeric backend off the GUI loop before creating its window."""
        if self.window_import is not None:
            return
        try:
            root=self.need()
        except Exception as error:
            self.error(error)
            return
        qualified=f'{__package__}.{module}'
        if getattr(sys.modules.get(qualified),name,None) is not None:
            return show()
        task=Task(lambda:import_module(qualified),self)
        self.window_import=task
        self.status.setText(ui('Подготавливаю окно эксперимента…'))

        def opened(_):
            if self.root==root and self.isVisible():
                self.status.setText(ui('Окно эксперимента готово.'))
                show()

        def finished():
            self.window_import=None
            task.deleteLater()

        task.done.connect(opened)
        task.failed.connect(self.error)
        task.finished.connect(finished)
        task.start()

    def identities(self):
        try:
            from .experiment_identity_ui import IdentityDialog
            dialog=keep_dialog(self.dialogs,IdentityDialog(self.need(),self))
            dialog.rootChanged.connect(self.set_root);dialog.show()
        except Exception as error:self.error(error)

    def rename_project(self):
        try:
            p=self.selected_project();label,ok=QInputDialog.getText(self,ui('Название проекта'),ui('Подпись (биологическая идентичность сохранится)'),text=p['title'])
            if not ok or not label.strip():return
            from . import experiment_state as S
            if S.managed(self.root):
                pid=p['project_id'];root=self.root;expected=self.value['_composite_commit']
                def change(m,c,i):
                    from .analysis_contracts import sealed
                    m['projects'][pid]['title']=label.strip()
                    c['membership']['projects'][pid]['label']=label.strip();c['membership']=sealed(c['membership'])
                self.work(lambda:S.transaction(root,expected,change,reason=ui('Изменена подпись проекта')))
            else:E.update(self.root,lambda m:m['projects'][p['project_id']].update(title=label.strip()),expected_revision=self.value['revision']);self.refresh(force=True)
        except Exception as error:self.error(error)

    def open_transfer_check(self, *, local_only=False):
        from .experiment_transfer_ui import TransferDialog
        try:
            root=self.need()
            dialog=next((w for w in self.dialogs if isinstance(w,TransferDialog) and w.root==root
                         and w.local_only==local_only),None)
            if dialog is None:
                dialog=keep_dialog(self.dialogs,TransferDialog(root,self,local_only=local_only))
                dialog.trainRequested.connect(lambda models:self.train(preferred=models))
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        except Exception as error:
            self.error(error)

    def open_density_check(self):
        from .learning_channel_validation_ui import CheckDialog
        try:
            root=self.need()
            dialog=next((w for w in self.dialogs if isinstance(w,CheckDialog) and w.root==root),None)
            if dialog is None:
                dialog=keep_dialog(self.dialogs,CheckDialog(root,self))
                dialog.changed.connect(lambda: self.refresh(force=True))
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        except Exception as error:
            self.error(error)

    def open_acquisitions(self):
        from .experiment_raw_ui import AcquisitionDialog
        try:
            root=self.need()
            dialog=next((w for w in self.dialogs if isinstance(w,AcquisitionDialog) and w.root==root),None)
            if dialog is None:
                dialog=keep_dialog(self.dialogs,AcquisitionDialog(root,self))
                dialog.changed.connect(lambda: self.refresh(force=True))
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        except Exception as error:
            self.error(error)

    def open_check_density(self):
        from .experiment_check_density_ui import CheckDensityDialog
        try:
            root = self.need()
            dialog = next((w for w in self.dialogs if isinstance(w, CheckDensityDialog) and w.root == root), None)
            if dialog is None:
                dialog = keep_dialog(self.dialogs, CheckDensityDialog(
                    root, self, open_full=lambda: self.open_when_ready(
                        'experiment_comparison_ui','ComparisonDialog',lambda:self.open_comparisons(full=True)),
                    open_model=lambda: self.open_when_ready(
                        'experiment_transfer_ui','TransferDialog',lambda:self.open_transfer_check(local_only=True)),
                ))
                self.registryChanged.connect(dialog.registry_updated)
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        except Exception as error:
            self.error(error)

    def open_comparisons(self,*,full=False):
        from .experiment_comparison_ui import ComparisonDialog
        try:
            root=self.need()
            dialog=next((w for w in self.dialogs if isinstance(w,ComparisonDialog) and w.root==root and w.full_mode==full),None)
            if dialog is None:
                dialog=keep_dialog(self.dialogs,ComparisonDialog(root,self,full=full))
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        except Exception as error:
            self.error(error)

    def open_common_z(self,*_):
        from .learning_z_ui import CommonZDialog
        try:
            dialog=keep_dialog(self.dialogs,CommonZDialog(self.need(),self));dialog.show();dialog.raise_()
            return dialog
        except Exception as error:self.error(error)

    def open_training_route(self,checked=False,*,project_id=None,preset=None,prefill=None):
        from .learning_route_ui import TrainingRouteWizard
        try:
            root=self.need()
            if project_id is None:
                current=self.projects.item(self.projects.currentRow(),0)
                project_id=current.data(Qt.UserRole) if current else None
            if project_id and self.value is not None and project_id not in self.value['projects']:
                self.status.setText(ui('Текущий проект ещё не подключён к эксперименту.'))
                return None
            dialog=keep_dialog(self.dialogs,TrainingRouteWizard(root,self,project_id=project_id,preset=preset,prefill=prefill))
            dialog.frozen.connect(lambda _:self.refresh(force=True))
            dialog.annotationRequested.connect(self.open_roster_task)
            dialog.show();dialog.raise_()
            return dialog
        except Exception as error:
            self.error(error)

    def open_roster_task(self,row):
        if self.value and row.get('experiment_id')==self.value['experiment_id'] and row['project_id'] in self.value['projects']:
            self.openTrainingTask.emit(self.value['projects'][row['project_id']]['directory'],row)
        else:self.status.setText(ui('Состав изменился. Откройте мастер нужного эксперимента заново.'))

    def open_channel_catalog(self):
        from .learning_catalog_versions_ui import Catalog
        try:
            root = self.need()
            dialog = next((w for w in self.dialogs if isinstance(w, Catalog) and w.root == root), None)
            if dialog is None:
                dialog = keep_dialog(self.dialogs, Catalog(root, self, remote_provider=self.provider))
                dialog.changed.connect(lambda: self.refresh(force=True))
                dialog.created.connect(self.open_created_run)
            dialog.show()
            dialog.raise_()
            return dialog
        except Exception as error:
            self.error(error)

    def open_dose_history(self):
        dialog=self.open_channel_catalog()
        if dialog:dialog.tabs.setCurrentWidget(dialog.history_panel)

    def set_root(self,root):
        require(self.task is None or getattr(self,'_applying_result',False),'EXPERIMENT_OPERATION_ACTIVE',ui('Сначала дождитесь сохранения операции исходного эксперимента.'))
        self.root=Path(root).resolve();self._request_generation+=1;self._revision=None;self.value=None;self.source_selection.clear()
        self.tabs.setEnabled(False);self.name.set_message(lambda: self.tr("Открывается выбранный эксперимент…"))
        for b in self.findChildren(QtWidgets.QPushButton):
            if b.property('requiresWritableExperiment'):b.setEnabled(False)
        QSettings('COMPASS','route-rebuild').setValue('experiment_manager_root',str(self.root));self.rootChanged.emit(str(self.root));self.refresh(force=True)

    def create_experiment(self):
        title,ok=QInputDialog.getText(self, self.tr("Новый эксперимент"), self.tr("Название"))
        if not ok or not title.strip():return
        directory=QFileDialog.getExistingDirectory(self, self.tr("Папка для нового эксперимента"))
        if directory:
            try:
                folder=Path(directory)/('experiment-'+join_text('', (c if c.isalnum() or c in '-_' else '_' for c in title)));E.create(folder,title,managed=True);self.set_root(folder)
            except Exception as error:self.error(error)

    def open_experiment(self):
        directory=QFileDialog.getExistingDirectory(self, self.tr("Открыть эксперимент"))
        if directory:
            try:self.set_root(directory)
            except Exception as error:self.error(error)

    def selected_project(self):
        self.need();row=self.projects.currentRow();require(row>=0,'EXPERIMENT_PROJECT_REQUIRED',ui('Выберите проект.'))
        return self.project_rows[row]

    def select_directory(self,directory):
        directory=str(Path(directory).expanduser().resolve())
        for i,project in enumerate(self.project_rows):
            if project['directory']==directory:self.projects.selectRow(i);self.projects.scrollToItem(self.projects.item(i,0));break

    def add_project(self):
        try:
            self.need();number=len(self.value['projects'])+1;directory=self.root/'projects'/('n'+str(number))
            while directory.exists():number+=1;directory=self.root/'projects'/('n'+str(number))
            dialog=AddProject(self,default_directory=directory,experiment=self.root,snapshot=self.value)
            if dialog.exec()==QDialog.Accepted:
                options=dict(condition=dialog.condition.text().strip() or None,timepoint=dialog.timepoint.text().strip() or None,environment=dialog.environment.currentData())
                root=self.root;path=dialog.directory.text();bio=dialog.bio.text()
                open_queue=dialog.show_queue.isChecked()
                self.work(lambda:E.add_project(root,path,bio,**options),
                          lambda value:self.project_registered(root,path,value,open_queue))
        except Exception as error:self.error(error)

    def project_registered(self,root,path,value,open_queue):
        if self.root!=root:
            return
        self._pending_directory=path
        if open_queue:
            directory=str(Path(path).expanduser().resolve())
            pid=next((p for p,r in value['projects'].items() if r['directory']==directory),None)
            self.open_onboarding(project_id=pid)

    def open_onboarding(self,*_,project_id=None):
        try:
            from .experiment_onboarding_ui import QueueDialog
            if project_id is None and self.projects.currentRow()>=0:
                project_id=self.selected_project()['project_id']
            keep_dialog(self.dialogs,QueueDialog(self.need(),self,project_id=project_id)).show()
        except Exception as error:self.error(error)

    def portable(self):
        try:
            from .experiment_portable_ui import PortableDialog
            dialog=keep_dialog(self.dialogs,PortableDialog(self.need(),self));dialog.openRoot.connect(self.set_root);dialog.show()
        except Exception as error:self.error(error)

    def add_current(self):
        try:
            self.need();require(self.context_provider,'EXPERIMENT_PROJECT_REQUIRED',ui('Сначала откройте проект COMPASS.'))
            context=self.context_provider();bio,ok=QInputDialog.getText(self,ui('Подключить проект'),ui('Постоянный биологический ID'))
            if ok:
                root=self.root;path=context['directory']
                self.work(lambda:E.add_project(root,path,bio),lambda value:self.project_registered(root,path,value,True))
        except Exception as error:self.error(error)

    def open_project(self):
        try:
            p=self.selected_project();self.openProject.emit(p['directory']);self.status.setText(ui('Открыт проект ')+p['title']+ui('. Подготовка и аннотация доступны в основном окне.'))
        except Exception as error:self.error(error)

    def open_project_analysis(self):
        try:
            from .project_analysis_ui import ProjectAnalysisDialog
            p=self.selected_project()
            dialog=ProjectAnalysisDialog(self.root,p['project_id'],self)
            keep_dialog(self.dialogs,dialog);dialog.show()
            return dialog
        except Exception as error:self.error(error)

    def open_measurement(self):
        try:
            from .experiment_measurement_ui import MeasurementDialog
            project=self.selected_project()
            dialog=MeasurementDialog(self.root,project['project_id'],self)
            keep_dialog(self.dialogs,dialog);dialog.show();return dialog
        except Exception as error:self.error(error)

    def relocate(self):
        try:
            p=self.selected_project();directory=QFileDialog.getExistingDirectory(self,ui('Новое расположение того же проекта'))
            if directory:E.relocate(self.root,p['project_id'],directory,expected_revision=self.value['revision']);self.refresh(force=True)
        except Exception as error:self.error(error)

    def archive(self):
        try:
            p=self.selected_project();E.archive(self.root,p['project_id'],not p['archived'],expected_revision=self.value['revision']);self.refresh(force=True)
        except Exception as error:self.error(error)

    def detach(self):
        try:
            p=self.selected_project();E.detach(self.root,p['project_id'],expected_revision=self.value['revision']);self.refresh(force=True)
        except Exception as error:self.error(error)

    def confirm_ids(self):
        try:
            self.need();ids=list(self.source_selection);require(ids,'LEARNING_REFERENCE',ui('Выберите редакции TRAIN/CHECK.'))
            answer=QMessageBox.question(self,ui('Объёмные ID GT'),ui('Подтвердите факт для выбранной GT: один ID обозначает один и тот же объект между приобретёнными Z, а весь core размечен. Совпадения чисел на разных слоях для этого недостаточно.'),QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
            if answer!=QMessageBox.Yes:return
            from .learning_data import confirm_volume_references
            root=self.root;self.work(lambda:confirm_volume_references(root,ids))
        except Exception as error:self.error(error)

    def ingest(self):
        try:
            p=self.selected_project()
            from .learning_catalog_ui import CatalogDialog
            locators=self.value.get('catalog',{}).get('locators',{}).get(p['project_id'],[])
            path=next((r['path'] for r in reversed(locators) if r['kind']=='SOURCES'),None)
            dialog=keep_dialog(self.dialogs,CatalogDialog(self.root,'SOURCES',self,project_id=p['project_id'],path=path))
            dialog.imported.connect(lambda _:self.refresh(force=True));dialog.show()
        except Exception as error:self.error(error)

    def source_details(self):
        try:
            rows=self.source_pager.record();require(rows,'CATALOG_SOURCE_REQUIRED',ui('Выберите TRAIN/CHECK.'))
            labels=[NAMES[s['target']] for s in rows]
            name,ok=QInputDialog.getItem(self,ui('Принятая W / GT'),ui('Канал'),labels,editable=False)
            if not ok:return
            from .learning_catalog_ui import RecordDialog
            keep_dialog(self.dialogs,RecordDialog(self.root,rows[display(labels).index(name)],self)).show()
        except Exception as error:self.error(error)

    def open_method_history(self):
        from .learning_method_provenance_ui import HistoryDialog
        if self.root is not None:
            keep_dialog(self.dialogs,HistoryDialog(self.root,self)).show()

    def model_details(self):
        try:
            m=self.model_pager.record();require(m,'CATALOG_MODEL_REQUIRED',ui('Выберите модель.'))
            from .learning_catalog_ui import RecordDialog
            keep_dialog(self.dialogs,RecordDialog(self.root,m,self)).show()
        except Exception as error:self.error(error)

    def ingested(self,value):
        text=ui('Добавлено редакций сцена/канал: ')+str(value['imported'])+'.'
        if value['missing']:text+=ui(' Ожидают входов: ')+str(len(value['missing']))+'. '+ join_text('; ', (str(r.get('scene',r['role']))+' · '+r['reason'] for r in value['missing'][:4]))
        self.status.setText(text)

    def phantoms(self):
        try:
            p=self.selected_project();require(p['environment']=='SYNTHETIC','LEARNING_SYN_ONLY',ui('Выберите виртуальный SYN-проект.'))
            from .learning_data import synthetic
            self.work(lambda:synthetic(self.root,p['project_id']),lambda v:self.status.setText(ui('SYN TRAIN/CHECK готовы. Реальных биологических n не добавлено.')))
        except Exception as error:self.error(error)

    def transfer_progress(self,payload):
        generation,value=payload
        if generation==self._request_generation and self.task is not None:
            self.status.setText(ui('Приём архива · ')+str(value.get('stage',ui('проверка')))+' · '+str(value.get('completed','—'))+' / '+str(value.get('total','—')))

    def metadata_progress(self,payload):
        generation,root,message=payload
        if generation==self._request_generation and root==self.root:self._metadata_phase=message

    def refresh(self,*_,force=False):
        if self.refresh_task is not None:
            self.metadata_note.setText(getattr(self,'_metadata_phase',ui('Чтение метаданных'))+' · '+str(int(time.monotonic()-self._metadata_started))+ui(' с · предыдущий снимок до завершения проверки.'))
            return
        if not self.root or self.task is not None:return
        root=self.root;generation=self._request_generation;self._metadata_started=time.monotonic();self._metadata_phase=ui('Чтение реестра эксперимента')
        self.metadata_note.setText(self._metadata_phase+'…')
        def read():
            result=self.metadata_client.request(root,lambda message:self.metadataProgress.emit((generation,root,message)))
            return result['manager'],result['comparison'],result['projects'],result['matrices'],result['runs'],result['model_metadata']
        task=Task(read,self);self.refresh_task=task
        def accepted(result):
            if self.root!=root or self._request_generation!=generation:return
            v,comparison,project_rows,self.matrices,self.run_views,model_info=result
            self._model_info_changed=model_info!=self.model_metadata;self.model_metadata=model_info
            self._accept_refresh(v,comparison,project_rows,force)
            self.metadata_note.setText(ui('Последний проверенный снимок · ')+time.strftime('%H:%M:%S')+ui(' · источники, вычисление и численные статусы показаны отдельно.'))
            if source_text(self.status).startswith('Готовность:'):self.status.setText(ui('Проверка обновлена. Расчёт, получение, проверка и численная готовность учитываются отдельно.'))
        task.done.connect(accepted);task.failed.connect(lambda e:self.status.setText(ui('Готовность: ')+diagnostic(e)) if self.root==root else None)
        def finished():
            if self.refresh_task is task:self.refresh_task=None
            task.deleteLater()
            if self.root!=root or generation!=self._request_generation:QTimer.singleShot(0,lambda:self.refresh(force=True))
        task.finished.connect(finished);task.start()

    def _accept_refresh(self,v,comparison,project_rows,force):
        try:
            self.tabs.setEnabled(self.task is None)
            if force or self._revision!=v['revision']:
                self.value=v;self._revision=v['revision'];self._refreshing=True
                for b in self.findChildren(QtWidgets.QPushButton):
                    if b.property('requiresWritableExperiment'):b.setEnabled(not v.get('_portable'))
                selectable={s['id'] for s in E.latest_sources(v) if s['role']!='TRAIN' or not v['projects'][E.canonical(v,s['project_id'])]['archived']}
                removed=len(self.source_selection-selectable);self.source_selection.intersection_update(selectable)
                if removed:self.status.setText(ui('Сняты устаревшие или архивные записи: ')+str(removed)+ui('. Новую редакцию TRAIN выберите явно.'))
                counts={env:sum(p['environment']==env for p in v['projects'].values()) for env in ('REAL','SYNTHETIC')}
                self.name.set_message(self.experiment_caption, v["title"], counts["REAL"], counts["SYNTHETIC"], v["expected_n"], v.get("_portable", False))
                self.project_rows=sorted(project_rows,key=lambda p:(p['biological_unit_id'].casefold(),p['project_id']));selected_id=self.projects.item(self.projects.currentRow(),0).data(Qt.UserRole) if self.projects.currentRow()>=0 and self.projects.item(self.projects.currentRow(),0) else None
                self.projects.setRowCount(len(self.project_rows))
                from . import experiment_comparison as C
                members=C.members(v,comparison)
                from .experiment_identity import assignment_text
                for i,p in enumerate(self.project_rows):
                    member=members[p['project_id']]
                    observations=sum(r['project_id']==p['project_id'] for r in v.get('_identities',{}).get('observations',{}).values()) or 1
                    values=[p['biological_unit_id'],p['title'],ui('Не заданы') if not member['values'] else assignment_text(comparison['design'],member['values']),observations,p['TRAIN'],p['CHECK'],{'AVAILABLE':ui('Подключён'),'ARCHIVED':ui('В архиве'),'ORIGIN_UNAVAILABLE':ui('Каталог недоступен')}.get(p['state'],p['state']),ui('Реальный') if p['environment']=='REAL' else ui('Виртуальный SYN')]
                    for j,x in enumerate(values):
                        item=QTableWidgetItem(text_value(x));item.setData(Qt.UserRole,p['project_id']);item.setToolTip(text_value(x)+'\nUUID: '+p['project_id']);self.projects.setItem(i,j,item)
                    if p['project_id']==selected_id:self.projects.selectRow(i)
                self.draw_sources()
                self.model_rows=sorted(v['models'].values(),key=lambda m:(m['run_id'],m['target'],m['id']),reverse=True)
                self.model_pager.set(self.model_rows)
                self._refreshing=False
            elif getattr(self,'_model_info_changed',False):self.model_pager.set(self.model_rows)
            if getattr(self,'_pending_directory',None):
                self.select_directory(self._pending_directory);self._pending_directory=None
            self.draw_runs();self.update_selection()
            self.registryChanged.emit(v)
            ready_items=[(p['title'],p['project_id']) for p in self.project_rows]
            if ready_items!=getattr(self,'_ready_items',None):
                selected=self.ready_project.currentData();self.ready_project.blockSignals(True);self.ready_project.clear()
                for title,pid in ready_items:self.ready_project.addItem(title,pid)
                index=self.ready_project.findData(selected)
                if index>=0:self.ready_project.setCurrentIndex(index)
                self.ready_project.blockSignals(False);self._ready_items=ready_items
            self.draw_readiness()
        except Exception as error:self._refreshing=False;self.status.setText(ui('Ошибка чтения эксперимента: ')+diagnostic(error))

    def select_ready_project(self):
        item=self.projects.item(self.projects.currentRow(),0)
        if item:
            index=self.ready_project.findData(item.data(Qt.UserRole))
            if index>=0:self.ready_project.setCurrentIndex(index)

    def draw_readiness(self,*_):
        from .experiment_readiness import LABELS,UI_STATES,UI_REASONS
        matrix=self.matrices.get(self.ready_project.currentData(),{})
        rows=matrix.get('targets',{}).get(self.ready_target.currentData(),matrix.get('capabilities',[]))
        signature=(self.ready_project.currentData(),self.ready_target.currentData(),rows)
        if getattr(self,'_readiness_rendered',None)==signature:return
        selected=self.ready_table.currentRow();old=getattr(self,'capability_rows',[])
        capability=old[selected]['capability'] if 0<=selected<len(old) else None
        self.capability_rows=rows;self._readiness_rendered=signature
        self.ready_table.blockSignals(True)
        self.ready_table.setRowCount(len(self.capability_rows))
        for i,c in enumerate(self.capability_rows):
            values=[LABELS[c['capability']],UI_STATES.get(c['state'],c['state']),*[c[k] if c[k] is not None else '—' for k in ('expected','compute','received','verified','numeric')],c['freshness'],join_text(', ', (UI_REASONS.get(r,r) for r in c['reasons']))]
            for j,value in enumerate(values):
                item=QTableWidgetItem(text_value(value));item.setToolTip(c['state']+' · '+join_text(', ', (c['reasons'])));self.ready_table.setItem(i,j,item)
            if c['capability']==capability:self.ready_table.selectRow(i)
        self.ready_table.blockSignals(False)
        if capability:self.show_readiness_evidence()
        else:self.ready_evidence.setPlainText(ui('Числа вычисления, получения, проверки и численной готовности независимы. «—» означает неизвестно. Откройте строку для доказательств и доступного действия.'))

    def show_readiness_evidence(self):
        import json
        i=self.ready_table.currentRow()
        if 0<=i<len(getattr(self,'capability_rows',[])):
            c=self.capability_rows[i]
            text=ui('Основания: ')+(join_text(', ', (c['reasons'])) or ui('Обязательные метаданные доступны'))+ui('\nАктуальность: ')+c['freshness']+ui('\nДействие: ')+str(c['action'])+ui('\nДоказательства:\n')+json.dumps(c['evidence'],ensure_ascii=False,indent=2)
            self.ready_evidence.setPlainText(text)

    def open_ready_stage(self):
        if (self.value or {}).get('_portable'):self.open_comparisons();return
        pid=self.ready_project.currentData()
        if pid and self.value:
            i=self.ready_table.currentRow();stage=self.capability_rows[i]['capability'] if 0<=i<len(self.capability_rows) else None
            if stage in ('QC','NUMERIC','PUBLICATION'):
                from .project_analysis_ui import ProjectAnalysisDialog
                dialog=ProjectAnalysisDialog(self.root,pid,self);keep_dialog(self.dialogs,dialog);dialog.show();return
            if stage in ('BINDING','NUMERIC','PUBLICATION') and not (Path(self.value['projects'][pid]['directory'])/'project.sqlite3').is_file():self.open_comparisons();return
            if stage:self.openStage.emit(self.value['projects'][pid]['directory'],stage)
            else:self.openProject.emit(self.value['projects'][pid]['directory'])

    def draw_sources(self):
        groups={}
        for s in E.latest_sources(self.value):
            if s['role']=='PROJECT':continue
            key=(*E.scene_key(self.value,s['project_id'],s['scene_id']),s['role']);groups.setdefault(key,[]).append(s)
        self.source_rows=sorted(groups.values(),key=lambda rows:(rows[0]['biological_unit_id'],rows[0]['role'],rows[0]['scene_id']))
        self.filter_sources()

    def source_cells(self,rows):
        first=rows[0];item=QTableWidgetItem()
        selectable=not(first['role']=='TRAIN' and self.value['projects'][E.canonical(self.value,first['project_id'])]['archived'])
        item.setFlags(Qt.ItemIsSelectable|(Qt.ItemIsEnabled|Qt.ItemIsUserCheckable if selectable else Qt.NoItemFlags))
        if not selectable:item.setToolTip(ui('TRAIN архивного проекта не включается в новый запуск. История моделей сохранена.'))
        item.setCheckState(Qt.Checked if any(s['id'] in self.source_selection for s in rows) else Qt.Unchecked)
        return [item,first['biological_unit_id'],first['scene_id'],first['role'],*[ui('Готов') if any(s['target']==t for s in rows) else ui('Нет GT') for t in TARGETS],max(s.get('registered_revision',0) for s in rows)]

    def filter_sources(self,*_):
        query=self.filter.text().casefold();role=self.role.currentData()
        self.source_pager.set([rows for rows in getattr(self,'source_rows',[]) if
            query in (rows[0]['biological_unit_id']+' '+rows[0]['scene_id']).casefold() and (not role or role==rows[0]['role'])])

    def source_changed(self,item):
        if self._refreshing or self.source_pager.rendering or item.column()!=0:return
        rows=self.source_pager.record(item.row()) or []
        for s in rows:
            if item.checkState()==Qt.Checked:self.source_selection.add(s['id'])
            else:self.source_selection.discard(s['id'])
        self.update_selection()

    def update_selection(self):
        if not self.value:return
        rows=[self.value['sources'][s] for s in self.source_selection if s in self.value['sources']]
        train={s['native_identity'] for s in rows if s['role']=='TRAIN'};check={s['native_identity'] for s in rows if s['role']=='CHECK'}
        self.selected_note.setText(ui('Выбрано: ')+str(len(train))+' TRAIN · '+str(len(check))+' CHECK · '+str(len({s['biological_unit_id'] for s in rows}))+' n')

    def select_train(self):
        for rows in self.source_pager.records:
            first=rows[0]
            if first['role']=='TRAIN' and not self.value['projects'][E.canonical(self.value,first['project_id'])]['archived']:
                self.source_selection.update(s['id'] for s in rows)
        self.source_pager.draw();self.update_selection()

    def clear_selection(self):
        self.source_selection.clear();self.source_pager.draw();self.update_selection()

    def train(self,checked=False,*,preferred=None):
        try:
            self.need();ids=[s for s in self.source_selection if self.value['sources'][s]['role']=='TRAIN']
            require(ids,'LEARNING_SOURCES',ui('Отметьте TRAIN текущего запуска во вкладке «Накопительный TRAIN / CHECK».'))
            first=self.value['sources'][ids[0]]
            parents=preferred or {};routes={self.value['models'][mid]['route'] for mid in parents.values()}
            require(len(routes)<=1,'LEARNING_ROUTE_INITIAL',ui('Выбранные исходные веса должны иметь один маршрут.'))
            return self.open_training_route(project_id=first['project_id'],preset='CUMULATIVE' if parents else 'JOINT_BASE',
                prefill=dict(source_ids=ids,parents=parents,route=next(iter(routes),'XY')))
        except Exception as error:self.error(error)

    def train_from_selected(self):
        m=self.model_pager.record()
        if m:
            preferred={r['target']:r['id'] for r in self.model_rows if r['run_id']==m['run_id'] and r['route']==m['route']}
            self.train(preferred=preferred)

    def import_models(self):
        try:
            from .learning_catalog_ui import CatalogDialog
            keep_dialog(self.dialogs,CatalogDialog(self.need(),'MODELS',self)).show()
        except Exception as error:self.error(error)

    def model_cells(self,m):
        info=self.model_metadata.get(m['id'],{})
        dose=ui('Неизвестно') if info.get('epochs') is None or info.get('updates') is None else str(info['epochs'])+' / '+str(info['updates'])
        replay=ui('Неизвестно') if info.get('replay') is None else ', '.join(info['replay']) or '—'
        scope=', '.join(info.get('gradient',[])) or '—'
        qualification=ui('Есть закреплённые комплекты: {0}',len(info.get('common_sets',[]))) if info.get('common_sets') else ui('Допуск отдельно по CHECK')
        return [NAMES[m['target']],label(m['route']),label(info.get('mode')),scope,replay,', '.join(info.get('ancestry',[])) or '—',
                dose,(m['parent_model_id'] or 'BASE')[:12],label(info.get('state',m['status']))+' · '+qualification,m['weights']['sha256'][:16]]

    def show_history(self):
        m=self.model_pager.record()
        if not m:
            if hasattr(self,'history'):self.history.clear()
            return
        rows=E.lineage(self.value,m['id']);info=self.model_metadata.get(m['id'],{})
        text='<h3>'+escape_text(NAMES[m['target']])+' · '+escape_text(label(m['route']))+'</h3>'
        if not info.get('history_known'):text+=ui('<p><b>История TRAIN подтверждена не полностью.</b> Совпадения названий недостаточно. Доступна фиксированная доза; адаптивная проверка требует исходной frozen W/GT либо старта от BASE.</p>')
        for r in rows:
            text+=ui('<p>Модель ')+html.escape(r['id'][:12])+' ← '+html.escape((r['parent_model_id'] or 'BASE')[:12])+ui('<br>Обучалась: ')+html.escape(', '.join(r['trained_biological_units']))+ui('<br>Последний запуск: ')+html.escape(r['run_id'])+'</p>'
        text+=ui('<p>В последнем шаге: ')+html.escape(', '.join(info.get('gradient',[])))+ui('<br>История использования при разработке: ')+html.escape(', '.join(info.get('ancestry',[])))+'</p>'
        text+=ui('<p>Эпохи / updates: {0} / {1}</p>',info.get('epochs') if info.get('epochs') is not None else '—',info.get('updates') if info.get('updates') is not None else '—')
        for key in info.get('common_sets',[]):
            common=self.value['common_sets'][key]
            text+=ui('<p><b>Общий замороженный комплект</b> ')+html.escape(key[:16])+ui(' · проектов ')+str(len(common['conditions']['project_ids']))+ui('<br>Измерения и биологическая приёмка учитываются отдельно.</p>')
        self.history.setHtml(text+ui('<p>История учитывается транзитивно. Уже виденный TRAIN не становится независимой проверкой.</p>'))

    def publish_common(self):
        try:
            m=self.model_pager.record();require(m,'LEARNING_COMMON',ui('Выберите модель нужного запуска.'));models={r['target']:r['id'] for r in self.model_rows if r['run_id']==m['run_id']}
            from .learning_common_ui import CommonDialog
            dialog=keep_dialog(self.dialogs,CommonDialog(self.root,models,self))
            if dialog.exec()==QDialog.Accepted:self.status.setText(ui('Общий комплект закреплён. Биологическая квалификация учитывается отдельно.'));self.refresh(force=True)
        except Exception as error:self.error(error)

    def apply_models(self):
        try:
            from .learning_application_ui import Wizard
            preferred={};selected=self.model_pager.record()
            if selected:
                preferred={r['target']:r['id'] for r in self.model_rows if r['run_id']==selected['run_id']}
            selected=[]
            try:selected=[self.selected_project()['project_id']]
            except Exception:pass
            dialog=keep_dialog(self.dialogs,Wizard(self.need(),self,snapshot=self.value,preferred=preferred,project_ids=selected,remote_provider=self.provider))
            dialog.created.connect(self.open_created_run);dialog.show()
        except Exception as error:self.error(error)

    def run_cells(self,view):
        row=view['row'];count=view.get('completed');total=view.get('total')
        total=total if total is not None else '—'
        summary=(ui('Исходные файлы недоступны') if count is None else
                 ui('{0} / {1} единиц',count,total) if row['mode']=='APPLICATION' else ui('{0} / {1} моделей',count,total))
        state=label(view['state'])
        if row['mode']!='APPLICATION' and view.get('phase') in ('CHECK','APPLY','PROJECT'):
            state=ui('Обучение: ')+state+' · '+label(view['phase'])+': '+label(view['phase_state'])
        return [row['run_id'][:8],label(row['route']),label(row.get('branch',row['mode'])),
                join_text(', ',(NAMES[t] for t in row['targets'])),state,summary]

    def draw_runs(self):
        self.run_rows=[view['row'] for view in self.run_views]
        key=[(v['row']['run_id'],v['state'],v.get('completed'),v.get('total'),v.get('phase'),v.get('phase_state')) for v in self.run_views]
        if key!=self._run_view_pin:
            self.run_pager.set(self.run_views);self._run_view_pin=key

    def open_created_run(self,path):
        self.refresh(force=True);self.tabs.setCurrentWidget(self.runs.parentWidget());self.show_run(path)

    def show_run(self,path,*,managed=None):
        from .learning_application import is_application
        if is_application(path):
            from .learning_application_ui import Monitor
            dialog=keep_dialog(self.dialogs,Monitor(path,self))
        elif managed or (managed is None and self.value and Path(path).name in self.value.get('catalog',{}).get('training_routes',{}).get('entries',{})):
            from .learning_route_execution_ui import RouteRunDialog
            dialog=keep_dialog(self.dialogs,RouteRunDialog(self.root,Path(path).name,self))
        else:dialog=keep_dialog(self.dialogs,RunDialog(path,self,provider=self.provider))
        dialog.show()

    def open_run(self):
        view=self.run_pager.record()
        if view:
            try:self.show_run(view['row']['path'],managed=view.get('managed'))
            except Exception as error:self.error(error)

    def check_selected(self):
        try:
            ids=[s for s in self.source_selection if self.value['sources'][s]['role']=='CHECK'];require(ids,'LEARNING_CHECK',ui('Отметьте CHECK.'))
            ready=[r for r in self.value['runs'].values() if (Path(r['path'])/'model-collection.json').exists()]
            require(ready,'LEARNING_CHECK',ui('Сначала получите финальную модель.'))
            labels=[r['run_id']+' · '+r['route'] for r in ready];chosen,ok=QInputDialog.getItem(self,ui('Проверить CHECK'),ui('Готовый запуск'),labels,editable=False)
            if not ok:return
            root=Path(ready[labels.index(chosen)]['path'])
            from .learning_results import add_check
            add_check(root,self.root,ids)
            from .learning_jobs import launch_check
            configuration=read_json(root/'remote-launch.json')['configuration_file'] if (root/'remote-launch.json').exists() else None
            launch_check(root,remote_configuration=configuration);self.show_run(root)
        except Exception as error:self.error(error)

    def open_offline(self):
        directory=QFileDialog.getExistingDirectory(self,ui('Каталог перенесённого результата'))
        if directory:
            try:self.show_run(directory)
            except Exception as error:self.error(error)

    def import_bundle(self):
        path=QFileDialog.getOpenFileName(self,ui('Переносимый эксперимент или применение'),filter='ZIP (*.zip)')[0]
        if not path:return
        folder=QFileDialog.getExistingDirectory(self,ui('Папка для полученного набора'))
        if not folder:return
        destination=Path(folder)/(Path(path).stem+'-restored')
        generation=self._request_generation+1
        def work():
            from .experiment_portable_process import execute
            return execute('IMPORT_BUNDLE',path=path,destination=destination,
                progress=lambda **value:self.transferProgress.emit((generation,value)))
        def accepted(value):
            if 'application' in value:
                self.show_run(value['application']);self.status.setText(ui('Применение открыто автономно. Эксперимент и прежние поколения не изменены.'));return
            self.set_root(value['experiment'])
            if 'run' in value:self.show_run(value['run'])
            self.status.setText(ui('Эксперимент открыт только для просмотра.') if 'run' not in value else ui('Эксперимент перенесён. Автоматического запуска обучения нет.'))
        self.work(work,accepted)

    def closeEvent(self,event):
        if self.refresh_task is not None:
            self.timer.stop();event.ignore();self.refresh_task.finished.connect(self.close);return
        if self.busy():event.ignore();self.status.setText(ui('Дождитесь завершения импорта, отправки или экспорта.'));return
        for dialog in list(self.dialogs):dialog.close()
        self.timer.stop();self.metadata_client.close();super().closeEvent(event)

    def reject(self):
        if self.busy():return
        for dialog in list(self.dialogs):dialog.close()
        self.timer.stop();self.metadata_client.close();super().reject()

    def busy(self):
        return bool(self.window_import is not None or self.refresh_task is not None or self.task and self.task.isRunning() or any(
            d.busy() if callable(getattr(d,'busy',None)) else bool(getattr(d,'task',None) and d.task.isRunning()) for d in self.dialogs))
