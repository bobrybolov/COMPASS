"""Experiment → Fluorescence → Comparability."""

from .ui_text import ui, join_text, diagnostic
from .ui_numbers import parse_decimal_assignments
from collections import Counter
import json
import math
from pathlib import Path
from threading import Event

from PySide6.QtCore import QTimer,Qt,Signal
from PySide6.QtWidgets import QHBoxLayout, QSplitter, QVBoxLayout
from .qt_text import QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPlainTextEdit, QTabWidget, QWidget

from . import experiment_fluorometry_protocol as P, experiment_fluorometry_registry as C
from . import experiment_fluorometry_raw as Raw, experiment_raw_inventory as I
from . import experiment_fluorometry_math as M
from .adaptive_ui import Task
from .analysis_contracts import TARGETS, read, require
from .core import atomic_json,check_cancel
from .experiment_fluorometry_view import COLORS,NativeView,Plot
from .experiment_raw_ui import NAMES,button,populate,table,text

OPTIONS = (
    (ui('Исходный RAW по режимам'),'RAW_MEAN','NATIVE_DESCRIPTIVE',P.CORE),
    (ui('Амплитуда CORE · прямая шкала'),'RAW_MEAN','DIRECT',P.CORE),
    (ui('Амплитуда CORE · перенос в общий режим'),'RAW_MEAN','AFFINE',P.CORE),
    (ui('Амплитуда анатомической ROI · прямая шкала'),'RAW_MEAN','DIRECT',P.ROI),
    (ui('Амплитуда анатомической ROI · перенос'),'RAW_MEAN','AFFINE',P.ROI),
    (ui('NET анатомической ROI · прямая шкала'),'NET_MEAN','DIRECT',P.ROI),
    (ui('NET анатомической ROI · перенос'),'NET_MEAN','AFFINE',P.ROI),
    (ui('Отношение целевой и опорной зон NET'),'ZONE_RATIO','WITHIN_FIELD',P.ROI),
    (ui('Амплитуда в масках CORE · прямая шкала'),'MASK_RAW_MEAN','DIRECT',P.MASK),
    (ui('Амплитуда в масках CORE · перенос'),'MASK_RAW_MEAN','AFFINE',P.MASK),
    (ui('Технический C по принятым маскам'),'OBJECT_CONTRAST','TECHNICAL',P.MASK),
    (ui('Технический C по независимым LoG'),'LOG_CONTRAST','TECHNICAL',P.CORE),
)
REASONS = {
    'FLUORO_ACQUISITION_EVIDENCE_REQUIRED':ui('Неполные настройки детектора'),
    'FLUORO_COMMON_SCALE_REQUIRED':ui('Ожидается профиль общей шкалы'),
    'FLUORO_NATIVE_BY_MODE_ONLY':ui('Нативный RAW по режимам'),
    'FLUORO_COMMON_MEASUREMENT_UNAVAILABLE':ui('Общая шкала недоступна'),
    'FLUORO_WAIT_ANATOMICAL_REGISTRATION':ui('Ожидается анатомическая привязка'),
    'FLUORO_SATURATION_UNKNOWN':ui('Насыщение не измерено'),
    'FLUORO_NATIVE_INTEGRAL_UNAVAILABLE':ui('Нет интеграла на выбранной опоре'),
    'FLUORO_REFERENCE_BELOW_FLOOR':ui('Сигнал опорной зоны ниже предела'),
    'BATCH_CONFOUNDED':ui('Группа совпадает с партией окраски'),
    'FLUORO_TECHNICAL_ONLY':ui('Техническая диагностика'),
    'FLUORO_DEPTH_MISMATCH':ui('Другая приобретённая глубина'),
    'FLUORO_OUTSIDE_LINEAR_RANGE':ui('Сигнал вне проверенного диапазона'),
    'FLUORO_SATURATED':ui('Превышен предел насыщения'),
    'FLUORO_INSUFFICIENT_COVERAGE':ui('Недостаточный измеренный объём'),
    'FLUORO_MASK_INPUT_REQUIRED':ui('Нужны принятые метки и опора из точного снимка Analysis'),
    'FLUORO_MASK_GRID':ui('Не подтверждена физическая привязка маски'),
    'FLUORO_MASK_SUPPORT':ui('Маска и объём расходятся с принятой опорой'),
    'FLUORO_NATIVE_CZI_MISSING':ui('Не найден CZI с нужной контрольной суммой'),
    'FIELD_LABELS_MISSING':ui('Нужен файл принятых меток'),
    'FIELD_OBSERVED_MISSING':ui('Нужна карта наблюдения'),
    'FLUORO_REGION_NOT_RETURNED':ui('Измерение области ещё не получено'),
}
ZONES = {'TARGET':ui('Цель'),'REFERENCE':ui('Опора'),'BG_TARGET':ui('Фон цели'),'BG_REFERENCE':ui('Фон опоры')}
KINDS = {P.ANATOMY:ui('Карта зон'),P.REGISTRATION:ui('Привязка карты'),P.DIRECT:ui('Прямая шкала'),
         P.RELATIVE:ui('Две зоны'),P.BRIDGE_PLAN:ui('План повтора'),P.BRIDGE:ui('Перенос'),P.REPORT:ui('Сводка')}


def reason(value):
    return REASONS.get(value,value or ui('Измерено'))


def shown(value):
    return json.dumps(value,ensure_ascii=False,indent=2)


def short(value):
    return value[:12] if value else '—'


def percent(value):
    return '—' if value is None else f'{100*value:.1f} %'


def spell_signal(record):
    raw=ui('J {0} ADU·мкм³ · V {1} / {2} мкм³', (text(record['J'])), (text(record['V_raw'])), (text(record['V_expected'])))
    net=(ui('J NET {0} ADU·мкм³ · V NET {1} мкм³', (text(record['J_net'])), (text(record['V_net'])))
         if record["J_net"] is not None else ui('Фон для NET недоступен'))
    return ui('{0} · {1}', (raw), (net))


