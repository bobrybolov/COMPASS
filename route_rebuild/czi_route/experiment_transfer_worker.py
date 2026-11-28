"""Execute frozen CHECK cells with reusable predictions and a finite budget."""
from contextlib import contextmanager
import fcntl
from os import fsync
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time

import numpy as np

from . import experiment_manager as E, experiment_state as State
from . import experiment_transfer as T, learning_assembly as Assembly
from .analysis_contracts import commit, identity, read, require, sealed, verify_commit, verify_sealed
from .core import RouteError, atomic_json
from .learning_check_metrics import POLICY, evaluate
from .xy_volume_acceptance import durable_json, sync

CELL = 'compass.experiment-transfer-cell/1'
PREDICTION = 'compass.experiment-transfer-prediction/1'


class Held(RouteError):
    def __init__(self,state,reason):
        super().__init__(reason,state)
        self.state=state


@contextmanager
def owner(base,name):
    base.mkdir(parents=True,exist_ok=True)
    path=base/name
    require(not path.is_symlink(),'TRANSFER_PATH','Недопустимый файл блокировки.')
    with path.open('a+b') as stream:
        try:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('TRANSFER_BUSY','Проверка уже выполняется.') from error
        yield


def control(job,intent,*,extend_seconds=None):
    job=Path(job)
    T.read_plan(job)
    require(intent in ('RUN','PAUSE','CANCEL'),'TRANSFER_CONTROL','Неизвестная команда проверки.')
    with owner(job,'control.lock'):
        budget=read(job/'budget.json')
        require(budget['intent']!='CANCEL' or intent=='CANCEL','TRANSFER_CANCELLED','Отменённый запуск закрыт.')
        if extend_seconds is not None:
            require(intent=='RUN' and type(extend_seconds) is int and 60<=extend_seconds<=604800,
                    'TRANSFER_BUDGET','Укажите явное продление от 1 минуты до 7 суток.')
            budget['deadline']=max(time.time(),budget['deadline'])+extend_seconds
        durable_json(job/'budget.json',dict(budget,intent=intent))


def specifications(plan):
    for ident,model in plan['models'].items():
        for slot in plan['slots'].values():
            if model['target']!=slot['target']:
                continue
            for mode in plan['selection']['inputs']:
                for level in plan['selection']['levels']:
                    claim=plan['claims'][ident].get(slot['id'],{})
                    kind='assembled_independence' if level=='3D' and plan['route']=='XY' else 'independence'
                    proof=claim.get(kind,{})
                    source=slot['source']
                    info=dict(slot_id=slot['id'],project_id=slot['project_id'],biological_unit_id=slot['biological_unit_id'],
                        scene_id=slot['scene_id'],check_revision=slot['check_revision'],
                        source_id=source['id'] if source else None,target=slot['target'],mode=mode,level=level,
                        model_id=ident,model_kind=model['kind'],weights_sha256=(model['weights'] or {}).get('sha256'),
                        independence=proof.get('state'),TRAIN_overlap=proof.get('TRAIN_overlap',[]),
                        p10_TRAIN_overlap=claim.get('p10_TRAIN_overlap',False),
                        check_look=claim.get('check_look'),relation=claim.get('relation'))
                    reason=model.get('reason') or slot['reason']
                    if not reason and proof.get('state')!='ELIGIBLE':
                        reason=proof.get('state') or 'WAIT_CHECK_INDEPENDENCE'
                    if not reason and kind=='assembled_independence' and (
                            not plan['assembly'] or slot['target'] not in plan['assembly']['profiles']):
                        reason='WAIT_FROZEN_ASSEMBLY'
                    yield str(identity(info)),info,slot,model,reason


def _geometry(root,base,source,level):
    from .learning_af488 import freeze_geometry
    if level=='3D':
        return freeze_geometry(root,base,[source],target=source['target'])[source['id']]['native_spacing_zyx_um']
    return list(reversed(source['acquisition']['spacing_xyz_um'])) if source.get('acquisition') else source['geometry']['spacing_zyx_um']


