"""Finite offscreen Plotly→SVG→PDF renderer in a separate Ubuntu process."""
from __future__ import annotations
import base64,ctypes,json,os,signal,sys,traceback,urllib.parse
from pathlib import Path

def main(root):
    root=Path(root);result=root/'renderer.json'
    try:
        if os.getuid()==0:raise RuntimeError('Qt browser renderer requires the regular Ubuntu user; sandbox stays enabled')
        parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
        if os.getppid()!=parent or parent==1:raise RuntimeError('Renderer owner ended')
        os.environ['QT_QPA_PLATFORM']='offscreen';os.environ['QT_QUICK_BACKEND']='software';os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS','--disable-gpu')
        from PySide6.QtCore import Qt,QCoreApplication,QTimer,QEventLoop,QByteArray,QRectF,QSize,QMarginsF
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        from PySide6.QtWidgets import QApplication
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor
        from PySide6.QtGui import QPainter,QPageSize,QPageLayout,QImage,QColor
        from PySide6.QtSvg import QSvgRenderer
        from PySide6.QtPdf import QPdfDocument
        from .report_render import figures,js_asset,safe_json
        from .report_data import validate_payload
        data=json.loads((root/'snapshot.json').read_text());validate_payload(data);app=QApplication([])
        class Guard(QWebEngineUrlRequestInterceptor):
            def __init__(self):super().__init__();self.forbidden=[]
            def interceptRequest(self,request):
                if request.requestUrl().scheme() not in ('file','data','about','blob'):
                    self.forbidden.append(request.requestUrl().scheme());request.block(True)
        guard=Guard();view=QWebEngineView();view.page().profile().setUrlRequestInterceptor(guard);view.resize(1000,650)
        specs=figures(data);cover={'id':'SUMMARY','data':[{'type':'table','header':{'values':['Показатель','Состояние / значение'],'fill':{'color':'#ddeafa'}},
            'cells':{'values':[['Реальных сцен','Ожидаемых первичных C единиц','Завершено первичного C','Объектов первичного C','Инженерное приложение','Научная квалификация','Биологическое n'],
                [data['primary']['scene_count'],data['primary']['expected'],0,'UNKNOWN',('Не выбрано' if not data['measurement'] else str(data['measurement']['counts']['DONE'])+'/'+str(data['measurement']['counts']['expected'])+' · блокировано '+str(data['measurement']['counts']['BLOCKED'])+' · ошибок '+str(data['measurement']['counts']['FAILED'])),'NOT_ESTABLISHED',1]],'height':40,'font':{'size':14}}}],
            'layout':{'title':{'text':'Отчёт проекта · '+data['id'][:8]+' · C не квалифицирована'},'margin':{'l':30,'r':30,'t':70,'b':30}}}
        prepared=[cover]
        for f in specs:
            spec=dict(id=f['id'],data=f['data'],layout=f['layout'])
            if not spec['data']:
                rows=f['table'][:20];cols=[k for k in rows[0] if k!='report_row_key'] if rows else ['Состояние']
                spec['data']=[{'type':'table','header':{'values':cols},'cells':{'values':[[str(r.get(c,''))[:100] for r in rows] for c in cols],'height':24,'font':{'size':9}}}]
            if not f['table']:
                spec['data']=[];spec['layout']=dict(spec['layout'],xaxis={'visible':False},yaxis={'visible':False})
                spec['layout']['annotations']=list(spec['layout'].get('annotations',[]))+[{'text':'Нет численных данных; недоступное не равно нулю','xref':'paper','yref':'paper','x':.5,'y':.5,'showarrow':False,'font':{'size':18}}]
            elif not f['data'] and len(f['table'])>20:
                spec['layout']=dict(spec['layout']);spec['layout']['title']=dict(text=spec['layout']['title']['text']+' · первые20 строк; полный состав в snapshot.json')
            spec['layout']=dict(spec['layout'],width=1000,height=650)
            prepared.append(spec)
        for page in range(3):
            rows=data['charts'][page*25:(page+1)*25]
            prepared.append({'id':'CATALOGUE_'+str(page+1),'layout':{'title':{'text':'Реестр G · '+str(page+1)+'/3 · недоступное не равно нулю'},'margin':{'l':20,'r':20,'t':60,'b':20}},
                'data':[{'type':'table','header':{'values':['ID','Представление','Состояние','Причина']},'columnwidth':[50,320,140,450],
                         'cells':{'values':[[r['id'] for r in rows],[r['specification']['title_ru'] for r in rows],[r['state'] for r in rows],[r['reason'] or 'Сохранённые данные' for r in rows]],'height':20,'font':{'size':9}}}]})
        html='<!doctype html><meta charset="utf-8"><style>@page{size:A4 landscape;margin:10mm}body{margin:0}.sheet{width:1000px;height:650px;break-after:page;page-break-after:always}.sheet:last-child{break-after:auto;page-break-after:auto}</style><body><script>'+js_asset()+'</script><script>const S='+safe_json(prepared)+''';window.output=[];window.failure=null;(async()=>{try{for(const s of S){const sheet=document.createElement('section');sheet.className='sheet';const plot=document.createElement('div');plot.style='width:1000px;height:650px';sheet.append(plot);document.body.append(sheet);await Plotly.newPlot(plot,s.data,s.layout,{staticPlot:true,displayModeBar:false});window.output.push({id:s.id,svg:await Plotly.toImage(plot,{format:'svg',width:1000,height:650})});}await document.fonts.ready;window.done=true}catch(e){window.failure=String(e)}})();</script>'''
        htmlfile=root/'render-figures.html';htmlfile.write_text(html)
        from PySide6.QtCore import QUrl
        loop=QEventLoop();timer=QTimer();timer.setInterval(150);captured={};pending=False
        view.loadFinished.connect(lambda ok:print('LOAD_FINISHED',ok,flush=True))
        def answer(v):
            nonlocal pending
            pending=False
            if isinstance(v,str):v=json.loads(v) if v else {}
            if v and (v.get('done') or v.get('failure')):captured.update(v);loop.quit()
        def poll():
            nonlocal pending
            if not pending:
                pending=True;view.page().runJavaScript('JSON.stringify({done:window.done||false,failure:window.failure||null,output:window.done?window.output:[]})',answer)
        timer.timeout.connect(poll);timer.start();QTimer.singleShot(90000,loop.quit)
        view.load(QUrl.fromLocalFile(str(htmlfile)));view.show();loop.exec();timer.stop()
        if not captured.get('done') or captured.get('failure') or guard.forbidden:raise RuntimeError(str(captured.get('failure') or 'Plotly timeout / nonlocal request')+' '+str(guard.forbidden))
        folder=root/'figures_svg';folder.mkdir();pdfdir=root/'figures_pdf';pdfdir.mkdir();pdf=pdfdir/'report.pdf'
        ids=[]
        for i,entry in enumerate(captured['output']):
            header,raw=entry['svg'].split(',',1);svg=base64.b64decode(raw) if ';base64' in header else urllib.parse.unquote_to_bytes(raw)
            renderer=QSvgRenderer(QByteArray(svg))
            if not renderer.isValid():raise RuntimeError('Invalid exported SVG '+entry['id'])
            (folder/(entry['id']+'.svg')).write_bytes(svg)
            ids.append(entry['id'])
        printing=QEventLoop();printed={}
        def pdf_finished(path,ok):printed['ok']=ok;printing.quit()
        view.page().pdfPrintingFinished.connect(pdf_finished)
        layout=QPageLayout(QPageSize(QPageSize.A4),QPageLayout.Landscape,QMarginsF(10,10,10,10),QPageLayout.Millimeter)
        view.page().printToPdf(str(pdf),layout);QTimer.singleShot(30000,printing.quit);printing.exec()
        if not printed.get('ok') or guard.forbidden:raise RuntimeError('Chromium PDF printing failed')
        doc=QPdfDocument(None);err=doc.load(str(pdf))
        if err!=QPdfDocument.Error.None_ or doc.pageCount()!=len(ids):raise RuntimeError('PDF reopen failed')
        contact=QImage(4*300,((len(ids)+3)//4)*210,QImage.Format_RGB32);contact.fill(QColor('white'));cp=QPainter(contact)
        for i in range(doc.pageCount()):
            image=doc.render(i,QSize(1000,650));cp.drawImage(QRectF((i%4)*300,(i//4)*210,300,195),image);cp.drawText((i%4)*300+8,(i//4)*210+205,ids[i])
            if i in (0,1):image.save(str(pdfdir/(ids[i]+'.png')))
        cp.end();contact.save(str(pdfdir/'contact.png'));doc.close();view.close();htmlfile.unlink()
        result.write_text(json.dumps({'state':'COMPLETE','plotly':'4.1.1','ids':ids,'pdf_pages':len(ids),'nonlocal_requests':guard.forbidden,'PDF_reopened_and_rendered':True,'renderer':'QtWebEngine/Plotly→SVG+Chromium PDF→QtPdf','sandbox_disabled':False,
            'pdf_renderer':'CHROMIUM_PRINT_TO_PDF','SVG_original_offsets_preserved':True},indent=2));return 0
    except BaseException as e:
        result.write_text(json.dumps({'state':'FAILED','error':str(e),'traceback':traceback.format_exc()},indent=2));traceback.print_exc();return 1

if __name__=='__main__':raise SystemExit(main(sys.argv[1]))
