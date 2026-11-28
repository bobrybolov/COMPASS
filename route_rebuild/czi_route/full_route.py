"""Sequential full CPSAM workflow with disk checkpoints and owned child fences."""
from __future__ import annotations

import fcntl,html,json,os,shutil,signal,subprocess,sys,time,uuid
from pathlib import Path

import numpy as np

from .core import RouteError,atomic_json,atomic_bytes,file_hash,identity,MODEL_SHA256
from .full_cellpose import inference_profile,LIBRARY_PINS
from .training_math import BalancedSampler
from .synthetic_3d import select_dose

SCHEMA='czi-route.full-cellpose-synthetic/1'
SCOPE='FULL_CELLPOSE_SYNTHETIC_ONLY'
FOLDS={'A_to_B':('SYNTH_A','SYNTH_B'),'B_to_A':('SYNTH_B','SYNTH_A')}


def read(path):return json.loads(Path(path).read_text())


def code_hashes():
    return {n:file_hash(Path(__file__).with_name(n)) for n in ['full_cellpose.py','full_route.py','full_step.py',
             'full_route_data.py','training_runtime.py','training_math.py','training_plan.py','flow_targets.py',
             'synthetic_3d.py','synthetic_route.py','sections.py','core.py']}


def memory_state():
    return {k:int(v.split()[0])*1024 for k,v in (line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())
            if v.strip().endswith('kB')}


def persist_flow(root,flow):
    key=identity(flow);path=root/'workflow'/(key+'.json')
    if not path.exists():atomic_json(path,flow)
    if identity(read(path))!=key:raise RouteError('RECOVERY_BLOCKED','Повреждено поколение workflow.')
    atomic_json(root/'latest.json',{'file':str(path.relative_to(root)),'identity':key,'plan_sha256':flow['plan_sha256']})
    atomic_json(root/'flow.json',flow)
    return key


def load_flow(root,plan_hash):
    pointer=read(root/'latest.json');path=(root/pointer['file']).resolve()
    if not path.is_relative_to(root):raise RouteError('RECOVERY_BLOCKED','Некорректный workflow pointer.')
    flow=read(path)
    if identity(flow)!=pointer['identity'] or flow['plan_sha256']!=plan_hash or pointer['plan_sha256']!=plan_hash:
        raise RouteError('RECOVERY_BLOCKED','Не совпала идентичность workflow/плана.')
    return flow


def create_full_route(directory,base_checkpoint,*,seed=42,cycles=2,clip=True,microbatch=1,threads=2,wall_seconds=7000):
    if (type(seed) is not int or not 0<=seed<=2**31-1024 or type(cycles) is not int or not 1<=cycles<=2
        or type(clip) is not bool or microbatch!=1 or type(threads) is not int or threads not in (1,2,3,4)
        or not 60<=wall_seconds<=21600):
        raise RouteError('FULL_CELLPOSE_PLAN','Полный CPU-профиль: 1–2 проверки, microbatch 1, явные seed/clipping/CPU.')
    directory=Path(directory)/'training'/'full_cellpose_routes'/str(uuid.uuid4());directory.mkdir(parents=True,exist_ok=False)
    checkpoint=Path(base_checkpoint).expanduser().resolve(strict=True)
    plan={'schema':SCHEMA,'scope':SCOPE,'run_id':directory.name,'model_kind':'FULL_CPSAM_V2',
          'seed':seed,'cycles':cycles,'clip':clip,'microbatch':1,'threads':threads,
          'wall_seconds':wall_seconds,'deadline_unix':time.time()+wall_seconds,
          'base_checkpoint':str(checkpoint),'base_checkpoint_sha256':MODEL_SHA256,'code':code_hashes(),
          'inference_profile':inference_profile(),'library_pins':LIBRARY_PINS,
          'exposure_unit':'ONE_BALANCED_OPTIMIZER_UPDATE','M':16,'bounded_exposure_not_P08_convergence':True,
          'resources':{'residency':'ONE_MODEL_OPTIMIZER_PER_CHILD','activation_checkpointed_blocks':24,
              'RSS_limit_bytes':6*1024**3,'swap_limit_bytes':2*1024**3,'minimum_available_bytes':256*1024**2,
              'minimum_free_disk_bytes':50*1024**3,'dtype':'float32','AMP':False},
          'optimizer':{'name':'AdamW','weight_decay':.1,'betas':[.9,.999],'eps':1e-8,'gradient_clip':1.,
              'warmup_start_lr':1e-6,'peak_lr':1e-5,'warmup_updates':16,'effective_inner_batch':3,'effective_final_batch':6},
          'real_data_access':False,'human_GT_access':False,'CHECK_access':'FORBIDDEN','scientific_model_C':False}
    atomic_json(directory/'plan.json',plan);atomic_json(directory/'control.json',{'intent':'RUN','sequence':0})
    persist_flow(directory,{'phase':'PREPARE','completed':[],'dataset_sha256':None,'baseline':{},
        'updates':{'A_to_B':0,'B_to_A':0,'FINAL':0},'checkpoints':{},'events':[],'steps':[],
        'selection':None,'application':None,'samplers':{},'pending':None,'plan_sha256':file_hash(directory/'plan.json')})
    atomic_json(directory/'run.json',{'run_id':directory.name,'state':'PENDING','phase':'PREPARE','updates':{},
        'scientific_model_C':False,'model_kind':'FULL_CPSAM_V2','scope':SCOPE})
    return directory


