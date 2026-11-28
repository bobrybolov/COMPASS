"""Asynchronous exports of the actual offline graph/page and its selection."""

from .ui_text import ui
import base64,json,time,uuid
from pathlib import Path
from urllib.parse import unquote_to_bytes
from PySide6.QtCore import Qt,QTimer,Signal
from PySide6.QtWidgets import QVBoxLayout
from .qt_text import QDialog, QLabel, QPushButton
from .analysis_contracts import *

def svg_bytes(uri):
    require(isinstance(uri,str) and uri.startswith('data:image/svg+xml'),'ANALYSIS_SVG',ui('Renderer не вернул SVG.'));head,data=uri.split(',',1);value=base64.b64decode(data,validate=True) if ';base64' in head else unquote_to_bytes(data)
    require(len(value)<=32*1024**2 and b'<svg' in value and b'<script' not in value.lower() and b'<foreignobject' not in value.lower(),'ANALYSIS_SVG',ui('Неподдержанный SVG.'));return value

def publish(folder,destination,report,format_,selection):
    folder=Path(folder);destination=Path(destination);file=folder/('figure.'+format_);require(file.is_file() and file.stat().st_size<=report['profile']['file_MiB']*1024**2,'ANALYSIS_EXPORT_BUDGET',ui('Фигура отсутствует или превышает бюджет.'))
    if format_=='pdf':
        with file.open('rb') as stream:require(stream.read(5)==b'%PDF-','ANALYSIS_PDF',ui('Renderer не вернул PDF.'))
    else:svg_bytes('data:image/svg+xml;base64,'+base64.b64encode(file.read_bytes()).decode())
    value=sealed(dict(schema='compass.analysis-figure-export/1',report_id=report['id'],plan_id=report['plan_id'],cohort_id=report['cohort']['id'],format=format_,selection=selection,figure_sha256=file_hash(file),scientific_qualification=False));atomic_json(folder/'selection.json',value);commit(folder,[file.name,'selection.json'],binding=report['id'],kind='FIGURE');require(not destination.exists(),'ANALYSIS_EXPORT_EXISTS',ui('Папка уже существует.'));folder.rename(destination);return destination

