"""Registered FOV geometry and explicit disjoint counting partitions, in um."""
from itertools import combinations,product
import numpy as np
from scipy.spatial import ConvexHull,QhullError
from .analysis_contracts import *
from .analysis_domains import core_domain
from .analysis_registration import map_point


def _box(unit,frame,registration,*,expanded=False):
    map_point(frame['lower_xyz_um'],unit,registration)
    entry=registration['scenes'][unit['scene_id']];M=np.asarray(entry['matrix_4x4'],float);R=M[:3,:3];t=M[:3,3];lo=np.asarray(frame['lower_xyz_um'],float);hi=np.asarray(frame['upper_xyz_um'],float)
    require(np.isfinite(lo).all() and np.isfinite(hi).all() and (hi>lo).all(),'ANALYSIS_PARTITION','Нужна непустая физическая область.')
    uncertainty=entry.get('uncertainty_um')
    if expanded:
        require(type(uncertainty) in (int,float) and np.isfinite(uncertainty) and uncertainty>=0,'ANALYSIS_PARTITION_UNCERTAINTY','Укажите зарегистрированный координатный допуск.');lo=lo-uncertainty;hi=hi+uncertainty
    corners=np.array(list(product(*zip(lo,hi))))@R.T+t
    A=np.r_[R.T,-R.T];b=np.r_[hi+R.T@t,-lo-R.T@t]
    return dict(A=A,b=b,lower=corners.min(0),upper=corners.max(0),volume=float(np.prod(hi-lo)))


def overlap_volume(a,b):
    """Intersection of two rigid cuboids via their twelve face halfspaces."""
    low=np.maximum(a['lower'],b['lower']);high=np.minimum(a['upper'],b['upper'])
    if np.any(high<=low):return 0.
    origin=(low+high)*.5;A=np.r_[a['A'],b['A']];rhs=np.r_[a['b'],b['b']]-A@origin;points=[];tol=1e-8
    for indices in combinations(range(len(A)),3):
        matrix=A[list(indices)]
        if abs(np.linalg.det(matrix))<1e-12:continue
        v=np.linalg.solve(matrix,rhs[list(indices)])
        if np.all(A@v<=rhs+tol):points.append(v)
    if len(points)<4:return 0.
    vertices=np.unique(np.round(points,9),axis=0)
    if len(vertices)<4:return 0.
    if np.linalg.matrix_rank(vertices-vertices[0],tol=1e-9)<3:return 0.
    try:return float(ConvexHull(vertices).volume)
    except QhullError as error:raise RouteError('ANALYSIS_FIELD_INTERSECTION_UNRESOLVED','Нельзя подтвердить неперекрытие полей: вычислительная геометрия не разрешена.') from error


def _representatives(units):
    result={}
    for u in sorted(units,key=lambda u:(u['scene_id'],u['target']!='488_soma')):
        if u.get('grid'):result.setdefault(u['scene_id'],u)
    return result


def partition_frame(unit,profile):
    if not profile:return None,'REGISTERED_COUNTING_PARTITION_MISSING'
    verify_sealed(profile,'compass.analysis-counting-partition/1');require(profile.get('project_id')==unit['project_id'] and profile.get('authority') and profile.get('source_hashes'),'ANALYSIS_PARTITION','Нужен зарегистрированный partition текущего проекта.')
    entry=profile.get('scenes',{}).get(unit['scene_id'])
    if not entry:return None,'PARTITION_SCENE_MISSING'
    if entry.get('grid_sha256')!=identity(unit['grid']):return None,'PARTITION_GRID_MISMATCH'
    frame=entry.get('frame');require(frame and len(frame['lower_xyz_um'])==len(frame['upper_xyz_um'])==3,'ANALYSIS_PARTITION','Неверная рамка partition.');roi=core_domain(unit['grid'],(len(unit['grid']['context_source_z']),*unit['grid']['shape_yx']));lo=np.array(frame['lower_xyz_um']);hi=np.array(frame['upper_xyz_um'])
    require(np.isfinite(lo).all() and np.isfinite(hi).all() and (lo>=np.array(roi['lower_xyz_um'])-1e-8).all() and (hi<=np.array(roi['upper_xyz_um'])+1e-8).all() and (hi>lo).all(),'ANALYSIS_PARTITION','Counting partition выходит за acquired core.')
    return dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),volume_um3=float(np.prod(hi-lo)),empty=False),None


