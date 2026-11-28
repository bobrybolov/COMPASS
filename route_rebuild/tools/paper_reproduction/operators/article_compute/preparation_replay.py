"""Replay one preregistered eight-week native CHECK field through pinned current P05."""
from study_inputs import study_value
import argparse
import json
from pathlib import Path

import numpy as np
from czi_route import czi
from czi_route.core import TARGETS, atomic_json, file_hash


def extract(inventory, destination):
    roster = json.loads(inventory.read_bytes())
    field = min((x for x in roster['scenes'] if x['role'] == 'CHECK_DEVELOPMENT'),
                key=lambda x: x['scene_id'])
    parsed = czi.import_czi(Path(field['source']))
    assert parsed['file']['content_sha256'] == field['source_sha256']
    matches = [s for s in parsed['scenes'] if s['selectors']['S'] == field['native_scene_index']]
    assert len(matches) == 1
    scene = matches[0]
    assert scene['source_z'] == field['master_source_z'] and not scene['errors']
    stacks = czi.read_scene(parsed['file'], scene)
    destination.mkdir(parents=True, exist_ok=True)
    payload = destination / 'native.npz'
    with payload.with_suffix('.part').open('wb') as stream:
        np.savez_compressed(stream, **stacks)
    payload.with_suffix('.part').replace(payload)
    atomic_json(destination / 'binding.json', dict(choice='FIRST_LEXICAL_REGISTERED_8W_CHECK_SCENE',
        field=field, scene=scene, roster_sha256=file_hash(inventory), raw_sha256=file_hash(payload)))


def compare(run):
    from czi_route.backends import AuthorBackends
    from czi_route.preparation import prepare_images
    from czi_route.server.qualification import code_identity
    from czi_route.training_plan import explicit_normalization
    from czi_route.xy_volume_input import image_hash
    import tifffile
    from intake import SOURCE, checked, read
    dst = run / 'preparation-replay'
    source = read(dst / 'binding.json')
    assert code_identity() == SOURCE
    field, scene = source['field'], source['scene']
    proof = read(run / 'common/ready.json')
    roster = read(checked(run / 'common/plan.json', proof['sha256']))
    rows = {r['target']: r for r in roster['roster'] if r['animal'] == study_value('preparation_replay.l45c71') and r['scene'] == field['scene_id']}
    assert set(rows) == set(TARGETS) and scene['source_sha256'] == field['source_sha256']
    assert scene['selectors']['S'] == field['native_scene_index']
    with np.load(checked(dst / 'native.npz', source['raw_sha256']), allow_pickle=False) as data:
        raw = {t: data[t] for t in TARGETS}
    backend = AuthorBackends(Path(study_value('preparation_replay.l50c34')))
    W, manifest = prepare_images(raw, scene, dict(source_z=field['core_source_z']), backend)
    out = []
    for i,t in enumerate(TARGETS):
        r = rows[t]
        assert r['catalog']['source_sha'] == scene['source_sha256'] and r['grid']['source_z'] == field['context_source_z']
        old = r['recover']
        archive = tifffile.imread(checked(Path(old['path']), old['sha256']))
        z = field['context_source_z']
        a = archive[i, [old['observed_z'].index(k) for k in z]]
        b = W['W_'+t][[scene['source_z'].index(k) for k in z]]
        def normalize(v):
            lo, hi = np.percentile(v.astype(np.float64), [1,99.8], method='linear')
            return explicit_normalization(v, float(lo), float(hi), clip=True)
        na, nb = normalize(a), normalize(b)
        assert image_hash(na) == r['image_sha256'] and a.shape == b.shape == na.shape == nb.shape
        delta = np.abs(a.astype(np.float64) - b)
        scaled = np.abs(na.astype(np.float64) - nb)
        out.append(dict(target=t, voxels=int(a.size), W_exact=bool(np.array_equal(a,b)),
            normalized_exact=bool(np.array_equal(na,nb)), mean_abs_W=float(delta.mean()),
            max_abs_W=float(delta.max()), mean_abs_normalized=float(scaled.mean()),
            p99_abs_normalized=float(np.percentile(scaled,99)), max_abs_normalized=float(scaled.max()),
            old_normalized_sha256=image_hash(na), current_normalized_sha256=image_hash(nb),
            normalized_gt_001_fraction=float(np.mean(scaled>0.01)), current_generation=manifest['model_preparation_generation'][t]))
    atomic_json(dst/'comparison.json', dict(animal=study_value('preparation_replay.l74c51'), scene=field['scene_id'], choice=source['choice'],
        selectors=scene['selectors'], source_sha256=scene['source_sha256'], raw_package_sha256=source['raw_sha256'],
        core=field['core_source_z'], context=field['context_source_z'], release=SOURCE, plan=roster['id'],
        sample_scope='ONE_FIXED_FIELD_THREE_CHANNELS', channels=out))
    print(json.dumps(out),flush=True)


if __name__ == '__main__':
    import sys
    if sys.argv[1] == 'extract': extract(*map(Path, sys.argv[2:]))
    else: compare(Path(sys.argv[2]))
