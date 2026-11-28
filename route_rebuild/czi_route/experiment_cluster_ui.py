"""Common cluster summaries, frozen reference and original-object drill-down."""

from .ui_text import ui, join_text, diagnostic
import json
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, Slot, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QWidget

from .adaptive_ui import Task
from .analysis_contracts import TARGETS, require
from .experiment_comparison_ui import button, populate, table
from .experiment_fluorometry_view import Plot
from . import experiment_cluster_model as M, experiment_clusters as C

MARKERS=dict(zip(TARGETS,('TH · AF488','NeuN · AF647','DAPI')))
MODE_LABELS={M.MORPH:ui('Морфология'),M.JOINT:ui('Морфология + флуоресценция')}
COMPONENT_COLORS=('#34629b','#b55221','#087e71','#823180','#8c6e0b','#4b5059')
ENVIRONMENTS={'REAL':ui('Реальные'),'SYNTHETIC':ui('Синтетические')}
STATUS={
    'WAIT_FROZEN_CLUSTER_REFERENCE':ui('Ожидается общий эталон'),
    'WAIT_APPLY_FROZEN_REFERENCE':ui('Ожидается назначение по эталону'),
    'WAIT_CONFIRMED_QC':ui('Ожидается подтверждённый состав полей'),
    'WAIT_ANALYSIS':ui('Ожидается сводка проекта'),
    'WAIT_COMMON_FLUORESCENCE':ui('Ожидается общая шкала флуоресценции'),
    'WAIT_COMMON_P10':ui('Ожидается общий P10'),
    'WAIT_COMMON_P10_ON_FIELD':ui('P10 поля недоступен'),
    'WAIT_COMMON_P10_ON_EXACT_SNAPSHOT':ui('Сводка требует измерения с общим P10'),
    'WAIT_COMPARABLE_CLUSTER_COVERAGE':ui('Ожидаются полные вклады животных по одному эталону'),
    'WAIT_COMMON_MASK_OPERATOR':ui('Ожидается общий подтверждённый оператор масок'),
    'WAIT_SUPPORT':ui('Физический знаменатель недоступен'),
    'WAIT_FEATURES':ui('Признаки объектов недоступны'),
    'PARTIAL_FEATURES':ui('Признаки измерены частично'),
    'INSUFFICIENT_SUPPORT':ui('Недостаточная опора для эталона'),
    'NEED_50_COMPLETE_OBJECTS_AND_3_FIELDS':ui('Нужно минимум 50 полных объектов на трёх полях'),
    'NEED_ADMITTED_JOINT_TRAIN_OBJECTS_AND_FIELDS':ui('Нужны полные TRAIN/калибровочные объекты с общей шкалой M06b'),
    'ZERO_REFERENCE_SCALE':ui('Нет изменчивости, пригодной для PCA/GMM'),
    'ASSIGNED':ui('Назначено'),
    'PARTIAL':ui('Частичный охват'),
    'VALID_EMPTY':ui('Пригодная выборка пуста'),
    'VALID_ZERO_ASSIGNMENTS':ui('Ноль назначений'),
    'OUTSIDE_TRAIN_RANGE':ui('Вне диапазона TRAIN'),
    'POSTERIOR_BELOW_FROZEN_THRESHOLD':ui('Ниже порога уверенности'),
    'CENSORED':ui('Неполный объект'),
    'OUTSIDE_P10':ui('Вне P10'),
    'MISSING_FROZEN_FEATURE':ui('Недостающий признак'),
    'WAIT_FIELD_NATIVE_ACQUISITION_PASSPORT':ui('Нет паспорта исходного RAW'),
    'NATIVE_OBJECT_ADDRESS_MISMATCH':ui('RAW относится к другой сцене или каналу'),
    'WAIT_COMPLETE_NATIVE_OBJECT_SIGNAL':ui('Неполная опора native RAW'),
    'NATIVE_OBJECT_CLIPPED_OR_UNKNOWN':ui('Клиппинг присутствует или неизвестен'),
    'NATIVE_OBJECT_SATURATION_UNKNOWN_OR_PRESENT':ui('Насыщение присутствует или неизвестно'),
    'FLUORO_DEPTH_MISMATCH':ui('Глубина вне условий калибровки'),
}


