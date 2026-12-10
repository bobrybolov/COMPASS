"""Deterministic acquired-grid phantom roster; no real images or GT."""
from pathlib import Path
import numpy as np
from czi_route import xy_volume_input as I,xy_volume_profiles as P,xy_volume_workflow as W
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest


def create(root,*,scenes=2,resolved=None,xy=32,project='ZP_PHANTOM'):
    root=Path(root);entries=[];sources=[];count=scenes*len(TARGETS);resolved=count if resolved is None else resolved
    for scene in range(scenes):
        for ci,target in enumerate(TARGETS):
            i=scene*3+ci;method='G1' if ci==1 else 'G0';depth=(11,13,15)[scene%3]
            entry=dict(scene_id='SCENE_'+str(scene),target=target,mode='BASE',method=method,profile=P.profile(method,[2.5,.5,.5]))
            entries.append(entry)
            if i>=resolved:continue
            labels=np.zeros((depth,xy,xy),np.uint32);kind=(scene+ci)%3
            step=6 if kind==2 else xy
            if kind:
                n=0
                for y in range(3,xy-3,step):
                    for x in range(3,xy-3,step):labels[:,y:y+2,x:x+2]=4000000001+n;n+=1
            rng=np.random.default_rng(31000+i);image=rng.integers(0,256,labels.shape).astype(np.float32)/255
            input_path=I.write(root/'neutral'/str(i),labels,image,np.ones(labels.shape,np.uint8),project=project,scene=entry['scene_id'],target=target,role='PROJECT',environment='SYNTHETIC',
                geometry=I.grid(list(labels.shape),list(range(40,40+depth)),[2.5,.5,.5],list(range((depth-9)//2,(depth-9)//2+9))),
                provenance=dict(weights_sha256=digest(['SYNTHETIC',target]),model_input_sha256=I.image_hash(image),inference_profile_sha256='b'*64,preparation_sha256='c'*64,model_runtime=I.declared_runtime(),mode='BASE',support_origin='ANALYTICAL_FULL_RECTANGLE'))
            sources.append(input_path)
    work=W.create(root/'workflow',entries,project_id=project,environment='SYNTHETIC',scope='PROJECT',maximum_seconds=3600)
    roster=dict(schema='compass.xy-volume-prediction-roster/1',input_contract='SYNTHETIC_FROZEN_ALREADY_PREDICTED',project_id=project,rows=[])
    atomic_json(work/'prediction-roster.json',roster);atomic_json(work/'prediction-roster-commit.json',dict(sha256=file_hash(work/'prediction-roster.json')))
    for row,path in zip(read_json(work/'plan.json')['units'],sources):
        import shutil
        name='inputs/'+file_hash(path);shutil.copytree(path.parent,work/name)
        value=dict(schema='compass.xy-volume-input-resolution/1',original_row_sha256=digest(row),prediction_roster_sha256=file_hash(work/'prediction-roster.json'),input=name+'/input.json',input_sha256=file_hash(path))
        atomic_json(work/'resolutions'/(row['key']+'.json'),value)
    W.publish(work);return work
