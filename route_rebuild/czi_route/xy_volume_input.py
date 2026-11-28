"""GT-free, portable acquired-XY inputs. Annotation arrays never enter this API."""
from pathlib import Path
import numpy as np
import tifffile
from .core import atomic_json,file_hash,TARGETS
from .remote_contracts import read_json,digest,require,fields

SCHEMA='compass.xy-volume-input/1'

def image_hash(image):
    from .transfer_metrics import array_hash
    return array_hash(image)

def ome_metadata(array):
    """A content UUID keeps GT-free input bytes stable across repeated exports."""
    from uuid import uuid5,NAMESPACE_URL
    return dict(axes='ZYX',UUID=str(uuid5(NAMESPACE_URL,'compass:xy-volume:'+image_hash(array))))

def declared_runtime(state='SYNTHETIC_ANALYTICAL',**details):return dict(state=state,**details)

def content_identity(path):
    """OME UUID/compression are container evidence, not scientific differences."""
    value,arrays=read(path)
    return digest(dict(metadata={k:v for k,v in value.items() if k!='files'},arrays={k:image_hash(v) for k,v in arrays.items()}))

def stack(path,shape):
    require(int(np.prod(shape))<=32*1024**2,'XV_RESOURCE','Вход превышает текущий acquired-grid budget.')
    with tifffile.TiffFile(path) as f:
        stored=f.series[0].shape;require(tuple(stored)==tuple(shape) or shape[0]==1 and tuple(stored)==tuple(shape[1:]),'XV_GRID','TIFF имеет другую форму; массив не загружен.');a=f.asarray()
    if len(shape)==3 and shape[0]==1 and a.shape==tuple(shape[1:]):a=a[None]
    require(a.shape==tuple(shape),'XV_GRID','TIFF имеет другую форму ZYX.')
    return a

def grid(shape,source_z,spacing,core_indices=None):
    require(len(shape)==3 and all(type(n) is int and n>0 for n in shape),'XV_GRID','Нужен объём ZYX.')
    require(len(source_z)==shape[0] and all(type(z) is int and z>=0 for z in source_z)
        and source_z==list(range(source_z[0],source_z[0]+len(source_z))),'XV_GEOMETRY','Пропущенные/нерегулярные acquired Z не поддержаны.')
    require(len(spacing)==3 and all(type(s) in (int,float) and np.isfinite(s) and s>0 for s in spacing),'XV_GEOMETRY','Нужен физический шаг µm.')
    require(np.isclose(spacing[1],spacing[2],rtol=1e-6),'XV_GEOMETRY','Несогласованная XY-сетка.')
    core_indices=list(range(shape[0])) if core_indices is None else core_indices
    require(core_indices and core_indices==list(range(core_indices[0],core_indices[-1]+1)) and 0<=core_indices[0]<=core_indices[-1]<shape[0],'XV_CORE','Нужен contiguous core.')
    return dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',shape_zyx=list(shape),source_z=source_z,spacing_zyx_um=list(spacing),z_um=[(z+.5)*spacing[0] for z in source_z],core_indices=core_indices,
        extent='CORE_ONLY' if len(core_indices)==shape[0] else 'OBSERVED_CONTEXT',origin_zyx_um=[source_z[0]*spacing[0],0.,0.])

def write(path,labels,image,support,*,project,scene,target,role,geometry,provenance,environment='REAL'):
    path=Path(path);path.mkdir(parents=True,exist_ok=False)
    require(target in TARGETS and role in ('TRAIN','CHECK','PROJECT','CALIBRATION') and environment in ('REAL','SYNTHETIC'),'XV_BINDING','Неизвестная роль/канал.')
    labels=np.asarray(labels);image=np.asarray(image);support=np.asarray(support)
    require(labels.dtype.kind in 'ui' and labels.min(initial=0)>=0 and labels.max(initial=0)<=2**32-1,'XV_LABELS','Нужны неотрицательные integer IDs.')
    require(image.shape==support.shape==labels.shape and image.dtype==np.float32 and np.isfinite(image).all(),'XV_ARRAYS','Несогласованные конечные модельные XY.')
    require(support.dtype.kind in 'bu' and np.all(support==1),'XV_SUPPORT','Неполная поддержка наблюдения не является фоном.')
    require(geometry==grid(list(labels.shape),geometry['source_z'],geometry['spacing_zyx_um'],geometry['core_indices']),'XV_GRID','Не совпал physical grid.')
    require(set(provenance)=={'weights_sha256','model_input_sha256','inference_profile_sha256','preparation_sha256','model_runtime','mode','support_origin'},'XV_PROVENANCE','Нужны GT-независимые bindings.')
    require(provenance['model_input_sha256']==image_hash(image),'XV_MODEL_INPUT_HASH','Hash model input не совпал с actual float32 W.')
    from .remote_contracts import sha256
    for name in ('weights_sha256','model_input_sha256','inference_profile_sha256','preparation_sha256'):sha256(provenance[name])
    files={}
    for name,array in [('labels',labels.astype(np.uint32)),('image',image),('observation_support',support.astype(np.uint8))]:
        p=path/(name+'.ome.tif');tifffile.imwrite(p,array,metadata=ome_metadata(array),photometric='minisblack',compression='deflate');files[p.name]=file_hash(p)
    value=dict(schema=SCHEMA,project_id=project,scene_id=scene,target=target,role=role,environment_kind=environment,biological_n=1,grid=geometry,provenance=provenance,files=files)
    atomic_json(path/'input.json',value);atomic_json(path/'commit.json',dict(schema='compass.xy-volume-input-commit/1',sha256=file_hash(path/'input.json')))
    read(path/'input.json');return path/'input.json'

