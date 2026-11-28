"""D06 numerical offers. Available is separate from bound; no latest auto-upgrade.

The existing Dataset/scenario kernels own numerical semantics. This adapter
validates their exact closure and publishes only an addressed candidate.
"""
from pathlib import Path

from . import experiment_comparison as E, experiment_analysis_binding as B
from .analysis_contracts import (read, require, sealed, verify_sealed, identity,
                                 file_binding, check_binding, TARGETS)

SCHEMA = 'compass.experiment-analysis-offer/1'
WORKSPACE = 'compass.project-analysis-workspace/1'
POLICY = dict(cohort='QC_SELECTED', domain='CORE', filter='ALL_IDS',
              depth='OBSERVED_CORE', count_rule='N_anchor', scenario_id=None)


def context(root, project_id):
    base = E.M.read(root)
    project_id = E.M.canonical(base, project_id)
    state = E.read_registry(root, base)
    member = E.members(base, state).get(project_id)
    require(member and not member['archived'], 'ANALYSIS_PROJECT', 'Выберите активный проект.')
    return base, state, member


def policy(value=None):
    from .analysis_dataset_math import COHORTS, DOMAINS, FILTERS, DEPTHS, COUNTS
    value = dict(POLICY if value is None else value)
    require(set(value) == set(POLICY), 'ANALYSIS_POLICY', 'Нужен полный рецепт выбранных показателей.')
    for key, allowed in [('cohort', COHORTS), ('domain', DOMAINS), ('filter', FILTERS),
                         ('depth', DEPTHS), ('count_rule', COUNTS)]:
        require(value[key] in allowed, 'ANALYSIS_POLICY', 'Неизвестная ось рецепта.', axis=key)
    return value


def _selection(d, snap, sc_dir, sc, chosen):
    if chosen['scenario_id'] is not None:
        require(sc, 'ANALYSIS_POLICY', 'Для выбранного сценария нет численного приложения.')
        recipes = {r['scenario_id']: r for r in B.S.rows(sc_dir, sc, 'SCENARIO_RECIPES')}
        item = recipes.get(chosen['scenario_id'])
        require(item, 'ANALYSIS_POLICY', 'Выбранный сценарий отсутствует.')
        r=item['recipe']
        objects=('WITHOUT_BAD_OR_CENSORED' if r['p16']=='DROP_P16_BAD' and r['censor']=='DROP_CONFIRMED_CENSORED'
                 else 'WITHOUT_BAD' if r['p16']=='DROP_P16_BAD' and r['censor']=='KEEP'
                 else 'ALL_IDS' if r['p16']=='ALL_IDS' and r['censor']=='KEEP' else None)
        require(all(r.get(k) == chosen[k] for k in ('cohort', 'domain', 'depth', 'count_rule'))
                and objects == chosen['filter'],
                'ANALYSIS_POLICY', 'Оси выбранного сценария не совпадают с рецептом.')
    else:
        # Availability includes unknown states; do not replace missing by zero.
        selected = [r for r in B.D.rows(d, snap, 'METRICS')
                    if all(r.get(k) == chosen[k] for k in ('cohort', 'domain', 'filter', 'depth', 'count_rule'))]
        require(selected, 'ANALYSIS_POLICY', 'В сводке нет строк выбранного рецепта.')
    return chosen


