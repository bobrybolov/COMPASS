"""Versioned six-process RAW/background consumer; original common plan and masks remain frozen."""
from study_inputs import study_value
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import fcntl
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import time

from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route.server.qualification import code_identity
from intake import SOURCE,read,checked
from common_biology import native_for,raw_candidates
from common_extra_measure import field
from common_extra_biology import plan as extra_plan,validate_units,eligibility,SCOPE
from common_fast_parity import verify_sources
from common_run import boundary

RUN=None
PINS=None


def initialize(run,pins):
    global RUN,PINS
    RUN=Path(run);PINS=pins
    assert code_identity()==SOURCE
    for name,sha in pins['operators'].items():checked(RUN/name,sha)
    checked(RUN/'receipts/background-parity.json',pins['owner_parity_sha256'])
    checked(RUN/'receipts/common-fast-parity.json',pins['whole_field_parity_sha256'])
    _,proof=verify_sources(RUN)
    import czi_route.measurement_background as background
    import article_background
    background.measure_background=article_background.measure_background


def paths(job):
    first=job['selected'][TARGETS[0]];folder=Path(job['output_root'])/first['animal'];folder.mkdir(parents=True,exist_ok=True)
    output=folder/(first['scene']+'.json.gz');return output,output.with_suffix('.receipt.json')


def work(job):
    boundary(RUN);out,receipt=paths(job);lockpath=out.with_suffix('.consumer.lock')
    with lockpath.open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        previous=read(receipt) if receipt.exists() else None
        if previous:
            checked(out,previous['sha256']);assert previous['binding']['plan']==job['plan']['id']
            # Preserve complete earlier fields, including their true old operator.
            # This supports subsequent deletion of a delivered native CZI copy.
            if all(previous['binding'].get('native_available',{}).values()):
                return dict(kind=job['kind'],variant=job.get('variant'),animal=previous['animal'],scene=previous['scene'],receipt=previous,reused=True)
        files=raw_candidates(RUN)
        if previous and previous['binding']['program']!=PINS['operators']['common_extra_measure.py']:
            available={t:native_for(r['catalog'],files)[0] is not None for t,r in job['selected'].items()}
            if available==previous['binding']['native_available']:
                return dict(kind=job['kind'],variant=job.get('variant'),animal=previous['animal'],scene=previous['scene'],receipt=previous,reused=True)
            # A newly delivered exact RAW source requires a new measurement. The
            # prior field/receipt remains recoverable; accepted masks are untouched.
            history=RUN/'common-fast/history/prior-pending-native';history.mkdir(parents=True,exist_ok=True)
            shutil.copy2(out,history/(previous['sha256']+'.json.gz'));shutil.copy2(receipt,history/(previous['sha256']+'.receipt.json'))
            receipt.unlink();out.unlink()
        result=field(RUN,job['plan'],job['selected'],files,output_root=Path(job['output_root']),units_root=Path(job['units_root']),
            model_set=job['model_set'],require_plan_id=job['kind']=='COMMON')
        sidecar=dict(schema='article.fast-field-provenance/1',consumer_id=PINS['id'],source=SOURCE,owner_parity_sha256=PINS['owner_parity_sha256'],
            whole_field_parity_sha256=PINS['whole_field_parity_sha256'],actual_background_sources=PINS['background_sources'],operators=PINS['operators'],
            parent_common_plan_id=PINS['common_plan_id'],kind=job['kind'],variant=job.get('variant'),measurement_sha256=result['sha256'],
            producer_units=job.get('unit_proofs'),PID=os.getpid(),no_inference=True,no_mask_changes=True,scientific_qualification=False)
        atomic_json(out.with_suffix('.fast-provenance.json'),sidecar)
        return dict(kind=job['kind'],variant=job.get('variant'),animal=result['animal'],scene=result['scene'],receipt=result,reused=False)


def gather(run,p,ep,admitted):
    groups=defaultdict(dict)
    for r in p['roster']:groups[r['animal'],r['scene']][r['target']]=r
    jobs=[]
    for key,selected in groups.items():
        if all((run/'common/units'/r['key']/'result.json').exists() for r in selected.values()):
            jobs.append(dict(kind='COMMON',plan=dict(id=p['id'],guard_id=p['guard_id']),selected=selected,output_root=str(run/'common/biology'),units_root=str(run/'common/units'),model_set='COMMON_BASE'))
    if ep and admitted:
        groups=defaultdict(dict)
        for r in ep['roster']:groups[r['scene']][r['target']]=r
        for variant in ep['expected_variants']:
            for scene,selected in groups.items():
                if scene not in admitted['eligible']:continue
                proofs=validate_units(run,ep,variant,selected)
                if proofs is None:continue
                vp=dict(id=digest(dict(plan=ep['id'],variant=variant,units=proofs)),guard_id=ep['guard_id'])
                chosen={t:dict(row,key=variant+'/'+row['key']) for t,row in selected.items()}
                jobs.append(dict(kind='EXTRA',variant=variant,plan=vp,selected=chosen,unit_proofs=proofs,
                    output_root=str(run/'extra-biology'/variant),units_root=str(run/'extra-units'),model_set='EXTRA_'+variant))
    return jobs


