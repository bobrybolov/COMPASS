"""Portable experiment lineage plus an exact saved run, with deduplicated bytes."""
import hashlib,json,os,re,shutil,tempfile,zipfile
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import require,read_json,relative,digest
from . import experiment_manager as E,learning_run as R

SCHEMA='compass.experiment-resume-export/1'
TOP={'plan-commit.json','plan.json','status.json','control.json','budget.json','origin.json','report.json','report.html','model-collection.json','registered-models.json',
     'experiment-snapshot.json','check-experiment-snapshot.json','check-plan.json','check-budget.json','CHECK_HEAD.json','CHECK3D_HEAD.json',
     'EVALUATION_HEAD.json','APPLICATION_HEAD.json','application-plan.json','application-budget.json','application-control.json','resource-estimate.json'}
PREFIXES=('pool/objects/','dataset/','targets/','checks/','check3d/','check-runtime/','application/','check-plan-history/','execution-bindings/','evaluations/','check-budget-history/')


def allowed(name):
    name=relative(name)
    if name.startswith('run/'):
        rel=name[4:];return rel in TOP or rel.startswith(PREFIXES) and not any(p.startswith('.') or p.endswith(('.lock','.py','.sh','.token')) for p in Path(rel).parts)
    if name.startswith('experiment/'):
        rel=name[len('experiment/'):];return rel=='HEAD.json' or bool(re.fullmatch(r'objects/[a-f0-9]{64}|registry/[0-9]{8}-[a-f0-9]{64}\.json',rel))
    return False


def export(root,destination,*,experiment=None,progress=lambda **kw:None):
    root=Path(root).resolve();destination=Path(destination).resolve();require(not destination.exists() and not destination.is_relative_to(root),'LEARNING_EXPORT_PATH','Выберите новый ZIP вне запуска.')
    require(not R.alive(root),'LEARNING_EXPORT_RUNNING','Для переносимой точки сначала дождитесь подтверждённой паузы или завершения.')
    experiment=Path(experiment or read_json(root/'origin.json')['experiment']).resolve();value=E.read(experiment);p=R.plan(root)
    from .experiment_state import managed
    require(not managed(experiment),'LEARNING_MANAGED_EXPORT_REQUIRES_V2',
            'Этот реестр использует head/2. Переносимый экспорт /1 его не сохраняет; нужен experiment-export/2 (D09). Старые ZIP /1 продолжают открываться.')
    require(value['experiment_id']==p['experiment_id'],'LEARNING_EXPORT_BINDING','Другой эксперимент.')
    state=read_json(root/'status.json')
    local_states=any((root/'targets').glob('*/states/*/*'))
    require(local_states or state['state'] in ('COMPLETE','PARTIAL','CANCELLED'),'LEARNING_REMOTE_STATE_NOT_LOCAL',
            'В этом запуске нет локального полного состояния. Серверная точка должна быть получена отдельно; возвращённые финальные веса пригодны для нового дообучения.')
    with (root/'owner.lock').open('a+b') as owner:
        import fcntl
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for ledger in (root/'targets').glob('*/owned-artifacts.json'):
            require(not read_json(ledger).get('pending'),'LEARNING_EXPORT_UNCOMMITTED','Есть незавершённая запись; сначала восстановите сохранённое состояние.')
        entries={}
        for folder,prefix in [(root,'run/'),(experiment,'experiment/')]:
            for path in folder.rglob('*'):
                if not path.is_file():continue
                name=prefix+str(path.relative_to(folder))
                if allowed(name):require(not path.is_symlink(),'LEARNING_EXPORT_PATH','Symlink в переносимом состоянии.');entries[name]=path
        descriptors={};objects={}
        for i,(name,path) in enumerate(entries.items()):
            h=file_hash(path);descriptors[name]=dict(sha256=h,bytes=path.stat().st_size);objects.setdefault(h,path)
            progress(stage='EXPORT_INVENTORY',completed=i+1,total=len(entries))
        required=sum(path.stat().st_size for path in objects.values())
        require(shutil.disk_usage(destination.parent).free>=required+128*1024**2,'LEARNING_EXPORT_DISK','Нет запаса диска для полной переносимой точки.',required_bytes=required)
        manifest=dict(schema=SCHEMA,experiment_id=p['experiment_id'],run_id=p['run_id'],plan_sha256=digest(p),source_hash=p['source_hash'],
                      registry_revision=value['revision'],files=descriptors,uncompressed_unique_bytes=required,automatic_resume=False,credentials_included=False)
        manifest['resume_capability']='LOCAL_FULL_STATE' if local_states else 'FINAL_WEIGHTS_AND_LINEAGE'
        manifest['operation']=read_json(root/'active-operation.json').get('operation','TRAIN') if (root/'active-operation.json').exists() else 'TRAIN'
        temporary=destination.with_name('.'+destination.name+'.writing')
        try:
            with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as archive:
                for i,(h,path) in enumerate(objects.items()):
                    check=hashlib.sha256()
                    with path.open('rb') as stream,archive.open('objects/'+h,'w',force_zip64=True) as out:
                        for chunk in iter(lambda:stream.read(8*1024**2),b''):check.update(chunk);out.write(chunk)
                    require(check.hexdigest()==h,'LEARNING_EXPORT_CHANGED','Файл изменился при упаковке.')
                    progress(stage='EXPORT',completed=i+1,total=len(objects))
                archive.writestr('MANIFEST.json',json.dumps(manifest,ensure_ascii=False,allow_nan=False))
            require(E.read(experiment)['revision']==value['revision'],'LEARNING_EXPORT_CHANGED','Состав эксперимента изменился; создайте новый снимок.')
            temporary.replace(destination)
        finally:temporary.unlink(missing_ok=True)
    return dict(file=str(destination),sha256=file_hash(destination),bytes=destination.stat().st_size,unique_bytes=required)