def inspect(dataset, *, scenarios=None, publication=None, selection=None):
    """Fresh full validation; never infer numeric readiness from PDF presence."""
    chosen = policy(selection)
    with B.source_paths(dataset, scenarios, publication) as inputs:
        d, snap, sc_dir, sc, refs = B.verified(*inputs)
        confirmed = snap.get('confirmed_QC')
        require(confirmed and confirmed.get('queue_id') and confirmed.get('evidence_sha256'),
                'WAIT_QC_REVIEW', 'Нужен численный снимок после подтверждения очереди AF488.')
        require(snap['environment'] == 'SYNTHETIC' or snap['owner_acceptance'] is True,
                'WAIT_QC_REVIEW', 'Реальный состав должен подтвердить пользователь.')
        scenes = list(B.D.rows(d, snap, 'SCENES'))
        provenance = list(B.D.rows(d, snap, 'MODEL_PROVENANCE'))
        roster = {r['scene_id'] for r in scenes}
        require(len(roster) == len(scenes) == snap['summary']['scenes']
                and len(provenance) == snap['summary']['units'] == 3*len(scenes)
                and {(r['scene_id'], r['target']) for r in provenance} == {(s,t) for s in roster for t in TARGETS}
                and all(r['project_id'] == snap['project_id'] for r in provenance),
                'ANALYSIS_NUMERIC_ROSTER', 'Численный снимок потерял исходный состав или содержит чужие строки.')
        queue_path = d/'review-queue.json'
        require(queue_path.is_file(), 'WAIT_QC_REVIEW', 'В численном замыкании нет подтверждённой очереди.')
        queue = verify_sealed(read(queue_path), 'compass.analysis-af488-review-queue/1')
        require(queue['id'] == confirmed['queue_id'] and set(queue['roster']) == roster and not queue['blocked'],
                'ANALYSIS_QC_BINDING', 'Очередь, состав и численный снимок не совпадают.')
        require(confirmed['plan_id']==queue['plan_id']==snap['source_plan_id']
                and confirmed['roster_sha256']==identity(sorted(roster))
                and confirmed['evidence_sha256']==identity([queue['evidence_ids'][s] for s in sorted(roster)])
                and confirmed['queue_profile_id']==verify_sealed(queue['profile'])['id'],
                'ANALYSIS_QC_BINDING','Не совпали исходный план, доказательства или профиль подтверждения QC.')
        records={r['scene_id']:r for r in scenes}
        require(all(records[s].get('reviewed') and records[s]['decision']!='REVIEW' for s in queue['required'])
                and all(r['included']==(r['decision']!='EXCLUDE') for r in scenes),
                'WAIT_QC_REVIEW','Численная сводка не содержит решений по всей обязательной очереди.')
        _selection(d, snap, sc_dir, sc, chosen)
        metrics = list(B.D.rows(d, snap, 'METRICS'))
        return dict(project_id=snap['project_id'], generation=snap['generation_id'], cohort_id=snap['cohort_id'],
                    environment=snap['environment'], numerical_id=snap['id'], refs=B.numeric_refs(refs),
                    selection=chosen, confirmed_QC=confirmed, owner_acceptance=snap['owner_acceptance'],
                    coverage=dict(expected_scenes=len(scenes), included=sum(r['included'] for r in scenes),
                                  excluded=sum(not r['included'] for r in scenes), units=len(provenance),
                                  **{k:snap['summary'][k] for k in ('verified_units','missing_units')
                                     if k in snap['summary']},
                                  metrics=len(metrics), metric_states={s:sum(r.get('state')==s for r in metrics)
                                                                         for s in sorted({r.get('state','UNKNOWN') for r in metrics})}),
                    models=B._model_summary(provenance), scientific_qualification=False)


def offer_analysis(root, project_id, dataset, *, expected, scenarios=None, publication=None, selection=None):
    base, state, member = context(root, project_id)
    pid = member['project_id']
    require(tuple(expected) == E.revisions(base, state), 'COMPARISON_STALE', 'Обновите эксперимент перед передачей.')
    result = inspect(dataset, scenarios=scenarios, publication=publication, selection=selection)
    source_pid = E.M.canonical(base, result['project_id'])
    # A documentary alias alone is not permission to attach a foreign numerical roster.
    alias = None
    if source_pid != pid:
        ref = state['aliases'].get(result['project_id'])
        require(ref, 'PROJECT_ID_RECONCILIATION_REQUIRED', 'Сначала согласуйте UUID исходной сводки.')
        alias = E.load(root, ref, B.ALIAS)
        require(alias['registered_project_id'] == pid and alias['biological_unit_id'] == member['biological_unit_id'],
                'ANALYSIS_PROJECT', 'Предложена сводка другого образца.')
    require(result['environment'] == member['environment'], 'COMPARISON_ENVIRONMENT', 'Различаются REAL и SYN.')
    numeric = {k:v for k,v in result['refs'].items() if k != 'publication'}
    # Publication/locator/labels are presentation, never part of numerical identity.
    value = sealed(dict(schema=SCHEMA, project_id=pid, source_project_id=result['project_id'],
                        observation_id=member['observation_id'], biological_unit_id=member['biological_unit_id'],
                        generation=result['generation'], cohort_id=result['cohort_id'], numeric=numeric,
                        selection=result['selection'], coverage=result['coverage'], models=result['models'],
                        confirmed_QC=result['confirmed_QC'], owner_acceptance=result['owner_acceptance'],
                        environment=result['environment'], alias_id=(alias or {}).get('id'),
                        state='ANALYSIS_AVAILABLE', automatic_binding=False, scientific_qualification=False))
    locators = dict(dataset=str(Path(dataset).resolve()), scenarios=str(Path(scenarios).resolve()) if scenarios else None,
                    publication=str(Path(publication).resolve()) if publication else None)
    def action(_, draft):
        ref = E.store(root, 'analysis-offers', value)
        history = draft.setdefault('analysis_offers', {}).setdefault(pid, [])
        found = next((r for r in history if r['id'] == value['id']), None)
        if found is None:
            found = dict(ref, locators=[], presentations=[])
            history.append(found)
        if locators not in found['locators']:found['locators'].append(locators)
        presentation = result['refs'].get('publication')
        if presentation and presentation not in found['presentations']:found['presentations'].append(presentation)
    new = E.update(root, expected, action)
    return value, new


