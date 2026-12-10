"""AQ02 source inventory, exact per-scene inspection and paired CORE accounting.

Only accepted PROJECT units in the addressed Analysis plan are read. No
segmentation, W, CHECK, overview image, cohort mutation or cluster fitting.
The accounting snapshot uses the same acquired-CORE physical anchor/domain
on both sides, and never pools incompatible channel releases.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from pathlib import Path
import math

from .analysis_contracts import (check_binding, file_binding, inside, read, require,
                                 sealed, verify_sealed, verify_commit)
from .core import Cancelled, RouteError, identity
from . import analysis as A
from .analysis_anatomical_qc import validate_evidence
from .analysis_anatomical_qc_contracts import (EVIDENCE, PROFILE, QUEUE, SCOPE, TARGETS,
    grid_facts, nonempty, number, ordered_bindings, sha, typed_binding, validate_bindings, validate_profile, validate_scope)
from .analysis_anatomical_qc_inputs import (_get, _put, _lock, _fresh_bindings, _mask_bindings,
    _unit_release, _environment, _source, _native, _load_arrays, lattice_rows, binding_record,
    read_queue)

ACCOUNTING = 'compass.anatomical-scene-accounting/1'
INSPECTION = 'compass.anatomical-scene-inspection/1'
DOMAIN = 'ACQUIRED_OBSERVED_CORE'
COUNT = 'AQ01_PHYSICAL_BBOX_ANCHOR_IN_SUPPORT'


def queue_context(root, queue_id, *, fresh=False, boundary=lambda: None):
    """Full roster verification (including semantic regeneration of AQ01)."""
    root = Path(root)
    q = read_queue(root, queue_id, fresh=fresh, boundary=boundary)
    folder = root / 'anatomical_qc'
    scope = validate_scope(_get(folder/'scopes', q['scope_id'], SCOPE))
    profile = validate_profile(_get(folder/'profiles', q['profile_id'], PROFILE))
    require(scope['source_kind']=='ANALYSIS_RUN', 'AQ02_SCOPE', 'Нужен адресованный рабочий запуск Analysis.')
    return q, scope, profile


def scene_record(root, q, scope, profile, scene_id, *, fresh=False):
    require(scene_id in q['evidence_ids'], 'AQ02_SCENE', 'Сцена не входит в закреплённую очередь.')
    e = validate_evidence(_get(Path(root)/'anatomical_qc/evidence', q['evidence_ids'][scene_id], EVIDENCE), scope, profile)
    require(e['scene_id']==scene_id, 'AQ02_SCENE', 'Доказательство другой сцены.')
    if fresh:
        _fresh_bindings(e['bindings'])
    return e


def _addressed_plan(root, scope):
    plan, ledger, _ = A.read_run(root)
    require(plan['id']==scope['plan_id'] and plan['project_id']==scope['project_id']
            and identity(ledger['units'])==scope['source_revision'],
            'AQ02_STALE', 'Исходная редакция изменилась. Подготовьте новую очередь.')
    check_binding(scope['source_binding'])
    return plan, ledger


def _max_voxels(plan):
    return max(1, min(134217728, int(plan['resources']['RAM_MiB']*1024**2)//48))


def inventory(root):
    """Metadata only. List each explicit generation/channel/variant, not mixed modes."""
    plan, ledger, state = A.read_run(root)
    units = [u for u in plan['units'] if u.get('role')=='PROJECT']
    result=[]
    for generation in sorted({u['generation_id'] for u in units}):
        peers=[u for u in units if u['generation_id']==generation]
        scenes={u['scene_id'] for u in peers}
        envs={_environment(u) for u in peers if _environment(u) in ('REAL','SYNTHETIC')}
        for target in TARGETS:
            own=[u for u in peers if u['target']==target]
            variants=sorted({u.get('variant') for u in own},key=lambda x:str(x)) or [None]
            for variant in variants:
                chosen=[u for u in own if u.get('variant')==variant]
                ready=[u for u in chosen if u['state']=='READY']
                # A fully missing row still gets a real roster and explicit state.
                sample=ready or [u for u in peers if u.get('state')=='READY']
                routes={u.get('route') for u in sample if u.get('route')}
                steps={float(u['grid']['spacing_zyx_um'][0]) for u in sample if u.get('grid')}
                releases={identity(_unit_release(u)) for u in ready}
                groups={u['analysis_group'] for u in ready}
                compatible=len(routes)==len(steps)==len(envs)==1 and len(releases)<=1 and len(groups)<=1
                largest=max((len(u['grid']['context_source_z'])*math.prod(u['grid']['shape_yx']) for u in ready),default=0)
                files={}
                for u in ready:
                    source=(u.get('native') or {}).get('file')
                    if source:files[u['scene_id']]=source
                selected_keys=[]
                for scene in scenes:
                    all_units=[u for u in own if u['scene_id']==scene]
                    matching=[u for u in all_units if u.get('variant')==variant or variant is None]
                    if not matching and len(all_units)==1 and all_units[0].get('state')!='READY':matching=all_units
                    selected_keys.extend(u['key'] for u in matching)
                row=dict(generation_id=generation,target=target,variant=variant,unit_keys=sorted(selected_keys),
                    expected=len(scenes),ready=len({u['scene_id'] for u in ready}),
                    measured=sum(ledger['units'][u['key']]['state']=='DONE' for u in ready),
                    native_registered=len(files),native_local=sum(Path(b['path']).is_file() for b in files.values()),
                    acquisition_groups=sorted({str((u.get('native') or {}).get('acquisition_family') or plan['profiles'].get('acquisition_family') or 'UNKNOWN') for u in ready}),
                    project_id=plan['project_id'],route=next(iter(routes)) if len(routes)==1 else None,
                    z_step_um=next(iter(steps)) if len(steps)==1 else None,
                    environment=next(iter(envs)) if len(envs)==1 else None,
                    compatible=compatible,analysis_group=next(iter(groups)) if len(groups)==1 else None,
                    estimated_peak_RAM_bytes=largest*48,estimated_diagnostic_disk_bytes=max(1,len(scenes))*1024**2,
                    RAM_budget_bytes=int(plan['resources']['RAM_MiB']*1024**2),
                    disk_budget_bytes=int(plan['resources']['disk_MiB']*1024**2),wall_seconds=float(plan['resources']['wall_seconds']))
                row['id']=identity({k:row[k] for k in ('generation_id','target','variant')})
                result.append(row)
    return dict(project_id=plan['project_id'],plan_id=plan['id'],run_id=plan['run_id'],
                state=state['state'],options=result)


def stable_geometry(root, plan, ledger, unit, *, boundary=lambda:None):
    """Adopt exact saved object rows, checking their anchors against original support.

    If no UNIT exists yet, the accepted mask is sufficient for this diagnostic
    geometry only. No native images are decoded here.
    """
    boundary(); result=rows=None
    bindings=_mask_bindings(unit)
    if ledger['units'][unit['key']]['state']=='DONE':
        folder=Path(root)/'units'/unit['key']
        c=verify_commit(folder,binding=dict(plan_id=plan['id'],unit_key=unit['key']),kind='UNIT')
        require(ledger['units'][unit['key']].get('commit_id')==c['id'],'ANATOMICAL_QC_UNIT_CHANGED','Ledger/UNIT commit не совпали.')
        result,rows=A.read_unit(root,unit,objects=True)
        for name in ('commit.json','result.json'):
            bindings.append(dict(typed_binding(folder/name,'ANALYSIS_COMMITTED_UNIT'),availability='LOCAL'))
        for shard in result['objects']['shards']:
            bindings.append(dict(typed_binding(inside(folder,shard['file']),'ANALYSIS_OBJECT_ROWS',
                            expected_sha256=shard['sha256'],media_type='application/x-ndjson'),availability='LOCAL'))
    labels,support,extra=_load_arrays(root,unit,result,boundary=boundary,maximum=_max_voxels(plan))
    bindings=ordered_bindings([*bindings,*extra]);_fresh_bindings(bindings)
    rows,geom=lattice_rows(labels,support,unit['grid'],rows=rows,geometry=(result or {}).get('geometry'),
                            max_voxels=_max_voxels(plan),boundary=boundary)
    _fresh_bindings(bindings)
    return labels,support,rows,geom,bindings,result


def _group(plan, scope):
    keys={r['unit_key'] for r in scope['roster'] if r['unit_key'] is not None}
    selected=[u for u in plan['units'] if u['key'] in keys and u['state']=='READY']
    groups={u['analysis_group'] for u in selected}
    require(len(groups)<=1,'AQ02_GROUP','Выбранные маски относятся к разным группам анализа.')
    return next(iter(groups),None)


def _slice_metadata(plan, unit):
    # Only text from the same registered scene; never read an overview/atlas file.
    native=(unit or {}).get('native') or {}; scene=native.get('scene') or {}
    sources=[scene,(unit or {}),native,scene.get('anatomy') or {},(unit or {}).get('anatomy') or {},scene.get('metadata') or {},(unit or {}).get('metadata') or {}]
    def first(keys):
        for source in sources:
            if not isinstance(source,dict):continue
            for key in keys:
                val=source.get(key)
                if isinstance(val,(str,int)) and str(val).strip():return str(val)
        return None
    return dict(section=first(('section_id','slice_id','section','slice')),side=first(('side','hemisphere')),
        source_name=Path(native['file']['path']).name if (native.get('file') or {}).get('path') else (unit or {}).get('source_file_id'))


def _account_row(scene, target, unit=None, *, state, reason=None, N=None,V=None,bindings=(),evidence_id=None,metadata=None):
    return dict(scene_id=scene,target=target,unit_key=unit['key'] if unit else None,
        release=_unit_release(unit) if unit and unit.get('state')=='READY' else None,
        state=state,reason=reason,N=N,V_um3=V,evidence_id=evidence_id,
        bindings=ordered_bindings(bindings),section=(metadata or {}).get('section'),side=(metadata or {}).get('side'),source_name=(metadata or {}).get('source_name'))


def _build_accounting(root,q,scope,profile,plan,ledger,*,boundary=lambda:None,progress=lambda **kw:None):
    group=_group(plan,scope)
    scenes=[r['scene_id'] for r in scope['roster']]
    group_units=[u for u in plan['units'] if u['role']=='PROJECT' and u['generation_id']==scope['generation_id'] and u['analysis_group']==group]
    by=defaultdict(list)
    for u in group_units:by[u['scene_id'],u['target']].append(u)
    releases={t:{identity(_unit_release(u)) for u in group_units if u['target']==t and u['state']=='READY'} for t in TARGETS}
    selected={r['scene_id']:r['unit_key'] for r in scope['roster']}
    all_units={u['key']:u for u in plan['units']}
    records=[]
    for scene in scenes:
        for target in TARGETS:
            boundary();progress(stage='ACCOUNTING',completed=len(records),total=len(scenes)*len(TARGETS),scene_id=scene,target=target)
            if target==scope['target']:
                e=scene_record(root,q,scope,profile,scene,fresh=True);u=all_units.get(selected[scene]);meta=_slice_metadata(plan,u)
                f=e['features'];known=e['state'] in ('OBSERVED','VALID_EMPTY')
                records.append(_account_row(scene,target,u,state=e['state'],reason=e['reason'],
                  N=f['N_anchor']['value'] if known else None,V=f['V_core_um3']['value'] if known else None,
                  bindings=e['bindings'],evidence_id=e['id'],metadata=meta));continue
            choices=by[scene,target];u=choices[0] if len(choices)==1 else None
            meta=_slice_metadata(plan,u or all_units.get(selected[scene]))
            if len(choices)>1 or len(releases[target])>1:
                records.append(_account_row(scene,target,state='UNAVAILABLE',reason='AMBIGUOUS_CHANNEL_RELEASE',metadata=meta));continue
            if u is None or u['state']!='READY':
                records.append(_account_row(scene,target,u,state='UNAVAILABLE',reason=(u or {}).get('reason') or 'NO_COMPATIBLE_CHANNEL_IN_GROUP',metadata=meta));continue
            try:
                labels,support,rows,g,b,_=stable_geometry(root,plan,ledger,u,boundary=boundary)
                n=sum(r['anchor_in_core'] for r in rows);v=g['observed_voxels']*grid_facts(u['grid'])['voxel_um3']
                records.append(_account_row(scene,target,u,state='VALID_EMPTY' if g['foreground_voxels']==0 else 'OBSERVED',N=n,V=v,bindings=b,metadata=meta))
                del labels,support,rows
            except Cancelled:raise
            except (RouteError,OSError,KeyError,ValueError,TypeError,IndexError,OverflowError) as error:
                records.append(_account_row(scene,target,u,state='UNAVAILABLE',reason=getattr(error,'code',type(error).__name__),metadata=meta))
    value=sealed(dict(schema=ACCOUNTING,queue_id=q['id'],scope_id=scope['id'],project_id=scope['project_id'],
        generation_id=scope['generation_id'],analysis_group=group,roster_id=scope['roster_id'],
        domain=DOMAIN,count_rule=COUNT,rows=records,biological_n=1,scientific_qualification=False))
    validate_accounting(value,q,scope);_addressed_plan(root,scope)
    for row in records:boundary();_fresh_bindings(row['bindings'])
    return value


def prepare_accounting(root, queue_id, *, boundary=lambda:None, progress=lambda **kw:None):
    """Capture both sides' immutable per-field inputs once; preview is cheap."""
    root=Path(root).resolve()
    with _lock(root) as folder:
        q,scope,profile=queue_context(root,queue_id,fresh=True,boundary=boundary)
        plan,ledger=_addressed_plan(root,scope)
        value=_build_accounting(root,q,scope,profile,plan,ledger,boundary=boundary,progress=progress)
        _put(folder/'accounting',value,ACCOUNTING)
        return value