def _validate_outputs(root,result):
    value=result['value']
    if value.get('checkpoint'):
        d=value['checkpoint'];p=(root/d['file']).resolve()
        if not p.is_relative_to(root) or file_hash(p)!=d['sha256']:
            raise RouteError('RECOVERY_BLOCKED','Не совпал новый full-model checkpoint.')
    if value.get('prediction_file'):
        p=(root/value['prediction_file']).resolve()
        if not p.is_relative_to(root) or file_hash(p)!=value['prediction_sha256']:
            raise RouteError('RECOVERY_BLOCKED','Повреждён новый 3D-результат.')


def _owned_step(root,plan,request,progress,on_pending):
    """No replay. Child terminal receipt + hashes are needed before workflow commit."""
    folder=root/'attempts'/str(uuid.uuid4());folder.mkdir(parents=True,exist_ok=False)
    atomic_json(folder/'request.json',request)
    on_pending({'attempt':str(folder.relative_to(root)),'request_sha256':identity(request)})
    command=[sys.executable,'-B','-m','czi_route.full_step',str(folder/'request.json')]
    environment=dict(os.environ,MALLOC_ARENA_MAX='2',OMP_NUM_THREADS=str(plan['threads']),MKL_NUM_THREADS=str(plan['threads']),OPENBLAS_NUM_THREADS='1')
    started=time.monotonic();samples=[];reason=None;last_progress=None
    with (folder/'worker.log').open('w') as log:
        child=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,env=environment)
        atomic_json(folder/'owner.json',{'pid':child.pid,'parent_pid':os.getpid(),'started_at':time.time(),'request_hash':identity(request)})
        try:
            while child.poll() is None:
                try:
                    proc={k:int(v.split()[0])*1024 for k,v in (line.split(':',1) for line in (Path('/proc')/str(child.pid)/'status').read_text().splitlines() if ':' in line) if v.strip().endswith('kB')}
                except FileNotFoundError:continue
                system=memory_state();row={'seconds':time.monotonic()-started,'RSS':proc.get('VmRSS',0),
                    'swap':proc.get('VmSwap',0),'available':system['MemAvailable']};samples.append(row)
                limits=plan['resources']
                if time.time()>=plan['deadline_unix']:reason='TIME_LIMIT'
                elif row['RSS']>limits['RSS_limit_bytes']:reason='RSS_LIMIT'
                elif row['swap']>limits['swap_limit_bytes']:reason='SWAP_LIMIT'
                elif row['available']<limits['minimum_available_bytes']:reason='SYSTEM_RESERVE_LIMIT'
                if reason:
                    child.terminate()
                    try:child.wait(timeout=15)
                    except subprocess.TimeoutExpired:child.kill();child.wait(timeout=5)
                    break
                if (folder/'progress.json').exists():
                    view=read(folder/'progress.json')
                    current=(view.get('stage'),view.get('forward_calls'))
                    if current!=last_progress:
                        if progress:progress(0,0,request['operation']+' · '+str(view.get('stage'))+' · проходов сети '+str(view.get('forward_calls',0)))
                        last_progress=current
                time.sleep(.2)
        finally:
            if child.poll() is None:child.terminate();child.wait(timeout=15)
    guardian={'child_exit':child.returncode,'guard_stop':reason,'seconds':time.monotonic()-started,
        'max_RSS':max([s['RSS'] for s in samples] or [0]),'max_swap':max([s['swap'] for s in samples] or [0]),
        'minimum_available':min([s['available'] for s in samples] or [0]),'request_sha256':identity(request)}
    atomic_json(folder/'guardian.json',guardian)
    if reason:raise RouteError('FULL_CELLPOSE_RESOURCE_LIMIT','Рабочий процесс остановлен своим ограничителем.',reason=reason,attempt=str(folder))
    if child.returncode!=0 or not (folder/'result.json').exists():
        detail=read(folder/'result.json') if (folder/'result.json').exists() else {}
        raise RouteError('FULL_CELLPOSE_STEP_FAILED','Полный модельный этап завершился с ошибкой.',attempt=str(folder),result=detail)
    result=read(folder/'result.json');_validate_outputs(root,result)
    return {'attempt':str(folder.relative_to(root)),'result_sha256':file_hash(folder/'result.json'),
            'result':result['value'],'guardian':guardian}


