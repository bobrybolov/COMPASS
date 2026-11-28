"""Explicit safe tensor reads; Ubuntu 9p mmap is not a valid tensor source.

The engineering proof detected byte-correct archives yielding wrong tensor
values only with mmap on the UTM shared 9p mount. Unknown filesystems use
ordinary reads. Existing legacy loader defaults and numerical kernels stay
unchanged. No dtype, precision, model or optimizer conversion is performed.
"""
from pathlib import Path

LOCAL_MMAP_FILESYSTEMS=frozenset(('ext4','ext3','ext2','xfs','btrfs','tmpfs','overlay'))


def mmap_safe(path, *, mountinfo=None):
    resolved=Path(path).resolve(strict=True)
    try:
        lines=(Path('/proc/self/mountinfo').read_text() if mountinfo is None else mountinfo).splitlines()
    except OSError:return False
    candidates=[]
    for line in lines:
        before,sep,after=line.partition(' - ')
        fields=before.split();suffix=after.split()
        if not sep or len(fields)<5 or not suffix:continue
        mount=fields[4]
        for code,char in (('\\040',' '),('\\011','\t'),('\\012','\n'),('\\134','\\')):mount=mount.replace(code,char)
        point=Path(mount)
        if resolved.is_relative_to(point):candidates.append((len(point.parts),suffix[0]))
    return bool(candidates and max(candidates)[1] in LOCAL_MMAP_FILESYSTEMS)


def load(path, *, device='cpu'):
    import torch
    return torch.load(path,map_location=device,weights_only=True,mmap=mmap_safe(path))
