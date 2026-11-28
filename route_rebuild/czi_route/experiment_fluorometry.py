"""M06b analysis of one frozen fluorescence question."""
from collections import Counter, defaultdict
import math
from pathlib import Path

import numpy as np

from . import experiment_fluorometry_math as M, experiment_fluorometry_protocol as P
from . import experiment_fluorometry_raw as R, experiment_fluorometry_sources as S
from . import experiment_raw_inventory as I, experiment_raw_repeats as G
from .analysis_contracts import identity, require, sealed
from .core import RouteError, check_cancel, file_hash


def operator():
    files=(Path(__file__), *(Path(m.__file__) for m in (P,M,R,S,G)))
    return dict(name='COMPASS_M06B_NATIVE_FLUOROMETRY/1',numpy=np.__version__,
                operator_sources={p.name:file_hash(p) for p in files})


def _scope(row, scopes, raw, limits, cap, minimum, *, use_net=False):
    if not row['configuration_key']:
        return 'FLUORO_ACQUISITION_EVIDENCE_REQUIRED'
    matching=[s for s in scopes if P.matches(row,s)]
    if not matching:
        return 'FLUORO_MODE_SESSION_OR_BATCH_OUT_OF_SCOPE'
    def reason(s):
        a,b=s['range_adu']
        return M.ranged(raw,[max(a,limits[0]),min(b,limits[1])],
                        min(cap,s['maximum_saturation_fraction']),minimum,use_net=use_net)
    reasons=[reason(s) for s in matching]
    return None if None in reasons else reasons[0]


