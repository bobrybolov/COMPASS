"""Deterministic conditional references with immutable per-block checkpoints."""
from __future__ import annotations

from pathlib import Path
import time
import numpy as np

from .analysis_contracts import *
from .analysis_spatial_contracts import TABLES, clean, datum, seed
from .analysis_spatial_kernels import (ConditionalSampler, neighbours, pair_statistics,
                                      probe_curve, spearman_values)
from .analysis_spatial_statistics import global_envelope


def curves(points, primary, rs, probes, clear, boundary):
    pop, w = primary['population'], primary['window']
    n = neighbours(points, points, pop['ids'], pop['ids'], w, rs, same=True, boundary=boundary)
    p = pair_statistics(points, pop['ids'], w, rs, pop['marks'], boundary=boundary)
    values = {key: p[key] for key in ('K', 'g', 'Az', 'cos2theta')}
    values['G'] = n['G']
    if probes is not None:
        values['F'] = probe_curve(points, probes, clear, rs)
    for mark in pop['marks']:
        values['gamma:'+mark] = p['marks'].get(mark, {}).get('gamma', np.full(len(rs), np.nan))
        rho = np.full(len(rs), np.nan)
        for k, r in enumerate(rs):
            eta = np.full(len(points), np.nan); selected = n['eligible'][:, k]
            eta[selected] = n['counts'][selected, k]/(4*np.pi/3*r**3)
            value, _, _ = spearman_values(pop['marks'][mark], eta)
            if value is not None: rho[k] = value
        values['spearman:'+mark] = rho
    return values


def cross_curves(points, primary, others, rs, boundary):
    values = {}
    if primary['source']['unit']['target'] != '488_soma':
        return values
    for target in ('647_soma', 'DAPI_nucleus'):
        if target not in others:
            continue
        other = others[target]
        ua, ub = primary['source']['unit'], other['source']['unit']
        if not (ua['grid'] == ub['grid'] and ua['source_file_id'] == ub['source_file_id']
                and ua.get('registration') == ub.get('registration') == 'VERIFIED_SAME_SOURCE_SCENE_AXES'):
            continue
        wa, wb = primary['window'], other['window']
        if not wa.same_support(wb):
            continue
        for reverse in (False, True):
            a = other['population']['points'] if reverse else points
            b = points if reverse else other['population']['points']
            ia = other['population']['ids'] if reverse else primary['population']['ids']
            ib = primary['population']['ids'] if reverse else other['population']['ids']
            n = neighbours(a, b, ia, ib, wa, rs, boundary=boundary)
            direction = target+'->488_soma' if reverse else '488_soma->'+target
            for key in ('G', 'eta_um3', 'enrichment'):
                values['cross:'+direction+':'+key] = n[key]
    return values


