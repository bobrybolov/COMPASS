"""XY per-target batches and resumable verified model→CHECK return workflow."""
import shutil,time
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,digest,fields,relative,new_id,sha256
from .xy_protocol import FIXED,ADAPTIVE,CHECK,OPERATIONS,targets

MODEL_FILES=('plan.json','selection.json','model_manifest.json','last_model.pt','training-report.json')

def require_binding(provider,root):
    client,project,profile=provider;root=Path(root);binding=read_json(root/'remote.json');plan=read_json(root/'launch-plan.json')
    require(binding['server_id']==client.expected_server and binding['workspace_id']==client.expected_workspace
        and binding['source_hash']==client.expected_source and binding['project_id']==project['id']==plan['project_id']
        and binding['profile_id']==profile['id'],'XY_REMOTE_BINDING','Подключите исходный сервер, проект и профиль задания. Intent не изменён.')
    return binding

def observe(provider,root,*,batch_id=None):
    """Metadata stays live during RX pause; each target keeps its own actual facts."""
    client,project,profile=provider;root=Path(root);binding=require_binding(provider,root)
    check_counts=dict(completed=0,total=0);ids=[batch_id] if batch_id else [binding['training_batch']];chosen=batch_id or binding['training_batch']
    if batch_id is None:
        for marker in sorted((root/'remote-intents').glob('check-*.json')):
            intent=read_json(marker)
            if not intent.get('reply'):continue
            id_=intent['reply']['id'];summary=client.request('GET','/v2/batches/'+id_+'?view=summary');ids.append(id_)
            check_counts['completed']+=summary['progress']['completed'];check_counts['total']+=summary['progress']['total']
            if summary['state'] not in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED'):chosen=id_
    snapshots={id_:client.operation_progress(dict(id=id_,kind='BATCH')) for id_ in ids}
    check_path=root/'check-progress.json';check_rows=read_json(check_path) if check_path.exists() else {}
    for value in snapshots.values():
        if value['operation']==CHECK:
            for row in value['rows']:
                if not row.get('target') or not row.get('scene'):continue
                key='FT|'+row['target']+'|'+row['scene']
                if check_rows.get(key,{}).get('observed_at',0)>value['observed_at']:continue
                check_rows[key]=dict(row,variant='FT',observed_at=value['observed_at'])
        if value['operation'] not in (FIXED,ADAPTIVE):continue
        for row in value['rows']:
            target=row.get('target')
            if target not in read_json(root/'launch-plan.json')['targets']:continue
            path=root/'targets'/target/'progress.json';old=read_json(path) if path.exists() else {}
            if old.get('observed_at',0)>value['observed_at']:continue
            record=dict(row,completed=row.get('done'),sections_per_epoch=18 if row.get('fold')=='FINAL' else 9 if row.get('fold') in ('A_to_B','B_to_A') else None,observed_at=value['observed_at'])
            atomic_json(path,record)
    atomic_json(check_path,check_rows)
    snapshot=snapshots[chosen];snapshot['xy_CHECK_server']=check_counts
    snapshot['xy_all_rows']=[dict(row,operation=value['operation']) for value in snapshots.values() for row in value['rows']]
    atomic_json(root/'processing.json',snapshot)
    rows=[r for r in snapshot['rows'] if r.get('update') is not None or r.get('done') is not None]
    rows.sort(key=lambda r:r['state'] not in ('RUNNING','LAUNCHING','PAUSED','PAUSING'))
    if rows:
        r=rows[0];atomic_json(root/'progress.json',dict(stage=r['stage'],target=r['target'],fold=r.get('fold'),update=r.get('update'),completed=r.get('done'),total=r.get('total') or 1,
            committed=r.get('committed'),lr=r.get('lr'),sections_per_epoch=18 if r.get('fold')=='FINAL' else 9 if r.get('fold') in ('A_to_B','B_to_A') else None,observed_at=snapshot['observed_at']))
    return snapshot

def terminal_receive(receipt):
    return (receipt['server_state'] in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED') and receipt['state']=='RECEIVED'
        and not receipt.get('pass_yielded',False) and receipt['received_units']==receipt['server_ready_units']
        and (receipt['server_state']!='SUCCEEDED' or receipt['received_units']==receipt['expected_units']))

