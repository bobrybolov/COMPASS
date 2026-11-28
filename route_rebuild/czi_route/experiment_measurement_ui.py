"""Project-scoped D07 numerical workbench. All heavy validation is background work."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
import json
from itertools import combinations

from PySide6.QtCore import QTimer,Qt
from PySide6.QtGui import QColor,QPainter,QPen
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QScrollArea, QHeaderView
from .qt_text import display, QDialog, QFormLayout, QLabel, QComboBox, QPushButton, QTableWidget, QTableWidgetItem, QTextBrowser, QFileDialog, QDoubleSpinBox, QWidget

from . import experiment_comparison as E,experiment_measurement as M
from . import experiment_measurement_registry as R
from .analysis_contracts import read,require,verify_sealed
from .adaptive_ui import Task
from .route_layout import fit_available,compact_combo,guard_form_wheels


def box(items):
    w=QComboBox()
    for label,value in items:w.addItem(label,value)
    return w


FILTER_LABELS={'ALL_IDS':ui('Все объекты'),'WITHOUT_BAD':ui('Без BAD'),'WITHOUT_BAD_OR_CENSORED':ui('Без BAD и усечённых')}
STATUS_LABELS={'COMPARABLE':ui('Сопоставимо'),'DESCRIPTIVE_WITH_LIMITATIONS':ui('Описательно · ограничения'),'UNKNOWN':ui('Неопределён'),'NOT_COMPARABLE':ui('Несопоставимо')}


def reason_text(reasons):
    labels={'PROVENANCE_UNKNOWN':ui('Неполная история модели'),'MEASUREMENT_CONFOUNDED':ui('Различаются модели или условия'),
        'SAMPLING_FRAME_UNKNOWN':ui('Анатомическая сопоставимость не закреплена'),'FIELD_INSTANCE_ONLY':ui('Учёт отдельных полей'),
        'RAW_SCALE_UNRESOLVED':ui('Не закреплена общая шкала RAW'),'RAW_SATURATION_UNKNOWN':ui('Нет оснований оценки насыщения'),
        'RAW_OUTSIDE_LINEAR_RANGE':ui('RAW вне диапазона калибровки'),'RAW_SATURATED':ui('Превышен допуск насыщения'),
        'REGISTERED_UNION_PARTITION_AND_OWNERSHIP_REQUIRED':ui('Нужны зарегистрированные области владения пересекающимися полями; сумма отдельных полей не заменяет объединение'),
        'MISSING_REQUIRED_STRATUM':ui('Не хватает обязательной анатомической страты; веса не перенормируются'),
        'LOCAL_LABELS_NOT_ALIGNED':ui('Нет общего эталона кластеров'),'INCOMPLETE_DECLARED_PAIR':ui('Неполный состав пары'),
        'WAIT_CONFIRMED_QC':ui('Сначала подтвердите состав QC'),
        'NEED_50_COMPLETE_OBJECTS_AND_3_SCENES':ui('Для кластеров нужны 50 полных объектов и 3 сцены')}
    result=[]
    for reason in reasons:
        prefix=reason.split(':')[0]
        text=labels.get(prefix,ui('Не закреплён совместимый reference') if prefix.startswith('REFERENCE_') else reason)
        if text not in result:result.append(text)
    return join_text('; ', (result))


class ProfileForm:
    """Use the existing validated form lifecycle; retain legacy profile creation."""
    @staticmethod
    def create(parent):
        from .experiment_comparison_ui import ProfileForm as Original
        f=Original(parent);f.setWindowTitle(ui('D07 · профиль измерения и сопоставимости'))
        f.support=box([(ui('Сумма экспозиций отдельных полей'),'FIELD_INSTANCE'),(ui('Объединение полей · нужна карта владения'),'REGISTERED_UNION')])
        f.pairs=box([(ui('Полный объявленный состав пары'),'FULL_DECLARED'),(ui('Доступные общие сцены · отдельный estimand'),'AVAILABLE_PAIRED')])
        f.form.addRow(ui('Учёт перекрытия полей'),f.support);f.form.addRow(ui('Покрытие пары'),f.pairs)
        evidence=f.path(ui('Файл независимого эталона RAW (при импорте)'))
        original=f.value
        f.reference_paths={kind:f.path(ui('Закреплённый reference · ')+kind+ui(' (опционально)')) for kind in ('Z','P16','CLUSTERS','SPATIAL')}
        f.value=lambda:dict(original(),schema=M.NORMALIZATION,support_interpretation=f.support.currentData(),pair_coverage=f.pairs.currentData(),
            calibration_evidence_path=evidence.text().strip() or None,reference_paths={k:w.text().strip() for k,w in f.reference_paths.items() if w.text().strip()})
        f.form.addRow(QLabel(ui('40 мкм: один scale родительской опоры. Остаточная опора: Ω минус union B.\n'
                            'Для общей шкалы RAW выберите закреплённую калибровку. При первом импорте приложите указанный в ней файл эталона. '
                            'Проверяются семейство съёмки, диапазон и насыщение.')))
        contents=QWidget();inner=QVBoxLayout(contents)
        while f.body.count()>1:
            item=f.body.takeAt(0)
            if item.layout():item.layout().setParent(None);inner.addLayout(item.layout())
            elif item.widget():inner.addWidget(item.widget())
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(contents);f.body.insertWidget(0,scroll)
        guard_form_wheels(f)
        fit_available(f,800,650);return f


def save_profile_form(root,args,expected):
    """Shared typed form producer; selected evidence is never an executable formula."""
    value={k:v for k,v in args.items() if k not in (
        'label','frame_path','frame_kind','calibration_path','calibration_evidence_path','reference_paths')}
    if args['frame_path']:value['frame']=dict(scope=args['frame_kind'],evidence=E.M.capture(root,args['frame_path']))
    evidence=args.get('calibration_evidence_path')
    require(not evidence or args['calibration_path'],'RAW_SCALE_UNRESOLVED',ui('Выберите профиль калибровки для файла эталона.'))
    if args['calibration_path']:
        value['raw_calibration']=M.import_calibration(root,args['calibration_path'],evidence)
    value['references']={kind:read(path) for kind,path in args['reference_paths'].items()}
    return E.save_profile(root,value,expected=expected,label='D07 · '+args['label'])


class ComparisonPlot(QWidget):
    def __init__(self,parent=None):super().__init__(parent);self.rows=[];self.setMinimumHeight(150)
    def set_rows(self,rows):self.rows=rows;self.update()
    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#fafcfb'));p.setPen(QColor('#344b4a'))
        groups={k:[r['result'].get(k) for r in self.rows if isinstance(r['result'].get(k),(float,int))] for k in ('observed_value','value')}
        if not any(groups.values()):p.drawText(self.rect(),Qt.AlignCenter,display(ui('Нет численных оснований: причины приведены в таблице')));return
        p.drawText(190,16,display(ui('Исходное наблюдение')));p.drawText(int(self.width()/2)+70,16,
            display(ui('Выбранная нормализация / 40 мкм') if any(r['query']['depth']!='OBSERVED_CORE' for r in self.rows) else ui('Выбранная нормализация')))
        for i,r in enumerate(self.rows):
            y=35+i*(self.height()-45)/max(1,len(self.rows));q=r['query']
            p.setPen(QColor('#344b4a'));p.drawText(5,int(y)+5,display((ui('40 мкм') if q['depth']!='OBSERVED_CORE' else ui('Набл.'))+' · '+FILTER_LABELS[q['filter']]))
            for j,key in enumerate(('observed_value','value')):
                value=r['result'].get(key);values=groups[key]
                if not isinstance(value,(float,int)):continue
                lo=min(0.,min(values));hi=max(values);span=hi-lo or 1.
                left=190+j*(self.width()-200)/2;right=left+(self.width()-200)/2-120
                x=left+(value-lo)/span*(right-left)
                p.setPen(QPen(QColor('#256b92') if j==0 else QColor('#b56727'),2));p.drawEllipse(int(x)-4,int(y)-4,8,8)
                # Full units remain in the table; reserve plot space for the
                # complete number even when the unit name is long.
                p.drawText(int(x)+9,int(y)+5,f'{value:.5g}')


class MeasurementDialog(QDialog):
    def __init__(self,root,project_id,parent=None):
        super().__init__(parent);self.root=Path(root);self.pid=project_id;self.task=None;self.results=[];self.current=None
        self.pending_reload=False;self.preferred_profile=None;self.inline_profiles={};self.input_revision=0
        self.setAttribute(Qt.WA_DeleteOnClose,True)
        self.setObjectName('experiment-measurement');self.setWindowTitle(ui('COMPASS · D07 · измерения и сопоставимость'))
        self.resize(1190,850);layout=QVBoxLayout(self)
        self.context=QLabel();self.context.setWordWrap(True);self.context.setStyleSheet('font-size:17px;padding:8px;background:#e7f2ee');layout.addWidget(self.context)
        form=QFormLayout();layout.addLayout(form)
        self.binding=QComboBox();self.profiles=QComboBox();self.profiles.addItem(ui('D07 · фактические поля; без RAW bridge'),None)
        bar=QHBoxLayout();bar.addWidget(self.profiles,1);self.new=QPushButton(ui('Новый профиль…'));bar.addWidget(self.new)
        form.addRow(ui('Закреплённая сводка'),self.binding);form.addRow(ui('Профиль нормализации'),bar)
        names=dict(DENSITY=ui('Плотность обнаружений'),RATIO_N_RESIDUAL=ui('Отношение плотностей · остаточная опора'),RATIO_V_RESIDUAL=ui('Отношение объёмных долей · остаточная опора'),
            MORPH_MEDIAN=ui('Морфометрия · медиана'),OBJECT_RAW_MEDIAN=ui('Объектный RAW · медиана'),NN_MEDIAN=ui('Ближайший сосед · медиана'),P16_BAD_UPPER=ui('P16 · верхняя граница BAD'),Z_ER=ui('Представимость Z · O/E'))
        self.metric_box=box([(names.get(m,m),m) for m in R.METRICS]);self.metric_box.setCurrentIndex(self.metric_box.findData('DENSITY'))
        self.channel=QComboBox();self.domain=box([(d,d) for d in M.L.DOMAINS]);self.count=box([(c,c) for c in M.L.COUNTS]);self.count.setCurrentIndex(self.count.findData('N_anchor'))
        self.cohort=box([(x,x) for x in M.L.COHORTS]);self.cohort.setCurrentIndex(self.cohort.findData('QC_SELECTED'))
        self.feature=box([(x,x) for x in ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3')])
        self.family=QComboBox();self.family.addItem(ui('Все семьи · RAW раздельно'),None);self.family_map={}
        self.component=box([(str(i),i) for i in range(12)]);self.cluster_mode=box([(ui('Морфофлуоресценция'),'MORPHOLOGY_FLUORESCENCE'),(ui('Морфология'),'MORPHOLOGY')]);self.radius=QDoubleSpinBox();self.radius.setRange(.01,100.);self.radius.setValue(5.)
        line=QHBoxLayout()
        for w in (self.metric_box,self.channel,self.domain,self.count,self.cohort):line.addWidget(w)
        form.addRow(ui('Показатель / канал / область / счёт / состав'),line)
        line=QHBoxLayout()
        for label,w in [(ui('Признак'),self.feature),(ui('Компонент'),self.component),(ui('Радиус, мкм'),self.radius),(ui('Съёмка'),self.family)]:line.addWidget(QLabel(label));line.addWidget(w)
        form.addRow(ui('Опции зарегистрированного endpoint'),line)
        form.addRow(ui('Семейство кластеров · исходные component IDs от 0'),self.cluster_mode)
        note=QLabel(ui('Наблюдение и 40 мкм показываются раздельно. ALL / без BAD / без BAD и усечённых используют исходные ID.\n'
            'Координаты, размеры объектов и пространственные радиусы не масштабируются. Нет RAW bridge — удерживается RAW, а не независимый count.'))
        note.setWordWrap(True);layout.addWidget(note)
        buttons=QHBoxLayout();layout.addLayout(buttons)
        self.run=QPushButton(ui('Проверить и сравнить варианты'));self.run.setObjectName('measurementPreview');buttons.addWidget(self.run)
        self.export=QPushButton(ui('Сохранить точный результат…'));self.open=QPushButton(ui('Открыть сохранённый…'));buttons.addWidget(self.export);buttons.addWidget(self.open);buttons.addStretch()
        inputs=QPushButton(ui('Исходные снимки и измерения…'));buttons.addWidget(inputs)
        inputs.clicked.connect(self.open_input_passports)
        self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels([ui('Объекты'),ui('Глубина'),ui('Наблюдаемое'),ui('Результат'),ui('Единицы'),ui('Допуск'),ui('Причина')])
        self.table.setMinimumHeight(210);self.table.horizontalHeader().setSectionResizeMode(6,QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows);layout.addWidget(self.table,1)
        self.plot=ComparisonPlot();layout.addWidget(self.plot)
        self.detail=QTextBrowser();layout.addWidget(self.detail,1)
        self.status=QLabel(ui('Выберите закреплённый результат.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        self.metric_box.currentIndexChanged.connect(self.channels);self.run.clicked.connect(self.calculate);self.new.clicked.connect(self.new_profile)
        self.channel.currentIndexChanged.connect(self.families);self.binding.currentIndexChanged.connect(self.families)
        self.export.clicked.connect(self.save);self.open.clicked.connect(self.open_saved);self.table.currentCellChanged.connect(self.select)
        for w in (self.binding,self.profiles,self.metric_box,self.channel,self.domain,self.count,self.cohort,self.feature,self.component,self.cluster_mode,self.family):
            w.currentIndexChanged.connect(self.invalidate)
        self.radius.valueChanged.connect(self.invalidate)
        self.clock=QTimer(self);self.clock.timeout.connect(self.tick);self.clock.start(750);self.seconds=0
        for w in (self.metric_box,self.channel,self.domain,self.count,self.cohort,self.feature,self.component,self.family,self.profiles):compact_combo(w,13)
        guard_form_wheels(self)
        self.channels();self.reload();fit_available(self,1190,850)

    def open_input_passports(self):
        from .analysis_input_ui import InputDialog
        if not hasattr(self,'input_dialog'):
            self.input_dialog=InputDialog(self,experiment=self.root)
        self.input_dialog.show();self.input_dialog.raise_()

    def channels(self):
        old=self.channel.currentData();self.channel.clear()
        pairs=list(zip(M.L.TARGETS,M.L.TARGETS[1:])) if 'RESIDUAL' in self.metric_box.currentData() else list(combinations(M.L.TARGETS,2))
        choices=[(join_text('/', (p)),join_text('/', (p))) for p in pairs] if self.metric_box.currentData() in R.PAIR else [(t,t) for t in M.L.TARGETS]
        for label,value in choices:self.channel.addItem(label,value)
        i=self.channel.findData(old);self.channel.setCurrentIndex(max(0,i))
        metric=self.metric_box.currentData();self.feature.setEnabled(metric=='MORPH_MEDIAN');self.component.setEnabled(metric=='CLUSTER_SHARE');self.cluster_mode.setEnabled(metric=='CLUSTER_SHARE');self.radius.setEnabled(metric.startswith('SPATIAL_'))

    def families(self):
        current=self.family.currentData();self.family.clear();self.family.addItem(ui('Все семьи · RAW раздельно'),None)
        for f in self.family_map.get(self.binding.currentData(),{}).get(self.channel.currentData(),[]):
            self.family.addItem(f,f)
        self.family.setCurrentIndex(max(0,self.family.findData(current)))

    def invalidate(self,*_):
        self.input_revision+=1;self.current=None;self.results=[];self.table.setRowCount(0);self.detail.clear();self.plot.set_rows([])
        self.export.setEnabled(False)
        if not self.task:self.status.setText(ui('Настройки изменены. Проверьте варианты для нового выбора.'))

    def work(self,fn,done):
        if self.task:return
        self.seconds=0;self.task=Task(fn,self);task=self.task
        def accept(value):
            try:done(value)
            except Exception as error:self.status.setText(diagnostic(error))
        task.done.connect(accept);task.failed.connect(lambda e:self.status.setText(diagnostic(e)))
        def finish():
            # Release closures on the GUI thread. A closed workbench must not
            # survive in a Task.fn/signal cycle until a worker triggers Python GC.
            self.task=None;task.fn=None
            task.done.disconnect();task.failed.disconnect();task.finished.disconnect()
            task.deleteLater();self.tick()
            if self.pending_reload:self.pending_reload=False;QTimer.singleShot(0,self.reload)
        task.finished.connect(finish);task.start();self.tick()

    def tick(self):
        busy=self.task is not None
        for w in (self.binding,self.profiles,self.run,self.new,self.open):w.setEnabled(not busy)
        for w in (self.metric_box,self.channel,self.domain,self.count,self.cohort,self.family):w.setEnabled(not busy)
        self.new.setEnabled(not busy and not (getattr(self,'base',None) or {}).get('_portable'))
        metric=self.metric_box.currentData()
        self.feature.setEnabled(not busy and metric=='MORPH_MEDIAN')
        self.component.setEnabled(not busy and metric=='CLUSTER_SHARE');self.cluster_mode.setEnabled(not busy and metric=='CLUSTER_SHARE')
        self.radius.setEnabled(not busy and metric.startswith('SPATIAL_'))
        self.export.setEnabled(not busy and bool(self.current))
        if busy:self.seconds+=1;self.status.setText(ui('Проверяются численные вклады и причины допуска… {0:.0f} с', (self.seconds * 0.75)))

    def reload(self):
        def inspect():
            base=E.M.read(self.root);state=E.read_registry(self.root,base);pid=E.M.canonical(base,self.pid)
            families={}
            for ref in state['bindings'].get(pid,[]):
                _,b=M.L.B.open_binding(self.root,ref)
                families[ref['id']]={t:sorted({f for s in b['scenes'].values() for f in s['families'].get(t,[]) if f}) for t in M.L.TARGETS}
            profiles={k:v for k,v in state['profiles'].items() if M.load_profile(self.root,v)['schema']==M.NORMALIZATION}
            return base,state,E.members(base,state)[pid],families,profiles
        def draw(values):
            self.base,self.state,self.member,self.family_map,profiles=values;self.pid=self.member['project_id']
            self.context.setText(self.member['label']+' · biological ID '+self.member['biological_unit_id']+' · UUID '+self.pid)
            self.binding.clear()
            for ref in self.state['bindings'].get(self.pid,[]):self.binding.addItem(ref['id'][:16],ref['id'])
            self.binding.setCurrentIndex(self.binding.count()-1)
            active=self.preferred_profile or self.profiles.currentData();self.preferred_profile=None
            self.profiles.clear();self.profiles.addItem(ui('D07 · фактические поля; без RAW bridge'),None)
            for k,v in profiles.items():self.profiles.addItem(v.get('label',k) + ' · '+k[:8],k)
            for k,v in self.inline_profiles.items():
                if k not in profiles:self.profiles.addItem(ui('Сохранённый профиль · ')+k[:8],k)
            self.profiles.setCurrentIndex(max(0,self.profiles.findData(active)))
            self.families()
            self.status.setText(ui('Выберите показатель и проверьте варианты.') if self.binding.count() else ui('WAIT_ANALYSIS · ещё нет закреплённой численной сводки проекта.'))
        self.work(inspect,draw)

    def query(self):
        metric=self.metric_box.currentData();q=dict(metric=metric,target=self.channel.currentData(),domain=self.domain.currentData(),count_rule=self.count.currentData(),cohort=self.cohort.currentData(),family=self.family.currentData())
        if metric=='MORPH_MEDIAN':q['feature']=self.feature.currentData()
        if metric=='CLUSTER_SHARE':q.update(component=self.component.currentData(),cluster_mode=self.cluster_mode.currentData())
        if metric.startswith('SPATIAL_'):q['radius_um']=self.radius.value()
        return q

    def calculate(self):
        bid=self.binding.currentData();q=self.query();profile_id=self.profiles.currentData();pid=self.pid
        if not bid:self.status.setText(ui('WAIT_ANALYSIS · сначала закрепите сводку после QC.'));return
        expected=E.revisions(self.base,self.state)
        revision=self.input_revision
        def compute():
            profile=M.load_profile(self.root,self.state['profiles'][profile_id]) if profile_id in self.state['profiles'] else self.inline_profiles.get(profile_id,{})
            rows=[]
            depths=M.L.DEPTHS if R.endpoint(q['metric'])['depth_model']!='OBSERVED_DESCRIPTOR_ONLY' else ('OBSERVED_CORE',)
            for depth in depths:
                for objects in M.L.FILTERS:
                    rows.append(M.preview(self.root,pid,bid,dict(q,depth=depth,filter=objects),profile))
            base=E.M.read(self.root)
            require(E.revisions(base,E.read_registry(self.root,base))==expected,'COMPARISON_STALE',ui('Редакция изменилась во время preview; обновите окно.'))
            return rows
        def draw_if_current(rows):
            if self.input_revision!=revision:self.status.setText(ui('Выбор изменился; прежний фоновой результат не принят.'));return
            self.draw(rows)
        self.work(compute,draw_if_current)

    def draw(self,rows):
        self.results=rows;self.current=None;self.detail.clear();self.table.blockSignals(True);self.table.setRowCount(len(rows));self.plot.set_rows(rows)
        for i,v in enumerate(rows):
            r=v['result'];q=v['query'];reason=join_text('; ', (v['eligibility_reasons']))
            cols=[FILTER_LABELS[q['filter']],ui('40 мкм') if q['depth']!='OBSERVED_CORE' else ui('Наблюдение'),str(r['observed_value']) if r['observed_value'] is not None else ui('Недоступно'),str(r['value']) if r['value'] is not None else ui('Недоступно'),r.get('unit') or r.get('observed_unit') or '—',STATUS_LABELS[v['comparability_status']],reason_text(v['eligibility_reasons']) or ui('Доступно')]
            for j,text in enumerate(cols):
                item=QTableWidgetItem(text);item.setToolTip(text);self.table.setItem(i,j,item)
            self.table.item(i,6).setToolTip(reason)
        for j in range(6):self.table.resizeColumnToContents(j)
        if rows:self.table.selectRow(0)
        self.table.blockSignals(False)
        if rows:self.select(0)
        self.status.setText(ui('Варианты проверены. Численные результаты и причины сохраняются отдельно от старых привязок.'))

    def select(self,row,*_):
        if 0<=row<len(self.results):
            self.current=self.results[row];r=self.current['result']
            self.detail.setPlainText(ui('Показатель: ')+r['metric_id']+ui(' · результат: ')+(str(r['value']) if r['value'] is not None else ui('Недоступно'))+' '+str(r.get('unit') or '')+'\n'+
                ui('Числитель: ')+(str(r['numerator']) if r['numerator'] is not None else '—')+ui(' · знаменатель: ')+(str(r['denominator']) if r['denominator'] is not None else '—')+'\n'+
                ui('Опора: ')+str(r['support_interpretation'])+ui(' · поколение: ')+r['generation']+'\n'+
                ui('Причины: ')+(reason_text(self.current['eligibility_reasons']) or ui('Допуск подтверждён'))+ui('\n\nТочные ссылки и условия:\n')+
                json.dumps(r,ensure_ascii=False,indent=2))

    def display_saved(self,value):
        q=value['query'];profile=value['profile'];self.inline_profiles[profile['id']]=profile
        fields=(self.binding,self.profiles,self.metric_box,self.channel,self.domain,self.count,self.cohort,self.feature,self.component,self.cluster_mode,self.family,self.radius)
        blocked=[w.blockSignals(True) for w in fields]
        try:
            def choose(w,v):
                i=w.findData(v)
                if i<0:w.addItem(str(v),v);i=w.count()-1
                w.setCurrentIndex(i)
            choose(self.binding,value['result']['binding_id']);choose(self.metric_box,q['metric']);self.channels()
            choose(self.channel,q['target']);self.families()
            for widget,key in ((self.domain,'domain'),(self.count,'count_rule'),(self.cohort,'cohort'),(self.family,'family'),
                               (self.feature,'feature'),(self.component,'component'),(self.cluster_mode,'cluster_mode')):
                if key in q:choose(widget,q[key])
            if 'radius_um' in q:self.radius.setValue(q['radius_um'])
            if self.profiles.findData(profile['id'])<0:self.profiles.addItem(ui('Сохранённый профиль · ')+profile['id'][:8],profile['id'])
            choose(self.profiles,profile['id'])
        finally:
            for w,b in zip(fields,blocked):w.blockSignals(b)
        self.draw([value]);self.status.setText(ui('Открыт сохранённый численный результат. Для нового расчёта проверьте варианты; сервер не требуется.'))

    def new_profile(self):
        form=ProfileForm.create(self)
        if not form.exec():return
        args=form.result_value;expected=E.revisions(self.base,self.state)
        def create():return save_profile_form(self.root,args,expected)
        def done(result):self.preferred_profile=result[0]['id'];self.pending_reload=True
        self.work(create,done)

    def save(self):
        if not self.current:return
        path,_=QFileDialog.getSaveFileName(self,ui('Сохранить численное измерение'),'D07-measurement.json','JSON (*.json)')
        if path:
            value=self.current;self.work(lambda:M.save_preview(path,value),lambda _:self.status.setText(ui('Точный результат сохранён: ')+path))

    def open_saved(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Открыть закреплённый preview'),'','JSON (*.json)')
        if not path:return
        def verify():
            value=verify_sealed(read(path),'compass.experiment-measurement-preview/2')
            require(value['project_id']==self.pid,'ANALYSIS_PROJECT',ui('Preview другого проекта.'))
            base=E.M.read(self.root);state=E.read_registry(self.root,base)
            ref=next((r for r in state['bindings'].get(self.pid,[]) if r['id']==value['result']['binding_id']),None)
            require(ref,'WAIT_ANALYSIS',ui('Исходная численная привязка отсутствует.'))
            _,binding=M.L.B.open_binding(self.root,ref)
            require(M.B_numeric(binding)==value['result']['source_commits'],'MEASUREMENT_SOURCE_CHANGED',ui('Изменилось numerical замыкание.'))
            return value
        self.work(verify,self.display_saved)

    def closeEvent(self,event):
        if self.task:self.status.setText(ui('Дождитесь завершения проверки.'));event.ignore();return
        if hasattr(self,'input_dialog') and not self.input_dialog.close():
            event.ignore();return
        self.clock.stop();super().closeEvent(event)
