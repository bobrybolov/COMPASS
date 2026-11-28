"""Optional M07b evidence on a D08 question. Legacy questions keep their wire format."""
from collections import defaultdict
import math
from pathlib import Path

from . import experiment_comparison as C,learning_channel_catalog as Catalog
from .analysis_contracts import RouteError,file_hash,identity,read,require,sealed,verify_sealed
from .analysis_input_passport import is_sha
from .core import TARGETS
from .remote_contracts import RemoteError

FLUOROMETRY='compass.experiment-question-fluorometry/1'


def selection(value):
    require(isinstance(value,dict) and set(value)<={'title','releases','require_check','fluorometry','acquisition_family'},
            'QUESTION_EVIDENCE_SCOPE','Неверный состав условий вопроса.')
    releases=value.get('releases',{})
    check=value.get('require_check',False)
    fluorescence=value.get('fluorometry')
    family=value.get('acquisition_family')
    require(isinstance(releases,dict) and set(releases)<=set(TARGETS) and all(map(is_sha,releases.values()))
            and type(check) is bool and (fluorescence is None or is_sha(fluorescence))
            and (family is None or isinstance(family,str) and 0<len(family)<=240),
            'QUESTION_EVIDENCE_SCOPE','Укажите поканальные выпуски, режим и снимок флуориметрии.')
    return dict(title=C.text(value.get('title') or 'Сравнение проектов'),releases=dict(sorted(releases.items())),
                require_check=check,fluorometry=fluorescence,acquisition_family=family)


class Operators:
    def __init__(self,root,base,question):
        self.root=root
        self.base=base
        self.scope=question['evidence']
        self.releases=Catalog.index(base)['releases']
        self.checks={}
        self.input_rows={}
        self.full=bool(question.get('full'))
        self.project_sources={}
        if self.full:
            for source in C.M.latest_sources(base):
                if source['role']=='PROJECT' and 'target' in source:
                    key=C.M.canonical(base,source['project_id']),source['target'],source['scene_id']
                    self.project_sources[key]=source
        for t,id_ in self.scope['releases'].items():
            release=self.releases.get(id_)
            require(release and release['target']==t and release['environment']==question['environment'],
                    'QUESTION_CHANNEL_RELEASE','Выпуск другого канала, среды или эксперимента.')

    def _check(self,pid,target):
        from .learning_channel_domain import project_input
        key=pid,target
        if key not in self.checks:
            id_=self.scope['releases'].get(target)
            try:
                if id_:
                    release=self.releases[id_]
                    inputs=project_input(self.root,self.base,pid,target)
                    Catalog._admit(self.root,self.base,release,inputs)
                    check=Catalog._local_check(self.root,self.base,release,inputs) if self.scope['require_check'] else {}
                else:
                    result=Catalog.selection(self.root,self.base,pid,target,check_local=self.scope['require_check'])
                    require(result['state']=='TECHNICAL_READY',result['state'],result.get('reason','Ожидается общий выпуск.'))
                    release=result['release']
                    check=result.get('check') or {}
                    inputs=result['input']
                if self.full:
                    self.input_rows[key]={r['scene_id']:r for r in inputs['rows']}
                self.checks[key]=release,check,None
            except (RouteError,RemoteError,OSError) as error:
                self.checks[key]=None,None,getattr(error,'code','WAIT_CHANNEL_OPERATOR')
        return self.checks[key]

    def unit_reason(self,pid,target,release,row):
        assembly=(release['assembly'] or {}).get('profiles',{}).get(target)
        if not (row.get('channel_release_id')==release['id']
                and row.get('model_sha256')==release['weights']['sha256']
                and row.get('inference_profile_sha256')==identity(release['inference'])
                and (assembly is None or row.get('profile_sha256')==identity(assembly))):
            return 'WAIT_MATCHED_CHANNEL_GENERATION'
        if not self.full:
            return None
        scene=row['scene_id']
        source=self.project_sources.get((pid,target,scene))
        expected=self.input_rows.get((pid,target),{}).get(scene)
        if not source or not expected or row.get('prepared_input_sha256')!=source['data']['sha256']:
            return 'WAIT_MATCHED_CHANNEL_INPUT'
        if source['environment']=='REAL':
            origin=source.get('origin') or {}
            if any(origin.get(k)!=expected.get(k) for k in ('prepared_sha256','window_sha256')):
                return 'WAIT_MATCHED_CHANNEL_INPUT'
            if ((origin.get('files') or {}).get('W') or {}).get('sha256')!=expected['W_sha256']:
                return 'WAIT_MATCHED_CHANNEL_INPUT'
        return None

    def observation(self,pid,q,ev,metric):
        from .experiment_measurement_registry import endpoint
        if not endpoint(q['metric'],q)['requires_common_model']:
            return metric
        output={}
        for t in q['target'].split('/'):
            wanted=self.scope['releases'].get(t)
            if not wanted and not self.scope['require_check']:
                continue
            release,check,reason=self._check(pid,t)
            receipt=(check or {}).get('receipt_id')
            rows=[r for (scene,target),r in ev.provenance().items() if target==t] if release else []
            if release:
                unmatched=next((bad for r in rows if (bad:=self.unit_reason(pid,t,release,r))),None)
                if not rows or unmatched:
                    reason=unmatched or 'WAIT_MATCHED_CHANNEL_GENERATION'
                elif self.scope['require_check'] and ((check or {}).get('state')!='LOCAL_CHECK_PASSED' or not receipt):
                    reason=(check or {}).get('state') or 'WAIT_INDEPENDENT_CHECK'
            output[t]=dict(release_id=release['id'] if release else wanted,receipt_id=receipt,
                check_status=(check or {}).get('state'),reason=reason,
                model_sha256=release['weights']['sha256'] if release else None,
                generation=ev.binding['generation'],matched_fields=len(rows) if reason is None else None)
        if not output:
            return metric
        blocked=sorted({r['reason'] for r in output.values() if r['reason']})
        result=dict(metric,operator_evidence=output)
        if blocked:
            result.update(value=None,eligible=False,state='MISSING',reason=blocked[0],
                reasons=sorted(set(metric.get('reasons',[])+blocked)))
        result['row_sha256']=identity({k:v for k,v in result.items() if k!='row_sha256'})
        return result


