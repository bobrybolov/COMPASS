"""Collect small F07 evidence from a received training tree and the archived A run."""
import hashlib
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .analysis_contracts import sealed
from .article_intake_io import check, document, member
from .core import TARGETS, atomic_json


def collect(returned, archive, destination, *, live_a=None, boundary=lambda:None, progress=lambda n,total,s:None):
    returned,archive,dest=map(Path,(returned,archive,destination))
    check(not dest.exists() or not any(dest.iterdir()),'use an empty evidence destination')
    dest.mkdir(parents=True,exist_ok=True)
    old=archive/'result' if (archive/'result').is_dir() else archive
    # Old receipts can be kept separately from the complete TRAIN run returned later.
    candidates=(old,archive/'return-stage/run',archive/'run')
    if live_a is not None:
        candidates=(Path(live_a),)
    blobs={}
    def copy(root,src,addr):
        boundary()
        p=member(root,src)
        out=member(dest,addr)
        out.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(p,out)
        return out
    def scan(p,addr,expected=None):
        before=p.stat()
        sha=hashlib.sha256()
        with p.open('rb') as stream:
            while block:=stream.read(4*1024**2):
                boundary()
                sha.update(block)
        after=p.stat()
        check((before.st_size,before.st_mtime_ns,before.st_ino)==(after.st_size,after.st_mtime_ns,after.st_ino)
              and (expected is None or sha.hexdigest()==expected),addr+' changed')
        blobs[addr]=dict(sha256=sha.hexdigest(),bytes=after.st_size)
    for name in ('inputs.json','inputs-ready.json'):
        p=copy(returned,name,name)
        scan(p,name)
    for name in ('TRAIN_COMPLETE.json','plan.json','plan-commit.json','RESUME_A10_PROOF.json','report.json','CHECK_READER_AND_DOSE_AUDIT.json'):
        copy(old,name,'A/'+name)
    copy(archive,'FINAL-READBACK.json','A/FINAL-READBACK.json')
    if (archive/'byte-inventory.json').is_file():
        copy(archive,'byte-inventory.json','A/byte-inventory.json')
    elif (returned/'cumulative-a-byte-inventory.json').is_file():
        copy(returned,'cumulative-a-byte-inventory.json','A/byte-inventory.json')
    if (archive/'return-stage/run/dataset/dataset.json').is_file():
        copy(archive,'return-stage/run/dataset/dataset.json','A/dataset.json')
    else:
        copy(old,'dataset/dataset.json','A/dataset.json')
    count=0
    for t in TARGETS:
        src='targets/'+t+'/'
        for name in ('training-report.json','model-card.json','model-commit.json','inference-profile.json'):
            copy(old,src+name,'A/'+src+name)
        for p in sorted(member(old,src+'checkpoint-history').glob('FINAL-*.json')):
            copy(old,src+'checkpoint-history/'+p.name,'A/'+src+'checkpoint-history/'+p.name)
        card=document(member(old,src+'model-card.json'))
        weight=next((p for root in candidates if (p:=member(root,src+card['file'])).is_file()),None)
        check(live_a is None or weight is not None,'missing requested original A weights')
        if weight is not None:
            scan(weight,'A/'+t+'/model.pt',card['sha256'])
        for b in 'BCD':
            prefix='training/'+b+'/'+t+'/'
            terminal=document(member(returned,prefix+'complete.json'))
            for name in ('complete.json','resume.json','terminal-state.json','plan.json','progress.json'):
                copy(returned,prefix+name,prefix+name)
            for p in sorted(member(returned,prefix+'history').glob('*.json')):
                copy(returned,prefix+'history/'+p.name,prefix+'history/'+p.name)
            for step in terminal['milestones']:
                check(type(step) is int and step>0,'milestone')
                n=prefix+f'model-{step}'
                card=document(copy(returned,n+'.json',n+'.json'))
                scan(member(returned,n+'.pt'),n+'.pt',card['weights_sha256'])
                count+=1
                progress(count,12,b+' · '+t)
    for source in document(member(old,'plan.json'))['sources']:
        obj=source['data']
        ref='pool/'+obj['file']
        pool=next((p for root in candidates if (p:=member(root,ref)).is_file()),None)
        check(live_a is None or pool is not None,'missing requested original TRAIN pool')
        if pool is not None and 'A/'+ref not in blobs:
            scan(pool,'A/'+ref,obj['sha256'])
    atomic_json(dest/'byte-inventory.json',sealed(dict(schema='compass.cumulative-byte-inventory/1',
        method='SHA256_FULL_FILE',host=os.uname().nodename,acquired_utc=datetime.now(timezone.utc).isoformat(),files=blobs)))
    return dest
