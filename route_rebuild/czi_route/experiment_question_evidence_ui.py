"""Inputs and drill-down views for the frozen D08 question."""

from .ui_text import ui, diagnostic
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialogButtonBox, QHBoxLayout, QVBoxLayout
from .qt_text import QCheckBox, QDialog, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton

from . import experiment_question_evidence as Evidence
from .analysis_contracts import RouteError
from .core import TARGETS
from .route_layout import fit_available,guard_form_wheels


class Settings(QDialog):
    def __init__(self,parent,initial,base,state,environment,target):
        from .experiment_question_ui import choose,combo
        from .experiment_fluorometry_protocol import REPORT
        super().__init__(parent)
        self.setWindowTitle(ui('Условия сравнения'))
        outer=QVBoxLayout(self)
        form=QFormLayout()
        outer.addLayout(form)
        self.title=QLineEdit(initial.get('title',''))
        self.title.setObjectName('questionEvidenceTitle')
        form.addRow(ui('Название вопроса'),self.title)
        self.family=QLineEdit(initial.get('acquisition_family') or '')
        self.family.setPlaceholderText(ui('Все режимы. Можно вставить ID семейства из паспорта RAW.'))
        self.family.setEnabled('/' not in target)
        form.addRow(ui('Съёмка основного показателя'),self.family)
        self.releases={}
        rows=Evidence.Catalog.index(base)['releases']
        for t,channel in zip(TARGETS,('AF488','AF647','DAPI')):
            picker=combo([(ui('Любой совместимый выпуск'),None),*[
                (r['title']+' · '+r['id'][:10],r['id']) for r in rows.values()
                if r['environment']==environment and r['target']==t]])
            key=initial.get('releases',{}).get(t)
            if key:choose(picker,key)
            form.addRow(channel,picker)
            self.releases[t]=picker
        self.check=QCheckBox(ui('Требовать действующий независимый CHECK для показателей по маскам'))
        self.check.setObjectName('questionRequireCheck')
        self.check.setChecked(initial.get('require_check',False))
        outer.addWidget(self.check)
        reports=state.get('fluorometry',{})
        scales={'DIRECT':ui('Один режим'),'AFFINE':ui('Приведённая шкала'),'WITHIN_FIELD':ui('Цель / опора'),
                'TECHNICAL':ui('Контраст объектов'),'NATIVE_DESCRIPTIVE':ui('RAW по режимам')}
        self.raw=combo([(ui('Без приложения флуориметрии'),None),*[
            (ui('{0} · {1} · {2}', (scales.get(r.get('scale'), 'Закреплённый отчёт')), (r['target']), (r['id'][:12])),r['id'])
            for r in reports.values() if r['schema']==REPORT and r['environment']==environment]])
        self.raw.setObjectName('questionFluorometryReport')
        if initial.get('fluorometry'):choose(self.raw,initial['fluorometry'])
        form.addRow(ui('Флуориметрия'),self.raw)
        self.feedback=QLabel()
        self.feedback.setWordWrap(True)
        outer.addWidget(self.feedback)
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setObjectName('questionEvidenceAccept')
        buttons.button(QDialogButtonBox.Ok).setText(ui('Применить к вопросу'))
        buttons.button(QDialogButtonBox.Cancel).setText(ui('Отмена'))
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        guard_form_wheels(self)
        fit_available(self,760,470)

    def apply(self):
        try:
            self.result_value=Evidence.selection(dict(title=self.title.text().strip(),
                acquisition_family=(self.family.text().strip() or None) if self.family.isEnabled() else None,
                releases={t:p.currentData() for t,p in self.releases.items() if p.currentData()},
                require_check=self.check.isChecked(),fluorometry=self.raw.currentData()))
            self.accept()
        except RouteError as error:
            self.feedback.setText(diagnostic(error))


