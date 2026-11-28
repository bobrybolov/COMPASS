"""Experiment-wide immutable cluster references and per-field applications."""
from collections import Counter, defaultdict
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

from . import experiment_cluster_model as M, experiment_cluster_sources as S
from . import experiment_comparison as E, experiment_p10 as P10
from .analysis_contracts import TARGETS, atomic_json, file_hash, identity, read, require, sealed, verify_sealed, RouteError
from .analysis_input_passport import is_sha
from .core import check_cancel

FOLDER='common-clusters'
DOCUMENTS='common_cluster_documents'
ACTIVE='common_cluster_active'
PLAN='compass.experiment-cluster-plan/1'
REFERENCE='compass.experiment-cluster-reference/1'
APPLICATION='compass.experiment-cluster-application/1'
SCHEMAS=(PLAN,REFERENCE,APPLICATION)


def context(root):
    manager=E.M.read(root)
    state=E.read_registry(root,manager)
    return manager,state,E.revisions(manager,state)


def key(value):
    return '/'.join(value[k] for k in ('environment','target','mode'))


def validate(value):
    verify_sealed(value)
    require(value.get('schema') in SCHEMAS and value['target'] in TARGETS and value['mode'] in M.MODES
            and value['environment'] in ('SYNTHETIC','REAL') and is_sha(value['p10_id'])
            and (is_sha(value.get('scale_id')) if value['mode']==M.JOINT else value.get('scale_id') is None),
            'CLUSTER_REFERENCE_SCOPE','Неверная область кластерного документа.')
    if value['schema']==REFERENCE:
        require(is_sha(value['plan_id']) and value['policy_id']==M.POLICY_ID
                and value['policy']==M.DEFAULT_POLICY and value['CHECK_used'] is False,
                'CLUSTER_REFERENCE_POLICY','Изменилось правило общего эталона.')
        if value['state']=='FITTED':
            require(value['model']['definitions']==[d for d in M.definitions(value['mode'])
                    if d in value['model']['definitions']]
                    and (value['mode']!=M.JOINT or M.definitions(M.JOINT)[-1] in value['model']['definitions']),
                    'CLUSTER_REFERENCE_FEATURES','Изменились признаки или единицы эталона.')
            M.validate_model(value['model'])
        else:
            require(value['state']=='INSUFFICIENT_SUPPORT' and value['model'] is None and value['reason'],
                    'CLUSTER_REFERENCE_POLICY','Недопустимое состояние эталона.')
    elif value['schema']==PLAN:
        require(value['policy']==M.DEFAULT_POLICY and value['policy_id']==M.POLICY_ID
                and value['definitions']==M.definitions(value['mode'])
                and value['CHECK_used'] is False and isinstance(value['GT_TRAIN'],dict) and isinstance(value['tables'],list),
                'CLUSTER_REFERENCE_POLICY','Нужен исходный план TRAIN/калибровки.')
    else:
        require(is_sha(value['reference_id']) and is_sha(value['binding_id'])
                and value['summary']==summarize(value['fields'],value['objects'],value['k']),
                'CLUSTER_APPLICATION','Нарушена воспроизводимость вклада кластеров.')
    return value


def load(root,ref):
    require(ref['file']==f'{FOLDER}/{ref["id"]}.json','CLUSTER_REFERENCE_SCOPE','Изменён путь кластерного документа.')
    value=validate(E.load(root,ref,ref['schema']))
    require((key(value),value['schema'])==(ref['scope'],ref['schema']),
            'CLUSTER_REFERENCE_SCOPE','Ссылка относится к другой области.')
    return value


def _add(root,state,value):
    rows=state.setdefault(DOCUMENTS,{})
    if value['id'] not in rows:
        ref=E.store(root,FOLDER,value)
        rows[value['id']]=dict(ref,schema=value['schema'],scope=key(value),
                               order=max((r['order'] for r in rows.values()),default=0)+1)
        if value['schema']==APPLICATION:
            rows[value['id']].update(project_id=value['project_id'],binding_id=value['binding_id'],
                                    reference_id=value['reference_id'])
    return rows[value['id']]


