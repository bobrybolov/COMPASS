"""Local immutable measurements on a declared CHECK roster."""
from collections import defaultdict
from math import isfinite
from os import link
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import experiment_check_density as D, experiment_check_geometry as G
from . import experiment_check_metrics as M, experiment_check_signal as Raw
from . import experiment_comparison as C, experiment_manager as E
from . import experiment_measurement_registry as R, experiment_p10 as P10
from .analysis_contracts import identity, read, require, sealed, verify_sealed
from .analysis_dataset_math import number, ratio
from .core import RouteError, TARGETS, atomic_json
from .xy_volume_acceptance import sync


SCHEMA='compass.experiment-check-measurement/1'
MAX_BYTES=32*1024**2
INPUTS=(*D.PROJECT_INPUTS,'file','czi')


def _records(project):
    snapshot,_=E.project_snapshot(project['directory'],record_kinds=INPUTS)
    require(snapshot['project_id']==project['project_id'],'CHECK_PROJECT_ID','База другого проекта.')
    return snapshot['source_revision'],{(r['kind'],r['id']):r['value'] for r in snapshot['records']}


def _native_calibration(root,state,q):
    if q['profile_id'] is None or not M.is_raw_metric(q['metric']) or q['metric'] in Raw.GEOMETRY_ONLY:
        return None
    from . import experiment_fluorometry_protocol as P, experiment_fluorometry_registry as F
    from .experiment_measurement import load_profile

    ref=state['profiles'].get(q['profile_id'])
    profiles=state.get(F.SLOT,{})
    required_bridge=None
    if ref:
        calibration=load_profile(root,ref).get('raw_calibration')
        require(calibration,'WAIT_COMMON_RAW_SCALE','В профиле нет совместимой шкалы RAW.')
        E.checked(root,calibration['evidence'])
        if calibration['qualification']=='VERIFIED_REFERENCE':
            return calibration
        required_bridge=calibration['repeat_proof']['transfer_id']
        evidence=profiles.get(required_bridge)
        require(evidence,'M06B_ACQUISITION_SCOPE_REQUIRED','Подключите исходную квитанцию переноса M06b.')
        bridge=F.load(root,evidence)
        value=profiles.get(bridge['direct_profile']['id'])
    else:
        value=profiles.get(q['profile_id'])
    require(value and value['schema']==P.DIRECT and value['target']==q['channels'][0],
            'WAIT_RAW_PROFILE','Выберите закреплённый профиль RAW этого канала.')
    direct=F.load(root,value)
    compatible=[]
    for row in profiles.values():
        if row['schema']!=P.BRIDGE or row['target']!=direct['target'] or row['environment']!=direct['environment']:
            continue
        if required_bridge is not None and row['id']!=required_bridge:
            continue
        bridge=F.load(root,row)
        if bridge['state']=='VALIDATED' and bridge['direct_profile']==direct:
            compatible.append(bridge)
    return dict(id=direct['id'],direct=direct,bridges=compatible,scale_unit=direct['scale_unit'])


def _inventory_row(root,state,project,scene_id,target,cache):
    from . import experiment_raw_inventory as inventory

    pid=project['project_id']
    if pid not in cache:
        ref=next(iter(sorted((r for r in state.get(inventory.SLOT,{}).values() if pid in r['projects']),
                            key=lambda r:r['revision'],reverse=True)),None)
        rows={}
        if ref:
            value=inventory.load(root,ref)
            require(value['experiment_id']==state['experiment_id'],'RAW_INVENTORY_BINDING','Паспорт другого эксперимента.')
            rows={(r['scene_id'],r['target']):dict(r,inventory_id=value['id']) for r in value['rows']
                   if r['project_id']==pid and r['biological_unit_id']==project['biological_unit_id']
                   and r['environment']==project['environment']}
        cache[pid]=rows
    return cache[pid].get((scene_id,target))


