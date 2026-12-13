"""Read-only acquired XY/XZ/YZ using the existing physical SliceCanvas."""

from .learning_gui_support import language_bar,bounded_header,label as route_label,reason
from .ui_text import ui
from pathlib import Path
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage,QShortcut,QKeySequence
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSplitter, QApplication, QAbstractSpinBox
from PySide6 import QtWidgets
from .qt_text import source_text, QDialog, QLabel, QCheckBox, QSpinBox, QDoubleSpinBox, QPushButton, QWidget, QLineEdit
from .remote_contracts import require
from .xy_volume_canvas import SliceCanvas
from .learning_results import read_unit,metric_value
from .learning_data import arrays


def _gt_edges(plane):
    """Four-neighbour inner outlines, including boundaries between distinct IDs."""
    padded=np.pad(plane,1,mode='constant')
    return (plane!=0) & ((plane!=padded[:-2,1:-1]) | (plane!=padded[2:,1:-1]) |
                         (plane!=padded[1:-1,:-2]) | (plane!=padded[1:-1,2:]))


def load_rows(root,rows):
    from .remote_contracts import read_json
    root=Path(root);loaded=[]
    for row in rows:
        path=root/row['unit_file'];schema=read_json(path).get('schema')
        if schema=='compass.experiment-inference-unit/2':
            from .learning_application_return import read_unit as application_unit
            unit,labels=application_unit(path,arrays=True)
            with np.load(path.parent/'input.npz',allow_pickle=False) as a:image=a['image'];support=a['support']
            truth=None
        elif schema=='compass.experiment-inference-unit/1':
            from .learning_apply import read_unit as application_unit
            unit,labels=application_unit(path,arrays=True);image,truth,support=arrays(root/'pool',unit['source'],reference=False)
        else:
            if schema in ('compass.experiment-check3d-unit/1','compass.experiment-check3d-unit/2'):
                from .learning_check3d import read_unit as check3d_unit
                unit=check3d_unit(path)
            else:unit=read_unit(path)
            image,truth,support=arrays(root/'pool',unit['source'])
            with np.load(path.parent/'labels.npz',allow_pickle=False) as a:labels=a['labels']
        require(labels.shape==image.shape,'LEARNING_VIEW_GRID',ui('Не совпала сетка масок и W.'))
        loaded.append(dict(row=dict(row,variant=row.get('variant',ui('Выбранная модель') if schema=='compass.experiment-inference-unit/2' else 'CHILD')),unit=unit,image=image,truth=truth,labels=labels))
    return loaded


