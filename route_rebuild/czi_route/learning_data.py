"""Immutable acquired W/GT sources and TRAIN-only multi-project flow datasets."""
import copy
import uuid
from pathlib import Path

import numpy as np

from .core import TARGETS, RouteError, atomic_json, file_hash
from .remote_contracts import digest, read_json, require, RemoteError
from . import experiment_manager as E


def arrays(root, source, *, reference=True):
    with np.load(E.checked(root, source['data']), allow_pickle=False) as a:
        image = a['image']; support = a['support']; labels = a['labels'] if reference and source['reference_ready'] else None
    require(image.ndim == 3 and min(image.shape)>0 and image.dtype == np.float32 and np.isfinite(image).all()
            and support.shape == image.shape and np.isin(support, (0, 1)).all(),
            'LEARNING_SOURCE_GRID', 'Нужны конечная W ZYX и явная поддержка.')
    g = source['geometry']
    require(len(g['source_z']) == len(image) and g['source_z'] == list(range(g['source_z'][0], g['source_z'][0]+len(image)))
            and len(g['spacing_zyx_um']) == 3 and np.isfinite(g['spacing_zyx_um']).all()
            and min(g['spacing_zyx_um']) > 0, 'LEARNING_SOURCE_GRID', 'Нужна регулярная приобретённая физическая сетка.')
    if reference and source['reference_ready']:
        require(labels.shape == image.shape and labels.dtype == np.uint32 and support.all(),
                'LEARNING_REFERENCE', 'Неполная поддержка GT не является фоном.')
    return image, labels, support


def write_source(root, project, scene, target, role, image, labels, support, *, geometry,
                 native_identity, provenance, environment, origin=None, context_image=None):
    from .full_route_data import save_npz
    require(target in TARGETS and role in ('TRAIN', 'CHECK', 'PROJECT'), 'LEARNING_SOURCE_ROLE', 'Неверная роль/канал.')
    require(role=='PROJECT' and labels is None or role!='PROJECT' and np.asarray(labels).dtype.kind in 'ui' and np.min(labels, initial=0) >= 0
            and np.max(labels, initial=0) <= 2**32-1, 'LEARNING_LABELS', 'Нужны integer GT IDs либо отсутствие GT для PROJECT.')
    temporary = Path(root) / 'incoming' / (str(uuid.uuid4())+'.npz')
    data=dict(image=np.asarray(image, np.float32), support=np.asarray(support, np.uint8))
    if labels is not None:data['labels']=np.asarray(labels,np.uint32)
    if context_image is not None:data['context_image']=np.asarray(context_image,np.float32)
    save_npz(temporary, data)
    try:
        row = dict(project_id=project['project_id'], biological_unit_id=project['biological_unit_id'],
                   scene_id=scene, target=target, role=role, environment=environment,
                   native_identity=native_identity, geometry=dict(copy.deepcopy(geometry),shape_zyx=list(np.asarray(image).shape)),
                   provenance=copy.deepcopy(provenance), origin=origin, data=E.capture(root, temporary), reference_ready=role!='PROJECT',
                   positive_reference=bool(np.any(labels)) if labels is not None else None)
        arrays(root, row)
        return row
    finally:
        temporary.unlink(missing_ok=True)


def draft_state(directory, task_id):
    import sqlite3,json,zlib
    database=(Path(directory)/'project.sqlite3').resolve()
    with sqlite3.connect(database.as_uri()+'?mode=ro',uri=True) as db:
        row=db.execute('SELECT state FROM annotation_states WHERE id=?',(task_id,)).fetchone()
    return json.loads(zlib.decompress(row[0])) if row else None


def draft_signature(directory, task_id):
    from .core import identity
    state = draft_state(directory, task_id)
    return identity({k:state[k] for k in ('labels','support','review','lineage_hash')}) if state else None


def require_volume_reference(source):
    require(source['reference_ready'] and source['provenance'].get('volume_IDs_confirmed') is True,
            'GT_3D_ID_SCOPE_UNCONFIRMED','Не подтверждена связь GT ID между Z. Подтвердите объёмные ID этой редакции GT или используйте XY.')


