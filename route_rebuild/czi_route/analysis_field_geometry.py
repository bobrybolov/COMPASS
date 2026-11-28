"""Observed volumes and original IDs on the five field supports."""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
import math

import numpy as np
from scipy import ndimage

from .analysis_contracts import TARGETS, require, sealed
from .analysis_cross_channel import compatible
from .analysis_dataset_math import ratio
from .analysis_input_passport import _known_grid
from .core import check_cancel, identity
from .measurement_guard import evaluate as evaluate_guard, point_inside

ROWS = tuple((t, None) for t in TARGETS) + tuple(zip(TARGETS, TARGETS[1:]))
OWN_CORE = dict(zip(TARGETS, ('OWN_AF488_CORE', 'OWN_AF647_CORE', 'OWN_DAPI_CORE')))
ZONES = ('WHOLE', 'INNER', 'OUTER')
MAX_GRID_CELLS = 16_777_216
COORDINATES = 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
SCHEMA = 'compass.dataset-field-supports/1'


@dataclass
class Channel:
    unit: dict
    observed: np.ndarray | None
    labels: np.ndarray | None
    label_reason: str | None = None
    excluded: dict = field(default_factory=dict)
    anchors: dict = field(default_factory=dict)

    @property
    def grid(self):
        return self.unit['grid']


@dataclass
class Field:
    result: dict
    channels: dict
    masks: dict


def _edges(grid):
    shape = grid['shape_yx']
    axes = []
    for axis, values in enumerate((range(shape[1]), range(shape[0]), grid['context_source_z'])):
        start = grid['origin_xyz_um'][axis]
        pitch = grid['spacing_zyx_um'][2-axis]
        values = np.asarray(values, dtype=float)
        axes.append((start + values*pitch, start + (values+1)*pitch))
    return axes


def _validate(channel):
    grid = channel.grid
    require(_known_grid(grid) and grid.get('coordinate_convention') == COORDINATES,
            'FIELD_GRID', 'Не подтверждена сетка ZYX и физические координаты поля.')
    dims = (len(grid['context_source_z']), *grid['shape_yx'])
    require(math.prod(dims) <= MAX_GRID_CELLS and all(np.isfinite(x).all() and np.isfinite(y).all() and np.all(y>x)
            for x,y in _edges(grid)), 'FIELD_GRID_BUDGET', 'Не представима сетка поля в пределах лимита.')
    if channel.observed is not None:
        require(channel.observed.shape == dims and channel.observed.dtype == bool,
                'FIELD_OBSERVED', 'Карта наблюдения не совпала с сеткой.')
    if channel.labels is not None:
        require(channel.labels.shape == dims and channel.labels.dtype == np.uint32,
                'FIELD_LABELS', 'Нужны исходные метки uint32 на известной сетке ZYX.')
        require(channel.observed is None or not np.any(channel.labels[~channel.observed]),
                'FIELD_LABELS_OUTSIDE', 'Метки выходят за наблюдаемую область.')


def _registered(channels):
    units = [c.unit for c in channels.values()]
    first = units[0]
    if not all((u['project_id'], u['scene_id'],u.get('source_file_id')) ==
               (first['project_id'], first['scene_id'],first.get('source_file_id')) for u in units):
        return False
    if compatible(units):
        return True
    # Different calibrated grids require explicit registration to a common frame.
    refs = [u.get('field_registration') or {} for u in units]
    return bool(refs[0].get('frame_id')) and all(
        r.get('kind') == 'VERIFIED_AXIS_ALIGNED' and r.get('frame_id') == refs[0]['frame_id']
        and r.get('grid_sha256') == identity(u['grid']) and r.get('unit_key') == u['unit_key']
        for r,u in zip(refs,units))


def _axis_lookup(points, edges):
    start, end = edges
    i = np.searchsorted(start, points, side='right') - 1
    safe = np.clip(i, 0, len(start)-1)
    return safe, (i >= 0) & (points < end[safe])