def _factor_estimable(groups,observations,fields,scale,operation):
    """An estimand expressed in group coefficients survives the supported nuisance design."""
    if len(groups)<2 or operation=='WEIGHTED_MEAN' or scale=='WITHIN_FIELD':
        return None
    import numpy as np
    by_project={p:i for i,g in enumerate(groups) for p in g['retained_projects']}
    active=[f for f in fields if f['project_id'] in by_project and f['value'] is not None
            and observations[f['project_id']]['value'] is not None]
    if not active:
        return 'FLUORO_CONTRAST_SUPPORT_MISSING'
    # A validated cross-mode transfer accounts for detector scale. Stain batch remains independent.
    detector_bound=scale=='AFFINE' and all(f.get('scale_evidence') in ('VERIFIED_DIRECT_REGIME','VERIFIED_REPEAT_TRANSFER')
                                         for f in active)
    nuisance=['stain_batch'] if detector_bound else ['stain_batch','configuration']
    if any(not f.get(k) for f in active for k in nuisance):
        return 'FLUORO_BATCH_OR_MODE_UNKNOWN'
    cells=sorted({(by_project[f['project_id']],*(f[k] for k in nuisance)) for f in active})
    terms=np.asarray([[float(row[0]==i) for i in range(len(groups))] for row in cells])
    intercept=[np.ones(len(cells))]
    for j in range(1,len(nuisance)+1):
        categories=sorted({row[j] for row in cells})
        intercept.extend([np.asarray([float(row[j]==v) for row in cells]) for v in categories[1:]])
    design=np.column_stack([*intercept,terms])
    estimand=[0.]*len(intercept)+[g['coefficient'] for g in groups]
    if np.linalg.matrix_rank(design)!=np.linalg.matrix_rank(np.vstack((design,estimand))):
        return 'FLUORO_FACTOR_BATCH_OR_MODE_CONFOUNDED'
    return None


