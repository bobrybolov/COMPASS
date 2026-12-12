"""Post-freeze 3D CHECK from existing XY predictions; no inference or selection."""
from pathlib import Path
import numpy as np
from .core import RouteError,atomic_json,file_hash
from .remote_contracts import digest,read_json,require,relative,RemoteError
from .learning_data import arrays,require_volume_reference
from .learning_results import latest_check,read_unit as read_xy
from .learning_reports import publish

SCHEMA='compass.experiment-check3d-unit/1'


def read_unit(path):
    path=Path(path);v=read_json(path);commit=read_json(path.parent/'commit.json')
    require(v.get('schema') in (SCHEMA,'compass.experiment-check3d-unit/2') and commit==dict(sha256=file_hash(path),binding_sha256=digest(v['binding'])),
            'LEARNING_CHECK3D_CHANGED','Изменена объёмная CHECK-оценка.')
    require_volume_reference(v['source'])
    for name,h in v['files'].items():require(file_hash(path.parent/relative(name))==h,'LEARNING_CHECK3D_CHANGED','Изменена маска CHECK 3D.')
    require(v['CHECK_selection'] is False and v['state']=='COMPLETE','LEARNING_CHECK3D_CHANGED','Частичный результат не получает primary 3D score.')
    if v.get('xy_support_policy'):
        from .learning_assembly import read_common_assembly,common_extent
        from .learning_observed import grid_for
        import tifffile
        a=path.parent/'assembly';binding=read_json(a/'binding.json');authority=read_json(a/'authority.json')
        require({'assembly/assembly-commit.json','assembly/labels-context.npz'}<=set(v['files'])
                and digest(authority)==v['binding']['assembly_sha256']
                and binding['source_id']==v['source']['id'] and binding['source_data_sha256']==v['source']['data']['sha256']
                and binding['grid']==grid_for(v['source'],v['xy_support_policy'])
                and common_extent(authority,v['source']['target'])==v['xy_support_policy'],
                'LEARNING_CHECK3D_CHANGED','Чужая наблюдаемая опора CHECK.')
        core,r=read_common_assembly(a,binding,authority)
        with np.load(path.parent/'labels.npz',allow_pickle=False) as dat:
            require(np.array_equal(core,dat['labels']) and np.array_equal(core,tifffile.imread(path.parent/'labels.ome.tif')),
                    'LEARNING_CHECK3D_CHANGED','Изменены глобальные IDs CORE.')
    return v


