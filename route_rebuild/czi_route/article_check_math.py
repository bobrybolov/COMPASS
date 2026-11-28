"""Paired CHECK measurements from a frozen prediction roster. Volumes are in µm³."""
from collections import defaultdict
from math import fsum, isclose, isfinite

from .article_intake_io import check
from .core import identity

SPACES = ('XY', '3D')
THRESHOLDS = (50, 75)
EFFECTS = ('INPUT_BASE', 'INPUT_LOCAL', 'WEIGHTS_RAW', 'WEIGHTS_W', 'INTERACTION')
ENDPOINTS = ('P10_DELTA', 'P10_MAE', 'P10_DENSITY', 'P10_ABS_DENSITY', 'P10_ABS_TOTAL',
             'COUNT_DELTA', 'COUNT_MAE', 'CORE_DENSITY', 'SPLITS', 'MERGES')


def count(value):
    check(type(value) is int and value >= 0, 'nonnegative integer count')
    return value


def close(a, b):
    return a is None and b is None or (type(a) in (int, float) and type(b) in (int, float)
                                       and isfinite(a) and isfinite(b) and isclose(a, b, rel_tol=1e-9, abs_tol=1e-10))


def ratio(n, d):
    return n / d if d else None


def density(delta, volume):
    return ratio(1e9 * delta, volume)


def matching(tp, fp, fn):
    tp, fp, fn = (count(v) for v in (tp, fp, fn))
    return dict(TP=tp, FP=fp, FN=fn, AP=ratio(tp, tp+fp+fn),
                reason=None if tp+fp+fn else 'UNDEFINED_AP_EMPTY_GT_AND_PREDICTION')


def endpoints(gt, pred, volume):
    for n in (gt, pred):
        count(n)
    check(type(volume) in (int, float) and isfinite(volume) and volume >= 0
          and (volume > 0 or gt == pred == 0), 'physical counting support')
    delta = pred - gt
    return dict(gt=gt, pred=pred, volume=volume, delta=delta, absolute=abs(delta),
                density=density(delta, volume),density_reason=None if volume else 'ZERO_P10_VOLUME')


def project(rows, expected):
    """Micro, arithmetic field mean and physical ratios on the exact same list of fields."""
    result = dict(fields=len(rows), expected=expected, complete=len(rows)==expected and expected>0)
    if not rows:
        return dict(result, metrics={}, counts={}, field_ids=[], state='WAIT_MATCHED_CHECK')
    check(len({r['case'] for r in rows}) == len(rows), 'duplicate CHECK field')
    metrics, counts = {}, {}
    for space in SPACES:
        key = space + '_'
        levels = [r['spaces'][space] for r in rows]
        for threshold in THRESHOLDS:
            name = 'AP'+str(threshold)
            obs = [l[name] for l in levels]
            total = matching(*(sum(o[k] for o in obs) for k in ('TP','FP','FN')))
            with_ap = [o['AP'] for o in obs if o['AP'] is not None]
            counts[key+name] = dict(total, defined_fields=len(with_ap))
            metrics[key+name] = total['AP']
            metrics[key+name+'_MACRO'] = ratio(fsum(with_ap), len(with_ap))
        metrics[key+'COUNT_DELTA'] = sum(l['pred']-l['gt'] for l in levels)
        metrics[key+'COUNT_ABS_TOTAL'] = abs(metrics[key+'COUNT_DELTA'])
        metrics[key+'COUNT_MAE'] = fsum(abs(l['pred']-l['gt']) for l in levels)/len(levels)
        metrics[key+'SPLITS'] = sum(l['splits'] for l in levels)
        metrics[key+'MERGES'] = sum(l['merges'] for l in levels)
        metrics[key+'CORE_DENSITY'] = (density(metrics[key+'COUNT_DELTA'],fsum(r['core_volume'] for r in rows))
                                       if space=='3D' else None)
    points = [r['p10'] for r in rows]
    n_gt, n_pred = (sum(p[k] for p in points) for k in ('gt','pred'))
    volume = fsum(p['volume'] for p in points)
    errors = [p['delta'] for p in points]
    absolute_densities = [abs(p['density']) for p in points if p['density'] is not None]
    metrics.update(P10_DELTA=n_pred-n_gt, P10_MAE=fsum(map(abs,errors))/len(errors),
                   P10_ABS_TOTAL=abs(n_pred-n_gt), P10_DENSITY=density(n_pred-n_gt,volume),
                   P10_ABS_DENSITY=ratio(fsum(absolute_densities),len(absolute_densities)))
    return dict(result, metrics=metrics, counts=counts, gt=n_gt,pred=n_pred,volume=volume,
                field_ids=[r['case'] for r in rows],state='OBSERVED' if result['complete'] else 'PARTIAL')


