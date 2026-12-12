"""Read-only availability projection for experiment comparisons."""
from collections import defaultdict
from pathlib import Path

from . import experiment_check_density as density, experiment_comparison as comparison
from . import experiment_manager as manager, experiment_measurement_registry as registry
from .analysis_contracts import identity, inside, read, require, verify_sealed
from .core import TARGETS
from .remote_contracts import relative

WAIT = 'WAIT_INPUT'
READY = 'READY'
PARTIAL = 'PARTIAL'
UNSUPPORTED = 'NOT_APPLICABLE'
INCOMPATIBLE = 'INCOMPARABLE'
DEFERRED = 'WAIT_MEASUREMENT'
REGISTERED = 'INPUTS_REGISTERED'
SOURCES = tuple(registry.SOURCE_NAMES)


def stamp(path):
    try:
        return density._file_stamp(path)
    except density.INPUT_ERRORS:
        return None


class Index:
    """Only the changed artifact is read again when the live catalogue changes."""

    def __init__(self):
        self.entries = {}

    def resolve(self, key, paths, load):
        stamps = {p:stamp(p) for p in paths}
        if key in self.entries and self.entries[key][0]==stamps:
            return self.entries[key][1]
        result = load()
        require(all(stamp(p)==old for p,old in stamps.items()), 'COMPARISON_SOURCES_STALE',
                'Привязанный файл изменился во время чтения.')
        if len(self.entries)>=128:
            self.entries.pop(next(iter(self.entries)))
        self.entries[key] = stamps,result
        return result


class FileRevisions:
    def __init__(self):
        self.stamps = {}

    def add(self, path):
        if path not in self.stamps:
            self.stamps[path] = stamp(path)

    def extend(self, paths):
        for path in paths:
            self.add(path)

    def unchanged(self):
        return all(stamp(p)==old for p,old in self.stamps.items())


def issue(error, fallback):
    return dict(code=getattr(error, 'code', fallback), detail=str(error))


def participant(project, member, design):
    return dict(project_id=project['project_id'], title=project['title'], environment=project['environment'],
                biological_unit_id=project['biological_unit_id'], observation_id=member['observation_id'],
                **density.project_passport(project,member,design))


def _manual(root, project, records, sources, tracked):
    from .learning_data import require_volume_reference

    # Roster membership originates in the project, not in the filenames.
    union = {sid: s for slots in sources.values() for sid, s in slots.items()}
    roster = density._roster(project, records, union)
    require(roster and len(roster)==len(set(roster)), 'WAIT_FROZEN_CHECK_ROSTER',
            'Нужна действующая выборка CHECK.')
    fields = {}
    for sid in roster:
        scene = records.get(('scene',sid), {})
        address = dict(scene_id=sid, label=scene.get('name') or sid, role='CHECK',
                       placeholder=(not scene and sid not in union and sid.startswith('EXPECTED_CHECK_')))
        for target in TARGETS:
            source = sources.get(target, {}).get(sid)
            row = {**address, 'target':target, 'state':WAIT, 'reason':'WAIT_GT'}
            if source:
                row.update(source_id=source['id'], GT_sha256=source['provenance'].get('GT_sha256'),
                           data_sha256=source['data']['sha256'], geometry=source['geometry'])
                try:
                    require(source['environment']==project['environment']
                            and source['biological_unit_id']==project['biological_unit_id'] and source['role']=='CHECK',
                            'CHECK_DENSITY_SCOPE', 'Чужая редакция CHECK.')
                    require_volume_reference(source)
                    local = inside(root,relative(source['data']['file']))
                    tracked.add(local)
                    require(local.is_file(), 'CHECK_OBJECT_UNAVAILABLE','Файл зарегистрированной GT недоступен.')
                    require(local.stat().st_size==source['data']['bytes'], 'CHECK_OBJECT_CHANGED',
                            'Размер файла разметки отличается от регистрации.')
                    row.update(density._field_grid(source,records,sid), state=REGISTERED, reason=None)
                except density.INPUT_ERRORS as error:
                    row.update(reason=getattr(error,'code','CHECK_FILES_UNAVAILABLE'),detail=str(error))
            fields[sid,target] = row
    return fields


