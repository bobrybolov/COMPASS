"""Nine annotated planes versus acquired extent: GT metrics only on shared nine planes."""
from study_inputs import study_value
import argparse
from collections import Counter
from pathlib import Path
import time
import numpy as np
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route import xy_protocol,xy_volume_profiles,learning_check_metrics as metrics
from czi_route.remote_contracts import digest
from czi_route.server.qualification import code_identity
from czi_route.xy_data import source_manifest
from intake import SOURCE,EARLY,read,checked
from check_prepare import ARCH,npz
from check_run import g0,common_p10
from common_run import boundary


def accept(run,c,t,xy,z,origin,guard):
    ix=[z.index(k) for k in c['core_z']];nine_xy=xy[ix]
    nine,recipe9=g0(nine_xy,dict(source_z=c['core_z'],core_z=c['core_z'],spacing=c['spacing']),run)
    extended,recipefull=g0(xy,dict(source_z=z,core_z=c['core_z'],spacing=c['spacing']),run)
    shared=extended[ix]
    with np.load(checked(run/'check/inputs'/c['case']/'arrays.npz',c['arrays_sha256']),allow_pickle=False) as a:truth=a['GT_'+t];support=a['SUPPORT_'+t]
    assert truth.shape==nine.shape and support.all() and np.array_equal(shared>0,nine>0)
    s9=metrics.evaluate(truth,nine,support,c['spacing'],'CHECK_3D');sf=metrics.evaluate(truth,shared,support,c['spacing'],'CHECK_3D')
    outside=[i for i,k in enumerate(z) if k not in c['core_z']];allids=set(map(int,np.unique(extended)))-{0};coreids=set(map(int,np.unique(shared)))-{0};outids=set(map(int,np.unique(extended[outside])))-{0} if outside else set()
    expected=origin['full_acquired_z'];full=z==expected
    vv=float(np.prod(c['spacing']));pv9=common_p10(nine,c,t,guard);pvfull=common_p10(shared,c,t,guard)
    key=digest(dict(case=c['case'],target=t,source=origin,z=z,recipe=xy_volume_profiles.RECIPE_SHA))
    folder=run/'check-extent/units'/key;folder.mkdir(parents=True,exist_ok=True)
    npz(folder/'masks.npz',XY=xy,G0_nine=nine,G0_extended=extended,source_Z=np.array(z),core_Z=np.array(c['core_z']))
    record=dict(schema='article.check-acquired-extent/1',case=c['case'],animal=c['animal'],target=t,
        state='FULL_ACQUIRED_COMPARISON' if full else 'CONTEXT_COMPARISON_FULL_ACQUIRED_NOT_RUN',
        z=z,core_z=c['core_z'],full_acquired_z=expected,origin=origin,recipe9=recipe9,recipe_extended=recipefull,
        metrics_on_shared_nine=dict(nine=s9,extended=sf),P10_on_shared_nine=dict(nine=pv9,extended=pvfull),
        observed=dict(N_nine=len(set(map(int,np.unique(nine)))-{0}),N_extended=len(allids),N_extended_intersecting_nine=len(coreids),
            N_outside_exclusive=len(outids-coreids),N_outside_with_core_overlap=len(outids&coreids),
            mask_volume_outside_um3=float(np.count_nonzero(extended[outside])*vv) if outside else 0.,
            mask_volume_core_nine_um3=float(np.count_nonzero(nine)*vv),mask_volume_core_extended_um3=float(np.count_nonzero(shared)*vv),
            observed_volume_outside_um3=len(outside)*xy.shape[1]*xy.shape[2]*vv),
        accuracy_outside_nine=None,accuracy_outside_reason='NO_GT_OUTSIDE_NINE_ACQUIRED_ANNOTATED_PLANES',
        full_acquired_metrics_state='OBSERVED' if full else 'NA_FULL_XY_NOT_AVAILABLE',
        masks_sha256=file_hash(folder/'masks.npz'),GT_sha256=c['GT_source_sha256'],CHECK_used_for_selection=False,
        scientific_qualification=False,operator_sha256=file_hash(Path(__file__)))
    atomic_json(folder/'result.json',record);print('EXTENT_ACCEPTED',c['case'],t,len(z),'FULL' if full else 'CONTEXT_ONLY',flush=True);return record


