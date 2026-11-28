"""Immutable paired reporting; incomplete rows never become full-design scores."""
import csv,html,io,os
from pathlib import Path
from .core import TARGETS,atomic_json,atomic_bytes
from .remote_contracts import digest,require,read_json
from .comparison_contracts import ARMS,BIAS
from .transfer_metrics import aggregate_sources,paired_summary

CONTRASTS=(('B_minus_A',ARMS[1],ARMS[0]),('C_minus_B',ARMS[2],ARMS[1]),('C_minus_A',ARMS[2],ARMS[0]))

def aggregate(units,environment):
    require(units,'ABC_ROSTER','Пустой roster сравнения.')
    plans={u['definition']['request']['comparison']['plan_sha256'] for u in units};require(len(plans)==1,'ABC_PLAN_CHANGED','Разные планы в одной партии.')
    scenes=sorted({u['definition']['request']['application']['scene_id'] for u in units});scopes={u['definition']['request']['comparison']['scope'] for u in units};require(len(scopes)==1,'ABC_PLAN_CHANGED','Разные scope в партии.')
    scope=next(iter(scopes));rows=[];coverage={};summaries={};paired={};numeric=0
    for u in units:
        a,c=u['definition']['request']['application'],u['definition']['request']['comparison'];r=u.get('result') or {};metrics=r.get('metrics') if u['state']=='DONE' else None
        ready=u['state']=='DONE' and r.get('schema')=='compass.comparison-unit-result/1'
        rows.append(dict(scene_id=a['scene_id'],target=a['target'],arm_id=c['arm_id'],state='COMPLETE' if ready else u['state'],error=u.get('error'),metrics=metrics,metrics_reason=r.get('metrics_reason') if ready else 'PREDICTION_UNAVAILABLE',measurement=r.get('measurement') if ready else None,
                         reference_in_scope=c.get('GT') is not None or environment=='SYNTHETIC',source_sha256=c['source_sha256'],profile_set_sha256=c['profile_set_sha256'],GT_sha256=(c.get('GT') or {}).get('sha256'),prediction_binding=(r.get('prediction') or {}).get('binding'),suitability=c.get('suitability',dict(state='UNAVAILABLE',reason='NOT_RECORDED_IN_THIS_INPUT_VERSION',rows=[]))))
        numeric+=bool(metrics)
    for arm in ARMS:
        selected=[r for r in rows if r['arm_id']==arm];done=sum(r['state']=='COMPLETE' for r in selected)
        coverage[arm]=dict(expected=len(scenes)*3,completed=done,complete=done==len(scenes)*3)
        summaries[arm]={}
        for target in TARGETS:
            expected=[s for s in scenes if any(r['scene_id']==s and r['target']==target and r['reference_in_scope'] for r in rows)]
            rr=[dict(source_id=r['scene_id'],state='COMPLETE' if r['metrics'] else 'UNAVAILABLE',metrics=r['metrics']) for r in selected if r['target']==target and r['scene_id'] in expected]
            summaries[arm][target]=aggregate_sources(rr,expected)
    raw_core_invariant={}
    def raw_check(values):
        available=all(v.get('whole_core') is not None for v in values)
        same=available and len({digest(dict(whole_core=v['whole_core'],source_identity=v.get('source_identity'),unit=v.get('unit'))) for v in values})==1
        return dict(state='VERIFIED_EQUAL' if same else 'MISMATCH' if available else 'UNAVAILABLE',reason=None if same else 'WHOLE_CORE_RAW_DIFFERS_BETWEEN_ARMS' if available else 'WHOLE_CORE_RAW_NOT_AVAILABLE_FOR_ALL_ARMS')
    for scene in scenes:
        for target in TARGETS:
            selected=[r for r in rows if r['scene_id']==scene and r['target']==target]
            values={r['arm_id']:(r['measurement'] or {}).get('fluorescence') or {} for r in selected}
            raw_core_invariant[scene+':'+target]=dict(raw_check(list(values.values())),contrasts={name:raw_check([values[left],values[right]]) for name,left,right in CONTRASTS})
    for name,left,right in CONTRASTS:
        paired[name]={}
        for target in TARGETS:
            paired[name][target]={}
            for metric in ('AP50','AP75'):
                left_aggregate=summaries[left][target];right_aggregate=summaries[right][target];x=left_aggregate['metrics'][metric]['value'];y=right_aggregate['metrics'][metric]['value']
                paired[name][target]['micro_'+metric]=dict(value=x-y if x is not None and y is not None else None,reason=None if x is not None and y is not None else 'UNDEFINED_OR_INCOMPLETE_AGGREGATE',expected_sources=left_aggregate['expected_sources'],numeric_sources=min(left_aggregate['numeric_sources'],right_aggregate['numeric_sources']),negative_GT_FP_included=True)
            for metric in ('AP50','AP75','N_pred','count_error','absolute_count_error','N_split_GT','N_merge_pred','V_mask_core_um3','J_raw_object_core'):
                values=[]
                expected=scenes if metric in ('N_pred','V_mask_core_um3','J_raw_object_core') else [s for s in scenes if any(r['scene_id']==s and r['target']==target and r['reference_in_scope'] for r in rows)]
                for scene in expected:
                    pair={r['arm_id']:r for r in rows if r['scene_id']==scene and r['target']==target}
                    def value(r):
                        if r['state']!='COMPLETE':return None
                        if metric in ('AP50','AP75'):return (r['metrics'] or {}).get('metrics',{}).get(metric,{}).get('value')
                        if metric in ('N_split_GT','N_merge_pred'):return (r['metrics'] or {}).get('topology',{}).get(metric)
                        if metric=='V_mask_core_um3':return (r['measurement'] or {}).get('geometry',{}).get(metric)
                        if metric=='J_raw_object_core':return (((r['measurement'] or {}).get('fluorescence') or {}).get('object_core') or {}).get('J_raw')
                        if metric=='N_pred':return (r['measurement'] or {}).get('geometry',{}).get('N_intersect')
                        return (r['metrics'] or {}).get(metric)
                    x,y=value(pair[left]),value(pair[right]);raw_failed=metric=='J_raw_object_core' and raw_core_invariant[scene+':'+target]['contrasts'][name]['state']=='MISMATCH'
                    values.append(dict(scene_id=scene,delta=x-y if x is not None and y is not None and not raw_failed else None,**({'reason':'WHOLE_CORE_RAW_DIFFERS_BETWEEN_ARMS'} if raw_failed else {})))
                summary=paired_summary(values,len(expected));summary['expected_sources']=summary.pop('expected_projects');summary['numeric_sources']=summary.pop('numeric_projects');summary['unit_of_pairing']='SCENE_WITHIN_ONE_PROJECT_NOT_BIOLOGICAL_REPLICATES';summary['per_scene']=values
                if metric in ('AP50','AP75'):summary.update(unit='AP_FRACTION',display_multiplier=100,display_unit='PERCENTAGE_POINTS')
                if metric in ('AP50','AP75') and any(r['target']==target and r['metrics'] and r['metrics']['N_GT']==0 for r in rows):summary['reason']='PER_STACK_AP_UNDEFINED_FOR_NEGATIVE_GT_USE_MICRO_CONTRAST'
                paired[name][target][metric]=summary
    references=[r for r in rows if r['reference_in_scope']];reference_done=sum(r['state']=='COMPLETE' and r['metrics'] is not None for r in references)
    reference_coverage=dict(expected=len(references),completed=reference_done,complete=bool(references) and reference_done==len(references),reason='GT_NOT_IN_SCOPE' if not references else None if reference_done==len(references) else 'INCOMPLETE_FROZEN_GT_EVALUATION')
    return dict(schema='compass.comparison-report/1',scope=scope,environment_kind=environment,plan_sha256=next(iter(plans)),expected_units=len(scenes)*9,completed_units=sum(r['state']=='COMPLETE' for r in rows),numeric_metric_units=numeric,
        scene_ids=scenes,coverage=coverage,primary_C_complete=coverage[ARMS[2]]['complete'],ABC_complete=all(c['complete'] for c in coverage.values()),rows=rows,by_arm_target=summaries,contrasts=paired,
        reference_coverage=reference_coverage,comparison_complete=all(c['complete'] for c in coverage.values()) and reference_coverage['complete'],raw_core_invariant=raw_core_invariant,AP_delta_unit='PERCENTAGE_POINTS_IN_DISPLAY_AND_CSV__FRACTION_IN_JSON_PER_SCENE',
        biological_n=1,biological_n_added=0,GT_bias=BIAS if environment=='REAL' else 'ANALYTIC_PHANTOM_NOT_OWNER_GT',CHECK_used_for_selection=False,science_status='NOT_QUALIFIED',
        interpretation=dict(B_minus_A='EFFECT_OF_PREPARATION_WITH_FIXED_BASE_MODEL',C_minus_B='EFFECT_OF_FINE_TUNING_ON_IDENTICAL_PREPARED_INPUT',C_minus_A='COMBINED_CHANGE'),
        limitations=['PREPARED_VIEW_MODEL_ASSISTED_GT_NOT_BLIND','FOUR_CHECK_STACKS_ARE_NOT_FOUR_BIOLOGICAL_REPLICATES','NO_CHECK_FEEDBACK_OR_AUTOMATIC_PARAMETER_SELECTION','RAW_SIGNAL_UNCALIBRATED','GUARD_AND_TISSUE_VOLUME_NOT_QUALIFIED'])

