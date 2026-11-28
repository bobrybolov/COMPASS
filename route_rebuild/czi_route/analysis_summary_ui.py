"""One-animal field summary and its exact field drill-down."""
from __future__ import annotations

from .ui_text import ui, join_text

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QStandardPaths, Qt
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QVBoxLayout
from PySide6 import QtWidgets
from .qt_text import QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTabWidget, QWidget

from . import analysis_field_inputs as F, analysis_summary as A, analysis_summary_profiles as S
from .analysis_field_ui import PROFILES, REASONS, ZONE_NAMES, caption
from .route_layout import compact_combo, guard_form_wheels

FIELDS = dict(ALL_EXPECTED=ui('Все поля'), QC_SELECTED=ui('Утверждённые QC'), EXPLICIT_INCLUDE=ui('Явно включённые'),
              EXPLICIT_EXCLUDE=ui('Явно исключённые'), BROAD_STRICT=ui('Без очереди AF488 и P16 FAIL'))
COUNT = dict(N_anchor=ui('По якорю'), N_intersect=ui('По пересечению'), N_P10=ui('Полные объекты P10'))
DEPTH = {A.OBSERVED:ui('Наблюдаемая CORE'),A.SECTION:ui('Оценка на толщину')}
STATUS = dict(OBSERVED=ui('Измерено'), PARTIAL=ui('Частично'), EMPTY_SUPPORT=ui('Пустая опора'),
              UNAVAILABLE=ui('Недоступно'))
REASONS = dict(REASONS, SUMMARY_FIELD_UNAVAILABLE=ui('Отсутствует вклад поля.'),
               AF488_REVIEW_QUEUE=ui('Поле в очереди AF488.'), AF488_P16_FAIL='AF488 P16 FAIL.',
               FIELD_CHANNELS=ui('Отсутствует поканальная опись поля.'),
               SUMMARY_P16_ROSTER=ui('Опись дополнительной диагностики P16 не совпала.'))


def nfmt(value):
    return f'{value:,.6g}'.replace(',',' ') if value is not None else '—'


def coverage(cell):
    return f"{cell['fields']}/{cell['expected']}"


def profile_label(pair):
    a,b = pair['target_profile'],pair['donor_profile']
    return PROFILES[a] if a==b else ui('{0} → донор: {1}', (PROFILES[a]), (PROFILES[b]))


def _bar(layout,*widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget, int(isinstance(widget,(QtWidgets.QComboBox,QtWidgets.QLineEdit))))
    layout.addLayout(row)


