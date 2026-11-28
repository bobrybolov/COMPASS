"""Freeze an already chosen P09 profile and explicit owner reference declarations."""

from .ui_text import ui
from pathlib import Path
from PySide6.QtWidgets import QVBoxLayout, QDialogButtonBox
from .qt_text import QDialog, QLabel, QCheckBox, QFileDialog
from .core import TARGETS,atomic_json,file_hash
from .remote_contracts import read_json,require,digest
from .real_training_data import input_manifest,checked_file

def confirm_project_facts(parent,error):
    """Only facts unavailable in persisted data; no numerical settings or files."""
    if getattr(error,'code',None)!='ADAPTIVE_PROJECT_FACTS_REQUIRED':return None
    details=error.details;dialog=QDialog(parent);dialog.setWindowTitle(ui('Сведения о двух TRAIN'));layout=QVBoxLayout(dialog)
    text=QLabel(ui('COMPASS автоматически рассчитает и закрепит настройки по двум TRAIN текущего проекта. В прежних данных не зафиксированы перечисленные сведения. Подтвердите их, если они верны; значения масок и review-флаги останутся прежними.'));text.setWordWrap(True);layout.addWidget(text)
    boxes={}
    if details['nonoverlapping']:
        boxes['groups']=QCheckBox(ui('Два TRAIN — неперекрывающиеся области съёмки'));layout.addWidget(boxes['groups'])
    for row in details['incomplete']:
        name={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}[row['target']]
        box=QCheckBox(row['scene']+' · '+name+ui(' · GT всего выбранного Z-окна завершён'));boxes[row['id']]=box;layout.addWidget(box)
    buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.button(QDialogButtonBox.Save).setText(ui('Сохранить сведения и продолжить'))
    buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
    def update():buttons.button(QDialogButtonBox.Save).setEnabled(all(b.isChecked() for b in boxes.values()))
    for box in boxes.values():box.toggled.connect(update)
    update()
    if dialog.exec()!=QDialog.Accepted:return None
    return dict(nonoverlapping=True,complete_tasks=[r['id'] for r in details['incomplete']])

def freeze(input_path,route_path,destination,*,complete_tasks,nonoverlapping):
    path=Path(input_path).resolve();inputs=input_manifest(path,verify_files=False);route=read_json(route_path)
    require(route.get('schema')=='compass.project-route-profiles/1' and route.get('frozen_before_CHECK') is True and set(route.get('targets',{}))==set(TARGETS),'ADAPTIVE_PROFILE_NOT_FROZEN',ui('Нужен заранее выбранный P09-профиль трёх каналов, без CHECK-подбора.'))
    require(nonoverlapping is True,'TRAIN_GROUP_GEOMETRY_UNESTABLISHED',ui('Должна быть установлена неперекрывающаяся группировка двух TRAIN.'))
    complete={};groups=[]
    for source in inputs['sources']:
        groups.append(dict(scene_key=source['scene_key'],W_sha256=source['W']['sha256']))
        for target in TARGETS:
            row=source['targets'][target];task=row['task'];current=read_json(checked_file(path.parent,row['current']))
            if not all(current['reviewed']):
                require(task['id'] in complete_tasks,'INSUFFICIENT_INNER_VALIDATION_SUPPORT',ui('Нужно явно подтвердить полноту acquired-core reference каждого TRAIN/канала.'))
                complete[task['id']]=dict(snapshot_sha256=row['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED')
    value=dict(schema='compass.adaptive-validation-profile/1',frozen_before_baseline=True,source_role='TRAIN',CHECK_used=False,targets=route['targets'],
        source_route_profiles_sha256=file_hash(Path(route_path)),complete_references=complete,
        group_partition=dict(kind='TWO_NONOVERLAPPING_TRAIN_ACQUISITIONS',authority='OWNER_DECLARED',groups=groups,spatial_overlap_numerically_verified=False),
        scientific_qualification=False)
    atomic_json(Path(destination),value);return value

def create_profile(input_path,parent=None):
    inputs=input_manifest(input_path,verify_files=False)
    route_path,_=QFileDialog.getOpenFileName(parent,ui('Заранее выбранный P09-профиль всех трёх каналов'),'','JSON (*.json)')
    if not route_path:return None
    dialog=QDialog(parent);dialog.setWindowTitle(ui('Закрепить внутреннюю 3D-проверку TRAIN'));layout=QVBoxLayout(dialog)
    note=QLabel(ui('Используется выбранный профиль P09. Здесь фиксируются сведения владельца о разделении TRAIN и полноте GT; программа не выводит их из нулей маски. CHECK не участвует.'));note.setWordWrap(True);layout.addWidget(note)
    groups=QCheckBox(ui('Два TRAIN являются разными неперекрывающимися acquired-областями'));layout.addWidget(groups);boxes={}
    for source in inputs['sources']:
        for target,row in source['targets'].items():
            current=read_json(checked_file(Path(input_path).resolve().parent,row['current']))
            if not all(current['reviewed']):
                box=QCheckBox(source.get('scene_name',source['scene_key'])+' · '+target+ui(' · GT полного acquired core завершён'));boxes[row['task']['id']]=box;layout.addWidget(box)
    buttons=QDialogButtonBox(QDialogButtonBox.Save|QDialogButtonBox.Cancel);buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
    def update():buttons.button(QDialogButtonBox.Save).setEnabled(groups.isChecked() and all(b.isChecked() for b in boxes.values()))
    groups.toggled.connect(update)
    for box in boxes.values():box.toggled.connect(update)
    update()
    if dialog.exec()!=QDialog.Accepted:return None
    dest,_=QFileDialog.getSaveFileName(parent,ui('Отдельный frozen-профиль'),'adaptive-validation-profile.json','JSON (*.json)')
    if not dest:return None
    freeze(input_path,route_path,dest,complete_tasks=set(boxes),nonoverlapping=True);return dest
