"""Experiment common-Z: TRAIN-only preparation, owned jobs and offline review."""
from pathlib import Path
import sys

from PySide6.QtCore import Qt,QTimer,QSignalBlocker
from PySide6.QtWidgets import QVBoxLayout,QHBoxLayout,QHeaderView
from .qt_text import (QDialog,QWidget,QLabel,QComboBox,QCheckBox,QSpinBox,QLineEdit,
    QFormLayout,QTableWidget,QTableWidgetItem,QTabWidget,QFileDialog,QProgressBar,QInputDialog,text_value,display)
from .learning_gui_support import language_bar,bounded_header,label as route_label,reason
from .ui_text import ui,diagnostic,join_text
from .learning_ui import button,NAMES
from .adaptive_ui import Task
from .route_layout import fit_available
from .branding import style_action
from .core import TARGETS,atomic_json
from .remote_contracts import read_json,require
from . import experiment_manager as E,learning_observed as O,learning_z_jobs as J
from . import learning_z as Z


def _z_label(state):
    # FROZEN is the terminal selected set here, but an unstarted plan in L03.
    if state=='FROZEN':return ui('Общий комплект Z закреплён')
    if state=='Z_SELECTED':return ui('Метод выбран')
    return route_label(state)


def _winner(report):
    method=report['winner']
    if not method:return route_label('NO_ADMISSIBLE_METHOD')
    why=report['decision']['reason']
    explanation={'FIXED_METHOD_PRIORITY':ui('равные значения, порядок G0 → G1 → uSegment3D'),
                 'MAX_EQUAL_TRAIN_MEAN_AP50':ui('наибольшее среднее AP50 по животным')}.get(why,why)
    return ('uSegment3D' if method=='U0' else method)+' ('+explanation+')'


def table(headers):
    q=QTableWidget(0,len(headers));q.setHorizontalHeaderLabels(headers)
    q.setEditTriggers(QTableWidget.NoEditTriggers);q.setSelectionBehavior(QTableWidget.SelectRows)
    h=q.horizontalHeader();h.setSectionResizeMode(QHeaderView.ResizeToContents);h.setStretchLastSection(True)
    return q


def fill(q,rows,*,key=None):
    old=q.currentRow();q.setUpdatesEnabled(False)
    try:
        q.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,value in enumerate(row):
                x=QTableWidgetItem(text_value(value));x.setToolTip(text_value(value));q.setItem(i,j,x)
                if not j and key:x.setData(Qt.UserRole,key[i])
        if rows:q.selectRow(min(max(0,old),len(rows)-1))
    finally:q.setUpdatesEnabled(True)


def number(v):return '—' if v is None else format(v,'.5f') if isinstance(v,float) else str(v)


