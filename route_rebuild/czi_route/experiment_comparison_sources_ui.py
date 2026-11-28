"""Availability, saved values and the manual CHECK plot."""

from .ui_text import ui, join_text
import json
from math import ceil

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialogButtonBox, QSplitter, QTableView, QVBoxLayout
from .qt_text import display, QDialog, QFormLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QTabWidget, QWidget

from .experiment_measurement_registry import MANUAL_DENSITY_UNIT, METRIC_NAMES
from .route_layout import fit_available


PURPOSE = dict(OBSERVATION=ui('Описание наблюдений'), TECHNICAL_CHECK=ui('Техническая проверка'),
               COMPARABLE_IF_QUALIFIED=ui('Сравнение при подтверждённых условиях'))
STATES = dict(READY=ui('Готово'), PARTIAL=ui('Неполный состав'), INPUTS_REGISTERED=ui('Входы зарегистрированы'),
              WAIT_INPUT=ui('Ожидает входы'), WAIT_MEASUREMENT=ui('Ожидает расчёт'), NOT_APPLICABLE=ui('Неприменимо'),
              INCOMPARABLE=ui('Несопоставимо'))
REASONS = {
    'SOURCE_NOT_SUPPORTED':ui('Для этого показателя выберите другой источник.'),
    'WAIT_GT':ui('Нет зарегистрированной ручной GT для данного канала.'),
    'WAIT_COMMON_P10':ui('Нужен общий P10 с происхождением из TRAIN.'),
    'WAIT_FROZEN_CHECK_ROSTER':ui('Нужен зафиксированный в проекте состав CHECK.'),
    'GT_3D_ID_SCOPE_UNCONFIRMED':ui('Нужны подтверждённые ID между слоями Z.'),
    'CHECK_OBJECT_UNAVAILABLE':ui('Файл зарегистрированной разметки недоступен.'),
    'CHECK_OBJECT_CHANGED':ui('Файл разметки отличается от регистрации.'),
    'WAIT_CHECK_MEASUREMENT':ui('Для этого показателя нужен расчёт по условиям M09b.'),
    'CHECK_DENSITY_GEOMETRY':ui('Проверьте физическую сетку и границы CORE.'),
    'PHYSICAL_FRAME_MISMATCH':ui('Нужна общая физически зарегистрированная опора каналов.'),
    'WAIT_SAVED_SUMMARY':ui('Нужна привязанная численная сводка проекта.'),
    'WAIT_SAVED_FIELD_SUPPORT':ui('В сводке отсутствует опора этого поля.'),
    'WAIT_SAVED_METRIC':ui('Выбранный показатель отсутствует в сохранённой сводке.'),
    'WAIT_CONFIRMED_QC':ui('Нужен подтверждённый состав QC.'),
    'WAIT_FULL_PROFILE':ui('Нужен профиль сопоставления полных датасетов.'),
    'VERIFY_FULL_MEASUREMENT_CONDITIONS':ui('Откройте полный режим для проверки этого показателя и профиля.'),
    'SAVED_VALUES_BY_DEFINITION':ui('Каждая строка показывает сохранённое определение и шкалу.'),
    'WAIT_VERIFIED_CHECK_PREDICTIONS':ui('Нужны сохранённые результаты проверки на CHECK.'),
    'WAIT_P16_FOR_PREDICTION':ui('Нужны совместимая диагностика P16 и логиты предсказания.'),
    'WAIT_CHECK_VALUE':ui('Численная оценка для этой ячейки отсутствует.'),
    'CHECK_GT_NOT_CURRENT':ui('Значение относится к другой редакции GT.'),
    'WAIT_REGISTERED_NATIVE_RAW':ui('Нет подтверждённой регистрации native RAW для этой области.'),
    'VERIFY_RAW_SUPPORT_AND_SCALE':ui('Проверьте покрытие, режим съёмки и нужную шкалу.'),
    'RAW_CHECK_ADDRESS_OR_Z_MISMATCH':ui('Адрес съёмки или CORE отличается от объявленного CHECK.'),
    'NATIVE_ADDRESS_REGISTERED_LIVE_ORIGIN_UNVERIFIED':ui('Адрес сохранён в паспорте, исходная сцена недоступна.'),
    'OUTSIDE_DECLARED_QUESTION':ui('Проект за пределами объявленного вопроса.'),
}
DEPENDENCIES = {
    'BOUND_ANALYSIS_REVISION':ui('редакция Analysis'), 'PHYSICAL_GRID':ui('физическая сетка и CORE'),
    'GT_3D_IDS':ui('ручная GT с 3D-ID'), 'COMMON_P10':ui('общая рамка P10 по TRAIN'),
    'P10_IF_SELECTED':ui('P10 для соответствующего правила счёта'), 'CHANNEL_RELEASE':ui('общий выпуск канала'),
    'NATIVE_RAW':ui('зарегистрированный native RAW'), 'RAW_SCALE_OR_QUALIFIED_RELATIVE_PROFILE':ui('общая шкала или проверенный относительный профиль'),
    'FROZEN_CLUSTER_REFERENCE':ui('замороженный эталон кластеров'), 'WEIGHTS':ui('SHA весов'),
    'PREPARATION':ui('подготовка W'), 'ASSEMBLY_IF_XY':ui('сборка для XY'), 'MASKS':ui('маски'),
    'NORMALIZATION_PROFILE':ui('профиль сопоставления'), 'REGISTERED_MASKS':ui('зарегистрированные маски'),
    'BACKGROUND':ui('правило фона'), 'INDEPENDENCE':ui('независимость CHECK'), 'PREDICTION':ui('предсказания'),
    'MATCHED_EVALUATION_GRID':ui('единая сетка оценки'), 'ACTUAL_WEIGHTS_AND_PROFILES':ui('фактические веса и профили'),
    'P16_PROFILE_AND_COMPATIBLE_LOGITS':ui('профиль P16 и совместимые логиты'), 'Z_INTERVALS':ui('границы приобретённых Z'),
    'FIXED_RADII_AND_EDGE_RULE':ui('фиксированные радиусы и поправка на край'),
    'COMPLETE_PHYSICAL_IDS':ui('полные физические ID'), 'INDEPENDENT_NOMINATIONS':ui('независимые номинации'),
}


