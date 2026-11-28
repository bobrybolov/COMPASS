"""Immutable, bounded, portable T55 report generation. Read-only scientific inputs."""
from __future__ import annotations
import json,os,shutil,stat,subprocess,sys,uuid,zipfile
from datetime import datetime
from pathlib import Path
from .core import RouteError,atomic_bytes,atomic_json,canonical,file_hash
from . import generalization as p19,research_queue_artifacts as queue,transfer_evaluation as transfer
from . import research_report_data as data_api
from .experiment_report import csv_bytes
from .artifact_paths import protect_destination

SCHEMA='czi-route.research-report-release/1'
LIMIT=256*1024**2
MAX_FILES=10000


def _files(root):
    root=Path(root)
    if any(p.is_symlink() for p in root.rglob('*')):raise RouteError('RESEARCH_REPORT_PATH','Ссылки в снимке не разрешены.')
    return {str(p.relative_to(root)):dict(bytes=p.stat().st_size,sha256=file_hash(p)) for p in sorted(root.rglob('*')) if p.is_file()}


def _budget(records):
    if not isinstance(records,dict) or len(records)>MAX_FILES or any(type(v['bytes'])is not int or v['bytes']<0 for v in records.values()) or sum(v['bytes'] for v in records.values())>LIMIT:
        raise RouteError('RESEARCH_REPORT_BUDGET','Пакет превышает256MiB или допустимый состав; данные не усечены.')


def _persist(root):
    for p in sorted(root.rglob('*')):
        if p.is_file():
            with p.open('rb') as stream:os.fsync(stream.fileno())
    for p in sorted([root,*[p for p in root.rglob('*') if p.is_dir()]],key=lambda p:len(p.parts),reverse=True):
        fd=os.open(p,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)