def _raw(root,base,source,support,boundary):
    """Use the existing paired RAW/W operator and keep the same acquired grid."""
    from .learning_af488 import reference_binding
    from .xy_check_abc import raw_scene,raw_image
    from .xy_volume_input import grid
    from .training_plan import explicit_normalization
    from .geometry import area_resample
    from .full_route_data import save_npz
    require(source['environment']=='REAL','WAIT_BOUND_NATIVE_RAW','Нужен зарегистрированный нативный RAW того же стека.')
    pid,sid=E.scene_key(base,source['project_id'],source['scene_id'])
    snapshot,_=E.project_snapshot(base['projects'][pid]['directory'])
    records={(r['kind'],r['id']):r['value'] for r in snapshot['records']}
    _,_,prepared=reference_binding(records,sid,source)
    g=source['geometry']
    data,actual,core=raw_scene(dict(snapshot=snapshot),dict(scene_key=sid),prepared['manifest'],
                               boundary=boundary)
    image,recipe=raw_image(data,actual,core,grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um']),
                           target=source['target'],project_id=pid,W_sha256=source['provenance']['preparation_sha256'])
    context=image
    if g.get('context_source_z'):
        z=actual['source_z']
        require(set(g['context_source_z'])<=set(z),'WAIT_MATCHED_RAW_CONTEXT','Нет точного RAW-контекста W.')
        normalized=recipe['normalization']
        raw=area_resample(data[source['target']][[z.index(i) for i in g['context_source_z']]],tuple(image.shape[1:]))
        context=explicit_normalization(raw,normalized['lower'],normalized['upper'],clip=True)
    with TemporaryDirectory(prefix='check-raw-',dir=T.folder(root)) as tmp:
        path=Path(tmp)/'raw.npz'
        save_npz(path,dict(image=image,support=support,context_image=context))
        ref=E.capture(root,path,immutable=True)
    return image,context,dict(source,data=ref),recipe


def _images(root,base,slot,mode,level,boundary):
    from .learning_data import arrays,fresh
    from .xy_volume_input import image_hash
    source=slot['source']
    fresh(source)
    # Always verify GT, including a valid empty mask, on this exact acquisition.
    image,truth,support=arrays(root,source)
    require(truth is not None,'WAIT_GT','Нет подтверждённой GT CHECK.')
    entry=slot['reference']
    require(all(entry[key]==image_hash(value) for key,value in (
            ('W_array_sha256',image),('GT_array_sha256',truth),('support_sha256',support))),
            'TRANSFER_CHECK_BYTES','Массивы отличаются от редакции CHECK.')
    pitch=_geometry(root,base,source,level)
    with np.load(E.checked(root,source['data']),allow_pickle=False) as stored:
        context=stored['context_image'] if 'context_image' in stored else image
    inference_source=source
    raw=None
    if mode=='RAW':
        image,context,inference_source,raw=_raw(root,base,source,support,boundary)
    fp=dict(project_id=slot['project_id'],source_region=source['native_identity'],target=slot['target'],
            shape=list(image.shape),grid=source['geometry'],mode=mode,W_sha256=image_hash(image),
            context_sha256=image_hash(context),support_sha256=image_hash(support),
            raw_recipe=raw,model_input_ref=inference_source['data'])
    return dict(image=image,truth=truth,support=support,source=inference_source,pitch=pitch,fingerprint=fp)


def _operator(plan):
    from .server.qualification import code_identity
    operator=dict(source_sha256=code_identity(),matching=POLICY)
    if plan['selection']['environment']=='SYNTHETIC':
        return dict(operator,fixture=True,runtime={'fixture':True})
    from .full_cellpose import runtime_check
    return dict(operator,fixture=False,runtime=runtime_check(2))


