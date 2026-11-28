"""Versioned XY QC evidence. No thresholds are fitted and CHECK is never a donor."""
from pathlib import Path
import math
import numpy as np
from .analysis_contracts import (require, sealed, verify_sealed, read, check_binding,
    file_binding, file_hash, identity, inside, atomic_json, TARGETS)

PROFILE = 'compass.analysis-qc-profile/2'
CHANNEL_PROFILE = 'compass.analysis-qc-profile/3'
XY_PROFILES = (PROFILE, CHANNEL_PROFILE)
PRIORITY_TARGET = '488_soma'
DIAGNOSTICS = 'compass.xy-qc-diagnostics/1'
EVIDENCE = 'compass.xy-qc-train-evidence/1'
ROUTE = 'SLICE_2D_STITCH_ANISOTROPIC'
LIMITATIONS = ['ENGINEERING_NOT_ACCURACY', 'CELLPROB_SUPPORT_PARTLY_REPEATS_MASK_CONSTRUCTION',
              'NOT_BIOLOGICAL_QUALIFICATION', 'NO_AUTOMATIC_EXCLUSION']
VARIANT_FIELDS = ('weights_sha256', 'preparation_sha256', 'model_input_contract_sha256',
                  'inference_profile_sha256', 'runtime_sha256', 'assembly_profile_sha256')


def hex_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)


def execution_identity(unit):
    return dict(weights_sha256=unit.get('model_sha256'), preparation_sha256=unit.get('preparation_sha256'),
                model_input_contract_sha256=unit.get('model_input_contract_sha256'),
                inference_profile_sha256=unit.get('inference_profile_sha256'),
                runtime_sha256=identity(unit['runtime']) if unit.get('runtime') else None,
                assembly_profile_sha256=unit.get('profile_sha256'))


def variant(unit):
    """Use registered P05 generation, never a scene's shape or source-Z.

    Legacy inputs without an admitted generation retain the conservative exact
    manifest condition. A common preparation recipe is never guessed.
    """
    result=execution_identity(unit);native=unit.get('native') or {}
    native_generation=native.get('preparation_generation')
    if native_generation:
        require(native_generation['manifest_sha256']==unit.get('preparation_sha256')
            and native.get('target')==unit['target'] and hex_digest(native_generation['sha256']),
            'QC_PREPARATION_CONDITIONS','Не совпала локальная подготовка сцены.')
        result['preparation_sha256']=identity(dict(kind='VERIFIED_NATIVE_P05_GENERATION',sha256=native_generation['sha256'],
            spacing_zyx_um=unit['grid']['spacing_zyx_um']))
    ref=native.get('preparation_manifest')
    if ref:
        path=check_binding(ref);manifest=read(path)
        if manifest.get('schema')=='external-p05-scene-publication/1':
            from .analysis_native_registry import match_preparation
            match_preparation(unit,manifest,manifest_sha256=ref['sha256'])
            require(hex_digest(manifest.get('source_generation')),'QC_PREPARATION_CONDITIONS','Нет закреплённой generation P05.')
            result['preparation_sha256']=identity(dict(kind='REGISTERED_P05_GENERATION',schema=manifest['schema'],
                generation=manifest['source_generation'],model_normalization=manifest['model_normalization'],
                targets=manifest['target_channels'],spacing=manifest['source_item']['output_spacing_zyx_um']))
    return result


def binding(unit):
    return dict(project_id=unit['project_id'], scene_id=unit['scene_id'], target=unit['target'],
                route=unit.get('route'), variant=execution_identity(unit), grid=unit['grid'],
                labels_sha256=(unit.get('labels') or {}).get('sha256'),
                model_input_sha256=unit.get('prepared_input_sha256'))


def profile_for(profiles,unit):
    legacy=profiles.get('route_qc')
    if unit.get('logit_basis')=='YX_SINGLE':
        target=unit.get('target')
        return profiles.get('xy_qc_profiles',{}).get(target) or (legacy if target==PRIORITY_TARGET else None)
    return legacy if (legacy or {}).get('schema') not in XY_PROFILES else None


