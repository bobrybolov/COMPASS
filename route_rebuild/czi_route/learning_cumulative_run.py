"""Run one immutable research trajectory. Reopening a B job publishes either milestone from its own cursor."""
import fcntl
import os
import shutil
import time
from pathlib import Path

from .article_intake_io import check, member
from .core import atomic_json, file_hash
from .learning_cumulative import validate_job
from .learning_protocol import MULTIPROJECT_RECIPE as RECIPE, learning_rate
from .remote_contracts import read_json
from .server.control import Boundary


def checked_dataset(folder, job, boundary):
    meta = member(folder,'dataset.json')
    check(file_hash(meta)==job['dataset_sha256'],'prepared TRAIN dataset changed')
    data = read_json(meta)
    if job['environment']=='REAL':
        check(data.get('schema')=='compass.learning-dataset/1' and data.get('route')=='XY' and data.get('CHECK_arrays_read')==0,'prepared TRAIN only')
    check(all(row.get('role','TRAIN')=='TRAIN' for group in data['targets'].values() for row in group),
          'CHECK outside TRAIN sampling frame')
    rows = data['targets'][job['target']]
    chosen = [r for r in rows if r['source'] in job['sources']]
    check({r['source'] for r in chosen}==set(job['sources']) and
          all(r['biological_unit_id']==job['source_animals'][r['source']] and
              r.get('role','TRAIN')=='TRAIN' and r['orientation']=='YX' for r in chosen), 'TRAIN sampling frame')
    return chosen