def confirm_volume_references(root,source_ids):
    from datetime import datetime,timezone
    import getpass
    value=E.read(root);rows=[]
    for sid in source_ids:
        source=copy.deepcopy(value['sources'][sid]);require(source['role'] in ('TRAIN','CHECK'),'LEARNING_REFERENCE','Выберите GT TRAIN/CHECK.')
        fresh(source);source.pop('id');source.pop('registered_revision',None)
        confirmation=dict(at=datetime.now(timezone.utc).isoformat(),actor_os_user=getpass.getuser(),previous_source_id=sid)
        source['provenance'].update(volume_IDs_confirmed=True,volume_ID_authority='OWNER_CONFIRMED_EXACT_SOURCE_REVISION',volume_ID_confirmation=confirmation)
        if source.get('catalog_evidence'):
            from .learning_catalog_contracts import read_evidence,supplement
            proof=read_evidence(root,source);facts=dict(proof['verified_facts'],volume_IDs_confirmed=True,
                volume_ID_authority='OWNER_CONFIRMED_EXACT_SOURCE_REVISION',previous_source_id=sid,volume_ID_confirmation=confirmation)
            source['catalog_evidence']=supplement(root,kind='SOURCE',original=proof['original'],files=proof['files'],facts=facts,
                missing=[s for s in proof['missing'] if s!='GT_3D_ID_SCOPE_UNCONFIRMED'])
        rows.append(source)
    require(rows,'LEARNING_REFERENCE','Выберите GT.');return E.add_sources(root,rows,expected_revision=value['revision'])


