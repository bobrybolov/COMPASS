"""Interactive local CHECK questions and field evidence."""

from .ui_text import ui, join_text, diagnostic
from collections import defaultdict
import json
from pathlib import Path

from PySide6.QtCore import QPointF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialogButtonBox, QGridLayout, QHBoxLayout, QSplitter, QVBoxLayout
from .qt_text import display, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QProgressBar, QSpinBox, QTabWidget, QWidget

from .core import TARGETS
from . import experiment_measurement_registry as R
from .experiment_comparison_sources_ui import METRIC_NAMES, SubsetDialog, passport, reason, text, view
from .experiment_qt import Work, button
from .learning_ui import keep_dialog
from .route_layout import fit_available, guard_form_wheels


CHANNELS = dict(zip(TARGETS,('AF488 / TH','AF647 / NeuN','DAPI')))
LABELS = {
    **METRIC_NAMES,
    'RAW_MASK_ON_SUPPORT':ui('RAW в масках на объём опоры'),
    'NET_ON_SUPPORT':ui('NET в масках на объём опоры'),
    'RAW_COMPLEMENT_ON_SUPPORT':ui('RAW вне масок на объём опоры'),
    'RAW_COMPLEMENT_MEAN':ui('Средний RAW вне масок'),
    'RAW_MASK_SIGNAL_FRACTION':ui('Доля RAW-сигнала в масках'),
    'RAW_SUPPORT_COVERAGE':ui('Охват опоры по RAW'),
    'NET_VOLUME_COVERAGE':ui('Охват масок фоновой поправкой'),
    'RAW_MASK_VOLUME':ui('Объём масок с доступным RAW'),
    'RAW_SUPPORT_VOLUME':ui('Объём опоры с доступным RAW'),
    'DELTA_N':ui('Разность числа объектов A − B'),
    'RATIO_V':ui('Отношение объёмов масок A/B'),
    'RATIO_V_RESIDUAL':ui('Отношение объёмных долей с остаточной опорой'),
    'Z_N':ui('Якоря наблюдаемого CORE'),
    'Z_O':ui('Наблюдаемое число якорей внутри Z-окна'),
    'Z_E':ui('Ожидаемое число якорей внутри Z-окна'),
    'Z_DELTA_PP':ui('Представленность Z · O − E, п.п.'),
    'P16_BAD_K':ui('Доля BAD среди объектов с диагностикой'),
    'P16_BAD_LOWER':ui('Нижняя граница доли BAD'),
    'P16_BAD_UPPER':ui('Верхняя граница доли BAD'),
    'OBJECT_RAW_MEDIAN':ui('Медиана объектного RAW'),
    'SPATIAL_K':ui('Функция K₃(r)'),
    'SPATIAL_g':ui('Парная корреляция g(r)'),
    'SPATIAL_F':ui('Функция пустого пространства F(r)'),
    'M02_SUPPORTS':ui('Физическая опора пары M02'),
}
BLOCKED = {
    'WAIT_LOCAL_NATIVE_RAW':ui('Нужен исходный native RAW этого поля.'),
    'WAIT_NATIVE_RAW_COVERAGE':ui('На выбранной опоре нет приобретённого RAW.'),
    'WAIT_CHECK':ui('Нет численного вклада по объявленным полям.'),
    'INCOMPLETE_CHECK_COVERAGE':ui('Неполный состав или недостаточное физическое покрытие.'),
    'WAIT_COMMON_RAW_SCALE':ui('Нужен проверенный общий профиль RAW.'),
    'CHECK_SCALES_OR_REFERENCES_DIFFER':ui('Результаты принадлежат разным шкалам или эталонам.'),
    'WAIT_CHECK_INDEPENDENCE':ui('Нужна подтверждённая независимость CHECK от TRAIN.'),
    'CHECK_MODEL_AMBIGUOUS':ui('Выберите конкретный снимок CHECK и версию модели.'),
    'WAIT_COMPATIBLE_CHECK_PREDICTION':ui('Нужен совместимый сохранённый прогноз.'),
    'WAIT_P16_DIAGNOSTICS':ui('Нужны логиты и профиль P16 для исходной маски.'),
    'WAIT_FROZEN_CLUSTER_REFERENCE':ui('Нужен общий TRAIN-эталон кластеров.'),
    'CHECK_EMPTY_SUPPORT':ui('Выбранная физическая опора пуста.'),
    'FLUORO_BATCH_OR_MODE_UNKNOWN':ui('Нужна подтверждённая партия окраски.'),
    'BATCH_CONFOUNDED':ui('Партия окраски совпадает с делением на группы.'),
    'FLUORO_MODE_SESSION_OR_BATCH_OUT_OF_SCOPE':ui('Режим, сессия или партия вне закреплённой шкалы.'),
    'FLUORO_DEPTH_MISMATCH':ui('Приобретённая глубина вне условий шкалы.'),
    'TECHNICAL_CHECK_ONLY':ui('Результат предназначен для технической проверки.'),
}
STATE = {'OBSERVED':ui('Наблюдение'),'VALID_ZERO':ui('Наблюдаемый ноль'),'VALID_EMPTY':ui('Пустая опора'),
         'MISSING':ui('Ожидает входы'),'PARTIAL':ui('Неполный состав'),'NOT_RECOMPUTED':ui('Недоступно')}


