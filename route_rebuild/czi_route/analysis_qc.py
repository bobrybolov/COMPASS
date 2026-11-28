"""P16 three-valued evidence; scene QC never edits masks or decides inclusion."""
import numpy as np
from .analysis_contracts import *

P16=dict(foreground_support_min=.5,raw_operational_contrast_min=1.,largest_component_fraction_min=.8,minimum_scene_objects=5,minimum_bad_objects_to_fail=3,bad_fraction_failure_threshold=.3,minimum_known_fraction_to_pass=.8)

def object_state(cp_low,raw_low,fragmented,*,warnings=False):
    # A proven BAD conjunction remains BAD when an unused disjunct is unknown.
    disj=True if raw_low is True or fragmented is True else False if raw_low is False and fragmented is False else None
    bad=False if cp_low is False or disj is False else True if cp_low is True and disj is True else None
    if bad is True:return 'BAD'
    if any(x is None for x in (cp_low,raw_low,fragmented)):return 'UNKNOWN'
    return 'WARN' if warnings or any(x is True for x in (cp_low,raw_low,fragmented)) else 'GOOD'

def scene_state(states,*,available=True,profile_resolved=True,profile=None):
    require(all(s in ('BAD','UNKNOWN','WARN','GOOD') for s in states),'QC_OBJECT_STATE','Неизвестное состояние объекта.')
    p=profile or P16;n=len(states);counts={x:states.count(x) for x in ('BAD','UNKNOWN','WARN','GOOD')};known=n-counts['UNKNOWN'];lo=counts['BAD']/n if n else None;hi=(counts['BAD']+counts['UNKNOWN'])/n if n else None;k=known/n if n else None
    if not available:state,reason='NOT_EVALUATED','INFERENCE_NOT_AVAILABLE'
    elif not profile_resolved:state,reason='INDETERMINATE','QC_PROFILE_UNRESOLVED'
    elif n<p['minimum_scene_objects']:state,reason='INDETERMINATE','EMPTY_PREDICTION' if n==0 else 'LOW_OBJECT_SUPPORT'
    elif counts['BAD']>=p['minimum_bad_objects_to_fail'] and lo>=p['bad_fraction_failure_threshold']:state,reason='FAIL','BAD_OBJECT_FRACTION'
    elif k>=p['minimum_known_fraction_to_pass'] and hi<p['bad_fraction_failure_threshold']:state,reason='PASS','PASS_WITH_FLAGS' if counts['WARN'] else None
    else:state,reason='INDETERMINATE','QC_REQUIRED_EVIDENCE_INCOMPLETE'
    return dict(state=state,reason=reason,N_anchor=n,counts=counts,known_fraction=k,bad_fraction_lower=lo,bad_fraction_upper=hi,bad_fraction_known=counts['BAD']/known if known else None,profile_qualification='ENGINEERING_NOT_ACCURACY')

def evaluate(rows,labels,unit,profile=None):
    if unit.get('logit_basis')=='YX_SINGLE':
        from .analysis_xy_qc import evaluate as xy_evaluate
        return xy_evaluate(rows,labels,unit,profile)
    basis=unit.get('logit_basis');logits=None;threshold=None
    if unit.get('diagnostic_fields'):
        with np.load(check_binding(unit['diagnostic_fields']),allow_pickle=False) as f:logits=f['cellprob_logit']
        arguments=unit.get('P09_unit',{}).get('model',{}).get('profile',{}).get('arguments',{})
        threshold=arguments.get('cellprob_threshold')
    compatible=basis=='THREE_ORIENTATION_SUM'
    if profile:
        verify_sealed(profile,'compass.analysis-qc-profile/1');require(profile['basis']==basis and profile['reference_role'] in ('TRAIN','CALIBRATION'),'QC_PROFILE_BINDING','Нужен TRAIN-derived QC профиль текущего маршрута.');compatible=True
    p=profile['thresholds'] if profile else P16
    for row in rows:
        complete=row['observed_complete'];cp=None;cpvalue=None
        if complete and compatible and logits is not None and threshold is not None:
            values=logits[labels==row['id']]
            if len(values) and np.isfinite(values).all():cpvalue=float(np.mean(values>threshold));cp=cpvalue<p['foreground_support_min']
        f=row.get('fluorescence',{});bg=f.get('background') or {};raw=f.get('context');contrast=None
        if complete and raw and raw.get('digital_endpoint_fraction')==0 and bg.get('state')=='OBSERVED' and bg.get('MAD') and bg['MAD']>0:contrast=(raw['median']-bg['median'])/(1.4826*bg['MAD'])
        low=bool(contrast<p['raw_operational_contrast_min']) if contrast is not None else None;fragmented=bool(row['largest_component_fraction_6']<p['largest_component_fraction_min']) if complete else None
        row['QC']=dict(state=object_state(cp,low,fragmented,warnings=bool(row['flags'])),CP_LOW_SUPPORT=cp,RAW_LOW_CONTRAST=low,GEOMETRY_FRAGMENTED=fragmented,cp_fg_support=cpvalue,contrast=contrast,cp_reason=None if cpvalue is not None else 'UNKNOWN_QC_PROFILE' if not compatible else 'SAVED_LOGITS_OR_THRESHOLD_MISSING',original_YX_flow_error=None,flow_reason='UNFUSED_YX_FLOW_UNAVAILABLE',component_connectivity=6,measurement_connectivity=26)
    result=scene_state([r['QC']['state'] for r in rows if r['anchor_in_core']],profile_resolved=compatible,profile=p);result['logit_basis']=basis or 'YX_SINGLE_UNQUALIFIED';return result

def project_accounting(rows):
    require(all(r['state'] in ('PASS','FAIL','INDETERMINATE','NOT_EVALUATED') for r in rows),'QC_SCENE_STATE','Неизвестное состояние сцены.')
    by_scene={}
    for row in rows:
        require(row['scene_id'] not in by_scene or by_scene[row['scene_id']]==row['state'],'QC_SCENE_DUPLICATE','Смешаны состояния разных вариантов одной сцены.')
        by_scene[row['scene_id']]=row['state']
    sets={k:sorted({r['scene_id'] for r in rows if r['state']==k}) for k in ('PASS','FAIL','INDETERMINATE','NOT_EVALUATED')};counts={k:len(v) for k,v in sets.items()};E=sum(counts.values());P=counts['PASS'];F=counts['FAIL'];U=counts['INDETERMINATE'];W=counts['NOT_EVALUATED']
    return dict(E=E,P=P,F=F,U=U,W=W,scenes=sets,F_over_E=F/E if E else None,F_over_decisive=F/(P+F) if P+F else None,decisive_coverage=(P+F)/E if E else None,unresolved_fail_fraction_bounds=[F/E,(F+U+W)/E] if E else None,bounds_kind='DETERMINISTIC_NOT_CI')
