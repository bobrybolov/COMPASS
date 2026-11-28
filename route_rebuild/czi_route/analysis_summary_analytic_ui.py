"""Interactive views of frozen M03 measurements and D08 animal comparisons."""
from __future__ import annotations

from .ui_text import ui, join_text

from html import escape
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt, Signal, QStandardPaths
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QDialogButtonBox, QHBoxLayout, QScrollArea, QVBoxLayout
from PySide6 import QtWidgets
from .qt_text import display, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTabWidget, QTextBrowser, QWidget

from . import analysis_summary as S, analysis_summary_analytics as A, analysis_summary_report as R
from . import experiment_animal_summary as X, experiment_comparison as E
from .analysis_contracts import require
from .analysis_field_ui import PROFILES, ZONE_NAMES
from .analysis_summary_ui import COUNT, FIELDS
from .core import check_cancel
from .route_layout import compact_combo, guard_form_wheels
from .ui_language import LanguageSelector, application_language

FEATURE_NAMES = dict(zip(A.FEATURES,(
    ui('Объём'),ui('Эквивалентный диаметр'),ui('Отношение L1/L2'),ui('Отношение L2/L3'),ui('Заполненность bbox'),
    ui('Размер X'),ui('Размер Y'),ui('Размер Z'),ui('Число занятых слоёв'),ui('Площадь поверхности'),ui('Сферичность'),
    ui('Главная ось L1'),ui('Главная ось L2'),ui('Главная ось L3'),ui('Объём замкнутой поверхности'),
)))
SECTION_NAMES = {
    'Геометрия': ui('Геометрия'), 'Флуоресценция': ui('Флуоресценция'),
    'Межканальные': ui('Межканальные'), 'Морфология': ui('Морфология'),
    'Пространство и Z': ui('Пространство и Z'), 'Кластеры': ui('Кластеры'),
    'Диагностика': ui('Диагностика'),
}


def select(box,value):
    index=box.findData(value)
    if index>=0:
        box.setCurrentIndex(index)


def populate(box,items,previous=None):
    saved=box.blockSignals(True)
    box.clear()
    for label,key in items:
        box.addItem(label,key)
    select(box,previous)
    box.blockSignals(saved)


def horizontal(layout,*widgets):
    row=QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget,1 if isinstance(widget,(QtWidgets.QComboBox,QtWidgets.QLineEdit,QtWidgets.QLabel)) else 0)
    layout.addLayout(row)


