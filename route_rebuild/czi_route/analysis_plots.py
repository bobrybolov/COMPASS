"""Offline linked plots, using the exact displayed query rows."""

from .ui_text import ui
import html,json,tempfile
from pathlib import Path
from PySide6.QtCore import QObject, QUrl, Qt, Signal, Slot, QTimer
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QVBoxLayout
from .qt_text import display, QDialog, QLabel, QTextBrowser, QComboBox
from .core import TARGETS
from .ui_language import LanguageSelector, application_language
from .report_render import safe_json,js_asset


def reflow_script():
    return """if(typeof Plotly==='object'){
      window.compassAnalysisDisplayProfile='MULTIPANEL_SPACING_1';
      for(const g of document.querySelectorAll('.js-plotly-plot')){
        if(!(g.clientWidth>0&&g._fullLayout))continue;
        const grid=g.layout.grid,columns=grid&&grid.columns;
        const gap=columns>=4 ? 0.55 : columns>=2 ? 0.35 : 0;
        if(gap&&(grid.xgap||0)<gap){
          Plotly.relayout(g,{'grid.xgap':gap}).then(()=>Plotly.Plots.resize(g));
        }else{Plotly.Plots.resize(g);}
      }
    }"""


def browser(parent,selected,selection_callback=None):
    try:
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEnginePage,QWebEngineSettings,QWebEngineUrlRequestInterceptor,QWebEngineProfile
        class OfflineOnly(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self,info):
                if info.requestUrl().scheme() not in ('file','data','about','qrc',''):info.block(True)
        class Page(QWebEnginePage):
            def acceptNavigationRequest(self,url,type_,isMainFrame):
                if url.scheme()=='compass-analysis':
                    from urllib.parse import unquote
                    value=unquote(url.path().lstrip('/'))
                    if url.host()=='selection' and selection_callback:selection_callback(value)
                    elif url.host()=='object':selected(value)
                    return False
                return url.scheme() in ('file','about','data','')
        view=QWebEngineView(parent);view.offline_profile=QWebEngineProfile();page=Page(view.offline_profile,view)
        from PySide6.QtWebEngineCore import QWebEngineScript
        marker=QWebEngineScript();marker.setName('COMPASS offline host');marker.setInjectionPoint(QWebEngineScript.DocumentCreation);marker.setWorldId(QWebEngineScript.MainWorld);marker.setSourceCode('window.compassHost=true;');page.scripts().insert(marker)
        # QWebEnginePage must release its adapter before the profile dies.
        # Sibling children of the view were deleted in creation order, releasing
        # the profile first when replacing a report. QObject destroys a page's
        # children after the page destructor has released that adapter.
        view.offline_profile.setParent(page);page.settings().setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls,False);page.settings().setAttribute(QWebEngineSettings.AllowRunningInsecureContent,False);view.offline_interceptor=OfflineOnly(page);page.profile().setUrlRequestInterceptor(view.offline_interceptor);view.setPage(page);view.analysis_resize=QTimer(view);view.analysis_resize.setSingleShot(True);view.analysis_resize.setInterval(350);view.analysis_resize.timeout.connect(lambda:page.runJavaScript(reflow_script()));view.loadFinished.connect(lambda success:view.analysis_resize.start() if success else None);return view
    except ImportError:
        view=QTextBrowser(parent);view.setOpenLinks(False);view.anchorClicked.connect(lambda url:selection_callback(url.path().strip('/')) if url.host()=='selection' and selection_callback else selected(url.path().strip('/')));return view


CHANNELS = dict(zip(TARGETS, ('AF488', 'AF647', 'DAPI'), strict=True))
OBJECT_MEASUREMENTS = {
    'net': ui('Сигнал с поправкой на фон'),
    'shape': ui('Отношение осей L1/L2'),
}
MODEBAR_LABELS = {
    'Download plot as a PNG': ui('Скачать график как PNG'),
    'Preparing image - this may take a few seconds': ui('Подготовка изображения займёт несколько секунд'),
    'Image download succeeded': ui('Изображение скачано'),
    'Sorry, there was a problem downloading your image!': ui('Не удалось скачать изображение'),
    'Share chart...': ui('Поделиться графиком…'),
    'Zoom': ui('Масштабирование'),
    'Pan': ui('Панорамирование'),
    'Box Select': ui('Прямоугольное выделение'),
    'Lasso Select': ui('Выделение лассо'),
    'Zoom in': ui('Увеличить масштаб'),
    'Zoom out': ui('Уменьшить масштаб'),
    'Autoscale': ui('Автомасштаб'),
    'Reset axes': ui('Сбросить оси'),
}


