"""Frozen BASE/PARENT/CHILD CHECK, immutable masks and portable offline reports."""
import html
import json
import shutil
import uuid
import zipfile
from pathlib import Path

import numpy as np

from .core import TARGETS, RouteError, atomic_json, atomic_bytes, file_hash
from .remote_contracts import digest, read_json, require, relative,RemoteError
from . import experiment_manager as E
from .learning_models import accept
from .learning_reports import publish


def metric_value(metrics,name):
    """Read a display score without flattening persisted 3D denominators/reasons."""
    if metrics.get('schema')=='czi-route.transfer-volume-metrics/1':
        return metrics.get('metrics',{}).get(name,{}).get('value')
    return metrics.get(name)


def check_runtime(root,selection,target,runtime=None):
    path=Path(root)/'check-runtime'/digest(selection)/(target+'.json')
    if runtime is not None:
        if path.exists():require(read_json(path)==runtime,'LEARNING_CHECK_RUNTIME','Среда CHECK изменилась. Создайте новую проверочную генерацию.')
        else:atomic_json(path,runtime)
    return read_json(path) if path.exists() else None


def check_failure(root,source,error=None,*,job_id=None):
    """Operational source outcome; never a numerical zero or a model rejection."""
    root=Path(root);selection=read_json(root/'check-plan.json')
    require(source['id'] in {s['id'] for s in selection['sources']},'LEARNING_CHECK_BINDING','Чужой CHECK источник.')
    path=root/'checks'/digest(selection)/'source-failures.json';failures=read_json(path) if path.exists() else {}
    if error is None:failures.pop(source['id'],None)
    else:
        details=error if isinstance(error,dict) else dict(code=getattr(error,'code','WAIT_GT'),message=str(error))
        failures[source['id']]=dict(state=details.get('code') or 'CHECK_FAILED',reason=details.get('message') or str(error),job_id=job_id)
    atomic_json(path,failures)