def fluoro_projection(report):
    """The exact numeric view of one M06b question, with per-field source addresses."""
    def field(r):
        s=r['signal'] or {}
        used=r['calibrated'] or s
        return {k:r.get(k) for k in ('id','project_id','scene_id','native_address','source_sha256','mode','configuration',
            'stain_batch','family','depth_um','scale_profile','scale_root','scale_evidence','registration','mask_release',
            'value','reason','available_native_mean','expected_volume_um3')} | dict(
            J_raw=s.get('J'),V_raw=s.get('V_raw'),J_comparable=used.get('J'),J_net=used.get('J_net'),
            V_net=used.get('V_net'),source=s.get('source'),acquisition=r['acquisition'])
    return dict(report_id=report['id'],inventory_id=report['inventory_id'],question=report['question'],
        unit=report['unit'],animals=report['animals'],fields=[field(r) for r in report['fields']],native=report['native'],
        status=report['status'],profiles_used=report['profiles_used'])


def load_fluorometry(root,state,question):
    from . import experiment_fluorometry_registry as F,experiment_fluorometry_protocol as P
    id_=question.get('evidence',{}).get('fluorometry')
    if not id_:
        return None
    ref=state.get(F.SLOT,{}).get(id_)
    require(ref and ref['schema']==P.REPORT and ref['environment']==question['environment'],
            'QUESTION_FLUOROMETRY_SCOPE','Закрепите отчёт флуориметрии этой среды.')
    report=F.load(root,ref)
    return fluoro_projection(report)