def figures(query, metric_name=None):
    view=query['view_spec']['view']
    rows=query['rows']
    data=[]
    if view in ('OBJECTS','SHAPE_SIGNAL'):
        for target in TARGETS:
            group=[r for r in rows if r['target']==target]
            valid=[r for r in group if (r.get('fluorescence',{}).get('net') or {}).get('context')]
            if valid:
                data.append(dict(type='scatter', mode='markers', uid=target+'-net',
                    name=CHANNELS[target]+' · '+OBJECT_MEASUREMENTS['net'],
                    selected={'marker': {'size': 11}},
                    x=[r['context']['volume_um3'] for r in valid],
                    y=[r['fluorescence']['net']['context']['q_net'] for r in valid],
                    customdata=[r['object_key'] for r in valid]))
            elif group:
                data.append(dict(type='scatter', mode='markers', uid=target+'-shape',
                    name=CHANNELS[target]+' · '+OBJECT_MEASUREMENTS['shape'],
                    selected={'marker': {'size': 11}},
                    x=[r['context']['volume_um3'] for r in group],
                    y=[r['context']['axis_ratio_L1_L2'] for r in group],
                    customdata=[r['object_key'] for r in group]))
    elif view in ('OVERVIEW','COUNT_TISSUE'):
        metric_name=metric_name or next((r['metric_id'] for r in rows if r['value'] is not None),None)
        group=[r for r in rows if r['metric_id']==metric_name and r['value'] is not None]
        if group:
            data=[dict(type='bar', uid='metric', name=metric_name,
                x=[r.get('target',r['metric_id']) for r in group],
                y=[r['value'] for r in group], text=[r['unit'] for r in group])]
    elif view=='SCENES_QC':
        data=[dict(type='bar', uid='scenes-qc', name=ui('Маски, пересекающие CORE'),
            x=[r['scene_id']+' · '+r['target'] for r in rows],
            y=[r['N_intersect'] for r in rows], customdata=[r['source_unit_key'] for r in rows])]
    elif view=='THICKNESS_40':
        valid=[r for r in rows if r['state']=='EXTRAPOLATED' and r.get('Nhat_40') is not None]
        if valid:
            x=[r['scene_id']+' '+r['target'] for r in valid]
            data=[dict(type='bar',uid='observed',name=ui('Наблюдаемое'),x=x,y=[r['observed']['N'] for r in valid]),
                  dict(type='bar',uid='thickness-40',name=ui('40 мкм · сценарий'),x=x,y=[r['Nhat_40'] for r in valid])]
    return data


def chart_labels(view, traces, language):
    y=ui('Значение')
    if view in ('OBJECTS','SHAPE_SIGNAL'):
        x=ui('Объём объекта, мкм³')
        id_label=ui('Объект')
    elif view in ('SCENES_QC','THICKNESS_40'):
        x=ui('Сцена и канал')
        y=ui('Маски, пересекающие CORE') if view=='SCENES_QC' else ui('Число объектов')
        id_label=ui('Сцена')
    else:
        x=ui('Канал или показатель')
        id_label=None
    x,y=display(x),display(y)
    names=[display(t['name']) for t in traces]
    measurements=[y]*len(traces)
    if view in ('OBJECTS','SHAPE_SIGNAL'):
        measurements=[display(OBJECT_MEASUREMENTS[t['uid'].rsplit('-',1)[1]]) for t in traces]
        if len(set(measurements))==1:
            y=measurements[0]
    hover=[]
    for trace,measurement in zip(traces,measurements,strict=True):
        prefix=f'{html.escape(x)}: %{{x}}<br>{html.escape(measurement)}: %{{y}}'
        extra=''
        if 'customdata' in trace:
            extra=f'<br>{html.escape(display(id_label))}: %{{customdata}}'
        elif 'text' in trace:
            extra=' %{text}'
        hover.append(prefix+extra+'<extra>%{fullData.name}</extra>')
    toolbar={key:display(value) for key,value in MODEBAR_LABELS.items()}
    return dict(language=language, x=x, y=y, names=names,toolbar=toolbar,
                hover=hover, separators=',\u00a0' if language=='ru' else '.,')


class _PlotSelection(QObject):
    chosen=Signal(int,str)

    @Slot(int,str)
    def choose(self,generation,key):
        self.chosen.emit(generation,key)


