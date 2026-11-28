"""Measure registered old-pair masks using the frozen animal and field object ledgers."""
from study_inputs import study_value
from concurrent.futures import ProcessPoolExecutor
from collections import defaultdict
from pathlib import Path
import argparse
import gzip
import json
import os
import time

import numpy as np
import tifffile
from czi_route import analysis_domains as domains, measurement_guard
from czi_route.core import TARGETS, atomic_json, file_hash

from biology_fields import REFERENCE, anchor_index, masked_volumes, overlap_pairs
from intake import read

def initialize(run):
    global ROOT,CATALOG,ARCHIVE,FIELDS,OBJECTS,RAW,INTEGRALS,GUARD,PIN,DEADLINE
    ROOT=Path(run)
    DEADLINE=read(ROOT/'receipts/lease.json')['unix_deadline']-120
    ARCHIVE=ROOT/'catalog/old-pair'
    pins=read(ARCHIVE/'sources.json')
    PIN=file_hash(ARCHIVE/'sources.json')
    CATALOG=defaultdict(dict)
    for u in read(ROOT/'catalog/catalog.json'):
        if u['week'] in (study_value('pair_fields.l28c25'),study_value('pair_fields.l28c27')): CATALOG[u['animal'],u['scene']][u['target']]=u
    for file in ['fields.json','objects.jsonl.gz',study_value('pair_fields.l29c50'),study_value('pair_fields.l29c74')]:
        if file_hash(ARCHIVE/file)!=pins['files'][file]:raise ValueError(file)
    FIELDS={(r['animal'],r['scene'],r['target']):r for r in read(ARCHIVE/'fields.json')}
    OBJECTS=defaultdict(list)
    with gzip.open(ARCHIVE/'objects.jsonl.gz','rt') as src:
        for line in src:
            r=json.loads(line)
            OBJECTS[r['animal'],r['scene'],r['target']].append(r)
    RAW={}
    for f in ARCHIVE.glob('*-raw.jsonl.gz'):
        with gzip.open(f,'rt') as src:
            for line in src:
                key,raw=json.loads(line)
                RAW[key]=raw
    INTEGRALS={}
    for f in ROOT.glob('raw-*.jsonl'):
        for line in f.open():
            r=json.loads(line)
            INTEGRALS[r['project'],r['scene'],r['target']]=r
    GUARD=read(ROOT/'common-profile-verified.json')
    if GUARD['id']!=REFERENCE: raise ValueError('Wrong P10')

