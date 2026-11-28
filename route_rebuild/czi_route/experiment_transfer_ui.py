"""The experiment CHECK matrix and its addressed stack viewer."""

from .ui_text import ui, join_text, diagnostic
import json
from pathlib import Path

from PySide6.QtCore import Qt,Signal
from PySide6.QtGui import QImage,QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSlider, QVBoxLayout
from .qt_text import QCheckBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTabWidget, QWidget

from . import experiment_manager as E,experiment_transfer as T,experiment_transfer_results as R
from . import experiment_transfer_worker as Worker,learning_collections as Collections
from .analysis_contracts import read
from .core import TARGETS
from .experiment_question_ui import Work,combo,fill,table
from .learning_ui import NAMES
from .route_layout import fit_available,guard_form_wheels


def button(layout,label,handler,name=''):
    item=QPushButton(label)
    item.setObjectName(name)
    item.clicked.connect(handler)
    layout.addWidget(item)
    return item


def note(text=''):
    label=QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    return label


def picked(list_):
    return [list_.item(i).data(Qt.UserRole) for i in range(list_.count())
            if list_.item(i).checkState()==Qt.Checked]


def checklist(list_,rows,previous):
    list_.clear()
    for key,label,tip in rows:
        item=QListWidgetItem(label)
        item.setData(Qt.UserRole,key)
        item.setToolTip(tip)
        item.setCheckState(Qt.Checked if key in previous else Qt.Unchecked)
        list_.addItem(item)


def pp(value):
    return None if value is None else f'{100*value:+.4g} п.п.'


CAPTIONS={
    'COMPLETE':ui('Готово'),'PARTIAL':ui('Часть ячеек недоступна'),'WAIT_INPUTS':ui('Ожидаются входы'),'PAUSED':ui('Пауза'),
    'PAUSED_LIMIT':ui('Лимит времени'),'PAUSED_DISK':ui('Недостаточно места'),'CANCELLED':ui('Отменено'),
    'WAIT_GT':ui('Нужна GT'),'WAIT_CHECK_ROSTER':ui('Нужен состав CHECK'),'SUPERSEDED_GT':ui('Появилась новая GT'),
    'TRAIN_OVERLAP':ui('Участок пересекается с TRAIN'),'ANCESTRY_UNKNOWN':ui('История TRAIN не подтверждена'),
    'ACQUISITION_UNKNOWN':ui('Не закреплена съёмка'),'REPEAT_CHECK_REGION':ui('Повтор участка CHECK'),
    'WAIT_BASE_WEIGHTS':ui('Нужны веса BASE'),'WAIT_FROZEN_ASSEMBLY':ui('Нужна замороженная сшивка'),
    'WAIT_CHILD_TRAINING_RESULT':ui('Ожидаются веса потомка'),'WAIT_BOUND_NATIVE_RAW':ui('Нужен проверенный RAW'),
    'LOCAL_RECHECK':ui('Пересчитано по сохранённым маскам'),
    'WAIT_COMPATIBLE_CHECK_PREDICTION':ui('Нужен совместимый сохранённый прогноз'),
    'CHECK_GT_NOT_CURRENT':ui('Другая редакция GT или повтор поля'),
    'CHECK_MODEL_P10_STALE':ui('Изменилась применимая рамка P10'),
    'CHECK_COMPUTE_RETURN':ui('Другой запрос или изменённый прогноз'),
    'CHECK_COMPUTE_RUNTIME':ui('Нужна закреплённая вычислительная среда'),
    'CHECK_PREDICTION_FIELDS':ui('Нет совместимых исходных логитов'),
    'ANALYSIS_COMMIT_CHANGED':ui('Повреждён файл возврата'),
    'MEASURED':ui('Уже измерено'),'REUSE':ui('Есть совместимый прогноз'),
    'NEEDS_PREDICTION':ui('Нужен прогноз'),
    'HISTORICAL':ui('Ранее просмотрен'),'NO_RECORDED_LOOK':ui('Просмотр CHECK ещё не зафиксирован'),
}


def caption(code):
    return CAPTIONS.get(code,code)


def source_images(root,row,slot,*,local_only=False):
    import numpy as np
    source=slot['source']
    if not source:
        return None
    with np.load(E.checked(root,source['data']),allow_pickle=False) as stored:
        image,gt,support=(stored[k] for k in ('image','labels','support'))
    labels=None
    cell=row['cell']
    if cell:
        folder=T.folder(root)/'cells'/cell['key']
        if local_only and not folder.exists() and cell['conditions']['assembly_sha256'] is None:
            prediction=T.sha(cell['prediction'])
            labels=Worker._read_prediction(T.folder(root)/'predictions'/prediction,prediction,list(gt.shape))
        else:
            verified=Worker.read_cell(folder,cell['key'])
            stable=('prediction','conditions','weights_sha256','GT_ref')
            if verified!=cell and (not local_only or any(cell[k]!=verified[k] for k in stable)):
                raise T.RouteError('TRANSFER_CELL_CHANGED',ui('В просмотрщике обнаружена другая редакция ячейки.'))
            labels=np.load(folder/'labels.npy',allow_pickle=False)
        if labels.shape!=gt.shape or np.any(labels[~support.astype(bool)]):
            raise T.RouteError('TRANSFER_PROJECTION',ui('Сохранённая маска вне точной опоры CHECK.'))
        if row['mode']=='RAW':
            with np.load(E.checked(root,cell['conditions']['input']['model_input_ref']),allow_pickle=False) as stored:
                image=stored['image']
    return image,gt,support,labels,source['geometry']['source_z']


