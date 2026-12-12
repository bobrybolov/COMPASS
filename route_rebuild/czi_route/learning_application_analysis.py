"""Per-project immutable offers from verified D05 units; never starts Analysis/QC."""
from pathlib import Path
import numpy as np
from .analysis_contracts import sealed,verify_sealed,file_binding,identity,check_binding
from .remote_contracts import read_json,require,digest
from .core import file_hash
from .xy_volume_acceptance import durable_json

SCHEMA='compass.experiment-application-analysis/1'


def publish(root,plan,report):
    root=Path(root);refs={}
    for pid in plan['project_ids']:
        value=sealed(dict(schema=SCHEMA,project_id=pid,application_id=plan['application_id'],application_sha256=digest(plan),
            branch=plan['branch'],common_set_id=plan['common_set_id'],rows=[r for r in report['rows'] if r['project_id']==pid],
            automatic_analysis=False,QC_confirmation_required=True,scientific_qualification=False))
        path=root/'analysis-offers'/pid/(value['id']+'.json')
        if not path.exists():durable_json(path,value)
        refs[pid]=dict(file=str(path.relative_to(root)),sha256=file_hash(path))
    durable_json(root/'ANALYSIS_OFFERS.json',dict(schema=SCHEMA,application_sha256=digest(plan),projects=refs,automatic_analysis=False))
    return refs