def _binding_paths(root, ref):
    path = comparison.root_path(root)/'bindings'/comparison.identifier(ref['id'])
    commit = path/'commit.json'
    proof = verify_sealed(read(commit),'compass.analysis-commit/1')
    require(proof['kind']=='EXPERIMENT_BINDING' and proof['binding']=={'id':ref['id']},
            'COMPARISON_BINDING_CHANGED','Коммит относится к другой сводке.')
    return (commit, path/'binding.json', *(inside(path,n) for n in proof['files']))


def _binding(root, ref, person):
    from . import experiment_analysis_binding as binding

    path, data = binding.open_binding(root, ref)
    require(all(data[k]==person[k] for k in ('project_id','biological_unit_id','environment','observation_id')),
            'COMPARISON_SOURCE_SCOPE','Сводка другого наблюдения, проекта или животного.')
    supports = list(binding.rows(path,data,'SUPPORTS'))
    index = {r['support_key']:r['scene_id'] for r in supports}
    panels = defaultdict(list)
    for namespace, names in (('DATASET',('METRICS','PAIRS','Z')),('SCENARIOS',('SCENARIO_METRICS',))):
        for name in names:
            exact = data.get('contribution_tables',{}).get(namespace,{}).get(name)
            for row in binding.rows(path, data, exact or name):
                metric = row.get('metric_id')
                if not metric:
                    continue
                scenes = row.get('scene_ids') or row.get('included_scenes')
                if scenes is None and 'source_ids' in row and all(s in index for s in row['source_ids']):
                    scenes = sorted({index[s] for s in row['source_ids']})
                origin = 'SCENARIO_ESTIMATE' if name=='SCENARIO_METRICS' or row.get('depth')=='SCENARIO_40_FROM_CORE' or (
                    row.get('state')=='EXTRAPOLATED') else 'OBSERVED'
                panels[metric].append(dict(row, value_origin=origin, field_ids=scenes,
                                           field_roster_known=scenes is not None))
    fields = {(r['scene_id'], r['target']) for r in supports
              if r['depth']=='OBSERVED_CORE' and comparison.finite(r['V']) and r['V']>0}
    return dict(id=data['id'], cohort=data['cohort_id'], qc_confirmed=data['owner_acceptance'],
                generation=data['generation'], sources=data['sources'], models=data['models'],
                scenes=data['scenes'], cohorts=data['summary']['cohorts'], support_fields=fields,
                publication=(ref.get('sources') or {}).get('publication'), panels=panels)


def _raw(root, state, people, records, manual, boundary, index, tracked):
    from . import experiment_raw_inventory as raw

    values, seen, errors = defaultdict(list), set(), {}
    for ref in sorted(state.get(raw.SLOT,{}).values(),key=lambda r:r['revision'],reverse=True):
        boundary()
        projects = (set(ref['projects']) & set(people)) - seen
        if not projects:
            continue
        seen.update(projects)
        try:
            expected = comparison.root_path(root)/raw.FOLDER/(comparison.identifier(ref['id'])+'.json')
            tracked.add(expected)
            data = index.resolve((str(root),'RAW',ref['id'],ref['sha256']), (expected,), lambda:raw.load(root,ref))
            require(data['experiment_id']==state['experiment_id'],'RAW_INVENTORY_STALE',
                    'Паспорт другого эксперимента.')
            for row in data['rows']:
                pid,sid,target = (row[k] for k in ('project_id','scene_id','target'))
                if pid not in projects:
                    continue
                person = people[pid]
                require(all(row[k]==person[k] for k in ('environment','biological_unit_id')),
                        'RAW_INVENTORY_STALE','Паспорт другого животного.')
                scene = records.get(pid,{}).get(('scene',sid))
                registered = bool(row['geometry_verified'] and row['channel_verified'] and row['native_address'])
                if scene and registered:
                    native = row['native']
                    current = raw._native(scene.get('source_sha256'),scene,target)
                    registered = current==native and scene.get('id',sid)==sid
                proof = row['raw']
                # A frozen observation can still be opened if CZI/live records
                # are offline. A stale live native address never becomes READY.
                state_code = REGISTERED if registered else WAIT
                why = None if registered else 'WAIT_REGISTERED_NATIVE_RAW'
                if registered and scene is None:
                    why = 'NATIVE_ADDRESS_REGISTERED_LIVE_ORIGIN_UNVERIFIED'
                info = dict(scene_id=sid, label=scene.get('name') if scene else sid, target=target,
                            role='PROJECT', state=state_code, reason=why, raw_inventory_id=data['id'],
                            native=row['native'], native_address=row['native_address'], core_z=row['core_z'],
                            mode_id=row['mode_key'], volume_um3=proof['V_RAW_um3'], coverage=proof['f_V'],
                            value_origin='OBSERVED' if proof['V_RAW_um3'] is not None else None)
                values[pid,target].append(info)
                if (sid,target) in manual.get(pid,{}) and scene:
                    check = dict(info, role='CHECK')
                    sample = records[pid].get(('sample','current'),{})
                    declared = next((s for s in sample.get('selected',()) if s['scene_key']==sid),{})
                    if declared.get('source_sha256')!=row['source_sha256'] or declared.get('core_source_z')!=row['core_z']:
                        check.update(state=WAIT,reason='RAW_CHECK_ADDRESS_OR_Z_MISMATCH')
                    values[pid,target].append(check)
        except density.INPUT_ERRORS as error:
            for pid in projects:
                errors[pid]=issue(error,'RAW_INVENTORY_UNAVAILABLE')
                for target in TARGETS:
                    values.pop((pid,target),None)
    return values, errors


