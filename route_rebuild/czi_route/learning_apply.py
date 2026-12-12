"""Apply a frozen experiment model set to a full scene roster, with no GT IO."""
import copy
import fcntl
import time
import uuid
from pathlib import Path

import numpy as np

from .core import atomic_json,file_hash
from .remote_contracts import read_json,digest,require,relative
from . import experiment_manager as E
from .learning_run import plan as learning_plan
from .learning_models import accept
from .server.control import Boundary

SCHEMA='compass.experiment-application/1'
UNIT='compass.experiment-inference-unit/1'


def estimate(experiment,project_ids,targets,*,scope=None,project_records=None):
    v=E.read(experiment);units=0;pixels=0;blocked=0
    for pid in project_ids:
        project=v['projects'][pid]
        if project['environment']=='SYNTHETIC':
            for s in E.latest_sources(v):
                if (s['project_id']==pid and s['role']=='PROJECT' and s['target'] in targets
                        and (scope is None or (pid,s['scene_id'],s['target']) in scope)):
                    units+=1;pixels+=int(np.prod(s['geometry'].get('shape_zyx',[len(s['geometry']['source_z']),512,512])))
        else:
            records=(project_records or {}).get(pid)
            if records is None:
                snap,_=E.project_snapshot(project['directory'])
                records={(r['kind'],r['id']):r['value'] for r in snap['records']}
            for (kind,sid),scene in records.items():
                if kind!='scene':continue
                window=records.get(('window',sid),{});n=len(window.get('source_z',[]))
                for target in targets:
                    if scope is not None and (pid,sid,target) not in scope:continue
                    units+=1
                    if n and ('prepared',sid) in records and target in scene.get('channel_map',{}):pixels+=n*512*512
                    else:blocked+=1
    return dict(expected_units=units,blocked_inputs=blocked,conservative_bytes=pixels*16+1024**3,
                formula='16_BYTES_PER_CORE_VOXEL_PLUS_1_GIB_RESERVE',data_measured=False)