def intake(path,destination,*,progress=lambda **kw:None):
    path=Path(path).resolve();destination=Path(destination).resolve()
    require(not destination.exists(),'LEARNING_IMPORT_EXISTS','Выберите новый каталог переноса.')
    with zipfile.ZipFile(path) as archive:
        names=archive.namelist();require(len(names)==len(set(names)) and len(names)<=100001 and 'MANIFEST.json' in names,
                'LEARNING_IMPORT_ROSTER','Повторные имена или слишком большой пакет.')
        require(archive.getinfo('MANIFEST.json').file_size<=32*1024**2,'LEARNING_IMPORT_ROSTER','Слишком большой реестр пакета.')
        manifest=json.loads(archive.read('MANIFEST.json'));require(manifest.get('schema')==SCHEMA and manifest['automatic_resume'] is False
                and manifest['credentials_included'] is False,'LEARNING_IMPORT_SCHEMA','Нужен переносимый комплект эксперимента с точкой продолжения.')
        files=manifest['files'];require(files and all(allowed(n) for n in files),'LEARNING_IMPORT_PATH','Посторонний путь в пакете.')
        sizes={}
        for row in files.values():
            h=row['sha256'];require(re.fullmatch('[a-f0-9]{64}',h) and type(row['bytes']) is int and 0<=row['bytes']<=64*1024**3,'LEARNING_IMPORT_OBJECT','Неверный объект пакета.')
            require(h not in sizes or sizes[h]==row['bytes'],'LEARNING_IMPORT_OBJECT','Противоречивый размер объекта.');sizes[h]=row['bytes']
        require(set(names)=={'MANIFEST.json'}|{'objects/'+h for h in sizes},'LEARNING_IMPORT_ROSTER','Лишний или отсутствующий объект.')
        total=sum(sizes.values());require(total==manifest['uncompressed_unique_bytes'] and total<=1024**4,'LEARNING_IMPORT_BUDGET','Неверный полный размер пакета.')
        destination.parent.mkdir(parents=True,exist_ok=True);require(shutil.disk_usage(destination.parent).free>=total+128*1024**2,'LEARNING_IMPORT_DISK','Нет места для переноса.')
        stage=Path(tempfile.mkdtemp(prefix='.compass-intake-',dir=destination.parent))
        try:
            cache=stage/'verified-objects';cache.mkdir()
            for i,(h,size) in enumerate(sizes.items()):
                item=archive.getinfo('objects/'+h);require(item.file_size==size and (item.external_attr>>16)&0o170000!=0o120000,'LEARNING_IMPORT_OBJECT','Недопустимый размер или symlink.')
                check=hashlib.sha256();written=0
                with archive.open(item) as src,(cache/h).open('xb') as out:
                    for chunk in iter(lambda:src.read(8*1024**2),b''):
                        written+=len(chunk);require(written<=size,'LEARNING_IMPORT_BUDGET','Превышен заявленный размер.');check.update(chunk);out.write(chunk)
                    out.flush();os.fsync(out.fileno())
                require(written==size and check.hexdigest()==h,'LEARNING_IMPORT_CHANGED','Не совпала целостность объекта.')
                progress(stage='IMPORT',completed=i+1,total=len(sizes))
            for name,row in files.items():
                dest=stage/name;dest.parent.mkdir(parents=True,exist_ok=True);os.link(cache/row['sha256'],dest)
            shutil.rmtree(cache)
            experiment=stage/'experiment';value=E.read(experiment);root=stage/'run';p=R.plan(root)
            require(p['experiment_id']==value['experiment_id']==manifest['experiment_id'] and p['run_id']==manifest['run_id'] and digest(p)==manifest['plan_sha256'],
                    'LEARNING_IMPORT_BINDING','Нарушены идентичности переноса.')
            if (root/'report.json').exists():
                from .learning_results import read_report
                read_report(root)
            # Original immutable revisions remain. Only new local pointers are published.
            final_exp=destination/'experiment';final_run=destination/'run'
            atomic_json(root/'origin.json',dict(experiment=str(final_exp),restored_from_sha256=file_hash(path)))
            E.update(experiment,lambda v:v['runs'][p['run_id']].update(path=str(final_run)))
            original_state=read_json(root/'status.json')
            if original_state['state'] not in ('COMPLETE','PARTIAL','CANCELLED'):atomic_json(root/'status.json',dict(original_state,state='PAUSED',reason='Перенесено сохранённое состояние. Автоматического продолжения нет.'))
            atomic_json(root/'active-operation.json',dict(operation=manifest.get('operation','TRAIN'),restored=True))
            atomic_json(stage/'RESTORE.json',dict(schema='compass.experiment-restore/1',archive_sha256=file_hash(path),source_hash=p['source_hash'],
                        automatic_resume=False,original_state=original_state,resume_capability=manifest['resume_capability'],original_projects_may_need_relocation=True,run_id=p['run_id'],experiment_id=p['experiment_id']))
            stage.replace(destination)
        except BaseException:
            shutil.rmtree(stage);raise
    return dict(experiment=str(destination/'experiment'),run=str(destination/'run'),automatic_resume=False)
