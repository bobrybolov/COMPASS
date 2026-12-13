"""One owned CPU service per XY workflow; GUI never writes the project database."""
import argparse,fcntl,os,shutil,signal,subprocess,sys,threading,time,uuid
from contextlib import ExitStack
from pathlib import Path
from .core import atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,require,digest
from .xy_protocol import RECIPE,PROFILE,FIXED,ADAPTIVE,targets
from .server.control import Boundary

def disk_budget(mode,count,weight_bytes):
    require(mode in (FIXED,ADAPTIVE) and 1<=count<=3 and weight_bytes>0,'XY_DISK_BUDGET','Неверная оценка диска.')
    # Completed targets keep two full states + final weights; adaptive also
    # retains the best fold-weight pair. Include the next writing generation.
    factor=(22 if mode==ADAPTIVE else 11)+(9 if mode==ADAPTIVE else 7)*(count-1)
    return dict(required_bytes=factor*weight_bytes+2*1024**3,weight_multiple=factor,reserve_bytes=2*1024**3,measured=False)

def alive(root):
    with (Path(root)/'owner.lock').open('a+b') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);return False
        except BlockingIOError:return True

def service_state(root):
    p=Path(root)/'launch.json'
    if not p.exists():return 'NOT_DISPATCHED'
    v=read_json(p);require(v['unit'].startswith('compass-xy-'),'XY_SERVICE','Чужой сервис.')
    command=['systemctl']+([] if v.get('system') else ['--user'])+['show',v['unit'],'--property=ActiveState','--value']
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    try:
        r=subprocess.run(command,capture_output=True,text=True,env=env,timeout=3);state=r.stdout.strip()
        return state if state in ('active','activating','deactivating','failed','inactive') else 'UNKNOWN'
    except (OSError,subprocess.TimeoutExpired):return 'UNKNOWN'

def reconcile(root):
    root=Path(root);state=read_json(root/'status.json')
    if state['state'] in ('PENDING','RUNNING') and not alive(root) and (root/'launch.json').exists():
        service=service_state(root)
        if service in ('failed','inactive'):
            state=dict(state,state='INTERRUPTED',reason='Сервис завершился без terminal записи. Продолжение выполняется явно.');atomic_json(root/'status.json',state)
        elif service=='UNKNOWN':return dict(state,view_state='OUTCOME_UNKNOWN')
    return state

