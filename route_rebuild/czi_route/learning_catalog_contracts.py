"""Additive catalogue evidence; original cards, GT and numeric commits stay intact."""
from copy import deepcopy
from pathlib import Path
import hashlib,json
import sqlite3
from .analysis_contracts import sealed,verify_sealed
from .core import file_hash
from .remote_contracts import digest,read_json,relative,require
from . import experiment_manager as E

SOURCE_SET='compass.catalog-source-set/1'
SUPPLEMENT='compass.catalog-evidence-supplement/1'
PREVIEW='compass.catalog-preview/1'
ORIGIN='CATALOG_FROZEN_SOURCE_V1'


def read_bound(path):
    """Parse the same JSON bytes whose identity is retained for the commit."""
    path=Path(path).expanduser()
    require(path.is_file() and not path.is_symlink(),'CATALOG_FILE_MISSING','Не найден исходный манифест.')
    data=path.read_bytes();ref=dict(path=str(path.resolve()),sha256=hashlib.sha256(data).hexdigest(),bytes=len(data))
    value=json.loads(data);verify_pointer(ref)
    return value,ref


def registered_sample(directory):
    path=(Path(directory)/'project.sqlite3').resolve()
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        row=db.execute("SELECT value FROM records WHERE kind='sample' AND id='current'").fetchone()
    value=json.loads(row[0]) if row else None
    require(value and value.get('frozen') and not value.get('stale'),'CATALOG_SAMPLE_REQUIRED','Нужна актуальная замороженная выборка TRAIN/CHECK проекта.')
    return value


def pointer(path):
    path=Path(path).expanduser()
    require(path.is_file() and not path.is_symlink(),'CATALOG_FILE_MISSING','Файл отсутствует или является ссылкой.',path=str(path))
    path=path.resolve();return dict(path=str(path),sha256=file_hash(path),bytes=path.stat().st_size)


def verify_pointer(row):
    path=Path(row['path'])
    require(path.is_file() and not path.is_symlink() and path.stat().st_size==row['bytes']
            and file_hash(path)==row['sha256'],'CATALOG_INPUT_CHANGED','Вход изменился после предпросмотра.',path=str(path))
    return path


def child(root,name):
    root=Path(root).resolve();path=root/relative(name)
    require(path.resolve().is_relative_to(root) and not path.is_symlink(),'CATALOG_PATH','Файл выходит за пределы выбранного комплекта.')
    return path


def supplement(root,*,kind,original,files,facts,missing):
    value=sealed(dict(schema=SUPPLEMENT,kind=kind,original=deepcopy(original),files=deepcopy(files),
                      verified_facts=deepcopy(facts),missing=deepcopy(missing),scientific_qualification=False))
    from .core import atomic_json
    path=Path(root)/'catalog/evidence'/(value['id']+'.json')
    if path.exists():require(read_json(path)==value,'CATALOG_EVIDENCE_CONFLICT','Конфликт сохранённого дополнения.')
    else:atomic_json(path,value)
    return E.capture(root,path)


def read_evidence_header(root,row):
    """Identity of the closed metadata only; never opens W/GT/weights."""
    ref=row.get('catalog_evidence')
    if not ref:
        closed=row.get('origin')== 'CATALOG_VERIFIED_EVIDENCE_V1' or isinstance(row.get('origin'),dict) and row['origin'].get('kind')==ORIGIN
        require(not closed,'CATALOG_EVIDENCE_MISSING','Нет дополнения закреплённого каталога.')
        return None
    value=verify_sealed(read_json(E.checked(root,ref)),SUPPLEMENT)
    require(value['kind']==('MODEL' if 'weights' in row else 'SOURCE'),'CATALOG_EVIDENCE_KIND','Дополнение относится к другому типу записи.')
    if value['kind']=='MODEL':
        require(value['original']['weights_sha256']==row['weights']['sha256']
                and value['original']['card_sha256']==row['card']['sha256'],
                'MODEL_PROVENANCE_CONFLICT','Дополнение относится к другой модели.')
    else:
        require(value['original']['data_sha256']==row['data']['sha256'],
                 'CATALOG_SOURCE_CHANGED','Дополнение относится к другой W/GT.')
    return value


