"""Measure new common BASE/G0 masks with the existing native RAW/background contracts.

The output adds model_set=COMMON_BASE to the article-local-field/1 schema. Unknown
RAW and optional QC are explicit; geometric and raw measurements are separate.
"""
from study_inputs import study_value
import argparse
from collections import defaultdict
import gzip
import os
from pathlib import Path
import time
import numpy as np
from czi_route import analysis_domains as domains,measurement_guard
from czi_route.analysis_geometry import measure
from czi_route.analysis_native import measure_stream
from czi_route.analysis_dataset_units import _provenance
from czi_route.analysis_object_risk import evidence
from czi_route.analysis_xy_qc import raw_contrast
from czi_route.czi import source_identity
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash,RouteError
from czi_route.remote_contracts import digest
from czi_route.server import qualification
from intake import SOURCE,read,checked
from common_run import boundary

VERIFIED={}
RULES=('GEOMETRY_FRAGMENTED','LOW_AXIAL_SUPPORT','LOW_CONTRAST','LOW_MARGIN')


def raw_candidates(run):
    paths=list(Path(study_value('common_biology.l31c20')).glob('*/raw/*.czi'))
    paths+=list((run/'extra-czi').glob('*.czi'))
    paths+=list((run/'extra-czi').glob('*/*.czi'))
    paths+=list((run/'raw-eight-week').glob('*.czi'))
    paths+= [p for p in (run/'eight-week-raw').glob('*') if p.is_file()]
    paths+=list(Path(study_value('common_biology.l36c21')).glob('*/*.czi'))
    byname=defaultdict(list)
    for p in paths:
        byname[p.name].append(p)
        if len(p.stem)==study_value('common_biology.l40c24'):byname[p.stem].append(p)
    return byname


def native_for(c,files):
    candidates=[Path(c['image_path']),*files.get(Path(c['image_path']).name,[]),*files.get(c['source_sha'],[])]
    for path in candidates:
        if not path.is_file():continue
        ident=source_identity(path);key=str(path),digest(ident)
        if key not in VERIFIED:VERIFIED[key]=file_hash(path)
        if VERIFIED[key]!=c['source_sha']:continue
        b=dict(path=str(path),sha256=c['source_sha'],bytes=ident['size_bytes'])
        return dict(kind='ORIGINAL_CZI',role='NATIVE_RAW',transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',
            registration=c['registration'],axes='ZYX',coordinate_convention=c['grid']['coordinate_convention'],
            file=b,file_record=dict(path=str(path),id=digest(b),identity=ident,mosaic=False),scene=c['capture'],
            source_z=c['capture']['source_z'],origin_xyz_um=c['grid']['origin_xyz_um'],spacing_zyx_um=c['native_pitch'],
            coordinate_error_xyz_um=c['uncertainty'],target=c['target'],unit='ADU'),dict(state='VERIFIED_EXACT_SHA_NATIVE_CZI',file=b,identity=ident)
    return None,dict(state='MISSING',reason='EXACT_SOURCE_CZI_NOT_AVAILABLE',sha256=c['source_sha'],filename=Path(c['image_path']).name)


def volumes(labels,support,grid,frames):
    result={};vv=float(np.prod(grid['spacing_zyx_um']))
    for name,box in frames.items():
        w=domains.weights(grid,labels.shape,box)*support;fg=(labels>0)&(w>0)
        ids,idx=np.unique(labels[fg],return_inverse=True);sums=np.bincount(idx,weights=w[fg])*vv
        result[name]=dict(volume_um3=float(w.sum()*vv),mask_um3={int(k):float(v) for k,v in zip(ids,sums)})
    return result


def anchor(point,grid,shape,support):
    x,y,z=np.floor((np.asarray(point)-grid['origin_xyz_um'])/np.asarray(grid['spacing_zyx_um'])[::-1]).astype(int)
    if z not in grid['core_source_z'] or not (0<=x<shape[2] and 0<=y<shape[1]):return None
    i=grid['context_source_z'].index(z),y,x
    return i if support[i] else None


