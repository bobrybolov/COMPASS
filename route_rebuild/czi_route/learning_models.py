"""Strict new model cards; legacy readers are called, never weakened."""
import copy
from pathlib import Path

from .core import TARGETS, MODEL_SHA256, atomic_json, file_hash
from .remote_contracts import digest, read_json, require
from .learning_protocol import RECIPE
from . import experiment_manager as E

SCHEMA='compass.experiment-model/1'


def validate_card(card, plan, path):
    require(card.get('schema')==SCHEMA and card['experiment_id']==plan['experiment_id'] and card['run_id']==plan['run_id']
            and card['plan_sha256']==digest(plan) and card['target'] in plan['targets'] and card['route']==plan['route']
            and card['data_environment']==plan['data_environment'] and card['model_engine']==plan['model_engine']
            and card['recipe_sha256']==plan['recipe_sha256']==digest(plan['recipe']) and card['base_root_sha256']==MODEL_SHA256,
            'LEARNING_MODEL_BINDING','Модель не совпала с экспериментом/планом/рецептом.')
    target=card['target']
    require(type(card.get('selected_candidate')) is int and 0<=card['selected_candidate']<len(plan['initializations'][target]),
            'LEARNING_MODEL_INITIAL','Неизвестный исходный вариант.')
    candidate=plan['initializations'][target][card['selected_candidate']]
    require(card['initialization_sha256']==candidate['weights']['sha256'] and card['parent_model_id']==candidate['model_id']
            and card['fresh_final_from_declared_initial'] is True and card['new_final_optimizer'] is True
            and card['CHECK_used_for_selection'] is False and card['scientific_qualification'] is False,
            'LEARNING_MODEL_INITIAL','Не совпало происхождение финальных весов.')
    require(card['model_kind']==('FULL_CPSAM_V2_EXPERIMENT' if plan['model_engine']=='FULL_CPSAM' else 'SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM')
            and card['epochs'] in range(10,101,10) and card['updates']==card['epochs']*card['dose']['updates_per_epoch']
            and (plan['mode']!='FIXED_100' or card['epochs']==100), 'LEARNING_MODEL_DOSE','Нужна завершённая final-модель с точной дозой.')
    from .learning_protocol import dose
    sources=[s for s in plan['sources'] if s['target']==target]
    require(card['dose']==dose(sources,plan['route'],recipe=plan['recipe']) and card['source_TRAIN']==sorted(s['id'] for s in sources),
            'LEARNING_MODEL_DOSE','Изменён состав TRAIN или равновесная доза n.')
    biological=sorted({s['biological_unit_id'] for s in sources})
    require(card['trained_biological_units']==sorted(set(biological)|set(candidate['trained_biological_units']))
            and card['exposure']==dict(source_identities=sorted({s['native_identity'] for s in sources}),biological_units=biological,history_known=candidate['ancestry']['history_known'])
            and card['selection_model_ids']==[i['model_id'] for i in plan['initializations'][target] if i['model_id']],
            'LEARNING_MODEL_LINEAGE','История n/TRAIN/подбора не совпала с исходным планом.')
    require(file_hash(Path(path))==card['sha256'],'LEARNING_MODEL_CHANGED','Изменились финальные веса.')
    return card


def accept(folder, plan):
    return _accept(folder,plan)


def accept_archived_weights(folder,plan,weight):
    """Explicit relocated immutable weights; metadata checks are unchanged."""
    return _accept(folder,plan,relocated=Path(weight))