def select_repeat(inventory,plan,direct,reader,*,cancel=None,progress=lambda *_:None):
    """Qualified direct edge using verified native repeat geometry and withheld sites."""
    I.validate_inventory(inventory)
    require(plan.get('environment')=='SYNTHETIC' or isinstance(reader,R.NativePlanes),
            'FLUORO_NATIVE_BINDING','Реальный перенос выполняется по проверенному исходному CZI.')
    P.validate(plan)
    P.validate(direct)
    require(plan['schema']==P.BRIDGE_PLAN and direct['schema']==P.DIRECT
            and plan['direct_profile_id']==direct['id'] and direct['root']==plan['root_configuration']
            and direct['experiment_id']==inventory['experiment_id']==plan['experiment_id']
            and plan['inventory_id']==inventory['id'] and all(direct[k]==plan[k] for k in ('environment','target')),
            'FLUORO_REPEAT_SCOPE','План, паспорта и корневая шкала расходятся.')
    registrations={r['id']:r for r in inventory['registrations']}
    candidate_rows=G.search(inventory['rows'])
    pairs={r['id']:r for r in candidate_rows['pairs']}
    old_candidates={r['id']:r for r in inventory['repeat_search']['pairs']}
    rows={r['id']:r for r in inventory['rows']}
    components=G.partition(inventory['repeat_search'],inventory['registrations'])
    require(set(plan['pairs'])<=set(registrations),'FLUORO_WAIT_REGISTERED_REPEATS','Регистрация пары недоступна в выбранном паспорте.')
    result=[]
    sites=defaultdict(set)
    for rid in sorted(plan['pairs']):
        reg=registrations[rid]
        pair=pairs.get(reg['pair_id'])
        require(pair and pair==old_candidates.get(reg['pair_id']), 'FLUORO_REPEAT_SCOPE',
                'Подтверждённый повтор больше не совпадает с тем же участком ткани и режимами.')
        left,right=rows[pair['left']],rows[pair['right']]
        require(reg['scope']==pair['scope'] and pair['scope'][0]==plan['environment'] and pair['scope'][-1]==plan['target']
                and reg['role'] in ('FIT','CHECK'),
                'FLUORO_REPEAT_SCOPE','Повтор другого канала, среды или без роли FIT/CHECK.')
        # Distinct sections are required for independence. Connected registered
        # acquisitions in the same section share the site across tiles and Z.
        site=identity(pair['scope'][:3])
        sites[site].add(reg['role'])
        a,b=left,right
        swap=left['configuration_key']==direct['root']
        if swap:
            a,b=right,left
        evidence=reg['evidence']
        recalculated=G.register(pair,left,right,
            dict(schema=G.REGISTRATION,pair_id=pair['id'],same_tissue_confirmed=True,
                 author=reg['author'],evidence='Принятое свидетельство регистрации',
                 role=reg['role'],max_error_um=reg['limit_um'],fit=evidence['fit'],validation=evidence['validation'],
                 edge_margin_um=evidence['edge_margin_um'],pixel_exclusions_reviewed=evidence['pixel_exclusions_reviewed'],
                 excluded=reg['exclusions']),reg['receipt'])
        if recalculated!=reg:
            reason='FLUORO_REGISTRATION_STALE'
        elif (a['configuration_key'],b['configuration_key'])!=(plan['source_configuration'],direct['root']):
            reason='FLUORO_REPEAT_REGIME_MISMATCH'
        elif reg['state']!='REGISTERED' or pair['optical']!='COMPATIBLE':
            reason=reg['reason'] or pair['optical']
        elif reg['max_error_um']>plan['maximum_registration_error_um']:
            reason='FLUORO_REGISTRATION_LIMIT'
        elif not all(r['raw']['detector_limit_adu'] is not None for r in (a,b)):
            reason='FLUORO_SATURATION_UNKNOWN'
        else:
            reason=None
        result.append(dict(id=pair['id'],registration=rid,site=site,role=reg['role'],swap=swap,
                           left=left['id'],right=right['id'],native_addresses=pair['native_addresses'],
                           physical_component=components[pair['native_addresses'][0]],geometry=reg,
                           reason=reason,observations=None,points=[]))
    require(all(len(v)==1 for v in sites.values()),'FLUORO_REPEAT_LEAKAGE','Один срез попал и в подбор, и в независимую проверку.')
    total_samples=0
    for i,out in enumerate(result):
        check_cancel(cancel)
        progress(i,len(result),'Читаю зарегистрированную пару FIT/CHECK')
        if out['reason']:
            continue
        left,right=rows[out['left']],rows[out['right']]
        reg=out['geometry']
        poly=reg['common_polygon_um']
        boxes=[x['XYZ_edges_um'] for x in reg['exclusions']]
        try:
            compared=[]
            for row,z_key,shift in ((left,'left_z',(0.,0.,0.)),
                                    (right,'right_z',reg['right_to_left_translation_um'])):
                segments=[(z[z_key],*z['Z_um']) for z in reg['common_z']
                          if R.has_plane(left,z['left_z']) and R.has_plane(right,z['right_z'])]
                compared.append(R.measure(row,poly,segments,reader,requested=reg['V_eligible_um3'],
                                          shift=shift,boxes=boxes,cancel=cancel))
            inputs=(right,left) if out['swap'] else (left,right)
            original,target=compared[::-1] if out['swap'] else compared
            args=plan['maximum_saturation_fraction'],plan['minimum_coverage']
            why=(_scope(inputs[0],plan['scopes'],original,plan['source_range_adu'],*args)
                 or _scope(inputs[1],direct['scopes'],target,plan['root_range_adu'],*args))
            out['observations']=dict(source=original,root=target)
            points=R.repeat_points(left,right,reg,reader,plan['sample_pitch_um'],cancel=cancel)
            total_samples+=len(points)
            require(total_samples<=250000,'FLUORO_REPEAT_STUDY_SIZE',
                    'Закрепите более редкую физическую сетку для этого объёма повторов.')
            out['points']=[[*p[:3],p[4],p[3]] if out['swap'] else list(p) for p in points]
            out['reason']=why or ('FLUORO_REPEAT_POINTS_INSUFFICIENT' if len(points)<2 else None)
        except (RouteError,OSError,ValueError,RuntimeError) as e:
            if getattr(e,'code',None)=='CANCELLED':
                raise
            out['reason']=getattr(e,'code','FLUORO_RAW_READ_FAILED')
    try:
        fit=M.verify_fit(result,plan,cancel=cancel)
    except RouteError as error:
        if error.code=='CANCELLED':
            raise
        fit=dict(reason=error.code,checks=[])
    if fit.get('reason') is None and fit['range_adu'][1]-fit['range_adu'][0]<plan['minimum_range_width_adu']:
        fit['reason']='FLUORO_RANGE_UNVERIFIED'
    if 'a' in fit:
        for p in result:
            for point in p['points']:
                point.append(point[4]-fit['a']*point[3]-fit['b'])
    return P.validate(sealed(dict(schema=P.BRIDGE,experiment_id=plan['experiment_id'],environment=plan['environment'],
                    target=plan['target'],inventory_id=inventory['id'], plan_id=plan['id'], plan=plan,
                    direct_profile=direct,pairs=result,fit=fit,operator=operator(),
                    state='HOLD' if fit['reason'] else 'VALIDATED')))


