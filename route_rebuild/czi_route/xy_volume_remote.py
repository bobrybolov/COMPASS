"""Scoped CPU operations on the existing fenced queue and parallel receiver."""
import shutil,threading,time
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,fields,relative,digest,new_id
from . import xy_volume_workflow as W,xy_volume_runtime as R,xy_volume_input as I

OPERATIONS=('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD','ASSEMBLE_XY_3D','EVALUATE_XY_3D','PREDICT_XY_FOR_ASSEMBLY')
CPU_OPERATIONS=OPERATIONS[:-1]

def expand(operation,request,environment,files):
    fields(request,('project_id','units'));require(operation in OPERATIONS and request['units'],'XV_REMOTE_SCOPE','Нужна непустая typed CPU очередь.')
    out=[]
    for row in request['units']:
        fields(row,('project_id','scene_id','target','task'),('blockers',))
        require(row['project_id']==request['project_id'],'XV_PROJECT_BINDING','Чужой проект в CPU queue.');task=row['task']
        if row.get('blockers'):out.append(row);continue
        if operation=='ASSEMBLE_XY_3D':fields(task,('input','profile'))
        elif operation=='EVALUATE_XY_3D':fields(task,('unit','GT'))
        elif operation in ('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD'):
            fields(task,('inputs','GT','method') if operation=='CALIBRATE_XY_3D_PROFILE' else ('inputs','GT','policy_sha256'));require(len(task['inputs'])==len(task['GT'])==2,'XV_TRAIN_PAIR','Нужны два TRAIN.')
            if operation=='SELECT_XY_3D_METHOD':
                from .xy_volume_selection import POLICY_SHA
                require(task['policy_sha256']==POLICY_SHA,'XV_AUTO_POLICY_CHANGED','Другой рецепт межметодного выбора.')
        else:fields(task,('image','weights'),('model_folder','reuse_input'))
        def visit(value):
            if isinstance(value,str) and value in files:relative(value)
            elif isinstance(value,list):
                for x in value:visit(x)
        visit(task)
        required=([task['input'],task['profile']] if operation=='ASSEMBLE_XY_3D' else [task['unit'],task['GT']] if operation=='EVALUATE_XY_3D' else task['inputs']+task['GT'] if operation in ('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD') else [task['image'],task['weights']])
        require(all(relative(p) in files for p in required),'XV_REMOTE_CLOSURE','Нет frozen файлов операции.')
        out.append(row)
    return out

def check_project(operation,request,snapshot,objects=None):
    require(request['project_id']==snapshot['project_id'],'XV_PROJECT_BINDING','CPU job другого проекта.')
    registered={r['id'] for r in snapshot.get('records',[]) if r['kind']=='scene'}
    if operation not in ('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD'):require(all(r['scene_id'] in registered for r in request['units']),'XV_REMOTE_SCENE','Чужая сцена в CPU задании.')
    sample=next((r['value'] for r in snapshot.get('records',[]) if r['kind']=='sample' and r['id']=='current'),{})
    train={s['scene_key'] for s in sample.get('selected',[]) if s['role'] in ('TRAIN','TRAIN_DEVELOPMENT')}
    references={(r['value'].get('scene_key'),r['value'].get('target')):r['value'].get('owner_snapshot',{}) for r in snapshot.get('records',[]) if r['kind']=='annotation_task'}
    if objects:
        for row in request['units']:
            if row.get('blockers'):continue
            task=row['task']
            if operation in ('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD'):
                sources=[read_json(objects(p)) for p in task['inputs']]
                require(len(train)==2 and {s['scene_id'] for s in sources}==train and all(s['role']=='TRAIN' and s['project_id']==snapshot['project_id'] and s['target']==row['target'] for s in sources),'CHECK_CALIBRATION_FORBIDDEN','Calibration требует текущие два TRAIN проекта.')
                for s,gt_path in zip(sources,task['GT']):
                    current=references.get((s['scene_id'],row['target']),{})
                    gt=read_json(objects(gt_path));require(current.get('snapshot',{}).get('sha256')==gt.get('authority',{}).get('source_sha256'),'XV_TRAIN_REFERENCE','GT не соответствует текущему TRAIN snapshot.')
            elif operation=='ASSEMBLE_XY_3D':
                profile=read_json(objects(task['profile']));c=profile.get('calibration')
                require(c and set(c['sources'])==train,'BLOCKED_ASSEMBLY_PROFILE','Профиль не от текущих двух TRAIN.')
                for s in c['source_bindings']:
                    current=references.get((s['scene_id'],row['target']),{})
                    require(current.get('snapshot',{}).get('sha256')==s['GT_snapshot_sha256'],'STALE_TRAIN_ASSEMBLY_PROFILE','Изменён текущий TRAIN snapshot.')
            elif operation=='PREDICT_XY_FOR_ASSEMBLY':
                image=read_json(objects(task['image']));require(image['scene_id']==row['scene_id'] and image['target']==row['target'] and image['project_id']==snapshot['project_id'],'XV_REMOTE_IMAGE','Изображение не соответствует frozen unit.')

