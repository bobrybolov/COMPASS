"""TRAIN acquired-core metrics, with explicit overlap-only split/merge candidates."""
import numpy as np
from .synthetic_3d import instance_metrics

def evaluate(truth,prediction,support):
    result=instance_metrics(truth,prediction,support)
    for key,row in result['counts'].items():
        tp,fp,fn=(row[k] for k in ('TP','FP','FN'))
        row.update(precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None)
    gt,pd=np.unique(truth),np.unique(prediction);n=result['positive_instances'];m=result['predicted_instances']
    pairs=np.unique(np.stack([truth.ravel(),prediction.ravel()],axis=1),axis=0)
    pairs=pairs[(pairs[:,0]>0)&(pairs[:,1]>0)]
    result.update(count_error=m-n,absolute_count_error=abs(m-n),relative_count_error=(m-n)/n if n else None,
        split_candidates=[int(g) for g in gt if g and np.count_nonzero(pairs[:,0]==g)>1],
        merge_candidates=[int(p) for p in pd if p and np.count_nonzero(pairs[:,1]==p)>1],
        split_merge_definition='ANY_POSITIVE_VOXEL_OVERLAP_CANDIDATES_NOT_BIOLOGICAL_CLASSIFICATION')
    return result
