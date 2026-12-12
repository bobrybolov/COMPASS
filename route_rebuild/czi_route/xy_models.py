"""Per-target model acceptance; XY candidates cannot masquerade as 3D model sets."""
from pathlib import Path
from .core import atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,digest,require
from .xy_protocol import RECIPE,PROFILE,FIXED,ADAPTIVE,targets,Controller,recipe_for

def accept(folder,*,target,mode,input_sha256,environment):
    return _accept(folder,target=target,mode=mode,input_sha256=input_sha256,environment=environment)


def accept_archived_weights(folder,weight,*,target,mode,input_sha256,environment):
    """Explicit relocated immutable weights; metadata checks are unchanged."""
    return _accept(folder,target=target,mode=mode,input_sha256=input_sha256,environment=environment,relocated=Path(weight))


def _accept(folder,*,target,mode,input_sha256,environment,relocated=None):
    folder=Path(folder).resolve();card=read_json(folder/'model_manifest.json');plan=read_json(folder/'plan.json');report=read_json(folder/'training-report.json')
    require(all(not (folder/n).is_symlink() for n in ('model_manifest.json','plan.json','training-report.json','selection.json')),'XY_MODEL_CHANGED','Model evidence не должен быть symlink.')
    recipe=recipe_for(card['recipe_sha256'])
    n=card.get('epochs');require(card.get('schema')=='compass.xy-model/1' and card.get('geometry')=='YX_ONLY' and card.get('target')==target
        and card.get('mode')==mode and mode in (FIXED,ADAPTIVE) and card.get('training_input_sha256')==input_sha256,
        'XY_MODEL_IDENTITY','Чужой режим,канал или TRAIN модели.')
    require(type(n) is int and n in range(10,101,10) and card['updates']==18*n and card['sections_per_epoch']==18
        and (mode!=FIXED or n==100) and card.get('fresh_final_from_base') is True and card['CHECK_used'] is False,
        'XY_FINAL_REQUIRED','Нужны завершённые final веса XY с точной дозой.')
    require(card['base_sha256']==MODEL_SHA256 and card['recipe_sha256']==plan['recipe_sha256']==digest(recipe) and card['profile_sha256']==digest(PROFILE)
        and card['plan_sha256']==digest(plan)==report['plan_sha256'] and plan['mode']==mode and plan['target']==target
        and card['runtime']==plan['runtime'] and card['source_TRAIN']==plan['sources'] and len(set(plan['sources']))==2
        and card['training_input_sha256']==plan['input_sha256'] and report['model']==card and report['selection']==card['selection']
        and report['state']=='FINAL_MODEL_READY' and card.get('scientific_qualification') is False
        and read_json(folder/'selection.json')==card['selection'],'XY_MODEL_EVIDENCE','Не совпали план,выбор и final-модель.')
    kind='FULL_CPSAM_V2_REAL_XY' if environment=='REAL' else 'SYNTHETIC_XY_NOT_CPSAM'
    require(card['model_kind']==kind,'XY_ENVIRONMENT','SYN-модель не может попасть в real CHECK.')
    if environment=='REAL':
        r=card['runtime'];require(r['device'] in ('cpu','cuda') and r['dtype']=='float32' and r.get('AMP') is False
            and r.get('cellpose',r.get('versions',{}).get('cellpose'))=='4.2.1.1' and str(r.get('torch',r.get('versions',{}).get('torch',''))).split('+')[0]=='2.14.0','XY_RUNTIME','Нужен закреплённый полный float32 CPSAM.')
    if mode==ADAPTIVE:
        c=Controller.restore(report['controller']);require(c.selection()==card['selection'],'XY_MODEL_SELECTION','Не воспроизводится выбор E.')
    else:require(card['selection']['state']=='FIXED_DOSE' and card['selection']['selected_epochs']==100,'XY_MODEL_SELECTION','Нужна последняя100-я эпоха.')
    weight=relocated if relocated is not None else folder/card['file']
    require(card['file']=='last_model.pt' and (relocated is not None or weight.resolve().is_relative_to(folder))
            and weight.is_file() and not weight.is_symlink() and file_hash(weight)==card['sha256'],'XY_MODEL_CHANGED','Изменён checkpoint.')
    return card

def collection(root,plan):
    root=Path(root);models={};outcomes={}
    for target in plan['targets']:
        folder=root/'targets'/target;path=folder/'training-report.json'
        if not path.exists():continue
        report=read_json(path);outcomes[target]=report['state']
        if report['model']:
            card=accept(folder,target=target,mode=plan['mode'],input_sha256=plan['input_sha256'],environment=plan['environment_kind'])
            models[target]=dict(target=target,manifest_file=str((folder/'model_manifest.json').relative_to(root)),
                manifest_sha256=file_hash(folder/'model_manifest.json'),checkpoint_file=str((folder/'last_model.pt').relative_to(root)),
                checkpoint_sha256=card['sha256'],mode=plan['mode'],epochs=card['epochs'])
    value=dict(schema='compass.xy-model-collection/1',project_id=plan['project_id'],run_id=plan['run_id'],mode=plan['mode'],
        targets=plan['targets'],models=models,outcomes=outcomes,training_input_sha256=plan['input_sha256'],profile_sha256=digest(PROFILE),
        environment_kind=plan['environment_kind'],scientific_qualification=False)
    atomic_json(root/'model-collection.json',value);return value

def validate_collection(path,*,project_id,environment):
    path=Path(path).resolve();value=read_json(path)
    require(value.get('schema')=='compass.xy-model-collection/1' and value['project_id']==project_id and value['environment_kind']==environment
        and value['targets']==targets(value['targets']) and set(value['models'])<=set(value['targets']) and value['mode'] in (FIXED,ADAPTIVE),
        'XY_COLLECTION','Неверная XY collection.')
    for target,entry in value['models'].items():
        manifest=(path.parent/entry['manifest_file']).resolve();weight=(path.parent/entry['checkpoint_file']).resolve()
        require(not (path.parent/entry['manifest_file']).is_symlink() and not (path.parent/entry['checkpoint_file']).is_symlink()
            and manifest.is_relative_to(path.parent) and weight.is_relative_to(manifest.parent) and file_hash(manifest)==entry['manifest_sha256']
            and file_hash(weight)==entry['checkpoint_sha256'],'XY_MODEL_CHANGED','Изменился путь/хэш принятой модели.')
        card=accept(manifest.parent,target=target,mode=value['mode'],input_sha256=value['training_input_sha256'],environment=environment)
        require(card['sha256']==entry['checkpoint_sha256'],'XY_MODEL_CHANGED','Изменены веса collection.')
    return value
