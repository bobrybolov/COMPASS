"""Read-only P09 / XY / legacy inputs and snapshots of the entire expected roster."""
from __future__ import annotations
import copy,json,sqlite3
from pathlib import Path
import numpy as np
import tifffile
from .analysis_contracts import *


def readonly_project(directory):
    """Never acquire the old writer, recover jobs or change an authority marker."""
    root=Path(directory).expanduser().resolve();db=root/'project.sqlite3'
    with sqlite3.connect(db.as_uri()+'?mode=ro',uri=True) as connection:
        metadata={k:json.loads(v) for k,v in connection.execute('SELECT key,value FROM metadata')}
        require(metadata.get('schema')=='czi-route.project/1','ANALYSIS_PROJECT','Неизвестный проект.')
        records={(k,key):json.loads(v) for k,key,v in connection.execute('SELECT kind,id,value FROM records WHERE kind IN (\'scene\',\'file\',\'czi\',\'window\',\'prepared\',\'rating\')')}
    return dict(directory=str(root),metadata=metadata,records=records)

def locate_native_files(project,paths):
    """Bind received originals by full SHA; never modify the source database."""
    from .czi import source_identity
    project=copy.deepcopy(project);locations={}
    for file_id,path in paths.items():
        key=('file',file_id) if ('file',file_id) in project['records'] else ('czi',file_id);record=project['records'].get(key);require(record,'ANALYSIS_NATIVE_SOURCE','Нет зарегистрированного CZI.');binding=file_binding(path)
        require(binding['sha256']==record.get('content_sha256'),'ANALYSIS_NATIVE_SOURCE','Выбранный CZI отличается от исходного по полному SHA256.')
        record.update(path=binding['path'],identity=source_identity(Path(binding['path'])));locations[file_id]=binding
    project['local_native_files']=locations;return project

