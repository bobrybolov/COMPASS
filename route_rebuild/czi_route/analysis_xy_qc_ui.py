"""Explicit AF488 QC route. Viewing never starts inference or changes decisions."""

from .ui_text import ui, join_text, diagnostic
import sys,time,uuid
from pathlib import Path
from PySide6.QtCore import Qt,QThread,Signal,QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QPlainTextEdit, QFileDialog, QSpinBox, QLineEdit, QComboBox
from .analysis_contracts import *
from .adaptive_ui import Task
from .route_layout import fit_available
from .analysis_xy_qc_contracts import XY_PROFILES,PRIORITY_TARGET
from . import analysis_file_dialogs as pick

COMPONENTS={'profile':ui('Профиль'),'diagnostics':ui('Диагностика'),'model_W':ui('Привязки модели / W'),'geometry':ui('Геометрия'),'RAW':'RAW','background':ui('Фон')}
STATES={'READY':ui('Готово'),'MISSING':ui('Нет данных'),'UNKNOWN':ui('Неизвестно')}

def profile_caption(profile):
    if not profile:return ui('Профиль не подключён. Подготовьте его по двум зарегистрированным TRAIN или откройте проверенный профиль.')
    if profile.get('schema') not in XY_PROFILES:
        return ui('Исторический профиль /1 · ')+profile['id'][:16]+ui(' · применимость к XY не подтверждена')
    return 'P16 XY · '+profile['id'][:16]+ui(' · инженерная проверка, без квалификации точности')


class Operation(QThread):
    done=Signal(object);failed=Signal(object);progress=Signal(object)
    def __init__(self,workspace,root,arguments,parent):
        super().__init__(parent);self.workspace=workspace;self.root=root;self.arguments=arguments
    def run(self):
        from .analysis_selection_worker import execute
        try:self.done.emit(execute(self.workspace,self.root,None,lambda **kw:self.progress.emit(kw),operation='XY_QC',arguments=self.arguments))
        except BaseException as error:self.failed.emit(error)


