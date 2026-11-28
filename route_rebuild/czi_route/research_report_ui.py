"""S14 T55: owned, read-only research report builder and typed view queries."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
import base64,copy,json,tempfile,urllib.parse
from pathlib import Path
from PySide6.QtCore import Qt,QTimer,QStandardPaths,QUrl,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from PySide6 import QtWidgets
from .qt_text import QDialog, QLabel, QPushButton, QComboBox, QLineEdit, QFileDialog, QTableWidgetItem, QTabWidget, QPlainTextEdit, QWidget, QProgressBar
from .core import RouteError,atomic_bytes,atomic_json,file_hash
from .artifact_paths import protect_destination
from .grouped_ui import ArtifactTask
from .experiment_ui import table
from . import research_report as api,research_report_data as dataset
from .research_report_view import figure,compact_labels,MEASURES,LABELS,TARGET_NAMES
from .report_render import js_asset,safe_json

COLUMN_LABELS={'scenario_id':ui('Сценарий'),'project_id':ui('Проект'),'design_cell_id':ui('Ячейка'),'target':ui('Канал'),'metric':ui('Метрика'),'measure':ui('Показатель'),
 'value':ui('Значение'),'base':'Base','frozen':'Frozen','delta':'Δ AP','status':ui('Состояние'),'reason':ui('Причина'),
 'arm':ui('Вариант'),'role':ui('Роль fit'),'novelty_class':ui('Происхождение'),'test_use_history':ui('История теста'),'checkpoint_sha256':'Checkpoint',
 'numeric_projects':ui('Рассчитано проектов'),'expected_projects':ui('Ожидалось проектов'),'numeric_sources':ui('Источников рассчитано'),
 'expected_sources':ui('Источников ожидалось'),'unit':ui('Единица'),'source_id':ui('Источник'),'TRAIN_sources':ui('TRAIN источники'),'CHECK_sources':ui('CHECK источники'),
 'training_state':ui('Обучение'),'actual_training_trajectories':ui('Завершено траекторий'),'planned_training_trajectories':ui('План траекторий'),'bin':ui('Страта'),
 'training_range':ui('Диапазон TRAIN'),'training_values':ui('Значения TRAIN'),'N_GT':ui('GT объектов'),'N_pred':ui('Предсказано объектов')}

DISPLAY_LABELS={'UNAVAILABLE':ui('Недоступно'),'NOT_RUN':ui('Не выполнялось'),'UNKNOWN':ui('Неизвестно'),'UNDEFINED':ui('Не определено'),
 'MEASURED_SYN_ONLY':ui('Рассчитано · SYN'),'SYN_COMPLETE':ui('SYN: состав покрыт'),'SYN_METADATA':ui('Метаданные · SYN'),
 'PARTIAL':ui('Частично'),'GT_EMPTY':ui('GT пуста'),'EMPTY_DENOMINATOR':ui('Пустой знаменатель'),
 'SEEN_LOCAL':ui('Участвовал в обучении/настройке'),'REUSED_DEVELOPMENT_TEST':ui('Повторно использованный тест'),
 'UNKNOWN_OR_CONTAMINATED':ui('Происхождение не подтверждено'),'SYN_REUSED_TEST_DATA':ui('SYN: тест использован повторно'),
 'OUTER_MODEL_UNAVAILABLE':ui('Нет сохранённой внешней модели для этого сценария'),
 'EXACT_TEST_NOT_ATTACHED':ui('Точный тест этой модели не подключён'),'COMMON_C_NOT_REGISTERED':ui('Общий C не зарегистрирован'),
 'NO_PAIRED_BASE_PREDICTIONS':ui('Нет парного предсказания base'),'NO_CHECK_GT':ui('Нет CHECK GT'),
 'CHECK_SUPPORT_UNKNOWN':ui('Поддержка CHECK неизвестна'),'INCOMPLETE_EXPECTED_PROJECT_COVERAGE':ui('Ожидаемый состав проектов неполон'),
 'FROZEN_WINDOW_RATING_UNAVAILABLE':ui('Не сохранён исходный рейтинг окна'),
 'TRAIN_SIZE_CUTPOINT_REFERENCE_UNAVAILABLE':ui('Нет замороженных TRAIN-порогов размера'),
 'QUALIFIED_RAW_GT_CONTRAST_REFERENCE_UNAVAILABLE':ui('Нет квалифицированного raw GT эталона контраста'),
 'FROZEN_DEPTH_ANCHOR_BINS_UNAVAILABLE':ui('Не зарегистрированы глубинные интервалы и anchors'),
 'QUALIFIED_GUARD_OR_MATCHED_MEASUREMENT_SUPPORT_UNAVAILABLE':ui('Нет квалифицированной общей поддержки guard / matched-измерений'),
 'DESCRIPTOR_OR_TRAIN_RANGE_UNREGISTERED':ui('Характеристика или её TRAIN-диапазон не зарегистрированы'),
 'ACTUAL_FIT_LINEAGE_NOT_ATTACHED':ui('Фактическое происхождение fit не подключено'),
 'DECLARED_MODEL_METADATA_ONLY_NOT_LOADED':ui('Только регистрация; веса не загружены'),
 'NO_VERIFIED_CHECK_PREDICTIONS':ui('Нет проверенных CHECK-предсказаний'),
 'FROZEN_LINEAGE_SYN':ui('Сохранённое происхождение · SYN'),'PLANNED_MEMBERSHIP_ONLY':ui('Только запланированный состав')}


def gui_figure(data,id,**kwargs):
    """Display-only labels; frozen renderer/HTML/tables remain byte-compatible."""
    if id not in ('E27','E28','E29','E30'):kwargs['mode']=dataset.EXACT if id=='E22' else dataset.PROCEDURE
    result=compact_labels(copy.deepcopy(figure(data,id,**kwargs)))
    if result['empty_reason']:
        for code,label in sorted(DISPLAY_LABELS.items(),key=lambda item:len(item[0]),reverse=True):result['empty_reason']=result['empty_reason'].replace(code,label)
    result['layout']['annotations'].append(dict(text='Frozen report '+data['id'][:8]+' · GUI display/1',xref='paper',yref='paper',x=1,y=1.12,xanchor='right',showarrow=False,font=dict(size=10,color='#657386')))
    return result


def save_view_image(target,content,figure,data):
    target=Path(target).resolve();meta=target.with_suffix(target.suffix+'.json')
    protect_destination(target);protect_destination(meta)
    if target.exists() or meta.exists():raise RouteError('RESEARCH_REPORT_EXPORT_EXISTS',ui('Выберите новое имя изображения и его манифеста.'))
    atomic_bytes(target,content)
    atomic_json(meta,dict(schema='czi-route.research-figure-export/1',file=target.name,sha256=file_hash(target),
        report_id=data['id'],source_bindings=data['bindings'],figure_key=figure['figure_key'],scope=figure['scope'],display_profile='T55_GUI_DISPLAY_1',
        view_profile=data.get('view_profile'),scientific_qualified=False,new_ML=0))
    return meta


class ResearchReportDialog(QDialog):
    busyChanged=Signal(bool)
    def __init__(self,source=None,parent=None):
        super().__init__(parent);self.setWindowTitle(ui('Отчёт исследования · T55 · E21–E31'));self.resize(1500,1000)
        self.plan_root=self.snapshot_root=self.output=self.release=None;self.evaluations={};self.data=None
        self.busy=False;self.task=None;self.close_pending=False;self.plot_ready=False;self.image_exporting=False;self.check_pending=False
        self.cache=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-T55'
        self.plot_temp=tempfile.TemporaryDirectory(prefix='czi-t55-view-');self.current_figure=None
        layout=QVBoxLayout(self)
        note=QLabel(ui('Отдельное исследование: происхождение, перенос и покрытие. Просмотр не обучает и не применяет модели. '
            'SYN/метаданные не подтверждают научную готовность общего C или CHECK.'));note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();self.choose_source=QPushButton(ui('План / frozen T53 / T54…'));self.procedure=QPushButton(ui('Подключить процедуру T54…'));self.exact=QPushButton(ui('Подключить checkpoint T54…'));self.open=QPushButton(ui('Открыть отчёт / ZIP…'))
        for w in (self.choose_source,self.procedure,self.exact,self.open):row.addWidget(w)
        layout.addLayout(row);self.sources=QLabel(ui('Источник пока не выбран. Можно построить отчёт плана без GT.'));self.sources.setWordWrap(True);self.sources.setTextFormat(Qt.PlainText);layout.addWidget(self.sources)
        row=QHBoxLayout();self.title=QLineEdit(ui('Отчёт исследования'));self.choose_output=QPushButton(ui('Каталог отчётов…'));self.create=QPushButton(ui('Сохранить новое поколение'));self.export=QPushButton(ui('Экспорт ZIP…'));self.new=QPushButton(ui('Новая версия'))
        row.addWidget(self.title,2)
        for w in (self.choose_output,self.create,self.export,self.new):row.addWidget(w)
        layout.addLayout(row)
        self.summary=QLabel(ui('Нет отчёта · численные результаты не имитируются.'));self.summary.setWordWrap(True);self.summary.setStyleSheet('background:#e5edf8;padding:10px');layout.addWidget(self.summary)
        self.action=QLabel('');self.action.setWordWrap(True);self.action.setTextFormat(Qt.PlainText);layout.addWidget(self.action)
        self.progress=QProgressBar();self.progress.setRange(0,0);self.progress.hide();layout.addWidget(self.progress)
        row=QHBoxLayout();self.view_choice=QComboBox();self.target_choice=QComboBox();self.metric_choice=QComboBox();self.mode_choice=QComboBox();self.measure_choice=QComboBox()
        for id,spec in [(v['id'],v) for v in dataset.specification()]:self.view_choice.addItem(id+' · '+spec['title_ru'],id)
        for key,label in TARGET_NAMES.items():self.target_choice.addItem(label,key)
        self.target_choice.addItem(ui('Все каналы · E31'),dataset.ALL_TARGETS);self.target_choice.model().item(3).setEnabled(False)
        self.metric_choice.addItems(['AP50','AP75']);self.mode_choice.addItem(ui('Процедура'),dataset.PROCEDURE);self.mode_choice.addItem(ui('Точный checkpoint'),dataset.EXACT)
        row.addWidget(self.view_choice,3);row.addWidget(self.target_choice);row.addWidget(self.metric_choice);row.addWidget(self.mode_choice);row.addWidget(self.measure_choice,1);layout.addLayout(row)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self._init_browser();self.tabs.addTab(self.browser,ui('Представление'))
        page=QWidget();v=QVBoxLayout(page);self.search=QLineEdit();self.search.setPlaceholderText(ui('Фильтр таблицы: проект, состояние, причина'));v.addWidget(self.search)
        self.count=QLabel('');self.count.setWordWrap(True);v.addWidget(self.count);self.matrix=table([]);v.addWidget(self.matrix,1);self.tabs.addTab(page,ui('Все строки и покрытие'))
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.tabs.addTab(self.detail,ui('Происхождение строки'))
        self.summary_detail=QPlainTextEdit();self.summary_detail.setReadOnly(True);self.tabs.addTab(self.summary_detail,ui('Сводки и ограничения'))
        row=QHBoxLayout();self.image_format=QComboBox();self.image_format.addItems(['SVG','PNG']);self.save_image=QPushButton(ui('Сохранить выбранный вид…'));self.primary=QPushButton(ui('Основной эксперимент · E01–E20'));self.compare=QPushButton(ui('Сверить ревизию источника…'));row.addWidget(self.image_format);row.addWidget(self.save_image);row.addWidget(self.compare);row.addStretch();row.addWidget(self.primary);layout.addLayout(row)
        self.choose_source.clicked.connect(self.load_source_dialog);self.open.clicked.connect(self.load_report_dialog)
        self.procedure.clicked.connect(lambda:self.attach_dialog(dataset.PROCEDURE));self.exact.clicked.connect(lambda:self.attach_dialog(dataset.EXACT))
        self.choose_output.clicked.connect(self.select_output);self.create.clicked.connect(self.create_report);self.export.clicked.connect(self.save_zip);self.new.clicked.connect(self.new_report)
        self.view_choice.currentIndexChanged.connect(lambda:self.render(True))
        for w in (self.target_choice,self.metric_choice,self.mode_choice,self.measure_choice):w.currentIndexChanged.connect(lambda:self.render(False))
        self.search.textChanged.connect(self.populate_table);self.matrix.currentCellChanged.connect(self.select_row)
        self.save_image.clicked.connect(self.export_image);self.primary.clicked.connect(self.show_primary)
        self.compare.clicked.connect(self.compare_source)
        # Return in a selector must not activate an unrelated source/build button.
        for button in self.findChildren(QtWidgets.QPushButton):button.setAutoDefault(False);button.setDefault(False)
        self.update_buttons()
        if source is not None:self.load_input(source)

    def _init_browser(self):
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEnginePage,QWebEngineProfile,QWebEngineUrlRequestInterceptor
        class Guard(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self,request):
                if request.requestUrl().scheme() not in ('file','about','data','blob'):request.block(True)
        class Page(QWebEnginePage):
            def acceptNavigationRequest(self,url,kind,is_main):return url.scheme() in ('file','about','data','blob')
            def javaScriptConsoleMessage(self,level,message,line,source):
                if 'error' in str(level).lower():print('T55_BROWSER_ERROR',message,flush=True)
        self.browser=QWebEngineView(self);self.profile=QWebEngineProfile(self);self.page=Page(self.profile,self.browser);self.guard=Guard(self)
        self.profile.setUrlRequestInterceptor(self.guard);self.browser.setPage(self.page)
        self.render_timer=QTimer(self);self.render_timer.setInterval(150);self.render_timer.timeout.connect(self.check_plot_ready)
        self.browser.loadFinished.connect(lambda ok:self.render_timer.start() if ok else None)
        self.finished.connect(self.browser.stop);self.finished.connect(self.page.deleteLater);self.finished.connect(self.profile.deleteLater)

    def check_plot_ready(self):
        if self.check_pending:return
        self.check_pending=True
        def answer(value):
            self.check_pending=False
            try:value=json.loads(value) if isinstance(value,str) else {}
            except ValueError:value={}
            if value.get('ready') and self.current_figure is not None and value.get('key')==self.current_figure['figure_key']:
                self.plot_ready=True;self.render_timer.stop();self.update_buttons()
        self.page.runJavaScript('JSON.stringify({ready:window.reportReady||false,key:window.figureKey||null})',answer)

    def artifact(self,fn,accept):
        if self.busy:return
        previous_figure=self.current_figure;previous_ready=self.plot_ready
        self.busy=True;self.plot_ready=False;self.progress.show();self.action.setText(ui('Проверка источников / построение отчёта; обучение и применение моделей не выполняются…'));self.busyChanged.emit(True);self.update_buttons()
        task=ArtifactTask(fn,self);self.task=task
        def done():
            self.task=None;self.busy=False;self.progress.hide();self.busyChanged.emit(False)
            if task.error:self.failed(task.error)
            else:
                self.action.clear()
                try:accept(task.value)
                except Exception as error:self.failed(error)
            if self.current_figure is previous_figure:self.plot_ready=previous_ready
            task.deleteLater();self.update_buttons()
            if self.close_pending:self.close()
        task.finished.connect(done);task.start()

    def failed(self,error):self.action.setText(ui('Операция не выполнена · ')+getattr(error,'code',type(error).__name__)+' · '+diagnostic(error));self.update_buttons()

    def update_buttons(self):
        idle=not self.busy and not self.image_exporting
        for w in (self.choose_source,self.open):w.setEnabled(idle)
        for w in (self.procedure,self.exact,self.choose_output,self.new):w.setEnabled(idle and self.plan_root is not None)
        self.create.setEnabled(idle and self.data is not None and self.output is not None and self.release is None)
        self.title.setEnabled(idle and self.release is None)
        self.export.setEnabled(idle and self.release is not None)
        self.compare.setEnabled(idle and self.release is not None)
        self.primary.setEnabled(idle and self.plan_root is not None)
        self.save_image.setEnabled(idle and self.plot_ready and self.current_figure is not None and bool(self.current_figure['data']))
        for w in (self.view_choice,self.target_choice,self.metric_choice,self.mode_choice,self.measure_choice,self.search):w.setEnabled(idle and self.data is not None)
        if self.data is not None:
            id=self.view_choice.currentData();self.target_choice.setEnabled(idle and id!='E31');self.metric_choice.setEnabled(idle and id in ('E22','E23','E24','E25','E26','E27'))
            self.mode_choice.setEnabled(idle and id in ('E27','E28','E29','E30'));self.measure_choice.setEnabled(idle and id in MEASURES)

    def load_source_dialog(self):
        name,_=QFileDialog.getOpenFileName(self,ui('План / frozen T53 / готовый T54'),'',ui('JSON или ZIP (*.json *.zip)'))
        if name:self.load_input(name)

    def load_input(self,name):
        title=self.title.text()
        def load():
            result=api.resolve_input(name,self.cache)
            if result['kind']=='REPORT':return result,None
            evals={result['mode']:result['root']} if result['kind']=='EVALUATION' else {}
            return result,api.preview(result['plan'],result['snapshot'],evals,title=title)
        def accept(value):
            source,data=value
            if source['kind']=='REPORT':self.accept_report((source['root'],source['data']));return
            self.plan_root,self.snapshot_root=source['plan'],source['snapshot'];self.evaluations={source['mode']:source['root']} if source['kind']=='EVALUATION' else {}
            self.release=None;self.data=data;self.render(True)
        self.artifact(load,accept)

    def load_report_dialog(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Открыть отчёт T55'),'',ui('Отчёт T55 (manifest.json *.zip)'))
        if name:
            def load():
                source=api.resolve_input(name,self.cache)
                if source['kind']!='REPORT':raise RouteError('RESEARCH_REPORT_INPUT_TYPE',ui('Здесь нужен опубликованный отчёт T55; для T54 используйте подключение источника.'))
                return source['root'],source['data']
            self.artifact(load,self.accept_report)

    def attach_dialog(self,mode):
        name,_=QFileDialog.getOpenFileName(self,ui('Подключить готовый результат: ')+mode,'',ui('Результат T54 (*.json *.zip)'))
        if not name:return
        plan,snapshot,previous=self.plan_root,self.snapshot_root,dict(self.evaluations);title=self.title.text()
        def load():
            source=api.resolve_input(name,self.cache)
            if source['kind']!='EVALUATION' or source['mode']!=mode:raise RouteError('RESEARCH_REPORT_KIND',ui('Выбран другой тип результата; прежние источники сохранены.'))
            evaluations=dict(previous);evaluations[mode]=source['root'];models=snapshot or source['snapshot']
            return models,evaluations,api.preview(plan,models,evaluations,title=title)
        def accept(value):self.snapshot_root,self.evaluations,self.data=value;self.release=None;self.render(True)
        self.artifact(load,accept)

    def accept_report(self,value):
        root,data=value;self.release=Path(root);self.data=data;self.plan_root=self.release/'bound/plan'
        self.snapshot_root=self.release/'bound/models' if data['bindings']['models_manifest_sha256'] else None
        self.evaluations={mode:self.release/'bound'/('procedure' if mode==dataset.PROCEDURE else 'exact') for mode in data['bindings']['evaluations']}
        self.title.setText(data['title']);self.render(True)

    def select_output(self):
        name=QFileDialog.getExistingDirectory(self,ui('Отдельный каталог новых отчётов исследования'))
        if name:self.output=Path(name);self.choose_output.setText(ui('Каталог: ')+self.output.name);self.update_buttons()

    def create_report(self):
        if not self.create.isEnabled():return
        plan,snapshot,evals,output,title=self.plan_root,self.snapshot_root,dict(self.evaluations),self.output,self.title.text()
        def create():
            root=api.create_report(plan,output,snapshot_root=snapshot,evaluations=evals,title=title);return root,api.validate_report(root)
        self.artifact(create,self.accept_report)

    def new_report(self):
        if self.plan_root is None:return
        plan,snapshot,evals,title=self.plan_root,self.snapshot_root,dict(self.evaluations),self.title.text()
        def accept(data):self.release=None;self.data=data;self.action.clear();self.render(False)
        self.artifact(lambda:api.preview(plan,snapshot,evals,title=title),accept)

    def save_zip(self):
        if self.release is None:return
        name,_=QFileDialog.getSaveFileName(self,ui('Экспорт отчёта T55'),'research-report.zip','ZIP (*.zip)')
        if name:
            root=self.release
            self.artifact(lambda:api.export_report(root,name),lambda v:self.action.setText(ui('ZIP сохранён · ')+v['path']+' · SHA256 '+v['sha256']))

    def render(self,reset=False):
        if self.data is None:return
        self.showing_primary=False;self.primary.setText(ui('Основной эксперимент · E01–E20'))
        id=self.view_choice.currentData()
        all_scope=self.data.get('view_profile')==dataset.VIEW_PROFILE and id=='E31'
        self.target_choice.model().item(3).setEnabled(all_scope)
        self.target_choice.blockSignals(True)
        if all_scope:self.target_choice.setCurrentIndex(3)
        elif self.target_choice.currentData()==dataset.ALL_TARGETS:self.target_choice.setCurrentIndex(0)
        self.target_choice.blockSignals(False)
        if id not in ('E22','E23','E24','E25','E26','E27'):
            self.metric_choice.blockSignals(True);self.metric_choice.setCurrentText('AP50');self.metric_choice.blockSignals(False)
        if id not in ('E27','E28','E29','E30'):
            self.mode_choice.blockSignals(True);self.mode_choice.setCurrentIndex(1 if id=='E22' else 0);self.mode_choice.blockSignals(False)
        if reset:
            self.measure_choice.blockSignals(True);self.measure_choice.clear()
            for key in MEASURES.get(id,[]):self.measure_choice.addItem(LABELS.get(key,key),key)
            self.measure_choice.blockSignals(False)
        target=self.target_choice.currentData();metric=self.metric_choice.currentText();mode=self.mode_choice.currentData();measure=self.measure_choice.currentData()
        self.current_figure=gui_figure(self.data,id,target=target,metric=metric,mode=mode,measure=measure);self.plot_ready=False
        f=self.current_figure
        html='<!doctype html><meta charset="utf-8"><style>body{font:15px sans-serif;color:#25384b;margin:12px}#plot{height:650px}.note{background:#fff0d0;padding:12px}p{overflow-wrap:anywhere}</style><h3>'+id+' · '+self.data['charts'][list(dataset.HANDLERS).index(id)]['specification']['title_ru']+'</h3><p class="note" id="caption"></p><div id="plot"></div><p id="empty"></p><script>'+js_asset()+'</script><script>const FIG='+safe_json(f)+''';window.figureKey=FIG.figure_key;document.getElementById('caption').textContent=FIG.caption;if(FIG.empty_reason){document.getElementById('empty').textContent=FIG.empty_reason;document.getElementById('plot').hidden=true;window.reportReady=true}else{Plotly.newPlot('plot',FIG.data,FIG.layout,FIG.config).then(()=>window.reportReady=true)};</script>'''
        path=Path(self.plot_temp.name)/'view.html';atomic_bytes(path,html.encode());self.browser.load(QUrl.fromLocalFile(str(path)))
        c=self.data['coverage'];self.sources.setText('P19 '+self.data['plan_id']+' · T54: '+(join_text(', ', (self.evaluations)) or ui('не подключён'))+' · '+(ui('Готовый отчёт ')+self.data['id'] if self.release else ui('Предварительный просмотр; поколение не сохранено')))
        if self.release and self.data.get('view_profile')!=dataset.VIEW_PROFILE:
            self.sources.setText(self.sources.text()+ui(' · Архивное представление. «Новая версия» обновит подписи и области графиков, сохранив прежний отчёт.'))
        self.summary.setText(ui('Процедура {0}/72 · точный checkpoint {1}/', (c['numeric_procedure_projects']), (c['exact_numeric_projects']))+str(c['exact_expected_projects'] if c['exact_expected_projects'] is not None else ui('не подключён'))+ui(' · уникальных checkpoints {0} · траекторий завершено {1}/126 планируемых · CHECK закрыт', (c['existing_checkpoints_unique']), (c['actual_training_trajectories'])))
        self.summary_detail.setPlainText(json.dumps(dict(coverage=c,summaries=self.data['summaries'],limits=self.data['limits'],source_bindings=self.data['bindings'],execution=self.data['execution']),ensure_ascii=False,indent=2))
        self.populate_table();self.update_buttons()

    def populate_table(self):
        if self.data is None:return
        id=self.view_choice.currentData();q=dataset.query_view(self.data,id,target=self.target_choice.currentData(),metric=self.metric_choice.currentText(),mode=self.mode_choice.currentData(),measure=self.measure_choice.currentData(),query=self.search.text())
        self.visible_rows=q['rows'];columns=[k for k in ('scenario_id','design_cell_id','project_id','role','arm','metric','measure','bin','base','frozen','value','unit','status','reason','novelty_class','test_use_history','numeric_projects','expected_projects','actual_training_trajectories','planned_training_trajectories','training_state','source_id','expected_sources','N_GT','N_pred','training_range') if any(k in r for r in q['rows'])]
        self.matrix.setColumnCount(len(columns));self.matrix.setHorizontalHeaderLabels([COLUMN_LABELS.get(k,k) for k in columns]);self.matrix.setRowCount(min(250,len(q['rows'])))
        for i,row in enumerate(q['rows'][:250]):
            for j,key in enumerate(columns):
                v=row.get(key);text='—' if v is None else json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else DISPLAY_LABELS.get(str(v),str(v))
                self.matrix.setItem(i,j,QTableWidgetItem(text))
        self.count.setText(ui('{0}/{1} строк; первые250 показаны, все строки сохранены в CSV/JSON. Фильтр таблицы не меняет frozen график или знаменатели.', (q['filtered_rows']), (q['expected_rows'])))
        self.detail.clear()

    def select_row(self,row,*_):
        if 0<=row<len(getattr(self,'visible_rows',[])):
            value=self.visible_rows[row];refs={k:self.data['provenance'][k] for k in value['provenance_refs']}
            self.detail.setPlainText(json.dumps(dict(row=value,provenance=refs),ensure_ascii=False,indent=2))

    def export_image(self):
        if not self.save_image.isEnabled():return
        format=self.image_format.currentText().lower();f=self.current_figure;name,_=QFileDialog.getSaveFileName(self,ui('Сохранить выбранный frozen вид'),f['id']+'-'+f['scope']['target']+'-'+f['scope']['metric']+'.'+format,format.upper()+' (*.'+format+')')
        if not name:return
        target=Path(name).resolve()
        try:
            protect_destination(target)
            if target.exists():raise RouteError('RESEARCH_REPORT_EXPORT_EXISTS',ui('Выберите новое имя.'))
        except Exception as error:self.failed(error);return
        self.image_exporting=True;self.busyChanged.emit(True);self.update_buttons()
        def done(value):
            self.image_exporting=False
            try:
                if not value:raise RouteError('RESEARCH_REPORT_RENDER',ui('Вид ещё не отрисован; повторите сохранение после загрузки.'))
                header,raw=value.split(',',1);content=base64.b64decode(raw) if ';base64' in header else urllib.parse.unquote_to_bytes(raw)
                save_view_image(target,content,f,self.data);self.action.setText(ui('Вид и манифест происхождения сохранены · ')+str(target)+' · SHA256 '+file_hash(target))
            except Exception as error:self.failed(error)
            self.busyChanged.emit(False);self.update_buttons()
            if self.close_pending:self.close()
        self.page.runJavaScript("window.T55image=null;if(window.figureKey==="+json.dumps(f['figure_key'])+"){Plotly.toImage('plot',{format:"+json.dumps(format)+",width:1200,height:700}).then(v=>window.T55image=v)};undefined")
        tries=[0];timer=QTimer(self);timer.setInterval(150)
        def poll():
            tries[0]+=1
            def answer(value):
                if value or tries[0]>100:timer.stop();timer.deleteLater();done(value)
            self.page.runJavaScript('window.T55image||null',answer)
        timer.timeout.connect(poll);timer.start()

    def show_primary(self):
        if self.plan_root is None:return
        if getattr(self,'showing_primary',False):self.render(False);return
        self.showing_primary=True;self.primary.setText(ui('← Вернуться к исследованию E21–E31'))
        path=self.plan_root/'bound_experiment/experiment_report.html';self.browser.load(QUrl.fromLocalFile(str(path)));self.current_figure=None;self.plot_ready=False;self.tabs.setCurrentIndex(0);self.update_buttons()

    def compare_source(self):
        if self.release is None:return
        name,_=QFileDialog.getOpenFileName(self,ui('Сверить один текущий P19/T53/T54 источник'),'',ui('JSON или ZIP (*.json *.zip)'))
        if name:
            root=self.release
            def accept(value):
                self.last_source_comparison=value
                self.action.setText((ui('Исторический снимок: источник имеет другую ревизию. Прежний отчёт сохранён. ') if value['state']=='STALE_INPUT_REVISION' else ui('Выбранный источник совпадает со frozen ревизией. '))+value['input']+ui(' · остальные источники не сверялись.'))
                self.detail.setPlainText(json.dumps(value,ensure_ascii=False,indent=2))
            self.artifact(lambda:api.compare_source(root,name,self.cache),accept)

    def closeEvent(self,event):
        if self.busy or self.image_exporting:
            self.close_pending=True;self.action.setText(ui('Дождитесь завершения записи; исходные снимки сохраняются.'));event.ignore();return
        self.render_timer.stop();self.browser.stop();self.plot_temp.cleanup();super().closeEvent(event)
