"""M10c addressed inference. Evaluation stays with the owner of the frozen CHECK."""
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import time

import numpy as np

from . import experiment_check_density as Density, experiment_manager as E, experiment_state as State
from . import experiment_transfer as T, experiment_transfer_results as Results, experiment_transfer_worker as W
from .analysis_contracts import file_binding, identity, inside, read, require, sealed, verify_sealed
from .core import RouteError
from .full_route_data import save_npz
from .xy_volume_acceptance import durable_json, sync
from .xy_volume_input import image_hash

REQUEST='compass.experiment-check-compute/1'
RETURN='compass.experiment-check-compute-unit/1'
READY={'REUSE','NEEDS_PREDICTION'}
INPUT_KEYS={'image','context_image','support'}
SOURCE_KEYS={'project_id','biological_unit_id','scene_id','target','native_identity','geometry',
             'environment','reference_ready','role','data'}
FAILURES=(*T.FAILURES,ValueError,KeyError)


def _object(folder,ref):
    require(ref['file']=='objects/'+T.sha(ref['sha256']) and type(ref['bytes']) is int and ref['bytes']>0,
            'CHECK_COMPUTE_OBJECT','Неверный адрес входного объекта.')
    path=inside(folder,ref['file'])
    require(path.is_file() and path.stat().st_size==ref['bytes'] and file_binding(path)['sha256']==ref['sha256'],
            'CHECK_COMPUTE_OBJECT','Изменились байты входного объекта.')
    return path


def _ref(ref):
    return {k:ref[k] for k in ('file','sha256','bytes')}


def _input_key(model,fp):
    return identity(W.prediction_input(model,fp))


def _compatible(manifest,model,fp,env):
    binding=manifest['binding']
    return ({k:binding.get(k) for k in ('weights','profile','route','engine','input')}==
            W.prediction_input(model,fp) and binding['operator']['matching']==W.POLICY
            and binding['operator']['fixture']==(env=='SYNTHETIC'))


def _prediction_index(root,boundary):
    index=defaultdict(list)
    for path in sorted((T.folder(root)/'predictions').glob('*/prediction.json')):
        boundary()
        try:
            p=verify_sealed(read(path),W.PREDICTION)
            b=p['binding']
            require(p['key']==path.parent.name==identity(b),'TRANSFER_PREDICTION','Чужой прогноз CHECK.')
            index[identity({k:b[k] for k in ('weights','profile','route','engine','input')})].append(p)
        except FAILURES:
            continue
    return index


def _reusable(root,index,model,args,env):
    matches=[]
    for item in index[_input_key(model,args['fingerprint'])]:
        if not _compatible(item,model,args['fingerprint'],env):
            continue
        key=item['key']
        _,labels,commit=W.read_prediction(T.folder(root)/'predictions'/key,key,args['fingerprint']['shape'])
        require(not np.any(labels[args['support']==0]),'TRANSFER_PROJECTION','В прогнозе есть метки вне опоры.')
        matches.append(dict(key=key,commit=commit['id']))
    require(len(matches)<=1,'CHECK_MODEL_AMBIGUOUS','Есть несколько совместимых прогнозов. Сначала уточните редакцию.')
    return matches[0] if matches else None


