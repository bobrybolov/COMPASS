"""Local spatial route; explicit computation, paged immutable rows and offline view."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import QDialog, QLabel, QPushButton, QComboBox, QSpinBox, QCheckBox, QLineEdit, QTableWidget, QTableWidgetItem, QPlainTextEdit, QTabWidget, QWidget, QInputDialog, QProgressBar

from .analysis_contracts import require, read
from .analysis_spatial_contracts import TABLES, TARGET_NAMES
from .analysis_spatial_controls import control as set_run_intent
from .analysis_table_presentation import cell
from .analysis_selection_execute import SelectionWorkspace
from .adaptive_ui import Task
from .route_layout import fit_available, compact_combo, guard_form_wheels
from . import analysis_file_dialogs as pick

CHAPTER_TABLES = ['FIELD_DENSITY', 'LOCAL_MAPS', 'DEPTH_PROFILE', 'NEIGHBOURS',
                  'SPATIAL_CURVES', 'MARK_ASSOCIATION', 'STABILITY']
TABLE_LABELS = dict(zip(TABLES, (ui('Плотность и покрытие'), ui('Профиль глубины'), ui('Карты плотности'),
    ui('Ближайшие соседи'), ui('Кривые G / K / g / F'), ui('Окружение TH'), ui('Размер и сигнал'),
    ui('Направленность'), ui('Устойчивость'), ui('Модели M0 / M1'), ui('Реестр гипотез'))))
PHASE_LABELS = dict(PREPARE=ui('Проверка входов'), VALIDATE_AND_SNAPSHOT=ui('Снимок входных данных'),
    OBSERVED=ui('Наблюдаемые показатели'), CONDITIONAL_MODELS=ui('Условные модели'),
    AGGREGATE_AND_VERIFY=ui('Сводка и сверка'), REPORT=ui('Отчёт'))


class SpatialOperation(QThread):
    done = Signal(object); failed = Signal(object); progress = Signal(object)
    def __init__(self, project, action, arguments, parent):
        super().__init__(parent)
        self.authority = SelectionWorkspace(project) if project else None
        self.action, self.arguments = action, arguments
    def run(self):
        from .analysis_spatial_worker import launch
        try:
            self.done.emit(launch(self.authority, self.action, self.arguments,
                                 lambda **kw: self.progress.emit(kw)))
        except BaseException as error:
            self.failed.emit(error)


class SpatialDialog(QDialog):
    def __init__(self, page):
        super().__init__(page); self.page = page; self.source = page.root
        self.root = None; self.task = None; self.reader = None; self.metadata = None
        self.current_query = None; self.rows = []; self.dialogs = []; self.read_only = False
        self.render_revision = 0; self.request_revision = 0; self.query_pending = False
        self.metadata_pending = None
        self.setWindowTitle(ui('COMPASS · Локальный пространственный анализ')); self.resize(1370, 900)
        self.setWindowModality(Qt.WindowModal)
        layout = QVBoxLayout(self)
        self.note = QLabel(ui('Физические поля одного образца · n=1. Основная область: COMMON_ROI; учитываются якоря с подтверждённым guard. Настройки выше таблицы относятся к новому плану. Фильтры меняют только вид таблицы.'))
        self.note.setWordWrap(True); layout.addWidget(self.note)
        line = QHBoxLayout(); self.saved = QComboBox(); self.saved.addItem(ui('Новый запуск'), None)
        if page.workspace:
            for value in page.workspace.list('analysis_spatial_run'):
                self.saved.addItem(value['id'][:12]+' · '+value.get('state', ''), value['path'])
        self.import_button = QPushButton(ui('Открыть автономный ZIP…')); self.choose_source = QPushButton(ui('Выбрать сохранённый Analysis…'))
        line.addWidget(QLabel(ui('Сохранённый запуск'))); line.addWidget(self.saved, 1); line.addWidget(self.choose_source); line.addWidget(self.import_button); layout.addLayout(line)
        line = QHBoxLayout(); self.mode = QComboBox(); self.mode.addItem(ui('Исследовательский режим'), 'EXPLORATORY_REFERENCE'); self.mode.addItem(ui('Формальный условный тест'), 'FORMAL_CONDITIONAL')
        self.B = QSpinBox(); self.B.setRange(1, 1000000); self.B.setValue(999)
        self.observed_only = QCheckBox(ui('Только наблюдаемые числа, без референсов'))
        self.m0 = QCheckBox('M0'); self.m1 = QCheckBox('M1'); self.m0.setChecked(True); self.m1.setChecked(True)
        self.m0.setToolTip(ui('XY случайно в индивидуально допустимой области; Z, ID и признаки фиксированы.'))
        self.m1.setToolTip(ui('Как M0, с сохранением исходного блока XY размером 50 мкм.'))
        self.B.setMaximumWidth(120)
        for w in (self.mode, QLabel(ui('Реализаций B')), self.B, self.m0, self.m1, self.observed_only): line.addWidget(w)
        line.addStretch()
        layout.addLayout(line)
        line = QHBoxLayout(); self.minutes = QSpinBox(); self.minutes.setRange(1, 10080); self.minutes.setValue(120)
        self.ram = QSpinBox(); self.ram.setRange(512, 16384); self.ram.setValue(3072)
        self.disk = QSpinBox(); self.disk.setRange(128, 32768); self.disk.setValue(4096)
        self.cohort = QComboBox(); self.cohort.addItem(ui('ALL · все сцены'), None)
        self.variant = QComboBox(); self.variant.addItem(ui('Автоматически'), None)
        if page.cohorts.currentData(): self.cohort.addItem(ui('Текущая QC-выборка · требуется подтверждённое происхождение'), page.cohorts.currentData())
        for field in (self.minutes, self.ram, self.disk): field.setMaximumWidth(95)
        for w in (QLabel(ui('Лимит, мин')), self.minutes, QLabel(ui('RAM, МиБ')), self.ram, QLabel(ui('Диск, МиБ')), self.disk, QLabel(ui('Выборка')), self.cohort, QLabel(ui('Вариант')), self.variant): line.addWidget(w)
        line.addStretch()
        layout.addLayout(line)
        line = QHBoxLayout(); self.prepare = QPushButton(ui('Проверить входы и создать план')); self.canary = QPushButton(ui('Canary · одна сцена, три канала'))
        self.run = QPushButton(ui('Запустить / продолжить')); self.pause = QPushButton(ui('Пауза')); self.cancel = QPushButton(ui('Отменить')); self.extend = QPushButton(ui('Добавить время…'))
        for w in (self.prepare, self.canary, self.run, self.pause, self.cancel, self.extend): line.addWidget(w)
        layout.addLayout(line)
        self.status = QLabel(ui('Исходный Analysis: ')+(self.source.name if self.source else ui('не выбран'))+ui('. Сначала закрепите входы. Формальный реестр — K по всем ожидаемым единицам и выбранным M0/M1; радиусы фиксируются до наблюдаемых кривых.'))
        self.status.setWordWrap(True); layout.addWidget(self.status)
        self.phase_bar = QProgressBar(); self.phase_bar.setTextVisible(True)
        self.phase_bar.setMaximumHeight(16); self.phase_bar.hide(); layout.addWidget(self.phase_bar)
        self.coverage = QLabel(ui('Неизвестный guard, отсутствующий канал и неполный support показываются отдельно.')); self.coverage.setWordWrap(True); layout.addWidget(self.coverage)
        self.tabs = QTabWidget()
        for title in [ui('Обзор'), ui('Плотность'), ui('Глубина'), ui('Соседство'), ui('Организация'), ui('Признаки'), ui('Устойчивость')]:
            self.tabs.addTab(QWidget(), title)
        self.tabs.setMaximumHeight(38); layout.addWidget(self.tabs)
        line = QHBoxLayout(); self.table_kind = QComboBox()
        for name in TABLES: self.table_kind.addItem(TABLE_LABELS[name], name)
        self.scene = QComboBox(); self.scene.addItem(ui('Все сцены'), None)
        self.target = QComboBox(); self.target.addItem(ui('Все каналы'), None)
        for key, title in TARGET_NAMES.items(): self.target.addItem(title, key)
        self.domain = QComboBox(); self.domain.addItem(ui('Все области'), None)
        for d in ('COMMON_ROI', 'GUARD', 'ROI'): self.domain.addItem(d, d)
        self.primary_only = QCheckBox(ui('Якоря с guard')); self.primary_only.setChecked(True)
        self.primary_only.setToolTip(ui('Показывать основную популяцию. Без фильтра видны варианты с центроидом и без guard.'))
        self.search = QLineEdit(); self.search.setPlaceholderText(ui('Фильтр просмотра — не меняет frozen cohort'))
        self.number = QSpinBox(); self.number.setRange(1, 100000); self.number.setValue(1)
        self.refresh = QPushButton(ui('Показать'))
        for w in (self.table_kind, self.scene, self.target, self.domain, self.primary_only, self.search, self.number, self.refresh): line.addWidget(w, 1 if w is self.search else 0)
        layout.addLayout(line)
        self.table_status = QLabel(ui('Выберите Analysis и закрепите план, чтобы увидеть строки.'))
        self.table_status.setWordWrap(True); layout.addWidget(self.table_status)
        self.table = QTableWidget(); self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows); self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive); self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit(); self.detail.setReadOnly(True); self.detail.setMaximumHeight(145); layout.addWidget(self.detail)
        line = QHBoxLayout(); self.inspect = QPushButton(ui('Объект / сцена · XY / XZ / YZ')); self.report = QPushButton(ui('Открыть интерактивный отчёт'))
        self.csv = QPushButton(ui('CSV · все строки текущего запроса…')); self.pdf = QPushButton(ui('PDF · обзор и полное приложение…')); self.bundle = QPushButton(ui('Полный автономный ZIP…'))
        for w in (self.inspect, self.report, self.csv, self.pdf, self.bundle): line.addWidget(w)
        layout.addLayout(line)
        self.prepare.clicked.connect(lambda: self.prepare_run(False)); self.canary.clicked.connect(lambda: self.prepare_run(True)); self.run.clicked.connect(self.start_run)
        self.pause.clicked.connect(lambda: self.control('PAUSE')); self.cancel.clicked.connect(lambda: self.control('CANCEL')); self.extend.clicked.connect(self.extend_budget)
        self.import_button.clicked.connect(self.open_bundle); self.bundle.clicked.connect(lambda: self.export('EXPORT')); self.csv.clicked.connect(lambda: self.export('CSV')); self.pdf.clicked.connect(lambda: self.export('PDF'))
        self.choose_source.clicked.connect(self.choose_analysis)
        self.report.clicked.connect(self.open_report); self.inspect.clicked.connect(lambda: self.open_inspector())
        self.refresh.clicked.connect(self.schedule_rows); self.table.currentCellChanged.connect(self.show_detail); self.table.cellDoubleClicked.connect(lambda *_: self.open_inspector())
        self.saved.currentIndexChanged.connect(self.choose_saved)
        self.variant.currentIndexChanged.connect(self.update_buttons)
        self.tabs.currentChanged.connect(lambda i: self.table_kind.setCurrentIndex(self.table_kind.findData(CHAPTER_TABLES[i])))
        for combo in (self.table_kind, self.scene, self.target, self.domain): combo.currentIndexChanged.connect(self.reset_page)
        self.primary_only.toggled.connect(self.reset_page)
        self.number.valueChanged.connect(self.schedule_rows)
        self.observed_only.toggled.connect(self.update_buttons)
        self.timer = QTimer(self); self.timer.setSingleShot(True); self.timer.timeout.connect(self.load_rows)
        self.search.textChanged.connect(self.reset_page)
        for combo in (self.saved, self.cohort, self.variant, self.mode, self.table_kind, self.scene, self.target, self.domain): compact_combo(combo, 24 if combo is self.mode else 16)
        guard_form_wheels(self); fit_available(self, 1370, 900); self.update_buttons()
        if page.workspace and hasattr(page.workspace, 'directory'):
            QTimer.singleShot(0, self.recover_saved)

    def busy(self): return bool(self.task and self.task.isRunning())
    def reading(self): return bool(self.reader and self.reader.isRunning())
    def fail(self, error): self.status.setText(getattr(error, 'code', type(error).__name__)+' · '+diagnostic(error)); self.update_buttons()
    def update_buttons(self):
        active = self.busy(); has = self.root is not None; complete = bool(self.metadata and self.metadata.get('result_id'))
        source_ready = self.source and self.page.workspace and (self.variant.count() <= 1 or self.variant.currentData())
        self.prepare.setEnabled(bool(source_ready) and not active and not self.reading()); self.canary.setEnabled(self.prepare.isEnabled())
        terminal = bool(self.metadata and (self.metadata.get('control_intent') == 'CANCEL' or self.metadata.get('source_freshness', {}).get('state') == 'STALE' or self.metadata.get('report_ready') and self.metadata.get('run_state') == 'COMPLETE'))
        self.run.setEnabled(has and not self.read_only and not active and not self.reading() and not terminal)
        computing = has and active and self.task.action in ('PREPARE', 'RUN')
        self.pause.setEnabled(computing); self.cancel.setEnabled(computing); self.extend.setEnabled(has and not self.read_only and not active and not complete)
        report_ready = bool(complete and self.metadata.get('report_ready'))
        for w in (self.bundle, self.report, self.pdf): w.setEnabled(report_ready and not active)
        self.csv.setEnabled(complete and self.current_query is not None and not active)
        i = self.table.currentRow()
        selected = self.rows[i] if 0 <= i < len(self.rows) else None
        self.inspect.setEnabled(bool(self.current_query and selected and (selected.get('unit_key') or selected.get('key'))) and not self.reading())
        self.refresh.setEnabled(has and bool(self.metadata) and not self.reading()); self.B.setEnabled(not self.observed_only.isChecked() and not active)
        self.primary_only.setEnabled(self.table_kind.currentData() == 'FIELD_DENSITY')
        self.import_button.setEnabled(not active and not self.reading()); self.saved.setEnabled(not active and not self.reading())
        self.choose_source.setEnabled(not active and not self.reading())
        for w in (self.mode, self.minutes, self.ram, self.disk, self.cohort, self.variant, self.m0, self.m1, self.observed_only): w.setEnabled(not active)

    def recover_saved(self):
        project = self.page.workspace
        if self.reading() or self.busy(): return
        def ready(records):
            if self.page.workspace is not project: return
            def batch(start=0):
                for row in records[start:start+12]:
                    if project.get('analysis_spatial_run', row['id']) != row:
                        project.put('analysis_spatial_run', row['id'], row)
                if start+12 < len(records): QTimer.singleShot(0, lambda: batch(start+12))
                else: self.refresh_saved()
            batch()
        self.read_operation('spatial_recovery', dict(directory=str(project.directory), workspace_uuid=project.meta('id')), ready)

    def operate(self, action, args, done):
        if self.busy(): return
        self.task = SpatialOperation(self.page.workspace, action, args, self)
        self.task.progress.connect(self.progress); self.task.done.connect(done); self.task.failed.connect(self.fail)
        self.task.finished.connect(self.update_buttons); self.task.start(); self.update_buttons()

    def select_root(self, root, *, read_only=False):
        self.root = root; self.read_only = read_only
        self.metadata = None; self.current_query = None; self.rows = []
        self.request_revision += 1; self.render_revision += 1
        self.query_pending = False; self.metadata_pending = None; self.timer.stop()
        self.table.setRowCount(0); self.detail.clear()
        self.table_status.setText(ui('Проверка сохранённого снимка…') if root else ui('Таблицы появятся после подготовки.'))
        self.update_buttons()

    def progress(self, value):
        if value.get('root'):
            new = Path(value['root'])
            if new != self.root:
                self.select_root(new)
            if self.task and self.task.action == 'PREPARE' and self.page.workspace:
                require(new.parent == self.page.workspace.directory/'spatial_runs', 'SPATIAL_WRITER', ui('Чужой каталог запуска.'))
                if self.page.workspace.get('analysis_spatial_run', new.name) is None:
                    self.page.workspace.put('analysis_spatial_run', new.name,
                        dict(id=new.name, path=str(new.relative_to(self.page.workspace.directory)),
                             state='PREPARING', source_run_id=self.source.name))
        if value.get('state') == 'WORKER_HEARTBEAT':
            self.status.setText(getattr(self, 'phase_text', str(value.get('phase', '')))+ui(' · worker отвечает, ')+str(int(value.get('elapsed_seconds', 0)))+ui(' с'))
            return
        phase = value.get('phase', value.get('state', ''))
        text = PHASE_LABELS.get(phase, str(phase))+' · '+str(value.get('completed', '—'))+' / '+str(value.get('expected', '—'))
        if value.get('expected') and value.get('completed') is not None:
            self.phase_bar.setRange(0, value['expected']); self.phase_bar.setValue(value['completed'])
            self.phase_bar.setFormat('%v / %m')
            self.phase_bar.show()
        if value.get('remaining_seconds') is not None: text += ui(' · осталось бюджета ')+str(int(value['remaining_seconds']))+' с'
        model = value.get('model_progress')
        if model:
            text += ' · '+model['model']+' B='+str(model['completed'])+'/'+str(model['total'])
            if model.get('model_eta_seconds') is not None: text += ui(' · ETA этой модели ')+str(int(model['model_eta_seconds']))+' с'
        if value.get('phase_eta_seconds') is not None: text += ui(' · ETA полей ')+str(int(value['phase_eta_seconds']))+' с'
        if value.get('reason'): text += ' · '+value['reason']
        self.phase_text = text; self.status.setText(text)

    def prepare_run(self, canary=False):
        if self.busy() or not self.source: return
        models = [m for m, button in [('M0', self.m0), ('M1', self.m1)] if button.isChecked()]
        config = dict(mode=self.mode.currentData(), B=0 if self.observed_only.isChecked() else self.B.value(), models=models,
            resources=dict(wall_seconds=self.minutes.value()*60, RAM_MiB=self.ram.value(), disk_MiB=self.disk.value()))
        args = dict(source=str(self.source), configuration=config, cohort=self.cohort.currentData(), analysis_group=self.variant.currentData())
        if canary:
            args['canary'] = True; self.operate('PREPARE', args, self.prepared)
        else: self.operate('PREPARE', args, self.prepared)

    def choose_analysis(self):
        path, _ = pick.open_file(self, ui('Закреплённый Analysis · plan.json'), None, 'Analysis plan (plan.json)')
        if not path: return
        source = Path(path).parent
        def ready(metadata):
            self.source = source; self.select_root(None)
            self.cohort.clear(); self.cohort.addItem(ui('ALL · все сцены'), None)
            self.variant.clear()
            if len(metadata['analysis_groups']) != 1: self.variant.addItem(ui('Выберите вариант'), None)
            for group in metadata['analysis_groups']:
                self.variant.addItem(ui('Вариант ')+group[:10], group)
                self.variant.setItemData(self.variant.count()-1, group, Qt.ToolTipRole)
            for c in metadata['cohorts']:
                if c['kind'] != 'ALL_EXPECTED' and c['accepted']:
                    self.cohort.addItem(c['kind']+' · '+c['id'][:12], c['id'])
            self.status.setText(ui('Источник ')+metadata['run_id']+' · '+str(len(metadata['scenes']))+ui(' сцен / ')+str(metadata['units'])+ui(' единиц. Полные commits, маски и support проверяются при создании плана.'))
            self.update_buttons()
        self.read_operation('spatial_source', dict(root=str(source)), ready)

    def prepared(self, value):
        self.root = Path(value['root']); self.read_only = False
        if value.get('plan_id'):
            self.page.workspace.put('analysis_spatial_run', self.root.name,
                dict(id=self.root.name, path=str(self.root.relative_to(self.page.workspace.directory)), state=value['state'], source_run_id=self.source.name))
        if value.get('state') != 'READY':
            self.status.setText(ui('Подготовка сохранена · ')+value.get('state', '')+' · '+str(value.get('reason') or '')+ui('. Продолжение использует тот же запрос.'))
        else:
            self.status.setText(ui('План сохранён · ')+str(value.get('scenes', '—'))+ui(' сцен / ')+str(value.get('units', '—'))+ui(' единиц. Для первой ступени Holm необходимо B ≥ ')+str(value.get('minimum_formal_B', '—'))+ui('. Наблюдаемые кривые ещё не рассчитывались.'))
        self.load_metadata()
        self.refresh_saved()

    def refresh_saved(self):
        if not self.page.workspace: return
        self.saved.blockSignals(True); self.saved.clear(); self.saved.addItem(ui('Новый запуск'), None)
        for value in self.page.workspace.list('analysis_spatial_run'):
            self.saved.addItem(value['id'][:12]+' · '+value.get('state', ''), value['path'])
        if self.root and self.root.is_relative_to(self.page.workspace.directory):
            index = self.saved.findData(str(self.root.relative_to(self.page.workspace.directory)))
            if index >= 0: self.saved.setCurrentIndex(index)
        self.saved.blockSignals(False)

    def start_run(self):
        if not self.root or self.read_only: return
        try:
            set_run_intent(self.root, 'RUN'); self.operate('RUN', dict(root=str(self.root)), self.run_finished)
        except Exception as error: self.fail(error)

    def run_finished(self, value):
        self.status.setText(ui('Расчёт: ')+str(value.get('state'))+' · '+str(value.get('reason') or ui('Фазы сохранены.')))
        if self.root and self.page.workspace:
            old = self.page.workspace.get('analysis_spatial_run', self.root.name)
            if old: self.page.workspace.put('analysis_spatial_run', self.root.name, {**old, 'state': value.get('state')})
            self.refresh_saved()
        self.load_metadata()

    def control(self, intent):
        if not self.root: return
        try:
            set_run_intent(self.root, intent); self.status.setText(ui('Запрошено ')+intent+ui('; ждём сохранённую безопасную точку.'))
        except Exception as error: self.fail(error)

    def extend_budget(self):
        minutes, ok = QInputDialog.getInt(self, ui('Продлить сохранённый бюджет'), ui('Добавить минут, сохранив израсходованное время:'), 30, 1, 10080)
        if ok:
            try:
                set_run_intent(self.root, 'RUN', extend_seconds=minutes*60); self.status.setText(ui('Добавлено ')+str(minutes)+ui(' минут. Для продолжения нажмите запуск.'))
            except Exception as error: self.fail(error)

    def read_operation(self, op, args, done):
        if self.reading(): return
        from .analysis_gui_reads import external
        self.reader = task = Task(lambda: external(op, **args), self)
        def ended():
            if self.reader is task: self.reader = None
            task.deleteLater(); self.update_buttons()
            refresh = self.metadata_pending; self.metadata_pending = None
            if refresh is not None and self.root == refresh:
                self.load_metadata()
            elif self.query_pending and not self.timer.isActive():
                self.timer.start(0)
        task.done.connect(done); task.failed.connect(self.fail); task.finished.connect(ended)
        self.reader.start(); self.update_buttons()

    def load_metadata(self):
        if self.root and (self.root/'plan.json').exists():
            root = self.root
            if self.reading():
                self.metadata_pending = root; return
            self.read_operation('spatial_metadata', dict(root=str(root)), lambda v: self.loaded(v) if self.root == root else None)
    def loaded(self, value):
        self.metadata = value; self.scene.blockSignals(True); self.scene.clear(); self.scene.addItem(ui('Все сцены'), None)
        for scene in value['scenes']: self.scene.addItem(scene, scene)
        self.scene.blockSignals(False)
        units = value['roster']; cfg = value['configuration']
        objects = sum(row.get('objects', 0) for row in units)
        source_state = value['source_freshness']['state']
        freshness = {'MATCHED': ui('источники сверены'), 'STALE': ui('исходники изменились; показан снимок'),
            'VERIFIED_PORTABLE_CACHE_ORIGINALS_OFFLINE': ui('автономный снимок · исходники недоступны')}.get(source_state, source_state)
        summary = value.get('summary')
        numeric = ui(' · плотность ')+str(summary['main_density_numeric'])+'/'+str(len(units)) if summary else ''
        mode = ui('только наблюдения') if not cfg['B'] else 'B='+str(cfg['B'])+' · '+join_text(', ', (cfg['models']))
        size = value['preflight']['estimated_disk_bytes']/1024**2
        eta = value.get('canary_seconds')
        duration = (ui(' · оценка расчёта по canary ')+format(eta/60,'.0f')+ui(' мин')
                    if eta is not None else ui(' · для оценки времени нужен canary') if not summary and len(value['scenes']) > 10 else '')
        self.coverage.setText(ui('{0} сцен / {1} единиц{2} · {3} · {4}.\nИз {5} объектов: guard известен у {6}, RAW у {7}, net у {8}. Оценка диска {9:.0f} МиБ · Holm B ≥ {10} · проверка {11:.2f} с{12}.',
                                  (len(value['scenes'])), (len(units)), (numeric), (mode), (freshness), (objects), (sum((u.get('guard_known', 0) for u in units))), (sum((u.get('raw_numeric', 0) for u in units))), (sum((u.get('net_numeric', 0) for u in units))), (size), (value['minimum_formal_B']), (value['initial_validation_seconds']), (duration)))
        self.coverage.setToolTip(ui('RAW/net взяты из сохранённого Analysis. Полнота указана по исходным объектам. '
            'Оценка времени полного расчёта зависит от контрольной сцены и текущего бюджета.'))
        self.update_buttons()
        self.schedule_rows()

    def choose_saved(self):
        if self.busy() or self.reading(): return
        path = self.saved.currentData()
        if path and self.page.workspace:
            self.select_root(self.page.workspace.directory/path)
            self.load_metadata()
        elif self.root and not self.read_only:
            self.select_root(None)
    def reset_page(self, *_):
        self.number.blockSignals(True); self.number.setValue(1); self.number.blockSignals(False)
        self.schedule_rows()
    def specification(self):
        table = self.table_kind.currentData()
        primary = table == 'FIELD_DENSITY' and self.primary_only.isChecked()
        return dict(table=table, scene_id=self.scene.currentData(), target=self.target.currentData(),
                    domain=self.domain.currentData() or ('COMMON_ROI' if primary else None),
                    population='COUNTING' if primary else None, representative='anchor' if primary else None,
                    text=self.search.text(), offset=(self.number.value()-1)*100, limit=100)
    def schedule_rows(self, *_):
        self.current_query = None; self.request_revision += 1
        self.table.setEnabled(False); self.update_buttons()
        if self.root and self.metadata:
            self.query_pending = True
            self.table_status.setText(ui('Читаем выбранные строки…'))
            self.timer.start(180)
    def load_rows(self, *_):
        if not self.root or not self.metadata or self.reading(): return
        root = self.root; spec = self.specification(); revision = self.request_revision
        self.query_pending = False
        def ready(value):
            if self.root != root or revision != self.request_revision or self.specification() != spec: return
            self.current_query = value; self.rows = value['rows']; self.paint_rows(self.rows)
            self.table.setEnabled(True)
            self.table_status.setText(ui('Строки ')+str(value['shown'])+' / '+str(value['total'])+' · '+TABLE_LABELS[spec['table']]+ui(' · наблюдаемые фазы ')+str(value['committed_observed_units'])+'/'+str(value['expected_units'])+' · '+(ui('итог') if value['complete'] else ui('частичный снимок')))
            self.update_buttons()
        self.read_operation('spatial_query', dict(root=str(root), spec=spec,
            verified_result_id=self.metadata.get('result_id')), ready)
    def paint_rows(self, rows):
        priority = ['scene_id', 'target', 'target_channel', 'metric', 'domain', 'cohort', 'population',
                    'representative', 'N', 'V_um3', 'value', 'p_value', 'p_holm', 'unit',
                    'radius_um', 'model', 'source_z', 'edge_state', 'state', 'reason']
        def displayed(row, field):
            if row.get('metric') == 'pooled_density' and field in ('N', 'V_um3'):
                return row.get('numerator' if field == 'N' else 'denominator')
            return row.get(field)
        headers = [h for h in priority if any(h in r or displayed(r, h) is not None for r in rows)]
        if not headers: headers = sorted({k for r in rows for k in r})[:12]
        self.render_revision += 1; revision = self.render_revision
        self.table.clear(); self.table.setColumnCount(len(headers)); self.table.setHorizontalHeaderLabels(headers); self.table.setRowCount(len(rows))
        for j, field in enumerate(headers):
            self.table.setColumnWidth(j, {'scene_id': 186, 'metric': 140, 'population': 128,
                'representative': 95, 'cohort': 102, 'state': 116, 'reason': 235}.get(field, 90))
        def batch(start=0):
            if revision != self.render_revision: return
            for i in range(start, min(start+12, len(rows))):
                for j, h in enumerate(headers):
                    text = cell(displayed(rows[i], h))
                    value = QTableWidgetItem(text); value.setToolTip(h+' = '+text); self.table.setItem(i, j, value)
            if start+12 < len(rows): QTimer.singleShot(0, lambda: batch(start+12))
        batch()
    def show_detail(self, *_):
        index = self.table.currentRow()
        self.detail.setPlainText(json.dumps(self.rows[index], ensure_ascii=False, indent=2) if 0 <= index < len(self.rows) else '')
        self.update_buttons()
    def track(self, dialog):
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.dialogs.append(dialog)
        dialog.destroyed.connect(lambda: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
    def open_inspector(self, row=None, *, snapshot=None):
        root = snapshot or self.root
        if row is None:
            i = self.table.currentRow(); row = self.rows[i] if 0 <= i < len(self.rows) else None
        if not row or not root: return
        key = row.get('unit_key') or row.get('key')
        if not key: return
        object_key = row.get('object_key') or next(iter(row.get('source_object_keys') or []), None)
        def ready(value):
            if snapshot is None and self.root != root: return
            from .analysis_viewer import AnalysisInspector
            dialog = AnalysisInspector(value, self); self.track(dialog); dialog.show()
        self.read_operation('spatial_inspection', dict(root=str(root), key=key, object_key=object_key), ready)
    def open_report(self):
        if not self.root: return
        root = self.root
        from .analysis_plots import browser
        dialog = QDialog(self); dialog.setWindowTitle(ui('COMPASS · Пространственный отчёт')); dialog.resize(1320, 850)
        layout = QVBoxLayout(dialog)
        svg_button = QPushButton(ui('SVG фактически показанной панели…')); layout.addWidget(svg_button)
        view = browser(dialog, lambda key: None, lambda text: self.report_selection(text, root))
        layout.addWidget(view); view.load(QUrl.fromLocalFile(str(root/'report/report.html')))
        self.track(dialog); dialog.spatial_view = view; dialog.show(); fit_available(dialog, 1320, 850)
        svg_button.clicked.connect(lambda: self.export_svg_panel(dialog, view, root))
    def export_svg_panel(self, dialog, view, root):
        path, _ = pick.save_file(dialog, ui('Текущая панель SVG'), None, 'SVG (*.svg)')
        if not path: return
        view.page().runJavaScript("window.compassSpatialSVG=null;(()=>{const p=window.compassSpatialActivePanel;if(!window.compassSpatialReady){window.compassSpatialSVG={state:'WAIT_PANEL'};return}Plotly.toImage('plot',{format:'svg',width:1200,height:700}).then(data=>window.compassSpatialSVG={state:'READY',data,selection:p})})()")
        timer = QTimer(dialog); timer.setInterval(100); elapsed = [0]; waiting = [False]
        def accept(value):
            waiting[0] = False
            if not value: return
            timer.stop(); payload = json.loads(value)
            if payload.get('state') != 'READY':
                self.status.setText(ui('Дождитесь завершения отображения панели и повторите экспорт SVG.')); return
            self.operate('SVG', dict(root=str(root), destination=path, payload=payload),
                         lambda result: self.status.setText(ui('SVG сохранён: ')+path))
        def poll():
            elapsed[0] += 1
            if elapsed[0] > 600: timer.stop(); self.status.setText('SVG_RENDER_TIMEOUT'); return
            if not waiting[0]:
                waiting[0] = True; view.page().runJavaScript('window.compassSpatialSVG?JSON.stringify(window.compassSpatialSVG):null', accept)
        timer.timeout.connect(poll); timer.start(); dialog.svg_timer = timer
    def report_selection(self, text, root):
        try:
            row = json.loads(text)
            if row:
                self.detail.setPlainText(json.dumps(row, ensure_ascii=False, indent=2))
                self.open_inspector(row, snapshot=root)
        except Exception as error: self.fail(error)
    def export(self, action):
        if not self.root: return
        extension = dict(EXPORT='zip', CSV='csv', PDF='pdf')[action]
        path, _ = pick.save_file(self, ui('Экспорт ')+extension.upper(), None, extension.upper()+' (*.'+extension+')')
        if not path: return
        args = dict(root=str(self.root), destination=path)
        if action == 'CSV':
            require(self.current_query is not None, 'SPATIAL_QUERY_REQUIRED', ui('Дождитесь показанных строк.'))
            args['spec'] = self.current_query['spec']
        self.operate(action, args, lambda value: self.status.setText(ui('Сохранено: ')+path))
    def open_bundle(self):
        path, _ = pick.open_file(self, ui('Автономный пространственный ZIP'), None, 'ZIP (*.zip)')
        if not path: return
        destination = str(Path(tempfile.mkdtemp(prefix='compass-spatial-offline-'))/'snapshot')
        def done(value):
            self.select_root(Path(value['root']), read_only=True); self.status.setText(ui('Автономный снимок проверен. Исходники и сервер не нужны для чисел и масок.')); self.load_metadata()
        self.operate('IMPORT', dict(archive=path, destination=destination), done)
    def closeEvent(self, event):
        if self.busy() or self.reading():
            if self.busy() and self.root and self.task.action in ('RUN', 'PREPARE'): self.control('PAUSE')
            self.status.setText(ui('Дождитесь безопасного завершения операции; выполненные фазы сохраняются.')); event.ignore(); return
        for dialog in tuple(self.dialogs): dialog.close()
        self.render_revision += 1; event.accept()
