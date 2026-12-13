"""Read-only metadata process. Large JSON decoding/hashing cannot hold Qt's GIL."""
import json,os,selectors,subprocess,sys,time
from pathlib import Path
from . import __version__
from .core import file_hash
from .analysis_contracts import require,sealed,verify_sealed

SCHEMA='compass.experiment-metadata/1'
ROUTE_SCHEMA='compass.training-route-monitor-snapshot/1'
WIZARD_SCHEMA='compass.training-route-wizard-snapshot/1'
MAXIMUM=16*1024**2


def source():return dict(version=__version__,module=str(Path(__file__).resolve()),sha256=file_hash(Path(__file__)))


def run_roster(root,manager):
    """A frozen legacy route is also a run, even before a model registration."""
    from . import learning_route as R
    from .remote_contracts import RemoteError
    from .core import RouteError
    rows=dict(manager['runs'])
    if root:
        for op,entry in R.index(manager)['entries'].items():
            if op in rows:continue
            try:
                intent=R.read_intent(root,op,value=manager)['intent']
                rows[op]=dict(run_id=op,path=str(Path(root)/intent['run_directory']),route=intent['route'],
                    mode=intent['mode'],targets=intent['targets'],plan_sha256=intent['engine_plan_sha256'])
            except (OSError,ValueError,KeyError,RemoteError,RouteError,TypeError):
                rows[op]=dict(run_id=op,path=str(Path(root)/entry['run_directory']),route=None,mode=None,targets=[])
    return sorted(rows.values(),key=lambda r:r['run_id'])


def runs(manager,root=None):
    from .remote_contracts import read_json,RemoteError
    from .core import RouteError
    result=[]
    for row in run_roster(root,manager):
        path=Path(row['path'])
        status=next((q for q in (path/'status.json',path/'run.json') if q.is_file()),None)
        managed=bool(manager.get('catalog',{}).get('training_routes',{}).get('entries',{}).get(row['run_id']))
        if status is None or not row['targets']:
            result.append(dict(row=row,state='ORIGIN_UNAVAILABLE',summary=None,completed=None,total=None,managed=managed))
            continue
        try:
            state=read_json(status)
            terminal=read_json(path/'route-terminal.json') if (path/'route-terminal.json').is_file() else None
            if row['mode']=='APPLICATION':
                receipt=read_json(path/'report.json') if (path/'report.json').exists() else {}
                completed=sum(bool(r.get('verification_complete')) for r in receipt.get('rows',[]));total=receipt.get('expected_units')
            else:
                completed=terminal['models'] if terminal else sum((path/'targets'/t/'model-commit.json').exists() for t in row['targets'])
                total=len(row['targets'])
            result.append(dict(row=row,state=terminal['state'] if terminal else state['state'],summary=None,completed=completed,total=total,managed=managed,phase=state.get('phase'),phase_state=state['state']))
        except (OSError,ValueError,KeyError,TypeError,RemoteError,RouteError):
            result.append(dict(row=row,state='ORIGIN_UNAVAILABLE',summary=None,completed=None,total=None,managed=managed))
    return result


def model_metadata(root,v):
    """Small verified-card facts for the catalog; never read model tensors."""
    from . import experiment_manager as E,learning_route as Route
    from .remote_contracts import read_json, RemoteError
    from .core import RouteError
    models={};intents={}
    for mid,m in v['models'].items():
        history=E.exposures(v,mid)
        info=dict(history_known=history['history_known'],ancestry=history['biological_units'],
            gradient=m.get('exposure',{}).get('biological_units',[]),replay=None,epochs=None,updates=None,mode=None,
            state=m['status'],weight_bytes=m['weights']['bytes'],common_sets=[])
        try:
            card=read_json(E.checked(root,m['card']))
            if card['target']==m['target'] and card['sha256']==m['weights']['sha256']:
                info.update(epochs=card.get('epochs'),updates=card.get('updates'),mode=card.get('mode'))
            else:info['state']='WEIGHTS_MISSING_OR_CHANGED'
            weight=Path(root)/m['weights']['file']
            if not weight.is_file() or weight.is_symlink() or weight.stat().st_size!=m['weights']['bytes']:
                info['state']='WEIGHTS_MISSING_OR_CHANGED'
            if m['run_id'] in Route.index(v)['entries']:
                if m['run_id'] not in intents:intents[m['run_id']]=Route.read_intent(root,m['run_id'],value=v)['intent']
                intent=intents[m['run_id']]
                selected=[x for x in intent['source_bindings'] if x['target']==m['target']]
                info['gradient']=sorted({x['biological_unit_id'] for x in selected})
                replay=set(intent['replay_roster'][m['target']])
                info['replay']=sorted({x['biological_unit_id'] for x in selected if x['id'] in replay})
                info['mode']=intent['mode']
        except (OSError,ValueError,KeyError,TypeError,RuntimeError,RemoteError,RouteError) as error:
            info['metadata_reason']=getattr(error,'code','WAIT_MODEL_ARTIFACT');info['state']='WAIT_MODEL_ARTIFACT'
        info['common_sets']=[key for key,row in v['common_sets'].items() if mid in row['models'].values()]
        models[mid]=info
    return models


