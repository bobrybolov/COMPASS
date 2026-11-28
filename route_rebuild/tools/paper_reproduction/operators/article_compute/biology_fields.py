"""Read registered masks, recompute missing native backgrounds, and measure coincident fields."""
from study_inputs import study_value
import argparse
import gzip
import json
import os
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from czi_route import analysis, analysis_domains as domains, analysis_sources, measurement_guard
from czi_route.analysis_contracts import verify_sealed, check_binding
from czi_route.czi import source_identity
from czi_route.analysis_dataset_units import _provenance
from czi_route.analysis_native import NativeReader, Transfer
from czi_route.analysis_object_risk import evidence
from czi_route.core import TARGETS, RouteError, atomic_json, file_hash
from czi_route.measurement_background import measure_background
from czi_route.server.qualification import code_identity

from intake import EARLY, SOURCE, read

RULES = ('GEOMETRY_FRAGMENTED', 'LOW_AXIAL_SUPPORT', 'LOW_CONTRAST', 'LOW_MARGIN')
REFERENCE = study_value('biology_fields.l25c12')
STUDIES = {}
WEEKS = {}
RUN = None


def registration(unit):
    n = unit['native']
    if n['kind'] != 'ORIGINAL_CZI' or n['registration'] != 'VERIFIED_SAME_SOURCE_SCENE_AXES':
        raise ValueError('Unverified native source')
    return [unit['scene_id'], unit['project_id'], unit['source_file_id'], n['file']['sha256'],
            n['scene'], n['origin_xyz_um'], n['source_z'], n['spacing_zyx_um'], unit['grid']]


def initialize(path):
    global RUN, GUARD, DEADLINE, SCRIPT
    RUN = Path(path)
    if code_identity() != SOURCE:
        raise ValueError('Installed COMPASS version differs')
    GUARD = verify_sealed(read(RUN/'common-profile-verified.json'), 'compass.guard-reference/1')
    if GUARD['id'] != REFERENCE or GUARD['fitted_from_CHECK']:
        raise ValueError('Wrong common TRAIN guard')
    DEADLINE = read(RUN/'receipts/lease.json')['unix_deadline'] - 120
    SCRIPT = file_hash(Path(__file__))
    for animal, base in EARLY.items():
        root = Path(read(base/'analysis/ANALYSIS_COMPLETE.json')['analysis_root'])
        p = analysis.plan(root)
        STUDIES[animal] = root, p
        groups = defaultdict(dict)
        for u in p['units']:
            g = groups[u['scene_id']]
            if u['target'] in g or u['state'] != 'READY':
                raise ValueError('Ambiguous local mask')
            g[u['target']] = u
        WEEKS[animal] = dict(groups)


def boundary():
    if time.time() >= DEADLINE:
        raise TimeoutError('Rental deadline')


def bound_native(native):
    # A restored identical CZI may have a new inode/ctime. Bind it in this

    original = native['file_record']
    path = Path(native['file']['path'])
    before = source_identity(path)
    check_binding(native['file'])
    if source_identity(path) != before or original['identity']['size_bytes'] != before['size_bytes']:
        raise ValueError('CZI changed while verifying '+str(path))
    actual = dict(original, path=str(path), identity=before)
    return dict(native, file_record=actual), dict(archived=original['identity'], actual=before,
                                                  sha256=native['file']['sha256'])


def masked_volumes(labels, support, grid, frames):
    result = {}
    vv = float(np.prod(grid['spacing_zyx_um']))
    for name, box in frames.items():
        weights = domains.weights(grid, labels.shape, box) * support
        fg = (labels > 0) & (weights > 0)
        ids, idx = np.unique(labels[fg], return_inverse=True)
        sums = np.bincount(idx, weights=weights[fg]) * vv
        result[name] = dict(volume_um3=float(weights.sum()*vv),
                            mask_um3={int(k): float(v) for k, v in zip(ids, sums)})
    return result