def _model_history(root, base, people, manual, boundary, index, tracked):
    from . import experiment_transfer as transfer, experiment_transfer_results as results

    values, failures = defaultdict(list), []
    for plan_path in transfer.jobs(root):
        boundary()
        job = plan_path.parent
        head = job/'HEAD.json'
        tracked.extend((plan_path,head))
        if not head.is_file():
            continue
        try:
            snapshot = transfer.sha(read(head)['id'])
            ref = job/'snapshots'/(snapshot+'.json')
            tracked.add(ref)
            report = index.resolve((str(root),'MODEL',snapshot),(plan_path,head,ref),
                                   lambda:results.read_snapshot(job,snapshot))
            require(report['plan']['experiment_id']==base['experiment_id'], 'TRANSFER_REPORT',
                    'Снимок проверки из другого эксперимента.')
        except density.INPUT_ERRORS as error:
            failures.append(issue(error,'CHECK_PREDICTIONS_UNAVAILABLE'))
            continue
        for row in report['rows']:
            pid,target = row['project_id'],row['target']
            if not (pid in people and people[pid]['environment']==report['plan']['selection']['environment']
                    and people[pid]['biological_unit_id']==row['biological_unit_id']):
                continue
            slot = report['plan']['slots'][row['slot_id']]
            source = slot['source'] or {}
            cell = results.flat(row)
            current = manual.get(pid,{}).get((row['scene_id'],target),{})
            fresh = bool(current.get('source_id') and current['source_id']==row['source_id']
                         and current.get('GT_sha256')==source.get('provenance',{}).get('GT_sha256'))
            values[pid,target].append(dict(scene_id=row['scene_id'], target=target, role='CHECK',
                label=current.get('label',row['scene_id']), report_id=report['id'], source_id=row['source_id'],
                model_id=row['model_id'], weights_sha256=row['weights_sha256'],
                GT_sha256=source.get('provenance',{}).get('GT_sha256'),
                GT_data_sha256=(source.get('data') or {}).get('sha256'), geometry=source.get('geometry'),
                level=row['level'], mode=row['mode'], check_revision=row['check_revision'],
                independence=row['independence'], check_look=row['check_look'], current_GT=fresh,
                value_origin='OBSERVED', evidence=cell))
    from .learning_evaluation_report import read as read_evaluation,dependencies
    from .remote_contracts import relative
    for registered in base['runs'].values():
        boundary()
        run=Path(registered['path']);head=run/'EVALUATION_HEAD.json';tracked.add(head)
        if not head.is_file():continue
        try:
            pointer=read(head);path=run/relative(pointer['file']);tracked.add(path)
            paths=[head,*dependencies(run,path)];tracked.extend(paths)
            report=index.resolve((str(run),'L05_CHECK',pointer['sha256']),paths,
                lambda:read_evaluation(run))
            require(report['experiment_id']==base['experiment_id'],'TRANSFER_REPORT','CHECK другого эксперимента.')
        except density.INPUT_ERRORS as error:
            failures.append(issue(error,'CHECK_PREDICTIONS_UNAVAILABLE'));continue
        for row in report['rows']:
            pid,target=row['project_id'],row['target']
            if pid not in people or people[pid]['biological_unit_id']!=row['biological_unit_id'] or people[pid]['environment']!=report['evaluation']['environment']:
                continue
            current_row=manual.get(pid,{}).get((row['scene_id'],target),{})
            source=base['sources'].get(row['source_id'],{})
            fresh=bool(current_row.get('source_id') and current_row['source_id']==row['source_id']
                       and current_row.get('GT_sha256')==source.get('provenance',{}).get('GT_sha256'))
            if row['unit_file']:
                unit=run/relative(row['unit_file']);tracked.add(unit)
            m=row['metrics'];p10=row['endpoints'].get('P10',{})
            evidence=dict(AP50=m.get('AP50'),AP75=m.get('AP75'),AP50_counts=m.get('metrics',{}).get('AP50'),
                AP75_counts=m.get('metrics',{}).get('AP75'),splits=m.get('split_candidates'),merges=m.get('merge_candidates'),
                count_error=m.get('count_error'),density={k:p10[k] for k in ('N_pred','N_GT','V_um3')} if p10.get('state')=='READY' else None,
                density_reason=p10.get('reason'),reason=row['reason'],conditions=row['conditions'],
                endpoints=row['endpoints'],qualification='DESCRIPTIVE_CHECK',variant=row['variant'])
            values[pid,target].append(dict(scene_id=row['scene_id'],target=target,role='CHECK',label=current_row.get('label',row['scene_id']),
                report_id=report['id'],source_id=row['source_id'],model_id=row['model_id'] or 'BASE-'+target,
                weights_sha256=row['weights_sha256'],GT_sha256=source.get('provenance',{}).get('GT_sha256'),
                GT_data_sha256=(source.get('data') or {}).get('sha256'),geometry=source.get('geometry'),
                level=row['level'],mode='W',check_revision=report['selection_sha256'],independence=row.get('independence'),
                check_look=row.get('check_look'),current_GT=fresh,value_origin='OBSERVED' if row['state']=='MEASURED' else None,evidence=evidence))
    return values, failures


