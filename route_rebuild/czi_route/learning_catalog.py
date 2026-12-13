"""Addressed, previewed catalogue import. No training, inference or project writes."""
from copy import deepcopy
from pathlib import Path
import shutil,getpass,platform
from datetime import datetime,timezone
from .core import atomic_json,file_hash,TARGETS
from .remote_contracts import read_json,digest,require,sha256
from .analysis_contracts import sealed,verify_sealed
from . import experiment_manager as E,experiment_state as S
from .operation_context import OperationContext,local_source,process_identity
from .learning_catalog_contracts import PREVIEW,verify_pointer,read_evidence,canonical_source,verify_acquisition

SCHEMA='compass.experiment-catalog/1'


def _authority(root,value):
    if S.managed(root):
        bundle=S.read(root);S.writable(bundle,root)
        return dict(id=bundle['authority_id'],epoch=bundle['authority_epoch'],root=str(Path(root).resolve()),host=bundle['owner_host'])
    return dict(id='legacy:'+value['experiment_id'],epoch=1,root=str(Path(root).resolve()),host=S.host_identity())


def source_id(value,row):
    row=canonical_source(value,row)
    return digest(row)


def _existing_model(value,row):
    return next((m['id'] for m in value['models'].values() if m['weights']['sha256']==row['weights']['sha256']
                 and m['card']['sha256']==row['card']['sha256']
                 and all(m.get(k)==row.get(k) for k in ('target','route','model_engine','data_environment','parent_model_id',
                     'selection_model_ids','exposure','trained_biological_units','profile_sha256','run_id'))),None)


def _prospective(value,root,sources,models):
    future=deepcopy(value);E.install_sources(root,future,sources)
    ids=[]
    for row in models:
        for parent in [row.get('parent_model_id'),*row.get('selection_model_ids',[])]:
            if parent:
                require(parent in future['models'],'MODEL_PARENT_MISSING','Не найден предшественник модели.')
                m=future['models'][parent]
                require(all(m[k]==row[k] for k in ('target','route','model_engine','data_environment')),
                        'MODEL_TARGET_ROUTE_CONFLICT','Несовместимый предшественник: канал, маршрут или среда.')
        E.check_model_conflict(future,row);existing=_existing_model(future,row)
        mid=existing or row['id'];ids.append(mid)
        if not existing:future['models'][mid]=deepcopy(row)
    # Validate all parents/selection parents before the single commit point.
    try:E.validate(future)
    except Exception as error:
        if getattr(error,'code',None)=='EXPERIMENT_MODEL_CYCLE':require(False,'MODEL_LINEAGE_CYCLE','Цикл происхождения моделей.')
        raise
    return future,ids


