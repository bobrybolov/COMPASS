"""Per-field physical measurements, directed descriptors and sensitivity rows."""
from __future__ import annotations

from collections import defaultdict
import numpy as np

from .analysis_contracts import require
from .analysis_spatial_contracts import TABLES, datum, seed, clean
from .analysis_spatial_geometry import Window, physical_mask_volume
from .analysis_spatial_kernels import (radii, neighbours, pair_statistics, empty_space,
                                      spearman_values)


def box_for(unit, value, domain):
    g = unit['grid']; p = g['spacing_zyx_um']; o = g['origin_xyz_um']
    if domain == 'ROI':
        return dict(lower_xyz_um=[o[0], o[1], o[2]+min(g['core_source_z'])*p[0]],
                    upper_xyz_um=[o[0]+g['shape_yx'][1]*p[2],
                                  o[1]+g['shape_yx'][0]*p[1],
                                  o[2]+(max(g['core_source_z'])+1)*p[0]])
    d = value.get('domains', {}).get(domain)
    if not d or not d.get('count_supported') and not d.get('frame', {}).get('empty'):
        return None
    return d['frame']


def population(rows, window, *, representative='anchor', guarded=True):
    key = 'anchor_xyz_um' if representative == 'anchor' else 'centroid_xyz_um'
    points = np.asarray([r['context'][key] for r in rows], float).reshape(-1, 3)
    inside = window.contains(points)
    unknown = sum(bool(flag and r['observed_complete'] and r['guard']['eligible'] is None)
                  for flag, r in zip(inside, rows)) if guarded else 0
    selected = [r for flag, r in zip(inside, rows)
                if flag and (not guarded or r['guard']['eligible'] is True)]
    points = np.asarray([r['context'][key] for r in selected], float).reshape(-1, 3)
    marks = {name: np.full(len(selected), np.nan) for name in
             ('volume_um3', 'raw_mean_ADU', 'net_mean_ADU', 'TH_in_NeuN_raw_ADU', 'TH_in_NeuN_net_ADU')}
    for i, r in enumerate(selected):
        if r['observed_complete']:
            marks['volume_um3'][i] = r['context']['volume_um3']
        f = r.get('fluorescence') or {}
        if f.get('context') and f['context'].get('mean') is not None:
            marks['raw_mean_ADU'][i] = f['context']['mean']
        net = (f.get('net') or {}).get('context') or {}
        if net.get('q_net') is not None:
            marks['net_mean_ADU'][i] = net['q_net']
        tf = r.get('saved_TH_fluorescence') or {}
        if tf.get('context') and tf['context'].get('mean') is not None:
            marks['TH_in_NeuN_raw_ADU'][i] = tf['context']['mean']
        tn = (tf.get('net') or {}).get('context') or {}
        if tn.get('q_net') is not None:
            marks['TH_in_NeuN_net_ADU'][i] = tn['q_net']
    return dict(points=points, rows=selected, ids=[r['object_key'] for r in selected],
                source_ids=[r['id'] for r in selected], marks=marks, unknown_guard=unknown,
                frames=[r['guard'].get('frame') if guarded else None for r in selected])


def context(unit, domain='COMMON_ROI', population_name='COUNTING', representative='anchor', **extra):
    return dict(scene_id=unit['scene_id'], target=unit['target'], unit_key=unit['key'],
                analysis_group=unit['analysis_group'], source_file_id=unit['source_file_id'],
                domain=domain, population=population_name, representative=representative,
                acquisition_family=unit.get('acquisition_family'), **extra)