def validate_unit_request(operation,args,environment):
    require(operation in OPERATIONS and environment in ('REAL','SYNTHETIC'),'XY_OPERATION','Неизвестная XY операция.')
    required=('project_id','targets','seed','source_ids','training_input_sha256')
    required+=('model_files','model_mode','check_source_id') if operation==CHECK else ()
    required+=('input_manifest','base_checkpoint') if environment=='REAL' else ()
    fields(args,required,('target','fixture_delay','fixture_no_gain'))
    selected=targets(args['targets']);require(args['targets']==selected and type(args['seed']) is int and 0<=args['seed']<2**31-4096,'XY_OPTIONS','Неверный XY seed/targets.')
    sha256(args['training_input_sha256']);source_ids=args['source_ids']
    require(isinstance(source_ids,list) and len(source_ids)==(4 if operation==CHECK else 2) and len(set(source_ids))==len(source_ids)
        and all(isinstance(v,str) and v and '/' not in v for v in source_ids),'XY_ROSTER','Нужен полный frozen TRAIN/CHECK roster.')
    if 'target' in args:require(args['target'] in selected,'XY_TARGETS','Чужой unit target.')
    if environment=='REAL':
        require('fixture_delay' not in args and 'fixture_no_gain' not in args,'XY_FIXTURE','SYN параметры запрещены на реальных данных.')
        relative(args['input_manifest']);relative(args['base_checkpoint'])
    else:
        require(type(args.get('fixture_delay',0.)) in (int,float) and 0<=args.get('fixture_delay',0.)<=.1
            and type(args.get('fixture_no_gain',False)) is bool,'XY_FIXTURE','Неверная SYN fixture.')
    if operation==CHECK:
        require(args['model_mode'] in (FIXED,ADAPTIVE) and args['check_source_id'] in source_ids
            and set(args['model_files'])==set(MODEL_FILES),'XY_CHECK_MODEL','Нужен полный immutable final model/evidence bundle.')
        for name in args['model_files'].values():relative(name)
    return args

def expand_requests(operation,request,environment,files):
    # CHECK inputs declare the complete roster; expand one target×source per unit.
    if operation==CHECK:
        provisional=dict(request,check_source_id=request['source_ids'][0]);validate_unit_request(operation,provisional,environment)
    else:validate_unit_request(operation,request,environment)
    if environment=='REAL':require(request['input_manifest'] in files and request['base_checkpoint'] in files,'XY_CLOSURE','Нет frozen input/base.')
    if operation==CHECK:require(all(v in files for v in request['model_files'].values()),'XY_CLOSURE','Нет model evidence в closure.')
    rows=[]
    for target in request['targets']:
        for source in request['source_ids'] if operation==CHECK else [None]:
            row=dict(request,target=target)
            if source is not None:row['check_source_id']=source
            validate_unit_request(operation,row,environment);rows.append(row)
    return rows

def _files(path,prefix):
    from .xy_data import validate
    path=Path(path);role='TRAIN' if prefix=='xy-train' else 'CHECK';v=validate(path,role,require_scope=True)
    files={prefix+'/input.json':path}
    for d in v['files'].values():files[prefix+'/'+d['file']]=path.parent/d['file']
    return files,v

def _submit(client,project,profile,root,label,operation,files,request):
    from .remote_inputs import input_snapshot_hash
    marker=root/'remote-intents'/(label+'.json');plan=read_json(root/'launch-plan.json')
    signature=digest(dict(operation=operation,files={k:file_hash(v) for k,v in files.items()},request=request,profile=profile['id']))
    if marker.exists():
        intent=read_json(marker);require(intent['signature']==signature,'XY_REMOTE_CHANGED','Изменились входы исходной отправки.')
        if intent.get('reply'):return intent['reply']
    else:
        intent=dict(signature=signature,command_id=new_id(),operation=operation);atomic_json(marker,intent)
    saved_command=client.command_path(intent['command_id'])
    if saved_command.exists():
        saved=read_json(saved_command)
        if saved['state'] in ('PENDING','OUTCOME_UNKNOWN'):
            reply=client.reconcile(intent['command_id'])
            if reply.get('found') is not False:
                atomic_json(marker,dict(intent,reply=reply));return reply
        if saved.get('state')=='CONFIRMED':
            reply=saved['result'];atomic_json(marker,dict(intent,reply=reply));return reply
        # A confirmed absent command is replayed with its exact original bytes.
        if read_json(saved_command)['state']=='ABSENT':
            reply=client.command(saved['path'],saved['payload'],project_scope=project['id'])
            atomic_json(marker,dict(intent,reply=reply));return reply
    payload=client.upload_inputs(project['id'],files,request)
    latest=client.request('GET','/v1/projects/'+project['id'])
    require(input_snapshot_hash(latest['snapshot'])==input_snapshot_hash(project['snapshot']),'XY_PROJECT_CHANGED','Состав проекта изменился при передаче.')
    reply=client.create_batch(project['id'],operation,[profile['id']],payload,revision=latest['revision'],wall_seconds=plan['maximum_wall_seconds'],
        environment_kind=plan['environment_kind'],command_id=intent['command_id'],unit_batch_size=1,
        expected_input_sha256=input_snapshot_hash(project['snapshot']))
    atomic_json(marker,dict(intent,reply=reply));return reply