def check(root, *, boundary=lambda:None, progress=lambda **kw:None, runtime=None, execution_profile=None, reference_root=None,only_target=None):
    from .learning_run import plan
    from .learning_backend import FullBackend,SyntheticBackend
    from .full_route_data import save_npz
    root=Path(root);p=plan(root);selection=read_json(root/'check-plan.json')
    if selection.get('schema')=='compass.experiment-check-plan/2':
        from .learning_check import execute
        return execute(root,boundary=boundary,progress=progress,runtime=runtime,execution_profile=execution_profile,reference_root=reference_root,only_target=only_target)
    require(only_target is None or only_target in p['targets'],'LEARNING_CHECK_BINDING','Чужой канал проверочной единицы.')
    targets=[only_target] if only_target else p['targets']
    if p['model_engine']=='FULL_CPSAM' and runtime is None and execution_profile is None:
        from .full_cellpose import runtime_check
        runtime=runtime_check(2)
    data=root/'dataset';data.mkdir(exist_ok=True)
    if not (data/'dataset.json').exists():atomic_json(data/'dataset.json',dict(targets={},sources=[]))
    require(selection['experiment_id']==p['experiment_id'] and selection['run_id']==p['run_id'],
            'LEARNING_CHECK_BINDING','Чужой набор CHECK.')
    candidates=selection['sources']
    require(all(s['role']=='CHECK' and s['target'] in targets and s['environment']==p['data_environment'] for s in candidates)
            and len({s['id'] for s in candidates})==len(candidates),'CHECK_TRAINING_FORBIDDEN','Неверный состав CHECK.')
    require(not {s['native_identity'] for s in candidates}&{s['native_identity'] for s in p['sources']},
            'CHECK_TRAINING_FORBIDDEN','CHECK пересекается с TRAIN.')
    generation=root/'checks'/digest(selection);generation.mkdir(parents=True,exist_ok=True)
    if not (generation/'selection.json').exists():atomic_json(generation/'selection.json',selection)
    else:require(read_json(generation/'selection.json')==selection,'LEARNING_CHECK_CHANGED','Изменена версия CHECK.')
    rows=[];expected=[]
    for project in selection['expected_projects']:
        for target in targets:
            if not any(s['project_id']==project and s['target']==target for s in candidates):
                expected.append(dict(project_id=project,target=target,state='WAIT_GT',reason='Нет зарегистрированной готовой CHECK GT.'))
    for source in sorted(candidates,key=lambda s:s['id']):
        boundary();target=source['target'];folder=root/'targets'/target
        if not (folder/'model-commit.json').exists():
            expected.append(dict(project_id=source['project_id'],scene_id=source['scene_id'],target=target,state='WAIT_MODEL'));continue
        card=accept(folder,p);inference=read_json(folder/'inference-profile.json')
        require(digest(inference)==card['inference_profile_sha256'],'LEARNING_CHECK_PROFILE','Изменён frozen профиль применения.')
        try:
            if reference_root is None:
                from .learning_data import fresh
                fresh(source)
            if p['route']=='ORTHOGONAL':
                from .learning_data import require_volume_reference
                require_volume_reference(source)
            from .learning_catalog_contracts import capture_closure
            capture_closure(reference_root or selection['reference_root'],root/'pool',source)
            descriptor=E.capture(root/'pool',E.checked(reference_root or selection['reference_root'],source['data']),expected_sha256=source['data']['sha256'])
        except (OSError,ValueError,RouteError,RemoteError) as error:
            expected.append(dict(project_id=source['project_id'],scene_id=source['scene_id'],target=target,state=getattr(error,'code','WAIT_GT'),reason=str(error)));continue
        frozen=dict(source,data=descriptor)
        initial=p['initializations'][target][card['selected_candidate']]
        cls=FullBackend if p['model_engine']=='FULL_CPSAM' else SyntheticBackend
        backend=cls(E.checked(root/'pool',initial['weights']),initial['weights']['sha256'],root/'pool',root/'dataset',target,p['route'],runtime or card['runtime'],
                    execution_profile=execution_profile,boundary=boundary,progress=progress)
        backend.inference_profile=inference
        check_runtime(root,selection,target,backend.runtime)
        variants=[('BASE',E.checked(root/'pool',p['base_weights']),p['base_weights']['sha256']),
                  ('PARENT',E.checked(root/'pool',initial['weights']),initial['weights']['sha256']),
                  ('CHILD',folder/card['file'],card['sha256'])]
        try:
            for variant,weight,sha in variants:
                boundary()
                binding=dict(plan_sha256=digest(p),source_id=source['id'],data_sha256=descriptor['sha256'],weights_sha256=sha,
                             inference_profile_sha256=digest(inference),route=p['route'],target=target,
                             evaluation_id=selection['generation_id'],runtime_sha256=digest(backend.runtime))
                unit=generation/'units'/digest(binding);path=unit/'result.json'
                if (unit/'commit.json').exists():
                    item=read_unit(path)
                    require(item['binding']==binding,'LEARNING_CHECK_CHANGED','Чужая единица CHECK.')
                else:
                    backend.open_weights(weight,sha);metric,mask=backend.predict_source(frozen,unit/'inference')
                    unit.mkdir(parents=True,exist_ok=True);save_npz(unit/'labels.npz',dict(labels=np.asarray(mask,np.uint32)))
                    import tifffile
                    tifffile.imwrite(unit/'labels.ome.tif',mask.astype(np.uint32),ome=True,metadata=dict(axes='ZYX',PhysicalSizeZ=source['geometry']['spacing_zyx_um'][0],
                                      PhysicalSizeY=source['geometry']['spacing_zyx_um'][1],PhysicalSizeX=source['geometry']['spacing_zyx_um'][2]),compression='zlib')
                    item=dict(schema='compass.experiment-check-unit/1',binding=binding,source=frozen,metrics=metric,geometry=source['geometry'],
                              mask_sha256=file_hash(unit/'labels.npz'),tiff_sha256=file_hash(unit/'labels.ome.tif'),
                              data_environment=p['data_environment'],model_engine=p['model_engine'],scientific_qualification=False)
                    item['actual_runtime']=backend.runtime
                    atomic_json(path,item);atomic_json(unit/'commit.json',dict(result_sha256=file_hash(path),binding_sha256=digest(binding)))
                row=dict(project_id=source['project_id'],biological_unit_id=source['biological_unit_id'],scene_id=source['scene_id'],target=target,
                         variant=variant,state='COMPLETE',unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),metrics=item['metrics'],
                         weights_sha256=sha,source_id=source['id'],CHECK_selection=False)
                rows.append(row)
                publish(root,generation,'CHECK_HEAD.json',dict(schema='compass.experiment-check-report/1',run_id=p['run_id'],selection_sha256=digest(selection),rows=rows,missing=expected,
                            expected_rows=3*len(candidates),completed_rows=len(rows),CHECK_tuning=False,scientific_qualification=False))
                progress(stage='CHECK',target=target,completed=len(rows),total=3*len(candidates),variant=variant,scene=source['scene_id'])
        finally:backend.close()
    value=dict(schema='compass.experiment-check-report/1',run_id=p['run_id'],selection_sha256=digest(selection),rows=rows,missing=expected,
               expected_rows=3*len(candidates),completed_rows=len(rows),CHECK_tuning=False,scientific_qualification=False)
    return publish(root,generation,'CHECK_HEAD.json',value)


