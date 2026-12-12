"""Durable single-click TRAIN selection -> frozen set -> CHECK -> PROJECT."""
import fcntl,math,os,shutil,threading,time
from pathlib import Path
from .core import atomic_json,file_hash,TARGETS
from .remote_contracts import read_json,require,digest,new_id,relative
from . import xy_volume_selection as S,xy_volume_workflow as W,xy_volume_route as B,xy_volume_runtime as R,xy_volume_profiles as P

SIDECAR=Path('/home/ivan/Projects/czi-route-rebuild-20261028/environments/useg-017-py312-v1/bin/python')
STAGES=('BASE_TRAIN','COMPARE_TRAIN','FROZEN','CHECK_RAW','CHECK','PROJECT','REPORT')
CHILDREN=('check','check-raw','project')


# The experiment route is distinct from the historical two-TRAIN auto job.
# The dispatchers are used by GUI and application/CHECK consumers without
# weakening the old profile/1 validator.
def experiment_preflight(experiment,**options):
    from .learning_z_jobs import preview
    return preview(experiment,**options)


def experiment_freeze(experiment,plan):
    from .learning_z_jobs import freeze
    return freeze(experiment,plan)


def experiment_authority(experiment,path,project_ids,**options):
    from .learning_assembly import from_selected_set
    return from_selected_set(experiment,path,project_ids,**options)


def remote_identity(provider,nn_provider=None):
    if not provider:return None
    client,_,cpu=provider
    fields=('environment_kind','device','resources','runtime_lock_sha256','assembly_runtime','assembly_methods')
    return dict(server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,profile_id=cpu['id'],nn_profile_id=nn_provider[2]['id'] if nn_provider else None,CPU_conditions={k:cpu[k] for k in fields if k in cpu},NN_conditions={k:nn_provider[2][k] for k in fields if k in nn_provider[2]} if nn_provider else None)

def current_profiles(path,p,provider):
    out=S.profiles(path,authority_bundle=p['authority_bundle'],python=p['python'],current=not provider)
    if provider:
        from .xy_volume_check import profile_current
        runtime=provider[2].get('assembly_runtime')
        for (target,_),profile in out.items():
            profile_current(profile,p['authority_bundle'])
            if runtime:
                value=S.read_set(path);report=S.read_report(Path(path).parent/value['selected'][target]['selection_file'])
                for m in S.METHODS:require(report['methods'][m]['candidate_plan']['binding']['runtime']==(runtime if m=='U0' else {k:v for k,v in runtime.items() if k not in ('worker','sidecar')}),'XV_AUTO_STALE','Изменилась вычислительная среда сервера; требуется новый TRAIN подбор.')
    return out

def application_identity(xy_run,targets):
    from .xy_models import validate_collection
    xy_run=Path(xy_run);p=read_json(xy_run/'launch-plan.json');models=validate_collection(xy_run/'model-collection.json',project_id=p['project_id'],environment=p['environment_kind'])
    require(targets and targets==[t for t in TARGETS if t in targets] and set(targets)<=set(p['targets']) and all(t in models['models'] for t in targets),'XV_AUTO_MODELS','Выберите каналы с готовыми final XY-моделями.')
    return p,dict(launch_sha256=file_hash(xy_run/'launch-plan.json'),collection_sha256=file_hash(xy_run/'model-collection.json'),models={t:models['models'][t] for t in targets})

