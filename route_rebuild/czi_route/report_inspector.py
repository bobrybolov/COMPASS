"""Read-only categorical YX/ZX/ZY, exact source-Z and physical cursor."""
from __future__ import annotations

from .ui_text import ui
import os
from pathlib import Path
import numpy as np
from .core import RouteError,file_hash

def world_cursor(grid,index):
    z,y,x=index;dz,dy,dx=grid['spacing_zyx_um'];ox,oy,oz=grid['origin_xyz_um']
    return [ox+(x+.5)*dx,oy+(y+.5)*dy,oz+(grid['context_source_z'][z]+.5)*dz]

def index_cursor(grid,world):
    dz,dy,dx=grid['spacing_zyx_um'];ox,oy,oz=grid['origin_xyz_um'];x,y,z=world
    iz=int(np.floor((z-oz)/dz));iy=int(np.floor((y-oy)/dy));ix=int(np.floor((x-ox)/dx))
    if iz not in grid['context_source_z'] or not(0<=iy<grid['shape_yx'][0] and 0<=ix<grid['shape_yx'][1]):raise RouteError('REPORT_CURSOR_OUTSIDE',ui('Курсор вне наблюдаемого контекста.'))
    return (grid['context_source_z'].index(iz),iy,ix)

def plane_data(labels,support,grid,index,orientation):
    z,y,x=index;dz,dy,dx=grid['spacing_zyx_um']
    if orientation=='YX':return labels[z],support[z],(dx,dy),(x,y),'X / Y'
    if orientation=='ZX':return labels[:,y,:],support[:,y,:],(dx,dz),(x,z),'X / acquired Z'
    if orientation=='ZY':return labels[:,:,x],support[:,:,x],(dy,dz),(y,z),'Y / acquired Z'
    raise RouteError('REPORT_PLANE',ui('Неизвестная ориентация.'))

def load_cache(root,data,unit):
    from .datasets import inside
    descriptor=unit.get('view_cache')
    if not descriptor:raise RouteError('REPORT_VOLUME_UNAVAILABLE',ui('Полные 3D-маски не включены; доступны обзор и сохранённые срезы.'))
    path=inside(root,descriptor['path'])
    if not path.is_file():raise RouteError('REPORT_VOLUME_UNAVAILABLE',ui('Кэш3D отсутствует; обзорный отчёт остаётся доступным.'))
    if file_hash(path)!=descriptor['sha256']:raise RouteError('REPORT_VOLUME_CHANGED',ui('Повреждён кэш3D; показ объёма заблокирован.'))
    import zipfile
    try:
        return _load_checked_cache(path,data,unit)
    except (OSError,ValueError,KeyError,zipfile.BadZipFile) as e:
        raise RouteError('REPORT_VOLUME_CHANGED',ui('Не удалось прочитать проверенный кэш3D.'),detail=str(e)) from e

def _load_checked_cache(path,data,unit):
    import zipfile
    with zipfile.ZipFile(path) as z:
        if sum(v.file_size for v in z.infolist())>32*1024**2:raise RouteError('REPORT_VOLUME_BUDGET',ui('Кэш превышает ограничение32MiB.'))
    with np.load(path,allow_pickle=False) as z:
        if set(z.files)!={'labels','support'}:raise RouteError('REPORT_VOLUME_CHANGED',ui('Неверный состав кэша.'))
        labels,support=z['labels'],z['support']
    grid=unit['grid'];shape=(len(grid['context_source_z']),*grid['shape_yx'])
    if labels.dtype!=np.uint32 or labels.shape!=shape or labels.size>4194304 or support.dtype!=np.uint8 or support.shape!=shape or not np.isin(support,[0,1]).all() or np.any(labels[support==0]):raise RouteError('REPORT_VOLUME_CHANGED',ui('Неверны типы, геометрия или поддержка кэша.'))

    # Reconcile categorical cache with the frozen measured inventory. Halo-only IDs stay legal.
    core=labels[[grid['context_source_z'].index(z) for z in grid['core_source_z']]]
    def counts(a):
        ids,n=np.unique(a,return_counts=True);return {int(i):int(v) for i,v in zip(ids,n) if i}
    cc,context=counts(core),counts(labels);objects=[o['metrics'] for o in data['objects'] if o['unit_key']==unit['key']]
    if set(cc)!={o['id'] for o in objects} or any(cc.get(o['id'])!=o['core']['voxel_count'] or context.get(o['id'])!=o['context']['voxel_count'] for o in objects):
        raise RouteError('REPORT_VOLUME_CHANGED',ui('Кэш не соответствует исходным ID/числу вокселей объектов.'))
    return labels,support