def files_for(root,rows,*,context=None):
    from .xy_volume_execution_context import files_for as prepare_files
    return prepare_files(root,rows,context=context)

def binding(provider,root,*,context=None):
    require(provider and len(provider)==3,'XV_REMOTE_REQUIRED','Выберите подключённый сервер, проект и CPU профиль.');client,project,profile=provider
    if context:context.validate(root);p=context.plan
    else:p=W.plan(root)
    require(client.expected_source==__import__('czi_route.server.qualification',fromlist=['code_identity']).code_identity() and project['id']==p['project_id'] and profile['environment_kind']==p['environment_kind'],'XV_REMOTE_BINDING','Нужна та же версия сервера и исходный проект. Работающие старые задания не изменены.')
    require('XY_VOLUME_CPU_V1' in client.snapshot.get('capabilities',[]) and 'ASSEMBLE_XY_3D' in profile.get('operations',[]),'XV_REMOTE_CAPABILITY','Выбранный профиль не поддерживает новую CPU сборку.')
    b=dict(server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,project_id=project['id'],profile_id=profile['id'],boot_id=client.snapshot.get('boot_id'),profile_sha256=digest(profile))
    path=Path(root)/'remote-binding.json'
    if path.exists():require(read_json(path)==b,'XV_REMOTE_BINDING','Исходный server/workspace/profile изменился; intent не передан.')
    else:atomic_json(path,b)
    return client,project,profile

def accept_received(root,receipt,received=None,*,unit_keys=None,context=None,defer=False):
    # CHECK's evaluation publication retains the established immediate path.
    if context is not None and not any(r.get('GT') for r in context.rows):
        from .xy_volume_acceptance import prepare_received,publish_prepared,pending
        accepted=0
        for offset in range(0,len(receipt['units']),16):
            part=dict(receipt,units=receipt['units'][offset:offset+16])
            prepare_received(root,part,received,context=context,unit_keys=unit_keys)
            if not defer:publish_prepared(root,context=context,force=True)
            accepted+=sum(bool(r['received']) for r in part['units'])
        return accepted
    root=Path(root);p=W.plan(root);received=Path(received) if received else root/'returns';accepted=0
    ordered=[next(row for row in p['units'] if row['key']==key) for key in unit_keys] if unit_keys else p['units']
    for r in receipt['units']:
        if not r['received']:
            if r['server_state'] in ('FAILED','BLOCKED','CANCELLED'):
                require(0<=r['ordinal']<len(ordered),'XV_RETURN_BINDING','Чужая позиция ошибки unit.');row=ordered[r['ordinal']]
                require(row['scene_id']==r['scene_id'] and row['target']==r['target'],'XV_RETURN_BINDING','Ошибка относится к другой сцене/каналу.')
                error=r.get('error');error=error if isinstance(error,dict) else dict(message=str(error));value=dict(code=error.get('code','REMOTE_'+r['server_state']),message=error.get('message',str(error)),state=r['server_state']);path=root/'errors'/(row['key']+'.json')
                if not path.exists() or read_json(path)!=value:W.publish_change(root,lambda:atomic_json(path,value))
            continue
        artifacts={Path(a['export_path']).name:a for a in r['requested']};u=artifacts.get('unit.json')
        if not u:continue
        from .remote_receive import safe_path
        path=safe_path(received,u['export_path']);unit=R.read(path)
        require(0<=r['ordinal']<len(ordered),'XV_RETURN_BINDING','Чужая позиция принятого объёма.')
        row=ordered[r['ordinal']];W.unit_binding(p,row,unit)
        dest=root/'units'/row['key']
        if (dest/'commit.json').exists():
            require(file_hash(dest/'unit.json')==file_hash(path),'XV_RETURN_CHANGED','В generation уже принят другой unit.')
            if (root/'errors'/(row['key']+'.json')).exists():W.publish_change(root,lambda:W.clear_error(root,row['key']))
            pointer=dest/'evaluation-pointer.json'
            if not row.get('GT') or unit['state']!='COMPLETE':accepted+=1;continue
            if pointer.exists():
                ep=read_json(pointer);e=read_json(R.checked(root,ep['file'],ep['sha256']))
                require(e['binding']==dict(unit_sha256=file_hash(path),GT_sha256=row['GT_sha256']),'XV_RETURN_CHANGED','Оценка относится к другой unit/GT.')
                accepted+=1;continue
        if not (dest/'commit.json').exists():
            def copy():
                dest.mkdir(parents=True,exist_ok=True)
                for n in (*unit['files'],'unit.json','commit.json'):
                    src=path.parent/relative(n);target=dest/n;target.parent.mkdir(parents=True,exist_ok=True)
                    if target.exists():require(file_hash(target)==file_hash(src),'XV_RETURN_CHANGED','В локальной generation другой файл.')
                    else:shutil.copy2(src,target)
                R.read(dest/'unit.json')
                W.clear_error(root,row['key'])
            W.publish_change(root,copy)
        accepted+=1
        if row.get('GT') and unit['state']=='COMPLETE':
            from .xy_volume_check import evaluate
            ev=dest/'evaluations'/row['GT_sha256'];evaluate(dest/'unit.json',root/row['GT'],ev);W.publish_change(root,lambda:atomic_json(dest/'evaluation-pointer.json',dict(file=str((ev/'evaluation.json').relative_to(root)),sha256=file_hash(ev/'evaluation.json'))))
    return accepted