def simulate_unit(root, plan, primary, observed_meta, others, boundary):
    from .analysis_spatial_workflow import write_part, read_part, write_npz
    root = Path(root); key = primary['source']['unit']['key']; config = plan['configuration']
    rs = np.asarray(observed_meta['radii'], float)
    ctx = primary['context']; B = config['B']
    for model in config['models']:
        folder = root/'parts'/key/model
        if (folder/'commit.json').exists():
            read_part(folder, plan['id']); continue
        tables = {name: [] for name in TABLES}
        hold = ('EXPLICIT_OBSERVED_ONLY' if B == 0 else 'NO_SUPPORTED_3D_RADII' if not len(rs) else
                'INSUFFICIENT_MONTE_CARLO_RESOLUTION' if config['mode'] == 'FORMAL_CONDITIONAL'
                and B < plan['minimum_formal_B'] else None)
        if hold:
            tables['SIMULATION_SUMMARY'] = [datum('conditional_reference', None, 'dimensionless',
                reason=hold, state='NOT_RUN', B_requested=B, B_completed=0, model=model, **ctx)]
            write_part(folder, plan['id'], tables, dict(state='NOT_RUN', reason=hold)); continue
        require(all(frame is not None for frame in primary['population']['frames']),
                'SPATIAL_INDIVIDUAL_GUARD', 'У counting-объекта отсутствует индивидуальный frame.')
        sampler = ConditionalSampler(primary['population']['points'], primary['window'],
                                     primary['population']['frames'], model,
                                     block_origin=primary['source']['unit']['grid']['origin_xyz_um'][:2])
        probes = clear = None
        path = root/'parts'/key/'observed/arrays.npz'
        # An unconverged Sobol estimate is diagnostic only. Do not restore it
        # as the observed point of a seemingly accepted reference curve.
        f_unsupported = path.is_file() and observed_meta.get('F_state') != 'OBSERVED'
        if path.is_file() and not f_unsupported:
            with np.load(path, allow_pickle=False) as arrays:
                probes, clear = arrays['probes'], arrays['clearance']
        observed_values = {k: np.array([np.nan if x is None else x for x in v], float)
                           for k, v in observed_meta['values'].items()}
        base = curves(primary['population']['points'], primary, rs, probes, clear, boundary)
        base.update(cross_curves(primary['population']['points'], primary, others, rs, boundary))
        observed_values.update(base)
        columns = sorted(base)
        if f_unsupported:
            tables['SIMULATION_SUMMARY'].extend(datum('F', None, 'dimensionless',
                reason='SOBOL_NOT_STABILIZED', state='INSUFFICIENT_ACCURACY',
                radius_um=r, model=model, B_requested=B, B_completed=0, **ctx) for r in rs)
        binding = dict(plan_id=plan['id'], unit_key=key, model=model, B=B,
                       numerical_id=primary['source']['numerical_id'], columns=columns, radii_um=rs.tolist())
        blocks = root/'simulation-blocks'/key/model; blocks.mkdir(parents=True, exist_ok=True)
        chunks = []
        compute_seconds = 0.
        atomic_json(root/'simulation-progress.json', dict(unit_key=key, model=model, completed=0, total=B,
                    block_committed=False, compute_seconds=0., model_eta_seconds=None))
        block_size = config['resources']['simulation_block']
        for start in range(0, B, block_size):
            boundary(); count = min(block_size, B-start); block = blocks/format(start, '07d')
            expected = dict(**binding, start=start, count=count)
            if (block/'commit.json').is_file():
                verify_commit(block, binding=expected, kind='SPATIAL_SIMULATION_BLOCK')
                with np.load(block/'values.npz', allow_pickle=False) as a: values = a['values']
                duration = read(block/'block.json')['compute_seconds']
            else:
                began = time.monotonic()
                values = np.full((count, len(columns), len(rs)), np.nan)
                for offset in range(count):
                    boundary(); iteration = start+offset
                    random_seed = seed(plan['recipe']['id'], primary['source']['numerical_id'], model, iteration)
                    xy = sampler.sample(random_seed)
                    out = curves(xy, primary, rs, probes, clear, boundary)
                    out.update(cross_curves(xy, primary, others, rs, boundary))
                    values[offset] = np.array([out[c] for c in columns])
                duration = time.monotonic()-began
                block.mkdir(exist_ok=True); write_npz(block/'values.npz', values=values)
                atomic_json(block/'block.json', dict(**expected, seed_definition='RECIPE_INPUT_MODEL_ITERATION',
                    preserves=['N', 'IDs', 'Z', 'INDIVIDUAL_GUARD', 'MARKS', 'MISSINGNESS', 'ACQUISITION_FAMILY'],
                    target_fixed_for_TH=True, compute_seconds=duration))
                commit(block, ['values.npz', 'block.json'], binding=expected, kind='SPATIAL_SIMULATION_BLOCK')
            require(values.shape == (count, len(columns), len(rs)), 'SPATIAL_SIMULATION_CHANGED', 'Неверный блок реализаций.')
            chunks.append(values)
            compute_seconds += duration
            atomic_json(root/'simulation-progress.json', dict(unit_key=key, model=model, completed=start+count,
                        total=B, block_committed=True, compute_seconds=compute_seconds,
                        model_eta_seconds=compute_seconds/(start+count)*(B-start-count),
                        ETA_scope='COMMITTED_BLOCK_RATE_CURRENT_MODEL_ONLY'))
        simulation = np.concatenate(chunks, axis=0)
        for j, column in enumerate(columns):
            for k, r in enumerate(rs):
                data = simulation[:, j, k]; good = data[np.isfinite(data)]
                full = len(good) == B
                quantiles = np.quantile(good, [.025, .5, .975]) if full else [None]*3
                tables['SIMULATION_SUMMARY'].append(datum(column, float(quantiles[1]) if full else None,
                    'um3' if column == 'K' else 'objects/um3' if column.endswith(':eta_um3')
                    else 'rank2' if column.startswith('gamma:') else 'dimensionless',
                    reason=None if full else 'REFERENCE_RADIUS_OR_MARK_UNSUPPORTED', model=model,
                    radius_um=r, observed_value=observed_values[column][k], reference_lower=quantiles[0],
                    reference_upper=quantiles[2], B_requested=B, B_completed=B, finite_B=len(good),
                    seed_identity=identity([plan['recipe']['id'], primary['source']['numerical_id'], model]),
                    interval_label='Референсный диапазон модели, не биологический доверительный интервал',
                    formal_significance=False, quantile_definition='LINEAR_2_5_50_97_5', **ctx))
        if config['mode'] == 'FORMAL_CONDITIONAL':
            for h in [h for h in plan['hypotheses'] if h['unit_key'] == key and h['model'] == model]:
                col = h['metric']; why = None
                if col == 'F' and f_unsupported: why = 'INSUFFICIENT_F_ACCURACY'
                elif col not in columns or h['radii_um'] != rs.tolist(): why = 'PREDECLARED_RADIUS_OR_METRIC_MISSING'
                elif not np.isfinite(observed_values[col]).all() or not np.isfinite(simulation[:, columns.index(col)]).all():
                    why = 'PREDECLARED_VECTOR_INCOMPLETE'
                result = dict(h, p_value=None, state='NOT_RUN', reason=why)
                if why is None:
                    result.update(global_envelope(observed_values[col], simulation[:, columns.index(col)]), state='OBSERVED')
                tables['HYPOTHESES'].append(result)
        write_part(folder, plan['id'], tables, dict(state='COMPLETE', B=B, columns=columns,
                   radii_um=rs, model=model, observed=observed_values), arrays=dict(values=simulation))
