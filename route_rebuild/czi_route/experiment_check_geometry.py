"""Physical, morphological and spatial CHECK contributions on registered grids."""
from dataclasses import replace
from math import fsum, prod

import numpy as np

from . import analysis_field_geometry as F, experiment_check_density as D
from .analysis_contracts import identity, require
from .analysis_dataset_math import axial_representation, number
from .experiment_measurement_registry import DONOR
from .core import TARGETS


COMPLETE = 'COMPLETE_IDS'
PROFILES = ('ALL_IDS', COMPLETE)
COUNTS = ('N_anchor', 'N_intersect', 'N_P10')
GEOMETRIC = ('V','N','DENSITY','MASK_V','MASK_FRACTION')
Z_METRICS = ('Z_N','Z_O','Z_E','Z_ER','Z_DELTA_PP')
SPATIAL = ('NN_MEDIAN','SPATIAL_K','SPATIAL_g','SPATIAL_F')
FEATURES = ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3')


def channel(root, project, records, source, scene_id, *, volume=True):
    """Resolve the same frozen GT and native geometry as the M07c viewer."""
    address = D._field_grid(source,records,scene_id,volume=volume)
    draft = D._draft(project,source,records)
    _,labels,support = D._reference_arrays(root,source,draft=draft,volume=volume)
    require(labels is not None,'WAIT_GT','Нет подтверждённой GT CHECK.')
    geometry = source['geometry']
    grid = D._acquired_grid(geometry)
    unit = dict(project_id=project['project_id'], scene_id=scene_id,
                target=source['target'], unit_key=source['id'],
                generation_id=source['data']['sha256'], variant='MANUAL_CHECK_GT',grid=grid,
                source_file_id=address['source_sha256'] or source['native_identity'],
                native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
                            spacing_zyx_um=address['native_spacing_zyx_um'],coordinate_error_xyz_um=[0.,0.,0.]))
    pin = dict(**address, identity=source['id'], project_id=project['project_id'],
               scene_id=scene_id,role='CHECK',target=source['target'],environment=source['environment'],
               data_sha256=source['data']['sha256'],GT_sha256=source['provenance'].get('GT_sha256'),
               W_sha256=source['provenance'].get('W_sha256'),
               preparation_sha256=source['provenance'].get('preparation_sha256'),grid=grid,
               native_region=source['native_identity'],
               authority_sha256=(source.get('catalog_evidence') or {}).get('sha256'))
    return F.Channel(unit,support.astype(bool,copy=False),labels), pin


def inside_frame(prepared, targets, support):
    if support=='CORE':
        return None
    frames = [prepared.guards[t]['frame'] for t in targets]
    reason = next((prepared.guards[t]['reason'] for t in targets if not prepared.guards[t]['frame']),None)
    require(all(frames), reason or 'WAIT_COMMON_P10','Нужна применимая общая рамка P10.')
    return common_frame(frames)


def common_frame(frames):
    """Intersection of known calibrated counting rectangles, preserving the leading frame metadata."""
    lo = np.max([f['lower_xyz_um'] for f in frames],axis=0)
    hi = np.min([f['upper_xyz_um'] for f in frames],axis=0)
    return {**frames[0], 'lower_xyz_um':lo.tolist(), 'upper_xyz_um':hi.tolist(),
            'empty':bool(np.any(hi<=lo)), 'volume_um3':prod(np.maximum(hi-lo,0).tolist())}


def shape_rows(prepared, t, included, boundary):
    from .analysis_geometry import measure

    c = prepared.channels[t]
    boundary()
    rows,_ = measure(c.labels,c.observed,c.grid,max_mesh_voxels=0)
    hashes = {o['id']:o['object_key'] for o in prepared.records[t]}
    return [dict(r,object_key=hashes[r['id']]) for r in rows if r['id'] in included]