def _accept(folder, plan, *, relocated=None):
    folder=Path(folder);card=read_json(folder/'model-card.json');commit=read_json(folder/'model-commit.json')
    require(commit==dict(card_sha256=file_hash(folder/'model-card.json'),plan_sha256=digest(plan),weights_sha256=card['sha256']),
            'LEARNING_MODEL_COMMIT','Не подтверждена атомарная публикация модели.')
    weight=relocated if relocated is not None else folder/card['file']
    require(card['file']=='last_model.pt' and weight.is_file() and not weight.is_symlink(),'LEARNING_MODEL_PATH','Чужой путь модели.')
    validate_card(card,plan,weight)
    inference=read_json(folder/'inference-profile.json')
    require(digest(inference)==card['inference_profile_sha256'],'LEARNING_MODEL_PROFILE','Изменён закреплённый профиль применения.')
    if plan['route']=='XY':
        from .xy_protocol import PROFILE
        require(inference==PROFILE,'LEARNING_MODEL_PROFILE','Изменён независимый XY-маршрут.')
    else:
        from .adaptive_profiles import recipe,target_profile
        refs=inference['D_reference']['sources'];sources=[s['id'] for s in plan['sources'] if s['target']==card['target']]
        require([r['source'] for r in refs]==sources,'LEARNING_MODEL_PROFILE','Профиль получен по чужим TRAIN.')
        expected=target_profile(recipe(),refs);expected['learning_profile']=dict(schema='compass.learning-inference-profile/1',TRAIN=sources,role='GRADIENT_TRAIN_ONLY',CHECK_used=False)
        require(inference==expected,'LEARNING_MODEL_PROFILE','Не воспроизводится замороженный 3D профиль.')
    report=read_json(folder/'training-report.json')
    require(report['model']==card and report['state']=='FINAL_MODEL_READY' and report['plan_sha256']==digest(plan)
            and report['selection']['selected_candidate']==card['selected_candidate'] and report['selection']['selected_epochs']==card['epochs'],
            'LEARNING_MODEL_REPORT','Нет связанного отчёта финального обучения.')
    require(selection_evidence(plan,card['target'],report['candidate_evidence'])==report['selection'],
            'LEARNING_MODEL_SELECTION','Не воспроизводится выбор исходного варианта.')
    if plan.get('route_execution_contract'):validate_route_dose(plan,card['target'],report)
    return card


def selection_evidence(plan,target,evidence):
    from .learning_protocol import Controller,choose,aggregate
    selections={}
    require(set(evidence)=={str(i) for i in range(len(plan['initializations'][target]))},
            'LEARNING_MODEL_SELECTION','Неполный набор исходных вариантов.')
    for key,row in evidence.items():
        if plan['mode']=='ADAPTIVE' or len(evidence)>1:
            controller=Controller.restore(row['controller'],row['baseline_individual'],recipe=plan['recipe'])
            require(controller.fixed==(plan['mode']=='FIXED_100') and controller.state!='RUNNING','LEARNING_MODEL_SELECTION','Незавершённая или чужая TRAIN-политика.')
            require(plan['recipe'].get('metric_policy') or all(v.get('positive_instances',0)>0 for v in row['baseline_individual'].values()),'LEARNING_MODEL_SELECTION','Нет положительной TRAIN reference.')
            source_map={s['id']:s for s in plan['sources'] if s['target']==target}
            val=[source_map[s] for f in plan['folds'][target] for s in f['validation']]
            require(controller.baseline==aggregate(row['baseline_individual'],val)
                    and controller.selection()==row['selection'],'LEARNING_MODEL_SELECTION','Не воспроизводится TRAIN-политика.')
            for event in controller.events:
                require(plan['recipe'].get('metric_policy') or all(v.get('positive_instances',0)>0 for v in event['individual'].values()),'LEARNING_MODEL_SELECTION','Отсутствующая TRAIN-оценка не допускается к подбору.')
                score=aggregate(event['individual'],val)
                require(score['AP50']==event['score'] and score['AP75']==event['AP75'],
                        'LEARNING_MODEL_SELECTION','Изменено равновесное среднее по n.')
        else:require(row['selection']==dict(state='FIXED_DOSE',selected_epochs=100,score=None,LR_changes=[],CHECK_used=False),
                     'LEARNING_MODEL_SELECTION','Неверная фиксированная доза.')
        selections[key]=row['selection']
    return choose(selections,plan['initializations'][target])


def no_gain(folder,plan,target):
    value=read_json(Path(folder)/'training-report.json')
    require(value['state']=='NO_INNER_GAIN' and value['model'] is None and value['plan_sha256']==digest(plan) and value['CHECK_used'] is False
            and selection_evidence(plan,target,value['candidate_evidence']) is None,
            'LEARNING_MODEL_SELECTION','Не воспроизводится отказ по TRAIN; незавершённость не является отсутствием прироста.')
    if plan.get('route_execution_contract'):
        validate_route_dose(plan,target,value)
        require(not (Path(folder)/'last_model.pt').exists() and not (Path(folder)/'model-commit.json').exists(),
                'MODEL_PROVENANCE_CONFLICT','Поиск без прироста не является моделью.')
    return value


