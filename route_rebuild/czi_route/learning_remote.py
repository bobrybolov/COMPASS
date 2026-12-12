"""Same-command reconciliation, channel jobs and parallel verified model return."""
import copy
import fcntl
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .core import TARGETS,atomic_json,atomic_bytes,file_hash,RouteError
from .remote_contracts import read_json,digest,require,new_id,relative,RemoteError
from . import experiment_manager as E
from .learning_run import plan,budget,control
from .learning_models import accept,register
from .server.control import Boundary

TRAIN='FINETUNE_EXPERIMENT'
CHECK='CHECK_EXPERIMENT'
APPLY='APPLY_EXPERIMENT'
CHECK3D='CHECK_EXPERIMENT_3D'
MODEL_FILES=('model-card.json','model-commit.json','last_model.pt','selection.json','training-report.json','inference-profile.json')

class CheckSourceUnavailable(RemoteError):
    """A reference-source failure is distinct from broken model/transport evidence."""
    pass


def copy_verified(source,dest):
    source=Path(source);dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True)
    require(not dest.is_symlink(),'LEARNING_RETURN_PATH','Symlink в месте приёма.')
    if dest.exists():require(file_hash(source)==file_hash(dest),'LEARNING_RETURN_CHANGED','На месте приёма другая версия.');return
    temp=dest.with_name('.'+dest.name+'.receiving')
    require(not temp.is_symlink() and (not temp.exists() or temp.is_file()),'LEARNING_RETURN_PATH','Недопустимый незавершённый файл приёма.')
    if temp.exists() and file_hash(temp)!=file_hash(source):temp.unlink()
    if not temp.exists():
        try:os.link(source,temp)
        except OSError:shutil.copyfile(source,temp)
    require(file_hash(temp)==file_hash(source),'LEARNING_RETURN_CHANGED','Изменился файл при копировании.');temp.replace(dest);dest.chmod(0o444)


def request_control(root,intent):control(root,intent)


def payload(root,target,operation,*,source=None,deadline=None):
    root=Path(root);p=plan(root);files={'learning-plan.json':root/'plan.json','experiment-snapshot.json':root/'experiment-snapshot.json'}
    mapping={'experiment-snapshot.json':'experiment-snapshot.json'}
    if operation in (CHECK,CHECK3D) and (root/'check-experiment-snapshot.json').exists():files['experiment-snapshot.json']=root/'check-experiment-snapshot.json'
    if operation==APPLY:
        app=read_json(root/'application-plan.json');files['experiment-snapshot.json']=root/'application'/app['application_id']/'experiment-snapshot.json'
    def add(name,path):files[name]=Path(path);mapping[name]=name
    if p['schema'].endswith('/2'):add('plan-commit.json',root/'plan-commit.json')
    if operation==CHECK3D:
        from .learning_check3d_remote import packet
        for name,path in packet(root,source).items():add(name,path)
    elif operation==TRAIN:
        if p.get('route_execution_contract'):
            from .learning_route_execution import server_proof
            proof=server_proof(root,p,target)
            path=root/'remote-packets'/('route-admission-'+target+'.json')
            if path.exists():require(read_json(path)==proof,'LEARNING_REMOTE_CHANGED','Изменились входы сохранённой отправки.')
            else:atomic_json(path,proof)
            add('route-server-admission.json',path)
            add('calibration/'+target+'.json',root/'calibration'/(target+'.json'))
        for ref in p.get('envelope_closure',{}).get(target,[]):add('pool/'+ref['file'],E.checked(root/'pool',ref))
        for s in p['sources']:
            if s['target']==target:add('pool/'+s['data']['file'],E.checked(root/'pool',s['data']))
    else:
        require(source and source['target']==target and source['role']==('CHECK' if operation==CHECK else 'PROJECT'),
                'LEARNING_REMOTE_SOURCE','Чужая роль или канал единицы.')
        from .learning_data import fresh
        try:
            if operation==CHECK:fresh(source)
            if operation==CHECK and p['schema'].endswith('/2'):
                from .learning_catalog_contracts import capture_closure,read_evidence
                capture_closure(read_json(root/'check-plan.json')['reference_root'],root/'pool',source)
                proof=read_evidence(root/'pool',source)
                if proof:
                    for ref in [source['catalog_evidence'],*proof['files']]:add('pool/'+ref['file'],E.checked(root/'pool',ref))
            origin=read_json(root/'check-plan.json')['reference_root'] if operation==CHECK else read_json(root/'application-plan.json')['reference_root']
            descriptor=E.capture(root/'pool',E.checked(origin,source['data']),expected_sha256=source['data']['sha256'])
        except (OSError,RouteError,RemoteError) as error:
            if operation!=CHECK:raise
            raise CheckSourceUnavailable(getattr(error,'code','WAIT_GT'),str(error)) from error
        add('pool/'+descriptor['file'],E.checked(root/'pool',descriptor))
        folder=root/'targets'/target;accept(folder,p)
        for name in MODEL_FILES:add('targets/'+target+'/'+name,folder/name)
        if operation==CHECK:
            single=dict(schema='compass.experiment-check-plan/1',experiment_id=p['experiment_id'],run_id=p['run_id'],sources=[source],
                        generation_id=read_json(root/'check-plan.json')['generation_id'],expected_projects=[source['project_id']],reference_root=origin)
            if p['schema'].endswith('/2'):
                from .analysis_contracts import sealed
                selection=read_json(root/'check-plan.json')
                single={k:v for k,v in selection.items() if k!='sha256'}
                single.update(sources=[source],roster=[r for r in selection['roster'] if r['source_id']==source['id']],unknown_rosters=[],expected_projects=[source['project_id']]);single=sealed(single)
                if selection.get('evaluation'):
                    for arm in selection['evaluation']['arms'][target]:
                        if arm['state']=='READY':
                            for ref in (arm['weights'],arm['card']):
                                if ref:add('pool/'+ref['file'],E.checked(root/'pool',ref))
            path=root/'remote-packets'/('check-'+source['id']+'.json');atomic_json(path,single);add('check-plan.json',path)
        else:
            from .learning_apply import remote_packet
            row=remote_packet(root,source);path=root/'remote-packets'/('apply-'+source['id']+'.json');atomic_json(path,row);add('application-plan.json',path)
    extra_evaluation=operation==CHECK and p['schema'].endswith('/2') and single.get('evaluation')
    for i in ([] if operation==CHECK3D or extra_evaluation else p['initializations'][target]):add('pool/'+i['weights']['file'],E.checked(root/'pool',i['weights']))
    if operation!=CHECK3D:add('pool/'+p['base_weights']['file'],E.checked(root/'pool',p['base_weights']))
    args=dict(experiment_id=p['experiment_id'],run_id=p['run_id'],target=target,plan_file='learning-plan.json',plan_sha256=digest(p),files=mapping,
              deadline=deadline if deadline is not None else budget(root)['deadline'],source_id=source['id'] if source else None)
    return files,args


