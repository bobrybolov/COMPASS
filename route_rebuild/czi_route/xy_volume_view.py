"""Read-only physical XY/XZ/YZ views. Selection uses global IDs across Z."""

from .ui_text import ui, join_text, diagnostic
import json
from pathlib import Path
import numpy as np
from scipy import ndimage
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage,QShortcut,QKeySequence,QPainter,QColor,QPolygonF
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSplitter, QDialogButtonBox, QGridLayout
from PySide6 import QtWidgets
from .qt_text import QDialog, QLabel, QCheckBox, QSpinBox, QDoubleSpinBox, QPushButton, QPlainTextEdit, QWidget, QToolButton, QListWidget, QListWidgetItem
from .adaptive_ui import Task
from .xy_volume_canvas import SliceCanvas
from .xy_volume_presentation import MODE_NAMES,TARGET_NAMES,STATE_NAMES,METHOD_NAMES
from . import xy_volume_runtime as R,xy_volume_check as C,xy_volume_input as I
from .remote_contracts import read_json,require

def default_variants(rows,primary):
    return [primary]+[r for r in rows if r.get('key')!=primary.get('key') and r['unit'] and all(r[k]==primary[k] for k in ('scene_id','target','mode')) and r.get('grid')==primary.get('grid')][:2]

class VariantDialog(QDialog):
    def __init__(self,rows,primary,parent=None):
        super().__init__(parent);self.setWindowTitle(ui('Выберите варианты объёма для просмотра'));self.resize(760,410);self.primary=primary;self.choices=[]
        layout=QVBoxLayout(self);note=QLabel(ui('Первый вариант задаёт global ID. До трёх вариантов одной сцены/канала. Между ними объекты сопоставляются по перекрытию масок. Выбор меняет только просмотр.'));note.setWordWrap(True);layout.addWidget(note);self.items=QListWidget();layout.addWidget(self.items)
        defaults={r['key'] for r in default_variants(rows,primary)}
        for row in rows:
            if not row['unit'] or any(row[k]!=primary[k] for k in ('scene_id','target')):continue
            compatible=row.get('grid')==primary.get('grid');label=MODE_NAMES.get(row['mode'],row['mode'])+' · '+METHOD_NAMES.get(row['method'],row['method'])+' · '+STATE_NAMES.get(row['state'],row['state'])
            if row['key']==primary['key']:label+=ui(' · основной')
            if not compatible:label+=ui(' · другая сетка, недоступен')
            item=QListWidgetItem(label);item.setData(Qt.UserRole,row)
            item.setFlags(Qt.ItemIsSelectable|(Qt.ItemIsEnabled|Qt.ItemIsUserCheckable if compatible and row['key']!=primary['key'] else Qt.NoItemFlags));item.setCheckState(Qt.Checked if row['key'] in defaults else Qt.Unchecked);self.items.addItem(item)
        self.status=QLabel();layout.addWidget(self.status);self.buttons=QDialogButtonBox(QDialogButtonBox.Open|QDialogButtonBox.Cancel);self.buttons.button(QDialogButtonBox.Open).setText(ui('Открыть выбранные'));self.buttons.button(QDialogButtonBox.Cancel).setText(ui('Отмена'));layout.addWidget(self.buttons);self.buttons.accepted.connect(self.accept);self.buttons.rejected.connect(self.reject);self.items.itemChanged.connect(self.update_count);self.update_count()
    def selected_rows(self):
        return [self.primary]+[self.items.item(i).data(Qt.UserRole) for i in range(self.items.count()) if self.items.item(i).checkState()==Qt.Checked and self.items.item(i).data(Qt.UserRole)['key']!=self.primary['key']]
    def update_count(self,*_):
        n=len(self.selected_rows());self.status.setText(ui('Выбрано {0} из максимально трёх.', (n)));self.buttons.button(QDialogButtonBox.Open).setEnabled(1<=n<=3)

