"""GT-free acquired-grid assembly with durable pieces and one strict reader."""
import importlib.metadata,json,os,platform,shutil,time
from pathlib import Path
import numpy as np
import tifffile
from .core import atomic_json,file_hash
from .remote_contracts import digest,read_json,require,relative
from . import xy_volume_input as inputs,xy_volume_graph as graph,xy_volume_profiles as profiles
from collections import OrderedDict
from copy import deepcopy
from threading import RLock

SCHEMA='compass.xy-volume-unit/1'
_verified_units=OrderedDict();_unit_verification_lock=RLock()

def checked(root,name,h):
    root=Path(root).resolve();relative(name);p=root/name
    require(not p.is_symlink() and p.resolve().is_relative_to(root) and p.is_file() and file_hash(p)==h,'XV_CHANGED','Изменён файл объёмного результата.',file=name)
    return p

def runtime(method,python=None):
    v=dict(device='CPU',Python=platform.python_version(),platform=platform.machine(),
        versions={n:importlib.metadata.version(n) for n in ('numpy','scipy','tifffile')},
        engine={n:file_hash(Path(__file__).with_name(n+'.py')) for n in ('xy_volume_graph','xy_volume_runtime','xy_volume_profiles','xy_volume_input')})
    if method=='U0':
        require(python and Path(python).is_file(),'USEG_ENVIRONMENT_UNAVAILABLE','Не установлена отдельная среда uSegment3D.')
        pin=Path(python).parent.parent/'source-pin.json';v['sidecar']=file_hash(pin)
        v['worker']=file_hash(Path(__file__).with_name('xy_volume_useg_worker.py'))
    return v

def objects(labels,g):
    rows=[];core=np.asarray(g['core_indices']);spacing=np.asarray(g['spacing_zyx_um']);offset=np.asarray(g['origin_zyx_um'])
    for id_ in np.unique(labels):
        if not id_:continue
        z,y,x=np.nonzero(labels==id_);count=int(np.isin(z,core).sum());p=np.stack([z,y,x],1)
        rows.append(dict(global_id=int(id_),voxels_context=len(z),voxels_core=count,voxel_occupancy_um3=float(count*np.prod(spacing)),
            center_zyx_um=((p.mean(0)+.5)*spacing+offset).tolist(),bbox_zyx=[p.min(0).tolist(),(p.max(0)+1).tolist()],halo_only=count==0,
            censored_Z=bool(np.isin(z,[0,len(labels)-1]).any()),XY_border=bool((y==0).any() or (x==0).any() or (y==labels.shape[1]-1).any() or (x==labels.shape[2]-1).any())))
    return rows

def delta_map(nodes,index,result):
    pairs,counts=np.unique(np.stack([index.ravel(),result.ravel()],1),axis=0,return_counts=True)
    overlap=[dict(node_id=int(a)-1,output_id=int(b),voxels=int(n)) for (a,b),n in zip(pairs,counts) if a and b]
    splits=sum(len({r['output_id'] for r in overlap if r['node_id']==n['id']})>1 for n in nodes)
    merges=sum(len({r['node_id'] for r in overlap if r['output_id']==i and nodes[r['node_id']]['z']==z})>1 for i in np.unique(result) if i for z in range(len(result)))
    return dict(overlap=overlap,foreground_removed=int(((index>0)&(result==0)).sum()),foreground_added=int(((index==0)&(result>0)).sum()),split_input_components=splits,merged_input_components_within_XY=merges,
        uncertainty=dict(state='NOT_ESTIMATED',reason='INDIRECT_RECONSTRUCTION_HAS_NO_LINK_CERTIFICATE'),probability=None,probability_reason='NOT_AVAILABLE_EXTERNAL_FG')

def assemble(input_path,profile,folder,**kwargs):
    import fcntl
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    with (folder/'writer.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XV_WRITER','Эта единица уже исполняется.')
        return _assemble(input_path,profile,folder,**kwargs)

