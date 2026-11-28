"""Named ROI / tissue / common supports with fractional physical footprints."""
import numpy as np
from .analysis_contracts import *
from .measurement_guard import bounds,point_inside

def core_domain(grid,shape):
    _,_,lo,hi=bounds(grid,shape);return dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),volume_um3=float(np.prod(hi-lo)),empty=False)

def intersect(domains):
    if not domains:return None
    lo=np.max([d['lower_xyz_um'] for d in domains],axis=0);hi=np.min([d['upper_xyz_um'] for d in domains],axis=0)
    return dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),volume_um3=float(np.prod(np.maximum(hi-lo,0))),empty=bool(np.any(hi<=lo)))

def weights(grid,shape,domain):
    """Exact intersection of a rectangular physical domain and label cuboids."""
    pitch=np.array(grid['spacing_zyx_um']);origin=np.array(grid['origin_xyz_um'])[::-1];lower=np.array(domain['lower_xyz_um'])[::-1];upper=np.array(domain['upper_xyz_um'])[::-1];vectors=[]
    for axis,n in enumerate(shape):
        starts=(np.array(grid['context_source_z']) if axis==0 else np.arange(n))*pitch[axis]+origin[axis]
        vectors.append(np.clip(np.minimum(starts+pitch[axis],upper[axis])-np.maximum(starts,lower[axis]),0,pitch[axis])/pitch[axis])
    return vectors[0][:,None,None]*vectors[1][None,:,None]*vectors[2][None,None,:]

def tissue_array(profile,unit,shape):
    if not profile:return None,'TISSUE_SUPPORT_UNKNOWN'
    verify_sealed(profile,'compass.analysis-tissue/1');require(profile['project_id']==unit['project_id'],'ANALYSIS_TISSUE_BINDING','Ткань другого проекта.')
    if profile['kind']=='WHOLE_DOMAIN_TISSUE':
        require(profile.get('authority') and profile.get('uncertainty') is not None,'ANALYSIS_TISSUE_AUTHORITY','Нужна подтверждённая декларация ткани.')
        return np.ones(shape,bool),None
    entry=profile.get('scenes',{}).get(unit['scene_id'])
    if entry is None:return None,'TISSUE_SCENE_MISSING'
    require(entry['grid_sha256']==identity(unit['grid']),'ANALYSIS_TISSUE_BINDING','Не совпала сетка tissue map.')
    if entry.get('registration'):
        registration=entry['registration']
        require(registration['grid']==unit['grid'] and registration['source_file_id']==unit['source_file_id'],
                'ANALYSIS_TISSUE_BINDING','Карта ткани привязана к другой сцене или физической сетке.')
        return read_tissue_map(entry['mask'],unit['grid']),None
    import tifffile
    value=tifffile.imread(check_binding(entry['mask']));value=value[None] if value.ndim==2 else value
    require(value.shape==shape and np.isin(value,[0,1]).all(),'ANALYSIS_TISSUE_BINDING','Неверная tissue mask.')
    return value.astype(bool),None

def domain_summary(labels,support,grid,rows,domain,*,tissue=None,guarded=False):
    w=weights(grid,labels.shape,domain)*support
    if tissue is not None:w*=tissue
    vv=float(np.prod(grid['spacing_zyx_um']));volume=float(w.sum()*vv);mask_volume=float(w[labels>0].sum()*vv)
    eligible=[];z_indices={z:i for i,z in enumerate(grid['context_source_z'])}
    for row in rows:
        a=row['context']['anchor_xyz_um']
        if not point_inside(a,domain):continue
        if guarded and row['guard']['eligible'] is not True:continue
        if tissue is not None:
            p=np.array(grid['spacing_zyx_um']);o=np.array(grid['origin_xyz_um']);xyz=np.floor((np.array(a)-o)/p[::-1]).astype(int);iz=z_indices.get(xyz[2]);iy=int(xyz[1]);ix=int(xyz[0])
            if not (iz is not None and 0<=iy<tissue.shape[1] and 0<=ix<tissue.shape[2] and tissue[iz,iy,ix]):continue
        eligible.append(row['id'])
    return dict(volume_um3=volume,mask_volume_um3=mask_volume,complement_volume_um3=volume-mask_volume,count=len(eligible),object_ids=eligible,guarded=guarded,occupancy=mask_volume/volume if volume else None)

