#!/usr/bin/env python3
"""Verify the returned CHECK arrays independently and aggregate by biological mouse."""
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean, median
import csv
import hashlib
import json
import math

import numpy as np
from scipy.stats import wasserstein_distance


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / 'server'
TARGETS = ('488_soma','647_soma','DAPI_nucleus')
MARKERS = dict(zip(TARGETS,('TH','NeuN','DAPI')))
TH, NEUN, DAPI = TARGETS
BRANCHES = ('GT','LOCAL','COMMON')
DOMAINS = ('FULL_9Z','P10')
COHORTS = ('FULL_COMPLETE','P10','P10_Z3')
WEEKS = (1,4,6,8)
FEATURES = ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3',
            'bbox_extent','occupied_Z','sphericity')
STATES = ('qualified','weak','ambiguous','zero')
DIRECTIONS = ((TH,NEUN),(NEUN,TH),(DAPI,TH),(DAPI,NEUN))
PAIRS = ((TH,NEUN),(TH,DAPI),(NEUN,DAPI))
DONORS = ((TH,NEUN),(NEUN,DAPI))


def digest_file(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sealed(p):
    doc=json.loads(p.read_bytes())
    data=json.dumps({k:v for k,v in doc.items() if k!='sha256'},ensure_ascii=False,
                    sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    assert hashlib.sha256(data).hexdigest()==doc['sha256'],p
    return doc


def quotient(n,d):
    return n/d if d>0 else None


def signed(value,ref):
    return value-ref if value is not None and ref is not None else None


def rel(value,ref):
    return 100*(value-ref)/ref if value is not None and ref is not None and ref>0 else None


def close(a,b):
    assert math.isclose(float(a),float(b),rel_tol=2e-8,abs_tol=1e-7),(a,b)


def write_csv(name,rows):
    keys=list(dict.fromkeys(k for row in rows for k in row))
    with (ROOT/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def physical_weights(shape,spacing,zlist,frame):
    start=[np.asarray(zlist)*spacing[0],np.arange(shape[1])*spacing[1],np.arange(shape[2])*spacing[2]]
    lo=frame['lower_xyz_um'][::-1]
    hi=frame['upper_xyz_um'][::-1]
    lengths=[np.maximum(0,np.minimum(x+d,h)-np.maximum(x,l)) for x,d,l,h in zip(start,spacing,lo,hi)]
    return lengths[0][:,None,None]*lengths[1][None,:,None]*lengths[2][None,None,:]


def verify_geometry(mask,objects,spacing,zlist):
    """Independent physical moments and bounds for every observed original ID."""
    coordinates=np.array(np.nonzero(mask)).T
    ids,inverse,n=np.unique(mask[tuple(coordinates.T)],return_inverse=True,return_counts=True)
    assert set(map(int,ids))==set(objects)
    if not len(ids):
        return 0
    lo=np.full((len(ids),3),max(mask.shape),dtype=np.int64)
    hi=np.zeros((len(ids),3),dtype=np.int64)
    for a in range(3):
        np.minimum.at(lo[:,a],inverse,coordinates[:,a])
        np.maximum.at(hi[:,a],inverse,coordinates[:,a])
    pos=coordinates*spacing
    center=np.array([np.bincount(inverse,weights=pos[:,a],minlength=len(ids))/n for a in range(3)]).T
    # Center first to prevent cancellation for small objects far from the origin.
    centered=pos-center[inverse]
    cov=np.zeros((len(ids),3,3))
    for a in range(3):
        for b in range(a,3):
            v=np.bincount(inverse,weights=centered[:,a]*centered[:,b],minlength=len(ids))/n
            cov[:,a,b]=cov[:,b,a]=v
    cov+=np.diag(spacing**2/12)
    eigen=np.linalg.eigvalsh(cov)[:,::-1]
    anchor=((lo+hi+1)/2)*spacing
    anchor[:,0]+=zlist[0]*spacing[0]
    zz=np.unique(inverse*mask.shape[0]+coordinates[:,0])
    nz=np.bincount(zz//mask.shape[0],minlength=len(ids))
    voxel=float(np.prod(spacing))
    for j,label in enumerate(ids):
        r=objects[int(label)]
        close(r['volume_um3'],n[j]*voxel)
        close(r['equivalent_diameter_um'],(6*n[j]*voxel/math.pi)**(1/3))
        close(r['bbox_extent'],n[j]/np.prod(hi[j]-lo[j]+1))
        close(r['axis_ratio_L1_L2'],math.sqrt(eigen[j,0]/eigen[j,1]))
        close(r['axis_ratio_L2_L3'],math.sqrt(eigen[j,1]/eigen[j,2]))
        assert r['occupied_Z']==nz[j]
        assert np.allclose(r['anchor_xyz_um'],anchor[j,::-1],rtol=0,atol=1e-8)
        complete=bool(np.all(lo[j]>0) and np.all(hi[j]<np.asarray(mask.shape)-1))
        assert r['complete']==complete and r['full_anchor']
        if r['sphericity'] is not None:
            assert 0<r['sphericity']<=1+1e-6 and complete and r['occupied_Z']>=3
    return len(ids)


def at_anchor(obj,mask,spacing,zlist):
    x,y,z=np.floor(np.asarray(obj['anchor_xyz_um'])/spacing[::-1]).astype(int)
    return int(mask[zlist.index(z),y,x])


def sparse_hits(a,b):
    hit=(a>0)&(b>0)
    codes=(a[hit].astype('uint64')<<np.uint64(32)) | b[hit].astype('uint64')
    d=defaultdict(dict)
    for k,n in zip(*np.unique(codes,return_counts=True)):
        k=int(k)
        d[k>>32][k & 0xffffffff]=int(n)
    return d


def associations_independent(a,b,labels,objects,spacing,zlist):
    """Independent sparse calculation of the article's object-overlap rules."""
    hits=sparse_hits(labels[a],labels[b])
    voxel=float(np.prod(spacing))
    sizes={t:{i:round(o['volume_um3']/voxel) for i,o in objects[t].items()} for t in (a,b)}
    score=defaultdict(dict)
    reverse=defaultdict(dict)
    for i,peers in hits.items():
        for j,n in peers.items():
            s=n/(sizes[a][i] if a==DAPI else sizes[a][i]+sizes[b][j]-n)
            score[i][j]=s
            reverse[j][i]=s
    result={}
    for i,o in objects[a].items():
        ordered=sorted(score[i].items(),key=lambda x:(-x[1],x[0]))
        if not ordered:
            result[i]=('zero',None,0.0)
            continue
        j,s=ordered[0]
        rival=ordered[1][1] if len(ordered)>1 else 0
        if a==DAPI:
            state=('weak' if s<.50 or at_anchor(o,labels[b],spacing,zlist)!=j else
                   'ambiguous' if s-rival<.10 else 'qualified')
        else:
            other=sorted(reverse[j].items(),key=lambda x:(-x[1],x[0]))
            rival=max(rival,other[1][1] if len(other)>1 else 0)
            state=('weak' if s<.30 else 'ambiguous' if other[0][0]!=i or s-rival<.10 else 'qualified')
        result[i]=(state,j if state=='qualified' else None,s)
    return result


def verify_field(r, prior):
    mask_file=SERVER/r['mask_file']
    assert digest_file(mask_file)==r['mask_file_sha256']
    with np.load(mask_file,allow_pickle=False) as z:
        masks={b:{t:z[b+'_'+t] for t in TARGETS} for b in BRANCHES}
        assert z['support'].dtype==bool and z['support'].all()
        spacing=z['spacing_zyx_um']
        zlist=z['source_Z'].tolist()
    grid=r['grid']
    assert list(spacing)==grid['spacing_zyx_um'] and zlist==grid['core_source_z']
    shape=masks['GT'][TH].shape
    assert shape==(9,512,512)
    voxel=float(np.prod(spacing))
    weights={'FULL_9Z':np.full(shape,voxel),'P10':physical_weights(shape,spacing,zlist,r['common_P10'])}
    p10=weights['P10']
    assert np.all(p10>=0) and np.all(p10<=voxel+1e-10)
    checked=Counter()
    for domain,w in weights.items():
        close(w.sum(),r['geometric_um3'][domain])
    for branch in BRANCHES:
        branch_r=r['branch_results'][branch]
        labels=masks[branch]
        objects={t:{o['id']:o for o in branch_r['objects'][t]} for t in TARGETS}
        for t in TARGETS:
            assert labels[t].shape==shape and labels[t].dtype==np.uint32
            checked['object_geometry']+=verify_geometry(labels[t],objects[t],spacing,zlist)
            if branch=='GT':
                assert hashlib.sha256(labels[t].astype('<u4',copy=False).tobytes()).hexdigest()==r['inputs'][t]['GT_array']
        expected_calls={a+'|'+b:associations_independent(a,b,labels,objects,spacing,zlist) for a,b in DIRECTIONS}
        for domain,w in weights.items():
            d=branch_r['domains'][domain]
            for t in TARGETS:
                record=d['channels'][t]
                ids={o['id'] for o in objects[t].values() if o['P10' if domain=='P10' else 'full_anchor']}
                assert ids==set(record['eligible_ids']) and len(ids)==record['N']
                v=float(w[labels[t]>0].sum())
                vg=float(w[masks['GT'][t]>0].sum())
                ov=float(w[(labels[t]>0)&(masks['GT'][t]>0)].sum())
                close(v,record['mask_um3'])
                close(vg,record['mask_GT_um3'])
                close(ov,record['mask_intersection_GT_um3'])
                old=prior[r['case'],MARKERS[t]]
                side={'GT':'fixed','LOCAL':'local','COMMON':'fixed'}[branch]
                prefix='P10_' if domain=='P10' else ''
                assert record['N']==int(old[side+'_'+prefix+('N_GT' if branch=='GT' else 'N_pred')])
                checked['volume_and_count']+=1
            for (a,b) in PAIRS:
                v=float(w[(labels[a]>0)&(labels[b]>0)].sum())
                close(v,d['intersections'][a+'|'+b]['intersection_um3'])
                checked['intersection']+=1
            for a,b in DONORS:
                q=d['conditional'][a+'|'+b]
                ids=[i for i in d['channels'][a]['eligible_ids'] if at_anchor(objects[a][i],labels[b],spacing,zlist)>0]
                assert ids==q['anchor_ids'] and len(ids)==q['N']
                close(q['donor_um3'],d['channels'][b]['mask_um3'])
                if q['density_mm3'] is not None:
                    close(q['density_mm3'],1e9*q['N']/q['donor_um3'])
                else:
                    assert q['donor_um3']==0 and q['N']==0
                checked['conditional_density']+=1
            for direction,calls in d['associations'].items():
                for v in calls:
                    state,partner,score=expected_calls[direction][v['anchor_id']]
                    assert (state,partner)==(v['state'],v['partner_id']),(r['case'],branch,direction,v,(state,partner,score))
                    close(score,v['score'])
                    checked['directional_object_association']+=1
            orphan=set(d['channels'][DAPI]['eligible_ids'])-set(map(int,np.unique(labels[DAPI][(labels[TH]>0)|(labels[NEUN]>0)])))
            assert orphan==set(d['DAPI_zero_both'])
    for branch in ('LOCAL','COMMON'):
        mp={t:{m['prediction_id']:m['GT_id'] for m in r['AP50_matches'][branch][t]} for t in TARGETS}
        for domain in DOMAINS:
            d=r['branch_results'][branch]['domains'][domain]
            g=r['branch_results']['GT']['domains'][domain]
            for a,b in DIRECTIONS:
                name=a+'|'+b
                gt={(v['anchor_id'],v['partner_id']) for v in g['associations'][name] if v['state']=='qualified'}
                pred={(v['anchor_id'],v['partner_id']) for v in d['associations'][name] if v['state']=='qualified'}
                mapped={(mp[a][i],mp[b][j]) for i,j in pred if i in mp[a] and j in mp[b]}
                tp=len(mapped & gt)
                q=r['association_match_scores'][branch][domain][name]
                assert (q['TP'],q['FP'],q['FN'])==(tp,len(pred)-tp,len(gt)-tp)
    return checked


def load():
    receipt=sealed(SERVER/'COMPLETE.json')
    assert receipt['state']=='COMPLETE' and receipt['fields']==16 and receipt['field_channel_pairs']==48 and receipt['self_test']=='PASS'
    assert len(receipt['files'])==32
    assert digest_file(ROOT/'program/check_biology.py')==receipt['program_sha256']
    for f,v in receipt['files'].items():
        p=SERVER/f
        assert p.is_relative_to(SERVER) and p.stat().st_size==v['bytes'] and digest_file(p)==v['sha256']
    prior_root=ROOT.parent/'server/results'
    prior_report=json.loads((prior_root/'report.json').read_bytes())
    assert digest_file(prior_root/'report.json')==receipt['prior_report_file_sha256']
    assert digest_file(prior_root/'fields.csv')==prior_report['tables']['fields.csv']
    with (prior_root/'fields.csv').open(encoding='utf-8-sig',newline='') as f:
        prior={(r['field'],r['marker']):r for r in csv.DictReader(f)}
    rows=[sealed(p) for p in sorted((SERVER/'fields').glob('*.json'))]
    assert len(rows)==16 and Counter(r['week'] for r in rows)=={1:4,4:4,6:4,8:4}
    assert len({r['scene'] for r in rows})==16
    counts=Counter()
    for r in rows:
        assert r['state']=='COMPLETE' and r['intake_sha256']==receipt['intake_sha256']
        assert r['guard_id']==receipt['guard_id'] and r['program_sha256']==receipt['program_sha256']
        assert r['parity']=='ALL_3_CHANNELS_G0_AP_COUNTS_P10'
        counts.update(verify_field(r,prior))
        print(r['case'],'independent array checks OK',flush=True)
    (ROOT/'VERIFICATION.json').write_text(json.dumps(dict(state='COMPLETE_VERIFIED',source_manifest_sha256=digest_file(SERVER/'COMPLETE.json'),
             checksummed_files=len(receipt['files']),fields=len(rows),independent_checks=dict(counts),
             prior_CHECK_pairs=48,server_analytical_fixtures='PASS',
             aggregator_sha256=digest_file(Path(__file__))),ensure_ascii=False,indent=2)+'\n')
    return rows


def cohort(obj,name):
    if name=='FULL_COMPLETE':
        return obj['complete'] and obj['full_anchor']
    return obj['P10'] and (name!='P10_Z3' or obj['occupied_Z']>=3)


def values(rows,key):
    return [o[key] for o in rows if o[key] is not None and math.isfinite(o[key])]


def distribution(a):
    return (float(np.median(a)),float(np.quantile(a,.25)),float(np.quantile(a,.75))) if a else (None,None,None)


def morphology_tables(group,week):
    rows=[]
    matched=[]
    for target in TARGETS:
        for c in COHORTS:
            points={b:[o for field in group for o in field['branch_results'][b]['objects'][target] if cohort(o,c)] for b in BRANCHES}
            for key in FEATURES:
                ref=values(points['GT'],key)
                gtmed,_,_=distribution(ref)
                for b in BRANCHES:
                    v=values(points[b],key)
                    med,lo,hi=distribution(v)
                    wd=float(wasserstein_distance(ref,v)) if ref and v else None
                    rows.append(dict(week=week,marker=MARKERS[target],cohort=c,feature=key,branch=b,
                        eligible=len(points[b]),measured=len(v),median=med,q25=lo,q75=hi,GT_median=gtmed,
                        median_error=signed(med,gtmed),median_relative_error_pct=rel(med,gtmed),
                        wasserstein=wd,wasserstein_over_GT_median=quotient(wd,gtmed) if wd is not None and gtmed is not None else None))
            shared=[]
            for field in group:
                objects={b:{o['id']:o for o in field['branch_results'][b]['objects'][target]} for b in BRANCHES}
                maps={b:{r['GT_id']:r['prediction_id'] for r in field['AP50_matches'][b][target]} for b in ('LOCAL','COMMON')}
                for i in set(maps['LOCAL']) & set(maps['COMMON']):
                    triplet={'GT':objects['GT'][i],**{b:objects[b][maps[b][i]] for b in ('LOCAL','COMMON')}}
                    if all(cohort(o,c) for o in triplet.values()):
                        shared.append(triplet)
            for key in FEATURES:
                same=[v for v in shared if all(v[b][key] is not None and math.isfinite(v[b][key]) for b in BRANCHES)]
                for b in ('LOCAL','COMMON'):
                    errors=[rel(v[b][key],v['GT'][key]) for v in same]
                    errors=[x for x in errors if x is not None]
                    absolute=[abs(v[b][key]-v['GT'][key]) for v in same]
                    matched.append(dict(week=week,marker=MARKERS[target],cohort=c,feature=key,branch=b,
                        common_matched=len(shared),measured=len(same),GT_eligible=len(points['GT']),
                        median_error_pct=median(errors) if errors else None,
                        median_absolute_relative_error_pct=median(abs(v) for v in errors) if errors else None,
                        median_absolute_error=median(absolute) if absolute else None))
    return rows,matched


def measure_mouse(group,week):
    volumes=[]
    associations=[]
    link_scores=[]
    intersections=[]
    conditional=[]
    for domain in DOMAINS:
        geo=sum(r['geometric_um3'][domain] for r in group)
        for b in BRANCHES:
            parts=[r['branch_results'][b]['domains'][domain] for r in group]
            baseline=[r['branch_results']['GT']['domains'][domain] for r in group]
            for t in TARGETS:
                measure=[p['channels'][t] for p in parts]
                vm=sum(r['mask_um3'] for r in measure)
                gt=sum(r['mask_GT_um3'] for r in measure)
                intersection=sum(r['mask_intersection_GT_um3'] for r in measure)
                volumes.append(dict(week=week,domain=domain,marker=MARKERS[t],branch=b,fields=len(group),
                    count=sum(r['N'] for r in measure),geometry_um3=geo,mask_um3=vm,GT_mask_um3=gt,
                    occupancy_pct=100*vm/geo,mask_error_um3=vm-gt,mask_relative_error_pct=rel(vm,gt),
                    foreground_Dice=quotient(2*intersection,vm+gt)))
            for a,b2 in PAIRS:
                key=a+'|'+b2
                vi=sum(p['intersections'][key]['intersection_um3'] for p in parts)
                vg=sum(p['intersections'][key]['intersection_um3'] for p in baseline)
                va=sum(p['channels'][a]['mask_um3'] for p in parts)
                vb=sum(p['channels'][b2]['mask_um3'] for p in parts)
                vga=sum(p['channels'][a]['mask_um3'] for p in baseline)
                vgb=sum(p['channels'][b2]['mask_um3'] for p in baseline)
                iou=quotient(vi,va+vb-vi)
                gt_iou=quotient(vg,vga+vgb-vg)
                intersections.append(dict(week=week,domain=domain,pair=MARKERS[a]+'|'+MARKERS[b2],branch=b,
                    intersection_um3=vi,GT_intersection_um3=vg,intersection_relative_error_pct=rel(vi,vg),
                    foreground_IoU=iou,GT_foreground_IoU=gt_iou,IoU_error=signed(iou,gt_iou),
                    a_fraction_overlapping_b=quotient(vi,va),b_fraction_overlapping_a=quotient(vi,vb)))
            for a,b2 in DONORS:
                key=a+'|'+b2
                n=sum(p['conditional'][key]['N'] for p in parts)
                v=sum(p['conditional'][key]['donor_um3'] for p in parts)
                ng=sum(p['conditional'][key]['N'] for p in baseline)
                vg=sum(p['conditional'][key]['donor_um3'] for p in baseline)
                rho,gt_rho=quotient(n*1e9,v),quotient(ng*1e9,vg)
                conditional.append(dict(week=week,domain=domain,pair=MARKERS[a]+'|'+MARKERS[b2],branch=b,
                    N=n,GT_N=ng,count_error=n-ng,donor_um3=v,GT_donor_um3=vg,donor_error_um3=v-vg,
                    donor_relative_error_pct=rel(v,vg),density_mm3=rho,GT_density_mm3=gt_rho,
                    density_error_mm3=signed(rho,gt_rho),density_relative_error_pct=rel(rho,gt_rho),
                    empty_donor_fields=sum(p['conditional'][key]['donor_um3']==0 for p in parts)))
            for a,b2 in DIRECTIONS:
                key=a+'|'+b2
                stat=Counter(v['state'] for p in parts for v in p['associations'][key])
                gt_stat=Counter(v['state'] for p in baseline for v in p['associations'][key])
                n=sum(stat.values())
                ng=sum(gt_stat.values())
                assert n==sum(p['channels'][a]['N'] for p in parts)
                for state in STATES:
                    f,fr=quotient(100*stat[state],n),quotient(100*gt_stat[state],ng)
                    associations.append(dict(week=week,domain=domain,direction=MARKERS[a]+'→'+MARKERS[b2],category=state,branch=b,
                        N=stat[state],N_anchor=n,GT_N=gt_stat[state],GT_N_anchor=ng,percent=f,GT_percent=fr,
                        error_pp=signed(f,fr),density_mm3=stat[state]*1e9/geo))
            stat=Counter(v for p in parts for v in p['DAPI_categories'].values())
            gt_stat=Counter(v for p in baseline for v in p['DAPI_categories'].values())
            n,ng=sum(stat.values()),sum(gt_stat.values())
            assert n==sum(p['channels'][DAPI]['N'] for p in parts)
            for state in ('zero_both','qualified_both','qualified_only_TH','qualified_only_NeuN','neither_qualified_but_overlap'):
                f,fr=quotient(100*stat[state],n),quotient(100*gt_stat[state],ng)
                associations.append(dict(week=week,domain=domain,direction='DAPI→сомы',category=state,branch=b,
                    N=stat[state],N_anchor=n,GT_N=gt_stat[state],GT_N_anchor=ng,percent=f,GT_percent=fr,
                    error_pp=signed(f,fr),density_mm3=stat[state]*1e9/geo))
        for b in ('LOCAL','COMMON'):
            for name in [a+'|'+b2 for a,b2 in DIRECTIONS]+['DAPI_zero_both']:
                parts=[r['association_match_scores'][b][domain][name] for r in group]
                s={k:sum(p[k] for p in parts) for k in ('TP','FP','FN','GT','predicted')}
                direction='DAPI→сомы' if name=='DAPI_zero_both' else '→'.join(MARKERS[t] for t in name.split('|'))
                link_scores.append(dict(week=week,domain=domain,direction=direction,
                    category='zero_both' if name=='DAPI_zero_both' else 'qualified',branch=b,**s,
                    precision=quotient(s['TP'],s['TP']+s['FP']),recall=quotient(s['TP'],s['TP']+s['FN']),
                    F1=quotient(2*s['TP'],2*s['TP']+s['FP']+s['FN']),
                    Jaccard=quotient(s['TP'],s['TP']+s['FP']+s['FN'])))
    return volumes,associations,link_scores,intersections,conditional


def compare_summary(rows,keys,metrics):
    """Equal weight per mouse; report coverage for endpoints that are not defined."""
    groups=defaultdict(list)
    for r in rows:
        if r['branch']!='GT':
            groups[tuple(r[k] for k in keys)].append(r)
    out=[]
    for group,rr in groups.items():
        for metric,absolute in metrics:
            item=dict(zip(keys,group),metric=metric,absolute=absolute)
            for b in ('LOCAL','COMMON'):
                part=[r for r in rr if r['branch']==b]
                assert {r['week'] for r in part}==set(WEEKS) and len(part)==4
                vals=[abs(r[metric]) if absolute else r[metric] for r in part if r[metric] is not None]
                item[b]=mean(vals) if vals else None
                item[b+'_mice']=len(vals)
            out.append(item)
    return out


def density_contrasts(conditional):
    out=[]
    for domain in DOMAINS:
        for pair in (MARKERS[TH]+'|'+MARKERS[NEUN],MARKERS[NEUN]+'|'+MARKERS[DAPI]):
            for b in ('LOCAL','COMMON'):
                part=sorted((r for r in conditional if r['domain']==domain and r['pair']==pair and r['branch']==b),key=lambda r:r['week'])
                for a,z in combinations(part,2):
                    ref=signed(z['GT_density_mm3'],a['GT_density_mm3'])
                    obs=signed(z['density_mm3'],a['density_mm3'])
                    err=signed(obs,ref)
                    out.append(dict(domain=domain,pair=pair,branch=b,week_a=a['week'],week_b=z['week'],
                                    GT_difference_mm3=ref,difference_mm3=obs,error_mm3=err,
                                    absolute_error_mm3=abs(err) if err is not None else None,
                                    correct_direction=int(obs*ref>0) if ref not in (None,0) and obs is not None else None))
    return out


def main():
    fields=load()
    collected={k:[] for k in ('morphometry','matched_morphometry','mask_volumes','correspondences',
                              'association_scores','overlap_volumes','conditional_density')}
    for w in WEEKS:
        group=[r for r in fields if r['week']==w]
        m,mm=morphology_tables(group,w)
        collected['morphometry'].extend(m)
        collected['matched_morphometry'].extend(mm)
        for name,data in zip(('mask_volumes','correspondences','association_scores','overlap_volumes','conditional_density'),measure_mouse(group,w)):
            collected[name].extend(data)
    for name,data in collected.items():
        write_csv(name.upper()+'.csv',data)
    contrasts=density_contrasts(collected['conditional_density'])
    write_csv('CONDITIONAL_DENSITY_CONTRASTS.csv',contrasts)
    specifications=[
        ('morphometry',('cohort','marker','feature'),(('median_relative_error_pct',True),('wasserstein_over_GT_median',False))),
        ('matched_morphometry',('cohort','marker','feature'),(('median_absolute_relative_error_pct',False),('common_matched',False))),
        ('mask_volumes',('domain','marker'),(('mask_relative_error_pct',True),('foreground_Dice',False))),
        ('correspondences',('domain','direction','category'),(('error_pp',True),)),
        ('association_scores',('domain','direction','category'),(('F1',False),('Jaccard',False))),
        ('overlap_volumes',('domain','pair'),(('intersection_relative_error_pct',True),('IoU_error',True))),
        ('conditional_density',('domain','pair'),(('density_relative_error_pct',True),('density_error_mm3',True),('donor_relative_error_pct',True),('count_error',True))),
    ]
    summary=[]
    for name,keys,metrics in specifications:
        summary.extend(dict(family=name,**r) for r in compare_summary(collected[name],keys,metrics))
    write_csv('SUMMARY_EQUAL_MOUSE.csv',summary)
    print('Verified 16 fields; published', {k:len(v) for k,v in collected.items()},flush=True)


if __name__=='__main__':
    main()
