"""Immutable XY cache. TRAIN preparation never enumerates or opens CHECK arrays."""
import copy
from pathlib import Path
import numpy as np
from .core import TARGETS, atomic_json, file_hash, identity
from .remote_contracts import read_json,require,digest
from .xy2d_protocol import recipe,protocol_hash,selected_targets

def phantom(seed):
    from scipy.ndimage import gaussian_filter
    rng=np.random.default_rng(seed);z,y,x=np.indices((9,32,32));labels=np.zeros(z.shape,np.uint32)
    for i,(cz,cy,cx) in enumerate([(3,9,10),(5,22,21)],1):
        labels[((z-cz)/2.5)**2+((y-cy)/4.5)**2+((x-cx)/4.5)**2<1]=i
    image=(.1+.8*gaussian_filter((labels>0).astype(np.float32),(.1,.3,.3))+rng.normal(0,.006,z.shape)).astype(np.float32)
    return image,labels,np.ones(labels.shape,np.uint8)

def prepare(root,input_path,targets,*,synthetic=False,progress=lambda **kw:None,boundary=lambda:None):
    from .full_route_data import save_npz
    root=Path(root);targets=selected_targets(targets);root.mkdir(parents=True,exist_ok=True)
    descriptor=root/'dataset.json'
    inputs=None
    if not synthetic:
        from .real_training_data import input_manifest
        from .adaptive_data import train_closure
        inputs=input_manifest(input_path,verify_files=False);train_closure(inputs)
    binding=dict(protocol_sha256=protocol_hash(),input_manifest_sha256=file_hash(Path(input_path)) if inputs else None,
                 targets=targets,environment_kind='SYNTHETIC' if synthetic else 'REAL')
    if descriptor.exists():
        result=read_json(descriptor);require(result['binding']==binding,'XY2D_DATA_CHANGED','Кэш относится к другим TRAIN/каналам.')
        return result
    result=dict(schema='compass.xy2d-dataset/1',binding=binding,sources=[],targets={t:[] for t in targets},
                volumes={t:{} for t in targets},CHECK_arrays_read=0,orientation='YX',sections_per_source=9)
    if synthetic:sources=[dict(scene_key='SYN_TRAIN_'+s,role='DEMO_TRAIN') for s in ('A','B')]
    else:sources=inputs['sources']
    for si,source in enumerate(sources):
        key=source['scene_key'];result['sources'].append(key)
        for ci,target in enumerate(targets):
            boundary()
            if synthetic:
                image,truth,support=phantom(101+si*11+TARGETS.index(target));zs=list(range(2,11));spacing=[2.,1.,1.];norm=dict(kind='SYNTHETIC_ALREADY_NORMALIZED')
            else:
                import tifffile,torch
                from cellpose import dynamics
                from .real_training_data import checked_file,snapshot_arrays
                from .training_plan import explicit_normalization
                from .flow_targets import CELLPOSE_DYNAMICS_SHA256
                require(file_hash(Path(dynamics.__file__))==CELLPOSE_DYNAMICS_SHA256,'FLOW_BACKEND_MISMATCH','Изменился закреплённый flow backend.')
                task=source['targets'][target]['task'];zs=task['source_Z'];spacing=task['spacing_zyx_um']
                prep=read_json(checked_file(Path(input_path).parent,source['preparation_manifest']));observed=prep['source_item']['observed_source_z_0based']
                context=tifffile.imread(checked_file(Path(input_path).parent,source['context_W']));channel=TARGETS.index(target)
                require(context.shape==(3,len(observed),512,512) and context.dtype==np.float32 and np.isfinite(context).all(),'XY2D_CONTEXT','Нужен конечный W-контекст.')
                nz=[z for z in observed if zs[0]-2<=z<=zs[-1]+2];raw=context[channel,[observed.index(z) for z in nz]]
                lo,hi=np.percentile(raw.astype(np.float64),[1,99.8],method='linear');normalized=explicit_normalization(raw,float(lo),float(hi),clip=True)
                image=normalized[[nz.index(z) for z in zs]];truth,support,reviewed,current=snapshot_arrays(Path(input_path).parent,source,target)
                norm=dict(P1=float(lo),P99_8=float(hi),context_source_z=nz,core_source_z=zs,actual_review_flags=reviewed.tolist(),
                          reference_class=inputs['input_class'],bounds_rule='CORE_PLUS_OBSERVED_HALO_2')
                del context,raw,normalized
            require(len(image)==9 and truth.shape==image.shape==support.shape and bool((support==1).all()),'XY2D_GRID','Нужны9 acquired XY и полная известная поддержка.')
            volume=root/'volumes'/(key+'-'+target+'.npz');save_npz(volume,dict(image=image,labels=truth,support=support))
            result['volumes'][target][key]=dict(file=str(volume.relative_to(root)),sha256=file_hash(volume),source_z=zs,spacing_zyx_um=spacing,normalization=norm)
            from .sections import component_labels
            for zi,z in enumerate(zs):
                boundary();local,mapping=component_labels(truth[zi])
                if synthetic:flow=np.zeros((2,*local.shape),np.float32)
                else:flow=dynamics.labels_to_flows([local.copy()],files=None,device=torch.device('cpu'),redo_flows=True,niter=None,return_flows=True)[0][2:].astype(np.float32)
                name=key+'-'+target+'-YX-'+str(z);path=root/'sections'/target/(name+'.npz')
                save_npz(path,dict(image=image[zi],labels=local,support=support[zi],flow=flow))
                result['targets'][target].append(dict(id=name,source=key,target=target,orientation='YX',source_z=z,
                    file=str(path.relative_to(root)),sha256=file_hash(path),mapping=mapping,negative=not bool(local.any())))
                progress(stage='PREPARE_XY_TRAIN',target=target,completed=len(result['targets'][target]),total=18)
    require(all(len(r)==18 for r in result['targets'].values()),'XY2D_EXPOSURE','Нужны18 XY на каждый канал.')
    if inputs:require(file_hash(Path(input_path))==binding['input_manifest_sha256'],'XY2D_DATA_CHANGED','Изменились TRAIN-входы.')
    atomic_json(descriptor,result);return result

