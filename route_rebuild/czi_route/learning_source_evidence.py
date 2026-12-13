"""Frozen TRAIN/CHECK ingestion independent of editable project annotation DBs."""
from copy import deepcopy
from pathlib import Path
import numpy as np
from .core import TARGETS,atomic_json,RouteError
from .remote_contracts import read_json,digest,require,RemoteError
from .analysis_contracts import sealed,verify_sealed
from . import experiment_manager as E,learning_data as D
from .learning_catalog_contracts import (SOURCE_SET,ORIGIN,pointer,child,supplement,acquisition,
    canonical_source,read_evidence,capture_closure,read_bound,verify_acquisition,registered_sample)


def export_sources(root,source_ids,destination):
    value=E.read(root);destination=Path(destination).resolve();destination.mkdir(parents=True,exist_ok=True)
    rows=[]
    for sid in source_ids:
        row=deepcopy(value['sources'][sid]);require(row['role'] in ('TRAIN','CHECK'),'CATALOG_ROLE','Экспортируйте явный TRAIN/CHECK.')
        require(row['environment']=='SYNTHETIC' or row.get('catalog_evidence'),'CATALOG_EXPORT_CLOSURE_MISSING','Для прежней REAL reference сначала закрепите полное замыкание каталога.')
        capture_closure(root,destination,row);E.capture(destination,E.checked(root,row['data']),expected_sha256=row['data']['sha256']);rows.append(row)
    manifest=sealed(dict(schema=SOURCE_SET,experiment_id=value['experiment_id'],sources=rows,scientific_qualification=False))
    file=destination/'sources.json'
    if file.exists():require(read_json(file)==manifest,'CATALOG_EXPORT_CONFLICT','Папка уже содержит другую редакцию.')
    else:atomic_json(file,manifest)
    return file


def _portable(root,path,value,manifest,origin,*,project_id,selected,boundary,progress):
    manifest=verify_sealed(manifest,SOURCE_SET)
    require(manifest['experiment_id']==value['experiment_id'],'CATALOG_PROJECT','Архив другого эксперимента.')
    rows=[];missing=[]
    for old in manifest['sources']:
        if old.get('target') not in selected:continue
        boundary()
        try:
            row=canonical_source(value,old);project=value['projects'][row['project_id']]
            require(project_id is None or E.canonical(value,project_id)==E.canonical(value,row['project_id']),'CATALOG_PROJECT','Набор относится к другому проекту.')
            require(row['environment']==project['environment'] and row['biological_unit_id']==project['biological_unit_id']
                    and row['role'] in ('TRAIN','CHECK'),'CATALOG_PROJECT','Чужой образец, канал или роль.')
            image,labels,support=D.arrays(path.parent,old);evidence=read_evidence(path.parent,old)
            require(labels is not None and row['reference_ready'],'CATALOG_SOURCE_RELEASE','Нет готовой GT.')
            if project['environment']=='REAL':
                require(evidence and evidence['kind']=='SOURCE' and evidence['verified_facts'].get('complete_core') is True,
                        'CATALOG_SOURCE_RELEASE','Не подтверждены полнота GT и исходная acquisition.')
                verify_acquisition(value,row)
            capture_closure(path.parent,root,old);row['data']=E.capture(root,E.checked(path.parent,old['data']))
            if not row.get('catalog_evidence'):
                require(project['environment']=='SYNTHETIC','CATALOG_SOURCE_RELEASE','REAL reference требует исходное дополнение с GT/W.')
                row['catalog_evidence']=supplement(root,kind='SOURCE',original=dict(data_sha256=row['data']['sha256']),files=[E.capture(root,path,expected_sha256=origin['sha256'])],
                    facts=dict(reference='VALID_EMPTY' if not np.any(labels) else 'READY',complete_core=True,
                               expected_source_z=row['geometry']['source_z'],provided_source_z=row['geometry']['source_z'],
                               volume_IDs_confirmed=row['provenance'].get('volume_IDs_confirmed') is True,engineering_only=True),missing=[])
            row['origin']=dict(kind=ORIGIN);rows.append(row)
            progress(stage='SOURCE',scene=row['scene_id'],target=row['target'],completed=len(rows),total=len(manifest['sources']))
        except (OSError,ValueError,KeyError,RemoteError,RouteError) as error:
            missing.append(dict(scene=old.get('scene_id'),target=old.get('target'),role=old.get('role'),state=getattr(error,'code','SOURCE_MISSING'),reason=str(error)))
    return rows,missing,[origin]


