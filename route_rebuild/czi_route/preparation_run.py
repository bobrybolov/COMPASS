"""Durable image-only P05 generations. No project DB or mask access in workers."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import uuid

import numpy as np

from .core import RouteError, Cancelled, TARGETS, atomic_json, file_hash, identity, specification_root
from .prepared import ordered_z

STAGES = ("CALIBRATED_NATIVE", "SPITFIR_NATIVE", "GAUSSIAN_XY_NATIVE", "SOFT_Z_NATIVE",
          "NORMALIZE_PRESENTATION_N", "MCLAHE_NATIVE_PRESENTATION", "XY512")
ROLES = dict(zip(STAGES, [("R",), ("D",), ("G",), ("W",), ("N",), ("M", "V"), ("W512", "V512")]))
TOTAL_STAGES = len(TARGETS) * len(STAGES)
INTENTS = {"RUN", "PAUSE", "CANCEL"}


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text())


def source_pins():
    manifest = read(specification_root() / "SOURCE_MANIFEST.json")
    suffixes = ("image_preparation_protocol_v3_0.json", "resampling512_protocol_v0_4.json",
                "adaptive-preparation.schema.json", "ADAPTIVE_RULES_RU.md")
    rows = [r for r in manifest['sources'] if r['source_path'].endswith(suffixes)]
    if len(rows) != len(suffixes):
        raise RouteError('PREPARATION_SPEC_MISSING', 'Не найдены все закреплённые источники P05.')
    for r in rows:
        if file_hash(specification_root().parent / r['snapshot_path']) != r['sha256']:
            raise RouteError('SPECIFICATION_CHANGED', 'Изменилась закреплённая редакция подготовки.')
    return {r['source_path']: r['sha256'] for r in rows}


def code_hashes():
    folder = Path(__file__).parent
    return {name: file_hash(folder / name) for name in
            ['preparation.py', 'preparation_run.py', 'geometry.py', 'backends.py', 'prepared.py', 'core.py']}


def binding(inputs, backends):
    from .backends import AuthorBackends
    if isinstance(backends, AuthorBackends):backends._read_manifest()
    required = {'native_arrays_path', 'native_arrays_sha256', 'scene', 'window', 'author_backends'}
    if not required <= set(inputs) or set(inputs) - required - {'file', 'frozen_references'}:
        raise RouteError('PREPARATION_INPUT_FIELDS', 'Допустимы только закреплённые входы подготовки изображений.')
    scene, window = inputs['scene'], inputs['window']
    z, core = ordered_z(scene['source_z']), ordered_z(window['source_z'])
    if not set(core) <= set(z) or scene.get('stale') or window.get('stale'):
        raise RouteError('PREPARATION_INPUT_STALE', 'Нужны актуальные acquired Z и общее raw-окно.')
    from .geometry import physical_grid
    sx, sy, dz = scene['spacing_xyz_um']
    physical_grid(tuple(scene['shape_yx']), (sy, sx))
    if not np.isfinite(dz) or isinstance(dz, bool) or dz <= 0:
        raise RouteError('PREPARATION_GEOMETRY', 'Нужен действительный шаг acquired Z.')
    mapping = scene.get('channel_map', {})
    if (set(mapping) != set(TARGETS) or any(type(v) is not int or v < 0 for v in mapping.values())
            or len(set(mapping.values())) != 3):
        raise RouteError('CHANNEL_MAPPING_REQUIRED', 'Нужна однозначная привязка трёх исходных каналов.')
    file_record = inputs.get('file')
    if file_record:
        from .czi import assert_source
        assert_source(file_record)
        if file_record['content_sha256'] != scene['source_sha256']:
            raise RouteError('PREPARATION_SOURCE_CHANGED', 'CZI и сцена имеют разные хэши.')
    elif scene.get('data_kind') != 'SYNTHETIC_ENGINEERING':
        raise RouteError('PREPARATION_SOURCE_REQUIRED', 'Нужен зарегистрированный нативный CZI.')
    scalar_keys = {'role','frozen','target','source_stage','sha256','acquisition_stratum',
                   'D10_minor_um','D90_equivalent_um','H75_um','wall_P10_um','gap_P10_um',
                   'scientific_status','revision'}
    for target, reference in inputs.get('frozen_references', {}).items():
        if target not in TARGETS or not isinstance(reference, dict) or set(reference) - scalar_keys:
            raise RouteError('PREPARATION_SCALAR_FIELDS', 'В подготовку разрешены только scalar references; массивы масок запрещены.')
    return {'inputs': inputs, 'profile': 'P05_ADAPTIVE_STRONG_1', 'specification': source_pins(),
            'code': code_hashes(), 'backends': {n: backends.identity(n) for n in ['spitfire', 'mclahe']},
            'runtime': {n: importlib.metadata.version(n) for n in ['numpy', 'scipy', 'tifffile']},
            'roles': {'R_D_G_W': 'DIGITAL_ADU', 'N_M_V': 'PRESENTATION_ONLY', 'model_normalization': False}}


def create_run(project_directory, inputs, *, backends=None):
    from .backends import AuthorBackends
    project_directory = Path(project_directory).resolve()
    with project_owned(project_directory):pass
    inputs = json.loads(json.dumps(inputs))
    native = Path(inputs['native_arrays_path']).resolve()
    if not native.is_relative_to(project_directory):
        raise RouteError('PREPARATION_CACHE_PATH', 'Нативный кэш должен принадлежать этому проекту.')
    current = binding(inputs, backends or AuthorBackends(Path(inputs['author_backends'])))
    scene = inputs['scene']
    voxels = len(scene['source_z']) * int(scene['shape_yx'][0]) * int(scene['shape_yx'][1])
    # Seven native float32 branches plus W/V512, publication NPZ and OME.
    required = 3 * (7 * voxels * 4 + 6 * len(scene['source_z']) * 512**2 * 4) + 256*1024**2
    if shutil.disk_usage(project_directory).free < required:
        raise RouteError('PREPARATION_DISK_BUDGET', 'Недостаточно места для нативных стадий и публикации.', required_bytes=required)
    key = str(uuid.uuid4())
    root = project_directory / 'preparation_runs'
    root.mkdir(exist_ok=True)
    temporary = root / ('.creating-' + key)
    temporary.mkdir()
    plan = {'schema': 'czi-route.preparation-plan/1', 'id': key, 'created_at': now(),
            'binding': current, 'binding_hash': identity(current), 'expected_stages': TOTAL_STAGES,
            'estimated_disk_bytes': required, 'scientific_qualification': False}
    atomic_json(temporary / 'plan.json', plan)
    plan_sha = file_hash(temporary / 'plan.json')
    atomic_json(temporary / 'control.json', {'intent': 'RUN', 'plan_sha256': plan_sha})
    atomic_json(temporary / 'status.json', {'state': 'PENDING', 'id': key, 'plan_sha256': plan_sha,
                'completed_stages': [], 'expected_stages': TOTAL_STAGES, 'at': now()})
    os.rename(temporary, root / key)
    _sync(root)
    return {'id': key, 'path': str((root/key).relative_to(project_directory)), 'plan_sha256': plan_sha,
            'scene_key': scene['id'], 'binding_hash': plan['binding_hash'], 'created_at': plan['created_at'], 'state': 'PENDING'}


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)


@contextmanager
def owned(directory):
    lock = (Path(directory) / 'owner.lock').open('a+b')
    try:
        try:fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('PREPARATION_ALREADY_RUNNING', 'Эту версию уже выполняет рабочий процесс.') from error
        yield
    finally:
        lock.close()


@contextmanager
def project_owned(project_directory):
    """A surviving worker also excludes a second generation after GUI loss."""
    lock = (Path(project_directory)/'.preparation-worker.lock').open('a+b')
    try:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('PREPARATION_ALREADY_RUNNING','В этом проекте уже работает подготовка. Сначала дождитесь её или запросите паузу/отмену.') from error
        yield
    finally:lock.close()


def checked_plan(directory, expected_sha):
    directory = Path(directory)
    if file_hash(directory/'plan.json') != expected_sha:
        raise RouteError('PREPARATION_PLAN_CHANGED', 'Изменён замороженный план подготовки.')
    plan = read(directory/'plan.json')
    if (plan.get('schema') != 'czi-route.preparation-plan/1' or plan.get('id') != directory.name
            or identity(plan['binding']) != plan['binding_hash']):
        raise RouteError('PREPARATION_PLAN_CHANGED', 'Нарушена идентичность плана подготовки.')
    return plan


def inspect_run(directory, expected_sha):
    checked_plan(directory, expected_sha)
    status = read(Path(directory)/'status.json')
    if status.get('plan_sha256') != expected_sha:
        raise RouteError('PREPARATION_STATUS_CHANGED', 'Состояние относится к другому плану.')
    if status['state'] == 'RUNNING':
        try:
            with owned(directory):status = dict(status, state='INTERRUPTED', reason='WORKER_ENDED_BEFORE_TERMINAL')
        except RouteError as error:
            if error.code != 'PREPARATION_ALREADY_RUNNING':raise
    return status


def control_run(directory, expected_sha, intent):
    if intent not in INTENTS:
        raise RouteError('PREPARATION_CONTROL', 'Неизвестная команда подготовки.')
    status = inspect_run(directory, expected_sha)
    if status['state'] in ('COMPLETE', 'CANCELLED'):
        raise RouteError('PREPARATION_TERMINAL', 'Версия завершена. Для повторного расчёта создайте новую.')
    if intent == 'RUN' and status['state'] == 'RUNNING':
        raise RouteError('PREPARATION_ALREADY_RUNNING', 'Рабочий процесс уже выполняет эту версию.')
    atomic_json(Path(directory)/'control.json', {'intent': intent, 'plan_sha256': expected_sha})
    if intent == 'CANCEL' and status['state'] != 'RUNNING':
        atomic_json(Path(directory)/'status.json', dict(status, state='CANCELLED', at=now()))


class Paused(Exception):
    pass


class StageStore:
    def __init__(self, directory, plan, expected_sha, progress=None):
        self.directory, self.plan, self.sha = Path(directory), plan, expected_sha
        self.progress = progress
        self.completed, self.parents = [], {}
        self.reused, self.committed = 0, 0
        self.stage_records = []
        self.attempt = str(uuid.uuid4())
        self.attempt_directory = self.directory/'attempts'/self.attempt
        self.attempt_directory.mkdir(parents=True)
        atomic_json(self.attempt_directory/'started.json',{'attempt':self.attempt,'pid':os.getpid(),
                    'at':now(),'plan_sha256':self.sha,'previous_status':read(self.directory/'status.json')})
        self.state('RUNNING')

    def intent(self):
        value = read(self.directory/'control.json')
        if value.get('plan_sha256') != self.sha or value.get('intent') not in INTENTS:
            raise RouteError('PREPARATION_CONTROL_CHANGED', 'Нарушена привязка команды подготовки.')
        return value['intent']

    def is_set(self):
        return self.intent() == 'CANCEL'

    def boundary(self):
        intent = self.intent()
        if intent == 'CANCEL':raise Cancelled()
        if intent == 'PAUSE':raise Paused()

    def state(self, state, **extra):
        value = {'schema': 'czi-route.preparation-state/1', 'id': self.plan['id'], 'state': state,
                 'plan_sha256': self.sha, 'attempt': self.attempt, 'at': now(),
                 'completed_stages': self.completed, 'expected_stages': TOTAL_STAGES,
                 'reused_stages_this_attempt': self.reused, 'committed_stages_this_attempt': self.committed,
                 **extra}
        atomic_json(self.directory/'status.json', value)
        if state in ('COMPLETE','PAUSED','CANCELLED','FAILED'):
            atomic_json(self.attempt_directory/'terminal.json',value)
        return value

    def location(self, target, stage):
        if target not in TARGETS or stage not in STAGES:
            raise RouteError('PREPARATION_STAGE', 'Неизвестная стадия подготовки.')
        return self.directory/'stages'/target/(str(STAGES.index(stage)+1)+'-'+stage)

    def expected(self, target, stage):
        return {'binding_hash': self.plan['binding_hash'], 'target': target, 'stage': stage,
                'parent_manifest_sha256': self.parents.get(target)}

    def _validate_array(self, value, role):
        scene = self.plan['binding']['inputs']['scene']
        shape = (len(scene['source_z']), *( (512,512) if role.endswith('512') else scene['shape_yx']))
        if value.shape != shape or value.dtype != np.float32 or not np.isfinite(value).all():
            raise RouteError('PREPARATION_STAGE_ARRAY', 'Нарушены shape/dtype/finite нативной стадии.', role=role)
        if role in ('N','M','V','V512') and (value.min() < -1e-6 or value.max() > 1+1e-6):
            raise RouteError('PREPARATION_STAGE_RANGE', 'Presentation стадия вышла за [0,1].', role=role)

    def _accepted(self, path, manifest, reused):
        sha = file_hash(path/'manifest.json')
        self.parents[manifest['target']] = sha
        summary = {'target': manifest['target'], 'stage': manifest['stage'],
                   'path': str(path.relative_to(self.directory)), 'manifest_sha256': sha}
        self.completed.append(summary)
        self.stage_records.append(manifest)
        self.reused += int(reused)
        self.committed += int(not reused)
        self.state('RUNNING', current_stage=manifest['target']+' / '+manifest['stage'])
        if self.progress:self.progress(len(self.completed), TOTAL_STAGES, 'Сохранено стадий: '+str(len(self.completed))+' / '+str(TOTAL_STAGES))

    def load(self, target, stage):
        self.boundary()
        path = self.location(target, stage)
        if not path.exists():return None
        manifest = read(path/'manifest.json')
        if (file_hash(path/'manifest.json') != read(path/'commit.json').get('manifest_sha256')
                or manifest.get('schema') != 'czi-route.preparation-stage/1'
                or any(manifest.get(k) != v for k,v in self.expected(target,stage).items())
                or set(manifest.get('arrays',{})) != set(ROLES[stage])):
            raise RouteError('PREPARATION_STAGE_CHANGED', 'Сохранённая стадия имеет другую цепь зависимостей.')
        arrays = {}
        for role, entry in manifest['arrays'].items():
            if entry.get('file') != role+'.npy' or file_hash(path/entry['file']) != entry['file_sha256']:
                raise RouteError('PREPARATION_STAGE_CHANGED', 'Изменён сохранённый массив стадии.', stage=stage, target=target)
            arrays[role] = np.load(path/entry['file'], allow_pickle=False)
            self._validate_array(arrays[role], role)
        self._accepted(path, manifest, True)
        return arrays, manifest['parameters']

    def commit(self, target, stage, arrays, parameters):
        if set(arrays) != set(ROLES[stage]):
            raise RouteError('PREPARATION_STAGE_ROSTER', 'В стадии разрешены только ожидаемые изображения.')
        path = self.location(target,stage)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise RouteError('PREPARATION_STAGE_EXISTS', 'Готовую стадию нельзя перезаписать.')
        temporary = path.parent/('.partial-'+str(uuid.uuid4()))
        temporary.mkdir()
        scene = self.plan['binding']['inputs']['scene']
        entries = {}
        try:
            for role, original in arrays.items():
                value = np.asarray(original,dtype=np.float32)
                self._validate_array(value, role)
                with (temporary/(role+'.npy')).open('wb') as stream:
                    np.save(stream,value,allow_pickle=False);stream.flush();os.fsync(stream.fileno())
                roundtrip = np.load(temporary/(role+'.npy'), mmap_mode='r', allow_pickle=False)
                if not np.array_equal(roundtrip, value):
                    raise RouteError('PREPARATION_STAGE_ROUNDTRIP', 'NPY readback изменил пиксели стадии.')
                del roundtrip
                sx, sy, dz = scene['spacing_xyz_um']
                spacing = [dz, sy*scene['shape_yx'][0]/512, sx*scene['shape_yx'][1]/512] if role.endswith('512') else [dz,sy,sx]
                entries[role] = {'file': role+'.npy', 'file_sha256': file_hash(temporary/(role+'.npy')),
                                 'axes': 'ZYX', 'dtype': 'float32', 'shape': list(value.shape),
                                 'min': float(value.min()), 'max': float(value.max()),
                                 'units': 'PRESENTATION_0_1' if role in ('N','M','V','V512') else 'DIGITAL_ADU',
                                 'source_z': scene['source_z'], 'spacing_zyx_um':spacing,
                                 'xy_transform_count': int(role.endswith('512'))}
            manifest = {'schema':'czi-route.preparation-stage/1', **self.expected(target,stage),
                        'arrays':entries, 'parameters':parameters, 'source_z':scene['source_z'],
                        'spacing_zyx_um': spacing,
                        'scope':'IMAGE_ONLY_NO_MASKS', 'scientific_qualification':False}
            atomic_json(temporary/'manifest.json',manifest)
            atomic_json(temporary/'commit.json',{'manifest_sha256':file_hash(temporary/'manifest.json')})
            self.boundary_cancel_only()
            os.rename(temporary,path);_sync(path.parent)
            self._accepted(path,manifest,False)
            self.boundary()
        finally:
            if temporary.exists():shutil.rmtree(temporary)

    def boundary_cancel_only(self):
        if self.is_set():raise Cancelled()


def _publish(store, arrays, manifest):
    from .prepared import export_prepared
    destination = store.directory/'publication'
    if destination.exists():
        receipt = read(destination/'publication.json')
        if (receipt.get('binding_hash') != store.plan['binding_hash'] or receipt.get('manifest') != manifest
                or any(file_hash(destination/n)!=h for n,h in receipt['files'].items())):
            raise RouteError('PREPARATION_PUBLICATION_CHANGED','Изменена готовая публикация.')
        return receipt
    temporary = store.directory/('.publishing-'+str(uuid.uuid4()))
    temporary.mkdir()
    try:
        with (temporary/'prepared.npz').open('wb') as stream:
            np.savez_compressed(stream,**arrays);stream.flush();os.fsync(stream.fileno())
        artifact_sha = file_hash(temporary/'prepared.npz')
        inputs = store.plan['binding']['inputs']
        exported = export_prepared(temporary, {'scene_key':manifest['scene_key'],'manifest':manifest,'artifact':{'sha256':artifact_sha}},
                                   inputs['scene'], arrays, store, store.progress, file_record=inputs.get('file'))
        atomic_json(temporary/'channel_parameters.json',manifest['channels'])
        atomic_json(temporary/'image_stage_statistics.json',{'expected_stages':TOTAL_STAGES,'completed_stages':TOTAL_STAGES,
                    'stages':[{'target':s['target'],'stage':s['stage'],'arrays':s['arrays']} for s in store.stage_records]})
        atomic_json(temporary/'image_preparation_manifest.json',{'schema':'czi-route.preparation-publication/1',
                    'plan_sha256':store.sha,'binding_hash':store.plan['binding_hash'],'original_manifest':manifest,
                    'native_stages':store.completed,'OME':exported,'scientific_qualification':False})
        atomic_json(temporary/'viewer_config.json',{'schema':'czi-route.native-image-view/1',
                    'native_spacing_zyx_um':[inputs['scene']['spacing_xyz_um'][2],*inputs['scene']['spacing_xyz_um'][1::-1]],
                    'source_z':manifest['source_z'],'core_source_z':manifest['core_source_z'],
                    'native_stage_records':store.completed,'OME_viewer_config':exported['path']+'/viewer_config.json',
                    'mask_arrays':False,'presentation_is_not_model_input':True})
        files = {str(p.relative_to(temporary)):file_hash(p) for p in temporary.rglob('*') if p.is_file()}
        receipt = {'schema':'czi-route.preparation-publication-checks/1','binding_hash':store.plan['binding_hash'],
                   'state':manifest['state'],'files':files,'arrays_sha256':artifact_sha,'manifest':manifest,
                   'OME_path':exported['path'],'native_stages':store.completed,'scientific_qualification':False}
        atomic_json(temporary/'publication.json',receipt)
        store.boundary()
        os.rename(temporary,destination);_sync(store.directory)
        return receipt
    finally:
        if temporary.exists():shutil.rmtree(temporary)


def execute_run(request, progress=None, *, backends=None):
    from .backends import AuthorBackends
    from .preparation import prepare_images
    directory, expected_sha = Path(request['run_directory']), request['plan_sha256']
    plan = checked_plan(directory, expected_sha)
    with owned(directory),project_owned(directory.parent.parent):
        status = read(directory/'status.json')
        if status['state'] == 'CANCELLED':
            raise RouteError('PREPARATION_TERMINAL','Отменённая версия не продолжается; создайте новую.')
        inputs = plan['binding']['inputs']
        backend = backends or AuthorBackends(Path(inputs['author_backends']))
        try:
            if not Path(inputs['native_arrays_path']).resolve().is_relative_to(directory.parent.parent.resolve()):
                raise RouteError('PREPARATION_CACHE_PATH','Нативный кэш больше не принадлежит проекту.')
            if binding(inputs,backend) != plan['binding']:
                raise RouteError('PREPARATION_BINDING_CHANGED','Входы, программа или backend изменились. Нужна новая версия.')
        except Exception as error:
            atomic_json(directory/'status.json',dict(status,state='BLOCKED',at=now(),
                        error=error.as_dict() if isinstance(error,RouteError) else {'message':str(error)}))
            raise


        store = StageStore(directory,plan,expected_sha,progress)
        try:
            store.boundary()
            source = Path(inputs['native_arrays_path'])
            if file_hash(source,store) != inputs['native_arrays_sha256']:
                raise RouteError('NATIVE_CACHE_CHANGED','Изменён нативный кэш подготовки.')
            with np.load(source,allow_pickle=False) as archive:
                if set(archive.files) != set(TARGETS):
                    raise RouteError('PREPARATION_IMAGE_ROSTER','Вход подготовки должен содержать только три нативных изображения.')
                stacks = {target:archive[target] for target in TARGETS}
            if file_hash(source,store) != inputs['native_arrays_sha256']:
                raise RouteError('NATIVE_CACHE_CHANGED','Вход изменился во время чтения.')
            shape = (len(inputs['scene']['source_z']),*inputs['scene']['shape_yx'])
            if any(a.shape != shape for a in stacks.values()):
                raise RouteError('PREPARATION_CHANNEL_GEOMETRY','Кэш не соответствует нативной геометрии сцены.')
            arrays,manifest = prepare_images(stacks,inputs['scene'],inputs['window'],backend,
                    inputs.get('frozen_references'),cancel=store,progress=progress,checkpoint=store)
            store.boundary()
            # Recheck the metadata/source/backend contract before publication.
            if binding(inputs,backend) != plan['binding']:
                raise RouteError('PREPARATION_BINDING_CHANGED','Входы изменились до публикации.')
            receipt = _publish(store,arrays,manifest)
            store.state('COMPLETE',publication='publication',output_state=manifest['state'])
            return {'state':'COMPLETE','run_id':plan['id'],'manifest':manifest,
                    'arrays_path':str(directory/'publication/prepared.npz'),'sha256':receipt['arrays_sha256'],
                    'publication_path':str(directory/'publication'),'OME_path':str(directory/'publication'/receipt['OME_path']),
                    'native_stages':store.completed,'plan_sha256':expected_sha}
        except Paused:
            return store.state('PAUSED')
        except Cancelled:
            return store.state('CANCELLED')
        except Exception as error:
            store.state('FAILED',error=error.as_dict() if isinstance(error,RouteError) else {'message':str(error)})
            raise


def read_stage(directory, expected_sha, target, stage, role):
    """Historical, read-only image inspection. Never a resume/admission helper."""
    directory = Path(directory)
    plan = checked_plan(directory,expected_sha)
    if target not in TARGETS or stage not in STAGES or role not in ROLES[stage]:
        raise RouteError('PREPARATION_STAGE_ROSTER','Неизвестное изображение стадии.')
    parent = None
    for stage_id in STAGES[:STAGES.index(stage)+1]:
        folder = directory/'stages'/target/(str(STAGES.index(stage_id)+1)+'-'+stage_id)
        m = read(folder/'manifest.json')
        digest = file_hash(folder/'manifest.json')
        if (read(folder/'commit.json').get('manifest_sha256') != digest
                or m.get('binding_hash') != plan['binding_hash'] or m.get('target') != target
                or m.get('stage') != stage_id or m.get('parent_manifest_sha256') != parent
                or set(m.get('arrays',{})) != set(ROLES[stage_id])):
            raise RouteError('PREPARATION_STAGE_CHANGED','Нарушена цепь выбранной стадии.')
        parent = digest
    entry = m['arrays'][role]
    if entry['file'] != role+'.npy' or file_hash(folder/entry['file']) != entry['file_sha256']:
        raise RouteError('PREPARATION_STAGE_CHANGED','Изменён выбранный массив стадии.')
    array = np.load(folder/entry['file'],mmap_mode='r',allow_pickle=False)
    if array.dtype != np.float32 or list(array.shape) != entry['shape'] or not np.isfinite(array).all():
        raise RouteError('PREPARATION_STAGE_ARRAY','Некорректное сохранённое изображение.')
    return array, entry
