"""A single producer publishes the immutable TRAIN section closure for all targets."""
import fcntl,os,shutil,uuid
from pathlib import Path
from ..core import atomic_json,file_hash,TARGETS
from ..remote_contracts import digest,read_json,require

def checked_dataset(path,input_sha,protocol_sha):
    from ..real_training_data import DATASET_SCHEMA,checked_file
    path=Path(path);value=read_json(path)
    require(value['schema']==DATASET_SCHEMA and value['input_manifest_sha256']==input_sha and value['protocol_sha256']==protocol_sha
            and value['CHECK_arrays_read']==0,'TRAIN_DATASET_IDENTITY','Не совпал подготовленный TRAIN dataset.')
    require(set(value['targets'])==set(TARGETS) and all(len(value['targets'][t])==50 for t in TARGETS),'TRAIN_DATASET_IDENTITY','Нужно по 50 сечений каждого target.')
    for target in TARGETS:
        for row in value['targets'][target]:checked_file(path.parent,row)
    return value

def obtain(ctx,input_path,protocol_sha,progress):
    args=ctx.request['request'];input_sha=file_hash(input_path)
    if args.get('prepared_dataset'):
        path=ctx.file(args['prepared_dataset']);value=checked_dataset(path,input_sha,protocol_sha)
        return path.parent,value
    root=Path(ctx.request['workspace_root'])/'prepared-train';root.mkdir(parents=True,exist_ok=True)
    key=digest(dict(input_sha256=input_sha,protocol_sha256=protocol_sha,source_hash=ctx.request['source_hash']))
    target=root/key;lock=(root/(key+'.lock')).open('a+b')
    try:
        while True:
            ctx.boundary()
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                import time
                progress(0,150,'Ожидание единственного производителя TRAIN-сечений');time.sleep(.2)
        if not target.exists():
            from ..real_training_data import prepare_dataset
            temp=root/('.building-'+uuid.uuid4().hex);temp.mkdir()
            prepare_dataset(input_path,temp,progress);checked_dataset(temp/'dataset.json',input_sha,protocol_sha)
            os.rename(temp,target)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)
        value=checked_dataset(target/'dataset.json',input_sha,protocol_sha)
        return target,value
    finally:lock.close()
