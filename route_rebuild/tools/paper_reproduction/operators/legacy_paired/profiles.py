"""Exploratory within-animal GMMs on one geometry and one feature scale."""
from study_inputs import study_value
from collections import Counter,defaultdict
from math import fsum,ceil,log,isfinite
from pathlib import Path
import csv
import gzip
import hashlib
import json
import sys

import numpy as np
import scipy
import sklearn
from scipy.optimize import linear_sum_assignment
from scipy.spatial.distance import cdist
from scipy.special import logsumexp
from scipy.stats import chi2
from sklearn.mixture import GaussianMixture

ROOT=Path(sys.argv[1]).resolve()
ANIMALS=(study_value('legacy_paired/profiles.l21c9'),study_value('legacy_paired/profiles.l21c20'))
MODES={'647_soma':'9aabe033','DAPI_nucleus':'5f2b4e0e','488_soma':'9d8e85aa'}
SHAPE=['volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3','bbox_extent','sphericity']
BRIGHT=['q_net','internal_spread','background_contrast']
COLUMNS=SHAPE+['acquired_Z']+BRIGHT+['raw_ADU','background_ADU','raw_digital_top','raw_valid_um3']
SEED=study_value('legacy_paired/profiles.l26c5')
MARGIN=.15
NEAR=1.
MIN_FIT=50
MIN_POST=.80

def items(seq):
    return [float(x) for x in seq if x is not None and isfinite(x)]

def q(seq):
    a=items(seq)
    return dict(n=len(a),q25=float(np.quantile(a,.25)),median=float(np.median(a)),q75=float(np.quantile(a,.75))) if a else dict(n=0,q25=None,median=None,q75=None)

def measures(rows):
    return {c:q(x['values'].get(c) for x in rows) for c in COLUMNS}

def sha(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def save(name,obj):
    p=ROOT/name; tmp=p.with_suffix('.part')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=1))
    tmp.replace(p)

def wquant(x,w,fraction):
    i=np.argsort(x,kind='stable')
    x,w=x[i],w[i]
    return float(np.interp(fraction,(np.cumsum(w)-.5*w)/sum(w),x,left=x[0],right=x[-1]))

def wscene(rows):
    n=Counter(x['scene'] for x in rows)
    return np.array([1/(len(n)*n[x['scene']]) for x in rows])

def effective(cols,r,bio_signal):
    missing=[k for k in cols if r['values'].get(k) is None or not isfinite(r['values'][k])]
    if bio_signal and r['values']['raw_digital_top'] !=0:
        return 'NATIVE_DIGITAL_RAIL_OR_UNKNOWN'
    if missing:
        return 'MISSING:'+','.join(missing)
    if r['values']['volume_um3']<=0 or ('acquired_Z' in cols and r['values']['acquired_Z']<=0):
        return 'BAD_PHYSICAL_FEATURE'
    return None

def native_x(cols,rows,sorted_reference,bio_signal):
    if not rows:
        return np.empty((0,len(cols)))
    vals=np.array([[r['values'][k] for k in cols] for r in rows],dtype=float)
    for j,k in enumerate(cols):
        if k in ('volume_um3','acquired_Z'):
            vals[:,j]=np.log(vals[:,j])
        if bio_signal and k in BRIGHT:
            v=sorted_reference[k]
            vals[:,j]=.5*(np.searchsorted(v,vals[:,j],side='left')+np.searchsorted(v,vals[:,j],side='right'))/len(v)
    return vals

