"""Evaluate only the previously proposed TH-local / NeuN-common / DAPI-common combination."""
from collections import Counter
from itertools import combinations
from statistics import mean
import csv
import json
import numpy as np

from summarize_biology import (ROOT, SERVER, TARGETS, TH, NEUN, DAPI, WEEKS, DOMAINS,
    MARKERS, DONORS, DIRECTIONS, PAIRS, sealed, physical_weights, associations_independent,
    at_anchor, quotient, rel, signed, close, write_csv)


CHOSEN={TH:'LOCAL',NEUN:'COMMON',DAPI:'COMMON'}


def field_measure(r):
    assert r['state']=='COMPLETE'
    with np.load(SERVER/r['mask_file'],allow_pickle=False) as f:
        labels={t:f[CHOSEN[t]+'_'+t] for t in TARGETS}
        spacing=f['spacing_zyx_um']
        z=f['source_Z'].tolist()
    voxel=float(np.prod(spacing))
    weights={'FULL_9Z':np.full(labels[TH].shape,voxel),
             'P10':physical_weights(labels[TH].shape,spacing,z,r['common_P10'])}
    objects={t:{o['id']:o for o in r['branch_results'][CHOSEN[t]]['objects'][t]} for t in TARGETS}
    matches={t:{m['prediction_id']:m['GT_id'] for m in r['AP50_matches'][CHOSEN[t]][t]} for t in TARGETS}
    all_calls={a+'|'+b:associations_independent(a,b,labels,objects,spacing,z) for a,b in DIRECTIONS}
    out={}
    for domain,w in weights.items():
        rows={t:r['branch_results'][CHOSEN[t]]['domains'][domain]['channels'][t] for t in TARGETS}
        gt=r['branch_results']['GT']['domains'][domain]
        donor={}
        for a,b in DONORS:
            n=sum(at_anchor(objects[a][i],labels[b],spacing,z)>0 for i in rows[a]['eligible_ids'])
            v=float(w[labels[b]>0].sum())
            close(v,rows[b]['mask_um3'])
            if (a,b)==(NEUN,DAPI):
                expected=r['branch_results']['COMMON']['domains'][domain]['conditional'][a+'|'+b]
                assert n==expected['N']
                close(v,expected['donor_um3'])
            donor[a+'|'+b]=dict(N=n,V=v,GT_N=gt['conditional'][a+'|'+b]['N'],GT_V=gt['conditional'][a+'|'+b]['donor_um3'])
        associations={}
        for a,b in DIRECTIONS:
            key=a+'|'+b
            calls={i:all_calls[key][i] for i in rows[a]['eligible_ids']}
            pred={(i,v[1]) for i,v in calls.items() if v[0]=='qualified'}
            ref={(v['anchor_id'],v['partner_id']) for v in gt['associations'][key] if v['state']=='qualified'}
            mapped={(matches[a][i],matches[b][j]) for i,j in pred if i in matches[a] and j in matches[b]}
            tp=len(ref & mapped)
            associations[key]=dict(N=len(pred),base=len(calls),GT_N=len(ref),GT_base=len(gt['associations'][key]),
                                    TP=tp,FP=len(pred)-tp,FN=len(ref)-tp)
        orphan=set(rows[DAPI]['eligible_ids'])-set(map(int,np.unique(labels[DAPI][(labels[TH]>0)|(labels[NEUN]>0)])))
        ref=set(gt['DAPI_zero_both'])
        tp=len({matches[DAPI][i] for i in orphan if i in matches[DAPI]} & ref)
        associations['DAPI_zero_both']=dict(N=len(orphan),base=rows[DAPI]['N'],GT_N=len(ref),
              GT_base=gt['channels'][DAPI]['N'],TP=tp,FP=len(orphan)-tp,FN=len(ref)-tp)
        overlap={}
        for a,b in PAIRS:
            key=a+'|'+b
            cut=float(w[(labels[a]>0)&(labels[b]>0)].sum())
            overlap[key]=dict(intersection=cut,union=rows[a]['mask_um3']+rows[b]['mask_um3']-cut,
                               GT_intersection=gt['intersections'][key]['intersection_um3'],
                               GT_union=gt['intersections'][key]['union_um3'])
        out[domain]=dict(donor=donor,associations=associations,overlap=overlap)
    return out