def value(summary, metric, space='3D'):
    key = metric if metric.startswith('P10_') else space+'_'+metric
    return summary.get('metrics',{}).get(key)


def physical_id(row):
    """Logical names and donor labels do not multiply identical physical predictions."""
    return identity({k:row[k] for k in ('case','target','image','weights','assembly','prediction_sha256')})


def pairs(rows):
    index = {(r['input'],r['model']):r for r in rows}
    check(len(index)==len(rows), 'duplicate factorial arm')
    if not rows:
        return None
    base = rows[0]
    if len({(r['animal'],r['case'],r['target'],r['binding'],r['assembly']) for r in rows})!=1:
        return None
    local = 'LOCAL_'+base['animal']
    order = (('RAW','BASE'),('W','BASE'),('RAW',local),('W',local))
    if not all(k in index for k in order):
        return None
    quartet = [index[k] for k in order]
    br,bw,lr,lw = quartet
    if not (br['weights']==bw['weights'] and lr['weights']==lw['weights']
            and br['image']==lr['image'] and bw['image']==lw['image']):
        return None
    return quartet


def factorial(groups, expected):
    """Aggregate only complete quartets. Keep missing fields and zero-denominator AP explicit."""
    quartets = [q for rows in groups if (q:=pairs(rows)) is not None]
    arms = [project([q[i] for q in quartets],expected) for i in range(4)]
    effect = {}
    for metric in arms[0]['metrics']:
        br,bw,lr,lw = [a['metrics'][metric] for a in arms]
        def diff(a,b):
            return None if a is None or b is None else a-b
        effect[metric]=dict(zip(EFFECTS,(diff(bw,br),diff(lw,lr),diff(lr,br),diff(lw,bw),
                                          diff(diff(lw,bw),diff(lr,br)))))
    return dict(fields=len(quartets),expected=expected,complete=len(quartets)==expected and expected>0,
                cases=[q[0]['case'] for q in quartets],arms=arms,effects=effect)


def comparisons(cells, cases, animals, targets):
    by_case = defaultdict(list)
    by_arm = defaultdict(list)
    for r in cells:
        if r['state']!='COMPLETE':
            continue
        by_arm[r['animal'],r['target'],r['input'],r['model']].append(r)
        if r['model'] in ('BASE','LOCAL_'+r['animal']):
            by_case[r['case'],r['target']].append(r)
    result, transfers, per_field = [], [], []
    for a in animals:
        ids = [case for case,meta in cases.items() if meta['animal']==a]
        for t in targets:
            for case in ids:
                result_field=factorial([by_case[case,t]],1)
                per_field.append(dict(animal=a,case=case,target=t,**result_field))
            result.append(dict(animal=a,target=t,**factorial([by_case[c,t] for c in ids],len(ids))))
            for donor in ('BASE',*animals):
                model = 'BASE' if donor=='BASE' else 'LOCAL_'+donor
                chosen = by_arm[a,t,'W',model]
                transfers.append(dict(donor=donor,recipient=a,target=t,**project(chosen,len(ids))))
    return dict(factorial=result,paired_fields=per_field,transfer=transfers)
