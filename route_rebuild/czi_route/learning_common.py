"""D11 common weights and exact shared policy closure, distinct from local runs."""
import copy,uuid
from pathlib import Path
from .core import TARGETS,atomic_json,file_hash
from .remote_contracts import digest,read_json,require
from . import experiment_manager as E


def capture_json(root,value):
    path=Path(root)/'incoming'/(str(uuid.uuid4())+'.json');atomic_json(path,value)
    try:return E.capture(root,path)
    finally:path.unlink(missing_ok=True)


def _af488_prepared_window(directory, records, sid, row, generation, plan, folder):
    from .datasets import inside
    from .prepared import validate_binding
    from .reference_windows import current_core
    scene = records.get(('scene',sid))
    require(scene,'WAIT_COMMON_PREPARATION_LINEAGE','Нет исходной сцены подготовки W.',scene=sid)
    window = records.get(('window',sid))
    core = current_core(scene,window)
    method = window.get('method')
    inputs = plan['binding']['inputs']
    frozen_scene, frozen_window = inputs['scene'], inputs['window']
    keys = ('id','source_sha256','source_z','selectors','channel_map','shape_yx','spacing_xyz_um')
    require(isinstance(method,str) and method.startswith('P03/')
            and frozen_window.get('method')==method and current_core(frozen_scene,frozen_window)==core
            and frozen_window.get('processing_source_z')==window.get('processing_source_z')
            and all(frozen_scene.get(key)==scene.get(key) for key in keys),
            'AF488_PREPARATION_WINDOW_CHANGED','План P05 относится к другому исходнику или окну P03.',scene=sid)
    _, prepared_core = validate_binding(row['manifest'],scene,strict=True)
    require(prepared_core==core and generation['state']=='COMPLETE',
            'AF488_PREPARATION_WINDOW_CHANGED','Нужна завершённая P05 на текущем окне P03.',scene=sid)
    path = inside(directory,row['artifact']['path'])
    publication = folder/'publication'/'publication.json'
    require(path.is_file() and publication.is_file(),'WAIT_COMMON_PREPARATION_LINEAGE',
            'Отсутствуют W или квитанция завершения P05.',scene=sid)
    receipt = read_json(publication)
    require(receipt.get('schema')=='czi-route.preparation-publication-checks/1'
            and receipt.get('binding_hash')==plan['binding_hash']
            and receipt.get('manifest')==row['manifest']
            and receipt.get('arrays_sha256')==row['artifact']['sha256']
            and receipt.get('files',{}).get('prepared.npz')==row['artifact']['sha256'],
            'WAIT_COMMON_PREPARATION_LINEAGE','Артефакт W не связан с завершённой P05.',scene=sid)
    return method


def preparation(experiment,project_ids,*,af488=False,scene_scope=None,records_by_project=None,snapshot=None):
    v=snapshot if snapshot is not None else E.read(experiment);policies=[];bindings=[];window_methods=set()
    for pid in sorted(project_ids):
        member=v['projects'][pid]
        if member['environment']=='SYNTHETIC':
            policies.append(dict(fixture='PROCESSED_SYN_W_NOT_REAL_P05'))
            bindings.append(dict(project_id=pid,state='SYNTHETIC',biological_n_added=0));continue
        records=(records_by_project or {}).get(pid)
        if records is None:
            snap,_=E.project_snapshot(member['directory']);records={(r['kind'],r['id']):r['value'] for r in snap['records']}
        prepared=sorted((sid,r) for (kind,sid),r in records.items()
                        if kind=='prepared' and (scene_scope is None or sid in scene_scope))
        require(prepared,'WAIT_COMMON_PREPARATION','Нет закреплённой подготовки проекта '+member['biological_unit_id'])
        from .preparation_run import checked_plan
        for sid,row in prepared:
            require(not row.get('stale') and row.get('generation_id') and ('preparation_run',row['generation_id']) in records,
                    'WAIT_COMMON_PREPARATION_LINEAGE','Для общего сравнения нужна проверяемая история функции P05; старый импорт сам её не подтверждает.')
            generation=records[('preparation_run',row['generation_id'])]
            folder=Path(member['directory'])/generation['path']
            if af488:
                from .datasets import inside
                folder=inside(member['directory'],generation['path'])
            plan=checked_plan(folder,generation['plan_sha256']);b=plan['binding']
            if af488:
                window_methods.add(_af488_prepared_window(member['directory'],records,sid,row,generation,plan,folder))
            policy={k:copy.deepcopy(b[k]) for k in ('profile','specification','code','backends','runtime','roles')}
            policy['frozen_references']=b['inputs'].get('frozen_references',{})
            policies.append(policy);bindings.append(dict(project_id=pid,scene_id=sid,prepared_sha256=digest(row),generation_plan_sha256=generation['plan_sha256']))
            if af488:
                bindings[-1]['window_sha256']=digest(records['window',sid])
    require(policies and len({digest(p) for p in policies})==1,'COMMON_PREPARATION_MISMATCH','У проектов различаются функции подготовки, frozen references или вычислительная среда.')
    result=dict(schema='compass.experiment-preparation-conditions/1',frozen=True,policy=policies[0],bindings=bindings,
                CHECK_used=False,scene_derived_scalars_may_differ=True,scientific_qualification=False)
    if af488 and window_methods:
        require(len(window_methods)==1,'AF488_WINDOW_POLICY_CHANGED',
                'Есть несколько редакций P03. Для общего AF488 нужна одна закреплённая редакция.')
        result['window_method']=window_methods.pop()
    return result