def _record(measured, target, zone, frame, scene):
    row = F.addressed_row(measured,target)
    value = row['values'][zone]
    return dict(scene_id=scene,target=target,unit_key=measured.channels[target].unit['unit_key'],
                support_key=row['id'],domain_id=row['id'],V=value['V_um3'],Vm=value['Vm_um3'],
                N_anchor=value['N_anchor'],N_intersect=value['N_intersect'],N_P10=value['N_P10'],
                eligible_IDs=value['N_intersect'],raw_IDs=0,net_IDs=0,
                state=value['state'],reason=value['reason'],raw_reason='WAIT_REGISTERED_NATIVE_RAW',
                Jw=None,Jm=None,Jc=None,Jn=None,Vn=None,V_RAW=None,Vm_RAW=None,Vc_RAW=None,
                frame=frame,count_frame=row['guard']['frame'],
                intersect_ids=value['intersect_ids'],anchor_ids=value['anchor_ids'],p10_ids=value['p10_ids'])


def _ids(row, q):
    return set(row[dict(N_anchor='anchor_ids',N_intersect='intersect_ids',N_P10='p10_ids')[q['count_rule']]] or [])


def _donor(row):
    return dict(target=row['target'], donor=row['donor'], support=row['observed'], reference=row['id'],
                anchors=row['anchors'], values=row['values'])


def measure(channels, pins, reference, q, *, boundary=lambda:None):
    """Measure the requested scope, including shared P10 when two channels contribute."""
    target = q['channels'][0]
    channel_scope = {t:channels[t] for t in q['channels']}
    prepared = F.prepare(channel_scope,reference)
    require(prepared.registered and prepared.edges is not None,
            'PHYSICAL_FRAME_MISMATCH','Каналы не привязаны к одной наблюдаемой области.')
    # The donor domain is the intersection of the target's frame and
    # the donor's foreground on the jointly observed support.
    frame_targets = [target] if q['metric'] in DONOR else q['channels']
    frame = inside_frame(prepared,frame_targets,q['support'])
    if frame:
        common = {t:{**old,'frame':frame} for t,old in prepared.guards.items()}
        prepared = replace(prepared,guards=common)
    if q['filter']==COMPLETE:
        for t,c in channel_scope.items():
            c.excluded[COMPLETE] = [r['id'] for r in prepared.records[t] if not r['observed_complete']]
    zone = 'INNER' if frame else 'WHOLE'
    scene = pins[target]['scene_id']
    measured = F.measure_prepared(prepared,binding=dict(role='CHECK',
        geometry='ACQUIRED_RECTILINEAR_VOXEL_INTERSECTION/1',scene_id=scene,
        snapshot_id=identity({t:pins[t] for t in channel_scope})),
        target_profile=q['filter'],donor_profile=q['filter'],include_target_rows=True)
    rows = [_record(measured,t,zone,frame,scene) for t in q['channels']]
    require(all(number(r['V']) and r['V']>0 for r in rows),
            'CHECK_EMPTY_SUPPORT','Физический объём выбранной опоры равен нулю.')
    row = rows[0]
    out = dict(rows=rows,p10_id=reference['id'] if reference and (frame or q['metric'] in Z_METRICS) else None)
    if len(rows)==2:
        out['intersection']=F.foreground_intersection(prepared,measured.masks['target'],frame,boundary)
        out['donors']=[_donor(r) for r in measured.result['rows'] if r['donor']]
    metric = q['metric']
    if metric in Z_METRICS and metric!='Z_N':
        out['axial'] = axial(channel_scope[target],prepared.records[target],row,reference,q)
    if metric in SPATIAL:
        out['spatial'] = spatial(channel_scope[target],prepared.records[target],row,q,boundary)
    return out, measured, prepared


