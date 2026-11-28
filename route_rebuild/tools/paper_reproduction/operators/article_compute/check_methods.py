"""Read back all twelve TRAIN choices and 48 local CHECK profile bindings; recompute one 3D-ID example."""
from study_inputs import study_value
import argparse
import csv
from pathlib import Path
import numpy as np
import tifffile
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route import learning_check_metrics as metrics
from intake import EARLY,read,checked

ROOTS={**{a:r/('one-week' if a==study_value('check_methods.l12c32') else 'four-week')/'z-frozen' for a,r in EARLY.items()},
       study_value('check_methods.l13c7'):Path(study_value('check_methods.l13c23')),
       study_value('check_methods.l14c7'):Path(study_value('check_methods.l14c21'))}


def main(run):
    native_path=run/'check-methods-native.csv';native=[r for r in csv.DictReader(native_path.open()) if r['arm']=='LOCAL' and r['metric']=='AP50'];assert len(native)==study_value('check_methods.l18c167')
    choices=[];fields=[]
    for animal,root in ROOTS.items():
        p=root/'selected-set.json';s=read(p);assert s['state']=='FROZEN' and s['CHECK_used'] is False and len(s['sources'])==2
        commit=root/'selected-set-commit.json'
        if commit.exists():assert read(commit)['sha256']==file_hash(p)
        for t in TARGETS:
            choice=s['selected'][t];pp=checked(root/choice['profile_file'],choice['profile_sha256']);profile=read(pp)
            selection=checked(root/choice['selection_file'],choice['selection_sha256']);decision=read(selection)
            assert profile['method']==choice['method']==decision['decision']['winner'] and decision['CHECK_used'] is False
            assert len(decision['binding']['sources'])==2 and profile['calibration']['CHECK_used'] is False
            rows=[r for r in native if r['animal']==animal and r['target']==t];assert len(rows)==study_value('check_methods.l29c97')
            profiledigest=digest(profile)
            matches=[]
            for r in rows:
                matched=r['method']==choice['method'] and r['profile_sha256']==profiledigest
                assert matched,'CHECK profile differs from frozen TRAIN selection'
                record=dict(animal=animal,target=t,scene=r['scene_id'],method=r['method'],AP50=float(r['value']),
                    N_GT=int(r['N_GT']),N_pred=int(r['N_pred']),split_candidates=int(r['N_split_GT']),merge_candidates=int(r['N_merge_pred']),
                    CHECK_profile_digest=r['profile_sha256'],frozen_profile_file_sha256=choice['profile_sha256'],profile_binding='VERIFIED_EXACT_CONTENT_DIGEST',
                    weights_sha256=r['model_sha256'] or None,weights_reason=None if r['model_sha256'] else 'LEGACY_CHECK_EXPORT_DID_NOT_COMMIT_MODEL_HASH',
                    GT_identity=r['GT_identity'],source=r['source'],source_line=r['source_line'])
                fields.append(record);matches.append(matched)
            choices.append(dict(animal=animal,target=t,method=choice['method'],TRAIN_sources=s['sources'],TRAIN_mean_AP50=choice['mean_AP50'],
                selected_set=str(p),selected_set_sha256=file_hash(p),profile_file=str(pp),profile_file_sha256=file_hash(pp),profile_content_digest=profiledigest,
                selection_file=str(selection),selection_sha256=file_hash(selection),CHECK_fields_verified=sum(matches),CHECK_used_for_selection=False))
    # Same source/scene/channel and original persistent 3D IDs, not per-slice relabeling.
    inputs=read(run/'check/inputs.json');c=next(r for r in inputs['cases'] if r['animal']==study_value('check_methods.l45c91'));t='DAPI_nucleus'
    expected=next(r for r in native if r['animal']==c['animal'] and r['scene_id']==c['scene'] and r['target']==t)
    candidates=[]
    for p in (EARLY[study_value('check_methods.l48c20')]/'analysis/check/units').glob('*/unit.json'):
        u=read(p)
        if u['scene_id']==c['scene'] and u['target']==t and u['mode']!='BASE':candidates.append((p,u))
    pointer,u=next((p,u) for p,u in candidates if u['files']['profile.json']==next(r['profile_file_sha256'] for r in choices if r['animal']==c['animal'] and r['target']==t))
    prediction=tifffile.imread(checked(pointer.parent/'labels_core.ome.tif',u['files']['labels_core.ome.tif']))
    with np.load(checked(run/'check/inputs'/c['case']/'arrays.npz',c['arrays_sha256']),allow_pickle=False) as a:truth=a['GT_'+t];support=a['SUPPORT_'+t]
    assert prediction.shape==truth.shape==support.shape and prediction.dtype==truth.dtype==np.uint32
    actual=metrics.evaluate(truth,prediction,support,c['spacing'],'CHECK_3D')
    checks={k:actual[k]==int(expected[col]) for k,col in [('N_GT','N_GT'),('N_pred','N_pred'),('split_candidates','N_split_GT'),('merge_candidates','N_merge_pred')]}
    for k in ('TP','FP','FN'):checks[k]=actual['metrics']['AP50'][k]==int(expected[k])
    ids=[int(n) for n in np.unique(truth) if n];persistent={str(n):int(sum(np.any(plane==n) for plane in truth)) for n in ids}
    assert any(n>1 for n in persistent.values()) and all(checks.values())
    example=dict(state='REAL_3D_ID_SPLIT_MERGE_PROFILE_RECOMPUTATION_PASSED',case=c['case'],target=t,
        source_unit=str(pointer),source_unit_sha256=file_hash(pointer),GT_source_sha256=c['GT_source_sha256'],truth_unique_3D_IDs=len(ids),
        GT_ID_occupied_plane_counts=persistent,profile_sha256=u['files']['profile.json'],method=u['method'],mode=u['mode'],checks=checks,
        recomputed=actual,ground_truth_scope='NINE_ANNOTATED_ACQUIRED_PLANES_ONLY')
    out=run/'check-methods';out.mkdir(exist_ok=True)
    report=dict(schema='article.frozen-method-coverage/1',TRAIN_choices=len(choices),expected_TRAIN_choices=study_value('check_methods.l65c108'),CHECK_profile_matches=len(fields),expected_CHECK_fields=study_value('check_methods.l65c167'),
        local_methods={a:{t:next(r['method'] for r in choices if r['animal']==a and r['target']==t) for t in TARGETS} for a in ROOTS},
        choices=choices,fields=fields,example=example,native_table_sha256=file_hash(native_path),scientific_qualification=False)
    atomic_json(out/'report.json',report);print('FROZEN_METHOD_COVERAGE',len(choices),len(fields),'REAL_3D_EXAMPLE_PASS',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);main(p.parse_args().run)