def _report(root,plan,flow):
    from PIL import Image
    from .full_route_data import compact_normalization
    application=flow['application'];v={}
    with np.load(root/'SYNTH_APPLY.npz',allow_pickle=False) as a:v={n:a[n] for n in a.files}
    image,_=compact_normalization(v,plan['clip'])
    with np.load(root/application['prediction_file'],allow_pickle=False) as a:pred=a['labels']
    palette=np.array([[0,0,0],[50,190,160],[245,180,50],[170,110,220],[100,160,240]],np.uint8)
    panels=[]
    for z in range(3):
        grey=np.repeat((np.clip(image[z],0,1)*255).astype(np.uint8)[...,None],3,axis=2)
        panels.append(np.concatenate([grey,palette[v['labels'][2+z]%len(palette)],palette[pred[z]%len(palette)]],axis=1))
    import io
    stream=io.BytesIO();Image.fromarray(np.concatenate(panels)).resize((480,480),Image.Resampling.NEAREST).save(stream,format='PNG')
    atomic_bytes(root/'preview.png',stream.getvalue())
    payload={'schema':SCHEMA,'scope':SCOPE,'run_id':plan['run_id'],'plan':plan,'baseline':flow['baseline'],
       'validation_events':flow['events'],'selection':flow['selection'],'updates':flow['updates'],
       'steps':flow['steps'],'application':application,'full_Cellpose_training':'ACTUALLY_EXECUTED_ON_SYNTHETIC_DATA',
       'scientific_model_C':False,'human_GT_used':False,'real_CZI_used':False,'CHECK_access':'FORBIDDEN',
       'scientific_qualification':'NOT_ESTABLISHED','bounded_exposure_not_convergence':True,
       'final_model':application['final_model']}
    atomic_json(root/'report.json',payload);atomic_json(root/'final_model.json',application['final_model'])
    rows=''.join('<tr><td>'+str(e['updates'])+'</td><td>'+str(e['updates']/16)+
        '</td>'+''.join(f"<td>{e['folds'][f]['AP50']:.3f} / {e['folds'][f]['AP75']:.3f}</td>" for f in FOLDS)+'</tr>' for e in flow['events'])
    metric=application['metrics'];selection=flow['selection']
    maxrss=max(s['guardian']['max_RSS'] for s in flow['steps'])/1024**3
    content=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><title>Полный Cellpose — синтетический 3D-цикл</title>