def validate_accounting(value,q,scope):
    verify_sealed(value,ACCOUNTING)
    require(all(value.get(k)==v for k,v in dict(queue_id=q['id'],scope_id=scope['id'],project_id=scope['project_id'],
        generation_id=scope['generation_id'],roster_id=scope['roster_id'],domain=DOMAIN,count_rule=COUNT,
        biological_n=1,scientific_qualification=False).items()),'AQ02_ACCOUNTING','Сводка относится к другой очереди или области.')
    expected=[(r['scene_id'],t) for r in scope['roster'] for t in TARGETS]
    rows=value.get('rows') or [];by_scene={r['scene_id']:r for r in q['rows']}
    require([(r.get('scene_id'),r.get('target')) for r in rows]==expected,'AQ02_ACCOUNTING','Неполный поканальный состав сводки.')
    for row in rows:
        validate_bindings(row['bindings']);known=row['state'] in ('OBSERVED','VALID_EMPTY')
        require((type(row['N']) is int and row['N']>=0 and number(row['V_um3']) and row['V_um3']>0 and row['reason'] is None and nonempty(row['unit_key'])) if known
                else (row['N'] is None and row['V_um3'] is None and nonempty(row['reason'])),
                'AQ02_ACCOUNTING','Неверный числитель, знаменатель или статус сводки.')
        if row['target']==q['target']:
            r=by_scene[row['scene_id']];f=r['features']
            require(row['evidence_id']==r['evidence_id'] and row['unit_key']==r['unit_key']
                    and row['N']==f['N_anchor']['value'] and row['V_um3']==f['V_core_um3']['value']
                    and row['state']==r['state'] and row['reason']==r['reason'],
                    'AQ02_ACCOUNTING','Сводка не совпала с исходным доказательством.')
    for t in TARGETS:
        require(len({identity(r['release']) for r in rows if r['target']==t and r['state'] in ('OBSERVED','VALID_EMPTY')})<=1,
                'AQ02_ACCOUNTING','Нельзя объединять разные поканальные выпуски.')
    return value