def table_rows(report):
    indexed={(r['scene_id'],r['target'],r['arm_id']):r for r in report['rows']}
    def delta(row,left,right,metric):
        values=[((indexed[(row['scene_id'],row['target'],arm)]['metrics'] or {}).get('metrics',{}).get(metric) or {}).get('value') for arm in (left,right)]
        return 100*(values[0]-values[1]) if all(v is not None for v in values) else None
    for r in report['rows']:
        m=r['metrics'] or {};top=m.get('topology',{});measure=r['measurement'] or {};g=measure.get('geometry',{});f=measure.get('fluorescence') or {}
        value=dict(scene=r['scene_id'],target=r['target'],arm=r['arm_id'],state=r['state'],GT_state=m.get('state'),AP50=m.get('metrics',{}).get('AP50',{}).get('value'),AP75=m.get('metrics',{}).get('AP75',{}).get('value'),AP_reason=m.get('metrics',{}).get('AP50',{}).get('reason'),N_GT=m.get('N_GT'),N_pred=g.get('N_intersect'),count_error=m.get('count_error'),misses=m.get('metrics',{}).get('AP50',{}).get('FN'),false_objects=m.get('metrics',{}).get('AP50',{}).get('FP'),splits=top.get('N_split_GT'),merges=top.get('N_merge_pred'),VI_split_bits=top.get('VI_split_bits'),VI_merge_bits=top.get('VI_merge_bits'),V_mask_core_um3=g.get('V_mask_core_um3'),J_raw_object_core=(f.get('object_core') or {}).get('J_raw'),reason=r['metrics_reason'] or f.get('reason') or r['error'])
        for name,left,right in CONTRASTS:
            for metric in ('AP50','AP75'):value['paired_'+metric+'_'+name+'_pp']=delta(r,left,right,metric)
        yield value

