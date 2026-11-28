"""Locate eight-week native sources required by already computed common masks."""
from study_inputs import study_value
import argparse
from collections import defaultdict
from pathlib import Path
import fcntl
import hashlib
import shutil
from czi_route.core import atomic_json,file_hash
from intake import read,checked
def ram_cache(run):
    config=run/'receipts/native-ram-stage.json'
    if not config.is_file():return None
    info=read(config);shm=Path('/dev/shm')
    backing=shm/('compass-article-native-'+hashlib.sha256(str(run.resolve()).encode()).hexdigest()[:study_value('eight_native.l14c100')])
    link=run/'raw-eight-week'
    if (info['run']!=str(run.resolve()) or info['deadline']!=read(run/'receipts/lease.json')['unix_deadline']
            or Path(info['backing'])!=backing or not link.is_symlink() or link.readlink()!=backing):
        raise ValueError('Unbound research RAW cache')
    backing.mkdir(mode=0o700,exist_ok=True)
    if backing.is_symlink() or backing.stat().st_dev!=shm.stat().st_dev:
        raise ValueError('Changed RAW cache device')
    available=next(int(row.split()[1])*1024 for row in Path('/proc/meminfo').read_text().splitlines() if row.startswith('MemAvailable:'))
    used=sum(f.stat().st_size for f in backing.iterdir() if f.is_file())
    capacity=max(0,min(info['maximum_bytes']-used,available-info['memory_floor_bytes'],shutil.disk_usage(backing).free-2*1024**3))
    return dict(stage=str(link),backing=str(backing),available_bytes=capacity,used_bytes=used,
                maximum_bytes=info['maximum_bytes'],memory_available=available,memory_floor_bytes=info['memory_floor_bytes'])

def survey(run, ingest=None, storage='NVME'):
    with (run/'receipts/eight-native-survey.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        return _survey(run,ingest,storage)

def _survey(run,ingest,storage):
    plan=read(checked(run/'common/plan.json',read(run/'common/ready.json')['sha256']))
    by=defaultdict(lambda:defaultdict(list))
    for r in plan['roster']:
        if r['animal']==study_value('eight_native.l37c24'):by[r['catalog']['source_sha']][r['scene']].append(r)
    assert sum(map(len,by.values()))==study_value('eight_native.l38c38') and len(by)==study_value('eight_native.l38c55')
    stage=run/'eight-week-raw';stage.mkdir(exist_ok=True)
    ram=ram_cache(run);locations={'NVME':stage}
    if ram:locations['RAM']=Path(ram['stage'])
    receipts=run/'receipts/eight-raw';receipts.mkdir(exist_ok=True)
    if ingest:
        if ingest not in by:raise ValueError('Unknown native source SHA')
        if storage not in locations:raise ValueError('Unavailable RAW upload destination')
        destination=locations[storage]
        dst=destination/(ingest+'.czi');part=destination/('upload-'+ingest+'.part')
        if not part.is_file() and (destination/(ingest+'.part')).is_file():
            part=destination/(ingest+'.part')
        if not dst.exists():checked(part,ingest).replace(dst)
        assert file_hash(dst)==ingest
        atomic_json(receipts/(ingest+'.received.json'),dict(sha256=ingest,size=dst.stat().st_size,path=str(dst),storage=storage))
    states=[]
    for sha,fields in by.items():
        done=receipts/(sha+'.measured.json')
        available=[folder/(sha+'.czi') for folder in locations.values() if (folder/(sha+'.czi')).is_file()]
        if len(available)>1:raise ValueError('Duplicate verified native working copy')
        f=available[0] if available else stage/(sha+'.czi')
        if done.exists():
            state='MEASURED_AND_RELEASED'
        else:
            units=all(len(rs)==3 and all((run/'common/units'/r['key']/'result.json').exists() for r in rs) for rs in fields.values())
            evidence={}
            for s in fields:
                path=run/study_value('eight_native.l65c25')/(s+'.json.gz')
                proof=path.with_suffix('.receipt.json')
                if not proof.exists():continue
                v=read(proof)
                if (not v['native_missing_targets'] and set(v['RAW'].values())=={'OBSERVED'}):
                    evidence[s]=dict(sha256=v['sha256'],receipt_sha256=file_hash(proof))
            if len(evidence)==len(fields):
                for s,v in evidence.items():checked(run/study_value('eight_native.l72c56')/(s+'.json.gz'),v['sha256'])
                atomic_json(done,dict(state='ALL_SCENES_THREE_NATIVE_CHANNELS_VERIFIED',sha256=sha,fields=evidence))
                state='MEASURED_AND_RELEASED'
            elif f.exists():
                state='STAGED'
            else:
                state='NEEDS_NATIVE' if units else 'WAITING_MASKS'
        if f.is_file() and done.is_file():
            receipt=read(receipts/(sha+'.received.json'))
            if f.parent not in locations.values() or receipt['path']!=str(f) or file_hash(f)!=sha:raise ValueError('Staging file changed')
            f.unlink()
        name=Path(next(iter(fields.values()))[0]['catalog']['image_path']).name
        partials={k:p.stat().st_size for k,folder in locations.items() if (p:=folder/('upload-'+sha+'.part')).is_file()}
        states.append(dict(sha256=sha,name=name,state=state,fields=len(fields),partial_bytes=partials))
    free=shutil.disk_usage(run).free
    result=dict(state='COMPLETE' if all(x['state']=='MEASURED_AND_RELEASED' for x in states) else 'IN_PROGRESS',
                files=states,free_bytes=free,stage=str(stage),remaining_headroom=16*1024**3,ram_cache=ram_cache(run) if ram else None)
    atomic_json(run/'receipts/eight-native-status.json',result)
    return result
if __name__=='__main__':
    import json
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--ingest');p.add_argument('--storage',choices=['NVME','RAM'],default='NVME')
    print(json.dumps(survey(**vars(p.parse_args()))))