class StackDialog(QDialog):
    def __init__(self,row,slot,model,images,parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(ui('Стек CHECK · ')+str(row['scene_id'] or row['biological_unit_id']))
        layout=QVBoxLayout(self)
        layout.addWidget(note(join_text(' · ', ([row['biological_unit_id'],NAMES[row['target']],row['mode'],row['level'],
            str(caption(row['reason']) or row['independence'] or row['state'])]))))
        tabs=QTabWidget()
        layout.addWidget(tabs)
        proof=QPlainTextEdit()
        proof.setReadOnly(True)
        proof.setObjectName('transferCellProtocol')
        proof.setPlainText(json.dumps(dict(row=row,source=slot['source'],model=model),ensure_ascii=False,indent=2))
        if images:
            self.images=images
            view=QWidget()
            v=QVBoxLayout(view)
            grid=QGridLayout()
            grid.setRowStretch(1,1)
            v.addLayout(grid,1)
            self.panes=[]
            for i,name in enumerate((row['mode'] if row['cell'] or row['mode']=='W' else ui('W · основа GT'),
                                     'GT',ui('Прогноз'))):
                grid.addWidget(note(name),0,i)
                label=QLabel('—')
                label.setMinimumSize(175,175)
                label.setAlignment(Qt.AlignCenter)
                label.setStyleSheet('background:#20252b;color:#fff')
                grid.addWidget(label,1,i)
                self.panes.append(label)
            control=QHBoxLayout()
            self.z=QSlider(Qt.Horizontal)
            self.z.setObjectName('transferViewZ')
            self.z.setRange(0,len(images[-1])-1)
            self.z.setValue(len(images[-1])//2)
            self.plane=note()
            control.addWidget(self.plane)
            control.addWidget(self.z,1)
            v.addLayout(control)
            self.z.valueChanged.connect(self.draw)
            tabs.addTab(view,ui('Изображения и маски'))
            self.draw(self.z.value())
        tabs.addTab(proof,ui('Протокол и хеши'))
        button(layout,ui('Закрыть'),self.close)
        fit_available(self,1000,560)

    def draw(self,index):
        import numpy as np
        from scipy.ndimage import maximum_filter,minimum_filter
        volume,gt,support,pred,z=self.images
        self.plane.setText(ui('Приобретённый Z {0}', (z[index])))
        raw=volume[index]
        samples=raw[support[index].astype(bool)]
        lo,hi=np.percentile(samples,[1,99]) if samples.size else (0.,1.)
        pixels=(255*np.clip((raw-lo)/max(float(hi-lo),1e-12),0,1)).astype(np.uint8)
        for i,(label,mask) in enumerate(zip(self.panes,(None,gt,pred))):
            if i==2 and mask is None:
                label.setText(ui('Прогноз ещё недоступен'))
                continue
            rgb=np.repeat(pixels[:,:,None],3,axis=2)
            if mask is not None:
                plane=mask[index]
                outline=(plane>0)&(maximum_filter(plane,3)!=minimum_filter(plane,3))
                rgb[outline]=(116,229,170) if i==1 else (255,180,103)
            h,w=rgb.shape[:2]
            frame=QImage(rgb.data,w,h,w*3,QImage.Format_RGB888)
            label.setPixmap(QPixmap.fromImage(frame).scaled(260,260,Qt.KeepAspectRatio,Qt.FastTransformation))


class TransferDialog(QDialog):
    trainRequested=Signal(object)

    def __init__(self,root,parent=None,*,local_only=False):
        super().__init__(parent)
        self.root=Path(root)
        self.local_only=local_only
        self.base=None
        self.task=None
        self.job=None
        self.snapshot=None
        self.m10c_active=False
        self.views=[]
        self.visible_rows=[]
        self.setWindowTitle(ui('Проверка переноса · матрица CHECK'))
        layout=QVBoxLayout(self)
        self.tabs=QTabWidget()
        layout.addWidget(self.tabs,1)
        self.status=note(ui('Открывается каталог эксперимента…'))
        self.status.setObjectName('transferStatus')
        layout.addWidget(self.status)
        self.progress=QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self._design()
        self._results()
        if local_only:
            self.tabs.setTabVisible(0,False)
            self.tabs.setCurrentIndex(1)
        control=QHBoxLayout()
        layout.addLayout(control)
        self.pause=button(control,ui('Пауза'),lambda:self.control('PAUSE'),'transferPause')
        self.resume=button(control,ui('Продолжить'),self.restart,'transferResume')
        self.stop=button(control,ui('Отменить расчёт'),lambda:self.control('CANCEL'),'transferCancel')
        self.extend=button(control,ui('Добавить время и продолжить'),lambda:self.restart(extend=True))
        if local_only:
            for w in (self.pause,self.resume,self.stop,self.extend):
                w.hide()
        self.m10c_pause=button(control,ui('Пауза дозапроса'),self.pause_compute,'transferPauseCompute')
        self.m10c_pause.hide()
        control.addStretch(1)
        self.close_button=button(control,ui('Закрыть'),self.close)
        fit_available(self,1210,835)
        guard_form_wheels(self)
        self.refresh()

    def _design(self):
        self.design=QWidget()
        layout=QVBoxLayout(self.design)
        form=QFormLayout()
        layout.addLayout(form)
        self.title=QLineEdit(ui('Проверка переноса'))
        self.env=combo([(ui('Реальные данные'),'REAL'),(ui('Учебные данные SYN'),'SYNTHETIC')])
        self.env.setObjectName('transferEnvironment')
        self.policy=combo([(ui('Все заявленные пары'),'FULL_REQUIRED'),(ui('Только доступные пары'),'AVAILABLE_ONLY')])
        self.minutes=QSpinBox()
        self.minutes.setRange(1,10080)
        self.minutes.setValue(120)
        self.minutes.setSuffix(ui(' мин'))
        form.addRow(ui('Название'),self.title)
        form.addRow(ui('Данные'),self.env)
        form.addRow(ui('Допуск пар'),self.policy)
        form.addRow(ui('Время расчёта / продление'),self.minutes)
        part=QHBoxLayout()
        layout.addLayout(part,1)
        self.projects,self.collections,self.models=(QListWidget() for _ in range(3))
        for name,caption,list_ in [('transferProjects',ui('Участники'),self.projects),
                ('transferCheckSets',ui('Закреплённые редакции CHECK'),self.collections),
                ('transferModels',ui('Версии весов из каталога'),self.models)]:
            col=QVBoxLayout()
            part.addLayout(col,1)
            col.addWidget(note(caption))
            list_.setObjectName(name)
            col.addWidget(list_)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.filters={}
        for key,label,on in [*((t,NAMES[t],True) for t in TARGETS),('XY','XY',True),('3D','3D',True),
                              ('W','W',True),('RAW','RAW',False),('BASE','BASE',True)]:
            box=QCheckBox(label)
            box.setChecked(on)
            box.setObjectName('transferOption'+key)
            row.addWidget(box)
            self.filters[key]=box
        self.pending=QCheckBox(ui('Показать ожидаемого потомка выбранных моделей'))
        layout.addWidget(self.pending)
        self.base_file=QLineEdit()
        self.assembly_file=QLineEdit()
        for label,field in ((ui('Файл весов BASE'),self.base_file),(ui('Замороженная сшивка XY → 3D'),self.assembly_file)):
            pick=QHBoxLayout()
            pick.addWidget(field,1)
            field.setPlaceholderText(ui('При наличии совместимого входа'))
            button(pick,ui('Выбрать…'),lambda _,f=field,label=label:self.pick_file(f,label))
            form.addRow(label,pick)
        toolbar=QHBoxLayout()
        layout.addLayout(toolbar)
        button(toolbar,ui('Обновить входы'),self.refresh)
        button(toolbar,ui('Закрепить выбранный CHECK…'),self.open_collections)
        self.train_button=button(toolbar,ui('Дообучить от выбранных весов…'),self.train)
        self.freeze=button(toolbar,ui('Закрепить план'),lambda:self.start_run(calculate=False),'transferFreeze')
        self.start=button(toolbar,ui('Выполнить проверку'),self.start_run,'transferStart')
        self.env.currentIndexChanged.connect(self.populate)
        self.tabs.addTab(self.design,ui('Входы'))

    def _results(self):
        page=QWidget()
        layout=QVBoxLayout(page)
        toolbar=QHBoxLayout()
        layout.addLayout(toolbar)
        self.history=combo([])
        self.history.setObjectName('transferRuns')
        toolbar.addWidget(self.history,1)
        self.history.activated.connect(self.open_history)
        button(toolbar,ui('Открыть опубликованный отчёт…'),self.import_publication,'transferOpenPublication')
        self.local_check=button(toolbar,ui('Сверить сохранённые прогнозы'),self.recheck_saved,'transferRecheckSaved')
        self.local_check.setVisible(self.local_only)
        self.export_button=button(toolbar,ui('Сохранить HTML, PDF, CSV и JSON…'),self.export_publication,'transferExport')
        requests=QHBoxLayout()
        layout.addLayout(requests)
        self.missing_predictions=button(requests,ui('Подготовить дозапрос…'),self.prepare_predictions,'transferPrepareMissing')
        self.receive_predictions=button(requests,ui('Принять прогнозы…'),self.take_predictions,'transferAcceptMissing')
        button(requests,ui('Сверить архив CHECK…'),self.open_archive_audit,'transferAuditArchive')
        self.only_selected=QCheckBox(ui('Только выбранная ячейка'))
        self.only_selected.setObjectName('transferOnlySelected')
        self.only_selected.toggled.connect(lambda *_:self.buttons())
        requests.addWidget(self.only_selected)
        requests.addStretch(1)
        self.stats=note(ui('Нет открытой матрицы.'))
        self.stats.setObjectName('transferStatistics')
        layout.addWidget(self.stats)
        views=QTabWidget()
        self.views_widget=views
        layout.addWidget(views,1)
        matrix=QWidget()
        box=QVBoxLayout(matrix)
        tools=QHBoxLayout()
        box.addLayout(tools)
        self.channel=combo([(ui('Все каналы'),None),*((NAMES[t],t) for t in TARGETS)])
        self.arm=combo([(ui('Все версии'),None)])
        self.mode=combo([(ui('Все входы'),None),('W','W'),('RAW','RAW')])
        self.level=combo([(ui('Все уровни'),None),('XY','XY'),('3D','3D')])
        for w in (self.channel,self.arm,self.mode,self.level):
            tools.addWidget(w)
            w.currentIndexChanged.connect(self.apply_filters)
        self.page=QSpinBox()
        self.page.setMinimum(1)
        self.page.setPrefix(ui('Стр. '))
        tools.addWidget(self.page)
        self.page.valueChanged.connect(self.draw_matrix)
        self.matrix=table(['n',ui('Стек'),ui('Канал'),ui('Веса'),'CHECK',ui('Вход'),ui('Уровень'),'AP50','AP75',ui('Сшивка'),ui('Допуск / состояние')])
        self.matrix.setObjectName('transferMatrix')
        box.addWidget(self.matrix,1)
        row=QHBoxLayout()
        box.addLayout(row)
        self.open_cell=button(row,ui('Открыть GT, прогноз и протокол…'),self.cell,'transferOpenCell')
        self.matrix.doubleClicked.connect(self.cell)
        self.matrix.currentCellChanged.connect(lambda *_:self.buttons())
        views.addTab(matrix,ui('Ячейки CHECK'))
        self.effects=table(['n',ui('Группа'),ui('Канал'),ui('До → после'),ui('Вход / уровень'),ui('Метрика'),
                            ui('Парное изменение'),ui('Доступные пары'),ui('Пар с числом / всего'),ui('Причина')])
        self.effects.setObjectName('transferEffects')
        views.addTab(self.effects,ui('Парные эффекты'))
        self.absolute=table(['n',ui('Канал'),ui('Веса'),'CHECK',ui('Вход / уровень'),'AP50','AP75',ui('Стеки AP50'),
                             'N GT',ui('N прогноз'),ui('V, мкм³'),ui('B, мм⁻³'),ui('A, мм⁻³'),ui('Стеки P10')])
        self.absolute.setObjectName('transferAbsolute')
        views.addTab(self.absolute,ui('По животным'))
        self.lineage=table([ui('Канал'),ui('Версия / ветвь'),ui('SHA весов'),ui('Предшественник'),'TRAIN n',ui('Источники TRAIN'),ui('Доза / обновления'),ui('Состояние')])
        self.lineage.setObjectName('transferLineage')
        views.addTab(self.lineage,ui('Версии и TRAIN'))
        self.lineage.doubleClicked.connect(self.model_details)
        self.tabs.addTab(page,ui('Результаты и история'))

    def pick_file(self,field,label):
        path,_=QFileDialog.getOpenFileName(self,label)
        if path:
            field.setText(path)

    def _work(self,action,done):
        if self.task:
            return
        task=Work(action,self)
        self.task=task
        self.progress.setRange(0,0)
        self.progress.show()
        self.buttons()
        outcome={}
        def progress(value,total,title):
            self.progress.setRange(0,total)
            self.progress.setValue(value)
            self.status.setText(ui('Проверено {0}/{1} · {2}', (value), (total), (title)))
        def finish():
            self.task=None
            self.m10c_active=False
            self.m10c_pause.setEnabled(True)
            self.progress.hide()
            task.deleteLater()
            try:
                if 'error' in outcome:
                    self.status.setText(str(outcome['error']))
                elif 'value' in outcome:
                    self.status.setText(ui('Готово.'))
                    done(outcome['value'])
            except Exception as error:
                self.status.setText(diagnostic(error))
            self.buttons()
        task.result.connect(lambda value:outcome.update(value=value),Qt.QueuedConnection)
        task.failed.connect(lambda error:outcome.update(error=error),Qt.QueuedConnection)
        task.progress.connect(progress)
        task.finished.connect(finish,Qt.QueuedConnection)
        task.start()

    def refresh(self):
        def operation(boundary,progress):
            if self.local_only:
                from .experiment_comparison import inspection_context
                base,_=inspection_context(self.root)
            else:
                base=E.read(self.root)
            return base,R.history(self.root)
        def accepted(result):
            self.base,paths=result
            if not any(p['environment']=='REAL' for p in self.base['projects'].values()):
                self.env.setCurrentIndex(self.env.findData('SYNTHETIC'))
            self.show_jobs(paths)
            self.populate()
        self._work(operation,accepted)

    def show_jobs(self,paths):
        self.history.clear()
        self.history.addItem(ui('Выберите сохранённый запуск'),None)
        for item in paths:
            key=item['snapshot'] or ui('План')
            suffix='' if item['current'] else ui(' · история')
            self.history.addItem(ui('{0} · {1}{2}', (item['title']), (key[:12]), (suffix)),item)
            if self.job and item['path']==str(self.job) and item['current']:
                self.history.setCurrentIndex(self.history.count()-1)

    def populate(self,*_):
        if self.base is None:
            return
        env=self.env.currentData()
        projects=[(p['project_id'],ui('{0} · {1}', (p['biological_unit_id']), (p['title'])),p['project_id'])
                  for p in self.base['projects'].values() if p['environment']==env and not p['archived']]
        model=[(m['id'],ui('{0} · {1} · {2} · {3}', (NAMES[m['target']]), (m['route']), (m['model_kind']), (m['weights']['sha256'][:10])),
                ui('{0}\n{1}', (m['id']), (m['weights']['sha256']))) for m in self.base['models'].values() if m['data_environment']==env]
        check=[(r['id'],ui('{0} · {1} каналов стеков · {2}', (r['name']), (len(r['source_ids'])), (r['id'][:8])),r['id'])
               for r in Collections.index(self.base)['revisions'].values() if r['environment']==env and r['role']=='CHECK']
        old=set(picked(self.projects))
        checklist(self.projects,projects,old or {p[0] for p in projects})
        old=set(picked(self.collections))
        checklist(self.collections,check,old or ({check[0][0]} if len(check)==1 else set()))
        checklist(self.models,model,picked(self.models))

    def open_collections(self):
        if self.parent():
            self.parent().open_channel_catalog()

    def train(self):
        chosen=picked(self.models)
        targets={self.base['models'][m]['target']:m for m in chosen}
        if not chosen or len(targets)!=len(chosen):
            self.status.setText(ui('Для старта дообучения отметьте по одной версии нужных каналов.'))
            return
        self.trainRequested.emit(targets)

    def start_run(self,*,calculate=True):
        chosen=lambda keys:[k for k in keys if self.filters[k].isChecked()]
        models=picked(self.models)
        req=dict(title=self.title.text(),environment=self.env.currentData(),projects=picked(self.projects),
                 collections=picked(self.collections),models=models,targets=chosen(TARGETS),levels=chosen(T.LEVELS),
                 inputs=chosen(T.INPUTS),include_base=self.filters['BASE'].isChecked(),
                 pending_child=models if self.pending.isChecked() else [],pair_policy=self.policy.currentData())
        options=dict(base_checkpoint=self.base_file.text() or None,assembly_path=self.assembly_file.text() or None,
                     maximum_seconds=self.minutes.value()*60,expected_commit=self.base.get('_composite_commit'))
        def operation(boundary,progress):
            job=T.create(self.root,req,**options,boundary=boundary)
            snapshot=R.read_snapshot(job) if (job/'HEAD.json').is_file() else None
            return job,snapshot,R.history(self.root)
        def accepted(result):
            self.job,snapshot,paths=result
            self.snapshot=None
            self.show_jobs(paths)
            self.tabs.setCurrentIndex(1)
            if snapshot:
                self.set_snapshot(snapshot)
            elif calculate:
                self.calculate()
            else:
                self.set_snapshot(None)
                self.status.setText(ui('План CHECK закреплён. Можно подготовить дозапрос.'))
        self._work(operation,accepted)

    def calculate(self):
        job=self.job
        def operation(boundary,progress):
            return Worker.run(self.root,job,progress=progress,external_boundary=boundary),R.history(self.root)
        def result(value):
            snapshot,paths=value
            self.show_jobs(paths)
            self.set_snapshot(snapshot)
        self._work(operation,result)

    def recheck_saved(self):
        ref=self.history.currentData()
        if not self.local_only or not ref:
            return
        def operation(boundary,progress):
            from .experiment_check_prediction import recheck
            return recheck(self.root,Path(ref['path']),snapshot_id=ref.get('snapshot'),
                           boundary=boundary,progress=progress)
        self._work(operation,self.set_snapshot)

    def prepare_predictions(self):
        from . import experiment_check_compute as Compute
        ref=self.history.currentData()
        if not ref or not ref['current']:
            return
        job=Path(ref['path'])
        row=None
        if self.only_selected.isChecked():
            index=self.matrix.currentRow()
            if not self.snapshot or not 0<=index<len(self.displayed):
                return
            row=self.displayed[index]
        filters={k:w.currentData() for k,w in (('target',self.channel),('mode',self.mode),
                                               ('level',self.level),('model_id',self.arm))}
        minutes=self.minutes.value()

        def operation(boundary,progress):
            addresses=[]
            plan=T.read_plan(job)
            for key,spec,_,_,_ in Worker.specifications(plan):
                if row is not None:
                    if all(row[k]==v for k,v in spec.items()):
                        addresses.append(key)
                elif all(value is None or spec[k]==value for k,value in filters.items()):
                    addresses.append(key)
            prepared=Compute.prepare(self.root,job,selected=addresses,maximum_seconds=minutes*60,
                                     boundary=boundary,progress=progress)
            participants={pid:info['biological_unit_id'] for pid,info in plan['projects'].items()}
            return dict(prepared,execution=Compute.local_execution(job,prepared['request']),participants=participants)

        self._work(operation,lambda value:self.review_predictions(job,value))

    def review_predictions(self,job,prepared):
        from . import experiment_check_compute as Compute
        from collections import Counter
        package,value=prepared['package'],prepared['request']
        counts=Counter(r['state'] for r in value['rows'])
        costs=Compute.estimates(value)
        execution=prepared['execution']
        expired=execution is not None and execution['remaining_seconds']<=0
        minutes=value['maximum_seconds']//60
        dialog=QDialog(self)
        dialog.setWindowTitle(ui('Дозапрос прогнозов CHECK'))
        layout=QVBoxLayout(dialog)
        label=note(ui('Новых прогнозов {0} · ячеек с сохранённым прогнозом {1} · уже измерено {2} · ожидают входы {3}\nВходные файлы {4:.2f} МиБ · массивы возврата около {5:.2f} МиБ · исходный лимит {6} мин',
                       (costs['predictions']), (counts['REUSE']), (counts['MEASURED']), (counts['HELD']), (costs['input_bytes'] / 1024 ** 2), (costs['array_bytes'] / 1024 ** 2), (minutes)))
        label.setObjectName('transferMissingSummary')
        layout.addWidget(label)
        if prepared['recoverable']:
            layout.addWidget(note(ui('Готовы к восстановлению в матрице {0} сохранённых ячеек.', (prepared['recoverable']))))
        if execution is not None:
            seconds=round(execution['remaining_seconds'])
            layout.addWidget(note(ui('Локальный лимит исчерпан. Готовые прогнозы сохранены.') if expired else
                                  ui('Осталось {0} мин {1} с.', (seconds // 60), (seconds % 60))))
        grid=table([ui('Животное'),ui('Поле'),ui('Канал'),ui('Версия'),ui('Вход / уровень'),ui('Состояние')])
        grid.setObjectName('transferMissingRoster')
        fill(grid,[(prepared['participants'][r['project_id']],r['scene_id'],NAMES[r['target']],
                    r['model_id'][:13],r['mode']+' / '+r['level'],
                    caption(r['reason'] or r['state'])) for r in value['rows'][:200]])
        layout.addWidget(grid,1)
        if len(value['rows'])>200:
            layout.addWidget(note(ui('Показаны первые 200 из {0} ячеек. Отбор сохранён полностью.', (len(value['rows'])))))
        actions=QHBoxLayout()
        layout.addLayout(actions)
        if expired and costs['predictions']:
            button(actions,ui('Продлить на {0} мин', (minutes)),lambda:dialog.done(3),'transferExtendMissing')
        else:
            if costs['predictions']:
                title=ui('Продолжить локально') if execution else ui('Выполнить локально')
            else:
                title=ui('Обновить матрицу') if prepared['recoverable'] or not counts['REUSE'] else ui('Оценить сохранённые')
            local=button(actions,title,dialog.accept,'transferComputeLocal')
            local.setEnabled(bool(value['cases'] or counts['HELD'] or prepared['recoverable']))
        export=button(actions,ui('Сохранить пакет…'),lambda:dialog.done(2),'transferSaveMissingPackage')
        export.setEnabled(bool(costs['predictions']))
        button(actions,ui('Закрыть'),dialog.reject)
        fit_available(dialog,930,590)
        action=dialog.exec()
        if action==2:
            path=QFileDialog.getExistingDirectory(self,ui('Папка для адресного пакета CHECK'))
            if path:
                self._work(lambda boundary,_:Compute.export_request(package,path,boundary=boundary),
                           lambda p:self.status.setText(ui('Пакет сохранён · ')+str(p)))
        elif action in (QDialog.Accepted,3):
            result=job/'m10c-returns'/value['id']
            additional=value['maximum_seconds'] if action==3 else None
            def operation(boundary,progress):
                phase=None
                if costs['predictions']:
                    phase=Compute.execute(package,result,extend_seconds=additional,boundary=boundary,progress=progress)
                if phase and phase['state'].startswith('PAUSED'):
                    return phase,None,None
                received=Compute.accept(self.root,job,package,result if phase else None,
                                        boundary=boundary,progress=progress)
                return phase,received,R.history(self.root)
            self.m10c_active=True
            self._work(operation,lambda data:self.show_predictions(job,data))

    def take_predictions(self):
        from . import experiment_check_compute as Compute
        ref=self.history.currentData()
        if not ref or not ref['current']:
            return
        job=Path(ref['path'])
        package=QFileDialog.getExistingDirectory(self,ui('Папка исходного запроса CHECK'),str(job/'m10c-requests'))
        if not package:
            return
        result=QFileDialog.getExistingDirectory(self,ui('Папка полученных прогнозов CHECK'),str(job/'m10c-returns'))
        if not result:
            return

        def operation(boundary,progress):
            got=Compute.accept(self.root,job,package,result,boundary=boundary,progress=progress)
            return None,got,R.history(self.root)

        self.m10c_active=True
        self._work(operation,lambda data:self.show_predictions(job,data))

    def show_predictions(self,job,data):
        phase,received,history=data
        if received is None:
            self.status.setText(caption(phase['state'])+ui(' · Готовые прогнозы сохранены. Повторите дозапрос для продолжения.'))
            return
        self.job=job
        self.show_jobs(history)
        self.set_snapshot(received['snapshot'])
        counts=received['counts']
        issues=[f'{caption(k)} ({n})' for k,n in sorted(counts.items()) if k not in ('ACCEPTED','REUSED')]
        self.status.setText(ui('Принято {0} · уже учтено {1}', (counts.get('ACCEPTED', 0)), (counts.get('REUSED', 0)))+(
            ' · '+join_text(', ', (issues)) if issues else ''))

    def pause_compute(self):
        if self.m10c_active and self.task:
            self.task.cancel.set()
            self.m10c_pause.setEnabled(False)

    def open_history(self,*_):
        ref=self.history.currentData()
        if not ref:
            return
        path=Path(ref['path'])
        def accepted(value):
            self.job=path if ref['current'] else None
            self.set_snapshot(value)
        self._work(lambda *_:R.read_snapshot(path,ref['snapshot']) if ref['snapshot'] else None,accepted)

    def control(self,intent):
        if intent=='CANCEL' and QMessageBox.question(self,ui('Отменить расчёт'),
                ui('Отменить оставшиеся проверки? Готовые результаты сохранятся.'))!=QMessageBox.Yes:
            return
        try:
            Worker.control(self.job,intent)
            self.status.setText(ui('Ожидается завершение текущей операции…'))
            if not self.task:
                self.calculate()
        except Exception as error:
            self.status.setText(diagnostic(error))

    def restart(self,checked=False,*,extend=False):
        try:
            Worker.control(self.job,'RUN',extend_seconds=self.minutes.value()*60 if extend else None)
            self.calculate()
        except Exception as error:
            self.status.setText(diagnostic(error))

    def buttons(self):
        idle=self.task is None
        self.design.setEnabled(idle and self.base is not None)
        self.start.setEnabled(idle and self.base is not None and not (self.root/'PORTABLE.json').exists())
        self.freeze.setEnabled(self.start.isEnabled())
        self.history.setEnabled(idle)
        controls=bool(self.job) and not self.local_only and not (self.root/'PORTABLE.json').exists()
        budget=read(self.job/'budget.json') if controls and (self.job/'budget.json').is_file() else {}
        self.pause.setEnabled(controls and not idle and budget.get('intent')=='RUN')
        resumable=not self.snapshot or self.snapshot['status'] in ('PAUSED','PAUSED_LIMIT','PAUSED_DISK','PARTIAL','WAIT_INPUTS')
        self.stop.setEnabled(controls and budget.get('intent')!='CANCEL' and resumable)
        self.resume.setEnabled(idle and controls and budget.get('intent')!='CANCEL' and resumable)
        self.extend.setEnabled(self.resume.isEnabled())
        self.export_button.setEnabled(idle and self.snapshot is not None)
        self.open_cell.setEnabled(idle and self.matrix.currentRow()>=0 and self.snapshot is not None)
        self.local_check.setEnabled(idle and self.local_only and self.history.currentData() is not None)
        ref=self.history.currentData()
        writable=idle and ref and ref['current'] and not (self.root/'PORTABLE.json').exists()
        self.missing_predictions.setEnabled(bool(writable) and
                                           (not self.only_selected.isChecked() or self.matrix.currentRow()>=0))
        self.receive_predictions.setEnabled(bool(writable))
        self.only_selected.setEnabled(idle)
        self.m10c_pause.setVisible(not idle and self.m10c_active)

    def set_snapshot(self,value):
        self.snapshot=value
        self.arm.blockSignals(True)
        self.arm.clear()
        self.arm.addItem(ui('Все версии'),None)
        if not value:
            self.stats.setText(ui('Выберите сохранённый прогноз. Для недостающей ячейки нужен отдельный этап.')
                               if self.local_only else ui('Запуск закреплён. Для расчёта нажмите «Продолжить».'))
            self.arm.blockSignals(False)
            self.apply_filters()
            fill(self.lineage,[])
            return
        p=value['plan']
        names={key:ui('{0} · {1}', (m['kind']), (key[:9])) for key,m in p['models'].items()}
        for key,label in names.items():
            self.arm.addItem(label,key)
        self.arm.blockSignals(False)
        ready=sum(r['state']=='MEASURED' for r in value['rows'])
        self.stats.setText(ui('{0} · {1} · {2}/{3} ячеек · {4} · {5}', (p['selection']['title']), (caption(value['status'])), (ready), (len(value['rows'])), (p['selection']['environment']), (value['id'][:12])))
        self.status.setText((ui('Локальная оценка · ') if value['status']=='LOCAL_RECHECK' else
                             ui('Сохранена редакция '))+value['id'][:12])
        self.names=names
        self.model_rows=list(p['models'].values())
        fill(self.lineage,[(NAMES[m['target']],names[m['id']],(m['weights'] or {}).get('sha256'),m['parent'],
            join_text(', ', (m['biological_units'])),len(m['history']['TRAIN']),(m['training'] or {}).get('updates'),m.get('reason'))
            for m in self.model_rows])
        self.apply_filters()
        self.tabs.setCurrentIndex(1)

    def _matches(self,row):
        return all(w.currentData() in (None,row[k]) for w,k in
                   [(self.channel,'target'),(self.mode,'mode'),(self.level,'level')])

    def apply_filters(self,*_):
        rows=(self.snapshot or {}).get('rows',[])
        model=self.arm.currentData()
        self.visible_rows=sorted((r for r in rows if self._matches(r) and model in (None,r['model_id'])),
            key=lambda r:(TARGETS.index(r['target']),r['biological_unit_id'],r['scene_id'] or '',
                          r['check_revision'] or '',r['model_kind']!='BASE',r['model_id'],r['mode'],r['level']))
        self.page.blockSignals(True)
        self.page.setMaximum(max(1,(len(self.visible_rows)+199)//200))
        self.page.setValue(1)
        self.page.blockSignals(False)
        self.draw_matrix()
        stats=(self.snapshot or {}).get('statistics',{})
        effects=[]
        absolute=[]
        for c in stats.get('comparisons',[]):
            if self._matches(c) and model in (None,c['before'],c['after']):
                for animal in [*c['animals'],dict(biological_unit_id=ui('Все n'),relation=ui('Равный вес'),metrics=c['aggregate'])]:
                    effects.extend((animal['biological_unit_id'],animal['relation'],NAMES[c['target']],
                        self.names[c['before']]+' → '+self.names[c['after']],c['mode']+' / '+c['level'],metric,
                        pp(d['value']),pp(d['available']),f'{d["numeric_pairs"]} / {d["expected_pairs"]}',caption(d['reason']))
                        for metric,d in animal['metrics'].items())
        for a in stats.get('absolute',[]):
            if self._matches(a) and model in (None,a['model_id']):
                d=a['density'] or {}
                s=a['metrics']
                absolute.append((a['biological_unit_id'],NAMES[a['target']],self.names[a['model_id']],
                    (a['check_revision'] or '')[:8],a['mode']+' / '+a['level'],s['AP50']['value'],s['AP75']['value'],
                    f'{s["AP50"]["numeric"]}/{s["AP50"]["expected"]}',d.get('N_GT'),d.get('N_pred'),d.get('V_um3'),
                    d.get('bias_mm3'),d.get('absolute_error_mm3'),f'{a["count_numeric"]}/{a["count_expected"]}'))
        fill(self.effects,effects)
        fill(self.absolute,absolute)

    def draw_matrix(self,*_):
        start=(self.page.value()-1)*200
        self.displayed=self.visible_rows[start:start+200]
        rows=[]
        for row in self.displayed:
            r=R.flat(row)
            rows.append((r['biological_unit_id'],r['scene_id'],NAMES[r['target']],self.names[r['model_id']],
                (r['check_revision'] or '')[:8],r['mode'],r['level'],r['AP50'],r['AP75'],
                (r['conditions'] or {}).get('method'),caption(r['reason'] or r['check_look'])))
        self.matrix.clearSelection()
        self.matrix.setCurrentCell(-1,-1)
        fill(self.matrix,rows)
        for i,width in enumerate((112,89,104,163,86,54,63,66,66,108)):
            self.matrix.setColumnWidth(i,width)

    def cell(self,*_):
        i=self.matrix.currentRow()
        if not self.snapshot or not 0<=i<len(self.displayed):
            return
        row=self.displayed[i]
        plan=self.snapshot['plan']
        slot,model=plan['slots'][row['slot_id']],plan['models'][row['model_id']]
        def reveal(images):
            win=StackDialog(row,slot,model,images,self)
            self.views.append(win)
            win.finished.connect(lambda _:self.views.remove(win))
            win.show()
        def operation(*_):
            try:
                return source_images(self.root,row,slot,local_only=self.local_only)
            except (OSError,*T.FAILURES) as error:
                return error
        def accepted(images):
            if isinstance(images,Exception):
                reveal(None)
                self.status.setText(ui('Изображения недоступны · ')+str(images))
            else:
                reveal(images)
        self._work(operation,accepted)

    def model_details(self,*_):
        i=self.lineage.currentRow()
        if not self.snapshot or not 0<=i<len(self.model_rows):
            return
        dialog=QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle(ui('Обучение, доза и происхождение весов'))
        layout=QVBoxLayout(dialog)
        proof=QPlainTextEdit(json.dumps(self.model_rows[i],ensure_ascii=False,indent=2))
        proof.setReadOnly(True)
        layout.addWidget(proof)
        button(layout,ui('Закрыть'),dialog.close)
        fit_available(dialog,850,610)
        dialog.show()

    def export_publication(self):
        path=QFileDialog.getExistingDirectory(self,ui('Папка для опубликованного отчёта'))
        if path:
            value=self.snapshot
            self._work(lambda *_:R.export(value,path),lambda output:self.status.setText(ui('Отчёт сохранён · ')+str(output)))

    def import_publication(self):
        path=QFileDialog.getExistingDirectory(self,ui('Каталог опубликованного CHECK-отчёта'))
        if path:
            def accepted(value):
                self.job=None
                self.set_snapshot(value)
            self._work(lambda *_:R.read_export(path),accepted)

    def open_archive_audit(self):
        from .experiment_check_archive_ui import ArchiveAuditDialog
        window=next((view for view in self.views if isinstance(view,ArchiveAuditDialog)),None)
        if window is None:
            window=ArchiveAuditDialog(self)
            self.views.append(window)
            window.finished.connect(lambda _: self.views.remove(window))
        window.show()
        window.raise_()

    def closeEvent(self,event):
        if self.task:
            self.status.setText(ui('Дождитесь текущей операции. При необходимости поставьте расчёт на паузу.'))
            event.ignore()
        else:
            super().closeEvent(event)
