"""Physical search and review of repeated CZI acquisitions, prior to M06b."""
from collections import defaultdict
from itertools import combinations, product
import math

import numpy as np

from .analysis_contracts import identity, require, sealed, verify_sealed

REGISTRATION = 'compass.raw-repeat-registration/1'
EPSILON_UM = 1e-8


def number(value):
    try:
        out = float(value) if not isinstance(value, bool) else math.nan
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def geometry(row, header):
    """The stage XY unit and frame must be established by instrument evidence."""
    fields = row['settings']
    value = lambda key: fields[key]['value']
    xy = [number(value(k)) for k in ('stage_x','stage_y')]
    origin_z = number(value('stage_z'))
    direction = number(value('stage_z_direction'))
    angle = number(value('stage_rotation'))
    if angle is None and header and list(map(number,header['raw_positions'].get('RoiRotation',[]))) == [0.]:
        angle = 0.
    section, frame = value('section_id'), value('stage_frame')
    status = dict(section_id=section, frame=frame, center_xy_um=xy if None not in xy else None,
                  rotation_deg=angle, footprint=None, source_z_edges_um={}, reason=None)
    if not section:
        return dict(status, reason='SECTION_ID_UNKNOWN')
    if not frame or None in xy or angle is None or origin_z is None or direction not in (-1,1):
        return dict(status, reason='STAGE_FRAME_OR_POSE_UNKNOWN')
    if not header or not row['geometry_verified'] or not header['positions_grid_verified']:
        return dict(status, reason='CZI_POSITION_GRID_UNVERIFIED')
    span = np.asarray(header['spacing_xyz_um'],float)
    pitch = span[2]
    focus = [number(v) for v in header['focus']]
    if len(focus) != len(row['native']['source_z']) or None in focus:
        return dict(status, reason='FOCUS_POSITIONS_UNKNOWN')
    source = np.array(row['native']['source_z'])
    # The recorded focus is evidence of a regular encoder sequence. Its absolute
    # zero and sign are taken from the registered physical frame, with units.
    if len(focus) > 1 and not np.allclose(np.abs(np.diff(focus)),np.diff(source)*pitch,rtol=1e-6,atol=1e-5):
        return dict(status, reason='FOCUS_SCALE_UNVERIFIED')
    selected = row['core_z']
    if not selected:
        return dict(status, reason='COMPARABLE_DEPTH_UNKNOWN')
    centers = origin_z+direction*(source-source[0])*pitch
    z = {str(i): [p-pitch/2, p+pitch/2] for i,p in zip(source,centers) if i in selected}
    if {int(i) for i in z} != set(selected):
        return dict(status, reason='MEASURED_DEPTH_NOT_AVAILABLE')
    w,h = np.asarray(header['shape_yx'][::-1])*span[:2]
    status.update(footprint=rectangle(xy, [float(w),float(h)],angle), extent_xy_um=[float(w),float(h)], source_z_edges_um=z)
    return status


def rectangle(center, extent, angle, margin=0.):
    x,y = [v/2-margin for v in extent]
    if x<=0 or y<=0:
        return []
    radians = math.radians(angle)
    c,s = math.cos(radians),math.sin(radians)
    cx,cy = center
    return [[cx+c*a-s*b,cy+s*a+c*b] for a,b in [(-x,-y),(x,-y),(x,y),(-x,y)]]


def _cross(a,b,c):
    return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])


def intersect(poly, clip):
    """Clip CCW XY convex polygons. Empty/edge contact has zero area."""
    if not poly or not clip:
        return []
    out = list(poly)
    for a,b in zip(clip,clip[1:]+clip[:1]):
        incoming, out = out, []
        if not incoming:
            break
        p = incoming[-1]
        vp = _cross(a,b,p)
        for q in incoming:
            vq = _cross(a,b,q)
            if (vq >= 0) != (vp >= 0):
                t = vp/(vp-vq)
                out.append([p[i]+t*(q[i]-p[i]) for i in range(2)])
            if vq >= 0:
                out.append(q)
            p,vp = q,vq
    return out