def axial(c, objects, row, reference, q):
    """The reference margin and observed columns are fixed before seeing CHECK."""
    require(reference is not None and c.unit['target'] in reference['D95_xyz_um'],
            'WAIT_COMMON_P10','Для Z-представимости требуется закреплённый отступ.')
    g = c.grid
    if row['count_frame']:
        margin = row['count_frame']['margin_xyz_um'][2]
    else:
        native = c.unit['native']
        margin = (reference['D95_xyz_um'][c.unit['target']][2]+max(
            g['spacing_zyx_um'][0],native['spacing_zyx_um'][0]))/2+native['coordinate_error_xyz_um'][2]
    selected = set(row['anchor_ids'])
    records = []
    for o in objects:
        if o['id'] not in selected:
            continue
        point = o['context']['anchor_xyz_um']
        idx = F.anchor_index(g,point)
        require(idx is not None,'Z_INTERVALS_OR_MARGIN_UNAVAILABLE','Якорь вне приобретённых Z.')
        _,y,x = idx
        z = [s for i,s in enumerate(g['context_source_z']) if s in g['core_source_z'] and c.observed[i,y,x]]
        rec = axial_representation(point[2],z,margin,g['spacing_zyx_um'][0],g['origin_xyz_um'][2])
        require(rec['O'] in (0,1) and number(rec['E']) and 0<=rec['E']<=1,
                'Z_INTERVALS_OR_MARGIN_UNAVAILABLE','У объекта отсутствует проверяемый интервал наблюдения.')
        records.append(dict(id=o['id'], anchor_z_um=point[2], **rec))
    return dict(margin_um=margin, acquired_z=g['core_source_z'],points=records,
                definition='CONDITIONAL_UNIFORM_ANCHOR_IN_ACQUIRED_SOURCE_Z_INTERVALS')


def spatial(c, objects, row, q, boundary):
    from .analysis_dataset_units import core_frame
    from .analysis_spatial_geometry import Window
    from .analysis_spatial_kernels import empty_space, neighbours, pair_statistics

    g = c.grid
    frame = row['frame'] or core_frame(g,c.labels.shape)
    valid = c.observed.copy()
    for i,z in enumerate(g['context_source_z']):
        if z not in g['core_source_z']:
            valid[i] = False
    window = Window.from_grid(valid,g,frame)
    keep = set(row['anchor_ids'])
    population = [o for o in objects if o['id'] in keep]
    points = np.array([o['context']['anchor_xyz_um'] for o in population],float).reshape(-1,3)
    ids = [o['object_key'] for o in population]
    require(window.contains(points).all(),'SPATIAL_POINT_OUTSIDE','Якорь вне наблюдаемой опоры.')
    r = q['radius_um']
    radii = [r/4,r/2,r]
    value = dict(count=len(population), volume_um3=window.volume,edge_rule='TRANSLATION_K_G;BORDER_F_NN',
                 radii_um=radii,division_rule='IDENTICAL_ACQUIRED_CALIBRATED_SUPPORT')
    if q['metric']=='NN_MEDIAN':
        hits = neighbours(points,points,ids,ids,window,[],same=True,boundary=boundary)
        usable = np.isfinite(hits['distance']) & (hits['distance']<=hits['clearance'])
        return dict(value,distance_um=hits['distance'][usable].tolist(),edge_limited=int((~usable).sum()))
    if q['metric']=='SPATIAL_F':
        seed = int(identity(dict(unit=row['unit_key'],ids=sorted(ids),radii=radii))[:8],16)
        result = empty_space(points,window,radii,seed,minimum_power=14,maximum_power=16,boundary=boundary)
        require(result['state']=='OBSERVED','INSUFFICIENT_ACCURACY','Недостаточная точность поправки на край.')
        curves = [dict(r_um=r,numerator=float(n)*window.volume/result['probes'],
                       denominator=float(d)*window.volume/result['probes'])
                  for r,n,d in zip(radii,result['numerator'],result['denominator'],strict=True)]
        return dict(value,points=curves,probes=result['probes'])
    result = pair_statistics(points,ids,window,radii,boundary=boundary)
    stat = 'K' if q['metric']=='SPATIAL_K' else 'g'
    curves = [dict(r_um=r,numerator=float(v)*window.volume if np.isfinite(v) else None,denominator=window.volume)
              for r,v in zip(radii,result[stat],strict=True)]
    return dict(value,points=curves,reason=result.get('reason'))
