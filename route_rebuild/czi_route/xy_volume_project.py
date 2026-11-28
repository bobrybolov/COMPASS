"""GT-free PROJECT prediction and a full scene×target roster with explicit gaps."""
import hashlib,os,signal,subprocess,time
from pathlib import Path
import numpy as np
import tifffile
from .core import atomic_json,file_hash,MODEL_SHA256,TARGETS
from .remote_contracts import read_json,require,digest,relative
from . import xy_volume_input as I,xy_volume_workflow as W
from .xy_protocol import PROFILE

RAW_IMAGE_SCHEMA='compass.xy-raw-check-image-input/1'
RAW_SUPPORT='REGISTERED_FINITE_FULL_RAW_XY_RECTANGLE'

def image_bundle(folder,image,geometry,*,project,scene,target,role,mode,preparation_sha256,raw_check=False):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);require(image.dtype==np.float32 and np.isfinite(image).all() and image.shape==tuple(geometry['shape_zyx']),'XV_IMAGE','Нужен конечный модельный вход ZYX.')
    require(not raw_check or role=='CHECK' and mode=='BASE','XY_ABC_SCOPE','RAW-контроль предназначен для BASE на CHECK.')
    h=I.image_hash(image);v=dict(schema=RAW_IMAGE_SCHEMA if raw_check else 'compass.xy-image-input/1',project_id=project,scene_id=scene,target=target,role=role,environment_kind='REAL',grid=geometry,mode=mode,preparation_sha256=preparation_sha256,image_sha256=h)
    p=folder/'image.json'
    if p.exists():require(read_json(p)==dict(v,file_sha256=file_hash(folder/'image.ome.tif')),'XV_IMAGE_CHANGED','Изменён W input.')
    else:
        tifffile.imwrite(folder/'image.ome.tif',image,metadata=I.ome_metadata(image),photometric='minisblack',compression='deflate');v['file_sha256']=file_hash(folder/'image.ome.tif');atomic_json(p,v)
    return p