def _core_indices(grid):
    core = set(grid['core_source_z'])
    return np.array([z in core for z in grid['context_source_z']])


def _lookup(grid, points, *, core=True):
    """An acquired, lower-closed upper-open index on each axis."""
    idx, validity = zip(*(_axis_lookup(p,e) for p,e in zip(points,_edges(grid))))
    if core:
        validity = (*validity[:2], validity[2] & _core_indices(grid)[idx[2]])
    return idx[::-1], validity[::-1]


def anchor_index(grid, point, *, core=True):
    """Frozen Analysis anchor rule in fractional index coordinates.

    Reuse the recorded calibrated point and the normalization used by saved
    counts. Integer index faces are lower-closed and upper-open.
    """
    origin = np.asarray(grid['origin_xyz_um'])
    pitch = np.asarray(grid['spacing_zyx_um'])[::-1]
    point = np.asarray(point)
    x,y,z = (int(v) for v in np.floor((point-origin)/pitch))
    ny,nx = grid['shape_yx']
    acquired = grid['core_source_z'] if core else grid['context_source_z']
    if ((origin[:2]<=point[:2]).all() and (point[:2]<(origin+pitch*[nx,ny,0])[:2]).all()
            and 0<=x<nx and 0<=y<ny and z in acquired
            and point[2]<origin[2]+(acquired[-1]+1)*pitch[2]):
        return grid['context_source_z'].index(z),y,x
    return None


def _partition(channels):
    axes = [_edges(c.grid) for c in channels.values()]
    result = []
    for dim, parts in enumerate(zip(*axes)):
        if dim == 2:
            parts = tuple((a[_core_indices(c.grid)], b[_core_indices(c.grid)])
                          for (a,b),c in zip(parts,channels.values()))
        lo = max(a[0] for a,b in parts)
        hi = min(b[-1] for a,b in parts)
        all_edges = np.unique(np.concatenate([v for pair in parts for v in pair]))
        result.append(all_edges[(all_edges >= lo) & (all_edges <= hi)] if hi > lo else np.array([lo]))
    require(math.prod(len(e)-1 for e in result) <= MAX_GRID_CELLS,
            'FIELD_GRID_BUDGET', 'Совместное разбиение физических сеток превышает лимит поля.')
    return result[::-1]


def _crop_rows(channel):
    """Bounding boxes of original IDs across the acquired context, before filters."""
    label = channel.labels
    ids = np.unique(label)
    if ids[0] != 0:
        ids = np.insert(ids, 0, 0)
    # Compact IDs only for finding bounding boxes. Keep the original IDs in results.
    compact = np.empty(label.shape, np.int32)
    for z, layer in enumerate(label):
        compact[z] = np.searchsorted(ids, layer)
    boxes = ndimage.find_objects(compact, len(ids)-1)
    axes = _edges(channel.grid)[::-1]
    rows = []
    valid = channel.observed
    interior = ndimage.binary_erosion(valid) if valid is not None else None
    for i, box in zip(ids[1:], boxes):
        cached=channel.anchors.get(int(i))
        z,y,x = box
        mask = label[box] == i
        lo = [a[s.start] for (a,_),s in zip(axes,box)][::-1]
        hi = [b[s.stop-1] for (_,b),s in zip(axes,box)][::-1]
        point = [(a+b)/2 for a,b in zip(lo,hi)]
        # A missing plane is a context boundary as well.
        span = channel.grid['context_source_z'][z.start:z.stop]
        complete = interior is not None and not np.any(mask & ~interior[box]) and span[-1]-span[0]+1 == len(span)
        u = channel.unit
        key = identity(dict(source_project=u['project_id'], generation=u.get('generation_id'), scene=u['scene_id'],
            target=u['target'], variant=u.get('variant'), source_unit=u['unit_key'], global_id=int(i)))
        if cached is not None:
            require(cached['object_key']==key and np.allclose(point,cached['anchor_xyz_um'],rtol=0,atol=1e-8),
                    'FIELD_ANCHOR_MISMATCH','Закреплённый якорь не соответствует bbox исходной маски.',label=int(i))
            # Keep the original calibrated coordinate at a donor voxel face.
            point=cached['anchor_xyz_um']
        index=anchor_index(channel.grid,point)
        rows.append(dict(id=int(i), object_key=key, observed_complete=bool(complete),
            anchor_in_core=bool(index is not None and (valid is None or valid[index])),
            anchor_source=cached['source'] if cached else None,
            context=dict(anchor_xyz_um=point,bbox_xyz_edges_um=[lo,hi],
                         dimensions_xyz_um=[b-a for a,b in zip(lo,hi)])))
    return rows


