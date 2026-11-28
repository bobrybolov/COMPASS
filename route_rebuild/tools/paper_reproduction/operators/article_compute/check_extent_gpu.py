"""Lowest-priority acquired-Z completion; infer only absent young XY planes after all main work."""
from study_inputs import study_value
import argparse
import os
from pathlib import Path
import subprocess
import signal
import sys
import time
import numpy as np
import tifffile
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route import xy_backend,xy_protocol,xy_volume_input as XV
from czi_route.training_plan import explicit_normalization
from czi_route.server import qualification,resources
from intake import SOURCE,EARLY,read,checked
from check_prepare import npz
from common_run import boundary,stop


def execute(run,slot=None):
    folder=run/'check-extent';folder.mkdir(exist_ok=True);status=folder/'gpu-queue.json'
    while True:
        lease=read(run/'receipts/lease.json');remaining=lease['unix_deadline']-time.time()
        if __import__('common_run').STOP or (run/'PAUSE').exists() or remaining<study_value('check_extent_gpu.l25c80'):
            atomic_json(status,dict(state='DEFERRED_PRIORITY_OR_LEASE_BUDGET',remaining_seconds=remaining,utc=time.time()));return 75
        request=folder/'full-requests.json'
        deps={f'common{s}':read(run/'common'/f'queue-{s}.json') for s in (1,2) if (run/'common'/f'queue-{s}.json').exists()}
        extra=run/'receipts/extra-gpu-complete.json'
        check_done=all((run/'check'/f'queue-{s}.json').exists() and read(run/'check'/f'queue-{s}.json').get('state')=='COMPLETE' for s in (1,2))
        extra_done=extra.exists() and read(extra).get('state')=='COMPLETE'
        idle=[s for s in (1,2) if deps.get(f'common{s}',{}).get('state')=='COMPLETE' and (s==2 or extra_done) and (slot is None or slot==s)]
        ready=check_done and bool(idle) and request.exists()
        atomic_json(status,dict(state='READY_FIRST_IDLE_CARD' if ready else 'WAIT_FIRST_COMPLETED_MAIN_LANE',dependencies=deps,request_ready=request.exists(),remaining_seconds=remaining,eligible_physical_slots=idle,owner_policy='FIRST_IDLE_CARD_120_MISSING_PLANES_BEFORE_COMMON_BALANCED_TAIL',utc=time.time()))
        if ready:slot=idle[0];break
        time.sleep(30)
    assert qualification.code_identity()==SOURCE
    requests=read(request);assert requests['source']==SOURCE and requests['expected']==study_value('check_extent_gpu.l38c87')
    profile=next(p for p in read(EARLY[study_value('check_extent_gpu.l39c39')]/'execution/profiles.json') if p['id']==f'a10-1w-{slot}')
    os.environ.update(CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],CUBLAS_WORKSPACE_CONFIG=':4096:8')
    qualification.require_qualification(EARLY[study_value('check_extent_gpu.l41c46')]/'execution',profile,'CHECK_XY_2D')
    lease,admission=resources.admit(run,profile,'CHECK_XY_2D');backend=None;opened=None;runtime=qualification.runtime_inventory(profile)
    atomic_json(folder/'gpu-runtime.json',dict(profile=profile,runtime=runtime,admission=admission,scope='ONLY_120_PREVIOUSLY_REQUESTED_MISSING_ACQUIRED_Z_FIRST_IDLE_CARD',actual_physical_slot=slot,operator_sha256=file_hash(Path(__file__)),other_common_lane_may_continue=True))
    try:
        for r in sorted(requests['rows'],key=lambda r:(r['animal'],r['target'],r['case'])):
            boundary(run);unit=folder/'full-xy'/r['case']/r['target'];unit.mkdir(parents=True,exist_ok=True);marker=unit/'ready.json';pin=digest(r)
            if marker.exists():
                old=read(marker);assert old['request_sha256']==pin;checked(unit/'XY.npz',old['sha256']);continue
            full=tifffile.imread(checked(Path(r['W_path']),r['W_sha256']));ci=__import__('czi_route.core',fromlist=['TARGETS']).TARGETS.index(r['target'])
            assert full.dtype==np.float32 and full.shape==(3,len(r['full_z']),study_value('check_extent_gpu.l50c78'),study_value('check_extent_gpu.l50c82'))
            limits=r['normalization']['limits'];raw=full[ci];lo,hi=np.percentile(raw[[r['full_z'].index(z) for z in r['context_z']]].astype(np.float64),[1,99.8],method='linear');assert [float(lo),float(hi)]==limits
            image=explicit_normalization(raw,*limits,clip=True);context=r['context'];saved=tifffile.imread(checked(Path(context['image']),context['image_sha256']))
            assert np.array_equal(image[[r['full_z'].index(z) for z in r['context_z']]],saved)
            context_xy=tifffile.imread(checked(Path(context['labels']),context['labels_sha256']));assert context_xy.shape==saved.shape
            weights=r['weights'];want=r['target'],weights['sha256']
            if opened!=want:
                if backend:backend.close()
                backend=xy_backend.FullBackend(Path(read(run/'inputs.json')['base']),run/'check/inference-dataset',r['target'],runtime,profile=profile,boundary=lambda:boundary(run))
                backend.open_weights(checked(Path(weights['path']),weights['sha256']),weights['sha256']);opened=want
            missing=[z for z in r['full_z'] if z not in r['context_z']]
            new=backend.prediction(image[[r['full_z'].index(z) for z in missing]],unit/'planes',dict(request_sha256=pin),source_z=missing,capture_logits=False)
            xy=np.zeros(image.shape,np.uint32)
            for i,z in enumerate(r['full_z']):xy[i]=context_xy[r['context_z'].index(z)] if z in r['context_z'] else new[missing.index(z)]
            npz(unit/'XY.npz',XY=xy)
            atomic_json(marker,dict(request_sha256=pin,sha256=file_hash(unit/'XY.npz'),new_planes=missing,reused_planes=r['context_z'],
                full_model_input_sha256=XV.image_hash(image),weights_sha256=weights['sha256'],inference_profile_sha256=digest(xy_protocol.PROFILE),
                reused_origin=context,new_runtime=runtime,source=SOURCE))
            print('EXTENT_FULL_XY_READY',r['case'],r['target'],len(missing),flush=True)
    finally:
        if backend:backend.close()
        lease.close()
    subprocess.run([sys.executable,'-u','-B',str(run/'check_extent.py'),str(run)],check=True)
    atomic_json(status,dict(state='COMPLETE',utc=time.time(),request_sha256=file_hash(request)))
    return 0

if __name__=='__main__':
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--slot',type=int,choices=[1,2]);a=p.parse_args();sys.exit(execute(a.run,a.slot))