def read_unit(path):
    path=Path(path);value=read_json(path);commit=read_json(path.parent/'commit.json')
    require(value.get('schema') in ('compass.experiment-check-unit/1','compass.experiment-check-unit/2') and commit==dict(result_sha256=file_hash(path),binding_sha256=digest(value['binding']))
            and value['binding']['runtime_sha256']==digest(value['actual_runtime'])
            and file_hash(path.parent/'labels.npz')==value['mask_sha256'] and file_hash(path.parent/'labels.ome.tif')==value['tiff_sha256'],
            'LEARNING_CHECK_CHANGED','Изменён CHECK-результат или маска.')
    b=value['binding'];extent=b.get('xy_support_policy')
    if b.get('capture_inference_fields'):
        proof=value.get('inference_fields') or {}
        fields=path.parent/'inference-fields.npz'
        require(proof.get('file')==fields.name and proof.get('sha256')==file_hash(fields)
                and proof.get('origin')==('ANALYTICAL_NOT_CPSAM' if value['model_engine']=='ANALYTICAL' else 'ORTHOGONAL_FUSED'),
                'LEARNING_CHECK_FIELDS','Не получены исходные logits/flows.')
        shape=tuple(value['geometry']['shape_zyx'])
        with np.load(fields,allow_pickle=False) as a:
            require(set(a.files)=={'cellprob','flow'} and all(a[k].shape==sh and a[k].dtype==np.float32
                    and np.isfinite(a[k]).all() for k,sh in (('cellprob',shape),('flow',(3,*shape)))),
                    'LEARNING_CHECK_FIELDS','Неверная сетка исходных полей.')
    if extent:
        from .learning_observed import read_payload
        require(b['route']=='XY' and value.get('xy_observed'),'XZ_PREDICTION_BINDING','Нет закреплённых observed XY масок.')
        with np.load(path.parent/'labels.npz',allow_pickle=False) as a:labels=a['labels']
        import tifffile
        require(np.array_equal(tifffile.imread(path.parent/'labels.ome.tif'),labels),
                'XZ_PREDICTION_BINDING','Изменены исходные XY-маски.')
        read_payload(path.parent,value['xy_observed'],value['source'],labels,weights=b['weights_sha256'],
            profile_sha=b['inference_profile_sha256'],runtime=value['actual_runtime'],extent=extent,
            fields=bool(b.get('evaluation_plan_sha256')))
    return value


