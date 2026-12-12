"""D04 metadata planning. No CHECK arrays, Analysis values or training engine."""
from copy import deepcopy
from pathlib import Path
from . import experiment_manager as E,learning_protocol as P
from .core import TARGETS,atomic_json,RouteError
from .remote_contracts import digest,read_json,require,RemoteError
from .analysis_contracts import sealed,verify_sealed

RUN='compass.experiment-learning-run/2'
CHECK='compass.experiment-check-plan/2'
SCOPES=('CONTRIBUTING_AND_APPLICATION_PROJECTS','CONTRIBUTING_PROJECTS','APPLICATION_PROJECTS','EXPLICIT_PROJECTS')


def modern(plan):return plan.get('schema')==RUN


def preview(value,source_ids,targets,*,initializations=None,route='XY',mode='FIXED_100',seed=42,
            application_projects=(),check_scope=SCOPES[0],check_projects=(),check_ids=None):
    require(source_ids and len(source_ids)==len(set(source_ids)) and set(source_ids)<=set(value['sources']),
            'LEARNING_SOURCES','Выберите конкретные текущие TRAIN.')
    require(targets and len(targets)==len(set(targets)) and set(targets)<=set(TARGETS)
            and route in ('XY','ORTHOGONAL') and mode in ('FIXED_100','ADAPTIVE'),'LEARNING_OPTIONS','Неверные каналы или режим.')
    targets=[t for t in TARGETS if t in targets];rows=[deepcopy(value['sources'][s]) for s in sorted(source_ids)]
    latest={s['id'] for s in E.latest_sources(value)}
    require(set(source_ids)<=latest,'LEARNING_STALE_SOURCE','Выберите текущие редакции W/GT.')
    require(all(s['role']=='TRAIN' and s['target'] in targets and s['reference_ready']
                and not value['projects'][s['project_id']]['archived'] for s in rows),
            'CHECK_TRAINING_FORBIDDEN','Текущий пул должен содержать готовые неархивные TRAIN выбранных каналов.')
    require(len({(s['native_identity'],s['target']) for s in rows})==len(rows),'LEARNING_SOURCE_REVISIONS','Повторная acquisition/канал.')
    require(len({s['environment'] for s in rows})==1,'LEARNING_ENVIRONMENT','REAL и SYN раздельны.')
    initials={};folds={};doses={};ancestry={};sources=[];history=set()
    for target in targets:
        selected=[s for s in rows if s['target']==target]
        require(selected,'LEARNING_CHANNEL_MISSING','Нет TRAIN выбранного канала.')
        ids=(initializations or {}).get(target,[None])
        require(ids and len(ids)==len(set(ids)) and len(ids)<=8,'LEARNING_INITIALS','Нужно 1–8 исходных вариантов канала.')
        ids=sorted(ids,key=lambda mid:(mid is not None,mid or ''));initials[target]=ids
        for mid in ids:
            if mid is None:continue
            require(mid in value['models'],'LEARNING_PARENT_MISSING','Исходная модель отсутствует в каталоге.')
            model=value['models'][mid]
            require(model['target']==target and model['route']==route and model['data_environment']==rows[0]['environment']
                    and model['status']=='FINAL_MODEL_READY','LEARNING_PARENT_INCOMPATIBLE','Несовместимый канал, маршрут или тип данных родителя.')
        known=P.common_ancestry(value,[m for m in ids if m]);ancestry[target]=known;history.update(known['biological_units'])
        folds[target]=P.folds(selected,known,base_seed=seed) if mode=='ADAPTIVE' or len(ids)>1 else []
        doses[target]=P.dose(selected,route,recipe=P.MULTIPROJECT_RECIPE)
        if route=='ORTHOGONAL':
            from .learning_data import require_volume_reference
            for row in selected:require_volume_reference(row)
        for row in selected:
            sources.append(dict(source_id=row['id'],project_id=row['project_id'],scene_id=row['scene_id'],target=target,
                biological_unit_id=row['biological_unit_id'],current=True,seen_by_parent=row['native_identity'] in known['source_identities'],
                history_known=known['history_known'],share=doses[target]['source_shares'][row['id']],valid_empty=not row['positive_reference']))
    require(check_scope in SCOPES,'LEARNING_CHECK_SCOPE','Неизвестная область CHECK.')
    require(set(application_projects)<=set(value['projects']) and set(check_projects)<=set(value['projects']),
            'LEARNING_PROJECT_SCOPE','Выбран чужой проект.')
    contributing={s['project_id'] for s in rows}|{pid for pid,p in value['projects'].items() if p['biological_unit_id'] in history}
    projects=(contributing|set(application_projects) if check_scope==SCOPES[0] else contributing if check_scope==SCOPES[1]
              else set(application_projects) if check_scope==SCOPES[2] else set(check_projects))
    if check_ids is not None:
        require(len(check_ids)==len(set(check_ids)) and set(check_ids)<=latest,'LEARNING_CHECK_BINDING','Выберите текущие CHECK.')
        checks=[value['sources'][s] for s in check_ids]
        require(all(s['role']=='CHECK' and s['target'] in targets and s['environment']==rows[0]['environment'] for s in checks),
                'CHECK_TRAINING_FORBIDDEN','CHECK scope содержит TRAIN, чужой канал или тип данных.')
        projects|={s['project_id'] for s in checks}
    require(all(value['projects'][p]['environment']==rows[0]['environment'] for p in projects|set(application_projects)),
            'LEARNING_ENVIRONMENT','В выбранном scope смешаны REAL/SYN.')
    return dict(targets=targets,initializations=initials,folds=folds,dose=doses,ancestry=ancestry,sources=sources,
        check_scope=check_scope,check_project_ids=sorted(projects),application_project_ids=sorted(application_projects),
        check_ids=sorted(check_ids) if check_ids is not None else None,contributing_project_ids=sorted(contributing),
        training_signature=digest(dict(sources=rows,initializations=initials,route=route,mode=mode,seed=seed,recipe=P.MULTIPROJECT_RECIPE)))


