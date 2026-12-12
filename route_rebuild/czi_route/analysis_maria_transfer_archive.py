"""Bounded data-only archive I/O for the AQ03 versioned transfer.

The old /1 reader remains separate. No archive is extracted or executed here.
A new ZIP becomes visible only after full verification and fresh source checks.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import stat
import unicodedata
import uuid
import zipfile

from .analysis_contracts import canonical, check_binding, file_binding, require, sealed, verify_sealed
from .analysis_anatomical_qc_contracts import sha
from .core import RouteError

LEGACY = 'compass.maria-package/1'
FULL = 'compass.maria-package/2'
DELTA = 'compass.maria-scene-selection/1'
MARKERS = {
    LEGACY: ('maria-package.json', 'maria-package-commit.json', 'compass.maria-package-commit/1'),
    FULL: ('maria-package.json', 'maria-package-commit.json', 'compass.maria-package-commit/2'),
    DELTA: ('maria-scene-selection.json', 'maria-scene-selection-commit.json', 'compass.maria-scene-selection-commit/1'),
}
MAX_MEMBERS = 100000
MAX_JSON = 64 * 1024**2
# A committed Analysis report embeds its complete plan/ledger and units.
# The measured 170-scene report exceeds the ordinary metadata limit. Keep
# this allowance path-specific; manifests and ancillary evidence stay bounded.
MAX_ANALYSIS_REPORT_JSON = 128 * 1024**2
ANALYSIS_REPORT_MEMBERS = frozenset(('analysis/report.json', 'baseline-analysis/report.json'))
# Saved diagonal GMM / scaler / PCA coefficients are small numeric Analysis
# evidence, not segmentation weights. Both envelope and nested closure check
# this one addressed member, never arbitrary NPZs.
MAX_CLUSTER_NPZ = 1024**2


def cluster_npz_member(name):
    parts = name.split('/')
    return (len(parts) == 4 and parts[0] in ('analysis','baseline-analysis')
            and parts[1] == 'models' and sha(parts[2]) and parts[3] == 'model-arrays.npz')


CHUNK = 1024**2
RESERVE = 64 * 1024**2


def json_limit(name, cap=None):
    limit = MAX_ANALYSIS_REPORT_JSON if name in ANALYSIS_REPORT_MEMBERS else MAX_JSON
    return limit if cap is None else min(limit, cap)


def limit_bytes(maximum_MiB):
    require(type(maximum_MiB) in (int, float) and math.isfinite(maximum_MiB)
            and 0 < maximum_MiB <= 65536, 'MARIA_PACKAGE_BUDGET', 'Неверный бюджет комплекта MARIA.')
    return int(maximum_MiB * 1024**2)


def relative(name):
    require(isinstance(name, str) and 0 < len(name) <= 2048 and '\\' not in name and ':' not in name
            and all(ord(c) >= 32 and ord(c) != 127 for c in name)
            and all(p not in ('', '.', '..') and not p.endswith(('.', ' ')) for p in name.split('/')),
            'MARIA_PACKAGE_PATH', 'Небезопасный путь комплекта.')
    return name


def name_key(name):
    return unicodedata.normalize('NFC', relative(name)).casefold()


def names_closed(names):
    folded = [name_key(n) for n in names]
    require(len(folded) == len(set(folded)) <= MAX_MEMBERS,
            'MARIA_PACKAGE_DUPLICATE', 'Повтор переносимого имени файла.')
    roster = set(folded)
    require(not any('/'.join(n.split('/')[:i]) in roster for n in folded for i in range(1, len(n.split('/')))),
            'MARIA_PACKAGE_PATH', 'Конфликт файла и каталога в ZIP.')


def _pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, 'AQ03_JSON', 'Повтор ключа JSON в комплекте.')
        result[key] = value
    return result


def _finite_float(value):
    number=float(value)
    if not math.isfinite(number):raise ValueError('non-finite')
    return number


def parse(data):
    try:
        return json.loads(data, object_pairs_hook=_pairs,parse_float=_finite_float,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite')))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise RouteError('AQ03_JSON', 'Некорректный JSON комплекта.') from error


def _signature(path):
    s = Path(path).stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def digest_path(path, boundary=lambda: None):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), 'MARIA_PACKAGE_PATH', 'Нужен обычный файл ZIP.')
    before = _signature(path)
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b''):
            boundary();h.update(chunk)
    require(_signature(path) == before, 'MARIA_PACKAGE_SOURCE_BUSY', 'Источник менялся во время экспорта.')
    return h.hexdigest(), before[2]


def media_type(name):
    name = str(name).lower()
    if name.endswith('.json'):return 'application/json'
    if name.endswith('.jsonl'):return 'application/x-ndjson'
    if name.endswith(('.tif', '.tiff')):return 'image/tiff'
    if name.endswith('.czi'):return 'application/x-zeiss-czi'
    if name.endswith('.npy'):return 'application/x-npy'
    if name.endswith('.npz'):return 'application/x-npz'
    if name.endswith('.csv'):return 'text/csv'
    if name.endswith('.html'):return 'text/html'
    if name.endswith('.js'):return 'text/javascript'
    return 'application/octet-stream'


def file_record(value, role, name):
    return dict(sha256=value['sha256'], bytes=value['bytes'], role=role, media_type=media_type(name))


class Entries:
    """Writer-side inventory; the immutable data closure is not staged twice."""
    def __init__(self, boundary=lambda: None):
        self.entries = {};self.folded = {};self.boundary = boundary

    @property
    def files(self):
        return {name: row['meta'] for name, row in sorted(self.entries.items())}

    def _add(self, name, meta, source):
        key = name_key(name)
        require(key not in self.folded or self.folded[key] == name, 'MARIA_PACKAGE_DUPLICATE',
                'Повтор переносимого имени файла.')
        if name in self.entries:
            require(self.entries[name]['meta'] == meta, 'MARIA_PACKAGE_DUPLICATE', 'Разные источники одного файла.')
            return name
        self.folded[key] = name
        require(len(self.entries) < MAX_MEMBERS-2, 'MARIA_PACKAGE_BUDGET', 'Слишком много файлов комплекта.')
        self.entries[name] = dict(meta=meta, source=source)
        return name

    def add(self, name, path, role, expected=None):
        self.boundary()
        path = Path(path)
        require(not path.is_symlink() and path.is_file(), 'MARIA_PACKAGE_PATH', 'Нужен обычный файл комплекта.')
        b = file_binding(path)
        require(expected is None or b['sha256'] == expected, 'MARIA_PACKAGE_SOURCE', 'Изменились исходные файлы комплекта.')
        return self._add(name, file_record(b, role, name), b)

    def add_json(self, name, value, role):
        self.boundary()
        require(media_type(name) == 'application/json', 'AQ03_JSON', 'Некорректный JSON комплекта.')
        data = canonical(value)+b'\n'
        require(len(data) <= MAX_JSON, 'MARIA_PACKAGE_BUDGET', 'Слишком большой JSON комплекта.')
        return self._add(name, file_record(dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data)), role, name), data)

    @contextmanager
    def open(self, name):
        source = self.entries[name]['source']
        if isinstance(source, bytes):
            yield io.BytesIO(source)
        else:
            with check_binding(source).open('rb') as stream:yield stream

    def json(self, name, *, cap=None):
        limit = json_limit(name, cap)
        require(name in self.entries and self.entries[name]['meta']['bytes'] <= limit,
                'AQ03_JSON', 'Превышен лимит или отсутствует JSON комплекта.', file=name, limit_bytes=limit)
        with self.open(name) as stream:
            data = stream.read(limit + 1)
        require(len(data) == self.entries[name]['meta']['bytes'] and len(data) <= limit,
                'AQ03_JSON', 'Изменился размер JSON комплекта.', file=name)
        return parse(data)


class Archive:
    """Strict common envelope reader, including previously produced /1 ZIPs."""
    def __init__(self, path, *, maximum_MiB=2048, boundary=lambda: None):
        self.path=Path(path);self.limit=limit_bytes(maximum_MiB);self.boundary=boundary
        self.z=None;self.manifest=None;self._verified=False

    def __enter__(self):
        require(self.path.is_file() and not self.path.is_symlink(), 'MARIA_PACKAGE_PATH', 'Нужен обычный файл ZIP.')
        self.before=_signature(self.path)
        try:
            self.z=zipfile.ZipFile(self.path)
            items=self.z.infolist();names=[i.filename for i in items]
            names_closed(names)
            require(sum(i.file_size for i in items)<=self.limit, 'MARIA_PACKAGE_BUDGET', 'Комплект превышает выбранный бюджет.')
            for i in items:
                mode=stat.S_IFMT(i.external_attr>>16)
                require(not i.is_dir() and mode in (0,stat.S_IFREG) and not (i.flag_bits&1)
                        and i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                        and i.orig_filename==i.filename, 'MARIA_PACKAGE_PATH', 'Небезопасный член ZIP.')
            self.index={i.filename:i for i in items}
            candidates=[n for n in ('maria-package.json','maria-scene-selection.json') if n in self.index]
            require(len(candidates)==1,'MARIA_PACKAGE_COMMIT','Изменён комплект/его состав.')
            name=candidates[0];raw=self._read(name,MAX_JSON);m=verify_sealed(parse(raw))
            schema=m.get('schema')
            require(schema in MARKERS and MARKERS[schema][0]==name, 'ANALYSIS_SCHEMA', 'Неизвестная версия комплекта MARIA.')
            _,marker,kind=MARKERS[schema]
            c=parse(self._read(marker,65536));files=m.get('files')
            require(isinstance(files,dict) and c==dict(schema=kind,manifest_sha256=hashlib.sha256(raw).hexdigest())
                    and not ({name,marker}&set(files)) and set(names)==set(files)|{name,marker}, 'MARIA_PACKAGE_COMMIT', 'Изменён комплект/его состав.')
            for n,row in files.items():
                require(isinstance(row,dict) and sha(row.get('sha256')) and type(row.get('bytes')) is int
                        and row['bytes']==self.index[n].file_size and row['bytes']>=0
                        and isinstance(row.get('role'),str) and bool(row['role']),
                        'MARIA_PACKAGE_COMMIT', 'Повреждён индекс файлов комплекта.')
                if schema!=LEGACY:
                    require(set(row)=={'sha256','bytes','role','media_type'} and row['media_type']==media_type(n),
                            'AQ03_MEDIA', 'Неверный тип файла комплекта.')
            self.manifest=m;self.files=files
            require(type(m.get('biological_n')) is int and m['biological_n']==1
                    and m.get('scientific_qualification') is False and m.get('training_performed') is False
                    and m.get('segmentation_performed') is False, 'MARIA_PACKAGE_SCOPE', 'Изменены пределы комплекта.')
            return self
        except BaseException:
            if self.z:self.z.close()
            raise

    def __exit__(self,*_):
        if self.z:self.z.close()

    def _read(self,name,cap):
        require(name in self.index and self.index[name].file_size<=cap, 'AQ03_JSON',
                'Превышен лимит или отсутствует JSON комплекта.', file=name, limit_bytes=cap)
        return self.z.read(name)

    def json(self,name,*,cap=None):
        require(name in self.files,'MARIA_PACKAGE_COMMIT','Нет обязательного файла комплекта.')
        return parse(self._read(name,json_limit(name,cap)))

    @contextmanager
    def open(self,name):
        require(name in self.files,'MARIA_PACKAGE_COMMIT','Нет обязательного файла комплекта.')
        with self.z.open(name) as stream:yield stream

    def verify(self,progress=lambda **kw:None):
        for i,(name,row) in enumerate(sorted(self.files.items())):
            self.boundary();h=hashlib.sha256();size=0
            with self.open(name) as stream:
                for chunk in iter(lambda:stream.read(CHUNK),b''):
                    self.boundary();size+=len(chunk);h.update(chunk)
                    require(size<=row['bytes'],'MARIA_PACKAGE_CHANGED','Изменён файл комплекта.',file=name)
            require(size==row['bytes'] and h.hexdigest()==row['sha256'],'MARIA_PACKAGE_CHANGED','Изменён файл комплекта.',file=name)
            if row.get('media_type')=='application/json':
                self.json(name)  # MIME labels on new JSON are real, not disguised TIFF/CZI.
            progress(stage='VERIFY',completed=i+1,total=len(self.files))
        require(_signature(self.path)==self.before,'MARIA_PACKAGE_SOURCE_BUSY','Источник менялся во время экспорта.')
        self._verified=True
        return self.manifest

    def digest(self):
        require(self._verified,'MARIA_PACKAGE_COMMIT','Сначала проверьте содержимое комплекта.')
        result=digest_path(self.path,self.boundary)
        require(_signature(self.path)==self.before,'MARIA_PACKAGE_SOURCE_BUSY','Источник менялся во время экспорта.')
        return result


def required_bytes(manifest):
    name,marker,kind=MARKERS[manifest['schema']]
    data=canonical(manifest)+b'\n'
    c=canonical(dict(schema=kind,manifest_sha256=hashlib.sha256(data).hexdigest()))+b'\n'
    require(len(data)<=MAX_JSON and len(c)<=65536,'MARIA_PACKAGE_BUDGET','Слишком большой manifest комплекта.')
    names_closed([*manifest['files'],name,marker])
    return sum(v['bytes'] for v in manifest['files'].values())+len(data)+len(c),data,c


def destination_budget(destination,manifest,maximum_MiB):
    destination=Path(destination)
    require(destination.suffix.lower()=='.zip' and not destination.exists() and not destination.is_symlink(),
            'ANALYSIS_EXPORT_EXISTS','Выберите имя нового ZIP-комплекта MARIA.')
    require(destination.parent.is_dir(),'MARIA_PACKAGE_DISK','Выберите существующую папку для ZIP.')
    total,data,commit=required_bytes(manifest)
    require(total<=limit_bytes(maximum_MiB),'MARIA_PACKAGE_BUDGET','Комплект превышает выбранный бюджет.',required_bytes=total)
    # Include ZIP64 metadata and a conservative DEFLATE overhead bound.
    needed=total+total//100+len(manifest['files'])*1024+RESERVE
    free=shutil.disk_usage(destination.parent).free
    require(free>=needed,'MARIA_PACKAGE_DISK','Недостаточно места для атомарного ZIP.',required_bytes=needed,free_bytes=free)
    return dict(uncompressed_bytes=total,required_free_bytes=needed,free_bytes=free,files=len(manifest['files'])+2),data,commit


def publish(entries,manifest,destination,*,maximum_MiB,boundary=lambda:None,progress=lambda **kw:None,
            verify,final_check=lambda:None):
    """Chunked write, exact hashes, no-clobber publication, and cancel cleanup."""
    dest=Path(destination).absolute();budget,data,commit=destination_budget(dest,manifest,maximum_MiB)
    name,marker,_=MARKERS[manifest['schema']]
    stage=dest.with_name('.maria-aq03-building-'+str(uuid.uuid4())+'.zip')
    total=budget['uncompressed_bytes'];done=0;files=entries.files
    try:
        with zipfile.ZipFile(stage,'x',allowZip64=True,strict_timestamps=False) as z:
            for i,(n,row) in enumerate(sorted(files.items())):
                boundary();h=hashlib.sha256();size=0
                info=zipfile.ZipInfo(n)
                info.compress_type=zipfile.ZIP_STORED if row['media_type']=='application/x-zeiss-czi' else zipfile.ZIP_DEFLATED
                info.create_system=3;info.external_attr=(stat.S_IFREG|0o600)<<16
                with entries.open(n) as source,z.open(info,'w',force_zip64=True) as output:
                    for chunk in iter(lambda:source.read(CHUNK),b''):
                        boundary();output.write(chunk);h.update(chunk);size+=len(chunk);done+=len(chunk)
                        require(size<=row['bytes'],'MARIA_PACKAGE_SOURCE_BUSY','Источник менялся во время экспорта.')
                require(size==row['bytes'] and h.hexdigest()==row['sha256'],'MARIA_PACKAGE_SOURCE','Изменились исходные файлы комплекта.')
                progress(stage='COPY',completed=i+1,total=len(files),bytes_done=done,bytes_total=total)
            z.writestr(name,data,compress_type=zipfile.ZIP_DEFLATED)
            z.writestr(marker,commit,compress_type=zipfile.ZIP_DEFLATED)
        with stage.open('rb') as stream:os.fsync(stream.fileno())
        result=verify(stage);require(result['manifest']['id']==manifest['id'],'MARIA_PACKAGE_COMMIT','Изменён комплект/его состав.')
        boundary();final_check();boundary()
        require(not dest.exists() and not dest.is_symlink(),'ANALYSIS_EXPORT_EXISTS','Путь уже занят; прежний файл сохранён.')
        os.link(stage,dest);stage.unlink()
        directory=os.open(dest.parent,os.O_RDONLY)
        try:os.fsync(directory)
        finally:os.close(directory)
        return dict(result,path=str(dest),budget=budget)
    finally:stage.unlink(missing_ok=True)
