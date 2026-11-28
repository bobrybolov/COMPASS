"""Additive P11 releases. Snapshot creation never changes producing P09/P10 jobs."""
from __future__ import annotations
import base64,csv,io,json,os,re,shutil,stat,subprocess,sys,tempfile,uuid,zipfile
from pathlib import Path,PurePosixPath
from .core import RouteError,atomic_json,atomic_bytes,file_hash,identity
from .project import now
from .datasets import inside
from .report_data import capture,assert_unchanged,validate_payload,source_state,BASE,SCHEMA
from .report_render import overview

RENDER_PROFILE='LOCAL_PLOTLY_QT_V4'
LIMIT=128*1024**2
FILE_LIMIT=32*1024**2

def _path(root,name):
    if not isinstance(name,str) or '\\' in name or ':' in name or name.startswith('/') or any(p in ('','..','.') for p in name.split('/')):
        raise RouteError('REPORT_UNSAFE_PATH','Недопустимый путь в пакете отчёта.')
    return inside(root,name)

def _descriptor(root,path):return {'sha256':file_hash(path),'bytes':path.stat().st_size}

def _csv(path,rows,*,modern=False):
    columns=list(dict.fromkeys(k for r in rows for k in r)) or ['state','reason']
    stream=io.StringIO(newline='');writer=csv.DictWriter(stream,columns);writer.writeheader()
    for row in rows:
        values={k:json.dumps(v,ensure_ascii=False,allow_nan=False) if isinstance(v,(dict,list)) else '' if v is None else v for k,v in row.items()}
        # Prevent spreadsheet formulas in user-controlled titles/paths.
        writer.writerow({k:("'"+v if isinstance(v,str) and (v.lstrip() if modern else v).startswith(('=','+','-','@')) else v) for k,v in values.items()})
    atomic_bytes(path,('\ufeff'+stream.getvalue()).encode('utf-8'))

def report_tables(data):
    """One frozen logical table inventory; ordering of JSON object keys is irrelevant."""
    return {'primary':data['primary']['units'],
            'bindings':[{k:v for k,v in r.items() if k!='specification'} for r in data['charts']],
            'objects':[dict(key=o['key'],unit_key=o['unit_key'],target=o['target'],source=o['source'],id=o['metrics']['id'],
                core_volume_um3=o['metrics']['core']['volume_um3'],context_volume_um3=o['metrics']['context']['volume_um3'],
                observed_complete=o['metrics']['observed_complete'],surface_area_um2=o['metrics']['surface']['area_um2'],
                native_raw_mean=(o['metrics']['fluorescence'].get('core') or {}).get('mean'),scientific_model_C=False) for o in data['objects']]}

def report_selection(data):
    return {'schema':'czi-route.report-selection/1','snapshot_id':data['id'],'row_keys':[o['key'] for o in data['objects']],
            'primary_expected':data['primary']['expected'],'scientific_model_C':False,'biological_n':1}

def validation_record(data):
    return {'schema':'czi-route.report-validation/1','snapshot_id':data['id'],
            'scope':'INTERNAL_CONSISTENCY_NOT_SCIENTIFIC_QUALIFICATION',
            'primary_expected':data['primary']['expected'],'primary_completed':0,'primary_objects':None,
            'engineering_object_rows':len(data['objects']),
            'tables':{k:len(v) for k,v in report_tables(data).items()},
            'charts':{state:sum(c['state']==state for c in data['charts']) for state in ('PARTIAL','NO_DATA','NOT_RUN')},
            'optional_cache_descriptors':sum(bool(u.get('view_cache')) for u in data['units']),
            'checks':['CSV_JSON_vs_snapshot','ledger_partition_and_namespaces','atlas_embedded_bytes_and_manifest',
                      'mesh_source_hash','trusted_offline_HTML','renderer_receipt_and_required_hashes'],
            'cache_checks_on_open':['dtype_shape_support','core_IDs_and_core_context_voxel_counts'],
            'scientific_model_C':False,'biological_n':1}

