"""Immutable inclusion decisions and scene cohorts. Display filters do not write."""
from pathlib import Path
from datetime import datetime,timezone
from .analysis_contracts import *

def create_cohort(run_ref,decisions=None,*,kind='QC_SELECTED',supersedes=None,guarded=False,author='OWNER_GUI',rule=None,scene_review=None):
    from .analysis_plan_cache import verified_summary
    root=Path(run_ref);plan=verified_summary(root/'plan.json');scenes=sorted({u['scene_id'] for u in plan['units']})
    require(kind in ('ALL_EXPECTED','QC_SELECTED','GUARDED_OBJECTS','PAIRED_CONTRAST'),'ANALYSIS_COHORT','Неизвестная выборка.')
    old=None
    if supersedes:old=read_cohort(root,supersedes);require(old['run_id']==plan['run_id'])
    decisions={} if decisions is None else decisions;require(set(decisions)<=set(scenes),'ANALYSIS_COHORT','Решение относится к чужой сцене.')
    rows=[]
    for scene in scenes:
        d=decisions.get(scene,dict(decision='INCLUDE' if kind=='ALL_EXPECTED' else 'REVIEW',reason='ALL_EXPECTED' if kind=='ALL_EXPECTED' else 'NO_FINAL_INCLUSION_DECISION'))
        require(d['decision'] in ('INCLUDE','EXCLUDE','REVIEW') and d.get('reason'),'ANALYSIS_COHORT','Нужны решение и причина.')
        rows.append(dict(scene_id=scene,decision=d['decision'],reason=d['reason'],flags=d.get('flags',[]),evidence=d.get('evidence',[]),author=d.get('author',author),included=d['decision']!='EXCLUDE',reviewed=bool(d.get('reviewed',False)),reviewed_at=d.get('reviewed_at'),comment=d.get('comment',''),priority_target='488_soma'))
        if scene_review:
            rows[-1]['evidence_id']=d['evidence_id']
            if scene_review.get('queue_id'):
                rows[-1].update(triage=d['triage'],manual=d['manual'])
                for field in ('decision_origin','viewed_at'):
                    if field in d:rows[-1][field]=d[field]
    baseline=(old.get('baseline_cohort_id') or old['id']) if old else None
    value=sealed(dict(schema=SCHEMAS['cohort'],run_id=plan['run_id'],plan_id=plan['id'],kind=kind,guarded=bool(guarded or kind=='GUARDED_OBJECTS'),scene_rows=rows,included_scenes=[r['scene_id'] for r in rows if r['included']],review_scenes=[r['scene_id'] for r in rows if r['decision']=='REVIEW'],decision_scope='TH_SCENE_SET_APPLIED_TO_ALL_CHANNELS',rule=rule or 'ONLY_EXPLICIT_EXCLUDE_REMOVES_SCENE',supersedes=supersedes,source_cohort='ALL_EXPECTED',scientific_qualification=False,priority_target='488_soma',created_at=datetime.now(timezone.utc).isoformat(),baseline_cohort_id=baseline,cluster_policy='FIT_OR_DECLARED_REFERENCE' if kind=='ALL_EXPECTED' else 'REUSE_FROZEN_REFERENCE_ONLY'))
    if scene_review:
        engineering = scene_review['actor'].startswith('AUTOMATED_') or any(r['author'].startswith('AUTOMATED_') for r in rows)
        value=sealed({**value,'scene_review':scene_review,'review_kind':'AUTOMATED_ENGINEERING_REVIEW' if engineering else 'OPERATOR_SCENE_REVIEW','owner_acceptance':not engineering})
    elif any(str(r.get('author') or '').startswith('AUTOMATED_OWN_VNC') for r in rows):
        value=sealed({**value,'review_kind':'AUTOMATED_ENGINEERING_REVIEW','owner_acceptance':False})
    p=root/'cohorts'/(value['id']+'.json')
    if p.exists():require(read(p)==value,'ANALYSIS_COHORT_CHANGED','Изменена прежняя выборка.')
    else:atomic_json(p,value)
    return value

def read_cohort(root,ref):
    p=Path(ref);p=p if p.is_absolute() else Path(root)/'cohorts'/(str(ref)+('.json' if not str(ref).endswith('.json') else ''))
    from .analysis_plan_cache import verified_identity
    value=verify_sealed(read(p),SCHEMAS['cohort']);plan_id=verified_identity(Path(root)/'plan.json');require(value['plan_id']==plan_id and value['run_id']==Path(root).name,'ANALYSIS_COHORT_CHANGED','Выборка из другого запуска.');return value
