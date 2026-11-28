"""Five observed field supports, original object addresses and physical slices."""
from __future__ import annotations

from .ui_text import ui, join_text

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout
from PySide6 import QtWidgets
from .qt_text import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget

from . import analysis_field_geometry as G, analysis_field_inputs as F
from .analysis_summary_profiles import BROAD, PROFILES as MASK_PROFILES
from .analysis_measurement_address import export
from .analysis_viewer import SourceZSpin, label_contours
from .core import RouteError
from .route_layout import compact_combo, fit_available, guard_form_wheels
from .xy_volume_canvas import SliceCanvas

NAMES=dict(zip(G.TARGETS,('TH','NeuN','DAPI')))
PROFILES=dict(ALL_IDS=ui('Все ID'),WITHOUT_BAD=ui('Без BAD'),WITHOUT_BAD_OR_CENSORED=ui('Без BAD и усечённых'), STRICT_SCALARS=ui('Строгие маски'))
ZONE_NAMES=dict(WHOLE=ui('Вся опора'),INNER=ui('Внутри рамки цели'),OUTER=ui('Вне рамки цели'))
STATUS=dict(OBSERVED=ui('Измерено'),EMPTY_TARGET=ui('Пустые маски'),EMPTY_SUPPORT=ui('Пустая опора'),
            PARTIAL=ui('Частично'),UNAVAILABLE=ui('Недоступно'))
REASONS=dict(FIELD_LABELS_MISSING=ui('Нужно подключить файл исходных меток.'),
    FIELD_OBSERVED_MISSING=ui('Не найдена карта наблюдения одного из каналов.'),
    FIELD_REGISTRATION=ui('Нужна подтверждённая регистрация каналов на общей физической сетке.'),
    DONOR_PROFILE_MISSING=ui('Не найдена полная опись ID для профиля донора.'),
    TARGET_PROFILE_MISSING=ui('Не найдена полная опись ID для профиля цели.'),
    PASSPORT_SHA=ui('SHA файла не совпал с манифестом.'),
    PASSPORT_BYTES=ui('Размер файла не совпал с манифестом.'),
    FIELD_TIFF_AXES=ui('Оси или размеры файла не совпали с сеткой ZYX.'),
    NO_COMPLETE_GUARD_REFERENCE=ui('Для P10 нужна полная закреплённая TRAIN-разметка или проверенный эталон калибровки.'),
    IRREGULAR_GUARD_EROSION_UNQUALIFIED=ui('Для такой формы или пропуска Z рамка P10 недоступна.'),
    COORDINATE_MARGIN_UNKNOWN=ui('Нет проверенных параметров координатной погрешности.'),
    EMPTY_GUARD_DOMAIN=ui('Рамка P10 пуста.'),EMPTY_SUPPORT=ui('Опора имеет нулевой объём.'))


def caption(row):
    target, donor=NAMES[row['target']],row['donor']
    return f'{target} в {NAMES[donor]}' if donor else ui('{0} · общая CORE', (target))


