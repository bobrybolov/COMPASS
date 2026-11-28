"""Addressed Analysis and independent technical contrast inputs for M06b."""
from collections import defaultdict
from hashlib import sha256
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from . import analysis_input_passport as P, experiment_fluorometry_math as M
from . import compact_nomination as L, experiment_fluorometry_raw as R
from .analysis_contracts import identity, read, require
from .core import check_cancel, file_hash

LOG_RECIPE = 'NATIVE_XY_LOG_DISK_AND_ROBUST_PHYSICAL_ANNULUS/1'


class Archives:
    """Read historical raw integrals only at the admitted acquisition support."""
    def __init__(self, folders, cancel=None):
        self.folders = {}
        for path in map(Path,folders):
            path = path.resolve()
            if path.is_file() and path.name=='snapshot.json':
                path = path.parent
            source=P.open_source(path,raw_inventory=True,cancel=cancel)
            key=source.passport['manifest_sha256'],source.passport['commit_sha256']
            units={(scene,target): (unit,source.supports.get((group,scene,target,'ALL_IDS','OBSERVED_CORE')))
                   for (group,scene,target),unit in source.units.items()}
            require(len(units)==len(source.units),'FLUORO_ARCHIVE_DOMAIN','Несколько поколений полей в одном снимке.')
            self.folders[key]=path,source,units
        self.object_rows={}

    def addressed(self,row):
        archive=row.get('archive') or {}
        candidate=self.folders.get((archive.get('manifest_sha256'),archive.get('commit_sha256')))
        if not candidate or not archive.get('support'):
            return None,None
        _,source,units=candidate
        unit,support=units.get((row['scene_id'],row['target']),(None,None))
        require(unit and support and archive['snapshot_id']==source.passport['snapshot_id']
                and archive['source_project_id']==source.passport['source_project_id']
                and unit.address==archive['unit'] and support.address==archive['support']
                and support.data['unit_key']==unit.data['unit_key'],
                'FLUORO_ARCHIVE_ADDRESS','Строка Analysis относится к другому полю или поколению.')
        native=unit.data.get('native') or {}
        scene=native.get('scene') or {}
        require(native.get('role')=='NATIVE_RAW' and native.get('kind')=='ORIGINAL_CZI'
                and native.get('registration')=='VERIFIED_SAME_SOURCE_SCENE_AXES'
                and native.get('target')==row['target']
                and (native.get('file') or {}).get('sha256')==row['source_sha256']
                and row['native'] and scene.get('channel_map',{}).get(row['target'])==row['native']['channel_index']
                and all(scene.get(k)==row['native'][k] for k in ('source_z','shape_yx','spacing_xyz_um'))
                and (scene.get('selectors') or {})==row['native']['selectors']
                and unit.data['grid']==row['eligible_grid']
                and unit.data['grid']['core_source_z']==row['core_z'],
                'FLUORO_ARCHIVE_NATIVE','Нативный RAW и CORE из паспорта и Analysis не совпадают.')
        return unit,support

    def integral(self,row,*,mask=False):
        unit,support=self.addressed(row)
        if not support:
            return None
        data=support.data
        v_expected=data['Vm'] if mask else data['V']
        stats=data['raw_support'] or {}
        v=stats.get('Vm_RAW' if mask else 'V_RAW')
        j=stats.get('Jm' if mask else 'Jw')
        if not data['raw_unit']=='ADU' or not all(P.is_number(x) and x>=0 for x in (v,j,v_expected)):
            return None
        require(v<=v_expected+max(1e-6,v_expected*1e-8) and
                math.isclose(data['V'],row['eligible_volume_um3'],rel_tol=1e-8,abs_tol=1e-6)
                and (v>0 or j==0) and j<=65535*v+max(1e-6,1e-8*j)
                and (mask or P.is_number(row['raw']['V_RAW_um3']) and math.isclose(v,row['raw']['V_RAW_um3'],rel_tol=1e-8,abs_tol=1e-6)),
                'FLUORO_ARCHIVE_SUPPORT','Сохранённый интеграл относится к другой физической опоре.')
        measures=row['raw']
        # Whole-support valid range and e.g. zero saturation imply the same for
        # a subset. A nonzero fraction is bounded conservatively on the subset.
        def sat(key):
            f=measures[key]
            if f is None or not v or not mask:
                return f
            return min(1., f*measures['V_RAW_um3']/v)
        return dict(J=j if v else None,V_raw=v,V_expected=v_expected,J_net=None,V_net=0.,
                   range_adu=measures['range_adu'],saturation=sat('detector_saturation_fraction'),
                   digital_endpoint=sat('digital_endpoint_fraction'),
                   source=dict(archive=row['archive'], native_address=row['native_address'], generation=unit.data['generation_id'],
                               physical_support=data['support_key'],raw_support=stats.get('native_support_id')))

    def mask_source(self,row):
        unit,support=self.addressed(row)
        require(unit and support,'FLUORO_MASK_INPUT_REQUIRED',
                'Откройте точный снимок Analysis с принятой маской и наблюдаемой опорой.')
        data=unit.data
        from .analysis_field_inputs import _archived_rectangle
        rectangular=data.get('support') is None and _archived_rectangle(data)
        require(P._file_declared(data.get('labels')) and (P._file_declared(data.get('support')) or rectangular),
                'FLUORO_MASK_INPUT_REQUIRED','Для дозамера нужны хеши маски и наблюдаемой опоры.')
        return data,support.data,dict(
            generation=data['generation_id'],physical_support=support.data['support_key'],
            labels_sha256=data['labels']['sha256'],
            observed_support=(data['support'] or {}).get('sha256') if not rectangular else 'EXACT_NATIVE_RECTANGLE',
            **{key:data.get(key) for key in ('model_sha256','prepared_input_sha256',
                                            'inference_profile_sha256','profile_sha256')})

    def objects(self,row,cancel):
        archive=row.get('archive') or {}
        key=(archive.get('manifest_sha256'),archive.get('commit_sha256'),row['target'])
        if key not in self.object_rows:
            stored=defaultdict(list)
            folder=self.folders.get(key[:2])
            if folder:
                path,_,units=folder
                require(file_hash(path/'snapshot.json')==key[0] and file_hash(path/'commit.json')==key[1],
                        'FLUORO_ARCHIVE_ADDRESS','Analysis изменился во время чтения.')
                snap=read(path/'snapshot.json')
                commit=read(path/'commit.json')
                spec=snap['tables'].get('OBJECTS')
                if spec:
                    for value,path_,line,digest,raw in P._addressed_rows(path,snap['snapshot_id'],'OBJECTS',spec,
                                                                           commit['files'],set(),cancel):
                        if value['target']!=key[2]:
                            continue
                        unit,_=units.get((value['scene_id'],value['target']),(None,None))
                        require(unit and value['source_unit_key']==unit.data['unit_key'],
                                'FLUORO_OBJECT_ADDRESS','Строка объекта другого поколения Analysis.')
                        if value['observed_complete'] and value['domains']['COMMON_CORE'].get('anchor') is True:
                            stored[value['scene_id']].append((value,dict(file=path_,line=line,file_sha256=digest,
                                                                         row_sha256=sha256(raw).hexdigest())))
            self.object_rows[key]=stored
        return self.object_rows[key].get(row['scene_id'],[])