def overlap_pairs(labels_a, labels_b, support, grid):
    indices = [grid['context_source_z'].index(z) for z in grid['core_source_z']]
    counts = {}
    for i in indices:
        both = support[i] & (labels_a[i] > 0) & (labels_b[i] > 0)
        code = (labels_a[i][both].astype('uint64') << np.uint64(32)) | labels_b[i][both].astype('uint64')
        for packed, count in zip(*np.unique(code, return_counts=True)):
            k = int(packed)
            counts[k] = counts.get(k,0) + int(count)
    return [[k >> 32, k & 0xffffffff, n] for k, n in sorted(counts.items())]


def anchor_index(point, grid, shape, support):
    ix, iy, z = np.floor((np.asarray(point)-grid['origin_xyz_um']) /
                         np.asarray(grid['spacing_zyx_um'])[::-1]).astype(int)
    if z not in grid['core_source_z'] or not (0 <= ix < shape[2] and 0 <= iy < shape[1]):
        return None
    location = grid['context_source_z'].index(z), iy, ix
    return location if support[location] else None


def describe(row, result, unit, profiles, bg):
    fl = row['fluorescence']
    original = fl['background'] or {}
    fl['background'] = bg
    source = fl.get('context') or {}
    context = row['context']
    median = source.get('median')
    valid = bg.get('state') == 'OBSERVED'
    contrast = ((median-bg['median'])/(1.4826*bg['MAD'])
                if valid and bg.get('MAD') and median is not None else None)
    qc = dict(row.get('QC') or {})
    qc['contrast'] = contrast if row['observed_complete'] and source.get('digital_endpoint_fraction') == 0 else None
    row['QC'] = qc
    row.update(_provenance(unit, result, row, profiles))
    flags = {r['feature_id']: r['state'] for r in evidence(row) if r['feature_id'] in RULES}
    q = source.get('q_raw_J_over_V')
    return dict(id=row['id'], key=row['object_key'], point=context['anchor_xyz_um'],
                complete=row['observed_complete'], z=context['occupied_source_z'], rules=flags,
                original_background=original.get('reason') or original.get('state'), background=bg,
                q_raw=q, q_net=q-bg['median'] if valid and q is not None else None,
                digital_endpoint_fraction=source.get('digital_endpoint_fraction'), contrast=contrast,
                volume_um3=context['volume_um3'], axis_ratio_L1_L2=context['axis_ratio_L1_L2'],
                axis_ratio_L2_L3=context['axis_ratio_L2_L3'], bbox_extent=context['bbox_extent'],
                sphericity=(row.get('surface') or {}).get('sphericity'),
                core_raw={k:(fl.get('core') or {}).get(k) for k in ('V_um3','J_raw','q_raw_J_over_V')})