def create(directory,project_id,mode,selected,*,input_path=None,check_path=None,base=None,synthetic=False,seed=42,auto_check=True,no_gain=False,delay=0.,wall_seconds=86400,project_snapshot=None,run_id=None,route_bound=False,catalog_train=None):
    from .server.qualification import code_identity
    selected=targets(selected);require(mode in (FIXED,ADAPTIVE) and type(seed) is int and 0<=seed<2**31-4096,'XY_OPTIONS','Неверные настройки XY.')
    require(type(wall_seconds) is int and 60<=wall_seconds<=604800,'XY_BUDGET','Нужен конечный лимит задания.')
    if run_id is not None:
        from .learning_route import operation_id
        operation_id(run_id)
    root=Path(directory).resolve()/(run_id or str(uuid.uuid4()));root.mkdir(parents=True,exist_ok=False)
    plan=dict(schema='compass.xy-run/1',run_id=root.name,project_id=project_id,mode=mode,targets=selected,seed=seed,
        environment_kind='SYNTHETIC' if synthetic else 'REAL',source_hash=code_identity(),recipe_sha256=digest(RECIPE),profile_sha256=digest(PROFILE),
        maximum_wall_seconds=wall_seconds,auto_check=bool(auto_check),no_gain=bool(no_gain),fixture_delay=float(delay),
        input_manifest=None,input_sha256=digest(dict(fixture='XY',targets=selected)),check_input=None,check_sha256=None,base_checkpoint=None)
    if route_bound:plan['route_execution_contract']='compass.training-route-execution/1'
    atomic_json(root/'status.json',dict(state='PREPARING',models=0,total=len(selected),completed_CHECK=0,expected_CHECK=4*len(selected)))
    try:
        if not synthetic:
            from .xy_data import freeze,validate,scope_from_project
            require(project_snapshot and project_snapshot['project_id']==project_id,'XY_PROJECT_BINDING','Нужна текущая выборка проекта, а не произвольный TRAIN файл.')
            require(not auto_check or check_path,'XY_CHECK_REQUIRED','Для auto-CHECK нужен замороженный CHECK. Иначе выключите auto-CHECK до запуска.')
            require(base and file_hash(Path(base))==MODEL_SHA256,'XY_BASE','Нужны точные исходные cpsam_v2.')
            require(not no_gain and not delay,'XY_FIXTURE_FLAGS','SYN flags запрещены для реального обучения.')
            if catalog_train is not None:
                from .learning_route_freeze import freeze_catalog_train
                experiment,preview=catalog_train
                require(route_bound and not auto_check and not check_path and preview['operation_id']==root.name
                        and preview['targets']==selected and preview['project_ids']==[project_id],
                        'XY_PROJECT_BINDING','TRAIN/CHECK относятся к другому проекту или выборке.')
                frozen=freeze_catalog_train(experiment,preview,project_snapshot,root/'inputs/train')
            else:
                frozen=freeze(input_path,root/'inputs/train',project_id,selected,'TRAIN',scope=scope_from_project(project_snapshot,selected,'TRAIN'))
            require(len({s['W']['sha256'] for s in validate(frozen,'TRAIN')['sources']})==2,'XY_DUPLICATE_TRAIN','Две копии одного W не являются двумя TRAIN.')
            plan.update(input_manifest=str(frozen),input_sha256=file_hash(frozen),base_checkpoint=str(Path(base).resolve()))
            if check_path:
                frozen_check=freeze(check_path,root/'inputs/check',project_id,selected,'CHECK',scope=scope_from_project(project_snapshot,selected,'CHECK'))
                require(not {s['scene_key'] for s in read_json(frozen)['sources']}&{s['scene_key'] for s in read_json(frozen_check)['sources']},'CHECK_TRAINING_FORBIDDEN','Пересечение TRAIN/CHECK.')
                plan.update(check_input=str(frozen_check),check_sha256=file_hash(frozen_check))
        atomic_json(root/'launch-plan.json',plan);atomic_json(root/'control.json',dict(intent='RUN',sequence=1,auto_check=bool(auto_check)))
        atomic_json(root/'status.json',dict(state='PENDING',models=0,total=len(selected),completed_CHECK=0,expected_CHECK=4*len(selected)))
        return root
    except BaseException as e:
        atomic_json(root/'status.json',dict(state='FAILED',error=str(e),phase='PREPARING'));raise

def control(root,intent,*,auto_check=None):
    root=Path(root);require(intent in ('RUN','PAUSE','CANCEL'),'XY_INTENT','Неизвестная команда.')
    with (root/'control.lock').open('a+b') as f:
        fcntl.flock(f,fcntl.LOCK_EX);old=read_json(root/'control.json');require(old['intent']!='CANCEL','XY_CANCELLED','Отменённое задание не продолжается.')
        if intent=='RUN':require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
        atomic_json(root/'control.json',dict(intent=intent,sequence=old['sequence']+1,auto_check=old['auto_check'] if auto_check is None else bool(auto_check)))