def load_accounting(root,id_,q,scope,*,fresh=False,boundary=lambda:None,verify_geometry=False):
    v=validate_accounting(_get(Path(root)/'anatomical_qc/accounting',id_,ACCOUNTING),q,scope)
    if fresh:
        plan,ledger=_addressed_plan(root,scope)
        require(v['analysis_group']==_group(plan,scope),'AQ02_ACCOUNTING','Изменилась группа исходного выпуска.')
        units={u['key']:u for u in plan['units']}
        for r in v['rows']:
            boundary();_fresh_bindings(r['bindings'])
            u=units.get(r['unit_key'])
            if r['state'] in ('OBSERVED','VALID_EMPTY'):
                require(u and u['scene_id']==r['scene_id'] and u['target']==r['target'] and u['generation_id']==scope['generation_id']
                    and u['analysis_group']==v['analysis_group'] and _unit_release(u)==r['release'],
                    'AQ02_ACCOUNTING','Изменился исходный адрес поканальной сводки.')
        if verify_geometry:
            profile=validate_profile(_get(Path(root)/'anatomical_qc/profiles',q['profile_id'],PROFILE))
            require(_build_accounting(root,q,scope,profile,plan,ledger,boundary=boundary)==v,
                    'AQ02_ACCOUNTING','Изменились поканальные измерения или их доступность.')
        _addressed_plan(root,scope)
    return v


