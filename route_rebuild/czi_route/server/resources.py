"""Admission and process-held resource leases; no implicit CPU or precision fallback."""
import csv,fcntl,os,shutil,subprocess
from pathlib import Path
from ..remote_contracts import RemoteError,identifier,require

def available_RAM():
    values={line.split(':')[0]:int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines()}
    return values['MemAvailable']

def gpu_inventory():
    command=['nvidia-smi','--query-gpu=uuid,name,memory.total,memory.free,driver_version','--format=csv,noheader,nounits']
    try:run=subprocess.run(command,capture_output=True,text=True,timeout=10,check=True)
    except (OSError,subprocess.SubprocessError) as e:raise RemoteError('GPU_PROBE_FAILED','Не удалось проверить ресурсы NVIDIA; запуск закрыт.',reason=type(e).__name__)
    return [dict(uuid=r[0].strip(),name=r[1].strip(),VRAM_bytes=int(float(r[2]))*1024**2,
                 free_VRAM_bytes=int(float(r[3]))*1024**2,driver=r[4].strip()) for r in csv.reader(run.stdout.splitlines()) if len(r)==5]


def application_capacity(store,root):
    """A read-only resource snapshot for the admitted workspace."""
    import time
    from .storage import workspace_storage
    with store.db() as db:
        states=dict(db.execute('SELECT state, COUNT(*) FROM jobs GROUP BY state').fetchall())
    try:
        gpus=gpu_inventory() if not store.test_fixtures else []
        gpu_state='VERIFIED' if not store.test_fixtures else 'SYNTHETIC'
    except RemoteError as error:
        gpus=[]
        gpu_state=error.code
    return dict(schema='compass.application-capacity/1',observed_at=time.time(),
                available_CPU_threads=len(os.sched_getaffinity(0)),available_RAM_bytes=available_RAM(),
                storage=workspace_storage(root),GPU=gpus,GPU_state=gpu_state,jobs=states)

