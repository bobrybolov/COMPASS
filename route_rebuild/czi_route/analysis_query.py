"""One exact materialized query for GUI rows, charts and current-view export."""
import csv,io,json
from pathlib import Path
from .analysis_contracts import *
from .analysis import read_run,read_unit
from .analysis_cohorts import read_cohort
from .analysis_metrics import summarize

VIEWS=('OVERVIEW','SCENES_QC','OBJECTS','COUNT_TISSUE','SHAPE_SIGNAL','CLUSTERS','PROCESSING_EFFECTS','THICKNESS_40')

def query_analysis(run_ref,cohort_ref=None,view_spec=None,*,boundary=lambda:None):
    boundary();root=Path(run_ref);p,ledger,state=read_run(root);boundary();spec={**dict(view='OVERVIEW',offset=0,limit=100,query='',target=None),**(view_spec or {})};require(spec['view'] in VIEWS and 0<=spec['offset'] and 1<=spec['limit']<=10000,'ANALYSIS_QUERY','Недопустимая страница.')
    cohort=read_cohort(root,cohort_ref or read(root/'active-cohort.json')['cohort_id']);scenes=set(cohort['included_scenes']);results={};rows=[]
    for u in p['units']:
        boundary()
        if ledger['units'][u['key']]['state']=='DONE':results[u['key']]=read_unit(root,u)
    summary=summarize(p,results,cohort,root=root,boundary=boundary);view=spec['view']
    def freshness():
        # The worker is already checking originals. A display request must not
        # compete with it by hashing all native acquisitions before the first
        # committed measurement. This is explicitly NOT a freshness PASS.
        if state['state']=='RUNNING' and not results:return dict(state='NOT_RUN',reason='ACTIVE_FIRST_UNIT; SOURCE_VERIFICATION_BELONGS_TO_WORKER',rows=[])
        return snapshot_freshness(p,boundary=boundary)
    if view in ('OVERVIEW','COUNT_TISSUE'):
        for channel in summary['channels']:rows.extend(channel['metrics'])
        rows.extend(summary['ratios'])
    elif view=='SCENES_QC':
        decisions={r['scene_id']:r for r in cohort['scene_rows']}
        for u in p['units']:
            r=results.get(u['key']);rows.append(dict(row_key=u['key'],scene_id=u['scene_id'],target=u['target'],variant=u['variant'],state=ledger['units'][u['key']]['state'],reason=ledger['units'][u['key']]['reason'],QC=(r or {}).get('QC',{}),N_intersect=(r or {}).get('geometry',{}).get('N_intersect'),V_full_um3=(r or {}).get('geometry',{}).get('V_full_um3'),decision=decisions[u['scene_id']],source_unit_key=u['key']))
    elif view in ('OBJECTS','SHAPE_SIGNAL'):
        total=filtered=0;shown=[];q=spec['query'].casefold()
        for u in p['units']:
            if u['key'] not in results or u['scene_id'] not in scenes:continue
            if not q and not cohort['guarded']:
                m=results[u['key']]['objects'];total+=m['rows']
                if spec['target'] is None or u['target']==spec['target']:
                    remaining=spec['limit']-len(shown);local_offset=max(0,spec['offset']-filtered)
                    if remaining>0 and local_offset<m['rows']:shown.extend(iter_rows(root/'units'/u['key'],m,offset=local_offset,limit=remaining))
                    filtered+=m['rows']
                continue
            for r in iter_rows(root/'units'/u['key'],results[u['key']]['objects']):
                if cohort['guarded'] and r['guard']['eligible'] is not True:continue
                total+=1
                if (spec['target'] is None or r['target']==spec['target']) and (not q or q in canonical(r).decode().casefold()):
                    if spec['offset']<=filtered<spec['offset']+spec['limit']:shown.append(r)
                    filtered+=1
        return sealed(dict(schema='compass.analysis-query/1',run_id=p['run_id'],plan_id=p['id'],cohort_id=cohort['id'],view_spec=spec,total_rows=total,filtered_rows=filtered,shown_rows=len(shown),rows=shown,summary=summary,source_state=state['state'],freshness=freshness(),coverage=dict(expected_units=len(p['units']),completed_units=len(results),unknown_object_count_units=len(p['units'])-len(results)),filter_changes_cohort=False,cohort=cohort,scientific_qualification=False))
    elif view=='CLUSTERS':
        file=root/'clusters.json'
        if file.exists():
            saved=verify_sealed(read(file));rows=saved.get('rows',[])
            if saved.get('cohort_id')!=cohort['id']:rows=[dict(target=t,mode=mode,state='NOT_RUN',reason='RECALCULATE_SELECTED_COHORT',model_id=None) for t in sorted({u['target'] for u in p['units']}) for mode in ('MORPHOLOGY','MORPHOLOGY_FLUORESCENCE')]
    elif view=='PROCESSING_EFFECTS':
        file=root/'upstream.json'
        from .analysis_contrasts import upstream_summary
        data=upstream_summary(p,results,cohort);rows=[dict(section=k,value=v) for k,v in data.items() if k!='id']
    elif view=='THICKNESS_40':
        from .analysis_extrapolation import project_rows
        rows=project_rows(p,results,cohort)
    all_count=len(rows);q=spec['query'].casefold();filtered=[r for r in rows if (spec['target'] is None or r.get('target')==spec['target']) and (not q or q in canonical(r).decode().casefold())];selected=filtered[spec['offset']:spec['offset']+spec['limit']]
    # Numeric summaries always use the full cohort; a visible row filter is not a new cohort.
    return sealed(dict(schema='compass.analysis-query/1',run_id=p['run_id'],plan_id=p['id'],cohort_id=cohort['id'],view_spec=spec,total_rows=all_count,filtered_rows=len(filtered),shown_rows=len(selected),rows=selected,summary=summary,source_state=state['state'],freshness=freshness(),coverage=dict(expected_units=len(p['units']),completed_units=len(results),unknown_object_count_units=len(p['units'])-len(results)),filter_changes_cohort=False,cohort=cohort,scientific_qualification=False))

def export_view(query,destination):
    verify_sealed(query,'compass.analysis-query/1');folder=Path(destination);folder.mkdir(parents=True,exist_ok=False);atomic_json(folder/'selection.json',query)
    keys=sorted({k for r in query['rows'] for k in r});stream=io.StringIO();writer=csv.DictWriter(stream,keys,lineterminator='\n');writer.writeheader()
    for row in query['rows']:writer.writerow({k:canonical(v).decode() if isinstance(v,(dict,list)) else v for k,v in row.items()})
    atomic_bytes(folder/'shown-rows.csv',stream.getvalue().encode());commit(folder,['selection.json','shown-rows.csv'],binding=query['id'],kind='VIEW_EXPORT');return folder
