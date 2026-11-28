"""S14 planner and entry points to separate, owned SYN research dialogs."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json
import uuid
from pathlib import Path
from PySide6.QtCore import Qt, Signal, QThread, QUrl, QStandardPaths
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QAbstractItemView, QHeaderView
from .qt_text import text_value, source_text, QWidget, QLabel, QPushButton, QComboBox, QLineEdit, QSpinBox, QTableWidgetItem, QTabWidget, QPlainTextEdit, QFileDialog, QDialog
from PySide6.QtGui import QColor
from . import experiment as p12
from . import generalization as api
from .core import file_hash, RouteError
from .research_catalog import make_catalog, MODES
from .generalization_report import REASONS, STATES
from .research_checks import reason_text
from .experiment_ui import table


class ArtifactTask(QThread):
    result = Signal(object)
    failed = Signal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.result.emit(self.fn())
        except Exception as error:
            self.failed.emit(error)


class GeneralizationPage(QWidget):
    failed = Signal(object)
    statusChanged = Signal(object)
    busyChanged = Signal(bool)

    def __init__(self, current_experiment=lambda: None, worker_context=None):
        super().__init__()
        self.current_experiment = current_experiment
        self.worker_context = worker_context
        self.source = self.source_hash = self.plan = self.data = self.catalog = None
        self.view_data = None
        self.busy = False
        self.task = None
        self.dialogs = []
        self.output_dir = None
        layout = QVBoxLayout(self)
        note = QLabel(ui('Исследование переноса · LOPO8 / LOTO4 / LOEO2. '
            'Данные и GT берутся из фактического реестра; UNKNOWN не означает0. '
            'Исследовательский fold не становится общим продуктовым C.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.from_current = QPushButton(ui('Взять снимок из шага12'))
        self.open_p12 = QPushButton(ui('Открыть P12 ZIP'))
        self.open_plan = QPushButton(ui('Открыть план / ZIP'))
        self.import_catalog = QPushButton(ui('Импорт сведений TRAIN/CHECK'))
        self.revise = QPushButton(ui('Новая версия плана'))
        for w in (self.from_current, self.open_p12, self.open_plan, self.import_catalog, self.revise):
            row.addWidget(w)
        row.addStretch()
        layout.addLayout(row)
        self.location = QLabel(ui('Сначала выберите сохранённый P12-снимок. Проекты и старые отчёты сохраняются.'))
        self.location.setTextFormat(Qt.PlainText)
        self.location.setWordWrap(True)
        layout.addWidget(self.location)
        row = QHBoxLayout()
        self.title = QLineEdit(ui('Исследование переноса'))
        self.title.setPlaceholderText(ui('Название исследования'))
        self.seed = QSpinBox()
        self.seed.setRange(0, 2**31-1)
        self.seed.setValue(20261030)
        self.seed.setPrefix('Seed ')
        self.mode = QComboBox()
        names = [ui('Реестр: доступность UNKNOWN'), ui('SYN: полный план'),
                 ui('SYN: нет DAPI CHECK в одной ячейке'), ui('SYN: межпроектный алиас'),
                 ui('SYN: CHECK попал в TRAIN'), ui('SYN: утечка через эталон')]
        for text, value in zip(names, MODES):
            self.mode.addItem(text, value)
        row.addWidget(self.title, 1)
        row.addWidget(self.seed)
        row.addWidget(self.mode, 1)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.output = QPushButton(ui('Каталог планов…'))
        self.freeze = QPushButton(ui('Сохранить неизменяемый план'))
        self.export = QPushButton(ui('Экспорт ZIP'))
        self.overview = QPushButton(ui('Обзор · без сети'))
        self.run_models = QPushButton(ui('T52 · Групповое SYN-обучение'))
        self.run_models.setEnabled(False)
        self.run_models.setToolTip(ui('Отдельный SYN executor одной ячейки: две inner-траектории и новый final-fit. Полный Cellpose/T53–T54 ещё не квалифицированы.'))
        self.queue_models = QPushButton(ui('Пакет исследования · T53'))
        self.queue_models.setToolTip(ui('Отдельная очередь42 комбинаций, бюджет, pause/recovery и снимок моделей. Научный CHECK остаётся закрыт.'))
        for w in (self.output, self.freeze, self.export, self.overview, self.run_models, self.queue_models):
            row.addWidget(w)
        layout.addLayout(row)
        row=QHBoxLayout();self.research_report=QPushButton(ui('Отчёт исследования · T55 · E21–E31'))
        row.addWidget(self.research_report);row.addWidget(QLabel(ui('Отдельные procedure/checkpoint evidence, покрытие и экспорт; без новых вычислений')));row.addStretch();layout.addLayout(row)
        self.summary = QLabel(ui('Ожидает P12 · 14сценариев/42ячейки; фактических обучений0.'))
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet('background:#e5edf8;padding:10px')
        layout.addWidget(self.summary)
        self.export_note = QLabel('')
        self.export_note.setTextFormat(Qt.PlainText)
        self.export_note.setWordWrap(True)
        layout.addWidget(self.export_note)
        filters = QHBoxLayout()
        self.scenario_filter = QComboBox()
        for title, value in [(ui('Все сценарии'), None), (ui('LOPO · проект'), 'LOPO'), (ui('LOTO · срок'), 'LOTO'), (ui('LOEO · воздействие'), 'LOEO')]:
            self.scenario_filter.addItem(title, value)
        self.state_filter = QComboBox()
        for title, value in [(ui('Все состояния'), None), (ui('С ограничениями'), 'BLOCKED'), (ui('SYN: состав проверен'), 'SYN_PLAN_CHECKED')]:
            self.state_filter.addItem(title, value)
        self.filter_count = QLabel('')
        for w in (self.scenario_filter, self.state_filter, self.filter_count):
            filters.addWidget(w)
        filters.addStretch()
        layout.addLayout(filters)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.matrix = table([ui('AF488 · сомы'), ui('AF647 · сомы'), ui('DAPI · все ядра')])
        self.matrix.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.matrix.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.tabs.addTab(self.matrix, ui('42 ячейки'))
        groups = QWidget()
        group_layout = QVBoxLayout(groups)
        self.groups = table([ui('Фаза'), ui('Градиенты · только TRAIN'), ui('Валидация · только TRAIN'), 'M', ui('Новый base / optimizer')])
        group_layout.addWidget(self.groups)
        self.weights = table([ui('Проект'), ui('Источник'), ui('Ориентация'), 'Valid tiles', ui('Вес одного tile')])
        group_layout.addWidget(self.weights, 1)
        self.tabs.addTab(groups, ui('Inner-группы и веса'))
        self.availability = table([ui('Ячейка'), ui('Проект'), ui('Канал'), ui('TRAIN источники'), ui('CHECK источники'), ui('История CHECK')])
        self.tabs.addTab(self.availability, ui('Доступность'))
        lineage = QWidget()
        lineage_layout = QVBoxLayout(lineage)
        line_note = QLabel(ui('Происхождение берётся из объявленных манифестов. Тензоры/checkpoints не загружаются. '
            'Нет манифестов — наличие моделей неизвестно. Предобучение UNKNOWN.'))
        line_note.setWordWrap(True)
        lineage_layout.addWidget(line_note)
        self.lineage = table([ui('Модель'), ui('Канал'), 'Checkpoint', ui('Проект CHECK'), ui('Объявленная новизна'), 'Accuracy'])
        lineage_layout.addWidget(self.lineage)
        self.tabs.addTab(lineage, 'Lineage / exact checkpoint')
        self.charts = table(['ID', ui('Представление'), ui('Привязка'), ui('Причина')])
        self.tabs.addTab(self.charts, 'E21–E31')
        self.fold_info = QLabel(ui('Выберите ячейку плана для объяснения состава и ограничений.'))
        self.fold_info.setWordWrap(True)
        self.fold_info.setTextFormat(Qt.PlainText)
        layout.addWidget(self.fold_info)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(125)
        layout.addWidget(self.detail)
        self.from_current.clicked.connect(self.load_current)
        self.open_p12.clicked.connect(self.load_P12_archive)
        self.open_plan.clicked.connect(self.load_plan_dialog)
        self.import_catalog.clicked.connect(self.load_catalog_dialog)
        self.revise.clicked.connect(self.revise_plan)
        self.output.clicked.connect(self.choose_output)
        self.freeze.clicked.connect(self.save_plan)
        self.export.clicked.connect(self.save_zip)
        self.overview.clicked.connect(self.show_overview)
        self.run_models.clicked.connect(self.show_group_training)
        self.queue_models.clicked.connect(self.show_research_queue)
        self.research_report.clicked.connect(self.show_research_report)
        self.mode.currentIndexChanged.connect(self.refresh_preview)
        self.seed.valueChanged.connect(self.refresh_preview)
        self.title.editingFinished.connect(self.refresh_preview)
        self.matrix.currentCellChanged.connect(lambda r, c, *_: self.show_fold(r, c))
        self.groups.currentCellChanged.connect(lambda r, *_: self.show_weights(r))
        self.availability.currentCellChanged.connect(lambda r, *_: self.show_availability(r))
        self.charts.currentCellChanged.connect(lambda r, *_: self.show_chart(r))
        self.lineage.currentCellChanged.connect(lambda r, *_: self.show_lineage(r))
        self.scenario_filter.currentIndexChanged.connect(self.apply_filters)
        self.state_filter.currentIndexChanged.connect(self.apply_filters)
        self.update_buttons()

    def _run(self, function, accept, *, on_error=None):
        if self.busy:
            return
        self.busy = True
        self.summary.setText(ui('Чтение и проверка артефактов · обучение не выполняется…'))
        self.busyChanged.emit(True)
        self.update_buttons()
        self.task = ArtifactTask(function, self)
        self.task.result.connect(accept)
        self.task.failed.connect(on_error or self.handle_error)
        self.task.finished.connect(self._settled)
        self.task.start()

    def _settled(self):
        self.busy = False
        task, self.task = self.task, None
        if task:
            task.deleteLater()
        self.update_buttons()
        self.busyChanged.emit(False)
        self.statusChanged.emit(source_text(self.summary))

    def handle_error(self, error):
        self.source = self.source_hash = self.plan = self.data = self.catalog = None
        self.view_data = None
        self.location.setText(ui('Источник недоступен · выберите P12 или исследовательский план заново.'))
        for view in (self.matrix, self.groups, self.weights, self.availability, self.lineage, self.charts):
            view.setRowCount(0)
        self.detail.clear()
        self.fold_info.clear()
        self.filter_count.clear()
        self.export_note.clear()
        self.summary.setText('UNAVAILABLE · '+diagnostic(error)+ui(' Старые снимки сохранены.'))
        self.update_buttons()
        self.failed.emit(error)

    def update_buttons(self):
        idle = not self.busy
        editable = self.source is not None and self.plan is None
        for w in (self.from_current, self.open_p12, self.open_plan):
            w.setEnabled(idle)
        self.research_report.setEnabled(idle)
        for w in (self.title, self.mode, self.seed, self.import_catalog, self.output):
            w.setEnabled(idle and editable)
        self.freeze.setEnabled(idle and editable and self.data is not None and self.output_dir is not None)
        for w in (self.export, self.overview):
            w.setEnabled(idle and self.plan is not None and self.data is not None)
        self.revise.setEnabled(idle and self.plan is not None and self.data is not None)
        self.run_models.setEnabled(idle and self.plan is not None and self.data is not None
            and self.data['schema'] == api.SCHEMA and self.data['catalog']['mode'] == 'SYN_COMPLETE'
            and self.worker_context is not None)
        self.queue_models.setEnabled(idle and self.plan is not None and self.data is not None and self.data['schema']==api.SCHEMA)
        for w in (self.scenario_filter, self.state_filter):
            w.setEnabled(idle and self.data is not None)

    def load_current(self):
        source = self.current_experiment()
        if source is None:
            from .core import RouteError
            self.handle_error(RouteError('RESEARCH_SOURCE', ui('В шаге12 выберите неизменяемый P12-снимок или ZIP.')))
            return
        self.load_source(source)

    def load_source(self, source):
        source = Path(source)
        self._run(lambda: (source, p12.validate_release(source), file_hash(source/'manifest.json')), self._accept_source)

    def _accept_source(self, value):
        self.source, self.experiment, self.source_hash = value
        self.plan = self.catalog = None
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(0)
        self.mode.blockSignals(False)
        self._source_modes()
        self.refresh_preview()

    def _source_modes(self):
        synthetic = self.experiment['experiment']['scope'] == 'SYNTHETIC_DEMONSTRATION'
        for i in range(1, self.mode.count()):
            self.mode.model().item(i).setEnabled(synthetic and self.mode.itemData(i).startswith('SYN_'))

    def revise_plan(self):
        if self.plan is None:
            return
        root = self.plan
        def prepare():
            data = api.validate_plan(root)
            source = root/'bound_experiment'
            return source, p12.validate_release(source), file_hash(source/'manifest.json'), data
        def accept(value):
            self.source, self.experiment, self.source_hash, data = value
            self.plan = None
            self.catalog = data['catalog']
            self.title.setText(data['title'])
            self.seed.blockSignals(True)
            self.seed.setValue(data['seed'])
            self.seed.blockSignals(False)
            self._source_modes()
            self.mode.blockSignals(True)
            if self.mode.findData('IMPORTED_METADATA') < 0:
                self.mode.addItem(ui('Сведения из открытого плана'), 'IMPORTED_METADATA')
            index = self.mode.findData('IMPORTED_METADATA')
            self.mode.model().item(index).setEnabled(True)
            self.mode.setCurrentIndex(index)
            self.mode.blockSignals(False)
            self.output_dir = None
            self.output.setText(ui('Каталог новой версии…'))
            self.output.setToolTip(ui('Выберите отдельный каталог; прежний план сохраняется.'))
            self.refresh_preview()
        self._run(prepare, accept)

    def refresh_preview(self, *_):
        if self.source is None or self.plan is not None:
            return
        try:
            self.catalog = self.catalog if self.mode.currentData() == 'IMPORTED_METADATA' else make_catalog(self.experiment, self.mode.currentData())
            data = api.build_payload(self.experiment, self.catalog, self.seed.value(),
                str(uuid.UUID(int=0)), None, self.title.text())
            data['barrier']['membership_and_recipe_frozen'] = False
            self.data = data
            self.export_note.clear()
            self.location.setText('P12 '+self.experiment['id']+' · '+str(self.source))
            self.render()
        except Exception as error:
            self.handle_error(error)

    def load_P12_archive(self):
        name, _ = QFileDialog.getOpenFileName(self, ui('Снимок эксперимента P12'), '', 'ZIP (*.zip)')
        if name:
            cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-research-p12'
            def load():
                folder = p12.import_release(name, cache)
                return folder, p12.validate_release(folder), file_hash(folder/'manifest.json')
            self._run(load, self._accept_source)

    def load_plan_dialog(self):
        name, _ = QFileDialog.getOpenFileName(self, ui('Открыть исследовательский план'), '', ui('План или ZIP (manifest.json *.zip)'))
        if name:
            cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-research-plans'
            def load():
                folder = api.import_plan(name, cache) if name.endswith('.zip') else Path(name).parent
                return folder, api.validate_plan(folder)
            self._run(load, self.accept_plan)

    def load_catalog_dialog(self):
        name, _ = QFileDialog.getOpenFileName(self, ui('Сведения TRAIN/CHECK и lineage · только метаданные'), '', 'JSON (*.json)')
        if name:
            def loaded():
                from .research_catalog import validate_catalog
                return validate_catalog(p12.read(name), self.experiment)
            def accept(catalog):
                self.catalog = catalog
                self.mode.blockSignals(True)
                if self.mode.findData('IMPORTED_METADATA') < 0:
                    self.mode.addItem(ui('Импортированные метаданные'), 'IMPORTED_METADATA')
                self.mode.model().item(self.mode.findData('IMPORTED_METADATA')).setEnabled(True)
                self.mode.setCurrentIndex(self.mode.findData('IMPORTED_METADATA'))
                self.mode.blockSignals(False)
                self.refresh_preview()
            self._run(loaded, accept)

    def choose_output(self):
        name = QFileDialog.getExistingDirectory(self, ui('Каталог для новых immutable-планов'))
        if name:
            self.output_dir = Path(name)
            self.output.setText(ui('Каталог: ')+self.output_dir.name)
            self.output.setToolTip(str(self.output_dir))
            self.update_buttons()

    def save_plan(self):
        if self.source is None or self.plan is not None or self.data is None or self.output_dir is None:
            return
        source, output, catalog, seed, title, digest = self.source, self.output_dir, self.catalog, self.seed.value(), self.title.text(), self.source_hash
        def create():
            root = api.create_plan(source, output, catalog=catalog, seed=seed, title=title, expected_source_manifest=digest)
            return root, api.validate_plan(root)
        self._run(create, self.accept_plan)

    def accept_plan(self, value):
        self.plan, self.data = value
        self.source = self.plan/'bound_experiment'
        self.catalog = self.data['catalog']
        self.title.setText(self.data['title'])
        self.seed.blockSignals(True)
        self.seed.setValue(self.data['seed'])
        self.seed.blockSignals(False)
        mode = self.catalog['mode']
        self.mode.blockSignals(True)
        if self.mode.findData(mode) < 0:
            self.mode.addItem(ui('Импортированные метаданные'), mode)
        self.mode.setCurrentIndex(self.mode.findData(mode))
        self.mode.blockSignals(False)
        self.location.setText('READ_ONLY_PLAN · '+str(self.plan))
        self.export_note.clear()
        self.render()

    def render(self):
        data = self.view_data = api.review_payload(self.data)
        coverage = data['coverage']
        state = 'READ_ONLY_PLAN' if self.plan else ui('PREVIEW · не зафиксирован')
        scope = ui('SYN · реальные n0') if data['experiment_scope']=='SYNTHETIC_DEMONSTRATION' else ui('Сведения реестра · научная квалификация NOT_RUN')
        legacy = self.data['schema'] == api.SCHEMA_V1
        profile = ui('Архив V1; текущая проверка V2') if legacy else ui('Проверка V2')
        self.summary.setText(ui('{0} · {1} · {2} · 14 сценариев / 42 ячейки; SYN-состав проверен {3}/42; ограничены {4}/42. В плановом снимке: 126 обучений, фактически 0; runnable 0; accuracy NOT_RUN. Исполнения T52 и очереди T53 открываются отдельно.',
                                 (state), (profile), (scope), (coverage['SYN_metadata_supported_cells']), (coverage['blocked_metadata_cells'])))
        self.overview.setText(ui('Архивный HTML · V1') if legacy else ui('Обзор · без сети'))
        self.export.setText(ui('Экспорт архива V1') if legacy else ui('Экспорт ZIP'))
        self.matrix.blockSignals(True)
        self.matrix.setRowCount(14)
        self.matrix.setVerticalHeaderLabels([s['scenario_id'] for s in data['scenarios']])
        for i, item in enumerate(data['cells']):
            text = STATES[item['metadata_status']]+'\nTRAIN '+('?' if item['expected_TRAIN_sources'] is None else str(item['expected_TRAIN_sources']))+' / CHECK '+('?' if item['expected_CHECK_sources'] is None else str(item['expected_CHECK_sources']))
            cell = QTableWidgetItem(text)
            cell.setToolTip(reason_text(item['reasons'])+'; '+REASONS[item['runtime_reason']])
            cell.setBackground(QColor('#ffecdf' if item['metadata_status']=='BLOCKED' else '#e1f1ef'))
            self.matrix.setItem(i//3, i%3, cell)
        self.matrix.resizeRowsToContents()
        self.matrix.blockSignals(False)
        av = [dict(row, target=t, support=row['targets'][t]) for row in data['catalog']['rows'] for t in ('488_soma','647_soma','DAPI_nucleus')]
        self.availability_rows = av
        self.availability.setRowCount(len(av))
        for i, row in enumerate(av):
            values = [row['design_cell_id'], row['project_id'], row['target'],
                'UNKNOWN' if row['support']['TRAIN'] is None else len(row['support']['TRAIN']),
                'UNKNOWN' if row['support']['CHECK'] is None else len(row['support']['CHECK']), row['test_use_history']]
            for j, v in enumerate(values):
                self.availability.setItem(i,j,QTableWidgetItem('UNKNOWN' if v is None else str(v)))
        self.lineage_rows = data['transfer_matrix']
        self.lineage.setRowCount(len(self.lineage_rows))
        for i, row in enumerate(data['transfer_matrix']):
            for j, v in enumerate([row['model_id'],row['target'],row['checkpoint_hash'],row['test_project_id'],row['novelty_class'],'NOT_RUN']):
                self.lineage.setItem(i,j,QTableWidgetItem('UNKNOWN' if v is None else str(v)))
        self.charts.setRowCount(len(data['charts']))
        for i,c in enumerate(data['charts']):
            for j,v in enumerate([c['id'],c['title_ru'],c['binding_state'],(ui('План составов; модели не обучены в этом снимке') if c['id']=='E21' else ui('План42; фактическое исполнение — в очереди T53') if c['id']=='E31' else ui('Нет исследовательских предсказаний'))]):
                self.charts.setItem(i,j,QTableWidgetItem(v))
        self.apply_filters()
        self.update_buttons()
        self.statusChanged.emit(source_text(self.summary))

    def apply_filters(self, *_):
        if self.view_data is None:
            return
        scenario, state = self.scenario_filter.currentData(), self.state_filter.currentData()
        matches = [(i//3, i%3) for i, c in enumerate(self.view_data['cells'])
                   if (scenario is None or c['scenario_kind'] == scenario)
                   and (state is None or c['metadata_status'] == state)]
        visible = {r for r, _ in matches}
        for r in range(self.matrix.rowCount()):
            self.matrix.setRowHidden(r, r not in visible)
        self.filter_count.setText(ui('Строки {0}/14 · соответствующие ячейки {1}/42', (len(visible)), (len(matches))))
        current = (self.matrix.currentRow(), self.matrix.currentColumn())
        chosen = current if current in matches else matches[0] if matches else None
        if chosen is None:
            self.matrix.setCurrentCell(-1,-1)
            self.groups.setRowCount(0)
            self.weights.setRowCount(0)
            self.detail.clear()
            self.fold_info.setText(ui('Нет составов по выбранным фильтрам. Полный знаменатель плана: 42 ячейки.'))
        else:
            self.matrix.setCurrentCell(*chosen)
            self.show_fold(*chosen)

    def show_fold(self, row, col):
        if self.view_data is None or not 0 <= row < 14 or not 0 <= col < 3:
            return
        self.selected_fold = self.view_data['cells'][row*3+col]
        cell = self.selected_fold
        explanation = reason_text(cell['reasons']) if cell['reasons'] else ui('SYN: состав проверен; GT-массивы и модели не квалифицированы.')
        self.fold_info.setText(cell['scenario_id']+' · '+cell['target']+' · '+explanation)
        self.detail.setPlainText(json.dumps(dict(scenario=cell['scenario_id'], target=cell['target'],
            excluded=cell['excluded_cells'], planned_TRAIN=cell['train_cells'], groups=cell['inner_groups'],
            M=cell['M'], reasons=reason_text(cell['reasons']), audit=cell['leakage_audit'],
            barrier=self.data['barrier']),ensure_ascii=False,indent=2))
        self.groups.setRowCount(3)
        for i, phase in enumerate(cell['phases']):
            for j,v in enumerate([phase['id'],join_text(', ', (phase['gradient_cells'])),join_text(', ', (phase['validation_cells'])),
                phase['M'],'fresh base / optimizer; NOT_RUN']):
                self.groups.setItem(i,j,QTableWidgetItem('UNKNOWN' if v is None else str(v)))
        self.groups.setCurrentCell(2,0)
        self.show_weights(2)

    def show_weights(self, phase):
        if not hasattr(self,'selected_fold') or phase < 0:
            return
        rows = self.selected_fold['phases'][phase]['pool_weights'] or []
        self.weights.setRowCount(len(rows))
        for i,r in enumerate(rows):
            for j,v in enumerate([r['design_cell_id'],r['source_id'][:24]+'…',r['orientation'],r['valid_tiles'],
                                  str(r['weight_numerator'])+'/'+str(r['weight_denominator'])]):
                self.weights.setItem(i,j,QTableWidgetItem(text_value(v)))

    def show_availability(self, row):
        if self.data is not None and 0 <= row < len(getattr(self,'availability_rows',[])):
            self.detail.setPlainText(json.dumps(self.availability_rows[row],ensure_ascii=False,indent=2))

    def show_chart(self, row):
        if self.data is not None and 0 <= row < len(self.data['charts']):
            self.detail.setPlainText(json.dumps(self.data['charts'][row],ensure_ascii=False,indent=2))

    def show_lineage(self, row):
        if self.view_data is not None and 0 <= row < len(getattr(self,'lineage_rows',[])):
            item = self.lineage_rows[row]
            model = next(m for m in self.data['catalog']['model_registrations']
                         if (m['model_id'],m['channel'],m['checkpoint_hash']) ==
                         (item['model_id'],item['target'],item['checkpoint_hash']))
            self.detail.setPlainText(json.dumps(dict(current_review=item,declared_manifest=model,
                loaded_weight_verification='NOT_RUN'),ensure_ascii=False,indent=2))

    def save_zip(self):
        if self.plan is None:
            return
        name,_ = QFileDialog.getSaveFileName(self,ui('Экспорт плана исследования'),str(self.plan.parent/(self.data['id'][:8]+'-research.zip')),'ZIP (*.zip)')
        if name:
            root = self.plan
            def done(value):
                self.export_note.setStyleSheet('color:#286247')
                self.export_note.setText(ui('ZIP сохранён: {0} · {1}байт · SHA256 {2}…', (Path(value['path']).name), (value['bytes']), (value['sha256'][:16])))
                self.render()
            self._run(lambda: api.export_plan(root,name),done,on_error=self.export_error)

    def export_error(self, error):
        if isinstance(error, RouteError) and error.code in ('RESEARCH_EXPORT_EXISTS', 'ARTIFACT_DESTINATION_IMMUTABLE'):
            self.render()
            self.export_note.setStyleSheet('color:#853b16')
            self.export_note.setText(ui('ZIP не сохранён · ')+error.code+' · '+diagnostic(error)+ui(' Открытый план сохранён; выберите другое место.'))
            self.failed.emit(error)
        else:
            # A failed source binding still clears context and execution actions.
            self.handle_error(error)

    def show_overview(self):
        if self.plan is None:
            return
        def show(_):
            self.render()
            self._show_verified_overview()
        self._run(lambda: api.validate_plan(self.plan), show)

    def show_group_training(self):
        if self.plan is None or self.busy or not self.run_models.isEnabled():
            return
        from .grouped_ui import GroupTrainingDialog
        cell = self.selected_fold
        if cell['metadata_status'] != 'SYN_PLAN_CHECKED':
            self.statusChanged.emit(ui('Выбранная ячейка заблокирована; выберите допустимый SYN-состав.'))
            return
        dialog = GroupTrainingDialog(self.plan, cell['scenario_id'], cell['target'], self.worker_context, self)
        def busy(value):
            self.busy = value
            self.update_buttons()
            self.busyChanged.emit(value)
        dialog.busyChanged.connect(busy)
        self.dialogs.append(dialog)
        dialog.setModal(True)
        dialog.show()

    def show_research_queue(self):
        if self.busy or not self.queue_models.isEnabled():
            return
        from .research_queue_ui import ResearchQueueDialog
        dialog=ResearchQueueDialog(self.plan,self.data,self.worker_context,self)
        def busy(value):
            self.busy=value;self.update_buttons();self.busyChanged.emit(value)
        dialog.busyChanged.connect(busy)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _:self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.setModal(True);dialog.show()

    def show_research_report(self):
        if self.busy:return
        from .research_report_ui import ResearchReportDialog
        dialog=ResearchReportDialog(parent=self)
        def busy(value):self.busy=value;self.update_buttons();self.busyChanged.emit(value)
        dialog.busyChanged.connect(busy);self.dialogs.append(dialog)
        dialog.finished.connect(lambda _:self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.setModal(True);dialog.show()
        if self.plan is not None:dialog.load_input(self.plan)

    def _show_verified_overview(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        dialog = QDialog(self)
        dialog.setWindowTitle((ui('Архив V1 · ') if self.data['schema'] == api.SCHEMA_V1 else ui('План V2 · '))+self.data['id'][:8])
        dialog.resize(1380,960)
        layout = QVBoxLayout(dialog)
        view = QWebEngineView(dialog)
        layout.addWidget(view)
        view.load(QUrl.fromLocalFile(str(self.plan/'generalization_report.html')))
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda _: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.show()
