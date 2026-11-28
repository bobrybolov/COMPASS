"""Local full-dataset application with explicit CHECK admission."""

from .ui_text import ui, diagnostic
from pathlib import Path
import sys
import time

from PySide6.QtCore import Qt,QProcess,QProcessEnvironment,QTimer,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QLabel, QListWidget, QListWidgetItem, QProgressBar, QSpinBox, QLineEdit, QComboBox, QMessageBox

from . import experiment_local_application as Local
from .adaptive_ui import Task
from .analysis_contracts import check_binding
from .experiment_onboarding_ui import LABELS, label
from .experiment_question_ui import fill,table
from .experiment_transfer_ui import button
from .learning_ui import NAMES,keep_dialog
from .remote_contracts import require
from .route_layout import fit_available

CAPTIONS=dict(LABELS,READY=ui('Предпросмотр'),WAIT_INPUTS=ui('Ожидаются входы'),
              WAIT_REPLAN=ui('Нужно обновить план'),LOCAL_CHECK_FAILED=ui('CHECK не пройден'),
              WAIT_INDEPENDENT_CHECK=ui('Нужен новый независимый CHECK'),
              CHECK_BETWEEN_PROJECT_BIAS=ui('Ошибка межпроектного контраста выше предела'),
              WAIT_EXISTING_APPLICATION=ui('Есть ранее принятое задание'),
              APPLICATION_DISK=ui('Недостаточно места'),WAIT_CHECK_RESULT=ui('Ожидается результат CHECK'),
              APPLICATION_RETURN_CHANGED=ui('Файл результата изменился'),
              APPLICATION_RETURN_INCOMPLETE=ui('Возврат неполон'),
              APPLICATION_RETURN_BINDING=ui('Результат относится к другому полю'),
              APPLICATION_RUNTIME_CHANGED=ui('Изменилась вычислительная среда'),
              PROJECT_DATABASE_READ_FAILED=ui('База проекта недоступна'))


