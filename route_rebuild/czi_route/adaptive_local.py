"""Finite Ubuntu user service for local adaptive runs, with explicit resume."""
import argparse,fcntl,json,os,shutil,signal,subprocess,sys,threading,time,uuid
from pathlib import Path
from .core import TARGETS,atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,require,digest
from .adaptive_storage import estimate
from .server.control import Boundary

def alive(root):
    p=Path(root)/'owner.lock'
    with p.open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);return False
        except BlockingIOError:return True

def service_state(root):
    path=Path(root)/'launch.json'
    if not path.exists():return 'NOT_DISPATCHED'
    unit=read_json(path)['unit']
    require(unit.startswith('compass-adaptive-') and '/' not in unit,'ADAPTIVE_SERVICE_IDENTITY','Неизвестный сервис запуска.')
    env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus')
    try:
        result=subprocess.run(['systemctl','--user','show',unit,'--property=ActiveState','--value'],env=env,capture_output=True,text=True,timeout=3)
        value=result.stdout.strip();return value if result.returncode==0 and value in ('active','activating','reloading','deactivating','inactive','failed') else 'UNKNOWN'
    except (OSError,subprocess.TimeoutExpired):return 'UNKNOWN'

def reconcile(root):
    root=Path(root);state=read_json(root/'status.json')
    if state['state'] not in ('RUNNING','PENDING') or alive(root):return state
    service=service_state(root)
    if service in ('inactive','failed') and (root/'launch.json').exists():
        state=dict(state,state='INTERRUPTED',reason='Исходный сервис завершился без terminal записи. Сохранённая точка остаётся; продолжение выполняется явно.',service_state=service)
        atomic_json(root/'status.json',state)
    elif service=='UNKNOWN':return dict(state,view_state='OUTCOME_UNKNOWN',reason='Состояние исходного сервиса не подтверждено; повторный запуск заблокирован.')
    return state

def create(project,input_path,base,profile_path,*,synthetic=False,seed=42,no_gain=False,wall_seconds=86400,run_directory=None,run_id=None,route_bound=False):
    from .server.qualification import code_identity
    require(type(wall_seconds) is int and 3600<=wall_seconds<=604800,'ADAPTIVE_WALL_BUDGET','Нужен лимит от1 до168 часов.')
    if run_id is not None:
        from .learning_route import operation_id
        operation_id(run_id)
    root=(Path(run_directory).resolve() if run_directory is not None else Path(project)/'training/adaptive_runs')/(run_id or str(uuid.uuid4()))
    root.mkdir(parents=True,exist_ok=False)
    if synthetic:inputs=None;profile=None;weight_bytes=1024
    else:
        from .adaptive_data import preflight
        profile=read_json(profile_path);inputs=preflight(input_path,profile);require(file_hash(Path(base))==MODEL_SHA256,'BASE_MODEL_HASH','Неверные базовые веса.');weight_bytes=Path(base).stat().st_size
    plan=dict(schema='compass.adaptive-local-run/1',run_id=root.name,project_directory=str(Path(project).resolve()),source_hash=code_identity(),environment_kind='SYNTHETIC' if synthetic else 'REAL',
        input_manifest=str(Path(input_path).resolve()) if not synthetic else None,input_sha256=file_hash(Path(input_path)) if not synthetic else None,
        base_checkpoint=str(Path(base).resolve()) if not synthetic else None,validation_profile=str(Path(profile_path).resolve()) if not synthetic else None,
        validation_profile_sha256=digest(profile) if profile else None,seed=seed,no_gain=no_gain,maximum_wall_seconds=wall_seconds,
        disk=estimate(weight_bytes,cache_bytes=512*1024**2 if not synthetic else 0,reserve_bytes=2*1024**3 if not synthetic else 0),minimum_available_RAM_bytes=7*1024**3 if not synthetic else 256*1024**2)
    if route_bound:plan['route_execution_contract']='compass.training-route-execution/1'
    database=Path(project)/'project.sqlite3'
    if database.exists():
        import sqlite3
        with sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True) as db:plan['project_id']=json.loads(db.execute("SELECT value FROM metadata WHERE key='id'").fetchone()[0])
    else:plan['project_id']=root.name
    atomic_json(root/'launch-plan.json',plan);atomic_json(root/'control.json',dict(intent='RUN',sequence=1));atomic_json(root/'status.json',dict(state='PENDING',models=0,total=3));return root

def control(root,intent):
    root=Path(root);require(intent in ('RUN','PAUSE','CANCEL'))
    old=read_json(root/'control.json');require(old['intent']!='CANCEL','ADAPTIVE_CANCELLED','Отменённый запуск не продолжается.')
    if intent=='RUN':require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    atomic_json(root/'control.json',dict(intent=intent,sequence=old['sequence']+1))

