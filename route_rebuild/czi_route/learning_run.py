"""Frozen experiment runs, owned local services and automatic model registration."""
import argparse
import copy
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from .core import TARGETS, MODEL_SHA256, atomic_json, atomic_bytes, file_hash
from .remote_contracts import digest, read_json, require
from .server.control import Boundary
from .adaptive_storage import StoragePressure
from . import experiment_manager as E
from .learning_protocol import RECIPE, dose, folds, common_ancestry


def create(experiment, directory, source_ids, targets, *, initializations=None, base=None, route='XY', mode='FIXED_100',
           model_engine='FULL_CPSAM', seed=42, maximum_seconds=86400, auto_check=True, check_ids=None,execution_location='LOCAL',
           workflow_version=1,check_scope='CONTRIBUTING_AND_APPLICATION_PROJECTS',check_projects=(),application_projects=(),assembly=None,expected_commit=None,collection_revisions=None,route_intent=None):
    from .server.qualification import code_identity
    from . import learning_workflow as W,experiment_state as S
    v=E.read(experiment);targets=list(targets);require(workflow_version in (1,2),'LEARNING_VERSION','Неизвестная редакция маршрута.')
    prepared=None;recipe=RECIPE
    if route_intent is not None:
        from .learning_route import PREVIEW,MULTI
        from .analysis_contracts import verify_sealed
        route_intent=verify_sealed(route_intent,PREVIEW)
        require(workflow_version==2 and route_intent['ready'] and route_intent['recipe_id']==MULTI
                and route_intent['experiment_id']==v['experiment_id'] and expected_commit==route_intent['member_commit']
                and auto_check is False,'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    if collection_revisions:
        from .learning_catalog_history import training_selection
        require(workflow_version == 2 and 'TRAIN' in collection_revisions and set(collection_revisions) <= {'TRAIN', 'CHECK'},
                'LEARNING_COLLECTION_SCOPE', 'Используйте текущий маршрут и замороженный TRAIN.')
        scope = training_selection(experiment, v, collection_revisions['TRAIN'], check_id=collection_revisions.get('CHECK'),
                                   targets=targets, initializations=initializations)
        require(sorted(source_ids) == scope['TRAIN'], 'LEARNING_COLLECTION_STALE',
                'Выбранный TRAIN отличается от закреплённой редакции.')
        require(not auto_check or scope['CHECK'] and len(scope['CHECK']) == len(scope['check_rows']),
                'WAIT_CHECK_INDEPENDENCE', 'Разрешите пропуски и пересечения CHECK либо отключите автоматический CHECK.',
                rows=scope['check_rows'])
        check_ids = scope['CHECK']
        check_scope = W.SCOPES[3]
        check_projects = sorted({v['sources'][sid]['project_id'] for sid in check_ids})
    if workflow_version==2:
        require(S.managed(experiment),'OPERATION_AUTHORITY_MIGRATION_REQUIRED','Сначала согласуйте реестр эксперимента и право записи.')
        require(expected_commit is None or expected_commit==v['_composite_commit'],'LEARNING_PREVIEW_STALE','Реестр изменился после просмотра. Повторно откройте мастер.')
        S.writable(S.read(experiment),experiment)
        prepared=W.preview(v,source_ids,targets,initializations=initializations,route=route,mode=mode,seed=seed,
            application_projects=application_projects,check_scope=check_scope,check_projects=check_projects,check_ids=check_ids)
        if route_intent is not None:
            prepared['check_scope']=route_intent['evaluation']['scope']
            prepared['check_project_ids']=route_intent['evaluation']['project_ids']
        initializations=prepared['initializations'];recipe=__import__('czi_route.learning_protocol',fromlist=['MULTIPROJECT_RECIPE']).MULTIPROJECT_RECIPE
        require(not auto_check or prepared['check_project_ids'],'LEARNING_CHECK_SCOPE','Выберите проекты CHECK либо отключите автоматическую проверку.')
    targets=[t for t in TARGETS if t in targets]
    require(targets and route in ('XY','ORTHOGONAL') and mode in ('FIXED_100','ADAPTIVE')
            and model_engine in ('FULL_CPSAM','ANALYTICAL') and type(seed) is int and 0<=seed<2**31
            and type(maximum_seconds) is int and 60<=maximum_seconds<=604800 and execution_location in ('LOCAL','REMOTE'),'LEARNING_OPTIONS','Неверные настройки обучения.')
    require(source_ids and len(source_ids)==len(set(source_ids)) and set(source_ids)<=set(v['sources']),
            'LEARNING_SOURCES','Выберите явный набор TRAIN.')
    sources=[copy.deepcopy(v['sources'][s]) for s in sorted(source_ids)]
    require(set(source_ids)<={s['id'] for s in E.latest_sources(v)},'LEARNING_STALE_SOURCE','Выберите последнюю редакцию TRAIN.')
    require(len({(s['native_identity'],s['target']) for s in sources})==len(sources),'LEARNING_SOURCE_REVISIONS','Выберите одну редакцию каждого TRAIN/канала.')
    require(all(s['role']=='TRAIN' and not v['projects'][s['project_id']]['archived'] and s['target'] in targets for s in sources),
            'CHECK_TRAINING_FORBIDDEN','TRAIN-набор содержит CHECK, архивный проект или чужой канал.')
    require(len({s['environment'] for s in sources})==1,'LEARNING_ENVIRONMENT','Нельзя смешивать реальные и синтетические n.')
    environment=sources[0]['environment']
    require(model_engine=='FULL_CPSAM' or environment=='SYNTHETIC','LEARNING_REAL_MODEL','REAL-данные требуют полного CPSAM.')
    from .learning_data import fresh
    from .learning_catalog_contracts import read_evidence,capture_closure
    for s in sources:fresh(s);E.checked(experiment,s['data']);read_evidence(experiment,s)
    if route=='ORTHOGONAL':
        from .learning_data import require_volume_reference
        for s in sources:require_volume_reference(s)
    by_target={t:[s for s in sources if s['target']==t] for t in targets}
    require(all(by_target.values()),'LEARNING_CHANNEL_MISSING','Нет выбранных TRAIN одного из каналов.')
    if model_engine=='FULL_CPSAM':
        from .learning_resources import estimate,preflight
        require(base and Path(base).is_file(),'LEARNING_BASE','Выберите закреплённые исходные cpsam_v2.')
        destination=Path(directory).expanduser().resolve();destination.mkdir(parents=True,exist_ok=True)
        resource=estimate(Path(base).stat().st_size,len(targets),adaptive=mode=='ADAPTIVE',
                          source_bytes=sum(s['data']['bytes'] for s in sources),candidates=max(len((initializations or {}).get(t,[None])) for t in targets))
        if execution_location=='REMOTE':
            unique={MODEL_SHA256:Path(base).stat().st_size}
            for ids in (initializations or {}).values():
                for mid in ids:
                    if mid:unique[v['models'][mid]['weights']['sha256']]=v['models'][mid]['weights']['bytes']
            resource=dict(resource,required_bytes=sum(unique.values())+len(targets)*Path(base).stat().st_size+sum(s['data']['bytes'] for s in sources)+2*1024**3,
                          scope='CLIENT_INPUTS_FINAL_MODELS_AND_RX_ONLY',server_full_state_budget=resource['required_bytes'])
        preflight(destination,resource)
    run_id=route_intent['operation_id'] if route_intent is not None else str(uuid.uuid4())
    if route_intent is not None:
        from .learning_route import operation_id
        operation_id(run_id)
    root=Path(directory).expanduser().resolve()/run_id;root.mkdir(parents=True,exist_ok=False)
    atomic_json(root/'status.json',dict(state='PREPARING',models=0,total=len(targets)))
    try:
        pool=root/'pool';pool.mkdir()
        for s in sources:
            capture_closure(experiment,pool,s)
            s['data']=E.capture(pool,E.checked(experiment,s['data']),expected_sha256=s['data']['sha256'])
        if model_engine=='ANALYTICAL':
            initial=root/'analytical-base.json';atomic_json(initial,dict(level=0.,fixture=True,model_kind='NOT_CPSAM'))
        else:
            require(base and Path(base).is_file() and file_hash(Path(base))==MODEL_SHA256,'LEARNING_BASE','Нужны закреплённые исходные cpsam v2.')
            initial=Path(base)
        base_row=E.capture(pool,initial)
        choices={};fold_map={};doses={};closure={t:[] for t in targets}
        if workflow_version==2:
            for s in sources:
                proof=read_evidence(pool,s)
                if proof:closure[s['target']].extend([s['catalog_evidence'],*proof['files']])
                elif route_intent is not None and s['environment']=='REAL':
                    # Older ingestion kept hash-bound external W paths. Freeze
                    # those bytes now; the worker never follows mutable origins.
                    files=(s.get('origin') or {}).get('files',{})
                    for name in ('W','context_W','preparation_manifest'):
                        ref=files.get(name)
                        require(ref,'LEARNING_NORMALIZATION_EVIDENCE','Нет сохранённого доказательства W и области её нормирования.')
                        closure[s['target']].append(E.capture(pool,Path(ref['path']),expected_sha256=ref['sha256']))
        for t in targets:
            supplied=(initializations or {}).get(t,[None])
            require(supplied and len(supplied)==len(set(supplied)) and len(supplied)<=8,'LEARNING_INITIALS','Нужно от 1 до 8 разных исходных вариантов канала.')
            choices[t]=[]
            for mid in supplied:
                if mid is None:
                    row=dict(model_id=None,weights=base_row,ancestry=dict(source_identities=[],biological_units=[],history_known=True),trained_biological_units=[])
                else:
                    m=v['models'][mid]
                    require(m['target']==t and m['route']==route and m['model_engine']==model_engine and m['data_environment']==environment
                            and m['status']=='FINAL_MODEL_READY','LEARNING_PARENT_INCOMPATIBLE','Несовместимый канал, маршрут или тип исходной модели.')
                    if model_engine=='ANALYTICAL':require(m['model_kind']=='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM',
                            'LEARNING_PARENT_INCOMPATIBLE','Прежняя SYN fixture имеет другую архитектуру. REAL CPSAM импортируется отдельно.')
                    E.checked(experiment,m['card']);read_evidence(experiment,m);capture_closure(experiment,pool,m)
                    E.capture(pool,E.checked(experiment,m['card']),expected_sha256=m['card']['sha256'])
                    row=dict(model_id=mid,weights=E.capture(pool,E.checked(experiment,m['weights']),expected_sha256=m['weights']['sha256']),
                             ancestry=E.exposures(v,mid),trained_biological_units=m['trained_biological_units'])
                    if workflow_version==2:
                        historical,gaps=W.freeze_history(experiment,pool,v,mid);closure[t].extend(historical)
                        closure[t].append(m['card']);row['evidence_gaps']=gaps
                        row['ancestry']['history_known']=row['ancestry']['history_known'] and not gaps
                        if route_intent is not None:
                            exact=route_intent['initializations'][t]['ancestry']
                            row['ancestry']['history_known']=row['ancestry']['history_known'] and exact['history_known']
                choices[t].append(row)
            needs=mode=='ADAPTIVE' or len(choices[t])>1
            ancestry=dict(source_identities=sorted({s for c in choices[t] for s in c['ancestry']['source_identities']}),
                biological_units=sorted({n for c in choices[t] for n in c['ancestry']['biological_units']}),history_known=all(c['ancestry']['history_known'] for c in choices[t]))
            fold_map[t]=folds(by_target[t],ancestry,base_seed=seed) if needs else []
            doses[t]=dose(by_target[t],route,recipe=recipe)
        plan=dict(schema=W.RUN if workflow_version==2 else 'compass.experiment-learning-run/1',experiment_id=v['experiment_id'],experiment_revision=v['revision'],run_id=root.name,
                  source_hash=code_identity(),recipe=recipe,recipe_sha256=digest(recipe),targets=targets,route=route,mode=mode,seed=seed,
                  model_engine=model_engine,data_environment=environment,sources=sources,initializations=choices,base_weights=base_row,folds=fold_map,dose=doses,
                  maximum_seconds=maximum_seconds,auto_check=bool(auto_check))
        plan['execution_location']=execution_location
        if route_intent is not None:plan['route_execution_contract']='compass.training-route-execution/1'
        if collection_revisions:
            plan['collection_revisions'] = copy.deepcopy(collection_revisions)
        if v.get('_composite_commit'):plan['experiment_commit']=v['_composite_commit']
        if workflow_version==2:
            from .operation_context import OperationContext
            primary=sorted({s['project_id'] for s in sources})[0];state=S.read(experiment)
            require(state['id']==v['_composite_commit'],'LEARNING_PREVIEW_STALE','Реестр изменился до заморозки. Повторите выбор.')
            signature=digest(dict(sources=sources,initializations=choices,route=route,mode=mode,seed=seed,recipe=recipe))
            context=OperationContext.create(project_id=primary,experiment_id=v['experiment_id'],operation='FINETUNE_EXPERIMENT',run_id=root.name,
                input_commit=signature,recipe=recipe,source_hash=plan['source_hash'],
                authority=dict(id=state['authority_id'],epoch=state['authority_epoch'],root=str(Path(experiment).resolve()),host=state['owner_host']),
                project_revision=v['projects'][primary]['source_revision'],parameters=dict(targets=targets,route=route,mode=mode))
            plan.update(training_signature=signature,operation_context=context.to_dict(),envelope_closure={t:sorted({r['file']:r for r in refs}.values(),key=lambda r:r['file']) for t,refs in closure.items()},
                scopes={k:prepared[k] for k in ('check_scope','check_project_ids','application_project_ids','contributing_project_ids')},
                runtime_policy=dict(schema='compass.learning-runtime-policy/1',precision='FLOAT32_AMP_FALSE',
                    binding='execution-bindings/<target>.json',freeze='BEFORE_FIRST_UPDATE',resume='EXACT_RUNTIME_PROFILE_AND_FULL_STATE'),
                metric_policy=recipe['metric_policy'])
            if assembly:
                require(route=='XY','XZ_XY_PROFILE','Ортогональный маршрут не принимает XY сборку.')
                from .learning_assembly import freshness
                freshness(experiment,assembly)
                require(assembly['experiment_id']==v['experiment_id'] and set(prepared['check_project_ids'])<=set(assembly['allowed_project_ids']) and set(targets)<=set(assembly['profiles']),
                        'LEARNING_ASSEMBLY_SCOPE','Сборка не покрывает выбранные проекты CHECK.')
                plan['check_assembly']=copy.deepcopy(assembly)
            elif environment=='SYNTHETIC' and route=='XY':
                from .learning_assembly import synthetic
                plan['check_assembly']=synthetic(v['experiment_id'],prepared['check_project_ids'] or sorted({s['project_id'] for s in sources}),targets,sources[0]['geometry']['spacing_zyx_um'])
            else:plan['check_assembly']=None
        atomic_json(root/'plan.json',plan);atomic_json(root/'control.json',dict(intent='PAUSE' if route_intent is not None else 'RUN',sequence=1))
        if workflow_version==2:atomic_json(root/'plan-commit.json',dict(schema='compass.learning-plan-commit/1',sha256=file_hash(root/'plan.json'),training_signature=plan['training_signature']))
        atomic_json(root/'experiment-snapshot.json',v)
        if model_engine=='FULL_CPSAM':atomic_json(root/'resource-estimate.json',resource)
        selected_projects={s['project_id'] for s in sources}
        historical_n={n for variants in choices.values() for initial in variants for n in initial['ancestry']['biological_units']}
        selected_projects|={pid for pid,member in v['projects'].items() if member['biological_unit_id'] in historical_n}
        check_rows=[copy.deepcopy(s) for s in E.latest_sources(v) if s['role']=='CHECK' and s['target'] in targets
                    and (s['id'] in check_ids if check_ids is not None else s['project_id'] in selected_projects)]
        if route_intent is not None:
            from .learning_route_freeze import engine_check_plan
            check_selection=engine_check_plan(v,root.name,route_intent,experiment)
        elif workflow_version==2:
            check_selection=W.check_plan(v,root.name,prepared,experiment)
        else:
            check_selection=dict(schema='compass.experiment-check-plan/1',experiment_id=v['experiment_id'],run_id=root.name,
                    generation_id=str(uuid.uuid4()),sources=check_rows,expected_projects=sorted(selected_projects),reference_root=str(Path(experiment).resolve()))
        atomic_json(root/'check-plan.json',check_selection)
        atomic_json(root/'origin.json',dict(experiment=str(Path(experiment).resolve())))
        atomic_json(root/'status.json',dict(state='FROZEN' if route_intent is not None else 'PENDING',models=0,total=len(targets),phase='PREFLIGHT'))
        binding=None
        if route_intent is not None:
            # Initialize the report before the HEAD publication; a failure
            # cannot leave an admitted intent with no engine plan.
            from .learning_check import collect
            from .learning_route_freeze import staged_binding
            collect(root)
            binding=staged_binding(experiment,root,plan,route_intent)
        def register(x):
            x['runs'][root.name]=dict(run_id=root.name,path=str(root),plan_sha256=digest(plan),targets=targets,route=route,mode=mode)
            if binding:
                from .learning_route_freeze import publish_binding,verify_commit_metadata
                verify_commit_metadata(experiment,x,route_intent)
                publish_binding(x,binding)
        E.update(experiment,register,expected_revision=v['revision'] if workflow_version==2 else None)
        if workflow_version==2 and route_intent is None:
            from .learning_check import collect
            collect(root)
        return root
    except BaseException as error:
        # Do not mark an already published frozen intent as FAILED if the
        # acknowledgement or final registry read was interrupted.
        if route_intent is not None:
            from .learning_route import index
            try:published=index(E.read(experiment))['entries'].get(run_id)
            except Exception:raise error
            if published and published['preview_id']==route_intent['id']:
                if isinstance(error,Exception):return root
                raise
        atomic_json(root/'status.json',dict(state='FAILED',phase='PREPARING',error=str(error)));raise


def plan(root):
    p=read_json(Path(root)/'plan.json')
    from .learning_protocol import recipe_for
    from .learning_workflow import RUN
    require(p.get('schema') in ('compass.experiment-learning-run/1',RUN) and recipe_for(p['recipe'])==p['recipe'] and p['recipe_sha256']==digest(p['recipe']),
            'LEARNING_PLAN_CHANGED','Изменён рецепт или план накопительного обучения.')
    from .learning_protocol import MULTIPROJECT_RECIPE
    require(p['recipe']==(MULTIPROJECT_RECIPE if p['schema']==RUN else RECIPE),'LEARNING_PLAN_CHANGED','Версия рецепта не соответствует версии маршрута.')
    if p['schema']==RUN:
        from .operation_context import OperationContext
        context=OperationContext.read(p['operation_context'],changing=True)
        require(read_json(Path(root)/'plan-commit.json')==dict(schema='compass.learning-plan-commit/1',sha256=file_hash(Path(root)/'plan.json'),training_signature=p['training_signature'])
                and context['input_commit']==p['training_signature'] and context['run_id']==p['run_id'] and context['source_hash']==p['source_hash'],
                'LEARNING_PLAN_CHANGED','Изменён frozen plan или его OperationContext. Создайте новый запуск.')
    return p


def budget(root):
    root=Path(root);p=plan(root);path=root/'budget.json'
    if not path.exists():atomic_json(path,dict(started_at=time.time(),deadline=time.time()+p['maximum_seconds'],extensions=[]))
    return read_json(path)


def control(root, intent, *, extend_seconds=None):
    root=Path(root);require(intent in ('RUN','PAUSE','CANCEL'),'LEARNING_CONTROL','Неизвестное действие.')
    old=read_json(root/'control.json');state=read_json(root/'status.json')
    require(intent!='RUN' or state['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    require(state['state']!='CANCELLED' or intent=='CANCEL','LEARNING_CANCELLED','Отменённый запуск не возобновляется.')
    if extend_seconds is not None:
        require(intent=='RUN' and type(extend_seconds) is int and 60<=extend_seconds<=604800,'LEARNING_BUDGET','Неверное явное продление.')
        b=budget(root);b['extensions'].append(dict(previous_deadline=b['deadline'],at=time.time(),seconds=extend_seconds))
        b['deadline']=max(time.time(),b['deadline'])+extend_seconds;atomic_json(root/'budget.json',b)
    atomic_json(root/'control.json',dict(intent=intent,sequence=old['sequence']+1))


def alive(root):
    with (Path(root)/'owner.lock').open('a+b') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
    path=Path(root)/'active-operation.json'
    if path.exists():
        item=read_json(path);unit=item.get('unit','')
        if unit.startswith('compass-learning-'):
            env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
            from .learning_dispatch import service
            result=service(unit,item.get('system',False),env)
            return result is not False  # Unknown never authorizes a duplicate.
    return False


def execute(root, *, execution_profile=None, runtime=None, only_target=None, external_intent=None, external_progress=None, register=True, route_server=False):
    from .server.qualification import code_identity
    from .learning_data import prepare, prepare_analytical
    from .learning_backend import FullBackend,SyntheticBackend
    from .learning_engine import Engine
    root=Path(root).resolve();p=plan(root)
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    require(p['source_hash']==code_identity(),'LEARNING_SOURCE_CHANGED','Продолжение требует исходную immutable-сборку.')
    if p.get('route_execution_contract'):
        from .learning_route_execution import verify_admission,verify_server_proof
        from .learning_route_calibration import freeze_target
        if route_server:
            require(only_target and not register,'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
            verify_server_proof(root,p,only_target)
        else:
            a=verify_admission(root,p)
            require(a['location']=='LOCAL','LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
            if runtime is not None:require(runtime==a['runtime'],'WAIT_RESUME_COMPATIBILITY','Среда продолжения не совпала с исходным допуском. Нужен совместимый full state или новый warm start.')
            runtime=a['runtime']
        for t in ([only_target] if only_target else p['targets']):freeze_target(root,p,t)
    with (root/'owner.lock').open('a+b') as owner,ExitStack() as locks:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if p['model_engine']=='FULL_CPSAM' and execution_profile is None:
            for file in (Path('/home/ivan/.local/share/compass-czi63x/real-training-resource.lock'),Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock'):
                file.parent.mkdir(parents=True,exist_ok=True);lock=locks.enter_context(file.open('a+b'))
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    state=dict(state='WAIT_RESOURCE',reason='Ресурс занят другим обучением.',models=0,total=len(p['targets']));atomic_json(root/'status.json',state);return state
        b=budget(root);termination={'stop':False};prior=None
        if threading.current_thread() is threading.main_thread():
            prior=signal.getsignal(signal.SIGTERM);signal.signal(signal.SIGTERM,lambda *_:termination.update(stop=True))
        def intent():
            requested=external_intent() if external_intent else None
            if requested:return requested
            value=read_json(root/'control.json')['intent']
            return 'CANCELLED' if value=='CANCEL' else 'PAUSED' if value=='PAUSE' or termination['stop'] else 'PAUSED_LIMIT' if time.time()>=b['deadline'] else None
        def boundary():
            value=intent()
            if value:raise Boundary(value)
        last_progress={'at':0.}
        def progress(**kw):
            value=dict(at=time.time(),**kw)
            if kw.get('stage') not in ('INNER','FINAL') or time.monotonic()-last_progress['at']>=.25:
                atomic_json(root/'progress.json',value)
                if kw.get('target'):atomic_json(root/'progress'/ (kw['target']+'.json'),value)
                last_progress['at']=time.monotonic()
            if external_progress:external_progress(**kw)
        selected=[only_target] if only_target else p['targets']
        require(set(selected)<=set(p['targets']),'LEARNING_TARGET','Чужой канал.')
        try:
            boundary();atomic_json(root/'status.json',dict(state='RUNNING',phase='PREPARE_TRAIN',models=0,total=len(selected)))
            sources=[s for s in p['sources'] if s['target'] in selected]
            if p['model_engine']=='ANALYTICAL':
                prepare_analytical(root/'pool',sources,root/'dataset',p['route']);runtime=runtime or dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM')
            else:
                if runtime is None:
                    from .full_cellpose import runtime_check
                    runtime=runtime_check(2)
                prepare(root/'pool',sources,root/'dataset',p['route'],boundary=boundary,progress=progress)
            results={};models={}
            for target in selected:
                boundary()
                from .learning_workflow import bind_runtime
                bind_runtime(root,p,target,runtime,execution_profile)
                def factory(initial):
                    cls=FullBackend if p['model_engine']=='FULL_CPSAM' else SyntheticBackend
                    return cls(E.checked(root/'pool',initial['weights']),initial['weights']['sha256'],root/'pool',root/'dataset',target,p['route'],runtime,
                               execution_profile=execution_profile,boundary=boundary,progress=progress,recipe=p['recipe'])
                folder=root/'targets'/target
                if p['schema'].endswith('/2') and (folder/'model-commit.json').exists():
                    from .learning_models import accept as accepted_model
                    accepted_model(folder,p);result=read_json(folder/'training-report.json')
                else:
                    if p['schema'].endswith('/2') and not (folder/'state.json').exists() and (folder/'owned-artifacts.json').exists():
                        require(not read_json(folder/'owned-artifacts.json').get('files'),'LEARNING_RESUME_STATE_MISSING','Есть артефакты обучения без адресованного состояния. Resume с нулевой эпохи запрещён.')
                    engine=Engine(folder,p,target,factory,intent=intent,progress=progress);result=engine.run()
                results[target]=result
                if result['model']:
                    models[target]=dict(card_file='targets/'+target+'/model-card.json',card_sha256=file_hash(root/'targets'/target/'model-card.json'),
                                        weights_file='targets/'+target+'/last_model.pt',weights_sha256=result['model']['sha256'])
                atomic_json(root/'status.json',dict(state='RUNNING',phase='TRAIN',models=len(models),total=len(selected),target=target))
            collection=dict(schema='compass.experiment-model-collection/1',experiment_id=p['experiment_id'],run_id=p['run_id'],plan_sha256=digest(p),
                            targets=selected,models=models,outcomes={t:r['state'] for t,r in results.items()},route=p['route'],data_environment=p['data_environment'])
            atomic_json(root/'model-collection.json',collection)
            if register:
                origin=read_json(root/'origin.json')['experiment']
                from .learning_models import register as register_model
                ids={t:register_model(origin,root,t) for t in models};atomic_json(root/'registered-models.json',ids)
            check_result=None
            if not only_target and p['auto_check'] and models:
                boundary()
                from .learning_results import check
                check_result=check(root,boundary=boundary,progress=progress,runtime=runtime,execution_profile=execution_profile)
                if p['schema'].endswith('/2') and p['route']=='XY':
                    from .learning_check3d import execute as check3d
                    volume=check3d(root,__import__('czi_route.learning_workflow',fromlist=['check_authority']).check_authority(root,p),boundary=boundary,progress=progress)
                    if not volume['numeric_complete']:check_result=dict(check_result,numeric_complete=False)
            final='COMPLETE' if len(models)==len(selected) else 'PARTIAL'
            if check_result and (check_result['missing'] or not check_result.get('numeric_complete',True)):final='PARTIAL'
            state=dict(state=final,phase='REPORT',models=len(models),total=len(selected),outcomes=collection['outcomes'])
            atomic_json(root/'status.json',state)
            from .learning_results import report
            report(root);return state
        except Boundary as error:
            state=dict(state=error.state,phase='SAVED',reason='Состояние сохранено. Продолжение выполняется явно.');atomic_json(root/'status.json',state)
            from .learning_results import report
            report(root);return state
        except StoragePressure as error:
            state=dict(state='PAUSED_DISK',phase='SAVED',reason=str(error));atomic_json(root/'status.json',state)
            from .learning_results import report
            report(root);return state
        except BaseException as error:
            import traceback
            state=dict(state='FAILED',error=str(error),traceback=traceback.format_exc());atomic_json(root/'status.json',state)
            raise
        finally:
            if prior is not None:signal.signal(signal.SIGTERM,prior)


def launch(root, python):
    from .server.qualification import code_identity
    root=Path(root).resolve();p=plan(root);require(p['source_hash']==code_identity(),'LEARNING_SOURCE_CHANGED','Нужна исходная сборка.')
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    require(not p.get('route_execution_contract'),'LEARNING_ROUTE_WAIT_EXECUTION','Откройте монитор закреплённого маршрута обучения.')
    require(not alive(root),'LEARNING_ALREADY_RUNNING','Запуск уже выполняется.')
    b=budget(root);remaining=int(b['deadline']-time.time())
    require(remaining>0,'LEARNING_BUDGET_EXPIRED','Лимит исчерпан. Задайте явное продление.')
    unit='compass-learning-'+p['run_id']+'-s'+str(read_json(root/'control.json')['sequence'])
    source=Path(__file__).resolve().parents[1];entry=root/'entry.py'
    text='import sys\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(source))+')\nfrom czi_route.learning_run import execute\nexecute(Path('+repr(str(root))+'))\n'
    if entry.exists():require(entry.read_text()==text,'LEARNING_SOURCE_CHANGED','Изменился entry запуска.')
    else:atomic_bytes(entry,text.encode())
    system=os.getuid()==0
    command=['systemd-run']+([] if system else ['--user'])+['--unit='+unit,'--property=RuntimeMaxSec='+str(remaining+60),
            '--property=KillMode=control-group','--property=TimeoutStopSec=60','--property=MemoryMax=6G','--property=MemorySwapMax=2G',
            '--property=CPUQuota=200%','--property=Nice=10','--setenv=PYTHONNOUSERSITE=1','--setenv=OPENBLAS_NUM_THREADS=1',
            '--setenv=OMP_NUM_THREADS=2',str(python),'-B',str(entry)]
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    from .learning_dispatch import dispatch
    reply=dispatch(root,command,dict(operation='TRAIN',unit=unit,system=system,python=str(python)),env)
    atomic_json(root/'launch.json',dict(unit=unit,system=system,python=str(python),exit_code=reply.returncode,message=reply.stderr[-2000:]))
    require(reply.returncode==0,'LEARNING_LAUNCH','Ubuntu не запустила отдельный сервис.',reason=reply.stderr[-2000:])
    atomic_json(root/'active-operation.json',dict(operation='TRAIN',unit=unit,system=system,python=str(python)))
    return unit


def main():
    parser=argparse.ArgumentParser();parser.add_argument('root',type=Path);args=parser.parse_args();execute(args.root)

if __name__=='__main__':main()


def execute_cumulative(root, job, initial, dataset, **execution):
    """Execute a research branch without modifying production model registrations."""
    from .learning_cumulative_run import execute
    return execute(root, job, initial, dataset, **execution)
