"""A frozen common operator, BASE/TRAIN bounds and independently addressed CHECK."""
from collections import Counter
from pathlib import Path

from . import experiment_comparison as C, experiment_manager as E, experiment_p10 as P10
from . import learning_channel_catalog as Catalog, learning_collections as Collections
from . import learning_af488 as Legacy, learning_density_check as D
from .analysis_contracts import sealed, verify_sealed
from .core import MODEL_SHA256, TARGETS, RouteError
from .remote_contracts import RemoteError, digest, identifier, read_json, require, sha256
from .xy_volume_acceptance import durable_json

WORK='compass.channel-density-work/1'
SCOPE='compass.channel-density-scope/1'
REPORT='compass.channel-density-report/1'
RECEIPT='compass.channel-density-receipt/1'
FOLDER='channel-checks'
SLOT='channel_checks'
THRESHOLDS='channel_density_thresholds'
PLANNED='channel_density_plans'
ARCHIVE_LOOKS='channel_archive_looks'
ARCHIVE_LOOK='compass.channel-archive-look/1'


def _release(root, value, release_id):
    from .learning_application_models import resolve
    from .learning_assembly import validate_authority
    from .xy_protocol import PROFILE
    release=Catalog.index(value)['releases'].get(release_id)
    require(release and ((release['route']=='XY' and release['inference']==PROFILE and release['assembly'])
                    or release['route']=='ORTHOGONAL' and release['assembly'] is None),
            'WAIT_CHANNEL_RELEASE','Выберите поканальный выпуск с закреплённым профилем.')
    model=resolve(root,release['model_id'])
    require(model['row']['weights']==release['weights'] and model['row']['card']==release['card']
            and model['profile']==release['inference'] and model['history']['history_known'],
            'CHANNEL_MODEL_CHANGED','Веса, карта или история выпуска изменились.')
    donor_projects=sorted({E.canonical(value,value['sources'][sid]['project_id']) for sid in release['TRAIN']})
    if release['assembly']:
        from .learning_assembly import COMMON_SCHEMA,restrict
        if release['assembly']['schema']==COMMON_SCHEMA:
            restrict(release['assembly'],donor_projects,[release['target']])
        else:validate_authority(dict(release['assembly'],allowed_project_ids=donor_projects))
    return release


def _members(value, projects, environment):
    require(bool(projects) and len(set(projects))==len(projects)
            and all(pid in value['projects'] and value['projects'][pid]['environment']==environment
                    and not value['projects'][pid]['archived'] for pid in projects)
            and len({value['projects'][pid]['biological_unit_id'] for pid in projects})==len(projects),
            'CHANNEL_VALIDATION_MEMBERS','Нужны разные действующие животные одной среды.')
    return {p:value['projects'][p]['biological_unit_id'] for p in sorted(projects)}


def scope(root, release_id, left, right, *, title, sampling_evidence='', strata=(),
          transfer_evidence='', biological_budget_mm3=None):
    """Declare the contrast, required animals and sampling evidence before CHECK."""
    value=E.read(root)
    state=C.read_registry(root,value)
    release=Catalog.index(value)['releases'].get(release_id)
    require(release and isinstance(title,str) and title.strip()
            and bool(left) and (bool(right) or len(left)==1),'CHANNEL_CHECK_SCOPE',
            'Задайте два плеча контраста или одно животное для локального CHECK.')
    members=_members(value,[*left,*right],release['environment'])
    factors={r['factor_id'] for r in state['design']['factors']}
    require(set(strata)<=factors and all(isinstance(t,str) for t in (sampling_evidence,transfer_evidence))
            and (biological_budget_mm3 is None or D.finite(biological_budget_mm3) and biological_budget_mm3>0),
            'CHANNEL_CHECK_SCOPE','Проверьте страты, основание отбора и бюджет ошибки.')
    assigned=C.members(value,state)
    require(all(all(assigned[p]['values'].get(k) is not None for k in strata) for p in members),
            'CHANNEL_CHECK_SCOPE','Заполните значения факторов выбранных страт.')
    return sealed(dict(schema=SCOPE,experiment_id=value['experiment_id'],environment=release['environment'],
        release_id=release_id,target=release['target'],title=title.strip(),design_id=state['design']['id'],
        groups=dict(left=sorted(left),right=sorted(right)),members=members,
        factors={p:assigned[p]['values'] for p in members},strata=sorted(set(strata)),
        sampling_evidence=sampling_evidence.strip(),transfer_evidence=transfer_evidence.strip(),
        biological_budget_mm3=biological_budget_mm3))