class Axes(QWidget):
    changed=Signal()

    def __init__(self,*,experiment=False):
        super().__init__()
        self.experiment=experiment
        form=QFormLayout(self)
        self.section,self.metric,self.target,self.support=(QComboBox() for _ in range(4))
        self.cohort,self.profile,self.donor_profile,self.zone,self.count,self.depth=(QComboBox() for _ in range(6))
        self.feature,self.mode,self.family,self.field=(QComboBox() for _ in range(4))
        self.thickness=QDoubleSpinBox()
        self.thickness.setRange(.01,10000)
        self.thickness.setValue(40)
        self.thickness.setSuffix(ui(' мкм'))
        self.radius=QDoubleSpinBox()
        self.radius.setRange(.01,1000)
        self.radius.setValue(5)
        self.radius.setSuffix(ui(' мкм'))
        self.component=QSpinBox()
        self.component.setRange(0,127)
        self.scale_signal=QCheckBox(ui('Оценка сигнала на толщину'))
        groups=(
            (ui('Раздел и показатель'), (self.section,self.metric)),
            (ui('Канал и опора'), (self.target,self.support)),
            (ui('Поля и маски'), (self.cohort,self.profile,self.donor_profile)),
            (ui('Зона, счёт, глубина'), (self.zone,self.count,self.depth,self.thickness)),
            (ui('Параметры измерения'), (self.feature,self.mode,self.component,self.radius,self.family,self.scale_signal,self.field)),
        )
        for caption,widgets in groups:
            row=QHBoxLayout()
            form.addRow(QLabel(caption),row)
            for widget in widgets:
                row.addWidget(widget,1 if isinstance(widget,QtWidgets.QComboBox) else 0)
        for widget,n in (
            (self.section,ui('Раздел')),(self.metric,ui('Показатель')),(self.target,ui('Канал')),
            (self.support,ui('Опора или второй канал')),(self.cohort,ui('Состав полей')),
            (self.profile,ui('Маски цели')),(self.donor_profile,ui('Маски донора')),
            (self.zone,ui('Зона')),(self.count,ui('Правило счёта')),(self.depth,ui('Глубина')),
            (self.thickness,ui('Толщина среза')),(self.feature,ui('Признак морфологии')),
            (self.mode,ui('Вид кластеров')),(self.component,ui('Номер компоненты')),
            (self.radius,ui('Радиус')),(self.family,ui('Семейство съёмки')),(self.field,ui('Поле')),
        ):
            widget.setAccessibleName(n)
            widget.setObjectName('analytic-'+n)
        populate(self.section,((SECTION_NAMES[s],s) for s in A.FORM_SECTIONS))
        populate(self.zone,((v,k) for k,v in ZONE_NAMES.items()))
        populate(self.count,((v,k) for k,v in COUNT.items()))
        populate(self.depth,((ui('Наблюдение'),S.OBSERVED),(ui('Оценка на толщину'),S.SECTION)))
        populate(self.feature,((v,k) for k,v in FEATURE_NAMES.items()))
        populate(self.mode,((ui('Морфология'),'MORPHOLOGY'),(ui('Морфофлуоресценция'),'MORPHOLOGY_FLUORESCENCE')))
        populate(self.field,((ui('Выберите поле…'),None),))
        populate(self.family,((ui('Семейства отдельно'),None),))
        populate(self.cohort,((v,k) for k,v in FIELDS.items()))
        populate(self.profile,((v,k) for k,v in PROFILES.items() if k in S.S.PROFILES))
        populate(self.donor_profile,((ui('Профиль цели'),None),*((v,k) for k,v in PROFILES.items() if k in S.S.PROFILES)))
        self.section.currentIndexChanged.connect(self.set_section)
        self.metric.currentIndexChanged.connect(self.set_metric)
        self.target.currentIndexChanged.connect(self.set_support)
        self.support.currentIndexChanged.connect(self.dependencies)
        for control in (self.cohort,self.profile,self.donor_profile,self.zone,self.count,self.depth,
                        self.feature,self.mode,self.family,self.field):
            control.currentIndexChanged.connect(self.changed)
        for control in (self.thickness,self.radius,self.component):
            control.valueChanged.connect(self.changed)
        self.depth.currentIndexChanged.connect(self.dependencies)
        self.scale_signal.toggled.connect(self.changed)
        self.set_section()
        select(self.metric,'DENSITY')
        select(self.profile,'ALL_IDS')
        for box in self.findChildren(QtWidgets.QComboBox):
            compact_combo(box,17)
        guard_form_wheels(self)

    def set_section(self,*_):
        choices=A.FORM_SECTIONS[self.section.currentData()]
        choices=[m for m in choices if not (self.experiment and m in A.LOCAL_SPATIAL)]
        populate(self.metric,((R.label(m),m) for m in choices),self.metric.currentData())
        self.set_metric()

    def set_metric(self,*_):
        name=self.metric.currentData()
        channels=A.G.TARGETS
        if name in A.LINKS:
            channels=(channels[0 if name.startswith('TH_') else 1],)
        elif name in ('ANCHOR_FRACTION_IN_DONOR','RATIO_N_RESIDUAL','RATIO_V_RESIDUAL'):
            channels=channels[:-1]
        populate(self.target,((A.NAMES[t],t) for t in channels),self.target.currentData())
        self.set_support()

    def set_support(self,*_):
        metric,target=self.metric.currentData(),self.target.currentData()
        if metric in ('ANCHOR_FRACTION_IN_DONOR','RATIO_N_RESIDUAL','RATIO_V_RESIDUAL'):
            options=((f'{A.NAMES[b]}',b) for a,b in A.G.ROWS if a==target and b)
        elif metric in A.PAIR:
            options=((A.NAMES[b],b) for b in A.G.TARGETS if b!=target)
        else:
            options=((ui('Общая CORE'),None),*((ui('В масках {0}', (A.NAMES[b])),b)
                      for a,b in A.G.ROWS if a==target and b and metric in (*A.GEOMETRY,'AXIAL_DENSITY')))
        populate(self.support,options,self.support.currentData())
        self.dependencies()

    def dependencies(self,*_):
        m=self.metric.currentData()
        support=self.support.currentData()
        for widget,visible in (
            (self.donor_profile,bool(support) and m in (*A.GEOMETRY,*A.PAIR,'AXIAL_DENSITY')),
            (self.count,m in A.COUNTS_SENSITIVE),
            (self.depth,m in A.SECTION_SENSITIVE or m in A.SIGNAL),
            (self.thickness,m in (*A.SECTION_SENSITIVE,*A.SIGNAL) and self.depth.currentData()==S.SECTION),
            (self.zone,m in (*A.GEOMETRY,*A.SIGNAL,*A.MORPH)),
            (self.feature,m in A.MORPH),(self.mode,m in A.CLUSTERS),
            (self.component,m in A.CLUSTERS and m!='CLUSTER_COVERAGE'),
            (self.radius,m in A.SPATIAL and m!='NN_MEDIAN'),
            (self.family,m in (*A.NATIVE_SIGNAL,*A.CLUSTERS,'OBJECT_RAW_CONTRAST')),
            (self.scale_signal,m in A.SIGNAL and self.depth.currentData()==S.SECTION),
            (self.field,m in A.LOCAL_SPATIAL),
        ):
            widget.setVisible(visible)
        self.changed.emit()

    def from_summary(self, summary, choice):
        context=summary['input']
        populate(self.cohort,((ui('{0} · {1}', (FIELDS.get(k, k)), (len(v['scene_ids']))),k)
                  for k,v in context['rosters'].items()),choice['cohort'])
        fields=sorted(summary['fields'].items(),key=lambda pair:(pair[1]['caption'],pair[0]))
        populate(self.field,((ui('Выберите поле…'),None),*((f['caption'],key) for key,f in fields)))
        target,donor=A.G.ROWS[choice['support_index']]
        profile=context['profiles'][choice['profile']]
        self.restore(A.query(target=target,donor=donor,cohort=choice['cohort'],zone=choice['zone'],
                      depth=choice['depth'],count_rule=choice['count_rule'],thickness_um=choice['thickness_um'],
                      **profile))

    def restore(self,q,focus=None):
        select(self.section,next(k for k,v in A.FORM_SECTIONS.items() if q['metric'] in v))
        select(self.metric,q['metric'])
        select(self.target,q['target'])
        select(self.support,q['partner'] if q['metric'] in A.PAIR else q['donor'])
        for box,key in (
            (self.cohort,'cohort'),(self.profile,'target_profile'),(self.donor_profile,'donor_profile'),
            (self.zone,'zone'),(self.count,'count_rule'),(self.depth,'depth'),(self.feature,'feature'),
            (self.mode,'cluster_mode'),
        ):
            select(box,q[key])
        if q['family'] and self.family.findData(q['family'])<0:
            self.family.addItem(q['family'],q['family'])
        select(self.family,q['family'])
        select(self.field,focus)
        self.thickness.setValue(q['thickness_um'])
        self.radius.setValue(q['radius_um'])
        self.component.setValue(q['component'])
        self.scale_signal.setChecked(q['signal_depth'])
        self.dependencies()

    def query(self):
        metric=self.metric.currentData()
        support=self.support.currentData()
        pair=metric in A.PAIR
        return A.query(metric=metric,target=self.target.currentData(),donor=None if pair else support,
            partner=support if pair else None,cohort=self.cohort.currentData(),
            target_profile=self.profile.currentData(),donor_profile=self.donor_profile.currentData() if support else None,
            zone=self.zone.currentData() if metric in (*A.GEOMETRY,*A.SIGNAL,*A.MORPH) else 'WHOLE',
            count_rule=self.count.currentData() if metric in A.COUNTS_SENSITIVE else 'N_anchor',
            depth=self.depth.currentData() if metric in (*A.SECTION_SENSITIVE,*A.SIGNAL) else S.OBSERVED,
            thickness_um=self.thickness.value(),radius_um=self.radius.value(),feature=self.feature.currentData(),
            component=self.component.value(),cluster_mode=self.mode.currentData(),
            family=self.family.currentData() if metric in (*A.NATIVE_SIGNAL,*A.CLUSTERS) else None,
            signal_depth=self.scale_signal.isChecked() and metric in A.SIGNAL)