def field(job):
    if time.time()>DEADLINE: raise TimeoutError('Lease')
    animal, scene=job
    selected=CATALOG[job]
    if set(selected)!=set(TARGETS) or len({json.dumps([u['source_sha'],u['selector'],u['grid'],u['capture']],sort_keys=True) for u in selected.values()})!=1:
        raise ValueError('Registration mismatch '+scene)
    folder=ROOT/'biology'/animal
    folder.mkdir(exist_ok=True,parents=True)
    out=folder/(scene+'.json.gz')
    receipt=out.with_suffix('.receipt.json')
    bind=dict(catalog=PIN, program=file_hash(Path(__file__)), guard=REFERENCE,units={t:u['unit'] for t,u in selected.items()})
    if receipt.exists():
        v=read(receipt)
        if v['binding']!=bind or file_hash(out)!=v['sha256']: raise ValueError('Bad prior field')
        return scene
    labels={}; support=None
    for t,u in selected.items():
        ref=u['label']
        path=Path(ref['path']) if animal==study_value('pair_fields.l69c42') else ARCHIVE/(ref['sha256']+'.tif')
        if file_hash(path)!=ref['sha256']: raise ValueError(path)
        labels[t]=tifffile.imread(path)
        if u['support']:
            sf=Path(u['support']['path'])
            if file_hash(sf)!=u['support']['sha256']: raise ValueError(sf)
            s=tifffile.imread(sf).astype(bool)
        elif u['authority']=='EXACT_SHA_RECOVERED_NATIVE_RECTANGLE':
            s=np.ones(labels[t].shape,bool)
        else: raise ValueError('Unsupported support')
        if support is not None and not np.array_equal(s,support): raise ValueError('Support mismatch')
        support=s
    first=selected[TARGETS[0]]
    grid=first['grid']
    whole=domains.core_domain(grid,support.shape)
    frames={t:measurement_guard.evaluate([],support,grid,t,GUARD,native_pitch_zyx=u['native_pitch'],
                coordinate_error_xyz_um=u['uncertainty'])['frame'] for t,u in selected.items()}
    inner=domains.intersect(list(frames.values()))
    d=dict(schema='compass.article-local-field/1',animal=animal,scene=scene,
           source_sha256=first['source_sha'],source_file=Path(first['image_path']).name,selectors=first['selector'],
           grid=grid,guard=REFERENCE,frames=dict(whole=whole,inner=inner,channel=frames),
           tissue_reason='TISSUE_SUPPORT_UNKNOWN',channels={},overlaps={})
    for t,u in selected.items():
        key=animal,scene,t
        old=FIELDS[key]; r=INTEGRALS[key]
        if r['sha256']!=old['source_sha'] or r['sha256']!=u['source_sha'] or r['z']!=grid['core_source_z']:
            raise ValueError('Native integrated RAW provenance')
        areas=masked_volumes(labels[t],support,grid,dict(whole=whole,inner=inner))
        if not np.isclose(areas['whole']['volume_um3'],old['CORE_um3']) or not np.isclose(areas['inner']['volume_um3'],old['volume_um3']):
            raise ValueError('Historical frame volume')
        for k in ('lower_xyz_um','upper_xyz_um'):
            if not np.allclose(old['frame'][k],inner[k],rtol=0,atol=1e-8): raise ValueError('Historical frame differs')
        obs=[]
        for o in OBJECTS[key]:
            v=o['values']; idx=anchor_index(o['point'],grid,support.shape,support)
            inside=bool(idx is not None and measurement_guard.point_inside(o['point'],inner))
            ob=dict(id=o['object_id'],key=o['key'],point=o['point'],complete=o['observed_complete'],z=o['z'],
                    rules=o['rule'],core=idx is not None,inner=inside,tissue=None,
                    at_anchor={k:int(a[idx]) for k,a in labels.items()} if idx is not None else {},
                    volume_um3=v['volume_um3'],axis_ratio_L1_L2=v['axis_ratio_L1_L2'],axis_ratio_L2_L3=v['axis_ratio_L2_L3'],
                    bbox_extent=v['bbox_extent'],sphericity=v['sphericity'],contrast=v['background_contrast'],
                    q_net=v['q_net'],q_raw=v['raw_ADU'],digital_endpoint_fraction=v['raw_digital_top'],
                    background=dict(state='OBSERVED' if v['background_ADU'] is not None else 'UNSUPPORTED',median=v['background_ADU']),
                    core_raw=RAW[o['key']])
            if o['COMMON_P10'] and not (inside and ob['complete']): raise ValueError('Historical anchor')
            obs.append(ob)
        whole_raw=dict(V_um3=r['volume'],J_raw=r['J_adu_um3'],mean=r['mean_ADU'])
        if not np.isclose(r['volume'],areas['whole']['volume_um3']): raise ValueError('Native volume differs')
        d['channels'][t]=dict(objects=obs,volumes=areas,tissue=None,raw=dict(whole_core=whole_raw),
                          weights=u['model'],method=u['method'],mode=u['mode'],acquisition_mode=old['mode'],
                          unit=u['unit'],labels=u['label']['sha256'])
    for i,a in enumerate(TARGETS):
        for b in TARGETS[i+1:]: d['overlaps'][a+'|'+b]=overlap_pairs(labels[a],labels[b],support,grid)
    tmp=out.with_suffix('.part')
    with gzip.open(tmp,'wt',compresslevel=4) as stream: json.dump(d,stream,separators=(',',':'),allow_nan=False)
    os.replace(tmp,out)
    atomic_json(receipt,dict(binding=bind,sha256=file_hash(out),animal=animal,scene=scene,counts={t:len(v['objects']) for t,v in d['channels'].items()}))
    return scene

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('run'); args=parser.parse_args()
    initialize(args.run)
    # Use fork to share the immutable object ledger across the four workers.
    import multiprocessing
    with ProcessPoolExecutor(4,mp_context=multiprocessing.get_context('fork')) as workers:
        for k in workers.map(field,sorted(CATALOG)): print(k,flush=True)