def mask_core(row, archives, reader, cancel, *, assets=()):
    """Measure the union of accepted labels within observed CORE, in native ADU."""
    from .analysis_field_geometry import COORDINATES
    from .analysis_field_inputs import _read_array, _file_for
    from .analysis_native import Transfer

    unit,support,address=archives.mask_source(row)
    grid,native=unit['grid'],unit['native']
    pitch=np.asarray(row['native']['spacing_xyz_um'][::-1],dtype=float)
    origin=np.asarray(native['origin_xyz_um'],dtype=float)
    shape=tuple(row['native']['shape_yx'])
    require(P._known_grid(grid) and grid.get('coordinate_convention')==COORDINATES
            and row['geometry_verified'] and row['channel_verified']
            and native.get('transform')=='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS'
            and origin.shape==(3,) and np.isfinite(origin).all()
            and np.allclose(pitch,native['spacing_zyx_um'],rtol=0,atol=1e-9)
            and set(grid['core_source_z'])<=set(row['native']['source_z'])
            and math.prod((len(grid['context_source_z']),*grid['shape_yx']))<=32*1024**2,
            'FLUORO_MASK_GRID','Нет подтверждённой физической связи меток с native RAW на CORE.')

    def load(key):
        ref=unit.get(key)
        location=next((dir_ for dir_ in (*map(Path,assets),None) if _file_for(ref,unit,dir_)),None)
        return _read_array(ref,unit,location,support=key=='support',cancel=cancel)

    labels=load('labels')
    rectangle=address['observed_support']=='EXACT_NATIVE_RECTANGLE'
    observed=None if rectangle else load('support')
    require(observed is None or not np.any(labels[~observed]),'FLUORO_MASK_SUPPORT',
            'Метки лежат вне подтверждённой наблюдаемой опоры.')
    transfer=Transfer(grid,labels.shape,SimpleNamespace(pitch=pitch,origin=origin,shape=shape))
    native_v=float(np.prod(pitch))
    used,missing=[],[]
    expected=observed_volume=0.
    signal=R.NativeSignal(row['raw']['detector_limit_adu'])
    for z in grid['core_source_z']:
        check_cancel(cancel)
        i=grid['context_source_z'].index(z)
        mask=labels[i]>0
        observed_volume+=(mask.size if observed is None else np.count_nonzero(observed[i]))*transfer.label_vv
        expected+=np.count_nonzero(mask)*transfer.label_vv
        if not mask.any():
            continue
        if not R.has_plane(row,z):
            missing.append(z)
            continue
        weighted=transfer.weights(mask)*native_v
        if weighted.any():
            signal.add(R.plane(reader,row,z),weighted)
            used.append(z)
    require(P.is_number(support.get('V')) and P.is_number(support.get('Vm'))
            and math.isclose(observed_volume,support['V'],rel_tol=1e-8,abs_tol=1e-6)
            and math.isclose(expected,support['Vm'],rel_tol=1e-8,abs_tol=1e-6),
            'FLUORO_MASK_SUPPORT','Объёмы маски и опоры расходятся с принятой строкой Analysis.')
    return signal.result(support['Vm'],dict(address,native_address=row['native_address'],source_sha256=row['source_sha256'],
        source_z=used,unavailable_source_z=missing,scope='EXACT_ACCEPTED_MASK_CORE_ON_NATIVE_FOOTPRINTS/1'))


