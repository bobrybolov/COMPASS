"""Freeze the standard P16 evidence on the two registered TRAIN of each original project."""
from study_inputs import study_value
import json
import sys
from pathlib import Path
from czi_route import analysis
from czi_route.analysis_xy_qc_jobs import _train_units,train_evidence
from czi_route.analysis_xy_qc_contracts import validate_profile
from czi_route.core import TARGETS,RouteError,atomic_json,file_hash
from czi_route.analysis_xy_qc_contracts import variant
from intake import EARLY,read
from extra_gpu import boundary


def roots():
    datasets={a:Path(read(r/'analysis/ANALYSIS_COMPLETE.json')['analysis_root']) for a,r in EARLY.items()}
    datasets[study_value('margin_train.l16c13')]=Path(study_value('margin_train.l16c30'))
    return datasets


def main(run):
    target_root=run/'margin-evidence'
    target_root.mkdir(exist_ok=True)
    ref=read(run/'check/inputs.json')
    excluded={r['scene'] for r in ref['cases']}
    results=[]
    for a,root in roots().items():
        p=analysis.plan(root)
        for target in TARGETS:
            boundary(run)
            units,selection=_train_units(p,target)
            scenes={u['scene_id'] for u in units}
            assert len(scenes)==2 and not scenes&excluded and selection['kind']=='FROZEN_TRAIN_ROSTER_PROJECT_MASKS'
            out=target_root/a/target;out.mkdir(parents=True,exist_ok=True)
            dst=out/'train-evidence.json'
            profile=out/'profile.json'
            if not profile.exists():
                if dst.exists():raise RuntimeError('Partial profile needs recovery from its signed TRAIN receipt')
                try:
                    train_evidence(root,dst,target=target,boundary=lambda:boundary(run))
                except RouteError as exc:
                    if exc.code!='QC_TRAIN_VARIANT_SUPPORT':raise
                    v=[variant(u) for u in units]
                    results.append(dict(animal=a,target=target,training_scenes=sorted(scenes),state='CANONICAL_PROFILE_UNAVAILABLE',
                        reason=exc.code,variant_differences=[k for k in v[0] if any(x[k]!=v[0][k] for x in v)],
                        train_variants=v,canonical_profile=None))
                    atomic_json(target_root/'train-progress.json',dict(entries=results))
                    continue
            m=validate_profile(read(profile))
            assert m['target']==target and m['project_id']==p['project_id'] and read(dst)['CHECK_arrays_read']==0
            results.append(dict(animal=a,target=target,training_scenes=sorted(scenes),weighted_mode_set=m['compatibility'],
                                profile=str(profile),profile_sha256=file_hash(profile),evidence_sha256=file_hash(dst)))
            atomic_json(target_root/'train-progress.json',dict(state='VERIFIED',entries=results))
            print('TRAIN_MARGIN_PROFILE',a,target,len(m['compatibility']),flush=True)
    atomic_json(target_root/'trained.json',dict(state='VERIFIED' if all('profile' in row for row in results) else 'CANONICAL_PROFILE_INCOMPLETE',entries=results))

if __name__=='__main__':main(Path(sys.argv[1]))