def read_image(path):
    path=Path(path);v=read_json(path);require(v.get('schema') in ('compass.xy-image-input/1',RAW_IMAGE_SCHEMA)
        and v['environment_kind']=='REAL' and v['role'] in ('TRAIN','CHECK','PROJECT'),'XV_IMAGE','Неизвестный GT-free XY input.')
    require(v['schema']!=RAW_IMAGE_SCHEMA or v['role']=='CHECK' and v['mode']=='BASE',
            'XY_ABC_SCOPE','RAW-контроль предназначен для BASE на CHECK.')
    require(set(v)=={'schema','project_id','scene_id','target','role','environment_kind','grid','mode','preparation_sha256','image_sha256','file_sha256'},'XV_GT_FIREWALL','Лишние поля image input.')
    from .xy_volume_runtime import checked
    a=I.stack(checked(path.parent,'image.ome.tif',v['file_sha256']),v['grid']['shape_zyx'])
    require(a.dtype==np.float32 and np.isfinite(a).all() and I.image_hash(a)==v['image_sha256'],'XV_IMAGE_CHANGED','Изменён нормализованный model input.')
    g=v['grid'];require(g==I.grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um'],g['core_indices']),'XV_GRID','Неверная acquired geometry.');return v,a

def predict(path,weights,folder,*,python,model_folder=None,reuse_input=None,execution_profile=None,boundary=lambda:None,progress=lambda **kw:None,maximum_seconds=7200):
    path=Path(path);folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);v,image=read_image(path);weights=Path(weights);h=file_hash(weights)
    if v['mode']=='BASE':require(h==MODEL_SHA256,'XY_BASE','Нужны исходные CPSAM weights.')
    else:
        from .xy_models import accept
        require(model_folder,'XY_MODEL_EVIDENCE','Для PROJECT нужны принятые XY weights и полный model evidence.')
        card=read_json(Path(model_folder)/'model_manifest.json');card=accept(model_folder,target=v['target'],mode=v['mode'],input_sha256=card['training_input_sha256'],environment='REAL');require(card['sha256']==h,'XY_MODEL_CHANGED','Другие веса модели.')
    producer={n:file_hash(Path(__file__).with_name(n+'.py')) for n in ('xy_volume_project','xy_volume_predict_worker','xy_backend','full_cellpose')}
    binding=dict(image_sha256=file_hash(path),weights_sha256=h,mode=v['mode'],profile_sha256=digest(PROFILE),producer=producer,execution_profile_sha256=digest(execution_profile) if execution_profile else None);pointer=folder/'binding.json'
    if pointer.exists():require(read_json(pointer)==binding,'XV_PREDICTION_CHANGED','Изменён input/model/profile.')
    else:atomic_json(pointer,binding)
    output=folder/'neutral/input.json'
    if output.exists():
        actual=I.read(output,False);prediction_binding(v,actual,h)
        from .xy_qc_diagnostics import capture,source_folder
        # A stop after neutral commit can precede publication of the sidecar.
        # Recover from the same committed planes without repeating inference.
        planes=folder/'planes'
        if not (source_folder(output)/'commit.json').exists() and (planes/'binding.json').is_file():
            capture(output,planes)
        return output
    require(Path(python).is_file(),'XV_INFERENCE_ENVIRONMENT','Выберите полную Cellpose CPU среду.')
    request=folder/'request.json';atomic_json(request,dict(image=str(path.resolve()),weights=str(weights.resolve()),expected=h,model_folder=str(Path(model_folder).resolve()) if model_folder else None,reuse_input=str(Path(reuse_input).resolve()) if reuse_input else None,execution_profile=execution_profile,maximum_seconds=maximum_seconds))
    worker=Path(__file__).with_name('xy_volume_predict_worker.py');start=time.monotonic()
    with (folder/'prediction.log').open('a') as log:
        child_env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1');child_env.pop('PYTHONHOME',None)
        child_env['CUDA_VISIBLE_DEVICES']=execution_profile['gpu_uuid'] if execution_profile and execution_profile['device']=='cuda' else ''
        if execution_profile and execution_profile['device']=='cuda':child_env['CUBLAS_WORKSPACE_CONFIG']=':4096:8'
        child=subprocess.Popen([str(python),'-B',str(worker),str(request)],stdout=log,stderr=subprocess.STDOUT,start_new_session=True,env=child_env)
        try:
            while child.poll() is None:
                boundary();require(time.monotonic()-start<maximum_seconds,'XV_PREDICTION_LIMIT','Истёк budget; committed XY сохранены.')
                pp=folder/'progress.json'
                if pp.exists():progress(**read_json(pp))
                time.sleep(.2)
            require(child.returncode==0,'XV_PREDICTION_FAILED','Ошибка полного Cellpose XY.',log=(folder/'prediction.log').read_text()[-2500:])
        finally:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=10)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
    require((folder/'prediction-complete.json').is_file(),'XV_PREDICTION_INCOMPLETE','Нет committed XY prediction.')
    complete=read_json(folder/'prediction-complete.json');require(file_hash(folder/'labels.npy')==complete['sha256'],'XV_PREDICTION_CHANGED','Изменены committed XY masks.')
    labels=np.load(folder/'labels.npy',allow_pickle=False);model_runtime=I.declared_runtime('KNOWN',runtime=complete['runtime'])
    if reuse_input and (folder/'reuse.json').exists() and read_json(folder/'reuse.json')['neural_planes_reused']:
        reused=I.read(reuse_input,False)['provenance']['model_runtime']
        if reused.get('state')!='KNOWN' or reused.get('runtime')!=complete['runtime']:
            model_runtime=I.declared_runtime('UNKNOWN',reason='REUSED_PLANES_HAVE_DIFFERENT_OR_UNRECORDED_RUNTIME',new_planes_runtime=complete['runtime'],reused_planes_runtime=reused)
    support_origin=RAW_SUPPORT if v['schema']==RAW_IMAGE_SCHEMA else 'REGISTERED_FINITE_FULL_W_RECTANGLE'
    result=I.write(folder/'neutral',labels,image,np.ones(image.shape,np.uint8),project=v['project_id'],scene=v['scene_id'],target=v['target'],role=v['role'],geometry=v['grid'],provenance=dict(weights_sha256=h,model_input_sha256=v['image_sha256'],inference_profile_sha256=digest(PROFILE),preparation_sha256=v['preparation_sha256'],model_runtime=model_runtime,mode=v['mode'],support_origin=support_origin))
    from .xy_qc_diagnostics import capture
    capture(result,folder/'planes')
    return result

