"""D05 exact unit closure, atomic publication and independent full-return barrier."""
from contextlib import contextmanager
from pathlib import Path
import hashlib,json,os,shutil,zipfile
import numpy as np
from .core import RouteError,file_hash
from .remote_contracts import RemoteError,read_json,digest,require,relative
from .analysis_contracts import sealed,verify_sealed
from .xy_volume_acceptance import durable_json,sync

UNIT='compass.experiment-inference-unit/2'
RECEIPT='compass.experiment-application-return/2'
LOCAL_PENDING='LOCAL_RETURN_REPORT_PENDING.json'
MANDATORY={'labels.ome.tif','input.npz','input.json','preparation.json','model.json','model-reference.json','inference-profile.json','fields.npz'}


def checked(root,name):
    root=Path(root).resolve();p=root/relative(name)
    require(p.resolve().is_relative_to(root) and not p.is_symlink(),'APPLICATION_RETURN_PATH','Недопустимый путь возвращённого файла.')
    require(p.is_file(),'APPLICATION_RETURN_INCOMPLETE','Отсутствует обязательный файл возврата.',file=name)
    return p


def publish(folder,value,names):
    folder=Path(folder);names=set(names)
    require(MANDATORY<=names,'APPLICATION_RETURN_CLOSURE','Не сохранён полный обязательный состав единицы.')
    value=dict(value,schema=UNIT,required_files=sorted(names),files={n:dict(sha256=file_hash(checked(folder,n)),bytes=checked(folder,n).stat().st_size) for n in sorted(names)},
               GT_arrays_read=0,scientific_qualification=False)
    value=sealed(value);durable_json(folder/'result.json',value)
    durable_json(folder/'commit.json',dict(schema=UNIT,sha256=file_hash(folder/'result.json'),id=value['id']))
    return read_unit(folder/'result.json')