def collect(root,index,progress=lambda message:None):
    from . import experiment_manager as M,experiment_comparison as C
    from .experiment_readiness import stamp
    root=Path(root).resolve();head=file_hash(root/'HEAD.json');v=M.read(root);comparison=C.read_registry(root,v);rows=M.readiness(root,v);matrices={}
    before={p['project_id']:stamp(p['directory']) for p in rows}
    for p in rows:
        progress('Проверяется '+p['title']);matrices[p['project_id']]=index.read(p,v,comparison,experiment_root=root)
    require(before=={p['project_id']:stamp(p['directory']) for p in rows},'EXPERIMENT_METADATA_STALE','Проект изменился во время проверки; предыдущий снимок сохранён.')
    require(file_hash(root/'HEAD.json')==head,'EXPERIMENT_METADATA_STALE','Состав эксперимента изменился во время проверки.')
    def stamp_file(ref):
        try:
            path=root/ref['file'];st=path.stat()
            return (st.st_size,st.st_mtime_ns,path.is_symlink())
        except (OSError,KeyError):return None
    model_pin=(str(root),head,tuple((mid,stamp_file(m['weights']),stamp_file(m['card'])) for mid,m in sorted(v['models'].items())))
    cache=getattr(index,'model_ui_cache',None)
    if cache is None or cache[0]!=model_pin:
        cache=(model_pin,model_metadata(root,v));index.model_ui_cache=cache
    require(file_hash(root/'HEAD.json')==head,'EXPERIMENT_METADATA_STALE','Состав эксперимента изменился во время проверки.')
    return sealed(dict(schema=SCHEMA,root=str(root),manager=v,comparison=comparison,projects=rows,
        matrices=matrices,runs=runs(v,root),model_metadata=cache[1],source=source()))