class Live:
    """Check current owner, GT, TRAIN exposure and physical address before side effects."""
    def __init__(self,root,job):
        self.root,self.job=Path(root).resolve(),Path(job).resolve()
        require(self.job.parent==T.folder(self.root)/'jobs','CHECK_MODEL_SCOPE','Выберите запуск этого эксперимента.')
        self.plan=T.read_plan(self.job)
        revision=State.read(self.root)
        State.writable(revision,self.root)
        self.base,self.state=T.scope(self.root)
        require(self.base.get('_composite_commit')==revision['id']
                and self.plan['experiment_id']==self.base['experiment_id'],'TRANSFER_STALE','Изменился эксперимент.')
        self.revision=revision['id']
        self.sources=Density._sources(self.base)
        self.latest={v['id'] for v in E.latest_sources(self.base)}
        self.forms={a:(s,slot,m,r) for a,s,slot,m,r in W.specifications(self.plan)}
        self.records={}
        self.pinned={}
        self.assembly_checked=False

    def finish(self,boundary):
        from .experiment_check_measurements import _verify_current
        _verify_current(self.root,list(T.C.revisions(self.base,self.state)),
                        self.base['projects'],self.pinned,boundary)
        require(State.read(self.root)['id']==self.revision,'TRANSFER_STALE','Изменились входы эксперимента.')

    def verify(self,address):
        from .experiment_check_prediction import P10_current
        spec,slot,model,held=self.forms[address]
        require(not held,held or 'WAIT_CHECK_INDEPENDENCE','Нужен независимый замороженный CHECK.')
        pid,target,sid=(spec[k] for k in ('project_id','target','scene_id'))
        project=self.base['projects'].get(pid)
        require(project and not project['archived'],'WAIT_CHECK_PROJECT','Проект недоступен в текущем составе.')
        if pid not in self.records:
            self.pinned[pid],self.records[pid]=Density._records(project)
        records=self.records[pid]
        sources=self.sources.get((pid,target),{})
        roster=Density._roster(project,records,sources)
        source=slot['source']
        current=sources.get(sid)
        duplicates=Density._duplicate_regions(self.base,[sources[v] for v in roster if v in sources])
        require(sid in roster and current and current['id']==source['id'] and source['id'] in self.latest
                and source['id'] not in duplicates,'CHECK_GT_NOT_CURRENT','CHECK изменился или дублирует физический участок.')
        reason=T._source_error(self.root,self.base,source,slot['reference'],records)
        require(not reason,reason or 'TRANSFER_CHECK_BYTES','Изменились W, GT или физическая опора.')
        claim=T._exposure(self.base,model,{slot['check_revision']:[slot]},self.plan['assembly'],
                          self.plan['guard'],set())[slot['id']]
        key='assembled_independence' if spec['level']=='3D' and self.plan['route']=='XY' else 'independence'
        require(claim[key]['state']=='ELIGIBLE' and not claim[key]['TRAIN_overlap']
                and claim['p10_TRAIN_overlap']==spec['p10_TRAIN_overlap'],
                'WAIT_CHECK_INDEPENDENCE','Изменилось основание независимости CHECK от TRAIN.')
        if key=='assembled_independence' and source['environment']=='REAL' and not self.assembly_checked:
            W.Assembly.freshness(self.root,self.plan['assembly'])
            self.assembly_checked=True
        if spec['level']=='3D' and self.plan['guard']:
            require(P10_current(self.root,self.base,self.state,self.plan,project),
                    'CHECK_MODEL_P10_STALE','Эталон счёта изменился. Нужна новая редакция плана.')

    def inputs(self,address,boundary):
        spec,slot,_,_=self.forms[address]
        return W._images(self.root,self.base,slot,spec['mode'],spec['level'],boundary)


def _check_plan(package,value):
    verify_sealed(value,REQUEST)
    require(value['CHECK_used_to_select'] is False and value['scientific_qualification'] is False
            and value['environment'] in ('REAL','SYNTHETIC') and type(value['maximum_seconds']) is int
            and 60<=value['maximum_seconds']<=604800 and len(value['rows'])<=12000,
            'CHECK_COMPUTE_REQUEST','Неизвестные условия адресного запроса.')
    for ref in (value['plan_id'],value['job_id'],value['code_sha256']):
        T.sha(ref)
    ids=set()
    cases=defaultdict(list)
    for row in value['rows']:
        addr=T.sha(row['address'])
        require(addr not in ids and row['state'] in READY|{'HELD','MEASURED'}
                and bool(row['case'])==(row['state'] in READY)
                and bool(row['reason'])==(row['state']=='HELD'),
                'CHECK_COMPUTE_REQUEST','Неверный состав ячеек запроса.')
        ids.add(addr)
        if row['case']:
            cases[row['case']].append(row)
    require(set(cases)==set(value['cases']),'CHECK_COMPUTE_REQUEST','Потеряна привязка входа к ячейкам.')
    for key,case in value['cases'].items():
        model,fp,source=case['model'],case['fingerprint'],case['source']
        if model['route']=='XY':
            from .xy_protocol import PROFILE
            require(model['profile']==PROFILE,'WAIT_INFERENCE_PROFILE','Не совпал закреплённый XY профиль.')
        require(key==_input_key(model,fp) and source['environment']==value['environment']
                and set(source)==SOURCE_KEYS and source['role']=='PROJECT' and source['reference_ready'] is False
                and all(source[k]==fp[n] for k,n in (('project_id','project_id'),('native_identity','source_region'),
                                                     ('target','target'),('geometry','grid')))
                and model['target']==source['target'] and model['route'] in ('XY','ORTHOGONAL')
                and model['engine']==('ANALYTICAL' if value['environment']=='SYNTHETIC' else 'FULL_CPSAM')
                and all(r['project_id']==source['project_id'] and r['target']==source['target']
                        and r['scene_id']==source['scene_id'] and r['mode']==fp['mode'] and r['mode'] in T.INPUTS
                        and r['level'] in T.LEVELS and r['weights_sha256']==model['weights']['sha256'] for r in cases[key])
                and all((r['state']=='REUSE')==bool(case['reuse']) for r in cases[key]),
                'CHECK_COMPUTE_REQUEST','Изменились роль входа, геометрия или веса.')
        if case['reuse']:
            T.sha(case['reuse']['key'])
            T.sha(case['reuse']['commit'])
            require(source['data'] is None,'CHECK_COMPUTE_REQUEST','Сохранённый прогноз уже находится в эксперименте.')
        else:
            _object(package,model['weights'])
            _object(package,source['data'])
    expected={Path(r['file']).name for c in value['cases'].values() if not c['reuse']
              for r in (c['model']['weights'],c['source']['data'])}
    files=package/'objects'
    require({p.name for p in files.iterdir()}==expected if files.is_dir() else not expected,
            'CHECK_COMPUTE_OBJECT','В пакет попали файлы за пределами перечня.')
    return value


