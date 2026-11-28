"""Versioned per-channel morphology / joint features, with lost-case reasons."""
import math
import numpy as np
from .analysis_contracts import *

FEATURES=[('volume_um3','um3','log',1.),('axis_ratio_L1_L2','1','identity',1.),('axis_ratio_L2_L3','1','identity',1.),('bbox_extent','1','identity',1.),('acquired_Z','planes','log',1.),('sphericity','1','identity',1.)]
JOINT=[('q_net','ADU','arcsinh',100.),('internal_spread','ADU','arcsinh',100.),('background_contrast','1','arcsinh',1.)]

def feature_rows(objects,target,*,joint=False,reference=False,definitions=None):
    frozen=definitions is not None;definitions=[(d['name'],d['unit'],d['transform'],d['reference_scale']) for d in definitions] if frozen else FEATURES+(JOINT if joint else []);rows=[];lost=[];items=[];omitted=[]
    for row in objects:
        if row['target']!=target:continue
        reason=None
        if not row['observed_complete']:reason='OBJECT_CENSORED'
        elif row.get('guard',{}).get('eligible') is not True:reason='OBJECT_NOT_GUARDED'
        elif reference and row.get('role')=='CHECK':reason='CHECK_CANNOT_FIT_REFERENCE'
        c=row['context'];f=row.get('fluorescence',{});net=(f.get('net') or {}).get('context');raw=f.get('context');bg=f.get('background') or {};surface=row.get('surface',{})
        values=dict(volume_um3=c['volume_um3'],axis_ratio_L1_L2=c['axis_ratio_L1_L2'],axis_ratio_L2_L3=c['axis_ratio_L2_L3'],bbox_extent=c['bbox_extent'],acquired_Z=len(c['occupied_source_z']),sphericity=surface.get('sphericity'))
        if joint:
            values.update(q_net=(net or {}).get('q_net'),internal_spread=raw['P90']-raw['P10'] if raw else None,background_contrast=(raw['median']-bg['median'])/(1.4826*bg['MAD']) if raw and bg.get('MAD') and bg.get('state')=='OBSERVED' else None)
            if not row.get('acquisition_family'):reason=reason or 'ACQUISITION_COMPARABILITY_UNKNOWN'
            if raw and raw.get('digital_endpoint_fraction',0)>0:reason=reason or 'CENSORED_HIGH_SIGNAL_JOINT_FEATURE_UNQUALIFIED'
        item=dict(object_key=row['object_key'],scene_id=row['scene_id'],source_file_id=row['source_file_id'],analysis_group=row.get('analysis_group'),environment_kind=row.get('environment_kind','UNKNOWN'),acquisition_family=row.get('acquisition_family'),values=values,role=row.get('role','PROJECT'),reason=reason)
        items.append(item)
    if reference and not frozen:
        optional=set(recipe()['clusters'].get('optional_reference_features',[]));eligible=[r for r in items if r['reason'] is None]
        if eligible:
            omitted=[dict(feature=d[0],reason='OPTIONAL_FEATURE_HAS_NO_NUMERIC_REFERENCE_SUPPORT') for d in definitions if d[0] in optional and not any(r['values'].get(d[0]) is not None and np.isfinite(r['values'][d[0]]) for r in eligible)]
            definitions=[d for d in definitions if d[0] not in {x['feature'] for x in omitted}]
    for item in items:
        missing=[name for name,_,_,_ in definitions if item['values'].get(name) is None or not np.isfinite(item['values'][name])]
        if missing:item['reason']=item['reason'] or 'MISSING_FEATURE:'+','.join(missing)
        (lost if item['reason'] else rows).append(item)
    families=sorted({r['acquisition_family'] for r in rows if r['acquisition_family']});environments=sorted({r['environment_kind'] for r in rows+lost})
    if joint and len(families)>1:
        lost.extend([dict(r,reason='ACQUISITION_FAMILIES_NOT_COMPARABLE') for r in rows]);rows=[]
    return dict(schema='compass.analysis-features/1',target=target,mode='MORPHOLOGY_FLUORESCENCE' if joint else 'MORPHOLOGY',definitions=[dict(name=n,unit=u,transform=t,reference_scale=s) for n,u,t,s in definitions],omitted_reference_features=omitted,rows=rows,lost=lost,expected=len(rows)+len(lost),complete_cases=len(rows),acquisition_families=families,data_environments=environments,missing_policy='COMPLETE_CASES_NO_IMPUTATION',reference=bool(reference))

def transform(values,definitions):
    columns=[]
    for d in definitions:
        x=np.asarray([r[d['name']] for r in values],float)/d['reference_scale']
        require(np.isfinite(x).all(),'CLUSTER_FEATURE','Признак не конечен.')
        if d['transform']=='log':require((x>0).all(),'CLUSTER_FEATURE','Log требует положительный размер.');x=np.log(x)
        elif d['transform']=='arcsinh':x=np.arcsinh(x)
        columns.append(x)
    return np.stack(columns,axis=1)
