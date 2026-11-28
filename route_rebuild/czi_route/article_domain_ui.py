"""Field and project measurements opened from the accepted article revision."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget, QHeaderView

from . import article_domains as A
from .core import TARGETS
from .experiment_qt import Work, button, table
from .qt_text import QCheckBox, QComboBox, QDialog, QFileDialog, QLabel, QPlainTextEdit, QTabWidget, QTableWidgetItem, text_value
from .ui_text import diagnostic, join_text, ui


def options():
    return dict(D=ui('D · весь CORE'), I=ui('I · общая внутренняя рамка'), E=ui('E · край CORE'),
                IC=ui('Iс · внутри поканальной рамки'),EC=ui('Eс · вне поканальной рамки'),
                I_FRAME=ui('I · самостоятельная колонка'),IC_FRAME=ui('P10 канала · самостоятельная колонка'),
                GEOMETRY=ui('Геометрия'),TISSUE=ui('Зарегистрированная ткань'),
                TISSUE_MATCHED_GEOMETRY=ui('Геометрия полей с тканевой опорой'),
                DONOR_UNION=ui('Объединение масок донора'),DONOR_FRAME=ui('Историческая рамка донора'),
                HISTORICAL_RESIDUAL=ui('Исторический остаточный объём'),
                N=ui('Якоря'), complete=ui('Якоря полностью наблюдаемых объектов'),
                OBS=ui('Наблюдаемое'), MODEL=ui('Сценарий 40 мкм'))


def explanation(k):
    labels=dict(OBSERVED=ui('Измерено'),VALID_EMPTY=ui('Область имеет нулевой объём'),
        TISSUE_SUPPORT_UNKNOWN=ui('Для поля отсутствует зарегистрированная тканевая опора'),
        P10_FRAME_MISSING=ui('Для области отсутствует закреплённая рамка P10'),
        PAIR_MASKS_OR_SUPPORT_MISSING=ui('Отсутствуют маски пары или их общая опора'),
        LABELS_OR_SUPPORT_MISSING=ui('Требуется исходная маска или подтверждение области наблюдения'),
        FIELD_IDS_MISSING=ui('Отсутствуют адресованные якоря поля'),
        DONOR_ID_VOLUMES_MISSING=ui('Нет объёмов отдельных донорских масок'),
        DONOR_ANCHOR_UNKNOWN=ui('Не определена донорская маска в точке якоря'),
        DONOR_ANCHOR_CONFLICT=ui('Якорь внутри донорской опоры ссылается на отсутствующий или неверный ID маски'),
        VOLUME_UNAVAILABLE=ui('Объём области неизвестен'),
        DONOR_MASK_OR_SUPPORT_MISSING=ui('Отсутствует маска донора или общая опора'),
        DEPTH_MODEL_UNKNOWN=ui('Модель переноса по глубине не задана'),CONSTANT_OCCUPANCY=ui('Постоянная доля занятости'),
        RECTANGULAR_COLUMN=ui('Колонка с фиксированной площадью'),
        SPATIAL_PLACEMENT_UNKNOWN=ui('Координаты размещения полей не зарегистрированы'),
        NO_OVERLAP_AMONG_REGISTERED_FIELDS=ui('Перекрытий среди зарегистрированных полей не обнаружено'),
        OVERLAPPING_FOOTPRINTS=ui('Есть перекрытие с другими полями'))
    return labels.get(k,k)


def number(value):
    if value is None:
        return '—'
    return f'{value:,.6g}'.replace(',',' ')


def fill(table,rows):
    table.setRowCount(len(rows))
    for i,values in enumerate(rows):
        for j,v in enumerate(values):
            caption=text_value(v)
            item=QTableWidgetItem(caption)
            item.setToolTip(caption)
            table.setItem(i,j,item)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)


def combo(name,values):
    w=QComboBox()
    w.setObjectName(name)
    for k,label in values:
        w.addItem(label,k)
    return w


class DomainDialog(QDialog):
    def __init__(self,root,parent_ref,owner):
        super().__init__(owner)
        self.root,self.ref,self.owner=root,parent_ref,owner
        self.setWindowTitle(ui('Измерения поля и проекта'))
        self.setObjectName('articleDomains')
        self.resize(1030,675)
        self.worker=self.reader=self.current=self.input_path=None
        self.labels=options()
        self.targets=dict(zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI')))
        base=QVBoxLayout(self)
        top=QHBoxLayout()
        base.addLayout(top)
        self.pick=button(ui('Подключить P10 или карту ткани…'),self.pick_inputs,top)
        self.occupancy=QCheckBox(ui('Постоянная доля занятого объёма на 40 мкм'))
        self.occupancy.setChecked(True)
        top.addWidget(self.occupancy)
        self.start=button(ui('Рассчитать измерения'),self.calculate,top,'calculateArticleDomains')
        self.stop=button(ui('Остановить'),self.cancel,top)
        self.history=QComboBox()
        self.history.setObjectName('domainHistory')
        top.addWidget(self.history,1)
        self.history.activated.connect(self.reopen)
        self.notice=QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        base.addWidget(self.notice)
        form=QGridLayout()
        base.addLayout(form)
        self.animal=combo('domainAnimal',[])
        self.scene=combo('domainField',[])
        self.scene.setMinimumContentsLength(20)
        self.scene.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.target=combo('domainTarget',self.targets.items())
        def selector(name,keys):
            return combo(name,[(k,self.labels[k]) for k in keys])
        self.region=selector('domainRegion',('D','I','E','IC','EC','I_FRAME','IC_FRAME'))
        self.domain=selector('domainSupport',('GEOMETRY','TISSUE','TISSUE_MATCHED_GEOMETRY','DONOR_UNION',
                                             'DONOR_FRAME','HISTORICAL_RESIDUAL'))
        self.count=selector('domainCount',('N','complete'))
        self.depth=selector('domainDepth',('OBS','MODEL'))
        for i,(label,w) in enumerate(((ui('Проект'),self.animal),(ui('Поле'),self.scene),(ui('Канал'),self.target),
                           (ui('Область'),self.region),(ui('Опора'),self.domain),(ui('Тип счёта'),self.count),
                           (ui('Толщина'),self.depth))):
            line,col=divmod(i,4)
            form.addWidget(QLabel(label),line*2,col)
            form.addWidget(w,line*2+1,col)
        self.tabs=QTabWidget()
        base.addWidget(self.tabs,1)
        page=QWidget()
        p=QVBoxLayout(page)
        self.metrics=table((ui('Выборка'),ui('Число'),ui('Объём, мкм³'),ui('Объектов/мм³'),
                            ui('Множитель'),ui('Охват полей')))
        self.metrics.setObjectName('domainMetrics')
        self.metrics.setMaximumHeight(125)
        p.addWidget(self.metrics)
        self.detail=QPlainTextEdit(readOnly=True)
        self.detail.setObjectName('domainEvidence')
        p.addWidget(self.detail)
        self.tabs.addTab(page,ui('Числа и опора'))
        page=QWidget()
        p=QVBoxLayout(page)
        self.pair=combo('domainPair',[(a+'|'+b,self.targets[a]+' ↔ '+self.targets[b])
                                      for i,a in enumerate(TARGETS) for b in TARGETS[i+1:]])
        p.addWidget(self.pair)
        self.pair_note=QLabel()
        self.pair_note.setWordWrap(True)
        p.addWidget(self.pair_note)
        self.pairs=table(('ID A','ID B','Vij (µm³)','Vi (µm³)','Vj (µm³)','Vij/Vi','Vij/Vj','IoU'))
        self.pairs.setObjectName('domainPairRows')
        p.addWidget(self.pairs)
        self.tabs.addTab(page,ui('Объёмные связи ID'))
        self.old=QPlainTextEdit(readOnly=True)
        self.tabs.addTab(self.old,ui('Архивные определения'))
        actions=QHBoxLayout()
        base.addLayout(actions)
        self.object=combo('domainOriginalId',[])
        actions.addWidget(QLabel(ui('Исходный ID')))
        actions.addWidget(self.object)
        self.view=button(ui('Маска в XY/XZ/YZ'),self.show_mask,actions,'openDomainMask')
        actions.addStretch()
        self.coordinate=QLabel()
        self.coordinate.setWordWrap(True)
        base.addWidget(self.coordinate)
        self.object.currentIndexChanged.connect(self.object_detail)
        self.tabs.currentChanged.connect(self.filter_controls)
        self.animal.currentIndexChanged.connect(self.change_project)
        self.scene.currentIndexChanged.connect(self.change_scene)
        for w in (self.target,self.region,self.domain,self.count,self.depth,self.pair):
            w.currentIndexChanged.connect(self.render)
        self.refresh_history()
        self.set_busy(False)
        if self.history.count():
            self.reopen()
        else:
            self.notice.setText(ui('Для расчёта выбран принятый комплект {0}.',parent_ref['id'][:16]))

    def refresh_history(self,selected=None):
        state=self.owner.state
        selected=selected or state.get('article_domain_heads',{}).get(self.ref['id'])
        items=[(k,r) for k,r in state.get('article_domain_results',{}).items() if r['supplement']==self.ref['id']]
        self.history.clear()
        for k,r in sorted(items):
            self.history.addItem(k[:16],r)
            if selected==k:
                self.history.setCurrentIndex(self.history.count()-1)

    def set_busy(self,busy):
        writable=not (self.root/'PORTABLE.json').exists()
        self.start.setEnabled(writable and not busy)
        self.pick.setEnabled(writable and not busy)
        self.occupancy.setEnabled(writable and not busy)
        self.stop.setEnabled(busy)
        self.history.setEnabled(bool(self.history.count()) and not busy)
        for w in (self.animal,self.scene,self.target,self.region,self.domain,self.count,self.depth,
                  self.pair,self.tabs,self.object):
            w.setEnabled(bool(self.reader) and not busy)
        self.filter_controls(self.tabs.currentIndex())
        self.view.setEnabled(not busy and self.current is not None and self.target.currentData() in self.current['mask_targets'])

    def filter_controls(self, page):
        # The association table always uses observed masks. The archive uses the original channel frame.
        enabled=self.tabs.isEnabled()
        self.region.setEnabled(enabled and page in (0,1))
        for control in (self.domain,self.count,self.depth):
            control.setEnabled(enabled and page==0)

    def pick_inputs(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Закреплённый профиль или пакет ткани'),'', 'JSON (*.json)')
        if name:
            self.input_path=Path(name)
            self.notice.setText(ui('Выбран файл {0}.',self.input_path.name))

    def background(self,fn,done):
        if self.worker:
            return
        self.set_busy(True)
        t=self.worker=Work(fn,self)
        result={}
        t.progress.connect(lambda n,total,label:self.notice.setText(ui('Измерено полей {0}/{1} · {2}',n,total,label)),Qt.QueuedConnection)
        t.result.connect(lambda v:result.update(value=v),Qt.QueuedConnection)
        t.failed.connect(lambda e:result.update(error=e),Qt.QueuedConnection)
        def finish():
            self.worker=None
            try:
                if 'value' in result:
                    done(result['value'])
                elif 'error' in result:
                    self.notice.setText(diagnostic(result['error']))
            finally:
                self.set_busy(False)
                t.deleteLater()
        t.finished.connect(finish,Qt.QueuedConnection)
        t.start()

    def cancel(self):
        if self.worker:
            self.worker.cancel.set()

    def reject(self):
        if self.worker:
            self.cancel()
            self.notice.setText(ui('Завершение текущего поля…'))
        else:
            super().reject()

    def calculate(self):
        expected=self.owner.revisions()
        path,model=self.input_path,self.occupancy.isChecked()
        def build(stop,progress):
            ref,v=A.register(self.root,self.ref,expected=expected,input_path=path,depth_model=model,
                             boundary=stop,progress=progress)
            return ref,A.Reader(self.root,v)
        def accepted(value):
            ref,reader=value
            self.owner.state.setdefault('article_domain_results',{})[ref['id']]=ref
            self.owner.state.setdefault('article_domain_heads',{})[self.ref['id']]=ref['id']
            self.refresh_history(ref['id'])
            self.owner.refresh()
            self.present(reader)
        self.notice.setText(ui('Проверка принятого комплекта…'))
        self.background(build,accepted)

    def reopen(self,*_):
        ref=self.history.currentData()
        if ref:
            self.background(lambda stop,progress:A.Reader(self.root,A.open_result(self.root,ref)),self.present)

    def present(self,reader):
        self.reader=reader
        self.occupancy.setChecked(reader.result['recipe']['constant_occupancy'])
        self.notice.setText(ui('{0} полей · редакция {1}. Суммарный объём относится к наблюдениям по полям.',
                              len(reader.index),reader.result['id'][:16]))
        self.animal.blockSignals(True)
        self.animal.clear()
        for a in sorted(reader.projects):
            self.animal.addItem(a,a)
        self.animal.blockSignals(False)
        self.change_project()

    def change_project(self,*_):
        if not self.reader:
            return
        a=self.animal.currentData()
        self.scene.blockSignals(True)
        self.scene.clear()
        for v in self.reader.index:
            if v['animal']==a:
                self.scene.addItem(v['scene'],v['scene'])
        self.scene.blockSignals(False)
        self.change_scene()

    def change_scene(self,*_):
        a,s=self.animal.currentData(),self.scene.currentData()
        self.current=self.reader.field(a,s) if self.reader and a and s else None
        self.render()

    def render(self,*_):
        f=self.current
        if not f:
            return
        a=f['animal']
        t,z,d=self.target.currentData(),self.region.currentData(),self.domain.currentData()
        group=(t,z,d)
        r=next((x for x in f['rows'] if (x['target'],x['region'],x['domain'])==group),None)
        p=next((x for x in self.reader.projects[a] if (x['target'],x['region'],x['domain'])==group),None)
        projected=self.depth.currentData()=='MODEL'
        mode=self.count.currentData()
        nk=mode+('40' if projected else '')
        vk='V40' if projected else 'V'
        lines=[ui('Поле {0} · CZI {1} · {2}',f['scene'],f['source'],str(f['selectors'])),
               ui('CORE Z {0} · наблюдаемая толщина {1} мкм · между центрами {2} мкм',
                  str(f['core_source_z']),number(f['h_um']),number(f['centre_span_um'])),
               ui('Приобретённые слои Z: {0}',str(f['acquired_source_z']))]
        cells=[]
        ids=None
        if r and p:
            n,v=r[nk],r[vk]
            from .article_domain_math import density
            pp=p[nk]
            cells=[(ui('Поле'),number(n),number(v),number(density(n,v)),number(r['k']),int(n is not None and v is not None)),
                   (a,number(pp['n']),number(pp['v']),number(pp['density_mm3']),', '.join(map(number,pp['factors'])) or '—',
                    str(pp['fields'])+'/'+str(p['expected']))]
            ids=r['complete_ids' if mode=='complete' else 'ids']
            lines += [ui('Источник {0} · состояние {1}',r['source'],explanation(r['status'])),
                      ui('Перенос по глубине: {0}', explanation(r['model'] or r['model_reason'])),
                      ui('ID объектов: {0}',', '.join(map(str,ids)) if ids else '∅' if ids==[] else ui('Список ID отсутствует')),
                      ui('Причины пропусков по проекту: {0}',join_text(', ',[explanation(reason) for reason in pp['reasons']]) or '—')]
        else:
            lines.append(ui('Это сочетание области, канала и опоры не определено.'))
        layout=f.get('sampling') or dict(status='SPATIAL_PLACEMENT_UNKNOWN',overlaps=[])
        lines.extend([ui('Положение поля: {0}',explanation(layout['status'])),
                      ui('Поканальный источник {0} · профиль P10 {1}',f['units'].get(t,'—'),f.get('guard') or '—')])
        if layout['overlaps']:
            lines.append(ui('Пересечения площадок: {0}',', '.join(o['scene'] for o in layout['overlaps'])))
        if f['differences']:
            lines.append(ui('Расхождений с архивным определением: {0}',len(f['differences'])))
        self.metrics.setHorizontalHeaderItem(1,QTableWidgetItem(ui('N* · оценка') if projected else ui('N · якоря')))
        self.metrics.setHorizontalHeaderItem(2,QTableWidgetItem(ui('V* · мкм³') if projected else ui('V · мкм³')))
        fill(self.metrics,cells)
        self.detail.setPlainText(join_text('\n',lines))
        previous=self.object.currentData()
        self.object.clear()
        for i in ids or []:
            self.object.addItem(str(i),i)
        idx=self.object.findData(previous)
        if idx>=0:
            self.object.setCurrentIndex(idx)
        self.view.setEnabled(t in f['mask_targets'] and not self.worker)
        self.view.setToolTip(ui('Исходная маска целевого канала') if t in f['mask_targets'] else ui('Байты маски для этого поля отсутствуют.'))
        historic=next((v for v in f['legacy'] if v['target']==t),None)
        self.old.setPlainText(join_text('\n',[ui('Архивные единицы 6/8 недель сохранены с их исходным правилом P10.'),
            ui('Объём CORE {0} мкм³ · общая рамка {1} мкм³ · рамка канала {2} мкм³',*map(number,
               (historic['core_um3'],historic['common_um3'],historic['frame_um3']))),
            ui('Исходные P10 ID: {0}',str(historic['channel_guard_ids']))]) if historic else ui('Архивный источник для поля отсутствует.'))
        self.object_detail()
        self.show_pairs()

    def object_detail(self,*_):
        self.coordinate.clear()
        if not self.current:
            return
        t=self.target.currentData()
        sid=self.object.currentData()
        obj=next((o for o in self.current['objects'].get(t) or [] if o['id']==sid),None)
        if obj:
            xyz=lambda p:' / '.join(number(x) for x in p) if p is not None else '—'
            self.coordinate.setText(ui('ID {0} · центр bbox X/Y/Z, мкм: {1} · центр массы X/Y/Z, мкм: {2}',
                                      sid,xyz(obj['anchor']),xyz(obj['centroid'])))

    def show_pairs(self):
        a,b=self.pair.currentData().split('|')
        z=self.region.currentData()
        group=next((p for p in self.current['pairs'] if (p['a'],p['b'],p['region'])==(a,b,z)),None)
        rows=[]
        if group and group['rows'] is not None:
            for r in group['rows']:
                rows.append((r['a'],r['b'],*(number(r[k]) for k in ('Vij','Va','Vb','a_fraction','b_fraction','IoU'))))
            a,b=group['target'],group['donor']
            note=ui('Наблюдаемые пары · A с 0/1/несколькими B: {0}/{1}/{2} · B с 0/1/несколькими A: {3}/{4}/{5} · пересечение {6} мкм³ · доли {7} / {8}',
              a['zero'],a['one'],a['multiple'],b['zero'],b['one'],b['multiple'],number(group['intersection']),
              number(a['fraction']),number(b['fraction']))
            project=self.reader.pairs.get(self.current['animal'],[])
            paired=next((q for q in project if (q['a'],q['b'],q['region'])==(group['a'],group['b'],z)),None)
            if paired:
                note=join_text('\n',[note,ui('По проекту {0}/{1} полей · объектов A с партнёром {2} · доли объёма {3} / {4}',
                    paired['fields'],paired['expected'],paired['target']['linked'],number(paired['target']['fraction']),
                    number(paired['donor']['fraction']))])
            self.pair_note.setText(note)
        else:
            self.pair_note.setText(ui('Связи недоступны: {0}',explanation(group['status']) if group else ui('Выберите D, I или E.')))
        fill(self.pairs,rows)

    def show_mask(self):
        from .article_domain_mask_ui import MaskDialog
        f=self.current
        target=self.target.currentData()
        selected=self.object.currentData()
        def ready(data):
            dlg=MaskDialog(data,f,target,selected,self)
            dlg.setAttribute(Qt.WA_DeleteOnClose)
            self.viewer=dlg
            dlg.open()
        self.background(lambda stop,progress:self.reader.mask((f['animal'],f['scene']),target),ready)
