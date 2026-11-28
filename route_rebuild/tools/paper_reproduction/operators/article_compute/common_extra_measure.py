"""Extra-field adapter; geometry/RAW/background helpers remain canonical common_biology functions."""
import gzip
import os
from pathlib import Path
import numpy as np
from czi_route import analysis_domains as domains,measurement_guard
from czi_route.analysis_geometry import measure
from czi_route.analysis_native import measure_stream
from czi_route.core import TARGETS,atomic_json,file_hash,RouteError
from czi_route.remote_contracts import digest
from intake import SOURCE,read,checked
from common_biology import native_for,volumes,anchor,summarize,boundary

def field(run,plan,selected,files,*,output_root=None,units_root=None,model_set='COMMON_BASE',require_plan_id=True):
    first=selected[TARGETS[0]];animal=first['animal'];scene=first['scene'];grid=first['catalog']['grid'];boundary(run)
    assert all(r['catalog']['grid']==grid and r['catalog']['source_sha']==first['catalog']['source_sha'] and r['catalog']['selector']==first['catalog']['selector'] for r in selected.values())
    folder=(Path(output_root) if output_root is not None else run/'common/biology')/animal;folder.mkdir(parents=True,exist_ok=True);out=folder/(scene+'.json.gz');receipt=out.with_suffix('.receipt.json')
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
        history=(Path(output_root).parent if output_root is not None else run/'common')/'history/biology-with-missing-raw';history.mkdir(parents=True,exist_ok=True)
        __import__('shutil').copy2(out,history/(previous['sha256']+'.json.gz'))
        __import__('shutil').copy2(receipt,history/(previous['sha256']+'.receipt.json'))
    labels={};results={};stats={}
    for t,r in selected.items():
        root=(Path(units_root) if units_root is not None else run/'common/units')/r['key'];results[t]=read(root/'result.json')
        if require_plan_id:assert results[t]['plan_id']==plan['id']
        with np.load(checked(root/'masks.npz',results[t].get('masks_sha256') or results[t]['mask_sha256']),allow_pickle=False) as a:labels[t]=a['labels3D']
        stats[t]=read(checked(root/'logit-statistics.json',results[t]['logit_statistics_sha256']))
    support=np.ones(labels[TARGETS[0]].shape,bool);whole=domains.core_domain(grid,support.shape)
    guard=read(run/'common-profile-verified.json');assert guard['id']==plan['guard_id']
    frames={t:measurement_guard.evaluate([],support,grid,t,guard,native_pitch_zyx=r['catalog']['native_pitch'],
        coordinate_error_xyz_um=r['catalog']['uncertainty'])['frame'] for t,r in selected.items()};inner=domains.intersect(list(frames.values()))
    union=np.logical_or.reduce([a>0 for a in labels.values()])
    record=dict(schema='compass.article-local-field/1',model_set=model_set,animal=animal,scene=scene,
        source_sha256=first['catalog']['source_sha'],source_file=Path(first['catalog']['image_path']).name,
        selectors=first['catalog']['selector'],grid=grid,guard=plan['guard_id'],frames=dict(whole=whole,inner=inner,channel=frames),
        tissue_reason='NO_COMMON_TISSUE_PROFILE_REGISTERED',channels={},overlaps={},scientific_qualification=False)
    for t,r in selected.items():
        boundary(run);masks=labels[t];rows,geometry=measure(masks,support,grid)
        native,rawproof=natives[t]
        actual=results[t];weights=actual['weights_sha256'];method=actual.get('method') or actual['assembly']['method'];mode=actual.get('mode','BASE')
        unit=dict(target=t,native=native,method=method,mode=mode,route='SLICE_2D_STITCH_ANISOTROPIC',grid=grid,key=r['key'])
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
        record['channels'][t]=dict(objects=obs,volumes=vs,tissue=None,raw=raw,weights=weights,method=method,mode=mode,
            labels=results[t].get('masks_sha256') or results[t]['mask_sha256'],unit=r['key'],native_verification=rawproof,logit_statistics=stats[t].get('id'),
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
