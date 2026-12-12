"""Versioned experiment snapshots: exact bytes, bounded intake, no authority/replay."""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import time
import unicodedata
from zipfile import ZipFile,ZIP_DEFLATED

from . import experiment_state as S,experiment_comparison as C
from .analysis_contracts import (atomic_json,canonical,identity,inside,read,require,sealed,verify_sealed)
from .xy_volume_acceptance import sync

SCHEMA='compass.experiment-export/2'
JOB='compass.experiment-transfer-job/1'
SCOPES=('metadata-only','analysis-portable','execution-portable')
FOLDERS={'aliases','plans','snapshots','profiles','looks','analysis-workspaces','analysis-offers','measurements','bindings','numerical','guard-references','raw-inventories','channel-checks','article-supplements','article-domains','article-photometry','article-profiles','article-technical','article-cumulative','fluorometry','common-clusters','method-provenance'}
LIMIT=8*1024**3


def safe(name):
    p=Path(name)
    require(isinstance(name,str) and p.parts and not p.is_absolute() and '..' not in p.parts
        and '\\' not in name and ':' not in name and p.as_posix()==name
        and all(not x.startswith('.') for x in p.parts),'EXPERIMENT_ARCHIVE_PATH','Небезопасный путь пакета.')
    return unicodedata.normalize('NFC',name).casefold()


def allowed(name):
    safe(name);p=Path(name);parts=p.parts
    if name=='HEAD.json':return True
    if len(parts)==2 and parts[0] in ('components','commits','registry'):return p.suffix=='.json'
    if len(parts)==2 and parts[0]=='objects':return len(parts[1])==64 and all(c in '0123456789abcdef' for c in parts[1])
    return len(parts)>=3 and parts[0]=='comparison' and parts[1] in FOLDERS and p.suffix not in ('.py','.sh','.sqlite3','.db','.token','.lock','.key')


def hashed(path,*,boundary=lambda:None,progress=lambda **kw:None):
    check=hashlib.sha256();done=0;total=Path(path).stat().st_size
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024**2),b''):
            boundary();check.update(chunk);done+=len(chunk);progress(stage='VERIFY_BYTES',completed=done,total=total)
    return check.hexdigest()


def history(root):
    """Only HEAD-reachable commits; abandoned transactions are not authority."""
    item=S.read(root);seen=set()
    while item:
        require(item['id'] not in seen,'EXPERIMENT_HISTORY','Цикл в истории.');seen.add(item['id']);yield item
        item=S.read(root,item['parent_commit']) if item['parent_commit'] else None