def area(poly):
    if len(poly)<3:
        return 0.
    return abs(math.fsum(_cross(poly[0],a,b) for a,b in zip(poly[1:],poly[2:])))/2


def shared_planes(left,right, shift_z=0.):
    rows = []
    for a,(a0,a1) in left['source_z_edges_um'].items():
        for b,(b0,b1) in right['source_z_edges_um'].items():
            z0,z1 = max(a0,b0+shift_z),min(a1,b1+shift_z)
            if z1-z0>EPSILON_UM:
                rows.append(dict(Z_um=[z0,z1],left_z=int(a),right_z=int(b)))
    return sorted(rows,key=lambda r:(r['Z_um'],r['left_z'],r['right_z']))


def _interval_length(rows):
    return math.fsum(r['Z_um'][1]-r['Z_um'][0] for r in rows)


def search(rows):
    groups = defaultdict(list)
    lost = defaultdict(int)
    for row in rows:
        g = row['physical']
        start,end=(row['settings'][k]['value'] for k in ('time_start','time_end'))
        reason=g['reason'] or ('CHANNEL_SEMANTICS_UNVERIFIED' if not row['channel_verified'] else
                               'ACQUISITION_TIME_UNKNOWN' if not row['timing_verified'] or not start or not end
                               or end<start else None)
        if reason:
            lost[reason] += 1
        else:
            groups[(row['environment'],row['biological_unit_id'],g['section_id'],g['frame'],row['target'])].append(row)
    found = []
    for scope, pack in sorted(groups.items()):
        for a,b in combinations(sorted(pack,key=lambda row:row['id']),2):
            first,second=sorted((a,b),key=lambda r:r['settings']['time_start']['value'])
            if (a['native_address']==b['native_address'] or
                    first['settings']['time_end']['value']>=second['settings']['time_start']['value']):
                continue
            left,right = a['physical'],b['physical']
            polygon = intersect(left['footprint'],right['footprint'])
            planes = shared_planes(left,right)
            v = area(polygon)*_interval_length(planes)
            if v<=EPSILON_UM:
                continue
            opt_a,opt_b = (x['settings']['optical_section']['value'] for x in (a,b))
            optical = 'OPTICAL_SECTION_UNKNOWN' if not opt_a or not opt_b else (
                'COMPATIBLE' if opt_a==opt_b else 'OPTICAL_SECTION_MISMATCH')
            key = identity(dict(scope=scope,left=a['native_address'],right=b['native_address'],
                                physical=[left,right],optical=[opt_a,opt_b],modes=[a['mode_key'],b['mode_key']],
                                times=[[r['settings'][k]['value'] for k in ('time_start','time_end')] for r in (a,b)]))
            found.append(dict(id=key,left=a['id'],right=b['id'],scope=list(scope),state='CANDIDATE',
                              native_addresses=[a['native_address'],b['native_address']],
                              footprint=polygon,planes=planes,V_overlap_um3=v, optical=optical,
                              qualifying_pair=False, V_eligible_um3=None))
    return dict(state='CANDIDATES_FOUND' if found else 'SEARCH_INCOMPLETE' if lost else 'NO_CANDIDATES',
                searched_rows=sum(map(len,groups.values())), excluded_rows=dict(sorted(lost.items())), pairs=found)


def _points(value):
    require(isinstance(value,list) and 0<len(value)<=128 and all(isinstance(p,list) and len(p)==3
            and all(type(x) in (int,float) and number(x) is not None for x in p) for p in value), 'RAW_REPEAT_POINTS',
            'Нужны согласованные физические XYZ в мкм.')
    return np.asarray(value,dtype=float)


def _inside(points, geometry):
    poly=geometry['footprint']
    z=list(geometry['source_z_edges_um'].values())
    return all(all(_cross(a,b,p)>=-EPSILON_UM for a,b in zip(poly,poly[1:]+poly[:1]))
               and any(lo-EPSILON_UM<=p[2]<=hi+EPSILON_UM for lo,hi in z) for p in points)


