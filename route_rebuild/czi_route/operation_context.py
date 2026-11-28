"""Immutable operation ownership, relevant inputs and durable attempt receipts.

This module does not infer scientific readiness from an execution state. It
addresses work and results; the original preparation/model/GT validators remain
the authority for their numerical inputs.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import fcntl
from functools import lru_cache
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import time
import uuid

from .analysis_contracts import sealed,verify_sealed
from .core import TARGETS,file_hash,atomic_json,RouteError
from .project import now
from .remote_contracts import digest,require,relative,RemoteError
from .xy_volume_acceptance import durable_json

SCHEMA='compass.operation-context/1'
SCOPE='compass.operation-input-scope/1'
RESULT='compass.operation-result/1'
CAPABILITY='OPERATION_CONTEXT_V1'
TERMINAL={'COMMITTED','FAILED','CANCELLED','STALE','REJECTED'}
KINDS={
 'ANNOTATION_SAMPLE_PREVIEW':('scene','window','sample','sample_version','annotation_task'),
 'LOAD_SELECTED_RAW':('scene','window'),
 'IMPORT_CZI':('scene',),'RANK3_RECOMPUTE':('scene',),
 'IMPORT_SCALAR_MEASUREMENTS':('scene',),
 'CELLPOSE_SUITABILITY':('scene','window'), 'RAW_Z_WINDOW':('scene',),
 'PREPARE_W_V_512':('scene','window'),
 'IMPORT_PREPARED':('scene','window','prepared'),
 'MICROSAM_SUGGESTION':('annotation_task','prepared'),
}
DEFAULT_KINDS=('scene','window','prepared','sample','reference','training_plan','model_set')


@lru_cache(maxsize=1)
def local_source():
    from .server.qualification import code_identity
    return code_identity()


def process_identity():
    boot=Path('/proc/sys/kernel/random/boot_id')
    stat=Path('/proc/self/stat')
    return dict(pid=os.getpid(),boot_id=boot.read_text().strip() if boot.exists() else None,
                start_token=stat.read_text().rsplit(')',1)[1].split()[19] if stat.exists() else None)


def _projection(kind,value):
    if kind=='scene':return {k:v for k,v in value.items() if k not in ('label','title','name','path')}
    if kind=='prepared':
        # A separately verified W token permits a display-only change. Older
        # records lacking that token conservatively retain their full binding.
        token=value.get('working_binding_sha256') or value.get('working_sha256') or value.get('W_sha256')
        if token:return dict(working_token=token,source_z=value.get('manifest',{}).get('source_z'),
                             geometry=value.get('manifest',{}).get('geometry'))
    return value


def relevant_inputs(directory,operation,parameters):
    """Coherent read-only metadata, never an NPZ or all file/XML records."""
    directory=Path(directory).resolve();file=directory/'project.sqlite3'
    kinds=KINDS.get(operation,DEFAULT_KINDS);selected=parameters.get('scene')
    if isinstance(selected,dict):selected=selected.get('id')
    with sqlite3.connect(file.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
        meta={k:json.loads(v) for k,v in db.execute("SELECT key,value FROM metadata WHERE key IN ('id','revision','schema','biological_n')")}
        records={}
        for kind in kinds:
            query='SELECT id,value FROM records WHERE kind=?';args=[kind]
            if selected and kind in ('scene','window','prepared'):query+=' AND id=?';args.append(selected)
            for key,raw in db.execute(query,args):records[kind+'/'+key]=digest(_projection(kind,json.loads(raw)))
        if operation=='MICROSAM_SUGGESTION' and parameters.get('task'):
            row=db.execute('SELECT state,cursor FROM annotation_states WHERE id=?',(parameters['task'],)).fetchone()
            records['annotation-state/'+parameters['task']]=dict(state_sha256=__import__('hashlib').sha256(row[0]).hexdigest(),cursor=row[1]) if row else None
    require(meta.get('schema')=='czi-route.project/1' and meta.get('biological_n')==1,
            'OPERATION_PROJECT_SCHEMA','Не подтверждён проект операции.')
    return dict(project_id=meta['id'],project_revision=meta['revision'],records=records,
                fingerprint=digest(dict(project_id=meta['id'],records=records,parameters=parameters)))


@dataclass(frozen=True)
class OperationContext:
    """Bytes prevent later changes through mutable nested GUI dictionaries."""
    encoded: bytes

    def to_dict(self):return json.loads(self.encoded)
    def __getitem__(self,key):return self.to_dict()[key]

    @classmethod
    def read(cls,value,*,changing=False):
        if isinstance(value,cls):value=value.to_dict()
        verify_sealed(value,SCHEMA)
        require(value.get('binding') in ('KNOWN','LEGACY_READ_ONLY'),'OPERATION_CONTEXT','Неизвестная версия привязки.')
        require(not changing or value['binding']=='KNOWN','OPERATION_CONTEXT_REQUIRED',
                'Для изменения нужен подтверждённый контекст. Прежний результат доступен для просмотра.')
        if value['binding']=='KNOWN':
            require(value['origin_project_id'] and value['project_id'] and value['operation'] and value['run_id']
                    and value['attempt_id'] and value['command_id'] and value['source_hash'],
                    'OPERATION_CONTEXT','Неполный контекст операции.')
            require(value.get('target') is None or value['target'] in TARGETS,'OPERATION_TARGET','Чужой канал операции.')
            scientific={k:value[k] for k in ('experiment_id','project_id','observation_id','operation','input_commit','recipe','target','generation')}
            require(value['work_key']==digest(scientific) and value['dispatch_key']==digest(dict(
                authority=value['authority'],work_key=value['work_key'],attempt_id=value['attempt_id'])),
                'OPERATION_CONTEXT','Изменена адресация сохранённой операции.')
        return cls(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode())

    @classmethod
    def create(cls,*,project_id,operation,input_commit,recipe=None,target=None,generation=None,
               authority,source_hash,origin_project_id=None,experiment_id=None,observation_id=None,
               project_revision=None,run_id=None,command_id=None,attempt_id=None,runtime=None,
               dependencies=None,parameters=None,control=None):
        scientific=dict(experiment_id=experiment_id,project_id=project_id,observation_id=observation_id or project_id,
            operation=operation,input_commit=input_commit,recipe=recipe or {},target=target,generation=generation)
        work=digest(scientific);attempt=attempt_id or str(uuid.uuid4())
        value=sealed(dict(schema=SCHEMA,binding='KNOWN',**scientific,authority=deepcopy(authority),
            origin_project_id=origin_project_id or project_id,project_revision=project_revision,
            run_id=run_id or str(uuid.uuid4()),command_id=command_id or str(uuid.uuid4()),attempt_id=attempt,
            work_key=work,dispatch_key=digest(dict(authority=authority,work_key=work,attempt_id=attempt)),
            source_hash=source_hash,runtime=deepcopy(runtime or {}),dependencies=deepcopy(dependencies or {}),
            parameters=deepcopy(parameters or {}),control=deepcopy(control),created_at=now()))
        return cls.read(value,changing=True)

    @classmethod
    def local(cls,project,operation,parameters,*,experiment=None,target=None,generation=None,run_id=None,control=None):
        from . import experiment_state as S,experiment_manager as M
        info=relevant_inputs(project.directory,operation,parameters);pid=info['project_id'];origin=pid;observation=pid
        authority=dict(id='standalone:'+pid,epoch=1,root=str(project.directory),host=S.host_identity())
        expid=None;allowed_ids=[origin]
        if experiment:
            require(S.managed(experiment),'OPERATION_AUTHORITY_MIGRATION_REQUIRED','Для новых операций эксперимента сначала согласуйте его идентичности и authority. Прежние результаты доступны для просмотра.')
            bundle=S.read(experiment);S.writable(bundle,experiment);view=S.manager_view(bundle)
            require(pid in view['projects'],'OPERATION_PROJECT','Проект не входит в этот эксперимент.')
            origin=pid;pid=M.canonical(view,pid);expid=view['experiment_id']
            observation=next((r['observation_id'] for r in bundle['identities']['observations'].values()
                              if r['source_project_id']==origin),pid)
            allowed_ids+= [alias for alias,row in bundle['identities']['aliases'].items() if row['canonical_project_id']==pid and row['relationship']=='SAME_OBSERVATION']
            authority=dict(id=bundle['authority_id'],epoch=bundle['authority_epoch'],root=str(Path(experiment).resolve()),host=bundle['owner_host'])
        return cls.create(project_id=pid,origin_project_id=origin,observation_id=observation,experiment_id=expid,
            operation=operation,input_commit=info['fingerprint'],dependencies=dict(records=info['records'],allowed_result_project_ids=sorted(set(allowed_ids+[pid]))),parameters=parameters,
            recipe=dict(source_hash=local_source()),target=target,generation=generation,authority=authority,
            source_hash=local_source(),project_revision=info['project_revision'],run_id=run_id,control=control,
            runtime=dict(role='LOCAL_ORCHESTRATOR',python=platform.python_version(),process=process_identity()))

    def verify_project(self,directory,*,mutation=True):
        ctx=self.read(self,changing=mutation).to_dict()
        require(ctx['binding']=='KNOWN','OPERATION_CONTEXT_REQUIRED','Неизвестная привязка прежней операции.')
        actual=relevant_inputs(directory,ctx['operation'],ctx['parameters'])
        require(actual['project_id']==ctx['origin_project_id'],'OPERATION_PROJECT','Результат другого проекта.')
        require(actual['fingerprint']==ctx['input_commit'],'OPERATION_INPUT_STALE','Изменились входы исходной операции. Результат сохранён в её истории.')
        if ctx['experiment_id']:
            from . import experiment_state as S
            root=Path(ctx['authority']['root']);head=json.loads((root/'HEAD.json').read_text())
            require(head['authority_id']==ctx['authority']['id'] and head['authority_epoch']==ctx['authority']['epoch'],
                    'OPERATION_AUTHORITY_CHANGED','Изменилось право записи: сначала сверьте прежнее задание.')
            try:S.writable(S.read(root),root)
            except Exception as error:raise RemoteError('OPERATION_AUTHORITY_CHANGED','Изменилось право записи: сначала сверьте прежнее задание.',reason=str(error)) from error
        return actual

    def verify_payload(self,value):
        if not isinstance(value,dict):return
        allowed=self['dependencies'].get('allowed_result_project_ids',[self['project_id'],self['origin_project_id']])
        require(value.get('project_id') is None or value['project_id'] in allowed,'OPERATION_DESTINATION','Выход относится к другому проекту. Он сохранён без применения.')
        require(self['target'] is None or value.get('target') is None or value['target']==self['target'],'OPERATION_DESTINATION','Выход относится к другому каналу.')
        generation=value.get('generation_id',value.get('generation'))
        require(self['generation'] is None or generation is None or generation==self['generation'],'OPERATION_DESTINATION','Выход относится к другому поколению.')

    def verify_writer(self,project):
        require(project.db is not None and not project._lock.closed,'OPERATION_WRITER_REQUIRED','Исходный writer больше не удерживается.')
        require(not (project.directory/'.remote-authority.json').exists(),'OPERATION_WRITER_REQUIRED','Проект передан другой стороне. Сначала сверьте прежнее задание.')
        return self.verify_project(project.directory)

    def accept_ui(self,project_id,input_commit):
        return self['project_id']==project_id and self['input_commit']==input_commit


def legacy_context(value):
    return OperationContext.read(sealed(dict(schema=SCHEMA,binding='LEGACY_READ_ONLY',
        project_id=value.get('project_id'),run_id=value.get('run_id'),command_id=value.get('command_id'),operation=value.get('operation'),target=value.get('target'),generation=value.get('generation'),source_hash=None,
        reason='LEGACY_OPERATION_IDENTITY_NOT_DECLARED')))


def validate_intake(expected,actual,*,project_id,target=None,generation=None):
    expected=OperationContext.read(expected,changing=True);actual=OperationContext.read(actual,changing=True)
    require(expected.to_dict()==actual.to_dict(),'OPERATION_CONTEXT_MISMATCH','Результат другой операции или попытки.')
    require(expected['project_id']==project_id and (target is None or expected['target']==target)
            and (generation is None or expected['generation']==generation),
            'OPERATION_DESTINATION','Чужой проект, канал или поколение результата.')
    return expected


class Journal:
    def __init__(self,directory):self.root=Path(directory).resolve()/'operation_runs'
    def folder(self,context):return self.root/OperationContext.read(context)['dispatch_key']

    @contextmanager
    def locked(self,folder):
        folder.mkdir(parents=True,exist_ok=True)
        with (folder/'status.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            try:yield
            finally:fcntl.flock(lock,fcntl.LOCK_UN)

    def begin(self,context):
        context=OperationContext.read(context,changing=True);folder=self.folder(context)
        with self.locked(self.root):
            for row in self.list():
                if (row['context']['work_key']==context['work_key'] or row['context']['project_id']==context['project_id'] and row['context']['operation']==context['operation']) and row['state'] not in TERMINAL:
                    require(row['context']['dispatch_key']==context['dispatch_key'],'OPERATION_RECONCILE_REQUIRED',
                            'Сначала сверьте прежнюю попытку этой операции; повторный worker не создан.')
            with self.locked(folder):
                path=folder/'context.json'
                if path.exists():require(json.loads(path.read_text())==context.to_dict(),'OPERATION_CONTEXT_MISMATCH','Изменён сохранённый контекст.')
                else:durable_json(path,context.to_dict())
                if not (folder/'status.json').exists():durable_json(folder/'status.json',dict(state='RUNNING',context_id=context['id'],at=now(),compute=None,receive=None,verified=None,numeric=None))

        return folder

    def update(self,context,**changes):
        folder=self.folder(context)
        with self.locked(folder):
            value=json.loads((folder/'status.json').read_text())
            if value['state']=='COMMITTED':return
            if value['state'] in TERMINAL and changes.get('state') not in TERMINAL:changes.pop('state',None)
            durable_json(folder/'status.json',dict(value,**changes,at=now()))

    def save_result(self,context,value):
        """Persist worker output before GUI delivery; arrays never use pickle."""
        import numpy as np
        folder=self.folder(context);arrays={};size=0
        def pack(item):
            nonlocal size
            if isinstance(item,np.ndarray):
                require(not item.dtype.hasobject,'OPERATION_RESULT_TYPE','Нельзя сохранить массив Python-объектов.')
                size+=item.nbytes;require(size<=8*1024**3,'OPERATION_RESULT_BUDGET','Превышен бюджет результата.')
                key='a'+str(len(arrays));arrays[key]=item;return {'$array':key}
            if isinstance(item,np.generic):return item.item()
            if isinstance(item,Path):return str(item)
            if isinstance(item,dict):return {str(k):pack(v) for k,v in item.items()}
            if isinstance(item,(tuple,list)):return {'$tuple':[pack(v) for v in item]} if isinstance(item,tuple) else [pack(v) for v in item]
            require(item is None or isinstance(item,(str,int,float,bool)),'OPERATION_RESULT_TYPE','Неподдержанный тип результата.')
            return item
        data=pack(value);artifact=None
        if arrays:
            require(shutil.disk_usage(folder).free>=size+16*1024**2,'OPERATION_RESULT_DISK','Недостаточно места для сохранения результата.')
            path=folder/'arrays.incoming.npz';np.savez_compressed(path,**arrays)
            with path.open('rb') as stream:os.fsync(stream.fileno())
            path.replace(folder/'arrays.npz');p=folder/'arrays.npz'
            artifact=dict(file='arrays.npz',sha256=file_hash(p),bytes=p.stat().st_size,
                          arrays={k:dict(shape=list(v.shape),dtype=str(v.dtype)) for k,v in arrays.items()})
        result=sealed(dict(schema=RESULT,context=context.to_dict(),data=data,artifact=artifact))
        durable_json(folder/'result.json',result);self.update(context,state='RESULT_SAVED',result_sha256=file_hash(folder/'result.json'))
        return result

    def list(self):
        out=[]
        for p in sorted(self.root.glob('*/context.json')):
            context=OperationContext.read(json.loads(p.read_text())).to_dict();status=json.loads((p.parent/'status.json').read_text())
            require(p.parent.name==context['dispatch_key'],'OPERATION_CONTEXT_MISMATCH','Контекст находится в другой попытке.')
            if status['state'] in ('RUNNING','RESULT_SAVED'):
                process=context.get('runtime',{}).get('process',{});alive=False
                if process.get('pid')==os.getpid():alive=process==process_identity()
                elif process.get('boot_id') and Path('/proc/sys/kernel/random/boot_id').exists():
                    try:
                        actual=Path('/proc')/str(int(process['pid']))/'stat'
                        alive=(Path('/proc/sys/kernel/random/boot_id').read_text().strip()==process['boot_id'] and actual.read_text().rsplit(')',1)[1].split()[19]==process.get('start_token'))
                    except (OSError,ValueError,KeyError):pass
                if not alive:status=dict(status,stored_state=status['state'],state='OUTCOME_UNKNOWN',reason='ORIGINAL_OWNER_NOT_CONFIRMED')
            out.append(dict(status,context=context,path=str(p.parent),result_available=(p.parent/'result.json').is_file()))
        return out

    def reconcile(self,context):
        folder=self.folder(context);value=json.loads((folder/'status.json').read_text())
        if value['state'] in TERMINAL:return value
        result=folder/'result.json'
        if result.exists():
            r=verify_sealed(json.loads(result.read_text()),RESULT);validate_intake(context,r['context'],project_id=context['project_id'])
            artifact=r['artifact']
            if artifact:
                p=folder/relative(artifact['file']);require(file_hash(p)==artifact['sha256'],'OPERATION_RESULT_CHANGED','Изменён сохранённый результат.')
            file=self.root.parent/'project.sqlite3'
            if file.is_file():
                with sqlite3.connect(file.resolve().as_uri()+'?mode=ro',uri=True) as db:
                    db.execute('PRAGMA query_only=ON')
                    jobs=[json.loads(raw) for (raw,) in db.execute("SELECT value FROM records WHERE kind='job' AND json_extract(value,'$.operation_context.dispatch_key')=?",(context['dispatch_key'],))]
                for job in jobs:
                    if job.get('state')=='COMPLETE' and job.get('operation_context',{}).get('id')==context['id']:
                        self.update(context,state='COMMITTED',reason='ORIGINAL_PROJECT_COMMIT_RECONCILED',workflow_state=(job.get('result') or {}).get('workflow_state'))
                        return json.loads((folder/'status.json').read_text())
            self.update(context,state='OUTCOME_UNKNOWN',reason='RESULT_AVAILABLE_NOT_COMMITTED',result_available=True)
        else:self.update(context,state='OUTCOME_UNKNOWN',reason='RECONCILE_ORIGINAL_ATTEMPT_BEFORE_RETRY')
        return json.loads((folder/'status.json').read_text())


def cache_key(*,project_id,scene_id,target,generation,input_sha256,role):
    return digest(dict(project_id=project_id,scene_id=scene_id,target=target,generation=generation,input_sha256=input_sha256,role=role))


class ScientificCache:
    def __init__(self,maximum_bytes=256*1024**2):self.maximum_bytes=maximum_bytes;self.items=OrderedDict();self.bytes=0
    def put(self,key,value,*,size):
        self.remove(key)
        if size>self.maximum_bytes:return
        self.items[key]=(value,size);self.bytes+=size
        while self.bytes>self.maximum_bytes:self.remove(next(iter(self.items)))
    def get(self,key):
        if key not in self.items:return None
        self.items.move_to_end(key);return self.items[key][0]
    def remove(self,key):
        row=self.items.pop(key,None)
        if row:self.bytes-=row[1]
    def clear(self):self.items.clear();self.bytes=0