def _guard(channel, rows, reference):
    g = channel.grid
    if channel.observed is None:
        return dict(frame=None, reason='FIELD_OBSERVED_MISSING', reference_id=None)
    if any(z[-1]-z[0]+1 != len(z) for z in (g['context_source_z'],g['core_source_z'])):
        return dict(frame=None, reason='IRREGULAR_GUARD_EROSION_UNQUALIFIED', reference_id=None)
    native = channel.unit.get('native') or {}
    # Coordinate tolerances must come from the registered native scene.
    registered = native.get('registration') == 'VERIFIED_SAME_SOURCE_SCENE_AXES'
    return evaluate_guard(rows, channel.observed, g, channel.unit['target'], reference,
        native_pitch_zyx=native.get('spacing_zyx_um') if registered else None,
        coordinate_error_xyz_um=native.get('coordinate_error_xyz_um') if registered else None)


def _filtered(channel, profile):
    if channel.labels is None or (profile != 'ALL_IDS' and profile not in channel.excluded):
        return None
    removed = channel.excluded.get(profile, ())
    if not removed:
        return channel.labels
    ids = np.asarray(sorted(removed), dtype=np.uint32)
    kind = 'table' if int(ids[-1])-int(ids[0])<=1_000_000 else 'sort'
    return np.where(np.isin(channel.labels, ids, kind=kind), np.uint32(0), channel.labels)


def _slices(channels, edges):
    """Yield exact partition cell volumes, common support and native integer indices."""
    centres = [(axis[:-1]+axis[1:])/2 for axis in edges]
    maps = {t:_lookup(c.grid, centres[::-1]) for t,c in channels.items()}
    dz,dy,dx = [np.diff(a) for a in edges]
    area = dy[:,None]*dx[None,:]
    for z,width in enumerate(dz):
        observed = np.ones(area.shape, bool)
        indices = {}
        for t,c in channels.items():
            (k,y,x),(valid,v_y,v_x) = maps[t]
            index = (k[z],y[:,None],x[None,:])
            indices[t] = index
            observed &= valid[z] & v_y[:,None] & v_x[None,:] & c.observed[index]
        yield z, observed, area*width, indices


def _guard_weights(edges, frame):
    xyz = edges[::-1]
    inner = [np.maximum(0,np.minimum(e[1:],b)-np.maximum(e[:-1],a))
             for e,a,b in zip(xyz,frame['lower_xyz_um'],frame['upper_xyz_um'])]
    x,y,z = inner
    return z, y[:,None]*x[None,:]


def derived_values(row):
    v,vm = row['V_um3'],row['Vm_um3']
    return dict(free_um3=max(0.,v-vm) if v is not None and vm is not None else None,
                mask_fraction=ratio(vm,v),
                density_anchor_mm3=ratio(row['N_anchor'],v,1e9),
                density_intersect_mm3=ratio(row['N_intersect'],v,1e9),
                density_P10_mm3=ratio(row['N_P10'],row['V_P10_um3'],1e9))


