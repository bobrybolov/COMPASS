"""Desktop workbench for design, verified Analysis bindings and frozen comparisons."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
from .ui_numbers import decimal_text, parse_decimal

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtWidgets import QDialogButtonBox, QHBoxLayout, QVBoxLayout
from PySide6 import QtWidgets
from .qt_text import QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QWidget

from . import experiment_analysis_binding as B, experiment_comparison as E
from . import experiment_comparison_metrics as M, experiment_comparison_report as R
from .adaptive_ui import Task
from .analysis_contracts import read, require
from .core import RouteError
from .experiment_question_ui import QuestionPane
from .experiment_qt import button, table

CHANNELS=dict(zip(M.TARGETS,('AF488','AF647','DAPI'),strict=True))


def combo(options):
    w=QComboBox()
    for label,value in options:
        w.addItem(label,value)
    return w


def select(w,value):
    i=w.findData(value)
    if i>=0:
        w.setCurrentIndex(i)


def populate(w, rows):
    w.setRowCount(len(rows))
    for i,row in enumerate(rows):
        for j,value in enumerate(row):
            item=QTableWidgetItem('—' if value is None else str(value))
            w.setItem(i,j,item)
    w.resizeColumnsToContents()


def _local(value):
    """A locator hint for the established DEV share. Consumers recheck hashes."""
    from .experiment_read_process import local_hint
    return local_hint(value)


class Form(QDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.body=QVBoxLayout(self)
        self.form=QFormLayout()
        self.body.addLayout(self.form)
        self.box=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel)
        self.box.button(QDialogButtonBox.Save).setText(ui('Сохранить'))
        self.box.button(QDialogButtonBox.Cancel).setText(ui('Отмена'))
        self.box.rejected.connect(self.reject)
        self.box.accepted.connect(self.check)

    def finish(self):
        self.body.addWidget(self.box)

    def check(self):
        try:
            self.result_value=self.value()
            self.accept()
        except Exception as error:
            QMessageBox.warning(self,self.windowTitle(),diagnostic(error))

    def path(self, label, *, directory=False):
        w=QLineEdit()
        line=QHBoxLayout()
        line.addWidget(w,1)
        def choose():
            p=(QFileDialog.getExistingDirectory(self,label) if directory else QFileDialog.getOpenFileName(self,label)[0])
            if p:
                w.setText(p)
        button(ui('Выбрать…'),choose,line)
        self.form.addRow(label,line)
        return w


class EditableRows(QWidget):
    def __init__(self, headings, rows=()):
        super().__init__()
        layout=QVBoxLayout(self)
        self.grid=QTableWidget(0,len(headings))
        self.grid.setHorizontalHeaderLabels(headings)
        self.grid.horizontalHeader().setStretchLastSection(True)
        populate(self.grid,rows)
        layout.addWidget(self.grid)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Добавить строку'),lambda:self.grid.insertRow(self.grid.rowCount()),bar)
        button(ui('Удалить строку'),lambda:self.grid.removeRow(self.grid.currentRow()),bar)
        self.setMinimumHeight(160)

    def rows(self):
        for i in range(self.grid.rowCount()):
            fields=[self.grid.item(i,j).text().strip() if self.grid.item(i,j) else ''
                    for j in range(self.grid.columnCount())]
            if any(fields):
                yield fields


def form_number(value):
    try:
        return parse_decimal(value)
    except ValueError:
        raise RouteError('COMPARISON_NUMBER', ui('Введите конечное число с десятичной запятой или точкой.')) from None


def optional_number(value):
    value = value.strip()
    return form_number(value) if value and value != '—' else None


class FactorForm(Form):
    def __init__(self,parent,old=None):
        super().__init__(ui('Фактор эксперимента'),parent)
        f=old or {}
        self.id=QLineEdit(f.get('factor_id',''))
        self.id.setReadOnly(bool(old))
        self.label=QLineEdit(f.get('label',''))
        self.kind=combo(((ui('Категория'),'categorical'),(ui('Упорядоченная категория'),'ordered_categorical'),(ui('Число'),'continuous')))
        select(self.kind,f.get('kind'))
        self.role=combo((r,r) for r in E.ROLES)
        select(self.role,f.get('role'))
        self.unit=QLineEdit(f.get('unit') or '')
        self.origin=QLineEdit(f.get('origin') or '')
        self.assignment=combo((r,r) for r in ('UNKNOWN','ANIMAL','CAGE','WITHIN_UNIT','NOT_APPLICABLE'))
        select(self.assignment,f.get('assignment'))
        self.low,self.high=(QLineEdit(decimal_text(x) if x is not None else '') for x in (f.get('bounds') or (None,None)))
        for label,w in ((ui('Постоянный ID'),self.id),(ui('Подпись'),self.label),(ui('Тип'),self.kind),(ui('Роль'),self.role),
                        (ui('Единица'),self.unit),(ui('Начало отсчёта / источник'),self.origin),(ui('Единица назначения'),self.assignment),
                        (ui('Минимум для численного'),self.low),(ui('Максимум для численного'),self.high)):
            self.form.addRow(label,w)
        self.levels=EditableRows((ui('ID уровня'),ui('Подпись'),ui('Числовое значение')),
            [(v['level_id'],v['label'],decimal_text(v['numeric']) if v['numeric'] is not None else None)
             for v in f.get('levels',[])])
        self.body.addWidget(self.levels)
        self.finish()
        self.resize(650,560)

    def value(self):
        d=dict(factor_id=self.id.text().strip(),label=self.label.text(),kind=self.kind.currentData(),
               role=self.role.currentData(),unit=self.unit.text().strip(),origin=self.origin.text().strip(),
               assignment=self.assignment.currentData())
        if d['kind']=='continuous':
            lo,hi=optional_number(self.low.text()),optional_number(self.high.text())
            d['bounds']=[lo,hi] if lo is not None or hi is not None else None
        else:
            d['levels']=[dict(level_id=k,label=label,numeric=optional_number(num)) for k,label,num in self.levels.rows()]
        return E.design([d])['factors'][0]


def value_widget(f, value=None, *, unknown=ui('Не задано')):
    if f['kind']=='continuous':
        w=QLineEdit('' if value is None else decimal_text(value))
        w.setPlaceholderText(unknown)
        return w
    w=combo([(unknown,None),*[(v['label'],v['level_id']) for v in f['levels']]])
    select(w,value)
    return w


def read_value(w):
    return w.currentData() if isinstance(w,QtWidgets.QComboBox) else optional_number(w.text().strip())


class AssignmentForm(Form):
    def __init__(self,parent,design,member=None,cell=None):
        super().__init__(ui('Назначение проекта') if member else ui('Ячейка дизайна'),parent)
        self.member=member
        old=member or cell or {}
        self.fields={}
        for f in design['factors']:
            k=f['factor_id']
            self.fields[k]=value_widget(f,old.get('values',{}).get(k))
            self.form.addRow(f['label'],self.fields[k])
        if member:
            self.label=QLineEdit(member['label'])
            self.form.addRow(ui('Подпись'),self.label)
            self.unit_fields={}
            for k,caption in (('experimental_unit_id',ui('Единица назначения')),('pair_id',ui('ID пары')),
                              ('repeat_subject_id',ui('ID субъекта повторов'))):
                self.unit_fields[k]=QLineEdit(member.get(k) or '')
                self.form.addRow(caption,self.unit_fields[k])
            self.strata=self.path(ui('Карта сцен и страт CSV (опционально)'))
            self.strata.setPlaceholderText('scene_id,stratum')
        else:
            self.expected=QSpinBox()
            self.expected.setRange(0,10000)
            self.expected.setValue(old.get('expected',1))
            self.form.addRow(ui('Ожидаемые единицы (0 = ячейка невозможна)'),self.expected)
        self.finish()

    def value(self):
        v={k:read_value(w) for k,w in self.fields.items()}
        v={k:x for k,x in v.items() if x is not None}
        if not self.member:
            return dict(values=v,expected=self.expected.value())
        result=dict(values=v,label=self.label.text(),**{k:w.text().strip() for k,w in self.unit_fields.items()})
        if self.strata.text().strip():
            result['strata_path']=self.strata.text().strip()
        return result


class BindForm(Form):
    def __init__(self,parent,project,candidate=None):
        super().__init__(ui('Привязать численную сводку'),parent)
        self.form.addRow(ui('Проект'),QLabel(project['label']))
        self.dataset=self.path(ui('Снимок Dataset или численный ZIP'))
        self.dataset.setObjectName('summaryPath')
        if candidate:
            self.dataset.setText(str(candidate))
        self.scenarios=self.path(ui('Сценарии (опционально)'))
        self.publication=self.path(ui('Публикация (опционально)'))
        self.axes=self.path(ui('Квитанция осей CZI при другом UUID'))
        self.project=self.path(ui('Расположение зарегистрированного проекта'),directory=True)
        self.author=QLineEdit()
        self.reason=QLineEdit()
        self.form.addRow(ui('Автор согласования UUID'),self.author)
        self.form.addRow(ui('Основание связи'),self.reason)
        self.finish()
        self.box.button(QDialogButtonBox.Save).setText(ui('Проверить входы'))
        self.resize(760,360)

    def value(self):
        require(self.dataset.text().strip(),'WAIT_VALID_SNAPSHOT',ui('Выберите численный Dataset.'))
        return {k:getattr(self,k).text().strip() or None for k in ('dataset','scenarios','publication','axes','project','author','reason')}


class ProfileForm(Form):
    def __init__(self,parent):
        super().__init__(ui('Профиль нормализации'),parent)
        self.label=QLineEdit(ui('Новый профиль'))
        self.mode=combo([(ui('Описание обработанных образцов'),'AS_PROCESSED'),(ui('Общий закреплённый оператор'),'COMMON_FROZEN')])
        self.cover=QDoubleSpinBox()
        self.cover.setRange(.01,1.)
        self.cover.setDecimals(3)
        self.cover.setValue(1.)
        self.frame_kind=combo([(ui('Сопоставимая анатомия'),'MATCHED_ANATOMY'),(ui('Обследованные поля'),'FIELD_INSTANCE')])
        self.form.addRow(ui('Название профиля'),self.label)
        self.form.addRow(ui('Измерительная политика'),self.mode)
        self.form.addRow(ui('Минимальное покрытие'),self.cover)
        self.form.addRow(ui('Тип опоры'),self.frame_kind)
        self.frame=self.path(ui('Доказательство опоры (опционально)'))
        self.cal=self.path(ui('Закреплённый профиль калибровки RAW'))
        self.weights=EditableRows((ui('Страта'),ui('Вес')))
        self.body.addWidget(self.weights)
        self.finish()
        self.resize(700,480)

    def value(self):
        weights={}
        for name,value in self.weights.rows():
            require(name not in weights,'COMPARISON_WEIGHTS',ui('Повтор страты.'))
            weights[name]=optional_number(value)
        return dict(label=E.text(self.label.text()),mode=self.mode.currentData(),minimum_coverage=self.cover.value(),strata_weights=weights,
                    frame_kind=self.frame_kind.currentData(),frame_path=self.frame.text().strip() or None,
                    calibration_path=self.cal.text().strip() or None)


def condition_text(value):
    if isinstance(value, list):
        return '|'.join(condition_text(item) for item in value)
    return decimal_text(value) if type(value) in (int, float) else value


class TermForm(Form):
    def __init__(self,parent,design,old=None):
        super().__init__(ui('Терм контраста'),parent)
        old=old or {}
        self.id=QLineEdit(old.get('term_id',''))
        self.weight=QDoubleSpinBox()
        self.weight.setRange(-1000,1000)
        self.weight.setDecimals(8)
        self.weight.setValue(old.get('coefficient',1))
        self.form.addRow(ui('ID терма'),self.id)
        self.form.addRow(ui('Коэффициент'),self.weight)
        self.fields=EditableRows((ui('Группа ИЛИ'),ui('ID фактора'),'eq / in / range',ui('Уровень или список через |')),[
            (i+1,t['factor_id'],t['op'],condition_text(t['value']))
            for i,clause in enumerate(old.get('any',[])) for t in clause])
        self.body.addWidget(QLabel(ui('Условия с одним номером объединяются через И. Разные номера — через ИЛИ.')))
        self.body.addWidget(self.fields)
        self.design=design
        self.finish()
        self.resize(680,390)

    def value(self):
        factors={f['factor_id']:f for f in self.design['factors']}
        clauses={}
        for group,factor,op,val in self.fields.rows():
            require(factor in factors and group,'COMPARISON_FILTER',ui('Укажите ID существующего фактора и группу.'))
            convert=form_number if factors[factor]['kind']=='continuous' else str
            v=convert(val) if op=='eq' else [convert(x.strip()) for x in val.split('|')]
            clauses.setdefault(group,[]).append(dict(factor_id=factor,op=op,value=v))
        return M.terms(self.design,[dict(term_id=self.id.text().strip(),coefficient=self.weight.value(),
                       any=list(clauses.values()) or [[]])])[0]


class ComparisonDialog(QDialog):
    def __init__(self,root,parent=None,*,full=False):
        super().__init__(parent)
        self.root=Path(root)
        self.full_mode=full
        self.setWindowTitle(ui('COMPASS · сравнить полные датасеты') if full else ui('COMPASS · сравнения эксперимента'))
        self.resize(1280,870)
        self.task=None
        self.result=None
        self.terms=[]
        self.recipes={}
        self.binding_selection={}
        self.method_dialogs=[]
        layout=QVBoxLayout(self)
        toolbar=QHBoxLayout()
        layout.addLayout(toolbar)
        button(ui('Сравнить сводки животных…'),self.open_animal_summaries,toolbar,'animalSummaryComparison')
        button(ui('Морфология и кластеры…'),self.open_common_clusters,toolbar,'commonClusters')
        button(ui('Происхождение…'),self.open_method_history,toolbar,'comparisonMethodHistory')
        toolbar.addStretch()
        if full:
            button(ui('Закрыть'),self.close,toolbar,'fullDialogClose')
        self.tabs=QTabWidget()
        layout.addWidget(self.tabs,1)
        self._design_page()
        self._projects_page()
        self._compare_page()
        self._history_page()
        self.status=QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.busy_bar=QProgressBar()
        self.busy_bar.setRange(0,0)
        self.busy_bar.hide()
        layout.addWidget(self.busy_bar)
        self.question_page=QuestionPane(self.root,self,full=full);self.tabs.addTab(self.question_page,ui('Вопросы и отчёты D08'))
        from .article_inventory_ui import InventoryPane
        self.inventory_page = InventoryPane(self, CHANNELS)
        self.tabs.addTab(self.inventory_page, ui('Опись полей'))
        self.question_page.registryChanged.connect(self.refresh)
        self.question_page.busyChanged.connect(self.question_busy)
        self.tabs.setCurrentWidget(self.question_page)
        self.refresh()

    def question_busy(self,busy):
        for i in range(self.tabs.count()):
            if self.tabs.widget(i) is not self.question_page:self.tabs.setTabEnabled(i,not busy)
        if not busy and getattr(self,'_refresh_pending',False):self._refresh_pending=False;self.refresh()

    def _page(self,name):
        page=QWidget()
        layout=QVBoxLayout(page)
        self.tabs.addTab(page,name)
        return layout

    def _design_page(self):
        layout=self._page(ui('Дизайн'))
        self.factors=table(('ID',ui('Подпись'),ui('Тип'),ui('Роль'),ui('Единица'),ui('Уровни')))
        layout.addWidget(self.factors)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Новый фактор…'),lambda:self.edit_factor(),bar,'newFactor',write=True)
        button(ui('Изменить фактор…'),lambda:self.edit_factor(self.factors.currentRow()),bar,write=True)
        self.matrix=table((ui('Ячейка'),ui('Ожидается'),ui('Проекты'),ui('Сводки'),'Biological n',ui('Состояние')))
        layout.addWidget(self.matrix)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Новая ячейка…'),lambda:self.edit_cell(),bar,write=True)
        button(ui('Изменить ячейку…'),lambda:self.edit_cell(self.matrix.currentRow()),bar,write=True)

    def _projects_page(self):
        layout=self._page(ui('Проекты и сводки'))
        self.projects=table((ui('Проект'),'Biological ID',ui('Факторы'),ui('Состояние'),ui('Сцен'),'QC',ui('Сценариев'),ui('UUID сводки')))
        layout.addWidget(self.projects)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Назначить факторы…'),self.edit_member,bar,'assignFactors',write=True)
        button(ui('Привязать сводку…'),self.bind,bar,'bindSummary',write=True)
        button(ui('Редакции…'),self.pick_revision,bar,'bindingRevisions')
        button(ui('Открыть исходный отчёт'),self.open_source,bar,'openSource')
        button(ui('Доказательства…'),self.evidence,bar,'bindingEvidence')
        button(ui('Обновить'),self.refresh,bar,'refreshComparisons')
        button(ui('Измерения и допуск D07…'),self.open_measurement,bar,'comparisonMeasurement')

    def open_common_clusters(self):
        from .experiment_cluster_ui import CommonClustersDialog
        from .learning_ui import keep_dialog
        keep_dialog(self.method_dialogs,CommonClustersDialog(self.root,self)).show()

    def open_method_history(self):
        from .learning_method_provenance_ui import HistoryDialog
        from .learning_ui import keep_dialog
        keep_dialog(self.method_dialogs,HistoryDialog(self.root,self)).show()

    def open_animal_summaries(self):
        if self.task or self.question_page.task or not hasattr(self,'base'):
            return
        dialog=getattr(self,'animal_summary_dialog',None)
        if dialog is None:
            from .analysis_input_ui import InputDialog, table as result_table
            from .analysis_summary_analytic_ui import AnimalComparison
            dialog=InputDialog(self,experiment=self.root)
            dialog.setWindowTitle(ui('COMPASS · сводки животных'))
            pane=AnimalComparison(dialog,result_table,self.root,self.question_page.value,
                                  lambda:(self.base,self.state))
            dialog.animal_comparison=pane
            dialog.tabs.addTab(pane,ui('Два и более животных'))
            self.animal_summary_dialog=dialog
        dialog.tabs.setCurrentWidget(dialog.animal_comparison)
        dialog.show()
        dialog.raise_()

    def open_measurement(self):
        try:
            from .experiment_measurement_ui import MeasurementDialog
            from .learning_ui import keep_dialog
            i=self.projects.currentRow()
            require(0<=i<len(self.project_rows),'COMPARISON_PROJECT',ui('Выберите проект.'))
            dialog=MeasurementDialog(self.root,self.project_rows[i]['project_id'],self)
            if not hasattr(self,'measurement_dialogs'):self.measurement_dialogs=[]
            keep_dialog(self.measurement_dialogs,dialog);dialog.show()
        except Exception as error:self.status.setText(diagnostic(error))

    def _compare_page(self):
        layout=self._page(ui('Сравнения'))
        form=QFormLayout()
        layout.addLayout(form)
        names=dict(DENSITY=ui('Плотность обнаружений'),N=ui('Число обнаружений'),V=ui('Объём опоры'),
                   MASK_FRACTION=ui('Доля объёма масок'),RATIO_N=ui('Отношение численностей'),
                   RATIO_N_RESIDUAL=ui('Отношение плотностей · остаточная опора'),
                   RATIO_V_RESIDUAL=ui('Отношение объёмных долей · остаточная опора'),
                   RAW_WHOLE_MEAN=ui('Средний сигнал RAW'),RAW_MASK_MEAN=ui('Средний RAW внутри масок'),
                   NET_MASK_MEAN=ui('Средний сигнал с вычетом фона'),Z_ER=ui('Z · наблюдаемое / ожидаемое'),
                   Z_DELTA_PP=ui('Z · превышение ожидаемого, п.п.'),P16_COVERAGE=ui('P16 · охват'),
                   P16_BAD_K=ui('P16 · BAD среди известных'),P16_BAD_LOWER=ui('P16 · нижняя граница BAD'),
                   P16_BAD_UPPER=ui('P16 · верхняя граница BAD'))
        self.metric_box=combo((names.get(m,m),m) for m in M.METRICS)
        select(self.metric_box,'DENSITY')
        self.channel=combo((CHANNELS[t],t) for t in M.TARGETS)
        self.metric_box.currentIndexChanged.connect(self.channel_options)
        self.domain=combo((x,x) for x in M.DOMAINS)
        self.count=combo((x,x) for x in M.COUNTS)
        select(self.count,'N_anchor')
        self.depth=combo([(ui('Наблюдаемый CORE'),'OBSERVED_CORE'),(ui('Сценарий 40 мкм'),'SCENARIO_40_FROM_CORE')])
        self.cohort=combo((x,x) for x in M.COHORTS)
        select(self.cohort,'QC_SELECTED')
        self.mask_filter=combo((x,x) for x in M.FILTERS)
        self.env=combo([(ui('Реальные'),'REAL'),(ui('Синтетическая проверка'),'SYNTHETIC')])
        self.profiles=QComboBox()
        self.scenario=QComboBox()
        self.scenario.currentIndexChanged.connect(self.scenario_axes)
        self.family=QComboBox()
        self.channel.currentIndexChanged.connect(self.family_options)
        for label,values in (
            (ui('Показатель и канал'),(self.metric_box,self.channel)),(ui('Область, счёт, глубина'),(self.domain,self.count,self.depth)),
            (ui('Состав, фильтр, тип данных'),(self.cohort,self.mask_filter,self.env)),
            (ui('Сценарий и семья съёмки'),(self.scenario,self.family)),(ui('Профиль нормализации'),(self.profiles,))):
            row=QHBoxLayout()
            for w in values:
                row.addWidget(w)
            if values==(self.profiles,):
                button(ui('Новый профиль…'),self.new_profile,row,'newNormalization',write=True)
            form.addRow(label,row)
        self.term_table=table((ui('Терм'),ui('Коэффициент'),ui('Условия')))
        self.term_table.setMaximumHeight(135)
        layout.addWidget(self.term_table)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Терм…'),lambda:self.edit_term(),bar,'newTerm')
        button(ui('Изменить…'),lambda:self.edit_term(self.term_table.currentRow()),bar)
        button(ui('Убрать'),self.remove_term,bar)
        self.operation=combo([('B − A','DIFFERENCE'),(ui('Контраст'),'CONTRAST'),(ui('Взвешенное среднее'),'WEIGHTED_MEAN')])
        bar.addWidget(self.operation)
        button(ui('Рассчитать'),self.preview,bar,'calculateComparison')
        button(ui('Закрепить'),self.freeze,bar,'freezeComparison',write=True)
        button(ui('Экспорт HTML / PDF…'),self.export,bar,'exportComparison')
        self.output=QTextBrowser()
        self.output.setObjectName('comparisonOutput')
        layout.addWidget(self.output,1)

    def _history_page(self):
        layout=self._page(ui('История'))
        self.history=table((ui('Снимок'),'SHA'))
        layout.addWidget(self.history)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        button(ui('Открыть выбранный снимок'),self.open_history,bar)
        button(ui('Открыть автономный отчёт…'),self.open_offline,bar,'openOffline')

    def refresh(self):
        if self.task or self.question_page.task:self._refresh_pending=True;return
        self._refresh_pending=False
        def prepare():
            from .experiment_read_process import execute
            return execute('COMPARISON_CONTEXT',self.root)
        self.run(prepare,self._apply_refresh)

    def _apply_refresh(self,result):
        try:
            self.base,self.state,self._candidates,loaded=result
            self.members=E.members(self.base,self.state)
            self.design=self.state['design']
            self.factor_rows=self.design['factors']
            self.cell_rows=E.cell_coverage(self.base,self.state)
            populate(self.factors,[(f['factor_id'],f['label'],f['kind'],f['role'],f['unit'],
                      join_text(', ', (v['label'] for v in f.get('levels',[])))) for f in self.factor_rows])
            populate(self.matrix,[(self.factor_values(c['values']),c['expected'],c['registered'],c['bound'],c['biological_n'],c['state'])
                                  for c in self.cell_rows])
            self.project_rows=list(self.members.values())
            rows=[]
            for p in self.project_rows:
                ref=self.binding_ref(p['project_id'])
                candidate=self.candidate(p['project_id'])
                rows.append((p['label'],p['biological_unit_id'],self.factor_values(p['values']),
                             'ARCHIVED' if p['archived'] else 'BOUND' if ref else
                             'ANALYSIS_AVAILABLE' if candidate else 'WAIT_ANALYSIS',
                             ref['scenes'] if ref else None,ui('Подтверждён') if ref and ref['confirmed_qc'] else None,
                             ref['scenario_count'] if ref else None,ref['source_project_id'] if ref else None))
            populate(self.projects,rows)
            roster_bindings = []
            for member in self.project_rows:
                if member['archived']:
                    continue
                ref = self.binding_ref(member['project_id']) or {}
                roster_bindings.append(dict(project_id=member['project_id'], label=member['label'],
                                            numeric_id=ref.get('numeric_id'), scenes=ref.get('scenes'), binding_id=ref.get('id')))
            self.inventory_page.set_bindings(roster_bindings)
            self.history_rows=list(self.state['snapshots'].values())
            populate(self.history,[(r['id'][:20],r['sha256']) for r in self.history_rows])
            active=self.profiles.currentData()
            self.profiles.clear()
            self.profiles.addItem(ui('Описание · фактическая опора'),None)
            self.profiles.addItem(ui('Строгое сравнение · общий оператор'),'COMMON_FROZEN')
            for id_ in self.state['profiles']:
                label=self.state['profiles'][id_].get('label',ui('Закреплённый профиль'))
                self.profiles.addItem(label+' · '+id_[:8],id_)
            select(self.profiles,active)
            self._update_scenarios()
            self.family_options()
            if not self.terms:
                self._initial_terms()
            self._draw_terms()
            self.question_page.set_context(self.base,self.state,loaded)
            self.status.setText(ui('Состав, история и профили проверены. Численные результаты открываются отдельно.'))
            for b in self.findChildren(QtWidgets.QPushButton):
                if b.property('requiresWritableExperiment'):b.setEnabled(not self.base.get('_portable'))
            if self.base.get('_portable'):self.status.setText(ui('Переносимый снимок · только просмотр; новые задания и редакции не запускаются.'))
        except Exception as error:
            self.status.setText(diagnostic(error))

    def _initial_terms(self):
        for f in self.factor_rows:
            if f['role']!='FACTOR' or f['kind']=='continuous' or len(f['levels'])<2:
                continue
            levels=[v['level_id'] for v in f['levels']]
            held=sorted(g['factor_id'] for g in self.factor_rows if g!=f and g['role'] in ('FACTOR','BLOCK','REPEAT'))
            slices={}
            for p in self.project_rows:
                fixed=tuple(p['values'].get(k) for k in held)
                level=p['values'].get(f['factor_id'])
                if not p['archived'] and level in levels and None not in fixed:
                    slices.setdefault((p['environment'],fixed),set()).add(level)
            for environment,fixed in sorted(slices,key=lambda key:(key[0],str(key[1]))):
                present=[k for k in levels if k in slices[(environment,fixed)]]
                if len(present)>=2:
                    conditions=[dict(factor_id=k,op='eq',value=v) for k,v in zip(held,fixed,strict=True)]
                    self.terms=[dict(term_id=name,coefficient=sign,
                                any=[[dict(factor_id=f['factor_id'],op='eq',value=level),*conditions]])
                                for name,sign,level in [('A',-1,present[0]),('B',1,present[1])]]
                    return

    def factor_values(self,values):
        return join_text(' · ', (self.predicate(dict(factor_id=k,op='eq',value=v)) for k,v in values.items()))

    def predicate(self,test):
        key=test['factor_id']
        factor=next((f for f in self.factor_rows if f['factor_id']==key),{})
        labels={v['level_id']:v['label'] for v in factor.get('levels',[])}
        value=test['value']
        op=test['op']
        if op=='eq':
            view=labels.get(value,value)
        elif op=='range':
            view=f'{value[0]}…{value[1]}'
        else:
            view=join_text(', ', (str(labels.get(v,v)) for v in value))
        return f"{factor.get('label',key)} {'=' if op=='eq' else '∈'} {view}"

    def _update_scenarios(self):
        value=self.scenario.currentData()
        self.scenario.blockSignals(True)
        self.scenario.clear()
        self.scenario.addItem(ui('Параметры наблюдаемой сводки'),None)
        options={}
        for pid in self.state['bindings']:
            ref=self.binding_ref(pid)
            if not ref:
                continue
            for item in ref['recipes']:
                options[item['semantic']]=item
        self.recipes=options
        for semantic,item in sorted(options.items(),key=lambda row:row[1]['label']):
            self.scenario.addItem(item['label'],semantic)
        select(self.scenario,value)
        self.scenario.blockSignals(False)
        self.scenario_axes()

    def channel_options(self):
        old=self.channel.currentData()
        self.channel.clear()
        if self.metric_box.currentData() in M.PAIR_METRICS:
            for a in M.TARGETS:
                for b in M.TARGETS:
                    if a!=b:
                        self.channel.addItem(CHANNELS[a]+' / '+CHANNELS[b],a+'/'+b)
        else:
            for t in M.TARGETS:
                self.channel.addItem(CHANNELS[t],t)
        select(self.channel,old)
        self.family_options()

    def family_options(self):
        target=self.channel.currentData()
        old=self.family.currentData()
        self.family.clear()
        self.family.addItem(ui('Все семейства'),None)
        keys=set()
        for pid in self.state['bindings'] if hasattr(self,'state') else ():
            ref=self.binding_ref(pid)
            if ref:
                keys.update(ref['families'].get(target,[]))
        for family in sorted(keys):
            self.family.addItem(family,family)
        select(self.family,old)
        self.family.setEnabled(target in M.TARGETS)

    def scenario_axes(self):
        item=self.recipes.get(self.scenario.currentData())
        if item:
            for w,k in ((self.cohort,'cohort'),(self.domain,'domain'),(self.count,'count_rule'),(self.depth,'depth')):
                select(w,item[k])
        self.mask_filter.setEnabled(item is None)
        for widget in (self.cohort,self.domain,self.count,self.depth):
            widget.setEnabled(item is None)

    def _draw_terms(self):
        populate(self.term_table,[(t['term_id'],t['coefficient'],join_text(' ИЛИ ', (
            join_text(' И ', (map(self.predicate,clause))) or ui('Все активные проекты') for clause in t['any']))) for t in self.terms])

    def edit_term(self,i=None):
        if i is not None and i<0:
            return
        form=TermForm(self,self.design,self.terms[i] if i is not None else None)
        if form.exec():
            if i is None:
                self.terms.append(form.result_value)
            else:
                self.terms[i]=form.result_value
            self._draw_terms()

    def remove_term(self):
        i=self.term_table.currentRow()
        if i>=0:
            del self.terms[i]
            self._draw_terms()

    def run(self, action, completed):
        if self.task:
            return
        self.tabs.setEnabled(False)
        self.busy_bar.show()
        self.status.setText(ui('Проверка файлов и расчёт…'))
        self.task=Task(action,self)
        task=self.task
        outcome={}
        def finish():
            self.done(task)
            if 'value' in outcome:
                try:
                    completed(outcome['value'])
                except Exception as error:
                    self.status.setText(diagnostic(error))
            elif 'error' in outcome:
                self.status.setText(diagnostic(outcome['error']))
            if getattr(self,'_refresh_pending',False):self._refresh_pending=False;self.refresh()
        task.done.connect(lambda v:outcome.update(value=v),Qt.QueuedConnection)
        task.failed.connect(lambda e:outcome.update(error=e),Qt.QueuedConnection)
        task.finished.connect(finish,Qt.QueuedConnection)
        task.start()

    def done(self,task):
        if self.task is not task:
            return
        self.task=None
        self.tabs.setEnabled(True)
        self.busy_bar.hide()
        task.deleteLater()

    def revisions(self):
        return E.revisions(self.base,self.state)

    def _saved(self,_):
        self.refresh()
        self.status.setText(ui('Редакция сохранена.'))

    def edit_factor(self,i=None):
        if i is not None and i<0:
            return
        form=FactorForm(self,self.factor_rows[i] if i is not None else None)
        if form.exec():
            design=deepcopy(self.design)
            if i is None:
                design['factors'].append(form.result_value)
            else:
                design['factors'][i]=form.result_value
            expected=self.revisions()
            self.run(lambda:E.save_design(self.root,design,{},expected=expected),self._saved)

    def edit_cell(self,i=None):
        if i is not None and i<0:
            return
        form=AssignmentForm(self,self.design,cell=self.cell_rows[i] if i is not None else None)
        if form.exec():
            design=deepcopy(self.design)
            if i is None:
                design['cells'].append(form.result_value)
            else:
                design['cells'][i]=form.result_value
            expected=self.revisions()
            self.run(lambda:E.save_design(self.root,design,{},expected=expected),self._saved)

    def selected_project(self):
        i=self.projects.currentRow()
        if i<0:
            self.status.setText(ui('Выберите проект.'))
            return None
        return self.project_rows[i]

    def edit_member(self):
        member=self.selected_project()
        if not member:
            return
        form=AssignmentForm(self,self.design,member=member)
        if form.exec():
            change=form.result_value
            expected=self.revisions()
            def save():
                strata_path=change.pop('strata_path',None)
                if strata_path:
                    proof=E.M.capture(self.root,strata_path)
                    change.update(strata=E.read_strata(E.M.checked(self.root,proof)),strata_evidence=proof)
                return E.save_design(self.root,self.design,{member['project_id']:change},expected=expected)
            self.run(save,self._saved)

    def candidate(self,pid):
        if not getattr(self,'_candidates',{}).get(pid):return None
        folder=_local(self.base['projects'][pid]['directory'])/'dataset_runs'
        index=folder/'latest-dataset.json'
        return index

    def binding_ref(self,pid):
        refs=self.state['bindings'].get(pid,[])
        chosen=self.binding_selection.get(pid)
        return next((r for r in refs if r['id']==chosen),refs[-1] if refs else None)

    def pick_revision(self):
        p=self.selected_project()
        if not p:
            return
        pid=p['project_id']
        refs=self.state['bindings'].get(pid,[])
        if not refs:
            self.status.setText(ui('У проекта пока нет численной сводки.'))
            return
        form=Form(ui('Редакции сводки · ')+p['label'],self)
        options=[(ui('Последняя привязанная · черновик'),None)]
        for ref in reversed(refs):
            name=ui('{0} · {1} сцен · {2} сценариев · QC {3}', (ref['id'][:12]), (ref['scenes']), (ref['scenario_count']), (ref['cohort_id'][:8]))
            options.append((name,ref['id']))
        selector=combo(options)
        select(selector,self.binding_selection.get(pid))
        form.form.addRow(ui('Использовать в черновике'),selector)
        form.value=selector.currentData
        form.finish()
        if form.exec():
            self.binding_selection[pid]=form.result_value
            self.refresh()

    def offer_dataset(self,root):
        """Entry from a completed Dataset window. The user still confirms its assignment."""
        self.tabs.setCurrentIndex(1)
        from .analysis_dataset import read_snapshot
        def propose():
            _,value=read_snapshot(root,verify=False)
            pid=value['project_id']
            alias=self.state['aliases'].get(pid)
            return E.load(self.root,alias,B.ALIAS)['registered_project_id'] if alias else pid
        def show(pid):
            self.offered_dataset=Path(root)
            i=next((i for i,row in enumerate(self.project_rows) if row['project_id']==pid),None)
            if i is None:
                self.status.setText(ui('Выберите образец для сводки и подтвердите связь UUID.'))
            else:
                self.projects.selectRow(i)
                self.bind()
        self.run(propose,show)

    def bind(self):
        member=self.selected_project()
        if not member:
            return
        offered=getattr(self,'offered_dataset',None)
        self.offered_dataset=None
        form=BindForm(self,member,offered or self.candidate(member['project_id']))
        if form.exec():
            v=form.result_value
            expected=self.revisions()
            def confirm(proof):
                require(proof['environment']==member['environment'],'COMPARISON_ENVIRONMENT',ui('Различаются REAL и SYN.'))
                question=(ui('{0} · {1}\nUUID проекта {2}\nUUID сводки {3}\n{4} сцен · {5} единиц · {6} сценариев\nQC {7}.\nDataset {8}\n\nПривязать эту редакцию?',
                              (member['label']), (member['biological_unit_id']), (member['project_id']), (proof['project_id']), (proof['scenes']), (proof['units']), (proof['scenarios']), (ui('подтверждён') if proof['qc'] else ui('не подтверждён')), (proof['sources']['dataset']['id'])))
                if QMessageBox.question(self,ui('Подтверждение численной сводки'),question,
                        QMessageBox.Yes|QMessageBox.Cancel,QMessageBox.Cancel)==QMessageBox.Yes:
                    self.run(lambda:B.bind(self.root,member['project_id'],v['dataset'],expected=expected,
                            scenarios=v['scenarios'],publication=v['publication'],axes_path=v['axes'],author=v['author'],
                            reason=v['reason'],original_project=v['project'],reviewed_sources=proof['sources']),self._saved)
            self.run(lambda:B.inspect(v['dataset'],v['scenarios'],v['publication']),confirm)

    def evidence(self):
        member=self.selected_project()
        ref=self.binding_ref(member['project_id']) if member else None
        if not ref:
            self.status.setText(ui('Численная сводка ещё не привязана.'))
            return
        def load():
            _,binding=B.open_binding(self.root,ref)
            alias=self.state['aliases'].get(binding['source_project_id'])
            proof=E.load(self.root,alias,B.ALIAS) if alias else None
            return binding,proof
        def show(result):
            binding,proof=result
            window=QDialog(self)
            window.setWindowTitle(ui('Доказательства · ')+member['label'])
            window.resize(830,610)
            layout=QVBoxLayout(window)
            status=QLabel(ui('UUID проекта {0}\nUUID сводки {1}\nПоколение {2}\nQC {3}', (binding['project_id']), (binding['source_project_id']), (binding['generation']), (binding['cohort_id'])))
            status.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(status)
            if proof:
                note=QLabel(ui('Сверено {0} адресов. {1}\n{2}', (len(proof['addresses'])), (proof['reason']), (proof['author'])))
                note.setWordWrap(True)
                layout.addWidget(note)
            sources=table((ui('Численный источник'),'ID',ui('SHA коммита')))
            populate(sources,[(k,v['id'],v['commit']['sha256']) for k,v in binding['sources'].items()])
            layout.addWidget(sources)
            coverage=table((ui('Диагностика'),ui('Канал'),ui('Готово'),ui('Ожидается'),ui('Статус'),ui('Причина')))
            populate(coverage,[(r.get('kind'),r.get('target'),r.get('ready'),r.get('expected'),r.get('state'),
                                r.get('reason') or r.get('scope'))
                               for r in binding['readiness']['EVIDENCE_READINESS']])
            layout.addWidget(coverage)
            window.exec()
        self.run(load,show)

    def open_source(self):
        p=self.selected_project()
        binding=self.binding_ref(p['project_id']) if p else None
        presentations=binding.get('presentations',[]) if binding else []
        if presentations:
            ref=presentations[-1]
            path=_local(ref['locator'])
            def verified():
                from .analysis_scenario_report import read_publication
                from .analysis_contracts import file_hash
                require(file_hash(path/'publication.json')==ref['manifest']['sha256'],
                        'COMPARISON_PUBLICATION_PARENT',ui('Изменена исходная публикация.'))
                manifest=read(path/'publication.json')
                if manifest.get('run_id'):
                    read_publication(path)
                else:
                    from .analysis_dataset_report import read_publication as dataset
                    dataset(path)
                return path/manifest['HTML']
            self.run(verified,lambda file:QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))))
        else:
            self.status.setText(ui('Для выбранной сводки пока отсутствует привязанная публикация.'))

    def new_profile(self):
        form=ProfileForm(self)
        if form.exec():
            args=form.result_value
            expected=self.revisions()
            def create():
                value={k:v for k,v in args.items() if k not in ('label','frame_path','frame_kind','calibration_path')}
                if args['frame_path']:
                    value['frame']=dict(scope=args['frame_kind'],evidence=E.M.capture(self.root,args['frame_path']))
                if args['calibration_path']:
                    value['raw_calibration']=read(args['calibration_path'])
                return E.save_profile(self.root,value,expected=expected,label=args['label'])
            def saved(result):
                self._saved(result)
                select(self.profiles,result[0]['id'])
            self.run(create,saved)

    def request(self):
        values=dict(metric=self.metric_box.currentData(),target=self.channel.currentData(),domain=self.domain.currentData(),
                    count_rule=self.count.currentData(),depth=self.depth.currentData(),cohort=self.cohort.currentData(),
                    filter=self.mask_filter.currentData() if self.scenario.currentData() is None else 'ALL_IDS',
                    scenario=self.scenario.currentData(),family=self.family.currentData())
        profile_id=self.profiles.currentData()
        terms=deepcopy(self.terms)
        env=self.env.currentData()
        selected={p['project_id'] for p in self.project_rows if not p['archived'] and p['environment']==env
                  and any(M.matches(t,p['values']) for t in terms)}
        bindings={pid:ref for pid,ref in self.binding_selection.items() if ref and pid in selected}
        return dict(query=values,terms=terms,operation=self.operation.currentData(),environment=env,bindings=bindings,
                    reference=next((t['term_id'] for t in terms if t['coefficient']==-1),None)),profile_id

    def _calculate(self,freeze):
        req,profile_id=self.request()
        base,state=self.base,self.state
        expected=E.revisions(base,state)
        def compute():
            from .experiment_measurement import load_profile
            req['normalization']=(load_profile(self.root,state['profiles'][profile_id])
                                  if profile_id in state['profiles'] else dict(mode=profile_id or 'AS_PROCESSED'))
            if freeze:
                return E.freeze(self.root,req,expected=expected)
            value=M.compare(self.root,base,state,req)[1]
            live_base=E.M.read(self.root)
            require(E.revisions(live_base,E.read_registry(self.root,live_base))==expected,
                    'COMPARISON_STALE',ui('Состав изменился во время расчёта. Обновите сравнение.'))
            return value
        self.run(compute,self.show_result)

    def preview(self):
        self._calculate(False)

    def freeze(self):
        self._calculate(True)

    def labels(self):
        return {k:v['label'] for k,v in self.members.items()}

    def show_result(self,value,labels=None):
        from .experiment_question import Prepared
        if isinstance(value,Prepared):
            self.question_page.display_result(value,frozen=True,labels=labels or self.labels())
            self.tabs.setCurrentWidget(self.question_page);return
        self.result=value
        self.result_labels=labels if labels is not None else self.labels()
        labels=self.result_labels
        image=R.qt_plot(value,labels)
        if image is not None:
            self.output.document().addResource(QTextDocument.ImageResource,QUrl('points.png'),image)
        self.output.setHtml(R.presentation(value,labels,plot_reference='points.png' if image is not None else None))
        label=ui('Оценка {0:.7g}', (value['estimate'])) if value['estimate'] is not None else ui('Контраст недоступен')
        self.status.setText(label+' · '+value['comparability_status']+' · '+value['inference_status'])
        self.refresh()

    def export(self):
        if self.result is None:
            self.status.setText(ui('Сначала рассчитайте сравнение.'))
            return
        out=QFileDialog.getExistingDirectory(self,ui('Куда сохранить HTML и PDF'))
        if out:
            value,labels=self.result,self.result_labels
            self.run(lambda:R.publish(out,value,labels=labels),
                     lambda p:self.status.setText(ui('Отчёт сохранён · ')+str(p)))

    def open_history(self):
        i=self.history.currentRow()
        if i>=0:
            ref=self.history_rows[i]
            def load():
                value=E.load_snapshot(self.root,ref)
                if value['schema']==E.SNAPSHOT_V2:
                    from .experiment_question import load as current
                    return current(self.root,ref)
                return value
            self.run(load,self.show_result)

    def open_offline(self):
        path=QFileDialog.getExistingDirectory(self,ui('Автономный отчёт сравнения'))
        if path:
            self.run(lambda:R.read_publication(path),lambda pair:self.show_result(pair[0],pair[1]['labels']))

    def closeEvent(self,event):
        if self.task or self.question_page.task:
            self.status.setText(ui('Дождитесь окончания сохранения.'))
            event.ignore()
        else:
            event.accept()

    def reject(self):
        if not self.task and not self.question_page.task:
            super().reject()

    def busy(self):
        return self.task is not None or self.question_page.task is not None