def register_tissue(project_id,*,authority,uncertainty,scenes=None):
    require(authority and uncertainty is not None,'ANALYSIS_TISSUE_AUTHORITY','Нужны происхождение и неопределённость ткани.')
    return sealed(dict(schema='compass.analysis-tissue/1',project_id=project_id,kind='MAP' if scenes is not None else 'WHOLE_DOMAIN_TISSUE',authority=authority,uncertainty=uncertainty,scenes=scenes or {},scientific_qualification=False))


def read_tissue_map(ref,grid):
    """An already registered binary map, in the exact acquired Z ordering."""
    import tifffile
    shape=(len(grid['context_source_z']),*grid['shape_yx'])
    with tifffile.TiffFile(check_binding(ref)) as file:
        require(len(file.series)==1,'ANALYSIS_TISSUE_BINDING','Нужна одна серия бинарной карты ткани.')
        series=file.series[0]
        single=shape[0]==1 and series.axes=='YX' and series.shape==shape[1:]
        require(single or series.axes=='ZYX' and series.shape==shape,
                'ANALYSIS_TISSUE_BINDING','Карта ткани должна совпасть с приобретённой сеткой ZYX.')
        require(series.dtype.kind in 'bui','ANALYSIS_TISSUE_BINDING','Ожидается бинарная карта 0/1.')
        data=series.asarray()
    require(np.isin(data,[0,1]).all(),'ANALYSIS_TISSUE_BINDING','Ожидается бинарная карта 0/1.')
    return (data[None] if single else data).astype(bool,copy=False)


def register_tissue_map(project_id,units,scene_id,path,*,authority,uncertainty,previous=None):
    """Record the operator's explicit registration to the selected scene grid."""
    selected=[u for u in units if u['scene_id']==scene_id and u['role']=='PROJECT' and u['state']=='READY']
    require(len(selected)==len(TARGETS) and {u['target'] for u in selected}==set(TARGETS),
            'ANALYSIS_TISSUE_BINDING','Выберите одну готовую сцену PROJECT со всеми тремя каналами.')
    grid=selected[0]['grid'];source=selected[0]['source_file_id']
    require(source and all(u['project_id']==project_id and u['source_file_id']==source and u['grid']==grid for u in selected),
            'ANALYSIS_TISSUE_BINDING','Каналы не имеют общей зарегистрированной сетки.')
    scenes={}
    if previous:
        verify_sealed(previous,'compass.analysis-tissue/1')
        require(previous['project_id']==project_id and previous['kind']=='MAP',
                'ANALYSIS_TISSUE_BINDING','Сначала уберите прежнюю декларацию или карту другого проекта.')
        scenes=dict(previous['scenes'])
    ref=file_binding(path);read_tissue_map(ref,grid)
    scenes[scene_id]=dict(mask=ref,grid_sha256=identity(grid),registration=dict(
        grid=grid,source_file_id=source,authority=authority,uncertainty=uncertainty,
        kind='OPERATOR_CONFIRMED_ACQUIRED_ZYX'))
    return register_tissue(project_id,authority=authority,uncertainty=uncertainty,scenes=scenes)


def validate_tissue(profile,units,*,boundary=lambda:None):
    """Check one shared support against admitted scenes, including legacy v1 maps."""
    verify_sealed(profile,'compass.analysis-tissue/1')
    require(profile.get('authority') and profile.get('uncertainty') is not None
        and all(u['project_id']==profile['project_id'] for u in units),
        'ANALYSIS_TISSUE_AUTHORITY','Нужна тканевая опора этого проекта с объявленной неопределённостью.')
    require(profile.get('kind') in ('MAP','WHOLE_DOMAIN_TISSUE'),
        'ANALYSIS_TISSUE_BINDING','Неизвестный вид тканевой опоры.')
    if profile['kind']=='WHOLE_DOMAIN_TISSUE':return
    by_scene={}
    for unit in units:
        if unit.get('state')=='READY':by_scene.setdefault(unit['scene_id'],[]).append(unit)
    for scene,entry in profile['scenes'].items():
        boundary()
        selected=by_scene.get(scene,())
        require(selected and all(identity(u['grid'])==entry['grid_sha256'] for u in selected),
                'ANALYSIS_TISSUE_BINDING','У карты ткани чужая сцена или сетка.',scene=scene)
        unit=selected[0];grid=unit['grid']
        if entry.get('registration'):
            require(all(u['source_file_id']==entry['registration']['source_file_id'] for u in selected),
                    'ANALYSIS_TISSUE_BINDING','Карта ткани относится к другому исходному CZI.')
        tissue_array(profile,unit,(len(grid['context_source_z']),*grid['shape_yx']))
