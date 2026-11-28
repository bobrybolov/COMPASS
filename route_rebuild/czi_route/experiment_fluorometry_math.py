"""M06b photometric transformations, fit verification and estimands."""
from collections import defaultdict
import math

import numpy as np

from .analysis_contracts import require
from .experiment_measurement_math import apply_affine
from .analysis_input_passport import is_number
from .core import RouteError, check_cancel


def affine(raw, scale):
    """Use the D07 numerical operator with this exact available volume."""
    converted = apply_affine(dict(Jw=raw['J'],V_RAW=raw['V_raw'],Jn=raw['J_net']),scale)
    return dict(raw,J=converted['Jw'],J_net=converted['Jn'])


def net(raw, background):
    if background['J'] is None or not raw['V_raw']:
        return raw
    b = background['J']/background['V_raw']
    return dict(raw,J_net=raw['J']-b*raw['V_raw'],V_net=raw['V_raw'],background_adu=b)


def coverage(volume, expected):
    return min(1.,volume/expected) if volume is not None and expected and expected>0 else None


def ranged(raw, limits, cap, min_coverage, *, use_net=False):
    have = coverage(raw['V_net'] if use_net else raw['V_raw'],raw['V_expected'])
    if have is None or have+1e-10<min_coverage:
        return 'FLUORO_INSUFFICIENT_COVERAGE'
    extent = raw['range_adu']
    if not extent or not limits[0]<=extent[0]<=extent[1]<=limits[1]:
        return 'FLUORO_OUTSIDE_LINEAR_RANGE'
    if raw['saturation'] is None:
        return 'FLUORO_SATURATION_UNKNOWN'
    if raw['saturation']>cap+1e-12 or (raw['digital_endpoint'] or 0)>cap+1e-12:
        return 'FLUORO_SATURATED'
    return None


def zone_ratio(a, b, minimum):
    if not a['V_net'] or not b['V_net']:
        return None,'FLUORO_BG_UNAVAILABLE'
    denominator = b['J_net']/b['V_net']
    if denominator<=minimum:
        return None,'FLUORO_REFERENCE_BELOW_FLOOR'
    return (a['J_net']/a['V_net'])/denominator,None


def _coordinates(sites):
    values = []
    weights = []
    for group in sites:
        count = sum(len(pair) for pair in group)
        for pair in group:
            values.extend(pair)
            weights.extend([1./(len(sites)*count)]*len(pair))
    return np.asarray(values,dtype=float),np.asarray(weights,dtype=float)


def deming(values, weights, error_ratio):
    require(values.shape[1]==2 and len(weights)==len(values) and np.all(weights>0)
            and np.isfinite(values).all() and is_number(error_ratio) and error_ratio>0,
            'FLUORO_DEMING','Не задано положительное измеренное отношение дисперсий.')
    center = np.average(values,axis=0,weights=weights)
    x,y = (values-center).T
    xx,yy,xy = np.average(np.array([x*x,y*y,x*y]),axis=1,weights=weights)
    require(xx>0 and yy>0 and xy>0,'FLUORO_DEMING_RANGE','Недостаточен диапазон или отсутствует положительная связь.')
    gap = yy-error_ratio*xx
    length = math.hypot(gap,2*math.sqrt(error_ratio)*xy)
    a = (gap+length)/(2*xy) if gap>=0 else 2*error_ratio*xy/(length-gap)
    b = center[1]-a*center[0]
    require(np.isfinite([a,b]).all() and a>0,'FLUORO_DEMING_RANGE','Преобразование нестабильно.')
    return float(a),float(b)


def residuals(points, a, b):
    v = np.asarray(points,dtype=float)
    d = v[:,4]-a*v[:,3]-b
    return dict(n=len(d), bias=float(np.median(d)),mae=float(np.median(np.abs(d))),
                p95=float(np.percentile(np.abs(d),95)),minimum=float(d.min()),maximum=float(d.max()))


def bootstrap(sites, error_ratio, limits, cancel):
    # Sampling unit is the independent tissue site. Pixels are never
    # independently resampled to narrow the uncertainty of the transfer.
    if len(sites)<3:
        return None
    rng = np.random.default_rng(0)
    lines = []
    for _ in range(256):
        check_cancel(cancel)
        picks = [sites[i] for i in rng.integers(len(sites),size=len(sites))]
        try:
            sample,w = _coordinates(picks)
            a,b = deming(sample,w,error_ratio)
        except RouteError:
            continue
        lines.append([a,b,a*limits[0]+b,a*limits[1]+b])
    if len(lines)<230:
        return None
    bounds = np.percentile(lines,[2.5,97.5],axis=0).T.tolist()
    return dict(site_bootstraps=len(lines),a=bounds[0],b=bounds[1],
                predicted_bounds_ADU=bounds[2:])