def write(folder,report):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'comparison-report.json',report)
    rows=list(table_rows(report));out=io.StringIO(newline='');writer=csv.DictWriter(out,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows);atomic_bytes(folder/'comparison-report.csv',out.getvalue().encode('utf-8-sig'))
    esc=lambda v:html.escape('Нет оценки' if v is None else str(v))
    names={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}
    def shown(v):
        return '—' if v is None else format(v,',.3f').rstrip('0').rstrip('.').replace(',',' ') if isinstance(v,float) else str(v)
    def pair(a,b):return shown(a)+' / '+shown(b)
    def table(headers,values):
        return '<table><thead><tr>'+''.join('<th>'+esc(h)+'</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(shown(v))+'</td>' for v in row)+'</tr>' for row in values)+'</tbody></table>'
    quality=table(['Сцена','Канал','Вариант','AP50','AP75','GT / прогноз','Пропуски / FP','Раздел. / слияния','Состояние'],[
        [r['scene'],names[r['target']],r['arm'][0],r['AP50'],r['AP75'],pair(r['N_GT'],r['N_pred']),pair(r['misses'],r['false_objects']),pair(r['splits'],r['merges']),{'COMPLETE':'Готово','BLOCKED':'Заблокировано','FAILED':'Ошибка','CANCELLED':'Отменено'}.get(r['state'],r['state'])] for r in rows])
    measurements=table(['Сцена','Канал','Вариант','Маска core, мкм³','Raw J core, ADU·мкм³','VI раздел. / слияния','Причина отсутствия'],[
        [r['scene'],names[r['target']],r['arm'][0],r['V_mask_core_um3'],r['J_raw_object_core'],pair(r['VI_split_bits'],r['VI_merge_bits']),r['AP_reason'] or r['reason']] for r in rows])
    contrast_names={'B_minus_A':'B−A · влияние обработки','C_minus_B':'C−B · влияние дообучения','C_minus_A':'C−A · совместное изменение'}
    contrasts=''
    for name,targets in report['contrasts'].items():
        values=[]
        for target,c in targets.items():
            full=c['AP50']['full_design'];subset=c['AP50']['available_subset'];p=lambda v:100*v if v is not None else None
            values.append([names[target],p(c['micro_AP50']['value']),p(c['micro_AP75']['value']),p(full['mean']) if full else None,p(subset['median']) if subset else None,p(subset['minimum']) if subset else None,str(c['AP50']['numeric_sources'])+' / '+str(c['AP50']['expected_sources']),
                           (str(subset['positive'])+' / '+str(subset['zero'])+' / '+str(subset['negative'])) if subset else None])
        contrasts+='<h3>'+esc(contrast_names[name])+'</h3>'+table(['Канал','Δmicro AP50, п.п.','Δmicro AP75, п.п.','Среднее†, п.п.','Медиана*, п.п.','Минимум*, п.п.','Пар AP50','↑ / = / ↓'],values)
    reasons=table(['Сцена','Канал','Вариант','Причина / диагностика'],[[r['scene'],names[r['target']],r['arm'][0],r['reason'] or r['AP_reason']] for r in rows if r['reason'] or r['AP_reason']])
    bias='GT подготовлена на обработанном виде с исходными подсказками модели; сравнение не является слепым.' if report['environment_kind']=='REAL' else 'Аналитическая GT задана в синтетическом примере; Cellpose и реальная разметка в этой проверке не выполнялись.'
    raw_checks=table(['Сцена / канал','Исходный сигнал всего core','Причина'],[[key,value['state'],value['reason']] for key,value in report.get('raw_core_invariant',{}).items()])
    rating_rows=[]
    for r in report['rows']:
        if r['arm_id']!=ARMS[0]:continue
        rating=r.get('suitability') or {};entries=rating.get('rows') or [dict(profile_id=None)]
        for entry in entries:
            coverage=entry.get('coverage',{});count=lambda name:str(coverage.get(name,{}).get('numeric_count','?'))+' / '+str(coverage.get(name,{}).get('expected_count','?'))
            rating_rows.append([r['scene_id'],names[r['target']],entry.get('profile_id'),entry.get('Q3'),entry.get('H3'),count('full'),count('window'),rating.get('state','UNAVAILABLE')])
    rating_table=table(['Сцена','Канал','Профиль','Q3','H3','Q Z','Core H','Состояние'],rating_rows)
    text='<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · A/B/C</title><style>body{font:15px sans-serif;margin:28px;color:#203040}table{border-collapse:collapse;width:100%}td,th{padding:7px;border:1px solid #ccd5df}th{background:#edf3f8}p{max-width:95em}</style><h1>COMPASS · '+esc(report['scope'])+' · A/B/C</h1><p>'+esc(report['environment_kind'])+' · '+esc(report['completed_units'])+' / '+esc(report['expected_units'])+'; биологическое n=1. Научная квалификация не проведена.</p><p>A: исходная модель + сигнал без дополнительной обработки на общей геометрии. B: исходная модель + обработанные W. C: дообученная модель + те же W.</p><p>B−A: влияние обработки; C−B: влияние дообучения; C−A: совместное изменение. '+bias+' CHECK не выбирает настройки.</p><p>Маски A/B/C полностью: '+('да' if report['ABC_complete'] else 'нет')+'; основной C: '+('да' if report['primary_C_complete'] else 'нет')+'. Прочерк означает отсутствие оценки. ΔAP показывается в процентных пунктах:0.60→0.70 означает +10 п.п. Медиана/минимум относятся к доступным парам; среднее полного состава отсутствует при неполном покрытии. CSV/JSON сохраняют полную точность.</p>'+contrasts+'<h2>Качество и количество</h2>'+quality+'<h2>Наблюдаемые объёмы и исходный сигнал</h2>'+measurements+'<h2>Причины отсутствия</h2>'+reasons+'<p>Объекты — пересечения экземпляров масок с полем; модельный объём не равен измеренному объёму ткани. Native raw без инструментальной калибровки.</p></html>'
    text=text.replace('<h2>Причины отсутствия</h2>','<h2>Неизменность native raw на полном core</h2><p>Этот исходный сигнал должен совпадать у A/B/C. Сигнал внутри масок может различаться из-за самих масок.</p>'+raw_checks+'<h2>Закреплённый исходный рейтинг</h2><p>Сохранены все существующие профили и их покрытие. Рейтинг не пересчитывается по CHECK; отсутствие записи не означает ноль.</p>'+rating_table+'<h2>Причины отсутствия</h2>')
    atomic_bytes(folder/'comparison-report.html',text.encode());return [folder/('comparison-report'+s) for s in ('.json','.csv','.html')]

def checked(path):
    value=read_json(path)
    require(value.get('schema')=='compass.comparison-report/1' and value.get('scope') in ('CHECK','PROJECT'),'ABC_REPORT','Неверный отчёт A/B/C.')
    scenes=value['scene_ids'];expected={(s,t,a) for s in scenes for t in TARGETS for a in ARMS};rows=value['rows'];keys=[(r['scene_id'],r['target'],r['arm_id']) for r in rows]
    require(bool(scenes) and len(scenes)==len(set(scenes)) and (value['scope']!='CHECK' or len(scenes)==4) and len(keys)==len(set(keys)) and set(keys)==expected and value['expected_units']==len(expected),'ABC_REPORT','Неполный или повторный состав отчёта A/B/C.')
    require(value['completed_units']==sum(r['state']=='COMPLETE' for r in rows),'ABC_REPORT','Не совпал счётчик готовых результатов.')
    for arm in ARMS:
        c=value['coverage'][arm];done=sum(r['arm_id']==arm and r['state']=='COMPLETE' for r in rows)
        require(c['expected']==len(scenes)*3 and c['completed']==done and c['complete']==(done==len(scenes)*3),'ABC_REPORT','Не совпала полнота варианта.')
    require(value['primary_C_complete']==value['coverage'][ARMS[2]]['complete'] and value['ABC_complete']==all(c['complete'] for c in value['coverage'].values()),'ABC_REPORT','Не совпала полнота C/A/B.')
    return value

def write_objects(folder,measurements):
    """A streaming per-object table; IDs are namespaced per scene/target/arm."""
    path=Path(folder)/'comparison-objects.csv';temp=path.with_suffix('.writing')
    fields=['scene_id','target','arm_id','instance_id','core_volume_um3','context_volume_um3','observed_complete','anchor_in_core','flags','raw_state','raw_mean_core','raw_J_core','raw_unit','raw_reason']
    with temp.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for descriptor,measurement in measurements:
            for o in measurement['objects']:
                raw=o.get('fluorescence') or {};core=raw.get('core') or {}
                writer.writerow(dict(scene_id=descriptor['scene_id'],target=descriptor['target'],arm_id=descriptor['arm_id'],instance_id=o['id'],core_volume_um3=o['core']['volume_um3'],context_volume_um3=o['context']['volume_um3'],observed_complete=o['observed_complete'],anchor_in_core=o['anchor_in_core'],flags=';'.join(o['flags']),raw_state=raw.get('state'),raw_mean_core=core.get('mean'),raw_J_core=core.get('J_raw'),raw_unit=core.get('unit'),raw_reason=raw.get('reason')))
        f.flush();os.fsync(f.fileno())
    os.replace(temp,path);return path