def _check_scope(value, state, release, scope_):
    verify_sealed(scope_,SCOPE)
    groups=scope_['groups']
    members=_members(value,[*groups['left'],*groups['right']],release['environment'])
    saved={p:v['values'] for p,v in C.members(value,state).items() if p in members}
    require(scope_['experiment_id']==value['experiment_id'] and scope_['release_id']==release['id']
            and scope_['target']==release['target'] and scope_['environment']==release['environment']
            and scope_['design_id']==state['design']['id'] and members==scope_['members']
            and saved==scope_['factors'],'CHANNEL_CHECK_SCOPE_CHANGED','Изменились дизайн или состав вопроса CHECK.')


def _selected(root,value,target,role,projects,revision=None):
    if revision:
        sources=Collections.current_sources(root,value,revision,role=role,target=target)
    else:
        sources=[s for s in E.latest_sources(value) if s['role']==role and s['target']==target]
    return sorted((s for s in sources if E.canonical(value,s['project_id']) in projects),key=lambda s:s['id'])


def _work_guard(root,value,state,release):
    guard=P10.active(root,value,state,release['environment'])
    require(guard,'COMMON_P10_UNAVAILABLE','Нужно закрепить общий трёхканальный эталон P10.')
    return guard


def _model_conditions(root,value,release,pid,*,scenes=None):
    from .learning_channel_domain import project_input
    selected=project_input(root,value,pid,release['target'],scenes=scenes)
    Catalog._admit(root,value,release,selected)
    return selected


def _slot(pid, scene, target, role):
    return digest(dict(project_id=pid,scene_id=scene,target=target,role=role))


def _address(root,value,source,release,guard):
    from .learning_data import arrays, require_volume_reference
    from .xy_volume_input import image_hash
    require_volume_reference(source)
    native=Legacy.freeze_geometry(root,value,[source],target=release['target'])[source['id']]
    image,_,support=arrays(root,source,reference=False)
    g=source['geometry']
    require(list(image.shape)==g['shape_zyx'],'CHANNEL_WORK_INPUT','W не совпадает с объявленной сеткой ZYX.')
    scope_=P10.resolve(root,native['project_id'],release['environment'])
    require(scope_ and scope_[0]['id']==guard['id'],'COMMON_P10_SCOPE','P10 относится к другому проекту.')
    extra={}
    from .learning_assembly import common_extent
    extent=common_extent(release['assembly'],source['target'])
    if extent:
        from . import learning_observed as O
        acquired,observed,grid=O.neutral(root,source,extent)
        extra.update(observed_extent=extent,observed_grid=grid,observed_W_sha256=image_hash(acquired),
                     observed_support_sha256=image_hash(observed))
    elif release['route']=='ORTHOGONAL':
        import numpy as np
        with np.load(E.checked(root,source['data']),allow_pickle=False) as data:
            context=data['context_image'] if 'context_image' in data.files else image
        extra['orthogonal_context_sha256']=image_hash(context)
    return dict(**native,grid=g,coordinate_error_xyz_um=[0.,0.,0.],
                W_sha256=image_hash(image),support_sha256=image_hash(support.astype('uint8')),
                p10_scope=scope_[1],reference_sha256=source['provenance'].get('GT_sha256'),**extra)


def _entry(value,pid,scene,release,role,source=None,geometry=None,reason=None):
    return dict(slot=_slot(pid,scene,release['target'],role),project_id=pid,
                biological_unit_id=value['projects'][pid]['biological_unit_id'],scene_id=scene,
                source_id=source['id'] if source else None,source=source if geometry else None,
                geometry=geometry,reason=reason)


def _stage(destination, plan, data_paths):
    root=Path(destination).expanduser().resolve()/plan['id']
    root.mkdir(parents=True,exist_ok=True)
    manifest=root/'WORK.json'
    if manifest.exists():
        require(read_json(manifest)==plan,'CHANNEL_WORK_CHANGED','План уже существует с другими байтами.')
    else:
        durable_json(manifest,plan)
    for ref,path in data_paths:
        require(E.capture(root/'pool',path,expected_sha256=ref['sha256'])==ref,
                'CHANNEL_WORK_INPUT','Размер или адрес объекта не совпал.')
    return root


