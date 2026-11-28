"""Independent, three-valued evidence for scenario object exclusions."""
from __future__ import annotations

from .analysis_contracts import check_binding, identity, require, sealed, verify_sealed
from .analysis_dataset_math import number
from .analysis_qc import P16

SCHEMA = 'compass.segmentation-risk-profile/1'
FEATURES = ('GEOMETRY_FRAGMENTED', 'LOW_AXIAL_SUPPORT', 'ASSEMBLY_AMBIGUOUS',
            'SIZE_REFERENCE_OUTLIER', 'LOW_CONTRAST', 'LOW_MARGIN', 'FLOW_WARNING')
PRIORITY = ('P16_BAD', *FEATURES, 'CENSORED')
RULES = {
    'GEOMETRY_FRAGMENTED': ('fraction', P16['largest_component_fraction_min']),
    'LOW_AXIAL_SUPPORT': ('acquired_planes', 3),
    'ASSEMBLY_AMBIGUOUS': ('candidate_degree', 1),
    'SIZE_REFERENCE_OUTLIER': ('µm³ / µm', None),
    'LOW_CONTRAST': ('contrast', P16['raw_operational_contrast_min']),
    'LOW_MARGIN': ('logit − threshold', 0.),
    'FLOW_WARNING': ('declared diagnostic', None),
}


def profile(features, *, reference=None):
    features = tuple(features)
    require(features and len(set(features)) == len(features) and set(features) <= set(FEATURES),
            'SCENARIO_RISK_PROFILE', 'Выберите известные правила признаков риска.')
    return validate(sealed(dict(schema=SCHEMA, rules=[f for f in FEATURES if f in features],
        thresholds=RULES, reference=reference, use='SENSITIVITY_ONLY', CHECK_used_to_select=False)))


def validate(value):
    verify_sealed(value, SCHEMA)
    rules=value['rules']
    require(rules and rules==[f for f in FEATURES if f in rules]
        and identity(value['thresholds'])==identity(RULES)
        and value['use']=='SENSITIVITY_ONLY' and value['CHECK_used_to_select'] is False,
        'SCENARIO_RISK_PROFILE', 'Изменились закреплённые правила риска.')
    ref=value.get('reference')
    if ref:
        verify_sealed(ref,'compass.segmentation-size-reference/1')
        require(ref['role'] in ('TRAIN','CALIBRATION') and ref.get('sources')
            and ref.get('project_id') and ref.get('CHECK_used_to_select') is False,
            'SCENARIO_RISK_REFERENCE','Нужен закреплённый референс TRAIN или calibration.')
        for pin in ref['sources']:check_binding(pin)
        for bounds in ref['bounds'].values():
            require(set(bounds) <= {'volume_um3','axis_X_um','axis_Y_um','axis_Z_um'} and bounds
                and all(len(v)==2 and all(number(x) for x in v) and 0<=v[0]<=v[1]
                        for v in bounds.values()),
                'SCENARIO_RISK_REFERENCE','Некорректные физические границы референса.')
    return value


def _feature(name,value,state,reason=None,threshold=None):
    unit,default=RULES[name]
    return dict(feature_id=name,value=value,threshold=default if threshold is None else threshold,unit=unit,
        state='TRUE' if state is True else 'FALSE' if state is False else 'UNKNOWN',
        reason=reason if state is None else None)


def evidence(row, *, assembly=None, reference=None):
    """Evaluate declared evidence only. Missing evidence remains three-valued."""
    context=row['context'];qc=row.get('P16_evidence') or {};complete=row.get('observed_complete') is True
    g=row.get('largest_component_fraction_6')
    known=complete and number(g) and 0<=g<=1
    yield _feature('GEOMETRY_FRAGMENTED',g,g<RULES['GEOMETRY_FRAGMENTED'][1] if known else None,
                   'OBJECT_CENSORED_OR_GEOMETRY_UNKNOWN')
    z=context.get('occupied_source_z')
    known=isinstance(z,list) and bool(z) and all(type(k) is int for k in z) and len(set(z))==len(z)
    yield _feature('LOW_AXIAL_SUPPORT',len(z) if known else None,len(z)<3 if known else None,
                   'ACQUIRED_Z_OCCUPANCY_UNAVAILABLE')
    degree=assembly.get(row['id']) if assembly is not None else None
    yield _feature('ASSEMBLY_AMBIGUOUS',degree,degree>1 if type(degree) is int else None,
                   'BOUND_ASSEMBLY_GRAPH_UNAVAILABLE')
    bounds=(reference or {}).get('bounds',{}).get(row['target'])
    axes=context.get('dimensions_xyz_um') or [None]*3
    size=dict(zip(('volume_um3','axis_X_um','axis_Y_um','axis_Z_um'),[context.get('volume_um3'),*axes]))
    known=bool(complete and bounds and all(number(size[k]) for k in bounds))
    yield _feature('SIZE_REFERENCE_OUTLIER',size,any(not (lo<=size[k]<=hi) for k,(lo,hi) in bounds.items())
                   if known else None,'FROZEN_SIZE_REFERENCE_OR_COMPLETE_OBJECT_UNAVAILABLE',bounds)
    contrast=qc.get('contrast')
    known=complete and number(contrast) and number(row.get('background_median'))
    yield _feature('LOW_CONTRAST',contrast,contrast<1. if known else None,
                   row.get('background_reason') or 'BOUND_RAW_CONTRAST_UNAVAILABLE')
    margin=qc.get('logit_minus_threshold_median')
    known=complete and row['P16']!='UNKNOWN' and number(margin) and bool(qc.get('diagnostics_id'))
    yield _feature('LOW_MARGIN',margin,margin<0. if known else None,'BOUND_XY_LOGIT_MARGIN_UNAVAILABLE')
    flow=qc.get('flow_warning')
    yield _feature('FLOW_WARNING',qc.get('original_YX_flow_error'),flow if type(flow) is bool else None,
                   qc.get('flow_reason') or 'VERSIONED_FLOW_RULE_UNAVAILABLE')


def exclusion(row, features, recipe):
    selected=recipe.get('risk')
    states={f['feature_id']:f['state'] for f in features}
    rules=selected['rules'] if selected else ()
    truth=[k for k in rules if states[k]=='TRUE']
    unknown=[k for k in rules if states[k]=='UNKNOWN']
    reasons=set(truth)
    if recipe['p16']=='DROP_P16_BAD':
        if row['P16']=='BAD':reasons.add('P16_BAD')
        if row['P16']=='UNKNOWN':unknown.append('P16_BAD')
    if recipe['censor']=='DROP_CONFIRMED_CENSORED':
        if row.get('censored') is True:reasons.add('CENSORED')
        elif row.get('observed_complete') is not True:unknown.append('CENSORED')
    ordered=[f for f in PRIORITY if f in reasons]
    return dict(removed=bool(ordered),reasons=ordered,first_reason=ordered[0] if ordered else None,
                unknown=unknown,risk_state='TRUE' if truth else 'UNKNOWN' if any(
                    states[k]=='UNKNOWN' for k in rules) else 'FALSE')
