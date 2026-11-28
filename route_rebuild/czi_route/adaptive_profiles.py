"""Project-bound automatic P09 recipe. Reads only the two declared TRAIN masks.

No Project writer, image preparation, predictions, CHECK IO or library defaults.
Legacy manually frozen profiles remain readable; automatic profiles are immutable.
"""
import copy,json,sqlite3,zlib
from pathlib import Path
import numpy as np
from scipy import ndimage
from .core import TARGETS,atomic_json,file_hash,identity
from .remote_contracts import read_json,require,digest
from .real_training_data import input_manifest,checked_file,snapshot_arrays


def recipe():
    root=Path(__file__).with_name('spec');pin=read_json(root/'AUTO_TRAIN_PROFILE_SOURCE.json')
    path=root/pin['path']
    require(path.resolve().is_relative_to(root.resolve()) and file_hash(path)==pin['sha256'],
            'AUTO_PROFILE_RECIPE_CHANGED','Изменилась закреплённая инструкция автоматических настроек TRAIN.')
    return read_json(path)


def groups(inputs):
    return [dict(scene_key=s['scene_key'],W_sha256=s['W']['sha256']) for s in inputs['sources']]


def project_binding(inputs,context):
    snap=context['snapshot'];records={(r['kind'],r['id']):r['value'] for r in snap['records']}
    sample=records.get(('sample','current'),{})
    require(snap.get('biological_n')==1 and sample.get('frozen') is True and not sample.get('stale'),
            'AUTO_PROFILE_PROJECT_SELECTION','Сначала закрепите выборку текущего проекта с двумя TRAIN.')
    selected=[r for r in sample['selected'] if r['role'] in ('TRAIN','TRAIN_DEVELOPMENT')]
    require(len(selected)==2 and {r['scene_key'] for r in selected}=={s['scene_key'] for s in inputs['sources']},
            'AUTO_PROFILE_WRONG_PROJECT','Два TRAIN манифеста не совпадают с выборкой текущего проекта.')
    train=[];task_ids=[]
    for source in inputs['sources']:
        chosen=next(r for r in selected if r['scene_key']==source['scene_key'])
        require(chosen['role']==source['role'] and chosen['core_source_z']==source['targets'][TARGETS[0]]['task']['source_Z'],
                'AUTO_PROFILE_WRONG_PROJECT','Роль или Z-окно TRAIN отличаются от проекта.')
        for target,row in source['targets'].items():
            matches=[(key,v) for (kind,key),v in records.items() if kind=='annotation_task' and v.get('scene_key')==source['scene_key'] and v.get('target')==target
                     and v.get('role')==source['role'] and v.get('owner_snapshot')==row]
            require(len(matches)==1,'AUTO_PROFILE_GT_BINDING','Текущий проект не содержит однозначной привязки TRAIN GT.',scene=source['scene_key'],target=target)
            task_ids.append(matches[0][0])
        train.append(dict(scene_key=source['scene_key'],role=source['role'],W_sha256=source['W']['sha256'],
                          targets={t:dict(task_id=r['task']['id'],snapshot_sha256=r['snapshot']['sha256'],current_sha256=r['current']['sha256']) for t,r in source['targets'].items()}))
    # A changed local annotation must not silently train on its imported predecessor.
    database=Path(context['directory'])/'project.sqlite3'
    if database.is_file():
        expected={k:v for (kind,_),r in records.items() if kind=='owner_data_bundle' for k,v in r.get('imported_annotation_signatures',{}).items()}
        with sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True) as db:
            current_sample=db.execute("SELECT value FROM records WHERE kind='sample' AND id='current'").fetchone()
            require(current_sample is not None and json.loads(current_sample[0])==sample,'AUTO_PROFILE_STALE','Выборка проекта изменилась во время подготовки настроек.')
            for key in task_ids:
                current_task=db.execute("SELECT value FROM records WHERE kind='annotation_task' AND id=?",(key,)).fetchone()
                require(current_task is not None and json.loads(current_task[0])==records[('annotation_task',key)],'AUTO_PROFILE_STALE','Привязка TRAIN-аннотации изменилась.')
                require(key in expected,'AUTO_PROFILE_DRAFT_UNKNOWN','Не сохранена исходная подпись TRAIN-аннотации; обновите импорт.')
                row=db.execute('SELECT state FROM annotation_states WHERE id=?',(key,)).fetchone()
                state=json.loads(zlib.decompress(row[0])) if row else None
                actual=identity({k:state[k] for k in ('labels','support','review','lineage_hash')}) if state else None
                require(actual==expected[key],'AUTO_PROFILE_DRAFT_CHANGED','TRAIN-аннотация изменена после импорта. Сначала обновите неизменяемый набор TRAIN.',task_id=key)
    return dict(project_id=snap['project_id'],sample_id=sample.get('freeze_id'),TRAIN=train)