def ingest(root, project_id, context, selected, *, roles=('TRAIN','CHECK'), scenes=None, boundary=lambda:None, progress=lambda **kw:None):
    """Read existing accepted annotation bindings, including selected partial rosters."""
    from .reference_windows import require_reference_core
    from .xy_data import source_manifest, volume
    from .real_training_data import snapshot_arrays, checked_file
    from .training_plan import explicit_normalization
    import tifffile
    value = E.read(root); project = value['projects'][project_id]
    require(context['snapshot']['project_id'] == project_id and project['environment']=='REAL',
            'LEARNING_PROJECT_BINDING', 'Чужой проект или REAL/SYN тип данных.')
    records = {(r['kind'],r['id']):r['value'] for r in context['snapshot']['records']}
    sample = records.get(('sample','current'), {})
    require(sample.get('frozen') and not sample.get('stale'), 'LEARNING_SAMPLE', 'Сначала закрепите выборку проекта.')
    rows = [];missing=[]
    expected_signatures={k:v for (kind,_),r in records.items() if kind in ('owner_data_bundle','check_data_bundle') for k,v in r.get('imported_annotation_signatures',{}).items()}
    for role in roles:
        require(role in ('TRAIN','CHECK'), 'LEARNING_ROLE', 'Нужна явная TRAIN/CHECK роль.')
        key = 'training_manifest' if role=='TRAIN' else 'check_manifest'
        path = context.get(key)
        if not path:
            missing.append(dict(role=role,state='WAIT_GT',reason='Нет готового набора '+role));continue
        try:path, manifest, sources = source_manifest(path, role)
        except (OSError,RemoteError,RouteError) as error:
            missing.append(dict(role=role,state=getattr(error,'code','WAIT_GT'),reason=str(error)));continue
        volume_contract=False
        if manifest.get('schema') in ('czi-route.corrected-mac-train-input/1','czi-route.corrected-mac-roster/1'):
            from .real_data import bundle
            try:bundle(path,verify=False);volume_contract=True
            except (RouteError,RemoteError):pass  # XY may be ready before the full volume contract.
        require(manifest.get('project_id') in (None, project_id), 'LEARNING_PROJECT_BINDING', 'Пакет другого проекта.')
        allowed = {s['scene_key'] for s in sample['selected'] if s['role'].startswith(role)}
        for source in sources:
            if scenes is not None and source['scene_key'] not in scenes: continue
            require(source['scene_key'] in allowed, 'LEARNING_SAMPLE', 'Стек отсутствует в текущей выборке проекта.')
            for target in selected:
                boundary()
                if target not in source['targets']: continue
                try:
                    old = source['targets'][target]; task = old['task']
                    window = records.get(('window',task['scene_key']))
                    if window is not None:
                        scene = records.get(('scene',task['scene_key']))
                        require(scene,'LEARNING_STALE_REFERENCE','Исходная сцена разметки отсутствует.')
                        require_reference_core(scene,window,task['source_Z'])
                    current = records.get(('annotation_task',task['id']), {})
                    bound = current.get('owner_snapshot', {})
                    require(bound and bound['snapshot']['sha256']==old['snapshot']['sha256'] and bound['task']==task,
                            'LEARNING_STALE_REFERENCE', 'Обновите импорт текущей аннотации перед добавлением TRAIN/CHECK.')
                    signature=draft_signature(context['directory'],task['id'])
                    require(task['id'] in expected_signatures and signature==expected_signatures[task['id']],
                            'LEARNING_DRAFT_CHANGED','Аннотация изменена после импорта или её подпись неизвестна. Обновите импорт.')
                    if role=='CHECK':require(old.get('releases'),'LEARNING_CHECK_RELEASE','Нет закреплённого GT release этой CHECK.')
                    image, _, support, geometry = volume(path, source, target, release=role=='CHECK')
                    labels, _, _, _ = snapshot_arrays(path.parent, source, target)
                    preparation=read_json(checked_file(path.parent,source['preparation_manifest']))
                    observed=preparation['source_item']['observed_source_z_0based']
                    z=geometry['source_z'];context_z=[v for v in observed if z[0]-2<=v<=z[-1]+2]
                    context_W=tifffile.imread(checked_file(path.parent,source['context_W']))[TARGETS.index(target),[observed.index(v) for v in context_z]]
                    context_image=explicit_normalization(context_W,geometry['P1'],geometry['P99_8'],clip=True)
                    geometry.update(context_source_z=context_z,core_indices=[context_z.index(v) for v in z])
                    files = {n:dict(path=str(checked_file(path.parent, source[n])),sha256=source[n]['sha256']) for n in ('W','context_W','preparation_manifest')}
                    files.update({n:dict(path=str(checked_file(path.parent, old[n])),sha256=old[n]['sha256']) for n in ('snapshot','current')})
                    native = digest(dict(content=source.get('source_sha256',source['W']['sha256']), scene=source['scene_key']))
                    provenance = dict(W_sha256=source['W']['sha256'], GT_sha256=old['snapshot']['sha256'],
                                      preparation_sha256=source['preparation_manifest']['sha256'], normalization={k:geometry[k] for k in ('P1','P99_8')},
                                      annotation_task_id=task['id'], model_input='PROCESSED_W', GT_grid='ACQUIRED_ZYX',
                                      volume_IDs_confirmed=volume_contract,volume_ID_authority='PINNED_MAC5_OWNER_GT_INTAKE_V1' if volume_contract else None)
                    rows.append(write_source(root,project,source['scene_key'],target,role,image,labels,support,
                                  geometry=geometry,native_identity=native,provenance=provenance,environment='REAL',
                                  context_image=context_image,
                                  origin=dict(manifest=str(path),sha256=file_hash(path),files=files,project_directory=context['directory'],task_id=task['id'],owner_snapshot_sha256=digest(bound),annotation_signature=signature)))
                    progress(stage='IMPORT_REFERENCE',target=target,scene=source['scene_key'],completed=len(rows))
                except (OSError,RemoteError,RouteError) as error:
                    missing.append(dict(role=role,scene=source['scene_key'],target=target,state=getattr(error,'code','WAIT_GT'),reason=str(error)))
    registry=E.add_sources(root,rows) if rows else E.read(root)
    result=dict(schema='compass.experiment-ingestion/1',project_id=project_id,imported=len(rows),missing=missing,registry_revision=registry['revision'])
    atomic_json(Path(root)/'ingestion'/(str(uuid.uuid4())+'.json'),result);return result


