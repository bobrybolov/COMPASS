"""Original-volume reference, TRAIN-only calibration and separate 3D evaluation."""
from pathlib import Path
import numpy as np
import tifffile
from .core import atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import digest,read_json,require
from . import xy_volume_input as inputs,xy_volume_profiles as profiles,xy_volume_runtime as engine
from .transfer_metrics import volume_metrics
from collections import OrderedDict
from copy import deepcopy
from threading import RLock

GT_SCHEMA='compass.xy-volume-original-reference/1'
_verified_evaluations=OrderedDict();_verification_lock=RLock()

def evaluation_signature(path,unit_path):
    """Full closed file identities; restoring mtime cannot hide a changed ctime."""
    import stat
    from .remote_contracts import relative
    path=Path(path);unit_path=Path(unit_path);unit=read_json(unit_path);rp=path.parent/'reference/reference.json';gt=read_json(rp)
    paths=[path,path.parent/'commit.json',unit_path,unit_path.parent/'commit.json',unit_path.parent/'input',rp,rp.parent/'commit.json']
    for root,files in [(unit_path.parent,unit['files']),(rp.parent,gt['files'])]:
        for name in files:
            p=root/relative(name);require(p.resolve().is_relative_to(root.resolve()),'XV_CHANGED','Путь оценки вышел за пакет.');paths.append(p)
    result=[]
    for p in paths:
        s=p.lstat();require(not p.is_symlink() and (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)),'XV_CHANGED','Неподдержанный файл оценки.')
        result.append((str(p.resolve()),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns))
    return tuple(result)

def reference_identity(v):
    return digest({k:v[k] for k in ('project_id','scene_id','target','role','environment_kind','grid')}|dict(arrays=v.get('array_hashes',v['files']),id_scope=v['authority']['id_scope'],source_sha256=v['authority']['source_sha256'],complete_acquired_core=v['authority']['complete_acquired_core']))

def audit_authorities(input_path,owner_bundle,*,allow_unreviewed=False):
    """The admitted Mac5 intake explicitly defines a persistent ID volume.

    Match each frozen task/snapshot to that original bundle; connectivity or equal
    numeric IDs across planes are deliberately not used as proof.
    """
    from .real_data import bundle,protocol_identity
    from .xy_data import validate
    path=Path(input_path);data=read_json(path);role=data['role'];data=validate(path,role,require_scope=True)
    original=bundle(owner_bundle,verify=False);result={}
    for source in data['sources']:
        origin=next((s for s in original['sources'] if s['scene_key']==source['scene_key'] and s['role']==source['role']),None)
        if not origin and allow_unreviewed:continue
        require(origin,'GT_3D_ID_SCOPE_UNCONFIRMED','Нет этой сцены в принятом исходном Mac5 наборе.')
        for target,row in source['targets'].items():
            old=origin['targets'][target];require(old['task']==row['task'] and old['snapshot']['sha256']==row['snapshot']['sha256'] and old['current']['sha256']==row['current']['sha256'],'GT_3D_ID_SCOPE_UNCONFIRMED','Current GT не совпадает с источником global-ID контракта.')
            current=read_json(__import__('czi_route.real_training_data',fromlist=['checked_file']).checked_file(path.parent,row['current']))
            complete=all(current['reviewed']) or data.get('complete_references',{}).get(row['task']['id'],{}).get('complete_acquired_core') is True
            if not complete and allow_unreviewed:continue
            require(complete,'XV_GT_REVIEW','Нет подтверждения всей acquired-core reference.')
            result[row['task']['id']]=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256=row['snapshot']['sha256'],authority='PINNED_MAC5_OWNER_GT_INTAKE_V1',intake_protocol_sha256=protocol_identity(),owner_bundle_sha256=file_hash(owner_bundle),task_id=row['task']['id'],current_sha256=row['current']['sha256'],review_authority='ACTUAL_FLAGS' if all(current['reviewed']) else 'OWNER_DECLARED_TRAIN_COMPLETE')
    return result