def submit(client,project,profile,root,label,operation,files,args,*,progress=None,environment=None,dispatch_allowed=lambda:True):
    root=Path(root);marker=root/'remote-commands'/(label+'.json')
    signature=digest(dict(operation=operation,profile=profile['id'],request={k:v for k,v in args.items() if k!='deadline'},files={k:file_hash(p) for k,p in files.items()}))
    if marker.exists():
        saved=read_json(marker);require(saved['signature']==signature,'LEARNING_REMOTE_CHANGED','Изменились входы сохранённой отправки.')
        if saved.get('reply'):return saved['reply']
        # Reconcile BEFORE uploading or dispatching. Lost reply is never replay.
        command=client.command_path(saved['command_id'])
        if command.exists():
            known=client.reconcile(saved['command_id'])
            if known.get('found') is not False:
                atomic_json(marker,dict(saved,reply=known));return known
        else:
            known=client.request('GET','/v1/commands/'+saved['command_id'])
            if known.get('found'):
                reply=known['response'];atomic_json(marker,dict(saved,reply=reply));return reply
        args=saved['args']
    else:
        if not dispatch_allowed():return None
        saved=dict(command_id=new_id(),signature=signature,args=args,profile_id=profile['id'],operation=operation,label=label)
        atomic_json(marker,saved)
    if not dispatch_allowed():return None
    if progress:progress(0,0,'PREPARING_INPUTS')
    artifact=client.upload_inputs(project['id'],files,args,progress=progress) if progress else client.upload_inputs(project['id'],files,args)
    if progress:progress(0,0,'BEFORE_DISPATCH')
    for attempt in range(8):
        if not dispatch_allowed():return None
        latest=client.request('GET','/v1/projects/'+project['id'])
        snapshot=copy.deepcopy(latest['snapshot']);snapshot['records']=[r for r in snapshot['records'] if r['kind'] not in ('remote_result','remote_model')]
        context=digest(snapshot)
        require(saved.get('project_context_sha256',context)==context,'LEARNING_REMOTE_PROJECT_CHANGED','Изменён исходный контекст серверного проекта; автоматическое обновление запрещено.')
        saved['project_context_sha256']=context;atomic_json(marker,saved)
        journal=client.command_path(saved['command_id'])
        try:
            if journal.exists():
                # Includes the ORIGINAL revision/wall_seconds. A lost response
                # can never silently become a different command payload.
                reply=client.command('/v1/jobs',read_json(journal)['payload'])
            else:
                remaining=max(10,min(604800,int(args['deadline']-time.time())))
                reply=client.create_job(project['id'],operation,profile['id'],artifact,revision=latest['revision'],wall_seconds=remaining,
                                        environment_kind=environment or (__import__('czi_route.learning_application',fromlist=['plan']).plan(root) if __import__('czi_route.learning_application',fromlist=['is_application']).is_application(root) else plan(root))['data_environment'],command_id=saved['command_id'])
        except RemoteError as error:
            if error.code!='STALE_PROJECT':raise
            known=client.request('GET','/v1/commands/'+saved['command_id'])
            if known.get('found'):
                reply=known['response'];atomic_json(marker,dict(saved,reply=reply));return reply
            saved.setdefault('confirmed_rejections',[]).append(dict(command_id=saved['command_id'],code='STALE_PROJECT',revision=latest['revision']))
            saved['command_id']=new_id();atomic_json(marker,saved);continue
        atomic_json(marker,dict(saved,reply=reply));return reply
    require(False,'LEARNING_REMOTE_PROJECT_BUSY','Версия проекта продолжает меняться; сохранённая отправка доступна для продолжения.')


