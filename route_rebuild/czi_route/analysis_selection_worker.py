"""Owned selection process; GUI retains the only Project/SQLite writer.

The inherited flock descriptor grants bounded file authority, not a second
Project. Index intents are durable before progress, and recoverable after a
lost GUI. A previous job is indexed, never automatically replayed.
"""
import fcntl,json,os,select,signal,subprocess,sys,time,uuid
from pathlib import Path
from .analysis_contracts import read,atomic_json,require,file_binding,check_binding,identity


def saved_progress(root,stage,units,scenes):
    """Operational receipts only; never a numerical/freshness qualification."""
    if stage=='MEASURE':
        ledger=read(Path(root)/'ledger.json')
        return dict(completed=sum(v['state']=='DONE' for v in ledger['units'].values()),total=units)
    if stage=='CROSS_CHANNEL':
        return dict(completed=sum(p.is_file() for p in (Path(root)/'cross-channel').glob('*/commit.json')),total=scenes)
    return {}


def execute(workspace,root,cohort,progress,*,operation='SELECTION',arguments=None):
    workspace.guard();root=Path(root)
    folder=workspace.directory/'.analysis-selection-launches'/uuid.uuid4().hex;folder.mkdir(parents=True)
    specification=dict(schema='compass.analysis-selection-launch/1',workspace_uuid=workspace.uuid,
        directory=str(workspace.directory),source_run=str(root),source_plan=file_binding(root/'plan.json'),
        cohort=cohort,parent_pid=os.getpid(),lock_fd=workspace.lock.fileno(),operation=operation,arguments=arguments or {})
    atomic_json(folder/'request.json',specification)
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONDONTWRITEBYTECODE='1')
    with (folder/'stderr.log').open('wb') as errors:
        process=subprocess.Popen([sys.executable,'-B','-m',__name__,'--child',str(folder)],
            pass_fds=(workspace.lock.fileno(),),stdout=subprocess.PIPE,stderr=errors,text=True,env=env)
        atomic_json(folder/'process.json',dict(pid=process.pid,parent_pid=os.getpid(),state='STARTED'))
        seen=0;current_root=None;counts=(0,0);stage='PREPARE_SELECTION';stage_started=time.monotonic();last_tick=0.
        def deliver(event):
            nonlocal current_root,counts,stage,stage_started
            if event.get('stage')=='SELECTION_CREATED':
                current_root=Path(event['root']);counts=(event['unit_count'],event['scene_count'])
            elif cohort is None and current_root is None:current_root=root
            if event.get('stage')!=stage:stage=event.get('stage');stage_started=time.monotonic()
            adopt();progress(**event)
        def adopt():
            nonlocal seen
            file=folder/'intents.json'
            if file.is_file():
                intents=read(file)['rows']
                for kind,key,value in intents[seen:]:workspace.put(kind,key,value)
                seen=len(intents)
        try:
            while True:
                available,_,_=select.select([process.stdout],[],[],.1)
                if available:
                    line=process.stdout.readline()
                    if line:
                        deliver(json.loads(line))
                    elif process.poll() is not None:break
                if process.poll() is not None:
                    for line in process.stdout:
                        deliver(json.loads(line))
                    break
                workspace.guard()
                if time.monotonic()-last_tick>=1:
                    last_tick=time.monotonic();details=saved_progress(current_root,stage,*counts) if current_root and counts[0] else {}
                    # A heartbeat is not a stage-transition event. In
                    # particular SELECTION_CREATED/COHORT require a durable
                    # root/cohort payload and must never be fabricated here.
                    progress(stage='WORKER_HEARTBEAT',phase=stage,elapsed_seconds=int(last_tick-stage_started),**details)
            process.wait();adopt();file=folder/'result.json'
            require(file.is_file(),'ANALYSIS_SELECTION_INTERRUPTED','Дочерний расчёт прерван; сохранённые фазы будут сверены при продолжении.',launch=str(folder))
            result=read(file)
            require(process.returncode==0 and result['state']=='RETURNED','ANALYSIS_SELECTION_FAILED',result.get('error') or 'Ошибка отдельного расчёта.',launch=str(folder))
            return result['result']
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:process.kill();process.wait()
            process.stdout.close()
            atomic_json(folder/'process.json',dict(pid=process.pid,parent_pid=os.getpid(),state='TERMINAL',exit_code=process.returncode))