def fresh(source):
    origin = source.get('origin')
    if not origin: return True
    if origin.get('kind')=='CATALOG_FROZEN_SOURCE_V1':return True  # Origin may be offline; closed evidence is checked at freeze/read.
    if origin.get('kind')=='PREPARED_PROJECT_W':
        snap,_=E.project_snapshot(origin['project_directory']);records={(r['kind'],r['id']):r['value'] for r in snap['records']}
        require(digest(records.get(('prepared',origin['scene_id']),{}))==origin['prepared_sha256']
                and digest(records.get(('window',origin['scene_id']),{}))==origin['window_sha256'],
                'LEARNING_STALE_SOURCE','Изменилась подготовка или Z-window сцены проекта.')
        for row in origin['files'].values():require(file_hash(Path(row['path']))==row['sha256'],'LEARNING_STALE_SOURCE','Изменилась исходная W.')
        return True
    path = Path(origin['manifest'])
    require(path.is_file() and file_hash(path)==origin['sha256'], 'LEARNING_STALE_SOURCE', 'Обновился или недоступен исходный набор.')
    for row in origin['files'].values():
        require(Path(row['path']).is_file() and file_hash(Path(row['path']))==row['sha256'],
                'LEARNING_STALE_SOURCE', 'Изменилась исходная W/GT. Добавьте новую версию источника.')
    snap, _ = E.project_snapshot(origin['project_directory'])
    task = next((r['value'] for r in snap['records'] if r['kind']=='annotation_task' and r['id']==origin['task_id']), {})
    require(digest(task.get('owner_snapshot',{}))==origin['owner_snapshot_sha256'],
            'LEARNING_STALE_SOURCE', 'Изменилась привязка аннотации.')
    require(origin.get('annotation_signature')==draft_signature(origin['project_directory'],origin['task_id']),
            'LEARNING_DRAFT_CHANGED','Аннотация изменена после закрепления источника.')
    return True


def prepare(pool_root, sources, destination, route, *, boundary=lambda:None, progress=lambda **kw:None):
    """Only the explicitly selected TRAIN are opened here. Never reads CHECK."""
    import torch
    from cellpose import dynamics
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    from .full_route_data import save_npz
    from .sections import SectionGeometry, extract_section
    from .real_training_data import positions
    from .xy_data import components
    require(route in ('XY','ORTHOGONAL') and sources and all(s['role']=='TRAIN' for s in sources),
            'CHECK_TRAINING_FORBIDDEN', 'Flow dataset принимает только выбранные TRAIN.')
    require(file_hash(Path(dynamics.__file__))==CELLPOSE_DYNAMICS_SHA256, 'LEARNING_FLOW_PIN', 'Изменился закреплённый Cellpose flow backend.')
    root = Path(destination); root.mkdir(parents=True,exist_ok=True)
    binding = digest(dict(sources=sources,route=route,flow_sha256=CELLPOSE_DYNAMICS_SHA256))
    if (root/'dataset.json').exists():
        old=read_json(root/'dataset.json');require(old['binding']==binding,'LEARNING_DATA_CHANGED','Чужой кеш TRAIN.')
        for rows in old['targets'].values():
            for r in rows:E.checked(root,r)
        return old
    result=dict(schema='compass.learning-dataset/1',binding=binding,route=route,targets={t:[] for t in sorted({s['target'] for s in sources})},CHECK_arrays_read=0)
    for source in sorted(sources,key=lambda s:s['id']):
        boundary();image,labels,support=arrays(pool_root,source);g=source['geometry']
        geometry=SectionGeometry(tuple(image.shape),tuple(g['spacing_zyx_um']),tuple(g['source_z']))
        orientations=[('YX',list(range(len(image))))]
        if route=='ORTHOGONAL':orientations += [('ZX',positions(image.shape[1])),('ZY',positions(image.shape[2]))]
        for orientation, indices in orientations:
            for i in indices:
                boundary()
                if route=='XY':
                    plane, _ = components(labels[i]); im,lab,sup=image[i],plane,support[i]
                else:
                    section=extract_section(image,labels,support,geometry,orientation,i);im,lab,sup=section.image,section.labels,section.support
                field=dynamics.labels_to_flows([lab.copy()],device=torch.device('cpu'),redo_flows=True,niter=None,return_flows=True)[0][2:].astype(np.float32)
                require(field.shape==(2,*lab.shape) and np.isfinite(field).all(),
                        'FAILED_NUMERICAL','Некорректные flow targets; обучение не запущено.')
                path=root/'sections'/(source['id']+'-'+orientation+'-'+str(i)+'.npz')
                save_npz(path,dict(image=im,labels=lab,support=sup,flow=field))
                row=dict(id=digest(dict(source=source['id'],orientation=orientation,index=i)),source=source['id'],biological_unit_id=source['biological_unit_id'],
                         target=source['target'],orientation=orientation,index=i,negative=not bool(lab.any()),file=str(path.relative_to(root)),sha256=file_hash(path))
                result['targets'][source['target']].append(row)
                progress(stage='PREPARE_TRAIN',target=source['target'],completed=len(result['targets'][source['target']]))
    atomic_json(root/'dataset.json',result)
    return result