def create(root,experiment,project_ids,*,assembly=None,maximum_seconds=86400,useg_python=None,xy_only=False,common_set_id=None):
    from .learning_data import project_images
    from .learning_assembly import synthetic,validate_authority,freshness
    root=Path(root);p=learning_plan(root);v=E.read(experiment)
    from .learning_run import alive
    require(not alive(root),'LEARNING_ALREADY_RUNNING','Дождитесь сохранения текущей работы.')
    require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,'LEARNING_BUDGET','Задайте лимит от минуты до недели.')
    require(v['experiment_id']==p['experiment_id'] and project_ids and set(project_ids)<=set(v['projects']),
            'LEARNING_APPLICATION_SCOPE','Выберите проекты того же эксперимента.')
    require(all(v['projects'][pid]['environment']==p['data_environment'] for pid in project_ids),
            'LEARNING_APPLICATION_ENVIRONMENT','Нельзя смешивать REAL и SYN применение.')
    import shutil
    resource=estimate(experiment,project_ids,p['targets'])
    require(shutil.disk_usage(root).free>=resource['conservative_bytes'],'LEARNING_APPLICATION_DISK','Недостаточно места для входов и результатов всего выбранного состава.',**resource)
    models={t:accept(root/'targets'/t,p) for t in p['targets']}
    if p['route']=='ORTHOGONAL':
        for target in p['targets']:
            profile=read_json(root/'targets'/target/'inference-profile.json')
            require(profile['D_reference']['D_y_um'] is not None and profile['D_reference']['D_x_um'] is not None,
                    'WAIT_INFERENCE_PROFILE','Для применения нужен полный TRAIN-only физический профиль 3D.')
    common_receipt=None
    if common_set_id:
        from .learning_common import validate
        common=v['common_sets'][common_set_id];parts=validate(experiment,common['conditions'],common['models'])
        require(set(project_ids)<=set(common['conditions']['project_ids']) and set(p['targets'])==set(common['models'])
                and {t:m['sha256'] for t,m in models.items()}==common['weights'],'LEARNING_COMMON_APPLICATION','Комплект не совпал с моделями или составом проектов.')
        require(not xy_only,'LEARNING_COMMON_APPLICATION','Общее применение сохраняет замороженный объёмный маршрут.')
        common_receipt=dict(id=common_set_id,model_set=common,parts=parts)
        if p['route']=='XY':assembly=parts['assembly']
    if p['route']=='XY' and not xy_only:
        if assembly is None and p['data_environment']=='SYNTHETIC':
            first=next(s for s in v['sources'].values() if s['project_id'] in project_ids)
            assembly=synthetic(p['experiment_id'],list(v['projects']),p['targets'],first['geometry']['spacing_zyx_um'])
        require(assembly is not None,'WAIT_ASSEMBLY_PROFILE','Выберите замороженный комплект сборки или явно примените только XY.')
        from .learning_assembly import COMMON_SCHEMA
        require(assembly['schema']!=COMMON_SCHEMA,'XZ_MODERN_APPLICATION','Для общего Z используйте применение моделей из каталога эксперимента.')
        validate_authority(assembly);freshness(experiment,assembly)
        require(assembly['experiment_id']==p['experiment_id'] and set(project_ids)<=set(assembly['allowed_project_ids'])
                and set(p['targets'])<=set(assembly['profiles']),'LEARNING_APPLICATION_ASSEMBLY','Комплект сборки не покрывает проекты/каналы.')
        if any(profile['method']=='U0' for profile in assembly['profiles'].values()):
            from .xy_volume_runtime import runtime
            runtime('U0',useg_python)
    roster=project_images(experiment,project_ids,p['targets']);v=E.read(experiment)
    sources=[]
    for row in roster:
        if row['source_id']:
            source=copy.deepcopy(v['sources'][row['source_id']]);require(source['role']=='PROJECT' and not source['reference_ready'],'LEARNING_APPLICATION_GT','PROJECT не принимает GT.')
            source['data']=E.capture(root/'pool',E.checked(experiment,source['data']),expected_sha256=source['data']['sha256']);sources.append(source)
    key=str(uuid.uuid4());folder=root/'application'/key;folder.mkdir(parents=True,exist_ok=False)
    value=dict(schema=SCHEMA,application_id=key,run_id=p['run_id'],experiment_id=p['experiment_id'],learning_plan_sha256=digest(p),
               project_ids=sorted(project_ids),targets=p['targets'],roster=roster,sources=sources,assembly=assembly,
               weights={t:m['sha256'] for t,m in models.items()},maximum_seconds=maximum_seconds,useg_python=useg_python,
               label_space='GLOBAL_3D' if p['route']=='ORTHOGONAL' or assembly else 'INDEPENDENT_XY',
               data_environment=p['data_environment'],reference_root=str((root/'pool').resolve()),GT_arrays_read=0,
               source_hash=p['source_hash'],scientific_qualification=False)
    value['resource_estimate']=resource
    value.update(common_set_id=common_set_id,common_receipt=common_receipt,model_scope='COMMON' if common_set_id else 'LOCAL')
    atomic_json(folder/'plan.json',value);atomic_json(root/'application-plan.json',value)
    atomic_json(root/'application-control.json',dict(intent='RUN',sequence=1))
    atomic_json(root/'application-budget.json',dict(started_at=time.time(),deadline=time.time()+maximum_seconds,extensions=[]))
    atomic_json(folder/'experiment-snapshot.json',v)
    if common_set_id:E.update(experiment,lambda x:x['report_bindings'].append(dict(application_id=key,run_id=p['run_id'],common_set_id=common_set_id,project_ids=sorted(project_ids),state='APPLICATION_PLAN_FROZEN_NOT_BIOLOGICAL_ACCEPTANCE')))
    compose(root,value);return value


def current(root,*,available_only=False):
    root=Path(root);value=read_json(root/'application-plan.json');p=learning_plan(root)
    require(value.get('schema')==SCHEMA and value['learning_plan_sha256']==digest(p) and value['run_id']==p['run_id']
            and all(value['weights'][t]==accept(root/'targets'/t,p)['sha256'] for t in p['targets'] if not available_only or (root/'targets'/t/'model-commit.json').exists()),
            'LEARNING_APPLICATION_CHANGED','Изменён исходный комплект применения.')
    require(read_json(root/'application'/value['application_id']/'plan.json')==value,'LEARNING_APPLICATION_CHANGED','Изменён замороженный состав проекта.')
    if value.get('common_set_id'):
        receipt=value['common_receipt'];require(digest(receipt['model_set'])==value['common_set_id'] and receipt['model_set']['weights']==value['weights'],
                 'LEARNING_COMMON_APPLICATION','Изменён общий комплект поколения.')
        from .core import canonical
        import hashlib
        for key,part in receipt['parts'].items():require(hashlib.sha256(canonical(part)+b'\n').hexdigest()==receipt['model_set']['conditions'][key]['sha256'],
                  'LEARNING_COMMON_APPLICATION','Изменены общие условия поколения.')
    return value


