"""Fixed-dose real TRAIN plans and a registered, sequential Ubuntu job.

The job owns files, not SQLite. GUI reopen therefore observes the same run
without competing project writers or replaying a launch. No model selection.
"""
from __future__ import annotations

import argparse
import fcntl
import html
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from .core import RouteError, TARGETS, MODEL_SHA256, atomic_json, atomic_bytes, file_hash
from .real_training_data import input_manifest, read, checked_file
from .real_training_protocol import protocols, protocol_identity
from .real_training_resources import code_matches,execution_limits

SCHEMA = 'czi-route.fixed-real-training/1'
TERMINAL = ('COMPLETE','PAUSED','CANCELLED','FAILED','RESOURCE_LIMIT')
GIB = 1024**3


def code_hashes():
    names = ('real_training.py','real_training_data.py','real_training_step.py','real_training_protocol.py',
             'full_cellpose.py','full_step.py','full_route_data.py','training_runtime.py','training_math.py',
             'training_plan.py','sections.py','flow_targets.py','core.py')
    return {n:file_hash(Path(__file__).with_name(n)) for n in names}


def learning_rate(update):
    cfg = protocols()['P08']['optimizer']
    return cfg['warmup_start_lr']+(cfg['peak_lr']-cfg['warmup_start_lr'])*min(1.,update/499.)


def create_run(project_directory, input_path, checkpoint, *, seed=42, threads=2, run_directory=None, run_id=None, route_bound=False):
    input_path, checkpoint = Path(input_path).resolve(), Path(checkpoint).expanduser().resolve()
    inputs = input_manifest(input_path)
    if type(seed) is not int or not 0<=seed<2**31-4096 or threads not in (1,2,3,4):
        raise RouteError('REAL_TRAIN_OPTIONS','Нужны явные seed и 1–4 потока CPU.')
    if file_hash(checkpoint)!=MODEL_SHA256:
        raise RouteError('MODEL_LOAD_MISMATCH','Нужны закреплённые исходные cpsam_v2 веса.')
    if run_id is not None:
        from .learning_route import operation_id
        operation_id(run_id)
    directory = (Path(run_directory).resolve() if run_directory is not None else Path(project_directory).resolve()/'training'/'real_fixed_runs')/(run_id or str(uuid.uuid4()))
    directory.mkdir(parents=True,exist_ok=False)
    cfg = protocols()['P08']
    # 2 checkpoints/target + one writing + one mapped resume generation,
    # 3 final weight files and 2 GiB reserve. Old histories are not cleaned.
    disk_budget = checkpoint.stat().st_size*27+2*GIB
    plan = dict(schema=SCHEMA,run_id=directory.name,created_at=time.time(),
        input_manifest=str(input_path),input_manifest_sha256=file_hash(input_path),
        protocol_sha256=protocol_identity(),protocols=protocols(),code=code_hashes(),
        seed=seed,threads=threads,base_checkpoint=str(checkpoint),base_checkpoint_sha256=MODEL_SHA256,
        targets=list(TARGETS),sources=[s['scene_key'] for s in inputs['sources']],
        epochs=50,updates_per_target=2500,batch_size=1,sections_per_epoch=50,
        model_kind='FULL_CPSAM_V2_REAL_FIXED_DOSE',scientific_model_C=False,
        input_class=inputs['input_class'],quality_metrics=None,quality_reason='NOT_REQUESTED_NOT_RUN',
        CHECK_arrays_read=0,biological_n=1,
        resources=dict(initial_free_disk_required=disk_budget,checkpoint_estimate_bytes=checkpoint.stat().st_size*3+16*1024**2,
                       RSS_limit_bytes=6*GIB,swap_limit_bytes=2*GIB,minimum_available_bytes=256*1024**2,
                       minimum_free_disk_bytes=GIB,maximum_wall_seconds=cfg['runtime']['maximum_service_wall_seconds']))
    if route_bound:plan['route_execution_contract']='compass.training-route-execution/1'
    atomic_json(directory/'plan.json',plan)
    atomic_json(directory/'control.json',dict(intent='RUN',sequence=0))
    atomic_json(directory/'run.json',dict(schema=SCHEMA,run_id=directory.name,state='PENDING',
        phase='PREPARE',targets={},pid=None,scientific_model_C=False,quality_metrics=None))
    return directory


