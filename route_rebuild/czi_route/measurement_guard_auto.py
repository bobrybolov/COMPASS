"""Automatic P10 from current, frozen TRAIN of a single source project."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import json
import sqlite3

from .analysis_contracts import TARGETS, inside, require, sealed, verify_sealed
from .core import Cancelled, RouteError, identity
from .datasets import annotation_task_metadata, load_reference, reference_metadata, train_role
from .measurement_guard import register_reference, validate_reference

RESOLUTION = 'compass.project-guard-resolution/1'
BINDING = 'compass.dataset-guard-binding/1'
METHOD = 'FROZEN_PROJECT_TRAIN_BBOX_LINEAR_95/1'
KNOWN_BINDINGS = Path(__file__).parent/'spec/revisions/2026-11-22-summary/guard-bindings.json'


class _ReadProject:
    """A consistent reader for the annotation contract, without a project writer."""
    def __init__(self, directory, db):
        self.directory, self.db = directory, db

    def meta(self, key):
        row = self.db.execute('SELECT value FROM metadata WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, kind, key):
        row = self.db.execute('SELECT value FROM records WHERE kind=? AND id=?',(kind,key)).fetchone()
        return json.loads(row[0]) if row else None

    def references(self, task):
        rows = self.db.execute(
            '''SELECT value FROM records WHERE kind='reference'
               AND json_extract(value,'$.task_id')=? AND json_extract(value,'$.lineage.role')=?
               ORDER BY id''', (task['id'],task['role']))
        return [json.loads(row[0]) for row in rows]


def resolution(project_id, environment, *, sample=None, scenes=(), channels=None, reference=None, reason=None):
    targets = channels if channels is not None else {
        t:dict(state='UNAVAILABLE',reason=reason,expected=[],accepted=[]) for t in TARGETS}
    ready = sum(v['state']=='READY' for v in targets.values())
    return sealed(dict(schema=RESOLUTION,project_id=project_id,environment_kind=environment,method=METHOD,
        state='READY' if ready==len(TARGETS) else 'PARTIAL' if ready else 'UNAVAILABLE',
        reason=reason,sample_id=sample,train_scenes=list(scenes),channels=targets,
        reference_id=reference['id'] if reference else None,CHECK_used=False))


def environment_kind(value):
    return {'REAL_OBSERVATIONS':'REAL','SYNTHETIC_DEMONSTRATION':'SYNTHETIC'}.get(value,value)


def check_reference(profile, project_ids, environment, *, scope=None):
    validate_reference(profile)
    if profile.get('experiment_id'):
        from .experiment_p10 import validate_scope
        validate_scope(profile, scope, project_ids, environment)
    pid = profile.get('project_id')
    if profile['role']=='TRAIN' and pid is not None:
        require(pid in project_ids,'GUARD_REFERENCE_PROJECT','Эталон TRAIN относится к другому проекту.')
    declared = profile.get('environment_kind')
    require(not declared or not environment or environment_kind(declared)==environment_kind(environment), 'GUARD_REFERENCE_ENVIRONMENT',
            'Эталон P10 относится к другой среде REAL/SYN.')
    return profile


def _registered(project, scene, target, tasks):
    candidates, reasons = [], []
    for task in tasks:
        if (task.get('scene_key'),task.get('target')) != (scene,target):
            continue
        try:
            annotation_task_metadata(project,task,training=True)
        except (RouteError,KeyError,TypeError,ValueError,OSError) as error:
            reasons.append(getattr(error,'code','P10_TRAIN_REFERENCE_INVALID'))
            continue
        for row in project.references(task):
            try:
                reference_metadata(project,row,training=True)
            except (RouteError,KeyError,TypeError,ValueError,OSError) as error:
                reasons.append(getattr(error,'code','P10_TRAIN_REFERENCE_INVALID'))
            else:
                candidates.append(row)
    if len(candidates)>1:
        return None,'P10_TRAIN_REFERENCE_AMBIGUOUS'
    if candidates:
        return candidates[0],None
    return None, next(iter(reasons), 'P10_TRAIN_REFERENCE_MISSING')


def _objects(labels,support,geometry,scene,target):
    from .analysis_geometry import measure
    acquired = list(geometry.source_z)
    grid = dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
                spacing_zyx_um=list(geometry.spacing),origin_xyz_um=[0.,0.,0.],
                context_source_z=acquired,core_source_z=acquired,shape_yx=list(geometry.shape[1:]))
    require(support.all(),'P10_TRAIN_SUPPORT_INCOMPLETE',
            'Для эталона размеров нужен проверенный фон на всей приобретённой TRAIN-опоре.')
    rows,_ = measure(labels,support,grid,max_mesh_voxels=0)
    for row in rows:
        row.update(scene_id=scene,target=target,role='TRAIN')
    return rows


def _native(project,row,environment):
    context = load_reference(project,row['id'])
    registered_environment = 'SYNTHETIC' if context.engineering else 'REAL'
    require(registered_environment==environment,'GUARD_REFERENCE_ENVIRONMENT',
            'Разметка TRAIN имеет другую среду REAL/SYN.')
    task,ref,g = context.task,context.reference,context.geometry
    rows = _objects(context.labels,context.support,g,task['scene_key'],task['target'])
    return rows,dict(scene_id=task['scene_key'],target=task['target'],task_id=task['id'],
        reference_id=row['id'],role=task['role'],labels_sha256=ref['files']['labels.ome.tif'],
        support_sha256=ref['files']['valid_support.ome.tif'],source_sha256=context.lineage['source_sha256'],
        preparation_sha256=context.lineage['preparation_manifest_hash'],source_z=list(g.source_z),
        spacing_zyx_um=list(g.spacing),complete_objects=sum(r['observed_complete'] for r in rows),
        volume_identity='FROZEN_VOLUME_ANNOTATOR_REVIEW')


def _owner(project, record, tasks, scene, target):
    """Registered Mac intake with the same reviewed snapshot and persistent IDs."""
    from .real_data import bundle, masks
    from .real_data_adoption import annotation_signature
    from .sections import SectionGeometry
    from .xy_volume_input import image_hash

    ids = set(record['annotation_task_ids'])
    candidates = [t for t in tasks if t['id'] in ids and t['scene_key']==scene and t['target']==target]
    require(len(candidates)==1,'P10_TRAIN_REFERENCE_MISSING','Нет принятой TRAIN-разметки для поля.')
    task = candidates[0]
    _,prepared = annotation_task_metadata(project,task,training=True)
    signature = (record.get('imported_annotation_signatures') or {}).get(task['id'])
    require(signature and signature==annotation_signature(project,task['id']),
            'REFERENCE_DRAFT_CHANGED','Разметка изменена после принятого импорта TRAIN.')
    folder = inside(project.directory,record['path'])
    source = next((s for s in bundle(folder/'bundle.json',verify=False)['sources']
                   if s['scene_key']==scene and s['role']==task['role']),None)
    require(source is not None and train_role(source['role']) and source['targets'][target]==task.get('owner_snapshot')
            and task.get('owner_input_path')==record['path'],
            'P10_TRAIN_REFERENCE_INVALID','Принятая TRAIN-маска не совпала с реестром проекта.')
    labels,support,review,_ = masks(folder,source,target)
    require(review.all(),'REVIEW_INCOMPLETE','Для P10 проверьте все приобретённые слои и фон TRAIN.')
    source_task = source['targets'][target]['task']
    pm = prepared['manifest']
    spacing = [pm['spacing_z_um'],*pm['geometry']['target_spacing_yx_um']]
    require(task['source_z']==source_task['source_Z'] and spacing==source_task['spacing_zyx_um'],
            'P10_TRAIN_REFERENCE_INVALID','Нарушена привязка физической сетки TRAIN.')
    g = SectionGeometry(labels.shape,tuple(spacing),tuple(task['source_z']))
    rows = _objects(labels,support,g,scene,target)
    return rows,dict(scene_id=scene,target=target,task_id=task['id'],role=task['role'],
        reference_id=source['targets'][target]['snapshot']['sha256'],labels_sha256=image_hash(labels),
        support_sha256=image_hash(support),source_sha256=task['source_sha256'],
        preparation_sha256=identity(pm),source_z=list(g.source_z),spacing_zyx_um=spacing,
        complete_objects=sum(r['observed_complete'] for r in rows),
        volume_identity='VERIFIED_OWNER_PERSISTENT_Z_IDS',owner_bundle_id=record['id'])


def project_training(directory, project_id, environment, *, allowed_ids=None, boundary=lambda:None):
    """Read verified TRAIN and keep complete-object inputs for a common fit."""
    environment = environment_kind(environment)
    directory = Path(directory).expanduser().resolve()
    path = directory/'project.sqlite3'
    if not path.is_file():
        return None,resolution(project_id,environment,reason='P10_SOURCE_PROJECT_UNAVAILABLE'), []
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=4.)) as db:
            db.execute('BEGIN')
            p = _ReadProject(directory,db)
            allowed = set(allowed_ids or (project_id,))
            if p.meta('schema')!='czi-route.project/1' or p.meta('id') not in allowed:
                return None,resolution(project_id,environment,reason='P10_SOURCE_PROJECT_MISMATCH'), []
            sample = p.get('sample','current') or {}
            if not sample.get('frozen') or sample.get('stale') or not sample.get('freeze_id'):
                return None,resolution(project_id,environment,reason='P10_FROZEN_TRAIN_REQUIRED'), []
            members = [m for m in sample['selected'] if train_role(m.get('role'))]
            scenes = sorted(m['scene_key'] for m in members)
            if not scenes or len(scenes)!=len(set(scenes)):
                return None,resolution(project_id,environment,reason='P10_FROZEN_TRAIN_REQUIRED'), []
            tasks = [json.loads(row[0]) for row in db.execute(
                '''SELECT value FROM records WHERE kind='annotation_task'
                AND json_extract(value,'$.role') IN ('TRAIN','TRAIN_DEVELOPMENT','DEMO_TRAIN','DEMO_TRAIN_DEVELOPMENT')
                ORDER BY id''')]
            owner_id = p.meta('setting:owner_data_bundle_id') if environment=='REAL' else None
            owner = p.get('owner_data_bundle',owner_id) if owner_id else None
            objects, diagnostics, pins = [], {}, []
            for target in TARGETS:
                target_rows, accepted, errors = [], [], {}
                for scene in scenes:
                    boundary()
                    row, reason = _registered(p,scene,target,tasks)
                    if row is None and (not owner or reason=='P10_TRAIN_REFERENCE_AMBIGUOUS'):
                        errors[scene] = reason
                        continue
                    try:
                        rows,pin = _native(p,row,environment) if row else _owner(p,owner,tasks,scene,target)
                        target_rows.extend(rows)
                        accepted.append(pin)
                    except Cancelled:
                        raise
                    except (RouteError,OSError,ValueError,KeyError,TypeError) as error:
                        errors[scene] = getattr(error,'code','P10_TRAIN_REFERENCE_INVALID')
                count = sum(obj['observed_complete'] for obj in target_rows)
                reason = 'P10_TRAIN_ROSTER_INCOMPLETE' if errors else 'P10_NO_COMPLETE_TRAIN_OBJECTS' if not count else None
                diagnostics[target] = dict(state='UNAVAILABLE' if reason else 'READY',reason=reason,
                                            expected=scenes,accepted=accepted,errors=errors,complete_objects=count)
                if not reason:
                    objects.extend(target_rows)
                    pins.extend(accepted)
            profile = None
            if pins:
                profile = register_reference(objects,name='Текущая подтверждённая TRAIN-разметка',
                                             role='TRAIN',source_ids=[r['reference_id'] for r in pins])
                profile = sealed(dict(profile,project_id=p.meta('id'),environment_kind=environment,
                    automatic_method=METHOD,source_sample_id=sample['freeze_id'],training_sources=pins))
            status = resolution(p.meta('id'),environment,sample=sample['freeze_id'],scenes=scenes,
                                channels=diagnostics,reference=profile)
            return profile,status,objects
    except (sqlite3.Error, OSError):
        return None,resolution(project_id,environment,reason='P10_SOURCE_PROJECT_READ_FAILED'), []


def from_project(directory, project_id, environment, *, allowed_ids=None, boundary=lambda:None):
    return project_training(directory, project_id, environment, allowed_ids=allowed_ids,boundary=boundary)[:2]


def for_analysis(descriptors, profiles, workspace, *, experiment=None):
    """Resolve before freezing the plan and use the experiment policy when present."""
    out = dict(profiles or {})
    ids = {s['project_id'] for s in descriptors}
    require(len(ids)==1,'ANALYSIS_PROJECT_MISMATCH','Один анализ относится к одному biological n.')
    pid = next(iter(ids))
    modes = {environment_kind(u.get('environment_kind')) for d in descriptors for u in d['units']} - {None}
    environment = next(iter(modes)) if len(modes)==1 else None
    if experiment and environment:
        from .experiment_p10 import resolve
        common=resolve(experiment,pid,environment)
        if common:
            out['guard'],out['guard_scope']=common
            out.pop('guard_resolution',None)
            return out
    if out.get('guard'):
        check_reference(out['guard'],{pid},environment,scope=out.get('guard_scope'))
        status = out.get('guard_resolution')
        if status and status.get('reference_id')!=out['guard']['id']:
            out.pop('guard_resolution')
        return out
    directories = list(dict.fromkeys(Path(d['original_project_directory']).resolve()
                       for d in descriptors if d.get('original_project_directory')))
    if not directories:
        directories = [Path(workspace)]
    profile, status = None, None
    if len(directories)==1 and environment in ('REAL','SYNTHETIC'):
        profile,status = from_project(directories[0],pid,environment)
    if status is None:
        status = resolution(pid,environment,reason='P10_AMBIGUOUS_SOURCE')
    out['guard_resolution'] = status
    if profile:
        out['guard'] = profile
    return out


def dataset_binding(source, snapshot, profile, status, *, authority):
    """Separate addendum addressed to the exact archived numeric inputs."""
    p = source.passport
    return sealed(dict(schema=BINDING,numeric_id=p['numeric_id'],snapshot_id=p['snapshot_id'],
        source_project_id=p['source_project_id'],source_plan_id=snapshot['source_plan_id'],
        commit_sha256=p['commit_sha256'],manifest_sha256=p['manifest_sha256'],
        profile=profile,resolution=status,authority=authority))


def archive_binding(source, snapshot):
    if not KNOWN_BINDINGS.is_file():
        return None
    data = json.loads(KNOWN_BINDINGS.read_bytes())
    bundle = verify_sealed(data,'compass.historical-guard-bindings/1')
    ref = bundle['snapshots'].get(source.passport['numeric_id'])
    if ref is None:
        return None
    verify_sealed(ref,BINDING)
    p = source.passport
    require(all(ref[k]==p[k] for k in ('numeric_id','snapshot_id','source_project_id','commit_sha256','manifest_sha256'))
            and ref['source_plan_id']==snapshot['source_plan_id'],
            'P10_ARCHIVE_BINDING','Эталон P10 относится к другой редакции численного снимка.')
    return ref
