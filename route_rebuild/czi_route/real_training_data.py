"""Two corrected TRAIN snapshots -> sparse full sections and fresh 2D flows.

Only the declared TRAIN allowlist is opened. Mac programs are never imported.
The acquired global-ID volume stays immutable; local components are derivatives.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .core import RouteError, TARGETS, atomic_json, file_hash, identity
from .real_training_protocol import protocols, protocol_identity
from .sections import SectionGeometry, extract_section

INPUT_SCHEMA = 'czi-route.corrected-mac-train-input/1'
DATASET_SCHEMA = 'czi-route.fixed-real-training-dataset/1'


def read(path):
    return json.loads(Path(path).read_text())


def checked_file(root, descriptor):
    root = Path(root).resolve()
    path = (root / descriptor['file']).resolve()
    if not path.is_relative_to(root) or file_hash(path) != descriptor['sha256']:
        raise RouteError('REAL_TRAIN_INPUT_CHANGED', 'Изменился вход или его путь выходит за неизменяемый набор.')
    return path


def input_manifest(path, *, verify_files=True):
    path = Path(path).resolve()
    value = read(path)
    if (value.get('schema') != INPUT_SCHEMA or len(value.get('sources', [])) != 2
            or value.get('biological_n') != 1 or value.get('CHECK_arrays_read') != 0
            or value.get('input_class') != 'OWNER_SUPPLIED_CORRECTED_TRAIN'):
        raise RouteError('REAL_TRAIN_INPUT_SCHEMA', 'Нужны два явно разрешённых исправленных TRAIN одного проекта.')
    sources = value['sources']
    if len({s['scene_key'] for s in sources}) != 2:
        raise RouteError('REAL_TRAIN_SOURCE_DUPLICATE', 'Два TRAIN должны быть разными исходными сценами.')
    for source in sources:
        if (source.get('role') not in ('TRAIN', 'TRAIN_DEVELOPMENT')
                or set(source.get('targets', {})) != set(TARGETS)):
            raise RouteError('CHECK_TRAINING_FORBIDDEN', 'Источник не является полным разрешённым TRAIN.')
        for target, row in source['targets'].items():
            task = row['task']
            if (task['role'] != source['role'] or task['scene_key'] != source['scene_key']
                    or task['target'] != target or task['channel_index'] != TARGETS.index(target)):
                raise RouteError('REAL_TRAIN_CHANNEL_BINDING', 'Нарушена semantic target/W channel привязка.')
    if verify_files:
        for descriptor in value['files'].values():
            checked_file(path.parent, descriptor)
    return value


def positions(length):
    if type(length) is not int or length < 8:
        raise RouteError('REAL_TRAIN_GEOMETRY', 'Для 8 разнесённых ортосечений нужно не менее 8 пикселей.')
    return [int((i+.5)*length/8) for i in range(8)]


def snapshot_arrays(input_root, source, target):
    row = source['targets'][target]
    current = read(checked_file(input_root, row['current']))
    task = row['task']
    binding = {k: task[k] for k in ('id', 'working_sha256', 'view_sha256',
               'initial_labels_sha256', 'source_Z', 'spacing_zyx_um')}
    import hashlib
    expected = hashlib.sha256((json.dumps(binding, ensure_ascii=False, indent=2,
                                          allow_nan=False)+'\n').encode()).hexdigest()
    if (current['binding'] != expected or current['snapshot']['sha256'] != row['snapshot']['sha256']
            or task['working_sha256'] != source['W']['sha256']):
        raise RouteError('REAL_TRAIN_SNAPSHOT_BINDING', 'Current snapshot не связан с этим W/target/геометрией.')
    with np.load(checked_file(input_root, row['snapshot']), allow_pickle=False) as arrays:
        labels, unknown, reviewed = [arrays[n] for n in ('labels', 'unknown', 'reviewed')]
    if (labels.shape != (9,512,512) or labels.dtype != np.uint32 or unknown.shape != labels.shape
            or unknown.dtype != bool or reviewed.shape != (9,) or reviewed.dtype != bool
            or reviewed.tolist() != current['reviewed']):
        raise RouteError('REAL_TRAIN_LABEL_GRID', 'Нужны исходные uint32 ZYX labels и отдельные unknown/reviewed.')
    if unknown.any():
        raise RouteError('REAL_TRAIN_UNKNOWN_O07', 'Этот режим не обучается на неизвестной поддержке; O07 не решён.')
    return labels, (~unknown).astype(np.uint8), reviewed, current


def prepare_dataset(input_path, directory, progress=None):
    import torch
    import tifffile
    from cellpose import dynamics
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    from .full_route_data import save_npz
    from .training_plan import explicit_normalization
    input_path, directory = Path(input_path).resolve(), Path(directory).resolve()
    inputs = input_manifest(input_path)
    if file_hash(Path(dynamics.__file__)) != CELLPOSE_DYNAMICS_SHA256:
        raise RouteError('FLOW_BACKEND_MISMATCH', 'Изменился закреплённый код fresh flow targets.')
    result = {'schema': DATASET_SCHEMA, 'input_manifest_sha256': file_hash(input_path),
              'protocol_sha256': protocol_identity(), 'sources': [], 'targets': {t: [] for t in TARGETS},
              'CHECK_arrays_read': 0, 'input_class': inputs['input_class'],
              'flow_before_crop_and_padding': True, 'quality_metrics': None}
    done = 0
    for source in inputs['sources']:
        with tifffile.TiffFile(checked_file(input_path.parent, source['W'])) as image_file:
            axes = image_file.series[0].axes
            W = image_file.asarray()
        context = tifffile.imread(checked_file(input_path.parent, source['context_W']))
        prep = read(checked_file(input_path.parent, source['preparation_manifest']))
        observed = prep['source_item']['observed_source_z_0based']
        if axes != 'CZYX' or W.shape != (3,9,512,512) or context.shape != (3,len(observed),512,512):
            raise RouteError('REAL_TRAIN_W_GRID', 'Нужны semantic CZYX W и согласованный observed контекст.')
        if W.dtype != np.float32 or context.dtype != np.float32 or not np.isfinite(W).all() or not np.isfinite(context).all():
            raise RouteError('REAL_TRAIN_W_VALUES', 'Нужны конечные float32 рабочие изображения.')
        for ci, target in enumerate(TARGETS):
            task = source['targets'][target]['task']
            core_z = task['source_Z']
            core_indices = [observed.index(z) for z in core_z]
            if not np.array_equal(W[ci], context[ci,core_indices]):
                raise RouteError('REAL_TRAIN_CONTEXT_MISMATCH', 'Core W не совпадает с теми же acquired слоями контекста.')
            labels, support, reviewed, current = snapshot_arrays(input_path.parent, source, target)
            norm_z = [z for z in observed if core_z[0]-2 <= z <= core_z[-1]+2]
            norm_indices = [observed.index(z) for z in norm_z]
            lo, hi = np.percentile(context[ci,norm_indices].astype(np.float64), [1,99.8], method='linear')
            image = explicit_normalization(W[ci], float(lo), float(hi), clip=True)
            norm = dict(domain='CORE_PLUS_OBSERVED_HALO_2', source_z=norm_z,
                        incomplete_halo=len(norm_z)!=len(core_z)+4, P1=float(lo), P99_8=float(hi),
                        estimator='LINEAR_FLOAT64', clip=True, normalize_in_model=False)
            geometry = SectionGeometry(tuple(labels.shape), tuple(task['spacing_zyx_um']), tuple(core_z))
            result['sources'].append(dict(source=source['scene_key'], scene_name=source['scene_name'],
                target=target, role=source['role'], task_id=task['id'],
                snapshot_sha256=source['targets'][target]['snapshot']['sha256'],
                W_sha256=source['W']['sha256'], normalization=norm, geometry=geometry.manifest(),
                stored_IDs=int(np.count_nonzero(np.unique(labels))), reviewed_planes=int(reviewed.sum()),
                review_completion='USER_STATED_NOT_INFERRED_FLAGS', sequence=current['sequence'],
                preparation_identity=prep['identity'],
                preparation_scientific_qualification=prep['scientific_qualification']))
            for orientation, indices in [('YX',list(range(9))), ('ZX',positions(512)), ('ZY',positions(512))]:
                for index in indices:
                    section = extract_section(image, labels, support, geometry, orientation, index)
                    section.metadata.update(intensity_role='W_EXTERNAL_MODEL_NORMALIZED',normalization=norm)
                    fields = dynamics.labels_to_flows([section.labels.copy()], files=None,
                        device=torch.device('cpu'), redo_flows=True, niter=None, return_flows=True)[0]
                    if fields.shape != (4,*section.image.shape) or not np.isfinite(fields).all():
                        raise RouteError('FLOW_TARGET_OUTPUT', 'Fresh full-section flows имеют неверную форму или значения.')
                    key = source['scene_key']+'_'+target+'_'+orientation+'_'+str(index)
                    path = directory/'sections'/target/(key+'.npz')
                    save_npz(path, {'image':section.image, 'labels':section.labels,
                                   'support':section.support, 'flow':fields[2:].astype(np.float32)})
                    row = dict(id=key, source=source['scene_key'], target=target, orientation=orientation,
                               index=index, shape=list(section.image.shape), file=str(path.relative_to(directory)),
                               sha256=file_hash(path), mapping=section.mapping, metadata=section.metadata,
                               negative=not bool(section.labels.any()), normalization=norm)
                    result['targets'][target].append(row)
                    done += 1
                    if progress: progress(done,150,'Реальные TRAIN: полные сечения и свежие flows')
    if any(len(rows)!=50 for rows in result['targets'].values()):
        raise RouteError('REAL_TRAIN_SECTION_COUNT', 'Нужно ровно 50 сечений на целевой канал.')
    # A changed input cannot silently create a new identity mid-preparation.
    if file_hash(input_path) != result['input_manifest_sha256']:
        raise RouteError('REAL_TRAIN_INPUT_CHANGED', 'Манифест входа изменился во время подготовки.')
    input_manifest(input_path)
    atomic_json(directory/'dataset.json',result)
    return result


def sample_for_update(rows, seed, update):
    """Exactly one visit per section per epoch; selection is independent of masks."""
    if len(rows)!=50 or type(update) is not int or not 0<=update<2500:
        raise RouteError('REAL_TRAIN_DOSE', 'Нужны 50 сечений и update из фиксированной дозы 0..2499.')
    epoch, offset = divmod(update,50)
    rng = np.random.default_rng(int(identity(dict(seed=seed,epoch=epoch))[:16],16))
    row = rows[int(rng.permutation(50)[offset])]
    return row, np.random.default_rng(int(identity(dict(seed=seed,update=update,kind='crop_D4'))[:16],16))


def crop_section(directory, row, rng):
    from .training_math import d4
    with np.load(checked_file(directory,row),allow_pickle=False) as arrays:
        image,labels,support,flow = [arrays[n] for n in ('image','labels','support','flow')]
    h,w = image.shape
    y,x = int(rng.integers(max(1,h-256+1))), int(rng.integers(max(1,w-256+1)))
    ch,cw = min(h,256), min(w,256)
    py,px = (256-ch)//2, (256-cw)//2
    image_out = np.zeros((3,256,256),np.float32)
    label_out = np.zeros((256,256),np.uint32)
    support_out = np.zeros((256,256),np.uint8)
    flow_out = np.zeros((2,256,256),np.float32)
    source_box, dest_box = (slice(y,y+ch),slice(x,x+cw)), (slice(py,py+ch),slice(px,px+cw))
    image_out[0][dest_box]=image[source_box]
    label_out[dest_box]=labels[source_box]
    support_out[dest_box]=support[source_box]
    flow_out[(slice(None),*dest_box)]=flow[(slice(None),*source_box)]
    code = int(rng.integers(8))
    return d4(image_out,label_out,support_out,flow_out,code), dict(
        source=row['source'],section_id=row['id'],orientation=row['orientation'],
        crop_yx=[y,x,ch,cw],padding_yx=[py,px],augmentation_D4=code)