def native_core(row,reader,cancel):
    native = row['native'] or {}
    z = row['core_z'] or []
    dims,pitch = native.get('shape_yx'),native.get('spacing_xyz_um')
    if not (dims and pitch and z and set(z)<=set(native['source_z']) and row['eligible_volume_um3']):
        return None
    expected=row['eligible_volume_um3']
    volume=math.prod(dims)*math.prod(pitch)*len(z)
    grid=row.get('eligible_grid')
    if (not math.isclose(volume,expected,rel_tol=1e-8,abs_tol=1e-6) or
            grid and (grid.get('origin_xyz_um')!=[0.,0.,0.] or grid.get('axes')!='ZYX'
                      or grid.get('core_source_z')!=z
                      or not math.isclose(grid['spacing_zyx_um'][0],pitch[2],abs_tol=1e-10)
                      or not all(math.isclose(a*b,p*q,abs_tol=1e-6) for a,b,p,q in zip(
                          grid['shape_yx'],grid['spacing_zyx_um'][1:],dims,pitch[1::-1])))):
        return None
    total,saturation,endpoint=0.,0,0
    lo,hi=65535,0
    available,missing=[],[]
    limit=row['raw']['detector_limit_adu']
    for zi in z:
        check_cancel(cancel)
        if not R.has_plane(row,zi):
            missing.append(zi)
            continue
        available.append(zi)
        im=R.plane(reader,row,zi)
        total+=float(im.sum(dtype=np.float64))
        lo,hi=min(lo,int(im.min())),max(hi,int(im.max()))
        endpoint+=int(np.count_nonzero(im==65535))
        if limit is not None:
            saturation+=int(np.count_nonzero(im>=limit))
    n=math.prod(dims)*len(available)
    return dict(J=total*math.prod(pitch) if n else None,V_raw=n*math.prod(pitch),V_expected=expected,J_net=None,V_net=0.,
                range_adu=[lo,hi] if n else None, digital_endpoint=endpoint/n if n else None,
                saturation=saturation/n if limit is not None and n else None,
                source=dict(native_address=row['native_address'],source_sha256=row['source_sha256'],
                            source_z=available,unavailable_source_z=missing,
                            scope='EXACT_RECTANGULAR_ACQUIRED_COMMON_CORE'))