def read_unit(path,*,arrays=False):
    import tifffile
    path=Path(path);v=verify_sealed(read_json(path),UNIT)
    require(read_json(path.parent/'commit.json')==dict(schema=UNIT,sha256=file_hash(path),id=v['id']),
            'APPLICATION_RETURN_CHANGED','Контрольная сумма commit не соответствует результату.')
    require(v['GT_arrays_read']==0 and set(v['files'])==set(v['required_files']) and MANDATORY<=set(v['files']),
            'APPLICATION_RETURN_CLOSURE','Нет полного атомарного commit результата.')
    require(v['source']['role']=='PROJECT' and v['source']['reference_ready'] is False
            and all(v[k]==v['source'][k] for k in ('project_id','scene_id','target','biological_unit_id','geometry'))
            and v['geometry']['shape_zyx']==v['shape_zyx'],'APPLICATION_RETURN_BINDING','Переставлена сцена, канал, опора или геометрия.')
    for n,r in v['files'].items():
        p=checked(path.parent,n);require(p.stat().st_size==r['bytes'] and file_hash(p)==r['sha256'],'APPLICATION_RETURN_CHANGED','Не совпали SHA/bytes возвращённых файлов.',file=n)
    binding=v['binding'];inp=read_json(path.parent/'input.json');model=read_json(path.parent/'model-reference.json')
    from .operation_context import OperationContext
    ctx=OperationContext.read(v['operation_context'],changing=True)
    require(ctx['project_id']==v['project_id'] and ctx['generation']==v['application_id'] and digest(ctx.to_dict())==binding['operation_context_sha256'],
        'APPLICATION_RETURN_BINDING','Контекст результата относится к другому проекту.')
    require(inp['source']==v['source'] and inp['application_sha256']==binding['application_sha256']
            and inp['files']['input.npz']==v['files']['input.npz'] and inp['GT_arrays_present'] is False
            and v['files']['input.npz']=={k:v['source']['data'][k] for k in ('sha256','bytes')}
            and model['weights_sha256']==binding['weights_sha256'] and model['target']==v['target']
            and file_hash(path.parent/'model.json')==model['card']['sha256']
            and read_json(path.parent/'model.json')['sha256']==binding['weights_sha256']
            and read_json(path.parent/'model.json')['target']==v['target']
            and digest(read_json(path.parent/'inference-profile.json'))==binding['inference_profile_sha256']
            and digest(v['actual_runtime'])==binding['runtime_sha256'],
            'APPLICATION_RETURN_BINDING','Не замкнуты input/model/profile/runtime manifests.')
    if v['data_environment']=='REAL':
        require('working-source.npz' in v['files'] and inp['original_prepared_W']['sha256']==v['files']['working-source.npz']['sha256']
                and v['files']['working-source.npz']['sha256']==v['source']['provenance']['W_sha256']
                and digest(read_json(path.parent/'preparation.json'))==v['source']['provenance']['preparation_sha256'],
                'APPLICATION_RETURN_CLOSURE','Нет исходной P05 W или её manifest.')
    with np.load(path.parent/'input.npz',allow_pickle=False) as a:
        require({'image','support'}<=set(a.files) and not {'labels','GT','truth'}&set(a.files),'APPLICATION_GT_FORBIDDEN','PROJECT input не принимает GT.')
        image=a['image'];support=a['support']
        require(image.dtype==np.float32 and list(image.shape)==v['shape_zyx'] and np.isfinite(image).all()
                and support.shape==image.shape and support.dtype==np.uint8 and np.isin(support,(0,1)).all(),'APPLICATION_RETURN_GRID','Неверная W/опора.')
        if 'context_image' in a:
            context=a['context_image'];grid=v['geometry']
            z=grid.get('context_source_z',grid['source_z'])
            core=grid.get('core_indices',list(range(len(image))))
            require(context.dtype==np.float32 and context.shape==(len(z),*image.shape[1:]) and np.isfinite(context).all()
                    and len(core)==len(image) and all(type(i) is int and 0<=i<len(z) for i in core)
                    and [z[i] for i in core]==grid['source_z'] and np.array_equal(context[core],image),
                    'APPLICATION_RETURN_GRID','W в контексте и на CORE не совпадают.')
        elif v['data_environment']=='REAL':
            require(False,'APPLICATION_RETURN_GRID','Нет подготовленной W CORE + наблюдаемый контекст.')
    from .learning_assembly import common_extent
    extent=common_extent(v['assembly'],v['target'])
    with np.load(path.parent/'fields.npz',allow_pickle=False) as a:
        require(set(a.files)=={'cellprob','flow'} and a['cellprob'].shape==image.shape and a['cellprob'].dtype==np.float32
                and a['flow'].shape==((2 if v['route']=='XY' else 3),*image.shape) and a['flow'].dtype==np.float32
                and np.isfinite(a['cellprob']).all() and np.isfinite(a['flow']).all(),'APPLICATION_RETURN_FIELDS','Нужны исходные logits/flows на объявленной сетке.')
        if extent:core_fields={k:a[k] for k in ('cellprob','flow')}
    mask=tifffile.imread(path.parent/'labels.ome.tif')
    require(mask.dtype==np.uint32 and mask.shape==image.shape and not np.any(mask[support==0]),'APPLICATION_RETURN_GRID','Неверная сетка/опора масок.')
    if v['route']=='XY':
        require('labels_xy.ome.tif' in v['files'],'APPLICATION_RETURN_CLOSURE','Нет исходных XY масок.')
        xy=tifffile.imread(path.parent/'labels_xy.ome.tif')
        require(xy.dtype==np.uint32 and xy.shape==image.shape and not np.any(xy[support==0]),'APPLICATION_RETURN_GRID','Неверная сетка исходных XY масок.')
    if extent:
        from .learning_observed import read_payload
        require(v['route']=='XY' and 'xy-observed.npz' in v['files'] and v.get('xy_observed'),
                'APPLICATION_RETURN_CLOSURE','Нет исходной observed XY и диагностических полей.')
        full,fields,g=read_payload(path.parent,v['xy_observed'],v['source'],xy,
            weights=binding['weights_sha256'],profile_sha=binding['inference_profile_sha256'],runtime=v['actual_runtime'],
            extent=extent,input_path=path.parent/'input.npz',fields=True)
        ix=g['core_indices']
        require(v['phase']!='PREDICTION' or np.array_equal(mask,xy),'APPLICATION_RETURN_BINDING','Изменены исходные XY-маски.')
        require(np.array_equal(fields['cellprob'][ix],core_fields['cellprob']) and np.array_equal(fields['flow'][:,ix],core_fields['flow']),
                'APPLICATION_RETURN_FIELDS','CORE logits/flows отличаются от наблюдаемых.')
        if v['phase']=='FINAL' and v['state']=='COMPLETE':
            from .learning_assembly import read_common_assembly
            a=path.parent/'assembly';ab=read_json(a/'binding.json');ob=v['xy_observed']['binding']
            require({'assembly/assembly-commit.json','assembly/labels-context.npz'}<=set(v['files'])
                    and ab['source_id']==v['source']['id'] and ab['source_data_sha256']==v['source']['data']['sha256']
                    and ab['grid']==g and ab['W_sha256']==ob['image_sha256'] and ab['support_sha256']==ob['support_sha256'],
                    'APPLICATION_RETURN_BINDING','Чужая общая сборка.')
            core,r=read_common_assembly(a,ab,v['assembly'],full)
            require(np.array_equal(core,mask) and r['objects']==read_json(path.parent/'objects.json')
                    and r['object_count_core']==v['object_count_core'],'APPLICATION_RETURN_BINDING','Изменён CORE или объекты общей сборки.')
    if 'observation-support.ome.tif' in v['files']:
        support_tif=tifffile.imread(path.parent/'observation-support.ome.tif')
        require(np.array_equal(support_tif,support),'APPLICATION_RETURN_GRID','TIFF опоры отличается от входной опоры.')
    if v['assembly'] is not None and v['phase']=='FINAL':
        require({'objects.json','assembly/authority.json','assembly/diagnostics.json','assembly/runtime.json','assembly/binding.json','assembly/objects.json'}<=set(v['files']),
                'APPLICATION_RETURN_CLOSURE','Нет доказательств выбранной сборки.')
    return (v,mask) if arrays else v