def conditions(experiment,models,*,assembly=None,project_ids=None,require_all=True):
    from .learning_application_models import resolve
    v=E.read(experiment);targets=[t for t in TARGETS if t in models];require(targets and set(models)==set(targets) and (not require_all or set(targets)==set(TARGETS)),'LEARNING_COMMON_TARGETS','Выберите необходимые поканальные модели.')
    project_ids=project_ids or [pid for pid,p in v['projects'].items() if not p['archived']]
    require(project_ids,'LEARNING_COMMON_PROJECTS','Нет активных проектов.')
    rows={t:v['models'][models[t]] for t in targets};route=rows[targets[0]]['route']
    require(all(r['route']==route and r['data_environment']==rows[targets[0]]['data_environment'] for r in rows.values()),
            'LEARNING_COMMON_MIXED','Несовместимые маршруты или REAL/SYN модели.')
    inference={}
    for target,row in rows.items():
        resolved=resolve(experiment,models[target]);profile=resolved['profile']
        inference[target]=dict(profile=profile,profile_sha256=digest(profile),weights_sha256=row['weights']['sha256'])
    prep=preparation(experiment,project_ids)
    if route=='XY':
        from .learning_assembly import synthetic,validate_authority,freshness
        if assembly is None and rows[targets[0]]['data_environment']=='SYNTHETIC':
            source=next(s for s in v['sources'].values() if s['role']=='TRAIN');assembly=synthetic(v['experiment_id'],project_ids,targets,source['geometry']['spacing_zyx_um'])
        require(assembly,'WAIT_ASSEMBLY_PROFILE','Выберите замороженную сборку для общего применения.')
        validate_authority(assembly);freshness(experiment,assembly)
        require(set(project_ids)<=set(assembly['allowed_project_ids']) and set(assembly['profiles'])==set(targets),
                'COMMON_ASSEMBLY_SCOPE','Сборка не охватывает проекты и все каналы.')
    else:
        require(assembly is None,'XZ_XY_PROFILE','Ортогональный маршрут не принимает XY сборку.')
        assembly=dict(schema='compass.common-native-orthogonal/1',profiles={t:i['profile_sha256'] for t,i in inference.items()},CHECK_used=False)
    from .measurements import PROFILE
    guard=dict(schema='compass.experiment-guard-conditions/1',profile=copy.deepcopy(PROFILE),
               readiness='OBSERVED_MEASUREMENTS_ONLY_GUARD_QUALIFICATION_SEPARATE',CHECK_used=False,scientific_qualification=False)
    return dict(schema='compass.experiment-common-conditions/1',project_ids=sorted(project_ids),
                preparation=capture_json(experiment,prep),inference=capture_json(experiment,dict(schema='compass.experiment-inference-conditions/1',targets=inference,CHECK_used=False)),
                assembly=capture_json(experiment,assembly),guard=capture_json(experiment,guard),
                frozen=True,CHECK_used=False,biological_comparison_ready=False,reason='P10_GUARD_AND_QUALIFIED_P12_RESULTS_REQUIRED')


def validate(experiment,value,models):
    v=E.read(experiment)
    require(value.get('schema')=='compass.experiment-common-conditions/1' and value['frozen'] is True and value['CHECK_used'] is False
            and value['biological_comparison_ready'] is False and set(value['project_ids'])<=set(v['projects']),
            'LEARNING_COMMON_CONDITIONS','Нужен проверяемый комплект общих условий.')
    parts={k:read_json(E.checked(experiment,value[k])) for k in ('preparation','inference','assembly','guard')}
    require(parts['preparation']['schema']=='compass.experiment-preparation-conditions/1' and parts['guard']['schema']=='compass.experiment-guard-conditions/1'
            and parts['inference']['schema']=='compass.experiment-inference-conditions/1','LEARNING_COMMON_CONDITIONS','Чужие namespaces условий.')
    for t,mid in models.items():
        row=v['models'][mid];inference=parts['inference']['targets'][t]
        require(inference['weights_sha256']==row['weights']['sha256'] and inference['profile_sha256']==row['profile_sha256']
                and digest(inference['profile'])==inference['profile_sha256'],
                'LEARNING_COMMON_INFERENCE','Общие условия относятся к другим весам/профилю.')
    actual=preparation(experiment,value['project_ids']);expected=copy.deepcopy(parts['preparation'])
    # Existing /1 artifacts retain their original bytes. Only list ordering of
    # the same exact project/scene bindings is semantically immaterial.
    actual['bindings']=sorted(actual['bindings'],key=digest);expected['bindings']=sorted(expected['bindings'],key=digest)
    require(actual==expected,'COMMON_PREPARATION_STALE','Изменилась подготовка проекта.')
    from .learning_assembly import is_authority
    if is_authority(parts['assembly']):
        from .learning_assembly import freshness
        freshness(experiment,parts['assembly'])
    return parts
