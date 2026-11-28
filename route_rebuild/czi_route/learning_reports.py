"""Immutable report revisions; an atomic HEAD never points at a mutable report."""
import hashlib
from pathlib import Path
from .core import atomic_json,canonical,file_hash
from .remote_contracts import digest,require

def publish(root,folder,head,value):
    root=Path(root).resolve();folder=Path(folder).resolve();require(folder.is_relative_to(root),'LEARNING_REPORT_PATH','Чужой каталог отчёта.')
    path=folder/'reports'/(digest(value)+'.json');expected=hashlib.sha256(canonical(value)+b'\n').hexdigest()
    if path.exists():require(not path.is_symlink() and file_hash(path)==expected,'LEARNING_REPORT_CHANGED','Изменена immutable-редакция отчёта.')
    else:atomic_json(path,value)
    atomic_json(root/head,dict(file=str(path.relative_to(root)),sha256=file_hash(path)))
    return value
