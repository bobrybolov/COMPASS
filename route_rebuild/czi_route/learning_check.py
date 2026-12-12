"""D04 CHECK v2: a declared logical roster, shared inference, partial commits."""
from pathlib import Path
from copy import deepcopy
import numpy as np
from . import experiment_manager as E
from .core import atomic_json,file_hash,RouteError
from .remote_contracts import read_json,digest,require,RemoteError
from .learning_workflow import read_check
from .learning_check_metrics import POLICY,summarize,number
from .learning_reports import publish

REPORT='compass.experiment-check-report/2'
UNIT='compass.experiment-check-unit/2'


def cards(root,p,*,strict=False):
    from .learning_models import accept
    found={}
    for t in p['targets']:
        folder=Path(root)/'targets'/t
        if not (folder/'model-commit.json').exists():continue
        if strict:found[t]=accept(folder,p)
        else:
            card=read_json(folder/'model-card.json');commit=read_json(folder/'model-commit.json')
            require(commit==dict(card_sha256=file_hash(folder/'model-card.json'),plan_sha256=digest(p),weights_sha256=card['sha256']),
                    'LEARNING_MODEL_COMMIT','Изменена карта готовой модели.')
            found[t]=card
    return found


def variants(p,target,card=None):
    if card is not None:
        initial=p['initializations'][target][card['selected_candidate']]
        return ['BASE']+(['PARENT'] if initial['model_id'] is not None else [])+['CHILD']
    return ['BASE']+(['PARENT'] if any(i['model_id'] is not None for i in p['initializations'][target]) else [])+['CHILD']


def roster(root,p,selection,model_cards=None):
    model_cards=cards(root,p) if model_cards is None else model_cards;rows=[];conditional=[]
    for t in selection['targets']:
        if t not in model_cards and {i['model_id'] is None for i in p['initializations'][t]}=={True,False}:conditional.append(t)
    for source in selection['roster']:
        for arm in variants(p,source['target'],model_cards.get(source['target'])):rows.append(dict(source,variant=arm))
    return rows,conditional


def binding(p,selection,source,card,sha,runtime):
    from .learning_assembly import common_extent
    value=dict(plan_sha256=digest(p),source_id=source['id'],data_sha256=source['data']['sha256'],weights_sha256=sha,
        inference_profile_sha256=card['inference_profile_sha256'],route=p['route'],target=source['target'],
        evaluation_id=selection['generation_id'],runtime_sha256=digest(runtime),metric_policy=POLICY)
    extent=common_extent(selection.get('assembly',p.get('check_assembly')),source['target'])
    if extent:
        require(p['route']=='XY','XZ_XY_PROFILE','Нужен маршрут XY.')
        value['xy_support_policy']=extent
    return value


def weight_refs(root,p,target,card):
    initial=p['initializations'][target][card['selected_candidate']]
    result={'BASE':(E.checked(Path(root)/'pool',p['base_weights']),p['base_weights']['sha256']),
            'CHILD':(Path(root)/'targets'/target/card['file'],card['sha256'])}
    if initial['model_id'] is not None:result['PARENT']=(E.checked(Path(root)/'pool',initial['weights']),initial['weights']['sha256'])
    return result