def _compatibility(inv, native, grid):
    row=inv or {}
    addr=row.get('native') or {}
    header=row.get('native_header') or {}
    if not (row.get('geometry_verified') and row.get('channel_verified') and row['source_sha256']==native['file']['sha256']
            and all(addr.get(k)==native['scene'][k] for k in ('source_z','shape_yx','spacing_xyz_um'))
            and addr.get('channel_index')==native['scene']['channel_map'][native['target']]
            and addr.get('selectors')==native['scene']['selectors'] and row['core_z']==grid['core_source_z']
            and all(header.get('coverage_by_z',{}).get(str(z))==1 for z in grid['core_source_z'])):
        return None
    return row


def _native_address(root,state,project,records,scene_id,target,source_pin,inventory_cache):
    native=Raw.source(project,records,scene_id,target,source_pin and source_pin['source_sha256'])
    sample=records.get(('sample','current'),{})
    slot=next((i for i in sample.get('selected',()) if i['scene_key']==scene_id),{})
    scene=records.get(('scene',scene_id),{})
    z=slot.get('core_source_z')
    if project['environment']=='REAL':
        from .reference_windows import require_reference_core
        require(slot.get('source_sha256')==native['file']['sha256'],'CHECK_RAW_ADDRESS',
                'Нужен SHA исходного CZI из закреплённого CHECK.')
        require_reference_core(scene,records.get(('window',scene_id)),z)
    elif not z and source_pin:
        z=source_pin['grid']['core_source_z']
    grid=source_pin['grid'] if source_pin else Raw.geometry(native,z)
    require(z==grid['core_source_z'],'CHECK_RAW_CORE','Окно native RAW не совпало с объявленным CHECK.')
    inv=_compatibility(_inventory_row(root,state,project,scene_id,target,inventory_cache),native,grid)
    return native,grid,inv


def _check_source(root,project,records,source,scene_id,repeats):
    require(source is not None,'WAIT_GT','Нужна зарегистрированная ручная GT CHECK.')
    require(source['role']=='CHECK' and source['environment']==project['environment']
            and source['biological_unit_id']==project['biological_unit_id'],
            'CHECK_GT_SCOPE','Чужая роль, среда или животное.')
    require(source['id'] not in repeats,'REPEAT_CHECK_REGION','Повтор одного физического поля.')
    return G.channel(root,project,records,source,scene_id)


def _cluster_reference(root,state,project,q,guard):
    from . import experiment_clusters as clusters

    key='/'.join((project['environment'],q['channels'][0],q['cluster_mode']))
    refid=state.get(clusters.ACTIVE,{}).get(key)
    ref=state.get(clusters.DOCUMENTS,{}).get(refid)
    require(ref,'WAIT_FROZEN_CLUSTER_REFERENCE','Нужен общий TRAIN-эталон.')
    value=clusters.load(root,ref)
    require(value['state']=='FITTED' and value['CHECK_used'] is False and value['experiment_id']==state['experiment_id']
            and value['p10_id']==(guard or {}).get('id') and clusters.key(value)==key
            and q['component']<value['model']['components'],
            'CHECK_CLUSTER_REFERENCE','Эталон, рамка P10 или номер компоненты не совпали.')
    return value


def _cluster(part, q, model, shapes, photo):
    from . import experiment_cluster_model as Cluster

    t=q['channels'][0]
    ids=set(part['rows'][0]['p10_ids'])
    dims=model['model']['definitions']
    assignable, held=[],[]
    for r in shapes:
        if r['id'] not in ids or not r['observed_complete']:
            continue
        values=Cluster.features(r)
        if model['mode']==Cluster.JOINT:
            values['q_raw_common']=photo.get(r['id'])
        row=dict(object_key=r['object_key'],id=r['id'],values=values)
        if Cluster.ready(values,dims):
            assignable.append(row)
        else:
            held.append(dict(row,component=None,reason='WAIT_COMPLETE_CALIBRATED_FEATURES'))
    eligible=len(assignable)+len(held)
    require(eligible==len(ids),'CHECK_CLUSTER_POPULATION','Расходятся исходные ID рамки P10.')
    assignments=Cluster.assign(model['model'],assignable)+held
    part['cluster']=dict(reference_id=model['id'],mode=model['mode'],eligible=eligible,
                         assigned=sum(o['component'] is not None for o in assignments),
                         objects=sorted(assignments,key=lambda o:o['id']),classifier_refit=False)


