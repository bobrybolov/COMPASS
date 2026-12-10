"""Page11 Analysis snapshot, offline ZIP and point -> physical inspector."""

from .ui_language import application_language
from .ui_text import ui, diagnostic
import json,time
from pathlib import Path
from PySide6.QtCore import Signal,QUrl,QStandardPaths,QTimer,Qt,QEventLoop
from PySide6.QtGui import QShortcut,QKeySequence
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import text_value, display, QWidget, QPushButton, QLabel, QFileDialog, QPlainTextEdit, QTabWidget, QTableWidget, QTableWidgetItem, QComboBox, QLineEdit, QSpinBox, QCheckBox
from .analysis_contracts import *
from .analysis_report import validate_report,import_report,export_report
from .analysis_gui_reads import external
from .analysis_report_jobs import execute as report_job
from .analysis_plots import browser
from .adaptive_ui import Task
from .route_layout import compact_combo,guard_form_wheels
from . import analysis_file_dialogs as pick

class AnalysisReportPanel(QWidget):
    statusChanged=Signal(object)
    packageProgress=Signal(object)
    def __init__(self,parent=None):
        super().__init__(parent);self.path=None;self.data=None;self.task=None;self.viewer=None;self.viewers=[];self.exports=[];self.table_query=None;self.pending_table=False;self.closing=False;self.browser=None;layout=QVBoxLayout(self);self.summary=QLabel(ui('Откройте снимок из шага10 либо переносимый ZIP. Анализ не запускает обучение или серверные задания.'));self.summary.setWordWrap(True);layout.addWidget(self.summary);row=QHBoxLayout();self.open=QPushButton(ui('Открыть отчёт Анализа…'));self.zip=QPushButton(ui('Открыть ZIP · без сервера'));self.export=QPushButton(ui('Экспортировать ZIP'));self.export.setEnabled(False)
        for w in (self.open,self.zip,self.export):row.addWidget(w)
        self.svg=QPushButton(ui('SVG графика…'));self.pdf=QPushButton(ui('PDF отчёта…'));row.addWidget(self.svg);row.addWidget(self.pdf);self.svg.clicked.connect(lambda:self.export_figure('svg'));self.pdf.clicked.connect(lambda:self.export_figure('pdf'))
        self.zip.setText(ui('ZIP Анализа и QC…'));self.zip.setToolTip(ui('Переносимый Analysis: таблицы, профиль AF488-QC, диагностика и сохранённые маски. Открывается без сервера.'))
        self.import_budget=QSpinBox();self.import_budget.setRange(32,8192);self.import_budget.setValue(2048);row.addWidget(QLabel(ui('Лимит импорта ZIP, МиБ')));row.addWidget(self.import_budget)
        layout.addLayout(row);handoff=QHBoxLayout();self.maria_export=QPushButton(ui('Передать в MARIA…'));self.maria_raw=QCheckBox(ui('Включить оригинальные CZI'));self.maria_raw.setToolTip(ui('RAW увеличивает комплект на размер исходных CZI. По умолчанию передаются проверенные ссылки и SHA, маски, Analysis и основания.'));self.maria_open=QPushButton(ui('Открыть комплект MARIA…'));self.maria_open.setObjectName('aq03OpenFromReport');handoff.addWidget(self.maria_export);handoff.addWidget(self.maria_open);handoff.addWidget(self.maria_raw);self.maria_budget=QSpinBox();self.maria_budget.setRange(128,65536);self.maria_budget.setValue(2048);handoff.addWidget(QLabel(ui('Комплект MARIA, МиБ')));handoff.addWidget(self.maria_budget);handoff.addStretch();layout.addLayout(handoff);self.maria_export.clicked.connect(self.export_maria);self.maria_open.clicked.connect(self.open_maria_package);self.packageProgress.connect(self.show_package_progress)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1);self.container=QWidget();self.visual=QVBoxLayout(self.container);self.tabs.addTab(self.container,ui('Главы и графики'));self.catalogue=QTableWidget(0,4);self.catalogue.setHorizontalHeaderLabels(['ID',ui('Представление'),ui('Состояние'),ui('Причина')]);self.catalogue.setEditTriggers(QTableWidget.NoEditTriggers);self.catalogue.horizontalHeader().setStretchLastSection(True);self.tabs.addTab(self.catalogue,'G01–G70 / ANA01–ANA18');self.provenance=QPlainTextEdit();self.provenance.setReadOnly(True);self.tabs.addTab(self.provenance,ui('Источники и ограничения'))
        self.numbers=QWidget();numbers=QVBoxLayout(self.numbers);line=QHBoxLayout();self.table_kind=QComboBox()
        from .analysis_report_query import TABLE_TITLES
        for key,title in TABLE_TITLES.items():self.table_kind.addItem(title,key)
        compact_combo(self.table_kind,14)
        self.table_search=QLineEdit();self.table_search.setPlaceholderText(ui('Фильтр сохранённых строк · Ctrl+F'));self.table_search.setClearButtonEnabled(True);self.table_page=QSpinBox();self.table_page.setRange(1,1000000);self.table_export=QPushButton(ui('Экспорт показанных строк'));self.table_inspect=QPushButton(ui('Открыть объект'))
        for w in (self.table_kind,self.table_search,QLabel(ui('Страница')),self.table_page,self.table_export,self.table_inspect):line.addWidget(w)
        numbers.addLayout(line);self.numeric_table=QTableWidget();self.numeric_table.setEditTriggers(QTableWidget.NoEditTriggers);self.numeric_table.setSelectionBehavior(QTableWidget.SelectRows);numbers.addWidget(self.numeric_table,1);self.table_coverage=QLabel();numbers.addWidget(self.table_coverage);self.record_details=QPushButton(ui('Полная исходная запись выбранной строки'));self.record_details.setCheckable(True);numbers.addWidget(self.record_details);self.row_details=QPlainTextEdit();self.row_details.setReadOnly(True);self.row_details.setMaximumHeight(120);self.row_details.hide();self.record_details.toggled.connect(self.row_details.setVisible);numbers.addWidget(self.row_details);self.tabs.addTab(self.numbers,ui('Численные таблицы'))
        self.table_timer=QTimer(self);self.table_timer.setSingleShot(True);self.table_timer.timeout.connect(self.reset_table);self.table_search.textChanged.connect(self.search_changed);self.table_kind.currentIndexChanged.connect(self.reset_table);self.table_page.valueChanged.connect(self.refresh_table);self.numeric_table.currentCellChanged.connect(self.table_detail);self.numeric_table.cellDoubleClicked.connect(lambda *_:self.inspect_table());self.table_export.clicked.connect(self.export_table);self.table_inspect.clicked.connect(self.inspect_table)
        self.error=QLabel();self.error.setWordWrap(True);layout.addWidget(self.error);self.open.clicked.connect(self.choose);self.zip.clicked.connect(self.choose_zip);self.export.clicked.connect(self.export_zip)
        self.find_shortcut=QShortcut(QKeySequence.Find,self.numbers);self.find_shortcut.setContext(Qt.WidgetWithChildrenShortcut);self.find_shortcut.activated.connect(lambda:(self.table_search.setFocus(),self.table_search.selectAll()));self.update_actions()
        guard_form_wheels(self)
        # Create the native browser before RouteWindow becomes interactive.
        # The same offline page is reused; switching reports does not pay the
        # cold WebEngine setup cost on a live GUI.
        from PySide6.QtGui import QGuiApplication
        if QGuiApplication.platformName() not in ('offscreen','minimal'):
            self.ensure_browser()
            self.show_browser_placeholder()
        application_language().language_changed.connect(self.show_browser_placeholder)

    def show_browser_placeholder(self):
        if self.browser is None or self.path is not None:
            return
        from html import escape
        message = display(ui("Откройте сохранённый отчёт Анализа или его ZIP."))
        self.browser.setHtml("<!doctype html><p>"+escape(message)+"</p>")
    def ensure_browser(self):
        if self.browser is None:
            self.browser=browser(self,self.open_object,self.open_selection);self.visual.addWidget(self.browser)
            self._browser_loaded=False
            if hasattr(self.browser,'loadFinished'):self.browser.loadFinished.connect(lambda _:setattr(self,'_browser_loaded',True))
        return self.browser
    def finish_browser_startup(self):
        """Finish the local cold load before the top-level window is shown.

        WebEngine posts part of its initialization to the event loop. Merely
        constructing a hidden view leaves that cost on the first live frame.
        This bounded loop is used once during application startup, with no
        project reads or user actions; report switches reuse the warmed page.
        """
        began=time.monotonic()
        if self.browser is None or not hasattr(self.browser,'loadFinished'):
            self.browser_startup=dict(state='NO_NATIVE_BROWSER',seconds=0.);return
        if not self._browser_loaded:
            loop=QEventLoop();timer=QTimer();timer.setSingleShot(True)
            timer.timeout.connect(loop.quit);self.browser.loadFinished.connect(loop.quit)
            timer.start(2500)
            try:
                if not self._browser_loaded:loop.exec()
            finally:
                timer.stop();self.browser.loadFinished.disconnect(loop.quit)
        self.browser_startup=dict(state='READY' if self._browser_loaded else 'TIMEOUT',seconds=time.monotonic()-began)
    def busy(self):return bool(self.task and self.task.isRunning())
    def show_package_progress(self,value):
        title={'export_package':ui('Комплект MARIA'),'export_report':ui('ZIP отчёта'),'import_report':ui('Импорт ZIP')}.get(value.get('operation'),ui('Комплект'))
        if value.get('total'):
            text=title+': '+str(value.get('completed',0))+' / '+str(value['total'])+ui(' файлов')
        else:text=title+ui(': проверка входов и состава · прошло ')+str(round(value.get('elapsed_seconds',0)))+' с'
        self.error.setText(text+ui(' · исходные данные не изменяются.'))
    def update_actions(self):
        free=not self.busy();ready=bool(self.path and self.data)
        self.open.setEnabled(free);self.zip.setEnabled(free);self.export.setEnabled(ready and free)
        renderer=ready and self.browser is not None and hasattr(self.browser,'page')
        self.maria_export.setEnabled(bool(ready and free));self.maria_open.setEnabled(free);self.maria_raw.setEnabled(bool(ready and free));self.maria_budget.setEnabled(bool(ready and free))
        self.svg.setEnabled(bool(renderer and free));self.pdf.setEnabled(bool(renderer and free))
        self.table_export.setEnabled(bool(self.table_query is not None and free))
        i=self.numeric_table.currentRow();row=self.table_query['rows'][i] if self.table_query and 0<=i<len(self.table_query['rows']) else {}
        self.table_inspect.setEnabled(bool(free and any(row.get(k) for k in ('object_key','neun_object_key','nucleus_object_key','source_unit_key','key'))))
    def work_finished(self):
        self.update_actions()
        if self.pending_table and not self.closing and not self.table_timer.isActive():QTimer.singleShot(0,self.refresh_table)
    def work(self,fn,done):
        if self.busy():return
        self.task=Task(fn,self);self.task.done.connect(done);self.task.failed.connect(lambda e:self.error.setText(diagnostic(e)));self.task.finished.connect(self.work_finished);self.task.start();self.update_actions()
    def choose(self):
        path,_=pick.open_file(self,ui('Открыть неизменяемый report.json Анализа'),filter_='JSON (*.json)')
        if path:self.open_report(path)
    def choose_zip(self):
        path,_=pick.open_file(self,ui('Открыть переносимый отчёт Анализа'),filter_='ZIP (*.zip)')
        if not path:return
        dest=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'analysis-reports'/str(__import__('uuid').uuid4());budget=self.import_budget.value();self.work(lambda:report_job('import_report',archive=path,destination=dest,maximum_MiB=budget,progress=lambda **kw:self.packageProgress.emit(kw)),self.open_report)
    def open_report(self,path):
        if self.busy():
            # done is emitted just before QThread.finished; defer handoff to it.
            from PySide6.QtCore import QTimer
            QTimer.singleShot(50,lambda:self.open_report(path));return
        p=Path(path);self.summary.setText(ui('Проверяется полный сохранённый отчёт: таблицы, состав файлов и SHA. Для большого проекта первое открытие может занять время.'));self.work(lambda:(p,external('report_open',path=str(p))),self.show_report)
    def show_report(self,result):
        self.path,self.data=result;self.closing=False;self.invalidate_table();self.error.clear();p=self.data;c=p['coverage'];scenes=p.get('snapshot_scene_count') or len({u.get('scene_id') for u in p['source_plan']['units']});text=ui('Анализ · {0} · n=1 · рассчитано {1}/{2} · сохранено {3} исходных объектных строк; выборка {4}/{5} сцен; неизвестных единиц {6}. FIELD_INSTANCE · научная квалификация не установлена.',
                    (p['project_id']), (c['measured']), (c['expected']), (c['known_objects']), (len(p['cohort']['included_scenes'])), (scenes), (c['unknown_object_count_units']));self.summary.setText(text);self.statusChanged.emit(text)
        if p.get('report_readiness'):
            r=p['report_readiness'];self.summary.setText(text+ui('\nСодержание: ')+r['content_state']+' · RAW '+str(r['native']['bound'])+'/'+str(r['native']['expected'])+ui(' · графики ')+str(r['charts']['numeric'])+'/'+str(r['charts']['expected'])+ui('. Готовые геометрические измерения не означают полноту остальных разделов.'))
        else:self.summary.setText(text+ui('\nИсторическая редакция отчёта: исходные числа и ограничения сохранены. Исправления и дополнения публикуются новой версией, без изменения этого снимка.'))
        if self.browser is not None:
            if hasattr(self.browser,'stop'):self.browser.stop()
        self.ensure_browser()
        if hasattr(self.browser,'load'):self.browser.load(QUrl.fromLocalFile(str(self.path.parent/'report.html')))
        else:self.browser.setHtml((self.path.parent/'report.html').read_text())
        charts=[dict(id=c['id'],title=c['specification']['title_ru'],state=c['state'],reason=c['reason']) for c in p['charts']+p.get('extra_charts',[])]+[dict(c,title=c.get('title',ui('Исходный P11 slot'))) for c in p['canonical_G_catalogue']['bindings']];self.catalogue.setRowCount(len(charts))
        for i,c in enumerate(charts):
            for j,v in enumerate([c['id'],c['title'],c['state'],c['reason'] or '']):self.catalogue.setItem(i,j,QTableWidgetItem(text_value(v)))
        from .analysis_text_ui import show_text
        text=p.get('provenance_text')
        if text is None:text=json.dumps({k:p[k] for k in ('project_id','plan_id','markers','route_models','cohort','coverage','release_readiness','count_scope','optional_cache','profile')},ensure_ascii=False,indent=2,sort_keys=True)
        show_text(self.provenance,text);self.update_actions();QTimer.singleShot(100,self.reset_table)
    def invalidate_table(self):
        self.table_query=None;self.numeric_table.setRowCount(0);self.row_details.clear();self.table_coverage.setText(ui('Загрузка строк выбранного запроса…') if self.path else ui('Откройте сохранённый отчёт.'));self.update_actions()
    def search_changed(self,*_):self.invalidate_table();self.pending_table=True;self.table_timer.start(250)
    def reset_table(self,*_):self.table_page.blockSignals(True);self.table_page.setValue(1);self.table_page.blockSignals(False);self.refresh_table()
    def table_conditions(self):return (self.path,self.table_kind.currentData(),self.table_search.text(),self.table_page.value())
    def refresh_table(self,*_):
        self.invalidate_table()
        if not self.path or self.closing:self.pending_table=False;return
        if self.busy():self.pending_table=True;return
        self.pending_table=False
        conditions=self.table_conditions();path,table,query,page=conditions;offset=(page-1)*100;self.work(lambda:external('report_table',path=str(path),table=table,query=query,offset=offset),lambda q:self.show_table(q) if self.table_conditions()==conditions else None)
    def show_table(self,q):
        from .analysis_table_presentation import project_rows,cell
        self.table_query=q;rows=project_rows(q['rows']) if q['view_spec'].get('view')=='OBJECTS' else q['rows'];keys={k for r in rows for k in r};first=list(rows[0]) if rows and q['view_spec'].get('view')=='OBJECTS' else ['scene_id','target','metric_id','value','unit','state','reason','id','object_key','source_unit_key'];columns=[k for k in first if k in keys]+sorted(keys-set(first));self.numeric_table.setColumnCount(len(columns));self.numeric_table.setHorizontalHeaderLabels(columns);self.numeric_table.setRowCount(q['shown_rows'])
        for i,r in enumerate(rows):
            for j,k in enumerate(columns):
                v=r.get(k);text=cell(v);item=QTableWidgetItem(text[:180]);item.setToolTip(json.dumps(v,ensure_ascii=False,sort_keys=True));self.numeric_table.setItem(i,j,item)
        self.table_coverage.setText(ui('Показано {0}/{1}; полная таблица {2}. Снимок {3} · {4}. Фильтр не меняет выборку.',
                                        (q['shown_rows']), (q['filtered_rows']), (q['total_rows']), (q['report_id'][:12]), (q.get('table_reason') or q.get('table_state', ''))));self.table_page.blockSignals(True);self.table_page.setMaximum(max(1,(q['filtered_rows']+99)//100));self.table_page.blockSignals(False)
        if q['rows']:self.numeric_table.setCurrentCell(0,0)
        self.table_detail()
    def table_detail(self,*_):
        i=self.numeric_table.currentRow();r=self.table_query['rows'][i] if self.table_query and 0<=i<len(self.table_query['rows']) else {};self.row_details.setPlainText(json.dumps(r,ensure_ascii=False,indent=2,sort_keys=True));self.update_actions()
    def inspect_table(self):
        i=self.numeric_table.currentRow();r=self.table_query['rows'][i] if self.table_query and 0<=i<len(self.table_query['rows']) else {};key=r.get('object_key') or r.get('neun_object_key') or r.get('nucleus_object_key')
        if key:self.open_object(key)
        elif r.get('source_unit_key') or r.get('key'):self.open_unit(r.get('source_unit_key') or r.get('key'))
    def export_table(self):
        if not self.table_query:return
        from .analysis_query import export_view
        path=pick.directory(self,ui('Родительская папка нового экспорта текущего вида'))
        if path:
            destination=Path(path)/('analysis-view-'+str(__import__('uuid').uuid4()));q=self.table_query;self.work(lambda:export_view(q,destination),lambda value:self.error.setText(ui('Сохранено: ')+str(value)))
    def open_selection(self,value):
        if not self.data or self.busy():return
        try:
            selector=json.loads(value);path=self.path
            self.work(lambda:external('report_selection',path=str(path),selector=selector),self.show_selection)
        except Exception as error:self.error.setText(diagnostic(error))
    def show_selection(self,q):
        from .analysis_selection_ui import SelectionDialog
        dialog=SelectionDialog(q,self);dialog.objectRequested.connect(self.open_object);dialog.unitRequested.connect(self.open_unit);self.viewers.append(dialog);dialog.show()
    def open_unit(self,key):
        if not self.path or self.busy():return
        self.work(lambda:external('inspection',root=str(self.path.parent),unit_key=key),self.show_object)
    def open_object(self,key):
        if not self.path or self.busy():return
        if any(u['key']==key for u in self.data['source_plan']['units']):self.open_unit(key);return
        metrics=[m for c in self.data['summary']['channels'] for m in c['metrics']]+self.data['summary']['ratios'];matches=[m for m in metrics if m['metric_id']==key]
        if matches:
            q=sealed(dict(schema='compass.analysis-query/1',run_id=self.data['run_id'],plan_id=self.data['plan_id'],cohort_id=self.data['cohort']['id'],view_spec=dict(view='PLOT_SELECTION',chart='METRICS'),rows=matches,total_rows=len(matches),filtered_rows=len(matches),shown_rows=len(matches)));self.show_selection(q);return
        self.error.setText(ui('Проверяется исходный объект и загружаются XY / XZ / YZ…'));self.work(lambda:external('inspection',root=str(self.path.parent),object_key=key),self.show_object)
    def show_object(self,data):
        from .analysis_viewer import AnalysisInspector
        self.error.clear();self.viewer=AnalysisInspector(data,self);self.viewers.append(self.viewer);self.viewer.show()
    def export_zip(self):
        if not self.path:return
        path,_=pick.save_file(self,ui('Сохранить полный переносимый отчёт'),filter_='ZIP (*.zip)')
        if path:self.work(lambda:report_job('export_report',path=self.path,destination=path,progress=lambda **kw:self.packageProgress.emit(kw)),lambda _:self.error.setText(ui('Полный ZIP сохранён; таблицы и хеши проверены.')))
    def export_maria(self):
        if not self.path or self.busy():return
        from .analysis_maria_transfer_ui import MariaTransferDialog
        dialog=MariaTransferDialog(self,report_path=self.path,include_raw=self.maria_raw.isChecked(),maximum_MiB=self.maria_budget.value())
        dialog.exec();dialog.deleteLater()
    def open_maria_package(self):
        if self.busy():return
        from .analysis_maria_transfer_ui import MariaTransferDialog
        dialog=MariaTransferDialog(self,offline=True,maximum_MiB=self.maria_budget.value())
        dialog.exec();dialog.deleteLater()
    def export_figure(self,format_):
        if not self.data or self.busy():return
        if self.browser is None or not hasattr(self.browser,'page'):self.error.setText(ui('Нужен локальный графический renderer Qt WebEngine.'));return
        from .qt_text import QInputDialog
        from .analysis_report_exports import ReportExportDialog
        chart=None
        if format_=='svg':
            charts=[c for c in self.data['charts']+self.data.get('extra_charts',[]) if c['traces']];choices=[c['id']+' · '+c['specification']['title_ru'] for c in charts]
            if not choices:self.error.setText(ui('Нет численно готовых графиков.'));return
            choice,ok=QInputDialog.getItem(self,ui('Экспорт SVG'),ui('Используется текущее состояние выбранного графика:'),choices,0,False)
            if not ok:return
            chart=charts[choices.index(choice)]['id']
        directory=pick.directory(self,ui('Родительская папка нового ')+format_.upper()+ui('-экспорта'))
        if not directory:return
        # Chromium can suspend rendering in a hidden QTabWidget page. Export
        # must show its real WebEngine before awaiting Plotly/SVG completion.
        self.tabs.setCurrentWidget(self.container)
        destination=Path(directory)/('analysis-'+format_+'-'+str(__import__('uuid').uuid4()));dialog=ReportExportDialog(self.browser.page(),self.data,destination,format_,chart,self);self.exports.append(dialog);dialog.completed.connect(lambda p:self.error.setText(ui('Экспорт и selection manifest сохранены: ')+str(p)));dialog.show()
    def shutdown_ready(self):
        self.closing=True;self.pending_table=False;self.table_timer.stop()
        for export in self.exports:
            export.close()
            if export.isVisible():return False
        for viewer in self.viewers:
            viewer.close()
            if viewer.isVisible():return False
        if self.busy():return False
        self.table_timer.stop()
        if self.browser is not None and hasattr(self.browser,'stop'):self.browser.stop()
        return True