def stage_train(root,destination,release_id,projects,base_weights,*,revision=None):
    value=E.read(root)
    state=C.read_registry(root,value)
    release=_release(root,value,release_id)
    target=release['target']
    members=_members(value,list(projects),release['environment'])
    sources=_selected(root,value,target,'TRAIN',members,revision)
    require(len(members)>=2 and Counter(E.canonical(value,s['project_id']) for s in sources)==
            Counter({p:2 for p in members}) and len({s['native_identity'] for s in sources})==len(sources),
            'CHANNEL_TRAIN_LIMITS','Нужны два различных TRAIN каждого объявленного животного.')
    guard=_work_guard(root,value,state,release)
    from .core import file_hash
    path=Path(base_weights).expanduser().resolve(strict=True)
    sha=file_hash(path)
    require(release['environment']!='REAL' or sha==MODEL_SHA256,'CHANNEL_BASE_WEIGHTS','Нужны подлинные исходные веса BASE.')
    weights=dict(file='objects/'+sha,sha256=sha,bytes=path.stat().st_size)
    rows=[]
    for s in sources:
        g=_address(root,value,s,release,guard)
        rows.append(_entry(value,g['project_id'],E.scene_key(value,s['project_id'],s['scene_id'])[1],
                           release,'TRAIN',s,g))
    conditions={p:digest(_model_conditions(root,value,release,p,
                    scenes=sorted(r['scene_id'] for r in rows if r['project_id']==p))) for p in members}
    plan=sealed(dict(schema=WORK,phase='TRAIN',release=release,guard=guard,weights=weights,
        members=members,rows=sorted(rows,key=lambda r:r['slot']),conditions=conditions,
        collection=revision,scope=None,threshold=None,history='TRAIN_ONLY'))
    return _stage(destination,read_plan(plan),[(weights,path)]+[(s['data'],E.checked(root,s['data'])) for s in sources])


def _declared(value,pid,registered,*,records=None):
    project=value['projects'][pid]
    if project['environment']=='SYNTHETIC':
        scenes=sorted(registered)
        return scenes+[f'EXPECTED_CHECK_{i}' for i in range(len(scenes)+1,5)]
    if records is None:
        records=Collections._records(project)
    sample=records.get(('sample','current'),{})
    if sample.get('frozen') and not sample.get('stale'):
        return sorted(m['scene_key'] for m in sample.get('selected',[])
                      if m['role'].removeprefix('DEMO_').split('_',1)[0]=='CHECK')
    return []


def _checks(root,value,release,guard,projects,revision,*,per_stack=False):
    from .learning_catalog_history import describe, independent
    target=release['target']
    source_by_id=value['sources']
    latest={s['id'] for s in E.latest_sources(value)}
    if revision:
        selection=Collections.index(value)['revisions'].get(revision)
        require(selection and selection['role']=='CHECK','CHANNEL_CHECK_SCOPE','Выберите редакцию CHECK.')
        selected=[source_by_id[s] for s in selection['source_ids'] if source_by_id[s]['target']==target]
    else:
        selected=_selected(root,value,target,'CHECK',projects)
    selected=[s for s in selected if E.canonical(value,s['project_id']) in projects]
    history=describe(root,value,release['model_id'])
    calibration=[source_by_id[r['id']] for r in (release['assembly'] or {}).get('calibration_sources',[])]
    independence={r['source_id']:r['state'] for r in independent(value,history,selected,training=calibration)}
    groups={pid:{} for pid in projects}
    for s in selected:
        _,sid=E.scene_key(value,s['project_id'],s['scene_id'])
        pid=E.canonical(value,s['project_id'])
        require(sid not in groups[pid],'CHANNEL_CHECK_ROSTER','Для стека выбраны две редакции CHECK.')
        groups[pid][sid]=s
    conditions,rows={},[]
    for pid,registered in sorted(groups.items()):
        roster=_declared(value,pid,registered)
        roster_issue=None
        if len(roster)!=4:
            roster_issue='WAIT_FROZEN_CHECK_ROSTER'
            roster=sorted(set(roster)|set(registered))
            roster.extend(f'EXPECTED_CHECK_{i}' for i in range(len(roster)+1,5))
        domain=None
        scoped={}
        if not per_stack:
            try:
                conditions[pid]=digest(_model_conditions(root,value,release,pid))
            except (OSError,RouteError,RemoteError) as error:
                domain=conditions[pid]=getattr(error,'code','WAIT_ACQUISITION_DOMAIN')
        for sid in roster:
            s=registered.get(sid)
            reason=roster_issue or ('WAIT_GT' if s is None else
                    'WAIT_CHECK_REVISION' if s['id'] not in latest else
                    independence[s['id']] if independence[s['id']]!='ELIGIBLE' else domain)
            g=None
            if not reason:
                try:
                    if per_stack:
                        scoped[sid]=digest(_model_conditions(root,value,release,pid,scenes=(sid,)))
                    g=_address(root,value,s,release,guard)
                    require(g['project_id']==pid,'CHANNEL_CHECK_SCOPE','GT этого стека относится к другому животному.')
                except (OSError,RouteError,RemoteError) as error:
                    reason=getattr(error,'code','WAIT_REFERENCE_REVIEW')
                    g=None
            rows.append(_entry(value,pid,sid,release,'CHECK',s,g,reason))
        if per_stack:
            conditions[pid]=dict(per_check=scoped)
    return sorted(rows,key=lambda r:r['slot']),conditions,history


