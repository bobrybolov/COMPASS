"""Native digital values, exact axis-aligned XY footprints and acquired Z lookup."""
from __future__ import annotations

import numpy as np
from .core import RouteError


def overlap_matrix(native_count, native_pitch, native_origin, label_count, label_pitch, label_origin):
    """Rows native pixels, columns label pixels, fractional native footprint."""
    n = native_origin+np.arange(native_count)*native_pitch
    m = label_origin+np.arange(label_count)*label_pitch
    return np.maximum(0, np.minimum(n[:,None]+native_pitch,m[None,:]+label_pitch)-np.maximum(n[:,None],m[None,:]))/native_pitch


def transfer_setup(labels, grid, raw, raw_support, native):
    if (native.get('role') != 'NATIVE_RAW' or native.get('source_kind') not in ['ORIGINAL_CZI','ANALYTIC_SYNTHETIC_NATIVE']
            or native.get('axes') != 'ZYX' or native.get('coordinate_convention') != 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
            or native.get('transform') != 'VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS'
            or not native.get('source_identity') or not native.get('unit')):
        raise RouteError('NATIVE_RAW_AUTHORITY_REQUIRED','Нужен отдельный исходный native raw с подтверждённым происхождением и преобразованием.')
    pitch = np.asarray(native.get('spacing_zyx_um',[]),float); origin = np.asarray(native.get('origin_xyz_um',[]),float)
    if (raw.ndim != 3 or raw.dtype.kind not in 'uif' or raw.shape != raw_support.shape or raw.size > 16_777_216
            or not np.isin(raw_support,[0,1]).all()
            or pitch.shape != (3,) or origin.shape != (3,) or not np.isfinite(pitch).all()
            or not np.isfinite(origin).all() or np.any(pitch<=0)
            or max(*raw.shape[1:],*labels.shape[1:])>1024):
        raise RouteError('NATIVE_RAW_LAYOUT_UNSUPPORTED','Нужны конечные native ZYX и support в пределах объявленного бюджета.')
    if not np.isfinite(raw[raw_support==1]).all():
        raise RouteError('NATIVE_RAW_NONFINITE_OBSERVED','Наблюдаемый native raw содержит NaN/Inf; такие значения не заменяются нулём.')
    z = native.get('source_z',[])
    if not z or len(z)!=raw.shape[0] or any(type(v) is not int or v<0 for v in z) or len(set(z))!=len(z):
        raise RouteError('NATIVE_SOURCE_Z_MISMATCH','Нет точного соответствия acquired source-Z; интерполяция запрещена.')
    lp=np.asarray(grid['spacing_zyx_um'],float); lo=grid['origin_xyz_um']
    if not np.isclose(pitch[0],lp[0],rtol=1e-12,atol=1e-12) or not np.isclose(origin[2],lo[2],rtol=1e-12,atol=1e-12):
        raise RouteError('NATIVE_SOURCE_Z_MISMATCH','Толщина и origin acquired Z не совпадают.')
    Y=overlap_matrix(raw.shape[1],pitch[1],origin[1],labels.shape[1],lp[1],lo[1])
    X=overlap_matrix(raw.shape[2],pitch[2],origin[0],labels.shape[2],lp[2],lo[0])
    return Y,X,[z.index(v) if v in z else None for v in grid['context_source_z']],float(np.prod(pitch))


def fractional_weights(mask, setup, raw_shape):
    Y,X,indices,_=setup; weights=np.zeros(raw_shape,np.float64)
    for i,j in enumerate(indices):
        if j is not None:weights[j]=Y@mask[i].astype(np.float64)@X.T
    if np.any(weights < -1e-12) or np.any(weights>1+1e-10):
        raise RouteError('RAW_FOOTPRINT_OVERLAP','Вес native footprint вне [0,1].')
    return np.clip(weights,0,1)


def weighted_statistics(raw, weights, voxel_volume, unit, endpoint=None):
    if (raw.shape!=weights.shape or not np.isfinite(weights).all() or np.any(weights<0)
            or not np.isfinite(voxel_volume) or voxel_volume<=0 or not isinstance(unit,str) or not unit):
        raise RouteError('RAW_METRIC_INPUT','Недопустимы веса, physical volume или единицы raw-метрики.')
    selected=weights>0;
    if not np.isfinite(raw[selected]).all():raise RouteError('NATIVE_RAW_NONFINITE_OBSERVED','Наблюдаемый сигнал не конечен.')
    w=weights[selected]; values=raw[selected].astype(np.float64)
    if not w.size:
        return {'state':'VALID_EMPTY','reason':None,'mean':None,'median':None,'P10':None,'P90':None,'P95':None,
                'minimum':None,'maximum':None,'weighted_native_voxels':0.,'native_pixels':0,'Neff':0.,
                'S_raw':0.,'J_raw':0.,'V_um3':0.,'unit':unit,'digital_endpoint_fraction':None,
                'endpoint_reason':'EMPTY_SUPPORT','detector_saturation_fraction':None,'saturation_reason':'DETECTOR_ENCODING_NOT_QUALIFIED'}
    order=np.argsort(values,kind='stable'); cumulative=np.cumsum(w[order]); total=float(w.sum())
    quant=lambda q:float(values[order[min(int(np.searchsorted(cumulative,q*total,side='left')),len(order)-1)]])
    S=float(np.dot(w,values)); J=S*voxel_volume; V=total*voxel_volume
    return {'state':'OBSERVED_UNCALIBRATED','reason':None,'unit':unit,'mean':S/total,'median':quant(.5),
            'P10':quant(.1),'P90':quant(.9),'P95':quant(.95),'minimum':float(values.min()),'maximum':float(values.max()),
            'weighted_native_voxels':total,'native_pixels':len(w),'Neff':total*total/float(np.dot(w,w)),
            'S_raw':S,'J_raw':J,'V_um3':V,'q_raw_J_over_V':J/V,
            'S_unit':unit+' * weighted_native_voxel','J_unit':unit+' * um3',
            'digital_endpoint_fraction':float(w[values==endpoint].sum()/total) if endpoint is not None else None,
            'endpoint_reason':None if endpoint is not None else 'NO_DECLARED_DIGITAL_ENDPOINT',
            'detector_saturation_fraction':None,'saturation_reason':'DETECTOR_ENCODING_NOT_QUALIFIED',
            'quantile_definition':'LEFT_INVERSE_WEIGHTED_EMPIRICAL_CDF_NO_INTERPOLATION'}


