"""Freeze TRAIN, CHECK addresses and common protocol before the article GPU runs."""
from study_inputs import study_value
import argparse
import json
import os
from pathlib import Path

import numpy as np
import tifffile
from czi_route import experiment_manager as artifacts, learning_data as data
from czi_route.core import TARGETS, MODEL_SHA256, atomic_json, file_hash
from czi_route.remote_contracts import digest
from czi_route.server.qualification import code_identity
from czi_route.training_plan import explicit_normalization
from czi_route.xy_data import source_manifest, volume

SOURCE = study_value('intake.l16c9')
PAIR = Path(study_value('intake.l17c12'))
EARLY = {study_value('intake.l18c9'): Path(study_value('intake.l18c24')),
         study_value('intake.l19c9'): Path(study_value('intake.l19c24'))}
PAIR_PLAN = study_value('intake.l20c12')
PARENT_SHA = {'488_soma': study_value('intake.l21c26'),
              '647_soma': study_value('intake.l22c26'),
              'DAPI_nucleus': study_value('intake.l23c30')}


def read(path):
    return json.loads(path.read_bytes())


def checked(path, expected):
    if file_hash(path) != expected:
        raise ValueError(f'Checksum mismatch: {path}')
    return path


def tables(run):
    if code_identity() != SOURCE:
        raise ValueError('Expected COMPASS 0.54.5rc3 source')
    old = PAIR/'run'
    plan = read(checked(old/'plan.json', PAIR_PLAN))
    pool = run/'pool'
    (pool/'objects').mkdir(exist_ok=True, parents=True)
    sources = plan['sources'].copy()
    for row in sources:
        ref = row['data']
        src = artifacts.checked(old/'pool', ref)
        dest = pool/ref['file']
        if not dest.exists():
            os.link(src, dest)
        checked(dest, ref['sha256'])
    base = artifacts.checked(old/'pool', plan['initializations'][TARGETS[0]][0]['weights'])
    checked(base, MODEL_SHA256)
    parents = {}
    for target in TARGETS:
        root = old/'targets'/target
        card = read(root/'model-card.json')
        if card['sha256'] != PARENT_SHA[target] or card['updates'] != study_value('intake.l57c70'):
            raise ValueError('Unexpected historical parent')
        parents[target] = str(checked(root/card['file'], PARENT_SHA[target]))
    checks = read(checked(PAIR/'check-intake/CHECK.json',study_value('intake.l60c57')))['rows']
    check_rows = [dict(animal=s['animal'], scene=s['scene'], source_sha256=s['source_sha256'],
                       gt_sha256=s['GT_file_sha256'], path=str(checked(PAIR/'check-intake'/s['GT_file'],s['GT_file_sha256']))) for s in checks]
    for animal, root in EARLY.items():
        intake = root/'intake'
        packet = read(intake/'PACKET_MANIFEST.json')
        volume_proof = read(intake/'VOLUME_GT_VERIFIED.json')
        if packet['source_hash'] != SOURCE or volume_proof['coverage'] != {'check':study_value('intake.l67c83'),'train':study_value('intake.l67c94')}:
            raise ValueError('Wrong build or GT coverage')
        roster = read(checked(intake/'payload/SCENE_ROSTER.json',packet['files']['payload/SCENE_ROSTER.json']['sha256']))
        scenes = {s['scene']:s for s in roster['scenes']}
        for role in ('TRAIN','CHECK'):
            key = f'payload/{role.lower()}/input.json'
            path, manifest, items = source_manifest(checked(intake/key,packet['files'][key]['sha256']),role)
            if packet['project_id'] != manifest['project_id'] or packet['project_id'] != volume_proof['project_id']:
                raise ValueError('Foreign project')
            for s in items:
                scene = scenes[s['scene_key']]
                if s['source_sha256'] != scene['sha256']:
                    raise ValueError('Source binding differs')
                for t in TARGETS:
                    gt = volume_proof['references'][f"{role.lower()}/{s['scene_key']}/{t}"]
                    if gt['snapshot_sha256'] != s['targets'][t]['snapshot']['sha256']:
                        raise ValueError('Volume authority differs from TRAIN/CHECK snapshot')
                    checked(Path(gt['path']),gt['sha256'])
                if role == 'CHECK':
                    check_rows.append(dict(animal=animal,scene=s['scene_key'],source_sha256=scene['sha256'],
                        path=str(path),input_sha256=packet['files'][key]['sha256'],gt={t:s['targets'][t]['snapshot']['sha256'] for t in TARGETS}))
                    continue
                for t in TARGETS:
                    image, labels, support, geom = volume(path,s,t,connect_xy=False)
                    z = geom['source_z']
                    if z != scene['core'] or not support.all():
                        raise ValueError('Unverified core or support')
                    manifest_file = checked(path.parent/s['preparation_manifest']['file'],s['preparation_manifest']['sha256'])
                    observed = read(manifest_file)['source_item']['observed_source_z_0based']
                    cz = [v for v in observed if z[0]-2 <= v <= z[-1]+2]
                    wfile = checked(path.parent/s['context_W']['file'],s['context_W']['sha256'])
                    w = tifffile.imread(wfile)[TARGETS.index(t),[observed.index(v) for v in cz]]
                    context = explicit_normalization(w,geom['P1'],geom['P99_8'],clip=True)
                    indices = [cz.index(v) for v in z]
                    if not np.array_equal(context[indices],image):
                        raise ValueError('Image normalization does not reproduce TRAIN input')
                    geom.update(context_source_z=cz,core_indices=indices)
                    identity = digest(dict(CZI_sha256=scene['sha256'],physical_selector=scene['selectors']))
                    prov = dict(CZI_sha256=scene['sha256'],physical_selector=scene['selectors'],W_sha256=s['W']['sha256'],
                        GT_sha256=s['targets'][t]['snapshot']['sha256'], preparation_sha256=s['preparation_manifest']['sha256'],
                        model_input='CANONICAL_PROCESSED_W',volume_IDs_confirmed=True,
                        normalization=dict(P1=geom['P1'],P99_8=geom['P99_8'],source_Z=cz))
                    row = data.write_source(pool,{'project_id':manifest['project_id'],'biological_unit_id':animal},
                        s['scene_key'],t,role,image,labels,support,geometry=geom,native_identity=identity,
                        provenance=prov,environment='REAL',context_image=context)
                    row['id']=digest(row)
                    sources.append(row)
    trains = {s['provenance']['CZI_sha256'] for s in sources}
    held = {s['source_sha256'] for s in check_rows}
    if len(sources)!=study_value('intake.l116c21') or len({s['scene_id'] for s in sources})!=study_value('intake.l116c66') or len(check_rows)!=study_value('intake.l116c88') or trains & held:
        raise ValueError('TRAIN/CHECK overlap or incomplete cohort')
    for t in TARGETS:
        by_animal=[s['biological_unit_id'] for s in sources if s['target']==t]
        if sorted(by_animal.count(a) for a in set(by_animal)) != [2]*study_value('intake.l120c69'):
            raise ValueError('Unbalanced TRAIN source count')
    sealed=dict(code=SOURCE, parent_plan=PAIR_PLAN, base=str(base), parents=parents,
                sources=sources, check=check_rows, CHECK_used_for_selection=False)
    sealed['id']=digest(sealed)
    atomic_json(run/'inputs.json',sealed)
    data.prepare(pool,sources,run/'dataset','XY')
    atomic_json(run/'inputs-ready.json',dict(id=sealed['id'],source=SOURCE,train_fields=study_value('intake.l127c88'),check_fields=study_value('intake.l127c103'),
        distinct_train_CZI=len(trains),distinct_check_CZI=len(held),overlap=[],dataset_sha256=file_hash(run/'dataset/dataset.json')))
    print('TRAIN ready',sealed['id'],flush=True)


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('run',type=Path)
    tables(ap.parse_args().run)