def returned_core(row):
    from .experiment_raw_inventory import returned_core_integral

    integral=returned_core_integral(row)
    if integral is None:
        return None
    observed=row['raw']
    return dict(J=integral,V_raw=observed['V_RAW_um3'],V_expected=row['eligible_volume_um3'],J_net=None,V_net=0.,
                range_adu=observed['range_adu'],digital_endpoint=observed['digital_endpoint_fraction'],
                saturation=observed['detector_saturation_fraction'],
                source=dict(native_address=row['native_address'],source_sha256=row['source_sha256'],
                            source_z=row['core_z'],unavailable_source_z=[],backfill=row.get('backfill'),
                            scope='EXACT_RECTANGULAR_ACQUIRED_COMMON_CORE'))


def model_admission(root,row,unit,cache):
    if root is None or unit is None:
        return None,'FLUORO_CHANNEL_RELEASE_REQUIRED'
    key=row['project_id'],row['target']
    if key not in cache:
        from .learning_channel_catalog import selection
        from .experiment_manager import read as read_registry
        cache[key]=selection(root,read_registry(root),*key)
    admitted=cache[key]
    check=admitted.get('check') or {}
    if admitted['state']!='TECHNICAL_READY' or check.get('state')!='LOCAL_CHECK_PASSED' or not check.get('receipt_id'):
        return None,'FLUORO_CHANNEL_CHECK_REQUIRED'
    release=admitted['release']
    assembly=release['assembly']['profiles'][row['target']]
    if (unit.data.get('model_sha256')!=release['weights']['sha256'] or
            unit.data.get('inference_profile_sha256')!=identity(release['inference']) or
            unit.data.get('profile_sha256')!=identity(assembly) or
            unit.data.get('channel_release_id')!=release['id']):
        return None,'FLUORO_MASK_GENERATION_UNVERIFIED'
    return dict(release_id=release['id'],check_receipt_id=check['receipt_id']),None


def mask_contrast(row,archives,question,reader,cancel):
    from .analysis_xy_qc import raw_contrast
    points=[]
    limit=row['raw']['detector_limit_adu']
    lo,hi=question['range_adu']
    context_range=None
    objs=archives.objects(row,cancel)
    if objs and P.is_number(limit) and any(
            (obj.get('fluorescence',{}).get('background') or {}).get('detector_saturation_fraction') is None
            for obj,_ in objs):
        # A strict upper bound over the entire acquired context also bounds
        # each P10 background subset. Historical tables lack this shell bound.
        z=row['eligible_grid']['context_source_z']
        minimum,maximum=65535,0
        from .core import RouteError
        try:
            for zi in z:
                check_cancel(cancel)
                im=R.plane(reader,row,zi)
                minimum=min(minimum,int(im.min()))
                maximum=max(maximum,int(im.max()))
            if z:
                context_range=[minimum,maximum]
        except (OSError,RouteError,ValueError) as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
    for obj,source in objs:
        signal=obj.get('fluorescence') or {}
        bg=signal.get('background') or {}
        raw=signal.get('context') or {}
        bg_range=bg.get('range_adu') or context_range
        safe_bg=(bg.get('detector_saturation_fraction')==0 or
                 bg_range and P.is_number(limit) and bg_range[1]<limit)
        c=None
        if signal.get('source_identity')!=row['source_sha256'] or signal.get('unit')!='ADU':
            reason='FLUORO_OBJECT_NATIVE_UNVERIFIED'
        elif not(P.is_number(limit) and P.is_number(raw.get('maximum')) and raw['maximum']<limit
                 and safe_bg):
            reason='FLUORO_OBJECT_OR_BACKGROUND_SATURATION_UNKNOWN'
        elif obj.get('background_median')!=bg.get('median'):
            reason='BOUND_P10_BACKGROUND_UNAVAILABLE'
        elif (not P.is_number(raw.get('minimum')) or not bg_range or
              not lo<=min(raw['minimum'],bg_range[0])<=max(raw['maximum'],bg_range[1])<=hi):
            reason='FLUORO_OUTSIDE_LINEAR_RANGE'
        else:
            c,reason=raw_contrast(obj)
        points.append(dict(id=obj['id'],value=c,reason=reason,source=source,background_range_adu=bg_range))
    return points


