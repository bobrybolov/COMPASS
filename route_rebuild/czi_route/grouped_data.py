"""Materialized SYN TRAIN-only inputs for the group executor, never human GT."""
from __future__ import annotations

import io
import json
from pathlib import Path
import shutil
import uuid

import numpy as np

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity
from .sections import SectionGeometry, extract_section, ORIENTATIONS
from .synthetic_3d import phantom, normalized_core


def expected_sources(parent, cell):
    rows = {r['design_cell_id']: r for r in parent['catalog']['rows']}
    return [(key, rows[key], source) for key in cell['train_cells']
            for source in rows[key]['targets'][cell['target']]['TRAIN']]


def prepare(directory, parent, cell, seed, poll=lambda: None, progress=None):
    """No CHECK/outer-excluded array is created or read, even for a preview."""
    import torch
    from cellpose import dynamics
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    if file_hash(Path(dynamics.__file__)) != CELLPOSE_DYNAMICS_SHA256:
        raise RouteError('FLOW_BACKEND_MISMATCH', 'Изменился закреплённый генератор flows.')
    directory = Path(directory)
    building = directory/('.data-'+uuid.uuid4().hex)
    building.mkdir()
    manifest = dict(schema='czi-route.grouped-SYN-data/1', target=cell['target'],
        sources={}, pools=[], CHECK_arrays_created=0, outer_excluded_arrays_created=0,
        truth_class='SYNTHETIC_NOT_HUMAN_GT', geometry='ACQUIRED_CORE_ZYX',
        flow_backend_sha256=CELLPOSE_DYNAMICS_SHA256, flow_before_padding=True,
        preparation_reference='FIXED_EXTERNAL_SYN_FUNCTION_NO_FITTING', files={})
    arrays = {}
    sources = expected_sources(parent, cell)
    try:
        for si, (key, row, source) in enumerate(sources):
            poll()
            sid = source['source_id']
            sample_seed = int(identity([seed, sid, cell['target']])[:8], 16)
            volume = phantom(sample_seed)
            image, norm = normalized_core(volume, True)
            geometry = SectionGeometry(tuple(image.shape), (2., 1., 1.), tuple(range(2, 11)))
            labels, support = volume['labels'][2:11], volume['support'][2:11]
            stem = f'source-{si:03d}'
            stream = io.BytesIO()
            np.savez_compressed(stream, image=image, labels=labels, support=support)
            atomic_bytes(building/(stem+'.npz'), stream.getvalue())
            digest = file_hash(building/(stem+'.npz'))
            manifest['sources'][sid] = dict(design_cell_id=key, project_id=row['project_id'],
                role='TRAIN', file=stem+'.npz', sha256=digest,
                declared_metadata_GT_id=source['GT_release_id'],
                actual_SYN_array_release_sha256=digest, normalization=norm,
                geometry=geometry.manifest())
            for orientation in ORIENTATIONS:
                n = source['tile_counts'][orientation]
                if not 1 <= n <= geometry.count(orientation):
                    raise RouteError('GROUP_SYN_POOL', 'SYN-профиль не материализует такой размер pool.')
                indices = np.linspace(0, geometry.count(orientation)-1, n, dtype=int).tolist()
                keys = []
                for i, section_index in enumerate(indices):
                    poll()
                    section = extract_section(image, labels, support, geometry, orientation, section_index)
                    flows = dynamics.labels_to_flows([section.labels.copy()], files=None,
                        device=torch.device('cpu'), redo_flows=True, niter=None, return_flows=True)[0]
                    if flows.shape != (4, *section.image.shape) or not np.isfinite(flows).all():
                        raise RouteError('FLOW_TARGET_OUTPUT', 'Некорректные flows полного сечения.')
                    tile = f'{stem}-{orientation}-{i:02d}'
                    keys.append(tile)
                    # The engineering model accepts native small sections. This
                    # is explicitly a different size/dose profile from CPSAM256.
                    inputs = np.zeros((3, *section.image.shape), np.float32)
                    inputs[0] = section.image
                    arrays[tile+'_image'] = inputs
                    arrays[tile+'_labels'] = section.labels
                    arrays[tile+'_support'] = section.support
                    arrays[tile+'_flow'] = flows[2:].astype(np.float32)
                manifest['pools'].append(dict(source_id=sid, design_cell_id=key,
                    orientation=orientation, tiles=keys, section_indices=indices, role='TRAIN'))
            if progress:
                progress(si+1, len(sources), 'SYN TRAIN: объёмы, YX/ZX/ZY и fresh full-section flows')
        stream = io.BytesIO()
        np.savez_compressed(stream, **arrays)
        atomic_bytes(building/'tiles.npz', stream.getvalue())
        manifest['M'] = max(len(p['tiles']) for p in manifest['pools'])
        if manifest['M'] != cell['M']:
            raise RouteError('GROUP_SYN_POOL', 'Фактический M отличается от frozen outer TRAIN.')
        manifest['files'] = {p.name: dict(bytes=p.stat().st_size, sha256=file_hash(p))
                             for p in sorted(building.iterdir()) if p.is_file()}
        atomic_json(building/'manifest.json', manifest)
        building.rename(directory/'data')
        return manifest
    finally:
        if building.exists():
            shutil.rmtree(building)


