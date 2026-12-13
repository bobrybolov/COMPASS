"""The existing training run's multi-project evaluation and admission window."""
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QSignalBlocker, QPoint
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QScrollArea
from .qt_text import (QDialog, QWidget, QLabel, QPushButton, QComboBox, QCheckBox, QLineEdit,
                      QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem, QTabWidget,
                      QFormLayout, QFileDialog, QMessageBox, QSpinBox)
from .ui_text import ui, diagnostic
from .learning_gui_support import language_bar,label as route_label,reason
from .adaptive_ui import Task
from .core import TARGETS
from .remote_contracts import read_json, require, digest
from . import learning_evaluation as V, learning_evaluation_report as R, learning_evaluation_admission as Admission

NAMES={'488_soma':'AF488 · TH','647_soma':'AF647 · NeuN','DAPI_nucleus':'DAPI'}
SCOPES={'CONTRIBUTING':ui('Участвовавшие в обучении и происхождении'),
        'PREVIOUS':ui('Предыдущие биологические n'),'NEW':ui('Новые биологические n'),
        'ALL_ACTIVE':ui('Все активные животные'),'EXPLICIT':ui('Выбранные проекты')}
ASSEMBLIES={'COMMON_Z':ui('Общая замороженная Z-сборка'),'OWN_Z':ui('Прежний Z · описательное сравнение'),
            'XY_ONLY':ui('Только XY · без объёмного допуска'),'NATIVE_3D':ui('Ортогональная объёмная оценка')}
RELATIONS={'ALL':ui('Все n'),'PREVIOUS':ui('Предыдущие n'),'NEW':ui('Новые n'),'OTHER':ui('Другие n')}
METRICS={'AP50':'ΔAP50','AP75':'ΔAP75','count_error':ui('Δ ошибки числа ID'),
         'absolute_count_error':ui('Δ абсолютной ошибки числа ID'),'split_candidates':ui('Δ разделений'),
         'merge_candidates':ui('Δ слияний'),'mask_volume_error_um3':ui('Δ ошибки объёма, мкм³'),
         'dice':'Δ Dice','P10_BIAS':ui('Δ смещения P10, объектов/мм³'),'P10_MAE':ui('Δ MAE счёта P10')}


def _verified_masks(run,rows):
    """Recheck the displayed unit, not just the current file at its old path."""
    from .core import file_hash
    from .learning_viewer import load_rows
    from .remote_contracts import relative
    def verify():
        for row in rows:
            path=R._inside(run,run/relative(row['unit_file']))
            require(file_hash(path)==row['unit_sha256'],
                    'LEARNING_EVALUATION_CHANGED','Изменилась единица CHECK.')
    verify()
    result=load_rows(run,rows)
    verify()
    return result


def _num(x):
    if isinstance(x,float) and x==0:return '0'
    return '—' if x is None else format(x,'.6g') if isinstance(x,float) else x if isinstance(x,str) else str(x)


STATUS={'MEASURED':ui('Измерено'),'HELD':ui('Не готово'),'READY':ui('Готово'),
        'WAIT_RESULT':ui('Ожидается результат'),'WAIT_GT':ui('Нужна готовая GT'),'WAIT_MODEL':ui('Нужна модель'),
        'HISTORICAL':ui('Ранее просмотренный CHECK'),'MODEL_ASSISTED':ui('Разметка с моделью'),
        'NO_RECORDED_LOOK':ui('Нет записи о просмотре'),'WAIT_CHECK_ROSTER':ui('Не закреплён состав CHECK'),
        'ELIGIBLE':ui('Допустимая область'),'ANCESTRY_UNKNOWN':ui('Неизвестное происхождение'),
        'TRAIN_OVERLAP':ui('Пересечение TRAIN'),'REPEAT_CHECK_REGION':ui('Повторная область CHECK'),
        'WAIT_COMMON_P10':ui('Нужен общий P10'),'WAIT_ADMISSION':ui('Ожидает допуска'),
        'ADMITTED':ui('Инженерный допуск'),'WAIT_PROSPECTIVE_CHANNEL_CHECK':ui('Нужен перспективный поканальный CHECK'),
        'WAIT_COMPLETE_P10_CHECK':ui('Нужен полный P10 CHECK'),'WAIT_COMMON_Z':ui('Нужен общий Z'),
        'CHECK_CLOSURE_INVALID':ui('Неполный или повреждённый результат CHECK'),
        'CHECK_TRAINING_FORBIDDEN':ui('CHECK исключён из обучения'),'COMPLETE':ui('Завершён'),'PARTIAL':ui('Частичный результат'),
        'XY_IDS_NOT_VOLUME':ui('XY · не объёмная метрика'),'WAIT_CHECK_RESULT':ui('Ожидается результат'),
        'WAIT_RETURN':ui('Ещё не получено'),'WAIT_ASSEMBLY_RESULT':ui('Ожидается 3D-сборка'),
        'WAIT_XY_CHECK':ui('Ожидается XY CHECK'),'WAIT_INPUT':ui('Нужны входы'),
        'RUNNING':ui('Выполняется'),'WAIT_RECEIVE':ui('Получение результатов'),
        'CHECK':ui('Оценка CHECK'),'CHECK_3D':ui('Объёмная оценка CHECK'),
        'CHECK_ENDPOINTS':ui('Конечные измерения CHECK')}


def _status(code):
    if isinstance(code,str) and code in STATUS:return STATUS[code]
    # Stored reasons can be actual historical sentences, not state codes.
    # Retain their exact translation recipe instead of nesting them as an ID.
    return reason(code) or route_label(code)


