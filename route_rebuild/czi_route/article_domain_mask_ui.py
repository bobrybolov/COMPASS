"""Read-only, physical XY/XZ/YZ inspection of original F02 label IDs."""
import numpy as np

from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QGridLayout,QHBoxLayout,QVBoxLayout
from .analysis_field_geometry import anchor_index
from .analysis_viewer import SourceZSpin
from .experiment_qt import button
from .qt_text import QDialog,QLabel,QSpinBox
from .ui_text import join_text, ui
from .xy_volume_canvas import SliceCanvas


class MaskDialog(QDialog):
    def __init__(self,data,field,target,selected,parent,*,initial_point=None):
        super().__init__(parent)
        self.setObjectName('domainMaskViewer')
        self.setWindowTitle(ui('Маска в XY/XZ/YZ'))
        self.resize(870,550)
        self.labels,self.grid=data
        self.selected=selected
        g=self.grid
        self.zs=g['context_source_z']
        self.sets={}
        self.meta=QLabel()
        base=QVBoxLayout(self)
        base.addWidget(self.meta)
        bar=QHBoxLayout()
        base.addLayout(bar)
        self.x,self.y,self.z=QSpinBox(),QSpinBox(),SourceZSpin()
        self.x.setRange(0,self.labels.shape[2]-1)
        self.y.setRange(0,self.labels.shape[1]-1)
        self.z.setSourceZ(self.zs)
        ob=next((o for o in field['objects'].get(target) or [] if o['id']==selected),None)
        point = initial_point if initial_point is not None else ob['anchor'] if ob else None
        idx=anchor_index(g,point,core=False) if point is not None else None
        k,y,x=idx or tuple(n//2 for n in self.labels.shape)
        self.x.setValue(x); self.y.setValue(y); self.z.setValue(self.zs[k])
        for name,w in zip(('X','Y','Z'),(self.x,self.y,self.z)):
            bar.addWidget(QLabel(name))
            bar.addWidget(w)
            w.valueChanged.connect(self.render)
        self.initial_anchor=(selected,idx) if idx is not None else None
        if self.initial_anchor:
            button(ui('К исходному якорю'),self.restore_anchor,bar,'restoreMaskAnchor')
        bar.addStretch()
        layout=QGridLayout()
        layout.setRowStretch(1,1)
        base.addLayout(layout,1)
        for j,name in enumerate(('XY','XZ','YZ')):
            layout.setColumnStretch(j,1)
            p=SliceCanvas()
            layout.addWidget(QLabel(name),0,j)
            layout.addWidget(p,1,j)
            self.sets[name]=p
            p.selected.connect(lambda x,y,n=name:self.choose(n,x,y))
            p.layerRequested.connect(lambda delta:self.z.stepBy(delta))
            p.zoomRequested.connect(p.set_zoom)
        self.render()

    def restore_anchor(self):
        self.selected,(plane,y,x)=self.initial_anchor
        with QSignalBlocker(self.x),QSignalBlocker(self.y),QSignalBlocker(self.z):
            self.x.setValue(x)
            self.y.setValue(y)
            self.z.setValue(self.zs[plane])
        self.render()
        for pane in self.sets.values():
            cx,cy=pane.crosshair
            pane.camera=(cx+.5,cy+.5)
            pane.update()

    def choose(self,pane,i,j):
        x,y,z=self.x.value(),self.y.value(),self.z.value()
        if pane=='XY':
            x,y=i,j
        else:
            z=self.zs[0]+j
            if z not in self.zs:
                return
            if pane=='XZ':
                x=i
            else:
                y=i
        k=self.zs.index(z)
        self.selected=int(self.labels[k,y,x]) or None
        self.x.setValue(x); self.y.setValue(y); self.z.setValue(z)
        self.render()

    def render(self,*_):
        g=self.grid
        z,y,x=self.z.value(),self.y.value(),self.x.value()
        k=self.zs.index(z)
        dz,dy,dx=g['spacing_zyx_um']
        extent=self.zs[-1]-self.zs[0]+1
        missing=np.ones(extent,bool)
        present=np.asarray(self.zs)-self.zs[0]
        missing[present]=False
        def vertical(data):
            plane=np.zeros((extent,data.shape[1]),data.dtype)
            plane[present]=data
            return plane
        for n,plane,spacing,cross in (('XY',self.labels[k],(dy,dx),(x,y)),
                ('XZ',vertical(self.labels[:,y,:]),(dz,dx),(x,z-self.zs[0])),
                ('YZ',vertical(self.labels[:,:,x]),(dz,dy),(y,z-self.zs[0]))):
            rgb=np.zeros((*plane.shape,3),np.uint8)
            fg=plane>0
            for c,f in enumerate((53,83,113)):
                rgb[...,c][fg]=(55+(plane[fg].astype(np.uint64)*f)%185).astype(np.uint8)
            if self.selected:
                rgb[plane==self.selected]=[255,222,70]
            if n!='XY':
                rgb[missing]=[48,48,48]
            im=QImage(rgb.data,plane.shape[1],plane.shape[0],rgb.strides[0],QImage.Format_RGB888).copy()
            self.sets[n].set_image(im,plane.shape,spacing,cross)
        self.meta.setText(join_text(' · ',[
            ui('Исходный ID {0} · приобретённый Z {1} · CORE {2}–{3}',
               self.selected or '—',z,g['core_source_z'][0],g['core_source_z'][-1]),
            ui('Метка в точке {0}',int(self.labels[k,y,x]))]))
