"""D07 physical checks around the existing single-project numerical kernels.

No histogram matching, pseudocounts, clipping of signed net, or biological n
inferred from fields. New semantics are opt-in; scalar/1 remains unchanged.
"""
from copy import deepcopy
import math
import numpy as np

from .analysis_contracts import require, identity
from .analysis_dataset_math import number, parent_scale, qc_statistics, z_summary, ratio, TOL
from .analysis_scenario_metrics import SCALABLE, metric_rows

NET_BACKGROUND = 'NATIVE_LOCAL_SHELL_P10_MEAN_SUBTRACTION'


def close(a,b):
    return math.isclose(a,b,rel_tol=TOL['rtol'],abs_tol=TOL['atol'])


def remainder(parent,part):
    if not number(parent) or not number(part):return None,'SUPPORT_UNKNOWN'
    if parent<0 or part<0:return None,'SUPPORT_INCONSISTENT'
    delta=parent-part
    if delta<0 and not close(parent,part):return None,'SUPPORT_INCONSISTENT'
    return (0. if delta<0 else delta), ('EMPTY_RESIDUAL_SUPPORT' if delta<=0 else None)


def physical_support(affine, source_z, shape_yx, weights=None):
    """Physical acquired voxel slabs, including gaps and fractional occupancy."""
    a=np.asarray(affine,float);z=np.asarray(source_z)
    require(a.shape==(4,4) and np.isfinite(a).all() and np.allclose(a[3],[0,0,0,1])
            and np.linalg.det(a[:3,:3])!=0, 'MEASUREMENT_FRAME','Нужна невырожденная voxel→µm матрица.')
    require(z.ndim==1 and len(z)>0 and np.issubdtype(z.dtype,np.integer) and (np.diff(z)>0).all()
            and len(shape_yx)==2 and all(type(n) is int and n>0 for n in shape_yx),
            'MEASUREMENT_FRAME','Нужны приобретённые SOURCE_Z и физическая сетка.')
    w=np.ones((len(z),*shape_yx)) if weights is None else np.asarray(weights,float)
    require(w.shape==(len(z),*shape_yx) and np.isfinite(w).all() and (w>=0).all() and (w<=1).all(),
            'MEASUREMENT_SUPPORT','Недопустимые веса физического пересечения.')
    dv=abs(float(np.linalg.det(a[:3,:3])))
    return dict(V=float(w.sum()*dv),voxel_um3=dv,source_z=z.tolist(),
                interpretation='FIELD_INSTANCE',frame_sha256=identity(dict(affine=a.tolist(),source_z=z.tolist(),shape_yx=shape_yx)))


def observed_rows(rows):
    """Only observed contributions are inputs. A 40 row can never be scaled twice."""
    require(all(r['depth']=='OBSERVED_CORE' for r in rows),'MEASUREMENT_DEPTH','Нужны наблюдаемые исходные вклады.')
    return rows


def scaled(rows,depth):
    observed_rows(rows);out=[]
    for r in rows:
        row=deepcopy(r)
        if depth!='OBSERVED_CORE':
            scale=r.get('scale') or {};s=parent_scale(scale.get('A_um2'),scale.get('V_parent_um3'))
            k=s['k']
            if k is None or scale.get('k') is not None and not close(k,scale['k']):
                row.update({n:None for n in SCALABLE});row.update(state='UNSUPPORTED',reason='PARENT_SCALE_UNAVAILABLE_OR_CHANGED')
            else:
                for n in SCALABLE:
                    if number(row.get(n)):row[n]*=k
                row.update(state='EXTRAPOLATED',value_kind='SCENARIO_ESTIMATE')
        row['depth']=depth;out.append(row)
    return out


def conservation(rows):
    reasons=[]
    for r in rows:
        for whole,mask,complement in [('V_RAW','Vm_RAW','Vc_RAW'),('Jw','Jm','Jc')]:
            if all(number(r.get(k)) for k in (whole,mask,complement)):
                if not close(r[whole],r[mask]+r[complement]):reasons.append('NATIVE_CONSERVATION_FAILED')
        for whole,mask in [('V','Vm'),('V','V_RAW'),('V_RAW','Vm_RAW'),('Vm_RAW','Vn')]:
            if all(number(r.get(k)) for k in (whole,mask)):
                _,why=remainder(r[whole],r[mask])
                if why=='SUPPORT_INCONSISTENT':reasons.append(why)
        # Jn may be negative. The native unsigned RAW integrals may not.
        positive=('V','Vm','V_RAW','Vm_RAW','Vc_RAW','Vn')
        if r.get('raw_scale')!='AFFINE_REFERENCE':positive+=('Jw','Jm','Jc')
        if any(number(r.get(k)) and r[k]<0 for k in positive):
            reasons.append('NATIVE_CONSERVATION_FAILED')
    return sorted(set(reasons))


