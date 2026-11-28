"""Autonomous HTML and PDF from the same frozen panel catalogue."""
from __future__ import annotations

import base64
from collections import defaultdict
from dataclasses import asdict
import gzip
import hashlib
import html
import json
import math
import mmap
from pathlib import Path
import re
import shutil
from zipfile import ZIP_DEFLATED, ZipFile
import zlib

from .analysis_contracts import (atomic_bytes, atomic_json, canonical, commit, file_hash,
                                 identity, inside, iter_rows, read, require, sealed, verify_commit, verify_sealed)
from .analysis_dataset_math import COHORTS, COUNTS, DEPTHS, DOMAINS, FILTERS, number
from .analysis_dataset_panels import AXES, COLORS, DEFAULT, GROUPS, NAMES, PANELS, matches, project

SCHEMA='compass.dataset-analysis-publication/1'
ASSETS=Path(__file__).parent/'assets'
ATTACHMENT='compass-numerical-tables.zip'
PLOT_LABELS={'ALL_IDS':'Все ID','WITHOUT_BAD':'Без BAD','WITHOUT_BAD_OR_CENSORED':'Без BAD и усеч.',
             'ALL_EXPECTED':'Все сцены','QC_SELECTED':'Состав QC','EXPLICIT_INCLUDE':'Явно оставлены',
             'EXPLICIT_EXCLUDE':'Исключены','INDIVIDUAL':'Индивидуально','GROUP':'Группой',
             'DEFAULT_RETAINED':'По умолчанию','ORIGIN_UNKNOWN':'Источник неизвестен'}


def _literal(data):
    return canonical(data).replace(b'<',b'\\u003c')


def _payload(path,callback,data):
    encoded=base64.b64encode(gzip.compress(data,compresslevel=3,mtime=0))
    atomic_bytes(path,callback.encode()+b'("'+encoded+b'");\n')


def _exact_rows(folder,snapshot,table):
    for part in snapshot['tables'].get(table,{}).get('shards',[]):
        manifest=dict(rows=part['rows'],shards=[part])
        for row_index,row in enumerate(iter_rows(folder/'tables',manifest)):
            yield row,[table,part['file'],row_index]


