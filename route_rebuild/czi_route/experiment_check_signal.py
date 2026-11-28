"""Native RAW contributions for one exact CHECK support."""
from math import fsum

import numpy as np

from . import experiment_measurement_math as M
from .analysis_contracts import check_binding, identity, require
from .analysis_dataset_math import number
from .analysis_dataset_units import _adjoint, _native_weights, core_frame
from .analysis_native import NativeReader, Stats, Transfer
from .analysis_native_domains import clipped_transfer
from .analysis_sources import native_binding, readonly_project
from .core import RouteError


UNMASKED = ('RAW_WHOLE','RAW_WHOLE_MEAN','RAW_SUPPORT_VOLUME','RAW_SUPPORT_COVERAGE')
GEOMETRY_ONLY = ('RAW_SUPPORT_VOLUME','RAW_SUPPORT_COVERAGE','RAW_MASK_VOLUME','NET_VOLUME_COVERAGE')


def source(project, records, scene_id, target, expected_sha=None):
    live = readonly_project(project['directory'])
    scene = records.get(('scene',scene_id),{})
    native = native_binding(live,scene_id,target)
    require(native and native.get('file'), 'WAIT_LOCAL_NATIVE_RAW',
            'Подключите исходный CZI этого CHECK.')
    sha = native['file']['sha256']
    require(sha==scene.get('source_sha256') and (expected_sha is None or sha==expected_sha)
            and all(native['scene'][k]==scene.get(k) for k in ('id','selectors','shape_yx','channel_map','source_z','spacing_xyz_um')),
            'CHECK_RAW_ADDRESS','Нативные данные и адрес CHECK расходятся.')
    return native


def geometry(native, core_z):
    """Geometry for mask-free RAW. The observed planes come from the frozen window."""
    require(core_z and set(core_z)<=set(native['source_z']),'CHECK_RAW_ADDRESS',
            'Окно CHECK должно быть подмножеством приобретённых Z.')
    return dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
                context_source_z=core_z,core_source_z=core_z,shape_yx=native['scene']['shape_yx'],
                spacing_zyx_um=native['spacing_zyx_um'],origin_xyz_um=native['origin_xyz_um'])


def project_raw_row(grid, native, scene, target, keys):
    v = float(len(grid['core_source_z'])*np.prod(grid['shape_yx'])*np.prod(grid['spacing_zyx_um']))
    support_key=identity(dict(scene=scene,target=target,grid=grid,raw=native['file']['sha256']))
    return dict(scene_id=scene,target=target,unit_key=support_key,support_key=support_key,domain_id=support_key,
                V=v,Vm=None,N_anchor=None,N_intersect=None,N_P10=None,eligible_IDs=0,raw_IDs=0,net_IDs=0,
                Jw=None,Jm=None,Jc=None,Jn=None,Vn=None,V_RAW=None,Vm_RAW=None,Vc_RAW=None,
                state='OBSERVED',reason=None,raw_reason=None,frame=None,**keys)


def _stats_values(stats, vv, unit):
    result = stats.result(vv,unit)
    return dict(J=result['J_raw'],V=result['V_um3'],minimum=result['minimum'],maximum=result['maximum'],
                digital_endpoint=result['digital_endpoint_fraction'])


def _backgrounds(transfer, grid, labels, support, records, union, needed, boundary):
    from .measurement_background import measure_background

    result = {}
    for row in records:
        if row['id'] not in needed:
            continue
        try:
            result[row['id']] = measure_background(labels,support,grid,row,transfer.reader,transfer,union,boundary=boundary)
        except RouteError as error:
            if error.code in ('CANCELLED','D08_CANCELLED'):
                raise
            result[row['id']] = dict(state='UNSUPPORTED',reason=error.code,median=None)
    return result


