"""AQ02 independent anatomical scene-selection overlay.

The legacy cohort, report, technical review, Project registry and experiment
binding are strictly read-only. A draft is a compare-and-swap document; a
confirmed selection is immutable and visible only after its draft commit.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from collections import defaultdict
import math,shutil,time

from . import analysis as A
from .analysis_contracts import (SCHEMAS, atomic_json, check_binding, file_binding, inside, read,
                                 require, sealed, verify_sealed, verify_commit)
from .analysis_cohorts import read_cohort
from .analysis_scene_review import read_review_state, require_review
from .core import RouteError, identity
from .analysis_anatomical_qc_contracts import (PROFILE, TARGETS, sha, number, nonempty,
                                             validate_profile, validate_bindings)
from .analysis_anatomical_qc_inputs import (_get, _put, _lock, _fresh_bindings, prepare_queue)
from .analysis_anatomical_review_sources import (ACCOUNTING, INSPECTION, DOMAIN, COUNT,
    inventory, queue_context, scene_record, prepare_accounting, load_accounting)

DRAFT='compass.anatomical-scene-review-draft/1'
SELECTION='compass.anatomical-scene-selection/1'
SUMMARY='compass.anatomical-selected-summary/1'
VIEW='compass.anatomical-scene-view-attestation/1'
BASELINE='compass.anatomical-scene-baseline/1'
DECISIONS=('INCLUDE','EXCLUDE','REVIEW')
EXCLUDE_REASONS=('LIKELY_OUTSIDE_TARGET_REGION','INSUFFICIENT_TARGET_REPRESENTATION',
                 'PROBABLE_FRAGMENTATION','TECHNICAL_ACQUISITION_ARTIFACT',
                 'TECHNICAL_SEGMENTATION_DEFECT','OTHER_JUSTIFIED_EXCLUSION')
TECHNICAL_REASONS=EXCLUDE_REASONS[3:5]
FILTERS=('QUEUE','ALL','FEW_CORE_ANCHORS','SPARSE_SUPPORT','CROWDED_SHORT_SMALL','WEAK_NATIVE_SIGNAL',
         'MULTIPLE','MANUAL','BLOCKED','UNRESOLVED','EXCLUDED')


def now():return datetime.now(timezone.utc).isoformat()


def _timestamp(value):
    try:
        t=datetime.fromisoformat(value)
        return t.utcoffset() is not None and t.utcoffset().total_seconds()==0
    except (ValueError,TypeError,AttributeError):return False


def _path(root, target, profile_id, draft_id):
    require(target in TARGETS and sha(profile_id) and sha(draft_id),'AQ02_DRAFT','Неверный адрес черновика.')
    return inside(root,f'anatomical_qc/reviews/{target}/{profile_id}/{draft_id}.json')


def _draft_key(q,base,accounting,parent):
    return identity(dict(queue_id=q['id'],baseline_id=base['id'],accounting_id=accounting['id'],parent_selection_id=parent))


def _cohort_choices(root,plan):
    state=read_review_state(root,plan['id']);confirmed=(state or {}).get('confirmed_cohort_id') if (state or {}).get('state')=='QC_REVIEW_CONFIRMED' else None
    result=[]
    for path in sorted((Path(root)/'cohorts').glob('*.json')):
        cohort=read_cohort(root,path)
        if cohort['kind']=='ALL_EXPECTED' or cohort['id']==confirmed:
            result.append(dict(id=cohort['id'],kind=cohort['kind'],included=len(cohort['included_scenes']),
                               expected=len(cohort['scene_rows']),confirmed=cohort['id']==confirmed))
    return result


def _baseline_report(root, plan_id, cohort_id, source_revision):
    # A report is optional at AQ02, required by AQ03. No report build is invoked.
    root=Path(root);paths=[]
    latest=root/'latest-report.json'
    if latest.is_file():
        index=read(latest)
        if index.get('cohort_id')==cohort_id:
            p=inside(root,index['path'])
            require(file_binding(p)['sha256']==index['sha256'],'AQ02_BASELINE','Изменён исходный отчёт Analysis.')
            paths.append(p)
    for p in sorted((root/'reports').glob('*/report.json')):
        if p in paths:continue
        try:c=read(p.parent/'commit.json')
        except RouteError:continue
        if c.get('kind')=='REPORT' and (c.get('binding') or {}).get('cohort_id')==cohort_id:paths.append(p)
    for p in paths:
        report=verify_sealed(read(p),SCHEMAS['report']);c=verify_commit(p.parent,kind='REPORT')
        require(report['plan_id']==plan_id and report['cohort']['id']==cohort_id
            and c['binding']['plan_id']==plan_id and c['binding']['cohort_id']==cohort_id
            and identity(report['source_ledger'])==c['binding']['ledger'],'AQ02_BASELINE','Отчёт относится к другой исходной выборке.')
        # A valid historical report of the same cohort is not a report of
        # the queue's measured-unit revision. Wait for a matching report.
        if identity(report['source_ledger']['units'])==source_revision:
            return dict(state='COMMITTED',binding=file_binding(p),commit=file_binding(p.parent/'commit.json'),report_id=report['id'])
    return dict(state='WAIT_BASELINE_REPORT',binding=None,commit=None,report_id=None)


def capture_baseline(root,q,scope,cohort_id):
    require(sha(cohort_id),'AQ02_BASELINE','Выберите закреплённый исходный состав.')
    plan=A.plan(root);cohort=read_cohort(root,cohort_id)
    require(cohort['kind'] in ('ALL_EXPECTED','QC_SELECTED'),'AQ02_BASELINE','Нужен полный или подтверждённый технический состав.')
    if cohort['kind']=='QC_SELECTED':
        accepted=require_review(root,plan,cohort_id=cohort_id)
        require(accepted is not None and accepted['id']==cohort_id,'AQ02_BASELINE','Технический состав ещё не подтверждён.')
    roster=[r['scene_id'] for r in scope['roster']]
    by={r['scene_id']:r for r in cohort['scene_rows']}
    require(len(by)==len(cohort['scene_rows']) and set(roster)<=set(by),'AQ02_BASELINE','В исходном составе отсутствуют ожидаемые сцены.')
    require(set(cohort['included_scenes'])=={s for s,r in by.items() if r['decision']!='EXCLUDE'},'AQ02_BASELINE','Исходный состав не согласован с решениями.')
    if cohort['kind']=='ALL_EXPECTED':require(all(by[s]['decision']=='INCLUDE' for s in roster),'AQ02_BASELINE','Полный состав содержит исключения.')
    rows=[deepcopy(by[s]) for s in roster]
    return sealed(dict(schema=BASELINE,plan_id=q['plan_id'],project_id=q['project_id'],generation_id=q['generation_id'],
        roster_id=q['roster_id'],cohort_id=cohort_id,cohort_kind=cohort['kind'],cohort_binding=file_binding(Path(root)/'cohorts'/(cohort_id+'.json')),
        rows=rows,included_scenes=[r['scene_id'] for r in rows if r['decision']!='EXCLUDE'],
        excluded_scenes=[r['scene_id'] for r in rows if r['decision']=='EXCLUDE'],
        report=_baseline_report(root,q['plan_id'],cohort_id,scope['source_revision']),projection='EXPLICIT_SELECTED_GENERATION_ROSTER'))


def validate_baseline(base,q,scope,*,root=None,fresh=False):
    verify_sealed(base,BASELINE);roster=[r['scene_id'] for r in scope['roster']]
    require(all(base.get(k)==q[k] for k in ('plan_id','project_id','generation_id','roster_id'))
        and sha(base.get('cohort_id')) and base.get('cohort_kind') in ('ALL_EXPECTED','QC_SELECTED')
        and [r.get('scene_id') for r in base['rows']]==roster
        and all(r.get('decision') in DECISIONS and nonempty(r.get('reason')) for r in base['rows'])
        and base['included_scenes']==[r['scene_id'] for r in base['rows'] if r['decision']!='EXCLUDE']
        and base['excluded_scenes']==[r['scene_id'] for r in base['rows'] if r['decision']=='EXCLUDE'],
        'AQ02_BASELINE','Нарушен закреплённый исходный состав.')
    report=base['report'];require(report.get('state') in ('COMMITTED','WAIT_BASELINE_REPORT')
        and (sha(report.get('report_id')) and isinstance(report.get('binding'),dict) and isinstance(report.get('commit'),dict) if report['state']=='COMMITTED'
             else report.get('report_id') is None and report.get('binding') is None and report.get('commit') is None)
        and (base['cohort_kind']!='ALL_EXPECTED' or not base['excluded_scenes']),
        'AQ02_BASELINE','Неизвестный статус исходного отчёта.')
    if fresh:
        # Compare the exact snapshotted cohort, not the current display filter.
        path=Path(root)/'cohorts'/(base['cohort_id']+'.json')
        require(file_binding(path)==base['cohort_binding'],'AQ02_BASELINE','Изменён исходный состав Analysis.')
        c=read_cohort(root,base['cohort_id']);by={r['scene_id']:r for r in c['scene_rows']}
        require(c['kind']==base['cohort_kind'] and [by[s] for s in roster]==base['rows'],'AQ02_BASELINE','Исходные технические решения изменились.')
        if c['kind']=='QC_SELECTED':
            accepted=require_review(root,A.plan(root),cohort_id=c['id'])
            require(accepted is not None and accepted['id']==c['id'],'AQ02_BASELINE','Технический состав больше не является действующим.')
        if report['state']=='COMMITTED':
            p=check_binding(report['binding']);check_binding(report['commit']);r=verify_sealed(read(p),SCHEMAS['report']);commit=verify_commit(p.parent,kind='REPORT')
            require(r['id']==report['report_id'] and r['plan_id']==q['plan_id'] and r['cohort']['id']==c['id']
                and commit['binding']['cohort_id']==c['id'] and commit['binding']['plan_id']==q['plan_id']
                and identity(r['source_ledger'])==commit['binding']['ledger']
                and identity(r['source_ledger']['units'])==scope['source_revision'],'AQ02_BASELINE','Изменена привязка исходного отчёта.')
    return base


def catalogue(root):
    v=inventory(root);plan=A.plan(root);folder=Path(root)/'anatomical_qc'
    v['baselines']=_cohort_choices(root,plan);v['profiles']=[];v['drafts']=[];v['damaged']=[]
    for p in sorted((folder/'profiles').glob('*.json')):
        try:v['profiles'].append(validate_profile(_get(p.parent,p.stem,PROFILE)))
        except (RouteError,OSError,ValueError,KeyError):v['damaged'].append(str(p.relative_to(folder)))
    for p in sorted((folder/'reviews').glob('*/*/*.json')):
        try:
            d=verify_sealed(read(p),DRAFT)
            require(p==_path(root,d['target'],d['profile_id'],d['draft_id']),'AQ02_DRAFT','Чужой адрес черновика.')
            require(d['project_id']==v['project_id'] and d['plan_id']==v['plan_id'],'AQ02_DRAFT','Черновик другого запуска.')
            v['drafts'].append({k:d[k] for k in ('draft_id','id','target','profile_id','queue_id','generation_id','state','updated_at','baseline_id','selection_id')})
        except (RouteError,OSError,ValueError,KeyError):v['damaged'].append(str(p.relative_to(folder)))
    v['drafts'].sort(key=lambda d:(d['updated_at'],d['draft_id']),reverse=True)
    return v


def save_profile(root,profile):
    validate_profile(profile)
    with _lock(root) as folder:
        _put(folder/'profiles',profile,PROFILE)
    return profile


def train_profile_evidence(root,option,paths,*,boundary=lambda:None):
    """Choose explicitly frozen TRAIN manifests. No CHECK image is ever decoded."""
    from .xy_volume_check import reference_identity
    from .analysis_anatomical_qc_train import train_witness
    plan=A.plan(root);require(option['project_id']==plan['project_id'],'AQ02_TRAIN','TRAIN относится к другому проекту.')
    references=[];attachments={}
    for p in paths:
        boundary();p=Path(p).resolve();meta=read(p)
        require(meta.get('role')=='TRAIN' and meta.get('project_id')==option['project_id'] and meta.get('target')==option['target'],'AQ02_TRAIN','Выберите только TRAIN данного проекта и канала.')
        references.append(dict(path=str(p),reference_id=reference_identity(meta)))
        # Only a registered native TRAIN unit may supply a native attachment.
        same=[u for u in plan['units'] if u.get('role')=='TRAIN' and u['scene_id']==meta['scene_id'] and u['target']==option['target'] and u.get('native')]
        if len(same)==1:attachments[meta['scene_id']]=dict(native=same[0]['native'])
    witness=train_witness(option['project_id'],option['target'],references,environment=option['environment'],native_by_scene=attachments,boundary=boundary)
    require(witness['z_step_um']==option['z_step_um'],'AQ02_TRAIN','TRAIN имеет другой приобретённый Z-шаг.')
    return witness


def initial_rows(q):
    return [dict(scene_id=r['scene_id'],evidence_id=r['evidence_id'],manual=r['manual'],
                 decision='REVIEW' if r['required'] or r['blocked'] else 'INCLUDE',
                 reason=None if r['required'] or r['blocked'] else 'NOT_REVIEWED_RETAINED',
                 comment='',author=None,decided_at=None,view=None,request_geometry_exclusion=False,geometry_reason='')
            for r in sorted(q['rows'],key=lambda r:r['scene_id'])]


def attest_view(q,evidence,receipt,*,actor,source_z,label_id=None,raw_display_state='MASK_ONLY'):
    """An individual operator attestation after a single-scene viewer is shown.

    It records viewing, not anatomical truth. Group actions cannot create it.
    """
    verify_sealed(receipt,INSPECTION)
    require(nonempty(actor) and raw_display_state in ('NATIVE_RAW_DISPLAYED','MASK_ONLY')
        and (raw_display_state!='NATIVE_RAW_DISPLAYED' or receipt['raw_available'])
        and all(receipt.get(k)==v for k,v in dict(queue_id=q['id'],evidence_id=evidence['id'],scene_id=evidence['scene_id'],
            target=q['target'],unit_key=evidence['unit_key'],source=evidence['source'],grid_id=identity(evidence['grid']),view_scope='SINGLE_SCENE_ONLY').items())
        and type(source_z) is int and source_z in evidence['grid']['context_source_z']
        and (label_id is None or type(label_id) is int and label_id in {o['id'] for o in evidence['objects']}),
        'AQ02_VIEW','Просмотр должен относиться к отдельной сцене и её исходному слою.')
    return sealed(dict(schema=VIEW,inspection=deepcopy(receipt),actor=actor.strip(),viewed_at=now(),source_z=source_z,
        label_id=label_id,raw_display_state=raw_display_state,affirmed_individually=True,anatomical_qualification='ANATOMY_UNVERIFIED'))


def _validate_view(row,q,e):
    view=verify_sealed(row['view'],VIEW);r=verify_sealed(view['inspection'],INSPECTION)
    require(nonempty(view.get('actor')) and _timestamp(view.get('viewed_at')) and view.get('affirmed_individually') is True
        and view.get('anatomical_qualification')=='ANATOMY_UNVERIFIED' and e['state'] in ('OBSERVED','VALID_EMPTY')
        and all(r.get(k)==v for k,v in dict(queue_id=q['id'],evidence_id=e['id'],scene_id=e['scene_id'],target=q['target'],
            unit_key=e['unit_key'],source=e['source'],grid_id=identity(e['grid']),view_scope='SINGLE_SCENE_ONLY').items())
        and type(r.get('raw_available')) is bool and view.get('raw_display_state') in ('MASK_ONLY','NATIVE_RAW_DISPLAYED')
        and (view['raw_display_state']!='NATIVE_RAW_DISPLAYED' or r['raw_available'])
        and type(view.get('source_z')) is int and view['source_z'] in e['grid']['context_source_z']
        and (view.get('label_id') is None or type(view['label_id']) is int and view['label_id'] in {o['id'] for o in e['objects']}),
        'AQ02_VIEW','Отметка просмотра относится к другим данным.')
    validate_bindings(r['labels_bindings'])
    require(bool(r['labels_bindings']) and all(b in e['bindings'] for b in r['labels_bindings']),
            'AQ02_VIEW','Отметка просмотра не связана с принятыми масками и опорой.')
    return view


def edit_decision(row,decision,*,actor,reason=None,comment='',request_geometry_exclusion=False,geometry_reason=''):
    """Pure draft edit. The durable writer revalidates the individual view."""
    require(decision in DECISIONS and nonempty(actor),'AQ02_DECISION','Укажите автора и решение по сцене.')
    row=deepcopy(row)
    if decision=='REVIEW':row['manual']=True
    else:require(row.get('view') is not None,'AQ02_VIEW','Сначала просмотрите отдельную сцену.')
    if decision=='EXCLUDE':
        require(reason in EXCLUDE_REASONS and (reason!='OTHER_JUSTIFIED_EXCLUSION' or nonempty(comment)),
                'AQ02_EXCLUSION','Укажите конкретную причину исключения.')
        require(not request_geometry_exclusion or reason not in TECHNICAL_REASONS or nonempty(geometry_reason),
                'AQ02_GEOMETRY_INTENT','Обоснуйте запрос изменения геометрии при техническом дефекте.')
    else:
        reason='VISUALLY_RETAINED' if decision=='INCLUDE' else 'MANUAL_REVIEW_PENDING';request_geometry_exclusion=False;geometry_reason=''
    row.update(decision=decision,reason=reason,comment=str(comment).strip(),author=actor.strip(),decided_at=now(),
               request_geometry_exclusion=bool(request_geometry_exclusion),geometry_reason=str(geometry_reason).strip())
    return row


def _validate_rows(root,q,scope,profile,rows,*,confirm=False,boundary=lambda:None,evidence_for=None):
    require(isinstance(rows,list) and [r.get('scene_id') for r in rows]==[r['scene_id'] for r in scope['roster']],
            'AQ02_ROSTER','Решения должны охватывать весь исходный список сцен.')
    by={r['scene_id']:r for r in q['rows']};unresolved=[]
    fields=set(initial_rows(q)[0])
    for row in rows:
        boundary();scene=row['scene_id'];fact=by[scene];required=fact['required'] or row.get('manual') is True
        require(set(row)==fields and row['evidence_id']==fact['evidence_id'] and type(row['manual']) is bool
                and (not fact['manual'] or row['manual']) and row['decision'] in DECISIONS
                and type(row['request_geometry_exclusion']) is bool and isinstance(row['geometry_reason'],str)
                and isinstance(row['comment'],str) and (row['request_geometry_exclusion'] or not row['geometry_reason']),'AQ02_DECISION','Некорректное решение или чужое доказательство сцены.')
        view=row['view']
        if view is not None:
            e=evidence_for(scene) if evidence_for is not None else scene_record(root,q,scope,profile,scene);_validate_view(row,q,e)
        decision=row['decision'];author=row['author'];reason=row['reason'];stamp=row['decided_at']
        require((author is None and stamp is None) or (nonempty(author) and _timestamp(stamp)),
                'AQ02_DECISION','Неверная авторская отметка решения.')
        if decision=='EXCLUDE':
            require(not fact['blocked'] and view is not None and nonempty(author) and author==view['actor']
                    and reason in EXCLUDE_REASONS and (reason!='OTHER_JUSTIFIED_EXCLUSION' or nonempty(row['comment']))
                    and datetime.fromisoformat(stamp)>=datetime.fromisoformat(view['viewed_at']),
                    'AQ02_EXCLUSION','Исключение требует индивидуального просмотра, автора и причины.')
            require(not row['request_geometry_exclusion'] or reason not in TECHNICAL_REASONS or nonempty(row['geometry_reason']),
                    'AQ02_GEOMETRY_INTENT','Обоснуйте запрос изменения геометрии при техническом дефекте.')
        else:
            require(not row['request_geometry_exclusion'] and not row['geometry_reason'],'AQ02_GEOMETRY_INTENT','Изменение геометрии запрашивается только для исключения.')
            if decision=='INCLUDE':
                require((reason=='NOT_REVIEWED_RETAINED' and author is None and view is None and not required and not fact['blocked']) or
                        (reason=='VISUALLY_RETAINED' and view is not None and author==view['actor']
                         and _timestamp(stamp) and datetime.fromisoformat(stamp)>=datetime.fromisoformat(view['viewed_at']) and not fact['blocked']),
                        'AQ02_DECISION','Оставление кандидата требует индивидуального просмотра.')
            else:
                require((reason is None and author is None and (required or fact['blocked'])) or
                        (reason=='MANUAL_REVIEW_PENDING' and row['manual'] and nonempty(author)),
                        'AQ02_DECISION','Неверный статус нерешённой сцены.')
        if fact['blocked'] or decision=='REVIEW' or (required and view is None):unresolved.append(scene)
    if confirm:
        require(not q['blocked'],'AQ02_BLOCKED','Восстановите повреждённые или отсутствующие входы перед подтверждением.')
        require(not unresolved,'AQ02_PENDING','Решите все обязательные и вручную добавленные сцены.')
    return unresolved


def membership(base,rows):
    R={r['scene_id'] for r in rows};B=set(base['included_scenes']);A={r['scene_id'] for r in rows if r['decision']=='EXCLUDE'}
    require(B<=R,'AQ02_ROSTER','Исходный состав не входит в список сцен.')
    return dict(baseline_included_scenes=sorted(B),baseline_excluded_scenes=sorted(R-B),
        anatomical_excluded_scenes=sorted(A),effective_included_scenes=sorted(B-A),effective_excluded_scenes=sorted((R-B)|A),
        geometry_requested_scenes=sorted(r['scene_id'] for r in rows if r['decision']=='EXCLUDE' and r['request_geometry_exclusion'] and r['scene_id'] in B))


def _pooled(records,selected):
    expected=[r for r in records if r['scene_id'] in selected]
    known=[r for r in expected if r['state'] in ('OBSERVED','VALID_EMPTY')]
    N=sum(r['N'] for r in known) if known or not expected else None
    V=math.fsum(r['V_um3'] for r in known) if known or not expected else None
    return dict(expected=len(expected),measured=len(known),missing=len(expected)-len(known),
        N=N,V_um3=V,rho_per_mm3=1e9*N/V if V is not None and V>0 and N is not None else None,
        state='EMPTY_SELECTION' if not expected else 'NOT_AVAILABLE' if not known else 'OBSERVED' if len(known)==len(expected) else 'PARTIAL',
        reason='EMPTY_SELECTED_COHORT' if not expected else 'NO_MEASURED_SUPPORT' if not known else 'INCOMPLETE_CHANNEL_COVERAGE' if len(known)!=len(expected) else None,
        known_scenes=[r['scene_id'] for r in known],missing_scenes=[dict(scene_id=r['scene_id'],reason=r['reason']) for r in expected if r['state'] not in ('OBSERVED','VALID_EMPTY')])


def preview_summary(q,base,accounting,rows):
    sets=membership(base,rows);B=set(sets['baseline_included_scenes']);keep=set(sets['effective_included_scenes'])
    data=[]
    for target in TARGETS:
        r=[r for r in accounting['rows'] if r['target']==target];before=_pooled(r,B);after=_pooled(r,keep)
        density_delta=after['rho_per_mm3']-before['rho_per_mm3'] if before['rho_per_mm3'] is not None and after['rho_per_mm3'] is not None else None
        data.append(dict(target=target,baseline=before,anatomical_selected=after,density_delta_per_mm3=density_delta,
                         paired_rule='SAME_DOMAIN_AND_COUNT; AVAILABLE_FIELD_INSTANCES; NOT_UNIQUE_CELLS'))
    by=defaultdict(set)
    metadata={r['scene_id']:(r.get('section'),r.get('side')) for r in accounting['rows'] if r['target']==q['target']}
    for s,(section,side) in metadata.items():by[section,side].add(s)
    sections=[]
    for (section,side),scenes in sorted(by.items(),key=lambda x:tuple(str(v) for v in x[0])):
        n=len(B&scenes);m=len(keep&scenes)
        sections.append(dict(section=section,side=side,expected=len(scenes),baseline=n,selected=m,
            fully_excluded=bool(section is not None and n and not m),grouping_known=section is not None))
    return sealed(dict(schema=SUMMARY,scenario='ANATOMICAL_SELECTED',queue_id=q['id'],accounting_id=accounting['id'],
        baseline_id=base['id'],domain=DOMAIN,count_rule=COUNT,biological_n=1,channels=data,sections=sections,
        **sets,candidate_scenes=len(q['candidates']),blocked_scenes=len(q['blocked']),
        unresolved_scenes=sum(r['decision']=='REVIEW' for r in rows),
        decision_scope='SCENE_SET_APPLIED_TO_ALL_CHANNELS',cluster_policy='NO_REFIT_NO_LEGACY_WRITE',scientific_qualification=False))


def _nav(value,q):
    nav=deepcopy(value or dict(filter='QUEUE',scene_id=q['rows'][0]['scene_id'],source_z=None,label_id=None,x=None,y=None))
    require(set(nav)=={'filter','scene_id','source_z','label_id','x','y'} and nav['filter'] in FILTERS and nav['scene_id'] in q['evidence_ids']
           and all(nav[k] is None or type(nav[k]) is int and nav[k]>=0 for k in ('source_z','label_id','x','y')),
           'AQ02_NAVIGATION','Неверная сохранённая позиция просмотра.')
    return nav


def _checked_nav(root,q,scope,profile,value):
    nav=_nav(value,q)
    if any(nav[k] is not None for k in ('source_z','label_id','x','y')):
        e=scene_record(root,q,scope,profile,nav['scene_id']);g=e['grid']
        require(g is not None and (nav['source_z'] is None or nav['source_z'] in g['context_source_z'])
            and (nav['x'] is None or nav['x']<g['shape_yx'][1]) and (nav['y'] is None or nav['y']<g['shape_yx'][0])
            and (nav['label_id'] is None or nav['label_id'] in {o['id'] for o in e['objects']}),
            'AQ02_NAVIGATION','Сохранённая позиция не относится к исходной сетке сцены.')
    return nav


def _parent_chain(root,d,q,base,accounting):
    parent=d.get('parent_selection_id');seen={d['draft_id']}
    while parent is not None:
        v=_get(Path(root)/'anatomical_qc/selections',parent,SELECTION)
        prev=verify_sealed(read(_path(root,v['target'],v['profile_id'],v['draft_id'])),DRAFT)
        require(prev['state']=='CONFIRMED' and prev['selection_id']==parent and v['draft_id']==prev['draft_id']
             and v['queue_id']==q['id'] and v['baseline_id']==base['id'] and v['accounting_id']==accounting['id']
             and v['draft_id'] not in seen and v['parent_selection_id']==prev['parent_selection_id']
             and v['rows']==prev['rows'],'AQ02_PARENT','Предыдущая редакция не относится к идентичной диагностике.')
        seen.add(v['draft_id']);parent=prev['parent_selection_id']


def _draft_header(q,base,accounting,parent):
    return dict(schema=DRAFT,draft_id=_draft_key(q,base,accounting,parent),queue_id=q['id'],scope_id=q['scope_id'],
        project_id=q['project_id'],plan_id=q['plan_id'],generation_id=q['generation_id'],target=q['target'],profile_id=q['profile_id'],
        roster_id=q['roster_id'],baseline_id=base['id'],accounting_id=accounting['id'],parent_selection_id=parent,
        automatic_exclusion=False,scientific_qualification=False,anatomical_qualification='ANATOMY_UNVERIFIED')


def _draft_bundle(root,d,*,fresh=False,boundary=lambda:None):
    verify_sealed(d,DRAFT);q,scope,profile=queue_context(root,d['queue_id'],fresh=fresh,boundary=boundary)
    base=validate_baseline(d['baseline'],q,scope,root=root,fresh=fresh)
    accounting=load_accounting(root,d['accounting_id'],q,scope,fresh=fresh,boundary=boundary,verify_geometry=fresh and d['state']=='CONFIRMED')
    require(all(d.get(k)==v for k,v in _draft_header(q,base,accounting,d['parent_selection_id']).items())
        and d['state'] in ('DRAFT','CONFIRMED') and _timestamp(d['updated_at']) and _timestamp(d['created_at'])
        and ((d['state']=='CONFIRMED')==sha(d.get('selection_id'))),'AQ02_DRAFT','Изменён закреплённый черновик.')
    _validate_rows(root,q,scope,profile,d['rows'],confirm=d['state']=='CONFIRMED',boundary=boundary);_checked_nav(root,q,scope,profile,d['navigation']);_parent_chain(root,d,q,base,accounting)
    return dict(draft=d,queue=q,scope=scope,profile=profile,accounting=accounting,
        summary=preview_summary(q,base,accounting,d['rows']),fresh=fresh)


def open_draft(root,target,profile_id,draft_id,*,fresh=True,boundary=lambda:None):
    path=_path(root,target,profile_id,draft_id);d=verify_sealed(read(path),DRAFT)
    require((d['target'],d['profile_id'],d['draft_id'])==(target,profile_id,draft_id),'AQ02_DRAFT','Чужая редакция черновика.')
    out=_draft_bundle(root,d,fresh=fresh,boundary=boundary)
    if d['selection_id']:
        out['selection']=_read_selection_bundle(root,d['selection_id'],out)
    return out


def prepare_review(root,profile,*,generation_id,variant,cohort_id,parent_selection_id=None,preview=False,
                   boundary=lambda:None,progress=lambda **kw:None):
    """Prepare the immutable evidence and all-channel accounting; never exclude."""
    root=Path(root).resolve();budget=A.plan(root)['resources'];started=time.monotonic();last_check=0.;original_boundary=boundary
    def guarded_boundary():
        nonlocal last_check
        original_boundary();at=time.monotonic()
        require(at-started<float(budget['wall_seconds']),'AQ02_BUDGET','Истёк лимит диагностики; завершённые поля сохранены.')
        if at-last_check<1.:return
        last_check=at;use=A.process_resources();allowed=int(budget['RAM_MiB']*1024**2)
        require((use.get('RSS_bytes') or 0)<=allowed and (use.get('swap_bytes') or 0)<=int(budget.get('swap_MiB',0)*1024**2),
                'AQ02_BUDGET','Диагностика достигла лимита RAM или swap; завершённые поля сохранены.')
        size=sum(p.stat().st_size for p in (root/'anatomical_qc').rglob('*') if p.is_file())
        require(size<=int(budget['disk_MiB']*1024**2) and shutil.disk_usage(root).free>=64*1024**2,
                'AQ02_BUDGET','Недостаточно места для диагностики; завершённые поля сохранены.')
    boundary=guarded_boundary;boundary();q=prepare_queue(root,profile,generation_id=generation_id,variant=variant,boundary=boundary,progress=progress)
    accounting=prepare_accounting(root,q['id'],boundary=boundary,progress=progress)
    with _lock(root) as folder:
        q,scope,profile=queue_context(root,q['id'],fresh=True,boundary=boundary);base=capture_baseline(root,q,scope,cohort_id)
        rows=initial_rows(q)
        bundle=dict(queue=q,scope=scope,profile=profile,accounting=accounting,baseline=base,summary=preview_summary(q,base,accounting,rows),fresh=True)
        if preview:return dict(bundle,draft=None)
        if parent_selection_id:
            parent=read_selection(root,parent_selection_id,fresh=True,boundary=boundary)
            require(parent['queue_id']==q['id'] and parent['baseline_id']==base['id'] and parent['accounting_id']==accounting['id'],
                'AQ02_PARENT','Предыдущая редакция относится к другим доказательствам или исходному составу.')
            rows=deepcopy(parent['rows'])
        header=_draft_header(q,base,accounting,parent_selection_id);path=_path(root,q['target'],profile['id'],header['draft_id'])
        if path.exists():return open_draft(root,q['target'],profile['id'],header['draft_id'],fresh=True,boundary=boundary)
        at=now();d=sealed(dict(header,baseline=base,rows=rows,navigation=_nav(None,q),state='DRAFT',selection_id=None,
                                created_at=at,updated_at=at,previous_revision=None))
        _draft_bundle(root,d,fresh=True,boundary=boundary);atomic_json(path,d)
        return dict(bundle,draft=d,summary=preview_summary(q,base,accounting,rows))


def _selection(q,scope,profile,d,accounting,actor,confirmed_at,empty_confirmed):
    sets=membership(d['baseline'],d['rows']);summary=preview_summary(q,d['baseline'],accounting,d['rows'])
    require(bool(sets['effective_included_scenes']) or empty_confirmed is True,'AQ02_EMPTY','Подтвердите полностью пустую выборку отдельно.')
    engineering=actor.startswith('AUTOMATED_') or any((r.get('author') or '').startswith('AUTOMATED_') or ((r.get('view') or {}).get('actor') or '').startswith('AUTOMATED_') for r in d['rows'])
    return sealed(dict(schema=SELECTION,draft_id=d['draft_id'],project_id=q['project_id'],plan_id=q['plan_id'],generation_id=q['generation_id'],
        target=q['target'],profile_id=q['profile_id'],scope_id=q['scope_id'],queue_id=q['id'],roster_id=q['roster_id'],
        baseline_id=d['baseline_id'],baseline=deepcopy(d['baseline']),accounting_id=accounting['id'],
        parent_selection_id=d['parent_selection_id'],rows=deepcopy(d['rows']),evidence_ids=deepcopy(q['evidence_ids']),
        **sets,summary=summary,actor=actor,confirmed_at=confirmed_at,valid_empty=not sets['effective_included_scenes'],
        empty_confirmed=bool(empty_confirmed),approval_state='AUTOMATED_ENGINEERING_REVIEW' if engineering else 'OPERATOR_CONFIRMED',
        owner_acceptance=not engineering,decision_scope='SCENE_SET_APPLIED_TO_ALL_CHANNELS',
        anatomy='ANATOMY_UNVERIFIED',automatic_exclusion=False,scientific_qualification=False))


def save_draft(root,draft,rows,navigation,*,actor=None,confirm=False,empty_confirmed=False,boundary=lambda:None):
    """CAS save/confirm. Publish all immutable dependencies before the commit marker."""
    root=Path(root).resolve();verify_sealed(draft,DRAFT)
    with _lock(root) as folder:
        path=_path(root,draft['target'],draft['profile_id'],draft['draft_id']);old=verify_sealed(read(path),DRAFT)
        require(old==draft and old['state']=='DRAFT','AQ02_CONFLICT','Черновик изменён другим редактором или уже подтверждён.')
        b=_draft_bundle(root,old,fresh=True,boundary=boundary);q,scope,profile,accounting=(b[k] for k in ('queue','scope','profile','accounting'))
        rows=sorted(deepcopy(list(rows)),key=lambda r:r['scene_id']);_validate_rows(root,q,scope,profile,rows,confirm=confirm,boundary=boundary)
        require(all(not prev['manual'] or current['manual'] for prev,current in zip(old['rows'],rows,strict=True)),
                'AQ02_DECISION','Ручная отметка требует явного решения; её нельзя снять вместо просмотра.')
        header={k:v for k,v in old.items() if k not in ('id','rows','navigation','state','selection_id','updated_at','previous_revision')}
        at=now();d=sealed(dict(header,rows=rows,navigation=_checked_nav(root,q,scope,profile,navigation),state='DRAFT',selection_id=None,updated_at=at,previous_revision=old['id']))
        if confirm:
            require(nonempty(actor),'AQ02_DECISION','Укажите автора подтверждения.')
            # Verify peer geometry numerically as well as byte provenance before
            # publishing an overlay; no legacy cohort or report is mutated.
            accounting=load_accounting(root,old['accounting_id'],q,scope,fresh=True,boundary=boundary,verify_geometry=True)
            selection=_selection(q,scope,profile,d,accounting,actor.strip(),at,empty_confirmed)
            _put(folder/'selections',selection,SELECTION)
            d=sealed(dict(d,state='CONFIRMED',selection_id=selection['id']))
        boundary();queue_context(root,q['id'],fresh=True,boundary=boundary);validate_baseline(old['baseline'],q,scope,root=root,fresh=True)
        load_accounting(root,old['accounting_id'],q,scope,fresh=True,boundary=boundary)
        # The draft is the final commit marker. Orphan selection files after an
        # interruption are never visible as accepted selections.
        require(read(path)==old,'AQ02_CONFLICT','Черновик изменён другим редактором или уже подтверждён.')
        atomic_json(path,d)
        b=dict(b,draft=d,summary=preview_summary(q,d['baseline'],accounting,rows))
        if confirm:b['selection']=selection
        return b


def _read_selection_bundle(root,id_,b):
    value=_get(Path(root)/'anatomical_qc/selections',id_,SELECTION);d=b['draft'];q=b['queue']
    require(d['state']=='CONFIRMED' and d['selection_id']==id_ and value['draft_id']==d['draft_id'] and _timestamp(value.get('confirmed_at'))
        and value['confirmed_at']==d['updated_at'] and nonempty(value.get('actor')),'AQ02_SELECTION','Редакция не имеет завершённого подтверждения.')
    expected=_selection(q,b['scope'],b['profile'],d,b['accounting'],value['actor'],value['confirmed_at'],value['empty_confirmed'])
    require(value==expected,'AQ02_SELECTION','Изменены решения, состав или численная сводка редакции.')
    return value


def read_selection(root,id_,*,fresh=False,boundary=lambda:None):
    """Reader for AQ03; historical access does not confer a current export gate."""
    value=_get(Path(root)/'anatomical_qc/selections',id_,SELECTION)
    b=open_draft(root,value['target'],value['profile_id'],value['draft_id'],fresh=fresh,boundary=boundary)
    require(b.get('selection')==value,'AQ02_SELECTION','Редакция не имеет завершённого подтверждения.')
    return value
