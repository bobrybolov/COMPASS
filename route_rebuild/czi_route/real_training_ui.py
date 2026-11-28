"""Fixed-dose training on real TRAIN; UI reads small progress files, never .pt."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import fcntl
from pathlib import Path

from PySide6.QtCore import Signal,QTimer,QUrl
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import QWidget, QLabel, QPushButton, QLineEdit, QFileDialog, QSpinBox, QComboBox, QTableWidget, QTableWidgetItem, QProgressBar, QPlainTextEdit, QTextBrowser, QTabWidget

from .core import RouteError,TARGETS
from .real_training_data import input_manifest,read
from .real_training import control_run

NAMES={'488_soma':ui('AF488 · сомы'),'647_soma':ui('AF647 · сомы'),'DAPI_nucleus':ui('DAPI · ядра')}
STATES={'PENDING':ui('Готов к запуску'),'RUNNING':ui('Выполняется'),'PAUSED':ui('Пауза'),'CANCELLED':ui('Отменён'),
        'COMPLETE':ui('Завершён'),'FAILED':ui('Ошибка'),'RESOURCE_LIMIT':ui('Ресурсный предел')}


def active(directory):
    path=Path(directory)/'owner.lock'
    if not path.exists():return False
    with path.open('rb') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
    return False


class RealTrainingPage(QWidget):
    startRequested=Signal(object)
    resumeRequested=Signal(object)
    failed=Signal(object)

    def __init__(self):
        super().__init__();self.project=None;self.busy=False;self._stamp=None
        layout=QVBoxLayout(self)
        self.recipe=QLabel(ui('P07/P08 0.4 · оба TRAIN в обучении · 9 YX + 8 ZX + 8 ZY на стек\n'
            '50 сечений/канал · 50 эпох · batch 1 · отдельные полные Cellpose-SAM от исходных весов\n'
            'Без внутренних folds, подбора длительности и CHECK. Точность модели пока неизвестна.'))
        self.recipe.setWordWrap(True);layout.addWidget(self.recipe)
        row=QHBoxLayout();self.input=QLineEdit();self.input.setPlaceholderText(ui('Манифест исправленных TRAIN из Mac'))
        self.choose=QPushButton(ui('Выбрать реальные TRAIN…'));row.addWidget(self.input,1);row.addWidget(self.choose);layout.addLayout(row)
        self.input_state=QLabel(ui('Вход ещё не выбран.'));self.input_state.setWordWrap(True);layout.addWidget(self.input_state)
        self.sources=QTableWidget(0,4);self.sources.setHorizontalHeaderLabels(['TRAIN',ui('Канал'),ui('Source Z · с 0'),ui('Статус масок')])
        self.sources.setEditTriggers(QTableWidget.NoEditTriggers);self.sources.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.sources.setMinimumHeight(210);self.sources.setMaximumHeight(230);layout.addWidget(self.sources)
        row=QHBoxLayout();self.seed=QSpinBox();self.seed.setRange(0,2**31-4097);self.seed.setValue(42)
        self.threads=QSpinBox();self.threads.setRange(1,4);self.threads.setValue(2)
        self.start=QPushButton(ui('Обучить три канала · 50 эпох'))
        for widget in (QLabel('Seed'),self.seed,QLabel(ui('Потоков CPU')),self.threads,self.start):row.addWidget(widget)
        row.addStretch();layout.addLayout(row)
        row=QHBoxLayout();self.runs=QComboBox();row.addWidget(self.runs,1)
        self.refresh_button=QPushButton(ui('Обновить'));self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'))
        for button in (self.refresh_button,self.pause,self.resume,self.cancel):row.addWidget(button)
        layout.addLayout(row)
        self.summary=QLabel(ui('Реальное обучение ещё не запускалось.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.progress=QProgressBar();self.progress.setRange(0,7500);layout.addWidget(self.progress)
        self.views=QTabWidget();self.details=QPlainTextEdit();self.details.setReadOnly(True)
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False)
        self.views.addTab(self.details,ui('Прогресс и сохранение'));self.views.addTab(self.report,ui('Отчёт обучения'))
        layout.addWidget(self.views,1)
        self.choose.clicked.connect(self.choose_input);self.input.editingFinished.connect(self.load_input)
        self.start.clicked.connect(self.request_start);self.resume.clicked.connect(lambda:self.resumeRequested.emit(self.runs.currentData()))
        self.pause.clicked.connect(lambda:self.send_control('PAUSE'));self.cancel.clicked.connect(lambda:self.send_control('CANCEL'))
        self.refresh_button.clicked.connect(self.refresh_runs);self.runs.currentIndexChanged.connect(self.refresh)
        self.views.currentChanged.connect(self.show_report)
        self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self.refresh);self.timer.start()
        self.set_project(None)

    def set_project(self,project):
        if project is not self.project:
            self.project=project;self.runs.clear();self._stamp=None;self.sources.setRowCount(0)
            self.input.setText(project.setting('real_train_input_manifest','') if project else '')
            self.details.clear();self.report.clear();self.progress.setValue(0)
            if project:self.load_input()
        self.refresh_runs();self.set_busy(self.busy)

    def choose_input(self):
        filename,_=QFileDialog.getOpenFileName(self,ui('Исправленные TRAIN'),self.input.text(),ui('Манифест JSON (*.json)'))
        if filename:self.input.setText(filename);self.load_input()

    def load_input(self):
        self.sources.setRowCount(0)
        if not self.input.text():self.input_state.setText(ui('Вход ещё не выбран.'));return
        try:
            value=input_manifest(self.input.text(),verify_files=False)
            self.sources.setRowCount(6);i=0
            for source in value['sources']:
                for target in TARGETS:
                    row=source['targets'][target];task=row['task']
                    current=read(Path(self.input.text()).parent/row['current']['file'])
                    values=[source['scene_name'],NAMES[target],str(task['source_Z']),
                        ui('Владелец: готово · review ')+str(sum(current['reviewed']))+'/9']
                    for j,text in enumerate(values):self.sources.setItem(i,j,QTableWidgetItem(text))
                    i+=1
            self.input_state.setText(ui('Выбраны 2 TRAIN × 3 канала. Используются принятые current snapshots, W и observed-контекст. '
                                    'Формальная квалификация GT не приписывается автоматически.'))
            if self.project:self.project.set_setting('real_train_input_manifest',str(Path(self.input.text()).resolve()))
        except Exception as error:
            self.input_state.setText(ui('Вход не готов: ')+diagnostic(error));self.failed.emit(error)

    def request_start(self):
        if self.project:
            self.startRequested.emit(dict(input_path=self.input.text(),seed=self.seed.value(),threads=self.threads.value()))

    def refresh_runs(self):
        old=self.runs.currentData();self.runs.blockSignals(True);self.runs.clear()
        if self.project:
            root=self.project.directory/'training/real_fixed_runs'
            for path in sorted(root.glob('*/plan.json'),key=lambda p:p.stat().st_mtime):
                relative=str(path.parent.relative_to(self.project.directory))
                self.runs.addItem(ui('Реальные TRAIN · ')+path.parent.name[:8],relative)
        index=self.runs.findData(old);self.runs.setCurrentIndex(index if index>=0 else self.runs.count()-1)
        self.runs.blockSignals(False);self.refresh()

    def set_busy(self,busy):
        self.busy=busy;self.refresh()

    def selected_directory(self):
        if self.project is None or not self.runs.currentData():return None
        path=(self.project.directory/self.runs.currentData()).resolve()
        if path.parent!=self.project.directory/'training/real_fixed_runs':
            raise RouteError('REAL_TRAIN_SCOPE',ui('Управление относится только к запуску этого проекта.'))
        return path

    def send_control(self,intent):
        try:
            directory=self.selected_directory()
            if directory:control_run(directory,intent);self.refresh()
        except Exception as error:self.failed.emit(error)

    def refresh(self,*_):
        exists=self.project is not None
        running_any=exists and any(active(p.parent) for p in
            (self.project.directory/'training/real_fixed_runs').glob('*/plan.json'))
        for control in (self.choose,self.input,self.seed,self.threads,self.start):
            control.setEnabled(exists and not self.busy and not running_any)
        self.start.setEnabled(self.start.isEnabled() and bool(self.input.text()))
        for b in (self.pause,self.resume,self.cancel):b.setEnabled(False)
        directory=self.selected_directory()
        if directory is None:
            self.summary.setText(ui('Реальное обучение ещё не запускалось.'));return
        try:
            state=read(directory/'run.json');intent=read(directory/'control.json')['intent'];running=active(directory)
            title=STATES.get(state['state'],state['state'])
            if state['state']=='RUNNING' and not running:title=ui('Процесс завершился · нужно явное продолжение')
            if running and intent!='RUN':title=ui('Пауза запрошена') if intent=='PAUSE' else ui('Отмена запрошена')
            targets=state.get('targets',{});updates=sum(v.get('update',0) for v in targets.values())
            committed=sum(v.get('committed_update',0) for v in targets.values())
            self.summary.setText(title+' · '+state.get('phase','')+'\n'+
                ui('Выполнено {0}/7500 updates; сохранено {1}. Каналы выполняются последовательно.', (updates), (committed)))
            self.progress.setValue(updates)
            frozen_plan=read(directory/'plan.json')
            interval=frozen_plan['protocols']['P08']['runtime']['checkpoint_every_updates']
            epoch_interval=interval/frozen_plan['sections_per_epoch']
            lines=[ui('P07/P08 0.4 · 50 эпох на каждый канал · оба TRAIN'),
                   ui('Одна эпоха = 50 сечений, по одному случайному фрагменту 256².'),
                   ui('AdamW · LR 1e-6 → 1e-5 за первые 10 эпох, далее 1e-5 · weight decay 0.1.'),
                   ui('Сохранение после первого обновления и каждые {0:g} эпох ({1} обновлений); доступны две последние точки.', (epoch_interval), (interval)),
                   ui('Закрытие GUI не останавливает зарегистрированный сервис. Пауза — отдельной кнопкой.'),'']
            for target in TARGETS:
                row=targets.get(target,{})
                lines.append(NAMES[target]+ui(': {0}/2500 · эпох {1:.2f}/50 · ', (row.get('update', 0)), (row.get('update', 0) / 50))+{'FULL_FORWARD_BACKWARD_ADAMW':ui('Обновление весов'),'SAVE_CHECKPOINT':ui('Сохранение контрольной точки'),'LOAD_FULL_CPSAM':ui('Загрузка модели'),'SAVE_FINAL_MODEL':ui('Сохранение финальных весов'),'COMPLETE':ui('Завершено')}.get(row.get('stage'),STATES.get(row.get('state','PENDING'),ui('Ожидание'))))
                if row.get('last_loss') is not None:lines.append(ui('  Loss {0:.5g} · последний update {1:.1f} с', (row['last_loss']), (row.get('last_update_seconds', 0))))
            if state.get('error'):lines.extend(['',ui('Ошибка: ')+str(state['error'])])
            resource=state.get('execution_resources')
            if resource:
                limits=resource['effective_resources'];lines.append(ui('Ресурсный профиль {0}: RAM до {1:.0f} ГиБ; swap до {2:.0f} ГиБ.', (resource['version']), (limits['RSS_limit_bytes'] / 1024 ** 3), (limits['swap_limit_bytes'] / 1024 ** 3)))
            guard=directory/'storage_guard.json'
            if guard.exists():
                storage=read(guard)
                if storage.get('backing_free') is not None:
                    lines.append(ui('Физический диск ВМ: свободно {0:.1f} ГиБ · контроль резерва включён.', (storage['backing_free'] / 1024 ** 3)))
            lines.extend(['',ui('Точность/прирост: не оценивались. CHECK не используется.'),str(directory)])
            text=join_text('\n', (lines))
            if text!=self.details.toPlainText():self.details.setPlainText(text)
            self.pause.setEnabled(running and intent=='RUN')
            self.cancel.setEnabled(intent!='CANCEL' and state['state'] not in ('COMPLETE','CANCELLED'))
            self.resume.setEnabled(not running and not self.busy and intent!='CANCEL' and state['state'] not in ('COMPLETE','CANCELLED','PENDING'))
            self.show_report()
        except Exception as error:
            self.summary.setText(ui('Состояние недоступно: ')+diagnostic(error))

    def show_report(self,*_):
        directory=self.selected_directory()
        if directory and self.views.currentIndex()==1 and (directory/'training_report.html').exists():
            path=directory/'training_report.html';stamp=(str(path),path.stat().st_mtime_ns)
            if stamp!=self._stamp:self._stamp=stamp;self.report.setSource(QUrl.fromLocalFile(str(path)))
