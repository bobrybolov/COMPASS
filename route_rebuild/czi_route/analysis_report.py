"""Immutable additive Analysis snapshot, exact sharded tables and offline HTML."""
from __future__ import annotations
import csv,html,io,json,math,shutil,uuid,zipfile
from pathlib import Path
import numpy as np
import copy
from .analysis_contracts import *
from .analysis_cohorts import read_cohort
from .analysis_metrics import summarize
from .analysis_contrasts import upstream_summary

CHAPTERS=['Паспорт и основные результаты','Z окно','Дообучение и точность','Связывание по Z','QC и решения по сценам','Guard и физическая область','Количество и нормализация','Морфология','Флуоресценция','Кластеры','Межканальный и пространственный профиль','Толщина 40 мкм','Устойчивость результата','Источники и приложения']
ANA=[('Кандидаты сборки',4,'method_selection','candidate','AP50/AP75','TRAIN scene×channel×candidate'),('BASE/FT × Gref/G*',4,'factorial','weights/assembly','endpoint','paired scene×channel'),('Взаимодействие факторов',4,'factorial','BASE/FT','endpoint','paired scene×channel'),('Связи по Z',4,'assembly','chain length','ECDF','object/link'),('Отбор сцен',5,'cohorts','cohort','N/V/rho','scene'),('Guard и границы',6,'guard','class','objects/um3','object/domain'),('Отношения каналов',7,'ratios','channel pair','ratio','same-domain project'),('Разложение сигнала',9,'signal','factor','ADU','one C and T'),('PCA',10,'clusters','PC1','PC2','object'),('Профили кластеров',10,'clusters','feature','reference scale','cluster'),('Состав и плотность',10,'clusters','scene','fraction / objects/mm3','scene/cluster'),('BIC и устойчивость',10,'clusters','K/seed/group','BIC / agreement','fit'),('TH внутри NeuN',11,'cross','NeuN volume','TH ADU','NeuN soma'),('Сома и ядро',11,'cross','soma volume','nucleus volume','unambiguous complete pair'),('Пространственный профиль',11,'spatial','XYZ / source Z','N/V/signal','physical support'),('Observed и 40 мкм',12,'extrapolation','domain','N/V/J','observed/target'),('Сценарии 40 мкм',12,'extrapolation','gradient','estimated endpoint','scenario'),('Устойчивость итогов',13,'contrasts','contrast','paired difference','paired scene')]


def chart_specs():
    return [dict(id='ANA'+format(i+1,'02d'),title_ru=x[0],chapter=x[1],binding=x[2],axes=dict(x=x[3],y=x[4]),source_table=x[2],observation_unit=x[5],numeric_slots=[x[4]],eligibility='SAME_COHORT_DOMAIN_BINDINGS_NUMERIC_ONLY',color_plus_text=True) for i,x in enumerate(ANA)]

def _flatten_metric(summary):
    return [m for c in summary['channels'] for m in c['metrics']]+summary['ratios']

