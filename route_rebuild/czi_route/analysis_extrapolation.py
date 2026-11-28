"""Observed support and an explicit 40-um model; no stereological inference."""
import math
import numpy as np
from .analysis_contracts import *


def _number(value, *, positive=False):
    return type(value) in (int,float) and math.isfinite(value) and (value>0 if positive else value>=0)


def target_volume(profile):
    """A declared constant area or a registered piecewise-linear A(z) integral."""
    if not profile.get('area_varies_with_z'):
        area=profile.get('target_area_um2')
        return (area*40.,area,'CONSTANT_AREA_TIMES_40_UM',None) if _number(area,positive=True) else (None,None,None,'TARGET_AREA_REQUIRED')
    samples=profile.get('area_by_depth')
    if samples:
        z=[r.get('z_um') for r in samples];a=[r.get('area_um2') for r in samples]
        if len(z)<2 or not all(_number(x) for x in z+a) or z[0]!=0 or z[-1]!=40 or any(y<=x for x,y in zip(z,z[1:])):
            return None,None,None,'A_Z_MUST_COVER_0_TO_40_UM_WITH_INCREASING_DEPTH'
        if not profile.get('source_hashes') and profile.get('kind')!='WHAT_IF':return None,None,None,'REGISTERED_A_Z_EVIDENCE_REQUIRED'
        value=sum((v+w)*.5*(y-x) for x,y,v,w in zip(z,z[1:],a,a[1:]))
        return (value,value/40.,'PIECEWISE_LINEAR_REGISTERED_A_Z',None) if value>0 else (None,None,None,'EMPTY_TARGET_VOLUME')
    value=profile.get('target_volume_um3')
    if not _number(value,positive=True) or not profile.get('target_volume_authority') or not profile.get('source_hashes'):
        return None,None,None,'REGISTERED_A_Z_INTEGRAL_REQUIRED'
    return value,value/40.,'REGISTERED_VOLUME_INTEGRAL',None


def extrapolate(observed,profile=None):
    output=dict(schema='compass.analysis-extrapolation/1',nominal_target_thickness_um=40.,observed=observed,scientific_qualification=False,scope='FIELD_INSTANCES_NOT_WHOLE_ORGAN')
    def unsupported(reason):return dict(output,state='UNSUPPORTED',reason=reason,Nhat_40=None,Vhat_mask_40=None,Jhat_40=None,endpoint_reasons={k:reason for k in ('Nhat_40','Vhat_mask_40','Jhat_40')})
    if not profile:return unsupported('UNSUPPORTED_REPRESENTATIVENESS')
    verify_sealed(profile,'compass.analysis-extrapolation-profile/1');volume=observed.get('counting_volume_um3');kind=profile.get('kind');mapping=profile.get('domain_correspondence');basis=profile.get('representativeness')
    require(kind in ('SUPPORTED_TRANSFER','WHAT_IF'),'ANALYSIS_40_PROFILE','Неизвестная модель переноса.')
    if kind=='SUPPORTED_TRANSFER':
        expected=profile.get('observed_bindings',{}).get(str(observed.get('scene_id'))+'|'+str(observed.get('target')),{})
        if not observed.get('physical_domain_sha256') or expected.get('physical_domain_sha256')!=observed['physical_domain_sha256']:return unsupported('TRANSFER_PHYSICAL_SUPPORT_BINDING_REQUIRED')
        keys=('project_id','grid_sha256','guard_reference_id','tissue_profile_id')
        if not profile.get('source_hashes') or not expected or any(expected.get(k)!=observed.get(k) or observed.get(k) is None for k in keys):return unsupported('TRANSFER_OBSERVED_DOMAIN_BINDING_UNCONFIRMED')
    if not _number(volume,positive=True) or not mapping or not basis:return unsupported('TARGET_AREA_DOMAIN_OR_REPRESENTATIVENESS_MISSING')
    V,area,integration,reason=target_volume(profile)
    if reason:return unsupported(reason)
    if not math.isfinite(V):return unsupported('TARGET_VOLUME_NUMERIC_RANGE_UNSUPPORTED')
    gradient=profile.get('density_multiplier',1.);require(_number(gradient),'ANALYSIS_40_PROFILE','Неверный сценарный множитель.')
    ratio=V/volume
    if not math.isfinite(ratio):return unsupported('TRANSFER_NUMERIC_RANGE_UNSUPPORTED')
    values=dict(Nhat_40=observed.get('N'),Vhat_mask_40=observed.get('mask_volume_um3'),Jhat_40=observed.get('J_raw'))
    reasons=dict(Nhat_40=observed.get('count_reason') or 'COUNTING_COHORT_UNSUPPORTED',Vhat_mask_40='MASK_OCCUPANCY_UNAVAILABLE',Jhat_40='NATIVE_DOMAIN_SIGNAL_UNAVAILABLE')
    def endpoints(factor):
        out={};why={}
        for name,value in values.items():
            valid=type(value) in (int,float) and math.isfinite(value) and (name=='Jhat_40' or value>=0)
            estimate=value*factor if valid else None
            out[name]=estimate if estimate is not None and math.isfinite(estimate) else None;why[name]=None if out[name] is not None else reasons[name] if not valid else 'TRANSFER_NUMERIC_RANGE_UNSUPPORTED'
        return out,why
    estimates,why=endpoints(ratio*gradient);scenarios=[]
    for s in profile.get('scenarios',[]):
        mult=s.get('density_multiplier');vmult=s.get('target_volume_multiplier',1.)
        require(s.get('name') and _number(mult) and _number(vmult,positive=True),'ANALYSIS_40_PROFILE','Нужны конечные явно объявленные множители.')
        v,w=endpoints(ratio*mult*vmult);scenarios.append(dict(name=s['name'],density_multiplier=mult,target_volume_multiplier=vmult,**v,endpoint_reasons=w,scope='DECLARED_SENSITIVITY_NOT_CONFIDENCE_INTERVAL'))
    if not any(v is not None for v in estimates.values()):return unsupported('NO_SUPPORTED_OBSERVED_ENDPOINT')
    return dict(output,state='EXTRAPOLATED',reason='WHAT_IF_NOT_VALIDATED_TRANSFER' if kind=='WHAT_IF' else None,profile_id=profile['id'],kind=kind,target_volume_um3=V,target_area_um2=profile.get('target_area_um2'),target_mean_area_um2=area,target_volume_integration=integration,model_assumptions=basis,domain_correspondence=mapping,gradient_multiplier=gradient,**estimates,endpoint_reasons=why,scenarios=scenarios,shrinkage=profile.get('shrinkage'),shrinkage_application='NOT_APPLIED; OBSERVED_AND_TARGET_MUST_USE_SAME_REGISTERED_PHYSICAL_UNITS',sampling=profile.get('sampling'),uncertainty='MODEL_SCENARIO_NOT_CELL_BASED_CI')