def field_rows(value, objects, labels, support, *, included=True, boundary=lambda: None):
    unit = value['unit']; tables = {n: [] for n in TABLES}; primary = None
    # Acquired core support is exact even when source-Z contains gaps.
    observed = np.asarray(support, bool).copy()
    observed[~np.isin(unit['grid']['context_source_z'], unit['grid']['core_source_z'])] = False
    for domain in ('COMMON_ROI', 'GUARD', 'ROI'):
        boundary(); frame = box_for(unit, value, domain)
        ctx = context(unit, domain, included=included)
        if frame is None or np.any(np.asarray(frame['upper_xyz_um']) <= frame['lower_xyz_um']):
            reason = 'COMMON_DOMAIN_OR_GUARD_NOT_AVAILABLE' if domain == 'COMMON_ROI' else 'GUARD_NOT_AVAILABLE'
            known_empty = bool(frame and np.any(np.asarray(frame['upper_xyz_um']) <= frame['lower_xyz_um']))
            tables['FIELD_DENSITY'].append(datum('density', None, 'objects/mm3',
                reason='ZERO_OBSERVED_VOLUME' if known_empty else reason,
                N=0 if known_empty else None, V_um3=0. if known_empty else None,
                known_empty_domain=known_empty, **ctx))
            continue
        window = Window.from_grid(observed, unit['grid'], frame)
        all_mask = physical_mask_volume(labels, observed, unit['grid'], frame)
        selected_volumes = {}
        for representative in ('anchor', 'centroid'):
            for guarded in (True, False):
                name = 'COUNTING' if guarded else 'OBSERVED_ROI_ANCHORS'
                pop = population(objects, window, representative=representative, guarded=guarded)
                n = len(pop['points']); v = window.volume
                why = 'UNKNOWN_INDIVIDUAL_GUARD' if pop['unknown_guard'] else 'ZERO_OBSERVED_VOLUME' if not v else None
                density = n/v*1e9 if v and not pop['unknown_guard'] else None
                sub = context(unit, domain, name, representative, included=included)
                signature = tuple(pop['source_ids'])
                if signature not in selected_volumes:
                    selected_volumes[signature] = physical_mask_volume(labels, observed, unit['grid'], frame, pop['source_ids'])
                selected_mask = selected_volumes[signature]
                row = datum('density', density, 'objects/mm3', numerator=n if not pop['unknown_guard'] else None,
                            denominator=v, reason=why, N=n if not pop['unknown_guard'] else None,
                            known_eligible_N=n, unknown_guard=pop['unknown_guard'], V_um3=v,
                            V_mask_all_um3=all_mask, V_mask_selected_um3=selected_mask,
                            occupancy_all=all_mask/v if v else None,
                            occupancy_selected=selected_mask/v if v else None,
                            source_object_keys=pop['ids'], **sub)
                tables['FIELD_DENSITY'].append(row)
                if domain == 'COMMON_ROI' and guarded and representative == 'anchor':
                    original = value.get('domains', {}).get('COMMON_ROI', {}).get('summary')
                    contiguous = unit['grid']['context_source_z'] == list(range(unit['grid']['context_source_z'][0], unit['grid']['context_source_z'][-1]+1))
                    if original and np.all(support) and contiguous and not pop['unknown_guard']:
                        require(set(pop['source_ids']) == set(original['object_ids'])
                            and np.isclose(v, original['volume_um3'], rtol=1e-9, atol=1e-8)
                            and np.isclose(all_mask, original['mask_volume_um3'], rtol=1e-9, atol=1e-8),
                            'SPATIAL_SOURCE_POPULATION_MISMATCH', 'Не совпали сохранённые N/V/маски основной области.')
                    primary = dict(window=window, population=pop, frame=frame, context=sub,
                                   supported=why is None, reason=why, source=value,
                                   observed_support=observed)
                    if why is None:
                        tables['LOCAL_MAPS'].extend(local_maps(unit, window, pop, labels, observed, frame, boundary))
                        tables['DEPTH_PROFILE'].extend(depth(unit, window, pop, labels, observed, frame, boundary))
    # Explicit alternative-domain deltas; no fallback modifies the main estimand.
    base = next((r for r in tables['FIELD_DENSITY'] if r['domain'] == 'COMMON_ROI'
                 and r['population'] == 'COUNTING' and r['representative'] == 'anchor'), None)
    reference = base.get('value') if base else None
    for row in tables['FIELD_DENSITY']:
        delta = row['value']-reference if row['value'] is not None and reference is not None else None
        tables['STABILITY'].append({**row, 'metric': 'density_delta', 'value': delta,
            'relative_change': delta/reference if delta is not None and reference != 0 else None,
            'reference': reference, 'reference_variant': 'COMMON_ROI_COUNTING_ANCHOR',
            'reason': None if delta is not None else 'REFERENCE_OR_VARIANT_UNAVAILABLE',
            'state': 'OBSERVED' if delta is not None else 'MISSING'})
    return tables, primary


