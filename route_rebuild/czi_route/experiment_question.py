"""D08 typed questions, scoped D07 evaluation and atomic numerical suites."""
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime,timezone
import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from . import experiment_comparison as E,experiment_comparison_metrics as L
from . import experiment_measurement as M,experiment_question_math as Math,experiment_question_panels as P
from . import experiment_question_evidence as Evidence
from .analysis_contracts import (RouteError,atomic_bytes,atomic_json,canonical,commit,file_hash,identity,inside,read,
                                require,sealed,verify_commit,verify_sealed)
from .xy_volume_acceptance import sync

QUESTION='compass.experiment-question/1'
PLAN='compass.experiment-comparison-plan/2'
SNAPSHOT='compass.experiment-comparison-snapshot/2'
CASE='compass.experiment-comparison-case/2'
VIEW='compass.experiment-question-view/1'
LOOK='compass.experiment-question-look/1'
KIND='EXPERIMENT_QUESTION_NUMERIC'


@dataclass(frozen=True)
class Prepared:
    snapshot:dict
    cases:dict
    audit:dict|None=None
    revisions:tuple|None=None


def request(value,state):
    allowed={'query','terms','reference','operation','normalization','environment','bindings','data_policy',
        'paired_confirmed','families','targets','cohorts','pair_domain','pair_count','feature','component','cluster_modes','radius_um','evidence','full'}
    require(set(value)<=allowed,'D08_QUESTION_FIELDS','Неизвестные поля типизированного вопроса.')
    options=Evidence.selection(value['evidence']) if 'evidence' in value else None
    selected=dict(value.get('query',{}))
    if options and options['acquisition_family']:
        selected['family']=options['acquisition_family']
    q={k:v for k,v in M.query(selected).items() if v is not None}
    require(not q.get('scenario'),'D08_RECIPE_SCOPE','Фиксированный legacy recipe открывается отдельно; D08 строит явные QC/P16 конфигурации Dataset.')
    terms=L.terms(state['design'],value['terms']);operation=value.get('operation','DIFFERENCE')
    require(operation in ('DIFFERENCE','CONTRAST','WEIGHTED_MEAN','PAIRED_DIFFERENCE'),'D08_OPERATION','Неизвестный тип вопроса.')
    environment=value.get('environment','REAL');require(environment in ('REAL','SYNTHETIC'),'D08_ENVIRONMENT','Укажите REAL или SYN.')
    policy=value.get('data_policy','FULL_REQUIRED');require(policy in ('FULL_REQUIRED','AVAILABLE_ONLY'),'D08_DATA_POLICY','Неизвестный estimand.')
    targets=value.get('targets',list(M.L.TARGETS));families=value.get('families',list(P.FAMILIES))
    require(targets and len(set(targets))==len(targets) and set(targets)<=set(M.L.TARGETS),'D08_TARGETS','Выберите каналы дополнений.')
    require(families and len(set(families))==len(families) and set(families)<=set(P.FAMILIES),'D08_FAMILIES','Неизвестное семейство панелей.')
    cohorts=value.get('cohorts',['ALL_EXPECTED','QC_SELECTED'])
    require(cohorts and len(set(cohorts))==len(cohorts) and set(cohorts)<=set(M.L.COHORTS),'D08_COHORTS','Неизвестный состав чувствительности.')
    modes=value.get('cluster_modes',['MORPHOLOGY','MORPHOLOGY_FLUORESCENCE'])
    require(modes and len(set(modes))==len(modes) and set(modes)<={'MORPHOLOGY','MORPHOLOGY_FLUORESCENCE'},'D08_CLUSTER_MODE','Неизвестный frozen mode.')
    feature=value.get('feature','volume_um3');component=value.get('component',0);radius=value.get('radius_um',5.)
    M.query(dict(metric='MORPH_MEDIAN',feature=feature));M.query(dict(metric='CLUSTER_SHARE',component=component))
    M.query(dict(metric='SPATIAL_K',radius_um=radius))
    domain=value.get('pair_domain','COMMON_ROI');count=value.get('pair_count','N_P10')
    M.query(dict(metric='RATIO_N_RESIDUAL',target='/'.join(M.L.TARGETS[:2]),domain=domain,count_rule=count))
    require(type(value.get('paired_confirmed',False)) is bool,'D08_PAIRING','Подтверждение pairing должно быть явным.')
    out=dict(schema=QUESTION,query=q,terms=terms,reference=value.get('reference'),operation=operation,
        normalization=M.normalization(value.get('normalization',{})),environment=environment,data_policy=policy,
        paired_confirmed=value.get('paired_confirmed',False),families=sorted(set(families)|{'PRIMARY'}),targets=sorted(targets),cohorts=sorted(set(cohorts)|{q['cohort']}),
        pair_domain=domain,pair_count=count,feature=feature,component=component,cluster_modes=sorted(modes),radius_um=float(radius),
        method='DESCRIPTIVE_ONLY',unit='BIOLOGICAL_N',look_policy='EXPLORATORY;EXTERNAL_LOOKS_UNKNOWN')
    if 'full' in value:
        from .experiment_full_comparison import selection
        out['full']=selection(value['full'],q,targets)
        # Admission by channel is part of the full-dataset contract.
        options=Evidence.selection(dict(options or {},require_check=True))
    if options is not None:
        out['evidence']=options
    return sealed(out)


