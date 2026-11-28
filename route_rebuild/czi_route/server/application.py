"""P09 exact target weights, acquired geometry, durable fields and global dynamics."""
from pathlib import Path
import math,time
import numpy as np
from ..core import TARGETS,atomic_json,file_hash
from ..remote_contracts import digest,fields,read_json,require
from ..application_outputs import validate_grid
from ..orthogonal_fields import ADAPTIVE,DENSE,Fields,make_plan,calculate_fields
from .. import remote_prediction

def validate_request(args):
    fields(args,('scene_id','target','role','blockers','W_file','W_sha256','preparation_sha256','grid',
                 'checkpoint_file','checkpoint_sha256','model_manifest_file','model_manifest_sha256','profile','profile_sha256','preparation_manifest_file'),('model_evidence_file','model_evidence_sha256'))
    require(args['target'] in TARGETS and args['profile_sha256']==digest(args['profile']),'APPLICATION_PROFILE_CHANGED','Изменён target/profile.')
    require(not args['blockers'],'APPLICATION_UNIT_BLOCKED','Вход не готов.',blockers=args['blockers'])
    validate_grid(args['grid'])
    profile=args['profile'];fields(profile,('route_id','revision','normalization','network','dynamics','D_reference','size_policy'))
    require(profile['route_id'] in (ADAPTIVE,DENSE) and profile['revision']=='0.3','UNSUPPORTED_ROUTE','Не поддерживается declared route.')
    network=profile['network'];fields(network,('bsize','tile_overlap','augment','rescale','diameter'))
    require(network['bsize']==256 and network['augment'] is False and network['rescale']==1.0 and network['diameter'] is None,'BLOCKED_ROUTE_PROFILE','Нужен frozen CPSAM geometry profile без implicit resizing/augmentation.')
    require(type(network['tile_overlap']) in (int,float) and math.isfinite(network['tile_overlap']) and 0<=network['tile_overlap']<1)
    dynamics=profile['dynamics'];fields(dynamics,('flow_threshold','cellprob_threshold','min_size','max_size_fraction','niter','flow3D_smooth','flow3D_smooth_units'))
    require(type(dynamics['niter']) is int and dynamics['niter']>0,'BLOCKED_ROUTE_PROFILE','Нужны явные dynamics параметры.')
    size=profile['size_policy'];fields(size,('kind','Vmin_um3','after_core_crop'))
    require(size['after_core_crop'] is False,'BLOCKED_ROUTE_PROFILE','Повторный фильтр core запрещён.')
    if size['kind']=='NO_HARD_FILTER':require(size['Vmin_um3'] is None and type(dynamics['min_size']) is int and dynamics['min_size']<=0,'BLOCKED_ROUTE_PROFILE','Нужен явный профиль без size-фильтра.')
    else:require(size['kind']=='PHYSICAL_VOLUME' and type(size['Vmin_um3']) in (int,float) and math.isfinite(size['Vmin_um3']) and size['Vmin_um3']>0 and dynamics['min_size'] is None,'BLOCKED_ROUTE_PROFILE','Нужна физическая Vmin, не 2D area/default.')
    for k in ('flow_threshold','cellprob_threshold','max_size_fraction'):require(type(dynamics[k]) in (int,float) and math.isfinite(dynamics[k]))
    require(0<dynamics['max_size_fraction']<=1)
    smooth=dynamics['flow3D_smooth'];require(isinstance(smooth,list) and len(smooth)==3 and all(type(x) in (int,float) and math.isfinite(x) and x>=0 for x in smooth),'BLOCKED_ROUTE_PROFILE','Нужна явная ZYX smoothing sigma.')
    require(dynamics['flow3D_smooth_units'] in ('VOXEL_ZYX','UM_ZYX'),'BLOCKED_ROUTE_PROFILE','Не заданы единицы smoothing sigma.')
    norm=profile['normalization']
    require(norm==dict(domain='CORE_PLUS_OBSERVED_HALO_2',halo_planes=2,quantiles=[1.,99.8],method='linear_float64',clip=True,model_normalize=False),'BLOCKED_NORMALIZATION_PROFILE','Нормализация должна совпадать с fixed50 TRAIN.')
    return make_plan([len(args['grid']['context_source_z']),*args['grid']['shape_yx']],args['grid']['spacing_zyx_um'],profile['route_id'],profile['D_reference'])

