"""Print in a private Qt process. Every panel names its exact attached CSV."""
import json
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QByteArray, QMarginsF
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

from .article_release_graphics import special_chart, field_variation, transfer_matrices
from .article_release_render import caption, label, number, selection_text, planes_text, reference_text, gate_text, DETAIL_COLUMNS, detail_table


def pdf(path, spec, attachment):
    w=QPdfWriter(str(path))
    w.setResolution(96)
    w.setPageSize(QPageSize(QPageSize.A4))
    w.setPageMargins(QMarginsF(14,13,14,14),QPageLayout.Millimeter)
    w.setTitle('COMPASS · '+spec['title'])
    w.setCreator('COMPASS / F08')
    w.addFileAttachment('tables.zip',QByteArray(attachment),'application/zip')
    painter=QPainter(w)
    width,height=w.width(),w.height()
    lang=spec['language']
    ru=lang=='ru'
    page=0

    def text(x,y,width_,height_,s,size=11,color='#203e44',bold=False):
        font=QFont('DejaVu Sans')
        font.setPixelSize(size)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(QRectF(x,y,width_,height_),int(Qt.AlignLeft|Qt.AlignVCenter|Qt.TextWrapAnywhere),str(s))

    def new(title, tag):
        nonlocal page
        if page:
            w.newPage()
        page+=1
        painter.fillRect(QRectF(0,0,width,5),QColor('#146f77'))
        text(0,13,width,22,'COMPASS    /    '+tag,12,'#14636b',True)
        text(0,41,width,55,title,25,'#14373e',True)
        text(0,height-35,width-50,15,spec['snapshot'],8)
        text(width-50,height-40,50,24,page,14)

    try:
        new(spec['title'],'F03–F07')
        text(0,104,width,68,
             'Одна мышь на проект. Разброс между полями относится к одному животному. Сравнение сохраняет отдельные точки животных.'
             if ru else 'One mouse per project. Fields describe variation within that animal. Comparisons retain individual animal points.',15)
        text(0,179,width,62,selection_text(spec['options'],lang),12)
        text(0,250,width,40,('Поля в отчёте' if ru else 'Fields in this report')+' · '+str(len(spec['fields'])),16)
        text(0,300,width,44,'CSV  ·  tables.zip  ·  '+('Приложение внутри PDF' if ru else 'Attached inside this PDF'),13)
        text(0,338,width,24,reference_text(spec,lang),10)
        for i,p in enumerate(spec['panels']):
            text(0,362+21*i,width,21,f'A{p["index"]:02d}    '+p[lang],12)
        for p in spec['panels']:
            key=p['id']
            new(p[lang],f'A{p["index"]:02d}   /   '+p['source'])
            text(0,99,width,48,p['definition'][lang],14)
            text(0,152,width,30,f'{key}.csv   ·   {p["observed"]} / {p["rows"]}   ·   tables.zip',13,'#12616a')
            data=p['shown']
            if p['gate']:
                text(0,187,width,48,gate_text(p['gate'],lang),13)
            if not data:
                text(0,247,width,78,'Нет строк для выбранного среза.' if ru else 'No rows for this selection.',15)
                if not p['detail']:
                    continue
            offset=50 if p['gate'] else 0
            text(0,191+offset,width,30,'Показатель / значение / охват' if ru else 'Measurement / value / coverage',13,bold=True)
            display=data[:16]
            if key=='depth':
                observed={(r['animal'],r['target']):r for r in data if r['metric']=='N'}
                models={(r['animal'],r['target']):r for r in data if r['metric']=='N40'}
                display=[{**r,'count_pair':number(r['value'])+'  /  '+number(models[k]['value'])}
                         for k,r in observed.items() if k in models]
                text(0,210+offset,width,18,'N  /  N40  ·  '+('наблюдаемое и модель' if ru else 'observed and modelled'),10)
            for i,r in enumerate(display):
                y=229+offset+29*i
                if i%2==0:
                    painter.fillRect(QRectF(0,y,width,28),QColor('#f1f5f4'))
                text(4,y,width*.50,28,label(r)+'  ['+r['row_id'][:8]+']',10)
                text(width*.51,y,width*.23,28,r.get('count_pair',number(r['value']))+' '+r['unit'],11,bold=True)
                cov=(r['covered']+'/'+r['expected']+' ') if r['expected'] else ''
                text(width*.75,y,width*.245,28,cov+caption(r['status'],lang),9)
            values=[r for r in data if r['value']!='']
            graph_ok=(key not in ('raw','background','amplitude','matched') or spec['scope']!='EXPERIMENT' and len({r['mode'] for r in values})<=1)
            drawing=special_chart(key,values)
            if drawing:
                from PySide6.QtSvg import QSvgRenderer
                renderer=QSvgRenderer(QByteArray(drawing.encode('utf-8')))
                renderer.setAspectRatioMode(Qt.KeepAspectRatio)
                top=242+offset+29*len(display)
                renderer.render(painter,QRectF(0,top,width,max(100,height-top-59)))
            elif key!='transfer' and graph_ok and len(values)>1 and len({r['unit'] for r in values})==1:
                nums=[float(r['value']) for r in values]
                lo,hi=min(0.,min(nums)),max(0.,max(nums))
                if hi>lo:
                    top=724
                    painter.setPen(QPen(QColor('#548086'),1))
                    painter.drawLine(60,top+89,int(width-22),top+89)
                    for i,v in enumerate(nums):
                        x=60+(width-82)*i/(len(nums)-1)
                        y=top+86-80*(v-lo)/(hi-lo)
                        painter.setBrush(QColor('#1b7c83'))
                        painter.drawEllipse(QRectF(x-3,y-3,6,6))
                    text(0,top-12,59,23,number(hi),10)
                    text(0,top+75,59,23,number(lo),10)
                    text(60,top+93,width-60,28,'Порядок строк таблицы' if ru else 'Table row order',10)
            if key=='fields' and p['detail']:
                drawing=field_variation(p['detail'])
                if drawing:
                    from PySide6.QtSvg import QSvgRenderer
                    new(p[lang],f'A{p["index"]:02d}   /   D · GEOMETRY')
                    text(0,102,width,42,'Точки — поля, кольца — объединённые CZI.' if ru else 'Dots show fields, rings show pooled CZI.',13)
                    renderer=QSvgRenderer(QByteArray(drawing.encode('utf-8')))
                    renderer.setAspectRatioMode(Qt.KeepAspectRatio)
                    renderer.render(painter,QRectF(0,160,width,min(height-225,width*.82)))
            if key=='transfer':
                from PySide6.QtSvg import QSvgRenderer
                for j,(title,drawing) in enumerate(transfer_matrices(p['detail'],lang,p['animals'])):
                    if j%3==0:
                        new(p[lang],f'A{p["index"]:02d}   /   transfer.csv')
                    top=105+int((height-168)/3)*(j%3)
                    text(0,top,width,24,title,15,bold=True)
                    renderer=QSvgRenderer(QByteArray(drawing.encode('utf-8')))
                    renderer.setAspectRatioMode(Qt.KeepAspectRatio)
                    renderer.render(painter,QRectF(0,top+28,width,min(225,(height-168)/3-30)))
            if key in DETAIL_COLUMNS:
                headers,detail_rows=detail_table(key,p['detail'],lang)
                for start in range(0,len(detail_rows),24):
                    new(p[lang],f'A{p["index"]:02d}   /   {key}.csv')
                    # Use the same pivot and units as HTML. The two address columns need more room.
                    address_width=.27 if key in ('pairs','factorial','cumulative') else .12
                    widths=[.22,address_width]+[(.78-address_width)/(len(headers)-2)]*(len(headers)-2)
                    x=0.
                    for col,frac in zip(headers,widths):
                        text(x,105,width*frac-3,42,col,10,bold=True)
                        x+=width*frac
                    for line,(_,cells) in enumerate(detail_rows[start:start+24]):
                        y=155+31*line
                        if line%2==0:
                            painter.fillRect(QRectF(0,y,width,30),QColor('#f1f5f4'))
                        x=0.
                        for cell,frac in zip(cells,widths,strict=True):
                            text(x+2,y,width*frac-4,30,cell,10)
                            x+=width*frac
            if key=='matched':
                for offset in range(0,len(p['detail']),26):
                    new(p[lang],f'A{p["index"]:02d}   /   matched.csv')
                    text(0,105,width,48,'Пара / животное / канал / режим / значение / поля' if ru else
                         'Pair / animal / channel / mode / value / fields',13)
                    for j,r in enumerate(p['detail'][offset:offset+26]):
                        animal=r['animal'] if r['metric'].startswith('LEFT') else r['series']
                        values=[r['animal']+' / '+r['series'],animal,r['target'],r['mode'][:12],
                                number(r['value'])+' '+r['unit'],r['covered']+'/'+r['expected']]
                        text(0,161+27*j,width,24,'    '.join(values),10)
        rows=spec['fields']
        for i in range(0,len(rows),34):
            new('Адреса полей' if ru else 'Field addresses','B   /   '+str(i+1)+'–'+str(min(i+34,len(rows))))
            text(0,92,width,18,'Поле / CZI / S    ·    Z: рекомендуемое / центральное / выбранное' if ru else
                 'Field / CZI / S    ·    Z: recommended / central / selected',10,bold=True)
            for offset,r in enumerate(rows[i:i+34]):
                selection=r['selectors']
                name=r['animal']+'   '+r['scene'][:18]+'   CZI '+r['czi'][:16]+'   S '+str(selection.get('S','—'))
                z='   /   '.join(planes_text(r['z_window'][k]) for k in ('recommended','central','selected'))
                text(0,113+23*offset,width*.66,22,name,10)
                text(width*.67,113+23*offset,width*.33,22,z,10)
        new('Редакции и архивы' if ru else 'Editions and archives','C   /   SHA-256')
        for i,(stage,digest) in enumerate(spec['ids'].items()):
            text(0,110+42*i,width,35,stage+'    '+digest,12)
        for i,r in enumerate(spec['history']):
            text(0,355+46*i,width,42,r['animal']+'    '+caption(r['status'],lang)+'    '+r['id'],11)
    finally:
        painter.end()
    return page


def main():
    app=QGuiApplication([])
    app.setApplicationName('COMPASS F08')
    path=Path(sys.argv[1])
    for job in json.loads(path.read_bytes()):
        out=path.parent/(job['stem']+'.pdf')
        pdf(out,job['data'],(out.parent/'tables.zip').read_bytes())


if __name__=='__main__':
    main()
