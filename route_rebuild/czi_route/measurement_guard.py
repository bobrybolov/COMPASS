"""Registered frozen D95, bbox anchors and directional P10 counting frames."""
from pathlib import Path
import numpy as np
from .analysis_contracts import *

CLASSES=('CENSORED_OR_UNKNOWN','COMPLETE_ANCHOR_OUTSIDE_CORE','GUARD_EXCLUDED','GUARDED')

def register_reference(objects,*,name,role,source_ids,comparative=False):
    require(role in ('TRAIN','CALIBRATION') and source_ids,'GUARD_REFERENCE_ROLE','Guard reference требует TRAIN/calibration, не CHECK.')
    populations={};counts={}
    for target in TARGETS:
        group=[r for r in objects if r['target']==target and r['observed_complete']]
        require(all(r.get('role') not in ('CHECK',) for r in group),'CHECK_FIREWALL','CHECK не определяет guard reference.')
        dims=[r['context']['dimensions_xyz_um'] for r in group];scenes={r['scene_id'] for r in group}
        populations[target]=np.percentile(np.array(dims),95,axis=0,method='linear').tolist() if dims else None
        counts[target]=dict(objects=len(group),scenes=len(scenes),flags=['GUARD_LOW_SUPPORT'] if group and (len(group)<20 or len(scenes)<3) else [])
    return sealed(dict(schema='compass.guard-reference/1',name=name,role=role,source_ids=sorted(source_ids),D95_xyz_um=populations,support=counts,comparative=bool(comparative),quantile='LINEAR_95',fitted_from_CHECK=False,scientific_qualification=False))

def validate_reference(value):
    verify_sealed(value,'compass.guard-reference/1');require(value['role'] in ('TRAIN','CALIBRATION') and value['fitted_from_CHECK'] is False,'CHECK_FIREWALL','Недопустимый guard reference.')
    for target,dims in value['D95_xyz_um'].items():require(target in TARGETS and (dims is None or len(dims)==3 and all(isinstance(x,(int,float)) and np.isfinite(x) and x>0 for x in dims)),'GUARD_REFERENCE','Неверный D95.')
    return value

def bounds(grid,shape):
    p=np.array(grid['spacing_zyx_um']);o=np.array(grid['origin_xyz_um']);z=grid['context_source_z'];c=grid['core_source_z']
    obs_lo=o+np.array([0,0,z[0]*p[0]]);obs_hi=obs_lo+np.array(shape[::-1])*p[::-1]
    core_lo=o+np.array([0,0,c[0]*p[0]]);core_hi=core_lo+np.array([shape[2]*p[2],shape[1]*p[1],len(c)*p[0]])
    return obs_lo,obs_hi,core_lo,core_hi

def frame(grid,shape,margin):
    a,b,c,d=bounds(grid,shape);lo=np.maximum(c,a+margin);hi=np.minimum(d,b-margin)
    return dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),volume_um3=float(np.prod(np.maximum(hi-lo,0))),empty=bool(np.any(hi<=lo)))

def point_inside(point,domain):
    return bool(np.all(np.array(point)>=domain['lower_xyz_um']) and np.all(np.array(point)<domain['upper_xyz_um']))