def collect(root,*,model_cards=None,unit_cache=None):
    from .learning_run import plan
    from .learning_results import read_unit,check_runtime
    root=Path(root);p=plan(root);selection=read_check(root)
    require(selection['schema']=='compass.experiment-check-plan/2' and selection['run_id']==p['run_id']
            and selection['experiment_id']==p['experiment_id'],'LEARNING_CHECK_BINDING','Чужая CHECK-генерация.')
    model_cards=cards(root,p) if model_cards is None else model_cards
    expected,conditional=roster(root,p,selection,model_cards);sources={s['id']:s for s in selection['sources']}
    require(all(s['role']=='CHECK' and s['target'] in selection['targets'] and s['environment']==p['data_environment'] for s in sources.values())
            and not {s['native_identity'] for s in sources.values()}&{s['native_identity'] for s in p['sources']},
            'CHECK_TRAINING_FORBIDDEN','CHECK пересекается с TRAIN или имеет другую роль.')
    generation=root/'checks'/digest(selection);generation.mkdir(parents=True,exist_ok=True)
    if (generation/'selection.json').exists():require(read_json(generation/'selection.json')==selection,'LEARNING_CHECK_CHANGED','Изменён состав CHECK.')
    else:atomic_json(generation/'selection.json',selection)
    failures=read_json(generation/'source-failures.json') if (generation/'source-failures.json').exists() else {}
    ready=[];missing=[]
    for slot in expected:
        source=sources.get(slot['source_id']);card=model_cards.get(slot['target']);base=dict(slot)
        if source is None or not source['reference_ready']:
            missing.append(dict(base,state='WAIT_GT',reason='Нет закреплённой W/GT выбранного CHECK.'));continue
        if source['id'] in failures:missing.append(dict(base,**failures[source['id']]));continue
        if card is None:missing.append(dict(base,state='WAIT_MODEL',reason='Финальная модель ещё не закреплена.'));continue
        runtime=check_runtime(root,selection,slot['target'])
        if runtime is None:missing.append(dict(base,state='WAIT_RESULT',reason='CHECK этого канала не выполнялся.'));continue
        initial=p['initializations'][slot['target']][card['selected_candidate']]
        sha={'BASE':p['base_weights']['sha256'],'PARENT':initial['weights']['sha256'],'CHILD':card['sha256']}[slot['variant']]
        token=binding(p,selection,source,card,sha,runtime);path=generation/'units'/digest(token)/'result.json'
        if not (path.parent/'commit.json').exists():missing.append(dict(base,state='WAIT_RETURN',reason='Единица ещё не получена.'));continue
        names=('result.json','commit.json','labels.npz','labels.ome.tif')+ (('xy-observed.npz',) if token.get('xy_support_policy') else ())
        stamp=tuple((s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns) for s in ((path.parent/n).stat() for n in names))
        cached=(unit_cache or {}).get(str(path))
        if cached and cached[0]==stamp:unit=cached[1]
        else:
            unit=read_unit(path)
            if unit_cache is not None:unit_cache[str(path)]=(stamp,unit)
        require(unit['binding']==token and unit['source']==source,'LEARNING_CHECK_CHANGED','Чужая единица CHECK.')
        ready.append(dict(base,state='COMPLETE' if all(number(unit['metrics'],k) is not None for k in ('AP50','AP75')) else 'COMPLETE_UNDEFINED_METRIC',
            unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),metrics=unit['metrics'],weights_sha256=sha,CHECK_selection=False))
    unknown=deepcopy(selection['unknown_rosters'])
    for u in unknown:missing.append(u)
    complete_roster=not unknown and not conditional
    value=dict(schema=REPORT,run_id=p['run_id'],selection_sha256=digest(selection),roster=expected,rows=ready,missing=missing,
        unknown_rosters=unknown,conditional_parent_targets=conditional,roster_complete=complete_roster,
        expected_rows=len(expected) if complete_roster else None,known_expected_rows=len(expected),completed_rows=len(ready),
        numeric_complete=complete_roster and not missing and all(r['state']=='COMPLETE' for r in ready) and bool(ready),
        summary=summarize(ready,expected,unknown=unknown),metric_policy=POLICY,CHECK_tuning=False,scientific_qualification=False)
    return publish(root,generation,'CHECK_HEAD.json',value)


