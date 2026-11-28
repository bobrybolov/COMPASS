"""Ready-unit PROJECT pipeline on the existing API. No three-channel barrier."""
import shutil,threading,time
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,digest,new_id,relative
from . import xy_volume_input as I,xy_volume_workflow as W,xy_volume_remote as V
from .remote_receive import receive_batch,safe_path

def submit(*args,**kwargs):
    from .xy_volume_dispatch import submit as dispatch
    return dispatch(*args,**kwargs)

def prediction_payload(root):
    root=Path(root);rp=root/'prediction-roster.json';roster=read_json(rp);require(read_json(root/'prediction-roster-commit.json')==dict(sha256=file_hash(rp)),'XV_PREDICTION_CHANGED','Изменён PROJECT roster.')
    files={};units=[];p=W.plan(root)
    from .xy_models import validate_collection
    for row in roster['rows']:
        group=[r for r in p['units'] if r['scene_id']==row['scene_id'] and r['target']==row['target']]
        if not group or all('WAIT_XY_PREDICTION' not in r['blockers'] for r in group):continue
        reasons=list(row['blockers']);task={};key=digest(dict(scene=row['scene_id'],target=row['target']))
        if all('BLOCKED_ASSEMBLY_PROFILE' in r['blockers'] for r in p['units'] if r['scene_id']==row['scene_id'] and r['target']==row['target']):reasons.append('BLOCKED_ASSEMBLY_PROFILE')
        if not reasons:
            model_root=Path(row['model_root']);models=validate_collection(model_root/'model-collection.json',project_id=roster['project_id'],environment='REAL');model=row['model'];require(models['models'][row['target']]==model,'XY_MODEL_CHANGED','Изменена PROJECT модель.')
            image=Path(row['image']);from .xy_volume_project import frozen_image
            frozen_image(root,row,executing=True);prefix='images/'+key
            for n in ('image.json','image.ome.tif'):files[prefix+'/'+n]=image.parent/n
            mp='models/'+row['target'];mf=model_root/model['manifest_file']
            for n in ('model_manifest.json','plan.json','training-report.json','selection.json','last_model.pt'):files[mp+'/'+n]=mf.parent/n
            task=dict(image=prefix+'/image.json',weights=mp+'/last_model.pt',model_folder=mp+'/model_manifest.json')
            if row.get('reuse_input'):
                reuse=Path(row['reuse_input']);v=I.read(reuse,False);prefix='reuse/'+key
                for n in ('input.json','commit.json',*v['files']):files[prefix+'/'+n]=reuse.parent/n
                from .xy_qc_diagnostics import source_files
                files.update(source_files(reuse,prefix))
                task['reuse_input']=prefix+'/input.json'
        units.append(dict(project_id=roster['project_id'],scene_id=row['scene_id'],target=row['target'],task=task,blockers=sorted(set(reasons))))
    return files,dict(project_id=roster['project_id'],units=units)

def accept_predictions(root,receipt,destination,*,context=None):
    root=Path(root);p=context.plan if context else W.plan(root);original=read_json(root/'plan.json');accepted=[];all_values=[]
    rp=root/'prediction-roster.json';roster=read_json(rp);require(read_json(root/'prediction-roster-commit.json')==dict(sha256=file_hash(rp)),'XV_PREDICTION_CHANGED','Изменён frozen prediction roster.')
    for row in receipt['units']:
        if not row['received']:continue
        descriptors=[a for a in row['requested'] if a['export_path'].endswith('/neutral/input.json')]
        require(len(descriptors)==1,'XV_PREDICTION_RETURN','Нет однозначного нейтрального XY результата.')
        a=descriptors[0];path=safe_path(Path(destination),a['export_path']);v=I.read(path,False)
        require(v['project_id']==p['project_id'] and v['environment_kind']=='REAL' and v['role']=='PROJECT' and v['scene_id']==row['scene_id'] and v['target']==row['target'],'XV_RETURN_BINDING','Чужой PROJECT XY input.')
        expected=next(x for x in roster['rows'] if x['scene_id']==v['scene_id'] and x['target']==v['target'])
        from .xy_volume_project import prediction_binding,frozen_image
        prediction_binding(frozen_image(root,expected),v,expected['model']['checkpoint_sha256'])
        name='inputs/'+file_hash(path);dest=root/name
        if not dest.exists():shutil.copytree(path.parent,dest)
        from .xy_qc_diagnostics import copy_source
        copy_source(path,dest/'input.json')
        values=[]
        for old in original['units']:
            if old['scene_id']!=v['scene_id'] or old['target']!=v['target']:continue
            require(old['mode']==v['provenance']['mode'],'XV_RETURN_MODEL','Чужой режим XY модели.')
            value=dict(schema='compass.xy-volume-input-resolution/1',original_row_sha256=digest(old),prediction_roster_sha256=file_hash(root/'prediction-roster.json'),input=name+'/input.json',input_sha256=file_hash(path));rp=root/'resolutions'/(old['key']+'.json')
            if rp.exists():require(read_json(rp)==value,'XV_RETURN_CHANGED','В этой generation уже получены другие XY masks.')
            else:values.append((rp,value))
            accepted.append(old['key'])
        all_values.extend(values)
    if all_values:
        def commit():
            for rp,value in all_values:atomic_json(rp,value)
        W.publish_change(root,commit,**(dict(verification=context.verification) if context else {}))
    return accepted

