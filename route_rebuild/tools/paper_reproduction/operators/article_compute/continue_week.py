from study_inputs import study_value
import fcntl, time
from pathlib import Path
import numpy as np
from czi_route.core import TARGETS, atomic_json, file_hash
from czi_route.prepared import validate_binding
from czi_route.remote_contracts import digest, relative
from czi_route.training_plan import explicit_normalization
from czi_route.xy_protocol import ADAPTIVE
from czi_route import xy_volume_input as neutral, xy_volume_project as prediction
from start_week import INTAKE, need, read


def scene_inputs(run, context, record, scene_id, stage, profile_spacing):
    evidence=stage/'preparation-evidence'
    evidence.mkdir(parents=True,exist_ok=True)
    pointer=evidence/(scene_id+'.verified.json')
    with (evidence/(scene_id+'.lock')).open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if pointer.exists():
            saved=read(pointer)
            require_image_cache(run,record,scene_id,stage,profile_spacing,saved)
            return {(scene_id,t):stage/'W'/scene_id/t/'image.json' for t in TARGETS}
        result=_scene_inputs(run,context,record,scene_id,stage,profile_spacing)
        proof_table={}
        for (_,target),item in result.items():
            meta,_=prediction.read_image(item)
            proof_table[target]=dict(manifest_sha256=file_hash(item),file_sha256=meta['file_sha256'])
        manifest=evidence/(scene_id+'.json')
        compact=evidence/(scene_id+'.W-context.npz')
        atomic_json(pointer,dict(state='VERIFIED',project_id=run.pid,scene_id=scene_id,
                    input_window=record['window',scene_id]['source_z'],
                    preparation_sha256=file_hash(manifest),files=proof_table,
                    compact_w_sha256=file_hash(compact)))
        return result

def require_image_cache(run,record,scene_id,stage,spacing,proof):
    manifest=stage/'preparation-evidence'/(scene_id+'.json')
    info=read(manifest)
    scene=record['scene',scene_id]
    observed,core=validate_binding(info,scene,record_scene=scene_id,strict=True)
    expected_z=[v for v in observed if core[0]-2<=v<=core[-1]+2]
    need(proof['state']=='VERIFIED' and proof['project_id']==run.pid and proof['scene_id']==scene_id
         and proof['input_window']==core==record['window',scene_id]['source_z']
         and proof['preparation_sha256']==file_hash(manifest)
         and set(proof['files'])==set(TARGETS),'Changed P05 cache')
    compact=manifest.with_name(scene_id+'.W-context.npz')
    need(file_hash(compact)==proof['compact_w_sha256'],'Changed retained W context')
    for t,k in proof['files'].items():
        path=stage/'W'/scene_id/t/'image.json'
        meta,_=prediction.read_image(path)
        need(meta['project_id']==run.pid and meta['scene_id']==scene_id and meta['target']==t
             and meta['role']=='PROJECT' and meta['mode']==ADAPTIVE
             and meta['preparation_sha256']==digest(info) and meta['grid']['source_z']==expected_z
             and meta['grid']['spacing_zyx_um']==spacing and meta['file_sha256']==k['file_sha256']
             and file_hash(path)==k['manifest_sha256'],'Changed cached W for '+scene_id+'/'+t)

def _scene_inputs(run, context, record, scene_id, stage, profile_spacing):
    from czi_route.application_bundle import _prepare
    class Budget:
        def is_set(self):
            return time.time()+study_value('continue_week.l61c31')>=run.deadline
    scene=record['scene',scene_id]
    window=record['window',scene_id]
    need(window['source_z'] and len(window['source_z'])==study_value('continue_week.l64c57') and not window.get('stale'),'Unknown Z window '+scene_id)
    prepared=record.get(('prepared',scene_id))
    if prepared and not prepared.get('stale'):
        a=prepared['artifact']
        path=INTAKE/'payload'/relative(a['path'])
        need(file_hash(path)==a['sha256'],'Prepared W changed')
        info=prepared['manifest']
    else:
        path,info=_prepare(context,INTAKE/'payload',scene,window,stage/'p05'/scene_id,
                          Path(study_value('continue_week.l73c31')),512*1024**2,Budget(),None)
    observed,core=validate_binding(info,scene,record_scene=scene_id,strict=True)
    need(core==window['source_z'],'P05 produced a different Z window')
    z=[x for x in observed if core[0]-2<=x<=core[-1]+2]
    need(study_value('continue_week.l77c9')<=len(z)<=study_value('continue_week.l77c20'),'Invalid acquired context')
    spacing=[info['spacing_z_um'],*info['geometry']['target_spacing_yx_um']]
    need(spacing==profile_spacing,'Unexpected physical grid for the profile')
    grid=neutral.grid([len(z),512,512],z,spacing,[z.index(count) for count in core])
    result={}
    compact={}
    with np.load(path,allow_pickle=False) as arrays:
        for target in TARGETS:
            key='W_'+target
            W=np.asarray(arrays[key][[observed.index(p) for p in z]])
            compact[key]=W
            need(W.shape==(len(z),study_value('continue_week.l88c34'),study_value('continue_week.l88c38')) and W.dtype==np.float32 and np.isfinite(W).all(),'Invalid W512')
            lo,hi=np.percentile(W.astype(np.float64),[1,99.8],method='linear')
            need(hi>lo,'Unusable W normalization')
            image=explicit_normalization(W,float(lo),float(hi),clip=True)
            result[scene_id,target]=prediction.image_bundle(stage/'W'/scene_id/target,image,grid,
                                project=run.pid,scene=scene_id,target=target,role='PROJECT',
                                mode=ADAPTIVE,preparation_sha256=digest(info))
    evidence=stage/'preparation-evidence'
    from czi_route.full_route_data import save_npz
    compact_path=evidence/(scene_id+'.W-context.npz')
    if not compact_path.exists():
        save_npz(compact_path,dict(compact, source_z=np.asarray(z,np.int32)))
    with np.load(compact_path,allow_pickle=False) as check:
        need(set(check.files)==set(compact)|{'source_z'} and check['source_z'].tolist()==z
             and all(np.array_equal(check[k],v) for k,v in compact.items()),'Changed compact W context')
    atomic_json(evidence/(scene_id+'.json'),info)
    return result