class FieldPane(QWidget):
    def __init__(self, owner, make_table):
        super().__init__(owner)
        self.owner=owner
        self.source=self.field=self.viewer=None
        self.supplement=None
        self.summary_roster=None
        layout=QVBoxLayout(self)
        form=QFormLayout()
        layout.addLayout(form)
        self.scene,self.group,self.cohort=(QComboBox() for _ in range(3))
        self.target_profile,self.donor_profile,self.zone=(QComboBox() for _ in range(3))
        self.shared_profile=QCheckBox(ui('Общий профиль цели и донора'))
        self.shared_profile.setChecked(True)
        self.assets,self.plan=QLineEdit(),QLineEdit()
        self.assets.setPlaceholderText(ui('Папка возврата или каталог файлов по SHA'))
        self.plan.setPlaceholderText(ui('Автоматически из TRAIN; можно указать закреплённый план'))
        self.choose_assets=QPushButton(ui('Выбрать папку…'))
        self.choose_plan=QPushButton(ui('Выбрать план…'))
        for label,controls in (
            (ui('Поле'),(self.scene,)),(ui('Режим и состав'),(self.group,self.cohort)),
            (ui('Контекстные маски'),(self.assets,self.choose_assets)),
            (ui('План Analysis'),(self.plan,self.choose_plan)),
            (ui('Профили масок'),(self.target_profile,self.donor_profile,self.shared_profile)),
        ):
            bar=QHBoxLayout()
            for w in controls:
                bar.addWidget(w,1 if isinstance(w,(QtWidgets.QComboBox,QtWidgets.QLineEdit)) else 0)
            form.addRow(label,bar)
        for box in (self.target_profile,self.donor_profile):
            for f in MASK_PROFILES:
                box.addItem(PROFILES[f],f)
        for z in G.ZONES:
            self.zone.addItem(ZONE_NAMES[z],z)
        self.run=QPushButton(ui('Рассчитать пять опор'))
        self.run.setObjectName('calculate-field-supports')
        self.save=QPushButton(ui('Сохранить результат…'))
        self.inspect=QPushButton(ui('Сечения и якоря…'))
        bar=QHBoxLayout()
        for w in (self.run,self.zone,self.inspect,self.save):
            bar.addWidget(w)
        layout.addLayout(bar)
        self.scope=QLabel(ui('Откройте численный снимок.'))
        self.scope.setWordWrap(True)
        layout.addWidget(self.scope)
        self.grid,self.result_model=make_table(
            (ui('Опора'),ui('V, мкм³'),ui('V масок'),ui('V свободн.'),ui('N якорей'),ui('N пересеч.'),'N P10',ui('ρ якорей / мм³'),ui('Состояние')),self)
        self.grid.setColumnWidth(0,137)
        for col in (1,2,3,7):
            self.grid.setColumnWidth(col,102)
        for col in (4,5,6):
            self.grid.setColumnWidth(col,78)
        self.grid.setMinimumHeight(170)
        layout.addWidget(self.grid)
        self.about=QLabel()
        self.about.setWordWrap(True)
        layout.addWidget(self.about)
        self.ids_kind=QComboBox()
        self.ids_kind.addItem(ui('Якоря в опоре'),'anchor_ids')
        self.ids_kind.addItem(ui('ID с пересечением опоры'),'intersect_ids')
        self.ids_kind.addItem(ui('ID с допуском P10'),'p10_ids')
        layout.addWidget(self.ids_kind)
        self.ids,self.id_model=make_table((ui('Исходный ID'),ui('Донор в якоре'),ui('Координаты XYZ, мкм'),ui('Ключ объекта')),self)
        self.ids.setColumnWidth(0,86)
        self.ids.setColumnWidth(1,113)
        self.ids.setColumnWidth(2,223)
        layout.addWidget(self.ids,1)
        self.controls=(self.scene,self.group,self.cohort,self.assets,self.plan,self.choose_assets,self.choose_plan,
                       self.target_profile,self.donor_profile,self.shared_profile)
        self.choose_assets.clicked.connect(self.pick_assets)
        self.choose_plan.clicked.connect(self.pick_plan)
        self.run.clicked.connect(self.calculate)
        self.inspect.clicked.connect(self.open_view)
        self.save.clicked.connect(self.save_result)
        self.zone.currentIndexChanged.connect(self.populate)
        self.ids_kind.currentIndexChanged.connect(self.show_ids)
        self.grid.selectionModel().currentRowChanged.connect(self.show_ids)
        self.grid.doubleClicked.connect(self.open_view)
        self.ids.doubleClicked.connect(self.open_view)
        self.cohort.currentIndexChanged.connect(self.populate_scenes)
        self.group.currentIndexChanged.connect(self.populate_scenes)
        self.shared_profile.toggled.connect(self.buttons)
        for w in (self.scene,self.group,self.cohort,self.target_profile,self.donor_profile):
            compact_combo(w,18)
            w.currentIndexChanged.connect(self.changed)
        self.shared_profile.toggled.connect(self.changed)
        self.assets.textChanged.connect(self.changed)
        self.plan.textChanged.connect(self.changed)
        guard_form_wheels(self)
        self.buttons()

    def set_source(self,source):
        if source is self.source:
            return
        self.source=source
        self.field=None
        self.supplement=None
        self.summary_roster=None
        self.zone.setCurrentIndex(0)
        if self.viewer is not None:
            self.viewer.close()
        self.group.clear()
        self.cohort.clear()
        self.plan.clear()
        self.assets.clear()
        if source is not None:
            for group in source.groups:
                self.group.addItem(group.rsplit('|',1)[-1],group)
            for key,value in source.cohorts.items():
                if value['scene_ids']:
                    self.cohort.addItem(ui('{0} · {1}', (key), (len(value['scene_ids']))),key)
        self.populate_scenes()
        self.populate()
        self.scope.setText(ui('Выберите поле и подключите сохранённые маски.') if source else ui('Откройте численный снимок.'))
        self.buttons()

    def populate_scenes(self):
        prior=self.scene.currentData()
        self.scene.clear()
        source=self.source
        cohort=self.cohort.currentData()
        if source is None:
            return
        roster=self.summary_roster if cohort==BROAD else source.cohorts.get(cohort)
        if roster is None:
            return
        group=self.group.currentData()
        for scene in sorted(roster['scene_ids']):
            row=source.units.get((group,scene,G.TARGETS[0]))
            native=(row.data.get('native') or {}) if row else {}
            f=Path((native.get('file') or {}).get('path','')).name
            i=(native.get('scene') or {}).get('selectors',{}).get('S')
            text=ui('{0} · S{1:03d} · {2}', (f), (i), (scene[:10])) if f and type(i) is int else scene
            self.scene.addItem(text,scene)
        if prior is not None:
            self.scene.setCurrentIndex(max(0,self.scene.findData(prior)))
        self.buttons()

    def buttons(self):
        idle=self.owner.task is None
        active=idle and self.source is not None
        for w in self.controls:
            w.setEnabled(active)
        self.donor_profile.setEnabled(active and not self.shared_profile.isChecked())
        self.run.setEnabled(active and bool(self.scene.currentData()))
        for w in (self.zone,self.save,self.inspect,self.ids_kind):
            w.setEnabled(idle and self.field is not None)

    def changed(self,*_):
        if self.field is not None:
            self.scope.setText(ui('Показана последняя рассчитанная редакция. Изменённые настройки вступят в силу после расчёта.'))

    def pick_assets(self):
        path=QFileDialog.getExistingDirectory(self,ui('Папка полученных меток'),self.assets.text())
        if path:
            self.assets.setText(path)

    def pick_plan(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Исходный план Analysis'),self.plan.text(),ui('План (*.json)'))
        if path:
            self.plan.setText(path)

    def calculate(self):
        source=self.source
        scene,group=self.scene.currentData(),self.group.currentData()
        profile=self.target_profile.currentData()
        options=dict(assets=self.assets.text().strip() or None,plan=self.plan.text().strip() or None,
                     project_directory=self.owner.project_directory,
                     supplement=self.supplement,
                     cohort=self.cohort.currentData(),target_profile=profile,
                     donor_profile=profile if self.shared_profile.isChecked() else self.donor_profile.currentData())
        self.owner.work(lambda cancel:F.open_field(source,scene,group,cancel=cancel,**options),
                        self.accept,ui('Сверяю метки и рассчитываю физические опоры…'))

    def from_summary(self,field,zone,index,options,profiles,*,cohort,roster,caption,rule,source_row):
        b=field.result['binding']
        self.group.setCurrentIndex(self.group.findData(b['analysis_group']))
        if cohort==BROAD:
            self.summary_roster=roster
            old=self.cohort.findData(BROAD)
            if old>=0:
                self.cohort.removeItem(old)
            self.cohort.addItem(ui('{0} · {1}', (caption), (len(roster['scene_ids']))),BROAD)
        self.cohort.setCurrentIndex(self.cohort.findData(cohort))
        self.scene.setCurrentIndex(self.scene.findData(b['scene_id']))
        self.assets.setText(options.get('assets') or '')
        self.plan.setText(options.get('plan') or '')
        self.supplement=options.get('supplement')
        a,d=profiles['target_profile'],profiles['donor_profile']
        self.target_profile.setCurrentIndex(self.target_profile.findData(a))
        self.donor_profile.setCurrentIndex(self.donor_profile.findData(d))
        self.shared_profile.setChecked(a==d)
        self.zone.setCurrentIndex(self.zone.findData(zone))
        self.accept(field)
        self.grid.setCurrentIndex(self.result_model.index(index,0))
        ids=self.ids_kind.findData(dict(N_anchor='anchor_ids',N_intersect='intersect_ids',N_P10='p10_ids')[rule])
        if ids>=0:
            self.ids_kind.setCurrentIndex(ids)
        self.scope.setText(self.scope.text()+ui(' · из сводки: {0}, {1} полей', (caption), (len(roster['scene_ids']))))
        self.scope.setToolTip(ui('Закреплённая строка сводки {0}', (source_row)))

    def accept(self,field):
        self.field=field
        binding=field.result['binding']
        anchors=sum(r['anchor_origin']=='COMMITTED_OBJECTS' for r in binding['channels'].values())
        self.scope.setText(ui('Поле {0} · наблюдаемая CORE · закреплённые якоря {1}/3 каналов', (binding['scene_id']), (anchors)))
        self.populate()
        ready=any(row['values']['WHOLE']['state'] in ('OBSERVED','EMPTY_SUPPORT','EMPTY_TARGET')
                  for row in field.result['rows'])
        self.owner.status.setText(ui('Выберите строку и исходный ID.') if ready else
                                  ui('Выберите строку, чтобы увидеть, какие входы нужны.'))

    def populate(self,*_):
        rows=[]
        if self.field:
            for row in self.field.result['rows']:
                v=row['values'][self.zone.currentData()]
                rows.append((caption(row),v['V_um3'],v['Vm_um3'],v['free_um3'],v['N_anchor'],v['N_intersect'],
                             v['N_P10'],v['density_anchor_mm3'],STATUS[v['state']]))
        index=max(0,self.grid.currentIndex().row())
        self.result_model.replace(rows)
        if rows:
            self.grid.setCurrentIndex(self.result_model.index(index,0))
        self.show_ids()
        self.buttons()

    def selected_row(self):
        i=self.grid.currentIndex().row()
        return self.field.result['rows'][i] if self.field is not None and i>=0 else None

    def show_ids(self,*_):
        row=self.selected_row()
        if row is None:
            self.id_model.replace([])
            self.about.clear()
            return
        v=row['values'][self.zone.currentData()]
        detail=REASONS.get(v['reason'],v['reason']) or ''
        if v['density_P10_mm3'] is not None:
            detail+=ui(' Объём допуска P10 {0:,.6g} мкм³. Плотность P10 {1:,.6g}/мм³.', (v['V_P10_um3']), (v['density_P10_mm3']))
        elif self.zone.currentData()!='OUTER':
            reason=row['guard']['reason']
            detail+=(' '+REASONS.get(reason,reason)) if reason and reason!=v['reason'] else ''
        self.about.setText(detail.strip())
        ids=[]
        for i in v[self.ids_kind.currentData()] or ():
            obj=row['objects'][str(i)]
            donor=(row['anchors'].get(str(i)) or {}).get('donor_id')
            ids.append((i,donor,join_text(' · ', (f'{x:.6g}' for x in obj['anchor_xyz_um'])),obj['object_key']))
        self.id_model.replace(ids)

    def open_view(self,*_):
        row=self.selected_row()
        if row is None:
            return
        i=self.ids.currentIndex().row()
        label_id=self.id_model.items[i][0] if i>=0 else None
        if self.viewer is not None:
            self.viewer.destroyed.disconnect(self.release_view)
            self.viewer.close()
        self.viewer=None
        try:
            self.viewer=FieldViewer(self.field,row,self.zone.currentData(),label_id,self)
        except Exception as error:
            self.owner.failed(error)
            return
        self.viewer.setAttribute(Qt.WA_DeleteOnClose)
        self.viewer.destroyed.connect(self.release_view)
        self.viewer.show()

    def release_view(self,*_):
        self.viewer=None

    def save_result(self):
        result=self.field.result
        p,_=QFileDialog.getSaveFileName(self,ui('Закрепить результат поля'),ui('поле-{0}.json', (result['id'][:10])),ui('Результат (*.json)'))
        if p:
            path=Path(p)
            if path.suffix=='':
                path=path.with_suffix('.json')
            if path.suffix.lower()!='.json':
                self.owner.failed(RouteError('FIELD_EXPORT_FORMAT',ui('Для результата поля выберите файл JSON.')))
                return
            self.owner.work(lambda cancel:export(result,path,cancel=cancel),
                lambda _:self.owner.status.setText(ui('Сохранено ')+str(path)),ui('Публикую законченный результат…'))


class FieldViewer(QDialog):
    def __init__(self,field,row,zone,label_id,parent,*,overlay_donor=None):
        super().__init__(parent)
        self.setWindowTitle(ui('COMPASS · Опора поля на физических сечениях'))
        self.field,self.row,self.zone,self.selected=field,row,zone,label_id
        self.overlay_donor = overlay_donor
        self.g=field.channels[row['target']].grid
        z=self.g['context_source_z']
        ny,nx=self.g['shape_yx']
        from .analysis_contracts import require
        require(max(nx*ny,max(nx,ny)*(z[-1]-z[0]+1))<=4_194_304,
                'FIELD_VIEW_BUDGET',ui('Физическое сечение превышает лимит отображения.'))
        self.canvas={}
        self.note=QLabel()
        self.note.setWordWrap(True)
        base=QVBoxLayout(self)
        base.addWidget(self.note)
        bar=QHBoxLayout()
        self.layers={}
        for key,text in (('support',ui('Опора')),('labels',ui('Маски цели')),('donor',ui('Маски донора')),
                         ('bound',ui('Границы')),('anchors',ui('Якоря'))):
            box=self.layers[key]=QCheckBox(text)
            box.setChecked(True)
            box.setEnabled(key!='donor' or row['donor'] is not None or overlay_donor is not None)
            box.toggled.connect(self.render)
            bar.addWidget(box)
        base.addLayout(bar)
        bar=QHBoxLayout()
        self.coords=(QSpinBox(),QSpinBox(),SourceZSpin())
        for i,spin in enumerate(self.coords):
            if i==2:
                spin.setSourceZ(self.g['context_source_z'])
                start=self.g['core_source_z'][len(self.g['core_source_z'])//2]
            else:
                n=self.g['shape_yx'][1-i]
                spin.setRange(0,n-1)
                start=n//2
            spin.setValue(start)
            bar.addWidget(QLabel(('X','Y','Исходный Z')[i]))
            bar.addWidget(spin)
        base.addLayout(bar)
        self.select_anchor(label_id)
        plots=QGridLayout()
        base.addLayout(plots,1)
        close=QPushButton(ui('Закрыть'))
        close.setObjectName('fieldViewerClose')
        close.clicked.connect(self.close)
        base.addWidget(close,alignment=Qt.AlignRight)
        for name,r,c,span in (('XY',0,0,4),('XZ',0,1,2),('YZ',2,1,2)):
            plot=self.canvas[name]=SliceCanvas()
            plots.addWidget(QLabel(name),r,c)
            plots.addWidget(plot,r+1,c,span-1,1)
            plot.zoomRequested.connect(plot.set_zoom)
            plot.layerRequested.connect(self.coords[2].stepBy)
        plots.setColumnStretch(0,3)
        plots.setColumnStretch(1,2)
        plots.setRowStretch(1,1)
        plots.setRowStretch(3,1)
        for spin in self.coords:
            spin.valueChanged.connect(self.render)
        self.note.setText(ui('{0} · {1} · {2}', (caption(row)), (ZONE_NAMES[zone]), (field.result['binding']['scene_id'])))
        self.render()
        fit_available(self,1120,720)

    def select_anchor(self,label):
        record=self.row['objects'].get(str(label))
        if record is None:
            return
        i=G.anchor_index(self.g,record['anchor_xyz_um'],core=False)
        if i is None:
            return
        z,y,x=map(int,i)
        for spin,q in zip(self.coords,(x,y,self.g['context_source_z'][z])):
            spin.setValue(q)

    def render(self,*_):
        grid=self.g
        pitch=np.array(grid['spacing_zyx_um'])[::-1]
        origin=np.array(grid['origin_xyz_um'])
        first=grid['context_source_z'][0]
        source_z=grid['context_source_z']
        width,height=grid['shape_yx'][1],grid['shape_yx'][0]
        vectors=[origin[d]+(np.arange(n)+.5)*pitch[d] for d,n in enumerate((width,height,source_z[-1]+1-first))]
        vectors[2]+=first*pitch[2]
        fixed=origin+(np.array([w.value() for w in self.coords])+.5)*pitch
        anchors=self.row['values'][self.zone]['anchor_ids'] or ()
        for name,(i,j,k) in dict(XY=(0,1,2),XZ=(0,2,1),YZ=(1,2,0)).items():
            axes=list(fixed)
            axes[i]=vectors[i][None,:]
            axes[j]=vectors[j][:,None]
            labels,support,donor=G.sample_plane(self.field,self.row,axes,zone=self.zone,overlay_donor=self.overlay_donor)
            rgb=np.full((len(vectors[j]),len(vectors[i]),3),[22,29,42],np.uint8)
            if support is not None and self.layers['support'].isChecked():
                rgb[support]=[47,73,106]
            if donor is not None and self.layers['donor'].isChecked():
                rgb[donor>0]=[128,92,51]
                rgb[label_contours(donor)]=[243,174,94]
            if labels is not None and self.layers['labels'].isChecked():
                rgb[label_contours(labels)]=[69,222,170]
                if self.selected is not None:
                    rgb[labels==self.selected]=[235,219,91]
            image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.shape[1]*3,QImage.Format_RGB888).copy()
            plane=self.canvas[name]
            plane.set_image(image,rgb.shape[:2],(pitch[j],pitch[i]))
            plane.lines=[]
            if self.layers['bound'].isChecked() and support is not None:
                self.draw_boundary(plane,support)
                if self.zone!='WHOLE':
                    self.draw_guard(plane,i,j,k,fixed,pitch,origin,first)
            if self.layers['anchors'].isChecked():
                for label in set(anchors)|({self.selected} if self.selected is not None else set()):
                    pos=self.row['objects'][str(label)]['anchor_xyz_um']
                    if not fixed[k]-.5*pitch[k] <= pos[k] < fixed[k]+.5*pitch[k]:
                        continue
                    ij=np.array(pos)[[i,j]]
                    base=np.array([origin[i]+(first*pitch[i] if i==2 else 0),
                                   origin[j]+(first*pitch[j] if j==2 else 0)])
                    x,y=(ij-base)/pitch[[i,j]]-.5
                    color='#fff097' if label==self.selected else '#f2f8ff'
                    plane.lines.extend([((x-5,y),(x+5,y),color),((x,y-3),(x,y+3),color)])
            plane.update()
        if self.selected is not None:
            a=self.row['objects'][str(self.selected)]['anchor_xyz_um']
            donor=(self.row['anchors'].get(str(self.selected)) or {}).get('donor_id')
            more=ui(' · донор ID {0}', (donor)) if donor is not None else ''
            self.note.setText(ui('{0} · {1} · ID {2}{3} · якорь XYZ {4} мкм', (caption(self.row)), (ZONE_NAMES[self.zone]), (self.selected), (more), (' / '.join((f'{v:.6g}' for v in a)))))

    @staticmethod
    def draw_boundary(canvas,support):
        # Render the sampled outline as runs, including gaps in acquired Z.
        filled=np.pad(support,1)
        for axis in (0,1):
            edges=np.diff(filled.astype(np.int8),axis=axis)!=0
            if axis==1:
                edges=edges.T
            for index, line in enumerate(edges):
                changes=np.flatnonzero(np.diff(np.r_[False,line,False]))
                for lo,hi in zip(changes[::2],changes[1::2]):
                    a=(lo-1.5,index-.5)
                    b=(hi-1.5,index-.5)
                    if axis==1:
                        a,b=a[::-1],b[::-1]
                    canvas.lines.append((a,b,'#82b9ff'))

    def draw_guard(self,canvas,i,j,k,fixed,pitch,origin,first):
        frame=self.row['guard']['frame']
        if not frame or frame['empty']:
            return
        low=np.array(frame['lower_xyz_um'])
        high=np.array(frame['upper_xyz_um'])
        if not low[k]<=fixed[k]<high[k]:
            return
        offset=origin.copy()
        offset[2]+=first*pitch[2]
        a=(low-offset)/pitch-.5
        b=(high-offset)/pitch-.5
        corners=((a[i],a[j]),(b[i],a[j]),(b[i],b[j]),(a[i],b[j]))
        canvas.lines.extend((corners[q],corners[(q+1)%4],'#ffe27a') for q in range(4))
