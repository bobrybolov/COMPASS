"""Technical CHECK panels in the experiment inventory, including offline source drilldown."""
import json
from collections import Counter
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout
from . import article_technical as A, article_check_math as M
from .article_domain_ui import combo, fill, number
from .article_technical_charts import Curves
from .core import TARGETS
from .experiment_qt import Work, button, table
from .qt_text import QDialog, QFileDialog, QLabel, QPlainTextEdit, QTabWidget, QWidget
from .ui_language import LanguageSelector, application_language
from .ui_text import diagnostic, ui

ARM_NAMES=('RAW BASE','W BASE','RAW LOCAL','W LOCAL')
CHANNELS=('AF488 · TH','AF647 · NeuN','DAPI')
METRICS=('AP50','AP75','AP50_MACRO','AP75_MACRO','P10_DELTA','P10_MAE','P10_ABS_TOTAL','P10_DENSITY',
         'P10_ABS_DENSITY','COUNT_DELTA','COUNT_MAE','CORE_DENSITY','SPLITS','MERGES')


def metric_labels():
    return ('AP50 micro','AP75 micro','AP50 macro','AP75 macro',ui('ΔN в P10'),ui('Средняя |ΔN| в P10'),
            ui('|Сумма ΔN| в P10'),ui('Δ плотности P10, мм⁻³'),ui('Средняя |Δ плотности|, мм⁻³'),
            ui('ΔN в области оценки'),ui('Средняя |ΔN| в области оценки'),ui('Δ плотности CORE, мм⁻³'),
            ui('Разделения'),ui('Слияния'))


def summary_series(records, key):
    return [None if r.get(key) in ('',None) else float(r[key]) for r in records]


def set_items(widget, items):
    current=widget.currentData()
    widget.blockSignals(True)
    try:
        widget.clear()
        for k,label in items:
            widget.addItem(label,k)
        widget.setCurrentIndex(max(0,widget.findData(current)))
    finally:
        widget.blockSignals(False)


