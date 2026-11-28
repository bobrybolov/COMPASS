"""Local receiving preferences, never job authority, credentials or image data.

Each batch has its own small record. A process restart does not start receiving;
the saved destination only lets the user resume into the same verified journal.
"""
import os,tempfile
from pathlib import Path
from .core import atomic_json
from .remote_contracts import digest,identifier,read_json,require,sha256

SCHEMA='compass.receive-target/1'

def binding(client,job):
    client.bound()
    result=dict(server_id=identifier(client.expected_server),workspace_id=identifier(client.expected_workspace),
                source_hash=sha256(client.expected_source),project_id=identifier(job['project']),batch_id=identifier(job['id']))
    context=job.get('spec',{}).get('operation_context')
    if context:
        from .operation_context import OperationContext
        c=OperationContext.read(context,changing=True)
        require(c['project_id']==job['project'] and c['source_hash']==client.expected_source,'OPERATION_CONTEXT_MISMATCH','Результат адресован другому проекту/source.')
        result['operation_context_id']=c['id']
    return result

def prepare_directory(directory):
    require(isinstance(directory,(str,Path)) and str(directory).strip(),'RECEIVE_DIRECTORY','Выберите папку для результатов.')
    path=Path(directory).expanduser()
    require(path.is_absolute() and not path.is_symlink(),'RECEIVE_DIRECTORY','Нужен полный путь к папке результатов без symlink.')
    from .server.storage import workspace_storage
    workspace_storage(path,require_disk=True)
    path.mkdir(parents=True,exist_ok=True)
    # Prove a writable child before submitting hours of server work.
    with tempfile.NamedTemporaryFile(dir=path,prefix='.compass-write-probe-') as probe:
        probe.write(b'\0');probe.flush();os.fsync(probe.fileno())
    return path.resolve()

def make_target(client,job,directory,workers,profile,*,automatic=False,receiving_intent='RUN'):
    require(type(workers) is int and 1<=workers<=8 and profile in ('RESULTS','FULL') and type(automatic) is bool and receiving_intent in ('RUN','PAUSE'),
            'RECEIVE_PREFERENCES','Некорректные параметры получения результатов.')
    root=Path(directory).expanduser()
    require(root.is_absolute(),'RECEIVE_DIRECTORY','Нужен полный путь к папке результатов.')
    key=binding(client,job)
    result=dict(schema=SCHEMA,binding=key,destination=str(root/('compass-'+key['batch_id'])),
                workers=workers,profile=profile,automatic=automatic,receiving_intent=receiving_intent)
    if job.get('kind')=='JOB' or job.get('kind') is None and job.get('spec',{}).get('operation') in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE'):result['job_kind']='JOB'
    return result

def save_target(cache,target):
    folder=Path(cache)/'receive-targets';folder.mkdir(parents=True,exist_ok=True);os.chmod(folder,0o700)
    path=folder/(digest(target['binding'])+'.json');atomic_json(path,target);os.chmod(path,0o600)
    return target

def load_target(cache,client,job):
    key=binding(client,job)
    folder=Path(cache)/'receive-targets'
    path=folder/(digest(key)+'.json')
    if not path.exists() and 'operation_context_id' in key:
        # Automatic receiving can start from an acceptance reply that only has
        # the job ID. Reuse that record after the queue reveals its full context.
        key.pop('operation_context_id')
        job=dict(job,spec={k:v for k,v in job['spec'].items() if k!='operation_context'})
        path=folder/(digest(key)+'.json')
    if not path.exists():return None
    require(path.is_file() and not path.is_symlink(),'RECEIVE_PREFERENCES','Недопустимый файл параметров получения.')
    value=read_json(path)
    require(value.get('schema')==SCHEMA and value.get('binding')==key,'RECEIVE_BINDING_CHANGED','Параметры получения принадлежат другой партии/серверу.')
    checked=make_target(client,job,Path(value['destination']).parent,value['workers'],value['profile'],automatic=value['automatic'],receiving_intent=value['receiving_intent'])
    require(value==checked,'RECEIVE_PREFERENCES','Изменились сохранённые параметры папки результатов.')
    return value
