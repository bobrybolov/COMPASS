"""Frozen-intent execution admission; the original engines own checkpoints."""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import experiment_manager as E, experiment_state as S, learning_route as R
from .analysis_contracts import sealed, verify_sealed
from .core import MODEL_SHA256, TARGETS, RouteError, atomic_json, atomic_bytes, file_hash
from .remote_contracts import RemoteError, digest, read_json, require, sha256
from . import learning_route_calibration as C

SCHEMA='compass.training-route-execution/1'
TERMINAL='compass.training-route-terminal/1'
PROOF='compass.training-route-server-admission/1'
REPORT='compass.training-route-preflight/1'
FINAL_STATES=('COMPLETE','PARTIAL','NO_INNER_GAIN','CANCELLED')
GIB=1024**3


def _open(experiment,op,*,writable=False):
    experiment=Path(experiment).resolve()
    row=R.read_intent(experiment,op);p=row['plan'];intent=row['intent']
    root=experiment/intent['run_directory']
    if writable:
        from .server.qualification import code_identity
        S.writable(S.read(experiment),experiment)
        require(row['availability']=='LOCAL_PLAN_VERIFIED' and intent['source_hash']==code_identity()
                and p.get('route_execution_contract')==SCHEMA,'LEARNING_ROUTE_IMMUTABLE','Для исполнения нужен план текущей immutable-сборки. Закрепите новый план; старый сохранён.')
    return root,intent,p


def _state_path(root,p):
    return root/('run.json' if p['schema']=='czi-route.fixed-real-training/1' else 'status.json')


