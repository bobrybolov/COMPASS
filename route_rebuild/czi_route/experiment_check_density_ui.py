"""Default experiment comparison on the manual CHECK roster."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QStackedWidget, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QLabel, QPlainTextEdit, QProgressBar, QTableWidgetItem, QWidget

from .core import TARGETS
from . import experiment_measurement_registry as Registry
from .experiment_comparison_sources_ui import DensityPlot, METRIC_NAMES, SourcesPane, SubsetDialog, passport
from .experiment_qt import Work, button, table
from .learning_ui import keep_dialog
from .route_layout import fit_available


CHANNELS = dict(zip(TARGETS, ('AF488 / TH', 'AF647 / NeuN', 'DAPI')))
STATUS = {
    'READY': ui('Готово'),
    'PARTIAL': ui('Неполный состав'),
    'UNAVAILABLE': ui('Ожидает входы'),
    'WAIT_GT': ui('Ожидает разметку'),
    'WAIT_COMMON_P10': ui('Ожидает общий P10'),
    'GT_3D_ID_SCOPE_UNCONFIRMED': ui('Ожидает подтверждение ID по Z'),
}


def number(value, digits=2):
    return '—' if value is None else f'{value:,.{digits}f}'.replace(',', ' ').replace('.', ',')


def acquired_z(field):
    z = field.get('geometry', {}).get('source_z')
    if not z:
        return '—'
    return str(z[0]) if len(z)==1 else f'{z[0]}–{z[-1]}'


def check_table(headers, widths):
    widget = table(headers)
    widget.setWordWrap(False)
    widget.setShowGrid(False)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().setVisible(False)
    widget.verticalHeader().setDefaultSectionSize(26)
    for column, width in enumerate(widths):
        widget.setColumnWidth(column, width)
    return widget


def cell(value, *, numeric=False):
    item = QTableWidgetItem(value)
    item.setToolTip(value)
    if numeric:
        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    return item


class CheckDensityDialog(QDialog):
    def __init__(self, root, parent=None, *, open_full, open_model=None):
        super().__init__(parent)
        self.root = Path(root)
        self.task = None
        self.data = None
        self.selection = None
        self.saved = {}
        self.live_groups = None
        self.close_pending = False
        self.views = []
        self.catalog = self.field_cache = self.input_index = self.subset = None
        self.pending_catalog = False
        self.setWindowTitle(ui('COMPASS · сравнить проекты'))
        outer = QVBoxLayout(self)
        bar = QHBoxLayout()
        outer.addLayout(bar)
        self.measure_selector = QComboBox()
        self.measure_selector.setObjectName('comparisonSourceMetric')
        self.measure_selector.setMinimumContentsLength(17)
        self.measure_selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for metric in ('DENSITY',*(m for m in Registry.METRICS if m!='DENSITY'),
                       *Registry.DONOR,*Registry.RAW_EXTRA,*Registry.MODEL_CHECK):
            contract = Registry.source_contract(metric)
            self.measure_selector.addItem(METRIC_NAMES.get(metric,metric),metric)
            available = join_text(' · ', (Registry.SOURCE_NAMES[s] for s in contract['routes']))
            self.measure_selector.setItemData(self.measure_selector.count()-1,
                                    join_text(' · ', (x for x in (contract['formula'],contract['unit'],available) if x)),
                                    Qt.ToolTipRole)
        bar.addWidget(QLabel(ui('Показатель')))
        bar.addWidget(self.measure_selector)
        self.source = QComboBox()
        self.source.setObjectName('comparisonSourceKind')
        for kind,label in Registry.SOURCE_NAMES.items():
            self.source.addItem(label,kind)
        self.source.setCurrentIndex(self.source.findData(Registry.MANUAL))
        bar.addWidget(QLabel(ui('Источник')))
        bar.addWidget(self.source)
        self.channel = QComboBox()
        self.channel.setObjectName('checkDensityChannel')
        self.donor = QComboBox()
        self.donor.setObjectName('comparisonSourceDonor')
        for target, label in CHANNELS.items():
            self.channel.addItem(label, target)
            self.donor.addItem(label,target)
        self.donor.setCurrentIndex(1)
        bar.addWidget(QLabel(ui('Канал')))
        bar.addWidget(self.channel)
        self.donor_label = QLabel(ui('Донор'))
        bar.addWidget(self.donor_label)
        bar.addWidget(self.donor)
        self.raw_role = QComboBox()
        self.raw_role.setObjectName('comparisonRawScope')
        for label, role in ((ui('Поля CHECK'),'CHECK'),(ui('Поля проекта'),'PROJECT')):
            self.raw_role.addItem(label,role)
        bar.addWidget(self.raw_role)
        bar.addStretch()
        actions = QHBoxLayout()
        outer.addLayout(actions)
        self.refresh_button = button(ui('Обновить'), self.read_current, actions, 'refreshCheckDensity')
        self.open_saved = button(ui('Открыть расчёт…'), self.read_saved, actions, 'openCheckDensity')
        self.subset_button = button(ui('Подмножество CHECK…'),self.choose_subset,actions,'comparisonCheckSubset')
        self.measure_button = button(ui('Измерить CHECK…'),self.open_measurements,actions,'comparisonLocalCheck')
        actions.addStretch()
        self.saved_summaries = button(ui('Сохранённые сводки'),self.choose_summaries,actions,'comparisonSavedSummaries')
        if open_model:
            button(ui('Проверка моделей…'),open_model,actions,'comparisonCheckModels')
        button(ui('Сравнить полные датасеты…'), open_full, actions, 'compareFullDatasets')
        self.subtitle = QLabel()
        self.subtitle.setTextFormat(Qt.PlainText)
        self.subtitle.setWordWrap(True)
        outer.addWidget(self.subtitle)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages,1)
        self.manual_page = QWidget()
        manual = QVBoxLayout(self.manual_page)
        manual.setContentsMargins(0,0,0,0)
        self.pages.addWidget(self.manual_page)
        self.sources = SourcesPane(self)
        self.pages.addWidget(self.sources)
        graph = QSplitter(Qt.Horizontal)
        manual.addWidget(graph)
        self.plot = DensityPlot(self)
        self.animals = check_table(('A', 'B', ui('Проект'), 'CHECK', ui('Объекты P10'),
                                   ui('V P10, мкм³'), ui('Объекты/мм³'), ui('Состояние'), ui('Паспорт')),
                                  (34,34,115,52,88,89,98,115))
        self.animals.setObjectName('checkDensityAnimals')
        graph.addWidget(self.plot)
        graph.addWidget(self.animals)
        graph.setSizes([310,827])
        self.effect = QLabel()
        self.effect.setObjectName('checkDensityContrast')
        self.effect.setWordWrap(True)
        manual.addWidget(self.effect)
        self.fields = check_table((ui('Стек CHECK'), ui('Приобр. Z'), ui('Объекты P10'), ui('V P10, мкм³'), ui('Объекты/мм³'), ui('Состояние')),
                                  (165,95,106,113,120))
        self.fields.setObjectName('checkDensityFields')
        manual.addWidget(self.fields, 1)
        view_bar = QHBoxLayout()
        manual.addLayout(view_bar)
        self.inspect = button(ui('Открыть W и GT…'), self.open_field, view_bar, 'checkDensityInspect')
        self.field_hint = QLabel()
        self.field_hint.setWordWrap(True)
        self.field_hint.setTextFormat(Qt.PlainText)
        view_bar.addWidget(self.field_hint, 1)
        self.detail = QPlainTextEdit()
        self.detail.setObjectName('checkDensityProof')
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(104)
        manual.addWidget(self.detail, 1)
        footer = QHBoxLayout()
        outer.addLayout(footer)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName('checkDensityStatus')
        footer.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.hide()
        footer.addWidget(self.progress)
        self.save = button(ui('Сохранить расчёт…'), self.export, footer, 'saveCheckDensity')
        button(ui('Закрыть'), self.close, footer, 'closeCheckDensity')
        for widget in (self.measure_selector,self.source,self.channel,self.donor,self.raw_role):
            widget.currentIndexChanged.connect(self.refresh)
        self.animals.itemChanged.connect(self.select_group)
        self.animals.currentCellChanged.connect(self.show_fields)
        self.animals.currentCellChanged.connect(self.plot.select)
        self.plot.picked.connect(lambda index: self.animals.setCurrentCell(index,2))
        self.fields.currentCellChanged.connect(self.field_details)
        self.fields.cellDoubleClicked.connect(self.open_field)
        self.update_controls()
        fit_available(self, 1250, 785)
        QTimer.singleShot(0, self.refresh)

    def update_controls(self):
        idle = self.task is None and not self.close_pending
        manual = self.is_density()
        for widget in (self.channel, self.refresh_button, self.open_saved, self.animals, self.fields,
                       self.donor,self.raw_role):
            widget.setEnabled(idle)
        for widget in (self.measure_selector,self.source,self.saved_summaries):
            widget.setEnabled(idle and not self.saved)
        paired = Registry.source_contract(self.measure_selector.currentData())['channels']=='ORDERED_PAIR'
        self.donor_label.setVisible(paired)
        self.donor.setVisible(paired)
        self.raw_role.setVisible(self.source.currentData()==Registry.RAW)
        self.subset_button.setVisible(manual and not self.saved)
        self.subset_button.setEnabled(idle and bool(self.catalog and self.catalog['manual']))
        local = Registry.source_contract(self.measure_selector.currentData())['routes'].get(self.source.currentData())
        self.measure_button.setEnabled(idle and not self.saved and self.catalog is not None and local is not None
                                       and self.source.currentData() in (Registry.MANUAL,Registry.RAW,Registry.MODEL)
                                       and (self.source.currentData()!=Registry.RAW or self.raw_role.currentData()=='CHECK')
                                       and self.measure_selector.currentData() not in Registry.MODEL_CHECK)
        self.save.setVisible(manual)
        self.save.setEnabled(idle and manual and self.data is not None and bool(self.data['animals']))
        field = self.current_field()[1]
        self.inspect.setEnabled(bool(idle and field and not self.saved and field.get('source_id')
                                     and field['state']=='READY'))
        if self.saved:
            subtitle = ui('Сохранённый снимок · ручная GT CHECK · наблюдаемый CORE · внутренняя рамка P10')
        elif manual:
            subtitle = ui('Текущий каталог · ручная GT CHECK · наблюдаемый CORE · внутренняя рамка P10')
        else:
            subtitle = ui('Текущий каталог · ')+Registry.SOURCE_NAMES[self.source.currentData()]
        subset = self.data.get('subset') if self.saved and self.data else self.subset if manual else None
        self.subtitle.setText(subtitle+(' · '+subset['label'] if subset else ''))
        self.refresh_button.setText(ui('К текущему каталогу') if self.saved else ui('Обновить'))

    def is_density(self):
        return self.measure_selector.currentData()=='DENSITY' and self.source.currentData()==Registry.MANUAL

    def choose_summaries(self):
        self.source.setCurrentIndex(self.source.findData(Registry.SAVED))

    def choose_subset(self):
        dialog = SubsetDialog(self.catalog,self.subset,self)
        if dialog.exec()==QDialog.Accepted:
            self.subset = dialog.result_value
            self.refresh()

    def open_measurements(self):
        from .experiment_check_measurement_ui import MeasurementDialog

        code = self.measure_selector.currentData()
        channels = [self.channel.currentData()]
        if Registry.source_contract(code)['channels']=='ORDERED_PAIR':
            channels.append(self.donor.currentData())
        initial = dict(metric=code,source=self.source.currentData(),channels=channels)
        child = keep_dialog(self.views,MeasurementDialog(self.root,initial,self.catalog,self))
        child.scope = self.subset
        child.show()

    def registry_updated(self, base):
        if not self.catalog or base['experiment_id']!=self.catalog['experiment_id'] or (
                self.catalog['revision'][0]==base['revision']):
            return
        if self.isVisible() and not self.saved:
            self.pending_catalog = True
            if not self.busy():
                self.refresh(force=True)

    def work(self, fn, accept, message):
        if self.task is not None or self.close_pending:
            return
        state = {}
        task = Work(fn, self)
        self.task = task
        self.update_controls()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText(message)
        task.result.connect(lambda value: state.update(value=value), Qt.QueuedConnection)
        task.failed.connect(lambda error: state.update(error=error), Qt.QueuedConnection)
        task.progress.connect(self.show_progress, Qt.QueuedConnection)

        def finished():
            self.task = None
            task.deleteLater()
            self.progress.hide()
            if self.close_pending:
                self.close()
                return
            try:
                if 'error' in state:
                    self.status.setText(str(state['error']))
                elif 'value' in state:
                    accept(state['value'])
            except Exception as error:
                self.status.setText(diagnostic(error))
            finally:
                self.update_controls()
                if self.pending_catalog and not self.saved:
                    QTimer.singleShot(0,lambda:self.refresh(force=True))

        task.finished.connect(finished, Qt.QueuedConnection)
        task.start()

    def show_progress(self, done, total, name):
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.status.setText(ui('Проверено проектов {0}/{1} · {2}', (done), (total), (name)))

    def refresh(self, *_, force=False):
        if self.task is not None or self.close_pending:
            return
        if self.saved:
            self.show_saved()
            return
        self.pending_catalog = False
        manual = self.is_density()
        self.pages.setCurrentWidget(self.manual_page if manual else self.sources)
        if manual:
            self.clear_result()
        target = self.channel.currentData()
        metric, source, donor, role = (w.currentData() for w in (self.measure_selector,self.source,self.donor,self.raw_role))
        contract = Registry.source_contract(metric)
        if contract['channels']=='ORDERED_PAIR' and donor==target:
            with QSignalBlocker(self.donor):
                self.donor.setCurrentIndex((self.channel.currentIndex()+1)%len(TARGETS))
            donor = self.donor.currentData()
        channels = [target,donor] if contract['channels']=='ORDERED_PAIR' else [target]
        if not manual:
            self.sources.show_rows([],contract,contract['routes'].get(source))
        previous, subset, cache, index = self.catalog, self.subset, self.field_cache, self.input_index

        def load(boundary, progress):
            from . import experiment_check_density as density, experiment_comparison_sources as catalog
            from .analysis_contracts import require
            reusable = previous is not None and not force and catalog.current(self.root,previous)
            index_value = index if index is not None else catalog.Index()
            context = previous if reusable else catalog.read_catalog(self.root,index=index_value,
                                                                       boundary=boundary,progress=progress)
            measured = None
            rows = None
            cache_value = cache
            if manual:
                cache_value = cache if cache is not None else density.FieldCache()
                measured = density.calculate(self.root,target,subset=subset,cache=cache_value,
                                             boundary=boundary,progress=progress)
            else:
                rows = catalog.availability(context,metric,channels,source,role=role)
            require((measured is None or measured['revision']==context['revision']) and catalog.current(self.root,context),
                    'COMPARISON_SOURCES_STALE',ui('Входы изменились. Обновите сравнение.'))
            return context,measured,cache_value,index_value,rows

        def accept(value):
            self.catalog, measured, self.field_cache, self.input_index, rows = value
            if manual:
                self.accept_live(measured)
            else:
                self.sources.show_rows(rows,contract,contract['routes'].get(source))
                self.status.setText(ui('Текущий каталог · {0} проектов', (len(rows))))

        self.work(load,accept,ui('Проверка источников сравнения…'))

    def clear_result(self):
        self.data = self.selection = None
        self.animals.setRowCount(0)
        self.plot.show_animals([], ([], []))
        self.fields.setRowCount(0)
        self.effect.clear()
        self.detail.clear()
        self.field_hint.clear()
        self.update_controls()

    def accept_live(self, data):
        self.data = data
        animals = data['animals']
        if self.live_groups is None:
            if len(animals)==2 and animals[0]['environment']==animals[1]['environment']:
                self.live_groups = ([animals[0]['project_id']], [animals[1]['project_id']])
        self.draw_animals(self.live_groups or ([], []))
        ready = sum(a['state']=='READY' for a in animals)
        self.status.setText(ui('Текущий каталог · полный CHECK у {0}/{1} проектов', (ready), (len(animals)))
                            if not self.subset else ui('Объявленный вопрос · готово {0}/{1}', (ready), (len(animals))))

    def draw_animals(self, groups):
        animals = self.data['animals']
        header_height = self.animals.horizontalHeader().sizeHint().height()
        row_height = self.animals.verticalHeader().defaultSectionSize()
        self.animals.setFixedHeight(header_height + row_height * min(max(3,len(animals)),8) + 10)
        self.animals.blockSignals(True)
        try:
            self.animals.setRowCount(len(animals))
            for row, animal in enumerate(animals):
                project = animal['project_id']
                for col, group in enumerate(groups):
                    mark = QTableWidgetItem()
                    flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
                    if not self.saved:
                        flags |= Qt.ItemIsUserCheckable
                    mark.setFlags(flags)
                    mark.setCheckState(Qt.Checked if project in group else Qt.Unchecked)
                    self.animals.setItem(row,col,mark)
                issue = animal.get('issue')
                title = animal['title'] + (' · SYN' if animal['environment']=='SYNTHETIC' else '')
                coverage = f'{animal["ready"]}/{animal["expected"]}' if animal['expected'] else '—'
                person = (self.catalog or {}).get('people',{}).get(project) if not self.saved else None
                values = (title, coverage, number(animal['N_P10'],0),
                          number(animal['V_P10_um3']), number(animal['density_mm3']),
                          issue['detail'] if issue else STATUS[animal['state']],
                          passport(person or animal.get('passport',{})) or '—')
                for col, value in enumerate(values,2):
                    self.animals.setItem(row,col,cell(value,numeric=3<=col<=6))
        finally:
            self.animals.blockSignals(False)
        self.animals.setCurrentCell(0,2)
        self.show_fields(self.animals.currentRow())
        self.update_contrast()
        self.update_controls()

    def groups(self):
        a, b = [], []
        for row, animal in enumerate(self.data['animals']):
            for col, group in enumerate((a,b)):
                if self.animals.item(row,col).checkState()==Qt.Checked:
                    group.append(animal['project_id'])
        return a,b

    def select_group(self, item):
        if self.data is None or self.saved or item.column()>=2:
            return
        if item.checkState()==Qt.Checked:
            self.animals.blockSignals(True)
            try:
                self.animals.item(item.row(),1-item.column()).setCheckState(Qt.Unchecked)
            finally:
                self.animals.blockSignals(False)
        self.live_groups = self.groups()
        self.update_contrast()

    def update_contrast(self):
        from .experiment_check_density import contrast
        state = self.data['contrast'] if self.saved else contrast(self.data['animals'],*self.groups())
        self.selection = state
        self.plot.show_animals(self.data['animals'],(state['A'],state['B']))
        pair = ui('Группа A · n={0}     Группа B · n={1}', (state['n_A']), (state['n_B']))
        reason = {
            'WAIT_TWO_GROUPS': ui('Отметьте проекты в двух группах.'),
            'DUPLICATE_ANIMAL': ui('В группах повторяется одно животное.'),
            'INCOMPATIBLE_SUPPORT': ui('Для выбранных проектов нужна одна среда и одна рамка P10.'),
            'WAIT_CHECK': ui('Для разности требуется полный состав объявленных CHECK у каждого выбранного животного.'),
        }.get(state['state'])
        if reason:
            self.effect.setText(ui('{0}    ·    {1}', (pair), (reason)))
        else:
            a, b, delta = (number(state[k]) for k in ('density_A_mm3','density_B_mm3','difference_B_minus_A_mm3'))
            self.effect.setText(ui('{0}    ·    A = {1}   B = {2}   B − A = {3} объектов/мм³\nОписательная оценка по размеченным полям CHECK. Каждое животное имеет равный вес.', (pair), (a), (b), (delta)))

    def current_animal(self):
        animals = self.data['animals'] if self.data else []
        i = self.animals.currentRow()
        return animals[i] if 0<=i<len(animals) else None

    def current_field(self):
        animal = self.current_animal()
        fields = animal['fields'] if animal else []
        i = self.fields.currentRow()
        return animal, fields[i] if 0<=i<len(fields) else None

    def show_fields(self, *_):
        animal = self.current_animal()
        fields = animal['fields'] if animal else []
        self.fields.blockSignals(True)
        try:
            self.fields.setRowCount(len(fields))
            for i, field in enumerate(fields):
                n, v = field.get('N_P10'), field.get('V_P10_um3')
                state = field.get('detail') or STATUS.get(field['state'],field['state'])
                row = (field['scene_label'], acquired_z(field), number(n,0), number(v),
                       number(10**9*n/v if v else None), state)
                for j,value in enumerate(row):
                    self.fields.setItem(i,j,cell(value,numeric=2<=j<=4))
            self.fields.setCurrentCell(0,0)
        finally:
            self.fields.blockSignals(False)
        self.field_details()

    def field_details(self, *_):
        animal, field = self.current_field()
        if field is None:
            self.detail.clear()
            self.field_hint.clear()
        else:
            g, frame = field.get('geometry') or {}, field.get('frame') or {}
            self.field_hint.setText(ui('Стек {0} · ', (field['scene_label']))+(ui('сохранённые основания') if self.saved else ui('текущая редакция')))
            text = [
                ui('{0} · {1} · CHECK · {2}', (animal['title']), (field['scene_label']), (CHANNELS[self.data['target']])),
                ui('Приобретённые Z {0} · шаг W Z/Y/X, мкм {1}', (acquired_z(field)), (g.get('spacing_zyx_um', '—'))),
                ui('Нативный шаг Z/Y/X, мкм {0}', (field.get('native_spacing_zyx_um', '—'))),
                f'P10 {animal["p10_id"] or "—"}',
                ui('Рамка XYZ, мкм {0} → {1}', (frame.get('lower_xyz_um', '—')), (frame.get('upper_xyz_um', '—'))),
                f'SHA GT {field.get("GT_sha256") or "—"}',
                ui('SHA исходной съёмки {0}', (field.get('source_sha256') or '—')),
                f'SHA W/GT {field.get("data_sha256") or "—"}',
                ui('SHA свидетельства {0}', (field.get('authority_sha256') or '—')),
                ui('Учитываемые ID {0}', (field.get('IDs', '—'))),
            ]
            if inp := field.get('inputs'):
                text.extend((ui('Адрес сцены {0} · селекторы {1}', (field['scene_id']), (inp['selectors'] or '—')),
                             ui('Подготовка {0}', (inp['prepared_sha256'] or '—'))))
            if field.get('detail'):
                text.append(field['detail'])
            self.detail.setPlainText(join_text('\n', (text)))
        self.update_controls()

    def open_field(self, *_):
        if not self.inspect.isEnabled():
            return
        animal, field = self.current_field()
        target = self.data['target']

        def load(boundary, _):
            from .experiment_check_density import source_for_view
            from .learning_catalog_ui import source_view
            source, arrays = source_for_view(self.root,animal,field,target)
            boundary()
            return source, source_view(self.root,source,prepared=arrays)

        def show(value):
            from .learning_viewer import Viewer
            source, prepared = value
            view = keep_dialog(self.views,Viewer(self.root,[source],self,prepared=prepared))
            view.setWindowTitle(ui('COMPASS · W и GT CHECK · ')+field['scene_label'])
            fit_available(view,1120,805)
            view.show()
            self.status.setText(ui('Открыта закреплённая разметка · ')+field['scene_label'])

        self.work(load,show,ui('Проверка источника GT…'))

    def read_current(self):
        self.saved = {}
        self.refresh(force=True)

    def read_saved(self):
        path, _ = QFileDialog.getOpenFileName(self,ui('Открыть расчёт плотности по CHECK'),'','JSON (*.json)')
        if path:
            def load(*_):
                from .experiment_check_density import read_publications
                return read_publications(path)

            def accept(docs):
                self.saved = docs
                self.pages.setCurrentWidget(self.manual_page)
                with QSignalBlocker(self.measure_selector), QSignalBlocker(self.source):
                    self.measure_selector.setCurrentIndex(self.measure_selector.findData('DENSITY'))
                    self.source.setCurrentIndex(self.source.findData(Registry.MANUAL))
                chosen = self.channel.currentData()
                if chosen not in docs:
                    chosen = next(t for t in TARGETS if t in docs)
                self.channel.blockSignals(True)
                self.channel.setCurrentIndex(self.channel.findData(chosen))
                self.channel.blockSignals(False)
                self.show_saved()
            self.work(load,accept,ui('Проверка сохранённого расчёта…'))

    def show_saved(self):
        doc = self.saved.get(self.channel.currentData())
        if doc is None:
            self.clear_result()
            self.status.setText(ui('В сохранённом расчёте отсутствует выбранный канал.'))
            return
        self.data = doc
        self.draw_animals((doc['contrast']['A'],doc['contrast']['B']))
        self.status.setText(ui('Сохранённый расчёт по CHECK · ')+doc['id'][:12]+ui(' · зафиксированный состав'))

    def export(self):
        if self.data is None:
            return
        data, selection = self.data, self.selection
        frozen = bool(self.saved)
        context = self.catalog
        path, _ = QFileDialog.getSaveFileName(self,ui('Сохранить плотность по CHECK'),
                                              f'check-density-{self.channel.currentData()}.json','JSON (*.json)')
        if path:
            def save(*_):
                from .experiment_check_density import publication, save_publication
                if not frozen:
                    from .experiment_comparison_sources import current
                    from .analysis_contracts import require
                    require(current(self.root,context),'COMPARISON_SOURCES_STALE',
                            ui('Входы изменились. Обновите расчёт перед сохранением.'))
                doc = data if frozen else publication(data,selection)
                return save_publication(path,doc)
            self.work(save,lambda p:self.status.setText(ui('Сохранено · {0}', (p))),ui('Сохранение расчёта…'))

    def busy(self):
        return self.task is not None or any(
            callable(getattr(w,'busy',None)) and w.busy() for w in self.views)

    def stop_for_close(self):
        if not self.busy():
            return False
        self.close_pending = True
        if self.task:
            self.task.cancel.set()
        else:
            for child in self.views[:]:
                child.close()
            QTimer.singleShot(35,self.close)
        self.status.setText(ui('Закрытие после завершения текущей операции…'))
        return True

    def closeEvent(self, event):
        if self.stop_for_close():
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if not self.stop_for_close():
            super().reject()