def _atlas(staging,folder,snapshot,boundary,*,materialize=True):
    """Stream each source table once. Only representative print points stay in RAM."""
    definitions={p.id:p for p in PANELS};rosters={k:set(v['scene_ids']) for k,v in snapshot['summary']['cohorts'].items()}
    representative=min(rosters['QC_SELECTED'] or rosters['ALL_EXPECTED'])
    choices={k:set() for k in AXES};objects={}
    if snapshot['tables'].get('CLUSTER_ASSIGNMENTS',{}).get('rows'):
        for row,ref in _exact_rows(folder,snapshot,'OBJECTS'):
            objects[row['object_key']]=([name for name,d in row['domains'].items() if d['P10']],
                [f for f in FILTERS if f==FILTERS[0] or row['P16']!='BAD' and (f==FILTERS[1] or not row['censored'])])
    by_table=defaultdict(list)
    for panel in PANELS:by_table[panel.table].append(panel)
    files=[];registry=[];prints={}
    for table,panels in by_table.items():
        boundary()
        buffers={p.id:[] for p in panels};chunks={p.id:[] for p in panels}
        sampled=defaultdict(int)
        counts={p.id:[0,0] for p in panels};prints.update({p.id:dict(rows=[],default_count=0) for p in panels})
        unavailable={p.id:defaultdict(int) for p in panels}
        def flush(pid):
            if buffers[pid]:
                name='points/'+pid+'-'+str(len(chunks[pid]))+'.js'
                _payload(staging/name,'registerPoints',_literal(buffers[pid]))
                chunks[pid].append(dict(file=name,rows=len(buffers[pid])))
                files.append(name);buffers[pid].clear()
        for i,(row,source) in enumerate(_exact_rows(folder,snapshot,table)):
            if i%64==0:boundary()
            if table=='CLUSTER_MODELS' and row.get('model_path'):
                model=verify_sealed(read(inside(folder,row['model_path'])),'compass.analysis-cluster/1')
                require(model['id']==row['model_id'],'DATASET_CLUSTER_CHANGED','Модель не совпала со снимком.')
                row=dict(row,BIC_candidates=model.get('candidates',[]))
            for panel in panels:
                for point in project(panel,row,source):
                    if panel.table=='CLUSTER_ASSIGNMENTS':
                        d,f=objects.get(point[5]['object_key'],([],[]))
                        point[5].update(domains=d,filters=f)
                    for k,v in point[3].items():
                        if isinstance(v,str):choices[k].add(v)
                    pid=panel.id;counts[pid][0]+=1
                    numeric=point[0] is not None and any(number(y) for y in point[1])
                    counts[pid][1]+=int(numeric)
                    if not numeric:unavailable[pid][point[5].get('reason') or 'ENDPOINT_UNAVAILABLE']+=1
                    # Set aside one field for physical XY and Q(z) print pages.
                    pick=dict(DEFAULT)
                    if panel.one_scene:
                        pick['scene_id']=representative
                        if not rosters['QC_SELECTED']:pick['cohort']='ALL_EXPECTED'
                    if pid=='SPATIAL-XY':pick['target']='488_soma'
                    if numeric and matches(panel,point,pick,rosters):
                        out=prints[pid];out['default_count']+=1
                        if materialize:
                            if len(out['rows'])<1200:out['rows'].append(point)
                        elif len(out['rows'])<8000:
                            axis=tuple(point[3].get(k) for k in ('target','family','mode','model_id'))
                            key=(pid,axis)
                            if sampled[key]<1200:
                                out['rows'].append(point);sampled[key]+=1
                    if materialize:
                        buffers[pid].append(point)
                        if len(buffers[pid])>=3000:flush(pid)
        for panel in panels:
            pid=panel.id;flush(pid)
            total,numeric=counts[pid]
            registry.append(dict(asdict(definitions[pid]),state='OBSERVED' if numeric else 'UNSUPPORTED',
                reason=None if numeric else next(iter(unavailable[pid]),'SOURCE_TABLE_UNAVAILABLE'),
                coverage=dict(total=total,numeric=numeric),chunks=chunks[pid],
                source_table=table,default_query=dict(DEFAULT),missing=dict(unavailable[pid])))
    registry.sort(key=lambda p:next(i for i,q in enumerate(PANELS) if q.id==p['id']))
    if materialize:
        names={part['file'] for p in registry for part in snapshot['tables'].get(p['source_table'],{}).get('shards',[])}
        for name in sorted(names):
            boundary()
            dest='exact/'+name+'.js'
            _payload(staging/dest,'registerExact',inside(folder/'tables',name).read_bytes())
            files.append(dest)
    return registry,prints,choices,files


def _table_zip(folder,staging,snapshot,boundary):
    """The PDF embeds the complete numeric closure, with identical bytes."""
    target=staging/ATTACHMENT
    numeric=verify_commit(folder,binding=dict(snapshot_id=snapshot['snapshot_id']),kind='DATASET_NUMERIC')
    with ZipFile(target,'w',compression=ZIP_DEFLATED,compresslevel=3,allowZip64=True) as z:
        for name in (*numeric['files'],'commit.json'):
            boundary();z.write(inside(folder,name),name)
    expected={**numeric['files'],'commit.json':file_hash(folder/'commit.json')}
    _verify_zip(target,expected,boundary)
    require(target.stat().st_size<=512*2**20,'DATASET_PDF_ATTACHMENT_LIMIT',
            'Таблицы превышают предел вложения PDF 512 МиБ.')
    return target,expected


def _verify_zip(path,expected,boundary):
    with ZipFile(path) as z:
        require(len(z.namelist())==len(expected) and set(z.namelist())==set(expected),
                'DATASET_PUBLICATION_CLOSURE','Состав числового приложения не совпал.')
        for name,h in expected.items():
            boundary()
            with z.open(name) as stream:
                sha=hashlib.sha256()
                for chunk in iter(lambda:stream.read(1<<20),b''):
                    sha.update(chunk)
            require(sha.hexdigest()==h,'DATASET_PUBLICATION_CLOSURE','Приложение содержит другие числа.',file=name)


