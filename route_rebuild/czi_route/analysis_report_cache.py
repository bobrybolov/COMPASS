"""One bounded, stat-guarded *view* of a strictly verified local report.

The 100-MB report and object arrays are never retained here. Authoritative full
readers always run the strict loader. A table view may reuse its small descriptor
only while every committed member and directory has the same identity. Changed
ctime, inode, member roster, symlink, or unsupported filesystem forces a strict
read. Nothing is persisted and no scientific value is recomputed.
"""
import copy,json,os,stat,threading
from pathlib import Path
from .analysis_contracts import read,require,verify_sealed
from .core import canonical,RouteError
from .verified_artifact_cache import local_filesystem

MAX_MEMBERS=50000
MAX_DESCRIPTOR_BYTES=4*1024**2
MAX_PATH_BYTES=8*1024**2
_entry=None
_lock=threading.RLock()


def clear():
    global _entry
    with _lock:_entry=None


def _paths(path):
    root=path.parent
    commit=verify_sealed(read(root/'commit.json'),'compass.analysis-commit/1')
    if len(commit['files'])>MAX_MEMBERS:return None
    paths={root,path,root/'commit.json'}
    for name in commit['files']:
        part=Path(name)
        require(not part.is_absolute() and '..' not in part.parts and part.parts,'ANALYSIS_PATH','Недопустимый путь отчёта.')
        p=root/part;paths.add(p)
        while p!=root:p=p.parent;paths.add(p)
    paths=tuple(sorted(paths,key=str))
    return paths if sum(len(os.fsencode(p)) for p in paths)<=MAX_PATH_BYTES else None


def _proof(paths):
    result=[]
    try:
        for p in paths:
            s=p.lstat();directory=stat.S_ISDIR(s.st_mode)
            require(directory or stat.S_ISREG(s.st_mode),'ANALYSIS_PATH','Ссылка или специальный файл в отчёте.')
            names=tuple(sorted(os.listdir(p))) if directory else None
            result.append((s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,names))
    except OSError as error:raise RouteError('ANALYSIS_FILE','Изменился состав отчёта.',path=str(p)) from error
    return tuple(result)


def _safe_path(path):
    path=Path(os.path.abspath(path))
    require(all(not p.is_symlink() for p in (path,*path.parents)),'ANALYSIS_PATH','Ссылка в пути отчёта.')
    return path


def _compact(p,path):
    value=copy.deepcopy({k:p[k] for k in ('id','run_id','plan_id','cohort','coverage','object_table','metric_table')})
    value['numerical_tables']=copy.deepcopy(p.get('numerical_tables',{}))
    value['source_plan']={'units':[{'scene_id':s} for s in sorted({u['scene_id'] for u in p['source_plan']['units']})]}
    # Search raw canonical JSONL only after checking *all* its rows once. Old
    # valid, noncanonical archives retain the original parsed-row search path.
    value['_canonical_objects']=True
    for part in p['object_table']['shards']:
        with (path.parent/'tables'/part['file']).open('rb') as stream:
            for line in stream:
                if line!=canonical(json.loads(line))+b'\n':
                    value['_canonical_objects']=False;break
        if not value['_canonical_objects']:break
    return value


def _load(path,loader):
    global _entry
    paths=_paths(path) if local_filesystem(path.parent) else None
    before=_proof(paths) if paths else None
    value=loader(path)
    compact=_compact(value,path) if paths else None
    if paths:
        require(before==_proof(paths),'ANALYSIS_SOURCE_BUSY','Отчёт изменился во время проверки.')
    _entry=(path,paths,before,compact) if compact is not None and len(canonical(compact))<=MAX_DESCRIPTOR_BYTES else None
    return value


def load_full(path,loader):
    """Strict reader, also prepare a small view under a before/after proof."""
    with _lock:return _load(_safe_path(path),loader)


def table_view(path):
    from .analysis_report import _validate_report_strict
    path=_safe_path(path)
    with _lock:
        if _entry is not None and _entry[0]==path and local_filesystem(path.parent):
            if _proof(_entry[1])==_entry[2]:return copy.deepcopy(_entry[3])
        value=_load(path,_validate_report_strict)
        if _entry is not None:return copy.deepcopy(_entry[3])
        # Unsupported or over-budget closures get the same strict reader.
        return _compact(value,path)