def validate_registry(root,state,*,parent=None,full=False):
    refs=state.get(DOCUMENTS,{})
    active=state.get(ACTIVE,{})
    old=(parent or {}).get(DOCUMENTS,{})
    require(isinstance(refs,dict) and isinstance(active,dict)
            and all(refs.get(i)==ref for i,ref in old.items())
            and set((parent or {}).get(ACTIVE,{}))<=set(active),
            'CLUSTER_REFERENCE_REGISTRY','История эталонов и назначений неизменяема.')
    for scope,i in active.items():
        require(i in refs and refs[i]['scope']==scope and refs[i]['schema']==REFERENCE,
                'CLUSTER_REFERENCE_REGISTRY','Неверный активный эталон.')
    if not full:
        return
    old_active=(parent or {}).get(ACTIVE,{})
    for scope,i in active.items():
        if old_active.get(scope)!=i:
            require(load(root,refs[i])['state']=='FITTED','CLUSTER_REFERENCE_REGISTRY','Активировать можно рассчитанный эталон.')
    for i,ref in refs.items():
        require(ref['id']==i,'CLUSTER_REFERENCE_REGISTRY','Неверный ID ссылки.')
        if i in old:
            continue
        value=load(root,ref)
        require(value['experiment_id']==state['experiment_id'],'CLUSTER_REFERENCE_SCOPE','Документ другого эксперимента.')
        if value['schema']==REFERENCE:
            parent_ref=refs.get(value['plan_id'])
            require(parent_ref and parent_ref['schema']==PLAN and parent_ref['scope']==key(value),
                    'CLUSTER_REFERENCE_REGISTRY','Потерян исходный план эталона.')
        if value['schema']==APPLICATION:
            ref_id=value['reference_id'];p=value['project_id']
            binding=next((r for r in state['bindings'].get(p,()) if r['id']==value['binding_id']),None)
            require(ref_id in refs and refs[ref_id]['scope']==key(value) and refs[ref_id]['schema']==REFERENCE
                    and binding and binding['numeric_id']==value['numeric']['numeric_id']
                    and binding['source_project_id']==value['numeric']['source_project_id']
                    and binding['cohort_id']==value['cohort_id'] and binding['environment']==value['environment'],
                    'CLUSTER_APPLICATION','Вклад не связан с точной редакцией сводки и эталона.')
            original=load(root,refs[ref_id])
            require(original['state']=='FITTED' and all(value[k]==original[k] for k in ('p10_id','scale_id'))
                    and original['model']['components']==value['k'] and value['biological_n']==1
                    and value['classifier_refit'] is False,'CLUSTER_APPLICATION','Вклад изменяет определения эталона.')