def prediction_binding(image_manifest,neutral,weights_sha256):
    require(all(neutral[k]==image_manifest[k] for k in ('project_id','scene_id','target','role','environment_kind','grid'))
        and neutral['provenance']['mode']==image_manifest['mode']
        and neutral['provenance']['weights_sha256']==weights_sha256
        and neutral['provenance']['model_input_sha256']==image_manifest['image_sha256']
        and neutral['provenance']['preparation_sha256']==image_manifest['preparation_sha256']
        and (image_manifest.get('schema')==RAW_IMAGE_SCHEMA)==(neutral['provenance']['support_origin']==RAW_SUPPORT)
        and neutral['provenance']['inference_profile_sha256']==digest(PROFILE),
        'XV_RETURN_MODEL','XY prediction не совпадает с frozen W, weights, режимом или сеткой.')
    return neutral

def train_references(run,folder,*,python=None,authority_bundle=None,selected=None,boundary=lambda:None,progress=lambda **kw:None):
    from .xy_data import validate
    from .xy_volume_check import from_frozen
    run=Path(run);p=read_json(run/'launch-plan.json');ip=run/'inputs/train/input.json'
    selected=p['targets'] if selected is None else selected;require(selected and set(selected)<=set(p['targets']),'XV_SCOPE','Выберите непустой набор TRAIN-каналов.')
    if not ip.is_file():ip=Path(p['input_manifest'])
    data=validate(ip,'TRAIN',require_scope=True);folder=Path(folder);groups={};authorities={}
    if authority_bundle:
        from .xy_volume_check import audit_authorities
        authorities=audit_authorities(ip,authority_bundle);atomic_json(folder/'GT-authority-audit.json',authorities)
    python=python or p.get('python') or str(Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python')
    # Confirm original 3D IDs before spending inference time.
    for target in selected:
        group=[]
        for source in data['sources']:
            root=folder/target/source['scene_key'];gt=root/'GT/reference.json'
            if not gt.exists():gt=from_frozen(ip,source['scene_key'],target,root/'GT',p['project_id'],declaration=authorities.get(source['targets'][target]['task']['id']))
            image,support,geometry=I.image_only(ip,source,target);ib=image_bundle(root/'W',image,geometry,project=p['project_id'],scene=source['scene_key'],target=target,role='TRAIN',mode='BASE',preparation_sha256=source['preparation_manifest']['sha256'])
            # Reuse an exact saved BASE validation, with current W/profile/weights pins.
            state=run/'targets'/target/'state.json';neutral=root/'reused/input.json'
            if not neutral.exists() and state.is_file():
                st=read_json(state);ref=st.get('validations',{}).get('baseline-'+source['scene_key'])
                plan_file=run/'targets'/target/'plan.json'
                if ref and plan_file.is_file():
                    tp=read_json(plan_file);mask=run/'targets'/target/relative(ref['mask']['file'])
                    require(tp['profile_sha256']==digest(PROFILE) and tp['input_sha256']==file_hash(ip) and source['scene_key'] in tp['sources'] and file_hash(mask)==ref['mask']['sha256'],'XV_BASE_REUSE_CHANGED','Сохранённый BASE не совпадает с frozen TRAIN.')
                    with np.load(mask,allow_pickle=False) as z:labels=z['labels']
                    neutral=I.write(root/'reused',labels,image,support,project=p['project_id'],scene=source['scene_key'],target=target,role='TRAIN',geometry=geometry,provenance=dict(weights_sha256=MODEL_SHA256,model_input_sha256=I.image_hash(image),inference_profile_sha256=digest(PROFILE),preparation_sha256=source['preparation_manifest']['sha256'],model_runtime=I.declared_runtime('UNKNOWN',reason='LEGACY_BASE_VALIDATION_DID_NOT_COMMIT_INFERENCE_RUNTIME'),mode='BASE',support_origin='REGISTERED_FINITE_FULL_W_RECTANGLE'))
            if not neutral.exists():neutral=predict(ib,p['base_checkpoint'],root/'BASE',python=python,boundary=boundary,progress=progress)
            group.append((neutral,gt))
        groups[target]=group
    return groups

def prepare_project(source,xy_run,destination,methods,targets,profiles,*,authority_bundle=None,maximum_seconds=7200,method_map=None):
    """Freeze the complete scene roster. Missing upstream input stays visible."""
    from .prepared import validate_binding
    from .datasets import inside
    from .training_plan import explicit_normalization
    from .xy_models import validate_collection
    xy_run=Path(xy_run);lp=read_json(xy_run/'launch-plan.json');snapshot=source['snapshot'];project=snapshot['project_id']
    from .xy_protocol import targets as checked_targets
    from .xy_volume_check import profile_current
    from .xy_volume_profiles import METHODS
    require(checked_targets(targets)==targets and methods and len(set(methods))==len(methods) and set(methods)<=set(METHODS),'XV_SCOPE','Выберите непустой набор каналов и методов.')
    if method_map is not None:require(set(method_map)==set(targets) and set(method_map.values())<=set(methods),'XV_AUTO_SCOPE','Нужен ровно один метод каждого канала.')
    models=validate_collection(xy_run/'model-collection.json',project_id=project,environment='REAL')
    require(lp['project_id']==project and lp['environment_kind']=='REAL' and models['mode']==lp['mode'],'XV_PROJECT_BINDING','XY-модели и запуск относятся к другому проекту или режиму.')
    records={(r['kind'],r['id']):r['value'] for r in snapshot['records']};scenes=sorted([v for (k,_),v in records.items() if k=='scene'],key=lambda s:s['id']);require(scenes,'XV_EMPTY_PROJECT','Нет зарегистрированных сцен.')
    current_profiles={};profile_errors={}
    for key in ((t,m) for t in targets for m in ([method_map[t]] if method_map is not None else methods)):
        pr=profiles.get(key)
        if pr:
            try:
                profile_current(pr,authority_bundle)
                require(pr['environment_kind']=='REAL' and pr['calibration']['project_id']==project and pr['calibration']['target']==key[0],'BLOCKED_ASSEMBLY_PROFILE','Профиль другого проекта/канала.')
                current_profiles[key]=pr
            except Exception as error:
                if not hasattr(error,'code'):raise
                profile_errors[key]=error.code
    destination=Path(destination);staging=destination.parent/(destination.name+'-predictions');staging.mkdir(parents=True,exist_ok=False);entries=[];prediction_rows=[]
    check_rows=[]
    if (xy_run/'check-report.json').is_file():
        from .xy_check import read_report
        check_rows=read_report(xy_run/'check-report.json')['rows']
    for scene in scenes:
        for target in targets:
            reasons=[];neutral=None;prepared=records.get(('prepared',scene['id']));window=records.get(('window',scene['id']));model=models['models'].get(target);image_input=None;geometry=None
            if not model:reasons.append('MISSING_XY_MODEL')
            if not window or window.get('stale'):reasons.append('MISSING_OR_STALE_COMMON_WINDOW')
            if not prepared or prepared.get('stale'):reasons.append('WAITING_UPSTREAM_P05_PREPARATION')
            if target not in scene.get('channel_map',{}):reasons.append('MISSING_SOURCE_CHANNEL')
            if not reasons:
                try:
                    manifest=prepared['manifest'];z,core=validate_binding(manifest,scene,strict=True);require(core==window['source_z'],'XV_WINDOW','P05/core window mismatch.')
                    p=inside(source['directory'],prepared['artifact']['path']);require(p.is_file() and file_hash(p)==prepared['artifact']['sha256'],'XV_PREPARATION_CHANGED','Отсутствует или изменён W source.')
                    observed=[q for q in z if core[0]-2<=q<=core[-1]+2]
                    with np.load(p,allow_pickle=False) as arrays:image=np.asarray(arrays['W_'+target][[z.index(q) for q in observed]])
                    require(image.dtype==np.float32 and image.shape==(len(observed),512,512) and np.isfinite(image).all(),'XV_W','Неверный P05 W layout.')
                    lo,hi=np.percentile(image.astype(np.float64),[1,99.8],method='linear');require(hi>lo,'XV_NORMALIZATION','Вырожденный W; normalization не выполнена.')
                    image=explicit_normalization(image,float(lo),float(hi),clip=True);geometry=I.grid(list(image.shape),observed,[manifest['spacing_z_um'],*manifest['geometry']['target_spacing_yx_um']],[observed.index(q) for q in core])
                    image_input=image_bundle(staging/scene['id']/target/'W',image,geometry,project=project,scene=scene['id'],target=target,role='PROJECT',mode=lp['mode'],preparation_sha256=digest(manifest));reasons.append('WAIT_XY_PREDICTION')
                except (OSError,ValueError,KeyError,IndexError) as error:reasons.append('XV_PREPARATION_INVALID: '+str(error))
                except Exception as error:
                    if not hasattr(error,'code'):raise
                    reasons.append(error.code+': '+str(error))
            reuse=None
            if image_input and model:
                match=next((r for r in check_rows if r['scene_id']==scene['id'] and r['target']==target),None)
                if match:
                    try:
                        reuse=I.export_check(xy_run,match,staging/scene['id']/target/'reuse');require(I.read(reuse,False)['provenance']['weights_sha256']==model['checkpoint_sha256'],'XY_MODEL_CHANGED','Старый CHECK имеет другую модель.')
                    except Exception as error:
                        if not isinstance(error,(OSError,ValueError,KeyError)) and not hasattr(error,'code'):raise
                        reasons.append(getattr(error,'code','XV_REUSE_INVALID')+': '+str(error));reuse=None
            prediction_rows.append(dict(scene_id=scene['id'],target=target,image=str(image_input) if image_input else None,reuse_input=str(reuse) if reuse else None,model=model,model_root=str(xy_run),blockers=[r for r in reasons if r!='WAIT_XY_PREDICTION']))
            for method in ([method_map[target]] if method_map is not None else methods):
                pr=current_profiles.get((target,method));why=list(reasons)+([profile_errors[(target,method)]] if (target,method) in profile_errors else [])
                if pr and geometry and pr['calibration']['spacing_zyx_um']!=geometry['spacing_zyx_um']:pr=None;why.append('BLOCKED_ASSEMBLY_PROFILE_SPACING')
                entries.append(dict(scene_id=scene['id'],target=target,mode=lp['mode'],method=method,profile=pr,input=neutral,blockers=why))
    root=W.create(destination,entries,project_id=project,environment='REAL',scope='PROJECT',maximum_seconds=maximum_seconds)
    import shutil
    for row in prediction_rows:
        if not row['image']:continue
        n='prediction-evidence/'+digest(dict(scene=row['scene_id'],target=row['target']))+'/image.json';dest=root/n;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(row['image'],dest)
        row['image_manifest']=dict(file=n,sha256=file_hash(dest))
        row['reuse_input_sha256']=file_hash(row['reuse_input']) if row['reuse_input'] else None
    atomic_json(root/'prediction-roster.json',dict(schema='compass.xy-volume-prediction-roster/1',input_contract='FROZEN_IMAGE_MODEL_V1',project_id=project,rows=prediction_rows));atomic_json(root/'prediction-roster-commit.json',dict(sha256=file_hash(root/'prediction-roster.json')))
    import shutil
    evidence={}
    for target in targets:
        for name in ('model_manifest.json','plan.json','selection.json','training-report.json'):
            path=xy_run/'targets'/target/name
            if path.is_file():
                n='model-evidence/'+target+'/'+name;dest=root/n;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,dest);evidence[n]=file_hash(dest)
    W.attach_model_origin(root,dict(schema='compass.xy-volume-model-origin/1',files=evidence,BASE_weights_sha256=MODEL_SHA256,large_weights_copied=False));return root

