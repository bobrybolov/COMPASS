"""D08 page inside the existing Design/comparisons workbench."""

from .ui_text import ui, join_text, diagnostic
from copy import deepcopy
from pathlib import Path
import json
import time

from PySide6.QtCore import Qt,Signal,QTimer,QUrl
from PySide6.QtGui import QImage,QPainter,QTextDocument
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QProxyStyle, QStyle
from .qt_text import QWidget, QFormLayout, QLabel, QComboBox, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QProgressBar, QCheckBox, QDoubleSpinBox, QSpinBox, QFileDialog, QGroupBox, QLineEdit

from . import experiment_comparison as E,experiment_question as Q,experiment_question_report as R
from . import experiment_measurement_registry as Registry
from .analysis_contracts import identity
from .route_layout import compact_combo,guard_form_wheels
from .experiment_measurement_ui import ProfileForm,save_profile_form
from .experiment_qt import Work


def combo(items):
    w=QComboBox()
    for label,value in items:w.addItem(label,value)
    compact_combo(w,15);return w


class PanelListStyle(QProxyStyle):
    def styleHint(self,hint,option=None,widget=None,returnData=None):
        if hint==QStyle.StyleHint.SH_ComboBox_Popup:return 0
        return super().styleHint(hint,option,widget,returnData)


class PanelCombo(QComboBox):
    """A bounded list, including platforms whose default popup ignores row limits."""
    def __init__(self,parent=None):
        super().__init__(parent);self.popup_style=PanelListStyle();self.popup_style.setParent(self)
        self.setStyle(self.popup_style);self.setMaxVisibleItems(14);compact_combo(self,15)


def choose(widget,value):
    index=widget.findData(value)
    if index<0:widget.addItem(str(value),value);index=widget.count()-1
    widget.setCurrentIndex(index)


def table(headers):
    t=QTableWidget(0,len(headers));t.setHorizontalHeaderLabels(headers);t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows);t.horizontalHeader().setStretchLastSection(True);return t


def fill(t,values):
    """Bounded Qt work; replacing a view cancels its older unfinished batches."""
    if getattr(t,'_fill_timer',None):t._fill_timer.stop();t._fill_timer.deleteLater()
    t.setRowCount(len(values))
    rows=iter(enumerate(values));timer=QTimer(t);t._fill_timer=timer
    def step():
        start=time.monotonic()
        for i,row in rows:
            for j,value in enumerate(row):
                text=R.fmt(value);item=QTableWidgetItem(text);item.setToolTip(text);t.setItem(i,j,item)
            if time.monotonic()-start>.006:return
        timer.stop()
    # Leave a real interval for input/paint timers between bounded chunks.
    # Repeated zero timers have unspecified ordering against other events.
    timer.timeout.connect(step);timer.start(10);step()
    for j in range(t.columnCount()-1):t.setColumnWidth(j,min(300,max(110,len(t.horizontalHeaderItem(j).text())*9)))


def load_context(root,state):
    return dict(profiles={key:Q.M.load_profile(root,ref) for key,ref in state['profiles'].items()},
        history=[ref for ref in state['snapshots'].values() if E.load_snapshot(root,ref)['schema']==Q.SNAPSHOT])


