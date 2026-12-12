"""Additional CHECK/application are new bounded work, never new training."""
import fcntl
import os
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from .core import atomic_json,atomic_bytes
from .remote_contracts import read_json,require
from .server.control import Boundary
from .learning_run import plan,alive


def python_for(root):
    root=Path(root);p=plan(root)
    if p['model_engine']=='ANALYTICAL':return sys.executable
    if (root/'launch.json').exists():
        value=read_json(root/'launch.json').get('python')
        if value and Path(value).is_file():return value
    candidate=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
    require(candidate.is_file(),'LEARNING_ENVIRONMENT','Выберите полную среду Cellpose для локальной проверки/применения.')
    return str(candidate)


def execute(root,operation):
    root=Path(root);p=plan(root);require(operation in ('CHECK','APPLY'),'LEARNING_OPERATION','Неизвестная дополнительная работа.')
    from .server.qualification import code_identity
    from .learning_workflow import check_executor,read_check
    expected=check_executor(p,read_check(root)) if operation=='CHECK' else p['source_hash']
    require(expected==code_identity(),'LEARNING_SOURCE_CHANGED','Продолжение требует закреплённую immutable-сборку.')
    from .learning_results import report
    stopped={'value':False};prior=signal.getsignal(signal.SIGTERM);signal.signal(signal.SIGTERM,lambda *_:stopped.update(value=True))
    with (root/'owner.lock').open('a+b') as owner,ExitStack() as locks:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if p['model_engine']=='FULL_CPSAM':
            for name in (Path('/home/ivan/.local/share/compass-czi63x/real-training-resource.lock'),Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock'):
                name.parent.mkdir(parents=True,exist_ok=True);lock=locks.enter_context(name.open('a+b'))
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    atomic_json(root/'status.json',dict(state='WAIT_RESOURCE',phase=operation,models=sum((root/'targets'/t/'model-commit.json').exists() for t in p['targets']),total=len(p['targets'])));return
        def intent():
            if stopped['value']:return 'PAUSED'
            name='application-control.json' if operation=='APPLY' else 'control.json'
            value=read_json(root/name)['intent'];budget=read_json(root/('application-budget.json' if operation=='APPLY' else 'check-budget.json'))
            return 'CANCELLED' if value=='CANCEL' else 'PAUSED' if value=='PAUSE' else 'PAUSED_LIMIT' if time.time()>budget['deadline'] else None
        def boundary():
            value=intent()
            if value:raise Boundary(value)
        def progress(**kw):atomic_json(root/'progress.json',dict(at=time.time(),**kw))
        try:
            atomic_json(root/'status.json',dict(state='RUNNING',phase=operation,models=len(p['targets']),total=len(p['targets'])))
            if operation=='APPLY':
                from .learning_apply import execute as apply
                value=apply(root,external_intent=intent,external_progress=progress)
                state='COMPLETE' if value['completed_units']==value['expected_units'] else 'PARTIAL'
            else:
                from .learning_results import check
                runtime=None
                if p['model_engine']=='FULL_CPSAM':
                    from .full_cellpose import runtime_check
                    runtime=runtime_check(2)
                value=check(root,boundary=boundary,progress=progress,runtime=runtime);state='COMPLETE' if not value['missing'] and value.get('numeric_complete',True) else 'PARTIAL'
                selected=read_check(root);ev=selected.get('evaluation')
                if p['schema'].endswith('/2') and p['route']=='XY' and not (ev and ev['assembly_mode']=='XY_ONLY'):
                    if ev:
                        from .learning_evaluation_report import publish
                        # Publish accepted XY before potentially long 3D
                        # assembly. The paired table can be inspected while
                        # the next phase runs; no second inference is needed.
                        publish(root,boundary=boundary,progress=progress)
                    from .learning_check3d import execute as check3d
                    volume=check3d(root,__import__('czi_route.learning_workflow',fromlist=['check_authority']).check_authority(root,p),boundary=boundary,progress=progress)
                    if not volume['numeric_complete']:state='PARTIAL'
                if ev:
                    from .learning_evaluation_report import publish
                    paired=publish(root,boundary=boundary,progress=progress)
                    if paired['state']!='COMPLETE':state='PARTIAL'
            atomic_json(root/'status.json',dict(state=state,phase=operation,models=len(p['targets']),total=len(p['targets'])))
            report(root)
        except Boundary as error:
            atomic_json(root/'status.json',dict(state=error.state,phase=operation,models=len(p['targets']),total=len(p['targets'])));report(root)
        except BaseException as error:
            atomic_json(root/'status.json',dict(state='FAILED',phase=operation,error=str(error),models=len(p['targets']),total=len(p['targets'])));raise
        finally:signal.signal(signal.SIGTERM,prior)


def launch(root,operation,*,python=None):
    root=Path(root).resolve();p=plan(root);require(not alive(root),'LEARNING_ALREADY_RUNNING','Дождитесь текущей работы.')
    python=python or python_for(root);entry=root/(operation.lower()+'-entry.py');source=Path(__file__).resolve().parents[1]
    text='import sys\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(source))+')\nfrom czi_route.learning_jobs import execute\nexecute(Path('+repr(str(root))+'),'+repr(operation)+')\n'
    atomic_bytes(entry,text.encode());b=read_json(root/('application-budget.json' if operation=='APPLY' else 'check-budget.json'))
    sequence=read_json(root/('application-control.json' if operation=='APPLY' else 'control.json'))['sequence']
    unit='compass-learning-'+operation.lower()+'-'+p['run_id']+'-s'+str(sequence)
    command=['systemd-run']+([] if os.getuid()==0 else ['--user'])+['--unit='+unit,'--property=RuntimeMaxSec='+str(max(60,int(b['deadline']-time.time())+60)),
             '--property=KillMode=control-group','--property=TimeoutStopSec=60','--property=MemoryMax=6G','--property=MemorySwapMax=2G','--property=CPUQuota=200%',
             '--property=Nice=10','--setenv=OPENBLAS_NUM_THREADS=1','--setenv=OMP_NUM_THREADS=2',str(python),'-B',str(entry)]
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    from .learning_dispatch import dispatch
    result=dispatch(root,command,dict(operation=operation,unit=unit,system=os.getuid()==0,python=str(python)),env)
    require(result.returncode==0,'LEARNING_LAUNCH','Не запущена дополнительная работа.',reason=result.stderr[-2000:])
    atomic_json(root/'active-operation.json',dict(operation=operation,unit=unit,system=os.getuid()==0,python=str(python)))