def validate_route_dose(plan,target,report):
    """A claimed terminal has an observed contiguous optimizer history,
    not a count inferred from an epoch limit or a checkpoint filename."""
    from .learning_epoch_history import audit
    from .learning_protocol import dose, learning_rate
    from .remote_contracts import relative, sha256
    source={s['id']:s for s in plan['sources'] if s['target']==target}
    recipe=plan['recipe']
    expected={}
    for candidate,evidence in report['candidate_evidence'].items():
        controller=evidence.get('controller',{})
        events=controller.get('events',[])
        if plan['mode']=='FIXED_100' and len(plan['initializations'][target])==1:
            require(not controller,'LEARNING_MODEL_SELECTION','Неверная фиксированная доза.')
        if events:
            for fold in plan['folds'][target]:
                size=dose([source[s] for s in fold['fit']],plan['route'],recipe=recipe)['updates_per_epoch']
                expected['C'+candidate+'-'+fold['id']]=(size,events[-1]['epoch'],controller['changes'])
    if report['model']:
        card=report['model']
        require(card['target']==target and card['epochs']==report['selection']['selected_epochs'],
                'LEARNING_MODEL_BINDING','Отчёт другого плана.')
        size=dose(list(source.values()),plan['route'],recipe=recipe)['updates_per_epoch']
        expected['FINAL']=(size,card['epochs'],report['selection']['LR_changes'])
    rows=audit(report['epoch_history']);counts={}
    for r in rows:
        stage=r['fold']
        require(stage in expected,'LEARNING_EPOCH_HISTORY','Не воспроизводится финальная доза.')
        size,limit,changes=expected[stage]
        # Reductions start on an epoch boundary. Inside an epoch warm-up
        # is monotone, so its endpoints determine all three recorded LR values.
        first=(r['epoch']-1)*size
        last=first+size
        low=learning_rate(first,size,changes,recipe=recipe)
        high=learning_rate(last-1,size,changes,recipe=recipe)
        require(r['epoch']<=limit and first==counts.get(stage,0)
                and r['first_measured']==r['start_update']==first+1
                and r['last_measured']==r['end_update']==last
                and r['lr_min']==low and r['lr_max']==r['lr_last']==high,
                'LEARNING_EPOCH_HISTORY','Не воспроизводится финальная доза.')
        counts[stage]=last
    actual=dict(by_stage=counts,search=sum(v for k,v in counts.items() if k!='FINAL'),final=counts.get('FINAL',0),total=sum(counts.values()))
    require({k:size*limit for k,(size,limit,_) in expected.items()}==counts and report['actual_dose']==actual
            and report.get('CHECK_used',False) is False,
            'LEARNING_MODEL_DOSE','Не воспроизводится финальная доза.')
    sha256(report['calibration_sha256'])
    events=set();paths=set()
    for e in report['checkpoint_history']:
        stage=e['stage'];update=e['update'];path=Path(relative(e['file']))
        sha256(e['sha256'])
        require(stage in counts and e['plan_sha256']==digest(plan) and type(update) is int
                and 0<update<=counts[stage] and type(e['retained']) is bool
                and path.parts[:2]==('states',stage) and len(path.parts)>2
                and (stage,update) not in events and path not in paths,
                'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')
        events.add((stage,update));paths.add(path)
    require(all((stage,epoch*size) in events for stage,(size,limit,_) in expected.items()
                for epoch in range(recipe['checkpoint_epochs'],limit+1,recipe['checkpoint_epochs'])),
            'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')


def register(experiment, run_root, target):
    root=Path(run_root);plan=read_json(root/'plan.json');folder=root/'targets'/target;card=accept(folder,plan)
    require(card['target']==target,'LEARNING_MODEL_BINDING','Отчёт другого плана.')
    weights=E.capture(experiment,folder/card['file'],expected_sha256=card['sha256'],immutable=True);descriptor=E.capture(experiment,folder/'model-card.json')
    row=dict(experiment_id=plan['experiment_id'],target=target,route=plan['route'],parent_model_id=card['parent_model_id'],
             selection_model_ids=card['selection_model_ids'],weights=weights,card=descriptor,model_engine=plan['model_engine'],data_environment=plan['data_environment'],
             exposure=copy.deepcopy(card['exposure']),trained_biological_units=card['trained_biological_units'],
             run_id=plan['run_id'],model_kind=card['model_kind'],status='FINAL_MODEL_READY',runtime=card['runtime'],
             profile_sha256=card['inference_profile_sha256'],origin='EXPERIMENT_LEARNING',scientific_qualification=False)
    current=E.read(experiment)
    existing=next((mid for mid,m in current['models'].items() if m['card']['sha256']==descriptor['sha256'] and m['weights']['sha256']==weights['sha256']),None)
    return existing if existing else E.register_model(experiment,row)[0]