def prepare(root,kind,path,*,project_id=None,targets=TARGETS,weights=None,volume_authority=None,boundary=lambda:None,progress=lambda **kw:None):
    root=Path(root).resolve();path=Path(path).expanduser().resolve();value=E.read(root);authority=_authority(root,value)
    require(kind in ('SOURCES','MODELS'),'CATALOG_KIND','Выберите TRAIN/CHECK либо модели.')
    require(targets and set(targets)<=set(TARGETS),'CATALOG_TARGET','Выберите каналы.')
    require(path.is_file(),'CATALOG_INPUT_MISSING','Выбранный файл недоступен.')
    # No temporary copies of all CZI/RAW or model memory allocation.
    require(shutil.disk_usage(root).free>=path.stat().st_size+64*1024**2,'CATALOG_DISK','Недостаточно места для подготовки каталога.')
    require(not volume_authority or kind=='SOURCES','CATALOG_KIND','Подтверждение ID относится к источникам GT.')
    if kind=='SOURCES':
        from .learning_source_evidence import inspect
        sources,missing,inputs=inspect(root,path,project_id,targets,volume_authority=volume_authority,boundary=boundary,progress=progress);models=[]
        projects=sorted({E.canonical(value,r['project_id']) for r in sources})
    else:
        from .learning_model_evidence import inspect
        require(not weights or set(weights)<=set(TARGETS),'CATALOG_TARGET','Неизвестный канал адресованных весов.')
        require(not weights or read_json(path).get('schema') in ('compass.operator-selective-return/1','compass.xy-model-collection/1'),
                'CATALOG_WEIGHT_LOCATOR','Отдельные адреса весов поддержаны для прежних XY-наборов. Для нового запуска используйте полный переносимый комплект.')
        models,missing,inputs,pid=inspect(root,path,weights=weights,targets=targets,
                                          boundary=boundary,progress=progress);sources=[]
        projects=sorted({p for p,r in value['projects'].items() if any(r['biological_unit_id'] in m['trained_biological_units'] for m in models)}) or ([pid] if pid else [])
    require(projects or project_id,'CATALOG_PROJECT','Не определён проект комплекта. Выберите его явно.')
    primary=E.canonical(value,project_id or projects[0]);require(primary in value['projects'],'CATALOG_PROJECT','Чужой проект.')
    projects=projects or [primary]
    details=[]
    for r in sources+models:
        proof=read_evidence(root,r)
        details.append(dict(target=r['target'],scene=r.get('scene_id'),kind='SOURCE' if 'data' in r else 'MODEL',
                            facts=proof['verified_facts'] if proof else {},missing=proof['missing'] if proof else []))
    future,model_ids=_prospective(value,root,sources,models)
    source_ids=sorted(source_id(value,s) for s in sources)
    # Commands/preview identities do not change the immutable import identity.
    address=dict(schema=SCHEMA,sources=source_ids,models=sorted(model_ids))
    key=digest(address)
    catalog=value.get('catalog',{})
    evidence=catalog.get('model_evidence',{})
    known_legacy=key in catalog.get('imports',{}) and all(
        row['catalog_evidence'] in evidence.get(mid,[]) for row,mid in zip(models,model_ids))
    if models and not known_legacy:
        key=digest(dict(address,proofs=sorted((mid,row['catalog_evidence']['sha256'])
                                             for row,mid in zip(models,model_ids))))
    bindings=list({p['path']:p for p in inputs}.values());bindings.sort(key=lambda p:p['path'])
    context=OperationContext.create(project_id=primary,origin_project_id=project_id or primary,experiment_id=value['experiment_id'],
        operation='INGEST_CATALOG_'+kind,input_commit=digest(bindings),authority=authority,source_hash=local_source(),
        recipe=dict(schema=SCHEMA),parameters=dict(project_ids=projects,kind=kind,import_key=key),
        runtime=dict(role='CATALOG_PREVIEW',python=platform.python_version(),process=process_identity(),actor_os_user=getpass.getuser()))
    summary=dict(ready_sources=len(sources),ready_models=len(models),missing=len(missing),
                 targets=sorted({r['target'] for r in sources+models}),bytes=sum(r['data']['bytes'] for r in sources)+sum(r['weights']['bytes'] for r in models),
                 biological_units=sorted({value['projects'][p]['biological_unit_id'] for p in projects}),training_started=False)
    result=sealed(dict(schema=PREVIEW,experiment_id=value['experiment_id'],root=str(root),expected_revision=value['revision'],
        expected_commit=S.source_token(root),context=context.to_dict(),kind=kind,origin=str(path),project_ids=projects,
        sources=sources,models=models,model_ids=model_ids,source_ids=source_ids,missing=missing,inputs=bindings,summary=summary,details=details,
        selected_targets=[t for t in TARGETS if t in targets],
        volume_authority=str(Path(volume_authority).expanduser().resolve()) if volume_authority else None,
        weight_locations=weights or {},weight_relocation_allowed=kind=='MODELS' and read_json(path).get('schema') in ('compass.operator-selective-return/1','compass.xy-model-collection/1'),import_key=key))
    pointer=root/'catalog/previews'/(result['id']+'.json');atomic_json(pointer,result)
    ref=dict(file=str(pointer.relative_to(root)),sha256=file_hash(pointer))
    if kind=='SOURCES' and len(projects)==1:
        atomic_json(_source_pointer(root,projects[0]),ref)
    atomic_json(root/'catalog'/('LAST_'+kind+'.json'),ref)
    return result


def _source_pointer(root,pid):
    return root/'catalog'/('LAST_SOURCES-'+digest(pid)+'.json')


def saved_preview(root,kind,*,project_id=None):
    """Never put the last experiment-wide source import under another animal."""
    require(kind in ('SOURCES','MODELS'),'CATALOG_KIND','Выберите TRAIN/CHECK либо модели.')
    root=Path(root).resolve()
    registry=E.read(root)
    pid=E.canonical(registry,project_id) if kind=='SOURCES' and project_id else None
    scoped=_source_pointer(root,pid) if pid else None

    def load(path):
        value=verify_sealed(read_json(path),PREVIEW)
        require(value['root']==str(root) and value['kind']==kind and value['experiment_id']==registry['experiment_id']
                and path.resolve()==(root/'catalog/previews'/(sha256(value['id'])+'.json')).resolve()
                and not path.is_symlink() and path.resolve().is_relative_to(root),
                'CATALOG_DESTINATION','Сохранённая проверка другого каталога.')
        return value

    def matches(v):
        return {E.canonical(registry,i) for i in v['project_ids']}=={pid} and all(
            E.canonical(registry,r['project_id'])==pid for r in v['sources'])

    pointer=root/'catalog'/('LAST_'+kind+'.json')
    if scoped and scoped.exists():
        value=load(E.checked(root,read_json(scoped)))
    else:
        value=load(E.checked(root,read_json(pointer))) if not pid or pointer.exists() else None
        if pid and (not value or not matches(value)):
            # Old versions only recorded a global pointer. The committed
            # catalogue names the exact accepted preview for each import.
            records=registry.get('catalog',{}).get('imports',{}).values()
            records=[r for r in records if r['kind']=='SOURCES'
                     and {E.canonical(registry,i) for i in r['project_ids']}=={pid}]
            value=None
            if records:
                record=max(records,key=lambda r:(r['imported_at'],r['preview_id']))
                value=load(root/'catalog/previews'/(sha256(record['preview_id'])+'.json'))
                require(value['import_key']==record['key'],'CATALOG_DESTINATION','Сохранённая проверка другого каталога.')
    require(value and (not pid or matches(value)),'CATALOG_PROJECT','Нет сохранённой проверки для выбранного проекта.')
    return value


