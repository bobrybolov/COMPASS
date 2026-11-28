"""Qt plots and physically located native previews for M06b."""

from .ui_text import ui
import numpy as np

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from .qt_text import display, QWidget

from .experiment_fluorometry_raw import local_xy

COLORS=('#34629b','#b55221','#087e71','#823180')
ZONE_COLORS=dict(zip(('TARGET','REFERENCE','BG_TARGET','BG_REFERENCE'),COLORS))


class Plot(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setMinimumHeight(145)
        self.data=[]
        self.bounds=None
        self.titles=None
        self.lines=[]
        self.category_labels=()
        self.ordinate=None

    def show_data(self,data,titles,bounds=None,*,lines=(),category_labels=(),ordinate=None):
        self.data=data
        self.bounds=bounds
        self.titles=titles
        self.lines=lines
        self.category_labels=category_labels
        self.ordinate=ordinate
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor('#f6f8fc'))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor('#29374c'))
        if not self.data:
            p.drawText(self.rect(),Qt.AlignCenter,display(ui('Нет значений для этой шкалы')))
            return
        box=QRectF(64,12,max(10,self.width()-84),max(10,self.height()-55))
        xs,ys=zip(*[point[:2] for point in self.data])
        lo,hi=min(xs),max(xs)
        bot,top=min(ys),max(ys)
        padx=max((hi-lo)*.06,.25)
        pady=max((top-bot)*.08,max(abs(top),1.)*.015)
        if self.bounds:
            lo,hi=min(lo,self.bounds[0]),max(hi,self.bounds[1])
        lo,hi,bot,top=lo-padx,hi+padx,min(bot-pady,0.),top+pady
        if self.category_labels:
            lo,hi=.5,len(self.category_labels)+.5
        if self.ordinate:
            bot,top=self.ordinate

        def xy(x,y):
            return QPointF(box.left()+(x-lo)/(hi-lo)*box.width(),box.bottom()-(y-bot)/(top-bot)*box.height())
        if self.bounds:
            left,right=[xy(x,bot).x() for x in self.bounds]
            p.fillRect(QRectF(left,box.top(),right-left,box.height()),QColor('#e3eeeb'))
        for i in range(5):
            f=i/4
            v=bot+f*(top-bot)
            point=xy(lo,v)
            p.setPen(QColor('#d1dae4'))
            p.drawLine(point,QPointF(box.right(),point.y()))
            p.setPen(QColor('#29374c'))
            p.drawText(QRectF(0,point.y()-8,60,16),Qt.AlignRight|Qt.AlignVCenter,f'{v:.3g}')
            if not self.category_labels:
                x=lo+f*(hi-lo)
                px=xy(x,bot).x()
                p.drawText(QRectF(px-23,box.bottom()+1,46,16),Qt.AlignCenter,f'{x:.3g}')
        if self.category_labels:
            width=box.width()/len(self.category_labels)
            for i,label in enumerate(self.category_labels,1):
                px=xy(i,bot).x()
                shown=p.fontMetrics().elidedText(display(label),Qt.ElideRight,max(0,int(width)-4))
                p.drawText(QRectF(px-width/2,box.bottom()+1,width,16),Qt.AlignCenter,display(shown))
        p.setPen(QColor('#29374c'))
        p.drawRect(box)
        p.drawText(QRectF(box.left(),box.bottom()+19,box.width(),18),Qt.AlignCenter,display(self.titles))
        for trace in self.lines:
            if len(trace)>1:
                p.setPen(QPen(QColor(trace[0][2]),1.1))
                p.drawPolyline(QPolygonF([xy(x,y) for x,y,_ in sorted(trace)]))
        for x,y,col in self.data:
            fit=col==COLORS[0] and self.bounds is not None
            p.setPen(QPen(QColor(col),1.5) if fit else QPen(Qt.NoPen))
            p.setBrush(Qt.NoBrush if fit else QColor(col))
            p.drawEllipse(xy(x,y),4 if fit else 2.5,4 if fit else 2.5)


class NativeView(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setMinimumHeight(176)
        self.panels=[]

    def clear(self):
        self.panels=[]
        self.update()

    def show_planes(self,values):
        ranges=[(int(im.min()),int(im.max())) for _,im,_,_,_ in values]
        lo=min(a for a,b in ranges)
        hi=max(b for a,b in ranges)
        out=[]
        for label,im,row,polygons,shift in values:
            display=np.ascontiguousarray(np.rint(255*(im.astype(float)-lo)/max(hi-lo,1)),dtype=np.uint8)
            h,w=display.shape
            img=QImage(display.data,w,h,display.strides[0],QImage.Format_Grayscale8).copy()
            pitch=row['native']['spacing_xyz_um']
            coords=[(ZONE_COLORS.get(kind,COLORS[2]),local_xy(row,poly,shift)/pitch[:2]/[w,h])
                    for kind,poly in polygons.items()]
            out.append((label,img,coords,(w*pitch[0],h*pitch[1])))
        self.panels=out
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor('#f6f8fc'))
        if not self.panels:
            p.setPen(QColor('#435570'))
            p.drawText(self.rect(),Qt.AlignCenter,display(ui('Выберите область и приобретённый Z для просмотра RAW')))
            return
        width=self.width()/len(self.panels)
        scale=min(min((width-12)/extent[0],(self.height()-28)/extent[1])
                  for _,_,_,extent in self.panels)
        for i,(label,im,polys,extent) in enumerate(self.panels):
            p.setPen(QColor('#29374c'))
            p.drawText(QRectF(i*width,2,width,20),Qt.AlignCenter,display(label))
            w,h=extent[0]*scale,extent[1]*scale
            box=QRectF(i*width+(width-w)/2,25,w,h)
            p.drawImage(box,im)
            p.setBrush(Qt.NoBrush)
            p.setRenderHint(QPainter.Antialiasing)
            for color,poly in polys:
                p.setPen(QPen(QColor(color),2))
                coords=[QPointF(box.left()+x*w,box.top()+y*h) for x,y in poly]
                p.drawPolygon(QPolygonF(coords))