class CommonZDialog(QDialog):
    def __init__(self,experiment,parent=None,*,run_path=None):
        super().__init__(parent);self.root=Path(experiment).resolve()
        self.value=None;self.plan=None;self.generation=None;self.current=None;self.task=None;self.pending=None
        self.explicit_run=str(run_path) if run_path else None;self.updating=False;self.edit_serial=0
        self.setWindowTitle(ui('Общая Z-калибровка · TRAIN'));layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        note=QLabel(ui('Один BASE inference для каждого TRAIN → G0 / G1 / uSegment3D → общий комплект по каналам. CHECK не выбирает метод.'))
        note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();layout.addLayout(row);row.addWidget(QLabel(ui('Сохранённые калибровки')))
        self.saved=QComboBox();self.saved.setObjectName('commonZSaved');self.saved.setMinimumContentsLength(18);row.addWidget(self.saved,1)
        self.reload_button=button(ui('Обновить'),self.reload,row)
        self.open_button=button(ui('Открыть'),self.open_saved,row)
        self.archive_button=button(ui('Открыть архив выбора Z…'),self.open_archive,row)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        setup=QWidget();s=QVBoxLayout(setup);self.tabs.addTab(setup,ui('Входы и TRAIN'))
        form=QFormLayout();s.addLayout(form)
        self.environment=QComboBox();self.environment.addItem(ui('Реальные данные'),'REAL');self.environment.addItem(ui('Синтетические данные'),'SYNTHETIC');form.addRow(ui('Тип данных'),self.environment)
        self.scope=QComboBox();self.scope.addItem(ui('Все активные животные'),'ALL_ACTIVE');self.scope.addItem(ui('Выбранные проекты'),'SELECTED');form.addRow(ui('Область'),self.scope)
        self.extent=QComboBox();self.extent.setObjectName('commonZExtent');self.extent.addItem(ui('13 приобретённых XY → 9 CORE'),O.CONTEXT);self.extent.addItem(ui('Только CORE · отдельная редакция'),O.CORE);form.addRow(ui('Область применения XY'),self.extent)
        channels=QHBoxLayout();self.channels={}
        for t in TARGETS:
            b=QCheckBox(NAMES[t]);b.setChecked(True);self.channels[t]=b;channels.addWidget(b)
        form.addRow(ui('Каналы'),channels)
        self.python=QLineEdit();self.sidecar=QLineEdit(J.SIDECAR);self.base=QLineEdit();self.archive=QLineEdit()
        self.paths=(self.python,self.sidecar,self.base,self.archive)
        for title,edit in zip((ui('Python вычислительной среды'),ui('Python uSegment3D'),ui('Исходные cpsam_v2 веса'),ui('Архив совместимых BASE TRAIN')),self.paths):
            p=QHBoxLayout();p.addWidget(edit,1);button(ui('Выбрать…'),lambda checked=False,e=edit:self.pick(e),p);form.addRow(title,p)
        self.python.setPlaceholderText(ui('Автоматически по типу данных'));self.base.setPlaceholderText(ui('По умолчанию закреплённый файл BASE'))
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);form.addRow(ui('Общий лимит, мин'),self.minutes)
        self.projects=table([ui('Проект / n'),ui('Участвует'),ui('Биологический n')]);self.projects.setMaximumHeight(155);s.addWidget(self.projects)
        self.seats=table([ui('Проект / n'),ui('Стек'),ui('Канал'),ui('Состояние'),ui('Причина')]);self.seats.setObjectName('commonZTrain');s.addWidget(self.seats,1)
        self.preview_note=QLabel();self.preview_note.setWordWrap(True);s.addWidget(self.preview_note)
        controls=QHBoxLayout();s.addLayout(controls)
        self.preview_button=button(ui('Проверить TRAIN и все три метода'),self.preflight,controls);self.preview_button.setObjectName('commonZPreview')
        self.freeze_button=button(ui('Закрепить и запустить'),self.start,controls);self.freeze_button.setObjectName('commonZStart');style_action(self.freeze_button,primary=True)
        controls.addStretch(1)
        result=QWidget();r=QVBoxLayout(result);self.tabs.addTab(result,ui('Кандидаты и результат'))
        self.progress=QProgressBar();self.progress.setObjectName('commonZProgress');r.addWidget(self.progress)
        self.stage=QLabel();self.stage.setWordWrap(True);r.addWidget(self.stage)
        self.candidates=table([ui('Канал'),ui('Метод'),ui('Кандидат'),ui('Средний AP50 по n'),ui('Допуск'),ui('Причина')]);self.candidates.setObjectName('commonZCandidates');r.addWidget(self.candidates,2)
        self.field_detail=table([ui('TRAIN'), 'AP50','AP75','split','merge','count',ui('Причина')]);r.addWidget(self.field_detail,1)
        self.winners=QLabel();self.winners.setWordWrap(True);self.winners.setTextInteractionFlags(Qt.TextSelectableByMouse);r.addWidget(self.winners)
        tools=QHBoxLayout();r.addLayout(tools)
        self.pause_button=button(ui('Пауза'),lambda:self.control('PAUSE'),tools)
        self.resume_button=button(ui('Продолжить'),self.resume,tools)
        self.cancel_button=button(ui('Отмена запуска'),lambda:self.control('CANCEL'),tools)
        self.extension=QSpinBox();self.extension.setRange(1,10080);self.extension.setValue(120);tools.addWidget(self.extension)
        self.extend_button=button(ui('Продлить и продолжить, мин'),lambda:self.resume(self.extension.value()*60),tools)
        handoff=QHBoxLayout();r.addLayout(handoff);self.runs=QComboBox();self.runs.setMinimumContentsLength(18);handoff.addWidget(self.runs,1)
        self.attach_button=button(ui('Новая редакция CHECK с этим Z'),self.attach_check,handoff);self.attach_button.setObjectName('commonZAttach')
        self.transfer=QCheckBox(ui('Явный перенос на новые n'));handoff.addWidget(self.transfer)
        self.export_button=button(ui('Сохранить комплект для применения…'),self.export_authority,handoff)
        footer=QHBoxLayout();layout.addLayout(footer);self.status=QLabel();self.status.setWordWrap(True);footer.addWidget(self.status,1)
        self.close_button=button(ui('Закрыть'),self.reject,footer)
        self.timer=QTimer(self);self.timer.setInterval(400);self.timer.timeout.connect(self.poll)
        self.environment.currentIndexChanged.connect(self.change_members)
        self.scope.currentIndexChanged.connect(self.invalidate)
        self.extent.currentIndexChanged.connect(self.invalidate)
        self.projects.itemChanged.connect(self.invalidate)
        for b in self.channels.values():b.toggled.connect(self.invalidate)
        for e in self.paths:e.textChanged.connect(self.invalidate)
        self.minutes.valueChanged.connect(self.invalidate)
        self.candidates.currentCellChanged.connect(self.detail)
        self.runs.currentIndexChanged.connect(self.enabled)
        self._buttons=(self.reload_button,self.open_button,self.archive_button,self.preview_button,self.freeze_button,self.pause_button,self.resume_button,self.cancel_button,self.extend_button,self.attach_button,self.export_button)
        fit_available(self,1350,880);self.enabled();self.reload();self.timer.start()

    def work(self,fn,done,*,poll=False):
        if self.task is not None:
            if not poll and self.pending is None:
                self.pending=(fn,done)
                for b in self._buttons:b.setEnabled(False)
            return
        self.timer.stop();self.task=Task(fn,self);task=self.task;answers=[];errors=[]
        task.done.connect(answers.append);task.failed.connect(errors.append)
        if not poll:
            self.status.setText(ui('Проверка и чтение данных…'))
            self.tabs.setEnabled(False)
            for b in self._buttons:b.setEnabled(False)
        def complete():
            self.task=None;task.deleteLater();self.tabs.setEnabled(True)
            try:
                if errors:self.status.setText(diagnostic(errors[0]))
                elif answers:done(answers[0])
            except Exception as error:self.status.setText(diagnostic(error))
            self.enabled()
            if not self.current or self.current['state']['state'] not in J.TERMINAL:self.timer.start()
            pending=self.pending;self.pending=None
            if pending:self.work(*pending)
        task.finished.connect(complete);task.start()

    def reload(self,*_):
        def load():return E.read(self.root),J.list_generations(self.root)
        def done(result):
            self.value,gens=result;prior=self.saved.currentData()
            with QSignalBlocker(self.saved):
                self.saved.clear()
                for g in gens:self.saved.addItem(_z_label(g['state'])+' · '+join_text(', ',(NAMES.get(t,t) for t in g['targets']))+' · '+g['id'][:12],g['id'])
                i=self.saved.findData(prior)
                if i>=0:self.saved.setCurrentIndex(i)
            with QSignalBlocker(self.runs):
                self.runs.clear()
                for row in sorted(self.value['runs'].values(),key=lambda x:x['run_id']):
                    if row.get('route')=='XY' and (Path(row['path'])/'plan.json').is_file():self.runs.addItem(row['run_id'],row['path'])
                if self.explicit_run:
                    i=self.runs.findData(self.explicit_run)
                    if i>=0:self.runs.setCurrentIndex(i)
            envs={p['environment'] for p in self.value['projects'].values() if not p['archived']}
            if len(envs)==1:
                with QSignalBlocker(self.environment):self.environment.setCurrentIndex(self.environment.findData(next(iter(envs))))
            self.change_members();self.status.setText(ui('Выберите состав TRAIN и проверьте входы.'))
        self.work(load,done)

    def change_members(self,*_):
        if self.value is None:return
        self.updating=True
        try:
            pids=sorted(Z.active_projects(self.value,self.environment.currentData()),key=lambda pid:self.value['projects'][pid]['biological_unit_id'])
            self.projects.setRowCount(len(pids))
            for i,pid in enumerate(pids):
                p=self.value['projects'][pid]
                a=QTableWidgetItem(str(p.get('title') or pid));a.setData(Qt.UserRole,pid);self.projects.setItem(i,0,a)
                a=QTableWidgetItem();a.setFlags(Qt.ItemIsEnabled|Qt.ItemIsUserCheckable|Qt.ItemIsSelectable);a.setCheckState(Qt.Checked);self.projects.setItem(i,1,a)
                self.projects.setItem(i,2,QTableWidgetItem(p['biological_unit_id']))
        finally:self.updating=False
        self.invalidate()

    def members(self):return [self.projects.item(i,0).data(Qt.UserRole) for i in range(self.projects.rowCount()) if self.projects.item(i,1).checkState()==Qt.Checked]
    def targets(self):return [t for t,b in self.channels.items() if b.isChecked()]
    def invalidate(self,*_):
        if self.updating:return
        self.edit_serial+=1;self.plan=None;self.freeze_button.setEnabled(False)
        self.preview_note.setText(ui('Проверьте текущий состав и среды.'))
        self.updating=True
        try:
            express=self.scope.currentData()=='SELECTED'
            for i in range(self.projects.rowCount()):
                it=self.projects.item(i,1)
                it.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|(Qt.ItemIsUserCheckable if express else Qt.NoItemFlags))
                if not express:it.setCheckState(Qt.Checked)
        finally:self.updating=False
    def pick(self,edit):
        val=QFileDialog.getExistingDirectory(self,ui('Выбрать…')) if edit is self.archive else QFileDialog.getOpenFileName(self,ui('Выбрать…'))[0]
        if val:edit.setText(val)
    def preflight(self,*_):
        opts=dict(targets=self.targets(),project_ids=self.members() if self.scope.currentData()=='SELECTED' else None,
                  environment=self.environment.currentData(),extent=self.extent.currentData(),python=self.python.text().strip() or None,
                  useg_python=self.sidecar.text().strip(),base_path=self.base.text().strip() or None,archive=self.archive.text().strip() or None,
                  maximum_seconds=self.minutes.value()*60)
        self.plan=None;serial=self.edit_serial
        self.work(lambda:__import__('czi_route.xy_volume_auto',fromlist=['experiment_preflight']).experiment_preflight(self.root,**opts),
            lambda v:self.show_preview(v) if serial==self.edit_serial else None)
    def show_preview(self,v):
        self.plan=v['plan'];rows=[]
        for x in v['rows']:
            p=self.value['projects'][x['project_id']]
            rows.append([p.get('title') or x['project_id'],x['scene_id'],NAMES.get(x['target'],x['target']),route_label(x['state']),join_text(' · ',(reason(r) for r in x['reasons']))])
        for x in v['blockers']:
            if not x.get('scene_id'):rows.append([x.get('project_id') or '—','—',x.get('target') or '—',route_label(x['code']),reason(x['reason'])])
        fill(self.seats,rows)
        self.preview_note.setText(ui('TRAIN: {0}; максимум кандидатов: {1}; диск: {2} МиБ. CHECK arrays: 0.',
            v['expected_units'],36*len(v['targets']),round(v.get('estimated_bytes',0)/1024**2,1)) if v['ready'] else ui('Нет готового плана. Смотрите причины.'))
        self.status.setText(ui('Среды подтверждены: G0, G1, uSegment3D. Готово к запуску.') if v['ready'] else ui('Нужны совместимые TRAIN и вычислительные среды.'))
    def start(self,*_):
        if self.plan is None:return
        p=self.plan
        def execute():
            from .xy_volume_auto import experiment_freeze
            g=experiment_freeze(self.root,p);J.launch(g);return g,J.status(g)
        self.work(execute,self.show_generation)
    def open_saved(self,*_):
        g=self.saved.currentData()
        if g:
            path=self.root/'common-z'/'generations'/g
            self.work(lambda:(path,J.status(path)),self.show_generation)
    def open_archive(self,*_):
        path=QFileDialog.getOpenFileName(self,ui('Открыть архив выбора Z…'),filter='JSON (*.json)')[0]
        if not path:return
        sidecar=self.sidecar.text()
        def read():
            from . import learning_z_archive as H
            schema=read_json(path)['schema']
            require(schema in (H.SET,Z.SET),'XZ_ARCHIVE','Нужен архив общего Z нескольких TRAIN.')
            return (H.read_set(path),True) if schema==H.SET else (Z.read_set(path),False)
        def show(result):
            selected,historical=result;profiles=selected['profiles']
            reports={t:v['calibration']['report'] for t,v in profiles.items()}
            first=next(iter(reports.values()));roster=first['binding']['roster']
            extent=selected.get('application_extent')
            if historical:
                choices=[ui('Просмотр без переноса'),ui('13 приобретённых XY → 9 CORE'),ui('Только CORE · отдельная редакция')]
                rendered=[display(x) for x in choices]
                answer,ok=QInputDialog.getItem(self,ui('Исторический общий Z'),ui('Явно выберите опору нового применения.'),rendered,0,False)
                if not ok:return
                extent=[None,O.CONTEXT,O.CORE][rendered.index(answer)]
            v=dict(plan=dict(id=selected.get('id',selected.get('sha256')),targets=selected['targets'],members=roster['members'],
                useg_python=sidecar),state=dict(state='FROZEN'),selected=selected,selected_path=path,reports=reports,
                archive=True,legacy_extent=extent if historical else None,handoff_ready=extent is not None,remaining=None,active=False)
            self.generation=None;self.tabs.setCurrentIndex(1);self.show_status(v)
            self.status.setText(ui('Архив открыт только для чтения.'))
        self.work(read,show)

    def show_generation(self,data):
        self.generation,state=data;self.tabs.setCurrentIndex(1);self.show_status(state);self.status.setText(str(self.generation))
    def poll(self):
        if self.generation is not None:
            g=self.generation
            self.work(lambda:J.status(g),self.show_status,poll=True)
    def show_status(self,v):
        previous=self.current;self.current=v;s=v['state'];channels=s.get('channels',{});sel=v['selected']
        finished=len(v['reports']);total_channels=len(v['plan']['targets'])
        work=next((x for t,x in channels.items() if t not in v['reports']),{})
        total=work.get('total',0);done=work.get('completed',0)
        if sel or s['state']=='NO_ADMISSIBLE_METHOD':
            total=sum(len(r['binding']['roster']['fields'])*(1+sum(len(x) for x in r['parameters'].values())) for r in v['reports'].values())
            done=total
        self.progress.setRange(0,max(1,total_channels*100))
        self.progress.setValue(100*finished+(min(99,round(100*done/total)) if total and work.get('stage')=='Z_COMPARE_TRAIN' else 0))
        self.progress.setFormat(ui('Готовые каналы: {0}/{1} · текущий этап: {2}/{3}',finished,total_channels,done,total))
        stage_parts=[_z_label(s['state']),*(NAMES.get(t,t)+': '+_z_label(x.get('stage'))+' '+str(x.get('winner') or x.get('method') or '')+
            f" {x.get('completed',0)}/{x.get('total',0)}" for t,x in channels.items()),
            ui('Осталось: {0} мин',round(v['remaining']/60,1)) if v['remaining'] is not None and s['state'] not in J.TERMINAL else '',reason(s.get('reason'))]
        self.stage.setText(join_text(' · ',[x for x in stage_parts if x]))
        if not previous or previous['reports']!=v['reports']:
            rows=[];ids=[]
            for t,report in v['reports'].items():
                for method,p in report['methods'].items():
                    for x in p['results']:
                        reasons=sorted({code for f in x['failed'] for code in f['reasons']})
                        rows.append([NAMES.get(t,t),'uSegment3D' if method=='U0' else method,x['candidate']+1,number(x['mean_AP50']),
                            '★' if report['winner']==method and p['chosen']==x['candidate'] else ui('Допущен') if x['admitted'] else ui('Не допущен'),join_text(' · ',(reason(x) for x in reasons))])
                        ids.append((t,method,x['candidate']))
            with QSignalBlocker(self.candidates):
                fill(self.candidates,rows,key=ids)
            self.detail()
        self.winners.setText(ui('Лучший допустимый на TRAIN (не независимая проверка): {0}',
            join_text(' · ',(NAMES.get(t,t)+' · '+_winner(r) for t,r in v['reports'].items())))
            + (' · '+ui('Комплект атомарно заморожен') if sel else ''))
        # Preserve this generation in the reopen menu.
        if v.get('archive'):return
        i=self.saved.findData(v['plan']['id']);label=_z_label(s['state'])+" · "+join_text(", ",(NAMES.get(t,t) for t in v['plan']['targets']))+" · "+v['plan']['id'][:12]
        if i<0:self.saved.addItem(label,v['plan']['id']);self.saved.setCurrentIndex(self.saved.count()-1)
        else:self.saved.setItemText(i,label)
    def detail(self,*_):
        it=self.candidates.item(self.candidates.currentRow(),0)
        if not it or not self.current:return
        key=it.data(Qt.UserRole)
        if not key:return
        t,m,i=key;report=self.current['reports'][t];item=report['methods'][m]['results'][i];rows=[]
        failed={f['source_id']:f['reasons'] for f in item['failed']}
        for f,x in zip(report['binding']['roster']['fields'],item['observations']):
            label=f["scene_id"]+' · '+f["biological_unit_id"][:12]
            score=x.get('score',{});rows.append([label,*[number(score.get(k)) for k in ('AP50','AP75','split','merge','count')], ' · '.join(failed.get(f['source_id'],[]))])
        fill(self.field_detail,rows)
    def control(self,intent):
        if self.generation:
            g=self.generation;self.work(lambda:(J.control(g,intent),J.status(g))[1],self.show_status)
    def resume(self,seconds=None):
        if isinstance(seconds,bool):seconds=None
        if self.generation:
            g=self.generation;self.work(lambda:(J.launch(g,extend_seconds=seconds),J.status(g))[1],self.show_status)
    def attach_check(self,*_):
        path=self.runs.currentData();selected=self.current['selected_path'] if self.current else None;transfer=self.transfer.isChecked()
        if not path or not selected:return
        sidecar=self.current['plan']['useg_python'];legacy=self.current.get('legacy_extent')
        def load():
            from .learning_workflow import read_check
            from .xy_volume_auto import experiment_authority
            from .learning_results import set_check_assembly
            check=read_check(path);authority=experiment_authority(self.root,selected,check['expected_projects'],targets=check['targets'],allow_transfer=transfer,legacy_extent=legacy)
            return set_check_assembly(path,self.root,authority,useg_python=sidecar)
        self.work(load,lambda v:self.status.setText(ui('Новая CHECK-генерация: {0}. Модели и TRAIN не изменены.',v['generation_id'])))
    def export_authority(self,*_):
        if not self.current or not self.current['selected_path']:return
        dest=QFileDialog.getSaveFileName(self,ui('Сохранить комплект для применения…'),str(self.root/'common-z-authority.json'),'JSON (*.json)')[0]
        if not dest:return
        selected=self.current['selected_path'];transfer=self.transfer.isChecked()
        pids=self.members() if transfer else list(self.current['plan']['members']);legacy=self.current.get('legacy_extent')
        targets=list(self.current['selected']['targets'])
        def save():
            from .xy_volume_auto import experiment_authority
            path=Path(dest);require(not path.exists(),'XZ_OUTPUT_EXISTS','Выберите новый файл.')
            a=experiment_authority(self.root,selected,pids,targets=targets,allow_transfer=transfer,legacy_extent=legacy);atomic_json(path,a);return path
        self.work(save,lambda p:self.status.setText(ui('Сохранено: {0}',str(p))))
    def enabled(self,*_):
        if not hasattr(self,'_buttons'):return
        v=self.current or {};s=v.get('state',{}).get('state');active=v.get('active',False)
        for b in (self.reload_button,self.open_button,self.archive_button,self.preview_button):b.setEnabled(True)
        self.freeze_button.setEnabled(bool(self.plan));self.pause_button.setEnabled(active)
        self.cancel_button.setEnabled(bool(s and s not in J.TERMINAL))
        ready=bool(s and not active and s not in J.TERMINAL)
        self.resume_button.setEnabled(ready and (v.get('remaining') is None or v['remaining']>0));self.extend_button.setEnabled(ready)
        frozen=bool(v.get('selected') and v.get('handoff_ready',True));self.attach_button.setEnabled(frozen and bool(self.runs.currentData()));self.export_button.setEnabled(frozen)
    def busy(self):return self.task is not None
    def reject(self):
        if self.task is None:self.timer.stop();super().reject()
    def closeEvent(self,event):
        if self.task is not None:event.ignore()
        else:self.timer.stop();super().closeEvent(event)
