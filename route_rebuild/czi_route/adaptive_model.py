"""Additive P08/0.5 model reader. Fixed50 contracts stay strict and separate."""
from .core import TARGETS,MODEL_SHA256
from .remote_contracts import require,sha256,digest
from .adaptive_protocol import protocol_identity,AdaptiveController

def validate_card(card,target,provenance):
    expected=provenance['training_input'];binding=provenance['binding'];policy=card.get('selected_policy',{})
    epochs=card.get('epochs')
    require(card.get('schema')=='compass.adaptive-model/1' and card.get('model_kind')=='FULL_CPSAM_V2_REAL_ADAPTIVE'
        and card.get('target')==target and card.get('file')=='last_model.pt' and type(epochs) is int and 10<=epochs<=100 and epochs%10==0
        and card.get('updates')==50*epochs and card.get('sections_per_epoch')==50 and card.get('fold_sections_per_epoch')==25,
        'MODEL_FINAL_REQUIRED','Нужна финальная адаптивная модель:25 сечений/fold,50/final.')
    require(card.get('selection')=='FRESH_BASE_TWO_TRAIN_SELECTED_POLICY' and all(card.get(k) is True for k in ('fresh_final_from_base','new_final_optimizer','new_final_sampler'))
        and policy.get('state')=='SELECTED_TRAINING_POLICY' and policy.get('selected_epochs')==epochs and policy.get('final_updates')==epochs*50
        and policy.get('fold_updates')==epochs*25 and policy.get('CHECK_arrays_read')==0 and policy.get('exposure_transfer')=='SAME_EPOCH_PASSES_PER_STACK',
        'MODEL_SELECTED_POLICY','Нет корректной выбранной политики нового финального обучения.')
    require(card.get('source_TRAIN')==expected['source_TRAIN'] and len(set(expected['source_TRAIN']))==2 and card.get('CHECK_arrays_read')==0
        and card.get('input_manifest_sha256')==expected['input_manifest_sha256'] and card.get('protocol_sha256')==expected['protocol_sha256']==protocol_identity()
        and card.get('profile_sha256')==expected['profile_sha256'] and card.get('base_model_sha256')==MODEL_SHA256,
        'MODEL_TRAIN_BINDING','Не совпали TRAIN, базовые веса, P08 или frozen3D профиль.')
    require(policy.get('protocol_sha256')==card['protocol_sha256'] and policy.get('profile_sha256')==card['profile_sha256'],'MODEL_SELECTED_POLICY','Политика выбрана по другому профилю.')
    for key in ('sha256','dataset_sha256','plan_sha256','protocol_sha256','profile_sha256'):sha256(card.get(key))
    runtime=card.get('runtime',{})
    require(runtime.get('source_hash')==binding['source_hash'] and runtime.get('device') in ('cuda','cpu') and runtime.get('dtype')=='float32'
        and runtime.get('AMP') is False and runtime.get('TF32') is False and runtime.get('compile') is False
        and runtime.get('cellpose')=='4.2.1.1' and str(runtime.get('torch','')).split('+')[0]=='2.14.0',
        'MODEL_RUNTIME_BINDING','Не совпал закреплённый полный Cellpose/runtime.')
    require(card.get('scientific_model_C') is False and card.get('quality_metrics') is None and card.get('scientific_qualification') is False,
        'MODEL_QUALITY_SCOPE','TRAIN-выбор не является независимой CHECK или научной квалификацией.')
    return card

def validate_evidence(card,plan,report):
    require(digest(plan)==card['plan_sha256'] and plan['target']==card['target'] and plan['sources']==card['source_TRAIN']
        and plan['input_manifest_sha256']==card['input_manifest_sha256'] and plan['dataset_sha256']==card['dataset_sha256']
        and plan['profile_sha256']==card['profile_sha256'] and plan['runtime']==card['runtime'],'MODEL_PLAN_CHANGED','Нет исходного плана данной модели.')
    controller=AdaptiveController.restore(report['controller'])
    require(controller.select()==card['selected_policy'] and report.get('model')==card and report.get('state')=='FINAL_MODEL_READY'
        and report.get('plan_sha256')==card['plan_sha256'],'MODEL_SELECTED_POLICY','Журнал взаимных проверок не воспроизводит выбранную дозу.')
    return controller

def consumable(card,target,weights_sha256):
    """Server P09 gate after client provenance checks and explicit O15 qualification."""
    epochs=card.get('epochs')
    return (card.get('schema')=='compass.adaptive-model/1' and card.get('model_kind')=='FULL_CPSAM_V2_REAL_ADAPTIVE'
        and card.get('target')==target and card.get('sha256')==weights_sha256 and type(epochs) is int and 10<=epochs<=100 and epochs%10==0
        and card.get('updates')==epochs*50 and card.get('selection')=='FRESH_BASE_TWO_TRAIN_SELECTED_POLICY'
        and card.get('selected_policy',{}).get('state')=='SELECTED_TRAINING_POLICY' and card.get('protocol_sha256')==protocol_identity()
        and card.get('fresh_final_from_base') is True and card.get('CHECK_arrays_read')==0)
