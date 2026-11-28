"""One full CPU Cellpose context. The owner guards resources and terminal exit."""
from __future__ import annotations

import ctypes
import functools
import os
from pathlib import Path
import signal
import sys
import time

import numpy as np

from .core import RouteError, atomic_json, file_hash, identity
from .application import read, validate_plan, load_unit_image
from .application_outputs import write_prediction


def execute_step(request, attempt):
    root = Path(request['run_directory']).resolve()
    plan = read(root/'plan.json'); validate_plan(plan)
    if file_hash(root/'plan.json') != request['plan_sha256']:
        raise RouteError('APPLICATION_PLAN_CHANGED', 'Не совпал запрошенный frozen план.')
    unit = next(u for u in plan['units'] if u['key'] == request['unit_key'])
    image, normalization = load_unit_image(root.parent.parent, unit)
    model_card = unit['model']; profile = model_card['profile']
    if file_hash(Path(model_card['checkpoint']).parent/'report.json') != model_card['training_manifest_sha256']:
        raise RouteError('APPLICATION_MODEL_CHANGED', 'Изменился исходный training manifest модели.')
    from .full_cellpose import runtime_check, load_full_model
    runtime = runtime_check(plan['resources']['threads'])
    started = time.monotonic()
    model = load_full_model(model_card['checkpoint'], expected_sha256=model_card['checkpoint_sha256'])
    model.net.eval()
    kwargs = dict(profile['arguments']); kwargs.pop('scientific_O15_qualified')
    kwargs['anisotropy'] = unit['route_plan']['anisotropy']
    required = {'batch_size', 'resample', 'channel_axis', 'z_axis', 'normalize', 'rescale', 'diameter',
                'flow_threshold', 'cellprob_threshold', 'do_3D', 'anisotropy', 'flow3D_smooth',
                'stitch_threshold', 'min_size', 'max_size_fraction', 'niter', 'augment', 'tile_overlap',
                'bsize', 'compute_masks'}
    if (set(kwargs) != required or kwargs['normalize'] is not False or kwargs['do_3D'] is not True
            or kwargs['channel_axis'] != 3 or kwargs['z_axis'] != 0 or kwargs['resample'] is not True
            or profile['route_id'] != 'DENSE_ORTHOGONAL_3D_REFERENCE'):
        raise RouteError('APPLICATION_PROFILE_INCOMPLETE', 'Нужен полный frozen dense профиль, без implicit defaults.')
    x = np.zeros((*image.shape, 3), np.float32); x[..., 0] = image
    calls = 0
    original = model.net.forward
    @functools.wraps(original)
    def observed_forward(*args, **options):
        nonlocal calls
        calls += 1
        atomic_json(attempt/'progress.json', {'stage': 'FULL_CONTEXT_NETWORK', 'forward_calls': calls})
        return original(*args, **options)
    model.net.forward = observed_forward
    import torch
    # Official API: https://github.com/MouseLand/cellpose/blob/v4.2.1.1/cellpose/models.py
    with torch.no_grad():
        labels, flows, _ = model.eval(x, **kwargs)
    labels = np.asarray(labels)
    if (labels.dtype.kind not in 'ui' or (labels.dtype.kind == 'i' and labels.min(initial=0) < 0)
            or labels.max(initial=0) > np.iinfo(np.uint32).max):
        raise RouteError('PREDICTION_LABELS_INVALID', 'Cellpose вернул недопустимые integer labels.')
    labels = labels.astype(np.uint32)
    vectors, logits = np.asarray(flows[1], np.float32), np.asarray(flows[2], np.float32)
    if file_hash(Path(model_card['checkpoint'])) != model_card['checkpoint_sha256']:
        raise RouteError('APPLICATION_MODEL_CHANGED', 'Файл модели изменился во время применения.')
    execution = {'runtime': runtime, 'actual_inference_arguments': kwargs, 'forward_calls': calls,
                 'loaded_checkpoint_sha256': model_card['checkpoint_sha256'],
                 'loaded_checkpoint_path': str(Path(model.pretrained_model).resolve()),
                 'loaded_architecture': 'CPSAM_SAM_ViT_L_24_BLOCKS',
                 'inference_seconds': time.monotonic()-started, 'code': plan['code'],
                 'new_training_executed': False, 'GT_array_access': False,
                 'dynamics': 'PINNED_STOCK_WHOLE_CONTEXT_COMMON_3D', 'flow_threshold_active_in_3D': False}
    destination = root/'units'/unit['key']
    manifest = write_prediction(destination, unit, image, labels, vectors, logits, normalization, execution)
    return {'unit_key': unit['key'], 'result_path': str(destination.relative_to(root.parent.parent)),
            'manifest_sha256': file_hash(destination/'inference_manifest.json'), 'flags': manifest['flags'],
            'result': manifest['result'], 'objects_core': manifest['objects_core']}


def main(path):
    attempt = path.parent
    parent = os.getppid(); ctypes.CDLL(None).prctl(1, signal.SIGTERM)
    if parent == 1 or os.getppid() != parent:
        raise RouteError('OWNER_PROCESS_ENDED', 'Родитель завершился до запуска model child.')
    try:
        value = execute_step(read(path), attempt)
        atomic_json(attempt/'result.json', {'ok': True, 'value': value})
        return 0
    except Exception as error:
        payload = error.as_dict() if isinstance(error, RouteError) else {'code': type(error).__name__, 'message': str(error), 'details': {}}
        atomic_json(attempt/'result.json', {'ok': False, 'error': payload})
        import traceback
        traceback.print_exc()
        return 1


if __name__ == '__main__':
    raise SystemExit(main(Path(sys.argv[1])))