def artifacts_for(result,operation,target):
    out=[]
    for a in result['artifacts']:
        name=a['name'];require(name.startswith('learning/'),'LEARNING_RETURN_PATH','Чужой prefix результата.')
        name=relative(name[len('learning/'):])
        if operation==TRAIN:require(name.startswith('targets/'+target+'/') and Path(name).name in MODEL_FILES,'LEARNING_RETURN_PATH','Чужой файл модели.')
        elif operation==CHECK3D:require(name.startswith('check3d/') and (Path(name).name in ('result.json','commit.json','labels.npz','labels.ome.tif','binding.json','authority.json','runtime.json','diagnostics.json','objects.json','assembly-commit.json','labels-context.npz')),'LEARNING_RETURN_PATH','Чужой CPU CHECK файл.')
        elif operation==CHECK:require(name.startswith('checks/') and Path(name).name in ('result.json','commit.json','labels.npz','labels.ome.tif','xy-observed.npz'),'LEARNING_RETURN_PATH','Чужой CHECK файл.')
        else:require(name.startswith('application/') and Path(name).name in ('result.json','commit.json','labels.npz','labels.ome.tif','input.json','image.ome.tif','support.ome.tif','graph.npz','objects.json','diagnostics.json'),
                     'LEARNING_RETURN_PATH','Чужой PROJECT файл.')
        out.append(dict(a,export_path=name))
    return out