def field_details(value):
    mode=value.get('acquisition') or {}
    information=[
        ui('{0} · {1}', (value['filename'] or value['scene_id']), (reason(value['reason']))),
        ui('Исходный интеграл и объём'),spell_signal(value['signal']) if value['signal'] else ui('Интеграл не получен'),
    ]
    if value['calibrated']:
        information+=[ui('Общая шкала'),spell_signal(value['calibrated']),
                      ui('Доказательство {0} · корень {1}', (short(value['scale_profile'])), (short(value['scale_root'])))]
    if value['zones']:
        information+=[ui('Области и фон')]
        for key,r in value['zones'].items():
            mean=r['J']/r['V_raw'] if r['V_raw'] else None
            information.append(ui('{0} · {1} ADU · {2}', (ZONES[key]), (text(mean)), (spell_signal(r))))
        if value.get('reference_floor_adu') is not None:
            information.append(ui('Чистый сигнал опоры {0} ADU · предел {1} ADU', (text(value['reference_signal_adu'])), (text(value['reference_floor_adu']))))
    objects=value.get('objects',[])
    if objects:
        c=[r['value'] for r in objects if r['value'] is not None]
        information+=[ui('Технические измерения объектов'),ui('{0} / {1} чисел', (len(c)), (len(objects))),
                      ui('Медиана поля {0}', (text(value['value'])))]
    if value['signal']:
        r=value['signal']
        information += [ui('Диапазон {0} ADU · насыщение {1}', (text(r['range_adu'])), (percent(r['saturation'])))]
        receipt=r.get('source',{}).get('region_return_id')
        if receipt:
            information.append(ui('Проверенный возврат ')+receipt)
    information+=['',ui('Съёмка и источник'),
        ui('{0} · {1}', (mode.get('instrument') or 'Прибор неизвестен'), (mode.get('detector') or 'Детектор неизвестен')),
        ui('Усиление {0} · смещение {1} · оптическое сечение {2} мкм', (text(mode.get('gain'))), (text(mode.get('offset'))), (text(mode.get('optical_section')))),
        ui('Сеанс {0} · партия окраски {1}', (text(value['session'])), (text(value['stain_batch']))),
        ui('Режим {0} · глубина {1} мкм', (value['mode']), (text(value['depth_um']))),
        ui('SHA-256 исходного RAW ')+text(value["source_sha256"])]
    if value['match_notes']:
        information.append(ui('В паспорте требуются ')+join_text(', ', (value['match_notes'])))
    for zone,why in value.get('zone_reasons',{}).items():
        information.append(ui('{0} · {1}', (ZONES.get(zone, zone)), (reason(why))))
    return join_text('\n', (information))