class Fields(QDialog):
    def __init__(self,parent,view):
        from .experiment_question_ui import table,fill
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.view=view
        self.task=None
        self.viewer=None
        self.setWindowTitle(ui('Поля исходной сводки'))
        outer=QVBoxLayout(self)
        caption=QLabel(ui('{0} · {1} · {2} · сводка {3}', (view['source']['biological_unit_id']), (view['query']['metric']), (view['query']['target']), (view['binding_id'])))
        caption.setWordWrap(True)
        outer.addWidget(caption)
        self.fields=table([ui('Поле'),ui('Без нормировки'),ui('Числитель'),ui('Знаменатель'),ui('V наблюд., мкм³'),ui('Ед.'),ui('Состояние'),ui('Причина')])
        self.fields.setObjectName('questionSourceFields')
        outer.addWidget(self.fields,1)
        cols=('scene_id','value','numerator','denominator','observed_volume_um3','unit','state','reason')
        fill(self.fields,[tuple(row.get(k) for k in cols) for row in view['fields']])
        self.detail=QPlainTextEdit()
        self.detail.setObjectName('questionFieldProof')
        self.detail.setReadOnly(True)
        outer.addWidget(self.detail,1)
        bar=QHBoxLayout()
        outer.addLayout(bar)
        self.open_mask=QPushButton(ui('Маски и область в Analysis…'))
        self.open_mask.setEnabled(False)
        bar.addWidget(self.open_mask)
        self.open_supports=QPushButton(ui('Пять опор, якоря и доноры…'))
        self.open_supports.setObjectName('questionOpenFiveSupports')
        self.open_supports.setEnabled(False)
        bar.addWidget(self.open_supports)
        self.note=QLabel(ui('Выберите поле для просмотра адреса, CORE и состава QC.'))
        self.note.setWordWrap(True)
        bar.addWidget(self.note,1)
        close_button=QPushButton(ui('Закрыть'))
        close_button.setObjectName('questionFieldsClose')
        close_button.clicked.connect(self.close)
        bar.addWidget(close_button)
        self.open_mask.clicked.connect(self.inspect)
        self.open_supports.clicked.connect(lambda:self.inspect(five=True))
        self.fields.currentCellChanged.connect(self.select_field)
        self.fields.cellDoubleClicked.connect(self.inspect)
        fit_available(self,1210,700)

    def select_field(self,i,*_,report=True):
        row=self.view['fields'][i] if 0<=i<len(self.view['fields']) else None
        self.detail.setPlainText(json.dumps(dict(field=row,query=self.view['query'],proof=self.view['proof']),
                                            ensure_ascii=False,indent=2))
        self.open_mask.setEnabled(row is not None and bool(row['supports']) and self.task is None)
        self.open_supports.setEnabled(row is not None and any(row['source_units']) and self.task is None)
        if row and report:
            self.note.setText(ui('Поле ')+row['scene_id']+ui(' · исходная сводка ')+self.view['binding_id'][:12])

    def inspect(self,*_,five=False):
        from .experiment_question_ui import Work
        from .analysis_viewer import AnalysisInspector
        i=self.fields.currentRow()
        if self.task or not 0<=i<len(self.view['fields']):
            return
        row=self.view['fields'][i]
        task=Work(lambda boundary,progress:
                  Evidence.inspect_supports(self.view,row,cancel=self.task.cancel) if five else
                  Evidence.inspect_field(self.view,row,boundary=boundary),self)
        self.task=task
        self.open_mask.setEnabled(False)
        self.open_supports.setEnabled(False)
        self.note.setText(ui('Проверяются исходное поколение, координаты и контрольные суммы…'))
        def ready(data):
            self.viewer=self.support_view(*data) if five else AnalysisInspector(data,self)
            self.viewer.show()
            self.note.setText(ui('Пять опор исходного поля открыты.') if five else ui('Исходный Analysis открыт.'))
        def finish():
            self.task=None
            self.select_field(self.fields.currentRow(),report=False)
            task.deleteLater()
        task.result.connect(ready)
        task.failed.connect(lambda error:self.note.setText(diagnostic(error)))
        task.finished.connect(finish)
        task.start()

    def support_view(self,source,field):
        from .analysis_input_ui import InputDialog

        dialog=InputDialog(self)
        dialog.add_source(source)
        pane=dialog.field_pane
        binding=field.result['binding']
        query=self.view['query']
        for widget,value in ((pane.group,binding['analysis_group']),(pane.cohort,query['cohort']),
                             (pane.scene,binding['scene_id']),(pane.target_profile,query['filter']),
                             (pane.donor_profile,query['filter'])):
            widget.setCurrentIndex(widget.findData(value))
        pane.accept(field)
        pane.grid.selectRow(0)
        dialog.tabs.setCurrentWidget(pane)
        return dialog

    def closeEvent(self,event):
        if self.task:
            self.task.cancel.set()
            event.ignore()
        else:
            super().closeEvent(event)