<style>body{{font:15px sans-serif;color:#234;margin:20px}}td,th{{padding:7px;border:1px solid #ccd}}table{{border-collapse:collapse}}</style>
<h1>Полный Cellpose: цикл завершён</h1><p><b>cpsam_v2 / SAM ViT-L, CPU float32, все 24 блока. Только синтетические 3D-данные.</b></p>
<p>Запуск {html.escape(plan['run_id'])}. Человеческая разметка и реальные CZI не использованы. Научная модель C не зарегистрирована.</p>
<p>Одновременно размещалась одна модель; microbatch 1, batches 3/6. Фактический пик RSS до {maxrss:.2f} GiB.</p>
<h2>Полная 3D-проверка штатной динамикой Cellpose</h2><table><tr><th>Updates/fold</th><th>Доля M=16</th><th>A→B AP50/AP75</th><th>B→A AP50/AP75</th></tr>{rows}</table>
<p>Выбрано {selection['updates_per_source']} updates/source, {selection['state']}. Это ограниченная техническая экспозиция; сходимость P08 не установлена.</p>
<h2>Новое финальное обучение и применение</h2><p>Исходные cpsam_v2, новый AdamW, обе TRAIN. Финальные веса сохранены и повторно загружены для применения к отдельному SYNTH_APPLY.
AP50={metric['AP50']}; AP75={metric['AP75']}. Предсказанных объектов: {metric['predicted_instances']}; эталонных: {metric['positive_instances']}; совпадений по порогу AP50: {metric['counts']['AP50']['TP']}.</p>
<p>Слева — вход, в центре — синтетическая истина, справа — предсказание; строки acquired Z 2, 3, 4.</p>
<img src="preview.png" width="400" height="400"><p><a href="final_model.json">Карточка полной модели</a> · <a href="report.json">Полный JSON-отчёт</a></p></html>'''
    atomic_bytes(root/'report.html',content.encode())
    return {name:file_hash(root/name) for name in ['report.json','report.html','preview.png','final_model.json']}


def execute_full_route(request,progress=None):
    root=Path(request['run_directory']).resolve();plan=read(root/'plan.json');plan_hash=file_hash(root/'plan.json')
    if plan.get('schema')!=SCHEMA or plan.get('code')!=code_hashes() or plan.get('scope')!=SCOPE:
        raise RouteError('RECOVERY_BLOCKED','Не совпадает полный план, код или область запуска.')
    lock=(root/'owner.lock').open('a+b')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:lock.close();raise RouteError('TRAIN_RUN_OWNED','Полный запуск уже выполняется.')
    flow=load_flow(root,plan_hash)
    def status(state='RUNNING'):
        if state=='CANCELLED':flow['cancelled']=True
        generation=persist_flow(root,flow)
        value={'run_id':plan['run_id'],'state':state,'phase':flow['phase'],'updates':flow['updates'],
            'completed_stages':flow['completed'],'validation_pairs':len(flow['events']),'selection':flow['selection'],
            'application':flow['application'],'model_kind':'FULL_CPSAM_V2','scope':SCOPE,'scientific_model_C':False,
            'checkpoint_generation':generation,'pid':os.getpid()}
        atomic_json(root/'run.json',value);atomic_json(root/'view.json',{'events':flow['events']});return value
    def boundary():
        intent=read(root/'control.json')['intent']
        return 'CANCELLED' if intent=='CANCEL' or flow.get('cancelled') else 'PAUSED' if intent=='PAUSE' else 'LIMIT_WALL_TIME' if time.time()>=plan['deadline_unix'] else None
    def advance(phase):
        flow['completed'].append(flow['phase']);flow['phase']=phase;status()
    def step(operation,source,**extra):
        base={'operation':operation,'scope':SCOPE,'run_directory':str(root),'source':source,
              'role':'DEMO_TRAIN' if source!='SYNTH_APPLY' else 'ENGINEERING_APPLY',
              'threads':plan['threads'],'seed':plan['seed'],'clip':plan['clip'],'base_checkpoint':plan['base_checkpoint'],
              'plan_sha256':plan_hash,'dataset_sha256':flow['dataset_sha256'],'inference_profile':plan['inference_profile'],
              'code':plan['code']}
        base.update(extra)
        request_hash=identity(base)
        for finished in flow['steps']:
            if finished.get('request_sha256')==request_hash:
                _validate_outputs(root,{'value':finished['result']});return finished['result']
        pending=flow.get('pending')
        if pending:
            if pending['request_sha256']!=request_hash:raise RouteError('RECOVERY_BLOCKED','Ожидающий шаг относится к другой экспозиции.')
            folder=root/pending['attempt'];terminal=folder/'result.json'
            if terminal.exists() and read(terminal).get('state')=='COMPLETE':
                value=read(terminal);_validate_outputs(root,value)
                guardian=read(folder/'guardian.json') if (folder/'guardian.json').exists() else {
                    'child_exit':0,'guard_stop':None,'seconds':value['seconds'],
                    'max_RSS':value['value'].get('max_RSS_bytes',0),'terminal_source':'RECONCILED_CHILD_RECEIPT'}
                result={'attempt':pending['attempt'],'result_sha256':file_hash(terminal),'result':value['value'],'guardian':guardian}
            else:
                owner=read(folder/'owner.json') if (folder/'owner.json').exists() else read(folder/'started.json') if (folder/'started.json').exists() else None
                if owner:
                    proc=Path('/proc')/str(owner['pid'])/'cmdline'
                    if proc.exists() and str(folder/'request.json').encode() in proc.read_bytes():
                        raise RouteError('FULL_STEP_STILL_RUNNING','Исходный шаг ещё выполняется; повтор не разрешён.')
                if not (folder/'guardian.json').exists() and not terminal.exists():
                    raise RouteError('RECOVERY_BLOCKED','Исходный результат не подтверждён; новый шаг не запускается.')
                flow.setdefault('failed_attempts',[]).append(pending);flow['pending']=None;persist_flow(root,flow)
                result=None
        else:result=None
        if result is None:
            def save_pending(value):flow['pending']=value;persist_flow(root,flow)
            result=_owned_step(root,plan,base,progress,save_pending)
        result['request_sha256']=request_hash;flow['steps'].append(result);flow['pending']=None;persist_flow(root,flow)
        return result['result']
    try:
        if flow['plan_sha256']!=plan_hash:raise RouteError('RECOVERY_BLOCKED','Изменился сохранённый план.')
        if file_hash(Path(plan['base_checkpoint']))!=MODEL_SHA256:raise RouteError('MODEL_LOAD_MISMATCH','Изменились исходные cpsam_v2.')
        if shutil.disk_usage(root).free<plan['resources']['minimum_free_disk_bytes']:
            raise RouteError('FULL_MODEL_DISK_CAPACITY','Для безопасного streaming checkpoint нужно не менее 50 GiB свободного места.')
        if memory_state()['MemAvailable']<4*1024**3:
            raise RouteError('FULL_MODEL_MEMORY_CAPACITY','Перед стартом полного CPU-профиля нужно не менее 4 GiB доступной RAM.')
        for descriptor in flow['checkpoints'].values():
            if file_hash(root/descriptor['file'])!=descriptor['sha256']:raise RouteError('RECOVERY_BLOCKED','Изменился full checkpoint.')
        if flow['phase']=='COMPLETE':
            for name,digest in flow['report_hashes'].items():
                if file_hash(root/name)!=digest:raise RouteError('RECOVERY_BLOCKED','Изменился завершённый отчёт.')
            return status('CANCELLED' if boundary()=='CANCELLED' else 'COMPLETE')
        status()
        while flow['phase']!='COMPLETE':
            interrupted=boundary()
            if interrupted:return status(interrupted)
            phase=flow['phase']
            if progress:progress(0,0,'Полный Cellpose · '+phase)
            if phase=='PREPARE':
                value=step('PREPARE','SYNTH_A');flow['dataset_sha256']=value['dataset_sha256']
                dataset=read(root/'dataset.json')
                flow['samplers']={name:BalancedSampler(dataset['pools'],plan['seed'],[a]).state() for name,(a,_) in FOLDS.items()}
                advance('BASELINE')
            elif phase=='BASELINE':
                for source in ['SYNTH_A','SYNTH_B']:
                    if source not in flow['baseline']:
                        flow['baseline'][source]=step('EVAL',source)['metrics'];status()
                        if boundary():break
                if len(flow['baseline'])==2:advance('INNER')
            elif phase in ('INNER','FINAL'):
                names=list(FOLDS) if phase=='INNER' else ['FINAL']
                goal=plan['cycles'] if phase=='INNER' else flow['selection']['updates_per_source']
                name=min(names,key=lambda n:flow['updates'][n]);update=flow['updates'][name]
                if phase=='INNER' and flow['updates']['A_to_B']==flow['updates']['B_to_A'] and update and len(flow['events'])<update:
                    folds={}
                    for n,(a,b) in FOLDS.items():
                        value=step('EVAL',b,checkpoint=flow['checkpoints'][n])
                        folds[n]=dict(value['metrics'],gradient_source=a,validation_source=b,role='DEMO_TRAIN',
                            checkpoint=flow['checkpoints'][n]['sha256'],model_tensor_sha256=value['model_tensor_sha256'])
                    event={'updates':update,'cycle':update,'space':'ACQUIRED_CORE_3D','folds':folds,
                           'score':sum(v['AP50'] for v in folds.values())/2,'exposure_fraction_of_M':update/16}
                    event['id']=identity(event);flow['events'].append(event);status()
                if min(flow['updates'][n] for n in names)>=goal:
                    advance('SELECT' if phase=='INNER' else 'APPLY');continue
                sampler=flow['samplers'][name]
                gradients=[FOLDS[name][0]] if name!='FINAL' else ['SYNTH_A','SYNTH_B']
                lr=1e-6+(1e-5-1e-6)*update/15 if update<16 else 1e-5
                value=step('TRAIN',gradients[0],checkpoint=flow['checkpoints'].get(name),sampler=sampler,
                           expected_update=update,gradient_sources=gradients,seed=plan['seed']+(name=='FINAL'),lr=lr)
                flow['checkpoints'][name]=value['checkpoint'];flow['updates'][name]=value['update'];flow['samplers'][name]=value['sampler'];status()
            elif phase=='SELECT':
                flow['selection']=select_dose(flow['events'],flow['baseline'])
                dataset=read(root/'dataset.json');flow['samplers']['FINAL']=BalancedSampler(dataset['pools'],plan['seed']+1).state()
                advance('FINAL')
            elif phase=='APPLY':
                flow['application']=step('APPLY','SYNTH_APPLY',checkpoint=flow['checkpoints']['FINAL']);advance('REPORT')
            elif phase=='REPORT':
                flow['report_hashes']=_report(root,plan,flow);advance('COMPLETE')
            else:raise RouteError('RECOVERY_BLOCKED','Неизвестный этап полного маршрута.')
        return status(boundary() or 'COMPLETE')
    except BaseException as error:
        value=status('FAILED');value['error']=error.as_dict() if isinstance(error,RouteError) else {'code':type(error).__name__,'message':str(error)}
        atomic_json(root/'run.json',value);atomic_json(root/'failures'/(str(uuid.uuid4())+'.json'),value);raise
    finally:fcntl.flock(lock,fcntl.LOCK_UN);lock.close()
