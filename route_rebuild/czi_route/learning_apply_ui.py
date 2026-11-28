"""Choose live project membership and a frozen assembly; never chooses GT scores."""

from .ui_text import ui, diagnostic
from pathlib import Path
from PySide6.QtCore import Qt,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from PySide6 import QtWidgets
from .qt_text import QDialog, QFormLayout, QLabel, QListWidget, QListWidgetItem, QCheckBox, QLineEdit, QPushButton, QSpinBox, QComboBox, QFileDialog, QMessageBox
from .remote_contracts import read_json,require
from .adaptive_ui import Task
from . import experiment_manager as E,learning_run as R,learning_apply as A


class ApplicationDialog(QDialog):
    started=Signal(object)
    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root);self.plan=R.plan(root);self.task=None;self.result=None
        self.experiment=Path(read_json(self.root/'origin.json')['experiment']);self.value=E.read(self.experiment)
        self.setWindowTitle(ui('Применить готовые модели к проектам'));self.resize(880,650)
        layout=QVBoxLayout(self);note=QLabel(ui('Модели уже получены и закреплены. Новое обучение не запускается.\nВыберите проекты: все сцены и недостающие результаты останутся в составе отчёта.'));note.setWordWrap(True);layout.addWidget(note)
        self.projects=QListWidget();layout.addWidget(self.projects,1)
        current={s['project_id'] for s in self.plan['sources']}
        for pid,p in self.value['projects'].items():
            if p['archived'] or p['environment']!=self.plan['data_environment']:continue
            row=QListWidgetItem(p['biological_unit_id']+' · '+p['title']);row.setData(Qt.UserRole,pid);row.setFlags(row.flags()|Qt.ItemIsUserCheckable)
            row.setCheckState(Qt.Checked if pid in current else Qt.Unchecked);self.projects.addItem(row)
        form=QFormLayout();layout.addLayout(form)
        self.common=QComboBox();self.common.addItem(ui('Локальные модели этого запуска'),None)
        registered=read_json(self.root/'registered-models.json') if (self.root/'registered-models.json').exists() else {}
        for key,row in self.value['common_sets'].items():
            if row['models']==registered:self.common.addItem(row['title']+' · '+key[:12],key)
        form.addRow(ui('Назначение комплекта'),self.common)
        self.xy_only=QCheckBox(ui('Только независимые XY-маски · без подсчёта 3D объектов'))
        self.assembly=QLineEdit();line=QHBoxLayout();line.addWidget(self.assembly);choose=QPushButton(ui('Выбрать комплект…'));choose.clicked.connect(self.pick);line.addWidget(choose)
        if self.plan['route']=='XY':form.addRow(self.xy_only);form.addRow(ui('Замороженная сборка'),line)
        if self.plan['data_environment']=='SYNTHETIC':self.assembly.setPlaceholderText(ui('По умолчанию SYN G0 · это не TRAIN-подбор'))
        self.sidecar=QLineEdit('/home/ivan/Projects/czi-route-rebuild-20261028/environments/useg-017-py312-v1/bin/python')
        self.place=QComboBox();self.place.addItem(ui('Этот компьютер'),'LOCAL')
        if (self.root/'remote-launch.json').exists():self.place.addItem(ui('Исходный сервер · те же полученные модели'),'REMOTE')
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24)
        form.addRow(ui('Где выполнять'),self.place);form.addRow(ui('Среда uSegment3D на этом компьютере'),self.sidecar);form.addRow(ui('Лимит, часов'),self.hours)
        self.preview=QLabel();self.preview.setWordWrap(True);layout.addWidget(self.preview)
        buttons=QHBoxLayout();layout.addLayout(buttons);self.go=QPushButton(ui('Закрепить и обработать проекты'));self.go.clicked.connect(self.start);buttons.addWidget(self.go)
        self.close_button=QPushButton(ui('Закрыть'));self.close_button.clicked.connect(self.reject);buttons.addWidget(self.close_button)
        self.projects.itemChanged.connect(self.update_preview);self.xy_only.toggled.connect(self.update_preview);self.assembly.textChanged.connect(self.update_preview);self.common.currentIndexChanged.connect(self.common_changed);self.update_preview()
        for b in self.findChildren(QtWidgets.QPushButton):b.setAutoDefault(False)

    def ids(self):return [self.projects.item(i).data(Qt.UserRole) for i in range(self.projects.count()) if self.projects.item(i).checkState()==Qt.Checked]
    def common_changed(self,*_):
        enabled=self.common.currentData() is None
        if not enabled:self.xy_only.setChecked(False)
        self.xy_only.setEnabled(enabled);self.assembly.setEnabled(enabled);self.update_preview()
    def pick(self):
        path=QFileDialog.getOpenFileName(self,ui('Замороженный комплект сборки'),filter=ui('Все файлы (*)'))[0]
        if path:self.assembly.setText(path)
    def update_preview(self,*_):
        try:
            require(self.ids(),'LEARNING_APPLICATION_SCOPE',ui('Отметьте проекты.'))
            estimate=A.estimate(self.experiment,self.ids(),self.plan['targets'])
            self.preview.setText(ui('Сцен/каналов: ')+str(estimate['expected_units'])+ui(' · недостающих входов: ')+str(estimate['blocked_inputs'])+ui('\nОценка дополнительного диска с запасом: ')+f"{estimate['conservative_bytes']/1024**3:.2f}"+ui(' GiB. CHECK с готовой объёмной GT оценивается отдельно и не меняет сборку.'))
            ready=self.common.currentData() or self.plan['route']!='XY' or self.xy_only.isChecked() or bool(self.assembly.text().strip()) or self.plan['data_environment']=='SYNTHETIC'
            self.go.setEnabled(ready and self.task is None)
        except Exception as error:self.preview.setText(diagnostic(error));self.go.setEnabled(False)
    def start(self):
        ids=self.ids();path=self.assembly.text().strip();xy_only=self.xy_only.isChecked();hours=self.hours.value();python=self.sidecar.text();place=self.place.currentData();common_set_id=self.common.currentData()
        self.go.setEnabled(False);self.close_button.setEnabled(False);self.projects.setEnabled(False);self.preview.setText(ui('Проверяются модели, привязки W и диск. Закрепляется полный состав сцен…'))
        def work():
            authority=None
            if path and not xy_only:
                from .learning_assembly import from_selected_set,validate_authority
                value=read_json(path)
                authority=validate_authority(value) if value.get('schema')=='compass.experiment-assembly/1' else from_selected_set(self.experiment,path,list(self.value['projects']))
            app=A.create(self.root,self.experiment,ids,assembly=authority,maximum_seconds=hours*3600,useg_python=python,xy_only=xy_only,common_set_id=common_set_id)
            from .learning_jobs import launch_apply
            configuration=read_json(self.root/'remote-launch.json')['configuration_file'] if place=='REMOTE' else None
            launch_apply(self.root,remote_configuration=configuration);return app
        task=Task(work,self);self.task=task;task.done.connect(self.received_result);task.failed.connect(self.failed);task.finished.connect(lambda:self.finished(task));task.start()
    def received_result(self,value):self.result=value;self.started.emit(value)
    def failed(self,error):self.preview.setText(diagnostic(error));QMessageBox.warning(self,ui('Применение не запущено'),diagnostic(error))
    def finished(self,task):
        self.task=None;task.deleteLater();self.close_button.setEnabled(True);self.projects.setEnabled(True)
        if self.result is not None:self.accept()
        else:self.update_preview()
    def reject(self):
        if self.task and self.task.isRunning():return
        super().reject()
    def closeEvent(self,event):
        if self.task and self.task.isRunning():event.ignore();return
        super().closeEvent(event)