def plane_rect(shape,pitch,size):
    height,width=shape;sx,sy=pitch;wsize,hsize=size
    scale=min((wsize-24)/(width*sx),(hsize-62)/(height*sy))
    w,h=max(1,round(width*sx*scale)),max(1,round(height*sy*scale))
    return ((wsize-w)//2,30+(hsize-62-h)//2,w,h,scale)

def plane_index(point,shape,pitch,size):
    left,top,w,h,_=plane_rect(shape,pitch,size);x,y=point
    if not(left<=x<left+w and top<=y<top+h):return None
    return min(shape[1]-1,int((x-left)*shape[1]/w)),min(shape[0]-1,int((y-top)*shape[0]/h))

_image_app=None
def plane_image(labels,support,pitch,cursor,selected=0,target='488_soma',size=(380,290),caption='',core_rows=None,in_core=None):
    from PySide6.QtGui import QGuiApplication,QImage,QPainter,QColor,QPen,QFont
    from PySide6.QtCore import Qt,QRect
    global _image_app
    if QGuiApplication.instance() is None:
        os.environ['QT_QPA_PLATFORM']='offscreen';_image_app=QGuiApplication([])
    rgb=np.zeros((*labels.shape,3),np.uint8);rgb[support==0]=[112,117,128]
    positive=labels>0;rgb[positive]=[90,110,125]
    color={'488_soma':(31,174,119),'647_soma':(197,65,157),'DAPI_nucleus':(68,129,226)}.get(target,(31,174,119))
    rgb[labels==selected if selected else positive]=color
    rgb=np.ascontiguousarray(rgb);source=QImage(rgb.data,labels.shape[1],labels.shape[0],rgb.strides[0],QImage.Format_RGB888).copy()
    width,height=size;out=QImage(width,height,QImage.Format_RGB32);out.fill(QColor('#152331'));p=QPainter(out);p.setFont(QFont('DejaVu Sans',9));p.setPen(QColor('white'))
    sx,sy=pitch;physical=(labels.shape[1]*sx,labels.shape[0]*sy);left,top,w,h,scale=plane_rect(labels.shape,pitch,size)
    p.setRenderHint(QPainter.SmoothPixmapTransform,False);p.drawImage(QRect(left,top,w,h),source)
    cx=left+(cursor[0]+.5)*sx*scale;cy=top+(cursor[1]+.5)*sy*scale;p.setPen(QPen(QColor('#f5c34f'),1));p.drawLine(round(cx),top,round(cx),top+h);p.drawLine(left,round(cy),left+w,round(cy))
    if in_core is not None:
        p.setPen(QPen(QColor('#f5a623'),2,Qt.SolidLine if in_core else Qt.DashLine));p.drawRect(left,top,w-1,h-1)
    if core_rows is not None:
        core=set(core_rows)
        for row in range(labels.shape[0]+1):
            if ((row-1 in core)!=(row in core)):
                yy=top+round(row*h/labels.shape[0]);p.setPen(QPen(QColor('#f5a623'),2,Qt.DashLine));p.drawLine(left,yy,left+w,yy)
    p.setPen(QColor('white'));p.drawText(10,18,display(caption));bar=physical[0]/4;p.drawLine(left,top+h+12,left+round(w/4),top+h+12);p.drawText(left,top+h+27,display(ui('{0:.4g} мкм · nearest; Z acquired', (bar))));p.end();return out

def atlas(labels,support,grid,obj,target,path):
    from PySide6.QtGui import QImage,QPainter,QColor
    index=index_cursor(grid,obj['context']['centroid_xyz_um']);images=[]
    for orientation in ('YX','ZX','ZY'):
        a,s,p,c,axes=plane_data(labels,support,grid,index,orientation)
        images.append(plane_image(a,s,p,c,obj['id'],target,caption=orientation+' · '+axes+' · ID'+str(obj['id'])))
    result=QImage(1140,290,QImage.Format_RGB32);result.fill(QColor('#152331'));p=QPainter(result)
    for i,image in enumerate(images):p.drawImage(i*380,0,image)
    p.end()
    if not result.save(str(path)):raise RouteError('REPORT_ATLAS_WRITE',ui('Не удалось сохранить ортогональный PNG.'))

# Qt widgets are imported only by the GUI, never by the frozen data adapter.
from PySide6.QtCore import Signal,Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSizePolicy
from .qt_text import display, QWidget, QLabel, QComboBox, QSpinBox, QLineEdit, QPushButton
from PySide6.QtGui import QPixmap

class PlaneView(QLabel):
    pixelClicked=Signal(int,int)
    def __init__(self,orientation):
        super().__init__(orientation);self.mapping=None;self.orientation=orientation
        self.setMinimumSize(250,220);self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.setAlignment(Qt.AlignLeft|Qt.AlignTop);self.setStyleSheet('background:#152331;color:white')
        self.setToolTip(ui('Щёлкните внутри изображения: связанный 3D-курсор. Оранжевые границы — core; метки не редактируются.'))
    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton and self.mapping:
            shape,pitch,size=self.mapping;point=plane_index((event.position().x(),event.position().y()),shape,pitch,size)
            if point is not None:self.pixelClicked.emit(*point)
        super().mousePressEvent(event)

class ReportInspector(QWidget):
    def __init__(self):
        super().__init__();self.root=None;self.data=None;self.arrays=None;self.selected=0;self.unit=None
        layout=QVBoxLayout(self);row=QHBoxLayout();self.units=QComboBox();self.objects=QComboBox();row.addWidget(self.units,2);row.addWidget(self.objects,1);layout.addLayout(row)
        row=QHBoxLayout();self.axes=[]
        for title in (ui('Z контекста'),'Y','X'):
            spin=QSpinBox();spin.setPrefix(title+' ');spin.valueChanged.connect(self.draw);self.axes.append(spin);row.addWidget(spin)
        self.find_id=QLineEdit();self.find_id.setPlaceholderText(ui('3D ID этой единицы'));self.find_id.setMaximumWidth(180);self.locate=QPushButton(ui('К ID'))
        row.addWidget(self.find_id);row.addWidget(self.locate);layout.addLayout(row)
        self.lookup_info=QLabel(ui('Клик по срезу перемещает курсор; оранжевые границы обозначают core.'));self.lookup_info.setWordWrap(True);layout.addWidget(self.lookup_info)
        self.info=QLabel(ui('Выберите доступную3D-маску.'));self.info.setWordWrap(True);layout.addWidget(self.info)
        row=QHBoxLayout();self.views=[]
        for orientation in ('YX','ZX','ZY'):
            v=PlaneView(orientation);v.pixelClicked.connect(lambda x,y,o=orientation:self.set_plane_cursor(o,x,y));row.addWidget(v,1);self.views.append(v)
        layout.addLayout(row,1);self.units.currentIndexChanged.connect(self.choose_unit);self.objects.currentIndexChanged.connect(self.choose_object)
        self.locate.clicked.connect(self.locate_id);self.find_id.returnPressed.connect(self.locate_id)
    def _disable(self,message):
        self.arrays=None;self.selected=0;self.unit=None;self.info.setText(message)
        self.objects.blockSignals(True);self.objects.clear();self.objects.blockSignals(False)
        for w in [*self.axes,self.find_id,self.locate,self.objects]:w.setEnabled(False)
        for spin in self.axes:spin.blockSignals(True);spin.setRange(0,0);spin.blockSignals(False)
        self.find_id.clear()
        for v in self.views:v.mapping=None;v.clear();v.setText(ui('Объём недоступен'))
    def set_snapshot(self,root,data):
        self.root=Path(root);self.data=data;self.arrays=None;self.units.blockSignals(True);self.units.clear()
        for u in data['units']:
            if u['state']=='DONE':self.units.addItem(u['name']+' · '+u['target'],u['key'])
        self.units.blockSignals(False);self.choose_unit()
    def choose_unit(self,*_):
        self._disable(ui('Нет завершённых единиц с3D-масками.'));self.lookup_info.setText(ui('Клик по срезу перемещает курсор; оранжевые границы обозначают core.'))
        try:
            if not self.data or not self.units.currentData():return
            self.unit=next(u for u in self.data['units'] if u['key']==self.units.currentData());self.arrays=load_cache(self.root,self.data,self.unit)
            labels,support=self.arrays;labels.setflags(write=False);support.setflags(write=False)
            for spin,n in zip(self.axes,labels.shape):spin.blockSignals(True);spin.setRange(0,n-1);spin.setValue(n//2);spin.setEnabled(True);spin.blockSignals(False)
            self.objects.blockSignals(True)
            for o in self.data['objects']:
                if o['unit_key']==self.unit['key']:self.objects.addItem('3D ID'+str(o['metrics']['id']),o['key'])
            self.objects.blockSignals(False)
            for w in [self.objects,self.find_id,self.locate]:w.setEnabled(self.objects.count()>0)
            self.choose_object()
        except RouteError as e:self._disable(str(e))
    def choose_object(self,*_):
        if self.arrays is None:return
        o=next((o for o in self.data['objects'] if o['key']==self.objects.currentData()),None);self.selected=o['metrics']['id'] if o else 0
        if o:
            self.find_id.setText(str(self.selected));index=index_cursor(self.unit['grid'],o['metrics']['context']['centroid_xyz_um'])
            for spin,n in zip(self.axes,index):spin.blockSignals(True);spin.setValue(n);spin.blockSignals(False)
        self.draw()
    def locate_id(self):
        value=self.find_id.text().strip()
        if value.isdigit() and self.unit:
            for index in range(self.objects.count()):
                o=next(o for o in self.data['objects'] if o['key']==self.objects.itemData(index))
                if o['metrics']['id']==int(value):self.objects.setCurrentIndex(index);self.choose_object();self.lookup_info.setText(ui('Найден исходный ID')+value+ui(' в выбранной единице.'));return
        self.lookup_info.setText(ui('ID отсутствует в измеренном core выбранной единицы. Другие источники и halo-only ID не подменяют её объекты.'))
    def select_object(self,key,id):
        i=self.units.findData(key)
        if i<0:return
        self.units.setCurrentIndex(i)
        for index in range(self.objects.count()):
            o=next(o for o in self.data['objects'] if o['key']==self.objects.itemData(index))
            if o['metrics']['id']==id:self.objects.setCurrentIndex(index);self.choose_object();return
    def set_plane_cursor(self,orientation,column,row):
        if self.arrays is None:return
        index=[s.value() for s in self.axes]
        if orientation=='YX':index[1:]=[row,column]
        elif orientation=='ZX':index[0],index[2]=row,column
        elif orientation=='ZY':index[0],index[1]=row,column
        for spin,value in zip(self.axes,index):spin.blockSignals(True);spin.setValue(value);spin.blockSignals(False)
        self.draw()
    def draw(self,*_):
        if self.arrays is None:return
        labels,support=self.arrays;index=tuple(s.value() for s in self.axes);grid=self.unit['grid'];xyz=world_cursor(grid,index);source_z=grid['context_source_z'][index[0]]
        core=[i for i,z in enumerate(grid['context_source_z']) if z in grid['core_source_z']];region='CORE' if source_z in grid['core_source_z'] else 'OBSERVED HALO'
        empty=(ui(' · valid-empty: 0 объектов на полностью наблюдаемом core') if np.all(support[core]) and not np.any(labels[core]) else ui(' · 0 строк объектов; неполная поддержка — итог UNKNOWN')) if self.objects.count()==0 else ''
        self.info.setText(ui('Только просмотр · ID{0} · source Z={1} (acquired) · XYZ={2:.5g}, {3:.5g}, {4:.5g} мкм · ',
                              (self.selected if self.selected else ui('не выбран')), (source_z + 1), (xyz[0]), (xyz[1]), (xyz[2]))+region+empty+ui(' · нет raw/GT overlay; маски не меняются'))
        for orientation,v in zip(('YX','ZX','ZY'),self.views):
            a,s,p,c,axes=plane_data(labels,support,grid,index,orientation);size=(v.width(),v.height());v.mapping=(a.shape,p,size)
            image=plane_image(a,s,p,c,self.selected,self.unit['target'],size=size,caption=orientation+' · '+axes+(' · '+region if orientation=='YX' else ui(' · core границы')),core_rows=core if orientation!='YX' else None,in_core=(source_z in grid['core_source_z']) if orientation=='YX' else None);v.setPixmap(QPixmap.fromImage(image))
    def resizeEvent(self,event):super().resizeEvent(event);self.draw()
