"""Complete-source diagnostics, independent of the display object sample."""
from collections import defaultdict
import math
import numpy as np
from .analysis_contracts import *


def chart(id_,title,chapter,rows,traces,selectors,*,reason=None,scope='FULL_SELECTED_SOURCE_ROWS'):
    return dict(id=id_,specification=dict(id=id_,title_ru=title,chapter=chapter,
        axes=dict(x='Закреплённый источник',y='Показатель'),source_table=id_),
        table=rows,traces=traces,selectors=selectors,state='OBSERVED' if traces else 'NOT_RUN',
        reason=reason,expected_rows=len(rows),display_rows=sum(len(t.get('x',[])) for t in traces),
        source_hash=identity(rows),numeric_scope=scope)


def full_object_diagnostics(payload,folder,boundary):
    selected=set(payload['cohort']['included_scenes']);raw=[]
    for index,r in enumerate(iter_rows(folder/'tables',payload['object_table'])):
        if index%250==0:boundary()
        if r['scene_id'] not in selected:continue
        if r['observed_complete'] and r['anchor_in_core']:
            f=r.get('fluorescence') or {};bg=f.get('background') or {};part=f.get('context') or {};net=(f.get('net') or {}).get('context') or {}
            raw.append(dict(id=r['id'],object_key=r['object_key'],scene_id=r['scene_id'],target=r['target'],source_object_row=index,
                analysis_group=r.get('analysis_group','LEGACY_UNSPECIFIED'),signal_family=r.get('acquisition_family') or 'UNQUALIFIED_PER_SOURCE:'+r['source_file_id'],
                observed_complete=True,anchor_in_core=True,context={k:r['context'][k] for k in ('volume_um3','anchor_xyz_um')},
                guard={k:r['guard'].get(k) for k in ('eligible','reason','category')},surface={},
                fluorescence=dict(context={k:part[k] for k in ('mean','J_raw') if k in part} or None,
                    background={k:bg[k] for k in ('state','coverage','median','MAD') if k in bg} or None,
                    net=dict(context={k:net[k] for k in ('q_net','J_net') if k in net} or None))))
    from .analysis_report_charts import supplementary
    # Reuse the established formulas with the FULL source, rather than display
    # objects. Each binned guard denominator includes only known booleans.
    replacements=supplementary(payload,raw,[])
    for c in payload['extra_charts']:
        if c['id'] in ('GUARD_SENSITIVITY','RAW_NET'):
            source=next(r for r in replacements if r['id']==c['id']);c.update(source)
            c['numeric_scope']='FULL_COMPLETE_ANCHOR_POPULATION; UNKNOWN_GUARD_EXCLUDED_FROM_DENOMINATOR'
            # Raw/net points are display-decimated AFTER all source rows exist.
            for t in c['traces']:
                stride=max(1,math.ceil(len(t['x'])/2000))
                for key in ('x','y','customdata'):
                    if key in t:t[key]=t[key][::stride]
            c['display_rows']=sum(len(t['x']) for t in c['traces'])
            if c['id']=='RAW_NET':
                c['traces']=[];c['selectors']=[]
                for generation,target,family in sorted({(r['analysis_group'],r['target'],r['signal_family']) for r in raw}):
                    group=[(i,r) for i,r in enumerate(raw) if (r['analysis_group'],r['target'],r['signal_family'])==(generation,target,family)]
                    for kind in ('raw/net','shell'):
                        points=[]
                        for i,r in group:
                            f=r['fluorescence'];x=(f.get('context') or {}).get('mean') if kind=='raw/net' else r['context']['volume_um3'];y=((f.get('net') or {}).get('context') or {}).get('q_net') if kind=='raw/net' else (f.get('background') or {}).get('coverage')
                            if type(x) in (int,float) and type(y) in (int,float):points.append((i,x,y))
                        stride=max(1,math.ceil(len(points)/2000));points=points[::stride]
                        if points:
                            c['selectors'].append(dict(label=target+' · '+family+' · '+kind+' · '+generation.split('|')[-1],trace_indices=[len(c['traces'])],xaxis_title='Raw mean, ADU' if kind=='raw/net' else 'Объём, мкм³',yaxis_title='Net mean, ADU' if kind=='raw/net' else 'Доля пригодной оболочки'))
                            c['traces'].append(dict(type='scatter',mode='markers',name=target+' · '+kind,x=[x for i,x,y in points],y=[y for i,x,y in points],customdata=[dict(row=i,object_key=raw[i]['object_key']) for i,x,y in points]))
                c['display_rows']=sum(len(t['x']) for t in c['traces']);c['state']='OBSERVED' if c['traces'] else 'MISSING';c['reason']=None if c['traces'] else 'NATIVE_RAW_BACKGROUND_OR_COMPARABILITY_UNAVAILABLE'