def _volume_evidence(manifest, authority_path):
    """Read only the requested approval and the pinned Mac roster metadata.

    TRAIN never opens CHECK masks. The two schemas prove different things.
    The native receipt binds immutable references, the Mac intake binds
    original tasks, current versions and snapshots.
    """
    if not authority_path:return None,[]
    from . import real_data
    receipt,origin=read_bound(authority_path)
    refs=[origin]
    if receipt.get('schema')==real_data.SCHEMA:
        owner=real_data.bundle(authority_path,verify=False)
        require(owner==receipt,'CATALOG_INPUT_CHANGED','Изменён исходный набор GT.')
        for name in ('source/tasks.json','source/selection.json'):
            ref=pointer(child(Path(origin['path']).parent,name))
            require(ref['sha256']==owner['files'][name]['sha256'],'CATALOG_INPUT_CHANGED','Изменён исходный набор GT.')
            refs.append(ref)
    else:
        scope=manifest.get('project_binding') or {}
        require(receipt.get('schema')=='compass.operator-native-volume-reference-authority/1'
                and receipt.get('authority')=='OWNER_IN_THIS_CHAT'
                and receipt.get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS'
                and receipt.get('all_18_references_confirmed') is True
                and receipt.get('project_id')==manifest['project_id']==scope['project_id']
                and receipt.get('sample_id') and receipt['sample_id']==scope['sample_id']
                and receipt.get('native_audit_sha256')==manifest['original_manifest_sha256']
                and isinstance(receipt.get('reference_sha256'),dict) and len(receipt['reference_sha256'])==18,
                'GT_3D_ID_SCOPE_UNCONFIRMED','Подтверждение ID относится к другому составу или редакции GT.')
    return receipt,refs


def _volume_proof(manifest, row, current, receipt, refs):
    """Cross-check a single target. Never infer identity from labels or counts."""
    from . import real_data
    from .remote_contracts import sha256
    task=row['task'];key=task['id'];snapshot=row['snapshot']['sha256']
    declared=(manifest.get('volume_references') or {}).get(key)
    if declared is not None and declared!=dict(snapshot_sha256=snapshot,volume_IDs_confirmed=True):
        require(receipt is None,'GT_3D_ID_SCOPE_UNCONFIRMED','Подтверждение ID не соответствует снимку GT.')
        return None  # An unconfirmed declaration does not disqualify XY.
    if receipt is None:
        if declared:return 'EXACT_RELEASE_DECLARATION'
        if manifest.get('schema')==real_data.SCHEMA:return 'PINNED_MAC5_OWNER_GT_INTAKE_V1'
        return None
    if receipt['schema']==real_data.SCHEMA:
        old=[s['targets'][task['target']] for s in receipt['sources']
             if s['scene_key']==task['scene_key'] and s['role']==task['role']]
        require(len(old)==1 and old[0]['task']==task and all(old[0][name]['sha256']==row[name]['sha256']
                for name in ('snapshot','current')) and (all(current['reviewed']) or
                manifest.get('complete_references',{}).get(key,{}).get('complete_acquired_core') is True),
                'GT_3D_ID_SCOPE_UNCONFIRMED','Текущая GT отличается от проверенного набора Mac.')
        return 'PINNED_MAC5_OWNER_GT_INTAKE_V1'
    proof=manifest.get('volume_id_authorities',{}).get(key) or {}
    require(proof.get('authority')=='OWNER_CONFIRMED_EXACT_NATIVE_REFERENCE'
            and proof.get('authority_receipt_sha256')==refs[0]['sha256']
            and proof.get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS'
            and proof.get('complete_acquired_core') is True and all(current['reviewed'])
            and proof.get('source_sha256')==snapshot==current['snapshot']['sha256']
            and all(proof[k]==task[k]==current[k] for k in ('original_reference_id','original_reference_sha256'))
            and receipt['reference_sha256'].get(sha256(proof['original_reference_id']))==sha256(proof['original_reference_sha256']),
            'GT_3D_ID_SCOPE_UNCONFIRMED','Подтверждение ID не соответствует снимку GT.')
    return proof['authority']