def _profiles(q, docs):
    found=[]
    for p in docs:
        if p['schema'] not in (P.RELATIVE,P.DIRECT):
            continue
        if (p['experiment_id']==q['experiment_id'] and all(p.get(k)==q.get(k) for k in
                ('target','environment','domain','eligible_depth_um','background','anatomy_id'))):
            found.append(p)
    return found


def _scale(result,q,row,profiles,bridges):
    raw=result['signal']
    net=q['estimand']=='NET_MEAN'
    if q['scale']=='NATIVE_DESCRIPTIVE':
        return None,None,None,None
    if not row['configuration_key']:
        return None,None,None,'FLUORO_ACQUISITION_EVIDENCE_REQUIRED'
    args=q['range_adu'],q['maximum_saturation_fraction'],q['minimum_coverage']
    if q['scale']=='WITHIN_FIELD':
        candidates=[p for p in profiles if p['schema']==P.RELATIVE and
                    any(P.matches(row,s) for s in p['scopes'])]
        if len(candidates)!=1:
            return None,None,None,'FLUORO_AMBIGUOUS_PROFILE' if candidates else 'FLUORO_RELATIVE_PROFILE_REQUIRED'
        p=candidates[0]
        zones=result['zones']
        if set(zones)!={'TARGET','REFERENCE','BG_TARGET','BG_REFERENCE'}:
            return None,None,None,'FLUORO_BOTH_ZONES_AND_BACKGROUNDS_REQUIRED'
        for key,zone in zones.items():
            reason=_scope(row,p['scopes'],zone,*args,use_net=not key.startswith('BG_'))
            if reason:
                return None,None,p['id'],reason
        value,reason=M.zone_ratio(zones['TARGET'],zones['REFERENCE'],p['minimum_reference_adu'])
        result['reference_floor_adu']=p['minimum_reference_adu']
        result['reference_signal_adu']=zones['REFERENCE']['J_net']/zones['REFERENCE']['V_net']
        return value,None,p['id'],reason
    direct=[p for p in profiles if p['schema']==P.DIRECT]
    permitted=[(p,None) for p in direct if any(P.matches(row,s) for s in p['scopes'])]
    if q['scale']=='AFFINE':
        by_id={p['id']:p for p in direct}
        permitted.extend((by_id[b['plan']['direct_profile_id']],b) for b in bridges if b['state']=='VALIDATED'
            and b['plan']['direct_profile_id'] in by_id and any(P.matches(row,s) for s in b['plan']['scopes']))
    if len(permitted)!=1:
        return None,None,None,'FLUORO_AMBIGUOUS_PROFILE' if permitted else 'FLUORO_COMMON_SCALE_REQUIRED'
    p,bridge=permitted[0]
    other_zones=[z for k,z in result['zones'].items() if k=='BG_TARGET'] if net else []
    used=[raw,*other_zones]
    profile=bridge['plan'] if bridge else p
    receipt=bridge['id'] if bridge else p['id']
    limits=args[0]
    cap=args[1]
    minimum=args[2]
    if bridge:
        domain=bridge['fit']['range_adu']
        limits=[max(domain[0],limits[0]),min(domain[1],limits[1])]
        cap=min(cap,profile['maximum_saturation_fraction'])
        minimum=max(minimum,profile['minimum_coverage'])
    for j,signal in enumerate(used):
        why=_scope(row,profile['scopes'],signal,limits,cap,minimum,use_net=net and j==0)
        if why:
            return None,None,receipt,why
    scaled=M.affine(raw,bridge['fit']) if bridge else raw
    result['calibrated']=scaled
    result['scale_evidence']='VERIFIED_REPEAT_TRANSFER' if bridge else 'VERIFIED_DIRECT_REGIME'
    result['scale_unit']=p['scale_unit']
    result['scale_root_profile']=p['id']
    integral,volume=(scaled['J_net'],scaled['V_net']) if net else (scaled['J'],scaled['V_raw'])
    return integral/volume if volume else None,p['root'],receipt,None