def current(root, catalog):
    from .experiment_identity import project_revision
    from .experiment_transfer import jobs

    try:
        base, state = comparison.inspection_context(root)
    except density.INPUT_ERRORS:
        return False
    if base['experiment_id']!=catalog['experiment_id'] or list(
            comparison.revisions(base,state))!=catalog['revision']:
        return False
    for pid in catalog['people']:
        project = base['projects'][pid]
        try:
            revision = project_revision(project['directory'])
        except density.INPUT_ERRORS:
            revision = None
        if revision!=catalog['project_revisions'].get(pid):
            return False
    return set(jobs(root))==catalog['model_plans'] and all(stamp(p)==old for p,old in catalog['artifact_stamps'].items())


def read_catalog(root, *, index=None, boundary=lambda:None, progress=lambda *_:None):
    """Read index and saved values without running inference, training or D07."""
    from .experiment_identity import project_revision
    from . import experiment_p10 as p10
    from .experiment_transfer import jobs

    root = Path(root).resolve()
    index = index if index is not None else Index()
    tracked = FileRevisions()
    plans = set(jobs(root))
    base,state = comparison.inspection_context(root)
    revision = comparison.revisions(base,state)
    assigned = comparison.members(base,state)
    design = state['design']
    active = sorted((p for p in base['projects'].values() if not p['archived']),
                    key=lambda p:(p['title'],p['project_id']))
    people = {p['project_id']:participant(p,assigned[p['project_id']],design) for p in active}
    sources = density._sources(base)
    records, revisions, manual, checks, summaries, issues, reference = {}, {}, {}, {}, {}, {}, {}
    for env in {p['environment'] for p in active}:
        try:
            ref = state.get(p10.REGISTRY_KEY,{}).get(env)
            if ref:
                tracked.add(inside(comparison.root_path(root),ref['file']))
            guard = p10.active(root,base,state,env)
            if guard:
                reference[env]=dict(id=guard['id'], role='TRAIN', TRAIN_source_ids=guard['source_ids'])
        except density.INPUT_ERRORS as error:
            reference[env]=issue(error,'WAIT_COMMON_P10')

    for n, project in enumerate(active,1):
        boundary()
        pid = project['project_id']
        issues[pid]={}
        try:
            revisions[pid], records[pid] = density._records(project)
            manual[pid] = _manual(root,project,records[pid],{t:sources.get((pid,t),{}) for t in TARGETS},tracked)
        except density.INPUT_ERRORS as error:
            issues[pid][registry.MANUAL] = issue(error,'CHECK_PROJECT_UNAVAILABLE')
        if manual.get(pid):
            for t in TARGETS:
                attached = [sources[pid,t][sid] for sid,target in manual[pid]
                            if target==t and sid in sources.get((pid,t),{})]
                repeats = density._duplicate_regions(base, attached)
                for row in manual[pid].values():
                    if row.get('source_id') in repeats:
                        row.update(state=INCOMPATIBLE,reason='REPEAT_CHECK_REGION')
        refs = state['bindings'].get(pid,[])
        if refs:
            try:
                ref = refs[-1]
                address = comparison.root_path(root)/'bindings'/comparison.identifier(ref['id'])
                tracked.extend((address/'commit.json',address/'binding.json'))
                paths = _binding_paths(root,ref)
                tracked.extend(paths)
                key = (str(root),'SUMMARY',pid,ref['id'],ref['sha256'],people[pid]['observation_id'])
                summaries[pid] = index.resolve(key,paths,lambda:_binding(root,ref,people[pid]))
            except density.INPUT_ERRORS as error:
                issues[pid][registry.SAVED]=issue(error,'WAIT_SAVED_SUMMARY')
        progress(n,len(active),project['title'])
    raw, raw_errors = _raw(root,state,people,records,manual,boundary,index,tracked)
    models, model_errors = _model_history(root,base,people,manual,boundary,index,tracked)
    current,current_state = comparison.inspection_context(root)
    require(comparison.revisions(current,current_state)==revision,'COMPARISON_SOURCES_STALE',
            'Изменилась редакция эксперимента. Обновите основания.')
    for project in active:
        boundary()
        pid = project['project_id']
        if pid in revisions:
            try:
                same = project_revision(project['directory'])==revisions[pid]
            except density.INPUT_ERRORS:
                same = False
            require(same,'COMPARISON_SOURCES_STALE','Проект изменился. Обновите основания.')
    require(plans==set(jobs(root)) and tracked.unchanged(),
            'COMPARISON_SOURCES_STALE','Привязанные файлы или состав проверок изменились.')
    project_fields = {pid:sorted(s for k,s in values if k=='scene') for pid,values in records.items()}
    return dict(experiment_id=base['experiment_id'], design_id=design['id'], revision=list(revision), people=people,
                manual=manual, summaries=summaries, raw=raw, models=models, p10=reference,
                project_fields=project_fields, project_revisions=revisions,
                artifact_stamps=tracked.stamps, model_plans=plans,
                errors=issues, raw_errors=raw_errors, model_errors=model_errors, profiles=sorted(state['profiles']),
                full_publications=sorted(state['snapshots']))