class Session:
    """No global mutable cache. Every source is opened once per prepared suite."""
    OPERATOR=M.OPERATOR
    def __init__(self,operators=None,*,full=False):
        self.sources={}
        self.runtime=M.runtime()
        self.operators=operators
        self.full=full
        self.unavailable={}

    def __getattr__(self,name):
        return getattr(M,name)

    def evidence_for(self,root,pid,ref):
        key=pid,ref['id']
        if key not in self.sources:
            if key in self.unavailable:
                raise self.unavailable[key]
            try:
                folder,binding=M.L.B.open_binding(root,ref)
            except (OSError,RouteError,KeyError) as error:
                self.unavailable[key]=error
                raise
            self.sources[key]=M.Evidence(folder,binding,locators=ref.get('sources'))
        return self.sources[key]

    def observation(self,root,member,ref,q,profile):
        from .experiment_full_comparison import INPUT_ERRORS
        try:
            ev=self.evidence_for(root,member['project_id'],ref)
            metric,binding,flags=M.observation(root,member,ref,q,profile,_evidence=ev,_runtime=self.runtime)
            if self.operators is not None:
                metric=self.operators.observation(member['project_id'],q,ev,metric)
            return metric,binding,flags
        except INPUT_ERRORS as error:
            reason=getattr(error,'code','WAIT_PROJECT_ANALYSIS_INPUT')
            if not self.full or reason in ('CANCELLED','D08_CANCELLED'):
                raise
            return L._missing(reason,observed_value=None,detail=str(error)),None,['WAIT_PROJECT_ANALYSIS_INPUT']

    def close(self):
        for ev in self.sources.values():ev.close()


def default_request(base,state):
    """Use explicit registered values, never parse time/treatment from a label."""
    members=[m for m in E.members(base,state).values() if not m['archived']]
    real=[m for m in members if m['environment']=='REAL'];members=real or [m for m in members if m['environment']=='SYNTHETIC']
    factors={f['factor_id']:f for f in state['design']['factors']}
    def order(m):
        values=[]
        for key,f in sorted(factors.items()):
            v=m['values'].get(key);levels={x['level_id']:x for x in f.get('levels',[])}
            n=v if f['kind']=='continuous' else levels.get(v,{}).get('numeric')
            if f['kind'] in ('continuous','ordered_categorical') and n is not None:values.append((key,0,float(n)))
            else:values.append((key,1,list(levels).index(v) if v in levels else len(levels)))
        return tuple(values),m['biological_unit_id']
    members=sorted(members,key=order)
    # A draft compares distinct, explicitly assigned cells, never two arbitrary
    # replicates or a wildcard unknown against one condition.
    cells={}
    for m in members:
        if factors and all(m['values'].get(k) is not None for k in factors):
            values={k:m['values'][k] for k in sorted(factors)}
            cells.setdefault(identity(values),values)
    terms=[]
    for i,values in enumerate(list(cells.values())[:2]):
        tests=[dict(factor_id=k,op='eq',value=v) for k,v in values.items()]
        terms.append(dict(term_id='A' if i==0 else 'B',coefficient=-1. if i==0 else 1.,any=[tests]))
    if len(terms)<2:terms=[dict(term_id='ALL',coefficient=1.,any=[[]])]
    return dict(query={},terms=terms,reference='A' if len(terms)==2 else None,
        operation='DIFFERENCE' if len(terms)==2 else 'WEIGHTED_MEAN',environment=(members[0]['environment'] if members else 'REAL'))


