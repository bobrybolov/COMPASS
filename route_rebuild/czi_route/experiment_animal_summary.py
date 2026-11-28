"""D07/D08 adapter for the addressed project summaries and their analytic values."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from . import analysis_summary_analytics as A, analysis_summary as S
from . import experiment_comparison as E, experiment_comparison_metrics as L
from . import experiment_measurement as D07, experiment_measurement_math as N, experiment_question_math as D08
from .analysis_contracts import require, sealed, verify_sealed
from .analysis_dataset_math import number, ratio
from .core import check_cancel, identity

SCHEMA = 'compass.experiment-animal-summary/1'
OPERATOR = 'compass.experiment-measurement/2+animal-summary/1'
STRUCTURAL = ('route','mode','method','profile_sha256','preparation_sha256',
              'model_input_contract_sha256','inference_profile_sha256','model_sha256')
RELATIVE = frozenset(('DENSITY','N','V','MASK_V','FREE_V','RATIO_N','RATIO_V','RATIO_N_RESIDUAL',
                      'RATIO_V_RESIDUAL','CLUSTER_DENSITY','NN_MEDIAN','SPATIAL_K','MORPH_MEDIAN',
                      'MORPH_FRAGMENT_MEDIAN'))
PROPORTION = frozenset(('MASK_FRACTION','DICE','OVERLAP_A','OVERLAP_B','ANCHOR_FRACTION_IN_DONOR',
                        'RAW_MASK_SIGNAL_FRACTION','RAW_SUPPORT_COVERAGE','NET_VOLUME_COVERAGE',
                        'CLUSTER_SHARE','CLUSTER_COVERAGE','SPATIAL_F','SPATIAL_G',
                        'TH_POS_IN_NEUN','NEUN_DAPI_LINK_SHARE',*([m for m in A.R.TECHNICAL if m.startswith('P16')])))


def inputs(summary_path,archive=None):
    summary,view=S.read(summary_path)
    return A.Animal(summary,archive),view


def validate_member(animal,member):
    c=animal.context;p=c['project'];canonical=member['project_id'];bio=member['biological_unit_id']
    if p['state']=='REGISTERED':
        valid=p['canonical_project_id']==canonical and p['biological_unit_id']==bio
    else:
        valid=c['source_project_id']==canonical and p.get('biological_unit_id') in (None,bio)
    require(valid,'ANIMAL_BINDING_PROJECT','Сводка относится к другому проекту или животному.')
    require(animal.summary['biological_n']==1,'ANIMAL_BINDING_PROJECT','Нужен снимок одного животного.')
    group=c['group']
    if animal.archive.root:
        declared={r.get('environment_kind') for r in animal.archive.manifest['summary'].get('models',[])
                  if isinstance(r,dict) and r.get('analysis_group',group)==group}
        declared.discard(None)
        require(not declared or declared=={member['environment']},'ANIMAL_BINDING_PROJECT',
                'В сводке другая среда расчёта.')
    require(all(member.get('values',{}).get(k)==v for k,v in p.get('factors',{}).items()),
            'ANIMAL_FACTOR_CHANGED','Закреплённые значения факторов расходятся с редакцией дизайна.')


def _check_model(bindings,target):
    models=[b['models'][target] for b in bindings]
    for pin in STRUCTURAL:
        values=[m[pin] for m in models]
        if pin=='preparation_sha256':
            pins=[m['preparation_policy_sha256'] for m in models]
            same_input=(all(len(v)==1 and v[0] for v in values) and all(v==values[0] for v in values))
            if all(any(p) for p in pins) or not same_input:
                pin='preparation_policy_sha256'
                if any(not v or None in v for v in values):
                    yield f'PROVENANCE_UNKNOWN:{target}:{pin}'
                    continue
                values=pins
        known=[v for v in values if v and None not in v]
        if len(known)!=len(values):
            yield f'PROVENANCE_UNKNOWN:{target}:{pin}'
        if any(len(v)>1 for v in known) or len({identity(v) for v in known})>1:
            yield f'MEASUREMENT_CONFOUNDED:{target}:{pin}'


def uses_p10(query):
    name=query['metric']
    return (query['count_rule']=='N_P10' and name in A.COUNTS_SENSITIVE
            or query['zone']!='WHOLE' and name not in (*A.SPATIAL,*A.DIAGNOSTICS)
            or name.startswith('Z_') or name in A.CLUSTERS)


def prepare_common(root,base,state,animals,query,question,*,assets=None,cache=None,cancel=None,progress=lambda *_:None):
    """Make addressed revisions on the retained masks only for P10-dependent queries."""
    from . import experiment_p10 as H
    from .core import Cancelled, RouteError

    profile=H.active(root,base,state,question['environment']) if uses_p10(query) else None
    if profile is None:
        return animals,{}
    selected=E.members(base,state)
    output,diagnostics=dict(animals),{}
    for pid,animal in sorted(animals.items()):
        check_cancel(cancel)
        member=selected[pid]
        if (member['archived'] or member['environment']!=question['environment']
                or not any(L.matches(term,member['values']) for term in question['terms'])):
            continue
        original=animal.summary['id']
        detail=dict(parent_summary_id=original,reference_id=profile['id'])
        try:
            scope=H.scope_for(profile,root,base,state,animal.context['source_project_id'],member['environment'])
            require(scope and scope['project_id']==pid,'COMMON_P10_SCOPE','Сводка относится к другой области эксперимента.')
            pin=animal.context.get('p10_reference') or {}
            if pin.get('reference_id')==profile['id'] and pin.get('scope')==scope:
                result=animal
            else:
                path=Path(cache)/(identity(dict(parent=original,scope=scope['id']))+'.json') if cache else None
                if path is not None and path.is_file():
                    summary,_=S.read(path,cancel=cancel)
                    parent=summary['input']
                    require(parent.get('p10_parent_summary_id')==original and parent['p10_reference']['scope']==scope,
                            'COMMON_P10_CACHE','Сохранённая сводка относится к другому пересчёту.')
                else:
                    require(animal.archive.root,'COMMON_P10_FIELDS_REQUIRED','Подключите численный снимок и контекстные маски.')
                    experiment=root if animal.context['project']['state']=='REGISTERED' else None
                    source=A.P.open_source(animal.archive.root,experiment=experiment,cancel=cancel)
                    asset=(assets or {}).get(pid)
                    if asset is None:
                        nearby=animal.archive.root.parent/'assets'
                        asset=nearby if nearby.is_dir() else None
                    def field_progress(stage,i,n):
                        progress(f"{member['biological_unit_id']} · {stage} · общий P10",i,n)
                    summary=S.build(source,animal.context['group'],assets=asset,
                                    previous=animal.summary,common_reference=(profile,scope),
                                    checkpoint=Path(cache)/'fields' if cache else None,workers=2,
                                    progress=field_progress,cancel=cancel)
                    if path is not None:
                        path.parent.mkdir(parents=True,exist_ok=True)
                        S.write(path,summary,S.view(summary,zone='INNER',count_rule='N_P10'),cancel=cancel)
                result=A.Animal(summary,animal.archive.root)
            output[pid]=result
            diagnostics[pid]=dict(detail,state='READY',summary_id=result.summary['id'])
        except Cancelled:
            raise
        except RouteError as error:
            diagnostics[pid]=dict(detail,state='WAIT_INPUT',reason=error.code,details=error.details)
    return output,diagnostics


def _requires_scale(metric):
    return metric in A.NATIVE_SIGNAL and metric not in A.SIGNAL_GEOMETRIC


def save_af488_frame(root, animals, *, sampling_rule, reviewer, expected):
    from .learning_af488 import TARGET, active
    from .learning_common import capture_json
    from .experiment_p10 import active as active_p10
    from datetime import datetime, timezone
    base=E.M.read(root)
    state=E.read_registry(root,base)
    require(E.revisions(base,state)==tuple(expected),'ANIMAL_DESIGN_CHANGED','Обновите редакцию эксперимента.')
    members=E.members(base,state)
    require(len(animals)>=2 and set(animals)<=set(members) and all(not members[p]['archived'] for p in animals),
            'COMPARISON_FRAME','Выберите сводки как минимум двух активных животных.')
    environments={members[p]['environment'] for p in animals}
    require(len(environments)==1 and len({members[p]['biological_unit_id'] for p in animals})==len(animals),
            'COMPARISON_FRAME','Нужны разные животные одной вычислительной среды.')
    environment=environments.pop()
    release=active(base,environment)
    p10=active_p10(root,base,state,environment)
    require(release and p10,'COMPARISON_FRAME','Сначала закрепите общий AF488 и P10.')
    operator=release[1]['candidate']['operator']
    for pid,animal in animals.items():
        validate_member(animal,members[pid])
        ctx=animal.context
        qc=ctx['rosters'].get('QC_SELECTED') or {}
        require(ctx.get('common_operator_id')==operator['id'] and ctx.get('target_scope')==[TARGET]
                and (ctx.get('p10_reference') or {}).get('reference_id')==p10['id']
                and qc.get('scene_ids') and all(not animal.summary['fields'][s]['reason'] for s in qc['scene_ids']),
                'COMPARISON_FRAME','Сводке нужны общий оператор и P10, доступные поля и состав QC.',project=pid)
    proof=sealed(dict(schema=L.AF488_FIELD_FRAME,scope='FIELD_INSTANCE',experiment_id=base['experiment_id'],
        environment=environment,operator_id=operator['id'],p10_reference=p10['id'],
        domains=[A.DOMAINS['WHOLE'],A.DOMAINS['INNER'],A.DOMAINS['OUTER']],
        overlap_policy='ACCOUNT_AS_FIELD_INSTANCES',sampling_rule=E.text(sampling_rule,maximum=4000),
        approval=dict(reviewer=E.text(reviewer),at=datetime.now(timezone.utc).isoformat()),
        bindings={pid:animal.summary['id'] for pid,animal in animals.items()}))
    frame=dict(scope=proof['scope'],contract=L.AF488_FIELD_FRAME,evidence=capture_json(root,proof))
    return E.save_profile(root,dict(schema=D07.NORMALIZATION,mode='COMMON_FROZEN',frame=frame),
                          expected=expected,label='AF488 · сопоставимые наблюдаемые поля')


class Adapter:
    OPERATOR=OPERATOR
    normalization=staticmethod(D07.normalization)
    verify_evidence=staticmethod(D07.verify_evidence)

    def __init__(self,animals,cancel,common_p10=None,common_af488=None):
        self.animals,self.cancel=animals,cancel
        self.common_p10=common_p10
        self.common_af488=common_af488
        self.by_project={}
        self.measurements={}
        self.proofs={}

    def query(self,value):
        q=A.query(**value)
        target=q['target']
        other=q['partner'] if q['metric'] in A.PAIR else A.G.TARGETS[1] if q['metric']=='TH_RAW_IN_NEUN' else q['donor']
        return dict(q,target=target+('/'+other if other else ''),animal_query=q,
                    domain=A.DOMAINS[q['zone']])

    def _binding(self,animal,member,cancel):
        p=animal.context;source_models=animal.archive.table('MODEL_PROVENANCE',cancel)
        models={}
        for target in A.G.TARGETS:
            rows=[r for r in source_models if r['target']==target]
            models[target]={k:sorted({r.get(k) for r in rows},key=str) for k in (*STRUCTURAL,'preparation_policy_sha256')}
        return dict(id=animal.summary['id'],source_project_id=p['source_project_id'],project_id=member['project_id'],
            generation=p['group'],cohort_id=None,alias_id=(p['project'].get('authority') or {}).get('alias_id'),
            sources={'M03':dict(id=animal.summary['id'],snapshot_id=p['snapshot_id'],commit_sha256=p['commit_sha256'])},
            models=models,scenario_operator=None)

    def observation(self,root,member,ref,q,profile):
        check_cancel(self.cancel)
        pid=member['project_id'];animal=self.animals[pid]
        validate_member(animal,member)
        require(ref['id']==animal.summary['id'],'ANIMAL_BINDING_CHANGED','Редакция сводки изменилась.')
        query=q['animal_query'];cohort=query['cohort']
        if cohort not in animal.context['rosters'] or S.pair_id(query['target_profile'],query['donor_profile']) not in animal.context['profiles']:
            result=A._cell(None,None,None,A.unit_and_formula(query)['unit'],[],0,reason='SCENARIO_NOT_IN_SUMMARY')
            record=None
        else:
            record=animal.measure(query,cancel=self.cancel,calibration=profile['raw_calibration'] if _requires_scale(query['metric']) else None)
            record,normalization_issue=self.standardized(root,animal,member,record,profile,q)
            result=dict(record['card'])
        binding=self._binding(animal,member,self.cancel)
        if cohort in animal.context['rosters']:binding['cohort_id']=animal.context['rosters'][cohort]['id']
        self.by_project[pid]=binding
        self.measurements[pid]=record
        flags=[]
        if record is None:
            flags.append('SCENARIO_NOT_IN_SUMMARY')
        else:
            if normalization_issue:
                flags.append(normalization_issue)
            self.proofs[pid]=dict(reference_id=result.get('reference_id'),reference_sha256=result.get('reference_sha256'),
                spatial_runs=result.get('spatial_runs'),p10=(animal.context.get('p10_reference') or {}).get('reference_id'),
                mask_protocol=animal.context['mask_protocol']['id'],signal_scale=result.get('raw_calibration'),
                p16=(animal.context.get('p16_revision') or {}).get('revision'),
                actual_support=result.get('actual_support') or result.get('native_domain') or q['domain'])
            if animal.context.get('common_operator_id'):
                self.proofs[pid]['common_operator_id']=animal.context['common_operator_id']
        if _requires_scale(query['metric']) and not result.get('raw_calibration'):
            flags.append('RAW_SCALE_UNRESOLVED')
            if result.get('reason') and (profile['raw_calibration'] or result['reason'] in (
                    'RAW_FAMILY_UNRESOLVED','MIXED_NATIVE_RAW_FAMILIES')):
                flags.append(result['reason'])
        if query['metric'] in A.PAIR:
            coverage=result['coverage']
            if profile['pair_coverage']=='FULL_DECLARED' and coverage['numeric']<coverage['expected']:
                flags.append('INCOMPLETE_DECLARED_PAIR')
            elif profile['pair_coverage']=='AVAILABLE_PAIRED' and coverage['numeric']:
                result['coverage']=dict(coverage,declared_expected=coverage['expected'],
                    expected=coverage['numeric'],expected_scope='AVAILABLE_PAIRED')
                result['limitations']=['AVAILABLE_PAIRED_DIFFERENT_ESTIMAND']
        if profile['support_interpretation']!='FIELD_INSTANCE':
            flags.append('REGISTERED_UNION_PARTITION_AND_OWNERSHIP_REQUIRED')
        if flags:
            result['eligible']=False
        result['case_id']=record['id'] if record else None
        result['source_ids']=result.get('source_ids',[]) or [p.get('source_id') for p in (record or {}).get('points',()) if p.get('source_id')]
        return result,binding,flags

    def standardized(self,root,animal,member,record,profile,q):
        weights=profile['strata_weights']
        if not weights:
            return record,None
        query=record['query']
        metric=query['metric']
        if metric in (L.ADDITIVE | {'FREE_V','RAW_DISTRIBUTION',*A.DIAGNOSTICS,*A.LOCAL_SPATIAL}):
            return record,'STRATA_ESTIMAND_UNSUPPORTED'
        proof=member.get('strata_evidence')
        mapping=member.get('strata',{})
        roster=set(animal.context['rosters'][query['cohort']]['scene_ids'])
        if not proof or mapping!=E.read_strata(E.M.checked(root,proof)) or not roster<=set(mapping):
            return record,'MISSING_REQUIRED_STRATUM'
        cells={}
        for key in sorted(weights):
            check_cancel(self.cancel)
            scenes={scene for scene in roster if mapping[scene]==key}
            if not scenes:
                return record,'MISSING_REQUIRED_STRATUM'
            part=animal.measure(query,cancel=self.cancel,calibration=profile['raw_calibration'] if _requires_scale(metric) else None,subset=scenes)
            if not self._coverage(part['card'],profile,q):
                return record,'MISSING_REQUIRED_STRATUM'
            cells[key]=dict(part['card'],case_id=part['id'],scope=part['restricted_scenes'])
        original=record['card']
        result=N.standardize(cells,weights)
        card=dict(original,**{**result,'unstandardized':dict(value=original['value'],
            numerator=original['numerator'],denominator=original['denominator']), 'strata_evidence':proof})
        return sealed(dict(record,card=card)),None

    def _coverage(self,result,profile,q):
        if result.get('eligible') is False:return False
        c=result['coverage'];fraction=ratio(c['numeric'],c['expected'])
        if not number(result.get('value')) or fraction is None or fraction<profile['minimum_coverage']-1e-9:
            return False
        metric=q['metric']
        if metric in A.SIGNAL and metric not in (*A.SIGNAL_GEOMETRIC,'OBJECT_RAW_MEDIAN'):
            physical=ratio(c.get('V_net'),c.get('Vm_geom')) if metric.startswith('NET') else ratio(c.get('V_RAW'),c.get('V_geom'))
            return physical is not None and physical>=profile['minimum_coverage']-1e-9
        if metric in ('OBJECT_RAW_MEDIAN','OBJECT_RAW_CONTRAST','TH_RAW_IN_NEUN'):
            measured=ratio(c.get('numeric_objects'),c.get('expected_objects'))
            return measured is not None and measured>=profile['minimum_coverage']-1e-9
        return True

    def _comparable(self,q,profile,bindings,flags,frame):
        reasons=set(flags)
        if not bindings:return 'UNKNOWN',['WAIT_ANIMAL_SUMMARY']
        name=q['metric'];keys=q['target'].split('/')
        own_af488=any(r.get('actual_support')=='OWN_AF488_CORE' for r in self.proofs.values())
        field_frame=bool(frame and frame.get('schema')==L.AF488_FIELD_FRAME)
        if own_af488:
            if (keys!=[A.G.TARGETS[0]] or not self.common_af488
                    or not same_pin(self.proofs,'common_operator_id')
                    or any(r.get('common_operator_id')!=self.common_af488 for r in self.proofs.values())):
                reasons.add('COMMON_AF488_UNAVAILABLE')
            if (profile['mode']!='COMMON_FROZEN' or not field_frame or frame.get('operator_id')!=self.common_af488
                    or frame.get('p10_reference')!=self.common_p10 and uses_p10(q['animal_query'])):
                reasons.add('COMMON_SAMPLING_FRAME_UNBOUND')
        if name not in ('V',*A.WHOLE_NATIVE):
            # AF488 photons measured in NeuN objects use AF647 segmentation
            # geometry and an independent AF488 radiometric scale.
            for target in keys[1:] if name=='TH_RAW_IN_NEUN' else keys:
                reasons.update(_check_model(bindings,target))
        if profile['mode']=='COMMON_FROZEN' or own_af488:
            if not frame or q['domain'] not in frame.get('domains',()) or any(
                    frame['bindings'].get(b['project_id'])!=b['id'] for b in bindings):
                reasons.add('COMMON_SAMPLING_FRAME_UNBOUND')
        if _requires_scale(name):
            if not profile['raw_calibration'] or not same_pin(self.proofs,'signal_scale'):
                reasons.add('RAW_SCALE_UNRESOLVED')
        if uses_p10(q['animal_query']) and (not same_pin(self.proofs,'p10')
                or self.common_p10 and any(r.get('p10')!=self.common_p10 for r in self.proofs.values())):
            reasons.add('COMMON_P10_UNAVAILABLE')
        if name in A.CLUSTERS:
            if not (same_pin(self.proofs,'reference_id') and same_pin(self.proofs,'reference_sha256')):
                reasons.add('COMMON_PCA_GMM_UNAVAILABLE')
            if not same_pin(self.proofs,'p10'):
                reasons.add('COMMON_P10_UNAVAILABLE')
        if name in A.SPATIAL:
            ref=profile['references'].get('SPATIAL')
            if not ref or not same_pin(self.proofs,'spatial_runs'):reasons.add('COMMON_SPATIAL_REFERENCE_UNPROVEN')
        if name.startswith('Z_') and not same_pin(self.proofs,'p10'):
            reasons.add('COMMON_P10_UNAVAILABLE')
        if name.startswith('P16_'):
            ref=profile['references'].get('P16')
            if not ref or not same_pin(self.proofs,'p16'):reasons.add('COMMON_P16_REFERENCE_UNPROVEN')
        if (name in (*A.LINKS,*A.DIAGNOSTICS) and name!='TH_RAW_IN_NEUN'):
            reasons.add('LINK_OR_DIAGNOSTIC_SCOPE_NOT_HARMONIZED')
        if not same_pin(self.proofs,'actual_support') and len(self.proofs)>1:
            reasons.add('PHYSICAL_FRAME_MISMATCH')
        if name not in A.WHOLE_NATIVE and (q['animal_query']['target_profile']!='ALL_IDS' or
                                            q['animal_query']['donor_profile']!='ALL_IDS'):
            if not same_pin(self.proofs,'mask_protocol'):
                reasons.add('MASK_PROFILE_INCOMPATIBLE')
            if not same_pin(self.proofs,'p16'):
                reasons.add('STRICT_FILTER_PROVENANCE_DIFFERS')
        hard=any(r.startswith(('MEASUREMENT_CONFOUNDED','PHYSICAL_FRAME_MISMATCH')) for r in reasons)
        if hard or reasons:
            return 'NOT_COMPARABLE' if hard else 'UNKNOWN', sorted(reasons)
        if own_af488 and field_frame:
            return 'DESCRIPTIVE_WITH_LIMITATIONS',['FIELD_INSTANCE_ONLY']
        return 'DESCRIPTIVE_WITH_LIMITATIONS' if profile['mode']=='AS_PROCESSED' else 'COMPARABLE', (
            ['FIELD_INSTANCE_ONLY'] if profile['mode']=='AS_PROCESSED' else [])


def same_pin(proofs,key):
    v=[p.get(key) for p in proofs.values()]
    return bool(v) and all(v) and len({identity(x) for x in v})==1


def _available(result):
    return all(g['value'] is not None for g in result['groups']) and result['comparability_status'] in (
        'COMPARABLE','DESCRIPTIVE_WITH_LIMITATIONS')


def compare(root,base,state,animals,query,question,*,cancel=None,sensitivity=True,p10_preparation=None):
    members=E.members(base,state)
    active={pid:m for pid,m in members.items() if not m['archived'] and m['environment']==question['environment']}
    require(set(animals)<=set(active),'ANIMAL_BINDING_PROJECT','Сводка вне активных проектов этого эксперимента.')
    for pid,animal in animals.items():validate_member(animal,active[pid])
    q=A.query(**query)
    operation=question['operation']
    paired=operation=='PAIRED_DIFFERENCE'
    policy=question['data_policy']
    require(policy in ('FULL_REQUIRED','AVAILABLE_ONLY'),'ANIMAL_POLICY','Неизвестная политика полноты.')
    request=dict(query=q,terms=deepcopy(question['terms']),reference=question.get('reference'),
        operation='DIFFERENCE' if paired else operation,environment=question['environment'],normalization=question['normalization'])
    shadow=dict(state,bindings={p:[dict(id=a.summary['id'])] for p,a in animals.items()})
    from .experiment_p10 import active
    profile=active(root,base,state,question['environment']) if uses_p10(q) else None
    from . import learning_af488 as AF
    release=AF.active(base,question['environment'])
    operator=release[1]['candidate']['operator']['id'] if release else None
    adapter=Adapter(animals,cancel,profile['id'] if profile else None,operator)
    plan,base_result=L.compare(root,base,shadow,request,_adapter=adapter)
    result=D08.derive(base_result,dict(data_policy=policy,operation=operation,
                                     paired_confirmed=question.get('paired_confirmed',False)))
    used=[x['biological_unit_id'] for x in plan['inputs'].values()]
    repeated=len(used)!=len(set(used))
    if paired and repeated and question.get('paired_confirmed'):
        # Repeated measures of the same animal may occur within one declared
        # pair. It cannot supply independent contributions to distinct pairs.
        pairs_by_animal={}
        for row in plan['inputs'].values():
            pairs_by_animal.setdefault(row['biological_unit_id'],set()).add(row.get('pair_id'))
        repeated=any(None in keys or len(keys)>1 for keys in pairs_by_animal.values())
    if repeated:
        result.update(comparability_status='NOT_COMPARABLE',estimate_status='UNAVAILABLE',
                      estimate=None,fold=None,percent=None,log2fold=None)
        result['eligibility_axes']['compatibility']='NOT_COMPARABLE'
        result['reasons']=sorted(set(result['reasons']+['BIOLOGICAL_UNIT_REPEATS_REQUIRE_OBSERVATION_POLICY']))
    if q['metric'] not in RELATIVE or paired:
        result.update(fold=None,percent=None,log2fold=None)
    if q['metric'] in PROPORTION and _available(result) and result['estimate'] is not None and operation!='WEIGHTED_MEAN':
        result['percentage_points']=100*result['estimate']
    decisions=dict(D08_question={k:question[k] for k in ('terms','reference','operation','environment','normalization',
                        'data_policy','paired_confirmed') if k in question},operators=adapter.by_project,
        reference_evidence=adapter.proofs,design=D08.design_audit(base,state,question['environment']))
    if profile:
        decisions['common_p10']=dict(reference_id=profile['id'],support=profile['support'],
                                    D95_xyz_um=profile['D95_xyz_um'],preparation=p10_preparation or {})
    variants={}
    if sensitivity:
        for p,m in sorted(adapter.measurements.items()):
            check_cancel(cancel)
            animal=animals[p];variants[p]={}
            options=(('ALL_EXPECTED','ALL_IDS'),('ALL_EXPECTED','STRICT_SCALARS'),
                     ('QC_SELECTED','ALL_IDS'),('BROAD_STRICT','STRICT_SCALARS'))
            for cohort,f in options:
                if cohort not in animal.context['rosters'] or S.pair_id(f,f) not in animal.context['profiles']:
                    continue
                case=animal.measure(dict(q,cohort=cohort,target_profile=f,donor_profile=f),cancel=cancel,
                                    calibration=plan['normalization']['raw_calibration'] if _requires_scale(q['metric']) else None)
                variants[p][cohort+'|'+f]=dict(id=case['id'],card=case['card'],query=case['query'])
    return sealed(dict(schema=SCHEMA,plan=plan,query=q,result=result,
        observations=base_result['observations'],measurements=adapter.measurements,decisions=decisions,
        sensitivity=variants,biological_n=len(set(used)) if question['environment']=='REAL' else 0,
        claim_scope='TECHNICAL_DIAGNOSTIC' if q['metric']=='OBJECT_RAW_CONTRAST' else 'DESCRIPTIVE'))


def validate(value):
    value=verify_sealed(value,SCHEMA)
    plan=verify_sealed(value['plan'],E.PLAN)
    require(plan['operator']==OPERATOR and plan['query']['animal_query']==value['query'],
            'ANIMAL_COMPARISON_QUERY','Изменилась редакция оператора или параметров.')
    require(A.query(**value['query'])==value['query'] and set(value['observations'])==set(plan['inputs'])
            and set(value['measurements'])<=set(plan['inputs'])
            and set(value['sensitivity'])<=set(value['measurements']),
            'ANIMAL_COMPARISON_INPUT','Изменён состав, сценарий или оператор эксперимента.')
    expected_bios={r['biological_unit_id'] for r in plan['inputs'].values()}
    require(value['biological_n']==(len(expected_bios) if plan['environment']=='REAL' else 0),
            'ANIMAL_COMPARISON_INPUT','Число животных в снимке изменилось.')
    for pid,row in value['measurements'].items():
        if row:
            verify_sealed(row,A.SCHEMA)
            observation=value['observations'][pid]
            require(row['id']==observation['case_id'] and row['query']==value['query']
                    and row['summary_id']==plan['bindings'][pid]
                    and all(observation[k]==row['card'][k] for k in ('value','numerator','denominator','unit','state','reason')),
                    'ANIMAL_COMPARISON_INPUT','Строка относится к другой сводке или сценарию.')
    return value
