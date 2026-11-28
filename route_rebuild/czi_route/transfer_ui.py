"""T53 snapshot -> T54 inference-only generation -> portable read-only report."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
import html,json,time
from pathlib import Path
from PySide6.QtCore import Signal,QThread,QTimer,QStandardPaths,Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from PySide6 import QtWidgets
from .qt_text import source_text, QDialog, QLabel, QPushButton, QComboBox, QFileDialog, QTextBrowser, QTableWidgetItem, QTabWidget, QPlainTextEdit, QSpinBox
from . import transfer_evaluation as api,grouped_run as group
from .grouped_ui import ArtifactTask
from .process import execute_worker
from .experiment_ui import table
from .core import RouteError,file_hash


def project_metrics_html(value,metric):
    esc=lambda v:html.escape('—' if v is None else str(v))
    sources=value.get('source_rows',[])
    if not sources:
        return ui('<h2>Оценка пока недоступна</h2><p>')+esc(value.get('reason') or ui('Предсказания ещё не выполнены.'))+ui('</p><p>Отсутствие результата не означает AP=0.</p>')
    task=value['task'];lineage=value['lineage']
    rows=[]
    for label,key in [('TP','TP'),('FP','FP'),('FN','FN')]:
        rows.append((label,*[(value[a]['metrics'][metric]['counts'] or {}).get(key) for a in ('base','frozen')]))
    rows.append((metric+ui(' · micro проекта'),*[value[a]['metrics'][metric]['value'] for a in ('base','frozen')]))
    rows.extend([(ui('GT объектов'),*[sum(s[a]['N_GT'] for s in sources) for a in ('base','frozen')]),
                 (ui('Предсказано объектов'),*[sum(s[a]['N_pred'] for s in sources) for a in ('base','frozen')])])
    table=lambda rr:ui('<table border="1" cellspacing="0" cellpadding="5"><tr><th>Показатель</th><th>Base</th><th>Frozen</th></tr>')+join_text('', ('<tr>'+join_text('', ('<td>'+esc(v)+'</td>' for v in r))+'</tr>' for r in rr))+'</table>'
    text='<h2>'+esc(task['test_project_id'])+' · '+esc(task['target'])+'</h2><p>Checkpoint '+esc(lineage['checkpoint_sha256'][:16])+'… · '+esc(task['scenario_id'])+'</p>'
    text+=ui('<p>Только SYN; научный CHECK закрыт. Число проектов не увеличивается от количества моделей, объектов или сечений.</p>')+table(rows)
    for source in sources:
        text+=ui('<h3>Источник ')+esc(source['source_id'])+'</h3>'
        rr=[]
        for label,fn in [(ui('AP по стеку'),lambda a:a['metrics'][metric]['value']),
                         (ui('Причина отсутствия AP'),lambda a:ui('GT пуста; AP не определён') if a['N_GT']==0 else a['metrics'][metric]['reason']),
                         (ui('FP / мкм³ core'),lambda a:a['metrics'][metric]['FP_per_core_um3']),
                         (ui('Полнота · recall'),lambda a:a['metrics'][metric]['recall'] if a['N_GT'] else ui('— (GT пуста)')),
                         (ui('Точность · precision'),lambda a:a['metrics'][metric]['precision'] if a['N_pred'] else ui('— (нет предсказаний)')),
                         ('Split GT / merge prediction',lambda a:str(a['topology']['N_split_GT'])+' / '+str(a['topology']['N_merge_pred'])),
                         (ui('VI split / merge, бит'),lambda a:str(round(a['topology']['VI_split_bits'],6))+' / '+str(round(a['topology']['VI_merge_bits'],6)))]:
            rr.append((label,fn(source['base']),fn(source['frozen'])))
        text+=table(rr)+ui('<p>Размер ZYX ')+esc(source['base']['shape_zyx'])+ui('; шаг, мкм ')+esc(source['base']['spacing_zyx_um'])+ui('. FP отрицательных стеков входят в micro проекта; per-stack AP остаётся неопределённым.</p>')
    text+=ui('<h3>Происхождение</h3><p>Gradient / inner / policy: ')+esc(lineage['gradient_project_ids'])+' / '+esc(lineage['inner_validation_project_ids'])+' / '+esc(lineage['policy_development_project_ids'])+'</p>'
    text+='<p>Fitted reference: '+esc(lineage['preparation_reference_fitting_project_ids'])+ui('; история ')+esc(value['test_use_history'])+'.</p>'
    return text


def load_existing(name):
    """Validate a new selection before replacing any verified GUI result."""
    p=Path(name)
    if p.name=='eval_plan.json':
        root=p.parent;plan=api.validate_plan(root)
        if (root/'result/manifest.json').is_file():
            if file_hash(p)!=file_hash(root/'result/eval_plan.json'):
                raise RouteError('TRANSFER_RESULT_CHANGED',ui('Готовый результат относится к другому плану.'))
            return 'RESULT',root/'result',api.validate_result(root/'result')
        if group.read(root/'run.json')['state']=='COMPLETE':
            raise RouteError('TRANSFER_RESULT_MISSING',ui('Запуск отмечен завершённым, но проверяемый отчёт отсутствует.'))
        return 'RUN',root,plan
    if p.suffix.lower()=='.zip':
        p=api.import_result(p,Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-transfer')
    else:
        if group.read(p).get('schema')!=api.RELEASE:
            raise RouteError('TRANSFER_RESULT_TYPE',ui('Выбран файл другого типа. Нужен результат T54, его eval_plan.json или ZIP.'))
        p=p.parent
    return 'RESULT',p,api.validate_result(p)


class EvaluationTask(QThread):
    failed=Signal(object)
    def __init__(self,python,root,parent):super().__init__(parent);self.python,self.root=python,Path(root)
    def run(self):
        try:
            plan=group.read(self.root/'eval_plan.json')
            execute_worker(self.python,dict(operation='transfer_evaluation',evaluation_directory=str(self.root)),
                self.root/'transport',timeout=plan['wall_seconds']+30)
        except Exception as e:self.failed.emit(e)


class TransferDialog(QDialog):
    busyChanged=Signal(bool)
    def __init__(self,snapshot,context,parent=None):
        super().__init__(parent);self.snapshot=Path(snapshot);self.context=context
        self.root=self.release=self.output=self.task=None;self.busy=False;self.artifact_busy=False;self.close_pending=False
        self.data=None
        self.reports_busy=False;self.report_dialogs=[]
        self.setWindowTitle(ui('Оценка переноса · T54 · SYN'));self.resize(1400,900)
        layout=QVBoxLayout(self)
        note=QLabel(ui('Сохранённые веса → новые SYN-проекты → paired3D-метрики. Обучение и человеческая разметка не создаются. '
            'Научный CHECK закрыт; независимость процедуры и точного checkpoint оценивается отдельно.'))
        note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();self.kind=QComboBox()
        self.kind.addItem(ui('Процедура · исключённые проекты'),api.KINDS[0]);self.kind.addItem(ui('Точный checkpoint · матрица всех проектов'),api.KINDS[1])
        self.minutes=QSpinBox();self.minutes.setRange(1,360);self.minutes.setValue(30);self.minutes.setSuffix(ui(' мин'))
        self.choose=QPushButton(ui('Каталог оценок…'));self.create=QPushButton(ui('Создать поколение'));self.open=QPushButton(ui('Открыть запуск / результат / ZIP…'))
        for w in (self.kind,QLabel(ui('Общий срок')),self.minutes,self.choose,self.create,self.open):row.addWidget(w)
        layout.addLayout(row)
        row=QHBoxLayout();self.checkpoint=QComboBox();self.checkpoint.setMinimumContentsLength(35)
        row.addWidget(QLabel(ui('Checkpoint точного теста')));row.addWidget(self.checkpoint,1)
        self.checkpoint_note=QLabel(ui('Выбор фиксируется до предсказаний; нового обучения нет.'));row.addWidget(self.checkpoint_note);layout.addLayout(row)
        self.location=QLabel(str(snapshot));self.location.setWordWrap(True);self.location.setTextFormat(Qt.PlainText);layout.addWidget(self.location)
        row=QHBoxLayout();self.run=QPushButton(ui('Применить сохранённые веса'));self.pause=QPushButton(ui('Пауза'));self.cancel=QPushButton(ui('Отменить оценку'));self.export=QPushButton(ui('Экспорт ZIP…'));self.new=QPushButton(ui('Новая оценка'))
        for w in (self.run,self.pause,self.cancel,self.export,self.new):row.addWidget(w)
        layout.addLayout(row)
        self.research_report=QPushButton(ui('Отчёт исследования · T55 · E21–E31'));layout.addWidget(self.research_report)
        self.research_report.clicked.connect(self.show_research_report)
        self.summary=QLabel(ui('Ожидает нового поколения. История предыдущих результатов сохраняется.'));self.summary.setWordWrap(True)
        self.summary.setStyleSheet('background:#e5edf8;padding:12px');layout.addWidget(self.summary)
        self.action=QLabel('');self.action.setWordWrap(True);self.action.setTextFormat(Qt.PlainText);layout.addWidget(self.action)
        filters=QHBoxLayout();self.filter=QComboBox();self.filter.addItems([ui('Все ожидаемые строки'),ui('Измеренные SYN'),ui('Недоступные / не выполненные'),ui('Повторно использованные тесты')])
        self.metric_choice=QComboBox();self.metric_choice.addItems(['AP50','AP75'])
        self.visible_count=QLabel('');filters.addWidget(QLabel(ui('Показать')));filters.addWidget(self.filter);filters.addWidget(self.visible_count);filters.addStretch();filters.addWidget(QLabel(ui('Метрика')));filters.addWidget(self.metric_choice);layout.addLayout(filters)
        self.tabs=QTabWidget();self.matrix=table([ui('Сценарий'),ui('Канал'),ui('SYN проект'),ui('Состояние'),'Base AP50','Frozen AP50','Δ п.п.','Lineage',ui('История теста'),ui('Покрытие')])
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False);self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.card=QTextBrowser()
        self.tabs.addTab(self.matrix,ui('Проекты и покрытие'));self.tabs.addTab(self.card,ui('Метрики проекта'));self.tabs.addTab(self.report,ui('Отчёт'));self.tabs.addTab(self.detail,ui('Технические сведения'));layout.addWidget(self.tabs,1)
        self.choose.clicked.connect(self.choose_output);self.create.clicked.connect(self.create_generation);self.open.clicked.connect(self.open_existing)
        self.run.clicked.connect(self.execute);self.pause.clicked.connect(lambda:self.control('PAUSE'));self.cancel.clicked.connect(lambda:self.control('CANCEL'));self.export.clicked.connect(self.save_zip)
        self.new.clicked.connect(self.new_generation)
        self.matrix.currentCellChanged.connect(self.selected)
        self.filter.currentIndexChanged.connect(self.apply_filter)
        self.metric_choice.currentIndexChanged.connect(self.populate_rows);self.kind.currentIndexChanged.connect(self.update_buttons)
        self.load_checkpoints()
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.refresh);self.timer.start();self.update_buttons()
        for button in self.findChildren(QtWidgets.QPushButton):button.setAutoDefault(False);button.setDefault(False)

    def set_busy(self,value,artifact=False):
        self.busy=value;self.artifact_busy=artifact if value else False;self.busyChanged.emit(value);self.update_buttons()

    def artifact(self,fn,accept):
        if self.busy:return
        self.action.setText(ui('Проверка файлов…'));self.set_busy(True,True);task=ArtifactTask(fn,self);self.task=task
        def done():
            self.task=None;self.set_busy(False)
            if task.error:self.failed(task.error)
            else:
                self.action.clear()
                try:accept(task.value)
                except Exception as e:self.failed(e)
            task.deleteLater()
            if self.close_pending:self.close()
        task.finished.connect(done);task.start()

    def failed(self,error):
        self.action.setText(ui('Операция не выполнена · ')+getattr(error,'code',type(error).__name__)+' · '+diagnostic(error))
        if self.root is None and self.release is None:
            self.summary.setText(ui('Результат не открыт. Выберите корректный запуск / результат / ZIP или создайте новое поколение.'))

    def choose_output(self):
        name=QFileDialog.getExistingDirectory(self,ui('Отдельный каталог поколений T54'))
        if name:self.output=Path(name);self.location.setText(name);self.update_buttons()

    def create_generation(self):
        if self.output is None:return
        source,output,kind,seconds=self.snapshot,self.output,self.kind.currentData(),self.minutes.value()*60
        selection=self.checkpoint.currentData() if kind==api.KINDS[1] else None
        self.artifact(lambda:api.create_run(source,output,kind,wall_seconds=seconds,exact_cell_index=selection),self.accept_run)

    def load_checkpoints(self,selected=None):
        self.checkpoint.blockSignals(True);self.checkpoint.clear();self.checkpoint.addItem(ui('Все доступные замороженные модели'),None)
        try:
            for row in group.read(self.snapshot/'inventory.json')['rows']:
                if row['model'] is not None:self.checkpoint.addItem(row['scenario_id']+' · '+row['target']+' · '+row['model']['weights_sha256'][:12],row['index'])
            self.checkpoint.setCurrentIndex(max(0,self.checkpoint.findData(selected)))
        except (OSError,KeyError,ValueError,TypeError) as error:self.failed(error)
        finally:self.checkpoint.blockSignals(False)

    def accept_run(self,root):
        if (Path(root)/'result/manifest.json').is_file():
            value=load_existing(Path(root)/'eval_plan.json');self.accept_result((value[1],value[2]));return
        self.root=Path(root);self.release=None;self.data=None;self._state=None
        plan=group.read(self.root/'eval_plan.json');self.snapshot=self.root/'bound_snapshot'
        self.kind.setCurrentIndex(self.kind.findData(plan['kind']));self.minutes.setValue(max(1,plan['wall_seconds']//60))
        self.load_checkpoints(plan.get('exact_cell_index'))
        self.location.setText(str(root));self.report.clear();self.detail.clear();self.card.clear();self.matrix.setRowCount(0)
        from .transfer_report import summarize
        self.data=summarize(plan,[]);self.filter.setCurrentIndex(0);self.populate_rows()
        self.refresh();self.tabs.setCurrentIndex(0)

    def execute(self):
        if self.busy or self.root is None:return
        try:
            api.control(self.root,'RUN');python=self.context();self.set_busy(True)
            task=EvaluationTask(python,self.root,self);self.task=task;task.failed.connect(self.failed)
            task.finished.connect(self.settled);task.start()
        except Exception as e:self.set_busy(False);self.failed(e)

    def settled(self):
        task,self.task=self.task,None;self.set_busy(False)
        if task:task.deleteLater()
        self.refresh()
        if self.root is not None and (self.root/'result/manifest.json').exists():
            self.artifact(lambda:(self.root/'result',api.validate_result(self.root/'result')),self.accept_result)
        elif self.close_pending:self.close()

    def control(self,intent):
        if self.root is None:return
        try:
            api.control(self.root,intent);self.action.setText((ui('Пауза') if intent=='PAUSE' else ui('Отмена'))+ui(' запрошена; ожидаем безопасную границу проекта.'))
            if not self.busy and intent=='CANCEL':
                # An idle paused run has no process to acknowledge cancellation.
                from .research_queue import owner
                with owner(self.root):
                    state=group.read(self.root/'run.json')
                    if state['state'] not in ('COMPLETE','CANCELLED','TIME_LIMIT','FAILED'):
                        state['state']='CANCELLED';from .core import atomic_json
                        atomic_json(self.root/'run.json',state)
                self.refresh()
        except Exception as e:self.failed(e)

    def refresh(self):
        if self.root is not None and self.release is None:
            try:
                plan=group.read(self.root/'eval_plan.json');state=group.read(self.root/'run.json')
                labels=dict(PENDING=ui('Готово к применению'),RUNNING=ui('Оценка выполняется'),PAUSED=ui('Пауза подтверждена'),CANCELLED=ui('Оценка отменена'),TIME_LIMIT=ui('Срок исчерпан'),FAILED=ui('Ошибка'),COMPLETE=ui('Применение завершено'))
                runnable=sum(t['state']=='PENDING' for t in plan['tasks'])
                self.summary.setText(labels[state['state']]+ui(' · сохранено {0}/{1} доступных · полный дизайн {2} · ещё {3}с · научный CHECK закрыт · обучение0',
                    (state['completed_projects']), (runnable), (len(plan['tasks'])), (max(0, int(plan['deadline_unix'] - time.time())))))
                if source_text(self.action).startswith(('Пауза запрошена;','Отмена запрошена;')) and state['state'] in ('PAUSED','CANCELLED','COMPLETE','TIME_LIMIT','FAILED'):
                    self.action.setText(labels[state['state']]+ui('; исходный UUID и история сохранены.'))
                self._state=state
            except Exception as e:self.failed(e)
        self.update_buttons()

    def accept_result(self,value):
        root,data=value;self.root=None;self._state=None;self.release=Path(root);self.data=data;self.card.clear()
        plan=group.read(self.release/'eval_plan.json');self.snapshot=self.release/'bound_snapshot'
        self.kind.setCurrentIndex(self.kind.findData(plan['kind']));self.minutes.setValue(max(1,plan['wall_seconds']//60))
        self.load_checkpoints(plan.get('exact_cell_index'))
        self.location.setText(str(root));self.report.setHtml((self.release/'report.html').read_text())
        self.summary.setText(ui('Только SYN · {0} · оценок проектов {1}/{2} · запрошенный дизайн {3} · CHECK закрыт · новых обучений0',
                                 (data['kind']), (data['measured_project_outcomes']), (data['expected_project_outcomes']), (ui('покрыт') if data['full_design_complete'] else ui('неполон: сводка null'))))
        self.populate_rows()
        self.filter.setCurrentIndex(1 if data['measured_project_outcomes'] else 0);self.apply_filter()
        self.tabs.setCurrentIndex(0);self.update_buttons()

    def populate_rows(self,*_):
        if self.data is None:return
        metric=self.metric_choice.currentText();selected=self.matrix.currentRow();self.matrix.setRowCount(len(self.data['rows']))
        self.matrix.horizontalHeaderItem(4).setText('Base '+metric);self.matrix.horizontalHeaderItem(5).setText('Frozen '+metric)
        for i,r in enumerate(self.data['rows']):
            states={'MEASURED_SYN_ONLY':ui('Измерено · SYN'),'UNAVAILABLE':ui('Недоступно'),'NOT_RUN':ui('Не выполнено')}
            lineage={'SEEN_LOCAL':ui('Участвовал в обучении'),'REFERENCE_CONTAMINATED':ui('Участвовал в эталоне'),'REUSED_DEVELOPMENT_TEST':ui('Повторный тест'),'UNSEEN_LOCAL':ui('Исключён из обучения'),'UNKNOWN_OR_CONTAMINATED':ui('Новизна не подтверждена')}
            history={'SYN_UNUSED':ui('До запуска не использован'),'SYN_FIRST_EXPOSURE':ui('Первое SYN-применение'),'SYN_REUSED_TEST_DATA':ui('Уже использован в тесте'),'UNKNOWN':ui('Неизвестно')}
            m=r['metrics'][metric];values=[r['scenario_id'],r['target'],r['test_project_id'],states.get(r['state'],r['state']),m['base'],m['frozen'],m['delta_percentage_points'],lineage.get(r['novelty_class'],r['novelty_class']),history.get(r['test_use_history'],r['test_use_history']),str(r['numeric_sources'])+'/'+str(r['expected_sources'])]
            for j,v in enumerate(values):
                item=QTableWidgetItem('—' if v is None else str(v));item.setToolTip(r['reason'] or r['checkpoint_sha256'] or ui('Предсказания ещё не выполнены.'));self.matrix.setItem(i,j,item)
        if self.data['rows']:self.matrix.setCurrentCell(max(0,min(selected,len(self.data['rows'])-1)),0)
        self.apply_filter();self.selected()

    def apply_filter(self):
        if self.data is None:self.visible_count.clear();return
        mode=self.filter.currentIndex();visible=[]
        for i,row in enumerate(self.data['rows']):
            measured=row['state']=='MEASURED_SYN_ONLY'
            keep=mode==0 or mode==1 and measured or mode==2 and not measured or mode==3 and row['test_use_history']=='SYN_REUSED_TEST_DATA'
            self.matrix.setRowHidden(i,not keep)
            if keep:visible.append(i)
        self.visible_count.setText(ui('Показано {0}/{1} · полный дизайн сохраняется', (len(visible)), (len(self.data['rows']))))
        if visible and (self.matrix.currentRow()<0 or self.matrix.isRowHidden(self.matrix.currentRow())):self.matrix.setCurrentCell(visible[0],0)
        if not visible:
            self.matrix.setCurrentCell(-1,-1);self.card.setHtml(ui('<p>Нет строк для выбранного фильтра. Выберите другой фильтр; полный дизайн и результат сохранены.</p>'));self.detail.clear()

    def selected(self,*_):
        index=self.matrix.currentRow()
        if self.data is None or not 0<=index<len(self.data['rows']):return
        row=self.data['rows'][index]
        try:
            p=self.release/'projects'/row['task_id']/'project.json' if self.release is not None else None
            value=group.read(p) if p is not None and p.exists() else row
            self.detail.setPlainText(json.dumps(value,ensure_ascii=False,indent=2));self.card.setHtml(project_metrics_html(value,self.metric_choice.currentText()))
        except (OSError,KeyError,ValueError,TypeError) as error:self.card.clear();self.failed(error)

    def open_existing(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Запуск или результат T54'),'', 'T54 (eval_plan.json manifest.json *.zip)')
        if not name:return
        self.artifact(lambda:load_existing(name),lambda v:self.accept_run(v[1]) if v[0]=='RUN' else self.accept_result((v[1],v[2])))

    def save_zip(self):
        if self.release is None:return
        name,_=QFileDialog.getSaveFileName(self,ui('Экспорт T54'),'transfer-evaluation.zip','ZIP (*.zip)')
        if name:self.artifact(lambda:api.export_result(self.release,name),lambda value:self.action.setText(ui('ZIP сохранён · ')+value['path']+' · SHA256 '+value['sha256']))

    def update_buttons(self):
        idle=not self.busy and not self.reports_busy;draft=self.root is None and self.release is None
        self.research_report.setEnabled(idle)
        for w in (self.kind,self.minutes,self.choose):w.setEnabled(idle and draft)
        self.checkpoint.setEnabled(idle and draft and self.kind.currentData()==api.KINDS[1])
        self.create.setEnabled(idle and draft and self.output is not None);self.open.setEnabled(idle)
        try:
            state=group.read(self.root/'run.json')['state'] if self.root is not None else None
            runnable=self.root is not None and any(t['state']=='PENDING' for t in group.read(self.root/'eval_plan.json')['tasks'])
        except (OSError,ValueError,KeyError,TypeError) as error:
            state=None;runnable=False;self.failed(error)
        self.new.setEnabled(idle and not draft and state!='RUNNING')
        self.run.setEnabled(idle and runnable and self.release is None and state in ('PENDING','PAUSED','RUNNING') and self.context is not None)
        self.run.setText(ui('Продолжить тот же запуск') if state in ('PAUSED','RUNNING') else ui('Применить сохранённые веса'))
        self.pause.setEnabled(self.busy and not self.artifact_busy);self.cancel.setEnabled(self.root is not None and self.release is None and state in ('PENDING','RUNNING','PAUSED') and not self.artifact_busy)
        self.export.setEnabled(idle and self.release is not None)

    def new_generation(self):
        if not self.new.isEnabled():return
        self.root=self.release=None;self.data=None;self.matrix.setRowCount(0);self.report.clear();self.detail.clear()
        self.card.clear()
        self.apply_filter()
        self.summary.setText(ui('Новое поколение: сохранённые веса и прежняя история сохраняются. Выберите режим и каталог.'))
        self.action.clear()
        self.location.setText(ui('Источник: ')+str(self.snapshot));self.update_buttons()

    def closeEvent(self,event):
        if self.reports_busy:self.close_pending=True;event.ignore();return
        if self.busy:
            self.close_pending=True
            if not self.artifact_busy:self.control('PAUSE')
            event.ignore();return
        self.timer.stop();super().closeEvent(event)

    def show_research_report(self):
        if self.busy or self.reports_busy:return
        from .research_report_ui import ResearchReportDialog
        source=self.release or self.snapshot;dialog=ResearchReportDialog(parent=self)
        def busy(value):
            self.reports_busy=value;self.update_buttons();self.busyChanged.emit(self.busy or value)
            if not value and self.close_pending and not self.busy:self.close()
        dialog.busyChanged.connect(busy);self.report_dialogs.append(dialog)
        dialog.finished.connect(lambda _:self.report_dialogs.remove(dialog) if dialog in self.report_dialogs else None)
        dialog.setModal(True);dialog.show();dialog.load_input(source)