def question_inputs(root,value):
    base,state=E.inspection_context(root) if 'full' in value else (E.M.read(root),None)
    if state is None:
        state=E.read_registry(root,base)
    question=request(value,state)
    members=E.members(base,state)
    eligible={pid:m for pid,m in members.items() if not m['archived'] and m['environment']==question['environment']}
    scope=(question.get('full') or {}).get('projects')
    if scope is not None:
        require(set(scope)<=set(eligible),'D08_PROJECT_SCOPE','Выберите действующих участников одной среды.')
    selected={pid for pid,m in eligible.items() if (scope is None or pid in scope)
              and any(L.matches(t,m['values']) for t in question['terms'])}
    if scope is not None:
        require(selected,'D08_NO_MATCHING_SUBJECTS','Выбранные участники не входят ни в один терм вопроса.')
    supplied=value.get('bindings',{});require(set(supplied)<=selected,'D08_BINDING_PROJECT','Сводка вне состава вопроса.')
    pinned={}
    for pid in sorted(selected):
        refs=state['bindings'].get(pid,[])
        chosen=supplied.get(pid,refs[-1]['id'] if refs else None)
        require(chosen is None and not refs or any(r['id']==chosen for r in refs),'D08_BINDING_REQUIRED','Выберите конкретную численную сводку проекта.')
        pinned[pid]=chosen
    return base,state,question,pinned


def preview(root,value,*,boundary=lambda:None,progress=lambda *a:None,checkpoint=None):
    base,state,question,pinned=question_inputs(root,value)
    full=question.get('full')
    if checkpoint:
        checkpoint.verify(base,state,question,pinned)
    operators=Evidence.Operators(root,base,question) if question.get('evidence') else None
    projection=Evidence.load_fluorometry(root,state,question)
    definitions=P.catalogue(question);cases={};session=Session(operators,full=bool(full))
    try:
        for i,definition in enumerate(definitions):
            boundary();q=definition['query']
            req=dict(query=q,terms=question['terms'],reference=question['reference'],environment=question['environment'],
                operation='DIFFERENCE' if question['operation']=='PAIRED_DIFFERENCE' else question['operation'],
                normalization=question['normalization'],bindings=pinned)
            if full:
                req['project_scope']=full['projects']
            case=checkpoint.lookup(definition) if checkpoint else None
            if case is None:
                _,source=L.compare(root,base,state,req,_adapter=session)
                result=Math.derive(source,question)
                case=sealed(dict(schema=CASE,source=source,result=result,
                                 source_role='PER_N_ROWS_AND_FIXED_INPUTS;D08_RESULT_IS_AUTHORITATIVE'))
                if checkpoint:
                    checkpoint.save(definition,case)
            cases[case['id']]=case
            progress(i+1,len(definitions),q['metric']+' · '+q['target'])
        primary=next(cid for cid,c in cases.items() if c['source']['plan']['query']==question['query'])
        source=cases[primary]['source'];primary_result=cases[primary]['result'];panels=P.registry(cases,definitions)
        code=('experiment_question.py','experiment_question_math.py','experiment_question_panels.py')
        if question.get('evidence'):
            code+=('experiment_question_evidence.py',)
        if full:
            code+=('experiment_full_comparison.py',)
        plan=sealed(dict(**{k:v for k,v in source['plan'].items() if k not in ('id','schema')},schema=PLAN,
            question=question,case_queries=[d['query'] for d in definitions],design_audit=Math.design_audit(base,state,question['environment']),
            data_cut=identity(dict(inputs=source['plan']['inputs'],bindings=pinned,factors=source['plan']['factor_definitions'],cells=source['plan']['cells'])),
            claim_scope='DESCRIPTIVE',method_capability='NO_INFERENTIAL_CAPABILITY',numerical_version='D08/1;D07/2',
            question_code={n:file_hash(Path(__file__).parent/n) for n in code}))
        refs={cid:dict(file='cases/'+cid+'.json',sha256=hashlib.sha256(canonical(c)+b'\n').hexdigest(),bytes=len(canonical(c))+1) for cid,c in sorted(cases.items())}
        optional={'fluorometry':Evidence.fluorometry(projection,source,question)} if projection else {}
        if full:
            from .experiment_full_comparison import report_projection
            optional['full_dataset']=report_projection(root,base,state,question,pinned,session,
                                                       cases,projection is not None,boundary=boundary)
        snapshot=sealed(dict(schema=SNAPSHOT,plan=plan,primary_case_id=primary,cases=refs,panels=panels,
            groups=primary_result['groups'],observations=source['observations'],unassigned=source['unassigned'],
            **{k:v for k,v in primary_result.items() if k!='groups'},claim_scope='DESCRIPTIVE',
            environment=question['environment'],numerical_scope='COMPARISON_NUMERIC;SOURCE_REFS_EXTERNAL',**optional))
        # Registry labels/revisions are a receipt, never part of numerical identity.
        require(M.runtime()==session.runtime,'D08_OPERATOR_CHANGED','Код изменился во время расчёта.')
        current=E.inspection_context(root) if full else None
        if current is None:
            now=E.M.read(root)
            current=now,E.read_registry(root,now)
        require(E.revisions(*current)==E.revisions(base,state),'D08_STALE',
                'Состав изменился во время расчёта. Обновите черновик.')
        audit=sealed(dict(schema=VIEW,snapshot_id=snapshot['id'],at_utc=datetime.now(timezone.utc).isoformat(),
            source_revision=list(E.revisions(base,state)),look_scope='THIS_CLIENT_PREPARED_VIEWS;EXTERNAL_VIEWS_UNKNOWN'))
        prepared=Prepared(snapshot,cases,audit,E.revisions(base,state));validate(prepared,boundary=boundary);return prepared
    finally:session.close()