class QuestionForm(QDialog):
    def __init__(self,inventory,target,refs,parent):
        super().__init__(parent)
        self.inventory,self.target=inventory,target
        self.setWindowTitle(ui('Закрепить вопрос измерения'))
        self.resize(620,525)
        lay=QFormLayout(self)
        self.environment=QComboBox()
        self.environment.setObjectName('fluoroEnvironment')
        self.environment.addItems(sorted({m['environment'] for m in inventory['members'].values()}))
        lay.addRow(ui('Среда'),self.environment)
        self.people=QListWidget()
        self.people.setObjectName('fluoroMembers')
        self.people.setMaximumHeight(80)
        lay.addRow(ui('Животные'),self.people)
        self.endpoint=QComboBox()
        self.endpoint.setObjectName('fluoroEndpoint')
        self.endpoint.addItems([o[0] for o in OPTIONS])
        lay.addRow(ui('Показатель'),self.endpoint)
        self.anatomy=QComboBox()
        self.anatomy.setObjectName('fluoroAnatomy')
        self.anatomy_models=[r for r in refs.values() if r['schema']==P.ANATOMY]
        lay.addRow(ui('Анатомический профиль'),self.anatomy)
        self.depth=QDoubleSpinBox()
        self.depth.setObjectName('fluoroDepth')
        self.depth.setDecimals(4)
        self.depth.setRange(.001,10000)
        found=Counter(I._depth(r) for r in inventory['rows'] if r['target']==target and I._depth(r))
        self.depth.setValue(found.most_common(1)[0][0] if found else 1.)
        lay.addRow(ui('Приобретённая глубина, мкм'),self.depth)
        self.low=QDoubleSpinBox()
        self.high=QDoubleSpinBox()
        self.low.setAccessibleName(ui('Нижняя граница линейного диапазона, ADU'))
        self.high.setAccessibleName(ui('Верхняя граница линейного диапазона, ADU'))
        for widget,value in ((self.low,0.),(self.high,65535.)):
            widget.setRange(0,65535)
            widget.setValue(value)
        row=QHBoxLayout()
        row.addWidget(self.low)
        row.addWidget(self.high)
        lay.addRow(ui('Линейный диапазон, ADU'),row)
        self.coverage=QDoubleSpinBox()
        self.coverage.setObjectName('fluoroMinCoverage')
        self.coverage.setAccessibleName(ui('Минимальный охват'))
        self.coverage.setRange(.01,1.)
        self.coverage.setValue(1.)
        self.saturation=QDoubleSpinBox()
        self.saturation.setAccessibleName(ui('Максимальная доля насыщения'))
        self.saturation.setRange(0.,1.)
        self.saturation.setDecimals(5)
        row=QHBoxLayout()
        row.addWidget(self.coverage)
        row.addWidget(self.saturation)
        lay.addRow(ui('Минимум охвата / максимум насыщения'),row)
        self.weight=QComboBox()
        self.weight.addItem(ui('По пригодному объёму'),'VOLUME')
        self.weight.addItem(ui('Равные веса полей'),'EQUAL')
        lay.addRow(ui('Вес поля'),self.weight)
        self.strata=QLineEdit()
        example=ui('Через точку с запятой. Пример A=0,5; B=0,5')
        self.strata.setPlaceholderText(example)
        self.strata.setToolTip(example)
        lay.addRow(ui('Фиксированные веса страт'),self.strata)
        self.factor=QComboBox()
        self.factor.addItem(ui('Показать животных'),None)
        for key in dict.fromkeys(inventory['group_factors']+inventory['time_factors']):
            self.factor.addItem(key,key)
        self.reference,self.compared=QComboBox(),QComboBox()
        row=QHBoxLayout()
        for w in (self.factor,self.reference,self.compared):
            row.addWidget(w)
        lay.addRow(ui('Сравнить уровни'),row)
        self.recompute=QCheckBox(ui('Дозамерить недостающий сигнал CORE или масок из CZI'))
        self.recompute.setObjectName('fluoroRecompute')
        lay.addRow(self.recompute)
        self.status=QLabel()
        self.status.setWordWrap(True)
        self.strata.textEdited.connect(self.status.clear)
        lay.addRow(self.status)
        row=QHBoxLayout()
        button(ui('Рассчитать'),self,row,lambda:self.prepare(),'fluoroRunConfirm')
        self.region_button=button(ui('Подготовить дозамер…'),self,row,lambda:self.prepare(2),'fluoroRegionPlanConfirm')
        button(ui('Закрыть'),self,row,self.reject)
        lay.addRow(row)
        self.environment.currentIndexChanged.connect(self.members)
        self.endpoint.currentIndexChanged.connect(self.actions)
        self.factor.currentIndexChanged.connect(self.levels)
        self.members()
        self.actions()

    def members(self):
        self.people.clear()
        env=self.environment.currentText()
        for pid,v in self.inventory['members'].items():
            if v['environment']==env and not v['archived']:
                item=QListWidgetItem(v['label'])
                item.setData(Qt.UserRole,pid)
                item.setCheckState(Qt.Checked)
                self.people.addItem(item)
        self.anatomy.clear()
        self.anatomy.addItem(ui('Выберите карту'),None)
        for a in self.anatomy_models:
            if a['environment']==env:
                self.anatomy.addItem(short(a['id']),a['id'])
        self.levels()

    def levels(self):
        factor=self.factor.currentData()
        values=sorted({r['values'].get(factor) for r in self.inventory['members'].values()
                       if r['environment']==self.environment.currentText() and r['values'].get(factor)})
        for i,widget in enumerate((self.reference,self.compared)):
            widget.clear()
            widget.addItems(values)
            if len(values)>i:
                widget.setCurrentIndex(i)

    def actions(self):
        _,kind,scale,domain=OPTIONS[self.endpoint.currentIndex()]
        self.anatomy.setEnabled(domain==P.ROI)
        self.weight.setEnabled(kind=='ZONE_RATIO')
        self.strata.setEnabled(domain==P.ROI)
        self.region_button.setEnabled(domain==P.ROI or kind=='MASK_RAW_MEAN')
        self.recompute.setEnabled(domain==P.CORE or kind=='MASK_RAW_MEAN')
        for w in (self.depth,self.low,self.high):
            w.setEnabled(scale!='NATIVE_DESCRIPTIVE')

    def prepare(self,action=QDialog.Accepted):
        try:
            _,kind,scale,domain=OPTIONS[self.endpoint.currentIndex()]
            background=P.BACKGROUND if kind in ('ZONE_RATIO','NET_MEAN') else None
            group=self.factor.currentData()
            levels=[self.reference.currentText(),self.compared.currentText()]
            projects=[item.data(Qt.UserRole) for i in range(self.people.count())
                      if (item:=self.people.item(i)).checkState()==Qt.Checked]
            weights={}
            if domain==P.ROI:
                try:
                    weights=parse_decimal_assignments(self.strata.text())
                except ValueError:
                    self.status.setText(ui('Укажите каждой страте один числовой вес. Разделяйте пары точкой с запятой.'))
                    return
            log={}
            if kind=='LOG_CONTRAST':
                from .compact_nomination import policy
                from .experiment_fluorometry_sources import LOG_RECIPE
                log=dict(log_profile=policy(self.target)['id'],log_recipe=LOG_RECIPE)
            self.value=P.question(self.inventory,self.target,self.environment.currentText(),projects=projects,
                       estimand=kind,scale=scale,domain=domain,background=background,
                       anatomy_id=self.anatomy.currentData() if domain==P.ROI else None,
                       eligible_depth_um=self.depth.value() if scale!='NATIVE_DESCRIPTIVE' else None,
                       minimum_coverage=self.coverage.value(),maximum_saturation_fraction=self.saturation.value(),
                       range_adu=[self.low.value(),self.high.value()] if scale!='NATIVE_DESCRIPTIVE' else None,
                       field_weight=self.weight.currentData() if kind=='ZONE_RATIO' else 'VOLUME',
                       strata_weights=weights,contrast=dict(factor=group,levels=levels) if group else None,**log)
            self.done(action)
        except Exception as error:
            self.status.setText(diagnostic(error))