def preview(root,scope='analysis-portable',*,maximum_bytes=LIMIT,boundary=lambda:None,progress=lambda **kw:None):
    require(scope in SCOPES,'EXPERIMENT_EXPORT_SCOPE','Неизвестный состав переноса.')
    root=Path(root).resolve();bundle=S.read(root);files={};objects=set();keys=set()
    def add(p):
        boundary();name=p.relative_to(root).as_posix();key=safe(name)
        if name=='HEAD.json' and (root/'PORTABLE.json').exists():p=root/'SOURCE_HEAD.json'
        if name in files:return
        require(key not in keys and allowed(name) and not any((root/Path(*p.relative_to(root).parts[:i])).is_symlink()
            for i in range(1,len(p.relative_to(root).parts)+1)),'EXPERIMENT_ARCHIVE_PATH','Ссылка, коллизия или посторонний файл.')
        keys.add(key);size=p.stat().st_size
        require(size<=maximum_bytes,'EXPERIMENT_EXPORT_BUDGET','Слишком большой файл.')
        files[name]=dict(bytes=size,sha256=hashed(p,boundary=boundary,progress=progress))
    add(root/'HEAD.json')
    refs={};closures=set();catalog_evidence_seen=set();article_objects={}
    def object_refs(v):
        if isinstance(v,dict):
            if isinstance(v.get('file'),str) and v['file'].startswith('objects/'):objects.add(v['file'])
            for x in v.values():object_refs(x)
        elif isinstance(v,list):
            for x in v:object_refs(x)
    for item in history(root):
        boundary();add(root/'commits'/(item['id']+'.json'))
        for ref in item['components'].values():add(inside(root,ref['file']))
        manager = item['manager']
        if scope != 'metadata-only':
            from .learning_catalog_contracts import read_evidence
            catalog = manager.get('catalog', {})
            # L01 history records retain small original plan/report/card evidence.
            for observation in catalog.get('training_history', {}).get('entries', {}).values():
                object_refs(observation['files'])
            routes=catalog.get('training_routes',{})
            for route in routes.get('entries', {}).values():object_refs(route)
            object_refs(routes.get('evaluations',{}))
            versioned = catalog.get('collections', {})
            channels = catalog.get('channels', {})
            sources = {sid for row in versioned.get('revisions', {}).values() for sid in row['source_ids']}
            sources.update(sid for series in versioned.get('series', {}).values() for sid in series['draft']['source_ids'])
            models = {ancestor['id'] for row in channels.get('releases', {}).values() for ancestor in row['ancestry']}
            models.update(row['model_id'] for row in channels.get('check_requests', {}).values())
            for observation in catalog.get('training_history', {}).get('entries', {}).values():
                if observation.get('model_id'):
                    from .experiment_manager import lineage
                    models.update(m['id'] for m in lineage(manager,observation['model_id']))
            sources.update(sid for row in channels.get('releases', {}).values() for sid in row['TRAIN'])
            for row in versioned.get('overlaps', {}).values():
                object_refs(row['evidence'])
            for table, ids in ((manager['sources'], sources), (manager['models'], models)):
                for key in ids:
                    row = table[key]
                    for field in ('data', 'weights', 'card', 'catalog_evidence'):
                        if row.get(field):
                            object_refs(row[field])
                    ref = row.get('catalog_evidence')
                    if ref and ref['sha256'] not in catalog_evidence_seen:
                        object_refs(read_evidence(root, row))
                        catalog_evidence_seen.add(ref['sha256'])
        value=item['comparison']
        for key in ('aliases','plans','snapshots','profiles','question_looks','analysis_offers','analysis_workspaces','common_p10','raw_inventories','channel_checks','fluorometry','common_cluster_documents','method_provenance','article_supplements','article_domain_results','article_photometry_results','article_profile_results','article_technical_results','article_cumulative_results'):
            for ref in value.get(key,{}).values():
                for r in ref if isinstance(ref,list) else [ref]:refs[r['file']]=r
        for rows in value['bindings'].values():
            for ref in rows:closures.add(('bindings',ref['id']))
    for name,ref in sorted(refs.items()):
        value=C.load(root,ref,None);add(C.root_path(root)/name)
        if Path(name).parts[0]=='profiles':object_refs(value)
        if Path(name).parts[0] in ('article-supplements','article-domains','article-photometry','article-profiles','article-technical','article-cumulative') and scope!='metadata-only':
            for row in value['files'].values():
                require(row['file']=='objects/'+row['sha256'],'EXPERIMENT_EXPORT_BYTES')
                article_objects[row['file']] = row['sha256']
            object_refs(value)
        if value.get('schema')=='compass.experiment-comparison-snapshot/2':closures.add(('numerical',value['id']))
    for name in sorted(objects):
        add(inside(root,name))
        if name in article_objects:
            require(files[name]['sha256']==article_objects[name],'EXPERIMENT_EXPORT_BYTES')
    for kind,id_ in sorted(closures):
        folder=C.root_path(root)/kind/C.identifier(id_)
        if scope=='metadata-only':
            if kind=='bindings':add(folder/'binding.json')
            continue
        proof=verify_sealed(read(folder/'commit.json'),'compass.analysis-commit/1')
        add(folder/'commit.json')
        for name,sha in proof['files'].items():
            path=inside(folder,name);add(path)
            require(files[path.relative_to(root).as_posix()]['sha256']==sha,'EXPERIMENT_EXPORT_BYTES','Изменён committed файл.')
    total=sum(r['bytes'] for r in {r['sha256']:r for r in files.values()}.values())
    require(total<=maximum_bytes and sum(r['bytes'] for r in files.values())<=maximum_bytes
        and len(files)<=100000,'EXPERIMENT_EXPORT_BUDGET','Превышен бюджет полного переноса.')
    require(S.read(root)['id']==bundle['id'],'EXPERIMENT_EXPORT_STALE','Состав изменился во время проверки.')
    blockers=[]
    if scope=='execution-portable':
        # Current runners do not publish a self-contained pinned executor image.
        # Final weights/optimizer files alone never qualify cross-server execution.
        blockers=['PINNED_EXECUTOR_RUNTIME_NOT_CLOSED','PROJECT_RAW_W_GT_EXECUTION_CLOSURE_NOT_CERTIFIED']
        if any(r.get('state') in ('RUNNING','OUTCOME_UNKNOWN','RECEIVING','PAUSING') for r in bundle['manager']['runs'].values()):blockers.append('ACTIVE_OR_UNRECONCILED_RUN')
    return sealed(dict(schema='compass.experiment-export-preview/2',source_root=str(root),source_commit=bundle['id'],
        experiment_id=bundle['experiment_id'],scope=scope,files=files,unique_bytes=total,
        state='NOT_EXECUTION_PORTABLE' if blockers else 'READY',reasons=blockers,
        automatic_resume=False,authority='READ_ONLY_REPLICA',credentials_included=False,
        lost_refs=S.audit(bundle['manager'],bundle['comparison'],bundle['identities'])['lost_refs']))