def field(job):
    animal, scene = job
    boundary()
    root, plan = STUDIES[animal]
    selected = WEEKS[animal][scene]
    if set(selected) != set(TARGETS) or len({json.dumps(registration(u),sort_keys=True) for u in selected.values()}) != 1:
        raise ValueError('Different registered sources in '+scene)
    folder = RUN/'biology'/animal
    folder.mkdir(exist_ok=True,parents=True)
    out = folder/(scene+'.json.gz')
    receipt = out.with_suffix('.receipt.json')
    binding = dict(plan=plan['id'], source=SOURCE, program=SCRIPT, guard=REFERENCE, units={t:u['key'] for t,u in selected.items()})
    if receipt.exists():
        prev=read(receipt)
        if prev['binding'] != binding or file_hash(out) != prev['sha256']:
            raise ValueError('Cannot reuse changed field '+scene)
        return scene
    arrays = {t:analysis_sources.load_unit(u) for t,u in selected.items()}
    support = arrays[TARGETS[0]][1].astype(bool)
    labels = {t:v[0] for t,v in arrays.items()}
    if not all(np.array_equal(v[1],support) for v in arrays.values()):
        raise ValueError('Unequal observed support')
    first = selected[TARGETS[0]]
    grid = first['grid']
    if len(grid['core_source_z']) != study_value('biology_fields.l166c37'):
        raise ValueError('Unexpected CORE depth')
    whole = domains.core_domain(grid,support.shape)
    frames = {t:measurement_guard.evaluate([],support,u['grid'],t,GUARD,
                  native_pitch_zyx=u['native']['spacing_zyx_um'],
                  coordinate_error_xyz_um=u['native']['coordinate_error_xyz_um'])['frame'] for t,u in selected.items()}
    inner = domains.intersect(list(frames.values()))
    union = np.logical_or.reduce([a>0 for a in labels.values()])
    tissue, tissue_reason = domains.tissue_array(plan['profiles'].get('tissue'), first, support.shape)
    record = dict(schema='compass.article-local-field/1', animal=animal, scene=scene,
                  source_sha256=first['native']['file']['sha256'], source_file=Path(first['native']['file']['path']).name,
                  selectors=first['native']['scene']['selectors'], grid=grid, guard=REFERENCE,
                  frames=dict(whole=whole,inner=inner,channel=frames), tissue_reason=tissue_reason,
                  channels={},overlaps={})
    for t,u in selected.items():
        result, rows = analysis.read_unit(root,u,objects=True)
        masks = labels[t]
        volumes = masked_volumes(masks,support,grid,dict(whole=whole,inner=inner))
        tissue_domains = masked_volumes(masks,support & tissue,grid,dict(whole=whole,inner=inner)) if tissue is not None else None
        obs = []
        native, native_receipt = bound_native(u['native'])
        with NativeReader(native) as reader:
            transfer = Transfer(grid, masks.shape, reader)
            for row in rows:
                boundary()
                fl = row['fluorescence']
                if fl.get('source_identity') != native['file']['sha256'] and fl.get('context'):
                    raise ValueError('Unmatched RAW object source')
                bg = fl.get('background') or {}
                if bg.get('state') != 'OBSERVED':
                    try:
                        bg = measure_background(masks,support,grid,row,reader,transfer,union,boundary=boundary)
                    except RouteError as e:
                        bg = dict(state='UNSUPPORTED',reason=e.code,median=None,MAD=None)
                obj = describe(row,result,u,plan['profiles'],bg)
                idx = anchor_index(obj['point'],grid,masks.shape,support)
                obj['core'] = idx is not None
                obj['inner'] = bool(obj['core'] and measurement_guard.point_inside(obj['point'],inner))
                obj['tissue'] = bool(tissue[idx]) if idx is not None and tissue is not None else None
                obj['at_anchor'] = {d:int(a[idx]) for d,a in labels.items()} if idx is not None else {}
                obs.append(obj)
        if not np.isclose(sum(volumes['whole']['mask_um3'].values()), sum(r['core']['volume_um3'] for r in rows)):
            raise ValueError('Object-volume conservation failed')
        record['channels'][t] = dict(objects=obs, volumes=volumes, tissue=tissue_domains,
                                      raw=result['raw'], weights=u['model_sha256'], method=u['method'],
                                      mode=u['mode'], labels=u['labels']['sha256'], unit=u['key'],
                                      native_verification=native_receipt)
    for i,a in enumerate(TARGETS):
        for b in TARGETS[i+1:]:
            record['overlaps'][a+'|'+b]=overlap_pairs(labels[a],labels[b],support,grid)
    temp = out.with_suffix('.part')
    with gzip.open(temp,'wt',encoding='utf-8',compresslevel=4) as f:
        json.dump(record,f,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    os.replace(temp,out)
    atomic_json(receipt,dict(binding=binding, sha256=file_hash(out), animal=animal, scene=scene,
                             counts={t:len(v['objects']) for t,v in record['channels'].items()}))
    return scene


def checked_field(job):
    try:
        return field(job)
    except RouteError as error:
        raise ValueError(f'{job}: {error.code}: {error}') from None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('run', type=Path)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--sample', type=int)
    args=parser.parse_args()
    initialize(args.run)
    jobs=[(a,s) for a in sorted(WEEKS) for s in sorted(WEEKS[a])]
    if args.sample:
        jobs=jobs[:args.sample]
    with ProcessPoolExecutor(args.workers, initializer=initialize,initargs=(args.run,)) as pool:
        for scene in pool.map(checked_field,jobs,chunksize=1):
            print(scene,flush=True)
    print('Verified fields',len(jobs),flush=True)


if __name__ == '__main__':
    main()