def _verify_attachment(pdf,expected_sha,boundary,*,output=None):
    # Follow Qt's EmbeddedFiles name tree, Filespec and stream length. This
    # checks the attachment exposed to a reader, including indirect Length.
    with pdf.open('rb') as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as data:
        def obj(number):
            marker=b'\n'+number+b' 0 obj\n'
            found=data.find(marker)
            require(found>=0,'DATASET_PDF_ATTACHMENT','Объект PDF не найден.')
            return found+len(marker)
        def match(pattern,start,end=None):
            value=re.search(pattern,data[start:min(len(data),start+4096) if end is None else end])
            require(value,'DATASET_PDF_ATTACHMENT','Неверная структура числового приложения PDF.')
            return value
        embedded=data.rfind(b'/EmbeddedFiles',max(0,len(data)-(8<<20)))
        require(data[:5]==b'%PDF-' and embedded>=0,'DATASET_PDF_ATTACHMENT','В PDF нет числового приложения.')
        tree=obj(match(rb'/EmbeddedFiles\s+(\d+)\s+0 R',embedded)[1])
        filename=re.escape(b'\xfe\xff'+ATTACHMENT.encode('utf-16-be'))
        fs=obj(match(rb'/Names\s*\[\('+filename+rb'\)\s*(\d+)\s+0 R',tree)[1])
        start=obj(match(rb'/EF\s*<<\s*/F\s+(\d+)\s+0 R',fs)[1])
        end=data.find(b'stream',start,min(len(data),start+4096))
        require(end>start,'DATASET_PDF_ATTACHMENT','Неверный заголовок приложения PDF.')
        header=data[start:end]
        length_ref=match(rb'/Length\s+(\d+)(?:\s+(0 R))?',start,end)
        length=int(match(rb'^\s*(\d+)\s+endobj',obj(length_ref[1]))[1] if length_ref[2] else length_ref[1])
        offset=end+6
        if data[offset:offset+2]==b'\r\n':offset+=2
        elif data[offset:offset+1] in (b'\n',b'\r'):offset+=1
        digest=hashlib.sha256();inflate=zlib.decompressobj() if b'/FlateDecode' in header else None
        require(0<length<=512*2**20 and offset+length<=len(data),
                'DATASET_PDF_ATTACHMENT','Поток PDF усечён или превышает бюджет.')
        size=0
        def consume(block):
            nonlocal size
            size+=len(block)
            require(size<=512*2**20,'DATASET_PDF_ATTACHMENT_LIMIT','Числовое вложение превышает 512 МиБ.')
            digest.update(block)
            if output is not None:output.write(block)
        for i in range(offset,offset+length,1<<20):
            boundary();block=data[i:min(i+(1<<20),offset+length)]
            if inflate is None:consume(block)
            else:
                while block:
                    consume(inflate.decompress(block,1<<20))
                    block=inflate.unconsumed_tail
        require((inflate is None or inflate.eof and not inflate.unused_data)
                and (expected_sha is None or digest.hexdigest()==expected_sha),
                'DATASET_PDF_ATTACHMENT','SHA вложения PDF не совпал с числовым приложением.')


def _short(value,width=34):
    return str(value) if len(str(value))<=width else str(value)[:width-1]+'…'


def _fmt(value):
    return '—' if value is None else f'{value:.5g}' if type(value) is float else str(value)