def _charts(payload,objects,unit_results,clusters,cross,extrap):
    """Display coverage is explicit. Full tables remain authoritative."""
    charts=[];rows=_flatten_metric(payload['summary']);colors={'488_soma':'#16895d','647_soma':'#b23493','DAPI_nucleus':'#276cc3'}
    for spec in chart_specs():
        traces=[];source=[];selectors=[];reason=None;kind=spec['binding'];id_=spec['id']
        if id_=='ANA06':
            for target in TARGETS:
                group=payload['guard_counts'][target];counts=[group[c] for c in ('CENSORED_OR_UNKNOWN','COMPLETE_ANCHOR_OUTSIDE_CORE','GUARD_EXCLUDED','GUARDED')]
                if sum(counts):traces.append(dict(type='bar',name=target,x=['Censored/unknown','Anchor outside','Guard excluded','Guarded'],y=counts,marker={'color':colors[target]}));source.extend([dict(target=target,category=c,count=n) for c,n in zip(['Censored/unknown','Anchor outside','Guard excluded','Guarded'],counts)])
        elif id_=='ANA07':
            source=payload['summary']['ratios'];numeric=[m for m in source if m['value'] is not None]
            if numeric:traces=[dict(type='bar',x=[r['metric_id'] for r in numeric],y=[r['value'] for r in numeric],customdata=[r['metric_id'] for r in numeric])]
            else:reason='COMMON_SCENES_DOMAIN_GUARD_OR_TISSUE_REQUIRED'
        elif id_=='ANA05':
            source=[dict(scene_id=u['scene_id'],target=u['target'],count=r['geometry']['N_intersect'],volume=r['geometry']['V_full_um3'],included=u['scene_id'] in payload['cohort']['included_scenes']) for u,r in unit_results]
            for t in TARGETS:
                a=[s for s in source if s['target']==t]
                if a:traces.append(dict(type='bar',name=t,x=['ALL measured','Selected measured'],y=[sum(s['count'] for s in a),sum(s['count'] for s in a if s['included'])],marker={'color':colors[t]}))
        elif id_=='ANA08':
            for u,r in unit_results:
                if u['scene_id'] not in payload['cohort']['included_scenes']:continue
                for domain,s in r.get('domain_signals',{}).items():
                    C=s.get('C',{});f=C.get('decomposition_raw')
                    if f:source.append(dict(scene_id=u['scene_id'],target=u['target'],domain=domain,N_over_V=f[0],mean_object_intersection_volume=f[1],q_volume_weighted=f[2],product=float(np.prod(f)),direct=C['raw_contribution_J_over_domain'],C=C['ids']))
            if source:traces=[dict(type='scatter',mode='markers',x=[s['direct'] for s in source],y=[s['product'] for s in source],text=[s['scene_id'] for s in source])]
            else:reason='IDENTICAL_COHORT_DOMAIN_NATIVE_SUPPORT_REQUIRED'
        elif id_ in ('ANA09','ANA10','ANA11','ANA12'):
            fitted=[c for c in clusters if c.get('state')=='FITTED']
            if not fitted:reason='CLUSTER_REFERENCE_OR_COMPLETE_CASE_SUPPORT_UNAVAILABLE';source=clusters
            for c in fitted:
                start=len(traces);label=c['target']+' · '+c['mode']
                if id_=='ANA09':
                    points=c.get('PCA_points',[]);source.extend(points)
                    for component in sorted({r['component'] for r in points}):
                        selected=[r for r in points if r['component']==component];palette=['#16895d','#b23493','#276cc3','#bd781b','#7763ad','#299fa6'];traces.append(dict(type='scatter',mode='markers',name='Компонента '+str(component)+' · '+c['model_id'][:8],x=[r['PCA'][0] for r in selected],y=[r['PCA'][1] if len(r['PCA'])>1 else 0. for r in selected],customdata=[r['object_key'] for r in selected],text=[r['cluster_id'] for r in selected],marker=dict(color=palette[component%len(palette)])))
                elif id_=='ANA10':
                    source.extend(c.get('profiles',[]));profiles=c.get('profiles',[])
                    if profiles:traces.append(dict(type='heatmap',name=label,x=[f['name'] for f in c.get('selected_features',[])],y=[label+' · '+str(r['component']) for r in profiles],z=[r['scaled_center'] for r in profiles]))
                elif id_=='ANA11':
                    source.extend(c.get('population',[]))
                    for field,unit in [('fraction_among_assigned','Доля среди назначенных'),('density_per_mm3','Назначенные объекты/мм³')]:
                        first=len(traces)
                        for group in c.get('population',[]):
                            if group['clusters']:traces.append(dict(type='bar',name=group['analysis_group'][:8],x=[str(r['component']) for r in group['clusters']],y=[r[field] for r in group['clusters']]))
                        if len(traces)>first:selectors.append(dict(label=label+' · '+unit,trace_indices=list(range(first,len(traces))),xaxis_title='Компонента · '+c['model_id'][:8],yaxis_title=unit))
                else:
                    source.extend(c.get('candidates',[]));source.extend(c.get('stability',[]));valid=[r for r in c.get('candidates',[]) if r.get('BIC') is not None]
                    if valid:traces.append(dict(type='scatter',mode='lines+markers',name=label,x=[r['K'] for r in valid],y=[r['BIC'] for r in valid]))
                if len(traces)>start and id_!='ANA11':
                    variance=c.get('PCA_variance',[]);selectors.append(dict(label=label,trace_indices=list(range(start,len(traces))),xaxis_title=('PC1 · '+format(100*variance[0],'.2f')+'%') if id_=='ANA09' and variance else spec['axes']['x'],yaxis_title=('PC2 · '+format(100*variance[1],'.2f')+'%') if id_=='ANA09' and len(variance)>1 else 'PC2 отсутствует · допустимая 1D карта' if id_=='ANA09' else spec['axes']['y']))
        elif id_ in ('ANA13','ANA14'):
            for c in cross:
                if c['scene_id'] not in payload['cohort']['included_scenes']:continue
                if id_=='ANA13':
                    points=c.get('examples',{}).get('TH_in_NeuN',[]);source.extend(points);valid=[r for r in points if (r['TH_fluorescence'].get('net') or {}).get('context')]
                    if valid:traces.append(dict(type='scatter',mode='markers',name=c['scene_id']+' · TH в NeuN · net',x=[r['neun_volume_um3'] for r in valid],y=[r['TH_fluorescence']['net']['context']['q_net'] for r in valid],customdata=[r['neun_object_key'] for r in valid]))
                    elif points:
                        valid=[r for r in points if r['TH_fluorescence'].get('context')]
                        if valid:traces.append(dict(type='scatter',mode='markers',name=c['scene_id']+' · TH в NeuN · raw',x=[r['neun_volume_um3'] for r in valid],y=[r['TH_fluorescence']['context']['mean'] for r in valid],customdata=[r['neun_object_key'] for r in valid]))
                else:
                    points=c.get('examples',{}).get('associations',[]);source.extend(points);valid=[r for r in points if r.get('complete_pair')]
                    if valid:traces.append(dict(type='scatter',mode='markers',name=c['scene_id']+' · однозначные полные пары',x=[r['soma_volume_um3'] for r in valid],y=[r['nucleus_volume_um3'] for r in valid]))
            if not source:reason='REGISTERED_CROSS_CHANNEL_OR_NATIVE_INPUT_REQUIRED'
        elif id_ in ('ANA16','ANA17'):
            if id_=='ANA16':
                source=extrap
                for estimated,observed,unit in [('Nhat_40','N','объекты'),('Vhat_mask_40','mask_volume_um3','мкм³ масок'),('Jhat_40','J_raw','ADU·мкм³')]:
                    values=[e for e in extrap if e['state']=='EXTRAPOLATED' and e.get(estimated) is not None];first=len(traces)
                    if values:
                        traces.extend([dict(type='bar',name='Observed',x=[v['scene_id']+' '+v['target'] for v in values],y=[v['observed'][observed] for v in values]),dict(type='bar',name='40 мкм · модельная оценка',x=[v['scene_id']+' '+v['target'] for v in values],y=[v[estimated] for v in values])]);selectors.append(dict(label=unit,trace_indices=list(range(first,len(traces))),xaxis_title='Сцена / канал',yaxis_title=unit))
                if not traces:reason='UNSUPPORTED_REPRESENTATIVENESS_OR_TARGET_AREA'
            else:
                source=[dict(s,scene_id=e['scene_id'],target=e['target']) for e in extrap for s in e.get('scenarios',[])];valid=[s for s in source if s.get('Nhat_40') is not None]
                if valid:traces=[dict(type='scatter',mode='lines+markers',name=e['scene_id']+' '+e['target'],x=[v['name'] for v in e.get('scenarios',[])],y=[v['Nhat_40'] for v in e.get('scenarios',[])]) for e in extrap if e.get('scenarios')]
                else:reason='DECLARED_SENSITIVITY_SCENARIOS_REQUIRED'
        elif id_=='ANA15':
            for u,r in unit_results:
                if u['scene_id'] not in payload['cohort']['included_scenes']:continue
                for item in r.get('depth_profile',[]):
                    if item['domain']=='GUARD':source.append(dict(item,scene_id=u['scene_id'],target=u['target'],analysis_group=u['analysis_group']))
                valid=[item for item in r.get('depth_profile',[]) if item['domain']=='GUARD' and item['rho_per_mm3'] is not None]
                if valid:traces.append(dict(type='scatter',mode='lines+markers',name=u['scene_id']+' '+u['target'],x=[v['z_center_um'] for v in valid],y=[v['rho_per_mm3'] for v in valid]))
            reason=None if traces else 'GUARDED_DEPTH_SUPPORT_MISSING; REGISTERED_MAP_AVAILABLE_IN_SPATIAL_TABLE'
        elif id_=='ANA01':
            reports=payload['upstream']['method_selection']
            for r in reports:
                for method,m in r.get('methods',{}).items():
                    for candidate in m['results']:
                        for i,score in enumerate(candidate['scores']):source.append(dict(target=r['binding']['target'],method=method,candidate=candidate['candidate'],TRAIN=i,AP50=score['AP50'],AP75=score['AP75'],admitted=candidate['admitted'],winner=r['winner']))
            if source:traces=[dict(type='scatter',mode='markers',x=[r['target']+' '+r['method']+' '+str(r['candidate']) for r in source],y=[r['AP50'] for r in source],text=['TRAIN '+str(r['TRAIN'])+' · допуск '+str(r['admitted']) for r in source])]
            reason=None if source else 'FROZEN_TRAIN_METHOD_SELECTION_REPORT_REQUIRED'
        elif id_=='ANA04':
            source=[dict(scene_id=u['scene_id'],target=u['target'],method=u.get('method'),diagnostics=r['assembly_diagnostics_summary']) for u,r in unit_results if r.get('assembly_diagnostics_summary')]
            chain=[r for r in objects if r['observed_complete']];lengths=sorted(len(r['context']['occupied_source_z']) for r in chain)
            if lengths and source:traces=[dict(type='scatter',mode='lines',x=lengths,y=((np.arange(len(lengths))+1)/len(lengths)).tolist())]
            reason=None if source else 'ASSEMBLY_DIAGNOSTICS_MISSING'
        elif id_ in ('ANA02','ANA03','ANA18'):
            source=payload['upstream']['factorial']['rows'];effects=['difference_of_differences'] if id_=='ANA03' else ['weights_Gref','weights_Gstar','assembly_BASE','assembly_FT','total']
            for effect in effects:
                valid=[r for r in source if r.get('effects',{}).get(effect) is not None]
                for mid,unit in sorted({(r['metric_id'],r['unit']) for r in valid}):
                    v=[r for r in valid if (r['metric_id'],r['unit'])==(mid,unit)];selectors.append(dict(label=effect+' · '+mid+' ['+unit+']',trace_indices=[len(traces)],xaxis_title='Сцена / канал · доступные клетки / 4',yaxis_title=mid+' ['+unit+']'));traces.append(dict(type='scatter',mode='markers',name=effect,x=[r['scene_id']+' '+r['target']+' · '+str(r['available_cells'])+'/4' for r in v],y=[r['effects'][effect] for r in v]))
            reason=None if traces else payload['upstream']['factorial']['reason'] or 'MISSING_PAIRED_FACTORIAL_CELLS'
        else:reason='MISSING_Gref_ASSEMBLIES_OR_PAIRED_UPSTREAM_CONTROLS'
        charts.append(dict(specification=spec,id=id_,state='OBSERVED' if source and reason is None else 'MISSING',reason=reason or ('NO_ELIGIBLE_NUMERIC_ROWS' if not source else None),traces=traces,selectors=selectors,table=source,expected_rows=len(source),display_rows=sum(len(t.get('x',[])) for t in traces),numeric_scope='FULL_SAVED_TABLE',cohort_id=payload['cohort']['id'],domain_scope='NAMED_IN_SOURCE_TABLE',source_hash=identity(source)))
    return charts