def read(path,arrays=True,*,verification=None,strict=False):
    if verification is None or arrays or strict:return _read(path,arrays)
    path=Path(path);v=read_json(path)
    require(isinstance(v.get('files'),dict) and set(v['files'])=={'labels.ome.tif','image.ome.tif','observation_support.ome.tif'},'XV_GT_FIREWALL','Незамкнутый нейтральный вход.')
    closure=[path.parent,path.parent/'commit.json',*[path.parent/n for n in v['files']]]
    return verification.read(path,closure,lambda:_read(path,False),expected_sha256=file_hash(path))

def read_archived_check(path, recover_image):
    """Allow a content-exact replacement only for an absent historical CHECK TIFF."""
    return _read(path, recover_image=recover_image)


def _read(path,arrays=True,*,recover_image=None):
    path=Path(path);v=read_json(path)
    fields(v,('schema','project_id','scene_id','target','role','environment_kind','biological_n','grid','provenance','files'))
    require(v['schema']==SCHEMA and v['biological_n']==1 and v['target'] in TARGETS,'XV_INPUT','Неизвестный нейтральный вход.')
    require(v['environment_kind'] in ('REAL','SYNTHETIC') and v['role'] in ('TRAIN','CHECK','PROJECT','CALIBRATION'),'XV_BINDING','Чужая роль/тип данных.')
    from .remote_contracts import identifier,sha256
    identifier(v['project_id']);identifier(v['scene_id'])
    require(set(v['provenance'])=={'weights_sha256','model_input_sha256','inference_profile_sha256','preparation_sha256','model_runtime','mode','support_origin'},'XV_GT_FIREWALL','Лишние поля во входе сборщика.')
    from .xy_protocol import FIXED,ADAPTIVE
    require(v['provenance']['mode'] in ('BASE',FIXED,ADAPTIVE) and isinstance(v['provenance']['model_runtime'],dict) and v['provenance']['model_runtime'].get('state') in ('KNOWN','UNKNOWN','SYNTHETIC_ANALYTICAL'),'XV_PROVENANCE','Нужны явный режим и состояние inference runtime.')
    for k in ('weights_sha256','model_input_sha256','inference_profile_sha256','preparation_sha256'):sha256(v['provenance'][k])
    require(read_json(path.parent/'commit.json')==dict(schema='compass.xy-volume-input-commit/1',sha256=file_hash(path)),'XV_INPUT_CHANGED','Изменён input manifest.')
    require(set(v['files'])=={'labels.ome.tif','image.ome.tif','observation_support.ome.tif'},'XV_GT_FIREWALL','Лишние файлы во входе сборщика.')
    roster={p.name for p in path.parent.iterdir()}
    missing_image=recover_image is not None and 'image.ome.tif' not in roster
    if missing_image:
        require(v['role']=='CHECK' and v['environment_kind']=='REAL','XV_ARCHIVE_SCOPE','Восстановление доступно только для архивного REAL CHECK.')
    required={'input.json','commit.json',*v['files']}
    if missing_image:required.remove('image.ome.tif')
    require(roster==required,'XV_GT_FIREWALL','Нейтральный пакет содержит посторонние данные или некомплектен.')
    for n,h in v['files'].items():
        if n in required:require(not (path.parent/n).is_symlink() and file_hash(path.parent/n)==h,'XV_INPUT_CHANGED','Изменён XY artifact.')
    g=v['grid'];require(g==grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um'],g['core_indices']),'XV_GEOMETRY','Изменена сетка.')
    if not arrays:return v
    a={n:stack(path.parent/(n+'.ome.tif'),g['shape_zyx']) for n in ('labels','observation_support')}
    a['image']=recover_image(v) if missing_image else stack(path.parent/'image.ome.tif',g['shape_zyx'])
    require(a['labels'].dtype==np.uint32 and a['image'].dtype==np.float32 and a['observation_support'].dtype==np.uint8 and a['labels'].shape==a['image'].shape==a['observation_support'].shape==tuple(g['shape_zyx']) and np.isfinite(a['image']).all() and np.all(a['observation_support']==1) and image_hash(a['image'])==v['provenance']['model_input_sha256'],'XV_ARRAYS','Неверные массивы/support/model input hash.')
    return v,a

def image_only(path,source,target):
    """Existing XY image policy, without opening snapshot/current/release or GT."""
    from .real_training_data import checked_file
    from .training_plan import explicit_normalization
    root=Path(path).parent;task=source['targets'][target]['task'];ci=TARGETS.index(target)
    prep=read_json(checked_file(root,source['preparation_manifest']));observed=prep['source_item']['observed_source_z_0based']
    context=tifffile.imread(checked_file(root,source['context_W']));working=tifffile.imread(checked_file(root,source['W']));z=task['source_Z']
    require(working.shape==(3,9,512,512) and context.shape==(3,len(observed),512,512) and working.dtype==context.dtype==np.float32 and np.isfinite(context).all(),'XV_W','Нужна зарегистрированная полная прямоугольная W-сетка.')
    require(source['W']['sha256']==task['working_sha256'] and np.array_equal(working[ci],context[ci,[observed.index(v) for v in z]]),'XV_W','Core отличается от observed W.')
    nz=[v for v in observed if z[0]-2<=v<=z[-1]+2];require(nz==list(range(nz[0],nz[-1]+1)) and set(z)<=set(nz),'XV_GEOMETRY','Неполный observed context.')
    lo,hi=np.percentile(context[ci,[observed.index(v) for v in nz]].astype(np.float64),[1,99.8],method='linear')
    require(hi>lo,'XV_NORMALIZATION','Вырожденные границы W.')
    image=explicit_normalization(working[ci],float(lo),float(hi),clip=True)
    return image,np.ones(image.shape,np.uint8),grid(list(image.shape),z,task['spacing_zyx_um'])

def export_check(run,row,destination):
    """Hash-check legacy container; decode only image/labels, never truth/support."""
    from .xy_check import checked_unit
    from .xy_protocol import PROFILE
    run=Path(run);u=checked_unit(run/row['relative_directory']/'result.json');p=run/row['relative_directory']/'preview.npz'
    with np.load(p,allow_pickle=False) as a:labels,image=a['labels'],a['image']
    plan=read_json(run/'launch-plan.json');g=u['geometry'];origin='ANALYTICAL_FULL_RECTANGLE'
    if u['environment_kind']=='REAL':
        source_path=Path(plan['check_input'])
        if not source_path.exists():source_path=run/'inputs/check/input.json'
        source=next(s for s in read_json(source_path)['sources'] if s['scene_key']==u['scene_id'])
        expected,support,geometry=image_only(source_path,source,u['target']);require(np.array_equal(image,expected),'XV_W','Изменился actual model input.');origin='REGISTERED_FINITE_FULL_W_RECTANGLE'
        preparation=source['preparation_manifest']['sha256']
    else:
        support=np.ones(labels.shape,np.uint8);geometry=grid(list(labels.shape),g['source_z'],g['spacing_zyx_um']);preparation=digest(dict(SYNTHETIC=True))
    runtime=u.get('inference_runtime') or (declared_runtime('UNKNOWN',reason='LEGACY_CHECK_DID_NOT_COMMIT_INFERENCE_RUNTIME',producer_build=u['binding'].get('source_hash')) if u['environment_kind']=='REAL' else declared_runtime())
    mode='BASE' if u.get('variant')=='BASE' else u['mode']
    result=write(destination,labels,image,support,project=plan['project_id'],scene=u['scene_id'],target=u['target'],role='CHECK',geometry=geometry,environment=u['environment_kind'],
        provenance=dict(weights_sha256=u['binding']['weights'],model_input_sha256=image_hash(image),inference_profile_sha256=digest(PROFILE),preparation_sha256=preparation,model_runtime=runtime,mode=mode,support_origin=origin))
    if u['environment_kind']=='REAL' and runtime.get('state')=='KNOWN':
        from .xy_qc_diagnostics import capture
        capture(result,run/row['relative_directory']/'planes')
    return result