def influence(payload,folder,boundary):
    """Descriptive leave-scene/CZI ratios, not inclusion or biological inference."""
    included=set(payload['cohort']['included_scenes']);groups=defaultdict(list)
    for row in iter_rows(folder/'tables',payload['numerical_tables']['UNIT_METRICS']):
        if row['scene_id'] in included and row['metric_id'] in ('ROI:N','ROI:V','ROI:V_mask'):
            groups[row['analysis_group'],row['target']].append(row)
    out=[];traces=[];selectors=[]
    for (generation,target),records in sorted(groups.items()):
        by=defaultdict(dict)
        for r in records:by[r['scene_id']][r['metric_id']]=r
        valid={s:v for s,v in by.items() if all(v.get(k,{}).get('value') is not None for k in ('ROI:N','ROI:V','ROI:V_mask'))}
        def pooled(scenes):
            N=math.fsum(valid[s]['ROI:N']['value'] for s in scenes);V=math.fsum(valid[s]['ROI:V']['value'] for s in scenes)
            mask=math.fsum(valid[s]['ROI:V_mask']['value'] for s in scenes)
            return dict(N=N,V_um3=V,V_mask_um3=mask,rho_per_mm3=N*1e9/V if V else None,occupancy=mask/V if V else None)
        total=pooled(valid)
        for level in ('scene','CZI'):
            sets=defaultdict(set)
            for scene,r in valid.items():sets[scene if level=='scene' else r['ROI:N']['source_file_id']].add(scene)
            offset=len(out)
            for name,scenes in sorted(sets.items()):
                boundary();remaining=pooled(set(valid)-scenes)
                out.append(dict(target=target,analysis_group=generation,level=level,excluded_source=name,
                    excluded_scenes=sorted(scenes),expected_scenes=len(by),numeric_scenes=len(valid),
                    reference=total,remaining=remaining,delta_rho=remaining['rho_per_mm3']-total['rho_per_mm3'] if remaining['rho_per_mm3'] is not None and total['rho_per_mm3'] is not None else None,
                    state='OBSERVED' if remaining['rho_per_mm3'] is not None else 'UNSUPPORTED',
                    reason=None if remaining['rho_per_mm3'] is not None else 'EMPTY_REMAINING_DOMAIN',
                    cohort_changed=False,biological_n=1,scope='FIELD_INSTANCE_SENSITIVITY_NOT_ANIMAL_INFERENCE'))
            validrows=[(i,r) for i,r in enumerate(out[offset:],offset) if r['delta_rho'] is not None]
            if validrows:
                selectors.append(dict(label=target+' · без одного '+level+' · '+generation[:8],trace_indices=[len(traces)],xaxis_title='Исключён только для описательного расчёта',yaxis_title='Δ ρ, объектов/мм³'))
                traces.append(dict(type='scatter',mode='markers',name=target+' '+level,x=[r['excluded_source'] for i,r in validrows],y=[r['delta_rho'] for i,r in validrows],customdata=[dict(row=i) for i,r in validrows]))
    return chart('SOURCE_INFLUENCE','Чувствительность к одной сцене / CZI',13,out,traces,selectors,
                 reason=None if traces else 'MATCHED_N_V_SCENE_ROWS_REQUIRED')