def launch(root,python,*,check_only=False):
    from .server.qualification import code_identity
    root=Path(root).resolve();plan=read_json(root/'launch-plan.json');require(plan['source_hash']==code_identity(),'XY_SOURCE_CHANGED','Продолжайте в исходном release.')
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    require(not plan.get('route_execution_contract'),'LEARNING_ROUTE_WAIT_EXECUTION','Откройте монитор закреплённого маршрута обучения.')
    with (root/'launch.lock').open('a+b') as f:
        fcntl.flock(f,fcntl.LOCK_EX);require(not alive(root),'XY_ALREADY_RUNNING','Исходное задание ещё работает.')
        if (root/'launch.json').exists():require(service_state(root) in ('inactive','failed'),'XY_OUTCOME_UNKNOWN','Исходный сервис ещё активен или неизвестен.')
        state=read_json(root/'status.json');require(state['state']!='CANCELLED' and (check_only or state['state']!='COMPLETE'),'XY_TERMINAL','Запуск уже завершён.')
        require(read_json(root/'control.json')['intent']=='RUN','XY_INTENT','Нужно явное продолжение.')
        if plan['environment_kind']=='REAL':
            weight=Path(plan['base_checkpoint']).stat().st_size
            # Full resume checkpoints, not just weights, dominate storage.
            required=disk_budget(plan['mode'],len(plan['targets']),weight)['required_bytes']
            owned=sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
            require(shutil.disk_usage(root).free>=max(2*1024**3,required-owned),'XY_DISK_WAIT','Нет запаса диска для полных состояний и writing generation.')
        unit='compass-xy-'+root.name+'-s'+str(read_json(root/'control.json')['sequence']);system=os.getuid()==0
        source=Path(__file__).resolve().parents[1]
        # An old editable GUI environment may prepend its checkout during site
        # initialization. Bootstrap the immutable release before importing it.
        entry=root/'xy_cpu_entry.py'
        content='import sys\nfrom pathlib import Path\nsource=Path('+repr(str(source))+')\nsys.path.insert(0,str(source))\nimport czi_route\nassert Path(czi_route.__file__).resolve().is_relative_to(source)\nfrom czi_route.server.qualification import code_identity\nassert code_identity()=='+repr(plan['source_hash'])+'\nfrom czi_route.xy_local import execute\nexecute(Path('+repr(str(root))+'))\n'
        if entry.exists():require(entry.read_text()==content,'XY_SOURCE_CHANGED','Изменился исходный CPU entry.')
        else:
            from .core import atomic_bytes
            atomic_bytes(entry,content.encode())
        cmd=['systemd-run']+([] if system else ['--user'])+['--unit='+unit,'--property=RuntimeMaxSec='+str(plan['maximum_wall_seconds']),
            '--property=KillMode=control-group','--property=TimeoutStopSec=45','--property=MemoryMax=6G','--property=MemorySwapMax=2G',
            '--property=CPUQuota=200%','--property=Nice=10','--setenv=PYTHONPATH='+str(Path(__file__).resolve().parents[1]),
            '--setenv=PYTHONNOUSERSITE=1','--setenv=OPENBLAS_NUM_THREADS=1','--setenv=OMP_NUM_THREADS=2',
            str(python),'-B',str(entry)]
        env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
        if (root/'launch.json').exists():atomic_json(root/'launch-history'/(str(time.time_ns())+'.json'),read_json(root/'launch.json'))
        r=subprocess.run(cmd,capture_output=True,text=True,env=env,timeout=30)
        atomic_json(root/'launch.json',dict(unit=unit,system=system,state='DISPATCHED' if r.returncode==0 else 'FAILED',at=time.time(),exit_code=r.returncode,message=r.stderr[-2000:]))
        require(r.returncode==0,'XY_LAUNCH_FAILED','Ubuntu не запустила отдельный XY сервис.',reason=r.stderr[-2000:]);return unit

