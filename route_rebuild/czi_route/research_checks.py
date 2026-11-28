"""P19 v2 metadata admission and complete-source score; no arrays or ML jobs.

The v1 derivation remains available solely to read immutable historical plans.
These checks never grant scientific qualification to declarations or SYN data.
"""
from __future__ import annotations

import copy
import math
from datetime import datetime
from .core import RouteError, identity
from .research_catalog import validate_catalog_legacy, classify_model_legacy
from .generalization_plan import derive_legacy, project_tokens
from .generalization_report import REASONS

PROFILE = 'P19_CHECKED_PLANNING_V2'
REASONS_V2 = dict(REASONS, **{
    'TRAIN_GT_UNAVAILABLE': 'GT одного из TRAIN-источников явно недоступна',
    'TRAIN_GT_ID_UNKNOWN': 'У TRAIN-источника не указана версия GT',
    'CHECK_GT_UNAVAILABLE': 'GT одного из CHECK-источников явно недоступна',
    'CHECK_GT_ID_UNKNOWN': 'У CHECK-источника не указана версия GT',
    'INNER_GROUP_ALIAS_LEAK': 'Один источник или его алиас попал в обе внутренние группы',
    'CATALOG_ORIGIN_UNKNOWN': 'Происхождение сведений о данных неизвестно',
    'SYN_HISTORY_IN_REAL_CATALOG': 'SYN-история не подтверждает использование реального CHECK',
})


def reason_text(reasons):
    return '; '.join(REASONS_V2.get(v, v) for v in reasons)


def validate_catalog_v2(catalog, experiment):
    value = validate_catalog_legacy(catalog, experiment)
    try:
        if value['data_origin'] not in ('SYNTHETIC_PLANNING_METADATA', 'REGISTERED_METADATA_ONLY'):
            raise ValueError('catalog origin')
        synthetic = value['data_origin'] == 'SYNTHETIC_PLANNING_METADATA'
        aliases = 0
        for row in value['rows']:
            if not synthetic and row['test_use_history'] == 'SYN_UNUSED':
                raise ValueError('synthetic history in real metadata')
            for roles in row['targets'].values():
                for sources in roles.values():
                    for source in sources or []:
                        aliases += len(source['aliases'])
                        ids = [source['source_id'], *source['aliases']]
                        if any(len(v) > 512 for v in ids) or len(source['aliases']) > 1000:
                            raise ValueError('source/alias budget')
                        gt = source['GT_release_id']
                        if gt is not None and (not gt or len(gt) > 512):
                            raise ValueError('GT identity')
        if aliases > 100000:
            raise ValueError('alias budget')
        names = [(m['model_id'], m['channel']) for m in value['model_registrations']]
        if len(names) != len(set(names)) or any(not name for name, _ in names):
            raise ValueError('model identity')
        return value
    except (KeyError, ValueError, TypeError) as error:
        raise RouteError('RESEARCH_CATALOG', 'Реестр доступности не прошёл проверку V2.', detail=str(error)) from error


def alias_roots(catalog):
    """Deterministic iterative closure, including aliases in every channel."""
    parent = {}
    def root(token):
        parent.setdefault(token, token)
        trail = []
        while parent[token] != token:
            trail.append(token)
            token = parent[token]
        for key in trail:
            parent[key] = token
        return token
    for row in catalog['rows']:
        for roles in row['targets'].values():
            for sources in roles.values():
                for source in sources or []:
                    root(source['source_id'])
                    for alias in source['aliases']:
                        a, b = sorted((root(source['source_id']), root(alias)))
                        parent[b] = a
    return {token: root(token) for token in list(parent)}