@contextmanager
def lease(folder):
    require(not (folder/'writer.lock').is_symlink(),'EXPERIMENT_ARCHIVE_PATH','Ссылка вместо блокировки.')
    with (folder/'writer.lock').open('a+b') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'EXPERIMENT_TRANSFER_BUSY','Эту передачу уже выполняет другой worker.')
        yield


def extend(job,seconds):
    require(type(seconds) in (int,float) and math.isfinite(seconds) and seconds>0,'EXPERIMENT_TRANSFER_BUDGET','Укажите положительное продление.')
    job=Path(job)
    with lease(job):
        value=read(job/'job.json');value['limit_seconds']+=seconds;atomic_json(job/'job.json',value)
    return value


def export(root,destination,*,scope='analysis-portable',seconds=1200,job=None,boundary=lambda:None,
           progress=lambda **kw:None,fault=lambda phase:None):
    require(type(seconds) in (int,float) and math.isfinite(seconds) and seconds>0,'EXPERIMENT_TRANSFER_BUDGET','Укажите положительный лимит.')
    root=Path(root).resolve();destination=Path(destination).absolute()
    require(not destination.is_symlink() and not destination.resolve().is_relative_to(root),'EXPERIMENT_EXPORT_PATH','Выберите ZIP вне эксперимента.')
    destination.parent.mkdir(parents=True,exist_ok=True);job=Path(job or (str(destination)+'.work')).absolute()
    require(not job.is_symlink() and not job.resolve().is_relative_to(root),'EXPERIMENT_EXPORT_PATH','Checkpoint должен находиться вне эксперимента.')
    job.mkdir(exist_ok=True);(job/'blobs').mkdir(exist_ok=True)
    require(not (job/'blobs').is_symlink() and not (job/'job.json').is_symlink()
        and not (job/'preview.json').is_symlink() and not (job/'archive.incoming').is_symlink(),
        'EXPERIMENT_ARCHIVE_PATH','Ссылка в checkpoint передачи.')
    with lease(job):
        stamp=time.monotonic();state=read(job/'job.json') if (job/'job.json').exists() else dict(schema=JOB,
            root=str(root),destination=str(destination),scope=scope,spent_seconds=0.,limit_seconds=float(seconds),phase='PREVIEW',state='RUNNING')
        require((state['root'],state['destination'],state['scope'])==(str(root),str(destination),scope),
            'EXPERIMENT_TRANSFER_FOREIGN','Checkpoint другой передачи.')
        notify=progress
        def progress(**value):notify(**value,remaining_seconds=max(0.,state['limit_seconds']-state['spent_seconds']),spent_seconds=state['spent_seconds'])
        def save():
            nonlocal stamp
            now=time.monotonic();state['spent_seconds']+=max(0.,now-stamp);stamp=now;atomic_json(job/'job.json',state)
        def check():
            save();boundary();require(state['spent_seconds']<state['limit_seconds'],'EXPERIMENT_TRANSFER_BUDGET','Лимит исчерпан; передача сохранена на паузе.')
        try:
            check();plan=preview(root,scope,boundary=check,progress=progress)
            require(plan['state']=='READY','NOT_EXECUTION_PORTABLE','; '.join(plan['reasons']))
            if (job/'preview.json').exists():require(read(job/'preview.json')==plan,'EXPERIMENT_EXPORT_STALE','Исходная редакция изменилась; нужен новый экспорт.')
            else:atomic_json(job/'preview.json',plan)
            if destination.exists():
                manifest=inspect(destination,boundary=check,progress=progress);require(manifest['source_commit']==plan['source_commit'] and manifest['scope']==scope
                    and manifest['files']==plan['files'],'EXPERIMENT_EXPORT_EXISTS','По адресу находится другой пакет.')
                digest=hashed(destination,boundary=check,progress=progress)
                state.update(state='COMPLETE',phase='COMPLETE');save();return dict(file=str(destination),job=str(job),manifest=manifest,sha256=digest)
            require(shutil.disk_usage(job).free>=2*plan['unique_bytes']+64*1024**2,'EXPERIMENT_EXPORT_DISK','Недостаточно диска.')
            rows={r['sha256']:(name,r) for name,r in plan['files'].items()};state.update(state='RUNNING',phase='COPY')
            for i,(sha,(name,row)) in enumerate(sorted(rows.items())):
                check();target=job/'blobs'/sha
                require(not target.is_symlink(),'EXPERIMENT_ARCHIVE_PATH','Ссылка вместо проверенного объекта.')
                if not (target.is_file() and not target.is_symlink() and target.stat().st_size==row['bytes'] and hashed(target,boundary=check,progress=progress)==sha):
                    incoming=target.with_suffix('.incoming');incoming.unlink(missing_ok=True)
                    source=inside(root,'SOURCE_HEAD.json' if name=='HEAD.json' and (root/'PORTABLE.json').exists() else name)
                    with source.open('rb') as src,incoming.open('xb') as out:
                        written=0
                        for chunk in iter(lambda:src.read(1024**2),b''):
                            check();out.write(chunk);written+=len(chunk);progress(stage='COPY_FILE',completed=written,total=row['bytes'])
                        out.flush();os.fsync(out.fileno())
                    require(hashed(incoming,boundary=check,progress=progress)==sha,'EXPERIMENT_EXPORT_STALE','Изменились исходные байты.');incoming.replace(target)
                progress(stage='COPY',completed=i+1,total=len(rows));fault('COPY')
            manifest=sealed(dict(schema=SCHEMA,experiment_id=plan['experiment_id'],source_commit=plan['source_commit'],scope=scope,
                files=plan['files'],unique_bytes=plan['unique_bytes'],automatic_resume=False,credentials_included=False,authority='READ_ONLY_REPLICA'))
            state['phase']='ARCHIVE';temporary=job/'archive.incoming';check()
            with ZipFile(temporary,'w',compression=ZIP_DEFLATED,compresslevel=1) as archive:
                for i,sha in enumerate(sorted(rows)):
                    check()
                    with (job/'blobs'/sha).open('rb') as src,archive.open('objects/'+sha,'w',force_zip64=True) as out:
                        written=0
                        for chunk in iter(lambda:src.read(1024**2),b''):
                            check();out.write(chunk);written+=len(chunk);progress(stage='ARCHIVE_FILE',completed=written,total=rows[sha][1]['bytes'])
                    progress(stage='ARCHIVE',completed=i+1,total=len(rows));fault('ARCHIVE')
                archive.writestr('MANIFEST.json',canonical(manifest))
            state['phase']='VERIFY';check();inspect(temporary,boundary=check,progress=progress);fault('VERIFY')
            require(S.read(root)['id']==plan['source_commit'],'EXPERIMENT_EXPORT_STALE','Эксперимент изменился до публикации.')
            fault('BEFORE_PUBLISH');check()
            # Copy across mount boundaries; only final rename publishes a package.
            import uuid
            ready=destination.with_name('.'+destination.name+'.'+uuid.uuid4().hex+'.incoming')
            try:
                with temporary.open('rb') as src,ready.open('xb') as out:
                    for chunk in iter(lambda:src.read(1024**2),b''):check();out.write(chunk)
                    out.flush();os.fsync(out.fileno())
                digest=hashed(ready,boundary=check,progress=progress)
                require(digest==hashed(temporary,boundary=check,progress=progress),'EXPERIMENT_EXPORT_BYTES','Повреждена итоговая копия.')
                os.link(ready,destination)
            finally:ready.unlink(missing_ok=True)
            sync(destination.parent)
            state.update(state='COMPLETE',phase='COMPLETE');save()
            return dict(file=str(destination),job=str(job),manifest=manifest,sha256=digest)
        except BaseException as error:
            state.update(state='CANCELLED' if getattr(error,'code',None)=='EXPERIMENT_TRANSFER_CANCELLED' else 'PAUSED',reason=str(error));save();raise


