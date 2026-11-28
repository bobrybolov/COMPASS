"""Run the frozen two-project CHECK after all pooled weights are independently committed."""
from study_inputs import study_value
from collections import Counter
from hashlib import sha256
from math import isclose
from pathlib import Path
import os
import shutil
import subprocess
import time

import numpy as np

from czi_route import learning_backend, learning_check_metrics, learning_models
from czi_route import xy_volume_graph, xy_volume_input, xy_volume_profiles
from czi_route.core import MODEL_SHA256, TARGETS, atomic_json, file_hash
from czi_route.experiment_check_density import measure_reference
from czi_route.remote_contracts import digest, read_json
from czi_route.server import qualification, resources
from czi_route.training_plan import explicit_normalization

ROOT=Path(__file__).resolve().parent
JOB=ROOT/'run'
OUT=ROOT/'evaluation'
ARCH=Path(study_value('legacy_training/check_rebound.l24c10'))
MANIFEST=ROOT/'check-intake'/'CHECK.json'
TARGET_WEIGHTS=('BASE','LOCAL_ADAPTIVE','POOLED')
PROJ={study_value('legacy_training/check_rebound.l27c6'):study_value('legacy_training/check_rebound.l27c17'),study_value('legacy_training/check_rebound.l27c56'):study_value('legacy_training/check_rebound.l27c65')}
START=time.time()


def verify_path(path,digest_):
    assert file_hash(path)==digest_,path
    return path


def commit_npz(path,**a):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.partial')
    with tmp.open('wb') as f:
        np.savez_compressed(f,**a)
    tmp.replace(path)