def _permitted_volume(poly, z_rows, boxes):
    """Integrate the exact convex overlap minus the union of excluded boxes."""
    if not boxes:
        return area(poly)*_interval_length(z_rows)
    x,y = zip(*poly) if poly else ([0.],[0.])
    x0,x1,y0,y1 = min(x),max(x),min(y),max(y)
    parts_x=sorted({x0,x1,*[v for b in boxes for v in (b[0],b[3]) if x0<v<x1]})
    parts_y=sorted({y0,y1,*[v for b in boxes for v in (b[1],b[4]) if y0<v<y1]})
    sums = []
    for plane in z_rows:
        z0,z1 = plane['Z_um']
        parts_z=sorted({z0,z1,*[v for b in boxes for v in (b[2],b[5]) if z0<v<z1]})
        for (xlo,xhi),(ylo,yhi) in product(zip(parts_x,parts_x[1:]),zip(parts_y,parts_y[1:])):
            v_area = area(intersect(poly,[[xlo,ylo],[xhi,ylo],[xhi,yhi],[xlo,yhi]]))
            if not v_area:
                continue
            mx,my=(xlo+xhi)/2,(ylo+yhi)/2
            for zlo,zhi in zip(parts_z,parts_z[1:]):
                mz=(zlo+zhi)/2
                if not any(b[0]<=mx<b[3] and b[1]<=my<b[4] and b[2]<=mz<b[5] for b in boxes):
                    sums.append(v_area*(zhi-zlo))
    return math.fsum(sums)


