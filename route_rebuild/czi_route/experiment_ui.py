"""Step12: separate experiment registry, qualified gaps and SYN rehearsal."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

from pathlib import Path
import json
from PySide6.QtCore import Qt, Signal, QUrl, QStandardPaths
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import source_text, QWidget, QLabel, QPushButton, QComboBox, QLineEdit, QTableWidget, QTableWidgetItem, QTabWidget, QFileDialog, QInputDialog, QDialog, QPlainTextEdit
from . import experiment as api
from .core import RouteError
from .experiment_metrics import cells

REASONS = {'PROJECT_UNMAPPED': ui('Проект не назначен'), 'BIOLOGICAL_UNIT_UNMAPPED': ui('Образец не зарегистрирован'),
    'REPORT_NOT_BOUND': ui('Нет привязанного отчёта'), 'PRIMARY_C_NOT_QUALIFIED': ui('Первичный C не квалифицирован'),
    'COMMON_MODEL_SET_UNAVAILABLE': ui('Нет общего набора моделей'), 'GUARD_REFERENCE_UNAVAILABLE': ui('Нет общего guard-эталона'),
    'SAMPLING_ANATOMY_UNREGISTERED': ui('Не зарегистрированы анатомия и схема отбора'),
    'PREPARATION_NORMALIZATION_UNQUALIFIED': ui('Подготовка и нормализация не квалифицированы'),
    'REAL_PRIMARY_METRIC_ADAPTER_NOT_IMPLEMENTED': ui('Первичные метрики C пока недоступны'),
    'MODEL_VERSION_CONFOUNDED': ui('Разные поколения моделей'), 'ROUTE_VERSION_CONFOUNDED': ui('Разные методы сегментации'),
    'ZERO_NUMERATOR_NO_LOG': ui('Нулевой числитель: log2 не определён'), 'RATIO_DOMAIN_OR_SCALE': ui('Отношение не определено на этой шкале'),
    'METRIC_OR_COMPARABILITY_UNAVAILABLE': ui('Нет сопоставимого показателя'), 'AVAILABLE': ui('Доступно'),
    'UNAVAILABLE': ui('Недоступно'), 'SYN_ONLY': ui('Только SYN-пример'),
    'SYNTHETIC_ONLY': ui('Только SYN-пример'), 'NOT_COMPARABLE': ui('Несопоставимо'),
    'INCOMPLETE_MATCHED_SCENE_SUPPORT': ui('Общий состав сцен неполон'),
    'EMPTY_EXPECTED_COHORT': ui('Ожидаемый состав сцен пуст'),
    'ZERO_CHANNEL_DENOMINATOR': ui('Нулевой N в знаменателе отношения'),
    'UNDEFINED': ui('Не определено'), 'INPUT_UNAVAILABLE': ui('Вход недоступен')}


def reason_text(value):
    return join_text('; ', (REASONS.get(v, v) for v in value.split(';'))) if value else None


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QTableWidget.NoEditTriggers)
    widget.setSelectionBehavior(QTableWidget.SelectRows)
    widget.setSelectionMode(QTableWidget.SingleSelection)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    widget.horizontalHeader().setStretchLastSection(True)
    return widget


class ExperimentPage(QWidget):
    failed = Signal(object)
    statusChanged = Signal(object)

    def __init__(self, current_report=lambda: None):
        super().__init__()
        self.workspace = self.release = self.payload = self.registry = None
        self.sources = {}
        self.current_report = current_report
        self.imported = False
        self.dialogs = []
        layout = QVBoxLayout(self)
        note = QLabel(ui('Эксперимент · восемь ожидаемых образцов: NaCl/MPTP × 1/4/6/8 недель. '
                      'Идентичности берутся из реестра владельца. Пустая ячейка не становится нулём; инженерный отчёт не становится моделью C.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        top = QHBoxLayout()
        self.new = QPushButton(ui('Новый эксперимент'))
        self.open = QPushButton(ui('Открыть эксперимент'))
        self.reload = QPushButton(ui('Обновить реестр'))
        self.open_zip = QPushButton(ui('Открыть ZIP · только чтение'))
        self.demo = QPushButton(ui('Новый SYN-пример'))
        for w in (self.new, self.open, self.reload, self.open_zip, self.demo):
            top.addWidget(w)
        top.addStretch()
        layout.addLayout(top)
        self.location = QLabel(ui('Отдельный реестр ещё не открыт.'))
        self.location.setTextFormat(Qt.PlainText)
        self.location.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.location)
        row = QHBoxLayout()
        self.versions = QComboBox()
        self.freeze = QPushButton(ui('Сохранить снимок эксперимента'))
        self.export = QPushButton(ui('Экспорт ZIP'))
        self.overview = QPushButton(ui('Открыть обзор · без сети'))
        for w in (self.versions, self.freeze, self.export, self.overview):
            row.addWidget(w, 1 if w is self.versions else 0)
        layout.addLayout(row)
        self.export_note = QLabel('')
        self.export_note.setTextFormat(Qt.PlainText)
        self.export_note.setWordWrap(True)
        self.export_note.setStyleSheet('color:#286247')
        layout.addWidget(self.export_note)
        self.summary = QLabel(ui('Откройте или создайте эксперимент; проекты остаются отдельными biological n.'))
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet('background:#e5edf8;padding:10px')
        layout.addWidget(self.summary)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        registry_page = QWidget()
        registry_layout = QVBoxLayout(registry_page)
        self.matrix = QTableWidget(2, 4)
        self.matrix.setHorizontalHeaderLabels([ui('1 неделя'), ui('4 недели'), ui('6 недель'), ui('8 недель')])
        self.matrix.setVerticalHeaderLabels(['NaCl', 'MPTP'])
        self.matrix.setEditTriggers(QTableWidget.NoEditTriggers)
        self.matrix.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.matrix.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.matrix.setMinimumHeight(165)
        self.matrix.setMaximumHeight(220)
        registry_layout.addWidget(self.matrix)
        row = QHBoxLayout()
        self.attach_current = QPushButton(ui('Добавить отчёт из шага 11'))
        self.attach_zip = QPushButton(ui('Добавить P11 ZIP'))
        self.confound = QPushButton(ui('SYN: новое несовместимое поколение'))
        for w in (self.attach_current, self.attach_zip, self.confound):
            row.addWidget(w)
        row.addStretch()
        registry_layout.addLayout(row)
        self.source_table = table([ui('Проект / источник'), ui('Класс'), ui('Снимок'), ui('Первичный C'), ui('ID источника')])
        registry_layout.addWidget(self.source_table, 1)
        row = QHBoxLayout()
        self.cell = QComboBox()
        for key, treatment, week in cells():
            self.cell.addItem(ui('{0} · {1} недель', (treatment), (week)), key)
        self.unit = QLineEdit()
        self.unit.setPlaceholderText(ui('ID биологической единицы из реестра владельца'))
        self.assign = QPushButton(ui('Привязать выбранный источник'))
        self.clear_cell = QPushButton(ui('Снять привязку'))
        for w in (self.cell, self.unit, self.assign, self.clear_cell):
            row.addWidget(w, 1 if w is self.unit else 0)
        registry_layout.addLayout(row)
        self.tabs.addTab(registry_page, ui('Состав 2×4 и источники'))
        self.comparability = table([ui('Ячейка'), ui('Статус'), ui('Причины / ограничения')])
        self.tabs.addTab(self.comparability, ui('Сопоставимость'))
        self.metrics = table([ui('Ячейка'), ui('Канал'), ui('Метрика'), ui('Значение'), ui('Единица'), ui('Сцены'), ui('Статус'), ui('Причина')])
        self.tabs.addTab(self.metrics, ui('Показатели проектов'))
        self.contrasts = table([ui('Недели'), ui('Канал'), ui('Метрика'), 'NaCl', 'MPTP', 'Δ', 'Fold', 'log2Fold', ui('Статус / причина')])
        self.tabs.addTab(self.contrasts, ui('Контрасты одного срока'))
        self.charts = table(['ID', ui('Представление'), ui('Привязка'), ui('Причина')])
        self.tabs.addTab(self.charts, ui('Реестр E01–E20'))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlaceholderText(ui('Выберите источник, показатель или контраст: здесь появятся состав, знаменатели и происхождение.'))
        self.details.setMaximumHeight(115)
        layout.addWidget(self.details)
        self.new.clicked.connect(lambda: self.guarded(lambda: self.new_workspace(False)))
        self.demo.clicked.connect(lambda: self.guarded(lambda: self.new_workspace(True)))
        self.open.clicked.connect(lambda: self.guarded(self.open_workspace))
        self.reload.clicked.connect(lambda: self.guarded(self.refresh))
        self.open_zip.clicked.connect(lambda: self.guarded(self.open_archive))
        self.versions.currentIndexChanged.connect(lambda: self.guarded(self.choose))
        self.attach_current.clicked.connect(lambda: self.guarded(lambda: self.attach(self.current_report())))
        self.attach_zip.clicked.connect(lambda: self.guarded(self.attach_archive))
        self.assign.clicked.connect(lambda: self.guarded(self.assign_selected))
        self.clear_cell.clicked.connect(lambda: self.guarded(self.unassign_selected))
        self.confound.clicked.connect(lambda: self.guarded(self.confound_demo))
        self.freeze.clicked.connect(lambda: self.guarded(self.save_snapshot))
        self.export.clicked.connect(lambda: self.guarded(self.save_archive, exporting=True))
        self.overview.clicked.connect(lambda: self.guarded(self.open_overview))
        self.matrix.cellClicked.connect(lambda r, c: self.cell.setCurrentIndex(c*2+r))
        self.cell.currentIndexChanged.connect(self.show_unit)
        for view, kind in ((self.source_table, 'sources'), (self.metrics, 'project_metrics'),
                           (self.contrasts, 'same_time_contrasts'), (self.comparability, 'comparability'), (self.charts, 'charts')):
            view.currentCellChanged.connect(lambda r, c, pr, pc, k=kind: self.show_details(k, r))
        self.tabs.currentChanged.connect(lambda _: self.details.clear())
        self.reset()

    def reset(self, message=ui('Ожидает эксперимент')):
        self.payload = self.release = None
        self.export_note.clear()
        self.details.clear()
        self.unit.clear()
        for view in (self.matrix, self.source_table, self.comparability, self.metrics, self.contrasts, self.charts):
            view.clearContents()
            if view is not self.matrix:
                view.setRowCount(0)
        self.summary.setText(message)
        self.update_buttons()
        self.statusChanged.emit(message)

    def guarded(self, fn, *, exporting=False):
        try:
            return fn()
        except Exception as e:
            if exporting and isinstance(e, RouteError) and e.code in ('EXPERIMENT_EXPORT_EXISTS', 'ARTIFACT_DESTINATION_IMMUTABLE'):
                self.export_note.setStyleSheet('color:#853b16')
                self.export_note.setText(ui('ZIP не сохранён · ')+e.code+' · '+diagnostic(e)+ui(' Открытый снимок сохранён; выберите другое место.'))
                self.export_note.setToolTip('')
                self.update_buttons()
            else:
                self.reset('UNAVAILABLE · '+str(e)+ui(' Предыдущие версии сохранены.'))
            self.failed.emit(e)

    def new_workspace(self, synthetic):
        parent = QFileDialog.getExistingDirectory(self, ui('Каталог для отдельного эксперимента'), str(Path.home()/'Documents'))
        if not parent:
            return
        name, ok = QInputDialog.getText(self, ui('Новый SYN-пример') if synthetic else ui('Новый эксперимент'), ui('Название и имя новой папки:'))
        if not ok or not name.strip():
            return
        if name.strip() in ('.', '..') or '/' in name or '\\' in name:
            raise api.RouteError('EXPERIMENT_TITLE', ui('Имя папки не должно содержать разделители пути.'))
        self.set_workspace(api.create_workspace(Path(parent)/name.strip(), name, synthetic=synthetic))

    def open_workspace(self):
        path = QFileDialog.getExistingDirectory(self, ui('Открыть реестр эксперимента'), str(self.workspace or Path.home()/'Documents'))
        if path:
            self.set_workspace(path)

    def set_workspace(self, root):
        api.load_workspace(root)
        self.workspace = Path(root).resolve()
        self.imported = False
        self.refresh()

    def refresh(self, selected=None):
        meta, self.registry, self.sources = api.load_workspace(self.workspace)
        self.versions.blockSignals(True)
        self.versions.clear()
        self.versions.addItem(ui('Текущий реестр · новая версия при сохранении'), None)
        for folder in sorted((self.workspace/'releases').iterdir(), key=lambda p: p.stat().st_mtime_ns):
            if folder.is_dir() and not folder.name.startswith('.'):
                self.versions.addItem(folder.name[:8]+ui(' · неизменяемый снимок'), str(folder))
        if selected:
            self.versions.setCurrentIndex(self.versions.findData(str(selected)))
        self.versions.blockSignals(False)
        self.location.setText(str(self.workspace))
        self.choose()

    def choose(self):
        if not self.workspace and not self.imported:
            return
        if self.imported:
            data = api.validate_release(self.release)
        else:
            selected = self.versions.currentData()
            self.release = Path(selected) if selected else None
            if self.release:
                data = api.validate_release(self.release)
            else:
                meta, self.registry, self.sources = api.load_workspace(self.workspace)
                data = api.build_payload(meta, self.registry, self.sources, 'PREVIEW', self.registry['created_at'])
        self.render(data)

    @staticmethod
    def fill(view, rows):
        view.setRowCount(len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                item = QTableWidgetItem('—' if value is None else str(value))
                item.setToolTip(item.text())
                view.setItem(i, j, item)

    def render(self, data):
        self.payload = data
        self.details.clear()
        self.export_note.clear()
        registry = data['registry']
        sources = data['sources']
        by_cell = {v['design_cell_id']: v for v in data['comparability']}
        synthetic = registry['scope'] == 'SYNTHETIC_DEMONSTRATION'
        for row, (key, treatment, week) in zip(registry['rows'], cells()):
            reason = by_cell[key]
            item = QTableWidgetItem((row['project_id'] or ui('Проект не назначен'))+'\n'+(row['biological_unit_id'] or ui('Образец не указан'))+'\n'+
                                   (ui('Только SYN') if reason['state'] == 'SYNTHETIC_ONLY' else ui('Несопоставимо')))
            item.setToolTip(reason_text(join_text(';', (reason['reasons']))) or ui('Только SYN-пример; научный C не квалифицирован.'))
            item.setBackground(QColor('#def0ec' if reason['state'] == 'SYNTHETIC_ONLY' else '#ffeddf'))
            self.matrix.setItem(int(treatment == 'MPTP'), (1, 4, 6, 8).index(week), item)
        self.fill(self.source_table, [[v['title'], v['kind'], v.get('snapshot_id', 'SYN'),
                                      str(v['primary_done'])+'/'+str(v.get('expected_units', '—')), sid]
                                     for sid, v in sources.items()])
        self.fill(self.comparability, [[v['design_cell_id'], reason_text(v['state']), reason_text(join_text(';', (v['reasons'])) or 'SYN_ONLY')] for v in data['comparability']])
        self.fill(self.metrics, [[r['design_cell_id'], r['channel'], r['metric_id'], r['value'], r['unit'],
                                 str(len(r['contributing_scene_ids']))+'/'+('?' if r['expected_scenes'] is None else str(r['expected_scenes'])),
                                 reason_text(r['status']), reason_text(r['reason'])] for r in data['project_metrics']])
        self.fill(self.contrasts, [[r['weeks_after_exposure'], r['channel'], r['metric_id'], r['NaCl_value'], r['MPTP_value'],
                                   r['absolute_delta'], r['fold'], r['log2fold'], reason_text(r['reason'] or r['log2fold_reason'] or r['status'])]
                                  for r in data['same_time_contrasts']])
        self.fill(self.charts, [[v['id'], v['title_ru'], v['binding_state'], v['reason']] for v in data['charts']])
        state = 'READ_ONLY_IMPORTED' if self.imported else 'FROZEN_SNAPSHOT' if self.release else 'REGISTRY_PREVIEW'
        if self.release and not self.imported and self.registry['id'] != data['registry']['id']:
            state = 'STALE_SNAPSHOT'
        prefix = ui('SYN · виртуальных ячеек ')+str(data['registered_cells'])+ui('/8; реальных biological n=0.') if synthetic else (
            ui('Назначено ')+str(data['registered_cells'])+ui('/8 ячеек; зарегистрированных biological n=')+str(data['biological_n_observed'])+'.')
        self.summary.setText(state+' · '+prefix+ui(' Источников ')+str(len(sources))+ui('. Первичное научное сравнение не готово. ')+
                             (ui('SYN-контрасты: ')+str(sum(r['absolute_delta'] is not None for r in data['same_time_contrasts']))+'/20.'
                              if data['synthetic_comparison_ready'] else ui('Контрасты недоступны: см. причины сопоставимости.')))
        if self.release and data['renderer_profile'] != 'P12_OFFLINE_PLOTLY_V4':
            self.summary.setText(self.summary.text()+ui(' Исторический обзор V1–V3: новый снимок V4 показывает обе панели E04 и ноль на оси Δ.'))
        self.show_unit()
        self.update_buttons()
        self.statusChanged.emit(source_text(self.summary))

    def update_buttons(self):
        editing = bool(self.payload and self.workspace and not self.imported and not self.release)
        synthetic = bool(self.payload and self.payload['registry']['scope'] == 'SYNTHETIC_DEMONSTRATION')
        for w in (self.attach_zip, self.assign, self.clear_cell, self.cell, self.unit):
            w.setEnabled(editing and not synthetic)
        self.attach_current.setEnabled(editing and not synthetic and bool(self.current_report()))
        self.confound.setEnabled(editing and synthetic)
        self.freeze.setEnabled(editing)
        self.export.setEnabled(bool(self.release and self.payload))
        self.overview.setEnabled(bool(self.release and self.payload))
        self.reload.setEnabled(bool(self.workspace and not self.imported))

    def show_details(self, kind, row):
        if not self.payload or row < 0:
            self.details.clear()
            return
        values = list(self.payload['sources'].values()) if kind == 'sources' else self.payload[kind]
        if row >= len(values):
            self.details.clear()
            return
        value = dict(values[row])
        if kind == 'project_metrics' and value.get('component_counts') and value.get('volume_denominator_um3'):
            value['component_density_masks_mm3'] = {k: 1e9*n/value['volume_denominator_um3'] for k, n in value['component_counts'].items()}
        self.details.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))

    def show_unit(self):
        if self.payload:
            row = next(r for r in self.payload['registry']['rows'] if r['design_cell_id'] == self.cell.currentData())
            self.unit.setText(row['biological_unit_id'] or '')

    def attach(self, path):
        if not path:
            raise api.RouteError('EXPERIMENT_REPORT', ui('Откройте готовый отчёт в шаге11 либо добавьте P11 ZIP.'))
        api.import_source(self.workspace, path)
        self.refresh()

    def attach_archive(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Добавить готовый отчёт проекта'), str(Path.home()/'Documents'), 'P11 ZIP (*.zip)')
        if path:
            self.attach(path)

    def assign_selected(self):
        i = self.source_table.currentRow()
        if i < 0:
            raise api.RouteError('EXPERIMENT_SOURCE', ui('Выберите источник в таблице.'))
        sid = self.source_table.item(i, 4).text()
        api.assign_source(self.workspace, self.cell.currentData(), sid, self.unit.text(), self.registry['id'])
        self.refresh()

    def unassign_selected(self):
        api.assign_source(self.workspace, self.cell.currentData(), None, '', self.registry['id'])
        self.refresh()

    def confound_demo(self):
        api.confound_synthetic(self.workspace, self.registry['id'])
        self.refresh()

    def save_snapshot(self):
        self.refresh(api.create_release(self.workspace, expected_registry_id=self.registry['id']))

    def save_archive(self):
        folder = self.workspace/'exports' if self.workspace else Path.home()/'Documents'
        path, _ = QFileDialog.getSaveFileName(self, ui('Экспорт неизменяемого эксперимента'), str(folder/(self.payload['id'][:8]+'-experiment.zip')),
                                            'ZIP (*.zip)', options=QFileDialog.DontConfirmOverwrite)
        if path:
            result = api.export_release(self.release, path)
            self.export_note.setStyleSheet('color:#286247')
            self.export_note.setText(ui('ZIP сохранён: ')+Path(path).name+' · '+str(result['bytes'])+ui(' байт · SHA256 ')+result['sha256'][:12]+'…')
            self.export_note.setToolTip(str(Path(path))+'\nSHA256 '+result['sha256'])

    def open_archive(self):
        path, _ = QFileDialog.getOpenFileName(self, ui('Открыть автономный эксперимент'), str(self.workspace/'exports' if self.workspace else Path.home()/'Documents'), 'ZIP (*.zip)')
        if not path:
            return
        cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'experiment-imports'
        root = api.import_release(path, cache)
        self.workspace = None
        self.imported = True
        self.release = root
        self.versions.blockSignals(True)
        self.versions.clear()
        self.versions.addItem(ui('ZIP · только чтение · ')+self.release.name[:8], str(root))
        self.versions.blockSignals(False)
        self.location.setText(str(Path(path)))
        self.choose()

    def open_overview(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineUrlRequestInterceptor
        api.validate_release(self.release)
        root = self.release
        class Guard(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self, request):
                url = request.requestUrl()
                request.block(url.scheme() not in ('file', 'about', 'data', 'blob') or
                              (url.scheme() == 'file' and not Path(url.toLocalFile()).resolve().is_relative_to(root)))
        class Page(QWebEnginePage):
            def acceptNavigationRequest(self, url, kind, main):
                return url.scheme() in ('about', 'data', 'blob') or (url.scheme() == 'file' and Path(url.toLocalFile()).resolve().is_relative_to(root))
        dialog = QDialog(self)
        dialog.setWindowTitle(ui('Эксперимент · автономный обзор · ')+self.payload['id'][:8])
        dialog.resize(1380, 950)
        layout = QVBoxLayout(dialog)
        browser = QWebEngineView(dialog)
        profile = QWebEngineProfile(dialog)
        page = Page(profile, browser)
        guard = Guard(browser)
        profile.setUrlRequestInterceptor(guard)
        browser.setPage(page)
        dialog.offline_objects = (profile, page, guard)
        layout.addWidget(browser)
        browser.load(QUrl.fromLocalFile(str(root/'experiment_report.html')))
        self.dialogs.append(dialog)
        dialog.show()