def legacy_history(value,project_id,target,scene_ids,root,input_sha256):
    """Confirm actual frozen W/GT, otherwise retain explicitly unknown ancestry."""
    keys={E.scene_key(value,project_id,s) for s in scene_ids}
    rows=[s for s in value['sources'].values() if E.scene_key(value,s['project_id'],s['scene_id']) in keys and s['target']==target and s['role']=='TRAIN']
    if {E.scene_key(value,s['project_id'],s['scene_id']) for s in rows}!=keys:
        return rows,False,'ORIGINAL_TRAIN_BINDINGS_MISSING'
    root=Path(root);candidates=[root/'inputs/train/input.json',Path(value['projects'][project_id]['directory'])/'.compass-model-return'/('input-'+input_sha256+'.json')]
    launch=root/'launch-plan.json'
    if launch.is_file():
        manifest=read_json(launch).get('input_manifest')
        if manifest:candidates.append(Path(manifest))
    for path in candidates:
        if not path.is_file() or file_hash(path)!=input_sha256:continue
        manifest=read_json(path);sources=manifest.get('sources',[])
        origin=manifest.get('project_id') or project_id
        if E.canonical(value,origin)!=E.canonical(value,project_id) or {E.scene_key(value,origin,s.get('scene_key')) for s in sources}!=keys:continue
        exact=[]
        for source in sources:
            if not source.get('role','').startswith('TRAIN') or target not in source.get('targets',{}):break
            reference=source['targets'][target]
            matches=[s for s in rows if E.scene_key(value,s['project_id'],s['scene_id'])==E.scene_key(value,origin,source['scene_key']) and s['provenance'].get('W_sha256')==source['W']['sha256']
                     and s['provenance'].get('GT_sha256')==reference['snapshot']['sha256']
                     and s['provenance'].get('preparation_sha256')==source['preparation_manifest']['sha256']]
            if not matches:break
            exact.extend(matches)
        else:
            require(file_hash(path)==input_sha256,'LEARNING_MODEL_HISTORY','Frozen TRAIN изменился при проверке происхождения.')
            return exact,True,'EXACT_FROZEN_W_GT_PREPARATION_BINDING'
    return rows,False,'LEGACY_FROZEN_TRAIN_NOT_VERIFIED_SCENE_NAMES_ARE_INSUFFICIENT'


def import_xy(experiment, collection):
    """Old XY/1 is accepted by its original validator, then gains an envelope."""
    from .xy_models import validate_collection, accept as legacy_accept
    file=Path(collection).resolve();old=read_json(file);v=E.read(experiment);pid=old['project_id']
    require(pid in v['projects'],'LEARNING_MODEL_PROJECT','Сначала подключите проект исходной модели.')
    environment=v['projects'][pid]['environment']
    validate_collection(file,project_id=pid,environment=environment)
    imported=[]
    for target,row in old['models'].items():
        folder=(file.parent/row['manifest_file']).parent
        card=legacy_accept(folder,target=target,mode=old['mode'],input_sha256=old['training_input_sha256'],environment=environment)
        source_rows,history_known,history_reason=legacy_history(v,pid,target,card['source_TRAIN'],file.parent,old['training_input_sha256'])
        envelope=dict(experiment_id=v['experiment_id'],target=target,route='XY',parent_model_id=None,selection_model_ids=[],
                weights=E.capture(experiment,file.parent/row['checkpoint_file'],expected_sha256=row['checkpoint_sha256']),card=E.capture(experiment,folder/'model_manifest.json'),
                model_engine='FULL_CPSAM' if environment=='REAL' else 'ANALYTICAL',data_environment=environment,
                exposure=dict(source_identities=sorted({s['native_identity'] for s in source_rows}),biological_units=[v['projects'][pid]['biological_unit_id']],history_known=history_known),
                trained_biological_units=[v['projects'][pid]['biological_unit_id']],run_id=old['run_id'],model_kind=card['model_kind'],status='FINAL_MODEL_READY',runtime=card['runtime'],
                profile_sha256=card['profile_sha256'],origin='LEGACY_XY_STRICT_READER',history_reason=history_reason,scientific_qualification=False)
        mid,_=E.register_model(experiment,envelope);imported.append(mid)
    return imported