def project_rows(plan,results,cohort):
    rows=[]
    for u in plan['units']:
        if u['key'] not in results or u['scene_id'] not in cohort['included_scenes']:continue
        r=results[u['key']];domain=r['domains'].get('T_COMMON') or r['domains'].get('COMMON_ROI') or r['domains'].get('GUARD') or r['domains']['ROI'];s=domain['summary'];raw=r['domain_signals'].get(domain['name'],{});count_ok=domain['name'] in ('T_COMMON','COMMON_ROI','GUARD') and domain.get('count_supported',True)
        support=identity(dict(grid=u['grid'],support_sha256=(u.get('support') or {}).get('sha256','VERIFIED_RECTANGULAR_P09'),frame=domain['frame'],tissue_profile_id=domain.get('tissue_profile_id'),guard_reference_id=domain.get('guard_reference_id')))
        observed=dict(project_id=plan['project_id'],scene_id=u['scene_id'],target=u['target'],grid_sha256=identity(u['grid']),guard_reference_id=(plan['profiles'].get('guard') or {}).get('id'),tissue_profile_id=(plan['profiles'].get('tissue') or {}).get('id'),physical_domain_sha256=support,frame=domain['frame'],cohort_id=cohort['id'],N=s['count'] if count_ok else None,count_reason=None if count_ok else domain.get('reason') or 'GUARDED_COUNT_UNAVAILABLE',counting_volume_um3=s['volume_um3'],mask_volume_um3=s['mask_volume_um3'],J_raw=((raw.get('statistics') or {}).get('mask') or {}).get('J_raw'),domain_id=domain['id'],domain_name=domain['name'],occupancy_scope='ALL_VISIBLE_MASK_PARTS_IN_NAMED_DOMAIN_INCLUDING_CENSORED',signal_scope='NATIVE_MASK_IN_SAME_DOMAIN',nominal_core_z_support_um=r['geometry']['nominal_core_z_support_um'],first_last_core_center_span_um=r['geometry']['first_last_core_center_span_um'],guard_depth_um=(r['guard']['frame']['upper_xyz_um'][2]-r['guard']['frame']['lower_xyz_um'][2]) if r['guard'].get('frame') and not r['guard']['frame']['empty'] else None)
        rows.append(dict(unit_key=u['key'],target=u['target'],scene_id=u['scene_id'],analysis_group=u['analysis_group'],cohort_id=cohort['id'],**extrapolate(observed,plan['profiles'].get('extrapolation'))))
    return rows