def _opened_history(value,history,target):
    """A prepared D04 roster can exist without any committed CHECK result."""
    from .core import file_hash
    paths={Path(run['path']) for h in history['ancestry']
           if (run:=value['runs'].get(value['models'][h['id']]['run_id']))}
    opened=set()
    for root in sorted(paths):
        for path in root.glob('checks/*/units/*/result.json'):
            commit=path.parent/'commit.json'
            if not commit.is_file() or read_json(commit).get('result_sha256')!=file_hash(path):
                continue
            row=read_json(path)
            source=value['sources'].get(row['binding']['source_id'])
            if source and source['target']==target and source['role']=='CHECK':
                opened.add(source['native_identity'])
    return opened


def remember_archive(root, audit):
    """Carry the physical CHECK addresses of a historical audit into this experiment."""
    from .experiment_analysis_binding import ALIAS
    from .experiment_check_archive import verify_audit

    audit = verify_audit(audit)
    value = E.read(root)
    state = C.read_registry(root, value)
    source_id = identifier(audit['project_id'])
    project_id = E.canonical(value, source_id)
    relationship = value.get('_identities', {}).get('aliases', {}).get(source_id, {}).get('relationship')
    legacy_ref = state['aliases'].get(source_id) if relationship in (None, 'LEGACY_NUMERIC_ALIAS') else None
    legacy_addresses = None
    if legacy_ref:
        legacy = C.load(root, legacy_ref, ALIAS)
        project_id = identifier(legacy['registered_project_id'])
        member = value['projects'].get(project_id)
        require(legacy['source_project_id'] == source_id and member
                and legacy['biological_unit_id'] == member['biological_unit_id'],
                'CHANNEL_ARCHIVE_LOOK', 'Исторический UUID относится к другому животному.')
        legacy_addresses = {(r['target'], r['scene_id']) for r in legacy['addresses']}
    member = value['projects'].get(project_id)
    require(member and not member['archived'] and member['environment'] == audit['environment_kind'],
            'CHANNEL_ARCHIVE_LOOK', 'Архив относится к другому участнику или среде эксперимента.')
    # Legacy alias proofs use the exact same scene IDs in both UUIDs.
    address_project = project_id if legacy_ref else source_id
    addresses = set()
    for row in audit['rows']:
        if row['state'] != 'MEASURED':
            continue
        require(row['target'] in TARGETS, 'CHANNEL_ARCHIVE_LOOK', 'Неизвестный канал архивного CHECK.')
        sha256(row['unit_sha256'])
        sha256(row['GT_sha256'])
        address = row['target'], identifier(row['scene_id'])
        require(legacy_addresses is None or address in legacy_addresses, 'CHANNEL_ARCHIVE_LOOK',
                'Поле и канал отсутствуют в сверенной native-описи исторического проекта.')
        E.scene_key(value, address_project, address[1])
        addresses.add(address)
    require(addresses, 'CHANNEL_ARCHIVE_LOOK', 'Нужен архив с проверенными масками и GT.')
    record = sealed(dict(schema=ARCHIVE_LOOK, experiment_id=value['experiment_id'],
                         audit_id=sha256(audit['id']), plan_sha256=sha256(audit['origin']['plan_sha256']),
                         source_project_id=source_id, project_id=address_project, environment=member['environment'],
                         addresses=[dict(target=target, scene_id=scene) for target, scene in sorted(addresses)]))
    previous = state.get(ARCHIVE_LOOKS, {}).get(record['id'])
    if previous is None:
        def remember(_, comparison):
            comparison.setdefault(ARCHIVE_LOOKS, {})[record['id']] = record
        C.update(root, C.revisions(value, state), remember)
    else:
        require(previous == record, 'CHANNEL_ARCHIVE_LOOK', 'Изменилась запись истории CHECK.')
    return record


def _archive_addresses(value, state, *, target=None):
    return {E.scene_key(value, row['project_id'], addr['scene_id'])
            for row in state.get(ARCHIVE_LOOKS, {}).values() for addr in row['addresses']
            if target is None or addr['target'] == target}


def _archive_overlap(value, state, sources, target):
    addresses = _archive_addresses(value, state, target=target)
    return any(E.scene_key(value, source['project_id'], source['scene_id']) in addresses for source in sources)


def reserved_check_scenes(root, project_id):
    """Physical scenes already represented by a catalogue source or archive CHECK."""
    value, state = C.inspection_context(root)
    pid = E.canonical(value, project_id)
    require(pid in value['projects'] and not value['projects'][pid]['archived'],
            'WAIT_PROJECT_SCOPE', 'Проект должен быть связан с действующим участником эксперимента.')
    addresses = _archive_addresses(value, state)
    addresses.update(E.scene_key(value, s['project_id'], s['scene_id']) for s in value['sources'].values()
                     if s['role'] in ('TRAIN', 'CHECK') and E.canonical(value,s['project_id'])==pid)
    return sorted(s for p,s in addresses if p==pid)