class Plot(QWidget):
    chosen=Signal(object)

    def __init__(self):
        super().__init__()
        self.renderer=QSvgRenderer(self)
        self.value=None
        self.selected_key=None
        self.points=[]
        self.setMinimumSize(415,230)
        self.setAccessibleName(ui('Интерактивный график измерения'))
        application_language().language_changed.connect(self.redraw)

    def set_plot(self,value):
        self.value=value
        self.selected_key=None
        self.redraw()

    def redraw(self):
        if self.value is None:
            self.renderer.load(QByteArray())
            self.points=[]
            self.setMinimumHeight(230)
        else:
            svg,self.points=R.plot(self.value,translate=display)
            self.renderer.load(QByteArray(svg.encode()))
            self.setMinimumHeight(max(230,round(self.renderer.defaultSize().height()*.78)))
        self.update()

    def select(self,key):
        self.selected_key=key
        self.update()

    def frame(self):
        box=self.renderer.viewBoxF()
        if box.isEmpty():
            return QRectF()
        scale=min(self.width()/box.width(),self.height()/box.height())
        w,h=box.width()*scale,box.height()*scale
        return QRectF((self.width()-w)/2,(self.height()-h)/2,w,h)

    def paintEvent(self,event):
        if self.renderer.isValid():
            painter=QPainter(self)
            frame=self.frame()
            self.renderer.render(painter,frame)
            hit=next((p for p in self.points if p[2]==self.selected_key),None) if self.selected_key is not None else None
            if hit:
                scale=frame.width()/self.renderer.viewBoxF().width()
                center=QPointF(frame.x()+hit[0]*scale,frame.y()+hit[1]*scale)
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(QPen(QColor('#172c46'),2))
                painter.drawEllipse(center,7,7)
            painter.end()

    def mousePressEvent(self,event):
        space=self.frame()
        if event.button()!=Qt.LeftButton or space.isEmpty() or not self.points:
            return
        position=event.position()
        scale=space.width()/self.renderer.viewBoxF().width()
        x,y=(position.x()-space.x())/scale,(position.y()-space.y())/scale
        closest=min(self.points,key=lambda p:(p[0]-x)**2+(p[1]-y)**2)
        if (closest[0]-x)**2+(closest[1]-y)**2 <= (12/max(scale,.25))**2:
            self.chosen.emit(closest[2])


