"""Exact full CPSAM adapter; CPU float32 and explicit bounded 3D profile."""
from __future__ import annotations

import functools
import importlib.metadata
from pathlib import Path

import numpy as np

from .core import RouteError, MODEL_SHA256, file_hash

LIBRARY_PINS={'vit.py':'487f8efc4c8ee4498907b8ab8b3bf211645d8b7657fca7afe73ea3d1408dbf43',
              'models.py':'3b007cb67910720a3d7ac16643c348bba93743e6ab81d9468e90986ca9a38511',
              'core.py':'793c68366e38b306e98528455391b0f440ebb49f32f3a02980d08c3512ef96e8',
              'dynamics.py':'6d68cfa5db9bbe788963456bf979e0d178aa6269543a2387374de25cf4838989'}


def runtime_check(threads=2):
    import torch,cellpose
    if importlib.metadata.version('cellpose')!='4.2.1.1' or torch.__version__!='2.14.0+cpu':
        raise RouteError('TRAIN_RUNTIME_MISMATCH','Нужны Cellpose 4.2.1.1 и CPU PyTorch 2.14.0.')
    root=Path(cellpose.__file__).parent
    if any(file_hash(root/name)!=digest for name,digest in LIBRARY_PINS.items()):
        raise RouteError('CELLPOSE_SOURCE_MISMATCH','Изменились закреплённые исходники полного Cellpose.')
    torch.set_num_threads(threads)
    if torch.get_num_interop_threads()!=1:torch.set_num_interop_threads(1)
    torch.use_deterministic_algorithms(True)
    return {'versions':{n:importlib.metadata.version(n) for n in ['cellpose','torch','numpy','scipy']},
            'source_pins':LIBRARY_PINS,'threads':threads,'device':'cpu','dtype':'float32','AMP':False}


def load_full_model(path, *, expected_sha256=MODEL_SHA256, checkpointed=False, mmap=True):
    import torch
    from cellpose import models
    path=Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or file_hash(path)!=expected_sha256:
        raise RouteError('MODEL_LOAD_MISMATCH','Не совпадает фактический файл весов полного Cellpose.')
    from cellpose.vit import CPSAM
    # Construct the exact official architecture without allocating a second
    # random copy of 304M weights. assign=True binds hash-verified CPU tensors.
    # torch.load mmap uses MAP_PRIVATE, so optimizer writes cannot alter source.
    with torch.device('meta'):
        net=CPSAM(dtype=torch.float32)
    state=torch.load(path,map_location='cpu',weights_only=True,mmap=mmap)
    missing=set(net.state_dict())-set(state)
    if missing=={'diam_labels','diam_mean'}:
        # The pinned stock loader uses strict=False and leaves these two
        # non-learned BaseModel metadata constants at their explicit value 30.
        state=dict(state,diam_labels=torch.tensor([30.],dtype=torch.float32),
                   diam_mean=torch.tensor([30.],dtype=torch.float32))
    net.load_state_dict(state,strict=True,assign=True)
    class MappedCellposeModel(models.CellposeModel):
        def __init__(self):
            self.device=torch.device('cpu');self.gpu=False;self.backbone='sam_vitl'
            self.pretrained_model=str(path);self.net=net
    model=MappedCellposeModel()
    if (Path(model.pretrained_model).resolve()!=path or model.backbone!='sam_vitl'
            or model.net.__class__.__name__!='CPSAM' or len(model.net.encoder.blocks)!=24
            or any(p.device.type!='cpu' or p.dtype!=torch.float32 for p in model.net.parameters())):
        raise RouteError('MODEL_LOAD_MISMATCH','Загружена другая архитектура или численная точность.')
    if file_hash(path)!=expected_sha256:raise RouteError('MODEL_LOAD_MISMATCH','Веса изменились во время загрузки.')
    if checkpointed:activation_checkpointing(model.net)
    return model


def activation_checkpointing(net):
    """Recompute each original SAM block. No layer freezing or forward rewrite."""
    import torch
    from torch.utils.checkpoint import checkpoint
    for block in net.encoder.blocks:
        if getattr(block,'_route_checkpointed',False):continue
        original=block.forward
        @functools.wraps(original)
        def forward(*args,_original=original,_block=block,**kwargs):
            if _block.training and torch.is_grad_enabled():
                return checkpoint(_original,*args,use_reentrant=False,preserve_rng_state=True,**kwargs)
            return _original(*args,**kwargs)
        block.forward=forward;block._route_checkpointed=True
    return net


def trim_cpu_memory():
    """Return already freed glibc pages; no tensor or numerical state is changed."""
    import ctypes
    allocator=ctypes.CDLL(None)
    if hasattr(allocator,'malloc_trim'):allocator.malloc_trim(0)


def memory_bounded_optimizer(optimizer):
    original=optimizer.step
    @functools.wraps(original)
    def step(*args,**kwargs):
        trim_cpu_memory()
        return original(*args,**kwargs)
    optimizer.step=step
    return optimizer


def inference_profile():
    return {'route':'PINNED_CELLPOSE_DENSE_3D_SYNTHETIC_ENGINEERING','batch_size':1,'resample':True,
            'channel_axis':3,'z_axis':0,'normalize':False,'rescale':1.,'diameter':None,
            'flow_threshold':0.4,'cellprob_threshold':0.,'do_3D':True,'anisotropy':2.,
            'flow3D_smooth':0.,'stitch_threshold':0.,'min_size':8,'max_size_fraction':0.4,
            'niter':200,'augment':False,'tile_overlap':0.1,'bsize':256,'compute_masks':True,
            'scientific_O15_qualified':False}


def predict_full(model,image):
    if image.ndim!=3 or image.dtype!=np.float32 or not np.isfinite(image).all():
        raise RouteError('FULL_3D_INPUT','Нужна нормализованная конечная acquired ZYX float32 W.')
    x=np.zeros((*image.shape,3),np.float32);x[...,0]=image
    profile=inference_profile();kwargs={k:v for k,v in profile.items() if k not in ['route','scientific_O15_qualified']}
    labels,flows,_=model.eval(x,**kwargs)
    labels=np.asarray(labels);vectors=np.asarray(flows[1]);prob=np.asarray(flows[2])
    if labels.shape!=image.shape or vectors.shape!=(3,*image.shape) or prob.shape!=image.shape:
        raise RouteError('FULL_3D_OUTPUT','Cellpose вернул другую acquired ZYX-сетку.')
    if not np.isfinite(vectors).all() or not np.isfinite(prob).all():
        raise RouteError('FAILED_NUMERICAL','Неконечные full-3D flows/cellprob.')
    return labels.astype(np.uint32),vectors.astype(np.float32),prob.astype(np.float32)
