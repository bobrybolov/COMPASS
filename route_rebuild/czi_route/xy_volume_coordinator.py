"""Bounded ready-XY CPU queue, batch publication and overlapped receiver."""
import fcntl,threading,time
from contextlib import contextmanager
from pathlib import Path
from czi_route import xy_volume_workflow as W,xy_volume_remote as V
from czi_route.core import atomic_json
from czi_route.remote_contracts import read_json,require,digest,new_id
from .xy_volume_execution_context import ExecutionContext,files_for
from .xy_volume_acceptance import prepare_received,publish_prepared,pending,recover,durable_json
from .xy_volume_progress import write_progress,Performance
from .xy_volume_return import verify_returns

DEFAULTS=dict(queue_units=16,pending_bytes=2*1024**3,return_backlog_units=64,publication_wait_seconds=120)


@contextmanager
def coordinator(root):
    with (Path(root)/'writer.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XV_WRITER','Этот конвейер уже имеет writer.')
        try:yield
        finally:fcntl.flock(lock,fcntl.LOCK_UN)


def options(value=None):
    result=dict(DEFAULTS,**(value or {}))
    require(set(result)==set(DEFAULTS) and type(result['queue_units']) is int and 1<=result['queue_units']<=16
            and type(result['pending_bytes']) is int and result['pending_bytes']>=1024**2
            and type(result['return_backlog_units']) is int and 1<=result['return_backlog_units']<=1024
            and type(result['publication_wait_seconds']) is int and 0<=result['publication_wait_seconds']<=120,'XV_PIPELINE_OPTIONS','Неверные конечные пределы конвейера.')
    return result


def recover_options(root):
    """Caller owns writer.lock. A held buffer change never changes a job/plan."""
    root=Path(root);path=root/'pipeline-options-update.json'
    if not path.exists() or read_json(path)['state']=='COMMITTED':return
    value=read_json(path)
    from czi_route.core import file_hash
    require(value['plan_sha256']==file_hash(root/'plan.json'),'XV_PIPELINE_CHANGED','Журнал пределов другого плана.')
    current=read_json(root/'pipeline-settings.json') if (root/'pipeline-settings.json').exists() else dict(DEFAULTS)
    require(current in (value['previous'],value['updated']),'XV_PIPELINE_CHANGED','Пределы изменены вне журнала.')
    registry=root/'assembly-pipeline.json'
    if registry.exists():
        saved=read_json(registry);require(saved['configuration'] in (value['previous'],value['updated']),'XV_PIPELINE_CHANGED','Другой registry пределов.')
        saved['configuration']=value['updated'];saved['options_revision']=value['id'];durable_json(registry,saved)
    durable_json(root/'pipeline-settings.json',value['updated'])
    value['state']='COMMITTED';durable_json(path,value);durable_json(root/'pipeline-settings-history'/(value['id']+'.json'),value)


def update_options(root,value,*,crash=lambda stage:None):
    root=Path(root);value=options(value)
    from czi_route.core import file_hash
    with coordinator(root):
        recover_options(root)
        require(read_json(root/'state.json')['state']=='RESOURCE_WAIT' and read_json(root/'control.json')['intent']=='PAUSE','XV_OPTIONS_HELD','Изменение буфера доступно только после сохранённого ожидания ресурсов.')
        previous=options(read_json(root/'pipeline-settings.json') if (root/'pipeline-settings.json').exists() else None)
        require(all(value[k]==previous[k] for k in ('queue_units','publication_wait_seconds')) and all(value[k]>=previous[k] for k in ('pending_bytes','return_backlog_units')),'XV_OPTIONS_INCREASE_ONLY','При продолжении можно только увеличить буферы; научные условия и очередь закреплены.')
        record=dict(schema='compass.xy-volume-options-update/1',id=new_id(),state='PREPARED',plan_sha256=file_hash(root/'plan.json'),previous=previous,updated=value,at=time.time())
        durable_json(root/'pipeline-options-update.json',record);crash('OPTIONS_PREPARED');recover_options(root);return value