def validate_plan_unit(p,v,path):
    from .learning_application import expected_binding
    path=Path(path);source=next((s for s in p['sources'] if s['id']==v['source']['id']),None)
    require(source==v['source'] and v['application_id']==p['application_id'] and v['binding']==expected_binding(p,source,v['actual_runtime'])
        and v['operation_context']==p['project_contexts'][source['project_id']] and v['route']==p['route'] and v['assembly']==p['assembly']
        and v['data_environment']==p['data_environment'] and v['model_engine']==p['model_engine'],'APPLICATION_RETURN_BINDING','Единица не соответствует закреплённым входам/модели/сборке.')
    model=p['models'][source['target']]
    reference=read_json(path.parent/'model-reference.json')
    from .learning_af488 import RELEASE
    if (p['common_receipt'] or {}).get('schema')==RELEASE:
        require('observation-support.ome.tif' in v['files'],'APPLICATION_RETURN_CLOSURE','Нет адресованной опоры AF488.')
    require(read_json(path.parent/'model.json')==model['card'] and read_json(path.parent/'inference-profile.json')==model['profile']
        and reference['model_id']==model['row']['id']
        and all(reference.get(k)==model[k] for k in ('history','ancestry_state','CHECK_refs','catalog_proof_reference') if k in model)
        and v['files']['preparation.json']=={k:p['input_refs'][source['id']]['preparation'][k] for k in ('sha256','bytes')},
        'APPLICATION_RETURN_BINDING','Чужой model/preparation manifest.')