def read_evidence(root,row):
    value=read_evidence_header(root,row)
    if value:
        for item in value['files']:E.checked(root,item)
        if value['kind']=='MODEL':
            E.checked(root,row['weights']);E.checked(root,row['card'])
        else:
            E.checked(root,row['data'])
    return value


def capture_closure(source_root,destination,row):
    """Frozen pool/server export retains evidence as well as normalized arrays."""
    value=read_evidence(source_root,row)
    if value:
        for ref in [row['catalog_evidence'],*value['files']]:
            E.capture(destination,E.checked(source_root,ref),expected_sha256=ref['sha256'])


def model_proofs(root,value,row):
    """Supplemental proofs are bound to exactly the same actual weights and card."""
    registered=value.get('catalog',{}).get('model_evidence',{}).get(row['id'],[])
    pointers=[ref for ref in (row.get('catalog_evidence'),*registered) if ref]
    result=[]
    for ref in {p['sha256']:p for p in pointers}.values():
        result.append(read_evidence(root,dict(row,catalog_evidence=ref)))
    return result


def eligibility(root,row):
    E.checked(root,row['weights']);E.checked(root,row['card']);evidence=read_evidence(root,row)
    known=E.exposures(E.read(root),row['id'])['history_known']
    compatible=row['model_engine']=='FULL_CPSAM' or row['model_kind']=='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM'
    return dict(weights='EXACT_WEIGHTS_KNOWN',ancestry='KNOWN' if known else 'ANCESTRY_UNKNOWN',
                fixed_initial=compatible,adaptive_initial=compatible and known,application_profile=bool(row.get('profile_sha256')),
                reasons=([] if known else ['WAIT_TRAIN_VALIDATION'])+([] if compatible else ['PARENT_ARCHITECTURE_INCOMPATIBLE']),evidence=evidence['id'] if evidence else None,
                scientific_qualification=False)


def scoring_policy(value):
    """Identity/compatibility only. Never transforms a recovery score into LoG."""
    recovery=(value.get('automatic_nominations') or {}).get('profile',{})
    if value.get('schema')=='czi-route.suitability-recovery-plan/1' or recovery.get('id')=='INDEPENDENT_LOG_COMPACT_0_2':family='RECOVERY_V0_2'
    elif any(s.get('compact_nomination_profile') for s in value.get('targets',{}).values()):family='PRODUCT_LOG_V1'
    else:family='UNKNOWN'
    return dict(family=family,identity=digest(value),cross_project_thresholds_qualified=False)


def acquisition(value,project_id,scene_id,*,source_sha256=None,source_selectors=None):
    pid,scene=E.scene_key(value,project_id,scene_id)
    project=value['projects'][project_id]
    if project['environment']=='SYNTHETIC':return dict(scope='SYNTHETIC',project=pid,scene=scene)
    from .experiment_identity import snapshot,axes_from_snapshots,_selectors,_geometry,_address
    snap=snapshot(project['directory'])
    found=next((r['value'] for r in snap['scenes'] if r['id']==scene),None)
    require(found is not None,'CATALOG_ACQUISITION_UNKNOWN','Сцена отсутствует в зарегистрированной native-описи.',scene=scene)
    sha=found.get('source_sha256')
    require(sha and source_sha256==sha,'CATALOG_ACQUISITION_CONFLICT','Нужен фактический SHA CZI, совпадающий с зарегистрированным источником.')
    _geometry(found);axes=axes_from_snapshots(snap)['files']
    # Early registered projects retain the actual SHA, selectors and full
    # acquired grid, but not the optional CZI axes receipt. Do not invent H/T=0.
    # This can identify an existing scene; it does not prove a new alias.
    selectors=_selectors(found,axes[sha]) if sha in axes else dict(found.get('selectors') or {})
    require(selectors and all(type(v) is int and v>=0 for v in selectors.values()),
            'CATALOG_ACQUISITION_UNKNOWN','Нет явных native selectors сцены.')
    require(sum(r['value'].get('source_sha256')==sha and r['value'].get('selectors')==found.get('selectors') for r in snap['scenes'])==1,
            'CATALOG_ACQUISITION_CONFLICT','Неоднозначная native-сцена.')
    require(source_selectors is None or all(selectors.get(k)==v for k,v in source_selectors.items()),
            'CATALOG_ACQUISITION_CONFLICT','Селекторы W/GT относятся к другой native-сцене.')
    # A display label/GT revision never participates in acquisition identity.
    return dict(scope='NATIVE_ACQUISITION',**_address(found,selectors))


