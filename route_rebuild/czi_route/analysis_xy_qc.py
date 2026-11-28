"""P16 on acquired XY logits and final 3D IDs. No new classifier or mask edits."""
import numpy as np
from .analysis_contracts import RouteError
from .analysis_xy_qc_contracts import compatible,diagnostics


def evidence(unit,profile):
    fields=None;threshold=None;reason=None;profile_ok=False;profile_reason='QC_PROFILE_UNRESOLVED';manifest=None
    if profile:
        try:compatible(profile,unit);profile_ok=True;profile_reason=None
        except (RouteError,OSError,KeyError,ValueError) as error:profile_reason=getattr(error,'code','QC_PROFILE_INVALID')
    try:manifest,fields=diagnostics(unit);threshold=manifest['cellprob_threshold']
    except (RouteError,OSError,KeyError,ValueError) as error:reason=getattr(error,'code','QC_DIAGNOSTICS_INVALID')
    return dict(profile_ok=profile_ok,profile_reason=profile_reason,logits=fields,threshold=threshold,
                diagnostics_reason=reason,manifest=manifest)


def support(row,labels,field,threshold,*,compatible=True,reason=None):
    count=int(np.count_nonzero(labels==row['id']));pitch=row.get('_qc_pitch',1.)
    value=dict(cp_fg_support=None,cp_volume_um3=count*pitch,cp_supported_volume_um3=None,
               cp_voxels=count,cp_supported_voxels=None,cp_finite_fraction=None,
               logit_minus_threshold_P10=None,logit_minus_threshold_median=None,
               logit_minus_threshold_P90=None,logit_le_threshold_fraction=None)
    if not row['observed_complete']:return None,dict(value,cp_reason='OBJECT_CENSORED')
    if not compatible:return None,dict(value,cp_reason=reason or 'QC_PROFILE_INCOMPATIBLE')
    if field is None or threshold is None:return None,dict(value,cp_reason=reason or 'QC_DIAGNOSTICS_MISSING')
    if field.shape!=labels.shape:return None,dict(value,cp_reason='QC_DIAGNOSTICS_GRID')
    values=field[labels==row['id']];finite=np.isfinite(values);value['cp_finite_fraction']=float(np.mean(finite)) if count else None
    if not count:return None,dict(value,cp_reason='OBJECT_NOT_IN_LABELS')
    if not finite.all():return None,dict(value,cp_reason='NONFINITE_OBJECT_LOGITS')
    numerical=values.astype(np.float64)
    n=int(np.count_nonzero(numerical>float(threshold)));fraction=n/count
    q=np.percentile(numerical-float(threshold),[10,50,90],method='linear')
    value.update(cp_fg_support=fraction,cp_supported_voxels=n,cp_supported_volume_um3=n*pitch,
        logit_minus_threshold_P10=float(q[0]),logit_minus_threshold_median=float(q[1]),
        logit_minus_threshold_P90=float(q[2]),logit_le_threshold_fraction=(count-n)/count,cp_reason=None)
    return fraction<.5,value


def raw_contrast(row):
    f=row.get('fluorescence',{});bg=f.get('background') or {};raw=f.get('context')
    if not row['observed_complete']:return None,'OBJECT_CENSORED'
    if not raw:return None,f.get('reason') or 'NATIVE_RAW_NOT_AVAILABLE'
    if raw.get('digital_endpoint_fraction')!=0:return None,'RAW_OBJECT_SATURATED_OR_ENDPOINT_UNKNOWN'
    if bg.get('state')!='OBSERVED':return None,bg.get('reason') or 'BACKGROUND_UNSUPPORTED'
    mad=bg.get('MAD')
    if mad is None or not np.isfinite(mad) or mad<=0:return None,'BACKGROUND_MAD_ZERO_OR_UNKNOWN'
    if raw.get('median') is None or bg.get('median') is None:return None,'RAW_MEDIAN_UNAVAILABLE'
    contrast=(raw['median']-bg['median'])/(1.4826*mad)
    return (float(contrast),None) if np.isfinite(contrast) else (None,'RAW_CONTRAST_NONFINITE')


def missing_core_anchors(rows,labels,grid):
    """A disconnected ID can span CORE without intersecting a CORE slice.

    Old geometry tables contain intersecting IDs. They must not silently turn
    an absent anchored object into zero evidence in a new QC denominator.
    CORE spans the full XY field; only the exact acquired-Z bbox is needed.
    """
    missing=set(map(int,np.unique(labels)))-{0}-{r['id'] for r in rows}
    if not missing:return []
    spans={}
    for i,z in enumerate(grid['context_source_z']):
        for id_ in set(map(int,np.unique(labels[i])))&missing:
            if id_ not in spans:spans[id_]=[z,z]
            else:spans[id_][1]=z
    low=grid['core_source_z'][0];high=grid['core_source_z'][-1]+1
    return sorted(id_ for id_,(a,b) in spans.items() if low<=(a+b+1)/2<high)


