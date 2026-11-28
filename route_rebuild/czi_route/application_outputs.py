"""P09 prediction artifacts. Context IDs survive core cropping unchanged."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import uuid
import xml.etree.ElementTree as ET

import numpy as np
import tifffile

from .core import RouteError, atomic_bytes, atomic_json, canonical, file_hash, identity

SCHEMA = 'czi-route.project-prediction/1'
FILES = {'labels_context.ome.tif', 'labels_core.ome.tif', 'valid_support_core.ome.tif',
         'model_input.ome.tif', 'fields.npz', 'objects.jsonl'}


def validate_grid(grid):
    z, core = grid.get('context_source_z'), grid.get('core_source_z')
    for name, values in [('context', z), ('core', core), ('master', grid.get('master_source_z'))]:
        if (not isinstance(values, list) or not values or any(type(v) is not int for v in values)
                or values[0] < 0 or values != list(range(values[0], values[0]+len(values)))):
            raise RouteError('BLOCKED_GEOMETRY', 'Нужны непрерывные приобретённые Z в исходном порядке.', domain=name)
    shape = grid.get('shape_yx', [])
    spacing = grid.get('spacing_zyx_um', [])
    origin = grid.get('origin_xyz_um', [])
    if (not set(core) <= set(z) or not set(z) <= set(grid['master_source_z']) or len(z) < 3
            or len(shape) != 2 or any(type(v) is not int or v < 2 for v in shape)
            or len(spacing) != 3 or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in spacing)
            or len(origin) != 3 or any(type(v) not in (int, float) or not math.isfinite(v) for v in origin)
            or not math.isclose(spacing[1], spacing[2], rel_tol=1e-9, abs_tol=1e-12)
            or grid.get('axes') != 'ZYX' or grid.get('coordinate_convention') != 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'):
        raise RouteError('BLOCKED_GEOMETRY', 'Нужны >=3 acquired context Z, квадратная XY-сетка, физический шаг и origin.')
    return [z.index(v) for v in core]


def validate_prediction(unit, image, labels, vectors, logits):
    indices = validate_grid(unit['grid'])
    shape = (len(unit['grid']['context_source_z']), *unit['grid']['shape_yx'])
    if image.shape != shape or image.dtype != np.float32 or not np.isfinite(image).all():
        raise RouteError('PREDICTION_INPUT_LAYOUT', 'Модельный вход должен быть конечным float32 acquired ZYX.')
    if (labels.shape != shape or labels.dtype != np.uint32
            or vectors.shape != (3, *shape) or vectors.dtype != np.float32
            or logits.shape != shape or logits.dtype != np.float32
            or not np.isfinite(vectors).all() or not np.isfinite(logits).all()):
        raise RouteError('PREDICTION_OUTPUT_LAYOUT', 'Не совпадают uint32 labels или конечные float32 dP/logits на acquired grid.')
    return indices


def describe_objects(labels, grid):
    indices = validate_grid(grid)
    core = labels[indices]
    dz, sy, sx = grid['spacing_zyx_um']
    ox, oy, oz = grid['origin_xyz_um']
    result = []
    for value in np.unique(core):
        oid = int(value)
        if oid == 0:
            continue
        coords = np.argwhere(core == value)
        whole = np.argwhere(labels == value)
        acquired = np.asarray(grid['core_source_z'])[coords[:, 0]]
        xy_border = bool(np.any(whole[:, 1:] == 0) or
                         np.any(whole[:, 1] == labels.shape[1]-1) or np.any(whole[:, 2] == labels.shape[2]-1))
        low_context, high_context = bool(np.any(whole[:, 0] == 0)), bool(np.any(whole[:, 0] == labels.shape[0]-1))
        core_border = bool(np.any(coords[:, 0] == 0) or np.any(coords[:, 0] == len(indices)-1))
        source_border = ((low_context and grid['context_source_z'][0] == grid['master_source_z'][0]) or
                         (high_context and grid['context_source_z'][-1] == grid['master_source_z'][-1]))
        flags = []
        if xy_border: flags.append('TOUCHES_XY_BOUNDARY')
        if core_border: flags.append('TOUCHES_CORE_BOUNDARY')
        if low_context or high_context: flags.append('TOUCHES_CONTEXT_BOUNDARY')
        if source_border: flags.append('SOURCE_TRUNCATION_CANDIDATE')
        result.append({'object_id': oid, 'voxel_count_core': len(coords), 'voxel_count_context': len(whole),
                       'nominal_voxel_occupancy_core_um3': float(len(coords)*dz*sy*sx),
                       'volume_scope': 'GEOMETRIC_OCCUPANCY_NOT_COMPLETE_BIOLOGICAL_VOLUME',
                       'centroid_core_xyz_um': [float(ox+(coords[:, 2].mean()+.5)*sx),
                                                float(oy+(coords[:, 1].mean()+.5)*sy),
                                                float(oz+(acquired.mean()+.5)*dz)],
                       'bbox_core_source_zyx_half_open': [[int(acquired.min()), int(coords[:, 1].min()), int(coords[:, 2].min())],
                                                        [int(acquired.max()+1), int(coords[:, 1].max()+1), int(coords[:, 2].max()+1)]],
                       'flags': flags})
    return result


def _write_stack(path, array, grid, source_z):
    dz, sy, sx = grid['spacing_zyx_um']
    metadata = {'axes': 'ZYX', 'PhysicalSizeX': sx, 'PhysicalSizeY': sy, 'PhysicalSizeZ': dz,
                'PhysicalSizeXUnit': 'µm', 'PhysicalSizeYUnit': 'µm', 'PhysicalSizeZUnit': 'µm',
                'Plane': {'PositionZ': [grid['origin_xyz_um'][2]+(z+.5)*dz for z in source_z],
                          'PositionZUnit': ['µm']*len(source_z)}}
    tifffile.imwrite(path, array, ome=True, photometric='minisblack', metadata=metadata)
    with Path(path).open('rb') as stream: os.fsync(stream.fileno())


def read_stack(path, shape, dtype, grid=None, source_z=None):
    with tifffile.TiffFile(path) as source:
        if not source.is_ome or source.series[0].axes not in ('ZYX', 'YX'):
            raise RouteError('PREDICTION_READBACK', 'Потеряны OME и acquired ZYX axes.')
        a = source.asarray()
        if a.shape == tuple(shape[1:]) and shape[0] == 1 and source.series[0].axes == 'YX':
            a = a[None]  # OME singleton-Z is explicit in the frozen manifest.
        if a.shape != tuple(shape) or a.dtype != np.dtype(dtype):
            raise RouteError('PREDICTION_READBACK', 'Не совпали shape/dtype сохранённого OME.')
        if grid is not None:
            pixels = next(v for v in ET.fromstring(source.ome_metadata).iter() if v.tag.endswith('}Pixels'))
            if ([int(pixels.attrib['Size'+axis]) for axis in 'ZYX'] != list(shape)
                    or int(pixels.attrib['SizeC']) != 1 or int(pixels.attrib['SizeT']) != 1):
                raise RouteError('PREDICTION_READBACK', 'OME описывает другую сетку или дополнительные C/T.')
            for axis, pitch in zip('ZYX', grid['spacing_zyx_um']):
                actual = float(pixels.attrib['PhysicalSize'+axis])
                if (not math.isfinite(actual) or not math.isclose(actual, pitch, rel_tol=1e-12)
                        or pixels.attrib.get('PhysicalSize'+axis+'Unit') not in ('µm', 'μm')):
                    raise RouteError('PREDICTION_READBACK', 'Изменились физический шаг или единицы OME.')
            planes = [v for v in pixels if v.tag.endswith('}Plane')]
            if source_z is None or len(source_z) != shape[0] or len(planes) != shape[0]:
                raise RouteError('PREDICTION_READBACK', 'Нет полной карты приобретённых слоёв OME.')
            for index, (plane, acquired) in enumerate(zip(planes, source_z)):
                position = float(plane.attrib['PositionZ'])
                expected = grid['origin_xyz_um'][2]+(acquired+.5)*grid['spacing_zyx_um'][0]
                if (int(plane.attrib['TheZ']) != index or int(plane.attrib['TheC']) != 0
                        or int(plane.attrib['TheT']) != 0 or not math.isfinite(position)
                        or not math.isclose(position, expected, rel_tol=1e-12, abs_tol=1e-12)
                        or plane.attrib.get('PositionZUnit') not in ('µm', 'μm')):
                    raise RouteError('PREDICTION_READBACK', 'OME потерял порядок или физические координаты acquired Z.')
    return a


def write_prediction(destination, unit, image, labels, vectors, logits, normalization, execution):
    """Create, reopen and commit one complete unit; never overwrite a result."""
    indices = validate_prediction(unit, image, labels, vectors, logits)
    destination = Path(destination)
    if destination.exists():
        raise RouteError('PREDICTION_ALREADY_EXISTS', 'Этот immutable результат уже существует; нужна проверка reuse.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent/('.building-'+str(uuid.uuid4()))
    temporary.mkdir()
    grid = unit['grid']; core = labels[indices]
    for name, a, z in [('labels_context.ome.tif', labels, grid['context_source_z']),
                       ('labels_core.ome.tif', core, grid['core_source_z']),
                       ('valid_support_core.ome.tif', np.ones(core.shape, np.uint8), grid['core_source_z']),
                       ('model_input.ome.tif', image, grid['context_source_z'])]:
        _write_stack(temporary/name, a, grid, z)
        reopened = read_stack(temporary/name, a.shape, a.dtype, grid, z)
        if not np.array_equal(reopened, a):
            raise RouteError('PREDICTION_READBACK', 'Массив изменился при OME roundtrip.')
    from .full_route_data import save_npz
    save_npz(temporary/'fields.npz', {'dP': vectors, 'cellprob_logit': logits})
    objects = describe_objects(labels, grid)
    atomic_bytes(temporary/'objects.jsonl', b''.join(canonical(v)+b'\n' for v in objects))
    flags = sorted({f for o in objects for f in o['flags']})
    if not objects: flags.append('VALID_EMPTY_PREDICTION')
    if unit.get('incomplete_halo'): flags.append('INSUFFICIENT_OBSERVED_HALO')
    manifest = {'schema': SCHEMA, 'unit_key': unit['key'], 'binding': unit['binding'], 'grid': grid,
                'route_id': 'DENSE_ORTHOGONAL_3D_REFERENCE', 'route_revision': '0.3',
                'route_profile_sha256': unit['binding']['profile_sha256'], 'route_plan_sha256': identity(unit['route_plan']),
                'normalization': normalization, 'execution': execution, 'context_shape': list(labels.shape),
                'core_shape': list(core.shape), 'ids_preserved_from_context': True,
                'coverage': {'complete': True, 'source': 'PINNED_STOCK_RUN_3D_WHOLE_CONTEXT',
                             'logit_basis': 'THREE_ORIENTATION_SUM', 'components': ['dZ', 'dY', 'dX'],
                             'grid_basis': 'PINNED_CELLPOSE_EVAL_RETURNED_ACQUIRED_GRID'},
                'result': 'NONEMPTY' if objects else 'EMPTY', 'objects_core': len(objects),
                'objects_context': int(len(np.unique(labels))-(0 in labels)),
                'foreground_fraction_core': float(np.count_nonzero(core)/core.size),
                'flags': flags, 'diagnostic_bands': 'UNAVAILABLE_NO_FROZEN_TRAIN_REFERENCE',
                'scientific_model_C': False, 'scientific_qualification': 'NOT_ESTABLISHED',
                'data_kind': unit['data_kind'], 'source_role': unit['role'],
                'files': {n: file_hash(temporary/n) for n in sorted(FILES)}}
    atomic_json(temporary/'inference_manifest.json', manifest)
    atomic_json(temporary/'commit.json', {'schema': SCHEMA, 'unit_key': unit['key'],
                                        'manifest_sha256': file_hash(temporary/'inference_manifest.json')})
    verify_prediction(temporary, unit)
    os.rename(temporary, destination)
    directory = os.open(destination.parent, os.O_RDONLY)
    try: os.fsync(directory)
    finally: os.close(directory)
    return manifest


def verify_prediction(folder, unit, *, arrays=False):
    folder = Path(folder)
    try:
        commit = json.loads((folder/'commit.json').read_text())
        manifest = json.loads((folder/'inference_manifest.json').read_text())
        if (commit['schema'] != SCHEMA or commit['unit_key'] != unit['key']
                or commit['manifest_sha256'] != file_hash(folder/'inference_manifest.json')
                or manifest['schema'] != SCHEMA or manifest['unit_key'] != unit['key']
                or manifest['binding'] != unit['binding'] or manifest['grid'] != unit['grid']
                or set(manifest['files']) != FILES or not manifest['coverage']['complete']
                or manifest['route_plan_sha256'] != identity(unit['route_plan'])
                or any(file_hash(folder/n) != h for n, h in manifest['files'].items())):
            raise ValueError('identity/coverage/checksum')
        shape = (len(unit['grid']['context_source_z']), *unit['grid']['shape_yx'])
        core_shape = (len(unit['grid']['core_source_z']), *unit['grid']['shape_yx'])
        grid = unit['grid']
        labels = read_stack(folder/'labels_context.ome.tif', shape, np.uint32, grid, grid['context_source_z'])
        core = read_stack(folder/'labels_core.ome.tif', core_shape, np.uint32, grid, grid['core_source_z'])
        support = read_stack(folder/'valid_support_core.ome.tif', core_shape, np.uint8, grid, grid['core_source_z'])
        image = read_stack(folder/'model_input.ome.tif', shape, np.float32, grid, grid['context_source_z'])
        indices = validate_grid(unit['grid'])
        with np.load(folder/'fields.npz', allow_pickle=False) as fields:
            validate_prediction(unit, image, labels, fields['dP'], fields['cellprob_logit'])
        if not np.array_equal(core, labels[indices]) or not np.all(support == 1):
            raise ValueError('core/support/IDs')
        objects = [json.loads(s) for s in (folder/'objects.jsonl').read_text().splitlines()]
        if objects != describe_objects(labels, unit['grid']) or len(objects) != manifest['objects_core']:
            raise ValueError('objects')
        expected_coverage = {'complete': True, 'source': 'PINNED_STOCK_RUN_3D_WHOLE_CONTEXT',
                             'logit_basis': 'THREE_ORIENTATION_SUM', 'components': ['dZ', 'dY', 'dX'],
                             'grid_basis': 'PINNED_CELLPOSE_EVAL_RETURNED_ACQUIRED_GRID'}
        if (manifest['route_id'] != unit['route_plan']['route_id']
                or manifest['route_revision'] != unit['route_plan']['revision']
                or manifest['route_profile_sha256'] != unit['binding']['profile_sha256']
                or manifest['coverage'] != expected_coverage
                or manifest['context_shape'] != list(shape) or manifest['core_shape'] != list(core_shape)
                or manifest['ids_preserved_from_context'] is not True
                or manifest['objects_context'] != int(len(np.unique(labels))-(0 in labels))
                or manifest['result'] != ('NONEMPTY' if objects else 'EMPTY')
                or manifest['foreground_fraction_core'] != float(np.count_nonzero(core)/core.size)
                or manifest['scientific_model_C'] is not False
                or manifest['scientific_qualification'] != 'NOT_ESTABLISHED'
                or manifest['data_kind'] != unit['data_kind'] or manifest['source_role'] != unit['role']):
            raise ValueError('semantic prediction metadata')
        expected_flags = {flag for obj in objects for flag in obj['flags']}
        if not objects: expected_flags.add('VALID_EMPTY_PREDICTION')
        if unit.get('incomplete_halo'): expected_flags.add('INSUFFICIENT_OBSERVED_HALO')
        if not expected_flags <= set(manifest['flags']):
            raise ValueError('missing diagnostic flags')
    except (OSError, KeyError, ValueError, TypeError, ET.ParseError, StopIteration) as error:
        raise RouteError('PREDICTION_INTEGRITY_FAILED', 'Повреждён или несовместим завершённый 3D-результат.', path=str(folder)) from error
    return (manifest, image, labels, core) if arrays else manifest


def completeness(units, states):
    expected = len(units)
    counts = {n: 0 for n in ['DONE', 'BLOCKED', 'PENDING', 'FAILED']}
    flags = 0
    for unit in units:
        value = states.get(unit['key'], {'state': 'BLOCKED' if unit['blockers'] else 'PENDING'})
        counts[value['state']] += 1
        flags += value['state'] == 'DONE' and bool(value.get('flags'))
    supported = expected-counts['BLOCKED']
    state = ('UNKNOWN_EXPECTED_UNIVERSE' if expected == 0 else
             ('COMPLETE_WITH_FLAGS' if flags else 'COMPLETE') if counts['DONE'] == expected else 'PARTIAL')
    return {'state': state, 'expected': expected, **counts, 'supported': supported,
            'supported_completed': counts['DONE'], 'flagged_completed': int(flags),
            'technical_completion': counts['DONE'] == expected and expected > 0,
            'scientific_qualification': False}