def remote_run(provider,root):
    from .remote_receive import receive_batch
    root=Path(root);client,project,profile=binding(provider,root);p=W.plan(root);marker=root/'remote-submit.json'
    intent=read_json(root/'control.json')['intent'];require(intent!='CANCEL','XV_CANCELLED','Отменённый запуск не отправляется.')
    files,request=files_for(root,p['units']);signature=digest(dict(request=request,files={n:file_hash(f) for n,f in files.items()}))
    if marker.exists():
        old=read_json(marker);require(old['signature']==signature,'XV_REMOTE_CHANGED','Изменён исходный payload.');reply=old.get('reply')
    else:old=dict(signature=signature,command_id=new_id());atomic_json(marker,old);reply=None
    if not reply:
        from .xy_volume_resume import reconcile_batch
        reply=reconcile_batch(client,marker,old,project['id'],'ASSEMBLE_XY_3D',profile['id'])
    if not reply:
        payload=client.upload_inputs(project['id'],files,request);latest=client.request('GET','/v1/projects/'+project['id'])
        require(read_json(root/'control.json')['intent']=='RUN','XV_PAUSED','Запуск на паузе не отправляется; нажмите «Продолжить».')
        if 'wall_seconds' not in old:old=dict(old,wall_seconds=W.remaining_budget(root),revision=latest['revision']);atomic_json(marker,old)
        reply=client.create_batch(project['id'],'ASSEMBLE_XY_3D',[profile['id']],payload,revision=old.get('revision',latest['revision']),wall_seconds=old['wall_seconds'],environment_kind=p['environment_kind'],command_id=old['command_id'],unit_batch_size=1)
        atomic_json(marker,dict(old,reply=reply))
    id_=reply['id'];last_intent=None;started=time.monotonic();last_observed=0.
    resume=root/'resume-request.json'
    if resume.exists() and not read_json(resume).get('sent'):
        current=client.request('GET','/v2/batches/'+id_+'?view=summary')
        if current['state'] in ('PAUSED','PAUSING'):client.batch_control(id_,'RESUME',wall_seconds=W.remaining_budget(root))
        atomic_json(resume,dict(read_json(resume),sent=True))
    while True:
        require(W.sync_auto_budget(root) or time.monotonic()-started<p['maximum_seconds']+60,'REMOTE_OUTCOME_UNKNOWN','Истёк клиентский budget; исход исходного задания нужно сверить, оно не отправлено повторно.')
        binding(provider,root);intent=read_json(root/'control.json')['intent']
        if intent!=last_intent:
            if intent in ('PAUSE','CANCEL'):client.batch_control(id_,intent)
            elif last_intent is not None:client.batch_control(id_,'RESUME',wall_seconds=W.remaining_budget(root))
            last_intent=intent
        server=client.operation_progress(dict(id=id_,kind='BATCH'));atomic_json(root/'processing.json',server)
        if server['rows']:atomic_json(root/'progress.json',server['rows'][0])
        state=server['state'];atomic_json(root/'state.json',dict(state=state,completed=server['scope']['done'],expected=server['scope']['total']))
        if state in ('PAUSED','PAUSING') and intent=='RUN' and (root/'auto-budget.json').exists():W.control(root,'PAUSE');return W.publish(root)
        rx=read_json(root/'receive-control.json')['intent']
        if rx=='RUN':
            cancel=threading.Event()
            def progress(v):
                nonlocal last_observed,last_intent
                if read_json(root/'receive-control.json')['intent']!='RUN':cancel.set()
                desired=read_json(root/'control.json')['intent']
                if desired in ('PAUSE','CANCEL') and desired!=last_intent:
                    binding(provider,root);client.batch_control(id_,desired);last_intent=desired;cancel.set()
                if time.monotonic()-last_observed>=1:
                    observed=client.operation_progress(dict(id=id_,kind='BATCH'));atomic_json(root/'processing.json',observed)
                    if observed['rows']:atomic_json(root/'progress.json',observed['rows'][0])
                    last_observed=time.monotonic()
                atomic_json(root/'receive.json',v)
            # Keep one receiver until its ready catalog drains. Tiny time slices
            # can repeatedly expire while validating already received objects.
            receipt=receive_batch(client,id_,root/'returns',workers=4,watch=False,poll_seconds=.1,progress=progress,cancel=cancel)
            accept_received(root,receipt)
            if state in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED') and receipt['received_units']==receipt['server_ready_units'] and not receipt.get('pass_yielded'):
                final=W.publish(root);W.accept(root);return final
        if intent in ('PAUSE','CANCEL') and state in ('PAUSED','CANCELLED','FAILED','PARTIAL','SUCCEEDED'):return W.publish(root)
        if rx=='PAUSE' and state in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED'):
            atomic_json(root/'state.json',dict(state='RECEIVING_PAUSED',server_state=state));return W.publish(root)
        time.sleep(.2)

