"""Durable commands/transfers/queue owned by exactly one backend process."""
from __future__ import annotations
from contextlib import contextmanager
import fcntl,hashlib,json,os,shutil,sqlite3,threading,time
from pathlib import Path
from ..core import atomic_json,atomic_bytes,file_hash
from ..remote_contracts import (SCHEMA,RemoteError,canonical,digest,fields,identifier,input_bundle,job_spec,
                              new_id,read_json,relative,require,sha256,transfer_manifest)

def boot_id():return Path('/proc/sys/kernel/random/boot_id').read_text().strip()

class Store:
    def __init__(self,root,*,test_fixtures=False):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)
        self.lock=(self.root/'.server.lock').open('a+b')
        try:fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.close();raise RemoteError('SERVER_ALREADY_OWNED','Этот workspace уже открыт сервером.')
        self.mutex=threading.RLock();self.test_fixtures=test_fixtures
        for name in ('objects','transfers','projects','jobs'): (self.root/name).mkdir(exist_ok=True)
        identity_path=self.root/'identity.json'
        if not identity_path.exists():atomic_json(identity_path,dict(server_id=new_id(),workspace_id=new_id()))
        self.identity=read_json(identity_path);self.instance=new_id();self.boot=boot_id()
        with self.db() as c:c.executescript('''
          CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY,hash TEXT NOT NULL,response TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,snapshot TEXT NOT NULL,revision INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS project_input_metadata(project TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS project_frozen_inputs(project TEXT PRIMARY KEY,snapshot TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS project_outputs(project TEXT,job TEXT,value TEXT NOT NULL,PRIMARY KEY(project,job));
          CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY,project TEXT NOT NULL,manifest TEXT NOT NULL,state TEXT NOT NULL,expires REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS parts(transfer_id TEXT,index_n INTEGER,hash TEXT NOT NULL,PRIMARY KEY(transfer_id,index_n));
          CREATE TABLE IF NOT EXISTS artifacts(project TEXT,hash TEXT,size INTEGER,name TEXT,PRIMARY KEY(project,hash));
          CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,project TEXT NOT NULL,spec TEXT NOT NULL,state TEXT NOT NULL,intent TEXT NOT NULL,fence INTEGER NOT NULL,attempt TEXT,result TEXT,error TEXT,created REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,project TEXT,kind TEXT,value TEXT,at REAL);
        ''')
        from .batches import initialize
        initialize(self)

    @contextmanager
    def db(self):
        with self.mutex:
            c=sqlite3.connect(self.root/'workspace.sqlite3',timeout=20)
            c.row_factory=sqlite3.Row;c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL')
            try:
                with c:yield c
            finally:c.close()

    def close(self):self.lock.close()
    def prior_command(self,id_,payload):
        identifier(id_)
        with self.db() as c:row=c.execute('SELECT * FROM commands WHERE id=?',(id_,)).fetchone()
        if row:
            require(row['hash']==digest(payload),'COMMAND_ID_CONFLICT','Command ID уже связан с другим содержимым.')
            return json.loads(row['response'])
        return None
    def event(self,c,project,kind,value):
        c.execute('INSERT INTO events(project,kind,value,at) VALUES(?,?,?,?)',(project,kind,canonical(value).decode(),time.time()))
    def command(self,c,command_id,payload,action):
        identifier(command_id);h=digest(payload);row=c.execute('SELECT * FROM commands WHERE id=?',(command_id,)).fetchone()
        if row:
            require(row['hash']==h,'COMMAND_ID_CONFLICT','Command ID уже связан с другим содержимым.')
            return json.loads(row['response'])
        response=action();c.execute('INSERT INTO commands VALUES(?,?,?)',(command_id,h,canonical(response).decode()));return response

    def project(self,project_id):
        identifier(project_id)
        with self.db() as c:row=c.execute('SELECT * FROM projects WHERE id=?',(project_id,)).fetchone()
        require(row is not None,'PROJECT_NOT_FOUND','Серверный проект не найден.')
        with self.db() as c:
            closed=c.execute('SELECT target FROM transferred_projects WHERE project=?',(project_id,)).fetchone()
            staging=c.execute('SELECT state FROM handoff_imports WHERE project=?',(project_id,)).fetchone()
        snapshot=json.loads(row['snapshot']);known={r['id'] for r in snapshot['records'] if r['kind']=='remote_result'}
        with self.db() as c:outputs=c.execute('SELECT job,value FROM project_outputs WHERE project=? ORDER BY rowid',(project_id,)).fetchall()
        snapshot['records'].extend(dict(kind='remote_result',id=r['job'],value=json.loads(r['value'])) for r in outputs if r['job'] not in known)
        return dict(id=row['id'],revision=row['revision'],snapshot=snapshot,
                    authority_state='TRANSFERRED' if closed else 'IMPORTING' if staging and staging[0]!='READY' else 'SERVER',
                    handoff_target=json.loads(closed[0]) if closed else None)

    def import_project(self,value):
        fields(value,('command_id','snapshot'))
        snapshot=value['snapshot'];fields(snapshot,('schema','project_id','title','biological_n','source_revision','records'),('specimen','source_snapshot_hash'))
        require(snapshot['schema']=='compass.project-snapshot/1' and type(snapshot['biological_n']) is int and snapshot['biological_n']==1)
        require(isinstance(snapshot['title'],str) and 0<len(snapshot['title'])<=512 and type(snapshot['source_revision']) is int and snapshot['source_revision']>=0)
        require(isinstance(snapshot['records'],list) and len(snapshot['records'])<=100000)
        for record in snapshot['records']:
            fields(record,('kind','id','value'));identifier(record['kind']);require(isinstance(record['value'],dict) and isinstance(record['id'],str) and 0<len(record['id'])<=2048)
        canonical(snapshot)
        project=identifier(snapshot['project_id']);require(isinstance(snapshot['records'],list) and len(snapshot['records'])<=100000)
        with self.db() as c:
            def action():
                old=c.execute('SELECT snapshot FROM projects WHERE id=?',(project,)).fetchone()
                if old:require(json.loads(old[0])==snapshot,'PROJECT_IDENTITY_CONFLICT','Проект сервера имеет другую исходную ревизию.')
                else:
                    c.execute('INSERT INTO projects VALUES(?,?,0)',(project,canonical(snapshot).decode()))
                    # Server-local project data, never a mounted or live client SQLite.
                    folder=self.root/'projects'/project;folder.mkdir(exist_ok=True)
                    atomic_json(folder/'.server-authority.json',self.identity)
                    from ..project import Project
                    with Project(folder,snapshot['title'],snapshot.get('specimen'),remote_owner=self.identity) as p:
                        with p.db:
                            p._set_meta('id',project);p._set_meta('remote_authority',self.identity)
                            for record in snapshot['records']:
                                fields(record,('kind','id','value'));identifier(record['kind']);require(isinstance(record['value'],dict))
                                p._put_no_commit(record['kind'],str(record['id']),record['value'])
                    atomic_json(folder/'source_snapshot.json',snapshot)
                    self.event(c,project,'PROJECT_IMPORTED',dict(project_id=project))
                return dict(project_id=project,revision=0,authority='SERVER',snapshot_hash=digest(snapshot),**self.identity)
            return self.command(c,value['command_id'],value,action)

    def create_transfer(self,value):
        fields(value,('command_id','project_id','manifest','expires_in'))
        project=self.project(value['project_id'])['id'];manifest=transfer_manifest(value['manifest'])
        from .batches import writable
        writable(self,project,allow_staging=True)
        require(type(value['expires_in']) is int and 60<=value['expires_in']<=604800)
        with self.db() as c:
            def action():
                id_=new_id();folder=self.root/'transfers'/id_;folder.mkdir()
                file=manifest['files'][0];obj=self.root/'objects'/file['sha256']
                reused=obj.is_file() and not obj.is_symlink() and obj.stat().st_size==file['size_bytes'] and file_hash(obj)==file['sha256']
                if not reused:
                    limits=read_json(self.root/'limits.json') if (self.root/'limits.json').exists() else {}
                    reserve=limits.get('disk_reserve_bytes',16*1024**2 if self.test_fixtures else 1024**3)
                    maximum=limits.get('max_file_bytes',1024**4)
                    pending=sum(json.loads(r[0])['files'][0]['size_bytes']*2 for r in c.execute("SELECT manifest FROM transfers WHERE state='TRANSFERRING' AND expires>?",(time.time(),)))
                    require(file['size_bytes']<=maximum,'TRANSFER_QUOTA','Файл превышает лимит сервера.')
                    require(shutil.disk_usage(self.root).free>=reserve+pending+file['size_bytes']*2,'DISK_RESERVE','Недостаточно места с учётом незавершённых передач и резерва.')
                state='COMPLETED' if reused else 'TRANSFERRING'
                c.execute('INSERT INTO transfers VALUES(?,?,?,?,?)',(id_,project,canonical(manifest).decode(),state,time.time()+value['expires_in']))
                if reused:c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(project,file['sha256'],file['size_bytes'],file['relative_name']))
                return dict(id=id_,state=state,manifest_sha256=digest(manifest),verified_parts=[],reused_exact_object=reused)
            return self.command(c,value['command_id'],value,action)

    def transfer(self,id_):
        identifier(id_)
        with self.db() as c:
            row=c.execute('SELECT * FROM transfers WHERE id=?',(id_,)).fetchone();require(row is not None,'TRANSFER_NOT_FOUND','Передача не найдена.')
            parts=[r[0] for r in c.execute('SELECT index_n FROM parts WHERE transfer_id=? ORDER BY index_n',(id_,))]
        return dict(id=id_,project_id=row['project'],manifest=json.loads(row['manifest']),state=row['state'],expires=row['expires'],verified_parts=parts)

    def put_part(self,id_,index,data):
        t=self.transfer(id_);require(t['state']=='TRANSFERRING' and time.time()<t['expires'],'TRANSFER_NOT_ACTIVE','Передача завершена или истекла.')
        parts=t['manifest']['files'][0]['parts'];require(0<=index<len(parts));part=parts[index]
        require(len(data)==part['size_bytes'] and hashlib.sha256(data).hexdigest()==part['sha256'],'PART_INTEGRITY','Размер или SHA части не совпал.')
        with self.db() as c:
            old=c.execute('SELECT hash FROM parts WHERE transfer_id=? AND index_n=?',(id_,index)).fetchone()
            if old:require(old[0]==part['sha256']);return dict(part_index=index,verified=True)
            target=self.root/'transfers'/id_/f'{index:06d}.part';atomic_bytes(target,data)
            c.execute('INSERT INTO parts VALUES(?,?,?)',(id_,index,part['sha256']))
        return dict(part_index=index,verified=True)

    def finalize_transfer(self,id_,value):
        fields(value,('command_id',));t=self.transfer(id_);file=t['manifest']['files'][0]
        with self.db() as c:
            def action():
                if t['state']=='COMPLETED':return dict(id=id_,state='COMPLETED',artifact_id=file['sha256'],sha256=file['sha256'],size_bytes=file['size_bytes'])
                require(time.time()<t['expires'],'TRANSFER_EXPIRED','Передача истекла.')
                require(t['verified_parts']==list(range(len(file['parts']))),'TRANSFER_INCOMPLETE','Не все части проверены.')
                obj=self.root/'objects'/file['sha256'];temporary=obj.with_name('.'+new_id()+'.part')
                try:
                    with temporary.open('xb') as output:
                        for index,part in enumerate(file['parts']):
                            p=self.root/'transfers'/id_/f'{index:06d}.part';require(file_hash(p)==part['sha256'],'PART_INTEGRITY','Повреждена сохранённая часть.')
                            with p.open('rb') as source:shutil.copyfileobj(source,output,1024**2)
                        output.flush();os.fsync(output.fileno())
                    require(temporary.stat().st_size==file['size_bytes'] and file_hash(temporary)==file['sha256'],'FILE_INTEGRITY','Полный SHA файла не совпал.')
                    if obj.exists():require(file_hash(obj)==file['sha256'],'ARTIFACT_CORRUPT','Повреждён объект сервера.');temporary.unlink()
                    else:temporary.replace(obj);os.chmod(obj,0o444)
                    fd=os.open(obj.parent,os.O_RDONLY|os.O_DIRECTORY)
                    try:os.fsync(fd)
                    finally:os.close(fd)
                    c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(t['project_id'],file['sha256'],file['size_bytes'],file['relative_name']))
                    c.execute("UPDATE transfers SET state='COMPLETED' WHERE id=?",(id_,))
                    return dict(id=id_,state='COMPLETED',artifact_id=file['sha256'],sha256=file['sha256'],size_bytes=file['size_bytes'])
                finally:
                    if temporary.exists():temporary.unlink()
            result=self.command(c,value['command_id'],dict(transfer_id=id_,**value),action)
        # The immutable object and ledger are committed before disposable part cleanup.
        for p in (self.root/'transfers'/id_).glob('*.part'):p.unlink(missing_ok=True)
        return result

    def artifact(self,project,id_):
        identifier(project);sha256(id_)
        with self.db() as c:exists=c.execute('SELECT 1 FROM projects WHERE id=?',(project,)).fetchone()
        require(exists is not None,'PROJECT_NOT_FOUND','Серверный проект не найден.')
        with self.db() as c:row=c.execute('SELECT * FROM artifacts WHERE project=? AND hash=?',(project,id_)).fetchone()
        require(row is not None,'ARTIFACT_NOT_FOUND','Артефакт не зарегистрирован в проекте.')
        path=self.root/'objects'/id_;require(path.is_file() and not path.is_symlink(),'ARTIFACT_MISSING','Файл артефакта недоступен.')
        return dict(id=id_,sha256=id_,size_bytes=row['size'],name=row['name'],path=path)

    def project_metadata(self,project):
        from .project_metadata import metadata
        return metadata(self,project)

    def input_project(self,project):
        from .project_metadata import input_project
        return input_project(self,project)

    def input_refs(self,project,value):
        from .project_metadata import input_refs
        return input_refs(self,project,value)

    def profiles(self):
        values=[]
        cfg=self.root/'profiles.json'
        if cfg.exists():
            for p in read_json(cfg):
                identifier(p['id']);values.append(p)
        if self.test_fixtures:values.append(dict(id='synthetic-contract',title='Тестовый сервер · синтетические данные',environment_kind='SYNTHETIC',device='cpu',qualified=True,operations=['SUITABILITY_RANK3','FINETUNE_FIXED_50','FINETUNE_ADAPTIVE','APPLY_PROJECT_3D','COMPARE_ABC','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'],python=os.sys.executable))
        if self.test_fixtures:
            from ..xy_volume_remote import CPU_OPERATIONS
            for p in values:
                if p['id']=='synthetic-contract':p['operations']+=list(CPU_OPERATIONS)
                if p['id']=='synthetic-contract':p['operations']+=['FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY']
        return values

    def public_profiles(self):
        result=[]
        for profile in self.profiles():
            public={k:profile[k] for k in ('id','title','environment_kind','device','dtype','AMP','TF32','gpu_uuid','operations','resources','CPU_threads','cpu_pool','cpu_slots','inference_tile_batch','relative_position_backend','driver_version') if k in profile}
            public['profile_sha256']=digest(profile)
            public['qualified']=profile.get('qualified',False)
            if profile['environment_kind']=='REAL':
                from .qualification import require_qualification
                receipts=[];allowed=[];blocked={}
                for op in profile.get('operations',[]):
                    try:receipts.append(require_qualification(self.root,profile,op));allowed.append(op)
                    except (RemoteError,OSError,KeyError,ValueError) as error:blocked[op]=getattr(error,'code','PROFILE_INVALID')
                public.update(qualified=bool(allowed),operations=allowed,declared_operations=profile.get('operations',[]),blocked_operations=blocked)
                if receipts:
                    public['qualification_id']=receipts[0].get('id');public['runtime_lock_sha256']=receipts[0].get('runtime_lock_sha256')
                    facts=read_json(self.root/receipts[0]['evidence_file'])['evidence']['runtime']
                    public.update(GPU_name=facts.get('GPU_name'),VRAM_bytes=facts.get('VRAM_bytes'))
                    if 'SELECT_XY_3D_METHOD' in allowed:public['assembly_runtime']=facts
                else:public['reason']=next(iter(blocked.values()),'GPU_NOT_QUALIFIED')
            if 'ASSEMBLE_XY_3D' in public.get('operations',[]):public['assembly_methods']=['G0','G1']+(['U0'] if profile.get('useg_python') else [])
            result.append(public)
        return result

    def commit_result(self,job,result):
        """Idempotent domain outbox readback; only the backend writes Project SQLite."""
        from ..project import Project
        context=job.get('spec',{}).get('operation_context')
        if context:
            from ..operation_context import OperationContext
            OperationContext.read(context,changing=True).verify_payload(result)
        with Project(self.root/'projects'/job['project'],remote_owner=self.identity) as p:
            previous=p.get('remote_result',job['id'])
            if previous is not None:require(previous==result,'RESULT_CONFLICT','Ранее принят другой результат задания.')
            else:
                records=[('remote_result',job['id'],result)]
                for index,model in enumerate(result.get('models',[]) if isinstance(result.get('models'),list) else []):
                    records.append(('remote_model',job['id']+'-'+str(index),dict(model,remote_job_id=job['id'])))
                p.put_many(records)
        from .project_metadata import ensure_inputs
        ensure_inputs(self,job['project'])
        with self.db() as c:
            previous=c.execute('SELECT value FROM project_outputs WHERE project=? AND job=?',(job['project'],job['id'])).fetchone()
            if previous:require(json.loads(previous[0])==result,'RESULT_CONFLICT','Другой результат в output ledger.')
            else:
                c.execute('INSERT INTO project_outputs VALUES(?,?,?)',(job['project'],job['id'],canonical(result).decode()))
                c.execute('UPDATE projects SET revision=revision+1 WHERE id=?',(job['project'],))

    def create_job(self,value):
        spec=job_spec(value);prior=self.prior_command(spec['command_id'],spec)
        if prior is not None:return prior
        from ..remote_operation_context import validate,validate_request
        context=validate(spec,self)
        project=self.input_project(spec['project_id'])
        from .batches import writable
        writable(self,project['id'])
        if 'expected_input_sha256' in spec:
            from ..remote_inputs import input_snapshot_hash
            require(input_snapshot_hash(project['snapshot'])==spec['expected_input_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменились frozen inputs проекта.')
        else:require(project['revision']==spec['expected_revision'],'STALE_PROJECT','Проект сервера изменился; обновите снимок.')
        profiles={p['id']:p for p in self.profiles()};require(spec['profile_id'] in profiles,'PROFILE_NOT_CONFIGURED','Профиль не настроен.')
        profile=profiles[spec['profile_id']]
        payload=self.artifact(spec['project_id'],spec['payload_artifact'])
        require(payload['size_bytes']<=16*1024**2,'INPUT_MANIFEST_TOO_LARGE','Манифест слишком велик.')
        bundle=input_bundle(read_json(payload['path']))
        validate_request(context,bundle['request'])
        from ..batch_contracts import execution_scope
        scope=execution_scope(spec['operation'],bundle['request'])
        require((spec['environment_kind']=='REAL' or profile.get('qualified')) and profile['environment_kind']==spec['environment_kind'] and scope in profile.get('operations',[]),'PROFILE_NOT_QUALIFIED','Профиль не проверен для этого задания.')
        for h in bundle['files'].values():self.artifact(spec['project_id'],h)
        if spec['environment_kind']=='REAL' and scope=='SUITABILITY_RANK3':
            from ..scoring_requirements import check_remote_request
            check_remote_request(bundle['request'],bundle['files'],
                                 lambda name:self.artifact(project['id'],bundle['files'][name])['path'])
        if spec['environment_kind']=='REAL':
            from .qualification import require_qualification
            require_qualification(self.root,profile,scope)
        with self.db() as c:
            def action():
                writable(self,spec['project_id'])
                current=c.execute('SELECT revision FROM projects WHERE id=?',(spec['project_id'],)).fetchone()
                if 'expected_input_sha256' in spec:
                    frozen=json.loads(c.execute('SELECT value FROM project_input_metadata WHERE project=?',(spec['project_id'],)).fetchone()[0])
                    require(frozen['input_sha256']==spec['expected_input_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменились frozen inputs до принятия команды.')
                else:require(current[0]==spec['expected_revision'],'STALE_PROJECT','Проект сервера изменился до принятия команды.')
                id_=new_id();folder=self.root/'jobs'/id_;folder.mkdir()
                atomic_json(folder/'execution_binding.json',dict(schema='compass.execution-binding/1',source_hash=self.source_hash,profile_hash=digest(profile),spec_hash=digest(spec),server_id=self.identity['server_id'],workspace_id=self.identity['workspace_id']))
                c.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?)',(id_,spec['project_id'],canonical(spec).decode(),'QUEUED','RUN',0,None,None,None,time.time()))
                self.event(c,spec['project_id'],'JOB_CREATED',dict(id=id_,state='QUEUED'))
                return dict(id=id_,state='QUEUED')
            return self.command(c,spec['command_id'],spec,action)

    def register_output(self,project,path,name):
        """One writer publishes an immutable worker file after full hash/readback."""
        path=Path(path);require(path.is_file() and not path.is_symlink(),'RESULT_INTEGRITY','Нет целого файла результата.')
        h=file_hash(path);obj=self.root/'objects'/h
        if not obj.exists():
            temp=obj.with_name('.'+new_id())
            try:
                limits=read_json(self.root/'limits.json') if (self.root/'limits.json').exists() else {}
                require(shutil.disk_usage(self.root).free>=path.stat().st_size+limits.get('disk_reserve_bytes',16*1024**2 if self.test_fixtures else 1024**3),'DISK_RESERVE','Нет места для атомарной публикации результата.')
                shutil.copyfile(path,temp)
                with temp.open('rb') as stream:os.fsync(stream.fileno())
                require(file_hash(temp)==h,'RESULT_INTEGRITY','Изменился публикуемый файл.')
                temp.replace(obj);os.chmod(obj,0o444)
                fd=os.open(obj.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(fd)
                finally:os.close(fd)
            finally:temp.unlink(missing_ok=True)
        require(file_hash(obj)==h,'RESULT_INTEGRITY','Повреждён immutable object.')
        with self.db() as c:c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(project,h,path.stat().st_size,name))
        return dict(artifact_id=h,sha256=h,size_bytes=path.stat().st_size,name=name)

    def missing_objects(self,value):
        fields(value,('project_id','objects'));project=self.project_metadata(value['project_id'])['id']
        from .batches import writable
        writable(self,project,allow_staging=True)
        require(isinstance(value['objects'],list) and len(value['objects'])<=10000)
        present=[];missing=[]
        for item in value['objects']:
            fields(item,('sha256','size_bytes'));h=sha256(item['sha256'])
            require(type(item['size_bytes']) is int and item['size_bytes']>=0)
            path=self.root/'objects'/h
            if item['size_bytes']==0:
                require(h==hashlib.sha256(b'').hexdigest(),'OBJECT_INTEGRITY','Неверный SHA пустого файла.')
                if not path.exists():atomic_bytes(path,b'');os.chmod(path,0o444)
            if path.is_file() and not path.is_symlink() and path.stat().st_size==item['size_bytes'] and file_hash(path)==h:
                with self.db() as c:c.execute('INSERT OR IGNORE INTO artifacts VALUES(?,?,?,?)',(project,h,item['size_bytes'],h))
                present.append(h)
            else:missing.append(h)
        return dict(present=present,missing=missing,verified=True)

    def verify_binding(self,id_,spec,profile):
        path=self.root/'jobs'/id_/'execution_binding.json'
        require(path.is_file(),'EXECUTION_BINDING_MISSING','У исходного задания нет подтверждённой execution binding; новый attempt запрещён.')
        binding=read_json(path)
        require(binding==dict(schema='compass.execution-binding/1',source_hash=self.source_hash,profile_hash=digest(profile),spec_hash=digest(spec),server_id=self.identity['server_id'],workspace_id=self.identity['workspace_id']),
                'EXECUTION_BINDING_CHANGED','Изменились код или профиль исходного задания; продолжение запрещено. Точка сохранена.')
        return binding

    def job(self,id_):
        identifier(id_)
        with self.db() as c:row=c.execute('SELECT * FROM jobs WHERE id=?',(id_,)).fetchone()
        require(row is not None,'JOB_NOT_FOUND','Задание не найдено.');value=dict(row)
        for key in ('spec','result','error'):value[key]=json.loads(value[key]) if value[key] else None
        folder=self.root/'jobs'/id_
        if (folder/'learning-budget.json').exists():value['learning_budget']=read_json(folder/'learning-budget.json')
        if (folder/'execution_binding.json').exists():value['execution_binding']=read_json(folder/'execution_binding.json')
        for name in ('progress','checkpoint'):
            p=folder/(name+'.json')
            value[name]=None
            if p.is_file() and not p.is_symlink() and p.stat().st_size<=256*1024:
                try:value[name]=read_json(p)
                except (OSError,ValueError):value[name+'_read_error']='INVALID_PROGRESS_METADATA'
            elif p.exists():value[name+'_read_error']='PROGRESS_METADATA_TOO_LARGE_OR_UNSAFE'
        if value['attempt']:
            attempt=folder/'attempts'/value['attempt'];request=attempt/'request.json'
            if request.exists():
                r=read_json(request);value['execution']=dict(attempt_id=value['attempt'],fence=value['fence'],deadline=r['deadline'],admission=r.get('admission'))
                if (attempt/'heartbeat.json').exists():value['execution']['heartbeat']=read_json(attempt/'heartbeat.json')
        return value

    def list_jobs(self,project,*,include_unit_jobs=True):
        self.project(project)
        with self.db() as c:ids=[r['id'] for r in c.execute('SELECT id,spec FROM jobs WHERE project=? ORDER BY created DESC',(project,)) if include_unit_jobs or json.loads(r['spec'])['operation']!='EXECUTE_UNITS']
        return [self.job(i) for i in ids]

    def intent(self,id_,value):
        fields(value,('command_id','intent'));require(value['intent'] in ('PAUSE','CANCEL','RESUME'))
        with self.db() as c:
            def action():
                row=c.execute('SELECT * FROM jobs WHERE id=?',(id_,)).fetchone();require(row is not None,'JOB_NOT_FOUND','Задание не найдено.')
                from .batches import writable
                writable(self,row['project'])
                state=row['state'];intent=value['intent']
                if intent=='RESUME':
                    require(state in ('PAUSED','INTERRUPTED'),'RESUME_NOT_SAFE','Исходный процесс ещё не завершён или его исход неизвестен.')
                    spec=json.loads(row['spec']);profile=next((p for p in self.profiles() if p['id']==spec['profile_id']),None)
                    require(profile is not None,'PROFILE_NOT_CONFIGURED','Удалён профиль исходного задания.');self.verify_binding(id_,spec,profile)
                    new_state='QUEUED';intent='RUN'
                elif state in ('QUEUED','WAIT_RESOURCE') or intent=='CANCEL' and state in ('PAUSED','INTERRUPTED'):new_state='PAUSED' if intent=='PAUSE' else 'CANCELLED'
                else:
                    require(state in ('LAUNCHING','RUNNING','PAUSING','CANCELLING'),'JOB_TERMINAL','Это задание уже завершено.')
                    new_state='PAUSING' if intent=='PAUSE' else 'CANCELLING'
                c.execute('UPDATE jobs SET intent=?,state=? WHERE id=?',(intent,new_state,id_))
                folder=self.root/'jobs'/id_;folder.mkdir(exist_ok=True)
                atomic_json(folder/'intent.json',dict(intent=intent,fence=row['fence']))
                self.event(c,row['project'],'JOB_INTENT',dict(id=id_,state=new_state))
                return dict(id=id_,state=new_state)
            return self.command(c,value['command_id'],dict(job_id=id_,**value),action)

    def learning_budget(self,id_,value):
        """Explicit extension of a saved new-contract job; original spec/ID stay."""
        import math
        fields(value,('command_id','deadline','expected_deadline'))
        require(type(value['deadline']) in (int,float) and math.isfinite(value['deadline'])
                and time.time()<value['deadline']<=time.time()+604800,'LEARNING_BUDGET','Неверный срок продления.')
        with self.db() as c:
            def action():
                row=c.execute('SELECT * FROM jobs WHERE id=?',(id_,)).fetchone();require(row is not None,'JOB_NOT_FOUND','Задание не найдено.')
                spec=json.loads(row['spec'])
                require(spec['operation'] in ('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY')
                        and row['state'] in ('PAUSED','INTERRUPTED'),'LEARNING_BUDGET_SCOPE','Продление допускается только для сохранённого задания нового маршрута.')
                from .batches import writable
                writable(self,row['project'])
                profile=next(p for p in self.profiles() if p['id']==spec['profile_id']);self.verify_binding(id_,spec,profile)
                request=input_bundle(read_json(self.artifact(row['project'],spec['payload_artifact'])['path']))['request']
                path=self.root/'jobs'/id_/'learning-budget.json';old=read_json(path) if path.exists() else dict(deadline=request['deadline'],extensions=[])
                prior=next((e for e in old['extensions'] if e['command_id']==value['command_id']),None)
                if prior:
                    require(prior['deadline']==value['deadline'] and prior['previous_deadline']==value['expected_deadline'],'COMMAND_ID_CONFLICT','Команда продления уже связана с другим сроком.')
                    return dict(id=id_,deadline=prior['deadline'])
                require(old['deadline']==value['expected_deadline'] and value['deadline']>old['deadline'],'LEARNING_BUDGET_STALE','Изменился срок исходного задания.')
                old['extensions'].append(dict(previous_deadline=old['deadline'],deadline=value['deadline'],command_id=value['command_id'],at=time.time()))
                old.update(deadline=value['deadline'],run_id=request['run_id'],plan_sha256=request['plan_sha256']);atomic_json(path,old)
                self.event(c,row['project'],'LEARNING_BUDGET_EXTENDED',dict(id=id_,deadline=old['deadline']))
                return dict(id=id_,deadline=old['deadline'])
            return self.command(c,value['command_id'],dict(job_id=id_,**value),action)

    def events(self,project,after=0):
        self.project(project)
        with self.db() as c:rows=c.execute('SELECT * FROM events WHERE project=? AND seq>? ORDER BY seq LIMIT 200',(project,after)).fetchall()
        return [dict(seq=r['seq'],kind=r['kind'],at=r['at'],value=json.loads(r['value'])) for r in rows]