def _commit(root,binding,kind,files):
    root.parent.mkdir(parents=True,exist_ok=True)
    if root.exists():
        verify_commit(root,binding=binding,kind=kind)
        return
    with TemporaryDirectory(prefix='transfer-stage-',dir=root.parent) as tmp:
        stage=Path(tmp)/'committed'
        stage.mkdir()
        for name,value in files.items():
            if isinstance(value,np.ndarray):
                with (stage/name).open('wb') as stream:
                    np.save(stream,value,allow_pickle=False)
                    stream.flush()
                    fsync(stream.fileno())
            else:
                durable_json(stage/name,value)
        commit(stage,files,binding=binding,kind=kind)
        sync(stage)
        stage.rename(root)
        sync(root.parent)


def _read_prediction(path,key,shape):
    return read_prediction(path,key,shape)[1]


def prediction_input(model,fingerprint):
    return dict(weights=model['weights']['sha256'],profile=identity(model['profile']),
                route=model['route'],engine=model['engine'],
                input={k:v for k,v in fingerprint.items() if k!='model_input_ref'})


def read_prediction(path,key,shape,*,with_fields=False):
    """Read a committed inference, including the original fields when requested."""
    manifest=verify_sealed(read(path/'prediction.json'),PREDICTION)
    verified=verify_commit(path,binding={'prediction_key':key},kind='TRANSFER_PREDICTION')
    require(manifest['key']==key==identity(manifest['binding']),'TRANSFER_PREDICTION','Чужой прогноз CHECK.')
    capture=manifest['binding']['operator'].get('capture_fields') is True
    expected={'labels.npy','prediction.json'}
    if capture:
        expected.update(('cellprob.npy','flow.npy'))
    require(set(verified['files'])==expected and (not with_fields or capture),'CHECK_PREDICTION_FIELDS',
            'Нужны исходные поля этого прогноза.')
    labels=np.load(path/'labels.npy',allow_pickle=False)
    require(labels.dtype==np.uint32 and list(labels.shape)==shape,'TRANSFER_PROJECTION','Изменилась сетка прогноза.')
    if capture:
        for name,dims in [('cellprob.npy',tuple(shape)),('flow.npy',
                          (2 if manifest['binding']['route']=='XY' else 3,*shape))]:
            data=np.load(path/name,allow_pickle=False,mmap_mode='r')
            require(data.shape==dims and data.dtype==np.float32 and np.isfinite(data).all(),
                    'CHECK_PREDICTION_FIELDS','Сетка или тип оригинальных логитов и векторов не совпали.')
    return manifest,labels,verified


class Predictor:
    def __init__(self,root,job,plan,operator,boundary,*,predictions=None,execution_profile=None):
        self.root=root
        self.job=job
        self.plan=plan
        self.operator=operator
        self.boundary=boundary
        self.predictions=predictions if predictions is not None else T.folder(root)/'predictions'
        self.execution_profile=execution_profile
        self.backend=None
        self.arm=None

    def close(self):
        if self.backend:
            self.backend.close()
            self.backend=None
        self.arm=None

    def run(self,model,inputs):
        from .learning_af488_check import _backend
        self.boundary()
        binding=dict(prediction_input(model,inputs['fingerprint']),operator=self.operator)
        key=identity(binding)
        path=self.predictions/key
        if path.exists():
            return key,_read_prediction(path,key,inputs['fingerprint']['shape'])
        arm=(model['weights']['sha256'],identity(model['profile']),model['route'],model['target'])
        if self.arm!=arm:
            self.close()
            cfg=dict(model_engine=model['engine'],weights=model['weights'])
            self.backend=_backend(self.job,cfg,model['profile'],runtime=self.operator['runtime'],
                execution_profile=self.execution_profile,boundary=self.boundary,
                target=model['target'],route=model['route'],pool=self.root)
            if self.operator.get('capture_fields') is True:
                self.backend.application_capture=True
            self.arm=arm
        # Strip the reference flag before calling either model, including SYN.
        # Only the evaluation below sees labels from the held-out stack.
        source=dict(inputs['source'],reference_ready=False,id=key,role='PROJECT')
        arrays={}
        with TemporaryDirectory(prefix='check-predict-',dir=self.job) as tmp:
            _,labels=self.backend.predict_source(source,Path(tmp))
            if self.operator.get('capture_fields') is True:
                with np.load(Path(tmp)/'fields.npz',allow_pickle=False) as fields:
                    require(set(fields.files)=={'cellprob','flow'},'CHECK_PREDICTION_FIELDS','Нужны исходные поля модели.')
                    arrays={name+'.npy':fields[name] for name in ('cellprob','flow')}
        require(labels.dtype==np.uint32 and list(labels.shape)==inputs['fingerprint']['shape'],
                'TRANSFER_PROJECTION','Сетка прогноза не совпала с закреплённым входом.')
        labels=np.where(inputs['support'],labels,0).astype(np.uint32,copy=False)
        record=sealed(dict(schema=PREDICTION,key=key,binding=binding))
        _commit(path,{'prediction_key':key},'TRANSFER_PREDICTION',
                {'labels.npy':labels,'prediction.json':record,**arrays})
        return key,labels