def inspect(path,*,maximum_bytes=LIMIT,boundary=lambda:None,progress=lambda **kw:None):
    with ZipFile(path) as archive:
        entries=archive.infolist();keys=set()
        require(len(entries)<=100001,'EXPERIMENT_ARCHIVE_BUDGET','Слишком много файлов.')
        for item in entries:
            key=safe(item.filename);require(key not in keys and not item.is_dir() and (item.external_attr>>16)&0o170000!=0o120000,
                'EXPERIMENT_ARCHIVE_PATH','Коллизия, каталог или ссылка в ZIP.');keys.add(key)
        require('MANIFEST.json' in archive.namelist() and archive.getinfo('MANIFEST.json').file_size<=32*1024**2,'EXPERIMENT_ARCHIVE_SCHEMA','Нет допустимого manifest.')
        value=verify_sealed(json.loads(archive.read('MANIFEST.json')),SCHEMA)
        require(value['scope'] in SCOPES[:2] and value['automatic_resume'] is False and value['credentials_included'] is False
            and value['authority']=='READ_ONLY_REPLICA','EXPERIMENT_ARCHIVE_SCHEMA','Неизвестный или небезопасный состав.')
        files=value['files'];require(files and len(files)<=100000,'EXPERIMENT_ARCHIVE_SCHEMA','Пустой/слишком большой состав.')
        logical=set();sizes={}
        for name,row in files.items():
            key=safe(name);require(key not in logical and allowed(name),'EXPERIMENT_ARCHIVE_PATH','Повторный или недопустимый адрес.');logical.add(key)
            sha=row['sha256'];size=row['bytes'];require(len(sha)==64 and all(c in '0123456789abcdef' for c in sha)
                and type(size) is int and 0<=size<=maximum_bytes,'EXPERIMENT_ARCHIVE_SCHEMA','Неверный descriptor.')
            require(sha not in sizes or sizes[sha]==size,'EXPERIMENT_ARCHIVE_SCHEMA','Неодинаковые размеры объекта.');sizes[sha]=size
        require(sum(sizes.values())==value['unique_bytes'] and sum(r['bytes'] for r in files.values())<=maximum_bytes
            and set(archive.namelist())=={'MANIFEST.json',*('objects/'+h for h in sizes)},'EXPERIMENT_ARCHIVE_CLOSURE','Лишние/утраченные bytes.')
        completed=0
        for sha,size in sizes.items():
            boundary();info=archive.getinfo('objects/'+sha);require(info.file_size==size,'EXPERIMENT_ARCHIVE_BYTES','Неверный размер объекта.')
            check=hashlib.sha256()
            with archive.open(info) as stream:
                for chunk in iter(lambda:stream.read(1024**2),b''):
                    boundary();check.update(chunk);completed+=len(chunk);progress(stage='VERIFY',completed=completed,total=value['unique_bytes'])
            require(check.hexdigest()==sha,'EXPERIMENT_ARCHIVE_BYTES','Контрольная сумма не совпала.')
        return value