def _raw_parameters(native,inv):
    metadata=inv or {}
    raw=metadata.get('raw') or {}
    return dict(family=metadata.get('family') or native.get('acquisition_family'),
                configuration=metadata.get('configuration_key'),mode=metadata.get('mode_key'),
                detector_limit_adu=raw.get('detector_limit_adu'),
                detector_saturation_fraction=None,
                raw_inventory_id=metadata.get('inventory_id'))


def _native_part(native,grid,inv,part,c,mask,prepared,q,calibration,union,boundary):
    metric=q['metric']
    row=part['rows'][0]
    row.update(_raw_parameters(native,inv))
    if c:
        support,labels=c.observed,mask
        geometry=prepared.records[q['channels'][0]]
    else:
        support=np.ones((len(grid['context_source_z']),*grid['shape_yx']),bool)
        labels,geometry=None,[]
    row,details=Raw.observed(native,grid,support,labels,row,geometry,metric,union=union,boundary=boundary)
    part['signal']=details
    from .experiment_fluorometry_protocol import setting

    details.update(inventory=row['raw_inventory_id'],mode=row['mode'],configuration=row['configuration'],
                   session=setting(inv,'session_id') if inv and 'settings' in inv else None,
                   stain_batch=setting(inv,'stain_batch') if inv and 'settings' in inv else None,scale_state='NATIVE_DESCRIPTIVE')
    # Geometry-only coverage measures have no intensity scale.
    scale_change=calibration if metric not in Raw.GEOMETRY_ONLY and inv else None
    if calibration and not inv:
        details['scale_reason']='RAW_ACQUISITION_EVIDENCE_REQUIRED'
    if scale_change and not scale_change.get('direct') and metric.startswith('NET_'):
        from .experiment_measurement_math import NET_BACKGROUND
        if scale_change.get('background_policy')!=NET_BACKGROUND:
            details['scale_reason']='RAW_BACKGROUND_INCOMPATIBLE'
            scale_change=None
    frame=row.get('frame')
    depth=frame['upper_xyz_um'][2]-frame['lower_xyz_um'][2] if frame else len(grid['core_source_z'])*grid['spacing_zyx_um'][0]
    converted,details,why=Raw.convert(row,details,scale_change,metric,inventory=inv,depth=depth)
    part['signal']=details
    if scale_change and not why:
        details['scale_state']='COMMON_RAW'
        part['scale']=['COMMON_RAW',scale_change['id']]
    else:
        details['scale_reason']=why or details.get('scale_reason') or 'WAIT_COMMON_RAW_SCALE'
        mode_id=row['configuration'] or row['mode'] or row['family']
        part['scale']=['PHYSICAL_RAW_COVERAGE'] if metric in Raw.GEOMETRY_ONLY else ['NATIVE_MODE',mode_id or part['scene_id']]
    part['rows'][0]=converted
    if metric=='OBJECT_RAW_MEDIAN':
        ids=G._ids(row,q)
        part['samples']=[o['J_raw']/o['V_RAW_um3'] for o in details['objects']
                         if o['id'] in ids and o['V_RAW_um3']>0 and number(o['J_raw'])]
    if not number(row['V_RAW']):
        part['used']=False


