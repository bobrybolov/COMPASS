"""Review priorities for AF488. These measurements do not classify objects or scenes."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from math import floor, isclose, isfinite

from .analysis_contracts import RouteError, identity, sealed


FEATURES = {
    'density': ('LOW_AF488_DENSITY_TAIL', 'DENSITY', -1),
    'contrast': ('LOW_RAW_CONTRAST_TAIL', 'RAW', 1),
    'raw_range': ('NARROW_RAW_RANGE_TAIL', 'RAW', -1),
    'fragmentation': ('FRAGMENTATION_TAIL', 'GEOMETRY', 1),
}
PROFILE = sealed(dict(schema='compass.analysis-af488-triage-profile/1', target='488_soma',
                      contrast_threshold=1., component_threshold=.8, minimum_objects=5,
                      minimum_coverage=.8, minimum_scenes=20, tail=.9,
                      rank='EMPIRICAL_MIDRANK', reference='ALL_EXPECTED',
                      comparison=['generation', 'acquisition_family', 'route', 'assembly',
                                  'spacing_zyx_um', 'core_planes', 'registered_anatomy'],
                      features={name:list(spec) for name,spec in FEATURES.items()}))
DIRECT = ('QC_FAIL', 'VALID_EMPTY_MASK', 'ZERO_CORE_ANCHORS', 'LOW_OBJECT_SUPPORT',
          'MANUAL_REVIEW', 'EVIDENCE_CHANGED')


def number(value):
    return type(value) in (int, float) and isfinite(value)


def comparison_group(unit, profiles):
    grid = unit.get('grid') or {}
    spacing, core = grid.get('spacing_zyx_um'), grid.get('core_source_z')
    family = (unit.get('native') or {}).get('acquisition_family') or profiles.get('acquisition_family')
    group = dict(generation=unit.get('generation_id'), acquisition_family=family,
                 route=unit.get('route'), assembly=unit.get('profile_sha256'),
                 spacing_zyx_um=spacing, core_planes=len(core or []))
    if not all(group.values()):
        return None
    registration = profiles.get('anatomical_registration')
    if registration:
        from .analysis_registration import map_point
        try:
            registered = map_point(grid['origin_xyz_um'], unit, registration)
        except (RouteError, KeyError, TypeError, ValueError):
            return None
        if registered['reason'] or not registered.get('anatomy'):
            return None
        group.update(anatomy=registered['anatomy'], side=registered.get('side'),
                     registration_id=registered['profile_id'])
    return group


def object_fraction(objects, n_anchor, value, threshold):
    measured = [(v, row['id']) for row in objects if number(v := value(row))]
    low = sorted((v, object_id) for v, object_id in measured if v < threshold)
    n, total = len(measured), len(objects)
    reason = ('OBJECT_MEASUREMENT_MISSING' if not n else
              'TOO_FEW_MEASURED_OBJECTS' if n < PROFILE['minimum_objects'] else
              'LOW_COMPLETE_OBJECT_COVERAGE' if n / total < PROFILE['minimum_coverage'] else None)
    return dict(value=len(low)/n if n else None, numerator=len(low) if n else None,
                denominator=n, complete_objects=total, coverage_complete=n/total if total else None,
                coverage_anchors=n/n_anchor if n_anchor else None, reason=reason,
                objects=[dict(id=object_id, value=v) for v, object_id in low])


def scene_features(unit, geometry, qc, objects, whole_raw=None, *, profiles=None, raw_reason=None):
    grid = unit.get('grid') or {}
    core = grid.get('core_source_z') or []
    anchors = [row for row in objects if row.get('anchor_in_core') is True]
    complete = [row for row in anchors if row.get('observed_complete') is True]
    censored = sum(row.get('observed_complete') is False for row in anchors)
    boundary = sum('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT' in row.get('flags', ()) for row in anchors)
    n = qc.get('N_anchor')
    if n is None:
        n = geometry.get('N_anchor')
    volume = geometry.get('V_full_um3')
    rho = 1e9*n/volume if number(n) and n >= 0 and number(volume) and volume > 0 else None
    known_observability = len(complete) + censored

    depth = {}
    if core and n is not None:
        depth = dict.fromkeys(core, 0)
        origin, pitch = grid['origin_xyz_um'][2], grid['spacing_zyx_um'][0]
        for row in anchors:
            point = (row.get('context') or {}).get('anchor_xyz_um')
            if not point or not number(point[2]):
                continue
            z = floor((point[2]-origin)/pitch)
            if z in depth:
                depth[z] += 1

    raw = whole_raw or {}
    p10, p95, v_raw = raw.get('P10'), raw.get('P95'), raw.get('V_um3')
    delta = None
    if number(p10) and number(p95) and p95 >= p10:
        if number(volume) and volume > 0 and number(v_raw) and isclose(v_raw, volume, rel_tol=1e-9, abs_tol=1e-8):
            delta = p95-p10
        else:
            raw_reason = 'RAW_CORE_SUPPORT_MISMATCH'
    measures = dict(
        density=dict(value=rho, numerator=n, denominator=volume, unit='objects/mm3',
                     reason=None if rho is not None else 'CORE_DENSITY_UNAVAILABLE'),
        contrast=object_fraction(complete, n, lambda row: (row.get('QC') or {}).get('contrast'),
                                 PROFILE['contrast_threshold']),
        raw_range=dict(value=delta, P10=p10, P95=p95, denominator=v_raw, unit=raw.get('unit'),
                       reason=None if delta is not None else (raw_reason or 'NATIVE_RAW_NOT_AVAILABLE')),
        fragmentation=object_fraction(complete, n, lambda row: row.get('largest_component_fraction_6'),
                                      PROFILE['component_threshold']))
    return dict(group=comparison_group(unit, profiles or {}), measures=measures,
                volume_um3=volume, core_source_z=core, context_source_z=grid.get('context_source_z'),
                acquired_source_z=(unit.get('native') or {}).get('source_z'), N_complete=len(complete),
                N_boundary=boundary if known_observability else None,
                N_censored=censored if known_observability else None,
                N_observability=known_observability,
                censored_fraction=censored/known_observability if known_observability else None,
                depth=[dict(source_z=z, N_anchor=count) for z, count in depth.items()],
                depth_unlocated=n-sum(depth.values()) if number(n) and depth else None)


def rank_scenes(rows):
    """Annotate per-feature midranks on the full, deduplicated source roster."""
    groups = defaultdict(list)
    for row in rows:
        row['relative_flags'] = []
        for unit in row['priority_units']:
            triage = unit.get('triage')
            if not triage:
                continue
            group = triage['group']
            for name, measure in triage['measures'].items():
                for key in ('rank','rank_reason','comparable_scenes','queue_flag'):
                    measure.pop(key,None)
                if measure['reason']:
                    continue
                if not group:
                    measure['rank_reason'] = 'COMPARISON_GROUP_UNREGISTERED'
                elif 'PRIORITY_INPUT_ERROR' not in row['flags']:
                    groups[(identity(group), name)].append((row, measure))

    for (_, name), members in groups.items():
        flag, _, direction = FEATURES[name]
        scene_counts = Counter(row['scene_id'] for row, _ in members)
        unique = [(row, measure) for row, measure in members if scene_counts[row['scene_id']] == 1]
        values = sorted(measure['value']*direction for _, measure in unique)
        for row, measure in members:
            measure['comparable_scenes'] = len(values)
            if scene_counts[row['scene_id']] != 1:
                measure['rank_reason'] = 'MULTIPLE_SCENE_VARIANTS'
            elif len(values) < PROFILE['minimum_scenes']:
                measure['rank_reason'] = 'COMPARISON_GROUP_TOO_SMALL'
            else:
                x = measure['value']*direction
                rank = (bisect_left(values, x)+bisect_right(values, x))/(2*len(values))
                measure['rank'] = rank
                if rank >= PROFILE['tail']:
                    measure['queue_flag'] = flag
                    row['relative_flags'].append(flag)

    for row in rows:
        row['relative_flags'] = sorted(set(row['relative_flags']))
        classify(row)
    return rows


def classify(row):
    flags = set(row['flags'])
    direct = [flag for flag in DIRECT if flag in flags]
    relative = row.get('relative_flags', [])
    families = sorted({family for flag, family, _ in FEATURES.values() if flag in relative})
    severity = max((measure['rank'] for unit in row['priority_units']
                    for measure in (unit.get('triage') or {}).get('measures', {}).values()
                    if measure.get('queue_flag')), default=None)
    level = ('BLOCKED' if 'PRIORITY_INPUT_ERROR' in flags else
             'DIRECT' if direct else 'RELATIVE' if relative else 'NONE')
    row['queue'] = dict(level=level, reasons=direct+relative, families=families, rank=severity)
    row['candidate'] = level in ('DIRECT', 'RELATIVE')


def priority_key(row):
    q = row['queue']
    level = {'BLOCKED': 0, 'DIRECT': 1, 'RELATIVE': 2, 'NONE': 3}[q['level']]
    direct = min((DIRECT.index(flag) for flag in q['reasons'] if flag in DIRECT), default=len(DIRECT))
    return level, direct, -len(q['families']), -(q['rank'] or 0.), row['scene_id']


def queue_snapshot(cohort, evidence):
    ordered = sorted(evidence, key=priority_key)
    return sealed(dict(schema='compass.analysis-af488-review-queue/1', profile=PROFILE,
                       baseline_cohort_id=cohort['id'], plan_id=cohort['plan_id'],
                       roster=sorted(row['scene_id'] for row in ordered),
                       required=[row['scene_id'] for row in ordered if row['candidate']],
                       blocked=[row['scene_id'] for row in ordered if row['queue']['level']=='BLOCKED'],
                       diagnostics_sha256=identity([(row['scene_id'], row['queue'], row['evidence'],
                           [unit['triage'] for unit in row['priority_units']]) for row in ordered]),
                       evidence_ids={row['scene_id']: row['evidence_id'] for row in ordered}))
