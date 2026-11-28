"""Cheap D06 readiness index. No arrays; freshness is never a scientific PASS."""
from pathlib import Path
from .analysis_contracts import read, verify_sealed
from . import experiment_comparison as E, project_analysis_handoff as H


def _if_available(root,ref,schema):
    try:
        return E.load(root,ref,schema)
    except FileNotFoundError:
        return None


def _missing(ref):
    return dict(state='WAIT_INPUT',expected=None,received=None,verified=None,numeric=None,
                freshness='UNKNOWN',reasons=['ANALYSIS_RECORD_UNAVAILABLE'],
                evidence=[dict(id=ref['id'],file=ref['file'])],action='OPEN_PROJECT_ANALYSIS')


def stamps(comparison,root):
    result=[]
    if not root:return result
    if (Path(root)/'PORTABLE.json').exists():return result
    base=E.root_path(root)
    for refs in (comparison or {}).get('analysis_offers',{}).values():
        if refs:
            ref=refs[-1]
            path=base/ref['file']
            if path.parent==base/'analysis-offers' and not path.is_symlink():
                try:
                    st=path.stat()
                    result.append((ref['id'],st.st_size,st.st_mtime_ns))
                except FileNotFoundError:
                    result.append((ref['id'],None,None))
    for refs in (comparison or {}).get('analysis_workspaces',{}).values():
        for ref in refs:
            value=_if_available(root,ref,H.WORKSPACE)
            if value is None:
                result.append((ref['id'],None,None))
                continue
            for name in ('scene-review.json','run.json','ledger.json'):
                path=Path(value['analysis_root'])/name
                try:s=path.stat();result.append((str(path),s.st_size,s.st_mtime_ns))
                except OSError:result.append((str(path),None,None))
    return result


def capabilities(root,pid,comparison):
    out={}
    if not root:return out
    if (Path(root)/'PORTABLE.json').exists():return out
    refs=(comparison or {}).get('analysis_workspaces',{}).get(pid,[])
    if refs:
        value=_if_available(root,refs[-1],H.WORKSPACE)
        if value is None:
            out['QC']=_missing(refs[-1])
        else:
            path=Path(value['analysis_root'])/'scene-review.json'
        if value is not None and path.is_file():
            review=verify_sealed(read(path),'compass.analysis-scene-review/1')
            queue=review.get('queue') or {};confirmed=review['state']=='QC_REVIEW_CONFIRMED'
            out['QC']=dict(state='PARTIAL' if confirmed else 'WAIT_INPUT',expected=len(queue.get('roster',[])),
                received=len(queue.get('roster',[])),verified=None,
                freshness='SAVED_REVIEW_RECHECKED_AT_MAIN_ANALYSIS',
                reasons=['QC_EVIDENCE_RECHECK_AT_ANALYSIS'] if confirmed else ['QC_REVIEW_REQUIRED'],
                evidence=[dict(source_generation=value['source_generation'],cohort_id=review.get('confirmed_cohort_id'),
                               required=len(queue.get('required',[])),blocked=queue.get('blocked',[]),state=review['state'])],
                action='OPEN_PROJECT_ANALYSIS')
    offers=(comparison or {}).get('analysis_offers',{}).get(pid,[])
    if offers:
        value=_if_available(root,offers[-1],H.SCHEMA)
        if value is None:
            out['NUMERIC']=_missing(offers[-1])
            return out
        n=value['coverage']['expected_scenes']
        out['NUMERIC']=dict(state='PARTIAL',expected=n,received=n,verified=None,numeric=None,
            freshness='REGISTERED_NUMERIC_COMMIT; VERIFY_ON_BIND',reasons=['SEE_PER_FAMILY_NUMERIC_STATES'],
            evidence=[dict(offer_id=value['id'],generation=value['generation'],coverage=value['coverage'])],action='OPEN_PROJECT_ANALYSIS')
    return out