def local_maps(unit, window, pop, labels, support, frame, boundary):
    g = unit['grid']; origin = np.asarray(g['origin_xyz_um'])
    extent = origin[:2]+np.asarray(g['shape_yx'][::-1])*np.asarray(g['spacing_zyx_um'][::-1])[:2]
    points = pop['points']; out = []
    for width in (12.5, 25., 50.):
        edges = [np.r_[np.arange(origin[a], extent[a], width), extent[a]] for a in range(2)]
        for iy in range(len(edges[1])-1):
            boundary()
            for ix in range(len(edges[0])-1):
                lo = np.array([edges[0][ix], edges[1][iy], window.lower[2]])
                hi = np.array([edges[0][ix+1], edges[1][iy+1], window.upper[2]])
                v = window.intersection_volume(lo, hi)
                n = int(((points >= lo).all(1) & (points < hi).all(1)).sum())
                f = dict(lower_xyz_um=np.maximum(lo, frame['lower_xyz_um']).tolist(),
                         upper_xyz_um=np.minimum(hi, frame['upper_xyz_um']).tolist())
                mask = physical_mask_volume(labels, support, g, f) if v else 0.
                out.append(datum('local_density', n/v*1e9 if v else None, 'objects/mm3',
                    numerator=n, denominator=v, reason=None if v else 'NO_OBSERVED_SUPPORT',
                    N=n, V_um3=v, mask_volume_um3=mask, occupancy=mask/v if v else None,
                    map_size_um=width, ix=ix, iy=iy, lower_xyz_um=lo.tolist(), upper_xyz_um=hi.tolist(),
                    **context(unit)))
        rows = [r for r in out if r['map_size_um'] == width]
        require(sum(r['N'] for r in rows) == len(points)
                and np.isclose(sum(r['V_um3'] for r in rows), window.volume, rtol=1e-9, atol=1e-8),
                'SPATIAL_MAP_CONSERVATION', 'Карты не сохраняют N/V.')
    return out


def depth(unit, window, pop, labels, support, frame, boundary):
    g = unit['grid']; z = g['context_source_z']; pitch = g['spacing_zyx_um'][0]
    origin = g['origin_xyz_um'][2]; points = pop['points']; out = []
    require(z[-1]-z[0] <= 100000, 'SPATIAL_DEPTH_BUDGET', 'Слишком длинный явный Z-реестр.')
    for k in range(z[0], z[-1]+1):
        boundary(); lo = window.lower.copy(); hi = window.upper.copy()
        lo[2], hi[2] = origin+k*pitch, origin+(k+1)*pitch
        v = window.intersection_volume(lo, hi)
        members = (points[:, 2] >= lo[2]) & (points[:, 2] < hi[2]); n = int(members.sum())
        f = dict(lower_xyz_um=np.maximum(lo, frame['lower_xyz_um']).tolist(),
                 upper_xyz_um=np.minimum(hi, frame['upper_xyz_um']).tolist())
        mask = physical_mask_volume(labels, support, g, f) if v else 0.
        row = datum('depth_density', n/v*1e9 if v else None, 'objects/mm3', numerator=n, denominator=v,
                    reason=None if v else 'ACQUIRED_Z_GAP' if k not in z else 'OUTSIDE_DOMAIN_OR_SUPPORT',
                    source_z=k, acquired=k in z, lower_z_um=lo[2], upper_z_um=hi[2],
                    N=n, V_um3=v, mask_volume_um3=mask, occupancy=mask/v if v else None,
                    signal_scope='SAVED_OBJECT_MARKS_BY_ANCHOR_NOT_LAYER_RAW_INTEGRAL', **context(unit))
        for mark in ('raw_mean_ADU', 'net_mean_ADU'):
            values = pop['marks'][mark][members]; valid = values[np.isfinite(values)]
            row[mark] = float(valid.mean()) if len(valid) else None
            row[mark+'_eligible'] = len(valid)
        out.append(row)
    require(sum(r['N'] for r in out) == len(points)
            and np.isclose(sum(r['V_um3'] for r in out), window.volume, rtol=1e-9, atol=1e-8),
            'SPATIAL_DEPTH_CONSERVATION', 'Профиль Z не сохраняет N/V.')
    return out


