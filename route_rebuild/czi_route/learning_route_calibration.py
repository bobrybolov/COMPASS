"""L03 calibration of the exact frozen gradient inputs, not of CHECK.

Keep normalization and inference profiles distinct. Older archives without this
contract remain readable; a new route cannot silently assume missing W bounds.
"""
from pathlib import Path

import numpy as np

from . import experiment_manager as E
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, atomic_json, file_hash
from .remote_contracts import digest, read_json, require

SCHEMA='compass.training-route-calibration/1'
NORMALIZATION=dict(operator='W_CORE_HALO_AFFINE_CLIP_1',domain='CORE_PLUS_OBSERVED_HALO_2',
                   quantiles=[.01,.998],quantile_method='LINEAR_FLOAT64',dtype='float32',clip=True)


def acquired_normalization(working, observed, core, *, empty_code='LEARNING_NORMALIZATION'):
    """One normalization per channel/stack over the actual acquired halo."""
    from .training_plan import explicit_normalization
    observed=list(observed);core=list(core)
    require(core and observed and observed==sorted(set(observed))
            and core==list(range(core[0],core[-1]+1)) and set(core)<=set(observed)
            and np.asarray(working).ndim==3 and len(working)==len(observed),
            'LEARNING_NORMALIZATION_SUPPORT','Несогласованные приобретённые CORE и halo.')
    z=[v for v in observed if core[0]-2<=v<=core[-1]+2]
    require(z==list(range(z[0],z[-1]+1)),'LEARNING_NORMALIZATION_SUPPORT','Несогласованные приобретённые CORE и halo.')
    arr=np.asarray(working)[[observed.index(v) for v in z]]
    require(arr.dtype==np.float32 and np.isfinite(arr).all(),'LEARNING_NORMALIZATION_W','Нужна конечная float32 W.')
    lo,hi=np.percentile(arr.astype(np.float64),[1,99.8],method='linear')
    require(np.isfinite([lo,hi]).all() and hi>lo,empty_code,'Вырожденная нормализация.')
    limits=dict(NORMALIZATION,P1=float(lo),P99_8=float(hi),source_z=z)
    return explicit_normalization(arr,float(lo),float(hi),clip=True),limits


def _ref(pool,refs,sha):
    matches=[v for v in refs if v['sha256']==sha]
    require(matches,'LEARNING_NORMALIZATION_EVIDENCE','Нет сохранённого доказательства W и области её нормирования.')
    return E.checked(pool,matches[0])


def _source(pool,plan,source):
    from .learning_data import arrays as read_arrays
    require(source['role']=='TRAIN','CHECK_TRAINING_FORBIDDEN','Профиль определяется только по gradient TRAIN.')
    image,labels,support=read_arrays(pool,source)
    g=source['geometry'];p=source['provenance']
    require(p.get('model_input')=='PROCESSED_W','LEARNING_NORMALIZATION_W','Нужна конечная float32 W.')
    records=dict(source_id=source['id'],native_identity=source['native_identity'],data_sha256=source['data']['sha256'],
                 source_z=g['source_z'],spacing_zyx_um=g['spacing_zyx_um'],shape_zyx=list(image.shape),
                 W_sha256=p.get('W_sha256'),GT_sha256=p.get('GT_sha256'),CHECK_used=False)
    if source['environment']=='SYNTHETIC':
        # Existing analytical and fixture W are explicitly synthetic model
        # inputs; never claim native RAW or infer real photometric calibration.
        records['normalization']=dict(operator='SYNTHETIC_REGISTERED_MODEL_INPUT',state='SYNTHETIC_FIXTURE')
        return records,labels
    refs=plan['envelope_closure'][source['target']]
    prep=read_json(_ref(pool,refs,p.get('preparation_sha256')))
    observed=prep['source_item']['observed_source_z_0based']
    import tifffile
    context=tifffile.imread(_ref(pool,refs,g.get('context_W_sha256')))
    require(context.ndim==4 and context.shape[:2]==(len(TARGETS),len(observed)),
            'LEARNING_NORMALIZATION_SUPPORT','Несогласованные приобретённые CORE и halo.')
    channel=context[TARGETS.index(source['target'])]
    normalized,limits=acquired_normalization(channel,observed,g['source_z'])
    indices=[limits['source_z'].index(v) for v in g['source_z']]
    require(g.get('context_source_z')==limits['source_z'] and g.get('core_indices')==indices
            and p.get('normalization')=={k:limits[k] for k in ('P1','P99_8')}
            and all(g.get(k)==limits[k] for k in ('P1','P99_8')),
            'LEARNING_NORMALIZATION_EVIDENCE','Не совпали закреплённые границы нормирования W.')
    W=tifffile.imread(_ref(pool,refs,p['W_sha256']))
    require(W.shape==(len(TARGETS),*image.shape) and np.array_equal(W[TARGETS.index(source['target'])],channel[[observed.index(z) for z in g['source_z']]])
            and np.array_equal(image,normalized[indices]),'LEARNING_NORMALIZATION_EVIDENCE','Не совпали закреплённые границы нормирования W.')
    with np.load(E.checked(pool,source['data']),allow_pickle=False) as a:
        require('context_image' in a and np.array_equal(a['context_image'],normalized),
                'LEARNING_NORMALIZATION_EVIDENCE','Не совпали закреплённые границы нормирования W.')
    records['normalization']=dict(limits,context_W_sha256=g['context_W_sha256'],state='VERIFIED_FROM_FROZEN_W')
    return records,labels


