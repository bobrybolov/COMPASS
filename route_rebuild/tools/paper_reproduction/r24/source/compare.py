"""Re-read archived NeuN features and partner states. No segmentation or model fitting.
Run from the manuscript tree with Python 3.10+, numpy/scipy and the read-only rc3 code.
"""
from pathlib import Path
from statistics import mean,median
from collections import Counter,defaultdict
import csv,gzip,sys,json,hashlib,os,math
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import scipy
sys.dont_write_bytecode=True
out=Path(__file__).resolve().parents[1]
src=out.parents[1]/'07_tables/data'
arc=Path(os.environ["COMPASS_RESULTS"])
rc=Path(os.environ["COMPASS_RC3"])
sys.path.insert(0,str(rc))
from czi_route import experiment_cluster_model as cm
assert __debug__
def sha(b):return hashlib.sha256(b).hexdigest()
def load(p):return json.loads(p.read_bytes())
def rows(p):
    with (gzip.open(p,'rt') if p.suffix=='.gz' else p.open()) as f: yield from csv.DictReader(f)
def save(n,rr):
    p=out/'data'/n
    with p.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rr[0]),lineterminator='\n');w.writeheader();w.writerows(rr)
    audit['sha256_results'][n]=sha(p.read_bytes())
def check(p,h):assert sha(p.read_bytes())==h,p
mice=dict(zip(['1wNaCl','1mNaCl','1.5mNaCl','2mNaCl'],['M1','M2','M3','M4']))
target,space,rank='647_soma','MORPHOLOGY_PLUS_RELATIVE_PERCENTILE','relative_q_net_percentile'
audit=dict(numpy=np.__version__,scipy=scipy.__version__,sha256_results={},inputs={},design='3 saved BASE components applied to LOCAL masks on frozen BASE ranks. No new fits. 714 fields. M1-M4 are biological units.')
pools={};models={};ranks={};grids={};scount=[];results={};subset_names=['BASE','LOCAL_independent','LOCAL_frozen_BASE']
def pct(s,q):return float((np.searchsorted(s,q,'left')+np.searchsorted(s,q,'right'))*50./len(s))
def extract(f):
    a,s=f['animal'],f['scene']
    sub=('common/biology' if branch=='BASE' else 'biology')
    p=arc/sub/a/(s+'.json.gz')
    if not p.exists():p=arc/'extra-biology'/branch/a/(s+'.json.gz')
    b=p.read_bytes()
    assert sha(b)==f['sha256'],p
    d=json.loads(gzip.decompress(b))
    assert (d['animal'],d['scene'])==(a,s)
    g=d['grid']
    assert len(g['context_source_z'])==13
    rr=[]
    for o in d['channels'][target]['objects']:
        if not o['core'] or o['key'] not in elig:continue
        r=elig[o['key']]
        assert (r['animal'],r['field'],r['czi'])==(a,s,d['source_sha256'])
        assert o['inner'] and o['complete'] and 'TRUE' not in o['rules'].values() and len(set(o['z']))==len(o['z'])>=3
        assert o['background']['state']=='OBSERVED' and o['digital_endpoint_fraction']==0
        q=o['q_net'];v={k:o[k] for k in ('volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3','bbox_extent')}
        v['acquired_Z']=len(o['z']);v[rank]=pct(ranks[branch][a,r['mode']],q)
        assert v[rank]==float(r['rank'])
        rr.append(dict(key=o['key'],animal=a,czi=r['czi'],field=s,values=v,neun_id=o['id'],base_pct=pct(ranks['BASE'][a,r['mode']],q)))
    return (a,s),(d['source_sha256'],g['context_source_z'],g['core_source_z'],g['shape_yx'],g['spacing_zyx_um']),rr