def recover(project):
    """Recover only missing index records belonging to this exact workspace."""
    from .analysis_plan_cache import verified_summary
    for folder in sorted((project.directory/'.analysis-selection-launches').glob('*')):
        if not (folder/'intents.json').is_file():continue
        request=read(folder/'request.json');intents=read(folder/'intents.json')
        require(request.get('schema')=='compass.analysis-selection-launch/1'
            and request['workspace_uuid']==project.meta('id') and intents['workspace_uuid']==project.meta('id'),
            'ANALYSIS_SELECTION_FOREIGN','Чужой журнал регистрации расчёта.')
        for kind,key,value in intents['rows']:
            require(kind in ('analysis_run','analysis_profile') and key==value['id'],'ANALYSIS_SELECTION_FOREIGN','Чужая операция регистрации.')
            run_id=key if kind=='analysis_run' else value['run_id']
            path=(project.directory/'analysis_runs'/run_id).resolve()
            require(path.parent==project.directory/'analysis_runs' and path.name==run_id,'ANALYSIS_SELECTION_FOREIGN','Чужой каталог расчёта.')
            plan=verified_summary(path/'plan.json')
            require(plan.get('workspace_uuid')==project.meta('id') and plan['run_id']==run_id,
                'ANALYSIS_SELECTION_FOREIGN','Чужой план восстановления.')
            if kind=='analysis_run':
                require((project.directory/value['path']).resolve()==path,'ANALYSIS_SELECTION_FOREIGN','Чужой путь регистрации.')
            else:
                expected=plan['profiles'].get(value['kind'])
                require(expected==dict(id=key,content_id=identity(value['profile'])),
                    'ANALYSIS_SELECTION_FOREIGN','Профиль восстановления не совпадает с закреплённым планом.')
            if project.get(kind,key) is None:project.put(kind,key,value)


def child(folder):
    import ctypes,traceback
    from .analysis_selection_execute import SelectionWorkspace,recalculate_selection,continue_selection
    folder=Path(folder);request=read(folder/'request.json');parent=request['parent_pid']
    require(os.getppid()==parent,'ANALYSIS_SELECTION_OWNER','Изменился владелец расчёта.')
    if sys.platform.startswith('linux'):
        require(ctypes.CDLL(None).prctl(1,signal.SIGTERM)==0,'ANALYSIS_SELECTION_OWNER','Не закреплено завершение вместе с владельцем.')
        require(os.getppid()==parent,'ANALYSIS_SELECTION_OWNER','Владелец расчёта завершился.')
    workspace=SelectionWorkspace.__new__(SelectionWorkspace)
    workspace.directory=Path(request['directory']).resolve();workspace.uuid=request['workspace_uuid']
    workspace.pid=os.getpid();workspace.lock=os.fdopen(request['lock_fd'],'a+b',closefd=False);workspace.owner=None;workspace.pending=[]
    base_guard=workspace.guard
    def guard():
        require(os.getppid()==parent,'ANALYSIS_SELECTION_OWNER','Владелец расчёта завершился.');base_guard()
    workspace.guard=guard
    original_put=workspace.put
    def put(kind,key,value):
        result=original_put(kind,key,value)
        atomic_json(folder/'intents.json',dict(workspace_uuid=workspace.uuid,rows=workspace.pending))
        return result
    workspace.put=put
    root=Path(request['source_run']).resolve()
    require(root.parent==workspace.directory/'analysis_runs','ANALYSIS_SELECTION_FOREIGN','Исходный запуск другого workspace.')
    check_binding(request['source_plan']);workspace.guard()
    def progress(**value):print(json.dumps(value,ensure_ascii=False,allow_nan=False),flush=True)
    try:
        if request.get('operation')=='XY_QC':
            from .analysis_xy_qc_jobs import execute as qc_execute
            args=request['arguments'];result=qc_execute(workspace,root,args['action'],args,progress=progress)
        elif request['cohort'] is None:result=continue_selection(root,control=workspace.guard,progress=progress)
        else:result=recalculate_selection(workspace,root,request['cohort'],progress=progress)
        atomic_json(folder/'result.json',dict(state='RETURNED',result=result))
    except BaseException as error:
        atomic_json(folder/'result.json',dict(state='FAILED',error=str(error),traceback=traceback.format_exc()));raise


if __name__=='__main__':
    assert len(sys.argv)==3 and sys.argv[1]=='--child'
    child(sys.argv[2])
