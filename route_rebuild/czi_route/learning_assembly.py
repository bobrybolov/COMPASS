"""Explicit experiment authority around unchanged G0/G1/U0 numerical kernels."""
import copy
from pathlib import Path
import numpy as np
from .core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from .remote_contracts import digest,read_json,require
from . import experiment_manager as E

SCHEMA='compass.experiment-assembly/1'


def from_selected_set(experiment,path,project_ids,*,targets=None):
    from .xy_volume_selection import read_set
    from .xy_volume_profiles import validate
    path=Path(path);selected=read_set(path);v=E.read(experiment);profiles={};calibration=[]
    require(set(project_ids)<=set(v['projects']) and project_ids,'LEARNING_ASSEMBLY_SCOPE','Выберите проекты эксперимента.')
    targets=set(selected['selected']) if targets is None else set(targets)
    require(targets and targets<=set(selected['selected']),'LEARNING_ASSEMBLY_SCOPE','В комплекте отсутствует нужный канал.')
    for target,row in selected['selected'].items():
        if target not in targets:continue
        profile=validate(read_json(path.parent/row['profile_file']));profiles[target]=copy.deepcopy(profile)
        c=profile['calibration']
        if profile['environment_kind']=='REAL':
            require(c['project_id'] in v['projects'],'LEARNING_ASSEMBLY_CALIBRATION','Подключите проект исходной TRAIN-калибровки.')
            rows=[s for s in E.latest_sources(v) if s['project_id']==c['project_id'] and s['role']=='TRAIN' and s['target']==target and s['scene_id'] in c['sources']]
            require(len(rows)==2,'LEARNING_ASSEMBLY_CALIBRATION','Не найдены обе исходные TRAIN-редакции профиля.')
            from .learning_data import arrays,require_volume_reference
            from .xy_volume_input import grid,image_hash
            for source in rows:
                require_volume_reference(source);image,_,_=arrays(experiment,source)
                binding=next(b for b in c['source_bindings'] if b['scene_id']==source['scene_id'])
                require(binding['GT_snapshot_sha256']==source['provenance']['GT_sha256']
                        and binding['provenance']['preparation_sha256']==source['provenance']['preparation_sha256']
                        and binding['provenance']['model_input_sha256']==image_hash(image)
                        and binding['grid']==grid(list(image.shape),source['geometry']['source_z'],source['geometry']['spacing_zyx_um']),
                        'LEARNING_ASSEMBLY_STALE','Текущие W/GT/геометрия отличаются от TRAIN-подбора сборки.')
            calibration += [dict(id=s['id'],native_identity=s['native_identity'],target=target) for s in rows]
    value=dict(schema=SCHEMA,experiment_id=v['experiment_id'],allowed_project_ids=sorted(project_ids),profiles=profiles,
               calibration_sources=calibration,base_root_sha256=MODEL_SHA256,selection_sha256=file_hash(path),
               CHECK_selection=False,scientific_qualification=False)
    validate_authority(value)
    return value


def synthetic(experiment_id,project_ids,targets,spacing):
    from .xy_volume_profiles import profile
    return dict(schema=SCHEMA,experiment_id=experiment_id,allowed_project_ids=sorted(project_ids),
                profiles={t:profile('G0',spacing,environment='SYNTHETIC') for t in targets},calibration_sources=[],base_root_sha256=MODEL_SHA256,
                selection_sha256=None,CHECK_selection=False,scientific_qualification=False,scope='SYN_BASELINE_G0_NOT_TRAIN_OPTIMUM')


def validate_authority(value):
    from .xy_volume_profiles import validate
    require(value.get('schema')==SCHEMA and value['experiment_id'] and value['allowed_project_ids']
            and value['base_root_sha256']==MODEL_SHA256 and value['CHECK_selection'] is False and value['scientific_qualification'] is False,
            'LEARNING_ASSEMBLY_AUTHORITY','Неверный комплект сборки эксперимента.')
    for target,profile in value['profiles'].items():
        require(target in TARGETS,'LEARNING_ASSEMBLY_TARGET','Чужой канал сборки.');validate(profile)
    return value


