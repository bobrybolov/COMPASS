"""Candidate TH–NeuN–DAPI links on identical acquired grids, with ambiguous calls retained."""
from study_inputs import study_value
from collections import Counter,defaultdict
from itertools import product
from math import fsum,prod
from pathlib import Path
import gzip
import json
import sys

import numpy as np
from scipy.spatial import cKDTree
from czi_route import analysis_input_passport as Passport,analysis_field_inputs as Inputs,analysis_summary as Summary
from czi_route import analysis_field_geometry as G
from czi_route.core import TARGETS,atomic_json,file_hash

ROOT=Path(__file__).resolve().parent
SCRATCH=Path(study_value('legacy_paired/links.l17c13'))
SNAPSHOT=SCRATCH/study_value('legacy_paired/links.l18c17')
P10=SCRATCH/study_value('legacy_paired/links.l19c12')
ASSETS={
    study_value('legacy_paired/links.l21c4'):SCRATCH/'COMPASS-1p5-P10-full-20261122-rlmVsi4L/context-masks',
    study_value('legacy_paired/links.l22c4'):SCRATCH/study_value('legacy_paired/links.l22c21'),
}
def read(p):
    return json.loads(p.read_bytes())

def compact(a):
    ids=np.unique(a)
    assert ids[0]==0
    index=np.searchsorted(ids,a).astype(np.uint16)
    assert np.array_equal(ids[index],a)
    return ids,index,np.bincount(index.ravel(),minlength=len(ids))

def intersection(a,b):
    am,av,an=a;bm,bv,bn=b
    idx=av.astype(np.int64)*len(bm)+bv
    v=np.bincount(idx.ravel(),minlength=len(am)*len(bm)).reshape(len(am),len(bm))
    assert np.array_equal(v.sum(0),bn) and np.array_equal(v.sum(1),an)
    return v[1:,1:]

def candidate_link(a,b,minimum=.30,gap=.10):
    am,_,an=a;bm,_,bn=b
    cut=intersection(a,b)
    union=an[1:,None]+bn[None,1:]-cut
    iou=cut/union if union.size else np.zeros_like(cut,dtype=float)
    rows=[]
    for i,k in enumerate(am[1:]):
        if not len(bm[1:]):
            rows.append(dict(TH=int(k),NeuN=None,iou=None,state='NO_OVERLAP'))
            continue
        j=int(np.argmax(iou[i]))
        val=float(iou[i,j])
        second=float(np.sort(iou[i])[-2]) if iou.shape[1]>1 else 0.
        second_b=float(np.sort(iou[:,j])[-2]) if iou.shape[0]>1 else 0.
        state='ONE_TO_ONE_CANDIDATE' if val>=minimum and i==np.argmax(iou[:,j]) and min(val-second,val-second_b)>=gap else (
            'AMBIGUOUS' if val>=minimum else 'BELOW_IOU' if val>0 else 'NO_OVERLAP')
        rows.append(dict(TH=int(k),NeuN=int(bm[j+1]) if val>0 else None,iou=val if val>0 else None,state=state,
            gap_TH=val-second,gap_NeuN=val-second_b,
            Dice=float(2*cut[i,j]/(an[i+1]+bn[j+1])) if val>0 else None))
    return rows,2*cut.sum()/(an[1:].sum()+bn[1:].sum()) if an[1:].sum()+bn[1:].sum() else None

def dend(a,b,grid,complete_nuclei):
    am,_,an=a;bm,_,bn=b
    cut=intersection(a,b)
    ratio=cut/bn[None,1:] if cut.size else np.zeros_like(cut,dtype=float)
    labels=a[0][a[1]]
    soma=defaultdict(list);outside=0;ambiguous=0
    for j,k in enumerate(bm[1:]):
        if int(k) not in complete_nuclei:
            continue
        if ratio.shape[0]==0:
            outside+=1
            continue
        i=int(np.argmax(ratio[:,j]))
        val=float(ratio[i,j])
        centre=complete_nuclei[int(k)]
        ip=G.anchor_index(grid,centre)
        if val>=.5 and ip is not None and labels[ip]==am[i+1]:
            second=float(np.sort(ratio[:,j])[-2]) if ratio.shape[0]>1 else 0.
            if val-second>=.1:
                soma[int(am[i+1])].append(dict(DAPI=int(k),fraction=val))
            else:
                ambiguous+=1
        else:
            outside+=1
    assert sum(map(len,soma.values()))+outside+ambiguous<=len(complete_nuclei)
    return soma