def set_profile(profiles,profile):
    if profile['schema']==CHANNEL_PROFILE:
        profiles.setdefault('xy_qc_profiles',{})[profile['target']]=profile
    else:
        profiles['route_qc']=profile
        if profile['schema']==PROFILE:
            profiles.get('xy_qc_profiles',{}).pop(PRIORITY_TARGET,None)


def validate_profile(profile, *, verify_evidence=True):
    schema=profile.get('schema') if isinstance(profile,dict) else None
    if schema == 'compass.analysis-qc-profile/1':
        return verify_sealed(profile,schema)  # historical semantics; never promoted
    require(schema in XY_PROFILES,'QC_PROFILE_INVALID','Неизвестная редакция QC-профиля.')
    verify_sealed(profile,schema)
    from .analysis_qc import P16
    targets=TARGETS if schema==CHANNEL_PROFILE else (PRIORITY_TARGET,)
    require(profile.get('target') in targets and profile.get('route')==ROUTE
            and profile.get('basis')=='YX_SINGLE' and profile.get('feature_version')=='P16_XY_1'
            and profile.get('thresholds')==P16 and profile.get('qualification')=='ENGINEERING_NOT_ACCURACY'
            and profile.get('limitations')==LIMITATIONS and profile.get('CHECK_used_to_select') is False,
            'QC_PROFILE_INVALID','Нужен неизменённый инженерный P16-профиль XY.')
    matrix=profile.get('compatibility',[])
    require(matrix and len({identity(v) for v in matrix})==len(matrix)
            and all(set(v)==set(VARIANT_FIELDS) and all(hex_digest(v[k]) for k in VARIANT_FIELDS) for v in matrix),
            'QC_PROFILE_MATRIX','Нужна точная матрица weights/preparation/inference/runtime/assembly.')
    proofs=profile.get('TRAIN_evidence',[])
    require(proofs,'QC_TRAIN_EVIDENCE','Нет зарегистрированных TRAIN-оснований.')
    if verify_evidence:
        admitted=set()
        for proof in proofs:
            value=verify_sealed(read(check_binding(proof)),EVIDENCE)
            require(value.get('state')=='VERIFIED' and value.get('role')=='TRAIN'
                    and value.get('project_id')==profile['project_id'] and value.get('CHECK_arrays_read')==0
                    and value.get('target',PRIORITY_TARGET)==profile['target']
                    and value.get('thresholds')==P16 and value.get('qualification')=='ENGINEERING_NOT_ACCURACY',
                    'QC_TRAIN_EVIDENCE','Чужое, изменённое или непроверенное TRAIN-основание.')
            require(len(value.get('scenes',[]))==2 and len(set(value['scenes']))==2,
                    'QC_TRAIN_EVIDENCE','Нужны два разных зарегистрированных TRAIN.')
            for source in value.get('source_bindings',[]):check_binding(source)
            admitted.update(identity(v) for v in value['compatibility'])
        require({identity(v) for v in matrix}<=admitted,'QC_PROFILE_MATRIX','Вариант не проверен на двух TRAIN.')
    return profile


def compatible(profile,unit):
    validate_profile(profile)
    require(profile['schema'] in XY_PROFILES,'QC_XY_PROFILE_LEGACY_UNVERIFIED','Старый профиль читается, но не квалифицирует новый XY-QC.')
    require(profile['project_id']==unit['project_id']
            and unit.get('target')==profile['target'] and unit.get('route')==ROUTE
            and unit.get('logit_basis')=='YX_SINGLE' and variant(unit) in profile['compatibility'],
            'QC_PROFILE_INCOMPATIBLE','QC-профиль не совпал с weights, W, runtime или сборкой.')
    return True