def _basis(root,manager,state,target,environment,source_ids,archives):
    """The operator declares a roster, then the reader verifies roles and exact bytes."""
    from .learning_collections import _same_region, _linked_sources
    rows=E.M.latest_sources(manager)
    available={s['id']:s for s in rows if s['role']=='TRAIN' and s['target']==target and s['environment']==environment
               and not manager['projects'][E.M.canonical(manager,s['project_id'])]['archived']}
    require(len(source_ids)==len(set(source_ids)) and set(source_ids)<=available.keys(),
            'CHECK_FIREWALL','Для подбора можно выбрать только текущие TRAIN выбранного канала.')
    checks=_linked_sources(manager,[s for s in rows if s['role']=='CHECK' and s['environment']==environment])
    selected=[available[i] for i in sorted(source_ids)]
    require(not any(_same_region(manager,a,b) for a in selected for b in checks),
            'CHECK_FIREWALL','Физическая область TRAIN пересекается с CHECK.')
    require(not any(_same_region(manager,a,b) for i,a in enumerate(selected) for b in selected[i+1:]),
            'CLUSTER_TRAIN_OVERLAP','Одна физическая область объявлена дважды.')
    tables=[]
    calibration_addresses=[]
    from .analysis_input_passport import _project_binding
    for source_path in archives:
        dataset=S.Dataset(source_path)
        project,_=_project_binding(dataset.snapshot,dataset.pin['manifest_sha256'],dataset.pin['commit_sha256'],root)
        pid=project['canonical_project_id']
        require(project['state']=='REGISTERED' and pid in manager['projects'] and not manager['projects'][pid]['archived']
                and dataset.snapshot['environment']==environment
                and any(r.get('numeric_id')==dataset.pin['numeric_id']
                        and r.get('source_project_id')==dataset.pin['source_project_id']
                        for r in state['bindings'].get(pid,())),
                'CLUSTER_SOURCE_SCOPE','Для подбора нужна закреплённая сводка TRAIN или калибровки.')
        units=dataset.units(target)
        accepted={}
        for (scene,_),unit in units.items():
            if unit['role'] not in ('TRAIN','CALIBRATION'):
                continue
            # Registered TRAIN of this exact acquisition remains the authority
            # for its role. Calibration tables bear an explicit frozen role.
            here=E.M.scene_key(manager,pid,scene)
            n=(unit.get('native') or {}).get('scene') or {}
            native_sha=((unit.get('native') or {}).get('file') or {}).get('sha256')
            sources=[s for s in selected if E.M.scene_key(manager,s['project_id'],s['scene_id'])==here]
            observed=dict(project_id=pid,scene_id=scene,environment=environment,
                          native_identity=identity(dict(project_id=pid,scene_id=scene)),
                          acquisition=dict(source_sha256=native_sha,selectors=n.get('selectors')))
            overlap=any(_same_region(manager,observed,s) for s in checks)
            require(not overlap,'CHECK_FIREWALL','Калибровочная таблица содержит физическое поле CHECK.')
            if unit['role']=='TRAIN':
                gt=(unit.get('labels') or {}).get('sha256')
                if not any(_source_gt_matches(root,s,unit,gt) for s in sources):
                    continue
            else:
                require(not any(_same_region(manager,observed,s) for s in selected),
                        'CLUSTER_TRAIN_OVERLAP','Калибровочное поле уже включено как TRAIN.')
            require(not any(_same_region(manager,observed,s) for s in calibration_addresses),
                    'CLUSTER_TRAIN_OVERLAP','Одна физическая область повторена в калибровке.')
            calibration_addresses.append(observed)
            accepted[scene]=unit['role']
        tables.append((dataset,pid,accepted))
    keys=[(pid,scene) for _,pid,fields in tables for scene in fields]
    require(len(keys)==len(set(keys)),'CLUSTER_TRAIN_OVERLAP','Калибровочное поле повторено.')
    return available,tables


def _source_gt_matches(root,source,unit,gt):
    """Prove the analysis masks are the admitted TRAIN rather than predictions."""
    if source['provenance'].get('volume_IDs_confirmed') is not True or not is_sha(gt):
        return False
    org=((source.get('origin') or {}).get('files') or {}).get('GT') or {}
    if org.get('sha256')==gt:
        return True
    labels=unit.get('labels') or {}
    path=Path(labels['path']) if labels.get('path') else None
    if path is None or not path.is_file():
        return False
    from .learning_data import arrays
    import numpy as np
    import tifffile
    grid=unit.get('grid') or {}
    g=source['geometry']
    if grid.get('spacing_zyx_um')!=g['spacing_zyx_um'] or grid.get('context_source_z')!=g['source_z']:
        return False
    require(file_hash(path)==gt,'CLUSTER_TRAIN_CHANGED','Файл маски TRAIN изменён.')
    measured=tifffile.imread(path)
    _,registered,_=arrays(root,source)
    return np.array_equal(measured,registered) and file_hash(path)==gt


