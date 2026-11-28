"""Hash-checked reader for the original remote training checkpoints.

0.31.3 recorded torch.__version__ as TorchVersion, a str subclass. Permit that
one known class without enabling arbitrary pickle loading. New metadata uses
plain JSON strings. Model, AdamW, RNG and exposure state are never discarded.
"""
from pathlib import Path
from ..core import file_hash
from ..remote_contracts import require


def load_checkpoint(path, sha256, *, mmap=True):
    import torch
    from torch.torch_version import TorchVersion

    path = Path(path)
    require(path.is_file() and not path.is_symlink() and file_hash(path) == sha256,
            'CHECKPOINT_INTEGRITY', 'Размер или SHA сохранения не совпал.')
    with torch.serialization.safe_globals([TorchVersion]):
        return torch.load(path, map_location='cpu', weights_only=True, mmap=mmap)