def _manual_part(root,state,project,records,sources,scene,q,guard,calibration,inventory_cache,repeats,boundary):
    metric=q['metric']
    t=q['channels'][0]
    fields={k:group.get(scene) for k,group in sources.items()}
    need_masks=not (q['source']==R.RAW and metric in Raw.UNMASKED and q['support']=='CORE')
    channels,pins={},{}
    if need_masks:
        for channel in q['channels']:
            boundary()
            channels[channel],pins[channel]=_check_source(root,project,records,fields.get(channel),scene,repeats[channel])
        part, measured, prepared=G.measure(channels,pins,guard,q,boundary=boundary)
        part.update(scene_id=scene,source_pins=pins,used=True)
    else:
        part=dict(scene_id=scene,source_pins={},used=True,rows=[],p10_id=None)
        measured=prepared=None
    if metric=='MORPH_MEDIAN':
        key=q['feature']
        ids=G._ids(part['rows'][0],q)
        shape=G.shape_rows(prepared,t,ids,boundary)
        part['samples']=[r['context'][key] for r in shape if r['observed_complete'] and number(r['context'].get(key))]
        part['objects']=[dict(id=r['id'],value=r['context'].get(key) if r['observed_complete'] else None,
                              observed_complete=r['observed_complete']) for r in shape]
    elif metric=='CLUSTER_SHARE':
        ref=_cluster_reference(root,state,project,q,guard)
        shape=G.shape_rows(prepared,t,set(part['rows'][0]['p10_ids']),boundary)
        photo=joint_features(root,state,project,records,scene,q,channels[t],part,prepared,ref,inventory_cache,boundary)
        _cluster(part,q,ref,shape,photo)
    elif M.is_raw_metric(metric):
        native,grid,inv=_native_address(root,state,project,records,scene,t,pins.get(t),inventory_cache)
        if not need_masks:
            part['rows']=[Raw.project_raw_row(grid,native,scene,t,{})]
        union=all_foregrounds(root,project,records,fields,channels,repeats,scene) if metric.startswith('NET_') else None
        _native_part(native,grid,inv,part,channels.get(t),measured.masks['target'][t] if measured else None,
                     prepared,q,calibration,union,boundary)
    return part


def all_foregrounds(root,project,records,sources,channels,repeats,scene):
    """The frozen NET background requires compatible foregrounds of all three channels."""
    c=next(iter(channels.values()))
    others=[]
    for t in TARGETS:
        if t in channels:
            others.append(channels[t])
            continue
        try:
            existing,_=_check_source(root,project,records,sources[t],scene,repeats[t])
            others.append(existing)
        except D.INPUT_ERRORS:
            return None
    if not all(o.grid==c.grid and o.unit['source_file_id']==c.unit['source_file_id'] for o in others):
        return None
    return np.logical_or.reduce([o.labels>0 for o in others])


def joint_features(root,state,project,records,scene,q,c,part,prepared,reference,inventory_cache,boundary):
    if reference['mode']!='MORPHOLOGY_FLUORESCENCE':
        return {}
    from . import experiment_fluorometry as fluorescence
    from . import experiment_fluorometry_protocol as P
    from . import experiment_fluorometry_registry as Registry

    target=q['channels'][0]
    try:
        native,grid,inv=_native_address(root,state,project,records,scene,target,part['source_pins'][target],inventory_cache)
        if inv is None or not inv['configuration_key']:
            return {}
        refs=state.get(Registry.SLOT,{})
        direct=Registry.load(root,refs[reference['scale_id']])
        require(direct['schema']==P.DIRECT and direct['domain'] in (P.CORE,P.MASK)
                and direct['background'] is None and direct['target']==target and direct['environment']==project['environment'],
                'CHECK_CLUSTER_FLUOROMETRY','Не совпала шкала нативного признака.')
        if inv['configuration_key']==direct['root']:
            a,b,scopes,limits=1.,0.,direct['scopes'],[0.,65535.]
        else:
            candidates=[Registry.load(root,r) for r in refs.values() if r['schema']==P.BRIDGE
                        and r['target']==target and r['environment']==project['environment']]
            bridges=[x for x in candidates if x['state']=='VALIDATED' and x['plan']['direct_profile_id']==direct['id']
                     and any(P.matches(inv,s) for s in x['plan']['scopes'])]
            if len(bridges)!=1:
                return {}
            fit=bridges[0]['fit']
            a,b,scopes,limits=fit['a'],fit['b'],bridges[0]['plan']['scopes'],fit['range_adu']
        slab=G._record(
            # Re-use the original CORE footprint rather than clipping the object's feature at P10.
            geometry_field(prepared,reference,scene),target,'WHOLE',None,scene)
        slab['intersect_ids']=part['rows'][0]['p10_ids']
        measured,evidence=Raw.observed(native,grid,c.observed,c.labels,slab,prepared.records[target],
                                        'CLUSTER_SHARE',boundary=boundary)
        whole=measured.get('V_RAW')
        limits_adu=measured.get('raw_range_ADU')
        detector=inv['raw']['detector_limit_adu']
        if not (number(whole) and whole>0 and limits_adu and number(detector) and limits_adu[1]<detector):
            return {}
        gate=dict(V_raw=whole,V_expected=slab['V'],range_adu=limits_adu,saturation=0.,digital_endpoint=0.)
        if fluorescence._scope(inv,scopes,gate,limits,0.,1.):
            return {}
        part['cluster_signal']=dict(direct_profile_id=direct['id'],inventory_id=inv['inventory_id'],
                                    raw_sha256=native['file']['sha256'], a=a,b=b)
        return {o['id']:a*o['J_raw']/o['V_RAW_um3']+b for o in evidence['objects'] if o['V_RAW_um3']>0}
    except D.INPUT_ERRORS:
        return {}


