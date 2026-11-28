"""Managed optional Analysis worker; portable numerical GMM/PCA model, no pickle."""
from __future__ import annotations
import os,signal,subprocess,time
from pathlib import Path
import numpy as np
from scipy.special import logsumexp
from .analysis_contracts import *
from .analysis_features import transform
from .analysis_feature_io import save_features,load_features,feature_files

DEFAULT_PYTHON=Path('/home/ivan/Projects/czi-route-rebuild-20261028/environments/analysis-cpu-py312-v1/bin/python')

def runtime(python):
    python=Path(python);pin=python.parent.parent/'analysis-runtime.json'
    require(python.is_file() and pin.is_file(),'ANALYSIS_CLUSTER_ENVIRONMENT','Нужна отдельная проверенная среда Анализа.')
    value=read(pin);require(value['schema']=='compass.analysis-runtime/1' and value['converged'] is True,'ANALYSIS_CLUSTER_ENVIRONMENT','Среда не прошла import/numerical proof.');return dict(python=str(python),pin=file_binding(pin),versions=value['versions'])

def fit_clusters(feature_ref,reference_ref,recipe_ref=None,*,destination,python=DEFAULT_PYTHON,boundary=lambda:None,maximum_seconds=7200,resource_budget=None):
    features=load_features(feature_ref);profile=recipe_ref or recipe()['clusters'];root=Path(destination)
    binding=dict(features=identity(features),reference=reference_ref,recipe=profile,worker=file_hash(Path(__file__).with_name('analysis_cluster_worker.py')))
    if (root/'commit.json').exists():verify_commit(root,binding=binding,kind='CLUSTER');return read_model(root/'cluster-model.json')
    root.mkdir(parents=True,exist_ok=True);save_features(root,features);request=dict(features_path=str((root/'features.json').resolve()),reference=reference_ref,recipe=profile,output=str(root.resolve()),binding=binding)
    if len(features['rows'])<profile['min_objects'] or len({r['scene_id'] for r in features['rows']})<profile['min_scenes']:
        value=sealed(dict(schema=SCHEMAS['cluster'],state='INSUFFICIENT_SUPPORT',reason='NEED_50_COMPLETE_OBJECTS_AND_3_SCENES',data_environments=features.get('data_environments',[]),acquisition_families=features.get('acquisition_families',[]),binding=binding,eligible=len(features['rows']),expected=features['expected'],scientific_qualification=False));atomic_json(root/'cluster-model.json',value);commit(root,['cluster-model.json',*feature_files(root)],binding=binding,kind='CLUSTER');return value
    environment=runtime(python);request['runtime']=environment;atomic_json(root/'request.json',request)
    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1');env.pop('PYTHONHOME',None);start=time.monotonic()
    with (root/'worker.log').open('a') as log:
        child=subprocess.Popen([str(python),'-B','-m','czi_route.analysis_cluster_worker',str(root/'request.json')],stdout=log,stderr=subprocess.STDOUT,env=env,start_new_session=True)
        try:
            peak_RAM=peak_swap=0
            while child.poll() is None:
                if resource_budget:
                    samples=[]
                    for pid in (os.getpid(),child.pid):
                        status=Path('/proc')/str(pid)/'status'
                        try:samples.append({line.split(':',1)[0]:int(line.split()[1])*1024 for line in status.read_text().splitlines() if line.startswith(('VmRSS:','VmSwap:'))})
                        except FileNotFoundError:pass
                    RAM=sum(v.get('VmRSS',0) for v in samples);swap=sum(v.get('VmSwap',0) for v in samples);peak_RAM=max(peak_RAM,RAM);peak_swap=max(peak_swap,swap)
                    require(RAM<=resource_budget['RAM_MiB']*1024**2,'ANALYSIS_CLUSTER_RAM','Совместная память GUI/worker превысила заявленный бюджет.');require(swap<=resource_budget.get('swap_MiB',0)*1024**2,'ANALYSIS_CLUSTER_SWAP','Превышен заявленный swap бюджет.')
                boundary();require(time.monotonic()-start<maximum_seconds,'ANALYSIS_CLUSTER_LIMIT','Исчерпан бюджет worker.');time.sleep(.1)
            require(child.returncode==0,'ANALYSIS_CLUSTER_FAILED','Worker кластеризации завершился с ошибкой.',log=str(root/'worker.log'))
        finally:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:child.wait(timeout=5)
                except subprocess.TimeoutExpired:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=5)
    atomic_json(root/'worker-resources.json',dict(peak_combined_RSS_bytes=peak_RAM,peak_combined_swap_bytes=peak_swap,seconds=time.monotonic()-start,budget=resource_budget,scope='CONSERVATIVE_SUM_PARENT_AND_WORKER_RSS'));verify_commit(root,binding=binding,kind='CLUSTER');return read_model(root/'cluster-model.json')

