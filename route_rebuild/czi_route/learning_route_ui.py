"""Select, verify, freeze and then open the explicit training monitor."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QHeaderView
from .qt_text import (QDialog,QWidget,QLabel,QComboBox,QCheckBox,QSpinBox,QLineEdit,
    QFormLayout,QTableWidget,QTableWidgetItem,QTabWidget,QPlainTextEdit,QFileDialog,QPushButton)
from .ui_text import ui,join_text,diagnostic
from .core import TARGETS
from . import experiment_manager as E, learning_route as R, learning_roster
from .learning_ui import NAMES,button,keep_dialog
from .adaptive_ui import Task
from .branding import style_action
from .route_layout import fit_available
from .learning_gui_support import PageRows, bounded_header, language_bar, label, reason

PRESET_LABELS={
    'LOCAL_XY_ADAPTIVE':ui('Адаптивное XY одного проекта'),
    'LOCAL_XY_FIXED100':ui('Фиксированное XY одного проекта · 100 эпох'),
    'ORTHOGONAL_3D':ui('Обучение 3D · ортогональные сечения'),
    'CUMULATIVE':ui('Накопительное дообучение от прежних весов'),
    'JOINT_BASE':ui('Совместное обучение от BASE'),
    'ALL_BASE_FIXED100':ui('Все активные животные · BASE · 100 эпох'),
    'ALL_BASE_ADAPTIVE':ui('Все активные животные · BASE · адаптивное'),
    'HISTORICAL_3D_FIXED50':ui('Исторический 3D · 50 эпох'),
    'LEGACY_3D_ADAPTIVE':ui('Прежнее адаптивное 3D · два TRAIN'),
}
RECIPE_LABELS={R.XY:ui('Локальный XY 0.2'),R.MULTI:ui('Межпроектный рецепт 2.0 · равная доза n'),
    R.FIXED50:ui('Исторический P07/P08 0.4'),R.ADAPTIVE3D:ui('Прежний адаптивный P08 0.5')}
SCOPE_LABELS={'PROJECT':ui('Текущий проект'),'SELECTED':ui('Выбранные проекты'),'ALL_ACTIVE':ui('Все активные животные')}
MODES={'FIXED_100':ui('Фиксированное · 100 эпох'),'ADAPTIVE':ui('Адаптивное · до 100 эпох'),'FIXED_50':ui('Историческое · 50 эпох')}


def _combo(box,items,prefer=None):
    with QSignalBlocker(box):
        box.clear()
        for label,key in items:box.addItem(label,key)
        index=box.findData(prefer)
        box.setCurrentIndex(index if index>=0 else 0)


def _table(headers,stretch):
    table=QTableWidget(0,len(headers));table.verticalHeader().hide();table.setHorizontalHeaderLabels(headers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    bounded_header(table,stretch)
    return table


def _item(text, data=None):
    item=QTableWidgetItem(text if isinstance(text,str) else str(text))
    item.setToolTip(text if isinstance(text,str) else str(text))
    if data is not None:item.setData(Qt.UserRole,data)
    return item


def _check(checked,enabled=True):
    item=QTableWidgetItem('')
    item.setFlags(Qt.ItemIsSelectable|(Qt.ItemIsEnabled|Qt.ItemIsUserCheckable if enabled else Qt.NoItemFlags))
    item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
    return item


def _checked(item):
    return item is not None and item.checkState()==Qt.Checked


def _page(tabs,title):
    widget=QWidget();tabs.addTab(widget,title);return QVBoxLayout(widget)


class TrainingRouteWizard(QDialog):
    frozen=Signal(object)
    annotationRequested=Signal(object)
    reading=Signal(str)
    def __init__(self,experiment,parent=None,*,project_id=None,preset=None,prefill=None):
        super().__init__(parent)
        self.root=Path(experiment).resolve();self.focus=project_id
        self.value=None;self.meta_roster=None;self.current_preview=None;self.task=None;self._changing=False
        self.project_rows=[];self.source_rows=[];self.chosen_source_ids=set();self.saved_result=None;self.path_buttons={};self._eval_explicit=False;self.run_dialogs=[]
        self.prefill=prefill;self.train_index={};self.check_index={}
        self.setWindowTitle(ui('COMPASS · новый запуск обучения'));self.resize(1200,820)
        self.setObjectName('trainingRouteWizard')
        self.reading.connect(self.show_read_progress)
        outer=QVBoxLayout(self)
        self.language_selector=language_bar(self,outer)
        note=QLabel(ui('Выберите маршрут, состав и исходные веса. Сейчас создаётся точный неизменяемый план; обучение и CHECK не запускаются.'))
        note.setWordWrap(True);outer.addWidget(note)
        top=QHBoxLayout();outer.addLayout(top);self.caption=QLabel();top.addWidget(self.caption,1)
        self.refresh_button=button(ui('Обновить состав'),self.reload,top)
        saved_row=QHBoxLayout();outer.addLayout(saved_row)
        self.saved=QComboBox();self.saved.setObjectName('routeSavedPlans');self.saved.setMinimumContentsLength(20)
        self.saved.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon);saved_row.addWidget(self.saved,1)
        self.open_saved_button=button(ui('Открыть закреплённый план'),self.open_saved,saved_row)
        self.execution_button=button(ui('Калибровка и запуск'),self.open_execution,saved_row)
        self.execution_button.setObjectName('routeExecution');self.execution_button.setEnabled(False)
        self.check_revision_button=button(ui('Новая редакция CHECK'),self.revise_check,saved_row)
        self.check_revision_button.setObjectName('routeNewCheckRevision');self.check_revision_button.setEnabled(False)
        self.z_button=button(ui('Общая Z-калибровка…'),self.open_common_z,saved_row);self.z_button.setObjectName('routeCommonZ')
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        self._route_page(_page(self.tabs,ui('1 · Маршрут')),preset)
        self._membership_page(_page(self.tabs,ui('2 · Проекты и TRAIN')))
        self._initial_page(_page(self.tabs,ui('3 · Исходные веса')))
        self._calibration_page(_page(self.tabs,ui('4 · Профили и доза')))
        self._evaluation_page(_page(self.tabs,ui('5 · CHECK и применение')))
        self._execution_page(_page(self.tabs,ui('6 · Выполнение')))
        self._preview_page(_page(self.tabs,ui('7 · Подтверждение')))
        bottom=QHBoxLayout();outer.addLayout(bottom)
        self.back_button=button(ui('Назад'),lambda:self.navigate(-1),bottom)
        self.next_button=button(ui('Далее'),lambda:self.navigate(1),bottom)
        self.tabs.currentChanged.connect(self.navigation)
        self.preview_button=button(ui('Проверить план'),self.preflight,bottom);self.preview_button.setObjectName('routePreview')
        self.freeze_button=button(ui('Закрепить план без запуска'),self.freeze,bottom);self.freeze_button.setObjectName('routeFreeze')
        style_action(self.freeze_button,primary=True)
        self.freeze_button.setEnabled(False)
        self.freeze_start_button=button(ui('Закрепить и открыть запуск'),lambda:self.freeze(open_execution=True),bottom)
        self.freeze_start_button.setObjectName('routeFreezeAndOpen');self.freeze_start_button.setEnabled(False)
        style_action(self.freeze_start_button)
        bottom.addStretch(1)
        self.close_button=button(ui('Закрыть'),self.reject,bottom)
        self.status=QLabel();self.status.setWordWrap(True);self.status.setTextInteractionFlags(Qt.TextSelectableByMouse);outer.addWidget(self.status)
        self._connect();self.navigation()
        fit_available(self,1200,820)
        self.reload()

    def _route_page(self,layout,preset):
        form=QFormLayout();layout.addLayout(form)
        self.preset=QComboBox();self.preset.setObjectName('routePreset')
        _combo(self.preset,[(PRESET_LABELS[key],key) for key in R.PRESETS],preset or 'LOCAL_XY_ADAPTIVE')
        form.addRow(ui('Маршрут обучения'),self.preset)
        self.environment=QComboBox();self.environment.setObjectName('routeEnvironment')
        _combo(self.environment,[(ui('Реальные данные'),'REAL'),(ui('Синтетика'),'SYNTHETIC')])
        form.addRow(ui('Тип данных'),self.environment)
        self.route=QComboBox();_combo(self.route,[('XY','XY'),(ui('3D · ортогональные сечения'),'ORTHOGONAL')])
        form.addRow(ui('Геометрия обучения'),self.route)
        self.mode=QComboBox();_combo(self.mode,[(v,k) for k,v in MODES.items()])
        form.addRow(ui('Режим'),self.mode)
        self.scope=QComboBox();_combo(self.scope,[(v,k) for k,v in SCOPE_LABELS.items()])
        form.addRow(ui('Состав обучения'),self.scope)
        self.current=QComboBox();form.addRow(ui('Текущий проект'),self.current)
        self.recipe_note=QLabel();self.recipe_note.setWordWrap(True);layout.addWidget(self.recipe_note)
        row=QHBoxLayout();layout.addLayout(row);row.addWidget(QLabel(ui('Каналы')))
        self.channels={}
        for t in TARGETS:
            b=QCheckBox(NAMES[t]);b.setChecked(True);self.channels[t]=b;row.addWidget(b)
        row.addStretch(1)
        note=QLabel(ui('Локальный XY сохраняет 9 обновлений на внутреннюю эпоху и 18 на финальную. Межпроектный рецепт распределяет дозу поровну между биологическими n. Выбор всех активных животных не исключает неготовые проекты.'))
        note.setWordWrap(True);layout.addWidget(note);layout.addStretch(1)

    def _membership_page(self,layout):
        self.membership_note=QLabel();self.membership_note.setWordWrap(True);layout.addWidget(self.membership_note)
        channels=['AF488','AF647','DAPI']
        self.projects=_table([ui('Проект / n'),ui('Текущий TRAIN'),*channels,
            *[ui('Replay')+' '+name for name in channels]],0)
        self.projects.setObjectName('routeProjects');layout.addWidget(self.projects,2)
        self.explicit=QCheckBox(ui('Явно выбрать поднабор отдельных TRAIN вместо полного состава'))
        self.explicit.setObjectName('routeExplicitSources');layout.addWidget(self.explicit)
        self.sources=_table([ui('В составе'),ui('Проект / n'),ui('Стек'),ui('Канал'),ui('Состояние'),'SHA-256'],2)
        self.sources.setObjectName('routeSources');layout.addWidget(self.sources,3)
        self.source_pager=PageRows(self.sources,layout,key=self.roster_key,cells=self.source_cells)
        self.train_task_button=button(ui('Открыть разметку выбранного TRAIN'),lambda:self.open_task(self.source_pager),layout)

    def _initial_page(self,layout):
        note=QLabel(ui('Один точный источник весов для каждого выбранного канала. В режиме от BASE прежние модели не используются. Replay добавляет только явно выбранные прежние TRAIN.'))
        note.setWordWrap(True);layout.addWidget(note)
        form=QFormLayout();layout.addLayout(form);self.parents={}
        for t in TARGETS:
            box=QComboBox();box.setObjectName('routeParent_'+t);self.parents[t]=box;form.addRow(NAMES[t],box)
        self.ancestry=QPlainTextEdit();self.ancestry.setReadOnly(True);layout.addWidget(self.ancestry,1)
        button(ui('Импортировать сохранённые модели…'),self.import_models,layout)

    def _path_row(self,form,title,name,placeholder=''):
        edit=QLineEdit();edit.setObjectName(name);edit.setPlaceholderText(placeholder)
        row=QHBoxLayout();row.addWidget(edit,1)
        self.path_buttons[edit]=button(ui('Выбрать…'),lambda _=False,e=edit:self.pick(e),row)
        form.addRow(title,row);return edit

    def _calibration_page(self,layout):
        form=QFormLayout();layout.addLayout(form)
        self.seed=QSpinBox();self.seed.setRange(0,2**31-4097);self.seed.setValue(42);form.addRow('Seed',self.seed)
        self.base=self._path_row(form,ui('Исходные cpsam_v2 веса'),'routeBase',ui('По умолчанию закреплённый файл BASE'))
        self.legacy_input=self._path_row(form,ui('Исходный пакет старого рецепта'),'routeLegacyInput',ui('Из текущего проекта или проверенного каталога TRAIN'))
        self.legacy_profile=self._path_row(form,ui('Сохранённый TRAIN-профиль 3D'),'routeLegacyProfile')
        self.calibration_note=QLabel(ui('Сначала проверка плана по TRAIN. Нормирование W и профиль вычисляются в закреплённом запуске до первого обновления весов. CHECK не читается.'))
        self.calibration_note.setWordWrap(True);layout.addWidget(self.calibration_note)
        self.calibration_dose=QPlainTextEdit();self.calibration_dose.setReadOnly(True);layout.addWidget(self.calibration_dose,1)

    def _execution_page(self,layout):
        form=QFormLayout();layout.addLayout(form)
        self.place=QComboBox();_combo(self.place,[(ui('Локальная Ubuntu'),'LOCAL'),(ui('Удалённый сервер'),'REMOTE')])
        form.addRow(ui('Место выполнения'),self.place)
        self.server=QComboBox()
        _combo(self.server,[(ui('Проверить при допуске выполнения'),None)])
        form.addRow(ui('Профиль сервера'),self.server)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24);form.addRow(ui('Лимит задания, часов'),self.hours)
        self.resource_note=QLabel(ui('Память, диск и совместимость исполнителя проверяются до допуска. Скорость и ETA неизвестны до фактического измерения.'))
        self.resource_note.setWordWrap(True);layout.addWidget(self.resource_note)
        self.execution_detail=QPlainTextEdit();self.execution_detail.setReadOnly(True);layout.addWidget(self.execution_detail,1)

    def _evaluation_page(self,layout):
        form=QFormLayout();layout.addLayout(form)
        from .learning_workflow import SCOPES
        self.check_scope=QComboBox();_combo(self.check_scope,list(zip(
            [ui('TRAIN и история + проекты применения'),ui('TRAIN и история'),ui('Проекты применения'),ui('Явно выбранные CHECK-проекты')],SCOPES)))
        form.addRow(ui('Область CHECK'),self.check_scope)
        self.evaluation_projects=_table([ui('Проект / n'),ui('CHECK'),ui('Применение'),ui('Готовые CHECK'),ui('Почему удержано')],0)
        self.evaluation_projects.setObjectName('routeEvaluationProjects');layout.addWidget(self.evaluation_projects,1)
        self.check_arm_note=QLabel(ui('После получения модели: BASE / PARENT / CHILD и дополнительные совместимые модели. Точные веса, общий Z и опора CORE/CONTEXT закрепляются перед CHECK, независимо от обучения.'))
        self.check_arm_note.setWordWrap(True);layout.addWidget(self.check_arm_note)
        note=QLabel(ui('CHECK доступен только как состав и метаданные. Его файлы и качество здесь не рассчитываются. Профили fit-side, ресурсы и отправка будут проверены на этапе выполнения.'))
        note.setWordWrap(True);layout.addWidget(note)
        self.check_preview_rows=_table([ui('Проект / n'),ui('Стек'),ui('Канал'),ui('CHECK · состояние')],3)
        layout.addWidget(self.check_preview_rows,2)
        self.eval_pager=PageRows(self.check_preview_rows,layout,key=self.roster_key,cells=self.check_cells)
        button(ui('Открыть разметку выбранного CHECK'),lambda:self.open_task(self.eval_pager),layout)

    def _preview_page(self,layout):
        self.summary=QLabel();self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.dose=_table([ui('Канал'),ui('Текущие n'),'TRAIN',ui('Обновлений / эпоху'),
            ui('Поиск, максимум'),ui('Финал, максимум'),ui('Исходные веса')],6)
        self.dose.setObjectName('routeDose');self.dose.setMaximumHeight(132);layout.addWidget(self.dose)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setObjectName('routePreviewDetail');layout.addWidget(self.details,2)
        self.check_summary=QLabel();layout.addWidget(self.check_summary)
        self.check_rows=_table([ui('Проект / n'),ui('Стек'),ui('Канал'),ui('CHECK · состояние')],3)
        layout.addWidget(self.check_rows,1)
        self.check_pager=PageRows(self.check_rows,layout,key=self.roster_key,cells=self.check_cells)

    def _connect(self):
        self.preset.currentIndexChanged.connect(self.preset_changed)
        self.environment.currentIndexChanged.connect(self.environment_changed)
        self.scope.currentIndexChanged.connect(self.scope_changed)
        self.current.currentIndexChanged.connect(self.scope_changed)
        self.route.currentIndexChanged.connect(self.route_changed)
        self.mode.currentIndexChanged.connect(self.invalidate)
        for b in self.channels.values():b.toggled.connect(self.channel_changed)
        for box in self.parents.values():box.currentIndexChanged.connect(self.parents_changed)
        self.projects.itemChanged.connect(self.membership_changed)
        self.explicit.toggled.connect(self.explicit_changed)
        self.sources.itemChanged.connect(self.source_changed)
        for w in (self.seed,self.hours):w.valueChanged.connect(self.invalidate)
        for w in (self.base,self.legacy_input,self.legacy_profile):w.textChanged.connect(self.invalidate)
        for w in (self.place,self.server,self.check_scope):w.currentIndexChanged.connect(self.settings_changed)
        self.evaluation_projects.itemChanged.connect(self.evaluation_changed)
        self.saved.currentIndexChanged.connect(self.saved_selection_changed)

    def navigate(self,step):
        if not self.busy():self.tabs.setCurrentIndex(max(0,min(self.tabs.count()-1,self.tabs.currentIndex()+step)))

    def navigation(self,*_):
        self.back_button.setEnabled(not self.busy() and self.tabs.currentIndex()>0)
        self.next_button.setEnabled(not self.busy() and self.tabs.currentIndex()+1<self.tabs.count())

    @staticmethod
    def roster_key(row):
        return (row['project_id'],row.get('scene_id',row['label']),row['target'])

    def source_cells(self,row):
        ready=bool(row['source_id']) and not row['reasons']
        check=_check(ready and row['source_id'] in self.chosen_source_ids,self.explicit.isChecked() and ready)
        return (check,row['biological_unit_id'],row['label'],NAMES[row['target']],self.roster_state(row),(row['data_sha256'] or '—')[:12])

    def roster_state(self,row):
        return join_text(' · ',(reason(x) for x in row['reasons'])) if row['reasons'] else ui('Пустая GT · просмотрена') if row.get('reference_state')=='VALID_EMPTY' else ui('GT в каталоге')

    def check_cells(self,row):
        return (row['biological_unit_id'],row['label'],NAMES[row['target']],self.roster_state(row))

    def selection_status(self,initial=False):
        unavailable=self.chosen_source_ids-{r['source_id'] for r in self.source_rows if not r['reasons']}
        if self.explicit.isChecked() and unavailable:
            self.status.setText(ui('Выбранные TRAIN недоступны: {0}. Снимите явный поднабор и выберите заново; план удержан.',len(unavailable)))
        else:self.status.setText(ui('Выберите маршрут и проверьте план.') if initial else ui('Состав обновлён. Проверьте выбор TRAIN и исходных весов заново.'))

    def source_changed(self,item):
        if self._changing or self.source_pager.rendering or item.column()!=0:return
        row=self.source_pager.record(item.row())
        if row and row['source_id']:
            if _checked(item):self.chosen_source_ids.add(row['source_id'])
            else:self.chosen_source_ids.discard(row['source_id'])
        self.invalidate()

    def open_task(self,pager):
        row=pager.record()
        if row:
            self.status.setText(ui('Открывается проект выбранной задачи…'))
            self.annotationRequested.emit(dict(row,experiment_id=self.value['experiment_id']))

    def import_models(self):
        from .learning_catalog_ui import CatalogDialog
        d=keep_dialog(self.run_dialogs,CatalogDialog(self.root,'MODELS',self))
        d.imported.connect(lambda *_:self.reload());d.show()

    def show_read_progress(self,stage):
        if self.busy():
            self.status.setText(ui('Проверка и чтение данных…')+' · '+stage)

    def busy(self):return self.task is not None

    def work(self,fn,done):
        if self.busy():return
        self.tabs.setEnabled(False)
        for b in (self.preview_button,self.freeze_button,self.freeze_start_button,self.refresh_button,self.open_saved_button,self.execution_button,self.check_revision_button,self.close_button,self.saved):b.setEnabled(False)
        self.status.setText(ui('Проверка и чтение данных…'))
        self.back_button.setEnabled(False);self.next_button.setEnabled(False)
        task=Task(fn,self);self.task=task;answers=[];errors=[]
        task.done.connect(answers.append);task.failed.connect(errors.append)
        def complete():
            self.task=None;task.deleteLater();self.tabs.setEnabled(True)
            for b in (self.preview_button,self.refresh_button,self.open_saved_button,self.close_button,self.saved):b.setEnabled(True)
            self.freeze_button.setEnabled(False);self.freeze_start_button.setEnabled(False)
            try:
                if errors:self.status.setText(diagnostic(errors[0]))
                elif answers:done(answers[0])
            except Exception as error:self.status.setText(diagnostic(error))
            self.execution_button.setEnabled(self.saved_result is not None);self.open_saved_button.setEnabled(self.saved.currentData() is not None);self.navigation()
        task.finished.connect(complete);task.start()

    def reload(self,*_):
        if self.busy():return
        initial=self.value is None;env=self.environment.currentData();current=self.current.currentData()
        explicit=self.explicit.isChecked()
        source_ids=set(self.chosen_source_ids);server=self.server.currentData()
        self.invalidate()
        def load():
            from .experiment_metadata import read_wizard,model_metadata
            value=E.read(self.root)
            if any(p['environment']=='REAL' for p in value['projects'].values()):
                result=read_wizard(self.root,value,progress=self.reading.emit)
                roster,check,models=result['TRAIN'],result['CHECK'],result['models']
            else:
                roster=learning_roster.resolve(self.root,value,'TRAIN',verify=False)
                check=learning_roster.resolve(self.root,value,'CHECK',verify=False)
                models=model_metadata(self.root,value)
            from collections import defaultdict
            grouped={}
            for key,data in [('TRAIN',roster),('CHECK',check)]:
                index=defaultdict(list)
                for r in data['rows']:
                    if r['declared']:index[(r['project_id'],r['target'])].append(r)
                grouped[key]=dict(index)
            from .server_setup import saved_profiles
            profiles=[(cfg.get('name',path.parent.name),str(path)) for path,cfg in saved_profiles()]
            return value,roster,check,grouped,profiles,models
        def loaded(result):
            value,roster,self.check_roster,groups,profiles,self.model_metadata=result
            self.train_index,self.check_index=groups['TRAIN'],groups['CHECK']
            _combo(self.server,[(ui('Проверить при допуске выполнения'),None)]+profiles,server)
            if self.focus is not None and self.focus not in value['projects']:
                self.status.setText(ui('Текущий проект ещё не подключён к эксперименту.'))
                return
            self.value,self.meta_roster=value,roster
            chosen_env=env
            if initial:
                if self.prefill and self.prefill.get('environment') in ('REAL','SYNTHETIC'):
                    chosen_env=self.prefill['environment']
                elif self.focus in value['projects']:
                    pid=E.canonical(value,self.focus);chosen_env=value['projects'][pid]['environment']
                else:
                    chosen_env='REAL' if any(p['environment']=='REAL' and not p['archived'] for p in value['projects'].values()) else 'SYNTHETIC'
            self._changing=True
            self.environment.setCurrentIndex(self.environment.findData(chosen_env))
            self._changing=False
            self.caption.setText(self.value['title']+ui(' · редакция ')+str(self.value['revision']))
            if initial:
                self.environment_changed()
                if self.prefill:self.apply_prefill(self.prefill);self.prefill=None
            else:
                self.populate_current(current,strict=True)
                self.populate_projects(reset=False)
                self.populate_parents(reset=False)
                if explicit and self.explicit.isEnabled():
                    self.explicit.setChecked(True)
                    self.chosen_source_ids=source_ids  # stale selection is held by preview, never silently reduced
                    self.source_pager.draw()
                self.settings_changed()
            self.refresh_saved()
            self.selection_status(initial)
        self.work(load,loaded)

    def refresh_saved(self,prefer=None):
        entries=R.index(self.value)['entries'] if self.value else {}
        _combo(self.saved,[(ui('Закреплённые планы'),None)]+
            [(RECIPE_LABELS[x['effective_engine']]+' · '+x['training_signature'][:12]+' · '+op[:8],op)
             for op,x in sorted(entries.items(),reverse=True)],prefer)
        self.open_saved_button.setEnabled(self.saved.currentData() is not None)

    def selected_targets(self):return [t for t,b in self.channels.items() if b.isChecked()]
    def preset_key(self):return self.preset.currentData()
    def recipe_key(self):return R.RULES[self.preset_key()][0]

    def populate_current(self,prefer,*,strict=False):
        env=self.environment.currentData()
        items=[(p['biological_unit_id']+' · '+p['title'],pid) for pid,p in
            sorted(self.value['projects'].items(),key=lambda x:(x[1]['biological_unit_id'],x[0]))
            if not p['archived'] and p['environment']==env]
        self._changing=True;_combo(self.current,items,prefer)
        if strict and prefer is not None and self.current.findData(prefer)<0:self.current.setCurrentIndex(-1)
        self._changing=False

    def environment_changed(self,*_):
        if self._changing or self.value is None:return
        self.populate_current(E.canonical(self.value,self.focus) if self.focus in self.value['projects'] else self.current.currentData())
        self.preset_changed()

    def preset_changed(self,*_):
        if self._changing or self.value is None:return
        recipe,route,mode,scope,initial=R.RULES[self.preset_key()]
        self._changing=True
        self.route.setCurrentIndex(self.route.findData(route or 'XY'));self.route.setEnabled(route is None)
        modes=[(v,k) for k,v in MODES.items() if k!='FIXED_50' or mode=='FIXED_50']
        _combo(self.mode,modes,mode or 'FIXED_100');self.mode.setEnabled(mode is None)
        self.scope.setCurrentIndex(self.scope.findData(scope or ('PROJECT' if self.current.currentData() else 'SELECTED')));self.scope.setEnabled(scope is None)
        for b in self.channels.values():b.setEnabled(recipe not in (R.FIXED50,R.ADAPTIVE3D))
        if recipe in (R.FIXED50,R.ADAPTIVE3D):
            for b in self.channels.values():b.setChecked(True)
        self.explicit.setChecked(False);self._eval_explicit=False
        if recipe==R.FIXED50:self.hours.setValue(168)
        elif not self.hours.isEnabled():self.hours.setValue(24)
        self.hours.setEnabled(recipe!=R.FIXED50)
        self.recipe_note.setText(RECIPE_LABELS[recipe])
        self._changing=False
        self.populate_projects(reset=True)
        self.populate_parents(reset=True)
        self.settings_changed()
        self.invalidate()

    def scope_changed(self,*_):
        if self._changing or self.value is None:return
        self.populate_projects(reset=False);self.invalidate()

    def route_changed(self,*_):
        if self._changing or self.value is None:return
        self.populate_parents(reset=True);self.invalidate()

    def channel_changed(self,*_):
        if self._changing or self.value is None:return
        self.populate_projects(reset=False);self.populate_parents(reset=False);self.invalidate()

    def populate_projects(self,*,reset):
        env=self.environment.currentData();scope=self.scope.currentData();current=self.current.currentData()
        old={pid:[_checked(self.projects.item(i,j)) for j in (1,5,6,7)] for i,pid in enumerate(self.project_rows)}
        prior_eval={self.evaluation_projects.item(i,0).data(Qt.UserRole):
                    (_checked(self.evaluation_projects.item(i,1)),_checked(self.evaluation_projects.item(i,2)))
                    for i in range(self.evaluation_projects.rowCount()) if self.evaluation_projects.item(i,0)}
        roster=self.meta_roster['rows'];self.project_rows=[pid for pid,p in sorted(self.value['projects'].items(),key=lambda x:(x[1]['biological_unit_id'],x[0]))
            if not p['archived'] and p['environment']==env]
        self._changing=True
        self.projects.setRowCount(len(self.project_rows))
        self.evaluation_projects.setRowCount(len(self.project_rows))
        for i,pid in enumerate(self.project_rows):
            p=self.value['projects'][pid];title=p['biological_unit_id']+' · '+p['title']
            use=(scope=='ALL_ACTIVE' or (pid==current if scope=='PROJECT' or reset or pid not in old else old[pid][0]))
            self.projects.setItem(i,0,_item(title,pid));self.projects.setItem(i,1,_check(use,scope=='SELECTED'))
            for j,t in enumerate(TARGETS):
                seats=self.train_index.get((pid,t),[])
                ready=sum(bool(r['source_id']) and not r['reasons'] for r in seats)
                self.projects.setItem(i,2+j,_item(f'{ready}/{len(seats)}' if seats else '—'))
                permitted=self.preset_key()=='CUMULATIVE' and not use and t in self.selected_targets()
                self.projects.setItem(i,5+j,_check(permitted and not reset and pid in old and old[pid][j+1],permitted))
            self.evaluation_projects.setItem(i,0,_item(title,pid))
            flags=prior_eval.get(pid,(False,False)) if self._eval_explicit and not reset else (use,use)
            self.evaluation_projects.setItem(i,1,_check(flags[0]))
            self.evaluation_projects.setItem(i,2,_check(flags[1]))
            check_rows=[r for t in self.selected_targets() for r in self.check_index.get((pid,t),[])]
            good=sum(bool(r['source_id']) and not r['reasons'] for r in check_rows)
            self.evaluation_projects.setItem(i,3,_item(f'{good}/{len(check_rows)}' if check_rows else '—'))
            self.evaluation_projects.setItem(i,4,_item(join_text(' · ',(reason(x) for x in sorted({q for r in check_rows for q in r['reasons']}))) if check_rows else label('WAIT_CHECK_ROSTER')))
        self.current.setEnabled(scope=='PROJECT')
        self.explicit.setChecked(False)
        self.explicit.setEnabled(self.recipe_key()==R.MULTI and scope!='ALL_ACTIVE')
        self._changing=False;self.populate_sources();self.update_check_preview()
        self.membership_note.setText(ui('Все объявленные TRAIN выбранных каналов входят в план по умолчанию. Неготовые единицы не скрываются.'))

    def _selected(self):
        return [pid for i,pid in enumerate(self.project_rows) if _checked(self.projects.item(i,1))]
    def _replay(self,t):
        return [pid for i,pid in enumerate(self.project_rows) if _checked(self.projects.item(i,5+TARGETS.index(t)))]

    def membership_changed(self,*_):
        if self._changing:return
        self._changing=True
        for i,pid in enumerate(self.project_rows):
            use=_checked(self.projects.item(i,1))
            if not self._eval_explicit:
                for col in (1,2):self.evaluation_projects.item(i,col).setCheckState(Qt.Checked if use else Qt.Unchecked)
            for j,t in enumerate(TARGETS):
                item=self.projects.item(i,5+j);enabled=self.preset_key()=='CUMULATIVE' and not use and t in self.selected_targets()
                item.setFlags(Qt.ItemIsSelectable|(Qt.ItemIsEnabled|Qt.ItemIsUserCheckable if enabled else Qt.NoItemFlags))
                if not enabled:item.setCheckState(Qt.Unchecked)
        self.explicit.setChecked(False);self._changing=False
        self.populate_sources();self.update_check_preview();self.invalidate()

    def evaluation_changed(self,*_):
        if self._changing:return
        self._eval_explicit=True;self.update_check_preview();self.invalidate()

    def saved_selection_changed(self,*_):
        self.open_saved_button.setEnabled(not self.busy() and self.saved.currentData() is not None)
        if self.saved_result and self.saved.currentData()!=self.saved_result['intent']['operation_id']:
            self.invalidate()

    def explicit_changed(self,*_):
        if self._changing:return
        self.populate_sources();self.invalidate()

    def populate_sources(self):
        ids=set(self._selected());ts=self.selected_targets()
        participants={t:ids|set(self._replay(t)) for t in ts}
        self.source_rows=sorted((r for t in ts for pid in participants[t]
            for r in self.train_index.get((pid,t),[])),key=lambda r:(r['biological_unit_id'],r['label'],TARGETS.index(r['target'])))
        self.chosen_source_ids={r['source_id'] for r in self.source_rows if r['source_id'] and not r['reasons']}
        self.source_pager.set(self.source_rows)

    def update_check_preview(self):
        selected={pid for i,pid in enumerate(self.project_rows) if _checked(self.evaluation_projects.item(i,1))}
        # This table is the explicit project selection. The full scope including
        # ancestry is resolved in preflight and shown in step seven.
        rows=sorted((r for pid in selected for t in self.selected_targets()
            for r in self.check_index.get((pid,t),[])),key=lambda r:(r['biological_unit_id'],r['label'],TARGETS.index(r['target'])))
        self.eval_pager.set(rows)

    def apply_prefill(self,prefill):
        ids=set(prefill.get('source_ids',[]));parents=prefill.get('parents',{})
        rows=[r for r in self.meta_roster['rows'] if r['source_id'] in ids]
        targets=set(prefill.get('targets') or [r['target'] for r in rows] or self.selected_targets())
        self._changing=True
        for t,b in self.channels.items():b.setChecked(t in targets)
        self.scope.setCurrentIndex(self.scope.findData('SELECTED'))
        if prefill.get('route'):self.route.setCurrentIndex(self.route.findData(prefill['route']))
        self._changing=False
        self.populate_projects(reset=True);self.populate_parents(reset=True)
        pids={r['project_id'] for r in rows}
        self._changing=True
        for i,pid in enumerate(self.project_rows):self.projects.item(i,1).setCheckState(Qt.Checked if pid in pids else Qt.Unchecked)
        for t,box in self.parents.items():
            i=box.findData(parents.get(t))
            if i>=0:box.setCurrentIndex(i)
            elif parents.get(t):
                box.addItem(ui('Исходная модель недоступна · ')+parents[t][:12],parents[t]);box.setCurrentIndex(box.count()-1)
        self._changing=False
        self.membership_changed();self.parents_changed()
        if ids:
            self.explicit.setChecked(True)
            self.chosen_source_ids=ids  # retain explicit source identities, including stale ones
            self.source_pager.draw()
        self.invalidate()

    def populate_parents(self,*,reset):
        policy=R.RULES[self.preset_key()][4];env=self.environment.currentData();route=self.route.currentData()
        self._changing=True
        for t,box in self.parents.items():
            before=None if reset else box.currentData()
            items=[(ui('BASE · исходные cpsam_v2'),None)] if policy!='PARENT' else [(ui('Выберите проверенную модель'),None)]
            if policy!='BASE':
                items.extend((m['weights']['sha256'][:12]+' · '+', '.join(m['trained_biological_units'])+' · '+mid[:10],mid)
                    for mid,m in sorted(self.value['models'].items())
                    if m['target']==t and m['route']==route and m['data_environment']==env and m['status']=='FINAL_MODEL_READY'
                    and m['model_engine']==('ANALYTICAL' if env=='SYNTHETIC' else 'FULL_CPSAM')
                    and (env!='SYNTHETIC' or m['model_kind']=='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM'))
            if before and not any(key==before for _,key in items):items.append((ui('Исходная модель недоступна · ')+before[:12],before))
            _combo(box,items,before);box.setEnabled(policy!='BASE' and t in self.selected_targets())
        self._changing=False;self.parents_changed()

    def parents_changed(self,*_):
        if self._changing or self.value is None:return
        lines=[]
        for t in self.selected_targets():
            mid=self.parents[t].currentData()
            if not mid:lines.append(NAMES[t]+' · BASE' if R.RULES[self.preset_key()][4]!='PARENT' else NAMES[t]+' · '+ui('Ожидается выпуск канала'));continue
            m=self.value['models'].get(mid)
            if not m:lines.append(NAMES[t]+' · '+ui('Исходная модель недоступна · ')+mid);continue
            try:history=E.exposures(self.value,mid)
            except Exception as error:
                lines.append(NAMES[t]+' · '+diagnostic(error));continue
            lines.append(NAMES[t]+' · '+m['weights']['sha256']+'\n'+'Model ID: '+mid+'\n'+ui('Животные в истории весов: ')+', '.join(history['biological_units'])+'\n'+
                ui('Предшественник: ')+(m['parent_model_id'] or 'BASE')+' · '+label('KNOWN' if history['history_known'] else 'ANCESTRY_UNKNOWN')+
                '\n'+ui('Эпохи / updates: {0} / {1}',(self.model_metadata.get(mid,{}).get('epochs') if self.model_metadata.get(mid,{}).get('epochs') is not None else '—'),
                    (self.model_metadata.get(mid,{}).get('updates') if self.model_metadata.get(mid,{}).get('updates') is not None else '—'))+
                ' · '+ui('Допуск отдельно по CHECK'))
        self.ancestry.setPlainText(join_text('\n\n',lines));self.invalidate()

    def settings_changed(self,*_):
        if self._changing:return
        self.server.setEnabled(self.place.currentData()=='REMOTE')
        real=self.environment.currentData()=='REAL'
        self.base.setEnabled(real)
        self.legacy_input.setEnabled(real and self.recipe_key()!=R.MULTI)
        self.legacy_profile.setEnabled(real and self.recipe_key()==R.ADAPTIVE3D)
        for edit,b in self.path_buttons.items():b.setEnabled(edit.isEnabled())
        self.invalidate()

    def pick(self,edit):
        path=QFileDialog.getOpenFileName(self,ui('Выбрать…'),edit.text())[0]
        if path:edit.setText(path)

    def invalidate(self,*_):
        if self._changing:return
        had_plan=self.current_preview is not None or self.saved_result is not None
        self.current_preview=None;self.saved_result=None
        self.freeze_button.setEnabled(False);self.freeze_start_button.setEnabled(False)
        self.check_revision_button.setEnabled(False)
        self.execution_button.setEnabled(False)
        if had_plan:
            self.summary.setText(ui('Настройки изменены. Проверьте план заново.'))
            self.dose.setRowCount(0);self.details.clear();self.check_pager.set([]);self.check_summary.clear();self.calibration_dose.clear();self.execution_detail.clear()
            self.status.setText(ui('Настройки изменены. Проверьте план заново.'))

    def request(self):
        selected=self._selected();ts=self.selected_targets()
        r=R.defaults(self.preset_key(),project_id=self.current.currentData(),environment=self.environment.currentData())
        r.update(route=self.route.currentData(),mode=self.mode.currentData(),scope=self.scope.currentData(),targets=ts,
            project_ids=[] if self.scope.currentData()=='ALL_ACTIVE' else selected,
            parents={t:self.parents[t].currentData() for t in ts},replay_projects={t:self._replay(t) for t in ts},
            source_ids=sorted(self.chosen_source_ids)
                if self.explicit.isChecked() else None,seed=self.seed.value(),base_path=(self.base.text().strip() or None) if self.base.isEnabled() else None,
            legacy_input=(self.legacy_input.text().strip() or None) if self.legacy_input.isEnabled() else None,
            legacy_profile=(self.legacy_profile.text().strip() or None) if self.legacy_profile.isEnabled() else None,
            check_scope=self.check_scope.currentData(),check_projects=[pid for i,pid in enumerate(self.project_rows)
                if _checked(self.evaluation_projects.item(i,1))],application_projects=[pid for i,pid in enumerate(self.project_rows)
                if _checked(self.evaluation_projects.item(i,2))],
            execution=dict(location=self.place.currentData(),profile=self.server.currentData() if self.place.currentData()=='REMOTE' else None,maximum_seconds=self.hours.value()*3600))
        return r

    def preflight(self,*_):
        if not self.value:return
        try:r=self.request()
        except Exception as e:self.status.setText(diagnostic(e));return
        self.invalidate()
        def done(p):
            self.current_preview=p;self.show_plan(p,p['evaluation'],saved=False)
            self.freeze_button.setEnabled(p['ready']);self.freeze_start_button.setEnabled(p['ready'])
            self.status.setText(ui('План готов к закреплению.') if p['ready'] else ui('План заблокирован. Проверьте причины.'))
        def verify():
            if r['environment']=='REAL':
                from .experiment_metadata import read_wizard
                return read_wizard(self.root,self.value,r,progress=self.reading.emit)
            return R.preview(self.root,r)
        self.work(verify,done)

    def show_plan(self,p,ev,*,saved):
        self.tabs.setCurrentIndex(6)
        self.summary.setText((ui('Закреплённый план · состояние в мониторе обучения') if saved else
            ui('План готов к закреплению.') if p.get('ready') else ui('План заблокирован. Проверьте причины.'))+' · '+RECIPE_LABELS[p['recipe_id']])
        self.dose.setRowCount(len(p['targets']))
        names_by_project={pid:x['biological_unit_id']+' · '+x['title'] for pid,x in self.value['projects'].items()}
        lines=[]
        catalog=(p.get('legacy') or {}).get('catalog_train')
        if catalog:
            lines.append(ui('TRAIN из каталога · исходный UUID {0} · SHA-256 {1}',
                            catalog['origin_project_id'],catalog['manifest_sha256']))
        for k,title in (('blockers',ui('Блокировки')),('warnings',ui('Предупреждения'))):
            if p.get(k):
                lines.append(title+':')
                for row in p[k]:
                    context=join_text(' / ',[x for x in (NAMES.get(row.get('target')),names_by_project.get(row.get('project_id'))) if x])
                    lines.append('  '+(context+' · ' if context else '')+row['code']+' · '+diagnostic(row['reason']))
        lines.extend([ui('Рецепт: ')+p['recipe_sha256'],
               ui('Исходный состав: ')+', '.join(sorted(names_by_project.get(pid,pid) for pid in p['project_ids'])),
               ui('Ключ обучения: ')+(p['training_signature'] or '—'),'Seed: '+str(p['seed']),
               ui('Профиль: ')+label(p['profile_plan']['kind'])+' · '+(p['profile_plan'].get('sha256') or label(p['profile_plan'].get('state')))])
        for i,t in enumerate(p['targets']):
            d=p['dose'].get(t,{});initial=p['initializations'].get(t,{})
            roster=p['gradient_roster'][t]
            current_n=len({r['biological_unit_id'] for r in roster['declarations']})
            vals=(NAMES[t],d.get('biological_units',current_n),d.get('unique_TRAIN','—'),d.get('updates_per_epoch','—'),
                  d.get('maximum_search_updates','—'),d.get('maximum_final_updates','—'),
                  (initial.get('weights_sha256') or ('BASE · SYN' if initial.get('kind')=='BASE' and p['request']['environment']=='SYNTHETIC' else '—'))[:16])
            for j,x in enumerate(vals):self.dose.setItem(i,j,_item(x))
            lines.append(NAMES[t]+' · TRAIN '+str(len(roster['verified_source_ids']))+'/'+str(roster['expected_units'] if roster['expected_units'] is not None else '—'))
            for row in roster['rows']:
                if row['declared'] and row['reasons']:lines.append('  '+row['biological_unit_id']+' / '+row['label']+' · '+join_text(' · ',(reason(x) for x in row['reasons'])))
            lines.append(ui('Повторно использованные TRAIN: ')+str(len(p['replay_roster'].get(t,[])))+' · '+ui('Животные в истории весов: ')+', '.join(initial.get('ancestry',{}).get('biological_units',[])))
            names={row['source_id']:row['biological_unit_id']+' / '+row['label'] for row in roster['rows'] if row['source_id']}
            for f in p['fold_plan'].get(t,[]):
                fd=d['fold_doses'][f['id']]
                lines.append('  '+f['id']+' · fit '+', '.join(names.get(s,s[:12]) for s in f['fit'])+' → validation '+', '.join(names.get(s,s[:12]) for s in f['validation'])+
                    ' · '+str(fd['updates_per_epoch'])+' · '+f['scope'])
        check_text=ui('CHECK · только метаданные: {0}/{1}',len(ev['candidate_source_ids']),ev['expected_units'] if ev['expected_units'] is not None else '—')+' · '+label(ev['state'])
        self.check_summary.setText(check_text)
        self.details.setPlainText(join_text('\n',lines))
        rows=[r for r in ev['rows'] if r['declared']]
        self.check_pager.set(rows)
        self.eval_pager.set(rows)
        self.calibration_dose.setPlainText(join_text('\n',lines))
        resources=[ui('Место выполнения: {0}',label(p['request']['execution']['location'])),
            ui('Запланированный лимит, часов: {0}',p['request']['execution']['maximum_seconds']//3600),
            ui('Обновления градиента · верхняя граница по каналам:')]
        for t,d in p['dose'].items():
            resources.append(NAMES[t]+': '+str(d.get('maximum_search_updates',0)+d.get('maximum_final_updates',0)))
        resources.extend([ui('CHECK и Z имеют отдельно сохранённые поколения и лимиты.'),
            ui('Перед стартом монитор проверит доступный диск, RAM, среду и полные веса. Неизмеренная скорость, время и объём передачи не оцениваются фиктивно.')])
        self.execution_detail.setPlainText(join_text('\n',resources))

    def freeze(self,*_,open_execution=False):
        p=self.current_preview
        if not p or not p['ready']:return
        def run():
            if p['request']['environment']=='REAL':
                from .learning_route_freeze import freeze_wizard
                return freeze_wizard(self.root,p,self.reading.emit)
            result=R.freeze(self.root,p)
            return result,E.read(self.root)
        def done(out):
            result,self.value=out;self.saved_result=result;self.current_preview=None
            self.refresh_saved(result['intent']['operation_id'])
            self.caption.setText(self.value['title']+ui(' · редакция ')+str(self.value['revision']))
            self.show_plan(result['intent'],result['latest_evaluation'],saved=True)
            self.check_revision_button.setEnabled(not self.value.get('_portable'))
            self.status.setText(ui('Закреплённый план · состояние в мониторе обучения')+' · '+result['intent']['operation_id'])
            self.frozen.emit(result)
            if open_execution:self.open_execution()
        self.work(run,done)

    def open_saved(self,*_):
        op=self.saved.currentData()
        if not op:return
        self.invalidate()
        def done(result):
            self.saved_result=result;self.show_plan(result['intent'],result['latest_evaluation'],saved=True)
            self.check_revision_button.setEnabled(not self.value.get('_portable'))
            self.status.setText(label(result['availability'])+' · '+result['intent']['run_id'])
        self.work(lambda:R.read_intent(self.root,op),done)

    def revise_check(self,*_):
        if not self.saved_result:return
        op=self.saved_result['intent']['operation_id'];previous_eval=self.saved_result['latest_evaluation']['id']
        def run():
            result=R.revise_evaluation(self.root,op)
            return result,E.read(self.root)
        def done(out):
            result,self.value=out;self.saved_result=result
            self.caption.setText(self.value['title']+ui(' · редакция ')+str(self.value['revision']))
            self.refresh_saved(op);self.show_plan(result['intent'],result['latest_evaluation'],saved=True)
            self.check_revision_button.setEnabled(True)
            current_eval=result['latest_evaluation']['id']
            message=ui('Редакция CHECK уже актуальна.') if current_eval==previous_eval else ui('Сохранена редакция CHECK без нового обучения.')
            self.status.setText(message+' · '+current_eval[:12])
            self.frozen.emit(result)
        self.work(run,done)

    def open_common_z(self,*_):
        if self.busy():return None
        from .learning_z_ui import CommonZDialog
        dialog=keep_dialog(self.run_dialogs,CommonZDialog(self.root,self))
        dialog.show();dialog.raise_();return dialog

    def open_execution(self,*_):
        if not self.saved_result or self.busy():return None
        from .learning_route_execution_ui import RouteRunDialog
        op=self.saved_result['intent']['operation_id']
        dialog=next((d for d in self.run_dialogs if getattr(d,'op',None)==op),None)
        if dialog is None:dialog=keep_dialog(self.run_dialogs,RouteRunDialog(self.root,op,self))
        dialog.show();dialog.raise_();dialog.activateWindow();return dialog

    def reject(self):
        if not self.busy() and not any(getattr(d,'busy',lambda:False)() for d in self.run_dialogs):
            for d in list(self.run_dialogs):d.close()
            super().reject()

    def closeEvent(self,event):
        if self.busy() or any(getattr(d,'busy',lambda:False)() for d in self.run_dialogs):event.ignore()
        else:
            for d in list(self.run_dialogs):d.close()
            super().closeEvent(event)
