"""Four-animal descriptive profiles, source classifier replay and physical distributions."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QHeaderView, QVBoxLayout

from . import article_profiles as A, article_profile_views as V, article_profile_sources as S
from .article_domain_ui import combo, fill, number, options
from .core import TARGETS
from .experiment_qt import Work, button, table
from .qt_text import QDialog, QFileDialog, QLabel, QPlainTextEdit, QTabWidget, QWidget, display
from .ui_text import diagnostic, join_text, ui


def reasons():
    return dict(OBSERVED=ui('Измерено'), WAIT_QC_REVIEW=ui('Ожидается проверка QC'),
        WAIT_COMMON_BASE_W_G0_P10=ui('Нужны одинаковые BASE/W/G0 и P10'), COMMON_OPERATOR=ui('Общий оператор подтверждён'),
        NO_SOURCE_CLASSIFIER=ui('Исходный классификатор для канала отсутствует'),
        OUTSIDE_SOURCE_PROJECTS=ui('Образец вне исходных условий 6/8 недель'),
        SOURCE_LEDGER_MISSING=ui('Отсутствует исходная таблица объектов SRC-017'),
        SOURCE_OBJECT_MISSING=ui('Объект отсутствует в исходном реестре'),
        INCOMPATIBLE_ACQUISITION_MODE=ui('Режим съёмки вне условий классификатора'),
        OUTSIDE_TRAIN_RANGE=ui('За диапазоном референса'), OUTSIDE_MAHALANOBIS=ui('За пределом расстояния Махаланобиса'),
        POSTERIOR_BELOW_FROZEN_THRESHOLD=ui('Низкая вероятность назначения'), MISSING_FEATURE=ui('Не хватает признака'),
        INCOMPLETE_OR_UNKNOWN_BOUNDARY=ui('Неполная или неизвестная граница'), MISSING_MORPHOLOGY=ui('Не хватает физических признаков'),
        BACKGROUND_UNAVAILABLE=ui('Нет измеренного фона'), DIGITAL_ENDPOINT_OR_UNKNOWN=ui('Цифровой предел или неизвестный статус'),
        REFERENCE_BELOW_MINIMUM=ui('Недостаточный охват референса яркости'), CHECK_SPLIT_UNKNOWN=ui('Неизвестен состав CHECK'),
        ACQUISITION_ROSTER_INCOMPLETE=ui('Неполный состав режимов съёмки'), SUPPORT_UNAVAILABLE=ui('Опора недоступна'),
        NO_SELECTED_FIELDS=ui('В выборке нет полей'), NEED_50_COMPLETE_OBJECTS_AND_3_FIELDS=ui('Нужны 50 полных объектов из трёх полей'),
        ZERO_REFERENCE_SCALE=ui('Нулевой разброс референса'), NO_ADMISSIBLE_GMM=ui('Нет допустимой смеси'))


def feature_names():
    return dict(volume_um3=ui('Объём объекта, мкм³'),axis_ratio_L1_L2='L₁/L₂',axis_ratio_L2_L3='L₂/L₃',
                bbox_extent=ui('Заполнение параллелепипеда'),acquired_Z=ui('Занятые Z'),
                relative_q_net_percentile=ui('Процентиль яркости, 0–100'),sphericity=ui('Сферичность'))


class DistributionChart(QWidget):
    """Five physical quantiles for each mouse share one axis in the selected unit."""
    def __init__(self):
        super().__init__()
        self.values = []
        self.setMinimumHeight(130)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(self.palette().windowText().color())
        endpoints=[x for _,d in self.values if d['quantiles'] for x in d['quantiles']]
        if not endpoints:
            p.drawText(self.rect(),Qt.AlignCenter,display(ui('Нет численных данных при выбранных условиях')))
            return
        lo,hi=min(endpoints),max(endpoints)
        left,right=115,max(180,self.width()-125)
        def x(v):
            return (left+right)//2 if hi==lo else int(left+(v-lo)/(hi-lo)*(right-left))
        for i,(animal,d) in enumerate(self.values):
            y=12+int((i+.5)*(self.height()-43)/max(1,len(self.values)))
            p.setPen(self.palette().windowText().color())
            p.drawText(8,y+4,animal)
            if d['quantiles']:
                a,b,m,c,e=map(x,d['quantiles'])
                if getattr(self,'points',False):
                    p.setBrush(QColor('#367c83'))
                    p.drawEllipse(m-4,y-4,8,8)
                p.drawLine(a,y,e,y)
                p.fillRect(b,y-5,max(1,c-b),10,QColor('#539594'))
                p.drawLine(m,y-8,m,y+8)
            caption=number(d['quantiles'][2]) if getattr(self,'points',False) and d['quantiles'] else 'N = '+number(d['n'])
            p.drawText(right+12,y+4,caption)
        p.drawText(left,self.height()-6,number(lo))
        p.drawText(right-30,self.height()-6,number(hi))


class ProfilesDialog(QDialog):
    def __init__(self,root,ref,owner,parent):
        super().__init__(parent)
        self.root,self.ref,self.owner=Path(root),ref,owner
        self.setWindowTitle(ui('Сравнить профили'))
        self.setObjectName('articleProfiles')
        self.setProperty('compassLiveTranslation',True)
        self.resize(1180,810)
        self.reader=self.worker=self.directory=self.data=None
        self.page=0
        self.last_branch=None
        self.surface_names={'MARCHING_CUBES_0_5_ENCLOSED_MESH_VOLUME':ui('Поверхность 0,5 · объём внутри треугольной сетки'),
                            'ARCHIVED_SURFACE_METHOD_UNSPECIFIED':ui('Архивная поверхность · метод неизвестен')}
        self.named=reasons()
        self.features=feature_names()
        self.selected_key=None
        self.writable=not (self.root/'PORTABLE.json').exists()
        layout=QVBoxLayout(self)
        actions=QHBoxLayout()
        layout.addLayout(actions)
        self.history=combo('profileResult',[])
        actions.addWidget(QLabel(ui('Редакция профилей')))
        actions.addWidget(self.history)
        self.inputs=button(ui('Данные полей…'),self.choose,actions)
        self.prior=combo('profileFrozenParent',[(None,ui('Новый референс'))])
        actions.addWidget(self.prior)
        from .ui_language import LanguageSelector, application_language
        self.language=LanguageSelector(application_language())
        self.start=button(ui('Рассчитать профили'),self.compute,actions,'computeArticleProfiles')
        self.stop=button(ui('Отменить'),self.cancel,actions)
        self.stop.setEnabled(False)
        actions.addWidget(self.language)
        self.note=QLabel()
        self.note.setWordWrap(True)
        self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.note)
        filters=QGridLayout()
        layout.addLayout(filters)
        def field(name,label,choices,i):
            w=combo(name,choices)
            row,col=divmod(i,4)
            filters.addWidget(QLabel(label),row,col*2)
            filters.addWidget(w,row,col*2+1)
            return w
        self.branch=field('profileBranch',ui('Условия'),[(V.LOCAL,ui('Локальные маски')),
            (V.COMMON,ui('Общие BASE/W/G0')),(V.OLD,'SRC-017 · 6/8')],0)
        self.target=field('profileTarget',ui('Канал'),list(zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI'))),1)
        self.space=field('profileSpace',ui('Пространство признаков'),[(S.SPACES[0],ui('Морфология')),
            (S.SPACES[1],ui('Морфология и относительная яркость'))],2)
        self.region=field('profileRegion',ui('Область'),[(z,options()[z]) for z in S.REGIONS],3)
        self.cohort=field('profileCohort',ui('Сцены'),[('ALL',ui('Все поля')),('QC',ui('После QC сцен'))],4)
        self.rule=field('profileRule',ui('Объекты'),[('ALL',ui('Все якоря')),('UNION_4','UNION_4'),
                                                   ('COMPLETE_DIAGNOSTICS',ui('Полная диагностика'))],5)
        self.split=field('profileSplit',ui('Часть выборки'),[('ALL',ui('Все поля')),('REFERENCE',ui('Референсные CZI')),
                                                        ('HELD',ui('Отложенные CZI'))],6)
        self.axial=field('profileAxial',ui('Опора TH по Z'),[('ALL',ui('Все Z')),('3','3 Z'),('4','4 Z'),('5+','≥5 Z')],7)
        self.tabs=QTabWidget()
        layout.addWidget(self.tabs,1)
        pg=QWidget()
        box=QVBoxLayout(pg)
        self.cover=table((ui('Образец'),ui('Поля'),ui('Отобрано'),ui('Пригодно'),ui('Назначено классификатором'),
                          ui('Опора, мм³'),ui('Охват и причины')))
        self.cover.setMaximumHeight(173)
        box.addWidget(self.cover)
        chart_controls=QHBoxLayout()
        box.addLayout(chart_controls)
        self.chart_metric=combo('profileMetric',[('n','N'),('per_assigned',ui('Доля среди назначенных')),
            ('per_eligible',ui('Доля среди пригодных')),('per_selected',ui('Доля среди отобранных')),
            ('density',ui('Объектов/мм³')),('max_czi',ui('Максимальная доля одного CZI')),
            ('max_mode',ui('Макс. доля режима')),('mouse_share',ui('Доля мыши'))])
        self.series=combo('profileSeries',[])
        self.series.setMinimumContentsLength(17)
        self.series.setMinimumWidth(155)
        chart_controls.addWidget(self.series)
        chart_controls.addWidget(self.chart_metric)
        chart_controls.addStretch()
        self.composition_chart=DistributionChart()
        self.composition_chart.setMaximumHeight(155)
        box.addWidget(self.composition_chart)
        self.components=table((ui('Образец'),ui('Компонента'), 'N', ui('От назначенных, %'),ui('От пригодных, %'),
                               ui('Объектов/мм³'),ui('Поля / CZI'),ui('Доля мыши'),ui('Макс. доля режима'),
                               ui('Доля 3/4/≥5 Z')))
        box.addWidget(self.components,1)
        self.tabs.addTab(pg,ui('Состав профилей'))
        pg=QWidget()
        box=QVBoxLayout(pg)
        row=QHBoxLayout()
        box.addLayout(row)
        self.feature=combo('profileFeature',list(self.features.items()))
        row.addWidget(self.feature)
        self.component=combo('profileComponent',[(None,ui('Все отобранные объекты'))])
        row.addWidget(self.component)
        row.addStretch()
        box.addWidget(QLabel(ui('Диапазон, квартили и медиана в измеренных единицах')))
        self.chart=DistributionChart()
        box.addWidget(self.chart)
        self.quantiles=table((ui('Образец'),'N','Min','P25','P50','P75','Max'))
        box.addWidget(self.quantiles)
        self.tabs.addTab(pg,ui('Распределения признаков'))
        pg=QWidget()
        box=QVBoxLayout(pg)
        nav=QHBoxLayout()
        box.addLayout(nav)
        self.animal=combo('profileAnimal',[])
        nav.addWidget(self.animal)
        self.back=button(ui('Назад'),lambda:self.move(-1),nav)
        self.forward=button(ui('Далее'),lambda:self.move(1),nav)
        self.counter=QLabel()
        nav.addWidget(self.counter)
        nav.addStretch()
        self.objects=table((ui('Поле'),'3D ID',ui('Компонента'),'P max',ui('Объём объекта, мкм³'),'L₁/L₂',
                            'L₂/L₃',ui('Занятые Z'),ui('Статус')))
        box.addWidget(self.objects)
        self.detail=QPlainTextEdit(readOnly=True)
        self.detail.setMaximumHeight(108)
        box.addWidget(self.detail)
        self.tabs.addTab(pg,ui('Исходные объекты'))
        self.meta=QPlainTextEdit(readOnly=True)
        self.tabs.addTab(self.meta,ui('Референс и применимость'))
        self.filters=(self.branch,self.target,self.space,self.region,self.cohort,self.rule,self.split,self.axial)
        self.prior.currentIndexChanged.connect(self.enable_compute)
        self.configure()
        self.history.currentIndexChanged.connect(self.reopen)
        for w in self.filters:
            w.currentIndexChanged.connect(self.refresh)
        self.series.currentIndexChanged.connect(self.render_composition)
        self.chart_metric.currentIndexChanged.connect(self.render_composition)
        self.feature.currentIndexChanged.connect(self.render_chart)
        self.component.currentIndexChanged.connect(self.render_chart)
        self.animal.currentIndexChanged.connect(self.reset_page)
        self.objects.currentCellChanged.connect(self.inspect)
        self.components.cellDoubleClicked.connect(self.drill)
        self.reopen()

    def configure(self, selected=None):
        state=self.owner.state
        self.history.blockSignals(True)
        self.history.clear()
        result=state.get(A.HEADS,{}).get(self.ref['id'])
        for key,r in state.get(A.SLOT,{}).items():
            if r['photometry']==self.ref['id']:
                self.history.addItem(key[:14],key)
            if self.prior.findData(key)<0:
                self.prior.addItem(ui('Применить референс {0}',key[:12]),key)
        self.history.setCurrentIndex(self.history.findData(selected or result))
        self.history.blockSignals(False)
        if not result:
            heads=set(state.get(A.HEADS,{}).values())
            if len(heads)==1:
                self.prior.setCurrentIndex(self.prior.findData(next(iter(heads))))
            elif len(heads)>1:
                if self.prior.findData('CHOOSE')<0:
                    self.prior.insertItem(0,ui('Выберите вариант'),'CHOOSE')
                self.prior.setCurrentIndex(self.prior.findData('CHOOSE'))
        for w in (self.inputs,self.prior):
            w.setEnabled(self.writable)
        self.enable_compute()
        if result is None:
            self.note.setText(ui('Для регистрации профилей выберите проверенные записи F03/F04 и запустите расчёт.'))

    def enable_compute(self,*_):
        self.start.setEnabled(self.writable and self.worker is None and self.prior.currentData()!='CHOOSE')

    def choose(self):
        p=QFileDialog.getExistingDirectory(self,ui('Каталог полевых записей'))
        if p:
            self.directory=Path(p)
            self.note.setText(str(p))

    def work(self, fn, accept):
        if self.worker:
            return
        for w in (*self.filters,self.start,self.history,self.inputs,self.prior):
            w.setEnabled(False)
        self.stop.setEnabled(True)
        t=self.worker=Work(fn,self)
        value={}
        t.result.connect(lambda v:value.update(result=v),Qt.QueuedConnection)
        t.failed.connect(lambda e:value.update(error=e),Qt.QueuedConnection)
        def progress(n,total,stage):
            fields=total-len(S.SPACES)*len(TARGETS)
            if n<=fields:
                self.note.setText(ui('Обработано полей {0}/{1} · {2}',n,fields,stage))
            else:
                self.note.setText(ui('Поля готовы · {0}. Профили · {1}/{2} · {3}',fields,n-fields,total-fields,stage))
        t.progress.connect(progress,Qt.QueuedConnection)
        def finish():
            self.worker=None
            for w in (*self.filters,self.history):
                w.setEnabled(True)
            for w in (self.start,self.inputs,self.prior):
                w.setEnabled(self.writable)
            self.stop.setEnabled(False)
            self.enable_compute()
            try:
                if 'result' in value:
                    accept(value['result'])
                elif 'error' in value:
                    self.note.setText(diagnostic(value['error']))
            finally:
                self.axial.setEnabled(self.target.currentData()==TARGETS[0] and self.worker is None)
                t.deleteLater()
        t.finished.connect(finish,Qt.QueuedConnection)
        t.start()

    def language_change_blocked(self):
        return self.worker is not None

    def cancel(self):
        if self.worker:
            self.worker.cancel.set()

    def reject(self):
        if self.worker:
            self.cancel()
        else:
            super().reject()

    def compute(self):
        rev=self.owner.revisions()
        reuse=self.prior.currentData()
        directory=self.directory
        def build(stop,progress):
            ref,v=A.register(self.root,self.ref,rev,directory,reuse=reuse,boundary=stop,progress=progress)
            return ref,V.Reader(self.root,v)
        def received(pair):
            ref,reader=pair
            self.owner.state.setdefault(A.SLOT,{})[ref['id']]=ref
            self.owner.state.setdefault(A.HEADS,{})[self.ref['id']]=ref['id']
            self.owner.refresh()
            self.configure(ref['id'])
            self.present(reader)
        self.work(build,received)

    def reopen(self,*_):
        key=self.history.currentData()
        if key:
            ref=self.owner.state[A.SLOT][key]
            self.work(lambda stop,p:V.Reader(self.root,A.open_result(self.root,ref)),self.present)

    def present(self,reader):
        self.reader=reader
        last=self.animal.currentData()
        self.animal.blockSignals(True)
        self.animal.clear()
        weeks=reader.result.get('weeks',{})
        for a in sorted(reader.result['cohorts'],key=lambda a:(weeks.get(a) is None,weeks.get(a),a)):
            self.animal.addItem(a,a)
        self.animal.setCurrentIndex(max(0,self.animal.findData(last)))
        self.animal.blockSignals(False)
        self.refresh()

    def refresh(self,*_):
        if self.worker or not self.reader:
            return
        branch,target,space,region,cohort,rule,split,z=(w.currentData() for w in self.filters)
        if branch==V.OLD and self.last_branch!=V.OLD:
            for control,value in ((self.region,'I'),(self.rule,'UNION_4')):
                control.blockSignals(True)
                control.setCurrentIndex(control.findData(value))
                control.blockSignals(False)
            region,rule='I','UNION_4'
        self.last_branch=branch
        if target!=TARGETS[0]:
            self.axial.blockSignals(True)
            self.axial.setCurrentIndex(0)
            self.axial.blockSignals(False)
            z='ALL'
        self.work(lambda stop,p:self.reader.project(target,space,branch,region,cohort,rule,split,z,stop), self.show_data)

    def show_data(self,data):
        self.data=data
        target=self.target.currentData()
        ref=self.reader.result['classifiers'][target][self.space.currentData()]
        cond=self.reader.result['comparability'][target]
        legacy=self.branch.currentData()==V.OLD
        self.note.setText(ui('SRC-017 · исходные классификаторы 6/8 недель и их режимы съёмки.') if legacy else
            ui('В подгонке · {0} из {1} образцов. С единым оператором сегментации · {2}/{3} полей.',
                sum(v['used']>0 for v in ref['balance'].values()),len(ref['balance']),cond['matched'],cond['expected']))
        self.cover_rows=[]
        self.comp_rows=[]
        for r in data['summary']:
            self.cover_rows.append((r['animal'],f"{r['fields']}/{r['expected']}",number(r['selected']),number(r['eligible']),
               number(r['assigned']),number(r['volume']*1e-9 if r['volume'] is not None else None),self.named.get(r['status'],r['status'])))
            for c in r['components']:
                self.comp_rows.append((r['animal'],c))
        fill(self.cover,self.cover_rows)
        cover_header=self.cover.horizontalHeader()
        cover_header.setStretchLastSection(False)
        for i in (0,1,2,3,4,5):
            cover_header.setSectionResizeMode(i,QHeaderView.ResizeToContents)
        cover_header.setSectionResizeMode(6,QHeaderView.Stretch)
        def percent(v):
            return '—' if v is None else f'{100*v:.1f}'
        fill(self.components,[(a,(ui('ID {0} · пара {1}',c['component'],c['pair']) if legacy and c['pair'] is not None else str(c['component'])),
            number(c['n']),percent(c['per_assigned']),percent(c['per_eligible']),
            number(c['density']),f"{c['fields']} / {c['czi']}",number(c['mouse_share']),number(c['max_mode']),
            '/'.join('—' if c[k] is None else f'{100*c[k]:.0f}' for k in ('z3','z4','z5'))+' %') for a,c in self.comp_rows])
        current=self.component.currentData()
        series=self.series.currentData()
        self.series.blockSignals(True)
        self.series.clear()
        self.component.blockSignals(True)
        self.component.clear()
        self.component.addItem(ui('Все отобранные объекты'),None)
        choices = ({c['pair'] for _,c in self.comp_rows if c['pair'] is not None} if legacy else
                   {c['component'] for _,c in self.comp_rows})
        for k in sorted(choices):
            caption=ui('Пара SRC-017 {0}',k) if legacy else ui('Компонента {0}',k)
            self.component.addItem(caption,k)
            self.series.addItem(caption,k)
        if legacy:
            for a,c in self.comp_rows:
                if c['pair'] is None:
                    local=self.identifier(a,c)
                    self.component.addItem(local,local)
                    self.series.addItem(local,local)
        self.series.setCurrentIndex(max(0,self.series.findData(series)))
        self.series.blockSignals(False)
        self.render_composition()
        self.component.setCurrentIndex(max(0,self.component.findData(current)))
        self.component.blockSignals(False)
        self.render_chart()
        parts=[ui('На каждый срок приходится одна мышь. Профили описывают измеренные образцы.'),
               ui('Форма: физические главные оси с внутривоксельной дисперсией Δ²/12. Относительная яркость: процентиль F04 внутри мыши, канала и режима.'),
               ui('Референс {0} · SRC-017 {1}',ref['id'],self.reader.result['legacy']['model']),
               self.named[cond['state']]]
        if legacy:
            parts=[ui('SRC-017 · исходные классификаторы 6/8 недель и их режимы съёмки.'),
                   ui('Исходная P10 использует полные якоря. Столбец яркости показывает ранг SRC-017 в процентах.'),
                   self.reader.result['legacy']['model']]
        else:
            parts.append(ui('Подгонка в I по полным объектам после UNION_4. PCA ≤3, диагональная GMM ≤6 по BIC, порог вероятности 0,60.'))
        for r in data['summary']:
            a=r['animal']
            b=ref['balance'].get(a,{'used':0,'eligible':0})
            split=self.reader.result.get('application_split',{}).get(target,ref['split']).get(a,{'fit':[],'held':[]})
            if not legacy:
                parts.append(ui('{0} · отобрано в fit {1}/{2} · CZI референса {3}, отложено {4} · неизвестный QC {5}, неполная граница {6}',
                           a,b['used'],b['eligible'],len(split['fit']),len(split['held']),r['unknown'],r['boundary']))
            else:
                parts.append(a)
            parts.extend(join_text(' · ',(self.named.get(k,k),str(v))) for k,v in sorted(r['reasons'].items()))
            if legacy:
                tpl=self.reader.by_scope.get((a,target,'MORPHOLOGY' if self.space.currentIndex()==0 else 'RELATIVE_RAW_RANKS'))
                if tpl:
                    parts.append(ui('Исходные компоненты по порядку пар SRC-017: {0} · режим {1}',
                                 ', '.join(map(str,tpl['candidate_components'])),tpl['mode']))
        self.meta.setPlainText(join_text('\n',parts))
        self.render_objects()

    def render_chart(self,*_):
        if not self.data:
            return
        key=self.feature.currentData()
        k=self.component.currentData()
        if k is None:
            values=[(r['animal'],r['features'][key]) for r in self.data['distributions']]
        else:
            values=[(a,c['physical'][key]) for a,c in self.comp_rows if self.identifier(a,c)==k]
        self.chart.values=values
        self.chart.update()
        fill(self.quantiles,[(a,str(d['n']),*[number(x) for x in (d['quantiles'] or [None]*5)]) for a,d in values])

    def identifier(self,animal,component):
        if self.branch.currentData()!=V.OLD:
            return component['component']
        return component['pair'] if component['pair'] is not None else f"{animal} · ID {component['component']}"

    def render_composition(self,*_):
        if not self.data:
            return
        k=self.series.currentData()
        name=self.chart_metric.currentData()
        self.composition_chart.values=[(a,{'n':c['n'], 'quantiles':[c[name]]*5 if c[name] is not None else None})
            for a,c in self.comp_rows if k is not None and self.identifier(a,c)==k]
        self.composition_chart.points=True
        self.composition_chart.update()

    def drill(self,index,_column):
        a,c=self.comp_rows[index]
        self.component.setCurrentIndex(max(0,self.component.findData(self.identifier(a,c))))
        self.tabs.setCurrentIndex(1)

    def reset_page(self,*_):
        self.page=0
        self.selected_key=None
        self.render_objects()

    def move(self,delta):
        self.page+=delta
        self.selected_key=None
        self.render_objects()

    def render_objects(self):
        if not self.data:
            return
        rows=[i for i in self.data['objects'] if i['animal']==self.animal.currentData()]
        pos=next((i for i,r in enumerate(rows) if r['object']['key']==self.selected_key),None)
        self.page=pos//50 if pos is not None else max(0,min(self.page,(len(rows)-1)//50))
        self.page_rows=rows[self.page*50:(self.page+1)*50]
        self.objects.blockSignals(True)
        fill(self.objects,[(r['scene'][:12],str(r['object']['id']),number(r['label']['component']),number(r['label'].get('confidence')),
             *[number(r['object']['values'][k]) for k in ('volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3','acquired_Z')],
             self.named.get(r['label']['reason'],r['label']['reason'] or ui('Назначено'))) for r in self.page_rows])
        self.objects.blockSignals(False)
        self.back.setEnabled(self.page>0)
        self.forward.setEnabled((self.page+1)*50<len(rows))
        self.counter.setText(ui('Страница {0}/{1} · объектов {2}',self.page+1 if rows else 0,(len(rows)+49)//50,len(rows)))
        if self.page_rows:
            i=pos%50 if pos is not None else 0
            self.objects.selectRow(i)
            self.inspect(i)
        else:
            self.selected_key=None
            self.detail.clear()

    def inspect(self,index,*_):
        if not 0<=index<len(getattr(self,'page_rows',())):
            return
        r=self.page_rows[index]
        o=r['object']
        self.selected_key=o['key']
        self.detail.setPlainText(join_text('\n',[ui('Поле {0} · ID {1} · объект {2}',r['scene'],o['id'],o['key']),
                    ui('CZI {0} · шаги Z/Y/X, мкм: {1}',r['source'],' / '.join(map(number,r['pitch']))),
                    ui('Вероятности компонент: {0}', ' / '.join(map(number,r['label']['posterior'] or [])) or '—'),
                    ui('Сферичность: {0} · {1}', number(o['values']['sphericity']),self.surface_names.get(o['surface_method'],o['surface_method']))]))
