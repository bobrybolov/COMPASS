"""Bounded read-only receiving, durable parts and exact bytes, separate from GPU jobs."""
from __future__ import annotations
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import errno,fcntl,hashlib,json,os,shutil,threading,time
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import RemoteError,digest,read_json,relative,require,sha256

SCHEMA='compass.receive/1'
PART_BYTES=4*1024**2
DEFERRED={'fields.npz','model_input.ome.tif'}
TRANSIENT={'REMOTE_OUTCOME_UNKNOWN','DOWNLOAD_INCOMPLETE'}

class SliceYield(Exception):pass

def paused(cancel):
    if cancel.is_set():raise RemoteError('RECEIVE_PAUSED','Передача приостановлена; части и готовые файлы сохранены.')

def file_identity(path):
    s=path.stat();return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)

def safe_path(root,name):
    name=relative(name);path=root/name
    require(not name.startswith('.compass-receive/'),'EXPORT_PATH','Зарезервированное имя каталога.')
    require(path.resolve().is_relative_to(root.resolve()) and not path.is_symlink(),'EXPORT_PATH','Недопустимый путь результата.')
    parent=path.parent
    while parent!=root:
        require(not parent.is_symlink(),'EXPORT_PATH','Symlink в пути результата.');parent=parent.parent
    return path

class _ReceiverCancel:
    """Cleanup of a transfer pass must not cancel its caller's workflow."""
    def __init__(self,external):self.external=external;self.internal=threading.Event()
    def is_set(self):return self.internal.is_set() or self.external is not None and self.external.is_set()
    def set(self):self.internal.set()
    def wait(self,timeout):
        end=time.monotonic()+timeout
        while not self.is_set():
            remaining=end-time.monotonic()
            if remaining<=0:return self.is_set()
            self.internal.wait(min(.05,remaining))
        return True

