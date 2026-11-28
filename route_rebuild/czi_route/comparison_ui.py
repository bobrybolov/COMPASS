"""CHECK/project comparison UI; all measurements are read from verified returns."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
import numpy as np
from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QImage,QPixmap,QShortcut,QKeySequence
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QSlider, QAbstractItemView
from .qt_text import QWidget, QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QCheckBox, QPlainTextEdit, QTextBrowser, QToolButton, QMessageBox
from .core import TARGETS,file_hash,atomic_json
from .remote_contracts import read_json,require,new_id
from .comparison_contracts import ARMS
from .operation_progress_ui import TARGET_NAMES

ARM_NAMES=dict(zip(ARMS,[ui('A · исходные веса / исходный сигнал'),ui('B · исходные веса / обработанный W'),ui('C · дообученные веса / тот же W')]))
def text(v):return ui('Нет оценки') if v is None else f'{v:.3f}' if isinstance(v,float) else str(v)

class ComparisonPage(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.value=None;self.viewer=None;self.result_root=None;layout=QVBoxLayout(self)
        self.intro=QLabel(ui('Проверка A/B/C: влияние обработки B−A и дообучения C−B. Общие геометрия, Z-окно и настройки из TRAIN. GT подготовлена на обработанных стеках; сравнение не является слепым. CHECK не выбирает параметры.'));self.intro.setWordWrap(True);layout.addWidget(self.intro)
        self.options=QToolButton();self.options.setText(ui('Параметры нового сравнения'));self.options.setToolButtonStyle(Qt.ToolButtonTextBesideIcon);self.options.setCheckable(True);self.options.setChecked(True);layout.addWidget(self.options)
        self.inputs=QWidget();request=QVBoxLayout(self.inputs);request.setContentsMargins(0,0,0,0);layout.addWidget(self.inputs)
        self.options.toggled.connect(self.show_options);self.show_options(True)
        form=QFormLayout();request.addLayout(form);self.scope=QComboBox();self.scope.addItem(ui('Четыре CHECK · 36 заданий'),'CHECK');self.scope.addItem(ui('Все зарегистрированные сцены проекта · 9 × число сцен'),'PROJECT');form.addRow(ui('Область'),self.scope)
        self.models=QLineEdit();self.models.setPlaceholderText(ui('Набор из очереди либо final-model-set.json'));self.model_choose=QPushButton(ui('Выбрать модели…'));row=QHBoxLayout();row.addWidget(self.models,1);row.addWidget(self.model_choose);form.addRow(ui('Три финальные модели'),row)
        self.raw=QLineEdit();self.raw.setPlaceholderText(ui('Не требуется, если исходные CZI уже доступны в проекте'));self.raw_choose=QPushButton(ui('Исходные CZI…'));row=QHBoxLayout();row.addWidget(self.raw,1);row.addWidget(self.raw_choose);form.addRow(ui('Папка исходного сигнала'),row)
        self.packet=QLineEdit();self.packet.setPlaceholderText(ui('Подготовьте пакет кнопкой ниже или откройте готовый'));self.packet_choose=QPushButton(ui('Открыть пакет…'));row=QHBoxLayout();row.addWidget(self.packet,1);row.addWidget(self.packet_choose);form.addRow(ui('Подготовленный пакет'),row)
        self.legacy_profile=QLineEdit();self.legacy_profile.setReadOnly(True);self.legacy_profile.setPlaceholderText(ui('Автоматически из адаптивного обучения'));self.legacy_choose=QPushButton(ui('Восстановить прежние настройки…'));row=QHBoxLayout();row.addWidget(self.legacy_profile,1);row.addWidget(self.legacy_choose);form.addRow(ui('Замороженные настройки'),row)
        self.prepare=QPushButton(ui('1 · Подготовить A/B/C из проекта'));self.submit=QPushButton(ui('2 · Запустить A/B/C на сервере'));row=QHBoxLayout();row.addWidget(self.prepare);row.addWidget(self.submit);request.addLayout(row)
        self.status=QLabel(ui('Выберите проект и финальные модели. Настройки применения восстанавливаются автоматически из исходного обучения.'));self.status.setWordWrap(True);request.addWidget(self.status)
        self.summary=QLabel(ui('Результат ещё не получен.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        row=QHBoxLayout();self.open=QPushButton(ui('Открыть принятый результат…'));self.view=QPushButton(ui('Синхронно A / B / C / GT'));self.report=QPushButton(ui('Отчёт и измерения'));row.addWidget(self.open);row.addWidget(self.view);row.addWidget(self.report);layout.addLayout(row);self.view.setEnabled(False);self.report.setEnabled(False)
        row=QHBoxLayout();self.find=QLineEdit();self.find.setPlaceholderText(ui('Найти сцену в результате…'));self.channel=QComboBox();self.channel.addItem(ui('Все каналы'),None)
        for target in TARGETS:self.channel.addItem(TARGET_NAMES[target],target)
        row.addWidget(self.find,1);row.addWidget(self.channel);layout.addLayout(row)
        self.table=QTableWidget(0,10);self.table.setHorizontalHeaderLabels([ui('Сцена'),ui('Канал'),'AP50 A','AP50 B','AP50 C',ui('B−A, п.п.'),ui('C−B, п.п.'),ui('C−A, п.п.'),ui('Сервер A/B/C'),ui('Здесь A/B/C')]);self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QAbstractItemView.SelectRows);self.table.setSelectionMode(QAbstractItemView.SingleSelection);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,1)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(100);self.details.setPlaceholderText(ui('Выберите строку: причины отсутствия, GT и исходный рейтинг. Двойной щелчок открывает выбранную сцену и канал.'));layout.addWidget(self.details)
        self.note=QLabel(ui('Результаты загружаются параллельно в папку результатов из вкладки 2. Маски C и полное сравнение A/B/C имеют отдельные показатели полноты. Объём масок не равен объёму ткани; биологическое n=1.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        self.view.clicked.connect(self.open_viewer);self.report.clicked.connect(self.open_report)
        self.find.textChanged.connect(self.filter_rows);self.channel.currentIndexChanged.connect(self.filter_rows);self.table.itemSelectionChanged.connect(self.show_details);self.table.cellDoubleClicked.connect(lambda *_:self.open_viewer())
    def show_options(self,visible):
        self.inputs.setVisible(visible);self.options.setArrowType(Qt.DownArrow if visible else Qt.RightArrow)
    def show_result(self,value,*,reveal=False,root=None):
        previous=self.table.item(self.table.currentRow(),0);selected=previous.data(Qt.UserRole) if previous else None
        self.table.blockSignals(True);self.table.setRowCount(0);self.details.clear()
        self.value=value;self.result_root=Path(root if root is not None else value['directory']).resolve();r=value.get('comparison');self.view.setEnabled(bool(value.get('predictions')));self.report.setEnabled(bool(r) and any(Path(n).name=='comparison-report.html' for n in value.get('report_files',{})))
        self.table.blockSignals(False)
        if reveal:self.options.setChecked(False)
        if not r:self.summary.setText(ui('Получено ')+str(value['accepted_units'])+' / '+str(value['expected_units'])+ui(' · полный отчёт ожидается. Старые строки скрыты; доступные маски можно открыть.'));return
        prefix=ui('СИНТЕТИЧЕСКАЯ ПРОВЕРКА · ') if value['environment_kind']=='SYNTHETIC' else ''
        coverage=r['coverage'];predictions={(p['scene_id'],p['target'],p['arm_id']) for p in value.get('predictions',[])};local={a:sum(p[2]==a for p in predictions) for a in ARMS}
        gt=r.get('reference_coverage');gt_text=str(gt['completed'])+'/'+str(gt['expected']) if gt else ui('не записана в прежнем отчёте')
        batch=value.get('binding',{}).get('batch_id','')[:8]
        self.summary.setText(prefix+r['scope']+(ui(' · партия ')+batch if batch else '')+ui('\nСервер: ')+str(r['completed_units'])+'/'+str(r['expected_units'])+ui(' · принято здесь: ')+str(value['accepted_units'])+'/'+str(value['expected_units'])+ui(' · основной C здесь: ')+str(local[ARMS[2]])+'/'+str(coverage[ARMS[2]]['expected'])+ui(' · оценки GT: ')+gt_text+ui('. Научная квалификация не проведена.'))
        self.table.blockSignals(True)
        pairs=[(s,t) for s in r['scene_ids'] for t in TARGETS];self.table.setRowCount(len(pairs))
        for i,(scene,target) in enumerate(pairs):
            rows={x['arm_id']:x for x in r['rows'] if x['scene_id']==scene and x['target']==target};v=[(rows[arm]['metrics'] or {}).get('metrics',{}).get('AP50',{}).get('value') for arm in ARMS]
            delta=lambda l,k:100*(v[l]-v[k]) if v[l] is not None and v[k] is not None else None
            states={'COMPLETE':ui('Готово'),'BLOCKED':ui('Заблокировано'),'FAILED':ui('Ошибка'),'PENDING':ui('В очереди')}
            cells=[scene,TARGET_NAMES[target],*map(text,v),text(delta(1,0)),text(delta(2,1)),text(delta(2,0)),join_text(' / ', ('✓' if rows[a]['state']=='COMPLETE' else '!' if rows[a]['state'] in ('FAILED','BLOCKED','CANCELLED') else '…' for a in ARMS)),join_text(' / ', ('✓' if (scene,target,a) in predictions else '…' for a in ARMS))]
            for j,s in enumerate(cells):self.table.setItem(i,j,QTableWidgetItem(s))
            self.table.item(i,0).setData(Qt.UserRole,(scene,target))
            for j in range(2,8):self.table.item(i,j).setTextAlignment(Qt.AlignRight|Qt.AlignVCenter)
            self.table.item(i,8).setToolTip(join_text('\n', (a[0]+': '+states.get(rows[a]['state'],rows[a]['state'])+' · '+str(rows[a].get('error') or rows[a].get('metrics_reason') or '') for a in ARMS)))
            self.table.item(i,9).setToolTip(ui('A / B / C: ✓ — проверенные файлы получены здесь; … — файлы ещё не приняты.'))
        self.table.blockSignals(False);self.filter_rows()
        if selected in pairs and not self.table.isRowHidden(pairs.index(selected)):self.table.selectRow(pairs.index(selected))
    def filter_rows(self,*_):
        query=self.find.text().strip().casefold();target=self.channel.currentData()
        for i in range(self.table.rowCount()):
            scene,t=self.table.item(i,0).data(Qt.UserRole);self.table.setRowHidden(i,bool(query and query not in scene.casefold() or target and target!=t))
        selected=self.table.currentRow()
        if selected<0 or self.table.isRowHidden(selected):
            first=next((i for i in range(self.table.rowCount()) if not self.table.isRowHidden(i)),None)
            if first is None:self.table.clearSelection();self.table.setCurrentCell(-1,-1);self.details.clear()
            else:self.table.selectRow(first)
        if self.value and self.value.get('comparison'):
            visible={self.table.item(i,0).data(Qt.UserRole) for i in range(self.table.rowCount()) if not self.table.isRowHidden(i)}
            self.view.setEnabled(any((p['scene_id'],p['target']) in visible for p in self.value.get('predictions',[])))
    def show_details(self):
        item=self.table.item(self.table.currentRow(),0)
        if not item or not self.value or not self.value.get('comparison'):return
        scene,target=item.data(Qt.UserRole);rows=[r for r in self.value['comparison']['rows'] if r['scene_id']==scene and r['target']==target];lines=[scene+' · '+TARGET_NAMES[target]+ui(' · ΔAP в процентных пунктах:0.60→0.70 = +10 п.п.')]
        for r in rows:
            reason=r.get('error') or r.get('metrics_reason') or (((r.get('metrics') or {}).get('metrics',{}).get('AP50') or {}).get('reason'))
            if reason:lines.append(r['arm_id'][0]+': '+str(reason))
        rating=rows[0].get('suitability') or {};lines.append(ui('Исходный рейтинг: ')+str(rating.get('state',ui('не записан в прежнем отчёте'))))
        for r in rating.get('rows',[]):
            coverage=r.get('coverage',{});count=lambda name:str(coverage.get(name,{}).get('numeric_count','?'))+'/'+str(coverage.get(name,{}).get('expected_count','?'))
            lines.append(str(r.get('profile_id'))+' · Q3 '+text(r.get('Q3'))+' · H3 '+text(r.get('H3'))+' · Q Z '+count('full')+' · core H '+count('window'))
        self.details.setPlainText(join_text('\n', (lines)))
    def open_viewer(self):
        if not self.value:return
        item=self.table.item(self.table.currentRow(),0);pair=item.data(Qt.UserRole) if item else None
        try:self.viewer=ComparisonViewer(self.value,self,initial_pair=pair,root=self.result_root);self.viewer.setAttribute(Qt.WA_DeleteOnClose);self.viewer.show()
        except Exception as error:QMessageBox.critical(self,ui('Результат нельзя открыть'),diagnostic(error))
    def open_report(self):
        if not self.value:return
        try:
            from .remote_receive import safe_path
            root=self.result_root;names=[name for name in self.value['report_files'] if Path(name).name=='comparison-report.html'];require(len(names)==1,'ABC_REPORT_CHANGED',ui('Нет единственного проверенного HTML-отчёта.'))
            path=safe_path(root,names[0]);require(file_hash(path)==self.value['report_files'][names[0]],'ABC_REPORT_CHANGED',ui('Изменился принятый отчёт.'))
        except Exception as error:QMessageBox.critical(self,ui('Отчёт нельзя открыть'),diagnostic(error));return
        dialog=QDialog(self);dialog.setAttribute(Qt.WA_DeleteOnClose);dialog.setWindowTitle(ui('COMPASS · Отчёт A/B/C'));dialog.resize(1150,800);layout=QVBoxLayout(dialog);view=QTextBrowser();view.setOpenExternalLinks(False);view.setHtml(path.read_text());layout.addWidget(view);label=QLabel('HTML / CSV / JSON: '+str(root));label.setTextInteractionFlags(Qt.TextSelectableByMouse);label.setWordWrap(True);layout.addWidget(label);dialog.show()

class Canvas(QLabel):
    selected=Signal(int,int)
    def __init__(self):super().__init__();self.setAlignment(Qt.AlignCenter);self.setMinimumSize(180,210);self.setFocusPolicy(Qt.StrongFocus);self.shape=None
    def mousePressEvent(self,event):
        self.setFocus(Qt.MouseFocusReason)
        pixmap=self.pixmap()
        if not self.shape or pixmap is None:return
        x=event.position().x()-(self.width()-pixmap.width())/2;y=event.position().y()-(self.height()-pixmap.height())/2
        if 0<=x<pixmap.width() and 0<=y<pixmap.height():self.selected.emit(min(self.shape[1]-1,int(x*self.shape[1]/pixmap.width())),min(self.shape[0]-1,int(y*self.shape[0]/pixmap.height())))

class ComparisonViewer(QDialog):
    def __init__(self,value,parent=None,*,initial_pair=None,root=None):
        super().__init__(parent);self.value=value;self.root=Path(root if root is not None else value['directory']).resolve();self.data={};self.selected_ids={};self._drafts={};self._note_context=None;self.setWindowTitle(ui('COMPASS · A / B / C / GT · синхронный просмотр'));self.resize(1320,800);layout=QVBoxLayout(self)
        self.pair=QComboBox();pairs=sorted({(p['scene_id'],p['target']) for p in value['predictions']})
        for scene,target in pairs:self.pair.addItem(scene+' · '+TARGET_NAMES[target],(scene,target))
        if initial_pair in pairs:self.pair.setCurrentIndex(pairs.index(initial_pair))
        layout.addWidget(self.pair);self.note=QLabel(ui('Только проверенные полученные файлы. M — маски, G — GT, [ / ] — Z. Щелчок выбирает объект; связь между вариантами — только через соответствия GT при IoU≥0.5.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        row=QHBoxLayout();self.masks=QCheckBox(ui('Маски · M'));self.masks.setChecked(True);self.gt=QCheckBox(ui('Контуры GT · G'));self.gt.setChecked(True);row.addWidget(self.masks);row.addWidget(self.gt);row.addStretch();layout.addLayout(row)
        views=QHBoxLayout();layout.addLayout(views,1);self.canvases={};self.titles={}
        for arm in ARMS:
            column=QVBoxLayout();label=QLabel(ARM_NAMES[arm]);label.setWordWrap(True);column.addWidget(label);canvas=Canvas();column.addWidget(canvas,1);views.addLayout(column,1);self.canvases[arm]=canvas;self.titles[arm]=label;canvas.selected.connect(lambda x,y,a=arm:self.select(a,x,y))
        self.z=QSlider(Qt.Horizontal);self.previous=QPushButton('← Z');self.next=QPushButton('Z →');row=QHBoxLayout();row.addWidget(self.previous);row.addWidget(self.z,1);row.addWidget(self.next);layout.addLayout(row);self.previous.clicked.connect(lambda:self.z.setValue(self.z.value()-1));self.next.clicked.connect(lambda:self.z.setValue(self.z.value()+1));self.position=QLabel();layout.addWidget(self.position);self.object=QLabel(ui('Объект не выбран.'));self.object.setWordWrap(True);self.object.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.object)
        self.comment=QLineEdit();self.comment.setPlaceholderText(ui('Заметка к сцене и слою; не изменяет GT и не подбирает настройки'));self.save=QPushButton(ui('Сохранить заметку'));row=QHBoxLayout();row.addWidget(self.comment,1);row.addWidget(self.save);layout.addLayout(row);self.save.clicked.connect(self.save_note)
        for key,fn in [('M',self.masks.toggle),('G',self.gt.toggle),('[',lambda:self.z.setValue(self.z.value()-1)),(']',lambda:self.z.setValue(self.z.value()+1))]:QShortcut(QKeySequence(key),self,activated=fn)
        self.note_status=QLabel();self.note_status.setWordWrap(True);self.note_status.setTextInteractionFlags(Qt.TextSelectableByMouse);self.note_status.hide();layout.addWidget(self.note_status)
        self.pair.currentIndexChanged.connect(self.load);self.z.valueChanged.connect(self.change_plane);self.masks.toggled.connect(self.render);self.gt.toggled.connect(self.render);self.load()
    def remember_note(self):
        if self._note_context is not None:
            if self.comment.text():self._drafts[self._note_context]=self.comment.text()
            else:self._drafts.pop(self._note_context,None)
    def change_plane(self,*_):
        self.remember_note()
        grid=next(iter(self.data.values()))['row']['grid'] if self.data else None
        self._note_context=(*self.pair.currentData(),grid['core_source_z'][self.z.value()]) if grid else None
        self.comment.setText(self._drafts.get(self._note_context,''));self.note_status.hide();self.render()
    def load(self,*_):
        try:self.load_pair()
        except Exception as error:
            self.data={};self.selected_ids={};self._note_context=None;self.comment.clear();self.save.setEnabled(False);self.previous.setEnabled(False);self.next.setEnabled(False);self.object.setText(ui('Результат не открыт: ')+diagnostic(error));self.position.clear()
            for canvas in self.canvases.values():canvas.clear();canvas.shape=None;canvas.setText(ui('Файл не прошёл проверку'))
            QMessageBox.critical(self,ui('Маски нельзя открыть'),diagnostic(error))
    def load_pair(self):
        from .remote_receive import safe_path
        from .application_outputs import read_stack
        self.remember_note();self._note_context=None;self.comment.clear();self.object.setText(ui('Объект не выбран.'));self.note_status.hide()
        pair=self.pair.currentData();self.data={};self.selected_ids={}
        for canvas in self.canvases.values():canvas.clear();canvas.shape=None
        for row in self.value['predictions']:
            if (row['scene_id'],row['target'])!=pair:continue
            for key in ('preview','core','measurement'):
                require(file_hash(safe_path(self.root,row[key+'_file']))==row[key+'_sha256'],'ABC_VIEW_CHANGED',ui('Изменился принятый файл просмотра.'))
            grid=row['grid'];shape=(len(grid['core_source_z']),*grid['shape_yx']);labels=read_stack(safe_path(self.root,row['core_file']),shape,np.uint32,grid,grid['core_source_z'])
            with np.load(safe_path(self.root,row['preview_file']),allow_pickle=False) as f:preview={k:f[k] for k in f.files}
            require(preview['image'].shape==shape and np.isfinite(preview['image']).all() and preview['support'].shape==shape and np.all(preview['support']==1),'ABC_VIEW_CHANGED',ui('Неверная сетка предпросмотра.'))
            self.data[row['arm_id']]=dict(row=row,labels=labels,preview=preview,measurement=read_json(safe_path(self.root,row['measurement_file'])))
        grids=[d['row']['grid'] for d in self.data.values()];require(grids and all(g==grids[0] for g in grids),'ABC_PAIR_MISMATCH',ui('Нельзя совместить разные сетки.'))
        self.z.blockSignals(True);self.z.setRange(0,len(grids[0]['core_source_z'])-1);self.z.setValue(len(grids[0]['core_source_z'])//2);self.z.blockSignals(False);self.save.setEnabled(True);self.change_plane()
    def render(self,*_):
        if not self.data:return
        self.previous.setEnabled(self.z.value()>self.z.minimum());self.next.setEnabled(self.z.value()<self.z.maximum())
        from scipy.ndimage import binary_erosion
        i=self.z.value()
        for arm,canvas in self.canvases.items():
            d=self.data.get(arm)
            if d is None:canvas.clear();canvas.setText(ui('Вариант не получен'));continue
            preview=d['preview'];labels=d['labels'][i];gray=np.clip(preview['image'][i],0,1);rgb=np.repeat(gray[...,None],3,axis=2)*255
            if self.masks.isChecked():
                ids=labels.astype(np.uint64);colors=np.stack([((ids*67)%211+44),((ids*131)%211+44),((ids*193)%211+44)],axis=-1);rgb[labels>0]=rgb[labels>0]*.5+colors[labels>0]*.5
            if self.gt.isChecked() and 'truth' in preview:
                truth=preview['truth'][i];edges=np.zeros(truth.shape,bool)
                edges[1:]|=truth[1:]!=truth[:-1];edges[:,1:]|=truth[:,1:]!=truth[:,:-1];rgb[edges&(truth>0)]=[0,255,255]
            selected=self.selected_ids.get(arm)
            if selected:
                mask=labels==selected;rgb[mask&~binary_erosion(mask)]=[255,255,0]
            rgb=np.ascontiguousarray(rgb,np.uint8);canvas.shape=rgb.shape[:2];image=QImage(rgb.data,rgb.shape[1],rgb.shape[0],3*rgb.shape[1],QImage.Format_RGB888).copy();canvas.setPixmap(QPixmap.fromImage(image).scaled(canvas.size(),Qt.KeepAspectRatio,Qt.FastTransformation))
        grid=next(iter(self.data.values()))['row']['grid'];self.position.setText('Source Z '+str(grid['core_source_z'][i])+' · '+str(i+1)+' / '+str(len(grid['core_source_z']))+ui(' · шаг ZYX ')+str(grid['spacing_zyx_um'])+ui(' мкм · ')+self.value['environment_kind'])
    def select(self,arm,x,y):
        d=self.data.get(arm)
        if not d:return
        object_id=int(d['labels'][self.z.value(),y,x]);self.selected_ids={arm:object_id};matches=(d['row'].get('metrics') or {}).get('metrics',{}).get('AP50',{}).get('matches',[]);truth=next((m['GT_id'] for m in matches if m['prediction_id']==object_id),None)
        if truth is not None:
            for other,v in self.data.items():
                mm=(v['row'].get('metrics') or {}).get('metrics',{}).get('AP50',{}).get('matches',[]);self.selected_ids[other]=next((m['prediction_id'] for m in mm if m['GT_id']==truth),None)
        entries=[]
        for a,id_ in self.selected_ids.items():
            obj=next((o for o in self.data[a]['measurement']['objects'] if o['id']==id_),None)
            if obj:entries.append(a[0]+': ID '+str(id_)+' · V core '+text(obj['core']['volume_um3'])+ui(' мкм³ · raw mean ')+text(((obj.get('fluorescence') or {}).get('core') or {}).get('mean')))
        self.object.setText(('GT ID '+str(truth)+' · ' if truth else ui('Нет парного соответствия GT · '))+(join_text(' | ', (entries)) if entries else ui('Фон / объект не выбран')));self.render()
    def save_note(self):
        if not self.data or not self.comment.text().strip():return
        first=next(iter(self.data.values()))['row'];path=self.root/'review-notes'/(new_id()+'.json');atomic_json(path,dict(schema='compass.comparison-review-note/1',plan_sha256=first['plan_sha256'],scene_id=self.pair.currentData()[0],target=self.pair.currentData()[1],source_z=first['grid']['core_source_z'][self.z.value()],selected_ids=self.selected_ids,text=self.comment.text().strip(),GT_changed=False,CHECK_tuning=False));self._drafts.pop(self._note_context,None);self.comment.clear();self.note_status.setText(ui('Заметка сохранена: ')+str(path));self.note_status.show()
    def resizeEvent(self,event):super().resizeEvent(event);self.render()