def wait_release(expected_check_sha):
    verify_path(MANIFEST,expected_check_sha)
    while not (ROOT/'TRAIN_COMPLETE.json').is_file():
        if (ROOT/'TRAIN_ERROR.json').is_file() or (ROOT/'TRAIN_HELD.json').is_file():
            atomic_json(ROOT/'CHECK_HELD.json',dict(reason='TRAIN_DID_NOT_FINISH'))
            raise RuntimeError('TRAIN has no final commit')
        atomic_json(OUT/'progress.json',dict(stage='WAIT_THREE_TRAINED_MODELS'))
        time.sleep(20)
    plan=read_json(verify_path(JOB/'plan.json',read_json(ROOT/'TRAIN_COMPLETE.json')['plan_sha256']))
    assert plan['CHECK_used_for_selection'] is False and plan['only_gradient_role']=='TRAIN'
    assert read_json(JOB/'dataset/dataset.json')['CHECK_arrays_read']==0
    cards={t:learning_models.accept(JOB/'targets'/t,plan) for t in TARGETS}
    assert all(c['epochs']==study_value('legacy_training/check_rebound.l56c28') and c['updates']==study_value('legacy_training/check_rebound.l56c50') and len(c['source_TRAIN'])==study_value('legacy_training/check_rebound.l56c83') for c in cards.values())
    for i in range(24):
        if not subprocess.check_output(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader']).strip():
            break
        time.sleep(5)
    else:
        raise RuntimeError('GPU stayed busy after training')
    return plan,cards


def pinned_w(row,target):
    w=row['W']
    if w['ready']:
        rc=read_json(Path(w['ready']))
        assert rc['CORE_source_z']==row['core_z'] and rc['W_publication_sha256']==w['W_sha256']
        assert rc['CZI_sha256']==row['source_sha256']
        path=Path(rc['result_path'])
        publication=read_json(path.parent/'publication.json')['manifest']
        assert publication['source_sha256']==row['source_sha256'] and publication['source_z']==row['native_z']
    else:
        path=Path(w['W_path'])
    verify_path(path,w['W_sha256'])
    with np.load(path,allow_pickle=False) as f:
        a=f['W_'+target]
    nz=row['native_z'];core=row['core_z']
    z=[k for k in nz if core[0]-2<=k<=core[-1]+2]
    image=a[[nz.index(k) for k in z]]
    assert a.dtype==np.float32 and a.shape==(len(nz),study_value('legacy_training/check_rebound.l83c53'),study_value('legacy_training/check_rebound.l83c57')) and np.isfinite(a).all()
    lo,hi=np.percentile(image.astype(np.float64),[1,99.8],method='linear')
    binding=dict(limits=[float(lo),float(hi)],percentile=[1.,99.8],source_Z_for_normalization=z)
    return explicit_normalization(image,float(lo),float(hi),clip=True),z,binding


def archived_xy(row,target,arm,normalization):
    weights='BASE' if arm=='BASE' else row['case'].split('-')[0]
    path=ARCH/'forecasts/W'/target/weights/row['case']
    m=read_json(path/'result.json')
    assert m['case']==row['case'] and m['scene']==row['scene'] and m['target']==target and m['weights']==weights
    assert m['source_sha256']==row['source_sha256'] and m['artifact_sha256']==row['W']['W_sha256']
    assert m['core_z']==row['core_z'] and m['spacing']==row['spacing'] and m['input_kind']=='W'
    assert m['normalization']==normalization and (arm!='BASE' or m['weights_sha256']==MODEL_SHA256)
    with np.load(verify_path(path/'labels.npz',m['labels_sha256']),allow_pickle=False) as a:
        labels=a['labels'][[m['source_z'].index(k) for k in normalization['source_Z_for_normalization']]]
    return labels,m['weights_sha256'],file_hash(path/'result.json')


def g0(labels,row,z):
    core=row['core_z']
    geom=xy_volume_input.grid(list(labels.shape),z,row['spacing'],[z.index(k) for k in core])
    chosen=xy_volume_profiles.profile('G0',row['spacing'],environment='REAL')
    p=chosen['parameters']
    no_op=lambda:None
    nodes,index=xy_volume_graph.components(labels,geom)
    edges=xy_volume_graph.candidates(nodes,index,p,no_op)
    fit=xy_volume_graph.pairwise(nodes,edges,p,no_op)
    assert fit['state']=='COMPLETE'
    mask,_=xy_volume_graph.assign(nodes,index,edges,fit)
    np.testing.assert_array_equal(mask>0,labels>0)
    return mask,dict(method='G0',recipe_sha256=xy_volume_profiles.RECIPE_SHA,params=p,
                     edges=len(edges),selected=len(fit['selected']),context_z=z)


def p10(value,support,row,target,guard):
    native=row['reference'][target]['pitch'][::-1]
    return measure_reference(value,support,row['geometry'],native,guard,target)


def score(row,target,arm,xy,z,binding,weights,origin,truth,support,guard):
    key=OUT/'units'/target/arm/row['case']
    manifest=key/'result.json'
    array=key/'masks.npz'
    pin=dict(CZI_SHA256=row['source_sha256'],W_SHA256=row['W']['W_sha256'], GT_SHA256=row['GT_file_sha256'],
             normalization=binding,weights_sha256=weights,GT_acquired_Z=row['core_z'],spacing=row['spacing'],
             assembly='G0_FIXED',assembly_recipe_sha256=xy_volume_profiles.RECIPE_SHA)
    if manifest.is_file():
        d=read_json(manifest)
        assert d['input']==pin
        verify_path(array,d['mask_archive_sha256'])
        return d
    ij=[z.index(k) for k in row['core_z']]
    volume,c=g0(xy,row,z)
    core_volume=volume[ij]
    metric_2d=learning_check_metrics.evaluate(truth,xy[ij],support,row['spacing'],'XY')
    metric_3d=learning_check_metrics.evaluate(truth,core_volume,support,row['spacing'],'CHECK_3D')
    orig=p10(truth,support,row,target,guard)
    compare=p10(core_volume,support,row,target,guard)
    declared=row['reference'][target]['GT']
    assert set(orig['IDs'])==set(declared['IDs'])
    assert isclose(orig['V_P10_um3'], declared['frame']['volume_um3'],rel_tol=1e-9)
    assert isclose(orig['V_P10_um3'],compare['V_P10_um3'],rel_tol=1e-12)
    np.testing.assert_array_equal(core_volume>0,xy[ij]>0)
    commit_npz(array,XY=xy,labels3D=volume,source_Z=np.asarray(z,dtype=int),CORE_source_Z=np.asarray(row['core_z'],dtype=int))
    d=dict(case=row['case'],biological_unit_id=row['animal'],project_id=PROJ[row['animal']],
           scene_id=row['scene'], target=target, variant=arm, source_id=digest(dict(row=row['scene'],
           target=target,GT=declared['GT_sha256'])),
           unit_file=str(manifest.relative_to(OUT)),metric_xy=metric_2d,metric_3d=metric_3d,
           P10=dict(N_GT=orig['N_P10'],N_prediction=compare['N_P10'],signed_count_error=compare['N_P10']-orig['N_P10'],
                    absolute_count_error=abs(compare['N_P10']-orig['N_P10']),V_um3=orig['V_P10_um3'],
                    signed_density_error=(compare['N_P10']-orig['N_P10'])*1e9/orig['V_P10_um3'],
                    GT_IDs=orig['IDs'],prediction_IDs=compare['IDs']),
           input=pin, mask_archive_sha256=file_hash(array), assembly=c, origin=origin)
    atomic_json(manifest,d)
    print('CHECK_ACCEPTED',row['case'],target,arm,
          'XY',metric_2d['AP50'],'3D',metric_3d['AP50'],'P10',compare['N_P10'],orig['N_P10'],flush=True)
    return d


def run(expected_check_sha):
    check=read_json(verify_path(MANIFEST,expected_check_sha))
    assert len(check['rows'])==study_value('legacy_training/check_rebound.l165c31') and Counter(r['animal'] for r in check['rows'])==dict.fromkeys(PROJ,study_value('legacy_training/check_rebound.l165c101'))
    assert check['CHECK_used_for_SELECTION'] is False
    OUT.mkdir(exist_ok=True)
    plan,cards=wait_release(expected_check_sha)
    fit={(r['provenance']['CZI_sha256'],digest(r['provenance']['physical_selector'])) for r in plan['sources']}
    test={(r['source_sha256'],digest(r['selectors'])) for r in check['rows']}
    assert len(fit)==study_value('legacy_training/check_rebound.l171c21') and len(test)==study_value('legacy_training/check_rebound.l171c38') and not fit&test
    terminal=read_json(ROOT/'TRAIN_COMPLETE.json')
    proof_path=verify_path(ROOT/'RESUME_A10_PROOF.json',terminal['rebind_proof_sha256'])
    bound=read_json(verify_path(JOB/'runtime-resumed.json',terminal['rebound_runtime_sha256']))
    evidence=read_json(proof_path)
    assert evidence['state']=='EXACT_A10_REPLAY_PASSED'
    assert evidence['expected_sha256']==evidence['replayed_sha256']
    assert evidence['plan_file_sha256']==terminal['plan_sha256']==file_hash(JOB/'plan.json')
    assert bound['rebind_proof_sha256']==terminal['rebind_proof_sha256']
    assert bound['actual']==evidence['to_runtime']
    assert all(card['runtime']==bound['actual'] for card in cards.values())
    profile=bound['profile']
    assert evidence['to_profile']==profile
    os.environ['CUDA_VISIBLE_DEVICES']=profile['gpu_uuid']
    os.environ['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
    # Actual disk need is below 1 GiB now that both retained training states are settled.
    shared_budget=profile['resources']['FINETUNE_XY_FIXED_100']
    eprofile=dict(profile,id='snc-4train-pooled-check-a10',operations=['CHECK_XY_2D'],
               resources={'CHECK_XY_2D':dict(shared_budget,min_free_disk_bytes=4*1024**3)})
    lease,rb=resources.admit(ROOT,eprofile,'CHECK_XY_2D')
    items=[]
    with lease:
        runtime=qualification.runtime_inventory(eprofile)
        if runtime!=bound['actual']:
            raise RuntimeError('CHECK must use the qualified recovered training runtime')
        atomic_json(OUT/'runtime.json',dict(actual=runtime,profile=eprofile,admission=rb,
                    rebind_proof_sha256=terminal['rebind_proof_sha256']))
        for target in TARGETS:
            base=JOB/'pool'/plan['initializations'][target][0]['weights']['file']
            backend=learning_backend.FullBackend(base,MODEL_SHA256,JOB/'pool',JOB/'dataset',target,'XY',runtime,
                        execution_profile=eprofile,recipe=plan['recipe'])
            try:
                card=cards[target]
                backend.open_weights(JOB/'targets'/target/card['file'],card['sha256'])
                for row in check['rows']:
                    if (ROOT/'PAUSE').is_file():
                        raise RuntimeError('Operator pause')
                    image,z,normalization=pinned_w(row,target)
                    truthfile=verify_path(ROOT/'check-intake'/row['GT_file'],row['GT_file_sha256'])
                    with np.load(truthfile,allow_pickle=False) as known:
                        gt,support=known[target],known['valid_'+target]
                    assert gt.dtype==np.uint32 and (support == 1).all()
                    for arm in TARGET_WEIGHTS:
                        atomic_json(OUT/'progress.json',dict(stage='CHECK',target=target,case=row['case'],
                                    variant=arm,done=len(items),total=72,time=time.time()))
                        if arm=='POOLED':
                            p=OUT/'forecasts'/target/row['case']
                            labels=backend.prediction(image,p,row['scene'],source_z=z,capture_logits=True)
                            h=card['sha256'];source=card['plan_sha256']
                        else:
                            labels,h,source=archived_xy(row,target,arm,normalization)
                        assert labels.shape==image.shape and labels.dtype==np.uint32
                        result=score(row,target,arm,labels,z,normalization,h,source,gt,support,check['P10'])
                        items.append(result)
            finally:backend.close()
    assert len(items)==study_value('legacy_training/check_rebound.l226c23')
    roster=[{k:o[k] for k in ('project_id','scene_id','target','variant','biological_unit_id')} for o in items]
    summaries={}
    for b,which in (('XY','metric_xy'),('3D','metric_3d')):
        summaries[b]=learning_check_metrics.summarize([dict(o,metrics=o[which]) for o in items],roster)
        assert all(m['full_mean'] is not None for s in summaries[b]['groups'] for m in s['metrics'].values())
    output=dict(status='VERIFIED_COMPLETED_CHECK',scope='8 HELD-OUT FIELDS IN THE TWO TRAINING ANIMALS',
                scientific_qualification=False, train_plan_sha256=file_hash(JOB/'plan.json'),
                check_intake_sha256=expected_check_sha,comparable_weights_only=True,
                rebind_proof_sha256=terminal['rebind_proof_sha256'],
                frozen_XY=card['inference_profile_sha256'],frozen_assembly='G0 / SAME_FOR_ALL_ARMS',
                biological_units=2,check_fields=study_value('legacy_training/check_rebound.l237c48'),gradient_train=4,source_intersection=[],
                comparison_arms_used=TARGET_WEIGHTS, total_completed_units=len(items),summaries=summaries,
                metrics_scope='ARCHIVED MANUAL ANNOTATION, INCLUDING ARCHIVAL 3D IDENTITIES',
                rows=items, finished_runtime_seconds=time.time()-START)
    atomic_json(OUT/'report.json',output)
    atomic_json(ROOT/'CHECK_COMPLETE.json',dict(report_sha256=file_hash(OUT/'report.json'),units=len(items),
                gradient_train=4,independent_check=8,systems_scientific_qualification=False))
    print('CHECK_COMPLETE',len(items),flush=True)


if __name__=='__main__':
    from sys import argv
    try:
        run(argv[1])
    except BaseException as e:
        atomic_json(ROOT/'CHECK_ERROR.json',dict(kind=type(e).__name__,error=str(e),time=time.time()))
        raise