def why(value):
    return BLOCKED.get(value,reason(value))


def combo(items, name):
    selector=QComboBox()
    selector.setObjectName(name)
    selector.setMinimumContentsLength(15)
    selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    for label,item in items:
        selector.addItem(label,item)
    return selector


def choose(widget,value):
    index=widget.findData(value)
    if index>=0:
        widget.setCurrentIndex(index)


class Plot(QWidget):
    picked=Signal(int)

    def __init__(self,name,parent):
        super().__init__(parent)
        self.setObjectName(name)
        self.setMinimumHeight(130)
        self.series=[]
        self.header=''
        self.empty=ui('Выберите расчёт CHECK')
        self.targets=[]

    def draw(self,series,title,empty=ui('Нет доступных численных точек.')):
        self.series,self.header,self.empty=series,title,empty
        self.update()

    def paintEvent(self,_):
        pen=QPainter(self)
        pen.setRenderHint(QPainter.Antialiasing)
        pen.fillRect(self.rect(),self.palette().base())
        ink=self.palette().text().color()
        pen.setPen(ink)
        pen.drawText(12,21,display(self.header))
        self.targets=[]
        all_points=[point for _,points,_ in self.series for point in points]
        if not all_points:
            pen.drawText(12,47,display(self.empty))
            return
        left,top=81,31
        right,bottom=self.width()-24,self.height()-26
        if right<=left or bottom<=top:
            return
        xs=[p[0] for p in all_points]
        ys=[p[1] for p in all_points]
        xlo,xhi=min(xs),max(xs)
        ylo,yhi=min(0.,min(ys)),max(0.,max(ys))
        if xhi==xlo:
            xlo,xhi=xlo-.5,xhi+.5
        if yhi==ylo:
            yhi=ylo+1.
        fm=pen.fontMetrics()
        for f in (0.,.5,1.):
            yy=bottom-f*(bottom-top)
            pen.setPen(QPen(self.palette().mid().color(),1))
            pen.drawLine(QPointF(left,yy),QPointF(right,yy))
            label=f'{ylo+f*(yhi-ylo):.5g}'
            pen.setPen(ink)
            pen.drawText(QPointF(left-fm.horizontalAdvance(display(label))-6,yy+4),display(label))
        for j,(name, points, lines) in enumerate(self.series):
            color=QColor(('#15766b','#7149a3','#bb7136','#4675a9')[j%4])
            previous=None
            pen.setPen(QPen(color,2))
            for x,y,capt,index in points:
                point=QPointF(left+8+(right-left-16)*(x-xlo)/(xhi-xlo),
                              bottom-3-(bottom-top-8)*(y-ylo)/(yhi-ylo))
                if lines and previous is not None:
                    pen.drawLine(previous,point)
                pen.setBrush(color)
                pen.drawEllipse(point,4,4)
                if capt:
                    label=fm.elidedText(display(capt),Qt.ElideRight,95)
                    lx=min(self.width()-fm.horizontalAdvance(display(label))-4,max(0.,point.x()-24))
                    pen.drawText(QPointF(lx,bottom+17),display(label))
                if index is not None:
                    self.targets.append((point,index))
                previous=point
            pen.drawText(QPointF(right-112*j-fm.horizontalAdvance(display(name)),top+13),display(name))

    def mousePressEvent(self,event):
        if event.button()!=Qt.LeftButton or not self.targets:
            return
        pair=min(self.targets,key=lambda p:(p[0]-event.position()).manhattanLength())
        if (pair[0]-event.position()).manhattanLength()<24:
            self.picked.emit(pair[1])


