"""Deterministic ratio-of-sums summaries and full preregistered families."""
from collections import defaultdict
from pathlib import Path
import numpy as np

from .analysis_contracts import iter_rows, read
from .analysis_spatial_contracts import TABLES, datum
from .analysis_spatial_statistics import holm


def aggregate(root, plan, boundary):
    from .analysis_spatial_workflow import read_part
    root = Path(root); tables = {n: [] for n in TABLES}
    folders = sorted((root/'parts').glob('*/*/commit.json'))+sorted((root/'cross-parts').glob('*/commit.json'))
    for path in folders:
        boundary(); part = read_part(path.parent, plan['id'])
        for name, manifest in part['tables'].items():
            tables[name].extend(iter_rows(path.parent, manifest))
    fields = list(tables['FIELD_DENSITY']); groups = defaultdict(list)
    for row in fields:
        groups[(row['analysis_group'], row['target'], row.get('domain'),
                row.get('population', 'COUNTING'), row.get('representative', 'anchor'))].append(row)
    for key, rows in sorted(groups.items()):
        group, target, domain, population, representative = key
        for cohort in ('ALL', 'QC_SELECTED'):
            current = rows if cohort == 'ALL' else [r for r in rows if r['scene_id'] in plan['cohort']['included_scenes']]
            known = [r for r in current if r.get('N') is not None and r.get('V_um3') is not None]
            complete = len(known) == len(current)
            n = sum(r['N'] for r in known); volume = sum(r['V_um3'] for r in known)
            estimate = n/volume*1e9 if volume else None
            densities = [r['value'] for r in known if r['value'] is not None]
            summary = datum('pooled_density', estimate if complete else None, 'objects/mm3',
                numerator=n if complete else None, denominator=volume if complete else None,
                reason='INCOMPLETE_FIELD_COVERAGE' if not complete else None if volume else 'ZERO_OBSERVED_VOLUME',
                estimate_over_available_fields=estimate, available_N=n, available_V_um3=volume,
                field_expected=len(current), field_numeric=len(known), scope='POOLED_FIELD_DETECTIONS',
                scene_id='ALL_FIELDS', target=target, analysis_group=group, domain=domain,
                population=population, representative=representative, cohort=cohort,
                density_median=float(np.median(densities)) if densities else None,
                density_P25=float(np.percentile(densities, 25)) if densities else None,
                density_P75=float(np.percentile(densities, 75)) if densities else None,
                density_min=min(densities) if densities else None, density_max=max(densities) if densities else None)
            tables['FIELD_DENSITY'].append(summary)
            if domain == 'COMMON_ROI' and population == 'COUNTING' and representative == 'anchor':
                reference = estimate if complete else None
                for kind in ('SCENE', 'CZI'):
                    values = sorted({r['scene_id'] if kind == 'SCENE' else r['source_file_id'] for r in current})
                    for removed in values:
                        subset = [r for r in current if (r['scene_id'] if kind == 'SCENE' else r['source_file_id']) != removed]
                        ready = all(r.get('N') is not None and r.get('V_um3') is not None for r in subset)
                        v = sum(r.get('V_um3') or 0 for r in subset); nn = sum(r.get('N') or 0 for r in subset)
                        rho = nn/v*1e9 if ready and v else None
                        delta = rho-reference if rho is not None and reference is not None else None
                        tables['STABILITY'].append(datum('leave_one_out_density_delta', delta, 'objects/mm3',
                            reason=None if delta is not None else 'REFERENCE_OR_SUBSET_UNAVAILABLE',
                            removed_kind=kind, removed_id=removed, reference=reference,
                            alternative_density=rho, relative_change=delta/reference if delta is not None and reference else None,
                            target=target, analysis_group=group, domain=domain, cohort=cohort,
                            field_expected=len(subset), scientific_scope='INFLUENCE_NOT_BIOLOGICAL_REPLICATES'))
    calculated = {h['hypothesis_id']: h for h in tables['HYPOTHESES']}
    for unit in plan['roster']:
        for model in plan['configuration']['models']:
            if (root/'parts'/unit['key']/model/'commit.json').is_file(): continue
            observed = root/'parts'/unit['key']/'observed/part.json'
            why = read(observed)['metadata'].get('reason') if observed.is_file() else 'INPUT_NOT_AVAILABLE'
            tables['SIMULATION_SUMMARY'].append(datum('conditional_reference', None, 'dimensionless',
                reason=why or 'PRIMARY_POPULATION_UNAVAILABLE', state='NOT_RUN',
                B_requested=plan['configuration']['B'], B_completed=0, model=model,
                scene_id=unit['scene_id'], target=unit['target'], unit_key=unit['key'],
                analysis_group=unit['analysis_group'], domain='COMMON_ROI'))
    family = []
    for h in plan['hypotheses']:
        result = calculated.get(h['hypothesis_id'])
        if result is None:
            reason = ('EXPLORATORY_NO_FORMAL_TEST' if plan['configuration']['mode'] != 'FORMAL_CONDITIONAL' else
                      'INSUFFICIENT_MONTE_CARLO_RESOLUTION' if plan['configuration']['B'] < plan['minimum_formal_B'] else
                      'INPUT_OR_RADIUS_UNAVAILABLE')
            result = dict(h, p_value=None, state='NOT_RUN', reason=reason)
        family.append(result)
    tables['HYPOTHESES'] = holm(family)
    order = lambda r: tuple(str(r.get(k, '')) for k in ('scene_id', 'analysis_group', 'target', 'domain',
        'population', 'representative', 'object_key', 'target_channel', 'metric', 'model', 'radius_um', 'map_size_um', 'iy', 'ix'))
    for name in TABLES:
        tables[name].sort(key=order)
    meta = dict(scenes=len(plan['scene_ids']), expected_units=len(plan['roster']),
        source_scene_count=plan['source_scene_count'],
        ready_units=sum(r['state'] == 'READY' for r in plan['roster']),
        included_scenes=len(set(plan['scene_ids']) & set(plan['cohort']['included_scenes'])),
        input_objects=sum(read(root/'inputs'/key/'input.json').get('objects', {}).get('rows', 0)
                          for key in plan['inputs'] if read(root/'inputs'/key/'input.json').get('objects')),
        formal_family_size=len(family), minimum_formal_B=plan['minimum_formal_B'],
        requested_B=plan['configuration']['B'], mode=plan['configuration']['mode'],
        completion_scope='ALL_EXPECTED_UNITS_ADDRESSED_NOT_ALL_METRICS_NUMERIC',
        main_density_numeric=sum(r.get('metric') == 'density' and r.get('domain') == 'COMMON_ROI'
            and r.get('population', 'COUNTING') == 'COUNTING' and r.get('representative', 'anchor') == 'anchor'
            and r.get('value') is not None for r in fields),
        tables={n: len(tables[n]) for n in TABLES})
    return tables, meta
