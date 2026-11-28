"""Measured input sizes and explicit peak estimate; no implicit precision/device change."""
import shutil
from pathlib import Path
from .remote_contracts import require


def estimate(weight_bytes, channels, *, adaptive=False, source_bytes=0, candidates=1):
    require(type(weight_bytes) is int and weight_bytes>0 and 1<=channels<=3 and 1<=candidates<=8,
            'LEARNING_RESOURCE_OPTIONS','Неверные параметры оценки ресурсов.')
    full=3*weight_bytes+64*1024**2
    checkpoints=(6 if adaptive or candidates>1 else 3)+2*(channels-1)
    reserve=2*1024**3
    return dict(initial_weights_bytes=weight_bytes,full_state_estimate_bytes=full,
                retained_full_state_copies=checkpoints,source_bytes=source_bytes,reserve_bytes=reserve,
                required_bytes=checkpoints*full+channels*weight_bytes+source_bytes+reserve,
                measured_checkpoint=False,historical_exposure_equalized=False)


def preflight(root, result):
    free=shutil.disk_usage(Path(root)).free
    require(free>=result['required_bytes'],'LEARNING_DISK','Нет запаса диска для полного состояния, моделей и временной записи.',
            required_bytes=result['required_bytes'],available_bytes=free)
    return dict(result,available_bytes=free)