def declared_stacks(value,pid,role='CHECK'):
    """Historical CHECK API; new callers must select a role explicitly."""
    from .learning_roster import declared_stacks as resolve
    return resolve(value,pid,role)


def check_plan(value,run_id,selection,reference_root,*,declared_scopes=None):
    targets=selection['targets'];projects=selection['check_project_ids'];explicit=selection.get('check_ids')
    sources=[deepcopy(s) for s in E.latest_sources(value) if s['role']=='CHECK' and s['target'] in targets
             and s['project_id'] in projects and (explicit is None or s['id'] in explicit)]
    sources.sort(key=lambda s:s['id']);roster=[];unknown=[]
    for pid in projects:
        selected=[s for s in sources if s['project_id']==pid]
        scenes=sorted({s['scene_id'] for s in selected})
        if explicit is None:scenes=sorted(set(scenes)|set(declared_stacks(value,pid) if declared_scopes is None else declared_scopes.get(pid,[])))
        if not scenes:
            unknown.append(dict(project_id=pid,biological_unit_id=value['projects'][pid]['biological_unit_id'],state='WAIT_CHECK_ROSTER',
                reason='Нет объявленного состава CHECK: выберите/разметьте проверочные стеки.'))
        for scene in scenes:
            for target in targets:
                found=[s for s in selected if s['scene_id']==scene and s['target']==target]
                require(len(found)<=1,'LEARNING_CHECK_BINDING','Повторная CHECK acquisition/канал.')
                roster.append(dict(project_id=pid,biological_unit_id=value['projects'][pid]['biological_unit_id'],scene_id=scene,
                    target=target,source_id=found[0]['id'] if found else None))
    train_native={s['native_identity'] for s in value['sources'].values() if s['role']=='TRAIN'}
    require(not train_native&{s['native_identity'] for s in sources},'CHECK_TRAINING_FORBIDDEN','CHECK acquisition уже относится к TRAIN.')
    return sealed(dict(schema=CHECK,experiment_id=value['experiment_id'],run_id=run_id,sources=sources,roster=roster,
        unknown_rosters=unknown,targets=targets,scope=selection['check_scope'],expected_projects=projects,
        reference_root=str(Path(reference_root).resolve()),arm_policy='BASE_CHILD_PLUS_SELECTED_NONBASE_PARENT',
        generation_id=__import__('uuid').uuid4().hex,CHECK_selection=False))