def observed(native, grid, support, labels, row, records, metric, *, union=None, boundary=lambda:None):
    """Integrate unchanged ADC values using clipped voxel intersections."""
    need_objects = metric in ('OBJECT_RAW_MEDIAN','CLUSTER_SHARE') or metric.startswith('NET_')
    has_mask = labels is not None and metric not in UNMASKED
    per_id, trace = {}, []
    total = Stats(dense=True)
    mask = Stats(dense=True) if has_mask else None
    complement = Stats(dense=True) if has_mask else None
    with NativeReader(native) as reader:
        source_grid = Transfer(grid,support.shape,reader)
        frame = row['frame'] or core_frame(grid,support.shape)
        exact = clipped_transfer(source_grid,frame)
        expected = set(grid['core_source_z'])
        if need_objects and has_mask:
            per_id = {i:[0.,0.] for i in row['intersect_ids']}
        ids = sorted(per_id)
        for i,z in enumerate(grid['context_source_z']):
            boundary()
            if z not in expected or z not in reader.source_z:
                continue
            raw = reader.plane(z)
            active = support[i]
            weights = _native_weights(exact,frame,active,z)
            total.add(raw,weights,z)
            transfer_mask = None
            if has_mask:
                foreground = active & (labels[i]!=0)
                transfer_mask = _native_weights(exact,frame,foreground,z)
                mask.add(raw,transfer_mask,z)
                complement.add(raw,np.maximum(0.,weights-transfer_mask),z)
            if ids:
                # Adjoint of the same clipped overlap weights apportions each
                # native pixel's signal and measure to the exact original ID.
                indices = np.searchsorted(ids,labels[i])
                matches = indices<len(ids)
                matches &= np.asarray(ids,dtype=np.uint32)[np.minimum(indices,len(ids)-1)]==labels[i]
                matches &= active
                j = _adjoint(exact,raw,frame,z)*reader.voxel_volume
                v = _adjoint(exact,np.ones_like(raw),frame,z)*reader.voxel_volume
                a = np.bincount(indices[matches],weights=j[matches],minlength=len(ids))
                b = np.bincount(indices[matches],weights=v[matches],minlength=len(ids))
                for key,x,y in zip(ids,a,b,strict=True):
                    per_id[key][0] += float(x)
                    per_id[key][1] += float(y)
            trace.append(dict(z=z,V_um3=float(weights.sum()*reader.voxel_volume),
                              J_raw=float((weights*raw).sum()*reader.voxel_volume)))
        a = _stats_values(total,reader.voxel_volume,reader.unit)
        if not a['V']:
            return dict(row,raw_reason='WAIT_NATIVE_RAW_COVERAGE'),dict(fields=trace,objects=[])
        b = _stats_values(mask,reader.voxel_volume,reader.unit) if mask is not None else None
        c = _stats_values(complement,reader.voxel_volume,reader.unit) if complement is not None else None
        backgrounds = _backgrounds(source_grid,grid,labels,support,records,union,ids,boundary) if metric.startswith('NET_') else {}
        objects = []
        for key,(j,v) in per_id.items():
            bg = backgrounds.get(key)
            net = j-bg['median']*v if bg and bg['state']=='OBSERVED' and v>0 else None
            objects.append(dict(id=key,J_raw=j if v>0 else None,V_RAW_um3=v,J_net=net,background=bg))
        net = [obj for obj in objects if obj['J_net'] is not None]
        limit=row.get('detector_limit_adu')
        levels,mass=total.values()
        saturation=float(mass[levels>=limit].sum()/mass.sum()) if number(limit) else None
        row = dict(row,Jw=a['J'],V_RAW=a['V'],raw_range_ADU=[a['minimum'],a['maximum']],
                   detector_saturation_fraction=saturation,
                   digital_endpoint_fraction=a['digital_endpoint'],native_support_id=identity(dict(
                       file=native['file']['sha256'],grid=grid,domain=row['domain_id'],trace=trace)),
                   raw_reason=None if M.close(row['V'],a['V']) else 'PARTIAL_RAW_COVERAGE',
                   raw_IDs=sum(o['V_RAW_um3']>0 for o in objects),net_IDs=len(net))
        if b is not None:
            row.update(Jm=b['J'],Jc=c['J'],Vm_RAW=b['V'],Vc_RAW=c['V'])
            if metric.startswith('NET_'):
                row.update(Jn=fsum(o['J_net'] for o in net) if net or not b['V'] else None,
                           Vn=fsum(o['V_RAW_um3'] for o in net))
        check_binding(native['file'])
        return row,dict(file_sha256=native['file']['sha256'],source_z=sorted(reader.source_z),
                        fields=trace, objects=objects, native_unit=reader.unit,
                        saturation_fraction=saturation,saturation_reason=None if saturation is not None else 'DETECTOR_LIMIT_UNKNOWN',
                        digital_endpoint_fraction=a['digital_endpoint'])


