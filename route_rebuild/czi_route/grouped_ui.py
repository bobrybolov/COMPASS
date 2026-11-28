"""T52 operator lifecycle; only JSON progress is read on the GUI thread."""
from __future__ import annotations

from .ui_text import ui

from pathlib import Path
import time

from PySide6.QtCore import QThread, Signal, QTimer, QUrl, QStandardPaths
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QLabel, QPushButton, QSpinBox, QPlainTextEdit, QTextBrowser, QTabWidget, QFileDialog

from . import grouped_run as api
from .process import execute_worker


class GroupTask(QThread):
    result = Signal(object)
    failed = Signal(object)

    def __init__(self, python, root, parent=None):
        super().__init__(parent)
        self.python, self.root = python, root

    def run(self):
        try:
            value = execute_worker(self.python, dict(operation='grouped_training', run_directory=str(self.root)),
                                   self.root/'worker-transport', timeout=21630)
            self.result.emit(value)
        except Exception as error:
            self.failed.emit(error)


class ArtifactTask(QThread):
    def __init__(self, function, parent=None):
        super().__init__(parent)
        self.function, self.value, self.error = function, None, None

    def run(self):
        try: self.value = self.function()
        except Exception as error: self.error = error


class GroupTrainingDialog(QDialog):
    busyChanged = Signal(bool)

    def __init__(self, parent_plan, scenario, target, context, parent=None):
        super().__init__(parent)
        self.parent_plan, self.scenario, self.target = Path(parent_plan), scenario, target
        self.context = context
        self.root = self.output = self.task = None
        self.busy = self.close_pending = self.artifact_busy = False
        self.source_valid = True
        self._shown_report = None
        self.setWindowTitle(ui('T52 · Групповое обучение SYN · ')+scenario+' / '+target)
        self.resize(1200, 850)
        layout = QVBoxLayout(self)
        self.note = QLabel(ui('Два встречных inner-fit и новый final-fit от одной базы. Только SYN и маленькая тестовая сеть; '
            'полный Cellpose/P19 science не квалифицирован. CHECK не создаётся и не раскрывается; остальные41ячейки NOT_RUN.'))
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        row = QHBoxLayout()
        self.choose = QPushButton(ui('Каталог research jobs…'))
        self.cycles = QSpinBox()
        self.cycles.setRange(1, 4)
        self.cycles.setValue(2)
        self.start = QPushButton(ui('Новый SYN-запуск'))
        self.open_run = QPushButton(ui('Открыть запуск / ZIP…'))
        for w in (self.choose, QLabel(ui('Проходов для нового запуска')), self.cycles, self.start, self.open_run): row.addWidget(w)
        layout.addLayout(row)
        self.location = QLabel(ui('Выберите отдельный каталог результата. Предыдущие планы/запуски сохраняются.'))
        self.location.setWordWrap(True)
        layout.addWidget(self.location)
        self.action_note = QLabel('')
        self.action_note.setWordWrap(True)
        self.action_note.setStyleSheet('color:#6c3b11')
        layout.addWidget(self.action_note)
        row = QHBoxLayout()
        self.pause = QPushButton(ui('Пауза'))
        self.resume = QPushButton(ui('Продолжить от checkpoint'))
        self.cancel = QPushButton(ui('Отменить запуск'))
        self.export = QPushButton(ui('Экспорт результата ZIP…'))
        for w in (self.pause, self.resume, self.cancel, self.export): row.addWidget(w)
        layout.addLayout(row)
        self.summary = QLabel(ui('Ожидает запуска. Фактических траекторий0; CHECK закрыт.'))
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet('background:#e5edf8;padding:12px')
        layout.addWidget(self.summary)
        self.views = QTabWidget()
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.report = QTextBrowser()
        self.report.setOpenExternalLinks(False)
        self.views.addTab(self.detail, ui('Состав, прогресс и происхождение'))
        self.views.addTab(self.report, ui('Завершённый результат'))
        layout.addWidget(self.views, 1)
        self.choose.clicked.connect(self.choose_output)
        self.start.clicked.connect(self.create)
        self.open_run.clicked.connect(self.open_existing)
        self.pause.clicked.connect(lambda: self.control('PAUSE'))
        self.cancel.clicked.connect(lambda: self.control('CANCEL'))
        self.resume.clicked.connect(self.execute)
        self.export.clicked.connect(self.save_zip)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def choose_output(self):
        name = QFileDialog.getExistingDirectory(self, ui('Отдельный каталог исследовательских запусков'))
        if name:
            self.output = Path(name)
            self.location.setText(str(self.output))
            self.refresh()

    def create(self):
        try:
            self.action_note.clear()
            self.root = api.create_run(self.parent_plan, self.output, self.scenario, self.target, cycles=self.cycles.value())
            self._clear_report()
            self.views.setCurrentIndex(0)
            self.execute()
        except Exception as error: self.failed(error)

    def execute(self):
        if self.busy or self.root is None: return
        try:
            self.action_note.clear()
            python = self.context()
            api.control(self.root, 'RUN')
            self.task = GroupTask(python, self.root, self)
            self.task.result.connect(lambda _: self.refresh())
            self.task.failed.connect(self.failed)
            self.task.finished.connect(self.settled)
            self.busy = True
            self.busyChanged.emit(True)
            self.refresh()
            self.task.start()
        except Exception as error: self.failed(error)

    def settled(self):
        self.busy = False
        task, self.task = self.task, None
        if task: task.deleteLater()
        self.refresh()
        self.busyChanged.emit(False)
        if self.close_pending: self.close()

    def control(self, intent):
        if self.root is None or self.artifact_busy: return
        try:
            api.control(self.root, intent)
            self.summary.setText((ui('Пауза') if intent == 'PAUSE' else ui('Отмена'))+ui(' запрошена · ожидаем полного update и сохранения состояния.'))
            self.refresh()
        except Exception as error: self.failed(error)

    def failed(self, error):
        message = 'UNAVAILABLE · '+getattr(error, 'code', type(error).__name__)+' · '+str(error)
        self.action_note.setText(message)
        if self.root is None:
            self.summary.setText(ui('Источник не открыт. Выберите сохранённый запуск или ZIP результата.'))
        # Operation errors remain visible across progress polling. A failed
        # export does not erase a valid prior result or masquerade as success.

    def _artifact(self, function, accept):
        if self.busy: return
        self.action_note.setText(ui('Проверка файлов…'))
        task = ArtifactTask(function, self)
        self.task = task
        self.busy = self.artifact_busy = True
        self.busyChanged.emit(True)
        self.refresh()
        def done():
            self.busy = self.artifact_busy = False
            self.task = None
            if task.error is not None:
                self.failed(task.error)
            else:
                self.action_note.clear()
                try: accept(task.value)
                except Exception as error: self.failed(error)
            task.deleteLater()
            self.refresh()
            self.busyChanged.emit(False)
            if self.close_pending: self.close()
        task.finished.connect(done)
        task.start()

    def _clear_source(self):
        self.root = self.output = None
        self.source_valid = False
        self.location.setText(ui('Источник не открыт.'))
        self.summary.setText(ui('Источник не открыт. Выберите сохранённый запуск или ZIP результата.'))
        self._clear_report(); self.detail.clear()
        self.refresh()

    def _clear_report(self):
        self._shown_report = None
        self.report.clear()
        self.report.clearHistory()

    def open_existing(self):
        name, _ = QFileDialog.getOpenFileName(self, ui('Открыть исследовательский запуск или экспорт T52'), '', ui('Запуск или ZIP (plan.json *.zip)'))
        if name:
            self._clear_source()
            def load():
                cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-grouped-results'
                root = api.import_result(name, cache) if Path(name).suffix.lower()=='.zip' else Path(name).parent
                api.validate_run(root)
                if (root/'result/manifest.json').exists(): api.validate_result(root)
                return root
            self._artifact(load, self.accept_existing)

    def accept_existing(self, root):
        root = Path(root)
        plan, _, _ = api.validate_run(root)
        if (root/'result/manifest.json').exists(): api.validate_result(root)
        self.root = root
        self.source_valid = True
        self.output = None
        self.parent_plan = root/'bound_plan'
        self.scenario, self.target = plan['scenario_id'], plan['target']
        self.cycles.setValue(plan['cycles'])
        self.setWindowTitle(ui('T52 · Групповое обучение SYN · ')+self.scenario+' / '+self.target)
        self._clear_report()
        self.refresh()

    def refresh(self):
        for w in (self.choose, self.cycles, self.open_run): w.setEnabled(not self.busy)
        self.start.setEnabled(not self.busy and self.source_valid and self.output is not None and self.context is not None)
        self.pause.setEnabled(self.busy and not self.artifact_busy)
        self.cancel.setEnabled(self.busy and not self.artifact_busy)
        self.resume.setEnabled(False)
        self.export.setEnabled(False)
        if self.root is None: return
        try:
            status, plan = api.read(self.root/'run.json'), api.read(self.root/'plan.json')
            portable = not (self.root/'control.json').exists()
            if portable:
                # A frozen export intentionally has no mutable control or
                # optimizer checkpoint. Validate it, then permit readback only.
                if status['state'] != 'COMPLETE':
                    raise ValueError(ui('Неполный запуск без control.json не является переносимым результатом.'))
                # The result is validated before first display below and on
                # every export, not rehashed on each progress-timer tick.
                intent = dict(intent='READ_ONLY_RESULT')
            else:
                intent = api.read(self.root/'control.json')
            self.location.setText(str(self.root))
            state = status['state']
            names = dict(COMPLETE=ui('Завершено'), RUNNING=ui('Выполняется'), PENDING=ui('Ожидает'), PAUSED=ui('Пауза'),
                         CANCELLED=ui('Отменён'), FAILED=ui('Ошибка'), TIME_LIMIT=ui('Лимит времени'))
            text_state = names.get(state, state)
            if portable: text_state += ui(' · переносимый результат, только чтение')
            if self.busy and intent['intent'] != 'RUN': text_state += ' · '+intent['intent']+ui(' запрошена')
            updates = status['updates']
            self.summary.setText(ui('{0} · {1} · проходы A→B: {2}, B→A: {3}, итог: {4} · CHECK закрыт · остальные41/42NOT_RUN',
                                     (text_state), (status['phase']), (updates.get('INNER_A_TO_B', 0)), (updates.get('INNER_B_TO_A', 0)), (updates.get('FINAL_OUTER', 0))))
            text = {k: v for k, v in status.items() if k not in ('runtime',)}
            view = self.root/'view.json'
            if view.exists(): text['TRAIN_validation'] = api.read(view)
            import json
            rendered = json.dumps(text, ensure_ascii=False, indent=2)
            if self.detail.toPlainText() != rendered: self.detail.setPlainText(rendered)
            self.resume.setEnabled(not portable and not self.busy and self.context is not None and state in ('PAUSED','RUNNING','FAILED','PENDING')
                and intent['intent'] != 'CANCEL' and time.time() < plan['deadline_unix'])
            if not self.busy and state == 'COMPLETE':
                result = self.root/'result/report.html'
                if self._shown_report != str(result) or not self.report.toPlainText():
                    api.validate_result(self.root)
                    # clear() retains QTextBrowser.source(); a URL equality
                    # test can otherwise leave the same reopened ZIP blank.
                    self.report.setHtml(result.read_text(encoding='utf-8'))
                    self._shown_report = str(result)
                    self.views.setCurrentIndex(1)
                self.export.setEnabled(True)
        except Exception as error:
            if not self.busy:
                self.root = None
                self.source_valid = False
                self._clear_report(); self.detail.clear()
            self.failed(error)

    def save_zip(self):
        if self.root is None: return
        name, _ = QFileDialog.getSaveFileName(self, ui('Экспорт завершённого SYN-результата'), str(self.root.parent/(self.root.name[:8]+'-T52.zip')), 'ZIP (*.zip)')
        if name:
            root = self.root
            def exported(value):
                self.action_note.setText(ui('ZIP сохранён: {0} · SHA256 {1}', (value['path']), (value['sha256'])))
            self._artifact(lambda: api.export_result(root, name), exported)

    def request_close(self):
        self.close_pending = True
        if self.busy and not self.artifact_busy: self.control('PAUSE')

    def closeEvent(self, event):
        if self.busy:
            self.request_close()
            event.ignore()
            return
        self.timer.stop()
        event.accept()