class ReportExportDialog(QDialog):
    completed=Signal(object)
    def __init__(self,page,report,destination,format_,chart=None,parent=None):
        super().__init__(parent);self.setWindowTitle('COMPASS · '+format_.upper()+ui(' отчёта'));self.setWindowModality(Qt.WindowModal);self.resize(600,170);self.page=page;self.report=report;self.destination=Path(destination);self.folder=self.destination.with_name('.'+self.destination.name+'.building');self.folder.mkdir(parents=True,exist_ok=False);self.format=format_;self.chart=chart;self.running=True;self.printing=False;self.cancelled=False;self.key='compass_analysis_export_'+uuid.uuid4().hex;self.started=time.monotonic();self.polling=False;self.selection=None
        layout=QVBoxLayout(self);self.status=QLabel(ui('Подготавливается фактически показанный график/отчёт. Исходные расчёты не запускаются.'));self.status.setWordWrap(True);layout.addWidget(self.status);self.close_button=QPushButton(ui('Закрыть после завершения'));self.close_button.clicked.connect(self.close);layout.addWidget(self.close_button);self.timer=QTimer(self);self.timer.setInterval(150);self.timer.timeout.connect(self.poll);QTimer.singleShot(50,self.start)
    def start(self):
        self.preparing=True
        request='window.compassPreparePDF?.()' if self.format=='pdf' else 'window.compassEnsure?.('+json.dumps(self.chart)+')'
        self.page.runJavaScript(request);self.status.setText(ui('Подготавливаются закреплённые графики; ждём завершения локальной отрисовки.'));self.timer.start()
    def render_ready(self):
        snapshot="({report_id:"+json.dumps(self.report['id'])+",...(window.compassPrintSelection||{title:document.title,chapters:document.querySelectorAll('section').length,plots:[...document.querySelectorAll('.js-plotly-plot')].map(g=>({id:g.id,visible:g.data.map(t=>t.visible!==false&&t.visible!=='legendonly'),xaxis:g.layout.xaxis,yaxis:g.layout.yaxis,axes:Object.fromEntries(Object.entries(g.layout).filter(([k])=>/^[xy]axis[0-9]*$/.test(k))),grid:g.layout.grid,display_profile:window.compassAnalysisDisplayProfile||'ARCHIVE_DEFAULT',height:g._fullLayout&&g._fullLayout.height}))})})"
        if self.format=='pdf':
            # Plotly's SVG keeps its rendered height when print CSS changes the
            # parent div. Preserve that height to prevent covering the next
            # caption/heading. The override is temporary and fully recorded;
            # committed HTML (including older renderer revisions) stays intact.
            script="(()=>{const selection="+snapshot+",style=document.createElement('style');style.id="+json.dumps(self.key+'-print')+";style.textContent='@media print{details{display:none!important}table{font-size:10px}article{break-inside:avoid;page-break-inside:avoid}h2,h3{break-after:avoid}.compass-print-chart{break-inside:avoid}'+selection.plots.filter(g=>g.height>0).map(g=>'#'+CSS.escape(g.id)+'{height:'+g.height+'px!important}').join('')+'}';document.head.appendChild(style);selection.print_profile='ACTUAL_RENDERED_PLOT_HEIGHTS_KEEP_CAPTION_3';return JSON.stringify(selection)})()"
            self.page.runJavaScript(script,self.print_pdf);return
        script="(()=>{const key="+json.dumps(self.key)+",g=document.getElementById("+json.dumps(self.chart)+");window[key]={state:'RUNNING'};if(!g||!g._fullLayout){window[key]={state:'ERROR',reason:'GRAPH_NOT_READY'};return}const selected=JSON.parse(JSON.stringify({chart_id:g.id,data:g.data,layout:g.layout,display_profile:window.compassAnalysisDisplayProfile||'ARCHIVE_DEFAULT'}));Plotly.toImage(g,{format:'svg',width:1200,height:700}).then(data=>{window[key]={state:'READY',data,selection:selected}}).catch(e=>{window[key]={state:'ERROR',reason:String(e)}})})()"
        self.page.runJavaScript(script);self.timer.start()
    def print_pdf(self,value):
        try:
            from PySide6.QtGui import QPageLayout,QPageSize
            from PySide6.QtCore import QMarginsF
            self.selection=json.loads(value);require(self.selection['report_id']==self.report['id'] and self.selection['chapters']==14 and all(isinstance(g.get('height'),(int,float)) and 0<g['height']<=5000 for g in self.selection['plots']),'ANALYSIS_PDF',ui('Дождитесь отображения отчёта.'));self.selection['paper']='A4_LANDSCAPE_10MM';self.printing=True;self.page.pdfPrintingFinished.connect(self.pdf_finished);self.page.printToPdf(str(self.folder/'figure.pdf'),QPageLayout(QPageSize(QPageSize.A4),QPageLayout.Landscape,QMarginsF(10,10,10,10)));self.timer.start()
        except Exception as error:self.fail(str(error))
    def pdf_finished(self,path,success):
        if Path(path)!=self.folder/'figure.pdf':return
        self.printing=False
        try:self.page.pdfPrintingFinished.disconnect(self.pdf_finished)
        except (RuntimeError,TypeError):pass
        if not success:self.fail('PDF_RENDER_FAILED');return
        self.finish(self.selection)
    def poll(self):
        if not self.running:return
        if time.monotonic()-self.started>300:
            if self.printing:self.cancelled=True;self.status.setText(ui('Ожидается завершение системной печати PDF; неполный пакет не будет опубликован.'));return
            self.fail('EXPORT_TIME_LIMIT');return
        if self.preparing and not self.polling:
            self.polling=True
            chart='null' if self.format=='pdf' else json.dumps(self.chart)
            ready='(typeof window.compassPreparePDF!=="function"||window.compassPrintReady===true)' if self.format=='pdf' else 'window.compassPlotsReady!==false'
            self.page.runJavaScript("JSON.stringify({ready:"+ready+",errors:window.compassPrintError||window.compassPlotErrors||{},progress:window.compassPrintProgress,chartReady:"+('true' if self.format=='pdf' else '!!document.getElementById('+chart+')?._fullLayout')+"})",self.prepared_ready);return
        if not self.preparing and self.format=='svg' and not self.polling:
            self.polling=True;self.page.runJavaScript('JSON.stringify(window['+json.dumps(self.key)+']||null)',self.svg_ready)
    def prepared_ready(self,value):
        self.polling=False
        if not self.running:return
        try:
            result=json.loads(value) if value else {}
            require(not result.get('errors'),'ANALYSIS_EXPORT_RENDER',ui('График не подготовлен: ')+str(result.get('errors')))
            progress=result.get('progress')
            if self.format=='pdf' and progress:self.status.setText(ui('Подготовлены графики: ')+str(progress['completed'])+' / '+str(progress['total'])+ui('. Расчёты не запускаются.'))
            if result.get('ready') and result.get('chartReady'):
                self.preparing=False;self.render_ready()
        except Exception as error:self.fail(str(error))
    def svg_ready(self,value):
        self.polling=False
        if not self.running:return
        try:
            result=json.loads(value) if value else None
            if not result or result['state']=='RUNNING':return
            require(result['state']=='READY','ANALYSIS_SVG',result.get('reason','SVG_RENDER_FAILED'));atomic_bytes(self.folder/'figure.svg',svg_bytes(result['data']));self.finish(result['selection']);self.page.runJavaScript('delete window['+json.dumps(self.key)+']')
        except Exception as error:self.fail(str(error))
    def finish(self,selection):
        try:
            self.clear_print_style();require(not self.cancelled,'ANALYSIS_EXPORT_CANCELLED',ui('Экспорт отменён.'));path=publish(self.folder,self.destination,self.report,self.format,selection);self.running=False;self.timer.stop();self.status.setText(ui('Сохранено: ')+str(path));self.completed.emit(path)
        except Exception as error:self.fail(str(error))
    def clear_print_style(self):
        if self.format=='pdf' and not self.printing:self.page.runJavaScript('document.getElementById('+json.dumps(self.key+'-print')+')?.remove();window.compassFinishPDF?.()')
    def fail(self,reason):
        self.clear_print_style();self.running=False;self.timer.stop();self.status.setText(ui('Экспорт не опубликован: ')+reason);atomic_json(self.folder/'FAILED.json',dict(state='NOT_PUBLISHED',reason=reason))
    def closeEvent(self,event):
        if self.running:self.status.setText(ui('Дождитесь завершения локального renderer. Расчёты и серверные задания не затрагиваются.'));event.ignore();return
        event.accept()
