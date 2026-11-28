"""Typed bridges from the existing XY route; annotation and masks stay immutable."""
from pathlib import Path
import numpy as np
from .core import file_hash,atomic_json
from .remote_contracts import read_json,require,new_id
from . import xy_volume_input as I,xy_volume_workflow as W,xy_volume_profiles as P,xy_volume_check as C

def prepare_check(run,destination,methods,*,profiles=None,targets=None,mode_variants=('FT','BASE'),authority_bundle=None,maximum_seconds=7200,method_map=None):
    from .xy_check import read_report
    run=Path(run);plan=read_json(run/'launch-plan.json');selected=plan['targets'] if targets is None else targets
    require(selected and len(set(selected))==len(selected) and set(selected)<=set(plan['targets']) and methods and set(methods)<=set(P.METHODS),'XV_SCOPE','Выберите непустой набор каналов и методов.')
    if (run/'check-report.json').exists():report=read_report(run/'check-report.json')
    else:
        from .xy_check import expected_sources
        report=dict(rows=[],base_rows=[],expected_sources=expected_sources(run,plan))
    if method_map is not None:require(set(method_map)==set(selected) and set(method_map.values())<=set(methods),'XV_AUTO_SCOPE','Нужен один выбранный метод каждого канала.')
    destination=Path(destination);staging=destination.parent/(destination.name+'-inputs');staging.mkdir(parents=True,exist_ok=False);entries=[]
    rows={};authorities={}
    if authority_bundle and plan['environment_kind']=='REAL':
        ip=run/'inputs/check/input.json'
        if not ip.exists():ip=Path(plan['check_input'])
        if ip.is_file():authorities=C.audit_authorities(ip,authority_bundle,allow_unreviewed=True)
    for variant in mode_variants:
        for row in report['rows'] if variant=='FT' else report.get('base_rows',[]):rows[(variant,row['scene_id'],row['target'])]=row
    for variant in mode_variants:
        for scene in report['expected_sources']:
            for target in selected:
                row=rows.get((variant,scene,target));neutral=gt=None;blockers=[];mode=plan['mode'] if variant=='FT' else 'BASE'
                if row:
                    neutral=I.export_check(run,row,staging/(variant+'-'+scene+'-'+target))
                    value=read_json(neutral)
                    # Legacy BASE rows were written with the training mode in their card.
                    # A neutral producer records actual weights/mode explicitly.
                    if variant=='BASE' and value['provenance']['mode']!='BASE':
                        value['provenance']['mode']='BASE';atomic_json(neutral,value);atomic_json(neutral.parent/'commit.json',dict(schema='compass.xy-volume-input-commit/1',sha256=file_hash(neutral)))
                    if plan['environment_kind']=='SYNTHETIC':
                        from .xy_backend import SyntheticBackend
                        _,truth,support=SyntheticBackend.phantom(scene,target)
                        gt=C.write_reference(staging/('GT-'+variant+'-'+scene+'-'+target),truth,support,value['grid'],project=plan['project_id'],scene=scene,target=target,role='CHECK',environment='SYNTHETIC',authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256=__import__('czi_route.remote_contracts',fromlist=['digest']).digest(dict(phantom=scene))))
                    else:
                        source=run/'inputs/check/input.json'
                        if not source.is_file():source=Path(plan['check_input'])
                        selected_source=next(s for s in read_json(source)['sources'] if s['scene_key']==scene)
                        try:gt=C.from_frozen(source,scene,target,staging/('GT-'+variant+'-'+scene+'-'+target),plan['project_id'],declaration=authorities.get(selected_source['targets'][target]['task']['id']))
                        except Exception as e:
                            if getattr(e,'code','') not in ('GT_3D_ID_SCOPE_UNCONFIRMED','XV_GT_REVIEW'):raise
                            # GT blocking belongs to evaluation, not assembly.
                for method in ([method_map[target]] if method_map is not None else methods):
                    pr=(profiles or {}).get((target,method));why=list(blockers)
                    if pr and plan['environment_kind']=='REAL':
                        try:
                            C.profile_current(pr,authority_bundle)
                            require(pr['environment_kind']=='REAL' and pr['calibration']['project_id']==plan['project_id'] and pr['calibration']['target']==target,'BLOCKED_ASSEMBLY_PROFILE','Профиль относится к другому проекту/каналу или SYN данным.')
                        except Exception as e:
                            if not hasattr(e,'code'):raise
                            why.append(e.code);pr=None
                    if pr is None and neutral and plan['environment_kind']=='SYNTHETIC':pr=P.profile(method,read_json(neutral)['grid']['spacing_zyx_um'])
                    entries.append(dict(scene_id=scene,target=target,mode=mode,method=method,input=str(neutral) if neutral else None,GT=str(gt) if gt else None,profile=pr,blockers=why))
    root=W.create(destination,entries,project_id=plan['project_id'],environment=plan['environment_kind'],maximum_seconds=maximum_seconds)
    # Small model evidence is portable; large unique weights stay in their model set.
    import shutil
    evidence={}
    for target in selected:
        for name in ('model_manifest.json','plan.json','selection.json','training-report.json'):
            p=run/'targets'/target/name
            if p.is_file():
                n='model-evidence/'+target+'/'+name;dest=root/n;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest);evidence[n]=file_hash(dest)
    W.attach_model_origin(root,dict(schema='compass.xy-volume-model-origin/1',files=evidence,BASE_weights_sha256=__import__('czi_route.core',fromlist=['MODEL_SHA256']).MODEL_SHA256,large_weights_copied=False))
    return root

