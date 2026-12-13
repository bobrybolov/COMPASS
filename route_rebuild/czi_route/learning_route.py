"""L02 intent and TRAIN-only preflight. The original engines own numerical plans."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from pathlib import Path
import uuid

from . import experiment_manager as E, experiment_state as S
from . import learning_protocol as P, learning_workflow as W, learning_roster as R
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, MODEL_SHA256, RouteError, canonical, file_hash
from .remote_contracts import RemoteError, digest, read_json, require
from .learning_catalog_contracts import pointer, read_evidence
from .ui_text import ui

REQUEST='compass.training-route-request/1'
PREVIEW='compass.training-route-preview/1'
INTENT='compass.training-route-intent/1'
EVALUATION='compass.training-route-evaluation/1'
ENTRY='compass.training-route-entry/1'
INDEX='compass.training-route-index/1'
EVAL_REVISION='compass.training-route-evaluation-revision/1'
MULTI='MULTI_N_2'
XY='LOCAL_XY_0_2'
FIXED50='HISTORICAL_3D_FIXED50'
ADAPTIVE3D='LEGACY_3D_ADAPTIVE_0_5'
SCOPES=('PROJECT','SELECTED','ALL_ACTIVE')
RULES={
    'LOCAL_XY_ADAPTIVE':(XY,'XY','ADAPTIVE','PROJECT','BASE'),
    'LOCAL_XY_FIXED100':(XY,'XY','FIXED_100','PROJECT','BASE'),
    'ORTHOGONAL_3D':(MULTI,'ORTHOGONAL',None,None,'EITHER'),
    'CUMULATIVE':(MULTI,None,None,None,'PARENT'),
    'JOINT_BASE':(MULTI,None,None,'SELECTED','BASE'),
    'ALL_BASE_FIXED100':(MULTI,None,'FIXED_100','ALL_ACTIVE','BASE'),
    'ALL_BASE_ADAPTIVE':(MULTI,None,'ADAPTIVE','ALL_ACTIVE','BASE'),
    'HISTORICAL_3D_FIXED50':(FIXED50,'ORTHOGONAL','FIXED_50','PROJECT','BASE'),
    'LEGACY_3D_ADAPTIVE':(ADAPTIVE3D,'ORTHOGONAL','ADAPTIVE','PROJECT','BASE'),
}
PRESETS=tuple(RULES)
ERRORS=(RemoteError,RouteError,OSError,ValueError,KeyError,TypeError)
# Exact bytes of existing analytical fixture, not a CPSAM checkpoint.
ANALYTICAL_BASE=hashlib.sha256(canonical(dict(level=0.,fixture=True,model_kind='NOT_CPSAM'))+b'\n').hexdigest()


def defaults(preset, *, project_id=None, environment='REAL'):
    require(preset in RULES,'LEARNING_ROUTE_PRESET','Неизвестный пресет обучения.')
    recipe,route,mode,scope,_=RULES[preset]
    return dict(schema=REQUEST,preset=preset,recipe_id=recipe,route=route or 'XY',
        mode=mode or 'FIXED_100',scope=scope or ('PROJECT' if project_id else 'SELECTED'),
        environment=environment,project_id=project_id,project_ids=[] if scope=='ALL_ACTIVE' else [project_id] if project_id else [],
        targets=list(TARGETS),parents={t:None for t in TARGETS},replay_projects={t:[] for t in TARGETS},
        source_ids=None,seed=42,base_path=None,legacy_input=None,legacy_profile=None,
        check_scope=W.SCOPES[0],check_projects=[],application_projects=[],
        execution=dict(location='LOCAL',profile=None,maximum_seconds=604800 if recipe==FIXED50 else 86400),
        model_engine='ANALYTICAL' if environment=='SYNTHETIC' else 'FULL_CPSAM')


def index(value):
    return value.get('catalog',{}).get('training_routes',dict(schema=INDEX,entries={},evaluations={}))


def operation_id(value=None):
    value=str(uuid.uuid4()) if value is None else value
    try:valid=isinstance(value,str) and str(uuid.UUID(value))==value
    except (ValueError,AttributeError,TypeError):valid=False
    require(valid,'LEARNING_ROUTE_ID','Некорректный ID операции.')
    return value


def issue(code,reason,*,target=None,project_id=None):
    return dict(code=code,reason=reason,target=target,project_id=project_id)


def error_issue(error,**kw):
    return issue(getattr(error,'code','LEARNING_ROUTE_INPUT_UNAVAILABLE'),getattr(error,'message',str(error)),**kw)


def _canonical_ids(value, ids, *, environment, active=False):
    require(isinstance(ids,list) and all(isinstance(x,str) and x in value['projects'] for x in ids),
            'LEARNING_PROJECT_SCOPE','Выбран чужой проект.')
    resolved=[E.canonical(value,p) for p in ids]
    require(len(resolved)==len(set(resolved)) and len({value['projects'][p]['biological_unit_id']
            for p in resolved})==len(resolved),'EXPERIMENT_DUPLICATE_N','Повторный биологический образец.')
    require(all(value['projects'][p]['environment']==environment and
                (not active or not value['projects'][p]['archived']) for p in resolved),
            'LEARNING_ENVIRONMENT','Выберите активные проекты одного типа REAL или SYN.')
    return sorted(resolved)


def normalize(value, raw):
    require(isinstance(raw,dict) and raw.get('schema')==REQUEST and isinstance(raw.get('preset'),str) and raw['preset'] in RULES,
            'LEARNING_ROUTE_PRESET','Неизвестный пресет обучения.')
    r=deepcopy(raw);preset=r['preset'];recipe,route,mode,scope,initial=RULES[preset]
    require(set(r)==set(defaults(preset)), 'LEARNING_ROUTE_FIELDS','Неполные или лишние параметры маршрута.')
    require(r['recipe_id']==recipe and r['route'] in ('XY','ORTHOGONAL') and (route is None or r['route']==route)
            and r['mode'] in ('ADAPTIVE','FIXED_100','FIXED_50') and (mode is None or mode==r['mode'])
            and (r['mode']!='FIXED_50' or recipe==FIXED50) and r['scope'] in SCOPES
            and (scope is None or scope==r['scope']),
            'LEARNING_ROUTE_PRESET','Настройки не соответствуют выбранному пресету и рецепту.')
    env=r['environment'];require(env in ('REAL','SYNTHETIC') and r['model_engine'] in ('FULL_CPSAM','ANALYTICAL')
        and (env=='SYNTHETIC' or r['model_engine']=='FULL_CPSAM'),
        'LEARNING_ENVIRONMENT','Выберите активные проекты одного типа REAL или SYN.')
    ts=r['targets'];require(isinstance(ts,list) and ts and all(isinstance(t,str) for t in ts) and len(ts)==len(set(ts)) and set(ts)<=set(TARGETS),
                            'LEARNING_OPTIONS','Неверные каналы или режим.')
    r['targets']=[t for t in TARGETS if t in ts]
    require(isinstance(r['parents'],dict) and set(r['parents'])==set(ts)
            and all(x is None or isinstance(x,str) for x in r['parents'].values())
            and (initial!='BASE' or all(x is None for x in r['parents'].values()))
            and (initial!='PARENT' or all(x is not None for x in r['parents'].values())),
            'LEARNING_ROUTE_INITIAL','Выберите один совместимый источник весов для каждого канала.')
    require(isinstance(r['replay_projects'],dict) and set(r['replay_projects'])==set(ts),
            'LEARNING_ROUTE_REPLAY','Укажите повторно используемые TRAIN для каждого канала.')
    r['replay_projects']={t:_canonical_ids(value,r['replay_projects'][t],environment=env,active=True) for t in r['targets']}
    if r['scope']=='PROJECT':
        require(isinstance(r['project_id'],str) and r['project_id'] in value['projects'],'LEARNING_PROJECT_SCOPE','Выбран чужой проект.')
        r['project_id']=E.canonical(value,r['project_id'])
        selected=_canonical_ids(value,[r['project_id']],environment=env,active=True)
        require(not r['project_ids'] or _canonical_ids(value,r['project_ids'],environment=env,active=True)==selected,
                'LEARNING_ROUTE_SCOPE','Для одного проекта выберите только его TRAIN.')
    elif r['scope']=='ALL_ACTIVE':
        # Form the complete set before looking at readiness.
        selected=sorted(p for p,x in value['projects'].items() if x['environment']==env and not x['archived'])
        supplied=_canonical_ids(value,r['project_ids'],environment=env,active=True)
        require(not supplied or supplied==selected,'LEARNING_ROUTE_ALL_ACTIVE','Все активные проекты должны войти в состав.')
        require(r['source_ids'] is None,'LEARNING_ROUTE_ALL_ACTIVE','Нельзя снять отдельный TRAIN в режиме всех активных проектов.')
    else:
        selected=_canonical_ids(value,r['project_ids'],environment=env,active=True)
    require(selected,'LEARNING_PROJECT_SCOPE','Выберите хотя бы один активный проект.')
    require(all(not set(ids)&set(selected) for ids in r['replay_projects'].values()),
            'LEARNING_ROUTE_REPLAY','Текущий и дополнительный replay-проект не должны повторяться.')
    require(preset=='CUMULATIVE' or not any(r['replay_projects'].values()),
            'LEARNING_ROUTE_REPLAY','Дополнительный replay доступен для накопительного обучения.')
    if recipe!=MULTI:
        require(r['source_ids'] is None and all(x is None for x in r['parents'].values())
                and (recipe==XY or r['targets']==list(TARGETS)),
                'LEARNING_ROUTE_LEGACY','Старый рецепт требует исходные BASE и полный штатный состав каналов/TRAIN.')
        require(r['model_engine']==('ANALYTICAL' if env=='SYNTHETIC' else 'FULL_CPSAM'),
                'LEARNING_ROUTE_LEGACY','Старый рецепт сохраняет исходный тип исполнителя.')
    if r['source_ids'] is not None:
        require(isinstance(r['source_ids'],list) and all(isinstance(s,str) for s in r['source_ids'])
                and len(r['source_ids'])==len(set(r['source_ids'])),'LEARNING_SOURCES','Выберите конкретные текущие TRAIN.')
        r['source_ids']=sorted(r['source_ids'])
    require(type(r['seed']) is int and 0<=r['seed']<(2**31 if recipe==MULTI else 2**31-4096),
            'LEARNING_SEED','Неверный seed/канал.')
    ex=r['execution'];require(isinstance(ex,dict) and set(ex)=={'location','profile','maximum_seconds'}
        and ex['location'] in ('LOCAL','REMOTE') and type(ex['maximum_seconds']) is int
        and (3600 if recipe==ADAPTIVE3D else 60)<=ex['maximum_seconds']<=604800
        and (ex['profile'] is None or isinstance(ex['profile'],str)),'LEARNING_OPTIONS','Неверные настройки обучения.')
    if recipe==FIXED50:
        from .real_training_protocol import protocols
        require(ex['maximum_seconds']==protocols()['P08']['runtime']['maximum_service_wall_seconds'],
                'LEARNING_ROUTE_LEGACY','Старый рецепт требует исходные BASE и полный штатный состав каналов/TRAIN.')
    for field in ('base_path','legacy_input','legacy_profile'):
        require(r[field] is None or isinstance(r[field],str),'LEARNING_ROUTE_FIELDS','Неполные или лишние параметры маршрута.')
        if r[field]:r[field]=str(Path(r[field]).expanduser().resolve())
    require(r['check_scope'] in W.SCOPES,'LEARNING_CHECK_SCOPE','Неизвестная область CHECK.')
    for k in ('check_projects','application_projects'):
        r[k]=_canonical_ids(value,r[k],environment=env)
    # Dynamic intent; frozen members are stored separately.
    r['project_ids']=[] if r['scope']=='ALL_ACTIVE' else selected
    return r,selected


def recipe(recipe_id):
    if recipe_id==MULTI:return deepcopy(P.MULTIPROJECT_RECIPE),digest(P.MULTIPROJECT_RECIPE)
    if recipe_id==XY:
        from .xy_protocol import RECIPE
        return deepcopy(RECIPE),digest(RECIPE)
    if recipe_id==FIXED50:
        from .real_training_protocol import protocols,protocol_identity
        return protocols(),protocol_identity()
    from .adaptive_protocol import protocol,protocol_identity
    return protocol(),protocol_identity()


def _initial(root,value,r,target,base):
    mid=r['parents'][target]
    if mid is None:
        return dict(kind='BASE',model_id=None,weights_sha256=base['weights_sha256'],card_sha256=None,
            root_base_sha256=MODEL_SHA256,ancestry=dict(source_identities=[],biological_units=[],history_known=True))
    require(mid in value['models'],'LEARNING_PARENT_MISSING','Исходная модель отсутствует в каталоге.')
    m=value['models'][mid]
    from .learning_catalog_history import describe
    require(m['target']==target and m['route']==r['route'] and m['status']=='FINAL_MODEL_READY'
            and m['data_environment']==r['environment'] and m['model_engine']==r['model_engine']
            and (r['model_engine']!='ANALYTICAL' or m['model_kind']=='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM'),
            'LEARNING_PARENT_INCOMPATIBLE','Несовместимый канал, маршрут или тип исходной модели.')
    engine_history_known=True
    for row in E.lineage(value,mid):
        E.checked(root,row['weights']);card=read_json(E.checked(root,row['card']))
        evidence=read_evidence(root,row)
        for sid in card.get('source_TRAIN',[]):
            if sid in value['sources']:
                historical=value['sources'][sid]
                require(historical['role']=='TRAIN','CHECK_TRAINING_FORBIDDEN','В истории градиентного обучения найден CHECK.')
                require(historical['target']==target,'LEARNING_PARENT_INCOMPATIBLE','Несовместимый канал, маршрут или тип исходной модели.')
            elif not evidence:
                # The existing executor cannot close a scene-name-only
                # historical card without the exact accepted supplement.
                engine_history_known=False
        require(row['target']==target and row['route']==r['route'] and row['model_engine']==r['model_engine']
                and row['data_environment']==r['environment']
                and card.get('target')==target and card.get('sha256')==row['weights']['sha256']
                and card.get('base_root_sha256',card.get('base_sha256',card.get('base_model_sha256',card.get('base_checkpoint_sha256'))))==MODEL_SHA256,
                'LEARNING_ROUTE_BASE_LINEAGE','Корневые BASE, канал или маршрут предшественника не совпали.')
    history=describe(root,value,mid)
    exposure=E.exposures(value,mid)
    exposure['history_known']=exposure['history_known'] and history['history_state']=='KNOWN' and engine_history_known
    return dict(kind='PARENT',model_id=mid,weights_sha256=m['weights']['sha256'],card_sha256=m['card']['sha256'],
        root_base_sha256=MODEL_SHA256,ancestry=exposure,history=history['ancestry'])


def _base(r):
    if r['model_engine']=='ANALYTICAL':
        return dict(kind='SYNTHETIC_FIXTURE',weights_sha256=ANALYTICAL_BASE if r['recipe_id']==MULTI else None,
                    root_base_sha256=MODEL_SHA256,ref=None)
    supplied=r['base_path'] or str(Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2')
    ref=pointer(supplied)
    require(ref['sha256']==MODEL_SHA256,'LEARNING_BASE','Нужны закреплённые исходные cpsam v2.')
    return dict(kind='CPSAM',weights_sha256=ref['sha256'],root_base_sha256=MODEL_SHA256,ref=ref)


def source_binding(s):
    # Immutable content and scientific identity, never experiment revision.
    return {k:deepcopy(s.get(k)) for k in ('id','project_id','biological_unit_id','scene_id','target',
        'role','native_identity','data','geometry','acquisition','reference_ready','positive_reference',
        'environment','provenance')}


@dataclass(frozen=True)
class _CatalogTrain:
    path: Path
    binding: dict
    objects: dict
    manifest: dict
    sources: list


def _catalog_xy_input(root,value,snapshot,pid,rows,targets,requested):
    """Recover a single, already admitted XY TRAIN package from the catalog.

    A source preview is insufficient. Every selected registry entry must pin
    the same original TRAIN manifest, its own files and the current sample.
    A historical acquisition may have a new UUID, never a new observation.
    """
    from .learning_catalog_contracts import read_evidence_header
    from .xy_data import match_scope,source_manifest,scope_from_project
    from .xy_protocol import RECIPE,PROFILE
    from .real_training_data import checked_file
    proof=[read_evidence_header(root,row) for row in rows]
    pins={(item or {}).get('original',{}).get('manifest_sha256') for item in proof}
    if not rows or len(pins)!=1 or None in pins:return None
    pin=pins.pop()
    if requested and pointer(requested)['sha256']!=pin:return None
    objects={ref['sha256']:ref for item in proof for ref in item['files']}
    if pin not in objects:return None
    path=E.checked(root,objects[pin])
    if read_json(path).get('schema')!='compass.xy-training-input/1':return None
    path,manifest,sources=source_manifest(path,'TRAIN')
    require(file_hash(path)==pin,'CATALOG_INPUT_CHANGED','Изменён исходный набор GT.')
    owner=manifest['project_id']
    require(snapshot['project_id']==pid and E.scene_scope(value,owner)==pid and manifest['role']=='TRAIN'
            and len(manifest['sources'])==2 and manifest['recipe_sha256']==digest(RECIPE)
            and manifest['profile']==PROFILE and manifest['profile_sha256']==digest(PROFILE)
            and set(targets)<=set(manifest['targets']),
            'LEARNING_ROUTE_LEGACY_INPUT','Не совпал проект исходного TRAIN.')
    original=manifest.get('project_binding') or {}
    match_scope(manifest,original)
    sample=next((r['value'] for r in snapshot['records'] if r['kind']=='sample' and r['id']=='current'),{})
    scenes={s['scene_key'] for s in sample.get('selected',[]) if R._role(s.get('role'))=='TRAIN'}
    mapped={s['scene_key']:E.scene_key(value,owner,s['scene_key'])[1] for s in sources}
    require(sample.get('frozen') and not sample.get('stale') and len(scenes)==2 and set(mapped.values())==scenes
            and (owner!=pid or (original['sample_id']==sample['freeze_id'] and original['sample_sha256']==digest(sample))),
            'XY_PROJECT_BINDING','TRAIN/CHECK относятся к другому проекту или выборке.')
    # An existing live owner binding must still pass the original check.
    if any(r['kind']=='annotation_task' and r['value'].get('owner_snapshot')
           and r['value'].get('scene_key') in scenes and r['value'].get('target') in targets
           for r in snapshot['records']):
        match_scope(dict(project_id=pid,role='TRAIN',targets=targets,sources=sources),
                    scope_from_project(snapshot,targets,'TRAIN'))
    require(len(rows)==2*len(targets) and
            {(E.scene_key(value,row['project_id'],row['scene_id']),row['target']) for row in rows}
            =={((pid,scene),t) for scene in scenes for t in targets},
            'LEARNING_ROUTE_LEGACY_INPUT','Пакет старого рецепта не совпал с выбранным TRAIN.')
    for row,item in zip(rows,proof):
        prov=row['provenance']
        stack=next((s for s in sources if (pid,mapped[s['scene_key']])==
                    E.scene_key(value,row['project_id'],row['scene_id'])),None)
        require(stack and row['role']=='TRAIN' and prov.get('project_sample_project_id')==owner
                and prov.get('project_sample_sha256')==digest(sample),
                'LEARNING_ROUTE_LEGACY_INPUT','Пакет старого рецепта не совпал с выбранным TRAIN.')
        target=stack['targets'][row['target']]
        descriptors=[stack[k] for k in ('W','context_W','preparation_manifest')]+[target['current'],target['snapshot']]
        have={f['sha256'] for f in item['files']}
        require(prov['annotation_task_id']==target['task']['id'] and pin in have
                and all(d['sha256'] in have and d['bytes']==objects[d['sha256']]['bytes'] for d in descriptors),
                'LEARNING_ROUTE_LEGACY_INPUT','Не совпали W, GT, подготовка или Z старого рецепта.')
        if requested:
            for d in descriptors:checked_file(Path(requested).parent,d)
    scope=dict(original,project_id=pid,sample_id=sample['freeze_id'],sample_sha256=digest(sample),
               targets=targets,references=[ref for ref in original['references'] if ref['target'] in targets])
    match_scope(dict(project_id=pid,role='TRAIN',targets=targets,sources=sources),scope)
    binding=dict(origin_project_id=owner,manifest_sha256=pin,scene_map=mapped,scope=scope)
    return _CatalogTrain(path,binding,objects,manifest,sources)


def _legacy_input(root,value,r,selected,rows):
    recipe_id=r['recipe_id'];pid=selected[0]
    if r['environment']=='SYNTHETIC':
        require(recipe_id!=FIXED50,'LEARNING_ROUTE_LEGACY_REAL','Исторический fixed50 доступен только с принятым исходным REAL TRAIN.')
        effective=['SYNTH_XY_A','SYNTH_XY_B']
        if recipe_id==ADAPTIVE3D:
            from .adaptive_synthetic import SyntheticBackend
            effective=SyntheticBackend(TARGETS[0]).identity()['sources']
        return dict(kind='SYNTHETIC_ENGINE_FIXTURE',input_ref=None,profile_ref=None,effective_scenes=effective,
                    registered_arrays_used=False)
    context=E.project_context(value['projects'][pid]['directory'])
    from .xy_data import source_manifest,scope_from_project,match_scope
    from .real_training_data import input_manifest,checked_file
    path=Path(r['legacy_input'] or context['training_manifest'] or '')
    catalog=None
    if recipe_id==XY:
        requested=r['legacy_input'] or (str(path) if path.is_file() else None)
        catalog=_catalog_xy_input(root,value,context['snapshot'],pid,rows,r['targets'],requested)
        if catalog:path=catalog.path
    require(path.is_file(),'LEARNING_ROUTE_LEGACY_INPUT','Не найден исходный пакет двух TRAIN старого рецепта.')
    if catalog:
        manifest,sources=catalog.manifest,catalog.sources
    elif recipe_id==XY:
        path,manifest,sources=source_manifest(path,'TRAIN')
    else:
        from .adaptive_data import train_closure
        manifest=input_manifest(path,verify_files=False);train_closure(manifest);sources=manifest['sources']
    if not catalog:
        scope=scope_from_project(context['snapshot'],r['targets'],'TRAIN')
        require(manifest.get('project_id') in (None,pid),'LEARNING_ROUTE_LEGACY_INPUT','Не совпал проект исходного TRAIN.')
        match_scope(dict(project_id=pid,role='TRAIN',targets=r['targets'],sources=sources),scope)
    def verify_file(ref):
        return E.checked(root,catalog.objects[ref['sha256']]) if catalog else checked_file(path.parent,ref)
    require(len({s['W']['sha256'] for s in sources})==2,'XY_DUPLICATE_TRAIN','Две копии одного W не являются двумя TRAIN.')
    # Only files addressed by the two TRAIN, never the full roster file list.
    mapping={t:{} for t in r['targets']};train_contract=[]
    for s in sources:
        descriptors=('W','preparation_manifest')+(('context_W',) if recipe_id==XY else ())
        contract=dict(scene=s['scene_key'],role=s['role'],files={k:s[k]['sha256'] for k in descriptors},targets={})
        for key in descriptors:verify_file(s[key])
        for target in r['targets']:
            address=E.scene_key(value,catalog.binding['origin_project_id'] if catalog else pid,s['scene_key'])
            matches=[row for row in rows if row['target']==target and E.scene_key(value,row['project_id'],row['scene_id'])==address]
            require(len(matches)==1,'LEARNING_ROUTE_LEGACY_INPUT','Пакет старого рецепта не совпал с выбранным TRAIN.')
            row=matches[0];mapping[target][s['scene_key']]=row['id'];prov=row['provenance'];task=s['targets'][target]['task']
            require(prov.get('W_sha256')==s['W']['sha256'] and prov.get('GT_sha256')==s['targets'][target]['snapshot']['sha256']
                    and prov.get('preparation_sha256')==s['preparation_manifest']['sha256']
                    and row['geometry']['source_z']==task['source_Z'] and row['geometry']['spacing_zyx_um']==task['spacing_zyx_um'],
                    'LEARNING_ROUTE_LEGACY_INPUT','Не совпали W, GT, подготовка или Z старого рецепта.')
            require(len(task['source_Z'])==9 and row['geometry'].get('shape_zyx',[9,512,512])==[9,512,512],
                    'XY_GEOMETRY','Нужны9 регулярных acquired XY с точным target binding.')
            for key in ('current','snapshot'):verify_file(s['targets'][target][key])
            contract['targets'][target]=dict(task=task,current=s['targets'][target]['current']['sha256'],
                snapshot=s['targets'][target]['snapshot']['sha256'],
                complete_reference=(manifest.get('complete_references') or {}).get(task['id']))
            if r['mode']=='ADAPTIVE':
                require(row['positive_reference'],'WAIT_TRAIN_VALIDATION','Для старого адаптивного рецепта нужны положительные GT двух TRAIN.')
        train_contract.append(contract)
    profile_ref=None
    if recipe_id==ADAPTIVE3D:
        require(r['legacy_profile'],'LEARNING_ROUTE_PROFILE','Выберите сохранённый профиль TRAIN старого 3D-рецепта.')
        from .adaptive_data import preflight
        profile_ref=pointer(r['legacy_profile']);preflight(path,read_json(profile_ref['path']))
    return dict(kind='BOUND_ORIGINAL_TRAIN',input_ref=pointer(path),profile_ref=profile_ref,
                **({'catalog_train':catalog.binding} if catalog else {}),
                effective_scenes=[s['scene_key'] for s in sources],registered_arrays_used=True,source_map=mapping,
                train_contract_sha256=digest(dict(sources=train_contract,owner_completion=manifest.get('owner_completion'))))


def legacy_dose(recipe_id,r,rows,legacy):
    per=9 if recipe_id==XY else 25
    result={};folds={}
    for t in r['targets']:
        selected=[s for s in rows if s['target']==t]
        require(len(selected)==2 and len({s['biological_unit_id'] for s in selected})==1,
                'LEARNING_ROUTE_LEGACY','Старый рецепт требует два TRAIN одного проекта.')
        if r['mode']=='ADAPTIVE':
            require(all(s['positive_reference'] for s in selected),'WAIT_TRAIN_VALIDATION',
                    'Для старого адаптивного рецепта нужны положительные GT двух TRAIN.')
        effective=legacy['effective_scenes']
        order=([legacy['source_map'][t][scene] for scene in effective]
               if legacy['registered_arrays_used'] else sorted(s['id'] for s in selected))
        folds[t]=[dict(id='A_to_B',fit=[order[0]],validation=[order[1]],scope='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK',
                       effective_fit=[effective[0]],effective_validation=[effective[1]]),
                  dict(id='B_to_A',fit=[order[1]],validation=[order[0]],scope='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK',
                       effective_fit=[effective[1]],effective_validation=[effective[0]])] if r['mode']=='ADAPTIVE' else []
        epochs=50 if recipe_id==FIXED50 else 100
        result[t]=dict(updates_per_epoch=2*per,biological_units=1,unique_TRAIN=2,
            source_shares={s['id']:.5 for s in selected},epochs=epochs,
            fixed_updates=epochs*2*per if not folds[t] else None,
            maximum_final_updates=epochs*2*per,maximum_search_updates=epochs*2*per if folds[t] else 0,
            fold_doses={f['id']:dict(updates_per_epoch=per,maximum_updates=epochs*per) for f in folds[t]})
    return result,folds


def _profiles(r,legacy):
    if r['route']=='XY':
        from .xy_protocol import PROFILE
        return dict(kind='PINNED_XY',profile=deepcopy(PROFILE),sha256=digest(PROFILE),CHECK_used=False)
    if r['recipe_id']==FIXED50:
        return dict(kind='HISTORICAL_FIXED50',state='NO_INNER_FOLDS',CHECK_used=False)
    if r['recipe_id']==ADAPTIVE3D:
        ref=(legacy or {}).get('profile_ref')
        return dict(kind='LEGACY_PROFILE' if ref else 'SYNTHETIC_ENGINE_FIXTURE' if legacy else 'WAIT_FIT_PROFILE',
                    sha256=ref['sha256'] if ref else None,CHECK_used=False)
    from .adaptive_profiles import recipe as profile_recipe
    return dict(kind='FIT_SIDE_TRAIN_ONLY',recipe_sha256=digest(profile_recipe()),state='WAIT_FIT_PROFILE',CHECK_used=False)


def evaluation_roster(root,value,r,initials,selected,signature,*,snapshots=None):
    historical={n for i in initials.values() for n in i['ancestry']['biological_units']}
    contributing=set(selected)|{p for p,x in value['projects'].items() if x['biological_unit_id'] in historical
                                and x['environment']==r['environment']}
    contributing.update(p for ids in r['replay_projects'].values() for p in ids)
    scope=r['check_scope'];application=set(r['application_projects'])
    ps=(contributing|application if scope==W.SCOPES[0] else contributing if scope==W.SCOPES[1] else application if scope==W.SCOPES[2] else set(r['check_projects']))
    metadata=R.capture_project_metadata(value,ps,captured=snapshots)
    rosters=R.resolve(root,value,'CHECK',project_ids=sorted(ps),targets=r['targets'],verify=False,project_snapshots=metadata)
    from .learning_collections import _same_region,_linked_sources
    exposed_by_target={t:[s for s in value['sources'].values() if s['target']==t and s['role']=='TRAIN'
        and s['native_identity'] in set(initials.get(t,{}).get('ancestry',{}).get('source_identities',[]))]
        for t in r['targets']}
    readback=deepcopy(rosters['rows'])
    for row in readback:
        if not row['source_id']:continue
        s=value['sources'][row['source_id']];exposed=exposed_by_target[row['target']]
        if any(_same_region(value,a,s) for a in _linked_sources(value,exposed)):
            row['reasons']=list(dict.fromkeys(row['reasons']+['TRAIN_CHECK_OVERLAP']))
        if not initials.get(row['target'],{}).get('ancestry',{}).get('history_known',False):
            row['reasons']=list(dict.fromkeys(row['reasons']+['ANCESTRY_UNKNOWN']))
    ids=sorted(x['source_id'] for x in readback if x['declared'] and x['source_id'] and not x['reasons'])
    return sealed(dict(schema=EVALUATION,experiment_id=value['experiment_id'],training_signature=signature,
        targets=r['targets'],scope=scope,project_ids=sorted(ps),rows=readback,
        declarations=rosters['declarations'],expected_units=rosters['expected_units'],candidate_source_ids=ids,
        arms={t:['BASE']+(['PARENT'] if r['parents'][t] else [])+['CHILD'] for t in r['targets']},
        state='READY_METADATA' if rosters['declaration_complete'] and len(ids)==rosters['expected_units'] else 'WAIT_GT_OR_INDEPENDENCE',
        CHECK_selection=False,CHECK_arrays_read=0,scientific_qualification=False))


def preview(root, request, *, op=None, value=None, progress=lambda message:None):
    """Explicit verified preflight; CHECK remains a separate metadata roster."""
    from .server.qualification import code_identity
    root=Path(root).resolve();value=E.read(root) if value is None else value
    r,selected=normalize(value,request);op=operation_id(op)
    blockers=[];warnings=[];rows=[];train_rosters={};initials={};verified_shapes={};legacy=None
    if not S.managed(root) or value.get('_portable'):
        blockers.append(issue('OPERATION_AUTHORITY_MIGRATION_REQUIRED',ui('Нужен управляемый реестр с правом записи.')))
    else:
        try:S.writable(S.read(root),root)
        except ERRORS as e:blockers.append(error_issue(e))
    try:base=_base(r)
    except ERRORS as e:base=dict(kind='MISSING',weights_sha256=None,root_base_sha256=MODEL_SHA256,ref=None);blockers.append(error_issue(e))
    rec,recipe_hash=recipe(r['recipe_id'])
    all_scopes=sorted(set(selected)|{p for ids in r['replay_projects'].values() for p in ids})
    progress('TRAIN · W / GT')
    snapshots=R.capture_project_metadata(value,all_scopes)
    explicit=set(r['source_ids']) if r['source_ids'] is not None else None
    used=set()
    for index,t in enumerate(r['targets'],1):
        progress(f"TRAIN · {t} · {index}/{len(r['targets'])}")
        ps=sorted(set(selected)|set(r['replay_projects'][t]))
        roster=R.resolve(root,value,'TRAIN',project_ids=ps,targets=[t],verify=True,project_snapshots=snapshots)
        train_rosters[t]=roster
        if not roster['declaration_complete']:
            blockers.append(issue('WAIT_TRAIN_ROSTER',ui('Нужен объявленный состав TRAIN каждого выбранного проекта.'),target=t))
        candidates=set(roster['verified_source_ids'])
        chosen=candidates if explicit is None else candidates&explicit
        unavailable=[row for row in roster['rows'] if row['declared'] and row['source_id'] not in candidates]
        if explicit is None and unavailable:
            blockers.append(issue('WAIT_TRAIN',ui('Не все объявленные TRAIN выбранного канала готовы.'),target=t))
        elif explicit is not None and any(row['declared'] and row['source_id'] not in chosen for row in roster['rows']):
            warnings.append(issue('EXPLICIT_TRAIN_SUBSET',ui('Выбран только явно указанный поднабор TRAIN.'),target=t))
        chosen_rows=[value['sources'][sid] for sid in sorted(chosen)]
        # Registry metadata does not replace the selected TRAIN array
        # contract. Open only these TRAIN; CHECK coverage stays metadata.
        from .learning_data import arrays
        for source in chosen_rows:
            try:
                image,gt,support=arrays(root,source)
                require(list(image.shape)==source['geometry'].get('shape_zyx',list(image.shape))
                    and gt is not None and bool(gt.any())==source['positive_reference'],
                    'LEARNING_SOURCE_GRID','Нужны конечная W ZYX и явная поддержка.')
                verified_shapes[source['id']]=list(image.shape)
                del image,gt,support
            except ERRORS as e:blockers.append(error_issue(e,target=t,project_id=E.canonical(value,source['project_id'])))
        for pid in ps:
            if not any(E.canonical(value,s['project_id'])==pid for s in chosen_rows):
                blockers.append(issue('WAIT_TRAIN',ui('Нет выбранного готового TRAIN для проекта и канала.'),target=t,project_id=pid))
        rows.extend(chosen_rows);used.update(chosen)
        try:
            initial=_initial(root,value,r,t,base);initials[t]=initial;exposure=initial['ancestry']
            if not exposure['history_known']:
                warning=issue('ANCESTRY_UNKNOWN',ui('История предшественника неполная; доступна только явная фиксированная доза.'),target=t)
                (blockers if r['mode']=='ADAPTIVE' else warnings).append(warning)
            if r['preset']=='CUMULATIVE':
                require(any(s['native_identity'] not in exposure['source_identities'] for s in chosen_rows
                    if E.canonical(value,s['project_id']) in selected),'LEARNING_ROUTE_NO_NEW_TRAIN','Выберите новый TRAIN для накопительного обучения.')
                require(all(s['native_identity'] in exposure['source_identities'] for s in chosen_rows
                    if E.canonical(value,s['project_id']) in r['replay_projects'][t]),
                    'LEARNING_ROUTE_REPLAY','Дополнительный replay должен относиться к подтверждённым прежним TRAIN.')
        except ERRORS as e:blockers.append(error_issue(e,target=t))
    if explicit is not None and used!=explicit:blockers.append(issue('LEARNING_STALE_SOURCE',ui('Выбранный TRAIN недоступен, не объявлен или устарел.')))
    rows=sorted(rows,key=lambda s:s['id']);dose_map={};fold_map={}
    if not blockers:
        try:
            if r['recipe_id']==MULTI:
                projection=W.preview(value,[s['id'] for s in rows],r['targets'],
                    initializations={t:[r['parents'][t]] for t in r['targets']},route=r['route'],mode=r['mode'],seed=r['seed'],
                    application_projects=r['application_projects'],check_scope=r['check_scope'],check_projects=r['check_projects'])
                for t in r['targets']:
                    ts=[s for s in rows if s['target']==t]
                    f=P.folds(ts,initials[t]['ancestry'],base_seed=r['seed']) if r['mode']=='ADAPTIVE' else []
                    require(f==projection['folds'][t],'WAIT_TRAIN_VALIDATION','Профиль предшественника требует повторной проверки TRAIN.')
                    fold_map[t]=f
                    d=deepcopy(projection['dose'][t]);fd={k['id']:P.dose([s for s in ts if s['id'] in k['fit']],r['route'],recipe=rec) for k in f}
                    d.update(epochs=100,fixed_updates=d['fixed100_updates'] if not f else None,
                        maximum_final_updates=d['fixed100_updates'],fold_doses=fd,
                        maximum_search_updates=sum(x['fixed100_updates'] for x in fd.values()))
                    dose_map[t]=d
                    if f and any(k['scope']=='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK' for k in f):
                        warnings.append(issue('WITHIN_ONE_N_HELD_OUT_WHOLE_STACK',ui('Внутренняя проверка по стекам одного n, не по новому животному.'),target=t))
            else:
                if r['route']=='ORTHOGONAL':
                    from .learning_data import require_volume_reference
                    for s in rows:require_volume_reference(s)
                legacy=_legacy_input(root,value,r,selected,rows)
                dose_map,fold_map=legacy_dose(r['recipe_id'],r,rows,legacy)
                if legacy['kind']=='SYNTHETIC_ENGINE_FIXTURE':
                    warnings.append(issue('SYNTHETIC_ENGINE_FIXTURE',ui('Старый SYN-исполнитель использует собственные фантомы, не загруженные массивы каталога.')))
                if r['mode']=='ADAPTIVE':
                    warnings.append(issue('WITHIN_ONE_N_HELD_OUT_WHOLE_STACK',ui('Внутренняя проверка по стекам одного n, не по новому животному.')))
        except ERRORS as e:blockers.append(error_issue(e))
    if r['route']=='XY':warnings.append(issue('WAIT_Z_ASSEMBLY',ui('Объёмная сборка Z — отдельный этап после обучения XY.')))
    if r['execution']['location']=='REMOTE':
        if r['recipe_id']!=MULTI:
            blockers.append(issue('LEARNING_ROUTE_LEGACY_LOCAL',ui('Этот исторический рецепт выполняется в локальном штатном исполнителе. Для сервера выберите межпроектный рецепт.')))
        elif not r['execution']['profile']:
            blockers.append(issue('LEARNING_ROUTE_SERVER_REQUIRED',ui('Выберите сохранённый профиль совместимого сервера до закрепления плана.')))
        else:warnings.append(issue('WAIT_EXECUTION_PROFILE',ui('Серверное выполнение проверяется отдельно; задания сейчас не отправляются.')))
    profiles=_profiles(r,legacy);source_hash=code_identity()
    replay={t:[s['id'] for s in rows if s['target']==t and s['native_identity'] in
        initials.get(t,{}).get('ancestry',{}).get('source_identities',[])] for t in r['targets']}
    signature=None
    bindings=[source_binding(s) for s in rows]
    if not blockers:
        signature=digest(dict(route=r['route'],mode=r['mode'],recipe_sha256=recipe_hash,seed=r['seed'],
            engine=r['model_engine'],source_hash=source_hash,targets=r['targets'],
            sources=bindings,verified_shapes=verified_shapes,initializations={t:{k:v for k,v in i.items() if k!='history'} for t,i in initials.items()},
            folds=fold_map,profiles=profiles,legacy=({k:v for k,v in legacy.items() if k not in ('input_ref','profile_ref')} if legacy else None)))
    progress('CHECK · ID')
    evaluation=evaluation_roster(root,value,r,initials,selected,signature,snapshots=snapshots)
    return sealed(dict(schema=PREVIEW,operation_id=op,experiment_id=value['experiment_id'],
        member_revision=value['revision'],member_commit=value.get('_composite_commit'),request=r,
        scope=r['scope'],project_ids=selected,gradient_project_ids=all_scopes,route=r['route'],mode=r['mode'],
        recipe_id=r['recipe_id'],recipe_sha256=recipe_hash,targets=r['targets'],seed=r['seed'],
        initializations=initials,base=base,gradient_roster=train_rosters,source_ids=[s['id'] for s in rows],
        source_bindings=bindings,verified_shapes=verified_shapes,replay_roster=replay,inherited_history={t:i['ancestry'] for t,i in initials.items()},
        fold_plan=fold_map,dose=dose_map,profile_plan=profiles,legacy=legacy,
        training_signature=signature,evaluation=evaluation,execution_intent=r['execution'],
        effective_engine=r['recipe_id'],source_hash=source_hash,blockers=blockers,warnings=warnings,
        ready=not blockers,CHECK_arrays_read=0,training_started=False,scientific_qualification=False))


# Public route functions keep the writer and its adapters separate from preflight.
def freeze(root,preview_):
    from .learning_route_freeze import freeze as execute
    return execute(root,preview_)


def read_intent(root,operation_id,*,value=None):
    from .learning_route_freeze import read_intent as read
    return read(root,operation_id,value=value)


def validate(value,collection):
    from .learning_route_freeze import validate as check
    return check(value,collection)


def revise_evaluation(root,operation_id,*,expected_revision=None):
    from .learning_route_freeze import revise_evaluation as save
    return save(root,operation_id,expected_revision=expected_revision)
