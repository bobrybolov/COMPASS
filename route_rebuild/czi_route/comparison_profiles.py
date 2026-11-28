"""Recover the submitted profile, never refit it on CHECK or current predictions."""
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,digest,require

def archive(root,profile,project_id):
    root=Path(root);require(profile.get('schema') in ('compass.adaptive-validation-profile/1','compass.adaptive-validation-profile/2') and profile.get('CHECK_used') is False,'ABC_PROFILE','Нужен submitted TRAIN-only профиль.')
    route=dict(schema='compass.project-route-profiles/1',project_id=project_id,frozen_before_CHECK=True,targets=profile['targets'])
    if profile.get('automation'):
        require(profile['automation']['project_id']==project_id and digest(route)==profile['source_route_profiles_sha256'],'ABC_PROFILE','Профиль принадлежит другому проекту.')
    output={}
    for name,value in [('validation-profile.json',profile),('route-profiles.json',route)]:
        p=root/'.compass-model-return'/name
        if p.exists():require(read_json(p)==value,'ABC_PROFILE_CHANGED','Frozen профиль уже существует с другими bytes.')
        else:atomic_json(p,value)
        output[name]=dict(file=str(p.relative_to(root)),sha256=file_hash(p))
    return output

def resolve(models_path,context):
    models_path=Path(models_path);models=read_json(models_path);project_id=context['snapshot']['project_id']
    expected=models.get('provenance',{}).get('training_input',{}).get('profile_sha256')
    if not expected:
        # Fixed50 archives may have an explicit historical route profile. Never
        # synthesize one from CHECK or reinterpret these weights as adaptive.
        p=context.get('route_profiles_path')
        require(p,'ABC_PROFILE_UNAVAILABLE','В старом fixed50-наборе нет профиля. Укажите исходный frozen TRAIN-профиль применения.')
        route=read_json(p);require(route.get('schema')=='compass.project-route-profiles/1' and route.get('project_id')==project_id and route.get('frozen_before_CHECK') is True,'ABC_PROFILE','Нужен исходный frozen профиль этого проекта.')
        return route,dict(schema='LEGACY_FIXED50_ROUTE_PROFILE',sha256=file_hash(Path(p)),CHECK_used=False)
    candidates=[];saved=models.get('frozen_profiles',{})
    historical=context.get('validation_profile_path') or context.get('route_profiles_path')
    if historical:candidates.append(Path(historical))
    if saved:
        from .remote_receive import safe_path
        for d in saved.values():require(file_hash(safe_path(models_path.parent,d['file']))==d['sha256'],'ABC_PROFILE_CHANGED','Изменились сохранённые настройки моделей.')
        candidates.append(models_path.parent/saved['validation-profile.json']['file'])
    candidates.extend((Path(context['directory'])/'training/adaptive_profiles').glob('*/*/validation-profile.json'))
    for p in candidates:
        v=read_json(p)
        if digest(v)==expected:
            archive(models_path.parent,v,project_id)
            return dict(schema='compass.project-route-profiles/1',project_id=project_id,frozen_before_CHECK=True,targets=v['targets']),v
    require(False,'ABC_PROFILE_UNAVAILABLE','Не найден точный профиль исходного обучения. Получите его вместе с моделями с исходного сервера.')