def latest_check(root,*,metadata_only=False):
    root=Path(root);head=root/'CHECK_HEAD.json'
    if not head.exists():return None
    h=read_json(head);path=root/relative(h['file'])
    require(path.resolve().is_relative_to(root.resolve()) and file_hash(path)==h['sha256'],'LEARNING_CHECK_CHANGED','Изменён CHECK отчёт.')
    value=read_json(path)
    for row in value['rows']:
        unit=root/relative(row['unit_file'])
        require(unit.resolve().is_relative_to(root.resolve()) and file_hash(unit)==row['unit_sha256'],'LEARNING_CHECK_CHANGED','Изменилась единица CHECK.')
        item=read_json(unit) if metadata_only else read_unit(unit)
        require(item['metrics']==row['metrics'] and item['binding']['source_id']==row['source_id'] and item['binding']['weights_sha256']==row['weights_sha256'],
                'LEARNING_CHECK_CHANGED','Метрики не совпали с committed CHECK.')
    require(value['completed_rows']==len(value['rows']),'LEARNING_CHECK_CHANGED','Изменено покрытие CHECK.')
    if value.get('schema')=='compass.experiment-check-report/2':
        from .learning_workflow import read_check
        from .learning_check_metrics import summarize
        from .learning_check import roster
        from .learning_run import plan
        selection=read_check(root);expected,conditional=roster(root,plan(root),selection)
        require(value['selection_sha256']==digest(selection) and value['roster']==expected
                and value['conditional_parent_targets']==conditional
                and value['summary']==summarize(value['rows'],expected,unknown=selection['unknown_rosters']),
                'LEARNING_CHECK_CHANGED','Изменён declared roster или его равновесный CHECK macro.')
    return value


def collect_checks(root):
    """Derive the live full selected roster from independently returned units."""
    from .learning_run import plan
    root=Path(root);p=plan(root);selection=read_json(root/'check-plan.json');generation=root/'checks'/digest(selection)
    if selection.get('schema')=='compass.experiment-check-plan/2':
        from .learning_check import collect
        return collect(root)
    generation.mkdir(parents=True,exist_ok=True)
    if not (generation/'selection.json').exists():atomic_json(generation/'selection.json',selection)
    rows=[];missing=[]
    failures=read_json(generation/'source-failures.json') if (generation/'source-failures.json').exists() else {}
    for source in sorted(selection['sources'],key=lambda s:s['id']):
        target=source['target'];folder=root/'targets'/target
        if source['id'] in failures:
            missing.append(dict(project_id=source['project_id'],biological_unit_id=source['biological_unit_id'],scene_id=source['scene_id'],target=target,source_id=source['id'],**failures[source['id']]));continue
        if not (folder/'model-commit.json').exists():
            missing.append(dict(project_id=source['project_id'],scene_id=source['scene_id'],target=target,state='WAIT_MODEL'));continue
        card=accept(folder,p);initial=p['initializations'][target][card['selected_candidate']]
        inference=read_json(folder/'inference-profile.json')
        runtime=check_runtime(root,selection,target)
        if runtime is None:
            missing.append(dict(project_id=source['project_id'],scene_id=source['scene_id'],target=target,state='WAIT_RESULT'));continue
        for variant,sha in [('BASE',p['base_weights']['sha256']),('PARENT',initial['weights']['sha256']),('CHILD',card['sha256'])]:
            binding=dict(plan_sha256=digest(p),source_id=source['id'],data_sha256=source['data']['sha256'],weights_sha256=sha,
                         inference_profile_sha256=digest(inference),route=p['route'],target=target,evaluation_id=selection['generation_id'],runtime_sha256=digest(runtime))
            path=generation/'units'/digest(binding)/'result.json'
            if not path.exists():
                missing.append(dict(project_id=source['project_id'],scene_id=source['scene_id'],target=target,variant=variant,state='WAIT_RETURN'));continue
            item=read_unit(path);require(item['binding']==binding,'LEARNING_RETURN_BINDING','Чужая полученная CHECK единица.')
            rows.append(dict(project_id=source['project_id'],biological_unit_id=source['biological_unit_id'],scene_id=source['scene_id'],target=target,variant=variant,
                       state='COMPLETE',unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),metrics=item['metrics'],weights_sha256=sha,source_id=source['id'],CHECK_selection=False))
    for pid in selection['expected_projects']:
        for target in p['targets']:
            if not any(s['project_id']==pid and s['target']==target for s in selection['sources']):missing.append(dict(project_id=pid,target=target,state='WAIT_GT'))
    value=dict(schema='compass.experiment-check-report/1',run_id=p['run_id'],selection_sha256=digest(selection),rows=rows,missing=missing,
               expected_rows=3*len(selection['sources']),completed_rows=len(rows),CHECK_tuning=False,scientific_qualification=False)
    return publish(root,generation,'CHECK_HEAD.json',value)