def observed(primary, recipe_id, boundary=lambda: None):
    pop = primary['population']; window = primary['window']; unit = primary['source']['unit']
    rs = radii(window, unit['grid']['spacing_zyx_um']); tables = {n: [] for n in TABLES}
    ctx = primary['context']; points = pop['points']; ids = pop['ids']
    if not primary['supported']:
        return tables, dict(reason=primary['reason'], radii=[], values={}, primary=primary)
    n = neighbours(points, points, ids, ids, window, rs, same=True, boundary=boundary)
    p = pair_statistics(points, ids, window, rs, pop['marks'], boundary=boundary)
    f_seed = seed(recipe_id, primary['source']['numerical_id'], 'SOBOL_OBSERVED_F')
    f = empty_space(points, window, rs, f_seed, boundary=boundary) if len(rs) else None
    for i, key in enumerate(ids):
        d = n['distance'][i]; b = n['clearance'][i]
        tables['NEIGHBOURS'].append(datum('nearest_distance', d if np.isfinite(d) else None, 'um',
            reason=None if np.isfinite(d) else 'NO_OTHER_OBJECT', object_key=key,
            source_id=pop['source_ids'][i], target_object_key=n['neighbour_ids'][i],
            target_channel=unit['target'], clearance_um=b,
            edge_state='OBSERVED' if np.isfinite(d) and d <= b else 'EDGE_LIMITED', **ctx))
    values = dict(G=n['G'], K=p['K'], g=p['g'], Az=p['Az'], cos2theta=p['cos2theta'])
    if f:
        values['F'] = f['F']
    for k, r in enumerate(rs):
        for metric in ('G', 'K', 'g', 'Az', 'cos2theta', 'F'):
            if metric not in values:
                continue
            array = values[metric]
            value = array[k]
            reason = None if np.isfinite(value) else 'NO_ELIGIBLE_RADIUS_SUPPORT' if metric in ('G', 'F') else p.get('reason') or 'INSUFFICIENT_PAIRS'
            state = None
            estimate = None
            if metric == 'F' and f['state'] != 'OBSERVED':
                estimate, value, reason, state = value, None, 'SOBOL_NOT_STABILIZED', 'INSUFFICIENT_ACCURACY'
            numerator = n['G_numerator'][k] if metric == 'G' else f['numerator'][k] if metric == 'F' else p['K_numerator'][k] if metric == 'K' else None
            denominator = n['denominator'][k] if metric == 'G' else f['denominator'][k] if metric == 'F' else len(points)*(len(points)-1) if metric == 'K' else None
            tables['SPATIAL_CURVES' if metric in ('G', 'K', 'g', 'F') else 'DIRECTIONAL'].append(
                datum(metric, value, 'um3' if metric == 'K' else 'fraction' if metric in ('G', 'F', 'Az') else 'dimensionless',
                      numerator=numerator, denominator=denominator, reason=reason, state=state,
                      estimate=estimate, radius_um=r, zero_distance_ordered_pairs=p['zero_pairs'],
                      zero_distance_K_mass=p['zero_K'], F_probes=f['probes'] if metric == 'F' else None,
                      **ctx))
        for mark, marked in p['marks'].items():
            gamma = marked['gamma'][k]
            tables['MARK_ASSOCIATION'].append(datum('rank_semivariogram', gamma, 'rank2',
                numerator=marked['numerator'][k], denominator=2*marked['weight_sum'][k],
                reason=None if np.isfinite(gamma) else 'NO_ELIGIBLE_MARK_PAIRS', mark=mark,
                eligible_objects=marked['eligible'], pair_count=marked['pair_count'][k], radius_um=r, **ctx))
            values['gamma:'+mark] = marked['gamma']
            eta = np.full(len(points), np.nan)
            chosen = n['eligible'][:, k]
            eta[chosen] = n['counts'][chosen, k]/(4*np.pi/3*r**3)
            rho, eligible, why = spearman_values(pop['marks'][mark], eta)
            tables['MARK_ASSOCIATION'].append(datum('mark_environment_spearman', rho, 'rank_correlation',
                reason=why, mark=mark, radius_um=r, eligible_objects=eligible,
                p_value=None, p_reason='SPATIAL_DEPENDENCE_NO_CELL_P_VALUES', **ctx))
    if not len(rs):
        tables['SPATIAL_CURVES'].append(datum('radii', None, 'um', reason='NO_SUPPORTED_3D_RADII', **ctx))
    return tables, dict(radii=rs, values=values, primary=primary, pair=p, neighbours=n, F=f)