def anatomical_scope(row,q,docs):
    anatomy=next((p for p in docs[P.ANATOMY] if p['id']==q['anatomy_id']),None)
    if not anatomy:
        return {},None,'FLUORO_ANATOMY_REQUIRED'
    regions,registration,why=P.regions(anatomy,docs[P.REGISTRATION],row)
    if why:
        return {},None,why
    needed=['TARGET']
    if q['estimand']=='NET_MEAN':
        needed+=['BG_TARGET']
    if q['estimand']=='ZONE_RATIO':
        needed+=['BG_TARGET','REFERENCE','BG_REFERENCE']
    if not set(needed)<=regions.keys():
        return {},registration,'FLUORO_REGIONS_REQUIRED'
    if any(not math.isclose(regions[k]['z_um'][1]-regions[k]['z_um'][0],q['eligible_depth_um'],abs_tol=1e-7)
           for k in needed):
        return {},registration,'FLUORO_DEPTH_MISMATCH'
    return {key:regions[key] for key in needed},registration,None


def _anatomical(row,q,docs,reader,cancel,received,read_missing):
    regions,registration,why=anatomical_scope(row,q,docs)
    if why:
        return {},registration,why,{}
    values={}
    unavailable={}
    for key,region in regions.items():
        try:
            signal=received(row,key,region=region,registration=registration)
            if signal is None:
                if not read_missing:
                    unavailable[key]='FLUORO_REGION_NOT_RETURNED'
                    continue
                signal=R.roi(row,region,reader,cancel=cancel)
            values[key]=dict(signal,region=region)
        except (OSError,RuntimeError,ValueError,RouteError) as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
            unavailable[key]=getattr(error,'code','FLUORO_RAW_READ_FAILED')
    for key in ('TARGET','REFERENCE'):
        bg=values.get('BG_'+key)
        if bg and (M.coverage(bg['V_raw'],bg['V_expected']) or 0)+1e-10>=q['minimum_coverage']:
            values[key]=M.net(values[key],bg)
    return values,registration,next(iter(unavailable.values()),None),unavailable