def prepare(root,target,mode,environment,source_ids,*,scale_id=None,archives=(),cancel=None):
    manager,state,expected=context(root)
    require(target in TARGETS and mode in M.MODES and (mode==M.JOINT)==bool(scale_id)
            and bool(source_ids or archives),
            'CLUSTER_REFERENCE_SCOPE','Выберите канал, режим и требуемую общую шкалу.')
    guard=P10.active(root,manager,state,environment)
    require(guard is not None,'WAIT_COMMON_P10','Сначала закрепите общий P10 эксперимента.')
    if scale_id:
        from . import experiment_fluorometry_protocol as P6, experiment_fluorometry_registry as F
        ref=state.get(F.SLOT,{}).get(scale_id)
        require(ref and ref['schema']==P6.DIRECT and ref['target']==target and ref['environment']==environment,
                'WAIT_COMMON_FLUORESCENCE','Выберите закреплённый корень шкалы M06b этого канала.')
        direct=F.load(root,ref)
        require(direct['background'] is None and direct['domain'] in (P6.CORE,P6.MASK),
                'CLUSTER_SCALE','Для объектов нужна шкала native RAW без вычитания фона.')
    available,tables=_basis(root,manager,state,target,environment,source_ids,archives)
    photometry=[S.photo_pins(S.photo_evidence(root,state,d,pid,target,scale_id,cancel)) if scale_id else None
                for d,pid,_ in tables]
    plan=sealed(dict(schema=PLAN,experiment_id=manager['experiment_id'],target=target,mode=mode,environment=environment,
                p10_id=guard['id'],scale_id=scale_id,GT_TRAIN={i:available[i]['data']['sha256'] for i in sorted(source_ids)},
                tables=[dict(pin=d.pin,project_id=pid,fields=f,photometry=pin)
                        for (d,pid,f),pin in zip(tables,photometry,strict=True)],
                definitions=M.definitions(mode),policy=M.DEFAULT_POLICY,policy_id=M.POLICY_ID,CHECK_used=False,
                support='OBSERVED_GUARD/1',background='RAW_NO_BG_SUBTRACTION' if scale_id else 'NOT_APPLICABLE'))
    validate(plan)
    check_cancel(cancel)
    E.update(root,expected,lambda _,draft:_add(root,draft,plan))
    return plan


def _fit_samples(root,manager,state,plan,archives,cancel):
    target,mode=plan['target'],plan['mode']
    guard=P10.active(root,manager,state,plan['environment'])
    require(guard and guard['id']==plan['p10_id'],'WAIT_COMMON_P10','Изменился общий P10.')
    current,tables=_basis(root,manager,state,target,plan['environment'],list(plan['GT_TRAIN']),archives)
    require([dict(pin=d.pin,project_id=pid,fields=f) for d,pid,f in tables]==
            [{k:r[k] for k in ('pin','project_id','fields')} for r in plan['tables']]
            and all(current[i]['data']['sha256']==h for i,h in plan['GT_TRAIN'].items()),
            'CLUSTER_TRAIN_CHANGED','Источники отличаются от замороженного плана.')
    fields,samples,scales=[],[],[]
    table_scene={(p,s) for _,p,group in tables for s in group}
    for (did,pid,group),pin in zip(tables,plan['tables'],strict=True):
        if not group:
            continue
        for role in sorted(set(group.values())):
            rs,ss,_,photometry=S.population(did,target,guard['id'],root=root,state=state,project=pid,mode=mode,
                scale_id=plan['scale_id'],roles=(role,),cohort='ALL_EXPECTED',
                selected={s for s,r in group.items() if r==role},cancel=cancel,fit=True,frozen_photo=pin['photometry'])
            fields.extend(rs)
            samples.extend(ss)
            if photometry:
                scales.append(photometry)
    if mode==M.MORPH:
        for i in plan['GT_TRAIN']:
            source=current[i]
            pid=E.M.canonical(manager,source['project_id'])
            if (pid,source['scene_id']) in table_scene:
                continue
            field,features=S.train_gt(root,source,manager,guard,cancel)
            fields.append(field)
            samples.extend(features)
    return fields,sorted(samples,key=lambda v:(v['field_key'],v['object_id'])),scales