def common(experiment, models, *, conditions, title='Общий комплект эксперимента'):
    v=E.read(experiment)
    require(set(models)==set(TARGETS),'LEARNING_COMMON_TARGETS','Нужны все три канала общего комплекта.')
    rows=[v['models'][models[t]] for t in TARGETS]
    require(all(r['target']==t for t,r in zip(TARGETS,rows)) and len({r['route'] for r in rows})==1
            and len({r['data_environment'] for r in rows})==1 and len({r['model_engine'] for r in rows})==1,
            'LEARNING_COMMON_MIXED','Несовместимые каналы/маршруты/типы моделей.')
    from .learning_common import validate
    validate(experiment,conditions,models)
    row=dict(schema='compass.experiment-common-model-set/1',experiment_id=v['experiment_id'],title=title,models=models,
             weights={t:v['models'][models[t]]['weights']['sha256'] for t in TARGETS},conditions=conditions,
             CHECK_selection=False,scientific_qualification=False)
    key=digest(row)
    E.update(experiment,lambda x:x['common_sets'].update({key:row}),expected_revision=v['revision'])
    return key


def import_models(experiment, path):
    path=Path(path).resolve();value=read_json(path)
    if value.get('schema')=='compass.xy-model-collection/1':return import_xy(experiment,path)
    if value.get('schema')=='compass.experiment-model-collection/1':
        return [register(experiment,path.parent,t) for t in value['models']]
    if value.get('schema')=='compass.model-return/1':
        require(value.get('model_set_file') and value.get('model_set_sha256'),'LEARNING_MODEL_SET','Возврат ещё не содержит полного принятого комплекта.')
        from .remote_contracts import relative
        file=path.parent/relative(value['model_set_file'])
        require(file_hash(file)==value['model_set_sha256'],'LEARNING_MODEL_CHANGED','Изменился принятый комплект.')
        return import_models(experiment,file)
    require(value.get('schema')=='compass.final-model-set/1','LEARNING_MODEL_FORMAT','Выберите принятый model-collection или final-model-set.')
    from .model_return import validate_real_card,validate_generation
    from .remote_contracts import relative
    v=E.read(experiment);pid=value['project_id'];require(pid in v['projects'],'LEARNING_MODEL_PROJECT','Сначала подключите проект исходного комплекта.')
    require(v['projects'][pid]['environment']=='REAL','LEARNING_MODEL_ENVIRONMENT','Реальные модели нельзя выдать за SYN.')
    provenance=value['provenance'];cards={};resolved={}
    for target,entry in value['models'].items():
        manifest=path.parent/relative(entry['manifest_file']);weight=path.parent/relative(entry['checkpoint_file'])
        require(manifest.resolve().is_relative_to(path.parent) and weight.resolve().is_relative_to(path.parent)
                and file_hash(manifest)==entry['manifest_sha256'] and file_hash(weight)==entry['checkpoint_sha256'],
                'LEARNING_MODEL_CHANGED','Изменены файлы прежнего принятого комплекта.')
        card=validate_real_card(read_json(manifest),target,provenance)
        require(card['sha256']==entry['checkpoint_sha256'],'LEARNING_MODEL_CHANGED','Веса другого manifest.')
        if card['schema']=='compass.adaptive-model/1':
            from .adaptive_model import validate_evidence
            validate_evidence(card,read_json(manifest.parent/'plan.json'),read_json(manifest.parent/'adaptive-report.json'))
        cards[target]=card;resolved[target]=(manifest,weight)
    validate_generation(cards);result=[]
    for target,card in cards.items():
        scene_ids=provenance['training_input']['source_TRAIN']
        sources,history_known,history_reason=legacy_history(v,pid,target,scene_ids,path.parent,provenance['training_input']['input_manifest_sha256'])
        manifest,weight=resolved[target];bio=v['projects'][pid]['biological_unit_id']
        row=dict(experiment_id=v['experiment_id'],target=target,route='ORTHOGONAL',parent_model_id=None,selection_model_ids=[],
                 weights=E.capture(experiment,weight,expected_sha256=card['sha256']),card=E.capture(experiment,manifest),model_engine='FULL_CPSAM',data_environment='REAL',
                 exposure=dict(source_identities=sorted({s['native_identity'] for s in sources}),biological_units=[bio],history_known=history_known),
                 trained_biological_units=[bio],run_id=provenance['binding'].get('job_id',provenance['binding'].get('batch_id',digest(value))),
                 model_kind=card['model_kind'],status='FINAL_MODEL_READY',runtime=card.get('runtime',{}),profile_sha256=card.get('profile_sha256',card['protocol_sha256']),
                 origin='LEGACY_3D_STRICT_READER',history_reason=history_reason,scientific_qualification=False)
        mid,_=E.register_model(experiment,row);result.append(mid)
    return result