def _assemble(input_path,profile,folder,*,python=None,boundary=lambda:None,progress=lambda **kw:None,calibrating=False,publish_commit=None):
    """No GT path/loader is accepted. A different binding requires a new folder."""
    start=time.monotonic();folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    source,a=inputs.read(input_path);profiles.validate(profile,deploy=not calibrating)
    require(source['environment_kind']==profile['environment_kind'],'XV_ENVIRONMENT','Нельзя смешивать REAL и SYN.')
    if source['environment_kind']=='REAL' and not calibrating:
        c=profile['calibration'];require(c['project_id']==source['project_id'] and c['target']==source['target'] and c['spacing_zyx_um']==source['grid']['spacing_zyx_um'],'BLOCKED_ASSEMBLY_PROFILE','Профиль относится к другому проекту/каналу/шагу.')
    require(not calibrating or source['role']=='TRAIN','CHECK_CALIBRATION_FORBIDDEN','Подбор сборщика допускается только на TRAIN.')
    facts=runtime(profile['method'],python);binding=dict(input_sha256=file_hash(input_path),profile_sha256=digest(profile),runtime_sha256=digest(facts),calibration_only=bool(calibrating))
    marker=folder/'binding.json'
    if marker.exists():require(read_json(marker)==binding,'XV_GENERATION_CHANGED','Вход, профиль или runtime изменён; нужна новая generation.')
    else:atomic_json(marker,binding)
    if (folder/'commit.json').exists():return read(folder/'unit.json')
    labels=a['labels'];g=source['grid'];require(labels.size<=128*1024**2,'XV_RESOURCE','Объём превышает бюджет; данные не усечены.')
    require(shutil.disk_usage(folder).free>=max(64*1024**2,labels.nbytes*8),'XV_DISK','Недостаточно места для безопасной сборки.')
    boundary();progress(stage='VERIFY_INPUT',completed=0,total=1)
    stage=folder/'graph-stage.json'
    if stage.exists():
        record=read_json(stage);require(record['binding']==binding,'XV_CHANGED','Другой committed graph.')
        nodes=read_json(checked(folder,'nodes.json',record['nodes']));edges=read_json(checked(folder,'candidates.json',record['edges']))
        index=np.load(checked(folder,'node-index.npy',record['index']),allow_pickle=False)
    else:
        nodes,index=graph.components(labels,g)
        require(len(nodes)<=100000,'XV_GRAPH_BUDGET','Слишком много узлов для текущего CPU-профиля.')
        edges=graph.candidates(nodes,index,profile['parameters'],boundary) if profile['method']!='U0' else []
        atomic_json(folder/'nodes.json',nodes);atomic_json(folder/'candidates.json',edges);np.save(folder/'node-index.npy',index,allow_pickle=False)
        atomic_json(stage,dict(binding=binding,nodes=file_hash(folder/'nodes.json'),edges=file_hash(folder/'candidates.json'),index=file_hash(folder/'node-index.npy')))
    progress(stage='GRAPH_COMMITTED',nodes=len(nodes),edges=len(edges),completed=0,total=1)
    if profile['method']=='U0':
        from .xy_volume_useg import execute
        result,sidecar=execute(labels,profile,folder/'sidecar',python,boundary,progress)
        diagnostics=delta_map(nodes,index,result);diagnostics['execution']=sidecar;state='COMPLETE'
    else:
        def cache(i,value):
            p=folder/'pieces'/(str(i)+'.json');cp=p.with_suffix('.commit')
            if value is None:
                if not cp.exists():return None
                require(read_json(cp)==dict(binding=binding,sha256=file_hash(p)),'XV_CHANGED','Изменён solver certificate.');return read_json(p)
            atomic_json(p,value);atomic_json(cp,dict(binding=binding,sha256=file_hash(p)))
        solution=graph.global_links(nodes,edges,profile['parameters'],boundary,progress,cache) if profile['method']=='G1' else graph.pairwise(nodes,edges,profile['parameters'],boundary)
        result,mapping=graph.assign(nodes,index,edges,solution);diagnostics=dict(solution=solution,local_global_map=mapping,foreground_removed=0,foreground_added=0,
            optimum_is_delivered_partition=solution['selected']==solution['candidate_selected']);state=solution['state']
    boundary()
    # Portable output copies only the neutral allowlisted input, never legacy GT.
    inp=folder/'input';inp.mkdir(exist_ok=True)
    for n in ('input.json','commit.json',*source['files']):
        dest=inp/n
        if not dest.exists():shutil.copy2(Path(input_path).parent/n,dest)
        require(file_hash(dest)==file_hash(Path(input_path).parent/n),'XV_CHANGED','Скопирован другой нейтральный вход.')
    atomic_json(folder/'profile.json',profile);atomic_json(folder/'runtime.json',facts);atomic_json(folder/'diagnostics.json',diagnostics)
    core=g['core_indices'];core_labels=result[core];support=a['observation_support'][core];image=a['image'][core]
    for n,array in [('labels_core',core_labels),('observation_support',support),('image',image)]+([('labels_context',result)] if g['extent']=='OBSERVED_CONTEXT' else []):
        tmp=folder/('.'+n+'.writing.tif');tifffile.imwrite(tmp,array,metadata=dict(axes='ZYX'),photometric='minisblack',compression='deflate');tmp.replace(folder/(n+'.ome.tif'))
    obj=objects(result,g);(folder/'objects.jsonl').write_text(''.join(json.dumps(r,sort_keys=True,allow_nan=False)+'\n' for r in obj))
    names=['profile.json','runtime.json','diagnostics.json','objects.jsonl','nodes.json','candidates.json','labels_core.ome.tif','observation_support.ome.tif','image.ome.tif']
    if g['extent']=='OBSERVED_CONTEXT':names.append('labels_context.ome.tif')
    names+=['input/'+n for n in ('input.json','commit.json',*source['files'])]
    unit=dict(schema=SCHEMA,binding=binding,project_id=source['project_id'],scene_id=source['scene_id'],target=source['target'],role=source['role'],mode=source['provenance']['mode'],environment_kind=source['environment_kind'],method=profile['method'],grid=g,
        state=state,result='NONEMPTY' if core_labels.any() else 'EMPTY',object_count_core=sum(not r['halo_only'] for r in obj),ambiguous_links=len(diagnostics.get('solution',{}).get('uncertainties',[])),
        acquired_case='EMPTY' if not labels.any() else 'SINGLE_PLANE' if len(labels)==1 else 'MULTI_PLANE',elapsed_seconds=time.monotonic()-start,biological_n=1,scientific_qualification=False,files={n:file_hash(folder/n) for n in names})
    from .xy_qc_diagnostics import attach_assembly
    qc_files=attach_assembly(input_path,folder,unit)
    if qc_files:unit['files'].update({n:file_hash(folder/n) for n in qc_files})
    def commit():
        atomic_json(folder/'unit.json',unit);atomic_json(folder/'commit.json',dict(schema=SCHEMA,sha256=file_hash(folder/'unit.json')))
    if publish_commit:publish_commit(commit)
    else:commit()
    value=read(folder/'unit.json');progress(stage='MASKS_READY',completed=1,total=1);return value