class Result(QWidget):
    open_item=Signal(object)

    def __init__(self,make_table):
        super().__init__()
        self.value=None
        self.keys=[]
        layout=QVBoxLayout(self)
        self.caption=QLabel()
        self.caption.setWordWrap(True)
        self.caption.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.caption)
        self.results=QTabWidget()
        layout.addWidget(self.results,1)
        self.plot=Plot()
        viewport=QScrollArea()
        viewport.setWidgetResizable(True)
        viewport.setWidget(self.plot)
        self.results.addTab(viewport,ui('График'))
        rows=QWidget()
        row_layout=QVBoxLayout(rows)
        self.rows,self.row_model=make_table((ui('Поле или животное'),ui('Исходный ID'),ui('Значение'),ui('Числитель'),ui('Знаменатель'),ui('Состояние')),rows)
        row_layout.addWidget(self.rows,2)
        self.trace=QPlainTextEdit()
        self.trace.setReadOnly(True)
        self.trace.setMaximumHeight(105)
        row_layout.addWidget(self.trace)
        self.open=QPushButton(ui('Открыть выбранный вклад'))
        row_layout.addWidget(self.open)
        self.results.addTab(rows,ui('Вклады'))
        self.details=QTextBrowser()
        self.results.addTab(self.details,ui('Охват и происхождение'))
        self.plot.chosen.connect(self.choose)
        self.rows.doubleClicked.connect(lambda *_:self.open_current())
        self.rows.selectionModel().currentRowChanged.connect(self.show_trace)
        self.open.clicked.connect(self.open_current)
        self.open.setEnabled(False)

    def set_value(self,value):
        self.value=value
        self.keys=[]
        self.plot.set_plot(value)
        self.trace.clear()
        self.open.setEnabled(False)
        if value is None:
            self.caption.clear()
            self.row_model.replace([])
            self.details.clear()
            return
        measured=value['schema']==A.SCHEMA
        records=value['points'] if measured else [value['observations'][p] for p in R.project_order(value)]
        self.keys=list(range(len(records))) if measured else R.project_order(value)
        if measured:
            c=value['card']
            self.caption.setText(ui('{0} · {1} {2} · {3}/{4} полей\n{5}',
                                     R.label(value['query']['metric']), R.fmt(c['value']), R.axis_unit(c['unit']),
                                     c['coverage']['numeric'], c['coverage']['expected'], R.description(value['query'])))
        else:
            v=value['result']
            state=R.COMPARABILITY.get(v['comparability_status'],v['comparability_status'])
            local=join_text(' · ', (f"{name} {R.fmt(cell['value'])}" for name,_,cell in R.value_rows(value)))
            self.caption.setText(ui('{0} · n={1} · {2}\n{3} · Δ {4}\n{5}', (R.label(value['query']['metric'])), (value['biological_n']), (state), (local), (R.fmt(v['estimate'])), (R.description(value['query']))))
        self.row_model.replace([
            (r.get('label',r['scene_id']) if measured else r['biological_unit_id'],
             r.get('id') if measured else r.get('case_id'),r['value'],r.get('numerator'),
             r.get('denominator'),R.reason(r.get('reason'))) for r in records])
        self.details.setHtml(R.details_html(value)+ui('<p>Редакция <code>{0}</code></p>', (escape(value['id']))))
        self.results.setCurrentIndex(0)

    def show_trace(self,*_):
        row=self.rows.currentIndex().row()
        if not 0<=row<len(self.keys):
            self.plot.select(None)
            return
        k=self.keys[row]
        self.plot.select(k)
        r=self.value['points'][k] if type(k) is int else self.value['observations'][k]
        source=r.get('source') or r.get('source_id') or r.get('case_id')
        self.trace.setPlainText(ui('Значение {0}\nЧислитель {1}\nЗнаменатель {2}\n{3}\n{4}',
                                    (R.fmt(r['value'])), (R.fmt(r.get('numerator'))), (R.fmt(r.get('denominator'))), (R.reason(r.get('reason'))), (source or '')))
        self.open.setEnabled(True)

    def choose(self,key):
        if key in self.keys:
            self.plot.select(key)
            self.results.setCurrentIndex(1)
            self.rows.setCurrentIndex(self.row_model.index(self.keys.index(key),0))
            self.open_item.emit(key)

    def open_current(self,*_):
        row=self.rows.currentIndex().row()
        if 0<=row<len(self.keys):
            self.open_item.emit(self.keys[row])


