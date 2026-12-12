"""M07b CHECK matrix: immutable versions of selection, weights and observations."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from . import experiment_comparison as C, experiment_manager as E, experiment_state as State
from . import learning_assembly as A, learning_catalog_history as History, learning_collections as Collections
from .analysis_contracts import identity, read, require, sealed, verify_sealed
from .core import MODEL_SHA256, TARGETS, RouteError, atomic_json
from .remote_contracts import RemoteError, sha256
from .xy_volume_acceptance import durable_json

PLAN = 'compass.experiment-transfer-plan/1'
REPORT = 'compass.experiment-transfer-matrix/1'
LEVELS = ('XY', '3D')
INPUTS = ('W', 'RAW')
FAILURES = (RouteError, RemoteError, OSError)


def folder(root):
    result=Path(root).resolve()/'check-transfer'
    require(not result.is_symlink(),'TRANSFER_PATH','Каталог матрицы должен находиться внутри эксперимента.')
    return result


def sha(value):
    sha256(value)
    return value


def scope(root):
    base=E.read(root)
    state=C.read_registry(root,base)
    return base,state


def _collection_rows(base,revision,projects,targets):
    """Keep declared stacks even if a channel has no accepted reference."""
    declared={}
    for item in revision['rows']:
        p,s,t=item['project_id'],item['scene_id'],item['target']
        if p not in projects:
            continue
        slots=declared.setdefault((p,s),{})
        require(t not in slots,'TRANSFER_CHECK_SCOPE','Две версии GT в одном канале и стеке.')
        slots[t]=item
    for pid in sorted(projects-set(p for p,_ in declared)):
        declared[pid,None]={}
    for (pid,scene),values in sorted(declared.items(),key=lambda item:(item[0][0],item[0][1] or '')):
        for target in targets:
            entry=values.get(target)
            source=base['sources'].get(entry['source_id']) if entry else None
            if source:
                require(source['role']=='CHECK' and source['target']==target and source['environment']==revision['environment']
                        and E.scene_key(base,source['project_id'],source['scene_id'])==(pid,scene),
                        'TRANSFER_CHECK_SCOPE','Источник относится к другому стеку, роли или каналу.')
            key=identity(dict(revision=revision['id'],project=pid,scene=scene,target=target))
            yield key,dict(id=key,check_revision=revision['id'],project_id=pid,
                biological_unit_id=base['projects'][pid]['biological_unit_id'],scene_id=scene,target=target,source=source,reference=entry,
                reason=None if source else 'WAIT_GT' if scene else 'WAIT_CHECK_ROSTER')


def _base_weights(root,base,models,environment,explicit):
    if environment=='SYNTHETIC':
        data=dict(level=0.,fixture=True,model_kind='NOT_CPSAM')
        with TemporaryDirectory(prefix='compass-syn-weights-') as tmp:
            path=Path(tmp)/'BASE.json'
            atomic_json(path,data)
            return E.capture(root,path,immutable=True)
    candidates=[Path(explicit).expanduser()] if explicit else []
    candidates.append(Path(root)/'objects'/MODEL_SHA256)
    for ident in models:
        entry=base['runs'].get(base['models'][ident]['run_id'])
        if entry:
            path=Path(entry['path'])/'pool'/'objects'/MODEL_SHA256
            candidates.append(path)
    for path in candidates:
        if path.is_file():
            from .core import file_hash
            require(file_hash(path)==MODEL_SHA256,'TRANSFER_BASE_WEIGHTS','Файл BASE не совпал с закреплённым SHA.')
            return E.capture(root,path,expected_sha256=MODEL_SHA256,immutable=True)
    return None


def _model(root,base,ident):
    from .learning_application_models import resolve
    from .learning_method_provenance import catalog_trace
    result=resolve(root,ident)
    row=result['row']
    trace=catalog_trace(root,base,row)
    history=History.describe(root,base,ident)
    return dict(id=ident,target=row['target'],route=row['route'],weights=row['weights'],
        card=row['card'],profile=result['profile'],engine=row['model_engine'],parent=row['parent_model_id'],
        history=history,training=trace,biological_units=result['history']['biological_units'],
        kind=row['model_kind'],environment=row['data_environment'])


def _selection(value):
    allowed={'title','environment','targets','projects','collections','models','levels','inputs',
             'include_base','pending_child','pair_policy'}
    require(isinstance(value,dict) and set(value)<=allowed and value.get('environment') in ('SYNTHETIC','REAL'),
            'TRANSFER_SELECTION','Неверная область матрицы CHECK.')
    result=deepcopy(value)
    result['title']=C.text(result.get('title','Проверка переноса'))
    for k,options,default,empty in (
        ('targets',TARGETS,TARGETS,False),('projects',None,(),False),('collections',None,(),True),
        ('models',None,(),True),('levels',LEVELS,LEVELS,False),('inputs',INPUTS,('W',),False),
    ):
        rows=result.get(k,default)
        require(isinstance(rows,(list,tuple)) and (rows or empty) and all(isinstance(row,str) and row for row in rows)
                and len(set(rows))==len(rows)
                and (options is None or set(rows)<=set(options)), 'TRANSFER_SELECTION','Повтор или неизвестное условие матрицы.')
        result[k]=sorted(rows) if options is None else [x for x in options if x in rows]
    result.setdefault('include_base',True)
    result.setdefault('pending_child',[])
    result.setdefault('pair_policy','FULL_REQUIRED')
    require(type(result['include_base']) is bool and result['pair_policy'] in ('FULL_REQUIRED','AVAILABLE_ONLY')
            and (result['models'] or result['include_base'] or result['pending_child'])
            and len(result['models'])<=32 and len(result['collections'])<=16,
            'TRANSFER_SELECTION','Выберите модели и политику пар.')
    require(isinstance(result['pending_child'],(list,tuple)) and all(isinstance(x,str) for x in result['pending_child'])
            and len(set(result['pending_child']))==len(result['pending_child'])
            and set(result['pending_child'])<=set(result['models']),
            'TRANSFER_SELECTION','Ожидаемая дочерняя ветвь должна указывать выбранного родителя.')
    result['pending_child']=sorted(result['pending_child'])
    return result


def _exposure(base,model,slots,assembly,guard,looked):
    """The registered TRAIN region and a prior CHECK look are distinct facts."""
    target=model['target']
    history=model['history']
    calibration=[base['sources'][r['id']] for r in (assembly or {}).get('calibration_sources',[])
                 if r['target']==target]
    guard_scenes={E.scene_key(base,basis['source_project_id'],r['scene_id'])
                  for basis in (guard or {}).get('training_projects',{}).values()
                  for r in basis['training_sources'] if r['target']==target}
    guard_train=[r for r in base['sources'].values() if r['role']=='TRAIN' and r['target']==target
                 and E.scene_key(base,r['project_id'],r['scene_id']) in guard_scenes]
    exposure=set(looked)
    for ancestor in history.get('ancestry',[]):
        for generation in ancestor['check_generations']:
            exposure.update(base['sources'][i]['native_identity'] for i in generation['source_ids'] if i in base['sources'])
    result={}
    for revision,rows in slots.items():
        sample=[r['source'] for r in rows if r['source'] and r['target']==target]
        states={r['source_id']:r for r in History.independent(base,history,sample)}
        assembled={r['source_id']:r for r in History.independent(base,history,sample,training=calibration)} if calibration else states
        density={r['source_id']:r['TRAIN_overlap'] for r in History.independent(
            base,dict(TRAIN=[],history_state='KNOWN'),sample,training=guard_train)} if guard_train else {}
        for row in rows:
            if row['target']!=target or not row['source']:
                continue
            source=row['source']
            n=row['biological_unit_id']
            direct=(row['project_id'],row['scene_id']) in guard_scenes
            result[row['id']]=dict(independence=states[source['id']],assembled_independence=assembled[source['id']],
                p10_TRAIN_overlap=direct or bool(density.get(source['id'])),
                relation='TRAIN_ANIMAL' if n in model['biological_units'] else
                    'EXTERNAL_ANIMAL' if history['history_state']=='KNOWN' else 'TRAIN_HISTORY_UNKNOWN',
                check_look='HISTORICAL' if source['native_identity'] in exposure else 'NO_RECORDED_LOOK')
    return result


def _previous_looks(root,*,target=None):
    values=set()
    for path in sorted((folder(root)/'jobs').glob('*/plan.json')):
        seen=path.parent/'looks'
        if not seen.is_dir():
            continue
        p=read_plan(path.parent)
        for ref in sorted(seen.glob('*.json')):
            slot=p['slots'].get(ref.stem)
            require(slot and slot['source'] and read(ref)==dict(slot_id=ref.stem,source_id=slot['source']['id']),
                    'TRANSFER_LOOK','Запись просмотра CHECK не относится к этому запуску.')
            if target is None or slot['target']==target:
                values.add(slot['source']['native_identity'])
    return values


def create(root,selection,*,base_checkpoint=None,assembly_path=None,maximum_seconds=7200,expected_commit=None,
           boundary=lambda:None):
    root=Path(root).resolve()
    revision=State.read(root)
    State.writable(revision,root)
    base,state=scope(root)
    require(base.get('_composite_commit')==revision['id'] and (expected_commit is None or expected_commit==revision['id']),
            'TRANSFER_STALE','Изменилась редакция эксперимента.')
    req=_selection(selection)
    env=req['environment'];projects=set(req['projects']);targets=req['targets']
    require(projects<=set(base['projects']) and all(not base['projects'][p]['archived']
            and base['projects'][p]['environment']==env and p==E.canonical(base,p) for p in projects),
            'TRANSFER_PROJECT_SCOPE','Выберите действующих участников одной среды.')
    require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,
            'TRANSFER_BUDGET','Лимит от 1 минуты до 7 суток.')
    revisions=Collections.index(base)['revisions']
    wanted=req['collections']
    require(all(i in revisions and revisions[i]['role']=='CHECK' and revisions[i]['environment']==env for i in wanted),
            'TRANSFER_CHECK_SCOPE','Выберите закреплённые редакции CHECK этой среды.')
    chosen=[revisions[i] for i in wanted] or [dict(id=None,name='Ожидается состав CHECK',rows=[],environment=env)]
    slots={i:r for rev in chosen for i,r in _collection_rows(base,rev,projects,targets)}
    latest={s['id'] for s in E.latest_sources(base)}
    for row in slots.values():
        s=row['source']
        if s and s['id'] not in latest:
            row['reason']='SUPERSEDED_GT'
    records={}
    for row in slots.values():
        source=row['source']
        if not source or row['reason']:
            continue
        pid=row['project_id']
        if pid not in records:
            records[pid]=Collections._records(base['projects'][pid])
        row['reason']=_source_error(root,base,source,row['reference'],records[pid])
    require(set(req['models'])<=set(base['models']),'TRANSFER_MODEL_SCOPE','Модель отсутствует в каталоге.')
    models={}
    for m in req['models']:
        boundary()
        catalog=base['models'][m]
        require(catalog['target'] in targets and catalog['data_environment']==env,
                'TRANSFER_MODEL_SCOPE','Модель другого канала или среды.')
        try:
            models[m]=_model(root,base,m)
        except FAILURES as error:
            models[m]=dict(id=m,target=catalog['target'],environment=env,route=catalog['route'],
                engine=catalog['model_engine'],weights=catalog['weights'],card=catalog['card'],profile=None,
                parent=catalog['parent_model_id'],history=dict(TRAIN=[],history_state='ANCESTRY_UNKNOWN'),
                biological_units=[],kind=catalog['model_kind'],training=None,
                reason=getattr(error,'code','WAIT_MODEL_ARTIFACT'))
    by_route={m['route'] for m in models.values()}
    require(len(by_route)<=1,'TRANSFER_ROUTE','Сравнивайте одну геометрию выполнения в одном плане.')
    route=next(iter(by_route),'XY')
    require(route=='XY' or req['levels']==['3D'],'TRANSFER_ROUTE','Для ортогональной модели выберите объёмную оценку.')
    if req['include_base']:
        weights=_base_weights(root,base,req['models'],env,base_checkpoint)
        from .xy_protocol import PROFILE
        for t in targets:
            pid='BASE-'+t
            params=PROFILE if route=='XY' else next(
                (m['profile'] for m in models.values() if m['target']==t and m['profile']),None)
            models[pid]=dict(id=pid,target=t,environment=env,route=route,
                engine='ANALYTICAL' if env=='SYNTHETIC' else 'FULL_CPSAM',weights=weights,card=None,
                profile=params,parent=None,history=dict(TRAIN=[],history_state='KNOWN'),biological_units=[],
                kind='BASE',training=None,reason='WAIT_BASE_WEIGHTS' if not weights else 'WAIT_INFERENCE_PROFILE' if not params else None)
    for m in req['pending_child']:
        parent=models[m]
        key='pending-'+m
        models[key]=dict(parent,id=key,kind='EXPECTED_CHILD',parent=m,weights=None,card=None,training=None,
                         reason='WAIT_CHILD_TRAINING_RESULT')
    assembly=None
    if route=='XY' and '3D' in req['levels']:
        if assembly_path:
            supplied=read(assembly_path)
            assembly=A.validate_authority(supplied) if A.is_authority(supplied) else A.from_selected_set(
                root,assembly_path,projects,targets=targets)
            require(assembly['schema']!=A.COMMON_SCHEMA,'XZ_MODERN_CHECK','Для общей наблюдаемой опоры используйте новую редакцию CHECK запуска.')
            A.freshness(root,assembly)
            require(projects<=set(assembly['allowed_project_ids']) and set(targets)<=set(assembly['profiles']),
                    'TRANSFER_ASSEMBLY_SCOPE','Оператор сшивки должен охватывать выбранные каналы и проекты.')
        elif env=='SYNTHETIC':
            profiles={}
            for t in targets:
                s=next((r['source'] for r in slots.values() if r['source'] and r['target']==t),None)
                if s:
                    profiles.update(A.synthetic(base['experiment_id'],projects,[t],s['geometry']['spacing_zyx_um'])['profiles'])
            if profiles:
                assembly=dict(A.synthetic(base['experiment_id'],projects,[],[1.,1.,1.]),profiles=profiles)
    from . import experiment_p10 as P10
    guard=P10.active(root,base,state,env)
    groups={rev['id']:[r for r in slots.values() if r['check_revision']==rev['id']] for rev in chosen}
    common=dict(schema=PLAN,selection=req,experiment_id=base['experiment_id'],route=route,slots=slots,models=models,
        assembly=assembly,guard=guard,collections=[dict(id=r['id'],name=r.get('name') or r.get('title') or r['id']) for r in chosen],
        projects={p:{k:base['projects'][p][k] for k in ('biological_unit_id','title')} for p in sorted(projects)},
        CHECK_used_to_select=False,scientific_qualification=False)
    size=sum(sum(m['target']==s['target'] for m in models.values()) for s in slots.values())
    require(0<size*len(req['levels'])*len(req['inputs'])<=12000,'TRANSFER_BUDGET','Сузьте матрицу по каналам или версиям.')
    intent=identity(common)
    job=folder(root)/'jobs'/intent
    from .experiment_onboarding import lock
    with lock(root,'transfer-admission'):
        require(State.read(root)['id']==revision['id'],'TRANSFER_STALE','Каталог изменился. Обновите входы.')
        if (job/'plan.json').is_file():
            read_plan(job)
            return job
        looked=_previous_looks(root)
        claims={m:_exposure(base,x,groups,assembly,guard,looked) for m,x in models.items()}
        plan=sealed(dict(common,intent_id=intent,claims=claims))
        durable_json(job/'budget.json',dict(deadline=time.time()+maximum_seconds,intent='RUN'))
        durable_json(job/'plan.json',plan)
    return job


def read_plan(job):
    job=Path(job)
    p=verify_sealed(read(job/'plan.json'),PLAN)
    require(job.name==p['intent_id'] and p['intent_id']==identity({k:v for k,v in p.items()
            if k not in ('id','claims','intent_id')}) and p['CHECK_used_to_select'] is False
            and p['scientific_qualification'] is False,'TRANSFER_PLAN','Изменена опись матрицы CHECK.')
    require(p['selection']==_selection(p['selection']) and set(p['models'])==set(p['claims'])
            and all(k==v['id'] and v['project_id'] in p['projects'] for k,v in p['slots'].items()),
            'TRANSFER_PLAN','Нарушен состав плана или привязка основания CHECK.')
    return p


def jobs(root):
    return sorted((folder(root)/'jobs').glob('*/plan.json'),key=lambda p:p.stat().st_mtime_ns,reverse=True)


def _source_error(root,base,source,entry,records):
    from .learning_data import draft_signature, fresh
    from .learning_catalog_contracts import read_evidence
    problems=Collections._metadata_problems(base,source,records,current_sample=records.get(('sample','current')))
    if problems:
        return problems[0]
    try:
        sig=entry.get('annotation_draft_sha256')
        if sig and records:
            directory=base['projects'][entry['project_id']]['directory']
            require(sig==draft_signature(directory,source['provenance']['annotation_task_id']),
                    'TRANSFER_GT_REVISED','Пользователь изменил разметку стека.')
        require(entry['overlap_source_ids']==Collections.physical_evidence(base,source['id']),
                'TRANSFER_ACQUISITION_CHANGED','Изменилось свидетельство физического перекрытия.')
        fresh(source)
        E.checked(root,source['data'])
        read_evidence(root,source)
    except FAILURES as error:
        return getattr(error,'code','WAIT_GT_ARTIFACT')
    return None
