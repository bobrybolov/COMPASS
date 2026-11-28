"""Local, paired CHECK measurements and auditable intermediate identities."""
from study_inputs import study_value
from collections import Counter,defaultdict
from hashlib import sha256
from math import fsum,isclose,prod
from pathlib import Path
import csv
import json
import sys

import numpy as np
from scipy import ndimage
from scipy.stats import chi2
from scipy.special import logsumexp
from czi_route import analysis_geometry as shape
from czi_route.core import TARGETS,file_hash,atomic_json
from czi_route.experiment_check_density import measure_reference,_acquired_grid
from czi_route.transfer_metrics import volume_metrics

ROOT=Path(__file__).resolve().parent
ANIMALS=(study_value('legacy_paired/check_measurements.l20c9'),study_value('legacy_paired/check_measurements.l20c20'))
PIN=Path(study_value('legacy_paired/check_measurements.l21c9'))
def read(f):
    return json.loads(f.read_bytes())

def q(x):
    v=[float(a) for a in x if a is not None and np.isfinite(a)]
    if not v:
        return dict(n=0,median=None,q25=None,q75=None)
    a,b,c=np.quantile(v,[.25,.5,.75])
    return dict(n=len(v),median=float(b),q25=float(a),q75=float(c))

def ids_counts(labels):
    ix=np.unique(labels)
    if ix[0]!=0:
        ix=np.insert(ix,0,0)
    grid=np.searchsorted(ix,labels).astype(np.int32,copy=False)
    return ix,grid,np.bincount(grid.ravel(),minlength=len(ix))

def rectangular(labels,case,target,guard):
    pitch=np.asarray(case['spacing'][::-1])
    native=np.asarray(case['checks'][target]['raw_archive_row']['pitch'])
    low=np.array((0.,0.,case['core_z'][0]*pitch[2]))
    dims=np.array(labels.shape[::-1])
    high=low+dims*pitch
    eps=np.maximum(pitch,native)*.5
    margin=eps+np.asarray(guard['D95_xyz_um'][target])*.5
    assert (high-low-2*margin>0).all()
    keys,grid,ct=ids_counts(labels)
    v=float(np.prod(high-low-2*margin))
    ids=[]
    for k,box in zip(keys[1:],ndimage.find_objects(grid,len(keys)-1),strict=True):
        if box is None:
            continue
        a,b=(np.asarray([getattr(s,attr) for s in reversed(box)]) for attr in ('start','stop'))
        if np.any(a==0) or np.any(b==dims):
            continue
        lo,hi=low+a*pitch,low+b*pitch
        own=np.maximum(margin,(hi-lo)*.5+eps)
        center=(lo+hi)*.5
        if (lo>=low+eps).all() and (hi<=high-eps).all() and (center>=low+own).all() and (center<high-own).all():
            ids.append(int(k))
    return dict(IDs=ids,N=len(ids),V_um3=v)

def measurement(labels,raw,rails,spacing):
    assert labels.shape==raw.shape==rails.shape and np.isfinite(raw).all()
    ix,grid,n=ids_counts(labels)
    v=prod(spacing)
    num=np.bincount(grid.ravel(),weights=raw.ravel(),minlength=len(ix))
    clip=np.bincount(grid.ravel(),weights=rails.ravel(),minlength=len(ix))
    np.testing.assert_allclose(num.sum(),raw.sum(dtype=np.float64),atol=1e-4,rtol=1e-13)
    return {int(k):dict(voxels=int(n[i]),V_um3=float(n[i]*v),J_ADU_um3=float(num[i]*v),
        raw_mean_ADU=float(num[i]/n[i]),native_max_fraction=float(clip[i]/(4*n[i])),
        axes='ZYX') for i,k in enumerate(ix) if k}

def morphology(labels,case,complete_ids,template,animal):
    use=np.isin(labels,np.asarray(complete_ids,dtype=np.uint32))
    filtered=np.where(use,labels,0).astype(np.uint32,copy=False)
    if not complete_ids:
        return {}
    rows,_=shape.measure(filtered,np.ones(labels.shape,dtype=bool),_acquired_grid(case['geometry']))
    assert {r['id'] for r in rows}==set(complete_ids)
    out={}
    fm=next(r for r in template['per_animal'] if r['animal']==animal)
    mod=fm['model']
    features=template['features']
    occupied=[]
    for r in rows:
        assert r['observed_complete']
        z=r['context']['occupied_source_z']
        v={k:r['context'].get(k) for k in features}
        v.update(sphericity=r['surface'].get('sphericity'),acquired_Z=len(z))
        values=r['context']
        d=dict(volume_um3=values['volume_um3'],z_planes=len(z),axis_ratio_L1_L2=values['axis_ratio_L1_L2'],
            axis_ratio_L2_L3=values['axis_ratio_L2_L3'],sphericity=r['surface'].get('sphericity'),
            anchor_xyz_um=values['anchor_xyz_um'],component=None,surface_fragment_fraction=r['largest_component_fraction_6'])
        out[r['id']]=d
        if mod is not None and all(v.get(k) is not None and np.isfinite(v[k]) for k in features):
            x=np.array([((np.log(v[k]) if k in ('volume_um3','acquired_Z') else v[k])-template['center'][k])/template['scale'][k] for k in features])
            mu,var,weight=(np.asarray(mod[k],dtype=float) for k in ('means','covars','weights'))
            squared=np.sum((x[None,:]-mu)**2/var,axis=1)
            ll=np.log(weight)-.5*(squared+np.log(var).sum(axis=1))
            index=int(np.argmax(ll))
            if squared[index]<=chi2.ppf(.999,len(features)) and np.exp(ll[index]-logsumexp(ll))>=template['thresholds']['posterior']:
                d['component']=index
    return out