def reviewed(current):
    flags=current.get('reviewed')
    return isinstance(flags,list) and len(flags)==9 and all(type(x) is bool and x for x in flags)


def width_reference(labels,spacing):
    """Q25 in µm; each positive 2D component, no ID mutation or 3D size filtering."""
    require(labels.ndim==3 and labels.dtype==np.uint32,'AUTO_PROFILE_LABELS','Нужны uint32 ZYX TRAIN-маски.')
    spacing=np.asarray(spacing,dtype=np.float64)
    require(spacing.shape==(3,) and np.isfinite(spacing).all() and (spacing>0).all(),'ADAPTIVE_GRID','Нет положительной ZYX-калибровки.')
    widths=[];border=degenerate=0
    for plane in labels:
        # Sparse/high IDs must never allocate an array of max(ID) entries.
        ids,inverse=np.unique(plane,return_inverse=True)
        compact=inverse.reshape(plane.shape)+1
        for index,box in enumerate(ndimage.find_objects(compact),1):
            if ids[index-1]==0 or box is None:continue
            component,count=ndimage.label(plane[box]==ids[index-1],structure=np.ones((3,3),bool))
            for part in range(1,count+1):
                y,x=np.nonzero(component==part);y=y+box[0].start;x=x+box[1].start
                if y.min()==0 or x.min()==0 or y.max()==plane.shape[0]-1 or x.max()==plane.shape[1]-1:
                    border+=1;continue
                physical=np.column_stack((y*spacing[1],x*spacing[2]));centered=physical-physical.mean(axis=0)
                minor=4*np.sqrt(max(0.,float(np.linalg.eigvalsh(centered.T@centered/len(y))[0])))
                if not np.isfinite(minor) or minor<=0:degenerate+=1;continue
                widths.append([(int(y.max())-int(y.min())+1)*spacing[1],(int(x.max())-int(x.min())+1)*spacing[2],minor])
    if widths:
        q=np.percentile(np.asarray(widths,np.float64),25,axis=0,method='linear');dy,dx=float(min(q[0],q[2])),float(min(q[1],q[2]))
    else:dy=dx=None
    return dict(D_y_um=dy,D_x_um=dx,eligible_components=len(widths),excluded_XY_border_components=border,
                excluded_degenerate_components=degenerate,units='um',quantile=.25,quantile_method='linear_float64',
                status='ESTIMATED_TRAIN_ONLY' if widths else 'SIZE_ESTIMATE_UNAVAILABLE_DENSE')


def target_profile(cfg,references):
    valid=all(r['D_y_um'] is not None and r['D_x_um'] is not None for r in references)
    ref=dict(source_role='TRAIN',frozen_before_CHECK=True,D_y_um=min(r['D_y_um'] for r in references) if valid else None,
             D_x_um=min(r['D_x_um'] for r in references) if valid else None,estimator=cfg['D_estimator'],reducer=cfg['D_reducer_final'],sources=references)
    return dict(route_id=cfg['route_id'],revision=cfg['route_revision'],D_reference=ref,
                **{k:copy.deepcopy(cfg[k]) for k in ('normalization','network','dynamics','size_policy')})


