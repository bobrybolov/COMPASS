"""One immutable TRAIN reference for all members of an experiment."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from . import experiment_comparison as E, measurement_guard_auto as H
from . import experiment_identity as I
from .analysis_contracts import TARGETS, file_hash, read, require, sealed, verify_sealed
from .core import check_cancel
from .datasets import train_role
from .measurement_guard import register_reference, validate_reference

METHOD = 'FROZEN_EXPERIMENT_TRAIN_BBOX_LINEAR_95/1'
SCOPE = 'compass.experiment-p10-scope/1'
REGISTRY_KEY = 'common_p10'


def validate_profile(profile, experiment_id, environment):
    validate_reference(profile)
    require(profile.get('automatic_method')==METHOD and profile.get('experiment_id')==experiment_id
            and profile.get('environment_kind')==environment and profile['role']=='TRAIN'
            and profile.get('comparative') is True and set(profile['D95_xyz_um'])==set(TARGETS)
            and all(profile['D95_xyz_um'].values()) and len(profile['training_projects'])>=2,
            'COMMON_P10_REFERENCE','Нужен общий эталон P10 этого эксперимента и среды.')
    refs=[]
    support={t:[0,0] for t in TARGETS}
    for basis in profile['training_projects'].values():
        rows=basis['training_sources']
        require(basis['biological_unit_id'] and all(row['target'] in TARGETS and train_role(row['role'])
                and type(row['complete_objects']) is int and row['complete_objects']>=0 for row in rows),
                'COMMON_P10_REFERENCE','Нарушено происхождение поканальной TRAIN-разметки.')
        by_target={t:[r for r in rows if r['target']==t] for t in TARGETS}
        for target,group in by_target.items():
            require(len(group)>=2 and len({r['scene_id'] for r in group})==len(group),
                    'COMMON_P10_REFERENCE','Неполная или повторная опись TRAIN.')
            support[target][0]+=sum(r['complete_objects'] for r in group)
            support[target][1]+=sum(r['complete_objects']>0 for r in group)
        require(len({tuple(sorted(r['scene_id'] for r in group)) for group in by_target.values()})==1,
                'COMMON_P10_REFERENCE','Поканальные наборы TRAIN различаются.')
        refs.extend(row['reference_id'] for row in rows)
    require(sorted(refs)==profile['source_ids'] and len(set(refs))==len(refs)
            and all(v==[profile['support'][t]['objects'],profile['support'][t]['scenes']] for t,v in support.items()),
            'COMMON_P10_REFERENCE','Опись TRAIN не согласуется с числом полных объектов.')
    return profile


def active(root,base,state,environment):
    ref=state.get(REGISTRY_KEY,{}).get(environment)
    if ref is None:
        return None
    profile=E.load(root,ref,'compass.guard-reference/1')
    return validate_profile(profile,base['experiment_id'],environment)


def _member(root,base,state,source_id):
    ref=state['aliases'].get(source_id)
    if ref is None:
        identities=base.get('_identities') or {}
        target=I.resolve(identities,source_id)
        origin=identities.get('aliases',{}).get(source_id)
        return target,base['projects'].get(target),(
            dict(id=origin['proof']['id']) if origin and origin.get('proof') else None)
    alias=E.load(root,ref,'compass.experiment-project-alias/1')
    target=alias['registered_project_id']
    member=base['projects'].get(target)
    require(alias['source_project_id']==source_id and member
            and member['biological_unit_id']==alias['biological_unit_id'],
            'COMMON_P10_PROJECT','Исторический UUID относится к другому животному.')
    return target,member,alias


def scope_for(profile,root,base,state,source_id,environment):
    validate_profile(profile,base['experiment_id'],environment)
    pid,member,alias=_member(root,base,state,source_id)
    if not member or member['archived'] or member['environment']!=environment:
        return None
    return sealed(dict(schema=SCOPE,experiment_id=base['experiment_id'],environment=environment,
                       project_id=pid,source_project_id=source_id,biological_unit_id=member['biological_unit_id'],
                       reference_id=profile['id'],alias_id=alias['id'] if alias else None))


def scoped(root,base,state,source_id,environment):
    profile=active(root,base,state,environment)
    scope=scope_for(profile,root,base,state,source_id,environment) if profile else None
    return (profile,scope) if scope else None


def resolve(root,source_id,environment):
    base=E.M.read(root)
    return scoped(root,base,E.read_registry(root,base),source_id,environment)


def validate_scope(profile,scope,project_ids,environment):
    require(scope is not None and environment in ('REAL','SYNTHETIC'),'COMMON_P10_SCOPE','Не закреплена область общего P10.')
    scope=verify_sealed(scope,SCOPE)
    validate_profile(profile,scope['experiment_id'],environment)
    require(scope['environment']==environment and scope['reference_id']==profile['id']
            and scope['source_project_id'] in project_ids and scope['biological_unit_id']
            and (scope['source_project_id']==scope['project_id'] or scope.get('alias_id')),
            'COMMON_P10_SCOPE','Общий P10 не привязан к исходному проекту.')
    return scope


def _archived(root,base,state,pid,directory,boundary):
    """Recover only the historical GT files named by an admitted P10 publication."""
    from .sections import SectionGeometry
    from .xy_volume_check import reference

    paths=sorted(Path(directory).glob('*/*/reference.json'))
    require(paths and len(paths)<=512,'COMMON_P10_ARCHIVE','Выберите архив поканальных TRAIN-эталонов.')
    pins={}
    for path in paths:
        boundary()
        require(path.resolve().is_relative_to(Path(directory).resolve()) and not path.is_symlink()
                and path.stat().st_size<=1024**2,'COMMON_P10_ARCHIVE','Недопустимый файл описи TRAIN.')
        sha=file_hash(path)
        require(sha not in pins,'COMMON_P10_ARCHIVE','Повтор описи TRAIN.')
        pins[sha]=path
    bundle=verify_sealed(read(H.KNOWN_BINDINGS),'compass.historical-guard-bindings/1')
    candidates=[entry for entry in bundle['snapshots'].values()
                if entry.get('authority',{}).get('kind')=='SOURCE_PLAN'
                and sorted(entry['profile']['source_ids'])==sorted(pins)]
    require(len(candidates)==1,'COMMON_P10_ARCHIVE','Описи TRAIN не совпали с закреплённым архивным P10.')
    entry=verify_sealed(candidates[0],H.BINDING)
    old=validate_reference(entry['profile'])
    source=entry['source_project_id']
    canonical,member,alias=_member(root,base,state,source)
    require(canonical==pid and member['environment']=='REAL' and old['environment_kind']=='REAL',
            'COMMON_P10_PROJECT','Архив TRAIN другого животного.')
    if alias:
        require(alias.get('numeric_id')==entry['numeric_id'],'COMMON_P10_ARCHIVE',
                'Архив P10 относится к другой редакции UUID.')
    known={(row['scene_id'],row['target']) for row in (alias or {}).get('addresses',())}
    rows,sources,scenes=[],[],defaultdict(set)
    for sha,path in sorted(pins.items()):
        boundary()
        manifest=read(path)
        scene,target=manifest['scene_id'],manifest['target']
        require(manifest['role']=='TRAIN' and manifest['project_id']==source
                and manifest['environment_kind']=='REAL' and target in TARGETS and scene not in scenes[target]
                and (not alias or (scene,target) in known),
                'COMMON_P10_ARCHIVE','Чужой, повторный или CHECK-манифест в архиве TRAIN.')
        require(file_hash(path)==sha,'COMMON_P10_ARCHIVE','Опись TRAIN изменилась.')
        v,labels,support=reference(path,manifest)
        require(file_hash(path)==sha,'COMMON_P10_ARCHIVE','Опись TRAIN изменилась во время чтения.')
        g=v['grid']
        geometry=SectionGeometry(tuple(g['shape_zyx']),tuple(g['spacing_zyx_um']),tuple(g['source_z']))
        objects=H._objects(labels,support,geometry,scene,target)
        sources.append(dict(scene_id=scene,target=target,role='TRAIN',reference_id=sha,
                            labels_sha256=v['files']['labels.ome.tif'],support_sha256=v['files']['support.ome.tif'],
                            source_z=list(geometry.source_z),spacing_zyx_um=list(geometry.spacing),
                            complete_objects=sum(r['observed_complete'] for r in objects)))
        rows.extend(objects)
        scenes[target].add(scene)
    reproduced=register_reference(rows,name='Проверка архивного P10',role='TRAIN',source_ids=sorted(pins))
    require(len({tuple(sorted(v)) for v in scenes.values()})==1
            and reproduced['D95_xyz_um']==old['D95_xyz_um'] and reproduced['support']==old['support'],
            'COMMON_P10_ARCHIVE','Маски не воспроизвели закреплённый архивный P10.')
    basis=dict(kind='VERIFIED_HISTORICAL_TRAIN',old_reference_id=old['id'],source_project_id=source,
               alias_id=alias['id'] if alias else None,training_sources=sources)
    return rows,basis


def prepare(root,base,state,project_ids,environment,*,archives=None,cancel=None,progress=lambda *_:None):
    """Fit LINEAR_95 to complete masks of the declared, frozen TRAIN roster."""
    ids=sorted(set(project_ids))
    require(len(ids)==len(project_ids) and len(ids)>=2 and environment in ('REAL','SYNTHETIC')
            and set(archives or {})<=set(ids),'COMMON_P10_ROSTER','Нужны как минимум два разных проекта одного эксперимента.')
    projects=base['projects']
    require(all(p in projects and not projects[p]['archived'] and projects[p]['environment']==environment for p in ids)
            and len({projects[p]['biological_unit_id'] for p in ids})==len(ids),
            'COMMON_P10_ROSTER','Для калибровки нужны разные животные одной среды.')
    population,bases=[],{}
    for i,pid in enumerate(ids):
        check_cancel(cancel)
        progress('TRAIN для общего P10',i,len(ids))
        project=projects[pid]
        archive=(archives or {}).get(pid)
        if archive:
            require(environment=='REAL','COMMON_P10_ARCHIVE','Архив реальной разметки нельзя использовать для SYN.')
            objects,basis=_archived(root,base,state,pid,archive,lambda:check_cancel(cancel))
        else:
            local,status,objects=H.project_training(project['directory'],pid,environment,
                boundary=lambda:check_cancel(cancel))
            require(status['state']=='READY' and len(status['train_scenes'])>=2,
                    'COMMON_P10_TRAIN_REQUIRED',
                    f"Для {project['biological_unit_id']} нужны полные подтверждённые TRAIN по трём каналам.",
                    project_id=pid,channels=status['channels'],reason=status['reason'])
            basis=dict(kind='CURRENT_FROZEN_TRAIN',source_sample_id=status['sample_id'],
                       source_project_id=status['project_id'],training_sources=local['training_sources'])
        require(all(train_role(r['role']) for r in basis['training_sources']),
                'CHECK_FIREWALL','CHECK не участвует в закреплении P10.')
        bases[pid]=dict(basis,biological_unit_id=project['biological_unit_id'])
        population.extend(dict(obj,scene_id=pid+':'+obj['scene_id']) for obj in objects)
    refs=[r['reference_id'] for p in bases.values() for r in p['training_sources']]
    require(len(set(refs))==len(refs),'COMMON_P10_ROSTER','Одна TRAIN-разметка подключена несколько раз.')
    raw=register_reference(population,name='Общий P10 эксперимента',role='TRAIN',source_ids=refs,comparative=True)
    profile=sealed(dict(raw,automatic_method=METHOD,experiment_id=base['experiment_id'],
                        environment_kind=environment,training_projects=bases))
    progress('TRAIN для общего P10',len(ids),len(ids))
    return validate_profile(profile,base['experiment_id'],environment)


def activate(root,profile,*,expected):
    """Persist an exact prepared reference through the experiment's normal writer."""
    environment=profile['environment_kind']
    def register(manager,draft):
        validate_profile(profile,manager['experiment_id'],environment)
        for pid,basis in profile['training_projects'].items():
            actual,member,alias=_member(root,manager,draft,basis['source_project_id'])
            require(actual==pid and member and not member['archived'] and member['environment']==environment
                    and member['biological_unit_id']==basis['biological_unit_id']
                    and (alias['id'] if alias else None)==basis.get('alias_id'),
                    'COMMON_P10_ROSTER','Изменились проекты подготовленного эталона P10.')
        pinned=draft.setdefault(REGISTRY_KEY,{})
        if environment in pinned:
            require(pinned[environment]['id']==profile['id'],'COMMON_P10_ALREADY_FROZEN',
                    'У эксперимента уже закреплён другой общий P10.')
        else:
            pinned[environment]=E.store(root,'guard-references',profile)
    E.update(root,expected,register)
    return profile


def freeze(root,project_ids,environment,*,archives=None,cancel=None,progress=lambda *_:None):
    """One-time activation. Adding projects never replaces a frozen reference."""
    base=E.M.read(root)
    state=E.read_registry(root,base)
    existing=active(root,base,state,environment)
    if existing:
        return existing
    profile=prepare(root,base,state,project_ids,environment,archives=archives,cancel=cancel,progress=progress)
    check_cancel(cancel)
    return activate(root,profile,expected=E.revisions(base,state))
