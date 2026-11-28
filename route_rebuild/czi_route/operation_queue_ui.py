"""Shared view, explicitly scoped controls. Switching context never cancels work."""

from .ui_text import ui, diagnostic
import json,time
from pathlib import Path
from PySide6.QtCore import QTimer,Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import QDialog, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QTextBrowser, QMessageBox
from .adaptive_ui import Task
from .core import RouteError
from .operation_context import Journal,OperationContext
from .operation_history import read_rows,row_key
from .operation_ui_text import OPERATIONS, PLACES, STATES, caption, problem_text
from .operation_progress_ui import TARGET_NAMES

def state_text(row):
    state=ui('Требуется сверка') if row['state']=='OUTCOME_UNKNOWN' else caption(STATES,row['state'],ui('Неизвестное состояние'))
    workflow=row.get('workflow_state')
    if workflow:
        labels={'PAUSED':ui('пауза'),'COMPLETE':ui('завершён'),'CANCELLED':ui('отменён')}
        shown = labels.get(workflow) if isinstance(workflow,str) else None
        state+=ui(' · цикл: ')+(shown or caption(STATES,workflow,ui('Неизвестное состояние')))
    return state

def remote_control_ready(row):
    client=row.get('_client') if row else None
    return bool(client and not row.get('legacy') and not row.get('snapshot_only')
        and client.online and not getattr(client,'observer',False) and not getattr(client,'readonly',False)
        and time.time()-row.get('_observed_at',0)<15
        and client.expected_server==row.get('server_id') and client.expected_workspace==row.get('workspace_id'))

