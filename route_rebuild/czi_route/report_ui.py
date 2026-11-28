"""Page11: frozen project releases and independently reopenable archives."""
from __future__ import annotations

from .ui_text import ui, join_text
import json
from pathlib import Path
from PySide6.QtCore import Signal,QUrl,QStandardPaths,Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import text_value, QWidget, QLabel, QComboBox, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QPlainTextEdit, QFileDialog, QCheckBox, QLineEdit
from .core import RouteError
from .project_report import validate_release,freshness,import_report
from .report_inspector import ReportInspector
from .report_data import panel_names

class ReportPage(QWidget):
    createRequested=Signal(object)
    exportRequested=Signal(object)
    failed=Signal(object)
    statusChanged=Signal(object)
    def __init__(self):
        super().__init__();self.project=None;self.root=None;self.payload=None;self.browser=None;self.imported=None;self.selected_state=None
        layout=QVBoxLayout(self);note=QLabel(ui('Отчёт проекта · неизменяемый снимок. Первичный C, инженерные измерения и научная квалификация учитываются отдельно. Просмотр не запускает расчётов.'));note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();self.measurements=QComboBox();self.create=QPushButton(ui('Создать новую версию отчёта'))
        row.addWidget(QLabel(ui('Приложить измерения')));row.addWidget(self.measurements,1);row.addWidget(self.create);layout.addLayout(row)
        row=QHBoxLayout();self.releases=QComboBox();self.open=QPushButton(ui('ZIP отчёта проекта…'));self.open.setToolTip(ui('Для отчёта Analysis и AF488-QC откройте вкладку «Анализ · XY/P09» → «ZIP Анализа и QC».'));self.export=QPushButton(ui('Экспорт ZIP'));self.cache=QCheckBox(ui('Включить3D-кэш'))
        for w in [QLabel(ui('Версия')),self.releases,self.open,self.export,self.cache]:row.addWidget(w,1 if w is self.releases else 0)
        layout.addLayout(row);self.summary=QLabel(ui('Создайте отчёт из сохранённых данных либо откройте автономный ZIP.'));self.summary.setWordWrap(True);self.summary.setStyleSheet('background:#eaf0f9;padding:10px');layout.addWidget(self.summary)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        overview=QWidget();self.overview_layout=QVBoxLayout(overview);self.launch=QPushButton(ui('Открыть интерактивный обзор · без сети'));self.overview_layout.addWidget(self.launch)
        self.intro=QLabel(ui('Локальные графики Plotly, полный реестр70 G, поиск и выбор объекта. Недоступное значение не заменяется нулём.'));self.intro.setWordWrap(True);self.overview_layout.addWidget(self.intro);self.tabs.addTab(overview,ui('Обзор и графики'))
        registry=QWidget();l=QVBoxLayout(registry);self.panel=QComboBox();self.panel.addItem(ui('Все 15 групп'),None)
        for key,title in panel_names().items():self.panel.addItem(title,key)
        l.addWidget(self.panel);self.search=QLineEdit();self.search.setPlaceholderText(ui('Найти G, название, группу, причину'));l.addWidget(self.search)
        self.charts=QTableWidget(0,5);self.charts.setHorizontalHeaderLabels(['ID',ui('Группа'),ui('Название'),ui('Состояние'),ui('Binding / ограничение')]);self.charts.setEditTriggers(QTableWidget.NoEditTriggers);self.charts.setSelectionBehavior(QTableWidget.SelectRows);self.charts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.charts.horizontalHeader().setStretchLastSection(True);l.addWidget(self.charts,1)
        self.chart_detail=QPlainTextEdit();self.chart_detail.setReadOnly(True);self.chart_detail.setMaximumHeight(210);l.addWidget(self.chart_detail);self.tabs.addTab(registry,ui('Реестр70 G'))
        self.objects=QTableWidget(0,7);self.objects.setHorizontalHeaderLabels([ui('Источник'),ui('Канал'),'ID',ui('Core, мкм³'),ui('Контекст, мкм³'),ui('Полнота'),'Native raw']);self.objects.setEditTriggers(QTableWidget.NoEditTriggers);self.objects.setSelectionBehavior(QTableWidget.SelectRows);self.objects.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.objects.horizontalHeader().setStretchLastSection(True);self.tabs.addTab(self.objects,ui('Инженерные объекты'))
        self.inspector=ReportInspector();self.tabs.addTab(self.inspector,ui('YX / ZX / ZY · 3D-курсор'))
        files=QWidget();l=QVBoxLayout(files);row=QHBoxLayout();self.pdf=QPushButton(ui('Открыть PDF'));self.folder=QPushButton(ui('Папка файлов'));row.addWidget(self.pdf);row.addWidget(self.folder);l.addLayout(row);self.provenance=QPlainTextEdit();self.provenance.setReadOnly(True);l.addWidget(self.provenance);self.tabs.addTab(files,ui('Происхождение и файлы'))
        self.create.clicked.connect(lambda:self.createRequested.emit({'measurement':self.measurements.currentData()}));self.releases.currentIndexChanged.connect(self.choose)
        self.open.clicked.connect(self.open_archive);self.export.clicked.connect(self.export_archive);self.launch.clicked.connect(self.launch_browser)
        self.search.textChanged.connect(self.filter_charts);self.panel.currentIndexChanged.connect(self.filter_charts);self.charts.itemSelectionChanged.connect(self.show_chart);self.objects.itemSelectionChanged.connect(self.show_object)
        self.pdf.clicked.connect(lambda:self.open_local('figures_pdf/report.pdf'));self.folder.clicked.connect(lambda:self.open_local(''))
        self.set_project(None)
    def _summary(self,text,state=None):
        self.selected_state=state;self.summary.setText(text);self.statusChanged.emit(text)
    def _reset_content(self):
        self.root=None;self.payload=None;self.objects.setRowCount(0);self.charts.setRowCount(0);self.chart_detail.clear();self.provenance.clear()
        self.inspector.set_snapshot('.',{'units':[],'objects':[]})
    def _clear_browser(self):
        if self.browser:
            self.browser.stop();self.overview_layout.removeWidget(self.browser);self.browser.page().deleteLater();self.browser.deleteLater();self.browser=None
    def set_project(self,project):
        old=self.releases.currentData() if project is self.project else None
        if project is not self.project:self.imported=None
        self.project=project;self.measurements.blockSignals(True);selected=self.measurements.currentData();self.measurements.clear();self.measurements.addItem(ui('Без инженерного приложения'),None)
        self.releases.blockSignals(True);self.releases.clear()
        if project:
            for v in sorted(project.list('measurement_run'),key=lambda v:v.get('created_at','')):
                path=project.directory/v['path'];plan=json.loads((path/'plan.json').read_text())
                text=(ui('Аналитическая проверка') if plan['analytic'] else ui('Применение модели'))+' · '+path.name[:8]+' · '+v.get('state','UNKNOWN')
                self.measurements.addItem(text,v['path'])
            base=project.directory/'report_releases'
            for p in sorted(base.glob('*/report_release.json'),key=lambda p:p.stat().st_mtime) if base.exists() else []:
                if p.parent.name.startswith('.'):continue
                try:
                    m=json.loads(p.read_text());self.releases.addItem(m['created_at']+' · '+m['id'][:8],str(p.parent))
                except (OSError,ValueError,KeyError):continue
        if self.imported:self.releases.addItem('ZIP · '+self.imported.name[:8],str(self.imported))
        self.measurements.setCurrentIndex(max(0,self.measurements.findData(selected)));self.measurements.blockSignals(False)
        index=self.releases.findData(old);self.releases.setCurrentIndex(index if index>=0 else self.releases.count()-1);self.releases.blockSignals(False)
        self.create.setEnabled(project is not None);self.measurements.setEnabled(project is not None);self.choose()
    def choose(self,*_):
        self._clear_browser();self._reset_content()
        path=self.releases.currentData()
        for w in (self.export,self.launch,self.pdf,self.folder):w.setEnabled(bool(path))
        if not path:self._summary(ui('Создайте отчёт из сохранённых данных либо откройте автономный ZIP.'),'NO_REPORT');return
        try:
            data,manifest=validate_release(path);self.root=Path(path);self.payload=data;state,reason=freshness(None if self.imported==self.root else self.project,self.root,data)
            m=data['measurement'];annex=(ui('{0}/{1} единиц; строк объектов {2}', (m['counts']['DONE']), (m['counts']['expected']), (len(data['objects'])))+(ui("; общий итог UNKNOWN") if m['counts']['DONE']<m['counts']['expected'] else ui("; полный наблюдаемый состав"))) if m else ui('не выбрано')
            self._summary(ui('{0} · {1} · первичный C:0/{2}, число объектов UNKNOWN · приложение: {3} · n=1. {4}', (state), (data['id'][:8]), (data['primary']['expected']), (annex), (reason)),state)
            self.charts.setRowCount(70)
            for i,c in enumerate(data['charts']):
                for j,value in enumerate([c['id'],panel_names().get(c['panel'],c['panel']),c['specification']['title_ru'],c['state'],c['reason'] or c['binding']]):self.charts.setItem(i,j,QTableWidgetItem(text_value(value)))
            self.objects.setRowCount(len(data['objects']))
            for i,o in enumerate(data['objects']):
                m=o['metrics'];raw=(m['fluorescence'].get('core') or {}).get('mean')
                for j,value in enumerate([o['source'],o['target'],m['id'],m['core']['volume_um3'],m['context']['volume_um3'],ui('Полный') if m['observed_complete'] else ui('Фрагмент'),ui('Недоступен') if raw is None else raw]):self.objects.setItem(i,j,QTableWidgetItem(text_value(value)))
            missing=[u['name'] for u in data['units'] if u.get('view_cache') and not (self.root/u['view_cache']['path']).is_file()]
            self.provenance.setPlainText(json.dumps({'snapshot_id':data['id'],'created_at':data['created_at'],'source_fingerprint':data['source_fingerprint'],'measurement':data['measurement'],'models':data['models'],'renderer':data['renderer'],'optional_cache_missing':missing,'limits':data['limits'],'files':manifest},ensure_ascii=False,indent=2))
            self.inspector.set_snapshot(self.root,data);self.filter_charts()
        except Exception as e:
            self._reset_content();self._summary(ui('Отчёт недоступен: ')+str(e),'UNAVAILABLE');self.failed.emit(e)
            for w in (self.export,self.launch,self.pdf,self.folder):w.setEnabled(False)
    def filter_charts(self,*_):
        q=self.search.text().casefold()
        for i in range(self.charts.rowCount()):self.charts.setRowHidden(i,(self.panel.currentData() is not None and self.payload['charts'][i]['panel']!=self.panel.currentData()) or q not in join_text(' ', (self.charts.item(i,j).text() for j in range(5))).casefold())
    def show_chart(self):
        i=self.charts.currentRow()
        if self.payload and i>=0:self.chart_detail.setPlainText(json.dumps(self.payload['charts'][i],ensure_ascii=False,indent=2))
    def show_object(self):
        i=self.objects.currentRow()
        if self.payload and i>=0:
            o=self.payload['objects'][i];self.inspector.select_object(o['unit_key'],o['metrics']['id']);self.tabs.setCurrentWidget(self.inspector)
    def open_archive(self):
        default=str(self.project.directory/'report_exports') if self.project else ''
        path,_=QFileDialog.getOpenFileName(self,ui('Открыть автономный отчёт только для чтения'),default,ui('Отчёт ZIP (*.zip)'))
        if not path:return
        try:
            cache=Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))/'czi-route-report-imports';self.imported=import_report(path,cache);self.set_project(self.project);self.releases.setCurrentIndex(self.releases.findData(str(self.imported)))
        except Exception as e:self.failed.emit(e)
    def export_archive(self):
        if not self.root:return
        base=self.project.directory/'report_exports' if self.project else Path.home()/'Documents'
        base.mkdir(parents=True,exist_ok=True);name=self.root.name[:8]+('-3d' if self.cache.isChecked() else '-overview')+'.zip'
        path,_=QFileDialog.getSaveFileName(self,ui('Экспорт новой копии отчёта'),str(base/name),ui('Отчёт ZIP (*.zip)'))
        if path:
            request={'release':str(self.root),'target':path,'include_cache':self.cache.isChecked()}
            if self.project:self.exportRequested.emit(request)
            else:
                try:
                    from .project_report import export_report
                    result=export_report(request);self.summary.setText(ui('Автономная копия сохранена: ')+result['path'])
                except Exception as e:self.failed.emit(e)
    def open_local(self,relative):
        if self.root:
            try:validate_release(self.root);QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root/relative)))
            except Exception as e:self.failed.emit(e)
    def launch_browser(self):
        if self.browser or not self.root:return
        try:
            validate_release(self.root)
            from PySide6.QtWebEngineWidgets import QWebEngineView
            from PySide6.QtWebEngineCore import QWebEnginePage,QWebEngineProfile,QWebEngineUrlRequestInterceptor
            from urllib.parse import parse_qs
            owner=self;root=self.root
            class Page(QWebEnginePage):
                def acceptNavigationRequest(self,url,kind,main):
                    if url.scheme()=='czi-report':
                        query=parse_qs(url.query());unit=query.get('unit',[''])[0];value=query.get('id',[''])[0]
                        if value.isdigit() and owner.payload and any(o['unit_key']==unit and o['metrics']['id']==int(value) for o in owner.payload['objects']):
                            owner.inspector.select_object(unit,int(value));owner.tabs.setCurrentWidget(owner.inspector)
                        return False
                    if url.scheme()=='file':return Path(url.toLocalFile()).resolve().is_relative_to(root)
                    return url.scheme() in ('about','data','blob')
            class Guard(QWebEngineUrlRequestInterceptor):
                def interceptRequest(self,r):
                    u=r.requestUrl();r.block(u.scheme() not in ('file','about','data','blob') or (u.scheme()=='file' and not Path(u.toLocalFile()).resolve().is_relative_to(root)))
            self.browser=QWebEngineView();self.profile=QWebEngineProfile(self.browser);self.page=Page(self.profile,self.browser);self.guard=Guard(self.browser);self.profile.setUrlRequestInterceptor(self.guard);self.browser.setPage(self.page)
            def download(item):
                name=item.downloadFileName()
                path,_=QFileDialog.getSaveFileName(owner,ui('Сохранить выбранный состав'),str((owner.project.directory/'report_exports' if owner.project else Path.home()/'Documents')/Path(name).name))
                if path:
                    target=Path(path);item.setDownloadDirectory(str(target.parent));item.setDownloadFileName(target.name);item.accept()
                else:item.cancel()
            self.profile.downloadRequested.connect(download);self.overview_layout.addWidget(self.browser,1)
            url=QUrl.fromLocalFile(str(root/'report.html'));url.setFragment('gui');self.browser.load(url)
        except Exception as e:self.failed.emit(e)