def history(payload):
    histories=[v['published_history'] for v in payload['source_plan'].get('upstream',[]) if v.get('published_history')]
    rows=[];traces=[];selectors=[]
    for h in histories:
        for source in h['rows']:
            offset=len(rows);rows.extend(dict(p,scene_id=source['scene_id'],target=source['target'],Q_profile=source['Q_profile'],in_core=p['source_z'] in source['core_source_z'],historical_qualified=source['qualified']) for p in source['planes'])
            if source['planes']:
                selectors.append(dict(label=source['target']+' · '+source['scene_id']+' · '+source['Q_profile'],trace_indices=[len(traces)],xaxis_title='Исходный acquired Z',yaxis_title='Исторический Q, 0–100 · не точность сегментации'))
                traces.append(dict(type='scatter',mode='lines+markers',name='Условный исторический профиль',x=[p['source_z'] for p in source['planes']],y=[p.get('Q_target') for p in source['planes']],customdata=[dict(row=offset+i) for i in range(len(source['planes']))]))
    payload['historical_screening']=histories
    result=[chart('HISTORICAL_Q','Сохранённая оценка пригодности и выбор Z',2,rows,traces,selectors,
                 reason='HISTORICAL_CONDITIONAL; ORIGINAL_FLAGS_AND_PROFILE_RETAINED' if traces else 'PINNED_RANKING_NOT_CONNECTED',scope='HISTORICAL_SCREENING_SEPARATE_FROM_CURRENT_W_Q')]
    pairs=[dict(r,planes=None) for h in histories for r in h['rows']];traces=[];selectors=[];curves=[];curve_traces=[];curve_selectors=[]
    for target,profile in sorted({(r['target'],r['Q_profile']) for r in pairs}):
        group=[(i,r) for i,r in enumerate(pairs) if (r['target'],r['Q_profile'])==(target,profile) and type(r['Q_full']) in (int,float) and type(r['Q_window']) in (int,float)]
        if not group:continue
        label=target+' · '+profile
        selectors.append(dict(label=label,trace_indices=[len(traces)],xaxis_title='Q полного стека · исходный conditional',yaxis_title='Q закреплённого окна · исходный conditional'))
        traces.append(dict(type='scatter',mode='markers',name=label,x=[r['Q_full'] for i,r in group],y=[r['Q_window'] for i,r in group],customdata=[dict(row=i) for i,r in group]))
        offset=len(curves)
        for t in range(101):
            F={r['scene_id'] for i,r in group if r['Q_full']>=t};W={r['scene_id'] for i,r in group if r['Q_window']>=t};M=len(group)
            curves.append(dict(target=target,Q_profile=profile,threshold=t,paired=M,K_full=len(F),K_window=len(W),fraction_full=len(F)/M,fraction_window=len(W)/M,ER=len(W)/len(F) if F else None,ER_reason=None if F else 'ZERO_REFERENCE',delta_percentage_points=100*(len(W)-len(F))/M,gained=sorted(W-F),lost=sorted(F-W),qualified=False,scope='DERIVED_FROM_PINNED_HISTORICAL_CONDITIONAL_Q'))
        for fields,axis in [(('fraction_full','fraction_window'),'Доля сцен'),(('ER',),'Кратность; null при нулевом reference'),(('delta_percentage_points',),'Процентные пункты')]:
            indices=[]
            for field in fields:
                indices.append(len(curve_traces));curve_traces.append(dict(type='scatter',mode='lines',name=label+' '+field,x=list(range(101)),y=[r[field] for r in curves[offset:]],customdata=[dict(row=offset+i) for i in range(101)]))
            curve_selectors.append(dict(label=label+' · '+','.join(fields),trace_indices=indices,xaxis_title='Порог Q, 0–100 · без нового отбора',yaxis_title=axis))
    result.append(chart('HISTORICAL_PAIRS','Полный стек и исходное окно',2,pairs,traces,selectors,reason='HISTORICAL_CONDITIONAL; SOURCE_QUALIFICATION_UNCHANGED' if traces else 'PINNED_RANKING_NOT_CONNECTED'))
    result.append(chart('HISTORICAL_ENRICHMENT','Пороговые представления сохранённого рейтинга',2,curves,curve_traces,curve_selectors,reason='HISTORICAL_CONDITIONAL; ZERO_AND_NULL_DISTINCT' if curves else 'PINNED_RANKING_NOT_CONNECTED'))
    return result


def training_digest(items):
    """Actual final dose and TRAIN controller evaluations; no invented loss."""
    models={};events=[]
    for item in items:
        v=item.get('value',item);target=v.get('target')
        if v.get('schema')=='compass.xy-model/1':models[target]=dict(target=target,epochs=v['epochs'],updates=v['updates'],sections_per_epoch=v['sections_per_epoch'],sources=v['source_TRAIN'],weights_sha256=v['sha256'],mode=v['mode'],selection=v['selection'],final_learning_rate=v.get('final_learning_rate'),CHECK_used=v['CHECK_used'])
        controller=v.get('controller') or {}
        for event in controller.get('events',[]):events.append(dict(target=target,event=event,source_sha256=item.get('sha256')))
    return dict(models=list(models.values()),events=events,loss_reason='NOT_SAVED_UNLESS_PRESENT_IN_ACTUAL_EVENTS')


def training_validation(digest):
    rows=[];traces=[];selectors=[]
    for event in digest['events']:
        v=event['event']
        for fold,scores in v.get('folds',{}).items():
            for metric in ('AP50','AP75'):
                if type(scores.get(metric)) in (int,float):rows.append(dict(target=event['target'],fold=fold,epoch=v['epoch'],endpoint=metric,value=scores[metric],gradient_source=scores.get('gradient_source'),source_sha256=event['source_sha256'],scope='INTERNAL_TRAIN_XY_VALIDATION_NOT_CHECK'))
    for target in sorted({r['target'] for r in rows}):
        indices=[]
        for fold,endpoint in sorted({(r['fold'],r['endpoint']) for r in rows if r['target']==target}):
            group=[(i,r) for i,r in enumerate(rows) if (r['target'],r['fold'],r['endpoint'])==(target,fold,endpoint)]
            indices.append(len(traces));traces.append(dict(type='scatter',mode='lines+markers',name=fold+' '+endpoint,x=[r['epoch'] for i,r in group],y=[r['value'] for i,r in group],customdata=[dict(row=i) for i,r in group]))
        selectors.append(dict(label=target+' · внутренняя TRAIN XY-проверка',trace_indices=indices,xaxis_title='Фактическая эпоха поиска',yaxis_title='AP по XY · не независимый CHECK'))
    return chart('TRAIN_VALIDATION','Сохранённый ход адаптивного поиска',3,rows,traces,selectors,reason=None if traces else 'ACTUAL_TRAIN_CONTROLLER_EVENTS_NOT_SAVED')