def classify_model_v2(model, project_id):
    state = classify_model_legacy(model, project_id)
    if state != 'DECLARED_UNSEEN_LOCAL':
        return state
    required = ('base_hash', 'CHECK_exclusion_hash', 'TRAIN_GT_release_ids',
                'training_recipe_hash', 'inference_profile_hash', 'freeze_timestamp')
    if any(model.get(k) is None for k in required):
        return 'UNKNOWN_OR_CONTAMINATED'
    try:
        stamp = datetime.fromisoformat(model['freeze_timestamp'].replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return 'UNKNOWN_OR_CONTAMINATED'
    except (ValueError, TypeError, AttributeError):
        return 'UNKNOWN_OR_CONTAMINATED'
    return state


def derive_checked(catalog, seed):
    roots = alias_roots(catalog)
    # Keep the legacy membership/weight algebra, with shallow canonical stars so
    # long valid alias chains cannot overflow its historical recursive resolver.
    normalized = copy.deepcopy(catalog)
    for row in normalized['rows']:
        for roles in row['targets'].values():
            for sources in roles.values():
                for source in sources or []:
                    canonical = roots[source['source_id']]
                    source['aliases'] = [canonical] if canonical != source['source_id'] else []
    value = derive_legacy(normalized, seed)
    by_cell = {r['design_cell_id']: r for r in catalog['rows']}
    closure_hash = identity(sorted(roots.items()))
    for cell in value['cells']:
        reasons = cell['reasons']
        a, b = cell['inner_groups']
        def tokens(keys):
            return {roots[t] for key in keys for t in project_tokens(by_cell[key], 'TRAIN')}
        shared = sorted(tokens(a) & tokens(b))
        if shared:
            reasons.append('INNER_GROUP_ALIAS_LEAK')
        cell['leakage_audit'].update(inner_group_alias_tokens=shared, source_alias_closure_hash=closure_hash)
        bad_train = False
        for role, keys in (('TRAIN', cell['train_cells']), ('CHECK', cell['excluded_cells'])):
            support = dict(registered_sources=0, usable_declared_sources=0, unavailable_sources=0,
                           GT_identity_unknown_sources=0, source_lists_unknown=False)
            for key in keys:
                sources = by_cell[key]['targets'][cell['target']][role]
                if sources is None:
                    support['source_lists_unknown'] = True
                for source in sources or []:
                    support['registered_sources'] += 1
                    unavailable = source['GT_state'] == 'UNAVAILABLE'
                    unknown = not source['GT_release_id']
                    support['unavailable_sources'] += int(unavailable)
                    support['GT_identity_unknown_sources'] += int(unknown)
                    support['usable_declared_sources'] += int(not unavailable and not unknown)
                    for condition, suffix in ((unavailable, 'UNAVAILABLE'), (unknown, 'ID_UNKNOWN')):
                        reason = role+'_GT_'+suffix
                        if condition and reason not in reasons:
                            reasons.append(reason)
                    if (unavailable or unknown) and role == 'TRAIN':
                        bad_train = True
                    if (unavailable or unknown) and role == 'CHECK' and 'NO_CHECK_GT' not in reasons:
                        reasons.append('NO_CHECK_GT')
            cell[role+'_GT_support'] = support
        if catalog['data_origin'] not in ('SYNTHETIC_PLANNING_METADATA', 'REGISTERED_METADATA_ONLY'):
            reasons.append('CATALOG_ORIGIN_UNKNOWN')
        if catalog['data_origin'] != 'SYNTHETIC_PLANNING_METADATA' and any(
                by_cell[key]['test_use_history'] == 'SYN_UNUSED' for key in cell['excluded_cells']):
            reasons.append('SYN_HISTORY_IN_REAL_CATALOG')
        if bad_train:
            cell['M'] = None
            for phase in cell['phases']:
                phase.update(M=None, pool_weights=None)
        cell['metadata_status'] = 'BLOCKED' if reasons else 'SYN_PLAN_CHECKED'
    models = {(m['model_id'], m['channel'], m['checkpoint_hash']): m for m in catalog['model_registrations']}
    for row in value['transfer_matrix']:
        model = models[(row['model_id'], row['target'], row['checkpoint_hash'])]
        row['novelty_class'] = classify_model_v2(model, row['test_project_id'])
    value['coverage']['SYN_metadata_supported_cells'] = sum(c['metadata_status']=='SYN_PLAN_CHECKED' for c in value['cells'])
    value['coverage']['blocked_metadata_cells'] = sum(c['metadata_status']=='BLOCKED' for c in value['cells'])
    return value


def complete_project_score(projects, observations, *, expected_sources=None):
    """Pooled source counts -> equal-project score, only with complete manifests.

This is count algebra, not a P14 matcher or proof that predictions/GT are valid.
An omitted source manifest or unfinished source cannot become a plateau score.
"""
    if len(projects) != len(set(projects)) or set(observations) - set(projects):
        raise RouteError('RESEARCH_SCORE_COHORT', 'Посторонний или повторный проект внутренней оценки.')
    if expected_sources is not None and set(expected_sources) != set(projects):
        raise RouteError('RESEARCH_SCORE_MANIFEST', 'Манифест должен перечислять все validation-проекты.')
    values, details = [], []
    for pid in projects:
        rows = observations.get(pid, [])
        if not isinstance(rows, list):
            raise RouteError('RESEARCH_SCORE_COUNTS', 'Нужен список результатов по источникам.')
        expected = None if expected_sources is None else expected_sources[pid]
        if expected is not None and (not isinstance(expected, list) or any(not isinstance(s, str) or not s for s in expected)
                                     or len(expected) != len(set(expected))):
            raise RouteError('RESEARCH_SCORE_MANIFEST', 'Повторный или неверный validation-источник.')
        ids, complete = [], True
        for row in rows:
            if expected is None:
                # A historical count-only call has no coverage proof.
                if any(type(row.get(k)) is not int or row[k] < 0 for k in ('TP','FP','FN')):
                    raise RouteError('RESEARCH_SCORE_COUNTS', 'Требуются целые неотрицательные TP/FP/FN.')
                continue
            if set(row) != {'source_id','status','TP','FP','FN'} or not isinstance(row['source_id'], str):
                raise RouteError('RESEARCH_SCORE_COUNTS', 'Требуются source_id,status,TP,FP,FN каждого источника.')
            ids.append(row['source_id'])
            if row['status'] != 'COMPLETE':
                complete = False
            for k in ('TP','FP','FN'):
                n = row[k]
                if n is None and row['status'] != 'COMPLETE':
                    continue
                if type(n) is not int or n < 0:
                    raise RouteError('RESEARCH_SCORE_COUNTS', 'Требуются целые неотрицательные TP/FP/FN.')
        if len(ids) != len(set(ids)) or expected is not None and set(ids)-set(expected):
            raise RouteError('RESEARCH_SCORE_SOURCE', 'Посторонний или повторный validation-источник.')
        counts, score = None, None
        reason = ('EXPECTED_SOURCE_MANIFEST_UNKNOWN' if expected is None else
                  'NO_REGISTERED_VALIDATION_SOURCES' if not expected else
                  'VALIDATION_SOURCE_MISSING' if set(ids) != set(expected) else
                  'VALIDATION_SOURCE_NOT_COMPLETE' if not complete else None)
        if reason is None:
            counts = {k: sum(row[k] for row in rows) for k in ('TP','FP','FN')}
            denominator = sum(counts.values())
            if denominator:
                score = counts['TP']/denominator
                values.append(score)
            else:
                reason = 'UNDEFINED_EMPTY_GT_AND_PREDICTIONS'
        details.append(dict(project_id=pid, AP50=score, counts=counts, reason=reason,
                            expected_sources=None if expected is None else len(expected), observed_sources=len(rows)))
    return dict(value=math.fsum(values)/len(projects) if projects and len(values)==len(projects) else None,
                expected_projects=len(projects), numeric_projects=len(values), projects=details,
                recipe_version='P19_INNER_SCORE_V2')