def _scoped_scale(row, inventory, calibration, depth, metric):
    from . import experiment_fluorometry as F, experiment_fluorometry_protocol as P

    direct=calibration['direct']
    if inventory is None or not inventory.get('configuration_key'):
        return None,'FLUORO_ACQUISITION_EVIDENCE_REQUIRED'
    if direct['target']!=row['target'] or direct['environment']!=inventory['environment']:
        return None,'FLUORO_COMMON_SCALE_REQUIRED'
    if direct['domain']!=P.CORE or direct['background'] is not None:
        return None,'FLUORO_PROFILE_DOMAIN_MISMATCH'
    if not M.close(direct['eligible_depth_um'],depth):
        return None,'FLUORO_DEPTH_MISMATCH'
    choices=[]
    if any(P.matches(inventory,scope) for scope in direct['scopes']):
        choices.append((direct['id'],dict(a=1.,b=0.),direct['scopes'],[0.,65535.],1.,1.))
    for item in calibration['bridges']:
        plan=item['plan']
        if any(P.matches(inventory,scope) for scope in plan['scopes']):
            choices.append((item['id'],item['fit'],plan['scopes'],item['fit']['range_adu'],
                            plan['maximum_saturation_fraction'],plan['minimum_coverage']))
    if len(choices)!=1:
        return None,'FLUORO_AMBIGUOUS_PROFILE' if choices else 'FLUORO_MODE_SESSION_OR_BATCH_OUT_OF_SCOPE'
    ref,scale,scopes,limits,cap,minimum=choices[0]
    evidence=dict(V_raw=row.get('V_RAW'),V_expected=row['V'],range_adu=row.get('raw_range_ADU'),
                  saturation=row.get('detector_saturation_fraction'),digital_endpoint=row.get('digital_endpoint_fraction'))
    reason=F._scope(inventory,scopes,evidence,limits,cap,minimum)
    if not reason and metric=='RAW_MASK_SIGNAL_FRACTION' and scale['b']!=0:
        reason='RAW_FRACTION_ZERO_NOT_QUALIFIED'
    return (None,reason) if reason else (dict(scale,reference=ref),None)


def convert(row, details, calibration, metric, *, inventory=None, depth=None):
    """Apply the admitted affine to every signal on the original support."""
    if not calibration:
        return row, details, None
    if calibration.get('direct'):
        scale,reason=_scoped_scale(row,inventory,calibration,depth,metric)
        converted=M.apply_affine(row,scale) if scale else None
    else:
        scale_candidates=M.calibration_index(calibration)
        converted,reason=M.calibrate_row(row,scale_candidates,metric)
        scale=scale_candidates.get((row['target'],row['family']))
    if reason:
        return row, details, reason
    objects=[{**o,'J_raw_native':o['J_raw'],'J_net_native':o['J_net'],
              'J_raw':scale['a']*o['J_raw']+scale['b']*o['V_RAW_um3'] if number(o['J_raw']) else None,
              'J_net':scale['a']*o['J_net'] if number(o['J_net']) else None} for o in details['objects']]
    native={k:row.get(k) for k in ('Jw','Jm','Jc','Jn','V_RAW','Vm_RAW','Vc_RAW','Vn')}
    return converted,dict(details,objects=objects,native_integrals=native,raw_scale_id=calibration['id'],
                          scale_source=scale.get('reference'),scale_affine=[scale['a'],scale['b']],
                          scale_unit=calibration['scale_unit']),None