def launch_check(root,*,resume=False,remote_configuration=None,maximum_seconds=86400):
    root=Path(root)
    require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,'LEARNING_BUDGET','Задайте лимит CHECK от минуты до недели.')
    from .learning_workflow import check_executor,read_check
    from .server.qualification import code_identity
    p=plan(root);selection=read_check(root)
    require(check_executor(p,selection)==code_identity(),'LEARNING_SOURCE_CHANGED','Нужна закреплённая сборка CHECK.')
    if selection.get('evaluation'):
        from .learning_evaluation import freshness
        freshness(selection['reference_root'],p,selection)
        if not remote_configuration and any(prof['method']=='U0' for prof in (selection['assembly'] or {}).get('profiles',{}).values()):
            from .xy_volume_useg import verify_environment
            verify_environment(selection['executor'].get('useg_python'))
    from .learning_run import control
    control(root,'RUN')
    from .remote_contracts import digest
    generation=digest(read_json(root/'check-plan.json'));path=root/'check-budget.json'
    previous=read_json(path) if path.exists() else None
    if not previous or plan(root)['schema'].endswith('/1') and not resume or previous.get('generation_id') not in (None,generation):
        if previous:atomic_json(root/'check-budget-history'/(str(previous.get('generation_id','legacy'))+'.json'),previous)
        atomic_json(path,dict(started_at=time.time(),deadline=time.time()+maximum_seconds,extensions=[],generation_id=generation))
    require(read_json(path)['deadline']>time.time(),'LEARNING_BUDGET_EXPIRED','Продлите сохранённый лимит CHECK явно.')
    if remote_configuration:
        from .learning_remote import launch as remote_launch
        return remote_launch(root,remote_configuration,sys.executable,phase='CHECK')
    launch(root,'CHECK')


def launch_apply(root,*,remote_configuration=None):
    root=Path(root)
    if remote_configuration:
        from .learning_remote import launch_application
        return launch_application(root,remote_configuration,sys.executable)
    launch(root,'APPLY')


def extend_check(root,seconds):
    require(type(seconds) is int and 60<=seconds<=604800,'LEARNING_BUDGET','Неверное продление.')
    path=Path(root)/'check-budget.json';b=read_json(path);b['extensions'].append(dict(previous_deadline=b['deadline'],seconds=seconds,at=time.time()))
    b['deadline']=max(time.time(),b['deadline'])+seconds;atomic_json(path,b)
