"""T56: inspect, compare and plan. No inference/training starts in this view."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
import json,sqlite3
from datetime import datetime
from pathlib import Path
from threading import Event
from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from PySide6 import QtWidgets
from .qt_text import QDialog, QLabel, QPushButton, QComboBox, QSpinBox, QTabWidget, QPlainTextEdit, QFileDialog, QTableWidgetItem, QLineEdit, QProgressBar
from .grouped_ui import ArtifactTask
from .experiment_ui import table
from . import dependency_inventory as inventory,dependency_graph as graph,dependency_artifacts as artifacts

LABELS=dict(REUSE_VERIFIED=ui('Можно сохранить · проверено'),UNVERIFIED=ui('Не подтверждено'),STALE=ui('Изменились зависимости'),NEW=ui('Новый узел'),HISTORICAL_ONLY=ui('Только история'))
ACTIONS=dict(KEEP_VERIFIED_PAYLOAD=ui('Сохранить результат'),VERIFY_INPUTS=ui('Проверить входы'),NEW_GENERATION_PLAN=ui('Создать новое поколение'),KEEP_HISTORY=ui('Сохранить историю'))
STAGES=dict(RAW=ui('Исходные bytes'),METADATA=ui('Метаданные'),RANKING=ui('Рейтинг'),WINDOW=ui('Z-окно'),WORKING=ui('Рабочие W'),PRESENTATION=ui('Отображение V'),ANNOTATION=ui('Черновик'),TRAIN_GT='TRAIN GT',CHECK_GT='CHECK GT',SECTIONS=ui('Сечения TRAIN'),MODEL=ui('Модель'),PREDICTION_A=ui('Предсказания A'),PREDICTION_B=ui('Предсказания B'),PREDICTION_C=ui('Предсказания C'),MEASUREMENT=ui('Измерения'),EVALUATION=ui('Оценка'),QC=ui('Диагностика QC'),PROJECT_REPORT=ui('Отчёт проекта'),EXPERIMENT=ui('Эксперимент'),RESEARCH=ui('Исследование'),REPORT_ASSETS=ui('Визуальный экспорт'),OPAQUE=ui('Не поддерживается'))
REASONS=dict(DEPENDENCY_VALUE_CHANGED=ui('Изменилось значение'),NEW_EXPECTED_RESULT=ui('Новый ожидаемый результат'),REGISTERED_CONTENT_HASH_MISMATCH=ui('Фактические bytes отличаются от зарегистрированных'),SOURCE_UNAVAILABLE=ui('Файл недоступен'),VERIFICATION_BYTE_BUDGET=ui('Не проверено в заданном бюджете'),RECORD_MARKED_STALE=ui('Исходная запись помечена устаревшей'),UNIT_DEPENDENCIES_NOT_CONNECTED=ui('Точная связь единицы ещё не подключена'),MODEL_FIT_LINEAGE_NOT_VERIFIED=ui('Не подтверждено происхождение обучения'),ANNOTATION_BINDING_NOT_VERIFIED=ui('Не подтверждены входы черновика'))
REASONS.update(PAYLOAD_MISSING=ui('Файлы результата ещё не опубликованы'),RESULT_NOT_AVAILABLE=ui('Результат пока недоступен'),GT_PAYLOAD_MISSING=ui('Неполный набор файлов эталона'),RUNTIME_NOT_VERIFIED=ui('Среда выполнения не проверена'),RUNTIME_CHANGED_OR_NOT_VERIFIED=ui('Среда изменилась или её совпадение не подтверждено'),FINAL_MODEL_NOT_PUBLISHED=ui('Итоговые веса ещё не опубликованы'),GENERATION_NOT_COMPLETE=ui('Поколение не завершено'),PREDICTION_NOT_AVAILABLE=ui('Предсказание пока отсутствует'),PREDICTION_BLOCKED=ui('Применение заблокировано'),MEASUREMENT_BLOCKED=ui('Измерение заблокировано'),CURRENT_WORKING_BINDING_MISSING=ui('Не установлена связь с текущими W'),COMMITTED_FILES_MISSING=ui('Нет полного списка сохранённых файлов'))
REASONS.update(VERIFICATION_NOT_CONFIRMED=ui('Проверка содержимого пока не подтверждена'),DEPENDENCY_MEMBERSHIP_CHANGED=ui('Изменился состав зависимостей'),NO_LONGER_IN_CURRENT_MEMBERSHIP=ui('Результат остался в истории'),GT_MANIFEST_MISMATCH=ui('Манифест GT не совпадает с регистрацией'),GT_TASK_BINDING_MISMATCH=ui('Входы GT не совпадают с заданием'),GT_RELEASE_SUPERSEDED=ui('Выбрана новая замороженная версия GT'),FROZEN_SAMPLE_REQUIRED=ui('Нет актуального frozen состава TRAIN/CHECK'),SAMPLE_MEMBERSHIP_MISMATCH=ui('Изменилась роль или принадлежность сцены'),SAMPLE_LINEAGE_CHANGED=ui('Изменилась версия выборки'))
REASONS['PROJECT_REPORT_RELEASE_UNVERIFIED']=ui('Не подтверждены обязательные файлы версии отчёта')
REASONS.update(REFERENCE_DRAFT_CHANGED=ui('Черновик изменён: для новых сечений и обучения нужна повторная проверка и фиксация'),GT_DRAFT_STATE_UNVERIFIED=ui('Не удалось проверить соответствие текущего черновика frozen GT'))
REASONS['INSPECTION_PROFILE_CHANGED']=ui('Изменилась версия проверки связей; старые данные сохранены, новые связи требуют подтверждения')


class DependencyDialog(QDialog):
    busyChanged=Signal(bool);navigate=Signal(int);progressChanged=Signal(int,int,str)
    def __init__(self,directory,parent=None):
        super().__init__(parent);self.directory=Path(directory);self.previous=self.current=self.result=None;self.busy=False;self.task=None;self.close_pending=False
        self.commit_binding=self.commit_relocation=None
        self.cancel_event=Event();self.pending_result=None;self.live_changed=False
        with sqlite3.connect((self.directory/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:self.project_id=json.loads(db.execute("SELECT value FROM metadata WHERE key='id'").fetchone()[0])
        self.setWindowTitle(ui('Актуальность результатов · T56'));self.resize(1400,920);v=QVBoxLayout(self)
        note=QLabel(ui('Проверка показывает изменившиеся зависимости и порядок новых поколений. Она не запускает расчёт. '
            'Старые GT, модели и отчёты сохраняются; научная квалификация и доступ к CHECK проверяются отдельно.'))
        note.setWordWrap(True);v.addWidget(note)
        row=QHBoxLayout();self.capture=QPushButton(ui('Сохранить текущее состояние'));self.check=QPushButton(ui('Сверить с проектом'));self.open=QPushButton(ui('Открыть снимок…'));self.attach=QPushButton(ui('Подключить готовый результат…'))
        self.budget=QSpinBox();self.budget.setRange(1,65536);self.budget.setValue(2048);self.budget.setSuffix(ui(' МиБ'))
        for w in (self.capture,self.check,self.open,self.attach):row.addWidget(w)
        row.addStretch()
        v.addLayout(row);row=QHBoxLayout();self.history=QComboBox();self.history.setMinimumContentsLength(32);self.pick=QPushButton(ui('Выбрать сохранённый снимок'));row.addWidget(QLabel(ui('Предыдущее состояние')));row.addWidget(self.history,1);row.addWidget(self.pick);v.addLayout(row)
        row=QHBoxLayout();self.sources=QComboBox();self.relocate=QPushButton(ui('Указать новое расположение того же файла…'));row.addWidget(QLabel(ui('Источник')));row.addWidget(self.sources,1);row.addWidget(self.relocate);v.addLayout(row)
        row=QHBoxLayout();self.stop=QPushButton(ui('Отменить проверку'));self.progress=QProgressBar();self.progress.setRange(0,1);self.progress.setValue(0);self.progress.setTextVisible(False)
        for w in (QLabel(ui('Бюджет файлов')),self.budget,self.progress,self.stop):row.addWidget(w)
        row.setStretchFactor(self.progress,1);v.addLayout(row)
        self.snapshot_info=QLabel(ui('Сравнение ещё не выполнено.'));self.snapshot_info.setWordWrap(True);v.addWidget(self.snapshot_info)
        self.summary=QLabel(ui('Сохраните исходное состояние, затем измените входы и выполните сверку. Непроверенный файл не считается пригодным для reuse.'))
        self.summary.setWordWrap(True);self.summary.setStyleSheet('background:#e4edf7;padding:12px');v.addWidget(self.summary)
        self.message=QLabel('');self.message.setWordWrap(True);self.message.setTextFormat(Qt.PlainText);v.addWidget(self.message)
        row=QHBoxLayout();self.filter=QComboBox();self.filter.addItems([ui('Все узлы'),ui('Изменённые / новые'),ui('Не подтверждены'),ui('Можно сохранить'),ui('Только история')]);self.search=QLineEdit();self.search.setPlaceholderText(ui('Найти результат, этап или причину'));self.visible_count=QLabel('');row.addWidget(self.filter);row.addWidget(self.search,1);row.addWidget(self.visible_count);v.addLayout(row)
        self.tabs=QTabWidget();self.matrix=table([ui('Результат'),ui('Этап'),ui('Актуальность'),ui('Действие'),ui('Причина')]);self.matrix.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);self.matrix.horizontalHeader().setStretchLastSection(True)
        for i,width in enumerate((310,130,230,175,360)):self.matrix.setColumnWidth(i,width)
        self.tabs.addTab(self.matrix,ui('Зависимости'));self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.tabs.addTab(self.detail,ui('Причина и цепочка'));self.plan=QPlainTextEdit();self.plan.setReadOnly(True);self.tabs.addTab(self.plan,ui('План новых поколений'));v.addWidget(self.tabs,1)
        row=QHBoxLayout();self.goto=QPushButton(ui('Перейти к затронутому шагу'));self.export=QPushButton(ui('Экспорт сравнения снимков…'));row.addWidget(self.goto);row.addStretch();row.addWidget(self.export);v.addLayout(row)
        self.capture.clicked.connect(self.save_current);self.check.clicked.connect(self.compare_current);self.open.clicked.connect(self.open_snapshot);self.pick.clicked.connect(self.pick_history);self.attach.clicked.connect(self.attach_result);self.export.clicked.connect(self.save_export);self.goto.clicked.connect(self.go)
        self.relocate.clicked.connect(self.relocate_source)
        self.stop.clicked.connect(self.cancel_operation);self.progressChanged.connect(self.report_progress)
        self.filter.currentIndexChanged.connect(self.populate);self.search.textChanged.connect(self.populate);self.matrix.currentCellChanged.connect(self.selected)
        for b in self.findChildren(QtWidgets.QPushButton):b.setAutoDefault(False);b.setDefault(False)
        self.refresh_history();self.refresh_sources();self.update_buttons()

    def refresh_sources(self):
        self.sources.clear()
        with sqlite3.connect((self.directory/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
            for value, in db.execute("SELECT value FROM records WHERE kind='file' ORDER BY id"):
                record=json.loads(value);self.sources.addItem(Path(record['path']).name,record)

    def refresh_history(self):
        self.history.clear();selected=-1
        for p in artifacts.history(self.directory):
            self.history.addItem(datetime.fromtimestamp(p.stat().st_mtime).strftime('%d.%m %H:%M:%S')+' · '+p.parent.name[:16],str(p))
            if self.previous and p.parent.name==self.previous['id']:selected=self.history.count()-1
        if selected>=0:self.history.setCurrentIndex(selected)

    def update_buttons(self):
        for w in (self.capture,self.open,self.attach,self.budget,self.history,self.pick):w.setEnabled(not self.busy)
        self.sources.setEnabled(not self.busy);self.relocate.setEnabled(not self.busy and self.sources.count()>0)
        self.check.setEnabled(not self.busy and self.previous is not None);self.export.setEnabled(not self.busy and self.result is not None)
        self.goto.setEnabled(not self.busy and self.matrix.currentRow()>=0 and self.result is not None)
        self.stop.setEnabled(self.busy and not self.cancel_event.is_set())

    def report_progress(self,done,total,message):
        if self.busy:
            self.progress.setRange(0,total if total else 0);self.progress.setValue(done)
            self.message.setText((ui('Отмена запрошена. ') if self.cancel_event.is_set() else ui('Закрытие после завершения проверки. ') if self.close_pending else '')+message+ui(' · узлов: ')+str(done))

    def cancel_operation(self):
        if self.busy:
            self.cancel_event.set();self.stop.setEnabled(False);self.message.setText(ui('Отмена запрошена; ожидаем безопасного завершения проверки. Прежние снимки сохраняются.'))

    def capture_project(self,budget):
        return inventory.capture(self.directory,max_bytes=budget,cancel=self.cancel_event,progress=self.progressChanged.emit)

    def mark_unchecked(self):
        self.live_changed=True
        self.summary.setText(ui('Проект изменён после последней сверки. Таблица и экспорт относятся к прежним снимкам; нажмите «Сверить с проектом».'))

    def artifact(self,fn,accept):
        if self.busy:return
        self.cancel_event=Event();self.busy=True;self.busyChanged.emit(True);self.message.setText(ui('Проверка фактических файлов и зависимостей…'));self.progress.setRange(0,0);self.update_buttons();task=ArtifactTask(fn,self);self.task=task
        def done():
            self.task=None;self.busy=False
            if self.cancel_event.is_set():self.message.setText(ui('Проверка отменена. Прежние снимки и результаты сохранены; новая пригодность не заявляется.'))
            elif task.error:self.message.setText(ui('Проверка не выполнена · ')+getattr(task.error,'code',type(task.error).__name__)+' · '+str(task.error))
            else:
                try:accept(task.value)
                except Exception as error:self.message.setText(ui('Операция не выполнена · ')+getattr(error,'code',type(error).__name__)+' · '+diagnostic(error))
            task.deleteLater();self.progress.setRange(0,1);self.progress.setValue(1);self.update_buttons();self.busyChanged.emit(False)
            if self.pending_result is not None:super(DependencyDialog,self).done(self.pending_result)
            elif self.close_pending:self.close()
        task.finished.connect(done);task.start()

    def save_current(self):
        budget=self.budget.value()*1024**2
        def save():
            from .core import check_cancel
            value=self.capture_project(budget);check_cancel(self.cancel_event);return value,artifacts.publish(self.directory,value)
        def accept(value):
            self.previous,self.current=value[0],value[0];self.result=graph.assess(self.previous,self.current);self.refresh_history();self.message.setText(ui('Исходное состояние сохранено · ')+str(value[1]));self.render()
        self.artifact(save,accept)

    def compare_current(self):
        previous=self.previous;budget=self.budget.value()*1024**2
        def compare():
            from .core import check_cancel
            current=self.capture_project(budget);check_cancel(self.cancel_event);artifacts.publish(self.directory,current);return current,graph.assess(previous,current)
        def accept(value):self.current,self.result=value;self.refresh_history();self.message.setText(ui('Сверка завершена. Старые результаты и предыдущий снимок сохранены.'));self.render()
        self.artifact(compare,accept)

    def choose_snapshot(self,path):
        def accept(value):
            if value['project_id']!=self.project_id:
                from .core import RouteError
                raise RouteError('DEPENDENCY_PROJECT_MISMATCH',ui('Это снимок другого проекта. Прежняя проверка сохранена.'))
            self.previous=value;self.current=self.result=None;self.matrix.setRowCount(0);self.plan.clear();self.detail.clear();self.summary.setText(ui('Выбран снимок ')+value['id'][:16]+ui('. «Сверить с проектом» проверит текущие bytes и зависимости.'));self.message.clear()
            self.snapshot_info.setText(ui('Предыдущий снимок: ')+self.snapshot_label(value));self.refresh_history();self.visible_count.clear()
        self.artifact(lambda:artifacts.read_snapshot(path),accept)

    def pick_history(self):
        if self.history.currentData():self.choose_snapshot(self.history.currentData())

    def open_snapshot(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Сохранённый снимок зависимостей'),'','snapshot.json (*.json)')
        if path:self.choose_snapshot(path)

    def attach_result(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Готовый T53/T54/T55 или отчёт проекта'),'','manifest.json / report_release.json (*.json)')
        if path:
            def accept(value):
                if self.commit_binding is None:raise RuntimeError(ui('Не подключён обработчик сохранения результата.'))
                self.commit_binding(value);self.mark_unchecked();self.message.setText(ui('Готовый результат подключён. Сохраните или сверьте состояние; живые upstream-источники не объявляются проверенными по архиву.'))
            self.artifact(lambda:inventory.bind_report(path),accept)

    def relocate_source(self):
        record=self.sources.currentData()
        if record is None:return
        path,_=QFileDialog.getOpenFileName(self,ui('Новое расположение прежних bytes'),str(Path(record['path']).parent),ui('Исходный файл (*)'))
        if path:
            from .source_locator import prepare_relocation
            def accept(value):
                if self.commit_relocation is None:raise RuntimeError(ui('Не подключён обработчик регистрации исходника.'))
                self.commit_relocation(value);self.refresh_sources();self.mark_unchecked();self.message.setText(ui('Переезд подтверждён полным SHA256. Научная версия и bytes прежние. «Сверить с проектом» покажет независимые результаты.'))
            self.artifact(lambda:prepare_relocation(record,path,cancel=self.cancel_event),accept)

    @staticmethod
    def snapshot_label(value):
        return datetime.fromtimestamp(value['created_at']).strftime('%d.%m.%Y %H:%M:%S')+' · '+value['id'][:16]

    def render(self):
        self.node_details={v['key']:v for value in (self.previous,self.current) if value for v in value['nodes']}
        self.live_changed=False;self.snapshot_info.setText(ui('Снимки: ')+self.snapshot_label(self.previous)+' → '+self.snapshot_label(self.current))
        r=self.result;self.summary.setText(ui('В сохранённом сравнении подтверждено {0}/{1} узлов. Отсутствие проверки не означает устаревание или нулевой результат. План не исполняется автоматически.',
                    (r['verified_reusable']), (r['expected']))+
            (ui(' Сменился профиль проверки связей; новые связи подтверждаются отдельно.') if r.get('inspection_profile_changed') else ''))
        names={v['key']:self.row_label(v) for v in r['rows']}
        self.plan.setPlainText(join_text('\n\n', (str(i+1)+'. '+names[p['key']]+' · '+ACTIONS.get(p['action'],p['action'])+
            (ui('\n   Сначала: ')+join_text(', ', (names.get(k,k) for k in p['depends_on'])) if p['depends_on'] else '') for i,p in enumerate(r['recompute_plan']))) or ui('Пересчёт не требуется: все текущие зависимости и payload проверены.'))
        self.populate()

    def row_label(self,row,*,full=False):
        """Distinct immutable versions remain visible even with identical titles."""
        value=getattr(self,'node_details',{}).get(row['key'],{})
        if value.get('scope',{}).get('kind')!='REGISTERED_IMMUTABLE_RESULT':return row['label']
        inputs=value.get('inputs',{});uid=next((inputs[k] for k in ('id','manifest_id','study_id','snapshot') if isinstance(inputs.get(k),str)),None)
        view=inputs.get('view_profile');profile={'T55_TYPED_VIEW_V2':'V2','T55_TYPED_VIEW_V3':'V3'}.get(view) if isinstance(view,str) else None
        return join_text(' · ', (str(v) for v in (profile,uid if full or uid is None else uid[:12],row['label']) if v))

    def populate(self,*_):
        if self.result is None:return
        selected=self.rows[self.matrix.currentRow()]['key'] if 0<=self.matrix.currentRow()<len(getattr(self,'rows',[])) else None
        mode=self.filter.currentIndex();text=self.search.text().casefold();rows=[]
        for r in self.result['rows']:
            visible=mode==0 or mode==1 and r['state'] in ('STALE','NEW') or mode==2 and r['state']=='UNVERIFIED' or mode==3 and r['reuse_allowed'] or mode==4 and r['state']=='HISTORICAL_ONLY'
            searchable=json.dumps(r,ensure_ascii=False)+' '+self.row_label(r,full=True)+' '+STAGES[r['stage']]+' '+LABELS[r['state']]+' '+ACTIONS[r['action']]+' '+join_text(' ', (REASONS.get(c['reason'],c['reason']) for c in r['causes']))
            if visible and (not text or text in searchable.casefold()):rows.append(r)
        self.rows=rows;self.matrix.setRowCount(len(rows))
        for i,r in enumerate(rows):
            reason=join_text('; ', (REASONS.get(c['reason'],c['reason'])+' · '+c['origin'] for c in r['causes']))
            values=[self.row_label(r),STAGES[r['stage']],LABELS[r['state']],ACTIONS[r['action']],reason or ui('Совпадают проверенные зависимости')]
            for j,value in enumerate(values):
                item=QTableWidgetItem(value);item.setToolTip(value+'\n'+self.row_label(r,full=True)+'\n'+r['key'])
                if j==2:item.setBackground(QColor(dict(REUSE_VERIFIED='#e3f2e7',UNVERIFIED='#fff2d6',STALE='#fbe3df',NEW='#e6eefb',HISTORICAL_ONLY='#eeeeee')[r['state']]))
                self.matrix.setItem(i,j,item)
        self.visible_count.setText(ui('Показано: ')+str(len(rows))+'/'+str(len(self.result['rows'])))
        if rows:
            self.matrix.setCurrentCell(next((i for i,r in enumerate(rows) if r['key']==selected),0),0);self.selected(self.matrix.currentRow())
        else:self.detail.clear()
        self.update_buttons()

    def selected(self,row,*_):
        if 0<=row<len(getattr(self,'rows',[])):
            value=self.rows[row];names={v['key']:self.row_label(v) for v in self.result['rows']}
            self.detail.setPlainText(self.row_label(value,full=True)+'\n'+LABELS[value['state']]+'\n'+ACTIONS[value['action']]+'\n\n'+
                join_text('\n\n', (REASONS.get(c['reason'],c['reason'])+ui('\nПоле: ')+c['path']+ui('\nЦепочка: ')+join_text(' → ', (names.get(k,k) for k in c['trace']))+
                (ui('\nПрежде: ')+str(c['before'])+ui('\nСейчас: ')+str(c['after']) if 'before' in c else '') for c in value['causes']))+
                ui('\n\nНаучная квалификация и доступ к CHECK этой проверкой не предоставляются.'))
        self.update_buttons()

    def go(self):
        row=self.matrix.currentRow()
        if 0<=row<len(getattr(self,'rows',[])):
            value=self.rows[row]
            # Old immutable snapshots used one-based addresses for these rows.
            step={'ANNOTATION':5,'TRAIN_GT':5,'CHECK_GT':5,'SECTIONS':6}.get(value['stage'],value.get('step'))
            if value['key'].startswith('annotation-view/'):step=5
            if step is not None:self.navigate.emit(step);self.close()

    def save_export(self):
        default=str(self.directory/('dependency-'+self.current['id'][:12]+'.zip'))
        path,_=QFileDialog.getSaveFileName(self,ui('Проверка и план новых поколений'),default,'ZIP (*.zip)')
        if path:self.artifact(lambda:artifacts.export_assessment(self.previous,self.current,path),lambda v:self.message.setText(ui('Пакет сохранён · ')+v['path']+' · SHA256 '+v['sha256']))

    def closeEvent(self,event):
        if self.busy:self.close_pending=True;self.message.setText(ui('Ожидаем окончания проверки; прежние результаты сохраняются.'));event.ignore();return
        super().closeEvent(event)

    def done(self,result):
        if self.busy:
            self.pending_result=result;self.close_pending=True;self.message.setText(ui('Ожидаем завершения проверки перед закрытием; снимки сохраняются.'));return
        super().done(result)

    def reject(self):self.done(QDialog.Rejected)

    def accept(self):self.done(QDialog.Accepted)