def route_qualification_key(args,comparison=None):
    v=dict(profile=args['profile_sha256'],model=args['checkpoint_sha256'],target=args['target'])
    if comparison is not None:v['arm_id']=comparison['arm_id']
    return digest(v)

def require_route_qualification(ctx,args,comparison=None):
    root=Path(ctx.request['workspace_root']);profile=ctx.request['profile']
    path=root/'route-qualifications'/digest(profile)/(route_qualification_key(args,comparison)+'.json')
    require(path.is_file(),'O15_ROUTE_NOT_QUALIFIED','Нет проверенного route/profile на назначенной GPU.')
    value=read_json(path)
    if comparison is not None:require(value.get('arm_id')==comparison['arm_id'],'O15_ROUTE_NOT_QUALIFIED','Не проверен нужный вариант A/B/C.')
    require(value.get('state')=='QUALIFIED_FOR_DECLARED_SCOPE' and value.get('source_hash')==ctx.request['source_hash']
            and value.get('execution_profile_sha256')==digest(profile) and value.get('route_profile_sha256')==args['profile_sha256']
            and value.get('route_id')==args['profile']['route_id'] and value.get('model_sha256')==args['checkpoint_sha256'] and value.get('target')==args['target'],
            'O15_ROUTE_NOT_QUALIFIED','Qualification относится к другой версии/профилю/модели.')
    evidence=(root/value['evidence_file']).resolve()
    require(evidence.is_relative_to(root.resolve()) and evidence.is_file() and file_hash(evidence)==value['evidence_sha256'],'O15_ROUTE_NOT_QUALIFIED','Нет целого qualification evidence.')
    return value

def load_input(ctx,args,*,comparison=None):
    path=ctx.file(args['W_file']);require(file_hash(path)==args['W_sha256'],'APPLICATION_INPUT_CHANGED','Изменился W/support.')
    grid=args['grid'];shape=(len(grid['context_source_z']),*grid['shape_yx'])
    preparation=ctx.file(args['preparation_manifest_file']);require(file_hash(preparation)==args['preparation_sha256'],'APPLICATION_INPUT_CHANGED','Изменился P05 manifest.')
    prepared=read_json(preparation)
    if comparison is not None:
        require((ctx.request['operation']=='COMPARE_ABC' or ctx.request['operation']=='QUALIFY_ROUTE' and args['role'] in ('TRAIN','TRAIN_DEVELOPMENT','CALIBRATION')) and prepared.get('schema')=='compass.comparison-preparation/1' and prepared.get('source_sha256')==comparison['source_sha256'] and prepared.get('arm_id')==comparison['arm_id'] and prepared.get('grid')==grid,'PREPARATION_BINDING_MISMATCH','Не совпала исходная подготовка A/B/C.')
        require(bool(prepared.get('working_lineage',{}).get('kind')),'PREPARATION_BINDING_MISMATCH','Отсутствует история обработки.')
        require(prepared.get('scene_id')==args['scene_id'] and prepared.get('target')==args['target'] and prepared.get('image_sha256')==args['W_sha256'],'PREPARATION_BINDING_MISMATCH','Переставлены сцена, канал или изображение варианта.')
    else:require(prepared.get('method')=='P05/3.0' and prepared.get('scene_key')==args['scene_id'] and prepared.get('core_source_z')==grid['core_source_z']
            and set(grid['context_source_z'])<=set(prepared.get('source_z',[])) and prepared.get('geometry',{}).get('target_spacing_yx_um')==grid['spacing_zyx_um'][1:]
            and prepared.get('spacing_z_um')==grid['spacing_zyx_um'][0],'PREPARATION_BINDING_MISMATCH','Не совпал P05/grid/common window.')
    require(np.prod(shape,dtype=np.int64)*5<=ctx.request['profile']['native_stack_budget_bytes'],'NATIVE_STACK_BUDGET','W/support превышает declared budget.')
    with np.load(path,allow_pickle=False) as arrays:
        require(set(arrays.files)=={'W','support'},'APPLICATION_INPUT_REPRESENTATION','Нужны только W/support, без display или GT.')
        W,support=arrays['W'],arrays['support']
    require(W.shape==shape and W.dtype==np.float32 and np.isfinite(W).all(),'APPLICATION_INPUT_LAYOUT','Нужен конечный float32 W ZYX.')
    require(support.shape==shape and support.dtype==np.uint8 and np.all(support==1),'BLOCKED_UNKNOWN_SUPPORT','Unknown support не превращается в фон.')
    core=grid['core_source_z'];master=grid['master_source_z'];expected=list(range(max(master[0],core[0]-2),min(master[-1],core[-1]+2)+1))
    require(grid['context_source_z']==expected,'BLOCKED_NORMALIZATION_PROFILE','Контекст должен совпадать с observed halo2.')
    lo,hi=np.percentile(W.astype(np.float64),[1,99.8],method='linear')
    require(math.isfinite(lo) and math.isfinite(hi) and hi>lo,'BLOCKED_NORMALIZATION_DEGENERATE','Нулевой диапазон не является EMPTY prediction.')
    from ..training_plan import explicit_normalization
    image=explicit_normalization(W,float(lo),float(hi),clip=True)
    return image,dict(args['profile']['normalization'],actual_P1=float(lo),actual_P99_8=float(hi),support_source_z=expected,support_pixels=int(W.size),TRAIN_numeric_bounds_reused=False)

