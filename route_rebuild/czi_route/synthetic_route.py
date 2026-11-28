"""Owned, recoverable synthetic 3D training-to-application rehearsal.

This deliberately small engineering model/profile cannot produce product C.
Only files inside this run are read; no real image/reference/CHECK entry point.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import html
import io
import json
import os
from pathlib import Path
import time
import uuid

import numpy as np
from scipy import ndimage

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity
from .sections import SectionGeometry, extract_section, ORIENTATIONS
from .synthetic_3d import phantom, normalized_core, instance_metrics, select_dose
from .training_math import BalancedSampler, d4
from .training_runtime import optimizer_for, balanced_update, torch_runtime, _save_checkpoint, load_checkpoint

SCHEMA = 'czi-route.synthetic-3d-route/1'
SCOPE = 'SYNTHETIC_ENGINEERING_ONLY'
STAGES = ['PREPARE','BASELINE','INNER','SELECT','FINAL','APPLY','REPORT','COMPLETE']
SOURCES = ['SYNTH_A','SYNTH_B']
FOLDS = {'A_to_B':('SYNTH_A','SYNTH_B'), 'B_to_A':('SYNTH_B','SYNTH_A')}


def code_hashes():
    return {name:file_hash(Path(__file__).with_name(name)) for name in
            ['synthetic_route.py','synthetic_3d.py','sections.py','training_plan.py']}


def _json(path):
    return json.loads(Path(path).read_text())


def _npz(path, arrays):
    stream = io.BytesIO();np.savez_compressed(stream,**arrays);atomic_bytes(path,stream.getvalue())


def tensor_identity(state):
    h = hashlib.sha256()
    for name,tensor in sorted(state.items()):
        a=tensor.detach().cpu().contiguous().numpy()
        h.update(name.encode());h.update(str((a.shape,str(a.dtype))).encode());h.update(a.tobytes())
    return h.hexdigest()


def miniature_model():
    import torch
    net=torch.nn.Conv2d(3,3,1)
    with torch.no_grad():
        net.weight.zero_();net.bias.zero_();net.weight[2,0,0,0]=1.;net.bias[2]=-.75
    return net


def create_route(project_directory, *, seed=42, cycles=3, clip=True, microbatch=1, threads=1, wall_seconds=1800):
    if (type(seed) is not int or not 0<=seed<=2**31-1024 or type(cycles) is not int or not 1<=cycles<=8
            or type(clip) is not bool or type(microbatch) is not int or microbatch not in (1,2,3)
            or type(threads) is not int or threads not in (1,2,3,4)
            or type(wall_seconds) is not int or not 1<=wall_seconds<=21600):
        raise RouteError('SYNTHETIC_PLAN', 'Нужны явные seed, 1–8 циклов, clipping, CPU и ограничение времени.')
    directory=Path(project_directory)/'training'/'synthetic_routes'/str(uuid.uuid4())
    directory.mkdir(parents=True,exist_ok=False)
    plan={'schema':SCHEMA, 'run_id':directory.name, 'scope':SCOPE, 'seed':seed, 'cycles':cycles,
          'clip':clip,'microbatch':microbatch,'threads':threads,'deadline_unix':time.time()+wall_seconds,
          'wall_seconds':wall_seconds,'code':code_hashes(),
          'model_kind':'MINIATURE_CONV1X1_NOT_CELLPOSE', 'real_data_access':False,
          'scientific_model_C':False, 'normalization':{'domain':'CORE_PLUS_OBSERVED_HALO_2',
              'quantiles':[1,99.8],'method':'linear_float64','clip':clip,'internal_normalize':False},
          'profile':{'route':'ENGINEERING_ORTHOGONAL_LOGIT_MEAN_CC6','threshold_logit':0.,
                     'min_size_voxels':8,'spacing_zyx_um':[2.,1.,1.], 'core_source_z':list(range(2,11)),
                     'model_input_channels':['normalized_target','ZERO','ZERO'], 'P04_qualification':False},
          'optimizer':{'name':'AdamW','warmup_start':.001,'peak_lr':.01,'weight_decay':.1,
                       'gradient_norm_clip':1.,'scientific_P08_numeric_qualification':False},
          'dose_policy':'BOUNDED_SYNTHETIC_EARLIEST_NEAR_BEST', 'CHECK_access':'FORBIDDEN'}
    atomic_json(directory/'plan.json',plan)
    atomic_json(directory/'control.json',{'intent':'RUN','sequence':0})
    atomic_json(directory/'run.json',{'run_id':directory.name,'schema':SCHEMA,'scope':SCOPE,'state':'PENDING',
                'phase':'PREPARE','updates':{},'plan_sha256':file_hash(directory/'plan.json'),
                'engineering_only':True,'scientific_model_C':False})
    return directory


def _prepare(directory, plan, progress):
    import torch
    from cellpose import dynamics
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    if file_hash(Path(dynamics.__file__))!=CELLPOSE_DYNAMICS_SHA256:
        raise RouteError('FLOW_BACKEND_MISMATCH','Изменился закреплённый генератор Cellpose flows.')
    volumes={};manifest={'schema':SCHEMA,'scope':SCOPE,'sources':{},'pools':[],'sections':{},
                        'negative_sections':0,'flow_before_padding':True,'CHECK_access':'FORBIDDEN',
                        'human_annotation_access':False,'flow_dynamics_sha256':CELLPOSE_DYNAMICS_SHA256}
    tiles={};total=2*(9+32+32);done=0
    for index,source in enumerate(SOURCES+['SYNTH_APPLY']):
        volume=phantom(plan['seed']+index*101)
        path=directory/(source+'.npz');_npz(path,volume)
        image,norm=normalized_core(volume,plan['clip'])
        geometry=SectionGeometry(tuple(image.shape),(2.,1.,1.),tuple(range(2,11)))
        role='DEMO_TRAIN' if source in SOURCES else 'ENGINEERING_APPLY'
        manifest['sources'][source]={'file':path.name,'sha256':file_hash(path),'role':role,
                    'normalization':norm,'geometry':geometry.manifest(),'truth_class':'SYNTHETIC_NOT_HUMAN_GT'}
        if source not in SOURCES:continue
        for orientation in ORIENTATIONS:
            pool=[]
            for section_index in range(geometry.count(orientation)):
                section=extract_section(image,volume['labels'][2:11],volume['support'][2:11],geometry,orientation,section_index)
                canonical=dynamics.labels_to_flows([section.labels.copy()],files=None,device=torch.device('cpu'),
                                  redo_flows=True,niter=None,return_flows=True)[0]
                if canonical.shape!=(4,*section.image.shape) or not np.isfinite(canonical).all():
                    raise RouteError('FLOW_TARGET_OUTPUT','Некорректные full-section flows.')
                key=f'{source}_{orientation}_{section_index:03d}';pool.append(key)
                tiles[key+'_image']=section.image;tiles[key+'_labels']=section.labels
                tiles[key+'_flow']=canonical[2:].astype(np.float32)
                manifest['sections'][key]={'source':source,'orientation':orientation,'index':section_index,
                    'shape':list(section.image.shape),'negative':not bool(section.labels.any()),'mapping':section.mapping}
                manifest['negative_sections']+=not bool(section.labels.any())
                done+=1
                if progress:progress(done,total,'Синтетический 3D: сечения и свежие потоки полного сечения')
            manifest['pools'].append({'source':source,'orientation':orientation,'role':role,'tiles':pool})
    _npz(directory/'tiles.npz',tiles)
    manifest['tiles_sha256']=file_hash(directory/'tiles.npz')
    manifest['M']=max(len(p['tiles']) for p in manifest['pools'])
    atomic_json(directory/'dataset.json',manifest)
    return manifest


def _verify_data(directory, manifest, expected=None):
    digest=file_hash(directory/'dataset.json')
    if expected is not None and digest!=expected:
        raise RouteError('RECOVERY_BLOCKED','Изменился dataset manifest относительно checkpoint.')
    for row in list(manifest['sources'].values())+[{'file':'tiles.npz','sha256':manifest['tiles_sha256']}]:
        path=(directory/row['file']).resolve()
        if not path.is_relative_to(directory) or file_hash(path)!=row['sha256']:
            raise RouteError('RECOVERY_BLOCKED','Изменился синтетический вход или его контрольная сумма.')
    if set(manifest['sources'])!=set(SOURCES+['SYNTH_APPLY']) or any(
            p['source'] not in SOURCES or p['role']!='DEMO_TRAIN' for p in manifest['pools']):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','В sampler допускаются только две синтетические TRAIN.')
    return digest


def _volume(directory,manifest,source):
    row=manifest['sources'][source]
    with np.load(directory/row['file'],allow_pickle=False) as a:return {k:a[k] for k in ('W','labels','support')}


def _verify_sealed(directory,artifacts):
    for name,digest in artifacts.items():
        path=(directory/name).resolve()
        if not path.is_relative_to(directory) or file_hash(path)!=digest:
            raise RouteError('RECOVERY_BLOCKED','Изменился закреплённый артефакт запуска.',artifact=name)


def _tile(arrays, item):
    key=item['tile'];a=arrays[key+'_image'];h,w=a.shape
    image=np.zeros((3,256,256),np.float32);image[0,:h,:w]=a
    labels=np.zeros((256,256),np.uint32);labels[:h,:w]=arrays[key+'_labels']
    support=np.zeros((256,256),np.uint8);support[:h,:w]=1
    flow=np.zeros((2,256,256),np.float32);flow[:,:h,:w]=arrays[key+'_flow']
    return d4(image,labels,support,flow,item['augmentation'])


def predict_volume(net, image):
    """Inference consumes image only, never truth; three full orientations → ZYX."""
    import torch
    geometry=SectionGeometry(tuple(image.shape),(2.,1.,1.),tuple(range(2,11)))
    labels=np.zeros(image.shape,np.uint32);support=np.ones(image.shape,np.uint8)
    sums=np.zeros(image.shape,np.float64);net.eval()
    with torch.inference_mode():
        for orientation in ORIENTATIONS:
            for i in range(geometry.count(orientation)):
                section=extract_section(image,labels,support,geometry,orientation,i)
                inputs=np.zeros((1,3,*section.image.shape),np.float32);inputs[0,0]=section.image
                logits=net(torch.from_numpy(inputs))[0,2].cpu().numpy()
                if not np.isfinite(logits).all():raise RouteError('FAILED_NUMERICAL','Неконечный 3D inference.')
                if orientation=='YX':sums[i]+=logits
                else:
                    acquired=np.stack([np.interp(np.arange(image.shape[0]),geometry.z_coordinates,logits[:,j])
                                       for j in range(logits.shape[1])],axis=1)
                    if orientation=='ZX':sums[:,i,:]+=acquired
                    else:sums[:,:,i]+=acquired
    logits=(sums/3).astype(np.float32)
    components,_=ndimage.label(logits>0,structure=ndimage.generate_binary_structure(3,1))
    counts=np.bincount(components.ravel());small=np.flatnonzero(counts<8)
    components[np.isin(components,small)]=0
    # Retain sparse component IDs; a missing/empty prediction is still a valid array.
    return logits,components.astype(np.uint32)


def _evaluate(net,directory,manifest,source,plan):
    volume=_volume(directory,manifest,source)
    image,_=normalized_core(volume,plan['clip'])
    logits,labels=predict_volume(net,image)
    metric=instance_metrics(volume['labels'][2:11],labels,volume['support'][2:11])
    metric.update(model_tensor_sha256=tensor_identity(net.state_dict()),source=source,
                  profile_sha256=identity(plan['profile']),truth_sha256=manifest['sources'][source]['sha256'])
    return metric,logits,labels


def _lr(update,M):
    return .001+(.01-.001)*update/max(1,M-1) if update<M else .01


def _write_report(directory,plan,workflow,status):
    from PIL import Image
    volume=_volume(directory,_json(directory/'dataset.json'),'SYNTH_APPLY')
    with np.load(directory/'application.npz',allow_pickle=False) as a:pred=a['labels'];logits=a['logits']
    image,_=normalized_core(volume,plan['clip']);truth=volume['labels'][2:11]
    palette=np.array([[0,0,0],[50,190,160],[245,180,50],[175,115,230],[100,170,245]],np.uint8)
    panels=[]
    for z in (2,4,6):
        grey=np.repeat((np.clip(image[z],0,1)*255).astype(np.uint8)[...,None],3,axis=2)
        true_rgb=palette[truth[z]%len(palette)]
        pred_rgb=palette[pred[z]%len(palette)]
        panels.append(np.concatenate([grey,true_rgb,pred_rgb],axis=1))
    preview=np.concatenate(panels,axis=0)
    stream=io.BytesIO();Image.fromarray(preview).resize((576,576),resample=Image.Resampling.NEAREST).save(stream,format='PNG')
    atomic_bytes(directory/'preview.png',stream.getvalue())
    artifact_names=['dataset.json','tiles.npz','base.pt','final_model.pt','final_model.json','application.npz','application.json','preview.png']
    payload={'schema':SCHEMA,'scope':SCOPE,'run_id':plan['run_id'],'plan':plan,
             'baseline':workflow['baseline'],'validation_events':workflow['events'],'selection':workflow['selection'],
             'final_training':workflow['final_training'],'application':workflow['application'],
             'updates':status['updates'],'diagnostics':workflow['diagnostics'],
             'artifacts':{name:file_hash(directory/name) for name in artifact_names},
             'real_annotation_access':False,'real_image_access':False,'CHECK_access':'FORBIDDEN',
             'scientific_model_C':False,'full_Cellpose_training':'NOT_RUN','scientific_qualification':'NOT_ESTABLISHED'}
    atomic_json(directory/'report.json',payload)
    rows=''.join('<tr><td>'+str(e['cycle'])+'</td><td>'+str(e['updates'])+'</td><td>'+
         '</td><td>'.join(f"{e['folds'][f]['AP50']:.3f} / {e['folds'][f]['AP75']:.3f}" for f in FOLDS)+
         '</td></tr>' for e in workflow['events'])
    selection=workflow['selection'];metric=workflow['application']['metrics']
    content=f'''<!doctype html><html lang="ru"><meta charset="utf-8"><title>Сквозной синтетический 3D-цикл</title>
<style>body{{font:15px sans-serif;color:#234;margin:22px}}td,th{{padding:8px;border:1px solid #ccd}}table{{border-collapse:collapse}}</style>
<h1>Сквозной 3D-цикл завершён</h1><p><b>Только синтетические данные и маленькая тестовая сеть. Научная модель C не создана.</b></p>
<p>Запуск: {html.escape(plan['run_id'])}. Clipping: {plan['clip']}. Core + observed halo 2.</p>
<h2>Фактическая взаимная 3D-проверка TRAIN</h2><p>AP = TP / (TP+FP+FN), whole acquired-core volume IoU. Это результаты на фантомах.</p>
<table><tr><th>Цикл</th><th>Updates/fold</th><th>A→B AP50 / AP75</th><th>B→A AP50 / AP75</th></tr>{rows}</table>
<p>Доза: цикл {selection['cycle']}, {selection['updates_per_source']} updates на источник. {selection['state']}; ограниченный инженерный выбор.</p>
<h2>Новое финальное обучение и применение</h2><p>Новый старт из сохранённых исходных тестовых весов, новый optimizer; обе TRAIN, batch 6.
Отдельный SYNTH_APPLY не выбирает параметры или дозу. AP50={metric['AP50']}, AP75={metric['AP75']}; объектов {metric['predicted_instances']} из {metric['positive_instances']}.</p>
<p>Строки: acquired Z 4, 6, 8 (нулевая индексация исходного стека). Столбцы: изображение / синтетическая истина / предсказание применённой модели.</p>
<img src="preview.png" width="576" height="576"><p>Модель: <a href="final_model.json">final_model.json</a>.
 Полный отчёт: <a href="report.json">report.json</a>. Маски ZYX: application.npz.</p></html>'''
    atomic_bytes(directory/'report.html',content.encode())
    return {name:file_hash(directory/name) for name in ['report.html','report.json','preview.png']}


def execute_route(request, progress=None):
    import torch
    directory=Path(request['run_directory']).resolve();plan=_json(directory/'plan.json');plan_hash=file_hash(directory/'plan.json')
    if (plan.get('schema')!=SCHEMA or plan.get('scope')!=SCOPE or plan.get('scientific_model_C') is not False
            or plan.get('real_data_access') is not False or plan.get('code')!=code_hashes()):
        raise RouteError('RECOVERY_BLOCKED','Не совпадает инженерный план, область или код.')
    runtime=torch_runtime(plan['threads']);runtime['synthetic_route_code']=code_hashes()
    lock=(directory/'owner.lock').open('a+b')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close();raise RouteError('TRAIN_RUN_OWNED','Сквозной запуск уже выполняется.')
    status=_json(directory/'run.json')
    nets={n:miniature_model() for n in [*FOLDS,'FINAL']}
    base=copy.deepcopy(nets['FINAL'].state_dict())
    opts={n:optimizer_for(net) for n,net in nets.items()}
    samplers={};workflow={'phase':'PREPARE','completed':[],'baseline':{},'events':[], 'diagnostics':[],
                         'data_sha256':None,'selection':None,'final_training':None,'application':None,'sealed_artifacts':{}}
    dataset=None;arrays={}

    def snapshot(state='RUNNING'):
        status.update(state=state,phase=workflow['phase'],completed_stages=workflow['completed'],
                      updates={n:s.update for n,s in samplers.items()},validation_pairs=len(workflow['events']),
                      selection=workflow['selection'],application=workflow['application'],pid=os.getpid())
        payload={'plan_sha256':plan_hash,'runtime':runtime,'models':{n:net.state_dict() for n,net in nets.items()},
                 'optimizers':{n:o.state_dict() for n,o in opts.items()},'torch_rng':torch.get_rng_state(),
                 'samplers':{n:s.state() for n,s in samplers.items()},'workflow':copy.deepcopy(workflow),'route_state':state}
        status['checkpoint_generation']=_save_checkpoint(directory,payload,status)
        atomic_json(directory/'view.json',{'events':workflow['events'],'scope':SCOPE})
        return dict(status,path=str(directory))

    def boundary():
        intent=_json(directory/'control.json')['intent']
        if intent in ('PAUSE','CANCEL'):
            return 'PAUSED' if intent=='PAUSE' else 'CANCELLED'
        if time.time()>=plan['deadline_unix']:return 'LIMIT_WALL_TIME'
        return None

    def advance(phase):
        workflow['completed'].append(workflow['phase']);workflow['phase']=phase;snapshot()

    try:
        if status['plan_sha256']!=plan_hash:raise RouteError('RECOVERY_BLOCKED','План изменился после создания запуска.')
        if (directory/'latest.json').exists():
            saved=load_checkpoint(directory,plan_hash,runtime);workflow=saved['workflow']
            status['state']=saved['route_state']
            _verify_sealed(directory,workflow['sealed_artifacts'])
            for n in nets:
                nets[n].load_state_dict(saved['models'][n]);opts[n].load_state_dict(saved['optimizers'][n])
            torch.set_rng_state(saved['torch_rng'])
            if workflow['data_sha256']:
                dataset=_json(directory/'dataset.json');_verify_data(directory,dataset,workflow['data_sha256'])
                samplers={n:BalancedSampler.restore(dataset['pools'],s) for n,s in saved['samplers'].items()}
            status['restored_from_generation']=_json(directory/'latest.json')['generation']
        else:
            torch.manual_seed(plan['seed'])
            b=io.BytesIO();torch.save({'scope':SCOPE,'model':base},b);atomic_bytes(directory/'base.pt',b.getvalue())
            workflow['sealed_artifacts']['base.pt']=file_hash(directory/'base.pt')
        if workflow['phase']=='COMPLETE':
            if status['state']=='CANCELLED' or _json(directory/'control.json')['intent']=='CANCEL':
                return snapshot('CANCELLED')
            for name,digest in workflow['report_hashes'].items():
                if file_hash(directory/name)!=digest:raise RouteError('RECOVERY_BLOCKED','Изменился завершённый отчёт.')
            return dict(status,state='COMPLETE',path=str(directory))
        status.pop('error',None)
        snapshot()
        while workflow['phase']!='COMPLETE':
            interrupted=boundary()
            if interrupted:return snapshot(interrupted)
            phase=workflow['phase']
            if progress:progress(STAGES.index(phase),7,'Сквозной синтетический 3D · '+phase)
            if phase=='PREPARE':
                dataset=_prepare(directory,plan,progress)
                workflow['data_sha256']=_verify_data(directory,dataset)
                samplers={n:BalancedSampler(dataset['pools'],plan['seed'],[a]) for n,(a,_) in FOLDS.items()}
                advance('BASELINE')
            elif phase=='BASELINE':
                for source in SOURCES:
                    workflow['baseline'][source]=_evaluate(nets['FINAL'],directory,dataset,source,plan)[0]
                advance('INNER')
            elif phase in ('INNER','FINAL'):
                if not arrays:
                    with np.load(directory/'tiles.npz',allow_pickle=False) as a:arrays={n:a[n] for n in a.files}
                names=list(FOLDS) if phase=='INNER' else ['FINAL']
                goal=dataset['M']*plan['cycles'] if phase=='INNER' else workflow['selection']['updates_per_source']
                name=min(names,key=lambda n:samplers[n].update);sampler=samplers[name]
                # A pair is evaluated only at equal full-cycle exposure. The
                # held-out source never enters this fold's gradient sampler.
                if phase=='INNER' and all(samplers[n].update==sampler.update for n in names) and sampler.update and sampler.update%dataset['M']==0:
                    cycle=sampler.update//dataset['M']
                    if len(workflow['events'])<cycle:
                        folds={}
                        for n,(a,b) in FOLDS.items():
                            metric,_,_=_evaluate(nets[n],directory,dataset,b,plan)
                            folds[n]=dict(metric,gradient_source=a,validation_source=b,role='DEMO_TRAIN')
                        event={'cycle':cycle,'updates':sampler.update,'folds':folds,'space':'ACQUIRED_CORE_3D',
                               'profile_sha256':identity(plan['profile']),
                               'score':sum(v['AP50'] for v in folds.values())/2}
                        event['id']=identity(event);workflow['events'].append(event);snapshot()
                        if progress:progress(cycle,plan['cycles'],f"3D-проверка пары {cycle}: AP50 {event['score']:.3f}")
                if min(samplers[n].update for n in names)>=goal:
                    if phase=='INNER':advance('SELECT')
                    else:
                        workflow['final_training'].update(completed_updates=samplers['FINAL'].update,
                            model_tensor_sha256=tensor_identity(nets['FINAL'].state_dict()),
                            weights_changed=any(not torch.equal(v,base[k]) for k,v in nets['FINAL'].state_dict().items()))
                        buffer=io.BytesIO();torch.save({'scope':SCOPE,'model_kind':plan['model_kind'],
                              'model':nets['FINAL'].state_dict(),'plan_sha256':plan_hash},buffer)
                        atomic_bytes(directory/'final_model.pt',buffer.getvalue())
                        atomic_json(directory/'final_model.json',{'scope':SCOPE,'scientific_model_C':False,
                            'file':'final_model.pt','sha256':file_hash(directory/'final_model.pt'),
                            'plan_sha256':plan_hash,'tensor_sha256':tensor_identity(nets['FINAL'].state_dict()),
                            'training':workflow['final_training'],'selection':workflow['selection'],'profile':plan['profile']})
                        workflow['sealed_artifacts'].update({n:file_hash(directory/n) for n in ['final_model.pt','final_model.json']})
                        advance('APPLY')
                    continue
                items=sampler.batch();lr=_lr(sampler.update,dataset['M'])
                detail=balanced_update(nets[name],opts[name],[_tile(arrays,i) for i in items],plan['microbatch'],lr)
                sampler.advance();detail.update(model=name,update=sampler.update,
                    gradient_sources=sorted({i['source'] for i in items}),orientations=[i['orientation'] for i in items])
                workflow['diagnostics'].append(detail)
                if progress:progress(sum(samplers[n].update for n in names),goal*len(names),
                                      f"{phase}: реальные optimizer updates · {name} {sampler.update}/{goal}")
                if sum(s.update for s in samplers.values())%8==0:snapshot()
            elif phase=='SELECT':
                workflow['selection']=select_dose(workflow['events'],workflow['baseline'])
                # Fresh base/optimizer, not either trained fold checkpoint.
                _verify_sealed(directory,workflow['sealed_artifacts'])
                original=torch.load(directory/'base.pt',map_location='cpu',weights_only=True)
                if original.get('scope')!=SCOPE or tensor_identity(original['model'])!=tensor_identity(base):
                    raise RouteError('MODEL_LOAD_MISMATCH','Не совпадают закреплённые исходные тестовые веса.')
                base=copy.deepcopy(original['model'])
                nets['FINAL']=miniature_model();nets['FINAL'].load_state_dict(copy.deepcopy(base))
                opts['FINAL']=optimizer_for(nets['FINAL'])
                samplers['FINAL']=BalancedSampler(dataset['pools'],plan['seed']+1)
                workflow['final_training']={'fresh_base_tensor_sha256':tensor_identity(base),
                    'fresh_base_file_sha256':file_hash(directory/'base.pt'),'base_loaded_from_saved_file':True,
                    'initial_final_tensor_sha256':tensor_identity(nets['FINAL'].state_dict()),
                    'optimizer_initial_state_entries':len(opts['FINAL'].state),'seed':plan['seed']+1,
                    'effective_batch':6,'sources':SOURCES,'model_kind':plan['model_kind'],
                    'same_LR_prefix_as_inner':True,'purpose':'ENGINEERING_REHEARSAL_NOT_SCIENTIFIC_C'}
                advance('FINAL')
            elif phase=='APPLY':
                model=_json(directory/'final_model.json')
                if file_hash(directory/model['file'])!=model['sha256']:
                    raise RouteError('MODEL_LOAD_MISMATCH','Повреждена финальная тестовая модель.')
                loaded=torch.load(directory/model['file'],map_location='cpu',weights_only=True)
                if loaded['scope']!=SCOPE or loaded['plan_sha256']!=plan_hash:
                    raise RouteError('MODEL_LOAD_MISMATCH','Применение получило другую модель.')
                applied=miniature_model();applied.load_state_dict(loaded['model'])
                if tensor_identity(applied.state_dict())!=model['tensor_sha256']:
                    raise RouteError('MODEL_LOAD_MISMATCH','Не совпадают фактически загруженные веса.')
                metric,logits,labels=_evaluate(applied,directory,dataset,'SYNTH_APPLY',plan)
                _npz(directory/'application.npz',{'logits':logits,'labels':labels,'support':np.ones(labels.shape,np.uint8)})
                workflow['application']={'source':'SYNTH_APPLY','metrics':metric,'selected_before_APPLY':True,
                    'model_file_sha256':model['sha256'],'model_tensor_sha256':model['tensor_sha256'],
                    'prediction_sha256':file_hash(directory/'application.npz'),'axes':'ZYX',
                    'spacing_zyx_um':[2.,1.,1.],'scientific_model_C':False,'model_loaded_from_saved_file':True}
                atomic_json(directory/'application.json',workflow['application'])
                workflow['sealed_artifacts'].update({n:file_hash(directory/n) for n in ['application.npz','application.json']})
                advance('REPORT')
            elif phase=='REPORT':
                workflow['report_hashes']=_write_report(directory,plan,workflow,status)
                advance('COMPLETE')
            else:raise RouteError('RECOVERY_BLOCKED','Неизвестный этап сквозного запуска.')
        interrupted=boundary()
        _verify_sealed(directory,workflow['sealed_artifacts'])
        return snapshot(interrupted or 'COMPLETE')
    except BaseException as error:
        status.update(state='FAILED',phase=workflow['phase'],error=error.as_dict() if isinstance(error,RouteError)
                      else {'code':type(error).__name__,'message':str(error)})
        atomic_json(directory/'run.json',status)
        atomic_json(directory/'failures'/(str(uuid.uuid4())+'.json'),status)
        raise
    finally:
        fcntl.flock(lock,fcntl.LOCK_UN);lock.close()
