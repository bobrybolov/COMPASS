"""Page 9: explicit frozen inventory, owned queue and read-only predictions."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal, QUrl
from PySide6.QtGui import QColor, QImage, QPixmap, QPen
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QGraphicsView, QGraphicsScene
from .qt_text import text_value, source_text, QWidget, QLabel, QPushButton, QComboBox, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser, QPlainTextEdit, QCheckBox

from .application import SYN_SCOPE, REAL_SCOPE, read, full_model_options, code_hashes
from .application_outputs import completeness, verify_prediction
from .application_report import REASONS, ROLE_NAMES, reason_text, state_text
from .core import file_hash
from .datasets import inside

STATES = {'PENDING': ui('Готово к запуску'), 'BLOCKED': ui('Заблокировано'), 'DONE': ui('Завершено'), 'FAILED': ui('Ошибка')}


class PredictionView(QGraphicsView):
    """Only RGB/text painting. No annotation or model action exists here."""
    def __init__(self):
        super().__init__(); self.graphics = QGraphicsScene(self); self.setScene(self.graphics)
        self.setBackgroundBrush(QColor('#131b28')); self.setMinimumHeight(180)
    def clear_image(self):
        self.graphics.clear()
    def display(self, image, labels, masks, ids):
        self.graphics.clear()
        grey = np.rint(np.clip(image, 0, 1)*255).astype(np.uint8)
        rgb = np.repeat(grey[..., None], 3, axis=2)
        if masks:
            palette = np.array([[0, 0, 0], [50, 190, 160], [245, 180, 50], [170, 110, 220], [100, 160, 240]], np.uint8)
            positive = labels > 0
            rgb[positive] = np.rint(.55*rgb[positive]+.45*palette[labels[positive] % 5]).astype(np.uint8)
        rgb = np.ascontiguousarray(rgb)
        qimage = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format_RGB888)
        self.graphics.addPixmap(QPixmap.fromImage(qimage.copy()))
        if ids:
            for value in np.unique(labels):
                if not value: continue
                y, x = np.argwhere(labels == value).mean(axis=0)
                text = self.graphics.addSimpleText(str(int(value))); text.setBrush(QColor('white'))
                text.setPen(QPen(QColor('#101010'), 2.))
                text.setScale(max(image.shape)/220); text.setPos(float(x), float(y))
        self.setSceneRect(0, 0, image.shape[1], image.shape[0]); self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
    def resizeEvent(self, event):
        super().resizeEvent(event); self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)


class ApplicationPage(QWidget):
    freezeRequested = Signal(object)
    executeRequested = Signal(object)
    controlRequested = Signal(object)
    failed = Signal(object)
    statusChanged = Signal(object)

    def __init__(self, target_names):
        super().__init__(); self.project = None; self.busy = False; self.active_run = None
        self.target_names = target_names; self._rendered = None; self._table_key = None
        self._plan_cache_key = self._plan_cache = None
        self.plan = self.state = None; self.prediction = None; self._shown_result = None
        self._report_payload = self._report_folder = None
        root = QVBoxLayout(self)
        note = QLabel(ui('Применение сохранённой модели к набору стеков. Полный состав фиксируется до запуска; '
                      'недоступные входы остаются в знаменателе. Предсказания сохраняются отдельно от аннотаций.'))
        note.setWordWrap(True); root.addWidget(note)
        row = QHBoxLayout(); self.models = QComboBox(); self.models.setMinimumContentsLength(35)
        row.addWidget(QLabel(ui('Модель для 3D-проверки'))); row.addWidget(self.models, 1)
        self.seed = QSpinBox(); self.seed.setRange(0, 2**31-1025); self.seed.setValue(42)
        row.addWidget(QLabel(ui('Seed новых фантомов'))); row.addWidget(self.seed); root.addLayout(row)
        row = QHBoxLayout(); self.freeze_real = QPushButton(ui('Зафиксировать состав реального проекта'))
        self.freeze_demo = QPushButton(ui('Зафиксировать 3D-проверку без разметки'))
        row.addWidget(self.freeze_real); row.addWidget(self.freeze_demo); root.addLayout(row)
        row = QHBoxLayout(); self.runs = QComboBox(); row.addWidget(self.runs, 1)
        self.execute = QPushButton(ui('Выполнить готовые единицы')); self.pause = QPushButton(ui('Пауза после стека'))
        self.resume = QPushButton(ui('Продолжить')); self.cancel = QPushButton(ui('Отменить версию'))
        for w in (self.execute, self.pause, self.resume, self.cancel): row.addWidget(w)
        root.addLayout(row)
        row = QHBoxLayout(); self.reuse = QPushButton(ui('Новая версия · использовать готовое повторно'))
        self.open_report = QPushButton(ui('Открыть отчёт')); row.addWidget(self.reuse); row.addWidget(self.open_report); root.addLayout(row)
        self.summary = QLabel(ui('Зафиксируйте состав. Научные модели C и инженерные результаты учитываются отдельно.'))
        self.summary.setWordWrap(True); root.addWidget(self.summary)
        self.views = QTabWidget(); root.addWidget(self.views, 1)
        overview = QWidget(); layout = QVBoxLayout(overview)
        row = QHBoxLayout(); self.filter = QComboBox()
        for name, key in [(ui('Все единицы'), None), (ui('Завершённые'), 'DONE'), (ui('Заблокированные'), 'BLOCKED'), (ui('Готовые'), 'PENDING'), (ui('Ошибки'), 'FAILED')]:
            self.filter.addItem(name, key)
        row.addWidget(self.filter); self.count = QLabel(); row.addWidget(self.count, 1); layout.addLayout(row)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([ui('Стек'), ui('Канал'), ui('Роль'), ui('Состояние'), ui('Core объектов'), ui('Причины / диагностика')])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers); self.table.setSelectionBehavior(QTableWidget.SelectRows)
        # Auto-sizing every populated row repeatedly shapes long diagnostic
        # strings on the GUI thread (510 units already stalled the live route).
        # Keep adjustable columns and complete values in selection/tooltips.
        self.table.setWordWrap(False); self.table.setTextElideMode(Qt.ElideRight)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        for column, width in enumerate((260, 115, 155, 155, 110)):
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        self.table.setMaximumHeight(310); layout.addWidget(self.table)
        controls = QHBoxLayout(); self.domain = QComboBox(); self.domain.addItems([ui('Core · маски результата'), ui('Контекст · исходные ID')])
        self.z = QSpinBox(); self.z.setMinimum(1); self.z.setMaximum(1)
        self.masks = QCheckBox(ui('Маски')); self.masks.setChecked(True)
        self.ids = QCheckBox('ID'); self.ids.setChecked(True)
        for w in (self.domain, QLabel(ui('Слой')), self.z, self.masks, self.ids): controls.addWidget(w)
        self.plane_info = QLabel(ui('Нет выбранного результата')); controls.addWidget(self.plane_info, 1); layout.addLayout(controls)
        self.image = PredictionView(); layout.addWidget(self.image, 1)
        self.detail = QPlainTextEdit(); self.detail.setReadOnly(True); self.detail.setMaximumHeight(105); layout.addWidget(self.detail)
        self.views.addTab(overview, ui('Очередь и 3D-маски'))
        report_view = QWidget(); report_layout = QVBoxLayout(report_view)
        self.report_back = QPushButton(ui('Вернуться к отчёту')); self.report_back.clicked.connect(self.show_report)
        report_layout.addWidget(self.report_back)
        report_controls = QHBoxLayout()
        self.report_previous = QPushButton(ui('← Предыдущая')); self.report_next = QPushButton(ui('Следующая →'))
        self.report_page = QSpinBox(); self.report_page.setRange(1, 1); self.report_page.setPrefix(ui('Страница '))
        self.report_position = QLabel()
        for widget in (self.report_previous, self.report_page, self.report_next, self.report_position): report_controls.addWidget(widget)
        report_layout.addLayout(report_controls)
        self.report = QTextBrowser(); self.report.setOpenExternalLinks(False); report_layout.addWidget(self.report)
        self.report_previous.clicked.connect(lambda: self.report_page.setValue(self.report_page.value()-1))
        self.report_next.clicked.connect(lambda: self.report_page.setValue(self.report_page.value()+1))
        self.report_page.valueChanged.connect(self.render_report_page)
        self.views.addTab(report_view, ui('Отчёт о полноте'))
        self.freeze_real.clicked.connect(lambda: self.freezeRequested.emit({'scope': REAL_SCOPE}))
        self.freeze_demo.clicked.connect(lambda: self.freezeRequested.emit({'scope': SYN_SCOPE, 'model_id': self.models.currentData(), 'seed': self.seed.value()}))
        self.execute.clicked.connect(lambda: self.executeRequested.emit(self.runs.currentData()))
        self.resume.clicked.connect(lambda: self._control('RUN'))
        self.pause.clicked.connect(lambda: self._control('PAUSE')); self.cancel.clicked.connect(lambda: self._control('CANCEL'))
        self.reuse.clicked.connect(self._reuse); self.open_report.clicked.connect(self.show_report)
        self.runs.currentIndexChanged.connect(self.refresh); self.filter.currentIndexChanged.connect(lambda: self.refresh(force=True))
        self.table.currentCellChanged.connect(self.select_result)
        self.domain.currentIndexChanged.connect(self.reset_plane)
        self.z.valueChanged.connect(self.render_plane)
        self.masks.toggled.connect(self.render_plane); self.ids.toggled.connect(self.render_plane)
        self.timer = QTimer(self); self.timer.setInterval(500); self.timer.timeout.connect(self.refresh); self.timer.start()
        self.set_project(None)

    def _root(self):
        relative = self.active_run if self.busy and self.active_run else self.runs.currentData()
        return inside(self.project.directory, relative) if self.project and relative else None

    def _control(self, intent):
        relative = self.active_run if self.busy else self.runs.currentData()
        if relative: self.controlRequested.emit({'path': relative, 'intent': intent})

    def _reuse(self):
        if not self.plan: return
        models = [u['model'] for u in self.plan['units'] if u.get('model')]
        self.freezeRequested.emit({'scope': self.plan['scope'], 'seed': self.plan['seed'],
                                  'model_id': models[0]['id'] if models else None, 'reuse': self.runs.currentData()})

    def set_project(self, project):
        if project is not self.project:
            self.project = project; self.active_run = None; self.runs.clear(); self.models.clear()
            self._rendered = self._table_key = self._shown_result = None; self.plan = self.state = self.prediction = None
            self._plan_cache_key = self._plan_cache = None
            self.image.clear_image(); self.table.setRowCount(0); self.clear_report()
        chosen = self.models.currentData(); self.models.blockSignals(True); self.models.clear()
        for model in full_model_options(project):
            self.models.addItem(ui('Полный CPSAM · SYN fine-tune ')+model['id'][:8]+ui(' · качество не принято'), model['id'])
        index = self.models.findData(chosen)
        if index >= 0: self.models.setCurrentIndex(index)
        self.models.blockSignals(False)
        self.refresh_runs(); self.set_busy(self.busy)

    def refresh_runs(self):
        chosen = self.active_run or self.runs.currentData(); self.runs.blockSignals(True); self.runs.clear()
        if self.project:
            for value in sorted(self.project.list('project_application'), key=lambda v: v['created_at']):
                self.runs.addItem((ui('ФАНТОМЫ · ') if value['scope'] == SYN_SCOPE else ui('РЕАЛЬНЫЙ СОСТАВ · '))+value['id'][:8], value['path'])
        index = self.runs.findData(chosen)
        self.runs.setCurrentIndex(index if index >= 0 else self.runs.count()-1)
        self.runs.blockSignals(False); self.refresh(force=True)

    def set_busy(self, busy):
        self.busy = busy
        for w in (self.models, self.seed, self.freeze_real, self.runs): w.setEnabled(self.project is not None and not busy)
        self.freeze_demo.setEnabled(self.project is not None and not busy and self.models.count() > 0)
        self.refresh(force=True)

    def refresh(self, *_, force=False):
        try:
            folder = self._root()
            if folder is None:
                self.clear_run_context(ui('Зафиксируйте состав. Нужен реальный проект либо сохранённая полная SYN-модель.')); return
            stamp = ((folder/'run.json').read_text(), (folder/'control.json').read_text())
            key = (str(folder), stamp, self.busy, self.filter.currentData())
            path = folder/'plan.json'; stat = path.stat()
            plan_key = (str(path),stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
            if plan_key != self._plan_cache_key:
                self._plan_cache = read(path); self._plan_cache_key = plan_key
            plan = self._plan_cache; state = __import__('json').loads(stamp[0]); control = __import__('json').loads(stamp[1])
            key = (*key,plan_key)
            changed_run = self.plan is None or self.plan['run_id'] != plan['run_id']
            self.plan, self.state = plan, state
            if changed_run:
                self.clear_report(); self.views.setCurrentIndex(0); self.clear_prediction()
            remaining = sum(v['state'] == 'PENDING' for v in state['units'].values())
            terminal = state['state'] in ('COMPLETE', 'COMPLETE_WITH_FLAGS', 'PARTIAL')
            expired = time.time() >= plan['deadline_unix']
            stopped = control['intent'] == 'CANCEL' or state['state'] == 'CANCELLED'
            compatible = plan['project_id'] == self.project.meta('id') and plan['code'] == code_hashes()
            reason = '' if compatible else ui('История другой копии проекта или редакции программы: доступен просмотр; создайте новую версию.')
            self.execute.setEnabled(compatible and not self.busy and state['state'] == 'PENDING' and not expired and not stopped)
            self.pause.setEnabled(self.busy and control['intent'] == 'RUN')
            self.cancel.setEnabled(not stopped and (self.busy or compatible and state['state'] in ('PENDING', 'PAUSED', 'WAITING_STORAGE')))
            self.resume.setEnabled(compatible and not self.busy and remaining > 0 and not expired and not stopped and state['state'] in ('PAUSED', 'WAITING_STORAGE', 'RUNNING'))
            self.reuse.setEnabled(compatible and not self.busy and terminal)
            for widget in (self.execute,self.resume,self.cancel,self.reuse): widget.setToolTip(reason)
            self.open_report.setEnabled(not self.busy and (folder/'report.html').exists())
            if not force and key == self._rendered: return
            self._rendered = key
            c = completeness(plan['units'], state['units'])
            intent = (ui(' · пауза запрошена: текущий стек будет сохранён') if self.busy and control['intent'] == 'PAUSE' else
                      ui(' · отмена запрошена: текущий стек будет сохранён') if self.busy and stopped else '')
            self.summary.setText(ui('{0} · {1} ({2}){3}\nВсего {4}; завершено {5}; заблокировано {6}; ошибок {7}; ожидает {8}. Отдельно: {9}/{10} поддерживаемых. Научная квалификация не установлена.',
                                     (plan['run_id'][:8]), (state_text(state['state'])), (state['state']), (intent), (c['expected']), (c['DONE']), (c['BLOCKED']), (c['FAILED']), (c['PENDING']), (c['supported_completed']), (c['supported'])))
            if reason: self.summary.setText(self.summary.text()+'\n'+reason)
            self.statusChanged.emit(source_text(self.summary))
            pending_key = (state.get('pending') or {}).get('unit_key')
            table_key = (plan['run_id'], plan_key, repr(state['units']), pending_key, self.busy, self.filter.currentData())
            if table_key != self._table_key:
                selected = self.table.item(self.table.currentRow(), 0)
                chosen = selected.data(Qt.UserRole) if selected else None
                self.table.blockSignals(True); visible = []
                for unit in plan['units']:
                    value = state['units'][unit['key']]
                    if self.filter.currentData() and value['state'] != self.filter.currentData(): continue
                    visible.append((unit, value))
                self.table.setRowCount(len(visible)); selected_index = -1
                for i, (unit, value) in enumerate(visible):
                    reasons = value.get('reasons', []) or value.get('flags', [])
                    label = STATES[value['state']]
                    if stopped and value['state'] == 'PENDING': label = ui('Не выполнено · версия отменена')
                    if pending_key == unit['key']:
                        label = ui('Выполняется') if self.busy else ui('Нужна сверка исхода')
                    values = [unit['name'], self.target_names[unit['target']], ROLE_NAMES.get(unit['role'],unit['role']), label,
                              value.get('objects_core', '—'), join_text('; ', (REASONS.get(v, v) for v in reasons))]
                    for j, text in enumerate(values):
                        item = QTableWidgetItem(text_value(text)); item.setToolTip(text_value(text)); self.table.setItem(i, j, item)
                        if value['state'] == 'BLOCKED': item.setForeground(QColor('#86520b'))
                        elif value['state'] == 'DONE': item.setForeground(QColor('#17604a'))
                    self.table.item(i,2).setToolTip(unit['role'])
                    self.table.item(i,5).setToolTip(join_text('\n', (reason_text(v)+' ['+v+']' for v in reasons)))
                    self.table.item(i, 0).setData(Qt.UserRole, unit['key'])
                    if unit['key'] == chosen: selected_index = i
                if selected_index < 0 and visible:
                    selected_index = next((i for i, (_, v) in enumerate(visible) if v['state'] == 'DONE'), 0)
                self.table.setCurrentCell(selected_index, 0); self.table.blockSignals(False)
                self.count.setText(ui('Показано {0} из {1}; фильтр не меняет состав.', (len(visible)), (len(plan['units']))))
                self._table_key = table_key; self.select_result()
        except Exception as error:
            self.clear_run_context(ui('Не удалось прочитать сохранённую версию: ')+str(error))

    def clear_run_context(self, message):
        for w in (self.execute,self.pause,self.resume,self.cancel,self.reuse,self.open_report): w.setEnabled(False)
        self._plan_cache_key = self._plan_cache = None
        self.plan = self.state = None; self._rendered = self._table_key = None
        self.clear_prediction(); self.table.setRowCount(0); self.count.clear()
        self.clear_report(); self.views.setCurrentIndex(0)
        self.summary.setText(message); self.statusChanged.emit(message)

    def clear_prediction(self):
        self.prediction = None; self._shown_result = None; self.image.clear_image()
        self.detail.clear(); self.plane_info.setText(ui('Результат не рассчитан либо не выбран'))

    def select_result(self, *_):
        item = self.table.item(self.table.currentRow(), 0)
        if not item or not self.plan: self.clear_prediction(); return
        key = item.data(Qt.UserRole); value = self.state['units'][key]
        result_key = (self.plan['run_id'], key, value.get('manifest_sha256'))
        if result_key == self._shown_result: return
        self.clear_prediction()
        unit = next(u for u in self.plan['units'] if u['key'] == key)
        if value['state'] != 'DONE':
            self.detail.setPlainText(join_text('\n', (REASONS.get(v, v) for v in value.get('reasons', []))) or ui('Эта единица ожидает запуска.')); return
        try:
            folder = inside(self.project.directory, value['result_path'])
            if file_hash(folder/'inference_manifest.json') != value['manifest_sha256']:
                raise ValueError(ui('Изменился manifest результата'))
            self.prediction = (unit, *verify_prediction(folder, unit, arrays=True))
            self._shown_result = result_key
            self.detail.setPlainText(ui('Только просмотр предсказания, не GT.\n')+str(folder)+'\n'+
                                     join_text(' · ', (reason_text(v) for v in value.get('flags', [])))+'\n'+
                                     (ui('Повторно использовано: ')+value['reused_from'] if value.get('reused_from') else ui('Рассчитано в этой версии.')))
            self.reset_plane()
        except Exception as error:
            self.clear_prediction(); self.detail.setPlainText(ui('Результат недоступен: ')+diagnostic(error))

    def reset_plane(self, *_):
        if not self.prediction: return
        unit, manifest, image, labels, core = self.prediction
        count = len(core) if self.domain.currentIndex() == 0 else len(labels)
        self.z.setMaximum(count); self.z.setValue(min(self.z.value(), count)); self.render_plane()

    def render_plane(self, *_):
        if not self.prediction: return
        unit, manifest, image, labels, core = self.prediction
        source_z = unit['grid']['core_source_z'] if self.domain.currentIndex() == 0 else unit['grid']['context_source_z']
        position = min(self.z.value()-1, len(source_z)-1); acquired = source_z[position]
        index = unit['grid']['context_source_z'].index(acquired)
        self.image.display(image[index], labels[index], self.masks.isChecked(), self.ids.isChecked())
        self.plane_info.setText(ui('Приобретённый Z {0} · {1}/{2} · DENSE · предсказание, не GT', (acquired + 1), (position + 1), (len(source_z))))

    def show_report(self):
        self.clear_report()
        try:
            folder = self._root()
            if folder is None: return
            payload = read(folder/'report.json')
            if payload['run_id'] != folder.name or self.plan is None or payload['plan_id'] != self.plan['plan_id']:
                raise ValueError(ui('Отчёт не соответствует выбранной версии'))
            self._report_payload, self._report_folder = payload, folder
            self.render_report_page(); self.views.setCurrentIndex(1)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.clear_report(); self.report.setPlainText(ui('Не удалось прочитать отчёт: ')+diagnostic(error)); self.views.setCurrentIndex(1)

    def clear_report(self):
        self._report_payload = self._report_folder = None
        self.report.clear(); self.report.clearHistory(); self.report_position.clear()
        self.report_page.blockSignals(True); self.report_page.setRange(1, 1); self.report_page.setValue(1); self.report_page.blockSignals(False)
        for widget in (self.report_previous, self.report_next, self.report_page): widget.setEnabled(False)

    def render_report_page(self, *_):
        if self._report_payload is None: return
        from .application_report_view import render_report_page
        content, page, pages, position = render_report_page(self._report_payload, self.report_page.value())
        self.report_page.blockSignals(True); self.report_page.setMaximum(pages); self.report_page.setValue(page); self.report_page.blockSignals(False)
        self.report_page.setEnabled(pages > 1); self.report_previous.setEnabled(page > 1); self.report_next.setEnabled(page < pages)
        self.report_position.setText(position)
        self.report.document().setBaseUrl(QUrl.fromLocalFile(str(self._report_folder)+'/'))
        self.report.setHtml(content)

    def accept_run(self, value):
        self.active_run = None; self.refresh_runs()
        if value['state'] in ('PARTIAL', 'COMPLETE', 'COMPLETE_WITH_FLAGS'): self.show_report()
