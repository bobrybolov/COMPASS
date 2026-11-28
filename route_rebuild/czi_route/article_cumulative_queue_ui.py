"""Inspect or explicitly submit a prospective frozen TRAIN branch using the selected COMPASS server."""
from pathlib import Path
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout,QVBoxLayout,QSpinBox

from . import learning_cumulative_queue as Q
from .article_domain_ui import combo
from .experiment_qt import Work,button
from .qt_text import QDialog,QFileDialog,QLabel,QPlainTextEdit
from .ui_text import diagnostic,ui,join_text


class QueueDialog(QDialog):
    def __init__(self,experiment,experiment_id,provider,owner):
        super().__init__(owner)
        self.setWindowTitle(ui('Очередь кумулятивного обучения'))
        self.setProperty('compassLiveTranslation',True)
        self.root,self.experiment_id,self.provider=Path(experiment),experiment_id,provider
        self.home=self.study=self.worker=self.config=None
        self.addresses_ready=False
        self.resize(900,435)
        box=QVBoxLayout(self)
        bar=QHBoxLayout();box.addLayout(bar)
        self.open_button=button(ui('Открыть план…'),self.open_plan,bar)
        self.create_button=button(ui('Подготовить по TRAIN…'),self.prepare,bar)
        self.server_button=button(ui('Профиль сервера…'),self.select_server,bar)
        self.choices=combo('cumulativeJob',[]);bar.addWidget(self.choices)
        self.detail=QPlainTextEdit(readOnly=True);box.addWidget(self.detail)
        actions=QHBoxLayout();box.addLayout(actions)
        actions.addWidget(QLabel(ui('Лимит, мин')))
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);actions.addWidget(self.minutes)
        self.send=button(ui('Поставить ветвь в очередь'),lambda:self.contact(True),actions)
        self.inspect=button(ui('Сверить и получить'),lambda:self.contact(False),actions)
        controls=QHBoxLayout();box.addLayout(controls)
        self.pause=button(ui('Приостановить'),lambda:self.contact(False,intent='PAUSE'),controls)
        self.resume=button(ui('Продолжить сохранённую ветвь'),lambda:self.contact(False,intent='RESUME'),controls)
        self.move=button(ui('Перенести сохранение на другой сервер…'),self.transfer,controls)
        controls.addStretch()
        self.note=QLabel();self.note.setWordWrap(True);box.addWidget(self.note)
        self.choices.currentIndexChanged.connect(self.show_job)
        self.show_job()

    def open_plan(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Папка закреплённого плана TRAIN'))
        if folder:self.open_workspace(Path(folder))

    def open_workspace(self,folder):
        try:
            study=Q.read(folder,self.experiment_id)
            from .article_intake_io import check,document,member
            locations=member(folder,'locations.json')
            ticket=document(locations).get('recovery') if locations.is_file() else None
            jobs=[j for j in study['jobs'] if not ticket or j['id']==ticket['job']]
            check(jobs,'no job matches the recovered branch')
            self.home,self.study,self.jobs=folder,study,jobs
            self.addresses_ready=locations.is_file()
            self.choices.blockSignals(True)
            self.choices.clear()
            for j in self.jobs:self.choices.addItem(j['branch']+' · '+j['target'],j['id'])
            self.choices.blockSignals(False)
            self.show_job()
        except Exception as error:self.note.setText(diagnostic(error))

    def prepare(self):
        expanded=QFileDialog.getExistingDirectory(self,ui('Запуск с полным новым составом TRAIN'))
        if not expanded:return
        original=QFileDialog.getExistingDirectory(self,ui('Исходный запуск A с весами и TRAIN'))
        if not original:return
        self.work(lambda stop,progress:Q.prepare(self.root/'cumulative-studies',self.experiment_id,expanded,original,boundary=stop),
                  self.open_workspace)

    def transfer(self):
        job=self.jobs[self.choices.currentIndex()]
        def accepted(folder):
            self.config=None
            self.open_workspace(folder)
            self.select_server()
        self.work(lambda stop,progress:Q.transfer(self.home,job),accepted)

    def show_job(self,*_):
        self.send.setEnabled(bool(self.study and self.addresses_ready and (self.provider or self.config) and not self.worker))
        self.inspect.setEnabled(self.send.isEnabled())
        for control in (self.pause,self.resume,self.move):control.setEnabled(False)
        if not self.study:
            self.detail.setPlainText(ui('Выберите закреплённый план либо два запуска TRAIN.'))
            return
        j=self.jobs[self.choices.currentIndex()]
        o=Q.branch_status(self.home,j);old=len(j['original_sources'])
        online=self.inspect.isEnabled()
        self.pause.setEnabled(online and o['state'] in ('QUEUED','WAIT_RESOURCE','RUNNING','LAUNCHING'))
        self.resume.setEnabled(online and o['state'] in ('PAUSED','INTERRUPTED'))
        self.move.setEnabled(not self.worker and o['state']=='PAUSED' and bool(o.get('received')))
        started=o.get('started');eta=o.get('eta_seconds')
        self.detail.setPlainText(join_text('\n',[
            ui('Ветвь {0} · {1} · {2}',j['branch'],j['target'],o['state']),
            ui('Исходных TRAIN: {0}. Добавленных: {1}.',old,len(j['sources'])-old),
            ui('Шаги: {0} / {1}',o.get('update') if o.get('update') is not None else '—',j['updates']),
            ui('Начало: {0}. Осталось, мин: {1}.',time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(started)) if isinstance(started,(int,float)) else '—',
               round(eta/60,1) if eta is not None else '—'),
            ui('Точки публикации: {0}',', '.join(map(str,j['milestones']))),'SHA-256 · '+j['initial_sha256'],
            ui('CHECK открывается по полученным результатам F06.')]))
        if not self.addresses_ready:self.note.setText(ui('Для запуска укажите исходные TRAIN в окне подготовки.'))
        elif not self.provider and not self.config:self.note.setText(ui('Для отправки выберите сохранённый профиль сервера.'))

    def select_server(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Профиль сервера COMPASS'),'','JSON (*.json)')
        if name:
            self.config=name
            self.note.setText(Path(name).name)
            self.show_job()

    def contact(self,send,*,intent=None):
        try:
            connection=self.provider() if self.provider and not self.config else None
            job=self.jobs[self.choices.currentIndex()]
            deadline=time.time()+60*self.minutes.value()
            def handle(stop,progress):
                if connection:
                    return Q.advance(self.home,job,*connection,deadline,send=send,progress=lambda *args:stop(),intent=intent)
                return Q.with_profile(self.home,job,self.config,deadline,send=send,progress=lambda *args:stop(),intent=intent)
            self.work(handle,lambda _:self.show_job())
        except Exception as error:self.note.setText(diagnostic(error))

    def work(self,fn,accept):
        if self.worker:return
        self.worker=task=Work(fn,self)
        self.open_button.setEnabled(False);self.create_button.setEnabled(False);self.server_button.setEnabled(False);self.choices.setEnabled(False)
        for control in (self.send,self.inspect,self.pause,self.resume,self.move):control.setEnabled(False)
        self.note.setText(ui('Проверяются файлы результата…'))
        result={}
        task.result.connect(lambda v:result.update(value=v),Qt.QueuedConnection)
        task.failed.connect(lambda err:result.update(error=err),Qt.QueuedConnection)
        def finish():
            self.worker=None;self.open_button.setEnabled(True);self.create_button.setEnabled(True);self.server_button.setEnabled(True);self.choices.setEnabled(True)
            self.show_job()
            if 'value' in result:
                self.note.clear();accept(result['value'])
            else:self.note.setText(diagnostic(result['error']))
            task.deleteLater()
        task.finished.connect(finish,Qt.QueuedConnection);task.start()

    def reject(self):
        if self.worker:self.worker.cancel.set()
        else:super().reject()

    def language_change_blocked(self):
        return self.worker is not None