def text(value):
    if value is None:
        return '—'
    if isinstance(value,bool):
        return ui('да') if value else ui('нет')
    if isinstance(value,(dict,list,tuple)):
        return json.dumps(value,ensure_ascii=False,separators=(', ', ': '))
    if isinstance(value,float):
        return format(value,'.12g')
    return str(value)


def reason(code):
    return REASONS.get(code,code or '—')


def passport(person):
    values = [text(v) for v in (person.get('condition'),person.get('timepoint')) if v is not None]
    values.extend(k if v==k else f'{k} {text(v)}' for k,v in person.get('factors',{}).items() if v is not None)
    return join_text(' · ', (dict.fromkeys(values)))


class Rows(QAbstractTableModel):
    def __init__(self, headers, parent):
        super().__init__(parent)
        self.headers = headers
        self.rows = []

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows) if not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return len(self.headers) if not parent.isValid() else 0

    def headerData(self, section, direction, role=Qt.DisplayRole):
        return self.headers[section] if direction==Qt.Horizontal and role==Qt.DisplayRole else None

    def data(self, index, role=Qt.DisplayRole):
        if index.isValid() and role in (Qt.DisplayRole,Qt.ToolTipRole):
            return text(self.rows[index.row()][index.column()])
        return None


def view(name, headers, widths, parent):
    widget = QTableView(parent)
    model = Rows(headers,widget)
    widget.setModel(model)
    widget.setObjectName(name)
    widget.setSelectionBehavior(QTableView.SelectRows)
    widget.setSelectionMode(QTableView.SingleSelection)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(24)
    widget.setAlternatingRowColors(True)
    widget.setWordWrap(False)
    widget.horizontalHeader().setStretchLastSection(True)
    for i,width in enumerate(widths):
        widget.setColumnWidth(i,width)
    return widget, model