class SummaryPane(QWidget):
    def __init__(self, owner, make_table):
        super().__init__(owner)
        self.owner,self.source,self.summary,self.result = owner,None,None,None
        self.scene_ids,self.matrix_keys = [],[]
        self.refresh_pending = False
        layout = QVBoxLayout(self)
        self.input_box = QGroupBox(ui('Входы расчёта'))
        self.input_box.setCheckable(True)
        self.input_box.setChecked(False)
        box = QVBoxLayout(self.input_box)
        self.input_form = QWidget()
        form = QFormLayout(self.input_form)
        box.addWidget(self.input_form)
        self.input_form.hide()
        self.input_box.toggled.connect(self.input_form.setVisible)
        self.mode, self.mixed_target, self.mixed_donor = (QComboBox() for _ in range(3))
        self.mode.setAccessibleName(ui('Группа анализа'))
        form.addRow(ui('Группа анализа'),self.mode)
        self.editors = []
        for name,title,folder in (
            ('assets',ui('Папка принятых контекстных масок'),True),
            ('plan',ui('Исходный план P10'),False),
            ('supplement',ui('Дополнение P16'),False),
        ):
            edit = QLineEdit()
            edit.setPlaceholderText(ui('По сохранённым путям') if folder else ui('Подключить при наличии'))
            edit.setAccessibleName(title)
            setattr(self,name,edit)
            button = QPushButton(ui('Выбрать…'))
            button.clicked.connect(lambda _,e=edit,f=folder: self.pick(e,f))
            row = QHBoxLayout()
            row.addWidget(edit,1)
            row.addWidget(button)
            form.addRow(title,row)
            self.editors.extend((edit,button))
        pair = QHBoxLayout()
        for box_ in (self.mixed_target,self.mixed_donor):
            for k in S.PROFILES:
                box_.addItem(PROFILES[k],k)
            pair.addWidget(box_,1)
        self.mixed_target.setAccessibleName(ui('Отдельный профиль цели'))
        self.mixed_donor.setAccessibleName(ui('Отдельный профиль донора'))
        form.addRow(ui('Дополнительная пара цели и донора'),pair)
        layout.addWidget(self.input_box)

        self.run = QPushButton(ui('Рассчитать сводку'))
        self.run.setObjectName('run-animal-summary')
        self.load = QPushButton(ui('Открыть сводку…'))
        self.load.setObjectName('open-animal-summary')
        self.save = QPushButton(ui('Сохранить сводку…'))
        self.save.setObjectName('save-animal-summary')
        self.graph = QPushButton(ui('Аналитические графики'))
        self.graph.setObjectName('open-animal-analytics')
        _bar(layout,self.run,self.load,self.save,self.graph)

        form = QFormLayout()
        layout.addLayout(form)
        self.cohort,self.profile,self.zone,self.depth,self.count = (QComboBox() for _ in range(5))
        for label,control in ((ui('Состав полей'),self.cohort),(ui('Профиль масок'),self.profile),(ui('Зона'),self.zone),
                              (ui('Глубина для детализации'),self.depth),(ui('Правило счёта'),self.count)):
            control.setAccessibleName(label)
        for code,title in ZONE_NAMES.items():
            self.zone.addItem(title,code)
        for code,title in DEPTH.items():
            self.depth.addItem(title,code)
        for code,title in COUNT.items():
            self.count.addItem(title,code)
        self.thickness = QDoubleSpinBox()
        self.thickness.setAccessibleName(ui('Толщина среза в микрометрах'))
        self.thickness.setRange(.01,10000)
        self.thickness.setValue(40)
        self.thickness.setDecimals(2)
        self.thickness.setSuffix(ui(' мкм'))
        self.tissue = QCheckBox(ui('Вся общая CORE — ткань'))
        self.tissue.setToolTip(ui('Явная модель для этого представления. Карта ткани остаётся отдельным источником.'))
        for title,widgets in ((ui('Поля и маски'),(self.cohort,self.profile)),(ui('Рамка и счёт'),(self.zone,self.count)),
                              (ui('Глубина и модель ткани'),(self.depth,self.thickness,self.tissue))):
            row = QHBoxLayout()
            for w in widgets:
                row.addWidget(w,1)
            form.addRow(title,row)
        self.status = QLabel(ui('Рассчитайте сводку из меток или откройте сохранённую.'))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.measure,self.measure_rows = make_table(
            (ui('Цель и опора'),'CORE · N',ui('V, мм³'),ui('N/мм³'),ui('Оценка · N'),ui('V, мм³'),ui('N/мм³'),ui('Охват')),self)
        self.measure.setObjectName('summary-five-supports')
        self.measure.setColumnWidth(0,150)
        self.measure.setToolTip(ui('Число и объём для выбранного правила счёта. Точные значения и единицы показаны во вкладах.'))
        for c in range(1,8):
            self.measure.setColumnWidth(c,118 if c in (2,5) else 96)
        split = QSplitter()
        split.setOrientation(Qt.Vertical)
        split.addWidget(self.measure)
        self.details = QTabWidget()
        split.addWidget(self.details)
        split.setSizes([190,280])
        split.setStretchFactor(1,1)
        layout.addWidget(split,1)

        self.matrix,self.matrix_rows = make_table((ui('Состав'),ui('Поля'),ui('Все ID'),ui('Без BAD'),
                                                     ui('Без BAD/усеч.'),ui('Строгие'),ui('Раздельно')),self)
        self.matrix.setObjectName('summary-profile-matrix')
        self.matrix.setColumnWidth(0,236)
        self.matrix.setColumnWidth(1,47)
        for col in range(2,6):
            self.matrix.setColumnWidth(col,147)
        self.details.addTab(self.matrix,ui('Поля × маски'))
        fields_tab = QWidget()
        fl = QVBoxLayout(fields_tab)
        self.fields,self.field_rows = make_table((ui('Поле'),'N',ui('V, мкм³'),'k',ui('Статус и причина')),fields_tab)
        self.fields.setObjectName('summary-field-contributions')
        self.fields.setColumnWidth(0,285)
        self.fields.setColumnWidth(4,250)
        fl.addWidget(self.fields,1)
        self.open_field = QPushButton(ui('Открыть поле и исходные ID'))
        self.open_field.setObjectName('drill-summary-field')
        fl.addWidget(self.open_field)
        self.details.addTab(fields_tab,ui('Вклады полей'))
        self.audit = QPlainTextEdit()
        self.audit.setReadOnly(True)
        self.audit.setAccessibleName(ui('Охват диагностики, геометрия и происхождение'))
        self.details.addTab(self.audit,ui('Диагностика и Z'))

        self.controls = (self.cohort,self.profile,self.zone,self.depth,self.count,self.thickness,self.tissue)
        for control in (self.mode,self.mixed_target,self.mixed_donor,*self.controls):
            if isinstance(control,QtWidgets.QComboBox):
                compact_combo(control,19)
                if control in self.controls:
                    control.currentIndexChanged.connect(self.refresh)
        self.thickness.valueChanged.connect(self.refresh)
        self.tissue.toggled.connect(self.refresh)
        self.run.clicked.connect(self.calculate)
        self.load.clicked.connect(self.open_saved)
        self.save.clicked.connect(self.save_summary)
        self.graph.clicked.connect(self.open_analytics)
        self.measure.selectionModel().currentRowChanged.connect(self.details_for_row)
        self.fields.selectionModel().currentRowChanged.connect(self.audit_field)
        self.matrix.doubleClicked.connect(self.choose_matrix)
        self.fields.doubleClicked.connect(self.drill)
        self.open_field.clicked.connect(self.drill)
        guard_form_wheels(self)
        self.buttons()

    def open_analytics(self):
        if self.summary:
            pane=self.owner.analytic_pane
            pane.bind(self.summary,self.choice(),self.source)
            self.owner.tabs.setCurrentWidget(pane)

    def pick(self, edit, folder):
        if folder:
            value = QFileDialog.getExistingDirectory(self,ui('Контекстные маски'),edit.text())
        else:
            value,_ = QFileDialog.getOpenFileName(self,edit.accessibleName(),edit.text(),ui('Файлы (*.json *.zip)'))
        if value:
            edit.setText(value)

    def set_source(self, source):
        if self.source is source:
            return
        self.source,self.summary,self.result = source,None,None
        self.refresh_pending = False
        self.scene_ids,self.matrix_keys = [],[]
        self.cohort.clear()
        self.profile.clear()
        self.mode.clear()
        for edit in (self.assets,self.plan,self.supplement):
            edit.clear()
        for model in (self.measure_rows,self.field_rows,self.matrix_rows):
            model.replace([])
        self.audit.clear()
        self.status.setText(ui('Рассчитайте сводку из меток или откройте сохранённую.'))
        if source:
            for group in source.groups:
                self.mode.addItem(group.rsplit('|',1)[-1],group)
        self.buttons()

    def buttons(self):
        idle = self.owner.task is None
        if idle and self.refresh_pending:
            self.refresh_pending = False
            if self.result:
                self.set_choice(self.result['choice'])
        for table in (self.measure,self.fields,self.matrix):
            table.setEnabled(not self.refresh_pending)
        for w in (self.mode,self.mixed_target,self.mixed_donor,*self.editors):
            w.setEnabled(idle and self.source is not None)
        for w in self.controls:
            w.setEnabled(idle and self.summary is not None)
        self.load.setEnabled(idle)
        self.run.setEnabled(idle and self.source is not None and self.mode.count()>0)
        self.save.setEnabled(idle and self.summary is not None)
        self.graph.setEnabled(idle and self.summary is not None)
        self.open_field.setEnabled(idle and self.source is not None and bool(self.scene_ids)
                                   and self.fields.currentIndex().isValid())

    def options(self):
        return {key:getattr(self,key).text().strip() or None for key in ('assets','plan','supplement')}

    def calculate(self):
        if self.source is None:
            return
        source,group,options = self.source,self.mode.currentData(),self.options()
        mixed = self.mixed_target.currentData(),self.mixed_donor.currentData()
        project_directory = self.owner.project_directory
        cache = QStandardPaths.writableLocation(QStandardPaths.CacheLocation)
        checkpoints = Path(cache)/'animal-field-summary' if cache else None
        def build(cancel):
            summary = A.build(source,group,**options,mixed=mixed,checkpoint=checkpoints,
                              project_directory=project_directory,progress=self.owner.progress.emit,cancel=cancel)
            choice = A.view(summary)
            return summary,choice,A.summarize(summary,choice,cancel=cancel)
        self.owner.work(build,self.accept,ui('Сверяю входы и готовлю измерения полей…'))

    def open_saved(self):
        file,_ = QFileDialog.getOpenFileName(self,ui('Открыть сохранённую сводку'),'',ui('Сводка (*.json)'))
        if file:
            source = self.source
            def load(cancel):
                summary,choice = A.read(file,source,cancel=cancel)
                return summary,choice,A.summarize(summary,choice,cancel=cancel)
            self.owner.work(load,self.accept,ui('Проверяю сохранённую сводку…'))

    def save_summary(self):
        if self.summary is None:
            return
        file,_ = QFileDialog.getSaveFileName(self,ui('Сохранить сводку'),'summary.json',ui('Сводка (*.json)'))
        if file:
            summary,choice = self.summary,self.choice()
            self.owner.work(lambda cancel:A.write(file,summary,choice,cancel=cancel),
                            lambda _:self.owner.status.setText(ui('Сводка сохранена.')),ui('Сохраняю сводку…'))

    def accept(self, result):
        self.summary,choice,calculated = result
        context = self.summary['input']
        with QSignalBlocker(self.cohort), QSignalBlocker(self.profile):
            self.cohort.clear()
            self.profile.clear()
            for code,roster in context['rosters'].items():
                self.cohort.addItem(ui('{0} · {1}', (FIELDS.get(code, code)), (len(roster['scene_ids']))),code)
            for code in self.ordered_profiles():
                self.profile.addItem(profile_label(context['profiles'][code]),code)
        self.set_choice(choice)
        self.input_box.setChecked(False)
        self.render(calculated,choice['support_index'])
        self.owner.status.setText(ui('Сводка открыта. Выберите опору, чтобы увидеть поля и основания.'))

    def set_choice(self, choice):
        with QSignalBlocker(self.cohort), QSignalBlocker(self.profile), QSignalBlocker(self.zone), \
             QSignalBlocker(self.depth), QSignalBlocker(self.thickness), QSignalBlocker(self.tissue), \
             QSignalBlocker(self.count):
            for key in ('cohort','profile','zone','depth'):
                widget = getattr(self,key)
                widget.setCurrentIndex(widget.findData(choice[key]))
            self.count.setCurrentIndex(self.count.findData(choice['count_rule']))
            self.thickness.setValue(choice['thickness_um'])
            self.tissue.setChecked(choice['tissue_model'] is not None)

    def choice(self):
        return A.view(self.summary,cohort=self.cohort.currentData(),profile=self.profile.currentData(),
                      zone=self.zone.currentData(),depth=self.depth.currentData(),
                      thickness=self.thickness.value(),tissue_assumption=self.tissue.isChecked(),
                      count_rule=self.count.currentData(),
                      support_index=max(0,self.measure.currentIndex().row()))

    def refresh(self,*_):
        if self.owner.task is not None or self.summary is None or not self.cohort.count() or not self.profile.count():
            return
        summary = self.summary
        choice = self.choice()
        self.refresh_pending = True
        self.owner.work(lambda cancel:A.summarize(summary,choice,cancel=cancel),
                        lambda result:self.render(result,choice['support_index']),
                        ui('Пересчитываю выбранный вид сохранённой сводки…'))

    def render(self, result, index):
        self.refresh_pending = False
        self.result = result
        choice = result['choice']
        name = self.summary['input']['project']['biological_unit_id'] or ui('Проект')
        model = ui(' · вся общая CORE принята за ткань') if choice['tissue_model'] else ''
        self.status.setText(ui('{0} · 1 животное · {1} полей · {2} · условная оценка на {3:g} мкм{4}', (name), (len(self.result['fields'])), (ZONE_NAMES[choice['zone']]), (choice['thickness_um']), (model)))
        count = choice['count_rule']
        values = []
        for row in self.result['rows']:
            ds = [row['depths'][d]['density'][count] for d in A.DEPTHS]
            cols = tuple(nfmt(value) for x in ds for value in (
                x['numerator'],x['denominator']/1e9 if x['denominator'] is not None else None,x['value']))
            values.append((caption(row),*cols,ui('{0} · {1}', (coverage(ds[0])), (coverage(ds[1])))))
        self.measure_rows.replace(values)
        self.measure.setCurrentIndex(self.measure_rows.index(index,0))

    def selected(self):
        i = self.measure.currentIndex().row()
        return self.result['rows'][i] if i>=0 and self.result else None

    def details_for_row(self,*_):
        row = self.selected()
        if row is None:
            return
        choice = self.result['choice']
        summary = self.summary
        nkey = choice['count_rule']
        volume = 'V_P10_um3' if nkey=='N_P10' else 'V_um3'
        self.scene_ids = [scene for scene,_ in sorted(self.result['fields'].items(),key=lambda x:(x[1]['caption'],x[0]))]
        index = self.measure.currentIndex().row()
        rows = []
        for scene in self.scene_ids:
            f = summary['fields'][scene]
            variant = f['variants'].get(choice['profile'])
            m = variant['rows'][index]['values'][choice['zone']] if variant else None
            factor = self.result['fields'][scene]['k']
            scale = 1. if choice['depth']==A.OBSERVED else A.estimate_factor(f,factor)
            number = nfmt(m[nkey]*scale) if m and m[nkey] is not None and scale is not None else '—'
            v = nfmt(m[volume]*scale) if m and m[volume] is not None and scale is not None else '—'
            why = (m['reason'] if m else f['reason']) or (variant['rows'][index]['guard_reason']
                  if variant and nkey=='N_P10' else None)
            text = REASONS.get(why,why) if why else STATUS.get(m['state'],m['state']) if m else ui('Недоступно')
            rows.append((f['caption'],number,v,nfmt(factor),text))
        self.field_rows.replace(rows)
        if rows:
            self.fields.setCurrentIndex(self.field_rows.index(0,0))
        self.update_matrix(index,nkey,volume,choice)
        self.audit_field()

    def ordered_profiles(self):
        known = [A.pair_id(p,p) for p in S.PROFILES]
        return [*known,*sorted(set(self.summary['input']['profiles'])-set(known))]

    def update_matrix(self,index,key,volume,choice):
        context = self.summary['input']
        available = self.ordered_profiles()
        rank = {code:i for i,code in enumerate(FIELDS)}
        self.matrix_keys = sorted(context['rosters'],key=lambda code:(rank.get(code,len(rank)),code))
        fields = self.summary['fields']
        scale = ({key:A.estimate_factor(field,A._factors(field,choice['thickness_um']))
                  for key,field in fields.items()} if choice['depth']==A.SECTION else {})
        rows = []
        for cohort in self.matrix_keys:
            scenes = context['rosters'][cohort]['scene_ids']
            scores = []
            for profile in available:
                entries = []
                for scene in scenes:
                    variant = fields[scene]['variants'].get(profile)
                    k = scale.get(scene,1.)
                    if variant and k is not None:
                        entries.append((k,variant['rows'][index]['values'][choice['zone']]))
                cell = A._density(entries,key,volume,len(scenes))
                scores.append(ui('{0} · {1}', (nfmt(cell['value'])), (coverage(cell))))
            rows.append((FIELDS.get(cohort,cohort),len(scenes),*scores,*(['—']*(5-len(scores)))))
        self.matrix_rows.replace(rows)

    def choose_matrix(self,index):
        if index.row()<0 or index.column()<2 or index.row()>=len(self.matrix_keys):
            return
        choices = self.ordered_profiles()
        if index.column()-2>=len(choices):
            return
        with QSignalBlocker(self.cohort), QSignalBlocker(self.profile):
            self.cohort.setCurrentIndex(self.cohort.findData(self.matrix_keys[index.row()]))
            self.profile.setCurrentIndex(self.profile.findData(choices[index.column()-2]))
        self.refresh()

    def audit_field(self,*_):
        row = self.selected()
        if not row:
            return
        index = self.fields.currentIndex().row()
        c = self.result['choice']
        nkey = c['count_rule']
        cell = row['depths'][c['depth']]['density'][nkey]
        metrics = row['depths'][c['depth']]
        text = [ui('{0} · {1} · {2}', (caption(row)), (ZONE_NAMES[c['zone']]), (DEPTH[c['depth']])),
                ui('Числитель {0} · знаменатель {1} мкм³ · {2} полей', (nfmt(cell['numerator'])), (nfmt(cell['denominator'])), (coverage(cell))),
                ui('Занято {0} мкм³ · свободно {1} мкм³ · доля масок {2}', (nfmt(metrics['cells']['Vm_um3']['value'])), (nfmt(metrics['free']['value'])), (nfmt(metrics['mask_fraction']['value']))),
                ui('ID измерения {0}', (row['id']))]
        if nkey=='N_P10' and c['zone']=='OUTER':
            text.append(ui('Правило P10 применимо только к внутренней области.'))
        axial = row['z_representation']
        if axial:
            text.append(ui('Представленность на Z: O {0} · E {1} · O/E {2} · Δ {3} п.п. · {4} якорей', (axial['O']), (nfmt(axial['E'])), (nfmt(axial['ratio'])), (nfmt(axial['delta_pp'])), (axial['N'])))
        elif row['donor'] is None and c['zone']=='WHOLE':
            text.append(ui('Представленность на Z требует подтверждённого отступа и координат.'))
        context = self.summary['input']
        tissue = context['original_registered_tissue_units']
        text.append(ui('Зарегистрированная ткань в исходном снимке: {0} поканальных опор.', (nfmt(tissue))))
        if 0<=index<len(self.scene_ids):
            scene = self.scene_ids[index]
            f = self.summary['fields'][scene]
            parent = f['parent'] or {}
            p = f['source_channels'].get(row['target'],{}).get('profile_diagnostics')
            text.extend(('',f['caption'],ui('ID поля {0}', (scene)),ui('A Ω {0} мкм² · Dэфф {1} мкм · k {2}', (nfmt(parent.get('A_um2'))), (nfmt(parent.get('effective_depth_um'))), (nfmt(A._factors(f, c['thickness_um']))))))
            if parent.get('shared_guard') is not None:
                text.append(ui('Общая рамка трёх каналов: {0} мкм³', (nfmt(parent['shared_guard']['V_um3']))))
            if self.source:
                decision = self.source.scenes.get(scene,{})
                if decision:
                    text.append(ui('Решение владельца: {0} · {1} · {2}', (decision.get('decision', '—')), (decision.get('decision_origin', '—')), (decision.get('author') or '—')))
            if p:
                text.append(ui('Исходный P16: {0}/{1} известных · в расчёте {2}/{3} · {4}', (p['native']['K']), (p['native']['T']), (p['effective']['K']), (p['effective']['T']), (p['anchored']['state'])))
                label = {'GEOMETRY_FRAGMENTED':ui('Геометрия'),'LOW_AXIAL_SUPPORT':'Z',
                         'LOW_CONTRAST':ui('Контраст'),'LOW_MARGIN':ui('Логиты'),'CENSORED':ui('Усечение'),'P16_BAD':'P16'}
                text.append(ui('Охват: ')+join_text(', ', (f"{label[k]} {v}/{p['total']}" for k,v in p['known'].items())))
            variant = f['variants'].get(c['profile'])
            if variant:
                fr = variant['rows'][self.measure.currentIndex().row()]
                text.append(ui('ID вклада {0}', (fr['id'])))
                if fr['donor_excluded_anchors']:
                    labels = join_text(', ', (f'#{a} → #{b}' for a,b in fr['donor_excluded_anchors'].items()))
                    text.append(ui('Якоря, потерянные при фильтрации донора (цель → донор): {0}', (labels)))
                for layer in fr['layers']:
                    text.append(ui('Z [{0}, {1}) мкм · {2} мкм³ · якорей {3}', (nfmt(layer['lower_um'])), (nfmt(layer['upper_um'])), (nfmt(layer['V_um3'])), (nfmt(layer['N_anchor']))))
                binding = f['source_channels'].get(row['target'],{})
                excluded = binding.get('exclusions',{}).get(context['profiles'][c['profile']]['target_profile'],())
                reasons = Counter(why for i in excluded for why in binding.get('strict_exclusions',{}).get(str(i),()))
                if reasons:
                    text.append(ui('Исключения цели: ')+join_text(', ', (f'{k} {v}' for k,v in sorted(reasons.items()))))
        if context.get('guard_profile'):
            profile = context['guard_profile']
            ready = profile['support'].get(row['target'],{})
            text.append(ui('Эталон P10 {0} · полных TRAIN-объектов {1} из {2} полей.', (profile['id']), (ready.get('objects', '—')), (ready.get('scenes', '—'))))
        if context['p16_revision']:
            text.append(ui('Отдельная редакция P16 {0}', (context['p16_revision']['revision'])))
        self.audit.setPlainText(join_text('\n', (text)))
        self.buttons()

    def drill(self,*_,object_id=None):
        i = self.fields.currentIndex().row()
        if self.source is None or not 0<=i<len(self.scene_ids):
            return
        scene = self.scene_ids[i]
        index = self.measure.currentIndex().row()
        summary,source = self.summary,self.source
        context = summary['input']
        choice = self.result['choice']
        variant = self.summary['fields'][scene]['variants'].get(choice['profile'])
        if not variant:
            self.owner.status.setText(ui('В этой сводке нет рассчитанной геометрии выбранного поля.'))
            return
        options = self.options()
        profiles = context['profiles'][choice['profile']]
        def load(cancel):
            extras={}
            if context.get('p10_parent_summary_id'):
                extras=dict(frozen_field=summary['fields'][scene],frozen_cohort=context['rosters']['ALL_EXPECTED'],
                            frozen_supplement=context['p16_revision'])
                options['supplement']=None
            field = F.open_field(source,scene,context['group'],**options,**profiles,**extras,details=True,cancel=cancel,
                frozen_reference=context.get('guard_profile'),expected_reference=context['p10_reference'])
            source_row = A.verify_field(summary,scene,choice['profile'],index,field.result)
            return field,source_row
        def opened(loaded):
            field,source_row = loaded
            pane = self.owner.field_pane
            key = choice['cohort']
            pane.from_summary(field,choice['zone'],index,options,profiles,
                              cohort=key,roster=context['rosters'][key],caption=FIELDS.get(key,key),
                              rule=choice['count_rule'],source_row=source_row)
            self.owner.tabs.setCurrentWidget(pane)
            if object_id is not None:
                select_object(pane,object_id)
        self.owner.work(load,opened,ui('Сверяю вклад поля с закреплённой строкой сводки…'))


def select_object(pane,object_id):
    # The measurement ledger is authoritative for the ID in a zone.
    pane.ids_kind.setCurrentIndex(pane.ids_kind.findData('intersect_ids'))
    index=next((i for i,row in enumerate(pane.id_model.items) if row[0]==object_id),None)
    if index is None:
        pane.owner.status.setText(ui('Исходный ID не входит в выбранную геометрическую опору.'))
        return
    pane.ids.setCurrentIndex(pane.id_model.index(index,0))
    pane.open_view()