def validate_manifest(snapshot):
    verify_sealed(snapshot,SNAPSHOT);plan=verify_sealed(snapshot['plan'],PLAN);question=verify_sealed(plan['question'],QUESTION)
    require(plan['normalization']==question['normalization'] and M.normalization(plan['normalization'])==plan['normalization']
        and snapshot['primary_case_id'] in snapshot['cases']
        and 0<len(snapshot['cases'])<=(1800 if 'full' in question else 1200)
        and sum(r['bytes'] for r in snapshot['cases'].values())<=512*2**20
        and snapshot['p_value'] is None and snapshot['biological_CI'] is None and snapshot['claim_scope']=='DESCRIPTIVE',
        'D08_SNAPSHOT','Нарушен контракт вопроса или независимости.')
    for cid,ref in snapshot['cases'].items():
        require(ref['file']=='cases/'+cid+'.json' and len(cid)==64 and 0<ref['bytes']<=64*2**20,'D08_CASE_PATH','Неверная ссылка конфигурации.')
    union=set()
    for panel in snapshot['panels']:
        verify_sealed(panel,'compass.experiment-question-panel/1');require(set(panel['case_ids'])<=set(snapshot['cases']),'D08_PANEL','Панель ссылается на чужие числа.');union.update(panel['case_ids'])
    require(union==set(snapshot['cases']),'D08_PANEL_COVERAGE','Часть чисел отсутствует в каталоге панелей.')
    if 'evidence' in question:
        require(Evidence.selection(question['evidence'])==question['evidence']
                and ('fluorometry' in snapshot)==bool(question['evidence']['fluorometry']),
                'QUESTION_EVIDENCE_SCOPE','Снимок утратил закреплённые условия или флуориметрию.')
    if 'full' in question or 'full_dataset' in snapshot:
        from .experiment_full_comparison import validate_projection
        validate_projection(snapshot)
    return snapshot