def read_unit(path,*,arrays=False):
    import tifffile
    path=Path(path);value=read_json(path);commit=read_json(path.parent/'commit.json')
    require(value.get('schema')==UNIT and commit==dict(sha256=file_hash(path),binding_sha256=digest(value['binding'])),
            'LEARNING_APPLICATION_CHANGED','Изменён результат применения.')
    require(value['binding']['runtime_sha256']==digest(value['actual_runtime']),'LEARNING_APPLICATION_CHANGED','Изменена фактическая среда единицы.')
    for name,h in value['files'].items():
        file=path.parent/relative(name);require(file.resolve().is_relative_to(path.parent.resolve()) and file_hash(file)==h,
                   'LEARNING_APPLICATION_CHANGED','Изменилась маска или сопроводительный результат.')
    if arrays:
        mask=tifffile.imread(path.parent/'labels.ome.tif');require(mask.dtype==np.uint32 and list(mask.shape)==value['shape_zyx'],
                    'LEARNING_APPLICATION_GRID','Неверная сетка готовой маски.');return value,mask
    return value


def infer_unit(root,value,source,backend,*,boundary=lambda:None,progress=lambda **kw:None,sidecar_python=None):
    import tifffile
    root=Path(root);p=learning_plan(root);target=source['target'];card=accept(root/'targets'/target,p)
    require(source['role']=='PROJECT' and not source['reference_ready'],'LEARNING_APPLICATION_GT','GT не разрешена для применения.')
    inference=read_json(root/'targets'/target/'inference-profile.json')
    binding=dict(application_sha256=digest(value),plan_sha256=digest(p),source_id=source['id'],weights_sha256=card['sha256'],
                 inference_profile_sha256=digest(inference),assembly_sha256=digest(value['assembly']) if value['assembly'] else None,
                 runtime_sha256=digest(backend.runtime),route=p['route'],target=target)
    folder=root/'application'/value['application_id']/'units'/source['id'];path=folder/'result.json'
    if (folder/'commit.json').exists():
        old=read_unit(path);require(old['binding']==binding,'LEARNING_APPLICATION_CHANGED','Чужая сохранённая единица.');return old
    folder.mkdir(parents=True,exist_ok=True);boundary();backend.inference_profile=inference
    backend.open_weights(root/'targets'/target/card['file'],card['sha256'])
    backend.inference_profile=inference
    try:_,labels=backend.predict_source(source,folder/'prediction')
    finally:backend.close()
    from .learning_data import arrays as source_arrays
    image,truth,support=source_arrays(root/'pool',source,reference=False)
    require(truth is None,'LEARNING_APPLICATION_GT','Не должно быть GT в PROJECT inference.')
    assembly=None
    if p['route']=='XY' and value['assembly']:
        from .learning_assembly import assemble
        labels,assembly=assemble(labels,image,support,source,value['assembly'],folder/'assembly',python=sidecar_python or value.get('useg_python'),boundary=boundary,progress=progress)
    boundary();require(labels.shape==image.shape and labels.dtype==np.uint32,'LEARNING_APPLICATION_GRID','Изменилась сетка масок.')
    g=source['geometry'];stage=folder/'.labels.writing.tif'
    tifffile.imwrite(stage,labels,ome=True,metadata=dict(axes='ZYX',PhysicalSizeZ=g['spacing_zyx_um'][0],PhysicalSizeY=g['spacing_zyx_um'][1],PhysicalSizeX=g['spacing_zyx_um'][2]),compression='zlib');stage.replace(folder/'labels.ome.tif')
    names=['labels.ome.tif'];objects=None
    if value['label_space']=='GLOBAL_3D':
        from .xy_volume_input import grid
        from .xy_volume_runtime import objects as object_rows
        objects=object_rows(labels,grid(list(labels.shape),g['source_z'],g['spacing_zyx_um']))
        atomic_json(folder/'objects.json',objects);names.append('objects.json')
    if assembly:
        atomic_json(folder/'diagnostics.json',assembly);names.append('diagnostics.json')
    state='COMPLETE' if assembly is None or assembly['state']=='COMPLETE' else 'PARTIAL_ASSEMBLY'
    result=dict(schema=UNIT,binding=binding,application_id=value['application_id'],project_id=source['project_id'],scene_id=source['scene_id'],target=target,
                biological_unit_id=source['biological_unit_id'],source=source,geometry=g,shape_zyx=list(labels.shape),label_space=value['label_space'],
                state=state,model_engine=p['model_engine'],data_environment=p['data_environment'],GT_arrays_read=0,metrics=None,
                object_count_core=sum(not r['halo_only'] for r in objects) if objects is not None else None,
                object_count_reason=None if objects is not None else 'INDEPENDENT_XY_NOT_GLOBAL_3D',assembly=assembly,
                actual_runtime=backend.runtime,scientific_qualification=False,files={name:file_hash(folder/name) for name in names})
    atomic_json(path,result);atomic_json(folder/'commit.json',dict(sha256=file_hash(path),binding_sha256=digest(binding)))
    progress(stage='PROJECT_MASK_READY',target=target,source_id=source['id'],scene=source['scene_id']);return read_unit(path)