def _row_stats(t, eligible, counts, guards, reason):
    out = {}
    for zone in ZONES:
        v,vm,ids = counts[zone]
        anchor = eligible[zone]
        volume = math.fsum(v) if v else None
        mask = math.fsum(vm) if vm else None
        p10_frame = guards[t]['frame']
        p10 = ([a['id'] for a in anchor if (a.get('guard') or {}).get('eligible') is True]
               if anchor is not None and p10_frame is not None and zone != 'OUTER' else None)
        n = len(anchor) if anchor is not None else None
        occupied = len(ids) if mask is not None else None
        state = ('UNAVAILABLE' if volume is None else 'PARTIAL' if n is None or mask is None
                 else 'EMPTY_SUPPORT' if volume == 0 else 'EMPTY_TARGET' if n==0 and occupied==0 else 'OBSERVED')
        issue = reason or (guards[t]['reason'] if zone!='WHOLE' and p10_frame is None else None)
        if not issue and zone=='INNER' and p10_frame and p10_frame['empty']:
            issue = 'EMPTY_GUARD_DOMAIN'
        if not issue and volume == 0:
            issue = 'EMPTY_SUPPORT'
        out[zone] = dict(state=state,reason=issue,V_um3=volume,Vm_um3=mask,
                         N_anchor=n,N_intersect=occupied,N_P10=len(p10) if p10 is not None else None,
                         anchor_ids=[a['id'] for a in anchor] if anchor is not None else None,
                         intersect_ids=sorted(ids) if mask is not None else None,p10_ids=p10)
    for zone,row in out.items():
        row['V_P10_um3'] = out['INNER']['V_um3'] if zone != 'OUTER' else None
        row.update(derived_values(row))
    return out


def _sample_anchor(channels, masks, donors, point):
    indices = {}
    for t,c in channels.items():
        i = anchor_index(c.grid,point)
        if i is None or not c.observed[i]:
            return False, None
        indices[t] = i
    if donors is None:
        return True, None
    value = int(masks[donors][indices[donors]])
    return value != 0, value


@dataclass
class PreparedField:
    channels: dict
    registered: bool
    edges: list | None
    records: dict
    guards: dict
    parent: dict | None
    axial: dict


def _parent(channels, edges, guards, cancel):
    if edges is None:
        return None
    area = np.diff(edges[1])[:, None] * np.diff(edges[2])[None, :]
    projection = np.zeros(area.shape, bool)
    volumes, inner_volumes = [], []
    frames = [g['frame'] for g in guards.values()]
    common_frame = None
    inner = None
    if all(f is not None for f in frames):
        lo = np.max([f['lower_xyz_um'] for f in frames],axis=0)
        hi = np.min([f['upper_xyz_um'] for f in frames],axis=0)
        common_frame = dict(lower_xyz_um=lo.tolist(),upper_xyz_um=hi.tolist(),
                            empty=bool(np.any(hi<=lo)))
        inner = _guard_weights(edges,common_frame)
    for z, observed, weights, _ in _slices(channels, edges):
        check_cancel(cancel)
        projection |= observed
        volumes.append(float(weights[observed].sum()))
        if inner is not None:
            inner_volumes.append(float(inner[0][z]*inner[1][observed].sum()))
    a, v = float(area[projection].sum()), math.fsum(volumes)
    return dict(A_um2=a,V_um3=v,effective_depth_um=ratio(v,a),
                shared_guard=dict(frame=common_frame,V_um3=math.fsum(inner_volumes))
                if common_frame is not None else None)