def validate_report_tables(root,data):
    """Reconcile values, nulls, rows and nested JSON, including legacy column ordering."""
    modern=data.get('renderer',{}).get('profile')=='LOCAL_PLOTLY_QT_V4'
    for name,expected in report_tables(data).items():
        columns=list(dict.fromkeys(k for row in expected for k in row)) or ['state','reason']
        with (root/'tables'/(name+'.csv')).open(encoding='utf-8-sig',newline='') as stream:
            reader=csv.DictReader(stream);fields=reader.fieldnames or [];rows=list(reader)
        if len(fields)!=len(set(fields)) or set(fields)!=set(columns) or len(rows)!=len(expected):raise ValueError('table inventory '+name)
        for row,original in zip(rows,expected):
            if set(row)!=set(columns) or any(v is None for v in row.values()):raise ValueError('table fields '+name)
            for key in columns:
                value=original.get(key);actual=row[key]
                if isinstance(value,(dict,list)):
                    if json.loads(actual)!=json.loads(json.dumps(value,allow_nan=False)):raise ValueError('nested table value '+name)
                else:
                    text='' if value is None else str(value)
                    if isinstance(value,str) and (value.lstrip() if modern else value).startswith(('=','+','-','@')):text="'"+text
                    if actual!=text:raise ValueError('table value '+name+'/'+key)
    if json.loads((root/'tables/preparation.json').read_text())!=data['preparations']:raise ValueError('preparation table')
    if json.loads((root/'tables/selection.json').read_text())!=report_selection(data):raise ValueError('selection inventory')

def render_artifacts(root):
    env=dict(os.environ);env['QT_QPA_PLATFORM']='offscreen';env['PYTHONPATH']=str(Path(__file__).parent.parent)
    with (root/'renderer.log').open('wb') as stream:
        result=subprocess.run([sys.executable,'-m','czi_route.report_figures',str(root)],stdout=stream,stderr=subprocess.STDOUT,env=env,timeout=120)
    receipt=json.loads((root/'renderer.json').read_text())
    if result.returncode or receipt['state']!='COMPLETE' or receipt['nonlocal_requests'] or not receipt['PDF_reopened_and_rendered']:
        raise RouteError('REPORT_RENDER_FAILED','Не завершён автономный SVG/PDF renderer; снимок не опубликован.',detail=receipt)

