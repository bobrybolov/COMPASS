"""Explicit engineering phantoms and acquired-volume instance metrics.

No real source/project data or model imports. Unknown support is rejected.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage
from scipy.optimize import linear_sum_assignment

from .core import RouteError
from .training_plan import explicit_normalization


def phantom(seed, *, empty=False):
    rng = np.random.default_rng(seed)
    shape = (13, 32, 32)
    z, y, x = np.indices(shape)
    labels = np.zeros(shape, np.uint32)
    if not empty:
        shift = rng.uniform(-.5, .5, (2, 3))
        for i, (center, radii) in enumerate([((4.7, 9, 9), (2.8, 6.7, 6.7)),
                                             ((8.1, 23, 23), (2.7, 5.8, 5.8))]):
            c = np.asarray(center) + shift[i]
            labels[((z-c[0])/radii[0])**2+((y-c[1])/radii[1])**2+((x-c[2])/radii[2])**2 <= 1] = i+1
    # A bright interior and softer boundary provide a nontrivial threshold task.
    signal = ndimage.gaussian_filter((labels > 0).astype(np.float32), sigma=(.25, .55, .55), mode='nearest')
    W = (200 + 6000*signal + rng.normal(0, 40, shape)).astype(np.float32)
    return {'W': W, 'labels': labels, 'support': np.ones(shape, np.uint8)}


def normalized_core(volume, clip):
    W = volume['W']
    if W.shape != (13, 32, 32) or not volume['support'].all():
        raise RouteError('SYNTHETIC_GRID', 'Ожидается полный синтетический ZYX-контекст 13×32×32.')
    lo, hi = np.percentile(W.astype(np.float64), [1, 99.8], method='linear')
    image = explicit_normalization(W, float(lo), float(hi), clip=clip)
    return image[2:11], {'P1':float(lo), 'P99_8':float(hi), 'quantile_method':'linear_float64',
                         'clip':clip, 'core_source_z':list(range(2,11)),
                         'observed_normalization_source_z':list(range(13)), 'incomplete_halo':False,
                         'normalization_inside_model':False, 'transfer_rule_not_numerical_bounds':True}


def instance_metrics(truth, prediction, support):
    """Whole acquired-core ZYX IoU, maximum-cardinality matching at each threshold.

    AP(t) = TP / (TP+FP+FN), not confidence-ranked detection average precision.
    Cardinality precedes IoU as the assignment objective.
    """
    if (truth.ndim != 3 or min(truth.shape)<1 or prediction.shape != truth.shape or support.shape != truth.shape
            or truth.dtype.kind not in 'ui' or prediction.dtype.kind not in 'ui'
            or np.any(truth < 0) or np.any(prediction < 0)):
        raise RouteError('METRIC_3D_GRID', 'Нужны целые неотрицательные метки на одной acquired ZYX-сетке.')
    if not np.all(support == 1):
        raise RouteError('UNSUPPORTED_SUPPORT_POLICY', 'Unknown support требует отдельного O07; он не считается фоном.')
    gt, gi = np.unique(truth, return_inverse=True)
    pd, pi = np.unique(prediction, return_inverse=True)
    table = np.bincount(gi.ravel()*len(pd)+pi.ravel(), minlength=len(gt)*len(pd)).reshape(len(gt),len(pd))
    gmask, pmask = gt != 0, pd != 0
    intersection = table[gmask][:,pmask].astype(np.float64)
    union = table[gmask].sum(axis=1)[:,None] + table[:,pmask].sum(axis=0)[None,:] - intersection
    iou = np.divide(intersection, union, out=np.zeros_like(intersection), where=union>0)
    n, m = int(gmask.sum()), int(pmask.sum())
    result = {'space':'ACQUIRED_CORE_3D', 'shape_zyx':list(truth.shape), 'positive_instances':n,
              'predicted_instances':m, 'support_voxels':int(support.size),
              'definition':'TP/(TP+FP+FN); whole-volume instance IoU; maximum cardinality then total IoU',
              'state':'VALID_EMPTY' if n+m == 0 else 'SCORED', 'counts':{}}
    for threshold, key in [(.5,'AP50'),(.75,'AP75')]:
        pairs = []
        if n and m:
            eligible = iou >= threshold
            r, c = linear_sum_assignment(eligible*(min(n,m)+1) + iou, maximize=True)
            pairs = [(int(a),int(b)) for a,b in zip(r,c) if eligible[a,b]]
        tp = len(pairs);denominator = n+m-tp
        result[key] = float(tp/denominator) if denominator else None
        result['counts'][key] = {'TP':tp,'FP':m-tp,'FN':n-tp,'denominator':denominator,
                                 'matches':[{'truth_id':int(gt[gmask][a]),'prediction_id':int(pd[pmask][b]),
                                             'IoU':float(iou[a,b])} for a,b in pairs]}
    return result


def select_dose(events, baseline):
    if not events:
        raise RouteError('NO_3D_VALIDATION', 'Нет завершённой пары полной 3D-проверки.')
    for e in events:
        if set(e['folds']) != {'A_to_B','B_to_A'} or e['space'] != 'ACQUIRED_CORE_3D':
            raise RouteError('NO_3D_VALIDATION', 'Нужна полная взаимная acquired-core 3D-проверка.')
        for row in e['folds'].values():
            if row['role'] != 'DEMO_TRAIN' or row['positive_instances'] < 1 or any(
                    row[k] is None or not np.isfinite(row[k]) for k in ('AP50','AP75')):
                raise RouteError('NO_3D_VALIDATION', 'Для выбора дозы нужны две положительные синтетические TRAIN GT.')
    admissible = [e for e in events if all(row[k] >= baseline[row['validation_source']][k]-.02-1e-12
                    for row in e['folds'].values() for k in ('AP50','AP75'))]
    # Final rehearsal must be reachable even on a deliberately poor/negative
    # model. This explicit engineering branch never authorizes scientific C.
    eligible = admissible or events
    best = max(e['score'] for e in eligible)
    chosen = min((e for e in eligible if e['score'] >= best-.005-1e-12),key=lambda e:e['updates'])
    initial = sum(baseline[s]['AP50'] for s in ('SYNTH_A','SYNTH_B'))/2
    gained = bool(admissible and best >= initial+.005-1e-12)
    return {'state':'INNER_GAIN' if gained else 'NO_INNER_GAIN', 'cycle':chosen['cycle'],
            'updates_per_source':chosen['updates'], 'event_id':chosen['id'], 'baseline_AP50':initial,
            'selected_AP50':chosen['score'], 'best_observed_AP50':best,
            'policy':'EARLIEST_WITHIN_0.005_OF_BEST_BOUNDED_SYNTHETIC_ONLY',
            'final_purpose':'ENGINEERING_REHEARSAL', 'scientific_model_C_allowed':False,
            'all_cycles_regressed':not bool(admissible), 'APPLY_used_for_selection':False}
