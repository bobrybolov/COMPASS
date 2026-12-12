"""Frozen XY→3D CHECK with the same declared roster as the XY branch."""
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash,RouteError
from .remote_contracts import read_json,digest,require,relative,RemoteError
from .learning_check_metrics import evaluate,summarize,POLICY,number
from .learning_reports import publish

UNIT='compass.experiment-check3d-unit/2'
REPORT='compass.experiment-check3d-report/2'


def location(root,xy,authority):
    return Path(root)/'check3d'/digest(dict(assembly=authority,check_selection=xy['selection_sha256']))


def token(row,source,authority):
    return _binding(row,source,digest(authority))


def _binding(row,source,assembly_sha):
    return dict(xy_unit_sha256=row['unit_sha256'],assembly_sha256=assembly_sha,source_id=source['id'],
        data_sha256=source['data']['sha256'],weights_sha256=row['weights_sha256'],route='XY_ASSEMBLED_3D',metric_policy=POLICY)


def _cached_read(path,loader,files,cache):
    # This cache exists for the intermediate snapshots of one execute()
    # only. The final publication independently reopens all inputs.
    stamp=tuple((str(f),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
                for f in files for s in [f.stat()])
    previous=cache.get(path) if cache is not None else None
    if previous and previous[0]==stamp:return previous
    item=loader(path)
    entry=(stamp,item,file_hash(path))
    if cache is not None:cache[path]=entry
    return entry


def collect(root,xy,authority,*,unit_cache=None):
    from .learning_check3d import read_unit
    from .learning_results import read_unit as read_xy
    root=Path(root);folder=location(root,xy,authority);folder.mkdir(parents=True,exist_ok=True)
    if xy.get('evaluation_plan_sha256') and authority is None:
        value=dict(schema=REPORT,selection_sha256=xy['selection_sha256'],assembly_sha256=digest(None),
            roster=[],rows=[],missing=[],unknown_rosters=[],summary=summarize([],[]),metric_policy=POLICY,
            expected_rows=0,known_expected_rows=0,completed_rows=0,numeric_complete=False,
            availability='NOT_APPLICABLE_XY_ONLY',evaluation_plan_sha256=xy['evaluation_plan_sha256'],
            CHECK_selection=False,scientific_qualification=False)
        return publish(root,folder,'CHECK3D_HEAD.json',value)
    assembly_sha=digest(authority)
    key=lambda r:tuple(r.get(k) for k in ('project_id','scene_id','target','variant','source_id'))
    by_key={key(r):r for r in xy['rows']};missing=[];rows=[]
    absent={key(r):r for r in xy['missing']}
    for slot in xy['roster']:
        row=by_key.get(key(slot))
        if row is None:
            reason=absent.get(key(slot),{})
            missing.append(dict(slot,**{k:v for k,v in reason.items() if k not in slot}))
            missing[-1].update(state=reason.get('state','WAIT_XY_CHECK'),reason=reason.get('reason','Нет XY CHECK этой единицы.'))
            continue
        try:
            from .learning_check3d_remote import names
            original_path=root/relative(row['unit_file'])
            require(original_path.resolve().is_relative_to(root.resolve()),
                    'LEARNING_CHECK3D_CHANGED','Чужая XY observation для CHECK 3D.')
            xmeta=read_json(original_path)
            xstamp,original,xhash=_cached_read(original_path,read_xy,
                [original_path.parent/n for n in names(xmeta)],unit_cache)
            source=original['source']
            require(xhash==row['unit_sha256'] and source['id']==slot['source_id']
                    and original['binding']['weights_sha256']==row['weights_sha256'],
                    'LEARNING_CHECK3D_CHANGED','Чужая XY observation для CHECK 3D.')
        except (OSError,ValueError,RouteError,RemoteError,KeyError) as error:
            if not xy.get('evaluation_plan_sha256'):raise
            missing.append(dict(slot,state='CHECK_CLOSURE_INVALID',reason=str(error)));continue
        if not source['provenance'].get('volume_IDs_confirmed'):
            missing.append(dict(slot,state='GT_3D_ID_SCOPE_UNCONFIRMED',reason='Связь исходных GT ID между Z не подтверждена.'));continue
        if authority is None:
            missing.append(dict(slot,state='WAIT_ASSEMBLY',reason='Выберите ранее замороженный комплект сборки. CHECK не подбирает метод.'));continue
        binding=_binding(row,source,assembly_sha)
        path=folder/'units'/digest(binding)/'result.json'
        if not (path.parent/'commit.json').exists():
            failure=path.parent/'failure.json';reason=read_json(failure) if failure.exists() else dict(state='WAIT_ASSEMBLY_RESULT',reason='Объёмная сборка не получена.')
            missing.append(dict(slot,**reason));continue
        try:
            meta=read_json(path)
            stamp,value,volume_hash=_cached_read(path,read_unit,
                [path.parent/relative(n) for n in ('result.json','commit.json',*meta['files'])],unit_cache)
            require(value['binding']==binding and value['source']==source,
                    'LEARNING_CHECK3D_CHANGED','Чужая единица CHECK 3D.')
            from .learning_assembly import common_extent
            verified=unit_cache.get(('observed',path)) if unit_cache is not None else None
            if common_extent(authority,source['target']) and verified!=(xstamp,stamp):
                from .learning_observed import read_payload
                import hashlib
                ob=original['xy_observed']
                with np.load((root/row['unit_file']).parent/'labels.npz',allow_pickle=False) as dat:core=dat['labels']
                full,_,g=read_payload((root/row['unit_file']).parent,ob,source,core,weights=row['weights_sha256'],
                    profile_sha=original['binding']['inference_profile_sha256'],runtime=original['actual_runtime'],
                    extent=common_extent(authority,source['target']))
                ab=read_json(path.parent/'assembly/binding.json')
                require(value.get('observed_label_sha256')==ob['label_sha256']
                        and ab['input_sha256']==hashlib.sha256(full.tobytes()).hexdigest()
                        and ab['grid']==g and ab['W_sha256']==ob['binding']['image_sha256']
                        and ab['support_sha256']==ob['binding']['support_sha256'],
                        'LEARNING_CHECK3D_CHANGED','Чужая XY observation для CHECK 3D.')
                if unit_cache is not None:unit_cache['observed',path]=(xstamp,stamp)
        except (OSError,ValueError,RouteError,RemoteError,KeyError) as error:
            if not xy.get('evaluation_plan_sha256'):raise
            missing.append(dict(slot,state='CHECK_CLOSURE_INVALID',reason=str(error)));continue
        rows.append(dict(row,state='COMPLETE' if all(number(value['metrics'],k) is not None for k in ('AP50','AP75')) else 'COMPLETE_UNDEFINED_METRIC',
            unit_file=str(path.relative_to(root)),unit_sha256=volume_hash,metrics=value['metrics'],method=value['method'],label_space='GLOBAL_3D'))
    missing.extend(xy.get('unknown_rosters',[]));summary=summarize(rows,xy['roster'],unknown=xy.get('unknown_rosters',[]))
    value=dict(schema=REPORT,selection_sha256=xy['selection_sha256'],assembly_sha256=digest(authority),roster=xy['roster'],
        rows=rows,missing=missing,unknown_rosters=xy.get('unknown_rosters',[]),summary=summary,metric_policy=POLICY,
        expected_rows=xy['expected_rows'],known_expected_rows=xy['known_expected_rows'],completed_rows=len(rows),
        numeric_complete=not missing and bool(rows) and all(r['state']=='COMPLETE' for r in rows),
        CHECK_selection=False,scientific_qualification=False)
    if xy.get('evaluation_plan_sha256'):value['evaluation_plan_sha256']=xy['evaluation_plan_sha256']
    return publish(root,folder,'CHECK3D_HEAD.json',value)


def execute(root,authority,*,python=None,boundary=lambda:None,progress=lambda **kw:None,xy=None):
    from .learning_results import latest_check,read_unit as read_xy
    from .learning_check3d import read_unit
    from .learning_data import arrays,require_volume_reference
    from .learning_assembly import assemble,validate_authority,common_extent
    from . import learning_observed as O
    from .full_route_data import save_npz
    import tifffile
    root=Path(root);xy=xy or latest_check(root)
    require(xy and xy.get('schema')=='compass.experiment-check-report/2','WAIT_XY_CHECK','Нужен CHECK v2.')
    if authority is None:return collect(root,xy,None)
    validate_authority(authority)
    from .learning_workflow import read_check
    if python is None and any(common_extent(authority,t) for t in authority['profiles']):
        from .learning_z_jobs import SIDECAR
        python=(read_check(root).get('executor') or {}).get('useg_python',SIDECAR)
    folder=location(root,xy,authority);folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'assembly.json',authority)
    unit_cache={}
    for index,row in enumerate(xy['rows']):
        boundary()
        src=root/relative(row['unit_file'])
        require(src.resolve().is_relative_to(root.resolve()) and file_hash(src)==row['unit_sha256'],
                'LEARNING_CHECK3D_CHANGED','Чужая XY observation для CHECK 3D.')
        original=read_xy(src);source=original['source']
        require(source['id']==row['source_id'] and original['binding']['weights_sha256']==row['weights_sha256'],
                'LEARNING_CHECK3D_CHANGED','Чужая XY observation для CHECK 3D.')
        unit=folder/'units'/digest(token(row,source,authority));path=unit/'result.json'
        if (unit/'commit.json').exists():
            try:read_unit(path)
            except (OSError,ValueError,RouteError,RemoteError,KeyError):
                if not xy.get('evaluation_plan_sha256'):raise
                continue
        else:
            try:
                require_volume_reference(source);image,truth,support=arrays(root/'pool',source)
                with np.load((root/row['unit_file']).parent/'labels.npz',allow_pickle=False) as data:mask=data['labels']
                extent=common_extent(authority,source['target']);observed_mask=None
                if extent:
                    b=original['binding']
                    require(b.get('xy_support_policy')==extent,'XZ_CONTEXT_REQUIRED','Нужна новая CHECK XY генерация на той же наблюдаемой опоре.')
                    observed_mask,_,_=O.read_payload((root/row['unit_file']).parent,original['xy_observed'],source,mask,
                        weights=b['weights_sha256'],profile_sha=b['inference_profile_sha256'],runtime=original['actual_runtime'],extent=extent,pool=root/'pool')
                    full_image,full_support,_=O.neutral(root/'pool',source,extent)
                else:full_image,full_support=image,support
                labels,diagnostics=assemble(observed_mask if extent else mask,full_image,full_support,source,authority,unit/'assembly',python=python,boundary=boundary,progress=progress)
                require(diagnostics['state']=='COMPLETE','PARTIAL_ASSEMBLY','Частичная сборка не получает численную CHECK-оценку.')
                metric=evaluate(truth,labels,support,source['geometry']['spacing_zyx_um'],'ORTHOGONAL')
                save_npz(unit/'labels.npz',dict(labels=labels));g=source['geometry']
                tifffile.imwrite(unit/'labels.ome.tif',labels,ome=True,compression='zlib',metadata=dict(axes='ZYX',PhysicalSizeZ=g['spacing_zyx_um'][0],PhysicalSizeY=g['spacing_zyx_um'][1],PhysicalSizeX=g['spacing_zyx_um'][2]))
                value=dict(schema=UNIT,binding=token(row,source,authority),source=source,geometry=g,metrics=metric,
                    method=diagnostics['method'],state='COMPLETE',label_space='GLOBAL_3D',CHECK_selection=False,scientific_qualification=False,
                    files={n:file_hash(unit/n) for n in ('labels.npz','labels.ome.tif','assembly/binding.json','assembly/authority.json','assembly/runtime.json','assembly/diagnostics.json','assembly/objects.json')})
                if extent:
                    value['xy_support_policy']=extent
                    value['observed_label_sha256']=original['xy_observed']['label_sha256']
                    value['files'].update({n:file_hash(unit/n) for n in ('assembly/assembly-commit.json','assembly/labels-context.npz')})
                atomic_json(path,value);atomic_json(unit/'commit.json',dict(sha256=file_hash(path),binding_sha256=digest(value['binding'])))
                (unit/'failure.json').unlink(missing_ok=True)
            except (OSError,ValueError,RouteError,RemoteError) as error:
                atomic_json(unit/'failure.json',dict(state=getattr(error,'code','WAIT_GT'),reason=str(error)))
        # Match XY publication granularity for a multi-arm evaluation.
        # Each volume is already durable. Publish the first result and each
        # complete field, keeping older single-arm checkpoints unchanged.
        if (index and xy.get('evaluation_plan_sha256') and index+1<len(xy['rows'])
                and xy['rows'][index+1]['source_id']==row['source_id']):
            continue
        value=collect(root,xy,authority,unit_cache=unit_cache)
        progress(stage='CHECK_3D',target=source['target'],completed=value['completed_rows'],total=value['expected_rows'] or value['known_expected_rows'])
    return collect(root,xy,authority)
