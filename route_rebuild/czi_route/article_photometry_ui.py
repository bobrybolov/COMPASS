"""QC and native photometry of the four-mouse experiment, including offline results."""
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout

from . import article_photometry as P, article_qc_views as V
from .article_domain_ui import combo, explanation, fill, number, options
from .article_qc_math import DONORS, POLICIES, RULES, keep, photons, rule_state
from .core import TARGETS
from .experiment_qt import Work, button, table
from .qt_text import QComboBox, QDialog, QFileDialog, QLabel, QPlainTextEdit, QTabWidget, QWidget, display
from .ui_text import diagnostic, join_text, ui


def labels():
    return dict(ALL=ui('Все ID'),UNION_4=ui('Без установленного дефекта'),
        COMPLETE_DIAGNOSTICS=ui('Все четыре признака проверены'),
        GEOMETRY_FRAGMENTED=ui('Без фрагментации'),LOW_AXIAL_SUPPORT=ui('Достаточно слоёв Z'),
        LOW_CONTRAST=ui('Без низкого контраста'),LOW_MARGIN=ui('Без низкого запаса модели'))


def rule_names():
    return (ui('Фрагментация'),ui('Недостаточно слоёв Z'),ui('Низкий контраст'),ui('Низкий запас модели'))


def state_name(state):
    return {'TRUE':ui('Есть дефект'),'FALSE':ui('Нет дефекта'),'UNKNOWN':ui('Неизвестно')}[state]


def describe_pattern(pattern):
    return join_text(' · ',(join_text(' — ',[label,state_name(rule_state(pattern,rule))])
                            for label,rule in zip(rule_names(),RULES)))


def union_outcome(pattern):
    if not keep(pattern,'UNION_4'):
        return ui('Исключён по установленному дефекту')
    if keep(pattern,'COMPLETE_DIAGNOSTICS'):
        return ui('Все четыре признака благополучны')
    return ui('Оставлен с неполной диагностикой')