def execute(root,*,boundary=lambda:None,progress=lambda **kw:None,runtime=None,execution_profile=None,reference_root=None,only_target=None):
    from .learning_run import plan
    from .learning_backend import FullBackend,SyntheticBackend
    from .learning_results import read_unit,check_runtime,check_failure
    from .learning_catalog_contracts import capture_closure,read_evidence
    from .learning_data import fresh,require_volume_reference,arrays
    from .learning_assembly import common_extent
    from . import learning_observed as O
    from .learning_check_metrics import evaluate
    from .xy_protocol import FIXED,ADAPTIVE,PROFILE
    from .full_route_data import save_npz
    import tifffile
    root=Path(root);p=plan(root);selection=read_check(root);model_cards=cards(root,p,strict=True)
    if selection.get('executor'):
        from .learning_workflow import check_executor
        from .server.qualification import code_identity
        require(check_executor(p,selection)==code_identity(),'XZ_CHECK_EXECUTOR','Нужна закреплённая сборка CHECK.')
    require(only_target is None or only_target in selection['targets'],'LEARNING_CHECK_BINDING','Чужой канал CHECK.')
    if p['model_engine']=='FULL_CPSAM' and runtime is None:
        from .full_cellpose import runtime_check
        runtime=runtime_check(2)
    unit_cache={};collect(root,model_cards=model_cards,unit_cache=unit_cache)
    for source in selection['sources']:
        boundary();target=source['target']
        if only_target is not None and target!=only_target:continue
        if target not in model_cards or not source['reference_ready']:continue
        card=model_cards[target];actual=runtime or card['runtime'];check_runtime(root,selection,target,actual)
        weights=weight_refs(root,p,target,card);generation=root/'checks'/digest(selection)
        try:
            # A previously frozen closed CHECK can reopen without origin files.
            cached=root/'pool'/source['data']['file']
            if cached.is_file():E.checked(root/'pool',source['data']);read_evidence(root/'pool',source)
            else:
                if reference_root is None:fresh(source)
                origin=reference_root or selection['reference_root'];capture_closure(origin,root/'pool',source)
                E.capture(root/'pool',E.checked(origin,source['data']),expected_sha256=source['data']['sha256'])
            if p['route']=='ORTHOGONAL':require_volume_reference(source)
            extent=common_extent(selection.get('assembly',p.get('check_assembly')),target)
            if extent:
                require(p['route']=='XY' and card['inference_profile_sha256']==digest(PROFILE),'XZ_XY_PROFILE','Нужен закреплённый XY inference.')
                _,_,g=O.neutral(root/'pool',source,extent);O.normalization(source)
                authority=selection.get('assembly',p.get('check_assembly'))
                require(g['spacing_zyx_um']==authority['profiles'][target]['calibration']['spacing_zyx_um'],
                        'LEARNING_ASSEMBLY_GRID','Несовместимый физический шаг.')
        except (OSError,ValueError,RouteError,RemoteError) as error:
            check_failure(root,source,error);collect(root,model_cards=model_cards,unit_cache=unit_cache);continue
        check_failure(root,source)
        initial=p['initializations'][target][card['selected_candidate']]
        data=root/'dataset';data.mkdir(exist_ok=True)
        if not (data/'dataset.json').exists():atomic_json(data/'dataset.json',dict(targets={},sources=[]))
        cls=FullBackend if p['model_engine']=='FULL_CPSAM' else SyntheticBackend
        backend=cls(E.checked(root/'pool',initial['weights']),initial['weights']['sha256'],root/'pool',data,target,p['route'],actual,
            execution_profile=execution_profile,boundary=boundary,progress=progress,recipe=p['recipe'])
        backend.inference_profile=read_json(root/'targets'/target/'inference-profile.json')
        require(digest(backend.inference_profile)==card['inference_profile_sha256'],'LEARNING_CHECK_PROFILE','Изменился frozen inference profile.')
        try:
            for arm in variants(p,target,card):
                boundary();weight,sha=weights[arm];token=binding(p,selection,source,card,sha,actual)
                folder=generation/'units'/digest(token);path=folder/'result.json'
                if (folder/'commit.json').exists():require(read_unit(path)['binding']==token,'LEARNING_CHECK_CHANGED','Изменился CHECK cache.')
                else:
                    observed=None
                    if extent:
                        pred=O.prediction(root/'xy-inference-cache',root/'pool',source,extent,sha,backend.inference_profile,actual,
                            backend=backend,weight_path=weight,mode='BASE' if arm=='BASE' else ADAPTIVE if p['mode']=='ADAPTIVE' else FIXED,boundary=boundary)
                        labels=pred['labels'][pred['receipt']['binding']['grid']['core_indices']]
                        _,truth,support=arrays(root/'pool',source)
                        metric=evaluate(truth,labels,support,source['geometry']['spacing_zyx_um'],'XY')
                        observed=O.payload(folder,pred)
                    else:
                        backend.open_weights(weight,sha);metric,labels=backend.predict_source(source,folder/'inference')
                    folder.mkdir(parents=True,exist_ok=True);save_npz(folder/'labels.npz',dict(labels=np.asarray(labels,np.uint32)))
                    g=source['geometry'];tifffile.imwrite(folder/'labels.ome.tif',np.asarray(labels,np.uint32),ome=True,compression='zlib',
                        metadata=dict(axes='ZYX',PhysicalSizeZ=g['spacing_zyx_um'][0],PhysicalSizeY=g['spacing_zyx_um'][1],PhysicalSizeX=g['spacing_zyx_um'][2]))
                    unit=dict(schema=UNIT,binding=token,source=source,geometry=g,metrics=metric,actual_runtime=actual,
                        mask_sha256=file_hash(folder/'labels.npz'),tiff_sha256=file_hash(folder/'labels.ome.tif'),
                        data_environment=p['data_environment'],model_engine=p['model_engine'],scientific_qualification=False)
                    if observed is not None:unit['xy_observed']=observed
                    atomic_json(path,unit);atomic_json(folder/'commit.json',dict(result_sha256=file_hash(path),binding_sha256=digest(token)))
                value=collect(root,model_cards=model_cards,unit_cache=unit_cache)
                progress(stage='CHECK',target=target,completed=value['completed_rows'],total=value['expected_rows'] or value['known_expected_rows'],variant=arm,scene=source['scene_id'])
        finally:backend.close()
    return collect(root,model_cards=model_cards)