def _axial(channels, target, guards, records, reference):
    """Expected representation in the actually acquired runs through an anchor."""
    channel = channels[target]
    frame = guards[target]['frame']
    dims = (reference or {}).get('D95_xyz_um', {}).get(target)
    native = channel.unit.get('native') or {}
    pitch = channel.grid['spacing_zyx_um'][0]
    if frame:
        margin = frame['margin_xyz_um'][2]
    elif (dims is not None and native.get('registration') == 'VERIFIED_SAME_SOURCE_SCENE_AXES'
          and native.get('spacing_zyx_um') and native.get('coordinate_error_xyz_um')):
        n, e = native['spacing_zyx_um'][0], native['coordinate_error_xyz_um'][2]
        require(math.isfinite(n) and n > 0 and math.isfinite(e) and e >= 0,
                'GUARD_TRANSFORM','Неизвестен допуск координат Z.')
        margin = (dims[2] + max(pitch,n))/2 + e
    else:
        return None
    # Gap-aware per-column runs retain the target's real source plane addresses.
    grids = [(c,_edges(c.grid)[2],np.flatnonzero(_core_indices(c.grid)))
             for c in channels.values()]
    xy_rows = {}
    for row in records:
        point = row['context']['anchor_xyz_um']
        intervals = None
        for c,(lo,hi),core in grids:
            k = anchor_index(c.grid,point)
            if k is None:
                break
            _,y,x = k
            observed = core[c.observed[core,y,x]]
            if intervals is None:
                intervals = [(lo[i],hi[i]) for i in observed]
            else:
                intervals = [(max(a,lo[i]),min(b,hi[i])) for a,b in intervals for i in observed
                             if min(b,hi[i]) > max(a,lo[i])]
            if not intervals:
                break
        else:
            runs = []
            for a,b in sorted(intervals):
                if runs and a <= runs[-1][1]:
                    runs[-1][1] = max(b,runs[-1][1])
                else:
                    runs.append([a,b])
            inside = [(a+margin,b-margin) for a,b in runs if b-a>2*margin]
            allowed = math.fsum(b-a for a,b in inside)
            observed = math.fsum(b-a for a,b in runs)
            o = int(any(a<=point[2]<b for a,b in inside))
            xy_rows[row['id']] = dict(O=o,E=allowed/observed)
    return dict(margin_um=margin,objects=xy_rows)


def prepare(channels, reference=None, *, details=False, cancel=None):
    scope = set(channels)
    require(scope in [set(group) for count in (1,2,3) for group in combinations(TARGETS,count)],
            'FIELD_CHANNELS', 'Нужен один целевой канал, пара цель/донор или три канала.')
    require(all(t==channel.unit['target'] for t,channel in channels.items()),
            'FIELD_CHANNELS', 'Цель не совпадает с адресом поканального входа.')
    channels = {t:channels[t] for t in TARGETS if t in channels}
    for c in channels.values():
        check_cancel(cancel)
        _validate(c)
    registered = len(channels)==1 or _registered(channels)
    shared = all(c.observed is not None for c in channels.values()) and registered
    edges = _partition(channels) if shared else None
    records = {t:_crop_rows(c) if c.labels is not None else [] for t,c in channels.items()}
    guards = {t:_guard(c,records[t],reference) for t,c in channels.items()}
    parent = _parent(channels,edges,guards,cancel) if details else None
    axial = {}
    if details and shared:
        for t in channels:
            check_cancel(cancel)
            axial[t] = _axial(channels,t,guards,records[t],reference)
    return PreparedField(channels,registered,edges,records,guards,parent,axial)


def foreground_intersection(prepared, masks, frame=None, boundary=lambda:None):
    """Intersection of two foregrounds on the physical partition already prepared."""
    require(prepared.registered and prepared.edges is not None and len(masks)==2
            and all(value is not None for value in masks.values()), 'FIELD_REGISTRATION',
            'Перекрытие требует двух масок на зарегистрированной наблюдаемой опоре.')
    guard = _guard_weights(prepared.edges,frame) if frame is not None else None
    parts = []
    for z, valid, weights, indices in _slices(prepared.channels,prepared.edges):
        boundary()
        for t,a in masks.items():
            valid &= a[indices[t]]!=0
        w = weights if guard is None else guard[0][z]*guard[1]
        parts.append(float(w[valid].sum()))
    return math.fsum(parts)


def measure(channels, *, binding, target_profile='ALL_IDS', donor_profile='ALL_IDS',
            reference=None, reference_source=None, details=False, cancel=None):
    """A read-only projection. All counts address the original mask IDs."""
    prepared = prepare(channels,reference,details=details,cancel=cancel)
    return measure_prepared(prepared,binding=binding,target_profile=target_profile,
                            donor_profile=donor_profile,reference_source=reference_source,
                            details=details,cancel=cancel)