def summarize(row,result,unit,stats):
    f=row['fluorescence'];bg=f.get('background') or {};context=f.get('context') or {};valid=bg.get('state')=='OBSERVED'
    contrast,reason=raw_contrast(row);stat=stats.get('objects',{}).get(str(row['id']))
    complete=row['observed_complete'];cpknown=stat is not None and complete
    row['QC']=dict(state='UNKNOWN',contrast=contrast,raw_reason=reason,cp_reason=None if cpknown else 'OBJECT_CENSORED' if not complete else stats.get('reason','LOGITS_UNAVAILABLE'),
        diagnostics_id=stats.get('id') if cpknown else None,
        logit_minus_threshold_median=stat.get('logit_minus_threshold_median') if cpknown else None,
        cp_fg_support=stat.get('cp_fg_support') if cpknown else None,
        original_YX_flow_error=None,flow_reason='OPTIONAL_FLOW_ERROR_NOT_SAVED')
    row.update(_provenance(unit,result,row,{}))
    rules={r['feature_id']:r['state'] for r in evidence(row) if r['feature_id'] in RULES}
    q=context.get('q_raw_J_over_V');geometry=row['context'];core=f.get('core') or {}
    return dict(id=row['id'],key=row['object_key'],point=geometry['anchor_xyz_um'],complete=complete,z=geometry['occupied_source_z'],
        rules=rules,original_background=(bg.get('reason') or bg.get('state')),background=bg,q_raw=q,
        q_net=q-bg['median'] if valid and q is not None else None,digital_endpoint_fraction=context.get('digital_endpoint_fraction'),
        contrast=contrast,volume_um3=geometry['volume_um3'],axis_ratio_L1_L2=geometry['axis_ratio_L1_L2'],
        axis_ratio_L2_L3=geometry['axis_ratio_L2_L3'],bbox_extent=geometry['bbox_extent'],sphericity=(row.get('surface') or {}).get('sphericity'),
        core_raw={k:core.get(k) for k in ('V_um3','J_raw','q_raw_J_over_V')},
        P16=row['P16'],P16_reason=row['P16_reason'],logit_evidence=row['QC'])