class Receiver:
    def __init__(self,client,project,destination,*,workers=4,cancel=None,part_bytes=PART_BYTES,slice_seconds=None):
        require(type(workers) is int and 1<=workers<=8 and type(part_bytes) is int and 0<part_bytes<=16*1024**2)
        client.bound();self.client=client.readonly_copy();self.project=project;self.root=Path(destination).absolute();self.root.mkdir(parents=True,exist_ok=True)
        require(not self.root.is_symlink(),'EXPORT_PATH','Каталог результата не должен быть symlink.')
        self.private=self.root/'.compass-receive';require(not self.private.is_symlink(),'EXPORT_PATH','Недопустимый каталог передачи.')
        self.private.mkdir(exist_ok=True);os.chmod(self.private,0o700)
        self.lease=(self.private/'writer.lock').open('a+b')
        try:fcntl.flock(self.lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:self.lease.close();raise RemoteError('RECEIVE_ALREADY_OWNED','Эта папка уже принимает результаты.')
        self.binding=dict(schema=SCHEMA,server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,project_id=project)
        binding=self.private/'binding.json'
        try:
            if binding.exists():require(read_json(binding)==self.binding,'RECEIVE_BINDING_CHANGED','Папка относится к другому серверу/workspace/проекту/сборке.')
            else:atomic_json(binding,self.binding)
            self.objects=self.private/'objects';require(not self.objects.is_symlink(),'EXPORT_PATH','Symlink в хранилище полученных файлов.');self.objects.mkdir(exist_ok=True)
        except BaseException:self.lease.close();raise
        self.cancel=_ReceiverCancel(cancel);self.workers=workers;self.part_bytes=part_bytes
        self.pool=ThreadPoolExecutor(max_workers=workers,thread_name_prefix='compass-receive');self.local=threading.local()
        self.pending=deque();self.future={};self.items={};self.names={};self.published={};self.done=set();self.errors={};self.partial={}
        self.slice_seconds=slice_seconds;self.slice_deadline=None;self.yielded=set()
        self.lock=threading.Lock();self.wire=deque();self.wire_total=0;self.network_requests=0
        cache=self.private/'verified-objects.json';require(not cache.is_symlink(),'EXPORT_PATH','Symlink в журнале приёма.')
        self.verified=read_json(cache) if cache.exists() else {}
    def __enter__(self):return self
    def __exit__(self,*args):
        self.cancel.set();self.pool.shutdown(wait=True,cancel_futures=True);self.lease.close()
    def add(self,artifact):
        h=sha256(artifact.get('sha256',artifact.get('artifact_id')));size=artifact['size_bytes'];name=artifact.get('export_path',artifact.get('name'))
        require(type(size) is int and size>=0 and isinstance(name,str),'EXPORT_ARTIFACT','Некорректный объект результата.')
        path=safe_path(self.root,name);require(name not in self.names or self.names[name]==h,'EXPORT_PATH_CONFLICT','Один путь относится к разным объектам.')
        self.names[name]=h
        if h in self.items:require(self.items[h]['size_bytes']==size,'EXPORT_ARTIFACT','Разный размер одинакового SHA.')
        else:self.items[h]=dict(sha256=h,size_bytes=size,paths=set());self.pending.append(h)
        self.items[h]['paths'].add(name)
        if path.exists() and self.published.get(name)!=file_identity(path):
            cached=self.objects/h
            exact=cached.exists() and self._verified(h) and path.stat().st_dev==cached.stat().st_dev and path.stat().st_ino==cached.stat().st_ino
            require(path.is_file() and path.stat().st_size==size and (exact or file_hash(path)==h),'EXPORT_EXISTS_DIFFERENT','В папке уже существует другой файл: '+name)
            self.published[name]=file_identity(path)
        if h not in self.done and self._verified(h):
            self._publish(h);self.done.add(h)
            with self.lock:self.partial[h]=size
        if h in self.done and (not path.exists() or name not in self.published):self._publish(h)
    def _reader(self):
        if not hasattr(self.local,'client'):self.local.client=self.client.readonly_copy()
        return self.local.client
    def _wire(self,size):
        paused(self.cancel)
        with self.lock:self.wire.append((time.monotonic(),size));self.wire_total+=size
    def _restore(self,part,ledger,item):
        binding=dict(self.binding,sha256=item['sha256'],size_bytes=item['size_bytes']);segments=[];offset=0
        if ledger.exists():
            saved=read_json(ledger);require(saved['binding']==binding,'RECEIVE_PART_IDENTITY','Части относятся к другому объекту.')
            if part.exists():
                with part.open('rb') as stream:
                    for segment in saved['segments']:
                        require(segment['offset']==offset and type(segment['size']) is int and 0<segment['size']<=16*1024**2 and offset+segment['size']<=item['size_bytes'],'RECEIVE_PART_IDENTITY','Неверная карта частей.')
                        data=stream.read(segment['size'])
                        if len(data)!=segment['size'] or hashlib.sha256(data).hexdigest()!=segment['sha256']:break
                        segments.append(segment);offset+=len(data)
        # An interrupted write beyond the last journal commit is never trusted.
        with part.open('a+b') as stream:stream.truncate(offset);stream.flush();os.fsync(stream.fileno())
        atomic_json(ledger,dict(binding=binding,segments=segments))
        with self.lock:self.partial[item['sha256']]=offset
        return binding,segments,offset
    def _fetch(self,h):
        item=self.items[h];size=item['size_bytes'];obj=self.objects/h;paused(self.cancel)
        if obj.exists():
            require(obj.is_file() and not obj.is_symlink() and obj.stat().st_size==size and (self._verified(h) or file_hash(obj)==h),'EXPORT_INTEGRITY','Повреждён уже полученный объект.')
            with self.lock:self.partial[h]=size
            return
        # Existing, verified exports can seed the content store without network.
        for name in sorted(item['paths']):
            source=safe_path(self.root,name)
            if source.exists():
                require(source.stat().st_size==size and file_hash(source)==h,'EXPORT_INTEGRITY','Изменился существующий результат.')
                os.link(source,obj)
                with self.lock:self.partial[h]=size
                return
        part=self.objects/('.'+h+'.part');ledger=self.objects/(h+'.parts.json')
        require(not part.is_symlink() and not ledger.is_symlink(),'EXPORT_PATH','Недопустимые partial files.')
        binding,segments,offset=self._restore(part,ledger,item)
        with part.open('r+b') as stream:
            while offset<size:
                paused(self.cancel);count=min(self.part_bytes,size-offset)
                require(shutil.disk_usage(self.root).free>=count+16*1024**2,'EXPORT_DISK_FULL','Недостаточно места для следующей части; полученные данные сохранены.')
                for attempt in range(3):
                    try:
                        with self.lock:self.network_requests+=1
                        data=self._reader().request('GET',f'/v1/projects/{self.project}/artifacts/{h}?offset={offset}&length={count}',stream_progress=self._wire,cancel=self.cancel,expected_artifact=item)
                        require(isinstance(data,bytes) and len(data)==count,'DOWNLOAD_INCOMPLETE','Получена неполная часть результата.');break
                    except RemoteError as error:
                        if error.code not in TRANSIENT or attempt==2:raise
                        if self.cancel.wait(.5*2**attempt):paused(self.cancel)
                paused(self.cancel);stream.seek(offset);stream.write(data);stream.flush();os.fsync(stream.fileno())
                segments.append(dict(offset=offset,size=count,sha256=hashlib.sha256(data).hexdigest()));offset+=count
                atomic_json(ledger,dict(binding=binding,segments=segments))
                with self.lock:self.partial[h]=offset
                if offset<size and self.slice_expired():raise SliceYield()
        require(part.stat().st_size==size and file_hash(part)==h,'EXPORT_INTEGRITY','Полный SHA результата не совпал; файл не опубликован.')
        os.chmod(part,0o444);os.replace(part,obj)
        fd=os.open(self.objects,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        ledger.unlink(missing_ok=True)
    def _publish(self,h):
        source=self.objects/h
        for name in sorted(self.items[h]['paths']):
            target=safe_path(self.root,name);target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():
                if self.published.get(name)==file_identity(target):continue
                same_inode=target.stat().st_dev==source.stat().st_dev and target.stat().st_ino==source.stat().st_ino
                require(target.is_file() and (same_inode or file_hash(target)==h),'EXPORT_EXISTS_DIFFERENT','Файл результата изменился: '+name)
            else:
                os.link(source,target)
                fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(fd)
                finally:os.close(fd)
            self.published[name]=file_identity(target)
        with self.lock:
            self.verified[h]=list(file_identity(source));atomic_json(self.private/'verified-objects.json',self.verified)
    def _verified(self,h):
        path=self.objects/h
        return path.is_file() and not path.is_symlink() and self.verified.get(h)==list(file_identity(path))
    def pump(self):
        if self.slice_deadline is None and self.slice_seconds is not None and (self.pending or self.future):self.slice_deadline=time.monotonic()+self.slice_seconds
        for future,h in list(self.future.items()):
            if not future.done():continue
            del self.future[future]
            try:future.result();self._publish(h);self.done.add(h)
            except SliceYield:self.yielded.add(h)
            except Exception as error:
                if isinstance(error,OSError) and error.errno in (errno.ENOSPC,errno.EDQUOT):
                    error=RemoteError('EXPORT_DISK_FULL','Для записи результата не хватает места.')
                self.errors[h]=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error))
                self.cancel.set()
        if self.slice_expired():
            self.yielded.update(self.pending);self.pending.clear()
        while not self.cancel.is_set() and self.pending and len(self.future)<self.workers:
            h=self.pending.popleft()
            if h in self.done:continue
            self.future[self.pool.submit(self._fetch,h)]=h
    def status(self):
        now=time.monotonic()
        with self.lock:
            while self.wire and self.wire[0][0]<now-5:self.wire.popleft()
            rate=sum(s for _,s in self.wire)/max(.25,now-self.wire[0][0]) if self.wire else 0.
            received=sum(self.partial.values());wire=self.wire_total;requests=self.network_requests
        if self.cancel.is_set():rate=0.
        total=sum(v['size_bytes'] for v in self.items.values());remaining=max(0,total-received)
        return dict(known_bytes=total,received_bytes=received,verified_bytes=sum(self.items[h]['size_bytes'] for h in self.done),remaining_bytes=remaining,wire_bytes=wire,bytes_per_second=rate,ready_queue_eta_seconds=remaining/rate if rate else None,verified_objects=len(self.done),known_objects=len(self.items),active=len(self.future),pending=len(self.pending),workers=self.workers,HTTP_range_requests=requests,errors=dict(self.errors))
    def slice_expired(self):return self.slice_deadline is not None and time.monotonic()>=self.slice_deadline
    def idle(self):return not self.future and not self.pending
    def received(self,artifact):return artifact['sha256'] in self.done and self.names.get(artifact['export_path'])==artifact['sha256']
    def drain(self,progress=None):
        while self.future or self.pending and not self.cancel.is_set():
            self.pump()
            if progress:progress(self.status())
            if self.future:time.sleep(.05)
        self.pump()