def measure_prepared(prepared, *, binding, target_profile, donor_profile, reference_source=None,
                     details=False, cancel=None, include_target_rows=False):
    channels,edges = prepared.channels,prepared.edges
    registered,records,guards = prepared.registered,prepared.records,prepared.guards
    shared = edges is not None
    problem = None if shared else ('FIELD_REGISTRATION' if not registered else 'FIELD_OBSERVED_MISSING')
    masks = {t:_filtered(c,target_profile) for t,c in channels.items()}
    donors = masks if donor_profile==target_profile else {t:_filtered(c,donor_profile) for t,c in channels.items()}
    contributions=[]
    if len(channels)==1:
        target=next(iter(channels))
        domain,addresses=OWN_CORE[target],((target,None),)
    elif len(channels)==2:
        domain,addresses='TARGET_DONOR_CORE',tuple(
            pair for pair in ROWS if pair[0] in channels and
            (pair[1] in channels or include_target_rows and pair[1] is None))
    else:
        domain,addresses='COMMON_CORE',ROWS
    for target,donor in addresses:
        check_cancel(cancel)
        frame = guards[target]['frame']
        measure_support = shared and (donor is None or donors[donor] is not None)
        known_target = masks[target] is not None
        issue = problem
        if shared and not measure_support:
            issue = channels[donor].label_reason or 'DONOR_PROFILE_MISSING'
        elif measure_support and not known_target:
            issue = channels[target].label_reason or 'TARGET_PROFILE_MISSING'
        counts = {zone:([],[],set()) for zone in ZONES}
        eligible = {zone:None for zone in ZONES}
        anchors = {}
        donor_excluded_anchors = {}
        original_donor = {donor:channels[donor].labels} if details and donor and donor_profile!='ALL_IDS' else None
        layers = []
        if measure_support:
            inner = _guard_weights(edges,frame) if frame else None
            applicable = ('WHOLE',) if inner is None else ZONES
            for z, mask, weight, indices in _slices(channels,edges):
                check_cancel(cancel)
                if donor is not None:
                    mask &= donors[donor][indices[donor]] != 0
                target_label = masks[target][indices[target]] if known_target else None
                if details:
                    layers.append(dict(lower_um=float(edges[0][z]),upper_um=float(edges[0][z+1]),
                                       V_um3=float(weight[mask].sum()),N_anchor=0 if known_target else None))
                if inner is not None:
                    inside = inner[0][z]*inner[1]
                    weights = (weight,inside,np.maximum(0.,weight-inside))
                else:
                    weights = (weight,)
                for zone,w in zip(applicable,weights):
                    v,vm,ids = counts[zone]
                    v.append(float(w[mask].sum()))
                    if target_label is not None:
                        foreground = mask & (target_label!=0) & (w>0)
                        vm.append(float(w[foreground].sum()))
                        ids.update(map(int,np.unique(target_label[foreground])))
            # The intersection of disjoint registered rectangles is a known empty support.
            for zone in applicable:
                v,vm,_=counts[zone]
                if not v:
                    v.append(0.)
                if known_target and not vm:
                    vm.append(0.)
                if known_target or math.fsum(v)==0:
                    eligible[zone]=[]
            if known_target:
                excluded = channels[target].excluded.get(target_profile, ())
                for row in records[target]:
                    if row['id'] in excluded:
                        continue
                    point = row['context']['anchor_xyz_um']
                    yes,label = _sample_anchor(channels,donors,donor,point)
                    if yes:
                        anchors[row['id']]=dict(donor_id=label,anchor_xyz_um=point,object_key=row['object_key'],
                                                source=row['anchor_source'])
                        eligible['WHOLE'].append(row)
                        if details:
                            position = int(np.searchsorted(edges[0],point[2],side='right'))-1
                            if 0 <= position < len(layers):
                                layers[position]['N_anchor'] += 1
                        if frame is not None:
                            eligible['INNER' if point_inside(point,frame) else 'OUTER'].append(row)
                    elif original_donor is not None:
                        originally_inside,original_id = _sample_anchor(channels,original_donor,donor,point)
                        if originally_inside:
                            donor_excluded_anchors[str(row['id'])] = original_id
            # In a proved empty support the intersection and occupied volume are zero.
            for zone in applicable:
                v,vm,_=counts[zone]
                if math.fsum(v)==0 and not vm:
                    vm.append(0.)
        out = _row_stats(target,eligible,counts,guards,issue)
        contributing = set(out['WHOLE']['intersect_ids'] or []) | set(anchors)
        ids = {str(r['id']):dict(object_key=r['object_key'],anchor_xyz_um=r['context']['anchor_xyz_um'],
                               source=r['anchor_source'])
               for r in records[target] if r['id'] in contributing}
        extra = {}
        if details:
            representation = prepared.axial.get(target) if donor is None else None
            if representation is not None and known_target:
                points = [representation['objects'][i] for i in anchors if i in representation['objects']]
                o,e = sum(p['O'] for p in points),math.fsum(p['E'] for p in points)
                representation = dict(margin_um=representation['margin_um'],O=o,E=e,
                                      N=len(points),expected=len(anchors),ratio=ratio(o,e))
            else:
                representation = None
            extra = dict(layers=layers,z_representation=representation,donor_excluded_anchors=donor_excluded_anchors)
        row = sealed(dict(target=target,donor=donor,target_profile=target_profile,donor_profile=donor_profile if donor else None,
                          observed=domain,parent_k_support=domain,geometry=binding['geometry'],
                          scene_id=binding['scene_id'],snapshot_id=binding['snapshot_id'],
                          guard=dict(guards[target]),values=out,
                          anchors={str(i):v for i,v in anchors.items()},objects=ids,**extra))
        contributions.append(row)
    extra = dict(parent=prepared.parent) if details else {}
    return Field(sealed(dict(schema=SCHEMA,binding=binding,registration='VERIFIED' if registered else 'UNKNOWN',
        reference_source=reference_source,rows=contributions,**extra)),channels,dict(target=masks,donor=donors))