class SourcesPane(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.data = []
        self.project = None
        self.detail_rows = []
        self.panel_rows = []
        outer = QVBoxLayout(self)
        self.requirements = QLabel()
        self.requirements.setObjectName('comparisonSourceRequirements')
        self.requirements.setWordWrap(True)
        self.requirements.setTextFormat(Qt.PlainText)
        outer.addWidget(self.requirements)
        split = QSplitter(Qt.Vertical)
        outer.addWidget(split,1)
        self.people,self.people_model = view('comparisonSourcePeople',
            (ui('Проект'),ui('Паспорт'),ui('Доступные поля'),ui('Численные поля'),ui('Состояние'),ui('Основание')),
            (132,144,118,120,145),self)
        split.addWidget(self.people)
        self.tabs = QTabWidget()
        split.addWidget(self.tabs)
        self.panels,self.panel_model = view('comparisonSavedValues',
            (ui('Данные'),ui('Определение / шкала'),ui('Значение'),ui('Единица'),ui('Числитель'),ui('Знаменатель'),ui('Охват'),ui('Статус')),
            (117,210,96,78,96,96,66),self)
        self.fields,self.field_model = view('comparisonSourceFields',
            (ui('Поле'),ui('Роль'),ui('Состояние'),ui('Значение'),ui('SHA весов'),'SHA GT',ui('Независимость / основание')),
            (125,79,125,95,116,116),self)
        self.proof = QPlainTextEdit(readOnly=True)
        self.proof.setObjectName('comparisonSourceProof')
        self.tabs.addTab(self.fields,ui('Охват'))
        self.tabs.addTab(self.panels,ui('Сохранённые значения'))
        self.tabs.addTab(self.proof,ui('Основания'))
        split.setSizes([155,420])
        self.people.selectionModel().currentRowChanged.connect(self.select_project)
        self.fields.selectionModel().currentRowChanged.connect(self.show_evidence)
        self.panels.selectionModel().currentRowChanged.connect(self.show_evidence)

    def show_rows(self, rows, contract, route):
        last = self.project
        self.data = rows
        summary = [METRIC_NAMES.get(contract['metric'],contract['metric'])]
        if route:
            summary.extend((PURPOSE[route['purpose']],
                            ui('Входы: ')+join_text(', ', (DEPENDENCIES.get(d,d) for d in route['dependencies']))))
        else:
            summary.append(reason('SOURCE_NOT_SUPPORTED'))
        self.requirements.setText(join_text(' · ', (summary)))
        table = []
        selected = 0
        for i,row in enumerate(rows):
            p,c = row['person'],row['coverage']
            if p['project_id']==last:
                selected = i
            table.append((p['title']+(' · SYN' if p['environment']=='SYNTHETIC' else ''),passport(p),
                          f'{len(c["available"])}/{len(c["expected"])}' if c['expected'] else None,
                          len(c['numeric']) if c['numeric'] else None,STATES.get(row['state'],row['state']),reason(row['reason'])))
        self.people_model.replace(table)
        have_values = any(row['panels'] for row in rows)
        self.tabs.setTabVisible(self.tabs.indexOf(self.panels),have_values)
        self.tabs.setCurrentWidget(self.panels if have_values else self.fields)
        self.people.selectRow(selected)
        self.select_project(self.people.currentIndex())

    def select_project(self, item, *_):
        i = item.row()
        if not 0<=i<len(self.data):
            self.project = None
            self.detail_rows,self.panel_rows = [], []
        else:
            row = self.data[i]
            self.project = row['person']['project_id']
            self.detail_rows,self.panel_rows = row['fields'],row['panels']
        self.field_model.replace([(f['label'],f['role'],STATES.get(f['state'],f['state']),
              f.get('value'),f.get('weights_sha256'),f.get('GT_sha256'),
              join_text(' · ', (filter(None,(f.get('independence'),reason(f.get('reason')) if f.get('reason') else None)))))
              for f in self.detail_rows])
        values = []
        for p in self.panel_rows:
            c = p.get('coverage') or {}
            axes = join_text(', ', (str(p[k]) for k in ('cohort','domain','count_rule','family','filter','variant','scenario_id') if p.get(k)))
            values.append((ui('Сценарий') if p['value_origin']=='SCENARIO_ESTIMATE' else ui('Наблюдение'), axes,
                           p.get('value'),p.get('unit'),p.get('numerator'),p.get('denominator'),
                           f'{c["numeric"]}/{c["expected"]}' if 'numeric' in c and 'expected' in c else None,
                           reason(p.get('reason') or p.get('state'))))
        self.panel_model.replace(values)
        self.fields.selectRow(0)
        self.panels.selectRow(0)
        self.show_evidence()

    def show_evidence(self, *_):
        current = self.people.currentIndex().row()
        if not 0<=current<len(self.data):
            self.proof.clear()
            return
        row = self.data[current]
        lines = [row['person']['title'],passport(row['person']),reason(row['reason']),
                 ui('Назначение · ')+PURPOSE.get(row['purpose'],'—'),
                 ui('Доказательства · ')+text(row['provenance'])]
        for title, view_, entries in ((ui('Поле'),self.fields,self.detail_rows),(ui('Сохранённое определение'),self.panels,self.panel_rows)):
            idx = view_.currentIndex().row()
            if 0<=idx<len(entries):
                lines.extend((title, json.dumps(entries[idx],ensure_ascii=False,indent=2)))
        self.proof.setPlainText(join_text('\n', (x for x in lines if x)))


class DensityPlot(QWidget):
    """One numeric point per finished animal, with a gutter for partial rows."""
    picked = Signal(int)

    def __init__(self,parent):
        super().__init__(parent)
        self.setObjectName('checkDensityPlot')
        self.setAccessibleName(ui('Точки 3D-плотности по животным'))
        self.setMinimumWidth(260)
        self.setMinimumHeight(128)
        self.animals,self.groups,self.markers = [], ([], []), []
        self.selected = -1

    def show_animals(self, animals, groups):
        self.animals,self.groups = animals,groups
        self.update()

    def select(self, index):
        self.selected = index
        self.update()

    def paintEvent(self, _):
        paint = QPainter(self)
        paint.setRenderHint(QPainter.Antialiasing)
        paint.fillRect(self.rect(),self.palette().color(self.backgroundRole()))
        self.markers = []
        fm = paint.fontMetrics()
        width,height = self.width(),self.height()
        paint.setPen(self.palette().text().color())
        paint.drawText(8,19,display(ui('3D-плотность · {0}', (MANUAL_DENSITY_UNIT))))
        if not self.animals:
            paint.drawText(8,43,display(ui('Ожидает расчёт CHECK')))
            return
        if height<83:
            return
        left,right = 104,width-35
        top,bottom = 32,height-26
        values = [a['density_mm3'] for a in self.animals if a['density_mm3'] is not None]
        maximum = max(values,default=0)
        axis_max = max(1.,ceil(maximum*1.06))
        for f in (0.,.5,1.):
            x = int(left + (right-left)*f)
            paint.setPen(QPen(self.palette().mid().color(),1))
            paint.drawLine(x,top,x,bottom)
            tick = axis_max*f
            label = (format(tick,',.0f').replace(',','\u202f') if tick>=10 else format(tick,'.3g').replace('.',','))
            paint.setPen(self.palette().text().color())
            paint.drawText(x-fm.horizontalAdvance(display(label))//2,bottom+15,display(label))
        if len(self.animals)>1:
            step = (bottom-top-12)/(len(self.animals)-1)
        else:
            step = 0
        for i,a in enumerate(self.animals):
            val = a['density_mm3']
            y = top + 6 + i*step
            x = left+(right-left)*val/axis_max if val is not None else width-12
            marker = QPointF(x,y)
            self.markers.append(marker)
            pid = a['project_id']
            color = QColor('#18756b' if pid in self.groups[0] else '#6944ad' if pid in self.groups[1] else '#667484')
            paint.setPen(self.palette().text().color())
            name = a['title']+(' · SYN' if a['environment']=='SYNTHETIC' else '')
            paint.drawText(QPointF(7,y+4),display(fm.elidedText(display(name),Qt.ElideRight,left-12)))
            paint.setPen(QPen(color,3 if i==self.selected else 1.5))
            paint.setBrush(color if val is not None else Qt.NoBrush)
            paint.drawEllipse(marker,5,5)
        if any(a['density_mm3'] is None for a in self.animals):
            paint.setPen(self.palette().text().color())
            paint.drawText(width-16,top-5,'?')

    def mousePressEvent(self,event):
        if not self.markers or event.button()!=Qt.LeftButton:
            return
        p = event.position()
        i = min(range(len(self.markers)),key=lambda i:abs(self.markers[i].y()-p.y()))
        if abs(self.markers[i].y()-p.y())<=10:
            self.picked.emit(i)


class SubsetDialog(QDialog):
    def __init__(self, catalog, old, parent):
        super().__init__(parent)
        self.setWindowTitle(ui('Отдельный вопрос по подмножеству CHECK'))
        form = QFormLayout(self)
        self.label = QLineEdit(old['label'] if old else '')
        self.label.setMaxLength(240)
        self.label.setPlaceholderText(ui('Название вопроса'))
        form.addRow(ui('Вопрос'),self.label)
        self.fields = QListWidget()
        checked = (old or {}).get('fields',{})
        for pid, person in catalog['people'].items():
            known = {sid:r for (sid,_),r in catalog['manual'].get(pid,{}).items() if not r['placeholder']}
            for sid,f in sorted(known.items()):
                item = QListWidgetItem(person['title']+' · '+f['label'])
                item.setData(Qt.UserRole,(pid,sid))
                item.setToolTip(sid)
                item.setCheckState(Qt.Checked if sid in checked.get(pid,()) else Qt.Unchecked)
                self.fields.addItem(item)
        form.addRow(ui('Поля'),self.fields)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(ui('Рассчитать вопрос'))
        full = buttons.addButton(ui('Полный CHECK'),QDialogButtonBox.ResetRole)
        full.clicked.connect(self.reset)
        self.result_value = None
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        fit_available(self,610,495)

    def reset(self):
        self.result_value = None
        self.accept()

    def save(self):
        result = {}
        for i in range(self.fields.count()):
            item = self.fields.item(i)
            if item.checkState()==Qt.Checked:
                p,s = item.data(Qt.UserRole)
                result.setdefault(p,[]).append(s)
        if self.label.text().strip() and result:
            self.result_value = dict(label=self.label.text().strip(),fields=result)
            self.accept()
        else:
            self.label.setPlaceholderText(ui('Укажите название и отметьте поля'))
            self.label.setFocus()