def read_model(path):
    path=Path(path);value=verify_sealed(read(path),SCHEMAS['cluster']);verify_commit(path.parent,binding=value['binding'],kind='CLUSTER')
    if value['state']!='FITTED':return value
    arrays=np.load(inside(path.parent,value['arrays']['file']),allow_pickle=False)
    require(set(arrays.files)=={'means','covariances','weights','scale_center','scale_MAD','PCA_components','PCA_center','PCA_variance'},'CLUSTER_MODEL','Неверные поля numerical model.')
    a={k:arrays[k] for k in arrays.files};arrays.close();K=value['K'];P=len(value['selected_features']);require(a['PCA_components'].ndim==2,'CLUSTER_MODEL','PCA components должны быть матрицей.')
    require(all(x.dtype.kind=='f' and np.isfinite(x).all() for x in a.values()) and a['means'].shape==a['covariances'].shape==(K,P) and a['weights'].shape==(K,) and (a['covariances']>0).all() and (a['weights']>0).all() and np.isclose(a['weights'].sum(),1) and a['scale_MAD'].shape==(P,) and (a['scale_MAD']>0).all() and a['scale_center'].shape==(P,) and a['PCA_components'].shape[1]==P and a['PCA_center'].shape==(P,),'CLUSTER_MODEL','Некорректны shape/covariance/feature order.')
    q=a['PCA_components'].shape[0];require(type(K) is int and 1<=K<=128 and 1<=P<=12 and q in (1,2) and q<=P and a['PCA_variance'].shape==(q,) and (a['PCA_variance']>=0).all() and a['PCA_variance'].sum()<=1+1e-8 and np.allclose(a['PCA_components']@a['PCA_components'].T,np.eye(q),rtol=1e-7,atol=1e-8) and len({d['name'] for d in value['selected_features']})==P,'CLUSTER_MODEL','Нарушены PCA geometry/variance/feature identities.')
    require(value['arrays']['sha256']==file_hash(path.parent/value['arrays']['file']),'CLUSTER_MODEL','Изменён NPZ модели.');return value

def apply_clusters(feature_ref,model_ref):
    features=load_features(feature_ref);path=Path(model_ref);model=read_model(path)
    require(model.get('target',features['target'])==features['target'] and model.get('feature_mode',features['mode'])==features['mode'],'CLUSTER_MODEL_TARGET','Модель другого канала/набора признаков.')
    require(features.get('data_environments',[])==model.get('data_environments',[]),'CLUSTER_MODEL_ENVIRONMENT','Reference и apply относятся к разным средам данных.')
    if features['mode']=='MORPHOLOGY_FLUORESCENCE':require(features.get('acquisition_families',[])==model.get('acquisition_families',[]),'CLUSTER_MODEL_ACQUISITION','Joint reference и apply не имеют одной сопоставимой acquisition family.')
    if model['state']!='FITTED':return dict(state=model['state'],reason=model['reason'],rows=[],expected=features['expected'],assigned=0,lost=features['lost']+[dict(r,reason='REFERENCE_MODEL_'+model['state']) for r in features['rows']],model_id=model['id'])
    defs=model['selected_features'];values=[r['values'] for r in features['rows']]
    require(all(next(d for d in features['definitions'] if d['name']==f['name'])==f for f in defs),'CLUSTER_FEATURE_ORDER','Нужны frozen определения/единицы признаков.')
    with np.load(path.parent/model['arrays']['file'],allow_pickle=False) as data:a={k:data[k] for k in data.files}
    if not values:return dict(state='VALID_EMPTY',rows=[],expected=features['expected'],assigned=0,lost=features['lost'],model_id=model['id'])
    X=(transform(values,defs)-a['scale_center'])/a['scale_MAD'];prob=-.5*(np.log(2*np.pi*a['covariances']).sum(1)[None,:]+(((X[:,None,:]-a['means'][None,:,:])**2)/a['covariances'][None,:,:]).sum(2))+np.log(a['weights'])[None,:];prob=np.exp(prob-logsumexp(prob,axis=1)[:,None]);indices=prob.argmax(1);pca=(X-a['PCA_center'])@a['PCA_components'].T
    rows=[dict(object_key=r['object_key'],scene_id=r['scene_id'],source_file_id=r['source_file_id'],analysis_group=r.get('analysis_group'),component=int(indices[i]),cluster_id=model['id']+':'+str(int(indices[i])),posterior=prob[i].tolist(),PCA=pca[i].tolist(),reference_model_id=model['id'],probability_scope='FITTED_COMPONENT_MEMBERSHIP_NOT_BIOLOGICAL_INDEPENDENCE') for i,r in enumerate(features['rows'])]
    return dict(state='OBSERVED',rows=rows,expected=features['expected'],assigned=len(rows),coverage=len(rows)/features['expected'] if features['expected'] else None,lost=features['lost'],model_id=model['id'])