def resolve(path):
    from . import learning_application as A
    from .learning_application_return import read_unit,validate_plan_unit
    from .analysis_sources import _descriptor
    path=Path(path).resolve();offer=verify_sealed(read_json(path),SCHEMA);root=path.parents[2];plan=A.plan(root)
    require(offer['application_sha256']==digest(plan) and offer['project_id'] in plan['project_ids']
        and offer['branch']==plan['branch'] and offer['common_set_id']==plan['common_set_id'],
        'ANALYSIS_PROJECT_MISMATCH','Предложение другого проекта или поколения.')
    rows=[];evidence=[]
    preparation=plan['common_parts']['preparation'] if plan['branch']=='COMMON_FROZEN' else None
    prepared={(b['project_id'],b['scene_id'],b['prepared_sha256']) for b in preparation['bindings']
              if 'prepared_sha256' in b} if preparation else set()
    policy=identity(preparation['policy']) if preparation else None
    operator=(plan['common_parts'] or {}).get('operator_id')
    synthetic={b['project_id'] for b in preparation['bindings'] if b.get('state')=='SYNTHETIC'} if preparation else set()
    expected=[r for r in plan['roster'] if r['project_id']==offer['project_id']]
    require([(r['project_id'],r['scene_id'],r['target'],r['source_id']) for r in expected]==[(r['project_id'],r['scene_id'],r['target'],r['source_id']) for r in offer['rows']],
        'ANALYSIS_APPLICATION_ROSTER','Предложение потеряло исходный состав сцен.')
    for row in offer['rows']:
        extra=dict(state='MISSING',reason=','.join(map(str,row.get('reasons',[]))) or row['state'],environment_kind=plan['data_environment'],
            mode=plan['branch'],method=plan['assembly']['profiles'][row['target']]['method'] if plan['assembly'] else 'NATIVE_3D' if plan['route']=='ORTHOGONAL' else 'INDEPENDENT_XY',
            application_generation=plan['application_id'],common_set_id=plan['common_set_id'],role='PROJECT')
        channel = (plan.get('catalog_channels') or {}).get(row['target'])
        if channel:
            extra['channel_release_id'] = channel['release']['id']
        if (plan.get('common_receipt') or {}).get('schema')=='compass.experiment-common-model-set/3':
            approved=plan['common_receipt']['admission']['states'][row['target']][offer['project_id']]
            extra.update(channel_release_id=approved['release_id'],check_receipt_id=approved['receipt_id'],
                         check_qualification='ENGINEERING_ONLY',admission_p10_reference_id=approved['guard_id'],
                         qualified_target_scope=list(plan['targets']))
        if operator:
            extra.update(common_operator_id=operator, target_scope=['488_soma'])
        if row.get('analysis_inputs_complete'):
            local=root/row['unit_file'];u=read_unit(local);require(file_hash(local)==row['unit_sha256'] and u['project_id']==offer['project_id']
                and u['binding']['application_sha256']==digest(plan),'ANALYSIS_APPLICATION_BINDING','Не совпала принятая единица.')
            validate_plan_unit(plan,u,local)
            if preparation:
                exact=(u['project_id'],u['scene_id'],(u['source'].get('origin') or {}).get('prepared_sha256'))
                admitted=(exact in prepared if plan['data_environment']=='REAL' else u['project_id'] in synthetic)
                require(admitted,'ANALYSIS_COMMON_PREPARATION','W сцены отсутствует в закреплённых общих условиях.')
                extra['preparation_policy_sha256']=policy
            if u['label_space']=='GLOBAL_3D':
                g=u['geometry'];grid=dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',context_source_z=g['source_z'],core_source_z=g['source_z'],shape_yx=g['shape_zyx'][1:],spacing_zyx_um=g['spacing_zyx_um'],origin_xyz_um=[0.,0.,0.])
                extra.update(state='READY',reason=None,grid=grid,labels=file_binding(local.parent/'labels.ome.tif'),support=None,upstream=file_binding(local),
                    source_files=[file_binding(local.parent/n) for n in ('commit.json',*u['files'])],expected_object_count=u['object_count_core'],
                    model_sha256=u['binding']['weights_sha256'],inference_profile_sha256=u['binding']['inference_profile_sha256'],
                    profile_sha256=identity(plan['assembly']['profiles'][row['target']]) if plan['assembly'] else u['binding']['inference_profile_sha256'],
                    prepared_input_sha256=u['source']['data']['sha256'],preparation_sha256=u['source']['provenance'].get('preparation_sha256'),
                    runtime=dict(state='KNOWN',runtime=u['actual_runtime']),route='SLICE_2D_STITCH_ANISOTROPIC' if plan['route']=='XY' else 'ORTHOGONAL_COMMON_DYNAMICS',
                    logit_basis='YX_SINGLE' if plan['route']=='XY' else 'ORTHOGONAL_FUSED',observed_support_authority='EXACT_RETURNED_SUPPORT',
                    application_fields=file_binding(local.parent/'fields.npz'),
                    model_input_contract_sha256=identity(dict(dtype='float32',axes='ZYX',normalization='EXPLICIT_PROJECT_W')),
                    received_payload=dict(working_image='VERIFIED',xy_logits='VERIFIED' if plan['route']=='XY' else 'NOT_APPLICABLE',native_raw='REQUIRES_REGISTERED_ORIGINAL_CZI'))
                if operator:
                    extra['support']=file_binding(local.parent/'observation-support.ome.tif')
                    if plan['data_environment']=='SYNTHETIC':
                        extra['preparation_sha256']=u['files']['preparation.json']['sha256']
            else:extra.update(reason='INDEPENDENT_XY_NOT_GLOBAL_3D')
        rows.append(_descriptor(offer['project_id'],row['scene_id'] or 'NO_REGISTERED_SCENES',row['target'],plan['branch'],'EXPERIMENT_APPLICATION_V2',**extra))
    return offer['project_id'],rows,dict(application_id=plan['application_id'],branch=plan['branch'],common_set_id=plan['common_set_id'],QC_confirmation_required=True),evidence


def load_arrays(unit):
    from .learning_application_return import read_unit
    path=Path(check_binding(unit['upstream']));v,labels=read_unit(path,arrays=True)
    require(unit['project_id']==v['project_id'] and unit['scene_id']==v['scene_id'] and unit['target']==v['target'],'ANALYSIS_APPLICATION_BINDING','Чужая сцена/канал Analysis.')
    with np.load(path.parent/'input.npz',allow_pickle=False) as a:support=a['support']
    from .analysis_geometry import validate
    validate(labels,support,unit['grid']);return labels,support