def fluorometry(projection,primary,question):
    """Compute a separate equal-animal contrast on one fixed estimand and scale."""
    from .experiment_question_math import moments
    q=projection['question']
    require(projection['report_id']==question['evidence']['fluorometry']
            and q['environment']==question['environment'] and q['experiment_id']==primary['plan']['experiment_id'],
            'QUESTION_FLUOROMETRY_SCOPE','Снимки принадлежат разным вопросам или экспериментам.')
    observations={}
    rows={a['project_id']:a for a in projection['animals']}
    pids=set(primary['plan']['inputs'])
    selected=[p for p in projection['fields'] if p['project_id'] in pids]
    for pid,m in sorted(primary['plan']['inputs'].items()):
        a=rows.get(pid)
        state=a.get('reason') if a else 'WAIT_FLUOROMETRY_FOR_ANIMAL'
        if a and (a['biological_unit_id']!=m['biological_unit_id'] or
                any(a['values'].get(k)!=v for k,v in m['values'].items())):
            state='FLUORO_FACTOR_OR_IDENTITY_CHANGED'
        n=[f for f in selected if f['project_id']==pid]
        releases={f['mask_release']['release_id'] for f in n if f['value'] is not None and f.get('mask_release')}
        if a and q['domain']=='COMMITTED_MASK_CORE':
            pin=question['evidence']['releases'].get(q['target'])
            verified=all(f['mask_release'] and f['mask_release'].get('check_receipt_id')
                         for f in n if f['value'] is not None)
            if not releases or not verified or pin and releases!={pin}:
                state='FLUORO_MASK_GENERATION_UNVERIFIED'
        observations[pid]=dict(project_id=pid,biological_unit_id=m['biological_unit_id'],
            value=a['value'] if a and not state else None,reason=state,unit=projection['unit'],
            native=[r for r in projection['native'] if r['project_id']==pid],
            details=a['details'] if a else None,source_value=a['value'] if a else None,
            scale_profile=a['scale_id'] if a else None,release=a['release_id'] if a else None,
            expected_fields=a['expected_fields'] if a else None,numeric_fields=a['numeric_fields'] if a else None)
    groups=[]
    for g in primary['groups']:
        p=g['projects']
        usable=[i for i in p if observations[i]['value'] is not None]
        full=len(usable)==len(p) and all(c['registered']>=c['expected'] for c in g['cells'])
        unique=len({observations[i]['biological_unit_id'] for i in p})==len(p)
        allowed=bool(usable) and g['expected']!=0 and unique and (full or question['data_policy']=='AVAILABLE_ONLY')
        stats=moments([observations[i]['value'] for i in usable])
        groups.append(dict(term_id=g['term_id'],coefficient=g['coefficient'],expected=g['expected'],declared_projects=p,
            retained_projects=usable,value=stats['mean'] if allowed else None,SD=stats['SD'] if allowed else None,
            reason=('STRUCTURAL_ABSENCE' if g['expected']==0 else 'WAIT_FLUOROMETRY' if not allowed else
                    'AVAILABLE_ONLY_DIFFERENT_ESTIMAND' if not full else None)))
    roots={r['scale_profile'] for r in observations.values() if r['value'] is not None}
    reason=('FLUORO_NATIVE_BY_MODE_ONLY' if q['scale']=='NATIVE_DESCRIPTIVE' else
            'FLUORO_TECHNICAL_ONLY' if q['scale']=='TECHNICAL' else
            'FLUORO_PAIRED_ESTIMAND_UNSUPPORTED' if question['operation']=='PAIRED_DIFFERENCE' else
            'GROUPS_OVERLAP' if sum(len(g['declared_projects']) for g in groups)!=len(pids) else
            'FLUORO_CONTRAST_SUPPORT_MISSING' if any(g['value'] is None for g in groups) else
            'FLUORO_COMMON_ROOT_MISMATCH' if len(roots)!=1 or None in roots else
            _factor_estimable(groups,observations,selected,q['scale'],question['operation']))
    difference=math.fsum(g['value']*g['coefficient'] for g in groups) if reason is None else None
    return sealed(dict(schema=FLUOROMETRY,source=projection,observations=observations,groups=groups,
        contrast=difference,reason=reason,estimand=q['estimand'],scale=q['scale'],unit=projection['unit'],
        selected_fields=selected,biological_CI=None,p_value=None,scientific_qualification=False))


def validate_fluorometry(value,primary,question):
    verify_sealed(value,FLUOROMETRY)
    require(fluorometry(value['source'],primary,question)==value,
            'QUESTION_FLUOROMETRY_NUMBERS','Числа расходятся с закреплённой шкалой и исходными животными.')
    return value


def committed_fields(root,source,pid,*,boundary=lambda:None):
    """Open the same sealed binding, even after a different summary became current."""
    from . import experiment_measurement as M
    from .experiment_comparison_metrics import B
    base=C.M.read(root)
    state=C.read_registry(root,base)
    plan=source['plan']
    require(base['experiment_id']==plan['experiment_id'],'QUESTION_FIELD_EXPERIMENT','Откройте исходный эксперимент.')
    key=plan['bindings'].get(pid)
    ref=next((r for r in state['bindings'].get(pid,[]) if r['id']==key),None)
    require(ref,'WAIT_ANALYSIS','Исходная сводка этой редакции сейчас недоступна.')
    path,binding=B.open_binding(root,ref)
    proof=plan['source_proofs'][pid]
    require(all(binding[k]==proof[k] for k in ('sources','generation','cohort_id','source_project_id','alias_id')),
            'QUESTION_FIELD_SOURCE','Сводка относится к другим измерениям или составу QC.')
    q=plan['query']
    ev=M.Evidence(path,binding,locators=ref.get('sources'))
    try:
        rows,expected=ev.supports(q,M._scenario(binding,q))
        fields=defaultdict(list)
        for r in rows:
            fields[r['scene_id']].append(r)
        results=[]
        provenance=ev.provenance()
        for scene in sorted(expected):
            boundary()
            details=fields[scene]
            counts=M.reduce(ev,details,q,{scene})[0] if details else M.N.missing('WAIT_FIELD_SUPPORT',1)
            volumes={r['V'] for r in details if r.get('V') is not None}
            domains={r['domain_id'] for r in details if r.get('V') is not None}
            observed_volume=next(iter(volumes)) if len(volumes)==len(domains)==1 and all(
                r.get('V') is not None for r in details) else None
            results.append(dict(scene_id=scene,numerator=counts.get('numerator'),denominator=counts.get('denominator'),
                value=counts.get('value'),observed_volume_um3=observed_volume,unit=counts.get('unit'),
                state=counts.get('state'),reason=counts.get('reason'),supports=details,
                source_units=[provenance.get((scene,t)) for t in q['target'].split('/')]))
        return dict(fields=results,project_id=pid,binding_id=key,query=q,source=source['observations'][pid],
                    reference=ref,proof=proof)
    finally:
        ev.close()