def read_request(package):
    package=Path(package)
    return _check_plan(package,read(inside(package,'request.json')))


def estimates(value):
    pending=[c for c in value['cases'].values() if not c['reuse']]
    refs={ref['sha256']:ref['bytes'] for c in pending for ref in (c['model']['weights'],c['source']['data'])}
    produced=sum(int(np.prod(c['fingerprint']['shape'],dtype=object))*4*(4 if c['model']['route']=='XY' else 5)
                 for c in pending)
    return dict(predictions=len(pending),input_bytes=sum(refs.values()),array_bytes=produced)


def export_request(package,directory,*,boundary=lambda:None):
    package,directory=Path(package).resolve(),Path(directory).resolve()
    value=read_request(package)
    final=directory/value['id']
    require(not final.is_symlink() and (final==package or not final.is_relative_to(package)),
            'CHECK_COMPUTE_PATH','Выберите отдельную папку для экспорта.')
    if final.exists():
        require(read_request(final)==value,'CHECK_COMPUTE_REQUEST','Здесь уже есть другой запрос.')
        return final
    with TemporaryDirectory(prefix='.check-export-',dir=directory) as tmp:
        staged=Path(tmp)/'package'
        staged.mkdir()
        for name in ['request.json',*(str(path.relative_to(package)) for path in sorted((package/'objects').glob('*')))]:
            boundary()
            dest=staged/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(inside(package,name),dest)
            sync(dest)
        require(read_request(staged)==value,'CHECK_COMPUTE_REQUEST','При экспорте изменился запрос.')
        if (staged/'objects').is_dir():
            sync(staged/'objects')
        sync(staged)
        staged.rename(final)
        sync(directory)
    return final


def _case(stage, live, args, spec,model,reuse,weight_refs):
    fp={k:v for k,v in args['fingerprint'].items() if k!='model_input_ref'}
    source=args['source']
    model=dict(target=model['target'],profile=model['profile'],route=model['route'],
               engine=model['engine'],weights=_ref(model['weights']))
    ref=None
    if not reuse:
        weight=model['weights']['sha256']
        if weight not in weight_refs:
            weight_refs[weight]=E.capture(stage,E.checked(live.root,model['weights']),expected_sha256=weight)
        model['weights']=weight_refs[weight]
        with TemporaryDirectory(prefix='check-model-input-',dir=stage) as tmp:
            path=Path(tmp)/'image.npz'
            original=E.checked(live.root,source['data'])
            with np.load(original,allow_pickle=False) as stored:
                context=stored['context_image'] if 'context_image' in stored.files else args['image']
            require(image_hash(context)==fp['context_sha256'],'TRANSFER_CHECK_BYTES','Изменился контекст W/RAW.')
            save_npz(path,dict(image=args['image'],context_image=context,support=args['support']))
            ref=E.capture(stage,path)
    scope={k:source[k] for k in SOURCE_KEYS-{'data','role','reference_ready','scene_id','project_id'}}
    normalized=dict(scope,scene_id=spec['scene_id'],project_id=spec['project_id'],data=ref,
                    role='PROJECT',reference_ready=False)
    return dict(model=model,fingerprint=fp,source=normalized,reuse=reuse)