def submit_workflow(client,project,profile,root):
    root=Path(root);plan=read_json(root/'launch-plan.json');client.bound()
    require(plan['source_hash']==client.expected_source,'XY_SOURCE_CHANGED','Для нового XY запуска нужны одинаковые сборки клиента и сервера. Исходные задания продолжают работать в своей версии.')
    require(plan['project_id']==project['id'] and profile['environment_kind']==plan['environment_kind'],'XY_REMOTE_PROJECT','Другой проект/тип данных.')
    require('XY_TRAIN_CHECK_V1' in client.snapshot.get('capabilities',[]) and plan['mode'] in profile.get('operations',[]),'XY_CAPABILITY','Сервер не поддерживает этот XY режим.')
    if plan['auto_check']:require(CHECK in profile.get('operations',[]),'XY_CAPABILITY','Нет квалификации XY CHECK.')
    if plan['environment_kind']=='REAL':
        files,value=_files(plan['input_manifest'],'xy-train');files['weights/cpsam_v2']=Path(plan['base_checkpoint']);ids=[s['scene_key'] for s in value['sources']]
        from .xy_data import scope_from_project
        require(value['project_binding']==scope_from_project(project['snapshot'],plan['targets'],'TRAIN'),'XY_PROJECT_BINDING','Серверный проект имеет другую frozen TRAIN выборку.')
    else:files={};ids=['SYNTH_XY_A','SYNTH_XY_B']
    args=dict(project_id=project['id'],targets=plan['targets'],seed=plan['seed'],source_ids=ids,training_input_sha256=plan['input_sha256'])
    if plan['environment_kind']=='REAL':args.update(input_manifest='xy-train/input.json',base_checkpoint='weights/cpsam_v2')
    else:args.update(fixture_delay=plan['fixture_delay'],fixture_no_gain=plan['no_gain'])
    batch=_submit(client,project,profile,root,'train',plan['mode'],files,args)
    binding=dict(server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,
                 project_id=project['id'],profile_id=profile['id'],training_batch=batch['id'])
    p=root/'remote.json'
    if p.exists():require(read_json(p)==binding,'XY_REMOTE_BINDING','Исходная XY очередь другая.')
    else:atomic_json(p,binding)
    if not (root/'receiving-intent.json').exists():atomic_json(root/'receiving-intent.json',dict(intent='RUN'))
    atomic_json(root/'status.json',dict(state='RUNNING',execution='SERVER',models=0,total=len(plan['targets']),completed_CHECK=0,expected_CHECK=4*len(plan['targets'])))
    return batch

def _copy(source,target):
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.exists():require(file_hash(target)==file_hash(source),'XY_RETURN_CHANGED','На месте приёма другая версия.');return
    temp=target.with_name('.'+target.name+'.receiving');shutil.copy2(source,temp)
    require(file_hash(temp)==file_hash(source),'XY_RETURN_CHANGED','Изменился файл приёма.');temp.replace(target)

def accept_training(root):
    from .xy_models import accept,collection
    root=Path(root);plan=read_json(root/'launch-plan.json');received=root/'returns/train';changed=[]
    for report in received.glob('units/*/xy/targets/*/training-report.json'):
        value=read_json(report);target=value['target'];require(target in plan['targets'] and value['mode']==plan['mode'],'XY_RETURN_TARGET','Чужой target/режим.')
        src=report.parent
        if value['model']:
            if not all((src/n).exists() for n in MODEL_FILES):continue
            accept(src,target=target,mode=plan['mode'],input_sha256=plan['input_sha256'],environment=plan['environment_kind'])
        elif value['state']!='NO_INNER_GAIN':continue
        dest=root/'targets'/target;new=not (dest/'training-report.json').exists()
        for name in MODEL_FILES:
            if (src/name).exists():_copy(src/name,dest/name)
        if new:changed.append(target)
    return collection(root,plan),changed

