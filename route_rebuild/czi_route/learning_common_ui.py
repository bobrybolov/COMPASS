"""Publish D11 common models only with explicit immutable shared conditions."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QDialogButtonBox
from .qt_text import QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QFileDialog, QMessageBox, QComboBox, QListWidget, QListWidgetItem
from .core import TARGETS
from .learning_ui import NAMES
from .adaptive_ui import Task
from . import experiment_manager as E
from .learning_models import common
from .remote_contracts import require,read_json


class CommonDialog(QDialog):
    def __init__(self,experiment,models,parent=None,*,project_ids=None):
        super().__init__(parent);self.experiment=Path(experiment);self.models=models;self.task=None;self.result=None;self.setWindowTitle(ui('Общий измерительный комплект эксперимента'));self.resize(940,640)
        layout=QVBoxLayout(self);intro=QLabel(ui('Закрепить одни поканальные веса для выбранных проектов.\nПрограмма сама собирает точные условия подготовки и применения из текущих проектов и моделей. Если условия различаются или неизвестны, общий комплект не публикуется.'));intro.setWordWrap(True);layout.addWidget(intro)
        form=QFormLayout();layout.addLayout(form);self.value=E.read(self.experiment);self.model_boxes={}
        for t in TARGETS:
            box=QComboBox();box.addItem(ui('Выберите готовую модель'),None)
            for mid,m in self.value['models'].items():
                if m['target']==t and m['status']=='FINAL_MODEL_READY':box.addItem(m['route']+' · '+join_text(', ', (m['trained_biological_units']))+' · '+mid[:12],mid)
            if models.get(t):box.setCurrentIndex(box.findData(models[t]))
            self.model_boxes[t]=box;form.addRow(NAMES[t],box)
        self.projects=QListWidget();self.projects.setMaximumHeight(120)
        for pid,p in self.value['projects'].items():
            if p['archived']:continue
            row=QListWidgetItem(p['biological_unit_id']+' · '+p['title']);row.setData(Qt.UserRole,pid);row.setFlags(row.flags()|Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked if project_ids is None or pid in project_ids else Qt.Unchecked);self.projects.addItem(row)
        form.addRow(ui('Разрешённые проекты'),self.projects)
        self.assembly=QLineEdit();line=QHBoxLayout();line.addWidget(self.assembly)
        choose=QPushButton(ui('Выбрать…'));choose.setAutoDefault(False);choose.clicked.connect(lambda:self.pick(self.assembly));line.addWidget(choose);form.addRow(ui('Замороженная сборка для XY'),line)
        self.assembly.setPlaceholderText(ui('Для SYN используется G0; для native 3D не требуется'))
        self.note=QLabel(ui('Исходные локальные модели и история сохраняются. Этот комплект не устанавливает биологическую квалификацию; полный D11 также требует готовых измерений и guard.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        self.buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel);self.buttons.accepted.connect(self.save);self.buttons.rejected.connect(self.reject);layout.addWidget(self.buttons)

    def pick(self,edit):
        path=QFileDialog.getOpenFileName(self,ui('Закреплённый контракт'),filter='JSON (*.json)')[0]
        if path:edit.setText(path)

    def save(self):
        if self.task:return
        path=self.assembly.text().strip();models={t:box.currentData() for t,box in self.model_boxes.items() if box.currentData()};project_ids=[self.projects.item(i).data(Qt.UserRole) for i in range(self.projects.count()) if self.projects.item(i).checkState()==Qt.Checked]
        self.buttons.setEnabled(False);self.note.setText(ui('Проверяются общая функция подготовки, модели и frozen условия…'))
        def work():
            from .learning_common import conditions
            authority=None
            if path:
                from .learning_assembly import from_selected_set,validate_authority
                value=read_json(path);ids=project_ids
                authority=validate_authority(value) if value.get('schema')=='compass.experiment-assembly/1' else from_selected_set(self.experiment,path,ids)
            require(project_ids,'LEARNING_COMMON_PROJECTS',ui('Выберите область применения.'))
            return common(self.experiment,models,conditions=conditions(self.experiment,models,assembly=authority,project_ids=project_ids))
        task=Task(work,self);self.task=task;task.done.connect(self.received_result);task.failed.connect(self.failed);task.finished.connect(lambda:self.finished(task));task.start()

    def received_result(self,value):self.result=value;self.common_id=value
    def failed(self,error):self.note.setText(diagnostic(error));QMessageBox.warning(self,ui('Общий комплект'),diagnostic(error))
    def finished(self,task):
        self.task=None;task.deleteLater();self.buttons.setEnabled(True)
        if self.result:self.accept()
    def reject(self):
        if self.task and self.task.isRunning():return
        super().reject()
    def closeEvent(self,event):
        if self.task and self.task.isRunning():event.ignore();return
        super().closeEvent(event)