def accept(root,incoming,path,*,phase='FINAL',copy_file=None,validate=None):
    from .learning_application import plan,unit_key
    from .learning_remote import copy_verified
    root=Path(root);p=plan(root);path=checked(incoming,path);v=read_unit(path)
    source=next((s for s in p['sources'] if s['id']==v['source']['id']),None)
    require(source==v['source'] and v['binding']['application_sha256']==digest(p) and v['phase']==phase
            and v['application_id']==p['application_id'] and v['binding']['unit_key']==unit_key(p,source),
            'APPLICATION_RETURN_BINDING','Получена чужая единица/generation.')
    validate_plan_unit(p,v,path)
    if validate is not None:
        validate(p,v)
    branch='units' if phase=='FINAL' else 'predictions';dest=root/branch/unit_key(p,source)
    require(dest.resolve().is_relative_to(root.resolve()) and not dest.is_symlink(),
            'APPLICATION_RETURN_PATH','Папка единицы вне исходного применения.')
    if dest.exists():
        require(read_unit(dest/'result.json')==v,'APPLICATION_RETURN_CHANGED','Уже принята другая версия.');return dest/'result.json'
    temporary=root/'incoming-units'/(phase+'-'+unit_key(p,source));temporary.mkdir(parents=True,exist_ok=True)
    require(temporary.resolve().is_relative_to(root.resolve()) and not temporary.is_symlink(),
            'APPLICATION_RETURN_PATH','Папка приёма вне исходного применения.')
    copy_file=copy_file or copy_verified
    for n in [*v['files'],'result.json','commit.json']:
        source_file=checked(path.parent,n)
        require((temporary/n).resolve().is_relative_to(temporary.resolve()),
                'APPLICATION_RETURN_PATH','Путь приёма вне папки единицы.')
        copy_file(source_file,temporary/n)
    require(read_unit(temporary/'result.json')==v,'APPLICATION_RETURN_CHANGED',
            'Единица изменилась во время копирования.')
    dest.parent.mkdir(parents=True,exist_ok=True);temporary.rename(dest);sync(dest.parent)
    return dest/'result.json'