class XYQCDialog(QDialog):
    def __init__(self,page):
        super().__init__(page);self.page=page;self.root=page.root;self.profile=None;self.refs={};self.sources={};self.task=None;self.job=None;self.readiness=None;self.action=None;self.last_result=''
        self.setWindowTitle(ui('Диагностика объектов · XY / P16'));self.setWindowModality(Qt.WindowModal);self.resize(1250,820)
        layout=QVBoxLayout(self);note=QLabel(ui('Инженерный QC согласованности предсказаний. Cellprob частично повторяет условие построения масок. Пороги P16 фиксированы; CHECK не подбирает профиль. Маски и прежние решения сохраняются.'));note.setWordWrap(True);layout.addWidget(note)
        line=QHBoxLayout();self.channel=QComboBox()
        for target,title in zip(TARGETS,('AF488','AF647','DAPI'),strict=True):self.channel.addItem(title,target)
        self.channel.setCurrentIndex(self.channel.findData(PRIORITY_TARGET));line.addWidget(self.channel)
        self.ready=QPushButton(ui('Проверить готовность P16'));self.load=QPushButton(ui('Подключить проверенный профиль'));self.prepare=QPushButton(ui('Подготовить профиль P16 для XY'));
        for w in (self.ready,self.load,self.prepare):line.addWidget(w)
        layout.addLayout(line);self.profile_label=QLabel(ui('Профиль ещё не проверен'));self.profile_label.setWordWrap(True);profile_line=QHBoxLayout();profile_line.addWidget(self.profile_label,1);self.environment=QPushButton(ui('Среда Cellpose…'));profile_line.addWidget(self.environment);layout.addLayout(profile_line)
        line=QHBoxLayout();self.diagnostics=QPushButton(ui('Получить недостающую диагностику'));self.inputs=QPushButton(ui('Подключить исходные W и веса для выбранной сцены…'));self.successor=QPushButton(ui('Создать новую версию анализа с QC'))
        for w in (self.diagnostics,self.inputs,self.successor):line.addWidget(w)
        layout.addLayout(line);line=QHBoxLayout();self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.ram=QSpinBox();self.ram.setRange(512,16384);self.ram.setValue(4096);self.disk=QSpinBox();self.disk.setRange(128,32768);self.disk.setValue(4096)
        self.export_limit=QSpinBox();self.export_limit.setRange(128,32768);self.export_limit.setValue(1024)
        for w in (QLabel(ui('Лимит, мин')),self.minutes,QLabel(ui('RAM, МиБ')),self.ram,QLabel(ui('Диск, МиБ')),self.disk,QLabel(ui('Отчёт, МиБ')),self.export_limit):line.addWidget(w)
        layout.addLayout(line);line=QHBoxLayout()
        self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'));self.extend=QPushButton(ui('Добавить время…'))
        for w in (self.pause,self.resume,self.cancel,self.extend):line.addWidget(w)
        layout.addLayout(line);self.summary=QLabel(ui('Открытие окна не запускает inference. Нажмите проверку готовности.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.search=QLineEdit();self.search.setPlaceholderText(ui('Фильтр сцен, причин и готовности'));layout.addWidget(self.search)
        self.table=QTableWidget();self.table.setColumnCount(8);self.table.setHorizontalHeaderLabels([ui('Сцена / вариант'),ui('Профиль'),ui('Диагностика'),ui('Модель / W'),ui('Геометрия'),'RAW',ui('Фон'),ui('Причины')]);self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows);layout.addWidget(self.table,1)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.details.setMaximumHeight(165);layout.addWidget(self.details);self.status=QLabel();self.status.setWordWrap(True);self.status.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.status)
        self.ready.clicked.connect(self.check);self.load.clicked.connect(self.load_profile);self.prepare.clicked.connect(self.prepare_profile);self.inputs.clicked.connect(self.choose_inputs);self.diagnostics.clicked.connect(self.start_diagnostics);self.successor.clicked.connect(self.create_successor)
        self.pause.clicked.connect(lambda:self.control('PAUSE'));self.cancel.clicked.connect(lambda:self.control('CANCEL'));self.resume.clicked.connect(self.continue_job);self.search.textChanged.connect(self.filter);self.table.currentCellChanged.connect(self.detail)
        self.extend.clicked.connect(self.extend_time)
        self.environment.clicked.connect(self.choose_environment)
        import pwd
        home=Path(pwd.getpwuid(__import__('os').getuid()).pw_dir)
        self.python=getattr(page.workspace,'setting',lambda key,default:default)('xy_qc_python',str(home/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'))
        self.environment.setToolTip(self.python+ui(' · runtime проверяется до загрузки модели'))
        # Persisted jobs are reconciled, not automatically resubmitted on open.
        self.channel_profiles={}
        self.load_job()
        self.channel.currentIndexChanged.connect(self.switch_channel)
        state=read(self.root/'run.json')['state']
        if state in ('PAUSED','READY','FAILED'):
            self.running_root=self.root
        self.read_began=None;self.activity=QTimer(self);self.activity.setInterval(500);self.activity.timeout.connect(self.read_activity);self.activity.start()
        self.buttons();fit_available(self,1250,820)
    def load_job(self):
        self.job=None;self.refs={};self.sources={};self.last_result=''
        for row in reversed(self.page.workspace.list('xy_qc_job')):
            if row.get('source_run')==str(self.root) and row.get('target',PRIORITY_TARGET)==self.channel.currentData():
                self.job=Path(row['path']);break
        if self.job and (self.job/'ledger.json').exists():
            self.refs=read(self.job/'ledger.json').get('diagnostics',{})

    def switch_channel(self):
        self.load_job()
        self.profile=self.channel_profiles.get(self.channel.currentData())
        self.readiness=None;self._next=0;self.table.setRowCount(0);self.details.clear()
        self.profile_label.setText(profile_caption(self.profile))
        self.check()

    def read_activity(self):
        if self.busy() and self.action=='READ':
            if self.read_began is None:self.read_began=time.monotonic()
            self.status.setText(ui('Проверяются источники · ')+str(int(time.monotonic()-self.read_began))+ui(' с. Inference не запущен.'))
        else:self.read_began=None
    def busy(self):return bool(self.task and self.task.isRunning())
    def buttons(self):
        busy=self.busy()
        for b in (self.ready,self.load,self.prepare,self.inputs,self.diagnostics,self.successor,self.environment,self.channel):b.setEnabled(not busy)
        self.successor.setEnabled(not busy and self.readiness is not None)
        state=read(self.job/'ledger.json').get('state') if self.job and (self.job/'ledger.json').is_file() else None
        run=getattr(self,'running_root',None);run_state=read(run/'run.json')['state'] if run else None
        paused=state in ('PAUSED','READY','RUNNING') or run_state in ('PAUSED','READY','FAILED')
        self.pause.setEnabled(busy and self.action in ('DIAGNOSTICS','SUCCESSOR','CONTINUE'));self.cancel.setEnabled(busy and self.action in ('DIAGNOSTICS','SUCCESSOR','CONTINUE') or not busy and paused)
        self.resume.setEnabled(not busy and paused)
        self.extend.setEnabled(not busy and (state=='PAUSED' or run_state=='PAUSED'))
    def error(self,error):self.status.setText(str(getattr(error,'code',''))+' · '+diagnostic(error));self.buttons()
    def check(self):
        if self.busy():return
        self.action='READ'
        from .analysis_gui_reads import external
        target=self.channel.currentData()
        self.task=Task(lambda:external('xy_qc_preflight',root=str(self.root),profile=self.profile,diagnostic_refs=self.refs,target=target),self)
        self.task.done.connect(self.show_readiness);self.task.failed.connect(self.error);self.task.finished.connect(self.buttons);self.task.start();self.buttons();self.status.setText(ui('Проверяются входы; inference не запущен…'))
    def show_readiness(self,value):
        if self.profile is None:self.profile=value.get('profile')
        self.readiness=value;n=value.get('expected',value.get('expected_AF488',0));counts=value['components'];size=value.get('diagnostic_bytes',0)/1024**2
        self.summary.setText(ui('Готовы ')+str(value['ready'])+ui(' из ')+str(n)+ui(' единиц ')+self.channel.currentText()+'. '+ join_text(' · ', (title+': '+str(counts.get(k,{}).get('READY',0))+'/'+str(n) for k,title in COMPONENTS.items()))+ui('\nДиагностика: ')+format(size,'.1f')+ui(' МиБ. Для копии в Analysis и отчёта нужно не менее ')+format(2*size,'.1f')+ui(' МиБ плюс таблицы и кэш.'))
        self.table.setRowCount(0);self._next=0;self._fill_rows()
        self.profile_label.setText(profile_caption(self.profile))
        self.status.setText(self.last_result or ui('Проверка завершена. Выберите сцену, чтобы увидеть основания и причины.'));self.buttons()
    def _fill_rows(self):
        if self.readiness is None:return
        rows=self.readiness['rows'];end=min(len(rows),self._next+12)
        for i in range(self._next,end):
            row=rows[i];self.table.insertRow(i);values=[row['scene_id']+' · '+row['variant']]+[STATES[row['components'][k]['state']] for k in COMPONENTS]+[join_text(', ', (row['blockers']))]
            for j,text in enumerate(values):
                item=QTableWidgetItem(text);item.setToolTip(text)
                if 1<=j<=6:
                    from PySide6.QtGui import QColor
                    component=row['components'][list(COMPONENTS)[j-1]];item.setToolTip(component.get('reason') or ui('Вход проверен'))
                    item.setBackground(QColor('#e5f4e9' if component['state']=='READY' else '#fff0d5' if component['state']=='UNKNOWN' else '#fbe8e8'))
                self.table.setItem(i,j,item)
        self._next=end
        if end<len(rows):QTimer.singleShot(0,self._fill_rows)
        else:
            self.table.setColumnWidth(0,270)
            for j in range(1,7):self.table.setColumnWidth(j,100)
            self.table.setColumnWidth(7,420);self.filter(self.search.text())
    def filter(self,text):
        text=text.casefold()
        for i in range(self.table.rowCount()):self.table.setRowHidden(i,not any(text in (self.table.item(i,j).text().casefold() if self.table.item(i,j) else '') for j in range(8)))
    def detail(self,*_):
        i=self.table.currentRow()
        if self.readiness and 0<=i<len(self.readiness['rows']):
            import json
            self.details.setPlainText(json.dumps(self.readiness['rows'][i],ensure_ascii=False,indent=2))
    def load_profile(self):
        path,_=pick.open_file(self,ui('Проверенный P16 XY профиль'),filter_='JSON (*.json)')
        if not path:return
        self.action='READ'
        from .analysis_xy_qc_contracts import validate_profile
        self.task=Task(lambda:validate_profile(read(path)),self);self.task.done.connect(self.profile_ready);self.task.failed.connect(self.error);self.task.finished.connect(self.buttons);self.task.start();self.buttons()
    def profile_ready(self,profile):
        target=profile.get('target',PRIORITY_TARGET)
        if target!=self.channel.currentData():
            self.status.setText(ui('Профиль другого канала. Выберите соответствующий канал P16.'))
            return
        self.channel_profiles[target]=self.profile=profile
        self.profile_label.setText(profile_caption(profile))
        QTimer.singleShot(0,self.check)
    def prepare_profile(self):
        # A PROJECT run may already contain both frozen TRAIN fields.
        roster=(self.readiness or {}).get('registered_TRAIN',())
        folder=str(self.root) if len(roster)==2 else pick.directory(
            self,ui('Analysis с двумя зарегистрированными TRAIN выбранного канала'),str(self.root))
        if folder:self.launch(dict(action='TRAIN',TRAIN_root=folder,target=self.channel.currentData()))
    def launch(self,args):
        if self.busy():return
        from .analysis_selection_execute import SelectionWorkspace
        self.authority=SelectionWorkspace(self.page.workspace);self.task=Operation(self.authority,Path(args.get('run',self.root)),args,self);self.action=args['action']
        self.pending_control=None
        def failed(error):self.authority.commit(self.page.workspace);self.error(error)
        self.task.done.connect(self.done);self.task.failed.connect(failed);self.task.progress.connect(self.progress);self.task.finished.connect(self.buttons);self.task.start();self.buttons()
    def progress(self,value):
        if value.get('stage')=='SELECTION_CREATED':
            self.running_root=Path(value['root'])
            if self.pending_control:
                from .analysis import control
                control(self.running_root,self.pending_control)
        stage=value.get('phase') if value.get('stage')=='WORKER_HEARTBEAT' else value.get('stage')
        self.status.setText(ui('Этап: ')+str(stage)+' · '+str(value.get('completed',''))+'/'+str(value.get('total',''))+' · '+str(value.get('elapsed_seconds',''))+ui(' с'))
    def done(self,result):
        self.authority.commit(self.page.workspace)
        if self.action=='TRAIN':
            self.last_result=ui('Профиль подготовлен · ')+str(Path(result['evidence']['path']).with_name('profile.json'))
            self.profile_ready(result['profile'])
        elif self.action=='DIAGNOSTICS':
            self.refs=result.get('diagnostics',{});self.last_result=result['state']+ui(' · принятых диагностик ')+str(len(self.refs))+ui('; из кэша ')+str(sum(v.get('reused',False) for v in result['units'].values()))+'. '+str(result.get('reason') or ui('Повторный inference для готовой диагностики не запускался.'))
            self.status.setText(self.last_result);QTimer.singleShot(0,self.check)
        elif self.action in ('SUCCESSOR','CONTINUE'):
            self.page.refresh_runs(str(result['root']));self.status.setText(ui('Новая версия: ')+result['state']+ui('. Исходные измерения и решения сохранены; модели кластеров не переобучались.'))
            if result['state'] in ('COMPLETE','CANCELLED'):self.running_root=None
    def choose_inputs(self):
        i=self.table.currentRow()
        if not self.readiness or not 0<=i<len(self.readiness['rows']):self.status.setText(ui('Выберите сцену.'));return
        neutral,_=pick.open_file(self,ui('Исходный нейтральный XY input.json с labels, W и support'),filter_='JSON (*.json)')
        if not neutral:return
        weights,_=pick.open_file(self,ui('Исходные веса этой AF488 модели'))
        if not weights:return
        key=self.readiness['rows'][i]['unit_key']
        self.action='READ'
        self.task=Task(lambda:dict(neutral=file_binding(neutral),weights=file_binding(weights),python=self.python),self)
        def saved(value):self.sources[key]=value;self.status.setText(ui('Источники указаны. Их точное соответствие будет проверено до диагностического inference.'))
        self.task.done.connect(saved);self.task.failed.connect(self.error);self.task.finished.connect(self.buttons);self.task.start();self.buttons()
    def start_diagnostics(self):
        if self.busy():return
        if self.readiness is None:self.status.setText(ui('Сначала проверьте готовность.'));return
        self.job=self.page.workspace.directory/'.xy-qc-jobs'/uuid.uuid4().hex;self.job.mkdir(parents=True)
        atomic_json(self.job/'request.json',sealed(dict(schema='compass.xy-qc-replay-request/1',plan_id=self.readiness['plan_id'],target=self.channel.currentData(),sources=self.sources,python=self.python,profile=self.profile,maximum_seconds=self.minutes.value()*60,RAM_MiB=self.ram.value(),disk_MiB=self.disk.value())))
        atomic_json(self.job/'ledger.json',dict(state='READY',units={},diagnostics=self.refs,spent_seconds=0))
        atomic_json(self.job/'control.json',dict(intent='RUN'))
        self.page.workspace.put('xy_qc_job',self.job.name,dict(id=self.job.name,path=str(self.job),source_run=str(self.root),target=self.channel.currentData()))
        self.continue_job()
    def continue_job(self):
        if self.busy():return
        run=getattr(self,'running_root',None)
        if run and read(run/'run.json')['state'] in ('PAUSED','READY','FAILED'):
            self.launch(dict(action='CONTINUE',run=str(run)));return
        if not self.job:return
        state=read(self.job/'ledger.json')
        if state['state']=='CANCELLED':self.status.setText(ui('Отменённый запрос не возобновляется. Создайте новый.'));return
        atomic_json(self.job/'control.json',dict(intent='RUN'));self.launch(dict(action='DIAGNOSTICS',job=str(self.job)))
    def control(self,intent):
        self.pending_control=intent
        run=getattr(self,'running_root',None)
        if run and read(run/'run.json')['state'] not in ('COMPLETE','CANCELLED'):
            from .analysis import control
            control(run,intent)
        elif self.job and read(self.job/'ledger.json')['state'] not in ('COMPLETE','COMPLETE_WITH_BLOCKERS','CANCELLED'):
            atomic_json(self.job/'control.json',dict(intent=intent))
        self.status.setText(ui('Запрошено ')+intent+ui('; ожидается подтверждённая граница.'));self.buttons()
    def extend_time(self):
        from .qt_text import QInputDialog
        minutes,ok=QInputDialog.getInt(self,ui('Продлить сохранённый бюджет'),ui('Добавить минут; накопленный расход сохраняется:'),120,1,10080)
        if not ok:return
        try:
            run=getattr(self,'running_root',None)
            if run and read(run/'run.json')['state']=='PAUSED':
                from .analysis import control
                control(run,'RUN',extend_seconds=minutes*60);control(run,'PAUSE')
            elif self.job:
                from .analysis_xy_qc_jobs import extend_budget
                extend_budget(self.job,minutes*60)
            self.status.setText(ui('Добавлено ')+str(minutes)+ui(' мин. Для продолжения нажмите «Продолжить».'))
        except Exception as error:self.error(error)
    def create_successor(self):
        if self.readiness:self.launch(dict(action='SUCCESSOR',profile=self.profile,diagnostics=self.refs,cohort=self.page.cohorts.currentData(),resources=dict(wall_seconds=self.minutes.value()*60,RAM_MiB=self.ram.value(),disk_MiB=self.disk.value(),export_total_MiB=self.export_limit.value(),export_file_MiB=max(32,min(256,self.export_limit.value()/4)))))
    def choose_environment(self):
        path,_=pick.open_file(self,ui('Python полной проверенной CPU-среды Cellpose'),self.python,'Python (python python3 python3.12)')
        if path:self.python=path;self.page.workspace.set_setting('xy_qc_python',path);self.environment.setToolTip(path);self.status.setText(ui('Среда выбрана. Точный runtime будет проверен до inference.'))
    def closeEvent(self,event):
        if self.busy():self.status.setText(ui('Дождитесь подтверждения паузы или завершения операции.'));event.ignore();return
        self.activity.stop()
        event.accept()
