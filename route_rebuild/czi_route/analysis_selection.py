"""Resolve a plotted point against frozen traces, never a path supplied by HTML."""
from .analysis_contracts import *


def resolve(report,selection,root=None):
    require(isinstance(selection,dict),'ANALYSIS_SELECTION','Нужен адрес точки.')
    charts=report['charts']+report.get('extra_charts',[]);chart=next((c for c in charts if c['id']==selection.get('chart')),None);require(chart,'ANALYSIS_SELECTION','Неизвестный график.')
    index=selection.get('trace');point=selection.get('point');require(type(index) is int and 0<=index<len(chart['traces']),'ANALYSIS_SELECTION','Неизвестная серия.')
    trace=chart['traces'][index];custom=trace.get('customdata');cd=None
    if trace['type']=='heatmap':
        require(isinstance(point,list) and len(point)==2 and all(type(i) is int and i>=0 for i in point),'ANALYSIS_SELECTION','Неверная ячейка.')
        y,x=point;require(y<len(trace['z']) and x<len(trace['z'][y]),'ANALYSIS_SELECTION','Ячейка вне графика.')
        if custom is not None:cd=custom[y][x]
    else:
        require(type(point) is int and 0<=point<len(trace.get('x',[])),'ANALYSIS_SELECTION','Точка вне графика.')
        if custom is not None:cd=custom[point]
    source=chart['table']
    if chart.get('table_ref'):
        require(root is not None,'ANALYSIS_SELECTION','Нужен корень переносимого отчёта.')
        source=list(iter_rows(Path(root)/'tables',chart['table_ref']))
        require(identity(source)==chart['source_hash'],'ANALYSIS_SELECTION','Изменены строки источника.')
    rows=[];reason=None
    if isinstance(cd,dict) and ('row' in cd or 'rows' in cd):
        indices=cd.get('rows',[cd.get('row')]);require(all(type(i) is int and 0<=i<len(source) for i in indices),'ANALYSIS_SELECTION','Изменён адрес source row.');rows=[source[i] for i in indices]
    elif isinstance(cd,dict) and cd.get('unit_key'):
        rows=[r for r in source if r.get('source_unit_key')==cd['unit_key']];rows=rows or [dict(source_unit_key=cd['unit_key'],domain=cd.get('domain'),source_z=cd.get('source_z'),source_table=chart['specification']['source_table'])]
    elif isinstance(cd,str):
        names=('object_key','neun_object_key','source_unit_key','unit_key','metric_id');rows=[r for r in source if cd in [r.get(k) for k in names]]
    if not rows:
        if trace.get('name') in ('y=x','ER=1'):reason='REFERENCE_LINE_HAS_NO_OBSERVED_OBJECTS'
        else:rows=source;reason='AGGREGATE_SOURCE_SET; FULL_NUMERICAL_TABLES_REMAIN_AUTHORITATIVE'
    return sealed(dict(schema='compass.analysis-query/1',run_id=report['run_id'],plan_id=report['plan_id'],cohort_id=report['cohort']['id'],report_id=report['id'],view_spec=dict(view='PLOT_SELECTION',chart=chart['id'],trace=index,point=point,customdata=cd),total_rows=len(rows),filtered_rows=len(rows),shown_rows=len(rows),rows=rows,coverage=report['coverage'],filter_changes_cohort=False,selection_reason=reason,source_hash=chart['source_hash'],source_specification=chart['specification'],scientific_qualification=False))