def open_offer(root, ref):
    value = E.load(root, ref, SCHEMA)
    base, state, member = context(root, value['project_id'])
    require(value['project_id'] == member['project_id'] and value['observation_id'] == member['observation_id']
            and value['biological_unit_id'] == member['biological_unit_id'],
            'ANALYSIS_OBSERVATION_CHANGED', 'Наблюдение или биологический ID изменены; нужно новое предложение.')
    return value


def preview_binding(root, ref, *, locator=None):
    value = open_offer(root, ref)
    locators = [locator] if locator else list(reversed(ref['locators']))
    current = None
    for address in locators:
        try:
            current = inspect(**address, selection=value['selection'])
            break
        except (OSError, B.D.RouteError):
            if locator:raise
    require(current, 'WAIT_VALID_SNAPSHOT', 'Численное замыкание недоступно. Укажите его новое расположение.')
    numeric = {k:v for k,v in current['refs'].items() if k != 'publication'}
    require(numeric == value['numeric'] and current['project_id'] == value['source_project_id']
            and current['generation'] == value['generation'] and current['cohort_id'] == value['cohort_id'],
            'ANALYSIS_OFFER_CHANGED', 'Изменились numerical commit, generation или состав QC.')
    base, state, member = context(root, value['project_id'])
    history = state['bindings'].get(value['project_id'], [])
    old = history[-1] if history else None
    closed = B.open_binding(root, old)[1] if old else None
    already = next((r for r in history if r['numeric_id'] == value['numeric']['dataset']['id']
                    and r.get('analysis_selection', value['selection']) == value['selection']
                    and r.get('analysis_offer_id') == value['id']), None)
    difference = dict(previous_binding=(old or {}).get('id'),
        cohort=[(closed or {}).get('cohort_id'), value['cohort_id']],
        generation=[(closed or {}).get('generation'), value['generation']],
        scenes=[len((closed or {}).get('scenes', {})), value['coverage']['expected_scenes']],
        models=[(closed or {}).get('models'), value['models']],
        endpoint_eligibility='PER_ENDPOINT_D07; unknown states preserved')
    return dict(offer_id=value['id'], project_id=value['project_id'], observation_id=value['observation_id'],
                expected=E.revisions(base, state), sources=current['refs'], locator=address,
                selection=value['selection'], coverage=value['coverage'], difference=difference,
                state='BOUND' if already else 'READY_TO_BIND', binding_id=(already or {}).get('id'))


def bind_analysis(root, ref, reviewed):
    fresh = preview_binding(root, ref, locator=reviewed['locator'])
    require(fresh == reviewed, 'COMPARISON_STALE', 'Предпросмотр изменился; проверьте разницу ещё раз.')
    if fresh['state'] == 'BOUND':
        return fresh['binding_id'], E.read_registry(root)
    value = open_offer(root, ref)
    result, state = B.bind(root, value['project_id'], **fresh['locator'], expected=fresh['expected'],
                           reviewed_sources=fresh['sources'], analysis_offer=value)
    return result['id'], state