def calibration_index(calibration):
    scoped=calibration.get('qualification')=='VERIFIED_REPEAT_TRANSFER'
    return {(r['target'],r['family']):dict(r,scope_policy='M06B_ONLY') if scoped else r
            for r in calibration['families']}


def calibration_entry(scales,target,family,limits,saturation,*,digital_endpoint_fraction=None):
    """Admit only samples in a registered family and calibrated detector range."""
    scale=scales.get((target,family))
    if scale is None:
        return None,'RAW_FAMILY_UNRESOLVED' if family is None else 'RAW_FAMILY_BRIDGE_MISSING'
    if scale.get('scope_policy')=='M06B_ONLY':
        return None,'M06B_ACQUISITION_SCOPE_REQUIRED'
    if not (isinstance(limits,(list,tuple)) and len(limits)==2 and all(number(x) for x in limits)
            and scale['range_ADU'][0]<=limits[0]<=limits[1]<=scale['range_ADU'][1]):
        return None,'RAW_OUTSIDE_LINEAR_RANGE'
    detector=scale.get('detector')
    limit=detector.get('saturation_ADU') if isinstance(detector,dict) else None
    # The committed native maximum is sufficient only with a qualified detector
    # bound. The uint16 endpoint itself supplies its mass when it is that bound.
    if saturation is None and number(limit):
        if limits[1]<limit:
            saturation=0.
        elif limits[1]==limit==65535 and number(digital_endpoint_fraction):
            saturation=digital_endpoint_fraction
    if number(digital_endpoint_fraction) and digital_endpoint_fraction>scale['maximum_saturation_fraction']:
        return None,'RAW_SATURATED'
    if not number(saturation) or not 0<=saturation<=1:
        return None,'RAW_SATURATION_UNKNOWN'
    if saturation>scale['maximum_saturation_fraction']:
        return None,'RAW_SATURATED'
    return scale,None


def apply_affine(row,scale):
    r=dict(row)
    for j,v in [('Jw','V_RAW'),('Jm','Vm_RAW'),('Jc','Vc_RAW')]:
        r[j]=scale['a']*r[j]+scale['b']*r[v] if number(r.get(j)) and number(r.get(v)) else None
    r['Jn']=scale['a']*r['Jn'] if number(r.get('Jn')) else None
    r['raw_scale']='AFFINE_REFERENCE'
    return r


def calibrate_row(row,scales,metric=None):
    scale,why=calibration_entry(scales,row['target'],row['family'],row.get('raw_range_ADU'),
        row.get('detector_saturation_fraction'),digital_endpoint_fraction=row.get('digital_endpoint_fraction'))
    if why:
        return None,why
    if metric=='RAW_MASK_SIGNAL_FRACTION' and scale['b']!=0:
        return None,'RAW_FRACTION_ZERO_NOT_QUALIFIED'
    converted=apply_affine(row,scale)
    if row.get('detector_saturation_fraction') is None:
        detector_limit=scale['detector']['saturation_ADU']
        converted['saturation_basis']=('QUALIFIED_DETECTOR_BOUND_AND_COMMITTED_NATIVE_MAXIMUM'
            if row['raw_range_ADU'][1]<detector_limit else 'QUALIFIED_DETECTOR_BOUND_AND_COMMITTED_UINT16_ENDPOINT')
    if any(converted[j] is not None and not number(converted[j]) for j in ('Jw','Jm','Jc','Jn')):
        return None,'RAW_CALIBRATION_NOT_FINITE'
    return converted,None


def calibrated(rows,calibration,*,require_metadata=False,metric=None,failures=None):
    if not calibration:return None,['RAW_SCALE_UNRESOLVED']
    if metric and metric.startswith('NET_') and calibration['background_policy']!=NET_BACKGROUND:
        return None,['NET_BACKGROUND_POLICY_UNQUALIFIED']
    scales=calibration_index(calibration);out=[];reasons=[]
    for row in rows:
        if require_metadata or any(number(row.get(k)) for k in ('Jw','Jm','Jc','Jn')):
            converted,why=calibrate_row(row,scales,metric)
            if why:
                reasons.append(why)
                if failures is not None:
                    failures[row['scene_id']]=why
                continue
            row=converted
        out.append(row)
    return (None,sorted(set(reasons))) if reasons else (out,[])