def metrics(truth,pred,support,case,target,guard,gt_metrics,raw,rails,template):
    values=volume_metrics(truth,pred,support,case['spacing'])
    gp=gt_metrics['P10']
    p=rectangular(pred,case,target,guard)
    assert isclose(p['V_um3'],gp['V_um3'],rel_tol=2e-10)
    rawp=measurement(pred,raw,rails,case['spacing'])
    rawg=gt_metrics['objects']
    m=values['metrics']['AP50']
    used_g={x['GT_id'] for x in m['matches']}
    used_p={x['prediction_id'] for x in m['matches']}
    assert len(used_g)==len(used_p)==m['TP']
    assert len(rawg)==values['N_GT'] and len(rawp)==values['N_pred']
    shape_pred=morphology(pred,case,p['IDs'],template,case['animal'])
    med=[]
    for x in m['matches']:
        g,h=x['GT_id'],x['prediction_id']
        a,b=rawg[g],rawp[h]
        scg=gt_metrics['shape'].get(g,{}).get('component')
        scp=shape_pred.get(h,{}).get('component')
        med.append(dict(**x,GT_P10=g in gp['IDs'],pred_P10=h in p['IDs'],
            GT_morph_profile=scg,pred_morph_profile=scp,GT_volume_um3=a['V_um3'],pred_volume_um3=b['V_um3'],
            error_volume_percent=100*(b['V_um3']-a['V_um3'])/a['V_um3'],
            GT_native_ADU=a['raw_mean_ADU'],pred_native_ADU=b['raw_mean_ADU'],
            error_mean_RAW_ADU=b['raw_mean_ADU']-a['raw_mean_ADU'],
            GT_native_rail_fraction=a['native_max_fraction'],pred_native_rail_fraction=b['native_max_fraction'],
            error_integral_ADU_um3=b['J_ADU_um3']-a['J_ADU_um3']))
    missed=[dict(id=k,**a,P10=k in gp['IDs'],morphology=gt_metrics['shape'].get(k)) for k,a in rawg.items() if k not in used_g]
    spurious=[dict(id=k,**b,P10=k in p['IDs'],morphology=shape_pred.get(k)) for k,b in rawp.items() if k not in used_p]
    amount=p['N']-gp['N']
    assignable=[u for u in med if u['GT_morph_profile'] is not None and u['pred_morph_profile'] is not None]
    return dict(AP50=m['value'],AP75=values['metrics']['AP75']['value'],
        TP50=m['TP'],FP50=m['FP'],FN50=m['FN'],TP75=values['metrics']['AP75']['TP'],
        FP75=values['metrics']['AP75']['FP'],FN75=values['metrics']['AP75']['FN'],N_GT_P10=gp['N'],N_pred_P10=p['N'],
        N_GT_all=len(rawg),N_pred_all=len(rawp),V_um3=gp['V_um3'],signed_error_P10=amount,
        signed_error_mm3=1e9*amount/gp['V_um3'],N_split=values['topology']['N_split_GT'],N_merge=values['topology']['N_merge_pred'],
        topology_events=values['topology']['events'],matched=med,missed=missed,spurious=spurious,
        matched_volume_error_pct=q(a['error_volume_percent'] for a in med),
        matched_abs_volume_error_pct=q(abs(a['error_volume_percent']) for a in med),
        matched_raw_error_ADU=q(a['error_mean_RAW_ADU'] for a in med),
        matched_abs_raw_error_ADU=q(abs(a['error_mean_RAW_ADU']) for a in med),
        morph_profile_assigned_pairs=len(assignable),
        morph_profile_changed=sum(u['GT_morph_profile']!=u['pred_morph_profile'] for u in assignable),
        support='OBSERVED_9_NATIVE_RAW_ON_NESTED_GRID')