def receive_files(client,project,artifacts,destination,*,workers=4,progress=None,cancel=None,slice_seconds=None):
    with Receiver(client,project,destination,workers=workers,cancel=cancel,slice_seconds=slice_seconds) as receiver:
        for artifact in artifacts:receiver.add(artifact)
        receiver.drain(progress);status=receiver.status()
        status.update(schema=SCHEMA,pass_yielded=bool(receiver.yielded),state='RECEIVED' if receiver.idle() and not receiver.errors and not receiver.cancel.is_set() and (len(receiver.done)==len(receiver.items) or bool(receiver.yielded)) else 'PAUSED',project_id=project,server_files_deleted=False)
        atomic_json(receiver.private/'status.json',status);return status

def selected_outputs(unit,profile):
    selected=[];deferred=[]
    for artifact in unit['artifacts']:
        if profile=='RESULTS' and '/prediction/' in artifact['export_path'] and Path(artifact['export_path']).name in DEFERRED:deferred.append(artifact)
        else:selected.append(artifact)
    return selected,deferred

def receive_batch(client,id_,destination,*,workers=4,profile='RESULTS',watch=True,progress=None,cancel=None,poll_seconds=2,slice_seconds=None):
    client.bound()
    require(profile in ('RESULTS','FULL') and .05<=poll_seconds<=60)
    require('BATCH_OUTPUTS_V1' in client.snapshot.get('capabilities',[]),'API_INCOMPATIBLE','Нужна версия сервера с выдачей готовых единиц.')
    reader=client.readonly_copy();first=reader.request('GET','/v2/batches/'+id_+'/outputs');units={};last=first
    require(first['batch_id']==id_ and first['source_hash']==client.expected_source,'RECEIVE_BINDING_CHANGED','Ответ относится к другой партии или сборке.')
    with Receiver(client,first['project_id'],destination,workers=workers,cancel=cancel,slice_seconds=slice_seconds) as receiver:
        binding=dict(receiver.binding,batch_id=id_,batch_source_hash=first['source_hash'],input_snapshot_sha256=first['input_snapshot_sha256'])
        plan=receiver.private/'batch.json'
        if plan.exists():require(read_json(plan)==binding,'RECEIVE_BINDING_CHANGED','Каталог относится к другой партии.')
        else:atomic_json(plan,binding)
        model_return=None;model_status={}
        if first['operation'] in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE'):
            from .model_return import ModelReturn,training_context
            context=training_context(reader,id_,'BATCH',receiver.root)
            require(context['binding']['project_id']==first['project_id'] and context['input_snapshot_sha256']==first['input_snapshot_sha256']
                    and context['environment_kind']==first['environment_kind'],'MODEL_JOB_BINDING','Изменились входы исходного обучения.')
            require(first['progress']['total']==3,'MODEL_SET_INCOMPLETE','В партии дообучения ожидаются ровно три канала.')
            model_return=ModelReturn(reader,receiver.root,context)
        def model_units():
            return [dict(target=u['target'],server_done=u['state']=='DONE',requested=selected_outputs(u,profile)[0],
                    received=u['state']=='DONE' and bool(selected_outputs(u,profile)[0]) and all(receiver.received(a) for a in selected_outputs(u,profile)[0]))
                    for u in sorted(units.values(),key=lambda u:u['ordinal'])]
        after=-1;next_poll=0.;page=first;stop=False;last_save=0.;pass_start=None;aggregate_reports=[]
        while True:
            receiver.pump()
            if receiver.cancel.is_set():break
            now=time.monotonic()
            if now>=next_poll:
                if page is None:
                    try:page=reader.request('GET',f'/v2/batches/{id_}/outputs?after={after}')
                    except RemoteError as error:receiver.errors['catalog']=error.as_dict();receiver.cancel.set();break
                require(page['batch_id']==id_ and page['source_hash']==first['source_hash'] and page['project_id']==first['project_id']
                        and page['input_snapshot_sha256']==first['input_snapshot_sha256'] and page['operation']==first['operation']
                        and page['environment_kind']==first['environment_kind'],'RECEIVE_BINDING_CHANGED','Изменились источники выдачи.')
                if after==-1:pass_start=(page['state'],page['progress']);aggregate_reports=page['report']
                last=page
                for unit in page['units']:
                    units[unit['key']]=unit
                    selected,deferred=selected_outputs(unit,profile)
                    for artifact in selected:receiver.add(artifact)
                for artifact in page['report']:receiver.add(artifact)
                after=page['next_after'];page=None
                if after is None:
                    active=last['state'] in ('QUEUED','RUNNING','LAUNCHING','WAIT_RESOURCE','PAUSING','CANCELLING')
                    stable=pass_start==(last['state'],last['progress'])
                    stop=stable and (not watch or not active)
                    after=-1;next_poll=now+(poll_seconds if active else 0.)
                else:next_poll=now
            selected_ready=[u for u in units.values() if u['state']=='DONE']
            received_units=sum(bool(selected_outputs(u,profile)[0]) and all(receiver.received(a) for a in selected_outputs(u,profile)[0]) for u in selected_ready)
            if model_return:
                try:model_status=model_return.accept(model_units())
                except Exception as error:
                    model_status=model_return.reject(error);receiver.errors['model_acceptance']=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error));receiver.cancel.set()
            status=dict(receiver.status(),batch_id=id_,profile=profile,server_state=last['state'],server_ready_units=last['progress']['completed'],received_units=received_units,expected_units=last['progress']['total'],**model_status)
            if now-last_save>=.5:atomic_json(receiver.private/'status.json',status);last_save=now
            if progress:progress(status)
            if (stop or receiver.slice_expired()) and receiver.idle():break
            time.sleep(.1)
        receiver.drain(progress=None)
        if model_return and 'model_acceptance' not in receiver.errors:
            try:model_status=model_return.accept(model_units())
            except Exception as error:
                model_status=model_return.reject(error);receiver.errors['model_acceptance']=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error));receiver.cancel.set()
        snapshots=[]
        for unit in sorted(units.values(),key=lambda u:u['ordinal']):
            selected,deferred=selected_outputs(unit,profile)
            got=unit['state']=='DONE' and bool(selected) and all(receiver.received(a) for a in selected)
            snapshots.append(dict(key=unit['key'],ordinal=unit['ordinal'],scene_id=unit['scene_id'],target=unit['target'],arm_id=unit.get('arm_id'),comparison_scope=unit.get('comparison_scope'),server_state=unit['state'],requested=selected,deferred=deferred,received=got,complete_prediction_artifacts=got and not deferred,error=unit['error'],download_blocker='MISSING_PUBLISHED_FILES' if unit['state']=='DONE' and not selected else None))
        received_units=sum(u['received'] for u in snapshots)
        state='RECEIVED' if receiver.idle() and not receiver.errors and not receiver.cancel.is_set() else 'PAUSED'
        result=dict(schema=SCHEMA,binding=binding,batch_id=id_,operation=first['operation'],environment_kind=first['environment_kind'],pass_yielded=bool(receiver.yielded),profile=profile,state=state,server_state=last['state'],expected_units=last['progress']['total'],server_ready_units=last['progress']['completed'],received_units=received_units,full_roster_received=state=='RECEIVED' and received_units==last['progress']['total'],complete_prediction_artifacts=profile=='FULL' and state=='RECEIVED' and received_units==last['progress']['total'],units=snapshots,transfer=receiver.status(),scientific_qualification=False,server_files_deleted=False,**model_status)
        if first['operation']=='COMPARE_ABC':
            required={'comparison-report.json','comparison-report.csv','comparison-report.html','comparison-objects.csv'}
            reports_ready=required<={Path(a['export_path']).name for a in aggregate_reports if receiver.received(a)}
            result.update(aggregate_reports=aggregate_reports,aggregate_reports_received=reports_ready,awaiting_final_report=not reports_ready and last['state']!='FAILED')
            result['full_roster_received']=result['full_roster_received'] and reports_ready
        from .operation_return import accept
        result['operation_acceptance']=accept(receiver.root,result)
        receipt=receiver.root/'receipts'/(profile.lower()+'-'+digest(result)+'.json');atomic_json(receipt,result)
        atomic_json(receiver.root/'export-receipt.json',dict(schema=SCHEMA,file=str(receipt.relative_to(receiver.root)),sha256=file_hash(receipt),state=state,profile=profile))
        if progress:progress(dict(result['transfer'],**{k:result[k] for k in ('state','profile','server_state','expected_units','server_ready_units','received_units')}))
        return result