def apply(root,preview,*,boundary=lambda:None):
    root=Path(root).resolve();preview=verify_sealed(deepcopy(preview),PREVIEW);value=E.read(root)
    require(preview['root']==str(root) and preview['experiment_id']==value['experiment_id'],
            'CATALOG_DESTINATION','Предпросмотр относится к другому эксперименту.')
    context=OperationContext.read(preview['context'],changing=True)
    require(context['authority']==_authority(root,value) and context['experiment_id']==value['experiment_id']
            and context['project_id'] in value['projects'] and context['input_commit']==digest(preview['inputs']),
            'CATALOG_CONTEXT','Изменились адрес или право записи каталога.')
    previous=value.get('catalog',{}).get('imports',{}).get(preview['import_key'])
    if previous:
        # Reopening a confirmed import is a readback, never a second writer.
        for sid in previous['source_ids']:E.checked(root,value['sources'][sid]['data']);read_evidence(root,value['sources'][sid])
        for mid in previous['model_ids']:E.checked(root,value['models'][mid]['weights']);E.checked(root,value['models'][mid]['card']);read_evidence(root,value['models'][mid])
        return dict(previous,idempotent=True,registry_revision=value['revision'])
    require(S.source_token(root)==preview['expected_commit'] and value['revision']==preview['expected_revision'],
            'CATALOG_PREVIEW_STALE','Эксперимент изменился. Повторите предпросмотр; прежние объекты сохранены.')
    require(preview['sources'] or preview['models'],'CATALOG_NOTHING_READY','Нет готовых единиц для импорта.')
    require(context['source_hash']==local_source(),'CATALOG_SOURCE_CHANGED','Предпросмотр создан другой сборкой. Повторите проверку входов.')
    for p in preview['inputs']:boundary();verify_pointer(p)
    for row in preview['sources']:boundary();verify_acquisition(value,row)
    for row in preview['sources']+preview['models']:boundary();read_evidence(root,row)
    future,model_ids=_prospective(value,root,preview['sources'],preview['models'])
    record=dict(schema='compass.catalog-import/1',key=preview['import_key'],kind=preview['kind'],project_ids=preview['project_ids'],
                source_ids=preview['source_ids'],model_ids=model_ids,missing=preview['missing'],preview_id=preview['id'],
                context_id=context['id'],context=context.to_dict(),imported_at=datetime.now(timezone.utc).isoformat(),
                actor_os_user=getpass.getuser(),training_started=False)
    def change(v):
        require(S.source_token(root)==preview['expected_commit'],'CATALOG_PREVIEW_STALE','Изменился commit перед публикацией.')
        # Recheck source hashes at the commit boundary; no array processing.
        E.install_sources(root,v,preview['sources'])
        for row,mid in zip(preview['models'],model_ids):
            E.check_model_conflict(v,row)
            if mid not in v['models']:v['models'][mid]=deepcopy(row)
        catalog=v.setdefault('catalog',dict(schema=SCHEMA,imports={},locators={},model_evidence={}))
        require(catalog['schema']==SCHEMA,'CATALOG_SCHEMA','Неизвестная версия каталога.')
        catalog['imports'][record['key']]=deepcopy(record)
        for row,mid in zip(preview['models'],model_ids):
            refs=catalog['model_evidence'].setdefault(mid,[])
            if row['catalog_evidence'] not in refs:refs.append(row['catalog_evidence'])
        for pid in preview['project_ids']:
            original=next(p for p in preview['inputs'] if p['path']==preview['origin'])
            locations=catalog['locators'].setdefault(pid,[]);item=dict(kind=preview['kind'],path=preview['origin'],sha256=original['sha256'])
            if item not in locations:locations.append(item)
    updated=E.update(root,change,expected_revision=preview['expected_revision'])
    return dict(record,idempotent=False,registry_revision=updated['revision'])


def cumulative_archive(evidence, intake_id, experiment_id):
    """Resolve accepted research parents without adding them to the production catalog."""
    from .article_cumulative_sources import source_catalog
    return source_catalog(evidence, intake_id, experiment_id)
