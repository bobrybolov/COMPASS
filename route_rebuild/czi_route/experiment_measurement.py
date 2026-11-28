"""D07 version-dispatched measurement/eligibility adapter shared by GUI and CLI."""
from collections import defaultdict
from copy import deepcopy
import math
from pathlib import Path

from . import experiment_comparison_metrics as L, experiment_comparison as E
from . import experiment_measurement_math as N, experiment_measurement_registry as R
from .experiment_measurement_sources import Evidence
from .analysis_contracts import read,require,sealed,verify_sealed,identity,atomic_json
from .analysis_dataset_math import number,ratio,kept

NORMALIZATION='compass.experiment-normalization-profile/2'
CALIBRATION='compass.experiment-raw-calibration/2'
REFERENCE='compass.experiment-measurement-reference/1'
OPERATOR=R.VERSION


def query(value):
    q=dict(L.DEFAULT_QUERY,**value);metric=q['metric']
    require(metric in R.METRICS,'MEASUREMENT_ENDPOINT','Неизвестный показатель D07.')
    extras={k:q.pop(k) for k in ('feature','component','radius_um','cluster_mode') if k in q}
    # Reuse the scientific axes validator, independently of the extended registry.
    check={**q,'metric':metric if metric in L.METRICS else 'DENSITY'}
    L.query(check)
    if metric in ('RATIO_N_RESIDUAL','RATIO_V_RESIDUAL'):
        require(q['target'] in ['/'.join(p) for p in zip(L.TARGETS,L.TARGETS[1:])],
                'MEASUREMENT_RESIDUAL_PAIR','Остаточная модель закреплена для AF488/AF647 и AF647/DAPI.')
    if metric in ('MORPH_MEDIAN','OBJECT_RAW_MEDIAN'):
        feature=extras.get('feature','volume_um3')
        require(feature in ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3'),
                'MEASUREMENT_FEATURE','Неизвестный морфометрический признак.')
        extras['feature']=feature
    if metric=='CLUSTER_SHARE':
        require(type(extras.get('component')) is int and 0<=extras['component']<128,'MEASUREMENT_COMPONENT','Нужен исходный номер компонента frozen модели (от 0).')
        extras.setdefault('cluster_mode','MORPHOLOGY_FLUORESCENCE')
        require(extras['cluster_mode'] in ('MORPHOLOGY','MORPHOLOGY_FLUORESCENCE'),'MEASUREMENT_COMPONENT','Выберите одно семейство кластеров.')
    if metric.startswith('SPATIAL_'):
        require(number(extras.get('radius_um')) and extras['radius_um']>0,'MEASUREMENT_RADIUS','Нужен физический радиус.')
    return dict(q,**extras)