def check_metadata(catalog, pid, metric, channels):
    fields = catalog['manual'].get(pid,{})
    person = catalog['people'][pid]
    result = []
    dependencies = registry.source_contract(metric)['routes'][registry.MANUAL]['dependencies']
    native = {r['scene_id']:r for r in catalog['raw'].get((pid,channels[0]),()) if r['role']=='CHECK'}
    for sid in sorted({s for s,_ in fields}):
        rows = [fields[sid,t] for t in channels]
        reason = next((r['reason'] for r in rows if r['reason']),None)
        if not reason and metric=='DENSITY' and 'id' not in catalog['p10'].get(person['environment'],{}):
            reason = 'WAIT_COMMON_P10'
        if not reason and len(rows)>1:
            keys = {(r.get('source_sha256'),identity(r.get('geometry')),identity(r.get('selectors'))) for r in rows}
            if len(keys)!=1 or not rows[0].get('source_sha256') and person['environment']=='REAL':
                reason = 'PHYSICAL_FRAME_MISMATCH'
        if not reason and 'NATIVE_RAW' in dependencies and native.get(sid,{}).get('state')!=REGISTERED:
            reason = (native.get(sid) or {}).get('reason') or 'WAIT_REGISTERED_NATIVE_RAW'
        result.append(dict(scene_id=sid,label=rows[0]['label'],role='CHECK',
                           state=INCOMPATIBLE if reason in ('PHYSICAL_FRAME_MISMATCH','REPEAT_CHECK_REGION') else
                           WAIT if reason else REGISTERED,reason=reason,inputs=rows,
                           native_RAW=native.get(sid) if 'NATIVE_RAW' in dependencies else None,
                           p10=catalog['p10'].get(person['environment']) if metric=='DENSITY' else None))
    return result