def inspection(root,queue_id,scene_id,*,label_id=None,boundary=lambda:None,historical=False):
    """One exact scene and selected target, including pre-Analysis masks.

    The full queue was verified when it was opened. Recheck its envelope,
    ledger, selected evidence, exact mask/support and source again here.
    """
    root=Path(root).resolve();folder=root/'anatomical_qc'
    q=_get(folder/'queues',queue_id,QUEUE);scope=validate_scope(_get(folder/'scopes',q['scope_id'],SCOPE))
    profile=validate_profile(_get(folder/'profiles',q['profile_id'],PROFILE))
    e=scene_record(root,q,scope,profile,scene_id,fresh=not historical)
    require(e['state'] in ('OBSERVED','VALID_EMPTY'),'AQ02_VIEW','Маски этой сцены недоступны для просмотра.')
    if historical:
        plan,ledger,_=A.read_run(root);require(plan['id']==scope['plan_id'],'AQ02_STALE','Исходная редакция изменилась. Подготовьте новую очередь.')
        # Stored numerical evidence remains historical. Inspect only the
        # still exact mask/support; a lost optional native source isn't a mask.
        for binding in e['bindings']:
            if binding['role'].startswith('MASK_'):_fresh_bindings([binding])
    else:plan,ledger=_addressed_plan(root,scope)
    u=next((v for v in plan['units'] if v['key']==e['unit_key']),None)
    require(u and u['scene_id']==scene_id and u['target']==scope['target'] and u['generation_id']==scope['generation_id'] and _source(u,plan)==e['source'],
            'AQ02_VIEW','Источник просмотра отличается от доказательства.')
    labels,support,rows,g,b,result=stable_geometry(root,plan,ledger,u,boundary=boundary)
    require(g==e['geometry'] and u['grid']==e['grid'] and {r['id'] for r in rows}=={o['id'] for o in e['objects']},
            'AQ02_VIEW','Маски или опора просмотра изменились.')
    chosen=None
    if label_id is not None:
        require(type(label_id) is int and label_id>0,'AQ02_VIEW','Неверный исходный ID объекта.')
        chosen=next((r for r in rows if r['id']==label_id),None)
        require(chosen is not None,'AQ02_VIEW','Объект не найден в выбранной маске.')
    native,reason=_native(u,e['source']);unit=deepcopy(u);unit['native']=native
    receipt=sealed(dict(schema=INSPECTION,queue_id=q['id'],evidence_id=e['id'],scene_id=scene_id,
        target=q['target'],unit_key=u['key'],source=e['source'],grid_id=identity(e['grid']),
        labels_bindings=b,view_scope='SINGLE_SCENE_ONLY',raw_available=bool(native and Path(native['file']['path']).is_file())))
    if not historical:_addressed_plan(root,scope);_fresh_bindings(e['bindings'])
    return dict(unit=unit,result=result or dict(guard=dict(frame=None),domains={}),objects=rows,selected=chosen,
        labels=labels,support=support,native=native,tissue=None,tissue_reason='ANATOMICAL_QC_NOT_TISSUE_CLASSIFICATION',
        portable=False,anatomical_inspection=receipt,anatomical_evidence=e,raw_reason=reason)
