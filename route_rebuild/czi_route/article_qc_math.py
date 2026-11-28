"""F04 object diagnostics and photometry on addressed, acquired supports."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from math import ceil, fsum, isclose, isfinite

from .analysis_contracts import require
from .article_domain_math import DONORS, density

RULES = ('GEOMETRY_FRAGMENTED', 'LOW_AXIAL_SUPPORT', 'LOW_CONTRAST', 'LOW_MARGIN')
POLICIES = ('ALL', 'UNION_4', 'COMPLETE_DIAGNOSTICS', *RULES)
STATES = {'TRUE', 'FALSE', 'UNKNOWN'}
FORMULA = 'compass.article-qc-native-photometry/1'
RANK = 'relative_raw_percentile/1'


def finite(value):
    return type(value) in (int, float) and isfinite(value)


def close(a, b):
    return isclose(a, b, rel_tol=2e-8, abs_tol=2e-5)


def bits(obj, z_min=3, margin='ARCHIVED'):
    require(z_min in (2, 3, 4) and margin in ('ARCHIVED', 'DIRECT'), 'ARTICLE_QC_PROFILE')
    states = [obj['rules'][r] for r in RULES]
    if obj['z'] is not None:
        states[1] = 'TRUE' if len(set(obj['z'])) < z_min else 'FALSE'
    else:
        states[1] = 'UNKNOWN'
    if margin == 'DIRECT':
        states[3] = (obj.get('direct_margin') or {}).get('state', 'UNKNOWN')
    require(all(v in STATES for v in states), 'ARTICLE_QC_STATE')
    known = sum(1 << i for i, v in enumerate(states) if v != 'UNKNOWN')
    defects = sum(1 << i for i, v in enumerate(states) if v == 'TRUE')
    return defects, known


def keep(mask, policy):
    flags, known = mask
    if policy == 'ALL':
        return True
    if policy == 'UNION_4':
        return flags == 0
    if policy == 'COMPLETE_DIAGNOSTICS':
        return flags == 0 and known == 15
    return not flags & (1 << RULES.index(policy))


def amount(j, v):
    return j / v if j is not None and v is not None and v > 0 else None


def photons(ch, include=None):
    """Occupancy uses all contributing masks including anchors outside the window."""
    w = ch['window']
    jw, vw = w.get('J_raw'), w.get('V_um3')
    observable = ch.get('raw_state') in (None,'OBSERVED')
    jw = jw if observable and finite(jw) else None
    vw = vw if finite(vw) and vw >= 0 else None
    if vw == 0 and jw != 0:
        jw = None
    rows = [o for o in ch['objects'] if include is None or o['id'] in include]
    measured = []
    if observable:
        for obj in rows:
            r = obj.get('core_raw') or {}
            j, v = r.get('J_raw'), r.get('V_um3')
            if finite(j) and finite(v) and (v > 0 or v == 0 and j == 0):
                measured.append((j, v))
    valid = len(measured) == len(rows) and (bool(rows) or observable and jw is not None and vw is not None)
    jm = fsum(j for j, _ in measured) if valid else None
    vm = fsum(v for _, v in measured) if valid else None
    return dict(J_window=jw, V_window=vw, q_window=amount(jw,vw), J_mask=jm, V_mask=vm,
                q_mask=amount(jm,vm), mask_contribution=amount(jm,vw), occupancy=amount(vm,vw),
                measured=len(measured), expected=len(rows))


def eligible(o):
    return (o['core'] and o['complete'] is True and keep(bits(o), 'UNION_4')
            and o['background'].get('state') == 'OBSERVED' and finite(o.get('q_net'))
            and o.get('digital_endpoint_fraction') == 0)


def split_sources(sources, excluded):
    ordered = sorted(set(sources) - set(excluded))
    return ordered[:ceil(len(ordered) / 3)]


def rank_reference(samples):
    values = sorted(x for _, x in samples)
    fields = len({scene for scene, _ in samples})
    return dict(n=len(values), fields=fields, qualified=len(values) >= 50 and fields >= 3, values=values)


def percentile(x, reference):
    if not finite(x) or not reference or not reference['qualified']:
        return None
    values = reference['values']
    return 50 * (bisect_left(values, x) + bisect_right(values, x)) / len(values)


def donor_state(obj, donor, roster, *, in_union=False):
    """Interpret the sampled label against the original IDs of the same field and channel."""
    value = (obj.get('at_anchor') or {}).get(donor)
    if not obj['core']:
        return 'CONFLICT' if in_union else 'OUTSIDE_CORE'
    if value is None or obj.get('donor_evidence')=='OUTSIDE_SHARED_SUPPORT':
        return 'UNKNOWN'
    if type(value) is not int or value < 0:
        return 'CONFLICT'
    if value == 0:
        return 'CONFLICT' if in_union else 'BACKGROUND'
    return 'DONOR' if value in roster else 'CONFLICT'


def measure(field, target, region, domain, target_policy='UNION_4', donor_policy='ALL', z_min=3, margin='ARCHIVED'):
    """Retain addressable before/after IDs even when only a denominator is missing."""
    ch = field['channels'][target]
    row = ch['domains'].get(region+'|'+domain, {})
    ids, v0 = row.get('ids'), row.get('V')
    if ids is None:
        why=row.get('status','DOMAIN_UNAVAILABLE')
        if why in ('OBSERVED','VALID_EMPTY'):
            why='FIELD_IDS_MISSING'
        return dict(reason=why, before=None, after=None, V0=v0, V=None,
                    masks={}, unknown=None)
    require(len(ids)==len(set(ids)), 'ARTICLE_COUNT_IDS')
    pool = {o['id']: o for o in ch['objects']}
    masks = {i: bits(pool[i],z_min,margin) for i in ids}
    after = [i for i in ids if keep(masks[i],target_policy)]
    partial = {}
    volume = v0
    reason = None if v0 is not None else 'VOLUME_UNAVAILABLE'
    if reason and row.get('status') not in (None, 'OBSERVED', 'VALID_EMPTY'):
        reason = row['status']
    if donor_policy != 'ALL' and domain in ('DONOR_UNION','HISTORICAL_RESIDUAL'):
        donor = DONORS[target]
        donor_objects = field['channels'][donor]['objects']
        roster = {o['id'] for o in donor_objects}
        retained = {o['id'] for o in donor_objects if keep(bits(o,z_min,margin),donor_policy)}
        anchor_reason = None
        if domain == 'DONOR_UNION':
            # Each addressed anchor of a donor union must have a positive, registered donor ID.
            states = {i:donor_state(pool[i],donor,roster,in_union=True) for i in after}
            unresolved = [i for i,state in states.items() if state != 'DONOR']
            after = [i for i,state in states.items() if state=='DONOR' and pool[i]['at_anchor'][donor] in retained]
            if unresolved:
                anchor_reason = 'DONOR_ANCHOR_CONFLICT' if 'CONFLICT' in states.values() else 'DONOR_ANCHOR_UNKNOWN'
                partial = dict(resolved_after=after, unresolved_ids=unresolved)
                after = None
        removed = roster - retained
        if removed and v0 is not None:
            volumes = ch.get('donor_volumes',{}).get(region)
            if volumes is None:
                volume, reason = None, 'DONOR_ID_VOLUMES_MISSING'
            else:
                removed_v = fsum(volumes.get(str(i),0.) for i in removed)
                volume = v0 + (removed_v if domain == 'HISTORICAL_RESIDUAL' else -removed_v)
                require(volume >= 0 or close(volume,0), 'ARTICLE_VOLUME')
                volume = max(0.,volume)
        reason = anchor_reason or reason
    return dict(before=ids, after=after, V0=v0, V=volume, reason=reason, masks=masks, **partial,
                unknown=sum(flags==0 and known!=15 for flags,known in masks.values()))


def paired_summary(observations, expected, reasons):
    """One baseline and one outcome over exactly the supplied paired fields."""
    before_v, after_v, combinations = [], [], Counter()
    n0 = n = unknown_after = 0
    for scene, m in observations:
        n0 += len(m['before'])
        n += len(m['after'])
        before_v.append(m['V0'])
        after_v.append(m['V'])
        combinations.update(m['masks'].values())
        unknown_after += sum(m['masks'][i][1] != 15 for i in m['after'])
    v0, v = fsum(before_v), fsum(after_v)
    before = [n0, v0, density(n0, v0)] if observations else [None]*3
    after = [n, v, density(n, v)] if observations else [None]*3
    delta = [y-x if x is not None and y is not None else None for x,y in zip(before,after)]
    unknown_any = sum(count for (_,known),count in combinations.items() if known != 15)
    return dict(before=before, after=after, delta=delta, measured=len(observations), expected=expected,
                fields=[scene for scene,_ in observations], reasons=dict(reasons),
                combinations=dict(combinations), unknown_any=unknown_any, unknown_after=unknown_after,
                unknown=sum(count for (flags,known),count in combinations.items() if flags == 0 and known != 15),
                unknown_fraction=amount(unknown_any,n0))


def rule_state(pattern, rule):
    flags, known = pattern
    bit = 1 << RULES.index(rule)
    return 'UNKNOWN' if not known & bit else 'TRUE' if flags & bit else 'FALSE'


def compare(fields, target, region, domain, target_policy='UNION_4', donor_policy='ALL', z_min=3,
            margin='ARCHIVED', boundary=lambda:None):
    observations, reasons, masks = [], Counter(), Counter()
    expected = diagnostic_fields = 0
    addresses = defaultdict(list)
    for field in fields:
        boundary()
        expected += 1
        m = measure(field,target,region,domain,target_policy,donor_policy,z_min,margin)
        if m['before'] is not None:
            diagnostic_fields += 1
            masks.update(m['masks'].values())
            for obj_id,pattern in m['masks'].items():
                addresses[pattern].append((field['scene'],obj_id))
        if m['reason']:
            reasons[m['reason']] += 1
        else:
            observations.append((field['scene'],m))
    result = paired_summary(observations,expected,reasons)
    for group in addresses.values():
        group.sort()
    rules, by_state = {}, {}
    for i,rule in enumerate(RULES):
        bit = 1 << i
        present = sum(count for (flags,_),count in masks.items() if flags & bit)
        known = sum(count for (_,known_bits),count in masks.items() if known_bits & bit)
        rules[rule] = (present, known-present, masks.total()-known)
        by_state[rule] = {}
        for pattern,group in addresses.items():
            state = rule_state(pattern,rule)
            address = group[0]
            if state not in by_state[rule] or address < by_state[rule][state]:
                by_state[rule][state] = address
    result['diagnostics'] = dict(fields=diagnostic_fields, anchors=masks.total(),
                                 combinations=dict(masks), rules=rules, examples=by_state, addresses=dict(addresses))
    return result