def _compute(samples,mode,python,cancel,*,boundary=lambda:None):
    from .analysis_clusters import DEFAULT_PYTHON, runtime
    if len(samples)<M.DEFAULT_POLICY['objects_min'] or len({r['field_key'] for r in samples})<M.DEFAULT_POLICY['fields_min']:
        return dict(state='INSUFFICIENT_SUPPORT',reason=('NEED_ADMITTED_JOINT_TRAIN_OBJECTS_AND_FIELDS' if mode==M.JOINT
                    else 'NEED_50_COMPLETE_OBJECTS_AND_3_FIELDS'),model=None)
    python=python or DEFAULT_PYTHON
    pinned=runtime(python)
    with TemporaryDirectory(prefix='compass-common-cluster-') as temp:
        request=Path(temp)/'request.json'
        result=Path(temp)/'result.json'
        atomic_json(request,dict(samples=samples,mode=mode,versions=pinned['versions']))
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parent.parent),PYTHONNOUSERSITE='1',
                 OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1')
        env.pop('PYTHONHOME',None)
        with (Path(temp)/'worker.log').open('w+') as log:
            with subprocess.Popen([str(python),'-B','-m','czi_route.experiment_cluster_model',
                                   str(request),str(result)],env=env,stdout=log,stderr=log) as child:
                end=time.monotonic()+1200
                try:
                    while child.poll() is None:
                        boundary()
                        check_cancel(cancel)
                        require(time.monotonic()<end,'CLUSTER_FIT_LIMIT','Исчерпан срок выполнения PCA/GMM.')
                        time.sleep(.1)
                finally:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait()
                log.seek(0)
                require(child.returncode==0,'CLUSTER_FIT_FAILED','Анализ PCA/GMM завершился с ошибкой. '+log.read()[-600:])
        return dict(read(result),runtime_sha256=pinned['pin']['sha256'])


def fit_descriptive(samples, mode, *, python=None, boundary=lambda:None):
    """Use the same pinned worker without changing the legacy TRAIN reference contract."""
    require(mode in (M.MORPH, M.RELATIVE), 'CLUSTER_MODE')
    return _compute(samples, mode, python, None, boundary=boundary)


def fit(root,plan_id,*,archives=(),activate=True,python=None,cancel=None):
    manager,state,expected=context(root)
    ref=state.get(DOCUMENTS,{}).get(plan_id)
    require(ref and ref['schema']==PLAN,'CLUSTER_REFERENCE_PLAN','Выберите замороженный план.')
    plan=load(root,ref)
    fields,samples,scales=_fit_samples(root,manager,state,plan,archives,cancel)
    result=_compute(samples,plan['mode'],python,cancel)
    value=sealed(dict(schema=REFERENCE,experiment_id=plan['experiment_id'],target=plan['target'],
            mode=plan['mode'],environment=plan['environment'],p10_id=plan['p10_id'],scale_id=plan['scale_id'],
            plan_id=plan['id'],policy=plan['policy'],policy_id=plan['policy_id'],support=plan['support'],
            background=plan['background'],features_sha256=identity(samples),fields=fields,objects=len(samples),
            admitted_sources=plan['GT_TRAIN'],calibrations=scales,CHECK_used=False,
            scientific_qualification=False,**result))
    validate(value)
    check_cancel(cancel)
    def action(_,draft):
        _add(root,draft,value)
        if activate and value['state']=='FITTED':
            draft.setdefault(ACTIVE,{})[key(value)]=value['id']
    E.update(root,expected,action)
    return value