def verify_fit(pairs, plan, *, cancel=None):
    by_role = {role:defaultdict(list) for role in ('FIT','CHECK')}
    for pair in pairs:
        if pair['reason'] is None:
            by_role[pair['role']][pair['site']].append([p[3:] for p in pair['points']])
    if any(len(by_role[role])<plan['minimum_sites'][role] for role in by_role):
        return dict(reason='FLUORO_INDEPENDENT_SITES_REQUIRED',checks=[])
    if any(p['reason'] is not None for p in pairs):
        return dict(reason='FLUORO_PAIR_REJECTED',checks=[])
    sites = list(by_role['FIT'].values())
    inputs,weights = _coordinates(sites)
    a,b = deming(inputs,weights,plan['variance_ratio'])
    limits = plan['source_range_adu']
    edges = plan['edges_adu']
    test = [p for p in pairs if p['role']=='CHECK']
    check = np.asarray([v for p in test for v in p['points']])
    bins = (np.searchsorted(edges, check[:,3],side='right')-1).clip(0,len(edges)-2)
    fit_bins = (np.searchsorted(edges, inputs[:,0],side='right')-1).clip(0,len(edges)-2)
    checks = []
    for i,(lo,hi) in enumerate(zip(edges,edges[1:])):
        pts = check[bins==i]
        covered = len(pts)>=plan['minimum_points_per_bin'] and np.count_nonzero(fit_bins==i)>=plan['minimum_points_per_bin']
        checks.append(dict(kind='RANGE',range_adu=[lo,hi],metrics=residuals(pts,a,b) if len(pts) else None,
                           reason=None if covered else 'FLUORO_RANGE_BIN_UNSUPPORTED'))
    for group in ('FIT','CHECK'):
        pair_metrics = [dict(kind=group,pair=p['id'],site=p['site'],metrics=residuals(p['points'],a,b),reason=None)
                        for p in pairs if p['role']==group]
        checks.extend(pair_metrics)
    for row in checks:
        m = row['metrics']
        if m and (abs(m['bias'])>plan['maximum_abs_bias_adu'] or m['p95']>plan['maximum_p95_residual_adu']):
            row['reason'] = 'FLUORO_RESIDUAL_LIMIT'
    endpoints = np.vstack((inputs,np.asarray(check[:,3:])))
    spans = [inputs[:,0],check[:,3]]
    # Allow only the preregistered range up to its approved edge tolerance.
    domain_covered = all(v.min()<=limits[0]+plan['range_edge_tolerance_adu']
                         and v.max()>=limits[1]-plan['range_edge_tolerance_adu']
                         for v in spans)
    validated_range = [float(max(limits[0],*(v.min() for v in spans))),
                       float(min(limits[1],*(v.max() for v in spans)))]
    predictions = [a*x+b for x in validated_range]
    target_range = plan['root_range_adu']
    why = ('FLUORO_RANGE_UNVERIFIED' if not domain_covered or validated_range[1]<=validated_range[0] else
           'FLUORO_ROOT_RANGE_UNVERIFIED' if not target_range[0]<=min(predictions)<=max(predictions)<=target_range[1] else
           'FLUORO_VALIDATION_FAILED' if any(c['reason'] for c in checks) else None)
    return dict(a=a,b=b,reason=why,checks=checks,range_adu=validated_range,
                observed_root_range_adu=[float(endpoints[:,1].min()),float(endpoints[:,1].max())],
                uncertainty=bootstrap(sites,plan['variance_ratio'],validated_range,cancel) if why is None else None)


def sum_signal(rows, *, net=False):
    j,v = ('J_net','V_net') if net else ('J','V_raw')
    support = [p for p in rows if p[j] is not None and p[v]>0]
    integral = math.fsum(p[j] for p in support) if support else None
    volume = math.fsum(p[v] for p in support)
    return dict(J=integral,V=volume,mean=integral/volume if volume else None)


def confounding(cells, covariates):
    """Test identifiability of the specified two-level contrast."""
    if not cells or {r['group'] for r in cells}!={0,1}:
        return 'FLUORO_CONTRAST_SUPPORT_MISSING'
    if any(not r.get(k) for r in cells for k in covariates):
        return 'FLUORO_BATCH_OR_MODE_UNKNOWN'
    # Rows describe animals' measured cells, including a crossed acquisition
    # if that animal genuinely has observations in both modes.
    columns = [np.ones(len(cells))]
    for key in covariates:
        names = sorted({row[key] for row in cells})
        columns.extend([[int(r[key]==name) for r in cells] for name in names[1:]])
    matrix = np.asarray(columns,dtype=float).T
    design = np.column_stack([matrix,[r['group'] for r in cells]])
    if np.linalg.matrix_rank(design)==np.linalg.matrix_rank(matrix):
        return 'BATCH_CONFOUNDED' if covariates==['stain_batch'] else 'FLUORO_GROUP_MODE_CONFOUNDED'
    return None