class TechnicalDialog(QDialog):
    def __init__(self,root,ref,owner):
        super().__init__(owner)
        self.root,self.ref,self.owner=Path(root),ref,owner
        self.setObjectName('articleTechnical')
        self.setWindowTitle(ui('Технические панели CHECK'))
        self.setProperty('compassLiveTranslation',True)
        self.resize(1210,842)
        self.worker=self.data=self.release=None
        self.writable=not (self.root/'PORTABLE.json').exists()
        layout=QVBoxLayout(self)
        actions=QHBoxLayout();layout.addLayout(actions)
        self.import_button=button(ui('Принять результаты CHECK…'),self.choose,actions,'acceptTechnicalCheck')
        self.history=combo('checkRelease',[])
        actions.addWidget(self.history,1)
        self.stop=button(ui('Отменить'),self.cancel,actions)
        self.language=LanguageSelector(application_language());actions.addWidget(self.language)
        self.stop.setEnabled(False);self.import_button.setEnabled(self.writable)
        self.note=QLabel(ui('Выберите каталог с опубликованным комплектом CHECK.'))
        self.note.setWordWrap(True);self.note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.note)
        filters=QHBoxLayout();layout.addLayout(filters)
        self.animal=combo('checkAnimal',[]); self.target=combo('checkTarget',list(zip(TARGETS,CHANNELS)))
        self.space=combo('checkDimension',[('3D','3D'),('XY','XY')])
        self.metric_choice=combo('checkMetric',list(zip(METRICS,metric_labels())))
        for name,w in ((ui('Образец'),self.animal),(ui('Канал'),self.target),(ui('Сопоставление'),self.space),
                       (ui('Показатель'),self.metric_choice)):
            filters.addWidget(QLabel(name));filters.addWidget(w)
        filters.addStretch()
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        def page(label):
            widget=QWidget();self.tabs.addTab(widget,label);return QVBoxLayout(widget)
        def grid(box,headers,weight=1):
            w=table(headers);box.addWidget(w,weight);return w
        pair=page(ui('Парные CHECK'))
        self.pair_note=QLabel();self.pair_note.setWordWrap(True);pair.addWidget(self.pair_note)
        self.pair_chart=Curves();pair.addWidget(self.pair_chart,1)
        self.pair_table=grid(pair,(ui('Поле / сводка'),*ARM_NAMES,ui('Взаимодействие')))
        self.effects=grid(pair,(ui('Эффект'),ui('Разность')),1)
        tr=page(ui('Перенос моделей'))
        transfer_axes=QHBoxLayout();tr.addLayout(transfer_axes)
        self.map_level=combo('transferAP',[(k,k) for k in ('AP50','AP75')])
        self.map_endpoint=combo('transferEndpoint',[(k,metric_labels()[METRICS.index(k)]) for k in
            ('P10_DENSITY','P10_DELTA','P10_MAE','P10_ABS_TOTAL')])
        transfer_axes.addWidget(self.map_level);transfer_axes.addWidget(self.map_endpoint);transfer_axes.addStretch()
        tr.addWidget(QLabel(ui('Строки — доноры, столбцы — получатели. Рамка обозначает собственную модель.')))
        self.map_ap=Curves();tr.addWidget(self.map_ap,2)
        self.map_err=Curves();tr.addWidget(self.map_err,2)
        self.transfer=grid(tr,(ui('Донор → получатель'),ui('Поля'),'AP50','AP75',ui('ΔN в P10'),
                               ui('Средняя |ΔN| в P10'),ui('Δ плотности P10, мм⁻³')))
        z=page(ui('Выбор окна Z'))
        self.window_field=combo('checkWindow',[]);z.addWidget(self.window_field)
        self.planes=Curves();z.addWidget(self.planes,1)
        self.starts=Curves();z.addWidget(self.starts,1)
        self.z_scores=grid(z,(ui('Канал'),'H(s*)','Δ center','Δ mean','Regret'))
        self.z_proportions=Curves();z.addWidget(self.z_proportions,1)
        self.z_summary=grid(z,(ui('Образец'),ui('Улучшение'),ui('Равенство'),ui('Ухудшение'),ui('Нет измерения')))
        self.z_note=QLabel();self.z_note.setWordWrap(True);z.addWidget(self.z_note)
        train=page(ui('Ход обучения'))
        row=QHBoxLayout();train.addLayout(row)
        self.mode=combo('checkTrainMode',[])
        self.training_metric=combo('checkTrainMetric',[(s,s) for s in ('AP50','AP75','loss','LR')])
        row.addWidget(self.mode);row.addWidget(self.training_metric)
        self.train_chart=Curves();train.addWidget(self.train_chart,1)
        self.training_note=QLabel();self.training_note.setWordWrap(True);train.addWidget(self.training_note)
        self.folds=grid(train,(ui('Эпоха'),ui('Фолд'),'AP50','AP75',ui('Обновления'),ui('Решение'),ui('Дата')))
        stitch=page(ui('Сшивка и диапазон Z'))
        self.check_stitch=grid(stitch,(ui('Поле'),ui('Замороженный метод'),'AP50 · CHECK','N GT','N pred',ui('Привязка весов')))
        self.stitch_note=QLabel();self.stitch_note.setWordWrap(True);stitch.addWidget(self.stitch_note)
        self.methods=grid(stitch,(ui('Метод'),ui('Кандидат'),'AP50 T1','AP50 T2','AP75 T1','AP75 T2',
                                   ui('Среднее AP50'),ui('Допуск TRAIN')))
        self.extent_table=grid(stitch,(ui('Поле'),'Z','AP50 · 9','AP50 · Z','N P10 · 9','N P10 · Z',
                                      ui('N вне окна'),ui('Объём масок вне окна, мкм³'),ui('Условия')))
        self.link_view=combo('checkLinkView',[('ids',ui('Переходы ID')),('fields',ui('Разделения и слияния по полям'))])
        stitch.addWidget(self.link_view)
        self.transitions=grid(stitch,(ui('Поле'),'ID → ID','IoU',ui('Геометрия'),ui('Профиль'),ui('Условия')))
        src=page(ui('Охват и источники'))
        self.cover=grid(src,(ui('Образец'),ui('Поля CHECK'),ui('Расчёты / план'),ui('Парные ячейки'),ui('Перенос с BASE')))
        self.source=grid(src,(ui('Поле'),ui('Вход'),ui('Модель'),'AP50 XY','AP50 3D','N GT','N pred','ΔN P10',ui('Состояние')),2)
        self.details=QPlainTextEdit(readOnly=True);src.addWidget(self.details,1)
        self.history.currentIndexChanged.connect(self.reopen)
        for w in (self.animal,self.target,self.space,self.metric_choice,self.mode,self.training_metric,self.window_field,self.map_level,self.map_endpoint,self.link_view):
            w.currentIndexChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)
        self.source.currentCellChanged.connect(self.show_source)
        self.revisions(self.owner.state.get(A.HEADS,{}).get(ref['id']))
        if self.history.currentData():
            QTimer.singleShot(0,self.reopen)

    def revisions(self,selected):
        rows=self.owner.state.get(A.SLOT,{})
        set_items(self.history,[(k,k[:16]) for k,r in rows.items() if r['geometry']==self.ref['id']])
        self.history.blockSignals(True)
        self.history.setCurrentIndex(self.history.findData(selected));self.history.blockSignals(False)

    def choose(self):
        if self.worker or not self.writable:return
        name=QFileDialog.getExistingDirectory(self,ui('Каталог технических результатов CHECK'))
        if not name:return
        rev=self.owner.revisions()
        def load(stop,progress):
            ref,v=A.register(self.root,self.ref,rev,name,boundary=stop,progress=progress)
            return ref,v,A.read_tables(self.root,v)
        self.work(load,True)

    def reopen(self,*_):
        k=self.history.currentData()
        if self.worker or not k:return
        ref=self.owner.state[A.SLOT][k]
        def load(stop,progress):
            v=A.open_result(self.root,ref)
            stop()
            return ref,v,A.read_tables(self.root,v)
        self.work(load,False)

    def work(self,fn,publish):
        self.history.setEnabled(False);self.import_button.setEnabled(False);self.stop.setEnabled(True)
        self.note.setText(ui('Проверяются файлы результата…'))
        task=self.worker=Work(fn,self)
        payload={}
        task.result.connect(lambda v:payload.update(value=v),Qt.QueuedConnection)
        task.failed.connect(lambda e:payload.update(error=e),Qt.QueuedConnection)
        task.progress.connect(lambda n,total,s:self.note.setText(ui('Проверено {0}/{1} · {2}',n,total,s)),Qt.QueuedConnection)
        def finish():
            self.worker=None;self.stop.setEnabled(False);self.history.setEnabled(True);self.import_button.setEnabled(self.writable)
            try:
                if 'error' in payload:
                    if self.release:self.revisions(self.release['id'])
                    self.note.setText(diagnostic(payload['error']));return
                ref,self.release,self.data=payload['value']
                if publish:
                    self.owner.state.setdefault(A.SLOT,{})[ref['id']]=ref
                    self.owner.state.setdefault(A.HEADS,{})[self.ref['id']]=ref['id']
                    self.owner.refresh()
                self.revisions(ref['id'])
                animals=list(dict.fromkeys(c['animal'] for c in self.data['cases'].values()))
                weeks={s['animal']:int(s['week']) for s in self.data['training']['summaries'] if s.get('week')}
                set_items(self.animal,[(a,a) for a in sorted(animals,key=lambda a:(weeks.get(a,999),a))])
                c=self.release['counts']
                self.note.setText(ui('CHECK {0}/{1} · полей {2} · парных ячеек {3} · перенос с BASE {4}. GT размечена с помощью модели.',
                                     c['completed'],c['planned'],c['cases'],c['paired_cells'],c['transfer_cells']))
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
        if not self.data or self.worker:return
        a,t,space,metric=(w.currentData() for w in (self.animal,self.target,self.space,self.metric_choice))
        tab=self.tabs.currentIndex()
        self.space.setEnabled(tab in (0,1));self.metric_choice.setEnabled(tab==0)
        pages=(self.paired,self.maps,self.z_window,self.train,self.stitch,self.sources)
        pages[tab](a,t,space,metric)

    def paired(self,a,t,space,metric):
        group=next(r for r in self.data['factorial'] if (r['animal'],r['target'])==(a,t))
        fields=[f for f in self.data['paired_fields'] if (f['animal'],f['target'])==(a,t)]
        key=metric if metric.startswith('P10_') else space+'_'+metric
        def values(r):
            return [s['metrics'].get(key) for s in r['arms']]
        if metric.startswith('P10'):
            self.pair_note.setText(ui('P10 · полностью наблюдаемые маски в общей рамке девяти слоёв. ΔN = прогноз − GT.'))
        elif metric.startswith('AP'):
            ap=metric.split('_')[0];met=space+'_'+ap
            support=' / '.join(str(arm['counts'].get(met,{}).get('defined_fields',0)) for arm in group['arms'])
            self.pair_note.setText(ui('Полей с определённым AP по четырём вариантам: {0}. Micro суммирует TP/FP/FN, macro усредняет полевые AP.',support))
        elif space=='XY':
            self.pair_note.setText(ui('XY считает экземпляры на слоях. Объёмная плотность CORE определена для 3D.'))
        else:
            self.pair_note.setText(ui('Сопоставлены объёмные ID в девяти слоях CORE.'))
        rows=[(f['case'],*map(number,values(f)),number(f['effects'].get(key,{}).get('INTERACTION'))) for f in fields]
        eff=group['effects'].get(key,{})
        rows.append((ui('По полям {0}/{1}',group['fields'],group['expected']),*map(number,values(group)),number(eff.get('INTERACTION'))))
        fill(self.pair_table,rows)
        fill(self.effects,[(name,number(eff.get(k))) for k,name in zip(M.EFFECTS,('W − RAW | BASE','W − RAW | LOCAL',
            'LOCAL − BASE | RAW','LOCAL − BASE | W','(LOCAL − BASE) W − (LOCAL − BASE) RAW'))])
        self.pair_chart.show_series([f['case'] for f in fields],
            [(n,[values(f)[i] for f in fields]) for i,n in enumerate(ARM_NAMES)],metric+' · '+space)

    def maps(self,a,t,space,_metric):
        animals=[self.animal.itemData(i) for i in range(self.animal.count())]
        pool={(r['donor'],r['recipient']):r for r in self.data['transfer'] if r['target']==t}
        for chart,k,title in ((self.map_ap,self.map_level.currentData(),ui('Донор × получатель · {0} micro',self.map_level.currentText())),
                              (self.map_err,self.map_endpoint.currentData(),ui('Донор × получатель · {0}',self.map_endpoint.currentText()))):
            chart.show_series(animals,[(d,[M.value(pool[d,b],k,space) if pool[d,b]['complete'] else None for b in animals]) for d in animals],title,heat=True,
                              diagonal=True,signed=k in ('P10_DENSITY','P10_DELTA'))
        lines=[]
        for d in ('BASE',*animals):
            r=pool[d,a]
            lines.append((d+' → '+a,str(r['fields'])+'/'+str(r['expected']),*(number(M.value(r,k,space)) for k in
                         ('AP50','AP75','P10_DELTA','P10_MAE','P10_DENSITY'))))
        fill(self.transfer,lines)

    def z_window(self,a,t,*_):
        all_rows=self.data['windows'];rows=[r for r in all_rows if r['animal']==a]
        items=[(r['scene'],r['scene']) for r in rows]
        if self.window_field.count()!=len(rows) or self.window_field.itemData(0)!=(items[0][0] if items else None):set_items(self.window_field,items)
        r=next((r for r in rows if r['scene']==self.window_field.currentData()),{})
        ch=r.get('channels',{})
        self.planes.show_series(r.get('z',[]),[(n,r['planes'][k]) for k,n in zip(TARGETS,CHANNELS) if k in ch],'P(z)')
        self.starts.show_series(r.get('starts',[]),[(n.split()[0],ch[k]['h']) for k,n in zip(TARGETS,CHANNELS) if k in ch],'H(s)',heat=True)
        fill(self.z_scores,[(n,*(number(ch.get(k,{}).get(v)) for v in ('selected','delta_center','delta_mean','regret')))
                           for k,n in zip(TARGETS,CHANNELS)])
        counts={}
        for z in all_rows:
            delta=z['channels'].get(t,{}).get('delta_center')
            bucket='unknown' if delta is None else 'tie' if abs(delta)<=1e-12 else 'gain' if delta>0 else 'loss'
            counts.setdefault(z['animal'],Counter())[bucket]+=1
        labels=list(counts)
        self.z_proportions.show_series(labels,[(name,[100*counts[b][k]/sum(counts[b].values()) for b in labels])
            for k,name in (('gain','Δ > 0'),('tie','Δ = 0'),('loss','Δ < 0'))],ui('От центрального окна · % всех полей'))
        fill(self.z_summary,[(b,*(str(c[k]) for k in ('gain','tie','loss','unknown'))) for b,c in counts.items()])
        self.z_note.setText(ui('Исходный Z · выбран {0} · центральный {1} · по правилу P03 {2} · {3}',
                               r.get('selected','—'),r.get('central','—'),r.get('recommended','—'),r.get('state','—')))

    def train(self,a,t,*_):
        history=self.data['training'];runs=[s for s in history['summaries'] if (s['animal'],s['target'])==(a,t)]
        set_items(self.mode,[(s['mode'],s['mode']) for s in runs])
        m=self.mode.currentData();s=next((s for s in runs if s['mode']==m),{})
        events=[e for e in history['events'] if (e['animal'],e['target'],e['mode'])==(a,t,m)]
        k=self.training_metric.currentData()
        if k in ('AP50','AP75'):
            blocks=events;key=k
        else:
            blocks=[e for e in history['loss'] if (e['animal'],e['target'],e['mode'])==(a,t,m)]
            key='loss_mean' if k=='loss' else 'lr_last'
        epochs=sorted({int(e['epoch']) for e in blocks})
        series=[]
        for fold in sorted({e['fold'] for e in blocks}):
            by={int(e['epoch']):v for e,v in zip(blocks,summary_series(blocks,key)) if e['fold']==fold}
            series.append((fold,[by.get(epoch) for epoch in epochs]))
        self.train_chart.show_series(epochs,series,k)
        baseline=s.get('baseline_folds',{})
        raw=[('0',scene[:12],number(e['AP50']),number(e['AP75']),'0','BASE',s.get('recorded_date') or '—') for scene,e in baseline.items()]
        fill(self.folds,raw+[(e['epoch'],e['fold'],e['AP50'][:7],e['AP75'][:7],e['updates'],e['action'],e.get('recorded_date') or '—') for e in events])
        self.training_note.setText(ui('Выпущенные веса: {0} · последняя эпоха поиска: {1} · выбрано эпох: {2} · {3} · {4}',
            '✓' if s.get('released') else '—',s.get('observed_search_last_epoch') or '—',s.get('selected_epochs') or '—',
            s.get('stop_reason') or '—',s.get('baseline_state','—')))

    def stitch(self,a,t,*_):
        doc=self.data['stitching'];c=next((r for r in doc['choices'] if (r['animal'],r['target'])==(a,t)),{})
        self.stitch_note.setText(ui('Заморожено по двум TRAIN · {0}. Оценка точности ограничена девятью размеченными слоями.',c.get('method','—')))
        self.stitch_note.setToolTip(json.dumps(dict(parameters=c.get('parameters'),decision=c.get('decision')),ensure_ascii=False,indent=2))
        rows=[]
        for part in c.get('candidates',[]):
            for r in part['results']:
                sc=r['scores'] or []
                vals=[number(sc[i].get(k)) if i<len(sc) and sc[i] else '—' for k in ('AP50','AP75') for i in range(2)]
                rows.append((part['method'],str(r['candidate']),*vals,number(r.get('mean_AP50')),
                             '✓' if r.get('admitted') else '—'))
        fill(self.methods,rows)
        fill(self.check_stitch,[(r['case'],r['method'],number(r['AP50']),str(r['N_GT']),str(r['N_pred']),ui('Хеш весов отсутствует') if not r['weights_sha256'] else r['weights_sha256'][:16])
                               for r in doc['checks'] if (r['animal'],r['target'])==(a,t)])
        ex=[r for r in self.data['extents'] if (r['animal'],r['target'])==(a,t)]
        fill(self.extent_table,[(r['case'],str(len(r['z'])),number(r['AP9']),number(r['APextended']),
             str(r['n9']),str(r['nextended']),str(r['observed']['N_outside_exclusive']),
             number(r['observed']['mask_volume_outside_um3']),ui('Полный стек') if r['z']==r['acquired'] else ui('Только доступный контекст')) for r in ex])
        if self.link_view.currentData()=='fields':
            self.transitions.setHorizontalHeaderLabels((ui('Поле'),ui('ID до → после'),ui('Разделения'),ui('Слияния'),
                                                       ui('ID без изменения'),ui('Условия')))
            rows=[(r['case'],r['n_all_masks_before']+' → '+r['n_all_masks_after'],r['n_split_overlaps'],
                   r['n_merge_overlaps'],r['identical_one_to_one'],r['basis']) for r in doc['transition_fields']
                   if (r['animal'],r['target'])==(a,t)]
        else:
            self.transitions.setHorizontalHeaderLabels((ui('Поле'),'ID → ID','IoU',ui('Геометрия'),ui('Профиль'),ui('Условия')))
            rows=[(r['case'],r['ID_before']+' → '+r['ID_after'],r['IoU'][:6],r['geometry'],r['transition'],r['basis'])
                  for r in doc['transitions'] if (r['animal'],r['target'])==(a,t)]
        fill(self.transitions,rows)
        self.link_view.setToolTip(ui('Сопоставление ID выполнено на одном XY-входе и одних весах.'))
        if not rows:
            self.stitch_note.setText(ui('Метод {0} закреплён. Для этого канала отсутствует сохранённое сопоставление ID.',c.get('method','—')))

    def sources(self,a,t,space,metric):
        d=self.data;counts=[]
        for i in range(self.animal.count()):
            b=self.animal.itemData(i)
            cells=[r for r in d['cells'] if r['animal']==b and r['target']==t]
            paired=next(r for r in d['factorial'] if r['animal']==b and r['target']==t)
            transfers=[r for r in d['transfer'] if r['recipient']==b and r['target']==t]
            counts.append((b,str(paired['expected']),str(sum(r['state']=='COMPLETE' for r in cells))+'/'+str(len(cells)),
                           str(4*paired['fields']),str(sum(r['fields'] for r in transfers))))
        fill(self.cover,counts)
        self.source_rows=[r for r in d['cells'] if (r['animal'],r['target'])==(a,t)]
        old=self.source.currentRow()
        values=[]
        for r in self.source_rows:
            p=r.get('p10',{})
            values.append((r['case'],r['input'],r['model'],*(number(r.get('spaces',{}).get(s,{}).get('AP50',{}).get('AP')) for s in M.SPACES),
                          *(number(p.get(k)) for k in ('gt','pred','delta')),r['state']))
        self.source.blockSignals(True);fill(self.source,values);self.source.selectRow(max(0,min(old,len(values)-1)))
        self.source.blockSignals(False);self.show_source(self.source.currentRow())

    def show_source(self,index,*_):
        if index<0 or index>=len(getattr(self,'source_rows',[])):return
        r=self.source_rows[index];case=self.data['cases'][r['case']]
        info=dict(role='CHECK',source_z=case['source_z'],core_z=case['core_z'],GT_authority=case['authority'],
                  GT_history=self.release['reference'],CHECK_used_for_selection=False,**r)
        info['training_exposure']=next((e for e in self.data['exposure'] if e['model']==r['model'] and e.get('target',r['target'])==r['target']),None)
        self.details.setPlainText(json.dumps(info,ensure_ascii=False,indent=2))