def create_report(request,progress=None):
    project=Path(request['project_directory']).resolve();payload,inputs=capture(project,request.get('measurement'))
    rid=str(uuid.uuid4());base=project/'report_releases';base.mkdir(exist_ok=True)
    root=base/('.building-'+rid);root.mkdir();committed=base/rid
    try:
        payload.update(id=rid,created_at=now(),implementation_sha256={p.name:file_hash(p) for p in Path(__file__).parent.glob('*report*.py')},source_pins=json.loads((Path(__file__).parent/'spec/SOURCE_MANIFEST.json').read_text())['sources'],
                       renderer={'plotly':'4.1.1','profile':RENDER_PROFILE,'network':False},atlas_limit=256)
        for name in ('tables','atlas','view_cache','data/mesh'): (root/name).mkdir(parents=True,exist_ok=True)
        from .measurements import load_measurement_input
        from .full_route_data import save_npz
        from .report_inspector import atlas
        budget=0;atlas_count=0
        for i,(source,measurement_root) in enumerate(inputs):
            if progress:progress(i,len(inputs)+2,'Копирование проверенных масок и ортогональных срезов; без новых измерений')
            unit=next(u for u in payload['units'] if u['key']==source['key'])
            labels,support,*_=load_measurement_input(project,source)
            if labels.size>4194304:raise RouteError('REPORT_CACHE_BUDGET','3D-контекст превышает явный бюджет; снимок не усечён.')
            budget+=labels.nbytes+support.nbytes
            if budget>64*1024**2:raise RouteError('REPORT_CACHE_BUDGET','Кэши превышают общий бюджет64MiB.')
            path=root/'view_cache'/(unit['key']+'.npz');save_npz(path,{'labels':labels,'support':support})
            unit['view_cache']=dict(path=str(path.relative_to(root)),**_descriptor(root,path))
            for o in (v for v in payload['objects'] if v['unit_key']==unit['key']):
                metric=o['metrics'];artifact=metric['surface'].get('artifact')
                if artifact:
                    old=inside(measurement_root/'units'/unit['key'],artifact['path'])
                    if file_hash(old)!=artifact['sha256']:raise RouteError('REPORT_MESH_CHANGED','Изменился сохранённый XYZ mesh.')
                    dst=root/'data/mesh'/unit['key']/(str(metric['id'])+'.npz');dst.parent.mkdir(exist_ok=True);shutil.copyfile(old,dst)
                    o['mesh_file']=dict(path=str(dst.relative_to(root)),**_descriptor(root,dst))
                if atlas_count<256:
                    dst=root/'atlas'/(unit['key']+'-'+str(metric['id'])+'.png');atlas(labels,support,unit['grid'],metric,unit['target'],dst)
                    o['atlas_file']=dict(path=str(dst.relative_to(root)),**_descriptor(root,dst));o['atlas_data']='data:image/png;base64,'+base64.b64encode(dst.read_bytes()).decode();atlas_count+=1
                else:o['atlas_state']='NOT_EXPORTED_BUDGET_256'
        from .report_render import figures
        for figure in figures(payload):
            bound=next((c for c in payload['charts'] if c['id']==figure['id']),None)
            if bound is not None:
                bound.update(display_scope=figure['scope'],table_rows=len(figure['table']),numeric_n=figure['scope'].get('numeric'))
        validate_payload(payload)
        atomic_json(root/'snapshot.json',payload)
        for src,dst in [('chart_catalogue_v0_4.json','chart_catalogue.json'),('metric_to_chart_map.json','metric_to_chart_map.json'),('measurement_metric_dictionary_v0_5.json','measurement_metric_dictionary.json')]:shutil.copyfile(BASE/src,root/dst)
        for name,rows in report_tables(payload).items():_csv(root/'tables'/(name+'.csv'),rows,modern=True)
        atomic_json(root/'tables/preparation.json',payload['preparations'])
        atomic_json(root/'tables/selection.json',report_selection(payload))
        atomic_bytes(root/'report.html',overview(payload).encode())
        if progress:progress(len(inputs),len(inputs)+2,'Локальная отрисовка Plotly → SVG/PDF')
        render_artifacts(root)
        validate_report_tables(root,payload)
        if payload['renderer']['profile']=='LOCAL_PLOTLY_QT_V4':atomic_json(root/'report_validation.json',validation_record(payload))
        assert_unchanged(project,payload)
        optional={str(p.relative_to(root)):_descriptor(root,p) for p in (root/'view_cache').glob('*.npz')}
        required={str(p.relative_to(root)):_descriptor(root,p) for p in root.rglob('*') if p.is_file() and str(p.relative_to(root)) not in optional}
        if sum(v['bytes'] for v in required.values())>LIMIT:raise RouteError('REPORT_RELEASE_BUDGET','Снимок превышает128MiB; публикация отменена.')
        atomic_json(root/'report_release.json',{'schema':SCHEMA,'id':rid,'created_at':payload['created_at'],'required':required,'optional_view_cache':optional,
                    'source_fingerprint':payload['source_fingerprint'],'immutable':True,'scientific_model_C':False})
        validate_release(root);os.rename(root,committed)
        if progress:progress(len(inputs)+2,len(inputs)+2,'Неизменяемая версия отчёта сохранена')
        return {'id':rid,'path':str(committed.relative_to(project)),'state':'COMPLETE','created_at':payload['created_at'],
                'primary_expected':payload['primary']['expected'],'primary_done':0,'objects_observed':len(payload['objects']),'scientific_model_C':False}
    except BaseException:
        # Unpublished failure remains diagnostic only; never appears as a release.
        if root.exists():
            (root/'FAILED.txt').write_text('Unpublished; no previous release changed. See worker error/renderer.log.\n')
        raise