def normalization(value):
    require(value.get('schema') in (None,NORMALIZATION),'MEASUREMENT_VERSION',
            'Профиль /1 сохраняет прежнюю семантику. Создайте отдельный профиль D07 /2.')
    old=L.normalization({k:v for k,v in value.items() if k in ('mode','minimum_coverage','strata_weights','frame')})
    support=value.get('support_interpretation','FIELD_INSTANCE')
    require(support in ('FIELD_INSTANCE','REGISTERED_UNION'),'MEASUREMENT_SUPPORT','Выберите смысл физической опоры.')
    pairs=value.get('pair_coverage','FULL_DECLARED')
    require(pairs in ('FULL_DECLARED','AVAILABLE_PAIRED'),'MEASUREMENT_PAIRS','Выберите объявленный состав пары.')
    cal=value.get('raw_calibration')
    if cal:
        verify_sealed(cal,CALIBRATION)
        require(cal.get('qualification') in ('VERIFIED_REFERENCE','VERIFIED_REPEAT_TRANSFER') and isinstance(cal.get('evidence'),dict)
                and cal.get('scale_unit') and cal.get('background_policy') and cal.get('families'),
                'RAW_SCALE_UNRESOLVED','Нужна независимая квалифицированная RAW-калибровка.')
        if cal['qualification']=='VERIFIED_REPEAT_TRANSFER':
            from .analysis_input_passport import is_sha
            proof=cal.get('repeat_proof',{})
            require(cal.get('scope_policy')=='M06B_ONLY' and is_sha(cal['evidence'].get('sha256'))
                    and all(is_sha(proof.get(k)) for k in ('transfer_id','plan_id','inventory_id','partition','verification'))
                    and all(isinstance(proof.get(k),list) and proof[k] and all(map(is_sha,proof[k]))
                            for k in ('raw_pairs','registrations')),
                    'RAW_SCALE_UNRESOLVED','Перенос без проверенной регистрации, подбора и независимого CHECK.')
        keys=set()
        for row in cal['families']:
            key=row['target'],row['family'];limits=row['range_ADU']
            require(key not in keys and key[0] in L.TARGETS and key[1]
                and len(limits)==2 and all(number(x) for x in limits) and limits[0]<limits[1]
                and number(row['a']) and row['a']>0 and number(row['b'])
                and row.get('detector') and row.get('acquisition')
                and number(row.get('uncertainty')) and row['uncertainty']>=0
                and number(row.get('maximum_saturation_fraction')) and 0<=row['maximum_saturation_fraction']<=1,
                'RAW_SCALE_UNRESOLVED','Нет диапазона, detector/acquisition, uncertainty или допуска насыщения.')
            keys.add(key)
    refs=value.get('references',{})
    require(isinstance(refs,dict) and set(refs)<={'Z','P16','CLUSTERS','SPATIAL'},'MEASUREMENT_REFERENCE','Неизвестное семейство reference.')
    for kind,ref in refs.items():
        verify_sealed(ref,REFERENCE)
        require(ref.get('kind')==kind and ref.get('operator') and ref.get('definition_sha256') and ref.get('evidence')
                and ref.get('qualification')=='FROZEN_COMPATIBLE_REFERENCE',
                'MEASUREMENT_REFERENCE','Reference требует kind/operator/definition/evidence.')
    return sealed(dict(schema=NORMALIZATION,mode=old['mode'],minimum_coverage=old['minimum_coverage'],
        strata_weights=old['strata_weights'],frame=old['frame'],raw_calibration=cal,
        support_interpretation=support,pair_coverage=pairs,references=refs,
        residual_assumption='OMEGA_MINUS_UNION_B;ORIGINAL_A_COUNTS',depth_policy='40_FROM_FIXED_PARENT',
        numerical_tolerance=dict(rtol=1e-9,atol=1e-8)))


def import_calibration(root,path,evidence_path=None):
    """Bind an external reference into the same immutable evidence pool."""
    cal=normalization(dict(raw_calibration=read(path)))['raw_calibration']
    if evidence_path:
        evidence=cal['evidence']
        expected=evidence.get('sha256')
        require(isinstance(expected,str) and len(expected)==64,'RAW_SCALE_UNRESOLVED',
                'В калибровке нет контрольной суммы файла эталона.')
        ref=E.M.capture(root,evidence_path,expected_sha256=expected)
        require(evidence.get('bytes',ref['bytes'])==ref['bytes'],'RAW_SCALE_UNRESOLVED',
                'Размер эталона отличается от калибровочного манифеста.')
        cal=sealed(dict(cal,evidence=ref))
    E.M.checked(root,cal['evidence'])
    return cal


def verify_evidence(root,profile):
    frame=L.verify_evidence(root,profile)
    for ref in profile['references'].values():E.M.checked(root,ref['evidence'])
    return frame


def load_profile(root,ref):
    value=E.load(root,ref,None)
    require(value['schema'] in (L.NORMALIZATION,NORMALIZATION),'MEASUREMENT_VERSION','Неизвестная версия профиля.')
    normalized=normalization(value) if value['schema']==NORMALIZATION else L.normalization(value)
    require(normalized==value,'MEASUREMENT_VERSION','Профиль не соответствует своей версии.')
    return value


def _coverage(metric,profile,q):
    if metric.get('eligible') is False:return False
    if metric.get('reason') in ('SUPPORT_INCONSISTENT','NATIVE_CONSERVATION_FAILED'):return False
    return L._coverage(metric,profile,q)


