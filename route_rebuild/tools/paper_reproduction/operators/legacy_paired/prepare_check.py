"""Reconcile archival GT locally and map native RAW to its exact nested XY grid."""
from study_inputs import study_value
from collections import defaultdict
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
from czi_route.core import TARGETS, atomic_json, file_hash
from czi_route.geometry import area_resample
from czi_route.training_plan import explicit_normalization

scratch=Path(study_value('legacy_paired/prepare_check.l14c13'))
root=Path(__file__).resolve().parent
pair=scratch/'COMPASS-AF488-pair-20261123.VrKdCMnm'
report=scratch/study_value('legacy_paired/prepare_check.l17c15')
archive=scratch/'COMPASS-archival-comparison-20261123.pa4J6w'

def load(path):
    return json.loads(Path(path).read_bytes())

def import_path(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def store(path,data):
    temporary=path.with_suffix('.part')
    with temporary.open('wb') as stream:
        np.savez_compressed(stream,**data)
    temporary.replace(path)

@lru_cache
def opened(project,name,sha):
    path=raw.source_path(project,name)
    assert file_hash(path)==sha,path
    return raw.CziFile(str(path))

reader=import_path('archive_check',scratch/'COMPASS-CHECK-DENSITY.XtUOG96e/read_real_check.py')
raw=import_path('archive_native',archive/'raw_audit.py')
guard=load(pair/'study-inputs/P10-authority.json')['guard']
manual=load(report/'manual-CHECK.json')
bindings=load(pair/'study-inputs/STUDY.json')
raw_rows=defaultdict(list)
for f in [archive/'raw-fields.jsonl',*(archive/f'raw-{name}-{i}.jsonl' for name in manual['animals'] for i in range(2))]:
    with f.open() as stream:
        for line in stream:
            x=json.loads(line)
            a=raw_rows[x['project'],x['sha256'],x['target'],tuple(x['z'])]
            if x not in a:
                a.append(x)
raws=root/'check-native'
private=root/'ground-truth'
for folder in (raws,private):
    folder.mkdir(exist_ok=True)

bound=[]
for animal, method in ((study_value('legacy_paired/prepare_check.l60c24'),reader.newer),(study_value('legacy_paired/prepare_check.l60c50'),reader.older)):
    masks={}
    original=reader.physical_row
    def capture(name,scene,target,z,spacing,native,labels,support,guard,refs):
        masks[scene,target]=(labels,support)
        return original(name,scene,target,z,spacing,native,labels,support,guard,refs)
    reader.physical_row=capture
    actual={}
    for target in TARGETS:
        for row in method(pair,guard,target):
            actual[row['scene_id'],target]=row
    reader.physical_row=original
    assert len(actual)==study_value('legacy_paired/prepare_check.l72c24')
    for field in manual['animals'][animal]:
        scene,name=field['scene_id'],field['scene_label']
        split='6w' if animal==study_value('legacy_paired/prepare_check.l75c30') else '8w'
        ident=split+'-'+name
        raw_arrays={}
        gt_arrays={}
        record={}
        for row in field['measurements']:
            target=row['target']
            a=actual[scene,target]
            gt,support=masks[scene,target]
            src=row['source']
            assert a['GT_sha256']==src['GT_sha256'] and a['IDs']==src['IDs'] and a['geometry']==src['geometry']
            assert gt.shape==support.shape and support.all()
            gt_arrays[target]=gt.astype(np.uint32)
            gt_arrays['valid_'+target]=support.astype(bool)
            z=src['geometry']['source_z']
            nodes=raw_rows[animal,src['source_sha256'],target,tuple(z)]
            exact=[v for v in nodes if v['scene']==scene]
            if not exact:
                selector=load(pair/'restored-P05'/name/'native-scene.json')['selectors']
                exact=[v for v in nodes if v['axes']==selector]
            assert len(exact)==1,(animal,scene,target,[v['axes'] for v in nodes])
            native=exact[0]
            czi=opened(animal,native['filename'],native['sha256'])
            stack=np.stack([raw.native_plane(czi,native,i) for i in native['native_z']])
            iy,ix=stack.shape[1:]
            gy,gx=gt.shape[1:]
            assert (iy,ix)==(gy*2,gx*2) and z==list(range(z[0],z[-1]+1))
            physical=np.asarray(src['geometry']['spacing_zyx_um'])
            np.testing.assert_allclose(physical,[native['pitch'][2],native['pitch'][1]*2,native['pitch'][0]*2],rtol=0,atol=1e-10)
            block=stack.reshape(len(stack),gy,2,gx,2).mean((2,4)).astype(np.float32)
            oracle=area_resample(stack,(gy,gx)).astype(np.float32)
            np.testing.assert_array_equal(block,oracle)
            stack_core=stack[[native['native_z'].index(k) for k in z]]
            assert abs(float(stack_core.mean())-native['mean_ADU'])<1e-8
            raw_arrays[target]=block
            gt_arrays['rail_'+target]=(stack_core==study_value('legacy_paired/prepare_check.l110c51')).reshape(len(z),gy,2,gx,2).sum((2,4)).astype(np.uint8)
            gt_arrays['raw_'+target]=block[[native['native_z'].index(k) for k in z]]
            np.testing.assert_allclose(stack_core.sum(dtype=np.uint64),4*gt_arrays['raw_'+target].sum(dtype=np.float64))
            record[target]=dict(raw_archive_row=native,GT=src,p10_N=row['N'],p10_V_um3=row['V'])
        if split=='6w':
            w=next(r for r in bindings['frozen_work_sources'] if r['label']==animal and r['scene']==scene)
            wpath=pair/'canonical-1p5'/(w['artifact_sha256']+'.npz')
            assert file_hash(wpath)==w['artifact_sha256']
            remote=dict(kind='REPRODUCED_CANONICAL_W',archive_sha=w['artifact_sha256'],scene=scene)
        else:
            wpath=pair/'restored-P05'/name/'prepared.npz'
            wsha=file_hash(wpath)
            pub=load(wpath.with_name('publication.json'))
            assert pub['arrays_sha256']==wsha and pub['manifest']['source_z']==native['native_z']
            remote=dict(kind='RECONSTRUCTED_P05',archive_sha=wsha,scene=scene)
        p=raws/(ident+'.npz')
        store(p,raw_arrays)
        gp=private/(ident+'.npz')
        store(gp,gt_arrays)
        bound.append(dict(id=ident,animal=animal,name=name,scene=scene,raw_sha=file_hash(p),w=remote,
            core_z=z,native_z=native['native_z'],spacing=physical.tolist(),geometry=src['geometry'],
            checks=record,gt_npz_sha=file_hash(gp)))
        # Remote inference receives verified input provenance and no reference data.
        packet=dict(bound[-1]);packet.pop('checks');packet.pop('gt_npz_sha')
        packet['source']=dict(sha256=src['source_sha256'],axes=native['axes'],filename=native['filename'])
        atomic_json(raws/(ident+'.json'),packet)
        print(ident,'verified exact native integral, W, 3 GT',p.stat().st_size,flush=True)
atomic_json(root/'CHECK_INPUTS.json',dict(p10=guard,fields=bound,reference_kind='ARCHIVED_MANUAL_REVIEW',biological_n=2))
