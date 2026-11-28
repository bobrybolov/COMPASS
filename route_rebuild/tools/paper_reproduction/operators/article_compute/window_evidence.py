"""Audit every eligible window against the exact committed window, source scene and P03."""
from study_inputs import study_value
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np
from czi_route import czi, windowing, experiment_raw_metadata as meta
from czi_route.core import TARGETS, atomic_json, file_hash

EXTRA={study_value('window_evidence.l14c7'):(study_value('window_evidence.l14c32'),17),
       study_value('window_evidence.l15c7'):(study_value('window_evidence.l15c27'),15)}
DATABASE={study_value('window_evidence.l16c10'):study_value('window_evidence.l16c19'),
          study_value('window_evidence.l17c10'):study_value('window_evidence.l17c21')}
ORIGINAL=Path(study_value('window_evidence.l18c14'))

def read(path): return json.loads(Path(path).read_bytes())

def archive(animal):
    if animal==study_value('window_evidence.l23c15'):
        ref=read(study_value('window_evidence.l24c17'))
        if file_hash(Path(ref['path']))!=ref['sha256']:raise ValueError('Archived windows changed')
        rows=read(ref['path'])['windows']
    else:
        with sqlite3.connect('file:'+DATABASE[animal]+'?mode=ro',uri=True) as db:
            rows=[json.loads(x[0]) for x in db.execute("SELECT value FROM records WHERE kind='window'")]
    return {x['scene_key']:x for x in rows}

def summary(w,core):
    candidates=w['windows']
    if not candidates or len(core)!=study_value('window_evidence.l34c36'):raise ValueError('No admissible 9-Z candidates')
    starts=[x['source_z'][0] for x in candidates]
    if len(starts)!=len(set(starts)):raise ValueError('Duplicate window')
    center=(w['full_observed_context_z'][0]+w['full_observed_context_z'][-1])/2
    central=min(candidates,key=lambda x:(abs(np.mean(x['source_z'])-center),x['source_z'][0]))
    observed=next((x for x in candidates if x['source_z']==core),None)
    by_target={}
    for t in TARGETS:
        h=np.asarray([x['H_raw'][t] for x in candidates],float)
        p=np.asarray(w['plane_scores'][t],float)
        for val,x in zip(h,candidates):
            i=x['start_index']
            if not np.isclose(p[i:i+study_value('window_evidence.l46c36')].mean(),val,atol=1e-9):raise ValueError('H differs from mean P(z)')
        score=observed['H_raw'][t] if observed else None
        by_target[t]=dict(P=p.tolist(),H=h.tolist(),chosen=score,
                  delta_central=score-central['H_raw'][t] if observed else None,
                  delta_mean=float(score-h.mean()) if observed else None,
                  gap_to_channel_max=float(h.max()-score) if observed else None)
    return dict(acquired_z=w['full_observed_context_z'],admissible_starts=starts,chosen=core,
                p03=w['source_z'],chosen_matches_p03=w['source_z']==core,
                central=central['source_z'],method=w['method'],state=w['state'],flags=w['flags'],channels=by_target,
                reason=None if observed else 'ARCHIVED_WINDOW_OUTSIDE_CURRENT_ADMISSIBLE_SET')