def canonical_source(value,row):
    source=deepcopy(row);origin=source['project_id'];scope,scene=E.scene_key(value,origin,source['scene_id'])
    canonical=E.canonical(value,origin)
    source.update(project_id=scope if scope!=canonical else canonical,scene_id=scene)
    if scope!=canonical:source['canonical_project_id']=canonical
    source.pop('id',None);source.pop('registered_revision',None)
    if origin!=source['project_id']:source['origin_project_id']=origin
    return source


def verify_acquisition(value,row):
    if row['environment']!='REAL':return
    for prior in value['sources'].values():
        if prior.get('acquisition')==row.get('acquisition') and prior['data']['sha256']==row['data']['sha256'] \
                and E.scene_key(value,prior['project_id'],prior['scene_id'])==E.scene_key(value,row['project_id'],row['scene_id']):
            return  # Previously admitted closed evidence can reopen offline.
    require(row.get('acquisition')==acquisition(value,row['project_id'],row['scene_id'],source_sha256=row.get('acquisition',{}).get('source_sha256')),
            'CATALOG_ACQUISITION_CONFLICT','Native-опора изменилась после проверки входов.')
    sample_sha=row['provenance'].get('project_sample_sha256')
    if sample_sha:
        project=value['projects'][row['provenance']['project_sample_project_id']]
        require(digest(registered_sample(project['directory']))==sample_sha,'CATALOG_SAMPLE_CHANGED','Выборка TRAIN/CHECK изменилась после предпросмотра.')


def validate_catalog(value):
    """Optional additive metadata; legacy registries keep their original shape."""
    catalog=value['catalog']
    require(catalog.get('schema')=='compass.experiment-catalog/1','CATALOG_SCHEMA','Неизвестная версия каталога.')
    for key,record in catalog['imports'].items():
        require(record['schema']=='compass.catalog-import/1' and record['key']==key
                and set(record['project_ids'])<=set(value['projects'])
                and set(record['source_ids'])<=set(value['sources']) and set(record['model_ids'])<=set(value['models'])
                and record['training_started'] is False,'CATALOG_REFERENCE','Нарушена адресная ссылка каталога.')
        if record.get('context'):
            from .operation_context import OperationContext
            context=OperationContext.read(record['context'],changing=True)
            require(context['id']==record['context_id'] and context['experiment_id']==value['experiment_id'],
                    'CATALOG_CONTEXT','Импорт содержит чужой контекст операции.')
    require(set(catalog['locators'])<=set(value['projects']) and set(catalog['model_evidence'])<=set(value['models']),
            'CATALOG_REFERENCE','Каталог содержит ссылку на отсутствующий проект или модель.')

    if 'collections' in catalog:
        from .learning_collections import validate
        validate(value, catalog['collections'])
    if 'channels' in catalog:
        from .learning_channel_catalog import validate
        validate(value, catalog['channels'])
    if 'training_history' in catalog:
        from .learning_route_history import validate
        validate(value, catalog['training_history'])

    if 'training_routes' in catalog:
        from .learning_route import validate
        validate(value, catalog['training_routes'])