def report(root):
    from .learning_run import plan
    root=Path(root);p=plan(root);models={}
    if p['schema'].endswith('/2') and (root/'check-plan.json').exists():collect_checks(root)
    for target in p['targets']:
        folder=root/'targets'/target
        if (folder/'model-commit.json').exists():models[target]=accept(folder,p)
    value=dict(schema='compass.experiment-learning-report/1',experiment_id=p['experiment_id'],run_id=p['run_id'],plan_sha256=digest(p),
               state=read_json(root/'status.json'),models=models,TRAIN_pool=[dict(id=s['id'],project_id=s['project_id'],biological_unit_id=s['biological_unit_id'],scene_id=s['scene_id'],target=s['target']) for s in p['sources']],
               check=latest_check(root),data_environment=p['data_environment'],model_engine=p['model_engine'],scientific_qualification=False,
               qualification=dict(engineering='SEPARATE_RECEIPT_REQUIRED',TRAIN='DEVELOPMENT_NOT_INDEPENDENT',CHECK='OBSERVED_ONLY_IF_COMPLETE',biological_generalization='NOT_ESTABLISHED'))
    from .learning_apply import latest as latest_application
    from .learning_check3d import latest as latest_check3d
    value.update(application=latest_application(root),check_3d=latest_check3d(root))
    if (root/'EVALUATION_HEAD.json').is_file():
        value['paired_check_ref']=read_json(root/'EVALUATION_HEAD.json')
    atomic_json(root/'report.json',value)
    titles={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}
    def e(x):return html.escape(str(x))
    table=''.join('<tr><td>'+e(titles[t])+'</td><td>'+e(m['parent_model_id'] or 'Исходная модель')+'</td><td>'+e(', '.join(m['trained_biological_units']))+'</td><td>'+str(m['epochs'])+'</td><td>'+str(m['updates'])+'</td></tr>' for t,m in models.items())
    check_rows=(value['check'] or {}).get('rows',[])
    checks=''.join('<tr><td>'+e(r['biological_unit_id'])+'</td><td>'+e(r['scene_id'])+'</td><td>'+e(titles[r['target']])+'</td><td>'+e(r['variant'])+'</td><td>'+e(r['metrics']['AP50'])+'</td><td>'+e(r['metrics']['AP75'])+'</td></tr>' for r in check_rows)
    content='<!doctype html><html lang="ru"><meta charset="utf-8"><title>COMPASS · накопительное обучение</title><style>body{font:16px sans-serif;max-width:1300px;margin:2em auto;color:#213448}table{border-collapse:collapse}td,th{padding:9px;border:1px solid #bdcad8;word-break:break-all}h1,h2{color:#174c7b}</style><h1>Эксперимент · накопительное обучение</h1><p>Состояние: '+e(value['state']['state'])+' · '+e(p['route'])+' · '+e(p['mode'])+' · '+e(p['data_environment'])+' · '+e(p['model_engine'])+'</p><p>TRAIN использован для разработки. CHECK не выбирает параметры или модель. Биологическая генерализация не установлена.</p><h2>Принятые модели</h2><table><tr><th>Канал</th><th>Предшественник</th><th>История n</th><th>Эпохи</th><th>Обновления</th></tr>'+table+'</table><h2>CHECK · те же обработанные W</h2><table><tr><th>n</th><th>Стек</th><th>Канал</th><th>Вариант</th><th>AP50</th><th>AP75</th></tr>'+checks+'</table><p>Недостающие входы: '+e(json.dumps((value['check'] or {}).get('missing',[]),ensure_ascii=False))+'</p><p>Полные привязки, знаменатели и метрики: <a href="report.json">report.json</a>.</p></html>'
    if value['check_3d']:
        content=content.replace('</html>','<h2>CHECK · исходная объёмная GT</h2><p>Готово '+str(value['check_3d']['completed_rows'])+' / '+str(value['check_3d']['expected_rows'])+'; подбор по CHECK: нет. Полные метрики и недостающие входы в JSON.</p></html>')
    if value['application']:
        application=value['application'];table=''.join('<tr><td>'+e(r['project_id'])+'</td><td>'+e(r['scene_id'])+'</td><td>'+e(titles[r['target']])+'</td><td>'+e(r['state'])+'</td></tr>' for r in application['rows'])
        content=content.replace('</html>','<h2>Применение · полный состав сцен</h2><p>Готово '+str(application['completed_units'])+' / '+str(application['expected_units'])+'; заблокировано '+str(application['blocked_units'])+'.</p><table><tr><th>Проект</th><th>Сцена</th><th>Канал</th><th>Состояние</th></tr>'+table+'</table></html>')
    if p['schema'].endswith('/2'):
        from .learning_report_views import check_html,table
        scopes=read_json(root/'check-plan.json') if (root/'check-plan.json').exists() else dict(scope=p['scopes']['check_scope'],expected_projects=p['scopes']['check_project_ids'])
        detail='<h2>Закреплённые области</h2><p>CHECK: '+e(scopes['scope'])+' · проекты '+e(', '.join(scopes['expected_projects']))+'. TRAIN signature: '+e(p['training_signature'])+'.</p>'
        detail+='<h2>Текущая доза TRAIN</h2>'+table(['Канал','n сейчас','Обновлений / эпоха','Доза 100 эпох','Доли TRAIN'],[
            [t,d['biological_units'],d['updates_per_epoch'],d['fixed100_updates'],json.dumps(d['source_shares'],ensure_ascii=False)] for t,d in p['dose'].items()])
        detail+='<h2>CHECK · XY / ортогональная ветвь</h2>'+check_html(value['check'])
        detail+='<h2>CHECK · сборка 3D</h2>'+check_html(value['check_3d'])
        detail+='<p>Техническая неопределённость не оценена: нет повторных технических измерений. TRUST / biological qualification этим отчётом не устанавливаются.</p>'
        content=content.replace('</html>',detail+'</html>')
    if value.get('paired_check_ref'):
        ref=value['paired_check_ref'];path=root/relative(ref['file'])
        content=content.replace('</html>','<h2>Многопроектный CHECK</h2><p><a href="'+e(str(path.relative_to(root).with_suffix('.html')))+'">Парные измерения, охват и ошибки конечных показателей</a></p></html>')
    atomic_bytes(root/'report.html',content.encode());return value


