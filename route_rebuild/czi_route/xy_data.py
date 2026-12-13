"""Immutable selected-channel TRAIN/CHECK closures; no changes to source GT."""
import copy,os,shutil
from pathlib import Path
import numpy as np
import tifffile
from scipy import ndimage
from .core import TARGETS,atomic_json,file_hash
from .remote_contracts import digest,read_json,require,relative
from .real_training_data import checked_file,snapshot_arrays
from .xy_protocol import PROFILE,RECIPE,targets

def components(plane):
    require(plane.ndim==2 and plane.dtype.kind in 'ui' and not np.any(plane<0),'XY_LABELS','Нужны целые XY labels.')
    result=np.zeros(plane.shape,np.uint32);mapping=[];counter=0
    for label in np.unique(plane):
        if not label:continue
        parts,n=ndimage.label(plane==label,structure=np.asarray([[0,1,0],[1,1,1],[0,1,0]]))
        for component in range(1,n+1):
            counter+=1;result[parts==component]=counter
            mapping.append(dict(source_ID=int(label),component=component,local_ID=counter))
    return result,mapping

def source_manifest(path,role):
    require(role in ('TRAIN','CHECK'),'XY_ROLE','Допустимы только TRAIN либо CHECK.')
    path=Path(path).resolve();value=read_json(path)
    allowed=('TRAIN','TRAIN_DEVELOPMENT') if role=='TRAIN' else ('CHECK','CHECK_DEVELOPMENT')
    require(value.get('schema') in ('czi-route.corrected-mac-train-input/1','czi-route.corrected-mac-roster/1',
        'compass.operator-frozen-check-input/1','compass.xy-training-input/1','compass.xy-check-input/1')
        and value.get('biological_n')==1,'XY_INPUT_SCHEMA','Нужен принятый immutable набор одного проекта.')
    sources=[s for s in value['sources'] if s['role'] in allowed]
    require(len(sources)==(2 if role=='TRAIN' else 4) and len({s['scene_key'] for s in sources})==len(sources),
        'XY_ROSTER','Нужны ровно два TRAIN либо четыре CHECK.')
    return path,value,sources

def scope_from_project(snapshot,selected,role):
    require(snapshot.get('biological_n')==1 and role in ('TRAIN','CHECK'),'XY_PROJECT_BINDING','Нужен один биообразец и явная роль TRAIN/CHECK.')
    selected=targets(selected);records=snapshot['records'];sample=next((r['value'] for r in records if r['kind']=='sample' and r['id']=='current'),None)
    require(sample and sample.get('frozen') and not sample.get('stale'),'XY_PROJECT_SAMPLE','Нужна актуальная замороженная выборка текущего проекта.')
    allowed=('TRAIN','TRAIN_DEVELOPMENT') if role=='TRAIN' else ('CHECK','CHECK_DEVELOPMENT')
    ids=sorted(s['scene_key'] for s in sample['selected'] if s['role'] in allowed)
    require(len(ids)==len(set(ids))==(2 if role=='TRAIN' else 4),'XY_PROJECT_SAMPLE','В проекте нужны два TRAIN и четыре CHECK.')
    references=[]
    for scene in ids:
        for target in selected:
            found=[r['value']['owner_snapshot'] for r in records if r['kind']=='annotation_task'
                and r['value'].get('scene_key')==scene and r['value'].get('target')==target and r['value'].get('role') in allowed
                and r['value'].get('sample_id',sample.get('freeze_id'))==sample.get('freeze_id') and r['value'].get('owner_snapshot')]
            require(len(found)==1,'XY_PROJECT_REFERENCE','Нет одной текущей привязки W/GT выбранной сцены/канала.',scene=scene,target=target)
            row=found[0]
            require(isinstance(row,dict) and isinstance(row.get('task'),dict)
                    and all(k in row['task'] for k in ('id','working_sha256','source_Z','spacing_zyx_um'))
                    and all(isinstance(row.get(k),dict) and row[k].get('sha256') for k in ('current','snapshot')),
                    'XY_PROJECT_REFERENCE','Нет одной текущей привязки W/GT выбранной сцены/канала.',scene=scene,target=target)
            task=row['task']
            references.append(dict(scene=scene,target=target,task_id=task['id'],W_sha256=task['working_sha256'],snapshot_sha256=row['snapshot']['sha256'],
                current_sha256=row['current']['sha256'],source_Z=task['source_Z'],spacing_zyx_um=task['spacing_zyx_um']))
    return dict(schema='compass.xy-project-binding/1',project_id=snapshot['project_id'],sample_id=sample.get('freeze_id'),sample_sha256=digest(sample),role=role,targets=selected,source_ids=ids,references=references)

