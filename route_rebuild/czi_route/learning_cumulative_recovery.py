"""Portable, hash-bound research checkpoint containing all optimizer and RNG state."""
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from .article_intake_io import check,member
from .core import file_hash
from .remote_contracts import read_json


def files(folder,job):
    folder=Path(folder)
    check(read_json(member(folder,'job.json'))==job,'recovery plan')
    status=read_json(member(folder,'cursor.json'))
    step=status['update']
    check(status['job']==job['id'] and type(step) is int and 0<=step<=job['updates']
          and set(status['exposures'])==set(job['animals']) and
          all(type(x) is int and x>=0 for x in status['exposures'].values()) and sum(status['exposures'].values())==step,
          'recovery sample cursor')
    names=['job.json','cursor.json']
    state=status['state_file']
    check((state is not None)==bool(step),'optimizer recovery cursor')
    def verify(row,name):
        p=member(folder,name)
        check(row['file']==name and p.is_file() and file_hash(p)==row['sha256'],'recovery bytes '+name)
        names.append(name)
    if state:
        verify(state,f'state-{step}.pt')
    previous=status.get('previous_state')
    if previous:
        from re import fullmatch
        match=fullmatch(r'state-([1-9][0-9]*)\.pt',previous['file'])
        check(match is not None and int(match[1])<step,'previous optimizer cursor')
        verify(previous,previous['file'])
    check(set(status['releases'])=={str(n) for n in job['milestones'] if n<=step},'recovery milestone set')
    for n,r in status['releases'].items():
        check(r['job']==job['id'] and r['update']==int(n),'recovery milestone')
        verify(r,'weights-'+n+'.pt')
    for p in sorted((folder/'history').glob('*.json')):
        event=read_json(member(folder,'history/'+p.name))
        check(event['job']==job['id'] and 0<event['update']<=step and p.name==str(event['update'])+'.json',
              'checkpoint event')
        names.append('history/'+p.name)
    return status,names


def compatible_prefix(earlier,later):
    check(earlier['job']==later['job'] and earlier['update']<=later['update']
          and all(later['releases'].get(k)==r for k,r in earlier['releases'].items())
          and all(later['exposures'].get(n,-1)>=v for n,v in earlier['exposures'].items()),
          'divergent checkpoint lineage')
    if earlier['update']==later['update']:
        check(earlier['state_file']==later['state_file'] and earlier['exposures']==later['exposures'],
              'conflicting optimizer state at same update')


def restore(source,dest,job):
    src,dest=Path(source),Path(dest)
    checkpoint,names=files(src,job)
    if dest.exists():
        current,_=files(dest,job)
        compatible_prefix(checkpoint,current)
        if checkpoint['update']:
            retained=member(dest,f"history/{checkpoint['update']}.json")
            if retained.exists():
                check(read_json(retained)['sha256']==checkpoint['state_file']['sha256'],'conflicting checkpoint history')
        return current
    dest.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as temp:
        attempt=Path(temp)/'trajectory'
        for n in names:
            target=member(attempt,n)
            target.parent.mkdir(parents=True,exist_ok=True)
            with member(src,n).open('rb') as stream,target.open('xb') as writing:
                shutil.copyfileobj(stream,writing,length=4*1024**2)
                writing.flush()
                os.fsync(writing.fileno())
        files(attempt,job)
        attempt.rename(dest)
    return checkpoint
