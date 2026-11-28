"""Build paired factorial, transfer, G0/G1 and Z sensitivity tables from verified cases."""
from study_inputs import study_value
from collections import Counter,defaultdict
from itertools import product
from math import fsum
from pathlib import Path
import csv
import json
import numpy as np

ROOT=Path(__file__).resolve().parent
ANIMALS=(study_value('legacy_paired/aggregate_check.l11c9'),study_value('legacy_paired/aggregate_check.l11c20'))
TARGETS=('488_soma','647_soma','DAPI_nucleus')
NAME=dict(zip(TARGETS,('TH','NeuN','DAPI')))
def read(p):
    return json.loads(p.read_bytes())
def save(name,content):
    path=ROOT/name
    tmp=path.with_suffix('.part')
    tmp.write_text(json.dumps(content,ensure_ascii=False,allow_nan=False,indent=1))
    tmp.replace(path)
def div(x,y):
    return x/y if y else None
def q(values):
    v=[float(x) for x in values if x is not None and np.isfinite(x)]
    if not v:
        return dict(n=0,q25=None,median=None,q75=None,mean=None)
    a,b,c=np.quantile(v,[.25,.5,.75])
    return dict(n=len(v),q25=float(a),median=float(b),q75=float(c),mean=fsum(v)/len(v))
def aggregate(*,sc,expected):
    keys=('N_GT_P10','N_pred_P10','TP50','FP50','FN50','TP75','FP75','FN75','N_split','N_merge')
    d={k:sum(row[k] for row in sc) for k in keys}
    cv=fsum(row['V_um3'] for row in sc)
    d['V_um3']=cv
    errors=[s['signed_error_P10'] for s in sc]
    d['bias_density_mm3']=div(1e9*sum(errors),cv)
    d['absolute_error_density_mm3']=div(1e9*sum(map(abs,errors)),cv)
    d.update(AP50_micro=div(d['TP50'],d['TP50']+d['FP50']+d['FN50']),
             AP75_micro=div(d['TP75'],d['TP75']+d['FP75']+d['FN75']),
             AP50_field=q(s['AP50'] for s in sc),AP75_field=q(s['AP75'] for s in sc),
             coverage=len(sc),expected=expected,state='COMPLETE' if len(sc)==expected else 'PARTIAL')
    pair=[x for row in sc for x in row['matched']]
    d['raw_absolute_ADU']=q(abs(r['error_mean_RAW_ADU']) for r in pair)
    d['raw_signed_ADU']=q(r['error_mean_RAW_ADU'] for r in pair)
    d['volume_absolute_pct']=q(abs(r['error_volume_percent']) for r in pair)
    d['volume_signed_pct']=q(r['error_volume_percent'] for r in pair)
    d['P10_both_pairs']=sum(r['GT_P10'] and r['pred_P10'] for r in pair)
    d['morph_profile_changed']=sum(r['morph_profile_changed'] for r in sc)
    d['morph_profile_pairs']=sum(r['morph_profile_assigned_pairs'] for r in sc)
    missed=[o for s in sc for o in s['missed']]
    d['missed']=dict(n=len(missed),V_um3=q(r['V_um3'] for r in missed),raw_mean_ADU=q(r['raw_mean_ADU'] for r in missed),
        P10=sum(r['P10'] for r in missed),profiles=dict(Counter(str(r['morphology']['component']) for r in missed if r['morphology'])))
    return d

def factorial(cells,target,arm):
    A,B,C,D=(cells[k]['scores']['G0'] for k in ('BASE_RAW','BASE_W','OWN_W','OWN_RAW'))
    fields={}
    for k in ('AP50','AP75','N_pred_P10','signed_error_mm3'):
        a,b,c,d=(v[k] for v in (A,B,C,D))
        if any(v is None for v in (a,b,c,d)):
            fields[k]=None
            continue
        fields[k]=dict(W_effect_BASE=b-a,W_effect_FT=c-d,FT_effect_W=c-b,FT_effect_RAW=d-a,interaction=(c-b)-(d-a))
    match=[{r['GT_id']:r for r in v['matched']} for v in (A,B,C,D)]
    shared=sorted(set.intersection(*(set(m) for m in match)))
    common=[]
    for k in shared:
        a,b,c,d=(r[k] for r in match)
        assert len({r['GT_native_ADU'] for r in (a,b,c,d)})==1
        assert len({r['GT_volume_um3'] for r in (a,b,c,d)})==1
        profiles=[r['pred_morph_profile'] for r in (a,b,c,d)]
        common.append(dict(GT_id=k,GT_volume_um3=a['GT_volume_um3'],GT_native_ADU=a['GT_native_ADU'],
            pred_profiles=profiles,native_ADU_by_arm=[r['pred_native_ADU'] for r in (a,b,c,d)],
            volume_um3_by_arm=[r['pred_volume_um3'] for r in (a,b,c,d)],
            raw_effect_interaction_ADU=(c['pred_native_ADU']-b['pred_native_ADU'])-(d['pred_native_ADU']-a['pred_native_ADU']),
            volume_effect_interaction_um3=(c['pred_volume_um3']-b['pred_volume_um3'])-(d['pred_volume_um3']-a['pred_volume_um3'])))
    return dict(target=target,case=arm,paired_effect=fields,all_four_detected=len(shared),details=common,
        all_four_profile_labels=sum(all(x is not None for x in r['pred_profiles']) for r in common),
        changed_profile_labels=sum(all(x is not None for x in r['pred_profiles']) and len(set(r['pred_profiles']))>1 for r in common))