def field(run,plan,selected,files):
    first=selected[TARGETS[0]];animal=first['animal'];scene=first['scene'];grid=first['catalog']['grid'];boundary(run)
    assert all(r['catalog']['grid']==grid and r['catalog']['source_sha']==first['catalog']['source_sha'] and r['catalog']['selector']==first['catalog']['selector'] for r in selected.values())
    folder=run/'common/biology'/animal;folder.mkdir(parents=True,exist_ok=True);out=folder/(scene+'.json.gz');receipt=out.with_suffix('.receipt.json')
    if receipt.exists():
        previous=read(receipt)
        if all(previous['binding'].get('native_available',{}).values()):
            assert previous['binding']['plan']==plan['id'] and previous['binding']['program']==file_hash(Path(__file__))
            checked(out,previous['sha256']);return previous
    natives={t:native_for(r['catalog'],files) for t,r in selected.items()}
    binding=dict(plan=plan['id'],source=SOURCE,program=file_hash(Path(__file__)),guard=plan['guard_id'],units={t:r['key'] for t,r in selected.items()},native_available={t:n is not None for t,(n,_) in natives.items()})
    if receipt.exists():
        previous=read(receipt);checked(out,previous['sha256'])
        if previous['binding']==binding:return previous
        old=dict(previous['binding']);new=dict(binding);old.pop('native_available');new.pop('native_available');assert old==new
        assert all(not known or binding['native_available'][t] for t,known in previous['binding']['native_available'].items())
        history=run/'common/history/biology-with-missing-raw';history.mkdir(parents=True,exist_ok=True)
        __import__('shutil').copy2(out,history/(previous['sha256']+'.json.gz'))
        __import__('shutil').copy2(receipt,history/(previous['sha256']+'.receipt.json'))
    labels={};results={};stats={}
    for t,r in selected.items():
        root=run/'common/units'/r['key'];results[t]=read(root/'result.json');assert results[t]['plan_id']==plan['id']
        with np.load(checked(root/'masks.npz',results[t]['masks_sha256']),allow_pickle=False) as a:labels[t]=a['labels3D']
        stats[t]=read(checked(root/'logit-statistics.json',results[t]['logit_statistics_sha256']))
    support=np.ones(labels[TARGETS[0]].shape,bool);whole=domains.core_domain(grid,support.shape)
    guard=read(run/'common-profile-verified.json');assert guard['id']==plan['guard_id']
    frames={t:measurement_guard.evaluate([],support,grid,t,guard,native_pitch_zyx=r['catalog']['native_pitch'],
        coordinate_error_xyz_um=r['catalog']['uncertainty'])['frame'] for t,r in selected.items()};inner=domains.intersect(list(frames.values()))
    union=np.logical_or.reduce([a>0 for a in labels.values()])
    record=dict(schema='compass.article-local-field/1',model_set='COMMON_BASE',animal=animal,scene=scene,
        source_sha256=first['catalog']['source_sha'],source_file=Path(first['catalog']['image_path']).name,
        selectors=first['catalog']['selector'],grid=grid,guard=plan['guard_id'],frames=dict(whole=whole,inner=inner,channel=frames),
        tissue_reason='NO_COMMON_TISSUE_PROFILE_REGISTERED',channels={},overlaps={},scientific_qualification=False)
    for t,r in selected.items():
        boundary(run);masks=labels[t];rows,geometry=measure(masks,support,grid)
        native,rawproof=natives[t]
        unit=dict(target=t,native=native,method='G0',mode='BASE',route='SLICE_2D_STITCH_ANISOTROPIC',grid=grid,key=r['key'])
        measurement_guard.evaluate(rows,support,grid,t,guard,native_pitch_zyx=r['catalog']['native_pitch'],coordinate_error_xyz_um=r['catalog']['uncertainty'])
        for row in rows:row.update(object_key=digest(dict(unit=r['key'],id=row['id'])),target=t)
        try:raw=measure_stream(masks,support,grid,rows,native,all_masks=union,boundary=lambda:boundary(run))
        except (RouteError,OSError) as error:
            raw=measure_stream(masks,support,grid,rows,None);raw.update(state='MISSING',reason=getattr(error,'code',type(error).__name__))
        obs=[]
        for row in rows:
            obj=summarize(row,dict(QC={}),unit,stats[t]);i=anchor(obj['point'],grid,masks.shape,support)
            obj.update(core=i is not None,inner=bool(i is not None and measurement_guard.point_inside(obj['point'],inner)),tissue=None,
                at_anchor={d:int(a[i]) for d,a in labels.items()} if i is not None else {})
            obs.append(obj)
        vs=volumes(masks,support,grid,dict(whole=whole,inner=inner))
        assert np.isclose(sum(vs['whole']['mask_um3'].values()),sum(row['core']['volume_um3'] for row in rows))
        record['channels'][t]=dict(objects=obs,volumes=vs,tissue=None,raw=raw,weights=MODEL_SHA256,method='G0',mode='BASE',
            labels=results[t]['masks_sha256'],unit=r['key'],native_verification=rawproof,logit_statistics=stats[t].get('id'),
            logit_state=stats[t]['state'],logit_reason=stats[t].get('reason'))
    for n,a in enumerate(TARGETS):
        for b in TARGETS[n+1:]:
            counts={}
            for z in grid['core_source_z']:
                i=grid['context_source_z'].index(z);both=support[i]&(labels[a][i]>0)&(labels[b][i]>0)
                code=(labels[a][i][both].astype('uint64')<<np.uint64(32))|labels[b][i][both].astype('uint64')
                for packed,count in zip(*np.unique(code,return_counts=True)):
                    k=int(packed);counts[k]=counts.get(k,0)+int(count)
            record['overlaps'][a+'|'+b]=[[k>>32,k&0xffffffff,v] for k,v in sorted(counts.items())]
    temp=out.with_suffix('.part')
    with gzip.open(temp,'wt',encoding='utf-8',compresslevel=4) as stream:__import__('json').dump(record,stream,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    os.replace(temp,out);proof=dict(binding=binding,sha256=file_hash(out),animal=animal,scene=scene,
        counts={t:len(v['objects']) for t,v in record['channels'].items()},RAW={t:v['raw']['state'] for t,v in record['channels'].items()},
        native_missing_targets=[t for t,(native,_) in natives.items() if native is None])
    atomic_json(receipt,proof);print('COMMON_BIOLOGY_ACCEPTED',animal,scene,proof['RAW'],flush=True);return proof


def main(run,sample=None):
    assert qualification.code_identity()==SOURCE
    plan=read(run/'common/plan.json');assert file_hash(Path(__file__))==plan['operators'][Path(__file__).name]
    groups=defaultdict(dict)
    for row in plan['roster']:groups[row['animal'],row['scene']][row['target']]=row
    files=raw_candidates(run);count=0;pending_native=0
    for key,selected in groups.items():
        if not all((run/'common/units'/r['key']/'result.json').exists() for r in selected.values()):continue
        receipt=field(run,plan,selected,files);count+=1
        pending_native+=bool(receipt['native_missing_targets'])
        if sample and count>=sample:break
    atomic_json(run/'common/biology-progress.json',dict(state='COMPLETE' if count==study_value('common_biology.l178c83') and not pending_native else 'WAITING_NATIVE_RAW' if count==study_value('common_biology.l178c146') else 'PARTIAL',scenes=count,expected=study_value('common_biology.l178c187'),pending_native_scenes=pending_native,utc=time.time(),plan_id=plan['id']))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--sample',type=int)
    a=p.parse_args();main(a.run,a.sample)