def _arm_label(a):
    dose=a.get('dose') or {};sha=(a.get('weights') or {}).get('sha256','')
    return _caption(a)+' · '+sha[:12]+(' · '+str(dose.get('epochs'))+' ep / '+str(dose.get('updates'))+' upd' if dose.get('epochs') is not None else '')


def _table(headers):
    tab=QTableWidget(0,len(headers));tab.setHorizontalHeaderLabels(headers)
    tab.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    tab.horizontalHeader().setStretchLastSection(True)
    tab.setSelectionBehavior(QTableWidget.SelectRows);tab.setEditTriggers(QTableWidget.NoEditTriggers)
    tab.verticalHeader().setVisible(False);return tab


def _fill(table,rows):
    table.setUpdatesEnabled(False);table.setRowCount(len(rows))
    for i,row in enumerate(rows):
        for j,x in enumerate(row):
            item=QTableWidgetItem(_num(x));item.setToolTip(_num(x));table.setItem(i,j,item)
    table.setUpdatesEnabled(True)


def _button(text,action,layout,name):
    b=QPushButton(text);b.setAutoDefault(False);b.setObjectName(name);b.clicked.connect(action);layout.addWidget(b);return b


def _checked(items):
    return [items.item(i).data(Qt.UserRole) for i in range(items.count()) if items.item(i).checkState()==Qt.Checked]


def _caption(arm):
    if arm['variant'] in ('BASE','PARENT','CHILD'):return arm['variant']
    return 'MODEL · '+str(arm.get('model_id') or arm['variant'].removeprefix('MODEL:'))[:12]


