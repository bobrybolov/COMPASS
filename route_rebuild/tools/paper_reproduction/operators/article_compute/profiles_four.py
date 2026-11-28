"""Frozen four-mouse descriptive PCA/GMM, with a separate empirical-percentile feature space."""
from study_inputs import study_value
import argparse
from collections import Counter,defaultdict
import csv
import gzip
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import numpy as np
from czi_route import experiment_cluster_model as cm
from czi_route.core import atomic_json,file_hash

TARGETS=('488_soma','647_soma','DAPI_nucleus')
WEEKS={study_value('profiles_four.l16c7'):1,study_value('profiles_four.l16c18'):4,study_value('profiles_four.l16c29'):6,study_value('profiles_four.l16c42'):8}
RULES=('GEOMETRY_FRAGMENTED','LOW_AXIAL_SUPPORT','LOW_CONTRAST','LOW_MARGIN')
RANK='relative_q_net_percentile'
def read(p):return json.loads(p.read_bytes())
def digest(v):return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def save(p,fields,rows):
    with (gzip.open(p,'wt',newline='') if p.suffix=='.gz' else p.open('w',newline='')) as f:
        w=csv.DictWriter(f,fieldnames=fields,lineterminator='\n',extrasaction='ignore')
        w.writeheader();w.writerows(rows)
def rank_impl():
    spec=importlib.util.spec_from_file_location('czi_route.article_rank_cluster_model',cm.__file__)
    impl=importlib.util.module_from_spec(spec);spec.loader.exec_module(impl)
    impl.SIGNAL=(RANK,'percentile_0_100','identity',1.)
    return impl

def load(run,branch,expand):
    cat=read(run/'catalog/catalog.json')
    registered={(r['animal'],r['scene']) for r in cat}
    modes={}
    for p in (run/'window-evidence').glob('*/*.receipt.json'):
        f=p.with_name(p.name.replace('.receipt',''))
        assert read(p)['sha256']==file_hash(f)
        c=read(f)
        for d in c['rows']:
            if d['status']=='OBSERVED':
                for t,v in d['photometry'].items():modes[c['animal'],d['scene'],t]=v['mode']
    excluded={r['source_sha256'] for r in read(run/'inputs.json')['check']}
    assert len(excluded)==study_value('profiles_four.l43c26')
    roots=[run/('biology' if branch=='LOCAL' else 'common/biology')]
    if expand:roots.append(run/'extra-biology'/branch)
    by={t:[] for t in TARGETS};observed=set();volumes={};inputs=[];sourcegroups=defaultdict(set)
    for directory in roots:
        for p in sorted(directory.glob('*/*.receipt.json')):
            rec=read(p);a,s=rec['animal'],rec['scene']
            f=p.with_name(s+'.json.gz');sha=rec['sha256']
            assert file_hash(f)==sha and (a,s) not in observed
            observed.add((a,s));inputs.append(dict(animal=a,scene=s,sha256=sha))
            with gzip.open(f,'rt') as stream:d=json.load(stream)
            czi=d['source_sha256']
            for t,ch in d['channels'].items():
                m=modes[a,s,t]
                if (a,s) in registered and czi not in excluded:sourcegroups[a,t,m].add(czi)
                vol=ch['volumes']
                volumes[a,t,s]=(vol['whole']['volume_um3'],vol['inner']['volume_um3'])
                for o in ch['objects']:
                    if not o['core']:continue
                    flags=dict(o['rules']);flags['LOW_AXIAL_SUPPORT']='TRUE' if len(o['z'])<3 else 'FALSE'
                    israw=o.get('q_net') is not None and o.get('background',{}).get('state')=='OBSERVED' and o.get('digital_endpoint_fraction')==0
                    v={k:o[k] for k in ('volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3','bbox_extent')}
                    v['acquired_Z']=len(o['z'])
                    by[t].append(dict(key=o['key'],field_key=s,animal=a,czi=czi,mode=m,inner=o['inner'],complete=o['complete'],
                        strict=not any(flags.get(k)=='TRUE' for k in RULES),unknown=any(flags.get(k)=='UNKNOWN' for k in RULES),
                        q_net=o.get('q_net') if israw else None,sphericity=o.get('sphericity'),values=v,extra=(a,s) not in registered))
    expected=registered|({(study_value('profiles_four.l69c27'),r['scene']) for r in read(run/'extra-scoring/eligible-fields.json')['fields'] if r['eligible']} if expand else set())
    if observed!=expected:raise RuntimeError(f'{branch}: {len(observed)}/{len(expected)} input fields')
    return by,volumes,inputs,excluded,sourcegroups

