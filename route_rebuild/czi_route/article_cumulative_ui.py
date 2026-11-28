"""Inspect the dose and the equal-field comparisons of a cumulative TRAIN study."""
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QHBoxLayout,QVBoxLayout

from . import article_cumulative as A, article_technical as F
from .article_cumulative_math import MODELS
from .article_domain_ui import combo,fill,number
from .article_technical_charts import Curves
from .article_technical_ui import CHANNELS,set_items
from .core import TARGETS
from .experiment_qt import Work,button,table
from .qt_text import QDialog,QFileDialog,QLabel,QTabWidget,QWidget,QPlainTextEdit
from .ui_language import LanguageSelector,application_language
from .ui_text import ui,diagnostic,join_text


class CumulativeDialog(QDialog):
    def __init__(self,root,ref,owner):
        super().__init__(owner)
        self.root,self.ref,self.owner=Path(root),ref,owner
        self.setObjectName('articleCumulative')
        self.setWindowTitle(ui('Кумулятивное обучение'))
        self.setProperty('compassLiveTranslation',True)
        self.resize(1160,775)
        self.data=self.worker=self.release=None
        self.writable=not (self.root/'PORTABLE.json').exists()
        layout=QVBoxLayout(self)
        top=QHBoxLayout();layout.addLayout(top)
        self.history=combo('cumulativeHistory',[]);self.history.setMinimumWidth(155);top.addWidget(self.history)
        self.import_button=button(ui('Принять комплект F07…'),self.choose,top,'importCumulative')
        self.collect_button=button(ui('Сверить возврат обучения…'),self.collect,top)
        self.queue_button=button(ui('Очередь TRAIN…'),self.queue,top)
        self.stop=button(ui('Приостановить'),self.cancel,top)
        self.stop.setEnabled(False)
        top.addStretch()
        self.language=LanguageSelector(application_language());top.addWidget(self.language)
        self.note=QLabel(ui('Откройте результат обучения и архив исходной ветви A.'))
        self.note.setWordWrap(True);layout.addWidget(self.note)
        filters=QHBoxLayout();layout.addLayout(filters)
        self.target=combo('cumulativeTarget',list(zip(TARGETS,CHANNELS)))
        self.animal=combo('cumulativeAnimal',[])
        self.endpoint=combo('cumulativeEndpoint',[(k,s) for k,s in (
            ('3D_AP50','3D AP50'),('3D_AP75','3D AP75'),('XY_AP50','XY AP50'),('XY_AP75','XY AP75'),
            ('P10_DENSITY',ui('Δ плотности P10, мм⁻³')),('P10_MAE',ui('Средняя |ΔN| в P10')),('P10_DELTA',ui('ΔN в P10')),
            ('3D_SPLITS',ui('Разделения')),('3D_MERGES',ui('Слияния')))])
        for widget,width in ((self.target,135),(self.animal,115),(self.endpoint,220)):
            widget.setMinimumWidth(width)
            widget.setSizeAdjustPolicy(widget.SizeAdjustPolicy.AdjustToContents)
        for text,widget in ((ui('Канал'),self.target),(ui('Животное'),self.animal),(ui('Показатель'),self.endpoint)):
            filters.addWidget(QLabel(text));filters.addWidget(widget)
        filters.addStretch()
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        def page(name):
            widget=QWidget();self.tabs.addTab(widget,name);return QVBoxLayout(widget)
        def grid(box,headers):
            grid=table(headers);box.addWidget(grid);return grid
        dose=page(ui('Доза обучения'))
        self.dose_plot=Curves();dose.addWidget(self.dose_plot)
        self.dose_grid=grid(dose,(ui('Модель'),ui('Начальные веса'),'TRAIN',ui('Шаги этапа'),ui('Наследовано'),ui('Добавлено'),ui('Итого у животного')))
        self.dose_note=QLabel(ui('Доли TRAIN рассчитаны при равном весе животных. Одна ветвь B публикует две точки.'))
        self.dose_note.setWordWrap(True);dose.addWidget(self.dose_note)
        check=page(ui('Парные CHECK'))
        self.check_plot=Curves();check.addWidget(self.check_plot)
        self.pairs=grid(check,(ui('Сравнение'),ui('Поля CHECK'),ui('Левая'),ui('Правая'),ui('Разность'),ui('Животное в TRAIN')))
        self.field_table=grid(check,(ui('Поле'),ui('Сравнение'),ui('Левая'),ui('Правая'),ui('Разность'),ui('Состояние')))
        self.pair_note=QLabel(ui('Разность = правая − левая. B7200 и C различаются историей оптимизатора.'))
        self.pair_note.setWordWrap(True);check.addWidget(self.pair_note)
        audit=page(ui('Происхождение и архив A'))
        self.archive=grid(audit,(ui('Поле'),'XY AP50','3D AP50',ui('P10 архива, мкм³'),ui('P10 F06, мкм³'),ui('Сверка')))
        self.run_table=grid(audit,(ui('Ветвь'),ui('Этап'),ui('Шаги'),ui('Исходных TRAIN'),ui('Добавленных TRAIN'),ui('Веса'),ui('CHECK')))
        self.details=QPlainTextEdit(readOnly=True);audit.addWidget(self.details)
        self.run_table.currentCellChanged.connect(self.detail)
        for widget in (self.target,self.animal,self.endpoint):
            widget.currentIndexChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)
        self.history.currentIndexChanged.connect(self.reopen)
        self.set_busy(False)
        self.revisions(owner.state.get(A.HEADS,{}).get(ref['id']))
        if self.history.currentData():
            QTimer.singleShot(0,self.reopen)

    def revisions(self,selected):
        rows=self.owner.state.get(A.SLOT,{})
        set_items(self.history,[(k,k[:16]) for k,v in rows.items() if v['technical']==self.ref['id']])
        self.history.blockSignals(True)
        self.history.setCurrentIndex(self.history.findData(selected))
        self.history.blockSignals(False)

    def set_busy(self,busy):
        self.import_button.setEnabled(self.writable and not busy)
        self.collect_button.setEnabled(self.writable and not busy)
        self.queue_button.setEnabled(self.writable and not busy)
        self.history.setEnabled(not busy)
        self.stop.setEnabled(busy)

    def queue(self):
        from .article_cumulative_queue_ui import QueueDialog
        existing=getattr(self,'queue_dialog',None)
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        provider=getattr(self.owner.parent(),'provider',None)
        d=QueueDialog(self.root,self.owner.state['experiment_id'],provider,self)
        d.setAttribute(Qt.WA_DeleteOnClose)
        self.queue_dialog=d
        d.destroyed.connect(lambda *_:setattr(self,'queue_dialog',None))
        d.open()

    def choose(self):
        name=QFileDialog.getExistingDirectory(self,ui('Комплект доказательств F07'))
        if name:
            self.receive(name)

    def collect(self):
        source=QFileDialog.getExistingDirectory(self,ui('Возврат с ветвями B, C и D'))
        if not source:return
        archive=QFileDialog.getExistingDirectory(self,ui('Архив первоначального обучения A'))
        if archive:
            self.receive(source,archive=archive)

    def receive(self,name,*,archive=None):
        expected=self.owner.revisions()
        def receive(stop,progress):
            from .article_cumulative_collect import collect
            from .article_intake import staging
            from contextlib import ExitStack
            with ExitStack() as stack:
                folder=name
                if archive:
                    stage=staging(self.root);stage.mkdir(parents=True,exist_ok=True)
                    folder=stack.enter_context(TemporaryDirectory(dir=stage))
                    collect(name,archive,folder,boundary=stop,progress=progress)
                ref,v=A.register(self.root,self.ref,expected,folder,boundary=stop,progress=progress)
                return ref,v,F.read_tables(self.root,v)
        self.work(receive,True)

    def reopen(self,*_):
        key=self.history.currentData()
        if key and not self.worker:
            ref=self.owner.state[A.SLOT][key]
            def load(stop,progress):
                v=A.open_result(self.root,ref)
                stop()
                return ref,v,F.read_tables(self.root,v)
            self.work(load,False)

    def work(self,fn,publish):
        self.set_busy(True)
        self.note.setText(ui('Проверяются файлы результата…'))
        task=self.worker=Work(fn,self);payload={}
        task.result.connect(lambda value:payload.update(value=value),Qt.QueuedConnection)
        task.failed.connect(lambda error:payload.update(error=error),Qt.QueuedConnection)
        task.progress.connect(lambda n,total,s:self.note.setText(ui('Проверено {0}/{1} · {2}',n,total,s)),Qt.QueuedConnection)
        def finish():
            self.worker=None
            self.set_busy(False)
            try:
                if 'error' in payload:
                    if self.release:self.revisions(self.release['id'])
                    self.note.setText(diagnostic(payload['error']))
                    return
                ref,self.release,self.data=payload['value']
                if publish:
                    self.owner.state.setdefault(A.SLOT,{})[ref['id']]=ref
                    self.owner.state.setdefault(A.HEADS,{})[self.ref['id']]=ref['id']
                    self.owner.refresh()
                self.revisions(ref['id'])
                animals=sorted(self.release['projects'])
                set_items(self.animal,[(a,a) for a in animals])
                c=self.release['counts']
                self.note.setText(ui('{0} задач · {1} новых обновлений · парные CHECK {2}/{3}. GT размечена с помощью модели.',
                                     c['research_jobs'],c['new_updates'],c['observed_pairs'],c['expected_pairs']))
                self.refresh()
            finally:task.deleteLater()
        task.finished.connect(finish,Qt.QueuedConnection);task.start()

    def language_change_blocked(self):
        return self.worker is not None

    def cancel(self):
        if self.worker:self.worker.cancel.set()

    def reject(self):
        if self.worker:self.cancel()
        else:super().reject()

    def refresh(self,*_):
        if not self.data:return
        t,a,k=self.target.currentData(),self.animal.currentData(),self.endpoint.currentData()
        self.points=[p for p in self.data['points'] if p['target']==t]
        if not self.points or not a:return
        index=self.tabs.currentIndex()
        self.endpoint.setEnabled(index==1)
        if index==0:
            fill(self.dose_grid,[(p['model'],p['initial'],str(len(p['train'])),number(p['update']),
                 number(p['inherited_by_animal'].get(a,0)),number(p['current_by_animal'].get(a,0)),number(p['total_by_animal'].get(a,0)))
                 for p in self.points])
            self.dose_plot.show_series(list(MODELS),[(ui('Шаги этапа'),[p['current_by_animal'].get(a,0) for p in self.points]),
                 (ui('Накопленные шаги'),[p['total_by_animal'].get(a,0) for p in self.points])],a,paired=True)
        elif index==1:
            rows=[r for r in self.data['project_contrasts'] if (r['target'],r['animal'])==(t,a)]
            labels=[r['left']+' → '+r['right'] for r in rows]
            values=lambda side:[r[side+'_summary']['metrics'].get(k) for r in rows]
            self.check_plot.show_series(labels,[(ui('Левая'),values('left')),(ui('Правая'),values('right'))],self.endpoint.currentText(),paired=True)
            def seen(s):return ui('знакомое') if s=='SEEN_ANIMAL_NEW_FIELD' else ui('новое')
            fill(self.pairs,[(labels[i],f"{r['matched']}/{r['expected']}",number(values('left')[i]),number(values('right')[i]),
                 number(r['difference'].get(k)),join_text(' → ',[seen(r['left_exposure']),seen(r['right_exposure'])])) for i,r in enumerate(rows)])
            field_values=[]
            for r in self.data['paired_fields']:
                if (r['target'],r['animal'])!=(t,a):continue
                left,right=(r.get(side+'_values',{}).get(k) for side in ('left','right'))
                difference=None if left is None or right is None else right-left
                field_values.append((r['case'],r['left']+' → '+r['right'],number(left),number(right),
                    number(difference),ui('Сопоставлено') if r['state']=='OBSERVED' else r['state']))
            fill(self.field_table,field_values)
        else:
            rows=[r for r in self.data['archive'] if r['target']==t and self.data['cases'][r['case']]['animal']==a]
            def endpoint(r,k,side):return number(r['values'].get(k,{}).get(side))
            fill(self.archive,[(r['case'],endpoint(r,'XY_AP50','current'),endpoint(r,'3D_AP50','current'),
                 endpoint(r,'P10_VOLUME','archive'),endpoint(r,'P10_VOLUME','current'),
                 ui('AP совпадает, область P10 изменилась') if r['state']=='MATCHED_AP_DIFFERENT_P10_SUPPORT' else r['state']) for r in rows])
            original=set(self.points[0]['train'])
            fill(self.run_table,[(p['model'],ui('Завершено'),f"{p['update']}/{p['planned']}",str(len(set(p['train'])&original)),
                 str(len(set(p['train'])-original)),ui('Файл проверен') if p['weight_state']=='BYTES_VERIFIED' else ui('Архивная сверка'),
                 str(len({r['case'] for r in self.data['paired_fields'] if r['target']==t and r['state']=='OBSERVED'
                         and p['model'] in (r['left'],r['right'])}))) for p in self.points])
            if self.run_table.currentRow()<0:self.run_table.selectRow(0)
            self.detail(self.run_table.currentRow())

    def detail(self,i,*_):
        if not self.data or not hasattr(self,'points') or not 0<=i<len(self.points):return
        p=self.points[i]
        self.details.setPlainText(join_text('\n',[p['model']+' · '+p['optimizer'], 'TRAIN · '+', '.join(p['animals']),
            'SHA-256 · '+p['weights'], join_text(' · ',[ui('Исходные веса'),p['initial_weights']]),
            join_text(' · ',[ui('Задание'),p['job']]),
            'Seed · '+str(p['seed'])+'    LR · '+str(p['schedule_epoch']), 'Checkpoints · '+', '.join(map(str,sorted(map(int,p['history']))))]))