def submit_CHECK(client,project,profile,root,target):
    from .xy_models import validate_collection
    root=Path(root);plan=read_json(root/'launch-plan.json');models=validate_collection(root/'model-collection.json',project_id=project['id'],environment=plan['environment_kind'])
    require(target in models['models'],'XY_MODEL_REQUIRED','Канал ещё не принят.');entry=models['models'][target]
    if plan['environment_kind']=='REAL':
        require(plan['check_input'],'XY_CHECK_REQUIRED','Нет frozen CHECK.');files,v=_files(plan['check_input'],'xy-check');files['weights/cpsam_v2']=Path(plan['base_checkpoint']);ids=[s['scene_key'] for s in v['sources']]
    else:files={};ids=['SYNTH_XY_CHECK_'+str(i) for i in range(4)]
    model_files={}
    for name in MODEL_FILES:
        logical='models/'+target+'/'+name;files[logical]=root/'targets'/target/name;model_files[name]=logical
    request=dict(project_id=project['id'],targets=[target],seed=plan['seed'],source_ids=ids,training_input_sha256=plan['input_sha256'],model_files=model_files,model_mode=plan['mode'])
    if plan['environment_kind']=='REAL':request.update(input_manifest='xy-check/input.json',base_checkpoint='weights/cpsam_v2')
    return _submit(client,project,profile,root,'check-'+target,CHECK,files,request)

def accept_checks(root,target):
    from .core import MODEL_SHA256
    from .xy_protocol import PROFILE
    root=Path(root);plan=read_json(root/'launch-plan.json');models=read_json(root/'model-collection.json');weight=models['models'][target]['checkpoint_sha256']
    incoming=root/'returns'/('check-'+target)
    paths=list(incoming.glob('units/*/xy/checks/*/*/result.json'))+list(incoming.glob('units/*/xy/controls/base/*/*/result.json'))
    for p in paths:
        if not (p.parent/'result-commit.json').exists():continue
        from .xy_check import checked_unit
        # Wait for the complete hash-verified file set before checking its commit.
        provisional=read_json(p)
        if any(not (p.parent/relative(n)).exists() for n in provisional['files']):continue
        checked_unit(p)
        row=read_json(p);variant=row.get('variant');expected_weight=weight if variant=='FT' else MODEL_SHA256
        require(variant in ('FT','BASE') and row['binding']['variant']==variant and row['binding']['weights']==expected_weight,
            'XY_RETURN_BINDING','CHECK получил другие веса/вариант.')
        require(row['target']==target and row['mode']==plan['mode']
            and row['binding']['project_id']==plan['project_id'] and row['environment_kind']==plan['environment_kind']
            and row['binding']['profile_sha256']==digest(PROFILE) and row['binding']['source_hash']==plan['source_hash']
            and row['binding']['check_sha256']==plan.get('check_sha256'),
            'XY_RETURN_BINDING','CHECK другого проекта/модели/режима.')
        expected=[s['scene_key'] for s in read_json(plan['check_input'])['sources']] if plan['environment_kind']=='REAL' else ['SYNTH_XY_CHECK_'+str(i) for i in range(4)]
        require(row['scene_id'] in expected,'XY_RETURN_BINDING','Чужой CHECK стек.')
        for n,h in row['files'].items():
            q=p.parent/relative(n)
            if not q.exists():break
            require(file_hash(q)==h,'XY_RETURN_CHANGED','Повреждён CHECK файл.')
        else:
            destination=(root/'checks'/target/row['scene_id']) if row.get('variant','FT')=='FT' else root/'controls/base'/target/row['scene_id']
            for q in p.parent.rglob('*'):
                if q.is_file():_copy(q,destination/q.relative_to(p.parent))