def validate(prepared,*,boundary=lambda:None):
    snapshot=validate_manifest(prepared.snapshot);require(set(prepared.cases)==set(snapshot['cases']),'D08_CLOSURE','Численное замыкание неполно.')
    from .experiment_comparison_report import validate_snapshot
    definitions=P.catalogue(snapshot['plan']['question'])
    for cid,case in prepared.cases.items():
        boundary()
        verify_sealed(case,CASE);require(case['id']==cid,'D08_CASE','Подменена конфигурация.')
        require(case['source_role']=='PER_N_ROWS_AND_FIXED_INPUTS;D08_RESULT_IS_AUTHORITATIVE','D08_CASE','Неизвестная роль source.')
        source=validate_snapshot(case['source']);q=source['plan']['query'];question=snapshot['plan']['question']
        require(source['plan']['normalization']==question['normalization'] and source['plan']['bindings']==snapshot['plan']['bindings']
            and source['plan']['inputs']==snapshot['plan']['inputs'] and source['plan']['terms']==question['terms'],
            'D08_CASE_SOURCE','Смешаны данные или условия разных вопросов.')
        require(Math.derive(source,question)==case['result'],'D08_CASE_NUMBERS','Mean/contrast/eligibility расходятся с исходными строками.')
        ref=snapshot['cases'][cid];wire=canonical(case)+b'\n'
        require(hashlib.sha256(wire).hexdigest()==ref['sha256'] and len(wire)==ref['bytes'],'D08_CASE_BYTES','Изменились байты численной конфигурации.')
    require({identity(c['source']['plan']['query']) for c in prepared.cases.values()}=={identity(d['query']) for d in definitions},
        'D08_CASE_COVERAGE','Запрос и состав конфигураций различаются.')
    require(P.registry(prepared.cases,definitions)==snapshot['panels'],'D08_PANEL_COVERAGE','Каталог не отражает все числа.')
    primary=prepared.cases[snapshot['primary_case_id']]
    inherited={k:v for k,v in primary['source']['plan'].items() if k not in ('id','schema')}
    require(all(snapshot['plan'].get(k)==v for k,v in inherited.items()),
        'D08_PLAN_SOURCE','Шапка вопроса расходится с закреплёнными входами основного показателя.')
    cut=identity(dict(inputs=snapshot['plan']['inputs'],bindings=snapshot['plan']['bindings'],
        factors=snapshot['plan']['factor_definitions'],cells=snapshot['plan']['cells']))
    require(cut==snapshot['plan']['data_cut'] and snapshot['plan']['case_queries']==[d['query'] for d in definitions]
        and snapshot['plan']['environment']==question['environment'] and snapshot['plan']['terms']==question['terms']
        and snapshot['plan']['query']==question['query'],
        'D08_PLAN_SOURCE','Изменились data cut, условия или состав запроса.')
    require(primary['source']['plan']['query']==snapshot['plan']['query'] and snapshot['observations']==primary['source']['observations']
        and snapshot['groups']==primary['result']['groups'] and all(snapshot[k]==v for k,v in primary['result'].items() if k!='groups'),
        'D08_PRIMARY','Основная карточка расходится с численным снимком.')
    if 'fluorometry' in snapshot:
        Evidence.validate_fluorometry(snapshot['fluorometry'],primary['source'],snapshot['plan']['question'])
    if 'full_dataset' in snapshot:
        from .experiment_full_comparison import validate_projection
        validate_projection(snapshot,prepared.cases)
    return prepared


def write_suite(target,prepared,*,boundary=lambda:None):
    validate(prepared,boundary=boundary);target=Path(target);snapshot=prepared.snapshot
    require(not target.is_symlink(),'D08_PATH','Ссылка вместо численного пакета.')
    if target.exists():
        old=read_suite(target);require(old.snapshot==snapshot,'D08_EXISTING','По адресу находится другой снимок.');return target
    target.parent.mkdir(parents=True,exist_ok=True)
    size=sum(r['bytes'] for r in snapshot['cases'].values())+len(canonical(snapshot))+1
    require(size<=512*2**20 and shutil.disk_usage(target.parent).free>=size*2+32*2**20,'D08_DISK','Недостаточно диска или превышен512МиБ бюджет; ничего не обрезано.')
    with TemporaryDirectory(prefix='.D08-numeric-',dir=target.parent) as temp:
        stage=Path(temp)/'numeric';stage.mkdir();(stage/'cases').mkdir()
        for cid,case in prepared.cases.items():boundary();atomic_json(stage/snapshot['cases'][cid]['file'],case)
        atomic_json(stage/'snapshot.json',snapshot)
        names=['snapshot.json',*[r['file'] for r in snapshot['cases'].values()]]
        commit(stage,names,binding=dict(comparison_id=snapshot['id']),kind=KIND)
        read_suite(stage);boundary()
        try:stage.rename(target)
        except OSError:
            if not target.is_dir():raise
            require(read_suite(target).snapshot==snapshot,'D08_EXISTING','Одновременная публикация другого снимка.')
        sync(target.parent)
    return target