def unavailable(reason):
    return {'state':'UNAVAILABLE','reason':reason,'core':None,'context':None,'background':None,
            'mean_net':None,'J_net':None,'net_reason':'LOCAL_SHELL_NOT_IMPLEMENTED_AND_O09_UNQUALIFIED',
            'calibrated':None,'calibration_reason':'UNCALIBRATED_INSTRUMENT'}


def measure_raw(labels, support, grid, rows, raw, raw_support, native):
    setup=transfer_setup(labels,grid,raw,raw_support,native); vv=setup[3]
    core_indices=[grid['context_source_z'].index(z) for z in grid['core_source_z']]
    core_domain=np.zeros(labels.shape,bool); core_domain[core_indices]=support[core_indices].astype(bool)
    label_vv=float(np.prod(grid['spacing_zyx_um'])); union=np.zeros(raw.shape,np.float64)
    endpoint=int(np.iinfo(raw.dtype).max) if raw.dtype.kind=='u' else None
    def measured(mask):
        w=fractional_weights(mask,setup,raw.shape);expected=np.count_nonzero(mask)*label_vv
        valid=w*raw_support
        if not np.isclose(float(valid.sum()*vv),expected,rtol=1e-9,atol=1e-8):
            return None,w,'NATIVE_RAW_SUPPORT_INCOMPLETE'
        return weighted_statistics(raw,valid,vv,native['unit'],endpoint),w,None
    for row in rows:
        mask=labels==row['id']; context,w,context_reason=measured(mask); union+=w
        core,_,core_reason=measured(mask&core_domain)
        row['fluorescence']={'state':'OBSERVED_UNCALIBRATED' if context is not None and core is not None else 'PARTIAL_NATIVE_SUPPORT' if context is not None or core is not None else 'UNAVAILABLE',
                             'reason':core_reason or context_reason,'context':context,'core':core,
                             'context_reason':context_reason,'core_reason':core_reason,
                             'background':None,'mean_net':None,'J_net':None,
                             'net_reason':'LOCAL_SHELL_NOT_IMPLEMENTED_AND_O09_UNQUALIFIED',
                             'calibrated':None,'calibration_reason':'UNCALIBRATED_INSTRUMENT',
                             'context_scope':'COMPLETE_OBSERVED_MASK' if row['observed_complete'] else 'OBSERVED_FRAGMENT_ONLY'}
    if np.any(union>1+1e-9):raise RouteError('RAW_FOOTPRINT_OVERLAP','Сумма весов объектов превысила один.')
    whole,whole_w,whole_reason=measured(core_domain); objects,object_w,objects_reason=measured((labels>0)&core_domain)
    complement,_,complement_reason=measured((labels==0)&core_domain)
    reconciled=all(v is not None for v in [whole,objects,complement])
    if reconciled and not np.isclose(objects['J_raw']+complement['J_raw'],whole['J_raw'],rtol=1e-10,atol=1e-8):
        raise RouteError('RAW_PARTITION_MISMATCH','Интегралы масок и дополнения не согласованы с full core.')
    coarse_mixing=False
    if rows:
        hits=np.zeros(raw.shape,np.uint16)
        for row in rows:hits+=fractional_weights(labels==row['id'],setup,raw.shape)>0
        coarse_mixing=bool(np.any(hits>1))
    all_context=all(r['fluorescence']['context'] is not None for r in rows)
    have_signal=whole is not None or any((r['fluorescence'].get(k) or {}).get('V_um3',0)>0 for r in rows for k in ['core','context'])
    return {'state':'OBSERVED_UNCALIBRATED' if reconciled and all_context else 'PARTIAL_NATIVE_SUPPORT' if have_signal else 'UNAVAILABLE',
            'reason':whole_reason or objects_reason or complement_reason or (None if all_context else 'NATIVE_CONTEXT_SUPPORT_INCOMPLETE'),
            'whole_core':whole,'object_core':objects,'complement_core':complement,
            'whole_core_reason':whole_reason,'object_core_reason':objects_reason,'complement_core_reason':complement_reason,
            'source':native,'source_Z_interpolated':False,'raw_interpolated':False,'volume_conservation':'VERIFIED_FOR_EACH_AVAILABLE_METRIC',
            'integral_partition_reconciled':True if reconciled else None,'coarse_raw_mixing':coarse_mixing,
            'coarse_raw_mixing_scope':'MAPPED_NATIVE_SOURCE_PLANES_ONLY',
            'source_identity':native['source_identity'],'unit':native['unit'],
            'background_state':'NOT_IMPLEMENTED','acquisition_comparability':'NOT_QUALIFIED'}