def stage_check(root,destination,scope_,training,*,revision=None):
    from .learning_channel_worker import read_report
    value=E.read(root)
    state=C.read_registry(root,value)
    release=_release(root,value,scope_['release_id'])
    _check_scope(value,state,release,scope_)
    guard=_work_guard(root,value,state,release)
    train=read_work(training)
    base=read_report(training,verify_metrics=True)
    require(train['phase']=='TRAIN' and train['release']['id']==release['id'] and train['guard']==guard
            and base['state']=='COMPLETE' and base['limits'] is not None,
            'CHANNEL_TRAIN_LIMITS','Нужен проверенный расчёт BASE на TRAIN этого выпуска и P10.')
    current=_selected(root,value,release['target'],'TRAIN',train['members'],train['collection'])
    require({s['id'] for s in current}=={r['source_id'] for r in train['rows']} and all(
        r['geometry']==_address(root,value,r['source'],release,guard) for r in train['rows']),
        'WAIT_TRAIN_REVISION','Изменились W, GT, Z или P10 исходных TRAIN.')
    members=scope_['members']
    require(not scope_['groups']['right'] or set(members)<=set(train['members']) or scope_['transfer_evidence'],
            'WAIT_LIMIT_TRANSFER','Для нового состава контраста укажите основание переноса замороженных порогов.')
    threshold=dict(id=base['id'],work_id=train['id'],limits=base['limits'],p10_reference=guard['id'],
                   animals=base['animals'],projects=sorted(train['members']),derived_at=base['completed_at'],
                   source_ids=sorted(r['source_id'] for r in train['rows']),
                   geometry={r['source_id']:digest(r['geometry']) for r in train['rows']})
    def freeze_train(base_,comparison):
        table=comparison.setdefault(THRESHOLDS,{})
        old=table.setdefault(threshold['id'],threshold)
        require(old==threshold,'CHANNEL_TRAIN_LIMITS','Конфликт закреплённого профиля пределов.')
    state=C.update(root,C.revisions(value,state),freeze_train)
    return _stage_check(root,destination,scope_,release,guard,threshold,revision,
                        per_stack=release['environment']=='REAL')


def stage_local_check(root,destination,release_id,pid):
    """Register the local CHECK with a previously accepted, current TRAIN threshold."""
    value=E.read(root)
    state=C.read_registry(root,value)
    release=_release(root,value,release_id)
    guard=_work_guard(root,value,state,release)
    approved={r['threshold_id'] for r in state.get(PLANNED,{}).values() if r['release_id']==release_id}
    candidates=[v for k,v in state.get(THRESHOLDS,{}).items() if k in approved and v['p10_reference']==guard['id']
                and _fresh_threshold(value,v)]
    require(len(candidates)==1,'WAIT_TRAIN_THRESHOLD','Закрепите один применимый предел BASE по TRAIN для этого выпуска.')
    threshold=candidates[0]
    require(all(digest(_address(root,value,value['sources'][sid],release,guard))==proof
                for sid,proof in threshold['geometry'].items()),
            'WAIT_TRAIN_REVISION','Изменилась опора или подготовка исходных TRAIN.')
    question=scope(root,release_id,[pid],[],title='Локальный CHECK · '+value['projects'][pid]['biological_unit_id'])
    return _stage_check(root,destination,question,release,guard,threshold,None,per_stack=True)


def _stage_check(root,destination,scope_,release,guard,threshold,revision,*,per_stack=False):
    from .experiment_transfer import _previous_looks

    value=E.read(root)
    state=C.read_registry(root,value)
    _check_scope(value,state,release,scope_)
    members=scope_['members']
    rows,conditions,history=_checks(root,value,release,guard,members,revision,per_stack=per_stack)
    exposure={r['source']['native_identity'] for r in rows if r['source']}
    from .learning_evaluation import _prior_looks,assisted_reference
    previously_opened=_opened_history(value,history,release['target'])|_prior_looks(root,value,release['target'])
    previously_opened.update(r['source']['native_identity'] for r in rows if r['source'] and assisted_reference(root,r['source']))
    prior=state.get(PLANNED,{})
    for ref in prior.values():
        if ref['target']!=release['target']:
            continue
        if ref['release_id']==release['id'] and ref['scope_id']==scope_['id'] and ref['threshold_id']==threshold['id']:
            continue
        previously_opened.update(ref['native_identities'])
    archive_overlap=_archive_overlap(value,state,[r['source'] for r in rows if r['source']],release['target'])
    retrospective=bool(exposure&previously_opened)
    plan=sealed(dict(schema=WORK,phase='CHECK',release=release,guard=guard,weights=release['weights'],
        members=members,rows=rows,conditions=conditions,collection=revision,
        scope=scope_,threshold=threshold,history='PROSPECTIVE'))
    if per_stack:
        plan=sealed(dict(plan,conditions_basis='PER_CHECK_STACK'))
    if archive_overlap or (retrospective and plan['id'] not in prior):
        plan=sealed(dict(plan,history='RETROSPECTIVE'))
    read_plan(plan)
    def freeze_check(_,comparison):
        entry=dict(target=release['target'],release_id=release['id'],scope_id=scope_['id'],threshold_id=threshold['id'],
                   native_identities=sorted(exposure))
        old=comparison.setdefault(PLANNED,{}).setdefault(plan['id'],entry)
        require(old==entry,'CHANNEL_WORK_CHANGED','Изменилась подписанная опись CHECK.')
    if plan['id'] not in prior:
        C.update(root,C.revisions(value,state),freeze_check)
    data=[(plan['weights'],E.checked(root,plan['weights']))]
    data.extend((r['source']['data'],E.checked(root,r['source']['data'])) for r in rows if r['source'])
    return _stage(destination,read_plan(plan),data)