def intake(path,destination,*,seconds=1200,job=None,boundary=lambda:None,progress=lambda **kw:None,fault=lambda phase:None):
    require(type(seconds) in (int,float) and math.isfinite(seconds) and seconds>0,'EXPERIMENT_TRANSFER_BUDGET','Укажите положительный лимит.')
    destination=Path(destination).absolute();require(not destination.is_symlink(),'EXPERIMENT_IMPORT_PATH','Ссылка вместо назначения.')
    job=Path(job or (str(destination)+'.intake-work')).absolute()
    require(not job.is_symlink() and not job.resolve().is_relative_to(destination.resolve()),'EXPERIMENT_IMPORT_PATH','Checkpoint должен быть вне результата.')
    job.mkdir(parents=True,exist_ok=True)
    require(not any((job/n).is_symlink() for n in ('job.json','stage')),'EXPERIMENT_ARCHIVE_PATH','Ссылка в checkpoint импорта.')
    with lease(job):
        state=read(job/'job.json') if (job/'job.json').exists() else dict(schema=JOB,operation='INTAKE',archive=str(Path(path).absolute()),
            destination=str(destination),spent_seconds=0.,limit_seconds=float(seconds),phase='VERIFY',state='RUNNING')
        require((state.get('operation'),state['destination'],state['archive'])==('INTAKE',str(destination),str(Path(path).absolute())),
            'EXPERIMENT_TRANSFER_FOREIGN','Checkpoint другого импорта.')
        stamp=time.monotonic()
        notify=progress
        def progress(**value):notify(**value,remaining_seconds=max(0.,state['limit_seconds']-state['spent_seconds']),spent_seconds=state['spent_seconds'])
        def save():
            nonlocal stamp
            now=time.monotonic();state['spent_seconds']+=max(0.,now-stamp);stamp=now;atomic_json(job/'job.json',state)
        def check():
            save();boundary();require(state['spent_seconds']<state['limit_seconds'],'EXPERIMENT_TRANSFER_BUDGET','Лимит исчерпан; импорт сохранён на паузе.')
        try:
            check();value=inspect(path,boundary=check,progress=progress)
            require(state.get('export_id',value['id'])==value['id'],'EXPERIMENT_TRANSFER_FOREIGN','ZIP изменился; создайте новый импорт.')
            state.update(export_id=value['id'],state='RUNNING');save()
            if destination.exists():
                prior=verify_sealed(read(destination/'PORTABLE.json'),'compass.experiment-portable-root/1')
                require(prior['export_id']==value['id'],'EXPERIMENT_IMPORT_EXISTS','Каталог другого переноса.')
                for name,row in value['files'].items():
                    f=inside(destination,'SOURCE_HEAD.json' if name=='HEAD.json' else name);require(f.is_file() and f.stat().st_size==row['bytes']
                        and hashed(f,boundary=check)==row['sha256'],'EXPERIMENT_IMPORT_CHANGED','Изменён ранее открытый снимок.')
                require(S.read(destination)['id']==value['source_commit'],'EXPERIMENT_IMPORT_CHANGED','Изменён HEAD.')
                state.update(state='COMPLETE',phase='COMPLETE');save();return destination
            destination.parent.mkdir(parents=True,exist_ok=True)
            total=sum(r['bytes'] for r in value['files'].values())
            require(shutil.disk_usage(job).free>=total+64*1024**2,'EXPERIMENT_IMPORT_DISK','Недостаточно диска.')
            stage=job/'stage';stage.mkdir(exist_ok=True);state['phase']='IMPORT'
            with ZipFile(path) as archive:
                for i,(name,row) in enumerate(sorted(value['files'].items())):
                    check();target=inside(stage,name);target.parent.mkdir(parents=True,exist_ok=True)
                    if not (target.is_file() and target.stat().st_size==row['bytes'] and hashed(target,boundary=check)==row['sha256']):
                        incoming=target.with_name('.'+target.name+'.incoming');incoming.unlink(missing_ok=True)
                        with archive.open('objects/'+row['sha256']) as src,incoming.open('xb') as out:
                            for chunk in iter(lambda:src.read(1024**2),b''):check();out.write(chunk)
                            out.flush();os.fsync(out.fileno())
                        require(hashed(incoming,boundary=check)==row['sha256'],'EXPERIMENT_ARCHIVE_BYTES','Повреждён распакованный файл.');incoming.replace(target)
                    progress(stage='IMPORT',completed=i+1,total=len(value['files']));fault('IMPORT')
            bundle=S.read(stage);require(bundle['id']==value['source_commit'] and bundle['experiment_id']==value['experiment_id'],'EXPERIMENT_IMPORT_IDENTITY','Чужой head.')
            for item in history(stage):check()
            require(preview(stage,value['scope'],boundary=check,progress=progress)['files']==value['files'],
                'EXPERIMENT_ARCHIVE_CLOSURE','Состав не совпал с зарегистрированной историей; посторонние файлы не допускаются.')
            if value['scope']=='analysis-portable':
                from . import experiment_question as Q,experiment_analysis_binding as B
                c=bundle['comparison']
                for refs in c['bindings'].values():
                    for ref in refs:check();B.open_binding(stage,ref)
                for ref in c['snapshots'].values():
                    if C.load_snapshot(stage,ref)['schema']==Q.SNAPSHOT:check();Q.load(stage,ref)
            marker=sealed(dict(schema='compass.experiment-portable-root/1',export_id=value['id'],source_commit=value['source_commit'],scope=value['scope'],
                automatic_resume=False,files=value['files'],lost_refs=0,authority='READ_ONLY_REPLICA'))
            atomic_json(stage/'PORTABLE.json',marker)
            shutil.copyfile(stage/'HEAD.json',stage/'SOURCE_HEAD.json');sync(stage/'SOURCE_HEAD.json')
            row=value['files']['HEAD.json'];atomic_json(stage/'HEAD.json',sealed(dict(schema=S.PORTABLE_HEAD,export_id=value['id'],head=dict(file='SOURCE_HEAD.json',**row))))
            S.read(stage);fault('BEFORE_IMPORT_PUBLISH');check()
            # Job defaults to a sibling: same-filesystem publication is atomic.
            require(stage.stat().st_dev==destination.parent.stat().st_dev,'EXPERIMENT_IMPORT_PATH','Checkpoint и результат должны находиться на одном диске.')
            require(not destination.exists(),'EXPERIMENT_IMPORT_EXISTS','Назначение появилось во время проверки.')
            stage.rename(destination);sync(destination.parent);state.update(state='COMPLETE',phase='COMPLETE');save();return destination
        except BaseException as error:
            state.update(state='CANCELLED' if getattr(error,'code',None)=='EXPERIMENT_TRANSFER_CANCELLED' else 'PAUSED',reason=str(error));save();raise


def view(root,value):
    """A replica cannot accidentally resolve live absolute source directories."""
    marker=verify_sealed(read(Path(root)/'PORTABLE.json'),'compass.experiment-portable-root/1')
    require(value['_composite_commit']==marker['source_commit'],'EXPERIMENT_IMPORT_IDENTITY','Устаревший перенос.')
    value=deepcopy(value);value['_portable']=dict(schema='compass.experiment-portable-view/1',
        source_manifest_id=marker['id'],export_id=marker['export_id'],source_commit=marker['source_commit'],scope=marker['scope'],
        file_count=len(marker['files']),lost_refs=marker['lost_refs'],authority=marker['authority'],automatic_resume=False)
    for pid,p in value['projects'].items():p['directory']=str(Path(root)/'unavailable-original-projects'/pid)
    for rid,r in value['runs'].items():r['path']=str(Path(root)/'unavailable-original-runs'/rid)
    return value