def publication_actions(pane,layout,expected):
    pane.load=QPushButton(ui('Открыть результат…'))
    pane.save=QPushButton(ui('HTML / PDF и таблицы…'))
    pane.save.setEnabled(False)
    horizontal(layout,pane.compute,pane.load,pane.save)
    def open_result():
        path,_=QFileDialog.getOpenFileName(pane,ui('Открыть численную публикацию'),'',ui('Публикация (*.json *.pdf *.zip)'))
        if not path:
            return
        def read(cancel):
            check_cancel(cancel)
            value=R.read(path)
            require(value['schema']==expected,'ANALYTIC_ARTIFACT',ui('Выберите публикацию этого раздела.'))
            return value
        pane.owner.work(read,pane.accept,ui('Проверяю численную публикацию…'))
    def export_result():
        value=pane.view.value
        path,_=QFileDialog.getSaveFileName(pane,ui('Новая папка публикации'),'COMPASS-'+value['id'][:10])
        if path:
            pane.owner.work(lambda cancel:R.publish(path,value,cancel=cancel),
                lambda p:pane.owner.status.setText(ui('Отчёт сохранён в ')+str(p)),ui('Формирую HTML, PDF и точные таблицы…'))
    pane.load.clicked.connect(open_result)
    pane.save.clicked.connect(export_result)


class ProjectAnalytics(QWidget):
    def __init__(self,owner,make_table):
        super().__init__(owner)
        self.owner=owner
        self.summary=None
        self.animal=None
        self.source=None
        layout=QVBoxLayout(self)
        self.header=QLabel(ui('Откройте или рассчитайте сводку проекта.'))
        self.header.setWordWrap(True)
        self.attach=QPushButton(ui('К сводке проекта'))
        self.attach.clicked.connect(lambda:self.owner.tabs.setCurrentWidget(self.owner.summary_pane))
        horizontal(layout,self.header,self.attach,LanguageSelector(application_language()))
        if owner.experiment:
            self.shared=QPushButton(ui('Морфология и кластеры…'))
            self.shared.setObjectName('summaryCommonClusters')
            self.shared.clicked.connect(self.open_common_clusters)
            self.methods=QPushButton(ui('Происхождение…'))
            self.methods.setObjectName('summaryMethodHistory')
            self.methods.clicked.connect(self.open_method_history)
            horizontal(layout,self.shared,self.methods)
            self.common_dialogs=[]
        self.axes=Axes()
        layout.addWidget(self.axes)
        self.compute=QPushButton(ui('Построить график'))
        self.compute.setObjectName('calculate-animal-analytic')
        self.compute.setEnabled(False)
        self.view=Result(make_table)
        publication_actions(self,layout,A.SCHEMA)
        layout.addWidget(self.view,1)
        self.compute.clicked.connect(self.calculate)
        self.view.open_item.connect(self.drill)

    def open_common_clusters(self):
        from .experiment_cluster_ui import CommonClustersDialog
        from .learning_ui import keep_dialog
        project=(self.summary or {}).get('input',{}).get('project',{}).get('canonical_project_id')
        keep_dialog(self.common_dialogs,CommonClustersDialog(self.owner.experiment,self,project_id=project)).show()

    def open_method_history(self):
        from .learning_method_provenance_ui import HistoryDialog
        from .learning_ui import keep_dialog
        project=(self.summary or {}).get('input',{}).get('project',{}).get('canonical_project_id')
        keep_dialog(self.common_dialogs,HistoryDialog(self.owner.experiment,self,project_id=project)).show()

    def bind(self,summary,choice,source):
        self.summary,self.source=summary,source
        self.animal=None
        self.header.setText(ui('{0} · {1} полей · сводка {2}', (summary['input']['project'].get('biological_unit_id') or 'Проект'), (len(summary['fields'])), (summary['id'][:12])))
        populate(self.axes.family,((ui('Семейства отдельно'),None),))
        self.axes.from_summary(summary,choice)
        self.view.set_value(None)
        self.save.setEnabled(False)
        self.compute.setEnabled(True)

    def unbind(self,source):
        if self.source is not source:
            self.source,self.summary,self.animal=source,None,None
            self.compute.setEnabled(False)
            self.header.setText(ui('Откройте или рассчитайте сводку этого проекта.'))

    def calculate(self):
        if self.owner.task or self.summary is None:
            return
        summary,root=self.summary,self.source.directory if self.source else None
        try:
            query=self.axes.query()
        except Exception as error:
            self.owner.failed(error)
            return
        focus=self.axes.field.currentData() if query['metric'] in A.LOCAL_SPATIAL else None
        def work(cancel):
            animal=self.animal or A.Animal(summary,root)
            value=animal.measure(query,cancel=cancel,focus=focus)
            return value,animal
        def ready(result):
            value,self.animal=result
            self.accept(value)
        self.owner.work(work,ready,ui('Читаю адресованные вклады и строю график…'))

    def accept(self,value):
        self.view.set_value(value)
        self.axes.restore(value['query'],value.get('field'))
        families=set(value['card'].get('by_family',{}))
        families.discard('None')
        for f in sorted(families):
            if self.axes.family.findData(f)<0:
                self.axes.family.addItem(f,f)
        self.save.setEnabled(True)
        self.owner.status.setText(ui('График построен. Нажмите точку или выберите вклад в таблице.'))

    def drill(self,key):
        value=self.view.value
        point=value['points'][key]
        scene=point['scene_id']
        pane=self.owner.summary_pane
        if not self.summary or not self.source or pane.summary is None or value['summary_id']!=pane.summary['id']:
            self.owner.status.setText(ui('Для перехода подключите исходную сводку и её численный снимок.'))
            return
        if scene is None:
            self.owner.status.setText(ui('Это распределение по нескольким полям. Его источник закреплён во вкладах.'))
            return
        if scene not in self.summary['fields']:
            self.owner.status.setText(ui('Вклад сохранён в таблице проверки. Поле CHECK открывается из соответствующего CHECK-отчёта.'))
            return
        q=value['query']
        actual=point.get('object_target') or q['target']
        donor=q['donor'] if actual==q['target'] else None
        if q['metric']=='ANCHOR_FRACTION_IN_DONOR':
            donor=q['partner']
        try:
            selection=S.view(self.summary,cohort=q['cohort'],zone=q['zone'],depth=value['actual_depth'],
                profile=S.pair_id(q['target_profile'],q['donor_profile']),thickness=q['thickness_um'],
                count_rule=value['axes']['count_rule'] or 'N_intersect',support_index=A.G.ROWS.index((actual,donor)))
            options=pane.options()
            pane.accept((self.summary,selection))
            for name,path in options.items():
                if path:
                    getattr(pane,name).setText(path)
            self.owner.tabs.setCurrentWidget(pane)
            if scene in pane.scene_ids:
                pane.fields.setCurrentIndex(pane.field_rows.index(pane.scene_ids.index(scene),0))
                pane.drill(object_id=point.get('id'))
        except Exception as error:
            self.owner.failed(error)