class Viewer(QDialog):
    def __init__(self,root,rows,parent=None,*,prepared=None):
        super().__init__(parent)
        area=QApplication.primaryScreen().availableGeometry()
        self.resize(min(1340,max(640,area.width()-40)),min(870,max(480,area.height()-40)))
        self.root=Path(root);self.loaded=prepared if prepared is not None else load_rows(root,rows);self.canvases=[];self.selected=None
        require(1<=len(rows)<=3,'LEARNING_VIEW_SCOPE',ui('Выберите до трёх вариантов одной сцены.'))
        first=self.loaded[0];self.shape=first['image'].shape;self.geometry=first['unit']['geometry'];self.z0=self.geometry['source_z'][0]
        catalog_source=first['unit']['schema']=='compass.catalog-source-view/1'
        title=ui('Сегментация проекта · XY / XZ / YZ') if first['unit']['schema'] in ('compass.experiment-inference-unit/1','compass.experiment-inference-unit/2') else ui('Объёмный CHECK · BASE / PARENT / CHILD') if first['unit']['schema'] in ('compass.experiment-check3d-unit/1','compass.experiment-check3d-unit/2') else 'CHECK · BASE / PARENT / CHILD'
        from . import __version__
        self.setWindowTitle('COMPASS '+__version__+' · '+(ui('Принятая W / GT · только просмотр') if catalog_source else title))
        self.independent=first['unit'].get('label_space','INDEPENDENT_XY' if first['unit']['binding']['route']=='XY' else 'GLOBAL_3D')=='INDEPENDENT_XY'
        require(all(a['unit']['source']['id']==first['unit']['source']['id'] and a['unit']['geometry']==self.geometry for a in self.loaded),
                'LEARNING_VIEW_GRID',ui('Для сравнения нужны одна сцена/канал и физическая сетка.'))
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout);self.intro=QLabel(first['row']['biological_unit_id']+' · '+first['row']['scene_id']+' · '+first['row']['target']+
              ui('\nОбработанная W на приобретённой сетке. ')+(ui('XY: ID отдельны для каждого слоя; это ещё не глобальные 3D-объекты.') if self.independent else ui('Объёмная сегментация. ')+(ui('Доступна исходная 3D GT.') if first['truth'] is not None else ui('GT для применения не загружается.'))))
        self.intro.setWordWrap(True);layout.addWidget(self.intro)
        if first['unit']['schema']=='compass.experiment-inference-unit/2':
            self.intro.setText(source_text(self.intro)+ui('\nПроект ')+first['unit']['project_id']+' · generation '+first['unit']['application_id'][:12])
        if catalog_source:
            self.intro.setText(first['row']['biological_unit_id']+' · '+first['row']['scene_id']+' · '+first['row']['target']+ui('\nПринятая GT на обработанной W, в приобретённых координатах. ')+
                (ui('Связь ID между Z подтверждена для этой редакции.') if not self.independent else ui('Связь ID между Z не подтверждена; объёмная ветвь удерживается.')))
        bar=QHBoxLayout();self.masks=QCheckBox(ui('Маски · M'));self.masks.setChecked(True);self.gt=QCheckBox('GT · G')
        self.gt.setEnabled(any(a['truth'] is not None for a in self.loaded))
        self.z=QSpinBox();self.z.setRange(self.z0,self.z0+self.shape[0]-1);self.z.setValue(self.z0+self.shape[0]//2)
        self.y=QSpinBox();self.y.setRange(0,self.shape[1]-1);self.y.setValue(self.shape[1]//2)
        self.x=QSpinBox();self.x.setRange(0,self.shape[2]-1);self.x.setValue(self.shape[2]//2)
        self.zoom=QDoubleSpinBox();self.zoom.setRange(.25,16);self.zoom.setSingleStep(.1);self.zoom.setValue(1.);self.zoom.setSuffix(' ×')
        fit=QPushButton(ui('Вписать · F'));fit.clicked.connect(self.fit)
        for w in (self.masks,self.gt,QLabel('Z'),self.z,QLabel('Y'),self.y,QLabel('X'),self.x,QLabel(ui('Масштаб')),self.zoom,fit):bar.addWidget(w)
        layout.addLayout(bar);split=QSplitter(Qt.Vertical);layout.addWidget(split,1)
        orientations=[]
        for name in ('XY','XZ','YZ'):
            box=QWidget();v=QVBoxLayout(box);v.addWidget(QLabel(name+ui(' · физические пропорции')));row_layout=QHBoxLayout();v.addLayout(row_layout,1);split.addWidget(box);orientations.append(row_layout)
        split.setChildrenCollapsible(False);split.setSizes([330,250,250] if first['unit']['schema']=='compass.experiment-inference-unit/2' else [440,140,140])
        for index,a in enumerate(self.loaded):
            group=[]
            for orientation,row_layout in zip(('XY','XZ','YZ'),orientations):
                column=QVBoxLayout();metric=a['row'].get('metrics');score=metric_value(metric,'AP50') if metric else None
                caption=ui(' · только просмотр') if catalog_source else (' · AP50 '+('—' if score is None else str(score)) if metric else ui(' · применение без GT'))
                column.addWidget(QLabel(a['row']['variant']+caption))
                canvas=SliceCanvas();canvas.zoomRequested.connect(self.zoom.setValue);canvas.layerRequested.connect(lambda d:self.z.setValue(self.z.value()+d))
                canvas.selected.connect(lambda x,y,i=index,o=orientation:self.pick(i,o,x,y));column.addWidget(canvas,1);row_layout.addLayout(column,1);group.append(canvas)
            self.canvases.append(group)
        self.info=QLabel(ui('Щелчок — выбрать объект; правая кнопка — перемещение; [ / ] — слой; Ctrl+колесо — масштаб.'));layout.addWidget(self.info)
        for w in (self.z,self.x,self.y):w.valueChanged.connect(self.render)
        self.masks.toggled.connect(self.render);self.gt.toggled.connect(self.render);self.zoom.valueChanged.connect(self.set_zoom)
        for key,fn in [('M',self.masks.toggle),('G',self.gt.toggle),('[',lambda:self.z.setValue(self.z.value()-1)),(']',lambda:self.z.setValue(self.z.value()+1)),('F',self.fit)]:
            s=QShortcut(QKeySequence(key),self);s.activated.connect(lambda fn=fn:self.shortcut(fn))
        for b in self.findChildren(QtWidgets.QPushButton):b.setAutoDefault(False)
        self.render()

    def shortcut(self,fn):
        if not isinstance(QApplication.focusWidget(),(QtWidgets.QLineEdit,QAbstractSpinBox)):fn()

    def set_zoom(self,value):
        for group in self.canvases:
            for canvas in group:canvas.set_zoom(value)

    def fit(self):
        self.zoom.setValue(1.)
        for group in self.canvases:
            for canvas in group:canvas.fit()

    def pick(self,index,orientation,x,y):
        z=self.z.value()-self.z0;yy=self.y.value();xx=self.x.value()
        if orientation=='XY':xx,yy=x,y
        elif orientation=='XZ':xx,z=x,y
        else:yy,z=x,y
        if not (0<=z<self.shape[0] and 0<=yy<self.shape[1] and 0<=xx<self.shape[2]):return
        for w,v in ((self.z,z+self.z0),(self.y,yy),(self.x,xx)):
            w.blockSignals(True);w.setValue(v);w.blockSignals(False)
        id_=int(self.loaded[index]['labels'][z,yy,xx]);self.selected=(index,id_,z)
        self.info.setText(self.loaded[index]['row']['variant']+' · ID '+str(id_)+ui(' · исходный Z {0}',z+self.z0));self.render()

    def render(self,*_):
        if not self.loaded:return
        z=self.z.value()-self.z0;y=self.y.value();x=self.x.value();dz,dy,dx=self.geometry['spacing_zyx_um']
        cut=lambda a:[a[z],a[:,y,:],a[:,:,x]]
        for index,(a,group) in enumerate(zip(self.loaded,self.canvases)):
            # Highlight only the displayed planes, not a full ZYX allocation
            # on every navigation or object selection.
            selected_id=self.selected[1] if self.selected and self.selected[0]==index else 0
            label_planes=cut(a['labels'])
            highlight=[]
            for axis,plane in enumerate(label_planes):
                mask=(plane==selected_id) if selected_id>0 else np.zeros(plane.shape,bool)
                if self.independent and selected_id>0:
                    if axis==0 and z!=self.selected[2]:mask[:]=False
                    elif axis!=0:mask &= np.arange(self.shape[0])[:,None]==self.selected[2]
                highlight.append(mask)
            truths=cut(a['truth']) if a['truth'] is not None else [None]*3
            for image,labels,truth,highlight,canvas,spacing,point in zip(cut(a['image']),label_planes,truths,highlight,group,((dy,dx),(dz,dx),(dz,dy)),((x,y),(x,z),(y,z))):
                gray=np.clip(image*255,0,255).astype(np.uint8);rgb=np.repeat(gray[...,None],3,axis=2)
                if self.masks.isChecked():
                    colors=np.stack(((labels*67+29)%220+35,(labels*101+59)%220+35,(labels*137+97)%220+35),axis=2).astype(np.uint8)
                    positive=labels>0;rgb[positive]=(.45*rgb[positive]+.55*colors[positive]).astype(np.uint8)
                if self.masks.isChecked():rgb[highlight]=[255,80,80]
                if self.gt.isChecked() and truth is not None:
                    rgb[_gt_edges(truth)]=[255,230,40]
                rgb=np.ascontiguousarray(rgb);q=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format_RGB888).copy()
                canvas.set_image(q,labels.shape,spacing,point)

    def closeEvent(self,event):
        self.setEnabled(False)
        self.loaded.clear();self.canvases.clear();self.selected=None
        super().closeEvent(event)
