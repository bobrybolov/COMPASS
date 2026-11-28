"""Dataset summary, resumable local jobs and addressed inspection."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

from itertools import islice
import json
import os
from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QPointF, QProcess, QProcessEnvironment, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QHeaderView, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QWidget

from .adaptive_ui import Task
from .analysis_contracts import RouteError, atomic_json, file_hash, identity, inside, iter_rows, read, require, verify_sealed
from .analysis_dataset_math import COHORTS, COUNTS, DEPTHS, DOMAINS, FILTERS
from .analysis_dataset_panels import NAMES
from .route_layout import fit_available


def project_caption(widget):
    while widget is not None:
        title=getattr(widget,'project_analysis_title',None)
        if title:return title
        widget=widget.parentWidget()
    return None

PHASES=dict(MEASURE=ui('Измерение сцен'),NUMERIC_COMMIT=ui('Сводки и численный снимок'),
            HTML_PDF=ui('Графики, HTML и PDF'),PUBLISHED=ui('Публикация проверена'),SOURCE_ANALYSIS=ui('Подготовка Analysis'))
STATES=dict(READY=ui('Готов к запуску'),RUNNING=ui('Выполняется'),COMPLETE=ui('Готово'),WAIT_QC_REVIEW=ui('Ожидается QC'),
            INTERRUPTED=ui('Прервано'),PAUSED=ui('Пауза'),CANCELLED=ui('Отменено'),FAILED=ui('Ошибка'))
CAPTIONS=dict(ALL_EXPECTED=ui('Все ожидаемые'),QC_SELECTED=ui('Подтверждено QC'),EXPLICIT_INCLUDE=ui('Явно оставлены'),
              EXPLICIT_EXCLUDE=ui('Исключены'),ALL_IDS=ui('Все ID'),WITHOUT_BAD=ui('Без BAD'),
              WITHOUT_BAD_OR_CENSORED=ui('Без BAD и усечённых'),N_anchor=ui('Якоря'),N_intersect=ui('Пересечения'),
              N_P10=ui('Полные P10'),OBSERVED_CORE=ui('Наблюдение'),SCENARIO_40_FROM_CORE=ui('Сценарий 40 мкм'))
TABLES={'SUPPORTS':ui('Сцены и опоры'),'METRICS':ui('Проектные показатели'),'SCENES':ui('Решения QC'),
        'OBJECTS':ui('Объекты и доказательства'),'PAIRS':ui('Межканальные пары'),'CHECK_SCORES':ui('Архивные CHECK'),
        'EVIDENCE_READINESS':ui('Покрытие ткани и P16'),'XY_ABC_PAIRS':ui('CHECK · парные сравнения XY'),
        'XY_ABC_SUMMARY':ui('CHECK · сводка XY A/B/C'),
        'CLUSTER_ASSIGNMENTS':ui('Кластеры · назначения'),'Z_WINDOW_REPRESENTATION':ui('Представимость Z'),
        'P18_WINDOWS':ui('Сохранённые рейтинги Z')}


def _pending_rows(root,filters,page):
    from .analysis_dataset import REQUEST
    req=verify_sealed(read(root/'request.json'),REQUEST,field='snapshot_id')
    cache=root.parent/'.measurements'/req['measurement_id']
    ids=[scene for scene in req['scene_units'] if filters['search'] in scene.casefold()]
    chosen=ids[page*30:(page+1)*30]
    return dict(rows=[dict(scene_id=scene,state='CHECKPOINT_AVAILABLE' if (cache/(identity(scene)+'.receipt.json')).is_file()
                           else 'PENDING_MEASUREMENT',domain='CORE') for scene in chosen],
                more=len(ids)>(page+1)*30,id=req['snapshot_id'],summary=None)


def _query(root,table,filters,page):
    from .analysis_dataset import read_snapshot, rows
    folder,snapshot=read_snapshot(root,verify=False)
    roster=set(snapshot['summary']['cohorts'][filters['cohort']]['scene_ids'])
    source=rows(folder,snapshot,table)
    if filters['search'] and snapshot.get('lookup') and table in ('OBJECTS','SUPPORTS'):
        path=inside(folder,snapshot['lookup']['file'])
        require(file_hash(path)==snapshot['lookup']['sha256'],'DATASET_LOOKUP_CHANGED',ui('Изменился указатель строк.'))
        lookup=verify_sealed(read(path),'compass.dataset-analysis-lookup/1')['tables'][table]
        locations={(file,offset) for values in lookup.values() for file,offset in values.get(filters['search'],[])}
        if locations:
            def exact():
                for part in snapshot['tables'][table]['shards']:
                    offsets={i for name,i in locations if name==part['file']}
                    if offsets:
                        yield from (r for i,r in enumerate(iter_rows(folder/'tables',dict(shards=[part],rows=part['rows'])))
                                    if i in offsets)
            source=exact()
    def match(row):
        if table not in ('CHECK_SCORES','P18_WINDOWS'):
            if row.get('scene_id') and row['scene_id'] not in roster:return False
        if table=='OBJECTS':
            from .analysis_dataset_math import kept
            if not (row['domains'].get(filters['domain']) or {}).get('V_um3') or not kept(row,filters['filter']):
                return False
        for key in ('cohort','domain','filter','depth','target','count_rule'):
            if key in row and row[key] is not None and filters[key] and row[key]!=filters[key]:
                return False
        return not filters['search'] or filters['search'] in join_text(' ', (str(row.get(k,'')) for k in
            ('scene_id','object_key','unit_key','source_unit_key','id'))).casefold()
    limit=30
    selected=list(islice((r for r in source if match(r)),page*limit,(page+1)*limit+1))
    return dict(rows=selected[:limit],more=len(selected)>limit,summary=snapshot['summary'],id=snapshot['snapshot_id'])


class DatasetDialog(QDialog):
    def __init__(self,page):
        super().__init__(page)
        self.page=page;self.source=page.root
        self.destination=page.workspace.directory/'dataset_runs' if page.workspace else None
        self.root=None;self.task=None;self.report_task=None;self.content=None;self.current_rows=[];self.page_index=0;self.revision=0
        self.spatial=None;self.abc=[];self.supplements=[];self.qc=getattr(page,'scene_review',None)
        self.pidfile=None;self.launch_control=None;self.requested=None;self.inspector=None;self.last_error=None;self.log=[]
        self.notified_numeric=set()
        self.setWindowTitle(ui('COMPASS · Сводка датасета после QC'));self.setObjectName('dataset-summary');self.resize(1120,750)
        caption=project_caption(page)
        if caption:self.setWindowTitle(caption+ui(' · Сводка после QC'))
        outer=QVBoxLayout(self)
        self.tabs=QTabWidget(self);outer.addWidget(self.tabs)
        summary=QWidget(self.tabs);self.tabs.addTab(summary,ui('Сводка датасета'))
        layout=QVBoxLayout(summary)
        title=QLabel(ui('Сводка датасета после QC'))
        if caption:title.setText(ui('Сводка после QC · ')+caption)
        title.setWordWrap(True)
        title.setStyleSheet('font-size:22px;font-weight:650;color:#125a57');layout.addWidget(title)
        self.binding=QLabel(ui('Выберите подтверждённый Analysis или откройте готовую сводку.'));self.binding.setWordWrap(True)
        if self.source and self.qc and self.qc['state']=='QC_REVIEW_CONFIRMED':
            self.binding.setText('Analysis '+self.source.name[:12]+ui(' · подтверждённый состав ')+self.qc['confirmed_cohort_id'][:12])
        layout.addWidget(self.binding)
        row=QHBoxLayout();self.run=QPushButton(ui('Рассчитать сводку'));self.run.setObjectName('dataset-run')
        self.open=QPushButton(ui('Открыть сводку…'));self.attach=QPushButton(ui('Подключить spatial…'))
        self.attach_abc=QPushButton(ui('Подключить A/B/C…'))
        self.attach_supplement=QPushButton(ui('Ткань и P16…'))
        self.attach_supplement.setToolTip(ui('Подключить сохранённые профили и диагностику к новой сводке того же состава QC'))
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.minutes.setSuffix(ui(' мин'))
        for w in (self.run,self.open,self.attach,self.attach_abc,self.attach_supplement,QLabel(ui('Лимит')),self.minutes):row.addWidget(w)
        self.pause=QPushButton(ui('Пауза'));self.cancel=QPushButton(ui('Отменить'));self.resume=QPushButton(ui('Продолжить'))
        self.extend=QPushButton(ui('Добавить время и продолжить'))
        for w in (self.pause,self.cancel,self.resume,self.extend):row.addWidget(w)
        row.addStretch();layout.addLayout(row)
        self.progress=QProgressBar();self.progress.setRange(0,1);self.progress.setValue(0);self.progress.setFormat(ui('%v / %m сцен · проверены и сохранены'));layout.addWidget(self.progress)
        self.status=QLabel(ui('Ожидается запуск'));self.status.setObjectName('dataset-status');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.error=QLabel();self.error.setWordWrap(True);self.error.setStyleSheet('color:#a43b2d');layout.addWidget(self.error)
        row=QHBoxLayout();self.html=QPushButton(ui('Открыть HTML'));self.html.setObjectName('dataset-html')
        self.pdf=QPushButton(ui('Открыть PDF'));self.pdf.setObjectName('dataset-pdf')
        from .article_release_project import choose as choose_article_report
        self.article_report=QPushButton(ui('Сводка проекта F08…'))
        self.article_report.setObjectName('datasetArticleReport')
        self.article_report.clicked.connect(lambda:choose_article_report(self))
        self.experiment=QPushButton(ui('В эксперимент…'));self.experiment.setObjectName('dataset-experiment')
        self.inspect=QPushButton(ui('Открыть XY/XZ/YZ'));self.inspect.setObjectName('dataset-inspect');self.inspect.setEnabled(False)
        self.table_select=QComboBox()
        for k,v in TABLES.items():self.table_select.addItem(v,k)
        for w in (self.html,self.pdf,self.article_report,self.experiment,self.inspect,self.table_select):row.addWidget(w)
        row.addStretch();layout.addLayout(row)
        filter_grid=QGridLayout();self.boxes={}
        for i,(key,label,values,default) in enumerate((
            ('cohort',ui('Состав'),COHORTS,'QC_SELECTED'),('domain',ui('Опора'),DOMAINS,'CORE'),
            ('filter',ui('Маски'),FILTERS,FILTERS[0]),('depth',ui('Глубина'),DEPTHS,DEPTHS[0]),
            ('count_rule',ui('Подсчёт'),COUNTS,'N_anchor'),('target',ui('Канал'),('',*NAMES),'')
        )):
            combo=QComboBox()
            for v in values:combo.addItem(CAPTIONS.get(v,NAMES.get(v,v or ui('Все каналы'))),v)
            combo.setCurrentIndex(combo.findData(default));self.boxes[key]=combo
            filter_grid.addWidget(QLabel(label),i//3,i%3*2);filter_grid.addWidget(combo,i//3,i%3*2+1)
            combo.currentIndexChanged.connect(self.reset_query)
        layout.addLayout(filter_grid)
        row=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText(ui('Сцена, unit key или object key'))
        self.previous=QPushButton(ui('Назад'));self.next=QPushButton(ui('Далее'))
        for w in (self.search,self.previous,self.next):row.addWidget(w)
        layout.addLayout(row)
        self.table=QTableWidget();self.table.setObjectName('dataset-results');self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels([ui('Сцена / канал'),ui('Область / показатель'),ui('Значение'),ui('Объём / знаменатель'),ui('Состояние'),ui('Причина')])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table,1);self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(136);layout.addWidget(self.detail)
        self.process=QProcess(self);self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_process);self.process.finished.connect(self.process_finished)
        self.process.errorOccurred.connect(lambda *_:self.error.setText(self.process.errorString()))
        for button,fn in ((self.run,self.start),(self.open,self.open_existing),(self.attach,self.choose_spatial),(self.attach_abc,self.choose_abc),
            (self.attach_supplement,self.choose_supplements),
            (self.pause,lambda:self.action('PAUSE')),(self.cancel,lambda:self.action('CANCEL')),
            (self.resume,lambda:self.start(resume=True)),(self.extend,lambda:self.start(resume=True,extend=True)),
            (self.html,lambda:self.open_report('HTML')),(self.pdf,lambda:self.open_report('PDF')),
            (self.experiment,self.offer_experiment),
            (self.inspect,self.open_inspection),(self.previous,lambda:self.move_page(-1)),(self.next,lambda:self.move_page(1))):
            button.clicked.connect(lambda _,fn=fn:self.guard(fn))
        self.table_select.currentIndexChanged.connect(self.reset_query);self.table.currentCellChanged.connect(self.selection)
        self.table.cellDoubleClicked.connect(lambda *_:self.guard(self.open_inspection))
        self.debounce=QTimer(self);self.debounce.setSingleShot(True);self.debounce.timeout.connect(self.reset_query)
        self.search.textChanged.connect(lambda _:self.debounce.start(220))
        self.clock=QTimer(self);self.clock.timeout.connect(self.poll);self.clock.start(750)
        if self.destination and (self.destination/'latest-dataset.json').is_file():
            pointer=read(self.destination/'latest-dataset.json');candidate=self.destination/pointer['snapshot_id']
            if (candidate/'request.json').is_file():
                request=read(candidate/'request.json')
                if request['source']==str(self.source) and (not self.qc or
                        request['cohort_id']==self.qc.get('confirmed_cohort_id')):self.root=candidate
        self.scenarios=None;self._scenario_import=None
        self.scenario_host=QWidget(self.tabs);scenario_layout=QVBoxLayout(self.scenario_host)
        self.scenario_hint=QLabel(ui('Подготовка вкладки сценариев…'));scenario_layout.addWidget(self.scenario_hint)
        self.tabs.addTab(self.scenario_host,ui('Сценарии и чувствительность'))
        self.tabs.currentChanged.connect(self._open_scenario_tab)
        self.poll()
        fit_available(self,1120,750)

    def _open_scenario_tab(self,index):
        if index!=1:return
        if self.scenarios:
            self.scenarios.activate()
            return
        if self._scenario_import and self._scenario_import.isRunning():return
        def load():
            from .analysis_scenario_ui import ScenarioPage
            return ScenarioPage
        def mount(page):
            self.scenarios=page(self);self.scenario_host.layout().addWidget(self.scenarios)
            self.scenario_hint.hide()
            if self.tabs.currentIndex()==1:self.scenarios.activate()
        self._scenario_import=Task(load,self)
        self._scenario_import.done.connect(mount)
        self._scenario_import.failed.connect(lambda error:self.scenario_hint.setText(diagnostic(error)))
        self._scenario_import.start()

    def guard(self,fn):
        try:fn()
        except (RouteError,OSError,ValueError) as error:self.error.setText(diagnostic(error))

    def working(self):
        return self.process.state()!=QProcess.NotRunning

    def choose_spatial(self):
        directory=QFileDialog.getExistingDirectory(self,ui('Сохранённый Spatial run с result/result.json'))
        if directory:
            self.spatial=Path(directory);self.attach.setText('Spatial '+self.spatial.name[:12]+ui(' подключён'))

    def choose_abc(self):
        paths,_=QFileDialog.getOpenFileNames(self,ui('Сохранённые сравнения A/B/C'),'',
                                            ui('Отчёты P17 и XY (comparison-report.json xy-check-abc.json);;JSON (*.json)'))
        if paths:
            self.abc=paths;self.attach_abc.setText('A/B/C · '+str(len(paths))+ui(' файла'))

    def choose_supplements(self):
        paths,_=QFileDialog.getOpenFileNames(self,ui('Профили ткани, XY P16 и manifest диагностики'),'','JSON (*.json)')
        if paths:
            self.supplements=paths
            self.attach_supplement.setText(ui('Ткань / P16 · {0}', (len(paths))))

    def start(self,*,resume=False,extend=False):
        from .analysis_dataset import control
        require(not self.working(),'DATASET_RUNNING',ui('Дождитесь безопасной точки.'))
        self.error.clear();self.log=[];self.requested=None
        env=QProcessEnvironment.systemEnvironment()
        for key,value in dict(PYTHONPATH=str(Path(__file__).resolve().parent.parent),
             QT_QPA_PLATFORM='offscreen',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',
             PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1').items():env.insert(key,value)
        self.process.setProcessEnvironment(env)
        args=['-B','-m','czi_route.analysis_dataset','--workers','2']
        if resume and self.root:
            control(self.root,'RUN',extend_seconds=self.minutes.value()*60 if extend else None)
            args.extend(('--resume',str(self.root)))
        else:
            require(self.source and self.destination and self.qc and self.qc['state']=='QC_REVIEW_CONFIRMED',
                    'WAIT_QC_REVIEW',ui('Подтвердите состав сцен AF488.'))
            self.destination.mkdir(exist_ok=True)
            fd,file=tempfile.mkstemp(prefix='.gui-run-',dir=self.destination);os.close(fd)
            self.pidfile=Path(file);self.launch_control=self.pidfile.with_suffix('.control.json')
            atomic_json(self.launch_control,dict(intent='RUN'));self.root=None;self.content=None
            args.extend(('--source',str(self.source),'--destination',str(self.destination),'--cohort',
                         self.qc['confirmed_cohort_id'],'--seconds',str(self.minutes.value()*60),
                         '--complete-source','--prepared-path',str(self.pidfile),'--launch-control',str(self.launch_control)))
            if self.spatial:args.extend(('--spatial',str(self.spatial)))
            for report in self.abc:args.extend(('--abc-report',report))
            for path in self.supplements:args.extend(('--supplement',path))
        self.process.start(sys.executable,args);self.status.setText(ui('Проверяются входы и редакция QC…'));self.poll()

    def read_process(self):
        data=bytes(self.process.readAllStandardOutput()).decode('utf-8',errors='replace')
        self.log=(self.log+data.splitlines())[-25:]
        for line in reversed(data.splitlines()):
            if not line.startswith('{'):continue
            try:v=json.loads(line)
            except ValueError:continue
            if v.get('phase')=='SOURCE_ANALYSIS':
                self.status.setText(ui('Подготовка Analysis · ')+str(v.get('stage') or STATES.get(v.get('state'),''))+' · '+
                     str(v.get('completed',''))+' / '+str(v.get('total',v.get('expected',''))))
            break

    def process_finished(self,code,*_):
        self.read_process();self.poll()
        if code and (not self.root or not (self.root/'state.json').is_file()):
            self.error.setText(join_text('\n', (self.log[-3:])) or ui('Процесс завершён без квитанции.'))
        if self.pidfile:
            self.pidfile.unlink(missing_ok=True);self.pidfile=None
        if self.launch_control:
            self.launch_control.unlink(missing_ok=True);self.launch_control=None
        if code==0:self.notify_numeric()

    def notify_numeric(self):
        root=self.root
        if not root or root in self.notified_numeric or not (root/'snapshot/snapshot.json').is_file():return
        callback=getattr(self.page,'datasetReady',None)
        if not callback:return
        self.notified_numeric.add(root)
        if self.page.root==self.source:self.page.refresh_query()
        QTimer.singleShot(0,lambda:callback(root))

    def action(self,intent):
        if self.root and (self.root/'request.json').is_file():
            from .analysis_dataset import control
            control(self.root,intent)
        else:
            self.requested=intent
            if self.launch_control:
                atomic_json(self.launch_control,dict(intent=intent))
        self.status.setText(ui('Запрошена ')+(ui('пауза') if intent=='PAUSE' else ui('отмена'))+ui(' · ждём безопасной точки.'))

    def poll(self):
        from .analysis_dataset import status
        if self.pidfile and self.pidfile.is_file() and self.pidfile.stat().st_size and self.root is None:
            self.root=Path(read(self.pidfile)['root'])
            if self.requested:self.action(self.requested)
        state=None
        if self.root and (self.root/'state.json').is_file():
            v=status(self.root);state=v['state']
            self.progress.setMaximum(max(1,v['expected']));self.progress.setValue(v['completed'])
            eta=v.get('phase_eta_seconds');rest=v.get('remaining_seconds')
            text=join_text(' · ', (filter(None,(STATES.get(state,state),PHASES.get(v['phase'],v['phase']),v.get('reason')))))
            if eta is not None and state=='RUNNING':text+=ui(' · оценка фазы ')+str(round(eta/60,1))+ui(' мин')
            if rest is not None and state=='RUNNING':text+=ui(' · бюджет ')+str(round(rest/60,1))+ui(' мин')
            self.status.setText(text)
            if v.get('error'):self.error.setText(v['error'])
        numeric=bool(self.root and (self.root/'snapshot/commit.json').is_file())
        published=bool(self.root and (self.root/'publication/commit.json').is_file())
        if state is None and numeric:
            self.status.setText(ui('Открыта сохранённая сводка.'))
        busy=self.working();confirmed=bool(self.qc and self.qc['state']=='QC_REVIEW_CONFIRMED')
        self.run.setEnabled(confirmed and not busy);self.attach.setEnabled(confirmed and not busy);self.attach_abc.setEnabled(confirmed and not busy)
        self.attach_supplement.setEnabled(confirmed and not busy)
        self.open.setEnabled(not busy);self.pause.setEnabled(busy or state=='RUNNING')
        self.cancel.setEnabled(busy or state in ('READY','INTERRUPTED','PAUSED','FAILED'))
        self.resume.setEnabled(not busy and state in ('READY','INTERRUPTED','PAUSED','FAILED') and bool(self.root and (self.root/'request.json').is_file()))
        self.extend.setEnabled(self.resume.isEnabled())
        self.html.setEnabled(published and self.report_task is None)
        self.pdf.setEnabled(published and self.report_task is None)
        self.article_report.setEnabled(numeric and self.report_task is None)
        self.experiment.setEnabled(numeric)
        if state=='COMPLETE' and not busy and published:self.notify_numeric()
        if numeric and self.content!=self.root:
            self.content=self.root;self.reset_query()
        if self.root and not numeric and (self.root/'request.json').is_file():
            count=self.progress.value()
            if (self.root,count)!=getattr(self,'pending_at',None):
                self.pending_at=(self.root,count);self.query()

    def open_existing(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Каталог сводки со snapshot и publication'))
        if folder:
            p=Path(folder)
            if (p/'publication.json').is_file():p=p.parent
            if (p/'latest-dataset.json').is_file():
                p=inside(p,read(p/'latest-dataset.json')['path']).parent.parent
            require((p/'snapshot/snapshot.json').is_file() or (p/'request.json').is_file(),
                    'DATASET_SNAPSHOT',ui('Выберите корень снимка или сохранённого расчёта.'))
            self.root=p;self.content=None;self.poll()

    def _background(self,fn,done,*,feedback=None):
        if self.task and self.task.isRunning():return False
        self.task=Task(fn,self);self.task.done.connect(done)
        self.task.failed.connect(lambda error:(feedback or self.error).setText(diagnostic(error)))
        self.task.finished.connect(self.after_task);self.task.start()
        return True

    def after_task(self):
        if getattr(self,'pending_query',False):
            self.pending_query=False;QTimer.singleShot(0,self.query)

    def reset_query(self,*_):
        self.page_index=0;self.query()

    def move_page(self,delta):
        self.page_index=max(0,self.page_index+delta);self.query()

    def query(self):
        self.revision+=1;epoch=self.revision
        if self.root is None:return
        filters={k:v.currentData() for k,v in self.boxes.items()};filters['search']=self.search.text().strip().casefold()
        root=self.root;table=self.table_select.currentData();page=self.page_index;numeric=self.content==root
        self.pending_query=not self._background(
            lambda:_query(root,table,filters,page) if numeric else _pending_rows(root,filters,page),
            lambda result:self.show_rows(result) if self.revision==epoch and self.root==root else None)

    def show_rows(self,data):
        self.current_rows=data['rows'];self.table.setRowCount(0);self.table.setRowCount(len(self.current_rows))
        fmt=lambda x:'—' if x is None else f'{x:.6g}' if type(x) is float else str(x)
        for i,r in enumerate(self.current_rows):
            current=self.boxes['count_rule'].currentData()
            keys=('value',current,'decision','id','component','delta','mean_delta_pp','ready')
            number_or_decision=next((r[k] for k in keys if k in r),None)
            values=(join_text(' / ', (filter(None,(r.get('scene_id'),NAMES.get(r.get('target'),r.get('target')))))),
                join_text(' · ', (filter(None,(r.get('kind') or r.get('metric_id') or r.get('domain') or r.get('decision_origin'),r.get('contrast'))))),
                number_or_decision,
                r.get('denominator',r.get('V',r.get('expected'))),r.get('state',r.get('P16')),r.get('reason',r.get('P16_reason')))
            for j,value in enumerate(values):
                cell=QTableWidgetItem(fmt(value));self.table.setItem(i,j,cell)
        self.previous.setEnabled(self.page_index>0);self.next.setEnabled(data['more'])
        if self.current_rows:self.table.selectRow(0)
        else:self.selection(-1)
        s=data['summary']
        if s:
            self.binding.setText(data['id'][:12]+' · '+str(s['scenes'])+
                ui(' сцен · ')+str(s['units'])+ui(' масок · ')+str(s['cohorts']['QC_SELECTED']['scenes'])+ui(' в составе QC'))

    def selection(self,row,*_):
        selected=self.current_rows[row] if 0<=row<len(self.current_rows) else {}
        self.detail.setPlainText(json.dumps(selected,ensure_ascii=False,indent=2) if selected else '')
        self.inspect.setEnabled(bool(self.source and (selected.get('object_key') or selected.get('unit_key') or selected.get('source_unit_key'))))

    def open_inspection(self):
        row=self.table.currentRow()
        if not self.inspect.isEnabled() or not 0<=row<len(self.current_rows):return
        chosen=self.current_rows[row]
        self.open_reference(chosen.get('unit_key') or chosen.get('source_unit_key'),
                            chosen.get('object_key'),self.root)

    def open_reference(self,unit_key,object_key,root,*,feedback=None):
        from .analysis_gui_reads import external
        from .analysis_dataset import read_snapshot
        from .analysis_plan_cache import verified_identity
        source=self.source
        if source is None:
            (feedback or self.error).setText(ui('Для просмотра масок откройте исходный Analysis этого снимка.'));return
        def load():
            _,snap=read_snapshot(root,verify=False)
            require(snap['source_plan_id']==verified_identity(source/'plan.json'),'DATASET_VIEWER_SOURCE',
                    ui('Для этой строки откройте исходный Analysis того же снимка.'))
            return external('inspection',root=str(source),object_key=object_key or None,unit_key=unit_key or None)
        self._background(load,self.page.show_inspector,feedback=feedback)

    def open_report(self,kind):
        from .analysis_dataset_report import read_publication
        root=self.root
        if root is None or self.report_task is not None:return
        button=self.html if kind=='HTML' else self.pdf
        caption=ui('Открыть HTML') if kind=='HTML' else ui('Открыть PDF')
        self.error.clear()
        button.setText(ui('Проверка файлов отчёта…'))
        self.html.setEnabled(False);self.pdf.setEnabled(False)
        def checked():
            bundle=read_publication(root)
            return root/'publication'/bundle[kind]
        def display(file):
            if self.root!=root:return
            if kind=='HTML':
                try:
                    view=ReportWindow(file,self,root)
                except ImportError:
                    require(QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))),'DATASET_OPEN',ui('Не удалось открыть HTML.'))
                else:
                    self.page.dialogs.append(view);view.show()
            else:
                try:
                    view=PdfWindow(file,self)
                except ImportError:
                    require(QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))),'DATASET_OPEN',ui('Не удалось открыть PDF.'))
                else:
                    self.page.dialogs.append(view);view.show()
        def failed(error):
            if self.root==root:self.error.setText(diagnostic(error))
        def finished():
            self.report_task=None
            button.setText(caption)
            report_task.deleteLater()
            self.poll()
        report_task=Task(checked,self)
        self.report_task=report_task
        report_task.done.connect(lambda file:self.guard(lambda:display(file)))
        report_task.failed.connect(failed)
        report_task.finished.connect(finished)
        report_task.start()

    def offer_experiment(self):
        callback=getattr(self.page,'datasetReady',None)
        if callback:
            require(self.root,'WAIT_VALID_SNAPSHOT',ui('Сначала рассчитайте сводку.'))
            scenario=getattr(self.scenarios,'root',None) if self.scenarios else None
            callback(self.root,scenarios=scenario);return
        route=self.page.window()
        require(self.root and hasattr(route,'open_experiment_manager'),
                'EXPERIMENT_REQUIRED',ui('Откройте менеджер эксперимента в COMPASS.'))
        route.open_experiment_manager()
        manager=route.experiment_manager_dialog
        if manager and not manager.root:
            manager.open_experiment()
        if manager and manager.root:
            dialog=manager.open_comparisons()
            if dialog:
                dialog.offer_dataset(self.root)

    def closeEvent(self,event):
        if self.scenarios and self.scenarios.working():
            self.scenarios.guard(lambda:self.scenarios.intent('PAUSE'));event.ignore();return
        if self._scenario_import and self._scenario_import.isRunning():event.ignore();return
        if self.scenarios and self.scenarios.reading():event.ignore();return
        if self.working():
            self.action('PAUSE');event.ignore();return
        if self.report_task or self.task and self.task.isRunning():event.ignore();return
        if self.scenarios:self.scenarios.stop_timers()
        self.clock.stop();self.debounce.stop();event.accept()


class ReportWindow(QDialog):
    """Offline HTML with the same physical inspector as the numeric table."""
    def __init__(self,file,parent,root,*,inspection_root=None):
        from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile,
                                             QWebEngineSettings, QWebEngineUrlRequestInterceptor)
        from PySide6.QtWebEngineWidgets import QWebEngineView
        import re
        super().__init__(parent);self.setWindowTitle(ui('COMPASS · Сводка датасета HTML'));self.resize(1430,850)
        if project_caption(parent):self.setWindowTitle(project_caption(parent)+' · HTML')
        self.setObjectName('dataset-html-window')
        root=Path(root).resolve();inspection_root=inspection_root or root
        report_pdf=Path(file).parent/'report.pdf'
        def show_pdf(page):
            try:
                window=PdfWindow(report_pdf,self,page=page)
            except ImportError:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(report_pdf)))
            except (OSError,RouteError) as error:
                self.setWindowTitle(diagnostic(error))
            else:
                parent.page.dialogs.append(window);window.show()
        class Offline(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self,info):
                url=info.requestUrl()
                if url.scheme() in ('data','blob'):return
                if not url.isLocalFile() or not Path(url.toLocalFile()).resolve().is_relative_to(root):
                    info.block(True)
        class Page(QWebEnginePage):
            def acceptNavigationRequest(self,url,kind,main):
                if main and url.isLocalFile():
                    path=Path(url.toLocalFile())
                    if path.is_relative_to(root/'inspect'):
                        keys=path.relative_to(root/'inspect').parts
                        if len(keys)==2 and re.fullmatch('[0-9a-f]{64}',keys[0]) and (
                                keys[1]=='unit' or re.fullmatch('[0-9a-f]{64}',keys[1])):
                            parent.open_reference(keys[0],None if keys[1]=='unit' else keys[1],inspection_root)
                        return False
                    if path==report_pdf:
                        match=re.fullmatch(r'page=([0-9]{1,7})',url.fragment())
                        QTimer.singleShot(0,lambda:show_pdf(int(match[1])-1 if match else 0))
                        return False
                return super().acceptNavigationRequest(url,kind,main)
        self.profile=QWebEngineProfile();self.interceptor=Offline(self.profile)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.profile.downloadRequested.connect(self.download)
        self.view=QWebEngineView(self);self.webpage=Page(self.profile,self.view)
        # Release the page's WebEngine adapter before destroying its profile.
        self.profile.setParent(self.webpage)
        self.view.setPage(self.webpage)
        self.view.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls,False)
        layout=QVBoxLayout(self);layout.addWidget(self.view)
        self.view.setUrl(QUrl.fromLocalFile(str(file)))
        fit_available(self,1430,850)
    def download(self,request):
        proposed=Path(request.downloadFileName()).name
        path,_=QFileDialog.getSaveFileName(self,ui('Сохранить точное приложение'),proposed)
        if path:
            p=Path(path);request.setDownloadDirectory(str(p.parent));request.setDownloadFileName(p.name);request.accept()


class PdfWindow(QDialog):
    def __init__(self,file,parent,*,page=0):
        from PySide6.QtPdf import QPdfDocument
        from PySide6.QtPdfWidgets import QPdfView
        super().__init__(parent)
        self.setWindowTitle(ui('COMPASS · Сводка датасета PDF'));self.resize(1150,850)
        if project_caption(parent):self.setWindowTitle(project_caption(parent)+' · PDF')
        self.setObjectName('dataset-pdf-window')
        fit_available(self,1150,850)
        self.document=QPdfDocument(self)
        require(self.document.load(str(file))==QPdfDocument.Error.None_,'DATASET_OPEN',ui('Не удалось прочитать PDF.'))
        self.view=QPdfView(self);self.view.setDocument(self.document)
        self.view.setPageMode(QPdfView.PageMode.MultiPage);self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        layout=QVBoxLayout(self);layout.addWidget(self.view)
        if page:
            index=max(0,min(page,self.document.pageCount()-1))
            QTimer.singleShot(0,lambda:self.view.pageNavigator().jump(index,QPointF()))