def execute(root,*,backend_factory=None,external_intent=None,external_progress=None,execution_profile=None,runtime=None,prepared_directory=None):
    from .server.qualification import code_identity
    from .xy_engine import Engine
    from .xy_models import collection
    from .xy_check import run as check,report_all
    root=Path(root).resolve();plan=read_json(root/'launch-plan.json');require(plan['source_hash']==code_identity() and plan['recipe_sha256']==digest(RECIPE),'XY_SOURCE_CHANGED','Изменился XY source/recipe.')
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    if plan.get('route_execution_contract'):
        from .learning_route_execution import verify_admission,boundary as route_boundary
        verify_admission(root,plan)
        external_intent=lambda:route_boundary(root)
    with (root/'owner.lock').open('a+b') as owner,ExitStack() as resource_locks:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if plan['environment_kind']=='REAL' and execution_profile is None:
            guards=[Path('/home/ivan/.local/share/compass-czi63x/real-training-resource.lock'),Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock']
            for guard in guards:
                guard.parent.mkdir(parents=True,exist_ok=True);lock=resource_locks.enter_context(guard.open('a+b'))
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:
                    state=dict(state='WAIT_RESOURCE',models=0,total=len(plan['targets']),reason='Ресурс занят исходным обучением. Продолжите после его завершения.')
                    atomic_json(root/'status.json',state);return state
        started=time.monotonic();termination={'requested':False};prior=None
        if threading.current_thread() is threading.main_thread():
            prior=signal.getsignal(signal.SIGTERM);signal.signal(signal.SIGTERM,lambda *_:termination.update(requested=True))
        def intent():
            if external_intent:
                v=external_intent()
                if v:return v
            control_=read_json(root/'control.json')['intent']
            return 'CANCELLED' if control_=='CANCEL' else 'PAUSED' if control_=='PAUSE' or termination['requested'] or not plan.get('route_execution_contract') and time.monotonic()-started>plan['maximum_wall_seconds'] else None
        def boundary():
            v=intent()
            if v:raise Boundary(v)
        active_check={}
        def check_event(value):
            stage=value.get('stage')
            if stage=='CHECK_STACK_STARTED':active_check.update(target=value['target'],scene=value['source'],variant=value['variant'],state='RUNNING')
            if not active_check or active_check.get('state')!='RUNNING':return
            if stage not in ('CHECK_STACK_STARTED','XY_INFERENCE','CHECK_STACK_COMMITTED','FAILED','PAUSED','CANCELLED'):return
            if value.get('target')!=active_check['target']:return
            key='|'.join(active_check[k] for k in ('variant','target','scene'));path=root/'check-progress.json';rows=read_json(path) if path.exists() else {}
            finished=stage=='CHECK_STACK_COMMITTED'
            state='SUCCEEDED' if finished else stage if stage in ('FAILED','PAUSED','CANCELLED') else 'RUNNING'
            rows[key]=dict(active_check,state=state,done=9 if finished else value.get('completed'),total=9,error=value.get('reason'),observed_at=time.time())
            atomic_json(path,rows)
            if state!='RUNNING':active_check['state']=state
        def progress(**value):
            check_event(value)
            value=dict(at=time.time(),**value);atomic_json(root/'progress.json',value)
            target=value.get('target')
            if target in plan['targets']:
                path=root/'targets'/target/'progress.json';old=read_json(path) if path.exists() else {}
                atomic_json(path,dict(old,**value))
            if external_progress:external_progress(**{k:v for k,v in value.items() if k!='at'})
        state=dict(state='RUNNING',models=0,total=len(plan['targets']),completed_CHECK=0,expected_CHECK=4*len(plan['targets']),pid=os.getpid())
        atomic_json(root/'status.json',state)
        try:
            boundary()
            if plan['environment_kind']=='REAL':
                from .xy_data import prepare,validate
                require(file_hash(Path(plan['input_manifest']))==plan['input_sha256'],'XY_INPUT_CHANGED','Изменился frozen TRAIN manifest.');validate(plan['input_manifest'],'TRAIN',require_scope=True)
                if runtime is None:
                    from .full_cellpose import runtime_check
                    runtime=runtime_check();runtime.update(source_hash=code_identity(),TF32=False,compile=False)
                cache=Path(prepared_directory) if prepared_directory else root/'prepared'
                if prepared_directory:
                    require(execution_profile is not None,'XY_CACHE_SCOPE','Общий серверный кеш не подставляется в локальный запуск.')
                    from .server.xy_cache import validate_dataset
                    validate_dataset(cache,plan['input_sha256'])
                if not (cache/'dataset.json').exists():prepare(plan['input_manifest'],cache,boundary,progress)
                else:require(read_json(cache/'dataset.json')['input_sha256']==plan['input_sha256'],'XY_DATASET_CHANGED','Чужой XY cache.')
            outcomes={}
            for target in plan['targets']:
                boundary()
                if backend_factory:backend=backend_factory(target,boundary,progress)
                elif plan['environment_kind']=='SYNTHETIC':
                    from .xy_backend import SyntheticBackend
                    backend=SyntheticBackend(target,gain=not plan['no_gain'],delay=plan['fixture_delay'],boundary=boundary,progress=progress)
                    backend.data['input_sha256']=plan['input_sha256']
                else:
                    from .xy_backend import FullBackend
                    backend=FullBackend(plan['base_checkpoint'],cache,target,runtime,profile=execution_profile,boundary=boundary,progress=progress)
                try:
                    result=Engine(root/'targets'/target,backend,plan['mode'],seed=plan['seed'],intent=intent,progress=progress).run()
                    outcomes[target]=result['state'];models=collection(root,plan);state.update(models=len(models['models']),outcomes=outcomes);atomic_json(root/'status.json',state)
                    card=result['model'] or {}
                    progress(stage=result['state'],target=target,stop_reason=result['selection']['stop_reason'],selected_epochs=result['selection']['selected_epochs'],
                        fold='FINAL' if card else None,update=card.get('updates'),total=card.get('updates'),committed=card.get('updates'),
                        sections_per_epoch=18 if card else None,lr=card.get('final_learning_rate'))
                    if result['model'] and read_json(root/'control.json')['auto_check']:
                        if plan['environment_kind']=='REAL' and not plan['check_input']:
                            state.update(check_reason='MISSING_FROZEN_CHECK_INPUT');atomic_json(root/'status.json',state)
                        else:
                            if plan['environment_kind']=='REAL':require(file_hash(Path(plan['check_input']))==plan['check_sha256'],'XY_CHECK_CHANGED','Изменился frozen CHECK manifest.')
                            report=check(root,plan,backend,target,boundary,progress);state.update(completed_CHECK=report['completed_units']);atomic_json(root/'status.json',state)
                            check(root,plan,backend,target,boundary,progress,variant='BASE')
                finally:backend.close()
            report=report_all(root,plan);state.update(state='COMPLETE',completed_CHECK=report['completed_units'],pid=None)
            atomic_json(root/'status.json',state);atomic_json(root/'report.json',dict(schema='compass.xy-run-report/1',state=state,plan=plan,model_collection='model-collection.json',CHECK_report='check-report.json',scientific_qualification=False))
            return read_json(root/'report.json')
        except Boundary as e:
            if active_check:check_event(dict(stage=e.state,target=active_check['target']))
            state.update(state=e.state,pid=None);atomic_json(root/'status.json',state);return state
        except BaseException as e:
            import traceback
            from .adaptive_storage import StoragePressure
            state.update(state='PAUSED_DISK' if isinstance(e,StoragePressure) else 'FAILED',error=e.as_dict() if hasattr(e,'as_dict') else dict(code=type(e).__name__,message=str(e)),traceback=traceback.format_exc(),pid=None)
            if 'target' in locals():progress(stage='FAILED',target=target,reason=state['error'])
            atomic_json(root/'status.json',state);raise
        finally:
            if prior is not None:signal.signal(signal.SIGTERM,prior)

def main():
    p=argparse.ArgumentParser();p.add_argument('command',choices=['run']);p.add_argument('--directory',type=Path,required=True);a=p.parse_args();execute(a.directory)

if __name__=='__main__':main()