def diagnostics(unit, *, arrays=True):
    ref=unit.get('qc_diagnostics')
    require(ref,'QC_DIAGNOSTICS_MISSING','Нет сохранённых XY-logits.')
    path=check_binding(ref);value=verify_sealed(read(path),DIAGNOSTICS)
    require(value.get('binding')==binding(unit),'QC_DIAGNOSTICS_BINDING','Диагностика другой маски, W, сетки или модели.')
    require(type(value.get('cellprob_threshold')) in (int,float) and math.isfinite(value['cellprob_threshold'])
            and value.get('axes')=='ZYX' and value.get('dtype')=='float32'
            and value.get('origin') in ('ORIGINAL_INFERENCE','VERIFIED_LATE_REPLAY')
            and value.get('sigmoid_applied') is False,'QC_DIAGNOSTICS_INVALID','Неверное поле XY-logits.')
    require(set(value.get('files',{}))=={'cellprob.npy','source.json'},'QC_DIAGNOSTICS_CLOSURE','Незамкнутая диагностика.')
    for name,sha in value['files'].items():
        require(file_hash(inside(path.parent,name))==sha,'QC_DIAGNOSTICS_CHANGED','Изменены байты диагностики.')
    marker=read(path.parent/'commit.json')
    require(marker==dict(schema=DIAGNOSTICS,sha256=file_hash(path)),
            'QC_DIAGNOSTICS_COMMIT','Не завершена публикация диагностики.')
    field=np.load(inside(path.parent,'cellprob.npy'),allow_pickle=False,mmap_mode='r')
    shape=(len(unit['grid']['context_source_z']),*unit['grid']['shape_yx'])
    require(field.dtype==np.float32 and field.shape==shape,'QC_DIAGNOSTICS_GRID','Неверные dtype/ZYX logits.')
    source=read(path.parent/'source.json')
    if source.get('schema')=='compass.xy-qc-source/1':
        from .xy_volume_input import grid as acquired_grid
        verify_sealed(source,'compass.xy-qc-source/1');p=source['provenance'];actual=execution_identity(unit)
        require(source['field_sha256']==value['files']['cellprob.npy'] and source['origin']==value['origin']
            and source['threshold']==value['cellprob_threshold'] and source['target']==unit['target']
            and source['scene_id']==unit['scene_id'] and source['project_id']==unit['project_id']
            and p['weights_sha256']==actual['weights_sha256'] and p['preparation_sha256']==actual['preparation_sha256']
            and p['inference_profile_sha256']==actual['inference_profile_sha256']
            and p['model_input_sha256']==unit['prepared_input_sha256'] and p['model_runtime']==unit['runtime']
            and source['grid']==acquired_grid(
                list(shape),unit['grid']['context_source_z'],unit['grid']['spacing_zyx_um'],
                [unit['grid']['context_source_z'].index(z) for z in unit['grid']['core_source_z']]),
            'QC_DIAGNOSTICS_BINDING','Не совпало происхождение cellprob.')
    else:
        require(source.get('schema')=='DECLARED_ANALYTICAL_XY_LOGITS_NOT_CELLPOSE' and unit.get('environment_kind')=='SYNTHETIC',
                'QC_DIAGNOSTICS_ORIGIN','Неподтверждённое происхождение logits.')
    if not arrays:return value
    return value,field


def freeze_profile(project_id,evidence,*,target=PRIORITY_TARGET):
    """Only registered receipts produced by the explicit two-TRAIN procedure."""
    from .analysis_qc import P16
    values=[verify_sealed(read(check_binding(p)),EVIDENCE) for p in evidence]
    matrix={identity(v):v for e in values for v in e['compatibility']}
    schema=PROFILE if target==PRIORITY_TARGET else CHANNEL_PROFILE
    value=sealed(dict(schema=schema,project_id=project_id,target=target,route=ROUTE,basis='YX_SINGLE',
        feature_version='P16_XY_1',thresholds=P16,compatibility=[matrix[k] for k in sorted(matrix)],
        TRAIN_evidence=evidence,qualification='ENGINEERING_NOT_ACCURACY',limitations=LIMITATIONS,
        CHECK_used_to_select=False))
    return validate_profile(value)
