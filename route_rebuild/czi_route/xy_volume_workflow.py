"""Small durable CPU workflow; units publish independently and reopen offline."""
import csv,html,io,shutil,time
from contextlib import contextmanager
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,digest,require,relative,new_id
from . import xy_volume_input as inputs,xy_volume_runtime as engine,xy_volume_profiles as profiles
from .transfer_metrics import aggregate_sources

class Held(Exception):
    def __init__(self,state):self.state=state;super().__init__(state)

@contextmanager
def publication_lock(root,write=False):
    import fcntl
    path=Path(root)/'publication.lock'
    if not write and not path.exists():yield;return
    with path.open('a+b' if write else 'rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        try:yield
        finally:fcntl.flock(lock,fcntl.LOCK_UN)

def _copy_tree(source,dest):
    if not dest.exists():shutil.copytree(source,dest,symlinks=False)

def model_origin(root):
    root=Path(root);p=read_json(root/'plan.json');expected=p.get('model_origin_sha256')
    if expected is None:
        require(not (root/'model-origin.json').exists(),'XV_MODEL_ORIGIN_CHANGED','Незарегистрированное происхождение модели.');return None
    value=read_json(engine.checked(root,'model-origin.json',expected))
    require(value['schema']=='compass.xy-volume-model-origin/1' and value['large_weights_copied'] is False,'XV_MODEL_ORIGIN_CHANGED','Неизвестное происхождение модели.')
    for name,h in value['files'].items():engine.checked(root,name,h)
    return value

def attach_model_origin(root,value):
    root=Path(root);p=plan(root)
    require(not (root/'units').exists() and 'model_origin_sha256' not in p,'XV_MODEL_ORIGIN_CHANGED','Происхождение закрепляется до вычислений.')
    atomic_json(root/'model-origin.json',value);p['model_origin_sha256']=file_hash(root/'model-origin.json')
    atomic_json(root/'plan.json',p);atomic_json(root/'plan-commit.json',dict(sha256=file_hash(root/'plan.json')));publish(root)

def create(root,entries,*,project_id,environment,scope='CHECK',maximum_seconds=7200):
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    require(entries and scope in ('CHECK','PROJECT') and 10<=maximum_seconds<=604800,'XV_SCOPE','Нужен полный непустой roster.')
    rows=[];keys=set()
    for entry in entries:
        row={k:entry[k] for k in ('scene_id','target','mode','method')};key=digest(row);require(key not in keys,'XV_DUPLICATE','Повтор scene/target/mode/method.');keys.add(key);row.update(key=key,blockers=entry.get('blockers',[]))
        if entry.get('input'):
            src=Path(entry['input']);v=inputs.read(src,arrays=False)
            require(v['project_id']==project_id and v['environment_kind']==environment and v['scene_id']==row['scene_id'] and v['target']==row['target'] and v['provenance']['mode']==row['mode'],'XV_PROJECT_BINDING','Чужой XY input в плане.')
            name='inputs/'+file_hash(src);_copy_tree(src.parent,root/name);row.update(input=name+'/input.json',input_sha256=file_hash(src))
            from .xy_qc_diagnostics import copy_source
            copy_source(src,root/row['input'])
        else:row['blockers'].append('WAIT_XY_PREDICTION')
        if entry.get('profile'):
            p=entry['profile'];profiles.validate(p);require(p['method']==row['method'] and p['environment_kind']==environment,'XV_PROFILE','Чужой method/environment profile.')
            name='profiles/'+digest(p)+'.json';atomic_json(root/name,p);row.update(profile=name,profile_sha256=digest(p))
        else:row['blockers'].append('BLOCKED_ASSEMBLY_PROFILE')
        if entry.get('GT'):
            src=Path(entry['GT']);name='references/'+file_hash(src);_copy_tree(src.parent,root/name);row.update(GT=name+'/reference.json',GT_sha256=file_hash(src))
        row['blockers']=sorted(set(row['blockers']));rows.append(row)
    if scope=='CHECK':
        for t,m,h in {(r['target'],r['mode'],r['method']) for r in rows}:
            require(len({r['scene_id'] for r in rows if (r['target'],r['mode'],r['method'])==(t,m,h)})==4,'XV_ROSTER','План CHECK сохраняет все четыре сцены, включая отсутствующие.')
    plan=dict(schema='compass.xy-volume-plan/1',report_policy='PROJECT_GT_OPTIONAL_V1',run_id=new_id(),project_id=project_id,environment_kind=environment,scope=scope,biological_n=1,units=rows,auto_assembly=False,maximum_seconds=maximum_seconds,
        recipe_sha256=profiles.RECIPE_SHA,CHECK_used_to_select=False,prior_CHECK_exposure=['ARCHIVED_BASE_CHECK_EXPOSURE'])
    atomic_json(root/'plan.json',plan);atomic_json(root/'plan-commit.json',dict(sha256=file_hash(root/'plan.json')))
    atomic_json(root/'control.json',dict(intent='RUN'));atomic_json(root/'receive-control.json',dict(intent='RUN'));atomic_json(root/'state.json',dict(state='READY',completed=0,expected=len(rows)))
    publish(root);return root

def plan(root,*,verification=None):
    root=Path(root);v=read_json(root/'plan.json');require(v['schema']=='compass.xy-volume-plan/1' and read_json(root/'plan-commit.json')==dict(sha256=file_hash(root/'plan.json')),'XV_PLAN_CHANGED','Изменился frozen assembly plan.')
    if v.get('assembly_selection'):
        from .xy_volume_selection import read_set
        ref=v['assembly_selection'];selected=read_set(engine.checked(root,ref['file'],ref['sha256']))
        require(selected['project_id']==v['project_id'] and selected['environment_kind']==v['environment_kind'] and all(r['target'] in selected['selected'] and r['method']==selected['selected'][r['target']]['method'] for r in v['units']),'XV_AUTO_SET_CHANGED','План расходится с замороженными методами каналов.')
    for r in v['units']:
        resolution=root/'resolutions'/(r['key']+'.json')
        if resolution.exists():
            z=read_json(resolution);require(z['schema']=='compass.xy-volume-input-resolution/1' and z['original_row_sha256']==digest(r) and z['prediction_roster_sha256']==file_hash(root/'prediction-roster.json'),'XV_PREDICTION_CHANGED','Изменён разрешённый missing-XY intent.')
            source=inputs.read(engine.checked(root,z['input'],z['input_sha256']),False,verification=verification)
            require(source['project_id']==v['project_id'] and all(source[k]==r[k] for k in ('scene_id','target')) and source['provenance']['mode']==r['mode'],'XV_PREDICTION_CHANGED','Получен чужой XY input.')
            roster=read_json(root/'prediction-roster.json')
            if roster.get('input_contract')=='FROZEN_IMAGE_MODEL_V1':
                from .xy_volume_project import prediction_binding,frozen_image
                expected=next(x for x in roster['rows'] if x['scene_id']==r['scene_id'] and x['target']==r['target'])
                prediction_binding(frozen_image(root,expected),source,expected['model']['checkpoint_sha256'])
            r.update(input=z['input'],input_sha256=z['input_sha256'],blockers=[x for x in r['blockers'] if x!='WAIT_XY_PREDICTION'])
        for n in ('input','GT'):
            if n in r:engine.checked(root,r[n],r[n+'_sha256'])
        if 'profile' in r:require(digest(read_json(root/relative(r['profile'])))==r['profile_sha256'],'XV_PROFILE_CHANGED','Изменён профиль плана.')
    return v

def control(root,intent):
    require(intent in ('RUN','PAUSE','CANCEL'),'XV_CONTROL','Неизвестное действие.')
    old=read_json(Path(root)/'control.json')['intent'];require(old!='CANCEL' or intent=='CANCEL','XV_CANCELLED','Отменённый запуск не возобновляется; создайте новый план.')
    atomic_json(Path(root)/'control.json',dict(intent=intent))

def clear_error(root,key):
    """Recovery clears the current banner while preserving the original failure."""
    path=Path(root)/'errors'/(key+'.json')
    if path.exists():
        archived=Path(root)/'errors-history'/key/(file_hash(path)+'.json');archived.parent.mkdir(parents=True,exist_ok=True)
        if archived.exists():require(archived.read_bytes()==path.read_bytes(),'XV_CHANGED','Изменена история ошибок.');path.unlink()
        else:path.replace(archived)

def remaining_budget(root,*,context=None):
    if context is not None:return context.remaining()
    root=Path(root);seconds=plan(root)['maximum_seconds'];path=root/'auto-budget.json'
    if path.exists():seconds=int(read_json(path)['deadline_utc']-time.time())
    require(seconds>=10,'XV_AUTO_LIMIT','В общем бюджете осталось меньше10секунд, необходимых серверной операции.')
    return seconds

def sync_auto_budget(root):
    root=Path(root);path=root/'auto-budget.json'
    if not path.exists():return False
    if int(read_json(path)['deadline_utc']-time.time())<=0 and read_json(root/'control.json')['intent']=='RUN':control(root,'PAUSE')
    return True

def run(root,*,python=None,xy_python=None,progress=lambda **kw:None,external_boundary=lambda:None):
    import fcntl
    root=Path(root);p=plan(root);start=time.monotonic()
    with (root/'writer.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XV_WRITER','Этот запуск уже исполняется.')
        def boundary():
            external_boundary()
            intent=read_json(root/'control.json')['intent']
            if intent!='RUN':raise Held('PAUSED' if intent=='PAUSE' else 'CANCELLED')
            if (root/'auto-budget.json').exists():
                if int(read_json(root/'auto-budget.json')['deadline_utc']-time.time())<=0:raise Held('PAUSED_LIMIT')
            elif time.monotonic()-start>p['maximum_seconds']:raise Held('PAUSED_LIMIT')
        try:
            boundary();atomic_json(root/'state.json',dict(state='RUNNING',completed=0,expected=len(p['units'])))
            for ordinal,row in enumerate(p['units']):
                boundary()
                try:
                    if row['blockers']==['WAIT_XY_PREDICTION'] and (root/'prediction-roster.json').exists():
                        from .xy_volume_project import resolve_prediction
                        resolve_prediction(root,row,python=xy_python or str(Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'),boundary=boundary,progress=progress)
                        p=plan(root);row=next(x for x in p['units'] if x['key']==row['key'])
                    elif (root/'resolutions'/(row['key']+'.json')).exists():row=next(x for x in plan(root)['units'] if x['key']==row['key'])
                except Held:raise
                except Exception as e:
                    publish_change(root,lambda:atomic_json(root/'errors'/(row['key']+'.json'),dict(code=getattr(e,'code',type(e).__name__),message=str(e))));continue
                if row['blockers']:continue
                folder=root/'units'/row['key']
                def update(**v):
                    data=dict(v,scene_id=row['scene_id'],target=row['target'],method=row['method'],ordinal=ordinal,expected=len(p['units']),elapsed_seconds=time.monotonic()-start)
                    atomic_json(root/'progress.json',data);progress(**data)
                try:
                    def publish_unit(fn):
                        def change():fn();clear_error(root,row['key'])
                        return publish_change(root,change)
                    u=engine.assemble(root/row['input'],read_json(root/row['profile']),folder,python=python,boundary=boundary,progress=update,publish_commit=publish_unit)
                    if (root/'errors'/(row['key']+'.json')).exists():publish_change(root,lambda:clear_error(root,row['key']))
                    if row.get('GT') and u['state']=='COMPLETE':
                        from .xy_volume_check import evaluate
                        ev=folder/'evaluations'/row['GT_sha256'];evaluate(folder/'unit.json',root/row['GT'],ev)
                        publish_change(root,lambda:atomic_json(folder/'evaluation-pointer.json',dict(file=str((ev/'evaluation.json').relative_to(root)),sha256=file_hash(ev/'evaluation.json'))))
                except Held:raise
                except Exception as e:
                    publish_change(root,lambda:atomic_json(root/'errors'/(row['key']+'.json'),dict(code=getattr(e,'code',type(e).__name__),message=str(e))))
                publish(root)
            result=publish(root)
            state='PARTIAL' if result['completed_units']!=result['expected_units'] else 'COMPLETE' if result['evaluated_units']==result['expected_units'] else 'WAIT_GT' if p['scope']=='CHECK' else 'MASKS_READY'
        except Held as held:state=held.state
        final=publish(root);atomic_json(root/'state.json',dict(state=state,completed=final['completed_units'],expected=final['expected_units'],evaluated=final['evaluated_units']));return final

def compose(root,*,verification=None,strict=False):
    root=Path(root);p=plan(root,verification=None if strict else verification);rows=[]
    for r in p['units']:
        row={k:r[k] for k in ('key','scene_id','target','mode','method')};path=root/'units'/r['key']/'unit.json'
        row.update(state='BLOCKED' if r['blockers'] else 'WAIT_XY_3D',reason=', '.join(r['blockers']) or None,unit=None,evaluation=None,metrics=None)
        if (path.parent/'commit.json').is_file():
            u=engine.read(path,strict=strict);unit_binding(p,r,u)
            row.update(state='MASKS_READY' if u['state']=='COMPLETE' else u['state'],reason=None,unit=str(path.relative_to(root)),unit_sha256=file_hash(path),profile_sha256=u['binding']['profile_sha256'],input_sha256=u['binding']['input_sha256'],objects=u['object_count_core'],ambiguous=u['ambiguous_links'])
            neutral=inputs.read(path.parent/'input/input.json',False,verification=verification,strict=strict);row['model_input_sha256']=neutral['provenance']['model_input_sha256'];row['model_runtime']=neutral['provenance']['model_runtime'];row['grid']=u['grid']
            pointer=path.parent/'evaluation-pointer.json'
            if pointer.exists():
                from .xy_volume_check import read_evaluation
                ep=read_json(pointer);e=read_evaluation(engine.checked(root,ep['file'],ep['sha256']),path)
                row.update(state='COMPLETE',evaluation=ep['file'],evaluation_sha256=ep['sha256'],metrics=e['metrics'])
                from .xy_volume_check import reference_identity
                row['GT_identity']=reference_identity(read_json((root/ep['file']).parent/'reference/reference.json'))
            elif u['state']=='COMPLETE':row['reason']=None if p['scope']=='PROJECT' and p.get('report_policy')=='PROJECT_GT_OPTIONAL_V1' and not r.get('GT') else 'WAIT_GT' if not r.get('GT') else 'WAIT_EVALUATION'
        error=root/'errors'/(r['key']+'.json')
        if error.exists() and row['unit'] is None:
            e=read_json(error);state='UNSUPPORTED' if e['code']=='USEG_UNSUPPORTED_FOREGROUND' else e.get('state') if e.get('state') in ('BLOCKED','CANCELLED') else 'FAILED';row.update(state=state,reason=e['code']+': '+e['message'])
        elif error.exists() and row['metrics'] is None:row.update(reason=read_json(error)['code']+': '+read_json(error)['message'])
        rows.append(row)
    summaries=[]
    for target,mode,method in sorted({(r['target'],r['mode'],r['method']) for r in rows}):
        group=[r for r in rows if (r['target'],r['mode'],r['method'])==(target,mode,method)]
        scores=[dict(source_id=r['scene_id'],state='COMPLETE',metrics=r['metrics']) for r in group if r['metrics'] is not None]
        summary=dict(target=target,mode=mode,method=method,**aggregate_sources(scores,[r['scene_id'] for r in group]))
        for key in ('AP50','AP75'):
            values=[r['metrics']['metrics'][key]['value'] for r in group if r['metrics'] and r['metrics']['metrics'][key]['value'] is not None]
            import statistics
            summary['metrics'][key].update(available_minimum=min(values) if values else None,available_median=statistics.median(values) if values else None,numeric_stacks=len(values))
        summaries.append(summary)
    pairs=[]
    for r in rows:
        if r['metrics'] is None:continue
        for b in rows:
            if b['metrics'] is None or r['scene_id']!=b['scene_id'] or r['target']!=b['target']:continue
            compatible=r['GT_identity']==b['GT_identity'] and r['grid']==b['grid']
            same_image=compatible and r['model_input_sha256']==b['model_input_sha256']
            kind='MODEL_EFFECT' if same_image and r['mode']!='BASE' and b['mode']=='BASE' and r['method']==b['method'] and r['profile_sha256']==b['profile_sha256'] else 'METHOD_EFFECT' if compatible and r['mode']==b['mode'] and r['method']>b['method'] and r['input_sha256']==b['input_sha256'] else None
            if kind:
                delta={k:r['metrics']['metrics'][k]['value']-b['metrics']['metrics'][k]['value'] if r['metrics']['metrics'][k]['value'] is not None and b['metrics']['metrics'][k]['value'] is not None else None for k in ('AP50','AP75')}
                pairs.append(dict(kind=kind,scene_id=r['scene_id'],target=r['target'],mode=r['mode'],reference_mode=b['mode'],method=r['method'],reference_method=b['method'],first=r['key'],reference=b['key'],delta=delta,
                    runtime_state='MATCHED' if r['model_runtime']==b['model_runtime'] and r['model_runtime']['state']!='UNKNOWN' else 'UNQUALIFIED_RUNTIME_COMPARISON'))
    paired_groups=[]
    for key in sorted({(r['kind'],r['target'],r['mode'],r['reference_mode'],r['method'],r['reference_method']) for r in pairs}):
        group=[r for r in pairs if (r['kind'],r['target'],r['mode'],r['reference_mode'],r['method'],r['reference_method'])==key];expected=4 if p['scope']=='CHECK' else len({r['scene_id'] for r in rows});metrics={}
        for metric in ('AP50','AP75'):
            values=[r['delta'][metric] for r in group if r['delta'][metric] is not None];metrics[metric]=dict(full_mean=sum(values)/expected if expected and len(values)==expected else None,available_mean=sum(values)/len(values) if values else None,numeric=len(values),expected=expected)
        paired_groups.append(dict(zip(('kind','target','mode','reference_mode','method','reference_method'),key),metrics=metrics))
    return dict(schema='compass.xy-volume-report/1',plan_sha256=file_hash(root/'plan.json'),project_id=p['project_id'],environment_kind=p['environment_kind'],scope=p['scope'],rows=rows,summaries=summaries,paired=pairs,paired_summaries=paired_groups,
        model_origin=model_origin(root),
        expected_units=len(rows),completed_units=sum(r['unit'] is not None and r['state']!='PARTIAL_SOLUTION' for r in rows),evaluated_units=sum(r['metrics'] is not None for r in rows),biological_n=1,scientific_qualification=False,CHECK_used_to_select=False,
        GT_bias='PREPARED_MODEL_ASSISTED_REFERENCE_NOT_BLINDED_RAW_GT' if p['environment_kind']=='REAL' else 'SYNTHETIC_ANALYTICAL_REFERENCE',prior_CHECK_exposure=p['prior_CHECK_exposure'])

def unit_binding(plan,row,unit):
    """A valid artifact is not necessarily the generation admitted by this plan."""
    require(not row['blockers'] and all(unit[k]==row[k] for k in ('scene_id','target','mode','method'))
        and all(unit[k]==plan[k] for k in ('project_id','environment_kind'))
        and unit['binding']['input_sha256']==row.get('input_sha256')
        and unit['binding']['profile_sha256']==row.get('profile_sha256')
        and unit['binding']['calibration_only'] is False,
        'XV_UNIT_BINDING','Объём не совпал с исходными XY, профилем или проектом замороженного плана.')
    return unit

def formats(v):
    out=io.StringIO();writer=csv.writer(out,lineterminator='\n');cols=('scene_id','target','mode','method','state','reason','objects','AP50','AP75','TP50','FP50','FN50','precision50','recall50','AP50_reason','N_GT','count_error','split_GT','merge_pred','VI_split_bits','VI_merge_bits','core_volume_um3');writer.writerow(cols)
    short=cols[:9];cells=[]
    for r in v['rows']:
        a=dict(r,**{k:r['metrics']['metrics'][k]['value'] if r['metrics'] else None for k in ('AP50','AP75')})
        if r['metrics']:
            m=r['metrics'];p=m['metrics']['AP50'];a.update(TP50=p['TP'],FP50=p['FP'],FN50=p['FN'],precision50=p['precision'],recall50=p['recall'],AP50_reason=p['reason'],N_GT=m['N_GT'],count_error=m['count_error'],split_GT=m['topology']['N_split_GT'],merge_pred=m['topology']['N_merge_pred'],VI_split_bits=m['topology']['VI_split_bits'],VI_merge_bits=m['topology']['VI_merge_bits'],core_volume_um3=m['core_volume_um3'])
        writer.writerow([a.get(k) for k in cols]);cells.append('<tr>'+''.join('<td>'+html.escape(str(a.get(k) if a.get(k) is not None else '—'))+'</td>' for k in short)+'</tr>')
    summary=io.StringIO();sw=csv.writer(summary,lineterminator='\n');head=['target','mode','method','metric','expected','numeric','positive_macro','minimum','median','all_stack_micro','reason'];sw.writerow(head);summary_cells=[]
    for row in v['summaries']:
        for metric,m in row['metrics'].items():
            values=[row['target'],row['mode'],row['method'],metric,row['expected_sources'],m['numeric_stacks'],m['positive_stack_macro'],m['available_minimum'],m['available_median'],m['value'],m['reason']];sw.writerow(values);summary_cells.append('<tr>'+''.join('<td>'+html.escape(str(x) if x is not None else '—')+'</td>' for x in values)+'</tr>')
    page='<meta charset="utf-8"><style>body{font:16px sans-serif;margin:24px}td,th{padding:6px;border:1px solid #aaa}table{border-collapse:collapse}</style><h2>Сборка 3D из XY</h2><p>'+str(v['completed_units'])+'/'+str(v['expected_units'])+' объёмов; 3D GT: '+str(v['evaluated_units'])+'. Biological n = 1. Объекты и слои не являются биологическими репликами. µm³ — voxel occupancy модели, не измеренная ткань.</p><p>'+html.escape(v['GT_bias'])+'; научная квалификация не присвоена. AP пустой GT не равен1; пропуски не считаются нулём. Полный micro требует весь roster.</p><h3>3D macro / micro и полнота</h3><table><tr>'+''.join('<th>'+k+'</th>' for k in head)+'</tr>'+''.join(summary_cells)+'</table><h3>Отдельные объёмы</h3><table><tr>'+''.join('<th>'+k+'</th>' for k in short)+'</tr>'+''.join(cells)+'</table><h3>Раздельные эффекты модели и метода</h3><pre>'+html.escape(__import__('json').dumps(v['paired_summaries'],ensure_ascii=False,indent=2,sort_keys=True))+'</pre><p>Все TP/FP/FN, split/merge, VI, отрицательные стеки и причины: report.json и report.csv. Неподтверждённый legacy inference runtime отмечен отдельно в paired rows.</p>'
    return {'report.csv':out.getvalue(),'report-summary.csv':summary.getvalue(),'report.html':page}

def publish_change(root,change=lambda:None,*,verification=None):
    root=Path(root)
    with publication_lock(root,True):
        change()
        v=compose(root,verification=verification);atomic_json(root/'report.json',v)
        for n,text in formats(v).items():
            p=root/('.'+n+'.writing');p.write_text(text);p.replace(root/n)
        atomic_json(root/'report-commit.json',dict(schema='compass.xy-volume-report-commit/1',files={n:file_hash(root/n) for n in ('report.json','report.csv','report-summary.csv','report.html')}));return v

def publish(root):return publish_change(root)

def read_report(path,*,strict=False,verification=None):
    path=Path(path);root=path.parent
    with publication_lock(root):
        journal=root/'publication-journal.json'
        require(not journal.exists() or read_json(journal).get('state')=='COMMITTED','XV_PUBLICATION_RECOVERING','Публикация не завершена; сначала сверка той же партии.')
        v=read_json(path);commit=read_json(root/'report-commit.json')
        for n,h in commit['files'].items():engine.checked(root,n,h)
        require(set(commit['files'])=={'report.json','report.csv','report-summary.csv','report.html'} and v==compose(root,strict=strict,verification=None if strict else verification),'XV_REPORT_CHANGED','Отчёт не совпал с проверенными units/denominator.')
        require(all((root/n).read_bytes()==text.encode() for n,text in formats(v).items()),'XV_REPORT_CHANGED','Изменены представления отчёта.')
        return v

def accept(root):
    root=Path(root);r=read_report(root/'report.json');v=dict(schema='compass.xy-volume-acceptance/1',report_sha256=file_hash(root/'report.json'),plan_sha256=r['plan_sha256'],completed=r['completed_units'],expected=r['expected_units'],state='RECEIVED_VERIFIED',project_DB_changed=False)
    atomic_json(root/'acceptance.json',v);return v