def route_snapshot(experiment,index,op,expected,truth):
    """Keep large controller journals in the disposable reader process."""
    from . import learning_route_execution as X
    from .remote_contracts import digest
    experiment=Path(experiment).resolve()
    head=file_hash(experiment/'HEAD.json')
    key=(str(experiment),op,head,expected)
    cached=getattr(index,'route_ui_cache',None)
    if not cached or cached[0]!=key:
        run,intent,plan=X._open(experiment,op)
        require(dict(plan_sha256=digest(plan),intent_id=intent['id'])==expected,
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
        live=run/('plan.json' if intent['effective_engine'] in (X.R.MULTI,X.R.FIXED50) else 'launch-plan.json')
        pin=file_hash(live) if live.is_file() else None
        cached=(key,run,intent,plan,live,pin);index.route_ui_cache=cached
    _,run,intent,plan,live,pin=cached
    require((file_hash(live) if live.is_file() else None)==pin,
            'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
    view=X.snapshot(run,intent,plan)
    require(file_hash(experiment/'HEAD.json')==head,'EXPERIMENT_METADATA_STALE','Состав эксперимента изменился во время проверки.')
    return sealed(dict(schema=ROUTE_SCHEMA,root=str(experiment),source=truth,operation_id=op,binding=expected,view=view))


def wizard_snapshot(root, query, truth, progress):
    """Read both rosters from one project snapshot or preflight an exact request.

    Heavy decoding of annotation/sample records belongs in this child. Never
    send the records, image arrays or SQLite handles back to the Qt process.
    """
    from . import experiment_manager as E, learning_roster, learning_route
    from .remote_contracts import digest
    value=E.read(root)
    require(query['registry']==registry_identity(value),'LEARNING_PREVIEW_STALE',
            'Реестр изменился после просмотра. Повторно откройте мастер.')
    if query['plan'] is None:
        projects=[pid for pid,p in value['projects'].items() if not p['archived']]
        progress('TRAIN / CHECK · ID')
        snapshots=learning_roster.capture_project_metadata(value,projects)
        result={role:learning_roster.resolve(root,value,role,project_snapshots=snapshots)
                for role in ('TRAIN','CHECK')}
        result['models']=model_metadata(root,value)
    else:
        result=learning_route.preview(root,query['plan'],value=value,progress=progress)
    require(query['registry']==registry_identity(E.read(root)),'LEARNING_PREVIEW_STALE',
            'Реестр изменился после просмотра. Повторно откройте мастер.')
    return sealed(dict(schema=WIZARD_SCHEMA,root=root,source=truth,request_id=digest(query),result=result))


def registry_identity(value):
    return [value['experiment_id'], value['revision'], value.get('_composite_commit')]


def read_wizard(root,value,plan=None,*,progress=lambda message:None):
    """One bounded reader per action. No child survives a closed wizard."""
    client=Client()
    try:
        query=dict(registry=registry_identity(value),plan=plan)
        return client.request(root,progress,wizard=query)['result']
    finally:
        client.close()


class Client:
    """One reader process per Manager; callers serialize requests in its QThread."""
    def __init__(self):self.process=None
    def request(self,root,progress=lambda message:None,*,run_stamps=None,route_operation=None,route_binding=None,wizard=None):
        if self.process is None or self.process.poll() is not None:
            self.close();env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1')
            self.process=subprocess.Popen([sys.executable,'-B','-m','czi_route.experiment_metadata'],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,start_new_session=True)
        proc=self.process;request=dict(root=str(Path(root).resolve()),source=source())
        if run_stamps is not None:request.update(operation='LEARNING_MONITOR',stamps=run_stamps)
        elif route_operation is not None:request.update(operation='ROUTE_MONITOR',operation_id=route_operation,binding=route_binding)
        elif wizard is not None:request.update(operation='ROUTE_WIZARD',wizard=wizard)
        proc.stdin.write(json.dumps(request).encode()+b'\n');proc.stdin.flush()
        end=time.monotonic()+180;buffer=bytearray()
        # Unbuffered pipe readiness: the child emits one bounded line at a time.
        selector=selectors.DefaultSelector();selector.register(proc.stdout,selectors.EVENT_READ)
        try:
            while time.monotonic()<end:
                if b'\n' not in buffer:
                    if not selector.select(timeout=max(0.,min(1.,end-time.monotonic()))):continue
                    chunk=os.read(proc.stdout.fileno(),65536)
                    require(chunk,'EXPERIMENT_METADATA_WORKER','Процесс чтения метаданных завершился без ответа.')
                    buffer.extend(chunk);require(len(buffer)<=MAXIMUM,'EXPERIMENT_METADATA_WORKER','Превышен лимит ответа.')
                    if b'\n' not in buffer:continue
                line,_,rest=buffer.partition(b'\n');buffer=bytearray(rest)
                reply=json.loads(line)
                if reply.get('event')=='PROGRESS':progress(reply['message']);continue
                require(not reply.get('error'),reply.get('code','EXPERIMENT_METADATA_WORKER'),reply.get('error','Ошибка проверки метаданных.'))
                from .learning_monitor_reader import SCHEMA as RUN_SCHEMA
                schema=RUN_SCHEMA if run_stamps is not None else ROUTE_SCHEMA if route_operation is not None else SCHEMA
                value=verify_sealed(reply['value'],WIZARD_SCHEMA if wizard is not None else schema)
                if wizard is not None:
                    from .remote_contracts import digest
                    require(value['request_id']==digest(wizard),'EXPERIMENT_METADATA_FOREIGN','Ответ другого процесса или эксперимента.')
                require(value['source']==request['source'] and value['root']==request['root'],'EXPERIMENT_METADATA_FOREIGN','Ответ другого процесса или эксперимента.')
                if route_operation is not None:
                    require(value['operation_id']==route_operation and value['binding']==route_binding,
                        'EXPERIMENT_METADATA_FOREIGN','Ответ другого процесса или эксперимента.')
                return value
            require(False,'EXPERIMENT_METADATA_TIMEOUT','Истёк лимит проверки метаданных; вычислительные задания не изменены.')
        except BaseException:self.close();raise
        finally:selector.close()
    def close(self):
        p=self.process;self.process=None
        if p is None:return
        try:
            if p.stdin:p.stdin.close()
            try:p.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:p.wait(timeout=.1)
                except subprocess.TimeoutExpired:p.kill();p.wait(timeout=.1)
        finally:
            if p.stdout:p.stdout.close()


def main():
    from .experiment_readiness import Index
    index=Index();truth=source()
    def emit(value):
        raw=json.dumps(value,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()+b'\n'
        require(len(raw)<=MAXIMUM,'EXPERIMENT_METADATA_BUDGET','Метаданные превышают16МиБ; числа не обрезаны.')
        sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
    for line in sys.stdin.buffer:
        try:
            require(len(line)<=65536,'EXPERIMENT_METADATA_BUDGET','Слишком большой запрос.');request=json.loads(line)
            require(request['source']==truth,'EXPERIMENT_METADATA_FOREIGN','Нужен процесс той же сборки.')
            progress=lambda message:emit(dict(event='PROGRESS',message=message))
            if request.get('operation')=='LEARNING_MONITOR':
                from .learning_monitor_reader import collect as run_snapshot
                value=run_snapshot(request['root'],index,request['stamps'],truth,progress)
            elif request.get('operation')=='ROUTE_WIZARD':
                value=wizard_snapshot(request['root'],request['wizard'],truth,progress)
            elif request.get('operation')=='ROUTE_MONITOR':
                value=route_snapshot(request['root'],index,request['operation_id'],request['binding'],truth)
            else:
                require(request.get('operation') is None,'EXPERIMENT_METADATA_REQUEST','Неизвестная операция чтения.')
                value=collect(request['root'],index,progress)
            emit(dict(value=value))
        except Exception as error:emit(dict(code=getattr(error,'code','EXPERIMENT_METADATA_WORKER'),error=str(error)))


if __name__=='__main__':main()