def directed(a, b, *, boundary=lambda: None, excluded_links=None):
    pa, pb = a['population'], b['population']; wa, wb = a['window'], b['window']
    require(wa.same_support(wb),
            'SPATIAL_CROSS_WINDOW', 'Направления требуют одной точной COMMON_ROI.')
    rs = radii(wa, a['source']['unit']['grid']['spacing_zyx_um'])
    n = neighbours(pa['points'], pb['points'], pa['ids'], pb['ids'], wa, rs,
                   boundary=boundary, excluded_links=excluded_links)
    ctx = {**a['context'], 'target_channel': b['source']['unit']['target'],
           'link_variant': 'EXCLUDE_SOMA_NUCLEUS' if excluded_links is not None else 'ALL_OBJECTS'}
    tables = {name: [] for name in TABLES}
    for i, key in enumerate(pa['ids']):
        d = n['distance'][i]
        tables['NEIGHBOURS'].append(datum('directed_nearest_distance', d if np.isfinite(d) else None, 'um',
            reason=None if np.isfinite(d) else 'NO_TARGET_OBJECT', object_key=key,
            target_object_key=n['neighbour_ids'][i], clearance_um=n['clearance'][i],
            edge_state='OBSERVED' if d <= n['clearance'][i] else 'EDGE_LIMITED', **ctx))
    for k, r in enumerate(rs):
        for metric in ('G', 'eta_um3', 'enrichment'):
            v = n[metric][k]
            tables['NEIGHBOURHOODS'].append(datum(metric, v, 'objects/um3' if metric == 'eta_um3' else 'dimensionless',
                numerator=n['G_numerator'][k] if metric == 'G' else n['neighbours_numerator'][k],
                denominator=n['denominator'][k] if metric == 'G' else n['denominator'][k]*4*np.pi/3*r**3,
                reason=None if np.isfinite(v) else 'NO_TARGET_DENSITY' if metric == 'enrichment' and not len(pb['points']) else 'NO_ELIGIBLE_RADIUS_SUPPORT',
                radius_um=r, eligible_anchors=n['denominator'][k], target_N=len(pb['points']),
                target_volume_um3=wa.volume, model_scope='DIAGNOSTIC_ONLY_NO_RANDOM_CONTROL' if excluded_links is not None else 'TARGET_FIXED_TH_RANDOMIZED', **ctx))
    return tables, n


def sensitivity(value, rows, support, main, observed_meta, boundary=lambda: None):
    """Observed alternatives on the primary fixed radii, without post-hoc tests."""
    out = []
    if not main or not main['supported']:
        return out
    rs = np.asarray(observed_meta['radii'], float)
    if not len(rs): return out
    unit = value['unit']; core = np.asarray(support, bool).copy()
    core[~np.isin(unit['grid']['context_source_z'], unit['grid']['core_source_z'])] = False
    reference = observed_meta['values']
    for domain in ('COMMON_ROI', 'GUARD', 'ROI'):
        frame = box_for(unit, value, domain)
        if not frame or np.any(np.asarray(frame['upper_xyz_um']) <= frame['lower_xyz_um']): continue
        window = Window.from_grid(core, unit['grid'], frame)
        allowed = radii(window, unit['grid']['spacing_zyx_um'])
        for representative in ('anchor', 'centroid'):
            for guarded in (True, False):
                if (domain, representative, guarded) == ('COMMON_ROI', 'anchor', True): continue
                boundary(); pop = population(rows, window, representative=representative, guarded=guarded)
                ctx = context(unit, domain, 'COUNTING' if guarded else 'OBSERVED_ROI_ANCHORS', representative)
                if pop['unknown_guard']:
                    out.append(datum('spatial_descriptor_delta', None, 'dimensionless',
                        reason='UNKNOWN_INDIVIDUAL_GUARD', sensitivity_kind='OBSERVED_ONLY_NOT_FORMAL', **ctx))
                    continue
                n = neighbours(pop['points'], pop['points'], pop['ids'], pop['ids'], window, rs, same=True, boundary=boundary)
                pair = pair_statistics(pop['points'], pop['ids'], window, rs, pop['marks'], boundary=boundary)
                empty = empty_space(pop['points'], window, rs,
                    seed(observed_meta['recipe_id'], value['numerical_id'], domain, representative, guarded, 'SENSITIVITY_F'),
                    boundary=boundary)
                for metric in ('G', 'K', 'g', 'Az', 'cos2theta', 'F'):
                    vals = n['G'] if metric == 'G' else empty['F'] if metric == 'F' else pair[metric]
                    refs = reference[metric]
                    for k, r in enumerate(rs):
                        supported = np.any(np.isclose(allowed, r, rtol=0, atol=1e-10))
                        ref = refs[k]
                        good = supported and ref is not None and np.isfinite(ref) and np.isfinite(vals[k])
                        if metric == 'F': good = good and empty['state'] == observed_meta.get('F_state') == 'OBSERVED'
                        delta = float(vals[k]-ref) if good else None
                        out.append(datum(metric+'_delta', delta, 'um3' if metric == 'K' else 'dimensionless',
                            reason=None if good else 'REFERENCE_OR_VARIANT_RADIUS_UNSUPPORTED',
                            radius_um=r, reference=ref, alternative_value=vals[k] if supported else None,
                            sensitivity_kind='OBSERVED_ONLY_NOT_FORMAL',
                            relative_change=delta/ref if good and ref != 0 else None, **ctx))
    return out