def _pdf(path,attachment,registry,prints,snapshot,folder,boundary):
    from PySide6.QtCore import QByteArray, QLineF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen

    app=QGuiApplication.instance() or QGuiApplication(['compass-dataset-report','-platform','offscreen'])
    writer=QPdfWriter(str(path));writer.setTitle('COMPASS · Аналитическая сводка');writer.setCreator('COMPASS')
    writer.setPageSize(QPageSize(QPageSize.A4));writer.setPageOrientation(QPageLayout.Landscape);writer.setResolution(96)
    writer.addFileAttachment(ATTACHMENT,QByteArray(attachment.read_bytes()),'application/zip')
    painter=QPainter(writer);require(painter.isActive(),'DATASET_PDF_RENDER','Не удалось открыть PDF.')
    w,h=writer.width(),writer.height();ink=QColor('#14273f');muted=QColor('#46576b');teal=QColor('#127b73')
    page=0
    def write(x,y,width,height,value,size=11,color=ink,bold=False,wrap=False):
        font=QFont('DejaVu Sans',size);font.setBold(bold);painter.setFont(font);painter.setPen(color)
        flags=Qt.AlignLeft|Qt.AlignVCenter|(Qt.TextWordWrap if wrap else Qt.TextSingleLine)
        painter.drawText(QRectF(x,y,width,height),flags,str(value))
    def begin(section,title,scope):
        nonlocal page
        boundary()
        if page:require(writer.newPage(),'DATASET_PDF_RENDER','Ошибка новой страницы.')
        page+=1
        painter.fillRect(QRectF(0,0,w,9),teal)
        write(30,17,w-60,30,section,11,teal,True)
        write(30,47,w-60,62,title,23,ink,True,True)
        write(30,110,w-60,46,scope,10,muted,False,True)
        write(30,h-31,w-60,20,'COMPASS  ·  '+snapshot['snapshot_id'][:14]+'  ·  '+str(page),9,muted)
        painter.setPen(QPen(QColor('#d7e3e9')));painter.drawLine(QLineF(30,h-34,w-30,h-34))
    def plot(definition,points):
        if not points:
            write(35,178,w-70,77,'Числовой ряд для этой конфигурации отсутствует. '+(definition.get('reason') or
                  'Точные статусы по всем конфигурациям доступны в приложении.'),14,muted,False,True)
            return
        x0,y0,cw,ch=94,198,w-148,h-337
        xlabel=definition['x_unit'] or {'scene_id':'поля · порядок сохранённого roster','target':'канал',
                 'domain':'область','feature':'признак'}.get(definition['x'],'категория')
        x_values=list(dict.fromkeys(p[0] for p in points))
        continuous=all(number(x) for x in x_values)
        xmap={x:float(x) if continuous else float(i) for i,x in enumerate(x_values)}
        lo,hi=min(xmap.values()),max(xmap.values());dx=hi-lo or 1.
        yvals=[v for p in points for v in p[1] if number(v)]
        ylo,yhi=min(yvals),max(yvals)
        if definition['kind']=='bar':ylo=min(ylo,0);yhi=max(yhi,0)
        if ylo==yhi:ylo-=.5;yhi+=.5
        dy=yhi-ylo
        def pt(x,y):
            if not continuous and definition['kind'] in ('bar','box'):
                axis=(xmap[x]+.5)/len(xmap)
            else:
                axis=(xmap[x]-lo)/dx
            return x0+12+(cw-24)*axis,y0+ch-(y-ylo)*ch/dy
        for i in range(6):
            a=i/5;Y=y0+ch*(1-a)
            painter.setPen(QPen(QColor('#dae4ed')));painter.drawLine(QLineF(x0,Y,x0+cw,Y))
            write(30,Y-9,60,18,_fmt(ylo+a*dy),8,muted)
        painter.setPen(QPen(muted));painter.drawLine(QLineF(x0,y0,x0,y0+ch));painter.drawLine(QLineF(x0,y0+ch,x0+cw,y0+ch))
        labs=x_values if len(x_values)<=5 else [x_values[round(i*(len(x_values)-1)/4)] for i in range(5)]
        for x in labs:
            X,_=pt(x,ylo)
            write(max(31,min(w-140,X-20)),y0+ch+5,127,18,_short(PLOT_LABELS.get(x,x),20),8,muted)
        write(x0,y0-27,cw,21,definition['unit'],10,muted,True);write(x0,y0+ch+27,cw,18,xlabel,9,muted)
        groups=defaultdict(list)
        for x,ys,series,axes,source,extra in points:
            for j,v in enumerate(ys):
                if number(v):groups[series,j].append((x,v))
        if definition['kind']=='box':
            # Same P10/P25/median/P75/P90 fields as the interactive table.
            for i,(x,ys,series,axes,source,extra) in enumerate(points):
                if not all(number(v) for v in ys):continue
                X,L=pt(x,ys[0]);_,A=pt(x,ys[1]);_,M=pt(x,ys[2]);_,B=pt(x,ys[3]);_,H=pt(x,ys[4])
                X+=((i%5)-2)*7
                col=QColor(COLORS[i%len(COLORS)]);painter.setPen(QPen(col,1.3));painter.drawLine(QLineF(X,L,X,H))
                pale=QColor(col);pale.setAlpha(100);painter.fillRect(QRectF(X-5,B,10,max(1.,A-B)),pale)
                painter.drawLine(QLineF(X-6,M,X+6,M))
        else:
            for idx,((series,j),vals) in enumerate(groups.items()):
                color=QColor(COLORS[idx%len(COLORS)]);pen=QPen(color,1.4)
                scenario='40 мкм' in series
                if scenario:pen.setStyle(Qt.DashLine)
                painter.setPen(pen)
                last=None
                for x,v in sorted(vals,key=lambda q:xmap[q[0]]):
                    X,Y=pt(x,v)
                    if definition['kind']=='bar':
                        _,Y0=pt(x,0.);W=max(1.5,min(15.,cw/(max(1,len(groups))*max(1,len(x_values))*1.4)))
                        X+=(idx-(len(groups)-1)/2)*W
                        painter.fillRect(QRectF(X-W/2,min(Y,Y0),W-0.5,max(1.,abs(Y-Y0))),color)
                    else:
                        if last and definition['kind']=='line':painter.drawLine(QLineF(*last,X,Y))
                        painter.drawEllipse(QRectF(X-1.4,Y-1.4,2.8,2.8));last=(X,Y)
        for i,((series,j),vals) in enumerate(list(groups.items())[:9]):
            label=' · '.join(filter(None,(_short(series.replace('488_soma','TH').replace('647_soma','NeuN').replace('DAPI_nucleus','DAPI'),32),
                                         definition['ys'][j])))
            col=i%3;row=i//3
            write(44+col*(w-70)/3,y0+ch+51+row*17,(w-82)/3,16,_short(label,43),8,QColor(COLORS[i%len(COLORS)]))
        if len(groups)>9:write(45,h-56,w-90,15,'Все серии и исходные строки приведены в HTML и числовом приложении.',8,muted)
    locations={}
    try:
        s=snapshot['summary']
        begin('ОБЗОР · 1 датасет','Аналитическая сводка после QC',
              'Комплект '+snapshot['snapshot_id']+' · '+snapshot['environment']+' · biological n = 1')
        masks=f"{s['verified_units']} / {s['units']}" if s.get('missing_units') else s['units']
        cards=[('Сцены',s['scenes']),('Принятые маски',masks),('Объектные ID',s['objects']),
               ('Сцены QC',s['cohorts']['QC_SELECTED']['scenes']),('Нативный RAW',s['numeric_RAW_units']),
               ('Тканевая опора',s['tissue_units'])]
        for i,(label,v) in enumerate(cards):
            x=34+(i%3)*(w-66)/3;y=177+(i//3)*97
            painter.fillRect(QRectF(x,y,(w-80)/3-10,78),QColor('#ecf5f3'))
            write(x+14,y+8,250,40,v,25,teal,True);write(x+15,y+47,250,23,label,11)
        write(35,390,w-70,95,
              'Измерены обнаружения в полях, биологическое n = 1. Сценарий 40 мкм использует постоянную XY-площадь '
              'и наблюдаемую плотность по глубине. Статусы описывают доступность входов, геометрию и пригодность отдельных '
              'показателей. Числовое приложение содержит исходные строки и контрольные суммы.',13,ink,False,True)
        write(35,500,w-70,75,'По умолчанию QC_SELECTED · CORE · все ID · геометрические якоря. '
              'Панели с общей опорой имеют собственное обозначение области. Полные оси сравнения приведены в приложении.',
              11,muted,False,True)
        for definition in registry:
            pid=definition['id'];sample=prints[pid];rows=sample['rows'];locations[pid]=page+1
            scenario=' · наблюдение и модель 40 мкм' if pid.startswith('DEPTH-') else ''
            count_label=' · первые '+str(len(rows))+' из '+str(sample['default_count'])+' точек' if sample['default_count']>len(rows) else ''
            query=definition.get('domain') or 'CORE'
            if definition['one_scene'] and rows:query+=' · '+str(rows[0][3].get('scene_id') or '')
            begin(GROUPS[definition['group']]+'  /  '+pid,definition['title'],
                  'Опора '+query+scenario+' · '+definition['source_table']+
                  ' · числовые строки всех срезов '+str(definition['coverage']['numeric'])+count_label)
            plot(definition,rows)
        # Main poscene table, including exclusions and default/legacy decisions.
        summaries={}
        for row,ref in _exact_rows(folder,snapshot,'SUPPORTS'):
            if row['domain']=='CORE' and row['depth']==DEPTHS[0] and row['filter']==FILTERS[0]:
                summaries[row['scene_id'],row['target']]=row
        decisions=[row for row,ref in _exact_rows(folder,snapshot,'SCENES')]
        for first in range(0,len(decisions),21):
            begin('ПРИЛОЖЕНИЕ · СОСТАВ И CORE','Сцены, решения и наблюдаемый счёт',
                  'Исходные поля · геометрические якоря · толщина из закреплённых приобретённых слоёв')
            columns=(35,245,355,570,670,770,870)
            for x,value in zip(columns,('Сцена','Решение','Происхождение','TH','NeuN','DAPI','мкм³ · TH')):write(x,165,190,19,value,10,teal,True)
            for j,r in enumerate(decisions[first:first+21]):
                y=188+j*21;scene=r['scene_id']
                if j%2==0:painter.fillRect(QRectF(30,y-1,w-60,21),QColor('#edf3f8'))
                per=[summaries.get((scene,t),{}) for t in NAMES]
                fields=[_short(scene,27),r['decision'],r['decision_origin']]+[_fmt(d.get('N_anchor')) for d in per]+[_fmt(per[0].get('V'))]
                for x,value in zip(columns,fields):write(x,y,211,19,value,9)
        selected={}
        for row,ref in _exact_rows(folder,snapshot,'METRICS'):
            if row['metric_id'] in ('N','V','DENSITY') and row['count_rule']=='N_anchor' and row['domain']=='CORE':
                selected[row['cohort'],row['target'],row['filter'],row['depth'],row['metric_id']]=row['value']
        filter_names=('Все ID','Без BAD','Без BAD и усечённых')
        for cohort in COHORTS:
            begin('ПРИЛОЖЕНИЕ · СРАВНЕНИЕ','Состав, фильтр масок и толщина',
                  cohort+' · CORE · геометрические якоря · плотность в обнаружениях/мм³')
            columns=(35,125,360,475,588,733,884)
            labels=('Канал','Фильтр масок','N · CORE','N · 40 мкм','Плотность CORE','Плотность 40','V CORE, мкм³')
            for x,label in zip(columns,labels):write(x,170,175,24,label,10,teal,True)
            for i,(target,filt) in enumerate((t,f) for t in NAMES for f in FILTERS):
                y=203+i*37
                if i%2==0:painter.fillRect(QRectF(30,y-2,w-60,34),QColor('#edf3f8'))
                fields=[NAMES[target].split(' · ')[0],filter_names[FILTERS.index(filt)]]
                fields.extend(_fmt(selected.get((cohort,target,filt,depth,metric)))
                              for metric,depth in (('N',DEPTHS[0]),('N',DEPTHS[1]),('DENSITY',DEPTHS[0]),
                                                   ('DENSITY',DEPTHS[1]),('V',DEPTHS[0])))
                for x,value in zip(columns,fields):write(x,y,215,29,value,10)
            write(35,550,w-70,55,'Физическая опора одна для всех фильтров. Сценарные значения получены из посценовых '
                  'сумм с множителем 40 мкм. Доступность диагностики P16 приведена в начале отчёта.',10,muted,False,True)
        items=sorted(snapshot['tables'].items())
        for start in range(0,len(items),21):
            begin('ПРИЛОЖЕНИЕ · УКАЗАТЕЛЬ','Точные числовые таблицы',ATTACHMENT+'  ·  SHA256 '+file_hash(attachment))
            for j,(name,m) in enumerate(items[start:start+21]):
                y=166+j*22
                write(35,y,415,19,name,10,ink,True)
                write(470,y,300,19,str(m['rows'])+' строк · '+str(len(m['shards']))+' файлов',10,muted)
        painter.end()
    finally:
        if painter.isActive():painter.end()
        del painter,writer
    return locations,page


def read_publication(root,*,verify=True):
    root=Path(root);folder=root if (root/'publication.json').is_file() else root/'publication'
    bundle=read(folder/'publication.json')
    if bundle.get('schema')=='compass.dataset-analysis-publication/2':
        from .analysis_scenario_report import read_publication as read_scenarios
        return read_scenarios(folder,verify=verify)
    verify_sealed(bundle,SCHEMA)
    if verify:verify_commit(folder,binding=dict(snapshot_id=bundle['snapshot_id']),kind='DATASET_PUBLICATION')
    return bundle


def update_pointer(root,manifest):
    root=Path(root)
    atomic_json(root.parent/'latest-dataset.json',dict(snapshot_id=root.name,publication_id=manifest['id'],
        path=str((root/'publication/publication.json').relative_to(root.parent))))


def publish(root,snapshot,boundary,before_commit=lambda:None):
    root=Path(root);folder=root/'snapshot';staging=root/'publication.staging';staging.mkdir(exist_ok=True)
    registry,prints,choices,files=_atlas(staging,folder,snapshot,boundary)
    attachment,exact_files=_table_zip(folder,staging,snapshot,boundary);files.append(ATTACHMENT)
    attachment_sha=file_hash(attachment)
    pdf=staging/'report.pdf';page_index,number_pages=_pdf(pdf,attachment,registry,prints,snapshot,folder,boundary)
    _verify_attachment(pdf,attachment_sha,boundary);files.append('report.pdf')
    for item in registry:item['pdf_page']=page_index[item['id']]
    options=dict(choices)
    options.update(cohort=COHORTS,domain=DOMAINS,filter=FILTERS,count_rule=COUNTS,depth=DEPTHS, target=tuple(NAMES))
    data=dict(schema=SCHEMA,snapshot=snapshot['snapshot_id'],environment=snapshot['environment'],
        owner_acceptance=snapshot['owner_acceptance'],summary=snapshot['summary'],panels=registry,
        groups=GROUPS,defaults=DEFAULT,options={k:list(v) if isinstance(v,tuple) else sorted(v) for k,v in options.items()},
        colors=COLORS,targets=NAMES,
        tables={name:dict(rows=t['rows'],shards=t['shards']) for name,t in snapshot['tables'].items()})
    atomic_bytes(staging/'catalog.js',b'window.dataset='+_literal(data)+b';\n')
    for asset,dest in (('dataset-report.html','report.html'),('dataset-report.js','report.js'),
                       ('dataset-report.css','report.css')):
        shutil.copyfile(ASSETS/asset,staging/dest)
    files.extend(('catalog.js','report.html','report.js','report.css'))
    manifest=sealed(dict(schema=SCHEMA,snapshot_id=root.name,numeric_id=snapshot['id'],
        numeric_commit=file_hash(folder/'commit.json'),renderer=identity({n:file_hash(staging/n) for n in ('report.html','report.js','report.css')}),
        HTML='report.html',PDF='report.pdf',pages=number_pages,panels=registry,
        attachment=dict(file=ATTACHMENT,sha256=attachment_sha,files=exact_files),
        scientific_qualification=False))
    atomic_json(staging/'publication.json',manifest);files.append('publication.json')
    # Validate before the single public rename. The long render is recoverable
    # from a separate numeric commit and never exposes a partial PDF/HTML pair.
    commit(staging,files,binding=dict(snapshot_id=root.name),kind='DATASET_PUBLICATION')
    before_commit();boundary()
    published_files=set(files)|{'commit.json'}
    for file in staging.rglob('*'):
        if file.is_file() and str(file.relative_to(staging)) not in published_files:
            file.unlink()
    from .analysis_dataset import durable_rename
    durable_rename(staging,root/'publication')
    update_pointer(root,manifest)
    return manifest


def article_project_summary(snapshot, animal, options, rows):
    """Project view of the four-animal release, including its confirmed QC scenarios."""
    from .article_release_render import compile_panels
    from .analysis_scenario_report import article_scenario_panels
    require(animal in snapshot['projects'], 'ARTICLE_RELEASE_ROSTER')
    return article_scenario_panels(snapshot, animal, compile_panels(snapshot, animal, options, rows))