def profile_current(profile,owner_bundle):
    if profile['environment_kind']!='REAL':return True
    profiles.validate(profile)
    require(owner_bundle,'XV_PROFILE_FRESHNESS_UNKNOWN','Нет текущего TRAIN-источника для нового запуска; архив можно просматривать.')
    from .real_data import bundle
    data=bundle(owner_bundle,verify=False);c=profile['calibration']
    for binding in c['source_bindings']:
        source=next((s for s in data['sources'] if s['scene_key']==binding['scene_id'] and s['role'] in ('TRAIN','TRAIN_DEVELOPMENT')),None)
        require(source and source['targets'][c['target']]['snapshot']['sha256']==binding['GT_snapshot_sha256'] and source['preparation_manifest']['sha256']==binding['provenance']['preparation_sha256'],'STALE_TRAIN_ASSEMBLY_PROFILE','Изменён один из TRAIN; требуется новая calibration generation.')
        image,support,g=inputs.image_only(owner_bundle,source,c['target']);require(inputs.image_hash(image)==binding['provenance']['model_input_sha256'] and g==binding['grid'],'STALE_TRAIN_ASSEMBLY_PROFILE','Изменены TRAIN W/geometry.')
    return True

def write_reference(folder,labels,support,geometry,*,project,scene,target,role,authority,environment='REAL'):
    """Authority must state volume IDs; per-plane numeric coincidence is insufficient."""
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    require(role in ('TRAIN','CHECK') and authority.get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS' and authority.get('complete_acquired_core') is True and authority.get('source_sha256'),'GT_3D_ID_SCOPE_UNCONFIRMED','Не подтверждены исходные объёмные ID и полнота GT.')
    labels=np.asarray(labels);support=np.asarray(support)
    require(labels.dtype==np.uint32 and labels.shape==support.shape==tuple(geometry['shape_zyx']) and np.all(support==1),'XV_GT_SUPPORT','Нужна полная acquired-core исходная GT.')
    for n,a in [('labels',labels),('support',support.astype(np.uint8))]:tifffile.imwrite(folder/(n+'.ome.tif'),a,metadata=inputs.ome_metadata(a),photometric='minisblack',compression='deflate')
    v=dict(schema=GT_SCHEMA,project_id=project,scene_id=scene,target=target,role=role,environment_kind=environment,grid=geometry,authority=authority,array_hashes=dict(labels=inputs.image_hash(labels),support=inputs.image_hash(support.astype(np.uint8))),files={n:file_hash(folder/n) for n in ('labels.ome.tif','support.ome.tif')})
    atomic_json(folder/'reference.json',v);atomic_json(folder/'commit.json',dict(sha256=file_hash(folder/'reference.json')));return folder/'reference.json'

def reference(path,source):
    path=Path(path);v=read_json(path)
    require(v.get('schema')==GT_SCHEMA and read_json(path.parent/'commit.json')==dict(sha256=file_hash(path)),'XV_GT_CHANGED','Изменён frozen GT reference.')
    require(all(v[k]==source[k] for k in ('project_id','scene_id','target','role','environment_kind')),'XV_GT_BINDING','GT относится к другой сцене/роли/каналу.')
    a=v['authority'];require(a['id_scope']=='PERSISTENT_3D_INSTANCE_IDS' and a['complete_acquired_core'] is True,'GT_3D_ID_SCOPE_UNCONFIRMED','Не подтверждены объёмные ID.')
    g=source['grid'];core=g['core_indices'];expected=inputs.grid([len(core),*g['shape_zyx'][1:]],[g['source_z'][i] for i in core],g['spacing_zyx_um'])
    require(v['grid']==expected and set(v['files'])=={'labels.ome.tif','support.ome.tif'},'XV_GT_GRID','GT имеет другую acquired-core сетку.')
    for n,h in v['files'].items():engine.checked(path.parent,n,h)
    labels=inputs.stack(path.parent/'labels.ome.tif',expected['shape_zyx']);support=inputs.stack(path.parent/'support.ome.tif',expected['shape_zyx'])
    require(labels.dtype==np.uint32 and labels.shape==support.shape==tuple(expected['shape_zyx']) and np.all(support==1),'XV_GT_SUPPORT','Неполная GT не становится фоном.')
    if 'array_hashes' in v:require(v['array_hashes']==dict(labels=inputs.image_hash(labels),support=inputs.image_hash(support)),'XV_GT_CHANGED','Изменена содержательная identity исходной GT.')
    return v,labels,support

def from_frozen(input_path,scene,target,destination,project,*,declaration=None):
    from .xy_data import validate
    from .real_training_data import snapshot_arrays
    path=Path(input_path);raw=read_json(path);role=raw['role'];v=validate(path,role,require_scope=True)
    s=next(s for s in v['sources'] if s['scene_key']==scene);row=s['targets'][target]
    proof=(declaration or v.get('volume_id_authorities',{}).get(row['task']['id']))
    require(proof and proof.get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS' and proof.get('source_sha256')==row['snapshot']['sha256'],'GT_3D_ID_SCOPE_UNCONFIRMED','Для этой GT нет подтверждения связи ID между Z; сборка разрешена, 3D-оценка заблокирована.')
    labels,support,reviewed,current=snapshot_arrays(path.parent,s,target)
    complete=proof.get('complete_acquired_core') is True or bool(reviewed.all())
    require(complete,'XV_GT_REVIEW','Нет подтверждения полного acquired core.')
    return write_reference(destination,labels,support,inputs.grid(list(labels.shape),row['task']['source_Z'],row['task']['spacing_zyx_um']),project=project,scene=scene,target=target,role=role,authority=dict(proof,complete_acquired_core=complete))

def reprojection_diagnostic(truth,labels,support,spacing):
    from .xy_metrics import evaluate as xy_evaluate
    from .xy_data import components
    return xy_evaluate(np.stack([components(p)[0] for p in truth]),np.stack([components(p)[0] for p in labels]),support,spacing[1:])

def evaluate(unit_path,gt_path,folder):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);u,a=engine.read(unit_path,arrays=True);source=inputs.read(Path(unit_path).parent/'input/input.json',arrays=False)
    require(u['state']=='COMPLETE','XV_PARTIAL_SCORE','PARTIAL_SOLUTION не имеет primary 3D score.')
    gt,truth,support=reference(gt_path,source);binding=dict(unit_sha256=file_hash(unit_path),GT_sha256=file_hash(gt_path))
    path=folder/'evaluation.json'
    if path.exists():
        v=read_json(path);require(v['binding']==binding,'XV_GT_REVISION','Для другой GT нужна новая оценка.');return read_evaluation(path,unit_path)
    score=volume_metrics(truth,a['labels'],support,u['grid']['spacing_zyx_um'])
    xy_diagnostic=reprojection_diagnostic(truth,a['labels'],support,u['grid']['spacing_zyx_um'])
    v=dict(schema='compass.xy-volume-evaluation/1',binding=binding,scene_id=u['scene_id'],target=u['target'],method=u['method'],mode=u['mode'],state='COMPLETE',metrics=score,
        original_GT_authority=gt['authority'],xy_reprojection_diagnostic=xy_diagnostic,CHECK_used_to_select=False,biological_n_added=0,scientific_qualification=False)
    # Copy the separate reference only into evaluation, never the assembler's input.
    import shutil
    ref=folder/'reference';ref.mkdir(exist_ok=True)
    for n in ('reference.json','commit.json',*gt['files']):shutil.copy2(Path(gt_path).parent/n,ref/n)
    atomic_json(path,v);atomic_json(folder/'commit.json',dict(sha256=file_hash(path)));return read_evaluation(path,unit_path)

def read_evaluation(path,unit_path):
    path=Path(path);signature=evaluation_signature(path,unit_path)
    with _verification_lock:
        if signature in _verified_evaluations:
            _verified_evaluations.move_to_end(signature);return deepcopy(_verified_evaluations[signature])
    v=read_json(path);u,a=engine.read(unit_path,arrays=True)
    require(v.get('schema')=='compass.xy-volume-evaluation/1' and v['binding']['unit_sha256']==file_hash(unit_path) and u['state']=='COMPLETE' and read_json(path.parent/'commit.json')==dict(sha256=file_hash(path)),'XV_EVALUATION_CHANGED','Изменена 3D-оценка.')
    rp=path.parent/'reference/reference.json';require(file_hash(rp)==v['binding']['GT_sha256'],'XV_GT_CHANGED','Изменена GT оценки.')
    source=inputs.read(Path(unit_path).parent/'input/input.json',arrays=False);gt,truth,support=reference(rp,source)
    require(volume_metrics(truth,a['labels'],support,u['grid']['spacing_zyx_um'])==v['metrics'],'XV_METRICS_CHANGED','Метрики не соответствуют маскам/GT.')
    require(all(v[k]==u[k] for k in ('scene_id','target','method','mode')) and v['state']=='COMPLETE' and v['original_GT_authority']==gt['authority'] and v['xy_reprojection_diagnostic']==reprojection_diagnostic(truth,a['labels'],support,u['grid']['spacing_zyx_um']) and v['CHECK_used_to_select'] is False and v['biological_n_added']==0 and v['scientific_qualification'] is False,'XV_EVALUATION_CHANGED','Диагностика или происхождение оценки не воспроизводятся.')
    require(evaluation_signature(path,unit_path)==signature,'XV_CHANGED','Данные изменились во время проверки.')
    with _verification_lock:
        _verified_evaluations[signature]=deepcopy(v)
        while len(_verified_evaluations)>256:_verified_evaluations.popitem(last=False)
    return v

def _summary(score):
    return dict(AP50=score['metrics']['AP50']['value'],AP75=score['metrics']['AP75']['value'],split=score['topology']['N_split_GT'],merge=score['topology']['N_merge_pred'],count=score['absolute_count_error'])

def training_links(s, labels, truth):
    """Physical link distributions of one complete TRAIN, shared by both selectors."""
    from .xy_volume_graph import components,candidates as edges_for
    spacing=s['grid']['spacing_zyx_um'];distances=[]
    require(s['grid']['extent']=='CORE_ONLY','XV_CALIBRATION_EXTENT','Калибровка v0.1 использует полный acquired core.')
    nodes,index=components(labels,s['grid']);assignment={}
    for n in nodes:
        ids,count=np.unique(truth[n['z']][index[n['z']]==n['id']+1],return_counts=True);j=int(count.argmax());assignment[n['id']]=int(ids[j]) if count[j]>.5*n['area'] else 0
    permissive=profiles.profile('G0',spacing)['parameters'];permissive.update(tau_iou=1e-12,L_max_um=1e9)
    edges=edges_for(nodes,index,permissive)
    def stats(values):
        return dict(count=len(values),quantiles={str(q):float(np.quantile(values,q,method='linear')) for q in (0.,.05,.25,.5,.75,.95,1.)} if values else None)
    groups={True:[],False:[]}
    for e in edges:
        correct=bool(assignment[e['a']] and assignment[e['a']]==assignment[e['b']]);groups[correct].append(e)
        if correct:distances.append(e['d_um'])
    degree={n['id']:[0,0] for n in nodes}
    for e in edges:degree[e['a']][1]+=1;degree[e['b']][0]+=1
    distribution=dict(scene_id=s['scene_id'],reference='BASE_TRAIN_ORIGINAL_3D_GT',GT_objects=len(np.unique(truth[truth>0])),GT_objects_per_XY=stats([len(np.unique(p[p>0])) for p in truth]),unassigned_BASE_components=sum(not x for x in assignment.values()),incoming_candidates=stats([v[0] for v in degree.values()]),outgoing_candidates=stats([v[1] for v in degree.values()]),links={name:dict(IoU=stats([e['IoU'] for e in es]),distance_um=stats([e['d_um'] for e in es]),area_ratio=stats([nodes[e['b']]['area']/nodes[e['a']]['area'] for e in es])) for name,es in [('correct',groups[True]),('incorrect_or_unassigned',groups[False])]})
    return distances,distribution

def calibration_inputs(input_paths,gt_paths):
    require(len(input_paths)==len(gt_paths)==2,'BLOCKED_ASSEMBLY_PROFILE','Нужны оба TRAIN.')
    sources=[inputs.read(p,arrays=False) for p in input_paths];a,b=sources
    require(a['role']==b['role']=='TRAIN' and a['scene_id']!=b['scene_id'] and all(a[k]==b[k] for k in ('project_id','target','environment_kind')) and a['grid']['spacing_zyx_um']==b['grid']['spacing_zyx_um'],'CHECK_CALIBRATION_FORBIDDEN','Только два TRAIN одного проекта/канала.')
    require(all(s['provenance']['mode']=='BASE' and (s['environment_kind']=='SYNTHETIC' or s['provenance']['weights_sha256']==MODEL_SHA256) for s in sources),'XV_BASE_REFERENCE','Профиль строится по исходной модели на обоих TRAIN.')
    arrays=[inputs.read(p)[1] for p in input_paths];refs=[reference(p,s) for p,s in zip(gt_paths,sources)]
    require(all(np.any(t) for _,t,_ in refs),'BLOCKED_ASSEMBLY_PROFILE','Оба TRAIN должны иметь положительную 3D reference.')
    spacing=a['grid']['spacing_zyx_um']
    distances=[];distributions=[]
    for s,x,(_,truth,_) in zip(sources,arrays,refs):
        values,distribution=training_links(s,x['labels'],truth)
        distances.extend(values);distributions.append(distribution)
    return dict(sources=sources,arrays=arrays,refs=refs,spacing=spacing,distances=distances,distributions=distributions,
        input_hashes=[file_hash(p) for p in input_paths],GT_hashes=[reference_identity(v) for v,_,_ in refs])

def calibration_plan(prepared,method,python=None):
    scales=[float(np.quantile(prepared['distances'],q,method='linear')) for q in (.9,.95,1.)] if prepared['distances'] else None
    return dict(schema='compass.xy-volume-candidate-table/1',binding=dict(inputs=prepared['input_hashes'],GT=prepared['GT_hashes'],method=method,runtime=engine.runtime(method,python)),
        parameters=profiles.candidates(method,prepared['spacing'],scales),TRAIN_distributions=prepared['distributions'])

def calibrate(input_paths,gt_paths,method,folder,*,python=None,boundary=lambda:None,progress=lambda **kw:None,prepared=None,guard_folder=None):
    info=prepared or calibration_inputs(input_paths,gt_paths);sources=info['sources'];a,b=sources;refs=info['refs'];arrays=info['arrays'];spacing=info['spacing'];distances=info['distances'];distributions=info['distributions']
    require([file_hash(p) for p in input_paths]==info['input_hashes'] and [reference_identity(read_json(p)) for p in gt_paths]==info['GT_hashes'],'XV_CALIBRATION_CHANGED','Изменены подготовленные TRAIN inputs.')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    require(distances or method=='U0','BLOCKED_ASSEMBLY_PROFILE','Нет подтверждённых соседних TRAIN-связей для physical gates.')
    scales=[float(np.quantile(distances,q,method='linear')) for q in (.9,.95,1.)] if distances else None
    table=profiles.candidates(method,spacing,scales);binding=dict(inputs=[file_hash(p) for p in input_paths],GT=[reference_identity(v) for v,_,_ in refs],method=method,runtime=engine.runtime(method,python))
    candidate_plan=dict(schema='compass.xy-volume-candidate-table/1',binding=binding,parameters=table,TRAIN_distributions=distributions)
    cp=folder/'candidates.json'
    if cp.exists():require(read_json(cp)==candidate_plan,'XV_CALIBRATION_CHANGED','Изменены входы/кандидаты/runtime.')
    else:atomic_json(cp,candidate_plan)
    # A predeclared G0 baseline establishes AP75/count/topology guards.
    guards=[]
    for i,(p,gt) in enumerate(zip(input_paths,gt_paths)):
        base=profiles.profile('G0',spacing,environment=a['environment_kind']);dest=(Path(guard_folder) if guard_folder else folder/'guard-G0')/str(i)
        engine.assemble(p,base,dest,calibrating=True,boundary=boundary)
        guards.append(_summary(evaluate(dest/'unit.json',gt,dest/'evaluation')['metrics']))
    atomic_json(folder/'guards.json',guards)
    results=[]
    for j,params in enumerate(table):
        boundary();scores=[];errors=[]
        for i,(p,gt) in enumerate(zip(input_paths,gt_paths)):
            try:
                dest=folder/'candidates'/str(j)/str(i);pr=profiles.profile(method,spacing,environment=a['environment_kind'],parameters=params)
                engine.assemble(p,pr,dest,python=python,calibrating=True,boundary=boundary,progress=progress)
                scores.append(_summary(evaluate(dest/'unit.json',gt,dest/'evaluation')['metrics']))
            except Exception as e:
                if getattr(e,'code','') not in ('XV_PARTIAL_SCORE','XV_GRAPH_BUDGET','USEG_UNSUPPORTED_FOREGROUND'):raise
                errors.append(dict(source=i,reason=str(e)))
        admitted=len(scores)==2 and all(s['AP75']>=g['AP75']-profiles.RECIPE['calibration']['AP75_max_regression_to_G0'] and all(s[k]<=g[k]*profiles.RECIPE['calibration']['topology_count_max_multiplier_to_G0']+profiles.RECIPE['calibration']['topology_count_max_additive_to_G0'] for k in ('split','merge','count')) for s,g in zip(scores,guards))
        results.append(dict(candidate=j,scores=scores,errors=errors,admitted=admitted,mean_AP50=sum(s['AP50'] for s in scores)/2 if len(scores)==2 else None))
        atomic_json(folder/'scores.json',results);progress(stage='CALIBRATE_TRAIN',completed=j+1,total=len(table))
    valid=[r for r in results if r['admitted']];require(valid,'BLOCKED_ASSEMBLY_PROFILE','Нет законченного кандидата, прошедшего TRAIN guards.')
    best=max(r['mean_AP50'] for r in valid);chosen=min(r['candidate'] for r in valid if r['mean_AP50']>=best-1e-8)
    c=dict(schema='compass.xy-volume-profile-selection/1',state='FROZEN',role='TRAIN',CHECK_used=False,environment_kind=a['environment_kind'],sources=[s['scene_id'] for s in sources],source_bindings=[dict(scene_id=s['scene_id'],project_id=s['project_id'],target=s['target'],role=s['role'],environment_kind=s['environment_kind'],grid=s['grid'],provenance=s['provenance'],GT_snapshot_sha256=v['authority']['source_sha256']) for s,(v,_,_) in zip(sources,refs)],project_id=a['project_id'],target=a['target'],spacing_zyx_um=spacing,
        binding=binding,candidate_distance_quantiles=scales,TRAIN_distributions=distributions,candidate_table=table,results=results,guards=guards,chosen=chosen,prior_CHECK_exposure=['ARCHIVED_BASE_CHECK_EXPOSURE'] if a['environment_kind']=='REAL' else [],qualification='TRAIN_FIT_NOT_INDEPENDENT',recipe_sha256=profiles.RECIPE_SHA)
    c['sha256']=digest(c);pr=profiles.profile(method,spacing,environment=a['environment_kind'],parameters=table[chosen],selection=c)
    atomic_json(folder/'selection.json',c);atomic_json(folder/'profile.json',pr);return pr

def validate_selection(c,parameters,method):
    require(c.get('schema')=='compass.xy-volume-profile-selection/1' and c.get('sha256')==digest({k:v for k,v in c.items() if k!='sha256'}) and c['binding']['method']==method and c['recipe_sha256']==profiles.RECIPE_SHA,'BLOCKED_ASSEMBLY_PROFILE','Нет проверенного TRAIN selection receipt.')
    require(c['candidate_table'][c['chosen']]==parameters and 0<len(c['candidate_table'])<=12 and len(c['results'])==len(c['candidate_table']),'BLOCKED_ASSEMBLY_PROFILE','Изменена выбранная кандидатная таблица.')
    require(c['candidate_table']==profiles.candidates(method,c['spacing_zyx_um'],c['candidate_distance_quantiles']),'XV_CANDIDATES_CHANGED','Материализованная таблица не соответствует TRAIN recipe.')
    require(len(c['source_bindings'])==len(c['guards'])==2 and all(s['role']=='TRAIN' and s['environment_kind']==c['environment_kind'] and s['project_id']==c['project_id'] and s['target']==c['target'] and s['provenance']['mode']=='BASE' and (c['environment_kind']=='SYNTHETIC' or s['provenance']['weights_sha256']==MODEL_SHA256) for s in c['source_bindings']),'BLOCKED_ASSEMBLY_PROFILE','Нет двух исходных BASE/TRAIN bindings нужного типа данных.')
    valid=[]
    for i,r in enumerate(c['results']):
        scores=r['scores'];admitted=len(scores)==2 and all(s['AP75']>=g['AP75']-profiles.RECIPE['calibration']['AP75_max_regression_to_G0'] and all(s[k]<=g[k]*profiles.RECIPE['calibration']['topology_count_max_multiplier_to_G0']+profiles.RECIPE['calibration']['topology_count_max_additive_to_G0'] for k in ('split','merge','count')) for s,g in zip(scores,c['guards']))
        mean=sum(s['AP50'] for s in scores)/2 if len(scores)==2 else None
        require(r['candidate']==i and r['admitted']==admitted and r['mean_AP50']==mean,'XV_SELECTION_CHANGED','Изменены TRAIN scores/guards.')
        if admitted:valid.append(r)
    require(valid,'BLOCKED_ASSEMBLY_PROFILE','Нет допустимых TRAIN результатов.')
    best=max(r['mean_AP50'] for r in valid);require(c['chosen']==min(r['candidate'] for r in valid if r['mean_AP50']>=best-1e-8),'XV_SELECTION_CHANGED','Выбран не заданный рецептом TRAIN профиль.')