def match_scope(value,scope):
    require(scope.get('schema')=='compass.xy-project-binding/1' and scope['project_id']==value['project_id'] and scope['role']==value['role']
        and scope['targets']==value['targets'] and scope['source_ids']==sorted(s['scene_key'] for s in value['sources']),
        'XY_PROJECT_BINDING','TRAIN/CHECK относятся к другому проекту или выборке.')
    actual=[]
    for source in sorted(value['sources'],key=lambda s:s['scene_key']):
        for target in value['targets']:
            row=source['targets'][target];task=row['task']
            actual.append(dict(scene=source['scene_key'],target=target,task_id=task['id'],W_sha256=source['W']['sha256'],snapshot_sha256=row['snapshot']['sha256'],
                current_sha256=row['current']['sha256'],source_Z=task['source_Z'],spacing_zyx_um=task['spacing_zyx_um']))
    require(actual==scope['references'],'XY_PROJECT_REFERENCE','Манифест не совпал с W/GT текущей замороженной выборки.')

def project_inputs(context,selected,auto_check):
    """Small metadata barrier for GUI readiness; freeze later verifies all bytes."""
    for role,key in [('TRAIN','training_manifest')]+([('CHECK','check_manifest')] if auto_check else []):
        path=context.get(key);require(path and Path(path).is_file(),'XY_PROJECT_INPUT','Не подготовлены '+role+' текущего проекта.')
        _,value,sources=source_manifest(path,role);project=context['snapshot']['project_id']
        require(value.get('project_id') in (None,project),'XY_PROJECT_BINDING','Frozen пакет другого проекта.')
        scope=scope_from_project(context['snapshot'],selected,role)
        match_scope(dict(project_id=project,role=role,targets=targets(selected),sources=sources),scope)

def freeze(path,destination,project_id,selected,role,*,scope=None):
    selected=targets(selected);path,value,sources=source_manifest(path,role)
    require(value.get('project_id') in (None,project_id),'XY_PROJECT_BINDING','Frozen пакет другого проекта нельзя переименовать при импорте.')
    return _freeze_selected(value,sources,file_hash(path),destination,project_id,selected,role,scope,
                            lambda ref:checked_file(path.parent,ref))