def run_all(run):
    assert code_identity()==SOURCE
    inputs=read(run/'check/inputs.json');guard=read(run/'common-profile-verified.json');index=read(run/'check/existing-xy.json')['rows']
    rows=[];missing=[];future=[]
    young={}
    for animal,root in EARLY.items():
        p,manifest,sources=source_manifest(root/'intake/payload/check/input.json','CHECK')
        for s in sources:
            prep=read(checked(p.parent/s['preparation_manifest']['file'],s['preparation_manifest']['sha256']))
            young[animal,s['scene_key']]=dict(W_path=str(p.parent/s['context_W']['file']),W_sha256=s['context_W']['sha256'],
                observed_z=prep['source_item']['observed_source_z_0based'],preparation_sha256=s['preparation_manifest']['sha256'])
    models={(r['animal'],r['target']):r for r in inputs['local_models']}
    for c in inputs['cases']:
        for t in TARGETS:
            boundary(run);weights=models[c['animal'],t]['sha256']
            if c['animal'] in (study_value('check_extent.l63c31'),study_value('check_extent.l63c42')):
                arm='6w' if c['animal']==study_value('check_extent.l64c41') else '8w';root=ARCH/'forecasts/W'/t/arm/c['case'];marker=root/'result.json';m=read(marker)
                assert m['weights_sha256']==weights and m['source_sha256']==c['CZI_SHA256'] and m['artifact_sha256']==c['W_source_sha256']
                assert m['normalization']==c['normalization']['W_'+t] and read(ARCH/'W-GPU-RUNTIME.json')['profile']==xy_protocol.PROFILE
                with np.load(checked(root/'labels.npz',m['labels_sha256']),allow_pickle=False) as a:xy=a['labels']
                z=m['source_z'];origin=dict(kind='EXACT_ARCHIVED_FULL_ACQUIRED_LOCAL_XY',marker=str(marker),marker_sha256=file_hash(marker),
                    labels_sha256=m['labels_sha256'],weights_sha256=weights,full_acquired_z=z,normalization=m['normalization'])
            else:
                found=[r for r in index if r['case']==c['case'] and r['target']==t];r,=found
                import tifffile
                xy=tifffile.imread(checked(Path(r['labels']),r['labels_sha256']));z=c['source_z'];W=young[c['animal'],c['scene']]
                assert r['weights_sha256']==weights and r['profile_sha256']==digest(xy_protocol.PROFILE)
                origin=dict(kind='EXACT_EXISTING_LOCAL_CONTEXT_XY',full_acquired_z=W['observed_z'],**r)
                request=dict(case=c['case'],animal=c['animal'],target=t,core_z=c['core_z'],context_z=z,full_z=W['observed_z'],spacing=c['spacing'],
                    normalization=c['normalization']['W_'+t],context=r,weights=models[c['animal'],t],CZI_SHA256=c['CZI_SHA256'],**W)
                future.append(request)
                extended=run/'check-extent/full-xy'/c['case']/t/'ready.json'
                if extended.exists():
                    meta=read(extended);assert meta['request_sha256']==digest(request)
                    with np.load(checked(extended.parent/'XY.npz',meta['sha256']),allow_pickle=False) as a:xy=a['XY']
                    z=W['observed_z'];origin=dict(kind='EXTENDED_LOCAL_XY_WITH_EXACT_CONTEXT_REUSE',full_acquired_z=z,**meta)
            assert xy.dtype==np.uint32 and xy.shape==(len(z),study_value('check_extent.l84c61'),study_value('check_extent.l84c65'))
            rows.append(accept(run,c,t,xy,z,origin,guard))
    folder=run/'check-extent';atomic_json(folder/'full-requests.json',dict(schema='article.check-full-acquired-request/1',source=SOURCE,rows=future,
        expected=study_value('check_extent.l87c17'),new_XY_planes=sum(len(set(r['full_z'])-set(r['context_z'])) for r in future),priority='AFTER_ALL_MAIN_CHECK_COMMON_AND_EXTRA',CHECK_used_for_selection=False))
    atomic_json(folder/'report.json',dict(schema='article.check-extent-report/1',expected=study_value('check_extent.l88c90'),computed=len(rows),full_acquired=sum(r['state']=='FULL_ACQUIRED_COMPARISON' for r in rows),
        context_only=sum(r['state']!='FULL_ACQUIRED_COMPARISON' for r in rows),state_counts=dict(Counter(r['state'] for r in rows)),
        GT_coverage='48_SHARED_NINE_PLANE_FIELDS_ONLY_NO_GT_OUTSIDE',rows=rows,utc=time.time(),scientific_qualification=False))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);run_all(p.parse_args().run)