def execute(run,workers):
    root=run/'common-fast';root.mkdir(exist_ok=True)
    with (root/'writer.lock').open('ab') as writer:
        fcntl.flock(writer,fcntl.LOCK_EX|fcntl.LOCK_NB)
        while not (run/'receipts/common-fast-parity.json').exists():
            boundary(run);atomic_json(root/'progress.json',dict(state='WAIT_WHOLE_FIELD_PARITY',utc=time.time()));time.sleep(15)
        pp=read(run/'receipts/common-fast-parity.json');assert pp['state']=='WHOLE_FIELD_DEEP_EQUALITY_PASSED' and {s['native_shape'] for s in pp['samples']}=={study_value('common_fast_consumer.l106c160'),study_value('common_fast_consumer.l106c164'),study_value('common_fast_consumer.l106c169')}
        owner,proof=verify_sources(run);assert pp['owner_parity_sha256']==file_hash(owner)
        p=read(run/'common/plan.json');assert all(file_hash(run/n)==s for n,s in p['operators'].items())
        pins=dict(schema='article.common-fast-consumer/1',source=SOURCE,common_plan_id=p['id'],workers=workers,
            owner_parity_sha256=file_hash(owner),whole_field_parity_sha256=file_hash(run/'receipts/common-fast-parity.json'),
            background_sources={n:proof['sources'][n] for n in ['article_background.py','article_distances.py']},
            operators={n:file_hash(run/n) for n in ['common_fast_consumer.py','common_extra_measure.py','common_biology.py','common_extra_biology.py']},
            numerical_contract='EXACT_WHOLE_FIELD_PARITY_ON_THREE_NATIVE_PITCHES',preserved_common_plan=True,version='fast-v1')
        pins['id']=digest(pins);atomic_json(root/'operator.json',pins)
        # One measurement writer: only our original slow CPU consumers are replaced.
        for old_unit in ['compass-article-1127-common-biology','compass-article-1127-extra-biology']:
            loaded=subprocess.run(['systemctl','show',old_unit,'-p','LoadState','--value'],capture_output=True,text=True,check=True).stdout.strip()
            if loaded!='not-found':subprocess.run(['systemctl','stop',old_unit],check=True)
            state=subprocess.run(['systemctl','is-active',old_unit],capture_output=True,text=True).stdout.strip()
            assert state not in {'active','activating','deactivating'},'OLD_MEASUREMENT_WRITER_STILL_ACTIVE'
        atomic_json(root/'supersedes.json',dict(slow_units=['compass-article-1127-common-biology','compass-article-1127-extra-biology'],new_operator=pins['id'],utc=time.time(),GPU_units_untouched=True))
        ep=None
        with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('spawn'),initializer=initialize,initargs=(str(run),pins)) as pool:
            while True:
                boundary(run)
                if ep is None and (run/'extra-prepared/roster.json').exists():ep=extra_plan(run)
                admitted=eligibility(run,ep) if ep else None
                jobs=gather(run,p,ep,admitted);results=list(pool.map(work,jobs,chunksize=1))
                common=[r for r in results if r['kind']=='COMMON'];extra=[r for r in results if r['kind']=='EXTRA']
                def progress(values,expected):
                    pending=sum(bool(r['receipt']['native_missing_targets']) or any(state!='OBSERVED' for state in r['receipt']['RAW'].values()) for r in values)
                    return dict(state='COMPLETE' if len(values)==expected and not pending else 'WAITING_NATIVE_RAW' if len(values)==expected else 'PARTIAL',
                        scenes=len(values),expected=expected,pending_native_scenes=pending,utc=time.time(),consumer_id=pins['id'])
                cp=progress(common,study_value('common_fast_consumer.l134c35'));xp=progress(extra,2*len(admitted['eligible']) if admitted else 64)
                if not admitted:xp['state']='WAIT_ELIGIBILITY' if ep else 'WAIT_ROSTER'
                xp.update(eligible_fields=len(admitted['eligible']) if admitted else None,enumerated_fields=study_value('common_fast_consumer.l136c108'),skipped=admitted['skipped'] if admitted else [],eligibility_sha256=admitted['source_sha256'] if admitted else None)
                atomic_json(run/'common/biology-progress.json',dict(cp,plan_id=p['id']))
                atomic_json(run/'extra-biology/progress.json',dict(xp,scope=SCOPE,measured=len(extra),plan_id=ep['id'] if ep else None))
                atomic_json(root/'progress.json',dict(state='COMPLETE' if cp['state']==xp['state']=='COMPLETE' else 'PARTIAL',common=cp,extra=xp,
                    new_fields=sum(not r['reused'] for r in results),reused_fields=sum(r['reused'] for r in results),workers=workers,consumer_id=pins['id'],utc=time.time()))
                if cp['state']==xp['state']=='COMPLETE':return
                time.sleep(20)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--workers',type=int,default=6,choices=range(4,9))
    a=p.parse_args();execute(a.run,a.workers)