def _freeze_selected(value,sources,original_sha,destination,project_id,selected,role,scope,resolve):
    # Both direct and catalog TRAIN use the same file projection and checks.
    root=Path(destination).resolve();root.mkdir(parents=True,exist_ok=True)
    result=dict(schema='compass.xy-training-input/1' if role=='TRAIN' else 'compass.xy-check-input/1',
        project_id=project_id,biological_n=1,role=role,targets=selected,original_manifest_sha256=original_sha,
        recipe_sha256=digest(RECIPE),profile=PROFILE,profile_sha256=digest(PROFILE),sources=[],files={},complete_references={})
    def capture(descriptor):
        source=resolve(descriptor);h=descriptor['sha256'];dest=root/'objects'/h
        dest.parent.mkdir(exist_ok=True)
        if not dest.exists():
            temporary=dest.with_name('.'+h+'.copy');shutil.copy2(source,temporary)
            require(file_hash(temporary)==h,'XY_INPUT_CHANGED','Источник изменился при копировании.');temporary.replace(dest);dest.chmod(0o444)
        require(file_hash(dest)==h,'XY_INPUT_CHANGED','Повреждён объект XY.')
        row=dict(file=str(dest.relative_to(root)),sha256=h,bytes=dest.stat().st_size);result['files'][row['file']]=row;return row
    for source in sources:
        require(set(selected)<=set(source['targets']),'XY_TARGETS','В источнике нет выбранного канала.')
        row={k:copy.deepcopy(v) for k,v in source.items() if k not in ('targets','W','V','context_W','preparation_manifest')}
        row.update({k:capture(source[k]) for k in ('W','context_W','preparation_manifest')});row['targets']={}
        for target in selected:
            old=source['targets'][target];r=dict(task=copy.deepcopy(old['task']),current=capture(old['current']),snapshot=capture(old['snapshot']))
            declaration=(value.get('complete_references') or {}).get(r['task']['id'])
            owner=value.get('owner_completion')
            if role=='TRAIN' and (owner in ('USER_STATED','USER_STATED_2026_11_02') or declaration):
                expected=dict(snapshot_sha256=old['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED')
                require(not declaration or declaration==expected,'XY_REFERENCE_CHANGED','Подтверждение относится к другой GT.')
                result['complete_references'][r['task']['id']]=expected
            require(r['task']['target']==target and r['task']['channel_index']==TARGETS.index(target)
                and r['task']['role']==source['role'] and r['task']['scene_key']==source['scene_key'],
                'XY_TARGET_BINDING','Не совпала роль/сцена/канал.')
            if role=='CHECK':
                matches=[]
                for release in old.get('releases',[]):
                    manifest=read_json(resolve(release['manifest']))
                    if manifest['snapshot']['sha256']==old['snapshot']['sha256']:
                        matches.append(dict(manifest=capture(release['manifest']),files={k:capture(d) for k,d in release['files'].items()}))
                require(matches,'XY_CHECK_GT','Нет frozen GT release текущего CHECK snapshot.');r['releases']=matches
            row['targets'][target]=r
        result['sources'].append(row)
    if scope:
        match_scope(result,scope);result['project_binding']=copy.deepcopy(scope)
    pointer=root/'input.json'
    if pointer.exists():require(read_json(pointer)==result,'XY_FROZEN_CHANGED','Для другой редакции нужна новая папка.')
    else:atomic_json(pointer,result)
    validate(pointer,role);return pointer

def validate(path,role,*,require_scope=False):
    path=Path(path);value=read_json(path);selected=targets(value.get('targets',[]))
    require(value.get('schema')==('compass.xy-training-input/1' if role=='TRAIN' else 'compass.xy-check-input/1')
        and value.get('role')==role and value.get('biological_n')==1 and value['targets']==selected
        and value.get('recipe_sha256')==digest(RECIPE) and value.get('profile')==PROFILE
        and value.get('profile_sha256')==digest(PROFILE),'XY_INPUT_SCHEMA','Изменились XY-входы/рецепт.')
    allowed=('TRAIN','TRAIN_DEVELOPMENT') if role=='TRAIN' else ('CHECK','CHECK_DEVELOPMENT');sources=value['sources']
    require(len(sources)==(2 if role=='TRAIN' else 4) and len({s['scene_key'] for s in sources})==len(sources),
        'XY_ROSTER','Неполный или повторный roster.')
    declared={}
    def visit(v):
        if isinstance(v,dict):
            if set(('file','sha256'))<=set(v):declared[v['file']]=v
            else:
                for k,x in v.items():
                    if k!='task':visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
    for source in sources:
        require(source['role'] in allowed and set(source['targets'])==set(selected),'CHECK_TRAINING_FORBIDDEN','Чужая роль/target в XY closure.')
        for target,row in source['targets'].items():
            task=row['task'];require(task['role']==source['role'] and task['scene_key']==source['scene_key'] and task['target']==target
                and task['channel_index']==TARGETS.index(target) and len(task['source_Z'])==9
                and task['source_Z']==list(range(task['source_Z'][0],task['source_Z'][0]+9)) and len(task['spacing_zyx_um'])==3
                and all(type(v) in (int,float) and np.isfinite(v) and v>0 for v in task['spacing_zyx_um']),
                'XY_GEOMETRY','Нужны9 регулярных acquired XY с точным target binding.')
            declaration=value.get('complete_references',{}).get(task['id'])
            require(declaration is None or role=='TRAIN' and declaration==dict(snapshot_sha256=row['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED'),
                'XY_REFERENCE_CHANGED','Неверное подтверждение полноты TRAIN.')
        visit({k:v for k,v in source.items() if k!='task'})
    # Embedded task provenance has historical paths; only declared descriptors are opened.
    require(value['files']==declared,'CHECK_TRAINING_FORBIDDEN','В XY closure есть лишние файлы.')
    if require_scope:require(value.get('project_binding'),'XY_PROJECT_BINDING','Для нового запуска нужна привязка к текущей выборке проекта.')
    if value.get('project_binding'):match_scope(value,value['project_binding'])
    for d in declared.values():
        relative(d['file']);p=checked_file(path.parent,d);require(not (path.parent/d['file']).is_symlink() and p.stat().st_size==d['bytes'],'XY_INPUT_CHANGED','Изменён файл XY.')
    return value

def freshness(frozen,current,role):
    """Metadata bindings only; an unavailable origin is not a stale weight."""
    if not current or not Path(current).is_file():return dict(state='ORIGIN_UNAVAILABLE',scope=role)
    try:
        frozen=Path(frozen);old=read_json(frozen);path,value,sources=source_manifest(current,role)
        def signature(rows):
            return [dict(scene=s['scene_key'],role=s['role'],W=s['W']['sha256'],context=s['context_W']['sha256'],
                targets={t:dict(snapshot=s['targets'][t]['snapshot']['sha256'],current=s['targets'][t]['current']['sha256'],
                source_Z=s['targets'][t]['task']['source_Z'],spacing=s['targets'][t]['task']['spacing_zyx_um']) for t in old['targets']}) for s in rows]
        same=signature(old['sources'])==signature(sources)
        same=same and all(file_hash(checked_file(path.parent,s['targets'][t]['current']))==s['targets'][t]['current']['sha256'] for s in sources for t in old['targets'])
        return dict(state='BINDINGS_CURRENT' if same else 'STALE_TRAIN_WEIGHTS' if role=='TRAIN' else 'STALE_CHECK_METRICS_WEIGHTS_UNCHANGED',scope=role)
    except Exception as e:return dict(state='ORIGIN_UNVERIFIED',scope=role,reason=str(e))

def volume(path,source,target,*,release=False,owner_completion=False,connect_xy=True):
    root=Path(path).parent;task=source['targets'][target]['task']
    prep=read_json(checked_file(root,source['preparation_manifest']));observed=prep['source_item']['observed_source_z_0based']
    require(observed and observed==sorted(set(observed)) and all(type(z) is int and z>=0 for z in observed),'XY_CONTEXT_GRID','Нужны уникальные приобретённые source Z.')
    context=tifffile.imread(checked_file(root,source['context_W']));working=tifffile.imread(checked_file(root,source['W']))
    require(context.shape==(3,len(observed),512,512) and context.dtype==np.float32 and np.isfinite(context).all()
        and working.shape==(3,9,512,512) and working.dtype==np.float32,'XY_WORKING_GRID','Нужны конечные acquired CZYX W.')
    ci=TARGETS.index(target);z=task['source_Z'];require(np.array_equal(working[ci],context[ci,[observed.index(v) for v in z]]),'XY_CONTEXT_CHANGED','Core W отличается от контекста.')
    nz=[v for v in observed if z[0]-2<=v<=z[-1]+2]
    require(nz==list(range(nz[0],nz[-1]+1)) and set(z)<=set(nz),'XY_CONTEXT_GRID','Контекст имеет пропуски приобретённых Z.')
    indices=[observed.index(v) for v in nz]
    from .learning_route_calibration import acquired_normalization
    normalized,limits=acquired_normalization(context[ci],observed,z,empty_code='XY_NORMALIZATION')
    lo,hi=limits['P1'],limits['P99_8']
    image=normalized[[nz.index(v) for v in z]]
    labels,support,reviewed,current=snapshot_arrays(root,source,target)
    original=read_json(path);declaration=original.get('complete_references',{}).get(task['id'])
    if owner_completion:
        require(not release and source['role'] in ('TRAIN','TRAIN_DEVELOPMENT')
                and original.get('owner_completion') in ('USER_STATED','USER_STATED_2026_11_02'),
                'XY_REFERENCE_CHANGED','Нет исходного подтверждения владельца о полноте TRAIN.')
        expected=dict(snapshot_sha256=source['targets'][target]['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED')
        require(declaration is None or declaration==expected,'XY_REFERENCE_CHANGED','Противоречащее подтверждение GT.')
        declaration=expected
    require(support.all() and (reviewed.all() or not release and declaration==dict(snapshot_sha256=source['targets'][target]['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED')),
        'XY_REFERENCE_INCOMPLETE','Полнота reference не подтверждена. Неизвестное/непросмотренное не является фоном.')
    if release:
        for r in source['targets'][target]['releases']:
            m=read_json(checked_file(root,r['manifest']))
            require(m['task']==task and m['snapshot']['sha256']==source['targets'][target]['snapshot']['sha256'] and m['binding']==current['binding'],
                'XY_GT_RELEASE','GT release относится к другой редакции.')
            for k in ('labels.ome.tif','valid_support.ome.tif'):
                actual=tifffile.imread(checked_file(root,r['files'][k]));expected=labels if k=='labels.ome.tif' else support
                require(np.array_equal(actual,expected),'XY_GT_RELEASE','GT release отличается от snapshot.')
    planes=[];maps=None
    if connect_xy:
        maps=[]
        for plane in labels:
            a,b=components(plane);planes.append(a);maps.append(b)
        labels=np.stack(planes)
    return image,labels,support,dict(P1=float(lo),P99_8=float(hi),source_z=z,spacing_zyx_um=task['spacing_zyx_um'],mapping=maps,GT_snapshot_sha256=source['targets'][target]['snapshot']['sha256'],W_sha256=source['W']['sha256'],context_W_sha256=source['context_W']['sha256'],reference_completion='PER_PLANE_REVIEWED' if reviewed.all() else 'OWNER_DECLARED_SNAPSHOT',original_reviewed=reviewed.tolist())

def prepare(path,destination,boundary=lambda:None,progress=lambda **kw:None):
    from .full_route_data import save_npz
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    from cellpose import dynamics
    import torch
    path=Path(path);root=Path(destination);root.mkdir(parents=True,exist_ok=True);value=validate(path,'TRAIN',require_scope=True)
    require(file_hash(Path(dynamics.__file__))==CELLPOSE_DYNAMICS_SHA256,'XY_FLOW_SOURCE','Изменился fresh flow backend.')
    data=dict(schema='compass.xy-dataset/1',input_sha256=file_hash(path),sources=[s['scene_key'] for s in value['sources']],
        targets={t:[] for t in value['targets']},volumes={t:{} for t in value['targets']},CHECK_arrays_read=0)
    for source in value['sources']:
        for target in value['targets']:
            boundary();image,labels,support,geometry=volume(path,source,target)
            file=root/'volumes'/(source['scene_key']+'-'+target+'.npz');save_npz(file,dict(image=image,labels=labels,support=support))
            data['volumes'][target][source['scene_key']]=dict(file=str(file.relative_to(root)),sha256=file_hash(file),geometry=geometry)
            for zi,z in enumerate(geometry['source_z']):
                boundary();flow=dynamics.labels_to_flows([labels[zi]],device=torch.device('cpu'),redo_flows=True,niter=None,return_flows=True)[0][2:].astype(np.float32)
                file=root/'sections'/(source['scene_key']+'-'+target+'-'+str(z)+'.npz');save_npz(file,dict(image=image[zi],labels=labels[zi],support=support[zi],flow=flow))
                data['targets'][target].append(dict(id=source['scene_key']+'-'+target+'-'+str(z),source=source['scene_key'],source_z=z,orientation='YX',file=str(file.relative_to(root)),sha256=file_hash(file),negative=not bool(labels[zi].any())))
                progress(stage='PREPARE_XY',target=target,completed=len(data['targets'][target]),total=18)
    atomic_json(root/'dataset.json',data);return data
