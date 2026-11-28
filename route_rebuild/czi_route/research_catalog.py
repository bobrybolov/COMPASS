"""Metadata admission for P19. No images, GT arrays or model tensors are read."""
from __future__ import annotations

import copy
import re
from .core import TARGETS, RouteError, identity
from .experiment_metrics import cells

SCHEMA = 'czi-route.research-availability/1'
MODES = ('REGISTERED_UNKNOWN', 'SYN_COMPLETE', 'SYN_MISSING_CHECK', 'SYN_ALIAS',
         'SYN_GLOBAL_CHECK', 'SYN_REFERENCE_LEAK')
FIT_FIELDS = ('gradient_project_ids', 'inner_validation_project_ids',
              'policy_development_project_ids', 'preparation_reference_fitting_project_ids')


def make_catalog(experiment, mode='REGISTERED_UNKNOWN'):
    if mode not in MODES or (mode.startswith('SYN_') and experiment['experiment']['scope'] != 'SYNTHETIC_DEMONSTRATION'):
        raise RouteError('RESEARCH_SCOPE', 'SYN-доступность допускается только для виртуального P12-примера.')
    synthetic = mode.startswith('SYN_')
    rows = []
    for index, source in enumerate(experiment['registry']['rows']):
        row = {k: source[k] for k in ('design_cell_id', 'project_id', 'biological_unit_id')}
        row.update(targets={}, test_use_history='SYN_UNUSED' if synthetic else 'UNKNOWN')
        for ti, target in enumerate(TARGETS):
            roles = {}
            for role in ('TRAIN', 'CHECK'):
                roles[role] = None
                if synthetic:
                    roles[role] = []
                    for si in range(1 + index % 3 if role == 'TRAIN' else 1):
                        sid = 'SYN-SOURCE-' + identity([source['design_cell_id'], role, si])
                        roles[role].append(dict(source_id=sid, aliases=[], role=role,
                            owner_project_id=source['project_id'],
                            GT_release_id='SYN-METADATA-GT-'+identity([sid, target]),
                            GT_state='SYNTHETIC_METADATA_ONLY',
                            tile_counts={o: 1+(index+si+ti+j) % 7 for j, o in enumerate(('YX', 'ZX', 'ZY'))},
                            valid_tiles_only=True))
            row['targets'][target] = roles
        rows.append(row)
    if mode == 'SYN_MISSING_CHECK':
        rows[-1]['targets']['DAPI_nucleus']['CHECK'] = []
    if mode == 'SYN_ALIAS':
        # Whole-volume alias in a different channel: no target-only loophole.
        rows[0]['targets']['488_soma']['TRAIN'][0]['aliases'].append(
            rows[-1]['targets']['DAPI_nucleus']['CHECK'][0]['source_id'])
    if mode == 'SYN_GLOBAL_CHECK':
        rows[0]['targets']['488_soma']['TRAIN'][0]['aliases'].append(
            rows[0]['targets']['DAPI_nucleus']['CHECK'][0]['source_id'])
    return dict(schema=SCHEMA, experiment_release_id=experiment['id'],
                experiment_source_fingerprint=experiment['source_fingerprint'],
                mode=mode, data_origin='SYNTHETIC_PLANNING_METADATA' if synthetic else 'REGISTERED_METADATA_ONLY',
                rows=rows, model_registrations=[], upstream_pretraining_overlap='UNKNOWN',
                reference_fitting_project_ids=[rows[-1]['project_id']] if mode == 'SYN_REFERENCE_LEAK' else None,
                actual_reference_state='NOT_FITTED_BY_THIS_MODULE')