def geometry_field(prepared,reference,scene):
    return G.F.measure_prepared(prepared,binding=dict(scene_id=scene,snapshot_id=reference['id'],
                               geometry='ACQUIRED_RECTILINEAR_VOXEL_INTERSECTION/1',role='CHECK'),
                               target_profile='ALL_IDS',donor_profile='ALL_IDS')


def _hold(metric, reason, detail):
    return M.scalar(None,unit=metric,reason=reason,detail=detail)


def _later(q,reason,address):
    if reason in ('WAIT_LOCAL_NATIVE_RAW','FLUORO_NATIVE_CZI_MISSING','WAIT_NATIVE_RAW_COVERAGE',
                  'WAIT_P16_DIAGNOSTICS','WAIT_P16_PROFILE'):
        return dict(stage='M10b',state='WAIT_LOCAL_INPUT',address=address,bytes=None,auto_submit=False)
    if reason in ('WAIT_COMPATIBLE_CHECK_PREDICTION','WAIT_CHECK_PREDICTION','TRANSFER_PROJECTION'):
        return dict(stage='M10c',state='WAIT_COMPATIBLE_PREDICTION',address=address,bytes=None,auto_submit=False)
    return None


def _measure_field(root,base,state,project,records,sources,scene,q,guard,calibration,inventory_cache,repeats,
                   prediction, boundary):
    title=records.get(('scene',scene),{}).get('name') or scene
    address=dict(project_id=project['project_id'],biological_unit_id=project['biological_unit_id'],
                 environment=project['environment'],scene_id=scene,scene_label=title,role='CHECK',
                 channels=q['channels'],metric=q['metric'],model_id=q['model_id'],mode=q['mode'],level=q['level'])
    address['inputs']={}
    for t in q['channels']:
        if src:=sources[t].get(scene):
            address['inputs'][t]=dict(id=src['id'],data=src['data']['sha256'],bytes=src['data']['bytes'],
                                    GT_sha256=src['provenance'].get('GT_sha256'),
                                    geometry=src['geometry'])
    scene_record=records.get(('scene',scene),{})
    if scene_record.get('source_sha256'):
        address['native_source']=dict(sha256=scene_record['source_sha256'],selectors=scene_record.get('selectors'),
                                      z=scene_record.get('source_z'))
    try:
        position=prediction.resolve(q,boundary).get((project['project_id'],scene),()) if prediction else ()
        address['requested_models']=[dict(model_id=item[3]['model_id'],weights_sha256=item[3]['weights_sha256'],
                                         profile_sha256=identity(item[5]['profile']) if item[5].get('profile') else None,
                                         independence=item[3]['independence'],mode=item[3]['mode'],level=item[3]['level'])
                                     for item in position]
        if q['source']==R.MODEL:
            part=prediction.diagnostics(project,records,sources,scene,q,repeats,boundary)
        elif q['metric'] in R.RAW_EXTRA:
            from .experiment_check_relative import measure
            part=measure(root,state,project,records,scene,q,boundary)
        else:
            part=_manual_part(root,state,project,records,sources,scene,q,guard,calibration,inventory_cache,repeats,boundary)
        result=M.contribution(q,part)
        fallback=_later(q,result['reason'],address)
    except D.INPUT_ERRORS as error:
        if getattr(error,'code','') in ('CANCELLED','D08_CANCELLED'):
            raise
        why=getattr(error,'code','CHECK_SOURCE_UNAVAILABLE')
        part=None
        result=_hold(M.definition(q)['unit'],why,str(error))
        fallback=_later(q,why,address)
    return dict(scene_id=scene,address=address,part=part,result=result,waiting=fallback)