def _sync_directory(path):
    fd=os.open(path,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _zip_inventory(archive):
    if archive.stat().st_size>LIMIT or not zipfile.is_zipfile(archive):raise RouteError('RESEARCH_REPORT_ZIP','ZIP пуст, повреждён или превышает256MiB.')
    with zipfile.ZipFile(archive) as z:
        entries=z.infolist();names=[v.filename for v in entries]
        if len(entries)>MAX_FILES or len(set(names))!=len(names) or sum(v.file_size for v in entries)>LIMIT:
            raise RouteError('RESEARCH_REPORT_BUDGET','Неверный состав ZIP.')
        for v in entries:
            p19.p12.path_in(Path('/tmp/T55-validated-path-root'),v.filename)
            if v.is_dir() or stat.S_ISLNK(v.external_attr>>16) or v.flag_bits&1:raise RouteError('RESEARCH_REPORT_PATH','Ссылки/папки/шифрование в ZIP не разрешены.')
        if 'manifest.json' not in names:raise RouteError('RESEARCH_REPORT_INPUT_TYPE','В ZIP отсутствует manifest.json.')
        info=z.getinfo('manifest.json')
        if info.file_size>4*1024**2:raise RouteError('RESEARCH_REPORT_BUDGET','Manifest превышает бюджет.')
        try:value=json.loads(z.read(info))
        except ValueError as error:raise RouteError('RESEARCH_REPORT_ZIP','В ZIP повреждён JSON manifest.') from error
        if not isinstance(value,dict):raise RouteError('RESEARCH_REPORT_ZIP','Manifest должен быть объектом JSON.')
        return value


def resolve_input(name,cache):
    """Typed input picker, including existing immutable ZIP formats; never a runner."""
    p=Path(name).resolve();cache=Path(cache)
    if p.suffix.lower()=='.zip':
        manifest=_zip_inventory(p);schema=manifest.get('schema')
        if schema==SCHEMA:p=import_report(p,cache/'reports')
        elif schema==transfer.RELEASE:p=transfer.import_result(p,cache/'evaluations')
        elif schema==queue.SCHEMA:p=queue.import_freeze(p,cache/'models')
        elif schema in (p19.RELEASE,p19.RELEASE_V1):p=p19.import_plan(p,cache/'plans')
        else:raise RouteError('RESEARCH_REPORT_INPUT_TYPE','Нужен P19-план, frozen T53, готовый T54 либо отчёт T55.')
    elif p.is_file():
        if p.name=='eval_plan.json':
            source=p;p=p.parent/'result'
            if not (p/'manifest.json').is_file() or file_hash(source)!=file_hash(p/'eval_plan.json'):
                raise RouteError('RESEARCH_REPORT_NOT_READY','Нужен опубликованный и связанный с планом результат T54.')
        elif p.name=='manifest.json':p=p.parent
        else:raise RouteError('RESEARCH_REPORT_INPUT_TYPE','Выберите manifest.json, готовый eval_plan.json или ZIP.')
    schema=p19.p12.read(p/'manifest.json').get('schema')
    if schema==SCHEMA:return dict(kind='REPORT',root=p,data=validate_report(p))
    if schema==transfer.RELEASE:
        result=transfer.validate_result(p)
        return dict(kind='EVALUATION',root=p,mode=result['kind'],plan=p/'bound_snapshot/bound_plan',snapshot=p/'bound_snapshot',data=result)
    if schema==queue.SCHEMA:
        value=queue.validate_freeze(p)
        return dict(kind='MODELS',root=p,plan=p/'bound_plan',snapshot=p,data=value)
    if schema in (p19.RELEASE,p19.RELEASE_V1):
        value=p19.validate_plan(p);return dict(kind='PLAN',root=p,plan=p,snapshot=None,data=value)
    raise RouteError('RESEARCH_REPORT_INPUT_TYPE','Формат не относится к P19/T53/T54/T55.')


def _sources(plan_root,snapshot_root,evaluations):
    plan_root=Path(plan_root).resolve();original=p19.validate_plan(plan_root);plan=p19.review_payload(original)
    experiment=p19.p12.validate_release(plan_root/'bound_experiment')
    snapshot_root=Path(snapshot_root).resolve() if snapshot_root is not None else None
    inventory=queue.validate_freeze(snapshot_root) if snapshot_root else None
    plan_hash=file_hash(plan_root/'manifest.json')
    snapshot_hash=file_hash(snapshot_root/'manifest.json') if snapshot_root else None
    if inventory and file_hash(snapshot_root/'bound_plan/manifest.json')!=plan_hash:
        raise RouteError('RESEARCH_REPORT_INPUT_MISMATCH','T53 и P19 относятся к разным снимкам.')
    values={};roots={};bindings=dict(plan_manifest_sha256=plan_hash,models_manifest_sha256=snapshot_hash,evaluations={})
    for mode,root in sorted(evaluations.items()):
        if mode not in (data_api.PROCEDURE,data_api.EXACT):raise RouteError('RESEARCH_REPORT_KIND','Неизвестный режим оценки.')
        root=Path(root).resolve();summary=transfer.validate_result(root);evaluation=transfer.group.read(root/'eval_plan.json')
        if (summary['kind']!=mode or file_hash(root/'bound_snapshot/bound_plan/manifest.json')!=plan_hash
                or snapshot_hash is None or file_hash(root/'bound_snapshot/manifest.json')!=snapshot_hash):
            raise RouteError('RESEARCH_REPORT_INPUT_MISMATCH','Оценки должны использовать один frozen T53 и один P19-план.')
        commits=[transfer.group.read(p) for p in sorted((root/'projects').glob('*/project.json'))]
        values[mode]=dict(plan=evaluation,summary=summary,commits=commits);roots[mode]=root
        bindings['evaluations'][mode]=dict(evaluation_id=evaluation['id'],manifest_sha256=file_hash(root/'manifest.json'))
    return plan,inventory,values,bindings,experiment['registry']['rows'],roots


def preview(plan_root,snapshot_root=None,evaluations=None,*,title='Отчёт исследования'):
    if not isinstance(title,str) or not title.strip() or len(title)>500:raise RouteError('RESEARCH_REPORT_TITLE','Введите название до500символов.')
    args=_sources(plan_root,snapshot_root,evaluations or {})
    return data_api.derive(*args[:3],rid=str(uuid.UUID(int=0)),title=title,created_at=None,bindings=args[3],registry=args[4])


def _report_files(data):
    from .research_report_view import overview,figure
    html=overview(data).encode()
    files={'research_report.json':canonical(data)+b'\n','research_report.html':html,'generalization_report.html':html,
        'chart_bindings.json':canonical(data['charts'])+b'\n','source_bindings.json':canonical(data['bindings'])+b'\n',
        'generalization_coverage.json':canonical(dict(summary=data['coverage'],cells=data['tables']['E31']))+b'\n',
        'generalization_scenario_registry.json':canonical(data['scenario_registry'])+b'\n',
        'model_training_provenance.json':canonical(data['provenance'])+b'\n','leakage_audit.json':canonical(data['leakage_audit'])+b'\n',
        'heldout_project_predictions_manifest.json':canonical(list(data['provenance'].values()))+b'\n',
        'generalization_metrics.jsonl':b''.join(canonical(dict(view=id,**r))+b'\n' for id in ('E23','E24','E25','E26','E27','E29') for r in data['tables'][id]),
        'generalization_subgroup_metrics.jsonl':b''.join(canonical(r)+b'\n' for r in data['tables']['E28']),
        'transfer_matrix.json':canonical(data['tables']['E22'])+b'\n',
        'generalization_project_summary.jsonl':b''.join(canonical(v)+b'\n' for v in data['summaries'])}
    specs=[]
    for chart in data['charts']:
        id=chart['id'];rows=data['tables'][id]
        files['tables/'+id+'.json']=canonical(rows)+b'\n';files['tables/'+id+'.csv']=csv_bytes(rows)
        specs.append(figure(data,id))
    files['figure_specs.json']=canonical(specs)+b'\n'
    return files


def _render(root):
    env=dict(os.environ,QT_QPA_PLATFORM='offscreen',QT_QUICK_BACKEND='software',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
    with (root/'renderer.log').open('wb') as log:
        result=subprocess.run([sys.executable,'-m','czi_route.research_report_render',str(root)],stdout=log,stderr=subprocess.STDOUT,env=env,timeout=120)
    receipt=p19.p12.read(root/'renderer.json')
    if result.returncode or receipt.get('state')!='COMPLETE' or receipt.get('nonlocal_requests'):
        raise RouteError('RESEARCH_REPORT_RENDER','Отрисовка SVG/PNG не завершена; отчёт не опубликован.',detail=receipt)


def create_report(plan_root,output,*,snapshot_root=None,evaluations=None,title='Отчёт исследования'):
    if not isinstance(title,str) or not title.strip() or len(title)>500:raise RouteError('RESEARCH_REPORT_TITLE','Введите название до500символов.')
    output=Path(output).resolve();protect_destination(output/'new-research-report')
    if any((p/'project.sqlite3').exists() for p in (output,*output.parents)):raise RouteError('RESEARCH_REPORT_OUTPUT','Выберите отдельный каталог отчётов вне проекта.')
    args=_sources(plan_root,snapshot_root,evaluations or {})
    roots={'plan':Path(plan_root).resolve()}
    if snapshot_root:roots['models']=Path(snapshot_root).resolve()
    roots.update({'procedure' if k==data_api.PROCEDURE else 'exact':v for k,v in args[5].items()})
    before={k:_files(p) for k,p in roots.items()}
    _budget({k+'/'+n:v for k,files in before.items() for n,v in files.items()})
    if any(output==p or output.is_relative_to(p) for p in roots.values()):raise RouteError('RESEARCH_REPORT_OUTPUT','Новый отчёт нельзя записать внутрь источника.')
    output.mkdir(parents=True,exist_ok=True);rid=str(uuid.uuid4());building=output/('.building-'+rid);final=output/rid
    with p19.p12.writer(output):
        building.mkdir()
        try:
            for key,source in roots.items():shutil.copytree(source,building/'bound'/key)
            bound_evaluations={mode:building/'bound'/('procedure' if mode==data_api.PROCEDURE else 'exact') for mode in args[5]}
            bound=_sources(building/'bound/plan',building/'bound/models' if snapshot_root else None,bound_evaluations)
            if bound[3]!=args[3]:raise RouteError('RESEARCH_REPORT_SOURCE_CHANGED','Источник изменился при копировании.')
            data=data_api.derive(*bound[:3],rid=rid,title=title.strip(),created_at=p19.p12.now(),bindings=bound[3],registry=bound[4])
            for n,b in _report_files(data).items():atomic_bytes(building/n,b)
            _render(building)
            entries=_files(building);_budget(entries)
            atomic_json(building/'manifest.json',dict(schema=SCHEMA,id=rid,immutable=True,files=entries,source_bindings=data['bindings'],
                scientific_qualified=False,CHECK_released=False,source_pins={v['source_path']:v['sha256'] for v in p19.p12.read(Path(__file__).parent/'spec/SOURCE_MANIFEST.json')['sources']}))
            validate_report(building)
            if any(_files(p)!=before[k] for k,p in roots.items()):raise RouteError('RESEARCH_REPORT_SOURCE_CHANGED','Источник изменился до публикации; отчёт не опубликован.')
            _persist(building);os.rename(building,final);_sync_directory(output);return final
        finally:
            if building.exists():shutil.rmtree(building)


def validate_report(root):
    root=Path(root).resolve()
    try:
        m=p19.p12.read(root/'manifest.json');uuid.UUID(m['id']);_budget(m['files'])
        if m['schema']!=SCHEMA or m['immutable'] is not True or m['scientific_qualified'] is not False or m['CHECK_released'] is not False:
            raise ValueError('scope/schema')
        actual=_files(root);actual.pop('manifest.json',None)
        if actual!=m['files']:raise ValueError('file universe/hash')
        frozen=p19.p12.read(root/'research_report.json')
        if not isinstance(frozen['title'],str) or not frozen['title'] or len(frozen['title'])>500 or frozen['title']!=frozen['title'].strip():raise ValueError('title')
        if not isinstance(frozen['created_at'],str) or datetime.fromisoformat(frozen['created_at']).utcoffset() is None:raise ValueError('timestamp')
        evaluations={mode:root/'bound'/('procedure' if mode==data_api.PROCEDURE else 'exact') for mode in frozen['bindings']['evaluations']}
        args=_sources(root/'bound/plan',root/'bound/models' if frozen['bindings']['models_manifest_sha256'] else None,evaluations)
        expected=data_api.derive(*args[:3],rid=m['id'],title=frozen['title'],created_at=frozen['created_at'],bindings=args[3],registry=args[4],view_profile=frozen.get('view_profile'))
        if frozen!=expected or m['source_bindings']!=args[3]:raise ValueError('semantic binding')
        for n,b in _report_files(expected).items():
            if (root/n).read_bytes()!=b:raise ValueError('trusted derivative '+n)
        pins={v['source_path']:v['sha256'] for v in p19.p12.read(Path(__file__).parent/'spec/SOURCE_MANIFEST.json')['sources']}
        if m['source_pins']!=pins:raise ValueError('source pins')
        receipt=p19.p12.read(root/'renderer.json')
        ids=list(data_api.HANDLERS)
        if receipt['state']!='COMPLETE' or receipt['ids']!=ids or receipt['nonlocal_requests'] or receipt['figure_specs_sha256']!=file_hash(root/'figure_specs.json'):
            raise ValueError('renderer binding')
        for id in ids:
            if (root/'figures'/f'{id}.png').read_bytes()[:8]!=b'\x89PNG\r\n\x1a\n' or not (root/'figures'/f'{id}.svg').stat().st_size:raise ValueError('image output')
        return frozen
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile) as error:
        raise RouteError('RESEARCH_REPORT_CHANGED','Отчёт исследования повреждён либо не согласован с источниками.',detail=str(error)) from error


def export_report(root,target):
    root=Path(root).resolve();target=Path(target).resolve();validate_report(root);protect_destination(target)
    if target.exists():raise RouteError('RESEARCH_REPORT_EXPORT_EXISTS','Выберите новое имя; прежний файл сохраняется.')
    target.parent.mkdir(parents=True,exist_ok=True);temporary=target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temporary,'x',zipfile.ZIP_DEFLATED) as z:
            for p in sorted(root.rglob('*')):
                if p.is_file():z.write(p,str(p.relative_to(root)))
        with zipfile.ZipFile(temporary) as z:
            if z.testzip() is not None:raise RouteError('RESEARCH_REPORT_ZIP','CRC экспорта не совпал.')
        with temporary.open('rb') as stream:os.fsync(stream.fileno())
        os.link(temporary,target);_sync_directory(target.parent)
        return dict(path=str(target),bytes=target.stat().st_size,sha256=file_hash(target))
    finally:
        if temporary.exists():temporary.unlink()