class LocalDatasetDialog(QDialog):
    summaryBound=Signal()

    def __init__(self,root,member_snapshot,parent=None,*,selected=(),addressed_preview=None):
        super().__init__(parent)
        self.root=Path(root).resolve()
        self.addressed=Local._requested(addressed_preview['plan']) if addressed_preview else None
        self.addressed_id=addressed_preview['plan']['id'] if addressed_preview else None
        if addressed_preview:
            selected=addressed_preview['plan']['projects']
        self.task=None
        self.work=None
        self.shown=None
        self.data=None
        self.budget=None
        self.stamp=None
        self.dialogs=[]
        self.visible=[]
        self.setWindowTitle(ui('COMPASS · Локальное применение к недостающим полям') if self.addressed else
                            ui('COMPASS · Локальное применение ко всему датасету'))
        self.setObjectName('localDatasetDialog')
        layout=QVBoxLayout(self)
        self.description=QLabel(ui('Недостающие пары «поле × канал» из полного сравнения · вычисление в Ubuntu')
            if self.addressed else ui('Готовые поканальные выпуски · допуск по CHECK · вычисление в Ubuntu'))
        layout.addWidget(self.description)
        top=QHBoxLayout()
        self.members=QListWidget()
        self.members.setObjectName('localDatasetProjects')
        self.members.setMaximumHeight(115)
        for pid,row in member_snapshot['projects'].items():
            if row['archived']:
                continue
            item=QListWidgetItem(ui('{0} · {1} · {2}', (row['biological_unit_id']), (row['title']), (row['environment'])))
            item.setData(Qt.UserRole,pid)
            item.setCheckState(Qt.Checked if pid in selected else Qt.Unchecked)
            self.members.addItem(item)
        top.addWidget(self.members,1)
        options=QVBoxLayout()
        top.addLayout(options,2)
        line=QHBoxLayout()
        line.addWidget(QLabel(ui('Сохранённый запуск')))
        self.history=QComboBox()
        self.history.setObjectName('localDatasetHistory')
        line.addWidget(self.history,1)
        options.addLayout(line)
        line=QHBoxLayout()
        line.addWidget(QLabel(ui('Лимит и продление, мин')))
        self.minutes=QSpinBox()
        self.minutes.setRange(1,10080)
        self.minutes.setValue(120)
        line.addWidget(self.minutes)
        self.useg=QLineEdit()
        self.useg.setPlaceholderText(ui('Python uSegment3D для выпусков U0'))
        line.addWidget(self.useg,1)
        options.addLayout(line)
        self.preflight=button(options,ui('Проверить состав и допуск'),self.preview,'localDatasetPreview')
        if addressed_preview:
            self.preflight.hide()
        layout.addLayout(top)
        self.summary=QLabel(ui('Выберите проекты или сохранённый запуск.'))
        self.summary.setObjectName('localDatasetSummary')
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        for name,text in [('computed',ui('Вычислено')),('received',ui('Получено')),('verified',ui('Проверено'))]:
            row=QHBoxLayout()
            row.addWidget(QLabel(text))
            progress=QProgressBar()
            progress.setObjectName('localDataset'+name.title())
            row.addWidget(progress,1)
            layout.addLayout(row)
            setattr(self,name,progress)
        self.grid=table([ui('Животное'),ui('Поле'),ui('Канал'),ui('Выпуск / сшивка'),'CHECK',ui('Состояние')])
        self.grid.setObjectName('localDatasetFields')
        layout.addWidget(self.grid,1)
        page=QHBoxLayout()
        page.addWidget(QLabel(ui('Страница')))
        self.page=QSpinBox()
        self.page.setRange(1,1)
        page.addWidget(self.page)
        page.addStretch()
        self.view=button(page,ui('Открыть маски…'),self.open_mask,'localDatasetMasks')
        self.child=button(page,ui('Открыть задание и приём…'),self.open_child,'localDatasetChild')
        self.recheck=button(page,ui('Сверить возврат'),self.reconcile,'localDatasetReconcile')
        self.analysis=button(page,ui('QC и Analysis выбранного проекта…'),self.open_analysis,'localDatasetAnalysis')
        layout.addLayout(page)
        controls=QHBoxLayout()
        self.start=button(controls,ui('Закрепить и применить'),self.start_work,'localDatasetStart')
        self.pause=button(controls,ui('Пауза'),lambda:self.command('PAUSE'),'localDatasetPause')
        self.resume=button(controls,ui('Продолжить'),lambda:self.command('RUN'),'localDatasetResume')
        self.extend=button(controls,ui('Продлить и продолжить'),lambda:self.command('RUN',extend=True),'localDatasetExtend')
        self.stop=button(controls,ui('Отменить'),self.cancel,'localDatasetCancel')
        button(controls,ui('Закрыть'),self.close)
        layout.addLayout(controls)
        self.message=QLabel()
        self.message.setObjectName('localDatasetStatus')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.process=QProcess(self)
        self.process.finished.connect(self.worker_finished)
        self.process.errorOccurred.connect(lambda _:self.error(self.process.errorString()))
        self.process.readyReadStandardError.connect(self.read_error)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(700)
        self.members.itemChanged.connect(self.selection_changed)
        self.history.activated.connect(self.open_saved)
        self.page.valueChanged.connect(self.draw_rows)
        self.grid.currentCellChanged.connect(self.buttons)
        self.list_history()
        if addressed_preview:
            if self.history.count()>1:
                self.history.setCurrentIndex(1)
                self.open_saved()
            else:
                self.show_preview(addressed_preview)
        self.buttons()
        fit_available(self,1120,790)

    def ids(self):
        return [item.data(Qt.UserRole) for i in range(self.members.count())
                if (item:=self.members.item(i)).checkState()==Qt.Checked]

    def background(self,operation,receive):
        if self.task:
            return
        task=Task(operation,self)
        self.task=task
        self.buttons()

        def accept(value):
            try:
                receive(value)
            except Exception as error:
                self.error(error)

        def finish():
            self.task=None
            task.deleteLater()
            self.buttons()

        task.done.connect(accept)
        task.failed.connect(self.error)
        task.finished.connect(finish)
        task.start()

    def error(self,error):
        self.message.setText(diagnostic(error))

    def list_history(self):
        self.history.clear()
        self.history.addItem(ui('Выберите сохранённый запуск'),None)
        for path in Local.workspaces(self.root):
            if not self.addressed_id or path.name==self.addressed_id:
                self.history.addItem(path.name[:12],str(path))
        if self.work:
            self.history.setCurrentIndex(self.history.findData(str(self.work)))

    def selection_changed(self):
        self.shown=None
        self.buttons()

    def active(self):
        return self.process.state()!=QProcess.NotRunning

    def preview(self):
        ids=self.ids()
        self.message.setText(ui('Сверяются допуски CHECK и сохранённые результаты…'))
        self.background(lambda:Local.preview(self.root,ids,addressed=self.addressed),self.show_preview)

    def show_preview(self,value):
        self.shown=value
        self.work=None
        self.budget=None
        self.history.setCurrentIndex(0)
        reserve=value['output_reserve_bytes']
        self.message.setText(ui('Резерв для недостающих файлов W, масок и полей ≈ {0:.2f} ГиБ. Перед запуском D05 проверит фактический объём входов.', (reserve / 1024 ** 3)))
        self.render(value['report'])

    def open_saved(self,*_):
        path=self.history.currentData()
        if not path:
            return
        self.work=Path(path)
        self.shown=None
        self.stamp=None
        self.refresh()

    def refresh(self):
        if not self.work or self.task:
            return
        work=self.work
        def stamp(name):
            path=work/name
            return path.stat().st_mtime_ns if path.exists() else 0
        current=(stamp('report.json'),stamp('budget.json'))
        if current==self.stamp:
            self.buttons()
            return

        def ready(value):
            self.stamp=current
            self.budget,report=value
            self.render(report)

        self.background(lambda:(Local.budget(self.root,work),Local.status(self.root,work)),ready)

    def start_work(self):
        value=self.shown['plan']
        compute=bool(self.shown['report']['counts']['pending'])
        limit=self.minutes.value()*60
        useg=self.useg.text().strip() or None
        env=next(iter(value['projects'].values()))['environment']
        self.message.setText(ui('Закрепляется состав локального запуска…'))

        def go(path):
            self.work=path
            self.shown=None
            self.list_history()
            if compute:
                self.spawn(env)
            else:
                self.stamp=None
                self.message.setText(ui('Сверенный состав сохранён. Можно открыть QC и сводку.'))

        def prepare():
            path=Local.prepare(self.root,value,seconds=limit,useg_python=useg)
            if not compute:
                Local.reconcile(self.root,path)
            return path

        self.background(prepare,go)

    def spawn(self,environment):
        require(not self.active(),'APPLICATION_ALREADY_RUNNING',ui('Локальный обработчик уже выполняется.'))
        python=Path(sys.executable)
        if environment=='REAL':
            python=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
            require(python.is_file(),'APPLICATION_ENVIRONMENT',ui('Нужна установленная локальная среда полного Cellpose.'))
        env=QProcessEnvironment.systemEnvironment()
        for k,v in dict(PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONNOUSERSITE='1',
                        OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2').items():
            if k=='PYTHONPATH' and env.value(k):
                v+= ':'+env.value(k)
            env.insert(k,v)
        self.process.setProcessEnvironment(env)
        self.process.setProgram(str(python))
        self.process.setArguments(['-B','-m','czi_route.experiment_local_application',str(self.root),str(self.work)])
        self.message.setText(ui('Локальный обработчик запущен.'))
        self.process.start()
        self.stamp=None
        self.buttons()

    def read_error(self):
        text=bytes(self.process.readAllStandardError()).decode(errors='replace').strip()
        if text:
            self.message.setText(text.splitlines()[-1])

    def worker_finished(self,exit_code,_):
        self.read_error()
        if exit_code==0:
            self.message.setText(ui('Состояние локального запуска сохранено.'))
        self.stamp=None
        self.refresh()

    def command(self,intent,*,extend=False):
        work=self.work
        seconds=self.minutes.value()*60 if extend else None
        row=self.data['rows'][0]
        def action():
            Local.control(self.root,work,intent,extend_seconds=seconds)
            return Local._work(self.root,work)[1]['projects'][row['project_id']]['environment']
        def done(environment):
            self.stamp=None
            if intent=='RUN':
                self.spawn(environment)
            else:
                self.message.setText(ui('Команда сохранена. Обработчик завершает текущую запись.'))
        self.background(action,done)

    def cancel(self):
        if QMessageBox.question(self,ui('Отменить применение'),ui('Отменить оставшуюся работу этого запуска?'))==QMessageBox.Yes:
            self.command('CANCEL')

    def render(self,value):
        self.data=value
        c=value['counts']
        self.summary.setText(ui('{0} · полей × каналов {1} · принято {2} · из прежних результатов {3} · в ожидании {4}',
                                 (CAPTIONS.get(value['state'], value['state'])), (c['expected']), (c['verified']), (c['reusable']), (c['held'])))
        for name in ('computed','received','verified'):
            bar=getattr(self,name)
            bar.setRange(0,max(1,c['expected']))
            bar.setValue(c[name])
            bar.setFormat(f'{c[name]} / {c["expected"]}')
        if value['issues']:
            self.message.setText(value['issues'][-1]['message'])
        self.page.setMaximum(max(1,(len(value['rows'])+99)//100))
        self.draw_rows()

    def draw_rows(self,*_):
        if not self.data:
            return
        rows=self.data['rows']
        first=100*(self.page.value()-1)
        self.visible=rows[first:first+100]
        fill(self.grid,[(r['biological_unit_id'],r['scene_id'],NAMES[r['target']],
                         (r['release_id'] or '—')[:12]+' / '+(r['method'] or '—'),label(r['check']),
                         CAPTIONS.get(r['reason'] or r['state'],r['reason'] or r['state'])) for r in self.visible])
        self.grid.setColumnWidth(3,145)
        self.grid.setColumnWidth(4,200)
        for i,row in enumerate(self.visible):
            if row.get('detail'):
                self.grid.item(i,5).setToolTip(row['detail'])
        if self.grid.currentRow()<0 and self.visible:
            self.grid.selectRow(0)
        self.buttons()

    def row(self):
        i=self.grid.currentRow()
        return self.visible[i] if 0<=i<len(self.visible) else None

    def buttons(self,*_):
        idle=self.task is None
        active=self.active()
        row=self.row()
        saved=self.budget or {}
        live=bool(self.work and self.data and saved and saved.get('intent')!='CANCEL')
        can_resume=idle and live and not active and self.data and self.data['state'] not in ('COMPLETE','WAIT_REPLAN')
        expired=saved.get('deadline',0)<=time.time()
        self.members.setEnabled(idle and not active and self.addressed is None)
        self.history.setEnabled(idle and not active)
        self.preflight.setEnabled(idle and not active and bool(self.ids()))
        counts=self.shown['report']['counts'] if self.shown else {}
        to_compute=counts.get('pending',0)>0
        self.start.setText(ui('Закрепить и применить') if to_compute or not counts else ui('Закрепить состав'))
        self.start.setEnabled(idle and not active and bool(to_compute or counts.get('verified')))
        self.pause.setEnabled(idle and active and saved.get('intent')!='PAUSE')
        self.resume.setEnabled(bool(can_resume and not expired))
        self.extend.setEnabled(bool(can_resume and expired))
        self.stop.setEnabled(idle and live and (active or self.data['state'] not in ('COMPLETE','CANCELLED')))
        self.view.setEnabled(bool(idle and row and row['state']=='VERIFIED'))
        self.child.setEnabled(bool(idle and row and row['run'] in (self.data or {}).get('runs',{})))
        self.recheck.setEnabled(bool(idle and self.work and not active))
        self.analysis.setEnabled(bool(idle and self.work and not active and row and
            any(r['project_id']==row['project_id'] and r['state']=='VERIFIED' for r in self.data['rows'])))

    def open_child(self):
        from .learning_application_ui import Monitor
        run=self.data['runs'][self.row()['run']]
        monitor=keep_dialog(self.dialogs,Monitor(run['path'],self))
        monitor.localAccepted.connect(self.reconcile)
        monitor.show()

    def reconcile(self):
        work=self.work
        if work and not self.active():
            self.background(lambda:Local.reconcile(self.root,work),self.render)

    def open_mask(self):
        from .learning_viewer import Viewer,load_rows
        row=self.row()
        unit=self.data['units'][row['unit_key']]
        def load():
            for ref in unit['closure']:
                check_binding(ref)
            path=Path(unit['result']['path'])
            root=path.parents[2]
            entry=dict(unit_file=str(path.relative_to(root)),scene_id=row['scene_id'],
                       target=row['target'],biological_unit_id=row['biological_unit_id'])
            return root,[entry],load_rows(root,[entry])
        def show(value):
            root,rows,prepared=value
            keep_dialog(self.dialogs,Viewer(root,rows,self,prepared=prepared)).show()
        self.background(load,show)

    def open_analysis(self):
        from .project_analysis_ui import ProjectAnalysisDialog
        pid=self.row()['project_id']
        work=self.work
        def show(path):
            dialog=keep_dialog(self.dialogs,ProjectAnalysisDialog(self.root,pid,self,source=path))
            dialog.summaryBound.connect(self.summaryBound.emit)
            dialog.show()
        self.background(lambda:Local.analysis_source(self.root,work,pid),show)

    def closeEvent(self,event):
        if self.task or self.active():
            self.message.setText(ui('Поставьте расчёт на паузу и дождитесь записи текущего результата.'))
            event.ignore()
        else:
            self.timer.stop()
            super().closeEvent(event)

    def reject(self):
        if not self.task and not self.active():
            super().reject()