def accept_training(root,received,target):
    root=Path(root);source=Path(received)/'targets'/target;p=plan(root);report=read_json(source/'training-report.json')
    if p.get('route_execution_contract'):
        from .learning_route_calibration import verify_target
        require(report.get('calibration_sha256')==verify_target(root/'calibration'/(target+'.json'),p,target)['id'],
                'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    if report['state']=='NO_INNER_GAIN':
        from .learning_models import no_gain
        no_gain(source,p,target)
        for name in ('training-report.json','selection.json'):
            if (source/name).exists():copy_verified(source/name,root/'targets'/target/name)
        return None
    card=accept(source,p)
    for name in MODEL_FILES:
        if name!='model-commit.json':copy_verified(source/name,root/'targets'/target/name)
    copy_verified(source/'model-commit.json',root/'targets'/target/'model-commit.json')
    accept(root/'targets'/target,p)
    origin=read_json(root/'origin.json')['experiment'];mid=register(origin,root,target)
    ids=read_json(root/'registered-models.json') if (root/'registered-models.json').exists() else {};ids[target]=mid;atomic_json(root/'registered-models.json',ids)
    return card


def accept_check(root,received,result):
    from .learning_results import read_unit,collect_checks,check_runtime
    root=Path(root);selection=read_json(root/'check-plan.json');generation=root/'checks'/digest(selection)
    source=next((s for s in selection['sources'] if s['id']==result['source_id']),None)
    require(source and source['target']==result['target'],'LEARNING_RETURN_BINDING','Чужой CHECK источник результата.')
    if selection.get('evaluation'):
        from .learning_evaluation import issue
        from .learning_check import roster,arm_failure
        expected,_=roster(root,plan(root),selection)
        declared={r['variant']:r for r in expected if r['source_id']==source['id']}
        slots={key:r for key,r in declared.items() if not issue(selection,r)}
        ready_keys={r['variant'] for r in result['rows']};miss=result.get('missing',[])
        require(len(ready_keys)==len(result['rows']) and ready_keys<=set(slots)
                and len({r.get('variant') for r in miss})==len(miss)
                and not ready_keys&{r.get('variant') for r in miss}
                and all(r.get('source_id')==source['id'] and r.get('target')==source['target']
                        and r.get('project_id')==source['project_id'] and r.get('variant') in declared for r in miss),'LEARNING_RETURN_BINDING','Чужой или повторный вариант CHECK.')
    for row in result['rows']:
        path=Path(received)/relative(row['unit_file']);unit=read_unit(path)
        require(unit['binding']['plan_sha256']==digest(plan(root)) and unit['binding']['source_id']==row['source_id']==source['id'] and unit['source']==source,
                'LEARNING_RETURN_BINDING','Чужой CHECK запуска.')
        require(unit['binding']['evaluation_id']==selection['generation_id'],'LEARNING_RETURN_BINDING','Чужая генерация CHECK.')
        if unit['binding'].get('xy_support_policy') or (selection.get('executor') is not None):
            from .learning_check import binding,cards,weight_refs
            from .learning_observed import read_payload
            import numpy as np
            p=plan(root);card=cards(root,p,strict=True)[source['target']]
            weights=weight_refs(root,p,source['target'],card,selection)[row['variant']][1]
            require(unit['binding']==binding(p,selection,source,card,weights,unit['actual_runtime']),
                    'LEARNING_RETURN_BINDING','Чужая модель или наблюдаемая CHECK-опора.')
            with np.load(path.parent/'labels.npz',allow_pickle=False) as a:core=a['labels']
            if unit['binding'].get('xy_support_policy'):
                read_payload(path.parent,unit['xy_observed'],source,core,weights=weights,
                    profile_sha=card['inference_profile_sha256'],runtime=unit['actual_runtime'],
                    extent=unit['binding']['xy_support_policy'],pool=root/'pool',fields=bool(selection.get('evaluation')))
            if selection.get('evaluation'):
                from .learning_data import arrays
                from .learning_check_metrics import evaluate
                _,gt,support=arrays(root/'pool',source)
                require(unit['metrics']==evaluate(gt,core,support,source['geometry']['spacing_zyx_um'],p['route'])
                        and row['metrics']==unit['metrics'] and row['weights_sha256']==weights
                        and row['unit_sha256']==file_hash(path),
                        'LEARNING_RETURN_BINDING','Метрики результата не воспроизводятся на закреплённой GT.')
        check_runtime(root,selection,unit['source']['target'],unit['actual_runtime'])
        dest=generation/'units'/digest(unit['binding'])
        from .learning_check3d_remote import names
        for name in names(unit):
            if name!='commit.json':copy_verified(path.parent/name,dest/name)
        copy_verified(path.parent/'commit.json',dest/'commit.json')
        if selection.get('evaluation'):arm_failure(root,selection,source,row['variant'])
    if selection.get('evaluation'):
        for row in result.get('missing',[]):
            if row['variant'] in slots:arm_failure(root,selection,source,row['variant'],row)
        return collect_checks(root)
    if result.get('missing'):
        from .learning_results import check_failure
        reasons=result['missing'];require(all(r['project_id']==source['project_id'] and r['target']==source['target'] for r in reasons),'LEARNING_RETURN_BINDING','Чужой пропуск CHECK.')
        check_failure(root,source,dict(code=reasons[0]['state'],message=reasons[0].get('reason','Проверочный источник не готов.')))
    return collect_checks(root)


def _profiles(client,p,*,allow_empty=False,expected_source=None):
    require(('EXPERIMENT_LEARNING_V2' if p['schema'].endswith('/2') else 'EXPERIMENT_LEARNING_V1') in client.snapshot.get('capabilities',[]) and client.expected_source==(expected_source or p['source_hash']),
            'LEARNING_REMOTE_VERSION','Нужен отдельный совместимый сервер COMPASS с поддержкой накопительного обучения. Работающие прежние задания сохраняются в своей версии.')
    profiles=[q for q in client.snapshot['profiles'] if q['environment_kind']==p['data_environment'] and TRAIN in q.get('operations',[]) and q.get('qualified')]
    require(profiles or allow_empty,'LEARNING_REMOTE_PROFILE','Нет qualified профиля накопительного обучения.')
    return profiles


def drive(root,*,provider=None,configuration=None,poll_seconds=.25,phase='TRAIN'):
    root=Path(root).resolve();p=plan(root);tunnel=None
    require(phase in ('TRAIN','CHECK','APPLY'),'LEARNING_REMOTE_PHASE','Неизвестный этап.')
    from .learning_workflow import check_executor,read_check
    source_expected=check_executor(p,read_check(root)) if phase=='CHECK' else p['source_hash']
    route_train=phase=='TRAIN' and bool(p.get('route_execution_contract'))
    known_dispatch=route_train and ((root/'remote-state.json').exists() or any((root/'remote-commands').glob('*.json')))
    if route_train:
        from .learning_route_execution import verify_admission
        a=verify_admission(root,p)
        require(a['location']=='REMOTE' and read_json(root/'status.json')['state']!='FROZEN',
                'LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
        if not provider:require(configuration and Path(configuration).resolve()==Path(a['configuration']['path']).resolve(),
                                'LEARNING_ROUTE_SERVER_CHANGED','Выбран другой профиль сервера.')
    def phase_budget():return read_json(root/('application-budget.json' if phase=='APPLY' else 'check-budget.json')) if phase!='TRAIN' else budget(root)
    control_file=root/('application-control.json' if phase=='APPLY' else 'control.json')
    if provider:client,project,chosen=provider();profiles=[chosen];configuration=None
    else:
        from .remote_connection import Tunnel
        from .remote_client import Client
        cfg=read_json(configuration)
        url=cfg['url']
        if cfg['mode']=='SSH':tunnel=Tunnel(cfg['ssh'],root/'remote-ssh.log');url=tunnel.start()
        client=Client(url,Path(cfg['token_file']).expanduser().read_text().strip(),root/'remote-client',expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'])
        client.connect();profiles=_profiles(client,p,allow_empty=known_dispatch,expected_source=source_expected)
        if cfg['mode']=='LOOPBACK_TEST':require(client.snapshot['test_server'],'TEST_SERVER_REQUIRED','LOOPBACK_TEST требует явный fixture server.')
        from .experiment_manager import read_snapshot
        snapshot=read_snapshot(root/'experiment-snapshot.json',expected_commit=p.get('experiment_commit'));anchor=sorted({s['project_id'] for s in p['sources']})[0]
        try:project=client.request('GET','/v1/projects/'+anchor)
        except RemoteError as error:
            if error.code not in ('PROJECT_NOT_FOUND','NOT_FOUND'):raise
            member=snapshot['projects'][anchor]
            stub=dict(schema='compass.project-snapshot/1',project_id=anchor,title=member['title'],biological_n=1,source_revision=0,records=[])
            journal=root/'remote-project.json'
            if journal.exists():command=read_json(journal)['command_id']
            else:command=new_id();atomic_json(journal,dict(command_id=command))
            saved=client.command_path(command)
            if saved.exists() and read_json(saved)['state'] in ('PENDING','OUTCOME_UNKNOWN'):client.reconcile(command)
            client.import_project(stub,command_id=command);project=client.request('GET','/v1/projects/'+anchor)
    client.bound();available=_profiles(client,p,allow_empty=known_dispatch,expected_source=source_expected)
    if route_train:
        require(client.expected_server==a['configuration']['server_id'] and client.expected_workspace==a['configuration']['workspace_id'],
                'LEARNING_ROUTE_SERVER_CHANGED','Выбран другой профиль сервера.')
    if p['schema'].endswith('/2') and p['route']=='XY' and (phase=='CHECK' or phase=='TRAIN' and p['auto_check']) and __import__('czi_route.learning_workflow',fromlist=['check_authority']).check_authority(root,p):
        require(any(q.get('qualified') and q['environment_kind']==p['data_environment'] and q.get('device')=='cpu' and CHECK3D in q.get('operations',[]) for q in client.snapshot['profiles']),'LEARNING_CPU_PROFILE','До запуска нужен отдельный qualified CPU профиль CHECK 3D.')
    require(known_dispatch or all(q['id'] in {v['id'] for v in available} for q in profiles),'LEARNING_REMOTE_PROFILE','Несовместимый профиль.')
    binding=dict(server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,project_id=project['id'])
    generation=read_json(root/'application-plan.json')['application_id'] if phase=='APPLY' else digest(read_json(root/'check-plan.json')) if phase=='CHECK' else None
    # TRAIN's historical automatic CHECK has no separate generation; explicit
    # CHECK and APPLY must use their immutable generation in all job lookups.
    def source_label(source):
        return ('check' if phase=='TRAIN' else phase.lower())+'-'+(generation+'-' if generation is not None else '')+source['id']
    state_path=root/('remote-state.json' if phase=='TRAIN' else 'remote-'+phase.lower()+'-'+generation+'.json');saved=read_json(state_path) if state_path.exists() else dict(binding=binding,jobs={},configuration_file=str(configuration) if configuration else None)
    require(saved['binding']==binding,'LEARNING_REMOTE_BINDING','Подключите исходный сервер/workspace/проект.')
    def persist():atomic_json(state_path,saved)
    persist();rx_cancel=threading.Event();last_progress={};futures={};completed={}
    if not (root/'receiving-intent.json').exists():atomic_json(root/'receiving-intent.json',dict(intent='RUN'))
    try:
        with (root/'owner.lock').open('a+b') as owner,ThreadPoolExecutor(max_workers=3) as downloads:
            fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            def ensure(label,op,target,source=None):
                if label in saved['jobs']:return saved['jobs'][label]
                def allowed():return read_json(control_file)['intent']=='RUN' and time.time()<phase_budget()['deadline']
                marker=root/'remote-commands'/(label+'.json')
                if not allowed() and not marker.exists():return None
                choices=([q for q in client.snapshot['profiles'] if q['environment_kind']==p['data_environment'] and q.get('device')=='cpu' and CHECK3D in q.get('operations',[]) and q.get('qualified')] if op==CHECK3D else [q for q in profiles if q['id'] in {v['id'] for v in available}])
                existing=read_json(marker) if marker.exists() else None
                selected=next((q for q in choices if existing and q['id']==existing['profile_id']),None)
                # A previously accepted command can be read back even if its
                # GPU profile lost current qualification; never newly submit it.
                if existing:profile=selected or dict(id=existing['profile_id'],operations=[op])
                else:
                    if op==CHECK3D:require(choices,'LEARNING_CPU_PROFILE','Нужен отдельный qualified CPU профиль CHECK 3D.')
                    require(choices,'LEARNING_REMOTE_PROFILE','Нет qualified профиля накопительного обучения.')
                    profile=choices[p['targets'].index(target)%len(choices)]
                require(op in profile.get('operations',[]),'LEARNING_REMOTE_PROFILE','Профиль не поддерживает '+op+'.')
                try:files,args=payload(root,target,op,source=source,deadline=phase_budget()['deadline'])
                except CheckSourceUnavailable as error:
                    from .learning_results import check_failure,collect_checks
                    check_failure(root,source,error);saved.setdefault('skipped',{})[label]=error.as_dict();persist();collect_checks(root);return None
                if op==CHECK:
                    from .learning_results import check_failure
                    check_failure(root,source);saved.get('skipped',{}).pop(label,None)
                def upload_progress(*_):
                    if not allowed():raise Boundary('PAUSED')
                qualified=not existing or selected is not None
                try:reply=submit(client,project,profile,root,label,op,files,args,progress=upload_progress if p.get('route_execution_contract') else None,dispatch_allowed=lambda:qualified and allowed())
                except Boundary:return None
                if reply is None:
                    require(not allowed() or qualified,'LEARNING_REMOTE_PROFILE','Нет qualified профиля накопительного обучения.')
                    return None
                item=dict(id=reply['id'],operation=op,target=target,source_id=source['id'] if source else None,received=False)
                saved['jobs'][label]=item;persist();return item
            if phase=='APPLY' and not saved['jobs']:
                application=read_json(root/'application-plan.json')
                if p['route']=='XY' and application.get('assembly'):
                    from contextlib import ExitStack
                    from .learning_check3d import execute as check3d
                    def check_boundary():
                        intent=read_json(control_file)['intent']
                        if intent=='CANCEL':raise Boundary('CANCELLED')
                        if intent=='PAUSE':raise Boundary('PAUSED')
                        if time.time()>phase_budget()['deadline']:raise Boundary('PAUSED_LIMIT')
                    def check_progress(**value):atomic_json(root/'application-progress.json',dict(at=time.time(),**value))
                    with ExitStack() as local_locks:
                        if p['model_engine']=='FULL_CPSAM':
                            for name in (Path.home()/'.local/share/compass-czi63x/real-training-resource.lock',Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock'):
                                name.parent.mkdir(parents=True,exist_ok=True);lock=local_locks.enter_context(name.open('a+b'))
                                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                                except BlockingIOError:raise RemoteError('LEARNING_LOCAL_RESOURCE','Локальная CPU занята; объёмный CHECK сохранён для продолжения.')
                        check3d(root,application['assembly'],python=application.get('useg_python'),boundary=check_boundary,progress=check_progress)
            if phase=='TRAIN':
                for target in p['targets']:ensure('train-'+target,TRAIN,target)
            else:
                sources=read_json(root/('application-plan.json' if phase=='APPLY' else 'check-plan.json'))['sources']
                for source in sources:
                    if (root/'targets'/source['target']/'model-commit.json').exists():ensure(source_label(source),APPLY if phase=='APPLY' else CHECK,source['target'],source)
            checks_submitted=False
            while True:
                b=phase_budget();intent=read_json(control_file)['intent'];expired=time.time()>=b['deadline']
                if phase=='TRAIN' and intent=='RUN' and not expired:
                    for target in p['targets']:ensure('train-'+target,TRAIN,target)
                rx_pause=read_json(root/'receiving-intent.json')['intent']=='PAUSE'
                if intent in ('PAUSE','CANCEL') or expired:rx_cancel.set()
                elif rx_pause:rx_cancel.set()
                elif rx_cancel.is_set() and not futures:rx_cancel.clear()
                live=False;training_terminal=True
                for label,item in list(saved['jobs'].items()):
                    job=client.request('GET','/v1/jobs/'+item['id']);item['server_state']=job['state']
                    if item['operation']==TRAIN and job['state'] not in ('SUCCEEDED','FAILED','CANCELLED'):training_terminal=False
                    if job.get('progress'):
                        progress=job['progress'];atomic_json(root/'progress'/(item['target']+'.json'),progress)
                    if job['state'] in ('FAILED','CANCELLED'):
                        if intent!='CANCEL':
                            error=job.get('error') or dict(code='LEARNING_SERVER_CANCELLED',message='Исходное задание отменено на сервере.')
                            if not isinstance(error,dict):error=dict(code='LEARNING_SERVER_FAILED',message=str(error))
                            item['failure']=dict(code=error.get('code') or 'LEARNING_SERVER_FAILED',message=error.get('message') or str(error),server_state=job['state'])
                            if item['operation']==CHECK:
                                from .learning_results import check_failure
                                source=next(s for s in read_json(root/'check-plan.json')['sources'] if s['id']==item['source_id'])
                                check_failure(root,source,item['failure'],job_id=item['id'])
                            elif item['operation']==CHECK3D:
                                from .learning_check3d_remote import failure
                                source=next(s for s in read_json(root/'check-plan.json')['sources'] if s['id']==item['source_id'])
                                failure(root,source,item['failure'])
                            elif item['operation']==APPLY:
                                application=read_json(root/'application-plan.json');path=root/'application'/application['application_id']/'source-failures.json'
                                failures=read_json(path) if path.exists() else {};failures[item['source_id']]=dict(item['failure'],job_id=item['id']);atomic_json(path,failures)
                            persist()
                    if intent in ('PAUSE','CANCEL') or expired:
                        wanted='CANCEL' if intent=='CANCEL' else 'PAUSE'
                        if job['state'] in ('QUEUED','WAIT_RESOURCE','RUNNING','LAUNCHING'):client.control(item['id'],wanted)
                    elif job['state'] in ('PAUSED','INTERRUPTED'):
                        original_deadline=job.get('learning_budget',{}).get('deadline')
                        if original_deadline is None:
                            command=read_json(root/'remote-commands'/(label+'.json'));original_deadline=command['args']['deadline']
                        if b['deadline']>original_deadline and b.get('extensions'):
                            marker=root/'remote-budget'/(item['id']+'-'+str(len(b['extensions']))+'.json')
                            if marker.exists():extension=read_json(marker)
                            else:
                                extension=dict(command_id=new_id(),deadline=b['deadline'],expected_deadline=original_deadline);atomic_json(marker,extension)
                            client.request('POST','/v1/jobs/'+item['id']+'/learning-budget',extension)
                        client.control(item['id'],'RESUME');live=True
                    if job['state'] not in ('SUCCEEDED','FAILED','CANCELLED','PAUSED','INTERRUPTED'):live=True
                    if job['state']=='SUCCEEDED' and not item['received'] and not item.get('failure') and label not in futures and not rx_cancel.is_set():
                        result=job['result']
                        require(result['operation']==item['operation'] and result['experiment_id']==p['experiment_id'] and result['run_id']==p['run_id']
                                and result['plan_sha256']==digest(p) and result['target']==item['target'],'LEARNING_RETURN_BINDING','Чужой серверный результат.')
                        artifacts=artifacts_for(result,item['operation'],item['target']);destination=root/'returns'/label
                        readonly=client.readonly_copy()
                        def update(value,label=label):
                            atomic_json(root/'receive-progress'/(label+'.json'),value)
                        future=downloads.submit(readonly.download_many,project['id'],artifacts,destination,workers=2,progress=update,cancel=rx_cancel)
                        futures[label]=(future,result,destination)
                for label,(future,result,destination) in list(futures.items()):
                    if not future.done():continue
                    del futures[label];rx=future.result()
                    if rx.get('errors'):
                        if rx_cancel.is_set() and all(e.get('code')=='RECEIVE_PAUSED' for e in rx['errors'].values()):continue
                        error=next(iter(rx['errors'].values()))
                        raise RemoteError(error.get('code','REMOTE_UNAVAILABLE'),error.get('message','Ошибка получения результата.'))
                    if rx['state']!='RECEIVED':continue
                    item=saved['jobs'][label]
                    if item['operation']==TRAIN:accept_training(root,destination,item['target'])
                    elif item['operation']==CHECK:accept_check(root,destination,result)
                    elif item['operation']==CHECK3D:
                        from .learning_check3d_remote import accept as accept3d
                        accept3d(root,destination,result)
                    else:
                        from .learning_apply import accept_remote
                        accept_remote(root,destination,result)
                    item['received']=True;persist()
                targets_ready={t for t in p['targets'] if (root/'targets'/t/'training-report.json').exists()}
                train_received=all('train-'+t in saved['jobs'] for t in p['targets']) and all(j['received'] or j.get('failure') for j in saved['jobs'].values() if j['operation']==TRAIN)
                if phase=='TRAIN' and train_received and training_terminal and p['auto_check'] and not checks_submitted and intent=='RUN' and not expired:
                    checks=read_json(root/'check-plan.json')['sources']
                    for source in checks:
                        if (root/'targets'/source['target']/'model-commit.json').exists():ensure(source_label(source),CHECK,source['target'],source)
                    checks_submitted=True
                if p['schema'].endswith('/2') and p['route']=='XY' and __import__('czi_route.learning_workflow',fromlist=['check_authority']).check_authority(root,p) and (phase=='CHECK' or phase=='TRAIN' and checks_submitted) and intent=='RUN' and not expired:
                    from .learning_results import collect_checks
                    xy=collect_checks(root)
                    for source in read_json(root/'check-plan.json')['sources']:
                        required=[r for r in xy['roster'] if r['source_id']==source['id']]
                        ready=[r for r in xy['rows'] if r['source_id']==source['id']]
                        new_eval=xy.get('evaluation_plan_sha256')
                        accepted_job=saved['jobs'].get(source_label(source),{})
                        eligible=bool(ready and (len(ready)==len(required) or new_eval and (accepted_job.get('received') or accepted_job.get('failure'))))
                        if required and eligible and source['provenance'].get('volume_IDs_confirmed'):
                            label='check3d-'+xy['selection_sha256']+'-'+source['id']
                            if new_eval:label+='-'+digest(sorted({r['unit_sha256'] for r in ready}))[:16]
                            item=ensure(label,CHECK3D,source['target'],source)
                            if item and not item.get('received') and not item.get('failure'):live=True
                models=sum((root/'targets'/t/'model-commit.json').exists() for t in p['targets'])
                atomic_json(root/'status.json',dict(state='RUNNING' if live else 'WAIT_RECEIVE',execution='SERVER',phase='CHECK' if phase=='TRAIN' and checks_submitted else phase,models=models,total=len(p['targets'])))
                rx_rows=[read_json(q) for q in (root/'receive-progress').glob('*.json')]
                received=sum(v['verified_bytes'] for v in rx_rows);total=sum(v['known_bytes'] for v in rx_rows);rate=sum(v['bytes_per_second'] for v in rx_rows)
                atomic_json(root/'remote-receive.json',dict(received_bytes=received,total_bytes=total,bytes_per_second=rate,
                            eta_seconds=max(0,total-received)/rate if rate else None,
                            text=f'{received/1024**2:.1f} / {total/1024**2:.1f} MiB · {rate/1024**2:.2f} MiB/с · '+('получение на паузе' if rx_pause else str(models)+' моделей')))
                persist()
                if intent in ('PAUSE','CANCEL') or expired:
                    if not live and not futures:
                        final='CANCELLED' if intent=='CANCEL' else 'PAUSED_LIMIT' if expired else 'PAUSED';break
                elif not live and not futures and (phase!='TRAIN' or train_received) and all(j['received'] or j.get('failure') for j in saved['jobs'].values()):
                    final='COMPLETE' if models==len(p['targets']) else 'PARTIAL'
                    if any(j.get('failure') for j in saved['jobs'].values()):final='PARTIAL'
                    if phase=='APPLY':
                        from .learning_apply import compose
                        application=compose(root)
                        if application['completed_units']!=application['expected_units']:final='PARTIAL'
                    break
                time.sleep(poll_seconds)
            collection=dict(schema='compass.experiment-model-collection/1',experiment_id=p['experiment_id'],run_id=p['run_id'],plan_sha256=digest(p),
                            targets=p['targets'],models={t:dict(card_file='targets/'+t+'/model-card.json',card_sha256=file_hash(root/'targets'/t/'model-card.json'),weights_file='targets/'+t+'/last_model.pt',weights_sha256=file_hash(root/'targets'/t/'last_model.pt')) for t in p['targets'] if (root/'targets'/t/'model-commit.json').exists()},
                            outcomes={t:read_json(root/'targets'/t/'training-report.json')['state'] for t in targets_ready},route=p['route'],data_environment=p['data_environment'],
                            failures={j['target']:j['failure'] for j in saved['jobs'].values() if j['operation']==TRAIN and j.get('failure')})
            if phase=='TRAIN':atomic_json(root/'model-collection.json',collection)
            if phase in ('TRAIN','CHECK') and (phase=='CHECK' or p['auto_check']) and models:
                from .learning_results import collect_checks
                check_result=collect_checks(root)
                if final=='COMPLETE' and (check_result['missing'] or not check_result.get('numeric_complete',True)):final='PARTIAL'
                ev=read_json(root/'check-plan.json').get('evaluation')
                if p['schema'].endswith('/2') and p['route']=='XY' and not (ev and ev['assembly_mode']=='XY_ONLY'):
                    from .learning_check3d_v2 import collect as collect3d
                    volume=collect3d(root,check_result,__import__('czi_route.learning_workflow',fromlist=['check_authority']).check_authority(root,p))
                    if final=='COMPLETE' and not volume['numeric_complete']:final='PARTIAL'
                if ev and final not in ('PAUSED','PAUSED_LIMIT','CANCELLED'):
                    from .learning_evaluation_report import publish
                    def measure_boundary():
                        intent=read_json(control_file)['intent']
                        if intent!='RUN':raise Boundary('CANCELLED' if intent=='CANCEL' else 'PAUSED')
                        if time.time()>=phase_budget()['deadline']:raise Boundary('PAUSED_LIMIT')
                    paired=publish(root,boundary=measure_boundary,progress=lambda **kw:atomic_json(root/'progress.json',dict(at=time.time(),**kw)))
                    if paired['state']!='COMPLETE':final='PARTIAL'
            atomic_json(root/'status.json',dict(state=final,phase=phase,models=models,total=len(p['targets']),execution='SERVER'))
            from .learning_results import report
            report(root);return saved
    except Boundary as error:
        rx_cancel.set();atomic_json(root/'status.json',dict(state=error.state,phase=phase,models=sum((root/'targets'/t/'model-commit.json').exists() for t in p['targets']),total=len(p['targets'])))
        from .learning_results import report
        report(root);return saved
    except RemoteError as error:
        rx_cancel.set();atomic_json(root/'status.json',dict(state='WAIT_RESOURCE' if error.code=='LEARNING_LOCAL_RESOURCE' else 'WAIT_CONNECTION' if error.code in ('REMOTE_UNAVAILABLE','REMOTE_OUTCOME_UNKNOWN','COMMAND_RECONCILE_REQUIRED') else 'FAILED',error=str(error),phase=phase))
        raise
    finally:
        rx_cancel.set()
        if tunnel:tunnel.close()


def configuration_from_provider(root,provider):
    client,project,profile=provider();require(client.snapshot.get('test_server') is True,'TEST_SERVER_REQUIRED','Прямая передача provider разрешена только собственной fixture.')
    root=Path(root);token=root/'private-server.token';atomic_bytes(token,client.token.encode());token.chmod(0o600)
    cfg=dict(mode='LOOPBACK_TEST',url=client.url,token_file=str(token),expected_server=client.expected_server,expected_workspace=client.expected_workspace)
    path=root/'private-server.json';atomic_json(path,cfg);path.chmod(0o600);return path


def launch(root,configuration,python,*,phase='TRAIN'):
    root=Path(root).resolve();configuration=Path(configuration).resolve();p=plan(root)
    from .server.qualification import code_identity
    if phase=='TRAIN':require(not p.get('route_execution_contract'),'LEARNING_ROUTE_WAIT_EXECUTION','Откройте монитор закреплённого маршрута обучения.')
    from .learning_workflow import check_executor,read_check
    source_expected=check_executor(p,read_check(root)) if phase=='CHECK' else p['source_hash']
    require(source_expected==code_identity(),'LEARNING_SOURCE_CHANGED','Нужна закреплённая immutable-сборка для продолжения.')
    require(not __import__('czi_route.learning_run',fromlist=['alive']).alive(root),'LEARNING_ALREADY_RUNNING','Получатель уже работает.')
    source=Path(__file__).resolve().parents[1]
    entry=root/('remote-'+phase.lower()+('-'+digest(read_check(root))[:20] if phase=='CHECK' and read_check(root).get('executor') else '')+'-entry.py')
    content='import sys\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(source))+')\nfrom czi_route.learning_remote import drive\ndrive(Path('+repr(str(root))+'),configuration=Path('+repr(str(configuration))+'),phase='+repr(phase)+')\n'
    if entry.exists():require(entry.read_text()==content,'LEARNING_REMOTE_CHANGED','Изменился исходный клиентский entry.')
    else:atomic_bytes(entry,content.encode())
    b=budget(root) if phase=='TRAIN' else read_json(root/('application-budget.json' if phase=='APPLY' else 'check-budget.json'))
    require(b['deadline']>time.time(),'LEARNING_BUDGET_EXPIRED','Задайте явное продление.')
    unit='compass-learning-rx-'+p['run_id']+'-'+phase.lower()+'-s'+str(read_json(root/('application-control.json' if phase=='APPLY' else 'control.json'))['sequence'])
    command=['systemd-run']+([] if os.getuid()==0 else ['--user'])+['--unit='+unit,
            '--property=RuntimeMaxSec='+str(max(60,int(b['deadline']-time.time())+60)),'--property=KillMode=control-group','--property=TimeoutStopSec=30',
            '--property=MemoryMax='+('6G' if phase=='APPLY' else '2G'),'--property=CPUQuota='+('200%' if phase=='APPLY' else '100%'),'--property=Nice=10',str(python),'-B',str(entry)]
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    from .learning_dispatch import dispatch
    result=dispatch(root,command,dict(operation=phase,unit=unit,system=os.getuid()==0,python=str(python),configuration_file=str(configuration)),env)
    require(result.returncode==0,'LEARNING_REMOTE_LAUNCH','Не запущен отдельный получатель.',reason=result.stderr[-2000:])
    atomic_json(root/'remote-launch.json',dict(configuration_file=str(configuration),configuration_sha256=file_hash(configuration),source_hash=source_expected,unit=unit,phase=phase))
    atomic_json(root/'active-operation.json',dict(operation=phase,unit=unit,system=os.getuid()==0,python=str(python),configuration_file=str(configuration)))


def launch_application(root,configuration,python):return launch(root,configuration,python,phase='APPLY')