def log_contrast(row,reader,q,cancel):
    """Technical C of image-only compact nominations in acquired XY planes."""
    target=row['target']
    profile=L.policy(target)
    require(q['log_profile']==profile['id'] and q['log_recipe']==LOG_RECIPE,'FLUORO_LOG_PROFILE','Изменилась редакция LoG.')
    native=row['native']
    require(native and row.get('core_z') and all(R.has_plane(row,z) for z in row['core_z']),
            'FLUORO_LOG_NATIVE_SUPPORT','LoG требует наблюдаемые исходные плоскости выбранного CORE.')
    sx,sy,_=native['spacing_xyz_um']
    limit=row['raw']['detector_limit_adu']
    lo,hi=q['range_adu']
    result=[]
    for z in row['core_z']:
        check_cancel(cancel)
        im=R.plane(reader,row,z)
        check_cancel(cancel)
        norm=np.clip((im.astype(float)-lo)/(hi-lo),0,1)
        peaks=L.detect(norm,(sy,sx),profile,boundary=lambda:check_cancel(cancel))
        foreground=np.zeros(im.shape,bool)
        for y,x,sigma,_,_ in peaks:
            L.paint(foreground,(y,x),math.sqrt(2)*sigma,(sy,sx))
        source=dict(native_address=row['native_address'],source_z=z,
                    plane_sha256=L.array_hash(im),nomination_profile=profile['id'],recipe=LOG_RECIPE)
        for i,(y,x,sigma,_,_) in enumerate(peaks):
            radius=math.sqrt(2)*sigma
            y0,y1,x0,x1=math.floor(y-1.8*radius/sy),math.ceil(y+1.8*radius/sy)+1,math.floor(x-1.8*radius/sx),math.ceil(x+1.8*radius/sx)+1
            v,reason=None,None
            if y0<0 or x0<0 or y1>im.shape[0] or x1>im.shape[1]:
                reason='FLUORO_LOG_TOUCHES_EDGE'
            else:
                a,b=np.ogrid[y0:y1,x0:x1]
                distance=((a-y)*sy)**2+((b-x)*sx)**2
                img=im[y0:y1,x0:x1]
                samples=img[distance<=radius*radius]
                ring=(distance>=(1.2*radius)**2)&(distance<=(1.8*radius)**2)
                bg=img[ring & ~foreground[y0:y1,x0:x1]]
                if len(bg)<64 or len(bg)<.25*np.count_nonzero(ring):
                    reason='FLUORO_LOG_BACKGROUND_SUPPORT'
                elif limit is None or max(int(samples.max()),int(bg.max()))>=limit:
                    reason='FLUORO_OBJECT_OR_BACKGROUND_SATURATION_UNKNOWN'
                elif min(samples.min(),bg.min())<lo or max(samples.max(),bg.max())>hi:
                    reason='FLUORO_OUTSIDE_LINEAR_RANGE'
                else:
                    center=float(np.median(bg))
                    mad=1.4826*float(np.median(np.abs(bg.astype(float)-center)))
                    if mad>0:
                        v=(float(np.median(samples))-center)/mad
                    else:
                        reason='BACKGROUND_MAD_ZERO_OR_UNKNOWN'
            result.append(dict(id=f'{z}:{i+1}',value=v,reason=reason,source=source))
    return result