def validate(directory, parent, cell):
    root = Path(directory)/'data'
    data = json.loads((root/'manifest.json').read_text())
    expected = expected_sources(parent, cell)
    if (data['schema'] != 'czi-route.grouped-SYN-data/1' or data['target'] != cell['target']
            or data['CHECK_arrays_created'] != 0 or data['outer_excluded_arrays_created'] != 0
            or data['truth_class'] != 'SYNTHETIC_NOT_HUMAN_GT' or data['M'] != cell['M']):
        raise RouteError('GROUP_DATA_CHANGED', 'Неверный scoped SYN dataset.')
    if set(data['sources']) != {s['source_id'] for _, _, s in expected}:
        raise RouteError('GROUP_DATA_CHANGED', 'Источник вне outer TRAIN либо неполный состав.')
    required = []
    for key, row, source in expected:
        actual = data['sources'][source['source_id']]
        if (actual['role'] != 'TRAIN' or actual['design_cell_id'] != key
                or actual['project_id'] != row['project_id']
                or actual['declared_metadata_GT_id'] != source['GT_release_id']
                or actual['sha256'] != actual['actual_SYN_array_release_sha256']
                or data['files'][actual['file']]['sha256'] != actual['sha256']):
            raise RouteError('GROUP_DATA_CHANGED', 'Изменена lineage массива.')
        for orientation in ORIENTATIONS:
            required.append((source['source_id'], key, orientation, source['tile_counts'][orientation]))
    actual = [(p['source_id'], p['design_cell_id'], p['orientation'], len(p['tiles'])) for p in data['pools']]
    if actual != required or any(p['role'] != 'TRAIN' for p in data['pools']):
        raise RouteError('GROUP_DATA_CHANGED', 'Изменён состав TRAIN pools.')
    names = {p.name for p in root.iterdir()}
    if names != set(data['files']) | {'manifest.json'}:
        raise RouteError('GROUP_DATA_CHANGED', 'Неверный состав файлов dataset.')
    for name, record in data['files'].items():
        f = root/name
        if f.is_symlink() or f.parent != root or f.stat().st_size != record['bytes'] or file_hash(f) != record['sha256']:
            raise RouteError('GROUP_DATA_CHANGED', 'Изменён SYN-массив.', file=name)
    return data


def load_tiles(directory):
    with np.load(Path(directory)/'data/tiles.npz', allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def objective_items(phase, data, arrays):
    """Every complete weighted sweep sums to one exactly as a rational recipe."""
    from fractions import Fraction
    total = Fraction()
    pools = {(p['source_id'], p['orientation']): p for p in data['pools']}
    for row in phase['pool_weights']:
        pool = pools[(row['source_id'], row['orientation'])]
        if pool['design_cell_id'] not in phase['gradient_cells'] or len(pool['tiles']) != row['valid_tiles']:
            raise RouteError('GROUP_OBJECTIVE', 'Pool не соответствует gradient manifest.')
        weight = Fraction(row['weight_numerator'], row['weight_denominator'])
        for key in pool['tiles']:
            total += weight
            yield key, weight, tuple(arrays[key+'_'+n] for n in ('image', 'labels', 'support', 'flow'))
    if total != 1:
        raise RouteError('GROUP_OBJECTIVE', 'Веса полного прохода должны давать ровно1.')