def addressed_row(field, target, donor=None):
    rows=[r for r in field.result['rows'] if (r['target'],r['donor'])==(target,donor)]
    require(len(rows)==1,'FIELD_SUPPORT_ADDRESS','Опора выбранной пары отсутствует или неоднозначна.')
    return rows[0]


def sample_plane(field, row, axes, *, zone, overlay_donor=None):
    """Categorical display on the target grid. Quantities use the physical partition."""
    target,donor = row['target'],row['donor']
    common = field.result['registration']=='VERIFIED'
    support = None
    if common and all(c.observed is not None for c in field.channels.values()):
        for c in field.channels.values():
            (z,y,x),(vz,vy,vx)=_lookup(c.grid,axes)
            active = vz & vy & vx & c.observed[z,y,x]
            support = active if support is None else support & active
    c = field.channels[target]
    (z,y,x),valid = _lookup(c.grid,axes,core=False)
    mask = field.masks['target'][target]
    labels = np.where(valid[0]&valid[1]&valid[2],mask[z,y,x],0) if mask is not None else None
    donor_mask = None
    shown = donor or overlay_donor
    if shown is not None and field.masks['donor'][shown] is not None and common:
        (z,y,x),(vz,vy,vx) = _lookup(field.channels[shown].grid,axes,core=False)
        donor_mask = np.where(vz&vy&vx,field.masks['donor'][shown][z,y,x],0)
    if support is not None and donor is not None:
        support = None if donor_mask is None else support & (donor_mask != 0)
    if support is not None and zone != 'WHOLE':
        frame = row['guard']['frame']
        if frame is None:
            support = None
        else:
            interior = np.logical_and.reduce(np.broadcast_arrays(*[(p>=a)&(p<b) for p,a,b in
                zip(axes,frame['lower_xyz_um'],frame['upper_xyz_um'])]))
            support &= interior if zone=='INNER' else ~interior
    return labels, support, donor_mask
