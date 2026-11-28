"""S14 batch lifecycle. Slow validation/export runs outside the GUI thread."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

from pathlib import Path
import html
import json
import time
from PySide6.QtCore import Qt,QThread,Signal,QTimer,QStandardPaths
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from PySide6 import QtWidgets
from .qt_text import text_value, QDialog, QLabel, QPushButton, QSpinBox, QFileDialog, QTableWidgetItem, QTabWidget, QPlainTextEdit, QTextBrowser, QComboBox

from . import research_queue as api,research_queue_artifacts as artifacts,grouped_run as group
from .experiment_ui import table
from .grouped_ui import ArtifactTask
from .process import execute_worker

NAMES=dict(PENDING=ui('Ожидает'),RUNNING=ui('Выполняется'),PAUSED=ui('Пауза подтверждена'),CANCELLED=ui('Отменено'),
    TIME_LIMIT=ui('Срок исчерпан'),FAILED=ui('Ошибка'),COMPLETE=ui('Выбранный пакет завершён'),PLANNING_ONLY=ui('Только план'),
    RECOVERY_REQUIRED=ui('Нужна сверка checkpoint'),NOT_SELECTED=ui('Не выбрано'),BLOCKED=ui('Заблокировано'),
    ENGINEERING_MODEL_FROZEN=ui('Тестовая модель сохранена'))


class QueueTask(QThread):
    failed=Signal(object)
    def __init__(self,python,root,parent=None,*,intent='RUN'):
        super().__init__(parent);self.python,self.root,self.intent=python,Path(root),intent
    def run(self):
        try:
            api.control(self.root,self.intent)
            plan=group.read(self.root/'study.json')
            execute_worker(self.python,dict(operation='research_queue',study_directory=str(self.root)),
                self.root/'queue-transport',timeout=plan['wall_seconds']+30)
        except Exception as error:self.failed.emit(error)


class ResearchQueueDialog(QDialog):
    busyChanged=Signal(bool)

    def __init__(self,parent_plan,parent_data,context,parent=None):
        super().__init__(parent)
        self.parent_plan,self.parent_data,self.context=Path(parent_plan),parent_data,context
        self.root=self.snapshot_root=self.output=self.previous_root=self.task=None
        self.plan=self.state=None;self.mode='DRAFT';self.busy=self.artifact_busy=self.close_pending=False
        self.source_valid=True;self.can_execute=False;self._head=None;self._drawing=False;self._rows=[]
        self._child_states={};self._child_dialogs=[]
        self.setWindowTitle(ui('Пакет исследования · T53'));self.resize(1360,900)
        layout=QVBoxLayout(self)
        note=QLabel(ui('42 комбинации:42 итоговых +84 внутренних обучения по плану. Выбирайте доступный SYN-пакет. '
            'Выполняется одна задача на CPU с низким приоритетом и общим сроком. Научный CHECK закрыт; общий C не меняется.'))
        note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout()
        self.choose=QPushButton(ui('Каталог исследования…'));self.cycles=QSpinBox();self.cycles.setRange(1,4);self.cycles.setValue(2)
        self.minutes=QSpinBox();self.minutes.setRange(1,360);self.minutes.setValue(30);self.minutes.setSuffix(ui(' мин'))
        self.create=QPushButton(ui('Создать очередь'));self.open=QPushButton(ui('Открыть очередь / ZIP…'));self.revise=QPushButton(ui('Новая версия'))
        for w in (self.choose,QLabel(ui('SYN-проходов')),self.cycles,QLabel(ui('Общий бюджет')),self.minutes,self.create,self.open,self.revise):row.addWidget(w)
        layout.addLayout(row)
        self.location=QLabel(ui('Новый отдельный каталог. Исходные проекты, планы и модели сохраняются.'))
        self.location.setWordWrap(True);self.location.setTextFormat(Qt.PlainText);layout.addWidget(self.location)
        row=QHBoxLayout()
        self.select_all=QPushButton(ui('Выбрать доступные'));self.select_none=QPushButton(ui('Снять выбор'))
        self.run=QPushButton(ui('Запустить выбранные'));self.pause=QPushButton(ui('Пауза'));self.cancel=QPushButton(ui('Отменить очередь'))
        self.freeze=QPushButton(ui('Сохранить снимок'));self.export=QPushButton(ui('Экспорт ZIP…'))
        for w in (self.select_all,self.select_none,self.run,self.pause,self.cancel,self.freeze,self.export):row.addWidget(w)
        layout.addLayout(row)
        self.summary=QLabel('');self.summary.setWordWrap(True);self.summary.setStyleSheet('background:#e5edf8;padding:12px');layout.addWidget(self.summary)
        self.action_note=QLabel('');self.action_note.setTextFormat(Qt.PlainText);self.action_note.setWordWrap(True);layout.addWidget(self.action_note)
        row=QHBoxLayout();self.filter=QComboBox()
        self.filter.addItems([ui('Весь дизайн ·42'),ui('Выбранный пакет'),ui('Сохранённые модели'),ui('Блокировки и ошибки')])
        self.visible_count=QLabel('42/42');row.addWidget(QLabel(ui('Показать')));row.addWidget(self.filter);row.addWidget(self.visible_count);row.addStretch();layout.addLayout(row)
        self.matrix=table([ui('В пакет'),ui('Сценарий'),ui('Канал'),ui('Состояние'),ui('Траекторий'),'Checkpoint',ui('Причина / фаза')])
        layout.addWidget(self.matrix,2)
        row=QHBoxLayout();self.snapshots=QComboBox();self.snapshots.setMinimumWidth(360)
        self.open_cell=QPushButton(ui('Отчёт выбранной модели'))
        row.addWidget(QLabel(ui('Сохранённый снимок')));row.addWidget(self.snapshots,1);row.addWidget(self.open_cell);layout.addLayout(row)
        self.report_scope=QLabel(ui('Снимок ещё не выбран. Таблица сохраняет весь дизайн42.'));self.report_scope.setWordWrap(True);layout.addWidget(self.report_scope)
        self.views=QTabWidget();self.info=QTextBrowser();self.info.setOpenExternalLinks(False)
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True)
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False)
        self.views.addTab(self.info,ui('Выбранная комбинация'));self.views.addTab(self.report,ui('Снимок / отчёт модели'))
        self.views.addTab(self.detail,ui('Технические сведения'));layout.addWidget(self.views,1)
        self.transfer=QPushButton(ui('Оценка переноса сохранённых моделей · T54'))
        self.research_report=QPushButton(ui('Отчёт исследования · T55 · E21–E31'))
        row=QHBoxLayout();row.addWidget(self.transfer);row.addWidget(self.research_report);layout.addLayout(row)
        self.transfer.clicked.connect(self.show_transfer)
        self.research_report.clicked.connect(self.show_research_report)
        self.choose.clicked.connect(self.choose_output);self.create.clicked.connect(self.create_study);self.open.clicked.connect(self.open_existing)
        self.revise.clicked.connect(self.new_revision);self.select_all.clicked.connect(lambda:self.select_available(True))
        self.select_none.clicked.connect(lambda:self.select_available(False));self.run.clicked.connect(self.execute)
        self.pause.clicked.connect(lambda:self.control('PAUSE'));self.cancel.clicked.connect(lambda:self.control('CANCEL'))
        self.freeze.clicked.connect(self.save_snapshot);self.export.clicked.connect(self.save_zip);self.open_cell.clicked.connect(self.show_cell)
        self.snapshots.currentIndexChanged.connect(self.show_snapshot);self.matrix.itemChanged.connect(lambda *_:self.refresh() if not self._drawing else None)
        self.filter.currentIndexChanged.connect(self.apply_filter)
        self.matrix.currentCellChanged.connect(lambda *_:self.update_buttons())
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.refresh);self.timer.start()
        for button in self.findChildren(QtWidgets.QPushButton):button.setAutoDefault(False);button.setDefault(False)
        self.draw(api.design(parent_data,[]));self.refresh()

    @property
    def child_busy(self):return any(self._child_states.values())

    def bind_child(self,dialog):
        self._child_dialogs.append(dialog);self._child_states[dialog]=False
        def changed(value):
            self._child_states[dialog]=value;self.update_buttons();self.busyChanged.emit(self.busy or self.child_busy)
            if self.close_pending and not self.busy and not self.child_busy:QTimer.singleShot(0,self.close)
        def finished(*_):
            self._child_states.pop(dialog,None)
            if dialog in self._child_dialogs:self._child_dialogs.remove(dialog)
            self.update_buttons();self.busyChanged.emit(self.busy or self.child_busy)
            if self.close_pending and not self.busy and not self.child_busy:QTimer.singleShot(0,self.close)
        dialog.busyChanged.connect(changed);dialog.finished.connect(finished)

    def checked(self):
        return [self.matrix.item(i,0).data(Qt.UserRole) for i in range(self.matrix.rowCount()) if self.matrix.item(i,0).checkState()==Qt.Checked]

    def draw(self,rows):
        self._drawing=True;self.matrix.setRowCount(len(rows))
        for i,row in enumerate(rows):
            item=QTableWidgetItem('');item.setData(Qt.UserRole,row['key']);item.setCheckState(Qt.Checked if row['selected'] else Qt.Unchecked)
            item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|(Qt.ItemIsUserCheckable if self.mode=='DRAFT' and row['executable'] else Qt.NoItemFlags))
            self.matrix.setItem(i,0,item)
            model=row.get('model') or {};state=row.get('state',('PENDING' if row['selected'] else 'NOT_SELECTED') if row['executable'] else 'BLOCKED')
            target={'488_soma':'AF488 · сомы','647_soma':'AF647 · сомы','DAPI_nucleus':'DAPI · ядра'}[row['target']]
            values=[row['scenario_id'],target,NAMES.get(state,state),str(row.get('completed_trajectories',0))+'/3',
                (model.get('weights_sha256') or row.get('checkpoint_generation') or '')[:12] or '—',
                join_text('; ', (row['reasons'])) or row.get('error') or row.get('phase') or '—']
            for j,v in enumerate(values,1):self.matrix.setItem(i,j,QTableWidgetItem(text_value(v)))
        self._rows=rows;self._drawing=False;self.apply_filter()

    def apply_filter(self):
        mode=self.filter.currentIndex();visible=[]
        for i,row in enumerate(self._rows):
            selected=self.matrix.item(i,0).checkState()==Qt.Checked
            keep=(mode==0 or mode==1 and selected or mode==2 and row.get('model') is not None or
                mode==3 and (not row['executable'] or row.get('state') in ('BLOCKED','FAILED','TIME_LIMIT')))
            self.matrix.setRowHidden(i,not keep)
            if keep:visible.append(i)
        self.visible_count.setText(ui('Показано {0}/42 · полный дизайн сохраняется', (len(visible))))
        if visible and (self.matrix.currentRow()<0 or self.matrix.isRowHidden(self.matrix.currentRow())):
            self.matrix.setCurrentCell(visible[0],1)
        self.update_buttons()

    def choose_output(self):
        value=QFileDialog.getExistingDirectory(self,ui('Отдельный каталог исследовательских очередей'))
        if value:self.output=Path(value);self.location.setText(str(self.output));self.update_buttons()

    def select_available(self,selected):
        if self.mode!='DRAFT' or self.busy:return
        self._drawing=True
        for i,row in enumerate(api.design(self.parent_data,[])):
            self.matrix.item(i,0).setCheckState(Qt.Checked if selected and row['executable'] else Qt.Unchecked)
        self._drawing=False;self.refresh()

    def _busy(self,value,artifact=False):
        self.busy,self.artifact_busy=value,artifact if value else False
        self.busyChanged.emit(value or self.child_busy);self.update_buttons()

    def _artifact(self,fn,accept):
        if self.busy:return
        self.action_note.setText(ui('Проверка и сохранение файлов…'));self._busy(True,True)
        task=ArtifactTask(fn,self);self.task=task
        def done():
            self.task=None;self._busy(False)
            if task.error is not None:self.failed(task.error)
            else:
                self.action_note.clear()
                try:accept(task.value)
                except Exception as error:self.failed(error)
            task.deleteLater();self.refresh()
            if self.close_pending:self.close()
        task.finished.connect(done);task.start()

    def create_study(self):
        if self.output is None or self.mode!='DRAFT':return
        selected=self.checked();output=self.output;cycles=self.cycles.value();seconds=self.minutes.value()*60
        previous=self.previous_root;parent=self.parent_plan
        def create():
            root=(api.new_revision(previous,output,selected,cycles=cycles,wall_seconds=seconds) if previous else
                  api.create_study(parent,output,selected,cycles=cycles,wall_seconds=seconds))
            return root,api.validate_study(root)
        self._artifact(create,self.accept_study)

    def accept_study(self,value):
        root,(plan,parent,state)=value
        self.root=Path(root);self.parent_plan=self.root/'bound_plan';self.parent_data=parent
        self.plan,self.state=plan,state;self.mode='STUDY';self.source_valid=True;self.snapshot_root=None;self.previous_root=None
        self.cycles.setValue(plan['cycles']);self.minutes.setValue(max(1,plan['wall_seconds']//60))
        self.can_execute=plan['code']==api.code_hashes();self._head=None
        self.report.clear();self.report_scope.setText(ui('Таблица: текущее исследование. Выберите или сохраните отдельный снимок для отчёта и ZIP.'));self.fill_snapshots();self.refresh()
        if not self.can_execute:self.action_note.setText(ui('Исполнитель обновлён. Прежняя очередь доступна для чтения; для запуска создайте «Новую версию». План, модели и история сохраняются.'))
        self.filter.setCurrentIndex(1 if plan['selected'] else 0)

    def execute(self):
        if self.busy or self.root is None or not self.run.isEnabled():return
        self.launch('RUN')

    def launch(self,intent):
        try:
            if intent=='CANCEL':
                import sys
                python=sys.executable
            else:python=self.context()
            self.action_note.clear();self._busy(True)
            self.task=QueueTask(python,self.root,self,intent=intent);self.task.failed.connect(self.failed);self.task.finished.connect(self.settled);self.task.start()
        except Exception as error:self._busy(False);self.failed(error)

    def settled(self):
        task,self.task=self.task,None;self._busy(False)
        if task:task.deleteLater()
        self._head=None;self.refresh()
        if self.source_valid and self.state is not None:
            notes={'PAUSED':ui('Пауза подтверждена. Состояние сохранено; можно продолжить тот же запуск или отменить очередь.'),
                'CANCELLED':ui('Отмена подтверждена. Готовые модели и контрольные точки сохранены. Для нового запуска создайте новую версию.'),
                'COMPLETE':ui('Выбранный пакет завершён. Сохраните снимок, чтобы открыть общий отчёт и экспортировать ZIP.'),
                'TIME_LIMIT':ui('Общий срок исчерпан. Результаты сохранены; продолжение этой версии запрещено.')}
            if self.state['state'] in notes:self.action_note.setText(notes[self.state['state']])
        if self.close_pending:self.close()

    def control(self,intent):
        if self.root is None:return
        try:
            api.control(self.root,intent)
            self.action_note.setText((ui('Пауза') if intent=='PAUSE' else ui('Отмена'))+ui(' запрошена. Ожидаем подтверждения child и сохранения состояния.'))
            if intent=='CANCEL' and not self.busy:self.launch('CANCEL')
        except Exception as error:self.failed(error)

    def failed(self,error):
        self.action_note.setText(ui('Операция не выполнена · ')+getattr(error,'code',type(error).__name__)+' · '+diagnostic(error))

    def refresh(self):
        if self.mode=='DRAFT':
            self._drawing=True
            for i,row in enumerate(self._rows):
                row['selected']=self.matrix.item(i,0).checkState()==Qt.Checked
                row['state']=('PENDING' if row['selected'] else 'NOT_SELECTED') if row['executable'] else 'BLOCKED'
                self.matrix.item(i,3).setText(NAMES[row['state']])
            self._drawing=False
            self.summary.setText(ui('Выбрано {0}/42 · план:42 итоговых +84 внутренних · выполнено0 · ETA не измерено · CHECK закрыт', (len(self.checked()))))
            self.apply_filter()
        elif self.root is not None:
            try:
                head=group.read(self.root/'head.json')
                if head!=self._head:
                    self.state=api.read_state(self.root,head);self._head=head
                    rows=[]
                    for c in self.plan['cells']:
                        saved=self.state['cells'][c['key']];model=saved['model']
                        rows.append(dict(c,**saved,completed_trajectories=3 if model else sum(saved.get('updates',{}).get(k,0)>=self.plan['cycles'] for k in ('INNER_A_TO_B','INNER_B_TO_A'))))
                    self.draw(rows)
                    self.detail.setPlainText(json.dumps(self.state,ensure_ascii=False,indent=2))
                count=sum(c['model'] is not None for c in self.state['cells'].values())
                trajectories=sum(r.get('completed_trajectories',0) for r in self._rows)
                intent=group.read(self.root/'control.json')['intent']
                suffix=' · '+intent+ui(' запрошена') if self.busy and intent!='RUN' else ''
                label=ui('Запуск выбранного пакета') if self.busy and not self.artifact_busy and self.state['state']=='PENDING' else NAMES[self.state['state']]
                self.summary.setText(label+suffix+ui(' · моделей {0}/42 · выбрано {1} · выполнено траекторий {2}, полный план126 · бюджет:ещё {3}с · ETA неизвестно · CHECK закрыт',
                    (count), (len(self.plan['selected'])), (trajectories), (max(0, int(self.plan['deadline_unix'] - time.time())))))
                self.location.setText(ui('Исследование ')+self.plan['id']+' · '+str(self.root))
            except Exception as error:
                self.source_valid=False;self.report.clear();self.failed(error)
        self.update_buttons()

    def update_buttons(self):
        idle=not self.busy and not self.child_busy;draft=self.mode=='DRAFT'
        for w in (self.choose,self.cycles,self.minutes,self.select_all,self.select_none):w.setEnabled(idle and draft)
        self.create.setEnabled(idle and draft and self.output is not None)
        self.open.setEnabled(idle);self.matrix.setEnabled(idle)
        self.revise.setEnabled(idle and self.root is not None and self.source_valid and self.state['state']!='RUNNING')
        executable=self.plan is not None and any(c['selected'] and c['executable'] for c in self.plan['cells'])
        allowed=self.state is not None and self.state['state'] in ('PENDING','PAUSED','RUNNING','RECOVERY_REQUIRED')
        intent=group.read(self.root/'control.json')['intent'] if self.root is not None and self.source_valid else 'RUN'
        self.run.setEnabled(idle and self.root is not None and self.source_valid and self.context is not None and self.can_execute and executable and allowed and intent!='CANCEL' and time.time()<self.plan['deadline_unix'])
        self.run.setText(ui('Продолжить ту же очередь') if self.state is not None and self.state['state'] in ('PAUSED','RUNNING','RECOVERY_REQUIRED') else ui('Запустить выбранные'))
        self.pause.setEnabled(self.busy and not self.child_busy and not self.artifact_busy and intent=='RUN')
        idle_cancel=idle and self.root is not None and self.source_valid and executable and allowed and self.can_execute
        self.cancel.setEnabled(not self.child_busy and (self.busy and not self.artifact_busy or idle_cancel))
        self.cancel.setText(ui('Подтвердить отмену') if idle_cancel and intent=='CANCEL' else ui('Отменить очередь'))
        self.freeze.setEnabled(idle and self.root is not None and self.source_valid)
        self.export.setEnabled(idle and self.snapshot_root is not None and self.source_valid)
        self.snapshots.setEnabled(idle)
        index=self.matrix.currentRow();has_model=False
        if index>=0 and not self.matrix.isRowHidden(index):
            if self.root is not None and self.state is not None:has_model=self.state['cells'][self.plan['cells'][index]['key']]['model'] is not None
            elif self.mode=='SNAPSHOT':has_model=self.snapshot_data['rows'][index]['model'] is not None
        self.open_cell.setEnabled(idle and self.source_valid and has_model)
        self.transfer.setEnabled(idle and self.source_valid and self.snapshot_root is not None)
        self.research_report.setEnabled(idle and self.source_valid and self.snapshot_root is not None)
        self.research_report.setToolTip(ui('Открыть отчёт из выбранного frozen снимка T53, без новых расчётов.') if self.snapshot_root else ui('Сначала сохраните или откройте снимок очереди.'))
        self.show_details(index)

    def show_transfer(self):
        if not self.transfer.isEnabled():return
        from .transfer_ui import TransferDialog
        dialog=TransferDialog(self.snapshot_root,self.context,self);dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.bind_child(dialog)
        self._transfer_dialog=dialog;dialog.setModal(True);dialog.show()

    def show_research_report(self):
        if not self.research_report.isEnabled():return
        from .research_report_ui import ResearchReportDialog
        dialog=ResearchReportDialog(parent=self);self.bind_child(dialog)
        self._report_dialog=dialog;dialog.setModal(True);dialog.show();dialog.load_input(self.snapshot_root)

    def show_details(self,index):
        if index<0 or index>=len(self._rows) or self.matrix.isRowHidden(index):
            self.info.clear();self._info_text=None;return
        row=self._rows[index];escape=lambda v:html.escape(str(v))
        model=row.get('model') or {};state=row.get('state',('PENDING' if row['selected'] else 'NOT_SELECTED') if row['executable'] else 'BLOCKED')
        updates=row.get('updates',{});checkpoint=row.get('checkpoint_generation')
        update_text=(ui('Счётчики не включены в переносимую сводку') if self.mode=='SNAPSHOT' and 'updates' not in row else
            join_text(' / ', (str(updates.get(k,0)) for k in ('INNER_A_TO_B','INNER_B_TO_A','FINAL_OUTER'))))
        checkpoint_text=checkpoint or (ui('Нет в переносимом снимке; продолжение недоступно') if self.mode=='SNAPSHOT' else ui('Ещё не сохранён'))
        lines=[(ui('Состояние'),NAMES.get(state,state)),(ui('В выбранном пакете'),ui('Да') if row['selected'] else ui('Нет')),
            (ui('Разрешённые TRAIN'),join_text(', ', (row['train_cells'])) or ui('Нет')),
            (ui('Исключённые проекты'),join_text(', ', (row['excluded_cells'])) or ui('Нет')),
            (ui('Исходный запуск'),row.get('run_id') or ui('Ещё не создан')),
            (ui('Обновления inner A / inner B / final'),update_text),
            ('Checkpoint',checkpoint_text),
            (ui('Веса итоговой модели'),model.get('weights_sha256') or ui('Итоговой модели нет')),
            (ui('Выбор дозы'),model.get('selection_state') or ui('Не выполнен')),
            (ui('Причина / фаза'),join_text('; ', (row['reasons'])) or row.get('error') or row.get('phase') or
                (ui('Модель сохранена; научная квалификация не выполнена') if model else ui('Ожидает запуска')))]
        text='<h3>'+escape(row['scenario_id']+' · '+row['target'])+'</h3><table>'+join_text('', (
            '<tr><td><b>'+escape(k)+'</b></td><td>'+escape(v)+'</td></tr>' for k,v in lines))+'</table>'
        text+=ui('<p>Только SYN: человеческая разметка не создаётся. CHECK закрыт; модель C не изменяется. Полный дизайн: 42 комбинации / 126 траекторий.</p>')
        if text!=getattr(self,'_info_text',None):self.info.setHtml(text);self._info_text=text

    def new_revision(self):
        if not self.revise.isEnabled():return
        self.previous_root=self.root;self.parent_plan=self.root/'bound_plan';self.root=None
        self.mode='DRAFT';self.output=None;self.plan=self.state=None;self.snapshot_root=None;self._head=None
        self.location.setText(ui('Новая версия исследования: выберите отдельный каталог.'))
        self.report.clear();self.report_scope.setText(ui('Новая версия: снимок ещё не сохранён.'));self.detail.clear();self.snapshots.clear();self.filter.setCurrentIndex(0);self.draw(api.design(self.parent_data,[]))
        self.action_note.setText(ui('Новая версия: прежние план, UUID, модели и история сохраняются. Выберите пакет и отдельный каталог.'))
        self.refresh()

    def clear_source(self):
        self.root=self.snapshot_root=self.plan=self.state=None;self.source_valid=False;self.mode='UNAVAILABLE'
        self.summary.setText(ui('Источник недоступен. Откройте очередь или сохранённый снимок.'))
        self.report.clear();self.report_scope.setText(ui('Нет открытого снимка.'));self.detail.clear();self._rows=[];self.matrix.setRowCount(0);self.snapshots.clear();self.apply_filter();self.update_buttons()

    def open_existing(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Очередь или снимок'),'', ui('Исследование (study.json manifest.json *.zip)'))
        if not name:return
        def load():
            source=Path(name)
            if source.suffix.lower()=='.zip':
                cache=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-research-freezes'
                root=artifacts.import_freeze(source,cache);return 'SNAPSHOT',root,artifacts.validate_freeze(root)
            root=source.parent
            if source.name=='manifest.json':return 'SNAPSHOT',root,artifacts.validate_freeze(root)
            return 'STUDY',root,api.validate_study(root)
        def accept(value):
            kind,root,data=value
            if kind=='STUDY':self.accept_study((root,data))
            else:self.accept_snapshot(root,data)
        self._artifact(load,accept)

    def accept_snapshot(self,root,data):
        self.mode='SNAPSHOT';self.root=None;self.state=None;self.can_execute=False;self.snapshot_root=Path(root);self.snapshot_data=data;self.source_valid=True
        self.plan=group.read(Path(root)/'study.json');self.parent_plan=Path(root)/'bound_plan'
        self.cycles.setValue(self.plan['cycles']);self.minutes.setValue(max(1,self.plan['wall_seconds']//60))
        self.summary.setText(ui('Только чтение · {0}/42 тестовых моделей · выполнено {1}, полный план126 траекторий · CHECK закрыт · resume из ZIP недоступен',
                                 (data['barrier']['engineering_models_frozen']), (data['actual_completed_trajectories'])))
        self.report_scope.setText(ui('Таблица, отчёт и ZIP: открытый неизменяемый снимок ')+Path(root).name[:12]+ui('. Продолжение из ZIP недоступно.'))
        self.location.setText(str(root));self.draw(data['rows']);self.report.setHtml((Path(root)/'report.html').read_text())
        self.filter.setCurrentIndex(1 if data['selected_cells'] else 0)
        self.detail.setPlainText(json.dumps(data,ensure_ascii=False,indent=2));self.views.setCurrentIndex(1)
        self.snapshots.blockSignals(True);self.snapshots.clear();self.snapshots.addItem(ui('Снимок · ')+data['study_id'][:8],str(root));self.snapshots.blockSignals(False)
        self.update_buttons()

    def fill_snapshots(self):
        self.snapshots.blockSignals(True);self.snapshots.clear();self.snapshots.addItem(ui('Выберите сохранённый снимок'),None)
        for path in sorted((self.root/'freezes').glob('*/manifest.json')):
            if not path.parent.name.startswith('.'):self.snapshots.addItem(path.parent.name[:12],str(path.parent))
        self.snapshots.blockSignals(False)

    def save_snapshot(self):
        root=self.root
        def save():
            frozen=artifacts.freeze_study(root);return frozen,artifacts.validate_freeze(frozen)
        def accept(value):
            frozen,data=value;self.snapshot_root=frozen;self.fill_snapshots()
            self.snapshots.blockSignals(True);self.snapshots.setCurrentIndex(self.snapshots.findData(str(frozen)));self.snapshots.blockSignals(False)
            self.report.setHtml((frozen/'report.html').read_text());self.views.setCurrentIndex(1)
            self.report_scope.setText(ui('Таблица: текущее исследование. Отчёт и ZIP: снимок ')+frozen.name[:12]+ui(' · моделей {0}/42.', (data['barrier']['engineering_models_frozen'])))
            self.filter.setCurrentIndex(1 if data['selected_cells'] else 0)
            self.action_note.setText(ui('Неизменяемый снимок сохранён · ')+frozen.name+ui(' · CHECK закрыт'))
        self._artifact(save,accept)

    def show_snapshot(self):
        path=self.snapshots.currentData()
        if self.busy or not path:return
        def accept(data):
            self.snapshot_root=Path(path);self.report.setHtml((Path(path)/'report.html').read_text());self.views.setCurrentIndex(1)
            self.report_scope.setText(ui('Таблица: текущее исследование. Отчёт и ZIP: снимок ')+Path(path).name[:12]+ui(' · моделей {0}/42. Он сохраняет свой состав.', (data['barrier']['engineering_models_frozen'])))
        self._artifact(lambda:artifacts.validate_freeze(path),accept)

    def save_zip(self):
        if self.snapshot_root is None:return
        name,_=QFileDialog.getSaveFileName(self,ui('Экспорт снимка очереди'),'research-freeze.zip','ZIP (*.zip)')
        if name:
            root=self.snapshot_root
            def accept(value):self.action_note.setText(ui('ZIP сохранён · ')+str(value['path'])+' · SHA256 '+value['sha256'])
            self._artifact(lambda:artifacts.export_freeze(root,name),accept)

    def show_cell(self):
        index=self.matrix.currentRow()
        if index<0 or not self.open_cell.isEnabled():return
        def load():
            if self.root is not None:
                cell=self.plan['cells'][index];child=api.child_root(self.root,cell);api.verified_model(self.root,cell,child)
            else:
                row=self.snapshot_data['rows'][index];artifacts.validate_freeze(self.snapshot_root)
                cache=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-research-models'
                child=group.import_result(self.snapshot_root/row['model_zip']['path'],cache)
            return (child/'result/report.html').read_text()
        def accept(text):
            self.report.setHtml(text);self.views.setCurrentIndex(1)
            self.action_note.setText(ui('Отчёт одной комбинации T52. Полный дизайн42 и общий барьер показаны в снимке очереди T53.'))
            self.report_scope.setText(ui('Показан отчёт одной модели. Экспорт ZIP относится к выбранному снимку T53, а не к этой странице.'))
        self._artifact(load,accept)

    def request_close(self):
        self.close_pending=True
        for dialog in list(self._child_dialogs):dialog.close()
        if self.busy and not self.artifact_busy:self.control('PAUSE')

    def closeEvent(self,event):
        if self.busy or self.child_busy:self.request_close();event.ignore();return
        for dialog in list(self._child_dialogs):dialog.close()
        self.timer.stop();super().closeEvent(event)