def _rows(live):
    if (live.job/'HEAD.json').exists():
        return [dict(row) for row in Results.read_snapshot(live.job)['rows']]
    return [dict(s,cell=None,state='HELD',reason=r or 'WAIT_COMPATIBLE_CHECK_PREDICTION')
            for s,_,_,r in live.forms.values()]


def _prior(live,old,address,spec,slot,model):
    cell=W._cached_cell(live.root,live.job,address)
    if cell is None and old['cell']:
        key=T.sha(old['cell']['key'])
        cell=W.read_cell(T.folder(live.root)/'cells'/key,key)
        require(cell==old['cell'],'TRANSFER_CELL_CHANGED','Сохранённая ячейка изменилась.')
    if cell:
        require(W.matches(cell,slot,model,spec,live.plan),
                'TRANSFER_CELL_CHANGED','Ячейка сохранена с другими входами.')
    return cell


def prepare(root,job,*,selected=None,destination=None,maximum_seconds=7200,boundary=lambda:None,progress=lambda *_:None):
    from .server.qualification import code_identity
    live=Live(root,job)
    addresses=set(live.forms) if selected is None else set(selected)
    require(addresses and addresses<=set(live.forms),'CHECK_COMPUTE_SCOPE','Выберите ячейки этого плана.')
    require(type(maximum_seconds) is int and 60<=maximum_seconds<=604800,'TRANSFER_BUDGET','Неверный лимит.')
    dest=Path(destination).resolve() if destination else live.job/'m10c-requests'
    dest.mkdir(parents=True,exist_ok=True)
    env=live.plan['selection']['environment']
    with W.owner(T.folder(live.root),'writer.lock'),TemporaryDirectory(prefix='.check-prepare-',dir=dest) as tmp:
        stage=Path(tmp)/'package'
        stage.mkdir()
        known=_prediction_index(live.root,boundary)
        rows,cases=[],{}
        weight_refs={}
        recoverable=0
        for (address,(spec,slot,model,reason)),previous in zip(live.forms.items(),_rows(live),strict=True):
            if address not in addresses:
                continue
            boundary()
            key,state=None,'HELD'
            if not reason:
                try:
                    live.verify(address)
                    if _prior(live,previous,address,spec,slot,model):
                        state='MEASURED'
                        recoverable+=int(previous['cell'] is None)
                    else:
                        args=live.inputs(address,boundary)
                        ready=_reusable(live.root,known,model,args,env)
                        key=_input_key(model,args['fingerprint'])
                        if key not in cases:
                            cases[key]=_case(stage,live,args,spec,model,ready,weight_refs)
                        state='REUSE' if ready else 'NEEDS_PREDICTION'
                except FAILURES as error:
                    if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                        raise
                    key,reason=None,getattr(error,'code','WAIT_CHECK_INPUT')
            rows.append(dict(address=address,case=key,state=state,reason=reason,**{
                k:spec[k] for k in ('project_id','scene_id','target','model_id','mode','level','weights_sha256')}))
            progress(len(rows),len(addresses),str(spec['scene_id']))
        live.finish(boundary)
        value=sealed(dict(schema=REQUEST,experiment_id=live.plan['experiment_id'],plan_id=live.plan['id'],
            job_id=live.plan['intent_id'],environment=env,maximum_seconds=maximum_seconds,
            code_sha256=code_identity(),rows=rows,cases=cases,CHECK_used_to_select=False,scientific_qualification=False))
        used={r['file'] for c in cases.values() if not c['reuse']
              for r in (c['model']['weights'],c['source']['data'])}
        for path in (stage/'objects').glob('*'):
            if str(path.relative_to(stage)) not in used:
                path.unlink()
        _check_plan(stage,value)
        final=dest/value['id']
        if final.exists():
            require(read_request(final)==value,'CHECK_COMPUTE_REQUEST','В папке другая редакция пакета.')
        else:
            durable_json(stage/'request.json',value)
            stage.rename(final)
            sync(dest)
    return dict(package=final,request=value,recoverable=recoverable)