def load_profiles(folder):
    out={}
    for p in Path(folder).rglob('profile.json'):
        v=read_json(p)
        if v.get('schema')!='compass.xy-volume-profile/1':continue
        P.validate(v);c=v.get('calibration')
        if c:out[(c['target'],v['method'])]=v
    return out

def train_inputs(run,folder,*,python=None,authority_bundle=None,selected=None,boundary=lambda:None,progress=lambda **kw:None):
    """Uses GT-free BASE predictions on two frozen TRAIN; never runs training."""
    run=Path(run);plan=read_json(run/'launch-plan.json');folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);
    selected=plan['targets'] if selected is None else selected
    require(selected and set(selected)<=set(plan['targets']),'XV_SCOPE','Выберите непустой набор каналов и методов.')
    if plan['environment_kind']=='REAL':
        from .xy_volume_project import train_references
        groups=train_references(run,folder/'references',authority_bundle=authority_bundle,selected=selected,boundary=boundary,progress=progress)
    else:
        from .xy_backend import SyntheticBackend
        groups={}
        for target in selected:
            rows=[]
            for scene in ('SYNTH_XY_A','SYNTH_XY_B'):
                image,truth,support=SyntheticBackend.phantom(scene,target);g=I.grid(list(truth.shape),list(range(9)),(2,1,1));base=truth.copy()
                p=folder/'references'/target/scene/'XY/input.json'
                if not p.exists():p=I.write(p.parent,base,image,support,project=plan['project_id'],scene=scene,target=target,role='TRAIN',geometry=g,environment='SYNTHETIC',provenance=dict(weights_sha256='a'*64,model_input_sha256=I.image_hash(image),inference_profile_sha256='c'*64,preparation_sha256='d'*64,model_runtime=I.declared_runtime(),mode='BASE',support_origin='ANALYTICAL_FULL_RECTANGLE'))
                gt=p.parent.parent/'GT/reference.json'
                if not gt.exists():gt=C.write_reference(gt.parent,truth,support,g,project=plan['project_id'],scene=scene,target=target,role='TRAIN',environment='SYNTHETIC',authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256='e'*64))
                rows.append((p,gt))
            groups[target]=rows
    return groups

def calibrate_project(run,folder,methods,*,python=None,authority_bundle=None,selected=None,boundary=lambda:None,progress=lambda **kw:None):
    require(methods and set(methods)<=set(P.METHODS),'XV_SCOPE','Выберите методы сборки.')
    folder=Path(folder);results={};groups=train_inputs(run,folder,python=python,authority_bundle=authority_bundle,selected=selected,boundary=boundary,progress=progress)
    for target,rows in groups.items():
        for method in methods:
            pr=C.calibrate([r[0] for r in rows],[r[1] for r in rows],method,folder/target/method,python=python,boundary=boundary,progress=progress);results[(target,method)]=pr
    return results