def execute(ctx,*,_qualification_probe=None,_comparison=None):
    args=ctx.request['request'];plan=validate_request(args)
    if _qualification_probe is not None:
        require(ctx.request['operation']=='QUALIFY_ROUTE' and args['role'] in ('TRAIN','TRAIN_DEVELOPMENT','CALIBRATION'),'QUALIFICATION_SCOPE','Probe не является production operation.')
        qualification=_qualification_probe
    else:qualification=require_route_qualification(ctx,args,_comparison)
    from .qualification import load_model,runtime_inventory
    runtime=runtime_inventory(ctx.request['profile']);require(runtime==ctx.request['qualified_runtime'],'GPU_RUNTIME_CHANGED','Изменился runtime.')
    checkpoint=ctx.file(args['checkpoint_file']);manifest_file=ctx.file(args['model_manifest_file'])
    require(file_hash(checkpoint)==args['checkpoint_sha256'] and file_hash(manifest_file)==args['model_manifest_sha256'],'APPLICATION_MODEL_CHANGED','Изменились target weights/manifest.')
    model_card=read_json(manifest_file)
    fixed_valid=(model_card.get('target')==args['target'] and model_card.get('sha256')==args['checkpoint_sha256']
            and model_card.get('model_kind')=='FULL_CPSAM_V2_REAL_FIXED_DOSE' and model_card.get('epochs')==50
            and model_card.get('updates')==2500 and model_card.get('selection')=='LAST_AFTER_EPOCH_50')
    from ..adaptive_model import consumable
    base=False
    if _comparison is not None:
        from ..core import MODEL_SHA256
        require(ctx.request['operation']=='COMPARE_ABC' or _qualification_probe is not None,'ABC_MODEL_ROLE','Base role только в отдельном контуре сравнения.')
        base=_comparison['model_role']=='BASE_PRETRAINED'
        if base:require(model_card==dict(schema='compass.base-model/1',model_kind='BASE_PRETRAINED',target=args['target'],sha256=MODEL_SHA256) and args['checkpoint_sha256']==MODEL_SHA256,'ABC_BASE_MODEL','Нужны точные исходные веса.')
    require(base or fixed_valid or consumable(model_card,args['target'],args['checkpoint_sha256']),'MODEL_LOAD_MISMATCH','Нужна финальная модель этого канала с принятым протоколом.')
    if model_card.get('schema')=='compass.adaptive-model/1':
        from ..adaptive_model import validate_card,validate_evidence
        require('model_evidence_file' in args and 'model_evidence_sha256' in args,'MODEL_SELECTION_REPORT','Для адаптивной модели нужен полный журнал выбранной политики.')
        evidence_file=ctx.file(args['model_evidence_file']);require(file_hash(evidence_file)==args['model_evidence_sha256'],'MODEL_SELECTION_REPORT','Изменился журнал модели.')
        evidence=read_json(evidence_file);require(evidence.get('schema')=='compass.adaptive-model-evidence/1','MODEL_SELECTION_REPORT','Неверный формат журнала модели.')
        validate_card(model_card,args['target'],evidence['provenance']);validate_evidence(model_card,evidence['plan'],evidence['report'])
    image,normalization=load_input(ctx,args,comparison=_comparison)
    binding=dict(scene_id=args['scene_id'],target=args['target'],working_sha256=args['W_sha256'],preparation_sha256=args['preparation_sha256'],
                 model_sha256=args['checkpoint_sha256'],model_manifest_sha256=args['model_manifest_sha256'],profile_sha256=args['profile_sha256'],
                 grid_sha256=digest(args['grid']),normalization_sha256=digest(normalization),route_plan_sha256=digest(plan),runtime_sha256=digest(runtime),source_hash=ctx.request['source_hash'])
    if _comparison is not None:binding['comparison']=_comparison
    unit=dict(key=digest(binding),binding=binding,grid=args['grid'],route_plan=plan,role=args['role'],data_kind='REAL_CZI',
              incomplete_halo=len(args['grid']['context_source_z'])<len(args['grid']['core_source_z'])+4)
    destination=ctx.folder/'prediction'
    if destination.exists():
        result=remote_prediction.verify(destination,unit)
        return dict(prediction=result,reused_prediction=True,models=[],output_files=[ctx.output(p) for p in sorted(destination.iterdir()) if p.is_file()])
    cache=getattr(ctx,'model_cache',{})
    def model_loader():
        key=('FINAL',args['checkpoint_sha256'],digest(ctx.request['profile']))
        if key not in cache:
            cache.clear()
            import gc,torch
            gc.collect();torch.cuda.empty_cache()
            cache[key]=load_model(checkpoint,ctx.request['profile'],expected_sha256=args['checkpoint_sha256'])
        model,actual=cache[key];require(actual==runtime,'GPU_RUNTIME_CHANGED','Изменился runtime модели.');return model
    from ..frozen_inference import predict_volume
    labels,vectors,logits,telemetry,dynamics=predict_volume(model_loader,image,args['grid'],args['profile'],ctx.folder/'fields',binding,
        inference_tile_batch=ctx.request['profile']['inference_tile_batch'],device='cuda:0',boundary=ctx.boundary,progress=ctx.progress)
    ctx.boundary();result=remote_prediction.publish(destination,unit,image,labels.astype(np.uint32),vectors.astype(np.float32),logits,normalization,
        dict(runtime=runtime,route_qualification_id=qualification.get('id'),network=telemetry,dynamics=dynamics,scientific_qualification=False))
    ctx.checkpoint(dict(stage='MASKS_COMMITTED',completed=1,total=1,unit_key=unit['key']))
    return dict(prediction=result,models=[],network=telemetry,output_files=[ctx.output(p) for p in sorted(destination.iterdir()) if p.is_file()])