def status(code):
    return STATUS.get(code,code) if code else '—'


def number(x):
    return (f'{x:,.1f}'.replace(',','\N{NARROW NO-BREAK SPACE}').removesuffix('.0') if abs(x)>=10000
            else f'{x:.6g}') if type(x) is float else x


def show_json(parent,title,value):
    view=QDialog(parent)
    view.setWindowTitle(title)
    view.resize(930,730)
    layout=QVBoxLayout(view)
    text=QPlainTextEdit(view)
    text.setObjectName('frozenDetails')
    text.setReadOnly(True)
    text.setPlainText(json.dumps(value,ensure_ascii=False,indent=2))
    layout.addWidget(text)
    view.exec()


class ClusterTaskDialog(QDialog):
    """Bounded reader/worker with one task and explicit cancellation."""
    def __init__(self,root,parent):
        super().__init__(parent)
        self.root=Path(root)
        self.task=None
        self.cancel=None

    def run(self,action,finish,progress):
        if self.task is not None:
            return
        self.cancel=Event()
        task=self.task=Task(lambda:action(self.cancel),self)
        self.content.setEnabled(False)
        self.stop.setEnabled(True)
        self.message.setText(progress)
        self.finish_operation=finish
        task.done.connect(self.accept_result)
        task.failed.connect(self.display_error)
        task.finished.connect(self.task_finished)
        task.start()

    @Slot(object)
    def accept_result(self,value):
        if self.cancel.is_set():
            self.message.setText(ui('Операция остановлена.'))
            return
        try:
            self.finish_operation(value)
        except Exception as error:
            self.display_error(error)

    @Slot(object)
    def display_error(self,error):
        self.message.setText(diagnostic(error))
        self.message.setToolTip(getattr(error,'code',type(error).__name__))

    @Slot()
    def task_finished(self):
        self.task.fn=None
        self.task.deleteLater()
        self.task=self.cancel=None
        self.finish_operation=None
        self.content.setEnabled(True)
        self.stop.setEnabled(False)
        self.after_task()

    def after_task(self):
        pass

    def stop_now(self):
        if self.cancel:
            self.cancel.set()
            self.stop.setEnabled(False)

    def reject(self):
        if self.task:
            self.stop_now()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.task:
            self.stop_now()
            event.ignore()
        else:
            super().closeEvent(event)


class FitDialog(QDialog):
    def __init__(self,root,manager,state,scope,parent):
        super().__init__(parent)
        self.setWindowTitle(ui('Закрепить состав TRAIN для кластеров'))
        self.resize(740,500)
        env,target,mode=scope.split('/')
        layout=QVBoxLayout(self)
        layout.addWidget(QLabel(ui('{0} · {1} · {2}', (MARKERS[target]), (MODE_LABELS[mode]), (env))))
        self.sources=QListWidget()
        self.sources.setObjectName('clusterFitSources')
        for row in C.E.M.latest_sources(manager):
            pid=C.E.M.canonical(manager,row['project_id'])
            if row['target']==target and row['environment']==env and row['role']=='TRAIN' and not manager['projects'][pid]['archived']:
                name=manager['projects'][pid]['title']
                ok=row.get('provenance',{}).get('volume_IDs_confirmed') is True
                item=QListWidgetItem(ui('{0} · {1} · ', (name), (row['scene_id'][:22]))+(ui('Объёмные ID') if ok else ui('Ожидаются объёмные ID')))
                item.setData(Qt.UserRole,row['id'])
                item.setFlags(item.flags()|Qt.ItemIsUserCheckable)
                if not ok:
                    item.setFlags(item.flags()&~Qt.ItemIsEnabled)
                item.setCheckState(Qt.Checked if ok else Qt.Unchecked)
                self.sources.addItem(item)
        layout.addWidget(self.sources,1)
        form=QFormLayout()
        self.scale=QComboBox()
        self.scale.setObjectName('clusterScale')
        self.scale.addItem(ui('Выберите общую шкалу M06b'),None)
        if mode==M.JOINT:
            from .experiment_fluorometry_protocol import DIRECT
            from .experiment_fluorometry_registry import SLOT
            for ref in state.get(SLOT,{}).values():
                if ref['schema']==DIRECT and ref['environment']==env and ref['target']==target:
                    self.scale.addItem(ref['id'][:16],ref['id'])
            form.addRow(ui('Корень шкалы'),self.scale)
        self.directories=[]
        self.selection=QLabel(ui('Выбрано 0'))
        row=QHBoxLayout()
        row.addWidget(self.selection,1)
        button(ui('Добавить snapshot.json…'),self.browse,row,'clusterTrainingSnapshots')
        form.addRow(ui('Сводки TRAIN / калибровки'),row)
        layout.addLayout(form)
        self.note=QLabel(ui('Пороги и определение признаков закрепляются до подбора.'))
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row=QHBoxLayout()
        layout.addLayout(row)
        button(ui('Закрепить и подобрать'),self.confirm,row,'clusterFitConfirm')
        button(ui('Отмена'),self.reject,row)
        self.mode=mode

    def browse(self):
        names,_=QFileDialog.getOpenFileNames(self,ui('Закреплённые snapshot.json TRAIN / калибровки'),
                                            '', ui('Снимки (snapshot.json)'))
        self.directories=list(dict.fromkeys([*self.directories,*names]))
        self.selection.setText(ui('Выбрано {0}', (len(self.directories))))

    def confirm(self):
        self.selected=[self.sources.item(i).data(Qt.UserRole) for i in range(self.sources.count())
                       if self.sources.item(i).checkState()==Qt.Checked]
        if (not self.selected and not self.directories) or (self.mode==M.JOINT and not self.scale.currentData()):
            self.note.setText(ui('Выберите подтверждённые TRAIN или калибровочный снимок и совместимую шкалу для совместного режима.'))
            return
        self.accept()


