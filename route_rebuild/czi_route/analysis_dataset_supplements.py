"""Attach additional evidence to an immutable Analysis and its confirmed cohort."""
from .analysis_contracts import TARGETS, check_binding, read, require, verify_sealed
from .analysis_domains import validate_tissue
from .analysis_xy_qc_contracts import (DIAGNOSTICS, XY_PROFILES, diagnostics, profile_for,
                                       set_profile, validate_profile)


def resolve(plan, files, *, boundary=lambda:None):
    """Files may arrive independently and carry their own versioned contracts."""
    units={(u['scene_id'],u['target']):u for u in plan['units']}
    additions={};seen=set()
    for ref in files:
        boundary()
        value=read(check_binding(ref))
        require(isinstance(value,dict),'DATASET_SUPPLEMENT_SCHEMA','Нужен manifest дополнения.')
        schema=value.get('schema')
        if schema=='compass.analysis-tissue/1':
            key='tissue'
            require(key not in seen,'DATASET_SUPPLEMENT_DUPLICATE','Выберите одну редакцию опоры ткани.')
            validate_tissue(value,plan['units'],boundary=boundary)
            additions[key]=value
        elif schema in XY_PROFILES:
            validate_profile(value)
            require(value['project_id']==plan['project_id'],'DATASET_SUPPLEMENT_PROJECT','Профиль P16 другого проекта.')
            key='P16:'+value['target']
            require(key not in seen,'DATASET_SUPPLEMENT_DUPLICATE','Выберите один профиль P16 на канал.')
            set_profile(additions,value)
        elif schema==DIAGNOSTICS:
            verify_sealed(value,DIAGNOSTICS)
            b=value['binding'];u=units.get((b['scene_id'],b['target']))
            require(u and b['project_id']==plan['project_id'],'DATASET_SUPPLEMENT_PROJECT','Диагностика другой сцены или проекта.')
            key=u['key']
            require(key not in seen,'DATASET_SUPPLEMENT_DUPLICATE','Выберите одну диагностику на единицу.')
            diagnostics({**u,'qc_diagnostics':ref},arrays=False)
            additions.setdefault('xy_qc_diagnostics',{})[key]=ref
        else:
            require(False,'DATASET_SUPPLEMENT_SCHEMA','Выберите профиль ткани, XY P16 или manifest диагностики.')
        seen.add(key)
    return additions


def effective_profiles(plan, additions):
    """Merge per channel. A legacy AF488 profile remains a valid attachment."""
    profiles=dict(plan['profiles'])
    for key in ('xy_qc_profiles','xy_qc_diagnostics'):
        if key in profiles or key in additions:
            profiles[key]={**profiles.get(key,{}),**additions.get(key,{})}
    if 'tissue' in additions:profiles['tissue']=additions['tissue']
    if 'route_qc' in additions:set_profile(profiles,additions['route_qc'])
    return profiles


def status(plan, request):
    additions=request.get('supplements',{})
    profiles=effective_profiles(plan,additions)
    tissue=profiles.get('tissue') or {}
    scene_ids={u['scene_id'] for u in plan['units']}
    available=scene_ids if tissue.get('kind')=='WHOLE_DOMAIN_TISSUE' else scene_ids & set(tissue.get('scenes',{}))
    yield dict(kind='TISSUE',profile_id=tissue.get('id'),source=tissue.get('kind'),
        authority=tissue.get('authority'),uncertainty=tissue.get('uncertainty'),
        ready=len(available),expected=len(scene_ids),missing_scenes=sorted(scene_ids-available),
        state='REGISTERED' if available==scene_ids else 'PARTIAL' if available else 'MISSING',
        reason=None if available==scene_ids else 'TISSUE_SCENE_MISSING' if available else 'TISSUE_SUPPORT_UNKNOWN')
    refs=profiles.get('xy_qc_diagnostics',{})
    for target in TARGETS:
        units=[u for u in plan['units'] if u['target']==target]
        profile=profile_for(profiles,dict(target=target,logit_basis='YX_SINGLE'))
        available=sum(bool(refs.get(u['key']) or u.get('qc_diagnostics')) for u in units)
        yield dict(kind='P16',target=target,profile_id=(profile or {}).get('id'),ready=available,
            expected=len(units),state='REGISTERED' if profile and available==len(units) else 'PARTIAL' if profile or available else 'MISSING',
            reason='QC_PROFILE_UNRESOLVED' if not profile else 'QC_DIAGNOSTICS_MISSING' if available<len(units) else None)