def _copy_local(source,destination):
    """An offline return can belong to another owner, even on the same disk."""
    require(not destination.is_symlink(),'APPLICATION_RETURN_PATH','Недопустимая копия приёма.')
    checksum=file_hash(source)
    if destination.exists():
        require(destination.is_file() and file_hash(destination)==checksum,'APPLICATION_RETURN_CHANGED',
                'Незавершённая копия относится к другой версии.')
        return
    directory=next(parent for parent in destination.parents if parent.is_dir())
    require(shutil.disk_usage(directory).free
            >=source.stat().st_size,'APPLICATION_RETURN_DISK','Недостаточно места для независимой копии.')
    destination.parent.mkdir(parents=True,exist_ok=True)
    temporary=destination.with_name('.'+destination.name+'.local-part')
    require(not temporary.is_symlink() and (not temporary.exists() or temporary.is_file()),
            'APPLICATION_RETURN_PATH','Недопустимый частичный файл приёма.')
    if temporary.exists() and file_hash(temporary)!=checksum:
        temporary.unlink()
    try:
        if not temporary.exists():
            with temporary.open('xb') as opened,source.open('rb') as stream:
                shutil.copyfileobj(stream,opened,1024**2)
                opened.flush()
                os.fsync(opened.fileno())
        require(file_hash(temporary)==checksum,'APPLICATION_RETURN_CHANGED','Файл изменился во время копирования.')
        temporary.chmod(0o444)
        temporary.replace(destination)
        sync(destination.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_local(root,p,unit):
    from .learning_application import is_local_dataset

    require(unit['state'] in (('COMPLETE',) if unit['phase']=='PREDICTION' else ('COMPLETE','PARTIAL_ASSEMBLY')),
            'APPLICATION_RETURN_INCOMPLETE','Нет завершённой единицы заявленного этапа.')
    if is_local_dataset(p):
        runtime=unit['actual_runtime']
        if p['data_environment']=='SYNTHETIC':
            valid=runtime==dict(device='cpu',fixture='ANALYTICAL_NOT_CPSAM')
        else:
            from .full_cellpose import LIBRARY_PINS
            versions=runtime.get('versions',{})
            valid=(runtime.get('device')=='cpu' and runtime.get('source_pins')==LIBRARY_PINS
                   and runtime.get('threads')==2 and runtime.get('dtype')=='float32'
                   and runtime.get('AMP') is False and versions.get('torch')=='2.14.0+cpu'
                   and versions.get('cellpose')=='4.2.1.1' and versions.get('numpy') and versions.get('scipy'))
        path=root/'execution-bindings'/(unit['target']+'.json')
        require(valid and (not path.exists() or read_json(path)==_local_execution(p,unit)),
                'APPLICATION_RUNTIME_CHANGED','Возврат относится к другой среде локального запуска.')
        return
    if p.get('execution_profile_policy')!='EXACT_PROFILE_SHA_BEFORE_REMOTE_DISPATCH':
        return
    selection_file=root/'execution-selection.json'
    require(selection_file.is_file(),'APPLICATION_PROFILE_CHANGED',
            'Нужна сохранённая редакция закреплённых профилей выполнения.')
    selection=verify_sealed(read_json(selection_file),'compass.experiment-application-execution/1')
    binding=selection['binding']
    require(selection['application_sha256']==binding['application_sha256']==digest(p),
            'APPLICATION_PROFILE_CHANGED','Профиль выполнения другой редакции.')
    pin=binding['execution_profiles']['APPLY_EXPERIMENT'].get(unit['target'])
    keys=('gpu_uuid','runtime_lock_sha256','dtype','AMP','TF32')
    require(pin is not None and (p['data_environment']!='REAL' or all(
        unit['actual_runtime'].get(k)==pin[k] for k in keys if k in pin)),
        'APPLICATION_RUNTIME_CHANGED','Поля получены в другой закреплённой среде.')


def _local_execution(plan,unit):
    return sealed(dict(schema='compass.application-execution-binding/1',application_sha256=digest(plan),
                       target=unit['target'],runtime=unit['actual_runtime'],execution_profile=None))


@contextmanager
def _local_writer(root):
    import fcntl
    from .learning_application import plan
    from . import experiment_state as state
    from .learning_run import alive

    require((root/'origin.json').is_file(),'APPLICATION_LOCAL_RECEIVE','Откройте исходный рабочий запуск.')
    require(not alive(root),'APPLICATION_RECEIVE_WAIT_PAUSE','Дождитесь остановки текущего обработчика.')
    with (root/'owner.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            require(False,'APPLICATION_RECEIVE_WAIT_PAUSE','Поставьте этот запуск на паузу перед локальным приёмом.')
        p=plan(root)
        authority=p['operation_context']['authority']
        experiment=Path(authority['root'])
        owner=state.read(experiment)
        state.writable(owner,experiment)
        require(owner['authority_id']==authority['id'] and owner['authority_epoch']==authority['epoch']
                and owner['manager']['experiment_id']==p['experiment_id'],
                'APPLICATION_LOCAL_RECEIVE','Изменилась рабочая редакция владельца запуска.')
        yield p


def _refresh_local_report(root,pending,p):
    from .learning_application import report
    require(read_json(pending)==dict(application_sha256=digest(p)), 'APPLICATION_RETURN_BINDING',
            'Незавершённая сводка относится к другому запуску.')
    value=report(root)
    pending.unlink()
    sync(root)
    return value


def recover_local_report(root):
    """Reconcile already accepted units after an interrupted local import."""
    root=Path(root).resolve()
    pending=root/LOCAL_PENDING
    if pending.is_file():
        with _local_writer(root) as p:
            if pending.is_file():
                return _refresh_local_report(root,pending,p)
    return None


def receive_local(root,paths,*,boundary=lambda:None,progress=lambda *_:None):
    """Accept independently completed units in the owning local application."""
    from collections import Counter
    from .learning_application import is_local_dataset

    root=Path(root).resolve()
    paths=list(dict.fromkeys(Path(p).expanduser().absolute() for p in paths))
    require(paths,'APPLICATION_LOCAL_RECEIVE','Выберите result.json готовой единицы.')
    results=[]
    with _local_writer(root) as p:
        pending=root/LOCAL_PENDING
        if pending.is_file():
            _refresh_local_report(root,pending,p)
        durable_json(pending,dict(application_sha256=digest(p)))
        for i,path in enumerate(paths):
            boundary()
            progress(i,len(paths),path.parent.name)
            row=dict(path=str(path),scene_id=None,target=None,phase=None)
            try:
                require(path.name=='result.json','APPLICATION_RETURN_PATH','Выберите result.json готовой единицы.')
                header=verify_sealed(read_json(checked(path.parent,path.name)),UNIT)
                phase=header['phase']
                require(phase in ('PREDICTION','FINAL'),'APPLICATION_RETURN_BINDING','Неизвестный этап результата.')
                row.update(scene_id=header['scene_id'],target=header['target'],phase=phase)
                key=header['binding']['unit_key']
                branch='units' if phase=='FINAL' else 'predictions'
                require(len(key)==64 and all(c in '0123456789abcdef' for c in key),
                        'APPLICATION_RETURN_BINDING','Неверный адрес единицы.')
                existed=(root/branch/key/'commit.json').is_file()
                known=header['id']

                def validate(current,unit):
                    require(unit['id']==known,'APPLICATION_RETURN_CHANGED','Манифест изменился при чтении.')
                    _validate_local(root,current,unit)

                dest=accept(root,path.parent,path.name,phase=phase,copy_file=_copy_local,validate=validate)
                if is_local_dataset(p):
                    pin=root/'execution-bindings'/(header['target']+'.json')
                    if not pin.exists():
                        durable_json(pin,_local_execution(p,header))
                row.update(state='REUSED' if existed else 'ACCEPTED',sha256=file_hash(dest),reason=None,
                           verified_files=header['files'])
            except (OSError,ValueError,KeyError,RouteError,RemoteError) as error:
                row.update(state='WAIT' if isinstance(error,FileNotFoundError) or
                           getattr(error,'code',None)=='APPLICATION_RETURN_INCOMPLETE' else 'REJECTED',
                           reason=getattr(error,'code','APPLICATION_RETURN_READ_FAILED'),message=str(error))
            results.append(row)
        result=sealed(dict(schema='compass.experiment-application-local-receipt/1',
                           application_sha256=digest(p),units=results,counts=dict(Counter(r['state'] for r in results)),
                           scientific_qualification=False,server_requests=0))
        path=root/'local-return-receipts'/(result['id']+'.json')
        if not path.exists():
            durable_json(path,result)
        _refresh_local_report(root,pending,p)
    progress(len(paths),len(paths),'Проверка файлов завершена')
    return result


def verify_all(root,*,ack=False,boundary=lambda:None,progress=lambda **kw:None):
    from .learning_application import plan,report,unit_key
    root=Path(root);p=plan(root);r=report(root);verified={}
    for row in r['rows']:
        boundary()
        if row.get('unit_file'):
            v=read_unit(root/row['unit_file'])
            validate_plan_unit(p,v,root/row['unit_file'])
            if v['phase']=='FINAL' and v['state']=='COMPLETE':verified[row['key']]=dict(unit_sha256=file_hash(root/row['unit_file']),files=v['files'])
        progress(stage='VERIFYING_RETURN',completed=len(verified),total=len(r['rows']))
    complete=bool(r['rows']) and len(verified)==len(r['rows']) and all(row['state']=='COMPLETE' for row in r['rows'])
    if complete and p.get('execution_profile_policy')=='EXACT_PROFILE_SHA_BEFORE_REMOTE_DISPATCH':
        selection=verify_sealed(read_json(checked(root,'execution-selection.json')),'compass.experiment-application-execution/1')
        require(selection['application_sha256']==digest(p) and selection['binding']['application_sha256']==digest(p)
            and set(selection['binding']['execution_profiles'])=={'APPLY_EXPERIMENT','ASSEMBLE_EXPERIMENT'}
            and all(set(v)==set(p['targets']) for v in selection['binding']['execution_profiles'].values()),
            'APPLICATION_PROFILE_CHANGED','Нет полного закреплённого execution profile для каждого канала.')
    value=sealed(dict(schema=RECEIPT,application_id=p['application_id'],application_sha256=digest(p),roster_sha256=digest(p['roster']),
        expected_units=len(p['roster']),units=verified,verification_complete=complete,analysis_inputs_complete=complete,
        state='FULL_SHA_VERIFIED' if complete else 'PARTIAL_VERIFIED',independent_full_SHA=True,server_action='NONE'))
    durable_json(root/'RETURN_VERIFIED.json',value)
    boundary()
    if ack:
        require(complete,'APPLICATION_RETURN_INCOMPLETE','Очистка удержана: состав или обязательные файлы неполны.')
        durable_json(root/'RETURN_ACK.json',dict(schema=RECEIPT,receipt_sha256=file_hash(root/'RETURN_VERIFIED.json'),application_sha256=digest(p),action='NONE'))
    return value


def cleanup_readiness(root,*,active_jobs=None,pending_commands=None):
    root=Path(root)
    try:
        if (root/'remote-application-state.json').exists() and (active_jobs is None or pending_commands is None):
            return dict(ready=False,reason='FRESH_REMOTE_QUIESCENCE_REQUIRED',action='NONE',server_cleanup_executed=False)
        from .learning_run import alive
        if (root/'origin.json').exists() and alive(root):return dict(ready=False,reason='ACTIVE_OR_UNKNOWN_WORKER',action='NONE',server_cleanup_executed=False)
        before=read_json(root/'RETURN_ACK.json');value=verify_all(root)
        ready=bool(value['verification_complete'] and not active_jobs and not pending_commands
            and before==dict(schema=RECEIPT,receipt_sha256=file_hash(root/'RETURN_VERIFIED.json'),application_sha256=value['application_sha256'],action='NONE'))
        return dict(ready=ready,reason=None if ready else 'FULL_ACK_OR_QUIESCENCE_REQUIRED',action='NONE',server_cleanup_executed=False)
    except Exception as e:return dict(ready=False,reason=getattr(e,'code',str(e)),action='NONE',server_cleanup_executed=False)


def export(root,destination):
    import fcntl
    root=Path(root)
    with (root/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise __import__('czi_route.remote_contracts',fromlist=['RemoteError']).RemoteError('APPLICATION_EXPORT_WAIT_PAUSE','Поставьте применение на паузу и дождитесь сохранения перед экспортом.')
        return _export(root,destination)


def export_names(root,p):
    from . import experiment_manager as E
    root=Path(root);names={'application-plan.json','application-commit.json','report.json','report.html','RETURN_VERIFIED.json'}
    for branch in ('units','predictions'):
        for f in (root/branch).glob('*/result.json'):
            v=read_unit(f);names|={str(f.parent.relative_to(root)/n) for n in ('result.json','commit.json',*v['files'])}
    names|={str(f.relative_to(root)) for f in (root/'analysis-offers').glob('*/*.json')};names.add('ANALYSIS_OFFERS.json')
    for n in ('RETURN_ACK.json','status.json','execution-selection.json'):
        if (root/n).is_file():names.add(n)
    for m in p['models'].values():
        for ref in [m['row']['weights'],m['row']['card']]:E.checked(root/'pool',ref);names.add('pool/'+ref['file'])
    for s in p['sources']:
        for ref in [s['data'],*p['input_refs'][s['id']].values()]:E.checked(root/'pool',ref);names.add('pool/'+ref['file'])
    return names


def _export(root,destination):
    from .learning_application import plan
    root=Path(root);p=plan(root);verify_all(root);names=export_names(root,p)
    files={n:dict(sha256=file_hash(checked(root,n)),bytes=checked(root,n).stat().st_size) for n in sorted(names)}
    manifest=dict(schema='compass.experiment-application-export/2',application_sha256=digest(p),files=files,storage='OBJECTS_BY_SHA256',automatic_resume=False,credentials_included=False)
    dest=Path(destination);dest.parent.mkdir(parents=True,exist_ok=True);tmp=dest.with_name('.'+dest.name+'.part')
    require(not dest.exists() and not tmp.exists(),'APPLICATION_EXPORT_EXISTS','Выберите новое имя экспорта; прежний результат сохранён.')
    with zipfile.ZipFile(tmp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as z:
        written=set()
        for n,r in files.items():
            if r['sha256'] not in written:z.write(root/n,'objects/'+r['sha256']);written.add(r['sha256'])
        z.writestr('MANIFEST.json',json.dumps(manifest,sort_keys=True,ensure_ascii=False))
    sync(tmp);tmp.replace(dest);sync(dest.parent);return dict(file=str(dest),sha256=file_hash(dest),files=len(files))


def intake(archive,destination):
    import unicodedata,stat,re
    dest=Path(destination);require(not dest.exists(),'APPLICATION_EXPORT_EXISTS','Выберите новый каталог.')
    with zipfile.ZipFile(archive) as z:
        infos=z.infolist();names=[i.filename for i in infos];keys=[unicodedata.normalize('NFC',n).casefold() for n in names]
        require(len(keys)==len(set(keys)) and all(not i.is_dir() and not stat.S_ISLNK(i.external_attr>>16) for i in infos),'APPLICATION_EXPORT_PATH','Повторный путь, каталог или symlink.')
        for n in names:relative(n)
        size=sum(i.file_size for i in infos)
        require(len(infos)<=200000 and size<=256*1024**3 and z.getinfo('MANIFEST.json').file_size<=64*1024**2,'APPLICATION_EXPORT_BUDGET','Превышен бюджет экспорта.')
        parent=dest.parent
        while not parent.exists():parent=parent.parent
        require(shutil.disk_usage(parent).free>=size+64*1024**2,'APPLICATION_EXPORT_DISK','Недостаточно места для полного импорта.')
        v=json.loads(z.read('MANIFEST.json'));require(v['schema']=='compass.experiment-application-export/2' and v.get('automatic_resume') is False
            and v.get('credentials_included') is False,'APPLICATION_EXPORT_CLOSURE','Это не автономный read-only результат.')
        storage=v.get('storage','INLINE');require(storage in ('INLINE','OBJECTS_BY_SHA256'),'APPLICATION_EXPORT_CLOSURE','Неизвестное хранение архива.')
        top={'application-plan.json','application-commit.json','report.json','report.html','RETURN_VERIFIED.json','RETURN_ACK.json','status.json','ANALYSIS_OFFERS.json','execution-selection.json'}
        objects={};mapping={}
        for n,r in v['files'].items():
            relative(n)
            require(n in top or re.fullmatch(r'pool/objects/[0-9a-f]{64}',n) or re.fullmatch(r'(units|predictions)/[0-9a-f]{64}/.+',n)
                or re.fullmatch(r'analysis-offers/[0-9a-f-]+/[0-9a-f]{64}\.json',n),'APPLICATION_EXPORT_PATH','Исполняемые/приватные файлы не входят в автономный результат.')
            require(isinstance(r['bytes'],int) and r['bytes']>=0 and re.fullmatch('[0-9a-f]{64}',r['sha256']),'APPLICATION_EXPORT_CLOSURE','Неверная запись файла.')
            name='objects/'+r['sha256'] if storage=='OBJECTS_BY_SHA256' else n;mapping[n]=name
            require(name not in objects or objects[name]==r,'APPLICATION_EXPORT_CLOSURE','Несогласованные копии объекта.');objects[name]=r
        require(set(names)=={'MANIFEST.json',*objects},'APPLICATION_EXPORT_CLOSURE','Незамкнутый архив.')
        for n,r in objects.items():
            h=hashlib.sha256();count=0
            with z.open(n) as stream:
                for chunk in iter(lambda:stream.read(1024**2),b''):h.update(chunk);count+=len(chunk)
            require(count==r['bytes'] and h.hexdigest()==r['sha256'],'APPLICATION_EXPORT_CHANGED','Повреждённый экспорт.')
        temp=dest.with_name('.'+dest.name+'.incoming');require(not temp.exists(),'APPLICATION_EXPORT_EXISTS','Сначала сверьте прежнюю попытку импорта.')
        temp.mkdir(parents=True)
        try:
            materialized={}
            for n,name in mapping.items():
                target=temp/n;target.parent.mkdir(parents=True,exist_ok=True)
                if name in materialized:os.link(materialized[name],target)
                else:
                    with z.open(name) as source,target.open('xb') as out:shutil.copyfileobj(source,out,1024**2)
                    materialized[name]=target
                target.chmod(0o444)
            from .learning_application import plan
            p=plan(temp);require(digest(p)==v['application_sha256'] and set(v['files'])==export_names(temp,p),'APPLICATION_EXPORT_CLOSURE','Архив не соответствует полному addressed составу.')
            verify_all(temp);temp.rename(dest);sync(dest.parent)
        except BaseException:
            # Preserve the failed addressed materialization for inspection.
            raise
    return dest