def synthetic_application(ctx,base_result):
    """Exercise the same field ledger and OME contracts on an analytic phantom."""
    z,y,x=np.mgrid[:5,:16,:16];image=np.asarray((z+y+x)/34,np.float32)
    grid=dict(axes='ZYX',context_source_z=list(range(5)),core_source_z=[2],master_source_z=list(range(5)),spacing_zyx_um=[2.,1.,1.],shape_yx=[16,16],origin_xyz_um=[0.,0.,0.],coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')
    plan=make_plan(list(image.shape),grid['spacing_zyx_um'],ADAPTIVE,dict(source_role='CALIBRATION',frozen_before_CHECK=True,D_y_um=16.,D_x_um=16.))
    binding=dict(fixture='ANALYTIC_NOT_CPSAM',scene=ctx.request['request'].get('scene'),target=ctx.request['request'].get('target'),source_hash=ctx.request['source_hash'])
    store=Fields(ctx.folder/'fields',binding)
    def predict(o,i):
        scalar=image[i] if o=='YX' else image[:,i,:] if o=='ZX' else image[:,:,i]
        return np.stack([scalar*0,scalar*0,scalar],axis=-1).astype(np.float32)
    fused,telemetry=calculate_fields(plan,store,predict,boundary=ctx.boundary,progress=ctx.progress)
    labels=np.where(image>.6,7,0).astype(np.uint32)
    unit=dict(key=digest(binding),binding=binding,grid=grid,route_plan=plan,role='ENGINEERING',data_kind='SYNTHETIC_DEMONSTRATION')
    destination=ctx.folder/'prediction'
    result=remote_prediction.verify(destination,unit) if destination.exists() else remote_prediction.publish(destination,unit,image,labels,np.moveaxis(fused[...,:3],-1,0),fused[...,3],dict(scope='SYNTHETIC_ANALYTIC'),dict(network=telemetry,GPU_executed=False))
    return dict(base_result,prediction=result,network=telemetry,output_files=[ctx.output(p) for p in sorted(destination.iterdir()) if p.is_file()])