def _computed(root,job,plan,model,spec,inputs,predictor,boundary):
    from .xy_volume_input import image_hash
    levels=spec['level']
    grid=inputs['source']['geometry']
    slot=plan['slots'][spec['slot_id']]
    source=slot['source']
    if levels=='3D' and plan['route']=='XY':
        assembly=plan['assembly']['profiles'][spec['target']]
    else:
        assembly=None
    guard=plan['guard'] if levels=='3D' and not spec['p10_TRAIN_overlap'] else None
    prediction,labels=predictor.run(model,inputs)
    conditions=dict(project_id=spec['project_id'],target=spec['target'],region=source['native_identity'],
        GT_sha256=image_hash(inputs['truth']),GT_file_sha256=source['data']['sha256'],
        geometry=grid,native_spacing=inputs['pitch'],level=levels,mode=spec['mode'],
        input=inputs['fingerprint'],inference_profile=identity(model['profile']),
        assembly_sha256=identity(assembly) if assembly else None,
        method=assembly['method'] if assembly else 'XY_ACQUIRED' if levels=='XY' else 'NATIVE_3D',
        guard_sha256=guard['id'] if guard else None,operator=predictor.operator)
    key=identity(dict(prediction=prediction,comparison=conditions))
    target=T.folder(root)/'cells'/key
    if target.exists():
        return read_cell(target,key)
    with TemporaryDirectory(prefix='check-assemble-',dir=job) as tmp:
        if assembly:
            labels,receipt=Assembly.assemble(labels,inputs['image'],inputs['support'],
                dict(source,project_id=slot['project_id'],scene_id=slot['scene_id']),
                plan['assembly'],Path(tmp),boundary=boundary)
            require(receipt['state']=='COMPLETE','TRANSFER_ASSEMBLY_HELD','Замороженная сшивка не завершилась.')
    boundary()
    metrics=evaluate(inputs['truth'],labels,inputs['support'],grid['spacing_zyx_um'],
                     'XY' if levels=='XY' else 'ORTHOGONAL')
    density=None
    density_reason=None
    if levels=='3D' and not guard:
        density_reason='P10_TRAIN_OVERLAP' if spec['p10_TRAIN_overlap'] else 'WAIT_COMMON_P10'
    if guard:
        from .learning_af488_check import numbers
        from .learning_density_check import count_ready
        try:
            n=numbers(inputs['truth'],labels,inputs['support'].astype(bool),grid,inputs['pitch'],guard,target=spec['target'])
            density={k:n[k] for k in ('N_GT','N_pred','V_um3')}
            if not count_ready(density):
                density_reason='WAIT_POSITIVE_P10_SUPPORT'
        except T.FAILURES as error:
            density_reason=getattr(error,'code','WAIT_P10_SUPPORT')
    evidence=getattr(predictor,'evidence',None)
    result=sealed(dict(schema=CELL,key=key,prediction=prediction,conditions=conditions,metrics=metrics,
        density=density,density_reason=density_reason,weights_sha256=model['weights']['sha256'],
        GT_ref=source['data'],qualification='DESCRIPTIVE_CHECK',CHECK_used_to_select=False,
        **({'prediction_evidence':evidence} if evidence is not None else {})))
    _commit(target,{'cell_key':key},'TRANSFER_CELL',{'labels.npy':labels,'cell.json':result})
    return result