def run_ready(provider,root,*,configuration=None,already_owned=False,progress=lambda v:None,use_cache=True):
    if not already_owned:
        with coordinator(root):return run_ready(provider,root,configuration=configuration,already_owned=True,progress=progress,use_cache=use_cache)
    from czi_route.remote_receive import receive_batch
    from .xy_volume_dispatch import submit
    root=Path(root);recover_options(root);client,project,profile=V.binding(provider,root)
    binding=read_json(root/'remote-binding.json');context=ExecutionContext(root,binding=binding,use_cache=use_cache)
    settings=options(configuration if configuration is not None else read_json(root/'pipeline-settings.json') if (root/'pipeline-settings.json').exists() else None);p=context.plan
    require(p['scope']=='PROJECT' and not any(r.get('GT') for r in p['units']),'XV_PIPELINE_SCOPE','Пакетный координатор применяет GT-free PROJECT; CHECK использует отдельный маршрут.')
    context.boundary();journal=root/'assembly-pipeline.json'
    if journal.exists():
        registry=read_json(journal);require(registry['identity']==context.identity and registry['configuration']==settings,'XV_PIPELINE_CHANGED','Другой input/source/configuration continuation.')
    else:
        registry=dict(schema='compass.xy-volume-pipeline/1',identity=context.identity,configuration=settings,batches={},complete={},server_states={},started_at=time.time())
        atomic_json(journal,registry)
    performance=Performance(client.expected_source,pins=context.identity)
    with performance.stage('RECOVERY'):recovered=recover(root,context=context)
    report=recovered or W.read_report(root/'report.json')
    known={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}
    if known:verify_returns(root,context=context,keys=known)
    performance.initial_completed_cycles=len(read_json(root/'return-index.json')['units']) if (root/'return-index.json').exists() else 0
    submitted_at=registry.setdefault('submitted_at',{});computed_keys=registry.setdefault('computed',{})
    last_intent=None;completed_batches=0
    def publication(force=False):
        nonlocal report,completed_batches
        with performance.stage('PUBLICATION'):
            changed=publish_prepared(root,context=context,force=force,maximum_wait=settings['publication_wait_seconds'])
        if changed:
            report=changed;completed_batches+=1
            newly={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}-known
            known.update(newly)
            if newly:
                with performance.stage('RECEIVER_SHA'):verify_returns(root,context=context,keys=newly)
        return changed
    def hold(state):
        # A local held boundary also pauses every known server batch. Unknown
        # command outcomes remain in the durable intent log for reconciliation.
        action='CANCEL' if state=='CANCELLED' else 'PAUSE'
        W.control(root,action)
        for key,id_ in registry['batches'].items():
            if registry['complete'].get(key):continue
            current=client.request('GET','/v2/batches/'+id_+'?view=summary')['state']
            if current not in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED','PAUSED'):client.batch_control(id_,action)
        while pending(root,context):publication(True)
        write_progress(root,context,report=report,computed=len(known|set(computed_keys)),queued=None,running=None)
        atomic_json(journal,registry);atomic_json(root/'state.json',dict(state=state,completed=report['completed_units'],expected=report['expected_units']))
        return report
    try:
        while True:
            context.validate(root);intent=read_json(root/'control.json')['intent'];expired=time.time()+10>=context.deadline()
            if expired and intent=='RUN':W.control(root,'PAUSE');intent='PAUSE'
            active=[k for k in registry['batches'] if not registry['complete'].get(k)]
            if intent!=last_intent:
                for key in active:
                    id_=registry['batches'][key];state=client.request('GET','/v2/batches/'+id_+'?view=summary')['state']
                    if intent in ('PAUSE','CANCEL') and state not in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED','PAUSED'):client.batch_control(id_,intent)
                    elif intent=='RUN' and state in ('PAUSED','PAUSING'):client.batch_control(id_,'RESUME',wall_seconds=context.remaining())
                last_intent=intent
            waiting=pending(root,context);backlog=len(waiting)
            if intent=='RUN' and read_json(root/'receive-control.json')['intent']=='RUN' and backlog<settings['return_backlog_units']:
                for row in context.rows:
                    if len(active)>=settings['queue_units'] or sum(v['bytes'] for v in pending(root,context))>=settings['pending_bytes']:break
                    if row['blockers'] or row['key'] in known or row['key'] in registry['batches']:continue
                    if context.prepared>=context.window:context=ExecutionContext(root,binding=binding,verification=context.verification,use_cache=use_cache)
                    context.boundary()
                    with performance.stage('DISPATCH'):
                        files,request=files_for(root,[row],context=context)
                        reply=submit(provider,root,'assemble-'+row['key'],'ASSEMBLE_XY_3D',files,request,context=context)
                    registry['batches'][row['key']]=reply['id'];submitted_at[row['key']]=time.time();active.append(row['key']);atomic_json(journal,registry)
            computed=len(known|set(computed_keys))
            for key in list(active):
                id_=registry['batches'][key];current=client.operation_progress(dict(id=id_,kind='BATCH'));state=current['state'];registry['server_states'][key]=state
                if (current.get('scope',{}).get('done') or 0)>0:computed_keys[key]=True
                computed=len(known|set(computed_keys))
                if read_json(root/'receive-control.json')['intent']!='RUN':continue
                cancel=threading.Event()
                def receiving(value):
                    atomic_json(root/'receive.json',value)
                    if read_json(root/'receive-control.json')['intent']!='RUN' or read_json(root/'control.json')['intent']!='RUN':cancel.set()
                with performance.stage('RETURN'):
                    received=receive_batch(client,id_,root/'assembly-returns'/key,workers=4,watch=False,poll_seconds=.1,progress=receiving,cancel=cancel)
                try:
                    with performance.stage('VERIFICATION'):
                        prepare_received(root,received,root/'assembly-returns'/key,context=context,unit_keys=[key],max_pending_bytes=settings['pending_bytes'])
                except Exception as error:
                    if getattr(error,'code',None)!='XV_BACKPRESSURE':raise
                    publication(True)
                    try:prepare_received(root,received,root/'assembly-returns'/key,context=context,unit_keys=[key],max_pending_bytes=settings['pending_bytes'])
                    except Exception as retry:
                        if getattr(retry,'code',None)=='XV_BACKPRESSURE':raise W.Held('RESOURCE_WAIT') from retry
                        raise
                if state in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED') and received['received_units']==received['server_ready_units'] and not received.get('pass_yielded'):
                    registry['complete'][key]=True;atomic_json(journal,registry)
                if len(pending(root,context))>=16:break
            all_sent=all(r['blockers'] or r['key'] in known or r['key'] in registry['batches'] for r in context.rows)
            drained=all(registry['complete'].get(k) for k in registry['batches'])
            publication((all_sent and drained) or intent!='RUN')
            value=write_progress(root,context,report=report,computed=max(computed,len(known)),queued=len(active),running=sum(v in ('RUNNING','LAUNCHING') for v in registry['server_states'].values()))
            progress(value);performance.write(root,completed_cycles=value['verified_on_receiver'],cache=context.verification,http=getattr(client,'traffic',None),completed_batches=completed_batches)
            if all_sent and drained and not pending(root,context):
                with performance.stage('FINAL_SHA'):verify_returns(root,context=context,final=True)
                write_progress(root,context,report=report,computed=len(known|set(computed_keys)),queued=0,running=0)
                W.accept(root);atomic_json(root/'state.json',dict(state='MASKS_READY' if report['completed_units']==report['expected_units'] else 'PARTIAL',completed=report['completed_units'],expected=report['expected_units']))
                performance.write(root,completed_cycles=len(known),correctness='EXACT_NATIVE_RECEIPTS',cache=context.verification,http=getattr(client,'traffic',None),completed_batches=completed_batches)
                return report
            held=intent!='RUN' and all(s in ('PAUSED','CANCELLED','SUCCEEDED','PARTIAL','FAILED') for s in registry['server_states'].values())
            if held:
                atomic_json(root/'state.json',dict(state='CANCELLED' if intent=='CANCEL' else 'PAUSED_LIMIT' if expired else 'PAUSED',completed=report['completed_units'],expected=report['expected_units']));return report
            if read_json(root/'receive-control.json')['intent']=='PAUSE' and all_sent and all(s in ('PAUSED','CANCELLED','SUCCEEDED','PARTIAL','FAILED') for s in registry['server_states'].values()):
                atomic_json(root/'state.json',dict(state='RECEIVING_PAUSED',completed=report['completed_units'],expected=report['expected_units']));return report
            time.sleep(.2)
    except W.Held as held:return hold(held.state)
    except Exception as error:
        if getattr(error,'code',None)=='XV_AUTO_LIMIT':return hold('PAUSED_LIMIT')
        atomic_json(root/'state.json',dict(state='REMOTE_OUTCOME_UNKNOWN' if getattr(error,'code',None)=='REMOTE_OUTCOME_UNKNOWN' else 'RECOVERING',reason=getattr(error,'code',str(error)),completed=report['completed_units'],expected=report['expected_units']));raise
