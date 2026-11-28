"""Attach an operator-confirmed revision without reopening the photon measurements."""
from .analysis_contracts import SCHEMAS, require, verify_sealed
from .core import identity


def replace_cohort(groups, animal, document):
    value=verify_sealed(document,SCHEMAS['cohort'])
    group=groups[animal]
    if group['cohort_id']==value['id']:
        return groups
    evidence=value.get('scene_review') or {}
    expected=group['all']
    rows=value.get('scene_rows') or []
    by_scene={r['scene_id']:r for r in rows}
    require(value.get('supersedes')==group['cohort_id'] and value.get('kind')=='QC_SELECTED'
            and value.get('owner_acceptance') is True and value.get('review_kind')=='OPERATOR_SCENE_REVIEW'
            and value.get('decision_scope')=='TH_SCENE_SET_APPLIED_TO_ALL_CHANNELS'
            and value.get('priority_target')=='488_soma' and value.get('plan_id')
            and value['plan_id']==(group.get('plan_id') or group['evidence'].get('plan_id'))
            and value['plan_id']==evidence.get('plan_id') and evidence.get('actor') and evidence.get('confirmed_at')
            and expected==sorted(by_scene) and len(rows)==len(expected)
            and identity(expected)==evidence.get('roster_sha256')
            and identity([by_scene[s]['evidence_id'] for s in expected])==evidence.get('evidence_sha256'),
            'ARTICLE_COHORT_BINDING')
    require(all(r['decision'] in ('INCLUDE','EXCLUDE') and r['included']==(r['decision']=='INCLUDE') and
                (r['included'] or r['reviewed'] is True and r['reason']) for r in rows),'ARTICLE_COHORT_DECISION')
    selected=sorted(r['scene_id'] for r in rows if r['included'])
    require(selected==sorted(value['included_scenes']) and (selected or evidence.get('valid_empty') is True),
            'ARTICLE_COHORT_DECISION')
    return {**groups,animal:dict(group,selected=selected,evidence=evidence,cohort_id=value['id'])}