def _comparable(q,profile,bindings,flags,frame):
    # Unlike scalar/1, collect independent causes instead of early return on RAW.
    reasons=list(flags)
    needs_model=R.endpoint(q['metric'])['requires_common_model'] or bool(q.get('scenario'))
    check=q if needs_model else {**q,'metric':'V'}
    _,old=L._comparable(check,{**profile,'raw_calibration':None},bindings,[],frame)
    if q['metric'].startswith('NET_') and (profile.get('raw_calibration') or {}).get('background_policy')==N.NET_BACKGROUND:
        old=[r for r in old if r!='NET_BACKGROUND_POLICY_UNQUALIFIED']
    reasons.extend(old)
    if not bindings:reasons.append('WAIT_ANALYSIS')
    hard=any(r.startswith(('MEASUREMENT_CONFOUNDED','PHYSICAL_FRAME_MISMATCH','SUPPORT_INCONSISTENT')) for r in reasons)
    blocked=any(r.startswith(('RAW_','LOCAL_LABELS_NOT_ALIGNED','REFERENCE_','REGISTERED_UNION_','WAIT_','COMMON_P10_')) for r in reasons)
    return ('NOT_COMPARABLE' if hard else 'UNKNOWN' if blocked or profile['mode']=='COMMON_FROZEN' and reasons
            else 'DESCRIPTIVE_WITH_LIMITATIONS' if reasons else 'COMPARABLE'),sorted(set(reasons))


def _scenario(binding,q):
    if not q.get('scenario'):return None
    candidates=[(k,v) for k,v in binding['recipes'].items() if L.scenario_semantics(v)==q['scenario']]
    require(len(candidates)==1,'MEASUREMENT_SCENARIO','Нет единственного совместимого сценария.')
    k,v=candidates[0];r=v['recipe']
    require(all(r[x]==q[x] for x in ('cohort','domain','count_rule')) and r['correction']['mode']=='OFF',
            'MEASUREMENT_SCENARIO','Оси или CHECK-коррекция сценария относятся к другому estimand.')
    return k,v


def _pairs(ev,rows,q,expected):
    by=defaultdict(dict)
    for r in rows:by[r['scene_id']][r['target']]=r
    ta,tb=q['target'].split('/');pair_rows=ev.table('PAIRED_SCENES')
    parts=[];issues=[]
    for scene,targets in sorted(by.items()):
        a,b=targets.get(ta),targets.get(tb)
        if not a or not b:issues.append('MISSING_PAIRED_CHANNEL');continue
        if not all(number(r.get(k)) for r in (a,b) for k in ('V','Vm')):issues.append('PAIRED_SUPPORT_UNAVAILABLE');continue
        ok,why=ev.pair_frames(a,b)
        if not ok:issues.append(why);continue
        if a['domain_id']!=b['domain_id'] or not N.close(a['V'],b['V']):issues.append('PHYSICAL_FRAME_MISMATCH');continue
        p=next((r for r in pair_rows if r['scene_id']==scene and {r['A'],r['B']}=={ta,tb}
            and all(r.get(k)==q[k] for k in ('domain','filter','count_rule')) and r['depth']=='OBSERVED_CORE'
            and set(r['source_ids'])=={a['support_key'],b['support_key']}),None)
        inter=p['V_intersect'] if p else None
        if q['metric'] in ('DICE','OVERLAP_A','OVERLAP_B') and inter is None:
            inter,why=ev.intersection(a,b,q)
            if inter is None:issues.append(why)
        scaled=N.scaled([a,b],q['depth'])
        if any(not number(r.get('V')) for r in scaled):
            issues.append('PARENT_SCALE_UNAVAILABLE_OR_CHANGED');continue
        if q['depth']!='OBSERVED_CORE' and not N.close(scaled[0]['V'],scaled[1]['V']):
            issues.append('PAIRED_PARENT_SCALE_MISMATCH');continue
        k=(scaled[0]['V']/a['V']) if a['V'] else 1.
        parts.append((scaled[0],scaled[1],inter*k if number(inter) else None))
    result=N.paired(parts,q,len(expected));result['pair_coverage']=dict(expected_scenes=sorted(expected),retained_scenes=[a['scene_id'] for a,b,p in parts],
        lost_scenes=sorted(expected-{a['scene_id'] for a,b,p in parts}))
    return result,issues