def _field(row,q,profiles,docs,archives,reader,recompute,root,admission,cancel,*,received,assets,read_roi_missing):
    native_mode=row['mode_key']
    mode=dict(family=row['family'],instrument=P.setting(row,'instrument'),detector=P.setting(row,'detector'),
              gain=P.setting(row,'gain'),offset=P.setting(row,'offset'),
              laser_transmission=P.setting(row,'laser_transmission'),optical_section=P.setting(row,'optical_section'))
    output=dict(id=row['id'],project_id=row['project_id'],scene_id=row['scene_id'],filename=row.get('filename'),
                source_sha256=row['source_sha256'],native_address=row['native_address'],mode=native_mode,acquisition=mode,
                configuration=row['configuration_key'],family=row['family'],historical_family=row.get('historical_family'),
                session=P.setting(row,'session_id'),stain_batch=P.setting(row,'stain_batch'),
                depth_um=I._depth(row),stratum=None,scale_profile=None,scale_root=None,reason=None,
                signal=None,calibrated=None,value=None,objects=[],zones={},registration=None,
                expected_volume_um3=row['eligible_volume_um3'],match_notes=row['missing'],
                scale_evidence=None,scale_unit=None,available_native_mean=None)
    domain=q['domain']
    kind=q['estimand']
    raw,reason=None,None
    try:
        if domain in (P.CORE,P.MASK):
            unit,_=archives.addressed(row) if domain==P.MASK else (None,None)
            if domain==P.MASK:
                output['expected_volume_um3']=None
                output['mask_release'],reason=S.model_admission(root,row,unit,admission)
            raw=S.returned_core(row) if domain==P.CORE else None
            if raw is None:
                raw=archives.integral(row,mask=domain==P.MASK)
            if raw is None:
                if domain==P.CORE and recompute:
                    raw=S.native_core(row,reader,cancel)
                elif domain==P.MASK and kind=='MASK_RAW_MEAN':
                    raw=received(row,'MASK_CORE',archives=archives)
                    if raw is None and recompute:
                        raw=S.mask_core(row,archives,reader,cancel,assets=assets)
            if q['eligible_depth_um'] is not None and (output['depth_um'] is None or
                    not math.isclose(q['eligible_depth_um'],output['depth_um'],abs_tol=1e-7)):
                reason='FLUORO_DEPTH_MISMATCH'
        else:
            zones,registration,reason,unavailable=_anatomical(row,q,docs,reader,cancel,received,read_roi_missing)
            output.update(zones=zones,registration=registration,stratum=(registration or {}).get('stratum'),
                          depth_um=q['eligible_depth_um'],expected_volume_um3=(zones.get('TARGET') or {}).get('V_expected'))
            if unavailable:
                output['zone_reasons']=unavailable
            raw=zones.get('TARGET')
        if raw:
            output['expected_volume_um3']=raw['V_expected']
            output.update(signal=raw,available_native_mean=raw['J']/raw['V_raw'] if raw['V_raw'] else None)
        if not reason and kind in ('OBJECT_CONTRAST','LOG_CONTRAST'):
            points=(S.mask_contrast(row,archives,q,reader,cancel) if kind=='OBJECT_CONTRAST' else S.log_contrast(row,reader,q,cancel))
            output['objects']=points
            valid=[p['value'] for p in points if p['value'] is not None]
            output['value']=float(np.median(valid)) if valid else None
            output['reason']=None if valid else 'FLUORO_TECHNICAL_CONTRAST_UNAVAILABLE'
        elif reason or not raw or raw['J'] is None:
            if raw and raw['V_raw']==0:
                output['reason']=reason or ('FLUORO_MASK_EMPTY' if raw['V_expected']==0 and domain==P.MASK
                                            else 'FLUORO_NO_ACQUIRED_INTERSECTION')
            else:
                output['reason']=reason or 'FLUORO_NATIVE_INTEGRAL_UNAVAILABLE'
        else:
            output['value'],output['scale_root'],output['scale_profile'],output['reason'] = _scale(
                output,q,row,profiles,docs[P.BRIDGE])
    except (OSError,RuntimeError,ValueError,RouteError) as error:
        if getattr(error,'code',None)=='CANCELLED':
            raise
        output['reason']=getattr(error,'code','FLUORO_RAW_READ_FAILED')
    return output


