"""Typed, read-only acceptance of scoring reports and received P09 masks."""
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,digest
from .remote_receive import safe_path

SCHEMA='compass.operation-return/1'

def checked(root,a):
    path=safe_path(root,a['export_path']);require(path.is_file() and path.stat().st_size==a['size_bytes'] and file_hash(path)==a['sha256'],'OPERATION_RETURN_CHANGED','Изменился полученный результат.');return path

def prediction(root,unit):
    from .application_outputs import validate_grid,read_stack
    artifacts=unit['requested'];names={Path(a['export_path']).name:a for a in artifacts}
    needed={'inference_manifest.json','commit.json','labels_context.ome.tif','labels_core.ome.tif','valid_support_core.ome.tif','objects.jsonl','route_plan.json','prediction_grid.json'}
    require(needed<=set(names),'PREDICTION_INCOMPLETE','Для принятия масок не хватает файлов RESULTS.')
    manifest=read_json(checked(root,names['inference_manifest.json']));commit=read_json(checked(root,names['commit.json']))
    require(manifest.get('schema')=='compass.remote-prediction/1' and commit==dict(schema=manifest['schema'],unit_key=manifest['unit_key'],manifest_sha256=names['inference_manifest.json']['sha256']),
            'PREDICTION_INTEGRITY','Не совпал commit полученных масок.')
    for name in needed-{'inference_manifest.json','commit.json'}:
        checked(root,names[name]);require(names[name]['sha256']==manifest['files'][name],'PREDICTION_INTEGRITY','Файлы не принадлежат принятому manifest.')
    require(manifest['binding'].get('scene_id',manifest['binding'].get('scene'))==unit['scene_id'] and manifest['binding'].get('target')==unit['target'],
            'PREDICTION_BINDING','Получены маски другой сцены/канала.')
    grid=manifest['grid'];indices=validate_grid(grid);shape=(len(grid['core_source_z']),*grid['shape_yx'])
    require(read_json(checked(root,names['prediction_grid.json']))==grid,'PREDICTION_INTEGRITY','Изменилась физическая сетка.')
    core=read_stack(checked(root,names['labels_core.ome.tif']),shape,np.uint32,grid,grid['core_source_z'])
    support=read_stack(checked(root,names['valid_support_core.ome.tif']),shape,np.uint8,grid,grid['core_source_z'])
    context=read_stack(checked(root,names['labels_context.ome.tif']),(len(grid['context_source_z']),*grid['shape_yx']),np.uint32,grid,grid['context_source_z'])
    require(np.all(support==1) and np.array_equal(core,context[indices]),'PREDICTION_INTEGRITY','Не совпали acquired core IDs/support.')
    require(manifest['result']==('NONEMPTY' if core.any() else 'EMPTY'),'PREDICTION_INTEGRITY','Валидная пустая маска имеет отдельное состояние.')
    value=dict(scene_id=unit['scene_id'],target=unit['target'],key=unit['key'],manifest=str(checked(root,names['inference_manifest.json'])),manifest_file=names['inference_manifest.json']['export_path'],manifest_sha256=names['inference_manifest.json']['sha256'],core=str(checked(root,names['labels_core.ome.tif'])),core_file=names['labels_core.ome.tif']['export_path'],core_sha256=names['labels_core.ome.tif']['sha256'],grid=grid,result=manifest['result'],diagnostics_complete=unit['complete_prediction_artifacts'],scientific_qualification=False)
    if unit.get('arm_id'):
        c=manifest['binding'].get('comparison',{})
        require(c.get('arm_id')==unit['arm_id'] and c.get('scope')==unit.get('comparison_scope'),'ABC_RETURN_BINDING','Получен другой вариант A/B/C.')
        require({'unit-report.json','measurement.json','comparison-preview.npz'}<=set(names),'ABC_RETURN_INCOMPLETE','Нет измерений/GT/предпросмотра варианта.')
        unit_report=read_json(checked(root,names['unit-report.json']));measurement=read_json(checked(root,names['measurement.json']))
        require(unit_report.get('schema')=='compass.comparison-unit-result/1' and unit_report.get('comparison')==c and unit_report.get('prediction')==manifest and measurement.get('binding')==manifest['binding'],'ABC_RETURN_BINDING','Отчёт, измерения и маски относятся к разным входам.')
        value.update(arm_id=c['arm_id'],scope=c['scope'],plan_sha256=c['plan_sha256'],metrics=unit_report['metrics'],measurement=unit_report['measurement'])
        for name,key in [('measurement.json','measurement'),('comparison-preview.npz','preview'),('unit-report.json','unit_report')]:
            value[key+'_file']=names[name]['export_path'];value[key+'_sha256']=names[name]['sha256'];checked(root,names[name])
    return value

