"""Read-only paired comparison of explicit saved Analysis versions/cohorts."""
from pathlib import Path
from .analysis_contracts import *
from .analysis_cohorts import read_cohort
from .analysis_metrics import summarize


def options(root):
    from .analysis import read_run
    p,_,_=read_run(root)
    return dict(groups=sorted({u['analysis_group'] for u in p['units']}),cohorts=[read_cohort(root,f) for f in sorted((Path(root)/'cohorts').glob('*.json'))])


def compare(first,second,*,first_cohort=None,second_cohort=None,first_group=None,second_group=None):
    from .analysis import read_run,read_unit
    snapshots=[]
    for root,cohort_ref,group in [(first,first_cohort,first_group),(second,second_cohort,second_group)]:
        root=Path(root);p,l,s=read_run(root);c=read_cohort(root,cohort_ref or read(root/'active-cohort.json')['cohort_id']);groups=sorted({u['analysis_group'] for u in p['units']});require(group in groups,'ANALYSIS_COMPARE_GROUP','Выберите конкретный вариант для каждой стороны.')
        results={u['key']:read_unit(root,u) for u in p['units'] if u['analysis_group']==group and l['units'][u['key']]['state']=='DONE'}
        summary=summarize({**p,'units':[u for u in p['units'] if u['analysis_group']==group]},results,c,root=root)
        snapshots.append((p,c,group,results,summary))
    A,B=snapshots;require(A[0]['project_id']==B[0]['project_id'],'ANALYSIS_PROJECT_MISMATCH','Сравнение версий одного biological n требует один source project UUID.')
    def index(snapshot):
        p,c,g,r,_=snapshot;out={}
        for u in p['units']:
            if u['analysis_group']!=g:continue
            key=(u['scene_id'],u['target']);require(key not in out,'ANALYSIS_COMPARE_AMBIGUOUS','Повтор scene×channel в выбранном варианте.');out[key]=(u,r.get(u['key']),u['scene_id'] in c['included_scenes'])
        return out
    ia,ib=index(A),index(B);rows=[];factor_names=('model_sha256','profile_sha256','prepared_input_sha256','mode','route','runtime');changed=set()
    for scene,target in sorted(set(ia)|set(ib)):
        a,ra,keepa=ia.get((scene,target),(None,None,False));b,rb,keepb=ib.get((scene,target),(None,None,False));why=None
        if not keepa or not keepb:why='OUTSIDE_PAIRED_COHORT'
        elif not a or not b or ra is None or rb is None:why='PAIRED_MASK_NOT_RECEIVED'
        elif a['grid']!=b['grid']:why='REGISTERED_SHARED_GRID_REQUIRED'
        if a and b:changed.update(k for k in factor_names if a.get(k)!=b.get(k))
        ma={m['metric_id']:m for m in (ra or {}).get('metrics',[])};mb={m['metric_id']:m for m in (rb or {}).get('metrics',[])}
        if not ma and not mb:ma={'MASK':dict(value=None,unit='objects',reason='MASK_NOT_RECEIVED',domain_id=None)}
        for metric_id in sorted(set(ma)|set(mb)):
            x,y=ma.get(metric_id),mb.get(metric_id);reason=why
            if not reason and (not x or not y or x['value'] is None or y['value'] is None):reason=(x or {}).get('reason') or (y or {}).get('reason') or 'PAIRED_NUMERIC_ENDPOINT_UNAVAILABLE'
            if not reason and x['unit']!=y['unit']:reason='METRIC_UNITS_DIFFER'
            if not reason:
                def domain(r,m):
                    return next((dict(frame=d['frame'],tissue=d.get('tissue_profile_id'),guard=d.get('guard_reference_id'),count_supported=d.get('count_supported')) for d in r['domains'].values() if d['id']==m['domain_id']),m['domain_id'])
                if domain(ra,x)!=domain(rb,y):reason='PAIRED_PHYSICAL_DOMAIN_DIFFERS'
            if not reason and 'ADU' in x['unit']:
                fa=(a.get('native') or {}).get('acquisition_family') or A[0]['profiles'].get('acquisition_family');fb=(b.get('native') or {}).get('acquisition_family') or B[0]['profiles'].get('acquisition_family')
                if not fa or fa!=fb:reason='ACQUISITION_COMPARABILITY_UNKNOWN'
            delta=y['value']-x['value'] if not reason else None
            rows.append(dict(scene_id=scene,target=target,metric_id=metric_id,unit=(x or y)['unit'],A=(x or {}).get('value'),B=(y or {}).get('value'),delta_B_minus_A=delta,state='OBSERVED' if delta is not None else 'MISSING',reason=reason,A_unit_key=(a or {}).get('key'),B_unit_key=(b or {}).get('key'),A_domain_id=(x or {}).get('domain_id'),B_domain_id=(y or {}).get('domain_id'),A_selected=keepa,B_selected=keepb))
    return sealed(dict(schema='compass.analysis-query/1',run_id=A[0]['run_id'],plan_id=A[0]['id'],cohort_id=A[1]['id'],view_spec=dict(view='COMPARE',A_group=A[2],B_group=B[2]),total_rows=len(rows),filtered_rows=len(rows),shown_rows=len(rows),rows=rows,comparison=dict(A=dict(run_id=A[0]['run_id'],plan_id=A[0]['id'],cohort_id=A[1]['id'],group=A[2]),B=dict(run_id=B[0]['run_id'],plan_id=B[0]['id'],cohort_id=B[1]['id'],group=B[2]),scope='DESCRIPTIVE_WHOLE_ANALYSIS_COMPARISON_NOT_CAUSAL_OR_MODEL_SELECTION',changed_factors=sorted(changed),paired_scene_ids=sorted(set(A[1]['included_scenes'])&set(B[1]['included_scenes'])),biological_n=1),summaries=dict(A=A[4],B=B[4]),filter_changes_cohort=False,scientific_qualification=False))
