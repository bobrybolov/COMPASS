"""Pure P19 design and group arithmetic. Never schedules or fits a model."""
from __future__ import annotations

from fractions import Fraction
from .core import TARGETS, RouteError, identity
from .experiment_metrics import cells
from .research_catalog import classify_model_legacy

ORIENTATIONS = ('YX', 'ZX', 'ZY')


def scenarios(seed):
    design = list(cells())
    keys = [c[0] for c in design]
    result = []
    excluded = [('LOPO_'+k, 'LOPO', [k]) for k in keys]
    excluded += [('LOTO_W'+str(w).zfill(2), 'LOTO', [k for k, t, v in design if v == w]) for w in (1, 4, 6, 8)]
    excluded += [('LOEO_'+t+'_HELDOUT', 'LOEO', [k for k, exposure, w in design if exposure == t]) for t in ('NaCl', 'MPTP')]
    for sid, kind, test in excluded:
        train = [k for k in keys if k not in test]
        order = sorted(train, key=lambda k: (identity(dict(algorithm='P19_SHA_CELL_ALTERNATING_V1', seed=seed, cell=k)), k))
        result.append(dict(scenario_id=sid, scenario_kind=kind, train_cells=train, excluded_cells=test,
                           inner_groups=[order[::2], order[1::2]],
                           grouping_algorithm='P19_SHA_CELL_ALTERNATING_V1'))
    return result


def source_tokens(sources):
    return set(v for s in sources or [] for v in [s['source_id'], *s['aliases']])


def project_tokens(row, role=None):
    return set().union(*(source_tokens(sources) for target in row['targets'].values()
                        for name, sources in target.items() if role is None or name == role))


def pool_weights(rows, gradient_cells, target):
    """Exact rational objective: project -> source -> orientation -> valid tile."""
    output = []
    K = len(gradient_cells)
    for cell in gradient_cells:
        sources = rows[cell]['targets'][target]['TRAIN']
        if not sources:
            return None
        for s in sources:
            if s['tile_counts'] is None or not s['valid_tiles_only']:
                return None
            for orientation in ORIENTATIONS:
                n = s['tile_counts'][orientation]
                weight = Fraction(1, K*len(sources)*3*n)
                output.append(dict(design_cell_id=cell, project_id=rows[cell]['project_id'],
                    source_id=s['source_id'], role='TRAIN', orientation=orientation, valid_tiles=n,
                    weight_numerator=weight.numerator, weight_denominator=weight.denominator))
    return output


def inner_project_score(projects, observations, *, expected_sources=None):
    """V2 coverage-aware count algebra; a count-only legacy call is UNKNOWN."""
    from .research_checks import complete_project_score
    return complete_project_score(projects, observations, expected_sources=expected_sources)


