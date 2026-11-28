"""Post-final CHECK only. Partial results retain the full four-stack denominator."""
import csv,html,io
from pathlib import Path
import numpy as np
from .core import atomic_json,atomic_bytes,file_hash
from .remote_contracts import read_json,digest,require
from .xy_protocol import PROFILE
from .xy_metrics import evaluate,aggregate

def checked_unit(path):
    path=Path(path);value=read_json(path);commit=read_json(path.parent/'result-commit.json')
    require(commit==dict(schema='compass.xy-check-unit-commit/1',sha256=file_hash(path),binding_sha256=digest(value['binding'])),
        'XY_CHECK_CHANGED','Изменён отчёт CHECK или его commit.')
    from .remote_contracts import relative
    for name,h in value['files'].items():require(file_hash(path.parent/relative(name))==h,'XY_CHECK_CHANGED','Изменён CHECK файл.')
    return value

def expected_sources(root,plan):
    if plan['environment_kind']=='SYNTHETIC':return ['SYNTH_XY_CHECK_'+str(i) for i in range(4)]
    if not plan.get('check_sha256'):return ['MISSING_CHECK_'+str(i) for i in range(4)]
    paths=[Path(root)/'inputs/check/input.json']
    if plan.get('check_input'):paths.append(Path(plan['check_input']))
    path=next((p for p in paths if p.is_file() and file_hash(p)==plan['check_sha256']),None)
    require(path is not None,'XY_CHECK_ROSTER_UNAVAILABLE','Для проверки архивного отчёта нужен исходный frozen CHECK manifest.')
    value=read_json(path);ids=[s['scene_key'] for s in value['sources']]
    require(value['project_id']==plan['project_id'] and len(ids)==len(set(ids))==4,'XY_CHECK_ROSTER','Не совпал frozen CHECK roster.')
    return ids

def compose_report(plan,rows,base_rows,expected):
    by_target={t:aggregate([r for r in rows if r['target']==t],expected) for t in plan['targets']}
    report=dict(schema='compass.xy-check-report/1',project_id=plan['project_id'],mode=plan['mode'],targets=by_target,rows=rows,
        completed_units=len(rows),expected_units=4*len(plan['targets']),completed_planes=9*len(rows),expected_planes=36*len(plan['targets']),
        environment_kind=plan['environment_kind'],space='ACQUIRED_CORE_XY_2D',biological_n=1,CHECK_tuning=False,scientific_qualification=False,
        GT_bias='SYNTHETIC_ANALYTICAL_REFERENCE' if plan['environment_kind']=='SYNTHETIC' else 'PREPARED_MODEL_ASSISTED_REFERENCE_NOT_BLINDED_RAW_GT')
    report['base_rows']=base_rows;report['completed_base_planes']=9*len(base_rows);report['paired_deltas']={}
    for target in plan['targets']:
        pairs=[]
        for row in rows:
            if row['target']!=target:continue
            base=next((b for b in base_rows if b['target']==target and b['scene_id']==row['scene_id']),None)
            if base and base['geometry']==row['geometry']:
                pairs.append(dict(scene_id=row['scene_id'],**{k:row['metrics'][k]-base['metrics'][k] if row['metrics'][k] is not None and base['metrics'][k] is not None else None for k in ('AP50','AP75')}))
        report['paired_deltas'][target]=dict(expected_pairs=4,pairs=pairs,units='FRACTION',full_mean={k:sum(p[k] for p in pairs)/4 if len(pairs)==4 and all(p[k] is not None for p in pairs) else None for k in ('AP50','AP75')})
    report['expected_sources']=expected
    return report