def reduce(ev,rows,q,expected):
    if q['metric'] in R.PAIR:return _pairs(ev,rows,q,expected)
    if q['metric'] in (*R.TECHNICAL,*R.EXTRA):
        from .experiment_measurement_families import family_metric
        return family_metric(ev,rows,q,expected)
    return N.scalar(N.scaled(rows,q['depth']),q,len(expected)),[]


def _semantic_proof(binding,q,profile,result,rows,*,runtime_value=None):
    result=dict(result)
    pins=runtime_value if runtime_value is not None else runtime()
    result.update(metric_id=q['metric'],metric_version=2,endpoint=R.endpoint(q['metric'],q),
        measurement_semantics_sha256=R.semantics(q,profile),
        provenance_sha256=identity(dict(binding_id=binding['id'],sources=B_numeric(binding),models=binding['models'],
            generation=binding['generation'],cohort=binding['cohort_id'],query=q,profile=profile,runtime=pins)),
        binding_id=binding['id'],generation=binding['generation'],cohort_id=binding['cohort_id'],
        environment=binding['environment'],scientific_qualification=False,
        acquisition_families=sorted({r.get('family') for r in rows},key=str),source_commits=B_numeric(binding),
        support_interpretation=result.get('support_interpretation',profile['support_interpretation']),
        operator=OPERATOR)
    result['runtime']=pins
    if result.get('strata'):
        result['effective_metric_id']=q['metric']+'__FIXED_STRATUM_MEAN'
        result['strata_estimand']='FIXED_WEIGHT_MEAN_OF_STRATUM_ENDPOINTS;NOT_RATIO_OF_STANDARDIZED_DENSITIES'
    result['row_sha256']=identity(result)
    return result


def B_numeric(binding):return L.B.numeric_refs({k:v for k,v in binding['sources'].items() if k!='publication'})


def runtime():
    from importlib.metadata import version
    from .analysis_contracts import file_hash
    import sys
    names=('experiment_measurement.py','experiment_measurement_math.py','experiment_measurement_registry.py',
        'experiment_measurement_sources.py','experiment_measurement_families.py','experiment_comparison_metrics.py',
        'analysis_dataset_math.py','analysis_scenario_metrics.py','analysis_native_domains.py',
        'analysis_spatial_geometry.py','analysis_spatial_kernels.py')
    return dict(code={n:file_hash(Path(__file__).parent/n) for n in names},
                python=list(sys.version_info[:3]),packages={p:version(p) for p in ('numpy','scipy','tifffile')})


