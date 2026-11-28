"""Count geometric associations on the original, aligned context masks of SRC-021."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from io import BytesIO
from math import fsum
from pathlib import Path

import numpy as np
import tifffile

CHANNELS = ('488_soma', '647_soma', 'DAPI_nucleus')
ANIMALS = (study_value('pair_overlap_fields.l18c11'), study_value('pair_overlap_fields.l18c23'))
STATES = ('qualified', 'weak', 'ambiguous', 'zero')
FLAGS = {'GEOMETRY_FRAGMENTED', 'LOW_AXIAL_SUPPORT', 'LOW_CONTRAST', 'LOW_MARGIN'}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_array(path, expected_hash):
    data = path.read_bytes()
    assert sha(data) == expected_hash, path
    with tifffile.TiffFile(BytesIO(data)) as image:
        assert image.series[0].axes == 'ZYX'
        return image.asarray(maxworkers=1)


@lru_cache
def full_support(path, digest):
    array = read_array(path, digest)
    assert np.all(array == 1), path
    return array.shape


def intersection(a, b, na, nb):
    hit = (a > 0) & (b > 0)
    codes = a[hit].astype(np.int64) * nb + b[hit]
    return np.bincount(codes, minlength=na * nb).reshape(na, nb)


def association(row, reverse, own_id):
    j = int(np.argmax(row))
    best = row[j]
    if best == 0:
        return 'zero', None
    if best < .30:
        return 'weak', None
    rival = max(np.sort(row)[-2], np.sort(reverse[:, j])[-2])
    if int(np.argmax(reverse[:, j])) != own_id or best - rival < .10:
        return 'ambiguous', None
    return 'qualified', j


def enclosure(cut_row, nvoxels, soma_at_anchor):
    parts = cut_row / nvoxels
    soma = int(np.argmax(parts))
    if parts[soma] == 0:
        return 'zero', None
    if parts[soma] < .50 or soma != soma_at_anchor:
        return 'weak', None
    if parts[soma] - np.sort(parts)[-2] < .10:
        return 'ambiguous', None
    return 'qualified', soma


def load_masks(animal, field, assets):
    labels = []
    grids = []
    for target in CHANNELS:
        data = field['source_channels'][target]
        grid = data['grid']
        assert grid['axes'] == 'ZYX'
        digest = data['files']['labels']['sha256']
        support = data['files']['support']
        if animal == ANIMALS[0]:
            path = assets / (digest + '.tif')
            assert full_support(assets/(support['sha256']+'.tif'), support['sha256']) == (study_value('pair_overlap_fields.l84c90'), study_value('pair_overlap_fields.l84c94'), study_value('pair_overlap_fields.l84c99'))
        else:
            folder = assets/'project'/field['scene_id']/target/'FINETUNE_XY_ADAPTIVE'
            paths = list(folder.glob('*/labels_context.ome.tif'))
            assert len(paths) == 1
            path = paths[0]
            assert data['observed_support_authority'] == 'EXACT_SHA_RECOVERED_NATIVE_RECTANGLE'
            assert support == {'sha256': None, 'state': 'VERIFIED'}
        image = read_array(path, digest)
        assert image.dtype == np.uint32
        assert image.shape == (len(grid['context_source_z']), *grid['shape_yx'])
        labels.append(image)
        grids.append(grid)
    assert grids[0] == grids[1] == grids[2]
    return labels, grids[0]


def field_result(job):
    animal, field, assets, obj, ledger = job
    masks, grid = load_masks(animal, field, assets)
    th, neun, dapi = masks
    # All saved labels that touch the nine-plane core have a row in the object table.
    iz = [grid['context_source_z'].index(i) for i in grid['core_source_z']]
    counts = [np.bincount(m[m > 0]) for m in masks]
    for ch, labels, sizes, objects in zip(CHANNELS, masks, counts, obj):
        assert sizes.size >= 2, (animal, field['scene_id'], ch)
        assert set(np.unique(labels[iz])) - {0} == set(objects)
    n_th, n_neun, n_dapi = counts
    tn = intersection(th, neun, len(n_th), len(n_neun))
    dn = intersection(dapi, neun, len(n_dapi), len(n_neun))
    dt = intersection(dapi, th, len(n_dapi), len(n_th))
    denom = n_th[:, None] + n_neun[None, :] - tn
    original = np.divide(tn, denom, out=np.zeros_like(tn, dtype=float), where=denom > 0)
    # Full geometry is used to match partners, only the anchor supplies the counting frame.
    nuc_at = {}
    for i, r in obj[2].items():
        point = (np.asarray(r['point']) - grid['origin_xyz_um']) / np.asarray(grid['spacing_zyx_um'])[::-1]
        x, y, abs_z = np.floor(point).astype(int)
        if abs_z in grid['context_source_z']:
            z = grid['context_source_z'].index(abs_z)
            nuc_at[i] = (th[z, y, x], neun[z, y, x])
    raw = [{i for i,r in objects.items() if r['COMMON_P10']} for objects in obj]
    diag = [{i for i,r in objects.items() if r['UNION_4']} for objects in obj]
    dropped = []
    for a, objects in enumerate(obj):
        bad = {i for i,r in objects.items() if 'TRUE' in r['rule'].values()}
        assert all(set(r['rule']) == FLAGS for r in objects.values())
        assert diag[a] == raw[a] - bad
        dropped.append(bad)
    volume = ledger['volume_um3']
    frame = ledger['frame']
    assert np.isclose(np.prod(np.subtract(frame['upper_xyz_um'], frame['lower_xyz_um'])), volume, rtol=2e-9)
    results = []
    def emit(stage, key, n, base, anchor):
        results.append(dict(animal=animal, field=field['scene_id'], czi=ledger['source_file'], sampling=stage,
                            anchor=anchor, metric=key, n=n, n_anchor=len(base), frame_um3=volume))
    stages = [('all_anchors_all_partners', raw, False), ('strict_anchors_all_partners', diag, False),
              ('strict_anchors_qc_partners', diag, True)]
    for stage, anchors, exclude in stages:
        tns = original.copy()
        dts, dns = dt.copy(), dn.copy()
        if exclude:
            tns[list(dropped[0]), :] = 0
            tns[:, list(dropped[1])] = 0
            dts[:, list(dropped[0])] = 0
            dns[:, list(dropped[1])] = 0
        t, n, d = anchors
        neun_with_th = set()
        for base, direction, matrix in ((t, 'TH_to_NeuN', tns), (n, 'NeuN_to_TH', tns.T)):
            calls = []
            for i in base:
                state = association(matrix[i], matrix, i)[0]
                calls.append(state)
                if direction == 'NeuN_to_TH' and state == 'qualified':
                    neun_with_th.add(i)
            for state in STATES:
                emit(stage, direction+'_'+state, calls.count(state), base, direction.split('_')[0])
        dapi_classes = defaultdict(int)
        nuclei_per_neun = defaultdict(int)
        for i in d:
            a = enclosure(dts[i], n_dapi[i], nuc_at[i][0])[0]
            b, soma_n = enclosure(dns[i], n_dapi[i], nuc_at[i][1])
            if b == 'qualified':
                nuclei_per_neun[soma_n] += 1
            for direction, state in [('DAPI_to_TH', a), ('DAPI_to_NeuN', b)]:
                dapi_classes[direction+'_'+state] += 1
            if a == b == 'zero':
                category = 'DAPI_zero_both'
            elif a == b == 'qualified':
                category = 'DAPI_qualified_both'
            elif a == 'qualified':
                category = 'DAPI_qualified_only_TH'
            elif b == 'qualified':
                category = 'DAPI_qualified_only_NeuN'
            else:
                category = 'DAPI_neither_qualified_but_overlap'
            dapi_classes[category] += 1
        for direction in ['DAPI_to_TH', 'DAPI_to_NeuN']:
            assert sum(dapi_classes[direction+'_'+s] for s in STATES) == len(d)
            for state in STATES:
                emit(stage,direction+'_'+state,dapi_classes[direction+'_'+state],d,'DAPI')
        partition = ['DAPI_zero_both','DAPI_qualified_both','DAPI_qualified_only_TH',
                     'DAPI_qualified_only_NeuN','DAPI_neither_qualified_but_overlap']
        assert sum(dapi_classes[s] for s in partition) == len(d)
        for key in partition:
            emit(stage, key, dapi_classes[key],d,'DAPI')
        none, one, many = ({i for i in n if nuclei_per_neun[i] == 0}, {i for i in n if nuclei_per_neun[i] == 1},
                           {i for i in n if nuclei_per_neun[i] > 1})
        assert len(none) + len(one) + len(many) == len(n)
        for key, ids in [('NeuN_with_0_eligible_DAPI', none), ('NeuN_with_1_eligible_DAPI', one),
                         ('NeuN_with_multiple_eligible_DAPI', many), ('NeuN_with_TH_and_1_eligible_DAPI', one & neun_with_th)]:
            emit(stage, key, len(ids), n, 'NeuN')
        # Independent binary voxel test. Counts from the intersection matrices have to agree.
        if exclude or stage == 'all_anchors_all_partners':
            keep_th = np.arange(len(n_th)) > 0
            keep_neun = np.arange(len(n_neun)) > 0
            if exclude:
                keep_th[list(dropped[0])] = False
                keep_neun[list(dropped[1])] = False
            has_any_soma = set(np.unique(dapi[keep_th[th] | keep_neun[neun]]))
        assert dapi_classes['DAPI_zero_both'] == len(d - has_any_soma)
    return results


def run(root, output, workers):
    pair = root/'COMPASS-SNc-6w8w-20261124.o6Vqoz'
    receipt = json.loads((pair/'source-receipt.json').read_bytes())['files']
    assert all(sha((pair/f).read_bytes()) == receipt[f] for f in ['objects.jsonl.gz','fields.json'])
    ledgers = {(r['animal'], r['scene']):r for r in json.loads((pair/'fields.json').read_bytes()) if r['target']==CHANNELS[0]}
    grouped = defaultdict(lambda: defaultdict(dict))
    with gzip.open(pair/'objects.jsonl.gz','rt') as f:
        for line in f:
            r = json.loads(line)
            group = grouped[r['animal'],r['scene']][r['target']]
            assert r['object_id'] not in group
            group[r['object_id']] = {k:r[k] for k in ['rule','COMMON_P10','UNION_4','point']}
    jobs = []
    for animal, aset in zip(ANIMALS, ('COMPASS-1p5-P10-full-20261122-rlmVsi4L/context-masks',
                                       study_value('pair_overlap_fields.l222c39'))):
        src = root/'COMPASS-common-P10-1wvpxvdk'/(animal+'-common-P10.json')
        for field in json.loads(src.read_bytes())['summary']['fields'].values():
            key = animal,field['scene_id']
            grp = grouped[key]
            jobs.append((animal,field,root/aset,[grp[t] for t in CHANNELS],ledgers[key]))
    assert len(jobs) == len(ledgers) == study_value('pair_overlap_fields.l228c40')
    results=[]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for n, rows in enumerate(pool.map(field_result, jobs), 1):
            results.extend(rows)
            if n % study_value('pair_overlap_fields.l233c19') == 0: print(n, 'fields', flush=True)
    aggregates=defaultdict(list)
    for row in results:
        aggregates[row['animal'],row['sampling'],row['anchor'],row['metric']].append(row)
    for (animal,stage,anchor,key), rows in aggregates.items():
        assert len(rows) == {ANIMALS[0]:study_value('pair_overlap_fields.l238c40'),ANIMALS[1]:study_value('pair_overlap_fields.l238c55')}[animal]
        results.append(dict(animal=animal, field='ALL_FIELDS', czi='', sampling=stage, anchor=anchor, metric=key,
                            n=sum(r['n'] for r in rows), n_anchor=sum(r['n_anchor'] for r in rows),
                            frame_um3=fsum(r['frame_um3'] for r in rows)))
    for r in results:
        r['fraction'] = r['n']/r['n_anchor'] if r['n_anchor'] else ''
        r['density_per_mm3'] = 1e9*r['n']/r['frame_um3']
    with output.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(results[0]),lineterminator='\n')
        writer.writeheader()
        writer.writerows(results)
    print(len(results),'rows;',sha(output.read_bytes()), flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,default=Path(study_value('pair_overlap_fields.l254c63')))
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--workers',type=int,default=4)
    args=parser.parse_args()
    run(args.source_root,args.output,args.workers)