def validate_catalog_legacy(catalog, experiment):
    try:
        if (catalog['schema'] != SCHEMA or catalog['experiment_release_id'] != experiment['id']
                or catalog['experiment_source_fingerprint'] != experiment['source_fingerprint']):
            raise ValueError('experiment binding')
        mode = catalog['mode']
        if mode not in MODES + ('IMPORTED_METADATA',):
            raise ValueError('mode')
        synthetic = mode.startswith('SYN_')
        if synthetic != (catalog['data_origin'] == 'SYNTHETIC_PLANNING_METADATA'):
            raise ValueError('origin')
        if synthetic and experiment['experiment']['scope'] != 'SYNTHETIC_DEMONSTRATION':
            raise ValueError('SYN requires SYN P12')
        expected = {r['design_cell_id']: r for r in experiment['registry']['rows']}
        rows = catalog['rows']
        if len(rows) != 8 or {r['design_cell_id'] for r in rows} != set(expected):
            raise ValueError('eight expected cells')
        total = 0
        for row in rows:
            original = expected[row['design_cell_id']]
            if any(row[k] != original[k] for k in ('project_id', 'biological_unit_id')):
                raise ValueError('project identity')
            if row['test_use_history'] not in ('UNKNOWN', 'SEALED_UNUSED', 'REUSED_DEVELOPMENT_TEST', 'SYN_UNUSED'):
                raise ValueError('test history')
            if set(row['targets']) != set(TARGETS):
                raise ValueError('targets')
            for target in TARGETS:
                roles = row['targets'][target]
                if set(roles) != {'TRAIN', 'CHECK'}:
                    raise ValueError('roles')
                for role, sources in roles.items():
                    if sources is None:
                        continue
                    if not isinstance(sources, list) or len(sources) > 1000:
                        raise ValueError('source list')
                    ids = []
                    for s in sources:
                        total += 1
                        if s['role'] != role or s['owner_project_id'] != row['project_id']:
                            raise ValueError('role/owner')
                        if not isinstance(s['source_id'], str) or not s['source_id']:
                            raise ValueError('source id')
                        ids.append(s['source_id'])
                        if not isinstance(s['aliases'], list) or any(not isinstance(v, str) or not v for v in s['aliases']):
                            raise ValueError('aliases')
                        if s['GT_state'] not in ('SYNTHETIC_METADATA_ONLY', 'DECLARED_NOT_VERIFIED', 'UNAVAILABLE'):
                            raise ValueError('GT state')
                        if not synthetic and s['GT_state'] == 'SYNTHETIC_METADATA_ONLY':
                            raise ValueError('SYN GT in real registry')
                        if s['GT_release_id'] is not None and not isinstance(s['GT_release_id'], str):
                            raise ValueError('GT identity')
                        pools = s['tile_counts']
                        if pools is not None and (set(pools) != {'YX', 'ZX', 'ZY'} or
                                any(type(n) is not int or not 1 <= n <= 2**31-1 for n in pools.values())):
                            raise ValueError('orientation tile counts')
                        if type(s['valid_tiles_only']) is not bool:
                            raise ValueError('support declaration')
                    if len(ids) != len(set(ids)):
                        raise ValueError('repeated source within role')
        if total > 10000:
            raise ValueError('catalog budget')
        refs = catalog['reference_fitting_project_ids']
        if refs is not None and (not isinstance(refs, list) or any(not isinstance(v, str) or not v for v in refs)):
            raise ValueError('reference provenance')
        models = catalog['model_registrations']
        if not isinstance(models, list) or len(models) > 100:
            raise ValueError('models')
        hashes = set()
        required = ('model_id', 'checkpoint_hash', 'channel', 'role', 'base_hash',
                    *FIT_FIELDS[:3], 'source_alias_closure_hash', 'TRAIN_GT_release_ids',
                    'CHECK_exclusion_hash', 'preparation_reference_fitting_project_ids',
                    'prior_test_use_history', 'training_recipe_hash', 'inference_profile_hash', 'freeze_timestamp')
        for model in models:
            if not set(required).issubset(model):
                raise ValueError('incomplete provenance template')
            if model['role'] not in ('EXISTING_LOCAL_MODEL', 'COMMON_C_PRODUCT', 'OUTER_LOPO',
                                     'OUTER_LOTO', 'OUTER_LOEO', 'BASE_PREPARED'):
                raise ValueError('model role')
            for field in ('base_hash', 'source_alias_closure_hash', 'CHECK_exclusion_hash', 'training_recipe_hash', 'inference_profile_hash'):
                value = model[field]
                if value is not None and (not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value)):
                    raise ValueError('model hash')
            history = model['prior_test_use_history']
            if history is not None and (not isinstance(history, dict) or any(
                    not isinstance(k, str) or v not in ('UNKNOWN', 'SEALED_UNUSED', 'REUSED_DEVELOPMENT_TEST')
                    for k,v in history.items())):
                raise ValueError('test history')
            if model['channel'] not in TARGETS or not isinstance(model['model_id'], str):
                raise ValueError('model identity')
            h = model['checkpoint_hash']
            if h is not None:
                if not isinstance(h, str) or not re.fullmatch('[a-f0-9]{64}', h) or (h, model['channel']) in hashes:
                    raise ValueError('duplicate/invalid checkpoint')
                hashes.add((h, model['channel']))
            for field in (*FIT_FIELDS, 'TRAIN_GT_release_ids'):
                value = model.get(field)
                if value is not None and (not isinstance(value, list) or any(not isinstance(x, str) for x in value)):
                    raise ValueError('model fit lineage')
        # Reject NaN/Inf and non-JSON values everywhere, including unused metadata.
        identity(catalog)
        return copy.deepcopy(catalog)
    except (ValueError, KeyError, TypeError) as error:
        raise RouteError('RESEARCH_CATALOG', 'Реестр доступности не прошёл проверку.', detail=str(error)) from error


def classify_model_legacy(model, project_id):
    """Declared local lineage only; never an accuracy or loaded-weight receipt."""
    if project_id is None or not model.get('checkpoint_hash'):
        return 'UNKNOWN_OR_CONTAMINATED'
    for name in ('gradient_project_ids', 'inner_validation_project_ids', 'policy_development_project_ids'):
        if project_id in (model.get(name) or []):
            return 'DECLARED_SEEN_LOCAL'
    if project_id in (model.get('preparation_reference_fitting_project_ids') or []):
        return 'DECLARED_REFERENCE_CONTAMINATED'
    history = model.get('prior_test_use_history')
    if isinstance(history, dict) and history.get(project_id) == 'REUSED_DEVELOPMENT_TEST':
        return 'REUSED_DEVELOPMENT_TEST'
    if (any(model.get(k) is None for k in FIT_FIELDS) or not model.get('source_alias_closure_hash')
            or not isinstance(history, dict) or history.get(project_id) != 'SEALED_UNUSED'):
        return 'UNKNOWN_OR_CONTAMINATED'
    return 'DECLARED_UNSEEN_LOCAL'


def validate_catalog(catalog, experiment):
    """Current admission. The permissive reader is reserved for V1 artifacts."""
    from .research_checks import validate_catalog_v2
    return validate_catalog_v2(catalog, experiment)


def classify_model(model, project_id):
    from .research_checks import classify_model_v2
    return classify_model_v2(model, project_id)