def modern_target(pool,plan,target):
    """Each fold profile is derived exclusively from the fit-side TRAIN.
    Read a TRAIN once; reduce its independent component statistics separately
    for each fold and final. No CHECK or held-out contribution to a fold.
    """
    from . import learning_protocol as P
    from .adaptive_profiles import recipe, width_reference, target_profile
    from .xy_protocol import PROFILE
    choices=plan['initializations'][target]
    rows=[s for s in plan['sources'] if s['target']==target]
    require(rows and all(s['role']=='TRAIN' for s in rows),'CHECK_TRAINING_FORBIDDEN','Профиль определяется только по gradient TRAIN.')
    cumulative=dict(source_identities=sorted({v for i in choices for v in i['ancestry']['source_identities']}),
        biological_units=sorted({v for i in choices for v in i['ancestry']['biological_units']}),
        history_known=all(i['ancestry']['history_known'] for i in choices))
    expected=P.folds(rows,cumulative,base_seed=plan['seed']) if plan['mode']=='ADAPTIVE' or len(choices)>1 else []
    require(plan['folds'][target]==expected,'WAIT_TRAIN_VALIDATION','Изменены закреплённые TRAIN folds.')
    stats={};sources=[];ids=[r['id'] for r in rows]
    for source in rows:
        facts,labels=_source(pool,plan,source)
        sources.append(facts)
        if plan['route']=='ORTHOGONAL':
            stats[source['id']]=dict(source=source['id'],**width_reference(labels,source['geometry']['spacing_zyx_um']))
    def binding(fit,validation):
        require(fit and set(fit)<=set(ids) and set(validation)<=set(ids) and not set(fit)&set(validation),
                'WAIT_TRAIN_VALIDATION','Изменены закреплённые TRAIN folds.')
        if plan['route']=='XY':p=PROFILE
        else:
            p=target_profile(recipe(),[stats[s] for s in fit])
            p['learning_profile']=dict(schema='compass.learning-inference-profile/1',TRAIN=list(fit),role='GRADIENT_TRAIN_ONLY',CHECK_used=False)
        return dict(fit=list(fit),validation=list(validation),profile=p,profile_sha256=digest(p))
    folds={f['id']:binding(f['fit'],f['validation']) for f in expected}
    initial=[dict(parent_model_id=i['model_id'],weights_sha256=i['weights']['sha256'],ancestry=i['ancestry']) for i in choices]
    for i in choices:E.checked(pool,i['weights'])
    return sealed(dict(schema=SCHEMA,plan_sha256=digest(plan),target=target,route=plan['route'],
                       sources=sources,folds=folds,final=binding(ids,[]),initializations=initial,
                       dose=P.dose(rows,plan['route'],recipe=plan['recipe']),CHECK_arrays_read=0,
                       assembly_state='WAIT_Z_ASSEMBLY' if plan['route']=='XY' else 'NOT_APPLICABLE'))