def observation(root,member,ref,q,profile,*,_evidence=None,_runtime=None):
    path,binding=(_evidence.path,_evidence.binding) if _evidence is not None else L.B.open_binding(root,ref)
    require(binding['id']==ref['id'],'COMPARISON_BINDING_CHANGED','Evidence относится к другой сводке.')
    require(all(binding[k]==member[k] for k in ('project_id','observation_id','biological_unit_id','environment')),
            'COMPARISON_BINDING_PROJECT','Сводка другого наблюдения.')
    if q['cohort']=='QC_SELECTED' and binding['environment']=='REAL' and not binding['owner_acceptance']:
        result=N.missing('WAIT_CONFIRMED_QC',observed_value=None,observed_unit=None,
            observed_numerator=None,observed_denominator=None,unnormalized_value=None,eligible=False)
        return _semantic_proof(binding,q,profile,result,[],runtime_value=_runtime),binding,['WAIT_CONFIRMED_QC']
    ev=_evidence if _evidence is not None else Evidence(path,binding,locators=ref.get('sources'))
    try:
        found=_scenario(binding,q);rows,expected=ev.supports(q,found)
        observed_q={**q,'depth':'OBSERVED_CORE'};observed,_=reduce(ev,rows,observed_q,expected)
        raw_by_family=None
        if (L.is_raw(q['metric']) or q['metric']=='OBJECT_RAW_MEDIAN') and len({r.get('family') for r in rows})>1:
            raw_by_family={}
            for family in sorted({r.get('family') for r in rows},key=str):
                parts=[r for r in rows if r.get('family')==family]
                raw_by_family[str(family)]=reduce(ev,parts,dict(observed_q,family=family),{r['scene_id'] for r in parts})[0]
            observed=dict(observed,value=None,numerator=None,denominator=None,reason='MIXED_NATIVE_RAW_FAMILIES')
        result,issues=reduce(ev,rows,q,expected)
        union_missing=profile['support_interpretation']=='REGISTERED_UNION'
        if union_missing:issues.append('REGISTERED_UNION_PARTITION_AND_OWNERSHIP_REQUIRED')
        if L.is_raw(q['metric']) or q['metric']=='OBJECT_RAW_MEDIAN':
            transformed,why=N.calibrated(rows,profile['raw_calibration'],metric=q['metric'],
                                         require_metadata=q['metric']=='OBJECT_RAW_MEDIAN')
            issues.extend(why)
            if why:
                result=N.missing(why[0],len(expected))
                issues.append('RAW_SCALE_UNRESOLVED')
            elif q['metric']=='OBJECT_RAW_MEDIAN':
                from .experiment_measurement_families import object_raw_calibrated
                result=object_raw_calibrated(ev,q,expected,profile['raw_calibration'])
            else:result,_=reduce(ev,transformed,q,expected)
        weights=profile['strata_weights']
        if weights and not any(r.startswith(('RAW_','REGISTERED_UNION_')) for r in issues):
            proof=member.get('strata_evidence');mapping=member.get('strata',{})
            if not proof or mapping!=E.read_strata(E.M.checked(root,proof)) or not expected<=set(mapping):
                result=N.missing('MISSING_REQUIRED_STRATUM',len(expected))
            elif q['metric'] in L.ADDITIVE:
                result=N.missing('STRATA_ESTIMAND_UNSUPPORTED',len(expected))
            else:
                selected=transformed if L.is_raw(q['metric']) and not why else rows
                parts={}
                for h in weights:
                    roster={s for s in expected if mapping[s]==h}
                    if q['metric']=='OBJECT_RAW_MEDIAN':
                        part=object_raw_calibrated(ev,q,roster,profile['raw_calibration'])
                    else:part,_=reduce(ev,[r for r in selected if r['scene_id'] in roster],q,roster)
                    if not _coverage(part,profile,q):part=dict(part,value=None)
                    parts[h]=part
                std=N.standardize(parts,weights);result.update(std)
                if std.get('reason'):result['state']='MISSING';result['reason']=std['reason']
        # No later intensity transform may replace an unavailable union with a
        # numeric FIELD_INSTANCE result. Native observations remain below.
        if union_missing:result=N.missing('REGISTERED_UNION_PARTITION_AND_OWNERSHIP_REQUIRED',len(expected))
        family=R.endpoint(q['metric'])['family'];reference=profile['references'].get(family)
        if family in ('Z','P16','CLUSTERS','SPATIAL'):
            if not reference:issues.append('REFERENCE_'+family+'_UNQUALIFIED')
            elif reference['definition_sha256'] not in result.get('definition_sha256s',[]):issues.append('REFERENCE_'+family+'_MISMATCH')
        if profile['pair_coverage']=='FULL_DECLARED' and q['metric'] in R.PAIR and result['coverage']['numeric']<len(expected):
            issues.append('INCOMPLETE_DECLARED_PAIR')
        elif profile['pair_coverage']=='AVAILABLE_PAIRED' and q['metric'] in R.PAIR:
            c=result['coverage'];result['coverage']=dict(c,declared_expected=c['expected'],declared_fraction=ratio(c['numeric'],c['expected']),
                expected=c['numeric'],expected_scope='AVAILABLE_PAIRED')
            issues=['AVAILABLE_PAIRED_DROPPED:'+r if r in ('MISSING_PAIRED_CHANNEL','PHYSICAL_FRAME_MISMATCH','PHYSICAL_FRAME_UNKNOWN','PAIRED_SUPPORT_UNAVAILABLE') else r for r in issues]
        if profile['raw_calibration'] and (L.is_raw(q['metric']) or q['metric']=='OBJECT_RAW_MEDIAN') and number(result['value']):
            result['calibration_id']=profile['raw_calibration']['id']
            if q['metric']!='OBJECT_RAW_MEDIAN':
                result['unit']=(result.get('unit') or 'ADU').replace('ADU',profile['raw_calibration']['scale_unit'])
        result.update(observed_value=observed['value'],observed_unit=observed.get('unit'),observed_numerator=observed['numerator'],observed_denominator=observed['denominator'],
            observed_coverage=observed['coverage'],observed_state=observed['state'],observed_reason=observed.get('reason'),
            unnormalized_value=observed['value'],recovery={str(k):v for k,v in ev.recovery.items()},
            reasons=sorted(set(issues+([result['reason']] if result.get('reason') else []))))
        if raw_by_family is not None:result['native_RAW_by_family']=raw_by_family
        # One missing endpoint never silently excludes another channel/metric.
        result['eligible']=number(result['value']) and _coverage(result,profile,q) and not any(
            r.startswith(('RAW_','REFERENCE_','REGISTERED_UNION_','PHYSICAL_FRAME_','INCOMPLETE_DECLARED_PAIR')) for r in issues)
        return _semantic_proof(binding,q,profile,result,rows,runtime_value=_runtime),binding,sorted(set(issues))
    finally:
        if _evidence is None:ev.close()