def read_report(root):
    root=Path(root);saved=read_json(root/'report.json')
    from .learning_run import plan
    p=plan(root);require(saved.get('schema')=='compass.experiment-learning-report/1' and saved['plan_sha256']==digest(p),
                         'LEARNING_REPORT_CHANGED','Отчёт другого плана.')
    for target,card in saved['models'].items():require(accept(root/'targets'/target,p)==card,'LEARNING_REPORT_CHANGED','Изменена модель отчёта.')
    require(saved['check']==latest_check(root),'LEARNING_REPORT_CHANGED','CHECK отчёта изменён.')
    from .learning_apply import latest as latest_application
    from .learning_check3d import latest as latest_check3d
    require(saved.get('application')==latest_application(root) and saved.get('check_3d')==latest_check3d(root),
            'LEARNING_REPORT_CHANGED','Применение или объёмный CHECK отчёта изменены.')
    if saved.get('paired_check_ref'):
        from .learning_evaluation_report import read
        require(saved['paired_check_ref']==read_json(root/'EVALUATION_HEAD.json'),'LEARNING_REPORT_CHANGED','Изменилась редакция парных CHECK.')
        read(root)
    return saved


def add_check(root,experiment,source_ids=None,*,project_ids=None,scope='EXPLICIT_PROJECTS',targets=None,catalog_request=None):
    from .learning_run import plan
    root=Path(root);p=plan(root);v=E.read(experiment)
    from .learning_run import alive
    require(not alive(root),'LEARNING_ALREADY_RUNNING','Дождитесь сохранения текущей работы.')
    if p['schema'].endswith('/2'):
        from . import experiment_state as S
        S.writable(S.read(experiment),experiment)
    require(v['experiment_id']==p['experiment_id'],'LEARNING_CHECK_BINDING','Другой эксперимент.')
    targets = p['targets'] if targets is None else list(targets)
    require(targets and set(targets) <= set(p['targets']), 'LEARNING_CHECK_SCOPE', 'Чужой канал исходного запуска.')
    if source_ids is None:
        source_ids=[s['id'] for s in E.latest_sources(v) if s['role']=='CHECK' and s['target'] in targets and s['project_id'] in (project_ids or ())]
        explicit=None
    else:explicit=list(source_ids)
    require(set(source_ids)<=set(v['sources']),'LEARNING_CHECK_BINDING','Чужой CHECK ID.')
    rows=[v['sources'][s] for s in source_ids]
    require(set(source_ids)<={s['id'] for s in E.latest_sources(v)} and len(source_ids)==len(set(source_ids))
            and all(s['environment']==p['data_environment'] for s in rows),'LEARNING_CHECK_BINDING','Выберите текущие CHECK того же типа данных.')
    require((rows or p['schema'].endswith('/2') and project_ids) and all(s['role']=='CHECK' and s['target'] in targets for s in rows),'CHECK_TRAINING_FORBIDDEN','Выберите CHECK.')
    if p['schema'].endswith('/2'):
        from .learning_workflow import check_plan,read_check
        require(not read_check(root).get('evaluation'),'LEARNING_EVALUATION_REVISE',
                'Измените состав в окне многопроектного CHECK: варианты сравнения сохраняются в новой редакции.')
        from .learning_check import collect
        projects=sorted(set(project_ids or ())|{s['project_id'] for s in rows})
        require(set(projects)<=set(v['projects']),'LEARNING_CHECK_BINDING','Чужой проект CHECK.')
        selected=dict(targets=targets,check_project_ids=projects,check_ids=sorted(explicit) if explicit is not None else None,check_scope=scope)
        new=check_plan(v,p['run_id'],selected,experiment)
        from .analysis_contracts import sealed
        from copy import deepcopy
        from .learning_workflow import check_authority
        authority=deepcopy(check_authority(root,p))
        if authority:
            from .learning_assembly import freshness,COMMON_SCHEMA
            freshness(experiment,authority)
            if authority['schema']==COMMON_SCHEMA:
                require(set(projects)<=set(authority['allowed_project_ids']) and set(targets)<=set(authority['profiles']),
                    'LEARNING_ASSEMBLY_SCOPE','Для новых проектов и каналов выберите явно разрешённый общий Z.')
            else:authority['allowed_project_ids']=sorted(set(authority['allowed_project_ids'])|set(projects))
            new['assembly']=authority
            if authority['schema']==COMMON_SCHEMA:
                from .server.qualification import code_identity
                from .learning_workflow import read_check
                from .learning_z_jobs import SIDECAR
                new['executor']=dict(schema='compass.common-z-check-executor/1',training_plan_sha256=digest(p),
                    source_hash=code_identity(),useg_python=(read_check(root).get('executor') or {}).get('useg_python',SIDECAR))
        if catalog_request:
            new['catalog_request'] = catalog_request
        new = sealed(new)
        import fcntl
        with (root/'owner.lock').open('a+b') as owner:
            fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
            previous=read_json(root/'check-plan.json')
            if catalog_request and previous.get('catalog_request') == catalog_request:
                return previous
            atomic_json(root/'check-plan-history'/(digest(previous)+'.json'),previous)
            atomic_json(root/'check-experiment-snapshot.json',v);atomic_json(root/'check-plan.json',new);xy=collect(root)
            if p['route']=='XY':
                from .learning_check3d_v2 import collect as collect3d
                from .learning_workflow import check_authority
                collect3d(root,xy,check_authority(root,p))
        return new
    new=dict(schema='compass.experiment-check-plan/1',experiment_id=p['experiment_id'],run_id=p['run_id'],sources=rows,
             generation_id=str(uuid.uuid4()),expected_projects=sorted({s['project_id'] for s in rows}),reference_root=str(Path(experiment).resolve()))
    atomic_json(root/'check-plan-history'/(str(uuid.uuid4())+'.json'),read_json(root/'check-plan.json'))
    atomic_json(root/'check-plan.json',new)
    atomic_json(root/'check-experiment-snapshot.json',v)
    return new


