"""Dataset report arithmetic. Observed supports and scenarios are explicit axes."""
from __future__ import annotations

from collections import Counter
import math

import numpy as np

from .analysis_contracts import require


FILTERS = ('ALL_IDS', 'WITHOUT_BAD', 'WITHOUT_BAD_OR_CENSORED')
COUNTS = ('N_intersect', 'N_anchor', 'N_P10')
DEPTHS = ('OBSERVED_CORE', 'SCENARIO_40_FROM_CORE')
DOMAINS = ('CORE', 'GUARD', 'EDGE', 'COMMON_CORE', 'COMMON_ROI', 'COMMON_EDGE',
           'T_COMMON_CORE', 'T_COMMON', 'T_COMMON_EDGE')
COHORTS = ('ALL_EXPECTED', 'QC_SELECTED', 'EXPLICIT_INCLUDE', 'EXPLICIT_EXCLUDE')
EXPLICIT = ('INDIVIDUAL', 'GROUP')
TOL = dict(rtol=1e-9, atol=1e-8)


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def close(a, b, message):
    require(bool(np.allclose(a, b, **TOL)), 'DATASET_CONSERVATION', message)


def ratio(n, d, scale=1.):
    return float(scale*n/d) if n is not None and d is not None and d>0 else None


def decision_origin(row):
    origin = row.get('decision_origin')
    if origin in EXPLICIT and row.get('reviewed') and row.get('reviewed_at'):
        return origin
    if (row['decision']=='INCLUDE' and not row.get('reviewed')
            and row.get('reason')=='QC_NOT_REVIEWED_RETAINED'):
        return 'DEFAULT_RETAINED'
    return 'ORIGIN_UNKNOWN'


def cohort_sets(rows):
    return dict(ALL_EXPECTED={r['scene_id'] for r in rows},
                QC_SELECTED={r['scene_id'] for r in rows if r['included']},
                EXPLICIT_INCLUDE={r['scene_id'] for r in rows
                                  if r['decision']=='INCLUDE' and decision_origin(r) in EXPLICIT},
                # A recorded exclusion is itself a positive action. An older
                # record can have a known exclusion and unknown method of entry.
                EXPLICIT_EXCLUDE={r['scene_id'] for r in rows
                                  if r['decision']=='EXCLUDE' and r.get('reviewed')})


def kept(row, mode):
    if mode == FILTERS[0]:
        return True
    if row['P16']=='BAD':
        return False
    return mode==FILTERS[1] or not row['censored']


def qc_statistics(states):
    c=Counter(states)
    counts={k:c[k] for k in ('GOOD','WARN','BAD','UNKNOWN')}
    total=sum(counts.values());bad=counts['BAD'];unknown=counts['UNKNOWN'];known=total-unknown
    return dict(**counts, T=total, K=known, coverage=ratio(known,total),
                BAD_among_known=ratio(bad,known),
                BAD_bounds=[bad/total,(bad+unknown)/total] if total else None)


def sample(values):
    values=np.asarray([v for v in values if number(v)],dtype=float)
    n=len(values)
    if not n:
        return dict(numeric=0,mean=None,SD=None,minimum=None,maximum=None,
                    P10=None,P25=None,median=None,P75=None,P90=None,P95=None,IQR=None)
    quant=np.percentile(values,[10,25,50,75,90,95],method='linear').tolist()
    return dict(numeric=n,mean=float(values.mean()),SD=float(values.std()),
                minimum=float(values.min()),maximum=float(values.max()),
                **dict(zip(('P10','P25','median','P75','P90','P95'),quant)),IQR=quant[3]-quant[1])


