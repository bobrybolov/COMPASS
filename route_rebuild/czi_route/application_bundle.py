"""Prepare all project scenes before GPU rental; no project DB or GT writes.

Missing P05 may run in an isolated scratch directory with the existing recipe.
Missing/stale frozen Z windows stay blocked. There is no prediction feedback.
"""
from __future__ import annotations
import argparse,copy,json,os,shutil,time
from pathlib import Path
import numpy as np
from .core import TARGETS,atomic_json,file_hash,check_cancel
from .remote_contracts import digest,read_json,require,relative
from .datasets import inside

class Budget:
    def __init__(self,seconds,cancel=None):self.end=time.monotonic()+seconds;self.cancel=cancel
    def is_set(self):return time.monotonic()>self.end or self.cancel is not None and self.cancel.is_set()

def model_set(path,project_id):
    path=Path(path).resolve();value=read_json(path)
    require(value.get('schema')=='compass.final-model-set/1' and value.get('project_id')==project_id and set(value.get('models',{}))==set(TARGETS),'MODEL_SET_INCOMPLETE','Нужны три явно выбранные финальные модели этого проекта.')
    result={};provenance=value.get('provenance')
    if provenance is not None:
        from .model_return import PROVENANCE,validate_real_card,validate_generation
        require(provenance.get('schema')==PROVENANCE and provenance.get('environment_kind')=='REAL'
                and provenance.get('binding',{}).get('project_id')==project_id,'MODEL_PROJECT_MISMATCH','Автоматически принятый набор относится к другому проекту.')
    for target,entry in value['models'].items():
        from .remote_receive import safe_path
        manifest=safe_path(path.parent,relative(entry['manifest_file'])).resolve();checkpoint=safe_path(path.parent,relative(entry['checkpoint_file'])).resolve()
        require(manifest.is_relative_to(path.parent) and checkpoint.is_relative_to(path.parent) and checkpoint.suffix=='.pt'
                and not (path.parent/entry['manifest_file']).is_symlink() and not (path.parent/entry['checkpoint_file']).is_symlink(),
                'MODEL_PATH','Пути моделей должны принадлежать выбранному пакету.')
        card=read_json(manifest)
        from .adaptive_model import consumable
        fixed=(card.get('schema')=='compass.remote-fixed-model/1' and card.get('model_kind')=='FULL_CPSAM_V2_REAL_FIXED_DOSE' and card.get('target')==target and card.get('updates')==2500 and card.get('epochs')==50 and card.get('selection')=='LAST_AFTER_EPOCH_50')
        require((fixed or provenance is not None and consumable(card,target,card.get('sha256'))) and file_hash(checkpoint)==card['sha256'],'MODEL_LOAD_MISMATCH','Не совпали принятый target checkpoint и manifest.')
        if provenance is not None:
            require(file_hash(manifest)==entry.get('manifest_sha256') and card['sha256']==entry.get('checkpoint_sha256'),'MODEL_LOAD_MISMATCH','Изменился manifest автоматически принятого канала.')
            validate_real_card(card,target,provenance)
        result[target]=dict(card=card,manifest=manifest,checkpoint=checkpoint)
        if card.get('schema')=='compass.adaptive-model/1':
            from .adaptive_model import validate_evidence
            plan_file=manifest.parent/'plan.json';report_file=manifest.parent/'adaptive-report.json'
            require(not plan_file.is_symlink() and not report_file.is_symlink(),'MODEL_PATH','Evidence не должен быть symlink.')
            plan,report=read_json(plan_file),read_json(report_file);validate_evidence(card,plan,report)
            result[target]['evidence']=dict(schema='compass.adaptive-model-evidence/1',plan=plan,report=report,provenance=provenance)
    if provenance is not None:validate_generation({t:m['card'] for t,m in result.items()})
    return result

def _prepare(snapshot,project_directory,scene,window,scratch,author_backends,native_budget,budget,progress):
    from .czi import read_scene,assert_source
    from .full_route_data import save_npz
    from .preparation_run import create_run,execute_run,control_run
    records={(r['kind'],r['id']):r['value'] for r in snapshot['records']}
    file=records[('file',scene['file_id'])];assert_source(file)
    scratch.mkdir(parents=True,exist_ok=True);raw=scratch/'native-images.npz'
    if not raw.exists():
        cache=window.get('native_cache')
        if cache:
            source=inside(project_directory,cache['path']);require(file_hash(source)==cache['sha256'],'NATIVE_CACHE_CHANGED','Изменился frozen native cache.')
            shutil.copy2(source,raw)
        else:
            stacks=read_scene(file,scene,maximum_bytes=native_budget,progress=progress)
            save_npz(raw,{target:stacks[target] for target in TARGETS})
    inputs=dict(native_arrays_path=str(raw.resolve()),native_arrays_sha256=file_hash(raw),scene=scene,window=window,file=file,author_backends=str(Path(author_backends).resolve()))
    pointer=scratch/'preparation-record.json'
    if pointer.exists():record=read_json(pointer)
    else:record=create_run(scratch,inputs);atomic_json(pointer,record)
    directory=scratch/record['path']
    state=read_json(directory/'status.json')['state']
    if state in ('PAUSED','FAILED'):control_run(directory,record['plan_sha256'],'RUN')
    def update(done,total,message):
        if budget.is_set():control_run(directory,record['plan_sha256'],'PAUSE')
        if progress and not budget.is_set():progress(done,total,message)
    result=execute_run(dict(run_directory=str(directory),plan_sha256=record['plan_sha256']),update)
    require(result['state']=='COMPLETE','WAITING_UPSTREAM_P05_PREPARATION','P05 ещё не завершён.',state=result['state'])
    return Path(result['arrays_path']),result['manifest']

