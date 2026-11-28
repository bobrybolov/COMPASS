"""Bounded HTTP client; a lost mutation response keeps the original command ID."""
from __future__ import annotations
import copy,hashlib,http.client,json,os,time,threading,urllib.error,urllib.parse,urllib.request
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import SCHEMA,PART_BYTES,RemoteError,canonical,digest,input_bundle,make_manifest,new_id,read_json,require

class Client:
    observer=False
    def __init__(self,url,token,cache,*,expected_server=None,expected_workspace=None,expected_source=None,timeout=15):
        parsed=urllib.parse.urlparse(url)
        require(parsed.scheme=='http' and parsed.hostname in ('127.0.0.1','::1') and parsed.port and not parsed.username and not parsed.password,'LOOPBACK_REQUIRED','Клиент подключается только к локальному SSH-туннелю.')
        self.url=url.rstrip('/');self.token=token;self.cache=Path(cache);self.cache.mkdir(parents=True,exist_ok=True)
        self.expected_server=expected_server;self.expected_workspace=expected_workspace;self.timeout=timeout;self.snapshot=None;self.online=False
        from .server.qualification import code_identity
        self.expected_source=expected_source or code_identity()
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.traffic=dict(requests=0,sent_bytes=0,received_bytes=0,unknown_responses=0);self._traffic_lock=threading.Lock()
    def readonly_copy(self):
        """Each transfer thread owns its HTTP opener and cannot issue mutations."""
        self.bound()
        client=Client(self.url,self.token,self.cache,expected_server=self.expected_server,expected_workspace=self.expected_workspace,expected_source=self.expected_source,timeout=self.timeout)
        client.snapshot=copy.deepcopy(self.snapshot);client.online=True;client.readonly=True
        client.traffic=self.traffic;client._traffic_lock=self._traffic_lock
        return client
    def request(self,method,path,value=None,*,raw=None,stream_progress=None,cancel=None,expected_artifact=None):
        require(not getattr(self,'readonly',False) or method=='GET','READ_ONLY_CONNECTION','Поток получения результатов не отправляет команды серверу.')
        data=raw if raw is not None else canonical(value) if value is not None else None
        with self._traffic_lock:self.traffic['requests']+=1;self.traffic['sent_bytes']+=len(data or b'')
        headers={'Authorization':'Bearer '+self.token}
        if path!='/v1/identity' and self.snapshot:
            headers.update({'X-Compass-Server-ID':self.snapshot['server_id'],'X-Compass-Workspace-ID':self.snapshot['workspace_id'],
                            'X-Compass-Source-Hash':self.source_header()})
            if method in ('POST','PUT'):headers['X-Compass-Service-Instance']=self.snapshot['service_instance_id']
        if data is not None:headers['Content-Type']='application/octet-stream' if raw is not None else 'application/json'
        request=urllib.request.Request(self.url+path,data=data,headers=headers,method=method)
        # Only the authenticated, exact legacy project GET gets the larger
        # compatibility bound. Lists, query variants and other JSON keep PART_BYTES.
        import re
        limit=64*1024**2 if method=='GET' and self.snapshot and re.fullmatch(r'/v1/projects/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}',path) else PART_BYTES
        try:
            with self.opener.open(request,timeout=self.timeout) as response:
                if expected_artifact is not None:
                    require(response.headers.get('X-Artifact-SHA256')==expected_artifact['sha256'] and response.headers.get('X-Artifact-Size')==str(expected_artifact['size_bytes']),'DOWNLOAD_IDENTITY','Ответ относится к другому объекту.')
                if stream_progress is not None or cancel is not None:
                    chunks=[];size=0
                    while True:
                        if cancel is not None and cancel.is_set():raise RemoteError('RECEIVE_PAUSED','Передача приостановлена; подтверждённые части сохранены.')
                        part=response.read1(min(64*1024,PART_BYTES+1-size))
                        if not part:break
                        chunks.append(part);size+=len(part);require(size<=PART_BYTES,'RESPONSE_TOO_LARGE','Ответ превышает допустимый размер.')
                        if stream_progress:stream_progress(len(part))
                    body=b''.join(chunks)
                else:body=response.read(limit+1)
                require(len(body)<=limit,'RESPONSE_TOO_LARGE','Ответ превышает допустимый размер.')
                with self._traffic_lock:self.traffic['received_bytes']+=len(body)
                value=json.loads(body) if response.headers.get('content-type','').startswith('application/json') else body
                if method=='GET' and isinstance(value,(dict,list)) and path.startswith('/v1/projects') and '/artifacts/' not in path:self.cache_view(path,value)
                return value
        except urllib.error.HTTPError as error:
            if error.code>=500 or error.code==408:
                self.online=False
                raise RemoteError('REMOTE_OUTCOME_UNKNOWN','Ответ сервера не подтверждает исход команды; требуется сверка.',status=error.code)
            try:payload=json.loads(error.read(PART_BYTES))['error']
            except Exception:raise RemoteError('REMOTE_HTTP_ERROR','Сервер отверг запрос.',status=error.code)
            code=payload.get('code','REMOTE_HTTP_ERROR')
            if code in ('SERVER_INSTANCE_CHANGED','SERVER_IDENTITY_CHANGED','WORKSPACE_CHANGED','SOURCE_BUILD_MISMATCH'):self.online=False
            raise RemoteError(code,payload.get('message','Ошибка сервера.'),**payload.get('details',{}))
        except (OSError,TimeoutError,ValueError,http.client.HTTPException) as error:
            with self._traffic_lock:self.traffic['unknown_responses']+=1
            self.online=False
            raise RemoteError('REMOTE_OUTCOME_UNKNOWN','Связь потеряна; исходная команда требует сверки.',method=method,path=path,reason=type(error).__name__)
    def connect(self):
        snap=self.request('GET','/v1/identity');require(snap['schema']==SCHEMA,'API_INCOMPATIBLE','Версия API не поддерживается.')
        require(snap.get('source_hash')==self.expected_source,'SOURCE_BUILD_MISMATCH','Исходники клиента и сервера различаются; запись заблокирована.')
        if self.expected_server:require(snap['server_id']==self.expected_server,'SERVER_IDENTITY_CHANGED','Ответил другой сервер; запись заблокирована.')
        if self.expected_workspace:require(snap['workspace_id']==self.expected_workspace,'WORKSPACE_CHANGED','Ответил другой workspace.')
        self.snapshot=snap;self.online=True;atomic_json(self.cache/'last_snapshot.json',snap);return snap
    def bound(self):
        require(self.online and self.snapshot is not None and self.expected_server==self.snapshot['server_id'] and self.expected_workspace==self.snapshot['workspace_id'],
                'SERVER_BIND_REQUIRED','Сначала явно привяжите проверенную идентичность сервера.')
    def source_header(self):return self.expected_source
    def project_revision(self,project):
        from .remote_inputs import input_snapshot_hash
        if 'PROJECT_METADATA_V1' not in self.snapshot.get('capabilities',[]):
            current=self.request('GET','/v1/projects/'+project['id'])
            require(input_snapshot_hash(current['snapshot'])==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Изменились исходные данные проекта.')
            return current['revision']
        value=self.request('GET','/v2/projects/'+project['id']+'/metadata')
        require(value.get('schema')=='compass.project-metadata/1' and value['id']==value['project_id']==project['id']
                and value['server_id']==self.expected_server and value['workspace_id']==self.expected_workspace and value['source_hash']==self.expected_source,
                'PROJECT_METADATA_BINDING','Неподдержанный или чужой metadata reply.')
        require(value['input_sha256']==input_snapshot_hash(project['snapshot']),'INPUT_SNAPSHOT_CHANGED','Нужна новая полная привязка изменённого input snapshot.')
        require(type(value['output_revision']) is int and value['output_revision']==value['revision'],'PROJECT_METADATA_BINDING','Неверная output revision.')
        return value['output_revision']
    def operation_progress(self,job,*,after=-1,limit=32):
        from .operation_progress import legacy_snapshot
        if 'OPERATION_PROGRESS_V1' not in self.snapshot.get('capabilities',[]):return legacy_snapshot(job)
        path=f"/v2/batches/{job['id']}/progress?after={after}&limit={limit}" if job.get('kind')=='BATCH' else f"/v1/jobs/{job['id']}/progress"
        return self.request('GET',path)
    def cache_view(self,path,value):
        if not self.expected_server or not self.expected_workspace:return
        root=self.cache/'views'/(self.expected_server+'-'+self.expected_workspace)
        atomic_json(root/(digest(path)+'.json'),dict(path=path,at=time.time(),value=value))
        files=sorted(root.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True);size=0
        for i,p in enumerate(files):
            size+=p.stat().st_size
            if i>=64 or size>32*1024**2:p.unlink()
    def cached_view(self,path):
        if not self.expected_server or not self.expected_workspace:return None
        p=self.cache/'views'/(self.expected_server+'-'+self.expected_workspace)/(digest(path)+'.json')
        return read_json(p) if p.exists() else None
    def command_path(self,command_id):
        from .remote_contracts import identifier
        identifier(command_id)
        require(self.expected_server and self.expected_workspace,'SERVER_BIND_REQUIRED','Не привязан сервер.')
        return self.cache/'commands'/(self.expected_server+'-'+self.expected_workspace)/(command_id+'.json')
    def pending_commands(self,project_id=None):
        if not self.expected_server or not self.expected_workspace:return []
        root=self.command_path('pending').parent
        return [read_json(p) for p in sorted(root.glob('*.json')) if read_json(p).get('state') in ('PENDING','OUTCOME_UNKNOWN','ABSENT') and (project_id is None or command_project(read_json(p))==project_id)]
    def command(self,path,payload,*,project_scope=None):
        self.bound();require('command_id' in payload)
        p=self.command_path(payload['command_id'])
        scope=project_scope or command_project(dict(path=path,payload=payload))
        if scope is None:
            parts=path.split('/')
            if len(parts)>3:
                for old in self.command_path('scope').parent.glob('*.json'):
                    saved=read_json(old)
                    if saved.get('state')=='CONFIRMED' and isinstance(saved.get('result'),dict) and saved['result'].get('id')==parts[3]:
                        scope=command_project(saved)
                        if scope:break
        for other in self.pending_commands():
            if command_project(other) is not None and scope is not None and command_project(other)!=scope:continue
            require(other['payload']['command_id']==payload['command_id'],'COMMAND_RECONCILE_REQUIRED','Сначала сверьте исходную неподтверждённую команду.')
        if p.exists():
            saved=read_json(p);require(saved['payload']==payload and saved['path']==path,'COMMAND_ID_CONFLICT','Содержимое исходной команды изменилось.')
            if saved['state']=='CONFIRMED':return saved['result']
            require(saved['state'] not in ('OUTCOME_UNKNOWN','PENDING'),'COMMAND_RECONCILE_REQUIRED','Сначала сверьте исходную команду с сервером.')
        if path in ('/v1/jobs','/v2/batches') and payload.get('operation')=='SUITABILITY_RANK3' and payload.get('environment_kind','REAL')=='REAL':
            from .scoring_requirements import require_server_capability
            require_server_capability(self.snapshot)
        atomic_json(p,dict(path=path,payload=payload,state='PENDING',project_scope=scope))
        try:
            result=self.request('POST',path,payload)
            atomic_json(p,dict(path=path,payload=payload,state='CONFIRMED',result=result,project_scope=scope));return result
        except RemoteError as error:
            atomic_json(p,dict(project_scope=scope,path=path,payload=payload,state='OUTCOME_UNKNOWN' if error.code=='REMOTE_OUTCOME_UNKNOWN' else 'REJECTED',error=error.as_dict()));raise
    def reconcile(self,command_id):
        self.bound();p=self.command_path(command_id);saved=read_json(p)
        result=self.request('GET','/v1/commands/'+command_id)
        if result.get('found'):
            atomic_json(p,dict(saved,state='CONFIRMED',result=result['response']));return result['response']
        atomic_json(p,dict(saved,state='ABSENT'))
        return dict(found=False,command_id=command_id,retry_same_command_only=True)
    def reconcile_pending(self,project_id=None):
        replies=[]
        for saved in self.pending_commands(project_id):
            result=self.reconcile(saved['payload']['command_id'])
            if result.get('found') is False:result=self.command(saved['path'],saved['payload'],project_scope=command_project(saved))
            replies.append(result)
        return replies
    def import_project(self,snapshot,command_id=None):return self.command('/v1/projects',dict(command_id=command_id or new_id(),snapshot=snapshot))
    def upload(self,project,path,progress=None):
        self.bound();path=Path(path)
        if path.stat().st_size==0 and self.snapshot and 'MISSING_OBJECTS_V1' in self.snapshot.get('capabilities',[]):
            h=file_hash(path);reply=self.request('POST','/v2/objects/missing',dict(project_id=project,objects=[dict(sha256=h,size_bytes=0)]))
            require(h in reply['present']);return dict(artifact_id=h,sha256=h,size_bytes=0)
        manifest=make_manifest(path);entry=manifest['files'][0]
        key=digest(dict(server=self.expected_server,workspace=self.expected_workspace,project=project,manifest=manifest))
        journal=self.cache/'uploads'/(key+'.json')
        if journal.exists():saved=read_json(journal)
        else:
            saved=dict(create_command=new_id(),finalize_command=new_id(),transfer_id=None);atomic_json(journal,saved)
        if not saved['transfer_id']:
            cmd=dict(command_id=saved['create_command'],project_id=project,manifest=manifest,expires_in=604800)
            p=self.command_path(saved['create_command'])
            if p.exists() and read_json(p)['state'] in ('OUTCOME_UNKNOWN','PENDING'):
                result=self.reconcile(saved['create_command'])
                if result.get('found') is False:result=self.command('/v1/transfers',cmd)
            else:result=self.command('/v1/transfers',cmd)
            saved['transfer_id']=result['id'];atomic_json(journal,saved)
        t=self.request('GET','/v1/transfers/'+saved['transfer_id'])
        if t['state']=='COMPLETED':return dict(artifact_id=entry['sha256'],sha256=entry['sha256'],size_bytes=entry['size_bytes'])
        with path.open('rb') as stream:
            completed=0
            for part in entry['parts']:
                data=stream.read(part['size_bytes']);require(hashlib.sha256(data).hexdigest()==part['sha256'],'LOCAL_INPUT_CHANGED','Локальный файл изменился во время передачи.')
                if part['part_index'] not in t['verified_parts']:
                    self.request('PUT',f"/v1/transfers/{t['id']}/parts/{part['part_index']}",raw=data)
                completed+=len(data)
                if progress:progress(completed,entry['size_bytes'],path.name)
        cmd=dict(command_id=saved['finalize_command'])
        p=self.command_path(saved['finalize_command'])
        if p.exists() and read_json(p)['state'] in ('OUTCOME_UNKNOWN','PENDING'):
            reply=self.reconcile(saved['finalize_command'])
            if reply.get('found') is not False:return reply
        return self.command('/v1/transfers/'+t['id']+'/finalize',cmd,project_scope=project)
    def upload_inputs(self,project,files,request,progress=None,*,operation=None,project_binding=None):
        from .remote_operation_context import capable
        capable(self)
        from .scoring_requirements import is_scoring_request,require_server_capability
        if operation=='SUITABILITY_RANK3' or is_scoring_request(request):
            self.bound();require_server_capability(self.snapshot)
        mapping={}
        if self.snapshot and 'MISSING_OBJECTS_V1' in self.snapshot.get('capabilities',[]):
            prepared={name:dict(sha256=file_hash(path),size_bytes=Path(path).stat().st_size) for name,path in files.items()}
            unique={v['sha256']:v for v in prepared.values()}
            known=self.request('POST','/v2/objects/missing',dict(project_id=project,objects=list(unique.values())))
            for name,path in files.items():
                value=prepared[name]
                if value['sha256'] in known['present']:mapping[name]=value['sha256']
                else:
                    uploaded=self.upload(project,path,progress);require(uploaded['artifact_id']==value['sha256'],'LOCAL_INPUT_CHANGED','Вход изменился после подготовки передачи.');mapping[name]=uploaded['artifact_id']
        else:
            for name,path in files.items():mapping[name]=self.upload(project,path,progress)['artifact_id']
        if operation=='ASSEMBLE_XY_3D' and project_binding is not None and 'ARTIFACT_REFS_V1' in self.snapshot.get('capabilities',[]):
            from .remote_inputs import input_snapshot_hash
            refs={name:dict(sha256=h,size_bytes=Path(files[name]).stat().st_size,role='NEUTRAL_INPUT' if name.startswith('neutral/') else 'ASSEMBLY_PROFILE') for name,h in mapping.items()}
            value=dict(operation=operation,input_sha256=input_snapshot_hash(project_binding['snapshot']),expected_revision=self.project_revision(project_binding),files=refs,request=request)
            key=digest(dict(server=self.expected_server,workspace=self.expected_workspace,project=project,**value))
            marker=self.cache/'ref-manifests'/(key+'.json')
            if marker.exists():command_id=read_json(marker)['command_id']
            else:command_id=new_id();atomic_json(marker,dict(command_id=command_id))
            old=self.command_path(command_id)
            if old.exists() and read_json(old)['state'] in ('OUTCOME_UNKNOWN','PENDING'):
                reply=self.reconcile(command_id)
                if reply.get('found') is not False:return reply['artifact_id']
            artifact=self.command('/v2/projects/'+project+'/input-bundles',dict(command_id=command_id,**value))['artifact_id']
            self._save_operation_input(artifact,project,request);return artifact
        bundle=input_bundle(dict(schema='compass.remote-inputs/1',files=mapping,request=request))
        p=self.cache/'input_manifests'/(digest(bundle)+'.json');atomic_json(p,bundle)
        artifact=self.upload(project,p,progress)['artifact_id'];self._save_operation_input(artifact,project,request);return artifact
    def _save_operation_input(self,artifact,project,request):
        atomic_json(self.cache/'operation-inputs'/(artifact+'.json'),dict(project_id=project,target=request.get('target'),generation=request.get('generation') or request.get('generation_id')))
    def create_job(self,project,operation,profile,payload,*,revision=0,wall_seconds=86400,environment_kind='REAL',command_id=None,expected_input_sha256=None):
        from .remote_operation_context import attach
        spec=dict(command_id=command_id or new_id(),project_id=project,operation=operation,profile_id=profile,
            payload_artifact=payload,wall_seconds=wall_seconds,environment_kind=environment_kind,expected_revision=revision)
        if expected_input_sha256 is not None:
            require(self.snapshot and 'FROZEN_OPERATION_INPUT_V1' in self.snapshot.get('capabilities',[]),'API_INCOMPATIBLE','Сервер не поддерживает адресованный frozen input.')
            spec['expected_input_sha256']=expected_input_sha256
        return self.command('/v1/jobs',attach(self,spec))
    def control(self,job,intent):return self.command('/v1/jobs/'+job+'/intent',dict(command_id=new_id(),intent=intent))
    def create_batch(self,project,operation,profiles,payload,*,revision=0,wall_seconds=86400,environment_kind='REAL',command_id=None,unit_batch_size=4,owner_deadline_utc=None,expected_input_sha256=None):
        require(self.snapshot and 'BATCH_UNITS_V1' in self.snapshot.get('capabilities',[]),'API_INCOMPATIBLE','Сервер не поддерживает партии новой версии.')
        value=dict(schema='compass.batch/1',command_id=command_id or new_id(),project_id=project,operation=operation,profile_ids=profiles,
            payload_artifact=payload,wall_seconds=wall_seconds,environment_kind=environment_kind,expected_revision=revision,unit_batch_size=unit_batch_size)
        if expected_input_sha256 is not None:
            require(('XY_VOLUME_PIPELINE_V1' if operation=='ASSEMBLE_XY_3D' else 'FROZEN_OPERATION_INPUT_V1') in self.snapshot.get('capabilities',[]),'API_INCOMPATIBLE','Сервер не поддерживает frozen input binding этой операции.')
            value['expected_input_sha256']=expected_input_sha256
        if owner_deadline_utc is not None:
            require('XY_VOLUME_PIPELINE_V1' in self.snapshot.get('capabilities',[]),'API_INCOMPATIBLE','Сервер не поддерживает абсолютный pipeline deadline.')
            value['owner_deadline_utc']=owner_deadline_utc
        from .remote_operation_context import attach
        return self.command('/v2/batches',attach(self,value))
    def batch_control(self,id_,intent,*,wall_seconds=None):
        value=dict(command_id=new_id(),intent=intent)
        if wall_seconds is not None:value['wall_seconds']=wall_seconds
        return self.command('/v2/batches/'+id_+'/intent',value)
    def download_many(self,project,artifacts,destination,*,workers=4,progress=None,cancel=None):
        from .remote_receive import receive_files
        return receive_files(self,project,artifacts,destination,workers=workers,progress=progress,cancel=cancel)
    def receive_batch(self,id_,destination,*,workers=4,profile='RESULTS',watch=True,progress=None,cancel=None,slice_seconds=None):
        from .remote_receive import receive_batch
        return receive_batch(self,id_,destination,workers=workers,profile=profile,watch=watch,progress=progress,cancel=cancel,slice_seconds=slice_seconds)
    def receive_training_job(self,id_,destination,*,workers=4,watch=True,progress=None,cancel=None,slice_seconds=None):
        from .model_return import receive_job
        return receive_job(self,id_,destination,workers=workers,watch=watch,progress=progress,cancel=cancel,slice_seconds=slice_seconds)
    def export_handoff(self,project,target_identity,destination,progress=None):
        self.bound();destination=Path(destination);destination.mkdir(parents=True,exist_ok=True)
        marker=destination/'handoff-command.json'
        if marker.exists():value=read_json(marker)
        else:
            value=dict(command_id=new_id(),project_id=project,target_identity=target_identity);atomic_json(marker,value)
        require(value['project_id']==project and value['target_identity']==target_identity,'HANDOFF_TARGET_MISMATCH','В папке находится другой перенос.')
        reply=self.command('/v2/handoffs/export',value)
        self.download(project,reply['manifest'],destination/'manifest.json',progress)
        manifest=read_json(destination/'manifest.json')
        from .server.handoff import validate_manifest
        validate_manifest(manifest)
        result=self.download_many(project,[dict(item,export_path='objects/'+item['sha256']) for item in manifest['artifacts']],destination,progress=(lambda value:progress(value['received_bytes'],value['known_bytes'],'Пакет переноса')) if progress else None)
        require(result['state']=='RECEIVED','HANDOFF_DOWNLOAD_INCOMPLETE','Пакет ещё не получен полностью.')
        atomic_json(destination/'download-complete.json',dict(manifest_sha256=file_hash(destination/'manifest.json'),source_closed=True,target_identity=target_identity,objects=len(manifest['artifacts'])))
        return dict(state='SAVED_SOURCE_CLOSED',directory=str(destination),target_identity=target_identity)
    def import_handoff(self,directory,profile_ids,progress=None):
        self.bound();directory=Path(directory);manifest=read_json(directory/'manifest.json')
        from .server.handoff import validate_manifest,manifest_envelope
        validate_manifest(manifest)
        require(manifest['target_identity']==dict(server_id=self.expected_server,workspace_id=self.expected_workspace),'HANDOFF_TARGET_MISMATCH','Подключён другой получатель.')
        marker=directory/('import-'+self.expected_workspace+'.json')
        if marker.exists():commands=read_json(marker)
        else:commands=dict(prepare=new_id(),finalize=new_id());atomic_json(marker,commands)
        self.command('/v2/handoffs/prepare',dict(command_id=commands['prepare'],manifest_envelope=manifest_envelope(manifest)))
        present=set()
        for start in range(0,len(manifest['artifacts']),1000):
            items=manifest['artifacts'][start:start+1000]
            known=self.request('POST','/v2/objects/missing',dict(project_id=manifest['project']['id'],objects=[dict(sha256=i['sha256'],size_bytes=i['size_bytes']) for i in items]))
            present.update(known['present'])
        for item in manifest['artifacts']:
            path=directory/'objects'/item['sha256'];require(path.is_file() and file_hash(path)==item['sha256'],'HANDOFF_INCOMPLETE','Нет целого локального объекта переноса.')
            if item['sha256'] not in present:self.upload(manifest['project']['id'],path,progress)
        return self.command('/v2/handoffs/finalize',dict(command_id=commands['finalize'],project_id=manifest['project']['id'],profile_ids=profile_ids))
    def download(self,project,artifact,destination,progress=None):
        self.bound();destination=Path(destination);h=artifact.get('sha256',artifact.get('artifact_id'));size=artifact['size_bytes']
        if destination.exists():
            require(file_hash(destination)==h,'EXPORT_EXISTS_DIFFERENT','В выбранном месте другой файл.');return destination
        destination.parent.mkdir(parents=True,exist_ok=True);temporary=destination.with_name('.'+destination.name+'.download')
        offset=temporary.stat().st_size if temporary.exists() else 0;require(offset<=size)
        with temporary.open('ab') as stream:
            while offset<size:
                count=min(PART_BYTES,size-offset);data=self.request('GET',f'/v1/projects/{project}/artifacts/{h}?offset={offset}&length={count}')
                require(isinstance(data,bytes) and len(data)==count,'DOWNLOAD_INCOMPLETE','Получена неполная часть.')
                stream.write(data);offset+=len(data)
                if progress:progress(offset,size,destination.name)
            stream.flush();os.fsync(stream.fileno())
        require(file_hash(temporary)==h,'EXPORT_INTEGRITY','Полный SHA экспорта не совпал.')
        temporary.replace(destination)
        fd=os.open(destination.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        return destination


def command_project(saved):
    if saved.get('project_scope'):return saved['project_scope']
    payload=saved['payload']
    if payload.get('project_id'):return payload['project_id']
    if saved['path']=='/v1/projects':return payload.get('snapshot',{}).get('project_id')
    # A control can only release the same job/run; independent unknown controls
    # remain conservative when the original project binding was not captured.
    return None
