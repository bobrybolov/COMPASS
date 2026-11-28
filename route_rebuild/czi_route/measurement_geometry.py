"""P10 observed voxel geometry. No mask repair, guard fitting or GT access."""
from __future__ import annotations

import math
import numpy as np
from scipy import ndimage
from .measurement_mesh import build_surface, physical_mesh

from .core import RouteError


def validate_geometry(labels, support, grid):
    pitch = np.asarray(grid.get('spacing_zyx_um', []), dtype=float)
    origin = np.asarray(grid.get('origin_xyz_um', []), dtype=float)
    z = grid.get('context_source_z', []); core = grid.get('core_source_z', [])
    if (labels.ndim != 3 or labels.dtype != np.uint32 or support.shape != labels.shape
            or not np.isin(support, [0, 1]).all() or np.any(labels[support == 0])
            or labels.size > 4_194_304 or len(z) != labels.shape[0]
            or any(type(v) is not int for v in z+core) or not z or z[0] < 0
            or z != list(range(z[0], z[0]+len(z))) or not core
            or core != list(range(core[0], core[0]+len(core))) or not set(core) <= set(z)
            or pitch.shape != (3,) or not np.isfinite(pitch).all() or np.any(pitch <= 0)
            or origin.shape != (3,) or not np.isfinite(origin).all()
            or grid.get('axes') != 'ZYX' or grid.get('coordinate_convention') != 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
            or list(labels.shape[1:]) != grid.get('shape_yx')):
        raise RouteError('MEASUREMENT_GEOMETRY_UNSUPPORTED', 'Нужны uint32 ZYX, известная регулярная физическая сетка и acquired support; максимум 4M voxel.')
    indices=[z.index(v) for v in core]
    if not np.any(support[indices]):raise RouteError('MEASUREMENT_NO_OBSERVED_CORE','В core нет наблюдаемой поддержки; число объектов неизвестно, это не пустая маска.')
    if not np.isfinite(np.prod(pitch)) or not np.isfinite(np.array(labels.shape)*pitch).all():
        raise RouteError('MEASUREMENT_GEOMETRY_UNSUPPORTED','Физические размеры не представимы конечными числами.')
    return pitch, origin, indices


def _shape(mask, pitch, origin_zyx, source_z):
    coords = np.argwhere(mask); centers = (coords.astype(float)+.5)*pitch
    center_relative=centers.mean(axis=0)
    covariance = (centers-center_relative).T@(centers-center_relative)/len(coords)+np.diag(pitch*pitch/12)
    centroid=center_relative+origin_zyx;centroid[0]+=source_z[0]*pitch[0]
    values, vectors = np.linalg.eigh(covariance); order = np.argsort(values)[::-1]
    values = values[order]; vectors = vectors[:, order]
    axes = 2*np.sqrt(5*values)
    lower = coords.min(axis=0)*pitch+origin_zyx; upper = (coords.max(axis=0)+1)*pitch+origin_zyx
    lower[0] += source_z[0]*pitch[0]; upper[0] += source_z[0]*pitch[0]
    volume = float(len(coords)*np.prod(pitch)); dimensions = (coords.max(axis=0)-coords.min(axis=0)+1)*pitch
    return {'voxel_count': len(coords), 'volume_um3': volume, 'bbox_xyz_edges_um': [lower[::-1].tolist(), upper[::-1].tolist()],
            'anchor_xyz_um': ((lower+upper)/2)[::-1].tolist(), 'centroid_xyz_um': centroid[::-1].tolist(),
            'dimensions_xyz_um': dimensions[::-1].tolist(), 'equivalent_diameter_um': float((6*volume/math.pi)**(1/3)),
            'bbox_extent': float(volume/np.prod(dimensions)), 'covariance_xyz_um2': covariance[::-1, ::-1].tolist(),
            'ellipsoid_axes_um': axes.tolist(), 'axis_ratio_L1_L2': float(axes[0]/axes[1]),
            'axis_ratio_L2_L3': float(axes[1]/axes[2]), 'principal_directions_xyz_columns': vectors[::-1].tolist(),
            'orientation_qualification': 'SIGN_AND_DEGENERATE_EIGENSPACE_NOT_UNIQUE',
            'occupied_source_z': [source_z[int(i)] for i in np.unique(coords[:, 0])],
            'components_26': int(ndimage.label(mask, structure=np.ones((3,3,3), bool))[1])}


