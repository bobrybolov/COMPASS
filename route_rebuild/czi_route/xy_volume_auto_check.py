"""Post-freeze CHECK prediction, independent of existing XY CHECK completeness."""
from pathlib import Path
from .core import RouteError,atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,require,digest
from . import xy_volume_input as I,xy_volume_check as C,xy_volume_project as X,xy_volume_workflow as W

def prepare(run,destination,work,methods,profiles,targets,method_map,*,authority_bundle=None,provider=None,nn_provider=None,boundary=lambda:None,progress=lambda **kw:None,maximum_seconds=lambda:7200,raw_context=None,paired_runtime=None):
    from .xy_volume_route import prepare_check
    from .xy_models import validate_collection
    from .xy_data import validate,match_scope,scope_from_project
    run=Path(run);work=Path(work);p=read_json(run/'launch-plan.json');ip=run/'inputs/check/input.json'
    if not ip.is_file() and p.get('check_input'):ip=Path(p['check_input'])
    if raw_context:
        require(p['environment_kind']=='REAL' and ip.is_file(),'XY_ABC_SCOPE','Для RAW нужны четыре зарегистрированных реальных CHECK.')
    if p['environment_kind']!='REAL' or not ip.is_file():return prepare_check(run,destination,methods,profiles=profiles,targets=targets,authority_bundle=authority_bundle,maximum_seconds=max(10,maximum_seconds()),method_map=method_map)
    data=validate(ip,'CHECK',require_scope=True);require(data['project_id']==p['project_id'] and len(data['sources'])==4,'XV_CHECK_SCOPE','Нужны те же четыре frozen CHECK текущего проекта.')
    if raw_context:match_scope(data,scope_from_project(raw_context['snapshot'],data['targets'],'CHECK'))
    models=None if raw_context else validate_collection(run/'model-collection.json',project_id=p['project_id'],environment='REAL')
    work.mkdir(parents=True,exist_ok=True)
    binding=dict(XY=file_hash(run/'launch-plan.json'),models=file_hash(run/'model-collection.json') if models else None,
                 CHECK=file_hash(ip),targets=targets,methods=method_map)
    base=Path(raw_context.get('base_checkpoint',p['base_checkpoint']) if raw_context else p['base_checkpoint'])
    if raw_context:
        require(file_hash(base)==MODEL_SHA256,'XY_BASE','Выберите исходные CPSAM v2 weights.')
        binding['RAW_snapshot']=digest(raw_context['snapshot'])
    if paired_runtime:binding['paired_RAW_runtime']=paired_runtime
    if (work/'binding.json').exists():require(read_json(work/'binding.json')==binding,'XV_CHECK_CHANGED','Изменился исходный CHECK inference; прежние задания не повторяются.')
    else:atomic_json(work/'binding.json',binding)
    authorities=C.audit_authorities(ip,authority_bundle,allow_unreviewed=True) if authority_bundle else {};old={}
    if not raw_context and (run/'check-report.json').is_file():
        from .xy_check import read_report
        v=read_report(run/'check-report.json')
        for variant,rows in [('FT',v['rows']),('BASE',v.get('base_rows',[]))]:
            for r in rows:old[(variant,r['scene_id'],r['target'])]=r
    entries=[]
    for variant in (('BASE',) if raw_context else ('BASE','FT')):
        neutral={};pending=[];files={};expected={};blocked={}
        for source in sorted(data['sources'],key=lambda s:s['scene_key']):
            scene=source['scene_key'];native=None;native_error=None
            preparation_sha=source['preparation_manifest']['sha256']
            for target in targets:
                boundary();folder=work/variant/scene/target;mode='BASE' if variant=='BASE' else p['mode']
                image,_,g=I.image_only(ip,source,target)
                image_preparation=preparation_sha
                image_folder=folder/'W'
                if raw_context:
                    from .analysis_contracts import read,verify_sealed
                    from .real_training_data import checked_file
                    from .xy_check_abc import RAW,raw_image,raw_scene
                    image_folder=folder/'RAW'
                    recipe_path=folder/'raw-preparation.json'
                    if (image_folder/'image.json').is_file():
                        v,image=X.read_image(image_folder/'image.json')
                        recipe=verify_sealed(read(recipe_path),RAW)
                        require(recipe['W_preparation_sha256']==preparation_sha and recipe['grid']==g
                            and recipe['id']==v['preparation_sha256'],'XY_ABC_CHANGED','Изменился сохранённый RAW CHECK.')
                    else:
                        try:
                            if native_error:raise native_error
                            if native is None:
                                prep=read(checked_file(ip.parent,source['preparation_manifest']))
                                native=raw_scene(raw_context,source,prep,boundary=boundary)
                            image,recipe=raw_image(*native,g,target=target,project_id=p['project_id'],W_sha256=preparation_sha)
                        except (OSError,RouteError) as error:
                            if native is None:native_error=error
                            blocked[scene,target]=getattr(error,'code','XY_ABC_RAW_UNAVAILABLE')
                            continue
                        if recipe_path.is_file():
                            require(read(recipe_path)==recipe,'XY_ABC_CHANGED','Изменился сохранённый RAW CHECK.')
                        else:atomic_json(recipe_path,recipe)
                    image_preparation=recipe['id']
                ib=X.image_bundle(image_folder,image,g,project=p['project_id'],scene=scene,target=target,
                    role='CHECK',mode=mode,preparation_sha256=image_preparation,raw_check=bool(raw_context))
                model=models['models'][target] if variant=='FT' else None
                weights=base if variant=='BASE' else run/model['checkpoint_file']
                expected[(scene,target)]=(read_json(ib),MODEL_SHA256 if variant=='BASE' else model['checkpoint_sha256'])
                reused=folder/'reused/input.json';row=old.get((variant,scene,target))
                if row and not reused.exists():
                    reused=I.export_check(run,row,reused.parent)
                if reused.exists():
                    cached=I.read(reused,False);runtime=(paired_runtime or {}).get(scene+':'+target)
                    if runtime is None or cached['provenance']['model_runtime']==runtime:
                        X.prediction_binding(expected[(scene,target)][0],cached,expected[(scene,target)][1])
                        neutral[(scene,target)]=reused
                        continue
                if not provider:
                    neutral[(scene,target)]=X.predict(ib,weights,folder/'prediction',python=p.get('python') or str(Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'),model_folder=(run/model['manifest_file']).parent if variant=='FT' else None,boundary=boundary,progress=progress,maximum_seconds=max(1,maximum_seconds()));continue
                prefix='images/'+digest(dict(scene=scene,target=target));mp='models/'+target
                for n in ('image.json','image.ome.tif'):files[prefix+'/'+n]=ib.parent/n
                task=dict(image=prefix+'/image.json',weights=mp+'/last_model.pt');files[mp+'/last_model.pt']=weights
                if variant=='FT':
                    for n in ('model_manifest.json','plan.json','training-report.json','selection.json'):files[mp+'/'+n]=(run/model['manifest_file']).parent/n
                    task['model_folder']=mp+'/model_manifest.json'
                pending.append(dict(project_id=p['project_id'],scene_id=scene,target=target,task=task))
        if pending:
            from .xy_volume_calibration_remote import submit,wait
            require(nn_provider,'XV_REMOTE_BINDING','Для недостающих CHECK XY нужен neural профиль того же сервера.')
            request=dict(project_id=p['project_id'],units=pending);reply=submit(nn_provider,work,variant,'PREDICT_XY_FOR_ASSEMBLY',files,request,dict(environment_kind='REAL',maximum_seconds=maximum_seconds,boundary=boundary));dest=work/(variant+'-returns');rx=work.parent/'receive-control.json';receipt=wait(nn_provider,work,reply['id'],dest,boundary,progress,maximum_seconds=maximum_seconds,resume_once=True,receive_control=rx if rx.is_file() else None)
            from .remote_receive import safe_path
            for row in receipt['units']:
                item=next(a for a in row['requested'] if a['export_path'].endswith('/neutral/input.json'));path=safe_path(dest,item['export_path']);key=(row['scene_id'],row['target']);X.prediction_binding(expected[key][0],I.read(path,False),expected[key][1]);neutral[key]=path
        for source in sorted(data['sources'],key=lambda s:s['scene_key']):
            for target in targets:
                scene=source['scene_key'];path=neutral.get((scene,target));gt=work/'GT'/scene/target/'reference.json'
                if not gt.exists():
                    try:gt=C.from_frozen(ip,scene,target,gt.parent,p['project_id'],declaration=authorities.get(source['targets'][target]['task']['id']))
                    except Exception as e:
                        if getattr(e,'code',None) not in ('GT_3D_ID_SCOPE_UNCONFIRMED','XV_GT_REVIEW'):raise
                        gt=None
                if gt and path:C.reference(gt,I.read(path,False))
                reason=blocked.get((scene,target))
                entries.append(dict(scene_id=scene,target=target,mode='BASE' if variant=='BASE' else p['mode'],
                    method=method_map[target],input=str(path) if path else None,GT=str(gt) if gt else None,
                    profile=profiles[(target,method_map[target])],blockers=[reason] if reason else []))
    return W.create(destination,entries,project_id=p['project_id'],environment='REAL',maximum_seconds=max(10,maximum_seconds()))
