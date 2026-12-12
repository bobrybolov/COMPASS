"""Pure SYN fixtures for common-Z. No accepted research inputs or weights."""
from pathlib import Path
import numpy as np
from czi_route import experiment_manager as E,learning_data as D
from czi_route.project import Project
from czi_route.core import TARGETS,atomic_json
from czi_route.remote_contracts import digest


def member(root,n,*,targets=TARGETS,train=2,check=4,context=True,volume=True,size=20,project_everywhere=False):
    root=Path(root);path=root.parent/f'project-{n}'
    p=Project(path,title=f'SYN {n}')
    pid=p.meta('id')
    sample=dict(frozen=True,state='SELECTION_PLAN_READY',selected=[
        dict(scene_key=f'{role}_{i+1}',role=role,source_sha256=digest(dict(SYN=pid,scene=f'{role}_{i+1}')),core_source_z=list(range(2,11)))
        for role,count in [('TRAIN',train),('CHECK',check)] for i in range(count)])
    sample['freeze_id']=digest(sample);p.put('sample','current',sample)
    p.set_setting('data_kind','SYNTHETIC_DEMONSTRATION');p.close()
    E.add_project(root,path,f'n{n}',environment='SYNTHETIC')
    v=E.read(root);project=v['projects'][pid];rows=[]
    z,y,x=np.indices((13,size,size))
    full=np.zeros(z.shape,np.uint32)
    # Cylinder spanning acquired layers; distinct halo-only component.
    full[((x-size*.36)**2+(y-size*.36)**2<(size*.21)**2)&(z>=1)&(z<12)]=17
    full[((x-size*.76)**2+(y-size*.75)**2<(size*.14)**2)&(z>3)&(z<10)]=41
    full[((x-size*.75)**2+(y-size*.24)**2<(size*.14)**2)&(z==0)]=62
    core=full[2:11];image=(full>0).astype(np.float32)*.8
    support=np.ones(core.shape,np.uint8)
    for role,count in [('TRAIN',train),('CHECK',check),('PROJECT',2)]:
        for j in range(count):
            scene=f'{role}_{j+1}';native=digest(dict(SYN=pid,scene=scene))
            for t in targets:
                geometry=dict(source_z=list(range(2,11)),spacing_zyx_um=[1.,.5,.5])
                if context:geometry.update(context_source_z=list(range(13)),core_indices=list(range(2,11)))
                rows.append(D.write_source(root,project,scene,t,role,image[2:11],core if role!='PROJECT' else None,support,
                    geometry=geometry,native_identity=native,provenance=dict(fixture=True,model_input='PROCESSED_W',
                    volume_IDs_confirmed=volume,GT_grid='ACQUIRED_ZYX'),environment='SYNTHETIC',
                    context_image=image if context else None))
    if project_everywhere:
        # The complete SYN dataset contains the TRAIN/CHECK acquisitions too,
        # just as on a real project. Its PROJECT role carries W, never GT.
        for row in list(rows):
            if row['role']=='PROJECT':continue
            rows.append(D.write_source(root,project,row['scene_id'],row['target'],'PROJECT',image[2:11],None,support,
                geometry=row['geometry'],native_identity=row['native_identity'],
                provenance=dict(fixture=True,model_input='PROCESSED_W'),environment='SYNTHETIC',
                context_image=image if context else None))
    E.add_sources(root,rows)
    return pid


def create(root,n=4,*,targets=TARGETS,**kw):
    root=Path(root);E.create(root,'SYN common Z',expected_n=8,managed=True)
    return [member(root,i,targets=targets,**kw) for i in range(n)]


def synthetic_p10_training(path,pid,environment,*,boundary):
    """Independent TRAIN-only metadata for the prospective P10 test reference."""
    rows=[]
    refs=[]
    for target in TARGETS:
        for scene in ('TRAIN_1','TRAIN_2'):
            boundary()
            refs.append(dict(scene_id=scene,target=target,role='TRAIN',complete_objects=1,
                             reference_id=f'{pid}-{target}-{scene}'))
            rows.append(dict(target=target,scene_id=scene,role='TRAIN',observed_complete=True,
                             context={'dimensions_xyz_um':[.8,.8,2.]}))
    return dict(training_sources=refs),dict(state='READY',train_scenes=['TRAIN_1','TRAIN_2'],
        sample_id='synthetic:'+pid,project_id=pid,channels={},reason=None),rows