def calculate(root,value,*,subset=None,groups=None,boundary=lambda:None,progress=lambda *_:None):
    root=Path(root).resolve()
    q=M.query(value)
    base,state=C.inspection_context(root)
    revision=list(C.revisions(base,state))
    scoped=C.members(base,state)
    active={p['project_id']:p for p in base['projects'].values() if not p['archived']}
    subset=D._subset(subset) if subset is not None else None
    if subset:
        require(set(subset['fields'])<=set(active),'CHECK_DENSITY_SUBSET','Не совпал состав объявленного вопроса.')
        active={k:active[k] for k in subset['fields']}
    sorted_projects=sorted(active.values(),key=lambda p:(p['title'],p['project_id']))
    guards={}
    inv={}
    source_map=D._sources(base)
    calibration=_native_calibration(root,state,q)
    snapshot_revisions={}
    animals=[]
    predictions=None
    if q['source']==R.MODEL:
        from .experiment_check_prediction import Predictions
        predictions=Predictions(root,base,state)
    for i,project in enumerate(sorted_projects,1):
        boundary()
        pid=project['project_id']
        env=project['environment']
        member=scoped[pid]
        person=dict(project_id=pid,biological_unit_id=project['biological_unit_id'],
                    observation_id=member['observation_id'],environment=env,title=project['title'],
                    passport=D.project_passport(project,member,state['design']))
        fields,problem=[],None
        try:
            rev,records=_records(project)
            snapshot_revisions[pid]=rev
            by_channel={t:source_map.get((pid,t),{}) for t in TARGETS}
            known={sid:s for rows in by_channel.values() for sid,s in rows.items()}
            roster=D._roster(project,records,known)
            require(roster and len(set(roster))==len(roster),'WAIT_FROZEN_CHECK_ROSTER','Нужен актуальный состав CHECK.')
            expected=subset['fields'][pid] if subset else roster
            require(set(expected)<=set(roster),'CHECK_ROSTER_CHANGED','Объявленные поля расходятся с текущим CHECK.')
            repeats={t:D._duplicate_regions(base,[rows[s] for s in roster if s in rows]) for t,rows in by_channel.items()}
            if env not in guards and (q['support']=='P10' or q['metric'] in G.Z_METRICS[1:]):
                guards[env]=P10.active(root,base,state,env)
        except D.INPUT_ERRORS as error:
            problem=dict(code=getattr(error,'code','CHECK_PROJECT_UNAVAILABLE'),detail=str(error))
        else:
            guard=guards.get(env)
            if guard and not P10.scope_for(guard,root,base,state,pid,env):
                guard=None
            for scene in expected:
                boundary()
                fields.append(_measure_field(root,base,state,project,records,by_channel,scene,q,guard,calibration,
                                             inv,repeats,predictions,boundary))
        animals.append(dict(person,fields=fields,problem=problem,measurement=M.reduce(q,fields)))
        progress(i,len(sorted_projects),project['title'])
    _verify_current(root,revision,active,snapshot_revisions,boundary)
    if groups is None:
        pids=[a['project_id'] for a in animals]
        groups=[[pids[0]],[pids[1]]] if len(pids)==2 else [[],[]]
    ctx=dict(experiment_id=base['experiment_id'],design_id=state['design']['id'],revision=revision,
             definition=M.definition(q),query=q,fields=subset,snapshot_revisions=snapshot_revisions)
    return validate(sealed(dict(schema=SCHEMA,**ctx,animals=animals,comparison=M.contrast(q,animals,groups),
                                science_qualification=False,server_dispatch=0)))