def run(cpu_provider,prediction_provider,root):
    from .xy_volume_coordinator import coordinator,run_ready
    with coordinator(root):
        intent=read_json(Path(root)/'control.json')['intent']
        require(intent=='RUN','XV_CANCELLED' if intent=='CANCEL' else 'XV_PAUSED','Остановленный PROJECT не отправляет новые задания.')
        p=W.plan(root)
        if all('WAIT_XY_PREDICTION' not in r['blockers'] for r in p['units']):return run_ready(cpu_provider,root,already_owned=True)
        return _run(cpu_provider,prediction_provider,root)

def _run(cpu_provider,prediction_provider,root):
    root=Path(root);client,project,profile=V.binding(cpu_provider,root);p=W.plan(root)
    from .xy_volume_execution_context import ExecutionContext
    from .xy_volume_acceptance import publish_prepared,pending,recover
    from .xy_volume_return import verify_returns
    from .xy_volume_progress import write_progress
    binding=read_json(root/'remote-binding.json');context=ExecutionContext(root,binding=binding)
    report=recover(root,context=context) or W.read_report(root/'report.json')
    require(read_json(root/'control.json')['intent']=='RUN','XV_CANCELLED' if read_json(root/'control.json')['intent']=='CANCEL' else 'XV_PAUSED','Остановленный PROJECT не создаёт новые задания; продолжение требует явного действия.')
    require(prediction_provider and prediction_provider[0].expected_server==client.expected_server and prediction_provider[0].expected_workspace==client.expected_workspace and prediction_provider[1]['id']==project['id'],'XV_REMOTE_BINDING','Вычислительные профили должны принадлежать одному серверу и проекту.')
    nn=prediction_provider[2];require('PREDICT_XY_FOR_ASSEMBLY' in nn.get('operations',[]),'XV_PREDICTION_NOT_QUALIFIED','Выберите отдельный профиль GT-free XY prediction.')
    marker=root/'pipeline-intents/predict.json';saved=read_json(marker) if marker.exists() else None
    pb=None
    if saved and (saved.get('reply') or hasattr(client,'command_path') and client.command_path(saved['command_id']).exists()):
        require(saved.get('operation')=='PREDICT_XY_FOR_ASSEMBLY' and saved.get('profile_id')==nn['id'],'XV_PIPELINE_CHANGED','Исходная prediction команда другого профиля.')
        from .xy_volume_resume import reconcile_batch
        pb=reconcile_batch(client,marker,saved,project['id'],'PREDICT_XY_FOR_ASSEMBLY',nn['id'])
        current=client.request('GET','/v2/batches/'+pb['id']+'?view=summary');spec=current['spec']
        require(spec['project_id']==project['id'] and spec['operation']=='PREDICT_XY_FOR_ASSEMBLY' and spec['profile_ids']==[nn['id']] and spec['source_hash']==client.expected_source,'XV_PIPELINE_CHANGED','Чужая исходная prediction партия.')
    if pb is None:
        files,request=prediction_payload(root)
        require(request.get('units'),'XV_PREDICTION_ROSTER','Нет недостающих XY для neural очереди; используйте готовые XY.')
        pb=submit(prediction_provider,root,'predict','PREDICT_XY_FOR_ASSEMBLY',files,request,context=context)
    registry=root/'pipeline.json'
    state=read_json(registry) if registry.exists() else dict(prediction_batch=pb['id'],batches={},complete={})
    require(state['prediction_batch']==pb['id'],'XV_PIPELINE_CHANGED','Другая исходная prediction партия.')
    known={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}
    if known:verify_returns(root,context=context,keys=known)
    computed=state.setdefault('computed',{})
    start=time.monotonic();last_intent=None;pred_received=False
    while True:
        V.binding(cpu_provider,root,context=context);require(W.sync_auto_budget(root) or time.monotonic()-start<p['maximum_seconds']+60,'REMOTE_OUTCOME_UNKNOWN','Клиентское окно истекло; повторная отправка не выполняется.')
        if time.time()+10>=context.deadline():W.control(root,'PAUSE')
        intent=read_json(root/'control.json')['intent'];ids=[pb['id'],*state['batches'].values()]
        if intent!=last_intent:
            for id_ in ids:
                current=client.request('GET','/v2/batches/'+id_+'?view=summary')
                if intent in ('PAUSE','CANCEL') and current['state'] not in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED'):client.batch_control(id_,intent)
                elif intent=='RUN' and current['state'] in ('PAUSED','PAUSING'):client.batch_control(id_,'RESUME',wall_seconds=W.remaining_budget(root))
            last_intent=intent
        pred=client.operation_progress(dict(id=pb['id'],kind='BATCH'));atomic_json(root/'processing.json',pred)
        if pred['state'] in ('PAUSED','PAUSING') and intent=='RUN' and (root/'auto-budget.json').exists():W.control(root,'PAUSE')
        if pred['rows']:atomic_json(root/'progress.json',pred['rows'][0])
        rx=read_json(root/'receive-control.json')['intent']
        def receive(id_,dest):
            cancel=threading.Event()
            def progress(v):
                atomic_json(root/'receive.json',v)
                if read_json(root/'receive-control.json')['intent']!='RUN' or read_json(root/'control.json')['intent']!='RUN':cancel.set()
            return receive_batch(client,id_,dest,workers=4,watch=False,poll_seconds=.2,progress=progress,cancel=cancel)
        if rx=='RUN':
            dest=root/'prediction-returns';receipt=receive(pb['id'],dest)
            # Resolve new inputs only after any old-context pending publication.
            # Native row/model bindings remain authoritative for in-flight jobs.
            known_ready={r['key'] for r in context.rows if 'WAIT_XY_PREDICTION' not in r['blockers']}
            arriving={(u['scene_id'],u['target']) for u in receipt['units'] if u['received']}
            changed=any(r['key'] not in known_ready and (r['scene_id'],r['target']) in arriving for r in context.rows)
            if changed:
                while pending(root,context):report=publish_prepared(root,context=context,force=True) or report
                accept_predictions(root,receipt,dest,context=context)
                context=ExecutionContext(root,binding=binding,verification=context.verification);p=context.plan;report=read_json(root/'report.json')
                verify_returns(root,context=context,keys=[])
            pred_received=receipt['received_units']==receipt['server_ready_units'] and not receipt.get('pass_yielded') and receipt['state']=='RECEIVED'
            for u in receipt['units']:
                if u['server_state'] not in ('FAILED','BLOCKED','CANCELLED'):continue
                for row in p['units']:
                    if row['scene_id']==u['scene_id'] and row['target']==u['target']:atomic_json(root/'pending-errors'/(row['key']+'.json'),dict(code='REMOTE_PREDICTION_'+u['server_state'],message=str(u.get('error'))))
            if intent=='RUN':
                for row in context.rows:
                    if row['blockers'] or row['key'] in state['batches'] or row['key'] in known:continue
                    if sum(not state['complete'].get(k) for k in state['batches'])>=16 or len(pending(root,context))>=16:break
                    if context.prepared>=context.window:context=ExecutionContext(root,binding=binding,verification=context.verification)
                    files,args=V.files_for(root,[row],context=context);reply=submit(cpu_provider,root,'assemble-'+row['key'],'ASSEMBLE_XY_3D',files,args,context=context);state['batches'][row['key']]=reply['id'];atomic_json(registry,state)
            for key,id_ in list(state['batches'].items()):
                if state['complete'].get(key):continue
                dest=root/'assembly-returns'/key;received=receive(id_,dest)
                if received['server_ready_units']>0:computed[key]=True
                V.accept_received(root,received,dest,unit_keys=[key],context=context,defer=True)
                if received['server_state'] in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED') and received['received_units']==received['server_ready_units'] and not received.get('pass_yielded'):state['complete'][key]=True;atomic_json(registry,state)
                if len(pending(root,context))>=16:break
        terminal=pred['state'] in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED')
        ready=all(r['blockers'] or r['key'] in state['batches'] or r['key'] in known for r in context.rows)
        published=publish_prepared(root,context=context,force=intent!='RUN' or terminal and pred_received and ready and all(state['complete'].get(k) for k in state['batches']))
        if published:
            report=published;known={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'};verify_returns(root,context=context,keys=known)
        write_progress(root,context,report=report,computed=len(known|set(computed)),queued=sum(not state['complete'].get(k) for k in state['batches']))
        atomic_json(root/'state.json',dict(state='RUNNING' if not terminal else 'RECEIVING' if report['completed_units']<report['expected_units'] else 'COMPLETE',completed=report['completed_units'],expected=report['expected_units']))
        if terminal and rx=='RUN' and pred_received and ready and all(state['complete'].get(k) for k in state['batches']) and not pending(root,context):
            verify_returns(root,context=context,final=True)
            W.accept(root);atomic_json(root/'state.json',dict(state='MASKS_READY' if report['completed_units']==report['expected_units'] else 'PARTIAL',completed=report['completed_units'],expected=report['expected_units']));return report
        if intent!='RUN' and pred['state'] in ('PAUSED','CANCELLED','SUCCEEDED','PARTIAL','FAILED'):
            atomic_json(root/'state.json',dict(state='CANCELLED' if intent=='CANCEL' else 'PAUSED',completed=report['completed_units'],expected=report['expected_units']));return report
        if rx=='PAUSE' and terminal:
            atomic_json(root/'state.json',dict(state='RECEIVING_PAUSED',server_state=pred['state'],completed=report['completed_units'],expected=report['expected_units'],evaluated=report['evaluated_units']));return report
        time.sleep(.5)