class OperationQueue(QDialog):
    def __init__(self,router,parent=None):
        super().__init__(parent);self.router=router;self.task=None;self.rows=[];self.resize(1140,720)
        self.setWindowTitle(ui('COMPASS · очередь всех проектов'));self.setAttribute(Qt.WA_DeleteOnClose,True)
        layout=QVBoxLayout(self);self.summary=QLabel(ui('Отдельные project / run / target. Старые результаты не переотправляются.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.table=QTableWidget(0,8);self.table.setHorizontalHeaderLabels([ui('Проект'),ui('Запуск / команда'),ui('Канал'),ui('Операция'),ui('Место'),ui('Состояние'),ui('Вычислено'),ui('Проверено')])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows);self.table.setSelectionMode(QTableWidget.SingleSelection);self.table.setEditTriggers(QTableWidget.NoEditTriggers);layout.addWidget(self.table,2)
        self.selected_summary=QLabel(ui('Выберите задание в очереди.'))
        self.selected_summary.setWordWrap(True)
        self.selected_summary.setTextFormat(Qt.PlainText)
        layout.addWidget(self.selected_summary)
        self.details=QPushButton(ui('Технические сведения о задании'))
        self.details.setCheckable(True)
        layout.addWidget(self.details)
        self.evidence=QTextBrowser();layout.addWidget(self.evidence,1);self.evidence.hide()
        self.details.toggled.connect(self.evidence.setVisible)
        bar=QHBoxLayout();layout.addLayout(bar)
        self.open=QPushButton(ui('Открыть исходный проект'));self.pause=QPushButton(ui('Пауза выбранного запуска'));self.cancel=QPushButton(ui('Отменить выбранный запуск'));self.reconcile=QPushButton(ui('Сверить исходную попытку'))
        for b in (self.open,self.pause,self.cancel,self.reconcile):bar.addWidget(b)
        self.open.clicked.connect(self.open_origin);self.pause.clicked.connect(lambda:self.control('PAUSE'));self.cancel.clicked.connect(lambda:self.control('CANCEL'));self.reconcile.clicked.connect(self.reconcile_selected)
        self._drawing=False;self.draw_timer=QTimer(self);self.draw_timer.timeout.connect(self.draw_chunk)
        self.table.itemSelectionChanged.connect(self.selected_changed);self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(1000);self.refresh()

    def selected(self):
        i=self.table.currentRow();return self.rows[i] if 0<=i<len(self.rows) else None

    def refresh(self):
        if self.task is not None or self._drawing:return
        paths={str(Path(path).resolve()):title for title,path in self.router.project_rows()}
        paths.update({p:w.project.meta('title') for p,w in self.router.windows.items() if w.project})
        registry=self.router.registry
        self.task=Task(lambda:read_rows(paths,registry),self)
        task=self.task;task.done.connect(self.accept_rows);task.failed.connect(lambda e:self.summary.setText(ui('Очередь: ')+diagnostic(e)))
        task.finished.connect(lambda:self.finished_task(task));task.start()

    def finished_task(self,task):
        if self.task is task:self.task=None
        task.deleteLater()

    def accept_rows(self,rows):
        selected=self.selected();key=row_key(selected) if selected else None
        # No server polling: retain exact cached job / source owner.
        for w in list(self.router.windows.values()):
            for dialog in getattr(w,'remote_dialogs',[]):
                for j in dialog.jobs_data:
                    c=j.get('spec',{}).get('operation_context')
                    if not c:continue
                    client=dialog.client
                    fresh=bool(client and client.online and not getattr(dialog,'jobs_cached',False)
                               and time.time()-getattr(dialog,'jobs_observed_at',0)<15)
                    directory=w.project.directory if w.project else w.remote_archive_path
                    if directory is None:continue
                    rows.append(dict(project_title=w.project.meta('title') if w.project else j['project'],directory=str(directory),location='SERVER',server_state=j['state'],state=j['state'] if fresh else 'STALE',snapshot_only=not fresh,server_id=client.expected_server if client else None,workspace_id=client.expected_workspace if client else None,context=c,compute=(j.get('progress') or {}).get('completed'),verified=None,remote_job_id=j['id'],remote_kind=j.get('kind'),error=j.get('error'),_client=dialog.client,_observed_at=getattr(dialog,'jobs_observed_at',0)))
        rows=list({row_key(r):r for r in rows}.values())
        ordered=sorted(rows,key=lambda r:(r['context'].get('project_id') or '',r['context'].get('run_id') or '',r['context'].get('target') or '',r['context'].get('dispatch_key') or r['context']['id']))
        if ordered==self.rows:
            self.selected_changed()
            self.show_count()
            return
        self.rows=ordered
        self.table.blockSignals(True);self.table.setEnabled(False)
        self.table.setCurrentCell(-1,-1);self.table.clearSelection();self.table.setRowCount(len(self.rows))
        self._draw_position=0;self._draw_selected=key;self._drawing=True;self.draw_timer.start(0)

    def draw_chunk(self):
        end=min(self._draw_position+32,len(self.rows))
        for i in range(self._draw_position,end):
            row=self.rows[i];c=row['context']
            values=[row['project_title'],(c.get('run_id') or 'legacy')[:8]+' / '+(c.get('command_id') or '—')[:8],
                    TARGET_NAMES.get(c.get('target'),c.get('target') or ui('все выбранные')),
                    caption(OPERATIONS,c.get('operation'),ui('Неизвестная операция')),
                    caption(PLACES,row['location'],ui('Место выполнения неизвестно')),state_text(row),
                    row.get('compute'),row.get('verified')]
            for j,v in enumerate(values):
                self.table.setItem(i,j,QTableWidgetItem(v if isinstance(v,str) else '—' if v is None else str(v)))
            if self._draw_selected==row_key(row):self.table.selectRow(i)
        self._draw_position=end
        if end==len(self.rows):
            self.draw_timer.stop();self._drawing=False;self.table.blockSignals(False);self.table.setEnabled(True);self.selected_changed()
            self.show_count()

    def show_count(self):
        self.summary.setText(ui('Заданий: ')+str(len(self.rows))+ui('. Серверные строки — последний снимок; устаревшие и legacy доступны для просмотра.'))

    def selected_changed(self):
        row=self.selected();owner=self.owner(row) if row else None
        active=bool(row and not row.get('legacy') and row['context'].get('binding')=='KNOWN' and row['state'] not in ('COMMITTED','SUCCEEDED','FAILED','CANCELLED','STALE','REJECTED'))
        remote=remote_control_ready(row)
        self.open.setEnabled(bool(row));self.reconcile.setEnabled(bool(row and row['location']=='LOCAL' and not row.get('legacy')))
        self.cancel.setEnabled(active and (remote or bool(owner and owner.worker)))
        self.pause.setEnabled(active and (remote or bool(owner and (owner._training_control_directory or owner._application_directory or owner._preparation_control))))
        self.details.setEnabled(bool(row))
        if row:
            summary=state_text(row)
            if row.get('snapshot_only') and row.get('server_state') is not None:
                summary+=ui(' · при последнем опросе: {0}',
                            caption(STATES,row['server_state'],ui('Неизвестное состояние')))
            problem=problem_text(row.get('error'),reason=row.get('reason'))
            if problem:summary+='\n'+problem
            self.selected_summary.setText(summary)
            evidence={key:row[key] for key in ('error','reason') if key in row}
            evidence.update({key:value for key,value in row.items() if key!='_client'})
            source=json.dumps(evidence,ensure_ascii=False,indent=2)
            if self.evidence.toPlainText()!=source:self.evidence.setPlainText(source)
        else:
            self.selected_summary.setText(ui('Выберите задание в очереди.'))
            self.evidence.clear()
            self.details.setChecked(False)

    def owner(self,row):return self.router.windows.get(str(Path(row['directory']).resolve()))

    def open_origin(self):
        row=self.selected()
        if not row:return
        target=self.router.activate_safe(self.router.current,row['directory'])
        if target is None or target.project is None:return
        context=row['context'];op=context.get('operation') or '';run=context.get('run_id')
        if op in ('SYNTHETIC_3D_ROUTE','FULL_CELLPOSE_ROUTE'):
            target.tabs.setCurrentIndex(7);page=target.finetune_page.synthetic
            target.finetune_page.content.setCurrentWidget(page);page.refresh_runs()
            for record in target.project.list('synthetic_route')+target.project.list('full_cellpose_route'):
                if record['id']==run:
                    index=page.runs.findData(record['path'])
                    if index>=0:page.runs.setCurrentIndex(index)
                    break
        else:
            stage=next((stage for prefix,stage in [('IMPORT_CZI',0),('CELLPOSE_SUITABILITY',1),('RANK3',1),('RAW_Z_WINDOW',2),('PREPARE',3),('EXPORT_TRAIN',6),('TRAIN',7),('ENGINEERING',7),('REAL_TRAIN',7),('PROJECT_APPLICATION',8),('MEASUREMENT',9),('PROJECT_REPORT',10)] if op.startswith(prefix)),None)
            if stage is not None:target.tabs.setCurrentIndex(stage)

    def control(self,intent):
        row=self.selected()
        if not row or row.get('legacy') or row.get('snapshot_only') or row['state'] in ('COMMITTED','SUCCEEDED','COMPLETE','FAILED','CANCELLED','STALE','REJECTED'):return
        if QMessageBox.question(self,ui('Только выбранный запуск'),intent+' · '+row['project_title']+' · '+row['context']['run_id']+ui('? Другие проекты продолжают работу.'),QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        try:
            if row['location']=='SERVER':
                if not remote_control_ready(row):raise RouteError('OPERATION_CONTROL_NOT_CONFIRMED',ui('Обновите соединение и подтвердите владельца исходной попытки. Кэш не даёт права управления.'))
                client=row['_client'];id_=row['remote_job_id'];kind=row['remote_kind']
                if self.task:return
                task=Task(lambda:client.batch_control(id_,intent) if kind=='BATCH' else client.control(id_,intent),self);self.task=task
                task.failed.connect(lambda e:self.summary.setText(diagnostic(e)));task.finished.connect(lambda:self.finished_task(task));task.start();return
            owner=self.owner(row)
            if not owner or owner.worker is None:raise RouteError('OPERATION_NOT_ACTIVE',ui('Нет подтверждённого локального worker этой попытки; выполните сверку.'))
            if owner._operation_context['dispatch_key']!=row['context']['dispatch_key']:raise RouteError('OPERATION_CONTEXT_MISMATCH',ui('В окне уже другая попытка.'))
            if intent=='CANCEL':owner.cancel_work()
            elif owner._training_control_directory:
                from .training_runtime import control_run
                control_run(owner._training_control_directory,'PAUSE')
            elif owner._application_directory:owner.application_control({'path':str(owner._application_directory.relative_to(owner.project.directory)),'intent':'PAUSE'})
            elif owner._preparation_control:owner.control_preparation({'record':owner._preparation_control,'intent':'PAUSE'})
        except Exception as e:self.summary.setText(diagnostic(e))

    def reconcile_selected(self):
        row=self.selected()
        if row and row['location']=='LOCAL' and not row.get('legacy') and self.task is None:
            owner=self.owner(row)
            if owner and owner.worker is not None:self.summary.setText(ui('Исходный worker ещё работает в своём проекте. Повторная отправка не требуется.'));return
            task=Task(lambda:Journal(row['directory']).reconcile(OperationContext.read(row['context'])),self);self.task=task
            task.done.connect(lambda r:self.summary.setText(problem_text(r.get('error'),reason=r.get('reason')) or state_text(r)));task.failed.connect(lambda e:self.summary.setText(diagnostic(e)));task.finished.connect(lambda:self.finished_task(task));task.start()

    def closeEvent(self,event):
        self.draw_timer.stop();self._drawing=False
        self.timer.stop()
        if self.task is not None:event.ignore();self.task.finished.connect(self.close);return
        super().closeEvent(event)