def project_check(context,destination):
    """Freeze CHECK metadata only; the training payload never includes this file."""
    from .real_data import bundle
    records={(r['kind'],r['id']):r['value'] for r in context['snapshot']['records']}
    sample=records.get(('sample','current'),{});require(sample.get('frozen') and not sample.get('stale'),'XY2D_SAMPLE','Нужна frozen выборка.')
    expected={s['scene_key'] for s in sample['selected'] if s['role'] in ('CHECK','CHECK_DEVELOPMENT')}
    require(len(expected)==4,'XY2D_CHECK_ROSTER','Нужны те же четыре CHECK.')
    candidates=[]
    for (kind,_),value in records.items():
        if kind!='owner_data_bundle':continue
        root=Path(context['directory'])/value['path'];v=bundle(root/'bundle.json',verify=False)
        chosen=[s for s in v['sources'] if s['scene_key'] in expected]
        if len(chosen)==4:candidates.append((root,chosen))
    require(len(candidates)==1,'XY2D_CHECK_SOURCE','Нет единственного импортированного frozen набора CHECK.')
    root,sources=candidates[0];value=dict(schema='compass.xy2d-check-source/1',root=str(root.resolve()),sources=sources,
        project_id=context['snapshot']['project_id'],sample_id=sample.get('freeze_id'),biological_n=1,GT_arrays_read=0,
        frozen_before_training=True,GT_bias='PREPARED_MODEL_ASSISTED_REFERENCE_NOT_BLINDED_RAW_GT')
    atomic_json(destination,value);return Path(destination)