def overlap_matrix(a,b):
    ia,ga,ca=ids_counts(a)
    ib,gb,cb=ids_counts(b)
    m=np.bincount(ga.ravel()*len(ib)+gb.ravel(),minlength=len(ia)*len(ib)).reshape(len(ia),len(ib))[1:,1:]
    return ia[1:],ib[1:],ca[1:],cb[1:],m

def zcompare(short,broad,z,case,target,guard,raw,rail,template):
    core=case['core_z']
    assert len(core)==len(short)==study_value('legacy_paired/check_measurements.l159c34') and len(z)==len(broad)==study_value('legacy_paired/check_measurements.l159c60') and set(core)<=set(z)
    broad_core=broad[[z.index(k) for k in core]]
    v=case['spacing'][0]
    p10s=rectangular(short,case,target,guard)
    p10b=rectangular(broad_core,case,target,guard)
    a,b,va,vb,t=overlap_matrix(broad_core,short)
    score=volume_metrics(broad_core,short,np.ones(short.shape,bool),case['spacing'])
    linked={x['GT_id']:x for x in score['metrics']['AP50']['matches']}
    wide,compact,_=ids_counts(broad)
    bb=dict(zip((int(k) for k in wide[1:]),ndimage.find_objects(compact,len(wide)-1),strict=True))
    wide_volume=measurement(broad_core,raw,rail,case['spacing'])
    narrow_volume=measurement(short,raw,rail,case['spacing'])
    rows=[]
    for i,k in enumerate(a):
        k=int(k); box=bb[k]
        assert box is not None
        dim=(box[0].stop-box[0].start)*v
        complete=all(b.start>0 and b.stop<limit for b,limit in zip(box,broad.shape))
        inside_mid=(core[0]<=z[box[0].start]+(box[0].stop-box[0].start-1)/2<=core[-1])
        cut=z[box[0].start]<=core[0] or z[box[0].stop-1]>=core[-1]
        p=linked.get(k)
        rows.append(dict(broad_id=k,wide_complete=complete,anchor_in_9=inside_mid,z_extent_um=dim,cuts_or_contacts_9_boundary=cut,
            short_id=p['prediction_id'] if p else None,matched_IoU=p['IoU'] if p else None,
            z0=z[box[0].start],z1=z[box[0].stop-1],shared_volume_um3=wide_volume[k]['V_um3'],
            matched_mean_ADU_change=(narrow_volume[p['prediction_id']]['raw_mean_ADU']-wide_volume[k]['raw_mean_ADU']) if p else None))
    assert np.array_equal(broad_core>0,short>0)
    a1=morphology(short,case,p10s['IDs'],template,case['animal'])
    b1=morphology(broad_core,case,p10b['IDs'],template,case['animal'])
    return dict(N9_P10=p10s['N'],N18_cropped_P10=p10b['N'],V_um3=p10s['V_um3'],
        N9_all=len(b),N18_intersecting_9=len(a),AP50_partition_agreement=score['metrics']['AP50']['value'],
        objects=rows,morphology_counts_short=dict(Counter(str(o['component']) for o in a1.values())),
        morphology_counts_wide_cropped=dict(Counter(str(o['component']) for o in b1.values())),
        native_change_ADU=q(x['matched_mean_ADU_change'] for x in rows))

def read_unit(path,case,target,sha_by_target):
    f=read(path)
    assert f['target']==target and f['case']==case['id'] and f['scene']==case['scene'] and f['core_z']==case['core_z']
    assert f['source_sha256']==case['checks'][target]['GT']['source_sha256'] and f['spacing']==case['spacing']
    expected=case['w']['archive_sha'] if f['input_kind']=='W' else case['raw_sha']
    assert f['artifact_sha256']==expected
    key=(target,f['weights'])
    if key in sha_by_target:
        assert sha_by_target[key]==f['weights_sha256']
    sha_by_target[key]=f['weights_sha256']
    file=path.with_name('volumes.npz')
    assert file_hash(file)==f['archive_sha']
    return f,file