def process(args):
    run, animal, digest, group, source, archive_rows, extra=args
    dest=run/'window-evidence'/animal/(digest+'.json')
    dest.parent.mkdir(parents=True,exist_ok=True)
    proof=dest.with_suffix('.receipt.json')
    binding=dict(source=digest,program=file_hash(Path(__file__)),roster=file_hash(run/'catalog/catalog.json'))
    if proof.is_file() and read(proof).get('binding')==binding and file_hash(dest)==read(proof)['sha256']:return digest
    header=meta.header(source,expected=digest)
    parsed=None
    if extra or not archive_rows:
        parsed=czi.import_czi(source)
        if parsed['file']['content_sha256']!=digest: raise ValueError('Different native file')
    if extra:
        expected=EXTRA[source.name][1]
        if len(parsed['scenes'])!=expected:raise ValueError('Unexpected header scene count')
        # Preserve metadata failures in the roster even if a scene cannot enter a measurement.
        group=[dict(scene=s['id'],selector=s['selectors'],capture=s,grid=None) for s in parsed['scenes']]
        detail=run/'extra-czi'/(source.name+'.intake.json')
        atomic_json(detail,parsed)
    captured={tuple(sorted(s['selectors'].items())):s for s in parsed['scenes']} if parsed else {}
    rows=[]
    for g in group:
        sid=g['scene']
        selectors=g['selector']
        s=g['capture']
        if extra and (s['errors'] or s['state']!='METADATA_READY'):
            rows.append(dict(scene=sid,selectors=selectors,status='METADATA_REQUIRES_ATTENTION',errors=s['errors']))
            continue
        if archive_rows:
            w=archive_rows[sid]
            if w['source_sha256']!=digest:raise ValueError('Window source mismatch')
            if w.get('metrics'):
                replay=windowing.select_window(w['metrics'],sensitivity=False)
                if replay['source_z']!=w['source_z'] or replay['windows']!=w['windows']:
                    raise ValueError('Archived P03 replay differs '+sid)
        else:
            actual=captured[tuple(sorted(selectors.items()))]
            if actual['errors'] or actual['source_z']!=s['source_z'] or actual['channel_map']!=s['channel_map']:
                raise ValueError('Changed native scene axes or channels')
            arr=czi.read_scene(parsed['file'],actual)
            x,y,z=actual['spacing_xyz_um']
            metrics=windowing.measure_stacks(arr,(y,x),actual['source_z'],actual['focus_positions'],z)
            w=windowing.select_window(metrics,sensitivity=False)
        core=g['grid']['core_source_z'] if g['grid'] else w['source_z']
        photometry={}
        for t in TARGETS:
            idx=s['channel_map'][t]
            ch=meta.channel_header(header,selectors,idx,core)
            if not ch: raise ValueError('Unresolved native channel identity')
            mode=meta.resolve_settings(ch['elements'],{})
            photometry[t]=dict(mode=mode['mode_key'],qualified=mode['configuration_key'],family=mode['family'],
                     settings={k:dict(value=v['value'],state=v['state']) for k,v in mode['settings'].items()},
                     positions=ch['raw_positions'],focus=ch['focus'],center=ch['center_native'])
        rows.append(dict(scene=sid,selectors=selectors,status='OBSERVED',extra=extra,
                         archived=bool(archive_rows),window=summary(w,core),photometry=photometry))
    atomic_json(dest,dict(animal=animal,source=digest,name=source.name,rows=rows))
    atomic_json(proof,dict(binding=binding,sha256=file_hash(dest),scenes=len(rows)))
    return digest

def main():
    ap=argparse.ArgumentParser();ap.add_argument('root',type=Path);ap.add_argument('where',choices=['server','mac']);args=ap.parse_args()
    run=args.root
    catalog=read(run/'catalog/catalog.json')
    by=defaultdict(list)
    for r in catalog:
        if r['target']==TARGETS[0]:by[(r['animal'],r['source_sha'])].append(r)
    jobs=[]
    archive_db={a:archive(a) for a in (*DATABASE,study_value('window_evidence.l124c49'))} if args.where=='server' else {}
    for (a,digest),group in by.items():
        if (a==study_value('window_evidence.l126c15'))!=(args.where=='mac'): continue
        source=Path(group[0]['image_path'])
        if args.where=='mac':
            folder=ORIGINAL/a/'63x'
            source=next((p for p in folder.iterdir() if p.name.casefold()==source.name.casefold()),None)
            if source is None: raise ValueError(group[0]['image_path'])
        windows=archive_db.get(a,{})
        jobs.append((run,a,digest,group,source,{g['scene']:windows[g['scene']] for g in group} if windows else {},False))
    if args.where=='server':
        for name,(digest,_) in EXTRA.items():
            if any(r['source_sha']==digest for r in catalog): raise ValueError('Already registered')
            jobs.insert(0,(run,study_value('window_evidence.l137c31'),digest,[],run/'extra-czi'/name,{},True))
    with ProcessPoolExecutor(3 if args.where=='mac' else 5) as pool:
        for v in pool.map(process,jobs):print(v,flush=True)

if __name__=='__main__':main()