def preflight(xy_run,targets,*,source=None,authority_bundle=None,python=SIDECAR,provider=None,nn_provider=None,check_abc=False):
    p,models=application_identity(xy_run,targets);xy_run=Path(xy_run);shapes=[];train_ids=['SYNTH_XY_A','SYNTH_XY_B'];scenes=8
    if p['environment_kind']=='REAL':
        require(source and source['snapshot']['project_id']==p['project_id'],'XV_PROJECT_REQUIRED','Нужен текущий проект для всей матрицы сцен.')
        from .xy_data import validate
        from . import xy_volume_input as I,xy_volume_check as C
        from .real_training_data import snapshot_arrays
        ip=xy_run/'inputs/train/input.json';ip=ip if ip.exists() else Path(p['input_manifest']);data=validate(ip,'TRAIN',require_scope=True);authorities=C.audit_authorities(ip,authority_bundle);train_ids=sorted(s['scene_key'] for s in data['sources']);require(len(train_ids)==2,'XV_TRAIN_PAIR','Нужны те же два TRAIN.')
        for s in data['sources']:
            for target in targets:
                labels,support,reviewed,_=snapshot_arrays(ip.parent,s,target);proof=authorities.get(s['targets'][target]['task']['id'],{})
                require(proof.get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS' and (proof.get('complete_acquired_core') or bool(reviewed.all())),'GT_3D_ID_SCOPE_UNCONFIRMED','Нет подтверждённой полной 3D GT TRAIN.')
                require(bool((labels>0).any()),'BLOCKED_ASSEMBLY_PROFILE','TRAIN GT valid-empty: действующий рецепт требует положительную GT обоих TRAIN этого канала.')
                image,_,_=I.image_only(ip,s,target);shapes.append(list(image.shape))
        scenes=sum(r['kind']=='scene' for r in source['snapshot']['records']);require(scenes,'XV_EMPTY_PROJECT','В проекте нет сцен.')
    else:shapes=[[9,32,32] for _ in range(2*len(targets))]
    if provider:
        client,project,cpu=provider;require(client.expected_source==__import__('czi_route.server.qualification',fromlist=['code_identity']).code_identity() and project['id']==p['project_id'] and cpu['environment_kind']==p['environment_kind'],'XV_REMOTE_BINDING','Нужна та же сборка сервера, проект и среда.')
        require('XY_VOLUME_AUTO_V1' in client.snapshot.get('capabilities',[]) and {'SELECT_XY_3D_METHOD','ASSEMBLE_XY_3D'}<=set(cpu.get('operations',[])),'XV_AUTO_CAPABILITY','Сервер не проверен для автоматического выбора всех трёх методов.')
        require(set(cpu.get('assembly_methods',list(S.METHODS) if cpu.get('useg_python') else []))==set(S.METHODS),'XV_AUTO_CAPABILITY','До запуска нужны G0, G1 и отдельная проверенная среда uSegment3D.')
        if p['environment_kind']=='REAL':require(cpu.get('assembly_runtime') and cpu.get('runtime_lock_sha256'),'XV_AUTO_CAPABILITY','Нет проверяемого отпечатка CPU/uSegment3D среды сервера.')
        if p['environment_kind']=='REAL':require(nn_provider and nn_provider[0].expected_server==client.expected_server and nn_provider[0].expected_workspace==client.expected_workspace and nn_provider[1]['id']==project['id'] and 'PREDICT_XY_FOR_ASSEMBLY' in nn_provider[2].get('operations',[]),'XV_PREDICTION_NOT_QUALIFIED','Выберите отдельный проверенный neural XY-профиль того же сервера.')
    else:
        from .xy_volume_useg import verify_environment
        verify_environment(python)
        if p['environment_kind']=='REAL':require(Path(p.get('python') or Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python').is_file(),'XV_INFERENCE_ENVIRONMENT','Недоступна полная локальная CPU Cellpose среда.')
    voxels=sum(math.prod(shape) for shape in shapes);candidates=12*3*len(targets)
    project_voxels=scenes*len(targets)*max((s[0]+4)*math.prod(s[1:]) for s in shapes)
    estimated=int(voxels*32*36+candidates*1024**2+project_voxels*28)
    from .xy_protocol import ADAPTIVE
    abc=dict(state='NOT_REQUESTED',reason=None)
    if check_abc:
        if p['environment_kind']!='REAL' or p['mode']!=ADAPTIVE:
            abc=dict(state='UNAVAILABLE',reason='XY_ABC_REQUIRES_REAL_ADAPTIVE')
        else:
            ip=xy_run/'inputs/check/input.json'
            if not ip.is_file() and p.get('check_input'):ip=Path(p['check_input'])
            if ip.is_file():
                # Preflight reads the roster only. The frozen CHECK files are
                # verified by the execution stage after selecting on TRAIN.
                from .xy_data import match_scope,scope_from_project
                check=read_json(ip)
                require(check.get('schema')=='compass.xy-check-input/1' and check.get('role')=='CHECK'
                    and check.get('project_binding') and check['project_id']==p['project_id']
                    and len(check['sources'])==4 and set(targets)<=set(check['targets']),
                    'XY_ABC_SCOPE','Выбранные каналы CHECK относятся к другой выборке.')
                match_scope(check,scope_from_project(source['snapshot'],check['targets'],'CHECK'))
                registered={r['id']:r['value'] for r in source['snapshot']['records'] if r['kind']=='scene'}
                originals={r['id']:r['value'] for r in source['snapshot']['records'] if r['kind']=='file'}
                missing=[s['scene_key'] for s in check['sources']
                    if not Path(originals.get(registered.get(s['scene_key'],{}).get('file_id'),{}).get('path','')).is_file()]
                abc=dict(state='PARTIAL_RAW' if missing else 'PLANNED',missing_RAW=missing,
                    CHECK=sorted(s['scene_key'] for s in check['sources']),expected_RAW_units=4*len(targets))
                estimated+=4*len(targets)*max(math.prod(s) for s in shapes)*32
            else:abc=dict(state='UNAVAILABLE',reason='XY_ABC_FROZEN_CHECK_MISSING')
    free=shutil.disk_usage(xy_run).free;require(free>estimated+256*1024**2,'XV_DISK','Недостаточно локального диска для безопасной очереди, получения и записи.',estimated_bytes=estimated,free_bytes=free)
    return dict(schema='compass.xy-volume-auto-readiness/1',state='READY',project_id=p['project_id'],environment_kind=p['environment_kind'],targets=targets,TRAIN=train_ids,methods=list(S.METHODS),candidate_limit=candidates,scene_count=scenes,expected_project_units=scenes*len(targets),estimated_local_bytes=estimated,free_local_bytes=free,application=models,source_snapshot_sha256=digest(source['snapshot']) if source else None,check_abc=abc)

def create(root,xy_run,targets,*,source=None,authority_bundle=None,python=SIDECAR,provider=None,nn_provider=None,maximum_seconds=7200,check_abc=False):
    root=Path(root);require(60<=maximum_seconds<=604800,'XV_AUTO_BUDGET','Укажите конечный лимит1мин…7дней.');ready=preflight(xy_run,targets,source=source,authority_bundle=authority_bundle,python=python,provider=provider,nn_provider=nn_provider,check_abc=check_abc);root.mkdir(parents=True,exist_ok=False)
    remote=remote_identity(provider,nn_provider)
    descriptor=dict(directory=str(source['directory']),snapshot=source['snapshot']) if source else None
    p=dict(schema='compass.xy-volume-auto-run/1',id=new_id(),project_id=ready['project_id'],environment_kind=ready['environment_kind'],targets=targets,xy_run=str(Path(xy_run).resolve()),source=descriptor,authority_bundle=str(authority_bundle) if authority_bundle else None,authority_sha256=file_hash(authority_bundle) if authority_bundle else None,python=str(python),application=ready['application'],TRAIN=ready['TRAIN'],remote=remote,policy_sha256=S.POLICY_SHA,maximum_seconds=maximum_seconds,readiness=ready)
    atomic_json(root/'auto-plan.json',p);atomic_json(root/'auto-plan-commit.json',dict(sha256=file_hash(root/'auto-plan.json')));atomic_json(root/'control.json',dict(intent='RUN'));atomic_json(root/'receive-control.json',dict(intent='RUN'));atomic_json(root/'budget.json',dict(deadline_utc=time.time()+maximum_seconds));atomic_json(root/'state.json',dict(state='READY',stage='BASE_TRAIN'));return root

def plan(root):
    root=Path(root);p=read_json(root/'auto-plan.json');require(p.get('schema')=='compass.xy-volume-auto-run/1' and read_json(root/'auto-plan-commit.json')==dict(sha256=file_hash(root/'auto-plan.json')) and p['policy_sha256']==S.POLICY_SHA,'XV_AUTO_CHANGED','Изменён автоматический план.');return p

def control(root,intent,*,additional_seconds=None):
    root=Path(root);p=plan(root);require(intent in ('RUN','PAUSE','CANCEL'),'XV_AUTO_CONTROL','Неизвестное управление.');old=read_json(root/'control.json')['intent'];require(old!='CANCEL' or intent=='CANCEL','XV_CANCELLED','Отменённый цикл не возобновляется.')
    if additional_seconds is not None:
        require(intent=='RUN' and 60<=additional_seconds<=604800,'XV_AUTO_BUDGET','Новый бюджет задаётся явно при продолжении.');atomic_json(root/'budget.json',dict(deadline_utc=time.time()+additional_seconds))
    if intent=='RUN' and (root/'control-error.json').exists():
        history=root/'errors-history';history.mkdir(exist_ok=True);(root/'control-error.json').rename(history/('control-'+new_id()+'.json'))
    atomic_json(root/'control.json',dict(intent=intent))
    for name in CHILDREN:
        if (root/name/'control.json').exists():W.control(root/name,intent)

def remaining(root):return max(0,int(read_json(Path(root)/'budget.json')['deadline_utc']-time.time()))

def attach_selection(root,path):
    root=Path(root);p=W.plan(root);selected=S.read_set(path)
    if p.get('assembly_selection'):
        require(S.read_set(root/p['assembly_selection']['file'])==selected,'XV_AUTO_SET_CHANGED','Другой комплект сборки.');return
    require(not (root/'units').exists(),'XV_AUTO_SET_CHANGED','Выбор фиксируется до применения.')
    dest=root/'assembly-selection';dest.mkdir(exist_ok=True)
    for f in Path(path).parent.rglob('*'):
        if f.is_file():
            n=f.relative_to(Path(path).parent);target=dest/n;target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():require(file_hash(target)==file_hash(f),'XV_AUTO_SET_CHANGED','Изменено сохранённое происхождение.')
            else:shutil.copy2(f,target)
    p['assembly_selection']=dict(file='assembly-selection/selected-set.json',sha256=file_hash(dest/'selected-set.json'));atomic_json(root/'plan.json',p);atomic_json(root/'plan-commit.json',dict(sha256=file_hash(root/'plan.json')));W.publish(root)

def synthetic_project(xy_run,destination,profiles,targets,project_id,maximum_seconds):
    from .xy_backend import SyntheticBackend
    from .xy_models import validate_collection
    from . import xy_volume_input as I
    import numpy as np
    models=validate_collection(Path(xy_run)/'model-collection.json',project_id=project_id,environment='SYNTHETIC');entries=[];inputs=Path(destination).with_name(Path(destination).name+'-inputs');scenes=['SYNTH_XY_A','SYNTH_XY_B',*['SYNTH_XY_CHECK_'+str(i) for i in range(4)],'SYNTH_XY_PROJECT_0','SYNTH_XY_PROJECT_1']
    for scene in scenes:
        for target in targets:
            pr=next(v for (t,_),v in profiles.items() if t==target);image,truth,support=SyntheticBackend.phantom(scene,target);model=models['models'][target];weights=read_json(Path(xy_run)/model['checkpoint_file']);labels=truth.copy() if weights['gain'] and weights['update'] else np.zeros_like(truth)
            path=I.write(inputs/scene/target,labels,image,support,project=project_id,scene=scene,target=target,role='PROJECT',environment='SYNTHETIC',geometry=I.grid(list(labels.shape),list(range(9)),[2.,1.,1.]),provenance=dict(weights_sha256=model['checkpoint_sha256'],model_input_sha256=I.image_hash(image),inference_profile_sha256='c'*64,preparation_sha256='d'*64,model_runtime=I.declared_runtime(),mode=models['mode'],support_origin='ANALYTICAL_FULL_RECTANGLE'));entries.append(dict(scene_id=scene,target=target,mode=models['mode'],method=pr['method'],input=str(path),profile=pr))
    return W.create(destination,entries,project_id=project_id,environment='SYNTHETIC',scope='PROJECT',maximum_seconds=maximum_seconds)

def _prepare(root,name,fn):
    child=root/name
    if (child/'plan-commit.json').exists():
        try:W.plan(child);return child
        except Exception:
            # Only an unpublished preparation may be rebuilt. Submitted jobs and
            # committed units always keep their original identity for reconciliation.
            require(not any((child/n).exists() for n in ('units','remote-submit.json','remote-binding.json','pipeline-intents','prediction-work','resolutions')),'XV_AUTO_PREPARATION_HOLD','Изменён этап с заданиями или результатами: повторная отправка запрещена.')
    for path in (child,root/(name+'-inputs'),root/(name+'-predictions')):
        if path.exists():dest=root/'interrupted-preparation'/(path.name+'-'+new_id());dest.parent.mkdir(exist_ok=True);path.rename(dest)
    return fn(child)

def run(root,*,provider=None,nn_provider=None,progress=lambda **kw:None):
    root=Path(root);p=plan(root);state=read_json(root/'state.json');stage=state.get('stage','BASE_TRAIN');stopped=threading.Event();error=None
    if state['state']=='COMPLETE' and (root/'auto-report-commit.json').exists():return read_report(root/'auto-report.json')
    def save(status,**kw):atomic_json(root/'state.json',dict(state=status,stage=stage,remaining_seconds=remaining(root),**kw))
    def boundary():
        if (root/'control-error.json').exists():require(False,'XV_AUTO_CONTROL','Не удалось сохранить управление дочерними этапами.')
        intent=read_json(root/'control.json')['intent']
        if intent!='RUN':raise W.Held('PAUSED' if intent=='PAUSE' else 'CANCELLED')
        if remaining(root)<=0:raise W.Held('PAUSED_LIMIT')
    def update(**v):
        boundary();atomic_json(root/'progress.json',dict(v,auto_stage=stage,remaining_seconds=remaining(root)));progress(**v)
    def monitor():
        while not stopped.wait(.2):
            try:
                intent=read_json(root/'control.json')['intent'];intent='PAUSE' if intent=='RUN' and remaining(root)<=0 else intent
                for name in CHILDREN:
                    child=root/name
                    if (child/'control.json').exists():
                        atomic_json(child/'auto-budget.json',read_json(root/'budget.json'))
                        if intent!='RUN' and read_json(child/'control.json')['intent']!=intent:W.control(child,intent)
                        if (child/'receive-control.json').exists():atomic_json(child/'receive-control.json',read_json(root/'receive-control.json'))
            except FileNotFoundError:continue  # atomic preparation/archive boundary
            except Exception as e:
                atomic_json(root/'control-error.json',dict(message=str(e)));atomic_json(root/'control.json',dict(intent='PAUSE'));return
    with (root/'writer.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XV_WRITER','Автоматический цикл уже исполняется.')
        watcher=None
        try:
            boundary();_,app=application_identity(p['xy_run'],p['targets']);require(app==p['application'],'XY_MODEL_CHANGED','Модели изменились: нужна новая generation применения; готовый BASE-комплект сохраняется.')
            if p['authority_bundle'] and p['environment_kind']=='REAL':
                # The bundle also contains CHECK. Only current TRAIN authority may
                # invalidate selection; a CHECK edit must never select another winner.
                ip=Path(p['xy_run'])/'inputs/train/input.json';ip=ip if ip.is_file() else Path(read_json(Path(p['xy_run'])/'launch-plan.json')['input_manifest']);__import__('czi_route.xy_volume_check',fromlist=['audit_authorities']).audit_authorities(ip,p['authority_bundle'])
            if p['remote']:
                if provider and getattr(provider[0],'online',True) is False:provider[0].connect()
                if provider and p['environment_kind']=='REAL':
                    fresh=provider[0].connect();cpu=next((q for q in fresh['profiles'] if q['id']==provider[2]['id']),None);nn=next((q for q in fresh['profiles'] if nn_provider and q['id']==nn_provider[2]['id']),None)
                    require(cpu and (not nn_provider or nn),'XV_REMOTE_BINDING','Исходный профиль отсутствует после восстановления связи.')
                    provider=(provider[0],provider[1],cpu);nn_provider=(nn_provider[0],nn_provider[1],nn) if nn_provider else None
                require(provider and remote_identity(provider,nn_provider)==p['remote'],'XV_REMOTE_BINDING','Нужен исходный server/workspace/профиль и runtime. Новые задания не отправлены.')
            else:require(provider is None,'XV_REMOTE_BINDING','Локальный цикл не переносится на сервер молча.')
            if (root/'error.json').exists():
                history=root/'errors-history';history.mkdir(exist_ok=True);(root/'error.json').rename(history/(new_id()+'.json'))
            watcher=threading.Thread(target=monitor,name='compass-auto-control',daemon=False);watcher.start();save('RUNNING')
            selected=root/'frozen/selected-set.json';reports={}
            if selected.exists() and not (selected.parent/'selected-set-commit.json').exists():selected.parent.rename(root/('interrupted-freeze-'+new_id()))
            if not selected.exists():
                cached=[]
                for path in sorted(root.parent.glob('*/frozen/selected-set.json')):
                    if path==selected:continue
                    try:
                        value=S.read_set(path)
                        if value['project_id']==p['project_id'] and value['targets']==p['targets'] and value['environment_kind']==p['environment_kind'] and sorted(value['sources'])==sorted(p['TRAIN']) and plan(path.parent.parent)['remote']==p['remote']:current_profiles(path,p,provider);cached.append(path)
                    except Exception:continue
                if cached:
                    old=S.read_set(cached[-1]);reports={t:cached[-1].parent/old['selected'][t]['selection_file'] for t in p['targets']};atomic_json(root/'selection-reuse.json',dict(file=str(cached[-1]),sha256=file_hash(cached[-1])))
                elif provider:
                    stage='COMPARE_TRAIN';save('RUNNING');from .xy_volume_calibration_remote import run as remote_select
                    reports=remote_select(provider,nn_provider,p['xy_run'],root/'selection',list(S.METHODS),authority_bundle=p['authority_bundle'],targets=p['targets'],boundary=boundary,progress=update,select_methods=True,maximum_seconds=lambda:remaining(root),receive_control=root/'receive-control.json')
                else:
                    stage='BASE_TRAIN';save('RUNNING');groups=B.train_inputs(p['xy_run'],root/'TRAIN',authority_bundle=p['authority_bundle'],selected=p['targets'],boundary=boundary,progress=update)
                    for target in p['targets']:
                        stage='COMPARE_TRAIN';save('RUNNING',target=target);pairs=sorted(groups[target],key=lambda pair:__import__('czi_route.xy_volume_input',fromlist=['read']).read(pair[0],False)['scene_id']);inputs,GT=map(list,zip(*pairs));folder=root/'selection'/target;S.compare(inputs,GT,folder,python=p['python'],boundary=boundary,progress=update);S.read_report(folder/'method-report.json',expected=S.request_binding(inputs,GT));reports[target]=folder/'method-report.json'
                boundary();stage='FROZEN'
                if selected.exists() and not (selected.parent/'selected-set-commit.json').exists():selected.parent.rename(root/('interrupted-freeze-'+new_id()))
                S.freeze(selected.parent,reports,project_id=p['project_id'],targets=p['targets']);save('RUNNING')
            v=S.read_set(selected);require(v['project_id']==p['project_id'] and v['targets']==p['targets'] and v['environment_kind']==p['environment_kind'] and sorted(v['sources'])==sorted(p['TRAIN']),'XV_AUTO_SET_CHANGED','Комплект не от двух TRAIN этого автоматического запуска.');profiles=current_profiles(selected,p,provider);method_map={t:r['method'] for t,r in v['selected'].items()};methods=list(dict.fromkeys(method_map.values()))
            def execute(child):
                boundary();atomic_json(child/'auto-budget.json',read_json(root/'budget.json'));W.control(child,'RUN');attach_selection(child,selected)
                if provider:
                    if (child/'prediction-roster.json').exists():
                        from .xy_volume_pipeline import run as pipeline
                        result=pipeline(provider,nn_provider,child)
                    else:
                        from .xy_volume_remote import resume
                        result=resume(provider,child)
                elif read_json(child/'plan.json')['scope']=='PROJECT':
                    from .xy_volume_local_pipeline import run as pipeline_run
                    result=pipeline_run(child,python=p['python'],progress=update,external_boundary=boundary)
                else:result=W.run(child,python=p['python'],progress=update,external_boundary=boundary)
                boundary();child_state=read_json(child/'state.json')['state']
                if child_state in ('PAUSED','PAUSING','PAUSED_LIMIT','CANCELLED','RECEIVING_PAUSED','RESOURCE_WAIT'):raise W.Held(child_state)
                return result
            from .xy_volume_auto_check import prepare as prepare_CHECK
            raw=None;paired_runtime={}
            if p['readiness'].get('check_abc',{}).get('state') in ('PLANNED','PARTIAL_RAW'):
                stage='CHECK_RAW';save('RUNNING');boundary()
                raw_work=root/'CHECK-RAW-inference'
                raw=_prepare(root,'check-raw',lambda dest:prepare_CHECK(
                    p['xy_run'],dest,raw_work,methods,profiles,p['targets'],method_map,authority_bundle=p['authority_bundle'],
                    provider=provider,nn_provider=nn_provider,boundary=boundary,progress=update,
                    maximum_seconds=lambda:remaining(root),raw_context=p['source']))
                if any(not row['blockers'] for row in W.plan(raw)['units']):execute(raw)
                else:W.run(raw,external_boundary=boundary)
                paired_runtime={r['scene_id']+':'+r['target']:r['model_runtime']
                    for r in W.read_report(raw/'report.json')['rows']
                    if (r.get('model_runtime') or {}).get('state')=='KNOWN'}
            stage='CHECK';save('RUNNING');boundary()
            check=_prepare(root,'check',lambda dest:prepare_CHECK(
                p['xy_run'],dest,root/'CHECK-inference',methods,profiles,p['targets'],method_map,
                authority_bundle=p['authority_bundle'],provider=provider,nn_provider=nn_provider,
                boundary=boundary,progress=update,maximum_seconds=lambda:remaining(root),paired_runtime=paired_runtime))
            execute(check)
            if raw:
                from .xy_check_abc import publish
                publish(root/'xy-check-abc.json',check/'report.json',raw/'report.json',raw_work,
                        project_id=p['project_id'],targets=p['targets'],
                        weights={t:m['checkpoint_sha256'] for t,m in p['application']['models'].items()})
            stage='PROJECT';save('RUNNING');boundary()
            def prepare_project(dest):
                if p['environment_kind']=='SYNTHETIC':return synthetic_project(p['xy_run'],dest,profiles,p['targets'],p['project_id'],max(10,remaining(root)))
                from .xy_volume_project import prepare_project as prepare
                return prepare(p['source'],p['xy_run'],dest,methods,p['targets'],profiles,authority_bundle=p['authority_bundle'],maximum_seconds=max(10,remaining(root)),method_map=method_map)
            project=_prepare(root,'project',prepare_project);execute(project);stage='REPORT';result=report(root);save('COMPLETE' if all(result[k]['completed_units']==result[k]['expected_units'] for k in ('check','project')) else 'PARTIAL');return result
        except W.Held as held:save(held.state);return status(root)
        except Exception as e:
            error=e;code=getattr(e,'code',type(e).__name__)
            if code in ('XV_AUTO_LIMIT','XV_PAUSED','XV_CANCELLED'):save({'XV_AUTO_LIMIT':'PAUSED_LIMIT','XV_PAUSED':'PAUSED','XV_CANCELLED':'CANCELLED'}[code]);return status(root)
            save('OUTCOME_UNKNOWN' if code in ('REMOTE_OUTCOME_UNKNOWN','REMOTE_HTTP','REMOTE_CONNECTION') else 'BLOCKED',reason=code,message=str(e));atomic_json(root/'error.json',dict(code=code,message=str(e)));raise
        finally:
            stopped.set()
            if watcher:watcher.join(5);require(not watcher.is_alive(),'XV_AUTO_CONTROL','Не завершён собственный control worker.')

def report(root):
    root=Path(root);p=plan(root);selected=S.read_set(root/'frozen/selected-set.json');value=dict(schema='compass.xy-volume-auto-report/1',project_id=p['project_id'],environment_kind=p['environment_kind'],targets=p['targets'],policy_sha256=S.POLICY_SHA,selected_set=dict(file='frozen/selected-set.json',sha256=file_hash(root/'frozen/selected-set.json')),selected={t:dict(method=r['method'],mean_AP50=r['mean_AP50']) for t,r in selected['selected'].items()},CHECK_used_to_select=False,qualification='TRAIN_FIT_NOT_INDEPENDENT',scientific_qualification=False)
    for key in ('check','project'):
        v=W.read_report(root/key/'report.json');value[key]=dict(file=key+'/report.json',sha256=file_hash(root/key/'report.json'),expected_units=v['expected_units'],completed_units=v['completed_units'],evaluated_units=v['evaluated_units'])
    if (root/'xy-check-abc.json').is_file():
        value['xy_check_abc']=dict(file='xy-check-abc.json',sha256=file_hash(root/'xy-check-abc.json'))
    atomic_json(root/'auto-report.json',value);atomic_json(root/'auto-report-commit.json',dict(sha256=file_hash(root/'auto-report.json')));return read_report(root/'auto-report.json')

def read_report(path):
    path=Path(path);v=read_json(path);require(v.get('schema')=='compass.xy-volume-auto-report/1' and read_json(path.parent/'auto-report-commit.json')==dict(sha256=file_hash(path)) and v['policy_sha256']==S.POLICY_SHA and v['CHECK_used_to_select'] is False and v['scientific_qualification'] is False,'XV_AUTO_REPORT_CHANGED','Изменён итог автоматического маршрута.')
    selected=S.read_set(R.checked(path.parent,v['selected_set']['file'],v['selected_set']['sha256']));require(selected['project_id']==v['project_id'] and selected['targets']==v['targets'] and v['selected']=={t:dict(method=r['method'],mean_AP50=r['mean_AP50']) for t,r in selected['selected'].items()},'XV_AUTO_SET_CHANGED','Итог ссылается на другой выбор.')
    for key in ('check','project'):
        entry=v[key];report=W.read_report(R.checked(path.parent,entry['file'],entry['sha256']));require(all(report[k]==entry[k] for k in ('expected_units','completed_units','evaluated_units')) and report['project_id']==v['project_id'] and report['environment_kind']==v['environment_kind'],'XV_AUTO_REPORT_CHANGED','Изменён итог дочернего этапа.')
        require(all(r['method']==selected['selected'][r['target']]['method'] for r in report['rows']),'XV_AUTO_SET_CHANGED','В проекте применён другой метод канала.')
    if v.get('xy_check_abc'):
        from .xy_check_abc import validate
        ref=v['xy_check_abc'];abc=validate(read_json(R.checked(path.parent,ref['file'],ref['sha256'])))
        require(abc['project_id']==v['project_id'] and abc['targets']==v['targets']
            and abc['source_reports']['W']==v['check']['sha256'],'XY_ABC_SCOPE','Сравнение от другого CHECK.')
    return v

def status(root):
    root=Path(root);p=plan(root);v=dict(plan=p,state=read_json(root/'state.json'),remaining_seconds=remaining(root),progress=read_json(root/'progress.json') if (root/'progress.json').exists() else {},selected=None,children={},method_rows=[],receive_intent=read_json(root/'receive-control.json')['intent'],transfers=[])
    for name in ('selection','CHECK-inference','CHECK-RAW-inference'):
        if (root/name/'receive.json').exists():v['transfers'].append(dict(stage=name,**read_json(root/name/'receive.json')))
    if (root/'frozen/selected-set-commit.json').exists():v['selected']=S.read_set(root/'frozen/selected-set.json')
    v['decisions']={}
    for target in p['targets']:
        outcomes={}
        if v['selected']:
            file=root/'frozen'/v['selected']['selected'][target]['selection_file'];outcomes=S.read_report(file)['methods']
        elif (root/'selection'/target/'method-report-commit.json').exists():outcomes=S.read_report(root/'selection'/target/'method-report.json')['methods']
        elif (root/'selection'/target/'methods-progress.json').exists():outcomes=read_json(root/'selection'/target/'methods-progress.json')
        elif (root/'selection/profiles-return'/target/'AUTO').exists():
            files=list((root/'selection/profiles-return'/target/'AUTO').rglob('method-report.json'))
            if len(files)==1 and (files[0].parent/'method-report-commit.json').exists():outcomes=S.read_report(files[0])['methods']
        for method in S.METHODS:
            row=outcomes.get(method);best=row['results'][row['chosen']] if row and row['chosen'] is not None else None
            v['method_rows'].append(dict(target=target,method=method,state=row['state'] if row else 'WAITING',reason=row['reason'] if row else None,scores=best['scores'] if best else None,mean_AP50=best['mean_AP50'] if best else None,results=row['results'] if row else []))
        if set(outcomes)==set(S.METHODS):v['decisions'][target]=S.decision(outcomes)
    for key in CHILDREN:
        child=root/key
        if (child/'plan-commit.json').exists():v['children'][key]=dict(path=str(child),state=read_json(child/'state.json'),receive=read_json(child/'receive.json') if (child/'receive.json').exists() else None)
    return v