class Effects(QWidget):
    """Compact signed chart; available-only bars are visually distinct."""
    def __init__(self,parent=None):
        super().__init__(parent);self.rows=[];self.setMinimumHeight(148)
    def set_values(self,rows):
        self.rows=rows;self.setMinimumHeight(max(148,16*len(rows)+8));self.update()
    def paintEvent(self,_):
        p=QPainter(self);p.fillRect(self.rect(),QColor('#f5f8fa'))
        fm=p.fontMetrics()
        left=min(max(105,max((fm.horizontalAdvance(n)+20 for n,_,_ in self.rows),default=0)),max(105,self.width()//3))
        width=max(20,self.width()-left-110);axis=left+width/2
        limit=max((abs(v) for _,v,_ in self.rows if v is not None),default=1.) or 1.
        p.setPen(QPen(QColor('#81949c'),1));p.drawLine(int(axis),5,int(axis),self.height()-5)
        height=max(16,min(30,(self.height()-8)//max(1,len(self.rows))))
        for i,(n,value,full) in enumerate(self.rows[:max(1,(self.height()-3)//height)]):
            y=4+i*height;p.setPen(QColor('#263843'));p.drawText(8,y+height-5,fm.elidedText(n,Qt.ElideMiddle,left-18))
            if value is None:p.drawText(left+3,y+height-5,'—');continue
            span=value/limit*width/2
            color=QColor('#14827c' if full else '#ac7d23')
            if value==0:
                # A measured tie must be visible, especially on perfect SYN controls.
                p.save();p.setPen(Qt.NoPen);p.setBrush(color)
                p.drawEllipse(QPoint(int(axis),y+height//2),5,5);p.restore()
            else:
                p.fillRect(int(min(axis,axis+span)),y+4,max(1,int(abs(span))),max(5,height-9),color)
            p.drawText(int(left+width+3),y+height-5,_num(value))


class Dialog(QDialog):
    started=Signal()
    PAGE=80
    def __init__(self,run,experiment,parent=None,*,snapshot=None,prepared=None,preferred_extras=None):
        super().__init__(parent);self.run=Path(run);self.experiment=Path(experiment) if experiment else None
        from .learning_run import plan
        from .learning_workflow import read_check,check_authority
        self.plan,self.old=prepared if prepared is not None else (plan(self.run),read_check(self.run));self.snapshot=snapshot
        self.preferred_extras=preferred_extras
        self.task=None;self.shown=None;self.report=None;self.admission=None;self.views=[]
        self.serial=0;self.head_stamp=None;self.page=0;self.setup_page=0;self.setup_lines=[]
        self.setWindowTitle(ui('Многопроектный CHECK · сравнение и допуск'));self.resize(1440,900)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        intro=QLabel(ui('Закрепите модели и CHECK до расчёта. AP и конечные измерения сравниваются только на одних полях и общей опоре. CHECK не выбирает модель или параметры.'))
        intro.setWordWrap(True);layout.addWidget(intro);self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        setup=QWidget();sl=QVBoxLayout(setup);form=QFormLayout();sl.addLayout(form)
        self.scope=QComboBox()
        for k,label in SCOPES.items():self.scope.addItem(label,k)
        # L02 uses different scope names. Preserve its exact frozen project
        # roster rather than silently interpreting it as a new dynamic scope.
        self.scope.setCurrentIndex(self.scope.findData((self.old.get('evaluation') or {}).get('scope','EXPLICIT')))
        form.addRow(ui('Область CHECK'),self.scope)
        self.projects=QListWidget();self.projects.setMaximumHeight(125)
        self.targets={};bar=QHBoxLayout()
        for t in self.plan['targets']:
            box=QCheckBox(NAMES[t]);box.setChecked(t in self.old['targets']);self.targets[t]=box;bar.addWidget(box)
        form.addRow(ui('Каналы'),bar)
        self.extras=QListWidget();self.extras.setMaximumHeight(125)
        if snapshot:
            active=set(V.active_projects(snapshot,self.plan['data_environment']))
            for pid,p in sorted(snapshot['projects'].items(),key=lambda x:x[1]['biological_unit_id']):
                if pid not in active and pid not in self.old['expected_projects']:continue
                item=QListWidgetItem(p['biological_unit_id']+' · '+p['title']);item.setData(Qt.UserRole,pid)
                item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Checked if pid in self.old['expected_projects'] else Qt.Unchecked)
                self.projects.addItem(item)
            extra=preferred_extras if preferred_extras is not None else (self.old.get('evaluation') or {}).get('extras',{})
            for mid,m in sorted(snapshot['models'].items()):
                if (m['target'] not in self.targets or (m['route'],m['data_environment'],m['model_engine'])!=
                    (self.plan['route'],self.plan['data_environment'],self.plan['model_engine'])):continue
                caption=NAMES[m['target']]+' · '+m['weights']['sha256'][:12]+' · n '+', '.join(m['trained_biological_units'])+' · '+mid[:12]
                item=QListWidgetItem(caption);item.setData(Qt.UserRole,(m['target'],mid))
                item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Checked if mid in extra.get(m['target'],[]) else Qt.Unchecked)
                self.extras.addItem(item)
        self.projects.setFixedHeight(min(106,max(48,20*self.projects.count()+10)))
        self.extras.setFixedHeight(min(125,max(48,20*self.extras.count()+10)))
        form.addRow(ui('Проекты'),self.projects)
        form.addRow(ui('Дополнительные модели · BASE/PARENT/CHILD включены'),self.extras)
        self.assembly_mode=QComboBox();self.default_authority=check_authority(self.run,self.plan)
        for k,label in ASSEMBLIES.items():
            if (k=='NATIVE_3D')==(self.plan['route']=='ORTHOGONAL'):self.assembly_mode.addItem(label,k)
        default=(self.old.get('evaluation') or {}).get('assembly_mode') or ('NATIVE_3D' if self.plan['route']=='ORTHOGONAL'
                 else 'COMMON_Z' if (self.default_authority or {}).get('schema')=='compass.experiment-assembly/2'
                 else 'OWN_Z' if self.default_authority else 'XY_ONLY')
        self.assembly_mode.setCurrentIndex(self.assembly_mode.findData(default));form.addRow(ui('Режим сборки CHECK'),self.assembly_mode)
        self.zpath=QLineEdit();self.zpath.setReadOnly(True);zh=QHBoxLayout();zh.addWidget(self.zpath,1)
        if self.default_authority:
            pin=self.default_authority.get('selection_sha256') or ''
            methods=' / '.join(f'{NAMES[t].split(" · ")[0]}: {p["method"]}' for t,p in self.default_authority['profiles'].items())
            self.zpath.setPlaceholderText(ui('Закреплённый комплект запуска · {0} · {1}',pin[:12],methods))
        self.z_pick=_button(ui('Выбрать комплект Z…'),self.choose_z,zh,'evalZPath')
        form.addRow(ui('Замороженная калибровка'),zh)
        self.transfer=QCheckBox(ui('Явный перенос совместимого Z на новые n'));form.addRow(self.transfer)
        self.where=QComboBox();self.where.addItem(ui('Локальная Ubuntu'),'LOCAL');self.where.addItem(ui('Сервер · сохранённый профиль'),'REMOTE')
        self.remote=QLineEdit();self.remote.setReadOnly(True);rh=QHBoxLayout();rh.addWidget(self.remote,1)
        self.remote_pick=_button(ui('Подключение…'),self.pick_remote,rh,'evalRemote')
        form.addRow(ui('Вычисление'),self.where);form.addRow(ui('Сервер'),rh)
        self.budget=QSpinBox();self.budget.setRange(1,10080);self.budget.setValue(1440);self.budget.setSuffix(' min')
        saved_budget=self.run/'check-budget.json'
        if saved_budget.is_file():
            saved=read_json(saved_budget)
            if saved.get('generation_id')==digest(self.old):
                self.budget.setValue(max(1,min(10080,round((saved['deadline']-saved['started_at'])/60))))
        form.addRow(ui('Лимит поколения CHECK'),self.budget)
        self.note=QLabel(ui('До независимого CHECK сначала закрепите применимый протокол допуска и пределы на TRAIN. Уже просмотренные поля остаются описательными.'))
        self.note.setWordWrap(True);sl.addWidget(self.note)
        row=QHBoxLayout();sl.addLayout(row)
        self.qual_model=QComboBox()
        form.addRow(ui('Модель для поканального протокола'),self.qual_model)
        self.preview_button=_button(ui('Проверить состав и веса'),self.preview,row,'evalPreview')
        self.prepare_qualification=_button(ui('Подготовить поканальный допуск…'),self.prepare_channel,row,'evalPrepareAdmission')
        self.start_button=_button(ui('Закрепить и запустить CHECK'),self.start,row,'evalStart')
        self.roster=_table((ui('Проект / n'),ui('Поле'),ui('Канал'),ui('Вариант и доза'),ui('Состояние / причина')))
        for index,width in enumerate((120,125,140,340)):self.roster.setColumnWidth(index,width)
        sl.addWidget(self.roster,1)
        pages=QHBoxLayout();sl.addLayout(pages)
        _button(ui('Предыдущие 80'),lambda:self.setup_move(-1),pages,'evalSetupPrev')
        self.setup_label=QLabel();pages.addWidget(self.setup_label)
        _button(ui('Следующие 80'),lambda:self.setup_move(1),pages,'evalSetupNext')
        self.tabs.addTab(setup,ui('Состав и модели'))
        result=QWidget();rl=QVBoxLayout(result);filters=QHBoxLayout();rl.addLayout(filters)
        self.target_filter=QComboBox();self.level_filter=QComboBox();self.before=QComboBox();self.after=QComboBox()
        self.relation=QComboBox();self.metric_filter=QComboBox()
        for k,title in RELATIONS.items():self.relation.addItem(title,k)
        for k,title in METRICS.items():self.metric_filter.addItem(title,k)
        for box in (self.target_filter,self.level_filter,self.before,self.after,self.relation,self.metric_filter):
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(9);filters.addWidget(box,1)
        self.macro=QLabel();self.macro.setWordWrap(True);rl.addWidget(self.macro)
        self.chart=Effects()
        self.chart_scroll=QScrollArea();self.chart_scroll.setWidgetResizable(True)
        self.chart_scroll.setWidget(self.chart);self.chart_scroll.setFixedHeight(154)
        rl.addWidget(self.chart_scroll)
        rl.addWidget(QLabel(ui('Бирюзовый — полный состав; охра — только доступные пары.')))
        self.fields=_table((ui('n'),ui('Поле'),ui('Вариант'),ui('Состояние'),'AP50','AP75',ui('Δ числа ID'),
                            ui('Разделения / слияния'),ui('P10 GT / прогноз / V'),ui('Оценка истории'),
                            ui('Веса · SHA-256'),ui('Профиль · SHA-256')))
        self.fields.setObjectName('evalFieldTable');rl.addWidget(self.fields,1)
        for index,width in enumerate((65,120,160,175,70,70,100,140,215,195,180)):self.fields.setColumnWidth(index,width)
        pr=QHBoxLayout();rl.addLayout(pr)
        self.prev_page=_button(ui('Предыдущие 80'),lambda:self.page_move(-1),pr,'evalPrev')
        self.page_label=QLabel();pr.addWidget(self.page_label)
        self.next_page=_button(ui('Следующие 80'),lambda:self.page_move(1),pr,'evalNext')
        self.open_button=_button(ui('Открыть XY / XZ / YZ'),self.open_masks,pr,'evalMasks')
        self.refresh_report=_button(ui('Обновить отчёт'),self.load_report,pr,'evalReport')
        self.reconcile_button=_button(ui('Сверить принятые результаты'),self.reconcile,pr,'evalReconcile')
        self.tabs.addTab(result,ui('CHECK · парные измерения'))
        review=QWidget();al=QVBoxLayout(review);af=QFormLayout();al.addLayout(af)
        self.choices={}
        for t in self.plan['targets']:
            box=QComboBox();self.choices[t]=box;box.addItem(ui('Не выбрано'),None);af.addRow(NAMES[t],box)
        self.admit_projects=QListWidget();self.admit_projects.setMaximumHeight(115)
        af.addRow(ui('Область допуска из оценённых проектов'),self.admit_projects)
        self.admission_table=_table((ui('Канал'),ui('Проект / n'),ui('Допуск'),ui('Причина / квитанция')))
        for index,width in enumerate((145,140,210)):self.admission_table.setColumnWidth(index,width)
        al.addWidget(self.admission_table,1)
        self.admission_note=QLabel(ui('Выберите модель каждого нужного канала. Результат сравнения не присваивает допуск автоматически.'))
        self.admission_note.setWordWrap(True);al.addWidget(self.admission_note)
        ar=QHBoxLayout();al.addLayout(ar)
        self.check_admission=_button(ui('Сверить действующий допуск'),self.verify_admission,ar,'evalCheckAdmission')
        self.publish_button=_button(ui('Закрепить допущенный комплект'),self.publish_admission,ar,'evalPublishAdmission')
        self.apply_button=_button(ui('Применить допущенный комплект…'),self.open_application,ar,'evalApply')
        self.tabs.addTab(review,ui('Допуск и применение'))
        bottom=QHBoxLayout();layout.addLayout(bottom);self.status=QLabel();self.status.setWordWrap(True);bottom.addWidget(self.status,1)
        _button(ui('Закрыть'),self.reject,bottom,'evalClose')
        self.common_id=None
        self.filtered=[];self.visible_rows=[];self._pair=None
        self.fields.currentCellChanged.connect(self.update_navigation)
        for box in self.targets.values():box.toggled.connect(self.changed)
        for box in (self.scope,self.assembly_mode,self.where):box.currentIndexChanged.connect(self.changed)
        self.projects.itemChanged.connect(self.changed);self.extras.itemChanged.connect(self.changed)
        self.transfer.toggled.connect(self.changed);self.zpath.textChanged.connect(self.changed);self.remote.textChanged.connect(self.changed)
        self.target_filter.currentIndexChanged.connect(self.filters_changed);self.level_filter.currentIndexChanged.connect(self.draw)
        for box in (self.before,self.after,self.relation,self.metric_filter):
            box.currentIndexChanged.connect(self._pair_changed)
        for box in self.choices.values():box.currentIndexChanged.connect(self.clear_admission)
        self.admit_projects.itemChanged.connect(self.clear_admission)
        self.qual_model.currentIndexChanged.connect(self.controls)
        self.changed()
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(450)
        self.load_report()

    def update_navigation(self,*_):
        self.prev_page.setEnabled(self.page>0)
        self.next_page.setEnabled((self.page+1)*self.PAGE<len(self.filtered))
        i=self.fields.currentRow()
        self.open_button.setEnabled(self.task is None and 0<=i<len(self.visible_rows)
                                    and bool(self.visible_rows[i]['unit_file']))

    def work(self,fn,done,status,*,on_error=None):
        if self.task:return
        self.status.setText(status);task=Task(fn,self);self.task=task;self.controls()
        def failed(error):
            if on_error:on_error()
            self.status.setText(diagnostic(error))
        task.done.connect(done);task.failed.connect(failed)
        def finish():
            self.task=None;task.deleteLater();self.controls()
        task.finished.connect(finish);task.start()

    def controls(self):
        self.update_navigation()
        busy=bool(self.task);live=self.snapshot is not None
        for w in (self.scope,self.assembly_mode,self.where,self.budget,self.extras,self.transfer,self.qual_model,
                  self.admit_projects,*self.targets.values(),*self.choices.values()):
            w.setEnabled(live and not busy)
        self.projects.setEnabled(live and not busy and self.scope.currentData()=='EXPLICIT')
        remote=live and not busy and self.where.currentData()=='REMOTE'
        self.remote.setEnabled(remote);self.remote_pick.setEnabled(remote)
        self.z_pick.setEnabled(live and not busy and self.assembly_mode.currentData() in ('COMMON_Z','OWN_Z'))
        self.preview_button.setEnabled(live and not busy);self.start_button.setEnabled(live and not busy and self.shown is not None)
        self.prepare_qualification.setEnabled(live and not busy and self.shown is not None and bool(self.qual_model.currentData()))
        self.refresh_report.setEnabled(not busy);self.reconcile_button.setEnabled(live and not busy and bool(self.report))
        self.check_admission.setEnabled(live and bool(self.report) and not busy and bool(self.chosen()) and bool(_checked(self.admit_projects)))
        self.publish_button.setEnabled(live and not busy and bool(self.admission and self.admission['state']=='ADMITTED'))
        self.apply_button.setEnabled(live and not busy and bool(self.common_id))

    def changed(self,*_):
        self.serial+=1;self.shown=None;self.projects.setEnabled(self.scope.currentData()=='EXPLICIT')
        self.setup_lines=[];self.setup_page=0;self.setup_move(0)
        with QSignalBlocker(self.qual_model):self.qual_model.clear()
        self.controls()

    def choose_z(self):
        path=QFileDialog.getOpenFileName(self,ui('Замороженная калибровка'),str((self.experiment or self.run)/'common-z'), 'JSON (*.json)')[0]
        if path:self.zpath.setText(path)

    def pick_remote(self):
        path=QFileDialog.getOpenFileName(self,ui('Сохранённое подключение'),filter='JSON (*.json)')[0]
        if path:self.remote.setText(path)

    def preview(self):
        serial=self.serial
        targets=[t for t,b in self.targets.items() if b.isChecked()]
        extras={t:[] for t in targets}
        for t,m in _checked(self.extras):
            if t in extras:extras[t].append(m)
        kwargs=dict(targets=targets,extras=extras,scope=self.scope.currentData(),project_ids=_checked(self.projects),
                    assembly_mode=self.assembly_mode.currentData(),
                    assembly=(self.zpath.text().strip() or self.default_authority) if self.assembly_mode.currentData() in ('COMMON_Z','OWN_Z') else None,
                    allow_transfer=self.transfer.isChecked())
        self.work(lambda:V.preview(self.run,self.experiment,**kwargs),
                  lambda value:self.preview_done(value) if serial==self.serial else None,ui('Сверяю объявленные CHECK, веса и историю…'))

    def preview_done(self,value):
        self.shown=value;ev=value['evaluation']
        if ev['scope']!='EXPLICIT':
            with QSignalBlocker(self.projects):
                for index in range(self.projects.count()):
                    item=self.projects.item(index)
                    item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in ev['projects'] else Qt.Unchecked)
        lines=[]
        for slot in value['roster']:
            for a in ev['arms'][slot['target']]:
                key=dict(slot,variant=a['variant']);issue=V.issue({'evaluation':ev},key)
                lines.append((slot['biological_unit_id'],slot['scene_id'],NAMES[slot['target']],_arm_label(a),
                              _status(issue['state'] if issue else V.claim({'evaluation':ev},key).get('check_look','READY'))))
        for row in ev['unknown_rosters']:lines.append((row['biological_unit_id'],'—','—','—',_status(row['state'])))
        self.setup_lines=lines;self.setup_page=0;self.setup_move(0)
        with QSignalBlocker(self.qual_model):
            self.qual_model.clear();self.qual_model.addItem(ui('Не выбрано'),None)
            for t,arms in ev['arms'].items():
                for a in arms:
                    if a['state']=='READY' and a['model_id']:
                        self.qual_model.addItem(NAMES[t]+' · '+_arm_label(a),(t,a['model_id']))
        self.controls()
        self.note.setText(ui('Проектов: {0} · позиций CHECK: {1} · логических вариантов: {2} · неизвестный состав: {3}',len(ev['projects']),
                    len(value['roster']),ev['logical_units'],len(ev['unknown_rosters']))+'\n'+
            ui('Не более {0} уникальных inference · резерв диска {1:.2f} ГиБ · ETA неизвестна',
                ev['resources']['unique_inference_upper'],ev['resources']['conservative_bytes']/1024**3)+' · '+ui('Допуск не устанавливается сравнением AP.'))
        self.status.setText(ui('Предпросмотр готов.'))

    def setup_move(self,step):
        self.setup_page=max(0,min(self.setup_page+step,(len(self.setup_lines)-1)//self.PAGE))
        start=self.setup_page*self.PAGE;_fill(self.roster,self.setup_lines[start:start+self.PAGE])
        self.setup_label.setText(str(min(start+1,len(self.setup_lines)))+'–'+str(min(start+self.PAGE,len(self.setup_lines)))+' / '+str(len(self.setup_lines)))

    def prepare_channel(self):
        if not self.shown:return
        # User chooses explicitly in the existing scientific validation GUI.
        shown=self.shown;ev=shown['evaluation']
        if ev['assembly_mode'] in ('XY_ONLY','OWN_Z'):
            self.status.setText(ui('Для общего допуска сначала выберите общий Z или ортогональную оценку.'));return
        from .learning_channel_catalog import publish,index
        from .learning_application_models import resolve
        from .learning_evaluation_admission import _release_match
        from . import experiment_manager as E
        picked=self.qual_model.currentData()
        if not picked:return
        target,mid=picked
        def create():
            latest=E.read(self.experiment);model=resolve(self.experiment,mid)
            matches=[r for r in index(latest)['releases'].values()
                     if _release_match(r,model,shown['assembly'],ev['projects'],target)]
            require(len(matches)<=1,'WAIT_ADMISSION','Выберите один конкретный выпуск оператора.')
            rid=matches[0]['id'] if matches else publish(self.experiment,mid,title='CHECK · '+target+' · '+mid[:12],
                                assembly=shown['assembly'],expected_revision=latest['revision'])['id']
            return rid,E.read(self.experiment)
        def show(result):
            from .learning_channel_validation_ui import CheckDialog
            self.snapshot=result[1];dialog=CheckDialog(self.experiment,self);self.views.append(dialog)
            idx=TARGETS.index(target);dialog.tabs.setCurrentIndex(idx)
            page=dialog.tabs.widget(idx);page.release.setCurrentIndex(max(0,page.release.findData(result[0])))
            dialog.show();self.changed()
        self.work(create,show,ui('Подготавливаю технический выпуск, не читая CHECK…'))

    def start(self):
        shown=self.shown
        if not shown:return
        remote=self.remote.text().strip() if self.where.currentData()=='REMOTE' else None
        if self.where.currentData()=='REMOTE' and not remote:
            self.status.setText(ui('Выберите сохранённое подключение.'));return
        seconds=self.budget.value()*60
        def run():
            from .learning_jobs import launch_check
            plan=V.freeze(self.run,self.experiment,shown);launch_check(self.run,remote_configuration=remote,maximum_seconds=seconds);return plan
        def done(value):
            self.old=value;self.shown=None;self.started.emit();self.status.setText(ui('CHECK запущен. Обучение не повторяется.'))
        self.work(run,done,ui('Закрепляю оценку и запускаю исполнителя…'))

    def poll(self):
        if self.task:return
        status=self.run/'status.json'
        if status.is_file():
            try:
                v=read_json(status)
                if v.get('phase')=='CHECK' and v.get('state') in ('RUNNING','WAIT_RECEIVE'):
                    prog=read_json(self.run/'progress.json') if (self.run/'progress.json').is_file() else {}
                    self.status.setText(ui('{0} · {1} · {2}/{3}',_status(v['state']),_status(prog.get('stage','CHECK')),
                                           str(prog.get('completed','—')),str(prog.get('total','—'))))
            except (OSError,ValueError):pass
        if self._head_stamp()!=self.head_stamp:self.load_report()

    def _head_stamp(self):
        try:
            s=(self.run/'EVALUATION_HEAD.json').stat()
            return s.st_ino,s.st_size,s.st_ctime_ns,s.st_mtime_ns
        except OSError:
            return None

    def _withdraw_report(self):
        # A failed or replaced revision cannot leave an older green admission
        # or selectable masks under the new revision's status.
        self.report=None;self.page=0;self.visible_rows=[];self.filtered=[]
        self.fields.setRowCount(0);self.chart.set_values([]);self.macro.clear()
        self.page_label.clear();self.admit_projects.clear()
        for box in (self.target_filter,self.level_filter,self.before,self.after,*self.choices.values()):
            with QSignalBlocker(box):box.clear()
        self.clear_admission()

    def load_report(self):
        if self.task:return
        stamp=self._head_stamp()
        self.head_stamp=stamp
        if stamp is None:
            if self.report:
                self._withdraw_report()
                self.status.setText(_status('WAIT_CHECK_RESULT'))
            self.controls()
            return
        def accept(report):
            if report is None or self._head_stamp()!=stamp:
                self._withdraw_report()
                self.status.setText(_status('WAIT_CHECK_RESULT'))
                return
            self.report_done(report)
        self.work(lambda:R.read(self.run),accept,ui('Читаю проверенную редакцию отчёта…'),
                  on_error=self._withdraw_report)

    def reconcile(self):
        if self.snapshot is None:return
        def repair():
            from .learning_run import alive
            from .learning_check import collect
            from .learning_check3d_v2 import collect as volume
            from .learning_workflow import read_check
            import fcntl
            require(not alive(self.run),'LEARNING_ALREADY_RUNNING','Дождитесь сохранения работающего исполнителя.')
            with (self.run/'owner.lock').open('a+b') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                sel=read_check(self.run);V.validate(self.plan,sel,full=True)
                xy=collect(self.run)
                if self.plan['route']=='XY':volume(self.run,xy,sel.get('assembly'))
                value=R.publish(self.run,retry_missing_raw=True)
                from .learning_results import report
                report(self.run)
                return value
        self.work(repair,self.report_done,ui('Сверяю принятые маски и измерения без нового inference…'))

    def report_done(self,value):
        first=self.report is None;changed=first or self.report['selection_sha256']!=value['selection_sha256']
        selected=self.visible_rows[self.fields.currentRow()] if hasattr(self,'visible_rows') and 0<=self.fields.currentRow()<len(self.visible_rows) else None
        self.report=value;ev=value['evaluation']
        old=self.target_filter.currentData()
        with QSignalBlocker(self.target_filter):
            self.target_filter.clear()
            for t in ev['targets']:self.target_filter.addItem(NAMES[t],t)
            self.target_filter.setCurrentIndex(max(0,self.target_filter.findData(old)))
        for t,box in self.choices.items():
            chosen=box.currentData()
            with QSignalBlocker(box):
                box.clear();box.addItem(ui('Не выбрано'),None)
                for a in ev['arms'].get(t,[]):
                    if a['model_id'] and a['state']=='READY':box.addItem(_caption(a)+' · '+a['weights']['sha256'][:12],a['variant'])
                box.setCurrentIndex(max(0,box.findData(chosen)))
        old_projects=_checked(self.admit_projects)
        with QSignalBlocker(self.admit_projects):
            self.admit_projects.clear()
            for pid in ev['projects']:
                project=(self.snapshot or {}).get('projects',{}).get(pid,{})
                item=QListWidgetItem(project.get('biological_unit_id',pid[:12])+' · '+project.get('title',''))
                item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setData(Qt.UserRole,pid)
                item.setCheckState(Qt.Checked if changed or pid in old_projects else Qt.Unchecked);self.admit_projects.addItem(item)
            self.admit_projects.setFixedHeight(min(115,max(48,20*self.admit_projects.count()+10)))
        self.filters_changed(keep_page=not changed);self.clear_admission()
        if selected and not changed:
            for i,r in enumerate(self.visible_rows):
                if (r['seat'],r['variant'],r['level'])==(selected['seat'],selected['variant'],selected['level']):
                    self.fields.selectRow(i);break
        p10=value['endpoint_coverage']['P10']
        self.status.setText(ui('Сохранено: {0} / {1} · {2}',value['completed'],_num(value['expected']),_status(value['state']))+
            ' · '+ui('P10: {0}/{1}',p10['ready'],p10['expected']))
        if first:self.tabs.setCurrentIndex(0 if self.preferred_extras is not None else 1)

    def filters_changed(self,*_,keep_page=False):
        if not self.report:return
        t=self.target_filter.currentData();ev=self.report['evaluation']
        old=(self.before.currentData(),self.after.currentData(),self.level_filter.currentData())
        from contextlib import ExitStack
        with ExitStack() as stack:
            for box in (self.before,self.after,self.level_filter):
                stack.enter_context(QSignalBlocker(box));box.clear()
            for level in dict.fromkeys(r['level'] for r in self.report['rows'] if r['target']==t):
                self.level_filter.addItem(level,level)
            for a in ev['arms'][t]:
                for box in (self.before,self.after):box.addItem(_arm_label(a),a['variant'])
            for box,v in zip((self.before,self.after,self.level_filter),old):
                box.setCurrentIndex(max(0,box.findData(v)))
            if self.after.currentData()==self.before.currentData():
                self.after.setCurrentIndex(0 if self.before.currentIndex() else max(1,self.after.findData('CHILD')))
        self.draw(keep_page=keep_page)

    def _pair_changed(self,*_):
        self.draw(keep_page=True,changed_box=self.sender())

    def draw(self,*_,keep_page=False,changed_box=None):
        if not self.report:return
        if not keep_page:self.page=0
        prior=getattr(self,'visible_rows',[]);idx=self.fields.currentRow()
        identity=lambda r:(r['seat'],r['variant'],r['level'])
        selected_key=identity(prior[idx]) if keep_page and 0<=idx<len(prior) else None
        t=self.target_filter.currentData();level=self.level_filter.currentData();a,b=self.before.currentData(),self.after.currentData()
        # Choosing the opposite arm reverses the comparison, never A vs A.
        if a==b and self.after.count()>1:
            previous=self._pair or (None,None)
            other=self.before if changed_box is self.after else self.after
            saved=previous[1 if other is self.before else 0]
            idx=other.findData(saved)
            with QSignalBlocker(other):
                other.setCurrentIndex(idx if idx>=0 and saved!=a else int(not other.currentIndex()))
            a,b=self.before.currentData(),self.after.currentData()
        self._pair=(a,b)
        with QSignalBlocker(self.metric_filter):
            for i in range(self.metric_filter.count()):
                applicable=level=='3D' or self.metric_filter.itemData(i) not in ('P10_BIAS','P10_MAE','mask_volume_error_um3','dice')
                self.metric_filter.model().item(i).setEnabled(applicable)
            if not self.metric_filter.model().item(self.metric_filter.currentIndex()).isEnabled():
                self.metric_filter.setCurrentIndex(self.metric_filter.findData('AP50'))
        group=self.relation.currentData();metric=self.metric_filter.currentData()
        selected=next((x for x in self.report['statistics']['pairs'] if (x['target'],x['level'],x['before'],x['after']) in
                       [(t,level,a,b),(t,level,b,a)]),None)
        sign=1 if selected and selected['before']==a else -1
        chart=[];full=available=None;expected=0
        if selected:
            summary=selected['macro'][group];animals=[x for x in selected['animals'] if group=='ALL' or x['relation']==group]
            if metric in ('P10_BIAS','P10_MAE'):
                key='delta_bias_mm3' if metric=='P10_BIAS' else 'delta_MAE_N'
                full=(summary['P10']['full'] or {}).get(key);available=(summary['P10']['available'] or {}).get(key)
                for x in animals:
                    v=(x['P10']['full'] or x['P10']['available'] or {}).get(key)
                    chart.append((x['n'],sign*v if v is not None else None,bool(x['P10']['full'])))
            else:
                full=summary['metrics'][metric]['full_mean'];available=summary['metrics'][metric]['available_mean']
                for x in animals:
                    z=x['metrics'][metric];v=z['full_mean'] if z['full_mean'] is not None else z['available_mean']
                    chart.append((x['n'],sign*v if v is not None else None,z['full_mean'] is not None))
            expected=len(animals)
        self.chart.set_values(chart)
        counted=sum(v is not None for _,v,_ in chart)
        self.macro.setText(ui('{0} − {1} · полный состав {2} · доступные пары {3} · биологических n с оценкой {4}/{5}',
            _caption({'variant':b or ''}),_caption({'variant':a or ''}),_num(sign*full if full is not None else None),
            _num(sign*available if available is not None else None),counted,expected) if counted else
            ui('Нет сопоставимых пар для этой метрики. Выбрано биологических n {0}.',expected))
        rows=[r for r in self.report['rows'] if r['target']==t and r['level']==level and r['variant'] in (a,b)
              and (group=='ALL' or r['relation']==group)]
        rows.sort(key=lambda r:(r['biological_unit_id'],r['scene_id'] or '',r['variant']!=a))
        if selected_key is not None:
            i=next((i for i,r in enumerate(rows) if identity(r)==selected_key),None)
            if i is not None:self.page=i//self.PAGE
        self.filtered=rows;self.page=max(0,min(self.page,(len(rows)-1)//self.PAGE));start=self.page*self.PAGE
        self.visible_rows=rows[start:start+self.PAGE]
        def line(r):
            m=r['metrics'];p=r['endpoints'].get('P10',{})
            d=(_num(p.get('N_GT'))+' / '+_num(p.get('N_pred'))+' / '+_num(p.get('V_um3'))) if p.get('state')=='READY' else _status(p.get('reason'))
            return (r['biological_unit_id'],r['scene_id'],_caption(r),_status(r['reason'] or r['state']),m.get('AP50'),m.get('AP75'),m.get('count_error'),
                    _num(m.get('split_candidates'))+' / '+_num(m.get('merge_candidates')),d,_status(r.get('check_look')),
                    r.get('weights_sha256'),r.get('inference_profile_sha256'))
        with QSignalBlocker(self.fields):
            self.fields.clearSelection();self.fields.setCurrentCell(-1,-1)
            _fill(self.fields,[line(r) for r in self.visible_rows])
            if selected_key is not None:
                for i,r in enumerate(self.visible_rows):
                    if identity(r)==selected_key:self.fields.selectRow(i);break
        for index,r in enumerate(self.visible_rows):
            if r.get('reason'):
                self.fields.item(index,3).setToolTip(str(r['reason'])+' · '+str(r.get('reason_detail','')))
        self.update_navigation()
        self.page_label.setText(str(min(len(rows),start+1))+'–'+str(min(start+self.PAGE,len(rows)))+' / '+str(len(rows)))

    def page_move(self,step):self.fields.clearSelection();self.fields.setCurrentCell(-1,-1);self.page+=step;self.draw(keep_page=True)

    def open_masks(self):
        if not hasattr(self,'visible_rows') or not 0<=self.fields.currentRow()<len(self.visible_rows):return
        picked=self.visible_rows[self.fields.currentRow()]
        if not picked['unit_file']:return
        rows=[r for r in self.filtered if r['seat']==picked['seat'] and r['unit_file']]
        if not rows:return
        from .learning_viewer import Viewer
        from .learning_ui import keep_dialog
        stamp=self.head_stamp
        def show(value):
            if stamp is None or self._head_stamp()!=stamp:
                self._withdraw_report()
                self.status.setText(_status('WAIT_CHECK_RESULT'))
                return
            d=keep_dialog(self.views,Viewer(self.run,rows,self,prepared=value));d.show();self.status.setText(ui('Закреплённые маски открыты.'))
        self.work(lambda:_verified_masks(self.run,rows),show,ui('Читаю закреплённые маски и W…'),
                  on_error=self._withdraw_report)

    def clear_admission(self,*_):
        self.admission=None;self.common_id=None
        self.admission_table.setRowCount(0)
        self.admission_note.setText(ui('Выберите модель каждого нужного канала. Результат сравнения не присваивает допуск автоматически.'))
        self.controls()

    def chosen(self):return {t:b.currentData() for t,b in self.choices.items() if b.currentData()}

    def verify_admission(self):
        arms=self.chosen();report=self.report
        if not arms or not report:return
        projects=_checked(self.admit_projects)
        self.work(lambda:Admission.selected(self.run,self.experiment,report,arms,projects),
                  self.admission_done,ui('Сверяю перспективный CHECK, пороги и текущие источники…'))

    def admission_done(self,value):
        self.admission=value;_fill(self.admission_table,[(NAMES[t],self.snapshot['projects'][p]['biological_unit_id'],
             _status(r['state']),_status(r.get('reason')) or r.get('receipt_id')) for t,rows in value['states'].items() for p,r in rows.items()])
        self.admission_note.setText(_status(value['state']));self.status.setText(_status(value['state']))

    def publish_admission(self):
        if not self.admission:return
        arms=self.chosen();projects=self.admission['project_ids']
        expected=self.report['id']
        self.work(lambda:Admission.publish(self.run,self.experiment,arms,projects,title='Common CHECK-qualified set',
                                          expected_report_id=expected),
                  lambda key:(setattr(self,'common_id',key),self.status.setText(ui('Допущенный комплект закреплён.'))),
                  ui('Закрепляю выбранные модели, не выбирая победителя по CHECK…'))

    def open_application(self):
        if not self.common_id:return
        from .learning_application_ui import Wizard,Monitor
        from . import experiment_manager as E
        def show(value):
            d=Wizard(self.experiment,self,snapshot=value,project_ids=self.admission['project_ids'],preferred_common=self.common_id)
            self.views.append(d);d.created.connect(lambda root:self.views.append(Monitor(root,self)) or self.views[-1].show());d.show()
        self.work(lambda:E.read(self.experiment),show,ui('Сверяю комплект применения…'))

    def busy(self):return self.task is not None or any(getattr(d,'busy',lambda:False)() for d in self.views)

    def reject(self):
        if self.busy():return
        self.timer.stop();super().reject()

    def closeEvent(self,event):
        if self.busy():event.ignore();return
        self.timer.stop();super().closeEvent(event)
