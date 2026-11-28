"""Validate TRAIN closure before any array is opened; shared P07 section cache."""
from pathlib import Path
from .core import TARGETS,file_hash,atomic_json
from .remote_contracts import read_json,require,digest
from .real_training_data import input_manifest,checked_file,snapshot_arrays
from .adaptive_protocol import protocol_identity

def train_closure(value):
    declared={}
    def visit(v):
        if isinstance(v,dict):
            if 'file' in v and 'sha256' in v:declared[v['file']]=v
            else:
                for x in v.values():visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
    visit(value['sources'])
    require(set(d['file'] for d in value['files'].values())==set(declared),'CHECK_TRAINING_FORBIDDEN','В TRAIN closure есть лишние файлы или отсутствуют объявленные TRAIN-входы.')
    for d in value['files'].values():require(d['sha256']==declared[d['file']]['sha256'],'REAL_TRAIN_INPUT_CHANGED','Различаются TRAIN descriptors.')
    return declared

def preflight(path,profile):
    path=Path(path).resolve();value=input_manifest(path,verify_files=False)
    from .server.application import validate_request
    from .orthogonal_fields import ADAPTIVE,DENSE
    require(profile.get('schema') in ('compass.adaptive-validation-profile/1','compass.adaptive-validation-profile/2') and profile.get('frozen_before_baseline') is True
            and profile.get('source_role') in ('TRAIN','CALIBRATION') and profile.get('CHECK_used') is False,
            'ADAPTIVE_PROFILE_NOT_FROZEN','Нужен отдельный frozen TRAIN-only профиль до исходной 3D-проверки.')
    require(('automation' in profile)==(profile['schema']=='compass.adaptive-validation-profile/2'),
            'AUTO_PROFILE_SCHEMA','Автоматические профили требуют формат /2. Ручной профиль /1 сохранён для прежних запусков.')
    require(set(profile.get('targets',{}))==set(TARGETS),'ADAPTIVE_PROFILE_TARGETS','Нужны профили всех трёх каналов.')
    partition=profile.get('group_partition',{})
    require(partition.get('kind')=='TWO_NONOVERLAPPING_TRAIN_ACQUISITIONS' and partition.get('authority')=='OWNER_DECLARED'
        and partition.get('groups')==[dict(scene_key=s['scene_key'],W_sha256=s['W']['sha256']) for s in value['sources']],
        'TRAIN_GROUP_GEOMETRY_UNESTABLISHED','Нужна закреплённая и связанная с W неперекрывающаяся группировка двух TRAIN.')
    declared=train_closure(value)
    if 'automation' in profile:
        from .adaptive_profiles import validate_automation
        validate_automation(profile,path,value)
    require(len({s['W']['sha256'] for s in value['sources']})==2,'ADAPTIVE_GROUP_OVERLAP','Дублирован полный TRAIN W; две копии не являются двумя группами.')
    for source in value['sources']:
        for target in TARGETS:
            task=source['targets'][target]['task'];z=task['source_Z'];spacing=task['spacing_zyx_um']
            require(len(z)==9 and z==list(range(z[0],z[0]+9)) and len(spacing)==3 and all(type(p) in (float,int) and p>0 for p in spacing),'ADAPTIVE_GRID','Нужны полный acquired-core и физическая ZYX-геометрия.')
            current=read_json(checked_file(path.parent,source['targets'][target]['current']))
            declaration=profile.get('complete_references',{}).get(task['id'])
            from .adaptive_profiles import reviewed,validation_profile
            require(reviewed(current) or declaration==dict(snapshot_sha256=source['targets'][target]['snapshot']['sha256'],complete_acquired_core=True,authority='OWNER_DECLARED'),
                    'INSUFFICIENT_INNER_VALIDATION_SUPPORT','Полнота 3D TRAIN reference не установлена; неизвестное не является фоном.')
            # Reuse the exact P09 profile validator with metadata only.
            grid=dict(axes='ZYX',context_source_z=list(range(max(0,z[0]-2),z[-1]+3)),core_source_z=z,master_source_z=list(range(max(0,z[0]-2),z[-1]+3)),
                spacing_zyx_um=spacing,shape_yx=[512,512],origin_xyz_um=[0.,0.,0.],coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')
            args=dict(scene_id=source['scene_key'],target=target,role=source['role'],blockers=[],W_file='W',W_sha256='0'*64,
                preparation_sha256='0'*64,grid=grid,checkpoint_file='base',checkpoint_sha256='0'*64,model_manifest_file='card',model_manifest_sha256='0'*64,
                profile=profile['targets'][target],profile_sha256=digest(profile['targets'][target]),preparation_manifest_file='prep')
            validate_request(args)
            if 'automation' in profile:
                p=validation_profile(profile,target,source['scene_key'])
                validate_request(dict(args,profile=p,profile_sha256=digest(p)))
    for descriptor in declared.values():checked_file(path.parent,descriptor)
    return value

def prepare_validation(path,directory,profile):
    import numpy as np,tifffile
    from .full_route_data import save_npz
    from .training_plan import explicit_normalization
    path=Path(path).resolve();directory=Path(directory);inputs=preflight(path,profile)
    from .server.qualification import code_identity
    result=dict(source_hash=code_identity(),schema='compass.adaptive-validation-data/1',input_manifest_sha256=file_hash(path),protocol_sha256=protocol_identity(),profile_sha256=digest(profile),
                sources=[s['scene_key'] for s in inputs['sources']],targets={t:{} for t in TARGETS},CHECK_arrays_read=0)
    for source in inputs['sources']:
        prep=read_json(checked_file(path.parent,source['preparation_manifest']));observed=prep['source_item']['observed_source_z_0based']
        context=tifffile.imread(checked_file(path.parent,source['context_W']))
        require(context.shape==(3,len(observed),512,512) and context.dtype==np.float32 and np.isfinite(context).all(),'ADAPTIVE_CONTEXT_GRID','Нужен конечный float32 CZYX observed-контекст на acquired сетке.')
        require(observed and observed==sorted(set(observed)) and all(type(z) is int for z in observed),'ADAPTIVE_CONTEXT_GRID','Нужны уникальные упорядоченные acquired source Z.')
        for ci,target in enumerate(TARGETS):
            task=source['targets'][target]['task'];z=task['source_Z'];nz=[v for v in observed if z[0]-2<=v<=z[-1]+2]
            require(nz and nz==list(range(nz[0],nz[-1]+1)) and z==[v for v in nz if v in z],'ADAPTIVE_GRID','Нет всех acquired-core плоскостей.')
            labels,support,_,_=snapshot_arrays(path.parent,source,target)
            require(bool(labels.any()),'INSUFFICIENT_INNER_VALIDATION_SUPPORT','В acquired core нет положительных TRAIN-объектов.')
            W=context[ci,[observed.index(v) for v in nz]];lo,hi=np.percentile(W.astype(np.float64),[1,99.8],method='linear')
            image=explicit_normalization(W,float(lo),float(hi),clip=True)
            volume=directory/'volumes'/(source['scene_key']+'-'+target+'.npz');save_npz(volume,dict(image=image,labels=labels,support=support))
            result['targets'][target][source['scene_key']]=dict(file=str(volume.relative_to(directory)),sha256=file_hash(volume),
                core_indices=[nz.index(v) for v in z],shape_zyx=list(image.shape),spacing_zyx_um=task['spacing_zyx_um'],core_source_z=z,context_source_z=nz,
                normalization=dict(P1=float(lo),P99_8=float(hi),incomplete_halo=len(nz)<13),snapshot_sha256=source['targets'][target]['snapshot']['sha256'])
    require(file_hash(path)==result['input_manifest_sha256'],'ADAPTIVE_DATA_CHANGED','Input manifest изменился при подготовке validation volumes.')
    preflight(path,profile)
    atomic_json(directory/'validation-data.json',result);return result