def validation_profile(profile,target,source):
    """Baseline and all later evaluations of a source use its opposite-TRAIN recipe."""
    if 'automation' not in profile:return profile['targets'][target]
    row=profile['validation_targets_by_source'].get(source)
    require(row is not None,'AUTO_PROFILE_SOURCE','Нет настроек проверки этой TRAIN-сцены.')
    return row[target]


def validate_automation(profile,path,inputs):
    """Verify additive automatic-profile bindings on both local and server loaders."""
    a=profile['automation'];cfg=recipe();keys=[s['scene_key'] for s in inputs['sources']]
    require(a.get('recipe_sha256')==digest(cfg) and a.get('input_manifest_sha256')==file_hash(path)
            and a.get('implementation_sha256')==file_hash(Path(__file__)) and a.get('CHECK_arrays_read')==0
            and a.get('project_id')==a.get('project_binding',{}).get('project_id')
            and a.get('project_binding_sha256')==digest(a['project_binding'])
            and a['project_binding']['TRAIN']==[dict(scene_key=s['scene_key'],role=s['role'],W_sha256=s['W']['sha256'],
               targets={t:dict(task_id=r['task']['id'],snapshot_sha256=r['snapshot']['sha256'],current_sha256=r['current']['sha256']) for t,r in s['targets'].items()}) for s in inputs['sources']],
            'AUTO_PROFILE_STALE','Автоматические настройки относятся к другим TRAIN, проекту или редакции инструкции.')
    stats=a['references']
    require(set(stats)==set(keys) and all(set(stats[k])==set(TARGETS) for k in keys)
            and set(profile.get('validation_targets_by_source',{}))==set(keys),'AUTO_PROFILE_STALE','Неполные поканальные TRAIN-настройки.')
    for t in TARGETS:
        require(profile['targets'][t]==target_profile(cfg,[stats[k][t] for k in keys]),'AUTO_PROFILE_STALE','Изменены итоговые TRAIN-настройки.')
        for source in keys:
            other=keys[1] if source==keys[0] else keys[0]
            require(stats[other][t]['scene_key']==other and stats[other][t]['snapshot_sha256']==inputs['sources'][keys.index(other)]['targets'][t]['snapshot']['sha256']
                    and validation_profile(profile,t,source)==target_profile(cfg,[stats[other][t]]),'AUTO_PROFILE_FOLD_LEAKAGE','Профиль проверки должен использовать только противоположный TRAIN.')