class VolumeViewer(QDialog):
    @staticmethod
    def load(rows,root):
        """Strict artifact I/O can run outside the Qt event thread."""
        require(1<=len(rows)<=3,'XV_VIEW_SCOPE',ui('Выберите от одного до трёх вариантов.'))
        root=Path(root);arrays=[]
        for row in rows[:3]:
            u,a=R.read(root/row['unit'],True);a['unit']=u;a['truth']=None
            for name,key in [('nodes.json','nodes'),('candidates.json','edges')]:a[key]=read_json(R.checked((root/row['unit']).parent,name,u['files'][name]))
            if row.get('evaluation'):
                p=root/row['evaluation'];C.read_evaluation(p,root/row['unit']);source=I.read((root/row['unit']).parent/'input/input.json',False)
                a['truth']=C.reference(p.parent/'reference/reference.json',source)[1]
            arrays.append(a)
        return arrays
    def __init__(self,rows,root,parent=None,*,prepared=None):
        super().__init__(parent);self.resize(1360,900);self.setWindowTitle(ui('COMPASS · 3D из XY · глобальные объекты'));self.root=Path(root);self.rows=rows;self.arrays=[];self.canvases=[];self.titles=[];self.selected=0;self.task=None;self.mesh_dialog=None
        layout=QVBoxLayout(self);intro=QLabel(ui('XY / XZ / YZ · физические пропорции. M — маски, G — GT, [ / ] — Z. Щелчок — объект; правая кнопка — перемещение; Ctrl+колесо — масштаб. ID сохраняется между слоями.'));intro.setWordWrap(True);layout.addWidget(intro);self.scope_label=QLabel();self.scope_label.setWordWrap(True);layout.addWidget(self.scope_label)
        controls=QGridLayout();self.masks=QCheckBox(ui('Маски · M'));self.masks.setChecked(True);self.gt=QCheckBox('Original GT · G');self.gt.setChecked(True)
        self.z=QSpinBox();self.y=QSpinBox();self.x=QSpinBox();self.contrast=QDoubleSpinBox();self.contrast.setRange(.05,20);self.contrast.setDecimals(2);self.contrast.setSingleStep(.05);self.contrast.setValue(1.)
        for i,w in enumerate((self.masks,self.gt,QLabel(ui('Исходный Z')),self.z,QLabel('Y, px'),self.y,QLabel('X, px'),self.x,QLabel(ui('Контраст')),self.contrast)):controls.addWidget(w,i//6,i%6)
        layout.addLayout(controls);camera=QHBoxLayout();self.zoom=QDoubleSpinBox();self.zoom.setRange(.25,16.);self.zoom.setSingleStep(.1);self.zoom.setDecimals(2);self.zoom.setValue(1.);self.zoom.setSuffix(' ×');self.fit=QPushButton(ui('Вписать · F'));self.crosshair=QCheckBox(ui('Перекрестие'));self.crosshair.setChecked(True);self.show_tech=QCheckBox(ui('Технические сведения'))
        camera.addWidget(QLabel(ui('Масштаб от вписанного')));camera.addWidget(self.zoom);camera.addWidget(self.fit)
        for label,dx,dy in [('←',-.15,0),('→',.15,0),('↑',0,-.15),('↓',0,.15)]:
            b=QToolButton();b.setText(label);b.setToolTip(ui('Переместить область активного сечения'));b.clicked.connect(lambda checked=False,dx=dx,dy=dy:self.active_canvas.pan_view(dx,dy));camera.addWidget(b)
        camera.addWidget(self.crosshair);camera.addStretch();camera.addWidget(self.show_tech);layout.addLayout(camera)
        self.splitter=QSplitter(Qt.Vertical);layout.addWidget(self.splitter,1);planes=[]
        for orientation in ('XY','XZ','YZ'):
            container=QWidget();v=QVBoxLayout(container);v.setContentsMargins(0,0,0,0);v.addWidget(QLabel(orientation+ui(' · мкм')));row_layout=QHBoxLayout();v.addLayout(row_layout,1);planes.append(row_layout);self.splitter.addWidget(container)
        self.splitter.setChildrenCollapsible(False);self.splitter.setSizes([420,130,130])
        require(1<=len(rows)<=3,'XV_VIEW_SCOPE',ui('Выберите от одного до трёх вариантов.'));loaded=prepared if prepared is not None else self.load(rows,self.root)
        require(len(loaded)==len(rows),'XV_VIEW_SCOPE',ui('Не все выбранные варианты загружены.'))
        for row,a in zip(rows[:3],loaded):
            u=a['unit'];a['title']=MODE_NAMES.get(row['mode'],row['mode'])+' · '+row['method'];self.arrays.append(a)
            require(all(u[k]==row[k] for k in ('scene_id','target','mode','method')),'XV_VIEW_BINDING',ui('Заголовок варианта не совпал с проверенным объёмом.'))
            require(all(u[k]==self.arrays[0]['unit'][k] for k in ('project_id','scene_id','target','environment_kind','grid')),'XV_VIEW_GRID',ui('Для сравнения нужны одна сцена/канал и одинаковая физическая сетка.'))
            canvases=[]
            for plane,orientation in zip(planes,('XY','XZ','YZ')):
                col=QVBoxLayout();title=QLabel(a['title']);title.setWordWrap(True);col.addWidget(title);canvas=SliceCanvas();canvas.selected.connect(lambda x,y,j=len(self.arrays)-1,o=orientation:self.pick(j,o,x,y));canvas.focused.connect(self.activate_canvas);canvas.zoomRequested.connect(self.zoom.setValue);canvas.layerRequested.connect(lambda delta:self.z.setValue(self.z.value()+delta));canvases.append(canvas);col.addWidget(canvas,1);plane.addLayout(col,1)
            self.canvases.append(canvases);self.titles.append(title)
        require(self.arrays,'XV_VIEW_EMPTY',ui('Нет проверенных объёмов.'))
        self.active_canvas=self.canvases[0][0];first=self.arrays[0]['unit'];self.scope_label.setText(first['scene_id']+' · '+TARGET_NAMES.get(first['target'],first['target'])+'\n'+(ui('СИНТЕТИЧЕСКИЕ ДАННЫЕ · инженерная проверка, качество Cellpose не оценено.') if first['environment_kind']=='SYNTHETIC' else ui('РЕАЛЬНЫЙ TRAIN · инженерный фрагмент; основная проверка CHECK не выполнена.') if first['binding']['calibration_only'] else ui('РЕАЛЬНЫЕ ДАННЫЕ · подготовленный W · биологическое n=1. Объём маски не равен объёму ткани.')))
        if not any(a['truth'] is not None for a in self.arrays):self.gt.setChecked(False);self.gt.setEnabled(False);self.gt.setToolTip(ui('Оригинальная 3D GT отсутствует; просмотр не требует разметки.'))
        g=self.arrays[0]['unit']['grid'];self.z0=g['source_z'][g['core_indices'][0]];shape=self.arrays[0]['labels'].shape
        if g['extent']=='OBSERVED_CONTEXT':self.scope_label.setText(self.scope_label.text()+ui('\nСечения показывают core; наблюдаемый контекст Z ')+str(g['source_z'][0])+'…'+str(g['source_z'][-1])+ui(' сохранён и используется для поверхности.'))
        self.z.setRange(self.z0,self.z0+shape[0]-1);self.z.setValue(self.z0+shape[0]//2);self.y.setRange(0,shape[1]-1);self.y.setValue(shape[1]//2);self.x.setRange(0,shape[2]-1);self.x.setValue(shape[2]//2)
        actions=QGridLayout();self.prev=QPushButton(ui('← Предыдущий объект'));self.next=QPushButton(ui('Следующий объект →'));self.center=QPushButton(ui('Центрировать'));self.surface=QPushButton(ui('Поверхность выбранного объекта…'));self.ambiguity=QPushButton(ui('Неопределённая связь'))
        for i,w in enumerate((self.prev,self.next,self.center,self.surface,self.ambiguity)):actions.addWidget(w,i//3,i%3)
        layout.addLayout(actions);self.object=QLabel(ui('Объект не выбран.'));self.object.setWordWrap(True);layout.addWidget(self.object)
        self.analysis=QLabel();self.analysis.setWordWrap(True);layout.addWidget(self.analysis);self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(100);layout.addWidget(self.details);self.details.hide();self.show_tech.toggled.connect(self.details.setVisible)
        self.notes=QPlainTextEdit();self.notes.setPlaceholderText(ui('Локальная заметка просмотра. Маски, связи и проверочные оценки не изменяются.'));self.notes.setMaximumHeight(45);layout.addWidget(self.notes)
        self.position=QLabel();self.position.setWordWrap(True);layout.addWidget(self.position)
        for w in (self.z,self.x,self.y,self.contrast):w.valueChanged.connect(self.render)
        self.masks.toggled.connect(self.render);self.gt.toggled.connect(self.render);self.crosshair.toggled.connect(self.render);self.zoom.valueChanged.connect(self.set_zoom);self.fit.clicked.connect(self.fit_view)
        self.prev.clicked.connect(lambda:self.step(-1));self.next.clicked.connect(lambda:self.step(1));self.center.clicked.connect(self.center_selected);self.surface.clicked.connect(self.show_surface);self.ambiguity.clicked.connect(self.next_ambiguity)
        # WidgetWithChildrenShortcut plus focus guards prevents stealing notes/input.
        for key,fn in [('M',self.masks.toggle),('G',lambda:self.gt.toggle() if self.gt.isEnabled() else None),('[',lambda:self.z.setValue(self.z.value()-1)),(']',lambda:self.z.setValue(self.z.value()+1)),('F',self.fit_view),('+',lambda:self.zoom.setValue(self.zoom.value()+.1)),('-',lambda:self.zoom.setValue(self.zoom.value()-.1))]:
            shortcut=QShortcut(QKeySequence(key),self);shortcut.setContext(Qt.WidgetWithChildrenShortcut);shortcut.activated.connect(lambda fn=fn:self.shortcut(fn))
        for button in self.findChildren(QtWidgets.QPushButton):button.setAutoDefault(False);button.setDefault(False)
        self.render()
        from .route_layout import fit_available,guard_form_wheels
        fit_available(self,1200,760);guard_form_wheels(self)
    def activate_canvas(self,canvas):self.active_canvas=canvas
    def set_zoom(self,value):
        for group in self.canvases:
            for canvas in group:canvas.set_zoom(value)
    def fit_view(self):
        self.zoom.setValue(1.)
        for group in self.canvases:
            for canvas in group:canvas.fit()
    def shortcut(self,fn):
        from PySide6.QtWidgets import QApplication, QAbstractSpinBox
        from .qt_text import QLineEdit
        if isinstance(QApplication.focusWidget(),(QtWidgets.QPlainTextEdit,QtWidgets.QLineEdit,QAbstractSpinBox)):return
        fn()
    def pick(self,j,orientation,x,y):
        if not 0<=j<len(self.arrays) or orientation not in ('XY','XZ','YZ'):return
        z=self.z.value()-self.z0;yy=self.y.value();xx=self.x.value()
        if orientation=='XY':xx,yy=x,y
        elif orientation=='XZ':xx,z=x,y
        else:yy,z=x,y
        shape=self.arrays[j]['labels'].shape
        if not(0<=z<shape[0] and 0<=yy<shape[1] and 0<=xx<shape[2]):return
        self.z.blockSignals(True);self.y.blockSignals(True);self.x.blockSignals(True);self.z.setValue(z+self.z0);self.y.setValue(yy);self.x.setValue(xx)
        for w in (self.z,self.y,self.x):w.blockSignals(False)
        id_=int(self.arrays[j]['labels'][z,yy,xx])
        if j and id_:
            overlap=self.arrays[0]['labels'][self.arrays[j]['labels']==id_];ids,count=np.unique(overlap[overlap>0],return_counts=True);id_=int(ids[count.argmax()]) if len(ids) else 0
        self.selected=id_;self.render()
    def step(self,amount):
        ids=[r['global_id'] for r in self.arrays[0]['objects'] if not r['halo_only']]
        if not ids:return
        i=ids.index(self.selected) if self.selected in ids else (-1 if amount>0 else 0);self.selected=ids[(i+amount)%len(ids)];self.center_selected()
    def center_selected(self):
        if not self.selected:return
        z,y,x=np.nonzero(self.arrays[0]['labels']==self.selected)
        if not len(z):return
        z=int(np.median(z));y=int(np.median(y));x=int(np.median(x))
        for widget,value in ((self.z,z+self.z0),(self.y,y),(self.x,x)):widget.blockSignals(True);widget.setValue(value);widget.blockSignals(False)
        self.render()
        for group in self.canvases:
            for canvas,point in zip(group,((x,y),(x,z),(y,z))):canvas.center_on(*point)
    def next_ambiguity(self):
        a=self.arrays[0];d=a['diagnostics'];ledger=d.get('solution',{}).get('uncertainties',[])
        if not ledger:self.analysis.setText(ui('Неопределённых графовых связей нет.') if a['unit']['method']!='U0' else ui('Для uSegment3D неопределённость связей не оценена; доступны перекрытия масок и изменения границ.'));return
        current=getattr(self,'ambiguity_index',-1)+1;self.ambiguity_index=current%len(ledger);item=ledger[self.ambiguity_index]
        edges=a['edges']
        edge=next(e for e in edges if e['id']==item['edge']);mapping=d['local_global_map'];self.selected=next(m['global_id'] for m in mapping if m['node_id']==edge['a']);self.center_selected();self.details.setPlainText(json.dumps(dict(uncertainty=item,edge=edge),ensure_ascii=False,indent=2));self.show_tech.setChecked(True)
        nodes=a['nodes'];left,right=nodes[edge['a']],nodes[edge['b']];g=a['unit']['grid'];spacing=g['spacing_zyx_um'];first=g['core_indices'][0]
        p=[n['center_um'][2]/spacing[2]-.5 for n in (left,right)];q=[n['center_um'][1]/spacing[1]-.5 for n in (left,right)];zz=[n['z']-first for n in (left,right)]
        for canvas,coords in zip(self.canvases[0],(((p[0],q[0]),(p[1],q[1])),((p[0],zz[0]),(p[1],zz[1])),((q[0],zz[0]),(q[1],zz[1])))):canvas.lines=[(*coords,'#ffb347')];canvas.update()
        self.analysis.setText(ui('Неподтверждённая связь: Z ')+str(left['source_z'])+' → '+str(right['source_z'])+' · IoU '+format(edge['IoU'],'.3f')+ui(' · расстояние ')+format(edge['d_um'],'.3f')+ui(' мкм. Пунктир — проекция связи, маски не изменены.'))
    def render(self,*_):
        if not self.arrays:return
        z=self.z.value()-self.z0;y=self.y.value();x=self.x.value();spacing=self.arrays[0]['unit']['grid']['spacing_zyx_um'];primary=self.arrays[0]['labels'];object_mask=primary==self.selected if self.selected else None
        self.position.setText(ui('Физические центры: Z={0:.3f} µm · Y={1:.3f} µm · X={2:.3f} µm. Шаг Z/Y/X, мкм: ', ((self.z.value() + 0.5) * spacing[0]), ((y + 0.5) * spacing[1]), ((x + 0.5) * spacing[2]))+join_text(', ', (format(v,'.4g') for v in spacing)))
        for j,a in enumerate(self.arrays):
            selected=self.selected
            if j and self.selected:
                ids,count=np.unique(a['labels'][object_mask],return_counts=True);positive=ids>0;selected=int(ids[positive][count[positive].argmax()]) if positive.any() else 0
            views=[(a['image'][z],a['labels'][z],None if a['truth'] is None else a['truth'][z],(spacing[1],spacing[2])),(a['image'][:,y,:],a['labels'][:,y,:],None if a['truth'] is None else a['truth'][:,y,:],(spacing[0],spacing[2])),(a['image'][:,:,x],a['labels'][:,:,x],None if a['truth'] is None else a['truth'][:,:,x],(spacing[0],spacing[1]))]
            for canvas,(image,labels,truth,step),point in zip(self.canvases[j],views,((x,y),(x,z),(y,z))):
                grey=np.clip(image*self.contrast.value()*220,0,255).astype(np.uint8);rgb=np.repeat(grey[...,None],3,2)
                if self.masks.isChecked():
                    colors=np.stack([(labels*67+29)%200+40,(labels*103+47)%200+40,(labels*157+83)%200+40],2).astype(np.uint8);mask=labels>0;rgb[mask]=(rgb[mask]*.45+colors[mask]*.55).astype(np.uint8)
                    if selected:rgb[labels==selected]=[255,90,50]
                if self.gt.isChecked() and truth is not None:
                    border=(truth>0)&((truth!=ndimage.minimum_filter(truth,size=3))|(truth!=ndimage.maximum_filter(truth,size=3)));rgb[border]=[255,255,0]
                arr=np.ascontiguousarray(rgb);q=QImage(arr.data,arr.shape[1],arr.shape[0],arr.strides[0],QImage.Format_RGB888).copy();canvas.set_image(q,labels.shape,step,point if self.crosshair.isChecked() else None)
        obj=next((r for r in self.arrays[0]['objects'] if r['global_id']==self.selected),None)
        self.object.setText((ui('Глобальный ID ')+str(self.selected)+' · '+str(obj['voxels_core'])+ui(' вокселей core · ')+format(obj['voxel_occupancy_um3'],'.3f')+ui(' µm³ · граница Z: ')+(ui('касается') if obj['censored_Z'] else ui('не касается'))+ui(' · граница XY: ')+(ui('касается') if obj['XY_border'] else ui('не касается'))) if obj else ui('Объект не выбран. Щёлкните по маске.'))
        self.details.setPlainText(json.dumps({k:v for k,v in self.arrays[0]['diagnostics'].items() if k not in ('local_global_map','overlap','solution')},ensure_ascii=False,indent=2)[:3000])
        if self.arrays[0]['unit']['method']=='U0' and not getattr(self,'ambiguity_index',None):
            d=self.arrays[0]['diagnostics'];self.analysis.setText(ui('uSegment3D: неопределённость связей не оценена. Изменение исходного foreground: добавлено ')+str(d['foreground_added'])+ui(', удалено ')+str(d['foreground_removed'])+ui(' вокселей.'))
    def show_surface(self):
        if not self.selected or self.task and self.task.isRunning():return
        a=self.arrays[0];selected=self.selected
        def build():return display_surface(a['context_labels'],a['unit']['grid'],selected)
        self.surface.setEnabled(False);self.task=Task(build,self)
        def show(value):
            self.surface.setEnabled(True);self.mesh_dialog=QDialog(self);self.mesh_dialog.setWindowTitle(ui('Поверхность выбранной маски'));v=QVBoxLayout(self.mesh_dialog);label=QLabel(ui('Только наблюдаемая область. ')+(ui('Объект касается границы: поверхность открытая, искусственные крышки не добавлены.') if value['boundary_contact'] else ui('Поверхность построена по наблюдаемому окружению объекта.'))+ui(' Не является измерением ткани.'));label.setWordWrap(True);v.addWidget(label);v.addWidget(Mesh(value['vertices'],value['faces']));self.mesh_dialog.resize(650,650);self.mesh_dialog.show()
        def failed(error):self.surface.setEnabled(True);self.analysis.setText(ui('Поверхность не построена: ')+diagnostic(error)+ui(' Сечения остаются доступны.'));self.details.setPlainText(diagnostic(error))
        self.task.done.connect(show);self.task.failed.connect(failed);self.task.start()
    def closeEvent(self,event):
        if self.task and self.task.isRunning():event.ignore();return
        event.accept()

def display_surface(labels,grid,selected):
    from skimage.measure import marching_cubes
    mask=labels==selected;require(selected and mask.any(),'XV_MESH_EMPTY',ui('Выберите существующий global ID.'))
    occupied=[np.flatnonzero(mask.any(axis=tuple(j for j in range(3) if j!=i))) for i in range(3)]
    lo=np.maximum([v[0]-1 for v in occupied],0);hi=np.minimum([v[-1]+2 for v in occupied],mask.shape)
    patch=mask[tuple(slice(a,b) for a,b in zip(lo,hi))]
    require(patch.size<=16*1024**2,'XV_MESH_BUDGET',ui('Объект превышает бюджет поверхности; используйте linked slices.'))
    require(min(patch.shape)>=2 and not patch.all(),'XV_MESH_NO_OBSERVED_CONTOUR',ui('Для поверхности недостаточно наблюдаемого окружения; используйте linked slices.'))
    spacing=np.asarray(grid['spacing_zyx_um']);vertices,faces,_,_=marching_cubes(patch.astype(np.uint8),.5,spacing=spacing)
    require(len(faces)<=200000,'XV_MESH_BUDGET',ui('Поверхность превышает бюджет просмотра.'))
    vertices+=(lo+.5)*spacing+np.asarray(grid['origin_zyx_um'])
    return dict(vertices=vertices,faces=faces,boundary_contact=any(v[0]==0 or v[-1]==mask.shape[i]-1 for i,v in enumerate(occupied)))

class Mesh(QWidget):
    def __init__(self,vertices,faces):
        super().__init__();self.setMinimumSize(400,400);z,y,x=vertices.T;self.xy=np.stack([x-.55*y,z+.35*y],1);self.faces=faces
    def paintEvent(self,event):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#161d28'));span=np.maximum(np.ptp(self.xy,axis=0),1);scale=min((self.width()-40)/span[0],(self.height()-40)/span[1]);xy=(self.xy-(self.xy.max(0)+self.xy.min(0))/2)*scale+[self.width()/2,self.height()/2];p.setPen(Qt.NoPen)
        for k,f in enumerate(self.faces[::max(1,len(self.faces)//25000)]):
            p.setBrush(QColor(75+k%60,145+k%65,195+k%45));p.drawPolygon(QPolygonF([QPointF(float(x),float(y)) for x,y in xy[f]]))
        p.end()
