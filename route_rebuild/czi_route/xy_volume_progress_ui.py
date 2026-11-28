"""Offline-readable queue/acceptance/return stages and bounded pipeline settings."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
import time
from PySide6.QtCore import QTimer,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import QDialog, QLabel, QProgressBar, QTableWidget, QTableWidgetItem, QPushButton, QFormLayout, QSpinBox, QTextBrowser, QFileDialog
from czi_route.core import atomic_json
from czi_route.remote_contracts import read_json,require
from .route_layout import fit_available,guard_form_wheels
from .xy_volume_progress import read_progress
from .xy_volume_coordinator import options,DEFAULTS,update_options

REASONS=dict(NEED_COMPLETE_RETURN_CYCLES=ui('ещё мало полных циклов возврата'),WAIT_INDEPENDENT_FINAL_SHA_MEASUREMENT=ui('ожидается измерение полной SHA-проверки'),PAUSED_OR_CANCELLED=ui('задание приостановлено или отменено'))
LABELS=dict(QUEUE=ui('Очередь'),ASSEMBLY=ui('Сборка'),VERIFICATION=ui('Проверка результата'),PUBLICATION=ui('Публикация'),RETURN=ui('Возврат'),FINAL_SHA=ui('Полная SHA-проверка'))
CHANNELS={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}


class PipelineDialog(QDialog):
    archive_progress=Signal(int)

    def __init__(self,root,parent=None,*,busy=False):
        super().__init__(parent);self.root=Path(root);self.setWindowTitle(ui('COMPASS · конвейер сшивки и возврата'));fit_available(self,1000,740)
        layout=QVBoxLayout(self);self.head=QLabel();self.head.setWordWrap(True);layout.addWidget(self.head);self.notice=QLabel();self.notice.setWordWrap(True);self.notice.hide();layout.addWidget(self.notice)
        self.accepted=QProgressBar();self.verified=QProgressBar();self.accepted.setFormat(ui('Сшито и принято: %v / %m'));self.verified.setFormat(ui('Полная проверка на принимающей машине: %v / %m'));layout.addWidget(self.accepted);layout.addWidget(self.verified)
        self.details=QLabel();self.details.setWordWrap(True);layout.addWidget(self.details)
        self.table=QTableWidget(6,2);self.table.setHorizontalHeaderLabels([ui('Стадия'),ui('Очередь / состояние')]);self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeToContents);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,1)
        form=QFormLayout();layout.addLayout(form);self.fields={};values=options(read_json(self.root/'pipeline-settings.json') if (self.root/'pipeline-settings.json').exists() else None)
        for name,label,lo,hi in [('queue_units',ui('Отдельных заданий в очереди'),1,16),('pending_bytes',ui('До публикации, МиБ'),1,16384),('return_backlog_units',ui('Объёмов в очереди возврата'),1,1024),('publication_wait_seconds',ui('Ожидание неполной партии, с'),0,120)]:
            box=QSpinBox();box.setRange(lo,hi);box.setValue(values[name]//1024**2 if name=='pending_bytes' else values[name]);self.fields[name]=box;form.addRow(label,box)
        self.save=QPushButton(ui('Сохранить пределы до запуска'));self.save.clicked.connect(self.save_options);layout.addWidget(self.save)
        self.locked=busy or (self.root/'assembly-pipeline.json').exists() or (self.root/'pipeline-budget.json').exists()
        for field in self.fields.values():field.setEnabled(not self.locked)
        self.save.setEnabled(not self.locked);self.performance=QTextBrowser();self.performance.setMaximumHeight(150);layout.addWidget(self.performance)
        actions=QHBoxLayout();layout.addLayout(actions)
        self.archive=QPushButton(ui('Сохранить архив для Analysis…'));self.archive.clicked.connect(self.export_archive);actions.addWidget(self.archive)
        self.export=QPushButton(ui('Сохранить маски в папку…'));self.export.setToolTip(ui('Компактный экспорт. Для переноса W и логитов выберите архив для Analysis.'));self.export.clicked.connect(self.export_results);actions.addWidget(self.export);self.export_task=None
        self.archive_progress.connect(self.show_archive_progress)
        close=QPushButton(ui('Закрыть'));close.clicked.connect(self.close);layout.addWidget(close);guard_form_wheels(self)
        for i,label in enumerate(LABELS.values()):self.table.setItem(i,0,QTableWidgetItem(label));self.table.setItem(i,1,QTableWidgetItem(ui('—: ещё не запускалось')))
        initial=read_json(self.root/'plan.json');self.initial_count=len(initial['units']);self.synthetic=initial['environment_kind']=='SYNTHETIC'
        for bar in (self.accepted,self.verified):bar.setRange(0,self.initial_count);bar.setValue(0)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(800);self.refresh()
    def show_archive_progress(self,percent):
        self.notice.setText(ui('Сохранение архива Analysis · {0}% байтов проверено.', (percent)));self.notice.show()
    def export_archive(self):
        if self.export_task and self.export_task.isRunning():return
        destination=QFileDialog.getExistingDirectory(self,ui('Куда сохранить архив Analysis с масками, W и XY-логитами'))
        if not destination:return
        from .adaptive_ui import Task
        from .xy_volume_archive import export_analysis_archive
        def copy():
            last=-1
            def progress(*,completed,total):
                nonlocal last
                percent=completed*100//total
                if percent!=last:last=percent;self.archive_progress.emit(percent)
            return export_analysis_archive(self.root,destination,progress=progress)
        def saved(result):
            values=list(result['analysis_payload'].values());expected=sum(v['expected'] for v in values)
            working=sum(v['working_images'] for v in values);logits=sum(v['xy_logits'] for v in values)
            self.notice.setText(ui('Архив сохранён · W {0}/{1} · XY-логиты {2}/{3}\n{4}', (working), (expected), (logits), (expected), (result['index'].parent)))
            self.notice.show()
        self.export_task=Task(copy,self)
        self.export_task.done.connect(saved)
        self.export_task.failed.connect(lambda error:(self.notice.setText(ui('Архив не принят · ')+diagnostic(error)),self.notice.show()))
        self.export_task.finished.connect(self.refresh)
        self.show_archive_progress(0);self.export_task.start();self.refresh()
    def export_results(self):
        if self.export_task and self.export_task.isRunning():return
        destination=QFileDialog.getExistingDirectory(self,ui('Папка возврата масок · в том числе папка обмена с Mac'))
        if not destination:return
        from .adaptive_ui import Task
        from .xy_volume_execution_context import ExecutionContext
        from .xy_volume_return import strict_report,export_unit,verify_export
        def copy():
            context=ExecutionContext(self.root,use_cache=False);report=strict_report(self.root,True);count=0
            for row in report['rows']:
                if not row.get('unit') or row['state']=='PARTIAL_SOLUTION':continue
                folder=export_unit(self.root,row['key'],destination,context=context);verify_export(folder,identity=context.identity);count+=1
            return count
        self.export_task=Task(copy,self)
        self.export_task.done.connect(lambda count:(self.notice.setText(ui('Сохранено и проверено ')+str(count)+ui(' объёмов: ')+destination),self.notice.show()))
        self.export_task.failed.connect(lambda error:(self.notice.setText(ui('Экспорт не принят: ')+diagnostic(error)),self.notice.show()))
        self.export_task.finished.connect(self.refresh)
        self.export_task.start();self.refresh()
    def _save_options(self):
        value={k:b.value()*(1024**2 if k=='pending_bytes' else 1) for k,b in self.fields.items()}
        if getattr(self,'capacity_editable',False):
            update_options(self.root,value);self.notice.setText(ui('Буферы увеличены. Для возобновления нажмите «Продолжить» в окне маршрута.'));self.notice.show();self.refresh();return
        if (self.root/'pipeline-budget.json').exists() or (self.root/'assembly-pipeline.json').exists():
            self.head.setText(ui('Запуск уже начат. Его пределы закреплены до завершения.'));self.refresh();return
        value={k:b.value()*(1024**2 if k=='pending_bytes' else 1) for k,b in self.fields.items()};options(value)
        atomic_json(self.root/'pipeline-settings.json',value);self.head.setText(ui('Пределы сохранены. Отдельное численное задание по-прежнему содержит один объём.'))
    def save_options(self):
        try:self._save_options()
        except Exception as error:self.notice.setText(ui('Пределы не изменены: ')+diagnostic(error));self.notice.show()
    def refresh(self):
        state=read_json(self.root/'state.json') if (self.root/'state.json').exists() else {}
        self.capacity_editable=state.get('state')=='RESOURCE_WAIT' and read_json(self.root/'control.json')['intent']=='PAUSE'
        self.locked=self.locked or (self.root/'assembly-pipeline.json').exists() or (self.root/'pipeline-budget.json').exists()
        for key,field in self.fields.items():field.setEnabled(not self.locked or self.capacity_editable and key in ('pending_bytes','return_backlog_units'))
        self.save.setEnabled(not self.locked or self.capacity_editable);self.save.setText(ui('Увеличить буферы для продолжения') if self.capacity_editable else ui('Сохранить пределы до запуска'))
        copying=bool(self.export_task and self.export_task.isRunning())
        self.export.setEnabled((self.root/'return-index.json').exists() and not copying)
        self.archive.setEnabled(state.get('completed',0)>0 and not copying)
        path=self.root/'pipeline-progress.json'
        if not path.exists():
            self.head.setText((ui('SYN · искусственные данные · ') if self.synthetic else '')+ui('Конвейер ещё не запускался. Пределы сохраняются для следующего запуска.'));self.details.setText(ui('В реестре: ')+str(self.initial_count)+ui(' объёмов. Результаты появятся по мере обработки.'));return
        try:
            v=read_progress(path);age=max(0,time.time()-v['observed_at']);self.head.setText((ui('SYN · искусственные данные · ') if v.get('environment_kind')=='SYNTHETIC' else '')+ui('Данные обновлены ')+f'{age:.1f}'+ui(' с назад · ')+v['observed_UTC']+' · '+dict(COMMITTED=ui('партия опубликована'),IDLE=ui('ожидание'),PREPARED=ui('партия подготовлена'),INSTALLING=ui('публикация объёмов'),REPORT_PENDING=ui('публикация отчёта')).get(v['publication_state'],v['publication_state']))
            for bar,name in ((self.accepted,'accepted_units'),(self.verified,'verified_on_receiver')):
                bar.setRange(0,v['expected_units']);bar.setValue(v.get(name) or 0)
            live_intent=read_json(self.root/'control.json')['intent']
            stale=age>5 or live_intent!=v['intent']
            if stale and live_intent=='RUN' and state.get('state')=='RUNNING':self.head.setText(self.head.text()+ui(' · расчёт возобновлён; ожидается новое измерение'))
            eta=None if stale and state.get('state')=='RUNNING' else v['eta_seconds_range'];text=('ETA '+str(round(eta[0]/60))+'–'+str(round(eta[1]/60))+ui(' мин') if eta else ui('Полный ETA пока недоступен: ')+(ui('ожидается новое измерение после продолжения') if stale and state.get('state')=='RUNNING' else REASONS.get(v['eta_reason'],str(v['eta_reason']))))
            if live_intent!='RUN':eta=None;text=ui('Полный ETA пока недоступен: задание приостановлено или отменено')
            payload=v.get('analysis_payload') or {}
            coverage=join_text(' · ', (ui('{0} W {1}/{2}, XY-логиты {3}/{4}', (CHANNELS[t]), (r['working_images']), (r['expected']), (r['xy_logits']), (r['expected'])) for t,r in payload.items()))
            self.details.setText(ui('Вычислено: ')+str(v['computed_units'] if v['computed_units'] is not None else '—')+ui(' · Полных трёхканальных стеков: ')+str(v['complete_three_channel_stacks'])+'/'+str(v['expected_stacks'])+ui(' · подготовлено к публикации: ')+str(v['pending_units'])+ui(' · возврат: ')+str(v['return_backlog'])+'\n'+text+(ui(' · прогноз позже заданного срока') if eta is not None and v.get('eta_after_deadline') else '')+(ui('\nВходы Analysis · ')+coverage if coverage else '')+ui('\nАвтовыключение: готовность проверяется отдельно, эта сводка её не подтверждает.'))
            for i,(key,label) in enumerate(LABELS.items()):
                self.table.setItem(i,0,QTableWidgetItem(label));raw=v['stages'].get(key);text=dict(NOT_RUN=ui('ещё не выполнялась'),PARTIAL_VERIFIED=ui('частичная проверка'),RETURN_VERIFIED=ui('полная проверка подтверждена')).get(raw,str(raw)) if isinstance(raw,str) else str(raw) if raw is not None else ui('—: нет измерения');self.table.setItem(i,1,QTableWidgetItem(text))
            file=self.root/'performance.html'
            if file.exists() and file.stat().st_mtime_ns!=getattr(self,'performance_stamp',None):self.performance.setHtml(file.read_text());self.performance_stamp=file.stat().st_mtime_ns
        except Exception as e:self.head.setText(ui('Не удалось прочитать подтверждённое состояние: ')+diagnostic(e))
    def closeEvent(self,event):
        if self.export_task and self.export_task.isRunning():self.head.setText(ui('Дождитесь сохранения и проверки файлов.'));event.ignore();return
        self.timer.stop();super().closeEvent(event)