def import_report(archive,cache):
    archive=Path(archive).resolve();cache=Path(cache).resolve();manifest=_zip_inventory(archive)
    if manifest.get('schema')!=SCHEMA:raise RouteError('RESEARCH_REPORT_INPUT_TYPE','Нужен ZIP отчёта T55.')
    protect_destination(cache/'new-report-import');digest=file_hash(archive);final=cache/digest
    if final.exists():validate_report(final);return final
    cache.mkdir(parents=True,exist_ok=True);building=cache/('.building-'+uuid.uuid4().hex);building.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            for item in z.infolist():
                dst=p19.p12.path_in(building,item.filename);dst.parent.mkdir(parents=True,exist_ok=True)
                with z.open(item) as source,dst.open('xb') as target:shutil.copyfileobj(source,target,1024*1024)
        validate_report(building)
        if file_hash(archive)!=digest:raise RouteError('RESEARCH_REPORT_ZIP_CHANGED','Архив изменился при чтении.')
        _persist(building);os.rename(building,final);_sync_directory(cache);return final
    finally:
        if building.exists():shutil.rmtree(building)


def compare_source(root,current,cache):
    """Explicit freshness comparison; never upgrades or rewrites a frozen report."""
    frozen=validate_report(root);source=resolve_input(current,cache)
    if source['kind']=='REPORT':raise RouteError('RESEARCH_REPORT_INPUT_TYPE','Для сверки нужен исходный P19/T53/T54, а не другой отчёт.')
    if source['kind']=='PLAN':key='P19';expected=frozen['bindings']['plan_manifest_sha256'];actual=file_hash(source['plan']/'manifest.json')
    elif source['kind']=='MODELS':key='T53';expected=frozen['bindings']['models_manifest_sha256'];actual=file_hash(source['snapshot']/'manifest.json')
    else:
        key=source['mode'];expected=(frozen['bindings']['evaluations'].get(key) or {}).get('manifest_sha256');actual=file_hash(source['root']/'manifest.json')
    return dict(schema='czi-route.research-source-comparison/1',report_id=frozen['id'],input=key,
        state='MATCHES_FROZEN_SOURCE' if actual==expected else 'STALE_INPUT_REVISION',
        frozen_manifest_sha256=expected,current_manifest_sha256=actual,
        scope='ONLY_THIS_SELECTED_INPUT_OTHER_INPUTS_NOT_CHECKED',report_rewritten=False,new_ML=0)