def prepare_analytical(pool_root,sources,destination,route):
    require(sources and all(s['environment']=='SYNTHETIC' and s['role']=='TRAIN' for s in sources),
            'LEARNING_SYN_ONLY','Analytical dataset не принимает REAL или CHECK.')
    root=Path(destination);root.mkdir(parents=True,exist_ok=True)
    result=dict(schema='compass.learning-dataset/1',binding=digest(dict(sources=sources,route=route,fixture=True)),
                route=route,targets={t:[] for t in sorted({s['target'] for s in sources})},CHECK_arrays_read=0,fixture=True)
    for source in sources:
        image,_,_=arrays(pool_root,source)
        n=len(image) if route=='XY' else len(image)+16
        result['targets'][source['target']]+=[dict(id=source['id']+'-'+str(i),source=source['id'],biological_unit_id=source['biological_unit_id'],
                    orientation='YX' if i<len(image) else 'ZX' if i<len(image)+8 else 'ZY',file=source['data']['file'],sha256=source['data']['sha256']) for i in range(n)]
    if (root/'dataset.json').exists():require(read_json(root/'dataset.json')==result,'LEARNING_DATA_CHANGED','Изменён SYN dataset.')
    else:atomic_json(root/'dataset.json',result)
    return result


def prepared_xy_input(directory, scene, window, prepared, target):
    """The exact acquired core and halo normalization used for D05 inference."""
    from .prepared import validate_binding
    from .datasets import inside
    from .training_plan import explicit_normalization
    manifest=prepared['manifest']
    z,core=validate_binding(manifest,scene,strict=True)
    require(core==window['source_z'],'LEARNING_PROJECT_WINDOW','P05 и общий Z-window различаются.')
    path=inside(directory,prepared['artifact']['path'])
    require(file_hash(path)==prepared['artifact']['sha256'],'LEARNING_PROJECT_W','Изменилась подготовленная W.')
    observed=[v for v in z if core[0]-2<=v<=core[-1]+2]
    with np.load(path,allow_pickle=False) as archive:
        context=np.asarray(archive['W_'+target][[z.index(v) for v in observed]])
    require(context.dtype==np.float32 and context.shape==(len(observed),512,512) and np.isfinite(context).all(),
            'LEARNING_PROJECT_W','Неверная приобретённая P05 W.')
    low,high=np.percentile(context.astype(np.float64),[1,99.8],method='linear')
    require(high>low,'LEARNING_NORMALIZATION','Вырожденная нормализация.')
    limits=dict(P1=float(low),P99_8=float(high),domain='CORE_PLUS_OBSERVED_HALO_2')
    context=explicit_normalization(context,limits['P1'],limits['P99_8'],clip=True)
    indices=[observed.index(v) for v in core]
    geometry=dict(source_z=core,context_source_z=observed,core_indices=indices,
                  spacing_zyx_um=[manifest['spacing_z_um'],*manifest['geometry']['target_spacing_yx_um']])
    return path,context,geometry,limits