class QuestionPane(QWidget):
    registryChanged=Signal();busyChanged=Signal(bool)
    def __init__(self,root,parent=None,*,full=False):
        super().__init__(parent);self.root=Path(root);self.task=None;self.prepared=None;self.base=None;self.state=None
        self.selected={};self.terms=[];self.inline={};self._restoring=False;self._initial=True;self.dependency_key=None;self.frozen=False;self.labels={}
        self.input_revision=0;self.preferred_profile=None;self._pending_context=None;self.publication=None;self.foreign_archive=False
        self.question_evidence={};self.field_windows=[];self.full=None
        layout=QVBoxLayout(self);self.context=QLabel(ui('Открывается эксперимент…'));self.context.setWordWrap(True);self.context.setStyleSheet('background:#e7f2ee;padding:8px;font-size:15px');layout.addWidget(self.context)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self.setup=QWidget();setup=QVBoxLayout(self.setup);self.tabs.addTab(self.setup,ui('Вопрос'))
        form=QFormLayout();setup.addLayout(form)
        self.environment=combo([(ui('Реальные проекты'),'REAL'),(ui('Синтетическая проверка'),'SYNTHETIC')])
        self.operation=combo([('B − A','DIFFERENCE'),(ui('Линейный контраст'),'CONTRAST'),(ui('Взвешенная сводка'),'WEIGHTED_MEAN'),(ui('Парная B − A'),'PAIRED_DIFFERENCE')])
        self.policy=combo([(ui('Полный обязательный состав'),'FULL_REQUIRED'),(ui('Только доступные · отдельный estimand'),'AVAILABLE_ONLY')])
        self.reference=combo([(ui('Референс не задан'),None)]);self.paired=QCheckBox(ui('Pair ID подтверждены владельцем; совпадение срока не является парой'))
        line=QHBoxLayout()
        for w in (self.environment,self.operation,self.policy,self.reference):line.addWidget(w)
        form.addRow(ui('Среда / тип / состав / референс'),line);form.addRow('',self.paired)
        self.metric_box=combo([(m,m) for m in Registry.METRICS]);choose(self.metric_box,'DENSITY')
        self.target=QComboBox();self.domain=combo([(v,v) for v in Q.M.L.DOMAINS]);choose(self.domain,'CORE')
        self.count=combo([(v,v) for v in Q.M.L.COUNTS]);choose(self.count,'N_anchor')
        self.cohort=combo([(v,v) for v in Q.M.L.COHORTS]);choose(self.cohort,'QC_SELECTED')
        self.objects=combo([(ui('Все ID'),'ALL_IDS'),(ui('Без BAD'),'WITHOUT_BAD'),(ui('Без BAD и усечённых'),'WITHOUT_BAD_OR_CENSORED')])
        self.depth_box=combo([(ui('Наблюдение'),'OBSERVED_CORE'),(ui('Условная модель40мкм'),'SCENARIO_40_FROM_CORE')])
        line=QHBoxLayout()
        for w in (self.metric_box,self.target,self.domain,self.count):line.addWidget(w)
        form.addRow(ui('Показатель / канал / область / счёт'),line)
        line=QHBoxLayout()
        for w in (self.cohort,self.objects,self.depth_box):line.addWidget(w)
        form.addRow(ui('Сцены / объекты / глубина'),line)
        self.profile=combo([(ui('D07 · без общей шкалы RAW'),None)]);self.mode=combo([(ui('Фактически обработано'),'AS_PROCESSED'),(ui('Общий замороженный оператор'),'COMMON_FROZEN')])
        self.new_profile=QPushButton(ui('Новый профиль…'));line=QHBoxLayout();line.addWidget(self.profile,1);line.addWidget(self.mode);line.addWidget(self.new_profile);form.addRow(ui('Нормализация'),line)
        settings=QHBoxLayout();self.study_settings=QPushButton(ui('Выпуски, CHECK и флуориметрия…'))
        self.study_settings.setObjectName('questionEvidenceSettings');settings.addWidget(self.study_settings)
        self.study_note=QLabel();self.study_note.setWordWrap(True);settings.addWidget(self.study_note,1)
        form.addRow(ui('Условия'),settings);self.study_settings.clicked.connect(self.edit_evidence)
        self.term_table=table([ui('Терм'),ui('Коэффициент'),ui('Условия по факторам')]);setup.addWidget(self.term_table,1)
        bar=QHBoxLayout();setup.addLayout(bar)
        for label,fn in ((ui('Добавить терм'),self.add_term),(ui('Изменить'),self.edit_term),(ui('Удалить'),self.remove_term)):
            b=QPushButton(label);b.clicked.connect(fn);bar.addWidget(b)
        bar.addStretch();self.primary_only=QCheckBox(ui('Только основной показатель · сокращённая сводка'));bar.addWidget(self.primary_only)
        advanced=QGroupBox(ui('Параметры дополнений · источник и единицы сохраняются'));af=QHBoxLayout(advanced);setup.addWidget(advanced)
        self.feature=combo([(x,x) for x in ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3')])
        self.component=QSpinBox();self.component.setRange(0,127);self.cluster_mode=combo([(ui('Морфофлуоресценция'),'MORPHOLOGY_FLUORESCENCE'),(ui('Морфология'),'MORPHOLOGY')])
        self.radius=QDoubleSpinBox();self.radius.setRange(.01,100.);self.radius.setValue(5.)
        self.pair_domain=combo([(v,v) for v in Q.M.L.DOMAINS]);choose(self.pair_domain,'COMMON_ROI')
        self.pair_count=combo([(v,v) for v in Q.M.L.COUNTS]);choose(self.pair_count,'N_P10')
        for label,w in ((ui('Признак'),self.feature),(ui('Компонент от0'),self.component),(ui('Мода'),self.cluster_mode),(ui('r,мкм'),self.radius),(ui('Пары:Ω'),self.pair_domain),(ui('Счёт'),self.pair_count)):
            af.addWidget(QLabel(label));af.addWidget(w)
        note=QLabel(ui('Полная сводка: все3канала и семейства; ALL/QC × все/без BAD/без BAD и усечённых × observed/40.\n'
            'Морфометрия и пространственные координаты не растягиваются. Отсутствие RAW/reference удерживает только соответствующий endpoint.'));note.setWordWrap(True);setup.addWidget(note)
        bindings=QWidget();bv=QVBoxLayout(bindings);self.tabs.addTab(bindings,ui('Сводки и изменения'))
        self.bindings=table([ui('Проект / biological ID'),ui('Выбранная сводка'),ui('Предложение'),ui('Состав QC / поколение')]);bv.addWidget(self.bindings)
        self.diff=QLabel();self.diff.setWordWrap(True);bv.addWidget(self.diff)
        bbar=QHBoxLayout();bv.addLayout(bbar);self.refresh_offers=QPushButton(ui('Обновить предложения'));bbar.addWidget(self.refresh_offers)
        self.adopt=QPushButton(ui('Принять показанные последние сводки в черновик'));bbar.addWidget(self.adopt,1)
        results=QWidget();rv=QVBoxLayout(results);self.tabs.addTab(results,ui('Допуск и числа'))
        self.headline=QLabel(ui('Подготовьте вопрос.'));self.headline.setWordWrap(True);rv.addWidget(self.headline)
        self.matrix=table([ui('Терм / ячейка'),ui('Ожидается'),ui('Зарегистрировано'),ui('Есть сводка'),ui('Допущено'),'REAL n','SYN n',ui('Независимые n'),'Equal-n mean','SD']);rv.addWidget(self.matrix,1)
        self.details=QTextBrowser();rv.addWidget(self.details,1)
        source=QWidget();sv=QVBoxLayout(source);self.tabs.addTab(source,ui('Животные и поля'))
        self.by_n_case=PanelCombo();sv.addWidget(self.by_n_case)
        address=QHBoxLayout();sv.addLayout(address)
        address.addWidget(QLabel(ui('ID расчёта')))
        self.case_address=QLineEdit();self.case_address.setReadOnly(True)
        self.case_address.setObjectName('questionCaseAddress')
        self.case_address.setAccessibleName(ui('ID выбранного расчёта'))
        address.addWidget(self.case_address,1)
        self.by_n=table([ui('n / проект'),ui('Наблюдалось'),ui('По профилю'),ui('Ед.'),ui('N / числитель'),ui('Опора / знаменатель'),
                        ui('V, мкм³'),ui('Охват'),ui('Поканальный допуск'),ui('Причина')])
        self.by_n.setObjectName('questionAnimalRows');sv.addWidget(self.by_n,1)
        self.source_fields=QPushButton(ui('Открыть поля исходной сводки…'))
        self.source_fields.setObjectName('questionOpenFields');sv.addWidget(self.source_fields)
        self.by_n_case.currentIndexChanged.connect(self.draw_animals)
        self.source_fields.clicked.connect(self.open_fields);self.by_n.cellDoubleClicked.connect(self.open_fields)
        fluorescence=QWidget();fv=QVBoxLayout(fluorescence);self.fluorescence_tab=self.tabs.addTab(fluorescence,ui('Флуориметрия'))
        self.fluorometry=QTextBrowser();self.fluorometry.setObjectName('questionFluorometry');fv.addWidget(self.fluorometry,1)
        self.tabs.setTabVisible(self.fluorescence_tab,False)
        panels=QWidget();self.panels_page=panels;pv=QVBoxLayout(panels);self.tabs.addTab(panels,ui('Панели отчёта'))
        self.panel_picker=PanelCombo();pv.addWidget(self.panel_picker);self.panel_view=QTextBrowser();pv.addWidget(self.panel_view,1)
        reasons=QWidget();why=QVBoxLayout(reasons);self.tabs.addTab(reasons,ui('Почему недоступно'))
        self.why=table([ui('Показатель'),ui('Канал'),ui('Конфигурация'),ui('Данные'),ui('Совместимость'),ui('Метод'),ui('Все причины')]);why.addWidget(self.why)
        archive=QWidget();av=QVBoxLayout(archive);self.tabs.addTab(archive,ui('Закреплённые снимки'))
        self.history=table([ui('Снимок D08'),ui('SHA файла')]);av.addWidget(self.history);self.load_history=QPushButton(ui('Открыть выбранный снимок'));av.addWidget(self.load_history)
        toolbar=QHBoxLayout();layout.addLayout(toolbar)
        self.compute=QPushButton(ui('Рассчитать локально') if full else ui('Проверить вопрос и все панели'));self.freeze=QPushButton(ui('Закрепить просмотренные числа'));self.export=QPushButton(ui('HTML / PDF / точные таблицы…'));self.open=QPushButton(ui('Открыть PDF / ZIP / отчёт…'));self.reset=QPushButton(ui('Новый вопрос'));self.stop=QPushButton(ui('Остановить'))
        for w in (self.compute,self.freeze,self.export,self.open,self.reset,self.stop):toolbar.addWidget(w)
        self.progress=QProgressBar();layout.addWidget(self.progress);self.progress.hide()
        self.status=QLabel(ui('Черновик не закрепляется автоматически.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        self.compute.clicked.connect(self.calculate);self.freeze.clicked.connect(self.pin);self.export.clicked.connect(self.publish);self.open.clicked.connect(self.open_offline)
        self.adopt.clicked.connect(self.adopt_latest);self.new_profile.clicked.connect(self.create_profile);self.load_history.clicked.connect(self.open_history)
        self.refresh_offers.clicked.connect(self.registryChanged.emit)
        self.stop.clicked.connect(self.request_stop);self.panel_picker.currentIndexChanged.connect(self.draw_panel)
        self.reset.clicked.connect(self.reset_question)
        self.metric_box.currentIndexChanged.connect(self.channels)
        self.controls=(self.environment,self.operation,self.policy,self.reference,self.metric_box,self.target,self.domain,self.count,self.cohort,self.objects,self.depth_box,self.profile,self.mode,self.feature,self.cluster_mode,self.pair_domain,self.pair_count)
        for w in self.controls:w.currentIndexChanged.connect(self.invalidate)
        self.paired.toggled.connect(self.invalidate);self.primary_only.toggled.connect(self.invalidate);self.component.valueChanged.connect(self.invalidate);self.radius.valueChanged.connect(self.invalidate)
        self.environment.currentIndexChanged.connect(self.update_evidence)
        self.target.currentIndexChanged.connect(self.update_evidence)
        if full:
            from .experiment_full_ui import FullControls
            self.full=FullControls(self,setup,toolbar)
            self.compute.setObjectName('fullCalculate')
            self.freeze.setObjectName('fullFreeze')
            self.export.setObjectName('fullExport')
            self.open.setObjectName('fullReopen')
            self.stop.setObjectName('fullPause')
            for widget,name in ((self.status,'fullStatus'),(self.tabs,'fullQuestionTabs'),
                                (self.metric_box,'fullMetric'),(self.depth_box,'fullDepth'),
                                (self.primary_only,'fullPrimaryOnly'),(self.panel_picker,'fullPanelPicker'),
                                (self.panel_view,'fullPanelView'),(self.headline,'fullResultHeadline')):
                widget.setObjectName(name)
        self._restoring=True;self.channels();self._restoring=False;guard_form_wheels(self);self.update_controls()

    def channels(self):
        old=self.target.currentData();self.target.clear();metric=self.metric_box.currentData()
        if metric in Registry.PAIR:
            from itertools import combinations

            targets=Q.M.L.TARGETS
            pairs=combinations(targets,2) if self.full and not metric.endswith('_RESIDUAL') else zip(targets,targets[1:])
            for a,b in pairs:
                key=a+'/'+b
                self.target.addItem(key,key)
        else:
            for name,target in zip(('AF488','AF647','DAPI'),Q.M.L.TARGETS):self.target.addItem(name,target)
        if self.target.findData(old)>=0:choose(self.target,old)
        self.depth_box.setEnabled(Registry.endpoint(metric)['depth_model']!='OBSERVED_DESCRIPTOR_ONLY')
        if Registry.endpoint(metric)['depth_model']=='OBSERVED_DESCRIPTOR_ONLY':choose(self.depth_box,'OBSERVED_CORE')

    def invalidate(self,*_):
        if self._restoring:return
        if self.full:self.full.clear()
        self.input_revision+=1;self.prepared=None;self.publication=None;self.frozen=False;self.panel_picker.clear();self.panel_view.clear();self.details.clear();self.matrix.setRowCount(0);self.why.setRowCount(0)
        self.headline.setText(ui('Изменены условия. Проверьте новый черновик.'));self.update_controls()
        self.draw_animals();self.tabs.setTabVisible(self.fluorescence_tab,False)

    def update_controls(self):
        busy=self.task is not None;self.tabs.setEnabled(not busy);self.stop.setEnabled(busy)
        for w in (self.open,self.reset):w.setEnabled(not busy and self.base is not None)
        self.compute.setEnabled(not busy and self.base is not None and not self.foreign_archive)
        for page in (self.setup,self.bindings.parentWidget()):page.setEnabled(not self.foreign_archive)
        writable=not (self.base or {}).get('_portable');self.new_profile.setEnabled(not busy and writable)
        if self.full:
            self.full.scope.setEnabled(not busy and self.base is not None and not self.foreign_archive)
            self.full.preflight.setEnabled(not busy and self.base is not None and not self.foreign_archive)
            self.compute.setEnabled(self.compute.isEnabled() and writable and self.full.request is not None)
        self.freeze.setEnabled(writable and not busy and self.prepared is not None and self.prepared.audit is not None and not self.frozen)
        self.export.setEnabled(not busy and self.prepared is not None and self.frozen)
        if not busy:self.progress.hide()

    def reset_question(self):
        if self.task or self.base is None:return
        self.foreign_archive=False;self._initial=True;self.inline={};self.preferred_profile=None;self.question_evidence={}
        if self.full:
            self.full.selection=None
            self.full.targets=list(Registry.TARGETS)
            self.full.update_scope()
        self.update_evidence();self.invalidate();self.set_context(self.base,self.state)
        self.tabs.setCurrentIndex(0);self.status.setText(ui('Новый черновик текущего эксперимента; архивные числа сохранены.'))

    def run(self,fn,done):
        if self.task:return
        self.task=Work(fn,self);task=self.task;outcome={};self.progress.setRange(0,0);self.progress.show();self.busyChanged.emit(True);self.update_controls()
        task.progress.connect(self.show_progress,Qt.QueuedConnection)
        task.result.connect(lambda value:outcome.update(value=value),Qt.QueuedConnection);task.failed.connect(lambda error:outcome.update(error=error),Qt.QueuedConnection)
        def finish():
            self.task=None;task.fn=None;task.result.disconnect();task.failed.disconnect();task.progress.disconnect();task.finished.disconnect();task.deleteLater()
            if 'value' in outcome:
                try:done(outcome['value'])
                except Exception as error:self.status.setText(diagnostic(error))
            elif 'error' in outcome:self.status.setText(str(outcome['error']))
            self.update_controls();self.busyChanged.emit(False)
            if self._pending_context:
                args=self._pending_context;self._pending_context=None;self.set_context(*args)
        task.finished.connect(finish,Qt.QueuedConnection);task.start()

    def request_stop(self):
        if self.task:self.task.cancel.set();self.stop.setEnabled(False);self.status.setText(ui('Останавливается текущая операция; ожидается её завершение…'))

    def show_progress(self,current,total,label):
        if self.task is not None and self.task.cancel.is_set():return
        self.progress.setRange(0,total);self.progress.setValue(current);self.status.setText(ui('{0}/{1} · {2}', (current), (total), (label)))

    def set_context(self,base,state,loaded=None):
        if loaded is None:loaded=self._loaded_context
        if self.task:self._pending_context=(base,state,loaded);return
        self._loaded_context=loaded
        self._restoring=True;self.base=base;self.state=state;members=E.members(base,state);self.labels={p:m['label'] for p,m in members.items()}
        if not self.foreign_archive:self.context.setText(base['title']+' · '+base['experiment_id']+ui(' · описательные вопросы; реальные и SYN раздельно'))
        key=identity(dict(members={p:{k:v for k,v in m.items() if k not in ('label',)} for p,m in members.items()},
            design={k:v for k,v in state['design'].items() if k not in ('id',)},bindings={p:[r['id'] for r in refs] for p,refs in state['bindings'].items()}))
        changed=self.dependency_key is not None and key!=self.dependency_key;self.dependency_key=key
        if self._initial:
            req=Q.default_request(base,state);self.terms=req['terms'];choose(self.environment,req['environment']);choose(self.operation,req['operation']);self.initial_reference=req['reference']
            self.selected={p:(refs[-1]['id'] if refs else None) for p,refs in state['bindings'].items()};self._initial=False
        old=self.preferred_profile or self.profile.currentData();self.preferred_profile=None;self.profile.clear();self.profile.addItem(ui('D07 · без общей шкалы RAW'),None)
        for key,ref in state['profiles'].items():
            if loaded['profiles'][key]['schema']==Q.M.NORMALIZATION:self.profile.addItem(ref.get('label',key)+' · '+key[:8],key)
        for key,p in self.inline.items():
            if self.profile.findData(key)<0:self.profile.addItem(ui('Профиль снимка · ')+key[:8],key)
        if self.profile.findData(old)>=0:choose(self.profile,old)
        self.draw_terms();self.draw_bindings();self.history_refs=[]
        self.history_refs=list(loaded['history'])
        fill(self.history,[(r['id'],r['sha256']) for r in self.history_refs])
        self._restoring=False
        if changed and self.prepared is not None and not self.frozen:self.status.setText(ui('Редакция входов изменилась. Прежние числа доступны до изменения условий; новый freeze требует проверки.'))
        self.update_controls()

    def draw_terms(self):
        def text(t):return join_text(' ИЛИ ', (join_text(' И ', (c['factor_id']+' '+c['op']+' '+R.fmt(c['value']) for c in group)) or ui('Все') for group in t['any']))
        fill(self.term_table,[(t['term_id'],t['coefficient'],text(t)) for t in self.terms])
        old=getattr(self,'initial_reference',self.reference.currentData());self.reference.clear();self.reference.addItem(ui('Нет / для сводки'),None)
        for t in self.terms:self.reference.addItem(t['term_id'],t['term_id'])
        if self.reference.findData(old)>=0:choose(self.reference,old)
        if hasattr(self,'initial_reference'):del self.initial_reference

    def add_term(self):self.edit_term(new=True)
    def edit_term(self,*_,new=False):
        if self.state is None:return
        from .experiment_comparison_ui import TermForm
        i=self.term_table.currentRow()
        if not new and i<0:return
        form=TermForm(self,self.state['design'],None if new else self.terms[i])
        try:
            if form.exec():
                if new:self.terms.append(form.result_value)
                else:self.terms[i]=form.result_value
                self.draw_terms();self.invalidate()
        finally:form.deleteLater()
    def remove_term(self):
        i=self.term_table.currentRow()
        if i>=0:self.terms.pop(i);self.draw_terms();self.invalidate()

    def draw_bindings(self):
        diffs=Q.binding_diff(self.base,self.state,self.selected);self.bindings.setRowCount(len(diffs));self.binding_rows=diffs
        for i,d in enumerate(diffs):
            for j,text in ((0,d['label']+' / '+d['biological_unit_id']),(2,(d['latest'] or 'WAIT_ANALYSIS')+(ui(' · новая') if d['changed'] else '')),(3,(d['new_cohort'] or 'н/д')+' / '+str(d['generation']))):
                item=QTableWidgetItem(text);item.setToolTip(text);self.bindings.setItem(i,j,item)
            w=QComboBox();w.addItem(ui('Нет выбранной сводки'),None)
            for ref in reversed(self.state['bindings'].get(d['project_id'],[])):w.addItem(ref['id'][:16]+' · '+str(ref['scenes'])+ui(' сцен · QC ')+ref['cohort_id'][:8],ref['id'])
            choose(w,self.selected.get(d['project_id']));w.currentIndexChanged.connect(lambda _,pid=d['project_id'],widget=w:self.pick_binding(pid,widget.currentData()));self.bindings.setCellWidget(i,1,w)
        self.bindings.resizeColumnsToContents();changes=sum(d['changed'] for d in diffs)
        self.diff.setText(ui('Изменившихся предложений: {0}. Последняя BOUND сводка не заменяет выбранную автоматически. Численные offers до BOUND не участвуют.', (changes)));self.adopt.setEnabled(bool(changes))
    def pick_binding(self,pid,value):
        if self._restoring:return
        self.selected[pid]=value;self.invalidate();self.draw_bindings()
    def adopt_latest(self):
        for d in self.binding_rows:self.selected[d['project_id']]=d['latest']
        self.invalidate();self.draw_bindings();self.status.setText(ui('Показанные сводки выбраны в черновике. Старые снимки сохранены.'))

    def value(self):
        q=dict(metric=self.metric_box.currentData(),target=self.target.currentData(),domain=self.domain.currentData(),count_rule=self.count.currentData(),cohort=self.cohort.currentData(),filter=self.objects.currentData(),depth=self.depth_box.currentData())
        if q['metric']=='MORPH_MEDIAN':q['feature']=self.feature.currentData()
        if q['metric']=='CLUSTER_SHARE':q.update(component=self.component.value(),cluster_mode=self.cluster_mode.currentData())
        if q['metric'].startswith('SPATIAL_'):q['radius_um']=self.radius.value()
        pid=self.profile.currentData();profile=self._loaded_context['profiles'][pid] if pid in self.state['profiles'] else self.inline.get(pid,{})
        profile=Q.M.normalization(dict(profile,mode=self.mode.currentData()))
        member=E.members(self.base,self.state);selected={p for p,m in member.items() if not m['archived'] and m['environment']==self.environment.currentData() and any(Q.L.matches(t,m['values']) for t in self.terms)}
        result=dict(query=q,terms=deepcopy(self.terms),reference=self.reference.currentData(),operation=self.operation.currentData(),environment=self.environment.currentData(),
            normalization=profile,data_policy=self.policy.currentData(),paired_confirmed=self.paired.isChecked(),bindings={p:self.selected.get(p) for p in selected},
            families=['PRIMARY'] if self.primary_only.isChecked() else list(Q.P.FAMILIES),targets=list(Q.M.L.TARGETS),feature=self.feature.currentData(),
            component=self.component.value(),radius_um=self.radius.value(),pair_domain=self.pair_domain.currentData(),pair_count=self.pair_count.currentData())
        if self.question_evidence:
            result['evidence']=self.question_evidence
        if self.full:
            active={p for p,m in member.items() if not m['archived'] and m['environment']==self.environment.currentData()}
            result=self.full.extend_request(result,active)
        return result

    def calculate(self):
        if self.task or self.base is None or self.foreign_archive:return
        if self.full:
            self.full.start()
            return
        try:value=self.value()
        except Exception as error:self.status.setText(diagnostic(error));return
        revision=self.input_revision
        def done(result):
            if revision!=self.input_revision:self.status.setText(ui('Условия изменились; прежний результат не принят.'));return
            self.display_result(result,frozen=False);self.status.setText(ui('Все выбранные панели проверены. Числа ещё не закреплены.'));self.tabs.setCurrentIndex(2)
        from .experiment_read_process import execute
        self.run(lambda boundary,progress:execute('QUESTION_PREVIEW',self.root,request=value,boundary=boundary,progress=progress),done)

    def display_result(self,prepared,*,frozen=True,labels=None):
        old_panel=self.panel_picker.currentData() if self.prepared is not None and self.prepared.snapshot['id']==prepared.snapshot['id'] else None
        self.prepared=prepared;self.frozen=frozen;self.labels=dict(labels or self.labels);s=prepared.snapshot;q=s['plan']['question'];self._restoring=True
        self.foreign_archive=self.base is not None and s['plan']['experiment_id']!=self.base['experiment_id']
        if self.foreign_archive:self.context.setText(ui('Автономный архив другого эксперимента · ')+s['plan']['experiment_id']+ui(' · только просмотр и экспорт. «Новый вопрос» возвращает текущий эксперимент.'))
        elif self.base is not None:self.context.setText(self.base['title']+' · '+self.base['experiment_id']+ui(' · описательные вопросы; реальные и SYN раздельно'))
        self.terms=deepcopy(q['terms']);self.selected=dict(s['plan']['bindings']);self.inline[q['normalization']['id']]=q['normalization']
        choose(self.profile,q['normalization']['id']);choose(self.mode,q['normalization']['mode']);choose(self.environment,q['environment']);choose(self.operation,q['operation']);choose(self.policy,q['data_policy'])
        choose(self.metric_box,q['query']['metric']);self.channels();choose(self.target,q['query']['target'])
        for widget,key in ((self.domain,'domain'),(self.count,'count_rule'),(self.cohort,'cohort'),(self.objects,'filter'),(self.depth_box,'depth')):choose(widget,q['query'][key])
        choose(self.feature,q['feature']);choose(self.cluster_mode,q['query'].get('cluster_mode',q['cluster_modes'][0]));self.component.setValue(q['component']);self.radius.setValue(q['radius_um']);choose(self.pair_domain,q['pair_domain']);choose(self.pair_count,q['pair_count'])
        self.paired.setChecked(q['paired_confirmed']);self.primary_only.setChecked(q['families']==['PRIMARY']);self.initial_reference=q['reference'];self.draw_terms();self.draw_bindings();self._restoring=False
        self.question_evidence=deepcopy(q.get('evidence',{}));self.update_evidence()
        if self.full:
            self.full.selection=q.get('full')
            self.full.targets=q['targets'][:]
            self.full.update_scope()
            self.full.clear()
            if data:=s.get('full_dataset'):
                self.full.show(data)
        self.headline.setText((ui('Закреплён / автономный') if frozen else ui('Черновик'))+' · '+s['id']+'\nΔ '+R.fmt(s['estimate'])+' · FC '+R.fmt(s['fold'])+' · '+R.fmt(s['percent'])+'% · '+R.fmt(s['eligibility_axes']))
        values=[]
        for g in s['groups']:
            values.append((g['term_id'],g['expected'],g['observations'],sum(s['plan']['bindings'].get(p) is not None for p in g['projects']),len(g['eligible']),g['biological_n'],g['virtual_n'],g['experimental_n'],g['value'],g['SD']))
            for c in g['cells']:values.append(('  '+R.fmt(c['values']),c['expected'],c['registered'],c.get('analysis_ready'),c['eligible'],None,None,None,None,None))
        fill(self.matrix,values);self.details.setPlainText(json.dumps(dict(reasons=s['reasons'],design=s['plan']['design_audit'],groups=s['groups'],data_cut=s['plan']['data_cut'],normalization=s['plan']['normalization']),ensure_ascii=False,indent=2))
        self.panel_picker.blockSignals(True);self.panel_picker.clear()
        for p in R.panel_order(prepared):self.panel_picker.addItem(p['title']+' · '+p['state'],p['id'])
        if self.panel_picker.findData(old_panel)>=0:choose(self.panel_picker,old_panel)
        self.panel_picker.blockSignals(False);self.draw_panel()
        why=[]
        for case in prepared.cases.values():
            result=case['result'];qq=case['source']['plan']['query']
            if result['reasons']:why.append((qq['metric'],qq['target'],R.view(qq),result['eligibility_axes']['data'],result['comparability_status'],result['inference_status'],join_text('; ', (result['reasons']))))
        fill(self.why,why);self.update_controls()
        self.by_n_case.blockSignals(True);self.by_n_case.clear()
        for cid in [s['primary_case_id'],*(c for c in prepared.cases if c!=s['primary_case_id'])]:
            query=prepared.cases[cid]['source']['plan']['query']
            self.by_n_case.addItem(query['metric']+' · '+query['target']+' · '+R.view(query),cid)
        self.by_n_case.blockSignals(False);self.draw_animals()
        fluorescence=s.get('fluorometry')
        self.tabs.setTabVisible(self.fluorescence_tab,bool(fluorescence))
        if fluorescence:
            graphic=R.fluorometry_svg(fluorescence,self.labels)
            if graphic:
                renderer=QSvgRenderer(graphic.encode())
                image=QImage(renderer.defaultSize(),QImage.Format_RGB32);image.fill(0xffffffff)
                painter=QPainter(image)
                try:renderer.render(painter)
                finally:painter.end()
                self.fluorometry.document().addResource(QTextDocument.ResourceType.ImageResource,QUrl('fluorometry.png'),image)
            self.fluorometry.setHtml('<style>'+R.STYLE+'</style>'+R.fluorometry_html(fluorescence,self.labels,
                                    image='fluorometry.png' if graphic else None))

    def update_evidence(self,*_):
        if self._restoring:return
        options=self.question_evidence
        self.study_note.setText(join_text(' · ', (filter(None,(options.get('title'),
            ui('{0} поканальных выпуска', (len(options['releases']))) if options.get('releases') else None,
            ui('CHECK обязателен') if options.get('require_check') else None,
            ui('Флуориметрия ')+options['fluorometry'][:10] if options.get('fluorometry') else None,
            ui('Съёмка ')+options['acquisition_family'] if options.get('acquisition_family') else None)))))

    def edit_evidence(self):
        if self.state is None:return
        from .experiment_question_evidence_ui import Settings
        dialog=Settings(self,self.question_evidence,self.base,self.state,self.environment.currentData(),self.target.currentData())
        try:
            if dialog.exec():
                self.question_evidence=dialog.result_value
                self.update_evidence();self.invalidate()
        finally:dialog.deleteLater()

    def draw_animals(self,*_):
        source=self.active_case()
        if source is None:
            self.case_address.clear()
            self.source_fields.setEnabled(False)
            fill(self.by_n,[])
            return
        self.case_address.setText(self.by_n_case.currentData())
        self.animal_ids=sorted(source['observations'])
        captions=[]
        for pid in self.animal_ids:
            r=source['observations'][pid]
            coverage=r.get('coverage',{})
            decisions=r.get('operator_evidence',{})
            messages=[t+' · '+(v['reason'] or v['check_status'] or ui('Выпуск совпал')) for t,v in decisions.items()]
            captions.append((self.labels.get(pid,r['biological_unit_id']),r.get('observed_value'),r.get('value'),
                r.get('unit') or r.get('observed_unit'),r.get('numerator'),r.get('denominator'),r.get('V'),
                f"{coverage.get('numeric',0)}/{coverage.get('expected',0)}",join_text('; ', (messages)),r.get('reason')))
        fill(self.by_n,captions)
        self.source_fields.setEnabled(not self.foreign_archive and bool(self.animal_ids))

    def active_case(self):
        if self.prepared is None:return None
        case=self.prepared.cases.get(self.by_n_case.currentData())
        return case['source'] if case else None

    def open_fields(self,*_):
        from .experiment_question_evidence import committed_fields
        from .experiment_question_evidence_ui import Fields
        source=self.active_case()
        i=self.by_n.currentRow()
        if source is None or self.foreign_archive or not 0<=i<len(self.animal_ids):return
        pid=self.animal_ids[i]
        def ready(view):
            win=Fields(self,view);self.field_windows.append(win)
            win.finished.connect(lambda _:self.field_windows.remove(win));win.show()
        self.run(lambda boundary,progress:committed_fields(self.root,source,pid,boundary=boundary),ready)

    def draw_panel(self,*_):
        if self.prepared is None:return
        panel=next((p for p in self.prepared.snapshot['panels'] if p['id']==self.panel_picker.currentData()),None)
        if panel is None:return
        image=None
        if panel['state']=='NUMERIC':
            renderer=QSvgRenderer(R.svg(self.prepared,panel,self.labels).encode());image=QImage(renderer.defaultSize(),QImage.Format_RGB32);image.fill(0xffffffff);painter=QPainter(image)
            try:renderer.render(painter)
            finally:painter.end()
            self.panel_view.document().addResource(QTextDocument.ResourceType.ImageResource,QUrl('question.png'),image)
        self.panel_view.setHtml('<style>'+R.STYLE+'</style>'+R.panel_html(self.prepared,panel,self.labels,image='question.png' if image is not None else None))

    def pin(self):
        if self.prepared is None or self.prepared.audit is None:return
        value=self.prepared;expected=E.revisions(self.base,self.state)
        def done(result):self.display_result(result,frozen=True);self.status.setText(ui('Числа и exploratory look закреплены. Новые проекты обновят только черновик.'));self.registryChanged.emit()
        self.run(lambda boundary,progress:Q.freeze(self.root,value,expected=expected,boundary=boundary),done)

    def publish(self):
        if self.prepared is None:return
        destination=QFileDialog.getExistingDirectory(self,ui('Куда сохранить полный HTML/PDF и точные таблицы'))
        if not destination:return
        value=self.prepared;labels=dict(self.labels)
        self.status.setText(ui('Формируется полный HTML/PDF с численным вложением; закреплённые данные сохраняются.'))
        def done(path):self.publication=path;self.status.setText(ui('Полный отчёт и численное вложение сохранены: ')+str(path))
        self.run(lambda boundary,progress:R.publish_process(destination,value,labels=labels,boundary=boundary,progress=progress),done)

    def open_offline(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Открыть автономный PDF / ZIP / publication.json'),'','COMPASS (*.pdf *.zip *.json)')
        if path:
            def done(pair):self.display_result(pair[0],frozen=True,labels=pair[1]['labels']);self.tabs.setCurrentWidget(self.panels_page);self.status.setText(ui('Открыты закреплённые числа без сервера и исходных изображений.'))
            from .experiment_read_process import execute
            self.run(lambda boundary,progress:execute('PUBLICATION_READ',path,boundary=boundary,progress=progress),done)

    def open_history(self):
        i=self.history.currentRow()
        if i>=0:
            ref=self.history_refs[i]
            from .experiment_read_process import execute
            self.run(lambda boundary,progress:execute('QUESTION_HISTORY',self.root,ref=ref,boundary=boundary,progress=progress),lambda value:(self.display_result(value,frozen=True),self.tabs.setCurrentIndex(2)))

    def create_profile(self):
        if self.state is None:return
        form=ProfileForm.create(self)
        try:
            if not form.exec():return
            args=form.result_value;expected=E.revisions(self.base,self.state)
            def done(pair):self.preferred_profile=pair[0]['id'];self.invalidate();self.registryChanged.emit()
            self.run(lambda boundary,progress:save_profile_form(self.root,args,expected),done)
        finally:form.deleteLater()