def compose(root,value=None):
    root=Path(root);value=value or current(root);sources={s['id']:s for s in value['sources']};rows=[]
    failures=root/'application'/value['application_id']/'source-failures.json';failures=read_json(failures) if failures.exists() else {}
    for item in value['roster']:
        row=copy.deepcopy(item);sid=row['source_id']
        if sid:
            path=root/'application'/value['application_id']/'units'/sid/'result.json'
            if (path.parent/'commit.json').exists():
                unit=read_unit(path);require(unit['binding']['application_sha256']==digest(value) and unit['source']==sources[sid],
                    'LEARNING_APPLICATION_CHANGED','Чужая единица в полном составе.')
                row.update(state=unit['state'],unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),
                           biological_unit_id=unit['biological_unit_id'],object_count_core=unit['object_count_core'],label_space=unit['label_space'])
            elif sid in failures:row.update(state='FAILED',reason=failures[sid])
            else:row['state']='WAIT_RESULT'
        rows.append(row)
    result=dict(schema='compass.experiment-application-report/1',application_id=value['application_id'],application_sha256=digest(value),
                rows=rows,expected_units=len(rows),completed_units=sum(r['state']=='COMPLETE' for r in rows),
                available_units=sum(bool(r.get('unit_file')) for r in rows),blocked_units=sum(not r['source_id'] for r in rows),
                scientific_qualification=False,GT_arrays_read=0)
    from .learning_reports import publish
    return publish(root,root/'application'/value['application_id'],'APPLICATION_HEAD.json',result)


def execute(root,*,runtime=None,execution_profile=None,only_source=None,external_intent=None,external_progress=None,sidecar_python=None):
    from .learning_backend import FullBackend,SyntheticBackend
    from .learning_data import fresh
    from .server.qualification import code_identity
    root=Path(root);p=learning_plan(root);value=current(root,available_only=bool(only_source))
    require(code_identity()==value['source_hash'],'LEARNING_SOURCE_CHANGED','Продолжение требует исходную сборку.')
    if runtime is None:
        if p['model_engine']=='FULL_CPSAM':
            from .full_cellpose import runtime_check
            runtime=runtime_check(2)
        else:runtime=dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM')
    data=root/'dataset';data.mkdir(exist_ok=True)
    if not (data/'dataset.json').exists():atomic_json(data/'dataset.json',dict(targets={},sources=[]))
    def boundary():
        intent=external_intent() if external_intent else None
        if intent:raise Boundary(intent)
        if not only_source:
            budget=read_json(root/'application-budget.json');intent=read_json(root/'application-control.json')['intent']
            if intent=='CANCEL':raise Boundary('CANCELLED')
            if intent=='PAUSE':raise Boundary('PAUSED')
            if time.time()>budget['deadline']:raise Boundary('PAUSED_LIMIT')
    def progress(**kw):
        atomic_json(root/'application-progress.json',dict(at=time.time(),**kw))
        if external_progress:external_progress(**kw)
    if not only_source and p['route']=='XY' and value['assembly']:
        from .learning_check3d import execute as check3d
        check3d(root,value['assembly'],python=value.get('useg_python'),boundary=boundary,progress=progress)
    for source in sorted(value['sources'],key=lambda s:(s['target'],s['id'])):
        if only_source and source['id']!=only_source:continue
        boundary()
        if execution_profile is None and not only_source:fresh(source)
        initial=p['initializations'][source['target']][0];cls=FullBackend if p['model_engine']=='FULL_CPSAM' else SyntheticBackend
        backend=cls(E.checked(root/'pool',initial['weights']),initial['weights']['sha256'],root/'pool',data,source['target'],p['route'],runtime,
                    execution_profile=execution_profile,boundary=boundary,progress=progress)
        infer_unit(root,value,source,backend,boundary=boundary,progress=progress,sidecar_python=sidecar_python);result=compose(root,value)
        progress(stage='APPLICATION',completed=result['completed_units'],total=result['expected_units'],target=source['target'])
    return compose(root,value)


