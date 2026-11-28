"""Publish checksum-verified common coverage with explicit missing fields."""
from study_inputs import study_value
import argparse
from collections import Counter
import csv
import fcntl
import io
from pathlib import Path
import os
import time
from czi_route.core import atomic_json,file_hash
from intake import read,checked


def _publish(run):
    plan=read(run/'common/plan.json');rows=[];origins=Counter();count=0;logits=Counter()
    for row in plan['roster']:
        root=run/'common/units'/row['key'];p=root/'result.json';result=read(p) if p.exists() else None
        out={k:row[k] for k in ('animal','scene','target','key')};out.update(state='NOT_RUN',reason='WAIT_DEPENDENCY_OR_INPUT',foreground_voxels=None,origin=None,logit_state=None)
        if result:
            assert result['plan_id']==plan['id'] and result['key']==row['key']
            checked(root/'masks.npz',result['masks_sha256']);s=read(checked(root/'logit-statistics.json',result['logit_statistics_sha256']))
            origins[result['origin']['kind']]+=1;logits[s['state']]+=1;count+=1
            out.update(state='COMPLETE',reason=None,foreground_voxels=result['foreground_voxels'],origin=result['origin']['kind'],logit_state=s['state'])
        rows.append(out)
    bio=[]
    for p in sorted((run/'common/biology').glob('*/*.receipt.json')):
        r=read(p);checked(p.with_name(p.name.replace('.receipt.json','.gz')),r['sha256']);bio.append(r)
    folder=run/'common';buf=io.StringIO();w=csv.DictWriter(buf,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    temp=folder/'fields.csv.partial';temp.write_text(buf.getvalue());os.replace(temp,folder/'fields.csv')
    report=dict(schema='article.common-base-report/1',plan_id=plan['id'],state='COMPLETE' if count==study_value('common_publish.l30c100') else 'PARTIAL',expected=study_value('common_publish.l30c129'),
        completed=count,missing=study_value('common_publish.l31c32')-count,scenes_expected=study_value('common_publish.l31c59'),biology_scenes=len(bio),origins=dict(origins),logit_fields=dict(logits),
        raw_channels=dict(Counter(state for r in bio for state in r['RAW'].values())),utc=time.time(),
        scientific_qualification=False,P05_uniformity='NOT_ASSERTED_ARCHIVED_PER_ANIMAL_PREPARATIONS_RETAINED',
        fluorescence_comparability='NOT_CALIBRATED_NATIVE_RAW_ADU',LOW_MARGIN='OBSERVED_ONLY_WHEN_BOUND_PER_ID_LOGIT_STATISTICS_EXIST')
    atomic_json(folder/'report.json',report);atomic_json(folder/'report-commit.json',dict(files={p.name:file_hash(p) for p in [folder/'fields.csv',folder/'report.json']}))
    print(report,flush=True)

def publish(run):
    with (run/'common/publish.lock').open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX);return _publish(run)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);publish(p.parse_args().run)
