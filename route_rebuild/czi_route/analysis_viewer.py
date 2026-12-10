"""Read-only physical inspector for Analysis, independent of a server."""

from .ui_text import ui, join_text, diagnostic
import json
from pathlib import Path
import numpy as np
import tifffile
from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QImage,QShortcut,QKeySequence
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QAbstractSpinBox, QApplication
from PySide6 import QtWidgets
from .qt_text import QDialog, QLabel, QCheckBox, QSpinBox, QDoubleSpinBox, QPushButton, QPlainTextEdit, QLineEdit
from .xy_volume_canvas import SliceCanvas
from .analysis_contracts import *
from .adaptive_ui import Task
from .route_layout import fit_available,guard_form_wheels


def load_inspection(root,object_key=None,unit_key=None,*,label_id=None):
    require(label_id is None or (unit_key and not object_key and type(label_id) is int and 0<label_id<2**32),
            'ANALYSIS_OBJECT_MISSING',ui('Исходный ID объекта должен относиться к выбранной единице.'))
    root=Path(root)
    if (root/'ledger.json').exists():
        from .analysis import read_run,read_unit
        from .analysis_sources import load_unit
        p,l,_=read_run(root);found=None
        for u in p['units']:
            if unit_key and u['key']!=unit_key or l['units'][u['key']]['state']!='DONE':continue
            r,rows=read_unit(root,u,objects=True)
            chosen=next((o for o in rows if o['object_key']==object_key),None) if object_key else (rows[0] if rows else None)
            if label_id is not None:chosen=next((o for o in rows if o['id']==label_id),None)
            if (object_key or label_id is not None) and chosen is None:continue
            found=(u,r,rows,chosen);break
        if not found and p.get('scene_review_required') and unit_key and not object_key:
            unit=next((item for item in p['units'] if item['key']==unit_key and item['target']=='488_soma'
                       and item['state']=='READY' and l['units'][unit_key]['state']!='DONE'),None)
            if unit:
                labels,support=load_unit(unit)
                rows=[];chosen=None
                if label_id is not None:
                    from .analysis_geometry import measure
                    rows,_=measure(labels,support,unit['grid'],max_mesh_voxels=0)
                    chosen=next((o for o in rows if o['id']==label_id),None)
                    require(chosen,'ANALYSIS_OBJECT_MISSING',ui('Исходный ID отсутствует в маске AF488.'))
                return dict(unit=unit,result=dict(guard=dict(frame=None),domains={}),objects=rows,selected=chosen,
                            labels=labels,support=support,native=unit.get('native'),tissue=None,tissue_reason=None,portable=False)
        require(found,'ANALYSIS_OBJECT_MISSING',ui('Выбранный объект/сцена недоступен в этой версии.'));u,r,rows,chosen=found
        cache=r.get('view_cache');folder=root/'units'/u['key']
        if cache:
            labels=tifffile.imread(folder/cache['labels']['file']);support=tifffile.imread(folder/cache['support']['file'])
        else:labels,support=load_unit(u)
    else:
        from .analysis_report import validate_report
        p=validate_report(root/'report.json');found=None
        for o in iter_rows(root/'tables',p['object_table']):
            if object_key and o['object_key']!=object_key:continue
            if unit_key and o['source_unit_key']!=unit_key:continue
            if label_id is not None and o['id']!=label_id:continue
            found=o;break
        chosen=found;u=next((v for v in p['source_plan']['units'] if v['key']==(chosen['source_unit_key'] if chosen else unit_key)),None);require(u and (found or unit_key and label_id is None),'ANALYSIS_OBJECT_MISSING',ui('Объект/сцена отсутствует в переносимой таблице.'));folder=root/'view-cache'/u['key']
        if not (folder/'labels.ome.tif').is_file() or not (folder/'support.ome.tif').is_file():
            # Only the report's exact containing run is eligible. Never follow
            # arbitrary archived absolute locators or silently open another run.
            local=root.parent.parent
            if root.parent.name=='reports' and local.name==p['run_id'] and (local/'ledger.json').is_file():
                from .analysis import plan
                saved=plan(local)
                require(saved['id']==p['plan_id'] and saved['run_id']==p['run_id'],'ANALYSIS_REPORT_CHANGED',ui('Локальный результат другого плана.'))
                return load_inspection(local,object_key=object_key,unit_key=u['key'],label_id=label_id)
            require(False,'ANALYSIS_VIEW_CACHE_MISSING',ui('Числа сохранены; для этой сцены нужен исходный результат или дополнительный3D-кэш.'))
        rows=[o for o in iter_rows(root/'tables',p['object_table']) if o['source_unit_key']==u['key']]
        labels=tifffile.imread(folder/'labels.ome.tif');support=tifffile.imread(folder/'support.ome.tif');r=dict(guard=dict(frame=None),domains={})
        # Portable profile bindings are enough to reconstruct the rectangular overlay.
        from .measurement_guard import evaluate
        native=u.get('native') or {};r['guard']=evaluate(rows,support,u['grid'],u['target'],p['source_plan']['profiles'].get('guard'),native_pitch_zyx=native.get('spacing_zyx_um'),coordinate_error_xyz_um=native.get('coordinate_error_xyz_um'))
    if labels.ndim==2:labels=labels[None]
    if support.ndim==2:support=support[None]
    from .analysis_domains import tissue_array
    try:tissue,tissue_reason=tissue_array((p.get('profiles') or p.get('source_plan',{}).get('profiles',{})).get('tissue'),u,labels.shape)
    except (OSError,RouteError):tissue=None;tissue_reason='TISSUE_MAP_NOT_AVAILABLE_IN_PORTABLE_CACHE'
    return dict(unit=u,result=r,objects=rows,selected=chosen,labels=labels,support=support,native=u.get('native'),tissue=tissue,tissue_reason=tissue_reason,portable=not (root/'ledger.json').exists())