def execute(root,authority,*,python=None,boundary=lambda:None,progress=lambda **kw:None):
    from .learning_run import plan
    if plan(root)['schema'].endswith('/2'):
        from .learning_check3d_v2 import execute as current
        return current(root,authority,python=python,boundary=boundary,progress=progress)
    from .learning_assembly import validate_authority,assemble
    from .transfer_metrics import volume_metrics
    from .full_route_data import save_npz
    import tifffile
    root=Path(root);validate_authority(authority);xy=latest_check(root);rows=[];missing=[]
    key=digest(dict(assembly=authority,check_selection=xy['selection_sha256'] if xy else None))
    folder=root/'check3d'/key;folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'assembly.json',authority)
    if not xy:missing.append(dict(state='WAIT_XY_CHECK',reason='Сначала получите XY-предсказания CHECK.'))
    for row in (xy or {}).get('rows',[]):
        boundary();original=read_xy(root/row['unit_file']);source=original['source']
        if source['project_id'] not in authority['allowed_project_ids'] or source['target'] not in authority['profiles']:
            missing.append(dict(source_id=source['id'],variant=row['variant'],state='WAIT_ASSEMBLY_SCOPE'));continue
        try:
            from .learning_data import fresh
            fresh(source);require_volume_reference(source)
        except (RouteError,RemoteError,OSError) as error:
            missing.append(dict(source_id=source['id'],variant=row['variant'],state=getattr(error,'code','WAIT_GT'),reason=str(error)));continue
        binding=dict(XY_unit_sha256=file_hash(root/row['unit_file']),assembly_sha256=digest(authority),source_id=source['id'],
                     data_sha256=source['data']['sha256'],weights_sha256=row['weights_sha256'],route='XY_ASSEMBLED_3D')
        unit=folder/'units'/digest(binding);path=unit/'result.json'
        if (unit/'commit.json').exists():v=read_unit(path);require(v['binding']==binding,'LEARNING_CHECK3D_CHANGED','Чужой CHECK 3D.')
        else:
            image,truth,support=arrays(root/'pool',source)
            with np.load((root/row['unit_file']).parent/'labels.npz',allow_pickle=False) as a:mask=a['labels']
            labels,diagnostics=assemble(mask,image,support,source,authority,unit/'assembly',python=python,boundary=boundary,progress=progress)
            if diagnostics['state']!='COMPLETE':
                missing.append(dict(source_id=source['id'],variant=row['variant'],state='PARTIAL_ASSEMBLY',metrics=None));continue
            metric=volume_metrics(truth,labels,support,source['geometry']['spacing_zyx_um'])
            save_npz(unit/'labels.npz',dict(labels=labels))
            g=source['geometry'];tifffile.imwrite(unit/'labels.ome.tif',labels,ome=True,metadata=dict(axes='ZYX',PhysicalSizeZ=g['spacing_zyx_um'][0],PhysicalSizeY=g['spacing_zyx_um'][1],PhysicalSizeX=g['spacing_zyx_um'][2]),compression='zlib')
            v=dict(schema=SCHEMA,binding=binding,source=source,geometry=g,metrics=metric,method=diagnostics['method'],state='COMPLETE',
                   label_space='GLOBAL_3D',CHECK_selection=False,scientific_qualification=False,
                   files={n:file_hash(unit/n) for n in ('labels.npz','labels.ome.tif')})
            atomic_json(path,v);atomic_json(unit/'commit.json',dict(sha256=file_hash(path),binding_sha256=digest(binding)))
        rows.append(dict(row,unit_file=str(path.relative_to(root)),unit_sha256=file_hash(path),metrics=v['metrics'],method=v['method'],label_space='GLOBAL_3D'))
        publish(root,folder,'CHECK3D_HEAD.json',dict(schema='compass.experiment-check3d-report/1',assembly_sha256=digest(authority),rows=rows,missing=missing+xy.get('missing',[]),
               expected_rows=xy.get('expected_rows',0),completed_rows=len(rows),CHECK_selection=False,scientific_qualification=False))
        progress(stage='CHECK_3D',completed=len(rows),total=len(xy['rows']),target=source['target'])
    missing.extend((xy or {}).get('missing',[]))
    value=dict(schema='compass.experiment-check3d-report/1',assembly_sha256=digest(authority),rows=rows,missing=missing,
               expected_rows=(xy or {}).get('expected_rows',0),completed_rows=len(rows),CHECK_selection=False,scientific_qualification=False)
    return publish(root,folder,'CHECK3D_HEAD.json',value)


def latest(root,*,metadata_only=False):
    root=Path(root);head=root/'CHECK3D_HEAD.json'
    if not head.exists():return None
    pointer=read_json(head);path=root/relative(pointer['file'])
    require(path.resolve().is_relative_to(root.resolve()) and file_hash(path)==pointer['sha256'],'LEARNING_CHECK3D_CHANGED','Изменён отчёт CHECK 3D.')
    v=read_json(path)
    require(v['completed_rows']==len(v['rows']),'LEARNING_CHECK3D_CHANGED','Изменено покрытие CHECK 3D.')
    for row in v['rows']:
        path=root/relative(row['unit_file']);require(file_hash(path)==row['unit_sha256'],'LEARNING_CHECK3D_CHANGED','Изменена единица отчёта.')
        unit=read_json(path) if metadata_only else read_unit(path);require(unit['metrics']==row['metrics'] and unit['binding']['assembly_sha256']==v['assembly_sha256'],
                'LEARNING_CHECK3D_CHANGED','Чужая оценка CHECK 3D.')
    if v.get('schema')=='compass.experiment-check3d-report/2':
        from .learning_check_metrics import summarize
        require(v['summary']==summarize(v['rows'],v['roster'],unknown=v['unknown_rosters']),
                'LEARNING_CHECK3D_CHANGED','Изменён равновесный 3D CHECK macro.')
    return v