def execute(root, job, initial, dataset, *, runtime, execution_profile=None, boundary=lambda:None,
            progress=lambda **kwargs:None):
    from .learning_backend import FullBackend, SyntheticBackend
    job = validate_job(job)
    root, dataset, initial = Path(root), Path(dataset), Path(initial)
    check(runtime==job['runtime'] and file_hash(initial)==job['initial_sha256'],'weights or runtime changed')
    rows = checked_dataset(dataset,job,boundary)
    if job['environment']=='REAL':
        seen = {}
        for r in rows:
            boundary()
            if r['file'] not in seen:
                seen[r['file']] = file_hash(member(dataset,r['file']))
            check(seen[r['file']]==r['sha256'],'TRAIN section bytes')
    root.mkdir(parents=True,exist_ok=True)
    with (root/'writer.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        frozen = root/'job.json'
        if frozen.exists():
            check(read_json(frozen)==job,'resume requires exact parent, dose and recipe')
        else:
            atomic_json(frozen,job)
        cls = FullBackend if job['environment']=='REAL' else SyntheticBackend
        backend = cls(initial,job['initial_sha256'],dataset,dataset,job['target'],'XY',runtime,
                      recipe=RECIPE,execution_profile=execution_profile)
        try:
            return trajectory(root,job,backend,boundary,progress)
        finally:
            backend.close()


def trajectory(root, job, backend, boundary, progress):
    head = root/'cursor.json'
    status = read_json(head) if head.exists() else dict(job=job['id'],update=0,state_file=None,releases={},
                started=time.time(),active_seconds=0,exposures={n:0 for n in job['animals']})
    check(status['job']==job['id'] and type(status['update']) is int and 0<=status['update']<=job['updates']
          and set(status['exposures'])==set(job['animals'])
          and all(type(count) is int and count>=0 for count in status['exposures'].values())
          and sum(status['exposures'].values())==status['update']
          and set(status['releases'])=={str(n) for n in job['milestones'] if n<=status['update']},
          'invalid sample or milestone cursor')
    for publication in status['releases'].values():
        check(file_hash(member(root,publication['file']))==publication['sha256'],'accepted milestone weights')
    state = status['state_file']
    if state:
        check(file_hash(member(root,state['file']))==state['sha256'],'full-state checksum')
    check(bool(state)==bool(status['update']) and 0<=status['update']<=job['updates'],'resume cursor')
    if state:
        history=root/'history'/f"{status['update']}.json"
        event=dict(update=status['update'],job=job['id'],**state)
        if history.exists():check(read_json(history)==event,'conflicting checkpoint history')
        else:atomic_json(history,event)
    if status.get('state')=='COMPLETE':
        check(status['update']==job['updates'] and sorted(map(int,status['releases']))==job['milestones'],
              'completed milestone roster')
        return status
    imminent=backend.checkpoint_bytes()+backend.weight_bytes+backend.reserve_bytes
    if shutil.disk_usage(root).free<imminent:
        raise Boundary('PAUSED')
    backend.open('FINAL',member(root,state['file']) if state else None,job['seed'],job['id'])
    check(backend.loaded_update==status['update'],'optimizer update cursor')
    last = time.monotonic()
    def persist(label):
        nonlocal last
        step = backend.loaded_update
        previous = status['state_file']
        expired = None
        if step and (not previous or status['update']!=step):
            need = backend.checkpoint_bytes()+backend.reserve_bytes
            check(shutil.disk_usage(root).free >= need,'disk for full optimizer state')
            path = root/f'state-{step}.pt'
            tmp = root/'state.pending'
            meta = dict(schema='compass.learning-full-state/1',plan_sha256=job['id'],fold='FINAL',
                        update=step,seed=job['seed'],initial_sha256=job['initial_sha256'],runtime=job['runtime'],
                        sampler=RECIPE['sampler'],recipe_sha256=job['recipe_sha256'],
                        scheduler=dict(next_update=step,schedule_epoch=job['schedule_epoch']),controller={})
            backend.save_checkpoint(tmp,meta)
            durable_replace(tmp,path)
            expired=status.get('previous_state')
            status['previous_state']=previous
            status['state_file']=dict(file=path.name,sha256=file_hash(path))
        if step in job['milestones'] and str(step) not in status['releases']:
            check(shutil.disk_usage(root).free>=backend.weight_bytes+backend.reserve_bytes,'disk for milestone weights')
            path = root/f'weights-{step}.pt'
            tmp = root/'weights.pending'
            backend.save_weights(tmp)
            durable_replace(tmp,path)
            status['releases'][str(step)]=dict(file=path.name,sha256=file_hash(path),job=job['id'],
                    update=step,exposures=status['exposures'].copy())
        now=time.monotonic()
        status.update(update=step,state=label,active_seconds=status['active_seconds']+now-last)
        last=now
        atomic_json(head,status)
        if step:
            atomic_json(root/'history'/f'{step}.json',dict(update=step,job=job['id'],**status['state_file']))
        if expired:
            member(root,expired['file']).unlink(missing_ok=True)
    try:
        for idx in range(status['update'],job['updates']):
            boundary()
            rate=learning_rate(idx,job['schedule_epoch'],recipe=RECIPE)
            record=backend.update(job['sources'],idx,job['seed'],rate)
            status['exposures'][record['biological_unit_id']]+=1
            step=idx+1
            if step%job['checkpoint_interval']==0 or step in job['milestones']:
                persist('COMPLETE' if step==job['updates'] else 'RUNNING')
                if step<job['updates'] and shutil.disk_usage(root).free<imminent:
                    raise Boundary('PAUSED')
            elapsed=status['active_seconds']+time.monotonic()-last
            live=dict(stage='CUMULATIVE_TRAIN',branch=job['branch'],target=job['target'],job=job['id'],
                      completed=step,total=job['updates'],started=status['started'],
                      eta_seconds=elapsed/step*(job['updates']-step))
            if step==1 or step%10==0 or step in job['milestones']:
                atomic_json(root/'progress.json',live)
            progress(**live)
    except (Boundary,InterruptedError,KeyboardInterrupt):
        persist('COMPLETE' if backend.loaded_update==job['updates'] else 'PAUSED')
        raise
    return status


def durable_replace(staged, final):
    with staged.open('rb') as f:
        os.fsync(f.fileno())
    os.replace(staged,final)
    directory=os.open(final.parent,os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