def evaluate(rows,support,grid,target,reference=None,*,native_pitch_zyx=None,coordinate_error_xyz_um=None):
    reason=None;reference_id=None;flags=[];common=None
    if reference is None:reason='NO_COMPLETE_GUARD_REFERENCE'
    else:
        validate_reference(reference);reference_id=reference['id'];dims=reference['D95_xyz_um'].get(target)
        if dims is None:reason='NO_COMPLETE_GUARD_REFERENCE'
        elif not np.all(support):reason='IRREGULAR_GUARD_EROSION_UNQUALIFIED'
        elif native_pitch_zyx is None or coordinate_error_xyz_um is None:reason='COORDINATE_MARGIN_UNKNOWN'
        else:
            p=np.array(grid['spacing_zyx_um'])[::-1];n=np.array(native_pitch_zyx)[::-1];err=np.array(coordinate_error_xyz_um,float)
            require(n.shape==(3,) and err.shape==(3,) and np.isfinite(n).all() and (n>0).all() and np.isfinite(err).all() and (err>=0).all(),'GUARD_TRANSFORM','Неизвестен допуск координат.')
            epsilon=.5*np.maximum(p,n)+err;margin=.5*np.array(dims)+epsilon;common=frame(grid,support.shape,margin);common.update(epsilon_xyz_um=epsilon.tolist(),margin_xyz_um=margin.tolist());flags=reference['support'][target]['flags']
            if common['empty']:reason='EMPTY_GUARD_DOMAIN'
    counts={k:0 for k in CLASSES}
    for row in rows:
        guard=dict(eligible=None,reason=reason,reference_id=reference_id,frame=None,flags=flags)
        if common:
            dims=np.array(row['context']['dimensions_xyz_um']);m=np.maximum(common['margin_xyz_um'],dims/2+np.array(common['epsilon_xyz_um']));own=frame(grid,support.shape,m)
            anchor=row['context']['anchor_xyz_um'];obslo,obshi,_,_=bounds(grid,support.shape);box=np.array(row['context']['bbox_xyz_edges_um']);epsilon=np.array(common['epsilon_xyz_um'])
            safety=bool(np.all(box[0]>=obslo+epsilon) and np.all(box[1]<=obshi-epsilon))
            eligible=bool(row['observed_complete'] and point_inside(anchor,own) and safety and not own['empty'])
            guard.update(eligible=eligible,frame=own,margin_xyz_um=m.tolist(),reason=None if eligible else reason or 'ANCHOR_OR_SUPPORT_OUTSIDE_INDIVIDUAL_GUARD',distances_to_faces_xyz_um=np.stack([np.array(anchor)-obslo,obshi-np.array(anchor)]).tolist(),coordinate_safety_supported=safety)
        if not row['observed_complete']:category=CLASSES[0]
        elif not row['anchor_in_core']:category=CLASSES[1]
        elif guard['eligible'] is None:category=CLASSES[0]
        elif not guard['eligible']:category=CLASSES[2]
        else:category=CLASSES[3]
        guard['category']=category;counts[category]+=1
        row['guard']=guard;row['primary_full_object_cohort']=guard['eligible'] is True
    # Unknown reference cannot manufacture a four-category numerical partition.
    unknown=sum(r['guard']['eligible'] is None for r in rows)
    require(sum(counts.values())==len(rows),'GUARD_PARTITION','Нарушено разбиение объектов.')
    return dict(schema=SCHEMAS['domain'],reference_id=reference_id,frame=common,state='OBSERVED' if common and not reason else 'UNSUPPORTED',reason=reason,counts=counts,unknown_guard=unknown,N_intersect=len(rows),N_guard=sum(r['guard']['eligible'] is True for r in rows) if common and not common['empty'] else None,V_guard_um3=common['volume_um3'] if common else None,flags=flags)

def reference_from_TRAIN(paths,*,name='Registered TRAIN reference',project_id=None):
    """Read complete, registered volumetric TRAIN GT; never CHECK labels."""
    from .xy_volume_check import reference
    from .analysis_sources import _xy_grid
    from .analysis_geometry import measure
    objects,ids,environments,projects,selected=[],[],set(),set(),set()
    declarations=[]
    for path in paths:
        path=Path(path)
        value=read(path)
        require(value.get('role')=='TRAIN','CHECK_FIREWALL','Guard reference не читает CHECK.')
        pid=value.get('project_id')
        require(pid and (project_id is None or pid==project_id),'GUARD_REFERENCE_PROJECT',
                'Эталон TRAIN относится к другому проекту.')
        key=(pid,value['scene_id'],value['target'])
        require(key not in selected,'GUARD_REFERENCE_REPEAT','Поканальный TRAIN повторён в профиле P10.')
        selected.add(key)
        declarations.append((path,value))
        projects.add(pid)
        environments.add(value['environment_kind'])
    require(len(projects)==len(environments)==1,'GUARD_REFERENCE_PROJECT',
            'Нужны объёмные TRAIN одного проекта и одной среды.')
    for path,value in declarations:
        v,labels,support=reference(path,value)
        rows,_=measure(labels,support,_xy_grid(v['grid']),max_mesh_voxels=0)
        ids.append(file_hash(path))
        for row in rows:
            row.update(target=v['target'],scene_id=v['scene_id'],role='TRAIN')
        objects.extend(rows)
    require(objects,'GUARD_REFERENCE','В подтверждённых TRAIN нет объектов.')
    result=register_reference(objects,name=name,role='TRAIN',source_ids=ids)
    result.update(environment_kind=next(iter(environments)),project_id=next(iter(projects)))
    return sealed(result)