def _read_signature(path):
    """Closed file identities, including ctime and the neutral directory roster."""
    path=Path(path);root=path.parent;unit=read_json(path)
    paths=[path,root/'commit.json',root/'input',profiles.RECIPE_PATH,profiles._SOURCES]
    paths += [root/relative(n) for n in unit['files']]
    paths += [profiles._SOURCES.parent/relative(n) for n in read_json(profiles._SOURCES)['files']]
    values=[]
    for p in paths:
        s=p.lstat();require(not p.is_symlink(),'XV_CHANGED','Изменена ссылка файла результата.')
        values.append((str(p.resolve()),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns))
    return tuple(values)

def read(path,arrays=False,*,strict=False):
    # Reports revisit immutable units as later scenes arrive. Keep metadata only;
    # arrays are always loaded/verified when a viewer or numerical stage asks.
    try:signature=_read_signature(path)
    except OSError as error:require(False,'XV_CHANGED','Не хватает файла сохранённого объёма.',detail=str(error))
    key=str(Path(path).resolve())
    if not arrays and not strict:
        with _unit_verification_lock:
            cached=_verified_units.get(key)
            if cached and cached[0]==signature:
                _verified_units.move_to_end(key);return deepcopy(cached[1])
    result=_read(path,arrays)
    require(signature==_read_signature(path),'XV_CHANGED','Результат изменился во время проверки.')
    with _unit_verification_lock:
        _verified_units[key]=(signature,deepcopy(result[0] if arrays else result));_verified_units.move_to_end(key)
        while len(_verified_units)>2048:_verified_units.popitem(last=False)
    return result