def accept(root,receipt):
    root=Path(root);op=receipt.get('operation')
    if op=='SELECT_XY_3D_METHOD':
        from .xy_volume_selection import typed_accept
        return typed_accept(root,receipt)
    if op in ('PREDICT_XY_FOR_ASSEMBLY','ASSEMBLE_XY_3D'):
        from .xy_volume_remote import typed_accept
        return typed_accept(root,receipt)
    if op not in ('SUITABILITY_RANK3','APPLY_PROJECT_3D','COMPARE_ABC'):return None
    result=dict(schema=SCHEMA,operation=op,environment_kind=receipt['environment_kind'],binding=receipt['binding'],directory=str(root),expected_units=receipt['expected_units'],accepted_units=0,scientific_qualification=False,project_DB_changed=False)
    if op in ('APPLY_PROJECT_3D','COMPARE_ABC'):
        rows=[prediction(root,u) for u in receipt['units'] if u['received'] and (receipt['environment_kind']!='SYNTHETIC' or any(Path(a['export_path']).name=='inference_manifest.json' for a in u['requested']))]
        result.update(accepted_units=len(rows),predictions=rows,coverage_state='FULL_ROSTER' if len(rows)==receipt['expected_units'] else 'PARTIAL_ROSTER_EXPLICIT')
        if op=='COMPARE_ABC':
            from .comparison_contracts import ARMS
            result['local_coverage']={arm:dict(completed=sum(r.get('arm_id')==arm for r in rows),expected=receipt['expected_units']//3) for arm in ARMS}
            result['local_primary_C_complete']=result['local_coverage'][ARMS[2]]['completed']==receipt['expected_units']//3
            result['local_ABC_complete']=len(rows)==receipt['expected_units']
            reports={Path(a['export_path']).name:a for a in receipt.get('aggregate_reports',[])};d=reports.get('comparison-report.json')
            report=safe_path(root,d['export_path']) if d else root/'comparison-report.json';content=root/'.compass-receive/objects'
            if report.is_file() and (content/file_hash(report)).is_file():
                if d:checked(root,d)
                from .comparison_report import checked as check_report
                v=check_report(report)
                require(v['environment_kind']==receipt['environment_kind'] and v['expected_units']==receipt['expected_units'] and all(p['plan_sha256']==v['plan_sha256'] for p in rows),'ABC_RETURN_BINDING','Отчёт относится к другому плану.')
                result.update(comparison=v,report=str(report),report_sha256=file_hash(report),report_files={})
                indexed={(r['scene_id'],r['target'],r['arm_id']):r for r in v['rows']}
                for p in rows:
                    r=indexed.get((p['scene_id'],p['target'],p['arm_id']))
                    require(r is not None and r['state']=='COMPLETE' and r['metrics']==p['metrics'] and r['measurement']==p['measurement'],'ABC_RETURN_BINDING','Общий отчёт не совпал с полученными масками/измерениями.')
                for name in ('comparison-report.json','comparison-report.csv','comparison-report.html','comparison-objects.csv'):
                    descriptor=reports.get(name);p=safe_path(root,descriptor['export_path']) if descriptor else root/name
                    if p.is_file() and (content/file_hash(p)).is_file():
                        if descriptor:checked(root,descriptor)
                        result['report_files'][str(p.relative_to(root))]=file_hash(p)
    else:
        report=root/'batch-report.json'
        # The report itself must be one of the verified content-store exports.
        content=root/'.compass-receive/objects'
        if not report.is_file() or not (content/file_hash(report)).is_file():return None
        value=read_json(report);require(value.get('schema')=='compass.batch-result/1' and value.get('operation')==op and value.get('expected_units')==receipt['expected_units'],
                                     'RATING_ROSTER_CHANGED','Рейтинг относится к другой области.')
        require(value.get('environment_kind')==receipt['environment_kind'],'RATING_SCOPE_CHANGED','Изменился тип данных рейтинга.')
        scope='FULL_ROSTER' if value['completed_units']==value['expected_units'] and value.get('rating_scope')=='FULL_ROSTER' else 'PARTIAL_ROSTER_EXPLICIT'
        result.update(accepted_units=value['completed_units'],rating_rows=value.get('rating_rows',[]),coverage_state=scope,registered_scene_count=value.get('registered_scene_count'),declared_scene_count=value.get('declared_scene_count',value['expected_units']),report=str(report),report_sha256=file_hash(report))
        from .scoring_requirements import numeric_completeness
        result['rating_completeness']=numeric_completeness(result['rating_rows'],3*result['declared_scene_count'])
    atomic_json(root/'operation-acceptance.json',result);return result

def reopen(path):
    path=Path(path).resolve();root=path.parent;value=read_json(path)
    require(path.name=='operation-acceptance.json' and value.get('schema')==SCHEMA,'OPERATION_RETURN_SCHEMA','Нужен журнал принятого результата.')
    pointer=read_json(root/'export-receipt.json');receipt_file=safe_path(root,pointer['file'])
    require(file_hash(receipt_file)==pointer['sha256'],'OPERATION_RETURN_CHANGED','Изменился итог получения.')
    receipt=read_json(receipt_file);require(receipt.get('operation_acceptance')==value and receipt['binding']==value['binding'],'OPERATION_RETURN_CHANGED','Не совпал журнал принятия.')
    if value['operation']=='SUITABILITY_RANK3':require(file_hash(root/'batch-report.json')==value['report_sha256'],'OPERATION_RETURN_CHANGED','Изменился отчёт пригодности.')
    else:
        for row in value['predictions']:
            for name in ('manifest','core'):require(file_hash(safe_path(root,row[name+'_file']))==row[name+'_sha256'],'OPERATION_RETURN_CHANGED','Изменился принятый файл масок.')
            for name in ('measurement','preview','unit_report'):
                if name+'_file' in row:require(file_hash(safe_path(root,row[name+'_file']))==row[name+'_sha256'],'OPERATION_RETURN_CHANGED','Изменились полученные измерения/GT.')
        for name,h in value.get('report_files',{}).items():require(file_hash(safe_path(root,name))==h,'OPERATION_RETURN_CHANGED','Изменился отчёт A/B/C.')
    return value,root