def create_analysis_report(run_ref,cohort_ref,report_profile=None,*,boundary=None,_locked=False):
    import fcntl
    if boundary is None:
        from .analysis_report_data import export_boundary
        boundary=export_boundary(Path(run_ref),report_profile)
    if _locked:return _create_analysis_report(run_ref,cohort_ref,report_profile,boundary=boundary)
    with (Path(run_ref)/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('ANALYSIS_RUNNING','Эта версия занята; отчёт не записан.') from error
        return _create_analysis_report(run_ref,cohort_ref,report_profile,boundary=boundary)


def _create_analysis_report(run_ref,cohort_ref,report_profile=None,*,boundary=lambda:None):
    from .analysis import declared_gaps,read_run,read_unit
    from .analysis_scene_review import require_review
    boundary();root=Path(run_ref);p,ledger,state=read_run(root);cohort=read_cohort(root,cohort_ref);results={};units=[]
    require_review(root,p,cohort_id=cohort['id'],allow_baseline=True)
    if p.get('scene_review_required'):
        gaps=declared_gaps(p,ledger)
        require(all(entry['state']=='DONE' or k in gaps for k,entry in ledger['units'].items()),
                'ANALYSIS_MEASUREMENTS_PENDING','Для отчёта нужны завершённые измерения.')
    for u in p['units']:
        boundary();entry=ledger['units'][u['key']];row=dict(key=u['key'],scene_id=u['scene_id'],target=u['target'],variant=u['variant'],state=entry['state'],reason=entry['reason'])
        if entry['state']=='DONE':
            result=read_unit(root,u);results[u['key']]=result;row.update(N=result['geometry']['N_intersect'],volume_um3=result['geometry']['V_full_um3'],QC=result['QC'])
        units.append(row)
    summary=summarize(p,results,cohort,root=root,boundary=boundary);cluster_snapshot=read(root/'clusters.json') if (root/'clusters.json').exists() else {};clusters=cluster_snapshot.get('rows',[]) if cluster_snapshot.get('cohort_id')==cohort['id'] else [dict(target=t,mode=mode,state='NOT_RUN',reason='RECALCULATE_SELECTED_COHORT') for t in sorted({u['target'] for u in p['units']}) for mode in ('MORPHOLOGY','MORPHOLOGY_FLUORESCENCE')];cross=read(root/'cross-channel.json')['rows'] if (root/'cross-channel.json').exists() else []
    from .analysis_extrapolation import project_rows
    extrap=project_rows(p,results,cohort)
    def object_rows():
        for u in p['units']:
            boundary()
            if u['key'] in results:yield from iter_rows(root/'units'/u['key'],results[u['key']]['objects'])
    known_objects=sum(r['objects']['rows'] for r in results.values());sample=[];guard_counts={t:{c:0 for c in ('CENSORED_OR_UNKNOWN','COMPLETE_ANCHOR_OUTSIDE_CORE','GUARD_EXCLUDED','GUARDED')} for t in TARGETS};shape_values={t:[] for t in TARGETS};stride=max(1,math.ceil(known_objects/2000))
    selected_known=0
    for i,o in enumerate(object_rows()):
        if i%500==0:boundary()
        if o['scene_id'] not in cohort['included_scenes']:continue
        selected_known+=1
        guard_counts[o['target']][o['guard']['category']]+=1
        if i%stride==0:sample.append(o)
        if o['guard']['eligible'] is True:shape_values[o['target']].append(o['context']['volume_um3'])
    morphology=[]
    for t,v in shape_values.items():
        v=np.sort(np.asarray(v,float));step=max(1,math.ceil(len(v)/2000));ii=np.arange(0,len(v),step)
        if len(v):morphology.append(dict(target=t,numeric=len(v),median=float(np.median(v)),IQR=np.percentile(v,[25,75]).tolist(),ECDF_x=v[ii].tolist(),ECDF_y=((ii+1)/len(v)).tolist(),display_resolution=step))
    profile={**dict(total_MiB=p['resources']['export_total_MiB'],file_MiB=p['resources']['export_file_MiB'],display_objects=2000),**(report_profile or {})}
    require(all(type(profile[k]) in (int,float) and math.isfinite(profile[k]) and profile[k]>0 for k in ('total_MiB','file_MiB')) and profile['file_MiB']<=profile['total_MiB'],'ANALYSIS_EXPORT_BUDGET','Нужен конечный положительный бюджет полного пакета/файла.')
    payload=dict(schema=SCHEMAS['report'],run_id=p['run_id'],plan_id=p['id'],project_id=p['project_id'],workspace_uuid=p['workspace_uuid'],biological_n=1,markers=p['markers'],route_models=[{k:u.get(k) for k in ('scene_id','target','route','mode','method','profile_sha256','model_sha256','runtime')} for u in p['units']],cohort=cohort,summary=summary,upstream=upstream_summary(p,results,cohort),units=units,coverage=dict(expected=len(units),measured=len(results),known_objects=known_objects,selected_known_objects=selected_known,unknown_object_count_units=len(units)-len(results)),release_readiness=ledger['stages'],scientific_qualification=False,technical_completion=len(results)==len(units),count_scope='FIELD_INSTANCE_NOT_UNIQUE_CELLS',mask_volume_is_tissue=False,profile=profile,renderer='ANALYSIS_OFFLINE_PLOTLY_5',chapters=CHAPTERS,source_plan=p,source_ledger=ledger,report_engine_sha256=file_hash(Path(__file__)),source_freshness_at_creation=snapshot_freshness(p))
    if cluster_snapshot.get('cohort_id')!=cohort['id']:payload['release_readiness']={**ledger['stages'],'CLUSTERS':dict(state='NOT_RUN',reason='RECALCULATE_SELECTED_COHORT',requested_cohort=cohort['id'],source_cohort=cluster_snapshot.get('cohort_id'))}
    payload['guard_counts']=guard_counts;payload['morphology']=morphology;payload['object_display_coverage']=dict(shown=len(sample),known=known_objects,selection='DETERMINISTIC_STRIDE',stride=stride)
    original=read(ROOT/'sources/chart_catalogue_v0_4.json')
    require(isinstance(original,list) and len(original)==70,'ANALYSIS_CHART_CATALOGUE','Нужен исходный список G01–G70.')
    payload['canonical_G_catalogue']=dict(source_sha256=file_hash(ROOT/'sources/chart_catalogue_v0_4.json'),definitions=original,bindings=[dict(id=c['chart_id'],title=c['title_ru'],state='MISSING',reason=('CANONICAL_SOURCE_STAGE_BINDING_REQUIRED' if int(c['chart_id'][1:])<=12 else 'CANONICAL_P14_TRAIN_CHECK_BINDING_REQUIRED' if int(c['chart_id'][1:])<=20 else 'CANONICAL_PRIORITY_C_QC_DIAGNOSTIC_BINDING_REQUIRED' if int(c['chart_id'][1:])<=32 else 'CANONICAL_PRIMARY_C_MEASUREMENT_BINDING_NOT_DECLARED' if int(c['chart_id'][1:])<=55 else 'CANONICAL_RESULT_INVENTORY_BINDING_REQUIRED' if c['chart_id']=='G56' else 'CANONICAL_FOREGROUND_OR_P18_PROFILE_BINDING_REQUIRED' if int(c['chart_id'][1:])<=60 else 'CANONICAL_PAIRED_PREPARATION_CONTROL_BINDING_REQUIRED'),required_metrics=c['metric_ids'],required_panel=c['panel_id'],actual_route_available_separately=True,scope=c['arm_scope']) for c in original])
    payload['renderer']=(report_profile or {}).get('renderer','ANALYSIS_OFFLINE_PLOTLY_6')
    require(payload['renderer'] in {'ANALYSIS_OFFLINE_PLOTLY_'+str(i) for i in range(1,7)},'ANALYSIS_RENDERER_CHANGED','Неизвестная версия отчёта.')
    staging=root/'reports'/('.building-'+str(uuid.uuid4()));staging.mkdir(parents=True)
    try:
        from .analysis_xy_qc_portable import close_report
        field_budget=dict(remaining=int(profile['total_MiB']*2**20/4),file=int(profile['file_MiB']*2**20))
        payload['xy_qc_closure']=close_report(p,staging,field_budget=field_budget,boundary=boundary)
        by_target={target:closure for target in TARGETS if target!='488_soma'
                   if (closure:=close_report(p,staging,target=target,field_budget=field_budget,boundary=boundary)) is not None}
        if by_target:payload['xy_qc_by_target']=by_target
        from .analysis_report_tables import clusters as cluster_views,cross_channel as cross_views
        boundary();clusters=cluster_views(root,clusters,staging,boundary=boundary);cross=cross_views(root,cross,staging,boundary=boundary)
        from .analysis_report_charts import charts as revised_charts,supplementary
        from .analysis_report_data import numerical_tables,training_curves
        pairs=[(u,results[u['key']]) for u in p['units'] if u['key'] in results]
        payload['training_curves']=training_curves(payload['upstream']['training'])
        payload['charts']=revised_charts(payload,sample,pairs,clusters,cross,extrap,_charts(payload,sample,pairs,clusters,cross,extrap))
        payload['extra_charts']=supplementary(payload,sample,pairs)
        payload['numerical_tables']=numerical_tables(root,p,results,cohort,staging,payload,boundary)

        payload['cluster_results']=[{k:v for k,v in c.items() if k!='PCA_points'} for c in clusters]
        payload['object_table']=write_rows(staging/'tables','objects',object_rows(),max_rows=1000,max_bytes=int(profile['file_MiB']*1024**2));payload['metric_table']=write_rows(staging/'tables','metrics',_flatten_metric(summary),max_rows=1000,max_bytes=int(profile['file_MiB']*1024**2))
        boundary();atomic_json(staging/'tables/scenes.json',units);atomic_json(staging/'tables/clusters.json',clusters);atomic_json(staging/'tables/cross-channel.json',cross);atomic_json(staging/'tables/extrapolation.json',extrap)
        # Portable labels are optional; all numeric rows and source hashes are mandatory.
        copied=0
        for u in p['units']:
            boundary();r=results.get(u['key']);cache=(r or {}).get('view_cache')
            if not cache:continue
            entries=[root/'units'/u['key']/item['file'] for item in cache.values()]
            if copied+sum(src.stat().st_size for src in entries)>profile['total_MiB']*1024**2/4:continue
            for src in entries:
                dest=staging/'view-cache'/u['key']/src.name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest);copied+=src.stat().st_size
        payload['optional_cache']=dict(bytes=copied,scope='LABELS_AND_SUPPORT_ONLY; ORIGINAL_NATIVE_NOT_COPIED')
        if payload['renderer']=='ANALYSIS_OFFLINE_PLOTLY_6':
            from .analysis_report_v6 import prepare
            payload=prepare(payload,staging,boundary=boundary)
        boundary();payload=sealed(payload);atomic_json(staging/'report.json',payload);atomic_bytes(staging/'report.html',render_html(payload).encode())
        (staging/'assets').mkdir();from .report_render import js_asset
        atomic_bytes(staging/'assets/plotly.js',js_asset().encode())
        csvout=io.StringIO();writer=csv.writer(csvout,lineterminator='\n');writer.writerow(['project','biological_n','channel','metric','value','unit','state','reason','numerator','denominator','cohort_id','domain_id','expected','eligible','numeric'])
        for m in _flatten_metric(summary):writer.writerow([p['project_id'],1,m.get('target'),m['metric_id'],m['value'],m['unit'],m['state'],m['reason'],m.get('numerator'),m.get('denominator'),m['cohort_id'],m['domain_id'],m['expected'],m['eligible'],m['numeric']])
        atomic_bytes(staging/'tables/project-metrics.csv',csvout.getvalue().encode());names=[str(f.relative_to(staging)) for f in staging.rglob('*') if f.is_file()];total=sum((staging/n).stat().st_size for n in names)
        require(total<=profile['total_MiB']*1024**2 and max((staging/n).stat().st_size for n in names)<=profile['file_MiB']*1024**2,'ANALYSIS_EXPORT_BUDGET','Полный отчёт превышает бюджет; выберите больший portable profile. Неполный пакет не опубликован.',required_bytes=total,largest_file=max((staging/n).stat().st_size for n in names))
        boundary();proof=commit(staging,names,binding=dict(plan_id=p['id'],cohort_id=cohort['id'],ledger=identity(ledger)),kind='REPORT');destination=root/'reports'/proof['id']
        if destination.exists():verify_commit(destination);shutil.rmtree(staging)
        else:staging.rename(destination)
        boundary();validate_report(destination/'report.json');return destination/'report.json'
    except BaseException:
        # Keep explicit failure evidence; no incomplete release appears as a report.
        atomic_json(staging/'FAILED.json',dict(state='NOT_PUBLISHED',reason='REPORT_CREATION_OR_BUDGET_FAILED'));raise