def _verify_current(root,revision,active,snapshot_revisions,boundary):
    from .experiment_identity import project_revision

    current,state=C.inspection_context(root)
    require(list(C.revisions(current,state))==revision,'CHECK_MEASUREMENT_STALE',
            'Реестр изменился во время расчёта.')
    for pid, expected in snapshot_revisions.items():
        boundary()
        require(project_revision(active[pid]['directory'])==expected,'CHECK_MEASUREMENT_STALE',
                'Проект или разметка изменились во время расчёта.')


def revise_groups(doc,groups):
    return validate(sealed(dict(doc,comparison=M.contrast(doc['query'],doc['animals'],groups))))


def options(root, boundary=lambda:None):
    from .experiment_check_prediction import Predictions
    from .experiment_fluorometry_registry import SLOT
    from .experiment_fluorometry_protocol import QUESTION

    base,state=C.inspection_context(root)
    predictions=Predictions(root,base,state)
    plans=[]
    for job,plan,snapshot in predictions.plans(boundary=boundary):
        plans.append(dict(plan_id=plan['id'], report_id=snapshot['id'] if snapshot else None,
                          title=plan['selection']['title'],
                          models=[dict(id=m['id'],name=m['kind'],target=m['target'],
                                       weights=(m['weights'] or {}).get('sha256')) for m in plan['models'].values()]))
    from .experiment_fluorometry_protocol import DIRECT

    fluoro=state.get(SLOT,{})
    return dict(profiles=state['profiles'],raw={k:v for k,v in fluoro.items() if v['schema']==QUESTION},
                direct={k:v for k,v in fluoro.items() if v['schema']==DIRECT},plans=plans)


def inspect_field(root,document,animal,field,*,boundary=lambda:None):
    q=document['query']
    part=field['part']
    require(part and part['source_pins'] and q['source']!=R.MODEL,
            'WAIT_CHECK_VIEW','Для просмотра нужны исходные зарегистрированные маски.')
    base,state=C.inspection_context(root)
    project=base['projects'].get(animal['project_id'])
    require(base['experiment_id']==document['experiment_id'] and project and not project['archived']
            and project['biological_unit_id']==animal['biological_unit_id'],
            'CHECK_PROJECT_ID','Расчёт относится к другому наблюдению.')
    _,records=_records(project)
    source_map=D._sources(base)
    sid=field['scene_id']
    known={s:r for t in TARGETS for s,r in source_map.get((project['project_id'],t),{}).items()}
    roster=D._roster(project,records,known)
    require(sid in roster,'CHECK_ROSTER_CHANGED','Поле вышло из объявленного CHECK.')
    channels,pins={},{}
    for target in q['channels']:
        boundary()
        sources=source_map.get((project['project_id'],target),{})
        repeats=D._duplicate_regions(base,[sources[s] for s in roster if s in sources])
        channels[target],pins[target]=_check_source(root,project,records,sources.get(sid),sid,repeats)
    require(pins==part['source_pins'],'CHECK_MEASUREMENT_STALE','Изменилась адресная редакция масок.')
    guard=None
    if part['p10_id']:
        resolved=P10.scoped(root,base,state,project['project_id'],project['environment'])
        require(resolved and resolved[0]['id']==part['p10_id'],'CHECK_MEASUREMENT_STALE','Изменилась рамка P10.')
        guard=resolved[0]
    # The viewer needs the exact field support, regardless of the scalar displayed.
    view_query=q if q['metric'] in R.DONOR else dict(q,metric='V')
    _,measured,_=G.measure(channels,pins,guard,view_query,boundary=boundary)
    a,*donor=q['channels']
    row=G.F.addressed_row(measured,a,donor[0] if q['metric'] in R.DONOR else None)
    label=next(iter(row['values']['INNER' if q['support']=='P10' else 'WHOLE']['anchor_ids'] or []),None)
    return measured,row,'INNER' if q['support']=='P10' else 'WHOLE',label,donor[0] if donor else None