def main(run,branch,expand=False):
    group,volumes,inputs,excluded,sourcegroups=load(run,branch,expand)
    out=run/'profiles-four'/(branch+'-'+str(len(inputs)));out.mkdir(parents=True,exist_ok=True)
    impl=rank_impl()
    refs={k:set(sorted(v)[:math.ceil(len(v)/3)]) for k,v in sourcegroups.items()}
    atomic_json(out/'field-split.json',dict(method='FIRST_CEILING_THIRD_BY_ASCENDING_CZI_SHA_PER_ANIMAL_TARGET_MODE',
        excludes_check_CZI=sorted(excluded),held_out_passport=expand,groups=[dict(animal=a,target=t,mode=m,eligible_sources=sorted(sourcegroups[a,t,m]),
        reference=sorted(v)) for (a,t,m),v in sorted(refs.items())]))
    detail=[];components=[];outcomes=[];fit_rows=[];shape_rows=[];rank_refs=[]
    for t,items in group.items():
        rank_groups=defaultdict(list)
        for o in items:
            o['reference_source']=o['czi'] in refs.get((o['animal'],t,o['mode']),set()) and not o['extra']
            if o['reference_source'] and o['complete'] and o['strict'] and o['q_net'] is not None:
                rank_groups[o['animal'],o['mode']].append(o)
        rank_values={}
        for a,m in sorted({(o['animal'],o['mode']) for o in items}):
            rows=rank_groups[a,m];nf=len({r['field_key'] for r in rows})
            ok=len(rows)>=study_value('profiles_four.l91c26') and nf>=3
            if ok:rank_values[a,m]=np.sort([r['q_net'] for r in rows])
            rank_refs.append(dict(animal=a,target=t,mode=m,n=len(rows),fields=nf,qualified=ok,
                             values=rank_values[a,m].tolist() if ok else [],object_keys_sha256=digest(sorted(r['key'] for r in rows))))
        for o in items:
            sample=rank_values.get((o['animal'],o['mode']))
            rank=None
            if sample is not None and o['q_net'] is not None:
                rank=(np.searchsorted(sample,o['q_net'],'left')+np.searchsorted(sample,o['q_net'],'right'))*50./len(sample)
            o['values'][RANK]=None if rank is None else float(rank)
            o['rank_status']='OBSERVED' if rank is not None else 'RAW_MISSING_OR_DIGITAL_LIMIT' if o['q_net'] is None else 'MODE_REFERENCE_BELOW_50_OBJECTS_OR_3_FIELDS'
            if o['complete'] and o['strict'] and t==TARGETS[0]:
                shape_rows.append(dict(animal=o['animal'],scene=o['field_key'],czi=o['czi'],key=o['key'],zone='inner' if o['inner'] else 'edge',
                    z_group=str(min(o['values']['acquired_Z'],5))+('+' if o['values']['acquired_Z']>=study_value('profiles_four.l104c101') else ''),sphericity=o['sphericity'],**o['values']))
        for labeling,engine,method in [('MORPHOLOGY',cm,cm.MORPH),('MORPHOLOGY_PLUS_RELATIVE_PERCENTILE',impl,impl.JOINT)]:
            defs=engine.definitions(method)
            eligible=[o for o in items if o['complete'] and cm.ready(o['values'],defs)]
            parts=defaultdict(list)
            for o in eligible:
                if o['reference_source'] and o['inner'] and o['strict']:parts[o['animal']].append(o)
            n=min(map(len,parts.values()),default=0)
            fit=[]
            for a,rows in sorted(parts.items()):
                balanced=sorted(rows,key=lambda r:digest([study_value('profiles_four.l114c58'),r['key']]))[:n]
                fit+=balanced
                fit_rows.append(dict(target=t,space=labeling,animal=a,eligible=len(rows),used=n,fields=len({r['field_key'] for r in balanced}),
                    selected_keys_sha256=digest(sorted(r['key'] for r in balanced))))
            result=engine.fit(fit,method)
            card=dict(target=t,space=labeling,branch=branch,fit=sorted(r['key'] for r in fit),missing_animals=sorted(set(WEEKS)-parts.keys()),
                relative_unit='PERCENTILE_0_100_EMPIRICAL_MIDRANK' if engine is impl else None,definitions=defs,policy=cm.DEFAULT_POLICY,
                implementation=file_hash(Path(cm.__file__)),result=result,field_split=file_hash(out/'field-split.json'))
            card['id']=digest(card);atomic_json(out/(t+'-'+labeling+'.json'),card)
            inferred=engine.assign(result['model'],eligible) if result['model'] else []
            assignments={r['key']:r for r in inferred}
            assert len(assignments)==len(inferred)
            for o in items:
                k=o['key'];assignment=assignments.get(k,{})
                reason=assignment.get('reason')
                if not assignment:reason='OBJECT_CENSORED' if not o['complete'] else o['rank_status'] if engine is impl and o['values'][RANK] is None else 'INCOMPLETE_MORPHOLOGY' if not cm.ready(o['values'],defs) else result['reason']
                o['assignment']=assignment.get('component')
                o['ready']=o['complete'] and cm.ready(o['values'],defs)
                detail.append(dict(target=t,space=labeling,animal=o['animal'],field=o['field_key'],czi=o['czi'],mode=o['mode'],key=k,inner=o['inner'],
                    complete=o['complete'],strict=o['strict'],unknown=o['unknown'],reference_source=o['reference_source'],extra=o['extra'],
                    rank=o['values'][RANK],rank_status=o['rank_status'],eligible=o['ready'],component=o['assignment'],reason=reason,
                    confidence=assignment.get('confidence'),model=card['id']))
            for a in WEEKS:
                va={s:v for (animal,tar,s),v in volumes.items() if animal==a and tar==t}
                for zone in ('whole','inner','edge'):
                    volume=sum(w if zone=='whole' else i if zone=='inner' else w-i for w,i in va.values())
                    for qc in ('ALL_IDS','UNION_4'):
                        pool=[o for o in items if o['animal']==a and (zone=='whole' or o['inner']==(zone=='inner')) and (qc=='ALL_IDS' or o['strict'])]
                        good=[o for o in pool if o['ready']];assigned=[o for o in good if o['assignment'] is not None]
                        info=dict(target=t,space=labeling,animal=a,zone=zone,qc=qc,V_um3=volume,all_anchors=len(pool),eligible=len(good),
                                  assigned=len(assigned),model=card['id'])
                        outcomes.append(dict(**info,fit_state=result['state'],unknown_QC=sum(o['unknown'] for o in pool)))
                        for k in range(result['model']['components'] if result['model'] else 0):
                            rows=[o for o in assigned if o['assignment']==k]
                            zlist=[o['values']['acquired_Z'] for o in rows]
                            mode_counts=Counter(o['mode'] for o in rows);file_counts=Counter(o['czi'] for o in rows)
                            entry=dict(**info,component=k,N=len(rows),fraction_assigned=len(rows)/len(assigned) if assigned else None,
                                 fraction_eligible=len(rows)/len(good) if good else None,density_mm3=len(rows)*1e9/volume if volume else None,
                                 fields=len({o['field_key'] for o in rows}),czi=len(file_counts),modes=len(mode_counts),minimum_z3=sum(v==3 for v in zlist),
                                 max_czi_fraction=max(file_counts.values())/len(rows) if rows else None,max_mode_fraction=max(mode_counts.values())/len(rows) if rows else None)
                            for name in ('volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3','bbox_extent','acquired_Z',RANK,'sphericity'):
                                values=[o.get(name) if name=='sphericity' else o['values'][name] for o in rows]
                                values=[v for v in values if v is not None and math.isfinite(v)]
                                entry[name+'_median']=float(np.median(values)) if values else None
                            components.append(entry)
    for name,rows in [('assignments.csv.gz',detail),('coverage.csv',outcomes),('components.csv',components),('training-balance.csv',fit_rows),('TH-axial-shape.csv.gz',shape_rows)]:
        if rows:save(out/name,list(rows[0]),rows)
    atomic_json(out/'rank-reference.json',dict(rule='MIDRANK_WITH_TIES',population='COMPLETE_STRICT_OBJECTS_CORE_ON_REFERENCE_CZI',groups=rank_refs))
    atomic_json(out/'receipt.json',dict(state='COMPUTED',branch=branch,fields=len(inputs),input_sha256=digest(inputs),
        field_files=inputs,models=6,common_source=file_hash(Path(cm.__file__)),CHECK_used_for_selection=False,animal_weight='EQUAL_REFERENCE_OBJECTS_PER_REPRESENTED_MOUSE',
        artifacts={p.name:file_hash(p) for p in sorted(out.iterdir()) if p.name!='receipt.json'}))
    print('PROFILE_TABLES_COMMITTED',branch,len(inputs),len(detail),len(components),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('branch',choices=['LOCAL','BASE']);p.add_argument('--expand',action='store_true')
    main(**vars(p.parse_args()))
