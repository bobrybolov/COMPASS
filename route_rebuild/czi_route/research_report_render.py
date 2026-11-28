"""Finite local Plotly SVG/PNG rendering of the eleven standard T55 slices."""
from __future__ import annotations
import base64,ctypes,json,os,signal,sys,traceback,urllib.parse
from pathlib import Path


def main(root):
    root=Path(root);receipt=root/'renderer.json'
    try:
        if os.getuid()==0 or os.environ.get('QTWEBENGINE_DISABLE_SANDBOX')=='1':raise RuntimeError('Regular Ubuntu user and enabled Chromium sandbox required')
        parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
        if parent==1 or os.getppid()!=parent:raise RuntimeError('Renderer owner ended')
        os.environ.update(QT_QPA_PLATFORM='offscreen',QT_QUICK_BACKEND='software')
        os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS','--disable-gpu')
        from PySide6.QtCore import Qt,QCoreApplication,QEventLoop,QTimer,QUrl,QByteArray
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
        from PySide6.QtWidgets import QApplication
        from PySide6.QtWebEngineWidgets import QWebEngineView
        from PySide6.QtWebEngineCore import QWebEngineUrlRequestInterceptor
        from PySide6.QtGui import QImage
        from PySide6.QtSvg import QSvgRenderer
        from .report_render import js_asset,safe_json
        from .core import file_hash
        specs=json.loads((root/'figure_specs.json').read_text());app=QApplication([])
        class Guard(QWebEngineUrlRequestInterceptor):
            def __init__(self):super().__init__();self.forbidden=[]
            def interceptRequest(self,request):
                if request.requestUrl().scheme() not in ('file','data','about','blob'):
                    self.forbidden.append(request.requestUrl().scheme());request.block(True)
        view=QWebEngineView();guard=Guard();view.page().profile().setUrlRequestInterceptor(guard);view.resize(1200,700)
        prepared=[]
        for f in specs:
            layout=dict(f['layout'],width=1200,height=700)
            if f['empty_reason']:
                layout.update(xaxis=dict(visible=False),yaxis=dict(visible=False),annotations=list(layout.get('annotations',[]))+[
                    dict(text='Нет поддержанных численных данных<br>См. полный состав и причины в tables/'+f['id']+'.json',xref='paper',yref='paper',x=.5,y=.6,showarrow=False,font=dict(size=18))])
            prepared.append(dict(id=f['id'],data=f['data'],layout=layout))
        html='<!doctype html><meta charset="utf-8"><script>'+js_asset()+'</script><body><script>const SPECS='+safe_json(prepared)+''';window.done=false;window.failure=null;window.results=[];(async()=>{try{for(const s of SPECS){const div=document.createElement('div');document.body.append(div);await Plotly.newPlot(div,s.data,s.layout,{staticPlot:true,displayModeBar:false});await document.fonts.ready;window.results.push({id:s.id,svg:await Plotly.toImage(div,{format:'svg',width:1200,height:700}),png:await Plotly.toImage(div,{format:'png',width:1200,height:700})});Plotly.purge(div);div.remove()}window.done=true}catch(e){window.failure=String(e)}})();</script>'''
        path=root/'rendering.html';path.write_text(html);loop=QEventLoop();timer=QTimer();timer.setInterval(150);captured={};pending=False
        def answer(value):
            nonlocal pending
            pending=False
            value=json.loads(value) if isinstance(value,str) and value else value
            if value and (value.get('done') or value.get('failure')):captured.update(value);loop.quit()
        def poll():
            nonlocal pending
            if not pending:
                pending=True;view.page().runJavaScript('JSON.stringify({done:window.done||false,failure:window.failure||null,results:window.done?window.results:[]})',answer)
        timer.timeout.connect(poll);timer.start();QTimer.singleShot(90000,loop.quit);view.load(QUrl.fromLocalFile(str(path)));view.show();loop.exec();timer.stop()
        if not captured.get('done') or captured.get('failure') or guard.forbidden:raise RuntimeError(str(captured.get('failure') or 'Renderer timeout')+' '+str(guard.forbidden))
        folder=root/'figures';folder.mkdir();ids=[]
        for entry in captured['results']:
            ids.append(entry['id'])
            for format in ('svg','png'):
                header,raw=entry[format].split(',',1);content=base64.b64decode(raw) if ';base64' in header else urllib.parse.unquote_to_bytes(raw)
                if format=='svg':
                    if not QSvgRenderer(QByteArray(content)).isValid():raise RuntimeError('Invalid SVG '+entry['id'])
                else:
                    image=QImage.fromData(content)
                    if image.isNull() or (image.width(),image.height())!=(1200,700):raise RuntimeError('Invalid PNG '+entry['id'])
                (folder/(entry['id']+'.'+format)).write_bytes(content)
        view.close();path.unlink()
        receipt.write_text(json.dumps(dict(state='COMPLETE',ids=ids,plotly='4.1.1',nonlocal_requests=guard.forbidden,
            figure_specs_sha256=file_hash(root/'figure_specs.json'),PNG_dimensions=[1200,700],SVG_reopened=True,PNG_reopened=True,
            default_slice=dict(target='488_soma',metric='AP50',mode='PER_VIEW_EXPLICIT'),
            default_slices={f['id']:f['scope'] for f in specs},
            other_facets='Interactive HTML and all source CSV/JSON; GUI exports selected current facet',ML_jobs=0,sandbox_disabled=False),indent=2)+'\n')
        return 0
    except BaseException as error:
        receipt.write_text(json.dumps(dict(state='FAILED',error=str(error),traceback=traceback.format_exc()),indent=2));traceback.print_exc();return 1

if __name__=='__main__':raise SystemExit(main(sys.argv[1]))
