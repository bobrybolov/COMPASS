"""AQ01: numerical evidence and a deterministic queue, not exclusion decisions.

Inputs have already been mapped to the acquired measurement lattice by an
admitted source reader. This module does not read labels, W, logits or CHECK.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from fractions import Fraction
import math
from statistics import median

import numpy as np
from scipy.spatial import cKDTree

from .analysis_contracts import require, sealed, verify_sealed
from .core import identity
from .analysis_anatomical_qc_contracts import (
    EVIDENCE, QUEUE, REASONS, GEOMETRY_STATES, number, sha, nonempty,
    validate_profile, validate_scope, check_scope_profile, compatible_grid,
    threshold_voxels, ordered_bindings, lattice_index,
)

# Use explicit nulls, rather than manufacturing low contrast or zero volume.
MEASURES = {
    'N_anchor':'records', 'N_intersect':'IDs', 'N_complete':'records',
    'N_censored':'records', 'N_anchor_only':'records',
    'V_core_um3':'um3', 'V_mask_core_um3':'um3', 'U':'1', 'rho':'records/mm3',
    'G':'records', 'S':'1', 'F':'1', 'K':'records', 'L':'1',
    'coverage_complete':'1', 'coverage_anchors':'1', 'C_median':'1',
    'q_raw_median':'ADU', 'q_net_median':'ADU', 'RAW_range':'ADU',
}
NATIVE_AUTHORITIES = ('VERIFIED_NATIVE_SOURCE', 'VERIFIED_COMMITTED_NATIVE',
                      'VERIFIED_ARCHIVED_NATIVE_FORMULA')


def finite_or_none(value):
    return float(value) if number(value) else None


def measure(value, unit, *, numerator=None, denominator=None, reason=None, **extra):
    require(value is None or number(value), 'ANATOMICAL_QC_NUMBER', 'Неконечная метрика.')
    require(value is not None or nonempty(reason), 'ANATOMICAL_QC_NUMBER', 'У пропуска нужна причина.')
    return dict(value=value, unit=unit, numerator=numerator, denominator=denominator,
                state='NOT_AVAILABLE' if value is None else 'VALID_ZERO' if value == 0 else 'OBSERVED',
                reason=reason if value is None else None, **extra)


def fraction(n, d, reason):
    return measure(n/d if d else None, '1', numerator=n, denominator=d,
                   reason=reason if not d else None)


def source_address(source_sha256, selectors, *, kind='CZI'):
    """The source identity, never the displayed filename or a model input SHA."""
    require(kind in ('CZI','SYNTHETIC') and sha(source_sha256)
            and isinstance(selectors,dict) and all(isinstance(k,str) and len(k)==1 and k.isupper()
                                                   and k not in 'XYZCMA' and type(v) is int and v >= 0
                                                   for k,v in selectors.items()),
            'ANATOMICAL_QC_SOURCE_ADDRESS', 'Нет точного исходного SHA/selector.')
    return dict(kind=kind, sha256=source_sha256, selectors=deepcopy(selectors))


def photometry(raw, background, *, eligible_geometry, authority=None, source_sha256=None,
               reason=None, archived_contrast=None, unit=None, acquisition_family=None):
    """Measure a local native contrast or validate a historically computed scalar.

    Only a *source reader* that checked the frozen native/committed inputs may
    declare an authority. A compact historical scalar lacking its own MAD
    cannot pass: its independent native witness must first be reattached.
    """
    raw, background = raw or {}, background or {}
    valid_source = authority in NATIVE_AUTHORITIES and sha(source_sha256)
    m = finite_or_none(raw.get('median')) if valid_source else None
    b = finite_or_none(background.get('median')) if valid_source and background.get('state') == 'OBSERVED' else None
    mad = finite_or_none(background.get('MAD')) if b is not None else None
    ep = finite_or_none(raw.get('digital_endpoint_fraction')) if valid_source else None
    q = finite_or_none(raw.get('q_raw_J_over_V')) if valid_source else None
    qnet = q-b if q is not None and b is not None and number(q-b) else None
    c = None
    why = None
    # Raw unit is required for its native values; no absolute cross-mode normalization.
    if not valid_source or not nonempty(unit):
        why = reason or 'NATIVE_RAW_PROVENANCE_UNAVAILABLE'
        if not nonempty(unit):
            m = b = mad = ep = q = qnet = None
    elif not eligible_geometry:
        why = 'NOT_COMPLETE_CORE_ANCHOR'
    elif ep != 0:
        why = 'RAW_OBJECT_DIGITAL_ENDPOINT_OR_UNKNOWN'
    elif background.get('state') != 'OBSERVED' or b is None:
        why = background.get('reason') or 'BACKGROUND_UNAVAILABLE'
    elif mad is None or mad <= 0 or not number(1.4826*mad):
        why = 'BACKGROUND_MAD_ZERO_OR_UNKNOWN'
    elif m is not None:
        c = finite_or_none((m-b)/(1.4826*mad))
        why = None if c is not None else 'RAW_CONTRAST_NONFINITE'
        if archived_contrast is not None and c is not None:
            require(number(archived_contrast) and math.isclose(c, archived_contrast, rel_tol=1e-11, abs_tol=1e-10),
                    'ANATOMICAL_QC_ARCHIVE_CONTRAST', 'Архивный C не совпал с исходной native формулой.')
    elif authority == 'VERIFIED_ARCHIVED_NATIVE_FORMULA':
        c = finite_or_none(archived_contrast)
        why = None if c is not None else 'ARCHIVED_NATIVE_CONTRAST_UNAVAILABLE'
    else:
        why = reason or 'RAW_MEDIAN_UNAVAILABLE'
    return dict(C=c, state='OBSERVED' if c is not None else 'NOT_AVAILABLE',
                reason=why, mask_median=m, background_median=b, background_MAD=mad,
                C_numerator=m-b if c is not None and m is not None else None,
                C_denominator=1.4826*mad if c is not None else None,
                digital_endpoint_fraction=ep, q_raw=q, q_net=qnet,
                unit=unit if valid_source and nonempty(unit) else None,
                acquisition_family=acquisition_family,
                authority=authority if valid_source else None,
                source_sha256=source_sha256 if valid_source else None)


def object_record(*, id, anchor_xyz_um, anchor_in_core, observed_complete,
                  context_voxels, core_voxels, occupied_source_z,
                  photo=None, key=None, flags=(), largest_component_fraction_6=None):
    flags=set(flags)
    if observed_complete is False:flags.add('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
    return dict(id=id, key=key, anchor_xyz_um=list(anchor_xyz_um),
                anchor_in_core=anchor_in_core, observed_complete=observed_complete,
                context_voxels=context_voxels, core_voxels=core_voxels,
                occupied_source_z=list(occupied_source_z), photometry=deepcopy(photo) if photo else
                    photometry(None,None,eligible_geometry=False,reason='NATIVE_RAW_NOT_AVAILABLE'),
                flags=sorted(flags),
                largest_component_fraction_6=largest_component_fraction_6)


def _validate_photo(photo, row, source):
    require(isinstance(photo, dict) and photo.get('state') in ('OBSERVED','NOT_AVAILABLE'),
            'ANATOMICAL_QC_RAW', 'Неизвестная photometry запись.')
    for k in ('C','mask_median','background_median','background_MAD','C_numerator',
              'C_denominator','digital_endpoint_fraction','q_raw','q_net'):
        require(photo.get(k) is None or number(photo[k]), 'ANATOMICAL_QC_RAW',
                'Неконечное сохранённое измерение RAW.', field=k)
    ep = photo.get('digital_endpoint_fraction')
    require(ep is None or 0 <= ep <= 1, 'ANATOMICAL_QC_RAW', 'Неверная доля digital endpoints.')
    authority = photo.get('authority')
    if authority is not None:
        require(authority in NATIVE_AUTHORITIES and photo.get('source_sha256') == source['sha256'],
                'ANATOMICAL_QC_RAW', 'RAW другого источника.')
    else:
        require(all(photo.get(k) is None for k in
                ('C','q_raw','q_net','mask_median','background_median','background_MAD')),
                'ANATOMICAL_QC_RAW', 'Нет authority для native RAW.')
    c = photo.get('C')
    if c is None:
        require(photo['state'] == 'NOT_AVAILABLE' and nonempty(photo.get('reason')),
                'ANATOMICAL_QC_RAW', 'У недоступного C нужна причина.')
    else:
        mad = photo.get('background_MAD'); b = photo.get('background_median'); m = photo.get('mask_median')
        require(photo['state'] == 'OBSERVED' and photo.get('reason') is None
                and row['observed_complete'] and row['anchor_in_core'] and authority in NATIVE_AUTHORITIES
                and ep == 0 and mad is not None and mad > 0 and b is not None
                and number(photo.get('C_denominator'))
                and photo['C_denominator'] == 1.4826*mad and nonempty(photo.get('unit')),
                'ANATOMICAL_QC_RAW', 'C не имеет валидного полного native основания.')
        if m is not None:
            require(photo.get('C_numerator') == m-b
                    and math.isclose(c,(m-b)/(1.4826*mad),rel_tol=1e-11,abs_tol=1e-10),
                    'ANATOMICAL_QC_RAW', 'C не совпал с формулой native RAW.')
        else:
            require(authority == 'VERIFIED_ARCHIVED_NATIVE_FORMULA' and photo.get('C_numerator') is None,
                    'ANATOMICAL_QC_RAW', 'Неизвестная исходная медиана.')
    if photo.get('q_net') is not None:
        require(photo.get('q_raw') is not None and photo.get('background_median') is not None
                and math.isclose(photo['q_net'],photo['q_raw']-photo['background_median'],
                                 rel_tol=1e-11,abs_tol=1e-9),
                'ANATOMICAL_QC_RAW', 'Не согласованы raw/net.')
    return photo


def _validate_objects(objects, grid, geometry, source):
    require(isinstance(objects,list) and all(isinstance(o,dict) for o in objects),
            'ANATOMICAL_QC_OBJECTS', 'Нужна проверенная таблица объектов.')
    ids, seen_keys = set(), set()
    context_max = len(grid['context_source_z'])*math.prod(grid['shape_yx'])
    z = set(grid['context_source_z'])
    core = set(grid['core_source_z'])
    for o in objects:
        oid = o.get('id')
        require(type(oid) is int and 0 < oid < 2**32 and oid not in ids,
                'ANATOMICAL_QC_OBJECTS', 'Повтор или недопустимый глобальный ID.')
        ids.add(oid)
        if o.get('key') is not None:
            require(nonempty(o['key']) and o['key'] not in seen_keys,
                    'ANATOMICAL_QC_OBJECTS', 'Повторный object key.')
            seen_keys.add(o['key'])
        point = o.get('anchor_xyz_um')
        zs = o.get('occupied_source_z')
        n, nc = o.get('context_voxels'), o.get('core_voxels')
        require(isinstance(point,list) and len(point)==3 and all(number(v) for v in point)
                and type(o.get('anchor_in_core')) is bool and type(o.get('observed_complete')) is bool
                and isinstance(zs,list) and bool(zs) and all(type(v) is int and v in z for v in zs)
                and sorted(set(zs)) == zs and type(n) is int and type(nc) is int
                and len(zs) <= n <= context_max and 0 <= nc <= n and nc <= geometry['foreground_voxels']
                and len(set(zs)&core)<=nc and bool(nc) == bool(set(zs)&core)
                and (nc > 0 or o['anchor_in_core']),
                'ANATOMICAL_QC_OBJECTS', 'Несогласованная геометрия объекта.')
        # Check that a declared CORE anchor is at least inside the rectangular
        # CORE. Nonrectangular membership is proved by the input reader.
        pitch = grid['spacing_zyx_um'][::-1]
        origin = grid['origin_xyz_um']
        loc = [lattice_index(x,a,d) for x,a,d in zip(point,origin,pitch)]
        require(0 <= loc[0] < grid['shape_yx'][1] and 0 <= loc[1] < grid['shape_yx'][0]
                and loc[2] in z and zs[0] <= loc[2] <= zs[-1]
                and (not o['anchor_in_core'] or loc[2] in core)
                and (geometry.get('support_profile',{}).get('kind')!='FULL_RECTANGULAR'
                     or o['anchor_in_core']==(loc[2] in core)),
                'ANATOMICAL_QC_OBJECTS', 'Якорь вышел за физическую сетку.')
        flags=o.get('flags')
        require(isinstance(flags,list) and all(nonempty(f) for f in flags)
                and flags==sorted(set(flags))
                and (o['observed_complete'] or 'OBSERVED_BOUNDARY_OR_INVALID_SUPPORT' in flags),
                'ANATOMICAL_QC_OBJECTS','Не закреплена полнота/причина объекта.')
        g = o.get('largest_component_fraction_6')
        require(g is None or number(g) and 0 < g <= 1,
                'ANATOMICAL_QC_OBJECTS', 'Неверная доля компоненты.')
        _validate_photo(o.get('photometry'),o,source)
    require(sum(o['context_voxels'] for o in objects)<=context_max
            and sum(o['core_voxels'] for o in objects)==geometry['foreground_voxels'],
            'ANATOMICAL_QC_OBJECTS', 'Сумма CORE-вокселей не совпадает с foreground.')


def _neighbors(objects):
    """Nearest *other* small ID in physical XYZ, deterministic on tied distances."""
    if len(objects)<2:
        return {o['id']:(None,None) for o in objects}
    points=np.asarray([o['anchor_xyz_um'] for o in objects], dtype=np.float64)
    tree=cKDTree(points)
    ds, ii = tree.query(points,k=2)
    result={}
    for i,o in enumerate(objects):
        near = next((int(j) for j in ii[i] if j != i),None)
        require(near is not None and near < len(objects), 'ANATOMICAL_QC_GEOMETRY','Нет конечного расстояния.')
        d = math.dist(points[i],points[near])
        require(number(d), 'ANATOMICAL_QC_GEOMETRY','Неконечное расстояние в XYZ.')
        # Use a single-point ball for exact-distance ties. Sorted source IDs
        # make the evidence independent of the input row order.
        r = np.nextafter(max(d,float(ds[i,1])),np.inf)
        choices = [(math.dist(points[i],points[j]),objects[j]['id'])
                   for j in tree.query_ball_point(points[i], r) if j != i]
        best = min(choices + [(d,objects[near]['id'])])
        result[o['id']] = (best[1],best[0])
    return result


def _group(scope, profile, grid, geometry, acquisition_family, anatomy):
    release = scope['release']
    if not release.get('model_sha256') or not release.get('assembly_profile_sha256'):
        return None,'MODEL_OR_ASSEMBLY_IDENTITY_UNAVAILABLE'
    if profile['grouping'] != 'PROJECT_REPLAY' and not nonempty(acquisition_family):
        return None,'ACQUISITION_FAMILY_UNREGISTERED'
    if profile['grouping'] == 'ACQUISITION_ANATOMY_STRATIFIED' and not nonempty(anatomy):
        return None,'ANATOMICAL_STRATUM_UNREGISTERED'
    result=dict(project_id=scope['project_id'],generation_id=scope['generation_id'],
                target=scope['target'],release=release,
                inference_profile_state='REGISTERED' if release.get('inference_profile_sha256') else 'NOT_REGISTERED_IN_FROZEN_RELEASE',
                spacing_zyx_um=[float(x) for x in grid['spacing_zyx_um']],
                shape_yx=grid['shape_yx'],context_count=len(grid['context_source_z']),
                relative_core=[z-grid['context_source_z'][0] for z in grid['core_source_z']],
                support_profile=geometry['support_profile'])
    if profile['grouping'] != 'PROJECT_REPLAY':
        result['acquisition_family']=acquisition_family
    if profile['grouping'] == 'ACQUISITION_ANATOMY_STRATIFIED':
        result['anatomical_stratum']=anatomy
    return result,None


def _features(profile, grid, geometry, objects, raw_range):
    f=compatible_grid(profile,grid);v=f['voxel_um3']
    Nvox, Mvox = geometry['observed_voxels'],geometry['foreground_voxels']
    require(type(Nvox) is int and type(Mvox) is int and 0 < Nvox <= f['core_voxels_max']
            and 0 <= Mvox <= Nvox, 'ANATOMICAL_QC_GEOMETRY','Нет наблюдаемой CORE-опоры.')
    expected_support = 'FULL_RECTANGULAR' if Nvox==f['core_voxels_max'] else 'NONRECTANGULAR_EXACT'
    sp=geometry.get('support_profile') or {}
    require(sp.get('kind')==expected_support
            and (expected_support=='FULL_RECTANGULAR' or sha(sp.get('sha256')))
            and ('context_sha256' not in sp or sha(sp['context_sha256'])),
            'ANATOMICAL_QC_GEOMETRY','Не подтверждена форма наблюдаемой опоры.')
    t=profile['thresholds']; threshold=threshold_voxels(grid,t['V_min_um3'])
    anchors=[o for o in objects if o['anchor_in_core']]
    full=[o for o in anchors if o['observed_complete']]
    strong=[o for o in full if len(o['occupied_source_z'])>=t['z_min'] and o['context_voxels']>=threshold]
    small=[o for o in full if len(o['occupied_source_z'])<t['z_min'] and o['context_voxels']<threshold]
    g_ids={o['id'] for o in strong}; q_ids={o['id'] for o in small}
    near=_neighbors(small)
    close={i for i,(_,d) in near.items() if d is not None and d<=t['radius_um']}
    valid=[o for o in full if o['photometry']['C'] is not None]
    weak={o['id'] for o in valid if o['photometry']['C']<t['c_min']}
    N,E,K=len(anchors),len(full),len(valid)
    masks_um3=Mvox*v; core_um3=Nvox*v
    V=dict(N_anchor=measure(N,'records',numerator=N),
           N_intersect=measure(sum(o['core_voxels']>0 for o in objects),'IDs'),
           N_complete=measure(E,'records',numerator=E,denominator=N),
           N_censored=measure(N-E,'records',numerator=N-E,denominator=N),
           N_anchor_only=measure(sum(o['core_voxels']==0 for o in anchors),'records'),
           V_core_um3=measure(core_um3,'um3',numerator=Nvox),
           V_mask_core_um3=measure(masks_um3,'um3',numerator=Mvox),
           U=fraction(Mvox,Nvox,'OBSERVED_CORE_UNAVAILABLE'),
           rho=measure(1e9*N/core_um3,'records/mm3',numerator=N,denominator=core_um3),
           G=measure(len(strong),'records',numerator=len(strong),denominator=E),
           S=fraction(len(small),E,'NO_COMPLETE_CORE_OBJECTS'),
           F=fraction(len(close),E,'NO_COMPLETE_CORE_OBJECTS'),
           K=measure(K,'records',numerator=K,denominator=E),
           L=fraction(len(weak),K,'NO_VALID_NATIVE_CONTRAST'),
           coverage_complete=fraction(K,E,'NO_COMPLETE_CORE_OBJECTS'),
           coverage_anchors=fraction(K,N,'NO_CORE_ANCHORS'),
           C_median=measure(float(median([o['photometry']['C'] for o in valid])) if K else None,
                            '1',denominator=K,reason='NO_VALID_NATIVE_CONTRAST'))
    for k in ('q_raw','q_net'):
        items=[o['photometry'] for o in full if o['photometry'][k] is not None]
        units={o['unit'] for o in items}
        value=float(median([o[k] for o in items])) if items and len(units)==1 and None not in units else None
        unit=next(iter(units)) if len(units)==1 and None not in units else 'ADU'
        V[k+'_median']=measure(value,unit,denominator=len(items),
                               reason='RAW_UNIT_MISMATCH' if items else 'NATIVE_RAW_NOT_AVAILABLE')
    range_ok=(isinstance(raw_range,dict) and number(raw_range.get('P10'))
              and number(raw_range.get('P95')) and raw_range['P95']>=raw_range['P10']
              and nonempty(raw_range.get('unit')))
    V['RAW_range']=measure(raw_range['P95']-raw_range['P10'] if range_ok else None,
                           raw_range['unit'] if range_ok else 'ADU',
                           reason=(raw_range or {}).get('reason') or 'RAW_CORE_RANGE_UNAVAILABLE',
                           P10=raw_range['P10'] if range_ok else None,P95=raw_range['P95'] if range_ok else None)
    detail=[]
    for o in anchors:
        i=o['id'];nn,dd=near.get(i,(None,None));z=o['occupied_source_z']
        detail.append(dict(id=i, complete=o['observed_complete'],
            volume_um3=o['context_voxels']*v, occupied_planes=len(z),
            occupied_depth_um=len(z)*grid['spacing_zyx_um'][0],
            axial_span_um=(z[-1]-z[0]+1)*grid['spacing_zyx_um'][0],
            representative=i in g_ids if o['observed_complete'] else None,
            short_small=i in q_ids if o['observed_complete'] else None,
            nearest_small_id=nn, nearest_small_distance_um=dd,
            crowded=i in close if o['observed_complete'] else None,
            weak_contrast=i in weak if o['photometry']['C'] is not None else None))
    flags=[]
    if Mvox==0:flags.append('VALID_EMPTY_CORE_MASK')
    if N==0:flags.append('ZERO_CORE_ANCHORS')
    if Mvox and N==0:flags.append('MASKS_WITHOUT_CORE_ANCHORS')
    if N and not E:flags.append('NO_COMPLETE_CORE_ANCHORS')
    if E<N:flags.append('CONTEXT_CENSORED_OBJECTS')
    return V,detail,flags,dict(minimum_volume_voxels=threshold,contrast_unavailable_reasons=
        dict(sorted(Counter(o['photometry']['reason'] for o in full if o['photometry']['C'] is None).items())),
        neighbor_boundary='NO_EXTRAPOLATED_NEIGHBORS_BEYOND_OBSERVED_FIELD')


def _envelope(scope,profile,scene_id,unit_key):
    return dict(schema=EVIDENCE,scope_id=scope['id'],plan_id=scope['plan_id'],
        project_id=scope['project_id'],generation_id=scope['generation_id'],target=scope['target'],
        roster_id=scope['roster_id'],profile_id=profile['id'],scene_id=scene_id,unit_key=unit_key,
        release=scope['release'],scientific_qualification=False,automatic_exclusion=False)


def _check_roster_entry(scope,scene_id,unit_key):
    expected=next((r for r in scope['roster'] if r['scene_id']==scene_id),None)
    require(expected is not None and expected['unit_key']==unit_key,
            'ANATOMICAL_QC_ROSTER', 'Доказательство относится к другой сцене/единице.')


def evidence(scope,profile,*,scene_id,unit_key,source,grid,geometry,objects,
             bindings=(),acquisition_family=None,anatomical_stratum=None,raw_range=None,
             geometry_authority,raw_authority=None):
    """Build immutable measured evidence from already verified normalized inputs."""
    validate_profile(profile);validate_scope(scope);check_scope_profile(scope,profile)
    _check_roster_entry(scope,scene_id,unit_key)
    require(nonempty(unit_key) and nonempty(geometry_authority),'ANATOMICAL_QC_GEOMETRY','Нет authority геометрии.')
    require(source_address(source.get('sha256'),source.get('selectors'),kind=source.get('kind'))==source
            and (source['kind']=='CZI')==(scope['environment_kind']=='REAL'),
            'ANATOMICAL_QC_SOURCE_ADDRESS','Чужая source identity.')
    compatible_grid(profile,grid)
    objects=sorted(deepcopy(list(objects)), key=lambda o:o.get('id',-1))
    require(scope['source_kind']=='SYNTHETIC_FIXTURE' or bool(bindings),
            'ANATOMICAL_QC_BINDING','Нет доказательств исходной геометрии.')
    # Validate denominators before object rows refer to them.
    require(isinstance(geometry,dict) and type(geometry.get('observed_voxels')) is int
            and type(geometry.get('foreground_voxels')) is int,
            'ANATOMICAL_QC_GEOMETRY','Нет измеренных CORE-вокселей.')
    require(raw_range is None or isinstance(raw_range,dict),'ANATOMICAL_QC_RAW','Неверное описание CORE range.')
    if raw_range is not None and any(raw_range.get(k) is not None for k in ('P10','P95')):
        require(number(raw_range.get('P10')) and number(raw_range.get('P95')) and
                raw_range['P95']>=raw_range['P10'] and nonempty(raw_range.get('unit'))
                and raw_range.get('source_sha256')==source['sha256']
                and raw_range.get('authority') in NATIVE_AUTHORITIES,
                'ANATOMICAL_QC_RAW','Не доказано происхождение whole-CORE RAW range.')
    _validate_objects(objects,grid,geometry,source)
    facts,details,flags,limits=_features(profile,grid,geometry,objects,raw_range)
    group,why=_group(scope,profile,grid,geometry,acquisition_family,anatomical_stratum)
    return sealed(dict(_envelope(scope,profile,scene_id,unit_key),
        source=source,grid=grid,geometry=geometry,
        geometry_authority=geometry_authority,raw_authority=raw_authority,
        bindings=ordered_bindings(bindings),acquisition_family=acquisition_family,
        anatomical_stratum=anatomical_stratum,raw_range=raw_range,
        features=facts,objects=objects,object_diagnostics=details,flags=flags,limits=limits,
        group=group,group_reason=why,
        state='VALID_EMPTY' if geometry['foreground_voxels']==0 else 'OBSERVED',reason=None))


def unavailable_evidence(scope,profile,*,scene_id,unit_key,state,reason,source=None,bindings=()):
    validate_scope(scope);validate_profile(profile);check_scope_profile(scope,profile)
    _check_roster_entry(scope,scene_id,unit_key)
    require(state in GEOMETRY_STATES[2:] and nonempty(reason),
            'ANATOMICAL_QC_GEOMETRY','У недоступной сцены нужна причина.')
    return sealed(dict(_envelope(scope,profile,scene_id,unit_key),
        source=source,grid=None,geometry=None,geometry_authority=None,raw_authority=None,
        bindings=ordered_bindings(bindings),acquisition_family=None,anatomical_stratum=None,
        raw_range=None,features={k:measure(None,u,reason=reason) for k,u in MEASURES.items()},
        objects=[],object_diagnostics=[],flags=[state],limits={},group=None,group_reason=reason,
        state=state,reason=reason))


def validate_evidence(value,scope,profile,*,semantic=True):
    verify_sealed(value,EVIDENCE)
    _check_roster_entry(scope,value.get('scene_id'),value.get('unit_key'))
    require(all(value.get(k)==v for k,v in _envelope(scope,profile,value['scene_id'],value['unit_key']).items()),
            'ANATOMICAL_QC_EVIDENCE','Доказательство другой редакции.')
    require(value.get('state') in GEOMETRY_STATES, 'ANATOMICAL_QC_EVIDENCE','Неизвестный статус.')
    if semantic:
        if value['state'] in GEOMETRY_STATES[:2]:
            regenerated=evidence(scope,profile,**{k:value[k] for k in
                ('scene_id','unit_key','source','grid','geometry','objects','bindings',
                 'acquisition_family','anatomical_stratum','raw_range','geometry_authority','raw_authority')})
        else:
            regenerated=unavailable_evidence(scope,profile,**{k:value[k] for k in
                ('scene_id','unit_key','state','reason','source','bindings')})
        require(regenerated==value,'ANATOMICAL_QC_EVIDENCE','Изменены измерения или знаменатели.')
    return value


def _row(value):
    return dict(scene_id=value['scene_id'],unit_key=value['unit_key'],evidence_id=value['id'],
        state=value['state'],reason=value['reason'],features=deepcopy(value['features']),
        flags=list(value['flags']),source=value['source'],
        grid_id=identity(value['grid']) if value['grid'] else None,
        support_profile=(value['geometry'] or {}).get('support_profile'),
        group_id=identity(value['group']) if value['group'] is not None else None,
        group_reason=value['group_reason'],acquisition_family=value['acquisition_family'],
        rank=measure(None,'1',reason=value['group_reason'] or 'RELATIVE_RANK_NOT_CALCULATED'))


def _ratio_value(m):
    return Fraction(m['numerator'],m['denominator']) if m['value'] is not None else None


def _branch_states(row,t):
    m=row['features'];v=lambda k:m[k]['value']
    # Retain the scientific unknown states even when a different branch
    # supplies enough evidence for operator review.
    def result(ok, reason=None):
        return dict(state=('TRUE' if ok else 'FALSE') if ok is not None else 'NOT_AVAILABLE',reason=reason)
    if row['state'] not in GEOMETRY_STATES[:2]:
        return {k:result(None,row['reason']) for k in REASONS}
    g=v('G')<=t['G_max'];rank=_ratio_value(row['rank'])
    p=Fraction(str(t['p']))
    a=result(v('N_anchor')<t['n_min'])
    b=result(g and rank<=p) if rank is not None else result(None,row['rank']['reason'])
    s,f=_ratio_value(m['S']),_ratio_value(m['F'])
    c=(result(g and v('N_complete')>=t['n_min'] and
              s>=Fraction(str(t['S_min'])) and f>=Fraction(str(t['F_min'])))
       if s is not None and f is not None else result(None,'NO_COMPLETE_CORE_OBJECTS'))
    cov,low=_ratio_value(m['coverage_complete']),_ratio_value(m['L'])
    if not g:
        d=result(False)
    elif rank is None:
        d=result(None,row['rank']['reason'])
    elif rank>2*p:
        d=result(False)
    elif cov is None or low is None or v('K')<t['K_min'] or cov<Fraction(str(t['coverage_min'])):
        d=result(None,'NATIVE_CONTRAST_COVERAGE_INADEQUATE')
    else:
        d=result(low>=Fraction(str(t['L_min'])))
    return dict(zip(REASONS,(a,b,c,d),strict=True))


def _priority(r):
    category=0 if r['blocked'] else 1 if r['features']['N_anchor']['value']==0 else (
             2 if len(r['reasons'])>1 else 3 if r['candidate'] else 4 if r['manual'] else 5)
    rank=r['rank']['value']
    return category, rank is None, rank if rank is not None else 0, -len(r['reasons']), r['scene_id']


def build_queue(scope,profile,evidences,*,manual=(),boundary=lambda:None):
    """Rank the full frozen roster once; never use the currently retained subset."""
    validate_scope(scope);validate_profile(profile);check_scope_profile(scope,profile)
    rows={};groups={};manual=set(manual)
    for e in evidences:
        boundary()
        e=validate_evidence(e,scope,profile)
        scene=e['scene_id']
        require(scene not in rows,'ANATOMICAL_QC_ROSTER','Повтор доказательства сцены.')
        row=rows[scene]=_row(e)
        if row['group_id'] is not None and row['state'] in GEOMETRY_STATES[:2]:
            item=groups.setdefault(row['group_id'],dict(group=e['group'],members=[]))
            item['members'].append(scene)
    roster={r['scene_id'] for r in scope['roster']}
    require(set(rows)==roster and manual<=roster,
            'ANATOMICAL_QC_ROSTER','Очередь должна содержать весь исходный roster.')
    group_rows=[]
    for gid,item in sorted(groups.items()):
        ids=sorted(item['members']);n=len(ids);reason=None if n>=profile['minimum_scenes'] else 'COMPARISON_GROUP_TOO_SMALL'
        group_rows.append(dict(id=gid,group=item['group'],scenes=ids,valid_count=n,
                               state='OBSERVED' if reason is None else 'NOT_AVAILABLE',reason=reason))
        if reason:
            for s in ids:rows[s]['rank']=measure(None,'1',reason=reason,cohort_size=n)
            continue
        ordered=sorted((_ratio_value(rows[s]['features']['U']),s) for s in ids)
        lo=0
        while lo<n:
            hi=lo+1
            while hi<n and ordered[hi][0]==ordered[lo][0]:hi+=1
            # Average ranks of consecutive positions (lo+1)..hi.
            num=lo+1+hi;den=2*n
            for _,scene in ordered[lo:hi]:
                rows[scene]['rank']=measure(num/den,'1',numerator=num,denominator=den,
                    smaller_count=lo,equal_count=hi-lo,cohort_size=n)
            lo=hi
    t=profile['thresholds']
    for scene,r in rows.items():
        r['branches']=_branch_states(r,t)
        r['reasons']=[k for k in REASONS if r['branches'][k]['state']=='TRUE']
        r['candidate']=bool(r['reasons'])
        r['blocked']=r['state'] not in GEOMETRY_STATES[:2]
        r['manual']=scene in manual
        r['required']=not r['blocked'] and (r['candidate'] or r['manual'])
        r['decision']='NOT_REVIEWED'
    ordered=sorted(rows.values(),key=_priority)
    return sealed(dict(schema=QUEUE,scope_id=scope['id'],project_id=scope['project_id'],
        plan_id=scope['plan_id'],generation_id=scope['generation_id'],target=scope['target'],
        profile_id=profile['id'],roster_id=scope['roster_id'],roster=scope['roster'],
        rows=ordered,groups=group_rows,evidence_ids={s:r['evidence_id'] for s,r in sorted(rows.items())},
        candidates=[r['scene_id'] for r in ordered if r['candidate']],
        required=[r['scene_id'] for r in ordered if r['required']],
        blocked=[r['scene_id'] for r in ordered if r['blocked']],
        manual=sorted(manual),automatic_exclusion=False,scientific_qualification=False,
        status='BLOCKED_INPUT' if any(r['blocked'] for r in ordered) else 'DIAGNOSTIC_READY',
        anatomical_qualification='ANATOMY_UNVERIFIED'))


def compare_queues(first,second):
    """A secondary, non-selective agreement panel for two matched model releases."""
    verify_sealed(first,QUEUE);verify_sealed(second,QUEUE)
    require((first['project_id'],first['target'],first['profile_id'])==
            (second['project_id'],second['target'],second['profile_id']),
            'ANATOMICAL_QC_COMPARISON','Сравниваются разные проекты/каналы/профили.')
    a,b=({r['scene_id']:r for r in q['rows']} for q in (first,second))
    require(set(a)==set(b),'ANATOMICAL_QC_COMPARISON','Различаются исходные roster.')
    result=[]
    for s,r in sorted(a.items()):
        other=b[s]
        known=not r['blocked'] and not other['blocked']
        if known:
            require((r['source'],r['grid_id'],r['support_profile'])==
                    (other['source'],other['grid_id'],other['support_profile']),
                    'ANATOMICAL_QC_COMPARISON','Различаются source scene или физическая опора.')
        result.append(dict(scene_id=s,first=r['candidate'] if known else None,
            second=other['candidate'] if known else None,
            shared_reasons=sorted(set(r['reasons'])&set(other['reasons'])) if known else None))
    return sealed(dict(schema='compass.anatomical-scene-qc-comparison/1',first=first['id'],
        second=second['id'],rows=result,both=sum(r['first'] is True and r['second'] is True for r in result),
        comparable=sum(r['first'] is not None for r in result),automatic_exclusion=False))
