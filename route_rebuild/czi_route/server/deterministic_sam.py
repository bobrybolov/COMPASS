"""Explicit CPU-reference positional operator inside the full float32 CUDA SAM.

Torch 2.14 CUDA linear1d backward has no deterministic implementation. Keep
the original SAM function, tensors, graph and parameters; evaluate only this
small positional expression on CPU, then copy its result back with autograd.
The isolated worker owns one model; no library files or global Torch operator
are modified. This process-local SAM binding is pinned in the GPU profile.
"""
from functools import wraps
from pathlib import Path
from ..core import file_hash
from ..remote_contracts import require

POLICY='CPU_FLOAT32_REFERENCE'
SAM_ENCODER_SHA256='ec9dd904e88c0d8feef5c62d9459fb517036990854ab390a7635e3d9dbed00e4'

def reference_relative_positions(original,q_size,k_size,rel_pos):
    if rel_pos.device.type!='cuda':return original(q_size,k_size,rel_pos)
    import torch
    require(rel_pos.dtype==torch.float32,'REL_POS_PRECISION','Нужны float32 позиционные параметры SAM.')
    # Both copies retain autograd. No detach, freezing or replacement Parameter.
    return original(q_size,k_size,rel_pos.to(device='cpu')).to(device=rel_pos.device)

def install_relative_position_reference():
    from segment_anything.modeling import image_encoder
    require(file_hash(Path(image_encoder.__file__))==SAM_ENCODER_SHA256,'SAM_SOURCE_CHANGED','Изменился исходный позиционный оператор SAM.')
    current=image_encoder.get_rel_pos
    if getattr(current,'_compass_relative_position_policy',None)==POLICY:return
    require(current.__module__==image_encoder.__name__ and current.__name__=='get_rel_pos',
            'SAM_OPERATOR_CHANGED','Позиционный оператор SAM уже изменён другим исполнителем.')
    @wraps(current)
    def reference(q_size,k_size,rel_pos):
        return reference_relative_positions(current,q_size,k_size,rel_pos)
    reference._compass_relative_position_policy=POLICY
    image_encoder.get_rel_pos=reference