def project_images(root,project_ids,selected,*,boundary=lambda:None,progress=lambda **kw:None,scope=None):
    """Freeze all scene×channel entries, preserving missing preparation explicitly."""
    value=E.read(root);roster=[];pending=[]
    for pid in project_ids:
        project=value['projects'][pid]
        if project['environment']=='SYNTHETIC':
            existing=[s for s in E.latest_sources(value) if s['project_id']==pid and s['role']=='PROJECT' and s['target'] in selected]
            for s in existing:
                if scope is None or (pid,s['scene_id'],s['target']) in scope:
                    roster.append(dict(project_id=pid,scene_id=s['scene_id'],target=s['target'],source_id=s['id'],state='READY',reasons=[]))
            if not existing:
                for t in selected:roster.append(dict(project_id=pid,scene_id=None,target=t,source_id=None,state='WAIT_IMAGES',reasons=['Нет зарегистрированных PROJECT W.']))
            continue
        snapshot,_=E.project_snapshot(project['directory']);records={(r['kind'],r['id']):r['value'] for r in snapshot['records']}
        scenes=sorted((v for (k,_),v in records.items() if k=='scene'),key=lambda s:s['id'])
        if not scenes:
            for target in selected:roster.append(dict(project_id=pid,scene_id=None,target=target,source_id=None,state='WAIT_SCENES',reasons=['Нет зарегистрированных сцен.']))
        for scene in scenes:
            for target in selected:
                if scope is not None and (pid,scene['id'],target) not in scope:
                    continue
                boundary();reasons=[];prepared=records.get(('prepared',scene['id']));window=records.get(('window',scene['id']))
                if not prepared or prepared.get('stale'):reasons.append('WAIT_P05_PREPARATION')
                if not window or window.get('stale'):reasons.append('WAIT_COMMON_Z_WINDOW')
                if target not in scene.get('channel_map',{}):reasons.append('MISSING_SOURCE_CHANNEL')
                row=dict(project_id=pid,scene_id=scene['id'],target=target,source_id=None,state='BLOCKED',reasons=reasons)
                if not reasons:
                    try:
                        manifest=prepared['manifest']
                        path,normalized,geometry,limits=prepared_xy_input(project['directory'],scene,window,prepared,target)
                        image=normalized[geometry['core_indices']]
                        native=digest(dict(content=scene.get('source_sha256',prepared['artifact']['sha256']),scene=scene['id']))
                        source=write_source(root,project,scene['id'],target,'PROJECT',image,None,np.ones(image.shape,np.uint8),geometry=geometry,
                                  native_identity=native,provenance=dict(model_input='PROCESSED_W',W_sha256=prepared['artifact']['sha256'],preparation_sha256=digest(manifest),
                                  normalization=limits,GT_grid=None),environment='REAL',
                                  context_image=normalized,origin=dict(kind='PREPARED_PROJECT_W',project_directory=project['directory'],scene_id=scene['id'],
                                  prepared_sha256=digest(prepared),window_sha256=digest(window),files={'W':dict(path=str(path),sha256=prepared['artifact']['sha256'])}))
                        source['id']=digest(source);pending.append(source);row.update(source_id=source['id'],state='READY')
                    except Exception as error:row['reasons'].append(str(error))
                roster.append(row);progress(stage='PROJECT_INPUTS',completed=len(roster),project_id=pid,scene=scene['id'],target=target)
    if pending:E.add_sources(root,pending)
    return roster


def synthetic(root, project_id, *, selected=TARGETS, train=2, check=4, size=32):
    """Virtual specimens are explicit SYN; never increases REAL biological n."""
    v=E.read(root);project=v['projects'][project_id]
    require(project['environment']=='SYNTHETIC', 'LEARNING_SYN_ONLY','Фантомы добавляются только к SYN-проекту.')
    z,y,x=np.indices((9,size,size));labels=np.zeros(z.shape,np.uint32)
    labels[((y-size*.32)**2+(x-size*.32)**2<(size*.14)**2)&(z>0)&(z<8)]=1
    labels[((y-size*.72)**2+(x-size*.68)**2<(size*.12)**2)&(z>2)]=2
    rows=[]
    for role,count in [('TRAIN',train),('CHECK',check),('PROJECT',3)]:
        for n in range(count):
            scene=role+'_'+str(n+1)
            for target in selected:
                image=(labels>0).astype(np.float32)*.8 + np.random.default_rng(int(digest(dict(project=project_id,scene=scene,target=target))[:8],16)).uniform(0,.08,labels.shape).astype(np.float32)
                native=digest(dict(SYN=project_id,scene=scene));provenance=dict(fixture=True,GT_grid='ACQUIRED_ZYX',model_input='PROCESSED_W',volume_IDs_confirmed=True)
                rows.append(write_source(root,project,scene,target,role,image,labels if role!='PROJECT' else None,np.ones(labels.shape,np.uint8),
                         geometry=dict(source_z=list(range(9)),spacing_zyx_um=[1.,.5,.5]),
                         native_identity=native,provenance=provenance,environment='SYNTHETIC'))
                if role!='PROJECT':
                    rows.append(write_source(root,project,scene,target,'PROJECT',image,None,np.ones(labels.shape,np.uint8),
                              geometry=dict(source_z=list(range(9)),spacing_zyx_um=[1.,.5,.5]),native_identity=native,provenance=provenance,environment='SYNTHETIC'))
    return E.add_sources(root,rows)