def preview(root,project_id,binding_id,query_value,profile_value):
    base=E.M.read(root);state=E.read_registry(root,base);member=E.members(base,state)[E.M.canonical(base,project_id)]
    ref=next((r for r in state['bindings'].get(member['project_id'],[]) if r['id']==binding_id),None)
    require(ref,'WAIT_ANALYSIS','Выберите закреплённую сводку проекта.')
    q=query(query_value);profile=normalization(profile_value);verify_evidence(root,profile)
    result,binding,flags=observation(root,member,ref,q,profile)
    status,reasons=_comparable(q,profile,[binding],flags,L.verify_evidence(root,profile))
    return sealed(dict(schema='compass.experiment-measurement-preview/2',project_id=member['project_id'],
        biological_unit_id=member['biological_unit_id'],observation_id=member['observation_id'],query=q,profile=profile,
        result=result,comparability_status=status,eligibility_reasons=sorted(set(reasons+result.get('reasons',[]))),
        scientific_qualification=False,environment=member['environment'],biological_n=1 if member['environment']=='REAL' else 0,
        virtual_n=1 if member['environment']=='SYNTHETIC' else 0,composite_revision=list(E.revisions(base,state))))


def save_preview(path,value):
    verify_sealed(value,'compass.experiment-measurement-preview/2');atomic_json(Path(path),value)


def main(argv=None):
    import argparse,json
    p=argparse.ArgumentParser(description='D07 · frozen numerical preview; no inference or source mutation')
    p.add_argument('experiment');p.add_argument('project_id');p.add_argument('binding_id');p.add_argument('--request',required=True);p.add_argument('--output',required=True)
    a=p.parse_args(argv);request=read(a.request)
    if request.get('schema')=='compass.experiment-measurement-preview/2':
        verify_sealed(request,'compass.experiment-measurement-preview/2')
        require(request['project_id']==a.project_id and request['result']['binding_id']==a.binding_id,
                'MEASUREMENT_SOURCE_CHANGED','Preview относится к другому проекту или binding.')
        profile=request['profile']
    else:profile=request.get('normalization',{})
    v=preview(a.experiment,a.project_id,a.binding_id,request['query'],profile);save_preview(a.output,v)
    print(json.dumps(dict(state='SAVED',id=v['id'],value=v['result']['value'],reasons=v['eligibility_reasons']),ensure_ascii=False))


if __name__=='__main__':main()