def validate_release(root):
    root=Path(root).resolve()
    try:
        manifest=json.loads((root/'report_release.json').read_text());required=manifest['required'];optional=manifest['optional_view_cache']
        if manifest['schema']!=SCHEMA or manifest['immutable'] is not True or manifest['scientific_model_C'] is not False or set(required)&set(optional):raise ValueError('release')
        uuid.UUID(manifest['id'])
        if len(required)+len(optional)>4000 or sum(v['bytes'] for v in required.values())>LIMIT:raise ValueError('budget')
        for name,d in {**required,**optional}.items():
            path=_path(root,name)
            if not re.fullmatch('[0-9a-f]{64}',d['sha256']) or not 0<=d['bytes']<=FILE_LIMIT:raise ValueError('descriptor')
            if name in optional:
                if not re.fullmatch(r'view_cache/[0-9a-f]{64}\.npz',name):raise ValueError('optional path')
                continue
            if not path.is_file() or path.is_symlink() or path.stat().st_size!=d['bytes'] or file_hash(path)!=d['sha256']:raise ValueError('required '+name)
        expected={'snapshot.json','chart_catalogue.json','metric_to_chart_map.json','measurement_metric_dictionary.json','report.html','tables/primary.csv','tables/objects.csv','tables/bindings.csv','tables/preparation.json','tables/selection.json','renderer.json','figures_pdf/report.pdf'}
        if not expected.issubset(required):raise ValueError('missing required contract')
        actual={str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
        if actual-set(required)-set(optional)-{'report_release.json'}:raise ValueError('unlisted file')
        data=json.loads((root/'snapshot.json').read_text());validate_payload(data)
        if manifest['id']!=data['id'] or manifest['source_fingerprint']!=data['source_fingerprint']:raise ValueError('identity')
        for src,dst in [('chart_catalogue_v0_4.json','chart_catalogue.json'),('metric_to_chart_map.json','metric_to_chart_map.json'),('measurement_metric_dictionary_v0_5.json','measurement_metric_dictionary.json')]:
            if file_hash(BASE/src)!=file_hash(root/dst):raise ValueError('documentary pin '+dst)
        if (root/'report.html').read_bytes()!=overview(data).encode():raise ValueError('HTML is not the trusted local template')
        validate_report_tables(root,data)
        if data.get('renderer',{}).get('profile')=='LOCAL_PLOTLY_QT_V4':
            if 'report_validation.json' not in required or json.loads((root/'report_validation.json').read_text())!=validation_record(data):raise ValueError('validation record')
        for o in data['objects']:
            for field in ('atlas_file','mesh_file'):
                d=o.get(field)
                if d is not None:
                    if required.get(d['path'])!={k:d[k] for k in ('bytes','sha256')}:raise ValueError('object artifact binding '+field)
                    path=_path(root,d['path'])
                    if field=='atlas_file':
                        value=o.get('atlas_data','');prefix='data:image/png;base64,'
                        if not value.startswith(prefix) or base64.b64decode(value[len(prefix):],validate=True)!=path.read_bytes():raise ValueError('atlas binding')
                    elif d['sha256']!=o['metrics']['surface']['artifact']['sha256']:raise ValueError('mesh source binding')
        renderer=json.loads((root/'renderer.json').read_text())
        if renderer['state']!='COMPLETE' or renderer['plotly']!='4.1.1' or renderer['nonlocal_requests'] or not renderer['PDF_reopened_and_rendered']:raise ValueError('renderer')
        for u in data['units']:
            if u.get('view_cache') and optional.get(u['view_cache']['path'])!={k:u['view_cache'][k] for k in ('sha256','bytes')}:raise ValueError('cache binding')
        return data,manifest
    except (OSError,ValueError,TypeError,KeyError) as e:raise RouteError('REPORT_RELEASE_CHANGED','Пакет отчёта не прошёл проверку целостности/содержания.',detail=str(e)) from e

def freshness(project,root,data=None):
    data=data or validate_release(root)[0]
    if not project:return 'READ_ONLY_IMPORTED','Автономный снимок; исходный проект для просмотра не требуется.'
    path=Path(getattr(project,'directory',project));fingerprint,meta,*_=source_state(path)
    if meta['id']!=data['project']['id']:return 'READ_ONLY_OTHER_PROJECT','Снимок другой копии проекта; пересчёт здесь недоступен.'
    if fingerprint!=data['source_fingerprint']:return 'STALE','Исходные записи изменились; сохранённая версия доступна только для чтения.'
    try:assert_unchanged(path,data)
    except (RouteError,OSError):return 'STALE','Изменились или недоступны исходные файлы; старый снимок сохранён.'
    return 'CURRENT','Записи/измерения соответствуют снимку; научная квалификация отдельно.'

def export_report(request,progress=None):
    root=Path(request['release']).resolve();data,manifest=validate_release(root);target=Path(request['target']).resolve()
    if target.exists() or target.is_relative_to(root):raise RouteError('REPORT_EXPORT_EXISTS','Выберите новое имя архива вне неизменяемой версии.')
    from .artifact_paths import protect_destination
    protect_destination(target)
    files=['report_release.json',*manifest['required']]
    if request.get('include_cache'):
        for name,d in manifest['optional_view_cache'].items():
            p=_path(root,name)
            if not p.is_file() or file_hash(p)!=d['sha256']:raise RouteError('REPORT_VOLUME_UNAVAILABLE','Для полного экспорта нужен целый локальный3D-кэш.')
            files.append(name)
    target.parent.mkdir(parents=True,exist_ok=True);tmp=target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for name in sorted(files):z.write(root/name,name)
        if tmp.stat().st_size>LIMIT:raise RouteError('REPORT_EXPORT_BUDGET','Архив превышает128MiB.')
        # Hard-link makes publication exclusive, including a racing second exporter.
        os.link(tmp,target);tmp.unlink()
    finally:
        if tmp.exists():tmp.unlink()
    return {'state':'COMPLETE','path':str(target),'sha256':file_hash(target),'snapshot_id':data['id'],'include_cache':bool(request.get('include_cache')),'files':len(files)}

def import_report(archive,cache):
    archive=Path(archive).resolve();cache=Path(cache).resolve();cache.mkdir(parents=True,exist_ok=True)
    if archive.stat().st_size>LIMIT:raise RouteError('REPORT_IMPORT_BUDGET','Архив превышает128MiB.')
    digest=file_hash(archive);dest=cache/digest
    if dest.exists():validate_release(dest);return dest
    temp=cache/('.import-'+uuid.uuid4().hex);temp.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            entries=z.infolist();names=[v.filename for v in entries]
            if len(entries)>4000 or len(set(names))!=len(names) or sum(v.file_size for v in entries)>LIMIT or any(v.file_size>FILE_LIMIT or v.flag_bits&1 for v in entries):raise RouteError('REPORT_IMPORT_BUDGET','Недопустимый состав или размер архива.')
            for v in entries:
                target=_path(temp,v.filename)
                if v.is_dir() or stat.S_ISLNK(v.external_attr>>16):raise RouteError('REPORT_UNSAFE_PATH','Папки/ссылки в архиве не допускаются.')
                target.parent.mkdir(parents=True,exist_ok=True)
                with z.open(v) as source,target.open('xb') as out:shutil.copyfileobj(source,out,1024*1024)
        validate_release(temp)
        if file_hash(archive)!=digest:raise RouteError('REPORT_IMPORT_CHANGED','Архив изменился во время чтения.')
        os.rename(temp,dest);return dest
    finally:
        if temp.exists():shutil.rmtree(temp)
