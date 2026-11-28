"""Shared immutable TRAIN preparation, independent of the assigned GPU UUID."""
import fcntl,os,shutil,time,uuid
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,digest,require
from ..xy_protocol import RECIPE,PROFILE

def validate_dataset(folder,input_sha256):
    from ..real_training_data import checked_file
    folder=Path(folder);data=read_json(folder/'dataset.json')
    require(data['input_sha256']==input_sha256 and data.get('CHECK_arrays_read')==0
        and len(set(data['sources']))==2,'XY_CACHE_BINDING','Кеш относится к другим TRAIN.')
    for target,rows in data['targets'].items():
        require(len(rows)==18 and len({r['id'] for r in rows})==18
            and all(r['source'] in data['sources'] and r['orientation']=='YX' for r in rows),
            'XY_CACHE_GEOMETRY','Кеш содержит не acquired XY двух TRAIN.')
        for row in [*rows,*data['volumes'][target].values()]:checked_file(folder,row)
    return data

def obtain(ctx,input_path,runtime,*,preparer=None):
    from ..flow_targets import CELLPOSE_DYNAMICS_SHA256
    from ..xy_data import prepare
    from .qualification import code_identity
    input_path=Path(input_path);input_sha=file_hash(input_path)
    preparation_runtime={k:runtime[k] for k in ('python','Python','versions','cellpose','torch','numpy','scipy','source_pins','runtime_lock_sha256','CPU_threads') if k in runtime}
    binding=dict(schema='compass.xy-cache-key/1',input_sha256=input_sha,recipe_sha256=digest(RECIPE),profile_sha256=digest(PROFILE),
        flow_source_sha256=CELLPOSE_DYNAMICS_SHA256,source_hash=code_identity(),preparation_runtime=preparation_runtime)
    key=digest(binding);parent=Path(ctx.request['workspace_root'])/'xy-prepared-cache';parent.mkdir(exist_ok=True)
    root=parent/key;target=ctx.request['request']['target'];started=time.monotonic()
    with (parent/(key+'.lock')).open('a+b') as lock:
        while True:
            ctx.boundary()
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                ctx.progress(stage='WAIT_TRAIN_CACHE',target=target,reason='Другой канал готовит общий TRAIN cache.');time.sleep(.2)
        if root.exists():
            value=read_json(root/'cache-commit.json')
            require(value['binding']==binding and value['dataset_sha256']==file_hash(root/'dataset.json'),'XY_CACHE_CHANGED','Изменился общий кеш TRAIN.')
            validate_dataset(root,input_sha)
            ctx.progress(stage='TRAIN_CACHE_READY',target=target,cache_reused=True,cache_key=key,seconds=time.monotonic()-started)
            return root
        stage=parent/('.'+key+'-'+uuid.uuid4().hex);stage.mkdir(exist_ok=False)
        try:
            def progress(**value):
                value['prepared_target']=value.get('target');value['target']=target;value['stage']='PREPARE_SHARED_XY';ctx.progress(**value)
            (preparer or prepare)(input_path,stage,ctx.boundary,progress)
            validate_dataset(stage,input_sha)
            atomic_json(stage/'cache-commit.json',dict(schema='compass.xy-prepared-cache/1',binding=binding,dataset_sha256=file_hash(stage/'dataset.json')))
            for path in stage.rglob('*'):
                require(not path.is_symlink(),'XY_CACHE_SCOPE','Неожиданный symlink в собственном кеше.')
                if path.is_file():path.chmod(0o444)
            os.replace(stage,root)
            fd=os.open(parent,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
            ctx.progress(stage='TRAIN_CACHE_READY',target=target,cache_reused=False,cache_key=key,seconds=time.monotonic()-started)
            return root
        finally:
            # Only this invocation's newly generated preparation scratch.
            if stage.exists():shutil.rmtree(stage)