def read_plan(plan):
    from .learning_data import require_volume_reference
    verify_sealed(plan,WORK)
    release=verify_sealed(plan['release'],Catalog.RELEASE)
    guard=P10.validate_profile(plan['guard'],release['experiment_id'],release['environment'])
    phase=plan['phase']
    source_rows=[r for r in plan['rows'] if r['source']]
    require(phase in ('TRAIN','CHECK') and plan['members'] and release['target'] in TARGETS
            and release['model_engine']==('FULL_CPSAM' if release['environment']=='REAL' else 'ANALYTICAL')
            and len({r['slot'] for r in plan['rows']})==len(plan['rows'])
            and len({r['source']['native_identity'] for r in source_rows})==len(source_rows)
            and set(plan['members'])=={r['project_id'] for r in plan['rows']},
            'CHANNEL_WORK_CHANGED','Неверная опись поканального задания.')
    for r in plan['rows']:
        require(r['biological_unit_id']==plan['members'][r['project_id']]
                and r['slot']==_slot(r['project_id'],r['scene_id'],release['target'],phase)
                and bool(r['reason'])!=(r['source'] is not None),
                'CHANNEL_WORK_CHANGED','Некорректная позиция в описи.')
        if not r['source']:
            continue
        src,g=r['source'],r['geometry']
        require_volume_reference(src)
        require(src['id']==r['source_id'] and src['target']==release['target'] and src['role']==phase
                and src['environment']==release['environment'] and g['project_id']==r['project_id']
                and src['geometry']==g['grid'] and src['biological_unit_id']==r['biological_unit_id']
                and g['p10_scope']['project_id']==r['project_id'],
                'CHANNEL_WORK_CHANGED','Исходник другого канала, сетки или роли.')
        P10.validate_scope(guard,g['p10_scope'],[r['project_id']],release['environment'])
        for key in ('W_sha256','support_sha256'):
            sha256(g[key])
    if phase=='TRAIN':
        require(plan['scope'] is None and plan['threshold'] is None and len(source_rows)==2*len(plan['members'])
                and len(plan['members'])>=2 and Counter(r['project_id'] for r in source_rows)==
                Counter({p:2 for p in plan['members']}) and
                (release['environment']!='REAL' or plan['weights']['sha256']==MODEL_SHA256),
                'CHANNEL_TRAIN_LIMITS','BASE допускается только на закреплённых TRAIN.')
    else:
        scope_=verify_sealed(plan['scope'],SCOPE)
        require(scope_['release_id']==release['id'] and scope_['members']==plan['members']
                and plan['weights']==release['weights'] and plan['history'] in ('PROSPECTIVE','RETROSPECTIVE'),
                'CHANNEL_WORK_CHANGED','Неверный вопрос, оператор или веса CHECK.')
        Legacy.validate_limits(plan['threshold']['limits'])
        sha256(plan['threshold']['id'])
    return plan


def read_work(folder):
    path=Path(folder)/'WORK.json'
    require(path.is_file() and not path.is_symlink() and path.stat().st_size<=16*1024**2,
            'CHANNEL_WORK_CHANGED','Нужна доступная опись WORK.json до 16 МиБ.')
    return read_plan(read_json(path))


def load_receipt(root,ref):
    result=C.load(root,ref,RECEIPT)
    report=verify_sealed(result['report'],REPORT)
    scope_=verify_sealed(result['scope'],SCOPE)
    require(ref['file']==FOLDER+'/'+ref['id']+'.json' and report['phase']=='CHECK'
            and result['experiment_id']==scope_['experiment_id']==ref['experiment_id']
            and result['release_id']==scope_['release_id']==report['release_id']==ref['release_id']
            and result['target']==scope_['target']==report['target']
            and report['threshold']['id']==ref['threshold_id'] and scope_['id']==ref['scope_id']
            and result['native_identities']==ref['native_identities']
            and report['scientific_qualification'] is False,
            'CHANNEL_CHECK_RECEIPT','Неверный паспорт результатов CHECK.')
    return result


