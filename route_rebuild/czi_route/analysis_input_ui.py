"""Read-only dataset passports and traceable views of saved measurements."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json
from pathlib import Path
from threading import Event

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal, Slot, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QHBoxLayout, QTableView, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTabWidget, QWidget

from . import analysis_input_passport as P, analysis_measurement_address as M
from .adaptive_ui import Task
from .core import TARGETS
from .route_layout import compact_combo, fit_available

CHANNELS = dict(zip(TARGETS, ('TH · AF488', 'NeuN · AF647', 'DAPI')))
METRICS = dict(V=ui('Объём опоры'), MASK_V=ui('Объём масок в опоре'), MASK_FRACTION=ui('Доля масок'),
               N=ui('Число обнаружений'), DENSITY=ui('Плотность'))
STATE = dict(OBSERVED=ui('Измерено'), VALID_ZERO=ui('Измеренный ноль'), VALID_EMPTY=ui('Пустая опора'),
             MISSING=ui('Недоступно'), UNDEFINED=ui('Не определено'), PARTIAL=ui('Частичный охват'),
             EXTRAPOLATED=ui('Оценка на 40 мкм'), VERIFIED=ui('Проверено'), NOT_DECLARED=ui('Таблица отсутствует'))
CATALOG = (
    ('MODEL_PROVENANCE', 'methods', ui('Применённая Z-сшивка')),
    ('MODEL_PROVENANCE', 'MODEL_PROVENANCE', ui('Поканальные объёмы')),
    ('MODEL_PROVENANCE', 'labels_declared', ui('Контекстные метки с SHA')),
    ('MODEL_PROVENANCE', 'grid_known', ui('Известная сетка ZYX')),
    ('NATIVE_RETENTION', 'raw_numeric', ui('Сохранён численный RAW')),
    ('MODEL_PROVENANCE', 'raw_declared', ui('Исходный CZI с SHA')),
    ('SUPPORTS', 'p10_numeric', ui('Поля с численным P10')),
    ('CLUSTER_ASSIGNMENTS', 'morph_assignments', ui('Назначения GMM · морфология')),
    ('CHECK_ROSTER', 'CHECK_ROSTER', ui('Назначенные поля CHECK')),
    ('CHECK_PREDICTIONS', 'check_gt_scenes', ui('Поля CHECK с привязкой GT')),
    ('CHECK_PREDICTIONS', 'check_model_sha', ui('Предсказания CHECK с SHA весов')),
    ('CHECK_SCORES', 'CHECK_SCORES', ui('Строки оценок CHECK')),
    ('MODEL_PROVENANCE', 'model_sha256', ui('SHA применённых весов')),
)


def display(value):
    if value is None:
        return '—'
    if isinstance(value, float):
        return format(value, '.12g')
    return str(value)


def json_detail(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


class Rows(QAbstractTableModel):
    def __init__(self, labels, parent):
        super().__init__(parent)
        self.labels, self.items = labels, []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.labels)

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole, Qt.ToolTipRole):
            return display(self.items[index.row()][index.column()])

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.labels[section]
        return super().headerData(section, orientation, role)

    def replace(self, rows):
        self.beginResetModel()
        self.items = rows
        self.endResetModel()


def table(labels, parent):
    view = QTableView(parent)
    model = Rows(labels, view)
    view.setModel(model)
    view.setSelectionBehavior(QTableView.SelectRows)
    view.setSelectionMode(QTableView.SingleSelection)
    view.setAlternatingRowColors(True)
    view.verticalHeader().hide()
    view.horizontalHeader().setStretchLastSection(True)
    return view, model


class InputDialog(QDialog):
    progress = Signal(str, int, int)

    def __init__(self, parent=None, *, experiment=None, project_directory=None):
        super().__init__(parent)
        self.experiment = experiment
        self.project_directory = project_directory
        self.setWindowTitle(ui('COMPASS · Исходные снимки и измерения'))
        self.setObjectName('dataset-input-passport')
        self.resize(1120, 780)
        self.sources, self.result, self.task, self.cancel = {}, None, None, None
        self.close_pending = False
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setPlaceholderText(ui('Путь к snapshot.json или к папке численного снимка'))
        self.path.setAccessibleName(ui('Путь к численному снимку'))
        self.browse = QPushButton(ui('Выбрать снимок…'))
        self.load = QPushButton(ui('Проверить и открыть'))
        bar.addWidget(self.path, 1)
        bar.addWidget(self.browse)
        bar.addWidget(self.load)
        layout.addLayout(bar)
        bar = QHBoxLayout()
        self.project = QComboBox()
        self.project.setAccessibleName(ui('Снимок проекта'))
        self.restore = QPushButton(ui('Открыть сохранённое измерение…'))
        bar.addWidget(self.project, 1)
        bar.addWidget(self.restore)
        layout.addLayout(bar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        passport = QWidget()
        pp = QVBoxLayout(passport)
        self.caption = QLabel(ui('Откройте полученный с сервера или локальный численный снимок.'))
        self.caption.setWordWrap(True)
        self.caption.setStyleSheet('background:#e8f1ee;padding:9px')
        pp.addWidget(self.caption)
        self.pass_table, self.pass_rows = table((ui('Проверка'), *CHANNELS.values()), passport)
        self.pass_table.setColumnWidth(0, 298)
        for col in (1, 2):
            self.pass_table.setColumnWidth(col, 232)
        pp.addWidget(self.pass_table, 2)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName(ui('Происхождение снимка и контрольные суммы'))
        pp.addWidget(self.details, 1)
        self.tabs.addTab(passport, ui('Паспорт'))

        measure = QWidget()
        ml = QVBoxLayout(measure)
        form = QFormLayout()
        ml.addLayout(form)
        self.cohort, self.fields, self.group, self.target = (QComboBox() for _ in range(4))
        self.support, self.count, self.metric_box, self.depth = (QComboBox() for _ in range(4))
        self.object_profile, self.donor_profile = QComboBox(), QComboBox()
        for widget in (self.fields, self.group):
            widget.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            widget.setMinimumContentsLength(16)
        for title, widget in ((ui('Режим результата'), self.group), (ui('Состав полей'), self.cohort),
                              (ui('Поле'), self.fields), (ui('Канал'), self.target), (ui('Опора'), self.support),
                              (ui('Профиль цели'), self.object_profile), (ui('Профиль донора'), self.donor_profile),
                              (ui('Подсчёт'), self.count), (ui('Измерение'), self.metric_box), (ui('Глубина'), self.depth)):
            widget.setAccessibleName(title)
        for title, left, right in ((ui('Режим и состав'), self.group, self.cohort),
                                   (ui('Поле и канал'), self.fields, self.target),
                                   (ui('Опора и глубина'), self.support, self.depth),
                                   (ui('Профили цели и донора'), self.object_profile, self.donor_profile),
                                   (ui('Измерение и правило счёта'), self.metric_box, self.count)):
            bar = QHBoxLayout()
            bar.addWidget(left, 1)
            bar.addWidget(right, 1)
            form.addRow(title, bar)
        self.query_controls = (self.group, self.cohort, self.fields, self.target, self.support, self.depth,
                               self.object_profile, self.donor_profile, self.metric_box, self.count)
        for control in self.query_controls:
            control.currentIndexChanged.connect(self.query_changed)
        for key, title in CHANNELS.items():
            self.target.addItem(title, key)
        for key, title in METRICS.items():
            self.metric_box.addItem(title, key)
        for title, key in ((ui('По якорю'), 'N_anchor'), (ui('По пересечению'), 'N_intersect'), (ui('Полный объект · P10'), 'N_P10')):
            self.count.addItem(title, key)
        self.depth.addItem(ui('Наблюдаемая CORE'), M.DEPTHS[0])
        self.depth.addItem(ui('Оценка на 40 мкм'), M.DEPTHS[1])
        self.target.currentIndexChanged.connect(self.update_support)
        self.support.currentIndexChanged.connect(self.update_donor)
        self.update_support()
        self.run = QPushButton(ui('Показать измерение'))
        self.export = QPushButton(ui('Сохранить JSON или CSV…'))
        bar = QHBoxLayout()
        bar.addWidget(self.run)
        bar.addWidget(self.export)
        ml.addLayout(bar)
        self.result_context = QLabel(ui('Выберите параметры и откройте измерение.'))
        self.result_context.setWordWrap(True)
        ml.addWidget(self.result_context)
        self.values, self.value_rows = table((ui('Поле / образец'), ui('Значение'), ui('Числитель'), ui('Знаменатель'),
                                             ui('Охват'), ui('Статус'), ui('Основание')), measure)
        self.values.setColumnWidth(0, 250)
        ml.addWidget(self.values, 2)
        self.trace = QPlainTextEdit()
        self.trace.setReadOnly(True)
        self.trace.setAccessibleName(ui('Строка измерения и адрес исходной таблицы'))
        ml.addWidget(self.trace, 1)
        self.tabs.addTab(measure, ui('Измерения'))
        from .analysis_field_ui import FieldPane
        self.field_pane = FieldPane(self, table)
        self.tabs.addTab(self.field_pane, ui('Пять опор поля'))
        from .analysis_summary_ui import SummaryPane
        self.summary_pane = SummaryPane(self, table)
        self.tabs.addTab(self.summary_pane, ui('Сводка проекта'))
        from .analysis_summary_analytic_ui import ProjectAnalytics
        self.analytic_pane = ProjectAnalytics(self, table)
        self.tabs.addTab(self.analytic_pane, ui('Аналитические графики'))

        bar = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.stop = QPushButton(ui('Отменить'))
        self.stop.setEnabled(False)
        bar.addWidget(self.status, 1)
        bar.addWidget(self.stop)
        close_button = QPushButton(ui('Закрыть'))
        close_button.setObjectName('analysisInputsClose')
        close_button.clicked.connect(self.close)
        bar.addWidget(close_button)
        layout.addLayout(bar)
        self.browse.clicked.connect(self.choose)
        self.load.clicked.connect(self.open_source)
        self.path.returnPressed.connect(self.open_source)
        self.project.currentIndexChanged.connect(self.show_passport)
        self.cohort.currentIndexChanged.connect(self.show_fields)
        self.group.currentIndexChanged.connect(self.show_fields)
        self.run.clicked.connect(self.calculate)
        self.export.clicked.connect(self.save_result)
        self.restore.clicked.connect(self.restore_result)
        self.stop.clicked.connect(self.cancel_operation)
        self.progress.connect(self.show_progress)
        self.values.selectionModel().currentRowChanged.connect(self.show_trace)
        for control in self.query_controls:
            compact_combo(control, 16)
        self.buttons()
        fit_available(self, 1120, 780)

    def current_source(self):
        return self.sources.get(self.project.currentData())

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Открыть численный снимок'), self.path.text(),
                                             ui('Манифест численного снимка (snapshot.json)'))
        if path:
            self.path.setText(path)
            self.open_source()

    def buttons(self):
        idle = self.task is None
        self.load.setEnabled(idle)
        self.browse.setEnabled(idle)
        self.restore.setEnabled(idle)
        self.run.setEnabled(idle and self.current_source() is not None and self.group.count() > 0)
        self.export.setEnabled(idle and self.result is not None)
        self.stop.setEnabled(not idle)
        self.project.setEnabled(idle)
        for control in self.query_controls:
            control.setEnabled(idle and self.current_source() is not None)
        self.update_donor()
        self.field_pane.buttons()
        self.summary_pane.buttons()
        self.analytic_pane.setEnabled(idle)
        if hasattr(self,'animal_comparison'):
            self.animal_comparison.setEnabled(idle)

    def work(self, operation, show, message):
        if self.task is not None:
            return
        cancel = self.cancel = Event()
        task = self.task = Task(lambda: operation(cancel), self)
        self.status.setText(message)
        self.status.setToolTip('')
        self.operation_done = show
        task.done.connect(self.accept_result)
        task.failed.connect(self.failed)
        task.finished.connect(self.finish)
        self.buttons()
        task.start()

    @Slot(object)
    def accept_result(self, value):
        if self.cancel.is_set():
            self.status.setText(ui('Операция остановлена. Последняя открытая редакция сохранена.'))
            return
        try:
            self.operation_done(value)
        except Exception as error:
            self.failed(error)

    def finish(self):
        self.task.fn = None
        self.operation_done = None
        self.task.deleteLater()
        self.task = self.cancel = None
        self.buttons()
        if self.close_pending:
            self.close_pending = False
            QTimer.singleShot(0, self.close)

    def failed(self, error):
        self.status.setText(diagnostic(error))
        self.status.setToolTip(getattr(error, 'code', type(error).__name__))

    def cancel_operation(self):
        if self.cancel is not None:
            self.cancel.set()
            self.stop.setEnabled(False)
            self.status.setText(ui('Остановка чтения…'))

    def closeEvent(self, event):
        if self.task is not None:
            self.close_pending = True
            self.cancel_operation()
            event.ignore()
            return
        super().closeEvent(event)

    def open_source(self):
        path = self.path.text().strip()
        if path:
            self.work(lambda cancel: P.open_source(path, cancel=cancel, progress=self.progress.emit,
                                                  experiment=self.experiment),
                      self.add_source, ui('Проверяю файлы снимка…'))

    def show_progress(self, table_name, index, total):
        if self.cancel is None or self.cancel.is_set():
            return
        if table_name == 'Поля':
            self.status.setText(ui('Рассчитано полей {0}/{1}', (index), (total)))
        else:
            self.status.setText(ui('Проверка {0}/{1} · {2}', (index), (total), (table_name)))

    def add_source(self, source):
        passport = source.passport
        numeric = passport['numeric_id']
        self.sources[numeric] = source
        idx = self.project.findData(numeric)
        name = passport['project']['biological_unit_id'] or passport['source_project_id']
        if idx == -1:
            self.project.addItem(ui('{0} · {1} полей · {2}', (name), (passport['fields']), (numeric[:10])), numeric)
            idx = self.project.count() - 1
        self.project.setCurrentIndex(idx)
        self.show_passport()
        self.tabs.setCurrentIndex(0)
        self.status.setText(ui('Снимок открыт. Проверены контрольные суммы манифеста и прочитанных таблиц.'))

    def show_passport(self):
        source = self.current_source()
        self.field_pane.set_source(source)
        self.summary_pane.set_source(source)
        self.analytic_pane.unbind(source)
        if source is None:
            return
        p = source.passport
        project = p['project']
        label = project['biological_unit_id'] or ui('Исходный проект')
        scope = ui('Идентичность подтверждена') if project['state'] == 'REGISTERED' else ui('Без привязки к эксперименту')
        self.caption.setText(ui('{0} · 1 биологический образец · {1} полей · {2} объёмов\nRAW: {3}/{4} объёмов · карта ткани: {5}/{6} · {7}',
                                 (label), (p['fields']), (p['units']), (display(p['native_numeric_units'])), (p['units']), (display(p['registered_tissue_units'])), (p['units']), (scope)))
        items = p['channels']
        rows = []
        for table_key, key, title in CATALOG:
            values = []
            for item in (items[t] for t in TARGETS):
                value = item.get(key, 0) if p['tables'][table_key]['state'] == 'VERIFIED' else None
                if isinstance(value, list):
                    value = join_text(', ', (value)) or '—'
                values.append(value)
            rows.append((title, *values))
        rows.append((ui('Эталон GMM · морфология'), *(join_text(', ', (
            {'FITTED': ui('Построен'), 'INSUFFICIENT_SUPPORT': ui('Недостаточно данных')}.get(m['state'], m['state'])
            + (ui(' · файл проверен') if m['file_state'] == 'VERIFIED' else '')
            for m in items[t]['morphology'])) or '—' for t in TARGETS)))
        for key, title in (('labels_matching', ui('Метки · сверено в архиве')), ('weights_matching', ui('Веса · сверено в архиве')),
                           ('native_raw_bytes_verified', ui('Нативный RAW · проверены байты')),
                           ('selected_epochs', ui('Эпохи · подтверждённый журнал')),
                           ('gt_sha_bound', ui('CHECK · SHA GT в исходном плане'))):
            rows.append((title, *(items[t]['archived_evidence'].get(key) for t in TARGETS)))
        self.pass_rows.replace(rows)
        factor_text = {'w6': ui('6 недель'), 'w8': ui('8 недель')}.get(project['factors'].get('week'))
        ident = [
            ui('Численный результат {0}', (p['numeric_id'])),
            ui('Снимок {0}', (p['snapshot_id'])),
            ui('SHA манифеста {0}', (p['manifest_sha256'])),
            f"SHA commit.json {p['commit_sha256']}",
            ui('UUID источника {0}', (p['source_project_id'])),
            ui('Канонический UUID {0}', (project['canonical_project_id'])),
        ]
        if factor_text:
            ident.insert(0, ui('Экспозиция NaCl · {0}', (factor_text)))
        self.details.setPlainText(join_text('\n', (ident)) + '\n\n' + json_detail(p))
        self.group.clear()
        for group in source.groups:
            self.group.addItem(group.split('|')[-1], group)
        self.cohort.clear()
        for name, value in source.cohorts.items():
            if value['scene_ids'] or name == 'ALL_EXPECTED':
                self.cohort.addItem(ui('{0} · {1}', (name), (len(value['scene_ids']))), name)
        self.object_profile.clear()
        self.donor_profile.clear()
        profiles = {key[-2] for key in source.supports}
        self.object_profile.addItem(ui('Все сохранённые ID'), 'ALL_IDS')
        self.donor_profile.addItem(ui('Все сохранённые ID'), 'ALL_IDS')
        for profile in sorted(profiles - {'ALL_IDS'}):
            self.object_profile.addItem(profile, profile)
            self.donor_profile.addItem(profile, profile)
        self.show_fields()
        self.buttons()

    def show_fields(self):
        source = self.current_source()
        self.fields.clear()
        self.fields.addItem(ui('Все поля выбранного состава'), None)
        if source and (cohort := self.cohort.currentData()) in source.cohorts:
            group = self.group.currentData()
            for scene in sorted(source.cohorts[cohort]['scene_ids']):
                unit = source.units.get((group, scene, TARGETS[0]))
                native = (unit.data.get('native') or {}) if unit else {}
                native_scene = native.get('scene') or {}
                file = Path((native.get('file') or {}).get('path', '')).name
                index = native_scene.get('selectors', {}).get('S')
                label = ui('{0} · S{1:03d} · {2}', (file), (index), (scene[:10])) if file and type(index) is int else scene
                self.fields.addItem(label, scene)

    def update_support(self):
        self.support.clear()
        self.support.addItem(ui('Общая наблюдаемая область CORE'), 'COMMON_CORE')
        if self.target.currentData() in M.DONORS:
            self.support.addItem(ui('Внутри масок ') + CHANNELS[M.DONORS[self.target.currentData()]], 'DONOR_MASK')
        self.update_donor()

    def update_donor(self):
        self.donor_profile.setEnabled(self.task is None and self.support.currentData() == 'DONOR_MASK')

    def query_changed(self):
        if self.result is not None and self.task is None:
            self.status.setText(ui('Изменены параметры. В таблице показана предыдущая редакция измерения.'))

    def calculate(self):
        source = self.current_source()
        settings = dict(group=self.group.currentData(), cohort=self.cohort.currentData(),
            scene=self.fields.currentData(), target=self.target.currentData(), metric=self.metric_box.currentData(),
            support=self.support.currentData(), count_rule=self.count.currentData(), depth=self.depth.currentData(),
            object_profile=self.object_profile.currentData(), donor_profile=self.donor_profile.currentData())

        def measure(cancel):
            return M.evaluate(source, M.request(source, **settings), cancel=cancel)

        self.work(measure, self.show_result, ui('Читаю сохранённые вклады полей…'))

    def show_result(self, value):
        self.result = value
        top = value['rows'] if value['query']['aggregation_unit'] == 'BIOLOGICAL_N' else []
        self.result_rows = top + value['field_rows']
        self.contributions = {row['id']: row for row in value['contributions']}
        items = []
        for row in self.result_rows:
            coverage = row['coverage']
            reason = M.REASONS.get(row['reason'], row['reason'])
            scope = row['scene_id'] or row.get('biological_unit_id') or ui('Один образец')
            items.append((scope, row['value'], row['numerator'], row['denominator'],
                          f"{coverage['numeric']}/{coverage['expected']}", STATE.get(row['state'], row['state']), reason))
        self.value_rows.replace(items)
        self.tabs.setCurrentIndex(1)
        if items:
            self.values.setCurrentIndex(self.value_rows.index(0, 0))
        q = value['query']
        project = q['binding']['biological_unit_id'] or q['binding']['source_project_id']
        support = ui('общая CORE') if q['donor_target'] is None else ui('маски ') + CHANNELS[q['donor_target']]
        depth = ui('наблюдение') if q['scenario']['depth'] == M.DEPTHS[0] else ui('оценка на 40 мкм')
        self.result_context.setText(ui('{0} · {1} · {2} ({3}) · {4} · {5}', (project), (CHANNELS[q['target']]), (METRICS[q['endpoint']['metric']]), (q['endpoint']['unit']), (support), (depth)))
        self.status.setText(ui('Запрос {0} · результат {1}', (q['id'][:12]), (value['id'][:12])))

    def show_trace(self, current, _previous):
        if not current.isValid() or self.result is None:
            return
        row = self.result_rows[current.row()]
        detail = dict(query=self.result['query'], row=row,
                      contribution=self.contributions.get(row.get('contribution_id')))
        self.trace.setPlainText(json_detail(detail))
        self.trace.moveCursor(QTextCursor.Start)

    def save_result(self):
        path, selected = QFileDialog.getSaveFileName(self, ui('Сохранить измерение'),
            ui('измерение-{0}.json', (self.result['id'][:10])), ui('Результат (JSON) (*.json);;Таблица (CSV) (*.csv)'))
        if not path:
            return
        path = Path(path)
        if not path.suffix:
            path = path.with_suffix('.csv' if 'CSV' in selected else '.json')
        value = self.result
        self.work(lambda cancel: M.export(value, path, cancel=cancel),
                  lambda _: self.status.setText(ui('Сохранено: {0}', (path))), ui('Сохраняю измерение…'))

    def restore_result(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Открыть сохранённое измерение'), '', ui('Результаты (*.json)'))
        if path:
            self.work(lambda cancel: M.open_result(path, cancel=cancel), self.show_saved,
                      ui('Проверяю сохранённые строки…'))

    def show_saved(self, value):
        q = value['query']
        s = q['scenario']
        self.project.setCurrentIndex(self.project.findData(q['binding']['numeric_id']))
        self.show_passport()
        controls = (
            (self.group, s['analysis_group'], s['analysis_group'].split('|')[-1]),
            (self.cohort, s['cohort'], s['cohort']),
            (self.fields, q['scene_id'], q['scene_id'] or ui('Все поля выбранного состава')),
            (self.target, q['target'], CHANNELS[q['target']]),
            (self.support, q['support_type'], q['support_type']),
            (self.object_profile, s['object_profile'], s['object_profile']),
            (self.donor_profile, s['donor_profile'], s['donor_profile']),
            (self.metric_box, q['endpoint']['metric'], METRICS[q['endpoint']['metric']]),
            (self.count, s['count_rule'], s['count_rule']),
            (self.depth, s['depth'], s['depth']),
        )
        for combo, key, label in controls:
            index = combo.findData(key)
            if index < 0 and key is not None:
                combo.addItem(label, key)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        self.show_result(value)