def main():
    assert json.loads((ROOT/'VERIFICATION.json').read_text())['state']=='COMPLETE_VERIFIED'
    fields=[sealed(p) for p in sorted((SERVER/'fields').glob('*.json'))]
    assert len(fields)==16 and Counter(f['week'] for f in fields)=={1:4,4:4,6:4,8:4}
    measurements=[(f['week'],field_measure(f)) for f in fields]
    density=[]
    links=[]
    overlap=[]
    for week in WEEKS:
        for domain in DOMAINS:
            parts=[v[domain] for w,v in measurements if w==week]
            for a,b in DONORS:
                key=a+'|'+b
                q={k:sum(r['donor'][key][k] for r in parts) for k in ('N','V','GT_N','GT_V')}
                rho=quotient(q['N']*1e9,q['V'])
                gt=quotient(q['GT_N']*1e9,q['GT_V'])
                density.append(dict(week=week,domain=domain,pair=MARKERS[a]+'|'+MARKERS[b],**q,
                            density_mm3=rho,GT_density_mm3=gt,relative_error_pct=rel(rho,gt),error_mm3=signed(rho,gt)))
            for name in [a+'|'+b for a,b in DIRECTIONS]+['DAPI_zero_both']:
                q={k:sum(r['associations'][name][k] for r in parts) for k in ('N','base','GT_N','GT_base','TP','FP','FN')}
                frac=quotient(100*q['N'],q['base'])
                gt=quotient(100*q['GT_N'],q['GT_base'])
                links.append(dict(week=week,domain=domain,direction='DAPI→сомы' if name=='DAPI_zero_both' else '→'.join(MARKERS[t] for t in name.split('|')),
                    category='zero_both' if name=='DAPI_zero_both' else 'qualified',**q,percent=frac,GT_percent=gt,
                    error_pp=signed(frac,gt),F1=quotient(2*q['TP'],2*q['TP']+q['FP']+q['FN'])))
            for a,b in PAIRS:
                key=a+'|'+b
                q={k:sum(r['overlap'][key][k] for r in parts) for k in ('intersection','union','GT_intersection','GT_union')}
                overlap.append(dict(week=week,domain=domain,pair=MARKERS[a]+'|'+MARKERS[b],**q,
                     intersection_error_pct=rel(q['intersection'],q['GT_intersection'])))
    write_csv('MIXED_CONDITIONAL_DENSITY.csv',density)
    write_csv('MIXED_ASSOCIATIONS.csv',links)
    write_csv('MIXED_OVERLAP_VOLUMES.csv',overlap)
    result=[]
    for domain in DOMAINS:
        for a,b in DONORS:
            pair=MARKERS[a]+'|'+MARKERS[b]
            rr=[r for r in density if r['domain']==domain and r['pair']==pair]
            errors=[r['error_mm3'] for r in rr]
            contrasts=[abs(v['error_mm3']-u['error_mm3']) for u,v in combinations(rr,2)]
            directions=[int((v['GT_density_mm3']-u['GT_density_mm3'])*(v['density_mm3']-u['density_mm3'])>0) for u,v in combinations(rr,2)]
            result.append(dict(domain=domain,pair=pair,mean_abs_density_error=mean(abs(x) for x in errors),
                    mean_abs_relative_error_pct=mean(abs(r['relative_error_pct']) for r in rr),
                    mean_abs_contrast_error=mean(contrasts),correct_directions=sum(directions),pairs=len(directions)))
    write_csv('MIXED_SUMMARY.csv',result)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