def frozen_image(root,row,*,executing=False):
    """Small manifest stays portable; execution additionally verifies the live W."""
    from .xy_volume_runtime import checked
    proof=row.get('image_manifest')
    if proof:
        manifest=read_json(checked(root,proof['file'],proof['sha256']))
        if executing:
            require(file_hash(row['image'])==proof['sha256'],'XV_PREDICTION_CHANGED','W manifest изменился после фиксации PROJECT.')
            actual,_=read_image(row['image']);require(actual==manifest,'XV_PREDICTION_CHANGED','Изменён W input.')
            if row.get('reuse_input'):require(file_hash(row['reuse_input'])==row['reuse_input_sha256'],'XV_REUSE_CHANGED','Изменились сохранённые XY planes.')
        return manifest
    # Historical PROJECT plans did not embed this proof. They can be opened
    # with their original sources; no stronger frozen lineage is invented.
    return read_image(row['image'])[0]

def resolve_prediction(root,row,*,python,boundary,progress):
    """Commit only a missing prediction; each scene can start assembly immediately."""
    import shutil
    root=Path(root);roster=read_json(root/'prediction-roster.json');require(read_json(root/'prediction-roster-commit.json')==dict(sha256=file_hash(root/'prediction-roster.json')),'XV_PREDICTION_ROSTER_CHANGED','Изменена исходная PROJECT матрица.')
    r=next(r for r in roster['rows'] if r['scene_id']==row['scene_id'] and r['target']==row['target']);require(not r['blockers'] and r['image'] and r['model'],'WAIT_XY_PREDICTION','Нет подготовленного W/принятой модели.')
    frozen_image(root,r,executing=True)
    from .xy_models import validate_collection
    models=validate_collection(Path(r['model_root'])/'model-collection.json',project_id=roster['project_id'],environment='REAL');require(models['models'][r['target']]==r['model'],'XY_MODEL_CHANGED','Изменена модель PROJECT intent.')
    source=Path(r['model_root']);model=r['model'];weights=source/model['checkpoint_file'];folder=root/'prediction-work'/digest(dict(scene=row['scene_id'],target=row['target'],weights=model['checkpoint_sha256']))
    path=predict(r['image'],weights,folder,python=python,model_folder=(source/model['manifest_file']).parent,reuse_input=r.get('reuse_input'),boundary=boundary,progress=progress);name='inputs/'+file_hash(path);dest=root/name
    if not dest.exists():shutil.copytree(path.parent,dest)
    from .xy_qc_diagnostics import copy_source
    copy_source(path,dest/'input.json')
    I.read(dest/'input.json')
    original=read_json(root/'plan.json')
    def commit():
        for old in original['units']:
            if old['scene_id']!=row['scene_id'] or old['target']!=row['target']:continue
            value=dict(schema='compass.xy-volume-input-resolution/1',original_row_sha256=digest(old),prediction_roster_sha256=file_hash(root/'prediction-roster.json'),input=name+'/input.json',input_sha256=file_hash(path))
            atomic_json(root/'resolutions'/(old['key']+'.json'),value)
    W.publish_change(root,commit)