def render_formats(report):
    rows=report['rows'];base_rows=report.get('base_rows',[]);by_target=report['targets'];plan=report;formats={}
    stream=io.StringIO();writer=csv.writer(stream);writer.writerow(['scene','target','mode','variant','AP50','AP75','TP50','FP50','FN50','count_error','split_candidates','merge_candidates','space'])
    cells=[]
    for row in rows:
        m=row['metrics'];writer.writerow([row['scene_id'],row['target'],row['mode'],'FT',m['AP50'],m['AP75'],*[m['metrics']['AP50'][k] for k in ('TP','FP','FN')],m['count_error'],m['split_candidates'],m['merge_candidates'],report['space']])
        cells.append('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in [row['scene_name'],row['target'],m['AP50'],m['AP75'],m['count_error']])+'</tr>')
    for row in base_rows:
        m=row['metrics'];writer.writerow([row['scene_id'],row['target'],row['mode'],'BASE',m['AP50'],m['AP75'],*[m['metrics']['AP50'][k] for k in ('TP','FP','FN')],m['count_error'],m['split_candidates'],m['merge_candidates'],report['space']])
    formats['check-report.csv']=stream.getvalue().encode('utf-8-sig')
    summary=io.StringIO();sw=csv.writer(summary);sw.writerow(['target','metric','expected_stacks','completed_stacks','numeric_stacks','full_mean','available_mean','minimum','median','pooled_micro','delta_to_base_full4','units'])
    summary_html=[]
    def show(v):return 'Нет полной оценки' if v is None else f'{100*v:.2f}%'
    for target,total in by_target.items():
        for key,m in total['metrics'].items():
            sw.writerow([target,key,4,total['completed_stacks'],m['numeric_stacks'],m['full_mean'],m['available_mean'],m['minimum'],m['median'],m['micro'],report['paired_deltas'][target]['full_mean'][key],'FRACTION'])
            summary_html.append('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in [target,key,str(m['numeric_stacks'])+'/4',show(m['full_mean']),show(m['available_mean']),show(m['minimum']),show(m['median']),show(m['micro'])])+'</tr>')
    formats['check-summary.csv']=summary.getvalue().encode('utf-8-sig')
    delta=''.join('<p>'+html.escape(target)+': ΔAP50 к base на том же W = '+('нет полного сравнения4 CHECK' if v['full_mean']['AP50'] is None else f"{100*v['full_mean']['AP50']:+.2f} п.п.")+'</p>' for target,v in report['paired_deltas'].items())
    scope='Искусственные данные для проверки маршрута; Cellpose не выполнялся.' if plan['environment_kind']=='SYNTHETIC' else 'Один биообразец, n=1. GT исправлена на обработанном виде с модельными подсказками.'
    text='<meta charset="utf-8"><style>body{font:16px sans-serif;max-width:1100px;margin:24px}td,th{padding:6px;border:1px solid #ccc}table{border-collapse:collapse}</style><h2>XY-2D · CHECK</h2><p>'+scope+'</p><p>'+str(len(rows))+'/'+str(report['expected_units'])+' стеков/каналов; '+str(report['completed_planes'])+'/'+str(report['expected_planes'])+' XY. Дополнительно base control: '+str(report['completed_base_planes'])+' XY. Шкала acquired XY; межслойных 3D IDs нет. Сумма 2D объектов не является числом целых клеток.</p><table><tr><th>Канал</th><th>Метрика</th><th>Оценено</th><th>Среднее 4 CHECK</th><th>Доступное среднее</th><th>Минимум</th><th>Медиана</th><th>Pooled micro</th></tr>'+''.join(summary_html)+'</table><h3>Отдельные CHECK</h3><table><tr><th>CHECK</th><th>Канал</th><th>AP50</th><th>AP75</th><th>Ошибка числа 2D</th></tr>'+''.join(cells)+'</table>'+delta+'<p>CHECK не выбирает параметры. Научная квалификация не присвоена. Полная оценка при неполном составе отсутствует.</p>'
    formats['check-report.html']=text.encode();return formats

def _validated_rows(root,plan,values,variant,expected):
    from .remote_receive import safe_path
    from .core import MODEL_SHA256
    rows=[];seen=set()
    for row in values:
        require(row['target'] in plan['targets'] and row['scene_id'] in expected and (row['target'],row['scene_id']) not in seen,
            'XY_REPORT_CHANGED','Повторная/чужая сцена или канал в отчёте.')
        seen.add((row['target'],row['scene_id']))
        directory=('checks/' if variant=='FT' else 'controls/base/')+row['target']+'/'+row['scene_id']
        require(row['relative_directory']==directory,'XY_REPORT_CHANGED','Изменён путь единицы CHECK.')
        unit=checked_unit(safe_path(root,directory+'/result.json'))
        require(unit=={k:v for k,v in row.items() if k!='relative_directory'} and unit['mode']==plan['mode']
            and unit['environment_kind']==plan['environment_kind'] and unit.get('variant')==variant
            and unit['space']=='ACQUIRED_CORE_XY_2D' and len(unit['geometry']['source_z'])==9
            and unit['geometry']['source_z']==sorted(set(unit['geometry']['source_z']))
            and unit['metrics']['space']=='ACQUIRED_CORE_XY_2D' and len(unit['metrics']['planes'])==9
            and unit['binding']['project_id']==plan['project_id'] and unit['binding']['source_hash']==plan['source_hash']
            and unit['binding']['profile_sha256']==plan['profile_sha256'] and unit['binding']['check_sha256']==plan.get('check_sha256')
            and unit['binding']['variant']==variant and unit['binding']['target']==unit['target']
            and (variant!='BASE' or unit['binding']['weights']==MODEL_SHA256),
            'XY_REPORT_CHANGED','Отчёт не совпал с hash-проверенными масками и планом.')
        rows.append(row)
    return rows

from contextlib import contextmanager
@contextmanager
def publication_lock(root,write=False):
    import fcntl
    path=Path(root)/'check-report.lock'
    if not write and not path.exists():yield;return
    with path.open('a+b' if write else 'rb') as f:
        fcntl.flock(f,fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield

def read_report(path):
    path=Path(path);root=path.parent
    with publication_lock(root):
        value=read_json(path);plan=read_json(root/'launch-plan.json');expected=expected_sources(root,plan)
        require(value.get('schema')=='compass.xy-check-report/1','XY_REPORT_CHANGED','Неизвестный XY отчёт.')
        rows=_validated_rows(root,plan,value['rows'],'FT',expected)
        base=_validated_rows(root,plan,value.get('base_rows',[]),'BASE',expected)
        canonical=compose_report(plan,rows,base,expected)
        if 'expected_sources' not in value:canonical.pop('expected_sources') # Exact legacy0.1 readback.
        require(value==canonical,'XY_REPORT_CHANGED','Итоговые метрики или знаменатели не воспроизводятся из committed CHECK.')
        formats=render_formats(canonical)
        for name,data in formats.items():
            require((root/name).is_file() and (root/name).read_bytes()==data,'XY_REPORT_FORMAT_CHANGED',
                'Представления отчёта не совпадают с проверенными метриками. Восстановите отчёт по сохранённым CHECK.')
        commit=root/'check-report-commit.json'
        if commit.exists():
            hashes={name:file_hash(root/name) for name in ('check-report.json',*formats)}
            require(read_json(commit)==dict(schema='compass.xy-report-publication/1',files=hashes,plan_sha256=digest(plan)),
                'XY_REPORT_PUBLICATION_CHANGED','Публикация отчёта не завершена либо изменилась. Восстановите её по committed CHECK.')
        return canonical

def run(root,plan,backend,target,boundary=lambda:None,progress=lambda **kw:None,*,source_filter=None,variant='FT'):
    from .xy_models import validate_collection
    from .full_route_data import save_npz
    root=Path(root);models=validate_collection(root/'model-collection.json',project_id=plan['project_id'],environment=plan['environment_kind'])
    require(target in models['models'],'XY_MODEL_REQUIRED','Финальная модель канала не принята.')
    require(variant in ('FT','BASE'),'XY_VARIANT','Чужой XY вариант.')
    entry=models['models'][target];check=(root/'checks'/target) if variant=='FT' else root/'controls/base'/target;check.mkdir(parents=True,exist_ok=True)
    if plan['environment_kind']=='REAL':
        from .xy_data import validate,volume
        inputs=validate(plan['check_input'],'CHECK');require(inputs['project_id']==plan['project_id'] and target in inputs['targets'],'XY_CHECK_PROJECT','CHECK другого проекта/канала.')
        train_ids=plan.get('source_TRAIN') or [s['scene_key'] for s in read_json(plan['input_manifest'])['sources']]
        require(not set(train_ids)&{s['scene_key'] for s in inputs['sources']},'CHECK_TRAINING_FORBIDDEN','TRAIN вошёл в CHECK.')
        sources=inputs['sources']
    else:sources=[dict(scene_key='SYNTH_XY_CHECK_'+str(i),scene_name='CHECK '+str(i+1)) for i in range(4)]
    from .core import MODEL_SHA256
    binding=dict(project_id=plan['project_id'],target=target,mode=plan['mode'],variant=variant,weights=entry['checkpoint_sha256'] if variant=='FT' else MODEL_SHA256,profile_sha256=digest(PROFILE),
        check_sha256=plan.get('check_sha256'),environment=plan['environment_kind'],source_hash=plan['source_hash'])
    key=digest(binding);intent=check/'intent.json'
    if intent.exists():require(read_json(intent)['key']==key,'XY_CHECK_CHANGED','CHECK уже привязан к другой редакции.')
    else:atomic_json(intent,dict(state='QUEUED',key=key,binding=binding,CHECK_tuning=False))
    if variant=='FT':backend.open_weights(root/entry['checkpoint_file'],entry['checkpoint_sha256'])
    elif plan['environment_kind']=='REAL':backend.open_weights(plan['base_checkpoint'],MODEL_SHA256)
    else:backend.loaded_update=0
    try:
        if source_filter is not None:
            require(source_filter in {s['scene_key'] for s in sources},'XY_CHECK_ROSTER','Чужая CHECK сцена.')
            sources=[s for s in sources if s['scene_key']==source_filter]
        for index,source in enumerate(sources):
            boundary();folder=check/source['scene_key'];folder.mkdir(exist_ok=True);report=folder/'result.json'
            if report.exists():
                if not (folder/'result-commit.json').exists():
                    old=read_json(report);require(old['binding']==binding,'XY_CHECK_CHANGED','Изменена незавершённая единица CHECK.')
                    for n,h in old['files'].items():require(file_hash(folder/n)==h,'XY_CHECK_CHANGED','Изменён незавершённый CHECK файл.')
                    with np.load(folder/'preview.npz',allow_pickle=False) as a:score=evaluate(a['truth'],a['labels'],a['support'],old['geometry']['spacing_zyx_um'][1:])
                    require(score==old['metrics'],'XY_CHECK_CHANGED','Не воспроизводится незавершённая метрика.')
                    atomic_json(folder/'result-commit.json',dict(schema='compass.xy-check-unit-commit/1',sha256=file_hash(report),binding_sha256=digest(binding)))
                old=checked_unit(report);require(old['binding']==binding,'XY_CHECK_CHANGED','Изменена единица CHECK.')
                continue
            if plan['environment_kind']=='REAL':image,truth,support,geometry=volume(plan['check_input'],source,target,release=True)
            else:
                image,truth,support=backend.phantom(source['scene_key'],target)
                geometry=dict(source_z=list(range(9)),spacing_zyx_um=[2.,1.,1.],GT_snapshot_sha256=digest(dict(fixture=source['scene_key'],target=target)))
            progress(stage='CHECK_STACK_STARTED',target=target,source=source['scene_key'],variant=variant,completed=0,total=9)
            labels=backend.prediction(image,folder/'planes',source['scene_key'],source_z=geometry['source_z']);metrics=evaluate(truth,labels,support,geometry['spacing_zyx_um'][1:])
            save_npz(folder/'preview.npz',dict(image=image,labels=labels,truth=truth,support=support))
            value=dict(schema='compass.xy-check-unit/1',binding=binding,scene_id=source['scene_key'],scene_name=source['scene_name'],
                target=target,mode=plan['mode'],variant=variant,metrics=metrics,geometry=geometry,files={'preview.npz':file_hash(folder/'preview.npz')},
                space='ACQUIRED_CORE_XY_2D',scientific_qualification=False,environment_kind=plan['environment_kind'])
            if plan['environment_kind']=='REAL':value['inference_runtime']=dict(state='KNOWN',runtime=backend.runtime)
            atomic_json(report,value);atomic_json(folder/'result-commit.json',dict(schema='compass.xy-check-unit-commit/1',sha256=file_hash(report),binding_sha256=digest(binding)))
            progress(stage='CHECK_STACK_COMMITTED',target=target,source=source['scene_key'],variant=variant,completed=index+1,total=len(sources))
        atomic_json(intent,dict(state='COMPLETE',key=key,binding=binding,CHECK_tuning=False))
    finally:backend.close()
    return report_all(root,plan)

def report_all(root,plan):
    root=Path(root);expected=expected_sources(root,plan)
    with publication_lock(root,write=True):
        groups=[]
        for prefix,variant in [('checks','FT'),('controls/base','BASE')]:
            rows=[]
            for target in plan['targets']:
                for path in sorted((root/prefix/target).glob('*/result.json')):
                    value=checked_unit(path);rows.append(dict(value,relative_directory=str(path.parent.relative_to(root))))
            groups.append(_validated_rows(root,plan,rows,variant,expected))
        report=compose_report(plan,*groups,expected);formats=render_formats(report)
        atomic_json(root/'check-report.json',report)
        for name,data in formats.items():atomic_bytes(root/name,data)
        hashes={name:file_hash(root/name) for name in ('check-report.json',*formats)}
        atomic_json(root/'check-report-commit.json',dict(schema='compass.xy-report-publication/1',files=hashes,plan_sha256=digest(plan)))
        return report
