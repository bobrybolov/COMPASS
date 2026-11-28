"""Admission preview and bounded project queue for the desktop."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
import time

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QVBoxLayout
from .qt_text import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QSpinBox, QTabWidget

from . import experiment_onboarding as O
from .adaptive_ui import Task
from .core import TARGETS
from .remote_contracts import require
from .experiment_comparison_ui import button, populate, table
from .experiment_onboarding_contracts import DEFAULT_RESOURCES, GiB
from .learning_ui import keep_dialog
from .route_layout import fit_available

CHANNELS=dict(zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI')))
LABELS={
    'WAIT_SCENES':ui('Нужны сцены CZI'),
    'MISSING_SOURCE_CHANNEL':ui('Нет канала в исходной сцене'),
    'WAIT_PREPARED':ui('Ожидается подготовка W'),
    'WAIT_WINDOW':ui('Ожидается утверждённое окно Z'),
    'WAIT_PROJECT_SOURCE':ui('Ожидается проверяемое W'),
    'WAIT_CHANNEL_RELEASE':ui('Ожидается выпуск канала'),
    'WAIT_COMPATIBLE_CHANNEL_RELEASE':ui('Режим съёмки или подготовка вне области выпуска'),
    'WAIT_CHANNEL_POLICY_TIE':ui('Несколько выпусков равного приоритета'),
    'WAIT_TRAIN_REVISION':ui('Изменилась TRAIN-редакция выпуска'),
    'WAIT_GT':ui('Ожидается GT CHECK'),
    'LOCAL_CHECK_AVAILABLE':ui('GT доступна для CHECK'),
    'LOCAL_CHECK_PASSED':ui('Локальный CHECK принят'),
    'WAIT_CURRENT_CHECK':ui('Ожидается проверка текущего CHECK'),
    'WAIT_CHECK_EVIDENCE':ui('Требуется восстановить доказательства CHECK'),
    'WAIT_CHECK_INDEPENDENCE':ui('Требуется независимый CHECK'),
    'WAIT_INDEPENDENT_CHECK':ui('Нужен новый независимый CHECK'),
    'CHECK_BETWEEN_PROJECT_BIAS':ui('Ошибка межпроектного контраста выше предела'),
    'WAIT_CURRENT_RAW_PASSPORT':ui('Паспорт относится к прежнему RAW'),
    'WAIT_RAW_PASSPORT':ui('Ожидается паспорт RAW'),
    'PASSPORT_AVAILABLE':ui('Паспорт RAW есть'),
    'VERIFIED':ui('Принято локально'),
    'READY':ui('Готово к отправке'),
    'WAIT_VERIFIED_RETURN':ui('Ожидается проверенный возврат'),
    'WAIT_COMPLETE_CHANNELS':ui('Для сводки нужны оставшиеся поля и каналы'),
    'WAIT_QC_REVIEW':ui('Ожидается подтверждение QC'),
    'STALE_QC_EVIDENCE':ui('Изменились доказательства QC'),
    'PUBLISHED':ui('Сводка закреплена'),
    'WAIT_DISK_RESERVE':ui('Ожидается место на диске'),
    'WAIT_RETURN_BACKLOG':ui('Вычисление ждёт выгрузку'),
    'WAIT_CONNECTION':ui('Сверка задания после разрыва связи'),
    'SSH_CONNECTION_FAILED':ui('SSH недоступен · ожидание связи'),
    'SSH_CONNECTION_TIMEOUT':ui('SSH недоступен · ожидание связи'),
    'WAIT_RESOURCE':ui('Ожидаются ресурсы'),
    'EXPORT_DISK_FULL':ui('Недостаточно места для возврата'),
    'WAIT_RECEIVE':ui('Ожидается возврат'),
    'VERIFYING':ui('Сверяются файлы'),
    'APPLICATION_RETURN_INCOMPLETE':ui('Неполный возврат'),
    'APPLICATION_RETURN_CHANGED':ui('Повреждённый возврат'),
    'APPLICATION_RETURN_BINDING':ui('Чужая редакция возврата'),
    'PAUSED_LIMIT':ui('Лимит исчерпан'),
    'PENDING':ui('В очереди'),
    'RUNNING':ui('Считает'),
    'PAUSED':ui('На паузе'),
    'COMPLETE':ui('Завершено'),
    'PARTIAL':ui('Частичный результат'),
    'FAILED':ui('Ошибка'),
    'CANCELLED':ui('Отменено'),
    'RUN':ui('Автоматическое выполнение'),
    'PAUSE':ui('Пауза'),
    'CANCEL':ui('Отменено'),
}


def label(value):
    return LABELS.get(value,value) if value else '—'


def duration(value):
    return ui('{0} мин {1:02d} с', (int(value) // 60), (int(value) % 60)) if value is not None else '—'


def transfer_size(value):
    if value is None:
        return None
    if value>=1024**2:
        return ui('{0:.1f} МиБ', (value / 1024 ** 2))
    if value>=1024:
        return ui('{0:.1f} КиБ', (value / 1024))
    return f'{value:.0f} Б'


class PolicyDialog(QDialog):
    def __init__(self,parent,project,questions):
        super().__init__(parent)
        self.setWindowTitle(ui('Разрешить серверные задания'))
        self.resize(635,445)
        layout=QVBoxLayout(self);form=QFormLayout()
        layout.addLayout(form)
        self.path=QLineEdit()
        self.path.setObjectName('onboarding-server-file')
        picker=QHBoxLayout()
        picker.addWidget(self.path,1)
        button(ui('Выбрать…'),self.pick,picker)
        form.addRow(ui('Сохранённый профиль'),picker)
        self.env=QComboBox();self.env.setObjectName('onboarding-environment')
        self.env.addItem(ui('Реальные проекты'),'REAL');self.env.addItem(ui('Синтетические проекты'),'SYNTHETIC')
        if project:
            self.env.setCurrentIndex(self.env.findData(project['environment']))
        form.addRow(ui('Среда'),self.env)
        self.scope=QCheckBox(ui('Разрешить также будущие проекты этой среды'))
        self.scope.setObjectName('onboarding-future-projects')
        if not project:
            self.scope.setChecked(True)
            self.scope.setEnabled(False)
        layout.addWidget(self.scope)
        self.available_questions=questions
        self.questions=QListWidget()
        self.questions.setObjectName('onboarding-questions')
        self.questions.setSelectionMode(QAbstractItemView.MultiSelection)
        self.questions.setMaximumHeight(70)
        self.env.currentIndexChanged.connect(self.fill_questions)
        if questions:
            form.addRow(ui('Автообновление сохранённых вопросов'),self.questions)
            self.fill_questions()
        self.widgets={}
        controls=(('minutes',ui('Общий лимит, мин'),60,1,10080),('max_jobs',ui('Одновременных задач'),3,1,8),
                  ('receive_workers',ui('Параллельных получателей'),2,1,4),
                  ('high_bytes',ui('Приостановить новые задачи при очереди, ГиБ'),8,2,100),
                  ('low_bytes',ui('Возобновить при очереди, ГиБ'),4,1,99),
                  ('reserve_bytes',ui('Оставить свободно, ГиБ'),4,1,100))
        for key,title,initial,minimum,maximum in controls:
            item=QSpinBox()
            item.setRange(minimum,maximum)
            item.setValue(initial)
            item.setObjectName('onboarding-'+key)
            form.addRow(title,item)
            self.widgets[key]=item
        self.project=project
        self.status=QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Сохранить разрешение и запустить'),self.finish,bar,'onboarding-authorize-confirm')
        button(ui('Отмена'),self.reject,bar)

    def fill_questions(self):
        self.questions.clear()
        for ident,environment,title in self.available_questions:
            if self.env.currentData()==environment:
                item=QListWidgetItem(ui('{0} · {1}', (title), (ident[:10])))
                item.setData(Qt.UserRole,ident)
                self.questions.addItem(item)

    def pick(self):
        value,_=QFileDialog.getOpenFileName(self,ui('Профиль серверного подключения'),'','JSON (*.json)')
        if value:
            self.path.setText(value)

    def finish(self):
        path=self.path.text().strip()
        if not path or not Path(path).expanduser().is_file():
            self.status.setText(ui('Выберите сохранённый профиль подключения.'))
            return
        limits={k:self.widgets[k].value()*(GiB if k.endswith('_bytes') else 1) for k in DEFAULT_RESOURCES}
        if limits['low_bytes']>=limits['high_bytes']:
            self.status.setText(ui('Нижний порог должен быть меньше верхнего.'))
            return
        env=self.env.currentData()
        if self.project and not self.scope.isChecked() and self.project['environment']!=env:
            self.status.setText(ui('Среда должна совпасть с выбранным проектом.'))
            return
        self.options=dict(configuration_path=path,resources=limits,seconds=self.widgets['minutes'].value()*60,
                          environments=[env],project_ids=[] if self.scope.isChecked() else [self.project['project_id']],
                          question_ids=[w.data(Qt.UserRole) for w in self.questions.selectedItems()])
        self.accept()


class QueueDialog(QDialog):
    def __init__(self,root,parent=None,*,project_id=None):
        super().__init__(parent)
        self.root=Path(root)
        self.selected=project_id
        self.task=None
        self.data={}
        self.policy=None
        self.dialogs=[]
        self.setWindowTitle(ui('COMPASS · Подключение проектов и очередь'))
        self.resize(1320,845)
        layout=QVBoxLayout(self)
        top=QHBoxLayout();layout.addLayout(top)
        self.projects=QComboBox()
        self.projects.setObjectName('onboarding-project')
        self.projects.currentIndexChanged.connect(self.render_project)
        top.addWidget(self.projects,1)
        self.authorize=button(ui('Настроить и запустить…'),self.configure,top,'onboarding-authorize')
        self.pause=button(ui('Пауза'),lambda:self.change('PAUSE'),top,'onboarding-pause')
        self.resume=button(ui('Продолжить'),lambda:self.change('RUN'),top,'onboarding-resume')
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(60);self.minutes.setSuffix(ui(' мин'))
        top.addWidget(self.minutes)
        self.extend=button(ui('Продлить'),lambda:self.change('RUN',seconds=self.minutes.value()*60),top,'onboarding-extend')
        self.cancel=button(ui('Отменить'),self.cancel_policy,top,'onboarding-cancel')
        button(ui('Обновить входы'),lambda:self.refresh(force=True),top,'onboarding-refresh')
        self.summary=QLabel();self.summary.setWordWrap(True);self.summary.setObjectName('onboarding-summary')
        self.field_rows=[]
        self.field_display=None
        self.pending_command=None
        layout.addWidget(self.summary)
        self.channels=table((ui('Канал'),ui('Ожидается'),ui('Готово к применению'),ui('Принято'),ui('Выпуск / сшивка'),'CHECK','RAW / P10'))
        self.channels.setObjectName('onboarding-channels');self.channels.setMaximumHeight(143)
        layout.addWidget(self.channels)
        tabs=QTabWidget();tabs.setObjectName('onboarding-pages');layout.addWidget(tabs,1)
        self.fields=table((ui('Поле'),ui('Канал'),ui('Маски'),'CHECK','RAW',ui('Применение / причина')))
        self.fields.setObjectName('onboarding-fields');tabs.addTab(self.fields,ui('Поля и готовность'))
        self.runs=table((ui('Канал'),ui('Запуск'),ui('Состояние'),ui('Вычислено'),ui('Получено'),ui('Проверено'),
                         ui('В очереди возврата'),ui('Передано'),ui('Скорость'),ui('Осталось считать'),ui('Осталось получить')))
        self.runs.setObjectName('onboarding-runs');tabs.addTab(self.runs,ui('Обработка и возврат'))
        self.runs.cellDoubleClicked.connect(self.open_run)
        self.checks=table((ui('Канал'),ui('Задание CHECK'),ui('Состояние'),ui('Обработано'),ui('Причина')))
        self.checks.setObjectName('onboarding-checks')
        tabs.addTab(self.checks,ui('Проверки CHECK'))
        bar=QHBoxLayout();layout.addLayout(bar)
        self.view_ready=button(ui('Открыть маски XY / XZ / YZ…'),self.open_field,bar,'onboarding-view-unit')
        self.view_ready.setEnabled(False)
        self.fields.currentItemChanged.connect(lambda *_:self.buttons())
        self.fields.cellDoubleClicked.connect(lambda *_:self.open_field())
        button(ui('Открыть QC и сводку…'),self.open_qc,bar,'onboarding-qc')
        button(ui('Открыть CHECK…'),self.open_check,bar,'onboarding-check')
        button(ui('Паспорта RAW…'),self.open_raw,bar,'onboarding-raw')
        bar.addStretch()
        self.message=QLabel();self.message.setWordWrap(True);self.message.setObjectName('onboarding-status')
        layout.addWidget(self.message)
        self.stamp=None
        self.timer=QTimer(self);self.timer.setInterval(1200);self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh(force=True)
        fit_available(self,1320,860)

    def work(self,action,finish):
        if self.task:
            return
        task=self.task=Task(action,self)
        task.done.connect(finish)
        task.failed.connect(self.show_error)
        task.finished.connect(self.work_done)
        self.buttons()
        task.start()

    @Slot()
    def work_done(self):
        self.task.deleteLater()
        self.task=None
        if self.pending_command:
            intent,options=self.pending_command
            self.pending_command=None
            if intent=='CONFIGURE':
                self.configure()
            else:
                self.change(intent,**options)
        self.buttons()

    @Slot(object)
    def show_error(self,error):
        self.message.setText(diagnostic(error))
        self.message.setToolTip(getattr(error,'code',''))
        self.stamp=None

    def refresh(self,force=False):
        if self.task:
            return
        base=O.folder(self.root)
        def stamp(path):
            return path.stat().st_mtime_ns if path.is_file() else 0
        watched=(O.LEDGER,O.AUTH,'watcher.json')
        state=tuple(stamp(base/n) for n in watched)
        if not force and state==self.stamp:
            return
        def action():
            saved=O.queue(self.root)
            policy=O.authority(self.root)
            if force and policy and policy['intent']=='RUN' and time.time()<policy['execution']['deadline'] and not (
                    self.root/'PORTABLE.json').exists():
                from .experiment_onboarding_worker import launch
                launch(self.root)
            projects=(saved or {}).get('projects',{})
            if force or not saved:
                fresh={p['project_id']:p for p in O.preview(self.root)}
                projects={pid:{**projects.get(pid,{}),**p} for pid,p in fresh.items()}
            return {**(saved or {}),'projects':projects},policy,state
        self.work(action,self.render)

    def render(self,result):
        self.data,self.policy,self.stamp=result
        project=self.projects.currentData() or self.selected
        self.projects.blockSignals(True);self.projects.clear()
        for pid,p in sorted(self.data['projects'].items(),key=lambda pair:pair[1]['title'].casefold()):
            self.projects.addItem(p['title'],pid)
        if self.projects.findData(project)>=0:
            self.projects.setCurrentIndex(self.projects.findData(project))
        self.projects.blockSignals(False)
        self.render_project()
        self.buttons()

    def buttons(self):
        enabled=not self.task and not (self.root/'PORTABLE.json').exists()
        value=self.policy or {}
        runnable=enabled and value and value['intent']!='CANCEL'
        self.authorize.setEnabled(enabled and (not value or value['intent']=='CANCEL'))
        self.pause.setEnabled(bool(runnable and value['intent']=='RUN'))
        self.resume.setEnabled(bool(runnable and value['intent']=='PAUSE' and value['execution']['deadline']>time.time()))
        self.extend.setEnabled(bool(runnable))
        self.cancel.setEnabled(bool(runnable))
        row=self.selected_field()
        self.view_ready.setEnabled(bool(not self.task and row and row['unit_key'] in self.data.get('units',{})))

    def project(self):
        return self.data.get('projects',{}).get(self.projects.currentData())

    def selected_field(self):
        i=self.fields.currentRow()
        return self.field_rows[i] if 0<=i<len(self.field_rows) else None

    def render_project(self,*_):
        project=self.project()
        if not project:
            self.field_rows=[]
            populate(self.channels,[]);populate(self.fields,[]);populate(self.runs,[])
            self.summary.setText(ui('Подключите участника эксперимента.'))
            self.buttons()
            return
        by_unit=self.data.get('units',{})
        items=project['roster']
        selected=self.selected_field()
        self.field_rows=items
        sources=[]
        for target in TARGETS:
            ss=[r for r in items if r['target']==target]
            releases=sorted({(r['release_id'][:10],r['method']) for r in ss if r['release_id']})
            sources.append((CHANNELS[target],len(ss),sum(r['unit_key'] is not None for r in ss),
                 sum(r['unit_key'] in by_unit for r in ss),join_text(', ', (a+' / '+b for a,b in releases)) or None,
                 join_text(', ', (sorted({label(r['check']) for r in ss}))),
                 ui('{0}/{1} · ', (sum((bool(r['raw']) for r in ss))), (len(ss)))+(project['guard_id'][:10] if project['guard_id'] else ui('ожидается P10'))))
        populate(self.channels,sources)
        fields=[(r['scene_id'],CHANNELS[r['target']],
                  label('VERIFIED' if r['unit_key'] in by_unit else r.get('return_reason') or r['reason'] or 'READY'),
                  label(r['check']),label(r['raw_state']),r.get('message') or r.get('check_reason') or r.get('method')) for r in items]
        selected_project=project['project_id']
        if self.field_display!=(selected_project,fields):
            previous=self.field_display
            if previous and previous[0]!=selected_project:
                self.fields.setCurrentItem(None)
            populate(self.fields,fields)
            if previous and previous[0]==selected_project and selected:
                for i,row in enumerate(items):
                    if (row['scene_id'],row['target'])==(selected['scene_id'],selected['target']):
                        self.fields.selectRow(i)
                        break
            self.field_display=(selected_project,fields)
        def check_row(r):
            p=r.get('progress') or {}
            processed=f'{p["completed"]} / {p["total"]}' if 'completed' in p and 'total' in p else None
            return (CHANNELS[r['target']],r.get('job'),label(r['state']),processed,(r.get('error') or {}).get('reason'))
        populate(self.checks,[check_row(r) for r in self.data.get('checks',{}).values() if r['project_id']==selected_project])
        self.run_rows=[r for r in self.data.get('runs',{}).values() if r['project_id']==project['project_id']]
        def run_row(r):
            t=r.get('transfer') or {};speed=t.get('speed');received=t.get('transferred')
            counts=r.get('counts',{});total=len(r['slots'])
            verified=sum((by_unit.get(s['unit_key']) or {}).get('run')==r['id'] for s in r['slots'].values())
            state=r['state'] if r['state'] not in ('RUNNING','WAIT_RECEIVE') else t.get('state') or r['state']
            if state=='WAIT_RESOURCE' and r.get('status_code')=='EXPORT_DISK_FULL':
                state='EXPORT_DISK_FULL'
            if state=='WAIT_CONNECTION' and r.get('status_code') in ('SSH_CONNECTION_FAILED','SSH_CONNECTION_TIMEOUT'):
                state=r['status_code']
            return (CHANNELS[r['target']],r['id'][:12],label(state),
                    *(f'{counts[k]} / {total}' if k in counts else None for k in ('computational_complete','transfer_complete')),
                    f'{verified} / {total}',
                    t.get('remaining'),transfer_size(received),transfer_size(speed)+'/с' if speed else None,
                    duration(t.get('compute_eta')),duration(t.get('eta')))
        populate(self.runs,[run_row(r) for r in self.run_rows])
        for i,run in enumerate(self.run_rows):
            detail=run.get('return_error') or run.get('status_error')
            if detail:
                self.runs.item(i,2).setToolTip(detail)
        policy=self.policy or {}
        sec=max(0,policy['execution']['deadline']-time.time()) if policy else None
        lane=label(policy.get('intent')) if policy else ui('Требуется разрешение')
        if sec==0 and policy['intent']=='RUN':
            lane=label('PAUSED_LIMIT')
        self.summary.setText(ui('{0} · {1} · {2} · осталось {3}', (project['title']), (project['biological_unit_id']), (lane), (duration(sec)))
                             +(' · '+label(project['analysis_state']) if project.get('analysis_state') else ''))
        issues=project.get('issues') or []
        error=self.data.get('last_error')
        self.message.setText(join_text(' · ', (e['reason'] for e in [*issues,*([error] if error else [])])))
        self.buttons()

    def configure(self):
        if self.task:
            self.pending_command=('CONFIGURE',{})
            return
        from .experiment_onboarding_analysis import question_options
        def show(options):
            form=PolicyDialog(self,self.project(),options)
            if form.exec():
                QTimer.singleShot(0,lambda:self.change('RUN',**form.options))
        self.work(lambda:question_options(self.root),show)

    def change(self,intent,**options):
        if self.task:
            self.pending_command=(intent,options)
            return
        expected=(self.policy or {}).get('id')
        def work():
            value=O.save_authority(self.root,expected=expected,intent=intent,**options)
            from .experiment_onboarding_worker import launch
            launch(self.root)
            return value
        def done(value):
            self.policy=value
            self.stamp=None
            self.render_project()
        self.work(work,done)

    def cancel_policy(self):
        if QMessageBox.question(self,ui('Отмена очереди'),ui('Отменить задания этого разрешения? Принятые результаты сохраняются.'))==QMessageBox.Yes:
            self.change('CANCEL')

    def open_run(self,row,_):
        if 0<=row<len(self.run_rows):
            from .learning_application_ui import Monitor
            keep_dialog(self.dialogs,Monitor(self.run_rows[row]['path'],self)).show()

    def open_field(self):
        from .analysis_contracts import check_binding
        from .learning_viewer import Viewer,load_rows

        row=self.selected_field()
        project=self.project()
        binding=self.data.get('units',{}).get(row['unit_key']) if row else None
        if not binding or not project:
            return
        scope=(project['project_id'],row['scene_id'],row['target'])
        def load():
            for evidence in binding.get('closure',(binding['offer'],binding['result'])):
                check_binding(evidence)
            artifact=Path(binding['result']['path'])
            location=artifact.parents[2]
            rows=[dict(unit_file=str(artifact.relative_to(location)),scene_id=scope[1],target=scope[2],
                       biological_unit_id=project['biological_unit_id'])]
            prepared=load_rows(location,rows)
            unit=prepared[0]['unit']
            require(tuple(unit[k] for k in ('project_id','scene_id','target'))==scope and unit['phase']=='FINAL',
                'APPLICATION_RETURN_BINDING',ui('Просмотр получил другую сцену или канал.'))
            return location,rows,prepared

        def show(data):
            selected=self.selected_field()
            if self.projects.currentData()==scope[0] and selected and selected['unit_key']==row['unit_key']:
                location,rows,prepared=data
                keep_dialog(self.dialogs,Viewer(location,rows,self,prepared=prepared)).show()

        self.work(load,show)

    def open_qc(self):
        p=self.project()
        if p:
            from .project_analysis_ui import ProjectAnalysisDialog
            keep_dialog(self.dialogs,ProjectAnalysisDialog(self.root,p['project_id'],self)).show()

    def open_check(self):
        parent=self.parentWidget()
        if hasattr(parent,'open_density_check'):
            dialog=parent.open_density_check()
            i=self.fields.currentRow()
            if dialog and 0<=i<len(self.field_rows):
                row=self.field_rows[i]
                target=TARGETS.index(row['target'])
                dialog.tabs.setCurrentIndex(target)
                channel=dialog.tabs.widget(target)
                found=channel.release.findData(row['release_id'])
                if found>=0:
                    channel.release.setCurrentIndex(found)

    def open_raw(self):
        parent=self.parentWidget()
        if hasattr(parent,'open_acquisitions'):
            dialog=parent.open_acquisitions()
            i=self.fields.currentRow()
            if dialog and 0<=i<len(self.field_rows):
                row=self.field_rows[i]
                dialog.target.setCurrentIndex(max(0,dialog.target.findData(row['target'])))
                dialog.project.setCurrentIndex(max(0,dialog.project.findData(row['project_id'])))
                if row['scene_id']:
                    dialog.query.setText(row['scene_id'])

    def closeEvent(self,event):
        if self.task:
            event.ignore()
        else:
            super().closeEvent(event)
