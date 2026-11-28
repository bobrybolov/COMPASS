"""Visible whole synthetic 3D lifecycle; no human references are requested."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json
import time

from PySide6.QtCore import Signal,QTimer,QUrl
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import text_value, QWidget, QLabel, QPushButton, QComboBox, QSpinBox, QPlainTextEdit, QTableWidget, QTableWidgetItem, QTextBrowser, QTabWidget

from .datasets import inside
from .synthetic_route import STAGES

PHASE_NAMES={'PREPARE':ui('3D-данные, сечения, flows'),'BASELINE':ui('Исходная 3D-оценка'),'INNER':ui('Взаимные TRAIN folds'),
             'SELECT':ui('Выбор длительности'),'FINAL':ui('Новое финальное обучение'),'APPLY':ui('Применение к новому объёму'),
             'REPORT':ui('Отчёт и маски'),'COMPLETE':ui('Цикл завершён')}


class SyntheticRoutePage(QWidget):
    startRequested=Signal(object)
    resumeRequested=Signal(object)
    controlRequested=Signal(object)
    failed=Signal(object)

    def __init__(self,options):
        super().__init__();self.project=None;self.busy=False;self.active_run=None;self.options=options
        self._rendered=None;self._shown_run=None
        root=QVBoxLayout(self)
        label=QLabel(ui('Сквозной цикл без человеческой разметки: две синтетические TRAIN и отдельный объём применения. '
                     'Полный Cellpose либо прежняя тестовая сеть; результаты на фантомах не регистрируются как научная модель C.'))
        label.setWordWrap(True);root.addWidget(label)
        mode_row=QHBoxLayout();self.model_mode=QComboBox()
        self.model_mode.addItem(ui('Полный Cellpose cpsam_v2 · CPU float32'),'full_cellpose')
        self.model_mode.addItem(ui('Маленькая тестовая сеть · прежний режим'),'miniature')
        self.mode_note=QLabel();self.mode_note.setWordWrap(True)
        mode_row.addWidget(self.model_mode);mode_row.addWidget(self.mode_note,1);root.addLayout(mode_row)
        row=QHBoxLayout();self.cycles=QSpinBox();self.cycles.setRange(1,2);self.cycles.setValue(1)
        self.clip=QComboBox();self.clip.addItem(ui('Ограничивать [0, 1]'),True);self.clip.addItem(ui('Сохранять хвосты'),False)
        self.start=QPushButton(ui('Пройти весь 3D-цикл'))
        self.exposure_label=QLabel(ui('Проверок / updates на fold'))
        for w in [self.exposure_label,self.cycles,QLabel('Clipping'),self.clip,self.start]:row.addWidget(w)
        root.addLayout(row)
        row=QHBoxLayout();self.runs=QComboBox();self.runs.setMinimumContentsLength(26)
        self.pause=QPushButton(ui('Пауза цикла'));self.resume=QPushButton(ui('Продолжить цикл'));self.cancel=QPushButton(ui('Отменить цикл'))
        self.open_report=QPushButton(ui('Открыть результат'))
        for w in [self.runs,self.pause,self.resume,self.cancel,self.open_report]:row.addWidget(w)
        root.addLayout(row)
        self.views=QTabWidget();root.addWidget(self.views,1)
        overview=QWidget();layout=QVBoxLayout(overview)
        self.summary=QLabel(ui('Ещё нет сквозных запусков.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.table=QTableWidget(0,4);self.table.setHorizontalHeaderLabels([ui('3D-проверка'),'Updates/fold','A→B AP50 / AP75','B→A AP50 / AP75'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setMaximumHeight(180);layout.addWidget(self.table)
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);layout.addWidget(self.detail,1)
        self.views.addTab(overview,ui('Этапы и 3D-проверка'))
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False);self.views.addTab(self.report,ui('Модель, применение и отчёт'))
        self.start.clicked.connect(self._start)
        self.model_mode.currentIndexChanged.connect(self._mode_changed);self._mode_changed()
        self.pause.clicked.connect(lambda:self._control('PAUSE'));self.cancel.clicked.connect(lambda:self._control('CANCEL'))
        self.resume.clicked.connect(lambda:self.resumeRequested.emit(self.runs.currentData()))
        self.open_report.clicked.connect(self.show_report);self.runs.currentIndexChanged.connect(self.refresh)
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.refresh);self.timer.start()
        self.set_project(None)

    def _start(self):
        o=self.options()
        full=self.model_mode.currentData()=='full_cellpose'
        self.startRequested.emit({'seed':o['seed'],'microbatch':1 if full else o['microbatch'],'threads':2 if full else o['threads'],
                                  'cycles':self.cycles.value(),'clip':self.clip.currentData(),'model_mode':self.model_mode.currentData()})

    def _mode_changed(self,*_):
        full=self.model_mode.currentData()=='full_cellpose'
        self.cycles.setRange(1,2 if full else 8);self.cycles.setValue(1 if full else 3)
        self.exposure_label.setText(ui('Проверок / updates на fold') if full else ui('Полных циклов проверки'))
        self.mode_note.setText(ui('Полный профиль: microbatch 1, CPU 2, одна модель в памяти, checkpoints на диске. '
             '1–2 updates — ограниченная экспозиция; полный цикл M=16.') if full else ui('Прежняя маленькая сеть; CPU/microbatch задаются на вкладке «Проверка исполнителя».'))

    def _control(self,intent):
        path=self.active_run if self.busy else self.runs.currentData()
        if path:self.controlRequested.emit({'path':path,'intent':intent})

    def set_project(self,project):
        if project is not self.project:
            self.project=project;self.active_run=None;self.runs.clear();self.table.setRowCount(0)
            self._rendered=None;self._shown_run=None
            self.detail.clear();self.report.clear();self.report.clearHistory();self.summary.setText(ui('Ещё нет сквозных запусков.'))
        self.refresh_runs();self.set_busy(self.busy)

    def refresh_runs(self):
        old=self.active_run or self.runs.currentData();self.runs.blockSignals(True);self.runs.clear()
        if self.project:
            for r in sorted(self.project.list('synthetic_route')+self.project.list('full_cellpose_route'),key=lambda r:r.get('created_at','')):
                self.runs.addItem((ui('CELLPOSE ПОЛНЫЙ · ') if r.get('model_kind')=='FULL_CPSAM_V2' else ui('СИНТЕТИКА 3D · '))+r['id'][:8],r['path'])
        index=self.runs.findData(old)
        if index>=0:self.runs.setCurrentIndex(index)
        elif self.runs.count():self.runs.setCurrentIndex(self.runs.count()-1)
        self.runs.blockSignals(False);self.refresh()

    def set_busy(self,busy):
        self.busy=busy
        for w in [self.start,self.cycles,self.clip,self.runs,self.model_mode]:w.setEnabled(self.project is not None and not busy)
        self.refresh()

    def refresh(self,*_):
        relative=self.active_run if self.busy and self.active_run else self.runs.currentData()
        if self.project is not None and relative:
            try:
                directory=inside(self.project.directory,relative)
                stamp=tuple((directory/n).read_text() if (directory/n).exists() else ''
                            for n in ['run.json','plan.json','control.json','view.json'])
                expired=time.time()>=json.loads(stamp[1])['deadline_unix']
                key=(str(directory),self.busy,self.active_run,expired,stamp)
                if key==self._rendered:return
                if str(directory)!=self._shown_run:
                    self.report.clear();self.report.clearHistory();self.views.setCurrentIndex(0)
                    self._shown_run=str(directory)
                self._rendered=key
            except Exception:self._rendered=None
        self.pause.setEnabled(self.busy and self.active_run is not None)
        self.cancel.setEnabled(self.busy and self.active_run is not None)
        if self.project is None or not relative:
            self.resume.setEnabled(False);self.open_report.setEnabled(False);return
        try:
            directory=inside(self.project.directory,relative)
            state=json.loads((directory/'run.json').read_text());plan=json.loads((directory/'plan.json').read_text())
            intent=json.loads((directory/'control.json').read_text())['intent']
            displayed_state=state['state']
            if self.busy and state['state']=='RUNNING' and intent in ('PAUSE','CANCEL'):
                displayed_state=(ui('Пауза запрошена') if intent=='PAUSE' else ui('Отмена запрошена'))+ui(' · сохраняется текущий шаг')
                self.pause.setEnabled(False)
                if intent=='CANCEL':self.cancel.setEnabled(False)
            self.summary.setText(ui('{0} · {1} · {2}\nUpdates: {3} · полных пар 3D-проверки: {4}',
                                     (state['run_id']), (displayed_state), (PHASE_NAMES.get(state['phase'], state['phase'])), (state['updates']), (state.get('validation_pairs', 0))))
            events=[]
            # GUI reads a small atomically replaced progress view, never .pt.
            view=directory/'view.json'
            if view.exists():events=json.loads(view.read_text()).get('events',[])
            self.table.setRowCount(len(events))
            for i,e in enumerate(events):
                values=[e['cycle'],e['updates']]+[f"{e['folds'][f]['AP50']:.3f} / {e['folds'][f]['AP75']:.3f}" for f in ('A_to_B','B_to_A')]
                for j,v in enumerate(values):self.table.setItem(i,j,QTableWidgetItem(text_value(v)))
            completed=state.get('completed_stages',[])
            lines=[('✓ ' if p in completed else '→ ' if p==state['phase'] else '· ')+PHASE_NAMES[p] for p in STAGES[:-1]]
            full=plan.get('model_kind')=='FULL_CPSAM_V2'
            lines += ['',ui('Зафиксировано: seed {0}, {1} {2}, clipping {3}, microbatch {4}, CPU {5}.',
                             (plan['seed']), (plan['cycles']), ('updates/fold' if full else ui('циклов')), (plan['clip']), (plan['microbatch']), (plan['threads'])),
                      ui('Контекст: core + observed halo 2; собственные P1/P99.8 каждого стека.'),
                      ui('3D-маршрут: штатный full Cellpose / dense 3D dynamics, все acquired core voxels.') if full else ui('3D-маршрут: ортогональные logits → среднее → 6-связные объекты. Только инженерный профиль.'),
                      'Checkpoint: '+str(state.get('checkpoint_generation',ui('ожидается'))),
                      'Intent: '+intent]
            if state.get('selection'):lines+=[ui('Доза: ')+json.dumps(state['selection'],ensure_ascii=False)]
            if full:lines+=[ui('Полный backbone SAM ViT-L, 24 блока, external normalize=False, CPU float32. Модель и AdamW размещаются последовательно.')]
            if state.get('application'):lines+=[ui('Применение: ')+json.dumps(state['application']['metrics'],ensure_ascii=False)]
            if state.get('error'):lines+=[ui('Ошибка: ')+json.dumps(state['error'],ensure_ascii=False)]
            expired=time.time()>=plan['deadline_unix']
            if expired and state['state']!='COMPLETE':lines+=[ui('Исходный срок истёк; создайте новый запуск.')]
            self.detail.setPlainText(join_text('\n', (lines)))
            self.resume.setEnabled(not self.busy and not expired and intent!='CANCEL' and
                state['state'] in ('PAUSED','RUNNING','FAILED') and (directory/'latest.json').exists())
            self.open_report.setEnabled(not self.busy and state['state']=='COMPLETE' and (directory/'report.html').exists())
        except Exception as error:
            self.resume.setEnabled(False);self.open_report.setEnabled(False)
            self.summary.setText(ui('Не удалось прочитать запуск: ')+diagnostic(error))

    def show_report(self):
        try:
            directory=inside(self.project.directory,self.runs.currentData())
            plan=json.loads((directory/'plan.json').read_text());path=directory/'report.html'
            if plan.get('model_kind')=='FULL_CPSAM_V2':
                from .report_view import full_report_view
                path=full_report_view(directory)
            self.report.setSource(QUrl.fromLocalFile(str(path)));self.views.setCurrentIndex(1)
        except Exception as e:self.failed.emit(e)

    def accept_run(self,result):
        self.active_run=None;self.refresh_runs();self.refresh()
        if result['state']=='COMPLETE':self.show_report()
