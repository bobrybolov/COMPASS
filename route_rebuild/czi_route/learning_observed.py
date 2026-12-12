"""Acquired XY support and a GT-free, content-addressed inference cache.

The old CORE-only executors retain their numerical behaviour. New common-Z
generations opt into one explicit extent; a missing halo never fabricates W.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from . import experiment_manager as E, xy_volume_input as I
from .analysis_contracts import sealed, verify_sealed
from .core import atomic_json, file_hash
from .remote_contracts import digest, read_json, require
from .xy_protocol import PROFILE

CORE = 'CORE_ONLY'
CONTEXT = 'OBSERVED_CONTEXT_THEN_CORE'
EXTENTS = (CORE, CONTEXT)
CACHE = 'compass.learning-xy-cache/1'
PAYLOAD = 'compass.learning-xy-observed/1'


def grid_for(source, extent):
    require(extent in EXTENTS, 'XZ_EXTENT', 'Выберите явную область XY-сборки.')
    g = source['geometry']; shape = g['shape_zyx']; z = g['source_z']
    core = I.grid(shape, z, g['spacing_zyx_um'])
    if extent == CORE:
        return core
    observed = g.get('context_source_z'); ix = g.get('core_indices')
    require(len(z) == 9 and isinstance(observed, list) and isinstance(ix, list)
            and z[0] >= 2 and observed == list(range(z[0]-2, z[-1]+3))
            and ix == list(range(2, 11)),
            'XZ_CONTEXT_REQUIRED', 'Нужны девять CORE и по два приобретённых слоя halo. Для другой опоры выберите отдельную редакцию CORE.',
            source_id=source.get('id'), core_z=z, observed_z=observed)
    return I.grid([len(observed), *shape[1:]], observed, g['spacing_zyx_um'], ix)


def neutral(root, source, extent):
    """Read only W/support, never GT (including on TRAIN and CHECK)."""
    require(source['role'] in ('TRAIN', 'CHECK', 'PROJECT')
            and source['provenance'].get('model_input') == 'PROCESSED_W',
            'XZ_INPUT', 'Нужна зарегистрированная обработанная W.')
    return neutral_file(E.checked(root,source['data']),source,extent)


def neutral_file(path,source,extent):
    g = grid_for(source, extent)
    with np.load(path, allow_pickle=False) as a:
        core = a['image']; support = a['support']
        require(core.dtype == np.float32 and list(core.shape) == source['geometry']['shape_zyx']
                and np.isfinite(core).all() and support.shape == core.shape
                and support.dtype.kind in 'bu' and np.all(support == 1),
                'XZ_SUPPORT', 'Нужна полная наблюдаемая W и прямоугольная опора.')
        if extent == CONTEXT:
            require('context_image' in a.files, 'XZ_CONTEXT_REQUIRED',
                    'Нет сохранённой приобретённой W CONTEXT.')
            image = a['context_image']
            require(image.dtype == np.float32 and list(image.shape) == g['shape_zyx']
                    and np.isfinite(image).all() and np.array_equal(image[g['core_indices']], core),
                    'XZ_CONTEXT_CHANGED', 'CORE W не совпадает с зарегистрированной W CONTEXT.')
            # The accepted prepared W is an acquired rectangle, not a tissue
            # estimate. The core support was explicitly checked above.
            support = np.ones(image.shape, np.uint8)
        else:
            image = core; support = support.astype(np.uint8, copy=False)
    return image, support, g


def normalization(source):
    p = source['provenance']; g = source['geometry']
    if source['environment'] == 'SYNTHETIC':
        return dict(state='SYNTHETIC_REGISTERED_MODEL_INPUT')
    from .learning_route_calibration import NORMALIZATION
    limits = p.get('normalization') or {}
    require(all(k in limits for k in ('P1', 'P99_8'))
            and np.isfinite([limits['P1'], limits['P99_8']]).all()
            and limits['P99_8'] > limits['P1']
            and g.get('P1', limits['P1']) == limits['P1']
            and g.get('P99_8', limits['P99_8']) == limits['P99_8']
            and p.get('preparation_sha256') and p.get('W_sha256'),
            'XZ_NORMALIZATION', 'Нет закреплённого профиля нормирования W.')
    return dict(NORMALIZATION, P1=limits['P1'], P99_8=limits['P99_8'],
                context_source_z=g.get('context_source_z'),
                preparation_sha256=p['preparation_sha256'], W_sha256=p['W_sha256'])


def preparation_id(source):
    return source['provenance'].get('preparation_sha256') or digest(dict(
        fixture=True, native_identity=source['native_identity'], target=source['target']))


def binding(source, image, support, g, extent, weights, profile, runtime, *, fields):
    require(digest(profile) == digest(PROFILE), 'XZ_XY_PROFILE',
            'Общий Z требует закреплённый XY inference без повторного нормирования.')
    from .remote_contracts import sha256
    sha256(weights)
    # Role partition is intentional: TRAIN cannot reuse a CHECK prediction.
    # GT and its revision are not inference inputs. A changed annotation alone
    # can reuse an identical BASE/W inference on the same acquired field.
    return dict(schema=CACHE, source=dict(project_id=source['project_id'], scene_id=source['scene_id'],
        native_identity=source['native_identity'], role=source['role'], target=source['target'],
        environment=source['environment']), extent=extent, grid=g,
        image_sha256=I.image_hash(image), support_sha256=I.image_hash(support),
        normalization=normalization(source), preparation_sha256=preparation_id(source),
        weights_sha256=weights, inference_profile_sha256=digest(profile), runtime=runtime,
        inference_engine_sha256=digest({n:file_hash(Path(__file__).with_name(n+'.py')) for n in
            ('xy_backend','learning_observed')}), fields_required=bool(fields))


def _fields(value, shape):
    require(set(value) == {'cellprob','flow'} and value['cellprob'].shape == tuple(shape)
            and value['flow'].shape == (2,*shape)
            and all(a.dtype == np.float32 and np.isfinite(a).all() for a in value.values()),
            'XZ_FIELDS', 'Неверные исходные XY logits/flows на наблюдаемой сетке.')
    return value


def runtime_descriptor(runtime, environment):
    if runtime.get('state') in ('KNOWN','SYNTHETIC_ANALYTICAL'):
        return runtime
    return dict(runtime,state='KNOWN' if environment=='REAL' else 'SYNTHETIC_ANALYTICAL')


def _read_cache(folder, expected, image, support):
    from .xy_volume_runtime import checked
    receipt = verify_sealed(read_json(folder/'receipt.json'), CACHE)
    require(receipt['binding'] == expected and receipt['GT_arrays_read']==0 and receipt['scientific_qualification'] is False, 'XZ_CACHE_CHANGED', 'Кэш относится к другой W, сетке, модели или среде.')
    path = checked(folder, 'neutral/input.json', receipt['neutral_sha256'])
    v, a = I.read(path)
    s, pv = expected['source'], v['provenance']
    require(all(v[k] == s[k] for k in ('project_id','scene_id','role','target'))
            and v['environment_kind'] == s['environment'] and v['grid'] == expected['grid']
            and pv['weights_sha256'] == expected['weights_sha256']
            and pv['inference_profile_sha256'] == expected['inference_profile_sha256']
            and pv['preparation_sha256'] == expected['preparation_sha256']
            and pv['model_input_sha256'] == expected['image_sha256']
            and pv['model_runtime'] == runtime_descriptor(expected['runtime'],s['environment'])
            and np.array_equal(a['image'], image) and np.array_equal(a['observation_support'], support),
            'XZ_CACHE_CHANGED', 'Кэш не совпал с зарегистрированной W и моделью.')
    require(receipt['label_sha256'] == I.image_hash(a['labels']),
            'XZ_CACHE_CHANGED', 'Не совпали исходные XY маски.')
    fields = None
    if expected['fields_required']:
        with np.load(checked(folder,'fields.npz',receipt['fields_sha256']), allow_pickle=False) as dat:
            fields = _fields({k:dat[k] for k in dat.files}, image.shape)
    else:
        require(receipt['fields_sha256'] is None, 'XZ_CACHE_CHANGED', 'Непредусмотренное поле кэша.')
    return path, a['labels'], fields, receipt


def _infer(backend, weight_path, expected, image, g, path, boundary):
    require(backend.route == 'XY' and backend.target == expected['source']['target'],
            'XZ_XY_PROFILE','Ортогональная модель не направляется в XY-сборку.')
    sha = expected['weights_sha256']; source = expected['source']
    boundary()
    if backend.kind == 'SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM':
        require(source['environment'] == 'SYNTHETIC','LEARNING_REAL_MODEL','SYN не принимает REAL.')
        from scipy import ndimage
        backend.open_weights(weight_path, sha)
        # Analytical fixture ONLY, derived from W, not copied from GT.
        threshold = .55 - .15*backend.level
        labels = np.stack([ndimage.label(p > threshold)[0] for p in image]).astype(np.uint32)
        fields = dict(cellprob=np.asarray((image-threshold)*10,np.float32),
                      flow=np.zeros((2,*image.shape),np.float32)) if expected['fields_required'] else None
    else:
        require(backend.kind == 'FULL_CPSAM_V2_EXPERIMENT','XZ_XY_PROFILE','Нужен совместимый исполнитель XY.')
        if backend.model is None or backend.weight_hash != sha:
            backend.open_weights(weight_path, sha)
        labels = backend.prediction(image, path, source['native_identity'],
            source_z=g['source_z'], capture_logits=expected['fields_required'],
            capture_fields=expected['fields_required'])
        fields = None
        if expected['fields_required']:
            f = []; d = []
            for i in range(len(image)):
                with np.load(path/(f'z{i:03d}.npz'),allow_pickle=False) as a:
                    f.append(a['cellprob']); d.append(a['flow'])
            fields = dict(cellprob=np.stack(f), flow=np.stack(d,axis=1))
    return labels, fields


def prediction(cache, pool, source, extent, weights, profile, runtime, *,
               backend=None, weight_path=None, fields=False, archive=None,
               mode='BASE', boundary=lambda:None):
    """Returns a verified neutral prediction, immutable across assembly revisions.

    Archive intake is only BASE/TRAIN, exact W/profile/weights/runtime. It never
    attempts to manufacture missing diagnostic fields. Failed partial plane work
    is owned by the same content key and can resume.
    """
    from .learning_channel_worker import writer
    from .full_route_data import save_npz
    import shutil
    image, support, g = neutral(pool, source, extent)
    key = binding(source,image,support,g,extent,weights,profile,runtime,fields=fields)
    folder = Path(cache)/digest(key); folder.mkdir(parents=True,exist_ok=True)
    with writer(folder):
        boundary()
        if (folder/'receipt.json').exists():
            path, labels, diagnostics, receipt = _read_cache(folder,key,image,support)
            return dict(path=path,labels=labels,fields=diagnostics,receipt=receipt,cache_hit=True)
        if archive is not None:
            require(source['role']=='TRAIN' and extent==CORE and mode=='BASE' and not fields,
                    'XZ_CACHE_SCOPE','Архив BASE допускается только для TRAIN CORE.')
            old, data = I.read(archive)
            pv = old['provenance']
            require(old['role']=='TRAIN' and pv['mode']=='BASE'
                    and all(old[k]==source[k] for k in ('project_id','scene_id','target'))
                    and old['environment_kind']==source['environment'] and old['grid']==g
                    and pv['weights_sha256']==weights and pv['inference_profile_sha256']==digest(profile)
                    and pv['model_runtime']==runtime_descriptor(runtime,source['environment']) and pv['preparation_sha256']==preparation_id(source)
                    and np.array_equal(data['image'],image)
                    and np.array_equal(data['observation_support'],support),
                    'XZ_CACHE_CHANGED','Архив BASE относится к другой W, сетке, модели или среде.')
            labels = data['labels']; diagnostics = None; origin='VERIFIED_ARCHIVED_BASE'
        else:
            require(backend is not None and weight_path is not None,
                    'XZ_BASE_REQUIRED','Нет готового BASE prediction или совместимой среды.')
            labels,diagnostics = _infer(backend,weight_path,key,image,g,folder/'planes',boundary)
            origin='COMPUTED_W_ONLY'
        require(labels.dtype==np.uint32 and labels.shape==image.shape and not np.any(labels[support==0]),
                'XZ_GRID','Неверная XY маска на наблюдаемой сетке.')
        if fields:
            _fields(diagnostics,image.shape)
            save_npz(folder/'fields.npz',diagnostics)
        # Publish the neutral folder atomically. Only an uncommitted owned
        # staging directory may be replaced; no accepted artifact is changed.
        with TemporaryDirectory(dir=folder,prefix='neutral-stage-') as temp:
            stage=Path(temp)/'neutral'
            I.write(stage,labels,image,support,project=source['project_id'],scene=source['scene_id'],
                target=source['target'],role=source['role'],environment=source['environment'],
                geometry=g,provenance=dict(weights_sha256=weights,model_input_sha256=key['image_sha256'],
                inference_profile_sha256=key['inference_profile_sha256'],
                preparation_sha256=key['preparation_sha256'],model_runtime=runtime_descriptor(runtime,source['environment']),
                mode=mode,support_origin='REGISTERED_FULL_ACQUIRED_RECTANGLE'))
            dest=folder/'neutral'
            if dest.exists():
                require(not dest.is_symlink(),'XZ_CACHE_CHANGED','Недопустимый кэш.')
                require(I.content_identity(dest/'input.json')==I.content_identity(stage/'input.json'),
                        'XZ_CACHE_CHANGED','Незавершённый кэш отличается от повторной проверки.')
            else:os.replace(stage,dest)
        receipt=sealed(dict(schema=CACHE,binding=key,neutral_sha256=file_hash(dest/'input.json'),
            label_sha256=I.image_hash(labels),fields_sha256=file_hash(folder/'fields.npz') if fields else None,
            origin=origin,GT_arrays_read=0,scientific_qualification=False))
        atomic_json(folder/'receipt.json',receipt)
        path,labels,diagnostics,receipt=_read_cache(folder,key,image,support)
        return dict(path=path,labels=labels,fields=diagnostics,receipt=receipt,cache_hit=False)


def payload(folder, value):
    """Portable additional observation; existing core outputs remain unchanged."""
    from .full_route_data import save_npz
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    r=value['receipt'];b=r['binding']
    path=folder/'xy-observed.npz'
    data=dict(labels=value['labels'])
    if value['fields'] is not None:data.update(value['fields'])
    save_npz(path,data)
    return sealed(dict(schema=PAYLOAD,binding=b,cache_id=r['id'],
        file=path.name,sha256=file_hash(path),label_sha256=I.image_hash(data['labels']),
        fields_present=value['fields'] is not None,scientific_qualification=False))


def read_payload(folder, receipt, source, core_labels, *, weights, profile_sha, runtime,
                 extent, pool=None, input_path=None, fields=False):
    from .xy_volume_runtime import checked
    r=verify_sealed(receipt,PAYLOAD);b=r['binding'];s=b['source'];g=grid_for(source,extent)
    require(r['file']=='xy-observed.npz' and b['schema']==CACHE and b['extent']==extent and b['grid']==g
            and all(s[k]==source[k] for k in ('project_id','scene_id','target','role','environment','native_identity'))
            and b['weights_sha256']==weights and b['inference_profile_sha256']==profile_sha
            and b['runtime']==runtime and b['normalization']==normalization(source)
            and b['preparation_sha256']==preparation_id(source)
            and r['scientific_qualification'] is False and b['fields_required']==r['fields_present']
            and (not fields or r['fields_present']), 'XZ_PREDICTION_BINDING','XY observation другого входа, канала или модели.')
    with np.load(checked(folder,r['file'],r['sha256']),allow_pickle=False) as a:
        expected={'labels','cellprob','flow'} if r['fields_present'] else {'labels'}
        require(set(a.files)==expected,'XZ_FIELDS','Неполная XY observation.')
        labels=a['labels']; diagnostics=_fields({k:a[k] for k in ('cellprob','flow')},g['shape_zyx']) if r['fields_present'] else None
    require(labels.dtype==np.uint32 and list(labels.shape)==g['shape_zyx']
            and I.image_hash(labels)==r['label_sha256'] and np.array_equal(labels[g['core_indices']],core_labels),
            'XZ_CONTEXT_CHANGED','Изменены XY IDs или отображение CORE.')
    if pool is not None or input_path is not None:
        image,support,_=neutral(pool,source,extent) if input_path is None else neutral_file(input_path,source,extent)
        require(b['image_sha256']==I.image_hash(image) and b['support_sha256']==I.image_hash(support),
                'XZ_CACHE_CHANGED','Изменены W или область наблюдения.')
    return labels,diagnostics,g
