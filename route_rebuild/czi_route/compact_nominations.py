"""Archived v0.2 recovery LoG. Never used by the product FULL8 route.

Historical files supply parameter/provenance evidence only. This module uses
the current route's image geometry and standard SciPy/skimage operations.
"""
from pathlib import Path
import json,copy,os
import numpy as np
from scipy import ndimage
from skimage.feature import peak_local_max
from .core import TARGETS,RouteError,identity,file_hash,atomic_json
from .geometry import area_resample


def profile():
    return json.loads((Path(__file__).parent/'spec/revisions/2026-11-11/compact_nomination_v0_2.json').read_text())


def automatic_profile(base):
    value=copy.deepcopy(base);configuration=profile()
    value.update(parent_scoring_profile_sha256=identity(base),automatic_nominations=dict(profile=configuration,sha256=identity(configuration)),scientific_qualification=False)
    for settings in value['targets'].values():
        settings.pop('compact_nomination_masks',None);settings.pop('compact_nomination_sha256',None)
        if not settings['profile_id'].endswith('__C_LOG_0_2'):settings['profile_id']+='__C_LOG_0_2'
    return value


def automatic_configuration(value):
    item=value.get('automatic_nominations')
    if item is None:return None
    if not isinstance(item,dict) or set(item)!={'profile','sha256'} or item['profile']!=profile() or item['sha256']!=identity(item['profile']):
        raise RouteError('NOMINATION_PROFILE_REVISION','Автоматические номинации требуют точного LoG-профиля и SHA-256.')
    return item['profile']


def nominate_plane(image,spacing_yx,configuration,*,target,working_spacing_um,normalization_bounds):
    if configuration!=profile():raise RouteError('NOMINATION_PROFILE_REVISION','Не совпала закреплённая LoG-редакция.')
    image=np.asarray(image);spacing=np.asarray(spacing_yx,dtype=np.float64);bounds=np.asarray(normalization_bounds,dtype=np.float64)
    if (target not in TARGETS or image.ndim!=2 or min(image.shape)<2 or not np.isfinite(image).all() or
            spacing.shape!=(2,) or not np.isfinite(spacing).all() or np.any(spacing<=0) or
            bounds.shape!=(2,) or not np.isfinite(bounds).all() or not np.isfinite(working_spacing_um) or working_spacing_um<=0):
        raise RouteError('NOMINATION_NATIVE_INPUT','Нужны raw YX, target, frozen grid и stack-wide normalization bounds.')
    pitch=np.maximum(spacing,working_spacing_um)
    shape=tuple(int(n) for n in np.maximum(2,np.rint(np.asarray(image.shape)*spacing/pitch)))
    actual=np.asarray(image.shape)*spacing/shape
    if bounds[1]<=bounds[0]:work=np.zeros(shape,np.float32)
    else:work=area_resample(np.clip((image.astype(np.float64)-bounds[0])/(bounds[1]-bounds[0]),0,1).astype(np.float32),shape)
    candidates=[]
    for diameter in configuration['diameters_um'][target]:
        sigma=max(configuration['minimum_sigma_pixels'],diameter/(2*np.sqrt(2.)*np.sqrt(np.prod(actual))))
        response=-ndimage.gaussian_laplace(work,sigma,mode=configuration['gaussian_mode'],truncate=configuration['gaussian_truncate'])*sigma**2
        peaks=peak_local_max(response,min_distance=max(1,int(sigma/2)),threshold_abs=configuration['response_threshold_absolute'],exclude_border=configuration['exclude_border'])
        candidates.extend((float(response[y,x]),float(y),float(x),float(sigma)) for y,x in peaks)
    retained=[]
    for peak in sorted(candidates,reverse=True):
        score,y,x,sigma=peak
        if retained:
            old=np.asarray(retained)
            if np.any((old[:,1]-y)**2+(old[:,2]-x)**2 < (.5*np.minimum(old[:,3],sigma))**2):continue
        retained.append(peak)
    transform=np.asarray(image.shape,dtype=np.float64)/shape
    regions=[];mask=np.zeros(image.shape,dtype=bool)
    for _,y,x,sigma in retained:
        cy,cx=(np.asarray([y,x])+.5)*transform-.5;ry,rx=sigma/np.sqrt(2.)*transform
        regions.append([float(cy),float(cx),float(ry),float(rx)])
        start=np.maximum(0,np.floor([cy-ry,cx-rx]).astype(int));stop=np.minimum(image.shape,np.ceil([cy+ry,cx+rx]).astype(int)+1)
        yy,xx=np.ogrid[start[0]:stop[0],start[1]:stop[1]]
        mask[start[0]:stop[0],start[1]:stop[1]]|=((yy-cy)/ry)**2+((xx-cx)/rx)**2<=1
    return mask,dict(schema='czi-route.compact-nominations-plane/1',profile_sha256=identity(configuration),target=target,
        normalization_bounds=bounds.tolist(),detector_shape_yx=list(shape),detector_spacing_yx_um=actual.tolist(),
        native_shape_yx=list(image.shape),native_spacing_yx_um=spacing.tolist(),regions_yxryrx=regions,
        excluded_pixels=int(mask.sum()),excluded_fraction=float(mask.mean()),raw_peaks=len(candidates),retained_peaks=len(retained),
        state='NONEMPTY' if retained else 'VALID_EMPTY',scientific_qualification=False)


