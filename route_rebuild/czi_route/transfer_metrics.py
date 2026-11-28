"""P14/0.7 full-valid acquired 3D metrics for the versioned T54 SYN adapter.

Legacy training scores are deliberately unchanged. Background is included in
VI; empty GT has no positive-object per-stack AP, while FP enters micro AP.
"""
from __future__ import annotations

import math
import hashlib
import numpy as np
from scipy.optimize import linear_sum_assignment
from .core import RouteError

def array_hash(value):
    a=np.ascontiguousarray(value)
    return hashlib.sha256(str((a.shape,str(a.dtype))).encode()+a.tobytes()).hexdigest()


def matching(iou, threshold):
    iou=np.asarray(iou,dtype=np.float64)
    if iou.ndim!=2 or not np.isfinite(iou).all() or np.any((iou<0)|(iou>1)):
        raise RouteError('TRANSFER_IOU','Некорректная таблица IoU.')
    if not iou.size:return []
    eligible=iou>=threshold
    # Ineligible overlaps must not influence the secondary matched-IoU goal.
    weights=eligible*(min(iou.shape)+1)+np.where(eligible,iou,0.)
    rows,cols=linear_sum_assignment(weights,maximize=True)
    return [(int(a),int(b)) for a,b in zip(rows,cols) if eligible[a,b]]


def volume_metrics(truth,prediction,support,spacing_zyx_um=(2.,1.,1.)):
    truth,prediction,support=map(np.asarray,(truth,prediction,support))
    spacing=np.asarray(spacing_zyx_um,dtype=np.float64)
    if (truth.ndim!=3 or min(truth.shape)<1 or prediction.shape!=truth.shape or support.shape!=truth.shape
            or truth.dtype.kind not in 'ui' or prediction.dtype.kind not in 'ui'
            or np.any(truth<0) or np.any(prediction<0)
            or spacing.shape!=(3,) or not np.isfinite(spacing).all() or np.any(spacing<=0)):
        raise RouteError('TRANSFER_GRID','Нужны целые метки на одной acquired ZYX-сетке с физическим шагом.')
    if not np.all(support==1):
        raise RouteError('TRANSFER_SUPPORT_UNSUPPORTED','Unknown support не является фоном; O07 не квалифицирован.')
    gt,gi=np.unique(truth,return_inverse=True);pd,pi=np.unique(prediction,return_inverse=True)
    table=np.bincount(gi.ravel()*len(pd)+pi.ravel(),minlength=len(gt)*len(pd)).reshape(len(gt),len(pd))
    gm,pm=gt!=0,pd!=0;gids,pids=gt[gm],pd[pm]
    gvol,pvol=table.sum(1)[gm],table.sum(0)[pm]
    overlap=table[gm][:,pm].astype(np.float64)
    union=gvol[:,None]+pvol[None,:]-overlap
    iou=np.divide(overlap,union,out=np.zeros_like(overlap),where=union>0)
    ng,npred=len(gids),len(pids);physical=float(support.size*np.prod(spacing))
    result=dict(schema='czi-route.transfer-volume-metrics/1',shape_zyx=list(truth.shape),
        spacing_zyx_um=spacing.tolist(),support_voxels=int(support.size),core_volume_um3=physical,
        N_GT=ng,N_pred=npred,count_error=npred-ng,absolute_count_error=abs(npred-ng),
        state='VALID_EMPTY' if ng+npred==0 else 'NEGATIVE_GT' if ng==0 else 'SCORED',metrics={})
    for key,t in [('AP50',.5),('AP75',.75)]:
        pairs=matching(iou,t);tp=len(pairs);fp=npred-tp;fn=ng-tp;den=tp+fp+fn
        reason='GT_EMPTY_POSITIVE_AP_UNDEFINED' if not ng else None
        result['metrics'][key]=dict(value=tp/den if ng and den else None,reason=reason,
            TP=tp,FP=fp,FN=fn,denominator=den,precision=tp/(tp+fp) if tp+fp else None,
            recall=tp/(tp+fn) if tp+fn else None,
            median_matched_IoU=float(np.median([iou[a,b] for a,b in pairs])) if pairs else None,
            matches=[dict(GT_id=int(gids[a]),prediction_id=int(pids[b]),IoU=float(iou[a,b])) for a,b in pairs],
            FP_per_core_um3=fp/physical)
    minimum=np.minimum(gvol[:,None],pvol[None,:])
    edge=np.divide(overlap,minimum,out=np.zeros_like(overlap),where=minimum>0)>=.2
    dg,dp=edge.sum(1),edge.sum(0);split=int((dg>1).sum());merge=int((dp>1).sum())
    edges=[dict(GT_id=int(gids[a]),prediction_id=int(pids[b]),intersection_voxels=int(overlap[a,b]),
        GT_voxels=int(gvol[a]),prediction_voxels=int(pvol[b])) for a,b in zip(*np.nonzero(edge))]
    events=[];seen=set()
    for start in [('g',i) for i in range(ng)]:
        if start in seen:continue
        pending=[start];nodes=set()
        while pending:
            node=pending.pop()
            if node in nodes:continue
            nodes.add(node);kind,i=node
            pending.extend([('p',int(j)) for j in np.flatnonzero(edge[i])] if kind=='g' else
                           [('g',int(j)) for j in np.flatnonzero(edge[:,i])])
        seen.update(nodes);gs=[i for k,i in nodes if k=='g'];ps=[i for k,i in nodes if k=='p']
        s=any(dg[i]>1 for i in gs);m=any(dp[i]>1 for i in ps)
        if s or m:events.append(dict(type='MIXED' if s and m else 'SPLIT' if s else 'MERGE',
            GT_ids=sorted(int(gids[i]) for i in gs),prediction_ids=sorted(int(pids[i]) for i in ps)))
    probability=table.astype(np.float64)/table.sum();pr=probability.sum(1);pc=probability.sum(0)
    rr,cc=np.nonzero(probability);q=probability[rr,cc]
    result['topology']=dict(edge_threshold=.2,edges=edges,events=events,N_split_GT=split,N_merge_pred=merge,
        S_excess=int(np.maximum(dg-1,0).sum()),M_excess=int(np.maximum(dp-1,0).sum()),
        split_fraction=split/ng if ng else None,merge_fraction_pred=merge/npred if npred else None,
        merge_per100_GT=100*merge/ng if ng else None,
        VI_split_bits=float(-np.sum(q*np.log2(q/pr[rr]))),VI_merge_bits=float(-np.sum(q*np.log2(q/pc[cc]))),
        GT_background_fraction=float(probability[gt==0].sum()),prediction_background_fraction=float(probability[:,pd==0].sum()))
    return result