def watch(provider,root,*,cancel=None):
    from .xy_check import report_all
    client,project,profile=provider;root=Path(root);plan=read_json(root/'launch-plan.json');remote=require_binding(provider,root)
    train_terminal=False;check_done=set();remote_errors=[];poll={'id':remote['training_batch'],'at':0.}
    def progress(value):
        atomic_json(root/'transfer.json',dict(at=time.time(),**value))
        if time.monotonic()-poll['at']>=1:
            observe(provider,root,batch_id=poll['id']);poll['at']=time.monotonic()
    while True:
        if cancel is not None and cancel.is_set():return
        if read_json(root/'control.json')['intent']!='RUN':return sync_control(provider,root)
        if read_json(root/'receiving-intent.json')['intent']!='RUN':return
        if not train_terminal:
            poll['id']=remote['training_batch']
            receipt=client.receive_batch(remote['training_batch'],root/'returns/train',workers=4,profile='RESULTS',watch=True,progress=progress,cancel=cancel,slice_seconds=4)
            require(not receipt.get('transfer',{}).get('errors'),'XY_RECEIVE_FAILED','Не удалось проверить полученные модели.',errors=receipt.get('transfer',{}).get('errors'))
            models,_=accept_training(root)
            train_terminal=terminal_receive(receipt)
            remote_errors=[u.get('error') for u in receipt['units'] if u.get('error')]
            if train_terminal:atomic_json(root/'training-server-terminal.json',client.request('GET','/v2/batches/'+remote['training_batch']))
        else:models,_=accept_training(root)
        if read_json(root/'control.json')['auto_check']:
            for target in models['models']:
                submit_CHECK(client,project,profile,root,target)
        pending=[]
        for target in plan['targets']:
            marker=root/'remote-intents'/('check-'+target+'.json')
            if marker.exists() and target not in check_done:
                id_=read_json(marker)['reply']['id'];poll['id']=id_;receipt=client.receive_batch(id_,root/'returns'/('check-'+target),workers=4,profile='RESULTS',watch=True,progress=progress,cancel=cancel,slice_seconds=4)
                require(not receipt.get('transfer',{}).get('errors'),'XY_RECEIVE_FAILED','Не удалось проверить полученные CHECK файлы.',errors=receipt.get('transfer',{}).get('errors'))
                remote_errors.extend(u.get('error') for u in receipt['units'] if u.get('error') and u.get('error') not in remote_errors)
                accept_checks(root,target)
                if terminal_receive(receipt):check_done.add(target)
                else:pending.append(target)
        report=report_all(root,plan)
        complete=train_terminal and not pending
        failed=complete and (set(models['outcomes'])!=set(plan['targets']) or bool(remote_errors)
            or (read_json(root/'control.json')['auto_check'] and report['completed_units']!=4*len(models['models'])))
        state=dict(state=('PARTIAL' if models['models'] else 'FAILED') if failed else 'COMPLETE' if complete else 'RUNNING',execution='SERVER',models=len(models['models']),total=len(plan['targets']),completed_CHECK=report['completed_units'],expected_CHECK=report['expected_units'],outcomes=models['outcomes'])
        if remote_errors:state['error']=remote_errors
        atomic_json(root/'status.json',state)
        if train_terminal and not pending:return state
        time.sleep(.2)

def request_control(provider,root,intent):
    from .xy_local import control
    client,project,profile=provider;root=Path(root);binding=require_binding(provider,root);control(root,intent)
    ids=[binding['training_batch']]
    ids.extend(read_json(p)['reply']['id'] for p in (root/'remote-intents').glob('check-*.json') if read_json(p).get('reply'))
    for id_ in ids:
        job=client.request('GET','/v2/batches/'+id_+'?view=summary')
        if job['state'] not in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED'):client.batch_control(id_,intent)
    return sync_control(provider,root)

def sync_control(provider,root):
    client,project,profile=provider;root=Path(root);require_binding(provider,root);intent=read_json(root/'control.json')['intent']
    require(intent in ('PAUSE','CANCEL'),'XY_INTENT','Ожидается подтверждение паузы/отмены.')
    ids=[read_json(root/'remote.json')['training_batch']]
    ids.extend(read_json(p)['reply']['id'] for p in (root/'remote-intents').glob('check-*.json') if read_json(p).get('reply'))
    states=[client.request('GET','/v2/batches/'+id_+'?view=summary')['state'] for id_ in ids]
    terminal={'SUCCEEDED','PARTIAL','FAILED','CANCELLED'}|({'PAUSED'} if intent=='PAUSE' else set())
    done=all(s in terminal for s in states);state=read_json(root/'status.json')
    observe(provider,root)
    state.update(state=('PAUSED' if intent=='PAUSE' else 'CANCELLED') if done else 'PAUSING' if intent=='PAUSE' else 'CANCELLING',server_states=states)
    atomic_json(root/'status.json',state);return state

def resume_workflow(provider,root,*,check_only=False):
    from .xy_local import control
    client,project,profile=provider;root=Path(root);require_binding(provider,root);control(root,'RUN',auto_check=True if check_only else None)
    ids=[read_json(root/'remote.json')['training_batch']]
    ids.extend(read_json(p)['reply']['id'] for p in (root/'remote-intents').glob('check-*.json') if read_json(p).get('reply'))
    for id_ in ids:
        job=client.request('GET','/v2/batches/'+id_+'?view=summary')
        if job['state'] in ('PAUSED','PAUSING','FAILED'):client.batch_control(id_,'RESUME',wall_seconds=read_json(root/'launch-plan.json')['maximum_wall_seconds'])
    if check_only:
        from .xy_models import validate_collection
        models=validate_collection(root/'model-collection.json',project_id=project['id'],environment=read_json(root/'launch-plan.json')['environment_kind'])
        for target in models['models']:submit_CHECK(client,project,profile,root,target)
    state=read_json(root/'status.json');state.update(state='RUNNING');atomic_json(root/'status.json',state)
    return True