def set_check_assembly(root,experiment,authority,*,useg_python=None):
    """A new evaluation generation, not a training or model revision."""
    from .learning_run import plan,alive
    from .learning_assembly import validate_authority,freshness,COMMON_SCHEMA
    from .learning_workflow import read_check
    from .learning_check import collect
    from .learning_check3d_v2 import collect as collect3d
    from .analysis_contracts import sealed
    from . import experiment_state as S
    import fcntl
    root=Path(root);p=plan(root)
    require(p['schema'].endswith('/2') and p['route']=='XY' and authority['schema']==COMMON_SCHEMA,'XZ_XY_PROFILE','Нужен современный XY запуск и общий профиль Z.')
    require(not alive(root),'LEARNING_ALREADY_RUNNING','Дождитесь сохранения текущей работы.')
    S.writable(S.read(experiment),experiment);freshness(experiment,authority);validate_authority(authority)
    require(p['experiment_id']==authority['experiment_id']==E.read(experiment)['experiment_id'],
            'LEARNING_CHECK_BINDING','Другой эксперимент.')
    with (root/'owner.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=read_check(root)
        require(not old.get('evaluation'),'LEARNING_EVALUATION_REVISE',
                'Выберите новый Z в окне многопроектного CHECK.')
        require(set(old['expected_projects'])<=set(authority['allowed_project_ids']) and set(old['targets'])<=set(authority['profiles']),
            'LEARNING_ASSEMBLY_SCOPE','Комплект Z не покрывает CHECK запуска.')
        from .server.qualification import code_identity
        from .learning_z_jobs import SIDECAR
        executor=dict(schema='compass.common-z-check-executor/1',training_plan_sha256=digest(p),
            source_hash=code_identity(),useg_python=str(useg_python or SIDECAR))
        if old.get('assembly')==authority and old.get('executor')==executor:return old
        new=sealed(dict({k:v for k,v in old.items() if k!='id'},assembly=authority,executor=executor,generation_id=uuid.uuid4().hex))
        atomic_json(root/'check-plan-history'/(digest(old)+'.json'),old)
        atomic_json(root/'check-plan.json',new)
        xy=collect(root);collect3d(root,xy,authority);report(root)
        return new


def export(root,destination,*,models=True):
    root=Path(root).resolve();read_report(root);destination=Path(destination).resolve()
    require(models,'LEARNING_EXPORT_SCOPE','Переносимый результат включает модели для строгой проверки происхождения.')
    require(not destination.exists() and not destination.is_relative_to(root),'LEARNING_EXPORT_PATH','Выберите новый ZIP вне каталога запуска.')
    allowed=[]
    for path in root.rglob('*'):
        if not path.is_file() or path.is_symlink():continue
        name=str(path.relative_to(root))
        if name.startswith(('pool/objects/','checks/','check3d/','check-runtime/','application/','execution-bindings/','check-plan-history/','evaluations/')) or name in ('plan.json','plan-commit.json','status.json','report.json','report.html','CHECK_HEAD.json','CHECK3D_HEAD.json','APPLICATION_HEAD.json','application-plan.json','check-plan.json','model-collection.json','experiment-snapshot.json','check-experiment-snapshot.json','EVALUATION_HEAD.json'):
            allowed.append(path)
        elif name.startswith('targets/') and path.name in ('model-card.json','model-commit.json','training-report.json','inference-profile.json','selection.json'):
            allowed.append(path)
        elif models and name.startswith('targets/') and path.name=='last_model.pt':allowed.append(path)
    size=sum(p.stat().st_size for p in allowed)
    require(shutil.disk_usage(destination.parent).free>size+128*1024**2,'LEARNING_EXPORT_DISK','Нет запаса диска для переносимого ZIP.')
    manifest={str(p.relative_to(root)):file_hash(p) for p in allowed};temp=destination.with_name('.'+destination.name+'.writing')
    try:
        with zipfile.ZipFile(temp,'w',compression=zipfile.ZIP_DEFLATED,allowZip64=True) as z:
            for path in allowed:z.write(path,str(path.relative_to(root)))
            z.writestr('MANIFEST.json',json.dumps(dict(schema='compass.experiment-learning-export/1',files=manifest,models_included=models)))
        with zipfile.ZipFile(temp) as z:
            require(z.testzip() is None,'LEARNING_EXPORT_CHANGED','Не прошла проверка ZIP.')
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)
    return dict(file=str(destination),sha256=file_hash(destination),bytes=destination.stat().st_size)