def inspect(root,path,project_id,selected=TARGETS,*,volume_authority=None,boundary=lambda:None,progress=lambda **kw:None):
    value=E.read(root);path=Path(path).resolve();manifest,origin=read_bound(path)
    require(not volume_authority or manifest.get('schema') in ('compass.xy-training-input/1','compass.xy-check-input/1'),
            'GT_3D_ID_SCOPE_UNCONFIRMED','Подтверждение ID можно приложить только к исходному набору XY.')
    if manifest.get('schema')==SOURCE_SET:return _portable(root,path,value,manifest,origin,project_id=project_id,selected=selected,boundary=boundary,progress=progress)
    require(project_id is not None and E.canonical(value,project_id) in value['projects'],'CATALOG_PROJECT','Выберите проект источников.')
    pid=E.canonical(value,project_id);project=value['projects'][pid]
    require(project['environment']=='REAL','CATALOG_PROJECT','Mac/XY данные нельзя выдать за SYN.')
    package_pid=manifest.get('project_id')
    sample=None;sample_ref=None
    if package_pid:
        require(E.canonical(value,package_pid)==pid,'CATALOG_PROJECT','Пакет другого проекта.')
        from .xy_data import validate
        validate(path,manifest.get('role'))
        sample=registered_sample(value['projects'][package_pid]['directory'])
        binding=sealed(dict(schema='compass.catalog-sample-binding/1',project_id=package_pid,sample=sample))
        file=Path(root)/'catalog/evidence'/(binding['id']+'.json');atomic_json(file,binding);sample_ref=E.capture(root,file)
    else:
        from .real_data import bundle
        bundle(path,verify=False)  # Legacy one-n packages are bound by their pinned native tasks.
    from .xy_data import volume
    from .real_training_data import snapshot_arrays,checked_file
    from .training_plan import explicit_normalization
    import tifffile
    receipt,proof_inputs=_volume_evidence(manifest,volume_authority)
    authority_files=[E.capture(root,Path(i['path']),expected_sha256=i['sha256']) for i in proof_inputs]
    rows=[];missing=[];inputs=[origin,*proof_inputs]
    selected=[t for t in TARGETS if t in selected];require(selected,'CATALOG_TARGET','Выберите каналы.')
    sources=manifest.get('sources',[])
    require(sources and len({s['scene_key'] for s in sources})==len(sources),'CATALOG_ROSTER','Пустой или повторный состав источников.')
    for source in sources:
        role='TRAIN' if source.get('role') in ('TRAIN','TRAIN_DEVELOPMENT') else 'CHECK' if source.get('role') in ('CHECK','CHECK_DEVELOPMENT') else None
        if role is None:continue
        for target in selected:
            boundary()
            try:
                if sample:
                    matches=[s for s in sample['selected'] if E.scene_key(value,package_pid,s['scene_key'])==E.scene_key(value,package_pid,source['scene_key'])]
                    allowed=('TRAIN','TRAIN_DEVELOPMENT') if role=='TRAIN' else ('CHECK','CHECK_DEVELOPMENT')
                    require(len(matches)==1 and matches[0]['role'] in allowed,'CATALOG_SOURCE_ROLE_CONFLICT','Сцена имеет другую роль в замороженной выборке проекта.')
                require(target in source['targets'],'CATALOG_TARGET_MISSING','Нет GT выбранного канала.')
                old=source['targets'][target];task=old['task']
                require(task['target']==target and task['role']==source['role'] and task['scene_key']==source['scene_key']
                        and task['channel_index']==TARGETS.index(target),'CATALOG_TARGET_ROLE','Изменены канал, роль или native scope GT.')
                if role=='CHECK':require(old.get('releases'),'CATALOG_CHECK_RELEASE','CHECK не имеет закреплённого GT release.')
                image,_,support,geometry=volume(path,source,target,release=role=='CHECK',
                    owner_completion=role=='TRAIN' and manifest.get('owner_completion') in ('USER_STATED','USER_STATED_2026_11_02'),connect_xy=False)
                labels,original_support,review,current=snapshot_arrays(path.parent,source,target)
                require(labels.dtype==np.uint32 and labels.shape==image.shape and np.array_equal(original_support,support)
                        and support.all() and geometry['source_z']==task['source_Z'],
                        'CATALOG_GT_SCOPE','Нужны полная приобретённая GT и её support; PROJECT-окно не является TRAIN.')
                prep=read_json(checked_file(path.parent,source['preparation_manifest']))
                for release in old.get('releases',[]):
                    r=read_json(checked_file(path.parent,release['manifest']))
                    require(r['task']==task and r['snapshot']['sha256']==old['snapshot']['sha256'] and r['binding']==current['binding'],
                            'CATALOG_GT_RELEASE','Release другой редакции GT.')
                    for key,expected in [('labels.ome.tif',labels),('valid_support.ome.tif',support)]:
                        require(np.array_equal(tifffile.imread(checked_file(path.parent,release['files'][key])),expected),
                                'CATALOG_GT_RELEASE','Массив release не совпал с GT.')
                require(type(prep.get('native_scene_index')) is int,'CATALOG_ACQUISITION_UNKNOWN','Не закреплён native S исходной W.')
                native=acquisition(value,package_pid or pid,source['scene_key'],source_sha256=source.get('source_sha256',prep.get('source_file_sha256')),
                    source_selectors=dict(S=prep['native_scene_index']))
                item=prep['source_item']
                require(item['native_shape_zyx']==[len(native['source_z']),*native['shape_yx']]
                        and np.array_equal(item['native_spacing_zyx_um'],list(reversed(native['spacing_xyz_um'])))
                        and {c['semantic_target']:c['native_channel_index'] for c in item['channels']}==native['channel_map'],
                        'CATALOG_ACQUISITION_CONFLICT','Геометрия или native-каналы W/GT отличаются от зарегистрированной съёмки.')
                canonical_scene=E.scene_key(value,package_pid or pid,source['scene_key'])[1]
                # Native proof, not a W hash or display label, defines the acquired stack.
                identity=digest(native)
                observed=prep['source_item']['observed_source_z_0based'];z=geometry['source_z'];context_z=[v for v in observed if z[0]-2<=v<=z[-1]+2]
                context_W=tifffile.imread(checked_file(path.parent,source['context_W']))[TARGETS.index(target),[observed.index(v) for v in context_z]]
                context_image=explicit_normalization(context_W,geometry['P1'],geometry['P99_8'],clip=True)
                geometry.update(context_source_z=context_z,core_indices=[context_z.index(v) for v in z])
                refs=[source[n] for n in ('W','context_W','preparation_manifest')]+[old[n] for n in ('snapshot','current')]
                for release in old.get('releases',[]):refs+=[release['manifest'],*release['files'].values()]
                captured=[E.capture(root,checked_file(path.parent,ref),expected_sha256=ref['sha256']) for ref in refs]
                authority=_volume_proof(manifest,old,current,receipt,proof_inputs)
                volume_confirmed=bool(authority)
                provenance=dict(W_sha256=source['W']['sha256'],GT_sha256=old['snapshot']['sha256'],preparation_sha256=source['preparation_manifest']['sha256'],
                    normalization={k:geometry[k] for k in ('P1','P99_8')},annotation_task_id=task['id'],model_input='PROCESSED_W',GT_grid='ACQUIRED_ZYX',
                    volume_IDs_confirmed=volume_confirmed,volume_ID_authority=authority)
                if sample:provenance.update(project_sample_sha256=digest(sample),project_sample_project_id=package_pid)
                observed_project=value['projects'][package_pid or pid]
                row=D.write_source(root,observed_project,canonical_scene,target,role,image,labels,support,geometry=geometry,native_identity=identity,
                    provenance=provenance,environment='REAL',context_image=context_image,origin=dict(kind=ORIGIN))
                row['origin_project_id']=package_pid or pid;row['acquisition']=native
                facts=dict(reference='VALID_EMPTY' if not np.any(labels) else 'READY',complete_core=True,
                    expected_source_z=task['source_Z'],provided_source_z=z,scope=role+'_PINNED_ACQUIRED_CORE',
                    volume_IDs_confirmed=volume_confirmed,reference_completion=geometry['reference_completion'],
                    original_reviewed=review.tolist(),release_sha256=[r['manifest']['sha256'] for r in old.get('releases',[])])
                if proof_inputs:
                    facts['volume_authority_sha256']=proof_inputs[0]['sha256']
                    captured.extend(authority_files)
                if sample_ref:facts['sample_binding']=sample_ref
                row['catalog_evidence']=supplement(root,kind='SOURCE',original=dict(data_sha256=row['data']['sha256'],manifest_sha256=origin['sha256']),
                    files=captured+[E.capture(root,path,expected_sha256=origin['sha256'])]+([sample_ref] if sample_ref else []),facts=facts,missing=[] if volume_confirmed else ['GT_3D_ID_SCOPE_UNCONFIRMED'])
                rows.append(row)
                # The per-unit immutable copy closes the evidence; retain origin
                # pointers only for the preview-to-apply freshness barrier.
                inputs.extend(pointer(checked_file(path.parent,ref)) for ref in refs)
                progress(stage='SOURCE',scene=canonical_scene,target=target,completed=len(rows),total=len(sources)*len(selected))
            except (OSError,ValueError,KeyError,RemoteError,RouteError) as error:
                missing.append(dict(scene=source.get('scene_key'),role=role,target=target,state=getattr(error,'code','SOURCE_INPUT_MISSING'),reason=str(error)))
    return rows,missing,inputs