class CommonClustersDialog(ClusterTaskDialog):
    def __init__(self,root,parent=None,*,project_id=None):
        super().__init__(root,parent)
        self.project_id=project_id
        self.setWindowTitle(ui('COMPASS · Сводка · Морфология и кластеры'))
        self.resize(1320,870)
        outer=QVBoxLayout(self)
        self.content=QWidget()
        layout=QVBoxLayout(self.content)
        outer.addWidget(self.content,1)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        self.env=QComboBox()
        self.env.setObjectName('clusterEnvironment')
        self.env.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.target=QComboBox()
        self.target.setObjectName('clusterChannel')
        for name,t in zip(MARKERS.values(),TARGETS):
            self.target.addItem(name,t)
        self.mode=QComboBox()
        self.mode.setObjectName('clusterMode')
        for m in M.MODES:
            self.mode.addItem(MODE_LABELS[m],m)
        for w in (self.env,self.target,self.mode):
            bar.addWidget(w)
            w.currentIndexChanged.connect(self.load)
        bar.addStretch()
        self.fit_button=button(ui('Закрепить эталон…'),self.fit_reference,bar,'clusterFit')
        self.run_button=button(ui('Назначить по эталону'),self.apply_reference,bar,'clusterApply')
        self.open_button=button(ui('Точный эталон PCA/GMM…'),self.open_reference,bar,'clusterInspectReference')
        button(ui('Обновить'),self.load,bar,'clusterRefresh')
        self.reference_info=QLabel()
        self.reference_info.setObjectName('clusterReferenceNote')
        self.reference_info.setWordWrap(True)
        layout.addWidget(self.reference_info)
        self.animals=table((ui('Животное'),ui('Полей с P10'),ui('Допущено'),ui('С признаками'),ui('Назначено'),ui('Охват, %'),ui('Объём P10, мкм³'),ui('Статус')))
        self.animals.setObjectName('clusterAnimals')
        self.animals.setMaximumHeight(162)
        layout.addWidget(self.animals)
        self.animals.currentCellChanged.connect(self.show_animal)
        self.plot=Plot()
        self.plot.setMinimumHeight(145)
        layout.addWidget(self.plot,1)
        self.detail=QLabel()
        self.detail.setObjectName('clusterDetail')
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        pair=QSplitter(Qt.Horizontal)
        layout.addWidget(pair,2)
        left=QSplitter(Qt.Vertical)
        pair.addWidget(left)
        self.counts=table((ui('Компонента'),'N',ui('Nₖ / N назнач.'),ui('Плотность, мм⁻³')))
        self.counts.setObjectName('clusterComponents')
        left.addWidget(self.counts)
        self.fields=table((ui('Исходное поле'),ui('Объектов'),ui('Полных'),'P10',ui('С признаками'),ui('V, мкм³'),ui('Статус')))
        self.fields.setObjectName('clusterFields')
        self.fields.currentCellChanged.connect(self.show_field)
        left.addWidget(self.fields)
        self.objects=table((ui('Исходный ID'),ui('Компонента'),ui('Уверенность'),ui('Причина')))
        self.objects.setObjectName('clusterObjects')
        self.objects.cellDoubleClicked.connect(self.open_object)
        pair.addWidget(self.objects)
        row=QHBoxLayout()
        outer.addLayout(row)
        self.message=QLabel()
        self.message.setObjectName('clusterStatus')
        self.message.setWordWrap(True)
        row.addWidget(self.message,1)
        self.stop=button(ui('Остановить'),self.stop_now,row)
        self.stop.setEnabled(False)
        self.manager=self.state=self.reference=None
        self.initial_load=True
        self.visible_rows=[]
        self.object_rows=[]
        self.run(lambda _:C.context(self.root)[:2],self.initialize,ui('Читаю реестр эксперимента…'))

    def initialize(self,data):
        self.manager,self.state=data
        self.env.blockSignals(True)
        self.env.clear()
        environments=sorted({p['environment'] for p in self.manager['projects'].values()})
        for env in environments:
            self.env.addItem(ENVIRONMENTS[env],env)
        if self.project_id in self.manager['projects']:
            env=self.manager['projects'][self.project_id]['environment']
            self.env.setCurrentIndex(self.env.findData(env))
        self.env.blockSignals(False)

    def scope(self):
        return join_text('/', ((self.env.currentData() or 'REAL',self.target.currentData(),self.mode.currentData())))

    def summary(self,manager,state,scope):
        return manager,state,*C.rows_for_comparison(self.root,manager,state,scope)

    def load(self,*args):
        scope=self.scope()
        self.run(lambda _:self.summary(*C.context(self.root)[:2],scope),self.render,ui('Читаю вклады и эталон…'))

    def render(self,data):
        self.manager,self.state,self.reference,rows,why=data
        self.visible_rows=rows
        ref=self.reference
        self.reference_info.setText(
            ui('Эталон {0} · PCA {1} · компонент {2} · {3} исходных объектов TRAIN/калибровки', (ref['id'][:16]), (ref['model']['dimension']), (ref['model']['components']), (ref['objects'])) if ref else
            ui('Для этого канала и семейства нужен общий эталон.'))
        model=[]
        points=[]
        for i,r in enumerate(rows):
            app=r['application']
            if app:
                s=app['summary']
                model.append((r['label'],f'{s["fields_supported"]} / {s["expected_fields"]}',s['N_eligible'],
                              s['N_features'],s['N_assigned'],
                              number(100*s['coverage']) if s['coverage'] is not None else None,
                              number(s['volume_um3']),status(s['state'])))
                for c in s['counts']:
                    if c['share'] is not None:
                        k=c['component']
                        points.append((i+1+.10*(k-(app['k']-1)/2),100*c['share'],COMPONENT_COLORS[k]))
            else:
                model.append((r['label'],None,None,None,None,None,None,status(r['reason'])))
        populate(self.animals,model)
        self.plot.show_data(points,(ui('Описательно · ') if why and points else '')+
                            ui('Доли среди назначенных, % · цвета компонент в таблице'),
                            category_labels=[r['label'] for r in rows],ordinate=(0,100))
        if rows:
            position=next((i for i,r in enumerate(rows) if r['project_id']==self.project_id),0)
            self.animals.selectRow(position)
        self.show_animal()
        self.message.setText(status(why) if why else ui('У животных один эталон, оператор и физическое определение.'))
        self.after_task()

    def after_task(self):
        if self.initial_load and self.manager is not None and self.task is None:
            self.initial_load=False
            QTimer.singleShot(0,self.load)
        selected=0<=self.animals.currentRow()<len(self.visible_rows)
        writable=not (self.root/'PORTABLE.json').exists()
        self.fit_button.setEnabled(writable and self.manager is not None)
        self.run_button.setEnabled(writable and bool(self.reference) and selected)
        self.open_button.setEnabled(bool(self.reference))

    def show_animal(self,*args):
        i=self.animals.currentRow()
        row=self.visible_rows[i] if 0<=i<len(self.visible_rows) else None
        app=row['application'] if row else None
        self.application=app
        counts=app['summary']['counts'] if app else ()
        populate(self.counts,[(c['component'],c['count'],number(c['share']),number(c['density'])) for c in counts])
        for i,c in enumerate(counts):
            self.counts.item(i,0).setForeground(QColor(COMPONENT_COLORS[c['component']]))
        fields=app['fields'] if app else []
        populate(self.fields,[(f['scene_id'],f['objects'],f['complete'],f['N_P10'],f['numeric'],number(f['volume_um3']),
                               status(f['reason']) if f['reason'] else ui('Измерено')) for f in fields])
        loss=(app or {}).get('summary',{}).get('loss',{})
        self.detail.setText(join_text(' · ', (f'{status(k)} {n}' for k,n in sorted(loss.items(),key=lambda p:-p[1])[:6])))
        if fields:
            self.fields.selectRow(0)
        self.show_field()

    def show_field(self,*args):
        app=getattr(self,'application',None)
        i=self.fields.currentRow()
        scene=app['fields'][i]['scene_id'] if app and 0<=i<len(app['fields']) else None
        records=[r for r in app['objects'] if r['scene_id']==scene] if app and scene else []
        self.object_rows=records
        populate(self.objects,[(r['object_id'],r.get('component'),number(r.get('confidence')),
                                status(r['reason']) if r.get('reason') else ui('Назначено')) for r in records])

    def open_object(self,i,_):
        if 0<=i<len(self.object_rows) and self.application:
            r=self.object_rows[i]
            sid=r['scene_id']
            f=next(v for v in self.application['fields'] if v['scene_id']==sid)
            show_json(self,ui('Поле {0} · объект {1}', (sid), (r['object_id'])),
                     dict(поле=f['origin'],объект=r,эталон=self.application['reference_id']))

    def open_reference(self):
        if self.reference:
            show_json(self,ui('Точный общий эталон PCA/GMM'),self.reference)

    def fit_reference(self):
        if not self.manager or self.task:
            return
        scope=self.scope()
        env,target,mode=scope.split('/')
        dialog=FitDialog(self.root,self.manager,self.state,scope,self)
        if not dialog.exec():
            return
        ids,paths,scale=dialog.selected,dialog.directories,dialog.scale.currentData()
        def work(cancel):
            plan=C.prepare(self.root,target,mode,env,ids,archives=paths,scale_id=scale,cancel=cancel)
            value=C.fit(self.root,plan['id'],archives=paths,cancel=cancel)
            state=C.context(self.root)[1]
            if value['state']=='FITTED':
                for pid,refs in state['bindings'].items():
                    if refs and refs[-1]['environment']==env:
                        try:
                            C.reapply(self.root,pid,scope,cancel=cancel)
                        except (OSError,KeyError):
                            continue
                        except Exception as error:
                            if getattr(error,'code',None) not in ('WAIT_VALID_SNAPSHOT','PASSPORT_FILE','ANALYSIS_FILE'):
                                raise
            return self.summary(*C.context(self.root)[:2],scope),value
        def done(value):
            report,fit=value
            self.render(report)
            if fit['state']!='FITTED':
                self.message.setText(status(fit['reason'])+ui(' · пригодных объектов {0}', (fit['objects'])))
        self.run(work,done,ui('Закрепляю выборку и подбираю общий PCA/GMM…'))

    def apply_reference(self):
        i=self.animals.currentRow()
        if not self.reference or not 0<=i<len(self.visible_rows):
            return
        scope=self.scope()
        pid=self.visible_rows[i]['project_id']
        def work(cancel):
            C.reapply(self.root,pid,scope,force=True,cancel=cancel)
            return self.summary(*C.context(self.root)[:2],scope)
        self.run(work,self.render,ui('Назначаю компоненты по сохранённому эталону…'))
