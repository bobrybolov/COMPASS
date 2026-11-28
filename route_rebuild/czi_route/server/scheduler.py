"""One resource owner, durable attempt fencing, adoption before any replay."""
from __future__ import annotations
import json,os,shutil,subprocess,sys,threading,time
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import RemoteError,canonical,digest,input_bundle,new_id,read_json,relative,require
from .store import boot_id

def process_identity(pid):
    p=Path('/proc')/str(pid)
    try:
        fields=(p/'stat').read_text().split(') ',1)[1].split()
        return dict(pid=pid,birth=fields[19],boot=boot_id(),command=(p/'cmdline').read_bytes().decode(errors='replace').replace('\0',' '))
    except (OSError,IndexError):return None

def alive(owner,folder):
    now=process_identity(owner['pid'])
    return bool(now and now['boot']==owner['boot'] and now['birth']==owner['birth'] and str(folder) in now['command'])

class Scheduler:
    def __init__(self,store):
        self.store=store;self.stop=threading.Event();self.thread=None;self.children={};self.last_admission=0
        from .batches import Batches
        self.batches=Batches(store)
    def start(self):
        self.recover();self.thread=threading.Thread(target=self.loop,name='remote-scheduler',daemon=True);self.thread.start()
    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(timeout=3)
        # Guardians retain their resource lease and bounded budget across API shutdown.
        for child in self.children.values():
            if child.poll() is not None:child.wait()
    def recover(self):
        with self.store.db() as c:ids=[r[0] for r in c.execute("SELECT id FROM jobs WHERE state IN ('RUNNING','LAUNCHING','PAUSING','CANCELLING','OUTCOME_UNKNOWN')")]
        for id_ in ids:self.observe(id_,recovery=True)
    def loop(self):
        while not self.stop.wait(.2):
            try:
                with self.store.db() as c:ids=[r[0] for r in c.execute("SELECT id FROM jobs WHERE state IN ('RUNNING','LAUNCHING','PAUSING','CANCELLING','OUTCOME_UNKNOWN')")]
                for id_ in ids:self.observe(id_)
                for pid,child in list(self.children.items()):
                    if child.poll() is not None:child.wait();del self.children[pid]
                self.batches.tick()
                self.launch_next()
            except Exception as e:
                atomic_json(self.store.root/'scheduler_error.json',dict(at=time.time(),error=repr(e)))

    def observe(self,id_,recovery=False):
        job=self.store.job(id_);folder=self.store.root/'jobs'/id_
        if not job['attempt']:return
        attempt=folder/'attempts'/job['attempt'];terminal=attempt/'terminal.json';owner_path=attempt/'owner.json'
        if terminal.exists():
            t=read_json(terminal)
            if owner_path.exists() and alive(read_json(owner_path),attempt):return
            require(t.get('fence')==job['fence'],'STALE_ATTEMPT','Результат устаревшего attempt не принимается.')
            state=t['state'];require(state in ('SUCCEEDED','PAUSED','CANCELLED','FAILED','INTERRUPTED'))
            result=None
            if t.get('result'):
                result=t['result'];artifacts=[]
                for item in result.pop('output_files',[]):
                    path=(folder/item['file']).resolve();require(path.is_relative_to(folder.resolve()) and not path.is_symlink())
                    require(file_hash(path)==item['sha256'],'RESULT_INTEGRITY','Изменился результат worker.')
                    h=item['sha256'];obj=self.store.root/'objects'/h
                    if not obj.exists():
                        temp=obj.with_name('.'+new_id());shutil.copyfile(path,temp)
                        with temp.open('rb') as stream:os.fsync(stream.fileno())
                        temp.replace(obj);os.chmod(obj,0o444)
                    require(file_hash(obj)==h,'RESULT_INTEGRITY','Изменился серверный объект.')
                    fd=os.open(obj.parent,os.O_RDONLY|os.O_DIRECTORY)
                    try:os.fsync(fd)
                    finally:os.close(fd)
                    name=item['file']
                    with self.store.db() as c:c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(job['project'],h,path.stat().st_size,name))
                    artifacts.append(dict(artifact_id=h,sha256=h,name=name,size_bytes=path.stat().st_size))
                result['artifacts']=artifacts
                if state in ('PAUSED','CANCELLED') and result.get('state')=='CUMULATIVE_CHECKPOINT_READY':
                    atomic_json(attempt/'checkpoint-result.json',result)
                else:
                    atomic_json(folder/'committed_result.json',result)
                    self.store.commit_result(job,result)
            with self.store.db() as c:
                current=c.execute('SELECT fence FROM jobs WHERE id=?',(id_,)).fetchone()
                require(current[0]==job['fence'],'STALE_ATTEMPT','Fencing token изменился.')
                c.execute('UPDATE jobs SET state=?,result=?,error=? WHERE id=?',(state,canonical(result).decode() if result else None,canonical(t.get('error')).decode() if t.get('error') else None,id_))
                self.store.event(c,job['project'],'JOB_TERMINAL',dict(id=id_,state=state))
            return
        if owner_path.exists():
            owner=read_json(owner_path)
            if alive(owner,attempt):return
            child_path=attempt/'child.json'
            if child_path.exists():
                child=read_json(child_path)
                if alive(child,attempt):
                    with self.store.db() as c:c.execute("UPDATE jobs SET state='OUTCOME_UNKNOWN' WHERE id=?",(id_,))
                    return
                worker_terminal=attempt/'worker_terminal.json'
                if worker_terminal.exists():
                    receipt=read_json(worker_terminal)
                    require(receipt.get('fence')==job['fence'] and receipt.get('job_id')==job['id'],'STALE_ATTEMPT','Worker receipt не соответствует исходному attempt.')
                    atomic_json(terminal,dict(receipt,guardian_lost=True));return
            elif owner['boot']==boot_id():
                # Missing child proof is not proof that exec never happened.
                with self.store.db() as c:c.execute("UPDATE jobs SET state='OUTCOME_UNKNOWN' WHERE id=?",(id_,))
                return
            # A verified old boot or missing exact owned runner cannot be adopted.
            state='INTERRUPTED' if owner['boot']!=boot_id() or process_identity(owner['pid']) is None else 'OUTCOME_UNKNOWN'
        else:
            if not recovery and time.time()-attempt.stat().st_mtime<10:return
            state='OUTCOME_UNKNOWN'
        with self.store.db() as c:c.execute('UPDATE jobs SET state=? WHERE id=?',(state,id_))

    def launch_next(self):
        if time.monotonic()-self.last_admission<.2:return
        self.last_admission=time.monotonic()
        with self.store.db() as c:
            rows=c.execute("SELECT id FROM jobs WHERE state IN ('QUEUED','WAIT_RESOURCE') ORDER BY created").fetchall()
            reservations=[]
            for active in c.execute("SELECT id,attempt FROM jobs WHERE state IN ('RUNNING','LAUNCHING','PAUSING','CANCELLING','OUTCOME_UNKNOWN')"):
                request_path=self.store.root/'jobs'/active['id']/'attempts'/str(active['attempt'])/'request.json'
                if request_path.exists():
                    a=read_json(request_path)['admission'];reservation=dict(a.get('reservation',dict(CPU_threads=2,max_RSS_bytes=a['budget']['max_RSS_bytes'],disk_reserve_bytes=a['budget']['min_free_disk_bytes'])))
                    heartbeat=request_path.parent/'heartbeat.json'
                    reservation['current_RSS_bytes']=read_json(heartbeat).get('RSS_bytes',0) if heartbeat.exists() else 0
                    reservations.append(reservation)
            selected=False
            for row in rows:
                job=self.store.job(row[0]);spec=job['spec']
                try:
                    parent=c.execute('SELECT b.id,b.intent,b.deadline FROM batch_dispatches d JOIN batches b ON b.id=d.batch WHERE d.job=?',(job['id'],)).fetchone()
                    if parent and parent['intent']!='RUN':
                        c.execute('UPDATE jobs SET state=?,intent=? WHERE id=?',('PAUSED' if parent['intent']=='PAUSE' else 'CANCELLED',parent['intent'],job['id']));continue
                    if parent and parent['deadline']<=time.time():
                        c.execute("UPDATE jobs SET state='PAUSED',intent='PAUSE' WHERE id=?",(job['id'],));continue
                    from .batches import writable
                    writable(self.store,job['project'])
                    profile=next((p for p in self.store.profiles() if p['id']==spec['profile_id']),None)
                    require(profile is not None,'PROFILE_NOT_CONFIGURED','Профиль удалён после постановки в очередь.')
                    binding=self.store.verify_binding(job['id'],spec,profile)
                    payload=self.store.artifact(job['project'],spec['payload_artifact'])
                    bundle=input_bundle(read_json(payload['path']))
                    from ..batch_contracts import execution_scope
                    scope=execution_scope(spec['operation'],bundle['request'])
                    if spec['environment_kind']=='REAL':
                        from .qualification import require_qualification
                        qualified=require_qualification(self.store.root,profile,scope)
                    from .resources import admit
                    lease,admission=admit(self.store.root,profile,scope,reservations=reservations)
                    selected=True;break
                except RemoteError as error:
                    state='WAIT_RESOURCE' if error.code=='RESOURCE_WAIT' else 'FAILED'
                    c.execute('UPDATE jobs SET state=?,error=? WHERE id=?',(state,canonical(error.as_dict()).decode(),job['id']))
            if not selected:return
            try:
                folder=self.store.root/'jobs'/job['id'];folder.mkdir(exist_ok=True)
                attempt_id=new_id();attempt=folder/'attempts'/attempt_id;attempt.mkdir(parents=True)
                fence=job['fence']+1
                payload=self.store.artifact(job['project'],spec['payload_artifact'])
                bundle=input_bundle(read_json(payload['path']));inputs=folder/'inputs';inputs.mkdir(exist_ok=True)
                for name,h in bundle['files'].items():
                    obj=self.store.artifact(job['project'],h);require(file_hash(obj['path'])==h,'INPUT_INTEGRITY','Изменился immutable input.')
                    path=inputs/relative(name);path.parent.mkdir(parents=True,exist_ok=True)
                    if path.exists():require(not path.is_symlink() and file_hash(path)==h)
                    else:os.link(obj['path'],path)
                deadline=parent['deadline'] if parent else time.time()+spec['wall_seconds']
                request=dict(schema='compass.remote-worker/1',job_id=job['id'],project_id=job['project'],operation=spec['operation'],
                             environment_kind=spec['environment_kind'],profile=profile,request=bundle['request'],
                             inputs=str(inputs),folder=str(folder),attempt=str(attempt),fence=fence,workspace_root=str(self.store.root),
                             deadline=deadline,deadline_monotonic=time.monotonic()+max(0,deadline-time.time()),spec_hash=digest(spec),source_hash=self.store.source_hash,execution_binding=binding,admission=admission,
                             budget_authorization=dict(kind='BATCH_EXPLICIT_INTENT',batch_id=parent['id'],deadline=deadline) if parent else dict(kind='V1_FROZEN_JOB_SPEC'))
                if spec['environment_kind']=='REAL':request['qualified_runtime']=read_json(self.store.root/qualified['evidence_file'])['evidence']['runtime']
                atomic_json(attempt/'request.json',request);atomic_json(folder/'intent.json',dict(intent='RUN',fence=fence))
                c.execute("UPDATE jobs SET state='LAUNCHING',fence=?,attempt=?,error=NULL WHERE id=?",(fence,attempt_id,job['id']))
            except Exception as error:
                lease.close()
                payload=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error))
                c.execute("UPDATE jobs SET state='FAILED',error=? WHERE id=?",(canonical(payload).decode(),job['id']))
                return
        # A lost launch response is reconciled by the original attempt/owner, never replayed.
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[2]),PYTHONNOUSERSITE='1',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MALLOC_ARENA_MAX='2',COMPASS_RESOURCE_LEASE_FD=str(lease.fileno()),CUBLAS_WORKSPACE_CONFIG=':4096:8')
        try:
            with (attempt/'runner.log').open('ab') as log:
                child=subprocess.Popen([sys.executable,'-B','-m','czi_route.server.runner',str(attempt/'request.json')],env=env,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True,pass_fds=(lease.fileno(),))
                self.children[child.pid]=child
        finally:lease.close()
        with self.store.db() as c:
            c.execute("UPDATE jobs SET state='RUNNING' WHERE id=? AND fence=? AND state='LAUNCHING'",(job['id'],fence))
            self.store.event(c,job['project'],'JOB_RUNNING',dict(id=job['id'],fence=fence))