def validate_plan(directory):
    directory=Path(directory).resolve();plan=read(directory/'plan.json')
    if (plan.get('schema')!=SCHEMA or plan.get('protocol_sha256')!=protocol_identity()
            or not code_matches(plan.get('code',{}),code_hashes()) or plan['targets']!=list(TARGETS)
            or plan['epochs']!=50 or plan['updates_per_target']!=2500 or plan['batch_size']!=1):
        raise RouteError('RECOVERY_BLOCKED','План, код или P07/P08 0.4 не совпадают с запуском.')
    if file_hash(Path(plan['input_manifest']))!=plan['input_manifest_sha256']:
        raise RouteError('REAL_TRAIN_INPUT_CHANGED','Изменился зафиксированный вход обучения.')
    input_manifest(plan['input_manifest'])
    if file_hash(Path(plan['base_checkpoint']))!=MODEL_SHA256:
        raise RouteError('MODEL_LOAD_MISMATCH','Изменился файл исходной модели.')
    return plan


def control_run(directory,intent):
    if intent not in ('RUN','PAUSE','CANCEL'):raise ValueError(intent)
    directory=Path(directory);old=read(directory/'control.json')
    if intent=='RUN' and read(directory/'run.json')['state']=='FROZEN':
        raise RouteError('LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    with (directory/'control.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        old=read(directory/'control.json')
        if old['intent']=='CANCEL' and intent!='CANCEL':
            raise RouteError('REAL_TRAIN_CANCELLED','Отменённый запуск не возобновляется; создайте новый.')
        atomic_json(directory/'control.json',dict(intent=intent,sequence=old['sequence']+1))
    if intent=='CANCEL' and (directory/'run.json').exists():
        with (directory/'owner.lock').open('a+b') as owner:
            try:fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            state=read(directory/'run.json')
            if state['state']!='COMPLETE':
                state['state']='CANCELLED';atomic_json(directory/'run.json',state)
                if (directory/'plan.json').exists():report(directory,read(directory/'plan.json'),state)


def service_environment():
    environment=dict(os.environ)
    runtime=Path('/run/user')/str(os.getuid())
    if runtime.is_dir():
        environment.setdefault('XDG_RUNTIME_DIR',str(runtime))
        environment.setdefault('DBUS_SESSION_BUS_ADDRESS','unix:path='+str(runtime/'bus'))
    return environment


def service_state(directory):
    path=Path(directory)/'launch.json'
    if not path.exists():return 'NOT_LAUNCHED'
    launch=read(path)
    result=subprocess.run(['systemctl','--user','show',launch['unit'],'--property=ActiveState,LoadState'],
                          env=service_environment(),capture_output=True,text=True,timeout=10)
    fields=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    # --collect unloads a cleanly finished transient unit. A proved missing
    # unit is distinct from an unavailable bus; explicit resume remains usable.
    if fields.get('LoadState')=='not-found':return 'not-found'
    return fields.get('ActiveState','UNKNOWN') if result.returncode==0 else 'UNKNOWN'


def launch_service(directory, python):
    directory=Path(directory).resolve()
    if read(directory/'run.json')['state']=='FROZEN':
        raise RouteError('LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    with (directory/'launch.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        plan=validate_plan(directory)
        if plan.get('route_execution_contract'):
            raise RouteError('LEARNING_ROUTE_WAIT_EXECUTION','Откройте монитор закреплённого маршрута обучения.')
        if read(directory/'control.json')['intent']!='RUN':
            raise RouteError('REAL_TRAIN_NOT_RUN_INTENT','Для запуска нужен явный RUN intent.')
        with (directory/'owner.lock').open('a+b') as owner:
            try:fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise RouteError('REAL_TRAIN_ALREADY_RUNNING','Этот запуск уже выполняется.')
        if (directory/'launch.json').exists():
            active=service_state(directory)
            if active in ('active','activating','reloading','UNKNOWN'):
                raise RouteError('REAL_TRAIN_LAUNCH_PENDING','Исходный сервис активен или его исход не подтверждён.',service_state=active)
        state=read(directory/'run.json')
        if state['state'] in ('COMPLETE','CANCELLED'):
            raise RouteError('REAL_TRAIN_TERMINAL','Завершённый/отменённый запуск не запускается повторно.')
        sequence=read(directory/'control.json')['sequence']
        unit='compass-real-train-'+directory.name+'-s'+str(sequence)
        env=service_environment()
        module_root=Path(__file__).resolve().parents[1]
        overlay=module_root.parent/'dependencies/cellpose-native'
        paths=[str(module_root)]
        if (overlay/'skimage/__init__.py').is_file():paths.append(str(overlay))
        launch=dict(unit=unit,at=time.time(),state='DISPATCHING',run_id=directory.name,
                    plan_sha256=file_hash(directory/'plan.json'),python=str(python))
        if (directory/'launch.json').exists():
            atomic_json(directory/'launch_history'/(str(time.time_ns())+'.json'),read(directory/'launch.json'))
        atomic_json(directory/'launch.json',launch)
        command=['systemd-run','--user','--unit='+unit,'--collect',
            '--property=RuntimeMaxSec='+str(plan['resources']['maximum_wall_seconds']),
            '--property=KillMode=control-group','--property=TimeoutStopSec=30',
            '--setenv=PYTHONPATH='+os.pathsep.join(paths),'--setenv=PYTHONNOUSERSITE=1',
            '--setenv=MALLOC_ARENA_MAX=2','--setenv=OPENBLAS_NUM_THREADS=1',
            '--setenv=OMP_NUM_THREADS='+str(plan['threads']),'--setenv=MKL_NUM_THREADS='+str(plan['threads']),
            str(Path(python).expanduser()),'-B','-m','czi_route.real_training','supervise','--run',str(directory)]
        result=subprocess.run(command,env=env,capture_output=True,text=True,timeout=30)
        launch.update(state='DISPATCHED' if result.returncode==0 else 'DISPATCH_FAILED',
                      exit_code=result.returncode,message=result.stderr.strip())
        atomic_json(directory/'launch.json',launch)
        if result.returncode:
            raise RouteError('REAL_TRAIN_SERVICE_START','Ubuntu не запустила сервис обучения.',reason=result.stderr.strip())
        return launch


def resume_service(directory,python):
    directory=Path(directory)
    with (directory/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RouteError('REAL_TRAIN_ALREADY_RUNNING','Пауза/отмена ещё обрабатывается; исходный intent сохранён.')
    if (directory/'launch.json').exists() and service_state(directory) in ('active','activating','reloading','UNKNOWN'):
        raise RouteError('REAL_TRAIN_LAUNCH_PENDING','Исходный сервис ещё активен либо его состояние неизвестно.')
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    for path in (directory/'attempts').glob('*/owner.json'):
        owner=read(path);cmd=Path('/proc')/str(owner['pid'])/'cmdline'
        if owner.get('boot_id')==boot and cmd.exists():
            content=cmd.read_bytes()
            if b'czi_route.real_training_step' in content and str(directory.resolve()).encode() in content:
                raise RouteError('REAL_TRAIN_CHILD_ACTIVE','Исходный рабочий процесс ещё не завершился; повтор запрещён.')
    validate_plan(directory)
    control_run(directory,'RUN')
    return launch_service(directory,python)


def _memory(path):
    return {k:int(v.split()[0])*1024 for k,v in (s.split(':',1) for s in Path(path).read_text().splitlines() if ':' in s)
            if v.strip().endswith('kB')}


def report(directory,plan,state):
    """Small progress report; quality is null throughout this fixed-dose run."""
    payload=dict(schema=SCHEMA,plan_sha256=file_hash(directory/'plan.json'),run=state,
                 epochs_requested=50,targets_requested=list(TARGETS),both_TRAIN_used=True,
                 input_class=plan['input_class'],quality_metrics=None,
                 quality_reason='NOT_REQUESTED_NOT_RUN',scientific_model_C=False,CHECK_arrays_read=0)
    atomic_json(directory/'training_report.json',payload)
    rows=''.join('<tr><td>'+html.escape(t)+'</td><td>'+html.escape(str(v.get('state','PENDING')))+
                 '</td><td>'+str(v.get('update',0))+'/2500</td></tr>' for t,v in state.get('targets',{}).items())
    text='<!doctype html><html lang="ru"><meta charset="utf-8"><title>Реальные TRAIN — обучение</title>'
    text+='<body style="font:15px sans-serif;margin:24px"><h1>Два реальных TRAIN · 50 эпох</h1>'
    text+='<p>'+html.escape(state['state'])+' · '+html.escape(state.get('phase',''))+'</p>'
    text+='<table><tr><th>Канал</th><th>Состояние</th><th>Updates</th></tr>'+rows+'</table>'
    text+='<p>Два TRAIN; 9 YX + 8 ZX + 8 ZY на стек, batch 1. Отдельные полные cpsam_v2 от исходных весов.</p>'
    text+='<p>Точность и прирост качества не оценивались. Внутренних folds, выбора лучшей эпохи и CHECK нет. '
    text+='Маски предоставлены владельцем; исходные review flags и происхождение сохранены.</p></body></html>'
    atomic_bytes(directory/'training_report.html',text.encode())


def supervise(directory):
    directory=Path(directory).resolve()
    if read(directory/'run.json')['state']=='FROZEN':
        raise RouteError('LEARNING_ROUTE_WAIT_EXECUTION','План закреплён. Выполнение требует отдельного допуска.')
    owner=(directory/'owner.lock').open('a+b')
    global_root=Path('/home/ivan/.local/share/compass-czi63x');global_root.mkdir(parents=True,exist_ok=True)
    resource_lock=(global_root/'real-training-resource.lock').open('a+b')
    acquired=False
    try:
        try:fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RouteError('REAL_TRAIN_ALREADY_RUNNING','Этот запуск уже принадлежит исходному процессу.')
        acquired=True
        try:fcntl.flock(resource_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RouteError('REAL_TRAIN_RESOURCE_OWNED','Полное реальное обучение уже владеет ресурсом.')
        plan=validate_plan(directory);state=read(directory/'run.json')
        if plan.get('route_execution_contract'):
            from .learning_route_execution import verify_admission
            verify_admission(directory,plan)
        limits,resource_profile=execution_limits(directory,plan)
        if state.get('error'):
            atomic_json(directory/'supervisor_history'/(str(time.time_ns())+'.json'),state)
            state.pop('error',None);state.pop('resource_limit_reason',None)
        state['execution_resources']=resource_profile
        start=time.monotonic()
        state.update(state='RUNNING',pid=os.getpid(),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        def persist():
            atomic_json(directory/'run.json',state);report(directory,plan,state)
        def boundary():
            intent=read(directory/'control.json')['intent']
            return 'CANCELLED' if intent=='CANCEL' else 'PAUSED' if intent=='PAUSE' else None
        if boundary():state['state']=boundary();persist();return 0
        if shutil.disk_usage(directory).free<plan['resources']['initial_free_disk_required'] and not (directory/'dataset.json').exists():
            raise RouteError('REAL_TRAIN_DISK_CAPACITY','Недостаточно места для объявленного хранения checkpoints и моделей.',
                             required_bytes=plan['resources']['initial_free_disk_required'])
        persist()
        operations=[('PREPARE',None)] if not (directory/'dataset.json').exists() else []
        operations += [('TRAIN',target) for target in TARGETS]
        for operation,target in operations:
            if boundary():state['state']=boundary();persist();return 0
            if target and state['targets'].get(target,{}).get('state')=='COMPLETE':
                final=read(directory/target/'model_manifest.json');checked_file(directory/target,final)
                if final['updates']!=2500 or final['protocol_sha256']!=plan['protocol_sha256']:
                    raise RouteError('RECOVERY_BLOCKED','Завершённая модель не соответствует фиксированной дозе/протоколу.')
                continue
            state.update(phase=operation if target is None else operation+' '+target);persist()
            attempt=directory/'attempts'/str(uuid.uuid4());attempt.mkdir(parents=True)
            command=[sys.executable,'-B','-m','czi_route.real_training_step',str(directory),operation]
            if target:command.append(target)
            samples=[];reason=None;last=None
            with (attempt/'worker.log').open('w') as log:
                child=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
                atomic_json(attempt/'owner.json',dict(pid=child.pid,parent_pid=os.getpid(),operation=operation,target=target,
                    boot_id=state['boot_id'],at=time.time()))
                while child.poll() is None:
                    try:
                        proc=_memory(Path('/proc')/str(child.pid)/'status');system=_memory('/proc/meminfo')
                    except FileNotFoundError:continue
                    row=dict(RSS=proc.get('VmRSS',0),swap=proc.get('VmSwap',0),available=system['MemAvailable'],at=time.time())
                    samples.append(row)
                    if row['RSS']>limits['RSS_limit_bytes']:reason='RSS_LIMIT'
                    elif row['swap']>limits['swap_limit_bytes']:reason='SWAP_LIMIT'
                    elif row['available']<limits['minimum_available_bytes']:reason='SYSTEM_MEMORY_RESERVE'
                    elif shutil.disk_usage(directory).free<limits['minimum_free_disk_bytes']:reason='DISK_RESERVE'
                    elif not plan.get('route_execution_contract') and time.monotonic()-start>limits['maximum_wall_seconds']:reason='TIME_LIMIT'
                    if reason:
                        state['resources']=row;state['resource_limit_reason']=reason;persist()
                        child.terminate()
                        try:child.wait(timeout=20)
                        except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
                        break
                    view_path=directory/target/'progress.json' if target else directory/'preparation_progress.json'
                    if view_path.exists():
                        view=read(view_path)
                        if view!=last:
                            if target:state['targets'][target]=view
                            else:state['preparation']=view
                            state['resources']=row;persist();last=view
                    if len(samples)>1200:samples=samples[::2]
                    time.sleep(.5)
            atomic_json(attempt/'terminal.json',dict(state='CHILD_EXIT',exit_code=child.returncode,guard_reason=reason,
                samples=samples,max_RSS=max((s['RSS'] for s in samples),default=0),
                max_swap=max((s['swap'] for s in samples),default=0)))
            if reason:raise RouteError('REAL_TRAIN_RESOURCE_LIMIT','Обучение остановлено своим ресурсным ограничителем.',reason=reason)
            receipt_path=directory/(target or 'preparation')/'terminal.json'
            if child.returncode!=0 or not receipt_path.exists():
                raise RouteError('REAL_TRAIN_CHILD_FAILED','Рабочий процесс обучения завершился с ошибкой.',attempt=str(attempt))
            receipt=read(receipt_path)
            if target:state['targets'][target]=receipt
            if receipt['state'] in ('PAUSED','CANCELLED'):state['state']=receipt['state'];persist();return 0
            if receipt['state']!='COMPLETE':raise RouteError('REAL_TRAIN_CHILD_FAILED','Неполный результат рабочего процесса.',result=receipt)
            persist()
        state.update(state=boundary() or 'COMPLETE',phase='COMPLETE');persist();return 0
    except BaseException as error:
        if not acquired:raise
        state=read(directory/'run.json')
        state.update(state='RESOURCE_LIMIT' if isinstance(error,RouteError) and 'LIMIT' in error.code else 'FAILED',
                     error=error.as_dict() if isinstance(error,RouteError) else dict(code=type(error).__name__,message=str(error)))
        atomic_json(directory/'run.json',state)
        if 'plan' in locals():report(directory,plan,state)
        raise
    finally:
        resource_lock.close();owner.close()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('operation',choices=['supervise'])
    parser.add_argument('--run',type=Path,required=True);args=parser.parse_args()
    return supervise(args.run)


if __name__=='__main__':raise SystemExit(main())
