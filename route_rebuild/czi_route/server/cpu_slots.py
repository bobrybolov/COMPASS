"""Host CPU slots share budgets and process-held, crash-safe flock fencing."""
import argparse,fcntl,json,os,subprocess,sys,time
from pathlib import Path
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import identifier,read_json,require,digest,new_id


def validate(profile):
    slots=profile.get('cpu_slots')
    require(isinstance(slots,list) and 1<=len(slots)<=2 and len(set(slots))==len(slots),'CPU_SLOT_PROFILE','Нужно1–2разных CPU-slot ID.')
    for slot in slots:identifier(slot)
    identifier(profile.get('cpu_pool','xy-volume'))
    require(profile.get('device')=='cpu' and 'gpu_uuid' not in profile and type(profile.get('CPU_threads')) is int and profile['CPU_threads']>0,'CPU_SLOT_PROFILE','Нужен CPU budget без фиктивной GPU identity.')
    return slots


def acquire(directory,profile):
    slots=validate(profile);pool=profile.get('cpu_pool','xy-volume')
    for slot in slots:
        resource='cpu-'+pool+'-'+slot;lease=(Path(directory)/(resource+'.lock')).open('a+b')
        try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB);return lease,resource,slot
        except BlockingIOError:lease.close()
    require(False,'RESOURCE_WAIT','Все квалифицированные CPU slots заняты.')


def require_measurement(root,profile):
    path=Path(root)/profile.get('pipeline_performance_receipt','UNCONFIGURED')
    require(path.resolve().is_relative_to(Path(root).resolve()) and path.is_file(),'CPU_SLOT_PERFORMANCE_REQUIRED','Сначала повторный профиль полного цикла на этом сервере.')
    v=read_json(path)
    from .qualification import code_identity
    require(v.get('schema')=='compass.xy-volume-performance/1' and v.get('source_hash')==code_identity()
            and v.get('boot_id')==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            and v.get('bottleneck')=='CPU_ASSEMBLY' and v.get('correctness')=='EXACT'
            and v.get('completed_batches',0)>=2,'CPU_SLOT_PERFORMANCE_REQUIRED','Нет совместимого повторного профиля CPU bottleneck.')
    return file_hash(path)


def probe(root,profile,input_path):
    """Optional qualification after profiling; two separate native processes."""
    slots=validate(profile);measurement=require_measurement(root,profile)
    from .resources import admit
    from czi_route import xy_volume_runtime as R
    root=Path(root);folder=root/'qualifications'/('cpu-slots-'+new_id());folder.mkdir(parents=True)
    fixture=dict(profile,id='cpu-slot-probe',environment_kind='SYNTHETIC');leases=[];children=[]
    try:
        reservations=[]
        for slot in slots:
            lease,facts=admit(root,fixture,'ASSEMBLE_XY_3D',reservations=reservations);leases.append(lease);reservations.append(facts['reservation'])
            dest=folder/slot
            child=subprocess.Popen([sys.executable,'-B','-m','czi_route.server.cpu_slots','--worker',str(input_path),str(dest)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,pass_fds=(lease.fileno(),));children.append((child,dest))
        records=[]
        for child,dest in children:
            _,error=child.communicate(timeout=120);require(child.returncode==0,'CPU_SLOT_PROBE',error.decode()[-2000:]);records.append(read_json(dest/'parallel-proof.json'));R.read(dest/'unit.json',strict=True)
        if len(slots)==2:require(max(v['started'] for v in records)<min(v['finished'] for v in records),'CPU_SLOT_PROBE','Нет фактического перекрытия исполнителей.')
        files=['labels_core.ome.tif','objects.jsonl']
        require(all(len({file_hash(dest/n) for _,dest in children})==1 for n in files),'CPU_SLOT_PROBE','Параллельные workers дали разные маски/objects.')
        value=dict(slots=slots,pool=profile.get('cpu_pool','xy-volume'),parallel=True,measurement_sha256=measurement,records=records)
        atomic_json(folder/'evidence.json',value);return value
    finally:
        for child,_ in children:
            if child.poll() is None:child.terminate();child.wait(timeout=10)
        for lease in leases:lease.close()


def main():
    p=argparse.ArgumentParser();p.add_argument('--worker',nargs=2,required=True);a=p.parse_args()
    from czi_route import xy_volume_input as I,xy_volume_profiles as P,xy_volume_runtime as R
    source,folder=map(Path,a.worker);started=time.monotonic();v=I.read(source,False)
    R.assemble(source,P.profile('G0',v['grid']['spacing_zyx_um']),folder)
    # Keep process leases long enough to observe concurrent ownership. No
    # numerical parameter or thread setting is changed by this proof interval.
    time.sleep(.25);atomic_json(folder/'parallel-proof.json',dict(pid=os.getpid(),started=started,finished=time.monotonic()))

if __name__=='__main__':main()