def seed_planes(image_manifest,image,weights_sha256,reuse_input,folder,runtime):
    """Reuse exact CHECK planes only if their paired logits can also be reused."""
    from .full_route_data import save_npz
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);v,a=I.read(reuse_input)
    require(v['project_id']==image_manifest['project_id'] and v['environment_kind']==image_manifest['environment_kind'] and v['provenance']['mode']==image_manifest['mode'] and v['scene_id']==image_manifest['scene_id'] and v['target']==image_manifest['target'] and v['provenance']['weights_sha256']==weights_sha256 and v['provenance']['inference_profile_sha256']==digest(PROFILE) and v['grid']['spacing_zyx_um']==image_manifest['grid']['spacing_zyx_um'],'XV_REUSE_CHANGED','XY reuse имеет другую модель/profile/grid.')
    from .xy_qc_diagnostics import source_folder,read_source
    if not source_folder(reuse_input).exists():return []
    read_source(reuse_input)
    if v['provenance']['model_runtime']!=dict(state='KNOWN',runtime=runtime):return []
    logits=np.load(source_folder(reuse_input)/'cellprob.npy',allow_pickle=False,mmap_mode='r')
    source_z=image_manifest['grid']['source_z'];binding=dict(weights=weights_sha256,source=image_manifest['scene_id'],source_z=source_z,target=v['target'],image_sha256=digest(dict(shape=list(image.shape),bytes_hash=hashlib.sha256(image.tobytes()).hexdigest())),profile_sha256=digest(PROFILE),runtime=runtime)
    pointer=folder/'binding.json'
    if pointer.exists():require(read_json(pointer)==binding,'XV_REUSE_CHANGED','Изменён context binding.')
    else:atomic_json(pointer,binding)
    reused=[]
    for old,z in enumerate(v['grid']['source_z']):
        if z not in source_z:continue
        i=source_z.index(z);require(np.array_equal(image[i],a['image'][old]),'XV_REUSE_W_CHANGED','Сохранённый XY был получен на другом W.')
        p=folder/(f'z{i:03d}.npz');meta=p.with_suffix('.json')
        if not meta.exists():
            arrays=dict(labels=a['labels'][old],cellprob=np.array(logits[old]))
            extra=dict(cellprob_threshold=PROFILE['inference']['cellprob_threshold'],cellprob_dtype='float32',cellprob_origin='CELLPOSE_FLOWS_2_RAW_LOGIT')
            save_npz(p,arrays);atomic_json(meta,dict(schema='compass.xy-plane-prediction/1',sha256=file_hash(p),binding_sha256=digest(binding),plane_index=i,source_z=z,target=v['target'],axes='YX',dtype='uint32',scientific_qualification=False,reused_from_input_sha256=file_hash(reuse_input),**extra))
        reused.append(z)
    return reused
