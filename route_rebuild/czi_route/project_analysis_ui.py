"""D06 project-scoped QC → numerical offer → explicit experiment binding."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
import json

from PySide6.QtCore import QTimer, Qt, QThread, QProcess, Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QScrollArea
from .qt_text import QDialog, QLabel, QPushButton, QComboBox, QTabWidget, QWidget, QFileDialog, QTableWidget, QTableWidgetItem, QTextBrowser, QInputDialog

from . import experiment_comparison as E, project_analysis_workflow as W, project_analysis_handoff as H
from .analysis_contracts import read, require
from .adaptive_ui import Task
from .route_layout import fit_available


class ProjectAnalysisDialog(QDialog):
    summaryBound=Signal()

    def __init__(self, root, project_id, parent=None, *, source=None):
        super().__init__(parent)
        self.root=Path(root);self.pid=project_id;self.task=None;self.workref=None;self.reviewed=None;self.scenario_path=None;self.pending_offer=None
        self.pending_reload=False;self.pending_input=False;self.scheduled=0;self.close_pending=False
        self.close_timer=QTimer(self);self.close_timer.setSingleShot(True);self.close_timer.setInterval(100);self.close_timer.timeout.connect(self.close)
        self.setObjectName('project-analysis-workflow');self.resize(1280,880)
        self.member=None
        self.preferred_source=dict(kind='source',path=str(Path(source).resolve())) if source is not None else None
        self.setWindowTitle(ui('COMPASS · QC и сводка проекта'))
        layout=QVBoxLayout(self)
        self.context=QLabel(ui('Проверяется принадлежность проекта · UUID ')+self.pid)
        self.context.setWordWrap(True);self.context.setStyleSheet('font-size:17px;background:#e7f2ee;padding:8px')
        layout.addWidget(self.context)
        line=QHBoxLayout();layout.addLayout(line)
        self.inputs=QComboBox();self.inputs.setObjectName('projectAnalysisInput');line.addWidget(self.inputs,1)
        self.choose=QPushButton(ui('Полученный результат…'));line.addWidget(self.choose)
        self.refresh=QPushButton(ui('Обновить'));line.addWidget(self.refresh)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        from .analysis_ui import AnalysisPage
        self.page=AnalysisPage(parent=self);scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(self.page)
        self.tabs.addTab(scroll,ui('1 · QC и расчёт проекта'))
        # The experiment owns routing. Source Project is read-only; only this
        # addressed Analysis workspace is opened for writing.
        for name in ('workspace_button','add','return_folder','current','native','snapshot','synthetic','remove_source'):
            getattr(self.page,name).hide()
        self.page.start.clicked.disconnect();self.page.start.clicked.connect(self.prepare)
        self.page.start.setText(ui('Подготовить QC выбранного поколения'))
        self.page.start.setEnabled(True)
        self.page.datasetReady=self.dataset_ready
        pane=QWidget();self.tabs.addTab(pane,ui('2 · Численная сводка → эксперимент'));pv=QVBoxLayout(pane)
        note=QLabel(ui('Новая сводка сначала предлагается. Закреплённый результат и замороженные сравнения сохраняются. '
                    'HTML/PDF — представление; передаются точные численные таблицы и их контрольные суммы.'))
        note.setWordWrap(True);pv.addWidget(note)
        bar=QHBoxLayout();pv.addLayout(bar)
        self.numeric=QPushButton(ui('Выбрать готовую сводку…'));bar.addWidget(self.numeric)
        self.attach_scenarios=QPushButton(ui('Подключить сценарии…'));bar.addWidget(self.attach_scenarios);bar.addStretch()
        axes=QHBoxLayout();pv.addLayout(axes)
        self.cohort=QComboBox();self.domain=QComboBox();self.objects=QComboBox();self.depth=QComboBox();self.count=QComboBox()
        from .analysis_dataset_math import COHORTS,DOMAINS,FILTERS,DEPTHS,COUNTS
        from .analysis_dataset_ui import CAPTIONS
        for box,items,current in ((self.cohort,COHORTS,'QC_SELECTED'),(self.domain,DOMAINS,'CORE'),
                                 (self.objects,FILTERS,'ALL_IDS'),(self.depth,DEPTHS,'OBSERVED_CORE'),(self.count,COUNTS,'N_anchor')):
            for item in items:box.addItem(CAPTIONS.get(item,item),item)
            box.setCurrentIndex(box.findData(current));axes.addWidget(box)
        self.offers=QTableWidget(0,6);self.offers.setHorizontalHeaderLabels([ui('Сводка'),ui('Состав QC'),ui('Поколение'),ui('Сцены включены / все'),ui('Рецепт'),ui('Состояние')])
        self.offers.setEditTriggers(QTableWidget.NoEditTriggers);self.offers.setSelectionBehavior(QTableWidget.SelectRows)
        self.offers.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.offers.horizontalHeader().setSectionResizeMode(4,QHeaderView.Stretch);pv.addWidget(self.offers,1)
        actions=QHBoxLayout();pv.addLayout(actions)
        self.preview=QPushButton(ui('Проверить и показать изменения'));self.preview.setObjectName('analysisBindingPreview')
        self.bind=QPushButton(ui('Закрепить в эксперименте'));self.bind.setObjectName('analysisBind');self.bind.setEnabled(False)
        actions.addWidget(self.preview);actions.addWidget(self.bind);actions.addStretch()
        self.detail=QTextBrowser();pv.addWidget(self.detail,2)
        self.status=QLabel(ui('Выберите поколение масок или сохранённое рабочее место QC.'));self.status.setWordWrap(True);layout.addWidget(self.status)
        self.choose.clicked.connect(self.choose_source);self.refresh.clicked.connect(self.reload)
        self.inputs.currentIndexChanged.connect(self.activate_input);self.numeric.clicked.connect(self.choose_numeric)
        self.attach_scenarios.clicked.connect(self.choose_scenarios)
        self.preview.clicked.connect(self.preview_selected);self.bind.clicked.connect(self.bind_selected)
        self.offers.itemSelectionChanged.connect(self.reset_preview)
        self.page.reportRequested.connect(self.show_report)
        self.timer=QTimer(self);self.timer.timeout.connect(self.enforce_context);self.timer.start(1000)
        self.reload();fit_available(self,1280,880)

    def selection(self):
        return dict(cohort=self.cohort.currentData(),domain=self.domain.currentData(),filter=self.objects.currentData(),
                    depth=self.depth.currentData(),count_rule=self.count.currentData(),scenario_id=None)

    def failure(self,error):self.status.setText(diagnostic(error));self.status.setStyleSheet('color:#9b3026')

    def schedule(self,fn):
        self.scheduled+=1
        def deliver():
            self.scheduled-=1
            try:fn()
            except Exception as error:self.failure(error)
        QTimer.singleShot(0,deliver)

    def work(self,fn,done):
        if self.task:return
        self.status.setStyleSheet('');self.status.setText(ui('Проверяются файлы и закреплённые редакции…'))
        self.task=Task(fn,self);task=self.task
        def accept(value):
            try:done(value)
            except Exception as error:self.failure(error)
        task.done.connect(accept);task.failed.connect(self.failure)
        def finish():
            if self.task is task:self.task=None
            task.deleteLater();self.enforce_context()
            if self.pending_offer:
                path,scenarios=self.pending_offer;self.pending_offer=None
                self.schedule(lambda:self.offer_dataset(path,scenarios=scenarios))
            elif self.pending_reload:
                self.pending_reload=False;self.schedule(self.reload)
            elif self.pending_input:
                self.pending_input=False;self.schedule(self.activate_input)
        task.finished.connect(finish);task.start();self.enforce_context()

    def reload(self):
        if self.close_pending:self.pending_reload=False;return
        if self.task:self.pending_reload=True;return
        self.pending_reload=False
        old=self.preferred_source or self.inputs.currentData();pid=self.pid;root=self.root
        def read_index():
            from .experiment_read_process import execute
            return execute('ANALYSIS_INDEX',root,project_id=pid)
        def draw(data):
            ready,work,offers,state,member,title=data;self.state=state;self.member=member;self.pid=member['project_id']
            self.setWindowTitle('COMPASS · '+title+ui(' · QC и сводка проекта'))
            self.context.setText(title+' · biological ID '+member['biological_unit_id']+' · UUID '+self.pid)
            self.inputs.blockSignals(True);self.inputs.clear()
            for ref,value in work:
                self.inputs.addItem(ui('Рабочее пространство QC · ')+value['source_generation'][:12],dict(kind='workspace',ref=ref))
            for item in ready:
                self.inputs.addItem(item['label']+ui(' · {0}/{1}', (item['ready']), (item['units'])),dict(kind='source',path=item['path']))
            # Reopening QC restores the saved review before offering a fresh
            # intake. Listing a received generation must not hide that review.
            i=self.inputs.findData(old)
            self.inputs.setCurrentIndex(i if i>=0 else len(work)-1 if work else self.inputs.count()-1)
            self.preferred_source=None
            self.inputs.blockSignals(False)
            self.offer_rows=offers;self.offers.setRowCount(len(offers))
            for i,(ref,value) in enumerate(offers):
                bound=any(r.get('analysis_offer_id')==value['id'] for r in state['bindings'].get(self.pid,[]))
                row=[value['id'][:12],value['cohort_id'][:12],value['generation'][:12],
                     str(value['coverage']['included'])+' / '+str(value['coverage']['expected_scenes']),
                     join_text(' · ', (str(v) for v in value['selection'].values() if v is not None)),'BOUND' if bound else ui('Доступна; не закреплена')]
                for j,text in enumerate(row):self.offers.setItem(i,j,QTableWidgetItem(text))
            if offers:self.offers.selectRow(len(offers)-1)
            self.status.setText(ui('Поколений {0} · рабочих мест QC {1} · предложенных сводок {2}', (len(ready)), (len(work)), (len(offers))))
            self.schedule(self.activate_input)
        self.work(read_index,draw)

    def choose_source(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Полученное поколение PROJECT'),'','JSON (*.json)')
        if path:
            self.inputs.addItem(Path(path).name,dict(kind='source',path=path));self.inputs.setCurrentIndex(self.inputs.count()-1)

    def activate_input(self,*_):
        if self.close_pending:self.pending_input=False;return
        if self.task:self.pending_input=True;return
        self.pending_input=False
        if self.page.busy():return
        item=self.inputs.currentData()
        if not item:return
        if item['kind']=='workspace':
            from .experiment_read_process import execute
            self.work(lambda:execute('ANALYSIS_WORKSPACE',self.root,ref=item['ref']),lambda result:self.mount(*result))
        else:
            from .analysis_sources import resolve_segmentation
            path=item['path'];root=self.root;pid=self.pid
            def resolve():
                base,_,_=H.context(root,pid);original=base['projects'][pid]['directory']
                schema=read(path)['schema']
                result=resolve_segmentation(path,original_project=None if schema=='compass.analysis-input/1' else original)
                require(result['project_id']==pid,'ANALYSIS_PROJECT',ui('Выбран результат другого biological n.'))
                return result
            def done(value):
                self.page.sources=[value];self.page.update_sources();self.page.start.setEnabled(True)
                self.status.setText(ui('Выбран источник · ')+value['project_id']+' · '+str(len(value['units']))+ui(' единиц. Настройте профили и подготовьте QC.'))
            self.work(resolve,done)

    def prepare(self):
        if self.task:return
        item=self.inputs.currentData()
        if not item:return
        if item['kind']=='workspace':self.activate_input();return
        profiles=self.page.profiles;resources=self.page.resources();root=self.root;pid=self.pid
        def prepare():
            base,state,_=H.context(root,pid)
            return W.prepare(root,pid,item['path'],expected=E.revisions(base,state),profiles=profiles,resources=resources)
        self.work(prepare,lambda result:self.mount(result[0]))

    def mount(self,value,profiles=None):
        from .project import Project
        if self.page.workspace and str(self.page.workspace.directory)==value['directory']:
            self.page.refresh_runs(prefer=value['analysis_root'])
            self.status.setText(ui('Рабочее место открыто. Состав QC и численные сводки сохранены; сервер не требуется.'))
            return
        require(not self.page.busy() and not self.page.querying(),'ANALYSIS_RUNNING',ui('Дождитесь текущего чтения.'))
        if self.page.owned_workspace and self.page.workspace:self.page.workspace.close()
        self.page.workspace=None
        self.page.assign_workspace(Project(value['directory']),owned=True)
        self.workref=value;self.page.root=Path(value['analysis_root']);self.page.profiles=profiles or read(self.page.root/'plan.json')['profiles']
        self.page.project_analysis_title=self.member['label']+' · '+self.member['biological_unit_id']+' · '+value['source_generation'][:12]
        self.page.refresh_runs(prefer=value['analysis_root']);self.page.setup_group.setChecked(False)
        self.context.setText(self.member['label']+' · biological ID '+self.member['biological_unit_id']+' · UUID '+self.pid+
                             ui('\nПоколение ')+value['source_generation']+ui(' · AF488-QC только этого проекта'))
        confirmed=self.page.scene_review and self.page.scene_review['state']=='QC_REVIEW_CONFIRMED'
        self.status.setText(ui('Рабочее место восстановлено. Состав QC подтверждён; сохранённые сводки доступны.') if confirmed else
                            ui('Рабочее место восстановлено. До подтверждения очереди основная сводка недоступна.'))

    def enforce_context(self):
        busy=bool(self.close_pending or self.task or self.page.busy())
        self.inputs.setEnabled(not busy);self.choose.setEnabled(not busy);self.refresh.setEnabled(not busy)
        self.numeric.setEnabled(not busy);self.preview.setEnabled(not busy and bool(getattr(self,'offer_rows',[])))
        self.bind.setEnabled(not busy and bool(self.reviewed) and self.reviewed['state']=='READY_TO_BIND')
        # AnalysisPage periodically owns its own enablement; intake has no workspace yet.
        if not self.page.workspace:self.page.start.setEnabled(not busy and bool(self.page.sources))

    def choose_numeric(self):
        choices=[ui('Папка численной сводки'),ui('PDF с численным приложением'),ui('ZIP численных таблиц')]
        kind,ok=QInputDialog.getItem(self,ui('Открыть численную сводку'),ui('Источник:'),choices,0,False)
        if not ok:return
        if kind==choices[0]:path=QFileDialog.getExistingDirectory(self,ui('Готовая численная сводка этого проекта'))
        else:path,_=QFileDialog.getOpenFileName(self,ui('Сводка с проверяемыми числами'),'','PDF (*.pdf);;ZIP (*.zip)')
        if path:self.offer_dataset(Path(path))

    def choose_scenarios(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Готовые сценарии с тем же родителем Dataset'))
        if folder:
            self.scenario_path=folder;self.attach_scenarios.setText(ui('Сценарии · ')+Path(folder).name[:16])

    def dataset_ready(self,directory,*,scenarios=None):self.offer_dataset(directory,scenarios=scenarios)

    def offer_dataset(self,directory,*,scenarios=None):
        if self.task:
            self.pending_offer=(directory,scenarios);return
        chosen=self.selection();root=self.root;pid=self.pid;scenarios=scenarios or self.scenario_path
        def offer():
            base,state,_=H.context(root,pid)
            return H.offer_analysis(root,pid,directory,expected=E.revisions(base,state),selection=chosen,scenarios=scenarios)
        self.work(offer,
                  lambda _:self.schedule(self.reload))
        self.tabs.setCurrentIndex(1)

    def reset_preview(self):self.reviewed=None;self.bind.setEnabled(False);self.detail.clear()

    def selected_offer(self):
        i=self.offers.currentRow();require(0<=i<len(self.offer_rows),'ANALYSIS_OFFER',ui('Выберите численную сводку.'))
        return self.offer_rows[i][0]

    def preview_selected(self):
        try:
            ref=self.selected_offer()
            def done(value):
                self.reviewed=value
                c=value['coverage'];old=value['difference']['previous_binding']
                self.detail.setPlainText((ui('Уже закреплено') if value['state']=='BOUND' else ui('Готово к закреплению'))+
                    ui('\nСостав: ')+str(c['included'])+ui(' включено, ')+str(c['excluded'])+ui(' исключено, всего ')+str(c['expected_scenes'])+ui(' сцен.')+
                    ui('\nПринятых масок: ')+str(c.get('verified_units',c['units']))+ui(' из ')+str(c['units'])+
                    ui('. Неизвестные измерения сохраняют свои причины.')+
                    ui('\nПредыдущая привязка: ')+(old[:12] if old else ui('ещё нет'))+ui('. Прежняя версия и замороженные сравнения сохраняются.')+
                    ui('\n\nЧисленная сводка ')+value['offer_id']+ui('\nНаблюдение ')+value['observation_id']+
                    ui('\n\nТочные изменения состава, поколения и весов:\n')+
                    json.dumps(value['difference'],ensure_ascii=False,indent=2)+ui('\n\nЧисленные ссылки:\n')+
                    json.dumps(value['sources'],ensure_ascii=False,indent=2))
                self.status.setText(ui('Уже закреплено. Повторная привязка не нужна.') if value['state']=='BOUND' else
                                    ui('Проверьте состав, поколение и веса. Закрепление создаст новую версию; прежняя сохранится.'))
            self.work(lambda:H.preview_binding(self.root,ref),done)
        except Exception as error:self.failure(error)

    def bind_selected(self):
        try:
            ref=self.selected_offer();reviewed=self.reviewed
            require(reviewed,'COMPARISON_STALE',ui('Сначала проверьте изменения.'))
            def done(result):
                self.status.setText(ui('Сводка закреплена: ')+result[0]);self.reviewed=None
                self.summaryBound.emit()
                self.schedule(self.reload)
            self.work(lambda:H.bind_analysis(self.root,ref,reviewed),done)
        except Exception as error:self.failure(error)

    def show_report(self,file):
        from .analysis_dataset_ui import ReportWindow
        source=Path(file);numeric=source if source.name=='report.json' else source.parent/'report.json'
        html=source.parent/'report.html' if source.name=='report.json' else source
        dialog=ReportWindow(html if html.is_file() else source,self,source.parent)
        if numeric.is_file():
            from .analysis_maria_transfer_ui import MariaTransferDialog
            handoff=QPushButton(ui('Передать в MARIA…'),dialog);handoff.setObjectName('aq03FromProjectReport')
            def transfer():
                editor=MariaTransferDialog(dialog,report_path=numeric);editor.exec();editor.deleteLater()
            handoff.clicked.connect(transfer);dialog.layout().insertWidget(0,handoff)
        self.page.dialogs.append(dialog);dialog.show()

    def closeEvent(self,event):
        self.close_pending=True;self.pending_reload=False;self.pending_input=False
        if self.task or self.scheduled or not self.page.shutdown_ready():
            self.status.setText(ui('Ожидается безопасная пауза и завершение чтения…'));self.close_timer.start();event.ignore();return
        self.close_timer.stop();self.timer.stop();event.accept()
        # QDialog.closeEvent calls virtual reject(). Our Escape guard routes
        # reject through close(), so finish with the base rejection directly.
        super().reject()

    def reject(self):self.close()

    def busy(self):
        return bool(self.task or self.scheduled or self.pending_offer or self.pending_reload or self.pending_input
                    or self.page.busy() or self.page.querying()
                    or any(t.isRunning() for t in self.findChildren(QThread))
                    or any(p.state()!=QProcess.NotRunning for p in self.findChildren(QProcess)))