def distribution(histogram):
    """Histogram mass is physical volume, including fractional native pixels."""
    histogram=np.asarray(histogram,dtype=float)
    ids=np.flatnonzero(histogram>0);w=histogram[ids]
    volume=float(w.sum())
    if not volume:
        return dict(**sample(()),V_um3=0.,J_raw=0.,digital_endpoint_fraction=None,
                    detector_saturation_fraction=None)
    x=ids.astype(float);mu=float(np.dot(x,w)/volume)
    cdf=np.cumsum(w)
    p=[float(x[min(len(x)-1,int(np.searchsorted(cdf,q*volume,side='left')))])
       for q in (.1,.25,.5,.75,.9,.95)]
    return dict(numeric=len(ids),V_um3=volume,J_raw=mu*volume,mean=mu,
                SD=float(np.sqrt(np.dot((x-mu)**2,w)/volume)),
                minimum=float(x[0]),maximum=float(x[-1]),
                **dict(zip(('P10','P25','median','P75','P90','P95'),p)),IQR=p[3]-p[1],
                digital_endpoint_fraction=float(histogram[-1]/volume),
                detector_saturation_fraction=None,
                quantiles='LEFT_INVERSE_WEIGHTED_EMPIRICAL_CDF')


def parent_scale(area, volume):
    return dict(A_um2=area, V_parent_um3=volume, depth_um=ratio(volume,area),
                V40_um3=40.*area if area is not None and area>0 else None,
                k=ratio(40.*area,volume) if area is not None and area>0 else None,
                profile='CONSTANT_XY_AREA_AND_OBSERVED_DENSITY')


def axial_representation(anchor, valid_planes, margin, pitch, origin):
    """Observed and conditional expected anchor representation on one XY column."""
    runs=[]
    for z in sorted(set(valid_planes)):
        if runs and z==runs[-1][1]:
            runs[-1][1]+=1
        else:
            runs.append([z,z+1])
    observed=[[origin+a*pitch,origin+b*pitch] for a,b in runs]
    allowed=[[a+margin,b-margin] for a,b in observed if b-a>2*margin]
    W=math.fsum(b-a for a,b in observed);A=math.fsum(b-a for a,b in allowed)
    return dict(O=int(any(a<=anchor<b for a,b in allowed)),E=ratio(A,W),W_um=W,A_um=A,
                observed_intervals_um=observed,admissible_intervals_um=allowed)


def z_summary(objects):
    n=len(objects)
    O=sum(row['O'] for row in objects);E=math.fsum(row['E'] for row in objects)
    return dict(N=n,O=O,E=E,ER=ratio(O,E),observed=ratio(O,n),expected=ratio(E,n),
                delta_pp=ratio(O-E,n,100.))


def sensitivity(th, neun, bounds=None):
    require(all(type(n) is int and n>=0 for n in (th,neun)),
            'DATASET_SENSITIVITY','Нужны два целых наблюдаемых числа обнаружений.')
    delta=th-neun
    result=dict(N_TH=th,N_NeuN=neun,delta=delta,equality_threshold=delta if delta>=0 else None,
                bounds=None,minimum=None,maximum=None,state='NO_ERROR_RANGE_REGISTERED')
    if bounds is None:
        return result
    names=('u_TH','m_TH','u_NeuN','m_NeuN')
    require(set(bounds)==set(names),'DATASET_SENSITIVITY','Задайте четыре диапазона ошибок.')
    for key,cap in zip(names,(th,None,neun,None)):
        limits=bounds[key]
        require(isinstance(limits,(list,tuple)) and len(limits)==2 and
                all(type(x) is int and x>=0 for x in limits) and limits[0]<=limits[1]
                and (cap is None or limits[1]<=cap),'DATASET_SENSITIVITY',
                'Некорректный диапазон ошибок.',parameter=key)
    a,b,c,d=(bounds[key] for key in names)
    low=delta-a[1]+b[0]+c[0]-d[1]
    high=delta-a[0]+b[1]+c[1]-d[0]
    state='ROBUST_POSITIVE' if low>0 else 'ROBUST_NEGATIVE' if high<0 else 'EQUALITY_OR_SIGN_CHANGE_POSSIBLE'
    return dict(result,bounds=bounds,minimum=low,maximum=high,state=state)
