"""Read-only project projections of one F04 book. Changing a cohort only selects fields."""
from collections import Counter, defaultdict
from math import fsum

from .article_qc_math import (
    DONORS, amount, bits, compare, donor_state, eligible, finite, keep, measure, paired_summary,
    percentile, photons, rule_state,
)


def rank_value(reader,field,target,obj):
    ch = field['channels'][target]
    mode = (ch['acquisition'] or {}).get('fingerprint')
    ref = reader.references.get((field['animal'],target,mode))
    if not obj['core']:
        return None,'OUTSIDE_CORE'
    if not finite(obj['q_net']) or obj['background'].get('state')!='OBSERVED':
        return None,'BACKGROUND_UNAVAILABLE'
    if obj['digital_endpoint_fraction']!=0:
        return None,'DIGITAL_ENDPOINT_OR_UNKNOWN'
    if reader.result['excluded_check_czi'] is None:
        return None,'CHECK_SPLIT_UNKNOWN'
    if not mode or ref and ref.get('incomplete_modes'):
        return None,'ACQUISITION_ROSTER_INCOMPLETE'
    if ref is None or not ref['qualified']:
        return None,'REFERENCE_BELOW_MINIMUM'
    role='APPLY'
    if field['source'] in ref['fit']:
        role='FIT' if eligible(obj) else 'FIT_SOURCE_ONLY'
    return percentile(obj['q_net'],ref),role


def summary(reader,animal,target,region,domain,rule,donor_rule,z_min,margin,boundary=lambda:None):
    populations = {}
    for cohort in ('ALL','QC'):
        fields = reader.fields(animal,cohort)
        boundary()
        pop = compare(fields,target,region,domain,rule,donor_rule,z_min,margin,boundary)
        selected = reader.result['cohorts'][animal]['selected']
        if cohort == 'QC' and selected is None:
            pop['status'] = 'WAIT_QC_REVIEW'
        elif cohort == 'QC' and not selected:
            pop['status'] = 'CONFIRMED_EMPTY'
        else:
            pop['status'] = 'OBSERVED' if pop['measured'] else 'NO_PAIRED_FIELDS'
        populations[cohort] = pop
    return populations


def factorial(reader,animal,cohort,target,region,domain,rule,donor_rule,z_min,margin,boundary=lambda:None):
    fields = reader.fields(animal,cohort)
    target_filter = rule if rule!='ALL' else 'UNION_4'
    donor_filter = donor_rule if donor_rule!='ALL' else 'UNION_4'
    combinations = [('ALL','ALL'),(target_filter,'ALL')]
    if target in DONORS and domain in ('DONOR_UNION','HISTORICAL_RESIDUAL'):
        combinations.extend([('ALL',donor_filter),(target_filter,donor_filter)])
    paired = [[] for _ in combinations]
    reasons = Counter()
    for f in fields:
        boundary()
        rows = [measure(f,target,region,domain,t,d,z_min,margin) for t,d in combinations]
        missing = {row['reason'] for row in rows if row['reason']}
        if missing:
            reasons.update(sorted(missing))
        else:
            for samples,row in zip(paired,rows):
                samples.append((f['scene'],row))
    return [(t,d,paired_summary(samples,len(fields),reasons))
            for (t,d),samples in zip(combinations,paired)]


def by_mode(reader,animal,cohort,target,rule,z_min,margin,boundary=lambda:None):
    groups = defaultdict(list)
    for f in reader.fields(animal,cohort):
        boundary()
        ch = f['channels'][target]
        mode = (ch['acquisition'] or {}).get('fingerprint')
        ids = {o['id'] for o in ch['objects'] if keep(bits(o,z_min,margin),rule)}
        groups[mode].append(photons(ch,ids))
    rows = []
    for mode,raw in sorted(groups.items(),key=lambda item:str(item[0])):
        windows = [r for r in raw if r['q_window'] is not None]
        masks = [r for r in raw if r['J_mask'] is not None and r['V_mask'] is not None]
        contributions = [r for r in masks if r['mask_contribution'] is not None]
        def pooled(samples, signal, volume):
            if not mode:
                return None
            return amount(fsum(r[signal] for r in samples), fsum(r[volume] for r in samples))
        ref = reader.references.get((animal,target,mode),{})
        rows.append(dict(mode=mode, expected=len(raw), measured=sum(r['q_window'] is not None for r in masks),
                         window_fields=len(windows), mask_fields=len(masks),
                         contribution_fields=len(contributions),
                         q_window=pooled(windows,'J_window','V_window'), q_mask=pooled(masks,'J_mask','V_mask'),
                         contribution=pooled(contributions,'J_mask','V_window'), n_ref=ref.get('n'),
                         ref_fields=ref.get('fields'),fit=ref.get('fit'),qualified=ref.get('qualified')))
    return rows


def diagnostic_addresses(diagnostics, selection):
    """Sorted (scene, original ID) pairs on the selected observed support."""
    key, value = selection
    groups = diagnostics['addresses']
    if isinstance(key, int):
        return groups.get((key, value), [])
    return sorted(address for pattern, group in groups.items() if rule_state(pattern, key) == value
                  for address in group)


def donor_link(obj, donor, retained, in_union):
    if not donor:
        return None
    label = (obj.get('at_anchor') or {}).get(donor)
    evidence = obj.get('donor_evidence', 'FIELD_TABLE')
    state = donor_state(obj,donor,retained,in_union=in_union)
    return dict(target=donor, id=label, state=state, evidence=evidence,
                kept=retained[label] if state=='DONOR' else None)


def object_evidence(reader, field, target, region, domain, rule, donor_rule,z_min,margin):
    m = measure(field,target,region,domain,rule,donor_rule,z_min,margin)
    before = set(m['before']) if m['before'] is not None else None
    after = set(m['after'] if m['after'] is not None else m.get('resolved_after',[]))
    unresolved = set(m.get('unresolved_ids',[]))
    donor = DONORS.get(target)
    retained = {o['id']:keep(bits(o,z_min,margin),donor_rule)
                for o in field['channels'][donor]['objects']} if donor else {}
    rows = []
    for obj in field['channels'][target]['objects']:
        rank,status = rank_value(reader,field,target,obj)
        member = None if before is None else obj['id'] in before
        rows.append(dict(object=obj,before=member,donor=donor_link(obj,donor,retained,domain=='DONOR_UNION' and member),
                         after=None if before is None or obj['id'] in unresolved else obj['id'] in after,
                         rank=rank,rank_status=status,
                         flags=bits(obj,z_min,margin)))
    return rows