def _render_html_v1(p):
    from .report_render import safe_json
    esc=lambda x:html.escape(str(x));summary=_flatten_metric(p['summary']);metrics=''.join('<tr>'+''.join('<td>'+esc('—' if x is None else x)+'</td>' for x in [m.get('target','межканальный'),m['metric_id'],m['value'],m['unit'],m['state'],m['expected'],m['eligible'],m['numeric'],m['reason'] or ''])+'</tr>' for m in summary)
    body='<h1>COMPASS · Анализ проекта</h1><p>n=1 · FIELD_INSTANCE · объём масок не является объёмом ткани · научная квалификация не установлена.</p><p>'+esc(p['project_id'])+' · получено '+str(p['coverage']['measured'])+'/'+str(p['coverage']['expected'])+' единиц · известных объектов '+str(p['coverage']['known_objects'])+'</p>'
    body+='<nav>'+''.join('<a href="#chapter'+str(i)+'">'+str(i)+' · '+esc(title)+'</a> ' for i,title in enumerate(CHAPTERS,1))+'</nav>'
    for i,title in enumerate(CHAPTERS,1):
        body+='<section id="chapter'+str(i)+'"><h2>'+str(i)+' · '+esc(title)+'</h2>'
        if i in (1,7):body+='<table><tr>'+''.join('<th>'+x+'</th>' for x in ['Канал','Показатель','Значение','Единица','Статус','Ожидается','Пригодно','Числовых','Причина'])+'</tr>'+metrics+'</table>'
        if i==2:
            body+='<pre>'+esc(json.dumps(p['upstream']['readiness'],ensure_ascii=False,indent=2,sort_keys=True))+'</pre><div id="window-enrichment" class="plot"></div><details><summary>P18 · точные paired rows и пороги 0…100</summary><pre>'+esc(json.dumps(dict(P18=p['upstream']['window_contrasts'],native_signal_retention=p['upstream']['raw_retention']),ensure_ascii=False,indent=2,sort_keys=True))+'</pre></details>'
        if i==3:body+='<div id="check-AP" class="plot"></div><p>CHECK: AP50/AP75 по положительным GT; отрицательные GT с FP и macro/micro сохранены отдельно. Параметры по CHECK не выбираются.</p><pre>'+esc(json.dumps(dict(training=p['upstream']['training'],CHECK=p['upstream']['CHECK'],CHECK_summaries=p['upstream']['CHECK_summaries']),ensure_ascii=False,indent=2,sort_keys=True))+'</pre>'
        if i==5:body+='<p>Автоматический QC и решение о включении различаются. Фильтр экрана не меняет выборку.</p><pre>'+esc(json.dumps(p['cohort']['scene_rows'],ensure_ascii=False,indent=2,sort_keys=True))+'</pre>'
        if i==8:
            body+='<div id="morphology" class="plot"></div>'
        for c in p['charts']:
            if c['specification']['chapter']!=i:continue
            body+='<h3>'+esc(c['id']+' · '+c['specification']['title_ru'])+'</h3><p>'+esc(c['state']+' · '+(c['reason'] or 'Данные сохранены в точной таблице'))+'</p><div class="plot" id="'+c['id']+'"></div><details><summary>Точные строки / provenance</summary><pre>'+esc(json.dumps(dict(display_preview=c['table'][:12],shown=min(12,len(c['table'])),table_rows=len(c['table']),full_numbers='Сохранены в report.json и tables/; исходные assignment/reference shards приложены'),ensure_ascii=False,indent=2,sort_keys=True))+'</pre></details>'
        if i==10:
            for model in p.get('cluster_results',[]):
                for group in model.get('profiles',[]):
                    body+='<p>'+esc(model['target']+' '+model['mode']+' · компонента '+str(group['component']))+' · <a href="compass-analysis://object/'+esc(group['typical_object'])+'">типичный объект</a> · <a href="compass-analysis://object/'+esc(group['boundary_object'])+'">пограничный объект</a></p>'
        if i==14:body+='<pre>'+esc(json.dumps(dict(plan_id=p['plan_id'],cohort_id=p['cohort']['id'],sources=p['source_plan']['sources'],limits=p['profile']),ensure_ascii=False,indent=2,sort_keys=True))+'</pre><p>G01–G70: определения сохранены без изменения; для каждого slot записана отдельная readiness в report.json. Значения primary C не подменяются результатом XY.</p>'
        body+='</section>'
    script='const checks='+safe_json(p['upstream']['CHECK'])+';const ap=checks.filter(r=>r.metrics&&r.metrics.metrics&&r.metrics.metrics.AP50&&r.metrics.metrics.AP50.value!==null);if(ap.length){Plotly.newPlot("check-AP",["AP50","AP75"].map(k=>({type:"scatter",mode:"markers",name:k,x:ap.map(r=>r.scene_id+" "+r.target+" "+r.mode+" "+r.method),y:ap.map(r=>r.metrics.metrics[k].value)})),{xaxis:{title:{text:"CHECK / канал / режим / сборка"}},yaxis:{title:{text:"3D AP"},range:[0,1]}},{responsive:true})}const windows='+safe_json(p['upstream']['window_contrasts'])+';if(windows.length){Plotly.newPlot("window-enrichment",windows.map(w=>({type:"scatter",mode:"lines",name:w.target+" pairs="+w.paired,x:w.curves.map(r=>r.threshold),y:w.curves.map(r=>r.delta_percentage_points)})),{xaxis:{title:{text:"Порог Q, 0…100"}},yaxis:{title:{text:"Окно − полный стек, процентные пункты"}}},{responsive:true})}const morphology='+safe_json(p['morphology'])+';if(morphology.length){Plotly.newPlot("morphology",morphology.map(m=>({type:"scatter",mode:"lines",line:{shape:"hv"},name:m.target+" N="+m.numeric,x:m.ECDF_x,y:m.ECDF_y})),{xaxis:{title:{text:"Полный guard-qualified объём, мкм³"}},yaxis:{title:{text:"ECDF (разрешение указано в таблице)"}}},{responsive:true})}const charts='+safe_json([{k:c[k] for k in ('id','traces','specification','selectors')} for c in p['charts']])+';for(const c of charts){if(c.traces.length){const groups=c.selectors||[];const first=groups[0];const traces=c.traces.map((t,i)=>({...t,visible:!first||first.trace_indices.includes(i)}));const layout={margin:{t:70,b:110},xaxis:{title:{text:first?first.xaxis_title:c.specification.axes.x}},yaxis:{title:{text:first?first.yaxis_title:c.specification.axes.y}}};if(groups.length>1){layout.updatemenus=[{buttons:groups.map(g=>({label:g.label,method:"update",args:[{visible:c.traces.map((t,i)=>g.trace_indices.includes(i))},{"xaxis.title.text":g.xaxis_title,"yaxis.title.text":g.yaxis_title}]})),x:0,y:1.2}]}Plotly.newPlot(c.id,traces,layout,{responsive:true,displaylogo:false});document.getElementById(c.id).on("plotly_click",e=>{const k=e.points[0].customdata;if(k)window.location.href="compass-analysis://object/"+encodeURIComponent(k)})}}'
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · Анализ</title><style>body{font:15px sans-serif;margin:28px;color:#17233b}nav{display:flex;gap:10px;flex-wrap:wrap}section{border-top:1px solid #ccd5e0;margin-top:30px}table{border-collapse:collapse;width:100%;font-size:12px}td,th{border:1px solid #ddd;padding:6px;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere}.plot:empty{display:none}.plot{height:430px}@media print{nav{display:none}body{font-size:11px;margin:0}h2,h3{break-after:avoid}section{break-before:page}section:first-of-type{break-before:auto}.plot{height:360px;break-inside:avoid}table{font-size:8px}td,th{padding:3px}}details{max-height:500px;overflow:auto}</style><script src="assets/plotly.js"></script><body>'+body+'<script>'+script+'</script></body></html>'

def render_html(p):
    """Keep the original renderer byte-stable for already committed reports."""
    renderer=p.get('renderer')
    if renderer=='ANALYSIS_OFFLINE_PLOTLY_6':
        from .analysis_report_v6 import render
        text=render(p)
        if p.get('xy_qc_closure'):
            c=p['xy_qc_closure'];ready=sum(r['state']=='READY' for r in c['units'])
            note='<aside><h2>AF488-QC · инженерная проверка</h2><p>ENGINEERING_NOT_ACCURACY. Поддержка Cellprob частично повторяет условие построения маски и не доказывает точность сегментации. Автоматического исключения сцен нет.</p><p>Диагностика: '+str(ready)+' / '+str(len(c['units']))+' AF488 единиц; профиль '+html.escape(str(c.get('profile_id') or 'не определён'))+'. Полный roster и адресные причины сохранены в отчёте.</p></aside>'
            text=text.replace('<body>','<body>'+note,1)
        return text
    if renderer in ('ANALYSIS_OFFLINE_PLOTLY_3','ANALYSIS_OFFLINE_PLOTLY_4','ANALYSIS_OFFLINE_PLOTLY_5'):
        from .analysis_report_render import render
        return render(p)
    require(renderer in ('ANALYSIS_OFFLINE_PLOTLY_1','ANALYSIS_OFFLINE_PLOTLY_2'),'ANALYSIS_RENDERER_CHANGED','Неизвестный профиль renderer.')
    text=_render_html_v1(p)
    if renderer=='ANALYSIS_OFFLINE_PLOTLY_1':return text
    # Chromium clips the closed <details> summary when printing an overflow
    # container. Full exact numbers remain in the checked portable tables.
    text=text.replace('</div><details><summary>Точные строки / provenance','</div><p class="print-only">Полные численные строки и provenance сохранены в таблицах переносимого ZIP.</p><details><summary>Точные строки / provenance')
    return text.replace('</style>','.print-only{display:none}@media print{details{display:none !important}.print-only{display:block;font-size:10px}table{font-size:10px}tr{break-inside:avoid}td,th{overflow-wrap:anywhere}.modebar{display:none !important}}</style>')

def validate_report(path):
    from .analysis_report_cache import load_full
    return load_full(path,_validate_report_strict)

def _validate_report_strict(path):
    path=Path(path);p=verify_sealed(read(path),SCHEMAS['report']);c=verify_commit(path.parent,kind='REPORT');require(c['binding']['plan_id']==p['plan_id'] and c['binding']['cohort_id']==p['cohort']['id'] and identity(p['source_ledger'])==c['binding']['ledger'],'ANALYSIS_REPORT_CHANGED','Изменён snapshot ledger/выборки.')
    from .analysis_xy_qc_portable import verify_report as verify_qc_report
    verify_qc_report(path.parent,p)
    from .report_render import ASSETS
    require(file_hash(path.parent/'assets/plotly.js')==file_hash(ASSETS/'plotly-4.1.1.min.js'),'ANALYSIS_RENDERER_CHANGED','Изменён локальный renderer.')
    require([c['specification'] for c in p['charts']]==chart_specs(),'ANALYSIS_CHART_CHANGED','Изменены определения аналитических графиков.')
    require(p['canonical_G_catalogue']['definitions']==read(ROOT/'sources/chart_catalogue_v0_4.json'),'ANALYSIS_CHART_CHANGED','Изменён исходный каталог G01–G70.')
    for c in p['charts']+p.get('extra_charts',[]):
        if p.get('renderer')=='ANALYSIS_OFFLINE_PLOTLY_6':
            from .analysis_report_v6 import validate_chart
            validate_chart(path.parent,c)
        else:require(c['source_hash']==identity(c['table']),'ANALYSIS_CHART_CHANGED','Изменён источник графика.')
        require(all(t.get('type') in ('scatter','bar','heatmap') and set(t)<={'type','mode','name','x','y','z','text','customdata','marker','line','xaxis','yaxis'} for t in c['traces']),'ANALYSIS_CHART_CHANGED','Неподдержанный тип графика.')
    if p.get('renderer') in ('ANALYSIS_OFFLINE_PLOTLY_3','ANALYSIS_OFFLINE_PLOTLY_4','ANALYSIS_OFFLINE_PLOTLY_5'):
        catalogue=read(ROOT/'charts.json');require([c['specification'] for c in p['charts']]==catalogue['core'] and [c['specification'] for c in p.get('extra_charts',[])]==catalogue['supplementary'],'ANALYSIS_CHART_CHANGED','Изменён frozen chart catalogue1.1.')
    verify_sealed(p['source_plan'],SCHEMAS['plan']);verify_sealed(p['cohort'],SCHEMAS['cohort']);keys=set();count=0
    for o in iter_rows(path.parent/'tables',p['object_table']):
        require(o['analysis_object_key'] not in keys,'ANALYSIS_REPORT_CHANGED','Повтор объектного ключа.');keys.add(o['analysis_object_key']);count+=1
    require(count==p['coverage']['known_objects'],'ANALYSIS_REPORT_CHANGED','Нарушены объектные строки.')
    require(p['biological_n']==1 and p['scientific_qualification'] is False and p['mask_volume_is_tissue'] is False and p['technical_completion']==(p['coverage']['measured']==p['coverage']['expected']),'ANALYSIS_REPORT_CHANGED','Нарушен научный scope.')
    require((path.parent/'report.html').read_text()==render_html(p),'ANALYSIS_REPORT_CHANGED','HTML не соответствует точным таблицам.')
    list(iter_rows(path.parent/'tables',p['metric_table']))
    for manifest in p.get('numerical_tables',{}).values():
        for row in iter_rows(path.parent/'tables',manifest):pass
    return p

def export_report(path,destination):
    path=Path(path);p=validate_report(path);root=path.parent;c=verify_commit(root,kind='REPORT');destination=Path(destination);require(not destination.exists(),'ANALYSIS_EXPORT_EXISTS','Экспорт не перезаписывается.');total=sum((root/n).stat().st_size for n in c['files']);require(total<=p['profile']['total_MiB']*1024**2,'ANALYSIS_EXPORT_BUDGET','Состав превышает declared profile.')
    destination.parent.mkdir(parents=True,exist_ok=True);temporary=destination.with_name('.'+destination.name+'.writing-'+str(uuid.uuid4()))
    try:
        with zipfile.ZipFile(temporary,'x',compression=zipfile.ZIP_DEFLATED) as z:
            for n in sorted(c['files']):z.write(root/n,n)
            z.write(root/'commit.json','commit.json')
        # Atomic no-clobber publication also protects a destination created
        # during the background export. Old bytes are never replaced.
        import os
        os.link(temporary,destination);return destination
    finally:temporary.unlink(missing_ok=True)

def import_report(archive,destination,*,maximum_MiB=128):
    archive=Path(archive);destination=Path(destination);require(not destination.exists(),'ANALYSIS_EXPORT_EXISTS','Нужен новый каталог readonly-кэша.')
    staging=destination.with_name(destination.name+'.importing-'+str(uuid.uuid4()));staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(archive) as z:
            members=z.infolist();require(len({m.filename for m in members})==len(members) and len(members)<=200000 and sum(m.file_size for m in members)<=maximum_MiB*1024**2 and all(m.file_size<=max(32,min(256,maximum_MiB/4))*1024**2 and not (m.external_attr>>16)&0o170000==0o120000 for m in members),'ANALYSIS_IMPORT_BUDGET','Архив превышает выбранный бюджет или содержит опасные ссылки.')
            for m in members:
                target=inside(staging,m.filename);target.parent.mkdir(parents=True,exist_ok=True)
                if not m.is_dir():atomic_bytes(target,z.read(m))
        validate_report(staging/'report.json');staging.rename(destination);return destination/'report.json'
    except BaseException:
        shutil.rmtree(staging);raise