def summarize(fields,objects,k):
    require(type(k) is int and 1<=k<=M.DEFAULT_POLICY['components_max'],
            'CLUSTER_APPLY_COMPONENT','Недопустимый размер классификатора.')
    unique={}
    by_field=defaultdict(Counter)
    for field in fields:
        scene=field['scene_id']
        volume=field['volume_um3']
        n=field['N_P10']
        require(scene not in unique and (field['reason'] and volume is None and n is None
                or not field['reason'] and M.numeric(volume) and volume>=0 and type(n) is int and n>=0
                and (volume>0 or n==0)),
                'CLUSTER_FIELD_SUPPORT','Повторена или неверно измерена опора назначения.')
        unique[scene]=field
    seen=set()
    lost=Counter()
    for o in objects:
        scene=o['scene_id']
        component=o.get('component')
        require(o['object_key'] not in seen and scene in unique and unique[scene]['reason'] is None,
                'CLUSTER_OBJECT_ADDRESS','Повторён или подменён исходный ID назначения.')
        seen.add(o['object_key'])
        if o.get('reason'):
            lost[o['reason']]+=1
        if o['eligible']:
            by_field[scene]['eligible']+=1
            by_field[scene]['features']+=o.get('features_available',True)
        confidence=o.get('confidence')
        require(confidence is None or M.numeric(confidence) and 0<=confidence<=1,
                'CLUSTER_APPLY_COMPONENT','Недопустимая уверенность назначения.')
        if component is not None:
            require(o['eligible'] and type(component) is int and 0<=component<k,
                    'CLUSTER_APPLY_COMPONENT','Присвоена недопустимая компонента.')
            by_field[scene][component]+=1
    ready=[f for f in fields if f['reason'] is None]
    for field in ready:
        counts=by_field[field['scene_id']]
        require(field['N_P10']==counts['eligible'] and field['numeric']==counts['features'],
                'CLUSTER_OBJECT_ROSTER','Знаменатель P10 не совпадает с описью объектов.')
    population=Counter()
    for counter in by_field.values():
        population.update(counter)
    eligible=population['eligible']
    measured=population['features']
    assigned=sum(population[i] for i in range(k))
    volume=math.fsum(f['volume_um3'] for f in ready) if ready else None
    state=('WAIT_SUPPORT' if not ready else 'PARTIAL' if len(ready)<len(fields) else
           'WAIT_FEATURES' if eligible and not measured else 'PARTIAL_FEATURES' if measured<eligible else
           'ASSIGNED' if assigned else 'VALID_ZERO_ASSIGNMENTS' if eligible else 'VALID_EMPTY')
    known=bool(ready and (not eligible or measured))
    return dict(state=state,expected_fields=len(fields),fields_supported=len(ready),
                N_eligible=eligible if ready else None,N_features=measured if ready else None,
                N_assigned=assigned if known else None,volume_um3=volume,
                coverage=assigned/eligible if eligible and known else None,loss=dict(lost),
                counts=[dict(component=i,count=population[i] if known else None,
                         share=population[i]/assigned if assigned else None,
                         density=1e9*population[i]/volume if volume and known else None) for i in range(k)])


def apply(root,state,project,binding_id,dataset,reference,*,cancel=None):
    validate(reference)
    require(reference['state']=='FITTED' and reference['experiment_id']==state['experiment_id']
            and dataset.snapshot['environment']==reference['environment'],'CLUSTER_APPLY_SCOPE','Нужен пригодный эталон этой среды.')
    if reference['environment']=='REAL':
        require(dataset.snapshot['owner_acceptance'],'WAIT_CONFIRMED_QC','Нужен подтверждённый состав полей проекта.')
    fields,eligible,lost,photos=S.population(dataset,reference['target'],reference['p10_id'],
        root=root,state=state,project=project,mode=reference['mode'],scale_id=reference['scale_id'],cancel=cancel)
    assignments=[]
    for i in range(0,len(eligible),4096):
        check_cancel(cancel)
        assignments.extend(M.assign(reference['model'],eligible[i:i+4096]))
    objects=sorted([*lost,*assignments],key=lambda o:(o['scene_id'],o['object_id']))
    return validate(sealed(dict(schema=APPLICATION,experiment_id=reference['experiment_id'],
                target=reference['target'],mode=reference['mode'],environment=reference['environment'],
                p10_id=reference['p10_id'],scale_id=reference['scale_id'],reference_id=reference['id'],
                binding_id=binding_id,project_id=project,numeric=dataset.pin,calibration=photos,
                cohort_id=dataset.snapshot['cohort_id'],biological_n=1,k=reference['model']['components'],
                fields=fields,objects=objects,summary=summarize(fields,objects,reference['model']['components']),
                classifier_refit=False)))