def local_execution(job,value):
    """Read the deadline of the same addressed request, including after restart."""
    folder=Path(job)/'m10c-returns'/T.sha(value['id'])
    if not (folder/'execution.json').is_file():
        return None
    state=read(inside(folder,'execution.json'))
    require(state['request']==value['id'],'CHECK_COMPUTE_RETURN','Другая редакция локального расчёта.')
    return dict(remaining_seconds=max(0,state['deadline']-time.time()))


def _arrays(package,case):
    fp=case['fingerprint']
    shape=tuple(fp['shape'])
    grid=fp['grid']
    context=tuple(grid.get('context_source_z',grid['source_z']))
    require(len(shape)==3 and tuple(grid['shape_zyx'])==shape and len(grid['source_z'])==shape[0]
            and context==tuple(sorted(set(context))) and all(type(z) is int for z in context)
            and list(grid['source_z'])==sorted(set(grid['source_z'])) and set(grid['source_z'])<=set(context)
            and all(type(v) is int and v>0 for v in shape) and np.prod(shape,dtype=object)<=128*1024**2,
            'CHECK_COMPUTE_GRID','Сетка входа не совпала с закреплённой.')
    path=_object(package,case['source']['data'])
    with np.load(path,allow_pickle=False) as data:
        require(set(data.files)==INPUT_KEYS,'CHECK_COMPUTE_ROLE','Пакет инференса содержит чужие данные или GT.')
        a={k:data[k] for k in INPUT_KEYS}
    require(a['image'].shape==a['support'].shape==shape and a['context_image'].shape==(len(context),*shape[1:])
            and a['image'].dtype==a['context_image'].dtype==np.float32 and a['support'].dtype==np.uint8
            and np.isin(a['support'],[0,1]).all() and np.isfinite(a['image']).all() and np.isfinite(a['context_image']).all()
            and all(image_hash(a[name])==fp[k] for name,k in (('image','W_sha256'),('context_image','context_sha256'),
                                                             ('support','support_sha256'))),
            'CHECK_COMPUTE_GRID','Изменились W/RAW, контекст или опора пакета.')
    core=[context.index(z) for z in grid['source_z']]
    require(grid.get('core_indices',core)==core and np.array_equal(a['context_image'][core],a['image']),
            'CHECK_COMPUTE_GRID','Наблюдаемые CORE-плоскости и контекст относятся к разным входам.')
    return a


def _outcome(result,request,key,case):
    row=verify_sealed(read(inside(result,'units/'+key+'.json')),RETURN)
    require(row['request']==request['id'] and row['case']==key and case['reuse'] is None,
            'CHECK_COMPUTE_RETURN','Прогноз из другого запроса.')
    pred=T.sha(row['prediction'])
    path=inside(result,'predictions/'+pred)
    manifest,labels,record=W.read_prediction(path,pred,case['fingerprint']['shape'],with_fields=True)
    op=manifest['binding']['operator']
    require(row['commit']==record['id'] and _compatible(manifest,case['model'],case['fingerprint'],request['environment'])
            and op['source_sha256']==request['code_sha256'],
            'CHECK_COMPUTE_RETURN','Не совпали веса, профиль, данные или исходная сборка прогноза.')
    if request['environment']=='REAL':
        runtime=op['runtime']
        versions=runtime.get('versions',runtime)
        cpu=runtime.get('device')=='cpu' and versions.get('torch')=='2.14.0+cpu'
        gpu=runtime.get('device')=='cuda' and runtime.get('TF32') is False and runtime.get('gpu_uuid') and op.get('profile_sha256')
        require((cpu or gpu) and versions.get('cellpose')=='4.2.1.1' and runtime.get('dtype')=='float32'
                and runtime.get('AMP') is False,'CHECK_COMPUTE_RUNTIME','Не подтверждена точная среда REAL прогноза.')
    return path,manifest,labels,record