def derive_legacy(catalog, seed):
    if type(seed) is not int or not 0 <= seed <= 2**31-1:
        raise RouteError('RESEARCH_SEED', 'Seed должен быть целым в диапазоне0…2147483647.')
    rows = {r['design_cell_id']: r for r in catalog['rows']}
    folds = scenarios(seed)
    parent = {}
    def root(x):
        parent.setdefault(x, x)
        if parent[x] != x:
            parent[x] = root(parent[x])
        return parent[x]
    for row in rows.values():
        for roles in row['targets'].values():
            for sources in roles.values():
                for source in sources or []:
                    for alias in source['aliases']:
                        a, b = sorted((root(source['source_id']), root(alias)))
                        parent[b] = a
    def tokens(row, role=None):
        return {root(t) for t in project_tokens(row, role)}
    all_checks = set().union(*(tokens(r, 'CHECK') for r in rows.values()))
    result = []
    outcomes = []
    for fold in folds:
        train, test = fold['train_cells'], fold['excluded_cells']
        tr_tokens = set().union(*(tokens(rows[k], 'TRAIN') for k in train))
        te_tokens = set().union(*(tokens(rows[k]) for k in test))
        aliases = sorted(tr_tokens & te_tokens)
        check_leak = sorted(tr_tokens & all_checks)
        pids = [rows[k]['project_id'] for k in train]
        heldout_pids = [rows[k]['project_id'] for k in test]
        refs = catalog['reference_fitting_project_ids']
        reference_leak = sorted(set(refs or []) & set(heldout_pids))
        for target in TARGETS:
            reasons = []
            if any(rows[k]['project_id'] is None or rows[k]['biological_unit_id'] is None for k in train+test):
                reasons.append('PROJECT_OR_BIOLOGICAL_ID_UNMAPPED')
            train_sets = [rows[k]['targets'][target]['TRAIN'] for k in train]
            check_sets = [rows[k]['targets'][target]['CHECK'] for k in test]
            if any(s is None for s in train_sets):
                reasons.append('TRAIN_SUPPORT_UNKNOWN')
            if any(s == [] for s in train_sets):
                reasons.append('INSUFFICIENT_GROUP_TRAIN_SUPPORT')
            if any(s is None for s in check_sets):
                reasons.append('CHECK_SUPPORT_UNKNOWN')
            if any(s == [] for s in check_sets):
                reasons.append('NO_CHECK_GT')
            if aliases:
                reasons.append('OUTER_PROJECT_ALIAS_LEAK')
            if check_leak:
                reasons.append('GLOBAL_CHECK_IN_TRAIN')
            if reference_leak:
                reasons.append('REFERENCE_FIT_OVERLAP')
            history = [rows[k]['test_use_history'] for k in test]
            if 'REUSED_DEVELOPMENT_TEST' in history:
                reasons.append('REUSED_DEVELOPMENT_TEST')
            if 'UNKNOWN' in history:
                reasons.append('TEST_USE_HISTORY_UNKNOWN')
            all_training = [s for group in train_sets if group is not None for s in group]
            M = (max(max(s['tile_counts'].values()) for s in all_training)
                 if all_training and all(s is not None and len(s) for s in train_sets)
                 and all(s['tile_counts'] is not None and s['valid_tiles_only'] for s in all_training) else None)
            phases = []
            a, b = fold['inner_groups']
            for phase, gradients, validation in (('INNER_A_TO_B', a, b), ('INNER_B_TO_A', b, a),
                                                ('FINAL_OUTER', train, [])):
                weights = pool_weights(rows, gradients, target)
                if weights is None and 'INCOMPLETE_TRAIN_TILE_MANIFEST' not in reasons:
                    reasons.append('INCOMPLETE_TRAIN_TILE_MANIFEST')
                phases.append(dict(id=phase, gradient_cells=gradients, validation_cells=validation,
                    gradient_role='TRAIN', validation_role='TRAIN', fresh_base_required=True,
                    optimizer_reset=True, M=M, pool_weights=weights))
            synthetic = catalog['data_origin'] == 'SYNTHETIC_PLANNING_METADATA'
            if not synthetic:
                reasons += ['GT_ARRAYS_NOT_VERIFIED', 'O06_NORMALIZATION_UNRESOLVED',
                            'O15_ROUTE_NOT_QUALIFIED', 'REFERENCE_FIT_NOT_EXECUTED']
            item = dict(**fold, target=target, train_project_ids=pids, excluded_project_ids=heldout_pids,
                metadata_status='BLOCKED' if reasons else 'SYN_PLAN_CHECKED',
                reasons=reasons, runtime_status='NOT_IMPLEMENTED',
                runtime_reason='GROUP_TRAINING_AND_RESEARCH_EVALUATION_NOT_IMPLEMENTED',
                qualified_for_scientific_execution=False, phases=phases, M=M,
                known_TRAIN_sources=sum(len(s) for s in train_sets if s is not None),
                expected_TRAIN_sources=None if any(s is None for s in train_sets) else sum(map(len, train_sets)),
                known_CHECK_sources=sum(len(s) for s in check_sets if s is not None),
                expected_CHECK_sources=None if any(s is None for s in check_sets) else sum(map(len, check_sets)),
                leakage_audit=dict(excluded_alias_tokens=aliases, global_CHECK_tokens=check_leak,
                                   reference_fit_overlap_project_ids=reference_leak,
                                   all_channels_checked=True, actual_reference_hash=None,
                                   planned_fit_project_ids=pids, CHECK_used_for_fitting=False),
                planned_model_role='OUTER_'+fold['scenario_kind'], checkpoint_hash=None,
                scientific_model_C=False, claim_scope='PIPELINE_PROCEDURE_TRANSFER_NOT_EXECUTED',
                upstream_pretraining_overlap='UNKNOWN', predicted_inputs='FROZEN_W_NOT_DISPLAY_V',
                base_fold_same_per_case_plan_required=True, models_frozen_before_CHECK_required=True)
            result.append(item)
            for k in test:
                outcomes.append(dict(scenario_id=fold['scenario_id'], scenario_kind=fold['scenario_kind'],
                    target=target, test_cell_id=k, test_project_id=rows[k]['project_id'],
                    biological_unit_id=rows[k]['biological_unit_id'], status='NOT_RUN', value=None,
                    checkpoint_hash=None, reason='NO_FROZEN_OUTER_MODEL_OR_CHECK_PREDICTIONS'))
    transfer = []
    for model in catalog['model_registrations']:
        for cell in rows.values():
            transfer.append(dict(model_id=model['model_id'], checkpoint_hash=model['checkpoint_hash'],
                target=model['channel'], test_cell_id=cell['design_cell_id'], test_project_id=cell['project_id'],
                novelty_class=classify_model_legacy(model, cell['project_id']),
                evidence='DECLARED_METADATA_ONLY', AP50=None, AP75=None, state='NOT_RUN',
                upstream_pretraining_overlap='UNKNOWN', exact_checkpoint_evaluation=False))
    return dict(scenarios=folds, cells=result, expected_project_outcomes=outcomes, transfer_matrix=transfer,
                coverage=dict(expected_scenarios=14, expected_target_cells=42, nominal_outer_fits=42,
                    nominal_inner_fits=84, nominal_total_fits=126, actual_training_runs=0,
                    actual_inference_runs=0, frozen_outer_models=0, numeric_project_outcomes=0,
                    expected_project_outcomes=72, SYN_metadata_supported_cells=sum(c['metadata_status']=='SYN_PLAN_CHECKED' for c in result),
                    blocked_metadata_cells=sum(c['metadata_status']=='BLOCKED' for c in result),
                    runnable_cells=0, full_design_metric=None, available_subset_metric=None,
                    biological_n_added=0, learned_models_created=0))


def derive(catalog, seed):
    """Current V2 admission; V1 arithmetic is reserved for immutable readback."""
    from .research_checks import derive_checked
    return derive_checked(catalog, seed)