def read_check(root):
    row=read_json(Path(root)/'check-plan.json')
    return verify_sealed(row,CHECK) if row.get('schema')==CHECK else row


def bind_runtime(root,plan,target,runtime,execution_profile=None):
    if not modern(plan):return
    require(runtime and (runtime.get('fixture') if plan['model_engine']=='ANALYTICAL' else
            runtime.get('dtype')=='float32' and runtime.get('AMP') is False),
            'LEARNING_RUNTIME_CHANGED','Нужна закреплённая среда без смены точности.')
    value=sealed(dict(schema='compass.learning-execution-binding/1',run_id=plan['run_id'],plan_sha256=digest(plan),
        target=target,runtime=runtime,execution_profile=execution_profile,source_hash=plan['source_hash']))
    path=Path(root)/'execution-bindings'/(target+'.json')
    if path.exists():require(read_json(path)==value,'LEARNING_RUNTIME_CHANGED','Resume требует исходный runtime/profile. Новый сервер/состав — новый запуск от весов.')
    else:atomic_json(path,value)
    return value


def freeze_history(experiment,pool,value,model_id):
    """Keep exact historical cards/TRAIN evidence; never add them to the dose."""
    from .learning_catalog_contracts import read_evidence,capture_closure
    refs=[];gaps=[]
    for model in E.lineage(value,model_id):
        try:
            card_file=E.checked(experiment,model['card']);card=read_json(card_file)
            refs.append(E.capture(pool,card_file,expected_sha256=model['card']['sha256']))
            if model.get('catalog_evidence'):
                proof=read_evidence(experiment,model);capture_closure(experiment,pool,model)
                refs.extend([model['catalog_evidence'],*proof['files']])
            for sid in card.get('source_TRAIN',[]):
                if sid not in value['sources']:
                    if not model.get('catalog_evidence'):gaps.append('HISTORICAL_TRAIN_BINDING_UNKNOWN:'+str(sid))
                    continue
                row=value['sources'][sid]
                require(row['role']=='TRAIN','CHECK_TRAINING_FORBIDDEN','В истории градиентного обучения найден CHECK.')
                proof=read_evidence(experiment,row);capture_closure(experiment,pool,row)
                refs.append(E.capture(pool,E.checked(experiment,row['data']),expected_sha256=row['data']['sha256']))
                if proof:refs.extend([row['catalog_evidence'],*proof['files']])
        except (OSError,ValueError,KeyError) as error:gaps.append('HISTORICAL_EVIDENCE_UNAVAILABLE:'+str(error))
        except (RouteError,RemoteError) as error:
            if getattr(error,'code',None)=='CHECK_TRAINING_FORBIDDEN':raise
            gaps.append(getattr(error,'code','HISTORICAL_EVIDENCE_UNAVAILABLE')+':'+str(error))
    return list({r['file']:r for r in refs}.values()),sorted(set(gaps))


def check_executor(plan,selection):
    from .remote_contracts import sha256
    v=selection.get('executor')
    if v is None:return plan['source_hash']
    if v.get('schema')=='compass.learning-check-executor/2':
        from .learning_evaluation import validate
        validate(plan,selection)
        require(modern(plan) and v['training_plan_sha256']==digest(plan),
                'LEARNING_EVALUATION_BINDING','Нужна отдельная закреплённая CHECK-редакция.')
        sha256(v['source_hash']);return v['source_hash']
    from .learning_assembly import COMMON_SCHEMA
    require(modern(plan) and plan['route']=='XY' and selection['assembly']['schema']==COMMON_SCHEMA
            and v['schema']=='compass.common-z-check-executor/1'
            and v['training_plan_sha256']==digest(plan) and selection['run_id']==plan['run_id']
            and selection['experiment_id']==plan['experiment_id'],
            'XZ_CHECK_EXECUTOR','Нужна отдельная совместимая редакция CHECK, не изменение TRAIN.')
    sha256(v['source_hash']);return v['source_hash']


def check_authority(root,plan=None):
    if plan is None:
        from .learning_run import plan as read_plan
        plan=read_plan(root)
    return read_check(root).get('assembly',plan.get('check_assembly'))