def admit(root,profile,operation,*,reservations=()):
    from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
    volume=(operation in VOLUME_OPS or operation in ('CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT')) and profile.get('device')=='cpu'
    if profile['environment_kind']=='SYNTHETIC':
        budget=dict(min_available_RAM_bytes=256*1024**2 if volume else 32*1024**2,min_free_disk_bytes=64*1024**2 if volume else 16*1024**2,min_free_VRAM_bytes=0,max_RSS_bytes=2*1024**3 if volume else 512*1024**2)
    else:
        from .storage import workspace_storage
        workspace_storage(root,require_disk=True)
        budget=profile.get('resources',{}).get(operation)
        require(isinstance(budget,dict),'RESOURCE_PROFILE_REQUIRED','Не заданы ресурсы для операции.')
        for name in ('min_available_RAM_bytes','min_free_disk_bytes','min_free_VRAM_bytes','max_RSS_bytes'):
            require(type(budget.get(name)) is int and (budget[name]==0 if volume and name=='min_free_VRAM_bytes' else budget[name]>0),'RESOURCE_PROFILE_REQUIRED','Бюджет ресурсов должен быть явным.')
        if volume:require(profile.get('device')=='cpu','XV_CPU_REQUIRED','Эти операции квалифицированы только на CPU.')
    limits=__import__('json').loads((Path(root)/'limits.json').read_text()) if (Path(root)/'limits.json').exists() else {}
    if volume and profile['environment_kind']=='REAL' and profile.get('cpu_slots'):
        require(all(type(limits.get(k)) is int and limits[k]>0 for k in ('compute_CPU_threads','compute_RAM_bytes','system_RAM_reserve_bytes')),'CPU_SLOT_GLOBAL_BUDGET','CPU slots требуют явного общего CPU/RAM бюджета и резерва системы.')
    if volume:require(sum(r.get('resource_kind')=='XY_VOLUME_CPU' for r in reservations)<min(2,limits.get('max_cpu_volume_jobs',2)),'RESOURCE_WAIT','Одновременно допускаются не более двух CPU сборок.')
    cpu=int(profile.get('CPU_threads',1 if profile['environment_kind']=='SYNTHETIC' else 2))
    require(cpu>0,'RESOURCE_PROFILE_REQUIRED','Нужен положительный CPU budget.')
    cpu_capacity=min(limits.get('compute_CPU_threads',len(os.sched_getaffinity(0))),len(os.sched_getaffinity(0)))
    max_jobs=limits.get('max_parallel_jobs',64)
    require(len(reservations)<max_jobs,'RESOURCE_WAIT','Достигнут лимит параллельных заданий.')
    require(cpu+sum(r.get('CPU_threads',0) for r in reservations)<=cpu_capacity,'RESOURCE_WAIT','CPU budget занят другими заданиями.')
    actual=dict(available_RAM_bytes=available_RAM(),free_disk_bytes=shutil.disk_usage(root).free)
    owned_RSS=sum(r.get('current_RSS_bytes',0) for r in reservations)
    available_capacity=actual['available_RAM_bytes']+owned_RSS-limits.get('system_RAM_reserve_bytes',0)
    memory_capacity=min(limits.get('compute_RAM_bytes',available_capacity),available_capacity)
    require(budget['max_RSS_bytes']+sum(r['max_RSS_bytes'] for r in reservations)<=memory_capacity,'RESOURCE_WAIT','Совокупный RAM budget превышает доступную память.')
    disk_reserved=sum(r.get('disk_reserve_bytes',0) for r in reservations)
    require(actual['free_disk_bytes']>=disk_reserved+budget['min_free_disk_bytes'],'RESOURCE_WAIT','Диск зарезервирован другими заданиями.')
    if profile['environment_kind']=='REAL' and not volume:
        devices=[g for g in gpu_inventory() if g['uuid']==profile['gpu_uuid']]
        require(len(devices)==1,'GPU_IDENTITY','Выбранная GPU не обнаружена.');actual.update(devices[0])
    else:actual['free_VRAM_bytes']=0
    for actual_name,min_name in (('available_RAM_bytes','min_available_RAM_bytes'),('free_disk_bytes','min_free_disk_bytes'),('free_VRAM_bytes','min_free_VRAM_bytes')):
        require(actual[actual_name]>=budget[min_name],'RESOURCE_WAIT','Ожидание ресурсов.',resource=actual_name,available=actual[actual_name],required=budget[min_name])
    locks=Path.home()/'.local/share/compass-czi63x/resource-leases';locks.mkdir(parents=True,exist_ok=True)
    if volume and profile.get('cpu_slots'):
        from .cpu_slots import acquire
        if profile['environment_kind']=='REAL':
            from .xy_volume_preflight import require_cpu_qualification
            require_cpu_qualification(root,profile,'ASSEMBLE_XY_3D' if operation in ('CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT') else operation)
        lease,resource,slot=acquire(locks,profile)
        return lease,dict(actual=actual,budget=budget,resource=resource,cpu_slot=slot,reservation=dict(resource_kind='XY_VOLUME_CPU' if volume else 'GPU_OR_OTHER',CPU_threads=cpu,max_RSS_bytes=budget['max_RSS_bytes'],disk_reserve_bytes=budget['min_free_disk_bytes']))
    resource=profile.get('gpu_uuid','synthetic-contract') if profile['environment_kind']=='REAL' else profile.get('fixture_resource_id','synthetic-contract')
    if volume:resource='xy-volume-'+profile['id']
    identifier(resource);lease=(locks/(resource+'.lock')).open('a+b')
    try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        lease.close();raise RemoteError('RESOURCE_WAIT','Ресурс уже занят другим заданием COMPASS.',resource=resource)
    return lease,dict(actual=actual,budget=budget,resource=resource,reservation=dict(resource_kind='XY_VOLUME_CPU' if volume else 'GPU_OR_OTHER',CPU_threads=cpu,max_RSS_bytes=budget['max_RSS_bytes'],disk_reserve_bytes=budget['min_free_disk_bytes']))