def read_suite(path):
    root=Path(path);require(not root.is_symlink(),'D08_PATH','Ссылка вместо численного пакета.')
    snapshot=validate_manifest(read(root/'snapshot.json'))
    proof=verify_commit(root,binding=dict(comparison_id=snapshot['id']),kind=KIND)
    require(set(proof['files'])=={'snapshot.json',*[r['file'] for r in snapshot['cases'].values()]},'D08_CLOSURE','Неполный состав численного пакета.')
    cases={}
    for cid,ref in snapshot['cases'].items():
        p=inside(root,ref['file']);require(p.stat().st_size==ref['bytes'] and file_hash(p)==ref['sha256'],'D08_CASE_BYTES','Конфигурация повреждена.');cases[cid]=read(p)
    return validate(Prepared(snapshot,cases))


def load(root,ref):
    marker=Path(root)/'PORTABLE.json'
    require(not marker.exists() or read(marker)['scope']=='analysis-portable','NOT_ANALYSIS_PORTABLE',
        'Это перенос только метаданных; для чисел откройте analysis-portable пакет.')
    snapshot=E.load(root,ref,SNAPSHOT);prepared=read_suite(numeric_path(root,snapshot['id']))
    require(prepared.snapshot==snapshot,'D08_CLOSURE','Registry и numerical пакет различаются.');return prepared


def numeric_path(root,id_):
    base=E.root_path(root);parent=base/'numerical';target=parent/E.identifier(id_)
    require(not parent.is_symlink() and not target.is_symlink() and target.resolve().is_relative_to(base),
        'D08_PATH','Численный пакет должен принадлежать этому эксперименту.')
    return target


def freeze(root,prepared,*,expected,boundary=lambda:None):
    validate(prepared);require(prepared.audit is not None,'D08_REVIEW_REQUIRED','Для нового freeze подготовьте черновик с текущими входами.')
    verify_sealed(prepared.audit,VIEW);snapshot=prepared.snapshot
    require(prepared.audit['snapshot_id']==snapshot['id'] and tuple(prepared.audit['source_revision'])==prepared.revisions,
        'D08_REVIEW_REQUIRED','Просмотр относится к другой численной редакции.')
    look=sealed(dict(schema=LOOK,snapshot_id=snapshot['id'],data_cut=snapshot['plan']['data_cut'],view=prepared.audit,
        mode='EXPLORATORY',external_look_history='UNKNOWN',claim_scope='DESCRIPTIVE'))
    base=E.M.read(root);state=E.read_registry(root,base)
    if look['id'] in state.get('question_looks',{}):return load(root,state['snapshots'][snapshot['id']])
    require(tuple(expected)==prepared.revisions==E.revisions(base,state),'D08_STALE','Редакция изменилась; обновите diff и расчёт.')
    # Verify exact bindings, including all frozen file hashes, immediately before write.
    for pid,bid in snapshot['plan']['bindings'].items():
        boundary()
        if bid and (not snapshot.get('full_dataset') or pid in snapshot['plan']['source_proofs']):
            M.L.B.open_binding(root,next(r for r in state['bindings'][pid] if r['id']==bid))
    def action(_,draft):
        boundary();write_suite(numeric_path(root,snapshot['id']),prepared,boundary=boundary)
        draft['plans'][snapshot['plan']['id']]=E.store(root,'plans',snapshot['plan'])
        draft['snapshots'][snapshot['id']]=E.store(root,'snapshots',snapshot)
        draft.setdefault('question_looks',{})[look['id']]=E.store(root,'looks',look)
    E.update(root,expected,action);return prepared


def binding_diff(base,state,selected):
    result=[]
    for pid,m in sorted(E.members(base,state).items()):
        if m['archived']:continue
        refs=state['bindings'].get(pid,[]);latest=refs[-1] if refs else None;old=next((r for r in refs if r['id']==selected.get(pid)),None)
        result.append(dict(project_id=pid,label=m['label'],biological_unit_id=m['biological_unit_id'],selected=old['id'] if old else None,
            latest=latest['id'] if latest else None,changed=selected.get(pid)!=(latest['id'] if latest else None),
            old_cohort=old.get('cohort_id') if old else None,new_cohort=latest.get('cohort_id') if latest else None,
            generation=latest.get('generation') if latest else None,
            offers=len(state.get('analysis_offers',{}).get(pid,[])),state='BOUND' if latest else 'WAIT_ANALYSIS'))
    return result
