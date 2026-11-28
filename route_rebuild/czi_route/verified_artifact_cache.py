"""Bounded process-local verification of app-owned write-once file closures.

No arrays or authentication material are retained. Final barriers use strict
readers and never consult this cache. Unsupported filesystems always miss.
"""
import copy,ctypes,os,stat,threading
from collections import OrderedDict
from contextlib import ExitStack
from pathlib import Path
from czi_route.remote_contracts import canonical,digest,require


def local_filesystem(path):
    if os.name!='posix' or not Path('/proc/self/mountinfo').exists():return False
    # Linux statfs begins with f_type; allocate enough space for all fields.
    buf=ctypes.create_string_buffer(256)
    try:
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.statfs(os.fsencode(path),ctypes.byref(buf))!=0:return False
        magic=ctypes.c_long.from_buffer(buf).value & 0xffffffff
        return magic in (0xef53,0x58465342,0x9123683e,0x01021994,0x794c7630)
    except (OSError,ValueError,AttributeError):return False


def signature(path):
    p=Path(path);s=p.lstat()
    require(not stat.S_ISLNK(s.st_mode),'XV_CHANGED','Ссылка в immutable closure.',file=str(p))
    names=tuple(sorted(x.name for x in p.iterdir())) if stat.S_ISDIR(s.st_mode) else None
    require(stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode),'XV_CHANGED','Неподдержанный immutable файл.')
    return (str(p),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,names)


class VerifiedArtifactCache:
    def __init__(self,owned_root,namespace,*,write_once=False,max_entries=8192,max_bytes=32*1024**2):
        self.root=Path(owned_root).resolve();self.namespace=digest(namespace)
        require(1<=max_entries<=8192 and 1024<=max_bytes<=32*1024**2,'XV_CACHE_BUDGET','Неверный metadata cache budget.')
        self.enabled=bool(write_once and local_filesystem(self.root))
        self.max_entries=max_entries;self.max_bytes=max_bytes;self.entries=OrderedDict();self.bytes=0
        self.lock=threading.RLock();self.stats=dict(hits=0,misses=0,rejects=0,strict=0,evictions=0)

    def invalidate(self):
        with self.lock:self.entries.clear();self.bytes=0

    def read(self,path,closure,loader,*,expected_sha256=None,strict=False):
        path=Path(path).absolute();paths=sorted(set([path,*map(lambda p:Path(p).absolute(),closure)]),key=str)
        # A cache is explicit authority over one app-owned subtree only.
        for p in paths:
            require(p.is_relative_to(self.root),'XV_CACHE_SCOPE','Файл вне cache namespace.')
            for parent in (p,*p.parents):
                require(not parent.is_symlink(),'XV_CHANGED','Ссылка в immutable пути.')
                if parent==self.root:break
        if strict or not self.enabled:
            with self.lock:self.stats['strict']+=1
            return loader()
        before=tuple(signature(p) for p in paths)
        key=(self.namespace,str(path),expected_sha256,before)
        with self.lock:
            if key in self.entries:
                self.stats['hits']+=1;self.entries.move_to_end(key)
                return copy.deepcopy(self.entries[key][0])
            self.stats['misses']+=1
        try:
            with ExitStack() as stack:
                descriptors=[]
                for p in paths:
                    if p.is_dir():continue
                    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW);stack.callback(os.close,fd)
                    descriptors.append((p,fd,os.fstat(fd)))
                value=loader()
                for p,fd,s in descriptors:
                    now=os.fstat(fd);current=p.lstat()
                    identity=lambda v:(v.st_dev,v.st_ino,v.st_size,v.st_mtime_ns,v.st_ctime_ns)
                    require(identity(s)==identity(now)==identity(current),'XV_CHANGED','Файл изменился во время проверки.',file=str(p))
                require(before==tuple(signature(p) for p in paths),'XV_CHANGED','Closure изменился во время проверки.')
            size=len(canonical(value))
            if size<=self.max_bytes:
                with self.lock:
                    old=self.entries.pop(key,None)
                    if old:self.bytes-=old[1]
                    self.entries[key]=(copy.deepcopy(value),size);self.bytes+=size
                    while len(self.entries)>self.max_entries or self.bytes>self.max_bytes:
                        _,(_,n)=self.entries.popitem(last=False);self.bytes-=n;self.stats['evictions']+=1
            return copy.deepcopy(value)
        except BaseException:
            with self.lock:self.stats['rejects']+=1
            raise