def _original_dataset(view):
    from . import experiment_analysis_binding as Binding
    from .experiment_read_process import local_hint

    selection=view['reference'].get('sources') or {}
    locator=selection.get('dataset')
    require(locator and local_hint(locator).exists(),'WAIT_ANALYSIS','Откройте оригинальный Dataset для просмотра масок.')
    folder,snapshot,_,_,sources=Binding.verified(local_hint(locator),None,(None,None),verify_files=False)
    require(Binding.numeric_refs(sources)['dataset']==view['proof']['sources']['dataset'],
            'QUESTION_FIELD_SOURCE','Оригинальный Dataset не совпал с замороженной сводкой.')
    return folder,snapshot


def inspect_field(view,scene,*,boundary=lambda:None):
    """Return images only from the original Analysis of the frozen Dataset."""
    from . import analysis_dataset as D,analysis_gui_reads as GUI
    from .experiment_read_process import local_hint

    folder,snapshot=_original_dataset(view)
    request_path=folder.parent/'request.json'
    require(request_path.is_file(),'WAIT_ANALYSIS','Для изображения нужна исходная рабочая папка Analysis.')
    req=verify_sealed(read(request_path),D.REQUEST,field='snapshot_id')
    require(req['source_plan_id']==snapshot['source_plan_id'] and req['snapshot_id']==snapshot['snapshot_id'],
            'QUESTION_FIELD_SOURCE','Исходный расчёт относится к другому Dataset.')
    address=local_hint(req['source'])
    require(file_hash(address/'plan.json')==req['source_plan_sha256'],'QUESTION_FIELD_SOURCE','Изменился исходный Analysis.')
    unit=next((r.get('unit_key') for r in scene['supports'] if r.get('unit_key')),None)
    require(unit,'WAIT_FIELD_SUPPORT','У поля отсутствует проверенная опора для просмотра.')
    return GUI.external('inspection',root=str(address),unit_key=unit,object_key=None,boundary=boundary)


def inspect_supports(view,scene,*,cancel):
    """Use the common M02 reader for the exact scene, channels and retained IDs."""
    from . import analysis_field_inputs as G, analysis_input_passport as P

    folder,_=_original_dataset(view)
    source=P.open_source(folder,cancel=cancel)
    query=view['query']
    targets=query['target'].split('/')
    scene_id=scene['scene_id']
    ids={r['target']:r['unit_key'] for r in scene['source_units'] if r}
    groups=[group for group in source.groups if all(t in ids and
        (row:=source.units.get((group,scene_id,t))) is not None and row.data['unit_key']==ids[t]
        for t in targets)]
    require(len(groups)==1,'WAIT_FIELD_SUPPORT','У поля нет однозначного результата для выбранных каналов.')
    group=groups[0]
    cohort=query['cohort']
    profile=query['filter']
    field=G.open_field(source,scene_id,group,cohort=cohort,target_profile=profile,donor_profile=profile,cancel=cancel)
    return source,field