def prepare_applications(root,state,project,binding_id,dataset,*,only=None,force=False,cancel=None):
    """Runs in the binding worker, before the registry transaction."""
    out=[]
    for scope,i in sorted(state.get(ACTIVE,{}).items()):
        if scope.split('/')[0]!=dataset.snapshot['environment'] or only and scope!=only:
            continue
        if not force and any(r.get('binding_id')==binding_id and r.get('reference_id')==i
               for r in state.get(DOCUMENTS,{}).values()):
            continue
        ref=load(root,state[DOCUMENTS][i])
        if dataset.snapshot['environment']=='REAL' and not dataset.snapshot['owner_acceptance']:
            continue
        out.append(apply(root,state,project,binding_id,dataset,ref,cancel=cancel))
    return out


def publish_applications(root,state,values):
    for v in values:
        _add(root,state,v)


def reapply(root,project,scope,*,force=False,cancel=None):
    from .experiment_analysis_binding import source_paths, verified, numeric_refs
    _,state,expected=context(root)
    refs=state['bindings'].get(project,())
    require(refs,'WAIT_ANALYSIS','Сначала закрепите сводку проекта.')
    ref=refs[-1]
    sources=ref['sources']
    with source_paths(sources['dataset'],sources.get('scenarios')) as inputs:
        folder,_,_,_,observed=verified(*inputs)
        require(numeric_refs({k:v for k,v in observed.items() if k!='publication'})['dataset']['id']==ref['numeric_id'],
                'CLUSTER_SOURCE','Открыт другой численный снимок.')
        values=prepare_applications(root,state,project,ref['id'],S.Dataset(folder),only=scope,force=force,cancel=cancel)
    if any(v['id'] not in state.get(DOCUMENTS,{}) for v in values):
        check_cancel(cancel)
        E.update(root,expected,lambda _,draft:publish_applications(root,draft,values))
    return values


def rows_for_comparison(root,manager,state,scope):
    reference_id=state.get(ACTIVE,{}).get(scope)
    refs=state.get(DOCUMENTS,{})
    reference=load(root,refs[reference_id]) if reference_id else None
    rows=[]
    ordered=sorted(E.members(manager,state).items(),key=lambda pair:(pair[1]['label'].casefold(),pair[0]))
    for pid,member in ordered:
        if member['archived'] or member['environment']!=scope.split('/')[0]:
            continue
        latest=state['bindings'].get(pid,[])
        current=latest[-1] if latest else None
        match=[v for v in refs.values() if current and v.get('binding_id')==current['id']
               and v.get('project_id')==pid and v.get('reference_id')==reference_id]
        app=load(root,max(match,key=lambda v:v['order'])) if match else None
        reason=(None if app else 'WAIT_FROZEN_CLUSTER_REFERENCE' if not reference else
                'WAIT_ANALYSIS' if not current else 'WAIT_CONFIRMED_QC' if member['environment']=='REAL'
                and not current.get('confirmed_qc') else 'WAIT_APPLY_FROZEN_REFERENCE')
        rows.append(dict(project_id=pid,label=member['label'],biological_unit_id=member['biological_unit_id'],
                         application=app,reason=reason))
    operators=set()
    for row in rows:
        app=row['application']
        if app is not None:
            operators.update(f['operator'] for f in app['fields'] if f['reason'] is None)
    candidates=[r for r in rows if r['application'] and r['application']['summary']['state']
                in ('ASSIGNED','VALID_ZERO_ASSIGNMENTS','VALID_EMPTY')]
    comparable=(reference is not None and len(candidates)>=2 and len(candidates)==len(rows)
                and len({r['biological_unit_id'] for r in candidates})==len(candidates)
                and len(operators)==1 and None not in operators)
    return reference,rows,None if comparable else ('WAIT_COMMON_MASK_OPERATOR' if candidates and
                (len(operators)!=1 or None in operators) else 'WAIT_COMPARABLE_CLUSTER_COVERAGE')