class ChangeChart(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(122)
        self.setAccessibleName(ui('Парные изменения по тем же полям'))
        self.values=[]
        self.unit=''

    def show_values(self,rows,metric,unit):
        self.values=[(name,data['delta'][metric]) for name,data in rows]
        self.unit=unit
        self.setToolTip(join_text('\n',(n+'  '+number(v)+' '+unit for n,v in self.values)))
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fg=self.palette().windowText().color()
        w=self.width()
        value_width=153
        label_width=min(260,max(130,int(w*.27)))
        left,right=label_width,w-value_width
        if right<=left or not self.values:
            return
        v=[x for _,x in self.values if x is not None]
        low,high=min([0,*v]),max([0,*v])
        def xx(x):
            return int(left+(right-left)*(x-low)/(high-low)) if high>low else left
        zero=xx(0)
        p.setPen(fg)
        p.drawLine(zero,6,zero,self.height()-6)
        step=(self.height()-10)//len(self.values)
        for i,(name,x) in enumerate(self.values):
            y=7+i*step+step//2
            p.setPen(fg)
            p.drawText(3,y+4,display(name))
            if x is not None:
                end=xx(x)
                p.fillRect(min(zero,end),y-5,max(2,abs(zero-end)),10,QColor('#497fba' if x<=0 else '#b26b37'))
            p.drawText(right+8,y+4,number(x)+' '+self.unit)


class PhotometryDialog(QDialog):
    def __init__(self,root,ref,owner,parent):
        super().__init__(parent)
        self.root,self.ref,self.owner=Path(root),ref,owner
        self.worker=self.reader=self.field=self.directory=None
        self.project_fields={}
        self.busy=False
        self.runs=[]
        self.object_rows=[]
        self.examples={}
        self.diagnostics={}
        self.match_key=None
        self.matches=[]
        self.match_ids={}
        self.field_target=None
        self.navigation_scope=None
        self.displayed=None
        self.names=labels()
        self.setWindowTitle(ui('QC и фотометрия'))
        self.setObjectName('articlePhotometry')
        self.resize(1100,765)
        base=QVBoxLayout(self)
        top=QHBoxLayout()
        base.addLayout(top)
        self.pick=button(ui('Выбрать возврат расчёта…'),self.choose,top,'photometrySources')
        self.start=button(ui('Собрать QC и фотометрию'),self.calculate,top,'calculatePhotometry')
        self.stop=button(ui('Остановить'),self.cancel,top)
        self.revise=button(ui('Применить редакцию QC…'),self.load_cohort,top,'rebindQCCohort')
        self.history=QComboBox()
        self.history.setObjectName('photometryHistory')
        top.addWidget(self.history,1)
        self.history.activated.connect(self.reopen)
        self.notice=QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        base.addWidget(self.notice)
        grid=QGridLayout()
        base.addLayout(grid)
        self.animal=combo('qcAnimal',[])
        self.target=combo('qcTarget',zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI')))
        opts=options()
        self.region=combo('qcRegion',[(k,opts[k]) for k in ('D','I','E','IC','EC','I_FRAME','IC_FRAME')])
        self.domain=combo('qcDomain',[(k,opts[k]) for k in ('GEOMETRY','DONOR_UNION','TISSUE',
                                        'TISSUE_MATCHED_GEOMETRY','DONOR_FRAME','HISTORICAL_RESIDUAL')])
        self.filter=combo('qcNumerator',[(k,self.names[k]) for k in POLICIES])
        self.filter.setCurrentIndex(1)
        self.donor=combo('qcDonor',[(k,self.names[k]) for k in POLICIES])
        self.z=combo('qcZ',[(i,str(i)) for i in (2,3,4)])
        self.z.setCurrentIndex(1)
        self.margin=combo('qcMargin',[('ARCHIVED',ui('Архивный профиль')),('DIRECT',ui('Прямой запас по логитам'))])
        self.cohort=combo('qcCohort',[('ALL',ui('Все поля')),('QC',ui('Подтверждённый QC'))])
        for i,(label,control) in enumerate([(ui('Проект'),self.animal),(ui('Канал'),self.target),
            (ui('Область'),self.region),(ui('Опора'),self.domain),(ui('Целевые ID'),self.filter),
            (ui('Донорские ID'),self.donor),(ui('Минимум Z'),self.z),(ui('Запас модели'),self.margin)]):
            row,col=divmod(i,4)
            grid.addWidget(QLabel(label),row*2,col)
            grid.addWidget(control,row*2+1,col)
        select=QHBoxLayout()
        base.addLayout(select)
        select.addWidget(QLabel(ui('Состав для графика и полей')))
        select.addWidget(self.cohort)
        select.addWidget(QLabel(ui('Поле')))
        self.scene=combo('qcField',[])
        select.addWidget(self.scene,1)
        self.tabs=QTabWidget()
        base.addWidget(self.tabs,1)
        pg=QWidget()
        layout=QVBoxLayout(pg)
        self.coverage=QLabel()
        self.coverage.setWordWrap(True)
        layout.addWidget(self.coverage)
        self.results=table([ui('Состав'),ui('Поля'),ui('Состояние'),'N','V (µm³)','ρ (1/mm³)',ui('Неполная диагностика')])
        self.results.setMaximumHeight(170)
        layout.addWidget(self.results)
        metricbar=QHBoxLayout()
        layout.addLayout(metricbar)
        metricbar.addWidget(QLabel(ui('Парное изменение при очистке')))
        self.metric_selector=combo('qcMetric',[(0,'ΔN'),(1,'ΔV (µm³)'),(2,'Δρ (1/mm³)')])
        metricbar.addWidget(self.metric_selector)
        self.chart_coverage=QLabel()
        self.chart_coverage.setObjectName('qcCommonFieldCoverage')
        metricbar.addStretch()
        metricbar.addWidget(self.chart_coverage)
        self.chart=ChangeChart()
        layout.addWidget(self.chart,1)
        self.unknown=QLabel()
        self.unknown.setWordWrap(True)
        layout.addWidget(self.unknown)
        self.tabs.addTab(pg,ui('Изменение измерений'))
        pg=QWidget()
        layout=QVBoxLayout(pg)
        self.diagnostic_coverage=QLabel()
        self.diagnostic_coverage.setWordWrap(True)
        layout.addWidget(self.diagnostic_coverage)
        self.retention=QLabel()
        self.retention.setWordWrap(True)
        layout.addWidget(self.retention)
        self.diagnostic_tabs=QTabWidget()
        self.diagnostic_tabs.setMaximumHeight(182)
        self.causes=table([ui('Признак'),ui('Есть дефект'),ui('Нет дефекта'),ui('Неизвестно'),ui('Охват')])
        self.causes.setObjectName('qcRuleCounts')
        self.causes.cellClicked.connect(self.open_diagnostic_object)
        self.causes.cellActivated.connect(self.open_diagnostic_object)
        self.diagnostic_tabs.addTab(self.causes,ui('По признакам'))
        page=QWidget()
        bits_layout=QVBoxLayout(page)
        bits_layout.setContentsMargins(0,0,0,0)
        self.bit_caption=QLabel(ui('Порядок битов от младшего к старшему — фрагментация, Z, контраст, запас модели.'))
        bits_layout.addWidget(self.bit_caption)
        self.groups=table([ui('Биты дефекта'),ui('Биты известных признаков'),ui('Якоря'),ui('Решение UNION_4')])
        self.groups.setObjectName('qcCombinations')
        self.groups.cellClicked.connect(self.open_combination)
        self.groups.cellActivated.connect(self.open_combination)
        bits_layout.addWidget(self.groups)
        self.diagnostic_tabs.addTab(page,ui('Сочетания признаков'))
        layout.addWidget(self.diagnostic_tabs)
        self.match_bar=QWidget()
        navigation=QHBoxLayout(self.match_bar)
        navigation.setContentsMargins(0,0,0,0)
        self.match_label=QLabel()
        navigation.addWidget(self.match_label,1)
        self.back_match=button(ui('Предыдущий объект'),lambda:self.step_match(-1),navigation,'qcPreviousMatch')
        self.next_match=button(ui('Следующий объект'),lambda:self.step_match(1),navigation,'qcNextMatch')
        button(ui('Все объекты поля'),self.show_scene,navigation,'qcClearMatches')
        layout.addWidget(self.match_bar)
        self.match_bar.hide()
        self.objects=table([ui('Исходный ID'),ui('До'),ui('После'),ui('Дефект / известно'),
                            'RAW (ADU)','b (ADU)',ui('Ранг, %')])
        self.objects.setObjectName('qcObjectRows')
        layout.addWidget(self.objects,1)
        self.details=QPlainTextEdit(readOnly=True)
        self.details.setMaximumHeight(130)
        layout.addWidget(self.details)
        inspect_bar=QHBoxLayout()
        layout.addLayout(inspect_bar)
        self.inspect=button(ui('Маска в XY/XZ/YZ'),self.show_mask,inspect_bar,'inspectPhotometryMask')
        self.inspect_donor=button(ui('Донор в точке якоря'),lambda:self.show_mask(donor=True),
                                  inspect_bar,'inspectPhotometryDonor')
        self.inspect_donor.hide()
        self.tabs.addTab(pg,ui('Причины и объекты'))
        pg=QWidget()
        layout=QVBoxLayout(pg)
        self.modes=table([ui('Режим съёмки'),ui('Окно, ADU'),ui('Маски, ADU'),
                          ui('Вклад в окно, ADU'),ui('Референс, ID / поля')])
        self.mode_caption=QLabel(ui('Под значением указан охват полей данного режима.'))
        layout.addWidget(self.mode_caption)
        self.modes.setMaximumHeight(150)
        layout.addWidget(self.modes)
        self.photo=QPlainTextEdit(readOnly=True)
        layout.addWidget(self.photo)
        self.cal=button(ui('Сопоставимость режимов съёмки…'),self.open_calibration,layout)
        self.tabs.addTab(pg,ui('Фотометрия и ранги'))
        self.controls=(self.animal,self.target,self.filter,self.donor,self.margin,self.z,self.cohort,self.region,self.domain)
        for control in self.controls:
            control.activated.connect(self.reload)
        self.scene.activated.connect(self.show_scene)
        self.modes.cellClicked.connect(self.open_mode)
        self.tabs.currentChanged.connect(self.update_filters)
        self.metric_selector.activated.connect(self.plot)
        self.objects.currentCellChanged.connect(self.show_object)
        self.refresh_history()
        self.set_busy(False)
        if self.history.count():
            self.reopen()
        else:
            self.notice.setText(ui('Выберите папку с полевыми результатами принятого расчёта.'))

    def refresh_history(self,selected=None):
        self.history.clear()
        s=self.owner.state
        selected=selected or s.get(P.HEADS,{}).get(self.ref['id'])
        for k,r in sorted(s.get(P.SLOT,{}).items()):
            if r['geometry']==self.ref['id']:
                self.history.addItem(k[:16],r)
                if selected==k:
                    self.history.setCurrentIndex(self.history.count()-1)

    def choose(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Возврат полевых результатов'))
        if folder:
            self.directory=Path(folder)
            if self.directory.is_symlink():
                self.directory=None
                self.notice.setText(ui('Выбрана ссылка. Для проверки исходных файлов откройте папку, на которую она указывает.'))
            else:
                self.notice.setText(str(self.directory))
            self.set_busy(False)

    def set_busy(self,on):
        self.busy=on
        writable=not (self.root/'PORTABLE.json').exists()
        self.pick.setEnabled(writable and not on)
        self.start.setEnabled(writable and self.directory is not None and not on)
        newest=self.owner.state.get(P.HEADS,{}).get(self.ref['id'])
        self.revise.setEnabled(writable and not on and self.reader is not None and self.reader.result['id']==newest)
        self.stop.setEnabled(on)
        self.history.setEnabled(self.history.count()>0 and not on)
        self.tabs.setEnabled(self.reader is not None and not on)
        for c in (*self.controls,self.scene):
            c.setEnabled(self.tabs.isEnabled())
        self.update_filters()

    def update_filters(self,*_):
        ready=self.tabs.isEnabled()
        spatial=self.tabs.currentIndex()!=2
        self.domain.setEnabled(ready and spatial)
        self.region.setEnabled(ready and spatial)
        self.donor.setEnabled(ready and spatial and self.target.currentData() in DONORS and
                              self.domain.currentData() in ('DONOR_UNION','HISTORICAL_RESIDUAL'))

    def work(self,fn,done,*,restore_on_error=False):
        if self.worker:
            return
        self.set_busy(True)
        t=self.worker=Work(fn,self)
        result={}
        t.progress.connect(lambda n,total,name:self.notice.setText(ui('Обработано полей {0}/{1} · {2}',n,total,name)),Qt.QueuedConnection)
        t.result.connect(lambda v:result.update(value=v),Qt.QueuedConnection)
        t.failed.connect(lambda exc:result.update(error=exc),Qt.QueuedConnection)
        def finish():
            self.worker=None
            self.set_busy(False)
            try:
                if 'value' in result:
                    done(result['value'])
                elif 'error' in result:
                    if restore_on_error:
                        self.restore_displayed()
                    self.notice.setText(diagnostic(result['error']))
            finally:
                t.deleteLater()
        t.finished.connect(finish,Qt.QueuedConnection)
        t.start()

    def cancel(self):
        if self.worker:
            self.worker.cancel.set()

    def reject(self):
        if self.worker:
            self.cancel()
        else:
            super().reject()

    def calculate(self):
        revision=self.owner.revisions()
        incoming=self.directory
        def build(stop,progress):
            ref,v=P.registered(self.root,self.ref,revision,incoming,boundary=stop,progress=progress)
            return ref,P.Reader(self.root,v)
        def accept(pair):
            ref,reader=pair
            self.owner.state.setdefault(P.SLOT,{})[ref['id']]=ref
            self.owner.state.setdefault(P.HEADS,{})[self.ref['id']]=ref['id']
            self.owner.refresh()
            self.refresh_history(ref['id'])
            self.present(reader)
        self.work(build,accept)

    def load_cohort(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Подтверждённая редакция QC проекта'),'', 'JSON (*.json)')
        if not path:
            return
        animal,ref,expected=self.animal.currentData(),self.history.currentData(),self.owner.revisions()
        def apply(stop,progress):
            selected,result=P.revised_cohort(self.root,ref,expected,animal,Path(path))
            return selected,P.Reader(self.root,result)
        def complete(value):
            selected,reader=value
            self.owner.state.setdefault(P.SLOT,{})[selected['id']]=selected
            self.owner.state.setdefault(P.HEADS,{})[self.ref['id']]=selected['id']
            self.owner.refresh()
            self.refresh_history(selected['id'])
            self.present(reader,animal)
        self.work(apply,complete)

    def reopen(self,*_):
        ref=self.history.currentData()
        if ref:
            self.work(lambda stop,progress:P.Reader(self.root,P.open_result(self.root,ref)),self.present,restore_on_error=True)

    def restore_displayed(self):
        """Keep the visible filters and revision attached to the tables after a cancelled read."""
        if self.displayed is None:
            self.reader=None
        else:
            self.reader,values=self.displayed
            self.refresh_history(self.reader.result['id'])
            self.animal.clear()
            for animal in sorted(self.reader.result['cohorts']):
                self.animal.addItem(animal,animal)
            for control,value in zip(self.controls,values):
                control.setCurrentIndex(control.findData(value))
        self.set_busy(False)

    def present(self,reader,animal=None):
        self.reader=reader
        self.animal.clear()
        for a in sorted(reader.result['cohorts']):
            self.animal.addItem(a,a)
        if animal in reader.result['cohorts']:
            self.animal.setCurrentIndex(self.animal.findData(animal))
        self.reload()

    def reload(self,*_):
        if self.worker or not self.reader:
            return
        reader=self.reader
        a,t,r,d,rule,donor,z,margin,cohort=(c.currentData() for c in
            (self.animal,self.target,self.region,self.domain,self.filter,self.donor,self.z,self.margin,self.cohort))
        if t not in DONORS and d in ('DONOR_UNION','DONOR_FRAME','HISTORICAL_RESIDUAL'):
            self.domain.setCurrentIndex(0)
            d='GEOMETRY'
        if d not in ('DONOR_UNION','HISTORICAL_RESIDUAL'):
            donor='ALL'
        old=self.scene.currentData()
        def calculate(stop,progress):
            pops=V.summary(reader,a,t,r,d,rule,donor,z,margin,stop)
            factorial=V.factorial(reader,a,cohort,t,r,d,rule,donor,z,margin,stop)
            modes=V.by_mode(reader,a,cohort,t,rule,z,margin,stop)
            return pops,factorial,modes,reader.fields(a,cohort)
        def show(value):
            pops,self.runs,modes,fields=value
            self.params=t,r,d,rule,donor,z,margin
            self.project_fields={f['scene']:f for f in fields}
            co=reader.result['cohorts'][a]
            self.coverage.setText(ui('Исходный состав {0} · подтверждённый {1} · редакция QC {2}',
                   len(co['all']),number(len(co['selected']) if co['selected'] is not None else None),co['cohort_id'][:16]))
            rows=[]
            for name,p in pops.items():
                for title,what in ((ui('До'),'before'),(ui('После'),'after')):
                    count=p['unknown_any'] if what=='before' else p['unknown_after']
                    total=p[what][0]
                    coverage=f'{count}/{total} ({100*count/total:.1f}%)' if total else '0/0' if total==0 else '—'
                    rows.append((ui('Все поля') if name=='ALL' else ui('Подтверждённый QC'),
                         (ui('Ожидает просмотра QC') if p['status']=='WAIT_QC_REVIEW' else
                          ui('Исключены все поля') if p['status']=='CONFIRMED_EMPTY' else
                          f"{p['measured']}/{p['expected']}"),title,*map(number,p[what]),coverage))
            fill(self.results,rows)
            pop=pops[cohort]
            known_scope=pop['measured']>0
            self.unknown.setText(ui('Якорей с неизвестными признаками {0}. Из них без установленного дефекта {1}.',
                                    number(pop['unknown_any'] if known_scope else None),
                                    number(pop['unknown'] if known_scope else None))+'  '+
                join_text(' · ',(explanation(k)+f' ({n})' for k,n in pop['reasons'].items())))
            common=self.runs[0][2]
            self.chart_coverage.setText(ui('Ожидает просмотра QC') if pop['status']=='WAIT_QC_REVIEW' else
                ui('Исключены все поля') if pop['status']=='CONFIRMED_EMPTY' else
                ui('Общие поля для всех вариантов {0}/{1}',common['measured'],common['expected']))
            self.chart_coverage.setToolTip(join_text(' · ',(explanation(k)+f' ({n})' for k,n in common['reasons'].items())))
            diag=pop['diagnostics']
            self.examples=diag['examples']
            self.diagnostics=diag
            scope=(reader.result['id'],a,t)
            previous_key=self.match_key if scope==self.navigation_scope else None
            previous_address=self.selected_address()
            self.navigation_scope=scope
            self.reset_matches()
            caption=ui('Поля с исходными ID {0}/{1} · якорей в области {2}',
                       diag['fields'],pop['expected'],number(diag['anchors'] if diag['fields'] else None))
            if diag['anchors']:
                caption=join_text(' · ',[caption,ui('Выберите число или сочетание признаков для просмотра всех подходящих ID.')])
            self.diagnostic_coverage.setText(caption)
            removed=sum(n for pattern,n in diag['combinations'].items() if not keep(pattern,'UNION_4'))
            complete=diag['combinations'].get((0,15),0)
            partial=diag['anchors']-removed-complete
            self.retention.setText(ui('UNION_4 · исключены {0} · сохранены с неполной диагностикой {1} · прошли все четыре проверки {2}.',
                                      *(number(n if diag['fields'] else None) for n in (removed,partial,complete))))
            cause_rows=[]
            for label,key in zip(rule_names(),RULES):
                yes,no,missing=diag['rules'][key]
                counts=[number(v if diag['fields'] else None) for v in (yes,no,missing)]
                coverage=f"{yes+no}/{diag['anchors']}" if diag['fields'] else '—'
                cause_rows.append((label,*counts,coverage))
            fill(self.causes,cause_rows)
            for i,rule_key in enumerate(RULES):
                for col,state in enumerate(('TRUE','FALSE','UNKNOWN'),1):
                    if state in self.examples[rule_key]:
                        item=self.causes.item(i,col)
                        font=item.font()
                        font.setUnderline(True)
                        item.setFont(font)
                        item.setForeground(self.palette().link())
                        item.setToolTip(display(ui('Просмотреть объекты с этим состоянием')))
            self.patterns=sorted(diag['combinations'])
            fill(self.groups,[(f'{b:04b}',f'{k:04b}',diag['combinations'][b,k],union_outcome((b,k)))
                              for b,k in self.patterns])
            self.groups.resizeRowsToContents()
            for row,pattern in enumerate(self.patterns):
                description=display(describe_pattern(pattern))
                for column in (0,1):
                    self.groups.item(row,column).setToolTip(description)
                self.groups.item(row,2).setForeground(self.palette().link())
                self.groups.item(row,2).setToolTip(display(ui('Просмотреть объекты с этим сочетанием признаков')))
            self.mode_ids=[m['mode'] for m in modes]
            def mode_value(m,key,support):
                return f"{number(m[key])}\n{m[support]}/{m['expected']}"
            fill(self.modes,[(str(m['mode'])[:14] if m['mode'] else ui('Режим неизвестен'),
                mode_value(m,'q_window','window_fields'),mode_value(m,'q_mask','mask_fields'),
                mode_value(m,'contribution','contribution_fields'),number(m['n_ref'])+' / '+number(m['ref_fields']))
                for m in modes])
            self.modes.resizeRowsToContents()
            self.scene.clear()
            for f in fields:
                self.scene.addItem(f"{f['name']} · S{f['selectors'].get('S',0)}",f['scene'])
            if old in self.project_fields:
                self.scene.setCurrentIndex(self.scene.findData(old))
            self.notice.setText(ui('Результат {0} · {1} полей · {2} проекта',
                                reader.result['id'][:16],reader.result['fields'],len(reader.result['cohorts'])))
            self.plot()
            if previous_key is None:
                self.show_field()
            else:
                self.open_matches(previous_key,previous_address)
            self.displayed=(reader,tuple(control.currentData() for control in self.controls))
        self.work(calculate,show,restore_on_error=True)

    def plot(self,*_):
        i=self.metric_selector.currentData()
        names=[ui('Без очистки'),ui('Только целевые'),ui('Только донорские'),ui('Целевые и донорские')]
        self.chart.show_values([(n,v) for n,(_,_,v) in zip(names,self.runs)],i,('','µm³','1/mm³')[i])

    def open_diagnostic_object(self,row,column):
        if not (0<=row<len(RULES) and 1<=column<=3):
            return
        state=('TRUE','FALSE','UNKNOWN')[column-1]
        self.open_matches((RULES[row],state))

    def open_combination(self,row,_column):
        if 0<=row<len(self.patterns):
            self.open_matches(self.patterns[row])

    def selected_address(self):
        row=self.objects.currentRow()
        if self.field and 0<=row<len(self.object_rows):
            return self.field['scene'],self.object_rows[row]['object']['id']

    def reset_matches(self):
        self.matches=[]
        self.match_ids={}
        self.match_key=None
        self.match_bar.hide()

    def open_matches(self,key,preferred=None):
        addresses=V.diagnostic_addresses(self.diagnostics,key)
        self.matches=addresses
        self.match_key=key
        self.match_ids=defaultdict(set)
        for scene,obj_id in addresses:
            self.match_ids[scene].add(obj_id)
        self.match_bar.show()
        if addresses:
            self.goto_match(preferred if preferred in addresses else addresses[0])
        else:
            self.back_match.setEnabled(False)
            self.next_match.setEnabled(False)
            self.match_label.setText(ui('Для выбранного состояния найдено 0 объектов.') if self.diagnostics['fields']
                                     else ui('Для выбранного состава нет исходных ID.'))
            self.show_field()

    def goto_match(self,address):
        scene,obj_id=address
        self.scene.setCurrentIndex(self.scene.findData(scene))
        self.show_field(select_id=obj_id)

    def step_match(self,delta):
        address=self.selected_address()
        if self.matches and address:
            index=bisect_left(self.matches,address)+delta
            if 0<=index<len(self.matches):
                self.goto_match(self.matches[index])

    def show_scene(self,*_):
        self.reset_matches()
        self.show_field()

    def open_mode(self,row,_column):
        mode=self.mode_ids[row]
        target=self.params[0]
        for scene,f in self.project_fields.items():
            if (f['channels'][target]['acquisition'] or {}).get('fingerprint')==mode:
                self.scene.setCurrentIndex(self.scene.findData(scene))
                self.show_scene()
                return

    def show_field(self,*_,select_id=None):
        previous=self.objects.currentRow()
        old_field=self.field
        old_target=self.field_target
        self.field_target=self.params[0]
        old_id=self.object_rows[previous]['object']['id'] if 0<=previous<len(self.object_rows) else None
        self.field=f=self.project_fields.get(self.scene.currentData())
        self.object_rows=V.object_evidence(self.reader,f,*self.params) if f else []
        if self.match_key is not None and f:
            allowed=self.match_ids.get(f['scene'],set())
            self.object_rows=[r for r in self.object_rows if r['object']['id'] in allowed]
        def flag(value):
            return '—' if value is None else '✓' if value else '×'
        self.objects.blockSignals(True)
        fill(self.objects,[(o['object']['id'],flag(o['before']),flag(o['after']),
             f"{o['flags'][0]:04b} / {o['flags'][1]:04b}",number(o['object']['q_raw']),
             number(o['object']['background'].get('median')),number(o['rank'])) for o in self.object_rows])
        self.objects.blockSignals(False)
        if self.object_rows:
            if select_id is None and old_field is f and old_target==self.field_target:
                select_id=old_id
            selected=next((i for i,r in enumerate(self.object_rows) if r['object']['id']==select_id),0)
            self.objects.selectRow(selected)
            self.objects.scrollToItem(self.objects.item(selected,0))
        self.show_object()
        has_volume=bool(f and self.params[0] in f.get('mask_targets',[]))
        self.inspect.setText(ui('Маска в XY/XZ/YZ') if has_volume or not f else
                             ui('Для этого поля объём маски отсутствует в архиве'))
        self.inspect.setEnabled(has_volume and bool(self.object_rows))
        if not f:
            self.photo.setPlainText(ui('В выбранном составе нет доступных полей.'))
            return
        t,_,_,rule,_,z,margin=self.params
        ch=f['channels'][t]
        mode=(ch['acquisition'] or {}).get('fingerprint')
        ref=self.reader.references.get((f['animal'],t,mode),{})
        if mode in self.mode_ids:
            self.modes.selectRow(self.mode_ids.index(mode))
        from .article_qc_math import bits,keep
        p=photons(ch,{o['id'] for o in ch['objects'] if keep(bits(o,z,margin),rule)})
        lines=[ui('Приобретённый CORE · native RAW · режим {0}',mode or '—'),
            ui('Окно: J {0} ADU·µm³, V {1} µm³, среднее {2} ADU.',
               number(p['J_window']),number(p['V_window']),number(p['q_window'])),
            ui('Маски: J {0} ADU·µm³, V {1} µm³, среднее {2} ADU. Вклад в окно {3} ADU.',
               number(p['J_mask']),number(p['V_mask']),number(p['q_mask']),number(p['mask_contribution'])),
            ui('Фон измерен у {0} из {1} объектов поля.',
               sum(o['background'].get('state')=='OBSERVED' for o in ch['objects']),len(ch['objects'])),
            ui('Референс внутри животного: {0} объектов, {1} полей. Минимум — 50 объектов и 3 поля.',
               number(ref.get('n')),number(ref.get('fields')))]
        if not mode:
            lines.append(ui('Режим съёмки не установлен. Доступны измерения отдельного поля.'))
        if ch.get('raw_reason'):
            lines.append(diagnostic(ch['raw_reason']))
        c=self.reader.result['counts'][f['animal']][t]
        lines.extend([ui('Исходный проект: фон измерен у {0} из {1}. Восстановлено {2}.',
                     c.get('observed_background',0),c['objects'],c.get('restored_background',0)),
                     ui('Размеры фонового кольца сохранены для {0} из {1} объектов проекта.',
                        c.get('documented_rings',0),c['objects']),
                     ui('Предельный цифровой код в окне {0} · насыщение детектора {1}.',
                        number(ch['window'].get('digital_endpoint_fraction')),number(ch['window'].get('detector_saturation_fraction')))])
        cal=[v for v in self.reader.result['calibrations'] if (v['project'],v['scene'],v['source'],v['target'])
              ==(f['project'],f['scene'],f['source'],t)]
        lines += [ui('Межпроектная шкала ADU требует подтверждённых детектора, окраски и сеанса.')] if not cal else [
            f"{c['estimand']} · {c['domain']} · {number(c['value'])} {c['units']} · {c['reason'] or c['evidence']} · {c['report'][:14]}"
            for c in cal]
        settings=(ch['acquisition'] or {}).get('settings') or {}
        def setting(key):
            entry=settings.get(key) or {}
            return entry.get('value') or entry.get('state') or '—'
        lines.append(ui('Детектор {0} · сеанс {1} · окраска {2}.',setting('detector'),setting('session_id'),setting('stain_batch')))
        for c in cal:
            profile=self.reader.result.get('calibration_profiles',{}).get(c['profile'],{})
            fit=profile.get('fit') or {}
            if fit:
                lines.append(ui('Перенос a={0}, b={1} ADU · диапазон {2} · независимая проверка {3}.',
                              number(fit.get('a')),number(fit.get('b')),fit.get('range_adu'),profile.get('state')))
                limits=profile.get('limits_adu') or {}
                lines.append(ui('Пределы независимой проверки в ADU · абсолютное смещение {0} · P95 {1}.',
                    number(limits.get('maximum_abs_bias_adu')),number(limits.get('maximum_p95_residual_adu'))))
                for check in fit.get('checks',[]):
                    if check.get('kind')=='CHECK':
                        residual=check.get('metrics') or {}
                        lines.append(ui('Участок {0} · точек {1} · смещение {2} ADU · P95 ошибки {3} ADU · {4}',
                            check.get('site') or check.get('pair'),number(residual.get('n')),number(residual.get('bias')),
                            number(residual.get('p95')),check.get('reason') or ui('В пределах допуска')))
            lines.append(ui('Сеанс {0} · окраска {1} · профиль {2}.',c.get('session') or '—',
                         c.get('stain_batch') or '—',profile.get('id','—')[:16]))
        self.photo.setPlainText(join_text('\n\n',lines))

    def show_object(self,*_):
        i=self.objects.currentRow()
        if not 0<=i<len(self.object_rows):
            self.inspect_donor.hide()
            self.details.clear()
            return
        r=self.object_rows[i]
        self.update_object_controls(r)
        o=r['object']
        bg=o['background']
        rank_label={'FIT':ui('Объект референса'),'APPLY':ui('Применение к независимому CZI'),
                    'FIT_SOURCE_ONLY':ui('Тот же CZI, объект вне референса'),
                    'REFERENCE_BELOW_MINIMUM':ui('Недостаточно объектов или полей в референсе'),
                    'BACKGROUND_UNAVAILABLE':ui('Нет измеренного фона'),
                    'OUTSIDE_CORE':ui('Якорь вне CORE'),'DIGITAL_ENDPOINT_OR_UNKNOWN':ui('Предельный код или нет диагностики'),
                    'CHECK_SPLIT_UNKNOWN':ui('Нет закреплённого состава CHECK'),
                    'ACQUISITION_ROSTER_INCOMPLETE':ui('Неполные сведения о режимах съёмки')}
        lines=[f"ID {o['id']} · {o['key']} · Z {o['z']}", describe_pattern(r['flags'])]
        link=r.get('donor')
        if link:
            source={
                'FIELD_TABLE':ui('сохранённая полевая таблица'),
                'REGISTERED_MASK':ui('сверено по объёмной маске'),
                'RECOVERED_FROM_MASK':ui('восстановлено по объёмной маске'),
                'OUTSIDE_SHARED_SUPPORT':ui('вне общей наблюдаемой опоры')}[link['evidence']]
            state={
                'BACKGROUND':ui('фон (метка 0)'), 'UNKNOWN':ui('неизвестно'),
                'CONFLICT':ui('ID не согласуется с донорской опорой'),
                'OUTSIDE_CORE':ui('якорь вне CORE'),
                'DONOR':join_text(' · ',[f"ID {link['id']}",ui('оставлен') if link['kept'] else ui('исключён')])}[link['state']]
            marker='AF647' if link['target']==TARGETS[1] else 'DAPI'
            lines.append(ui('Донор {0} в точке якоря: {1} · {2}.',marker,state,source))
        lines.extend([
            ui('Фон {0} ADU · после вычитания {1} ADU · контраст {2} · предельный код {3}.',
               number(bg.get('median')),number(o['q_net']),number(o['contrast']),number(o['digital_endpoint_fraction'])),
            ui('Кольцо {0}–{1} µm · доступно {2} из {3} µm³ · охват {4} · {5}.',
               number(bg.get('inner_um')),number(bg.get('outer_um')),number(bg.get('usable_um3')),
               number(bg.get('theoretical_um3')),number(bg.get('coverage')),bg.get('reason') or bg.get('state','—')),
            ui('Насыщение детектора {0} · {1}.',number(o.get('detector_saturation_fraction')),
               o.get('endpoint_reason') or ui('Предел детектора не зарегистрирован')
               if o.get('detector_saturation_fraction') is None else ui('Доля в маске')),
            ui('Ранг внутри животного {0} · {1} · архивный q_raw_common {2} ADU.',
               number(r['rank'])+('%' if r['rank'] is not None else ''),rank_label[r['rank_status']],number(o.get('q_raw_common')))])
        self.details.setPlainText(join_text('\n',lines))

    def update_object_controls(self,row):
        if self.match_key is not None:
            index=bisect_left(self.matches,self.selected_address())
            key,value=self.match_key
            if isinstance(key,int):
                description=f'{key:04b} / {value:04b}'
            else:
                description=join_text(' · ',[rule_names()[RULES.index(key)],state_name(value)])
            self.match_label.setText(ui('Объект {0} из {1} · {2}',index+1,len(self.matches),description))
            self.back_match.setEnabled(index>0)
            self.next_match.setEnabled(index+1<len(self.matches))
        link=row['donor']
        self.inspect_donor.setVisible(bool(link))
        self.inspect_donor.setEnabled(bool(link and link['target'] in self.field.get('mask_targets',[])
                                           and link['state'] in ('BACKGROUND','DONOR')))

    def show_mask(self,*,donor=False):
        from .article_domain_mask_ui import MaskDialog
        from . import article_domains as geometry
        from .analysis_contracts import require
        from .analysis_field_geometry import anchor_index
        i=self.objects.currentRow()
        if not self.field or not 0<=i<len(self.object_rows):
            return
        f,t=self.field,self.params[0]
        row=self.object_rows[i]
        obj=row['object']
        selected=obj['id']
        if donor:
            link=row['donor']
            if not link or link['state'] not in ('BACKGROUND','DONOR'):
                return
            t,selected=link['target'],link['id']
        def load(stop,progress):
            source=geometry.Reader(self.root,geometry.open_result(self.root,self.ref))
            data=source.mask((f['animal'],f['scene']),t)
            if donor:
                labels,grid=data
                idx=anchor_index(grid,obj['point'])
                require(idx is not None and int(labels[idx])==selected, 'ARTICLE_DONOR_ANCHOR_BINDING',
                        ui('ID донорской маски в точке якоря расходится с полевой записью.'))
            return data
        def ready(data):
            dialog=MaskDialog(data,{'objects':{}},t,selected or None,self,initial_point=obj['point'])
            if donor:
                marker='AF647' if t==TARGETS[1] else 'DAPI'
                dialog.setWindowTitle(ui('Донор {0} в точке якоря объекта {1}',marker,obj['id']))
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            self.viewer=dialog
            dialog.open()
        self.work(load,ready)

    def open_calibration(self):
        from .experiment_raw_ui import AcquisitionDialog
        dlg=AcquisitionDialog(self.root,self)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        self.acquisition_dialog=dlg
        dlg.open()