def _aggregate(fields,q):
    is_ratio=q['estimand']=='ZONE_RATIO'
    use_net=q['estimand']=='NET_MEAN'
    # Locked rosters are used as the coverage denominator even after a scope
    # rejection. Missing fields and background are never assigned 0 intensity.
    zs=defaultdict(list)
    for f in fields:
        zs[f['stratum']].append(f)
    if q['strata_weights'] and (set(zs)-{None})!=set(q['strata_weights']):
        return None,None,'FLUORO_STRATUM_MISSING'
    if not q['strata_weights']:
        zs={None:fields}
    if not fields or any(not any(f['value'] is not None for f in rows) for rows in zs.values()):
        return None,None,'FLUORO_COMMON_MEASUREMENT_UNAVAILABLE'
    if not is_ratio and (len({(f['scale_root_profile'],f['scale_root']) for f in fields if f['value'] is not None})!=1
                         or len({f.get('mask_release',{}).get('release_id') for f in fields
                                 if f['value'] is not None and f.get('mask_release')})>1):
        return None,None,'FLUORO_COMMON_ROOT_MISMATCH'
    if is_ratio and len({f['scale_profile'] for f in fields if f['value'] is not None})!=1:
        return None,None,'FLUORO_RELATIVE_PROFILE_MISMATCH'
    strata=[]
    coverages=[]
    for label,rows in zs.items():
        expected=[(f.get('signal') or {}).get('V_expected',f['expected_volume_um3']) for f in rows]
        # Missing entire unregistered strata and field support stay unknown.
        if any(v is None for v in expected):
            return None,None,'FLUORO_EXPECTED_SUPPORT_UNKNOWN'
        active=[f for f in rows if f['value'] is not None]
        vkey='V_net' if (is_ratio or use_net) else 'V_raw'
        used=math.fsum(f['signal'][vkey] for f in active)
        f_v=M.coverage(used,math.fsum(expected))
        coverages.append(f_v)
        if f_v is None or f_v+1e-10<q['minimum_coverage']:
            return None,coverages,'FLUORO_INSUFFICIENT_ANIMAL_COVERAGE'
        if is_ratio:
            weights=[f['signal']['V_net'] if q['field_weight']=='VOLUME' else 1. for f in active]
            info=dict(mean=math.fsum(f['value']*w for f,w in zip(active,weights))/math.fsum(weights),
                      V=used,J=None)
        else:
            info=M.sum_signal([f['calibrated'] for f in active],net=use_net)
        strata.append(dict(stratum=label,coverage=f_v,fields=len(active),expected_fields=len(rows),**info))
    weights=q['strata_weights']
    value=math.fsum(s['mean']*weights[s['stratum']] for s in strata) if weights else strata[0]['mean']
    return value,strata,None


def _summaries(fields,q,inventory):
    each=defaultdict(list)
    for f in fields:
        each[f['project_id']].append(f)
    native,animals=[],[]
    for pid in q['projects']:
        local=each[pid]
        meta=inventory['members'][pid]
        per_mode=defaultdict(list)
        for f in local:
            per_mode[f['mode'],f['depth_um']].append(f)
        for (mode,depth),rows in per_mode.items():
            if q['domain']==P.MASK:
                # Kept in the field audit as observed segmentation data until
                # the generation and CHECK authority are verified.
                signals=[r['signal'] for r in rows if r['signal'] and r.get('mask_release') is not None]
            else:
                signals=[r['signal'] for r in rows if r['signal']]
            considered=[r['expected_volume_um3'] for r in rows]
            raw=M.sum_signal(signals)
            native.append(dict(project_id=pid,mode=mode,depth_um=depth,fields=len(rows),
                               V_expected=math.fsum(considered) if all(x is not None for x in considered) else None,
                               mean=raw['mean'],J=raw['J'],V_raw=raw['V'],
                               metadata='VERIFIED_CONFIGURATION' if all(r['configuration'] for r in rows) else 'PARTIAL_METADATA',
                               provenance=sorted({r['family'] for r in rows}),unit='ADU'))
        if q['scale']=='TECHNICAL':
            diagnostics=[]
            for (mode,depth),rows in per_mode.items():
                objs=[p for r in rows for p in r['objects']]
                c=[p['value'] for p in objs if p['value'] is not None]
                distr=np.percentile(c,[5,25,50,75,95]).tolist() if c else None
                diagnostics.append(dict(mode=mode,depth_um=depth,total=len(objs),numeric=len(c),distribution=distr,
                                        object_coverage=len(c)/len(objs) if objs else None))
            value,strata,reason=None,diagnostics,'FLUORO_TECHNICAL_ONLY'
        elif q['scale']=='NATIVE_DESCRIPTIVE':
            value,strata,reason=None,None,'FLUORO_NATIVE_BY_MODE_ONLY'
        else:
            value,strata,reason=_aggregate(local,q)
        included=[f for f in local if f['value'] is not None]
        comparable=bool(value is not None and q['scale']!='TECHNICAL')
        scale_ids=sorted({f.get('scale_root_profile') or f['scale_profile'] for f in included if f['scale_profile']})
        releases=sorted({f['mask_release']['release_id'] for f in included if f.get('mask_release')})
        animals.append(dict(project_id=pid,biological_unit_id=meta['biological_unit_id'],label=meta['label'],
             values=meta['values'],expected_fields=len(local),numeric_fields=len(included),
             measured_native_fields=sum(f['available_native_mean'] is not None for f in local),
             value=value,reason=reason,details=strata,scale_id=scale_ids[0] if comparable and len(scale_ids)==1 else None,
             release_id=releases[0] if len(releases)==1 else None,
             field_reasons=dict(Counter(f['reason'] for f in local if f['reason']))))
    roots={(a['scale_id'],a['release_id']) for a in animals if a['value'] is not None}
    if len(roots)>1:
        for a in animals:
            if a['value'] is not None:
                a.update(mode_specific_value=a['value'],value=None,reason='FLUORO_COMMON_ROOT_MISMATCH')
    return native,animals