class AnimalComparison(QWidget):
    def __init__(self,owner,make_table,experiment,question,context):
        super().__init__(owner)
        self.owner,self.root,self.question,self.context=owner,Path(experiment),question,context
        self.attached={}
        self.effective={}
        self.mask_assets={}
        layout=QVBoxLayout(self)
        self.caption=QLabel(ui('Подключите сводки и численные снимки животных. Профиль вопроса задаёт общую шкалу RAW. '
                            'Для сравнений по маскам используйте общий комплект применения моделей.'))
        self.caption.setWordWrap(True)
        horizontal(layout,self.caption,LanguageSelector(application_language()))
        self.input_box=QGroupBox(ui('Сводки и условия сравнения'))
        self.input_box.setCheckable(True)
        self.input_box.setChecked(True)
        layout.addWidget(self.input_box)
        box=QVBoxLayout(self.input_box)
        inputs=QWidget()
        box.addWidget(inputs)
        self.input_box.toggled.connect(inputs.setVisible)
        form=QVBoxLayout(inputs)
        self.inputs,self.input_model=make_table((ui('Животное'),ui('Редакция сводки'),ui('Поля'),ui('Численный снимок'),'P10'),inputs)
        self.inputs.setMaximumHeight(130)
        form.addWidget(self.inputs)
        self.add=QPushButton(ui('Подключить сводку…'))
        self.archive=QPushButton(ui('Подключить численный снимок…'))
        self.remove=QPushButton(ui('Убрать из сравнения'))
        self.mask_folder=QPushButton(ui('Подключить маски…'))
        self.freeze_p10=QPushButton(ui('Закрепить общий P10…'))
        self.field_frame=QPushButton(ui('Подтвердить сопоставимый отбор AF488…'))
        self.af488_profile=None
        horizontal(form,self.add,self.archive,self.mask_folder,self.remove)
        horizontal(form,self.freeze_p10,self.field_frame)
        self.axes=Axes(experiment=True)
        form.addWidget(self.axes)
        self.compute=QPushButton(ui('Сопоставить животных'))
        self.compute.setObjectName('compare-animal-summaries')
        self.view=Result(make_table)
        publication_actions(self,layout,X.SCHEMA)
        layout.addWidget(self.view,1)
        self.add.clicked.connect(self.add_summary)
        self.archive.clicked.connect(self.attach_archive)
        self.remove.clicked.connect(self.remove_summary)
        self.mask_folder.clicked.connect(self.attach_masks)
        self.freeze_p10.clicked.connect(self.register_p10)
        self.field_frame.clicked.connect(self.register_field_frame)
        self.compute.clicked.connect(self.calculate)
        self.view.open_item.connect(self.open_animal)
        self.refresh()

    def refresh(self):
        selected=self.active()
        rows=[]
        for pid,(source,_,_) in self.attached.items():
            animal=self.effective.get(pid,source)
            p10=(animal.context.get('p10_reference') or {}).get('reference_id')
            rows.append((animal.context['project']['biological_unit_id'] or pid,animal.summary['id'],
                         len(animal.summary['fields']),str(animal.archive.root or ui('По сводке')),(p10 or '—')[:12]))
        self.input_model.replace(rows)
        if selected in self.attached:
            self.inputs.setCurrentIndex(self.input_model.index(list(self.attached).index(selected),0))
        self.freeze_p10.setEnabled(not (self.root/'PORTABLE.json').exists())
        self.field_frame.setEnabled(not (self.root/'PORTABLE.json').exists()
            and len(self.attached)>=2 and all(a.context.get('common_operator_id') for a,_,_ in self.attached.values()))
        self.compute.setEnabled(bool(self.attached))

    def active(self):
        i=self.inputs.currentIndex().row()
        return list(self.attached)[i] if 0<=i<len(self.attached) else None

    def add_summary(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Подключить сводку одного животного'),'',ui('Сводка (*.json)'))
        if path:
            candidate=Path(path).parent/'snapshot'
            self.load_summary(path,candidate if (candidate/'commit.json').is_file() else None)

    def load_summary(self,path,archive):
        base,state=self.context()
        active=E.members(base,state)
        def open_input(cancel):
            check_cancel(cancel)
            animal,choice=X.inputs(path,archive)
            pid=animal.context['project'].get('canonical_project_id') or animal.context['source_project_id']
            require(pid in active and not active[pid]['archived'],'ANIMAL_BINDING_PROJECT',
                    ui('Сводка относится к другому или архивному проекту.'))
            X.validate_member(animal,active[pid])
            return pid,animal,choice,Path(path)
        def ready(value):
            pid,animal,choice,path=value
            if pid in self.attached and self.attached[pid][0].summary['id']!=animal.summary['id']:
                self.mask_assets.pop(pid,None)
            self.attached[pid]=(animal,choice,path)
            self.effective.pop(pid,None)
            self.refresh()
            self.inputs.setCurrentIndex(self.input_model.index(list(self.attached).index(pid),0))
            self.owner.status.setText(ui('Редакция животного подключена.'))
        self.owner.work(open_input,ready,ui('Проверяю проект, сводку и снимок…'))

    def attach_archive(self):
        pid=self.active()
        if pid is None:
            self.owner.status.setText(ui('Выберите животное в списке сводок.'))
            return
        path,_=QFileDialog.getOpenFileName(self,ui('Численный снимок выбранного животного'),'',ui('Манифест (snapshot.json)'))
        if path:
            self.load_summary(self.attached[pid][2],path)

    def attach_masks(self):
        pid=self.active()
        if pid is None:
            self.owner.status.setText(ui('Выберите животное в списке сводок.'))
            return
        path=QFileDialog.getExistingDirectory(self,ui('Папка полученных контекстных масок'))
        if path:
            self.mask_assets[pid]=Path(path)
            self.owner.status.setText(ui('Маски будут сверены по SHA при подготовке общего P10.'))

    def register_p10(self):
        if self.owner.task:
            return
        from . import experiment_p10 as H
        from .qt_text import QMessageBox
        base,state=self.context()
        try:
            environment=self.question()['environment']
        except Exception as error:
            self.owner.failed(error)
            return
        ids=sorted(pid for pid in self.attached if base['projects'][pid]['environment']==environment)
        if len(ids)<2:
            self.owner.status.setText(ui('Подключите как минимум две базовые сводки одной среды.'))
            return
        names=join_text(', ', (base['projects'][pid]['biological_unit_id'] for pid in ids))
        try:
            if H.active(self.root,base,state,environment):
                self.owner.status.setText(ui('Общий P10 уже закреплён и применяется к следующим проектам.'))
                return
        except Exception as error:
            self.owner.failed(error)
            return
        if QMessageBox.question(self,ui('Общий P10'),
                                ui('Использовать подтверждённые TRAIN этих животных для постоянного эталона?\n{0}', names))!=QMessageBox.Yes:
            return
        def calculate(cancel):
            return H.freeze(self.root,ids,environment,cancel=cancel,progress=self.owner.progress.emit)
        def ready(profile):
            self.owner.status.setText(ui('Закреплён общий P10 · {0}.', (profile['id'][:12])))
            parent=self.owner.parent()
            if hasattr(parent,'refresh'):
                parent.refresh()
        self.owner.work(calculate,ready,ui('Проверяю подтверждённые TRAIN и закрепляю общий P10…'))

    def remove_summary(self):
        pid=self.active()
        if pid is not None:
            del self.attached[pid]
            self.mask_assets.pop(pid,None)
            self.effective.pop(pid,None)
            self.refresh()

    def register_field_frame(self):
        if self.owner.task:
            return
        dialog=QDialog(self)
        dialog.setWindowTitle(ui('Описательное сравнение AF488'))
        layout=QFormLayout(dialog)
        note=QLabel(ui('Подтвердите сопоставимость отбора наблюдаемых полей в подключённых сводках. '
                    'Укажите, какие области и правила отбора были одинаковыми.'))
        note.setWordWrap(True)
        layout.addRow(note)
        author=QLineEdit()
        rationale=QPlainTextEdit()
        rationale.setMaximumHeight(110)
        layout.addRow(ui('Кто сверил отбор'),author)
        layout.addRow(ui('Основание'),rationale)
        buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        layout.addRow(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        if not dialog.exec():
            return
        base,state=self.context()
        animals={p:self.effective.get(p,a) for p,(a,_,_) in self.attached.items()}
        who,rule=author.text(),rationale.toPlainText()
        def work(cancel):
            check_cancel(cancel)
            return X.save_af488_frame(self.root,animals,sampling_rule=rule,reviewer=who,
                                      expected=E.revisions(base,state))
        def ready(value):
            self.af488_profile=value[0]
            self.owner.status.setText(ui('Отбор полей AF488 закреплён для этих редакций сводок.'))
            parent=self.owner.parent()
            if hasattr(parent,'refresh'):
                parent.refresh()
        self.owner.work(work,ready,ui('Сверяю сводки, общий AF488 и P10…'))

    def calculate(self):
        if self.owner.task:
            return
        try:
            base,state=self.context()
            question={k:v for k,v in self.question().items() if k in (
                'terms','reference','operation','environment','normalization','data_policy','paired_confirmed')}
            q=self.axes.query()
            animals={p:a for p,(a,_,_) in self.attached.items()}
            if self.af488_profile and q['target']==A.G.TARGETS[0] and q['donor'] is None and q['partner'] is None:
                question['normalization']=self.af488_profile
        except Exception as error:
            self.owner.failed(error)
            return
        assets=dict(self.mask_assets)
        cache=QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation)
        cache=Path(cache)/'COMPASS'/'common-p10-summaries' if cache else None
        def work(cancel):
            disk=E.M.read(self.root)
            current=E.read_registry(self.root,disk)
            require(E.revisions(disk,current)==E.revisions(base,state),'ANIMAL_DESIGN_CHANGED',
                    ui('Дизайн изменился. Обновите его в окне сравнения.'))
            ready,diagnostics=X.prepare_common(self.root,base,state,animals,q,question,assets=assets,cache=cache,
                                               cancel=cancel,progress=self.owner.progress.emit)
            value=X.compare(self.root,base,state,ready,q,question,cancel=cancel,p10_preparation=diagnostics)
            return value,ready
        def computed(pair):
            value,self.effective=pair
            self.refresh()
            self.accept(value)
        self.owner.work(work,computed,ui('Готовлю общую рамку P10 и проверяю сопоставимость…'))

    def accept(self,value):
        self.axes.restore(value['query'])
        self.view.set_value(value)
        self.input_box.setChecked(False)
        self.save.setEnabled(True)
        families={name for record in value['measurements'].values() if record
                  for name in record['card'].get('by_family',{}) if name!='None'}
        for family in sorted(families):
            if self.axes.family.findData(family)<0:
                self.axes.family.addItem(family,family)
        self.owner.status.setText(ui('Результат открыт. Выберите животное, чтобы открыть его сводку.'))

    def open_animal(self,pid):
        value=self.view.value
        original=self.attached.get(pid)
        animal=self.effective.get(pid) or (original[0] if original else None)
        record=value['measurements'].get(pid)
        if record is None:
            self.owner.status.setText(ui('Для животного в этом снимке нет подтверждённого измерения.'))
            return
        if animal is None or animal.summary['id']!=record['summary_id']:
            self.owner.status.setText(ui('Подключите соответствующую редакцию исходной сводки.'))
            return
        try:
            choice=animal.choice(record['query'])
        except Exception as error:
            self.owner.failed(error)
            return
        def prepare(cancel):
            experiment=self.root if animal.context['project']['state']=='REGISTERED' else None
            return A.P.open_source(animal.archive.root,experiment=experiment,cancel=cancel) if animal.archive.root else None
        def ready(source):
            if source:
                self.owner.add_source(source)
            summary=self.owner.summary_pane
            summary.assets.setText(str(self.mask_assets.get(pid) or ''))
            summary.accept((animal.summary,choice))
            pane=self.owner.analytic_pane
            pane.bind(animal.summary,choice,source)
            pane.animal=animal
            pane.accept(record)
            self.owner.tabs.setCurrentWidget(pane)
        self.owner.work(prepare,ready,ui('Открываю закреплённую сводку животного…'))