def _read(path,arrays=False):
    path=Path(path);root=path.parent;v=read_json(path)
    require(v.get('schema')==SCHEMA and v['method'] in profiles.METHODS and v['state'] in ('COMPLETE','PARTIAL_SOLUTION'),'XV_SCHEMA','Нужен результат сборки XY→3D.')
    require(read_json(root/'commit.json')==dict(schema=SCHEMA,sha256=file_hash(path)),'XV_CHANGED','Нет корректного commit объёма.')
    required={'input/input.json','input/commit.json','profile.json','runtime.json','nodes.json','candidates.json','diagnostics.json','objects.jsonl','labels_core.ome.tif','observation_support.ome.tif','image.ome.tif'}
    require(required<=set(v['files']),'XV_INCOMPLETE','Нет обязательных данных объёма.')
    for n,h in v['files'].items():checked(root,n,h)
    source,a=inputs.read(root/'input/input.json');p=profiles.validate(read_json(root/'profile.json'),deploy=not v['binding']['calibration_only'])
    require(v['binding']['input_sha256']==file_hash(root/'input/input.json') and v['binding']['profile_sha256']==digest(p) and v['binding']['runtime_sha256']==digest(read_json(root/'runtime.json')),'XV_CHANGED','Не совпали input/profile/runtime bindings.')
    require(all(v[k]==source[k] for k in ('project_id','scene_id','target','role','environment_kind','grid')) and v['mode']==source['provenance']['mode'] and v['method']==p['method'],'XV_BINDING','Объём относится к другой сцене/модели.')
    core=v['grid']['core_indices'];shape=[len(core),*v['grid']['shape_zyx'][1:]];labels=inputs.stack(root/'labels_core.ome.tif',shape);support=inputs.stack(root/'observation_support.ome.tif',shape);image=inputs.stack(root/'image.ome.tif',shape)
    require(labels.dtype==np.uint32 and labels.shape==a['labels'][core].shape and np.array_equal(support,a['observation_support'][core]) and np.array_equal(image,a['image'][core]),'XV_GRID','Неверный labels/support/W grid.')
    full=inputs.stack(root/'labels_context.ome.tif',v['grid']['shape_zyx']) if v['grid']['extent']=='OBSERVED_CONTEXT' else labels
    require(full.shape==a['labels'].shape and np.array_equal(full[core],labels),'XV_GRID','Изменены core/context IDs.')
    if v['method'] in ('G0','G1'):require(np.array_equal(full>0,a['labels']>0),'XV_FOOTPRINT','Граф изменил исходные footprints.')
    else:require(not np.any((full>0)&(a['labels']==0)),'USEG_LEAK','U0 вышел за foreground.')
    obj=[json.loads(x) for x in (root/'objects.jsonl').read_text().splitlines()]
    require(obj==objects(full,v['grid']) and v['object_count_core']==sum(not r['halo_only'] for r in obj) and v['result']==('NONEMPTY' if labels.any() else 'EMPTY'),'XV_AGGREGATE_CHANGED','Изменены агрегаты/objects.')
    return (v,dict(labels=labels,context_labels=full,image=image,support=support,objects=obj,input=a,diagnostics=read_json(root/'diagnostics.json'))) if arrays else v
