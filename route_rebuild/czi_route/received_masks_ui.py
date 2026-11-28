"""Verified local mask cache viewer. No project writer and no new inference."""

from .ui_text import ui
from pathlib import Path
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage,QPixmap
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSlider
from .qt_text import QDialog, QLabel, QComboBox
from .core import file_hash
from .remote_contracts import read_json,require
from .application_outputs import read_stack

class ReceivedMasksDialog(QDialog):
    def __init__(self,acceptance,parent=None,*,root=None):
        super().__init__(parent);self.setWindowTitle(ui('COMPASS · Принятые 3D-маски · только просмотр'));self.resize(780,720);self.value=acceptance;self.labels=None;self.root=Path(root or acceptance['directory']).resolve()
        layout=QVBoxLayout(self);self.choose=QComboBox();layout.addWidget(self.choose)
        for row in acceptance['predictions']:self.choose.addItem(row['scene_id']+' · '+str(row['target'])+' · '+row['result'],row)
        self.note=QLabel(ui('Цвета обозначают instance ID. Показаны принятые маски на acquired-core сетке; интенсивность исходного изображения здесь не отображается.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        self.image=QLabel();self.image.setAlignment(Qt.AlignCenter);self.image.setMinimumSize(300,300);layout.addWidget(self.image,1)
        self.z=QSlider(Qt.Horizontal);layout.addWidget(self.z);self.position=QLabel();layout.addWidget(self.position)
        self.choose.currentIndexChanged.connect(self.load);self.z.valueChanged.connect(self.render);self.load()
    def load(self,*_):
        row=self.choose.currentData()
        if not row:return
        from .remote_receive import safe_path
        manifest_file=safe_path(self.root,row['manifest_file']);core=safe_path(self.root,row['core_file']);require(file_hash(manifest_file)==row['manifest_sha256'],'PREDICTION_INTEGRITY',ui('Изменился manifest масок.'));manifest=read_json(manifest_file);require(file_hash(core)==manifest['files']['labels_core.ome.tif'],'PREDICTION_INTEGRITY',ui('Принятая маска изменена.'))
        grid=row['grid'];shape=(len(grid['core_source_z']),*grid['shape_yx']);self.labels=read_stack(core,shape,np.uint32,grid,grid['core_source_z']);self.z.setRange(0,len(self.labels)-1);self.z.setValue(len(self.labels)//2);self.render()
    def render(self,*_):
        if self.labels is None:return
        row=self.choose.currentData();grid=row['grid'];i=self.z.value();labels=self.labels[i];ids=labels.astype(np.uint64)
        rgb=np.stack([((ids*67)%211+44)*(ids>0),((ids*131)%211+44)*(ids>0),((ids*193)%211+44)*(ids>0)],axis=-1).astype(np.uint8)
        image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],3*rgb.shape[1],QImage.Format_RGB888).copy();self.image.setPixmap(QPixmap.fromImage(image).scaled(self.image.size(),Qt.KeepAspectRatio,Qt.FastTransformation))
        self.position.setText('Source Z '+str(grid['core_source_z'][i])+' · '+str(i+1)+' / '+str(len(self.labels))+' · pitch Z '+str(grid['spacing_zyx_um'][0])+ui(' мкм · координаты из manifest'))
    def resizeEvent(self,event):super().resizeEvent(event);self.render()