def validate(doc):
    value=verify_sealed(doc,SCHEMA)
    q=M.persisted_query(value['query'])
    require(q==value['query'] and M.definition(q)==value['definition']
            and value['science_qualification'] is False and value['server_dispatch']==0,
            'CHECK_MEASUREMENT_ARCHIVE','Изменились определение или происхождение измерения.')
    used=set()
    seen=set()
    subset=value['fields']
    if subset is not None:
        require(D._subset(subset)==subset,'CHECK_MEASUREMENT_ARCHIVE','Повреждён объявленный состав.')
    for animal in value['animals']:
        pid=animal['project_id']
        env=animal['environment']
        bio=animal['biological_unit_id']
        require(pid not in seen and bio not in used and env in ('SYNTHETIC','REAL'),
                'CHECK_MEASUREMENT_ARCHIVE','Чужая среда или повтор животного.')
        used.add(bio)
        seen.add(pid)
        scenes=set()
        for field in animal['fields']:
            address=field['address']
            sid=field['scene_id']
            require(sid not in scenes and address['scene_id']==sid and address['project_id']==pid
                    and address['environment']==env and address['biological_unit_id']==bio
                    and address['role']=='CHECK' and address['channels']==q['channels'],
                    'CHECK_MEASUREMENT_ARCHIVE','Чужое поле, роль или канал.')
            scenes.add(sid)
            part=field['part']
            if part is None:
                require(field['result']['value'] is None and field['result']['reason'],
                        'CHECK_MEASUREMENT_ARCHIVE','Недоступному входу присвоено число.')
            else:
                require(part['scene_id']==sid and M.contribution(q,part)==field['result'],
                        'CHECK_MEASUREMENT_ARCHIVE','Численная строка не воспроизводится.')
                for target, pin in part['source_pins'].items():
                    require(target in q['channels'] and all(pin[k]==v for k,v in (
                        ('role','CHECK'),('project_id',pid),('scene_id',sid),('target',target),('environment',env))),
                        'CHECK_MEASUREMENT_ARCHIVE','Чужой адрес закреплённого источника.')
        if subset and not animal['problem']:
            require(scenes==set(subset['fields'][pid]),'CHECK_MEASUREMENT_ARCHIVE','Не совпали объявленные поля.')
        require(M.reduce(q,animal['fields'])==animal['measurement'],
                'CHECK_MEASUREMENT_ARCHIVE','Агрегат не воспроизводится по сохранённым полям.')
    if subset:
        require(seen==set(subset['fields']),'CHECK_MEASUREMENT_ARCHIVE','Потерян объявленный участник.')
    groups=value['comparison']
    require(M.contrast(q,value['animals'],[groups['A'],groups['B']])==groups,
            'CHECK_MEASUREMENT_ARCHIVE','Не воспроизводится разность групп.')
    return value


def save(path,doc):
    validate(doc)
    path=Path(path)
    with TemporaryDirectory(prefix='.check-measurement-',dir=path.parent) as staging:
        tmp=Path(staging)/'result.json'
        atomic_json(tmp,doc)
        require(tmp.stat().st_size<=MAX_BYTES,'CHECK_MEASUREMENT_BUDGET','Уменьшите размер объявленного вопроса.')
        try:
            link(tmp,path)
        except FileExistsError:
            require(not path.is_symlink() and path.stat().st_size<=MAX_BYTES and read(path)==doc,
                    'CHECK_MEASUREMENT_EXISTS','По этому пути уже сохранён другой результат.')
        sync(path.parent)
    return path


def load(path):
    path=Path(path)
    require(path.is_file() and path.stat().st_size<=MAX_BYTES,'CHECK_MEASUREMENT_ARCHIVE','Нужен сохранённый JSON CHECK.')
    try:
        return validate(read(path))
    except (KeyError,TypeError,IndexError,ValueError) as error:
        raise RouteError('CHECK_MEASUREMENT_ARCHIVE','Неполное или повреждённое измерение CHECK.') from error