def build(snapshot,project_directory,models_path,profiles_path,destination,*,prepare_missing=False,author_backends=None,
          native_budget_bytes=512*1024**2,wall_seconds=7200,cancel=None,progress=None):
    from .prepared import validate_binding
    from .server.qualification import code_identity
    from .server.application import validate_request
    require(type(wall_seconds) is int and 60<=wall_seconds<=604800)
    budget=Budget(wall_seconds,cancel);project_directory=Path(project_directory).resolve();destination=Path(destination).resolve()
    require(not destination.is_relative_to(project_directory) and not project_directory.is_relative_to(destination),'APPLICATION_BUNDLE_SCOPE','Пакет должен находиться в отдельной папке вне исходного проекта.')
    models=model_set(models_path,snapshot['project_id']);profiles=read_json(profiles_path)
    require(profiles.get('schema')=='compass.project-route-profiles/1' and profiles.get('project_id')==snapshot['project_id'] and set(profiles.get('targets',{}))==set(TARGETS)
            and profiles.get('frozen_before_CHECK') is True,'BLOCKED_ROUTE_PROFILE','Нужны три frozen TRAIN/calibration route profiles.')
    binding=dict(project_id=snapshot['project_id'],source_snapshot_sha256=__import__('czi_route.remote_inputs',fromlist=['input_snapshot_hash']).input_snapshot_hash(snapshot),
                 model_hashes={t:m['card']['sha256'] for t,m in models.items()},profiles_sha256=file_hash(profiles_path),source_hash=code_identity(),prepare_missing=prepare_missing,
                 author_backends=str(author_backends) if author_backends else None)
    destination.mkdir(parents=True,exist_ok=True);marker=destination/'binding.json'
    if marker.exists():require(read_json(marker)==binding,'APPLICATION_BUNDLE_CHANGED','Для другого source/model/profile нужна новая папка пакета.')
    else:atomic_json(marker,binding)
    files={}
    def add(source,name):
        check_cancel(budget);source=Path(source);h=file_hash(source,budget);target=destination/'objects'/h;target.parent.mkdir(exist_ok=True)
        if not target.exists():
            temp=target.with_name('.'+h+'.copy');shutil.copy2(source,temp);require(file_hash(temp,budget)==h,'APPLICATION_INPUT_CHANGED','Вход изменился при копировании.');temp.replace(target);os.chmod(target,0o444)
        require(file_hash(target,budget)==h,'APPLICATION_INPUT_CHANGED','Повреждён объект пакета.')
        files[name]=dict(file=str(target.relative_to(destination)),sha256=h,size_bytes=target.stat().st_size);return h
    base={}
    for target,m in models.items():
        weight='models/'+target+'/last_model.pt';manifest='models/'+target+'/model_manifest.json'
        add(m['checkpoint'],weight);mh=add(m['manifest'],manifest)
        base[target]=dict(checkpoint_file=weight,checkpoint_sha256=m['card']['sha256'],model_manifest_file=manifest,model_manifest_sha256=mh,
                          profile=profiles['targets'][target],profile_sha256=digest(profiles['targets'][target]))
        if m.get('evidence'):
            evidence=destination/'staging'/(target+'-adaptive-evidence.json');atomic_json(evidence,m['evidence']);logical='models/'+target+'/adaptive-evidence.json';h=add(evidence,logical)
            base[target].update(model_evidence_file=logical,model_evidence_sha256=h)
    records={(r['kind'],r['id']):r['value'] for r in snapshot['records']};scenes=sorted([r['value'] for r in snapshot['records'] if r['kind']=='scene'],key=lambda s:s['id'])
    require(scenes,'APPLICATION_ROSTER_EMPTY','В проекте нет зарегистрированных сцен.')
    sample=records.get(('sample','current'),{});roles={s['scene_key']:s['role'] for s in sample.get('selected',[])};units=[]
    for index,scene in enumerate(scenes):
        check_cancel(budget);window=records.get(('window',scene['id']));prepared=records.get(('prepared',scene['id']));reasons=[];array_path=manifest=None
        if not window or window.get('stale'):reasons.append('MISSING_OR_STALE_COMMON_WINDOW')
        else:
            try:
                if prepared and not prepared.get('stale'):
                    array_path=inside(project_directory,prepared['artifact']['path']);require(file_hash(array_path,budget)==prepared['artifact']['sha256'],'PREPARED_INPUT_CHANGED','Изменились W arrays.')
                    manifest=prepared['manifest']
                elif prepare_missing and author_backends:
                    array_path,manifest=_prepare(snapshot,project_directory,scene,window,destination/'upstream'/digest(scene['id']),author_backends,native_budget_bytes,budget,progress)
                else:reasons.append('WAITING_UPSTREAM_P05_PREPARATION')
                if manifest:
                    observed,core=validate_binding(manifest,scene,record_scene=scene['id'],strict=True)
                    require(manifest['method']=='P05/3.0' and manifest['state'] in ('READY_TECHNICAL','READY_WITH_IDENTITY_STAGES') and core==window['source_z'],'PREPARATION_BINDING_MISMATCH','Нужны frozen P05 и то же общее Z-окно.')
            except Exception as error:
                check_cancel(budget);reasons.append(getattr(error,'code',type(error).__name__));manifest=None
        for target in TARGETS:
            why=list(reasons)
            if target not in scene.get('channel_map',{}):why.append('MISSING_SOURCE_CHANNEL')
            unit=dict(scene_id=scene['id'],target=target,role=roles.get(scene['id'],'OTHER_PROJECT_SCENE'),blockers=sorted(set(why)),**base[target])
            if manifest and not why:
                try:
                    z,core=validate_binding(manifest,scene,strict=True);context=[p for p in z if core[0]-2<=p<=core[-1]+2]
                    with np.load(array_path,allow_pickle=False) as arrays:W=np.asarray(arrays['W_'+target][[z.index(p) for p in context]])
                    require(W.dtype==np.float32 and W.shape==(len(context),512,512) and np.isfinite(W).all(),'APPLICATION_INPUT_LAYOUT','Нужен конечный W512 ZYX.')
                    image=destination/'staging'/(digest(dict(scene=scene['id'],target=target))+'.npz');image.parent.mkdir(exist_ok=True)
                    from .full_route_data import save_npz
                    if not image.exists():save_npz(image,dict(W=W,support=np.ones(W.shape,np.uint8)))
                    else:
                        with np.load(image,allow_pickle=False) as old:require(set(old.files)=={'W','support'} and np.array_equal(old['W'],W) and np.all(old['support']==1),'APPLICATION_INPUT_CHANGED','Изменился ранее подготовленный W/support.')
                    logical='W/'+digest(dict(scene=scene['id'],target=target))+'.npz';wh=add(image,logical)
                    prep=destination/'staging'/(digest(manifest)+'.json');atomic_json(prep,manifest);prep_name='preparation/'+digest(manifest)+'.json';ph=add(prep,prep_name)
                    sy,sx=manifest['geometry']['target_spacing_yx_um'];dz=manifest['spacing_z_um']
                    grid=dict(axes='ZYX',context_source_z=context,core_source_z=core,master_source_z=scene['source_z'],spacing_zyx_um=[dz,sy,sx],shape_yx=[512,512],
                              origin_xyz_um=scene.get('origin_xyz_um',[0.,0.,0.]),coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',coordinate_frame='SCENE_LOCAL')
                    unit.update(W_file=logical,W_sha256=wh,preparation_sha256=ph,preparation_manifest_file=prep_name,grid=grid)
                    validate_request(unit)
                except Exception as error:
                    check_cancel(budget);unit['blockers']=[getattr(error,'code',type(error).__name__)]
            units.append(unit)
        if progress:progress(index+1,len(scenes),'Подготовка 3D-пакета: '+scene['id'])
    result=dict(schema='compass.application-inputs/1',project_id=snapshot['project_id'],files=files,units=units,
                roster_sha256=digest([dict(scene=u['scene_id'],target=u['target']) for u in units]))
    atomic_json(destination/'application-inputs.json',result)
    atomic_json(destination/'preparation-summary.json',dict(expected_units=len(units),ready_units=sum(not u['blockers'] for u in units),blocked_units=sum(bool(u['blockers']) for u in units),mask_arrays_read=False,source_project_modified=False,CHECK_used_for_tuning=False,scientific_qualification=False))
    return dict(manifest=str(destination/'application-inputs.json'),expected_units=len(units),ready_units=sum(not u['blockers'] for u in units))

def main():
    p=argparse.ArgumentParser(description='Prepare the complete P09 input closure before renting GPUs')
    for name in ('snapshot','project-directory','models','profiles','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--prepare-missing',action='store_true');p.add_argument('--author-backends',type=Path);p.add_argument('--seconds',type=int,default=7200)
    a=p.parse_args();result=build(read_json(a.snapshot),a.project_directory,a.models,a.profiles,a.output,prepare_missing=a.prepare_missing,author_backends=a.author_backends,wall_seconds=a.seconds)
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0

if __name__=='__main__':raise SystemExit(main())