def all_triples(labels,grid,neun_primary,dapi_complete,th_primary=None):
    u,v,w=[compact(labels[t]) for t in TARGETS]
    matches,dice=candidate_link(u,v)
    n_to_k=dend(v,w,grid,dapi_complete)
    from_th={k['TH']:k for k in matches if k['state']=='ONE_TO_ONE_CANDIDATE'}
    from_neun={k['NeuN']:k for k in from_th.values()}
    assert len(from_th)==len(from_neun)
    records=[]
    for id_ in sorted(neun_primary):
        pair=from_neun.get(id_)
        nuc=n_to_k.get(id_,[])
        result='GEOMETRIC_TRIPLE' if pair and len(nuc)==1 else (
            'NUCLEUS_AMBIGUOUS' if len(nuc)>1 else 'TH_PAIR_UNRESOLVED' if pair is None else 'NUCLEUS_UNRESOLVED')
        records.append(dict(soma_NeuN=id_,TH=pair['TH'] if pair else None,nuclei=nuc,state=result,overlap=pair))
    return dict(dice=dice,records=records,TH_base_entire_mask=len(u[0])-1,
        TH_denominator=len(th_primary) if th_primary is not None else len(u[0])-1,
        TH_ONE_TO_ONE=sum(k in from_th for k in th_primary) if th_primary is not None else len(from_th),
        TH_pair_states=dict(Counter(r['state'] for r in matches)),denominator_NeuN=len(records),
        thresholds=dict(minimum_TH_NeuN_IoU=.30,min_both_gaps=.10,min_DAPI_within_fraction=.50))

def empirical_nearest(rows,fields):
    frames={f['scene']:f['frame'] for f in fields}
    grouped=defaultdict(list)
    for r in rows:
        grouped[r['scene']].append(r)
    vals=[]
    for s,rr in grouped.items():
        if len(rr)<2:
            continue
        data=np.asarray([r['point'] for r in rr])
        d=cKDTree(data).query(data,k=2)[0][:,1]
        frame=frames[s]
        boundary=np.minimum(data-np.asarray(frame['lower_xyz_um']),np.asarray(frame['upper_xyz_um'])-data).min(1)
        for r,v,dist in zip(rr,d,boundary):
            vals.append(dict(scene=s,source_file=r['source_file'],id=r['object_id'],
                observed_distance_um=float(v),distance_to_frame_um=float(dist),accepted=bool(v<=dist)))
    accepted=[x['observed_distance_um'] for x in vals if x['accepted']]
    return dict(fields_with_at_least_two=len({v['scene'] for v in vals}),objects=len(rows),tested_objects=len(vals),
        edge_qualified=len(accepted),median_um=float(np.median(accepted)) if accepted else None,rows=vals)

def shape_points(labels,ids,grid):
    a=compact(labels)
    box=__import__('scipy').ndimage.find_objects(a[1])
    points={}
    for i,k in enumerate(a[0][1:]):
        if int(k) not in ids:
            continue
        b=box[i]
        sz,sy,sx=grid['spacing_zyx_um']
        z0=grid['context_source_z'][0]
        points[int(k)]=[(b[2].start+b[2].stop)*sx/2,(b[1].start+b[1].stop)*sy/2,(2*z0+b[0].start+b[0].stop)*sz/2]
    return points