def execute(package,result,*,extend_seconds=None,boundary=lambda:None,progress=lambda *_:None,
            _qualified_runtime=None,_qualified_profile=None):
    package,result=Path(package).resolve(),Path(result).resolve()
    request=read_request(package)
    selected={k:v for k,v in request['cases'].items() if not v['reuse']}
    require(selected,'CHECK_COMPUTE_SCOPE','Здесь достаточно сохранённых прогнозов или ожидаются входы.')
    require(not result.is_relative_to(package) and not package.is_relative_to(result),
            'CHECK_COMPUTE_PATH','Выберите отдельную папку возврата.')
    result.mkdir(parents=True,exist_ok=True)
    from .server.qualification import code_identity
    if _qualified_profile is not None:
        require(request['environment']=='REAL' and _qualified_runtime,
                'CHECK_COMPUTE_RUNTIME','Для квалифицированного профиля нужен REAL запрос.')
        op=dict(source_sha256=code_identity(),matching=W.POLICY,fixture=False,runtime=_qualified_runtime,
                profile_sha256=identity(_qualified_profile),capture_fields=True)
    else:
        op=dict(W._operator(dict(selection=dict(environment=request['environment']))),capture_fields=True)
    require(op['source_sha256']==request['code_sha256'],'CHECK_COMPUTE_RUNTIME','Нужна та же сборка COMPASS.')
    with W.owner(result,'worker.lock'):
        state_path=result/'execution.json'
        if state_path.exists():
            state=read(state_path)
            require(state['request']==request['id'] and state['operator']==op,
                    'CHECK_COMPUTE_RUNTIME','Для продолжения нужна исходная редакция запроса и среды.')
        else:
            state=dict(request=request['id'],operator=op,deadline=time.time()+request['maximum_seconds'])
            durable_json(state_path,state)
        if extend_seconds is not None:
            require(type(extend_seconds) is int and 60<=extend_seconds<=604800,'TRANSFER_BUDGET','Неверное продление.')
            state['deadline']=max(time.time(),state['deadline'])+extend_seconds
            durable_json(state_path,state)
        rows={}
        predictor=None
        work='COMPLETE'

        def check():
            boundary()
            if time.time()>=state['deadline']:
                raise W.Held('PAUSED_LIMIT','WALL_TIME_LIMIT')
            if shutil.disk_usage(result).free<64*1024**2:
                raise W.Held('PAUSED_DISK','TRANSFER_DISK')

        try:
            for i,(key,case) in enumerate(selected.items(),1):
                check()
                try:
                    path=result/'units'/(key+'.json')
                    if path.exists():
                        _outcome(result,request,key,case)
                        rows[key]='REUSED'
                    else:
                        if predictor is None:
                            predictor=W.Predictor(package,result,None,op,check,predictions=result/'predictions',
                                                  execution_profile=_qualified_profile)
                        arrays=_arrays(package,case)
                        args=dict(fingerprint=case['fingerprint'],source=case['source'],**arrays)
                        pred,_=predictor.run(case['model'],args)
                        _,_,receipt=W.read_prediction(result/'predictions'/pred,pred,
                                                       case['fingerprint']['shape'],with_fields=True)
                        durable_json(path,sealed(dict(schema=RETURN,request=request['id'],case=key,
                                                       prediction=pred,commit=receipt['id'])))
                        rows[key]='COMPLETE'
                except W.Held:
                    raise
                except (ImportError,RuntimeError,*FAILURES) as error:
                    if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                        raise
                    rows[key]=getattr(error,'code','WAIT_CHECK_EXECUTION')
                progress(i,len(selected),case['source']['scene_id'])
        except W.Held as error:
            work=error.state
        except RouteError as error:
            if error.code not in ('CANCELLED','D08_CANCELLED'):
                raise
            work='PAUSED'
        finally:
            if predictor is not None:
                predictor.close()
        complete=sum(v in ('COMPLETE','REUSED') for v in rows.values())
        if work=='COMPLETE' and complete!=len(selected):
            work='PARTIAL' if complete else 'WAIT_INPUTS'
        durable_json(result/'status.json',dict(state=work,request=request['id'],rows=rows,expected=len(selected)))
    return read(result/'status.json')