def matrix_fit(X,rows,min_fit=MIN_FIT,k_fixed=None,seed=SEED):
    if len(X)<min_fit or len({r['scene'] for r in rows})<3:
        return None,[]
    bands=[k_fixed] if k_fixed else range(1,min(6,len(X)//10)+1)
    ok=[]; audit=[]
    for k in bands:
        g=GaussianMixture(k,covariance_type='diag',max_iter=300,n_init=5,random_state=seed,reg_covar=.02)
        g.fit(X)
        ids=g.predict(X)
        low=max(5,ceil(.03*len(rows)))
        support=[sum(ids==i)>=low and len({r['scene'] for at,r in enumerate(rows) if ids[at]==i})>=2 for i in range(k)]
        state=bool(g.converged_ and all(support))
        val=float(g.bic(X))
        audit.append(dict(K=k,BIC=val,valid=state,objects_by_k=np.bincount(ids,minlength=k).tolist()))
        if state:
            ok.append((val,k,g))
    return (min(ok,key=lambda x:(x[0],x[1]))[2] if ok else None),audit

def assign(g,x):
    if g is None or not len(x):
        return np.full(len(x),-1,dtype=int),np.full(len(x),0.0)
    posterior=g.predict_proba(x)
    k=posterior.argmax(1)
    p=posterior.max(1)
    rad=(((x-g.means_[k])**2)/g.covariances_[k]).sum(axis=1)
    k[(p<MIN_POST)|(rad>chi2.ppf(.999,x.shape[1]))]=-1
    return k,p

def centroids(x,labels):
    return {int(i):np.median(x[labels==i],axis=0) for i in sorted(set(labels)-{-1})}

def pairs(A,B):
    u=sorted(A);v=sorted(B)
    if not u or not v:
        return []
    dims=len(A[u[0]])
    D=cdist(np.stack([A[i] for i in u]),np.stack([B[j] for j in v]))/np.sqrt(dims)
    seq=[]
    for x,i in enumerate(u):
        order=np.argsort(D[x],kind='stable')
        j=int(order[0])
        alt=int(order[1]) if len(order)>1 else None
        jorder=np.argsort(D[:,j],kind='stable')
        xalt=int(jorder[1]) if len(jorder)>1 else None
        gapx=float(D[x,alt]-D[x,j]) if alt is not None else None
        gapy=float(D[xalt,j]-D[x,j]) if xalt is not None else None
        d=float(D[x,j])
        recip=int(jorder[0])==x
        state='CANDIDATE' if recip and d<=NEAR and all(g is None or g>=MARGIN for g in (gapx,gapy)) else (
            'NO_PLAUSIBLE_PAIR' if d>NEAR else 'AMBIGUOUS')
        seq.append(dict(profile_6w=i,closest_8w=v[j],distance=d,alternate_8w=v[alt] if alt is not None else None,
            alternate_distance=float(D[x,alt]) if alt is not None else None,
            alternate_6w_for_closest=(u[xalt] if xalt is not None else None),
            reciprocal=recip,gap_6w=gapx,gap_8w=gapy,state=state,
            full_distances=[dict(profile_8w=k,distance=float(y)) for k,y in zip(v,D[x])],
            sensitivity={f'{r}/{m}':bool(recip and d<=r and all(g is None or g>=m for g in (gapx,gapy)))
                for r in (.75,1.,1.25) for m in (0.,.15,.3)}))
    return seq

def subset_pairs(keys,rows,X,base,components):
    # A deleted file affects one animal at a time. Keep the original scale and rank map fixed.
    statuses=[]
    for s in range(2):
        if base[s] is None:
            continue
        fit=keys[s]
        for f in sorted({rows[s][i]['source_file'] for i in fit}):
            fitidx=np.array([i for i in fit if rows[s][i]['source_file']!=f],dtype=int)
            if len(fitidx)<MIN_FIT:
                statuses.append(dict(animal=ANIMALS[s],file=f,state='INSUFFICIENT_AFTER_DELETION',n=len(fitidx),pairs=[]))
                continue
            other,_=matrix_fit(X[s][fitidx],[rows[s][i] for i in fitidx],k_fixed=base[s].n_components,seed=SEED+27)
            if other is None:
                statuses.append(dict(animal=ANIMALS[s],file=f,state='REFIT_UNSUPPORTED',n=len(fitidx),pairs=[]))
                continue
            distance=cdist(base[s].means_,other.means_)/np.sqrt(X[s].shape[1])
            i,j=linear_sum_assignment(distance)
            convert={int(y):int(x) for x,y in zip(i,j) if distance[x,y]<=NEAR}
            applied=np.array([z for z,r in enumerate(rows[s]) if r['source_file']!=f],dtype=int)
            labels,_=assign(other,X[s][applied])
            mapped=np.array([convert.get(int(k),-1) for k in labels])
            ct=centroids(X[s][applied],mapped)
            joined=list(components)
            joined[s]=ct
            statuses.append(dict(animal=ANIMALS[s],file=f,n=len(fitidx),state='COMPUTED',
                assignment_fraction={str(k):float(sum(mapped==k)/len(applied)) for k in ct},
                pairs=pairs(*joined),medians={str(k):c.tolist() for k,c in ct.items()}))
    return statuses

def balance(rows,X,labels,components):
    # Equal weight per represented field within each profile. This shifts medians independently of GMM fitting.
    atl=[]
    for u,x,l,c in zip(rows,X,labels,components):
        ct={}
        for k in c:
            mask=l==k
            chosen=[r for r,use in zip(u,mask) if use]
            w=wscene(chosen)
            ct[k]=np.array([wquant(col,w,.5) for col in x[mask].T])
        atl.append(ct)
    return pairs(*atl)

def balanced_field_subsamples(rows,X,labels,pair_table):
    """Compare fixed assignments with equal numbers of contributing fields."""
    all_fields=[sorted({r['scene'] for r in rr}) for rr in rows]
    size=min(map(len,all_fields),default=0)
    if size<3 or not pair_table:
        return dict(state='INSUFFICIENT',common_fields=size,replicates=0)
    rng=np.random.default_rng(SEED+91)
    keys={(v['profile_6w'],v['closest_8w']):Counter() for v in pair_table}
    for iteration in range(32):
        estimates=[]
        for rr,x,l,pool in zip(rows,X,labels,all_fields):
            chosen=set(rng.choice(pool,size=size,replace=False))
            take=np.array([r['scene'] in chosen for r in rr])
            med={}
            for k in sorted(set(l[take])-{-1}):
                subset=take&(l==k)
                used=[r for r,ok in zip(rr,subset) if ok]
                if len({r['scene'] for r in used})<2:
                    continue
                w=wscene(used)
                med[int(k)]=np.array([wquant(col,w,.5) for col in x[subset].T])
            estimates.append(med)
        together=pairs(*estimates)
        for (a,b),counts in keys.items():
            if a in estimates[0] and b in estimates[1]:
                counts['eligible']+=1
                if any(p['profile_6w']==a and p['closest_8w']==b and p['state']=='CANDIDATE' for p in together):
                    counts['candidate']+=1
    return dict(state='COMPUTED',common_fields=size,replicates=32,
                support=[dict(profile_6w=a,profile_8w=b,eligible=c['eligible'],candidate=c['candidate'])
                         for (a,b),c in sorted(keys.items())])

def profile(target,records,fields,bio_signal,archive):
    cols=SHAPE+(['acquired_Z'] if target=='647_soma' else [])
    if bio_signal:
        cols+=BRIGHT if target=='647_soma' else ['q_net','background_contrast']
    expected=records
    eligible=[[],[]]; reasons=[{},{}]; references=[{},{}]; allX=[]
    for a in range(2):
        for r in expected[a]:
            why=effective(cols,r,bio_signal)
            if why:
                reasons[a][r['key']]=why
            else:
                eligible[a].append(r)
        if bio_signal:
            for k in set(cols)&set(BRIGHT):
                references[a][k]=np.sort([r['values'][k] for r in eligible[a] if not r['is_CHECK']])
                if not len(references[a][k]):
                    return dict(state='INSUFFICIENT_RANK_REFERENCE',target=target,features=cols)
        allX.append(native_x(cols,eligible[a],references[a],bio_signal))
    fitidx=[np.array([j for j,r in enumerate(rs) if not r['is_CHECK']],dtype=int) for rs in eligible]
    casecount=[len(v) for v in fitidx]
    if min(casecount)==0:
        return dict(state='INSUFFICIENT_SUPPORT',target=target,fit_n=casecount,features=cols)
    pool=np.concatenate([x[i] for x,i in zip(allX,fitidx)])
    w=np.concatenate([.5*wscene([r[j] for j in idx]) for r,idx in zip(eligible,fitidx)])
    centers=np.array([wquant(f,w,.5) for f in pool.T])
    scales=np.array([wquant(f,w,.75)-wquant(f,w,.25) for f in pool.T])
    active=scales>1e-9
    # Constant dimensions cannot provide distances or numerical stability.
    dropped=[k for k,m in zip(cols,active) if not m]
    fitcols=[k for k,m in zip(cols,active) if m]
    assert active.any()
    X=[(x[:,active]-centers[active])/scales[active] for x in allX]
    labels=[];models=[];summ=[]
    for a in range(2):
        i=fitidx[a]
        g,tries=(None,[]) if archive else matrix_fit(X[a][i],[eligible[a][j] for j in i])
        models.append(g)
        if archive:
            labs=np.array([r['archived_component'] if r['archived_component'] is not None else -1 for r in eligible[a]],dtype=int)
            confidence=np.zeros(len(labs))
        else:
            labs,confidence=assign(g,X[a])
        labels.append(labs)
        byscene=Counter(r['scene'] for r in expected[a])
        assignment={}
        for r,k,p in zip(eligible[a],labs,confidence):
            if k<0:
                reasons[a][r['key']]='ARCHIVED_ASSIGNMENT_MISSING' if archive else (
                    'FIT_INSUFFICIENT' if g is None else 'LOW_POSTERIOR_OR_OUTSIDE_PROFILE')
            else:
                assignment[r['key']]=int(k)
        cs=[]
        for j in sorted(set(labs)-{-1}):
            sub=[r for r,k in zip(eligible[a],labs) if k==j]
            if not sub:
                continue
            byfile=Counter(r['source_file'] for r in sub)
            fs=Counter(r['scene'] for r in sub)
            relative_ranks={key:q(allX[a][labs==j,cols.index(key)]) for key in BRIGHT if key in cols} if bio_signal else {}
            cs.append(dict(id=int(j),count=len(sub),of_assigned=len(sub)/len(assignment),of_retained=len(sub)/len(expected[a]),
                fields=len(fs),files=dict(byfile),measurements=measures(sub),relative_RAW_ranks=relative_ranks,
                field_balanced_fraction=fsum(fs[s]/n for s,n in byscene.items())/len(byscene)))
        reasons_count=Counter(reasons[a].values())
        assert len(assignment)+sum(reasons_count.values())==len(expected[a])
        lost=[r for r in expected[a] if r['key'] not in assignment]
        got=[r for r in expected[a] if r['key'] in assignment]
        model=None if g is None else dict(means=g.means_.tolist(),covars=g.covariances_.tolist(),weights=g.weights_.tolist())
        summ.append(dict(animal=ANIMALS[a],retained=len(expected[a]),assigned=len(assignment),fit=len(i),eligible=len(eligible[a]),
            fit_fields=len({eligible[a][j]['scene'] for j in i}),positive_fields=len(byscene),
            acquisition_fields=len(fields[a]),V_um3=fsum(y['volume_um3'] for y in fields[a]),
            lost=reasons_count,lost_by_id=reasons[a],assigned_values=measures(got),not_assigned_values=measures(lost),
            fit_candidates=tries,components=cs,assignments=assignment,model=model))
    comp=[centroids(x,l) for x,l in zip(X,labels)]
    core=pairs(*comp)
    balanced=balance(eligible,X,labels,comp)
    balanced_subsamples=balanced_field_subsamples(eligible,X,labels,core)
    stability=[] if archive or any(g is None for g in models) else subset_pairs(fitidx,eligible,X,models,comp)
    for p in core:
        key=(p['profile_6w'],p['closest_8w'])
        applicable=[z for z in stability if z['state']=='COMPUTED']
        p['leave_CZI_total']=len(stability)
        p['leave_CZI_valid']=len(applicable)
        p['leave_CZI_same_reciprocal']=sum(any((y['profile_6w'],y['closest_8w'])==key and y['reciprocal'] for y in z['pairs']) for z in applicable)
        p['leave_CZI_same_candidate']=sum(any((y['profile_6w'],y['closest_8w'])==key and y['state']=='CANDIDATE' for y in z['pairs']) for z in applicable)
        distance=[y['distance'] for z in applicable for y in z['pairs'] if (y['profile_6w'],y['closest_8w'])==key]
        p['leave_CZI_distances']=q(distance)
        p['equal_field_candidate']=any((y['profile_6w'],y['closest_8w'])==key and y['state']=='CANDIDATE' for y in balanced)
    return dict(target=target,state='COMPUTED' if comp[0] and comp[1] else 'INSUFFICIENT_SUPPORT',
        analysis='ARCHIVED' if archive else 'RELATIVE_RAW_RANKS' if bio_signal else 'MORPHOLOGY',
        features=fitcols,dropped=dropped,scale={k:float(v) for k,v in zip(fitcols,scales[active])},
        center={k:float(v) for k,v in zip(fitcols,centers[active])},
        thresholds=dict(near=NEAR,margin=MARGIN,posterior=MIN_POST,min_fit=MIN_FIT,diag_covariance_floor=.02),
        per_animal=summ,pairs=core,balanced_pairs=balanced,balanced_subsamples=balanced_subsamples,leave_CZI=stability)

def main():
    source=json.loads((ROOT/'source-receipt.json').read_bytes())
    assert all(sha(ROOT/p)==digest for p,digest in source['files'].items() if p!='stored-links.jsonl.gz')
    with gzip.open(ROOT/'objects.jsonl.gz','rt') as f:
        objects=[json.loads(l) for l in f]
    fields=json.loads((ROOT/'fields.json').read_bytes())
    assert len(fields)==3*study_value('legacy_paired/profiles.l317c26') and len({(r['animal'],r['target'],r['scene']) for r in fields})==len(fields)
    summary=[]; ranking=[]; eligible_stats={}
    coverage=defaultdict(Counter)
    for target,prefix in MODES.items():
        for animal in ANIMALS:
            f=[r for r in fields if r['animal']==animal and r['target']==target]
            total=[r for r in objects if r['animal']==animal and r['target']==target]
            v=fsum(r['volume_um3'] for r in f)
            for metric in ('COMMON_P10','UNION_4','STRICT_SCALARS','STRICT_SCALARS_CHANNEL','P10_channel'):
                group=[r for r in total if r[metric]]
                vol=fsum(r['channel_frame_um3'] for r in f) if metric in ('P10_channel','STRICT_SCALARS_CHANNEL') else v
                value=dict(animal=animal,target=target,filter=metric,fields=len(f),N=len(group),V_um3=vol,density_mm3=1e9*len(group)/vol,descriptors=measures(group))
                summary.append(value)
            for mask in (r for r in total if r['COMMON_P10']):
                for flag,state in mask['rule'].items():
                    coverage[animal,target][flag,state]+=1
            removed=[x for x in total if x['COMMON_P10'] and not x['UNION_4']]
            kept=[x for x in total if x['UNION_4']]
            eligible_stats[animal+'|'+target]=dict(removed=measures(removed),retained=measures(kept),
                flags={flag:{s:int(coverage[animal,target][flag,s]) for s in ('TRUE','FALSE','UNKNOWN')} for flag in source['flags']},
                removed_by_file=dict(Counter(x['source_file'] for x in removed)))
        modefs=[[x for x in fields if x['target']==target and x['animal']==a and x['mode'].startswith(prefix)] for a in ANIMALS]
        group=[[x for x in objects if x['target']==target and x['animal']==a and x['mode'].startswith(prefix) and x['UNION_4']] for a in ANIMALS]
        print(target,'common regime',list(map(len,modefs)),'retained',list(map(len,group)),flush=True)
        if target=='488_soma':
            ranking.append(dict(target=target,analysis='MORPHOLOGY_UNIVARIATE',state='COMPUTED',
                per_animal=[dict(animal=a,retained=len(rs),acquisition_fields=len(ff),V_um3=fsum(t['volume_um3'] for t in ff),
                positive_fields=len({x['scene'] for x in rs}),metrics=measures(rs),by_file={f:measures([r for r in rs if r['source_file']==f])
                for f in sorted({r['source_file'] for r in rs})}) for a,rs,ff in zip(ANIMALS,group,modefs)]))
        for b,archival in [(False,False),(True,False),(True,True)]:
            v=profile(target,group,modefs,b,archival)
            ranking.append(v)
            print(target,v.get('analysis'),v['state'],[(x['fit'],x['assigned'],len(x['components'])) for x in v.get('per_animal',[])],flush=True)
    # Memberships of all objects remain separate from model metadata in the JSON receipt.
    save('profiles.json',dict(software=dict(numpy=np.__version__,scipy=scipy.__version__,sklearn=sklearn.__version__),
            biological_n=2,summary=summary,matches=ranking,exclusion_diagnostics=eligible_stats,source=source))
    byfield=defaultdict(Counter)
    for o in objects:
        if o['COMMON_P10']:
            k=(o['animal'],o['target'],o['scene'])
            byfield[k]['ALL']+=1
            byfield[k]['D030']+=o['UNION_4']
            byfield[k]['STRICT_SCALARS']+=o['STRICT_SCALARS']
    with (ROOT/'F03_fields.csv').open('w',newline='',encoding='utf-8-sig') as out:
        w=csv.writer(out);w.writerow(('animal','channel','field','CZI','scene_selector','mode','V_um3','ALL','UNION_4','STRICT_SCALARS','role'))
        for f in fields:
            c=byfield[f['animal'],f['target'],f['scene']]
            w.writerow((f['animal'],f['target'],f['caption'],f['source_file'],f['native_S'],f['mode'],f['volume_um3'],
                        c['ALL'],c['D030'],c['STRICT_SCALARS'],'CHECK' if f['is_CHECK'] else 'PROJECT'))
if __name__=='__main__':
    # Analytic controls for symmetry, tied ambiguity, order, and invariance to a representational duplicate.
    a={1:np.ones(2),2:np.zeros(2)}
    b={7:np.ones(2),8:np.zeros(2),9:np.zeros(2)}
    assert pairs(a,b)[0]['state']=='CANDIDATE' and pairs(a,b)[1]['state']=='AMBIGUOUS'
    assert pairs(a,b)==pairs(dict(reversed(list(a.items()))),dict(reversed(list(b.items()))))
    main()