def project():
    prof=read(ROOT/'profiles.json')['matches']
    files=read(ROOT/'fields.json')
    with gzip.open(ROOT/'objects.jsonl.gz','rt') as f:
        objs=[json.loads(l) for l in f]
    q=[v for v in prof if v['analysis'] in ('MORPHOLOGY','RELATIVE_RAW_RANKS') and v['target'] in ('DAPI_nucleus','647_soma')]
    outcomes={}
    projects=[]
    for k in q:
        retained=[]
        for row in k['pairs']:
            if row['state']=='CANDIDATE' and row['equal_field_candidate']:
                retained.append(row)
        if not retained:
            continue
        for j,x in enumerate(k['per_animal']):
            a=x['animal']
            for row in retained:
                c=row['profile_6w'] if j==0 else row['closest_8w']
                ids={key for key,m in x['assignments'].items() if m==c}
                selected=[r for r in objs if r['key'] in ids]
                assert len(selected)==len(ids)
                s=dict(animal=a,target=k['target'],analysis=k['analysis'],profile=c,objects=len(ids),
                    fields=len({r['scene'] for r in selected}),files=dict(Counter(r['source_file'] for r in selected)),
                    nearest_neighbour=empirical_nearest(selected,[f for f in files if f['animal']==a and f['target']==k['target']]))
                projects.append(s)
                if k['target']=='647_soma':
                    outcomes.setdefault(a,[]).append((s,selected))
    exact=[]
    mem=defaultdict(lambda:defaultdict(dict))
    for r in objs:
        if r['UNION_4']:
            mem[r['animal'],r['scene']][r['target']][r['object_id']]=r
    for animal,cor in outcomes.items():
        src=Passport.open_source(SNAPSHOT/animal/'snapshot')
        q,_=Summary.read(P10/(animal+'-common-P10.json'),src)
        c=q['input']
        obj=Inputs.FieldInputs(src,c['group'],assets=ASSETS[animal],frozen_reference=c['guard_profile'],
                                      expected_reference=c['p10_reference'],cache=True)
        scenes={r['scene'] for _,rows in cor for r in rows}
        stores={}
        for scene in sorted(scenes):
            field=q['fields'][scene]
            channels,_=obj.load(scene,c['rosters']['ALL_EXPECTED'],filters=(),summary=True,frozen_field=field)
            t=channels[TARGETS[0]].grid
            key=('spacing_zyx_um','context_source_z','shape_yx','origin_xyz_um')
            for ch in channels.values():
                assert ch.labels is not None and ch.observed.all(),(animal,scene,ch.label_reason)
                assert all(ch.grid[v]==t[v] for v in key),(animal,scene,t,ch.grid)
            pop=mem[animal,scene]
            dapi={k:r['point'] for k,r in pop[TARGETS[2]].items()}
            active=set().union(*(set(r['object_id'] for r in rows if r['scene']==scene) for _,rows in cor))
            link=all_triples({k:channels[k].labels for k in TARGETS},t,active,dapi,set(pop[TARGETS[0]]))
            stores[scene]={r['soma_NeuN']:r for r in link['records']}
            exact.append(dict(animal=animal,scene=scene,source_file=next(f['source_file'] for f in files if f['animal']==animal and f['scene']==scene),**link))
        for header,rows in cor:
            program=[dict(scene=r['scene'],**stores[r['scene']][r['object_id']]) for r in rows]
            assert len(program)==header['objects']
            header['triples']=dict(counts=Counter(r['state'] for r in program),
                TH_pair_candidates=sum(r['TH'] is not None for r in program),denominator=len(program),matches=program)
        print(animal,'verified joint mask grids',len(scenes),flush=True)
    return dict(profiles=projects,project_fields=exact)

def manual():
    rows=[]
    inputs=read(ROOT/'CHECK_INPUTS.json')
    archive={a['id']:a for a in inputs['fields']}
    for case in inputs['fields']:
        p=ROOT/'ground-truth'/(case['id']+'.npz')
        assert file_hash(p)==case['gt_npz_sha']
        with np.load(p,allow_pickle=False) as data:
            grid=dict(context_source_z=case['core_z'],core_source_z=case['core_z'],shape_yx=[512,512],spacing_zyx_um=case['spacing'],origin_xyz_um=[0.,0.,0.])
            labels={t:data[t] for t in TARGETS}
            dapi=shape_points(labels[TARGETS[2]],case['checks'][TARGETS[2]]['GT']['IDs'],grid)
            x=all_triples(labels,grid,case['checks'][TARGETS[1]]['GT']['IDs'],dapi,case['checks'][TARGETS[0]]['GT']['IDs'])
            rows.append(dict(id=case['id'],animal=case['animal'],**x))
    agg={}
    for a in ASSETS:
        sel=[r for r in rows if r['animal']==a]
        totals=Counter(r['state'] for f in sel for r in f['records'])
        agg[a]=dict(TH_DEN=sum(r['TH_denominator'] for r in sel),TH_PAIR=sum(r['TH_ONE_TO_ONE'] for r in sel),
            NeuN_DEN=sum(r['denominator_NeuN'] for r in sel),NeuN_TRIPLE=totals['GEOMETRIC_TRIPLE'],
            cases=dict(totals),fields=len(sel))
    return dict(summary=agg,fields=rows)

if __name__=='__main__':
    # Exact one-to-one and zero intersection controls.
    a=compact(np.asarray([[[0,1],[0,1]]],dtype=np.uint32))
    b=compact(np.asarray([[[0,2],[0,2]]],dtype=np.uint32))
    x,d=candidate_link(a,b)
    assert d==1 and x[0]['state']=='ONE_TO_ONE_CANDIDATE'
    atomic_json(ROOT/'links.json',dict(check=manual(),project=project(),
        scope='ALGORITHMIC_SAME_GRID_CANDIDATES_PENDING_HUMAN_ID_REVIEW'))
