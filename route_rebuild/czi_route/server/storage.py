"""Report the actual workspace filesystem; production state must outlive RAM.

The A10 host mounted /tmp as tmpfs. Capacity alone did not distinguish disk
from RAM and a checkpoint export exhausted memory. No mount is changed here.
"""
import os,re
from pathlib import Path
from ..remote_contracts import require

MEMORY_FILESYSTEMS={'tmpfs','ramfs','devtmpfs'}

def workspace_storage(path,*,require_disk=False,mountinfo=Path('/proc/self/mountinfo')):
    root=Path(path).resolve();existing=root
    while not existing.exists() and existing!=existing.parent:existing=existing.parent
    selected=None
    if Path(mountinfo).is_file():
        for row in Path(mountinfo).read_text().splitlines():
            left,separator,right=row.partition(' - ')
            fields=left.split();kind=right.split()
            if not separator or len(fields)<5 or not kind:continue
            # Linux mountinfo encodes spaces, tabs, newlines and backslashes.
            mount=Path(re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),fields[4]))
            if root.is_relative_to(mount) and (selected is None or len(mount.parts)>=len(selected[0].parts)):
                selected=(mount,kind[0])
    stats=os.statvfs(existing);kind=selected[1] if selected else None
    value=dict(schema='compass.workspace-storage/1',path=str(root),existing_parent=str(existing),
        mount_point=str(selected[0]) if selected else None,filesystem=kind,
        memory_backed=kind in MEMORY_FILESYSTEMS if kind else None,
        free_bytes=stats.f_bavail*stats.f_frsize,total_bytes=stats.f_blocks*stats.f_frsize)
    if require_disk:
        require(kind is not None,'WORKSPACE_STORAGE_UNKNOWN','Не удалось определить файловую систему рабочих данных.')
        require(kind not in MEMORY_FILESYSTEMS,'WORKSPACE_MEMORY_BACKED',
                'Рабочие данные и сохранения разместите на диске; выбранная папка находится в оперативной памяти.',storage=value)
    return value