def in_scope(r):return r['target']==target and r['space']==space
for branch in ['BASE','LOCAL']:
    dr=src/f'four_profiles_{branch}-714'; proof=load(dr/'receipt.json')
    assert len(proof['field_files'])==714
    for name in ['assignments.csv.gz',target+'-'+space+'.json','rank-reference.json','coverage.csv','components.csv','field-split.json','training-balance.csv']:
        check(dr/name,proof['artifacts'][name])
    audit['inputs'][dr.name]=sha((dr/'receipt.json').read_bytes())
    card=load(dr/(target+'-'+space+'.json'))
    check(Path(cm.__file__),card['implementation'])
    assert proof['common_source']==card['implementation'] and cm.DEFAULT_POLICY==card['policy']
    assert card['field_split']==sha((src/'four_profiles_BASE-714/field-split.json').read_bytes())
    model=models[branch]=card['result']['model']
    assert len(card['fit'])==dict(BASE=640,LOCAL=816)[branch]
    assert min((x['bic'],x['components']) for x in card['result']['candidates'] if x['reason']==None)[1]==model['components']
    ranks[branch]={(r['animal'],r['mode']):np.array(r['values']) for r in load(dr/'rank-reference.json')['groups'] if r['target']==target and r['qualified']}
    assert ranks[branch].keys()==ranks['BASE'].keys()
    signed=[r for r in rows(dr/'assignments.csv.gz') if in_scope(r) and all(r[k]=='True' for k in ('strict','inner','eligible','complete'))]
    elig={r['key']:r for r in signed}
    assert len(elig)==len(signed)
    assert Counter(elig[k]['animal'] for k in card['fit'])=={a:len(card['fit'])//4 for a in mice}
    with ThreadPoolExecutor(5) as pool: files=list(pool.map(extract,proof['field_files']))
    grids[branch]={key:grid for key,grid,_ in files}
    assert len(grids[branch])==714 and grids['BASE']==grids[branch]
    pool=[r for _,_,lst in files for r in lst]
    assert len(pool)==len(elig) and {r['key'] for r in pool}==elig.keys()
    replay=cm.assign(model,pool);err=[]
    for r in replay:
        a=elig[r['key']]
        assert r['component']==(int(a['component']) if a['component'] else None) and r['reason']==(a['reason'] or None)
        if r['confidence'] is not None:err.append(abs(r['confidence']-float(a['confidence'])))
    assert max(err)<1e-8
    audit[branch]=dict(archived_assignments_reproduced=len(replay),max_confidence_deviation=max(err),components=model['components'],n_fit=len(card['fit']),fit_id=card['id'],algorithm_sha256=card['implementation'])
    print(branch,audit[branch],flush=True)
    label=subset_names[0 if branch=='BASE' else 1];results[label]=replay
    if branch=='LOCAL':
        results[subset_names[2]]=cm.assign(models['BASE'],[dict(o,values=dict(o['values'],**{rank:o['base_pct']})) for o in pool])
    pools[branch]={r['animal']:r for r in rows(dr/'coverage.csv') if in_scope(r) and r['zone']=='inner' and r['qc']=='UNION_4'}
assert len({v[0] for v in grids['BASE'].values()})==57
for label,objs in results.items():
    op=label.split('_')[0]; classifier='LOCAL' if label==subset_names[1] else 'BASE'
    for a,m in mice.items():
        rr=[o for o in objs if o['animal']==a]; ct=Counter(o['component'] for o in rr); n=len(rr); yes=n-ct[None]
        assert n==int(pools[op][a]['eligible'])
        if op==classifier:assert yes==int(pools[op][a]['assigned'])
        k=models[classifier]['components']
        row=dict(mouse=m,masks=op,classification=classifier,n_fit_per_mouse=audit[classifier]['n_fit']//4,k=k,eligible=n,assigned=yes,coverage_pct=100*yes/n,unassigned=n-yes,outside=sum(r['reason']=='OUTSIDE_TRAIN_RANGE' for r in rr),low_posterior=sum(r['reason']=='POSTERIOR_BELOW_FROZEN_THRESHOLD' for r in rr),**{'C'+str(i):ct[i] if i<k else '' for i in range(6)})
        assert row['outside']+row['low_posterior']==n-yes
        assert all(ct[i]>0 for i in range(k))
        row['leading']=','.join('C'+str(i) for i in range(k) if ct[i]==max(ct[j] for j in range(k)))
        scount.append(row)
        print(label,m,yes,n,round(row['coverage_pct'],2),ct,row['leading'],flush=True)
save('profiles.csv',scount)
# Use per-mask partner states archived separately for each segmentation.
obs={};states={};fields={};output=[];pairs=[];state_summary=[]
for op,tag,folder,proofname,file in [('BASE',subset_names[0],'four_neun_three_z_20261128','receipt.json','matched_field_objects.csv'),('LOCAL',subset_names[2],'four_th_in_neun_20261128','receipt_raw.json','object.csv')]:
    dr=src/folder; proof=load(dr/proofname);check(dr/file,proof['outputs'][file]);audit['inputs'][folder+'/'+file]=proof['outputs'][file]
    rr=list(rows(dr/file)); obs={r['object_key']:r for r in rr}
    assert len(rr)==len(obs)==(580 if op=='BASE' else 4472)
    temp=defaultdict(list)
    for r in results[tag]:
        if r['component'] in (0,1) and r['values']['acquired_Z']==3:temp[(r['animal'],r['czi'],r['field'])].append(r)
    fields[op]={t for t,rr in temp.items() if {x['component'] for x in rr}=={0,1}}
    states[op]={}
    for t in sorted(fields[op]):
        rec=[]
        for r in temp[t]:
            x=obs[r['key']]
            assert (x['animal'],x['czi'],x['field'])==t and float(x['volume_um3'])==r['values']['volume_um3']
            if op=='BASE':assert int(x['component'])==r['component'] and int(x['neun_label'])==r['neun_id']
            else:assert int(x['neun_id'])==r['neun_id'] and int(x['acquired_z'])==3
            assert x['state'] in ('qualified','weak','zero','ambiguous')
            rec.append((r['component'],int(x['state']=='qualified')))
        states[op][t]=rec
    if op=='BASE':
        assert sum(map(len,states[op].values()))==len(obs)
        check(dr/'animal.csv',proof['outputs']['animal.csv'])
        prior={r['animal']:r for r in rows(dr/'animal.csv')}
for domain in ['both_profiles','same_fields']:
    for op in states:
        for a,m in mice.items():
            fs=fields[op] if domain=='both_profiles' else fields['BASE'] & fields['LOCAL']
            use=sorted(t for t in fs if t[0]==a);cz=sorted({t[1] for t in use})
            x=dict(mouse=m,masks=op,subset=domain,fields=len(use),CZI=len(cz))
            for k in (0,1):
                fsums=defaultdict(list);positive=total=0
                for t in use:
                    hits=[b for c,b in states[op][t] if c==k]
                    positive+=sum(hits);total+=len(hits);fsums[t[1]].append(mean(hits))
                x[f'C{k}_with_TH']=positive;x[f'C{k}_total']=total
                x[f'C{k}_balanced_pct']=100*mean(mean(f) for f in fsums.values())
            x['C1_minus_C0_pp']=x['C1_balanced_pct']-x['C0_balanced_pct']
            if domain=='both_profiles' and op=='BASE':
                assert abs(x['C1_minus_C0_pp']-float(prior[a]['delta_C1_minus_C0_pp']))<1e-10
                for k in (0,1):
                    assert int(prior[a][f'N_C{k}'])==x[f'C{k}_total'] and int(prior[a][f'qualified_C{k}'])==x[f'C{k}_with_TH']
            state_summary.append(x)
            print(domain,op,m,len(use),len(cz),round(x['C1_minus_C0_pp'],3),flush=True)
save('partners.csv',state_summary)
for op in states:
    for t,items in sorted(states[op].items()):
        row=dict(mouse=mice[t[0]],masks=op,czi=t[1],field=t[2],common=int(t in fields['BASE'] & fields['LOCAL']))
        for k in (0,1):
            hits=[b for c,b in items if c==k];row[f'C{k}_with_TH']=sum(hits);row[f'C{k}_total']=len(hits)
        pairs.append(row)
save('partner_fields.csv',pairs)
audit['study']={'fields':714,'czi':57,'matched_grid':True,'common_fields_with_C0_and_C1_at_3Z':len(fields['BASE']&fields['LOCAL'])}
(out/'checks/analysis_readback.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2)+'\n')