def _contrast(q,fields,animals):
    group=q.get('contrast')
    if not group:
        return None
    levels=group['levels']
    scoped={a['project_id']:levels.index(a['values'][group['factor']]) for a in animals
            if a['values'].get(group['factor']) in levels}
    numeric={r['project_id']:r for r in animals if r['project_id'] in scoped and r['value'] is not None}
    cells=[dict(group=scoped[r['project_id']],project_id=r['project_id'],
                configuration=r['configuration'],stain_batch=r['stain_batch'])
           for r in fields if r['project_id'] in numeric and r['value'] is not None]
    observed={(scoped[r['project_id']],r['project_id'],r['configuration'],r['stain_batch'])
              for r in fields if r['project_id'] in scoped}
    observed_cells=[dict(group=g,project_id=p,configuration=m,stain_batch=b)
                    for g,p,m,b in sorted(observed,key=str)]
    unique={tuple(c.items()) for c in cells}
    compact=[dict(c) for c in sorted(unique,key=str)]
    instrument=M.confounding(compact,['configuration'])
    stain=M.confounding(compact,['stain_batch'])
    joint=M.confounding(compact,['configuration','stain_batch'])
    bridge_pass=q['scale']=='AFFINE' and any(f['scale_evidence']=='VERIFIED_REPEAT_TRANSFER' and
                 f['project_id'] in numeric and f['value'] is not None for f in fields)
    groups=[[a['value'] for a in numeric.values() if scoped[a['project_id']]==i] for i in range(2)]
    complete=set(numeric)==set(scoped) and all(groups)
    common=len({r['scale_id'] for r in numeric.values()})==1 and None not in {r['scale_id'] for r in numeric.values()}
    compatible_release=q['domain']!=P.MASK or len({r['release_id'] for r in numeric.values()})==1
    reason=('FLUORO_CONTRAST_SUPPORT_MISSING' if not complete else
            'FLUORO_COMMON_ROOT_MISMATCH' if not common else
            'FLUORO_MASK_GENERATION_UNVERIFIED' if not compatible_release else
            stain if stain and q['estimand']!='ZONE_RATIO' else
            (instrument or joint) if not bridge_pass and q['estimand']!='ZONE_RATIO' else None)
    means=[math.fsum(g)/len(g) if g else None for g in groups]
    return dict(factor=group['factor'],levels=levels,cells=compact,
                inventory_cells=observed_cells,
                inventory_confounds=dict(instrument=M.confounding(observed_cells,['configuration']),
                                         stain=M.confounding(observed_cells,['stain_batch'])),
                instrument=instrument,stain=stain,joint=joint,
                instrument_transfer=bridge_pass,reason=reason,descriptive_group_means=means if common else None,
                difference=means[0]-means[1] if reason is None else None,
                observed_animals=list(map(len,groups)),expected_animals=[list(scoped.values()).count(i) for i in range(2)])