def generate_inputs(arrays,scene,scoring_profile,directory):
    configuration=automatic_configuration(scoring_profile)
    if configuration is None:raise RouteError('NOMINATION_PROFILE_REQUIRED','Нет явно выбранного automatic LoG profile.')
    directory=Path(directory);sx,sy,_=scene['spacing_xyz_um'];inputs={};evidence={};files=[]
    for target in TARGETS:
        native=arrays[target]
        if native.shape!=(len(scene['source_z']),*scene['shape_yx']):raise RouteError('NOMINATION_GRID_MISMATCH','Не совпала нативная сетка канала.')
        bounds=np.percentile(native.astype(np.float64),[1,99.8],method='linear');masks=[];planes=[]
        for image in native:
            mask,info=nominate_plane(image,(sy,sx),configuration,target=target,working_spacing_um=scoring_profile['targets'][target]['working_spacing_um'],normalization_bounds=bounds)
            masks.append(mask.astype(np.uint8));planes.append(info)
        regions=np.asarray([[z,*r] for z,p in zip(scene['source_z'],planes) for r in p['regions_yxryrx']],np.float64).reshape(-1,5)
        masks=np.stack(masks);path=directory/('nominations_'+target+'.npz');temp=path.with_suffix('.writing.npz')
        np.savez_compressed(temp,masks=masks,regions_z_yxryrx=regions,source_z=np.asarray(scene['source_z']),scene_id=np.asarray(scene['id']),source_sha256=np.asarray(scene['source_sha256']),target=np.asarray(target),profile_sha256=np.asarray(identity(configuration)))
        with temp.open('rb') as stream:os.fsync(stream.fileno())
        temp.replace(path);sha=file_hash(path)
        inputs[target]=dict(masks=masks.astype(bool),regions_z_yxryrx=regions)
        files.append(dict(path=str(path),sha256=sha));evidence[target]=dict(file=path.name,sha256=sha,planes=planes)
    path=directory/'nomination-inputs.json'
    atomic_json(path,dict(schema='czi-route.nomination-inputs/1',scene_id=scene['id'],source_sha256=scene['source_sha256'],
        profile=configuration,profile_sha256=identity(configuration),targets=evidence,scientific_qualification=False,GT_arrays_read=0,CHECK_arrays_read=0))
    files.append(dict(path=str(path),sha256=file_hash(path)))
    return inputs,dict(manifest=str(path),sha256=file_hash(path),files=files)
