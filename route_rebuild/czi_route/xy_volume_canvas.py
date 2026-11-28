"""Bounded read-only slice viewport. Camera transforms never resample artifacts."""

from .ui_text import ui
import math
from PySide6.QtCore import Qt,QRectF,QPointF,Signal
from PySide6.QtGui import QPainter,QColor,QPen
from .qt_text import QWidget

class SliceCanvas(QWidget):
    selected=Signal(int,int)
    focused=Signal(object)
    zoomRequested=Signal(float)
    layerRequested=Signal(int)

    def __init__(self,parent=None):
        super().__init__(parent);self.setMinimumSize(170,70);self.setFocusPolicy(Qt.StrongFocus)
        self.shape=None;self.image=None;self.spacing=(1.,1.);self.zoom=1.;self.camera=None;self.crosshair=None;self.lines=[];self.drag=None
        self.setToolTip(ui('Щелчок — выбрать объект. Правая или средняя кнопка — перемещение. Колесо — Z; Ctrl+колесо — масштаб. Масштаб и стрелки доступны также над изображениями.'))

    def set_image(self,image,shape,spacing,crosshair=None):
        changed=self.shape!=tuple(shape);self.shape=tuple(shape);self.image=image;self.spacing=tuple(spacing);self.crosshair=crosshair
        if changed or self.camera is None:self.camera=(shape[1]/2,shape[0]/2)
        self.update()

    def image_rect(self):
        if not self.shape:return QRectF()
        h,w=self.shape;sy,sx=self.spacing
        scale=min(max(1,self.width()-4)/(w*sx),max(1,self.height()-4)/(h*sy))*self.zoom
        return QRectF(self.width()/2-self.camera[0]*sx*scale,self.height()/2-self.camera[1]*sy*scale,w*sx*scale,h*sy*scale)

    def source_to_widget(self,x,y):
        r=self.image_rect();return QPointF(r.left()+(x+.5)*r.width()/self.shape[1],r.top()+(y+.5)*r.height()/self.shape[0])

    def widget_to_source(self,x,y):
        if not (0<=x<self.width() and 0<=y<self.height()):return None
        r=self.image_rect()
        if r.isEmpty() or not r.contains(QPointF(x,y)):return None
        i=math.floor((x-r.left())*self.shape[1]/r.width());j=math.floor((y-r.top())*self.shape[0]/r.height())
        return (i,j) if 0<=i<self.shape[1] and 0<=j<self.shape[0] else None

    def set_zoom(self,value):self.zoom=max(.25,min(16.,float(value)));self.update()
    def fit(self):
        self.zoom=1.
        if self.shape:self.camera=(self.shape[1]/2,self.shape[0]/2)
        self.update()
    def center_on(self,x,y):
        if self.shape:self.camera=(max(0.,min(self.shape[1],x+.5)),max(0.,min(self.shape[0],y+.5)));self.update()
    def pan_view(self,dx,dy):
        if not self.shape:return
        r=self.image_rect();self.camera=(max(0.,min(self.shape[1],self.camera[0]+dx*self.width()*self.shape[1]/r.width())),max(0.,min(self.shape[0],self.camera[1]+dy*self.height()*self.shape[0]/r.height())));self.update()

    def focusInEvent(self,event):super().focusInEvent(event);self.focused.emit(self)
    def mousePressEvent(self,event):
        self.setFocus(Qt.MouseFocusReason);self.focused.emit(self)
        if event.button() in (Qt.MiddleButton,Qt.RightButton) and self.shape:
            self.drag=(event.position(),self.camera);self.setCursor(Qt.ClosedHandCursor);event.accept();return
        if event.button()==Qt.LeftButton:
            point=self.widget_to_source(event.position().x(),event.position().y())
            if point is not None:self.selected.emit(*point)
        event.accept()
    def mouseMoveEvent(self,event):
        if self.drag and self.shape:
            start,camera=self.drag;r=self.image_rect();delta=event.position()-start
            self.camera=(max(0.,min(self.shape[1],camera[0]-delta.x()*self.shape[1]/r.width())),max(0.,min(self.shape[0],camera[1]-delta.y()*self.shape[0]/r.height())));self.update()
        event.accept()
    def mouseReleaseEvent(self,event):self.drag=None;self.unsetCursor();event.accept()
    def wheelEvent(self,event):
        if event.angleDelta().y():
            if event.modifiers()&Qt.ControlModifier:self.zoomRequested.emit(self.zoom*(1.1 if event.angleDelta().y()>0 else 1/1.1))
            else:self.layerRequested.emit(-1 if event.angleDelta().y()>0 else 1)
        event.accept()

    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#111827'))
        if self.image is None:return
        r=self.image_rect();p.setRenderHint(QPainter.SmoothPixmapTransform,False);p.drawImage(r,self.image)
        p.save();p.setClipRect(r.intersected(QRectF(self.rect())))
        if self.crosshair is not None:
            at=self.source_to_widget(*self.crosshair);p.setPen(QPen(QColor(240,245,255,145),1,Qt.DashLine));p.drawLine(QPointF(r.left(),at.y()),QPointF(r.right(),at.y()));p.drawLine(QPointF(at.x(),r.top()),QPointF(at.x(),r.bottom()))
        for first,last,color in self.lines:
            p.setPen(QPen(QColor(color),2,Qt.DashLine));p.drawLine(self.source_to_widget(*first),self.source_to_widget(*last))
        p.restore()
        pixels_per_um=r.width()/(self.shape[1]*self.spacing[1]);wanted=max(1e-12,self.width()*.18/pixels_per_um);power=10**math.floor(math.log10(wanted));length=max(x*power for x in (1,2,5,10) if x*power<=wanted)
        bar=length*pixels_per_um;y=self.height()-14;p.fillRect(QRectF(7,self.height()-40,max(75,bar+12),36),QColor(0,0,0,185));p.setPen(QPen(QColor('white'),2));p.drawLine(QPointF(12,y),QPointF(12+bar,y));p.drawText(QPointF(12,y-7),f'{length:g} µm')