def evaluate(rows,labels,unit,profile):
    from .analysis_qc import P16,object_state,scene_state
    e=evidence(unit,profile);pitch=float(np.prod(unit['grid']['spacing_zyx_um']))
    # Missing optional diagnostics leave the scene indeterminate. Supplied but
    # uncommitted/corrupt evidence must never look like merely absent evidence.
    identity_valid=e['diagnostics_reason'] in (None,'QC_DIAGNOSTICS_MISSING')
    for row in rows:
        local={**row,'_qc_pitch':pitch}
        crop=tuple(slice(None) for _ in labels.shape)
        if row.get('context',{}).get('bbox_xyz_edges_um'):
            box=np.asarray(row['context']['bbox_xyz_edges_um'],float)[:,::-1];g=unit['grid'];origin=np.asarray(g['origin_xyz_um'][::-1],float);origin[0]+=g['context_source_z'][0]*g['spacing_zyx_um'][0]
            edges=(box-origin)/np.asarray(g['spacing_zyx_um'],float)
            crop=tuple(slice(max(0,int(np.floor(edges[0,k]))-1),min(labels.shape[k],int(np.ceil(edges[1,k]))+1)) for k in range(3))
        field=e['logits'][crop] if e['logits'] is not None else None
        expected=row.get('context',{}).get('voxel_count')
        if expected is not None and int(np.count_nonzero(labels[crop]==row['id']))!=expected:
            # Large physical origins can lose sub-voxel precision. Bounding
            # boxes are an optimization; they must never change a denominator.
            crop=tuple(slice(None) for _ in labels.shape);field=e['logits']
        cp,details=support(local,labels[crop],field,e['threshold'],compatible=e['profile_ok'],reason=e['profile_reason'] or e['diagnostics_reason'])
        contrast,raw_reason=raw_contrast(row);low=bool(contrast<P16['raw_operational_contrast_min']) if contrast is not None else None
        g=row.get('largest_component_fraction_6');known=row['observed_complete'] and g is not None and np.isfinite(g)
        fragmented=bool(g<P16['largest_component_fraction_min']) if known else None
        row['QC']=dict(state=object_state(cp,low,fragmented,warnings=bool(row['flags'])),
            CP_LOW_SUPPORT=cp,RAW_LOW_CONTRAST=low,GEOMETRY_FRAGMENTED=fragmented,
            contrast=contrast,raw_reason=raw_reason,largest_component_fraction_6=g,
            components_6=row.get('QC_components_6'),geometry_reason=None if known else 'OBJECT_CENSORED_OR_GEOMETRY_UNKNOWN',
            **details,profile_id=(profile or {}).get('id'),diagnostics_id=(e['manifest'] or {}).get('id'),
            diagnostics_origin=(e['manifest'] or {}).get('origin'),original_YX_flow_error=None,
            flow_reason='OPTIONAL_FLOW_ERROR_NOT_SAVED',component_connectivity=6,measurement_connectivity=26,
            qualification='ENGINEERING_NOT_ACCURACY')
    absent=missing_core_anchors(rows,labels,unit['grid'])
    q=scene_state([r['QC']['state'] for r in rows if r['anchor_in_core']]+['UNKNOWN']*len(absent),available=identity_valid and not absent,profile_resolved=e['profile_ok'])
    if not identity_valid:q['reason']=e['diagnostics_reason']
    elif absent:q['reason']='QC_ANCHOR_ROSTER_INCOMPLETE'
    elif not e['profile_ok']:q['reason']=e['profile_reason']
    q.update(logit_basis='YX_SINGLE',profile_id=(profile or {}).get('id'),diagnostics_id=(e['manifest'] or {}).get('id'),
        diagnostics_origin=(e['manifest'] or {}).get('origin'),diagnostics_reason=e['diagnostics_reason'],
        limitations=['CELLPROB_SUPPORT_PARTLY_REPEATS_MASK_CONSTRUCTION','NO_AUTOMATIC_EXCLUSION'])
    q['additional_flags']=sorted({f for r in rows if r['anchor_in_core'] for f in r.get('flags',[])})
    q['anchor_roster_complete']=not absent;q['missing_anchor_ids']=absent
    if absent:q['additional_flags'].append('QC_ANCHOR_ROSTER_INCOMPLETE')
    if q['counts']['UNKNOWN']:q['additional_flags'].append('PARTIAL_OBJECT_EVIDENCE')
    return q