def scalar(rows,q,expected):
    reasons=conservation(rows)
    if reasons:return missing(reasons[0],expected)
    result=next(r for r in metric_rows(rows,{k:q[k] for k in ('target','domain','depth','count_rule')},expected)
                if r['metric_id']==q['metric'])
    if q['metric']=='RAW_SUPPORT_COVERAGE' and number(result['value']) and close(result['value'],1.):
        result['value']=1.
    if result['value'] is None and rows and not any(number(r.get('V')) for r in rows):
        reasons={r.get('reason') for r in rows if r.get('reason')}
        if len(reasons)==1:result['reason']=reasons.pop()
    return result


def missing(reason,expected=0,**extra):
    return dict(value=None,numerator=None,denominator=None,unit=None,state='NOT_RECOMPUTED',reason=reason,
                reasons=[reason],coverage=dict(expected=expected,numeric=0,eligible=0),source_ids=[],
                value_kind='OBSERVED',**extra)


def paired(parts,q,expected):
    """Parts have already passed physical-frame and common-support validation."""
    if not parts:return missing('NO_PAIRED_SUPPORT',expected)
    checks=conservation([r for a,b,_ in parts for r in (a,b)])
    if checks:return missing(checks[0],expected)
    residual=[remainder(b['V'],b['Vm']) for a,b,p in parts]
    if any(why=='SUPPORT_INCONSISTENT' for v,why in residual):return missing('SUPPORT_INCONSISTENT',expected)
    key=q['count_rule'];geom=q['metric'] not in ('RATIO_N','RATIO_N_RESIDUAL','DELTA_N')
    if not geom and any(not number(r.get(key)) for a,b,p in parts for r in (a,b)):
        return missing('COUNT_RULE_UNAVAILABLE',expected)
    v=math.fsum(a['V'] for a,b,p in parts);va=math.fsum(a['Vm'] for a,b,p in parts);vb=math.fsum(b['Vm'] for a,b,p in parts)
    u=math.fsum(x[0] for x in residual);na=math.fsum(a[key] for a,b,p in parts) if not geom else None
    nb=math.fsum(b[key] for a,b,p in parts) if not geom else None
    inter=math.fsum(p for a,b,p in parts) if all(number(p) for a,b,p in parts) else None
    name=q['metric'];why=None
    if name=='RATIO_N':num,den=na,nb
    elif name=='RATIO_N_RESIDUAL':num,den=ratio(na,u),ratio(nb,v)
    elif name=='RATIO_V':num,den=va,vb
    elif name=='RATIO_V_RESIDUAL':num,den=ratio(va,u),ratio(vb,v)
    elif name=='DELTA_N':num,den=na-nb,None
    elif inter is None:return missing('EXACT_INTERSECTION_UNAVAILABLE',expected)
    elif inter>min(va,vb) and not close(inter,min(va,vb)):return missing('SUPPORT_INCONSISTENT',expected)
    elif name=='DICE':num,den=2*inter,va+vb
    else:num,den=inter,va if name=='OVERLAP_A' else vb
    value=num if name=='DELTA_N' else ratio(num,den)
    if 'RESIDUAL' in name and u<=0:why='EMPTY_RESIDUAL_SUPPORT'
    elif value is None:why='ZERO_DENOMINATOR'
    return dict(value=value,numerator=num,denominator=den,unit='обнаружения' if name=='DELTA_N' else '1',
        N_A=na,N_B=nb,V=v,U=u,V_A=va,V_B=vb,intersection=inter,
        state='MISSING' if value is None else 'PARTIAL' if len(parts)<expected else 'VALID_ZERO' if value==0 else 'OBSERVED',
        reason=why,coverage=dict(expected=expected,numeric=len(parts),eligible=len(parts)),
        source_ids=[r['support_key'] for a,b,p in parts for r in (a,b)],scene_ids=[a['scene_id'] for a,b,p in parts],
        value_kind='SCENARIO_ESTIMATE' if q['depth']!='OBSERVED_CORE' else 'OBSERVED',
        support_interpretation='RESIDUAL_PROXY' if 'RESIDUAL' in name else 'COMMON_PAIRED_SUPPORT')


def standardize(parts,weights):
    if any(h not in parts or not number(parts[h].get('value')) for h in weights):
        return missing('MISSING_REQUIRED_STRATUM')
    return dict(value=math.fsum(weights[h]*parts[h]['value'] for h in sorted(weights)),
                strata={h:dict(parts[h],weight=weights[h]) for h in sorted(weights)},numerator=None,denominator=None)