def analyze(inventory,question,documents=(),*,archives=(),directories=(),root=None,reader=None,
            recompute_missing=False,cancel=None,progress=lambda *_:None,region_returns=(),mask_assets=(),
            read_roi_missing=True):
    I.validate_inventory(inventory)
    q=P.validate(question)
    require(q['schema']==P.QUESTION and q['inventory_id']==inventory['id']
            and q['experiment_id']==inventory['experiment_id'] and set(q['projects'])<=set(inventory['members'])
            and all(inventory['members'][p]['environment']==q['environment'] for p in q['projects'])
            and len({inventory['members'][p]['biological_unit_id'] for p in q['projects']})==len(q['projects']),
            'FLUORO_ROSTER','Вопрос относится к другой редакции или дублирует биологический n.')
    require(not any(inventory['members'][p]['archived'] for p in q['projects']),
            'FLUORO_ROSTER','Архивного участника нельзя автоматически включить в новый вопрос.')
    group=q.get('contrast')
    if group:
        require(group['factor'] in set(inventory['group_factors'])|set(inventory['time_factors']),
                'FLUORO_FACTOR','В закреплённой редакции нет выбранного фактора.')
    selected=[P.validate(d) for d in documents]
    require(len({d['id'] for d in selected})==len(selected) and
            all(d['experiment_id']==q['experiment_id'] and d['environment']==q['environment'] for d in selected),
            'FLUORO_PROFILE_SCOPE','Профиль другого эксперимента, среды или дубликат.')
    docs=P.index(selected)
    profiles=_profiles(q,selected)
    roster=[r for r in inventory['rows'] if r['project_id'] in q['projects'] and r['target']==q['target']]
    data=S.Archives(archives,cancel)
    from .experiment_region_backfill import Received
    received=Received(q,region_returns)
    if reader is None:
        reader=R.NativePlanes(directories)
    else:
        require(q['environment']=='SYNTHETIC','FLUORO_NATIVE_BINDING','Реальный расчёт читает проверенный нативный CZI.')
    admission={}
    fields=[]
    for i,row in enumerate(roster):
        check_cancel(cancel)
        progress(i,len(roster),'Читаю поддержанные измерения по полям')
        fields.append(_field(row,q,profiles,docs,data,reader,recompute_missing,root,admission,cancel,
                             received=received,assets=mask_assets,read_roi_missing=read_roi_missing))
    native,animals=_summaries(fields,q,inventory)
    progress(len(roster),len(roster),'Сводка готова')
    used={f['scale_profile'] for f in fields if f['scale_profile']}
    inputs=sorted({d['id'] for d in selected if d['schema'] not in (P.QUESTION,P.REPORT,P.BRIDGE_PLAN)})
    used_returns={s['source']['region_return_id'] for r in fields for s in [r['signal'],*r['zones'].values()]
                  if s and s.get('source',{}).get('region_return_id')}
    inputs=sorted(set(inputs)|used_returns)
    return P.validate(sealed(dict(schema=P.REPORT,experiment_id=q['experiment_id'],environment=q['environment'],
        target=q['target'], question=q, inventory_id=inventory['id'],inventory_design=inventory['design'],
        inputs=inputs,profiles_used=sorted(used),native=native,animals=animals,operator=operator(),fields=fields,
        contrast=_contrast(q,fields,animals),unit='1' if q['scale'] in ('TECHNICAL','WITHIN_FIELD') else 'ADU',
        scientific_qualification=False,
        status='MEASURED' if any(a['value'] is not None for a in animals) else
               'TECHNICAL_ONLY' if q['scale']=='TECHNICAL' else
               'DESCRIPTIVE_ONLY' if q['scale']=='NATIVE_DESCRIPTIVE' else 'HOLD')))