def launch(root,python):
    root=Path(root).resolve();plan=read_json(root/'launch-plan.json')
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    require(not plan.get('route_execution_contract'),'LEARNING_ROUTE_WAIT_EXECUTION','Откройте монитор закреплённого маршрута обучения.')
    with (root/'launch.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);require(not alive(root),'ADAPTIVE_ALREADY_RUNNING','Этот запуск уже работает.')
        require(read_json(root/'control.json')['intent']=='RUN','ADAPTIVE_NOT_RUN','Нужно явное продолжение.')
        from .server.qualification import code_identity
        require(plan['source_hash']==code_identity(),'ADAPTIVE_SOURCE_CHANGED','Для продолжения нужен исходный установленный release; код изменился.')
        require(read_json(root/'status.json')['state'] not in ('COMPLETE','CANCELLED'),'ADAPTIVE_TERMINAL','Завершённый или отменённый запуск не продолжается.')
        if (root/'launch.json').exists():require(service_state(root) in ('inactive','failed'),'ADAPTIVE_LAUNCH_UNKNOWN','Исходный сервис активен или его состояние не подтверждено.')
        memory={k:int(v.split()[0])*1024 for k,v in (line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())}
        require(memory['MemAvailable']>=plan['minimum_available_RAM_bytes'],'ADAPTIVE_MEMORY_WAIT','Недостаточно свободной памяти. Выберите сервер или освободите ресурсы.')
        require(shutil.disk_usage(root).free>=plan['disk']['peak_bytes'],'ADAPTIVE_DISK_WAIT','Недостаточно места для ограниченного пикового хранения.')
        unit='compass-adaptive-'+root.name+'-s'+str(read_json(root/'control.json')['sequence'])
        module=Path(__file__).resolve().parents[1];paths=[str(module)];overlay=module.parent/'dependencies/cellpose-native'
        if overlay.exists():paths.append(str(overlay))
        cmd=['systemd-run','--user','--collect','--unit='+unit,'--property=RuntimeMaxSec='+str(plan['maximum_wall_seconds']),
            '--property=KillMode=control-group','--property=TimeoutStopSec=30','--setenv=PYTHONPATH='+os.pathsep.join(paths),
            '--setenv=PYTHONNOUSERSITE=1','--setenv=HOME='+str(Path.home()),'--setenv=OPENBLAS_NUM_THREADS=1','--setenv=OMP_NUM_THREADS=2',str(python),'-B','-m','czi_route.adaptive_local','run','--directory',str(root)]
        env=dict(os.environ,XDG_RUNTIME_DIR='/run/user/'+str(os.getuid()),DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/'+str(os.getuid())+'/bus');r=subprocess.run(cmd,env=env,capture_output=True,text=True,timeout=30)
        atomic_json(root/'launch.json',dict(unit=unit,exit_code=r.returncode,state='DISPATCHED' if r.returncode==0 else 'DISPATCH_FAILED',at=time.time()))
        require(r.returncode==0,'ADAPTIVE_LAUNCH_FAILED','Ubuntu не запустила сервис.',reason=r.stderr[-2000:]);return unit

def supervise(root,*,external_intent=None,external_progress=None):
    from .server.qualification import code_identity
    from .adaptive_engine import AdaptiveEngine
    from .adaptive_storage import StoragePressure
    root=Path(root).resolve();plan=read_json(root/'launch-plan.json');require(plan['source_hash']==code_identity(),'ADAPTIVE_SOURCE_CHANGED','Исходники изменились; старый запуск не продолжается автоматически.')
    require(read_json(root/'status.json')['state']!='FROZEN','LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    if plan.get('route_execution_contract'):
        from .learning_route_execution import verify_admission,boundary as route_boundary
        verify_admission(root,plan)
        external_intent=lambda:route_boundary(root)
    with (root/'owner.lock').open('a+b') as owner:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        guard=Path.home()/'.cache/compass-czi63x/local-adaptive-resources.lock';guard.parent.mkdir(parents=True,exist_ok=True);admission=guard.open('a+b')
        try:fcntl.flock(admission,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            atomic_json(root/'status.json',dict(state='WAIT_RESOURCE',models=0,total=3,reason='Другое локальное адаптивное обучение ещё работает; продолжите после него.'));admission.close();return
        state=dict(state='RUNNING',models=0,total=3,started_at=time.time());atomic_json(root/'status.json',state)
        termination={'requested':False};previous_signal=None
        if threading.current_thread() is threading.main_thread():
            previous_signal=signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM,lambda *_:termination.update(requested=True))
        def intent():
            if external_intent:
                requested=external_intent()
                if requested:return requested
            value=read_json(root/'control.json')['intent'];return 'CANCEL' if value=='CANCEL' else 'PAUSE' if value=='PAUSE' or termination['requested'] else None
        def progress(**row):
            atomic_json(root/'progress.json',dict(row,at=time.time()))
            if external_progress:external_progress(**row)
        try:
            requested=intent()
            if requested:raise Boundary(requested)
            if plan['environment_kind']=='REAL':
                from .adaptive_data import preflight,prepare_validation
                from .real_training_data import prepare_dataset
                from .full_cellpose import runtime_check
                require(file_hash(Path(plan['input_manifest']))==plan['input_sha256'],'ADAPTIVE_DATA_CHANGED','Изменился input manifest.')
                profile=read_json(plan['validation_profile']);require(digest(profile)==plan['validation_profile_sha256'],'ADAPTIVE_PROFILE_CHANGED','Изменился frozen3D профиль.');preflight(plan['input_manifest'],profile)
                runtime=runtime_check();runtime.update(source_hash=code_identity(),cellpose=runtime['versions']['cellpose'],torch=runtime['versions']['torch'],TF32=False,compile=False)
                cache=root/'prepared';cache.mkdir(exist_ok=True)
                if not (cache/'dataset.json').exists():prepare_dataset(plan['input_manifest'],cache,lambda done,total,message:(progress(stage='PREPARE_TRAIN_ONLY',completed=done,total=total,message=message),(_ for _ in ()).throw(Boundary(intent())) if intent() else None))
                if not (cache/'validation-data.json').exists():prepare_validation(plan['input_manifest'],cache,profile)
            reports=[];models={}
            for target in TARGETS:
                if plan['environment_kind']=='SYNTHETIC':
                    from .adaptive_synthetic import SyntheticBackend
                    backend=SyntheticBackend(target,gain=not plan['no_gain'])
                else:
                    from .adaptive_backend import FullBackend
                    backend=FullBackend(plan['base_checkpoint'],cache,cache,profile,target,runtime=runtime,boundary=lambda:(_ for _ in ()).throw(Boundary(intent())) if intent() else None,progress=progress)
                engine=AdaptiveEngine(root/'targets'/target,backend,progress=progress,intent=intent,seed=plan['seed']);backend.progress=lambda **kw:engine.emit(kw.pop('stage'),**kw)
                result=engine.run();reports.append(result)
                if result['model']:
                    folder=Path('targets')/target;card=result['model'];models[target]=dict(target=target,manifest_file=str(folder/'model_manifest.json'),manifest_sha256=file_hash(root/folder/'model_manifest.json'),checkpoint_file=str(folder/'last_model.pt'),checkpoint_sha256=card['sha256'],model_kind=card['model_kind'])
                state.update(models=len(models),outcomes=[dict(target=r['target'],state=r['state']) for r in reports]);atomic_json(root/'status.json',state)
            model_set=None
            if len(models)==3 and plan['environment_kind']=='REAL':
                from .adaptive_protocol import protocol_identity
                first=reports[0]['model'];project_id=plan['project_id']
                provenance=dict(schema='compass.model-return-provenance/1',job_kind='LOCAL',environment_kind='REAL',operation='FINETUNE_ADAPTIVE',binding=dict(server_id='local',workspace_id='local',source_hash=plan['source_hash'],project_id=project_id,batch_id=root.name),
                    training_input=dict(input_manifest_sha256=plan['input_sha256'],source_TRAIN=first['source_TRAIN'],protocol_sha256=protocol_identity(),profile_sha256=plan['validation_profile_sha256'],base_checkpoint_sha256=MODEL_SHA256,seed=plan['seed']))
                from .comparison_profiles import archive
                frozen_profiles=archive(root,read_json(plan['validation_profile']),project_id)
                model_set=root/'final-model-set.json';atomic_json(model_set,dict(schema='compass.final-model-set/1',project_id=project_id,models=models,provenance=provenance,frozen_profiles=frozen_profiles))
            report=dict(schema='compass.adaptive-local-result/1',environment_kind=plan['environment_kind'],targets=reports,model_set=str(model_set) if model_set else None,CHECK_arrays_read=0,quality_metrics=None,scientific_model_C=False)
            atomic_json(root/'report.json',report);state.update(state='COMPLETE',model_set=str(model_set) if model_set else None,report_sha256=file_hash(root/'report.json'))
        except Boundary as e:state.update(state='PAUSED_LIMIT' if e.state=='PAUSED_LIMIT' else 'PAUSED' if e.state in ('PAUSE','PAUSED') else 'CANCELLED')
        except StoragePressure as e:state.update(state='PAUSED_DISK',reason=str(e))
        except BaseException as e:state.update(state='FAILED',reason=str(e));raise
        finally:
            state['finished_at']=time.time();atomic_json(root/'status.json',state);admission.close()
            if previous_signal is not None:signal.signal(signal.SIGTERM,previous_signal)

def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['run']);p.add_argument('--directory',required=True,type=Path);a=p.parse_args();supervise(a.directory)
if __name__=='__main__':main()