def resume(provider,root):
    binding(provider,root)  # No intent changes before exact server/profile binding.
    W.control(root,'RUN');atomic_json(Path(root)/'resume-request.json',dict(id=new_id(),sent=False));return remote_run(provider,root)

def typed_accept(root,receipt):
    """Verify the files requested from this batch, including its native W and logits."""
    from .remote_receive import safe_path
    from .xy_volume_acceptance import strict_unit,analysis_payload
    from .xy_qc_diagnostics import SOURCE_FILES,read_source

    root=Path(root);values=[]
    prediction=receipt['operation']=='PREDICT_XY_FOR_ASSEMBLY'
    manifest='neutral/input.json' if prediction else 'volume/unit.json'
    for row in receipt['units']:
        if not row['received']:continue
        artifacts={a['export_path']:a['sha256'] for a in row['requested']}
        matches=[name for name in artifacts if name.endswith('/'+manifest) or name==manifest]
        require(len(matches)==1,'XV_RETURN_CLOSURE','Нет однозначного манифеста полученного XY-результата.')
        name=matches[0];safe_path(root,name);p=R.checked(root,name,artifacts[name])
        source=read_json(p);parent=Path(name).parent
        expected={str(parent/n):h for n,h in source['files'].items()}
        expected[str(parent/'commit.json')]=None
        if prediction:
            expected.update({str(parent.parent/'neutral.qc'/n):None for n in SOURCE_FILES})
        missing=sorted(expected.keys()-artifacts.keys())
        require(not missing,'XV_RETURN_CLOSURE','В выдаче сервера отсутствуют файлы XY-результата: '+', '.join(missing),files=missing)
        require(all(h is None or artifacts[n]==h for n,h in expected.items()),
                'XV_RETURN_CHANGED','SHA выдачи сервера отличается от манифеста результата.')
        for item in expected:safe_path(root,item)
        commit=str(parent/'commit.json')
        R.checked(root,commit,artifacts[commit])
        if prediction:
            qc=parent.parent/'neutral.qc'
            for n in ('source.json','commit.json'):
                item=str(qc/n);R.checked(root,item,artifacts[item])
            diagnostics=read_source(p)
            require(diagnostics['field_sha256']==artifacts[str(qc/'cellprob.npy')],
                    'XV_RETURN_CHANGED','SHA исходных XY-логитов отличается от выдачи сервера.')
            payload=dict(working_image='VERIFIED',xy_logits='VERIFIED')
        else:
            source=strict_unit(p)
            payload=analysis_payload(p,source) if source['state']=='COMPLETE' else None
        require(source['project_id']==receipt['binding']['project_id'] and source['scene_id']==row['scene_id']
                and source['target']==row['target'] and source['environment_kind']==receipt['environment_kind'],
                'XV_RETURN_BINDING','Получен XY-результат другого проекта, сцены, канала или среды.')
        values.append(dict(unit=name,sha256=artifacts[name],scene_id=source['scene_id'],target=source['target'],method=source.get('method'),state=source.get('state','MASKS_READY'),analysis_payload=payload))
    state='RECEIVED_VERIFIED' if len(values)==receipt['expected_units'] else 'PARTIAL_VERIFIED'
    value=dict(schema='compass.xy-volume-acceptance/1',binding=receipt['binding'],operation=receipt['operation'],expected=receipt['expected_units'],accepted=len(values),units=values,state=state,scientific_qualification=False,project_DB_changed=False)
    atomic_json(root/'xy-volume-acceptance.json',value);return value