class AnalysisPlotDialog(QDialog):
    objectRequested=Signal(str)

    def __init__(self, query, parent=None, *, selected_key=None):
        super().__init__(parent)
        self.query = query
        self.selected_key = selected_key
        self.object_labels = {
            row['object_key']: f"{CHANNELS[row['target']]} · ID {row['id']}"
            for row in query['rows'] if row.get('object_key') and 'id' in row
        }
        self.generation = 0
        self.resize(1000, 700)
        self.setWindowTitle(ui("COMPASS · график текущего представления"))
        self.tmp = tempfile.TemporaryDirectory(prefix="compass-analysis-view-")
        self.folder = Path(self.tmp.name)
        layout = QVBoxLayout(self)
        note = QLabel(ui(
            "Точные строки текущего представления: {0}/{1} после фильтра, всего {2}. "
            "Численные сводки используют полную сохранённую выборку; график — показанную страницу. "
            "Щелчок по объекту открывает исходные координаты.",
            query["shown_rows"], query["filtered_rows"], query["total_rows"],
        ))
        note.setWordWrap(True)
        header=QHBoxLayout()
        header.addWidget(note,1)
        header.addWidget(LanguageSelector(application_language()),0,Qt.AlignTop)
        layout.addLayout(header)
        spec=query['view_spec']
        active_filter=' · '.join(value for value in (
            spec.get('query'),CHANNELS.get(spec.get('target')),
        ) if value)
        if active_filter:
            filter_label=QLabel()
            filter_label.setTextFormat(Qt.PlainText)
            filter_label.setText(ui('Фильтр · {0}',active_filter))
            filter_label.setWordWrap(True)
            layout.addWidget(filter_label)
        self.metric_choice = QComboBox()
        metrics = {row["metric_id"] for row in query["rows"] if row.get("value") is not None and "metric_id" in row}
        for metric in sorted(metrics):
            self.metric_choice.addItem(metric, metric)
        if metrics:
            form=QFormLayout()
            metric_label=QLabel(ui('Показатель'))
            metric_label.setBuddy(self.metric_choice)
            form.addRow(metric_label,self.metric_choice)
            layout.addLayout(form)
        else:
            self.metric_choice.hide()
        self.selection=QLabel()
        self.selection.setTextFormat(Qt.PlainText)
        self.selection.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.selection.setWordWrap(True)
        layout.addWidget(self.selection)
        self.empty=QLabel(ui('Нет значений для выбранного графика.'))
        layout.addWidget(self.empty)
        self.view = browser(self, self.choose_object)
        layout.addWidget(self.view, 1)
        if hasattr(self.view, "page"):
            from PySide6.QtWebChannel import QWebChannel

            page=self.view.page()
            self.channel=QWebChannel(page)
            self.bridge=_PlotSelection(self.channel)
            self.bridge.chosen.connect(self.choose_current_object)
            self.channel.registerObject('selection',self.bridge)
            page.setWebChannel(self.channel)
            (self.folder / "plotly.js").write_text(js_asset(),encoding='utf-8')
            script=Path(__file__).with_name('assets')/'live_analysis_plot.js'
            (self.folder/script.name).write_bytes(script.read_bytes())
        self.metric_choice.currentIndexChanged.connect(self.render)
        application_language().language_changed.connect(self.translate_plot)
        if hasattr(self.view, "loadFinished"):
            self.view.loadFinished.connect(self.plot_loaded)
        self.render()

    def plot_loaded(self, success):
        if success:
            self.translate_plot()

    def labels(self):
        return chart_labels(self.query['view_spec']['view'],self.traces,application_language().language)

    def show_selection(self):
        self.selection.setVisible(bool(self.selected_key))
        if self.selected_key:
            self.selection.setText(ui('Выбрано на графике: {0}',
                                      self.object_labels.get(self.selected_key,self.selected_key)))
        else:
            self.selection.clear()

    def choose_object(self,key):
        if key in self.addresses:
            self.selected_key=key
            self.show_selection()
            self.objectRequested.emit(key)

    def choose_current_object(self,generation,key):
        if generation==self.generation:
            self.choose_object(key)

    def render(self,*_):
        self.generation+=1
        self.traces=figures(self.query, self.metric_choice.currentData())
        self.empty.setVisible(not any(y is not None for trace in self.traces for y in trace['y']))
        self.addresses={key for t in self.traces if 'customdata' in t
                        for key,y in zip(t['customdata'],t['y'],strict=True) if key and y is not None}
        if self.selected_key not in self.addresses:
            self.selected_key=None
        self.show_selection()
        if not hasattr(self.view,'page'):
            self.render_fallback()
            return
        labels=self.labels()
        traces=[dict(t,name=name,hovertemplate=hover)
                for t,name,hover in zip(self.traces,labels['names'],labels['hover'],strict=True)]
        payload=safe_json(dict(generation=self.generation,traces=traces,labels=labels,selected=self.selected_key))
        text=('<!doctype html><meta charset="utf-8"><script src="plotly.js"></script>'
              '<script src="qrc:///qtwebchannel/qwebchannel.js"></script>'
              '<div id="plot" style="height:93vh"></div>'
              f'<script id="plot-input" type="application/json">{payload}</script>'
              '<script src="live_analysis_plot.js"></script>')
        p=self.folder/'view.html'
        p.write_text(text,encoding='utf-8')
        url=QUrl.fromLocalFile(str(p))
        url.setQuery(f'revision={self.generation}')
        self.view.load(url)

    def render_fallback(self):
        data=[dict(t,name=name) for t,name in zip(self.traces,self.labels()['names'],strict=True)]
        self.view.setHtml(display(ui('<h3>Графический движок недоступен</h3><pre>'))+
                          html.escape(json.dumps(data,ensure_ascii=False,indent=2))+'</pre>')

    def translate_plot(self):
        if not hasattr(self.view, "page"):
            self.render_fallback()
            return
        self.view.page().runJavaScript(
            f'window.compassPlotLocale?.({self.generation},{safe_json(self.labels())});')

    def closeEvent(self,event):
        if hasattr(self.view,'stop'):self.view.stop()
        super().closeEvent(event)