@contextmanager
def _lock(root):
    with (root/'route-execution.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def _read(path,default=None):
    return read_json(path) if path.is_file() else default


def _budget(root,intent,*,create=False):
    path=root/'budget.json'
    if not path.exists() and create:
        started=time.time()
        atomic_json(path,dict(started_at=started,deadline=started+intent['execution_intent']['maximum_seconds'],extensions=[]))
    return _read(path)


def _config(intent,configuration):
    expected=intent['execution_intent']['profile']
    require(expected is not None,'LEARNING_ROUTE_SERVER_REQUIRED','Выберите сохранённый профиль совместимого сервера до закрепления плана.')
    path=Path(expected).expanduser().resolve()
    require(configuration is None or Path(configuration).resolve()==path,'LEARNING_ROUTE_SERVER_CHANGED','Выбран другой профиль сервера.')
    cfg=read_json(path)
    require(cfg.get('mode') in ('SSH','LOOPBACK_TEST') and cfg.get('expected_server') and cfg.get('expected_workspace')
            and cfg.get('token_file') and Path(cfg['token_file']).expanduser().is_file(),
            'LEARNING_ROUTE_SERVER_REQUIRED','Выберите сохранённый профиль совместимого сервера до закрепления плана.')
    if cfg['mode']=='LOOPBACK_TEST':
        from urllib.parse import urlparse
        require(urlparse(cfg['url']).hostname in ('127.0.0.1','localhost','::1') and intent['request']['environment']=='SYNTHETIC',
                'TEST_SERVER_REQUIRED','LOOPBACK_TEST требует явный fixture server.')
    return dict(path=str(path),sha256=file_hash(path),server_id=cfg['expected_server'],workspace_id=cfg['expected_workspace'])


def _python(intent,python):
    full=intent['request']['model_engine']=='FULL_CPSAM' and intent['execution_intent']['location']=='LOCAL'
    if full and python is None:
        python=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
    path=Path(python or sys.executable).expanduser().absolute()
    require(path.is_file(),'LEARNING_ENVIRONMENT','Выберите полную среду Cellpose для локальной проверки/применения.')
    if not full:
        runtime=dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM') if intent['execution_intent']['location']=='LOCAL' else dict(device='SERVER_QUALIFIED_RUNTIME')
        return str(path),runtime
    source=str(Path(__file__).resolve().parents[1])
    proc=subprocess.run([str(path),'-B','-c','import sys,json;sys.path.insert(0,sys.argv[1]);from czi_route.full_cellpose import runtime_check;print(json.dumps(runtime_check(2)))',source],
        capture_output=True,text=True,timeout=60,env=dict(os.environ,PYTHONNOUSERSITE='1',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1'))
    require(proc.returncode==0,'LEARNING_ENVIRONMENT','Выберите полную среду Cellpose для локальной проверки/применения.',detail=proc.stderr[-1500:])
    return str(path),json.loads(proc.stdout.splitlines()[-1])


def _resource(root,intent,p):
    local=intent['execution_intent']['location']=='LOCAL'
    full=intent['request']['model_engine']=='FULL_CPSAM'
    free=shutil.disk_usage(root).free
    available_ram=None
    if Path('/proc/meminfo').is_file():
        from .server.resources import available_RAM
        available_ram=available_RAM()
    min_ram=256*1024**2;required=64*1024**2;server_estimate=None
    if full:
        from .server.storage import workspace_storage
        workspace_storage(root,require_disk=True)
        if intent['recipe_id']==R.MULTI:
            entry=read_json(root/'resource-estimate.json')
            required=entry['required_bytes'];server_estimate=entry.get('server_full_state_budget')
        elif intent['recipe_id']==R.XY:
            from .xy_local import disk_budget
            required=disk_budget(p['mode'],len(p['targets']),Path(p['base_checkpoint']).stat().st_size)['required_bytes']
        elif intent['recipe_id']==R.ADAPTIVE3D:required=p['disk']['peak_bytes']
        else:required=p['resources']['initial_free_disk_required']
        # Count existing output bytes only against the output estimate.
        # Frozen pool/raw closure already consumed disk and cannot be used
        # as credit for new checkpoint or flow generation.
        outputs=[root/'targets',*(root/t for t in intent['targets']),root/'returns']
        owned=sum(f.stat().st_size for d in outputs for f in d.rglob('*') if f.is_file() and not f.is_symlink())
        weight=(read_json(root/'resource-estimate.json')['initial_weights_bytes'] if intent['recipe_id']==R.MULTI
                else Path(p['base_checkpoint']).stat().st_size)
        cache=0
        if intent['recipe_id']==R.MULTI:
            for s in p['sources']:
                z,y,x=s['geometry']['shape_zyx'];cache+=17*z*y*x
                if p['route']=='ORTHOGONAL':cache+=17*min(8,y)*z*x+17*min(8,x)*z*y
        # One additional immutable registration copy per channel.
        required=max(2*GIB,required+len(intent['targets'])*weight+(cache if local else 0)-owned)
        if local:
            min_ram=max(512*1024**2,min(6*GIB,3*weight+GIB),p.get('minimum_available_RAM_bytes',0),
                        (p.get('resources') or {}).get('minimum_available_bytes',0))
    require(free>=required,'LEARNING_DISK','Нет запаса диска для полного состояния, моделей и временной записи.',required_bytes=required,available_bytes=free)
    require(not local or available_ram is not None and available_ram>=min_ram,'LEARNING_MEMORY_WAIT','Недостаточно доступной памяти для исполнения.',required_bytes=min_ram,available_bytes=available_ram)
    return dict(local_free_bytes=free,local_required_bytes=required,available_RAM_bytes=available_ram,
                minimum_RAM_bytes=min_ram if local else None,server_full_state_estimate_bytes=server_estimate,
                gradient_ETA_seconds=None,validation_ETA_seconds=None,Z_state='WAIT_Z_ASSEMBLY' if intent['route']=='XY' else 'NOT_APPLICABLE',
                CHECK_state='SEPARATE_GENERATION',traffic_bytes=None,estimated_not_measured=True)


def _server_preview(root,p,cfg_ref):
    """Read-only capability and resource probe on the explicitly selected profile."""
    from .remote_connection import Tunnel
    from .remote_client import Client
    from .learning_remote import _profiles
    cfg=read_json(cfg_ref['path']);url=cfg['url'];tunnel=None
    try:
        if cfg['mode']=='SSH':
            tunnel=Tunnel(cfg['ssh'],root/'route-preflight-ssh.log');url=tunnel.start()
        client=Client(url,Path(cfg['token_file']).expanduser().read_text().strip(),root/'remote-preflight',
                      expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'])
        client.connect();client.bound()
        if cfg['mode']=='LOOPBACK_TEST':require(client.snapshot['test_server'],'TEST_SERVER_REQUIRED','LOOPBACK_TEST требует явный fixture server.')
        resumed=(root/'remote-state.json').exists() or any((root/'remote-commands').glob('*.json'))
        profiles=_profiles(client,p,allow_empty=resumed)
        resources=client.request('GET','/v1/application-capacity')
        need=read_json(root/'resource-estimate.json')['server_full_state_budget'] if p['model_engine']=='FULL_CPSAM' else 64*1024**2
        if not resumed:
            require(resources['storage']['free_bytes']>=need,'LEARNING_DISK','Нет запаса диска для полного состояния, моделей и временной записи.',required_bytes=need,available_bytes=resources['storage']['free_bytes'],location='REMOTE')
        if p['model_engine']=='FULL_CPSAM':
            require(not resources['storage']['memory_backed'],'LEARNING_DISK','Нет запаса диска для полного состояния, моделей и временной записи.')
            if not resumed:
                viable=[]
                for q in profiles:
                    b=q.get('resources',{}).get('FINETUNE_EXPERIMENT')
                    for g in resources['GPU']:
                        if b and g['uuid']==q.get('gpu_uuid') and resources['available_RAM_bytes']>=b['min_available_RAM_bytes'] and g['free_VRAM_bytes']>=b['min_free_VRAM_bytes']:
                            viable.append(q['id'])
                require(viable,'LEARNING_RESOURCE_WAIT','Нет свободного совместимого вычислительного профиля.')
        return dict(server_id=cfg_ref['server_id'],workspace_id=cfg_ref['workspace_id'],source_hash=client.expected_source,
                    profiles=[q['id'] for q in profiles],available_disk_bytes=resources['storage']['free_bytes'],
                    available_RAM_bytes=resources['available_RAM_bytes'],GPU=resources['GPU'],jobs=resources['jobs'],observed_at=resources['observed_at'])
    finally:
        if tunnel:tunnel.close()


def verify_admission(root,p,intent=None):
    root=Path(root);path=root/'route-admission.json'
    require(path.is_file(),'LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    value=verify_sealed(read_json(path),SCHEMA)
    require(value['plan_sha256']==digest(p) and value['operation_id']==p['run_id'] and value['CHECK_arrays_read']==0
            and (intent is None or value['intent_id']==intent['id'] and value['location']==intent['execution_intent']['location']),
            'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    require(set(value['calibration_ids'])==set(intent['targets'] if intent else p.get('targets',TARGETS)),
            'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    for target,sha in value['calibration_ids'].items():
        require(C.verify_target(root/'calibration'/(target+'.json'),p,target)['id']==sha,
                'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    cfg=value['configuration']
    if cfg:require(file_hash(Path(cfg['path']))==cfg['sha256'],'LEARNING_ROUTE_SERVER_CHANGED','Выбран другой профиль сервера.')
    return value


def _preflight(root,intent,p,*,python=None,configuration=None):
    # This file is the last live preview, never the admission. A failed or
    # interrupted new check must not resurrect READY on the next poll/reopen.
    # Preserve the last preview separately and leave admitted jobs intact.
    previous=root/'route-preflight.json'
    if previous.is_file() and not (root/'route-admission.json').exists():
        os.replace(previous,root/'route-preflight.previous.json')
    location=intent['execution_intent']['location'];recipe=intent['recipe_id']
    require(location=='LOCAL' or recipe==R.MULTI,'LEARNING_ROUTE_LEGACY_LOCAL','Этот исторический рецепт выполняется в локальном штатном исполнителе. Для сервера выберите межпроектный рецепт.')
    config=_config(intent,configuration) if location=='REMOTE' else None
    py,runtime=_python(intent,python)
    resources=_resource(root,intent,p)
    if (root/'route-admission.json').exists():
        existing=verify_admission(root,p,intent)
        require(existing['python']==py and existing['runtime']==runtime and existing['configuration']==config,
                'WAIT_RESUME_COMPATIBILITY','Среда продолжения не совпала с исходным допуском. Нужен совместимый full state или новый warm start.')
    calibration={t:C.freeze_target(root,p,t) for t in intent['targets']} if recipe==R.MULTI else C.legacy(root,intent,p)
    observed=_server_preview(root,p,config) if config else None
    max_inferences={t:11*sum(len(f['validation']) for f in intent['fold_plan'][t])*len(p.get('initializations',{}).get(t,[None])) for t in intent['targets']}
    report=sealed(dict(schema=REPORT,intent_id=intent['id'],plan_sha256=digest(p),python=py,runtime=runtime,
        configuration=config,server=observed,resources=resources,profiles=calibration,
        maximum_validation_inferences=max_inferences,state='READY',CHECK_arrays_read=0,observed_at=time.time()))
    atomic_json(root/'route-preflight.json',report)
    return report


def server_proof(root,p,target):
    a=verify_admission(root,p)
    require(a['location']=='REMOTE','LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    return sealed(dict(schema=PROOF,intent_id=a['intent_id'],plan_sha256=digest(p),operation_id=p['run_id'],
                       target=target,calibration_id=a['calibration_ids'][target],CHECK_arrays_read=0))


def verify_server_proof(root,p,target):
    root=Path(root);a=verify_sealed(read_json(root/'route-server-admission.json'),PROOF)
    require(a['plan_sha256']==digest(p) and a['operation_id']==p['run_id'] and a['target']==target and a['CHECK_arrays_read']==0
            and C.verify_target(root/'calibration'/(target+'.json'),p,target)['id']==a['calibration_id'],
            'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    return a


def _env():
    uid=os.getuid()
    return dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(uid),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(uid)+'/bus')


def _service(root):
    from .learning_dispatch import service
    marker=_read(root/'dispatch-intent.json')
    if marker is None:return False
    active=marker['active'];unit=active['unit']
    require(unit.startswith('compass-learning-route-'+root.name+'-s'),'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    result=service(unit,active['system'],_env())
    require(result is not None,'LEARNING_LAUNCH_UNKNOWN','Состояние прежнего сервиса неизвестно. Повторная отправка удерживается.')
    return result


def _owner(root):
    for name in ('route-worker.lock','owner.lock'):
        path=root/name
        if path.exists():
            with path.open('a+b') as f:
                try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:return True
    return False


def preflight(experiment,op,*,python=None,configuration=None):
    root,intent,p=_open(experiment,op,writable=True)
    with _lock(root):
        require(not _service(root) and not _owner(root),'LEARNING_ALREADY_RUNNING','Запуск уже выполняется.')
        require(not (root/'route-terminal.json').exists(),'LEARNING_ROUTE_TERMINAL','Завершённый запуск не переисполняется.')
        existing=_read(root/'route-admission.json')
        return _preflight(root,intent,p,python=python or (existing or {}).get('python'),configuration=configuration)


def _admit(root,intent,p,*,python=None,configuration=None):
    previous=_read(root/'route-admission.json')
    if previous:
        a=verify_admission(root,p,intent)
        if python is not None:require(str(Path(python).expanduser().absolute())==a['python'],'WAIT_RESUME_COMPATIBILITY','Среда продолжения не совпала с исходным допуском. Нужен совместимый full state или новый warm start.')
        _preflight(root,intent,p,python=a['python'],configuration=configuration)
        return a
    pre=_preflight(root,intent,p,python=python,configuration=configuration)
    a=sealed(dict(schema=SCHEMA,intent_id=intent['id'],operation_id=p['run_id'],plan_sha256=digest(p),
        location=intent['execution_intent']['location'],python=pre['python'],runtime=pre['runtime'],
        configuration=pre['configuration'],calibration_ids={t:v['id'] for t,v in pre['profiles'].items()},
        preflight_id=pre['id'],admitted_at=time.time(),CHECK_arrays_read=0))
    atomic_json(root/'route-admission.json',a)
    return a


def _write_control(root,command):
    with (root/'control.lock').open('a+b') as control_lock:
        fcntl.flock(control_lock,fcntl.LOCK_EX)
        old=read_json(root/'control.json')
        require(old['intent']!='CANCEL' or command=='CANCEL','LEARNING_CANCELLED','Отменённый запуск не возобновляется.')
        atomic_json(root/'control.json',dict(old,intent=command,sequence=old['sequence']+1))


def _ready(root,intent,p,*,python=None,configuration=None,extend_seconds=None):
    """Admission and launch reservation under route lock."""
    require(not _service(root) and not _owner(root),'LEARNING_ALREADY_RUNNING','Запуск уже выполняется.')
    require(not (root/'route-terminal.json').exists() and read_json(root/'control.json')['intent']!='CANCEL',
            'LEARNING_ROUTE_TERMINAL','Завершённый запуск не переисполняется.')
    state=read_json(_state_path(root,p))
    if state['state'] in FINAL_STATES:
        terminal(root,intent,p);raise RemoteError('LEARNING_ROUTE_TERMINAL','Завершённый запуск не переисполняется.')
    a=_admit(root,intent,p,python=python,configuration=configuration)
    b=_budget(root,intent,create=True)
    if extend_seconds is not None:
        require(type(extend_seconds) is int and 60<=extend_seconds<=604800,'LEARNING_BUDGET','Неверное явное продление.')
        now=time.time();b['extensions'].append(dict(previous_deadline=b['deadline'],at=now,seconds=extend_seconds))
        b['deadline']=max(now,b['deadline'])+extend_seconds
        atomic_json(root/'budget.json',b)
    if time.time()>=b['deadline']:
        atomic_json(_state_path(root,p),dict(state,state='PAUSED_LIMIT'))
        raise RemoteError('LEARNING_BUDGET_EXPIRED','Лимит исчерпан. Задайте явное продление.')
    if state['state']=='FROZEN':atomic_json(_state_path(root,p),dict(state,state='PENDING'))
    _write_control(root,'RUN')
    return a,b


def launch(experiment,op,*,python=None,configuration=None,extend_seconds=None):
    root,intent,p=_open(experiment,op,writable=True)
    with _lock(root):
        a,b=_ready(root,intent,p,python=python,configuration=configuration,extend_seconds=extend_seconds)
        return _dispatch(root,experiment,op,intent,a,b)


def _dispatch(root,experiment,op,intent,a,b):
    entry=root/'route-entry.py';source=Path(__file__).resolve().parents[1]
    data='import sys\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(source))+')\nfrom czi_route.learning_route_execution import worker\nworker(Path('+repr(str(Path(experiment).resolve()))+'),'+repr(op)+')\n'
    if entry.exists():require(entry.read_text()==data,'LEARNING_SOURCE_CHANGED','Нужна исходная immutable-сборка.')
    else:atomic_bytes(entry,data.encode())
    system=os.getuid()==0
    unit='compass-learning-route-'+op+'-s'+str(read_json(root/'control.json')['sequence'])
    full=intent['request']['model_engine']=='FULL_CPSAM' and a['location']=='LOCAL'
    command=['systemd-run']+([] if system else ['--user'])+['--unit='+unit,
        '--property=RuntimeMaxSec='+str(max(60,int(b['deadline']-time.time())+60)),
        '--property=KillMode=control-group','--property=TimeoutStopSec=60','--property=MemoryMax='+('6G' if full else '2G'),
        '--property=MemorySwapMax=2G','--property=CPUQuota=200%','--property=Nice=10',
        '--setenv=PYTHONNOUSERSITE=1','--setenv=OMP_NUM_THREADS=2','--setenv=OPENBLAS_NUM_THREADS=1',
        '--setenv=PYTHONPATH='+str(source)]
    for k in ('HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME'):
        if k in os.environ:command.append('--setenv='+k+'='+os.environ[k])
    command.extend([a['python'],'-B',str(entry)])
    from .learning_dispatch import dispatch
    dispatch(root,command,dict(operation='TRAIN_ROUTE',unit=unit,system=system,python=a['python']),_env())
    return unit


def control(experiment,op,command):
    require(command in ('PAUSE','CANCEL'),'LEARNING_CONTROL','Неизвестное действие.')
    root,intent,p=_open(experiment,op,writable=True)
    with _lock(root):
        require(not (root/'route-terminal.json').exists(),'LEARNING_ROUTE_TERMINAL','Завершённый запуск не переисполняется.')
        live=_service(root) or _owner(root)
        state=read_json(_state_path(root,p))
        if not live and state['state'] in FINAL_STATES:
            terminal(root,intent,p);return
        _write_control(root,command)
        if not live:
            if intent['execution_intent']['location']=='REMOTE' and ((root/'remote-state.json').exists() or any((root/'remote-commands').glob('*.json'))):
                # Reconcile previously accepted jobs, never claim offline
                # cancellation delivered. Start receiver without new submit.
                a=verify_admission(root,p,intent)
                atomic_json(_state_path(root,p),dict(state,state='WAIT_CONNECTION',reason='REMOTE_CONTROL_REQUIRES_RECONCILIATION'))
                _dispatch(root,experiment,op,intent,a,_budget(root,intent))
            else:
                atomic_json(_state_path(root,p),dict(state,state='CANCELLED' if command=='CANCEL' else 'PAUSED'))
                if command=='CANCEL':terminal(root,intent,p)


def boundary(root):
    requested=read_json(root/'control.json')['intent'];b=read_json(root/'budget.json')
    if requested=='CANCEL':return 'CANCELLED'
    if requested=='PAUSE':return 'PAUSED'
    if time.time()>=b['deadline']:return 'PAUSED_LIMIT'
    return None


def _legacy_fixed50(root):
    """Apply the absolute deadline to the old supervisor's control file."""
    from .real_training import supervise
    done=threading.Event();expired=threading.Event();signal_pause=threading.Event()
    def watch():
        while not done.wait(.2):
            if boundary(root)=='PAUSED_LIMIT':
                expired.set();_write_control(root,'PAUSE');return
            if signal_pause.is_set():
                _write_control(root,'PAUSE');return
    watcher=threading.Thread(target=watch,daemon=True);watcher.start()
    # Do not terminate a child mid-checkpoint. The inherited worker reads
    # PAUSE at the update boundary.
    old=signal.getsignal(signal.SIGTERM) if threading.current_thread() is threading.main_thread() else None
    if old is not None:signal.signal(signal.SIGTERM,lambda *_:signal_pause.set())
    try:supervise(root)
    finally:
        done.set();watcher.join()
        if old is not None:signal.signal(signal.SIGTERM,old)
        if expired.is_set():
            state=read_json(root/'run.json')
            if state['state']=='PAUSED':atomic_json(root/'run.json',dict(state,state='PAUSED_LIMIT'))


def worker(experiment,op,*,provider=None):
    root,intent,p=_open(experiment,op,writable=True)
    a=verify_admission(root,p,intent)
    require(Path(sys.executable).absolute()==Path(a['python']).absolute(),'WAIT_RESUME_COMPATIBILITY','Среда продолжения не совпала с исходным допуском. Нужен совместимый full state или новый warm start.')
    prior=_read(root/'route-terminal.json')
    if prior:return terminal(root,intent,p)
    with (root/'route-worker.lock').open('a+b') as own:
        fcntl.flock(own,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=read_json(_state_path(root,p))
        if state['state'] in FINAL_STATES:return terminal(root,intent,p)
        attempt=root/'route-attempts'/(str(read_json(root/'control.json')['sequence'])+'.json')
        start=time.time();atomic_json(attempt,dict(admission_id=a['id'],started_at=start,state='RUNNING'))
        def progress(**v):
            if v.get('target'):atomic_json(root/'progress'/(v['target']+'.json'),dict(v,at=time.time()))
        try:
            if a['location']=='LOCAL' and intent['request']['model_engine']=='FULL_CPSAM':
                from .full_cellpose import runtime_check
                require(runtime_check(2)==a['runtime'],'WAIT_RESUME_COMPATIBILITY','Среда продолжения не совпала с исходным допуском. Нужен совместимый full state или новый warm start.')
            if a['location']=='REMOTE':
                from .learning_remote import drive
                drive(root,provider=provider,configuration=a['configuration']['path'],phase='TRAIN')
            elif intent['recipe_id']==R.MULTI:
                from .learning_run import execute
                execute(root,runtime=a['runtime'],external_intent=lambda:boundary(root))
            elif intent['recipe_id']==R.XY:
                from .xy_local import execute
                runtime=dict(a['runtime'],source_hash=p['source_hash'],TF32=False,compile=False) if intent['request']['environment']=='REAL' else None
                execute(root,runtime=runtime,external_intent=lambda:boundary(root),external_progress=progress)
            elif intent['recipe_id']==R.ADAPTIVE3D:
                from .adaptive_local import supervise
                supervise(root,external_intent=lambda:boundary(root),external_progress=progress)
            else:_legacy_fixed50(root)
        except BaseException as error:
            state=read_json(_state_path(root,p))
            if state['state'] not in (*FINAL_STATES,'WAIT_CONNECTION','FAILED','WAIT_RESOURCE','PAUSED_DISK'):
                disconnected=a['location']=='REMOTE' and getattr(error,'code',None) in ('REMOTE_UNAVAILABLE','REMOTE_OUTCOME_UNKNOWN','COMMAND_RECONCILE_REQUIRED','SSH_CONNECTION_FAILED','SSH_CONNECTION_TIMEOUT')
                atomic_json(_state_path(root,p),dict(state,state='WAIT_CONNECTION' if disconnected else 'FAILED',error=str(error)))
            raise
        finally:
            state=read_json(_state_path(root,p))
            atomic_json(attempt,dict(admission_id=a['id'],started_at=start,finished_at=time.time(),state=state['state']))
        if state['state'] in FINAL_STATES:return terminal(root,intent,p)
        return state


def _ref(root,path,*,verified_sha256=None):
    path=Path(path)
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
            'LEARNING_ROUTE_BINDING','Недопустимый каталог плана.')
    return dict(file=str(path.relative_to(root)),sha256=verified_sha256 or file_hash(path),bytes=path.stat().st_size)


def _legacy_registration(root,intent,p,target,card,report_path):
    """Promote real legacy weights only with the exact frozen W/GT bindings.
    Own-engine SYN phantoms are never registered as modern analytical parents.
    """
    if intent['request']['environment']=='SYNTHETIC':return None
    from .learning_catalog_contracts import supplement,read_evidence
    experiment=root.parents[3];value=E.read(experiment)
    require(value['experiment_id']==intent['experiment_id'],'LEARNING_ROUTE_BINDING','План исполнителя не совпал с подтверждённым маршрутом.')
    mapping=intent['legacy']['source_map'][target]
    require(set(mapping)==set(card.get('source_TRAIN',card.get('sources',[]))),
            'LEARNING_MODEL_LINEAGE','История TRAIN предшественника не совпала.')
    frozen={r['id']:r for r in intent['source_bindings']}
    # The L02 source binding is deliberately independent of CHECK edits.
    sources=[]
    for sid in mapping.values():
        source=value['sources'][sid]
        require(source['role']=='TRAIN' and source['target']==target and R.source_binding(source)==frozen[sid],
                'LEARNING_MODEL_LINEAGE','История TRAIN предшественника не совпала.')
        E.checked(experiment,source['data']);sources.append(source)
    folder=report_path.parent
    weights=E.capture(experiment,folder/'last_model.pt',expected_sha256=card['sha256'],immutable=True)
    descriptor=E.capture(experiment,folder/'model_manifest.json')
    members=sorted({s['biological_unit_id'] for s in sources})
    refs=[E.capture(experiment,f) for f in (report_path,folder/'model_manifest.json',_state_path(root,p),
            root/'calibration'/(target+'.json'),root/('plan.json' if intent['recipe_id']==R.FIXED50 else 'launch-plan.json'),Path(p['input_manifest']))]
    from .adaptive_data import train_closure
    from .real_training_data import checked_file
    ip=Path(p['input_manifest'])
    for desc in train_closure(read_json(ip)).values():
        refs.append(E.capture(experiment,checked_file(ip.parent,desc),expected_sha256=desc['sha256']))
    for source in sources:
        refs.append(source['data']);proof=read_evidence(experiment,source)
        if proof:refs.extend([source['catalog_evidence'],*proof['files']])
    proof=supplement(experiment,kind='MODEL',original=dict(weights_sha256=weights['sha256'],card_sha256=descriptor['sha256']),
        files=list({r['sha256']:r for r in refs}.values()),facts=dict(epochs=card['epochs'],updates=card['updates'],
            current_TRAIN=[dict(registered_source_id=s['id'],data_sha256=s['data']['sha256'],project_id=s['project_id'],scene_id=s['scene_id']) for s in sources],
            source_TRAIN=sorted(mapping),ancestry='KNOWN',CHECK_algorithm_selection=False,CHECK_human_use='UNKNOWN'),missing=[])
    row=dict(experiment_id=value['experiment_id'],target=target,route=intent['route'],parent_model_id=None,selection_model_ids=[],
        weights=weights,card=descriptor,model_engine='FULL_CPSAM',data_environment='REAL',
        exposure=dict(source_identities=sorted({s['native_identity'] for s in sources}),biological_units=members,history_known=True),
        trained_biological_units=members,run_id=p['run_id'],model_kind=card['model_kind'],status='FINAL_MODEL_READY',
        runtime=card.get('runtime',{}),profile_sha256=card.get('profile_sha256',card.get('protocol_sha256')),
        origin='CATALOG_VERIFIED_EVIDENCE_V1',catalog_evidence=proof,history_reason='VERIFIED_FROZEN_ROUTE_TRAIN',scientific_qualification=False)
    existing=next((mid for mid,m in value['models'].items() if m['run_id']==p['run_id'] and m['target']==target
        and m['card']['sha256']==descriptor['sha256']),None)
    return existing or E.register_model(experiment,row)[0]


def _target_report(recipe,target):
    if recipe==R.FIXED50:return Path(target)/'terminal.json'
    return Path('targets')/target/('adaptive-report.json' if recipe==R.ADAPTIVE3D else 'training-report.json')


def _terminal_target(root,intent,p,target,*,catalogue=None):
    """Validate the engine's own terminal contract before reporting readiness."""
    from . import learning_models as M
    from .learning_epoch_history import audit
    recipe=intent['recipe_id']
    report_path=root/_target_report(recipe,target)
    folder=report_path.parent
    if not report_path.is_file():return None
    report=read_json(report_path);card=report.get('model')
    if recipe==R.MULTI:
        calibration=C.verify_target(root/'calibration'/(target+'.json'),p,target)
        require(report.get('calibration_sha256')==calibration['id'],'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
        if report['state']=='NO_INNER_GAIN':M.no_gain(folder,p,target)
        else:
            card=M.accept(folder,p)
            require(card['target']==target,'LEARNING_MODEL_BINDING','Отчёт другого плана.')
            require(card['inference_profile_sha256']==calibration['final']['profile_sha256'],
                    'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    elif recipe==R.XY:
        internal=read_json(folder/'plan.json')
        if report['state']=='NO_INNER_GAIN':
            from .learning_route_history import _legacy_xy_no_gain
            _legacy_xy_no_gain(folder,internal,report)
        else:
            from .xy_models import accept
            card=accept(folder,target=target,mode=p['mode'],input_sha256=p['input_sha256'],environment=p['environment_kind'])
    elif recipe==R.ADAPTIVE3D:
        internal=read_json(folder/'plan.json')
        if report['state']=='NO_INNER_GAIN':
            from .adaptive_protocol import AdaptiveController
            require(card is None and report['plan_sha256']==digest(internal) and report['CHECK_arrays_read']==0
                    and AdaptiveController.restore(report['controller']).select()==report['selection']
                    and report['selection']['state']=='NO_INNER_GAIN','LEARNING_MODEL_SELECTION','Не воспроизводится отказ по TRAIN; незавершённость не является отсутствием прироста.')
        else:
            from .adaptive_model import validate_evidence
            validate_evidence(card,internal,report)
            require(read_json(folder/'model_manifest.json')==card and card['sha256']==file_hash(folder/'last_model.pt')
                    and card['target']==target,'LEARNING_MODEL_BINDING','Отчёт другого плана.')
    else:
        if report['state']!='COMPLETE':return None
        card=read_json(folder/'model_manifest.json')
        require(card['schema']=='czi-route.real-fixed-model/1' and card['run_id']==p['run_id'] and card['target']==target
                and card['updates']==report['update']==2500 and card['epochs']==50
                and card['protocol_sha256']==p['protocol_sha256'] and card['input_manifest_sha256']==p['input_manifest_sha256']
                and card['base_checkpoint_sha256']==MODEL_SHA256 and card['CHECK_arrays_read']==0
                and card['sha256']==file_hash(folder/'last_model.pt'),'LEARNING_MODEL_BINDING','Отчёт другого плана.')
    history=audit(report.get('epoch_history',[]))
    actual=report.get('actual_dose')
    if actual is None:
        if history:
            counts={}
            for row in history:counts[row['fold']]=counts.get(row['fold'],0)+row['updates_observed']
            actual=dict(by_stage=counts,search=sum(v for k,v in counts.items() if k!='FINAL'),
                        final=counts.get('FINAL',0),total=sum(counts.values()))
        elif card and recipe==R.FIXED50:actual=dict(by_stage={'FINAL':card['updates']},search=0,final=card['updates'],total=card['updates'])
    require(card is not None or not (folder/'last_model.pt').exists(),'MODEL_PROVENANCE_CONFLICT','Поиск без прироста не является моделью.')
    if card:require(actual is not None and actual['final']==card['updates'],'LEARNING_MODEL_DOSE','Не воспроизводится финальная доза.')
    registered=None
    if card:
        if catalogue is None:
            if recipe==R.MULTI:
                registered=M.register(root.parents[3],root,target)
            else:registered=_legacy_registration(root,intent,p,target,card,report_path)
        elif recipe==R.MULTI or intent['request']['environment']=='REAL':
            # Reopen is read-only. Never re-register a missing model or
            # reconstruct its ancestry from the current project selection.
            descriptor=folder/('model-card.json' if recipe==R.MULTI else 'model_manifest.json')
            descriptor_sha=file_hash(descriptor)
            matches=[m for m in catalogue['models'].values()
                     if m['run_id']==p['run_id'] and m['target']==target
                     and m['weights']['sha256']==card['sha256']
                     and m['card']['sha256']==descriptor_sha]
            require(len(matches)==1,'LEARNING_MODEL_BINDING','Отчёт другого плана.')
            registered=matches[0]['id']
            for key in ('weights','card'):E.checked(root.parents[3],matches[0][key])
    return dict(state='FINAL_MODEL_READY' if card else 'NO_INNER_GAIN',report=_ref(root,report_path),
        # Each engine reader above has already hashed this exact file.
        weights=_ref(root,folder/'last_model.pt',verified_sha256=card['sha256']) if card else None,model_id=registered,
        epochs=card['epochs'] if card else None,dose=actual,
        initial_sha256=intent['initializations'][target]['weights_sha256'],
        parent=intent['initializations'][target]['model_id'],
        current_TRAIN=[s['id'] for s in intent['source_bindings'] if s['target']==target],
        replay_TRAIN=intent['replay_roster'][target],ancestry=intent['inherited_history'][target],
        full_state_location='SERVER_RETAINED_NOT_LOCAL' if intent['execution_intent']['location']=='REMOTE' else 'LOCAL_ENGINE_LEDGER')


def _committed_dose(root,intent,target):
    if intent['recipe_id']==R.FIXED50:
        latest=_read(root/target/'latest.json')
        if latest:return dict(final=latest['update'],search=0,total=latest['update'],basis='CHECKPOINT_COMMITTED')
        return None
    cp=_read(root/'targets'/target/'state.json',{})
    counts={stage:sum(e['updates_observed'] for e in events) for stage,events in cp.get('epoch_history',{}).items()}
    return dict(final=counts.get('FINAL',0),search=sum(v for k,v in counts.items() if k!='FINAL'),total=sum(counts.values()),
                basis='CHECKPOINT_COMMITTED') if counts else None


def _result_state(rows,cancelled):
    n=sum(r['state']=='FINAL_MODEL_READY' for r in rows.values())
    if cancelled:return 'CANCELLED',n
    if n==len(rows):return 'COMPLETE',n
    if all(r['state']=='NO_INNER_GAIN' for r in rows.values()):return 'NO_INNER_GAIN',0
    return 'PARTIAL',n


def terminal_header(receipt,intent,p):
    """Cheap immutable identity check for the monitor and catalogue."""
    done=verify_sealed(receipt,TERMINAL)
    rows=done['targets']
    require(done['operation_id']==p['run_id']==intent['operation_id']
            and done['intent_id']==intent['id'] and done['plan_sha256']==digest(p)
            and type(done['models']) is int and type(done['CHECK_arrays_read']) is int
            and done['CHECK_arrays_read']==0 and done['scientific_qualification'] is False
            and done['fixture'] is (intent['request']['environment']=='SYNTHETIC')
            and set(rows)==set(intent['targets']) and rows
            and (done['state'],done['models'])==_result_state(rows,done['state']=='CANCELLED'),
            'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
    for target,row in rows.items():
        ready=row['state']=='FINAL_MODEL_READY'
        if row['state'] in ('CANCELLED','NOT_RETURNED'):
            require(row['state']==('CANCELLED' if done['state']=='CANCELLED' else 'NOT_RETURNED')
                    and not any(row.get(k) for k in ('report','weights','model_id')),
                    'LEARNING_ROUTE_BINDING','Отчёт другого плана.')
            continue
        expected=_target_report(intent['recipe_id'],target)
        sha256(row['report']['sha256'])
        if ready:sha256(row['weights']['sha256'])
        require((ready or row['state']=='NO_INNER_GAIN' and row.get('model_id') is None)
                and row['report']['file']==str(expected) and bool(row['weights'])==ready
                and (not ready or row['weights']['file']==str(expected.parent/'last_model.pt'))
                and row['initial_sha256']==intent['initializations'][target]['weights_sha256']
                and row['parent']==intent['initializations'][target]['model_id']
                and row['current_TRAIN']==[s['id'] for s in intent['source_bindings'] if s['target']==target]
                and row['replay_TRAIN']==intent['replay_roster'][target]
                and row['ancestry']==intent['inherited_history'][target],
                'LEARNING_ROUTE_BINDING','Отчёт другого плана.')
    return done


def _verify_saved(root,intent,p,receipt):
    """Verify local closure, including received jobs, without contacting a server."""
    done=terminal_header(receipt,intent,p)
    admission=_read(root/'route-admission.json')
    if admission:
        verify_sealed(admission,SCHEMA)
        require(admission['intent_id']==intent['id'] and admission['plan_sha256']==digest(p)
                and admission['id']==done['admission_id'] and admission['calibration_ids']==done['calibration_ids']
                and set(admission['calibration_ids'])==set(intent['targets']),
                'LEARNING_ROUTE_BINDING','Изменена связь плана, запуска или CHECK.')
        for target,identity in admission['calibration_ids'].items():
            require(C.verify_target(root/'calibration'/(target+'.json'),p,target)['id']==identity,
                    'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    else:
        require(done['admission_id'] is None and not done['calibration_ids'] and done['state']=='CANCELLED'
                and all(r['state']=='CANCELLED' for r in done['targets'].values()),
                'LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    engine=read_json(_state_path(root,p))['state']
    require(engine in FINAL_STATES and (engine=='CANCELLED')==(done['state']=='CANCELLED'),
            'LEARNING_ROUTE_TERMINAL','Нет подтверждённого завершения обучения.')
    catalogue=E.read(root.parents[3])
    failures=(_read(root/'model-collection.json',{}) or {}).get('failures',{})
    for target,row in done['targets'].items():
        # Reconstruct missing channels too. A re-sealed partial receipt must
        # not be able to conceal a model, a failed channel or a completed run.
        actual=_terminal_target(root,intent,p,target,catalogue=catalogue)
        if actual is None:
            require(engine!='COMPLETE' and not any(m['run_id']==p['run_id'] and m['target']==target
                    for m in catalogue['models'].values()),'LEARNING_ROUTE_BINDING','Отчёт другого плана.')
            actual=_missing_target(root,intent,target,engine,failures)
        require(actual==row,
                'LEARNING_ROUTE_BINDING','Отчёт другого плана.')
    return done


def _missing_target(root,intent,target,engine,failures):
    return dict(state='CANCELLED' if engine=='CANCELLED' else 'NOT_RETURNED',
                reason=failures.get(target),weights=None,model_id=None,dose=_committed_dose(root,intent,target))


def terminal(root,intent,p):
    root=Path(root);path=root/'route-terminal.json'
    if path.exists():return _verify_saved(root,intent,p,read_json(path))
    state=read_json(_state_path(root,p))
    require(state['state'] in FINAL_STATES,'LEARNING_ROUTE_TERMINAL','Нет подтверждённого завершения обучения.')
    rows={}
    failures=(_read(root/'model-collection.json',{}) or {}).get('failures',{})
    for t in intent['targets']:
        row=_terminal_target(root,intent,p,t)
        if row is None:
            require(state['state']!='COMPLETE','LEARNING_ROUTE_TERMINAL','Нет подтверждённого завершения обучения.')
            row=_missing_target(root,intent,t,state['state'],failures)
        rows[t]=row
    final,n_models=_result_state(rows,state['state']=='CANCELLED')
    b=_budget(root,intent);now=time.time();a=_read(root/'route-admission.json')
    result=sealed(dict(schema=TERMINAL,intent_id=intent['id'],operation_id=p['run_id'],plan_sha256=digest(p),state=final,
        models=n_models,targets=rows,budget=b,finished_at=now,elapsed_wall_seconds=now-b['started_at'] if b else 0,
        admission_id=a['id'] if a else None,calibration_ids=a['calibration_ids'] if a else {},
        CHECK_arrays_read=0,scientific_qualification=False,fixture=intent['request']['environment']=='SYNTHETIC'))
    terminal_header(result,intent,p)
    atomic_json(path,result);return result


def reconcile(experiment,op):
    """After a lost service/terminal acknowledgement, finish only publication."""
    root,intent,p=_open(experiment,op,writable=True)
    with _lock(root):
        require(not _service(root) and not _owner(root),'LEARNING_ALREADY_RUNNING','Запуск уже выполняется.')
        return terminal(root,intent,p)


def verify_receipt(experiment,op):
    root,intent,p=_open(experiment,op)
    require((root/'route-terminal.json').is_file(),'LEARNING_ROUTE_TERMINAL','Нет подтверждённого завершения обучения.')
    return terminal(root,intent,p)


def fixed_after_no_gain(experiment,op):
    """Explicit new fixed100 plan for only the unsuccessful channels.
    Never reuse search weights or silently adopt a later TRAIN revision.
    """
    # The old operation is read-only. Its sealed terminal can seed a new
    # intent even after upgrading COMPASS; execution of the old plan stays
    # pinned. Freeze below revalidates the current writable experiment.
    root,intent,p=_open(experiment,op)
    result=verify_receipt(experiment,op)
    targets=[t for t in intent['targets'] if result['targets'][t]['state']=='NO_INNER_GAIN']
    require(targets and intent['recipe_id'] in (R.MULTI,R.XY),'LEARNING_ROUTE_FIXED_FOLLOWUP',
            'Для этого результата выберите новый маршрут и состав в мастере.')
    r=deepcopy(intent['request']);r['targets']=targets;r['mode']='FIXED_100'
    r['preset']={'LOCAL_XY_ADAPTIVE':'LOCAL_XY_FIXED100','ALL_BASE_ADAPTIVE':'ALL_BASE_FIXED100'}.get(r['preset'],r['preset'])
    r['parents']={t:r['parents'][t] for t in targets};r['replay_projects']={t:r['replay_projects'][t] for t in targets}
    old_sources=[s for s in intent['source_bindings'] if s['target'] in targets]
    if r['source_ids'] is not None:r['source_ids']=[s['id'] for s in old_sources]
    preview=R.preview(experiment,r)
    require(preview['ready'] and preview['source_bindings']==old_sources
            and all(preview['initializations'][t]['weights_sha256']==intent['initializations'][t]['weights_sha256'] for t in targets),
            'LEARNING_ROUTE_FIXED_FOLLOWUP','TRAIN или исходные веса изменились. Проверьте новый состав в мастере.')
    return R.freeze(experiment,preview)


def _monitor_evidence(root,intent,target,progress):
    """Presentation from committed metadata only; no optimizer/weight tensors."""
    import math
    def number(v):return v if type(v) in (int,float) and math.isfinite(v) else None
    recipe=intent['recipe_id'];folder=root/'targets'/target
    state=_read(folder/'state.json',{}) or {}
    if recipe==R.FIXED50:
        state={}
    controllers=[]
    if isinstance(state.get('controller'),dict):controllers.append(('0',state['controller']))
    for key,value in (state.get('candidates') or {}).items():
        if isinstance(value,dict) and isinstance(value.get('controller'),dict):controllers.append((key,value['controller']))
    curves=[]
    for key,c in controllers:
        base=c.get('baseline',{}) or {}
        def baseline_metric(metric):
            value=number(base.get(metric)) if isinstance(base,dict) else None
            if value is None and isinstance(base,dict) and len(base)==2:
                values=[number(x.get(metric)) for x in base.values() if isinstance(x,dict)]
                if len(values)==2 and all(x is not None for x in values):value=sum(values)/2
            return value
        baseline=baseline_metric('AP50')
        events=[]
        for e in c.get('events',[]):
            epoch=number(e.get('epoch'));score=number(e.get('score',e.get('AP50')))
            if epoch is not None and score is not None:
                ap75=number(e.get('AP75'))
                folds=e.get('folds') or {}
                if ap75 is None and isinstance(folds,dict) and len(folds)==2:
                    points=[number(x.get('AP75')) for x in folds.values() if isinstance(x,dict)]
                    if len(points)==2 and all(x is not None for x in points):ap75=sum(points)/2
                events.append(dict(epoch=epoch,AP50=score,AP75=ap75,
                    admissible=e.get('admissible'),action=e.get('action')))
        curves.append(dict(candidate=key,baseline=baseline,baseline_AP75=baseline_metric('AP75'),events=events,state=c.get('state',c.get('state_name'))))
    stages=state.get('stages',state.get('folds',{}));fold=progress.get('fold')
    if not fold and progress.get('stage') in ('FINAL','FINAL_MODEL_READY'):fold='FINAL'
    cp=(stages.get(fold) or {}) if isinstance(stages,dict) and fold else {}
    if not isinstance(cp,dict):cp={}
    checkpoint=cp.get('checkpoint',{}) or {}
    if not isinstance(checkpoint,dict):checkpoint={}
    saved=cp.get('update',progress.get('committed',progress.get('committed_update')))
    if recipe==R.FIXED50:
        latest=_read(root/target/'latest.json',{}) or {}
        saved=latest.get('update',saved)
        checkpoint=latest
    return dict(curves=curves,checkpoint_update=saved,
        checkpoint_sha256=checkpoint.get('sha256',progress.get('checkpoint_sha256')),
        checkpoint_epochs=10,checkpoint_interval_updates=500 if recipe==R.FIXED50 else None,checkpoint_LR=cp.get('lr'))


def receipt_stamp(root,intent,done):
    """Cheap change indicator only. A matching stat never substitutes for SHA."""
    if not done:return None
    paths=[root/n for n in ('route-terminal.json','route-admission.json','status.json','run.json',
                             'model-collection.json','plan.json','launch-plan.json')]
    for target,row in sorted(done['targets'].items()):
        paths.append(root/'calibration'/(target+'.json'))
        report=root/_target_report(intent['recipe_id'],target)
        folder=report.parent
        paths.extend([report,folder/'last_model.pt',folder/'plan.json'])
        descriptor=folder/('model-card.json' if intent['recipe_id']==R.MULTI else 'model_manifest.json')
        paths.extend([descriptor,folder/'model-commit.json',folder/'inference-profile.json'])
        if row.get('model_id') and row.get('weights'):
            objects=root.parents[3]/'objects'
            paths.append(objects/row['weights']['sha256'])
            # Cards are small JSON files. Never read a weight or a large
            # replacement file during the periodic metadata poll.
            try:
                if not descriptor.is_symlink() and descriptor.is_file() and descriptor.stat().st_size<=1024**2:
                    paths.append(objects/file_hash(descriptor))
            except OSError:pass
    signature=[]
    for path in paths:
        try:
            s=path.lstat()
            signature.append([s.st_dev,s.st_ino,s.st_size,s.st_ctime_ns,s.st_mtime_ns])
        except OSError:signature.append(None)
    return digest([done['id'],signature])


def verify_for_monitor(experiment,op):
    root,intent,p=_open(experiment,op)
    receipt=terminal_header(read_json(root/'route-terminal.json'),intent,p)
    before=receipt_stamp(root,intent,receipt)
    _verify_saved(root,intent,p,receipt)
    require(before==receipt_stamp(root,intent,receipt),'LEARNING_ROUTE_BINDING','Отчёт другого плана.')
    return before


def _monitor_preflight(root,intent,p):
    path=root/'route-preflight.json'
    if not path.is_file():return None,False
    try:
        report=verify_sealed(read_json(path),REPORT)
        if (not path.is_symlink() and report.get('state')=='READY'
            and report.get('intent_id')==intent['id'] and report.get('plan_sha256')==digest(p)
            and report.get('CHECK_arrays_read')==0 and set(report['profiles'])==set(intent['targets'])):
            return report,False
    except (OSError,ValueError,TypeError,KeyError,RouteError):
        pass
    # A bad preview can be checked again without losing access to the plan.
    return None,True


def snapshot(root,intent,p):
    """Lightweight live monitor; never opens TRAIN/CHECK arrays or weights."""
    root=Path(root)
    state=_read(_state_path(root,p),dict(state='ARCHIVED_PLAN_ONLY'))
    a=_read(root/'route-admission.json');b=_budget(root,intent)
    done=_read(root/'route-terminal.json')
    if done:terminal_header(done,intent,p)
    active=False;unknown=False
    if root.is_dir() and not done:
        try:active=_service(root) or _owner(root)
        except RemoteError:unknown=True
    if active and state['state'] in ('FROZEN','PENDING','PAUSED'):view='RUNNING'
    elif unknown:view='OUTCOME_UNKNOWN'
    elif done:view=done['state']
    elif not active and state['state'] in FINAL_STATES:view='WAIT_TERMINAL_RECONCILIATION'
    elif not active and state['state'] in ('RUNNING','WAIT_RECEIVE') and (root/'route-admission.json').exists():view='INTERRUPTED'
    else:view=state['state']
    rows={}
    for t in intent['targets']:
        progress=_read(root/'progress'/(t+'.json'),{}) or _read(root/'targets'/t/'progress.json',{})
        if intent['recipe_id']==R.FIXED50:progress=_read(root/t/'progress.json',{})
        term=(done or {}).get('targets',{}).get(t)
        # Metadata-only check on every refresh; explicit reconcile hashes
        # all files once, so a slow disk never blocks or stutters the GUI.
        if term and term.get('weights'):
            w=root/term['weights']['file']
            if not w.is_file() or w.is_symlink() or w.stat().st_size!=term['weights']['bytes']:
                term=dict(term,state='WEIGHTS_MISSING_OR_CHANGED')
        actual=_committed_dose(root,intent,t)
        rows[t]=dict(progress=progress,terminal=term,committed_dose=actual,evidence=_monitor_evidence(root,intent,t,progress))
    if done and any((r['terminal'] or {}).get('state')=='WEIGHTS_MISSING_OR_CHANGED' for r in rows.values()):view='WEIGHTS_MISSING_OR_CHANGED'
    preflight,conflict=_monitor_preflight(root,intent,p)
    return dict(state=view,engine_state=state,active=active,unknown=unknown,admitted=a is not None,
        preflight=preflight,preflight_conflict=conflict,rows=rows,terminal=done,receipt_stamp=receipt_stamp(root,intent,done),control=_read(root/'control.json',{}),
        budget=b,remaining_seconds=max(0,b['deadline']-(done['finished_at'] if done else time.time())) if b else None,
        receive=_read(root/'remote-receive.json'),remote=_read(root/'remote-state.json',{}).get('jobs',{}),
        check_head=_read(root/'CHECK_HEAD.json'),check3d_head=_read(root/'CHECK3D_HEAD.json'),
        evaluation_head=_read(root/'EVALUATION_HEAD.json'),registered=_read(root/'registered-models.json',{}))