def surface(mask,pitch,complete):
    return build_surface(mask,np.asarray(pitch,float),complete)[0]


def measure_geometry(labels, support, grid, *, mesh_sink=None):
    pitch, origin, indices = validate_geometry(labels, support, grid)
    valid = support.astype(bool); core = labels[indices]; core_support = valid[indices]
    core_lo = np.array([origin[2]+grid['core_source_z'][0]*pitch[0], origin[1], origin[0]])
    core_hi = core_lo+np.array(core.shape)*pitch
    interior = ndimage.binary_erosion(valid, structure=ndimage.generate_binary_structure(3,1), border_value=0)
    if np.unique(core).size>5001:raise RouteError('MEASUREMENT_OBJECT_BUDGET','Более 5000 ID в одной единице; требуется отдельная потоковая реализация.')
    rows = []; censored = outside = inside = 0
    for value in np.unique(core):
        if not value: continue
        mask = labels == value; complete = not bool(np.any(mask & ~interior))
        context = _shape(mask, pitch, origin[::-1], grid['context_source_z'])
        intersection = _shape(core == value, pitch, origin[::-1], grid['core_source_z'])
        anchor = np.array(context['anchor_xyz_um'])[::-1]
        anchor_inside = bool(np.all(anchor >= core_lo) and np.all(anchor < core_hi))
        if not complete: censored += 1
        elif not anchor_inside: outside += 1
        else: inside += 1
        flags = []
        if not complete: flags.append('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
        if len(context['occupied_source_z']) < 3: flags.append('LOW_AXIAL_SUPPORT')
        if pitch[0] > min(pitch[1:]): flags.append('COARSE_AXIAL_SAMPLING')
        if np.any((core == value)[0]) or np.any((core == value)[-1]): flags.append('CORE_BOUNDARY_CONTACT_NOT_CONTEXT_TRUNCATION')
        mesh,vertices,faces=build_surface(mask,pitch,complete,support=valid)
        if mesh_sink is not None and vertices is not None:
            xyz,faces=physical_mesh(vertices,faces,grid)
            mesh['artifact']=mesh_sink(int(value),xyz,faces,mask)
        rows.append({'id':int(value), 'context':context, 'core':intersection, 'observed_complete':complete,
                     'anchor_in_core':anchor_inside, 'flags':flags, 'surface':mesh,
                     'guard':{'eligible':None,'reason':'NO_COMPLETE_GUARD_REFERENCE'},
                     'primary_full_object_cohort':False})
    vv = float(np.prod(pitch)); full = float(np.count_nonzero(core_support)*vv)
    occupied = float(np.count_nonzero(core)*vv)
    summary = {'N_intersect':len(rows), 'N_anchor':sum(r['anchor_in_core'] for r in rows), 'N_censored':censored,
               'complete_anchor_outside_core':outside, 'complete_anchor_inside_core_guard_unknown':inside,
               'observed_partition_reconciled':len(rows)==censored+outside+inside,
               'N_guard':None, 'V_guard_um3':None, 'guard_reason':'NO_COMPLETE_GUARD_REFERENCE',
               'V_full_um3':full, 'V_mask_core_um3':occupied, 'V_complement_core_um3':full-occupied,
               'intersection_density_per_mm3':1e9*len(rows)/full if full else None,
               'density_reason':None if full else 'EMPTY_OBSERVED_CORE',
               'occupancy_fraction':occupied/full if full else None,
               'nominal_core_z_support_um':len(indices)*pitch[0],
               'first_last_core_center_span_um':(len(indices)-1)*pitch[0],
               'count_scope':'FIELD_INSTANCE_INTERSECTION_DETECTIONS_NOT_UNIQUE_CELLS',
               'tissue_volume_um3':None,'tissue_reason':'TISSUE_SUPPORT_UNKNOWN',
               'priority_QC488':'NOT_EVALUATED_NO_FROZEN_QC_PROFILE', 'valid_empty':not rows,
               'component_connectivity':26, 'biological_n_increase':0}
    return rows, summary