def read_cell(path,key):
    proof=verify_sealed(read(path/'cell.json'),CELL)
    require(proof['key']==key==identity(dict(prediction=proof['prediction'],comparison=proof['conditions'])),
            'TRANSFER_CELL_CHANGED','Ячейка другого расчёта CHECK.')
    verify_commit(path,binding={'cell_key':key},kind='TRANSFER_CELL')
    return proof


def _cached_cell(root,job,key):
    p=job/'accepted'/(key+'.json')
    if not p.exists():
        return None
    record=read(p)
    T.sha(record['cell_key'])
    require(record['slot']==key,'TRANSFER_CELL_CHANGED','Ячейка относится к другому слоту.')
    cell=read_cell(T.folder(root)/'cells'/record['cell_key'],record['cell_key'])
    require(cell['id']==record['id'],'TRANSFER_CELL_CHANGED','Изменён закреплённый результат CHECK.')
    return cell


def matches(cell,slot,model,info,plan):
    if not slot['source'] or not model['profile'] or not model['weights']:
        return False
    entry=slot['reference']
    scope=cell['conditions']
    fingerprint=scope['input']
    routes=plan['assembly']['profiles'] if plan['assembly'] else {}
    assembly=routes.get(info['target']) if info['level']=='3D' and plan['route']=='XY' else None
    guard=plan['guard'] if info['level']=='3D' and not info['p10_TRAIN_overlap'] else None
    raw=fingerprint['raw_recipe']
    if info['mode']=='RAW':
        from .xy_check_abc import RAW
        if not raw or not slot['source'].get('acquisition'):
            return False
        verify_sealed(raw,RAW)
        if (raw['raw_source_sha256']!=slot['source']['acquisition']['source_sha256']
                or raw['model_input_sha256']!=fingerprint['W_sha256'] or raw['target']!=info['target']):
            return False
    elif raw is not None or fingerprint['model_input_ref']!=slot['source']['data']:
        return False
    prediction=identity(dict(weights=model['weights']['sha256'],profile=identity(model['profile']),
        route=model['route'],engine=model['engine'],operator=scope['operator'],
        input={k:v for k,v in fingerprint.items() if k!='model_input_ref'}))
    return (cell['GT_ref']==slot['source']['data'] and scope['geometry']==slot['source']['geometry']
            and scope['GT_sha256']==entry['GT_array_sha256'] and scope['input']['support_sha256']==entry['support_sha256']
            and scope['GT_file_sha256']==slot['source']['data']['sha256']
            and (info['mode']=='RAW' or scope['input']['W_sha256']==entry['W_array_sha256'])
            and all(scope[k]==info[k] for k in ('project_id','target','level','mode'))
            and scope['assembly_sha256']==(identity(assembly) if assembly else None)
            and scope['guard_sha256']==(guard['id'] if guard else None)
            and scope['method']==(assembly['method'] if assembly else 'XY_ACQUIRED' if info['level']=='XY' else 'NATIVE_3D')
            and cell['prediction']==prediction and cell['key']==identity(dict(prediction=prediction,comparison=scope))
            and cell['weights_sha256']==model['weights']['sha256']
            and scope['inference_profile']==identity(model['profile']) and cell['CHECK_used_to_select'] is False)