def validate_partition(units,profiles,boundary=lambda:None):
    partition=profiles.get('counting_partition');registration=profiles.get('anatomical_registration')
    if not partition:return dict(state='MISSING',reason='REGISTERED_COUNTING_PARTITION_MISSING')
    if not registration:return dict(state='UNSUPPORTED',reason='REGISTERED_FIELD_GEOMETRY_REQUIRED')
    expected={u['scene_id'] for u in units};representatives=_representatives(units)
    if set(representatives)!=expected:return dict(state='MISSING',reason='PARTITION_EXPECTED_GRID_NOT_RECEIVED',expected=len(expected),numeric=len(representatives))
    boxes={};nominal=0.
    try:
        for scene,u in representatives.items():
            boundary();frame,reason=partition_frame(u,partition)
            if reason:return dict(state='UNSUPPORTED',reason=reason)
            boxes[scene]=_box(u,frame,registration,expanded=True);nominal+=frame['volume_um3']
        for a,b in combinations(sorted(boxes),2):
            boundary();volume=overlap_volume(boxes[a],boxes[b])
            if volume>1e-7:return dict(state='UNSUPPORTED',reason='COUNTING_PARTITION_OVERLAPS_WITH_COORDINATE_UNCERTAINTY',scenes=[a,b],overlap_upper_bound_um3=volume)
    except RouteError as error:return dict(state='UNSUPPORTED',reason=error.code)
    return dict(state='OBSERVED',reason=None,profile_id=partition['id'],registration_id=registration['id'],scenes=sorted(boxes),declared_disjoint_volume_um3=nominal,scope='REGISTERED_DISJOINT_DETECTION_ANCHORS_NOT_WHOLE_ORGAN_OR_CELL_IDENTITY',tolerance_volume_um3=1e-7)


def inventory(plan,cohort,boundary=lambda:None):
    registration=plan['profiles'].get('anatomical_registration');rows=[];pairs=[]
    for group in sorted({u['analysis_group'] for u in plan['units']}):
        units=[u for u in plan['units'] if u['analysis_group']==group and u['scene_id'] in cohort['included_scenes']];boxes={}
        for scene,u in _representatives(units).items():
            row=dict(scene_id=scene,analysis_group=group,grid_sha256=identity(u['grid']),state='MISSING',reason='REGISTERED_FIELD_GEOMETRY_REQUIRED')
            if registration:
                try:
                    frame=core_domain(u['grid'],(len(u['grid']['context_source_z']),*u['grid']['shape_yx']));box=_box(u,frame,registration);mapped=map_point(frame['lower_xyz_um'],u,registration);boxes[scene]=box;row.update(state='OBSERVED',reason=None,anatomy=mapped['anatomy'],side=mapped['side'],local_frame=frame,global_bounds_xyz_um=[box['lower'].tolist(),box['upper'].tolist()],volume_um3=frame['volume_um3'])
                except RouteError as error:row.update(state='UNSUPPORTED',reason=error.code)
            rows.append(row)
        for a,b in combinations(sorted(boxes),2):
            boundary();volume=overlap_volume(boxes[a],boxes[b]);pairs.append(dict(analysis_group=group,scene_a=a,scene_b=b,overlap_um3=volume,state='OBSERVED',scope='NOMINAL_REGISTERED_CORE_BOXES_NOT_TISSUE_UNION'))
    return dict(state='OBSERVED' if rows and all(r['state']=='OBSERVED' for r in rows) else 'PARTIAL' if any(r['state']=='OBSERVED' for r in rows) else 'MISSING',rows=rows,pairs=pairs,overlapping_pairs=sum(r['overlap_um3']>1e-7 for r in pairs),partition=validate_partition([u for u in plan['units'] if u['scene_id'] in cohort['included_scenes']],plan['profiles'],boundary),unique_cell_total=None,unique_total_reason='FIELD_OBJECT_IDENTITIES_NOT_ESTABLISHED',biological_n=1)
