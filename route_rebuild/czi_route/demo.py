"""Artificial, reproducible UI exercise; never admitted as biological data."""
from pathlib import Path

import numpy as np

from .core import RouteError, TARGETS, identity
from .geometry import physical_grid
from .project import Project
from .rating import calculate_component_package
from .sampling import assign_six


def build_demo(path: Path):
    if (path / 'project.sqlite3').exists():
        raise RouteError('DEMO_ALREADY_EXISTS', 'Выберите новую папку для демонстрации.')
    rng = np.random.default_rng(21828)
    z_values = list(range(2, 11))
    candidates, records = [], []
    yy, xx = np.mgrid[:512, :512]
    with Project(path, 'ДЕМОНСТРАЦИЯ · искусственные изображения') as project:
        project.set_setting('data_kind', 'SYNTHETIC_DEMONSTRATION')
        project.set_setting('biological_n_meaning', 'DEMONSTRATION_ONLY_NO_BIOLOGICAL_CLAIM')
        for i in range(6):
            scene_id = f'DEMO_S{i:03d}'
            digest = identity({'synthetic_source': i})
            scene = {'id':scene_id,'scene_key':scene_id,'file_id':f'DEMO_{i}', 'source_sha256':digest,
                'name':f'Искусственная сцена {i+1}', 'file_name':f'DEMO_{i+1}_63x.czi (искусственно)',
                'shape_yx':[512,512], 'source_z':z_values, 'selectors':{'S':0},
                'spacing_xyz_um':[.2,.2,2.5], 'channel_map':dict(zip(TARGETS,range(3))),
                'focus_positions':{},'coverage':{},'errors':[{'code':'SYNTHETIC_DEMONSTRATION'}],
                'state':'SYNTHETIC_DEMONSTRATION','biological_n_increment':0}
            project.put('scene',scene_id,scene)
            arrays = {}
            for ti,target in enumerate(TARGETS):
                images, labels = [], []
                for z in range(9):
                    label = np.zeros((512,512),np.uint32)
                    image = rng.normal(300,16,(512,512)).astype(np.float32)
                    for oid,(cy,cx,radius) in enumerate([(150+i*6,160+ti*8,34),(310-ti*7,300+i*4,27),(245,390,19)],1):
                        mask=(yy-cy)**2+(xx-cx)**2 <= (radius+2*np.sin(z))**2
                        label[mask]=oid
                        image += (1100+ti*500)*np.exp(-((yy-cy)**2+(xx-cx)**2)/(2*radius**2))
                    images.append(image);labels.append(label)
                working=np.stack(images)
                arrays['W_'+target]=working
                arrays['V_'+target]=((working-working.min())/(working.max()-working.min())).astype(np.float32)
                arrays['labels_'+target]=np.stack(labels)
                records.append({'scene_key':scene_id,'source_sha256':digest,'target':target,'profile_id':'SYNTHETIC',
                    'model_sha256':'SYNTHETIC_NO_MODEL','candidate_hash':identity(labels[0].tolist()),
                    'probe_profile_hash':'SYNTHETIC_NO_PROBES','expected_z':z_values,'core_source_z':z_values,
                    'admission':'SYNTHETIC_DEMONSTRATION','planes':[{'source_z':z,'roster_complete':True,
                    'objects':[{'id':1,'S':.3+i*.1,'B':.2+i*.1,'C':.3+i*.08,'D':.9}]} for z in z_values]})
            manifest={'source_sha256':digest,'source_z':z_values,'spacing_z_um':2.5,
                'geometry':physical_grid((512,512),(.2,.2)), 'data_kind':'SYNTHETIC_DEMONSTRATION',
                'scientific_qualification':False,'method':'SYNTHETIC_EXERCISE_NOT_P05'}
            artifact=project.save_arrays(arrays,manifest)
            project.put('prepared',scene_id,{'scene_key':scene_id,'manifest':manifest,'artifact':artifact})
            candidates.append({'scene_key':scene_id,'source_sha256':digest,'core_source_z':z_values,
                               'H':{t:20+i*12+ti for ti,t in enumerate(TARGETS)}})
        package={'schema':'czi-route.components/1','scenes':records}
        project.put('rating','current',calculate_component_package(package))
        sample=assign_six(candidates)
        sample.update(frozen=True,freeze_id=identity(sample),policy={'mode':'SYNTHETIC_DEMONSTRATION'},
                      data_kind='SYNTHETIC_DEMONSTRATION',scientific_qualification=False)
        project.put('sample','current',sample)
        project.set_setting('last_scene','DEMO_S000')
        for chosen in sample['selected']:
            scene=project.get('scene',chosen['scene_key']);prepared=project.get('prepared',scene['id'])
            for target in TARGETS:
                task_id=identity({'demo':scene['id'],'target':target})
                project.put('annotation_task',task_id,{'id':task_id,'scene_key':scene['id'],
                    'name':scene['name']+' · '+target,'role':'DEMO_'+chosen['role'], 'target':target,
                    'source_z':z_values,'sample_id':sample['freeze_id'],'source_sha256':scene['source_sha256'],
                    'prepared':prepared,'data_kind':'SYNTHETIC_DEMONSTRATION'})