def validate_registry(root,comparison,*,parent=None,full=False):
    prior=parent or {}
    tables={k:comparison.get(k,{}) for k in (THRESHOLDS,PLANNED,SLOT,ARCHIVE_LOOKS)}
    for k,table in tables.items():
        require(isinstance(table,dict) and all(table.get(i)==v for i,v in prior.get(k,{}).items()),
                'CHANNEL_CHECK_RECEIPT','Закреплённые версии CHECK сохраняются в истории.')
    for key,row in tables[THRESHOLDS].items():
        sha256(key)
        require(row['id']==key and len(row['projects'])>=2 and
                set(row['source_ids'])==set(row['geometry']) and len(row['source_ids'])==2*len(row['projects']),
                'CHANNEL_TRAIN_LIMITS','Неверная опись порогов BASE.')
        Legacy.validate_limits(row['limits'])
    for key,row in tables[PLANNED].items():
        sha256(key)
        require(row['target'] in TARGETS and row['threshold_id'] in tables[THRESHOLDS],
                'CHANNEL_CHECK_RECEIPT','План CHECK ссылается на чужие пределы.')
    for key,row in tables[ARCHIVE_LOOKS].items():
        if row == prior.get(ARCHIVE_LOOKS, {}).get(key):
            continue
        verify_sealed(row, ARCHIVE_LOOK)
        require(row['id']==key and row['experiment_id']==comparison['experiment_id']
                and row['environment'] in ('REAL','SYNTHETIC') and row['addresses']
                and len({(a['target'],a['scene_id']) for a in row['addresses']})==len(row['addresses'])
                and all(a['target'] in TARGETS and identifier(a['scene_id']) for a in row['addresses']),
                'CHANNEL_ARCHIVE_LOOK','Некорректная опись архивных CHECK.')
        identifier(row['project_id'])
        identifier(row['source_project_id'])
        sha256(row['audit_id'])
        sha256(row['plan_sha256'])
    for key,ref in tables[SLOT].items():
        require(ref['id']==key and ref['file']==FOLDER+'/'+key+'.json'
                and ref['experiment_id']==comparison['experiment_id'] and ref['threshold_id'] in tables[THRESHOLDS],
                'CHANNEL_CHECK_RECEIPT','Адрес поканальной проверки изменён.')
        if full and ref!=prior.get(SLOT,{}).get(key):
            row=load_receipt(root,ref)
            report=row['report']
            match=tables[PLANNED].get(report['work_id'])
            require(match and match['scope_id']==ref['scope_id'] and match['release_id']==ref['release_id']
                    and match['threshold_id']==ref['threshold_id']
                    and set(ref['native_identities'])<=set(match['native_identities']),
                    'CHANNEL_CHECK_RECEIPT','Результат не соответствует закреплённому плану CHECK.')


def current_check(root,plan):
    require(plan['phase']=='CHECK','CHANNEL_CHECK_RECEIPT','Выберите закреплённый план CHECK.')
    value=E.read(root)
    state=C.read_registry(root,value)
    release=_release(root,value,plan['release']['id'])
    _check_scope(value,state,release,plan['scope'])
    guard=_work_guard(root,value,state,release)
    require(guard==plan['guard'],'COMMON_P10_SCOPE','Общий P10 изменился.')
    threshold=plan['threshold']
    require(state.get(THRESHOLDS,{}).get(threshold['id'])==threshold and plan['id'] in state.get(PLANNED,{})
            and _fresh_threshold(value,threshold),'WAIT_TRAIN_REVISION',
            'Сначала закрепите пределы и план на актуальных TRAIN до CHECK.')
    require(all(digest(_address(root,value,value['sources'][sid],release,guard))==expected
                for sid,expected in threshold['geometry'].items()),
            'WAIT_TRAIN_REVISION','Изменилась подготовка или опора исходного TRAIN.')
    current,conditions,_=_checks(root,value,release,guard,plan['members'],plan['collection'],
                                per_stack=plan.get('conditions_basis')=='PER_CHECK_STACK')
    require(current==plan['rows'] and conditions==plan['conditions'],
            'CHANNEL_WORK_CHANGED','CHECK, GT, W или область применения изменились. Откройте новую редакцию.')
    require(plan['history']!='PROSPECTIVE' or not _archive_overlap(value,state,
                [r['source'] for r in current if r['source']],release['target']),
            'WAIT_INDEPENDENT_CHECK','В этих полях подтверждён прежний CHECK. Закрепите новую редакцию.')
    return value,state,conditions