def native_binding(project,scene_id,target,unit=None):
    if not project:return None
    records=project['records'];scene=records.get(('scene',scene_id))
    if not scene or target not in scene.get('channel_map',{}):return None
    record=records.get(('file',scene['file_id'])) or records.get(('czi',scene['file_id']))
    if not record:return None
    preparation_generation=None
    if unit:
        expected=unit.get('preparation_sha256');prepared=records.get(('prepared',scene_id))
        if expected:
            if not prepared or prepared.get('stale') or identity(prepared['manifest'])!=expected:return None
            from .prepared import validate_binding
            try:validate_binding(prepared['manifest'],scene,strict=True)
            except (RouteError,ValueError,KeyError):return None
            manifest=prepared['manifest']
            if manifest.get('schema')=='czi-route.preparation/1':
                pin=manifest.get('model_preparation_generation',{}).get(target)
                if pin:preparation_generation=dict(sha256=pin,manifest_sha256=expected)
        elif not unit.get('P09_unit',{}).get('binding',{}).get('source_sha256') or unit.get('P09_unit',{}).get('binding',{}).get('source_sha256')!=record.get('content_sha256'):return None
    from .czi import assert_source
    try:
        path=assert_source(record);binding=file_binding(path);require(binding['sha256']==record.get('content_sha256'),'ANALYSIS_NATIVE_SOURCE','Raw SHA256 не совпал с зарегистрированным оригиналом.');kind='ORIGINAL_CZI';reason=None
    except (OSError,RouteError):binding=None;kind='REGISTERED_NATIVE_GEOMETRY';reason='ORIGINAL_CZI_NOT_AVAILABLE_LOCALLY'
    # Registered acquisition geometry remains usable for coordinate margins even
    # when the original signal is still remote. It never supplies raw values.
    result=dict(kind=kind,file=binding,raw_reason=reason,file_record={k:record[k] for k in ('id','path','identity','mosaic')},scene={k:scene[k] for k in ('id','selectors','shape_yx','channel_map','source_z','spacing_xyz_um')},target=target,registration='VERIFIED_SAME_SOURCE_SCENE_AXES',coordinate_error_xyz_um=[0.,0.,0.],role='NATIVE_RAW',unit='ADU',acquisition=dict(metadata_sha256=record.get('metadata_sha256'),settings={k:v for k,v in record.get('field_dictionary',{}).items() if not isinstance(v.get('values'),list) or len(v.get('values',[]))<20}),spacing_zyx_um=list(reversed(scene['spacing_xyz_um'])),origin_xyz_um=[0.,0.,0.],source_z=scene['source_z'],axes='ZYX',transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')
    if preparation_generation:result['preparation_generation']=preparation_generation
    # P05 acquisition strata are scoped to the selected scene and channel.
    # Unlike a file name or incomplete file-wide tags, they already carry the
    # registered instrument conditions and can address a qualified RAW bridge.
    family=(scene.get('acquisition_strata') or {}).get(target)
    if isinstance(family,str) and re.fullmatch('[0-9a-f]{64}',family):
        result['acquisition_family']=family
    return result

def _descriptor(project,scene,target,variant,kind,*,state='MISSING',reason=None,**extra):
    require(target in TARGETS and project and scene and variant,'ANALYSIS_SOURCE','Нужны project/scene/target/variant.')
    extra.setdefault('role','PROJECT')
    return dict(project_id=project,scene_id=scene,target=target,variant=variant,source_kind=kind,state=state,reason=reason,**extra)

def analysis_groups(descriptor):
    combinations={}
    partial=(descriptor.get('upstream') or {}).get('allow_declared_gaps') is True
    available={}
    for u in descriptor['units']:
        if partial and u['state']!='READY':
            continue
        operator=(u.get('method','MISSING'),u.get('profile_sha256'))
        combinations.setdefault((u.get('mode','UNKNOWN'),u['target']),set()).add(operator)
        if partial:
            available.setdefault((u['target'],u.get('channel_release_id')),set()).add(operator)
    multi=any(len({m for m,h in values})>1 or len({h for m,h in values if h})>1 for values in combinations.values())
    ambiguous=any(any(len({h for method,h in values if method==m and h})>1 for m,_ in values) for values in combinations.values())
    groups={}
    for u in descriptor['units']:
        method,profile=u.get('method','MISSING'),u.get('profile_sha256','MISSING')
        options=available.get((u['target'],u.get('channel_release_id')),())
        if partial and u['state']!='READY' and u.get('channel_release_id') and len(options)==1:
            method,profile=next(iter(options))
        group=descriptor['id']+'|'+u.get('mode','UNKNOWN')
        groups[u['key']]=group+('|'+method if multi else '')+('|'+str(profile) if ambiguous else '')
    return groups

def _xy_grid(g):
    origin=g.get('origin_zyx_um',[g['source_z'][0]*g['spacing_zyx_um'][0],0.,0.])
    return dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',context_source_z=g['source_z'],core_source_z=[g['source_z'][i] for i in g['core_indices']],shape_yx=g['shape_zyx'][1:],spacing_zyx_um=g['spacing_zyx_um'],origin_xyz_um=[origin[2],origin[1],origin[0]-g['source_z'][0]*g['spacing_zyx_um'][0]])

def _xy_unit(path,unit=None):
    from .xy_volume_runtime import read as checked
    path=Path(path);u=checked(path) if unit is None else unit;require(u['state']=='COMPLETE','ANALYSIS_PARTIAL_SOLUTION','Частичная сборка не является полной маской.')
    root=path.parent
    labels=root/('labels_context.ome.tif' if u['grid']['extent']=='OBSERVED_CONTEXT' else 'labels_core.ome.tif')
    native_input=read(root/'input/input.json')
    provenance=native_input['provenance']
    value=dict(expected_object_count=u['object_count_core'],grid=_xy_grid(u['grid']),labels=file_binding(labels),support=file_binding(root/'input/observation_support.ome.tif'),upstream=file_binding(path),source_files=[file_binding(root/n) for n in ('commit.json','profile.json','runtime.json','input/input.json','nodes.json','candidates.json','diagnostics.json')],assembly_graph_files={k:file_binding(root/(k+'.json')) for k in ('nodes','candidates')},extent=u['grid']['extent'],route='SLICE_2D_STITCH_ANISOTROPIC',mode=u['mode'],method=u['method'],profile_sha256=u['binding']['profile_sha256'],model_sha256=provenance['weights_sha256'],prepared_input_sha256=provenance['model_input_sha256'],preparation_sha256=provenance['preparation_sha256'],runtime=provenance['model_runtime'],assembly_diagnostics=file_binding(root/'diagnostics.json'),environment_kind=u['environment_kind'],observed_support_authority='UPSTREAM_RECTANGULAR_ACQUIRED',role=u['role'],logit_basis='YX_SINGLE')
    value.update(inference_profile_sha256=provenance['inference_profile_sha256'],model_input_contract_sha256=identity(dict(dtype='float32',axes='ZYX',normalization='EXPLICIT_PROJECT_W')))
    if 'qc_diagnostics/manifest.json' in u['files']:
        value['qc_diagnostics']=file_binding(root/'qc_diagnostics/manifest.json')
        value['source_files'].extend(file_binding(root/n) for n in u['files'] if n.startswith('qc_diagnostics/'))
    return value


def resolve_segmentation(source_ref,*,original_project=None,progress=lambda **kw:None):
    """The snapshot may be partial. It never follows a remote URL or sends a job."""
    p=Path(source_ref).expanduser().resolve()
    if p.is_dir():
        marker=p/'RETURN_INDEX.json'
        # Case-insensitive filesystems can resolve the internal pipeline index
        # under this name too. Keep malformed portable archives visible as errors.
        if marker.is_file() and read(marker).get('schema')!='compass.xy-volume-return-index/1':
            p=marker
        else:
            candidates=[p/n for n in ('auto-report.json','report.json','unit.json','plan.json') if (p/n).is_file()]
            require(candidates,'ANALYSIS_SOURCE','В каталоге нет поддержанного результата.');p=candidates[0]
    value=read(p);schema=value.get('schema');rows=[];evidence=[];project_id=value.get('project_id');upstream={}
    if isinstance(original_project,(str,Path)):original_project=readonly_project(original_project)
    from .analysis_received import RETURN_SCHEMAS,find_index
    if schema in RETURN_SCHEMAS or schema in ('compass.xy-volume-report/1','compass.xy-volume-unit/1') and find_index(p):
        from .analysis_received import resolve
        received=resolve(p,progress=progress);project_id=received['project_id'];rows=received['rows'];upstream=received['upstream'];evidence=received['evidence'];p=Path(received['source_path'])
    elif schema=='compass.xy-volume-auto-report/1':
        from .xy_volume_auto import read_report
        result=read_report(p);nested=resolve_segmentation(p.parent/result['project']['file'],original_project=original_project)
        nested['upstream']['automatic_selection']=result
        from .xy_volume_selection import read_set,read_report as method_report
        selected_path=p.parent/result['selected_set']['file'];selected=read_set(selected_path)
        nested['upstream']['method_selection']=[method_report(selected_path.parent/r['selection_file']) for r in selected['selected'].values()]
        from .xy_volume_workflow import read_report as volume_report
        nested['upstream']['CHECK_reports']=[volume_report(p.parent/result['check']['file'])]
        if result.get('xy_check_abc'):
            ref=result['xy_check_abc']
            binding=file_binding(inside(p.parent,ref['file']))
            require(binding['sha256']==ref['sha256'],'XY_ABC_CHANGED','Изменено сохранённое сравнение XY.')
            nested['upstream']['xy_check_abc']=binding
            nested['evidence'].append(binding)
        nested['source_path']=str(p);nested['evidence'].append(file_binding(p));nested=sealed({k:v for k,v in nested.items() if k!='id'});return nested
    elif schema=='compass.xy-volume-report/1':
        from .xy_volume_workflow import read_report
        result=read_report(p);upstream['xy_report']=result
        frozen=p.parent.parent/'frozen/selected-set.json'
        if p.parent.name=='project' and frozen.is_file():
            # The project's received report is available before auto-report.
            # Its registered parent still supplies the frozen TRAIN decision.
            from .xy_volume_selection import read_set,read_report as method_report
            selected=read_set(frozen);require(selected['project_id']==project_id,'ANALYSIS_PROJECT_MISMATCH','Комплект сборки другого проекта.')
            for row in result['rows']:
                chosen=selected['selected'].get(row['target']);require(chosen and row['method']==chosen['method'],'ANALYSIS_ASSEMBLY_SET','Результат не соответствует замороженному методу канала.')
                if row.get('profile_sha256'):require(row['profile_sha256']==identity(read(frozen.parent/chosen['profile_file'])),'ANALYSIS_ASSEMBLY_SET','Параметры сборки отличаются от замороженного комплекта.')
            upstream['frozen_assembly_set']=selected;upstream['method_selection']=[method_report(frozen.parent/r['selection_file']) for r in selected['selected'].values()];evidence.append(file_binding(frozen))
            check=p.parent.parent/'check/report.json'
            if check.is_file():
                checked=read_report(check);require(checked['project_id']==project_id,'ANALYSIS_PROJECT_MISMATCH','CHECK другого проекта.');upstream['CHECK_reports']=[checked];evidence.append(file_binding(check))
        if result.get('model_origin'):
            evidence.extend(file_binding(inside(p.parent,n)) for n in result['model_origin']['files']);evidence.append(file_binding(p.parent/'model-origin.json'))
            upstream['training']=[dict(file=n,sha256=h,value=read(inside(p.parent,n)) if not n.endswith('.jsonl') else [__import__('json').loads(line) for line in inside(p.parent,n).read_text().splitlines() if line.strip()]) for n,h in result['model_origin']['files'].items() if n.endswith(('training-report.json','model_manifest.json','selection.json','adaptive-report.json','events.jsonl'))]
        planned={r['key']:r for r in read(p.parent/'plan.json')['units']}
        for row in result['rows']:
            declared=planned[row['key']];kwargs=dict(state='MISSING',reason=row.get('reason') or row['state'],mode=row['mode'],method=row['method'],upstream_unit_key=row['key'],profile_sha256=row.get('profile_sha256') or declared.get('profile_sha256'),role=result['scope'],route='SLICE_2D_STITCH_ANISOTROPIC',environment_kind=result['environment_kind'])
            if row.get('unit') and row['state']!='PARTIAL_SOLUTION':
                kwargs.update(_xy_unit(inside(p.parent,row['unit'])));kwargs.update(state='READY',reason=None)
            r=_descriptor(project_id,row['scene_id'],row['target'],row['mode']+'|'+row['method']+'|'+str(row.get('profile_sha256','MISSING')), 'XY',**kwargs)
            rows.append(r)
    elif schema=='compass.xy-volume-unit/1':
        kwargs=_xy_unit(p);project_id=value['project_id'];rows=[_descriptor(project_id,value['scene_id'],value['target'],value['mode']+'|'+value['method']+'|'+value['binding']['profile_sha256'],'XY',state='READY',reason=None,**kwargs)]
    elif schema=='czi-route.project-application/1':
        from .application_outputs import verify_prediction
        require(identity({k:v for k,v in value.items() if k!='plan_id'})==value['plan_id'],'ANALYSIS_P09_PLAN','Изменён P09 plan.')
        root=p.parent;ledger=read(root/'ledger.json');require(ledger['plan_id']==value['plan_id'],'ANALYSIS_P09_PLAN','Другой P09 ledger.')
        source_root=root.parent.parent
        if original_project is None and (source_root/'project.sqlite3').exists():original_project=readonly_project(source_root)
        for unit in value['units']:
            current=ledger['units'][unit['key']];kwargs=dict(state='MISSING',reason=','.join(current.get('reasons',[])) or current['state'],mode=unit['binding']['arm'],method='COMMON_3D_DYNAMICS',role=unit['role'],environment_kind=unit.get('data_kind','UNKNOWN'),upstream_unit_key=unit['key'])
            if current['state']=='DONE':
                folder=inside(source_root,current['result_path']);m=verify_prediction(folder,unit)
                require(file_hash(folder/'inference_manifest.json')==current['manifest_sha256'],'ANALYSIS_P09_SOURCE','Изменён committed P09 manifest.')
                kwargs.update(state='READY',reason=None,grid=unit['grid'],labels=file_binding(folder/'labels_context.ome.tif'),support=None,upstream=file_binding(folder/'inference_manifest.json'),source_files=[file_binding(folder/n) for n in m['files']],P09_unit=unit,P09_folder=str(folder),route=m['route_id'],mode=unit['binding']['arm'],method='COMMON_3D_DYNAMICS',profile_sha256=m['route_profile_sha256'],model_sha256=unit['binding'].get('checkpoint_sha256',unit['binding'].get('model_sha256')),prepared_input_sha256=unit['binding'].get('working_sha256'),preparation_sha256=unit['binding'].get('preparation_sha256'),runtime=unit.get('runtime'),environment_kind=unit.get('data_kind','UNKNOWN'),role=unit['role'],diagnostic_fields=file_binding(folder/'fields.npz'),logit_basis='THREE_ORIENTATION_SUM')
            rows.append(_descriptor(project_id,unit['source']['id'],unit['target'],unit['binding']['arm'],'P09',**kwargs))
    elif schema=='compass.xy-volume-measurement-export/1':
        from .xy_volume_measure import read_export
        result=read_export(p);u=read(p.parent/'source/unit.json');project_id=u['project_id']
        root=p.parent/'source';kwargs=dict(grid=_xy_grid(u['grid']),labels=file_binding(root/('labels_context.ome.tif' if u['grid']['extent']=='OBSERVED_CONTEXT' else 'labels_core.ome.tif')),support=file_binding(root/'input/observation_support.ome.tif'),upstream=file_binding(root/'unit.json'),source_files=[file_binding(root/'commit.json')],route='SLICE_2D_STITCH_ANISOTROPIC',mode=u['mode'],method=u['method'],profile_sha256=u['binding']['profile_sha256'],model_sha256=None,prepared_input_sha256=u['binding']['input_sha256'],runtime=None,environment_kind=u['environment_kind'],role=u['role'])
        rows=[_descriptor(project_id,u['scene_id'],u['target'],u['mode']+'|'+u['method'],'XY_PACKET',state='READY',reason=None,**kwargs)]
        upstream['legacy_measurement']=result['measurements']
    elif schema=='czi-route.observed-measurements/1':
        from .measurements import validate_measurement_plan,measurement_snapshot
        from .measurement_contract import read_report
        root=p.parent;plan=read(root/'plan.json');validate_measurement_plan(plan,executing=False);_,_,ledger=measurement_snapshot(root,plan);result,_,_=read_report(root,plan,ledger);project_id=plan['project_id']
        upstream['legacy_measurement']=result
        for unit in plan['units']:
            current=ledger['units'][unit['key']];kwargs=dict(state='MISSING',reason=','.join(current.get('reasons',[])) or current['state'],mode=unit['arm_id'],method='LEGACY_OBSERVED',role=unit['role'],environment_kind='SYNTHETIC' if plan['analytic'] else 'REAL',upstream_unit_key=unit['key'])
            if current['state']=='DONE':kwargs.update(state='READY',reason=None,grid=unit['grid'],legacy_unit=unit,legacy_root=str(root),upstream=file_binding(root/'units'/unit['key']/'commit.json'),source_files=[],role=unit['role'],route='LEGACY_P10',method='LEGACY_OBSERVED',mode=unit['arm_id'],runtime=None,model_sha256=None,prepared_input_sha256=None,profile_sha256=identity(plan['profile']),environment_kind='SYNTHETIC' if plan['analytic'] else 'REAL')
            if current['state']=='DONE' and unit['source_kind']=='ANALYTIC_FIXTURE' and unit.get('native'):
                kwargs['native']={**unit['native'],'kind':'LEGACY_ANALYTIC_NPZ','file':file_binding(inside(Path(root).parent.parent,unit['artifact'])),'environment_kind':'SYNTHETIC','coordinate_error_xyz_um':[0.,0.,0.],'registration':'VERIFIED_SAME_SOURCE_SCENE_AXES','target':unit['target']}
            rows.append(_descriptor(project_id,unit['name'],unit['target'],unit['arm_id'],'LEGACY_P10',**kwargs))
    elif schema=='compass.experiment-application-analysis/1':
        from .learning_application_analysis import resolve
        project_id,rows,upstream,evidence=resolve(p)
    elif schema=='compass.experiment-onboarding-analysis-source/1':
        from .experiment_onboarding_analysis import resolve
        project_id,rows,upstream,evidence=resolve(p)
    elif schema=='compass.analysis-input/1':
        verify_sealed(value,'compass.analysis-input/1');project_id=value['project_id'];rows=copy.deepcopy(value['units']);upstream=value.get('upstream',{})
        require(value['environment_kind']=='SYNTHETIC','ANALYSIS_INPUT_AUTHORITY','Прямой fixture-вход разрешён только как явно SYNTHETIC; реальные маски проходят upstream reader.')
        for row in rows:
            require(row['environment_kind']=='SYNTHETIC','ANALYSIS_INPUT_AUTHORITY','Смешаны роли входов.')
            if row['state']=='READY':
                check_binding(row['labels']);check_binding(row['support'])
    else:raise RouteError('ANALYSIS_SOURCE_SCHEMA','Выберите полученный RETURN_INDEX, P09 plan, XY report/unit, legacy measurement или analysis SYN fixture.',schema=schema)
    require(rows and all(r['project_id']==project_id for r in rows),'ANALYSIS_PROJECT_MISMATCH','Смешаны проекты.')
    if original_project:require(original_project['metadata']['id']==project_id,'ANALYSIS_PROJECT_MISMATCH','Native источник относится к другому проекту.')
    if original_project:
        from .analysis_contrasts import registered_windows
        upstream['window_contrasts']=registered_windows(original_project)
    for row in rows:
        if original_project:
            row['native']=native_binding(original_project,row['scene_id'],row['target'],row)
            row['native_channels']={t:native_binding(original_project,row['scene_id'],t,row) for t in TARGETS if t in (original_project['records'].get(('scene',row['scene_id'])) or {}).get('channel_map',{})}
            if row['native'] is None:row['native_binding_reason']='NATIVE_PREPARATION_GEOMETRY_OR_SOURCE_UNCONFIRMED'
            row['source_file_id']=(original_project['records'].get(('scene',row['scene_id'])) or {}).get('file_id',row['scene_id'])
        row.setdefault('native',None);row.setdefault('source_file_id',row['scene_id']);row.setdefault('role','PROJECT')
        row['key']=identity({k:v for k,v in row.items() if k!='key'})
    require(len({r['key'] for r in rows})==len(rows),'ANALYSIS_DUPLICATE','Повтор входной единицы.')
    return sealed(dict(schema='compass.analysis-descriptor/1',project_id=project_id,biological_n=1,source_path=str(p),original_project_directory=original_project['directory'] if original_project else None,local_native_files=(original_project or {}).get('local_native_files',{}),evidence=[file_binding(p),*evidence],units=rows,upstream=upstream,scientific_qualification=False))

def load_unit(unit):
    require(unit['state']=='READY','ANALYSIS_UNIT_NOT_READY','У ожидаемой единицы ещё нет маски.')
    for item in [unit.get('upstream'),*unit.get('source_files',[])]:
        if item:check_binding(item)
    if unit['source_kind']=='XY_RETURN':
        from .analysis_received import load_arrays
        return load_arrays(unit)
    if unit['source_kind']=='EXPERIMENT_APPLICATION_V2':
        from .learning_application_analysis import load_arrays
        return load_arrays(unit)
    if unit['source_kind']=='LEGACY_P10':
        from .measurements import load_measurement_input
        labels,support,_,_,_=load_measurement_input(Path(unit['legacy_root']).parent.parent,unit['legacy_unit']);return labels,support
    labels=tifffile.imread(check_binding(unit['labels']));support=tifffile.imread(check_binding(unit['support'])) if unit.get('support') else np.ones(labels.shape,np.uint8)
    if labels.ndim==2:labels=labels[None]
    if support.ndim==2:support=support[None]
    from .analysis_geometry import validate
    validate(labels,support,unit['grid']);return labels,support
