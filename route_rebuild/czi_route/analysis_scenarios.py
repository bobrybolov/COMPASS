"""Immutable scenario analysis over a committed single-dataset measurement."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from itertools import chain
import math
from pathlib import Path
import shutil
import time

from . import analysis_check_sensitivity as C
from . import analysis_dataset as D
from . import analysis_object_risk as R
from . import analysis_scenario_metrics as M
from .analysis_contracts import (TARGETS, RouteError, atomic_json, check_binding, commit, file_binding,
    identity, iter_rows, read, require, sealed, verify_commit, verify_sealed, write_rows)
from .analysis_dataset_math import COUNTS, DEPTHS, DOMAINS, FILTERS, close, number, ratio

SCHEMA = 'compass.dataset-analysis-scenarios/1'
RECIPE = 'compass.dataset-scenario-recipe/1'
REQUEST = 'compass.dataset-scenario-request/1'
QUEUE = 'compass.analysis-af488-review-queue/1'
SCENE_RULES = ('FACTUAL','DROP_PRIORITY_QUEUE','DROP_QUEUE_KEEP_EXPLICIT','PRIORITY_QUEUE_ONLY',
    'DROP_PRIORITY_P16_FAIL','PRIORITY_P16_FAIL_ONLY','KEEP_UNKNOWN_NONE','KEEP_UNKNOWN_ALL')
BASE = dict(cohort='QC_SELECTED',scene_rule='FACTUAL',p16='ALL_IDS',risk=None,censor='KEEP',
    correction={'mode':C.OFF},domain='CORE',count_rule='N_anchor',depth=DEPTHS[0],variant=None,family=None)
LABELS = {'FACTUAL':'Подтверждённый состав','DROP_PRIORITY_QUEUE':'Без очереди AF488',
    'DROP_QUEUE_KEEP_EXPLICIT':'Сохранить явные KEEP','PRIORITY_QUEUE_ONLY':'Только очередь',
    'DROP_PRIORITY_P16_FAIL':'Без P16 FAIL','PRIORITY_P16_FAIL_ONLY':'Только P16 FAIL',
    'KEEP_UNKNOWN_NONE':'Гипотеза: неизвестные KEEP исключены',
    'KEEP_UNKNOWN_ALL':'Гипотеза: неизвестные KEEP сохранены'}
PINS = ('analysis_scenarios.py','analysis_scenario_metrics.py','analysis_object_risk.py',
        'analysis_check_sensitivity.py','analysis_scenario_derived.py','analysis_contracts.py','analysis_dataset_math.py')
PART_TABLES = ('SCENARIO_SCENES','SCENARIO_OBJECTS','SCENARIO_SUPPORTS','SCENARIO_METRICS',
    'RISK_COVERAGE','RISK_EXCLUSIONS','SCENARIO_DEPTH','SCENARIO_Z','SCENARIO_P18','SCENARIO_CLUSTERS',
    'SCENARIO_MORPHOMETRY','SCENARIO_DISTRIBUTION_STATE','COUNT_SENSITIVITY','SENSITIVITY_MAPS','CHECK_APPLICABILITY')


def runtime():
    folder=Path(__file__).parent
    return {p:file_binding(folder/p)['sha256'] for p in PINS}


def _ref(folder,snapshot):
    return dict(snapshot_id=snapshot['snapshot_id'],numeric_id=snapshot['id'],project_id=snapshot['project_id'],
        generation_id=snapshot['generation_id'],snapshot_sha256=file_binding(folder/'snapshot.json')['sha256'],
        commit_sha256=file_binding(folder/'commit.json')['sha256'])


def _queue(parent, scenes, value):
    if value is None:return None
    verify_sealed(value,QUEUE)
    p=verify_sealed(value['profile'],'compass.analysis-af488-triage-profile/1')
    qc=parent.get('confirmed_QC') or {}
    required,blocked,roster=(value[k] for k in ('required','blocked','roster'))
    require(qc.get('queue_id')==value['id'] and qc.get('queue_profile_id')==p['id']
        and qc.get('plan_id')==value['plan_id']==parent['source_plan_id'] and value.get('baseline_cohort_id')
        and sorted(scenes)==roster and set(value['evidence_ids'])==set(roster)
        and len(set(required))==len(required) and len(set(blocked))==len(blocked)
        and not set(required)&set(blocked) and set(required+blocked)<=set(roster)
        and (not qc.get('baseline_cohort_id') or qc['baseline_cohort_id']==value['baseline_cohort_id'])
        and all(scenes[s]['evidence_id']==v for s,v in value['evidence_ids'].items())
        and bool(value.get('diagnostics_sha256')),
        'SCENARIO_QUEUE_BINDING','Очередь не относится к подтверждённой редакции QC этого снимка.')
    return value


def _explicit(scene, queue):
    if scene.get('decision')!='INCLUDE' or scene.get('decision_origin') not in ('INDIVIDUAL','GROUP'):
        return False
    try:
        timestamp=datetime.fromisoformat(scene.get('reviewed_at') or '')
    except ValueError:
        return False
    return bool(scene.get('reviewed') and scene.get('author') and timestamp.tzinfo
        and scene['evidence_id']==queue['evidence_ids'].get(scene['scene_id'])
        and 'EVIDENCE_CHANGED' not in scene.get('flags',[]))


def membership(recipe,scenes,queue,p16):
    expected=set(scenes)
    base=expected if recipe['cohort']=='ALL_EXPECTED' else {s for s,r in scenes.items() if r['included']}
    t=set(queue['required']) if queue else set()
    blocked=set(queue['blocked']) if queue else set()
    k={s for s in base&t if _explicit(scenes[s],queue)}
    unresolved={s for s in base&t-k if scenes[s].get('decision_origin')!='DEFAULT_RETAINED'}
    fail={s for s,q in p16.items() if q=='FAIL'}
    known={s for s,q in p16.items() if q in ('PASS','FAIL')}
    rule=recipe['scene_rule'];unavailable=None;retained=base
    if rule in ('DROP_PRIORITY_QUEUE','DROP_QUEUE_KEEP_EXPLICIT','PRIORITY_QUEUE_ONLY','KEEP_UNKNOWN_NONE','KEEP_UNKNOWN_ALL'):
        if not queue:unavailable='CANONICAL_QUEUE_UNAVAILABLE'
        elif rule=='PRIORITY_QUEUE_ONLY':retained=base&t
        elif rule=='DROP_PRIORITY_QUEUE':retained=base-t
        elif rule=='KEEP_UNKNOWN_ALL':retained=(base-t)|k|unresolved
        else:
            retained=(base-t)|k
            if rule=='DROP_QUEUE_KEEP_EXPLICIT' and unresolved:unavailable='KEEP_ORIGIN_UNRESOLVED'
    elif rule=='DROP_PRIORITY_P16_FAIL':
        retained=base-fail
    elif rule=='PRIORITY_P16_FAIL_ONLY':
        retained=base&fail
        if base and not base&known:unavailable='PRIORITY_P16_COVERAGE_ZERO'
    rows=[]
    for s,r in sorted(scenes.items()):
        inc=(None if s in base and (unavailable!='KEEP_ORIGIN_UNRESOLVED' or s in unresolved)
             else s in retained) if unavailable else s in retained
        reason=(unavailable if inc is None else 'KEPT' if inc else
            'OUTSIDE_PARENT' if s not in base else 'SCENE_RULE')
        rows.append(dict(scene_id=s,included=inc,reason=reason,base=s in base,queue_member=s in t if queue else None,
            blocked=s in blocked,explicit_keep=s in k,KEEP_origin=r.get('decision_origin'),
            P16=p16.get(s,'NOT_EVALUATED'),decision=r['decision'],actor=r.get('author'),
            review_time=r.get('reviewed_at'),evidence_id=r.get('evidence_id'),queue_id=queue['id'] if queue else None,
            queue_level=(r.get('triage') or {}).get('level'),queue_reasons=(r.get('triage') or {}).get('reasons',[]),
            state='UNSUPPORTED' if inc is None else 'OBSERVED'))
    return rows, sorted(retained) if not unavailable else [],unavailable,dict(E=len(expected),B=len(base),
        T=len(base&t) if queue else None,K=len(k) if queue else None,unresolved_KEEP=len(unresolved) if queue else None,
        retained=None if unavailable else len(retained),blocked=len(blocked),P16_known=len(base&known),
        P16_FAIL=len(base&fail),P16_effect='NOT_EVALUATED' if not base&known else 'OBSERVED')


def recipe(parent,ref,queue,config):
    require(set(config)<=set(BASE),'SCENARIO_RECIPE','Неизвестная ось сценария.')
    v=dict(BASE,**config)
    require(v['cohort'] in ('QC_SELECTED','ALL_EXPECTED') and v['scene_rule'] in SCENE_RULES
        and v['p16'] in ('ALL_IDS','DROP_P16_BAD') and v['censor'] in ('KEEP','DROP_CONFIRMED_CENSORED')
        and v['domain'] in DOMAINS and v['count_rule'] in COUNTS and v['depth'] in DEPTHS
        and all(v[k] is None or isinstance(v[k],str) and v[k].strip() for k in ('variant','family')),
        'SCENARIO_RECIPE','Неподдерживаемая конфигурация анализа.')
    if v['cohort']=='QC_SELECTED':
        require(parent.get('owner_acceptance') and parent.get('confirmed_QC'),'SCENARIO_WAIT_QC',
                'Сначала подтвердите состав сцен в QC.')
    if v['risk']:
        R.validate(v['risk'])
        reference=v['risk'].get('reference')
        require(not reference or reference['project_id']==parent['project_id'],'SCENARIO_RISK_REFERENCE',
                'Референс риска относится к другому проекту.')
    v['correction']=C.correction(v['correction'])
    if v['correction'].get('archive_id'):
        require(v['correction']['archive_id']==parent['snapshot_id'],'SCENARIO_CHECK_DONOR',
                'Архивная справка относится к другому исходному снимку.')
    return sealed(dict(v,schema=RECIPE,parent=ref,cohort_id=parent['summary']['cohorts'][v['cohort']]['id'],
        queue_id=queue['id'] if queue else None,depth_model='CONSTANT_XY_AREA_AND_OBSERVED_DENSITY',
        source='USER_RECIPE_OR_REGISTERED_PRESET',scientific_qualification=False),field='scenario_id')


def presets():
    """Curated comparisons. The full Cartesian product is never expanded."""
    result=[('Исходный CORE · якоря',{}),('Исходный CORE · пересечения',dict(count_rule='N_intersect'))]
    for mode in ('DROP_PRIORITY_QUEUE','DROP_QUEUE_KEEP_EXPLICIT','KEEP_UNKNOWN_NONE','KEEP_UNKNOWN_ALL',
                 'PRIORITY_QUEUE_ONLY','DROP_PRIORITY_P16_FAIL','PRIORITY_P16_FAIL_ONLY','FACTUAL'):
        result.append((LABELS[mode]+' · общая область',dict(scene_rule=mode,domain='COMMON_ROI',count_rule='N_P10')))
    for domain,count in (('CORE','N_intersect'),('COMMON_ROI','N_P10')):
        for label,extra in (
            ('Без P16 BAD',dict(p16='DROP_P16_BAD')),
            ('Без подтверждённого усечения',dict(censor='DROP_CONFIRMED_CENSORED')),
            ('Без BAD и усечения',dict(p16='DROP_P16_BAD',censor='DROP_CONFIRMED_CENSORED')),
            ('Без фрагментированных кандидатов',dict(risk=R.profile(['GEOMETRY_FRAGMENTED']))),
            ('Без очереди и кандидатов',dict(scene_rule='DROP_PRIORITY_QUEUE',p16='DROP_P16_BAD',
                risk=R.profile(['GEOMETRY_FRAGMENTED']),censor='DROP_CONFIRMED_CENSORED'))):
            result.append((label+' · '+domain,dict(extra,domain=domain,count_rule=count)))
    for domain in ('GUARD','EDGE','COMMON_CORE','COMMON_EDGE','T_COMMON'):
        result.append(('Исходная опора · '+domain,dict(domain=domain,count_rule='N_anchor')))
    result.extend((label+' · 40 мкм',dict(v,depth=DEPTHS[1])) for label,v in (
        result[0],result[1],result[2],result[9],result[13],result[18]))
    result.append(('CHECK · проверка применимости',dict(count_rule='N_intersect',correction=dict(mode=C.CHECK,donors=[]))))
    return result


def _check_root(request):
    verify_sealed(request,REQUEST,field='run_id')
    require(runtime()==request['runtime'],'SCENARIO_CODE_CHANGED','Для этой редакции нужен новый численный запуск.')


def prepare(parent,destination,*,queue=None,parent_publication=None,configs=(),standard=False,seconds=7200):
    require(type(seconds) is int and 0<seconds<=604800,'SCENARIO_TIME','Укажите бюджет от 1 секунды до 7 дней.')
    folder,snapshot=D.read_snapshot(parent,verify=False);folder=folder.resolve()
    ref=_ref(folder,snapshot)
    qpath=Path(queue).resolve() if queue else folder/'review-queue.json'
    qpin=file_binding(qpath) if qpath.is_file() else None
    require(not queue or qpin,'SCENARIO_QUEUE_BINDING','Файл закреплённой очереди отсутствует.')
    q=verify_sealed(read(qpath),QUEUE) if qpin else None
    pub_pin=None
    if parent_publication:
        p=Path(parent_publication).resolve()
        if p.is_dir():p=p/'publication.json'
        pub_pin=file_binding(p)
    configs=list(configs)
    comparator=[('Опора сравнения · '+str(v.get('domain','CORE')),
        {k:v[k] for k in ('cohort','domain','count_rule','depth','variant','family') if k in v}) for _,v in configs]
    configured=chain(comparator,presets() if standard else [('Исходный CORE · якоря',{})],configs)
    specs={}
    for label,v in configured:
        r=recipe(snapshot,ref,q,v)
        specs[r['scenario_id']]=dict(label=label,recipe=r)
    require(len(specs)<=64,'SCENARIO_BUDGET','За один запуск можно закрепить до 64 сценариев.')
    req=sealed(dict(schema=REQUEST,parent=ref,queue_id=q['id'] if q else None,
        recipes=list(specs.values()),runtime=runtime()),field='run_id')
    root=Path(destination).resolve()/'scenario_runs'/req['run_id']
    root.mkdir(parents=True,exist_ok=True)
    with D._writer(root/'owner.lock'):
        if not (root/'request.json').exists():
            atomic_json(root/'locations.json',dict(parent=str(folder),queue=qpin,publication=pub_pin))
            atomic_json(root/'control.json',dict(intent='RUN'))
            atomic_json(root/'budget.json',dict(seconds=seconds,deadline_utc=time.time()+seconds))
            atomic_json(root/'state.json',dict(state='READY',phase='INPUTS',completed=0,expected=len(specs)))
            atomic_json(root/'request.json',req)
    return root


def control(root,intent,*,extend_seconds=None):
    root=Path(root);verify_sealed(read(root/'request.json'),REQUEST,field='run_id')
    require(intent in ('RUN','PAUSE','CANCEL'),'SCENARIO_CONTROL','Неизвестное действие.')
    with D._writer(root/'control.lock'):
        require(read(root/'control.json')['intent']!='CANCEL' or intent=='CANCEL',
                'SCENARIO_CANCELLED','Отменённый запуск закрыт.')
        if extend_seconds is not None:
            require(intent=='RUN' and type(extend_seconds) is int and 0<extend_seconds<=604800,
                    'SCENARIO_TIME','Некорректное продление.')
            budget=read(root/'budget.json')
            budget['seconds']+=extend_seconds
            budget['deadline_utc']=max(time.time(),budget['deadline_utc'])+extend_seconds
            atomic_json(root/'budget.json',budget)
        atomic_json(root/'control.json',dict(intent=intent))
    if intent=='CANCEL':
        try:
            with D._writer(root/'owner.lock'):
                state=read(root/'state.json')
                if state['state']!='COMPLETE':atomic_json(root/'state.json',dict(state,state='CANCELLED',reason='OWNER_CANCEL'))
        except RouteError as e:
            if e.code!='DATASET_RUNNING':raise


class Progress:
    def __init__(self,root,expected):
        self.root=root
        self.storage=root
        self.phase='INPUTS'
        self.completed=0
        self.expected=expected
        self.last=0.

    def save(self,state='RUNNING',reason=None,**fields):
        self.last=time.monotonic()
        result=dict(state=state,reason=reason,phase=self.phase,completed=self.completed,expected=self.expected,
            remaining_seconds=max(0,read(self.root/'budget.json')['deadline_utc']-time.time()),
            heartbeat_utc=time.time(),**fields)
        atomic_json(self.root/'state.json',result)
        return result

    def __call__(self):
        D._check_control(self.root)
        if time.monotonic()-self.last>=.65:
            if shutil.disk_usage(self.storage).free<384*2**20:
                raise D.A.Held('PAUSED','DISK_FREE_BELOW_384_MIB')
            self.save()


def _files(tables):
    return {'tables/'+s['file'] for t in tables.values() for s in t['shards']}


def _checked_rows(folder,snapshot,name,progress):
    for i,row in enumerate(D.rows(folder,snapshot,name)):
        if i%128==0:progress()
        yield row


def _p16_states(scenes):
    values={}
    for s,r in scenes.items():
        units=(r.get('triage') or {}).get('units',{})
        states=set(r.get('priority_p16_states',[]))
        values[s]=('FAIL' if 'QC_FAIL' in r['flags'] or 'FAIL' in states else 'PASS' if states=={'PASS'} else
                   'NOT_EVALUATED' if not units else 'INDETERMINATE')
    return values


def _small_object(row):
    # Keep frozen scalar and membership evidence. Plane ledgers remain in parent.
    out={k:row.get(k) for k in ('id','object_key','source_unit_key','scene_id','target','variant',
        'P16','P16_reason','P16_evidence','observed_complete','censored','largest_component_fraction_6',
        'background_median','background_reason','context','acquisition_family','surface')}
    out['domains']={k:{f:v[f] for f in ('V_um3','J_raw','J_net','anchor','P10','V_RAW_um3','J_raw_covered','J_net_covered') if f in v}
                    for k,v in row['domains'].items()}
    return out


def _inputs(folder,snapshot,progress):
    get=lambda name:_checked_rows(folder,snapshot,name,progress)
    scenes={r['scene_id']:r for r in get('SCENES')}
    require(sorted(scenes)==sorted(snapshot['summary']['cohorts']['ALL_EXPECTED']['scene_ids'])
        and sorted(s for s,r in scenes.items() if r['included'])==
            sorted(snapshot['summary']['cohorts']['QC_SELECTED']['scene_ids']),
        'SCENARIO_PARENT_ROSTER','Состав сцен расходится с родительским снимком.')
    objects=defaultdict(list)
    for row in get('OBJECTS'):objects[row['source_unit_key']].append(_small_object(row))
    supports=defaultdict(dict)
    for row in get('SUPPORTS'):
        if row['depth']==DEPTHS[0]:
            key=(row['unit_key'],row['domain'])
            require(row['filter'] not in supports[key],'SCENARIO_PARENT_ROSTER','Повтор родительской опоры.')
            supports[key][row['filter']]=row
    provenance={r['unit_key']:r for r in get('MODEL_PROVENANCE')}
    archived=list(C.archive_rows(get('CHECK_SCORES'),get('CHECK_PREDICTIONS'),provenance.values()))
    z=[r for r in get('Z_WINDOW_REPRESENTATION') if r['filter']=='ALL_IDS']
    profiles=defaultdict(list)
    for d in get('DEPTH'):
        r=supports.get((d['unit_key'],d['domain']),{}).get(d['filter'])
        if not r:continue
        v=d.get('V_RAW_um3')
        # Older rows describe exact plane RAW only when the whole frozen
        # domain has a full native RAW integral.
        if v is None and number(r.get('Jw')):v=d['V_um3']
        if number(v) and number(d['J_whole_raw']):
            profiles[d['domain'],d['filter']].append((r['scene_id'],r['target'],r['family'],
                d['source_z'],v,d['J_whole_raw'],d['unit_key']))
    return dict(scenes=scenes,p16=_p16_states(scenes),objects=objects,supports=supports,provenance=provenance,
        archived=archived,z=z,profiles=profiles,p18=list(get('P18_WINDOWS')),clusters=list(get('CLUSTER_ASSIGNMENTS')))


def _legacy(recipe):
    if recipe['risk']:return None
    if recipe['censor']=='KEEP':return 'ALL_IDS' if recipe['p16']=='ALL_IDS' else 'WITHOUT_BAD'
    if recipe['p16']=='DROP_P16_BAD':return 'WITHOUT_BAD_OR_CENSORED'
    return None


def _risk_rows(objects,references,assembly,progress):
    # Default evidence and each explicitly selected frozen reference get their
    # own keys. GUI lookup never guesses which reference supplied a flag.
    for refid,ref in references.items():
        for unit,rows in objects.items():
            progress()
            for obj in rows:
                kwargs=dict(reference=ref,assembly=assembly.get(unit))
                for feature in R.evidence(obj,**kwargs):
                    yield dict(feature,object_key=obj['object_key'],id=obj['id'],source_unit_key=unit,
                        scene_id=obj['scene_id'],target=obj['target'],reference_id=refid,
                        evidence_sha256=identity(dict(feature=feature,object_key=obj['object_key'],reference=refid)),
                        value_kind='OBSERVED')


def _annotate(rows,request,scenario_id=None):
    for r in rows:
        yield dict(parent_snapshot_id=request['parent']['snapshot_id'],scenario_id=scenario_id,
                   value_kind='OBSERVED',reason=None) | r


def _put(folder,name,rows,request,scenario_id=None):
    return write_rows(folder/'tables',name.lower(),_annotate(rows,request,scenario_id),max_rows=2000)


def _dist(values):
    if not values:return dict(n=0,P10=None,median=None,P90=None)
    values=sorted(values)
    def quantile(p):
        i=(len(values)-1)*p;j=int(i)
        return values[j]+(values[min(j+1,len(values)-1)]-values[j])*(i-j)
    return dict(n=len(values),P10=quantile(.1),median=quantile(.5),P90=quantile(.9))


def _derived(data,r,retained,ids):
    from .analysis_scenario_derived import derived
    return derived(data,r,retained,ids)


def _one(folder,req,spec,data,queue,assembly,evidence_cache,progress):
    r=spec['recipe'];sid=r['scenario_id'];progress()
    scene_rows,included,unavailable,summary=membership(r,data['scenes'],queue,data['p16'])
    active=set(included);scene_map={s['scene_id']:s for s in scene_rows}
    supports=[];objects=[];retained=set();ids=defaultdict(set);quality=defaultdict(Counter)
    reason_counts=defaultdict(Counter);cohort_vm=defaultdict(float)
    legacy=_legacy(r);ref=(r['risk'] or {}).get('reference');refid=ref['id'] if ref else None
    for (unit,domain),modes in data['supports'].items():
        if domain!=r['domain']:continue
        progress()
        base=modes['ALL_IDS'];scene=base['scene_id'];target=base['target']
        if (r['variant'] and r['variant']!=base['variant']) or (r['family'] and r['family']!=base['family']):
            continue
        included_here=scene_map[scene]['included']
        kept=[]
        for obj in data['objects'].get(unit,()):
            d=obj['domains'].get(domain) or {}
            if not number(d.get('V_um3')) or d['V_um3']<=0:continue
            evidence_key=(refid,obj['object_key'])
            features=evidence_cache.get(evidence_key)
            if features is None:
                features=list(R.evidence(obj,reference=ref,assembly=assembly.get(unit)))
                evidence_cache[evidence_key]=features
            excluded=R.exclusion(obj,features,r)
            if included_here is True:
                if not excluded['removed']:
                    kept.append(obj);retained.add(obj['object_key']);ids[unit].add(obj['id'])
                for f in (*features,dict(feature_id='P16_BAD',state='TRUE' if obj['P16']=='BAD' else
                       'UNKNOWN' if obj['P16']=='UNKNOWN' else 'FALSE')):
                    counter=quality[target,f['feature_id']]
                    counter[f['state']]+=1;counter['Vm_'+f['state']]+=d['V_um3']
                cohort_vm[target]+=d['V_um3']
                if excluded['removed']:
                    c=reason_counts[target,tuple(excluded['reasons'])]
                    c['N']+=1;c['Vm']+=d['V_um3']
            objects.append(dict(excluded,object_key=obj['object_key'],id=obj['id'],source_unit_key=unit,
                scene_id=scene,target=target,domain=domain,V_mask_um3=d['V_um3'],reference_id=refid,
                P16=obj['P16'],P16_reason=obj['P16_reason'],source_z=obj['context'].get('occupied_source_z'),
                state='UNSUPPORTED' if included_here is None else 'OBSERVED',
                reason=unavailable if included_here is None else None,
                included=None if included_here is None else included_here and not excluded['removed']))
        reference=modes.get(legacy)
        support=M.support_row(base,r,kept,included_here,legacy=reference,reason=unavailable if included_here is None else None)
        if included_here and reference and number(base['V']):
            require(set(support['source_ids'])==ids[unit],'SCENARIO_LEGACY_ID_BINDING',
                    'Ведомость ID расходится с закреплённым фильтром.')
        supports.append(support)
    available=[s for s in supports if s['included'] is True]
    axes={k:r[k] for k in ('scenario_id','depth','domain','count_rule','cohort','scene_rule')}
    axes.update(included_scenes=included,model_variant=r['variant'],acquisition_selection=r['family'])
    metrics=[]
    for target in TARGETS:
        expected=len(active)
        rows=[s for s in available if s['target']==target]
        variants={s['variant'] for s in rows}
        invalid=unavailable or ('MIXED_MODEL_VARIANTS' if len(variants)>1 else None)
        if invalid:rows=[]
        metrics.extend(M.metric_rows(rows,dict(axes,target=target,family=r['family']),expected,
            geometry=True,raw=False,unavailable=invalid))
        families=sorted({s['family'] for s in supports if s['target']==target},key=str)
        for family in families or [None]:
            group=[s for s in rows if s['family']==family]
            count=sum(s['target']==target and s['family']==family and s['scene_id'] in active for s in supports)
            raw_reason=invalid or ('ACQUISITION_FAMILY_UNKNOWN' if family is None else None)
            metrics.extend(M.metric_rows(group if not raw_reason else [],dict(axes,target=target,family=family),
                count,geometry=False,unavailable=raw_reason))
    pairs=available if not unavailable and not any(m['reason']=='MIXED_MODEL_VARIANTS' for m in metrics) else []
    metrics.extend(M.pair_metrics(pairs,axes,len(active),unavailable))
    cov=[]
    for (target,feature),counts in sorted(quality.items()):
        t=sum(counts[s] for s in ('TRUE','FALSE','UNKNOWN'));k=t-counts['UNKNOWN']
        vm=math.fsum(counts['Vm_'+s] for s in ('TRUE','FALSE','UNKNOWN'))
        cov.append(dict(target=target,feature_id=feature,counts={s:counts[s] for s in ('TRUE','FALSE','UNKNOWN')},
            volume_um3={s:counts['Vm_'+s] for s in ('TRUE','FALSE','UNKNOWN')},known=k,total=t,
            coverage=ratio(k,t),volume_coverage=ratio(vm-counts['Vm_UNKNOWN'],vm),
            BAD_among_known=ratio(counts['TRUE'],k) if feature=='P16_BAD' else None,
            BAD_bounds=[ratio(counts['TRUE'],t),ratio(counts['TRUE']+counts['UNKNOWN'],t)] if feature=='P16_BAD' else None,
            state='OBSERVED' if k else 'UNSUPPORTED',reason=None if k else 'FEATURE_COVERAGE_ZERO'))
    exclusions=[dict(target=t,reasons=list(why),first_reason=why[0],N=c['N'],Vm_um3=c['Vm'],
        mask_volume_fraction=ratio(c['Vm'],cohort_vm[t]),state='OBSERVED')
        for (t,why),c in sorted(reason_counts.items())]
    correction=r['correction'];donors=[];k={}
    if correction['mode']==C.CHECK:donors,k=C.donor_registry(correction['donors'],req['parent']['project_id'])
    admission=list(C.applicability(r,pairs,data['provenance'],k)) if correction['mode']==C.CHECK else []
    sensitivity=list(C.sensitivity(r,pairs,data['provenance'],k,included=included,admission=admission))
    if unavailable:
        sensitivity=[dict(x,state='UNSUPPORTED',reason=unavailable,N_observed=None,V_observed=None)
                     for x in sensitivity]
    data_rows=dict(SCENARIO_SCENES=scene_rows,SCENARIO_OBJECTS=objects,SCENARIO_SUPPORTS=supports,
        SCENARIO_METRICS=metrics,RISK_COVERAGE=cov,RISK_EXCLUSIONS=exclusions,COUNT_SENSITIVITY=sensitivity,
        **_derived(data,r,active,retained))
    from .analysis_scenario_derived import depth_rows, maps
    data_rows['SENSITIVITY_MAPS']=maps(r,sensitivity)
    data_rows['SCENARIO_DEPTH']=depth_rows(data,r,available)
    data_rows['CHECK_DONORS']=donors
    data_rows['CHECK_APPLICABILITY']=admission
    def bounded(rows):
        for i,row in enumerate(rows):
            if i%256==0:progress()
            yield row
    manifest={name:_put(folder,name,bounded(rows),req,sid) for name,rows in data_rows.items()}
    removed=sum(x['N'] for x in exclusions)
    summary.update(removed_objects=removed,reason=unavailable,selected_risk=(r['risk'] or {}).get('rules',[]),
        scope_warning='QUEUE_MEMBERSHIP_HYPOTHESIS_NOT_QUALITY' if r['scene_rule']!='FACTUAL' else None)
    atomic_json(folder/'part.json',dict(scenario_id=sid,summary=summary,tables=manifest))
    commit(folder,_files(manifest)|{'part.json'},binding=dict(scenario_id=sid),kind='SCENARIO_PART')


def read_scenarios(root,*,verify=True):
    folder=Path(root)
    if (folder/'numeric').is_dir():folder=folder/'numeric'
    value=verify_sealed(read(folder/'scenarios.json'),SCHEMA)
    if verify:
        c=verify_commit(folder,kind='SCENARIOS_NUMERIC',binding=dict(run_id=value['run_id'],parent=value['parent']))
        require(_files(value['tables'])|{'scenarios.json'}<=set(c['files']),
                'SCENARIO_CLOSURE','Не все сценарные таблицы входят в commit.')
    return folder,value


def rows(root,numeric,name,*,offset=0,limit=None):
    t=numeric['tables'].get(name)
    return iter_rows(Path(root)/'tables',t,offset=offset,limit=limit) if t else iter(())


def _parts(parts,name):
    for folder,part in parts:
        if name in part['tables']:
            yield from iter_rows(folder/'tables',part['tables'][name])


def _contrasts(specs,metrics):
    by_recipe=defaultdict(dict)
    for r in metrics:
        by_recipe[r['scenario_id']][r['target'],r['family'],r['metric_id']]=r
    baselines={}
    for spec in specs:
        r=spec['recipe']
        if r['scene_rule']=='FACTUAL' and _legacy(r)=='ALL_IDS' and r['correction']['mode']==C.OFF and not r['variant'] and not r['family']:
            baselines[r['cohort'],r['domain'],r['count_rule'],r['depth']]=r['scenario_id']
    for spec in specs:
        r=spec['recipe'];sid=r['scenario_id']
        axis=(r['cohort'],r['domain'],r['count_rule'])
        bid=baselines.get((*axis,r['depth']))
        if bid==sid and r['depth']==DEPTHS[1]:bid=baselines.get((*axis,DEPTHS[0]))
        if not bid or bid==sid:continue
        for key,b in by_recipe[sid].items():
            a=by_recipe[bid].get(key)
            if a:
                yield dict(M.compare(a,b),scenario_id=sid,scenario_a=bid,scenario_b=sid,
                    target=b['target'],family=b['family'],unit=b['unit'],metric_id=b['metric_id'],
                    state='OBSERVED' if number(a['value']) and number(b['value']) else 'UNSUPPORTED',
                    a_support_sha256=a['physical_support_sha256'],b_support_sha256=b['physical_support_sha256'],
                    a_scenes=a['scene_ids'],b_scenes=b['scene_ids'])


def _numeric(root,req,locations,progress):
    parent,snapshot=D.read_snapshot(locations['parent'])
    require(_ref(parent,snapshot)==req['parent'],'SCENARIO_PARENT_CHANGED','Другой родительский снимок.')
    data=_inputs(parent,snapshot,progress)
    pin=locations['queue']
    q=_queue(snapshot,data['scenes'],read(check_binding(pin)) if pin else None)
    require((q['id'] if q else None)==req['queue_id'],'SCENARIO_QUEUE_BINDING','Очередь изменилась.')
    stage=root/'numeric.staging';stage.mkdir(exist_ok=True)
    cache=root/'checkpoints';cache.mkdir(exist_ok=True)
    from .analysis_scenario_derived import assembly_evidence
    assembly=assembly_evidence(data['provenance'],data['objects'],progress)
    parts=[];progress.phase='SCENARIOS';progress.save()
    refs={None:None};evidence_cache={}
    for spec in req['recipes']:
        r=verify_sealed(spec['recipe'],RECIPE,field='scenario_id')
        ref=(r['risk'] or {}).get('reference')
        if ref:refs[ref['id']]=ref
        sid=r['scenario_id'];dest=cache/sid
        if not dest.exists():
            work=cache/(sid+'.staging')
            if work.exists():shutil.rmtree(work)
            work.mkdir();_one(work,req,spec,data,q,assembly,evidence_cache,progress);progress()
            D.durable_rename(work,dest)
        verify_commit(dest,kind='SCENARIO_PART',binding=dict(scenario_id=sid))
        parts.append((dest,read(dest/'part.json')))
        progress.completed+=1;progress.save()
    progress.phase='NUMERIC_COMMIT';progress.save()
    # Link committed shards into the numerical package. Relative table names
    # are unique; the portable archive resolves the links to regular bytes.
    table_dir=stage/'tables';table_dir.mkdir(exist_ok=True)
    tables={}
    import os
    for name in (*PART_TABLES,'CHECK_DONORS'):
        t=dict(rows=0,shards=[],ordering='SCENARIO_THEN_SOURCE')
        for folder,part in parts:
            progress()
            if name not in part['tables']:continue
            for shard in part['tables'][name]['shards']:
                dest=part['scenario_id']+'-'+shard['file'];path=table_dir/dest
                if not path.exists():os.link(folder/'tables'/shard['file'],path)
                require(file_binding(path)['sha256']==shard['sha256'],'SCENARIO_CLOSURE','Изменён shard сценария.')
                t['shards'].append(dict(shard,file=dest));t['rows']+=shard['rows']
        tables[name]=t
    archived=_put(stage,'CHECK_DONORS',data['archived'],req)
    t=tables['CHECK_DONORS'];t['rows']+=archived['rows'];t['shards'].extend(archived['shards'])
    donors={identity(r):r for r in chain(data['archived'],_parts(parts,'CHECK_DONORS'))}
    influence=list(C.influence(donors.values()))
    tables['CHECK_INFLUENCE']=_put(stage,'CHECK_INFLUENCE',influence,req)
    tables['CHECK_PAIRED_INFLUENCE']=_put(stage,'CHECK_PAIRED_INFLUENCE',C.paired_influence(influence),req)
    tables['SCENARIO_RECIPES']=_put(stage,'SCENARIO_RECIPES',(
        dict(spec,scenario_id=part['scenario_id'],summary=part['summary'],state='UNSUPPORTED' if
             part['summary']['reason'] else 'OBSERVED') for spec,(_,part) in zip(req['recipes'],parts)),req)
    tables['SCENARIO_CONTRASTS']=_put(stage,'SCENARIO_CONTRASTS',
        _contrasts(req['recipes'],_parts(parts,'SCENARIO_METRICS')),req)
    tables['OBJECT_RISK_EVIDENCE']=_put(stage,'OBJECT_RISK_EVIDENCE',
        _risk_rows(data['objects'],refs,assembly,progress),req)
    if q:atomic_json(stage/'review-queue.json',q)
    numeric=sealed(dict(schema=SCHEMA,run_id=root.name,parent=req['parent'],runtime=req['runtime'],
        tables=tables,queue_id=req['queue_id'],scenes=len(data['scenes']),units=len(data['provenance']),
        objects=sum(map(len,data['objects'].values())),scientific_qualification=False,environment=snapshot['environment'],
        scope='FROZEN_SINGLE_DATASET_SECONDARY_ANALYSIS',biological_n=1,
        no_new_inference=True,confirmed_cohort_id=snapshot['cohort_id']))
    atomic_json(stage/'scenarios.json',numeric)
    require(_ref(parent,snapshot)==req['parent'],'SCENARIO_PARENT_CHANGED','Родитель изменился во время расчёта.')
    commit(stage,_files(tables)|{'scenarios.json'}|({'review-queue.json'} if q else set()),
        kind='SCENARIOS_NUMERIC',binding=dict(run_id=root.name,parent=req['parent']))
    progress();D.durable_rename(stage,root/'numeric')
    return numeric


def execute(root,*,publish=True,publication_output=None):
    root=Path(root);req=read(root/'request.json');verify_sealed(req,REQUEST,field='run_id')
    require(root.name==req['run_id'],'SCENARIO_RUN','Другой каталог запуска.')
    with D._writer(root/'owner.lock'):
        loc=read(root/'locations.json');progress=Progress(root,len(req['recipes']))
        progress.save()
        try:
            if (root/'numeric').is_dir():
                _,n=read_scenarios(root)
                require(n['parent']==req['parent'],'SCENARIO_PARENT_CHANGED','Другой снимок сценариев.')
            else:
                _check_root(req);n=_numeric(root,req,loc,progress)
            progress.completed=progress.expected
            if not publish:return progress.save('NUMERIC_READY',numeric_id=n['id'])
            delivery=Path(publication_output).resolve()/root.name if publication_output else root
            delivery.mkdir(parents=True,exist_ok=True)
            progress.storage=delivery
            progress.phase='PUBLICATION';progress.save();progress()
            from .analysis_scenario_report import publish_report
            result=publish_report(root,loc,progress,delivery=delivery)
            return progress.save('COMPLETE',numeric_id=n['id'],publication_id=result['id'],
                                 publication_path=str(delivery/'publication'))
        except D.A.Held as e:
            return progress.save(e.state,e.reason)
        except Exception as e:
            progress.save('ERROR',getattr(e,'code',type(e).__name__),message=str(e))
            raise


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--parent');p.add_argument('--parent-publication');p.add_argument('--queue')
    p.add_argument('--output');p.add_argument('--configs');p.add_argument('--standard',action='store_true')
    p.add_argument('--seconds',type=int,default=7200);p.add_argument('--resume')
    p.add_argument('--prepared-path');p.add_argument('--numeric-only',action='store_true')
    p.add_argument('--publication-output',help='Каталог для автономного отчёта на отдельном диске')
    args=p.parse_args()
    if args.resume:root=Path(args.resume)
    else:
        if not (args.parent and args.output):p.error('--parent and --output are required')
        root=prepare(args.parent,args.output,queue=args.queue,parent_publication=args.parent_publication,
            configs=read(args.configs) if args.configs else (),standard=args.standard,seconds=args.seconds)
    if args.prepared_path:atomic_json(args.prepared_path,dict(root=str(root)))
    print(root,flush=True)
    state=execute(root,publish=not args.numeric_only,publication_output=args.publication_output);print(state,flush=True)
    return 0 if state['state'] in ('COMPLETE','NUMERIC_READY','PAUSED','CANCELLED') else 1


if __name__=='__main__':raise SystemExit(main())
