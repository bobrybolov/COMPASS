"""Worker-backed portable experiment snapshots; imported roots never start jobs."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from threading import Event
import time

from PySide6.QtCore import Qt,QThread,Signal,QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QFormLayout, QLabel, QComboBox, QLineEdit, QPushButton, QFileDialog, QSpinBox, QProgressBar, QTextBrowser
from . import experiment_portable as P
from .experiment_portable_process import execute as isolated
from .analysis_contracts import require


class Transfer(QThread):
    result=Signal(object);failed=Signal(object);progress=Signal(object)
    def __init__(self,fn,parent):super().__init__(parent);self.fn=fn;self.stop=Event();self.last=0.;self.intent='PAUSED'
    def boundary(self):require(not self.stop.is_set(),'EXPERIMENT_TRANSFER_'+self.intent,ui('Передача отменена; проверенные байты сохранены.') if self.intent=='CANCELLED' else ui('Передача сохранена на паузе; готовые байты можно продолжить.'))
    def report(self,**value):
        now=time.monotonic()
        if now-self.last>.15:self.last=now;self.progress.emit(dict(value,at=now))
    def run(self):
        try:self.result.emit(self.fn(self.boundary,self.report))
        except Exception as error:self.failed.emit(error)


class PortableDialog(QDialog):
    openRoot=Signal(str)
    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root);self.task=None;self.job=None;self.received=None;self.tick_at=0.;self.latest={}
        self.setWindowTitle(ui('COMPASS · перенос эксперимента'));self.resize(940,700)
        body=QVBoxLayout(self);info=QLabel(ui('Перенос сохраняет UUID, историю, QC, сводки и закреплённые сравнения. '
            'Снимок открывается без сервера. Задания и права записи автоматически не переносятся.'));info.setWordWrap(True);body.addWidget(info)
        form=QFormLayout();body.addLayout(form);self.scope=QComboBox();self.scope.setObjectName('portableScope')
        for title,key in [(ui('Только метаданные'),'metadata-only'),(ui('Переносимый анализ · с точными таблицами'),'analysis-portable'),(ui('Для выполнения · проверка готовности'),'execution-portable')]:self.scope.addItem(title,key)
        self.scope.setCurrentIndex(1);form.addRow(ui('Состав'),self.scope)
        self.destination=QLineEdit();self.destination.setObjectName('portableDestination');line=QHBoxLayout();line.addWidget(self.destination,1)
        self.pick=self.button(ui('Выбрать ZIP…'),lambda:self.pick_export(),line);form.addRow(ui('Сохранить в'),line)
        self.minutes=QSpinBox();self.minutes.setRange(1,1440);self.minutes.setValue(20);form.addRow(ui('Лимит активной работы, минут'),self.minutes)
        bar=QHBoxLayout();body.addLayout(bar);self.preview_button=self.button(ui('Проверить состав'),self.preview,bar,'portablePreview')
        self.export_button=self.button(ui('Сохранить / продолжить'),self.export,bar,'portableExport')
        self.pause=self.button(ui('Пауза'),self.request_pause,bar,'portablePause');self.pause.setEnabled(False)
        self.cancel_button=self.button(ui('Отменить'),self.request_cancel,bar,'portableCancel');self.cancel_button.setEnabled(False)
        self.extend_button=self.button(ui('Продлить на указанный лимит'),self.extend,bar,'portableExtend')
        self.details=QTextBrowser();body.addWidget(self.details,1)
        self.progress=QProgressBar();body.addWidget(self.progress);self.status=QLabel(ui('Готово к проверке.'));self.status.setWordWrap(True);body.addWidget(self.status)
        bar=QHBoxLayout();body.addLayout(bar);self.import_button=self.button(ui('Открыть эксперимент из ZIP…'),self.intake,bar,'portableIntake')
        self.open_button=self.button(ui('Открыть полученный снимок'),self.open_received,bar,'portableOpen');self.open_button.setEnabled(False)
        self.clock=QTimer(self);self.clock.timeout.connect(self.age);self.clock.start(1000)
    @staticmethod
    def button(text,fn,layout,name=None):
        b=QPushButton(text);b.setAutoDefault(False);b.clicked.connect(fn);layout.addWidget(b)
        if name:b.setObjectName(name)
        return b
    def pick_export(self):
        path=QFileDialog.getSaveFileName(self,ui('Пакет эксперимента'),str(self.root.parent/'experiment.zip'),'ZIP (*.zip)')[0]
        if path:self.destination.setText(path)
    def work(self,fn,accept):
        if self.task:return
        self.tick_at=time.monotonic();self.latest={};self.progress.setRange(0,0);self.status.setText(ui('Проверяются входы и контрольные суммы…'))
        for w in (self.scope,self.destination,self.pick,self.minutes,self.preview_button,self.export_button,self.extend_button,self.import_button,self.open_button):w.setEnabled(False)
        self.pause.setEnabled(True);self.cancel_button.setEnabled(True);task=Transfer(fn,self);self.task=task;outcome={}
        task.result.connect(lambda v:outcome.update(value=v),Qt.QueuedConnection);task.failed.connect(lambda e:outcome.update(error=e),Qt.QueuedConnection)
        task.progress.connect(self.report,Qt.QueuedConnection)
        def finish():
            self.task=None;self.pause.setEnabled(False);self.cancel_button.setEnabled(False);self.progress.setRange(0,1);self.progress.setValue(1 if 'value' in outcome else 0)
            for w in (self.scope,self.destination,self.pick,self.minutes,self.preview_button,self.export_button,self.extend_button,self.import_button):w.setEnabled(True)
            self.open_button.setEnabled(self.received is not None)
            if 'error' in outcome:self.status.setText(str(getattr(outcome['error'],'code',ui('Ошибка')))+' · '+str(outcome['error']))
            else:
                try:accept(outcome['value'])
                except Exception as error:self.status.setText(diagnostic(error))
            task.deleteLater()
        task.finished.connect(finish,Qt.QueuedConnection);task.start()
    def report(self,value):
        now=time.monotonic();old=self.latest;self.eta=None
        if old.get('stage')==value.get('stage') and old.get('total')==value.get('total') and now>self.tick_at and value.get('completed',0)>old.get('completed',0):
            rate=(value['completed']-old['completed'])/(now-self.tick_at);self.eta=max(0.,(value['total']-value['completed'])/rate)
        self.latest=value;self.tick_at=now;total=value.get('total',0);done=value.get('completed',0)
        if total:self.progress.setRange(0,1000);self.progress.setValue(min(1000,int(1000*done/total)))
        self.age()
    def age(self):
        if self.task:
            self.status.setText((ui('Останавливается… · ') if self.task.stop.is_set() else '')+self.latest.get('stage',ui('Проверка состава'))+
                ' · '+str(self.latest.get('completed','—'))+'/'+str(self.latest.get('total','—'))+
                ui(' · возраст прогресса ')+str(round(time.monotonic()-self.tick_at,1))+ui(' с')+
                (ui(' · бюджет ≈')+str(round(max(0.,self.latest['remaining_seconds']-(time.monotonic()-self.tick_at)),1))+ui(' с') if 'remaining_seconds' in self.latest else '')+
                (ui(' · ETA этапа ≈')+str(round(self.eta,1))+ui(' с') if getattr(self,'eta',None) is not None else ui(' · ETA пока нет')))
    def preview(self):
        scope=self.scope.currentData()
        def show(v):
            self.details.setPlainText(ui('{0}\nЭксперимент {1}\nРедакция {2}\nФайлов {3}; уникальные байты {4:,}; потерянные ссылки {5}\n',
                    (v['state']), (v['experiment_id']), (v['source_commit']), (len(v['files'])), (v['unique_bytes']), (v['lost_refs']))
                +(ui('Причины: ')+join_text(', ', (v['reasons'])) if v['reasons'] else ui('Точные таблицы включены.') if scope=='analysis-portable' else ui('Численные таблицы не включены; это только метаданные.'))+
                ui('\nСекреты, RAW/W/GT и исполняемая среда в этот снимок не входят.'))
            self.status.setText(ui('Проверка завершена. ')+v['state'])
        self.work(lambda boundary,progress:isolated('PREVIEW',root=self.root,scope=scope,boundary=boundary,progress=progress),show)
    def export(self):
        if not self.destination.text().strip():self.pick_export()
        if not self.destination.text().strip():return
        destination=Path(self.destination.text().strip()).expanduser();scope=self.scope.currentData();seconds=60*self.minutes.value();self.job=Path(str(destination.absolute())+'.work')
        def done(v):
            self.details.setPlainText(ui('Сохранён пакет ')+v['file']+'\nSHA256 '+v['sha256']+'\nCheckpoint '+v['job']+ui('\nАвтоматическое выполнение выключено.'))
            self.status.setText(ui('Переносимый снимок сохранён и проверен.'))
        self.work(lambda boundary,progress:isolated('EXPORT',root=self.root,destination=destination,scope=scope,seconds=seconds,job=self.job,boundary=boundary,progress=progress),done)
    def extend(self):
        if self.job is None:self.status.setText(ui('Сначала начните передачу.'));return
        seconds=60*self.minutes.value();job=self.job
        self.work(lambda boundary,progress:P.extend(job,seconds),lambda v:self.status.setText(ui('Продление сохранено. Осталось ')+str(round(max(0,v['limit_seconds']-v['spent_seconds']),1))+ui(' с.')))
    def request_pause(self):
        if self.task:self.task.stop.set();self.pause.setEnabled(False);self.age()
    def request_cancel(self):
        if self.task:self.task.intent='CANCELLED';self.task.stop.set();self.pause.setEnabled(False);self.cancel_button.setEnabled(False);self.age()
    def intake(self):
        path=QFileDialog.getOpenFileName(self,ui('Пакет эксперимента'),str(self.root.parent),'ZIP (*.zip)')[0]
        if not path:return
        destination=QFileDialog.getSaveFileName(self,ui('Имя новой папки для снимка'),str(self.root.parent/'imported-experiment'),ui('Папка (*)'))[0]
        if not destination:return
        def done(value):self.received=value;self.open_button.setEnabled(True);self.status.setText(ui('Проверенный снимок открыт без сервера: ')+str(value))
        self.job=Path(str(Path(destination).absolute())+'.intake-work');seconds=60*self.minutes.value()
        self.work(lambda boundary,progress:isolated('INTAKE',path=path,destination=destination,seconds=seconds,job=self.job,boundary=boundary,progress=progress),done)
    def open_received(self):
        if self.received is not None:self.openRoot.emit(str(self.received))
    def closeEvent(self,event):
        if self.task:self.status.setText(ui('Сначала нажмите «Пауза» и дождитесь сохранения точки продолжения.'));event.ignore()
        else:event.accept()
    def reject(self):
        if not self.task:super().reject()
    def busy(self):return self.task is not None