def z_summary(rows):
    z=[o for f in rows for o in f['objects'] if o['wide_complete'] and o['anchor_in_9']]
    bands=[]
    for lo,hi in ((0,5),(5,10),(10,15),(15,20),(20,25),(25,study_value('legacy_paired/aggregate_check.l83c59'))):
        subset=[x for x in z if lo<=x['z_extent_um']<hi]
        bands.append(dict(lo_um=lo,hi_um=hi if hi!=study_value('legacy_paired/aggregate_check.l85c51') else None,
            eligible=len(subset),no_contact=sum(not r['cuts_or_contacts_9_boundary'] for r in subset),
            geometric_match=sum(r['short_id'] is not None for r in subset),
            safe_and_matched=sum(r['short_id'] is not None and not r['cuts_or_contacts_9_boundary'] for r in subset)))
    return dict(fields=len(rows),N9_P10=sum(f['N9_P10'] for f in rows),N18_same_P10=sum(f['N18_cropped_P10'] for f in rows),
        V_um3=fsum(f['V_um3'] for f in rows),eligible_broad=len(z),no_contact=sum(not o['cuts_or_contacts_9_boundary'] for o in z),
        geometric_match=sum(o['short_id'] is not None for o in z),bands=bands,
        mean_change_ADU=q(x['matched_mean_ADU_change'] for x in z))

def main():
    source=read(ROOT/'CHECK_INPUTS.json')
    by_case={c['id']:c for c in source['fields']}
    expected={}
    for c in source['fields']:
        own=c['id'][:2]
        other='8w' if own=='6w' else '6w'
        for t in TARGETS:
            for arm,m in (('BASE_RAW','RAW-BASE'),('BASE_W','W-BASE'),('OWN_W','W-'+own),
                          ('OWN_RAW','RAW-'+own),('OTHER_W','W-'+other)):
                expected[c['id'],t,arm]=ROOT/'check-scores'/c['id']/t/(m+'.json')
    found=defaultdict(dict);counts=[];scored=[]
    for (case,t,arm),p in expected.items():
        if not p.is_file():
            continue
        d=read(p)
        assert (d['case'],d['target'])==(case,t) and d['GT_sha256']==by_case[case]['checks'][t]['GT']['GT_sha256']
        assert d['scores']['G0']['state']=='COMPLETE'
        found[case,t][arm]=d
        item=dict(case=case,animal=d['animal'],channel=NAME[t],target=t,arm=arm,weights=d['weights'],
            weights_sha256=d['weights_sha256'],input_sha256=d['input_sha256'],GT_sha256=d['GT_sha256'])
        for k,m in d['scores'].items():
            if k not in ('G0','G1') or m['state']!='COMPLETE':
                continue
            scored.append(dict(item,method=k,**{q:v for q,v in m.items() if not isinstance(v,(list,dict))}))
    assert len({(a['case'],a['target'],a['arm'],a['method']) for a in scored})==len(scored)
    assert len(expected)==study_value('legacy_paired/aggregate_check.l120c26')
    rows=[]; paired=[];g01=[];z0=[]
    for k,by in sorted(found.items()):
        case,t=k
        if all(a in by for a in ('BASE_RAW','OWN_RAW','BASE_W','OWN_W')):
            paired.append(factorial(by,t,case))
        if 'OWN_W' in by:
            a=by['OWN_W']['scores']
            if 'G0_vs_G1' in a:
                g01.append(dict(case=case,target=t,animal=by['OWN_W']['animal'],**a['G0_vs_G1']))
            if 'Z9_vs_Z18' in a:
                z0.append(dict(case=case,target=t,animal=by['OWN_W']['animal'],**a['Z9_vs_Z18']))
    for a,t,arm in product(ANIMALS,TARGETS,('BASE_RAW','BASE_W','OWN_W','OWN_RAW','OTHER_W')):
        seq=[found[c['id'],t][arm]['scores']['G0'] for c in source['fields'] if c['animal']==a and arm in found[c['id'],t]]
        if seq:
            rows.append(dict(animal=a,target=t,arm=arm,**aggregate(sc=seq,expected=study_value('legacy_paired/aggregate_check.l135c83'))))
    z=[]
    for a,t in product(ANIMALS,TARGETS):
        chosen=[x for x in z0 if x['animal']==a and x['target']==t]
        if chosen:
            z.append(dict(animal=a,target=t,**z_summary(chosen)))
    keys=('animal','channel','case','arm','method','weights','AP50','AP75','TP50','FP50','FN50','N_GT_P10','N_pred_P10',
          'signed_error_P10','V_um3','signed_error_mm3','N_split','N_merge','morph_profile_assigned_pairs','morph_profile_changed',
          'weights_sha256','input_sha256','GT_sha256')
    with (ROOT/'F05_F06_CHECK_fields.csv').open('w',encoding='utf-8-sig',newline='') as out:
        w=csv.DictWriter(out,keys,extrasaction='ignore');w.writeheader();w.writerows(scored)
    save('CHECK-comparison.json',dict(expected=study_value('legacy_paired/aggregate_check.l146c47'),computed=sum(len(v) for v in found.values()),groups=rows,fields=scored,
        factorial_paired=paired,G0_G1=g01,Z9_Z18=z0,Z_summary=z,
        missing=[dict(case=k[0],target=k[1],arm=k[2]) for k,p in expected.items() if not p.is_file()],
        method='COMPASS_G0_PINNED_PREEXISTING_DEFAULTS_FOR_ALL_ARMS',
        paired_four_per_animal=True,biological_n=2,manual_source='ARCHIVED_WITH_MODEL_ASSISTANCE'))
    print('CHECK',sum(len(v) for v in found.values()),120,'factorial',len(paired),'G0/G1',len(g01),'Z',len(z0))
if __name__=='__main__':
    main()