def execute_qualified(package,result,workspace,profile_id,*,extend_seconds=None):
    """Use the already qualified GPU profile and the common resource lease."""
    from .server.learning_preflight import require_learning_qualification
    from .server.qualification import runtime_inventory
    from .server.resources import admit
    from .server.store import Store

    require(read_request(package)['environment']=='REAL','CHECK_COMPUTE_RUNTIME','GPU нужна для REAL запроса.')
    workspace=Path(workspace).resolve()
    profile=next((p for p in Store(workspace).profiles() if p['id']==profile_id),None)
    require(profile and profile['device']=='cuda' and profile['environment_kind']=='REAL',
            'CHECK_COMPUTE_RUNTIME','Нужен закреплённый профиль проверки REAL моделей.')
    require_learning_qualification(workspace,profile,'CHECK_EXPERIMENT')
    lease,_=admit(workspace,profile,'CHECK_EXPERIMENT')
    try:
        runtime=runtime_inventory(profile)
        return execute(package,result,extend_seconds=extend_seconds,_qualified_runtime=runtime,_qualified_profile=profile)
    finally:
        lease.close()


class SavedPrediction:
    def __init__(self,manifest,labels,record):
        self.key,self.labels=manifest['key'],labels
        self.operator=manifest['binding']['operator']
        origin=('ANALYTICAL_NOT_CPSAM' if self.operator['fixture'] else
                'NATIVE_XY' if manifest['binding']['route']=='XY' else 'ORTHOGONAL_FUSED')
        self.evidence=dict(commit_id=record['id'],files=record['files'],
                           fields_origin=origin if self.operator.get('capture_fields') else None)

    def run(self,model,inputs):
        require(not np.any(self.labels[inputs['support']==0]),'TRANSFER_PROJECTION','Прогноз выходит за опору CHECK.')
        return self.key,self.labels


def _store(root,path,pred,record,shape):
    dest=T.folder(root)/'predictions'/pred
    if not dest.exists():
        dest.parent.mkdir(parents=True,exist_ok=True)
        with TemporaryDirectory(prefix='.check-intake-',dir=dest.parent) as tmp:
            staged=Path(tmp)/'prediction'
            staged.mkdir()
            for name in ('commit.json',*record['files']):
                shutil.copyfile(inside(path,name),staged/name)
                sync(staged/name)
            _,_,actual=W.read_prediction(staged,pred,shape)
            require(actual==record,'CHECK_COMPUTE_RETURN','Прогноз изменился при копировании.')
            sync(staged)
            staged.rename(dest)
            sync(dest.parent)
    else:
        _,_,actual=W.read_prediction(dest,pred,shape)
        require(actual==record,'CHECK_COMPUTE_RETURN','Уже принят другой экземпляр прогноза.')


def _waiting(result,request,key):
    if result is not None and (result/'status.json').is_file():
        value=read(inside(result,'status.json'))
        require(value.get('request')==request['id'],'CHECK_COMPUTE_RETURN','Папка возврата другого запроса.')
        why=value.get('rows',{}).get(key)
        if isinstance(why,str) and why not in ('REUSED','COMPLETE'):
            return why
        if value['state'].startswith('PAUSED'):
            return value['state']
    return 'WAIT_COMPATIBLE_CHECK_PREDICTION'