def publish(root, folder):
    from .learning_channel_worker import read_report
    plan=read_work(folder)
    value,state,conditions=current_check(root,plan)
    release,threshold=plan['release'],plan['threshold']
    report=read_report(folder,verify_metrics=True)
    require(report['computed']>0,'WAIT_CHECK_RESULT','Сначала получите хотя бы одну принятую маску CHECK.')
    addressable={r['slot'] for r in plan['rows'] if r['slot'] in report['units']}
    identities=sorted({r['source']['native_identity'] for r in plan['rows'] if r['slot'] in addressable})
    summary=sealed(dict(schema=RECEIPT,experiment_id=value['experiment_id'],release_id=release['id'],
                       target=release['target'],scope=plan['scope'],conditions=conditions,report=report,
                       check_source_ids={pid:sorted(r['source_id'] for r in plan['rows']
                            if r['project_id']==pid and r['source_id'])
                            for pid in plan['members']},native_identities=identities))
    def change(base,comparison):
        rows=comparison.setdefault(SLOT,{})
        if summary['id'] not in rows:
            ref=C.store(root,FOLDER,summary)
            rows[summary['id']]=dict(ref,experiment_id=base['experiment_id'],release_id=release['id'],
                scope_id=plan['scope']['id'],threshold_id=plan['threshold']['id'],native_identities=identities,
                projects=sorted(plan['members']),order=max((r['order'] for r in rows.values()),default=0)+1)
    C.update(root,C.revisions(value,state),change)
    return summary


def local_status(root,value,release,project_input):
    """A technical assignment and scientific readiness have different authorities."""
    pid=project_input['project_id']
    state=C.read_registry(root,value)
    refs=[r for r in state.get(SLOT,{}).values() if r['release_id']==release['id'] and pid in r['projects']]
    if not refs:
        return None
    historical = None
    for ref in sorted(refs,key=lambda r:r['order'],reverse=True):
        result=load_receipt(root,ref)
        report=result['report']
        guard=P10.active(root,value,state,release['environment'])
        if (not guard or guard['id']!=report['p10_reference'] or not _fresh_threshold(value,report['threshold'])):
            continue
        cut=result['conditions'][pid]
        if isinstance(cut,dict):
            _,now,_=_checks(root,value,release,guard,{pid:value['projects'][pid]['biological_unit_id']},
                             None,per_stack=True)
            if cut!=now[pid]:
                continue
        elif cut!=digest(project_input):
            from .learning_channel_domain import project_input as project_scope
            whole=project_scope(root,value,pid,release['target'])
            fields={r['scene_id']:r for r in whole['rows']}
            if cut!=digest(whole) or not all(fields.get(r['scene_id'])==r for r in project_input['rows']):
                continue
        lifecycle=result['check_source_ids'][pid]
        current=_selected(root,value,release['target'],'CHECK',[pid])
        records=Collections._records(value['projects'][pid])
        registered={E.scene_key(value,s['project_id'],s['scene_id'])[1]:s for s in current}
        roster=_declared(value,pid,registered,records=records)
        if len(registered)!=len(current) or len(roster)!=4 or any(s not in registered for s in roster):
            continue
        current=[registered[s] for s in roster]
        if lifecycle!=sorted(r['id'] for r in current):
            continue
        checks=Legacy.reference_rows(value,records,current)
        if any('reason' in r for r in checks):
            continue
        animal=report['animals'][pid]
        status=dict(state=admission_state(report,pid), qualification='ENGINEERING_ONLY',
                    rows=checks,requests=[],receipt_id=result['id'],metrics=animal,contrast=report['contrast'])
        report_sources=[value['sources'][sid] for ids in result['check_source_ids'].values()
                        for sid in ids if sid in value['sources']]
        exposed=_archive_overlap(value,state,report_sources,release['target'])
        if report['history']!='PROSPECTIVE' or exposed:
            if animal['state']=='PASS':
                status['state']='WAIT_INDEPENDENT_CHECK'
            historical=historical or status
        else:
            return status
    if historical is not None:
        return historical
    return dict(state='WAIT_CURRENT_CHECK',rows=[],requests=[],
                reason='Опубликованные результаты относятся к прежним входам.')


def admission_state(report, project_id):
    state=report['animals'][project_id]['state']
    if state=='FAIL':
        return 'LOCAL_CHECK_FAILED'
    if state!='PASS':
        return 'WAIT_CHECK_RESULT'
    if report.get('history')!='PROSPECTIVE':
        return 'WAIT_INDEPENDENT_CHECK'
    if report['contrast']['state']=='FAIL_BETWEEN_BIAS':
        return 'CHECK_BETWEEN_PROJECT_BIAS'
    return 'LOCAL_CHECK_PASSED'


def _fresh_threshold(value,proof):
    ids={r['id'] for r in E.latest_sources(value) if r['role']=='TRAIN'}
    return set(proof['source_ids'])<=ids