def control(root,intent,*,extend_seconds=None):
    root=Path(root);require(intent in ('RUN','PAUSE','CANCEL'),'LEARNING_CONTROL','Неизвестное действие.')
    path=root/'application-control.json';old=read_json(path)
    require(old['intent']!='CANCEL' or intent=='CANCEL','LEARNING_CANCELLED','Отменённое применение не возобновляется.')
    if extend_seconds is not None:
        require(intent=='RUN' and type(extend_seconds) is int and 60<=extend_seconds<=604800,'LEARNING_BUDGET','Неверное продление.')
        b=read_json(root/'application-budget.json');b['extensions'].append(dict(previous_deadline=b['deadline'],at=time.time(),seconds=extend_seconds))
        b['deadline']=max(time.time(),b['deadline'])+extend_seconds;atomic_json(root/'application-budget.json',b)
    atomic_json(path,dict(intent=intent,sequence=old['sequence']+1))


def latest(root,*,metadata_only=False):
    root=Path(root);head=root/'APPLICATION_HEAD.json'
    if not head.exists():return None
    pointer=read_json(head);path=root/relative(pointer['file']);require(path.resolve().is_relative_to(root.resolve()) and file_hash(path)==pointer['sha256'],
                 'LEARNING_APPLICATION_CHANGED','Изменён отчёт применения.')
    report=read_json(path);generation=root/'application'/relative(report['application_id'])
    require(generation.resolve().is_relative_to((root/'application').resolve()),'LEARNING_APPLICATION_CHANGED','Чужой путь поколения.')
    value=read_json(generation/'plan.json');require(report['application_sha256']==digest(value),'LEARNING_APPLICATION_CHANGED','Чужой отчёт поколения.')
    for row in report['rows']:
        if row.get('unit_file'):
            path=root/relative(row['unit_file']);require(file_hash(path)==row['unit_sha256'],'LEARNING_APPLICATION_CHANGED','Изменена единица отчёта.')
            unit=read_json(path) if metadata_only else read_unit(path);require(unit['binding']['application_sha256']==digest(value) and unit['source']['id']==row['source_id'],
                              'LEARNING_APPLICATION_CHANGED','Чужая маска в составе проекта.')
    require(report['expected_units']==len(report['rows']) and report['completed_units']==sum(r['state']=='COMPLETE' for r in report['rows']),
            'LEARNING_APPLICATION_CHANGED','Изменён знаменатель применения.')
    return report


def remote_packet(root,source):
    value=current(root)
    require(source['id'] in {s['id'] for s in value['sources']},'LEARNING_APPLICATION_SCOPE','Чужая PROJECT единица.')
    return value


def server_apply(ctx,root,args,runtime,profile,*,sidecar_python=None):
    value=read_json(root/'application-plan.json');p=learning_plan(root)
    require(value['learning_plan_sha256']==digest(p) and args['source_id'] in {s['id'] for s in value['sources']},'LEARNING_APPLICATION_SCOPE','Чужой план PROJECT.')
    folder=root/'application'/value['application_id'];folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'plan.json',value)
    result=execute(root,runtime=runtime,execution_profile=profile,only_source=args['source_id'],external_intent=ctx.intent,external_progress=ctx.progress,sidecar_python=sidecar_python)
    row=next(r for r in result['rows'] if r['source_id']==args['source_id']);unit=read_unit(root/row['unit_file']);parent=(root/row['unit_file']).parent
    files=[parent/'result.json',parent/'commit.json',*[parent/name for name in unit['files']]]
    return dict(operation='APPLY_EXPERIMENT',target=args['target'],source_id=args['source_id'],state=unit['state'],row=row),files


def accept_remote(root,received,result):
    from .learning_remote import copy_verified
    root=Path(root);value=current(root);row=result['row'];require(row['source_id']==result['source_id'],'LEARNING_APPLICATION_SCOPE','Чужая полученная PROJECT единица.')
    path=Path(received)/relative(row['unit_file']);unit=read_unit(path)
    require(unit['binding']['application_sha256']==digest(value),'LEARNING_APPLICATION_CHANGED','Результат другого поколения проекта.')
    dest=(root/row['unit_file']).parent
    for name in ('result.json',*unit['files']):copy_verified(path.parent/name,dest/name)
    copy_verified(path.parent/'commit.json',dest/'commit.json');return compose(root,value)
