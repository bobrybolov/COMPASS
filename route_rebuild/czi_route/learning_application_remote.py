"""D05 bounded GPU prediction / CPU assembly / parallel chunk return pipeline."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import os,shutil,threading,time,copy
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,digest,relative,new_id,RemoteError,SHA
from . import learning_application as A
from . import experiment_manager as E
from .learning_application_return import read_unit,accept,verify_all
from .learning_remote import submit
from .server.control import Boundary

PREDICT='APPLY_EXPERIMENT'
ASSEMBLE='ASSEMBLE_EXPERIMENT'


def packet(root,p,source,operation):
    root=Path(root);files={'application-plan.json':root/'application-plan.json','application-commit.json':root/'application-commit.json',
        'experiment-snapshot.json':root/'experiment-snapshot.json'}
    if operation==PREDICT:files.update(A.input_files(root,p,source))
    else:
        require(operation==ASSEMBLE,'APPLICATION_OPERATION','Неизвестный этап.')
        from . import experiment_manager as E
        files['pool/'+source['data']['file']]=E.checked(root/'pool',source['data'])
        path=root/'predictions'/A.unit_key(p,source)/'result.json';v=read_unit(path)
        for name in ('result.json','commit.json',*v['files']):files[str(path.parent.relative_to(root)/name)]=path.parent/name
    args=dict(experiment_id=p['experiment_id'],run_id=p['run_id'],target=source['target'],plan_file='application-plan.json',plan_sha256=digest(p),
        files={n:n for n in files if n!='application-plan.json'},source_id=source['id'],deadline=read_json(root/'application-budget.json')['deadline'])
    return files,args


def server(ctx,operation,original):
    from .server.learning import copy_input
    from .server.qualification import require_qualification,runtime_inventory,code_identity
    from . import experiment_manager as E
    args=ctx.request['request'];require(operation in (PREDICT,ASSEMBLE) and original['source_hash']==code_identity()
        and args['plan_sha256']==digest(original) and args['run_id']==original['run_id'] and args['experiment_id']==original['experiment_id']
        and original['data_environment']==ctx.request['environment_kind'],'APPLICATION_SERVER_BINDING','Чужой plan/версия/эксперимент.')
    root=ctx.folder/'learning';root.mkdir(exist_ok=True);copy_input(ctx,args['plan_file'],root/'application-plan.json')
    for n,logical in args['files'].items():copy_input(ctx,logical,root/relative(n))
    p=A.plan(root);source=next((s for s in p['sources'] if s['id']==args['source_id']),None)
    require(source and source['target']==args['target'] and source['role']=='PROJECT' and source['reference_ready'] is False,'APPLICATION_GT_FORBIDDEN','Нужна PROJECT единица без GT.')
    snap=E.read_snapshot(root/'experiment-snapshot.json',expected_commit=p['experiment_commit'])
    require(snap['experiment_id']==p['experiment_id'] and snap['sources'].get(source['id'])==source
        and p['models'][source['target']]['row']==snap['models'].get(p['model_ids'][source['target']]),'APPLICATION_SERVER_BINDING','Не совпали каталог и actual input.')
    # Reconstruct the closed packet and reject any extra GT/history arrays.
    atomic_json(root/'application-budget.json',dict(deadline=args['deadline']))
    expected,_=packet(root,p,source,operation)
    require(set(args['files'])==set(expected)-{'application-plan.json'},'APPLICATION_SERVER_SCOPE','Неполный пакет или лишние входы.')
    profile=ctx.request['profile'];runtime=None
    require(args.get('expected_execution_profile_sha256')==digest(profile),'APPLICATION_PROFILE_CHANGED','Изменился выбранный execution profile до выполнения; новая generation обязательна.')
    if p['data_environment']=='REAL':
        receipt=require_qualification(Path(ctx.request['workspace_root']),profile,operation)
        if operation==PREDICT:
            require(receipt['schema']=='compass.learning-runtime-qualification/2','APPLICATION_QUALIFICATION','Нужен preflight новой версии.')
            runtime=runtime_inventory(profile)
    else:require(p['model_engine']=='ANALYTICAL','APPLICATION_ENVIRONMENT','SYN не подменяет CPSAM.')
    A.execute(root,runtime=runtime,execution_profile=profile if p['data_environment']=='REAL' else None,only_source=source['id'],
        prediction_only=operation==PREDICT,assembly_only=operation==ASSEMBLE,external_intent=ctx.intent,external_progress=ctx.progress,
        sidecar_python=profile.get('useg_python') if operation==ASSEMBLE else None)
    phase='PREDICTION' if operation==PREDICT else 'FINAL';branch='predictions' if operation==PREDICT else 'units'
    path=root/branch/A.unit_key(p,source)/'result.json';unit=read_unit(path)
    files=[path.parent/n for n in ('result.json','commit.json',*unit['files'])]
    return dict(operation=operation,experiment_id=p['experiment_id'],run_id=p['run_id'],plan_sha256=digest(p),target=source['target'],source_id=source['id'],
        unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),phase=phase,state=unit['state'],environment_kind=p['data_environment'],
        full_CPSAM_executed=p['model_engine']=='FULL_CPSAM' and operation==PREDICT,GT_arrays_read=0,scientific_qualification=False,output_files=[ctx.output(f) for f in files])


def connect(root,configuration):
    from .remote_client import Client
    from .remote_connection import Tunnel
    cfg=read_json(configuration);tunnel=None;url=cfg['url']
    p=A.plan(root)
    if p.get('onboarding'):
        from .experiment_onboarding_contracts import configuration as verify_configuration
        _,endpoint=verify_configuration(configuration)
        require(endpoint==p['onboarding']['endpoint'],'ONBOARDING_CONNECTION_CHANGED',
                'Этот запуск закреплён за другим сервером.')
    require(cfg['mode'] in ('SSH','LOOPBACK_TEST'),'APPLICATION_CONNECTION','Выберите сохранённый SSH профиль или явный тестовый сервер.')
    try:
        if cfg['mode']=='SSH':tunnel=Tunnel(cfg['ssh'],Path(root)/'remote-ssh.log');url=tunnel.start()
        client=Client(url,Path(cfg['token_file']).expanduser().read_text().strip(),Path(root)/'remote-client',expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'])
        client.connect()
        if cfg['mode']=='LOOPBACK_TEST':require(client.snapshot['test_server'],'TEST_SERVER_REQUIRED','Это не тестовый сервер.')
        require('EXPERIMENT_APPLICATION_V2' in client.snapshot['capabilities'] and client.expected_source==p['source_hash'],
            'APPLICATION_SERVER_VERSION','Сервер несовместим; его проекты и задания не изменены.')
        anchor=sorted(p['project_ids'])[0]
        try:project=client.request('GET','/v1/projects/'+anchor)
        except RemoteError as e:
            if e.code not in ('PROJECT_NOT_FOUND','NOT_FOUND'):raise
            marker=Path(root)/'remote-project.json'
            if not marker.exists():atomic_json(marker,dict(command_id=new_id()))
            command=read_json(marker)['command_id'];journal=client.command_path(command)
            if journal.exists():client.reconcile(command)
            client.import_project(dict(schema='compass.project-snapshot/1',project_id=anchor,title='COMPASS application '+anchor,biological_n=1,source_revision=0,records=[]),command_id=command)
            project=client.request('GET','/v1/projects/'+anchor)
        return client,project,None,tunnel
    except BaseException:
        if tunnel:tunnel.close()
        raise


def recover_submissions(root,client,p,jobs):
    """Reconcile both journals before issuing any later command."""
    by_id={s['id']:s for s in p['sources']}
    address=digest(p)
    for path in sorted((Path(root)/'remote-commands').glob('*.json')):
        label=path.stem
        saved=read_json(path)
        command=saved['command_id']
        journal=client.command_path(command)
        entry=read_json(journal) if journal.is_file() else {}
        pending=entry.get('state') in ('OUTCOME_UNKNOWN','PENDING','ABSENT')
        retained=jobs.get(label)
        if retained and not pending:
            continue
        args=saved.get('args',{})
        source=by_id.get(args.get('source_id'));op=saved.get('operation')
        require(source and op in (PREDICT,ASSEMBLE) and label==op.lower()+'-'+source['id']
                and args['plan_sha256']==address,'APPLICATION_SERVER_BINDING','Изменена сохранённая команда.')
        known=saved.get('reply')
        if pending:
            payload=entry.get('payload',{})
            require(entry.get('path')=='/v1/jobs' and payload.get('command_id')==command
                    and payload.get('operation')==op,
                'APPLICATION_SERVER_BINDING','Журнал клиента относится к другой команде.')
            answer=client.reconcile(command)
            if answer.get('found') is False:
                require(not (known or retained),'REMOTE_OUTCOME_UNKNOWN','Сервер пока не подтвердил прежнее принятое задание.')
                continue
            require(not known or known['id']==answer.get('id'),'APPLICATION_SERVER_BINDING','Изменился ID принятого задания.')
            known=answer
        elif not known and entry.get('state')=='CONFIRMED':
            known=entry['result']
        elif not known:
            reply=client.request('GET','/v1/commands/'+command)
            if not reply['found']:
                continue
            known=reply['response']
        require(known.get('id'),'APPLICATION_SERVER_BINDING','У принятой команды нет задания.')
        if retained:
            require(retained['id']==known['id'],'APPLICATION_SERVER_BINDING','Вернулся другой ID принятого задания.')
        else:
            jobs[label]=dict(id=known['id'],operation=op,source_id=source['id'],target=source['target'],received=False)
        if not saved.get('reply'):
            atomic_json(path,dict(saved,reply=known))


def accepted_output(root,p,result):
    from .learning_application_return import validate_plan_unit
    path=Path(root)/relative(result['unit_file'])
    if not (path.parent/'commit.json').is_file():
        return False
    require(file_hash(path)==result['unit_sha256'],'APPLICATION_RETURN_CHANGED','Возврат расходится с локальной квитанцией.')
    unit=read_unit(path)
    require(unit['phase']==result['phase'] and unit['state']==result['state'],
        'APPLICATION_RETURN_BINDING','Локальная единица относится к другому этапу или состоянию.')
    validate_plan_unit(p,unit,path)
    return True


def _result_binding(p,source,operation,result):
    prediction=operation==PREDICT
    branch='predictions' if prediction else 'units'
    unit_file=f'{branch}/{A.unit_key(p,source)}/result.json'
    expected=dict(operation=operation,experiment_id=p['experiment_id'],run_id=p['run_id'],
        plan_sha256=digest(p),target=source['target'],source_id=source['id'],unit_file=unit_file,
        phase='PREDICTION' if prediction else 'FINAL',environment_kind=p['data_environment'],GT_arrays_read=0)
    require(isinstance(result,dict) and all(result.get(k)==v for k,v in expected.items()),
        'APPLICATION_RETURN_BINDING','Возврат относится к другой сцене, каналу, среде или поколению.')
    valid_states=('COMPLETE',) if prediction else ('COMPLETE','PARTIAL_ASSEMBLY')
    checksum=result.get('unit_sha256')
    require(result.get('state') in valid_states and isinstance(checksum,str) and SHA.fullmatch(checksum),
        'APPLICATION_RETURN_INCOMPLETE','Нет состояния или контрольной суммы результата.')


def _result_artifacts(result):
    from .learning_application_return import MANDATORY

    directory=str(Path(result['unit_file']).parent)+'/'
    prefix='learning/'+directory
    contents={}
    records=result.get('artifacts')
    require(isinstance(records,list),'APPLICATION_RETURN_INCOMPLETE','Нет описи файлов возврата.')
    for record in records:
        require(isinstance(record,dict),'APPLICATION_RETURN_INCOMPLETE','Некорректная запись описи файлов.')
        name=record.get('name')
        require(isinstance(name,str) and name.startswith(prefix),'APPLICATION_RETURN_BINDING',
                'Артефакт относится к другому полю или этапу.')
        try:
            logical=relative(name[len('learning/'):])
        except RemoteError as error:
            raise RemoteError('APPLICATION_RETURN_BINDING','Недопустимый путь артефакта.') from error
        suffix=logical[len(directory):]
        require(suffix not in contents,'APPLICATION_RETURN_INCOMPLETE','Артефакт результата объявлен несколько раз.')
        checksum=record.get('sha256')
        size=record.get('size_bytes')
        require(isinstance(checksum,str) and SHA.fullmatch(checksum) and type(size) is int and size>=0,
            'APPLICATION_RETURN_INCOMPLETE','Нет SHA или размера возвращаемого файла.')
        contents[suffix]=dict(record,export_path=logical)
    require(MANDATORY|{'result.json','commit.json'}<=contents.keys(),'APPLICATION_RETURN_INCOMPLETE',
        'Не вернулись обязательные файлы масок, W, полей или манифестов.')
    require(contents['result.json'].get('sha256')==result['unit_sha256'],
        'APPLICATION_RETURN_CHANGED','Контрольные суммы манифеста не совпали.')
    return list(contents.values())


def _receive_error(errors):
    """The receiver cancels its siblings on error. Classify the originating error."""
    from .remote_receive import TRANSIENT
    connection=TRANSIENT|{'REMOTE_UNAVAILABLE'}
    actual={k:v for k,v in errors.items() if v.get('code')!='RECEIVE_PAUSED'}
    if not actual:
        return RemoteError('REMOTE_OUTCOME_UNKNOWN','Передача прервана. Проверенные части сохранены.',errors=errors)
    for value in actual.values():
        code=value['code']
        if code not in connection|{'EXPORT_DISK_FULL'}:
            if code in ('EXPORT_INTEGRITY','EXPORT_EXISTS_DIFFERENT','DOWNLOAD_HASH','RECEIVE_PART_IDENTITY'):
                code='APPLICATION_RETURN_CHANGED'
            elif code in ('ARTIFACT_NOT_FOUND','OBJECT_NOT_FOUND','NOT_FOUND'):
                code='APPLICATION_RETURN_INCOMPLETE'
            elif code=='DOWNLOAD_IDENTITY':
                code='APPLICATION_RETURN_BINDING'
            return RemoteError(code,value['message'],errors=errors)
    if any(v['code']=='EXPORT_DISK_FULL' for v in actual.values()):
        return RemoteError('EXPORT_DISK_FULL','Для возврата не хватает места. Проверенные части сохранены.',errors=errors)
    return RemoteError('REMOTE_OUTCOME_UNKNOWN','Связь при получении потеряна. Проверенные части сохранены.',errors=errors)


def onboarding_control(root,p,configuration):
    """An application started by M07a also obeys its current outer permission."""
    if not p.get('onboarding'):
        return 'RUN',float('inf')
    from .experiment_onboarding import authority
    from .analysis_contracts import check_binding
    auth=authority(read_json(root/'origin.json')['experiment'])
    if not auth or auth['execution']['policy_id']!=p['onboarding']['policy_id']:
        return 'PAUSE',0
    if configuration is not None:
        require(Path(configuration).resolve()==check_binding(auth['configuration']),
                'ONBOARDING_CONNECTION_CHANGED','Изменилась редакция профиля исполнения.')
    return auth['intent'],auth['execution']['deadline']


def drive(root,*,provider=None,configuration=None,poll_seconds=.25,external_intent=lambda:None):
    root=Path(root);p=A.plan(root);tunnel=None;pool=None;cancel=threading.Event();futures={}
    lock=None
    try:
        lock=(root/'owner.lock').open('a+b')
        fcntl=__import__('fcntl')
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RemoteError('APPLICATION_ALREADY_ACTIVE','Этот запуск уже обслуживается.') from error
        onboarding_control(root,p,configuration)
        if provider:client,project,chosen=provider()
        else:client,project,chosen,tunnel=connect(root,configuration)
        client.bound();require('EXPERIMENT_APPLICATION_V2' in client.snapshot['capabilities'] and client.expected_source==p['source_hash'],'APPLICATION_SERVER_VERSION','Нужен отдельный совместимый сервер D05.')
        profiles=[q for q in client.snapshot['profiles'] if q.get('qualified') and q['environment_kind']==p['data_environment']]
        gpu=[q for q in profiles if PREDICT in q.get('operations',[]) and (not chosen or q['id']==chosen['id'])]
        if p['data_environment']=='REAL':
            gpu=[q for q in gpu if q.get('device')=='cuda']
        cpu=[q for q in profiles if ASSEMBLE in q.get('operations',[]) and q.get('device')=='cpu']
        require(gpu and cpu,'APPLICATION_SERVER_RESOURCES','Нужны qualified prediction и отдельный CPU assembly профили.')
        state_path=root/'remote-application-state.json';state=read_json(state_path) if state_path.exists() else None
        previous=state['binding'].get('execution_profiles') if state else None
        require(not state or previous,'APPLICATION_PROFILE_CHANGED','Для прежнего незакреплённого профиля используйте исходную immutable-сборку.')
        sources={s['id']:s for s in p['sources']}
        choices={};pins={}
        for op,available in ((PREDICT,gpu),(ASSEMBLE,cpu)):
            choices[op]={};pins[op]={}
            for index,t in enumerate(p['targets']):
                old=previous[op][t] if previous else None
                q=next((v for v in available if v['id']==old['id']),None) if old else sorted(available,key=lambda q:q['id'])[index%len(available)]
                require(q and q.get('profile_sha256'),'APPLICATION_PROFILE_CHANGED','Исходный закреплённый профиль недоступен.')
                pin={k:q[k] for k in ('id','profile_sha256','runtime_lock_sha256','device','gpu_uuid','dtype','AMP','TF32','CPU_threads','inference_tile_batch','relative_position_backend','driver_version') if k in q}
                require(old is None or old==pin,'APPLICATION_PROFILE_CHANGED','Изменились устройство, runtime lock или условия профиля; создайте новую generation.')
                choices[op][t]=q;pins[op][t]=pin
        binding=dict(server=client.expected_server,workspace=client.expected_workspace,source=p['source_hash'],project=project['id'],application_sha256=digest(p),execution_profiles=pins)
        state=state or dict(binding=binding,jobs={});require(state['binding']==binding,'APPLICATION_SERVER_BINDING','Сверьте исходный сервер/поколение.')
        recover_submissions(root,client,p,state['jobs'])
        from .analysis_contracts import sealed
        from .xy_volume_acceptance import durable_json
        selection=sealed(dict(schema='compass.experiment-application-execution/1',application_sha256=digest(p),binding=binding))
        selection_file=root/'execution-selection.json'
        if selection_file.exists():require(read_json(selection_file)==selection,'APPLICATION_PROFILE_CHANGED','Изменён закреплённый execution binding.')
        else:durable_json(selection_file,selection)
        reuses=root/'prediction-reuse.json'
        if p.get('onboarding') and reuses.is_file():
            refs=read_json(reuses)
            for source in p['sources']:
                pin=refs.get(source['id'])
                key=A.unit_key(p,source)
                if pin and PREDICT.lower()+'-'+source['id'] not in state['jobs'] and not (
                        root/'predictions'/key/'commit.json').is_file():
                    A.reuse_prediction(root,p,source,pin,choices[PREDICT][source['target']])
        def save():atomic_json(state_path,state)

        def record_failure(item,error):
            item['failure']=error
            failures=read_json(root/'source-failures.json') if (root/'source-failures.json').exists() else {}
            failures[item['source_id']]=' · '.join((error['code'],error['message']))
            atomic_json(root/'source-failures.json',failures)
            save()

        def return_failure(item,error):
            if error.code in ('ANALYSIS_IDENTITY','EXPORT_INTEGRITY','LEARNING_RETURN_CHANGED'):
                error=RemoteError('APPLICATION_RETURN_CHANGED',str(error),**error.details)
            elif error.code in ('APPLICATION_RETURN_PATH','ANALYSIS_PATH','APPLICATION_RUNTIME_CHANGED','LEARNING_RETURN_PATH','EXPORT_PATH'):
                error=RemoteError('APPLICATION_RETURN_BINDING',str(error),**error.details)
            elif error.code=='APPLICATION_RETURN_CLOSURE':
                error=RemoteError('APPLICATION_RETURN_INCOMPLETE',str(error),**error.details)
            if error.code in ('REMOTE_OUTCOME_UNKNOWN','REMOTE_UNAVAILABLE','EXPORT_DISK_FULL'):
                save()
                A.report(root)
                raise error
            item['return_error']=error.as_dict()
            record_failure(item,item['return_error'])
        limits=(p.get('onboarding') or {}).get('resources')
        if limits:
            require('APPLICATION_CAPACITY_V1' in client.snapshot['capabilities'],'APPLICATION_CAPACITY_REQUIRED',
                    'Нужен сервер с описью свободных ресурсов.')
        # Keep one slot for the independent CHECK queue under the same owner cap.
        max_jobs=min(max(1,limits['max_jobs']-1),len(gpu)+len(cpu)) if limits else MAX_INFLIGHT
        receive_workers=limits['receive_workers'] if limits else RECEIVE_WORKERS
        capacity={}
        backlog=bool(state.get('backpressure'))
        blocked=False
        def control():
            local=read_json(root/'application-control.json')['intent']
            outer,deadline=onboarding_control(root,p,configuration)
            mode='CANCEL' if 'CANCEL' in (local,outer) else 'PAUSE' if 'PAUSE' in (local,outer) else local
            budget=read_json(root/'application-budget.json')
            return mode,budget,min(budget['deadline'],deadline)
        save()
        pool=ThreadPoolExecutor(max_workers=receive_workers)
        while True:
            intent,b,deadline=control()
            if external_intent() and intent=='RUN':A.control(root,'PAUSE');intent='PAUSE'
            paused=intent in ('PAUSE','CANCEL') or time.time()>=deadline
            rx_intent=read_json(root/'receiving-intent.json')['intent'] if (root/'receiving-intent.json').exists() else 'RUN'
            if paused or rx_intent=='PAUSE':cancel.set()
            elif not futures:cancel.clear()
            busy=0;pending_bytes=0;pending_count=0
            for label,item in list(state['jobs'].items()):
                job=client.request('GET','/v1/jobs/'+item['id']);item['server_state']=job['state']
                if job.get('progress'):atomic_json(root/'server-progress'/(label+'.json'),job['progress'])
                terminal=job['state'] in ('SUCCEEDED','FAILED','CANCELLED')
                if job['state']=='SUCCEEDED':
                    item.setdefault('completed_at',time.time())
                if not terminal:busy+=1
                if paused and (job['state'] in ('QUEUED','WAIT_RESOURCE','RUNNING','LAUNCHING') or
                               intent=='CANCEL' and job['state'] in ('PAUSED','PAUSING','INTERRUPTED')):
                    client.control(item['id'],'CANCEL' if intent=='CANCEL' else 'PAUSE')
                elif not paused and job['state'] in ('PAUSED','INTERRUPTED'):
                    original=(job.get('learning_budget') or {}).get('deadline') or read_json(root/'remote-commands'/(label+'.json'))['args']['deadline']
                    if deadline>original and b['extensions']:
                        marker=root/'remote-budget'/(item['id']+'-'+str(len(b['extensions']))+'.json')
                        if not marker.exists():atomic_json(marker,dict(command_id=new_id(),deadline=deadline,expected_deadline=original))
                        client.request('POST','/v1/jobs/'+item['id']+'/learning-budget',read_json(marker))
                    client.control(item['id'],'RESUME')
                if job['state'] in ('FAILED','CANCELLED') and not (item.get('received') or item.get('failure')):
                    record_failure(item,job.get('error') or dict(code='APPLICATION_SERVER_FAILED',message=job['state']))
                if job['state']=='SUCCEEDED' and not item.get('received') and not item.get('failure'):
                    result=job.get('result')
                    try:
                        _result_binding(p,sources[item['source_id']],item['operation'],result)
                        if item['operation']==ASSEMBLE:
                            item['computational_receipt']={k:result[k] for k in ('plan_sha256','source_id','unit_file','unit_sha256','state')}
                        if accepted_output(root,p,result):
                            item.update(received=True,transfer_complete=True)
                            save()
                            continue
                        artifacts=_result_artifacts(result)
                    except RemoteError as error:
                        return_failure(item,error)
                        continue
                    except FileNotFoundError as error:
                        return_failure(item,RemoteError('APPLICATION_RETURN_INCOMPLETE',str(error)))
                        continue
                    except ValueError as error:
                        return_failure(item,RemoteError('APPLICATION_RETURN_CHANGED',str(error)))
                        continue
                    pending_bytes+=sum(a['size_bytes'] for a in artifacts)
                    pending_count+=1
                    if label not in futures and len(futures)<receive_workers and not cancel.is_set():
                        dest=root/'returns'/label
                        # W was uploaded from this same frozen pool. Reuse its
                        # exact bytes by SHA, never infer a missing field/mask.
                        from .learning_remote import copy_verified
                        from .remote_receive import safe_path
                        source=sources[item['source_id']]
                        refs=[source['data'],*p['input_refs'][source['id']].values()]
                        try:
                            known={ref['sha256']:E.checked(root/'pool',ref) for ref in refs}
                            dest.mkdir(parents=True,exist_ok=True)
                            for artifact in artifacts:
                                cached=known.get(artifact['sha256'])
                                if cached:
                                    copy_verified(cached,safe_path(dest,artifact['export_path']))
                        except RemoteError as error:
                            return_failure(item,error)
                            continue
                        readonly=client.readonly_copy()
                        def progress(v,label=label):atomic_json(root/'receive-progress'/(label+'.json'),dict(v,at=time.time()))
                        futures[label]=(pool.submit(readonly.download_many,project['id'],artifacts,dest,workers=2,progress=progress,cancel=cancel),result,dest)
            for label,(future,result,dest) in list(futures.items()):
                if not future.done():continue
                del futures[label]
                item=state['jobs'][label]
                try:
                    received=future.result()
                    if received.get('errors') and not cancel.is_set():
                        raise _receive_error(received['errors'])
                    if received['state']!='RECEIVED':
                        continue
                    item['transfer_complete']=True
                    save()
                    A.report(root)
                    manifest=dest/relative(result['unit_file'])
                    require(file_hash(manifest)==result['unit_sha256'],'APPLICATION_RETURN_CHANGED','Изменён manifest.')
                    header=read_json(manifest)
                    require(isinstance(header,dict) and all(header.get(k)==result[k] for k in ('phase','state','target')),
                        'APPLICATION_RETURN_BINDING','Манифест и квитанция описывают разные результаты.')
                    if p['data_environment']=='REAL':
                        unit=read_unit(manifest)
                        chosen_profile=choices[PREDICT][item['target']]
                        require(all(unit['actual_runtime'].get(k)==chosen_profile[k] for k in ('gpu_uuid','runtime_lock_sha256','dtype','AMP','TF32') if k in chosen_profile),
                            'APPLICATION_RUNTIME_CHANGED','Возвращённые поля рассчитаны в другой среде.')
                    accept(root,dest,result['unit_file'],phase=result['phase'])
                except RemoteError as error:
                    return_failure(item,error)
                    continue
                except FileNotFoundError as error:
                    return_failure(item,RemoteError('APPLICATION_RETURN_INCOMPLETE',str(error)))
                    continue
                except ValueError as error:
                    return_failure(item,RemoteError('APPLICATION_RETURN_CHANGED',str(error)))
                    continue
                item['received']=True
                save()
                A.report(root)
            cause=None
            if limits:
                from .experiment_onboarding_contracts import disk_gate
                if time.time()-capacity.get('observed_at',0)>5:
                    capacity=client.request('GET','/v1/application-capacity')
                free=min(capacity['storage']['free_bytes'],shutil.disk_usage(root).free)
                backlog=pending_bytes>=limits['high_bytes'] or backlog and pending_bytes>limits['low_bytes']
                blocked,cause=disk_gate(pending_bytes,free,backlog,limits)
                state['backpressure']=backlog
                receive=[read_json(f) for f in (root/'receive-progress').glob('*.json')]
                wire=sum(v.get('bytes_per_second') or 0 for v in receive if time.time()-v['at']<3)
                left=sum(v.get('remaining_bytes',0) for v in receive if time.time()-v['at']<3)
                started=[j['submitted_at'] for j in state['jobs'].values() if j.get('submitted_at')]
                finished=[j['completed_at'] for j in state['jobs'].values() if
                          j['operation']==ASSEMBLE and j.get('completed_at')]
                eta=(max(finished)-min(started))*max(0,len(p['sources'])-len(finished))/len(finished) if (
                        started and finished and max(finished)>=min(started)) else None
                atomic_json(root/'remote-resources.json',dict(capacity=capacity,backpressure=cause,
                    pending_bytes=pending_bytes,received_bytes=sum(v.get('received_bytes',0) for v in receive),
                    unreceived_units=pending_count,receive_bytes_per_sec=wire or None,
                    receive_eta_seconds=max(left,pending_bytes)/wire if wire else None,
                    computed_units=len(finished),compute_eta_seconds=eta))
            if not paused and not blocked and rx_intent!='PAUSE' and busy<max_jobs and pending_count<p['recipe']['max_return_inflight'] and pending_bytes<p['recipe']['max_pending_bytes']:
                for s in p['sources']:
                    key=A.unit_key(p,s)
                    if (root/'units'/key/'commit.json').exists():continue
                    prediction_ready=(root/'predictions'/key/'commit.json').exists();op=ASSEMBLE if prediction_ready else PREDICT;label=op.lower()+'-'+s['id']
                    if label in state['jobs']:continue
                    files,args=packet(root,p,s,op);profile=choices[op][s['target']];args['expected_execution_profile_sha256']=profile['profile_sha256']
                    if limits:
                        voxel_bytes=__import__('math').prod(s['geometry']['shape_zyx'])*48
                        unique={file_hash(path):path.stat().st_size for path in set(files.values())}
                        staging=sum(j.get('reservation_bytes',0) for j in state['jobs'].values()
                                    if j.get('server_state') not in ('SUCCEEDED','FAILED','CANCELLED'))
                        needed=sum(unique.values())+voxel_bytes
                        if min(capacity['storage']['free_bytes'],shutil.disk_usage(root).free)<limits['reserve_bytes']+staging+needed:
                            value=read_json(root/'remote-resources.json')
                            atomic_json(root/'remote-resources.json',dict(value,backpressure='WAIT_DISK_RESERVE',
                                next_bytes=needed,staging_reserve_bytes=staging))
                            break
                    def uploading(done,total,name):
                        intent,_,deadline=control()
                        if external_intent() and intent=='RUN':A.control(root,'PAUSE');intent='PAUSE'
                        if intent in ('PAUSE','CANCEL') or time.time()>=deadline:
                            raise Boundary('UPLOAD_PAUSED')
                        if (root/'receiving-intent.json').exists() and read_json(root/'receiving-intent.json')['intent']=='PAUSE':raise Boundary('RECEIVE_PAUSED')
                        atomic_json(root/'upload-progress.json',dict(at=time.time(),label=label,file=name,received_bytes=done,known_bytes=total))
                    try:reply=submit(client,project,profile,root,label,op,files,args,progress=uploading)
                    except Boundary:break # Poll/control existing jobs; the same upload/command resumes.
                    state['jobs'][label]=dict(id=reply['id'],operation=op,source_id=s['id'],target=s['target'],
                        received=False,reservation_bytes=needed if limits else 0,submitted_at=time.time());save();busy+=1
                    if busy>=max_jobs:break
            save();r=A.report(root);atomic_json(root/'status.json',dict(state='RUNNING' if busy or futures else 'WAIT_RECEIVE',phase='PROJECT',models=len(p['models']),total=len(p['models'])))
            if paused:
                if futures:time.sleep(poll_seconds);continue
                states=[j.get('server_state') for j in state['jobs'].values()]
                terminal=('SUCCEEDED','FAILED','CANCELLED') if intent=='CANCEL' else ('SUCCEEDED','FAILED','CANCELLED','PAUSED','INTERRUPTED')
                if any(x not in terminal for x in states):time.sleep(poll_seconds);continue
                end='CANCELLED' if intent=='CANCEL' else 'PAUSED_LIMIT' if time.time()>=deadline else 'PAUSED';break
            unfinished=[s for s in p['sources'] if not (root/'units'/A.unit_key(p,s)/'commit.json').exists()
                and not any(j.get('failure') and j['source_id']==s['id'] for j in state['jobs'].values())]
            if not unfinished and not busy and not futures:end='COMPLETE' if r['analysis_inputs_complete'] else 'PARTIAL';break
            time.sleep(poll_seconds)
        atomic_json(root/'status.json',dict(state='VERIFYING' if end=='COMPLETE' else end,phase='PROJECT',models=len(p['models']),total=len(p['models'])))
        if end=='COMPLETE':
            def boundary():
                intent,_,deadline=control()
                if intent=='CANCEL':raise Boundary('CANCELLED')
                if intent=='PAUSE' or external_intent():raise Boundary('PAUSED')
                if time.time()>=deadline:raise Boundary('PAUSED_LIMIT')
            try:verify_all(root,ack=True,boundary=boundary,progress=lambda **kw:atomic_json(root/'application-progress.json',dict(at=time.time(),**kw)))
            except Boundary as error:end=error.state
            if end=='COMPLETE' and limits:
                summary=read_json(root/'remote-resources.json')
                atomic_json(root/'remote-resources.json',dict(summary,backpressure=None,pending_bytes=0,
                    unreceived_units=0,receive_bytes_per_sec=None,receive_eta_seconds=0,
                    computed_units=len(p['sources']),compute_eta_seconds=0))
        atomic_json(root/'status.json',dict(state=end,phase='PROJECT',models=len(p['models']),total=len(p['models'])))
        return state
    finally:
        cancel.set()
        if pool:pool.shutdown(wait=True,cancel_futures=True)
        if lock:lock.close()
        if tunnel:tunnel.close()


MAX_INFLIGHT=2
RECEIVE_WORKERS=2