def evaluate():
    cat=read(ROOT/'CHECK_INPUTS.json')
    models=read(ROOT/'profiles.json')
    templates={x['target']:x for x in models['matches'] if x['analysis']=='MORPHOLOGY'}
    out=ROOT/'check-scores';out.mkdir(exist_ok=True)
    assembled=ROOT/'assembled'
    sha_by_target={}
    n=0
    for case in cat['fields']:
        gp=ROOT/'ground-truth'/(case['id']+'.npz')
        assert file_hash(gp)==case['gt_npz_sha']
        with np.load(gp,allow_pickle=False) as zz:
            for target in TARGETS:
                case_dir=out/case['id']/target
                case_dir.mkdir(parents=True,exist_ok=True)
                paths=[p for p in sorted(assembled.glob(f'*/{target}/*/{case["id"]}/assembly.json'))]
                todo=[p for p in paths if not (case_dir/(p.parents[3].name+'-'+p.parents[1].name+'.json')).is_file()]
                if not todo:
                    continue
                gt=zz[target];support=zz['valid_'+target];raw=zz['raw_'+target];rails=zz['rail_'+target]
                g=rectangular(gt,case,target,cat['p10'])
                orig=case['checks'][target]
                assert g['N']==orig['p10_N'] and g['IDs']==orig['GT']['IDs'] and isclose(g['V_um3'],orig['p10_V_um3'],rel_tol=2e-10)
                check=measure_reference(gt,support,case['geometry'],orig['raw_archive_row']['pitch'][::-1],cat['p10'],target)
                assert check['IDs']==g['IDs'] and isclose(check['V_P10_um3'],g['V_um3'],rel_tol=2e-10)
                template=templates[target]
                gt_metrics=dict(P10=g,objects=measurement(gt,raw,rails,case['spacing']),
                    shape=morphology(gt,case,g['IDs'],template,case['animal']))
                for path in todo:
                    meta,file=read_unit(path,case,target,sha_by_target)
                    dest=case_dir/(meta['input_kind']+'-'+meta['weights']+'.json')
                    assert not dest.exists()
                    arms={}
                    with np.load(file,allow_pickle=False) as arrays:
                        for key in ('G0','G1'):
                            cert=meta['certificates'].get(key)
                            if cert is None:
                                continue
                            if cert['state']!='COMPLETE':
                                arms[key]=dict(state=cert['state'])
                                continue
                            pred=arrays[key][[cert['z'].index(z) for z in case['core_z']]]
                            score=metrics(gt,pred,support,case,target,cat['p10'],gt_metrics,raw,rails,template)
                            external=measure_reference(pred,support,case['geometry'],orig['raw_archive_row']['pitch'][::-1],cat['p10'],target)
                            assert external['N_P10']==score['N_pred_P10'] and isclose(external['V_P10_um3'],score['V_um3'],rel_tol=2e-10)
                            arms[key]=dict(state='COMPLETE',**score)
                        if 'G1' in arrays and 'G0' in arrays:
                            assert meta['certificates']['G1']['XY_sha256']==meta['certificates']['G0']['XY_sha256']
                            zz0,zz1=arrays['G0'],arrays['G1']
                            assert np.array_equal(zz0>0,zz1>0)
                            inds=[meta['certificates']['G0']['z'].index(z) for z in case['core_z']]
                            a=zz0[inds];b=zz1[inds]
                            v=volume_metrics(a,b,support,case['spacing'])
                            core0=arms['G0'];core1=arms['G1']
                            orig_a=morphology(a,case,rectangular(a,case,target,cat['p10'])['IDs'],template,case['animal'])
                            orig_b=morphology(b,case,rectangular(b,case,target,cat['p10'])['IDs'],template,case['animal'])
                            v0=measurement(a,raw,rails,case['spacing']);v1=measurement(b,raw,rails,case['spacing'])
                            pp=[]
                            for m in v['metrics']['AP50']['matches']:
                                i,j=m['GT_id'],m['prediction_id']
                                x,y=orig_a.get(i),orig_b.get(j)
                                pp.append(dict(G0_id=i,G1_id=j,IoU=m['IoU'],delta_volume_um3=v1[j]['V_um3']-v0[i]['V_um3'],
                                    delta_mean_RAW_ADU=v1[j]['raw_mean_ADU']-v0[i]['raw_mean_ADU'],
                                    G0_shape=x,G1_shape=y))
                            arms['G0_vs_G1']=dict(AP50_agreement=v['metrics']['AP50']['value'],N_split_G0=v['topology']['N_split_GT'],
                                N_merge_G1=v['topology']['N_merge_pred'],N_P10_G0=core0['N_pred_P10'],N_P10_G1=core1['N_pred_P10'],
                                voxels_foreground_saved=True,pairs=pp,events=v['topology']['events'])
                        if 'Z9' in arrays and 'Z18' in arrays:
                            arms['Z9_vs_Z18']=zcompare(arrays['Z9'],arrays['Z18'],meta['certificates']['Z18']['z'],
                                case,target,cat['p10'],raw,rails,template)
                    atomic_json(dest,dict(case=case['id'],target=target,animal=case['animal'],arm=meta['input_kind'],weights=meta['weights'],
                        weights_sha256=meta['weights_sha256'],GT_sha256=orig['GT']['GT_sha256'],
                        input_sha256=meta['artifact_sha256'],assembly_sha256=file_hash(path),archive_sha256=meta['archive_sha'],
                        field_normalization=meta['normalization'],scores=arms))
                    n+=1
                    print(case['id'],target,meta['input_kind'],meta['weights'],arms['G0']['AP50'],flush=True)
    print('new volumes',n,flush=True)

if __name__=='__main__':
    evaluate()