def saved_panels(summary, metric, channels):
    target = '/'.join(channels)
    return [row for row in summary['panels'].get(metric,()) if (row.get('target')==target or
            len(channels)==2 and (row.get('A'),row.get('B'))==tuple(channels))]


def _model_value(evidence, metric):
    if metric in ('AP50','AP75'):
        return evidence[metric]
    if metric == 'TP_FP_FN':
        counts = evidence['AP50_counts']
        return {k:counts[k] for k in ('TP','FP','FN') if k in counts} if counts else None
    if metric == 'PRECISION_RECALL':
        counts = evidence['AP50_counts'] or {}
        return {k:counts[k] for k in ('precision','recall') if counts.get(k) is not None} or None
    if metric == 'SPLIT_MERGE':
        return {k:evidence[k] for k in ('splits','merges') if evidence[k] is not None} or None
    if metric == 'P10_COUNT_ERROR':
        return evidence['density']
    return None


def availability(catalog, metric, channels, source, *, role='CHECK', measured=None):
    contract = registry.source_contract(metric)
    route = contract['routes'].get(source)
    require(len(channels)==(2 if contract['channels']=='ORDERED_PAIR' else 1) and
            set(channels)<=set(TARGETS) and len(set(channels))==len(channels),
            'COMPARISON_SOURCE_CHANNEL','Нужен один канал или различная упорядоченная пара.')
    measured = {a['project_id']:a for a in measured['animals']} if measured else {}
    rows = []
    for pid, person in catalog['people'].items():
        fields, panels, provenance = [], [], {}
        reason, state = None, WAIT
        if not route:
            reason,state = 'SOURCE_NOT_SUPPORTED',UNSUPPORTED
        elif source==registry.MANUAL:
            animal = measured.get(pid)
            fields = check_metadata(catalog,pid,metric,channels)
            reason = (catalog['errors'][pid].get(source) or {}).get('code')
            if metric=='DENSITY' and animal:
                fields = [{**f, 'label':f['scene_label'], 'reason':None if f['state']=='READY' else f['state']}
                          for f in animal['fields']]
                reason = (animal.get('issue') or {}).get('code')
                provenance = dict(frozen_definition=density.DEFINITION, p10_id=animal['p10_id'])
            elif metric=='DENSITY' and measured:
                fields = []
                reason = 'OUTSIDE_DECLARED_QUESTION'
            elif metric!='DENSITY' and fields:
                provenance = dict(executor=route['executor'])
        elif source in (registry.SAVED, registry.FULL):
            summary = catalog['summaries'].get(pid)
            if summary:
                provenance = {k:summary[k] for k in ('id','cohort','qc_confirmed','generation','sources','models','publication')}
                if source == registry.SAVED:
                    panels = saved_panels(summary,metric,channels)
                selected = {sid for sid in summary['scenes'] if summary['scenes'][sid]['included']}
                contributes = {sid for p in panels if p.get('value') is not None and p['field_roster_known']
                               for sid in p['field_ids']}
                for s in sorted(selected | contributes):
                    has_support = all((s,t) in summary['support_fields'] for t in channels)
                    field_state = READY if s in contributes else REGISTERED if has_support else WAIT
                    fields.append(dict(scene_id=s,label=s,role='PROJECT',state=field_state,
                                       reason='WAIT_SAVED_FIELD_SUPPORT' if field_state==WAIT else None))
                if source==registry.SAVED:
                    reason = 'SAVED_VALUES_BY_DEFINITION' if any(p.get('value') is not None for p in panels) else 'WAIT_SAVED_METRIC'
                else:
                    reason = ('WAIT_CONFIRMED_QC' if not summary['qc_confirmed'] else
                              'WAIT_FULL_PROFILE' if not catalog['profiles'] else 'VERIFY_FULL_MEASUREMENT_CONDITIONS')
            else:
                reason = (catalog['errors'][pid].get(registry.SAVED) or {}).get('code','WAIT_SAVED_SUMMARY')
        elif source==registry.RAW:
            fields = [f for f in catalog['raw'].get((pid,channels[0]),()) if f['role']==role]
            present = {f['scene_id'] for f in fields}
            wanted = (catalog['project_fields'].get(pid) or (catalog['summaries'].get(pid) or {}).get('scenes',{})) if role=='PROJECT' else {
                s for s,t in catalog['manual'].get(pid,{}) if t==channels[0]}
            fields.extend(dict(scene_id=s,label=s,role=role,state=WAIT,reason='WAIT_REGISTERED_NATIVE_RAW')
                          for s in sorted(set(wanted)-present))
            err = catalog['raw_errors'].get(pid,{})
            reason = err.get('code','WAIT_REGISTERED_NATIVE_RAW') if not fields else 'VERIFY_RAW_SUPPORT_AND_SCALE'
        elif source==registry.MODEL:
            models = catalog['models'].get((pid,channels[0]),())
            for f in models:
                evidence = f['evidence']
                value = _model_value(evidence,metric)
                ok = f['independence']=='ELIGIBLE' and f['current_GT'] and value is not None
                reason_model = (evidence['reason'] or ('CHECK_GT_NOT_CURRENT' if not f['current_GT'] else
                                'WAIT_P16_FOR_PREDICTION' if metric in registry.TECHNICAL else 'WAIT_CHECK_VALUE'))
                fields.append(dict(f,state=READY if ok else WAIT,reason=None if ok else reason_model,value=value))
            reason = None if models else 'WAIT_VERIFIED_CHECK_PREDICTIONS'
            if not models and catalog['model_errors']:
                reason = catalog['model_errors'][0]['code']
            present = {f['scene_id'] for f in fields}
            fields.extend(dict(scene_id=s,label=s,role='CHECK',state=WAIT,reason='WAIT_VERIFIED_CHECK_PREDICTIONS')
                          for s,t in sorted(catalog['manual'].get(pid,{})) if t==channels[0] and s not in present)
        expected = {f['scene_id'] for f in fields}
        available = {f['scene_id'] for f in fields if f['state'] in (REGISTERED,READY)}
        numeric = {f['scene_id'] for f in fields if f['state']==READY}
        if route:
            if available and available!=expected:
                state = PARTIAL
            elif source==registry.MANUAL and (numeric or (pid in measured and expected)):
                state = measured[pid]['state'].replace('UNAVAILABLE',WAIT)
            elif source==registry.SAVED and reason=='SAVED_VALUES_BY_DEFINITION':
                state = READY
            elif source==registry.MODEL and numeric:
                state = READY
            elif available and source==registry.MANUAL and metric!='DENSITY':
                state = DEFERRED
                reason = reason or 'WAIT_CHECK_MEASUREMENT'
            elif available and (source in (registry.MANUAL,registry.RAW) or reason=='VERIFY_FULL_MEASUREMENT_CONDITIONS'):
                state = REGISTERED
            elif not available and any(f['state']==INCOMPATIBLE for f in fields):
                state = INCOMPATIBLE
            first = next((f.get('reason') for f in fields if f.get('reason')),None)
            reason = reason or first
        rows.append(dict(person=person, source=source, purpose=route['purpose'] if route else None,
                         metric=metric, channels=list(channels), fields=fields, panels=panels,
                         state=state, reason=reason, provenance=provenance,
                         coverage=dict(expected=sorted(expected), available=sorted(available), numeric=sorted(numeric)),
                         admitted=bool(route and source==registry.MANUAL and metric=='DENSITY'
                                       and pid in measured and measured[pid]['state']=='READY')))
    return rows