def run(root,job,*,progress=lambda *_:None,external_boundary=lambda:None):
    from .experiment_transfer_results import publish
    root=Path(root).resolve()
    job=Path(job).resolve()
    require(job.parent==T.folder(root)/'jobs','TRANSFER_PATH','Запуск относится к другому эксперименту.')
    state=State.read(root)
    State.writable(state,root)
    plan=T.read_plan(job)
    require(plan['experiment_id']==state['manager']['experiment_id'],'TRANSFER_PLAN','Запуск другого эксперимента.')
    base=E.read(root)
    require(base['_composite_commit']==state['id'],'TRANSFER_STALE','Состав эксперимента изменился при запуске.')
    latest={s['id'] for s in E.latest_sources(base)}
    project_records={}
    forms=list(specifications(plan))
    require(len(forms)<=12000,'TRANSFER_BUDGET','Сузьте матрицу по каналам или версиям.')
    def boundary():
        external_boundary()
        budget=read(job/'budget.json')
        if budget['intent']!='RUN':
            raise Held('CANCELLED' if budget['intent']=='CANCEL' else 'PAUSED',budget['intent'])
        if time.time()>=budget['deadline']:
            raise Held('PAUSED_LIMIT','WALL_TIME_LIMIT')
        if shutil.disk_usage(job).free<64*1024**2:
            raise Held('PAUSED_DISK','TRANSFER_DISK')
    with owner(T.folder(root),'writer.lock'):
        predictor=None
        operator_error=None
        rows=[]
        status='COMPLETE'
        try:
            for index,(key,info,slot,model,reason) in enumerate(forms):
                boundary()
                row=dict(info,cell=None,reason=reason,state='HELD' if reason else 'WAIT_RESULT')
                if not reason:
                    try:
                        cell=_cached_cell(root,job,key)
                        if cell:
                            require(matches(cell,slot,model,info,plan),'TRANSFER_CELL_CHANGED','Ячейка сохранена с другими входами.')
                        if not cell:
                            require(slot['source']['id'] in latest,'SUPERSEDED_GT','Закрепите актуальную редакцию CHECK.')
                            pid=slot['project_id']
                            if pid not in project_records:
                                project_records[pid]=T.Collections._records(base['projects'][pid])
                            reason_now=T._source_error(root,base,slot['source'],slot['reference'],project_records[pid])
                            require(not reason_now,reason_now or 'TRANSFER_CHECK_BYTES','Изменились W, GT или физическое основание.')
                            if not predictor and not operator_error:
                                try:
                                    op=_operator(plan)
                                except (ImportError,RuntimeError,*T.FAILURES) as error:
                                    operator_error=getattr(error,'code','WAIT_EXECUTION_RUNTIME')
                                else:
                                    proof=job/'execution.json'
                                    require(not proof.exists() or read(proof)==op,
                                            'TRANSFER_RUNTIME_CHANGED','Возобновление требует исходной вычислительной среды.')
                                    if not proof.exists():
                                        durable_json(proof,op)
                                    predictor=Predictor(root,job,plan,op,boundary)
                            require(not operator_error,operator_error or 'WAIT_EXECUTION_RUNTIME','Нужна среда исполнения CHECK.')
                            look=job/'looks'/(slot['id']+'.json')
                            if not look.exists():
                                durable_json(look,dict(slot_id=slot['id'],source_id=slot['source']['id']))
                            args=_images(root,base,slot,info['mode'],info['level'],boundary)
                            cell=_computed(root,job,plan,model,info,args,predictor,boundary)
                            durable_json(job/'accepted'/(key+'.json'),dict(slot=key,cell_key=cell['key'],id=cell['id']))
                        row.update(cell=cell,state='MEASURED',reason=None)
                    except Held:
                        raise
                    except T.FAILURES as error:
                        row.update(state='HELD',reason=getattr(error,'code','WAIT_CHECK_ARTIFACT'))
                rows.append(row)
                progress(index+1,len(forms),info['target']+' · '+str(info['scene_id'] or 'CHECK'))
                atomic_json(job/'state.json',dict(state='RUNNING',processed=index+1,expected=len(forms)))
        except Held as error:
            status=error.state
        finally:
            if predictor:
                predictor.close()
        rows.extend(dict(info,cell=None,reason=reason or status,state='HELD') for _,info,_,_,reason in forms[len(rows):])
        if status=='COMPLETE' and any(r['state']!='MEASURED' for r in rows):
            status='PARTIAL' if any(r['state']=='MEASURED' for r in rows) else 'WAIT_INPUTS'
        snapshot=publish(job,plan,rows,status)
        atomic_json(job/'state.json',dict(state=status,processed=sum(r['state']=='MEASURED' for r in rows),
                                          expected=len(forms),snapshot_id=snapshot['id']))
        return snapshot