def accept(root,job,package,result=None,*,boundary=lambda:None,progress=lambda *_:None):
    live=Live(root,job)
    package=Path(package)
    result=Path(result).resolve() if result is not None else None
    request=read_request(package)
    require(request['plan_id']==live.plan['id'] and request['job_id']==live.plan['intent_id']
            and request['experiment_id']==live.plan['experiment_id']
            and request['environment']==live.plan['selection']['environment'],
            'CHECK_COMPUTE_RETURN','Пакет относится к другой матрице CHECK.')
    selected={r['address']:r for r in request['rows']}
    require(set(selected)<=set(live.forms),'CHECK_COMPUTE_RETURN','Неизвестная позиция в матрице.')
    outcomes=Counter()
    with W.owner(T.folder(live.root),'writer.lock'):
        rows=_rows(live)
        proven=OrderedDict()
        pending=[]
        for i,((addr,(spec,slot,model,held)),row) in enumerate(zip(live.forms.items(),rows,strict=True),1):
            item=selected.get(addr)
            if not item or (item['state']=='MEASURED' and row['cell']):
                continue
            boundary()
            try:
                require(all(item[k]==spec[k] for k in ('project_id','scene_id','target','model_id','mode','level','weights_sha256')),
                        'CHECK_COMPUTE_RETURN','Чужая позиция или версия весов.')
                if item['state']=='HELD':
                    why=held or item['reason']
                    if not row['cell']:
                        row.update(state='HELD',reason=why)
                        outcomes[why]+=1
                    continue
                live.verify(addr)
                if cell:=_prior(live,row,addr,spec,slot,model):
                    row.update(cell=cell,state='MEASURED',reason=None)
                    outcomes['REUSED']+=1
                    continue
                require(item['state']!='MEASURED','WAIT_CHECK_ARTIFACT','Сохранённая оценка недоступна.')
                key=item['case']
                case=request['cases'][key]
                args=live.inputs(addr,boundary)
                require(case['fingerprint']==W.prediction_input(model,args['fingerprint'])['input']
                        and _input_key(model,args['fingerprint'])==key,
                        'CHECK_COMPUTE_RETURN','Изменились W/RAW, сетка или профиль.')
                if key not in proven:
                    if case['reuse']:
                        pred=case['reuse']['key']
                        path=T.folder(live.root)/'predictions'/pred
                        manifest,labels,record=W.read_prediction(path,pred,case['fingerprint']['shape'])
                        require(record['id']==case['reuse']['commit'] and
                                _compatible(manifest,model,args['fingerprint'],request['environment']),
                                'CHECK_COMPUTE_RETURN','Сохранённый прогноз изменился.')
                    else:
                        if result is None or not inside(result,'units/'+key+'.json').is_file():
                            raise RouteError(_waiting(result,request,key),'Эта часть ещё не получена.')
                        path,manifest,labels,record=_outcome(result,request,key,case)
                        _store(live.root,path,manifest['key'],record,case['fingerprint']['shape'])
                    proven[key]=SavedPrediction(manifest,labels,record)
                    if len(proven)>2:
                        proven.popitem(last=False)
                cell=W._computed(live.root,live.job,live.plan,model,spec,args,proven[key],boundary)
                require(W.matches(cell,slot,model,spec,live.plan),'CHECK_COMPUTE_RETURN','Оценка другой ячейки.')
                pending.append((addr,slot,cell))
                row.update(cell=cell,state='MEASURED',reason=None)
                outcomes['ACCEPTED']+=1
            except FAILURES as error:
                if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                    raise
                why=getattr(error,'code','WAIT_CHECK_ARTIFACT')
                outcomes[why]+=1
                if not row['cell']:
                    row.update(state='HELD',reason=held or why)
            progress(i,len(rows),str(spec['scene_id']))
        live.finish(boundary)
        for addr,slot,cell in pending:
            durable_json(live.job/'accepted'/(addr+'.json'),dict(slot=addr,cell_key=cell['key'],id=cell['id']))
            durable_json(live.job/'looks'/(slot['id']+'.json'),dict(slot_id=slot['id'],source_id=slot['source']['id']))
        complete=sum(r['cell'] is not None for r in rows)
        snapshot=Results.publish(live.job,live.plan,rows,'COMPLETE' if complete==len(rows) else
                                 'PARTIAL' if complete else 'WAIT_INPUTS')
    return dict(snapshot=snapshot,counts=dict(outcomes))


def main():
    import argparse

    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    build=commands.add_parser('prepare')
    build.add_argument('experiment')
    build.add_argument('job')
    build.add_argument('destination')
    build.add_argument('--cell',action='append')
    work=commands.add_parser('compute')
    work.add_argument('package')
    work.add_argument('result')
    work.add_argument('--extend-seconds',type=int)
    work.add_argument('--workspace')
    work.add_argument('--profile')
    receive=commands.add_parser('accept')
    receive.add_argument('experiment')
    receive.add_argument('job')
    receive.add_argument('package')
    receive.add_argument('result',nargs='?')
    args=parser.parse_args()
    if args.command=='prepare':
        print(prepare(args.experiment,args.job,selected=args.cell,destination=args.destination)['package'])
    elif args.command=='compute':
        require(bool(args.workspace)==bool(args.profile),'CHECK_COMPUTE_RUNTIME','Укажите workspace и профиль вместе.')
        if args.profile:
            result=execute_qualified(args.package,args.result,args.workspace,args.profile,extend_seconds=args.extend_seconds)
        else:
            result=execute(args.package,args.result,extend_seconds=args.extend_seconds)
        print(result)
    else:
        value=accept(args.experiment,args.job,args.package,args.result)
        print(value['snapshot']['id'],value['counts'])


if __name__=='__main__':
    main()