def register(pair,left,right,review,receipt):
    """Review a translation in physical XYZ using labelled fit and withheld landmarks."""
    require(review.get('schema')==REGISTRATION and pair['left']==left['id'] and pair['right']==right['id']
            and review.get('pair_id')==pair['id'] and review.get('same_tissue_confirmed') is True
            and all(isinstance(review.get(k),str) and review[k].strip() for k in ('author','evidence')),
            'RAW_REPEAT_SCOPE','Нужно свидетельство идентичности участка и автор проверки.')
    require(review.get('role') in ('FIT','CHECK','UNASSIGNED'), 'RAW_REPEAT_ROLE','Неизвестная роль пары.')
    require(all(isinstance(review.get(k),dict) for k in ('fit','validation')),
            'RAW_REPEAT_POINTS','Добавьте опорные и независимые контрольные XYZ.')
    fit_a,fit_b = (_points(review['fit'].get(s)) for s in ('left','right'))
    check_a,check_b = (_points(review['validation'].get(s)) for s in ('left','right'))
    a,b = left['physical'],right['physical']
    require(fit_a.shape==fit_b.shape and len(fit_a)>=3 and np.linalg.matrix_rank(fit_a[:,:2]-fit_a[0,:2])>=2
            and check_a.shape==check_b.shape and len(check_a)>0
            and not ({tuple(p) for p in fit_a}&{tuple(p) for p in check_a})
            and not ({tuple(p) for p in fit_b}&{tuple(p) for p in check_b})
            and _inside(np.vstack((fit_a,check_a)),a) and _inside(np.vstack((fit_b,check_b)),b),
            'RAW_REPEAT_POINTS','Нужны три различные неколлинеарные опоры и отдельные контрольные точки.')
    delta = (fit_a-fit_b).mean(axis=0)
    fit_residual=fit_b+delta-fit_a
    check_residual=check_b+delta-check_a
    fit_error=np.linalg.norm(fit_residual,axis=1)
    validation=np.linalg.norm(check_residual,axis=1)
    max_error=float(max(fit_error.max(),validation.max()))
    limit, margin = number(review.get('max_error_um')), number(review.get('edge_margin_um'))
    require(limit is not None and limit>0 and margin is not None and margin>=0,
            'RAW_REPEAT_LIMIT','Закрепите допуск ошибки и физический защитный отступ.')
    per_voxel = []
    for exclusion in review.get('excluded',[]):
        box = exclusion.get('XYZ_edges_um')
        require(exclusion.get('reason') in ('SATURATION','BLEACHED','UNOBSERVED','BORDER','OPTICAL_MISMATCH')
                and isinstance(box,list) and len(box)==6 and all(number(p) is not None for p in box),
                'RAW_REPEAT_EXCLUSIONS','Область исключения требует координаты XYZ и причину.')
        box = list(map(float,box))
        require(all(box[i]<box[i+3] for i in range(3)),'RAW_REPEAT_EXCLUSIONS','Некорректные границы исключения.')
        per_voxel.append(box)
    require(len(per_voxel)<=16,'RAW_REPEAT_EXCLUSIONS','Поддерживаются до 16 областей исключения.')
    clearance = margin+max_error
    af = rectangle(a['center_xy_um'],a['extent_xy_um'],a['rotation_deg'],clearance)
    bf = rectangle((np.asarray(b['center_xy_um'])+delta[:2]).tolist(),b['extent_xy_um'],b['rotation_deg'],clearance)
    poly = intersect(af,bf)
    z = shared_planes(a,b,delta[2])
    # A separate z residual bounds common depth, using the fit plus withheld controls.
    z_error=float(np.abs(np.vstack((fit_residual,check_residual))[:,2]).max())
    for plane in z:
        lo,hi=plane['Z_um']
        plane['Z_um']=[lo+z_error,hi-z_error]
    z=[p for p in z if p['Z_um'][1]>p['Z_um'][0]]
    overlap = area(poly)*_interval_length(z)
    reason = ('REGISTRATION_ERROR_LIMIT' if max_error>limit else
              pair['optical'] if pair['optical']!='COMPATIBLE' else
              'PIXEL_EXCLUSIONS_UNVERIFIED' if review.get('pixel_exclusions_reviewed') is not True else None)
    volume = _permitted_volume(poly,z,per_voxel) if reason is None else 0. if reason=='OPTICAL_SECTION_MISMATCH' else None
    return sealed(dict(schema=REGISTRATION, pair_id=pair['id'], receipt=receipt, scope=pair['scope'],
        right_to_left_translation_um=delta.tolist(), fit_error_um=fit_error.tolist(),
        validation_error_um=validation.tolist(), max_error_um=max_error,
        limit_um=limit, guarded_common_volume_um3=overlap, common_polygon_um=poly, common_z=z,
        V_eligible_um3=volume, reason=reason or ('EMPTY_COMMON_SUPPORT' if not volume else None),
        state='REGISTERED' if volume and reason is None else 'HOLD', qualification='ENGINEERING_REGISTRATION_ONLY',
        qualifying_pair=False, role=review['role'], author=review['author'], exclusions=review.get('excluded',[]),
        evidence=dict(fit=review['fit'],validation=review['validation'],edge_margin_um=margin,
                      pixel_exclusions_reviewed=review.get('pixel_exclusions_reviewed') is True)))


def partition(search_result, registrations):
    """Connected physical components cannot straddle the fit and validation set."""
    component = {}
    for p in search_result['pairs']:
        a,b=p['native_addresses']
        joined={a,b}|component.get(a,set())|component.get(b,set())
        for node in joined:
            component[node]=joined
    by_pair = {p['id']:p for p in search_result['pairs']}
    require(len(by_pair)==len(search_result['pairs']),'RAW_REPEAT_SCOPE','Повтор кандидата повторной съёмки.')
    roles=defaultdict(set)
    seen=set()
    for r in registrations:
        verify_sealed(r,REGISTRATION)
        require(r['pair_id'] in by_pair and r['pair_id'] not in seen and r['qualifying_pair'] is False
                and r['role'] in ('FIT','CHECK','UNASSIGNED'),'RAW_REPEAT_SCOPE','Неверный адрес регистрации.')
        seen.add(r['pair_id'])
        nodes=tuple(sorted(component[by_pair[r['pair_id']]['native_addresses'][0]]))
        if r['role']!='UNASSIGNED':
            roles[nodes].add(r['role'])
    require(all(len(values)<=1 for values in roles.values()),'RAW_REPEAT_LEAKAGE',
            'Один повторно измеренный участок включён и в FIT, и в CHECK.')
    return {node:identity(sorted(nodes)) for node,nodes in component.items()}