def verify_target(path,plan,target):
    value=verify_sealed(read_json(path),SCHEMA)
    route=plan.get('route','XY' if plan['schema']=='compass.xy-run/1' else 'ORTHOGONAL')
    require(value['plan_sha256']==digest(plan) and value['target']==target and value['route']==route
            and value['CHECK_arrays_read']==0,'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
    return value


def freeze_target(root,plan,target,*,verify_bytes=True):
    """Atomic idempotent publication. Server independently regenerates from its
    own accepted TRAIN packet before the first update, not from mutable paths."""
    root=Path(root);path=root/'calibration'/(target+'.json')
    if path.exists():
        previous=verify_target(path,plan,target)
        if verify_bytes:
            require(previous==modern_target(root/'pool',plan,target),'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
        return previous
    value=modern_target(root/'pool',plan,target)
    atomic_json(path,value);return value


def legacy(root, intent, plan):
    """Read only the exact legacy input and preserve its numerical recipe."""
    from . import learning_route as R
    from .xy_protocol import PROFILE
    targets=intent['targets'];records={}
    synthetic=intent['request']['environment']=='SYNTHETIC'
    if not synthetic:
        require(file_hash(Path(plan['base_checkpoint']))==intent['base']['weights_sha256'],
                'LEARNING_INITIAL_CHANGED','Изменились объявленные исходные веса.')
        require(file_hash(Path(plan['input_manifest']))==plan.get('input_sha256',plan.get('input_manifest_sha256')),
                'LEARNING_NORMALIZATION_EVIDENCE','Не совпали закреплённые границы нормирования W.')
    # The historical orthogonal preparation used the same quantile formula
    # with its own explicit acquired support policy. Preserve that policy.
    def orthogonal_refs(target):
        from .real_training_data import input_manifest,checked_file,snapshot_arrays
        import tifffile
        path=Path(plan['input_manifest']);refs=[]
        for s in input_manifest(path)['sources']:
            prep=read_json(checked_file(path.parent,s['preparation_manifest']))
            observed=prep['source_item']['observed_source_z_0based']
            z=s['targets'][target]['task']['source_Z'];ci=TARGETS.index(target)
            context=tifffile.imread(checked_file(path.parent,s['context_W']))
            working=tifffile.imread(checked_file(path.parent,s['W']))
            require(context.dtype==working.dtype==np.float32 and np.isfinite(context).all() and np.isfinite(working).all()
                    and np.array_equal(working[ci],context[ci,[observed.index(v) for v in z]]),
                    'LEARNING_NORMALIZATION_EVIDENCE','Не совпали закреплённые границы нормирования W.')
            selected=[v for v in observed if z[0]-2<=v<=z[-1]+2]
            lo,hi=np.percentile(context[ci,[observed.index(v) for v in selected]].astype(np.float64),[1,99.8],method='linear')
            require(np.isfinite([lo,hi]).all() and hi>lo,'LEARNING_NORMALIZATION','Вырожденная нормализация.')
            labels,support,_,_=snapshot_arrays(path.parent,s,target)
            require(labels.shape==working[ci].shape and support.all(),'LEARNING_REFERENCE','Неполная поддержка GT не является фоном.')
            refs.append(dict(source=s['scene_key'],W_sha256=s['W']['sha256'],
                normalization=dict(NORMALIZATION,P1=float(lo),P99_8=float(hi),source_z=selected),
                geometry=dict(source_z=z,spacing_zyx_um=s['targets'][target]['task']['spacing_zyx_um'])))
        return refs
    for target in targets:
        refs=[];folds={};final=None
        if intent['recipe_id']==R.XY:
            final=PROFILE
            if not synthetic:
                from .xy_data import validate, volume
                path=Path(plan['input_manifest'])
                for source in validate(path,'TRAIN',require_scope=True)['sources']:
                    _,_,_,g=volume(path,source,target)
                    from .real_training_data import checked_file
                    obs=read_json(checked_file(path.parent,source['preparation_manifest']))['source_item']['observed_source_z_0based']
                    refs.append(dict(source=source['scene_key'],geometry=g,
                         normalization=dict(NORMALIZATION,P1=g['P1'],P99_8=g['P99_8'],source_z=[v for v in obs if g['source_z'][0]-2<=v<=g['source_z'][-1]+2])))
            folds={f['id']:dict(fit=f['effective_fit'],validation=f['effective_validation'],profile=PROFILE,profile_sha256=digest(PROFILE)) for f in intent['fold_plan'][target]}
        elif intent['recipe_id']==R.ADAPTIVE3D:
            if not synthetic:
                from .adaptive_data import preflight
                from .adaptive_profiles import validation_profile
                p=read_json(plan['validation_profile'])
                preflight(plan['input_manifest'],p)
                require(p.get('schema')=='compass.adaptive-validation-profile/2','LEARNING_FIT_PROFILE_REQUIRED','Для нового запуска нужен профиль, рассчитанный отдельно по fit TRAIN.')
                refs=orthogonal_refs(target)
                final=p['targets'][target]
                for f in intent['fold_plan'][target]:
                    v=validation_profile(p,target,f['effective_validation'][0])
                    folds[f['id']]=dict(fit=f['effective_fit'],validation=f['effective_validation'],profile=v,profile_sha256=digest(v))
            else:final=dict(kind='LEGACY_3D_SYNTHETIC_PROFILE')
        else:
            from .real_training import validate_plan
            validate_plan(root);refs=orthogonal_refs(target);final=dict(kind='HISTORICAL_FIXED50_NO_INNER_SEARCH')
        value=sealed(dict(schema=SCHEMA,plan_sha256=digest(plan),target=target,route=intent['route'],
                          sources=refs,folds=folds,final=dict(fit=intent['legacy']['effective_scenes'],validation=[],profile=final,profile_sha256=digest(final)),
                          dose=intent['dose'][target],CHECK_arrays_read=0,
                          fixture=synthetic,assembly_state='WAIT_Z_ASSEMBLY' if intent['route']=='XY' else 'NOT_APPLICABLE'))
        path=Path(root)/'calibration'/(target+'.json')
        if path.exists():require(verify_target(path,plan,target)==value,'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
        else:atomic_json(path,value)
        records[target]=value
    return records