def freshness(experiment,value):
    validate_authority(value);v=E.read(experiment);require(v['experiment_id']==value['experiment_id'],'LEARNING_ASSEMBLY_SCOPE','Другой эксперимент.')
    latest={(s['native_identity'],s['target']):s['id'] for s in E.latest_sources(v) if s['role']=='TRAIN'}
    for row in value['calibration_sources']:
        require(latest.get((row['native_identity'],row['target']))==row['id'],'LEARNING_ASSEMBLY_STALE','Изменилась TRAIN-калибровка сборки. Требуется новый выбор.')
    return True


def assemble(labels,image,support,source,authority,folder,*,python=None,boundary=lambda:None,progress=lambda **kw:None):
    """No GT path. Uses exactly one frozen method; profile/1 donor is unchanged."""
    from .xy_volume_input import grid
    from .xy_volume_profiles import validate
    from . import xy_volume_graph as G,xy_volume_runtime as R
    validate_authority(authority)
    require(source['project_id'] in authority['allowed_project_ids'] and source['target'] in authority['profiles'],
            'LEARNING_ASSEMBLY_SCOPE','Комплект не разрешён для этого проекта/канала.')
    profile=validate(authority['profiles'][source['target']]);require(profile['environment_kind']==source['environment'],
                'LEARNING_ASSEMBLY_ENVIRONMENT','SYN и REAL сборка раздельны.')
    spacing=source['geometry']['spacing_zyx_um']
    if profile['environment_kind']=='REAL':
        require(profile['calibration']['target']==source['target'] and profile['calibration']['spacing_zyx_um']==spacing,
                'LEARNING_ASSEMBLY_GRID','Физическая геометрия отличается от замороженного профиля.')
    require(labels.dtype==np.uint32 and labels.shape==image.shape and support.shape==labels.shape and labels.size<=128*1024**2,
            'LEARNING_ASSEMBLY_GRID','Неверный acquired XY input или превышен бюджет.')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);g=grid(list(labels.shape),source['geometry']['source_z'],spacing)
    facts=R.runtime(profile['method'],python);binding=dict(source_id=source['id'],authority_sha256=digest(authority),
              input_sha256=__import__('hashlib').sha256(labels.tobytes()).hexdigest(),runtime_sha256=digest(facts))
    if profile['environment_kind']=='REAL':require(facts==profile['calibration']['binding']['runtime'],
                'LEARNING_ASSEMBLY_RUNTIME','Среда отличается от замороженного TRAIN-подбора сборки.')
    if (folder/'binding.json').exists():require(read_json(folder/'binding.json')==binding,'LEARNING_ASSEMBLY_CHANGED','Изменился ввод/метод/runtime.')
    else:atomic_json(folder/'binding.json',binding)
    boundary();nodes,index=G.components(labels,g)
    require(len(nodes)<=100000,'LEARNING_ASSEMBLY_BUDGET','Слишком много узлов для этого CPU профиля.')
    edges=G.candidates(nodes,index,profile['parameters'],boundary) if profile['method']!='U0' else []
    if profile['method']=='U0':
        from .xy_volume_useg import execute
        result,sidecar=execute(labels,profile,folder/'sidecar',python,boundary,progress)
        diagnostics=R.delta_map(nodes,index,result);diagnostics['execution']=sidecar;state='COMPLETE'
    else:
        def cache(i,value):
            path=folder/'pieces'/(str(i)+'.json');commit=path.with_suffix('.commit')
            if value is None:
                if not commit.exists():return None
                require(read_json(commit)==dict(binding=binding,sha256=file_hash(path)),'LEARNING_ASSEMBLY_CHANGED','Изменён сохранённый solver certificate.');return read_json(path)
            atomic_json(path,value);atomic_json(commit,dict(binding=binding,sha256=file_hash(path)))
        solution=G.global_links(nodes,edges,profile['parameters'],boundary,progress,cache) if profile['method']=='G1' else G.pairwise(nodes,edges,profile['parameters'],boundary)
        result,mapping=G.assign(nodes,index,edges,solution);state=solution['state']
        diagnostics=dict(solution=solution,local_global_map=mapping,foreground_removed=0,foreground_added=0)
    atomic_json(folder/'authority.json',authority);atomic_json(folder/'diagnostics.json',diagnostics);atomic_json(folder/'runtime.json',facts)
    objects=R.objects(result,g);atomic_json(folder/'objects.json',objects)
    return result,dict(method=profile['method'],state=state,authority_sha256=digest(authority),runtime=facts,
                       object_count_core=sum(not r['halo_only'] for r in objects),objects=objects,diagnostics=diagnostics,scientific_qualification=False)