class ComparabilityDialog(QDialog):
    progress=Signal(int,int,str)
    changed=Signal()

    def __init__(self,root,inventory,parent=None):
        super().__init__(parent)
        self.root,self.inventory=Path(root),inventory
        self.rows={r['id']:r for r in inventory['rows']}
        self.folders=[]
        self.archives=[]
        self.mask_assets=[]
        self.refs={}
        self.state=None
        self.revision=None
        self.task=None
        self.cancel=None
        self.report=None
        self.transfer=None
        self.field_rows=[]
        self.setWindowTitle(ui('COMPASS · Флуоресценция · Сопоставимость'))
        self.resize(1250,840)
        lay=QVBoxLayout(self)
        line=QHBoxLayout()
        lay.addLayout(line)
        self.inputs=QLabel()
        line.addWidget(self.inputs,1)
        self.archives_button=button(ui('Снимки Analysis…'),self,line,self.add_archives,'fluoroArchives')
        self.raw_button=button(ui('Папка CZI…'),self,line,self.add_raw,'fluoroRawDir')
        self.masks_button=button(ui('Папка масок…'),self,line,self.add_masks,'fluoroMaskDir')
        self.import_button=button(ui('Закрепить профиль…'),self,line,self.import_review,'fluoroImport')
        line=QHBoxLayout()
        lay.addLayout(line)
        self.channels=QTabWidget()
        self.channels.setObjectName('fluoroChannels')
        self.channels.setMaximumHeight(33)
        for target in TARGETS:
            self.channels.addTab(QWidget(),NAMES[target])
        line.addWidget(self.channels,1)
        self.run_button=button(ui('Новый расчёт…'),self,line,self.measure,'fluoroMeasure')
        self.region_receive=button(ui('Принять дозамер…'),self,line,self.receive_regions,'fluoroRegionsReceive')
        self.transfer_button=button(ui('Проверить перенос…'),self,line,self.fit,'fluoroFit')
        self.open_button=button(ui('Открыть отчёт…'),self,line,self.open_report,'fluoroOpen')
        self.export_button=button(ui('Экспорт…'),self,line,self.export,'fluoroExport')
        self.version=QComboBox()
        self.version.setObjectName('fluoroVersion')
        lay.addWidget(self.version)
        self.pages=QTabWidget()
        self.pages.setObjectName('fluoroPages')
        lay.addWidget(self.pages,1)
        self._animals()
        self._fields()
        self._pairs()
        self.note=QLabel()
        self.note.setWordWrap(True)
        self.note.setObjectName('fluoroNote')
        line=QHBoxLayout()
        lay.addLayout(line)
        line.addWidget(self.note,1)
        self.stop=button(ui('Остановить'),self,line,self.stop_task,'fluoroStop')
        self.bar=QProgressBar()
        self.bar.hide()
        lay.addWidget(self.bar)
        self.progress.connect(self.show_progress)
        self.channels.currentChanged.connect(self.select_channel)
        self.version.activated.connect(self.load_version)
        self.update_inputs()
        self.render_transfer()
        self.work(lambda _:C.context(self.root),self.apply_context,ui('Читаю закреплённые редакции'))

    def _page(self,title):
        page=QWidget()
        self.pages.addTab(page,title)
        return QVBoxLayout(page)

    def _animals(self):
        lay=self._page(ui('Животные'))
        self.animal_table=table([ui('Животное'),ui('Полей RAW / все'),ui('Допущено полей'),ui('Значение'),ui('Шкала или основание')],0)
        self.animal_table.setObjectName('fluoroAnimals')
        lay.addWidget(self.animal_table)
        self.animal_plot=Plot()
        lay.addWidget(self.animal_plot)
        self.native_table=table([ui('Животное'),ui('Режим'),ui('Z, мкм'),ui('RAW J, ADU·мкм³'),ui('V RAW, мкм³'),
                                 ui('Среднее ADU'),ui('Подтверждение режима')],0)
        self.native_table.setObjectName('fluoroNative')
        lay.addWidget(self.native_table,1)
        self.animal_detail=QLabel()
        self.animal_detail.setWordWrap(True)
        self.animal_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.animal_detail)
        self.animal_table.itemSelectionChanged.connect(self.show_strata)
        self.strata_detail=QPlainTextEdit()
        self.strata_detail.setObjectName('fluoroAnimalStrata')
        self.strata_detail.setReadOnly(True)
        self.strata_detail.setMaximumHeight(120)
        lay.addWidget(self.strata_detail)
        self.strata_detail.hide()

    def _fields(self):
        lay=self._page(ui('Поля и зоны'))
        row=QHBoxLayout()
        lay.addLayout(row)
        self.query=QLineEdit()
        self.query.setPlaceholderText(ui('Животное, поле, режим или причина'))
        self.query.textChanged.connect(self.reset_fields)
        row.addWidget(self.query,1)
        button(ui('Предыдущие'),self,row,lambda:self.fill_fields(self.page-1))
        self.field_page=QLabel()
        row.addWidget(self.field_page)
        button(ui('Следующие'),self,row,lambda:self.fill_fields(self.page+1))
        split=QSplitter(Qt.Vertical)
        lay.addWidget(split,1)
        self.fields=table([ui('Поле'),ui('Режим'),ui('V RAW, мкм³'),ui('Охват'),'RAW J',ui('J в общей шкале'),ui('Значение'),ui('Основание')],0)
        self.fields.setObjectName('fluoroFields')
        self.fields.itemSelectionChanged.connect(self.pick_field)
        split.addWidget(self.fields)
        widget=QWidget()
        row=QHBoxLayout(widget)
        self.field_detail=QPlainTextEdit()
        self.field_detail.setReadOnly(True)
        self.field_detail.setObjectName('fluoroFieldDetail')
        row.addWidget(self.field_detail,1)
        pane=QVBoxLayout()
        row.addLayout(pane,1)
        self.zone_z=QComboBox()
        self.zone_z.setObjectName('fluoroZoneZ')
        self.zone_z.activated.connect(self.preview_zone)
        pane.addWidget(self.zone_z)
        self.zones_view=NativeView()
        pane.addWidget(self.zones_view,1)
        split.addWidget(widget)
        split.setSizes([270,350])
        self.page=0

    def _pairs(self):
        lay=self._page(ui('FIT и CHECK повторов'))
        row=QHBoxLayout()
        lay.addLayout(row)
        self.pairs=QComboBox()
        self.pairs.setObjectName('fluoroPairs')
        self.pairs.currentIndexChanged.connect(self.pick_pair)
        self.scatter_mode=QComboBox()
        self.scatter_mode.addItem(ui('Остатки'),True)
        self.scatter_mode.addItem(ui('Пары ADU'),False)
        self.scatter_mode.currentIndexChanged.connect(self.draw_plot)
        row.addWidget(self.scatter_mode)
        self.explore=button(ui('Показать пары ADU'),self,row,self.explore_pair,'fluoroExplore')
        row.addWidget(self.pairs,2)
        self.pair_z=QComboBox()
        self.pair_z.setObjectName('fluoroPairZ')
        self.pair_z.activated.connect(self.preview_pair)
        row.addWidget(self.pair_z,1)
        self.pair_view=NativeView()
        lay.addWidget(self.pair_view,2)
        self.residuals=Plot()
        lay.addWidget(self.residuals,1)
        self.pair_detail=QPlainTextEdit()
        self.pair_detail.setReadOnly(True)
        self.pair_detail.setObjectName('fluoroPairDetail')
        self.pair_detail.setMaximumHeight(118)
        lay.addWidget(self.pair_detail)

    def target(self):
        return TARGETS[max(0,self.channels.currentIndex())]

    def show_progress(self,done,total,message):
        self.bar.setRange(0,total)
        self.bar.setValue(done)
        self.note.setText(message)

    def work(self,fn,ready,message):
        if self.task:
            return
        self.cancel=Event()
        cancel=self.cancel
        self.note.setText(message)
        self.bar.setRange(0,0)
        self.bar.show()
        task=Task(lambda:fn(cancel),self)
        self.task=task
        self.actions()

        def applied(result):
            try:
                ready(result)
            except Exception as error:
                self.note.setText(diagnostic(error))

        def done():
            self.task=None
            self.cancel=None
            self.bar.hide()
            self.actions()
        task.done.connect(applied)
        task.failed.connect(lambda error:self.note.setText(diagnostic(error)))
        task.finished.connect(done)
        task.finished.connect(task.deleteLater)
        task.start()

    def actions(self):
        idle=self.task is None
        for widget in (self.channels,self.version,self.open_button,self.pages,self.raw_button,self.archives_button,self.masks_button):
            widget.setEnabled(idle)
        saved=bool(self.state and self.inventory['id'] in self.state.get(I.SLOT,{}))
        writable=not (self.root/'PORTABLE.json').exists()
        self.run_button.setEnabled(idle and saved and writable)
        self.region_receive.setEnabled(idle and saved and writable)
        self.import_button.setEnabled(idle and writable and self.revision is not None)
        self.export_button.setEnabled(idle and bool(self.report or self.transfer))
        self.transfer_button.setEnabled(idle and writable and any(r['schema']==P.BRIDGE_PLAN and r['target']==self.target()
                                                    for r in self.refs.values()))
        self.stop.setVisible(not idle)

    def stop_task(self):
        if self.cancel:
            self.cancel.set()

    def reject(self):
        if self.task:
            self.stop_task()
            return
        super().reject()

    def update_inputs(self):
        self.inputs.setText(ui('RAW {0} · Analysis {1} · CZI {2} · маски {3}', (short(self.inventory['id'])), (len(self.archives)), (len(self.folders)), (len(self.mask_assets))))

    def add_archives(self):
        files,_=QFileDialog.getOpenFileNames(self,ui('Выберите snapshot.json одного или нескольких животных'),
                                            '', ui('Снимок Analysis (snapshot.json)'))
        self.archives=list(dict.fromkeys([*self.archives,*files]))
        self.update_inputs()

    def add_raw(self):
        directory=QFileDialog.getExistingDirectory(self,ui('Папка с исходными CZI'))
        if directory and directory not in self.folders:
            self.folders.append(directory)
            self.update_inputs()

    def add_masks(self):
        directory=QFileDialog.getExistingDirectory(self,ui('Папка файлов масок и опоры из снимка Analysis'))
        if directory and directory not in self.mask_assets:
            self.mask_assets.append(directory)
            self.update_inputs()

    def apply_context(self,bundle):
        self.state,self.revision=bundle
        self.refs=self.state.get(C.SLOT,{})
        self.versions()
        self.note.setText(ui('Выберите сохранённую сводку или закрепите вопрос измерения.') if
            self.inventory['id'] in self.state.get(I.SLOT,{}) else ui('Сначала закрепите редакцию паспортов RAW.'))
        self.actions()

    def versions(self,selected=None):
        self.version.clear()
        self.version.addItem(ui('Закреплённые сводки и проверки повторов'),None)
        for ref in sorted(self.refs.values(),key=lambda r:r['order'],reverse=True):
            if ref['target']==self.target() and ref['schema'] in (P.REPORT,P.BRIDGE):
                self.version.addItem(ui('{0} {1} · {2} · {3}', (KINDS[ref['schema']]), (ref['order']), (ref['environment']), (short(ref['id']))),ref['id'])
        if selected:
            self.version.setCurrentIndex(self.version.findData(selected))

    def select_channel(self):
        self.report=None
        self.transfer=None
        self.render_report()
        self.render_transfer()
        self.versions()
        self.actions()
        if self.version.count()>1:
            self.version.setCurrentIndex(1)
            self.load_version()

    def load_version(self,index=None):
        rid=self.version.currentData()
        if rid and rid in self.refs:
            self.work(lambda _:C.load(self.root,self.refs[rid]),self.show_value,ui('Открываю сохранённый результат'))

    def import_review(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Выберите проверенный профиль, привязку или план'), '', 'JSON (*.json)')
        if not path:
            return

        def save(_):
            doc=P.parse(read(path))
            C.publish(self.root,doc,expected=self.revision)
            return doc,C.context(self.root)

        def applied(result):
            value,bundle=result
            self.apply_context(bundle)
            self.note.setText(ui('{0} закреплён · {1}', (KINDS.get(value['schema'], 'Вопрос')), (short(value['id']))))
            self.changed.emit()
        self.work(save,applied,ui('Проверяю условия применения'))

    def measure(self):
        form=QuestionForm(self.inventory,self.target(),self.refs,self)
        action=form.exec()
        if not action:
            return
        q=form.value
        if action==2:
            def prepare(cancel):
                return C.plan_regions(self.root,q,archives=self.archives,cancel=cancel),C.context(self.root)
            self.work(prepare,lambda value:QTimer.singleShot(0,lambda:self.review_regions(q,value)),
                      ui('Сверяю поля и области'))
            return
        recompute=form.recompute.isChecked()

        def compute(cancel):
            return C.run(self.root,q,archives=self.archives,directories=self.folders,cancel=cancel,
                         progress=self.progress.emit,recompute=recompute,
                         mask_assets=self.mask_assets),C.context(self.root)
        self.work(compute,self.updated,ui('Закрепляю вопрос измерения'))

    def review_regions(self,q,value):
        result,bundle=value
        self.apply_context(bundle)
        request=result['request']
        dialog=QDialog(self)
        dialog.setWindowTitle(ui('Дозамер из native RAW'))
        dialog.resize(890,550)
        layout=QVBoxLayout(dialog)
        pending=len(request['rows'])
        layout.addWidget(QLabel(ui('К расчёту {0} областей · уже измерено {1} · ожидают входы {2} полей', (pending), (result['reused']), (len(result['waiting'])))))
        grid=table([ui('Поле'),ui('Область'),ui('Ожидаемый объём, мкм³'),ui('Состояние')],0)
        grid.setObjectName('fluoroRegionRequestRows')
        layout.addWidget(grid,1)
        items=[(a['id'],[a['scene_id'],ZONES.get(a['area'],ui('Маски CORE')),text(a['V_expected']),ui('Готово к чтению')])
               for a in request['rows']]
        items.extend((r['field_id'],[r['scene_id'],'—','—',reason(r['reason'])]) for r in result['waiting'])
        populate(grid,items[:200])
        if len(items)>200:
            layout.addWidget(QLabel(ui('Показаны первые 200 строк из {0}. Запрос включает весь отбор.', (len(items)))))
        controls=QHBoxLayout()
        layout.addLayout(controls)
        button(ui('Вычислить локально'),dialog,controls,dialog.accept,'fluoroRegionLocal').setEnabled(bool(pending))
        button(ui('Сохранить запрос…'),dialog,controls,lambda:dialog.done(2),'fluoroRegionSave').setEnabled(bool(pending))
        button(ui('Закрыть'),dialog,controls,dialog.reject)
        action=dialog.exec()
        if action==2:
            filename,_=QFileDialog.getSaveFileName(self,ui('Сохранить адресный запрос'),
                                                 f'regions-{short(request["id"])}.json','JSON (*.json)')
            if filename:
                self.work(lambda _:atomic_json(Path(filename),request),
                          lambda _:self.note.setText(ui('Запрос дозамера сохранён')),ui('Сохраняю запрос'))
        elif action==QDialog.Accepted:
            def local(cancel):
                part=C.calculate_regions(self.root,q,request,archives=self.archives,directories=self.folders,
                    assets=self.mask_assets,cancel=cancel,progress=self.progress.emit)
                return self._commit_regions(request,part,cancel)
            self.work(local,self.regions_done,ui('Читаю нативные области'))

    def receive_regions(self):
        request,_=QFileDialog.getOpenFileName(self,ui('Исходный адресный запрос дозамера'),filter='JSON (*.json)')
        if not request:
            return
        part,_=QFileDialog.getOpenFileName(self,ui('Готовая часть дозамера'),filter='JSON (*.json)')
        if part:
            self.work(lambda cancel:self._commit_regions(read(request),read(part),cancel),
                      self.regions_done,ui('Сверяю область и численные основания'))

    def _commit_regions(self,request,part,cancel):
        require(request['inventory_id']==self.inventory['id'],'FLUORO_REGION_STALE',
                ui('Откройте редакцию паспортов RAW, указанную в запросе.'))
        result=C.accept_regions(self.root,request,part,archives=self.archives,cancel=cancel)
        q=result['question']
        # Accepted areas remain independently available if a subsequent report is interrupted.
        report=C.run(self.root,q,archives=self.archives,directories=self.folders,mask_assets=self.mask_assets,
                     cancel=cancel,progress=self.progress.emit,recompute=False,read_roi_missing=False)
        return result,report,C.context(self.root)

    def regions_done(self,value):
        receipt,report,bundle=value
        channel=TARGETS.index(report['question']['target'])
        if self.target()!=TARGETS[channel]:
            self.channels.setCurrentIndex(channel)
        self.updated((report,bundle))
        self.pages.setCurrentIndex(1)
        selected=next((i for i,row in enumerate(self.field_rows) if row['id'] in receipt['fields']),None)
        if selected is not None:
            self.fields.selectRow(selected)
        waiting=join_text(', ', (ui('{0} · {1}', (reason(key)), (count)) for key,count in sorted(receipt['waiting'].items())))
        self.note.setText(ui('Дозамер · принято {0} · уже учтено {1} · ещё не возвращено {2}', (receipt['accepted']), (receipt['reused']), (receipt['outstanding']))+(ui(' · {0}', (waiting)) if waiting else ''))

    def fit(self):
        from .qt_text import QInputDialog
        choices={ui('План {0} · {1} · {2}', (r['order']), (r['environment']), (short(r['id']))):r['id']
                 for r in self.refs.values() if r['schema']==P.BRIDGE_PLAN and r['target']==self.target()}
        label,accepted=QInputDialog.getItem(self,ui('Проверка прямого переноса'),ui('Закреплённый план'),list(choices),0,False)
        if accepted:
            plan=choices[label]

            def compute(cancel):
                return C.transfer(self.root,plan,directories=self.folders,cancel=cancel,
                                  progress=self.progress.emit),C.context(self.root)
            self.work(compute,self.updated,ui('Читаю повторные съёмки'))

    def updated(self,result):
        value,bundle=result
        self.apply_context(bundle)
        self.show_value(value)
        self.versions(value['id'])
        self.changed.emit()

    def export(self):
        value=self.transfer if self.pages.currentIndex()==2 and self.transfer else self.report or self.transfer
        if not value:
            return
        suggested=f'fluorescence-{short(value["id"])}.json'
        path,_=QFileDialog.getSaveFileName(self,ui('Сохранить автономный отчёт'),suggested,'JSON (*.json)')
        if path:
            self.work(lambda _:atomic_json(Path(path),value),lambda _:self.note.setText(ui('Автономный отчёт сохранён')),ui('Сохраняю'))

    def open_report(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Открыть автономный отчёт'), '', 'JSON (*.json)')
        if path:
            self.work(lambda _:P.validate(read(path)),self.show_value,ui('Проверяю отчёт'))

    def show_value(self,value):
        require(value['schema'] in (P.REPORT,P.BRIDGE) and value['experiment_id']==self.inventory['experiment_id'],
                'FLUORO_REPORT_SCOPE',ui('Выберите отчёт этого эксперимента.'))
        if value['target']!=self.target():
            self.channels.blockSignals(True)
            self.channels.setCurrentIndex(TARGETS.index(value['target']))
            self.channels.blockSignals(False)
            self.report,self.transfer=None,None
            self.versions(value['id'])
        if value['schema']==P.REPORT:
            self.report=value
            self.render_report()
            self.pages.setCurrentIndex(0)
            status={'MEASURED':ui('Измерения готовы'),'DESCRIPTIVE_ONLY':ui('Описательные измерения RAW'),
                    'TECHNICAL_ONLY':ui('Техническая оценка'),'HOLD':ui('Ожидаются входы')}.get(value['status'],value['status'])
            self.note.setText(ui('{0} · животные {1} · поля {2}', (status), (len(value['animals'])), (len(value['fields']))))
        else:
            self.transfer=value
            self.render_transfer()
            self.pages.setCurrentIndex(2)
            self.note.setText(ui('{0} · {1} повторных пар · {2}', (value['state']), (len(value['pairs'])), (reason(value['fit']['reason']))))

    def render_report(self):
        v=self.report or {}
        animals=v.get('animals',[])
        labels={a['project_id']:a['label'] for a in animals}
        populate(self.animal_table,list(enumerate((a['label'],f'{a["measured_native_fields"]} / {a["expected_fields"]}',
                    a['numeric_fields'],a['value'],reason(a['reason']) if a['reason'] else
                    ui('{0} · {1}', (v['unit']), (short(a['scale_id'])))) for a in animals)))
        self.animal_plot.show_data([(i+1,a['value'],COLORS[0]) for i,a in enumerate(animals) if a['value'] is not None],
                                   ui('Номер животного · {0}', (v.get('unit', ''))))
        populate(self.native_table,list(enumerate((labels.get(a['project_id']),short(a['mode']),a['depth_um'],a['J'],a['V_raw'],
                    a['mean'],ui('Проверен') if a['metadata']=='VERIFIED_CONFIGURATION' else ui('Неполные метаданные'))
                    for a in v.get('native',[]))))
        q=v.get('question',{})
        c=v.get('contrast')
        issues=Counter(f['reason'] for f in v.get('fields',[]) if f['reason'])
        summary=join_text(' · ', (f'{reason(k)} ({n})' for k,n in issues.most_common(4)))
        self.animal_detail.setText(join_text(' · ', (x for x in (q.get('estimand'),q.get('domain'),summary,
            ui('{0} {1}: {2} · Δ {3}', (c['factor']), (c['levels']), (reason(c['reason'])), (text(c['difference']))) if c else None) if x)))
        self.animal_detail.setToolTip(shown(c) if c else '')
        self.show_strata()
        self.reset_fields()

    def show_strata(self):
        animals=(self.report or {}).get('animals',[])
        index=self.animal_table.currentRow()
        detail=animals[index].get('details') if 0<=index<len(animals) else None
        self.strata_detail.setVisible(bool(detail))
        if not isinstance(detail,list):
            self.strata_detail.setPlainText(shown(detail) if detail else '')
            return
        rows=[]
        for item in detail:
            if 'distribution' in item:
                p=item['distribution']
                q=join_text(' · ', (f'{k} {text(v)}' for k,v in zip(('P5','P25','P50','P75','P95'),p))) if p else ui('Нет распределения')
                rows.append(ui('{0} · n {1}/{2} · {3}', (short(item['mode'])), (item['numeric']), (item['total']), (q)))
            else:
                rows.append(ui('{0} · {1}/{2} полей · {3} · J {4} / V {5} · {6}',
                                (item['stratum'] or 'Опора вопроса'), (item['fields']), (item['expected_fields']), (percent(item['coverage'])), (text(item['J'])), (text(item['V'])), (text(item['mean']))))
        self.strata_detail.setPlainText(join_text('\n', (rows)))

    def reset_fields(self):
        self.fill_fields(0)

    def fill_fields(self,page):
        key=self.query.text().strip().casefold()
        v=self.report or {}
        labels={a['project_id']:a['label'] for a in v.get('animals',[])}
        rows=[f for f in v.get('fields',[]) if key in join_text(' ', (str(x or '') for x in
             (labels.get(f['project_id']),f['scene_id'],f['filename'],f['mode'],f['reason'],reason(f['reason'])))).casefold()]
        pages=max(1,(len(rows)+99)//100)
        self.page=min(max(0,page),pages-1)
        self.field_rows=rows[self.page*100:(self.page+1)*100]
        self.field_page.setText(ui('{0} / {1} · {2}', (self.page + 1), (pages), (len(rows))))
        records=[]
        for f in self.field_rows:
            r=f['signal'] or {}
            expected=r.get('V_expected')
            frac=100*r['V_raw']/expected if expected else None
            c=f['calibrated'] or {}
            scene=f['scene_id']
            displayed=scene if len(scene)<=28 else scene[:12]+'…'+scene[-10:]
            label=ui('{0} · {1}', (displayed), (f['filename'])) if f['filename'] else displayed
            records.append((label,short(f['mode']),r.get('V_raw'),
                            f'{frac:.1f} %' if frac is not None else None,r.get('J'),c.get('J_net') if
                            v['question']['estimand']=='NET_MEAN' else c.get('J'),f['value'],reason(f['reason'])))
        populate(self.fields,list(enumerate(records)))
        for i,f in enumerate(self.field_rows):
            self.fields.item(i,0).setToolTip(f['scene_id'])
        self.pick_field()

    def pick_field(self):
        self.zones_view.clear()
        self.zone_z.clear()
        index=self.fields.currentRow()
        if index<0 or index>=len(self.field_rows):
            self.field_detail.clear()
            return
        value=self.field_rows[index]
        self.field_detail.setPlainText(field_details(value))
        row=self.rows.get(value['id'])
        if (row and self.report['inventory_id']==self.inventory['id'] and value['zones']
                and value['native_address']==row['native_address']):
            intervals=[zone['region']['z_um'] for zone in value['zones'].values()]
            for k,(lo,hi) in row['physical']['source_z_edges_um'].items():
                if any(lo<b and hi>a for a,b in intervals):
                    self.zone_z.addItem(ui('Исходный Z {0} · {1:.4g} мкм', (k), ((lo + hi) / 2)),int(k))
        if self.zone_z.count():
            self.zone_z.insertItem(0,ui('Выберите Z для чтения RAW'),None)
            self.zone_z.setCurrentIndex(0)

    def preview_zone(self):
        z=self.zone_z.currentData()
        index=self.fields.currentRow()
        if z is None or index<0:
            return
        field=self.field_rows[index]
        row=self.rows[field['id']]
        lo,hi=row['physical']['source_z_edges_um'][str(z)]
        poly={k:r['region']['xy_um'] for k,r in field['zones'].items()
              if r['region']['z_um'][0]<hi and r['region']['z_um'][1]>lo}
        labels=join_text(', ', (ZONES[k] for k in poly))
        self.preview([(ui('RAW Z {0} · {1}', (z), (labels)),row,z,poly,(0.,0.,0.))],self.zones_view)

    def render_transfer(self):
        self.exploratory_points=[]
        self.repeat_rows=(self.transfer or {}).get('pairs',[])
        if not self.transfer:
            by_id={r['id']:r for r in self.inventory['repeat_search']['pairs']}
            self.repeat_rows=[dict(id=p['pair_id'],left=by_id[p['pair_id']]['left'],right=by_id[p['pair_id']]['right'],
                 role=p['role'],geometry=p,reason=p['reason'],native_addresses=by_id[p['pair_id']]['native_addresses'],
                 observations=None,points=[],swap=False) for p in self.inventory['registrations']
                 if p['scope'][-1]==self.target() and p['state']=='REGISTERED']
        self.pairs.blockSignals(True)
        self.pairs.clear()
        for i,pair in enumerate(self.repeat_rows):
            self.pairs.addItem(ui('{0} · {1} · {2}', (pair['role']), (short(pair['id'])), (reason(pair['reason']))),i)
        self.pairs.blockSignals(False)
        self.scatter_mode.setEnabled(bool(self.transfer))
        self.explore.setVisible(bool(self.repeat_rows and not self.transfer))
        self.draw_plot()
        self.pick_pair()

    def current_pair(self):
        i=self.pairs.currentData()
        return self.repeat_rows[i] if i is not None else None

    def draw_plot(self):
        transfer=self.transfer or {}
        as_residuals=bool(transfer and self.scatter_mode.currentData())
        fit=transfer.get('fit',{})
        points=[]
        count=sum(len(pair['points']) for pair in transfer.get('pairs',[]))
        stride=max(1,math.ceil(count/6000))
        for pair in transfer.get('pairs',[]):
            for p in pair['points'][::stride]:
                if not as_residuals or len(p)==6:
                    points.append((p[3],p[5] if as_residuals else p[4],COLORS[0 if pair['role']=='FIT' else 1]))
        if not transfer:
            points=[(p[3],p[4],COLORS[0]) for p in self.exploratory_points]
        heading=ui('Входной RAW и остаток в общей шкале, ADU') if as_residuals else ui('Парные отсчёты RAW, ADU')
        if transfer:
            heading+=ui(' · FIT синий / CHECK оранжевый')
        self.residuals.show_data(points,heading,fit.get('range_adu'))

    def pick_pair(self):
        self.pair_view.clear()
        self.pair_z.clear()
        pair=self.current_pair()
        if not pair:
            self.pair_detail.setPlainText(ui('Требуется регистрация повторной съёмки на вкладке «Повторные съёмки».'))
            return
        self.exploratory_points=[]
        self.draw_plot()
        g=pair['geometry']
        for z in g['common_z']:
            lo,hi=z['Z_um']
            self.pair_z.addItem(ui('{0:.4g} мкм · Z {1} / {2}', ((lo + hi) / 2), (z['left_z']), (z['right_z'])),z)
        if self.pair_z.count():
            self.pair_z.insertItem(0,ui('Выберите общий физический Z'),None)
            self.pair_z.setCurrentIndex(0)
        fit=(self.transfer or {}).get('fit',{})
        checks=[c for c in fit.get('checks',[]) if c.get('pair')==pair['id']]
        lines=[ui('{0} · объём общей области {1} мкм³ · погрешность регистрации {2} мкм', (pair['role']), (text(g['V_eligible_um3'])), (text(g['max_error_um'])))]
        if 'a' in fit:
            lines.append(ui('I_B = {0} × I_A + ({1} ADU) · проверенный диапазон {2} ADU', (text(fit['a'])), (text(fit['b'])), (text(fit['range_adu']))))
        if checks:
            m=checks[0]['metrics']
            lines.append(ui('Смещение {0} ADU · медианная |ошибка| {1} ADU · P95 {2} ADU', (text(m['bias'])), (text(m['mae'])), (text(m['p95']))))
        if fit.get('reason') or pair['reason']:
            lines.append(reason(pair['reason'] or fit['reason']))
        if not self.transfer:
            lines.append(ui('Разведочный просмотр пар RAW. Для переноса нужен закреплённый план и независимый CHECK.'))
        lines.append(ui('Регистрация {0}', (g['id'])))
        self.pair_detail.setPlainText(join_text('\n', (lines)))

    def _pair_sources(self,pair):
        rows=[self.rows.get(pair[k]) for k in ('left','right')]
        if ((self.transfer and self.transfer['inventory_id']!=self.inventory['id']) or not all(rows)
                or [r['native_address'] for r in rows]!=pair['native_addresses']):
            self.note.setText(ui('Для RAW-просмотра откройте паспорт исходной пары.'))
            return None
        return rows

    def preview_pair(self):
        pair,z=self.current_pair(),self.pair_z.currentData()
        if not pair or not z:
            return
        rows=self._pair_sources(pair)
        if not rows:
            return
        g=pair['geometry']
        polygons={'COMMON':g['common_polygon_um']}
        positions=(0.,0.,0.),g['right_to_left_translation_um']
        labels=(ui('Режим B'),ui('Режим A')) if pair['swap'] else (ui('Режим A'),ui('Режим B'))
        self.preview([(ui('{0} · исходный Z {1}', (label), (z[key + '_z'])),r,z[key+'_z'],polygons,shift)
                      for key,r,shift,label in zip(('left','right'),rows,positions,labels)],self.pair_view)

    def explore_pair(self):
        pair=self.current_pair()
        rows=self._pair_sources(pair) if pair else None
        if rows:
            g=pair['geometry']
            x,y=zip(*g['common_polygon_um'])
            pitch=math.sqrt((max(x)-min(x))*(max(y)-min(y))*len(g['common_z'])/2048)
            self.work(lambda cancel:Raw.repeat_points(*rows,g,Raw.NativePlanes(self.folders),pitch,cancel=cancel),
                      self.show_exploratory,ui('Читаю парные нативные отсчёты'))

    def show_exploratory(self,points):
        self.exploratory_points=points
        self.draw_plot()
        self.note.setText(ui('Исходных пар отсчётов {0} · общая шкала требует подтверждения', (len(points))))

    def preview(self,items,viewer):
        def load(cancel):
            reader=Raw.NativePlanes(self.folders)
            values=[]
            for label,row,z,poly,shift in items:
                check_cancel(cancel)
                values.append((label,reader(row,z),row,poly,shift))
            return values

        self.work(load,lambda values:(viewer.show_planes(values),self.note.setText(ui('Синхронный RAW по физическому Z'))),
                  ui('Проверяю и читаю исходные плоскости'))
