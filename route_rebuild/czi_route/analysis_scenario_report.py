"""Scenario publication with a verified numerical attachment and shared figures."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import shutil
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZipFile

from . import analysis_dataset as D
from . import analysis_dataset_report as P
from . import analysis_scenarios as S
from . import analysis_scenario_panels as panels
from .analysis_scenario_views import build_views
from .analysis_scenario_graphics import render
from .analysis_contracts import (atomic_bytes, atomic_json, commit, file_binding, file_hash, identity,
                                 inside, iter_rows, read, require, sealed, verify_commit, verify_sealed, write_rows)
from .analysis_dataset_math import number

SCHEMA='compass.dataset-analysis-publication/2'
FINGERPRINT=('analysis_scenario_report.py','analysis_scenario_panels.py','analysis_scenario_graphics.py',
             'analysis_scenario_views.py','analysis_scenario_raw.py','analysis_dataset_report.py','analysis_dataset_panels.py',
             'assets/scenarios.html','assets/scenarios.css','assets/scenarios.js','assets/scenario-math.js')
ASSETS=Path(__file__).parent/'assets'


def renderer_sources():
    return {name:file_hash(Path(__file__).parent/name) for name in FINGERPRINT}


def publish_saved(root,output,job,seconds):
    """Build an addressed publication without writing to the saved numeric run."""
    root,output,job=(Path(p).resolve() for p in (root,output,job))
    require(type(seconds) is int and 0<seconds<=604800,'SCENARIO_TIME','Укажите бюджет от 1 секунды до 7 дней.')
    require(not job.is_relative_to(root) and not output.is_relative_to(root),'SCENARIO_PUBLICATION_OUTPUT',
            'Выберите отдельное хранилище для новой публикации.')
    with D._writer(job/'owner.lock'):
        atomic_json(job/'budget.json',dict(seconds=seconds,deadline_utc=time.time()+seconds))
        progress=S.Progress(job,1);progress.phase='PUBLICATION';progress.save()
        try:
            progress()
            _,numeric=S.read_scenarios(root)
            locations=read(root/'locations.json')
            index=output/'scenario_publications'
            renderer=identity(renderer_sources())
            delivery=inside(index,numeric['run_id']+'/'+renderer)
            delivery.mkdir(parents=True,exist_ok=True)
            progress.storage=delivery;progress()
            value=publish_report(root,locations,progress,delivery=delivery)
            require(value['renderer']==renderer and value['numeric_id']==numeric['id'],
                    'SCENARIO_PUBLICATION_CLOSURE','Публикация относится к другой редакции.')
            atomic_json(index/'latest.json',dict(path=str(delivery.relative_to(index)),
                numeric_root=str(root),numeric_id=numeric['id'],publication_id=value['id']))
            progress.completed=1
            return progress.save('COMPLETE',numeric_id=numeric['id'],publication_id=value['id'],
                                 publication_path=str(delivery/'publication'))
        except D.A.Held as error:
            return progress.save(error.state,error.reason)
        except Exception as error:
            progress.save('ERROR',getattr(error,'code',type(error).__name__),message=str(error))
            raise


def latest_saved(output):
    index=Path(output)/'scenario_publications'
    pin=read(index/'latest.json')
    delivery=inside(index,pin['path'])
    value=read_publication(delivery,verify=False)
    require(value['id']==pin['publication_id'] and value['numeric_id']==pin['numeric_id'],
            'SCENARIO_PUBLICATION_CLOSURE','Указатель последней публикации устарел.')
    root=Path(pin['numeric_root'])
    if (root/'numeric/scenarios.json').is_file():
        _,numeric=S.read_scenarios(root,verify=False)
        require(numeric['id']==value['numeric_id'] and numeric['run_id']==value['run_id'],
                'SCENARIO_PUBLICATION_CLOSURE','Публикация относится к другим числам.')
    else:
        root=delivery
    return root,delivery/'publication'


def _exact_attachment(staging,root,numeric,parent,snapshot,files,boundary,*,media):
    srcs={}
    for prefix,folder,binding,kind in (
        ('parent',parent,dict(snapshot_id=snapshot['snapshot_id']),'DATASET_NUMERIC'),
        ('scenarios',root,dict(run_id=numeric['run_id'],parent=numeric['parent']),'SCENARIOS_NUMERIC')):
        c=verify_commit(folder,binding=binding,kind=kind)
        srcs.update({prefix+'/'+n:(inside(folder,n),h) for n,h in c['files'].items()})
        srcs[prefix+'/commit.json']=(folder/'commit.json',file_hash(folder/'commit.json'))
    srcs.update({n:(inside(staging,n),file_hash(inside(staging,n))) for n in files})
    dest=media/P.ATTACHMENT
    with ZipFile(dest,'w',compression=ZIP_DEFLATED,compresslevel=3,allowZip64=True) as archive:
        for n,(p,_) in srcs.items():
            boundary();archive.write(p,n)
    expected={n:h for n,(_,h) in srcs.items()}
    require(dest.stat().st_size<=512*2**20,'DATASET_PDF_ATTACHMENT_LIMIT',
        'Числовые таблицы превышают предел вложения PDF 512 МиБ.')
    P._verify_zip(dest,expected,boundary)
    return dest,expected


def _parent_html(staging,locations,snapshot,boundary):
    pin=locations.get('publication')
    if not pin:return None,[]
    path=Path(pin['path']);folder=path.parent
    manifest=verify_sealed(read(path),P.SCHEMA)
    require(file_binding(path)==pin and manifest['numeric_id']==snapshot['id']
        and manifest['snapshot_id']==snapshot['snapshot_id'],'SCENARIO_PARENT_PUBLICATION','Чужой исходный отчёт.')
    previous=verify_commit(folder,binding=dict(snapshot_id=snapshot['snapshot_id']),kind='DATASET_PUBLICATION')
    saved=[]
    for n,h in previous['files'].items():
        boundary()
        src=inside(folder,n);dst=staging/'parent'/n
        dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,dst);require(file_binding(dst)['sha256']==h,'SCENARIO_PARENT_PUBLICATION','Исходный HTML изменился.')
        saved.append('parent/'+n)
    shutil.copyfile(folder/'commit.json',staging/'parent/commit.json')
    saved.append('parent/commit.json')
    return manifest['id'],saved


def _pdf(path,attachment,frames,numeric,boundary):
    from PySide6.QtCore import QByteArray, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QGuiApplication, QPageLayout, QPageSize, QPainter, QPdfWriter
    from PySide6.QtSvg import QSvgRenderer

    app=QGuiApplication.instance() or QGuiApplication(['compass-scenarios','-platform','offscreen'])
    w=QPdfWriter(str(path));w.setTitle('COMPASS · Сценарии анализа датасета');w.setCreator('COMPASS')
    w.setPageSize(QPageSize(QPageSize.A4));w.setPageOrientation(QPageLayout.Landscape);w.setResolution(96)
    w.addFileAttachment(P.ATTACHMENT,QByteArray(attachment.read_bytes()),'application/zip')
    painter=QPainter(w);require(painter.isActive(),'SCENARIO_PDF','Не удалось открыть PDF.')
    width,height=w.width(),w.height()
    ink=QColor('#173249');accent=QColor('#157369')
    def draw(text,x,y,bw,bh,size=12,*,bold=False,color=ink):
        f=QFont('DejaVu Sans',size);f.setBold(bold);painter.setFont(f);painter.setPen(color)
        painter.drawText(QRectF(x,y,bw,bh),Qt.AlignLeft|Qt.AlignVCenter|Qt.TextWordWrap,str(text))
    try:
        draw('COMPASS ANALYSIS   /   ОДИН ДАТАСЕТ',44,41,width-88,31,15,bold=True,color=accent)
        draw('Аналитическая сводка и сценарии',44,100,width-88,78,35,bold=True)
        draw(f"{numeric['scenes']} сцен   ·   {numeric['units']} поканальных единиц   ·   {numeric['objects']} исходных ID",44,193,width-88,60,20)
        draw('Сценарии · сравнение составов, наблюдения и модели 40 мкм.\n'
             'Исходные измерения · графики закреплённого Analysis.\n'
             'Доступность · отдельные значения, причины пропусков и границы пересчёта.',
             44,262,width-88,133,15)
        draw('Биологический n = 1. Результаты описывают сохранённые обнаружения и наблюдаемый сигнал.',44,420,width-88,56,13)
        draw('Исходный Analysis  '+numeric['parent']['snapshot_id']+'\nСценарный снимок  '+numeric['id'],
             44,height-131,width-88,90,9,color=accent)
        for i,p in enumerate(frames,2):
            boundary();require(w.newPage(),'SCENARIO_PDF','Ошибка новой страницы PDF.')
            painter.fillRect(QRectF(0,0,width,7),accent)
            draw(p['section']+'   /   '+p['panel_id'],34,17,width-68,23,10,bold=True,color=accent)
            draw(p['title'],34,42,width-68,63,22,bold=True)
            draw(p['scope'],34,109,width-68,42,10)
            svg=QSvgRenderer(QByteArray(p['svg'].encode()))
            require(svg.isValid(),'SCENARIO_PDF','Повреждена общая векторная панель.')
            bw=min(width-68,(height-230)*1000/408)
            svg.render(painter,QRectF((width-bw)/2,155,bw,bw*408/1000))
            n=len(p.get('entries',p['points']))
            foot=' · '.join(x for x in (p['unit'],f"{n} показано",p.get('reason')) if x)
            draw(foot,34,height-70,width-68,24,9)
            draw(f"COMPASS  ·  {numeric['id'][:16]}  ·  {i}",34,height-33,width-68,19,9,color=accent)
    finally:
        painter.end()


def _html_tables(staging,table_folder,numeric,boundary,*,prefix='',selected=None):
    files=[];tables={}
    for name,manifest in numeric['tables'].items():
        chunks=[]
        for part in manifest['shards']:
            if selected is not None and part['file'] not in selected:continue
            boundary()
            path='exact/'+prefix+part['file']+'.js'
            P._payload(staging/path,'scenarioChunk',(table_folder/part['file']).read_bytes())
            chunks.append(dict(file=path,shard=part['file'],rows=part['rows']))
            files.append(path)
        if chunks or selected is None:
            key='Исходные / '+name if prefix=='parent/' else name
            tables[key]=dict(rows=sum(r['rows'] for r in chunks),chunks=chunks)
    return tables,files


def _manifest(frames,numeric,attachment):
    sha=file_hash(attachment)
    for p in frames:
        yield dict(panel_id=p['panel_id'],frame_id=p['frame_id'],title=p['title'],state=p['state'],
            reason=p['reason'],scope=p['scope'],section=p['section'],kind=p['kind'],pdf_page=p['pdf_page'],queries=p['query'],
            points=len(p['points']),source_refs=p['source_refs'],source_refs_all=p.get('source_refs_all',[]),
            svg_sha256=p['svg_sha256'],attachment_tables_sha256=sha,numeric_id=numeric['id'])


def _index_frame(p,i):
    p['svg']=render(p)
    p['frame_id']=f"{p['panel_id']}-{i:03d}"
    p['svg_sha256']=sha256(p['svg'].encode()).hexdigest()
    scenario_ids={sid for pt in p['points'] for sid in pt.get('scenario_ids',())}
    scenario_ids.update(pt['scenario_id'] for pt in p['points'] if pt.get('scenario_id'))
    p['query']=dict(metric_sources=sorted({x[0] for x in p['source_refs']}),
        scenario_ids=sorted(scenario_ids),
        scope=p['scope'],unit=p['unit'],kind=p['kind'])
    return p


def _compact(frames):
    charts=[];ledger=[]
    for p in frames:
        values=[pt for pt in p['points'] if number(pt['value'])]
        p['points']=values
        distinct={(pt.get('x'),pt.get('y'),pt.get('series')) for pt in values}
        if len(distinct)>1 or p['kind']=='box' and values and len(set(values[0]['quantiles']))>1:
            charts.append(p)
            continue
        status='SCALAR' if values else 'UNSUPPORTED'
        val=values[0] if values else None
        detail=(panels.formatted(val['value'])+' '+p['unit'] if val else panels.reason(p.get('reason'))
                if p.get('reason') else 'Числа для этой конфигурации отсутствуют')
        ledger.append(dict(label=p['title'],detail=detail,panel_id=p['panel_id'],scope=p['scope'],
                           section=p['section'],state=status,value=val and val['value'],unit=p['unit'],
                           reason=p.get('reason'),ref=val and val.get('ref')))
    return charts,ledger


def _table_views(staging,rows):
    manifests={}
    for name,rr in rows.items():
        manifests[name]=write_rows(staging/'report-tables',name.lower(),rr,max_rows=500)
    return manifests


def _endpoint_coverage(views,recipes):
    chosen=set(panels._pick(recipes).values())
    labels={r['scenario_id']:r['label'] for r in recipes}
    names={'NATIVE_RAW_HISTOGRAMS':'Воксельное распределение RAW',
           'SPATIAL_CURVES':'Пространственные кривые',
           'NEUN_DAPI_LINKS':'Связи NeuN–DAPI',
           'TH_IN_NEUN':'TH внутри масок NeuN'}
    for r,ref in views.get('VIEW_ENDPOINT_COVERAGE',()):
        sid=r['scenario_id'];endpoint=r['endpoint']
        if sid not in chosen or endpoint not in names:continue
        state=r['state'];detail=panels.reason(r['reason']) if r.get('reason') else state
        if endpoint=='SPATIAL_CURVES' and r.get('scenes'):
            detail=f"Сохранённые поля: {len(r['scenes'])}"
            if r['changed_units']:detail+=f" · изменено единиц: {len(r['changed_units'])}"
        if r.get('part'):detail=r['part']+' · '+detail
        if endpoint in ('NEUN_DAPI_LINKS','TH_IN_NEUN'):
            detail=f"{r['numeric']}/{r['expected']} · "+detail
        yield dict(label=names[endpoint]+' · '+labels[sid],detail=detail,state=state,
                   section='Сценарии',scope=r['domain'],reason=r.get('reason'),ref=ref,scenario_id=sid)
    for r,ref in views.get('VIEW_RAW_HISTOGRAMS',()):
        if r['state'] in ('OBSERVED','VALID_EMPTY'):continue
        for sid in chosen.intersection(r['scenario_ids']):
            c=r['coverage']
            yield dict(label='RAW '+r['part']+' · '+panels.caption(r['target'])+' · '+labels[sid],
                       detail=f"{c['numeric']}/{c['expected']} единиц · {r['state']}",
                       state=r['state'],scope=r['domain'],section='Сценарии',
                       reason=r.get('reason'),ref=ref,scenario_id=sid)


def _coverage_frames(ledger,recipes):
    compact=[dict(label=r['label'],detail=f"{r['summary'].get('retained')} сцен · {r['summary']['removed_objects']} ID"
                  if not r['summary'].get('reason') else panels.reason(r['summary']['reason'])) for r in recipes]
    for pid,title,entries,scope in (
        ('RECIPE-REGISTER','Составы и фильтры сценариев',compact,
         'Количество сохранённых сцен и число удалённых ID. Причины и все оси приведены в точных строках.'),
        ('COVERAGE-REGISTER','Покрытие измерений',ledger,
         'Недоступные конфигурации и отдельные значения. Полный реестр с адресами строк доступен в HTML и ZIP.')):
        for i in range(0,len(entries),12):
            yield panels.page(pid,title,scope,[],kind='ledger',section='Доступность',
                              entries=entries[i:i+12]) | dict(state='INVENTORY')


def _assign_pages(frames):
    # Keep each scientific panel in print. Repeated baseline facets remain in
    # HTML; RAW distributions keep every acquisition family on its own scale.
    keep_all={'RAW-DISTRIBUTION','RAW-CDF','CLUSTER-PCA'}
    seen=set();printed=[]
    for p in frames:
        pid=p['panel_id']
        if p['section']=='Исходные измерения' and pid in seen and pid not in keep_all:
            p['pdf_page']=None
        else:
            p['pdf_page']=len(printed)+2
            printed.append(p)
        seen.add(pid)
    return printed


def read_publication(root,*,verify=True):
    path=Path(root);folder=path/'publication' if (path/'publication').is_dir() else path
    v=verify_sealed(read(folder/'publication.json'),SCHEMA)
    if verify:
        if v.get('renderer_sources'):
            require(identity(v['renderer_sources'])==v['renderer'],'SCENARIO_RENDERER_CHANGED','Не совпал манифест рендерера.')
        c=verify_commit(folder,binding=dict(run_id=v['run_id'],numeric_id=v['numeric_id']),kind='SCENARIOS_PUBLICATION')
        for n in (v['HTML'],v['PDF'],v['attachment']['file'],v['panel_manifest']['file']):
            require(n in c['files'],'SCENARIO_PUBLICATION_CLOSURE','Отсутствует обязательный файл отчёта.')
        require(c['files'][v['attachment']['file']]==v['attachment']['sha256']
            and c['files'][v['panel_manifest']['file']]==v['panel_manifest']['sha256'],
            'SCENARIO_PUBLICATION_CLOSURE','Изменились таблицы или каталог панелей.')
        extra=v.get('report_tables')
        if extra:
            require(c['files'].get(extra['file'])==extra['sha256'],
                    'SCENARIO_PUBLICATION_CLOSURE','Изменился каталог пересчитанных таблиц.')
    return v


def publish_report(root,locations,boundary,*,delivery=None):
    delivery=Path(delivery or root)
    with D._writer(delivery/'publisher.lock'):
        return _publish_report(root,locations,boundary,delivery)


def _publish_report(root,locations,boundary,delivery):
    if (delivery/'publication').exists():
        existing=read_publication(delivery)
        require(existing['numeric_commit']==file_hash(root/'numeric/commit.json'),'SCENARIO_PUBLICATION_CLOSURE',
                'В каталоге уже опубликована другая численная редакция.')
        return existing
    numeric_root,numeric=S.read_scenarios(root)
    parent,snapshot=D.read_snapshot(locations['parent'])
    require(S._ref(parent,snapshot)==numeric['parent'],'SCENARIO_PARENT_CHANGED','Другой исходный отчёт.')
    stage=delivery/'publication.staging'
    if stage.exists():shutil.rmtree(stage)
    stage.mkdir();(stage/'exact').mkdir()
    sources=renderer_sources()
    recipes=list(S.rows(numeric_root,numeric,'SCENARIO_RECIPES'))
    view_tables=_table_views(stage,build_views(numeric_root,numeric,parent,snapshot,boundary))
    # Readers can reopen these report tables without the original location.
    views={}
    for name,m in view_tables.items():
        views[name]=[(r,[name,part['file'],i]) for part in m['shards']
                     for i,r in enumerate(iter_rows(stage/'report-tables',dict(rows=part['rows'],shards=[part])))]
    charts,ledger=_compact((*panels.scenario_panels(numeric_root,numeric,views,boundary,parent=parent,snapshot=snapshot),
                            *panels.baseline_panels(parent,snapshot,boundary)))
    ledger.extend(_endpoint_coverage(views,recipes))
    view_tables.update(_table_views(stage,dict(VIEW_FIGURE_COVERAGE=ledger)))
    frames=[_index_frame(p,i) for i,p in enumerate([*charts,*_coverage_frames(ledger,recipes)],1)]
    printed=_assign_pages(frames)
    # The attachment contains the immutable chart queries; its own SHA and
    # PDF page addresses are linked by the external publication manifest.
    qname='panel-queries.json'
    atomic_json(stage/qname,[dict(frame_id=p['frame_id'],panel_id=p['panel_id'],
        sources=p['source_refs'],all_sources=p.get('source_refs_all',[]),query=p['query'],
        svg_sha256=p['svg_sha256'],pdf_page=p['pdf_page']) for p in frames])
    # Rendering and verification read the same large attachment repeatedly.
    # When delivery is on another filesystem, use bounded local work space.
    use_local=stage.stat().st_dev!=root.stat().st_dev and shutil.disk_usage(root).free>=1400*2**20
    media_context=tempfile.TemporaryDirectory(prefix='print-',dir=root) if use_local else nullcontext(stage)
    table_files=['report-tables/'+part['file'] for m in view_tables.values() for part in m['shards']]
    view_manifest='report-tables.json'
    atomic_json(stage/view_manifest,dict(parent=numeric['parent'],numeric_id=numeric['id'],tables=view_tables))
    with media_context as location:
        media=Path(location)
        attachment,expected=_exact_attachment(stage,numeric_root,numeric,parent,snapshot,
                                               [qname,view_manifest,*table_files],boundary,media=media)
        pdf=media/'report.pdf';_pdf(pdf,attachment,printed,numeric,boundary)
        sha=file_hash(attachment);P._verify_attachment(pdf,sha,boundary)
        manifest_rows=list(_manifest(frames,numeric,attachment))
        if media!=stage:
            for item in (attachment,pdf):
                boundary();target=stage/item.name;shutil.copyfile(item,target)
                require(file_hash(target)==file_hash(item),'SCENARIO_PUBLICATION_CLOSURE',
                        'Числа или PDF изменились при переносе на диск публикации.')
    attachment=stage/P.ATTACHMENT
    mname='panel-manifest.json'
    atomic_json(stage/mname,sealed(dict(schema='compass.dataset-panel-manifest/1',table='PANEL_MANIFEST',
        numeric_id=numeric['id'],attachment_sha256=sha,rows=manifest_rows)))
    exact,shards=_html_tables(stage,numeric_root/'tables',numeric,boundary)
    report_tables,report_chunks=_html_tables(stage,stage/'report-tables',dict(tables=view_tables),boundary,prefix='report/')
    parent_parts={ref[1] for p in frames for ref in p['source_refs'] if ref[0].startswith('Исходные / ')}
    parent_parts.update(r['ref'][1] for r in ledger if r.get('ref') and r['ref'][0].startswith('Исходные / '))
    parent_tables,parent_chunks=_html_tables(stage,parent/'tables',snapshot,boundary,prefix='parent/',selected=parent_parts)
    exact.update(report_tables);exact.update(parent_tables)
    prior,prior_files=_parent_html(stage,locations,snapshot,boundary)
    assets=[]
    for name in ('scenarios.html','scenarios.css','scenarios.js','scenario-math.js'):
        dst='report.html' if name.endswith('.html') else name
        atomic_bytes(stage/dst,(ASSETS/name).read_bytes());assets.append(dst)
    package=dict(run_id=numeric['run_id'],numeric_id=numeric['id'],scenes=numeric['scenes'],units=numeric['units'],
        objects=numeric['objects'],queue_id=numeric['queue_id'],environment=numeric['environment'],tables=exact,
        recipes=recipes,frames=frames,ledger=ledger,
        parent_html='parent/report.html' if prior else None,parent_id=numeric['parent']['snapshot_id'])
    P._payload(stage/'catalogue.js','scenarioCatalogue',P._literal(package))
    files=[qname,mname,view_manifest,attachment.name,'report.pdf','catalogue.js',*assets,*shards,*prior_files,
           *table_files,*report_chunks,*parent_chunks]
    require(sources==renderer_sources(),'SCENARIO_RENDERER_CHANGED','Рендерер изменился во время печати.')
    renderer=identity(sources)
    value=sealed(dict(schema=SCHEMA,run_id=numeric['run_id'],snapshot_id=numeric['parent']['snapshot_id'],
        numeric_id=numeric['id'],numeric_commit=file_hash(numeric_root/'commit.json'),renderer=renderer,renderer_sources=sources,
        parent=numeric['parent'],parent_publication_id=prior,HTML='report.html',PDF='report.pdf',
        pages=1+len(printed),attachment=dict(file=attachment.name,sha256=sha,files=expected),
        report_tables=dict(file=view_manifest,sha256=file_hash(stage/view_manifest)),
        panel_manifest=dict(file=mname,sha256=file_hash(stage/mname),rows=len(manifest_rows)),
        scientific_qualification=False))
    atomic_json(stage/'publication.json',value)
    commit(stage,[*files,'publication.json'],binding=dict(run_id=numeric['run_id'],numeric_id=numeric['id']),
           kind='SCENARIOS_PUBLICATION')
    boundary();D.durable_rename(stage,delivery/'publication')
    if delivery==root:
        atomic_json(root.parent/'latest-scenarios.json',dict(run_id=root.name,publication_id=value['id']))
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--numeric-run',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--job',required=True)
    parser.add_argument('--seconds',type=int,default=7200)
    args=parser.parse_args()
    result=publish_saved(args.numeric_run,args.output,args.job,args.seconds)
    print(result,flush=True)
    return 0 if result['state'] in ('COMPLETE','PAUSED','CANCELLED') else 1


if __name__=='__main__':
    raise SystemExit(main())


def article_scenario_panels(snapshot, animal, panels):
    """Keep the exact cohort edition with each project-scenario table."""
    group = snapshot['cohorts'][animal]
    for panel in panels:
        panel['cohort_id'] = group['cohort_id']
        panel['reviewed_fields'] = None if group['selected'] is None else len(group['selected'])
    return panels