def aggregate_sources(rows,expected_sources):
    expected=list(expected_sources)
    if len(expected)!=len(set(expected)) or len({r['source_id'] for r in rows})!=len(rows) or set(r['source_id'] for r in rows)-set(expected):
        raise RouteError('TRANSFER_SOURCE_COVERAGE','Повторный либо посторонний источник оценки.')
    complete=set(r['source_id'] for r in rows)==set(expected) and bool(expected) and all(r['state']=='COMPLETE' for r in rows)
    out=dict(expected_sources=len(expected),numeric_sources=sum(r['state']=='COMPLETE' for r in rows),metrics={})
    for key in ('AP50','AP75'):
        counts={n:sum(r['metrics']['metrics'][key][n] for r in rows if r['state']=='COMPLETE') for n in ('TP','FP','FN')}
        den=sum(counts.values());reason=None if complete and den else 'EMPTY_DENOMINATOR' if complete else 'INCOMPLETE_SOURCE_COVERAGE'
        positives=[r['metrics']['metrics'][key]['value'] for r in rows if r['state']=='COMPLETE' and r['metrics']['N_GT']>0]
        out['metrics'][key]=dict(value=counts['TP']/den if complete and den else None,reason=reason,
            counts=counts if complete else None,available_counts=counts,positive_stack_macro=math.fsum(positives)/len(positives) if positives else None,
            positive_stack_numeric=len(positives),total_stacks=len(expected))
    return out


def paired_summary(rows,expected_count):
    values=[r['delta'] for r in rows if r.get('delta') is not None]
    subset=None if not values else dict(mean=math.fsum(values)/len(values),median=float(np.median(values)),
        minimum=min(values),maximum=max(values),positive=sum(v>0 for v in values),zero=sum(v==0 for v in values),negative=sum(v<0 for v in values))
    return dict(full_design=subset if len(values)==expected_count and expected_count else None,
        available_subset=subset,expected_projects=expected_count,numeric_projects=len(values),
        biological_n_added=0,uncertainty_intervals=None,reason=None if len(values)==expected_count else 'INCOMPLETE_EXPECTED_PROJECT_COVERAGE')