def display_native(unit,labels,z):
    """Only the display is footprint-averaged. Numeric raw comes from the adapter."""
    from .analysis_native import NativeReader,Transfer
    require(unit.get('native'),'NATIVE_RAW_NOT_AVAILABLE',ui('Нужен original CZI/native raw.'))
    with NativeReader(unit['native']) as reader:
        t=Transfer(unit['grid'],labels.shape,reader);image=reader.plane(z).astype(float);weighted=t.X.T.dot(t.Y.T.dot(image).T).T;mass=np.asarray(t.Y.sum(0)).ravel()[:,None]*np.asarray(t.X.sum(0)).ravel()[None,:]
        return np.divide(weighted,mass,out=np.zeros_like(weighted),where=mass>0).astype(np.float32)

def anatomical_raw_views(unit, labels, position, *, cache_bytes=64*1024**2):
    """Native footprint display on acquired planes only, with a bounded cache.

    For a large scene retain just XY and two orthogonal sections. A single
    deterministic intensity scale is sampled independently of the cursor.
    No W, overview or numerical measurement is consulted.
    """
    from .analysis_native import NativeReader,Transfer
    from .analysis_contracts import check_binding
    z,y,x=position;zs=unit['grid']['context_source_z'];shape=labels.shape
    require(unit.get('native'),'NATIVE_RAW_NOT_AVAILABLE',ui('Нужен original CZI/native raw.'))
    stack=np.full(shape,np.nan,np.float32) if labels.size*4<=cache_bytes else None
    xy=np.full(shape[1:],np.nan,np.float32);xz=np.full((shape[0],shape[2]),np.nan,np.float32);yz=np.full((shape[0],shape[1]),np.nan,np.float32)
    samples=[];available=[]
    with NativeReader(unit['native']) as reader:
        t=Transfer(unit['grid'],shape,reader)
        mass=np.asarray(t.Y.sum(0)).ravel()[:,None]*np.asarray(t.X.sum(0)).ravel()[None,:]
        for i,source_z in enumerate(zs):
            if source_z not in unit['native']['source_z']:continue
            raw=reader.plane(source_z).astype(float);weighted=t.X.T.dot(t.Y.T.dot(raw).T).T
            plane=np.divide(weighted,mass,out=np.full_like(weighted,np.nan),where=mass>0).astype(np.float32)
            if stack is not None:stack[i]=plane
            if source_z==z:xy=plane
            xz[i]=plane[y];yz[i]=plane[:,x];available.append(source_z)
            sample=plane.ravel()[::max(1,plane.size//4096)];samples.append(sample[np.isfinite(sample)])
    check_binding(unit['native']['file'])
    finite=np.concatenate(samples) if samples else np.empty(0,np.float32)
    require(finite.size>0,'NATIVE_RAW_NOT_AVAILABLE',ui('Нет доступных приобретённых RAW-слоёв.'))
    low,high=np.percentile(finite,[1,99.8],method='linear')
    return dict(stack=stack,position=position,sections=(xy,xz,yz),available=available,scale=(float(low),float(high)))


class SourceZSpin(QSpinBox):
    """Acquired plane navigation never invents an unobserved Z layer."""
    def setSourceZ(self,values):
        self.source_z=list(values);self.setRange(values[0],values[-1]);self.setValue(values[0])
    def stepBy(self,steps):
        i=self.source_z.index(self.value());super().setValue(self.source_z[max(0,min(len(self.source_z)-1,i+steps))])
    def setValue(self,value):
        if hasattr(self,'source_z'):value=min(self.source_z,key=lambda z:(abs(z-value),z))
        super().setValue(value)
    def valueFromText(self,text):
        value=super().valueFromText(text)
        return min(self.source_z,key=lambda z:(abs(z-value),z)) if hasattr(self,'source_z') else value


def physical_section(array,source_z,axis,index):
    """Display acquired Z at its physical pitch, leaving gaps unobserved."""
    plane=array[:,index,:] if axis==1 else array[:,:,index]
    if source_z==list(range(source_z[0],source_z[-1]+1)):return plane,None
    result=np.zeros((source_z[-1]-source_z[0]+1,plane.shape[1]),plane.dtype)
    positions=np.asarray(source_z)-source_z[0];result[positions]=plane;missing=np.ones(result.shape[0],bool);missing[positions]=False
    return result,missing


def label_contours(labels):
    edge=np.zeros(labels.shape,bool)
    edge[[0,-1],:]=True;edge[:,[0,-1]]=True
    vertical=labels[1:]!=labels[:-1]
    horizontal=labels[:,1:]!=labels[:,:-1]
    edge[1:]|=vertical;edge[:-1]|=vertical
    edge[:,1:]|=horizontal;edge[:,:-1]|=horizontal
    return edge & (labels>0)


class AnalysisInspector(QDialog):
    reviewAttested=Signal(object)
    def __init__(self,data,parent=None,*,scene_review=False,anatomical_review=False,navigation=None):
        super().__init__(parent);self.data=data;self.labels=data['labels'];self.rows=data['objects'];self.selected=(data['selected'] or {}).get('id',0);self.native_cache={};self.native_failed=set();self.native_errors={};self.task=None;self.closing=False;self.setWindowTitle(ui('COMPASS · Анализ · объект и физическая область'))
        layout=QVBoxLayout(self);u=data['unit'];self.note=QLabel(u['scene_id']+' · '+u['target']+' · '+u.get('method','')+ui('\nXY/XZ/YZ в мкм. M — маски; [ / ] — Z; G — guard; F — вписать; щелчок — объект. Маски доступны только для просмотра.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        if u.get('received_subset') and not u.get('native'):self.note.setText(self.note.text()+ui('\nNative raw не привязан: показана геометрия полученных масок, не флуоресценция.'))
        row=QHBoxLayout();self.masks=QCheckBox(ui('Маски · M'));self.masks.setChecked(True);self.guard=QCheckBox('Guard · G');self.guard.setChecked(True);self.tissue=QCheckBox(ui('Ткань · T'));self.tissue.setEnabled(data.get('tissue') is not None);self.tissue.setToolTip(data.get('tissue_reason') or ui('Зарегистрированная область ткани'));self.qc=QCheckBox('QC · Q');self.raw=QCheckBox('Native raw · XY');self.z=QSpinBox();self.y=QSpinBox();self.x=QSpinBox();self.zoom=QDoubleSpinBox();self.zoom.setRange(.25,16);self.zoom.setSingleStep(.1);self.zoom.setValue(1);self.fit=QPushButton(ui('Вписать · F'))
        g=u['grid'];self.z.deleteLater();self.z=SourceZSpin();self.z.setSourceZ(g['context_source_z']);self.y.setRange(0,self.labels.shape[1]-1);self.x.setRange(0,self.labels.shape[2]-1)
        for w in (self.masks,self.guard,self.tissue,self.qc,self.raw):row.addWidget(w)
        self.anatomical_review=bool(anatomical_review);self.scene_review=scene_review or anatomical_review
        self.raw_scene=None;self.raw_scene_error=None;self.raw_seen=False;self.mask_seen=False;self.raw_request=None
        if scene_review and not anatomical_review:
            self.setWindowTitle('QC AF488 · '+u['scene_id'])
            self.masks.setText(ui('Контуры · M'))
            self.note.setText(u['scene_id']+ui(' · AF488\nNative RAW в XY. Контуры в XY/XZ/YZ. M — показать или скрыть контуры, [ / ] — Z, F — вписать.'))
            native=data.get('native') or {}
            self.raw.setEnabled(bool(native.get('file')))
            self.raw.setChecked(self.raw.isEnabled())
            self.core_outline=QCheckBox(ui('Границы CORE'));self.core_outline.setChecked(True);row.addWidget(self.core_outline)
            self.core_outline.toggled.connect(self.render)
        if self.anatomical_review:
            self.setObjectName('anatomicalSceneInspector');self.setProperty('compassLiveTranslation',True)
            self.setWindowTitle(ui('Анатомический QC · отдельная сцена')+' · '+u['scene_id']+' · '+u['target'])
            self.note.setText(u['scene_id']+' · '+u['target']+ui('\nNative RAW и маски отдельной сцены в XY/XZ/YZ. Исходные Z, физический масштаб. M — маски, [ / ] — Z, F — вписать.'))
            self.raw.setText(ui('Native RAW · XY/XZ/YZ'))
            self.raw.setEnabled(bool(data['anatomical_inspection']['raw_available']));self.raw.setChecked(self.raw.isEnabled())
            self.contours=QCheckBox(ui('Только контуры'));self.contours.setChecked(True);row.addWidget(self.contours);self.contours.toggled.connect(self.render)
            self.guard.hide();self.guard.setChecked(False);self.tissue.hide();self.qc.hide()
            self.core_outline=QCheckBox(ui('Границы CORE'));self.core_outline.setChecked(True);row.addWidget(self.core_outline);self.core_outline.toggled.connect(self.render)
        row.addStretch();self.show_details=QCheckBox(ui('Подробности'));row.addWidget(self.show_details);layout.addLayout(row);row=QHBoxLayout()
        for w in (QLabel('Source Z'),self.z,QLabel('Y'),self.y,QLabel('X'),self.x,QLabel(ui('Увеличение') if self.anatomical_review else ui('Масштаб')),self.zoom,self.fit):row.addWidget(w)
        layout.addLayout(row);self.canvases=[]
        for name in ('XY','XZ','YZ'):
            layout.addWidget(QLabel(name+ui(' · физические пропорции')));canvas=SliceCanvas();canvas.setMinimumHeight(70 if name!='XY' else 120);self.canvases.append(canvas);layout.addWidget(canvas,2 if name=='XY' else 1);canvas.selected.connect(lambda x,y,n=name:self.pick(n,x,y));canvas.layerRequested.connect(self.z.stepBy);canvas.zoomRequested.connect(self.zoom.setValue)
        self.description=QLabel();self.description.setWordWrap(True);layout.addWidget(self.description);self.raw_status=QLabel();self.raw_status.setWordWrap(True);layout.addWidget(self.raw_status);self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(105);layout.addWidget(self.details);self.details.hide();self.show_details.toggled.connect(self.details.setVisible)
        if scene_review:self.raw_status.setMinimumHeight(self.raw_status.fontMetrics().height()*2)
        actions=QHBoxLayout()
        self.export_image=QPushButton(ui('Сохранить текущий вид PNG с координатами…'))
        self.export_image.clicked.connect(self.save_image)
        actions.addWidget(self.export_image)
        if self.anatomical_review:
            self.attest_button=QPushButton(ui('Подтвердить просмотр этой сцены'));self.attest_button.setObjectName('aqSceneViewed');self.attest_button.clicked.connect(self.attest)
            actions.addWidget(self.attest_button)
            from .ui_language import LanguageSelector,application_language
            self.language=LanguageSelector(application_language());actions.addWidget(self.language)
        actions.addStretch()
        close_button=QPushButton(ui('Закрыть'))
        close_button.setObjectName('analysisInspectorClose')
        close_button.clicked.connect(self.close)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        if data['selected']:
            context=data['selected']['context']
            a=np.array(context['anchor_xyz_um']);p=np.array(g['spacing_zyx_um'])[::-1];origin=np.array(g['origin_xyz_um'])
            x,y,z=map(int,np.floor((a-origin)/p))
            if self.scene_review and context.get('occupied_source_z'):
                z=min(context['occupied_source_z'],key=lambda acquired:(abs(acquired-z),acquired))
                points=np.argwhere(self.labels[g['context_source_z'].index(z)]==self.selected)
                if len(points):
                    y,x=map(int,points[np.argmin(np.sum((points-[y,x])**2,axis=1))])
            self.z.setValue(z);self.y.setValue(y);self.x.setValue(x)
        else:
            initial_z=g['core_source_z'] if self.scene_review else g['context_source_z']
            self.z.setValue(initial_z[len(initial_z)//2]);self.y.setValue(self.labels.shape[1]//2);self.x.setValue(self.labels.shape[2]//2)
        if self.anatomical_review and navigation:
            if navigation.get('source_z') in g['context_source_z']:self.z.setValue(navigation['source_z'])
            for name,spin in (('x',self.x),('y',self.y)):
                if type(navigation.get(name)) is int:spin.setValue(navigation[name])
        for w in (self.masks,self.guard,self.tissue,self.qc):w.toggled.connect(self.render)
        self.raw.toggled.connect(self.raw_changed)
        for w in (self.z,self.y,self.x):w.valueChanged.connect(self.render)
        self.zoom.valueChanged.connect(lambda v:[c.set_zoom(v) for c in self.canvases]);self.fit.clicked.connect(self.fit_view)
        for key,fn in [('M',self.masks.toggle),('G',self.guard.toggle),('T',self.tissue.toggle),('Q',self.qc.toggle),('[',lambda:self.z.stepBy(-1)),(']',lambda:self.z.stepBy(1)),('F',self.fit_view)]:
            shortcut=QShortcut(QKeySequence(key),self);shortcut.setContext(Qt.WidgetWithChildrenShortcut);shortcut.activated.connect(lambda fn=fn:self.shortcut(fn))
        self.render()
        fit_available(self,1150,880);guard_form_wheels(self)
    def shortcut(self,fn):
        if isinstance(QApplication.focusWidget(),(QtWidgets.QLineEdit,QAbstractSpinBox,QtWidgets.QPlainTextEdit)):return
        fn()
    def fit_view(self):self.zoom.setValue(1);[c.fit() for c in self.canvases]
    def raw_changed(self,*_):
        self.native_failed.clear();self.native_errors.clear();self.raw_scene_error=None;self.render();self.load_raw()
    def position(self):return self.z.value(),self.y.value(),self.x.value()
    def _scene_ready(self):
        return self.raw_scene is not None and (self.raw_scene['stack'] is not None or self.raw_scene['position']==self.position())
    def load_scene_raw(self):
        if not self.raw.isChecked() or not self.raw.isEnabled() or self._scene_ready() or self.raw_scene_error or self.task and self.task.isRunning():return
        position=self.position();self.raw_request=position
        self.task=Task(lambda:anatomical_raw_views(self.data['unit'],self.labels,position),self)
        self.task.done.connect(self.received_scene_raw);self.task.failed.connect(self.failed_scene_raw);self.task.finished.connect(self.finish_raw);self.task.start()
    def received_scene_raw(self,v):self.raw_scene=v;self.render()
    def failed_scene_raw(self,error):self.raw_scene_error=str(error);self.render()
    def attest(self):
        if not self.anatomical_review or not self.attest_button.isEnabled():return
        z,y,x=self.position();self.reviewAttested.emit(dict(source_z=z,x=x,y=y,label_id=self.selected if any(r['id']==self.selected for r in self.rows) else None,
            raw_display_state='NATIVE_RAW_DISPLAYED' if self.raw_seen else 'MASK_ONLY'))
        self.close()
    def load_raw(self):
        if self.anatomical_review:self.load_scene_raw();return
        z=self.z.value()
        if not self.raw.isChecked() or z in self.native_cache or z in self.native_failed or self.task and self.task.isRunning():return
        unit=self.data['unit'];labels=self.labels;self.task=Task(lambda:display_native(unit,labels,z),self)
        self.task.done.connect(lambda a:self.received_raw(z,a));self.task.failed.connect(lambda e:self.failed_raw(z,e));self.task.finished.connect(self.finish_raw);self.task.start()
    def failed_raw(self,z,error):self.native_failed.add(z);self.native_errors[z]=str(error);self.render()
    def received_raw(self,z,a):
        self.native_cache[z]=a
        while len(self.native_cache)>3:self.native_cache.pop(next(iter(self.native_cache)))
        self.render()
    def finish_raw(self):
        if self.closing:self.close()
        elif self.anatomical_review:
            self.render();self.load_scene_raw()
        elif self.raw.isChecked() and self.z.value() not in self.native_cache and self.z.value() not in self.native_failed:self.load_raw()
    def pick(self,plane,x,y):
        zs=self.data['unit']['grid']['context_source_z'];z=zs.index(self.z.value());yy=self.y.value();xx=self.x.value()
        if plane!='XY':
            acquired=y+zs[0]
            if acquired not in zs:return
            y=zs.index(acquired)
        coord=(z,y,x) if plane=='XY' else (y,yy,x) if plane=='XZ' else (y,x,xx)
        if all(0<=i<n for i,n in zip(coord,self.labels.shape)):
            self.selected=int(self.labels[coord])
            if self.anatomical_review:
                from PySide6.QtCore import QSignalBlocker
                with QSignalBlocker(self.z),QSignalBlocker(self.y),QSignalBlocker(self.x):
                    self.z.setValue(zs[coord[0]]);self.y.setValue(coord[1]);self.x.setValue(coord[2])
            self.render()
    def render(self,*_):
        z=self.z.value();raw_status=''
        if self.anatomical_review:
            if not self.raw.isEnabled():raw_status=ui('Native RAW недоступен; просмотр геометрии масок.')
            elif self.raw_scene_error:raw_status=ui('Ошибка чтения native RAW; доступны маски.')+' · '+self.raw_scene_error
            elif self.raw.isChecked() and not self._scene_ready():raw_status=ui('Загружается native RAW для трёх ортогональных плоскостей…')
            elif self.raw.isChecked() and self._scene_ready():raw_status=ui('RAW-слои доступны: {0} из {1}. Масштаб яркости един для сцены.',len(self.raw_scene['available']),self.labels.shape[0])
        elif self.raw.isChecked() and z in self.native_errors:
            raw_status=ui('Native RAW недоступен · ')+self.native_errors[z]
            if self.scene_review:
                raw_status+=ui(' · показаны контуры') if self.masks.isChecked() else ui(' · контуры скрыты')
            else:
                raw_status+=ui(' · показаны маски') if self.masks.isChecked() else ui(' · маски скрыты')
        elif self.raw.isChecked() and z not in self.native_cache:
            raw_status=ui('Загружается native RAW для исходного Z ')+str(z)+'…'
        elif self.scene_review and not self.raw.isEnabled():
            raw_status=ui('К этой сцене не привязан native RAW.')
        self.raw_status.setText(raw_status)
        g=self.data['unit']['grid'];zs=g['context_source_z'];z=zs.index(self.z.value());y=self.y.value();x=self.x.value();pitch=g['spacing_zyx_um'];xz,gaps=physical_section(self.labels,zs,1,y);yz,_=physical_section(self.labels,zs,2,x);planes=[self.labels[z],xz,yz];spacings=[pitch[1:],(pitch[0],pitch[2]),(pitch[0],pitch[1])];frame=self.data['result']['guard'].get('frame');origin=np.array(g['origin_xyz_um']);lo=np.array(frame['lower_xyz_um']) if frame else None;hi=np.array(frame['upper_xyz_um']) if frame else None
        raw_planes=None
        if self.anatomical_review and self.raw.isChecked() and self._scene_ready():
            scene=self.raw_scene;stack=scene['stack']
            if stack is not None:raw_planes=(stack[z],physical_section(stack,zs,1,y)[0],physical_section(stack,zs,2,x)[0])
            else:raw_planes=scene['sections']
            if np.isfinite(raw_planes[0]).any():self.raw_seen=True
        support_planes=None
        if self.anatomical_review:
            support=self.data['support'];support_planes=(support[z],physical_section(support,zs,1,y)[0],physical_section(support,zs,2,x)[0])
            if self.masks.isChecked():self.mask_seen=True
        for j,(canvas,labels,spacing) in enumerate(zip(self.canvases,planes,spacings)):
            grey=np.full(labels.shape,.12,np.float32)
            if raw_planes is not None:
                low,high=self.raw_scene['scale'];a=raw_planes[j]
                grey=np.where(np.isfinite(a),np.clip((a-low)/max(high-low,1e-6),0,1),.12)
            elif j==0 and self.raw.isChecked() and self.z.value() in self.native_cache:
                a=self.native_cache[self.z.value()];low,high=np.percentile(a,[1,99.8],method='linear');grey=np.clip((a-low)/max(high-low,1e-6),0,1)
            rgb=np.repeat((grey[...,None]*200).astype(np.uint8),3,axis=2)
            if self.tissue.isChecked() and self.data.get('tissue') is not None:
                tissue=self.data['tissue'];view=tissue[z] if j==0 else physical_section(tissue,zs,1,y)[0] if j==1 else physical_section(tissue,zs,2,x)[0];rgb[view]=(rgb[view]*.75+np.array([70,110,195])*.25).astype(np.uint8)
            if self.masks.isChecked():
                mask=label_contours(labels) if self.scene_review and (not self.anatomical_review or self.contours.isChecked()) else labels>0
                rgb[mask]=(rgb[mask]*.35+np.array([40,185,120])*.65).astype(np.uint8)
                if self.qc.isChecked():
                    colors={'BAD':[230,65,70],'UNKNOWN':[140,145,160],'WARN':[220,160,50],'GOOD':[40,185,120]}
                    for r in self.rows:
                        state=r.get('QC',{}).get('state','UNKNOWN');rgb[mask & (labels==r['id'])]=colors[state]
                if self.selected:rgb[mask & (labels==self.selected)]=[255,194,50]
            if support_planes is not None:rgb[~support_planes[j].astype(bool)]=[65,45,80]
            if raw_planes is not None:rgb[~np.isfinite(raw_planes[j]) & (labels==0)]=[65,45,80]
            if j and gaps is not None:rgb[gaps]=[65,45,80]
            image=QImage(np.ascontiguousarray(rgb).data,rgb.shape[1],rgb.shape[0],rgb.shape[1]*3,QImage.Format_RGB888).copy();canvas.set_image(image,labels.shape,spacing);canvas.lines=[]
            if frame and self.guard.isChecked():
                L=(lo-origin)/np.array(pitch)[::-1]-.5;H=(hi-origin)/np.array(pitch)[::-1]-.5;L[2]-=g['context_source_z'][0];H[2]-=g['context_source_z'][0];a,b=(0,1) if j==0 else (0,2) if j==1 else (1,2);corners=[(L[a],L[b]),(H[a],L[b]),(H[a],H[b]),(L[a],H[b])]
                canvas.lines=[(corners[k],corners[(k+1)%4],'#ffe27a') for k in range(4)]
            if j and self.scene_review and self.core_outline.isChecked():
                low,high=g['core_source_z'][0]-zs[0]-.5,g['core_source_z'][-1]-zs[0]+.5
                canvas.lines.extend([((-.5,b),(labels.shape[1]-.5,b),'#8bd5ff') for b in (low,high)])
            if self.anatomical_review:
                cx,cy=(x,y) if j==0 else (x,zs[z]-zs[0]) if j==1 else (y,zs[z]-zs[0])
                canvas.lines.extend([((cx,-.5),(cx,labels.shape[0]-.5),'#d7c1ff'),((-.5,cy),(labels.shape[1]-.5,cy),'#d7c1ff')])
            canvas.update()
        chosen=next((r for r in self.rows if r['id']==self.selected),None)
        description='ID '+str(self.selected) if self.selected else (ui('Отдельная сцена') if self.anatomical_review else ui('Обзор сцены'))
        if chosen:
            description+=' · '+(ui('полный в наблюдаемом контексте') if chosen['observed_complete'] else ui('наблюдаемый фрагмент'))
            if chosen.get('guard'):description+=' · guard '+str(chosen['guard']['category'])
        description+=' · Source Z '+str(self.z.value())
        if self.raw.isChecked():description+=ui(' · RAW в физических координатах маски')
        self.description.setText(description)
        if chosen and chosen.get('QC'):
            q=chosen['QC']
            def number(value):return ui('неизвестно') if value is None else format(value,'.5g') if isinstance(value,float) else str(value)
            self.description.setText(self.description.text()+'\nQC '+q['state']+' · h = '+number(q.get('cp_fg_support'))+' ('+number(q.get('cp_supported_voxels'))+' / '+number(q.get('cp_voxels'))+ui(' вокселей) · RAW-контраст c = ')+number(q.get('contrast'))+ui(' · крупнейшая 6-компонента g = ')+number(q.get('largest_component_fraction_6'))+ui('; компонент ')+number(q.get('components_6'))+'\n'+(join_text(' · ', (str(q[k]) for k in ('cp_reason','raw_reason','geometry_reason') if q.get(k))) or ui('Инженерные признаки рассчитаны; точность сегментации этим не доказана.')))
        if self.scene_review:
            scope='CORE' if self.z.value() in g['core_source_z'] else ui('CONTEXT вне CORE')
            self.description.setText(self.description.text()+ui(' · {0} · CORE Z {1}–{2}', (scope), (g['core_source_z'][0]), (g['core_source_z'][-1])))
        self.details.setPlainText(json.dumps(chosen or {},ensure_ascii=False,indent=2,sort_keys=True))
        if self.anatomical_review:
            ready=self.mask_seen and (not self.raw.isEnabled() or self.raw_seen or bool(self.raw_scene_error))
            self.attest_button.setEnabled(ready)
            self.attest_button.setToolTip(ui('Подтвердите показ масок; доступный RAW также должен быть просмотрен.') if not ready else ui('Просмотр не подтверждает анатомическую принадлежность.'))
            self.load_scene_raw()
        elif self.raw.isChecked() and self.z.value() not in self.native_cache:self.load_raw()
    def closeEvent(self,event):
        if self.task and self.task.isRunning():self.closing=True;event.ignore();return
        event.accept()
        if self.anatomical_review:super().reject()
    def reject(self):
        if self.task and self.task.isRunning():self.closing=True;return
        super().reject()
    def save_image(self):
        from PySide6.QtCore import QBuffer,QIODevice
        from .qt_text import QFileDialog
        import uuid
        directory=QFileDialog.getExistingDirectory(self,ui('Родительская папка нового PNG-экспорта'))
        if not directory:return
        try:
            destination=Path(directory)/('analysis-view-'+uuid.uuid4().hex);staging=destination.with_name('.'+destination.name+'.building');staging.mkdir();buffer=QBuffer();buffer.open(QIODevice.WriteOnly);require(self.grab().save(buffer,'PNG'),'ANALYSIS_IMAGE',ui('Не удалось сохранить вид.'));atomic_bytes(staging/'view.png',bytes(buffer.data()));buffer.close();selection=sealed(dict(schema='compass.analysis-view-image/1',source_unit=self.data['unit'],selected_id=self.selected,source_z=self.z.value(),x=self.x.value(),y=self.y.value(),zoom=self.zoom.value(),masks=self.masks.isChecked(),guard=self.guard.isChecked(),tissue=self.tissue.isChecked(),QC=self.qc.isChecked(),native_display=self.raw.isChecked(),display_scope='PHYSICAL_GUI_VIEW_NOT_NUMERIC_SOURCE',image_sha256=file_hash(staging/'view.png')));atomic_json(staging/'selection.json',selection);commit(staging,['view.png','selection.json'],binding=self.data['unit']['key'],kind='VIEW_IMAGE');staging.rename(destination);self.description.setText(ui('PNG и координаты сохранены: ')+str(destination))
        except Exception as error:self.description.setText(diagnostic(error))