class GroupDialog(QDialog):
    def __init__(self,animals,groups,parent):
        super().__init__(parent)
        self.setWindowTitle(ui('Группы животных CHECK'))
        layout=QFormLayout(self)
        self.lists=[]
        for name,assig in zip(('A','B'),groups,strict=True):
            w=QListWidget()
            for a in animals:
                p=a['project_id']
                entry=QListWidgetItem(a['title']+' · '+passport(a['passport']))
                entry.setData(Qt.UserRole,p)
                entry.setCheckState(Qt.Checked if p in assig else Qt.Unchecked)
                w.addItem(entry)
            layout.addRow(ui('Группа ')+name,w)
            self.lists.append(w)
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        fit_available(self,540,470)

    def selected(self):
        return [[w.item(i).data(Qt.UserRole) for i in range(w.count()) if w.item(i).checkState()==Qt.Checked]
                for w in self.lists]


class MeasurementDialog(QDialog):
    def __init__(self,root,initial,catalog,parent):
        super().__init__(parent)
        self.root=Path(root)
        self.catalog=catalog
        self.options={}
        self.scope=None
        self.task=None
        self.closing=False
        self.frozen=False
        self.doc=None
        self.groups=None
        self.views=[]
        self.setWindowTitle(ui('COMPASS · локальные измерения CHECK'))
        outer=QVBoxLayout(self)
        controls=QGridLayout()
        outer.addLayout(controls)
        self.measure_selector=combo([(LABELS.get(t,t),t) for t in (*R.METRICS,*R.DONOR,*R.RAW_EXTRA)],'localCheckMetric')
        self.source=combo([],'localCheckSource')
        self.channel=combo(list((label,t) for t,label in CHANNELS.items()),'localCheckChannel')
        self.donor=combo(list((label,t) for t,label in CHANNELS.items()),'localCheckDonor')
        self.support=combo([(ui('Наблюдаемый CORE'),'CORE'),(ui('Внутренняя рамка P10'),'P10')],'localCheckSupport')
        self.count=combo([(ui('Якорь'),'N_anchor'),(ui('Пересекает область'),'N_intersect'),(ui('Якорь P10'),'N_P10')],'localCheckCount')
        self.filters=combo([(ui('Все исходные ID'),'ALL_IDS'),(ui('Полные наблюдаемые ID'),'COMPLETE_IDS')],'localCheckFilter')
        self.feature=combo([(n,k) for n,k in [(ui('Объём'),'volume_um3'),(ui('Эквивалентный диаметр'),'equivalent_diameter_um'),
                        (ui('Отношение осей L1/L2'),'axis_ratio_L1_L2'),(ui('Отношение осей L2/L3'),'axis_ratio_L2_L3')]],'localCheckFeature')
        self.radii=QDoubleSpinBox()
        self.radii.setObjectName('localCheckRadius')
        self.radii.setRange(.01,1000.)
        self.radii.setValue(5.)
        self.radii.setSuffix(ui(' мкм'))
        self.cluster_mode=combo([(ui('Морфология'),'MORPHOLOGY'),(ui('С флуоресценцией'),'MORPHOLOGY_FLUORESCENCE')],'localCheckClusterMode')
        self.component=QSpinBox()
        self.component.setRange(0,5)
        self.profiles=combo([(ui('Native RAW по режимам'),None)],'localCheckProfiles')
        self.relatives=combo([(ui('Единственный совместимый вопрос'),None)],'localCheckRawQuestion')
        self.models=combo([(ui('Единственный совместимый отчёт'),None)],'localCheckPredictions')
        self.model_version=combo([(ui('Единственная совместимая версия'),None)],'localCheckModelVersion')
        self.mode=combo([('W','W'),('RAW','RAW')],'localCheckMode')
        self.variables=[]
        for i,(label,w) in enumerate(((ui('Показатель'),self.measure_selector),(ui('Источник'),self.source),
                    (ui('Канал'),self.channel),(ui('Донор'),self.donor),(ui('Опора'),self.support),
                    (ui('Счёт'),self.count),('ID',self.filters),(ui('Признак'),self.feature),(ui('Радиус r'),self.radii),
                    (ui('Пространство признаков'),self.cluster_mode),(ui('Компонента'),self.component),
                    (ui('Шкала RAW'),self.profiles),(ui('Вопрос M06b'),self.relatives),(ui('Снимок CHECK'),self.models),
                    (ui('Версия'),self.model_version),(ui('Вход модели'),self.mode))):
            col=(i%4)*2
            title=QLabel(label)
            controls.addWidget(title,i//4,col)
            controls.addWidget(w,i//4,col+1)
            self.variables.append((title,w))
        bar=QHBoxLayout()
        outer.addLayout(bar)
        self.run=button(ui('Рассчитать выбранный CHECK'),self.calculate,bar,'localCheckRun')
        self.scope_button=button(ui('Подмножество…'),self.subset,bar,'localCheckSubset')
        self.groups_button=button(ui('Группы A/B…'),self.pick_groups,bar,'localCheckGroups')
        bar.addStretch()
        button(ui('Открыть измерение…'),self.open_archive,bar,'localCheckOpen')
        self.store_button=button(ui('Сохранить JSON…'),self.save_archive,bar,'localCheckSave')
        self.help=QLabel()
        self.help.setObjectName('localCheckDefinition')
        self.help.setTextFormat(Qt.PlainText)
        self.help.setWordWrap(True)
        outer.addWidget(self.help)
        self.result_caption=QLabel()
        self.result_caption.setWordWrap(True)
        self.result_caption.hide()
        outer.addWidget(self.result_caption)
        split=QSplitter(Qt.Vertical)
        outer.addWidget(split,1)
        self.animals,self.animals_data=view('localCheckAnimals',
            (ui('Животное'),ui('Паспорт'),ui('Значение'),ui('Единица'),ui('Числитель'),ui('Знаменатель'),ui('Поля'),ui('Статус / причина')),
            (143,135,95,89,104,108,66),self)
        split.addWidget(self.animals)
        self.charts=QTabWidget()
        split.addWidget(self.charts)
        self.project_plot=Plot('localCheckPlot',self)
        self.charts.addTab(self.project_plot,ui('По животным'))
        self.field_plot=Plot('localCheckFieldPlot',self)
        self.charts.addTab(self.field_plot,ui('Профиль поля'))
        self.panels,self.panel_data=view('localCheckScalePanels',
            (ui('Шкала / профиль'),ui('Значение'),ui('Единица'),ui('Числитель'),ui('Знаменатель'),ui('Поля'),ui('Состояние')),
            (235,95,90,110,110,65),self)
        self.charts.addTab(self.panels,ui('Шкалы выбранного животного'))
        self.fields,self.fields_data=view('localCheckFields',
            ('CHECK',ui('Значение'),ui('Единица'),ui('Числитель'),ui('Знаменатель'),ui('Состояние'),ui('Основание')),
            (137,98,91,110,112,137),self)
        split.addWidget(self.fields)
        split.setSizes([154,180,220])
        row=QHBoxLayout()
        outer.addLayout(row)
        self.inspector=button(ui('Опора и маски XY/XZ/YZ…'),self.inspect,row,'localCheckInspect')
        self.more=button(ui('Основания и адреса…'),self.proof,row,'localCheckProof')
        self.wait=button(ui('Недостающие входы…'),self.missing,row,'localCheckMissing')
        row.addStretch()
        button(ui('Закрыть'),self.close,row,'localCheckClose')
        self.effect=QLabel()
        self.effect.setObjectName('localCheckEffect')
        self.effect.setWordWrap(True)
        outer.addWidget(self.effect)
        self.status=QLabel()
        self.status.setObjectName('localCheckStatus')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.progress=QProgressBar()
        self.progress.hide()
        outer.addWidget(self.progress)
        self.animals.selectionModel().currentRowChanged.connect(self.select_animal)
        self.fields.selectionModel().currentRowChanged.connect(self.select_field)
        self.project_plot.picked.connect(self.animals.selectRow)
        for w in (self.measure_selector,self.source,self.channel,self.donor,self.count,self.support,self.models):
            w.currentIndexChanged.connect(self.controls)
        with QSignalBlocker(self.measure_selector), QSignalBlocker(self.channel), QSignalBlocker(self.donor):
            choose(self.measure_selector,initial['metric'])
            choose(self.channel,initial['channels'][0])
            choose(self.donor,initial['channels'][-1] if len(initial['channels'])==2 else TARGETS[1])
        if initial['metric']=='DENSITY':
            choose(self.count,'N_P10')
        self.controls()
        choose(self.source,initial['source'])
        fit_available(self,1250,815)
        guard_form_wheels(self)
        self.work(self.load_options,self.accept_options,ui('Чтение закреплённых редакций…'))

    def load_options(self,boundary,_):
        from .experiment_check_measurements import options
        return options(self.root,boundary)

    def accept_options(self,value):
        self.options=value
        self.status.setText(ui('Выберите меру и запустите локальный расчёт.'))

    def controls(self,*_):
        from .experiment_check_metrics import SUPPORT_COUNTS, is_raw_metric
        from .experiment_check_geometry import SPATIAL,Z_METRICS

        metric=self.measure_selector.currentData()
        contract=R.source_contract(metric)
        source=self.source.currentData()
        choices=[s for s in (R.MANUAL,R.RAW,R.MODEL) if s in contract['routes']]
        if choices!=[self.source.itemData(i) for i in range(self.source.count())]:
            with QSignalBlocker(self.source):
                self.source.clear()
                for key in choices:
                    self.source.addItem(R.SOURCE_NAMES[key],key)
                choose(self.source,source if source in choices else choices[0])
        source=self.source.currentData()
        target=self.channel.currentData()
        pair=contract['channels']=='ORDERED_PAIR'
        if pair and target==self.donor.currentData():
            with QSignalBlocker(self.donor):
                self.donor.setCurrentIndex((self.channel.currentIndex()+1)%len(TARGETS))
        if pair and metric in (*R.DONOR,'RATIO_V_RESIDUAL','RATIO_N_RESIDUAL') and target==TARGETS[-1]:
            with QSignalBlocker(self.channel):
                choose(self.channel,TARGETS[0])
            target=TARGETS[0]
        if pair and metric in (*R.DONOR,'RATIO_V_RESIDUAL','RATIO_N_RESIDUAL'):
            with QSignalBlocker(self.donor):
                choose(self.donor,TARGETS[TARGETS.index(target)+1])
        uses_count=metric in SUPPORT_COUNTS
        choices=[(ui('Якорь'),'N_anchor'),(ui('Якорь P10'),'N_P10')]
        if metric!='M02_ANCHORS_IN_DONOR':
            choices.insert(1,(ui('Пересекает область'),'N_intersect'))
        count=self.count.currentData()
        if [key for _,key in choices]!=[self.count.itemData(i) for i in range(self.count.count())]:
            with QSignalBlocker(self.count):
                self.count.clear()
                for label,key in choices:
                    self.count.addItem(label,key)
                choose(self.count,count)
        if uses_count and self.count.currentData()=='N_P10':
            if self.sender() is self.support and self.support.currentData()=='CORE':
                with QSignalBlocker(self.count):
                    choose(self.count,'N_anchor')
            else:
                with QSignalBlocker(self.support):
                    choose(self.support,'P10')
        if metric=='CLUSTER_SHARE' or metric in (*Z_METRICS,*R.RAW_EXTRA):
            with QSignalBlocker(self.support):
                choose(self.support,'P10' if metric=='CLUSTER_SHARE' else 'CORE')
        model=source==R.MODEL
        visible={self.measure_selector,self.source,self.channel}
        visible |= {self.donor} if pair else set()
        if not model and metric not in R.RAW_EXTRA:
            visible.add(self.filters)
            if metric not in (*Z_METRICS,'CLUSTER_SHARE'):
                visible.add(self.support)
        if uses_count:
            visible.add(self.count)
        if metric=='MORPH_MEDIAN':
            visible.add(self.feature)
        if metric in SPATIAL:
            visible.add(self.radii)
        if metric=='CLUSTER_SHARE':
            visible.update((self.cluster_mode,self.component))
        if is_raw_metric(metric):
            visible.add(self.profiles)
        if metric in R.RAW_EXTRA:
            visible.add(self.relatives)
        if model:
            visible.update((self.models,self.model_version,self.mode))
        for label,w in self.variables:
            label.setVisible(w in visible)
            w.setVisible(w in visible)
        self.update_options(target)
        ready=self.task is None and not self.closing
        for _,w in self.variables:
            w.setEnabled(ready and not self.frozen)
        self.run.setEnabled(ready)
        self.run.setText(ui('К текущим источникам') if self.frozen else ui('Рассчитать выбранный CHECK'))
        self.scope_button.setEnabled(ready and bool(self.catalog) and not self.frozen)
        self.groups_button.setEnabled(ready and self.doc is not None and not self.frozen)
        self.store_button.setEnabled(ready and self.doc is not None)
        name=LABELS.get(metric,metric)
        terms=(name, contract['formula'],contract['unit'],self.scope['label'] if self.scope else ui('Состав CHECK проекта'))
        self.help.setText(join_text(' · ', (t for t in terms if t)))
        self.select_field()

    def update_options(self,target):
        profiles=self.options.get('profiles',{})
        direct=self.options.get('direct',{})
        raw=self.options.get('raw',{})
        plans=self.options.get('plans',[])
        values=[(p['title'],p['report_id']) for p in plans if p['report_id'] and any(m['target']==target for m in p['models'])]
        for widget,default,items in (
                (self.profiles,ui('Native RAW по режимам'),
                 [(r.get('label') or r['id'][:12],k) for k,r in profiles.items()]
                 + [('M06b · '+r['environment']+' · '+k[:10],k) for k,r in direct.items() if r['target']==target]),
                (self.relatives,ui('Единственный совместимый вопрос'),[((r.get('label') or r['id'][:12])+' · '+r['environment'],k)
                    for k,r in raw.items() if r['target']==target]),
                (self.models,ui('Единственный совместимый отчёт'),values)):
            current=widget.currentData()
            with QSignalBlocker(widget):
                widget.clear()
                widget.addItem(default,None)
                for label,key in items:
                    widget.addItem(label,key)
                choose(widget,current)
        plan=self.models.currentData()
        modes={m['id']:m for p in plans if plan is None or p['report_id']==plan for m in p['models'] if m['target']==target}
        chosen=self.model_version.currentData()
        with QSignalBlocker(self.model_version):
            self.model_version.clear()
            self.model_version.addItem(ui('Единственная совместимая версия'),None)
            for key,m in modes.items():
                self.model_version.addItem(m['name']+' · '+(m['weights'] or key)[:12],key)
            choose(self.model_version,chosen)

    def request(self):
        code=self.measure_selector.currentData()
        t=self.channel.currentData()
        pair=R.source_contract(code)['channels']=='ORDERED_PAIR'
        return dict(metric=code,source=self.source.currentData(),channels=[t,self.donor.currentData()] if pair else [t],
                    support=self.support.currentData(), count_rule=self.count.currentData(),
                    filter=self.filters.currentData(), feature=self.feature.currentData(), radius_um=self.radii.value(),
                    component=self.component.value(),cluster_mode=self.cluster_mode.currentData(),
                    profile_id=self.profiles.currentData(),raw_question_id=self.relatives.currentData(),
                    model_report_id=self.models.currentData(),model_id=self.model_version.currentData(),mode=self.mode.currentData())

    def calculate(self):
        if self.frozen:
            self.frozen=False
        request=self.request()
        scope=self.scope
        self.doc=None
        self.draw()
        def load(boundary,progress):
            from .experiment_check_measurements import calculate
            return calculate(self.root,request,subset=scope,boundary=boundary,progress=progress)
        self.work(load,self.accept,ui('Чтение и расчёт заявленных CHECK…'))

    def subset(self):
        dialog=SubsetDialog(self.catalog,self.scope,self)
        if dialog.exec()==QDialog.Accepted:
            self.scope=dialog.result_value
            self.controls()

    def accept(self,doc):
        self.doc=doc
        self.groups=[doc['comparison']['A'],doc['comparison']['B']]
        if self.frozen:
            self.scope=doc['fields']
            q=doc['query']
            for w,key in ((self.measure_selector,'metric'),(self.source,'source'),(self.count,'count_rule'),
                          (self.support,'support'),(self.filters,'filter'),(self.feature,'feature'),
                          (self.profiles,'profile_id'),(self.relatives,'raw_question_id'),(self.models,'model_report_id'),
                          (self.model_version,'model_id'),(self.mode,'mode'),(self.cluster_mode,'cluster_mode')):
                choose(w,q[key])
            choose(self.channel,q['channels'][0])
            if len(q['channels'])==2:
                choose(self.donor,q['channels'][1])
            self.component.setValue(q['component'])
            self.radii.setValue(q['radius_um'])
        self.draw()
        ready=sum(a['measurement']['complete'] for a in doc['animals'])
        self.status.setText((ui('Сохранённый снимок') if self.frozen else ui('Локальный расчёт'))+
                            ui(' · численный вклад {0}/{1} животных · {2}', (ready), (len(doc['animals'])), (doc['id'][:12])))

    def draw(self):
        self.result_caption.setVisible(self.doc is not None)
        if self.doc:
            q=self.doc['query']
            scope=join_text(' / ', (CHANNELS[t] for t in q['channels']))
            unit=self.doc['definition']['unit']
            self.result_caption.setText(ui('Результат · {0} · {1} · {2}', (LABELS.get(q['metric'], q['metric'])), (scope), (unit)))
        self.animals_rows=self.doc['animals'] if self.doc else []
        vals=[]
        series=defaultdict(list)
        for i,a in enumerate(self.animals_rows):
            m=a['measurement']
            vals.append((a['title'],passport(a['passport']),m['value'],m['unit'],m['numerator'],m['denominator'],
                         f'{m["numeric"]}/{m["expected"]}',
                         (a['problem'] or {}).get('detail') or (why(m['reason']) if m['reason'] else STATE.get(m['state'],m['state']))))
            if m['estimate'] is not None:
                series[tuple(m['group'])].append((i,m['estimate'],a['title'],i))
        self.animals_data.replace(vals)
        names={'PHYSICAL':ui('Общая опора'),'COMMON_RAW':ui('Общая шкала RAW'),'NATIVE_MODE':ui('Один режим RAW'),
               'CLUSTER':ui('Замороженный эталон'),'DIAGNOSTIC':ui('Профиль P16'),'RELATIVE_ROI':ui('Закреплённые зоны'),
               'TECHNICAL_LOG':ui('Номинации LoG')}
        plot=[(names.get(group[0],''),points,False) for group,points in series.items()] if len(series)==1 else []
        heading=ui('Наблюдаемые рамки CHECK')
        if self.doc:
            heading+=' · '+self.doc['definition']['unit']
        self.project_plot.draw(plot,heading,ui('Проверьте охват и совместимость шкал в таблице.'))
        self.animals.selectRow(0)
        self.select_animal(self.animals.currentIndex())
        self.show_effect()

    def select_animal(self,index,*_):
        row=index.row()
        animal=self.animals_rows[row] if 0<=row<len(self.animals_rows) else None
        self.current_animal=animal
        self.field_rows=animal['fields'] if animal else []
        self.fields_data.replace([(f['address']['scene_label'],r['value'],r['unit'],r['numerator'],r['denominator'],
                                   STATE.get(r['state'],r['state']),why(r['reason']))
                                  for f in self.field_rows if (r:=f['result'])])
        panels=animal['measurement']['panels'] if animal else []
        self.panel_data.replace([(join_text(' / ', (map(str,p['group']))),p['value'],p['unit'],p['numerator'],p['denominator'],
                                  f'{p["field_coverage"]["numeric"]}/{p["field_coverage"]["expected"]}',
                                  why(p['reason']) if p['reason'] else STATE.get(p['state'],p['state'])) for p in panels])
        self.fields.selectRow(0)
        self.select_field()

    def select_field(self,*_):
        i=self.fields.currentIndex().row()
        entries=getattr(self,'field_rows',[])
        self.field=entries[i] if 0<=i<len(entries) else None
        part=(self.field or {}).get('part') or {}
        idle=self.task is None
        self.inspector.setEnabled(idle and not self.frozen and bool(part.get('source_pins'))
                                  and self.doc['query']['source']!=R.MODEL)
        self.more.setEnabled(self.field is not None)
        self.wait.setEnabled(self.doc is not None and any(
            f['waiting'] for a in self.doc['animals'] for f in a['fields']))
        if not part:
            self.field_plot.draw([], ui('Профиль данных'), why(self.field['result']['reason']) if self.field else ui('Выберите поле.'))
            return
        label=self.field['address']['scene_label']
        if 'axial' in part:
            points=defaultdict(list)
            for p in part['axial']['points']:
                points[p['anchor_z_um']].append(p)
            series=[(k,[(z,sum(p[k] for p in points[z]),f'{z:.3g}',None) for z in sorted(points)],True) for k in ('O','E')]
            self.field_plot.draw(series,label+ui(' · Z, мкм · наблюдаемое O и ожидаемое E'))
        elif 'spatial' in part and self.field['result'].get('curve'):
            values=[(p['r_um'],p['value'],f'{p["r_um"]:.3g}',None) for p in self.field['result']['curve'] if p['value'] is not None]
            self.field_plot.draw([(self.doc['query']['metric'],values,True)],label+ui(' · радиус, мкм'))
        elif self.doc['query']['metric'] in ('DICE','OVERLAP_A','OVERLAP_B') and part.get('rows'):
            from .analysis_dataset_math import ratio

            intersection=part['intersection']
            series=[]
            for i,(row,direction) in enumerate(zip(part['rows'],('A в B','B в A'),strict=True)):
                value=ratio(intersection,row['Vm'])
                if value is not None:
                    series.append((direction,[(i,100*value,direction,None)],False))
            self.field_plot.draw(series,label+ui(' · доля объёма масок на общей опоре, %'))
        elif 'cluster' in part:
            counts=defaultdict(int)
            for obj in part['cluster']['objects']:
                if obj['component'] is not None:
                    counts[obj['component']]+=1
            values=[(k,counts[k],str(k),None) for k in sorted(counts)]
            self.field_plot.draw([(ui('Число объектов'),values,False)],label+ui(' · компоненты замороженного эталона'))
        elif part.get('signal',{}).get('fields'):
            values=[(v['z'],v['J_raw']/v['V_um3'],str(v['z']),None) for v in part['signal']['fields'] if v['V_um3']>0]
            self.field_plot.draw([('Native RAW',values,True)],label+ui(' · средний RAW, ADU / исходный Z'))
        else:
            values=[(j,v,'',None) for j,v in enumerate(part.get('samples',[]))]
            self.field_plot.draw([('',values,False)],label+ui(' · измеренные объекты'), ui('Точное значение и опора доступны в таблице.'))

    def show_effect(self):
        if self.doc is None:
            self.effect.clear()
            return
        from .experiment_check_metrics import contrast
        effect=contrast(self.doc['query'],self.doc['animals'],self.groups)
        if effect['reason']:
            prompt=ui('Выберите животных для групп A и B.') if effect['reason']=='WAIT_TWO_GROUPS' else why(effect['reason'])
            self.effect.setText(prompt)
        else:
            self.effect.setText(ui('Равный вес животных · A (n={0}) {1}  B (n={2}) {3}  B − A {4} {5}',
                                    (effect['n_A']), (text(effect['mean_A'])), (effect['n_B']), (text(effect['mean_B'])), (text(effect['difference'])), (effect['unit'])))

    def pick_groups(self):
        dialog=GroupDialog(self.doc['animals'],self.groups,self)
        if dialog.exec()==QDialog.Accepted:
            self.groups=dialog.selected()
            self.show_effect()

    def details(self,title,value):
        dialog=keep_dialog(self.views,QDialog(self))
        dialog.setWindowTitle(title)
        layout=QVBoxLayout(dialog)
        note=QPlainTextEdit(readOnly=True)
        note.setObjectName('localCheckEvidenceText')
        # The Qt document is inspectable without formatting a very large JSON on the GUI thread.
        payload=json.dumps(value,ensure_ascii=False,indent=2)
        note.setPlainText(payload[:130_000]+(ui('\nПолная опись в JSON расчёта.') if len(payload)>130_000 else ''))
        layout.addWidget(note)
        button(ui('Закрыть'),dialog.close,layout)
        fit_available(dialog,840,680)
        dialog.show()

    def proof(self):
        self.details(ui('Основания поля CHECK'),{'definition':self.doc['definition'],'field':self.field})

    def missing(self):
        rows=[f['waiting'] for a in self.doc['animals'] for f in a['fields'] if f['waiting']]
        self.details(ui('Недостающие входы · локальная опись'),{'state':ui('Ожидает входы'),
            'request':ui('Для этапов M10 требуется отдельное поручение владельца. Объём неизвестен до подтверждения источника.'),
            'items':rows})

    def inspect(self):
        from .experiment_check_measurements import inspect_field
        doc,animal,field=self.doc,self.current_animal,self.field
        status=self.status.text()
        def accepted(value):
            from .analysis_field_ui import FieldViewer
            measured,row,zone,label,donor=value
            dialog=keep_dialog(self.views,FieldViewer(measured,row,zone,label,self,overlay_donor=donor))
            dialog.setObjectName('localCheckFieldView')
            dialog.show()
            self.status.setText(status)
        self.work(lambda boundary,_:inspect_field(self.root,doc,animal,field,boundary=boundary),
                  accepted,ui('Проверка версий исходных масок…'))

    def save_archive(self):
        value,groups=self.doc,self.groups
        if value is None:
            return
        path,_=QFileDialog.getSaveFileName(self,ui('Сохранить расчёт CHECK'),'check-measurement.json','JSON (*.json)')
        if path:
            def write(*_):
                from .experiment_check_measurements import save,revise_groups
                return save(path,value if self.frozen else revise_groups(value,groups))
            self.work(write,lambda where:self.status.setText(ui('Сохранено · ')+str(where)),ui('Публикация измерения…'))

    def open_archive(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Открыть измерение CHECK'),'','JSON (*.json)')
        if path:
            def read(*_):
                from .experiment_check_measurements import load
                return load(path)
            def accepted(doc):
                self.frozen=True
                self.accept(doc)
            self.work(read,accepted,ui('Проверка сохранённого измерения…'))

    def work(self,operation,accept,message):
        if self.task is not None or self.closing:
            return
        task=Work(operation,self)
        outcome={}
        self.task=task
        self.status.setText(message)
        self.progress.setRange(0,0)
        self.progress.show()
        self.controls()
        def progress(n,total,label):
            self.progress.setRange(0,total)
            self.progress.setValue(n)
            self.status.setText(ui('{0}/{1} · {2}', (n), (total), (label)))
        def finished():
            self.task=None
            task.deleteLater()
            self.progress.hide()
            if self.closing:
                self.close()
                return
            try:
                if 'error' in outcome:
                    self.status.setText(str(outcome['error']))
                elif 'value' in outcome:
                    accept(outcome['value'])
            except Exception as error:
                self.status.setText(diagnostic(error))
            self.controls()
        task.result.connect(lambda value:outcome.update(value=value),Qt.QueuedConnection)
        task.failed.connect(lambda error:outcome.update(error=error),Qt.QueuedConnection)
        task.progress.connect(progress,Qt.QueuedConnection)
        task.finished.connect(finished,Qt.QueuedConnection)
        task.start()

    def busy(self):
        return self.task is not None

    def closeEvent(self,event):
        if self.task:
            self.closing=True
            self.task.cancel.set()
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if self.task:
            self.close()
        else:
            super().reject()