def prepare(input_path,context,directory,*,declarations=None):
    """Create/reuse a content-addressed profile. No job is started here."""
    from .adaptive_data import train_closure,preflight
    path=Path(input_path).expanduser().resolve();inputs=input_manifest(path,verify_files=False);train_closure(inputs)
    require(len({s['W']['sha256'] for s in inputs['sources']})==2,'ADAPTIVE_GROUP_OVERLAP','Дубликаты W не образуют два TRAIN.')
    binding=project_binding(inputs,context);cfg=recipe();input_hash=file_hash(path)
    key=digest(dict(project=binding,input_manifest_sha256=input_hash));root=Path(directory)/key
    facts_path=root/'project-facts.json'
    inherited=Path(context['directory'])/'training/adaptive_profiles'/key/'project-facts.json'
    facts=read_json(facts_path) if facts_path.exists() else read_json(inherited) if inherited.exists() else {}
    if declarations is not None:
        facts=dict(schema='compass.adaptive-project-facts/1',binding_sha256=key,authority='OWNER_DECLARED',
                   nonoverlapping=declarations.get('nonoverlapping') is True,complete_tasks=sorted(set(declarations.get('complete_tasks',[]))))
    require(not facts or facts.get('binding_sha256')==key,'AUTO_PROFILE_FACTS_CHANGED','Подтверждения относятся к другой редакции TRAIN.')
    missing=[];complete={}
    for source in inputs['sources']:
        for target,row in source['targets'].items():
            current=read_json(checked_file(path.parent,row['current']));task=row['task']
            if not reviewed(current):
                # The immutable corrected import records the owner's completion
                # statement separately from the preserved per-plane review flags.
                owner_complete=inputs.get('owner_completion')=='USER_STATED'
                if not owner_complete and task['id'] not in facts.get('complete_tasks',[]):missing.append(dict(id=task['id'],scene=source.get('scene_name',source['scene_key']),target=target))
                else:complete[task['id']]=dict(snapshot_sha256=row['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED')
    require(not missing and facts.get('nonoverlapping') is True,'ADAPTIVE_PROJECT_FACTS_REQUIRED',
            'В проекте не закреплены сведения о полноте GT или неперекрытии TRAIN. Настройки рассчитываются автоматически; подтвердите только эти сведения.',
            incomplete=missing,nonoverlapping=facts.get('nonoverlapping') is not True,binding_sha256=key)
    if not facts_path.exists():atomic_json(facts_path,facts)
    for candidate in sorted(root.glob('*/validation-profile.json')):
        old=read_json(candidate)
        if old.get('automation',{}).get('recipe_sha256')==digest(cfg) and old['automation'].get('implementation_sha256')==file_hash(Path(__file__)):
            preflight(path,old)
            route=read_json(candidate.with_name('route-profiles.json'))
            require(digest(route)==old['source_route_profiles_sha256'],'AUTO_PROFILE_ARTIFACT_CHANGED','Повреждены сохранённые настройки применения.')
            return str(candidate)
    stats={}
    for source in inputs['sources']:
        stats[source['scene_key']]={}
        for target in TARGETS:
            labels,_,_,_=snapshot_arrays(path.parent,source,target)
            require(bool(labels.any()),'INSUFFICIENT_INNER_VALIDATION_SUPPORT','В TRAIN нет положительных объектов для внутренней 3D-проверки.')
            row=source['targets'][target]
            stats[source['scene_key']][target]=dict(width_reference(labels,row['task']['spacing_zyx_um']),scene_key=source['scene_key'],snapshot_sha256=row['snapshot']['sha256'])
    keys=list(stats);targets={t:target_profile(cfg,[stats[k][t] for k in keys]) for t in TARGETS}
    route=dict(schema='compass.project-route-profiles/1',project_id=binding['project_id'],frozen_before_CHECK=True,targets=targets)
    value=dict(schema='compass.adaptive-validation-profile/2',frozen_before_baseline=True,source_role='TRAIN',CHECK_used=False,targets=targets,
               source_route_profiles_sha256=digest(route),complete_references=complete,group_partition=dict(kind='TWO_NONOVERLAPPING_TRAIN_ACQUISITIONS',authority='OWNER_DECLARED',groups=groups(inputs),spatial_overlap_numerically_verified=False),
               validation_targets_by_source={k:{t:target_profile(cfg,[stats[keys[1] if k==keys[0] else keys[0]][t]]) for t in TARGETS} for k in keys},
               automation=dict(recipe_sha256=digest(cfg),implementation_sha256=file_hash(Path(__file__)),project_id=binding['project_id'],project_binding=binding,project_binding_sha256=digest(binding),input_manifest_sha256=input_hash,references=stats,CHECK_arrays_read=0),scientific_qualification=False)
    require(file_hash(path)==input_hash and project_binding(input_manifest(path,verify_files=False),context)==binding,'AUTO_PROFILE_STALE','TRAIN изменились во время подготовки настроек.')
    preflight(path,value)
    generation=root/digest(value)
    for name,item in [('validation-profile.json',value),('route-profiles.json',route)]:
        destination=generation/name
        if destination.exists():require(read_json(destination)==item,'AUTO_PROFILE_ARTIFACT_CHANGED','Сохранённые настройки повреждены; они не перезаписываются.')
        else:atomic_json(destination,item)
    return str(generation/'validation-profile.json')


def describe(path):
    value=read_json(path);rows=[]
    for target,p in value['targets'].items():
        d=p['D_reference'];name={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}[target]
        rows.append(name+(': размеры не определены, шаг 1' if d['D_y_um'] is None else f": Dᵧ {d['D_y_um']:.2f}, Dₓ {d['D_x_um']:.2f} мкм"))
    return 'Настройки подготовлены по двум TRAIN. '+ ' · '.join(rows)+'. CHECK не использовался.'
